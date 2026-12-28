"""canon4.33 L4-0184 (task 3): `relaunch --app` re-checks the Metal auto rule instead of relying on `up`'s decision. A new app
the rule would turn on, switched into a device that started without Metal, is refused with metal-mismatch + a next; the
reverse (a Metal device, a non-Metal app) is fine. _session_metal_on reads the running session's decision; _metal_mismatch is
the pure decision; _new_app_metal_on reuses launch.py's flutter_metal_auto through the staged probe layout."""
import ast
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent


def _load(names):
    tree = ast.parse((HERE.parent / 'frostline_core.py').read_text())
    fns = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    ns = {'os': os, 'json': __import__('json'), 'time': __import__('time'), 'shutil': shutil, 'Path': Path}
    exec(compile(ast.Module(body=fns, type_ignores=[]), 'frostline.py', 'exec'), ns)
    return ns


class FakeLaunch:
    """A minimal stand-in for launch.py's flutter_metal_auto (the rule the fix reuses, never copies)."""

    def __init__(self, on=True, raise_=False):
        self.on, self.raise_ = on, on
        self.raise_ = raise_
        self.seen = None

    def flutter_metal_auto(self, app_directory, recipe):
        apps = sorted((Path(app_directory) / 'expanded').glob('*.app'))
        self.seen = str(Path(app_directory) / 'expanded')
        self.apps = [a.name for a in apps]
        if self.raise_:
            raise RuntimeError('boom')
        return {'need': self.on, 'on': self.on, 'why': 'fake'}


class SessionMetalTest(unittest.TestCase):
    def setUp(self):
        self.d = Path(scratch_dir(self.addCleanup))
        self.ns = _load({'_session_metal_on'})

    def tearDown(self):
        shutil.rmtree(self.d)

    def run_dir(self, launch_stdout=''):
        run = self.d / 'run'
        (run / 'run').mkdir(parents=True)
        (run / 'run/launch.stdout').write_text(launch_stdout)
        return run

    def test_explicit_tokens(self):
        self.assertFalse(self.ns['_session_metal_on']({'variant': 'device+noindiummetal'}))
        self.assertTrue(self.ns['_session_metal_on']({'variant': 'device+indiummetal'}))

    def test_auto_marker_on(self):
        run = self.run_dir('... canon4.22 launch: indiummetal on for this Metal app (imports ...; noindiummetal = off)\n')
        self.assertTrue(self.ns['_session_metal_on']({'variant': 'device', 'run': str(run)}))

    def test_no_marker_is_off(self):
        run = self.run_dir('canon4.19 launch: services=False auto=False\n')
        self.assertFalse(self.ns['_session_metal_on']({'variant': 'device', 'run': str(run)}))

    def test_unreadable_is_none(self):
        self.assertIsNone(self.ns['_session_metal_on']({'run': str(self.d / 'missing')}))


class MetalMismatchTest(unittest.TestCase):
    def setUp(self):
        self.d = Path(scratch_dir(self.addCleanup))
        self.ns = _load({'_metal_mismatch'})

    def tearDown(self):
        shutil.rmtree(self.d)

    def test_refuse_when_device_off_and_app_wants_metal(self):
        self.assertTrue(self.ns['_metal_mismatch'](False, True))
        self.assertTrue(self.ns['_metal_mismatch'](None, False) is False)

    def test_no_refusal_when_device_on_or_app_nonmetal(self):
        self.assertFalse(self.ns['_metal_mismatch'](True, True))   # Metal device, Metal app: fine
        self.assertFalse(self.ns['_metal_mismatch'](True, False))  # Metal device, non-Metal app: fine
        self.assertFalse(self.ns['_metal_mismatch'](False, False))
        self.assertFalse(self.ns['_metal_mismatch'](None, True))    # cannot tell the device state: do not guess


class NewAppMetalTest(unittest.TestCase):
    def setUp(self):
        self.d = Path(scratch_dir(self.addCleanup))
        self.ns = _load({'_new_app_metal_on'})
        self.ns['APPS'] = self.d / 'frostline-apps'
        app = self.d / 'X.app'
        app.mkdir()
        (app / 'Info.plist').write_bytes(b'fake')
        (app / 'X').write_text('exe')
        self.app = str(app)

    def tearDown(self):
        shutil.rmtree(self.d)

    def test_on(self):
        L = FakeLaunch(on=True)
        self.assertTrue(self.ns['_new_app_metal_on'](L, self.app, {}) is True)
        self.assertEqual(L.apps, ['X.app'])   # the staged probe layout the rule scans (expanded/<app>.app)

    def test_off(self):
        L = FakeLaunch(on=False)
        self.assertFalse(self.ns['_new_app_metal_on'](L, self.app, {}))

    def test_error_is_none(self):
        self.assertIsNone(self.ns['_new_app_metal_on'](FakeLaunch(raise_=True), self.app, {}))


class MetalRefusedTest(unittest.TestCase):
    """first-run-metal 12-14: up refuses, before boot, an app launch.py's rule says needs Metal the host cannot give"""

    class Fail(Exception):
        def __init__(self, code: str, message: str, **extra: object) -> None:
            super().__init__(message)
            self.code, self.extra = code, extra

    def setUp(self) -> None:
        self.d = Path(scratch_dir(self.addCleanup))
        self.ns = _load({'metal_refused', '_packages_next'})
        (self.d / 'core.json').write_text('{}')
        tree = ast.parse((HERE.parent.parent / 'runner' / 'launch.py').read_text())
        keep: list[ast.stmt] = [n for n in tree.body if (isinstance(n, ast.FunctionDef) and n.name == 'metal_refusal')
                or (isinstance(n, ast.Assign) and 'SHADER_COMPILER_PACKAGES' in ast.unparse(n))]
        launch: dict = {}
        exec(compile(ast.Module(body=keep, type_ignores=[]), 'launch.py', 'exec'), launch)
        self.rule = {'need': True, 'on': False, 'why': 'Flutter.framework', 'missing': ['libllvm19', 'libdrm2'],
                     'detail': ['libLLVM.so.19.1']}
        fake = SimpleNamespace(metal_refusal=launch['metal_refusal'], expand=lambda r: r,
                               flutter_metal_auto=lambda d, r, app=None: self.rule)
        self.ns.update(RECIPE=self.d / 'core.json', Fail=self.Fail, _launch_module=lambda: fake, ERR=__import__('frostline_errors'))

    def test_refused_with_fix(self) -> None:
        with self.assertRaises(self.Fail) as e:
            self.ns['metal_refused'](str(self.d), 'device', 'Habo')
        self.assertEqual(e.exception.code, 'unsupported')
        self.assertIn('ready but draw blank', str(e.exception))
        said = self.ns['ERR'].settled(dict(e.exception.extra))
        self.assertEqual((said['next'], said['or']), ('sudo apt install libllvm19 libdrm2', ['frostline up Habo --variant noindiummetal']))
        self.assertEqual(e.exception.extra['why'], 'metal')
        self.assertTrue(str(e.exception.extra['instead']).startswith('frostline up Habo --variant noindiummetal'))

    def test_explicit_variant_and_usable_host_launch(self) -> None:
        self.assertIsNone(self.ns['metal_refused'](str(self.d), 'device+noindiummetal', 'Habo'))
        self.assertIsNone(self.ns['metal_refused'](str(self.d), 'indiummetal', 'Habo'))
        self.rule = dict(self.rule, on=True)
        self.assertEqual(self.ns['metal_refused'](str(self.d), None, 'Habo'), self.rule)   # a claim goes by it (_standby_decisions)


if __name__ == '__main__':
    unittest.main()
