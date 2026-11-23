"""lab 4 L4-0202: frostline view. Listen rules, token file mode, auth (bearer, cookie, Host, Origin), the touch -> plan mapping,
WebSocket framing, and a live loopback server on a fake present record: MJPEG parts arrive only for presented frames and a
WebSocket tap becomes one CLI tap. The CLI is mocked; nothing launches.
Phase 2 (lab 4 t76, L4-0207): the FLV -> AVCC envelope parser, live touch as ordered partial injector plans (DOWN, MOVE...,
UP, the minimum press, a dropped viewer lifts the finger), HID keys and text as direct plans, and stream.avcc with a real
ffmpeg + libx264 when FROSTLINE_FFMPEG has one (skipped otherwise).
Run: python3 -m unittest canon/stack/tools/tests/test_view.py"""
from _scratch import scratch_dir
import base64
import importlib.util
import io
import json
import os
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

_kit = tempfile.TemporaryDirectory()
os.environ['FROSTLINE_HOME'] = _kit.name
os.environ['FROSTLINE_STATE'] = _kit.name
sys.dont_write_bytecode = True
spec = importlib.util.spec_from_file_location('frostline_view_t', Path(__file__).resolve().parents[1] / 'frostline_view.py')
V = importlib.util.module_from_spec(spec)
spec.loader.exec_module(V)


class Rules(unittest.TestCase):
    def test_watch_action_omits_secure_labels_and_maps_display_points(self):
        row = {'t': 100, 'orientation': 3, 'argv': ['tap-label', 'private'],
               'result': {'cmd': 'tap-label', 'tap': [40, 52], 'label': 'private', 'secure': True}}
        action = V.watch_action(json.dumps(row), 5)
        self.assertEqual(action['point'], (52, 362))
        self.assertIsNone(action['label'])
        self.assertNotIn('private', json.dumps(action))

    def test_visitor_device_flag_is_left_for_the_visitor_command(self):
        import frostline_client as client

        visitor = ['view', 'visitor', 'add', '--device', 'd1', '--json']
        self.assertEqual(client.take_device(visitor), (visitor, None))
        self.assertEqual(client.take_device(['--device', 'd2', *visitor]), (visitor, 'd2'))
        cli = V.F()
        with mock.patch.object(sys, 'argv', ['frostline', *visitor]), mock.patch.dict(os.environ, {'FROSTLINE_DEVICE': ''}):
            self.assertIsNone(cli._device_from_argv())
            self.assertEqual(sys.argv[1:], visitor)

    def test_listen(self):
        self.assertEqual(V.parse_listen('127.0.0.1:7447'), ('127.0.0.1', 7447, True))
        self.assertEqual(V.parse_listen('localhost:7447'), ('127.0.0.1', 7447, True))
        self.assertEqual(V.parse_listen('[::1]:7447'), ('::1', 7447, True))
        self.assertEqual(V.parse_listen('192.0.2.5:7447'), ('192.0.2.5', 7447, False))
        for bad in ('0.0.0.0:7447', '[::]:7447'):
            with self.assertRaisesRegex(ValueError, 'every interface'):
                V.parse_listen(bad)
        self.assertEqual(V.parse_listen('0.0.0.0:7447', public_ok=True)[2], False)
        for bad in ('example.com:80', '7447', '1.2.3.4:0', '1.2.3.4:99999'):
            with self.assertRaises(ValueError):
                V.parse_listen(bad)

    def test_token_file_mode(self):
        """lab 4 L4-0233 (#438 second review N2): only the token's hash is stored; the token is returned once"""
        with tempfile.TemporaryDirectory() as d:
            t, created = V.ensure_token(d)
            self.assertTrue(created)
            self.assertGreaterEqual(len(t), 43)
            p = V.token_path(d)
            self.assertEqual(p.stat().st_mode & 0o777, 0o600)
            self.assertEqual(p.parent.stat().st_mode & 0o777, 0o700)
            self.assertNotIn(t, p.read_text())
            self.assertEqual(p.read_text().strip(), V.digest(t))
            self.assertEqual(V.ensure_token(d), (None, False))   # never shown again
            t2, created = V.ensure_token(d, rotate=True)
            self.assertTrue(created)
            self.assertNotEqual(t, t2)
            os.chmod(p, 0o644)
            with self.assertRaises(SystemExit):
                V.ensure_token(d)

    def test_legacy_plaintext_token_migrated(self):
        with tempfile.TemporaryDirectory() as d:
            old = V.legacy_token_path(d)
            old.parent.mkdir(parents=True)
            old.write_text('y' * 43 + '\n')
            os.chmod(old, 0o600)
            self.assertEqual(V.ensure_token(d), (None, False))
            self.assertFalse(old.exists())
            self.assertTrue(V.Credential(path=V.token_path(d)).bearer_ok('y' * 43))

    def test_host_and_origin(self):
        self.assertTrue(V.host_ok('127.0.0.1:7447', 7447, True))
        self.assertTrue(V.host_ok('localhost:7447', 7447, True))
        self.assertFalse(V.host_ok('evil.example:7447', 7447, True))
        self.assertTrue(V.host_ok('evil.example:7447', 7447, False))
        self.assertTrue(V.same_origin({'Host': '127.0.0.1:7447'}))
        self.assertTrue(V.same_origin({'Host': '127.0.0.1:7447', 'Origin': 'http://127.0.0.1:7447'}))
        self.assertFalse(V.same_origin({'Host': '127.0.0.1:7447', 'Origin': 'http://evil.example'}))

    def test_auth(self):
        tok = 'x' * 43
        cred = V.Credential(token=tok)
        self.assertEqual(V.authorized({'Authorization': 'Bearer ' + tok}, cred), 'bearer')
        self.assertIsNone(V.authorized({'Authorization': 'Bearer nope'}, cred))
        self.assertEqual(V.authorized({'Cookie': 'a=b; flview=' + V.cookie_value(cred)}, cred), 'cookie')
        self.assertIsNone(V.authorized({'Cookie': 'flview=' + tok}, cred))   # the cookie is not the token
        # L4-0233 (N2): the cookie key lives in the process: another viewer (or a restart) with the same token refuses it
        self.assertIsNone(V.authorized({'Cookie': 'flview=' + V.cookie_value(cred)}, V.Credential(token=tok)))

    def test_rotation_reaches_a_running_viewer(self):
        with tempfile.TemporaryDirectory() as d:
            t1, _ = V.ensure_token(d)
            cred = V.Credential(path=V.token_path(d))
            self.assertTrue(cred.bearer_ok(t1))
            c1 = cred.cookie()
            time.sleep(0.01)
            t2, _ = V.ensure_token(d, rotate=True)
            self.assertFalse(cred.bearer_ok(t1))
            self.assertTrue(cred.bearer_ok(t2))
            self.assertNotEqual(c1, cred.cookie())   # rotating logs browsers out too

    def test_touch_plan(self):
        argv, plan = V.touch_plan([(0.0, 0.5, 0.5), (0.08, 0.501, 0.5)], (402, 874))
        self.assertEqual(argv[:3], ['tap', 201.0, 437.0])
        self.assertEqual(argv[3:], ['--hold', 80])
        argv, plan = V.touch_plan([(0.0, 0.5, 0.5), (0.9, 0.5, 0.5)], (402, 874))
        self.assertEqual(argv[-1], 900)   # long press
        argv, plan = V.touch_plan([(0.0, 0.5, 0.8), (0.1, 0.5, 0.6), (0.2, 0.5, 0.3)], (402, 874))
        self.assertEqual(argv, ['multitouch'])
        self.assertEqual(plan['fingers'][0][0], [0, 201.0, 699.2])
        self.assertEqual(plan['fingers'][0][-1][0], 200)
        self.assertEqual(V.touch_plan([], (402, 874)), (None, None))

    def test_ws_frame_roundtrip(self):
        import io
        payload = b'\x03{"type":"begin","x":0.5,"y":0.5}'
        mask = b'\x01\x02\x03\x04'
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
        frame = bytes([0x82, 0x80 | len(payload)]) + mask + masked
        self.assertEqual(V.ws_read(io.BytesIO(frame)), (2, payload))
        self.assertEqual(V.ws_read(io.BytesIO(bytes([0x82, len(payload)]) + payload))[0], 8)   # unmasked: refused
        self.assertEqual(V.ws_frame(b'ab'), b'\x82\x02ab')
        self.assertEqual(V.ws_frame(b'a' * 300)[:4], b'\x82\x7e\x01\x2c')


