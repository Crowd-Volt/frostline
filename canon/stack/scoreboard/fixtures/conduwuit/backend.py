#!/usr/bin/env python3
"""continuwuity (conduwuit) local Matrix homeserver fixture for Element X (lab 4 turn 31, L4-0127), founder-approved
2026-11-09 with a throwaway account.

  backend.py up | down | status
  backend.py has-message TEXT   (ok when a room the seeded account is in holds a message containing TEXT)
  backend.py selftest           (server side only: create a room and send a message as the seeded account, then read it)

up:   a fresh WORK (mode 0700):
      - a lab-only CA (CN "FROSTLINE LAB CA", 2 days) and a server certificate for localhost / 127.0.0.1. The CA key is
        deleted right after signing. WORK/ca.pem is returned as `trust_roots` (`frostline trust add-root` for the run).
      - continuwuity 26.9.1 (the release binary, byte-identical to the one in the release's content-addressed OCI image)
        on https://localhost:8448, 127.0.0.1 only, server_name "localhost". allow_federation = false, no trusted key
        servers, no announcement checks, outbound requests denied for every address (ip_range_denylist 0.0.0.0/0, ::/0).
      - the outbound guard (fixtures/_lib/netguard.c, LD_PRELOAD) as a second wall; the fixture stops the server if the
        guard is not mapped in it.
      - one throwaway account (random name and password) registered through the client API with a random registration
        token. Name, password, token and the account's access token go only to WORK/secrets.json (0600).
down: stops the server by its recorded PID (exact argv) and deletes WORK.

Prints one JSON line. Credentials are never printed."""
import argparse, json, os, secrets, shutil, signal, socket, ssl, subprocess, sys, time, urllib.error, urllib.parse, urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / '_lib'))
import guard  # noqa: E402
import labca  # noqa: E402

HOME = Path.home()
D_WORK = HOME / '.cache/frostline-fixtures/conduwuit'
D_BIN = HOME / '.local/opt/continuwuity-26.9.1/conduwuit'
PIN = '98b12d0f0b1be28efb627b90ccac5988af7d5601694ddc84eebc56c0509db980'   # = the image's /sbin/conduwuit (sha256)
PORT = 8448
BASE = 'https://localhost:%d' % PORT
# lab 4 L4-0138: continuwuity serves plain HTTP on UPSTREAM (loopback) behind front.py, which terminates TLS on PORT and hides
# the OAuth server metadata, so Element X signs in with the homeserver's password flow (TRIAGE #20). FL_CONDUWUIT_OAUTH=1 = as
# before: continuwuity's own TLS on PORT, its OAuth issuer advertised.
UPSTREAM = 8449
OAUTH = os.environ.get('FL_CONDUWUIT_OAUTH') == '1'


def out(**kw):
    print(json.dumps(kw), flush=True)
    return 0 if kw.get('ok') else 1


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def port_free(port):
    s = socket.socket()
    s.settimeout(1)
    try:
        s.connect(('127.0.0.1', port))
        return False
    except OSError:
        return True
    finally:
        s.close()


def stop(work):
    try:
        front = json.loads((work / 'state.json').read_text()).get('front_pid')
    except (OSError, ValueError):
        front = None
    if front and alive(front):   # L4-0138: our front.py with this WORK (exact argv)
        try:
            argv = Path('/proc/%d/cmdline' % front).read_bytes()
        except OSError:
            argv = b''
        if b'front.py' in argv and str(work).encode() in argv:
            os.kill(front, signal.SIGTERM)
    try:
        pid = json.loads((work / 'state.json').read_text()).get('pid')
    except (OSError, ValueError):
        pid = None
    if pid and alive(pid):
        try:
            argv = Path('/proc/%d/cmdline' % pid).read_bytes()
        except OSError:
            argv = b''
        if b'conduwuit' in argv and str(work).encode() in argv:   # exact process: our binary with our config
            os.kill(pid, signal.SIGTERM)
            for _ in range(150):
                if not alive(pid):
                    break
                time.sleep(0.1)
            if alive(pid):
                os.kill(pid, signal.SIGKILL)
            return pid
    return None


def api(ctx, method, path, body=None, token=None, timeout=20):
    req = urllib.request.Request(BASE + path, data=json.dumps(body).encode() if body is not None else None, method=method,
                                 headers=dict({'Content-Type': 'application/json'},
                                              **({'Authorization': 'Bearer ' + token} if token else {})))
    try:
        with urllib.request.urlopen(req, context=ctx, timeout=timeout) as r:
            return r.status, json.loads(r.read() or b'{}')
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b'{}')
        except ValueError:
            return e.code, {}


