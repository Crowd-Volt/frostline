"""canon/ci/pr_check.py: the five slots, the private temporary folder and its report, and the rerun names.

Every test runs a COPY of pr_check.py inside a small made-up repository in a temporary folder, with its own slot folder
(FROSTLINE_PR_CHECK_SLOT_DIR), so nothing here waits for the box's real slots or touches the real suites."""
import importlib.util
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

SRC = Path(__file__).resolve().parents[1] / 'pr_check.py'
spec = importlib.util.spec_from_file_location('pr_check_second_tries', SRC)
PC = importlib.util.module_from_spec(spec)
spec.loader.exec_module(PC)

LEAKY = '''
import os, tempfile, unittest
class T(unittest.TestCase):
    def test_clean(self):
        d = tempfile.mkdtemp(prefix='clean-'); os.rmdir(d)
    def test_leaves_a_folder(self):
        tempfile.mkdtemp(prefix='left-behind-')
'''
FLAKY = '''
import os, unittest
MARK = os.environ['FL_TEST_MARK']
class T(unittest.TestCase):
    def test_second_try(self):
        if not os.path.exists(MARK):
            open(MARK, 'w').close()
            self.fail('first try')
    def test_always(self):
        self.assertTrue(True)
'''
BROKEN = '''
import unittest
class T(unittest.TestCase):
    def test_never(self):
        self.fail('always')
'''
SLOW = '''
import os, subprocess, sys, time, tempfile, unittest
class T(unittest.TestCase):
    def test_sleeps(self):
        tempfile.mkdtemp(prefix='slow-')
        subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'])   # a child the test never reaps
        open(os.environ['FL_TEST_MARK'], 'w').close()
        time.sleep(300)
'''
HUNG = '''
import threading, unittest
class T(unittest.TestCase):
    def test_waits_for_what_never_comes(self):
        threading.Event().wait()
'''
SIGNALS = '''
import signal, unittest
class T(unittest.TestCase):
    def test_the_signals_are_the_defaults(self):
        self.assertEqual([signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGHUP)], [signal.SIG_DFL] * 2)
'''
OK = '''
import unittest
class T(unittest.TestCase):
    def test_ok(self):
        self.assertEqual(1, 1)
'''


REFUSED = '''
import unittest
class T(unittest.TestCase):
    def test_wants_room(self):
        self.assertTrue(False, {'ok': False, 'error': 'space', 'message': 'operation refused (space)'})
'''

# Ends every process of one fixture's runs: all of them inherit its FL_TEST_MARK. A check under test starts each of its test
# processes in a session of its own, so one that is SIGKILLed leaves them behind (15 on the box, 12-04). The reaper has its
# own session and acts when its stdin closes: at tearDown, or when the test process itself is gone (a check around this one
# that timed out or was stopped kills that process's group, and no tearDown runs).
REAPER = r'''
import os, signal, sys, time
mark = b'\0FL_TEST_MARK=' + os.fsencode(sys.argv[1]) + b'\0'
def carries(pid):
    try:
        with open('/proc/%d/environ' % pid, 'rb') as f:
            return mark in b'\0' + f.read()
    except OSError:
        return False
sys.stdin.buffer.read()
end = time.monotonic() + 20
while True:
    found = [int(n) for n in os.listdir('/proc') if n.isdigit() and int(n) != os.getpid() and carries(int(n))]
    if not found:
        sys.exit(0)
    if time.monotonic() > end:
        sys.exit('still running: %s' % found)
    for pid in found:
        try:
            fd = os.pidfd_open(pid)
        except OSError:
            continue
        try:
            if carries(pid):      # the descriptor holds this process, and it is still one of ours
                signal.pidfd_send_signal(fd, signal.SIGKILL)
        except OSError:
            pass
        finally:
            os.close(fd)
    time.sleep(0.05)
'''
# a test process of its own that starts a check on the SLOW suite and then waits to be killed
DRIVER = r'''
import sys, time
sys.path.insert(0, sys.argv[1])
import test_pr_check as t
c = t.PrCheck('test_only_runs_one_file_without_a_slot_and_says_what_it_is')
c.setUp()
c.start('--suite', c.suite('s', test_slow=t.SLOW))
c.wait_for(c.mark.exists, 'the slow test started')
print(c.mark, flush=True)
time.sleep(300)
'''


