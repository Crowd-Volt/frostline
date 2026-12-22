"""canon/ci/pr_check.py's memory budget: the check runs in a transient systemd user scope with MemoryMax, its scratch has a cap,
the limits are printed first, an oversized check is stopped alone with a clear line, and its folder is removed.

Every test runs a COPY of pr_check.py in a made-up repository (as test_pr_check.py does). The scope tests need a reachable
systemd user manager and are skipped without one (a CI runner); the refusal tests fake its absence."""
import importlib.util
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

SRC = Path(__file__).resolve().parents[1] / 'pr_check.py'
_spec = importlib.util.spec_from_file_location('pr_check_under_test', SRC)
PC = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(PC)
HAVE_SCOPE = PC.user_manager_env()[0] is not None

OK = '''
import unittest
class T(unittest.TestCase):
    def test_ok(self):
        self.assertTrue(True)
'''

# 400 MB of anonymous memory, held: over a 150 MB budget the whole scope must die (never this test's own process only)
GREEDY = '''
import os, time, unittest
from pathlib import Path
class T(unittest.TestCase):
    def test_greedy(self):
        scope = Path('/proc/self/cgroup').read_text().split('::', 1)[1].strip()
        cap = (Path('/sys/fs/cgroup') / scope.lstrip('/') / 'memory.max').read_text().strip()
        Path(os.environ['FL_TEST_MARK']).write_text(f'{os.getpid()} {cap}')
        blocks = [bytearray(os.urandom(1) * (16 << 20)) for _ in range(25)]
        time.sleep(60)
'''

# 300 MB held for 3 s: over 80% of a 360 MB budget, under the budget itself (#3274: the check warns before it is killed)
HOLDER = '''
import time, unittest
class T(unittest.TestCase):
    def test_holds(self):
        b = bytearray(b'\\x01') * (300 << 20)
        time.sleep(3)
'''

# 5 MB of incompressible bytes into the scratch every 0.2 s for 30 s: the 2 s watchdog sees it pass a 20 MB cap long before the end
WRITER = '''
import os, tempfile, time, unittest
class T(unittest.TestCase):
    def test_writes(self):
        open(os.environ['FL_TEST_MARK'], 'w').write(str(os.getpid()))
        with open(os.path.join(tempfile.gettempdir(), 'big'), 'wb') as f:
            for _ in range(150):
                f.write(os.urandom(5 << 20)); f.flush()
                time.sleep(0.2)
'''

# a daemon of a session of its own (outside every process group the check ends), and its pid in the mark
DAEMON = '''
import os, subprocess, sys, unittest
class T(unittest.TestCase):
    def test_leaves_a_daemon(self):
        p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)', 'left-by-a-test'], start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        open(os.environ['FL_TEST_MARK'], 'w').write(str(p.pid))
'''

# the same daemon, from a test that is still running when the check's outer process is killed
HELD = '''
import os, subprocess, sys, time, unittest
class T(unittest.TestCase):
    def test_runs_on(self):
        p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'], start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        mark = os.environ['FL_TEST_MARK']
        open(mark + '.new', 'w').write(f'{os.getpid()} {p.pid}')
        os.rename(mark + '.new', mark)
        time.sleep(120)
'''


def process_state(pid):
    """-> the state letter of PID, None when it is gone: a process that ends between the open and the read answers ESRCH"""
    try:
        return Path('/proc', str(pid), 'stat').read_text().rpartition(') ')[2].split()[0]
    except (FileNotFoundError, ProcessLookupError):
        return None


