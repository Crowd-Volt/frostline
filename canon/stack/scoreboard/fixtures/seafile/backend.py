#!/usr/bin/env python3
"""Seafile Web API stub for the Seafile iOS app (wave 5, lab 4 turn 48, L4-0147). NOT the Seafile server.

  backend.py up | down | status
  backend.py has-file NAME        ok when a file named NAME was uploaded into a library (or is there)

The real server (seaf-server + Seahub on MySQL/MariaDB, or the RPi arm64 build) was judged too heavy for this round (wave 5
PLAN.md: heavy, I; lab 4 has no Docker). This stub answers the Web API v2 / v2.1 calls the iOS client makes for sign-in,
browsing and upload, on http://127.0.0.1:8070 only, from one in-memory library "Wave5" (one folder "Photos", one file
"welcome.txt"):
  POST /api2/auth-token/ (form username, password -> token; anything else 400 "Unable to login with provided credentials."),
  GET /api2/server-info/, /api2/account/info/, /api2/repos/, /api2/repos/<id>/, /api2/repos/<id>/dir/?p=, /api2/repos/<id>/file/?p=
  (a download link), /api2/repos/<id>/upload-link/ and /update-link/, POST /seafhttp/upload-api/<token> (multipart: the file is
  kept under WORK/files), GET /seafhttp/files/<token>/<name>, /api2/starredfiles/, /api2/events/, /api/v2.1/... lists.
  Unknown GETs under /api2/ or /api/v2.1/ answer [] (logged), other methods 404. Every request path (never a header or body)
  goes to WORK/requests.log, so a run shows which calls the app made that the stub does not model.
up:   a fresh WORK (0700); one throwaway account (random email at lab.invalid and password, only in WORK/secrets.json, 0600:
      username, password).
down: stops the stub by PID (exact argv) and deletes WORK.
Prints one JSON line. Credentials are never printed."""
import argparse, hashlib, json, re, secrets, shutil, subprocess, sys, threading, time, urllib.parse, warnings
with warnings.catch_warnings():
    warnings.simplefilter('ignore', DeprecationWarning)
    import cgi   # multipart parsing (Python 3.12 on lab 4; deprecated, still present)
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / '_lib'))
import fx  # noqa: E402

HOME = Path.home()
D_WORK = HOME / '.cache/frostline-fixtures/seafile'
PORT = 8070
BASE = 'http://127.0.0.1:%d' % PORT
REPO = 'f1a7c0de-0000-4000-8000-000000000005'
LOCK = threading.Lock()


def now():
    return int(time.time())


class Store:
    def __init__(self, work):
        self.work = Path(work)
        self.sec = json.loads((self.work / 'secrets.json').read_text())
        self.token = secrets.token_hex(20)
        self.uploads = {}   # upload token -> parent dir
        t = now()
        self.tree = {'/': [{'type': 'dir', 'name': 'Photos', 'mtime': t, 'size': 0},
                           {'type': 'file', 'name': 'welcome.txt', 'mtime': t, 'size': 41}],
                     '/Photos': []}

    def dirents(self, p):
        p = '/' + p.strip('/') if p.strip('/') else '/'
        out = []
        for e in self.tree.get(p, []):
            d = dict(e, id=hashlib.sha1(('%s/%s' % (p, e['name'])).encode()).hexdigest(), permission='rw')
            if e['type'] == 'dir':
                d.pop('size', None)
            out.append(d)
        return out if p in self.tree else None


