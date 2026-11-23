"""lab 5 r16: the laptop end of `frostline forward` and the scoped sync: the allowlist is default-deny and exact, the box can
only name a forward, a monorepo sync sends the app and the workspace packages it depends on, and both ends speak the same
frames (the kit's frostline_forward.py against this client)."""
import importlib.machinery
import importlib.util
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

    def test_https_context_says_what_is_missing(self):
        R.forward_cmd(None, self.ctx, ['allow', 'localhost:8081'], 'me')
        with self.assertRaises(R.Fail) as e:
            R.forward_cmd(R.HttpTransport('https://box.example', 't'), self.ctx, ['8081'], 'me')
        self.assertEqual(e.exception.error, 'unsupported')
        self.assertIn('/v1/forward', e.exception.message)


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

    def test_react_native_and_node_version(self):
        root = self.mono()
        self.assertTrue(R.is_react_native(root / 'apps/mobile'))
        self.assertFalse(R.is_react_native(root / 'packages/server'))
        self.assertEqual(R.node_major(root / 'apps/mobile', root), 22)         # nothing said
        (root / '.nvmrc').write_text('v20.11.1\n')
        self.assertEqual(R.node_major(root / 'apps/mobile', root), 20)
        (root / 'apps/mobile/.node-version').write_text('24\n')
        self.assertEqual(R.node_major(root / 'apps/mobile', root), 24)         # the app's own word first


if __name__ == '__main__':
    unittest.main()
