"""lab 4 L4-0144: shared helpers for the wave 4 fixtures (lemmy, navidrome, mattermost, homeassistant, labfiles).

Same contract as the turn 29b fixtures (`backend.py up | down | status`, one JSON line, credentials only in a 0600 secrets file):
  out(**kw)                         print the one JSON line; exit code 0 only when ok
  alive(pid) / port_free(port)      process and loopback port checks
  stop_exact(pid, *needles)         SIGTERM then SIGKILL, only when /proc/PID/cmdline holds every needle (exact process, never a pattern)
  listeners(ports)                  every listening address on those ports (ss); a fixture refuses to stay up beyond loopback
  foreign_conns(pids)               established TCP connections of those PIDs to a non-loopback peer (the watch for static Go servers,
                                    which the LD_PRELOAD guard cannot reach)
  write_secrets(work, values)       WORK/secrets.json, 0600, O_EXCL
  new_password()                    'Fl-' + token_urlsafe: the shape run.py's scrub also catches (L4-0139)
  pg_up(work, port, user, db) / pg_down(work)   a throwaway PostgreSQL 16 cluster in WORK/pgdata on 127.0.0.1:PORT only (as tapledger)
"""
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

HOME = Path.home()
PG_BIN = HOME / '.local/opt/pg/usr/lib/postgresql/16/bin'
PG_LIB = HOME / '.local/opt/pg/usr/lib/aarch64-linux-gnu'


def out(**kw):
    print(json.dumps(kw), flush=True)
    return 0 if kw.get('ok') else 1


def alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


def port_free(port, host='127.0.0.1'):
    s = socket.socket()
    s.settimeout(1)
    try:
        s.connect((host, port))
        return False
    except OSError:
        return True
    finally:
        s.close()


def stop_exact(pid, *needles, grace=15.0):
    """Stop PID only if its argv holds every needle (bytes or str). Returns the PID when it was ours and is gone."""
    if not pid or not alive(pid):
        return None
    try:
        argv = Path('/proc/%d/cmdline' % int(pid)).read_bytes()
    except OSError:
        return None
    if not all((n.encode() if isinstance(n, str) else n) in argv for n in needles):
        return None
    os.kill(int(pid), signal.SIGTERM)
    end = time.time() + grace
    while time.time() < end and alive(pid):
        time.sleep(0.1)
    if alive(pid):
        os.kill(int(pid), signal.SIGKILL)
        time.sleep(0.2)
    return int(pid)


def listeners(ports):
    ports = {int(p) for p in ports}
    r = subprocess.run(['ss', '-ltnH'], capture_output=True, text=True)
    found = set()
    for line in r.stdout.splitlines():
        f = line.split()
        if len(f) >= 4 and f[3].rsplit(':', 1)[-1].isdigit() and int(f[3].rsplit(':', 1)[-1]) in ports:
            found.add(f[3])
    return sorted(found)


def udp_sockets(pids):
    """lab 4 L4-0144: every UDP socket (bound address) of these PIDs (ss -uanp, matched on pid=N exactly)"""
    pids = {int(p) for p in pids if p}
    r = subprocess.run(['ss', '-uanpH'], capture_output=True, text=True)
    return sorted(l.split()[3] for l in r.stdout.splitlines() if len(l.split()) > 3 and any(('pid=%d,' % p) in l for p in pids))


def loopback_only(addrs):
    return all(a.startswith('127.') or a.startswith('[::1]') or a.startswith('[::ffff:127.') for a in addrs)


def foreign_conns(pids):
    """Established/connecting TCP sockets of these PIDs whose peer is not loopback (ss -tnp, matched on pid=N exactly)."""
    pids = {int(p) for p in pids if p}
    r = subprocess.run(['ss', '-tnpH', 'state', 'all'], capture_output=True, text=True)
    bad = []
    for line in r.stdout.splitlines():
        f = line.split()
        if len(f) < 5 or f[0] == 'LISTEN':
            continue
        users = line[line.find('users:'):] if 'users:' in line else ''
        if not any(('pid=%d,' % p) in users for p in pids):
            continue
        peer = f[4]
        if not (peer.startswith('127.') or peer.startswith('[::1]') or peer.startswith('[::ffff:127.') or peer.startswith('*')):
            bad.append(peer)
    return bad


def write_secrets(work, values):
    sp = Path(work) / 'secrets.json'
    fd = os.open(sp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as f:
        json.dump(values, f)
    return sp


def new_password():
    return 'Fl-' + secrets.token_urlsafe(15)


def new_user(prefix='frosty'):
    return prefix + secrets.token_hex(3)


def read_state(work):
    try:
        return json.loads((Path(work) / 'state.json').read_text())
    except (OSError, ValueError):
        return {}


def write_state(work, **kw):
    st = read_state(work)
    st.update(kw)
    (Path(work) / 'state.json').write_text(json.dumps(st))
    return st


def fresh_work(work):
    work = Path(work)
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True, mode=0o700)
    os.chmod(work, 0o700)
    return work