# A stand-in for the lab-free canary (canon/ci/canary_lab_free.py) and the Go gate's tools it needs to start, so a full
# (no --suite) run reaches start_canary_lab_free without a real Go toolchain. with_canary() also sets FROSTLINE_KIT_RELEASE
# (the canary always starts) and FROSTLINE_PR_CHECK_FAST_DONE (skip the git-only fast pre-check); the runs pass --local.
GO_TOOLS_STUB = '''
import sys
from pathlib import Path
def cache_dir(env): return Path(env.get('TMPDIR', '/tmp'))
def toolchain(cache): return Path(sys.executable).parent
def memory_headroom(): return None
if __name__ == '__main__':
    sys.exit(0)
'''
# a canary that outlives an instant suite set: it sleeps, then says its one line and finishes on its own
CANARY_SLEEPS = '''
import os, sys, time
time.sleep(float(os.environ['FL_CANARY_SLEEP']))
print('CANARY-FAKE verdict OK', flush=True)
open(os.environ['FL_CANARY_DONE'], 'w').close()
sys.exit(0)
'''
# a canary that runs beside the suites until it is killed; it records its pid last so the test can watch it
CANARY_WAITS = '''
import os, time
time.sleep(0.2)
with open(os.environ['FL_CANARY_PID'], 'w') as f:
    f.write(str(os.getpid()))
time.sleep(300)
'''


def marked(mark):
    """the pids of the processes that carry the fixture's FL_TEST_MARK"""
    want, found = b'\0FL_TEST_MARK=' + os.fsencode(mark) + b'\0', []
    for name in os.listdir('/proc'):
        if name.isdigit():
            try:
                if want in b'\0' + Path('/proc', name, 'environ').read_bytes():
                    found.append(int(name))
            except OSError:
                pass
    return found


