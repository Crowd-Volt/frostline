"""agent-loop lane, item 3: `frostline svc` and `frostline job`: your own background processes, started detached with a readiness
check and stopped by down. The supervisor and the commands are real (small shell and python commands); the state folder is a
scratch one. What is held: ownership and modes, every way a job ends and what is written, secrets never in the log or the record,
the whole process group stopped, a killed supervisor leaving no command behind, the client's hooks (svc, job, wait --for job:NAME, down).
Run: python3 -m unittest canon/stack/tools/tests/test_svc.py"""
from _scratch import scratch_dir
import importlib.util
import io
import json
import pwd
import os
import signal
import sys
import textwrap
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

TOOLS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS_DIR))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS_DIR.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-svc-'))
sys.dont_write_bytecode = True
_argv = sys.argv
sys.argv = ['frostline']
import frostline_mcp as M          # noqa: E402
import frostline_mcp_member as MM  # noqa: E402
import frostline_project as P      # noqa: E402
import frostline_svc as S          # noqa: E402
sys.argv = _argv
_cspec = importlib.util.spec_from_file_location('frostline_client_svc', TOOLS_DIR / 'frostline_client_main.py')
FCL = importlib.util.module_from_spec(_cspec)
_cspec.loader.exec_module(FCL)


class Base(unittest.TestCase):
    def setUp(self):
        self.state = Path(scratch_dir(prefix='fl-svc-s-')).resolve()
        env = mock.patch.dict(os.environ, {'XDG_STATE_HOME': str(self.state), 'HOME': str(self.state / 'home')})
        env.start()
        self.addCleanup(env.stop)
        (self.state / 'home').mkdir()
        self.addCleanup(self.stop_all)

    def stop_all(self):
        for n in S.names():
            try:
                S.stop(n)
            except Exception:   # noqa: BLE001
                pass

    def up(self, name, *words, verb='svc', action='up'):
        return S.run(verb, [action, name, *words])

    def wait_state(self, name, states, seconds=15):
        end = time.time() + seconds
        while time.time() < end:
            j = S.current(name)
            if j and j['state'] in states:
                return j
            time.sleep(0.1)
        self.fail('%s never reached %s: %s' % (name, states, S.current(name)))


class Lifecycle(Base):
    def test_a_service_with_a_readiness_check_returns_when_it_is_ready_and_down_stops_it(self):
        out = self.up('web', '--port', 'auto', '--ready', 'http://127.0.0.1:${PORT}/', '--', sys.executable, '-m', 'http.server', '${PORT}', '--bind', '127.0.0.1')
        job = out['jobs'][0]
        self.assertEqual((job['state'], job['kind']), ('ready', 'svc'))
        self.assertTrue(job['port'] and job['ready_s'] is not None and 0 < job['expires_in_s'] <= S.DEFAULT_TTL_S)
        self.assertEqual(job['argv'][3], str(job['port']))
        pid = job['pid']
        self.assertIsNotNone(S.proc_start(pid))
        down = S.run('svc', ['down', 'web'])
        self.assertEqual((down['was_running'], down['stopped'][0]['state'], down['stopped'][0]['reason']), (1, 'stopped', 'down'))
        self.assertIsNone(S.proc_start(pid))

    def test_the_state_is_yours_alone(self):
        self.up('a', '--', 'sleep', '30')
        root = S.jobs_root()
        folder = root / 'a@default'   # a job is kept under NAME@DEVICE (the default device when none is named)
        for path, mode in ((root, 0o700), (folder, 0o700), (folder / 'job.json', 0o600), (folder / 'log', 0o600)):
            self.assertEqual(os.stat(path).st_mode & 0o777, mode, path)
        text = (folder / 'job.json').read_text()
        self.assertNotIn('"env"', text)

    def test_a_job_that_ends_says_its_exit_code_and_its_last_lines(self):
        S.run('job', ['run', 'j', '--', 'sh', '-c', 'echo one; echo two >&2; exit 3'])
        got = S.wait('j', 10)
        self.assertEqual((got['state'], got['exit_code'], got['ok']), ('exited', 3, False))
        self.assertEqual(got['tail'], ['one', 'two'])
        S.run('job', ['run', 'fine', '--', 'true'])
        self.assertTrue(S.wait('fine', 10)['ok'])

    def test_a_service_that_dies_at_once_is_an_error_with_its_output(self):
        with self.assertRaises(S.SvcError) as c:
            self.up('x', '--ready', 'port:9', '--', 'sh', '-c', 'echo bye; exit 2')
        self.assertEqual(c.exception.kind, 'exited')
        self.assertEqual(c.exception.extra['job']['tail'], ['bye'])
        self.assertIn('svc logs x', c.exception.extra['next'])

    def test_readiness_never_met_stops_it_and_keeps_the_log_tail(self):
        with self.assertRaises(S.SvcError) as c:
            self.up('slow', '--ready', 'port:9', '--ready-timeout', '1', '--', 'sh', '-c', 'echo starting; sleep 60')
        self.assertEqual(c.exception.kind, 'not-ready')
        job = self.wait_state('slow', S.TERMINAL)
        self.assertEqual((job['state'], job['tail']), ('not-ready', ['starting']))
        self.assertIsNone(S.proc_start(job['pid']))

    def test_log_readiness_and_the_expiry(self):
        out = self.up('l', '--ready', 'log:listening on', '--ttl', '2', '--', 'sh', '-c', 'echo listening on 1; sleep 60')
        self.assertEqual(out['jobs'][0]['state'], 'ready')
        job = self.wait_state('l', S.TERMINAL, 12)
        self.assertEqual((job['state'], job['reason']), ('stopped', 'ttl'))

    def test_one_name_runs_once(self):
        self.up('a', '--', 'sleep', '30')
        with self.assertRaises(S.SvcError) as c:
            self.up('a', '--', 'sleep', '30')
        self.assertEqual(c.exception.kind, 'running')
        self.assertIn('svc down a', c.exception.extra['next'])
        S.run('svc', ['down', 'a'])
        self.up('a', '--', 'sleep', '30')   # and again once it is stopped

    def test_stop_ends_the_whole_group_and_a_killed_supervisor_leaves_nothing(self):
        self.up('tree', '--', 'sh', '-c', 'sleep 311 & sleep 312 & wait')
        job = S.current('tree')
        group = job['pid']
        time.sleep(0.4)
        self.assertTrue(self.group_alive(group))
        S.run('svc', ['down', 'tree'])
        time.sleep(0.3)
        self.assertFalse(self.group_alive(group))
        self.up('orphan', '--', 'sleep', '313')
        job = S.current('orphan')
        os.kill(job['supervisor']['pid'], signal.SIGKILL)
        time.sleep(0.5)
        self.assertIsNone(S.proc_start(job['pid']))
        got = S.current('orphan')
        self.assertEqual((got['state'], got['reason']), ('dead', 'its supervisor is gone'))

    @staticmethod
    def group_alive(pgid):
        try:
            os.killpg(pgid, 0)
            return True
        except ProcessLookupError:
            return False

    def test_a_job_tied_to_a_session_stops_with_it(self):
        S.start('tied', ['sleep', '40'], session='default', ttl_s=60)
        S.start('free', ['sleep', '41'])
        stopped = S.stop_session('default')
        self.assertEqual([x['name'] for x in stopped], ['tied'])
        self.assertEqual(S.current('free')['state'], 'running')
        self.assertEqual(S.current('tied')['reason'], 'session')

    def test_a_job_with_no_session_is_refused_when_none_is_up(self):
        with self.assertRaises(S.SvcError) as c:
            S.run('svc', ['up', 'x', '--session', '--', 'sleep', '1'], session=None)
        self.assertEqual(c.exception.kind, 'no-session')
        out = S.run('svc', ['up', 'y', '--session', '--', 'sleep', '30'], session=('d2', 100))
        self.assertEqual(out['jobs'][0]['session'], 'd2')
        self.assertLessEqual(out['jobs'][0]['expires_in_s'], 100 + S.SESSION_SLACK_S)


