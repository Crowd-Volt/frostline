#!/usr/bin/env python3
"""GoToSocial local backend fixture for the scoreboard (lab 4 turn 29, L4-0124): a Mastodon-API server for Mastodon and
Ice Cubes, founder-approved 2026-11-09 with throwaway accounts.

  backend.py up      [--work DIR] [--gts BIN]
  backend.py down    [--work DIR]
  backend.py status  [--work DIR]
  backend.py has-status TEXT      (ok when the seeded account has a status containing TEXT, read from the local database)

up:   a fresh WORK (mode 0700):
      - a lab-only CA (CN "FROSTLINE LAB CA", 2 days) and a server certificate for localhost / 127.0.0.1 signed by it. The CA's
        private key is deleted right after signing, so nothing else can ever be issued under a root the device trusts.
        WORK/ca.pem is returned as `trust_roots`: the runner adds it with `frostline trust add-root` (and removes it at down).
      - one throwaway account (random username suffix and password) created with GoToSocial's admin CLI before the server
        starts; its email and password are written only to WORK/secrets.json (0600), for `type: {"secret": ...}` steps.
      - GoToSocial on https://localhost (127.0.0.1:443 only; the binary needs cap_net_bind_service). host "localhost" because
        Mastodon clients build URLs from the bare domain (URLComponents.host: a host:port is not a host).
      - never federated and never connected to another server: federation mode allowlist with an empty allowlist, and the
        HTTP client refuses every address (block-ips 0.0.0.0/0, ::/0). Registrations closed. No SMTP, no OIDC.
down: stops the server by its recorded PID and deletes WORK (database, media, keys, secrets).

Prints one JSON line. Credentials are never printed."""
import argparse, hashlib, json, os, re, secrets, shutil, signal, socket, sqlite3, ssl, subprocess, sys, time, urllib.request
from pathlib import Path

HOME = Path.home()
D_WORK = HOME / '.cache/frostline-fixtures/gotosocial'
D_GTS = HOME / '.local/opt/gotosocial-0.22.3/gotosocial'
GTS_SHA256 = None   # set by --pin or FROSTLINE_GTS_SHA256; the release tarball was checked against its checksums.txt
HOST, PORT = '127.0.0.1', 443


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
    """nothing listens on 127.0.0.1:PORT (a connect test: a user cannot bind-test a port below 1024)"""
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
    st = work / 'state.json'
    try:
        pid = json.loads(st.read_text()).get('pid')
    except (OSError, ValueError):
        pid = None
    stopped = None
    if pid and alive(pid):
        try:
            argv = Path('/proc/%d/cmdline' % pid).read_bytes()
        except OSError:
            argv = b''
        if b'gotosocial' in argv and str(work).encode() in argv:   # exact process: our binary with our config
            os.kill(pid, signal.SIGTERM)
            for _ in range(100):
                if not alive(pid):
                    break
                time.sleep(0.1)
            if alive(pid):
                os.kill(pid, signal.SIGKILL)
            stopped = pid
    return stopped


def openssl(*args, cwd):
    subprocess.run(['openssl'] + list(args), cwd=cwd, check=True, capture_output=True, timeout=60)


def make_certs(work):
    openssl('req', '-x509', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1', '-nodes', '-keyout', 'ca.key',
            '-out', 'ca.pem', '-days', '2', '-subj', '/CN=FROSTLINE LAB CA', '-utf8',
            '-addext', 'basicConstraints=critical,CA:TRUE', '-addext', 'keyUsage=critical,keyCertSign,cRLSign', cwd=work)
    openssl('req', '-newkey', 'ec', '-pkeyopt', 'ec_paramgen_curve:prime256v1', '-nodes', '-keyout', 'server.key',
            '-out', 'server.csr', '-subj', '/CN=localhost', cwd=work)
    (work / 'server.ext').write_text('subjectAltName=DNS:localhost,IP:127.0.0.1\nbasicConstraints=CA:FALSE\n'
                                     'keyUsage=critical,digitalSignature\nextendedKeyUsage=serverAuth\n')
    openssl('x509', '-req', '-in', 'server.csr', '-CA', 'ca.pem', '-CAkey', 'ca.key', '-set_serial',
            '0x' + secrets.token_hex(8), '-out', 'server.pem', '-days', '2', '-extfile', 'server.ext', cwd=work)
    (work / 'ca.key').unlink()   # no further certificate can be issued under this root
    for n in ('server.csr', 'server.ext'):
        (work / n).unlink()
    os.chmod(work / 'server.key', 0o600)


