#!/usr/bin/env python3
"""ownCloud Infinite Scale (oCIS) for the ownCloud iOS app (wave 5, lab 4 turn 48, L4-0147).

  backend.py up | down | status
  backend.py has-file NAME        ok when a file named NAME is in the user's personal space (WebDAV, walked 3 levels deep)

Install (user-local, turn 48): the release binary ocis-8.2.3-linux-arm64 (checked against its .sha256) in ~/.local/opt/ocis-8.2.3.

up:   a fresh WORK (0700): a lab-only CA and a 127.0.0.1 certificate (labca.make, the CA key deleted after signing; returned as
      trust_roots, so run.py adds it to the device's user trust store for the run); `ocis init` (random admin password) into
      WORK/config; `ocis server` with every data path in WORK, the proxy on https://127.0.0.1:9200 only (OCIS_URL the same),
      basic auth on (PROXY_ENABLE_BASIC_AUTH, so a client can sign in without the OpenID Connect web flow), no demo users, and
      internal TLS checks off (OCIS_INSECURE: the services reach the proxy through the lab certificate). One throwaway user
      (random name and password) is created through the Graph API with the admin account, and its personal space is provisioned
      by one request as that user. Both accounts exist only in WORK; their credentials are only in WORK/secrets.json (0600:
      username, password, admin_password).
      oCIS is a static Go binary, so the LD_PRELOAD guard cannot reach it: up checks every listener is on loopback and reports
      non-loopback TCP connections of the PID (foreign_conns) at up and down.
down: stops oCIS by its recorded PID (exact argv) and deletes WORK (users, files, the CA).
Prints one JSON line. Credentials are never printed."""
import argparse, base64, json, os, re, shutil, ssl, subprocess, sys, time, urllib.error, urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / '_lib'))
import fx  # noqa: E402
import labca  # noqa: E402

HOME = Path.home()
D_WORK = HOME / '.cache/frostline-fixtures/ocis'
OCIS = HOME / '.local/opt/ocis-8.2.3/ocis'
PORT = 9200
URL = 'https://127.0.0.1:%d' % PORT


def ctx(work):
    return ssl.create_default_context(cafile=str(Path(work) / 'ca.pem'))


def req(work, method, path, user, pw, body=None, headers=None, timeout=30):
    h = {'Authorization': 'Basic ' + base64.b64encode(('%s:%s' % (user, pw)).encode()).decode()}
    data = None
    if body is not None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        h['Content-Type'] = 'application/json' if not isinstance(body, bytes) else 'application/xml'
    h.update(headers or {})
    r = urllib.request.Request(URL + path, data=data, method=method, headers=h)
    try:
        with urllib.request.urlopen(r, timeout=timeout, context=ctx(work)) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


def ocis_env(work):
    w = Path(work)
    return dict(os.environ, OCIS_CONFIG_DIR=str(w / 'config'), OCIS_BASE_DATA_PATH=str(w / 'data'), OCIS_URL=URL, OCIS_INSECURE='true',
                PROXY_HTTP_ADDR='127.0.0.1:%d' % PORT, PROXY_TRANSPORT_TLS_CERT=str(w / 'server.pem'),
                PROXY_TRANSPORT_TLS_KEY=str(w / 'server.key'), PROXY_ENABLE_BASIC_AUTH='true', IDM_CREATE_DEMO_USERS='false',
                OCIS_LOG_LEVEL='warn', OCIS_LOG_FILE=str(w / 'ocis.log'), HOME=str(w))


