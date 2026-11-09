#!/usr/bin/env python3
"""Bluesky local backend fixture for the scoreboard (lab 4 turn 29, L4-0124): @atproto/dev-env, founder-approved 2026-11-09
with throwaway accounts.

  backend.py up       [--work DIR]
  backend.py down     [--work DIR]
  backend.py status   [--work DIR]
  backend.py has-post TEXT       (ok when the fixture account's repo has an app.bsky.feed.post containing TEXT)

up:   a fresh WORK (0700): a throwaway PostgreSQL 16 cluster (127.0.0.1:5434, scram, random password), Redis (127.0.0.1:6380,
      no persistence), then serve.mjs: dev-env's PLC (2582), PDS (2583, hostname localhost), AppView (2584), Ozone (2587)
      and Bsync, every listener pinned to 127.0.0.1, TMPDIR inside WORK (the PDS's blobs and SQLite databases). One account
      (random handle NAME.test and password) is created by serve.mjs; its identifier, email and password are written only
      to WORK/secrets.json (0600). dev-env's mock users are not created. No other service is configured or contacted.
      The app signs in with the custom hosting provider http://localhost:2583 (its Info.plist allows local networking).
down: stops serve.mjs, Redis and Postgres by recorded PID and deletes WORK.

Prints one JSON line. Credentials are never printed."""
import argparse, json, os, secrets, shutil, signal, socket, subprocess, sys, time, urllib.parse, urllib.request
from pathlib import Path

HOME = Path.home()
D_WORK = HOME / '.cache/frostline-fixtures/bluesky'
D_NODE = HOME / '.local/opt/node-v24.22.0-linux-arm64/bin/node'
D_DEVENV = HOME / '.local/opt/atproto-dev-env-0.6.34'
D_PG = HOME / '.local/opt/pg/usr/lib/postgresql/16/bin'
D_REDIS = HOME / '.local/opt/redis'
PORTS = {'plc': 2582, 'pds': 2583, 'appview': 2584, 'ozone': 2587}
PGPORT, REDISPORT = 5434, 6380
SERVE = Path(__file__).resolve().parent / 'serve.mjs'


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


def lib_env(extra):
    libs = [str(D_PG.parents[2] / 'aarch64-linux-gnu'), str(D_PG.parents[3] / 'lib/aarch64-linux-gnu'),
            str(D_REDIS / 'usr/lib/aarch64-linux-gnu')]
    return dict(os.environ, LD_LIBRARY_PATH=':'.join(libs + [os.environ.get('LD_LIBRARY_PATH', '')]), **extra)


def kill(pid, marker):
    if not pid or not alive(pid):
        return False
    try:
        argv = Path('/proc/%d/cmdline' % pid).read_bytes()
    except OSError:
        return False
    if marker.encode() not in argv:
        return False
    os.kill(pid, signal.SIGTERM)
    for _ in range(100):
        if not alive(pid):
            return True
        time.sleep(0.1)
    os.kill(pid, signal.SIGKILL)
    return True


def stop(work):
    try:
        pids = json.loads((work / 'pids.json').read_text())
    except (OSError, ValueError):
        pids = {}
    stopped = []
    if kill(pids.get('node'), 'serve.mjs'):
        stopped.append('node')
    if kill(pids.get('redis'), 'redis-server'):
        stopped.append('redis')
    if (work / 'pgdata/postmaster.pid').exists():
        subprocess.run([str(D_PG / 'pg_ctl'), '-D', str(work / 'pgdata'), '-m', 'fast', '-w', 'stop'], capture_output=True,
                       env=lib_env({}), timeout=60)
        stopped.append('postgres')
    return stopped


