#!/usr/bin/env python3
"""T3 Code local server fixture for the scoreboard (lab 4 turn 29, L4-0124): upstream `t3 serve` + `t3 pair`, founder-approved
2026-11-09; the pairing code is a credential.

  backend.py up          [--work DIR] [--t3 BIN]
  backend.py down        [--work DIR]
  backend.py status      [--work DIR]
  backend.py has-session           (ok when an iOS client paired with the one-time token has connected with that session)
  backend.py pair                  (lab 4 t48, L4-0147: a fresh one-time pairing code for the next attempt; see pair())

up:   a fresh WORK (0700) with a T3 Code data directory (WORK/home) and an empty project directory (WORK/project, one README);
      `t3 serve --host 127.0.0.1 --port 3773 --no-browser` (loopback only), `t3 project add` (title "Frostline fixture project"), then
      `t3 pair --ttl 15m`: its pairing code and URL are parsed into WORK/secrets.json (0600) and never printed or kept
      elsewhere (pair's own stdout is not written anywhere). The server's log also prints a startup pairing QR: it stays in
      WORK and is deleted at down. No provider (Codex, Claude) is configured or signed in.
down: stops the server by its recorded PID and deletes WORK (the server's data, tokens and the secrets file).

The binary is upstream's release t3-0.1.7-linux-arm64 (checked against the release's SHA256SUMS). Prints one JSON line."""
import argparse, json, os, re, shutil, signal, socket, subprocess, sys, time, urllib.request
from pathlib import Path

HOME = Path.home()
D_WORK = HOME / '.cache/frostline-fixtures/t3'
D_T3 = HOME / '.local/opt/t3-0.1.7/t3-0.1.7-linux-arm64/t3'
PORT = 3773
GUARD = Path(__file__).resolve().parent / 'guard.cjs'   # loopback-only outbound (see guard.cjs)