def fake_frames(d, w=402, h=874):
    d = Path(d)
    d.mkdir(parents=True, exist_ok=True)
    (d / 'display.rgba').write_bytes(b'\x10\x20\x30\xff' * (w * h))
    (d / 'display.present').write_bytes(V.HDR.pack(V.MAGIC, 1, 2, 1, 0, 0.0, 0.0, w, h, 1, 0) + b'\0' * 64)


def present(d, count, fill):
    d = Path(d)
    with open(d / 'display.rgba', 'r+b') as f:
        f.write(bytes([fill, fill, fill, 255]) * (402 * 874))
    with open(d / 'display.present', 'r+b') as f:
        f.seek(8)
        f.write(struct.pack('<QQ', count * 2, count))


@unittest.skipIf(V.jpeg_encoder() is None, 'Pillow not installed')
class Live(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.state = Path(scratch_dir(cls.addClassCleanup))
        cls.frames = cls.state / 'frames'
        fake_frames(cls.frames)
        (cls.state / 'devices' / 'd1').mkdir(parents=True)
        (cls.state / 'devices' / 'd1' / 'session.json').write_text(json.dumps({'state': 'ready', 'frames': str(cls.frames),
                                                                                'id': 'sid1'}))
        (cls.state / 'devices' / 'd1' / 'context-sid1.n').write_text('4242')
        cls.calls = []

        def fake_cli(args, binary=False, timeout=600):
            cls.calls.append([str(a) for a in args])
            if args[-1:] == ['devices']:
                return 0, {'devices': [{'device': 'd1', 'session': 'sid1', 'state': 'ready', 'app': 'Settings'},
                                       {'device': 'bgcache', 'internal': True, 'state': 'ready'}]}
            if binary:
                return 0, b'\x89PNG...', ''
            return 0, {'ok': True}
        cls.tok = 't' * 43
        cls.view = V.View(cls.state, cls.tok, '127.0.0.1', 0, True, fps=60, cli_fn=fake_cli)

        class S(ThreadingHTTPServer):
            daemon_threads = True
        cls.srv = S(('127.0.0.1', 0), V.make_handler(cls.view))
        cls.view.port = cls.srv.server_address[1]
        cls.base = 'http://127.0.0.1:%d' % cls.view.port
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def get(self, path, auth=True, headers=None):
        h = dict(headers or {})
        if auth:
            h['Authorization'] = 'Bearer ' + self.tok
        return urllib.request.urlopen(urllib.request.Request(self.base + path, headers=h), timeout=10)

    def test_control_http_uses_owner_gate_and_session_id(self):
        _, _, session, _ = self.new_watch_fixture()
        path = self.base + '/v1/devices/watched/control'
        viewer = 'a' * 32
        headers = {'Authorization': 'Bearer ' + self.tok, 'Content-Type': 'application/json'}

        def post(action, sid):
            body = json.dumps({'viewer': viewer, 'session': sid, 'action': action}).encode()
            return urllib.request.urlopen(urllib.request.Request(path, body, headers), timeout=10)

        with mock.patch.object(V, 'input_refused', return_value=('another member owns it', None)):
            with self.get('/v1/devices/watched/control?viewer=' + viewer) as r:
                self.assertFalse(json.load(r)['canTake'])
            with self.assertRaises(urllib.error.HTTPError) as refused:
                post('take', session['id'])
            self.assertEqual(refused.exception.code, 403)
        with mock.patch.object(V, 'input_refused', return_value=None):
            with self.assertRaises(urllib.error.HTTPError) as stale:
                post('take', '__ended_session__')
            self.assertEqual(stale.exception.code, 409)
            with post('take', session['id']) as r:
                got = json.load(r)
            self.assertTrue(got['yours'])
            self.assertNotIn('generation', got)
            with post('give', session['id']) as r:
                self.assertEqual(json.load(r)['holder'], 'agent')

    def new_watch_fixture(self):
        temp = tempfile.TemporaryDirectory(dir=self.state)
        self.addCleanup(temp.cleanup)
        run = Path(temp.name)
        frames = run / 'frames'
        fake_frames(frames)
        with (frames / 'display.present').open('r+b') as fh:
            fh.seek(24)
            fh.write(struct.pack('<Q', time.monotonic_ns()))
        now = time.time()
        state = {'id': 'watch-test', 'state': 'ready', 'frames': str(frames), 'run': str(run),
                 'bound_end': now + 180, 't_up': now - 10, 'app': {'app_name': 'Hello'}}
        path = self.state / 'devices' / 'watched' / 'session.json'
        path.parent.mkdir(exist_ok=True)

        def update(**kw):
            state.update(kw)
            tmp = path.with_suffix('.tmp')
            tmp.write_text(json.dumps(state))
            tmp.replace(path)

        update()
        self.addCleanup(path.unlink)
        return run, frames, state, update

    def test_detail_routes_are_session_scoped_and_return_cli_projections(self):
        run, _, session, update = self.new_watch_fixture()
        path = '/v1/devices/watched/'
        query = '?session=' + session['id']
        responses = {
            'apps': {'apps': [{'name': 'Hello', 'up': 'Hello', 'path': '/private/app'}]},
            'ui-tree': {'nodes': [{'label': 'Hello', 'cls': 'Button', 'f': [10, 20, 30, 40]},
                                  {'label': 'private', 'secure': True}]},
            'logs': {'lines': [{'level': 'error', 'message': 'Test line'}], 'cursor': 388},
            'run': {'run': run.name, 'kit': {'release': '4.37.7.2'}, 'times': {'up_s': 9}, 'boot': {'first_frame': 7}},
            'stats': {'display': {'screen_changes_per_s': 0}, 'app': {'cpu_pct': 3, 'rss_mb': 60}},
        }

        def inspect(args, binary=False, timeout=None):
            cmd = args[2] if args[0] == '--device' else args[0]
            if binary:
                self.assertEqual(args[-4:], ['-', '--native', '--scale', '3'])
                return 0, b'\x89PNG...', ''
            return 0, responses[cmd]

        with mock.patch.object(self.view, 'cli', side_effect=inspect):
            with self.get('/v1/apps') as r:
                self.assertIn({'name': 'Hello', 'display': 'Hello'}, json.load(r)['apps'])
            with self.get(path + 'tree' + query) as r:
                self.assertEqual(json.load(r)['nodes'], [{'label': 'Hello', 'role': 'Button', 'frame': [10, 20, 30, 40]}])
            with self.get(path + 'logs' + query + '&source=js&cursor=12') as r:
                self.assertEqual(json.load(r)['lines'], ['error · Test line'])
            with self.get(path + 'stats' + query) as r:
                self.assertEqual(json.load(r)['screenChanges'], 0)
            with self.get(path + 'session' + query) as r:
                self.assertEqual(json.load(r)['up_s'], 9)
            with self.get(path + 'screenshot.png' + query + '&native=1') as r:
                self.assertEqual(r.headers['Content-Type'], 'image/png')
            with self.assertRaises(urllib.error.HTTPError) as malformed:
                self.get(path + 'logs' + query + '&cursor=-1')
            self.assertEqual(malformed.exception.code, 400)
            update(state='ended', reason='down', ended=time.time())
            for leaf, expected in [('tree' + query, 409), ('stats?session=old', 404)]:
                with self.subTest(leaf=leaf), self.assertRaises(urllib.error.HTTPError) as error:
                    self.get(path + leaf)
                self.assertEqual(error.exception.code, expected)

    def test_ended_steps_use_captured_frame_and_hide_secure_labels(self):
        run, _, session, update = self.new_watch_fixture()
        result = {'cmd': 'tap-label', 'label': 'secure label', 'secure': True, 'tap': [30, 40], 'ok': True}
        line = (json.dumps({'t': time.time() - 0.1, 'result': result}) + '\n').encode()
        (run / 'agent-calls.jsonl').write_bytes(line)
        step = V.watch_action(line, len(line))
        self.view.remember_step('watched', session, step)
        update(state='ended', reason='down', ended=time.time())
        query = '?session=' + session['id']
        path = '/v1/devices/watched/'
        with self.get(path + 'steps' + query) as r:
            data = json.load(r)
            row, = data['steps']
            self.assertTrue(row['thumbnail'])
            self.assertIsNone(row['label'])
            self.assertEqual(row['point'], [30, 40])
            self.assertFalse(data['clip'])
        with self.get(path + 'step-frame.jpg' + query + '&seq=' + str(row['seq'])) as r:
            self.assertEqual(r.read(2), b'\xff\xd8')
        with self.get(path + 'steps' + query + '&after=' + str(row['seq'])) as r:
            self.assertEqual(json.load(r)['steps'], [])
        import frostline_users as USERS
        with mock.patch.object(USERS, 'multi_user', return_value=True), mock.patch.object(
                USERS, 'read_actor', return_value=('other-member', False)):
            with self.assertRaises(urllib.error.HTTPError) as refused:
                self.get(path + 'steps' + query)
            self.assertEqual(refused.exception.code, 403)

    def test_share_invites_watch_only_by_default_and_expires_on_session_reuse(self):
        _, _, session, update = self.new_watch_fixture()
        viewer = 'b' * 32
        base = '/v1/devices/watched/'
        control = {'session': session['id'], 'viewer': viewer, 'action': 'take'}

        def post(path, body, cookie=None):
            headers = {'Content-Type': 'application/json', 'Origin': self.base}
            if cookie:
                headers['Cookie'] = cookie
            else:
                headers['Authorization'] = 'Bearer ' + self.tok
            return urllib.request.urlopen(urllib.request.Request(self.base + path, json.dumps(body).encode(), headers), timeout=10)

        for allowed in (False, True):
            with self.subTest(allowed=allowed):
                body = {'session': session['id'], 'expires_s': 3600}
                if allowed:
                    body['control'] = True
                with post(base + 'share', body) as response:
                    invite = json.load(response)
                self.assertIs(invite['control'], allowed)
                self.assertEqual(set(invite), {'url', 'expires', 'control'})
                self.assertTrue(invite['url'].startswith('/visit#k='))
                with post('/v1/visit', {'key': invite['url'].split('#k=')[1]}) as response:
                    cookie = response.headers['Set-Cookie'].split(';')[0]
                with self.get('/v1/host?watch=1', auth=False, headers={'Cookie': cookie}) as response:
                    self.assertIs(json.load(response)['visitorControl'], allowed)
                for leaf in ('steps', 'logs', 'tree', 'stats', 'clip'):
                    with self.assertRaises(urllib.error.HTTPError) as denied:
                        self.get(base + leaf, auth=False, headers={'Cookie': cookie})
                    self.assertEqual(denied.exception.code, 403)
                if allowed:
                    with post(base + 'control', control, cookie) as response:
                        self.assertTrue(json.load(response)['yours'])
                else:
                    with self.assertRaises(urllib.error.HTTPError) as denied:
                        post(base + 'control', control, cookie)
                    self.assertEqual(denied.exception.code, 403)
        update(id='replacement')
        with self.assertRaises(urllib.error.HTTPError) as expired:
            self.get('/v1/host?watch=1', auth=False, headers={'Cookie': cookie})
        self.assertEqual(expired.exception.code, 410)

    def test_default_is_watch_only_and_classic_is_interactive(self):
        with self.get('/', auth=False) as f:
            page = f.read()
        self.assertIn(b'Watch only', page)
        self.assertIn(b'if (driving) {', page)
        self.assertIn(b'id="take-control" hidden', page)
        self.assertNotIn(b'https://', page)
        with self.get('/classic', auth=False) as f:
            self.assertIn(b'new WebSocket', f.read())

    def test_event_stream_tracks_boot_action_app_and_down(self):
        run, frames, s, update = self.new_watch_fixture()
        calls = run / 'agent-calls.jsonl'
        calls.write_text(json.dumps({'t': time.time(), 'argv': ['type', 'plain-secret'],
                                     'result': {'cmd': 'type', 'ok': True, 'text': 'plain-secret'}}) + '\n')
        pidfile = frames / 'client-pid.txt'
        pidfile.write_text(str(os.getpid()))
        update(state='launching', runsh_pid=os.getppid(), boot={'darlingserver': 1.2, 'private': 'omit this'})
        with self.assertRaises(urllib.error.HTTPError) as unauthorized:
            self.get('/v1/devices/watched/events', auth=False)
        self.assertEqual(unauthorized.exception.code, 401)
        with self.get('/v1/devices/watched/events') as stream:
            self.assertEqual(stream.headers.get_content_type(), 'text/event-stream')

            def event(kind, until=lambda data: True):
                for _ in range(32):
                    line = stream.readline().strip()
                    if line == ('event: ' + kind).encode():
                        entry = stream.readline().removeprefix(b'data: ')
                        self.assertNotIn(b'plain-secret', entry)
                        data = json.loads(entry)
                        if until(data):
                            return data
                self.fail('missing event ' + kind)

            first = event('session')
            self.assertEqual(first['state'], 'starting')
            self.assertEqual(first['boot']['darlingserver'], 1.2)
            self.assertTrue(first['boot']['has_frame'])
            self.assertNotIn('private', first['boot'])
            self.assertGreater(first['remaining_s'], 0)
            self.assertTrue(event('app')['alive'])
            self.assertEqual(event('action')['verb'], 'type')
            update(state='ready')
            self.assertEqual(event('session')['state'], 'ready')
            with calls.open('a') as f:
                f.write(json.dumps({'t': time.time(), 'argv': ['tap-label', 'Tap me'],
                                    'result': {'cmd': 'tap-label', 'ok': True, 'label': 'Tap me',
                                               'tap': [40, 52], 'frame': [20, 32, 40, 40]}}) + '\n')
            action = event('action')
            self.assertEqual((action['label'], action['point'], action['frame']), ('Tap me', [40, 52], [20, 32, 40, 40]))
            pidfile.write_text('2147483647')
            self.assertFalse(event('app')['alive'])
            pidfile.write_text(str(os.getpid()))
            self.assertTrue(event('app')['restarted'])
            V.save_watch_frame(frames, run)
            update(state='ended', ended=time.time(), reason='down')
            ended = event('session', lambda data: data['state'] == 'ended')
            self.assertEqual(ended['reason'], 'down')
            self.assertIsNone(ended['remaining_s'])
            self.assertEqual(ended['session'], s['id'])
        with self.get(ended['lastFrame']) as still:
            self.assertTrue(still.read().startswith(b'\xff\xd8'))
            self.assertGreater(json.loads(still.headers['X-Frostline-Frame'])['presentedAt'], s['t_up'])

    def test_session_end_reason_history_and_expiry(self):
        run, frames, s, update = self.new_watch_fixture()
        now = time.time()
        V.save_watch_frame(frames, run)
        (frames / 'display.rgba').unlink()
        cli = lambda _, **kw: (0, {'devices': [{'device': 'watched', 'state': 'ended', 'app': 'Hello'}]})
        with mock.patch.object(self.view, 'cli', side_effect=cli):
            update(state='ended', ended=now, bound_end=now, reason='app bound reached')
            rows = self.view.devices(watch=True)
            row = next(r for r in rows if r['id'] == 'watched')
            self.assertFalse(row['booted'])
            self.assertEqual(row['reason'], 'bound')
            self.assertNotIn('watched', [r['id'] for r in self.view.devices()])
            for reason in ('app-exited', 'server-died', 'down'):
                update(reason=reason)
                self.assertEqual(self.view.watch_session('watched')[0]['reason'], reason)
            with self.assertRaises(urllib.error.HTTPError) as old_session:
                self.get('/v1/devices/watched/last-frame.jpg?session=older')
            self.assertEqual(old_session.exception.code, 404)
            update(ended=now - V.WATCH_RETENTION_S - 1)
            self.assertEqual(self.view.watch_session('watched')[0]['state'], 'none')
            with self.assertRaises(urllib.error.HTTPError) as expired:
                self.get(row['lastFrame'])
            self.assertEqual(expired.exception.code, 404)

    def test_last_ended_frame_can_be_reopened_after_slot_is_reused(self):
        from frostline_runs import remember_viewer_end

        run, frames, old, update = self.new_watch_fixture()
        V.save_watch_frame(frames, run)
        update(state='ended', ended=time.time(), reason='down')
        archive = dict(old)
        (run / 'session.json').write_text(json.dumps(archive))
        folder = self.view.dev_state('watched')
        remember_viewer_end(archive, folder, None)
        self.addCleanup((folder / 'viewer-ended.json').unlink)
        update(id='new-live', state='ready', ended=None, reason=None)
        cli = lambda _, **kw: (0, {'devices': [{'device': 'watched', 'state': 'ready', 'app': 'Hello'}]})
        with mock.patch.object(self.view, 'cli', side_effect=cli):
            row = next(r for r in self.view.devices(watch=True) if r['id'] == 'watched')
        self.assertEqual(row['session'], 'new-live')
        self.assertEqual(row['lastEnded']['session'], archive['id'])
        with self.get(row['lastEnded']['lastFrame']) as response:
            self.assertTrue(response.read().startswith(b'\xff\xd8'))
        with mock.patch('frostline_users.read_owner', return_value='replacement-owner'):
            self.assertIsNone(self.view.archived_session('watched'))

    def test_framed_jpeg_keepalive_keeps_the_original_present_time(self):
        _, _, _, _ = self.new_watch_fixture()
        with self.get('/v1/devices/watched/stream.mjpeg?meta=1') as stream:
            self.assertEqual(stream.headers.get_content_type(), 'application/octet-stream')

            def envelope():
                size, = struct.unpack('>I', stream.read(4))
                block = stream.read(size)
                return block[0], block[1:]

            tag, body = envelope()
            first = json.loads(body)
            self.assertEqual(tag, V.FRAME_META)
            jpeg_tag, jpeg = envelope()
            self.assertEqual(jpeg_tag, 4)
            self.assertTrue(jpeg.startswith(b'\xff\xd8'))
            tag, body = envelope()
            again = json.loads(body)
            self.assertEqual(tag, V.FRAME_META)
            self.assertEqual(again['seq'], first['seq'])
            self.assertEqual(again['presentedAt'], first['presentedAt'])
            self.assertGreater(again['sentAt'], first['sentAt'])

    def test_source_can_acquire_a_late_present_header(self):
        _, frames, _, _ = self.new_watch_fixture()
        header = (frames / 'display.present').read_bytes()
        (frames / 'display.present').unlink()
        src = V.FrameSource(frames)
        try:
            first = src.next(None, time.monotonic() + 0.2)
            self.assertIsNotNone(first)
            self.assertIsNone(src.presented_at)
            (frames / 'display.present').write_bytes(header)
            second = src.next(first[0], time.monotonic() + 1.0)
            self.assertIsNotNone(second)
            self.assertGreater(src.presented_at, time.time() - 2)
        finally:
            src.close()

    def test_scaled_present_time_uses_host_epoch(self):
        epoch = time.monotonic_ns() - 12_000_000_000
        t = V.wall_present_time(epoch + 2_000_000_000, (4, epoch))
        self.assertAlmostEqual(time.time() - t, 4, delta=0.05)
        self.assertIsNone(V.wall_present_time(epoch, (4, None)))

    def test_routes_need_token(self):
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.get('/v1/host', auth=False)
        self.assertEqual(e.exception.code, 401)
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.get('/v1/host', headers={'Host': 'evil.example:%d' % self.view.port})
        self.assertEqual(e.exception.code, 421)
        self.assertEqual(self.get('/', auth=False).status, 200)   # the static page has no data

    def test_host_devices_agent(self):
        h = json.load(self.get('/v1/host'))
        self.assertEqual(h['contract'], 2)
        self.assertTrue(h['stream']['mjpeg'])
        self.assertFalse(h['input']['rotate'])
        d = json.load(self.get('/v1/devices'))['devices']
        self.assertEqual([x['id'] for x in d], ['d1', 'd2'])   # the live session, then a free slot
        self.assertEqual([x['booted'] for x in d], [True, False])
        self.assertEqual(d[0]['name'], 'iPhone 17 (d1)')
        a = json.load(self.get('/v1/devices/d1/agent'))
        self.assertEqual(a['argv'], ['frostline', '--device', 'd1'])
        self.assertEqual(self.get('/v1/devices/d1/screenshot.png').read()[:4], b'\x89PNG')
        with self.assertRaises(urllib.error.HTTPError) as e:
            self.get('/v1/devices/..%2fx/agent')
        self.assertEqual(e.exception.code, 400)

    def test_no_exec_file_or_install_routes(self):
        for path in ('/v1/exec', '/v1/devices/d1/exec', '/v1/devices/d1/add', '/v1/devices/d1/push-file', '/v1/files'):
            with self.assertRaises(urllib.error.HTTPError) as e:
                self.get(path)
            self.assertEqual(e.exception.code, 404)

    def test_mjpeg_only_presented_frames(self):
        r = self.get('/v1/devices/d1/stream.mjpeg?fps=60')
        self.assertIn('multipart/x-mixed-replace', r.headers['Content-Type'])
        sock_file = r
        parts = []

        def read_part():
            line = sock_file.readline()
            while line.strip() != b'--frame':
                line = sock_file.readline()
            n = 0
            while True:
                hl = sock_file.readline().strip()
                if not hl:
                    break
                if hl.lower().startswith(b'content-length'):
                    n = int(hl.split(b':')[1])
            body = sock_file.read(n)
            sock_file.readline()
            parts.append((time.monotonic(), body))
        read_part()   # the current screen at once
        self.assertEqual(parts[0][1][:2], b'\xff\xd8')
        t = time.monotonic()
        read_part()   # no new present: the 120 ms repeat of the same frame (a browser paints a part when the next starts)
        self.assertGreater(parts[1][0] - t, 0.08)
        self.assertEqual(parts[1][1], parts[0][1])
        present(self.frames, 5, 50)
        read_part()
        self.assertNotEqual(parts[2][1], parts[1][1])
        r.close()
        time.sleep(0.3)
        st = json.load(self.get('/v1/stats'))['streams']
        self.assertTrue(any(s['frames'] >= 2 for s in st))

    def ws(self, path):
        s = socket.create_connection(('127.0.0.1', self.view.port), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        s.sendall(('GET %s HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Key: %s\r\n'
                   'Sec-WebSocket-Version: 13\r\nAuthorization: Bearer %s\r\n\r\n' % (path, self.view.port, key, self.tok)).encode())
        f = s.makefile('rb')
        status = f.readline()
        while f.readline().strip():
            pass
        return s, f, status

    @staticmethod
    def send(s, tag, obj):
        payload = bytes([tag]) + json.dumps(obj).encode()
        mask = os.urandom(4)
        s.sendall(bytes([0x82, 0x80 | len(payload)]) + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)))

    @staticmethod
    def recv(f):
        h = f.read(2)
        n = h[1] & 0x7f
        if n == 126:
            n = struct.unpack('>H', f.read(2))[0]
        return h[0] & 0x0f, f.read(n)

    def test_input_tap_and_key(self):
        (self.state / 'devices' / 'd1' / 'control.json').unlink(missing_ok=True)
        s, f, status = self.ws('/v1/devices/d1/input?ack=1&touch=buffered')
        self.assertIn(b'101', status)
        op, cfg = self.recv(f)
        self.assertEqual(cfg[0], 0x82)
        self.assertEqual(json.loads(cfg[1:])['width'], 402)
        self.assertEqual(self.recv(f)[1], b'\x83')
        self.send(s, 3, {'type': 'begin', 'x': 0.25, 'y': 0.5})
        self.send(s, 3, {'type': 'end', 'x': 0.25, 'y': 0.5})
        op, ack = self.recv(f)
        self.assertEqual(ack[0], 0x90)
        self.assertEqual(json.loads(ack[1:])['cmd'], 'tap')
        self.send(s, 6, {'type': 'down', 'usage': 40})
        self.send(s, 6, {'type': 'up', 'usage': 40})
        self.recv(f)
        s.close()
        self.assertTrue(any(c[:5] == ['--device', 'd1', 'tap', '100.5', '437.0'] and c[5] == '--hold' for c in self.calls), self.calls)
        self.assertIn(['--device', 'd1', 'key', 'return'], self.calls)

    def plans(self):
        out = []
        for p in sorted(self.frames.glob('frostline-input-plan-*.bin'), key=lambda p: int(p.stem.rsplit('-', 1)[1])):
            b = p.read_bytes()
            magic, ver, ctx, n = struct.unpack_from('<IIII', b)
            steps = [struct.unpack_from('<IIddII', b, 16 + 32 * k) for k in range(n)]
            out.append((int(p.stem.rsplit('-', 1)[1]), ctx, steps))
        return out

    def test_live_touch_keys_text(self):
        (self.state / 'devices' / 'd1' / 'control.json').unlink(missing_ok=True)
        for p in self.frames.glob('frostline-input-plan-*.bin'):
            p.unlink()
        s, f, status = self.ws('/v1/devices/d1/input?ack=1')
        self.recv(f), self.recv(f)
        self.send(s, 3, {'type': 'begin', 'x': 0.5, 'y': 0.8})
        self.assertEqual(json.loads(self.recv(f)[1][1:])['cmd'], 'begin')
        for k in range(1, 6):
            self.send(s, 3, {'type': 'move', 'x': 0.5, 'y': 0.8 - 0.05 * k})
            time.sleep(0.02)
        self.send(s, 3, {'type': 'end', 'x': 0.5, 'y': 0.5})
        self.assertEqual(json.loads(self.recv(f)[1][1:])['cmd'], 'end')
        self.send(s, 3, {'type': 'begin', 'x': 0.25, 'y': 0.25})   # a quick tap: the press is held LIVE_MIN_HOLD_MS
        self.send(s, 3, {'type': 'end', 'x': 0.25, 'y': 0.25})
        self.recv(f), self.recv(f)
        self.send(s, 6, {'type': 'down', 'usage': 42})
        self.send(s, 6, {'type': 'up', 'usage': 42})
        self.send(s, 0x10, {'text': 'Hi'})
        for _ in range(3):
            self.assertTrue(json.loads(self.recv(f)[1][1:])['ok'])
        self.send(s, 3, {'type': 'begin', 'x': 0.1, 'y': 0.1})   # the viewer drops mid-touch: the finger is lifted
        self.recv(f)
        f.close()
        s.close()
        time.sleep(0.3)
        pl = self.plans()
        kinds = [[st[0] for st in steps] for _, _, steps in pl]
        self.assertTrue(all(ctx == 4242 for _, ctx, _ in pl))
        self.assertEqual([n for n, _, _ in pl], list(range(pl[0][0], pl[0][0] + len(pl))))   # consecutive, in order
        self.assertEqual(kinds[0], [1])                                                        # DOWN at begin
        moves = [k for k in kinds[1:] if k == [2]]
        self.assertGreaterEqual(len(moves), 2)                                                 # moves arrive before the end
        i_up = kinds.index([2, 3]) if [2, 3] in kinds else kinds.index([3])
        self.assertEqual(pl[0][2][0][2:4], (201.0, 699.2))
        self.assertAlmostEqual(pl[i_up][2][-1][3], 437.0, 1)
        self.assertEqual(kinds[i_up + 1], [1])
        self.assertEqual(kinds[i_up + 2][0], 4)                                                # SLEEP: a minimum press
        self.assertGreater(pl[i_up + 2][2][0][1], 0)
        self.assertEqual(kinds[i_up + 3], [5])
        self.assertEqual(pl[i_up + 3][2][0][5], 42)                                            # backspace down
        self.assertEqual(kinds[i_up + 4], [6])
        self.assertIn(5, kinds[i_up + 5])                                                      # "Hi": shift + h, i
        self.assertEqual(kinds[-2:], [[1], [3]])                                               # dropped viewer: UP

    def test_live_reaper_deletes_results(self):
        sess = json.loads((self.state / 'devices' / 'd1' / 'session.json').read_text())
        w = V.PlanWriter(self.state / 'devices' / 'd1', sess)
        n = w.write(V.key_plan(40, True))
        (self.frames / ('frostline-plan-result-%d.json' % n)).write_text('{"plan":%d,"status":"abort","errno":5}' % n)
        for _ in range(40):
            if w.done:
                break
            time.sleep(0.05)
        w.close()
        self.assertEqual((w.done, w.aborts), (1, 1))
        self.assertFalse((self.frames / ('frostline-plan-result-%d.json' % n)).exists())

    @unittest.skipUnless(V.ffmpeg_path() and V.ffmpeg_has_x264(V.ffmpeg_path()), 'no ffmpeg with libx264 (FROSTLINE_FFMPEG)')
    def test_avcc_stream(self):
        self.view.ff, self.view.avcc = V.ffmpeg_path(), True
        r = self.get('/v1/devices/d1/stream.avcc?fps=60')
        f = r
        got = []

        def env():
            n, tag = struct.unpack('>IB', f.read(5))
            got.append((time.monotonic(), tag, f.read(n - 1)))
            return got[-1]
        self.assertEqual(env()[1], 4)                     # JPEG seed first
        self.assertEqual(got[0][2][:2], b'\xff\xd8')
        t, tag, avcc = env()
        self.assertEqual(tag, 1)                          # avcC: version 1, baseline
        self.assertEqual((avcc[0], avcc[1]), (1, 66))
        self.assertEqual(env()[1], 2)                     # a keyframe on connect
        t0 = time.monotonic()
        self.assertEqual(env()[1], 3)                     # nothing presented: the 1 s keepalive (a tiny delta)
        self.assertGreater(got[-1][0] - t0, 0.7)
        self.assertLess(len(got[-1][2]), 200)
        present(self.frames, 9, 200)
        t0 = time.monotonic()
        t, tag, data = env()
        self.assertEqual(tag, 3)
        self.assertLess(t - t0, 0.5)
        r.close()
        time.sleep(0.6)   # the stream notices a closed viewer within 250 ms and stops its encoder
        stats = json.load(self.get('/v1/stats'))
        st = [x for x in stats['streams'] if x['kind'] == 'avcc']
        self.assertTrue(st and st[-1].get('ended'))
        enc = [x for x in stats['encoders'] if x['id'] == st[-1]['encoder']][0]
        self.assertTrue(enc.get('ended'))
        pid = enc['pid']
        self.assertFalse(os.path.exists('/proc/%d' % pid) and b'ffmpeg' in open('/proc/%d/cmdline' % pid, 'rb').read())

    @unittest.skipUnless(V.ffmpeg_path() and V.ffmpeg_has_x264(V.ffmpeg_path()), 'no ffmpeg with libx264')
    def test_avcc_metadata_precedes_each_picture(self):
        self.new_watch_fixture()
        with self.get('/v1/devices/watched/stream.avcc?meta=1') as stream:
            last = None
            kinds = set()
            for _ in range(10):
                n, = struct.unpack('>I', stream.read(4))
                data = stream.read(n)
                tag = data[0]
                if tag == V.FRAME_META:
                    last = json.loads(data[1:])
                    self.assertIsInstance(last['presentedAt'], float)
                elif tag in (2, 3, 4):
                    self.assertIsNotNone(last)
                    self.assertEqual(last['seq'], 1)
                    last = None
                    kinds.add(tag)
                if {2, 4} <= kinds:
                    break
            self.assertTrue({2, 4} <= kinds)

    @unittest.skipUnless(V.ffmpeg_path() and V.ffmpeg_has_x264(V.ffmpeg_path()), 'no ffmpeg with libx264 (FROSTLINE_FFMPEG)')
    def test_avcc_shared_encoder(self):
        """L4-0214: a second viewer shares the running encoder and decodes at once: seed, avcC, the cached keyframe"""
        self.view.ff, self.view.avcc = V.ffmpeg_path(), True

        def env(f):
            n, tag = struct.unpack('>IB', f.read(5))
            return tag, f.read(n - 1)
        r1 = self.get('/v1/devices/d1/stream.avcc?fps=60')
        self.assertEqual([env(r1)[0] for _ in range(3)], [4, 1, 2])
        present(self.frames, 21, 90)
        self.assertEqual(env(r1)[0], 3)
        t0 = time.monotonic()
        r2 = self.get('/v1/devices/d1/stream.avcc?fps=60')
        got = [env(r2) for _ in range(4)]
        self.assertLess(time.monotonic() - t0, 0.5)              # no wait for a new keyframe
        self.assertEqual([t for t, _ in got], [4, 1, 2, 3])        # seed, avcC, the cached keyframe and the delta after it
        self.assertEqual(got[0][1][:2], b'\xff\xd8')
        present(self.frames, 22, 150)
        self.assertEqual(env(r1)[0], 3)                       # both viewers get the next frame
        self.assertEqual(env(r2)[0], 3)
        stats = json.load(self.get('/v1/stats'))
        live = [e for e in stats['encoders'] if not e.get('ended') and e['device'] == 'd1']
        self.assertEqual(len(live), 1)
        self.assertEqual((live[0]['joins'], live[0]['mid_joins'], live[0]['viewers_max'], live[0]['idr_requests']), (2, 1, 2, 0))
        pid = live[0]['pid']
        r1.close()
        time.sleep(0.6)
        self.assertTrue(os.path.exists('/proc/%d' % pid))        # one viewer left: the encoder keeps running
        present(self.frames, 23, 60)
        self.assertEqual(env(r2)[0], 3)
        for k in range(V.AVCC_JOIN_GOP + 2):   # a long GOP: the next joiner gets a seed, then an IDR from a new encoder
            present(self.frames, 30 + k, 40 + k)
            env(r2)
        t0 = time.monotonic()
        r3 = self.get('/v1/devices/d1/stream.avcc?fps=60')
        got = [env(r3)[0] for _ in range(3)]
        self.assertLess(time.monotonic() - t0, 1.0)
        self.assertEqual(got, [4, 1, 2])
        tags = []
        while 2 not in tags:   # the viewer already there gets the new avcC and keyframe too
            tags.append(env(r2)[0])
        self.assertIn(1, tags)
        r3.close()
        r2.close()
        time.sleep(0.8)
        self.assertFalse(os.path.exists('/proc/%d' % pid) and b'ffmpeg' in open('/proc/%d/cmdline' % pid, 'rb').read())

    def test_buttons_and_rotate(self):
        """L4-0216: 0x04 back -> the CLI's back; home has no Frostline meaning and is refused; 0x07 -> frostline rotate when the
        kit has it, then a new 0x82 for the turned screen"""
        s, f, status = self.ws('/v1/devices/d1/input?ack=1')
        self.recv(f), self.recv(f)
        self.send(s, 4, {'button': 'home'})
        a = json.loads(self.recv(f)[1][1:])
        self.assertEqual((a['ok'], a['error']), (False, 'unsupported'))
        self.send(s, 4, {'button': 'back'})
        self.assertEqual(json.loads(self.recv(f)[1][1:])['cmd'], 'back')
        self.assertIn(['--device', 'd1', 'back'], self.calls)
        self.view.rotate = False
        self.send(s, 7, {'orientation': 'landscape_left'})
        self.assertEqual(json.loads(self.recv(f)[1][1:])['error'], 'unsupported')
        self.view.rotate = True
        try:
            (self.frames / 'scene-orientation').write_text('4\n')
            self.send(s, 7, {'orientation': 'landscape_left'})
            cfg = self.recv(f)[1]
            self.assertEqual(cfg[0], 0x82)
            self.assertEqual(json.loads(cfg[1:]), {'width': 874, 'height': 402, 'orientation': 'landscape_right'})
            self.assertTrue(json.loads(self.recv(f)[1][1:])['ok'])
            self.assertIn(['--device', 'd1', 'rotate', 'landscape-left', '--wait', '3'], self.calls)
        finally:
            self.view.rotate = False
            (self.frames / 'scene-orientation').unlink()
        s.close()

    def test_devices_hide_ended_and_name_slots(self):
        rows = {'devices': [{'device': None, 'state': 'ended'}, {'device': 'd1', 'state': 'ended'},
                            {'device': 'd3', 'state': 'ready', 'app': 'Settings'}, {'device': 'd2', 'state': 'failed'},
                            {'device': 'bg', 'internal': True, 'state': 'ready'}]}
        v = V.View(self.state, self.tok, '127.0.0.1', 0, True, cli_fn=lambda a, **k: (0, rows), slots=2, rotate=False)
        d = v.devices()
        self.assertEqual([(x['id'], x['booted'], x['name']) for x in d],
                         [('d3', True, 'iPhone 17 (d3)'), ('d1', False, 'iPhone 17 (d1)'), ('d2', False, 'iPhone 17 (d2)')])
        self.assertEqual(v.host_info()['input']['buttons'], ['back'])

    def test_cookie_cross_origin_refused(self):
        req = urllib.request.Request(self.base + '/v1/login', method='POST', headers={'Authorization': 'Bearer ' + self.tok})
        cookie = urllib.request.urlopen(req, timeout=10).headers['Set-Cookie'].split(';')[0]
        self.assertNotIn(self.tok, cookie)
        ok = urllib.request.urlopen(urllib.request.Request(self.base + '/v1/devices', headers={'Cookie': cookie}), timeout=10)
        self.assertEqual(ok.status, 200)
        req = urllib.request.Request(self.base + '/v1/devices/d1/close', data=b'{}', method='POST',
                                     headers={'Cookie': cookie, 'Origin': 'http://evil.example'})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(e.exception.code, 403)

    def test_open_is_an_op(self):
        req = urllib.request.Request(self.base + '/v1/devices/d2/open', data=b'{"app":"settings"}', method='POST',
                                     headers={'Authorization': 'Bearer ' + self.tok})
        r = urllib.request.urlopen(req, timeout=10)
        self.assertEqual(r.status, 202)
        op = json.load(r)['opId']
        for _ in range(50):
            o = json.load(self.get('/v1/ops/' + op))
            if o['state'] != 'starting':
                break
            time.sleep(0.05)
        self.assertEqual(o['state'], 'ready')
        self.assertIn(['--device', 'd2', 'up', 'settings'], self.calls)
        req = urllib.request.Request(self.base + '/v1/devices/d2/open', data=b'{"app":"--exec-host"}', method='POST',
                                     headers={'Authorization': 'Bearer ' + self.tok})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=10)
        self.assertEqual(e.exception.code, 400)