class PrCheck(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        self.root = Path(self.t.name)
        self.repo = self.root / 'repo'
        (self.repo / 'canon/ci').mkdir(parents=True)
        shutil.copy(SRC, self.repo / 'canon/ci/pr_check.py')
        (self.repo / 'canon/ci/suites.json').write_text('{"public": {"suites": [], "lint_roots": []}}')   # pr_check reads its suites from this file
        self.tmp = self.root / 'tmp'       # the "system" temporary folder of the runs under test
        self.tmp.mkdir()
        self.mark = self.root / 'mark'
        self.short = self.root / 'short'
        self.short.mkdir()
        self.env = dict(os.environ, TMPDIR=str(self.tmp), FROSTLINE_PR_CHECK_SHORT_PARENT=str(self.short), FROSTLINE_PR_CHECK_SLOT_DIR=str(self.root / 'slots'), FL_TEST_MARK=str(self.mark))
        self.env.pop('FROSTLINE_PR_CHECK_SLOT_HELD', None)      # this test itself runs inside a pr_check that holds a slot
        for k in ('FROSTLINE_PR_CHECK_BUDGET_HELD', 'FROSTLINE_PR_CHECK_RUN_DIR'):   # and inside its memory budget
            self.env.pop(k, None)
        self.env['FROSTLINE_PR_CHECK_BUDGET'] = 'off'           # these tests are about the folder and the slots; the budget has its own
        self.procs = []
        self.reaper = subprocess.Popen([sys.executable, '-I', '-c', REAPER, str(self.mark)], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.PIPE, start_new_session=True, env={k: v for k, v in os.environ.items() if k != 'FL_TEST_MARK'})

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.wait()
            if p.stdout:
                p.stdout.close()
        self.end_runs()
        self.t.cleanup()

    def end_runs(self):
        """every process any run of this fixture started is gone when this returns"""
        if self.reaper.stdin.closed:
            return
        _, err = self.reaper.communicate(timeout=40)
        self.assertEqual(self.reaper.returncode, 0, err)

    def suite(self, name, **files):
        d = self.repo / name / 'tests'
        d.mkdir(parents=True)
        for f, text in files.items():
            (d / (f + '.py')).write_text(text)
        return name

    def argv(self, *args):
        return [sys.executable, '-B', str(self.repo / 'canon/ci/pr_check.py')] + list(args)

    def run_check(self, *args, timeout=120):
        r = subprocess.run(self.argv(*args), env=self.env, capture_output=True, text=True, timeout=timeout)
        return r.returncode, r.stdout + r.stderr

    def start(self, *args):
        p = subprocess.Popen(self.argv(*args), env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.procs.append(p)
        return p

    def wait_for(self, cond, what, seconds=60):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            if cond():
                return
            time.sleep(0.05)
        self.fail('never happened: ' + what)

    # ---- a job that never ends

    def test_a_job_that_times_out_names_the_test_and_line_it_hung_in(self):
        copy = self.repo / 'canon/ci/pr_check.py'
        text = copy.read_text()
        self.assertEqual(text.count('SUITE_TIMEOUT = 900\n'), 1)
        copy.write_text(text.replace('SUITE_TIMEOUT = 900\n', 'SUITE_TIMEOUT = 40\n'))
        rc, out = self.run_check('--suite', self.suite('s', test_hung=HUNG))
        self.assertEqual(rc, 1, out)
        self.assertIn('unittest timed out after 40s', out)
        self.assertIn('most recent call first', out)
        self.assertRegex(out, r'test_hung\.py", line \d+ in test_waits_for_what_never_comes')

    def test_a_test_process_has_no_signal_handler_of_the_check_for_its_forked_children_to_inherit(self):
        rc, out = self.run_check('--suite', self.suite('s', test_signals=SIGNALS))
        self.assertEqual(rc, 0, out)

    # ---- a box short of disk

    def test_a_check_does_not_start_on_a_box_short_of_disk(self):
        self.env['FROSTLINE_PR_CHECK_DISK_FLOOR'] = '1000000G'
        rc, out = self.run_check('--suite', self.suite('s', test_leaky=LEAKY))
        self.assertEqual(rc, 2, out)
        self.assertRegex(out, r'PR-CHECK CANNOT RUN: only [0-9.]+ \wB is free on \S+ and a check needs [0-9.]+ GB free to start\. Nothing was tested\.')
        self.assertNotIn('PR-CHECK tests', out)

    def box_that_filled_up_after_the_check_started(self):
        copy = self.repo / 'canon/ci/pr_check.py'
        text = copy.read_text()
        self.assertEqual(text.count('        short = short_of_disk([tempfile.gettempdir()'), 1)
        copy.write_text(text.replace('        short = short_of_disk([tempfile.gettempdir()', '        short = None and short_of_disk([tempfile.gettempdir()'))
        self.env['FROSTLINE_PR_CHECK_DISK_FLOOR'] = '1000000G'

    def test_tests_refused_for_disk_space_on_a_short_box_decide_nothing(self):
        self.box_that_filled_up_after_the_check_started()
        rc, out = self.run_check('--suite', self.suite('s', test_room=REFUSED))
        self.assertEqual(rc, 2, out)
        self.assertRegex(out, r'PR-CHECK tests CANNOT RUN: every failing test was refused for disk space and only [0-9.]+ \wB is free on ')
        self.assertRegex(out, r'(?m)^PR-CHECK CANNOT RUN \d+s')

    def test_a_space_refusal_with_disk_to_spare_or_beside_another_failure_is_a_failure(self):
        self.env['FROSTLINE_PR_CHECK_DISK_FLOOR'] = '1K'
        rc, out = self.run_check('--suite', self.suite('s', test_room=REFUSED))
        self.assertEqual(rc, 1, out)
        self.box_that_filled_up_after_the_check_started()
        rc, out = self.run_check('--suite', self.suite('t', test_room=REFUSED, test_broken=BROKEN))
        self.assertEqual(rc, 1, out)
        self.assertNotIn('CANNOT RUN', out)

    # ---- the temporary folder

    def test_a_clean_run_passes_and_leaves_nothing(self):
        rc, out = self.run_check('--suite', self.suite('s', test_ok=OK))
        self.assertEqual(rc, 0, out)
        self.assertIn('PR-CHECK temp PASS: 0 leftover entries', out)
        self.assertRegex(out, r'PR-CHECK tests PASS suite=s unittest=1 scripts=0 \d+s')
        self.assertRegex(out, r'PR-CHECK slot [1-5] of 5 taken')
        self.assertEqual(os.listdir(self.tmp), [])

    def test_a_leftover_fails_the_run_names_its_test_and_is_removed(self):
        rc, out = self.run_check('--suite', self.suite('s', test_leaky=LEAKY))
        self.assertEqual(rc, 1, out)
        self.assertIn('PR-CHECK temp FAIL: 1 entries', out)
        self.assertRegex(out, r's: test_leaky\.T\.test_leaves_a_folder: 1 \(left-behind-')
        self.assertNotIn('test_clean:', out)
        self.assertEqual(os.listdir(self.tmp), [], 'the run folder is removed although the run failed')

    def test_sigterm_removes_the_folder_and_kills_the_tests_children(self):
        p = self.start('--suite', self.suite('s', test_slow=SLOW))
        self.wait_for(self.mark.exists, 'the slow test started')
        run_dirs = [d for d in self.tmp.iterdir() if d.name.startswith('frostline-pr-check-')]
        self.assertEqual(len(run_dirs), 1)
        pids = subprocess.run(['pgrep', '-f', re.escape(str(self.repo)) + '|time.sleep\\(300\\)'], capture_output=True, text=True).stdout.split()
        short_dirs = [d for d in self.short.iterdir() if d.name.startswith('fpc-')]
        self.assertEqual(len(short_dirs), 1, 'the test folders are in one short folder')
        mine = [int(x) for x in pids if self.is_ours(int(x), short_dirs[0])]
        self.assertGreaterEqual(len(mine), 2, 'the test process and its sleeping child are running')
        p.send_signal(signal.SIGTERM)
        self.assertEqual(p.wait(timeout=30), 128 + signal.SIGTERM)
        self.assertEqual(os.listdir(self.tmp), [])
        self.assertEqual(os.listdir(self.short), [], 'the short folder is removed too')
        self.wait_for(lambda: not any(os.path.exists('/proc/%d' % x) and self.state(x) != 'Z' for x in mine), 'the test group is dead', 10)

    def is_ours(self, pid, run_dir):
        try:
            env = Path('/proc/%d/environ' % pid).read_bytes()
        except OSError:
            return False
        return str(run_dir).encode() in env

    def state(self, pid):
        try:
            return Path('/proc/%d/stat' % pid).read_text().rsplit(')', 1)[1].split()[0]
        except OSError:
            return 'Z'

    # ---- the lab-free canary, started beside the suites on a full run

    def with_canary(self, canary, suites='{"public": {"suites": [], "lint_roots": []}}'):
        (self.repo / 'canon/ci/suites.json').write_text(suites)
        (self.repo / 'canon/ci/canary_lab_free.py').write_text(canary)
        (self.repo / 'canon/go/tools').mkdir(parents=True)
        (self.repo / 'canon/go/tools/check.py').write_text(GO_TOOLS_STUB)
        self.env['FROSTLINE_KIT_RELEASE'] = '1'
        self.env['FROSTLINE_PR_CHECK_FAST_DONE'] = '1'

    def test_a_canary_slower_than_the_suites_survives_the_pools_normal_finish_and_is_awaited(self):
        # the pool's normal-completion kill_live() must leave the canary for finish_canary_lab_free; on main the canary is in
        # LIVE, so the pool SIGKILLs it before it finishes and the stage fails on an empty log (this test fails on main)
        self.with_canary(CANARY_SLEEPS)
        done = self.root / 'canary-done'
        self.env['FL_CANARY_SLEEP'] = '6'
        self.env['FL_CANARY_DONE'] = str(done)
        rc, out = self.run_check('--tests', '--local', timeout=90)
        self.assertEqual(rc, 0, out)
        self.assertIn('CANARY-FAKE verdict OK', out)     # its log was awaited and read, not an empty buffer from a SIGKILL
        self.assertTrue(done.exists(), 'the canary finished on its own; the pool did not kill it')

    def test_a_sigterm_kills_the_canary_running_beside_the_suites(self):
        self.with_canary(CANARY_WAITS, '{"public": {"suites": ["s"], "lint_roots": []}}')
        self.suite('s', test_slow=SLOW)
        pidf = self.root / 'canary-pid'
        self.env['FL_CANARY_PID'] = str(pidf)
        def canary_pid():
            try:
                return int(pidf.read_text())
            except (OSError, ValueError):
                return 0
        p = self.start('--tests', '--local')
        self.wait_for(self.mark.exists, 'the slow suite test started')
        self.wait_for(lambda: canary_pid() > 0, 'the canary started')
        cpid = canary_pid()
        self.assertTrue(os.path.isdir('/proc/%d' % cpid), 'the canary is running beside the suites')
        p.send_signal(signal.SIGTERM)
        self.assertEqual(p.wait(timeout=30), 128 + signal.SIGTERM)
        self.wait_for(lambda: not (os.path.isdir('/proc/%d' % cpid) and self.state(cpid) != 'Z'),
                      'the canary is reaped, not left an orphan', 10)
        self.assertEqual(os.listdir(self.tmp), [])

    def test_what_a_sigkilled_check_leaves_running_ends_with_the_fixture(self):
        p = self.start('--suite', self.suite('s', test_slow=SLOW))
        self.wait_for(self.mark.exists, 'the slow test started')
        p.send_signal(signal.SIGKILL)
        p.wait()
        left = marked(self.mark)
        self.assertGreaterEqual(len(left), 2, 'the test process and its child outlive a SIGKILLed check')
        self.end_runs()
        self.assertEqual(marked(self.mark), [])

    def test_a_killed_test_process_leaves_none_of_its_runs_behind(self):
        env = dict(self.env, TMPDIR=str(self.tmp))
        driver = subprocess.Popen([sys.executable, '-B', '-c', DRIVER, str(Path(__file__).resolve().parent)], env=env,
                                  stdout=subprocess.PIPE, text=True, start_new_session=True)
        self.procs.append(driver)
        mark = driver.stdout.readline().strip()
        self.assertTrue(mark, 'the driver started its slow check')
        self.assertGreaterEqual(len(marked(mark)), 3, 'its check, test process and child')
        os.killpg(driver.pid, signal.SIGKILL)      # as a check around it ends a test process: its group, and no tearDown
        driver.wait()
        self.wait_for(lambda: not marked(mark), 'the driver\'s runs are gone', 30)

    def test_a_killed_runs_folder_is_removed_by_the_next_run(self):
        dead = subprocess.Popen([sys.executable, '-c', 'pass'])
        dead.wait()
        stale = self.tmp / 'frostline-pr-check-stale1'
        (stale / 'suite-0/tmp/junk').mkdir(parents=True)
        (stale / 'owner.pid').write_text('%d\n' % dead.pid)
        live = self.tmp / 'frostline-pr-check-live1'
        live.mkdir()
        (live / 'owner.pid').write_text('%d\n' % os.getpid())
        unknown = self.tmp / 'frostline-pr-check-noowner'
        unknown.mkdir()
        rc, out = self.run_check('--suite', self.suite('s', test_ok=OK))
        self.assertEqual(rc, 0, out)
        self.assertIn('removed 1 folders of earlier runs', out)
        self.assertEqual(sorted(os.listdir(self.tmp)), ['frostline-pr-check-live1', 'frostline-pr-check-noowner'])

    # ---- reruns

    def test_a_test_that_passes_on_its_second_try_is_named_and_the_run_passes(self):
        rc, out = self.run_check('--suite', self.suite('s', test_flaky=FLAKY))
        self.assertEqual(rc, 0, out)
        self.assertIn('RERUN-PASSED s: test_flaky.T.test_second_try', out)
        self.assertNotIn('RERUN-PASSED s: test_flaky.T.test_always', out)
        self.assertRegex(out, r'PR-CHECK tests PASS suite=s unittest=2 scripts=0 \d+s rerun_passed=1')
        self.assertRegex(out.strip().splitlines()[-1], r'^PR-CHECK PASS \d+s rerun_passed=1')

    def test_on_github_a_second_try_is_a_warning_on_its_test_and_the_run_stays_green(self):
        s = self.suite('s', test_flaky=FLAKY)
        for on_github in ('', 'true'):
            self.env['GITHUB_ACTIONS'] = on_github
            self.mark.unlink(missing_ok=True)
            rc, out = self.run_check('--suite', s)
            self.assertEqual(rc, 0, out)
            self.assertIn('RERUN-PASSED s: test_flaky.T.test_second_try', out)
            said = [text for text in out.splitlines() if text.startswith('::')]
            self.assertEqual(len(said), 1 if on_github else 0, out)
        line = FLAKY.splitlines().index('    def test_second_try(self):') + 1
        self.assertTrue(said[0].startswith(f'::warning file=s/tests/test_flaky.py,line={line},title=Passed only at the second try::'
                                           'test_flaky.T.test_second_try failed, then passed when run again alone.'), said)

    def test_nine_second_tries_are_named_and_the_rest_is_one_number(self):
        said = []
        reruns = [('canon/ci', f'test_gone.T.test_{n}') for n in range(11)] + [('canon/ci', 'script test_gone_too.py')]
        with mock.patch.object(PC, 'say', side_effect=said.append), mock.patch.dict(os.environ, {'GITHUB_ACTIONS': 'true'}):
            PC.warn_second_tries(reruns[:9])
            self.assertEqual(len(said), 9)
            said.clear()
            PC.warn_second_tries(reruns)
            self.assertEqual(len(said), 10)   # GitHub shows no more of one step
            self.assertTrue(said[0].startswith('::warning file=canon/ci/tests/test_gone.py,line=1,'), said[0])   # no such file: no line
            self.assertTrue(said[-1].endswith('::and 3 more: look for RERUN-PASSED in the log'), said[-1])
            said.clear()
            PC.warn_second_tries(reruns[-1:])
            self.assertTrue(said[0].startswith('::warning file=canon/ci/tests/test_gone_too.py,line=1,'), said[0])
            PC.warn_second_tries([])
            self.assertEqual(len(said), 1)

    def test_a_test_that_fails_twice_fails(self):
        rc, out = self.run_check('--suite', self.suite('s', test_broken=BROKEN))
        self.assertEqual(rc, 1, out)
        self.assertIn('unittest 1 failed twice', out)
        self.assertNotIn('RERUN-PASSED', out)

    def test_only_runs_one_file_without_a_slot_and_says_what_it_is(self):
        s = self.suite('s', test_ok=OK, test_broken=BROKEN)
        rc, out = self.run_check('--suite', s, '--only', 'test_ok.py')
        self.assertEqual(rc, 0, out)
        self.assertNotIn('PR-CHECK slot', out)
        self.assertIn('not the check of record', out.strip().splitlines()[-1])
        self.assertFalse((self.root / 'slots').exists())
        self.assertEqual(self.run_check('--only', 'test_ok')[0], 2)
        self.assertEqual(self.run_check('--suite', s, '--only', 'test_nothing')[0], 1)

    # ---- the slots

    def hold_all_slots(self):
        """five slow runs (each its own worktree: only one WAITING check per worktree is allowed) until all five slots are taken"""
        self.suite('slow', test_slow=SLOW)
        self.suite('quick', test_ok=OK)
        holders = [self.start('--suite', 'slow') for _ in range(5)]
        slots = self.root / 'slots'
        self.wait_for(lambda: all((slots / ('slot-%d' % i)).exists() and (slots / ('slot-%d' % i)).read_text().strip() for i in range(5)),
                      'all five slots taken')
        return holders

    def test_a_sixth_run_waits_for_a_slot_and_starts_when_one_is_free(self):
        a, *rest = self.hold_all_slots()
        c = self.start('--suite', 'quick')
        first = c.stdout.readline()
        while first.startswith('PR-CHECK budget'):   # the budget's line comes first (here: NONE, BUDGET=off)
            first = c.stdout.readline()
        self.assertRegex(first, r'PR-CHECK slot WAIT: place 1 of 1 in the queue; all 5 slots are taken \(pids \d+, \d+, \d+, \d+, \d+\)')
        self.assertIsNone(c.poll())
        a.send_signal(signal.SIGKILL)          # however a holder dies, the kernel frees its slot
        a.wait()
        rest_out = c.communicate(timeout=60)[0]
        self.assertEqual(c.returncode, 0, rest_out)
        self.assertRegex(rest_out, r'PR-CHECK slot [1-5] of 5 taken after \d+s in the queue')
        for x in rest:
            x.send_signal(signal.SIGTERM)
        for x in rest:
            x.wait(timeout=30)

    def test_no_slot_in_time_is_cannot_run(self):
        self.hold_all_slots()
        slots = self.root / 'slots'
        rc, out = self.run_check('--suite', 'quick', '--lock-wait', '3')
        self.assertEqual(rc, 2, out)
        self.assertIn('no slot came free in 3 s', out)
        self.assertNotIn('PR-CHECK tests', out)
        self.assertEqual(os.listdir(slots / 'queue'), [], 'the ticket is gone')

    def test_a_nested_run_uses_its_parents_slot(self):
        s = self.suite('s', test_ok=OK)
        rc, out = self.run_check('--suite', s, timeout=120)
        self.assertEqual(rc, 0)
        self.env['FROSTLINE_PR_CHECK_SLOT_HELD'] = '1'
        rc, out = self.run_check('--suite', s)
        self.assertEqual(rc, 0, out)
        self.assertIn('PR-CHECK slot: held by the run that started this one', out)

    # ---- the queue (2026-11-22)

    def queue_dir(self):
        q = self.root / 'slots' / 'queue'
        q.mkdir(parents=True, exist_ok=True)
        os.chmod(q, 0o1777)
        return q

    def test_the_slots_of_an_older_branch_still_work_beside_the_two_extra_ones(self):
        """a client with SLOTS=3 only knows slot-0..2: with those three held by it, a new check still gets slot 4 or 5 (and the reverse)"""
        import fcntl
        slots = self.root / 'slots'
        slots.mkdir(exist_ok=True)
        held = []
        for i in range(3):                       # three old-style holders
            f = open(slots / ('slot-%d' % i), 'a+')
            fcntl.flock(f, fcntl.LOCK_EX)
            held.append(f)
        self.addCleanup(lambda: [f.close() for f in held])
        rc, out = self.run_check('--suite', self.suite('s', test_ok=OK))
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r'PR-CHECK slot [45] of 5 taken after 0s')
        # nothing held: a new check takes an extra slot first, so slots 1 to 3 stay free for the old clients
        for f in held:
            f.close()
        held.clear()
        rc, out = self.run_check('--suite', self.suite('s2', test_ok=OK))
        self.assertRegex(out, r'PR-CHECK slot [45] of 5 taken')

    def test_tickets_of_dead_waiters_are_skipped_and_removed(self):
        q = self.queue_dir()
        dead = subprocess.Popen(['true'])
        dead.wait()
        old = q / ('%020d-%d' % (time.time_ns() - 10**9, dead.pid))     # a waiter killed with SIGKILL
        old.write_text('/somewhere/else\n')
        other = subprocess.Popen(['sleep', '60'])
        self.addCleanup(other.kill)
        reused = q / ('%020d-%d' % (time.time_ns() - 100 * 10**9, other.pid))   # a live pid, but the process started after that ticket was made
        reused.write_text('/another/tree\n')
        rc, out = self.run_check('--suite', self.suite('s', test_ok=OK))
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r'PR-CHECK slot [1-5] of 5 taken after 0s')
        self.assertEqual(sorted(os.listdir(q)), [], 'the dead and the reused-pid tickets are removed')

    def test_a_live_waiter_of_another_worktree_keeps_its_place(self):
        q = self.queue_dir()
        sleeper = subprocess.Popen(['sleep', '60'])
        self.addCleanup(sleeper.kill)
        mine = q / ('%020d-%d' % (time.time_ns(), sleeper.pid))
        mine.write_text('/other/worktree\n')
        rc, out = self.run_check('--suite', self.suite('s', test_ok=OK))
        self.assertEqual(rc, 0, out)
        self.assertTrue(mine.exists(), 'a live ticket is never removed by another check')

    def test_a_second_check_of_a_worktree_with_a_waiting_check_is_refused_with_the_reason(self):
        holders = self.hold_all_slots()
        waiter = self.start('--suite', 'quick')
        self.wait_for(lambda: len(os.listdir(self.root / 'slots' / 'queue')) == 1, 'the first check waiting')
        rc, out = self.run_check('--suite', 'quick', timeout=60)
        self.assertEqual(rc, 2, out)
        self.assertRegex(out, r'PR-CHECK CANNOT RUN: another check of this worktree \(.*\) has been waiting in the queue since \d\d:\d\d:\d\dZ, pid %d, place 1 of 1' % waiter.pid)
        self.assertIn('Nothing was tested', out)
        self.assertEqual(len(os.listdir(self.root / 'slots' / 'queue')), 1, 'only the first one is queued; the refused one left no ticket')
        waiter.send_signal(signal.SIGTERM)
        waiter.wait(timeout=30)
        for h in holders:
            h.send_signal(signal.SIGTERM)
        for h in holders:
            h.wait(timeout=30)

    def test_five_checks_of_one_worktree_start_at_once_when_slots_are_free(self):
        """the one-waiter rule is for a check that has to wait: five at once into five free slots all run"""
        self.suite('s', test_ok=OK)
        ps = [self.start('--suite', 's') for _ in range(5)]
        outs = [p.communicate(timeout=120)[0] for p in ps]
        self.assertEqual([p.returncode for p in ps], [0] * 5, outs)

    def test_old_waiters_ahead_do_not_hold_back_the_extra_slots(self):
        """the queue on the day this was written: three old-style holders, many old-style waiters ahead, slots 4 and 5 idle"""
        import fcntl
        slots = self.root / 'slots'
        q = self.queue_dir()
        held = []
        for i in range(3):
            f = open(slots / ('slot-%d' % i), 'a+')
            fcntl.flock(f, fcntl.LOCK_EX)
            held.append(f)
        self.addCleanup(lambda: [f.close() for f in held])
        for k in range(7):                       # old clients: tickets with no v2 mark, pids that live
            sl = subprocess.Popen(['sleep', '60'])
            self.addCleanup(sl.kill)
            (q / ('%020d-%d' % (time.time_ns() - (50 - k) * 10**9, sl.pid))).write_text('/old/worktree%d\n' % k)
        rc, out = self.run_check('--suite', self.suite('s', test_ok=OK))
        self.assertEqual(rc, 0, out)
        self.assertRegex(out, r'PR-CHECK slot [45] of 5 taken after \d+s')


if __name__ == '__main__':
    unittest.main()