def config(work, gts):
    web = gts.parent / 'web'
    (work / 'storage').mkdir()
    (work / 'config.yaml').write_text('\n'.join([
        'host: "%s"' % HOST, 'protocol: "https"', 'bind-address: "127.0.0.1"', 'port: %d' % PORT,
        'db-type: "sqlite"', 'db-address: "%s"' % (work / 'sqlite.db'),
        'storage-local-base-path: "%s"' % (work / 'storage'),
        'web-template-base-dir: "%s/template/"' % web, 'web-asset-base-dir: "%s/assets/"' % web,
        'tls-certificate-chain: "%s"' % (work / 'server.pem'), 'tls-certificate-key: "%s"' % (work / 'server.key'),
        'letsencrypt-enabled: false', 'accounts-registration-open: false', 'instance-federation-mode: "allowlist"',
        'instance-inject-mastodon-version: true', 'advanced-rate-limit-requests: 0', 'log-level: "info"', 'log-client-ip: false',
        'http-client:', '  allow-ips: []', '  block-ips: ["0.0.0.0/0", "::/0"]', '']))


def admin(gts, work, *args):
    p = subprocess.run([str(gts), '--config-path', str(work / 'config.yaml'), 'admin'] + list(args), cwd=work,
                       capture_output=True, text=True, timeout=120)
    return p.returncode


