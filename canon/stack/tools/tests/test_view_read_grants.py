"""#897 review, the viewer's read routes: every route that returns a device's content is checked against the session whose
content it returns, for the owner, a member the owner shared the session with, an unshared member, a member whose share was
revoked and a caller whose account does not resolve; and an open stream closes within five seconds of a revoke.
The CLI is mocked (nothing launches); the viewer's own HTTP handler, the real read_denial and a real visitors.json run.
Run: python3 -m unittest canon/stack/tools/tests/test_view_read_grants.py"""
from _scratch import scratch_dir
import importlib.util
import json
import os
import pwd
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_kit = tempfile.TemporaryDirectory()
os.environ['FROSTLINE_HOME'] = _kit.name
os.environ['FROSTLINE_STATE'] = _kit.name
sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
spec = importlib.util.spec_from_file_location('frostline_view_grants', HERE / 'frostline_view.py')
V = importlib.util.module_from_spec(spec)
spec.loader.exec_module(V)
import frostline_users as USERS   # noqa: E402
from test_view import fake_frames   # noqa: E402

UIDS = {'flalice': 61001, 'flbob': 61002}
ROLES = ('owner', 'shared', 'unshared', 'revoked', 'missing', 'service')
WHO = {'owner': 'flalice', 'shared': 'flbob', 'unshared': 'flbob', 'revoked': 'flbob', 'missing': None, 'service': 'frostline'}
ALLOWED = {'owner': True, 'shared': True, 'unshared': False, 'revoked': False, 'missing': False, 'service': True}
ACTOR = {'name': None, 'service': False}


