"""lab 5 r24: the one-call laptop loop (`frostline forward metro`): Metro here, this machine's own Metro front (fetched
from the box's kit) exposed to the device through one forward, the launch gated on the front's ready signal, and the call
returns when the app's JavaScript has loaded through the front. The box is a fake transport; the front is a fake front the
test's transport serves as its `_front-source`, so the whole client-side orchestration is exercised."""
import importlib.machinery
import importlib.util
import io
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
import http.server
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

SRC = Path(__file__).resolve().parents[1] / 'frostline'
loader = importlib.machinery.SourceFileLoader('frostline_remote_loop', str(SRC))
spec = importlib.util.spec_from_loader('frostline_remote_loop', loader)
R = importlib.util.module_from_spec(spec)
loader.exec_module(R)

FAKE_FRONT = b'''#!/usr/bin/env python3
"""a stand-in for metro-ws-front.py: binds a port of the range, reports it, writes the ready file, answers the app state"""
import http.server, json, os, socket, sys, threading, time
first, _, last = sys.argv[1].partition('-')
port = None
for p in range(int(first), int(last or first) + 1):
    s = socket.socket()
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind(('127.0.0.1', p)); s.listen(16); port = p; break
    except OSError:
        s.close()
open(os.environ['FRONT_PORT_FILE'], 'w').write('%d\\n' % port)
open(os.environ['FRONT_READY_FILE'], 'w').write(json.dumps({'state': 'ready', 'detail': 'the manifest is held (fake)', 'upstream': sys.argv[2]}))
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == '/__frostline/app':
            body = json.dumps({'manifest': {'state': 'loaded', 'seconds': 0.0}, 'bundle': {'state': 'loaded', 'bytes': 42}, 'prewarm': None}).encode()
        elif self.path == '/__frostline/ready':
            body = open(os.environ['FRONT_READY_FILE'], 'rb').read()
        else:
            body = b'ok'
        self.send_response(200); self.send_header('Content-Type', 'application/json'); self.send_header('Content-Length', str(len(body))); self.end_headers(); self.wfile.write(body)
    def log_message(self, *a):
        pass
srv = http.server.ThreadingHTTPServer(('127.0.0.1', port), H, bind_and_activate=False)
srv.socket.close()
srv.socket = s
srv.server_address = ('127.0.0.1', port)
srv.serve_forever()
'''


FAKE_FRONT_EXITS = (b"import os, sys\nopen(os.environ['FRONT_PORT_FILE'], 'w').write('39230\\n')   # a port in the range; then it dies\nsys.exit(0)\n" + FAKE_FRONT)


def free_port():
    s = socket.socket()
    s.bind(('127.0.0.1', 0))
    p = s.getsockname()[1]
    s.close()
    return p


class FakeMetro:
    """answers /status so the preflight passes"""
    def __init__(self):
        self.s = socket.socket()
        self.s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.s.bind(('127.0.0.1', 0))
        self.s.listen(4)
        self.port = self.s.getsockname()[1]
        threading.Thread(target=self.loop, daemon=True).start()

    def loop(self):
        while True:
            try:
                c, _ = self.s.accept()
            except OSError:
                return
            try:
                c.recv(4096)
                body = b'packager-status:running'
                c.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nConnection: close\r\nContent-Length: %d\r\n\r\n' % len(body) + body)
            finally:
                c.close()


class FakeT:
    def __init__(self, front_src=FAKE_FRONT, up_result=None):
        self.front_src, self.up_result, self.up_argv = front_src, up_result or {'ok': True, 'state': 'ready', 'ready_by': 'ui-ready'}, None

    def run(self, argv, stdin=None, capture=False, timeout=None):
        if argv == ['_front-source']:
            return SimpleNamespace(stdout=self.front_src, stderr=b'', returncode=0)
        if 'forward' in argv and argv[-2:] == ['address', '--json']:
            return SimpleNamespace(stdout=json.dumps({'ok': True, 'address': '127.9.9.9'}).encode() + b'\n', stderr=b'', returncode=0)
        if 'up' in argv:
            self.up_argv = list(argv)
            return SimpleNamespace(stdout=json.dumps(self.up_result).encode() + b'\n', stderr=b'', returncode=0)
        raise AssertionError('unexpected box call: %r' % (argv,))


