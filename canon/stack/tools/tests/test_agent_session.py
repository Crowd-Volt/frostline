"""R13 piece 1: an agent session is one MCP connection (`frostline mcp` makes it and hands its calls FROSTLINE_SESSION); its device
is a-<id>. The default device belongs to the session, never to the account (root's ruling 1, 11-20). The records are the caller's own
files; their lifetime is the Go front's (canon/go/cli/session).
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
import frostline_users as USERS  # noqa: E402
from owner_store_fake import owner_store  # noqa: E402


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
        env = {'XDG_STATE_HOME': self.td.name}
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


class ServiceSide(unittest.TestCase):
    """what the service user decides: who may start an agent session's device, and what a call with no device and no session does"""
    def setUp(self):
        sys.argv = ['frostline']
        import frostline_core as F
        self.F = F

    def sessions(self, owners):
        """live sessions (device -> owner) as live_sessions() and read_owner() would give them"""
        paths = [(Path('/state/devices') / d / 'session.json', {'id': 's-' + d}) for d in owners]
        return mock.patch.object(self.F, 'live_sessions', lambda: paths), mock.patch.object(self.F.USERS, 'read_owner', lambda devdir: owners.get(Path(devdir).name))

    def call(self, cmd, owners, caller='bob', given=False):
        a, b = self.sessions(owners)
        emitted = []
        with a, b, mock.patch.object(self.F, 'MULTI', True), mock.patch.object(self.F, 'CALLER', caller), mock.patch.object(self.F, 'GATED', False), \
                mock.patch.object(self.F, 'SOLO', False), mock.patch.object(self.F, '_DEV_GIVEN', given), mock.patch.object(self.F, 'DEVICE', 'bob'), \
                mock.patch.object(self.F, 'set_device') as setter, mock.patch.object(self.F, 'emit', emitted.append), \
                mock.patch.dict(os.environ, {}, clear=False):
            try:
                self.F._sessionless_device(cmd)
                code = None
            except SystemExit as e:
                code = e.code
            return code, emitted, [c.args for c in setter.call_args_list]

    def test_a_member_may_start_an_agent_sessions_device_and_only_those_besides_their_own(self):
        with tempfile.TemporaryDirectory() as root, owner_store() as owners:
            d = Path(root) / 'devices' / 'a-1b2c3d4e'
            d.mkdir(parents=True)
            self.assertTrue(USERS.may_start('flbob', 'a-1b2c3d4e', Path(d)))
            self.assertTrue(USERS.may_start('flbob', 'a-dj-lane', Path(d)))
            self.assertFalse(USERS.may_start('flbob', 'd3', Path(d)))
            self.assertFalse(USERS.may_start('flbob', 'a-' + 'x' * 15, Path(d)))
            self.assertFalse(USERS.may_start('flbob', 'flalice-2', Path(d)))
            with mock.patch.object(USERS, 'members', lambda: ['flbob', 'flalice']), mock.patch.object(USERS, 'is_admin', lambda u: False):
                self.assertIsNone(USERS.device_check('up', 'a-1b2c3d4e', Path(d), 'flbob', False, False))
                owners.claim(d, 'flalice')   # once claimed it is theirs alone
                refused = USERS.device_check('up', 'a-1b2c3d4e', Path(d), 'flbob', False, False)
                self.assertIn('belongs to flalice', refused[0])

    def test_with_two_devices_up_and_no_device_named_the_call_is_refused_and_both_are_listed(self):
        code, emitted, setter = self.call('status', {'bob': 'bob', 'a-1b2c3d4e': 'bob', 'flalice': 'alice'})
        self.assertEqual(code, 2)
        self.assertEqual(emitted[0]['devices'], ['a-1b2c3d4e', 'bob'])
        self.assertEqual(emitted[0]['error'], 'usage')
        self.assertIn('export FROSTLINE_DEVICE=NAME', emitted[0]['next'])
        self.assertEqual(setter, [])
        for cmd in ('look', 'tap', 'down', 'screenshot'):
            self.assertEqual(self.call(cmd, {'bob': 'bob', 'a-x': 'bob'})[0], 2, cmd)

    def test_with_exactly_one_device_up_the_call_goes_to_it_and_other_members_devices_do_not_count(self):
        code, emitted, setter = self.call('status', {'bob-2': 'bob', 'flalice': 'alice', 'flcarol': 'carol'})
        self.assertEqual((code, emitted, setter), (None, [], [('bob-2',)]))
        self.assertEqual(self.call('status', {'bob': 'bob', 'flalice': 'alice'})[2], [])   # it is already the device the call has

    def test_nothing_changes_for_up_for_a_named_device_for_no_device_up_or_for_a_command_that_acts_on_no_device(self):
        two = {'bob': 'bob', 'a-x': 'bob'}
        self.assertEqual(self.call('up', two), (None, [], []))
        self.assertEqual(self.call('status', two, given=True), (None, [], []))
        self.assertEqual(self.call('status', {}), (None, [], []))
        for cmd in ('apps', 'devices', 'add', 'help', 'session', 'svc', 'ps'):
            self.assertEqual(self.call(cmd, two), (None, [], []), cmd)


if __name__ == '__main__':
    unittest.main()