@unittest.skipIf(V.jpeg_encoder() is None, 'Pillow not installed')
class ViewReadGrants(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.state = Path(scratch_dir(cls.addClassCleanup))
        cls.frames = cls.state / 'frames'
        fake_frames(cls.frames)
        cls.run_dir = cls.state / 'runs' / 'sid-a'
        cls.run_dir.mkdir(parents=True)
        (cls.run_dir / 'app-stdout.log').write_text('PRIVATE-LOG-LINE\n')
        dev = cls.state / 'devices' / 'd1'
        dev.mkdir(parents=True)
        cls.session = {'state': 'ready', 'frames': str(cls.frames), 'id': 'sid-a', 'run': str(cls.run_dir), 'device': 'd1',
                       'app': {'display': 'PrivateApp'}, 't_up': time.time() - 5}
        (dev / 'session.json').write_text(json.dumps(cls.session))
        USERS.claim(dev, 'flalice')
        USERS.claim(cls.run_dir, 'flalice')

        def fake_cli(args, binary=False, timeout=600):
            if args[-1:] == ['devices']:
                return 0, {'devices': [{'device': 'd1', 'session': 'sid-a', 'state': 'ready', 'app': 'PrivateApp'}]}
            if binary:
                return 0, b'\x89PNG...', ''
            return 0, {'ok': True}
        cls.tok = 't' * 43
        cls.view = V.View(cls.state, cls.tok, '127.0.0.1', 0, True, fps=60, cli_fn=fake_cli)

        class Server(ThreadingHTTPServer):
            daemon_threads = True
        cls.srv = Server(('127.0.0.1', 0), V.make_handler(cls.view))
        cls.view.port = cls.srv.server_address[1]
        cls.base = 'http://127.0.0.1:%d' % cls.view.port
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def setUp(self):
        for target, value in (('multi_user', lambda: True), ('read_actor', lambda: (ACTOR['name'], ACTOR['service']) if ACTOR['name'] else (None, False)),
                              ('is_admin', lambda u: False), ('in_group', lambda user, group: True)):
            patcher = mock.patch.object(USERS, target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        real = pwd.getpwnam
        patcher = mock.patch.object(USERS.pwd, 'getpwnam',
                                    lambda n: SimpleNamespace(pw_uid=UIDS[n], pw_name=n) if n in UIDS else real(n))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.set_grants([])

    def set_grants(self, rows):
        path = self.state / 'view' / 'users' / 'flalice'
        path.mkdir(parents=True, exist_ok=True)
        f = path / 'visitors.json'
        f.write_text(json.dumps({'visitors': rows}))
        f.chmod(0o600)

    def grant(self):
        self.set_grants([{'id': 'g1', 'member': 'flbob', 'member_uid': UIDS['flbob'], 'device': 'd1', 'session': 'sid-a',
                          'expires': time.time() + 600}])

    def arrange(self, role):
        self.set_grants([])
        if role in ('shared', 'revoked'):
            self.grant()
        if role == 'revoked':
            self.set_grants([])
        ACTOR['name'], ACTOR['service'] = WHO[role], role == 'service'

    def fetch(self, path):
        request = urllib.request.Request(self.base + path, headers={'Authorization': 'Bearer ' + self.tok})
        try:
            with urllib.request.urlopen(request, timeout=10) as r:
                return r.status, r.read1(64) if '/stream' in path else r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_content_routes_by_role(self):
        routes = {'screenshot': '/v1/devices/d1/screenshot.png', 'session': '/v1/devices/d1/session',
                  'steps': '/v1/devices/d1/steps', 'tree': '/v1/devices/d1/tree', 'logs': '/v1/devices/d1/logs',
                  'last-frame': '/v1/devices/d1/last-frame.jpg', 'control': '/v1/devices/d1/control',
                  'step-frame': '/v1/devices/d1/step-frame.jpg?seq=1', 'stats': '/v1/devices/d1/stats', 'clip': '/v1/devices/d1/clip',
                  'stream-avcc': '/v1/devices/d1/stream.avcc?fps=10'}
        for route, path in routes.items():
            for role in ROLES:
                with self.subTest(route=route, role=role):
                    self.arrange(role)
                    status, body = self.fetch(path)
                    if not ALLOWED[role]:
                        self.assertEqual(status, 403, body[:200])
                        self.assertNotIn(b'PRIVATE-LOG-LINE', body)
                        self.assertNotIn(b'PrivateApp', body)
                    else:
                        self.assertNotEqual(status, 403, body[:200])

    def test_device_list_never_names_an_unreadable_session(self):
        for role in ROLES:
            for watch in ('', '?watch=1'):
                with self.subTest(role=role, watch=watch):
                    self.arrange(role)
                    status, body = self.fetch('/v1/devices' + watch)
                    ids = [d['id'] for d in json.loads(body).get('devices', [])] if status == 200 else []
                    if ALLOWED[role]:
                        self.assertIn('d1', ids, body[:300])
                    else:
                        self.assertNotIn(b'PrivateApp', body)
                        row = [d for d in json.loads(body).get('devices', []) if d['id'] == 'd1'] if status == 200 else []
                        self.assertFalse(row and row[0].get('booted'), body[:300])

    def test_history_of_a_previous_owner_is_not_embedded(self):
        """finding 7: lastEnded is another session's record; a current share must not expose it"""
        old = dict(self.session, id='sid-old', state='ended', ended=time.time() - 60, run=str(self.state / 'runs' / 'sid-old'),
                   app={'display': 'OldPrivateApp'})
        (self.state / 'runs' / 'sid-old').mkdir(exist_ok=True)
        USERS.claim(self.state / 'runs' / 'sid-old', 'flcarol')
        archive = self.state / 'devices' / 'd1'
        saved = {}
        for p in archive.glob('*'):
            saved[p.name] = p.read_bytes() if p.is_file() else None
        with mock.patch.object(self.view, 'archived_session', return_value=old):
            self.arrange('shared')
            status, body = self.fetch('/v1/devices?watch=1')
        self.assertEqual(status, 200)
        self.assertNotIn(b'OldPrivateApp', body)
        self.assertNotIn(b'lastEnded', body)

    def open_stream(self, path):
        s = socket.create_connection(('127.0.0.1', self.view.port), timeout=10)
        s.sendall(('GET %s HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nAuthorization: Bearer %s\r\n\r\n' % (path, self.view.port, self.tok)).encode())
        return s

    def test_open_streams_close_within_five_seconds_of_a_revoke(self):
        for path in ('/v1/devices/d1/stream.mjpeg?fps=30', '/v1/devices/d1/events', '/v1/devices/d1/stream.mjpeg?fps=30&meta=1'):
            with self.subTest(path=path):
                self.arrange('shared')
                s = self.open_stream(path)
                try:
                    first = s.recv(4096)
                    self.assertIn(b'200', first.split(b'\r\n')[0])
                    s.settimeout(1.5)
                    t_open = time.monotonic()
                    while time.monotonic() - t_open < 1.2:   # control: while the share stands the stream stays open
                        try:
                            self.assertTrue(s.recv(65536), 'the stream closed with the share still valid')
                        except socket.timeout:
                            break
                    self.set_grants([])   # revoked while the stream is open
                    t0 = time.monotonic()
                    s.settimeout(6)
                    closed = False
                    while time.monotonic() - t0 < 6:
                        try:
                            chunk = s.recv(65536)
                        except socket.timeout:
                            break
                        except OSError:
                            closed = True
                            break
                        if not chunk:
                            closed = True
                            break
                    self.assertTrue(closed, 'the stream stayed open after the revoke')
                    self.assertLess(time.monotonic() - t0, 5.0)
                    self.last_close = time.monotonic() - t0
                finally:
                    s.close()

    def test_a_stream_is_refused_to_an_unshared_member_before_any_frame(self):
        for role in ('unshared', 'revoked', 'missing'):
            with self.subTest(role=role):
                self.arrange(role)
                status, body = self.fetch('/v1/devices/d1/stream.mjpeg?fps=30')
                self.assertEqual(status, 403, body[:100])

    def post(self, path, body):
        request = urllib.request.Request(self.base + path, json.dumps(body).encode(), {
            'Authorization': 'Bearer ' + self.tok, 'Content-Type': 'application/json', 'Origin': self.base})
        try:
            with urllib.request.urlopen(request, timeout=10) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def test_recording_reaches_the_read_check_for_an_admin_with_no_share(self):
        """a human administrator may drive any device, so the input check passes: the read grant is the only thing left to refuse the
        recording of a session that is not theirs (an earlier version of this test accepted 404 and 409 and never got that far)"""
        body = {'viewer': 'a' * 32, 'session': 'sid-a', 'action': 'take'}
        for role in ('unshared', 'revoked'):
            with self.subTest(role=role):
                self.arrange(role)
                with mock.patch.object(USERS, 'is_admin', lambda u: True):
                    status, data = self.post('/v1/devices/d1/record', body)
                self.assertEqual(status, 403, data[:200])
                self.assertIn(b'private', data)   # the read check's own refusal, not "only the owner can drive"
        for role in ('owner', 'shared', 'service'):
            with self.subTest(role=role):
                self.arrange(role)
                with mock.patch.object(USERS, 'is_admin', lambda u: True):
                    status, data = self.post('/v1/devices/d1/record', body)
                self.assertNotEqual(status, 403, data[:200])   # past the read check (the fake CLI makes no clip)

    def test_recording_by_roles_that_may_not_drive_is_refused(self):
        for role in ('unshared', 'revoked', 'missing'):
            with self.subTest(role=role):
                self.arrange(role)
                status, data = self.post('/v1/devices/d1/record', {'viewer': 'a' * 32, 'session': 'sid-a', 'action': 'take'})
                self.assertEqual(status, 403, data[:200])

    def test_attach_by_role(self):
        for role in ROLES:
            with self.subTest(role=role):
                self.arrange(role)
                status, data = self.post('/v1/devices/d1/attach', {})
                if ALLOWED[role]:
                    self.assertNotEqual(status, 403, data[:200])
                else:
                    self.assertEqual(status, 403, data[:200])
                    self.assertNotIn(b'PrivateApp', data)

    def test_an_opened_devices_result_is_for_its_readers(self):
        """/v1/ops/ID returns the cached launch result of a device: its content is read-checked like the device's"""
        with self.view.lock:
            self.view.ops['op-x'] = {'device': 'd1', 'state': 'ready', 'result': {'app': 'PrivateApp'}, '_source': dict(self.session)}
        self.addCleanup(lambda: self.view.ops.pop('op-x', None))
        for role in ROLES:
            with self.subTest(role=role):
                self.arrange(role)
                status, data = self.fetch('/v1/ops/op-x')
                if ALLOWED[role]:
                    self.assertEqual(status, 200, data[:200])
                    self.assertIn(b'PrivateApp', data)
                else:
                    self.assertTrue(status == 403 or b'PrivateApp' not in data, (status, data[:200]))

    def test_stream_counters_never_name_a_device_the_caller_cannot_read(self):
        with self.view.lock:
            self.view.stats['s-x'] = {'id': 's-x', 'device': 'd1', 'kind': 'mjpeg', 'frames': 3, '_source': dict(self.session)}
        self.addCleanup(lambda: self.view.stats.pop('s-x', None))
        for role in ('unshared', 'revoked', 'missing'):
            with self.subTest(role=role):
                self.arrange(role)
                status, data = self.fetch('/v1/stats')
                self.assertTrue(status == 403 or b's-x' not in data, (status, data[:200]))
        self.arrange('owner')
        self.assertIn(b's-x', self.fetch('/v1/stats')[1])

    def test_the_input_socket_by_role(self):
        for role in ROLES:
            with self.subTest(role=role):
                self.arrange(role)
                s = socket.create_connection(('127.0.0.1', self.view.port), timeout=10)
                try:
                    s.sendall(('GET /v1/devices/d1/input HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
                               'Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\nAuthorization: Bearer %s\r\n\r\n'
                               % (self.view.port, self.tok)).encode())
                    status = s.recv(4096).split(b'\r\n')[0]
                finally:
                    s.close()
                if ALLOWED[role]:
                    self.assertNotIn(b' 403 ', status)
                else:
                    self.assertIn(b' 403 ', status)


if __name__ == '__main__':
    unittest.main()