class Loop(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = mock.patch.object(R, 'HOME', Path(self.tmp.name))
        self.home.start()
        self.addCleanup(self.home.stop)
        self.calls = []

        def fake_fwd(t, ctx, rest, device):
            self.calls.append(list(rest))
            if rest and rest[0] == 'add':
                return {'ok': True, 'cmd': 'forward', 'reach': '127.9.9.9:%s' % rest[1], 'address': '127.9.9.9'}
            return {'ok': True, 'cmd': 'forward allow'}
        self.fwd = mock.patch.object(R, 'forward_cmd', fake_fwd)
        self.fwd.start()
        self.addCleanup(self.fwd.stop)
        self.range = mock.patch.dict(os.environ, {'FROSTLINE_FRONT_RANGE': '39171-39230'})
        self.range.start()
        self.addCleanup(self.range.stop)

    def test_the_loop_carries_metro_through_its_own_front_and_gates_on_ready(self):
        metro = FakeMetro()
        t = FakeT()
        ctx = {'name': 'box', 'url': 'ssh://me@box', 'user': 'me', 'team': True}
        out = R.forward_metro(t, ctx, ['--port', str(metro.port), '--app', 'me/fwdrn', '--minutes', '5'], 'me')
        self.assertTrue(out['ok'], out)
        fport = out['front_port']
        self.assertTrue(39171 <= fport <= 39230)
        self.assertEqual(out['front']['ready'], 'ready')
        self.assertEqual(out['reach'], '127.9.9.9:%d' % fport)
        self.assertEqual(out['app']['loaded_s'] is not None, True)
        self.assertIn(['allow', 'localhost:%d' % fport], self.calls)
        self.assertIn(['add', str(fport), '--to', 'localhost:%d' % fport], self.calls)
        self.assertIn('--metro-url', t.up_argv)
        self.assertEqual(t.up_argv[t.up_argv.index('--metro-url') + 1], '127.9.9.9:%d' % fport)   # the app dials the forward
        self.assertEqual(t.up_argv[t.up_argv.index('--app') if '--app' in t.up_argv else t.up_argv.index('up') + 1], 'me/fwdrn')
        self.assertLess(out['front']['waited_s'], 30)
        self.assertLess(out['app']['loaded_s'], 60)
        # the front was fetched from the box's kit into the private config dir
        self.assertEqual((R.fwd_dir() / 'metro-front.py').read_bytes(), FAKE_FRONT)
        self.assertEqual(os.stat(R.fwd_dir() / 'metro-front.py').st_mode & 0o777, 0o600)
        try:
            os.kill(out['front_pid'], 15)
        except OSError:
            pass

    def test_upstream_must_use_metros_port(self):
        metro = FakeMetro()
        t = FakeT()
        ctx = {'name': 'box', 'url': 'ssh://me@box', 'user': 'me'}
        with self.assertRaises(R.Fail) as e:
            R.forward_metro(t, ctx, ['--port', str(metro.port), '--upstream', '127.0.0.1:%d' % (metro.port + 1)], 'me')
        self.assertEqual(e.exception.error, 'usage')
        self.assertIn("Metro's port", str(e.exception))

    def test_upstream_refusals_keep_every_shape(self):
        """r27 re-read fix: ipaddress parses the literal (no name resolution) - decimal, hex, octal, IPv4-mapped, a
        name, a trailing dot, an out-of-range dotted quad and non-ASCII digits are all refused"""
        metro = FakeMetro()
        t = FakeT()
        ctx = {'name': 'box', 'url': 'ssh://me@box', 'user': 'me'}
        port = metro.port
        for host in ('2130706433', '0x7f000001', '017700000001', '::ffff:127.0.0.1', 'elsewhere.example',
                     '127.0.0.1.', '127.999.999.999', '\uff11\uff12\uff17.0.0.1'):
            with self.subTest(host):
                with self.assertRaises(R.Fail) as e:
                    R.forward_metro(t, ctx, ['--port', str(port), '--upstream', '%s:%d' % (host, port)], 'me')
                self.assertEqual(e.exception.error, 'usage')
                self.assertIn('loopback', str(e.exception))

    def test_upstream_accepts_the_loopback_shapes(self):
        """r27 re-read fix: the literal loopback shapes still pass"""
        ctx = {'name': 'box', 'url': 'ssh://me@box', 'user': 'me'}
        for host in ('127.0.0.1', '127.9.9.9', '::1', 'localhost'):
            with self.subTest(host):
                metro = FakeMetro()
                t = FakeT()
                out = R.forward_metro(t, ctx, ['--port', str(metro.port), '--upstream', '%s:%d' % (host, metro.port),
                                               '--minutes', '1'], 'me')
                self.assertTrue(out['ok'], (host, out))
                try:
                    os.kill(out['front_pid'], 15)
                except OSError:
                    pass

    def test_a_failing_add_stops_the_front_and_re_raises(self):
        """r27 look fix: the loop's own test for the failure path - the front must not be left listening"""
        metro = FakeMetro()
        t = FakeT()
        ctx = {'name': 'box', 'url': 'ssh://me@box', 'user': 'me'}

        def failing(t, ctx, rest, device):
            if rest and rest[0] == 'add':
                raise R.Fail('forward', 'taken', 'the device already has a listener on that port')
            return {'ok': True, 'cmd': 'forward allow'}

        with mock.patch.object(R, 'forward_cmd', failing):
            with self.assertRaises(R.Fail) as e:
                R.forward_metro(t, ctx, ['--port', str(metro.port), '--minutes', '5'], 'me')
        self.assertIn('taken', str(e.exception))
        end, live = time.time() + 8, [1]
        while time.time() < end:
            live = []
            for p in range(39171, 39231):
                s = socket.socket()
                s.settimeout(0.2)
                try:
                    s.connect(('127.0.0.1', p))
                    live.append(p)
                except OSError:
                    pass
                finally:
                    s.close()
            if not live:
                break
            time.sleep(0.2)
        self.assertEqual(live, [], 'the front was left listening on %s' % live)

    def _live_in_the_range(self):
        live = []
        for p in range(39171, 39231):
            s = socket.socket()
            s.settimeout(0.2)
            try:
                s.connect(('127.0.0.1', p))
                live.append(p)
            except OSError:
                pass
            finally:
                s.close()
        return live

    def test_any_exception_during_add_stops_the_front(self):
        """r27 re-read fix: only Fail used to stop the front - an OSError left it listening"""
        metro = FakeMetro()
        t = FakeT()
        ctx = {'name': 'box', 'url': 'ssh://me@box', 'user': 'me'}

        def raising(t, ctx, rest, device):
            if rest and rest[0] == 'add':
                raise OSError('boom from the box side')
            return {'ok': True, 'cmd': 'forward allow'}

        with mock.patch.object(R, 'forward_cmd', raising):
            with self.assertRaises(OSError):
                R.forward_metro(t, ctx, ['--port', str(metro.port), '--minutes', '1'], 'me')
        end = time.time() + 8
        while time.time() < end and self._live_in_the_range():
            time.sleep(0.2)
        self.assertEqual(self._live_in_the_range(), [], 'the front was left listening')

    def test_a_front_that_exits_after_its_port_file_fails_fast(self):
        """r27 re-read fix: a dead front used to be reported ok:true with the forward left in place"""
        metro = FakeMetro()
        t = FakeT(front_src=FAKE_FRONT_EXITS)
        ctx = {'name': 'box', 'url': 'ssh://me@box', 'user': 'me'}
        t0 = time.time()
        with self.assertRaises(R.Fail) as e:
            R.forward_metro(t, ctx, ['--port', str(metro.port), '--minutes', '5', '--ready-timeout', '60'], 'me')
        self.assertLess(time.time() - t0, 20)                 # at once, not the whole ready wait
        self.assertIn('exited', str(e.exception))
        self.assertNotIn(['rm', str(metro.port)], self.calls)  # no forward existed yet at the port-file check

    def test_a_front_dying_during_the_ready_wait_fails_and_removes_the_forward(self):
        """r27 re-read fix: while waiting, its death fails at once with its output and the forward is removed"""
        metro = FakeMetro()
        slow = FAKE_FRONT.replace(
            b"open(os.environ['FRONT_READY_FILE'], 'w').write(json.dumps({'state': 'ready', 'detail': 'the manifest is held (fake)', 'upstream': sys.argv[2]}))",
            b'time.sleep(1.5); sys.exit(3)')
        t = FakeT(front_src=slow)
        ctx = {'name': 'box', 'url': 'ssh://me@box', 'user': 'me'}
        t0 = time.time()
        with self.assertRaises(R.Fail) as e:
            R.forward_metro(t, ctx, ['--port', str(metro.port), '--minutes', '5', '--ready-timeout', '60'], 'me')
        self.assertLess(time.time() - t0, 30)
        self.assertIn('died', str(e.exception))
        self.assertIn(['rm', str(metro.port)], self.calls)

    def test_a_front_older_than_the_no_rewrite_contract_says_to_update(self):
        """r27 look fix: a front without FRONT_DEVICE_PORT would break the loop silently; refuse with the update hint"""
        metro = FakeMetro()
        t = FakeT(front_src=FAKE_FRONT.replace(b'FRONT_DEVICE_PORT', b'FRONT_OLD_TOKEN'))
        ctx = {'name': 'box', 'url': 'ssh://me@box', 'user': 'me'}
        with self.assertRaises(R.Fail) as e:
            R.forward_metro(t, ctx, ['--port', str(metro.port)], 'me')
        self.assertEqual(e.exception.error, 'no-front')
        self.assertIn('frostline update', str(getattr(e.exception, 'next', '') or ''))

    def test_no_metro_here_says_what_to_start(self):
        t = FakeT()
        ctx = {'name': 'box', 'url': 'ssh://me@box', 'user': 'me'}
        with self.assertRaises(R.Fail) as e:
            R.forward_metro(t, ctx, ['--port', str(free_port())], 'me')
        self.assertEqual(e.exception.error, 'no-metro')
        self.assertIn('npx expo start --dev-client', e.exception.next)
        self.assertEqual(self.calls, [])

    def test_a_box_without_the_front_says_to_update(self):
        metro = FakeMetro()
        t = FakeT(front_src=b'# nothing like a front\n')
        ctx = {'name': 'box', 'url': 'ssh://me@box', 'user': 'me'}
        with self.assertRaises(R.Fail) as e:
            R.forward_metro(t, ctx, ['--port', str(metro.port)], 'me')
        self.assertEqual(e.exception.error, 'no-front')
        self.assertIn('update', e.exception.next)

    def test_an_up_that_fails_stops_the_loop(self):
        metro = FakeMetro()
        t = FakeT(up_result={'ok': False, 'error': 'bundle-failed', 'message': 'Metro refused the bundle'})
        ctx = {'name': 'box', 'url': 'ssh://me@box', 'user': 'me'}
        out = R.forward_metro(t, ctx, ['--port', str(metro.port), '--app', 'me/fwdrn'], 'me')
        self.assertFalse(out['ok'])
        self.assertEqual(out['up']['error'], 'bundle-failed')


if __name__ == '__main__':
    unittest.main()