FAKE_SECRET = 'abcd-' + 'secret-1234'   # joined: no secret-shaped text in the tree


class Secrets(Base):
    def test_env_file_values_reach_the_command_but_never_the_log_or_the_record(self):
        env = self.state / 's.env'
        env.write_text('TOKEN=' + FAKE_SECRET + '\nOTHER=zz\n')
        os.chmod(env, 0o600)
        S.run('job', ['run', 'sec', '--env-file', str(env), '--', 'sh', '-c', 'echo t=$TOKEN; echo again $TOKEN'])
        got = S.wait('sec', 10)
        self.assertEqual(got['tail'], ['t=***', 'again ***'])
        self.assertNotIn(FAKE_SECRET, (S.job_dir('sec') / 'log').read_text())
        self.assertNotIn(FAKE_SECRET, (S.job_dir('sec') / 'job.json').read_text())
        self.assertNotIn(FAKE_SECRET, json.dumps(S.public(S.current('sec'))))

    def test_metro_bonjour_default_and_project_override(self):
        from unittest.mock import patch

        file = self.state / 'metro.env'
        file.write_text('EXPO_UNSTABLE_BONJOUR=1\n')
        file.chmod(0o600)
        check = [sys.executable, '-c', 'import os,sys; sys.exit(os.environ.get("EXPO_UNSTABLE_BONJOUR") != sys.argv[1])']
        with patch.dict(os.environ):
            os.environ.pop('EXPO_UNSTABLE_BONJOUR', None)
            S.start('metro-default', check + ['0'], kind='job', metro=True)
            self.assertTrue(S.wait('metro-default', 5)['ok'])
            S.start('metro-override', check + ['1'], kind='job', metro=True, env_file=file)
            self.assertTrue(S.wait('metro-override', 5)['ok'])

    def test_an_env_file_others_can_read_is_refused(self):
        env = self.state / 'open.env'
        env.write_text('TOKEN=' + FAKE_SECRET + '\n')
        os.chmod(env, 0o644)
        with self.assertRaises(S.SvcError) as c:
            S.run('job', ['run', 'x', '--env-file', str(env), '--', 'true'])
        self.assertIn('mode 600', c.exception.message)


class Rules(Base):
    def test_names_ports_readiness_and_ttl_are_checked(self):
        for bad in ('../x', '-x', 'a b', '', 'x' * 60):
            with self.assertRaises(S.SvcError, msg=bad):
                S.job_dir(bad)
        for spec in ('http://example.com/', 'port:0', 'port:x', 'log:(', 'tcp:1', 'nope'):
            with self.assertRaises(S.SvcError, msg=spec):
                S.parse_ready(spec)
        for spec in ('http://127.0.0.1:1/h', 'http://localhost/', 'port:8080', 'log:ready'):
            self.assertEqual(S.parse_ready(spec), spec)
        for bad in (['up', 'x', '--ttl', '0', '--', 'true'], ['up', 'x', '--ttl', '999999', '--', 'true'], ['up', 'x', '--port', 'abc', '--', 'true'],
                    ['up', 'x'], ['up', '--', 'true'], ['logs'], ['nope', 'x']):
            with self.assertRaises(S.SvcError, msg=bad):
                S.run('svc', bad)
        with self.assertRaises(S.SvcError):
            S.run('job', ['up', 'x', '--', 'true'])
        with self.assertRaises(S.SvcError):
            S.run('svc', ['run', 'x', '--', 'true'])

    def test_a_shared_port_is_said_on_a_team_box(self):
        out = S.run('svc', ['up', 'p', '--port', 'auto', '--', 'sleep', '30'], multi_user=True)
        self.assertIn('other accounts', out['jobs'][0]['shared_port'])
        out = S.run('svc', ['up', 'q', '--', 'sleep', '30'], multi_user=True)   # a service with no port named at all is still on a shared box
        self.assertIn('other accounts', out['jobs'][0]['shared_port'])
        out = S.run('job', ['run', 'jj', '--', 'sleep', '30'], multi_user=True)   # a job opens no port of its own
        self.assertNotIn('shared_port', out['jobs'][0])

    def test_a_command_that_cannot_start_is_failed_with_the_reason(self):
        with self.assertRaises(S.SvcError) as c:
            self.up('nope', '--', '/no/such/program')
        self.assertEqual(c.exception.kind, 'failed')
        self.assertIn('could not start', c.exception.message)

    def test_old_ended_jobs_are_forgotten_and_live_ones_never(self):
        S.run('job', ['run', 'old', '--', 'true'])
        S.wait('old', 10)
        S.start('live', ['sleep', '30'])
        job = S.read_job('old')
        job['ended'] = time.time() - S.KEEP_ENDED_S - 5
        S.write_job('old', job)
        names = [j['name'] for j in S.run('svc', ['status'])['jobs']]
        self.assertEqual(names, ['live'])

    def test_logs_tail_and_grep_and_a_big_log_is_trimmed(self):
        S.run('job', ['run', 'chatty', '--', 'sh', '-c', 'for i in 1 2 3 4 5 6; do echo line $i; done'])
        S.wait('chatty', 10)
        self.assertEqual(S.run('svc', ['logs', 'chatty', '--tail', '2'])['lines'], ['line 5', 'line 6'])
        self.assertEqual(S.run('svc', ['logs', 'chatty', '--grep', '3'])['lines'], ['line 3'])
        log = S.Log(str(self.state / 'big.log'), [])
        chunk = (b'x' * 99 + b'\n') * 1000
        for _ in range(int(S.LOG_CAP / len(chunk)) + 2):
            log.feed(chunk)
        self.assertLessEqual(os.path.getsize(self.state / 'big.log'), S.LOG_CAP)
        self.assertGreaterEqual(os.path.getsize(self.state / 'big.log'), S.LOG_KEEP)

    def test_unknown_names_are_errors_with_a_next(self):
        for words in (['status', 'zz'], ['logs', 'zz'], ['down', 'zz']):
            with self.assertRaises(S.SvcError) as c:
                S.run('svc', words)
            self.assertEqual(c.exception.kind, 'not-found')
        with self.assertRaises(S.SvcError) as c:
            S.wait('zz', 1)
        self.assertEqual(c.exception.kind, 'not-found')

    def test_wait_times_out_with_the_state_it_saw(self):
        S.start('long', ['sleep', '30'])
        with self.assertRaises(S.SvcError) as c:
            S.wait('long', 0.5)
        self.assertEqual((c.exception.kind, c.exception.extra['job']['state']), ('timeout', 'running'))