def up(a):
    work, gts = Path(a.work), Path(a.gts)
    if not gts.is_file():
        return out(ok=False, error='no GoToSocial binary at %s' % gts)
    pin = a.pin or os.environ.get('FROSTLINE_GTS_SHA256') or GTS_SHA256
    digest = hashlib.sha256(gts.read_bytes()).hexdigest()
    if pin and digest != pin:
        return out(ok=False, error='GoToSocial binary differs from its pin')
    stop(work)
    shutil.rmtree(work, ignore_errors=True)
    if not port_free(PORT):
        return out(ok=False, error='127.0.0.1:%d is busy' % PORT)
    work.mkdir(parents=True, mode=0o700)
    os.chmod(work, 0o700)
    t = time.time()
    make_certs(work)
    config(work, gts)
    user = 'frosty' + secrets.token_hex(3)
    cred = {'username': user, 'email': '%s@frostline.test' % user, 'password': 'Fl-' + secrets.token_urlsafe(18),
            'domain': HOST}
    sp = work / 'secrets.json'
    fd = os.open(sp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as f:
        json.dump({k: cred[k] for k in ('email', 'password')}, f)
    ctx = ssl.create_default_context(cafile=str(work / 'ca.pem'))

    def serve():
        log = open(work / 'server.log', 'ab')
        p = subprocess.Popen([str(gts), '--config-path', str(work / 'config.yaml'), 'server', 'start'], cwd=work, stdout=log,
                             stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
        (work / 'state.json').write_text(json.dumps({'pid': p.pid, 'started': time.time()}))
        for _ in range(240):
            if p.poll() is not None:
                return None, 'GoToSocial exited (%s); see %s' % (p.returncode, work / 'server.log')
            try:
                req = urllib.request.Request('https://%s/api/v1/instance' % HOST, headers={'Accept': 'application/json'})
                inst = json.loads(urllib.request.urlopen(req, context=ctx, timeout=5).read())
                if inst.get('uri'):
                    return inst, None
            except (OSError, ValueError):
                pass
            time.sleep(0.5)
        stop(work)
        return None, 'no /api/v1/instance within 120 s'

    # GoToSocial creates its instance application on its first start; accounts can only be created after that
    inst, err = serve()
    if err:
        return out(ok=False, error=err)
    stop(work)
    if admin(gts, work, 'account', 'create', '--username', user, '--email', cred['email'], '--password', cred['password']) or \
            admin(gts, work, 'account', 'confirm', '--username', user):
        return out(ok=False, error='admin account create/confirm failed')
    inst, err = serve()
    if err:
        return out(ok=False, error=err)
    listen = sorted({l.split()[3] for l in subprocess.run(['ss', '-ltnH'], capture_output=True, text=True).stdout.splitlines()
                     if l.split()[3].endswith(':%d' % PORT)})
    return out(ok=True, api='https://%s' % HOST, listen=listen, secrets=str(sp), trust_roots=[str(work / 'ca.pem')],
               account=user, version=inst.get('version'), gts_sha256=digest[:16], seconds=round(time.time() - t, 1))


def down(a):
    work = Path(a.work)
    pid = stop(work)
    shutil.rmtree(work, ignore_errors=True)
    return out(ok=True, stopped=pid, data_deleted=not work.exists(), port_free=port_free(PORT))


def status(a):
    work = Path(a.work)
    try:
        pid = json.loads((work / 'state.json').read_text()).get('pid')
    except (OSError, ValueError):
        pid = None
    return out(ok=bool(pid and alive(pid)), pid=pid, port_free=port_free(PORT))


def has_status(a):
    """lab 4 L4-0142: polls up to --wait seconds (default 0: one read), as has-oauth does"""
    db = Path(a.work) / 'sqlite.db'
    if not db.exists():
        return out(ok=False, error='fixture not up')
    end, polls = time.time() + max(0.0, float(a.wait or 0)), 0
    while True:
        polls += 1
        con = sqlite3.connect('file:%s?mode=ro' % db, uri=True, timeout=10)
        try:
            cols = [r[1] for r in con.execute('PRAGMA table_info(statuses)')]
            col = 'text' if 'text' in cols else 'content'
            local = 'local = 1 AND ' if 'local' in cols else ''   # lab 4 L4-0137: GoToSocial 0.22 has no statuses.local
            n = con.execute('SELECT COUNT(*) FROM statuses WHERE %s%s LIKE ?' % (local, col), ('%' + a.text + '%',)).fetchone()[0]
        finally:
            con.close()
        if n > 0 or time.time() >= end:
            return out(ok=n > 0, matches=n, polls=polls)
        time.sleep(1.0)


def oauth_mark(a):
    """lab 4 L4-0137: remember where WORK/server.log ends now, under NAME, so `has-oauth --want signin --since NAME` counts only
    later requests (apps share one fixture in a scoreboard run)."""
    log = Path(a.work) / 'server.log'
    if not log.exists():
        return out(ok=False, error='fixture not up')
    (Path(a.work) / ('oauth-mark-%s' % re.sub(r'[^A-Za-z0-9_-]', '', a.text or 'default'))).write_text(str(log.stat().st_size))
    return out(ok=True, mark=a.text)


DIAG = {}


def app_tokens(work, name):
    """tokens issued to OAuth applications whose name contains NAME (GoToSocial's database, read-only); None if unreadable"""
    db = Path(work) / 'sqlite.db'
    if not db.exists():
        return None
    con = sqlite3.connect('file:%s?mode=ro' % db, uri=True, timeout=10)
    try:
        tc = {r[1] for r in con.execute('PRAGMA table_info(tokens)')}
        ac = {r[1] for r in con.execute('PRAGMA table_info(applications)')}
        if not {'client_id', 'access'} <= tc or not {'client_id', 'name'} <= ac:
            return None
        key = ' OR '.join('p.%s = t.client_id' % c for c in ('client_id', 'id') if c in ac)
        n = con.execute("SELECT COUNT(*) FROM tokens t JOIN applications p ON (%s) "
                        "WHERE t.access != '' AND p.name LIKE ?" % key, ('%' + name + '%',)).fetchone()[0]
        DIAG.update(app_names=sorted({r[0] for r in con.execute('SELECT name FROM applications')}),
                    tokens_total=con.execute('SELECT COUNT(*) FROM tokens').fetchone()[0],
                    tokens_with_access=con.execute("SELECT COUNT(*) FROM tokens WHERE access != ''").fetchone()[0],
                    app_cols=sorted(ac))
        return n
    finally:
        con.close()


def has_oauth(a):
    """lab 4 L4-0137: the server's side of an OAuth sign-in through the app's web sheet. Polls up to --wait seconds.
    `--want signin [--since MARK]`: the sign-in form was posted and accepted (302), read from WORK/server.log request lines
    (method, status, path only) after the mark. `--want token --app NAME`: GoToSocial issued an access token to the OAuth
    application named like NAME (its database), so the app, not another one in the same run, finished the flow. Without --app,
    any verify_credentials 200 after the mark counts."""
    pats = {'signin': re.compile(r'method=POST statusCode=302 uri=/auth/sign_in'),
            'token': re.compile(r'statusCode=200 uri=/api/v1/accounts/verify_credentials')}
    work = Path(a.work)
    try:
        off = int((work / ('oauth-mark-%s' % re.sub(r'[^A-Za-z0-9_-]', '', a.since))).read_text()) if a.since else 0
    except (OSError, ValueError):
        off = 0
    end = time.time() + a.wait
    while True:
        try:
            with open(work / 'server.log', 'rb') as f:
                f.seek(off)
                text = f.read().decode(errors='replace')
        except OSError:
            return out(ok=False, error='fixture not up')
        n = {k: len(p.findall(text)) for k, p in pats.items()}
        tokens = app_tokens(work, a.app) if a.app else None
        ok = (tokens or 0) > 0 if (a.want == 'token' and a.app) else n[a.want] > 0
        if ok or time.time() >= end:
            return out(ok=ok, want=a.want, signin_302=n['signin'], verify_credentials_200=n['token'],
                       **({'app_tokens': tokens, 'db': DIAG} if a.app else {}))
        time.sleep(1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['up', 'down', 'status', 'has-status', 'has-oauth', 'oauth-mark'])
    ap.add_argument('text', nargs='?')
    ap.add_argument('--work', default=str(D_WORK))
    ap.add_argument('--gts', default=str(D_GTS))
    ap.add_argument('--pin')
    ap.add_argument('--want', choices=['signin', 'token'], default='token')
    ap.add_argument('--wait', type=float, default=0)
    ap.add_argument('--since', help='has-oauth: count log lines after this oauth-mark')
    ap.add_argument('--app', help='has-oauth --want token: the OAuth application name (database check)')
    a = ap.parse_args()
    if a.cmd == 'has-status' and not a.text:
        return out(ok=False, error='has-status needs TEXT')
    return {'up': up, 'down': down, 'status': status, 'has-status': has_status, 'has-oauth': has_oauth, 'oauth-mark': oauth_mark}[a.cmd](a)


if __name__ == '__main__':
    sys.exit(main())