class H(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *a):
        pass

    def _log(self):
        with open(self.server.work / 'requests.log', 'a') as f:
            f.write('%s %s\n' % (self.command, urllib.parse.urlsplit(self.path).path))

    def _send(self, code, obj=None, raw=None, ctype='application/json', headers=None):
        body = raw if raw is not None else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _authed(self):
        a = self.headers.get('Authorization', '')
        return a.strip() == 'Token %s' % self.server.store.token

    def do_GET(self):
        self._log()
        st = self.server.store
        u = urllib.parse.urlsplit(self.path)
        q = urllib.parse.parse_qs(u.query)
        path = u.path
        if path in ('/api2/ping/', '/api2/server-info/'):
            return self._send(200, 'pong' if path.endswith('ping/') else
                              {'version': '11.0.12', 'encrypted_library_version': 2, 'features': ['seafile-basic', 'file-search']})
        m = re.match(r'^/seafhttp/files/([0-9a-f]+)/(.+)$', path)
        if m:
            name = urllib.parse.unquote(m.group(2))
            f = st.work / 'files' / name
            data = f.read_bytes() if f.is_file() else b'Welcome to the Frostline lab Seafile stub.\n'
            return self._send(200, raw=data, ctype='application/octet-stream')
        if not self._authed():
            return self._send(401, {'detail': 'Invalid token'})
        if path == '/api2/auth/ping/':
            return self._send(200, 'pong')
        if path == '/api2/account/info/':
            return self._send(200, {'email': st.sec['username'], 'name': 'Frosty Lab', 'contact_email': st.sec['username'],
                                    'usage': 41, 'total': 10 ** 10, 'space_usage': '0%', 'login_id': '', 'institution': '',
                                    'is_staff': False, 'avatar_url': '%s/media/avatars/default.png' % BASE})
        if path in ('/api2/repos/', '/api/v2.1/repos/'):
            repo = {'id': REPO, 'repo_id': REPO, 'name': 'Wave5', 'repo_name': 'Wave5', 'type': 'repo', 'permission': 'rw',
                    'encrypted': False, 'mtime': now(), 'last_modified': time.strftime('%Y-%m-%dT%H:%M:%S+00:00', time.gmtime()),
                    'owner': st.sec['username'], 'owner_email': st.sec['username'], 'owner_name': 'Frosty Lab', 'size': 41,
                    'root': '0' * 40, 'head_commit_id': '1' * 40, 'desc': '', 'virtual': False, 'version': 1,
                    'modifier_email': st.sec['username'], 'modifier_name': 'Frosty Lab', 'salt': '', 'magic': '', 'enc_version': 0}
            return self._send(200, [repo] if path.startswith('/api2') else {'repos': [repo]})
        m = re.match(r'^/api2/repos/([^/]+)/(dir|file|upload-link|update-link|file/detail)/$', path)
        if m and m.group(1) == REPO:
            kind, p = m.group(2), (q.get('p') or ['/'])[0]
            if kind == 'dir':
                d = st.dirents(p)
                return self._send(200, d, headers={'oid': hashlib.sha1(p.encode()).hexdigest()}) if d is not None else \
                    self._send(404, {'error_msg': 'Folder %s not found.' % p})
            if kind in ('upload-link', 'update-link'):
                tok = secrets.token_hex(16)
                with LOCK:
                    st.uploads[tok] = '/' + p.strip('/') if p.strip('/') else '/'
                return self._send(200, '%s/seafhttp/upload-api/%s' % (BASE, tok))
            if kind == 'file':
                return self._send(200, '%s/seafhttp/files/%s/%s' % (BASE, secrets.token_hex(8), urllib.parse.quote(p.rsplit('/', 1)[-1])))
            return self._send(200, {'type': 'file', 'name': p.rsplit('/', 1)[-1], 'mtime': now(), 'size': 0, 'id': '0' * 40})
        if path.rstrip('/') == '/api2/repos/%s' % REPO:
            return self._send(200, {'id': REPO, 'name': 'Wave5', 'type': 'repo', 'permission': 'rw', 'encrypted': False, 'mtime': now(),
                                    'owner': st.sec['username'], 'size': 41, 'root': '0' * 40})
        if path.startswith('/api2/') or path.startswith('/api/v2.1/'):
            return self._send(200, [])
        return self._send(404, {'error_msg': 'not found'})

    def do_POST(self):
        self._log()
        st = self.server.store
        u = urllib.parse.urlsplit(self.path)
        n = int(self.headers.get('Content-Length') or 0)
        if u.path == '/api2/auth-token/':
            form = urllib.parse.parse_qs(self.rfile.read(n).decode(errors='replace'))
            ok = (form.get('username') or [''])[0] == st.sec['username'] and (form.get('password') or [''])[0] == st.sec['password']
            return self._send(200, {'token': st.token}) if ok else self._send(400, {'non_field_errors': ['Unable to login with provided credentials.']})
        m = re.match(r'^/seafhttp/(?:upload|update)-api/([0-9a-f]+)$', u.path)
        if m:
            with LOCK:
                parent = st.uploads.pop(m.group(1), None)
            if parent is None:
                self.rfile.read(n)
                return self._send(403, {'error': 'Access denied'})
            env = {'REQUEST_METHOD': 'POST', 'CONTENT_TYPE': self.headers.get('Content-Type', ''), 'CONTENT_LENGTH': str(n)}
            fs = cgi.FieldStorage(fp=self.rfile, headers=self.headers, environ=env)
            item = fs['file'] if 'file' in fs else None
            pdir = fs.getfirst('parent_dir') or parent
            if item is None or not getattr(item, 'filename', None):
                return self._send(400, {'error': 'Invalid file'})
            name = Path(item.filename).name
            data = item.file.read()
            (st.work / 'files').mkdir(exist_ok=True)
            (st.work / 'files' / name).write_bytes(data)
            key = '/' + pdir.strip('/') if pdir.strip('/') else '/'
            with LOCK:
                st.tree.setdefault(key, [])
                st.tree[key] = [e for e in st.tree[key] if e['name'] != name] + [{'type': 'file', 'name': name, 'mtime': now(), 'size': len(data)}]
                with open(st.work / 'uploads.log', 'a') as f:
                    f.write(json.dumps({'dir': key, 'name': name, 'size': len(data)}) + '\n')
            fid = hashlib.sha1(data).hexdigest()
            return self._send(200, raw=fid.encode() if 'ret-json' not in u.query else json.dumps([{'name': name, 'id': fid, 'size': len(data)}]).encode(),
                              ctype='text/plain' if 'ret-json' not in u.query else 'application/json')
        self.rfile.read(n)
        if not self._authed():
            return self._send(401, {'detail': 'Invalid token'})
        return self._send(200, {'success': True})

    def do_DELETE(self):
        self._log()
        return self._send(200 if self._authed() else 401, {'success': True})