class ProjectServices(unittest.TestCase):
    def setUp(self):
        self.root = Path(scratch_dir(prefix='fl-svc-p-')).resolve()
        (self.root / '.frostline').mkdir()

    def write(self, text):
        (self.root / '.frostline' / 'project.yaml').write_text(textwrap.dedent(text))

    def test_services_are_read_from_the_project_file_inside_the_project(self):
        self.write("""
            app: MyApp
            services:
              backend:
                run: ./go.sh --port ${PORT}
                ready: http://127.0.0.1:${PORT}/health
                port: auto
                ttl: 120
                env_file: .env.local
                cwd: server
              ../evil:
                run: x
              broken:
                ready: port:1
              escape:
                run: x
                env_file: ../../etc/shadow
            """)
        services, problems = P.read_services(self.root)
        self.assertEqual(sorted(services), ['backend'])
        b = services['backend']
        self.assertEqual((b['run'], b['port'], b['ttl']), ('./go.sh --port ${PORT}', 'auto', 120.0))
        self.assertEqual((b['cwd_abs'], b['env_file_abs']), (str(self.root / 'server'), str(self.root / '.env.local')))
        self.assertEqual(len(problems), 3)
        self.assertEqual(P.read_project_file(self.root)[0], {'app': 'MyApp'})   # a nested key never becomes a top-level one

    def test_no_services_section_costs_nothing_and_says_nothing(self):
        self.write('app: MyApp\n')
        self.assertEqual(P.read_services(self.root), ({}, []))
        sm = P.summary(self.root, home=self.root / 'nohome')
        self.assertEqual(sm['services'], {})
        self.assertNotIn('services', P.public(sm))

    def test_up_and_status_name_the_services(self):
        self.write('services:\n  backend:\n    run: ./go.sh\n')
        sm = P.summary(self.root, home=self.root / 'nohome')
        self.assertEqual(P.public(sm)['services'], ['backend'])
        self.assertIn('services here: backend   (start one: frostline svc up backend)', P.line(sm))

    def test_a_service_by_name_runs_the_project_command_in_the_project(self):
        self.write('services:\n  web:\n    run: sh -c "pwd; echo $PORT; sleep 20"\n    port: auto\n    ttl: 60\n')
        services = P.read_services(self.root)[0]
        state = Path(scratch_dir(prefix='fl-svc-n-'))
        with mock.patch.dict(os.environ, {'XDG_STATE_HOME': str(state), 'HOME': str(state)}):
            try:
                out = S.run('svc', ['up', 'web'], project={'services': services})
                job = out['jobs'][0]
                self.assertEqual((job['cwd'], job['port'] is not None), (str(self.root), True))
                end = time.time() + 5
                lines = []
                while len(lines) < 2 and time.time() < end:
                    lines = S.tail_log('web')
                    time.sleep(0.1)
                self.assertEqual(lines, [str(self.root), str(job['port'])])
                with self.assertRaises(S.SvcError):
                    S.run('svc', ['up', 'other'], project={'services': services})
                again = S.run('svc', ['up', '--all'], project={'services': services})['jobs'][0]
                self.assertEqual((again['name'], again['already_running']), ('web', True))
            finally:
                for n in S.names():
                    S.stop(n)