def config(work, reg_token):
    (work / 'reg_token').write_text(reg_token)
    os.chmod(work / 'reg_token', 0o600)
    (work / 'conduwuit.toml').write_text('\n'.join([
        '[global]', 'server_name = "localhost"', 'address = ["127.0.0.1"]', 'port = %d' % (PORT if OAUTH else UPSTREAM),
        'database_path = "%s"' % (work / 'db'), 'allow_federation = false', 'allow_registration = true',
        'registration_token_file = "%s"' % (work / 'reg_token'), 'allow_announcements_check = false',
        'trusted_servers = []', 'query_trusted_key_servers_first = false', 'allow_public_room_directory_over_federation = false',
        'allow_outgoing_presence = false', 'allow_device_name_federation = false', 'url_preview_domain_explicit_allowlist = []',
        'ip_range_denylist = ["0.0.0.0/0", "::/0"]', 'new_user_displayname_suffix = ""', 'log = "info"',
        'rocksdb_log_stderr = false', 'startup_netburst = false',
        ''] + (['[global.tls]', 'certs = "%s"' % (work / 'server.pem'), 'key = "%s"' % (work / 'server.key'), 'dual_protocol = false',
               ''] if OAUTH else []) + ['[global.well_known]', 'client = "%s"' % BASE, '']))


