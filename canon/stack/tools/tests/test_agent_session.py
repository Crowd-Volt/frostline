"""R13 piece 1: an agent session is an MCP connection or a CLI caller with FROSTLINE_SESSION; its device is fixed by its name (a-<id>); the
default device belongs to the session, never to the account (root's ruling 1, 11-20). The records are the caller's own files.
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


def _load(name):
    spec = importlib.util.spec_from_file_location('fl_agent_' + name, TOOLS / (name + '.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


C = _load('frostline_client_main')
import frostline_mcp_member as M  # noqa: E402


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

    def run_cli(self, fn, *args):
        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = fn(*args)
        return rc, buf.getvalue()


class Records(Base):
    def test_a_session_has_a_device_named_from_it_and_its_record_is_private(self):
        rec = SES.start()
        self.assertRegex(rec['id'], r'^[0-9a-f]{8}$')
        self.assertEqual(rec['device'], 'a-' + rec['id'])
        self.assertIsNone(USERS.device_name_error(rec['device'], allow_auto=False))
        p = SES.path_of(rec['id'])
        self.assertEqual(stat.S_IMODE(p.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)
        named = SES.start('dj-lane')
        self.assertEqual(named['device'], 'a-dj-lane')
        self.assertEqual(SES.start('dj-lane')['created'], named['created'])   # a second start is a reconnect, not a new session

    def test_names_that_are_not_device_names_are_refused(self):
        for bad in ('../x', 'a b', 'x' * 15, '-x', 'x/y'):
            with self.subTest(bad=bad), self.assertRaises(SES.SessionError):
                SES.start(bad)
        with self.assertRaises(SES.SessionError):
            SES.start(grace=2)
        with self.assertRaises(SES.SessionError):
            SES.start(grace=100000)
        self.assertEqual(SES.start('x' * 14)['device'], 'a-' + 'x' * 14)   # the longest: 16 characters, still a device name

    def test_a_record_that_is_not_yours_or_is_a_link_is_not_read(self):
        rec = SES.start('mine')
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

    def test_the_environment_names_the_session_and_creates_it_once(self):
        self.assertIsNone(SES.device())
        os.environ[SES.ENV] = 'agent7'
        self.assertEqual(SES.device(), 'a-agent7')
        self.assertTrue(SES.path_of('agent7').is_file())
        os.environ[SES.ENV] = 'bad name'
        with self.assertRaises(SES.SessionError):
            SES.current()


class DefaultDevice(Base):
    def test_there_is_no_default_device_without_a_session(self):
        self.assertIsNone(C.read_default_device())
        self.assertFalse(C.write_default_device('d2'))
        rc, out = self.run_cli(C.use_as_caller, ['use', 'd2'], True)
        self.assertEqual(rc, 2)
        self.assertIn('no agent session', json.loads(out)['message'])
        self.assertIn('session start', json.loads(out)['next'])

    def test_with_a_session_the_default_is_its_device_and_use_changes_and_restores_it(self):
        os.environ[SES.ENV] = 'abc12345'
        self.assertEqual(C.read_default_device(), 'a-abc12345')
        rc, out = self.run_cli(C.use_as_caller, ['use', 'bob-2'], True)
        self.assertEqual((rc, json.loads(out)['default_device']), (0, 'bob-2'))
        self.assertEqual(C.read_default_device(), 'bob-2')
        rc, out = self.run_cli(C.use_as_caller, ['use'], True)
        self.assertEqual(json.loads(out)['default_device'], 'bob-2')
        rc, out = self.run_cli(C.use_as_caller, ['use', '--clear'], True)
        self.assertEqual(json.loads(out)['default_device'], 'a-abc12345')
        for bad in (['use', 'auto'], ['use', '../x'], ['use', 'a', 'b']):
            self.assertEqual(self.run_cli(C.use_as_caller, bad, True)[0], 2, bad)
        self.assertEqual(C.read_default_device(), 'a-abc12345')

    def test_two_sessions_of_one_account_never_share_a_default(self):
        os.environ[SES.ENV] = 'one'
        C.write_default_device('bob-2')
        os.environ[SES.ENV] = 'two'
        self.assertEqual(C.read_default_device(), 'a-two')
        os.environ[SES.ENV] = 'one'
        self.assertEqual(C.read_default_device(), 'bob-2')

    def test_up_does_not_make_its_device_the_accounts_default(self):
        fake_up = SimpleNamespace(returncode=0, stdout=b'{"ok":true,"state":"ready","device":"d4"}\n')
        buf = io.StringIO()
        with mock.patch.object(C.subprocess, 'run', return_value=fake_up), redirect_stdout(buf):
            rc = C.run_with_project(['up', 'Hello', '--json'], None, True, False)
        self.assertEqual(rc, 0)
        self.assertIsNone(C.read_default_device())
        self.assertFalse((Path(self.td.name) / 'frostline' / 'default-device').exists())

    def test_status_shows_the_sessions_device(self):
        fake = SimpleNamespace(returncode=0, stdout=b'{"ok":true,"state":"ready","device":"a-x"}\n')
        buf = io.StringIO()
        with mock.patch.object(C.subprocess, 'run', return_value=fake), redirect_stdout(buf):
            C.run_with_project(['status', '--json'], None, True, False, default_device='a-x', show_default=True)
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
                 mock.patch.object(C.subprocess, 'run', side_effect=fake_run), mock.patch.object(C, 'project_note', return_value=None), \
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


class SessionVerb(Base):
    def test_start_prints_the_line_that_makes_a_shell_the_session_and_list_shows_it(self):
        rc, out = self.run_cli(C.session_as_caller, ['session', 'start', '--name', 'lane1'], True)
        o = json.loads(out)
        self.assertEqual((rc, o['session'], o['device'], o['export']), (0, 'lane1', 'a-lane1', 'export FROSTLINE_SESSION=lane1'))
        rc, plain = self.run_cli(C.session_as_caller, ['session', 'start'], False)
        self.assertRegex(plain.strip(), r'^export FROSTLINE_SESSION=[0-9a-f]{8}$')
        rc, out = self.run_cli(C.session_as_caller, ['session', 'list'], True)
        rows = json.loads(out)['sessions']
        self.assertEqual(len(rows), 2)
        self.assertIn('lane1', {r['id'] for r in rows})
        self.assertIsNone(json.loads(out)['session'])
        os.environ[SES.ENV] = 'lane1'
        rc, out = self.run_cli(C.session_as_caller, ['session'], True)
        self.assertEqual((json.loads(out)['session'], json.loads(out)['device']), ('lane1', 'a-lane1'))

    def test_end_removes_the_record_and_names_the_device_to_stop(self):
        SES.start('gone1')
        with mock.patch.object(SES, 'teardown', return_value=(0, ['api'], {'ok': True})) as tear:
            rc, out = self.run_cli(C.session_as_caller, ['session', 'end', 'gone1'], True)
        o = json.loads(out)
        self.assertEqual((rc, o['ended'], o['device'], o['stopped']), (0, 'gone1', 'a-gone1', ['api']))
        self.assertEqual(tear.call_args.args[0]['id'], 'gone1')
        self.assertNotIn('started_before', tear.call_args.kwargs)   # REVIEW-1286 F3: a person's end means what runs there now
        self.assertIsNone(SES.read('gone1'))
        rc, out = self.run_cli(C.session_as_caller, ['session', 'end', 'gone1'], True)
        self.assertEqual(rc, 2)

    def test_bad_words(self):
        for argv in (['session', 'start', '--bogus'], ['session', 'start', '--name', '../x'], ['session', 'start', '--grace', '1'],
                     ['session', 'start', '--grace', 'x'], ['session', 'frob']):
            with self.subTest(argv=argv):
                rc, out = self.run_cli(C.session_as_caller, argv, True)
                self.assertEqual(rc, 2)
                self.assertEqual(json.loads(out)['error'], 'usage')


class McpConnection(Base):
    def test_the_words_for_the_session_are_taken_out_before_the_server_sees_them(self):
        argv, opts = C.take_session_args(['mcp', '--session', 'abc', '--keep', '--grace=30', '--name', 'n1', '--member-out', '/x'])
        self.assertEqual(argv, ['mcp', '--member-out', '/x'])
        self.assertEqual(opts, {'session': 'abc', 'keep': True, 'grace': '30', 'name': 'n1'})
        self.assertEqual(C.take_session_args(['status']), (['status'], {}))

    def test_a_connection_is_a_session_with_a_device_and_tells_the_agent(self):
        sent, started = [], []

        def fake_run(argv, env, invoke, stdin, stdout, device, default_device=None, session=None, on_input_end=None):
            sent.append((device(), default_device(), session()))
            if on_input_end is not None:
                on_input_end()   # REVIEW-1286 F1: the connection stamps when it left; the keeper ends only what began before
                left = SES.read(session()['id'])
                sent[-1] += ((left.get('left_at'), left.get('left_pid')),)
            return 0

        with mock.patch.object(M, 'run', fake_run), mock.patch.object(C, 'sudo_argv', lambda p, i: p), mock.patch.object(C, 'env_for', lambda j: {}), \
                mock.patch.object(C, 'DEVICE_ARG', None), \
                mock.patch.object(SES, 'ensure_keeper', lambda sid, client: started.append((sid, client))):
            rc = C.mcp_staged(['mcp'], False, False)
            self.assertEqual(rc, 0)
            device, saved, info = sent[0][:3]
            self.assertRegex(device, r'^a-[0-9a-f]{8}$')
            self.assertEqual((saved, info['device']), (device, device))
            self.assertEqual(info['id'], os.environ[SES.ENV])
            self.assertEqual(SES.read(info['id'])['pid'], os.getpid())
            self.assertEqual(sent[0][3][1], os.getpid())
            self.assertIsInstance(sent[0][3][0], float)
            first = info['id']
            self.assertEqual(started, [(first, os.path.abspath(C.ENTRY))])   # one keeper for the session, started by its connection
            os.environ.pop(SES.ENV)
            C.mcp_staged(['mcp'], False, False)
            self.assertNotEqual(sent[1][2]['id'], first)   # another connection is another session
            os.environ.pop(SES.ENV)
            C.mcp_staged(['mcp', '--session', first], False, False)
            self.assertEqual(sent[2][2]['id'], first)    # a reconnect names it
            os.environ.pop(SES.ENV)
            self.assertEqual(C.mcp_staged(['mcp', '--session', 'bad name'], False, False), 2)
            os.environ.pop(SES.ENV, None)
            count = len(started)
            C.mcp_staged(['mcp', '--keep'], False, False)
            self.assertEqual(len(started), count)         # --keep: no keeper, the device stays until `frostline session end`
            self.assertTrue(SES.read(sent[-1][2]['id'])['keep'])
            os.environ.pop(SES.ENV, None)
            with mock.patch.object(SES, 'ensure_keeper', side_effect=RuntimeError('no job table')), mock.patch('sys.stderr', new=io.StringIO()) as err:
                self.assertEqual(C.mcp_staged(['mcp'], False, False), 0)   # a connection without a keeper still works, and says so
            self.assertIn('no keeper for session', err.getvalue())


class ServiceSide(unittest.TestCase):
    """what the service user decides: who may start an agent session's device, and what a call with no device and no session does"""
    def setUp(self):
        sys.argv = ['frostline']
        import frostline as F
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
        with tempfile.TemporaryDirectory() as d:
            self.assertTrue(USERS.may_start('flbob', 'a-1b2c3d4e', Path(d)))
            self.assertTrue(USERS.may_start('flbob', 'a-dj-lane', Path(d)))
            self.assertFalse(USERS.may_start('flbob', 'd3', Path(d)))
            self.assertFalse(USERS.may_start('flbob', 'a-' + 'x' * 15, Path(d)))
            self.assertFalse(USERS.may_start('flbob', 'flalice-2', Path(d)))
            with mock.patch.object(USERS, 'members', lambda: ['flbob', 'flalice']), mock.patch.object(USERS, 'is_admin', lambda u: False):
                self.assertIsNone(USERS.device_check('up', 'a-1b2c3d4e', Path(d), 'flbob', False, False))
                (Path(d) / 'owner.json').write_text(json.dumps({'owner': 'flalice'}))   # once claimed it is theirs alone
                refused = USERS.device_check('up', 'a-1b2c3d4e', Path(d), 'flbob', False, False)
                self.assertIn('belongs to flalice', refused[0])

    def test_with_two_devices_up_and_no_device_named_the_call_is_refused_and_both_are_listed(self):
        code, emitted, setter = self.call('status', {'bob': 'bob', 'a-1b2c3d4e': 'bob', 'flalice': 'alice'})
        self.assertEqual(code, 2)
        self.assertEqual(emitted[0]['devices'], ['a-1b2c3d4e', 'bob'])
        self.assertEqual(emitted[0]['error'], 'usage')
        self.assertIn('session start', emitted[0]['next'])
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


