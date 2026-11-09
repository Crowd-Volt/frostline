#!/usr/bin/env python3
"""TapLedger local backend fixture for the scoreboard (lab 4 turn 25, L4-0107).

  backend.py up    [--work DIR] [--src DIR] [--bun BUN] [--pgbin DIR] [--port 3000] [--pgport 5433]
  backend.py down  [--work DIR] [--src DIR]
  backend.py status [--work DIR]
  backend.py has-transaction AMOUNT [--source manual]   (signs in as the seeded demo account; ok when the ledger has it)

up:   a throwaway PostgreSQL 16 cluster in WORK/pgdata (127.0.0.1:PGPORT only, scram auth, random password), the repo's
      .env (mode 0600: random JWT secret, every third-party provider mock/none), `bun install`, `bun run db:setup`
      (migrations + seed: the README's demo account and sample data), then the API on 127.0.0.1:PORT only.
      The seeded demo account's credentials are read from the repo's seed file at run time and written only to
      WORK/secrets.json (mode 0600) for the runner's `type: {"secret": ...}` steps. They are never printed or logged:
      db:setup's own stdout (which echoes them) is redacted before it reaches WORK/setup.log.
down: stops the API and Postgres by their recorded PIDs, deletes WORK/pgdata, WORK/secrets.json and the repo's .env.

Prints one JSON line. No system changes: everything lives under WORK, SRC and the user-prefix Bun/Postgres.
The only network the API is told about is 127.0.0.1; the production API is never configured."""
import argparse, json, os, re, secrets, shutil, signal, socket, subprocess, sys, time, urllib.request
from pathlib import Path

HOME = Path.home()
D_WORK, D_SRC = HOME / 'tl/run', HOME / 'tl/src'
D_BUN, D_PG = HOME / '.local/opt/bun/bun', HOME / '.local/opt/pg/usr/lib/postgresql/16/bin'
LAUNCHER = Path(__file__).resolve().parent / 'serve-loopback.ts'


def port_free(port):
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)   # TIME_WAIT from the app's last connections is not "busy"
    try:
        s.bind(('127.0.0.1', port))
        return True
    except OSError:
        return False
    finally:
        s.close()


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def pg_env(a):
    """The extracted .debs' libpq lives beside the binaries' prefix, not in the system library path."""
    lib = Path(a.pgbin).parents[2] / 'aarch64-linux-gnu'
    return dict(os.environ, LD_LIBRARY_PATH=':'.join(x for x in (str(lib), os.environ.get('LD_LIBRARY_PATH', '')) if x))


def seed_credentials(src):
    """The demo account the repo's own seed creates: `options.demoEmail ?? '...'`, `options.demoPassword ?? '...'`."""
    text = (src / 'packages/db/src/seed.ts').read_text()
    em = re.search(r"demoEmail\s*\?\?\s*'([^']+)'", text)
    pw = re.search(r"demoPassword\s*\?\?\s*'([^']+)'", text)
    if not em or not pw:
        raise SystemExit(json.dumps({'ok': False, 'error': 'seed file has no demo default (packages/db/src/seed.ts)'}))
    return em.group(1).lower(), pw.group(1)


def redact(text, words):
    for w in words:
        if w:
            text = text.replace(w, '<redacted>')
    return '\n'.join(l for l in text.splitlines() if 'demo user' not in l.lower())