def up(a):
    work, binp = Path(a.work), Path(a.bin)
    if not binp.is_file():
        return out(ok=False, error='no continuwuity binary at %s' % binp)
    import hashlib
    digest = hashlib.sha256(binp.read_bytes()).hexdigest()
    if digest != PIN:
        return out(ok=False, error='continuwuity binary differs from its pin')
    stop(work)
    shutil.rmtree(work, ignore_errors=True)
    if not port_free(PORT) or (not OAUTH and not port_free(UPSTREAM)):
        return out(ok=False, error='127.0.0.1:%d or :%d is busy' % (PORT, UPSTREAM))
    t = time.time()
    work.mkdir(parents=True, mode=0o700)
    os.chmod(work, 0o700)
    labca.make(work)
    reg_token = secrets.token_urlsafe(24)
    config(work, reg_token)
    so = guard.build(work)
    env = guard.guarded_env(work, so, {k: v for k, v in os.environ.items() if k in ('PATH', 'LANG', 'HOME', 'USER', 'TZ')})
    env['LD_LIBRARY_PATH'] = str(binp.parent / 'lib')   # liburing2 (Ubuntu package, unpacked user-local)
    env['CONDUWUIT_CONFIG'] = str(work / 'conduwuit.toml')
    log = open(work / 'server.log', 'ab')
    p = subprocess.Popen([str(binp), '--config', str(work / 'conduwuit.toml')], cwd=work, env=env, stdout=log,
                         stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    front = None
    if not OAUTH:   # L4-0138
        front = subprocess.Popen([sys.executable, '-I', str(Path(__file__).resolve().parent / 'front.py'), str(work), str(PORT), str(UPSTREAM)],
                                 cwd=work, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    (work / 'state.json').write_text(json.dumps({'pid': p.pid, 'front_pid': front.pid if front else None, 'started': time.time()}))
    ctx = ssl.create_default_context(cafile=str(work / 'ca.pem'))
    versions = None
    for _ in range(240):
        if p.poll() is not None:
            return out(ok=False, error='continuwuity exited (%s); see %s' % (p.returncode, work / 'server.log'))
        try:
            code, versions = api(ctx, 'GET', '/_matrix/client/versions', timeout=5)
            if code == 200:
                break
        except OSError:
            pass
        time.sleep(0.5)
    else:
        stop(work)
        return out(ok=False, error='no /_matrix/client/versions within 120 s')
    if not guard.loaded(p.pid, so):
        stop(work)
        return out(ok=False, error='outbound guard not loaded in continuwuity; stopped')
    listen = sorted({l.split()[3] for l in subprocess.run(['ss', '-ltnH'], capture_output=True, text=True).stdout.splitlines()
                     if l.split()[3].endswith(':%d' % PORT)})
    if not OAUTH:
        listen += sorted({l.split()[3] for l in subprocess.run(['ss', '-ltnH'], capture_output=True, text=True).stdout.splitlines()
                          if l.split()[3].endswith(':%d' % UPSTREAM)})
    if any(not x.startswith('127.0.0.1:') for x in listen):
        stop(work)
        return out(ok=False, error='continuwuity listens beyond loopback: %s; stopped' % listen)
    user = 'frosty' + secrets.token_hex(3)
    pw = 'Fl-' + secrets.token_urlsafe(15)
    # a fresh server admits its first account only with a one-time token it generates and logs; read it (never printed)
    first = None
    for _ in range(20):
        import re
        m = re.search(rb'using the registration token\s+(?:\x1b\[[0-9;]*m)*([A-Za-z0-9_-]{8,})', (work / 'server.log').read_bytes())
        if m:
            first = m.group(1).decode()
            break
        time.sleep(0.5)
    code, r = api(ctx, 'POST', '/_matrix/client/v3/register', {'username': user, 'password': pw})
    sess = r.get('session')
    code, r = api(ctx, 'POST', '/_matrix/client/v3/register', {'username': user, 'password': pw, 'initial_device_display_name':
                                                                 'frostline-fixture', 'auth': {'type': 'm.login.registration_token',
                                                                                               'token': first or reg_token, 'session': sess}})
    if code != 200 or not r.get('access_token'):
        stop(work)
        return out(ok=False, error='registration failed (%s %s)' % (code, r.get('errcode')))
    sp = work / 'secrets.json'
    fd = os.open(sp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as f:
        json.dump({'username': user, 'password': pw, 'user_token': r['access_token'], 'registration_token': reg_token,
                   'first_user_token': first or ''}, f)
    unstable = (versions or {}).get('unstable_features') or {}
    if not OAUTH:
        code, _ = api(ctx, 'GET', '/_matrix/client/v1/auth_metadata', timeout=5)
        if code != 404:
            stop(work)
            return out(ok=False, error='the front did not hide the OAuth metadata (%s); stopped' % code)
    return out(ok=True, api=BASE, listen=listen, oauth_metadata=OAUTH, secrets=str(sp), trust_roots=[str(work / 'ca.pem')], account='@%s:localhost' % user,
               sliding_sync=bool(unstable.get('org.matrix.simplified_msc3575')), versions=(versions or {}).get('versions', [])[-2:],
               guard_loaded=True, blocked=guard.blocked(work), bin_sha256=digest[:16], seconds=round(time.time() - t, 1))


def _ctx_token(work):
    sec = json.loads((work / 'secrets.json').read_text())
    return ssl.create_default_context(cafile=str(work / 'ca.pem')), sec['user_token']


def has_message(a):
    work = Path(a.work)
    try:
        ctx, tok = _ctx_token(work)
    except (OSError, ValueError, KeyError):
        return out(ok=False, error='fixture not up')
    code, r = api(ctx, 'GET', '/_matrix/client/v3/joined_rooms', token=tok)
    rooms = r.get('joined_rooms') or []
    hits, own = 0, 0
    for rid in rooms:
        q = urllib.parse.quote(rid, safe='')
        _, st = api(ctx, 'GET', '/_matrix/client/v3/rooms/%s/state/m.room.create' % q, token=tok)
        _, msgs = api(ctx, 'GET', '/_matrix/client/v3/rooms/%s/messages?dir=b&limit=50' % q, token=tok)
        mine = (st.get('creator') or '').startswith('@frosty') or any(
            e.get('type') == 'm.room.create' and (e.get('sender') or '').startswith('@frosty') for e in msgs.get('chunk') or [])
        own += bool(mine)
        hits += sum(1 for e in msgs.get('chunk') or [] if e.get('type') == 'm.room.message'
                    and a.text in ((e.get('content') or {}).get('body') or ''))
    return out(ok=hits > 0, rooms=len(rooms), rooms_created_by_account=own, matches=hits)


def selftest(a):
    work = Path(a.work)
    try:
        ctx, tok = _ctx_token(work)
    except (OSError, ValueError, KeyError):
        return out(ok=False, error='fixture not up')
    code, r = api(ctx, 'POST', '/_matrix/client/v3/createRoom', {'name': 'Frostline selftest', 'preset': 'private_chat'}, token=tok)
    if code != 200:
        return out(ok=False, error='createRoom %s %s' % (code, r.get('errcode')))
    q = urllib.parse.quote(r['room_id'], safe='')
    code, r2 = api(ctx, 'PUT', '/_matrix/client/v3/rooms/%s/send/m.room.message/fl%d' % (q, time.time()),
                   {'msgtype': 'm.text', 'body': 'Frostline selftest message'}, token=tok)
    if code != 200:
        return out(ok=False, error='send %s %s' % (code, r2.get('errcode')))
    a.text = 'Frostline selftest message'
    return has_message(a)


def down(a):
    work = Path(a.work)
    blocked = guard.blocked(work)
    pid = stop(work)
    shutil.rmtree(work, ignore_errors=True)
    return out(ok=True, stopped=pid, data_deleted=not work.exists(), port_free=port_free(PORT) and port_free(UPSTREAM), blocked_outbound=blocked)


def status(a):
    work = Path(a.work)
    try:
        pid = json.loads((work / 'state.json').read_text()).get('pid')
    except (OSError, ValueError):
        pid = None
    return out(ok=bool(pid and alive(pid)), pid=pid, port_free=port_free(PORT), blocked=guard.blocked(work))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['up', 'down', 'status', 'has-message', 'selftest'])
    ap.add_argument('text', nargs='?')
    ap.add_argument('--work', default=str(D_WORK))
    ap.add_argument('--bin', default=str(D_BIN))
    a = ap.parse_args()
    if a.cmd == 'has-message' and not a.text:
        return out(ok=False, error='has-message needs TEXT')
    return {'up': up, 'down': down, 'status': status, 'has-message': has_message, 'selftest': selftest}[a.cmd](a)


if __name__ == '__main__':
    sys.exit(main())