class Leaving(Base):
    """the keeper: nothing while the connection lives; the device goes when it has been gone for the grace"""
    def loop(self, sid, script, grace=None, polls=60, **kw):
        """run keep_loop with a clock that moves one second per poll; script(poll_number, clock) may change the world; -> (why, teardowns)"""
        now = [1000.0]
        seen = []
        n = [0]

        def sleep(_s):
            n[0] += 1
            now[0] += 1.0
            if n[0] > polls:
                SES.end(sid)   # a test that never ends the loop ends the session
            script(n[0], now[0])

        with mock.patch.object(SES, 'teardown', lambda rec, client, say=None, **k: (seen.append((rec['id'], rec.get('device'), dict(rec), now[0])) or (0, [], {}))):
            why = SES.keep_loop(sid, '/client', poll=0, clock=lambda: now[0], sleep=sleep, **kw)
        return why, seen

    def session(self, sid='k1', grace=10, **more):
        SES.start(sid, grace=grace, kind='mcp', pid=os.getpid())
        if more:
            SES.update(sid, **more)
        return sid

    def test_a_connection_that_lives_is_never_torn_down(self):
        sid = self.session()
        why, seen = self.loop(sid, lambda n, now: None, polls=30)
        self.assertEqual((why, seen), ('ended', []))

    def test_a_connection_that_comes_back_within_the_grace_keeps_its_device(self):
        sid = self.session(grace=10)
        state = {'up': True}

        def script(n, now):
            if n == 3:
                state['up'] = False
            if n == 9:   # gone 6 polls of 10
                state['up'] = True
            if n == 12:
                state['cleared'] = (SES.read(sid) or {}).get('gone_at') is None
            if n == 25:
                SES.end(sid)
        with mock.patch.object(SES, 'connected', lambda rec: state['up']):
            why, seen = self.loop(sid, script)
        self.assertEqual((why, seen), ('ended', []))
        self.assertTrue(state.get('cleared'), 'the mark of the connection that left stayed after it came back')

    def test_a_connection_gone_for_the_grace_takes_its_device_down_once_and_ends_the_session(self):
        sid = self.session(grace=10)
        state = {'up': True, 'gone_at': None}

        def script(n, now):
            if n == 3:
                state['up'] = False
            if not state['up'] and not state['gone_at'] and (SES.read(sid) or {}).get('gone_at'):
                state['gone_at'] = now
        with mock.patch.object(SES, 'connected', lambda rec: state['up']):
            why, seen = self.loop(sid, script)
        self.assertEqual(why, 'left')
        self.assertEqual([x[:2] for x in seen], [('k1', 'a-k1')])
        self.assertIsNone(SES.read(sid))

    def test_the_grace_is_the_records_or_two_minutes_and_not_a_poll_sooner(self):
        for grace, expected in ((None, 120), (30, 30)):
            sid = 'g%s' % (grace or 0)
            SES.start(sid, grace=grace, kind='mcp', pid=os.getpid())
            with mock.patch.object(SES, 'connected', lambda rec: False):
                why, seen = self.loop(sid, lambda n, now: None, polls=300)
            self.assertEqual((why, len(seen)), ('left', 1))
            waited = seen[0][3] - seen[0][2]['gone_at']
            self.assertGreaterEqual(waited, expected)
            self.assertLessEqual(waited, expected + 1)

    def test_keep_and_a_cli_session_are_never_torn_down(self):
        SES.start('kept', keep=True, kind='mcp', pid=os.getpid())
        self.assertEqual(self.loop('kept', lambda n, now: None)[0], 'kept')
        SES.start('cli1', kind='cli')
        self.assertEqual(self.loop('cli1', lambda n, now: None)[0], 'cli')

    def test_a_reconnect_in_the_instant_of_the_teardown_wins(self):
        sid = self.session(grace=5)
        real_locked, inside = SES.locked, [False]

        @__import__('contextlib').contextmanager
        def locked(session_id):
            with real_locked(session_id):
                inside[0] = True
                try:
                    yield
                finally:
                    inside[0] = False
        # the connection is gone for every poll, and is back when the keeper looks again under the lock
        with mock.patch.object(SES, 'connected', lambda rec: inside[0]), mock.patch.object(SES, 'locked', locked):
            why, seen = self.loop(sid, lambda n, now: SES.end(sid) if n > 40 else None)
        self.assertEqual(seen, [])


