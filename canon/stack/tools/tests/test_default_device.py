"""Part C (agent-loop lane): per-caller default device (`use [NAME|--clear]`, `up` sets it, `down` clears it,
`status` shows it; resolution precedence: --device > FROSTLINE_DEVICE > saved default-device file)."""
import importlib.util
import io
import json
import os
import stat
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS.parent))


def _load(name):
    spec = importlib.util.spec_from_file_location('fl_c_' + name, TOOLS / (name + '.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


C = _load('frostline_client')
M = _load('frostline_mcp')


class DefaultDevice(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.env = mock.patch.dict(os.environ, {'XDG_STATE_HOME': self.td.name})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_read_write_clear_and_permissions(self):
        self.assertIsNone(C.read_default_device())
        self.assertTrue(C.write_default_device('d2'))
        self.assertEqual(C.read_default_device(), 'd2')
        p = C.default_device_path()
        self.assertEqual(stat.S_IMODE(p.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)
        self.assertTrue(C.clear_default_device())
        self.assertIsNone(C.read_default_device())
        self.assertFalse(C.clear_default_device())

    def test_invalid_names_rejected_and_corrupt_file_ignored(self):
        for bad in ('auto', '../x', 'a b', '', 'd' * 30):
            self.assertFalse(C.write_default_device(bad), repr(bad))
        p = C.default_device_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text('auto\n')
        self.assertIsNone(C.read_default_device())
        p.write_text('../../etc/passwd\n')
        self.assertIsNone(C.read_default_device())

    def test_use_verb_set_show_clear_and_refuse_bad(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = C.use_as_caller(['use', 'd3'], True)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(buf.getvalue()), {'ok': True, 'cmd': 'use', 'default_device': 'd3'})

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = C.use_as_caller(['use'], True)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(buf.getvalue())['default_device'], 'd3')

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = C.use_as_caller(['use', '--clear'], True)
        self.assertEqual(rc, 0)
        self.assertEqual(json.loads(buf.getvalue()), {'ok': True, 'cmd': 'use', 'default_device': None, 'cleared': True})

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = C.use_as_caller(['use', 'auto'], True)
        self.assertEqual(rc, 2)
        self.assertFalse(json.loads(buf.getvalue())['ok'])

    def test_status_shows_default_device_and_up_records_it(self):
        C.write_default_device('d2')
        fake_status = SimpleNamespace(returncode=0, stdout=b'{"ok":true,"state":"ready","device":"d2"}\n')
        buf = io.StringIO()
        with mock.patch.object(C.subprocess, 'run', return_value=fake_status), redirect_stdout(buf):
            rc = C.run_with_project(['status', '--json'], None, True, False, default_device='d2', show_default=True)
        self.assertEqual(rc, 0)
        out = json.loads(buf.getvalue())
        self.assertEqual(out['default_device'], 'd2')

        # human status shows Default device line
        fake_human = SimpleNamespace(returncode=0, stdout=b'Running  T3Code\n')
        buf = io.StringIO()
        with mock.patch.object(C.subprocess, 'run', return_value=fake_human), redirect_stdout(buf):
            C.run_with_project(['status'], None, False, False, default_device='d2', show_default=True)
        self.assertIn('Default device  d2', buf.getvalue())

        # up --json records the allocated concrete device
        C.clear_default_device()
        fake_up = SimpleNamespace(returncode=0, stdout=b'{"ok":true,"state":"ready","device":"d4"}\n')
        buf = io.StringIO()
        with mock.patch.object(C.subprocess, 'run', return_value=fake_up), redirect_stdout(buf):
            rc = C.run_with_project(['up', 'Hello', '--json'], None, True, False, record_default=True)
        self.assertEqual(rc, 0)
        self.assertEqual(C.read_default_device(), 'd4')
        self.assertEqual(json.loads(buf.getvalue())['default_device'], 'd4')

        # failed up does NOT overwrite existing default
        fake_fail = SimpleNamespace(returncode=1, stdout=b'{"ok":false,"device":"d9","error":"failed"}\n')
        buf = io.StringIO()
        with mock.patch.object(C.subprocess, 'run', return_value=fake_fail), redirect_stdout(buf):
            C.run_with_project(['up', 'Bad', '--json'], None, True, False, record_default=True)
        self.assertEqual(C.read_default_device(), 'd4')

    def test_down_clears_matching_default_and_preserves_other(self):
        C.write_default_device('d2')
        fake_down = SimpleNamespace(returncode=0, stdout=b'{"ok":true,"state":"ended","device":"d9"}\n')
        buf = io.StringIO()
        with mock.patch.object(C.subprocess, 'run', return_value=fake_down), redirect_stdout(buf):
            C.run_down_with_jobs(['down', '--json'], ['down'], True, False,
                                 clear_default=True, saved_default='d2', explicit_device='d9')
        self.assertEqual(C.read_default_device(), 'd2')   # explicit other device: keep default!

        fake_down2 = SimpleNamespace(returncode=0, stdout=b'{"ok":true,"state":"ended","device":"d2"}\n')
        buf = io.StringIO()
        with mock.patch.object(C.subprocess, 'run', return_value=fake_down2), redirect_stdout(buf):
            C.run_down_with_jobs(['down', '--json'], ['down'], True, False,
                                 clear_default=True, saved_default='d2', explicit_device=None)
        self.assertIsNone(C.read_default_device())
        self.assertIsNone(json.loads(buf.getvalue())['default_device'])

    def test_precedence_flag_over_env_over_file(self):
        C.write_default_device('fromfile')
        seen = []

        def fake_run(argv, **kw):
            seen.append(argv)
            return SimpleNamespace(returncode=0, stdout=b'{"ok":true,"state":"idle"}\n')

        for cli_argv, env_val, want in (
            (['frostline', 'status', '--json'], None, 'fromfile'),
            (['frostline', 'status', '--json'], 'fromenv', 'fromenv'),
            (['frostline', '--device', 'fromflag', 'status', '--json'], 'fromenv', 'fromflag'),
        ):
            seen.clear()
            env = {'XDG_STATE_HOME': self.td.name}
            if env_val is not None:
                env['FROSTLINE_DEVICE'] = env_val
            with mock.patch.dict(os.environ, env, clear=False), \
                 mock.patch.object(sys, 'argv', cli_argv), \
                 mock.patch.object(C.subprocess, 'run', side_effect=fake_run), \
                 mock.patch.object(C, 'project_note', return_value=None), \
                 redirect_stdout(io.StringIO()):
                if env_val is None:
                    os.environ.pop('FROSTLINE_DEVICE', None)
                with self.assertRaises(SystemExit) as ex:
                    C.main()
            self.assertEqual(ex.exception.code, 0)
            self.assertIn('--device', seen[0])
            self.assertEqual(seen[0][seen[0].index('--device') + 1], want)

    def test_mcp_status_keeps_default_device(self):
        with mock.patch.object(M, 'DEFAULT_DEVICE', 'd2'):
            out = json.loads(M.shape_result('status', {}, json.dumps({'ok': True, 'state': 'ready', 'device': 'd2'}), 0))
        self.assertEqual(out['default_device'], 'd2')


if __name__ == '__main__':
    unittest.main()