def serve(a):
    work = Path(a.work)
    srv = ThreadingHTTPServer(('127.0.0.1', PORT), H)
    srv.work, srv.store = work, Store(work)
    srv.serve_forever()


def up(a):
    work = Path(a.work)
    fx.stop_exact(fx.read_state(work).get('pid'), '_serve', str(work))
    if not fx.port_free(PORT):
        return fx.out(ok=False, error='127.0.0.1:%d is busy' % PORT)
    t = time.time()
    work = fx.fresh_work(work)
    sp = fx.write_secrets(work, {'username': '%s@lab.invalid' % fx.new_user(), 'password': fx.new_password()})
    p = subprocess.Popen([sys.executable, '-I', str(Path(__file__).resolve()), '_serve', '--work', str(work)], stdout=open(work / 'server.log', 'ab'),
                         stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True, cwd=str(work))
    fx.write_state(work, pid=p.pid)
    if not fx.wait_http(BASE + '/api2/ping/', 15, p):
        fx.stop_exact(p.pid, '_serve', str(work))
        return fx.out(ok=False, error='stub did not start')
    (work / 'requests.log').write_text('')
    return fx.out(ok=True, api=BASE, kind='stub (Seafile Web API subset, not the server)', library='Wave5', listen=fx.listeners([PORT]),
                  secrets=str(sp), seconds=round(time.time() - t, 1))


def down(a):
    work = Path(a.work)
    try:
        reqs = sorted(set((work / 'requests.log').read_text().splitlines()))[:80]
    except OSError:
        reqs = None
    pid = fx.stop_exact(fx.read_state(work).get('pid'), '_serve', str(work))
    shutil.rmtree(work, ignore_errors=True)
    return fx.out(ok=True, stopped=pid, requests=reqs, data_deleted=not work.exists(), port_free=fx.port_free(PORT))


def status(a):
    st = fx.read_state(Path(a.work))
    return fx.out(ok=fx.alive(st.get('pid')) and fx.wait_http(BASE + '/api2/ping/', 5) is not None, pid=st.get('pid'))


def has_file(a):
    try:
        ups = [json.loads(l) for l in (Path(a.work) / 'uploads.log').read_text().splitlines() if l.strip()]
    except OSError:
        ups = []
    names = [u['name'] for u in ups]
    return fx.out(ok=a.name in names or any(n.startswith(a.name) for n in names) if a.name != '*' else bool(names),
                  name=a.name, uploads=len(names), uploaded=names[-5:])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['up', 'down', 'status', 'has-file', '_serve'])
    ap.add_argument('name', nargs='?')
    ap.add_argument('--work', default=str(D_WORK))
    a = ap.parse_args()
    if a.cmd == 'has-file' and not a.name:
        ap.error('has-file NAME (or * for any upload)')
    return {'up': up, 'down': down, 'status': status, 'has-file': has_file, '_serve': serve}[a.cmd](a)


if __name__ == '__main__':
    sys.exit(main())
