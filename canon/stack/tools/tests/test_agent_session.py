"""R13 piece 1: an agent session is one MCP connection (`frostline mcp` makes it and hands its calls FROSTLINE_SESSION); its device
is a-<id>. The default device belongs to the session, never to the account (root's ruling 1, 11-20). The records are the caller's own
files; their lifetime is the Go front's (canon/go/session).
Run: python3 canon/ci/pr_check.py --suite canon/stack/tools --only test_agent_session"""
import importlib.util
import io
import json
import os
import stat
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS.parent))
sys.dont_write_bytecode = True
import frostline_session as SES  # noqa: E402


def _load(name):
    spec = importlib.util.spec_from_file_location('fl_agent_' + name, TOOLS / (name + '.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


C = _load('frostline_client_main')


def record(session_id, **fields):
    """a record as `frostline mcp` writes it"""
    return SES.write(dict({'id': session_id, 'device': SES.device_of(session_id), 'kind': 'mcp'}, **fields))


class Base(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        env = {'XDG_STATE_HOME': self.td.name, 'FROSTLINE_STATE': self.td.name}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        os.environ.pop(SES.ENV, None)
        os.environ.pop('FROSTLINE_DEVICE', None)


class Records(Base):

    def test_a_record_that_is_not_yours_or_is_a_link_is_not_read(self):
        rec = record('mine')
        p = SES.path_of('mine')
        target = Path(self.td.name) / 'elsewhere.json'
        target.write_text(p.read_text())
        p.unlink()
        p.symlink_to(target)
        self.assertIsNone(SES.read('mine'))
        with mock.patch.object(SES.os, 'getuid', return_value=os.getuid() + 1):
            p.unlink()
            p.write_text(json.dumps(rec))
            self.assertIsNone(SES.read('mine'))


    def test_the_environment_names_the_session_and_reading_it_writes_nothing(self):
        self.assertIsNone(SES.device())
        os.environ[SES.ENV] = 'agent7'
        self.assertEqual(SES.device(), 'a-agent7')
        self.assertFalse(SES.path_of('agent7').exists())
        os.environ[SES.ENV] = 'bad name'
        with self.assertRaises(SES.SessionError):
            SES.device()


class DefaultDevice(Base):

    def test_there_is_no_default_device_without_a_session(self):
        self.assertIsNone(C.read_default_device())
        self.assertFalse(C.write_default_device('d2'))

    def test_with_a_session_the_default_is_its_device_until_up_picks_another(self):
        record('abc12345')
        os.environ[SES.ENV] = 'abc12345'
        self.assertEqual(C.read_default_device(), 'a-abc12345')
        self.assertTrue(C.write_default_device('bob-2'))
        self.assertEqual(C.read_default_device(), 'bob-2')
        for bad in ('auto', '../x'):
            self.assertFalse(C.write_default_device(bad), bad)
        self.assertEqual(C.read_default_device(), 'bob-2')

    def test_two_sessions_of_one_account_never_share_a_default(self):
        record('one')
        record('two')
        os.environ[SES.ENV] = 'one'
        C.write_default_device('bob-2')
        os.environ[SES.ENV] = 'two'
        self.assertEqual(C.read_default_device(), 'a-two')
        os.environ[SES.ENV] = 'one'
        self.assertEqual(C.read_default_device(), 'bob-2')

    def test_status_shows_the_sessions_device(self):
        fake = SimpleNamespace(returncode=0, stdout=b'{"ok":true,"state":"ready","device":"a-x"}\n')
        buf = io.StringIO()
        with mock.patch.object(C.subprocess, 'run', return_value=fake), redirect_stdout(buf):
            C.status_as_caller(['status', '--json'], True, False, default_device='a-x')
        self.assertEqual(json.loads(buf.getvalue())['default_device'], 'a-x')

    def test_precedence_flag_over_env_over_the_sessions_device(self):
        seen = []

        def fake_run(argv, **kw):
            seen.append(argv)
            return SimpleNamespace(returncode=0, stdout=b'{"ok":true,"state":"idle"}\n')

        for cli_argv, env_val, want in (
            (['frostline', 'status', '--json'], None, 'a-sess1'),
            (['frostline', 'status', '--json'], 'fromenv', 'fromenv'),
            (['frostline', '--device', 'fromflag', 'status', '--json'], 'fromenv', 'fromflag'),
        ):
            seen.clear()
            env = {SES.ENV: 'sess1'}
            if env_val is not None:
                env['FROSTLINE_DEVICE'] = env_val
            with mock.patch.dict(os.environ, env, clear=False), mock.patch.object(sys, 'argv', cli_argv), \
                 mock.patch.object(C.subprocess, 'run', side_effect=fake_run), \
                 redirect_stdout(io.StringIO()):
                if env_val is None:
                    os.environ.pop('FROSTLINE_DEVICE', None)
                with self.assertRaises(SystemExit) as ex:
                    C.main()
            self.assertEqual(ex.exception.code, 0)
            self.assertEqual(seen[0][seen[0].index('--device') + 1], want, cli_argv)

    def test_a_bad_session_id_in_the_environment_is_refused_before_anything_runs(self):
        with mock.patch.dict(os.environ, {SES.ENV: 'bad name'}), mock.patch.object(sys, 'argv', ['frostline', 'status']), \
                mock.patch.object(C.subprocess, 'run') as ran, mock.patch('sys.stderr', new=io.StringIO()):
            with self.assertRaises(SystemExit) as ex:
                C.main()
        self.assertEqual(ex.exception.code, 2)
        ran.assert_not_called()




if __name__ == '__main__':
    unittest.main()