def up(a):
    work = Path(a.work)
    if not OCIS.is_file():
        return fx.out(ok=False, error='no oCIS binary at %s' % OCIS)
    _stop(work)
    if not fx.port_free(PORT):
        return fx.out(ok=False, error='127.0.0.1:%d is busy' % PORT)
    t = time.time()
    work = fx.fresh_work(work)
    labca.make(work)
    admin_pw, user, pw = fx.new_password(), fx.new_user(), fx.new_password()
    sp = fx.write_secrets(work, {'username': user, 'password': pw, 'admin_password': admin_pw})
    env = ocis_env(work)
    r = subprocess.run([str(OCIS), 'init', '--insecure', 'true', '--config-path', str(work / 'config')], env=dict(env, ADMIN_PASSWORD=admin_pw),
                       capture_output=True, text=True, timeout=120, cwd=str(work))
    if r.returncode:
        shutil.rmtree(work, ignore_errors=True)
        return fx.out(ok=False, error='ocis init rc=%d' % r.returncode)   # its stdout echoes the admin password: never printed
    p = subprocess.Popen([str(OCIS), 'server'], env=env, cwd=str(work), stdout=open(work / 'server.log', 'ab'), stderr=subprocess.STDOUT,
                         stdin=subprocess.DEVNULL, start_new_session=True)
    fx.write_state(work, pid=p.pid)
    end = time.time() + float(a.wait)
    ready = False
    while time.time() < end and p.poll() is None:
        try:
            st, body = req(work, 'GET', '/graph/v1.0/users?$top=1', 'admin', admin_pw, timeout=10)
            ready = st == 200
        except OSError:
            ready = False
        if ready:
            break
        time.sleep(2)
    if not ready:
        _stop(work)
        return fx.out(ok=False, error='oCIS did not answer as admin in %ss (rc %s)' % (a.wait, p.poll()))
    st, body = req(work, 'POST', '/graph/v1.0/users', 'admin', admin_pw,
                   {'onPremisesSamAccountName': user, 'displayName': 'Frosty Lab', 'mail': '%s@lab.invalid' % user,
                    'passwordProfile': {'password': pw}})
    if st not in (200, 201):
        _stop(work)
        return fx.out(ok=False, error='creating the user failed: HTTP %d' % st)
    for _ in range(15):   # the personal space is made on the user's first request
        st, body = req(work, 'GET', '/graph/v1.0/me/drives', user, pw)
        if st == 200 and b'personal' in body:
            break
        time.sleep(2)
    st2, _ = req(work, 'PROPFIND', '/remote.php/dav/files/%s/' % user, user, pw, headers={'Depth': '1'})
    lst = fx.listeners(sorted(set(int(x.rsplit(':', 1)[1]) for x in all_listeners(p.pid))))
    if not fx.loopback_only(lst):
        _stop(work)
        return fx.out(ok=False, error='oCIS listens beyond loopback', listen=lst)
    return fx.out(ok=st2 == 207, api=URL, listen=lst, webdav=st2, personal_space=st == 200, secrets=str(sp),
                  trust_roots=[str(work / 'ca.pem')], foreign=fx.foreign_conns([p.pid]), seconds=round(time.time() - t, 1))


def all_listeners(pid):
    r = subprocess.run(['ss', '-ltnpH'], capture_output=True, text=True)
    return [l.split()[3] for l in r.stdout.splitlines() if 'pid=%d,' % pid in l]


def _stop(work):
    return fx.stop_exact(fx.read_state(work).get('pid'), 'ocis', 'server', grace=20) if (Path(work) / 'state.json').exists() else None


def down(a):
    work = Path(a.work)
    pid = fx.read_state(work).get('pid')
    foreign = fx.foreign_conns([pid]) if pid and fx.alive(pid) else []
    stopped = _stop(work)
    shutil.rmtree(work, ignore_errors=True)
    return fx.out(ok=True, stopped=stopped, foreign_at_down=foreign, data_deleted=not work.exists(), port_free=fx.port_free(PORT))


def status(a):
    st = fx.read_state(Path(a.work))
    return fx.out(ok=fx.alive(st.get('pid')) and not fx.port_free(PORT), pid=st.get('pid'))


def has_file(a):
    work = Path(a.work)
    try:
        s = json.loads((work / 'secrets.json').read_text())
    except (OSError, ValueError):
        return fx.out(ok=False, error='fixture not up')
    user, pw = s['username'], s['password']
    root = '/remote.php/dav/files/%s/' % user
    todo, seen, names = [root], 0, []
    while todo and seen < 60:
        path = todo.pop(0)
        seen += 1
        st, body = req(work, 'PROPFIND', path, user, pw, headers={'Depth': '1'})
        if st != 207:
            continue
        for href in re.findall(rb'<d:href>([^<]+)</d:href>', body):
            h = urllib.request.unquote(href.decode())
            if h.rstrip('/') == path.rstrip('/'):
                continue
            names.append(h.rstrip('/').rsplit('/', 1)[-1])
            if h.endswith('/') and h.count('/') - root.count('/') < 3:
                todo.append(h)
    return fx.out(ok=a.name in names, name=a.name, entries=len(names))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['up', 'down', 'status', 'has-file'])
    ap.add_argument('name', nargs='?')
    ap.add_argument('--work', default=str(D_WORK))
    ap.add_argument('--wait', default=120)
    a = ap.parse_args()
    if a.cmd == 'has-file' and not a.name:
        ap.error('has-file NAME')
    return {'up': up, 'down': down, 'status': status, 'has-file': has_file}[a.cmd](a)


if __name__ == '__main__':
    sys.exit(main())