class KeeperProcess(Base):
    """a real keeper process, a real connection process killed with SIGKILL, a stand-in client that records what it was asked"""
    def setUp(self):
        super().setUp()
        self.client = Path(self.td.name) / 'client.py'
        self.calls = Path(self.td.name) / 'calls.txt'
        self.client.write_text('import sys\nopen(%r, "a").write(" ".join(sys.argv[1:]) + "\\n")\n' % str(self.calls))
        self.procs = []
        self.addCleanup(lambda: [p.kill() for p in self.procs if p.poll() is None])

    def connection(self):
        import subprocess
        p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])
        self.procs.append(p)
        return p

    def keeper(self, sid):
        import subprocess
        p = subprocess.Popen([sys.executable, '-B', str(TOOLS / 'frostline_session.py'), '_keep', sid, str(self.client)],
                             env=dict(os.environ, HOME=self.td.name), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.procs.append(p)
        return p

    def test_a_killed_connection_nobody_has_collected_yet_is_gone(self):
        import signal
        import time
        conn = self.connection()
        SES.start('zomb1', kind='mcp', pid=conn.pid)
        self.assertTrue(SES.connected(SES.read('zomb1')))
        os.kill(conn.pid, signal.SIGKILL)   # a zombie until the parent (this test) waits for it: its /proc entry is still there
        deadline = time.time() + 5
        while SES.pid_stat(conn.pid) and SES.pid_stat(conn.pid)[0] != 'Z' and time.time() < deadline:
            time.sleep(0.02)
        self.assertEqual(SES.pid_stat(conn.pid)[0], 'Z')
        self.assertFalse(SES.connected(SES.read('zomb1')))
        conn.wait()
        self.assertFalse(SES.connected(SES.read('zomb1')))
        self.assertIsNone(SES.connected({'id': 'x'}))
        self.assertFalse(SES.connected({'id': 'x', 'pid': conn.pid, 'pid_start': 1}))   # a later process with the number

    def test_ensure_keeper_starts_one_job_of_the_member_per_session_and_not_two(self):
        import frostline_svc as S
        conn = self.connection()
        SES.start('own1', kind='mcp', pid=conn.pid)
        self.addCleanup(lambda: [S.stop(n) for n in S.names()])
        self.assertTrue(SES.ensure_keeper('own1', str(self.client)))
        self.assertFalse(SES.ensure_keeper('own1', str(self.client)))
        job = S.current(S.scope_key('keep-own1', 'keeper'))
        self.assertEqual((job['kind'], job['state'] in ('running', 'ready')), ('job', True))
        self.assertIn('_keep', job['argv'])
        self.assertTrue(SES.ensure_keeper('own2', str(self.client)) if SES.start('own2', kind='mcp', pid=conn.pid) else False)

    def test_kill_the_connection_and_the_device_goes_at_the_grace_not_before(self):
        import time
        conn = self.connection()
        SES.start('real1', grace=5, kind='mcp', pid=conn.pid)
        keeper = self.keeper('real1')
        time.sleep(2.5)
        self.assertFalse(self.calls.exists())
        conn.kill()
        killed = time.time()
        conn.wait()
        keeper.wait(timeout=30)
        took = time.time() - killed
        self.assertEqual(keeper.returncode, 0)
        # down-by-session: the keeper names the connection's time, so a session started on the device after it left is not stopped
        self.assertRegex(self.calls.read_text().strip(), r'^--device a-real1 down --json --why session keeper: agent session real1 left '
                         r'\(connection gone since [0-9.]+\) --started-before [0-9.]+$')
        self.assertGreaterEqual(took, 4.5, 'the device left before the grace')
        self.assertLessEqual(took, 5 + 5, 'the device left more than 5 s after the grace')
        self.assertIsNone(SES.read('real1'))

    def test_a_session_nobody_named_takes_its_saved_data_with_it_and_a_named_one_keeps_it(self):
        import time
        conn = self.connection()
        anon = SES.start(kind='mcp', grace=5, pid=conn.pid)
        self.assertTrue(anon['anon'])
        self.assertNotIn('anon', SES.start('named1', kind='mcp', grace=5, pid=conn.pid))
        self.assertTrue(SES.start(anon['id'], kind='mcp')['anon'])    # a reconnect to it stays what it was
        keepers = [self.keeper(anon['id']), self.keeper('named1')]
        conn.kill()
        conn.wait()
        for k in keepers:
            k.wait(timeout=30)
        lines = self.calls.read_text().splitlines()
        downs = lambda dev: [x for x in lines if x.startswith('--device %s down --json ' % dev) and ' --started-before ' in x]   # noqa: E731
        self.assertEqual(len(downs(anon['device'])), 1)
        self.assertIn('--device %s data clear --all --json' % anon['device'], lines)
        self.assertEqual(len(downs('a-named1')), 1)
        self.assertNotIn('--device a-named1 data clear --all --json', lines)

    def test_a_connection_that_returns_before_the_grace_keeps_everything(self):
        import time
        first, second = self.connection(), self.connection()
        SES.start('real2', grace=8, kind='mcp', pid=first.pid)
        keeper = self.keeper('real2')
        time.sleep(1.5)
        first.kill()
        first.wait()
        time.sleep(3)
        self.assertIsNotNone(SES.read('real2').get('gone_at'))
        SES.start('real2', pid=second.pid)    # `frostline mcp --session real2`
        time.sleep(3)
        self.assertIsNone(SES.read('real2').get('gone_at'))
        self.assertIsNone(keeper.poll())
        self.assertFalse(self.calls.exists())
        second.kill()
        second.wait()
        keeper.wait(timeout=30)
        self.assertTrue(self.calls.exists())   # and it leaves for the second connection's end, as for the first


if __name__ == '__main__':
    unittest.main()
