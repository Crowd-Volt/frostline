"""lab 5 r16: the laptop end of `frostline forward` and the scoped sync: the allowlist is default-deny and exact, the box can
only name a forward, a monorepo sync sends the app and the workspace packages it depends on, and both ends speak the same
frames (the kit's frostline_forward.py against this client)."""
import importlib.machinery
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SRC = Path(__file__).resolve().parents[1] / 'frostline'
loader = importlib.machinery.SourceFileLoader('frostline_remote_fwd', str(SRC))
spec = importlib.util.spec_from_loader('frostline_remote_fwd', loader)
R = importlib.util.module_from_spec(spec)
loader.exec_module(R)
KIT = Path(__file__).resolve().parents[2] / 'stack' / 'tools'


class Allowlist(unittest.TestCase):
    def setUp(self):
        self.tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.p = mock.patch.object(R, 'HOME', Path(self.tmp))
        self.p.start()
        self.ctx = {'name': 'box', 'url': 'ssh://me@box', 'user': 'me', 'team': True}

    def tearDown(self):
        self.p.stop()

    def test_nothing_is_allowed_by_default_not_even_localhost(self):
        self.assertEqual(R.fwd_allowed(), [])
        with self.assertRaises(R.Fail) as e:
            R.forward_cmd(R.LocalTransport(), self.ctx, ['8081'], 'me')
        self.assertEqual(e.exception.error, 'not-allowed')
        self.assertIn('frostline forward allow localhost:8081', e.exception.next)

    def test_allow_is_one_exact_host_and_port(self):
        R.forward_cmd(None, self.ctx, ['allow', 'API.internal.example:443'], 'me')
        self.assertEqual(R.fwd_allowed(), ['api.internal.example:443'])
        self.assertEqual(os.stat(R.fwd_allow_file()).st_mode & 0o777, 0o600)
        for bad in ('*:443', 'api.internal.example:*', 'api.internal.example', '10.0.0.0/8:22', 'a b:1', 'host:0', 'host:70000', '-oProxy:1'):
            with self.assertRaises(R.Fail, msg=bad):
                R.forward_cmd(None, self.ctx, ['allow', bad], 'me')
        with self.assertRaises(R.Fail) as e:   # another port of an allowed host is still refused
            R.forward_cmd(R.LocalTransport(), self.ctx, ['8443', '--to', 'api.internal.example:8443'], 'me')
        self.assertEqual(e.exception.error, 'not-allowed')
        R.forward_cmd(None, self.ctx, ['disallow', 'api.internal.example:443'], 'me')
        self.assertEqual(R.fwd_allowed(), [])

    def test_device_side_spelling(self):
        R.forward_cmd(None, self.ctx, ['allow', 'localhost:8081'], 'me')
        for bad in (['x'], ['8081', '9'], ['0'], ['host name:80'], ['8081', '--to']):
            with self.assertRaises(R.Fail, msg=bad):
                R.forward_cmd(R.LocalTransport(), self.ctx, bad, 'me')



class Frames(unittest.TestCase):
    def test_both_ends_agree(self):
        sys.path.insert(0, str(KIT))
        import frostline_forward as F
        self.assertEqual((R.F_HDR.format, R.F_MAX), (F.HDR.format, F.MAX_PAYLOAD))
        names = ('HELLO', 'OPEN', 'OPENED', 'FAIL', 'DATA', 'EOF', 'CLOSE', 'PING', 'PONG', 'EVENT', 'BYE')
        self.assertEqual([getattr(R, 'F_' + n) for n in names], [getattr(F, n) for n in names])
        r, w = os.pipe()
        F.Mux(None, os.fdopen(w, 'wb', 0)).send(F.OPEN, 7, {'id': '8081'})
        self.assertEqual(R.FMux(os.fdopen(r, 'rb', 0), None).recv(), (R.F_OPEN, 7, b'{"id": "8081"}'))