def out(**kw):
    print(json.dumps(kw), flush=True)
    return 0 if kw.get('ok') else 1


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def listening(port):
    s = socket.socket()
    s.settimeout(1)
    try:
        s.connect(('127.0.0.1', port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def stop(work):
    try:
        pid = json.loads((work / 'state.json').read_text()).get('pid')
    except (OSError, ValueError):
        pid = None
    if not pid or not alive(pid):
        return None
    try:
        argv = Path('/proc/%d/cmdline' % pid).read_bytes()
    except OSError:
        return None
    if b'serve' not in argv or str(work).encode() not in argv:
        return None
    os.killpg(pid, signal.SIGTERM)   # the server runs in its own session (node workers)
    for _ in range(100):
        if not alive(pid):
            break
        time.sleep(0.1)
    if alive(pid):
        os.killpg(pid, signal.SIGKILL)
    return pid


def up(a):
    work, t3 = Path(a.work), Path(a.t3)
    if not t3.is_file():
        return out(ok=False, error='no t3 binary at %s' % t3)
    stop(work)
    shutil.rmtree(work, ignore_errors=True)
    if listening(PORT):
        return out(ok=False, error='127.0.0.1:%d is busy' % PORT)
    work.mkdir(parents=True, mode=0o700)
    os.chmod(work, 0o700)
    (work / 'home').mkdir()
    (work / 'project').mkdir()
    (work / 'project/README.md').write_text('# Frostline fixture project\n\nA throwaway project for the scoreboard.\n')
    t = time.time()
    env = dict(os.environ, T3CODE_HOME=str(work / 'home'), HOME=str(work / 'home'), DO_NOT_TRACK='1', T3CODE_OTEL_SDK_DISABLED='true',
               NODE_OPTIONS='--require=%s' % GUARD, FROSTLINE_FIXTURE_BLOCKED=str(work / 'blocked.json'))
    p = subprocess.Popen([str(t3), 'serve', '--host', '127.0.0.1', '--port', str(PORT), '--base-dir', str(work / 'home'), '--no-browser',
                          '--auto-bootstrap-project-from-cwd', str(work / 'project')], cwd=work / 'project', env=env,
                         stdout=open(work / 'serve.log', 'w'), stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    (work / 'state.json').write_text(json.dumps({'pid': p.pid}))
    for _ in range(120):
        if listening(PORT) or p.poll() is not None:
            break
        time.sleep(0.5)
    if not listening(PORT):
        stop(work)
        return out(ok=False, error='t3 serve not listening (rc %s)' % p.poll())
    for _ in range(120):   # pairing works once the server says it is ready (the port opens earlier)
        if b'server is ready' in (work / 'serve.log').read_bytes() or p.poll() is not None:
            break
        time.sleep(0.5)
    # the project the app should list (--auto-bootstrap-project-from-cwd registered none: MEASURED, "No projects found")
    subprocess.run([str(t3), 'project', 'add', '--base-dir', str(work / 'home'), '--title', 'Frostline fixture project', str(work / 'project')],
                   cwd=work, env=env, capture_output=True, text=True, timeout=60)
    err = mint(t3, work, env)
    if err:
        stop(work)
        return out(ok=False, error=err)
    sp = work / 'secrets.json'
    listen = sorted({l.split()[3] for l in subprocess.run(['ss', '-ltnpH'], capture_output=True, text=True).stdout.splitlines()
                     if 'pid=%d,' % p.pid in l or l.split()[3].endswith(':%d' % PORT)})
    if not (work / 'blocked.json').exists():   # the guard did not load: refuse to run a server that may reach other services
        stop(work)
        return out(ok=False, error='the loopback guard did not load into t3 serve (NODE_OPTIONS ignored)')
    return out(ok=True, api='http://127.0.0.1:%d' % PORT, listen=listen, secrets=str(sp), seconds=round(time.time() - t, 1),
               all_loopback=all(x.startswith('127.0.0.1:') for x in listen))


def mint(t3, work, env):
    """`t3 pair --ttl 15m` -> WORK/secrets.json (0600, replaced atomically). The code is ONE-TIME: an attempt that typed it
    consumed it, so a flake retry that types the same value gets "The environment credential is invalid." (MEASURED t47-c424-reg
    retry, lab 4 t48). Earlier codes stay in the file under used_N so run.py's secret scrub still covers every value typed."""
    for attempt in range(3):
        r = subprocess.run([str(t3), 'pair', '--base-dir', str(work / 'home'), '--ttl', '15m', '--label', 'frostline-scoreboard'], cwd=work,
                           env=env, capture_output=True, text=True, timeout=60)
        code = re.search(r'^Token:\s*(\S+)\s*$', r.stdout, re.M)
        url = re.search(r'^Pairing URL:\s*(\S+)\s*$', r.stdout, re.M)
        if not r.returncode and code and url:
            break
        time.sleep(2)
    if r.returncode or not code or not url:
        return 't3 pair rc=%d (no token parsed)' % r.returncode
    sp = work / 'secrets.json'
    try:
        old = json.loads(sp.read_text())
    except (OSError, ValueError):
        old = {}
    new = {k: v for k, v in old.items() if k.startswith('used_')}
    for k in ('pairing_code', 'pairing_url'):
        if k in old:
            new['used_%d' % len(new)] = old[k]
    new.update(pairing_code=code.group(1), pairing_url=url.group(1))
    tmp = work / '.secrets.json.tmp'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as f:
        json.dump(new, f)
    os.replace(tmp, sp)
    return None


def pair(a):
    """A fresh one-time pairing code for the next attempt (flows run `fixture_cmd t3 pair` right before typing it)."""
    work = Path(a.work)
    if not listening(PORT):
        return out(ok=False, error='t3 serve is not running')
    env = dict(os.environ, T3CODE_HOME=str(work / 'home'), HOME=str(work / 'home'), DO_NOT_TRACK='1', T3CODE_OTEL_SDK_DISABLED='true',
               NODE_OPTIONS='--require=%s' % GUARD, FROSTLINE_FIXTURE_BLOCKED=str(work / 'blocked-pair.json'))
    err = mint(Path(a.t3), work, env)
    return out(ok=not err, error=err, secrets_keys=len(json.loads((work / 'secrets.json').read_text())) if not err else None)


def down(a):
    work = Path(a.work)
    try:
        blocked = json.loads((work / 'blocked.json').read_text())
    except (OSError, ValueError):
        blocked = None
    pid = stop(work)
    shutil.rmtree(work, ignore_errors=True)
    return out(ok=True, stopped=pid, data_deleted=not work.exists(), port_free=not listening(PORT), blocked_outbound=blocked)


def status(a):
    return out(ok=listening(PORT))


def has_session(a):
    """ok when an iOS client paired with this server's one-time token has connected with that session (no token is printed)"""
    work = Path(a.work)
    r = subprocess.run([str(a.t3), 'auth', 'session', 'list', '--base-dir', str(work / 'home'), '--json'], cwd=work,
                       env=dict(os.environ, T3CODE_HOME=str(work / 'home'), HOME=str(work / 'home')), capture_output=True, text=True, timeout=60)
    try:
        rows = json.loads(r.stdout)
    except ValueError:
        return out(ok=False, error='no session list')
    ios = [x for x in rows if x.get('subject') == 'one-time-token' and (x.get('client') or {}).get('os') == 'iOS']
    seen = [x for x in ios if x.get('connected') or x.get('lastConnectedAt')]   # connected now, or since pairing
    return out(ok=bool(seen), paired_ios=len(ios), connected_now=sum(1 for x in ios if x.get('connected')), connected_since=len(seen))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['up', 'down', 'status', 'has-session', 'pair'])
    ap.add_argument('--work', default=str(D_WORK))
    ap.add_argument('--t3', default=str(D_T3))
    a = ap.parse_args()
    return {'up': up, 'down': down, 'status': status, 'has-session': has_session, 'pair': pair}[a.cmd](a)


if __name__ == '__main__':
    sys.exit(main())