def up(a):
    work, src = Path(a.work), Path(a.src)
    t0 = time.time()
    for p in (a.port, a.pgport):
        if not port_free(p):
            return {'ok': False, 'error': 'port %d busy on 127.0.0.1' % p}
    if (work / 'pgdata').exists():
        down(a)
    work.mkdir(parents=True, exist_ok=True)
    os.chmod(work, 0o700)
    email, password = seed_credentials(src)
    pg_pw = secrets.token_hex(24)
    pwfile = work / '.pgpw'
    pwfile.write_text(pg_pw + '\n')
    os.chmod(pwfile, 0o600)
    pg = Path(a.pgbin)
    log = open(work / 'setup.log', 'w')
    penv = pg_env(a)
    r = subprocess.run([str(pg / 'initdb'), '-D', str(work / 'pgdata'), '-U', 'tapledger', '--auth=scram-sha-256',
                        '--pwfile', str(pwfile), '-E', 'UTF8', '--locale=C'], stdout=log, stderr=subprocess.STDOUT, env=penv)
    pwfile.unlink()
    if r.returncode:
        return {'ok': False, 'error': 'initdb rc=%d (WORK/setup.log)' % r.returncode}
    (work / 'sock').mkdir(exist_ok=True)
    r = subprocess.run([str(pg / 'pg_ctl'), '-D', str(work / 'pgdata'), '-l', str(work / 'pg.log'), '-w', '-t', '60',
                        '-o', '-c listen_addresses=127.0.0.1 -p %d -c unix_socket_directories=%s' % (a.pgport, work / 'sock'),
                        'start'], stdout=log, stderr=subprocess.STDOUT, env=penv)
    if r.returncode:
        return {'ok': False, 'error': 'pg_ctl start rc=%d (WORK/pg.log)' % r.returncode}
    env_lines = {
        'NODE_ENV': 'development', 'LOG_LEVEL': 'warn', 'PORT': str(a.port),
        'PUBLIC_API_URL': 'http://127.0.0.1:%d' % a.port,
        'DATABASE_URL': 'postgres://tapledger:%s@127.0.0.1:%d/tapledger' % (pg_pw, a.pgport),
        'JWT_SECRET': secrets.token_hex(32),
        'INTELLIGENCE_PROVIDER': 'mock', 'BILLING_PROVIDER': 'none', 'PUSH_PROVIDER': 'none', 'EMAIL_PROVIDER': 'none',
        'PAID_PLANS_VISIBLE': 'false',
    }
    envp = src / '.env'
    fd = os.open(envp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as f:
        f.write(''.join('%s=%s\n' % kv for kv in env_lines.items()))
    os.chmod(envp, 0o600)
    benv = dict(os.environ, PATH='%s:%s' % (Path(a.bun).parent, os.environ.get('PATH', '')), BUN_INSTALL_CACHE_DIR=str(HOME / 'tl/bun-cache'),
                DO_NOT_TRACK='1')
    for k in env_lines:
        benv.pop(k, None)
    if not (src / 'node_modules').exists():
        r = subprocess.run([a.bun, 'install', '--frozen-lockfile'], cwd=src, env=benv, stdout=log, stderr=subprocess.STDOUT)
        if r.returncode:
            return {'ok': False, 'error': 'bun install rc=%d (WORK/setup.log)' % r.returncode}
    r = subprocess.run([a.bun, 'run', 'db:setup'], cwd=src, env=benv, capture_output=True, text=True)
    log.write(redact(r.stdout + r.stderr, [password, pg_pw, env_lines['JWT_SECRET']]) + '\n')
    log.flush()
    if r.returncode:
        return {'ok': False, 'error': 'db:setup rc=%d (WORK/setup.log)' % r.returncode}
    api_log = open(work / 'api.log', 'w')
    p = subprocess.Popen([a.bun, str(LAUNCHER)], cwd=src, env=dict(benv, TL_SERVER=str(src / 'apps/api/src/server.ts')),
                         stdout=api_log, stderr=subprocess.STDOUT, start_new_session=True)
    pg_pid = int((work / 'pgdata/postmaster.pid').read_text().split()[0])
    (work / 'pids.json').write_text(json.dumps({'api': p.pid, 'postgres': pg_pid}))
    url = 'http://127.0.0.1:%d/health' % a.port
    health = None
    for _ in range(120):
        if p.poll() is not None:
            return {'ok': False, 'error': 'api exited rc=%s (WORK/api.log)' % p.returncode}
        try:
            with urllib.request.urlopen(url, timeout=2) as resp:
                health = resp.status
                break
        except OSError:
            time.sleep(0.5)
    if health != 200:
        return {'ok': False, 'error': 'api not healthy at %s' % url}
    sp = work / 'secrets.json'
    fd = os.open(sp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as f:
        json.dump({'email': email, 'password': password}, f)
    listen = [l.split()[3] for l in subprocess.run(['ss', '-ltnH', 'sport = :%d or sport = :%d' % (a.port, a.pgport)],
                                                    capture_output=True, text=True).stdout.splitlines() if len(l.split()) > 3]
    return {'ok': True, 'api': 'http://127.0.0.1:%d' % a.port, 'health': health, 'secrets': str(sp),
            'pids': {'api': p.pid, 'postgres': pg_pid}, 'listen': sorted(set(listen)),
            'seconds': round(time.time() - t0, 1)}


def down(a):
    work, src = Path(a.work), Path(a.src)
    out = {'ok': True, 'stopped': []}
    try:
        pids = json.loads((work / 'pids.json').read_text())
    except (OSError, ValueError):
        pids = {}
    if pids.get('api') and alive(pids['api']):
        os.kill(pids['api'], signal.SIGTERM)
        for _ in range(20):
            if not alive(pids['api']):
                break
            time.sleep(0.25)
        if alive(pids['api']):
            os.kill(pids['api'], signal.SIGKILL)
        out['stopped'].append('api')
    if (work / 'pgdata/postmaster.pid').exists():
        subprocess.run([str(Path(a.pgbin) / 'pg_ctl'), '-D', str(work / 'pgdata'), '-m', 'fast', '-w', 'stop'],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=pg_env(a))
        out['stopped'].append('postgres')
    for p in (work / 'pgdata', work / 'sock'):
        shutil.rmtree(p, ignore_errors=True)
    for p in (work / 'secrets.json', work / 'pids.json', work / '.pgpw', src / '.env'):
        try:
            p.unlink()
        except FileNotFoundError:
            pass
    out['pgdata_deleted'] = not (work / 'pgdata').exists()
    return out


def has_transaction(a):
    """The seeded demo account's ledger, read back from the local API: ok when a transaction with this amount exists."""
    creds = json.loads((Path(a.work) / 'secrets.json').read_text())
    base = 'http://127.0.0.1:%d' % a.port
    req = urllib.request.Request(base + '/v1/auth/login', data=json.dumps(creds).encode(), headers={'content-type': 'application/json'})
    with urllib.request.urlopen(req, timeout=10) as r:
        token = json.load(r)['accessToken']
    with urllib.request.urlopen(urllib.request.Request(base + '/v1/transactions?limit=100', headers={'authorization': 'Bearer ' + token}), timeout=10) as r:
        items = json.load(r).get('items') or []
    want = float(a.arg)
    hits = [t for t in items if abs(float(t.get('amount') or 0) - want) < 0.005 and (not a.source or t.get('source') == a.source)]
    return {'ok': bool(hits), 'transactions': len(items), 'matches': [{k: t.get(k) for k in ('amount', 'currency', 'categoryId', 'source', 'type')} for t in hits]}


def status(a):
    work = Path(a.work)
    try:
        pids = json.loads((work / 'pids.json').read_text())
    except (OSError, ValueError):
        pids = {}
    return {'ok': True, 'pids': pids, 'alive': {k: alive(v) for k, v in pids.items()}, 'pgdata': (work / 'pgdata').exists()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['up', 'down', 'status', 'has-transaction'])
    ap.add_argument('arg', nargs='?')
    ap.add_argument('--source')
    ap.add_argument('--work', default=str(D_WORK))
    ap.add_argument('--src', default=str(D_SRC))
    ap.add_argument('--bun', default=str(D_BUN))
    ap.add_argument('--pgbin', default=str(D_PG))
    ap.add_argument('--port', type=int, default=3000)
    ap.add_argument('--pgport', type=int, default=5433)
    a = ap.parse_args()
    out = {'up': up, 'down': down, 'status': status, 'has-transaction': has_transaction}[a.cmd](a)
    print(json.dumps(out), flush=True)
    sys.exit(0 if out.get('ok') else 1)


if __name__ == '__main__':
    main()