class HttpReconnect(unittest.TestCase):
    def test_reconnects_an_http_stream_after_eof(self) -> None:
        ctx = {'name': 'box'}
        target = R.HttpTransport('https://box.example', 'token')
        hello = json.dumps({'address': '127.150.1.2', 'session': 'device-session'}).encode()
        ready = R.F_HDR.pack(R.F_HELLO, 0, len(hello)) + hello
        bye = b'{"reason":"down"}'
        stopped = R.F_HDR.pack(R.F_BYE, 0, len(bye)) + bye

        def stream(data: bytes) -> mock.Mock:
            return mock.Mock(stdin=io.BytesIO(), stdout=io.BytesIO(data), stderr=io.BytesIO())

        with tempfile.TemporaryDirectory() as scratch, mock.patch.object(R, 'HOME', Path(scratch)), \
                mock.patch.object(target, 'stream', side_effect=[stream(ready), stream(ready + stopped)]) as open_stream, \
                mock.patch('signal.signal'), mock.patch.object(R, 'FWD_RECONNECT_STEPS', (0,)):
            spec = {'id': '8081', 'port': 8081, 'to': 'localhost:8081'}
            self.assertEqual(R.fwd_daemon(target, ctx, 'd1', spec), 0)
            self.assertEqual(open_stream.call_count, 2)
            self.assertEqual(R.fwd_recent(ctx, 'd1')[0]['reconnects'], 1)

    def test_status_keeps_box_errors_and_ended_reasons(self) -> None:
        ctx = {'name': 'box'}
        target = mock.Mock()
        with mock.patch.object(R, 'fwd_list', return_value=[]), mock.patch.object(R, 'fwd_recent', return_value=[]):
            target.run.return_value = mock.Mock(returncode=0, stdout=b'{"ok":true,"forwards":[],"ended":[{"id":"8081"}]}')
            self.assertEqual(R.forward_cmd(target, ctx, ['status'], 'd1')['ended_on_box'], [{'id': '8081'}])
            target.run.side_effect = R.Fail('scope', 'device unavailable')
            reply = R.forward_cmd(target, ctx, ['status'], 'd1')
            self.assertFalse(reply['ok'])
            self.assertEqual(reply['box_error']['error'], 'scope')


class Scope(unittest.TestCase):
    def mono(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        def pkg(rel, name, deps=()):
            (root / rel).mkdir(parents=True)
            (root / rel / 'package.json').write_text(json.dumps({'name': name, 'dependencies': {d: '*' for d in deps}}))
        (root / 'package.json').write_text(json.dumps({'name': 'mono', 'private': True, 'workspaces': ['apps/*', 'packages/*']}))
        (root / 'yarn.lock').write_text('')
        (root / 'patches').mkdir()
        pkg('apps/mobile', '@x/mobile', ['@x/ui', 'react-native', 'expo'])
        pkg('apps/web', '@x/web', ['@x/ui'])
        pkg('apps/admin', '@x/admin')
        pkg('packages/ui', '@x/ui', ['@x/tokens'])
        pkg('packages/tokens', '@x/tokens')
        pkg('packages/server', '@x/server')
        return root

    def test_the_app_and_what_it_depends_on(self):
        root = self.mono()
        sc = R.workspace_scope(root, root / 'apps/mobile')
        self.assertEqual(sc['packages'], ['@x/mobile', '@x/tokens', '@x/ui'])
        self.assertEqual(sc['left_out'], ['@x/admin', '@x/server', '@x/web'])
        self.assertTrue({'package.json', 'yarn.lock', 'patches', 'apps/mobile', 'packages/ui', 'packages/tokens'} <= set(sc['only']))
        self.assertFalse({'apps/web', 'packages/server'} & set(sc['only']))
        self.assertIsNone(R.workspace_scope(root, root))                       # the root itself: everything
        self.assertIsNone(R.workspace_scope(root / 'apps/mobile', root / 'apps/mobile'))


if __name__ == '__main__':
    unittest.main()