def pg_env():
    return dict(os.environ, LD_LIBRARY_PATH=':'.join(x for x in (str(PG_LIB), os.environ.get('LD_LIBRARY_PATH', '')) if x))


def pg_up(work, port, user, db):
    """initdb + start a throwaway cluster (scram, random password, 127.0.0.1:PORT, socket in WORK/sock). Returns (password, pid).
    jit=off: the extracted .debs have no libLLVM, and a server that JIT-compiles a migration fails to load llvmjit.so (Lemmy, M)."""
    work = Path(work)
    if not (PG_BIN / 'initdb').is_file():
        raise RuntimeError('PostgreSQL 16 missing under %s' % PG_BIN)
    if not port_free(port):
        raise RuntimeError('127.0.0.1:%d is busy' % port)
    pw = secrets.token_hex(24)
    pwfile = work / '.pgpw'
    pwfile.write_text(pw + '\n')
    os.chmod(pwfile, 0o600)
    log = open(work / 'setup.log', 'a')
    r = subprocess.run([str(PG_BIN / 'initdb'), '-D', str(work / 'pgdata'), '-U', user, '--auth=scram-sha-256', '--pwfile', str(pwfile),
                        '-E', 'UTF8', '--locale=C'], stdout=log, stderr=subprocess.STDOUT, env=pg_env())
    pwfile.unlink()
    if r.returncode:
        raise RuntimeError('initdb rc=%d (WORK/setup.log)' % r.returncode)
    (work / 'sock').mkdir(exist_ok=True)
    r = subprocess.run([str(PG_BIN / 'pg_ctl'), '-D', str(work / 'pgdata'), '-l', str(work / 'pg.log'), '-w', '-t', '60', '-o',
                        '-c listen_addresses=127.0.0.1 -p %d -c unix_socket_directories=%s -c jit=off' % (port, work / 'sock'), 'start'],
                       stdout=log, stderr=subprocess.STDOUT, env=pg_env())
    if r.returncode:
        raise RuntimeError('pg_ctl start rc=%d (WORK/pg.log)' % r.returncode)
    env = dict(pg_env(), PGPASSWORD=pw)
    r = subprocess.run([str(PG_BIN / 'createdb'), '-h', '127.0.0.1', '-p', str(port), '-U', user, db], stdout=log,
                       stderr=subprocess.STDOUT, env=env)
    if r.returncode:
        raise RuntimeError('createdb rc=%d' % r.returncode)
    pid = int((work / 'pgdata/postmaster.pid').read_text().split()[0])
    return pw, pid


def pg_down(work):
    work = Path(work)
    stopped = False
    if (work / 'pgdata/postmaster.pid').exists():
        subprocess.run([str(PG_BIN / 'pg_ctl'), '-D', str(work / 'pgdata'), '-m', 'fast', '-w', '-t', '30', 'stop'],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=pg_env())
        stopped = True
    return stopped


def wait_http(url, seconds, proc=None, ok_codes=(200,)):
    """Poll URL until it answers one of ok_codes (or the process exits). Returns the status code or None."""
    import urllib.error
    import urllib.request
    end = time.time() + seconds
    while time.time() < end:
        if proc is not None and proc.poll() is not None:
            return None
        try:
            with urllib.request.urlopen(url, timeout=5) as r:
                if r.status in ok_codes:
                    return r.status
        except urllib.error.HTTPError as e:
            if e.code in ok_codes:
                return e.code
        except OSError:
            pass
        time.sleep(0.5)
    return None


def http_json(method, url, body=None, headers=None, timeout=30, form=False):
    import urllib.parse
    import urllib.request
    h = {'Accept': 'application/json'}
    data = None
    if body is not None:
        if form:
            data = urllib.parse.urlencode(body).encode()
            h['Content-Type'] = 'application/x-www-form-urlencoded'
        else:
            data = json.dumps(body).encode()
            h['Content-Type'] = 'application/json'
    h.update(headers or {})
    req = urllib.request.Request(url, data=data, method=method, headers=h)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
        return (json.loads(raw) if raw.strip() else None), dict(r.headers)


def ffmpeg():
    for p in (HOME / '.local/opt/jellyfin-ffmpeg-7.1.4-3/ffmpeg', Path('/usr/bin/ffmpeg')):
        if p.is_file():
            return p
    return None


def log_err(msg):
    print(msg, file=sys.stderr, flush=True)