class Client(Base):
    def setUp(self):
        super().setUp()
        self.repo = self.state / 'repo'
        (self.repo / '.frostline').mkdir(parents=True)
        self.cwd = os.getcwd()
        os.chdir(self.repo)
        self.addCleanup(os.chdir, self.cwd)

    def call(self, fn, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = fn(*args)
        return rc, out.getvalue(), err.getvalue()

    def test_svc_and_job_through_the_client_in_json_and_text(self):
        rc, out, _ = self.call(FCL.svc_as_caller, ['job', 'run', 'j', '--', 'sh', '-c', 'echo hi'], True, False)
        self.assertEqual((rc, json.loads(out)['cmd'], json.loads(out)['jobs'][0]['name']), (0, 'job', 'j'))
        S.wait('j', 10)
        rc, out, _ = self.call(FCL.svc_as_caller, ['svc', 'status'], False, False)
        self.assertEqual(rc, 0)
        self.assertIn('j  job  exited', out)
        rc, out, _ = self.call(FCL.svc_as_caller, ['svc', 'logs', 'j'], False, False)
        self.assertEqual(out.strip(), 'hi')

    def test_errors_keep_their_kind_exit_status_and_next(self):
        rc, out, _ = self.call(FCL.svc_as_caller, ['svc', 'down', 'nope'], True, False)
        o = json.loads(out)
        self.assertEqual((rc, o['ok'], o['error'], o['next']), (2, False, 'not-found', 'frostline svc status'))
        rc, _, err = self.call(FCL.svc_as_caller, ['svc', 'up', 'x', '--ready', 'port:9', '--ready-timeout', '1', '--', 'sh', '-c', 'echo noway; sleep 30'], False, False)
        self.assertEqual(rc, 1)
        self.assertIn('| noway', err)
        self.assertIn('Next:  frostline svc logs x', err)

    def test_wait_for_job_is_answered_here_only_for_your_own_jobs(self):
        self.assertIsNone(FCL.wait_job_as_caller(['wait', '--for', 'job:no-such', '--timeout', '1'], True))
        self.assertIsNone(FCL.wait_job_as_caller(['wait', '--for', 'ready'], True))
        self.call(FCL.svc_as_caller, ['job', 'run', 'ok', '--', 'true'], True, False)
        rc, out, _ = self.call(FCL.wait_job_as_caller, ['wait', '--for', 'job:ok', '--timeout', '10'], True)
        o = json.loads(out)
        self.assertEqual((rc, o['ok'], o['state'], o['condition']), (0, True, 'exited', 'job'))
        self.call(FCL.svc_as_caller, ['job', 'run', 'bad', '--', 'sh', '-c', 'echo boom; exit 4'], True, False)
        rc, out, _ = self.call(FCL.wait_job_as_caller, ['wait', '--for', 'job', 'bad', '--timeout=10'], True)
        o = json.loads(out)
        self.assertEqual((rc, o['error'], o['exit_code'], o['tail']), (1, 'job-failed', 4, ['boom']))
        self.assertEqual(o['message'], 'job bad exited with exit code 4')

    def test_down_stops_the_jobs_tied_to_its_session_and_says_so(self):
        S.start('tied', ['sleep', '40'], session='default')
        S.start('free', ['sleep', '41'])
        with mock.patch.object(FCL, 'sudo_argv', lambda args, interactive, device=None: [sys.executable, '-c', 'import json;print(json.dumps({"ok": True, "state": "ended"}))']):
            rc, out, _ = self.call(FCL.run_down_with_jobs, ['down'], ['down'], True, False)
        o = json.loads(out.splitlines()[-1])
        self.assertEqual((rc, o['state'], o['jobs_stopped']), (0, 'ended', ['tied']))
        self.assertEqual((S.current('tied')['state'], S.current('free')['state']), ('stopped', 'running'))
        with mock.patch.object(FCL, 'sudo_argv', lambda args, interactive, device=None: [sys.executable, '-c', 'print("+ stopped")']):
            S.start('tied2', ['sleep', '40'], session='d9')
            rc, out, _ = self.call(FCL.run_down_with_jobs, ['down', '--all'], ['down', '--all'], False, False)
        self.assertIn('+ stopped', out)
        self.assertIn('stopped with the session: tied2', out)


# the sleep arguments are unique to this test process: procs_with reads the box's process list, and two checks running these tests at
# once (the slots allow three) would each see the other's `sleep 63102`
SLEEP_BASE = str(10000 + os.getpid() % 80000)


def procs_with(*argv):
    """pids of yours whose whole command line is exactly ARGV (a longer line that merely mentions it is not a match)"""
    out = []
    for pid in S.my_pids():
        try:
            line = Path('/proc/%d/cmdline' % pid).read_bytes().split(b'\0')[:-1]
        except OSError:
            continue
        if [x.decode('utf-8', 'replace') for x in line] == list(argv) and pid != os.getpid():
            out.append(pid)
    return out


def wait_gone(*argv, seconds=8):
    end = time.time() + seconds
    while time.time() < end:
        if not procs_with(*argv):
            return True
        time.sleep(0.1)
    return False


class ServiceAccount(Base):
    def test_a_renamed_service_account_and_root_are_refused_on_every_path(self):
        import pwd
        me = pwd.getpwuid(os.getuid()).pw_name
        record = self.state / 'user'
        record.write_text(me + '\n')   # the install's own record names this account as the service account (install.sh --user NAME)
        with mock.patch.object(S, 'ACCOUNT_FILE', str(record)):
            for call in (lambda: S.run('svc', ['up', 'x', '--', 'sleep', '30']), lambda: S.run('job', ['run', 'x', '--', 'true']),
                         lambda: S.run('svc', ['status']), lambda: S.start('x', ['sleep', '30'])):
                with self.assertRaises(S.SvcError) as c:
                    call()
                self.assertEqual(c.exception.kind, 'usage')
                self.assertIn('not as the Frostline service account (%s)' % me, c.exception.message)
            rc, out, err = self.call(FCL.svc_as_caller, ['svc', 'up', 'x', '--', 'sleep', '30'], True, False)
            self.assertEqual((rc, json.loads(out)['error']), (2, 'usage'))
            self.assertEqual(S.names(), [])   # nothing was started
        other = [e.pw_name for e in pwd.getpwall() if e.pw_uid != os.getuid() and e.pw_uid != 0][:1]
        record.write_text((other[0] if other else 'daemon') + '\n')
        with mock.patch.object(S, 'ACCOUNT_FILE', str(record)):   # a real account that is not this one does not block
            S.start('fine', ['sleep', '30'])

    def test_the_guard_fails_closed_when_the_record_is_missing_empty_unreadable_or_names_nobody(self):
        installed = self.state / 'installed-mark'
        installed.write_text('x')
        record = self.state / 'user'
        cases = [('missing', None, 'is missing'), ('empty', '', 'is empty'), ('blank', '  \n', 'is empty'),
                 ('no such account', 'no-such-account-zz9\n', 'not an account on this box'), ('unreadable', 'x', 'cannot be read')]
        for label, text, said in cases:
            if record.exists() or record.is_symlink():
                os.chmod(record, 0o600)
                record.unlink()
            if text is not None:
                record.write_text(text)
            if label == 'unreadable':
                os.chmod(record, 0)
                if os.access(record, os.R_OK):
                    continue   # running as root: a mode cannot make a file unreadable here
            with mock.patch.object(S, 'ACCOUNT_FILE', str(record)), mock.patch.object(S, 'INSTALL_MARK', str(installed)):
                for call in (lambda: S.run('svc', ['up', 'x', '--', 'sleep', '30']), lambda: S.run('job', ['run', 'x', '--', 'true']),
                             lambda: S.start('x', ['sleep', '30'])):
                    with self.assertRaises(S.SvcError, msg=label) as c:
                        call()
                    self.assertEqual(c.exception.kind, 'usage')
                    self.assertIn(said, c.exception.message, label)
                rc, out, err = self.call(FCL.svc_as_caller, ['svc', 'up', 'x', '--', 'sleep', '30'], True, False)
                self.assertEqual((rc, json.loads(out)['error']), (2, 'usage'), label)
            self.assertEqual(S.names(), [], label)   # nothing was started
        if record.exists():
            os.chmod(record, 0o600)
        with mock.patch.object(S, 'ACCOUNT_FILE', str(self.state / 'none')), mock.patch.object(S, 'INSTALL_MARK', str(self.state / 'none2')):
            S.start('laptop', ['sleep', '30'])   # no install, no record: a laptop or a checkout is not asked for one

    def test_a_record_the_caller_cannot_read_does_not_stop_the_client_from_loading(self):
        record = self.state / 'user'
        record.write_text('frostline\n')
        os.chmod(record, 0)
        if os.access(record, os.R_OK):
            self.skipTest('running as root')
        real = FCL.Path

        def path(p, *a):
            return real(str(record) if p == '/etc/frostline/user' else p, *a)
        with mock.patch.object(FCL, 'Path', path):
            self.assertEqual(FCL._recorded_service_user(), 'frostline')   # was a PermissionError at import, for every verb
        os.chmod(record, 0o600)

    def test_a_daemon_that_clears_its_environment_and_starts_a_new_session_is_ended_with_the_job(self):
        marker = 'sleep 7%d' % (os.getpid() % 900 + 100)
        pidfile = self.state / 'daemon.pid'
        script = 'setsid env -i %s %s </dev/null >/dev/null 2>&1 & echo $! > %s; sleep 30' % ('/bin/sleep', marker.split()[1], pidfile)
        S.start('dm', ['sh', '-c', script])
        end = time.time() + 5
        while time.time() < end and not pidfile.exists():
            time.sleep(0.05)
        time.sleep(0.2)
        pid = int(pidfile.read_text().strip())
        self.assertTrue(os.path.exists('/proc/%d' % pid))
        with open('/proc/%d/environ' % pid, 'rb') as f:
            self.assertNotIn(b'FROSTLINE_JOB_TOKEN', f.read())   # nothing it carries says whose it is
        self.assertNotEqual(os.getsid(pid), os.getsid(os.getpid()))
        out = S.stop('dm', 'down')
        self.assertTrue(out)
        end = time.time() + 6
        while time.time() < end and os.path.exists('/proc/%d' % pid) and Path('/proc/%d/stat' % pid).read_text().split(')')[-1].split()[0] != 'Z':
            time.sleep(0.1)
        alive = os.path.exists('/proc/%d' % pid) and Path('/proc/%d/stat' % pid).read_text().split(')')[-1].split()[0] != 'Z'
        self.assertFalse(alive, 'the daemon that left its environment and its session survived `down`')

    def test_root_and_a_call_under_sudo_are_refused(self):
        with mock.patch.object(S.os, 'geteuid', return_value=0), mock.patch.dict(os.environ, {'SUDO_USER': 'someone', 'SUDO_UID': '1000'}):
            with self.assertRaises(S.SvcError) as c:
                S.run('svc', ['status'])
            self.assertIn('not as root', c.exception.message)
            rc, out, _ = self.call(FCL.svc_as_caller, ['job', 'run', 'x', '--', 'true'], True, False)
            self.assertEqual((rc, json.loads(out)['error']), (2, 'usage'))
            with self.assertRaises(S.SvcError):
                S.start('x', ['true'])
        self.assertEqual(S.names(), [])

    def test_the_service_side_verb_is_refused_whenever_the_kit_is_installed_or_root(self):
        import argparse
        import frostline as F
        a = argparse.Namespace(cmd='svc', action='status', name=None, rest=[])
        with mock.patch.object(F, 'INSTALLED', True):
            with self.assertRaises(F.Fail) as c:
                F.cmd_svc(a)
        self.assertIn('never as the service account or root', c.exception.message)
        with mock.patch.object(F, 'INSTALLED', False), mock.patch.object(F.os, 'geteuid', return_value=0):
            with self.assertRaises(F.Fail):
                F.cmd_svc(a)

    def call(self, fn, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = fn(*args)
        return rc, out.getvalue(), err.getvalue()


class McpArguments(Base):
    def test_json_goes_before_the_double_dash_so_the_users_command_gets_its_own_arguments(self):
        self.assertEqual(MM.with_json(['job', 'run', 'a', '--', 'echo', 'hi']), ['job', 'run', 'a', '--json', '--', 'echo', 'hi'])
        self.assertEqual(MM.with_json(['--device', 'd', 'svc', 'status']), ['--device', 'd', 'svc', 'status', '--json'])
        seen = []

        def invoke(argv):
            seen.append(argv)
            return mock.Mock(stdout=json.dumps({'ok': True, 'jobs': []}), returncode=0)
        MM.member_call('cli', {'argv': ['job', 'run', 'a', '--', 'echo', 'hi', '--json']}, None, invoke)
        self.assertEqual(seen[0], ['job', 'run', 'a', '--json', '--', 'echo', 'hi', '--json'])   # the user's own --json stays theirs

    def test_a_command_with_arguments_runs_once_through_the_real_client_and_answers_json(self):
        import subprocess
        env = dict(os.environ, HOME=str(self.state / 'home'), XDG_STATE_HOME=str(self.state), FROSTLINE_HOME=str(TOOLS_DIR.parent), FROSTLINE_NO_PYCACHE='1')
        argv = [sys.executable, '-B', str(TOOLS_DIR / 'frostline_client.py')]
        command = MM.with_json(['job', 'run', 'argjob', '--', 'sh', '-c', 'echo "$0 $1"; sleep 2', 'one', 'two'])
        p = subprocess.run(argv + command, capture_output=True, text=True, env=env, timeout=60)
        o = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual((p.returncode, o['ok'], o['jobs'][0]['state']), (0, True, 'running'))
        self.assertEqual(o['jobs'][0]['argv'], ['sh', '-c', 'echo "$0 $1"; sleep 2', 'one', 'two'])   # no extra --json
        got = S.wait('argjob', 20)
        self.assertEqual(got['tail'], ['one two'])
        p = subprocess.run(argv + MM.with_json(['job', 'run', 'argjob', '--', 'true']), capture_output=True, text=True, env=env, timeout=60)
        self.assertEqual(json.loads(p.stdout.strip().splitlines()[-1])['ok'], True)   # a finished job's name can be used again

    def test_a_start_that_fails_after_the_process_started_leaves_nothing_running(self):
        with mock.patch.object(S, 'public', side_effect=RuntimeError('boom')):
            with self.assertRaises(RuntimeError):
                S.start('half', ['sleep', '63111'])
        self.assertTrue(wait_gone('sleep', '63111'))
        self.assertIn(S.current('half')['state'], S.TERMINAL)


class Tree(Base):
    def test_a_command_that_forks_and_exits_does_not_leave_its_child_behind(self):
        S.run('job', ['run', 'fork', '--', 'sh', '-c', f'sleep {SLEEP_BASE}1 & echo started'])
        got = S.wait('fork', 10)
        self.assertEqual((got['state'], got['exit_code']), ('exited', 0))
        self.assertTrue(wait_gone('sleep', (SLEEP_BASE + '1')), 'the child outlived its command')
        self.assertEqual(S.current('fork')['reaped'], 1)

    def test_a_three_level_tree_ends_with_down(self):
        self.up('deep', '--', 'sh', '-c', f'sh -c "sh -c \\"sleep {SLEEP_BASE}2\\" & sleep {SLEEP_BASE}3 & wait" & sleep {SLEEP_BASE}4 & wait')
        time.sleep(0.6)
        self.assertEqual([len(procs_with('sleep', d)) for d in ((SLEEP_BASE + '2'), (SLEEP_BASE + '3'), (SLEEP_BASE + '4'))], [1, 1, 1])
        down = S.run('svc', ['down', 'deep'])
        self.assertEqual(down['was_running'], 1)
        self.assertTrue(all(wait_gone('sleep', d) for d in ((SLEEP_BASE + '2'), (SLEEP_BASE + '3'), (SLEEP_BASE + '4'))))

    def test_a_killed_supervisor_leaves_the_tree_and_down_ends_it_and_says_so(self):
        self.up('orph', '--', 'sh', '-c', f'sleep {SLEEP_BASE}5 & sleep {SLEEP_BASE}6 & wait')
        job = S.current('orph')
        time.sleep(0.5)
        os.kill(job['supervisor']['pid'], signal.SIGKILL)
        time.sleep(0.8)
        self.assertEqual([len(procs_with('sleep', d)) for d in ((SLEEP_BASE + '5'), (SLEEP_BASE + '6'))], [1, 1])   # grandchildren survive the leader
        row = S.run('svc', ['status', 'orph'])['jobs'][0]
        self.assertEqual((row['state'], row['leftover']), ('dead', 2))
        down = S.run('svc', ['down', 'orph'])
        self.assertEqual(down['was_running'], 1)   # `down` no longer says that nothing was running
        self.assertGreaterEqual(down['stopped'][0]['reaped'], 2)
        self.assertTrue(all(wait_gone('sleep', d) for d in ((SLEEP_BASE + '5'), (SLEEP_BASE + '6'))))
        self.assertNotIn('leftover', S.run('svc', ['status', 'orph'])['jobs'][0])

    def test_a_process_that_leaves_the_session_is_still_found_by_its_token(self):
        self.up('esc', '--', 'sh', '-c', f'setsid sleep {SLEEP_BASE}7 & wait')
        time.sleep(0.6)
        job = S.current('esc')
        os.kill(job['supervisor']['pid'], signal.SIGKILL)
        time.sleep(0.5)
        self.assertEqual(len(procs_with('sleep', (SLEEP_BASE + '7'))), 1)
        S.run('svc', ['down', 'esc'])
        self.assertTrue(wait_gone('sleep', (SLEEP_BASE + '7')))

    def test_a_job_that_ends_by_its_expiry_takes_its_children_too(self):
        S.run('job', ['run', 'short', '--ttl', '2', '--', 'sh', '-c', f'sleep {SLEEP_BASE}8 & wait'])
        self.assertEqual(self.wait_state('short', S.TERMINAL, 12)['reason'], 'ttl')
        self.assertTrue(wait_gone('sleep', (SLEEP_BASE + '8')))

    def test_a_reused_pid_is_not_signalled_and_not_taken_for_a_member(self):
        import subprocess
        victim = subprocess.Popen(['sleep', (SLEEP_BASE + '9')])
        self.addCleanup(victim.kill)
        start = S.proc_start(victim.pid)
        S.kill_members([(victim.pid, start + 1)], grace=0.2)   # the recorded start time is not this process's: another process
        self.assertIsNone(victim.poll())
        # a job whose recorded leader pid now belongs to some other process: the session test is not trusted
        job = {'child': {'pid': victim.pid, 'start': start + 1}, 'token': None}
        self.assertEqual(S.tree_members(job), [])
        S.kill_members([(victim.pid, start)], grace=0.5)
        victim.wait(timeout=5)


class Ports(Base):
    def test_every_service_on_a_shared_box_gets_the_warning_and_a_job_does_not(self):
        out = S.run('svc', ['up', 'plain', '--', 'sleep', '30'], multi_user=True)['jobs'][0]
        self.assertIn('other accounts', out['shared_port'])
        self.assertNotIn('shared_port', S.run('job', ['run', 'j', '--', 'sleep', '30'], multi_user=True)['jobs'][0])
        self.assertNotIn('shared_port', S.run('svc', ['up', 'solo', '--', 'sleep', '30'], multi_user=False)['jobs'][0])

    def test_a_service_listening_on_every_interface_is_called_out_and_one_on_loopback_is_not(self):
        args = [sys.executable, '-m', 'http.server', '${PORT}']
        wide = S.run('svc', ['up', 'wide', '--port', 'auto', '--ready', 'port:${PORT}', '--'] + args + ['--bind', '0.0.0.0'])['jobs'][0]
        self.assertIn('listening on all interfaces', wide['exposed'])
        self.assertEqual([x['addr'] for x in S.current('wide')['listening']], ['0.0.0.0'])
        near = S.run('svc', ['up', 'near', '--port', 'auto', '--ready', 'port:${PORT}', '--'] + args + ['--bind', '127.0.0.1'])['jobs'][0]
        self.assertFalse(near.get('exposed'))
        self.assertEqual([x['addr'] for x in S.current('near')['listening']], ['127.0.0.1'])
        self.assertIn('listening on all interfaces', '\n'.join(S.lines_of({'jobs': [wide]})))

    def test_a_listener_that_is_not_this_services_does_not_make_it_ready(self):
        import socket
        s = socket.socket()
        s.bind(('127.0.0.1', 0))
        s.listen(1)
        self.addCleanup(s.close)
        port = s.getsockname()[1]
        with self.assertRaises(S.SvcError) as c:
            S.run('svc', ['up', 'idle', '--ready', 'port:%d' % port, '--ready-timeout', '1.5', '--', 'sleep', '63030'])
        self.assertEqual(c.exception.kind, 'not-ready')
        self.assertTrue(wait_gone('sleep', '63030'))

    def test_the_default_host_is_loopback_and_auto_ports_stay_below_the_ephemeral_range(self):
        S.run('job', ['run', 'h', '--', 'sh', '-c', 'echo host=$HOST'])
        self.assertEqual(S.wait('h', 10)['tail'], ['host=127.0.0.1'])
        for _ in range(20):
            self.assertTrue(S.PORT_LOW <= S.free_port() <= S.PORT_HIGH)


class Secrets2(Base):
    def log(self, secrets):
        path = self.state / 'x.log'
        return S.Log(str(path), secrets), path

    def test_a_value_that_is_part_of_another_is_hidden_with_the_longer_one(self):
        log, path = self.log(['abcd', 'abcd1234efgh'])
        log.feed(b'x LONG=abcd1234efgh y SHORT=abcd z\n')
        log.finish()
        self.assertEqual(path.read_bytes(), b'x LONG=*** y SHORT=*** z\n')

    def test_a_short_value_that_starts_a_longer_one_does_not_leak_the_rest_across_two_writes(self):
        log, path = self.log(['abcd', 'abcd1234efgh'])
        log.feed(b'abcd1234')
        log.feed(b'efgh and abcd alone\n')
        log.finish()
        self.assertEqual(path.read_bytes(), b'*** and *** alone\n')
        log2, path2 = self.log(['abcd', 'abcd1234efgh'])
        log2.feed(b'x abcd')
        self.assertNotIn(b'abcd', path2.read_bytes())   # held: it is the short secret, and may become the long one
        log2.finish()
        self.assertEqual(path2.read_bytes(), b'x ***')

    def test_a_secret_split_across_two_writes_or_the_forced_flush_is_hidden(self):
        log, path = self.log(['SECRETVALUE12345'])
        log.feed(b'prefix SECRETVA')
        self.assertNotIn(b'SECRETVA', path.read_bytes())   # held back: it may be the start of the secret
        log.feed(b'LUE12345 suffix\n')
        log.finish()
        self.assertEqual(path.read_bytes(), b'prefix *** suffix\n')
        big, path2 = self.log(['SECRETVALUE12345'])
        line = b'A' * (S.READ_CHUNK - 8) + b'SECRETVA'   # the chunk ends in the middle of the value
        big.feed(line)
        big.feed(b'LUE12345' + b'B' * 100 + b'\n')
        big.finish()
        data = path2.read_bytes()
        self.assertNotIn(b'SECRETVA', data)
        self.assertNotIn(b'LUE12345', data)
        self.assertIn(b'***', data)
        self.assertEqual(len(data), len(line) - 8 + 3 + 100 + 1)

    def test_regex_characters_a_newline_and_a_start_that_never_finishes(self):
        log, path = self.log(['a.*(b[', 'ab\ncd'])
        log.feed(b'v=a.*(b[ and ab\ncd and a.*(b done\n')
        log.finish()
        self.assertEqual(path.read_bytes(), b'v=*** and *** and a.*(b done\n')
        log2, path2 = self.log(['abcd1234'])
        log2.feed(b'ends with abc')
        log2.finish()   # the command ended: what was held is not a secret, it is written
        self.assertEqual(path2.read_bytes(), b'ends with abc')
        self.assertEqual(log2.tail, ['ends with abc'])

    def test_an_export_line_is_understood_and_a_line_that_is_not_is_reported(self):
        env = self.state / 'e.env'
        env.write_text('export TOKEN=tok-12345\nPLAIN=plain-9999\nnot a line\n# c\n3BAD=x\n')
        os.chmod(env, 0o600)
        out = S.run('job', ['run', 'envjob', '--env-file', str(env), '--', 'sh', '-c', 'echo $TOKEN $PLAIN'])['jobs'][0]
        self.assertEqual(out['warnings'], ['env file lines not understood (KEY=value or export KEY=value): 3, 5'])
        self.assertEqual(S.wait('envjob', 10)['tail'], ['*** ***'])

    def test_a_missing_env_file_is_a_plain_error_and_the_last_record_stays(self):
        S.run('job', ['run', 'keep', '--', 'echo', 'before'])
        S.wait('keep', 10)
        with self.assertRaises(S.SvcError) as c:
            S.run('job', ['run', 'keep', '--env-file', '/no/such.env', '--', 'true'])
        self.assertIn('cannot read the env file', c.exception.message)
        self.assertEqual(S.current('keep')['tail'], ['before'])


class Locking(Base):
    def test_two_starts_of_one_name_at_once_give_one_a_plain_refusal(self):
        import threading
        results = []

        def go():
            try:
                S.start('same', ['sleep', '63131'])
                results.append('started')
            except S.SvcError as e:
                results.append((e.kind, e.message))
            except Exception as e:   # noqa: BLE001
                results.append(('RAW', repr(e)))
        threads = [threading.Thread(target=go) for _ in range(6)]
        for th in threads:
            th.start()
        for th in threads:
            th.join(30)
        self.assertEqual(results.count('started'), 1, results)
        for r in results:
            if r != 'started':
                self.assertEqual(r[0], 'running', r)
                self.assertRegex(r[1], r'already (starting|running|ready|starting)')
        self.assertEqual(len(procs_with('sleep', '63131')), 1)


class DryRunAndDown(Base):
    def test_on_a_shared_box_the_session_is_named_after_you_and_down_finds_it(self):
        S.start('mine', ['sleep', '63403'], session='alice')
        S.start('other', ['sleep', '63404'], session='bob')
        with mock.patch.object(FCL, 'session_info', return_value=('alice', 500.0)), \
                mock.patch.object(FCL, 'sudo_argv', lambda args, interactive, device=None: [sys.executable, '-c', 'import json;print(json.dumps({"ok": True, "state": "ended"}))']):
            out = io.StringIO()
            with redirect_stdout(out):
                FCL.run_down_with_jobs(['down'], ['down'], True, False)
        self.assertEqual(json.loads(out.getvalue().splitlines()[-1])['jobs_stopped'], ['mine'])
        self.assertEqual((S.current('mine')['state'], S.current('other')['state']), ('stopped', 'running'))


    def test_dry_run_names_what_would_start_and_starts_nothing(self):
        out = S.run('svc', ['up', 'w', '--dry-run', '--ready', 'port:80', '--', 'sleep', '30'])
        self.assertEqual((out['action'], out['would_start'][0]['argv'], out['would_start'][0]['from']), ('dry-run', ['sleep', '30'], 'the command line'))
        self.assertEqual(S.names(), [])
        self.assertIn('would start (nothing was started)', '\n'.join(S.lines_of(out)))
        defs = {'backend': {'run': './go.sh --port 1', 'cwd_abs': '/p', 'env_file_abs': '/p/.env.local'}}
        out = S.run('svc', ['up', '--all', '--dry-run'], project={'services': defs})
        self.assertEqual((out['would_start'][0]['argv'], out['would_start'][0]['env_file']), (['./go.sh', '--port', '1'], '.env.local'))

    def test_the_jobs_stay_when_the_services_own_down_failed(self):
        S.start('tied', ['sleep', '40'], session='default')
        with mock.patch.object(FCL, 'sudo_argv', lambda args, interactive, device=None: [sys.executable, '-c', 'import json;print(json.dumps({"ok": False, "error": "permission"}));raise SystemExit(2)']):
            out = io.StringIO()
            with redirect_stdout(out):
                rc = FCL.run_down_with_jobs(['down'], ['down'], True, False)
        self.assertEqual(rc, 2)
        self.assertEqual(S.current('tied')['state'], 'running')
        with mock.patch.object(FCL, 'sudo_argv', lambda args, interactive, device=None: [sys.executable, '-c', 'import json;print(json.dumps({"ok": False, "error": "no-session"}));raise SystemExit(3)']):
            with redirect_stdout(io.StringIO()):
                FCL.run_down_with_jobs(['down'], ['down'], True, False)
        self.assertEqual(S.current('tied')['state'], 'stopped')   # no session is left to belong to: the job goes


class PsAndDown(Base):
    def call(self, fn, *args):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            rc = fn(*args)
        return rc, out.getvalue(), err.getvalue()

    def fake(self, text):
        return mock.patch.object(FCL, 'sudo_argv', lambda args, interactive, device=None: [sys.executable, '-c', text])

    def test_ps_lists_your_jobs_beside_the_devices_in_json_and_text(self):
        S.start('web', ['sleep', '40'])
        S.run('job', ['run', 'done', '--', 'true'])
        S.wait('done', 10)
        with self.fake('import json;print(json.dumps({"ok": True, "devices": [], "live": 0, "clean": True}))'):
            rc, out, _ = self.call(FCL.run_ps_with_jobs, ['ps'], True, False)
        o = json.loads(out.splitlines()[-1])
        self.assertEqual((rc, o['live'], o['jobs_live'], o['jobs_ended'], sorted(j['name'] for j in o['jobs'])), (0, 0, 1, 1, ['web']))   # what is up, not the history
        with self.fake('print("0 devices up")'):
            rc, out, _ = self.call(FCL.run_ps_with_jobs, ['ps'], False, False)
        self.assertIn('0 devices up', out)
        self.assertIn('services and jobs of yours (1 running, 1 ended: frostline svc status):', out)
        self.assertIn('web  svc  running', out)

    def test_ps_with_no_jobs_never_goes_through_here(self):
        self.assertEqual(S.names(), [])   # main() checks this first and takes the old exec path

    def test_mcp_member_owns_default_device_and_jobs(self):
        self.assertFalse(MM.member_tool('ps', None))
        # `status` stays on the service so a read is never queued behind member work; the proxy adds the caller's
        # default device to its answer. `down` and `down_all` run for the member.
        self.assertFalse(MM.member_tool('status', {}))
        for name in ('down', 'down_all'):
            self.assertTrue(MM.member_tool(name, {}), name)
        S.start('plain', ['sleep', '40'])
        self.assertTrue(MM.member_tool('ps', None))
        self.assertTrue(MM.member_tool('ps', {}))

    def test_an_mcp_down_stops_the_session_jobs_and_says_so(self):
        S.start('tied', ['sleep', '41'], session='default')
        seen = []

        def invoke(argv):
            seen.append(argv)
            with self.fake('import json;print(json.dumps({"ok": True, "state": "ended", "down_s": 1.0}))'):
                p = io.StringIO()
                with redirect_stdout(p):
                    FCL.run_down_with_jobs(['down'], ['down'], True, False)
            return mock.Mock(stdout=p.getvalue(), returncode=0)
        out = MM.member_call('down', {}, None, invoke)
        self.assertEqual(seen, [['down', '--json']])
        self.assertEqual((out['ok'], out['state'], out['jobs_stopped']), (True, 'ended', ['tied']))
        self.assertEqual(S.current('tied')['reason'], 'session')
        out = MM.member_call('down_all', {}, None, lambda argv: mock.Mock(stdout=json.dumps({'ok': True, 'all': True, 'count': 0}), returncode=0))
        self.assertTrue(out['ok'])


class Mcp(unittest.TestCase):
    def test_cli_and_wait_reach_the_member_process_for_your_jobs(self):
        self.assertTrue(MM.member_tool('cli', {'argv': ['svc', 'status']}))
        self.assertTrue(MM.member_tool('cli', {'argv': ['job', 'run', 'x', '--', 'true']}))
        self.assertTrue(MM.member_tool('cli', {'argv': ['recipe', 'list']}))
        self.assertFalse(MM.member_tool('cli', {'argv': ['ps']}))
        self.assertFalse(MM.member_tool('cli', {'argv': []}))
        self.assertTrue(MM.member_tool('wait', {'condition': 'job', 'arg': 'x'}))
        self.assertFalse(MM.member_tool('wait', {'condition': 'ready'}))
        self.assertEqual(M.argv_for('wait', {'condition': 'job', 'arg': 'build', 'timeout': 30}), ['wait', '--timeout=30', '--for', 'job', 'build'])
        props = {n: s for n, _, s in M.TOOLS}['wait']['properties']
        self.assertIn('job', props['condition']['enum'])
        for verb in ('svc', 'job', 'recipe'):
            self.assertEqual(M.passthrough_argv([verb, 'status']), [verb, 'status'])

    def test_a_cli_call_answers_as_the_verb_it_ran(self):
        seen = []

        def invoke(argv):
            seen.append(argv)
            return mock.Mock(stdout=json.dumps({'ok': True, 'cmd': 'svc', 'jobs': []}), returncode=0)
        out = MM.member_call('cli', {'argv': ['svc', 'status']}, None, invoke)
        self.assertEqual(seen, [['svc', 'status', '--json']])
        self.assertEqual((out['ok'], out['jobs']), (True, []))


if __name__ == '__main__':
    unittest.main()