def process_ended(pid):
    """PID can never run its own code again: gone, a zombie, or killed. A killed process reads R while the kernel tears it down
    (PF_EXITING, 0x4 in stat's flags: MEASURED 12-07, a SIGKILLed 1 GB process read R for 35,000 polls) and before it is next
    scheduled to act on its SIGKILL. kill(2), the OOM killer and cgroup.kill queue SIGKILL in ShdPnd, which keeps the bit until
    the process is reaped (SigPnd only until the signal is taken), so the flag check is a second witness, not the only one. The
    test once asked for Z or gone at the moment pr_check returned, which a loaded box does not promise (12-07 flake: R after the
    OOM kill)."""
    try:
        fields = Path('/proc', str(pid), 'stat').read_text().rpartition(') ')[2].split()
        pending = [l.split()[1] for l in Path('/proc', str(pid), 'status').read_text().splitlines() if l.startswith(('SigPnd:', 'ShdPnd:'))]
    except (FileNotFoundError, ProcessLookupError):
        return True
    sigkill = 1 << (signal.SIGKILL - 1)
    return fields[0] in ('Z', 'X') or bool(int(fields[6]) & 0x4) or any(int(mask, 16) & sigkill for mask in pending)


class Budget(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.root = Path(self.t.name)
        self.repo = self.root / 'repo'
        (self.repo / 'canon/ci').mkdir(parents=True)
        shutil.copy(SRC, self.repo / 'canon/ci/pr_check.py')
        (self.repo / 'canon/ci/suites.json').write_text('{"public": {"suites": [], "lint_roots": []}}')
        self.tmp = self.root / 'tmp'
        self.tmp.mkdir()
        self.mark = self.root / 'mark'
        self.short = self.root / 'short'
        self.short.mkdir()
        self.env = dict(os.environ, TMPDIR=str(self.tmp), FROSTLINE_PR_CHECK_SHORT_PARENT=str(self.short), FROSTLINE_PR_CHECK_SLOT_DIR=str(self.root / 'slots'), FL_TEST_MARK=str(self.mark))
        for k in ('FROSTLINE_PR_CHECK_SLOT_HELD', 'FROSTLINE_PR_CHECK_BUDGET_HELD', 'FROSTLINE_PR_CHECK_RUN_DIR', 'FROSTLINE_PR_CHECK_BUDGET',
                  'FROSTLINE_PR_CHECK_MEM_MAX', 'FROSTLINE_PR_CHECK_SCRATCH_MAX', 'FROSTLINE_PR_CHECK_ON_RUNNER',
                  'FROSTLINE_PR_CHECK_RUNNER'):
            self.env.pop(k, None)

    def tearDown(self):
        self.t.cleanup()

    def suite(self, name, **files):
        d = self.repo / name / 'tests'
        d.mkdir(parents=True)
        for f, text in files.items():
            (d / (f + '.py')).write_text(text)
        return name

    def run_check(self, *args, timeout=180):
        r = subprocess.run([sys.executable, '-B', str(self.repo / 'canon/ci/pr_check.py')] + list(args), env=self.env,
                           capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout + r.stderr

    def test_a_killed_process_is_ended_before_it_is_a_zombie(self):
        """the predicate assert_stopped uses: a just-killed process (still tearing down 64 MB) is ended, a sleeping one is not"""
        p = subprocess.Popen([sys.executable, '-c', 'import sys, time; b = bytearray(64 << 20); print(flush=True); time.sleep(60)'],
                             stdout=subprocess.PIPE)
        try:
            p.stdout.readline()
            self.assertFalse(process_ended(p.pid))
            os.kill(p.pid, signal.SIGKILL)
            self.assertTrue(process_ended(p.pid))
        finally:
            p.kill()
            p.wait()
            p.stdout.close()

    def assert_stopped(self, pid):
        self.assertTrue(process_ended(pid), 'the process has stopped or can never run again (state %s)' % process_state(pid))

    def end_if_left(self, pid):
        """a process the check under test should have ended: when it did not, this test ends it"""
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    def wait_stopped(self, pids, seconds=20):
        deadline = time.monotonic() + seconds
        while True:
            left = [pid for pid in pids if process_state(pid) not in (None, 'Z', 'X')]
            if not left or time.monotonic() > deadline:
                self.assertEqual(left, [], 'still running')
                return
            time.sleep(0.05)

    def kill_while_its_test_runs(self, *args):
        """start the check, SIGKILL the process that was started once its test runs -> the test's and its daemon's pids"""
        outer = subprocess.Popen([sys.executable, '-B', str(self.repo / 'canon/ci/pr_check.py'), *args,
                                  '--suite', self.suite('s', test_held=HELD)], env=self.env,
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(outer.wait)
        self.addCleanup(outer.kill)
        deadline = time.monotonic() + 90
        while not self.mark.exists():
            self.assertIsNone(outer.poll(), 'the check ended before its test ran')
            self.assertLess(time.monotonic(), deadline, 'the test never ran')
            time.sleep(0.05)
        pids = [int(word) for word in self.mark.read_text().split()]
        for pid in pids:
            self.addCleanup(self.end_if_left, pid)
        outer.kill()
        outer.wait()
        return pids

    # ---- pure parts

    def test_sizes_read_as_people_write_them(self):
        self.assertEqual(PC.size_arg('3G'), 3 << 30)
        self.assertEqual(PC.size_arg('512M'), 512 << 20)
        self.assertEqual(PC.size_arg('1.5GiB'), int(1.5 * (1 << 30)))
        self.assertEqual(PC.size_arg(1234), 1234)
        with self.assertRaises(ValueError):
            PC.size_arg('lots')

    def test_dev_shm_is_ram(self):
        if not os.path.isdir('/dev/shm'):
            self.skipTest('no /dev/shm here')
        self.assertEqual(PC.fs_type('/dev/shm'), 'tmpfs')

    def sparse_kit(self):
        # test_floors.py truncates a 3 GB kit.tar: its holes take no disk, and the scratch cap is about disk. No more real data
        # than 64 KiB is written, so this stays far under any slot's budget.
        sparse = self.tmp / 'kit.tar'
        with open(sparse, 'wb') as f:
            f.truncate(3 << 30)
            f.seek(1 << 30)
            f.write(os.urandom(64 << 10))   # some real bytes in the middle, as an archive's header would be
        return sparse

    def test_tree_bytes_counts_the_blocks_a_file_takes_not_a_sparse_file_s_apparent_size(self):
        from unittest import mock
        sparse = self.sparse_kit()
        largest = [0, 'no file']
        with mock.patch.object(PC, 'fs_type', return_value='ext4'):
            total = PC.tree_bytes(str(self.tmp), largest)
        self.assertLess(total, 16 << 20)   # with its apparent size it was over 3 GB
        self.assertEqual(largest[1], str(sparse))
        self.assertLess(largest[0], 16 << 20)

    def zfs_bytes(self, holes_from=None):
        """tree_bytes of the test's folder as on ZFS, and the largest file it saw"""
        from unittest import mock
        largest = [0, 'no file']
        with mock.patch.object(PC, 'fs_type', return_value='zfs'), \
                mock.patch.object(PC, 'HOLES_FROM', PC.HOLES_FROM if holes_from is None else holes_from):
            return PC.tree_bytes(str(self.tmp), largest), largest

    def test_tree_bytes_counts_written_bytes_at_once_where_blocks_show_up_late(self):
        # on ZFS a file's blocks show up about 5 s after it was written: there the cap counts what was written at once, whether
        # the file is asked for its holes (from HOLES_FROM on) or not
        written = self.tmp / 'written'
        written.write_bytes(os.urandom(3 << 20))
        for holes_from in (1 << 20, 1 << 30):
            total, largest = self.zfs_bytes(holes_from)
            self.assertGreaterEqual(total, 3 << 20, holes_from)
            self.assertEqual(largest[1], str(written))

    def test_tree_bytes_does_not_count_a_large_file_s_holes_where_blocks_show_up_late(self):
        # the runner's tests truncate a guest file to 1 TB: by its apparent size it stopped every check on a ZFS box
        sparse = self.sparse_kit()
        total, largest = self.zfs_bytes()
        self.assertGreaterEqual(total, 64 << 10)   # the bytes in its middle
        self.assertLess(total, 16 << 20)
        self.assertEqual(largest[1], str(sparse))
        sparse.write_bytes(b'')
        os.truncate(sparse, 1 << 40)
        self.assertLess(self.zfs_bytes()[0], 16 << 20)

    def test_tree_bytes_counts_the_apparent_size_of_a_file_that_cannot_say_where_its_holes_are(self):
        from unittest import mock
        self.sparse_kit()
        with mock.patch.object(PC.os, 'lseek', side_effect=OSError(PC.errno.EINVAL, 'no SEEK_DATA here')):
            self.assertGreaterEqual(self.zfs_bytes()[0], 3 << 30)
        with mock.patch.object(PC.os, 'open', side_effect=PermissionError()):
            self.assertGreaterEqual(self.zfs_bytes()[0], 3 << 30)

    def test_status_timeout_still_cleans_scratch_and_keeps_original_result(self):
        from unittest import mock
        real_run = subprocess.run

        class FakeProc:
            def wait(self, timeout=None):
                return 0

        def fake_run(cmd, *args, **kwargs):
            if cmd[:3] == ['systemctl', '--user', 'show']:
                raise subprocess.TimeoutExpired(cmd, kwargs.get('timeout', 1))
            if cmd[:3] == ['systemctl', '--user', 'reset-failed']:
                return subprocess.CompletedProcess(cmd, 0, '', '')
            return real_run(cmd, *args, **kwargs)

        with mock.patch.object(PC, 'user_manager_env', return_value=(dict(os.environ), None)), \
                mock.patch.object(PC.subprocess, 'Popen', return_value=FakeProc()), \
                mock.patch.object(PC.subprocess, 'run', side_effect=fake_run), \
                mock.patch.dict(os.environ, {'TMPDIR': str(self.tmp)}):
            rc = PC.budgeted(['--suite', 's'])
        self.assertEqual(rc, 0)
        self.assertEqual(os.listdir(self.tmp), [])

    def test_the_scope_and_waiter_children_keep_the_main_pin(self):
        # main() takes the pin out of os.environ; a child without it measured the change against the runner's older main: a 6-path
        # change budgeted at 3G ran as 176 paths with the whole Go gate in that 3G and was OOM-killed on check2 (12-15)
        from unittest import mock
        sent = 'a' * 40
        envs = []

        class FakeProc:
            def wait(self, timeout=None):
                return 0

        def popen(cmd, *args, **kwargs):
            envs.append(kwargs.get('env') or {})
            return FakeProc()

        def fake_run(cmd, *args, **kwargs):
            return subprocess.CompletedProcess(cmd, 0, '', '')

        with mock.patch.object(PC, 'MAIN_PIN', sent), \
                mock.patch.object(PC, 'user_manager_env', return_value=(dict(os.environ), None)), \
                mock.patch.object(PC.subprocess, 'Popen', side_effect=popen), \
                mock.patch.object(PC.subprocess, 'run', side_effect=fake_run), \
                mock.patch.dict(os.environ, {'TMPDIR': str(self.tmp)}):
            os.environ.pop(PC.MAIN_PIN_ENV, None)
            PC.budgeted(['--suite', 's'])
            PC.wait_run(['--suite', 's', '--log', str(self.tmp / 'w.log')])
        self.assertEqual([env.get(PC.MAIN_PIN_ENV) for env in envs], [sent, sent])
        with mock.patch.object(PC, 'MAIN_PIN', None):
            self.assertNotIn(PC.MAIN_PIN_ENV, PC.again_env({'X': '1'}))

    def end_on_a_scope(self, events, flip_after=None, wait=2):
        """budgeted() with systemd faked: a scope folder whose cgroup.events says EVENTS, and says `populated 0` FLIP_AFTER seconds
        after systemd first calls the scope inactive (never when None) -> (rc, seconds budgeted took, when it flipped)"""
        import threading
        from unittest import mock
        real_run = subprocess.run
        cgroups = self.root / 'cg'
        scope = cgroups / ('frostline-pr-check-%d.scope' % os.getpid())
        scope.mkdir(parents=True)
        (scope / 'cgroup.events').write_text(events)
        (scope / 'cgroup.procs').write_text('')   # what a scope shows while its last process is exiting
        flipped = []

        def flip():
            flipped.append(time.monotonic())   # before the write: the check may see it and return at once
            (scope / 'cgroup.events').write_text('populated 0\nfrozen 0\n')

        timer = threading.Timer(flip_after, flip) if flip_after is not None else None

        class FakeProc:
            def wait(self, timeout=None):
                return -9   # the check was killed (its budget, or a kill from outside)

        def fake_run(cmd, *args, **kwargs):
            if cmd[:3] == ['systemctl', '--user', 'show'] and 'ControlGroup' in cmd:
                return subprocess.CompletedProcess(cmd, 0, '/' + scope.name + '\n', '')
            if cmd[:3] == ['systemctl', '--user', 'show']:
                if timer and not timer.is_alive() and not flipped:
                    timer.start()   # the scope empties FLIP_AFTER s after systemd says inactive, however long the end took to get here
                return subprocess.CompletedProcess(cmd, 0, 'Result=oom-kill\nActiveState=inactive\n', '')
            if cmd[:3] == ['systemctl', '--user', 'reset-failed']:
                return subprocess.CompletedProcess(cmd, 0, '', '')
            return real_run(cmd, *args, **kwargs)

        with mock.patch.object(PC, 'user_manager_env', return_value=(dict(os.environ), None)), \
                mock.patch.object(PC, 'CGROUP_ROOT', str(cgroups)), mock.patch.object(PC, 'SCOPE_EMPTY_WAIT_S', wait), \
                mock.patch.object(PC.subprocess, 'Popen', return_value=FakeProc()), \
                mock.patch.object(PC.subprocess, 'run', side_effect=fake_run), \
                mock.patch.dict(os.environ, {'TMPDIR': str(self.tmp)}):
            t0 = time.monotonic()
            rc = PC.budgeted(['--suite', 's'])
            took = time.monotonic() - t0
        if timer:
            timer.cancel()
        return rc, took, (flipped[0] - t0) if flipped else None

    def test_the_end_waits_until_the_scope_holds_no_process(self):
        # A killed check's last process can still be exiting, holding its memory, when systemd already calls the scope inactive
        # (and the old end waited 3 s at most): the next check on that runner worktree starts when this process ends
        rc, took, flipped = self.end_on_a_scope('populated 1\nfrozen 0\n', flip_after=1.5, wait=30)   # slack for a loaded box
        self.assertEqual(rc, 1)
        self.assertIsNotNone(flipped)
        self.assertGreaterEqual(took, flipped, 'it ended while the scope still held a process')
        self.assertEqual(os.listdir(self.tmp), [])

    def test_a_scope_that_never_empties_is_waited_for_a_bounded_time_and_said(self):
        out = []
        with patch.object(PC, 'say', side_effect=out.append):
            rc, took, _ = self.end_on_a_scope('populated 1\nfrozen 0\n')
        self.assertEqual(rc, 1)
        self.assertLess(took, 2 + 3 + 10, 'the wait is bounded (SCOPE_EMPTY_WAIT_S is 2 here)')
        self.assertTrue(any('the scope still held processes after the check ended (waited up to 2 s)' in line for line in out), out)
        self.assertEqual(os.listdir(self.tmp), [])

    def test_short_lived_scope_uses_its_own_journal_event(self):
        with patch.object(PC.subprocess, 'run') as run:
            run.return_value = subprocess.CompletedProcess([], 0, stdout='OOM event\n')
            self.assertTrue(PC.scope_oom_logged('test.scope', 1234.5, self.env))
            cmd = run.call_args.args[0]
            self.assertIn('--user-unit', cmd)
            self.assertIn('test.scope', cmd)
            self.assertIn('@1234.500000', cmd)
            self.assertIn('MESSAGE_ID=fe6faa94e7774663a0da52717891d8ef', cmd)
            run.return_value = subprocess.CompletedProcess([], 1, stdout='unavailable')
            self.assertFalse(PC.scope_oom_logged('test.scope', 1234.5, self.env))

    def killed_scope(self, journal):
        """budgeted() on a scope that was SIGKILLed with no sampled evidence and Result=success (the fast-OOM race of #1142), whose
        journalctl answers as `journal` says: a list of results/exceptions, one per call, the last one repeated. -> (rc, output)"""
        import contextlib
        import io
        from unittest import mock
        real_run, calls = subprocess.run, []

        class FakeProc:
            def wait(self, timeout=None):
                return -9

        def fake_run(cmd, *args, **kwargs):
            if cmd[:3] == ['systemctl', '--user', 'show']:
                return subprocess.CompletedProcess(cmd, 0, 'Result=success\nActiveState=inactive\n', '')
            if cmd[:3] == ['systemctl', '--user', 'reset-failed']:
                return subprocess.CompletedProcess(cmd, 0, '', '')
            if cmd[0] == 'journalctl':
                calls.append(cmd)
                item = journal[min(len(calls), len(journal)) - 1]
                if isinstance(item, BaseException):
                    raise item
                return item
            return real_run(cmd, *args, **kwargs)

        out = io.StringIO()
        with mock.patch.object(PC, 'user_manager_env', return_value=(dict(os.environ), None)), \
                mock.patch.object(PC.subprocess, 'Popen', return_value=FakeProc()), \
                mock.patch.object(PC.subprocess, 'run', side_effect=fake_run), \
                mock.patch.dict(os.environ, {'TMPDIR': str(self.tmp)}), contextlib.redirect_stdout(out):
            rc = PC.budgeted(['--suite', 's'])
        self.calls = len(calls)
        return rc, out.getvalue()

    def test_a_slow_journalctl_does_not_turn_an_oom_into_an_outside_kill(self):
        event = subprocess.CompletedProcess([], 0, stdout='OOM event\n')
        slow = subprocess.TimeoutExpired('journalctl', 5)
        empty = subprocess.CompletedProcess([], 0, stdout='')
        for journal, calls in (([event], 1), ([slow, event], 2), ([empty, empty, slow, event], 4)):
            rc, out = self.killed_scope(journal)
            self.assertEqual(rc, 1, out)
            self.assertIn('PR-CHECK FAIL budget: the check reached MemoryMax', out)
            self.assertEqual(self.calls, calls)
            self.assertEqual(os.listdir(self.tmp), [])

    def test_a_kill_with_no_event_at_all_is_still_said_to_be_from_outside(self):
        empty = subprocess.CompletedProcess([], 0, stdout='')
        with patch.object(PC, 'OOM_JOURNAL_WAIT_S', 0.5):
            rc, out = self.killed_scope([empty])
        self.assertEqual(rc, 1, out)
        self.assertIn('killed with SIGKILL from outside', out)
        self.assertGreater(self.calls, 2)      # it did look more than once before saying so
        self.assertEqual(os.listdir(self.tmp), [])

    def test_the_journal_wait_never_passes_its_deadline(self):
        """a fake clock: each journalctl call may use no more than the time that is left, and so may each sleep, whatever the call
        timeout and the retry sleep are (three slow calls measured 14.75 s against a 10 s wait before this was bounded)"""
        class Clock:
            now = 100.0

            @classmethod
            def monotonic(cls):
                return cls.now

            @classmethod
            def sleep(cls, s):
                cls.sleeps.append(s)
                cls.now += s
            sleeps = []
        timeouts = []

        def slow(cmd, *a, **kw):
            timeouts.append(kw['timeout'])
            Clock.now += kw['timeout']       # the call uses all its time and times out
            raise subprocess.TimeoutExpired(cmd, kw['timeout'])
        for wait in (10, 0.3, 7.5):
            Clock.now, Clock.sleeps[:], timeouts[:] = 100.0, [], []
            with patch.object(PC, 'time', Clock), patch.object(PC.subprocess, 'run', side_effect=slow):
                self.assertFalse(PC.scope_oom_logged('u.scope', 1.0, self.env, wait=wait))
            self.assertLessEqual(Clock.now - 100.0, wait + 1e-6, 'finished after the deadline (wait %s)' % wait)
            left = wait
            for t_call in timeouts:
                self.assertLessEqual(t_call, min(PC.OOM_JOURNAL_CALL_S, left) + 1e-6)
                left -= t_call
                left -= 0.1 if left > 0.1 else left
            self.assertTrue(all(s > 0 for s in Clock.sleeps))
        # the first call is always made, even for a wait too short for a sleep
        Clock.now, Clock.sleeps[:], timeouts[:] = 100.0, [], []
        with patch.object(PC, 'time', Clock), patch.object(PC.subprocess, 'run', side_effect=slow):
            PC.scope_oom_logged('u.scope', 1.0, self.env, wait=0.05)
        self.assertEqual(len(timeouts), 1)
        self.assertLessEqual(timeouts[0], 0.05 + 1e-6)

    def test_oom_journal_lookup_gives_up_at_once_when_journalctl_cannot_answer(self):
        with patch.object(PC.subprocess, 'run', side_effect=FileNotFoundError('journalctl')) as run:
            self.assertFalse(PC.scope_oom_logged('u.scope', 1.0, self.env, wait=5))
            self.assertEqual(run.call_count, 1)
        with patch.object(PC.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1, stdout='no journal')) as run:
            self.assertFalse(PC.scope_oom_logged('u.scope', 1.0, self.env, wait=5))
            self.assertEqual(run.call_count, 1)

    # ---- in a scope

    @unittest.skipUnless(HAVE_SCOPE, 'no systemd user manager here')
    def test_the_limits_come_first_and_a_clean_run_reports_its_peaks(self):
        rc, out = self.run_check('--suite', self.suite('s', test_ok=OK))
        self.assertEqual(rc, 0, out)
        first = next(l for l in out.splitlines() if l.startswith('PR-CHECK'))
        self.assertRegex(first, r'^PR-CHECK budget: MemoryMax \S+ \S+ \(RAM and tmpfs pages together, no swap; .* scratch at most '
                                r'\S+ \S+ in \S+frostline-pr-check-\S+ \(\S+\)(?: and \S+ \(test folders\))?, scope frostline-pr-check-\d+\.scope')
        self.assertRegex(out, r'PR-CHECK budget: peak memory \S+ \S+ of \S+ \S+, peak scratch \S+ \S+ of')
        self.assertEqual(os.listdir(self.tmp), [])

    @unittest.skipUnless(HAVE_SCOPE, 'no systemd user manager here')
    def test_an_oversized_check_is_stopped_alone_and_its_folder_removed(self):
        bystander = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(120)'])   # outside the check: must live
        try:
            self.env['FROSTLINE_PR_CHECK_MEM_MAX'] = '150M'
            t0 = time.monotonic()
            rc, out = self.run_check('--suite', self.suite('s', test_greedy=GREEDY))
            self.assertEqual(rc, 1, out)
            # A scope can disappear before the supervisor gets its OOM counters or the journal its event (the lookup now waits
            # for it: PC.OOM_JOURNAL_WAIT_S). The process itself attests the cgroup cap before deliberately exceeding it, so the
            # kill is the budget's even when the wording could not be proved; both lines are what pr_check prints for it.
            self.assertRegex(out, r'PR-CHECK FAIL(?: budget: the check reached MemoryMax 150 MB|: the check was killed with SIGKILL from outside)')
            pid, cap = map(int, self.mark.read_text().split())
            self.assertEqual(cap, 150 << 20)
            self.assertLess(time.monotonic() - t0, 50, 'stopped at the limit, not after the test\'s 60 s')
            self.assertEqual(os.listdir(self.tmp), [], 'the run folder is removed')
            self.assert_stopped(pid)
            self.assertIsNone(bystander.poll(), 'a process outside the check is untouched')
        finally:
            bystander.kill()
            bystander.wait()

    @unittest.skipUnless(HAVE_SCOPE, 'no systemd user manager here')
    def test_a_check_near_its_memory_budget_warns_and_names_the_job_that_held_it(self):
        self.env['FROSTLINE_PR_CHECK_MEM_MAX'] = '360M'
        rc, out = self.run_check('--suite', self.suite('s', test_holder=HOLDER))
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r'PR-CHECK memory: the test jobs held at most 3\d\d MB at once \(s test_holder 3\d\d MB\)')
        self.assertRegex(out, r'PR-CHECK WARNING memory: the check peaked at 3\d\d MB, (8\d|9\d|100)% of its MemoryMax 360 MB '
                              r'\(warned over 80%; 3\d\d MB of it anon, tmpfs and dirty pages\)')
        rc, out = self.run_check('--suite', self.suite('t', test_ok=OK))
        self.assertEqual(rc, 0, out)
        self.assertNotIn('PR-CHECK WARNING memory', out)

    @unittest.skipUnless(HAVE_SCOPE, 'no systemd user manager here')
    def test_a_daemon_a_test_left_behind_ends_with_the_check(self):
        rc, out = self.run_check('--suite', self.suite('s', test_daemon=DAEMON))
        pid = int(self.mark.read_text())
        self.addCleanup(self.end_if_left, pid)
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r'PR-CHECK cleanup: ending 1 processes the check left running: %d .*left-by-a-test' % pid)
        self.wait_stopped([pid])

    @unittest.skipUnless(HAVE_SCOPE, 'no systemd user manager here')
    def test_a_check_killed_from_outside_its_scope_ends_its_whole_tree(self):
        self.wait_stopped(self.kill_while_its_test_runs())

    @unittest.skipUnless(HAVE_SCOPE, 'no systemd user manager here')
    def test_a_killed_wait_ends_the_check_it_started(self):
        self.wait_stopped(self.kill_while_its_test_runs('--wait', '--log', str(self.root / 'wait.log')))

    @unittest.skipUnless(HAVE_SCOPE, 'no systemd user manager here')
    def test_scratch_over_its_cap_stops_the_check(self):
        self.env['FROSTLINE_PR_CHECK_SCRATCH_MAX'] = '20M'
        rc, out = self.run_check('--suite', self.suite('s', test_writes=WRITER))
        self.assertEqual(rc, 1, out)
        self.assertRegex(out, r'PR-CHECK FAIL budget: the scratch passed its cap \(\S+ MB > 20 MB in ')
        self.assertRegex(out, r'The largest file then: \S+/big \(\d+ MB\); ')
        self.assertEqual(os.listdir(self.tmp), [])
        self.assert_stopped(int(self.mark.read_text()))

    # ---- without a scope

    def test_no_user_manager_and_ram_scratch_does_not_start(self):
        if PC.fs_type('/dev/shm') != 'tmpfs':
            self.skipTest('no tmpfs /dev/shm here')
        with tempfile.TemporaryDirectory(dir='/dev/shm') as shm:
            self.env.update(TMPDIR=shm, FROSTLINE_PR_CHECK_SYSTEMD_RUN='/nonexistent/systemd-run')
            rc, out = self.run_check('--suite', self.suite('s', test_ok=OK))
            self.assertEqual(rc, 2, out)
            self.assertIn('PR-CHECK CANNOT RUN: no memory budget here (/nonexistent/systemd-run is not installed) and the scratch', out)
            self.assertNotIn('PR-CHECK tests', out)

    def test_no_user_manager_and_disk_scratch_runs_and_says_there_is_no_budget(self):
        if not os.path.isdir('/var/tmp') or PC.fs_type('/var/tmp') == 'tmpfs':
            self.skipTest('no disk-backed /var/tmp here')
        with tempfile.TemporaryDirectory(dir='/var/tmp', prefix='pr-check-budget-test-') as disk:
            self.env.update(TMPDIR=disk, FROSTLINE_PR_CHECK_SYSTEMD_RUN='/nonexistent/systemd-run')
            rc, out = self.run_check('--suite', self.suite('s', test_ok=OK))
            self.assertEqual(rc, 0, out)
            self.assertIn('PR-CHECK budget: NONE (/nonexistent/systemd-run is not installed): this run can use all', out)
            self.assertEqual(os.listdir(disk), [])

    def test_budget_off_says_so_and_runs(self):
        self.env['FROSTLINE_PR_CHECK_BUDGET'] = 'off'
        rc, out = self.run_check('--suite', self.suite('s', test_ok=OK))
        self.assertEqual(rc, 0, out)
        self.assertIn('PR-CHECK budget: NONE (FROSTLINE_PR_CHECK_BUDGET=off)', out)


if __name__ == '__main__':
    unittest.main()