class Flv(unittest.TestCase):
    def test_flv_packets_and_envelope(self):
        def tag(kind, body):
            return bytes([kind]) + len(body).to_bytes(3, 'big') + b'\0' * 7 + body + (11 + len(body)).to_bytes(4, 'big')
        avcc_rec = bytes([1, 0x42, 0xc0, 0x1e, 0xff, 0xe1])
        stream = (b'FLV\x01\x01\0\0\0\x09' + b'\0' * 4 + tag(18, b'meta') + tag(9, bytes([0x17, 0, 0, 0, 0]) + avcc_rec) +
                  tag(9, bytes([0x17, 1, 0, 0, 0]) + b'\0\0\0\x02\x65\x88') + tag(9, bytes([0x27, 1, 0, 0, 0]) + b'\0\0\0\x01\x41'))
        out = list(V.flv_packets(io.BytesIO(stream)))
        self.assertEqual(out, [('config', avcc_rec), ('key', b'\0\0\0\x02\x65\x88'), ('delta', b'\0\0\0\x01\x41')])
        self.assertEqual(V.envelope(2, b'abc'), b'\0\0\0\x04\x02abc')   # length counts the tag (T3 AvccDemuxer)
        argv = V.x264_argv('/x/ffmpeg', 402, 874)
        for want in ('libx264', 'zerolatency', 'flv', '402x874', 'baseline'):
            self.assertIn(want, argv)


if __name__ == '__main__':
    unittest.main()