def up(a):
    work = Path(a.work)
    stop(work)
    shutil.rmtree(work, ignore_errors=True)
    busy = [p for p in list(PORTS.values()) + [PGPORT, REDISPORT] if listening(p)]
    if busy:
        return out(ok=False, error='ports busy: %s' % busy)
    work.mkdir(parents=True, mode=0o700)
    os.chmod(work, 0o700)
    (work / 'tmp').mkdir()
    t = time.time()
    log = open(work / 'setup.log', 'w')
    pg_pw = secrets.token_urlsafe(24)
    pwfile = work / 'pgpw'
    fd = os.open(pwfile, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as f:
        f.write(pg_pw + '\n')
    penv = lib_env({})
    r = subprocess.run([str(D_PG / 'initdb'), '-D', str(work / 'pgdata'), '-U', 'bsky', '--auth=scram-sha-256', '--pwfile', str(pwfile),
                        '-E', 'UTF8', '--locale=C'], stdout=log, stderr=subprocess.STDOUT, env=penv)
    pwfile.unlink()
    if r.returncode:
        return out(ok=False, error='initdb rc=%d' % r.returncode)
    (work / 'sock').mkdir()
    r = subprocess.run([str(D_PG / 'pg_ctl'), '-D', str(work / 'pgdata'), '-l', str(work / 'pg.log'), '-w', '-t', '60', '-o',
                        '-c listen_addresses=127.0.0.1 -p %d -c unix_socket_directories=%s -c max_connections=200' % (PGPORT, work / 'sock'),
                        'start'], stdout=log, stderr=subprocess.STDOUT, env=penv)
    if r.returncode:
        return out(ok=False, error='pg_ctl start rc=%d' % r.returncode)
    redis = subprocess.Popen([str(D_REDIS / 'usr/bin/redis-server'), '--bind', '127.0.0.1', '--port', str(REDISPORT), '--save', '',
                              '--appendonly', 'no', '--dir', str(work), '--protected-mode', 'yes'], cwd=work, env=penv,
                             stdout=open(work / 'redis.log', 'w'), stderr=subprocess.STDOUT, start_new_session=True)
    user = 'frosty' + secrets.token_hex(3)
    cred = {'identifier': user + '.test', 'email': user + '@frostline.test', 'password': 'Fl-' + secrets.token_urlsafe(18)}
    sp = work / 'secrets.json'
    fd = os.open(sp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as f:
        json.dump(cred, f)
    ready = work / 'ready.json'
    env = dict(os.environ, DEVENV_DIR=str(D_DEVENV), FIXTURE_SECRETS=str(sp), FIXTURE_READY=str(ready), TMPDIR=str(work / 'tmp'),
               DB_POSTGRES_URL='postgres://bsky:%s@127.0.0.1:%d/postgres' % (pg_pw, PGPORT), REDIS_HOST='127.0.0.1:%d' % REDISPORT,
               NODE_ENV='development', LOG_ENABLED=os.environ.get('FIXTURE_LOG', 'false'), NO_COLOR='1')
    node = subprocess.Popen([str(D_NODE), str(SERVE)], cwd=work, env=env, stdout=open(work / 'serve.log', 'w'), stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, start_new_session=True)
    (work / 'pids.json').write_text(json.dumps({'node': node.pid, 'redis': redis.pid}))
    for _ in range(480):
        if ready.exists() or node.poll() is not None:
            break
        time.sleep(0.5)
    if not ready.exists():
        tail = (work / 'serve.log').read_text(errors='replace')[-400:]
        stop(work)
        for v in (pg_pw, cred['password']):
            tail = tail.replace(v, '<redacted>')
        return out(ok=False, error='dev-env not ready (rc %s): %s' % (node.poll(), tail))
    listen = sorted({l.split()[3] for l in subprocess.run(['ss', '-ltnH'], capture_output=True, text=True).stdout.splitlines()
                     if int(l.split()[3].rsplit(':', 1)[1]) in list(PORTS.values()) + [PGPORT, REDISPORT]})
    return out(ok=True, api='http://localhost:%d' % PORTS['pds'], listen=listen, secrets=str(sp), seconds=round(time.time() - t, 1),
               all_loopback=all(x.startswith('127.0.0.1:') for x in listen))


def down(a):
    work = Path(a.work)
    try:
        blocked = json.loads((work / 'ready.json.blocked').read_text())   # serve.mjs's loopback guard (refused outbound hosts)
    except (OSError, ValueError):
        blocked = None
    stopped = stop(work)
    shutil.rmtree(work, ignore_errors=True)
    return out(ok=True, stopped=stopped, data_deleted=not work.exists(), blocked_outbound=blocked)


def status(a):
    return out(ok=all(listening(p) for p in PORTS.values()), listening={k: listening(p) for k, p in PORTS.items()})


def has_post(a):
    try:
        cred = json.loads((Path(a.work) / 'secrets.json').read_text())
    except (OSError, ValueError):
        return out(ok=False, error='fixture not up')
    q = urllib.parse.urlencode({'repo': cred['identifier'], 'collection': 'app.bsky.feed.post', 'limit': 50})
    try:
        d = json.loads(urllib.request.urlopen('http://127.0.0.1:%d/xrpc/com.atproto.repo.listRecords?%s' % (PORTS['pds'], q), timeout=10).read())
    except (OSError, ValueError) as e:
        return out(ok=False, error=repr(e)[:200])
    n = sum(1 for r in d.get('records', []) if a.text in (r.get('value') or {}).get('text', ''))
    return out(ok=n > 0, matches=n, records=len(d.get('records', [])))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['up', 'down', 'status', 'has-post'])
    ap.add_argument('text', nargs='?')
    ap.add_argument('--work', default=str(D_WORK))
    a = ap.parse_args()
    if a.cmd == 'has-post' and not a.text:
        return out(ok=False, error='has-post needs TEXT')
    return {'up': up, 'down': down, 'status': status, 'has-post': has_post}[a.cmd](a)


if __name__ == '__main__':
    sys.exit(main())
