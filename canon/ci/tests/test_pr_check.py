"""canon/ci/pr_check.py: the three slots, the private temporary folder and its report, and the rerun names.

Every test runs a COPY of pr_check.py inside a small made-up repository in a temporary folder, with its own slot folder
(FROSTLINE_PR_CHECK_SLOT_DIR), so nothing here waits for the box's real slots or touches the real suites."""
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

SRC = Path(__file__).resolve().parents[1] / 'pr_check.py'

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
OK = '''
import unittest
class T(unittest.TestCase):
    def test_ok(self):
        self.assertEqual(1, 1)
'''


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
        self.env = dict(os.environ, TMPDIR=str(self.tmp), FROSTLINE_PR_CHECK_SLOT_DIR=str(self.root / 'slots'), FL_TEST_MARK=str(self.mark))
        self.env.pop('FROSTLINE_PR_CHECK_SLOT_HELD', None)      # this test itself runs inside a pr_check that holds a slot
        for k in ('FROSTLINE_PR_CHECK_BUDGET_HELD', 'FROSTLINE_PR_CHECK_RUN_DIR'):   # and inside its memory budget
            self.env.pop(k, None)
        self.env['FROSTLINE_PR_CHECK_BUDGET'] = 'off'           # these tests are about the folder and the slots; the budget has its own
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.wait()
            if p.stdout:
                p.stdout.close()
        self.t.cleanup()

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

    # ---- the temporary folder

    def test_a_clean_run_passes_and_leaves_nothing(self):
        rc, out = self.run_check('--suite', self.suite('s', test_ok=OK))
        self.assertEqual(rc, 0, out)
        self.assertIn('PR-CHECK temp PASS: 0 leftover entries', out)
        self.assertRegex(out, r'PR-CHECK tests PASS suite=s unittest=1 scripts=0 \d+s')
        self.assertIn('PR-CHECK slot 1 of 3 taken', out)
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
        mine = [int(x) for x in pids if self.is_ours(int(x), run_dirs[0])]
        self.assertGreaterEqual(len(mine), 2, 'the test process and its sleeping child are running')
        p.send_signal(signal.SIGTERM)
        self.assertEqual(p.wait(timeout=30), 128 + signal.SIGTERM)
        self.assertEqual(os.listdir(self.tmp), [])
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

    def test_a_fourth_run_waits_for_a_slot_and_starts_when_one_is_free(self):
        self.suite('slow', test_slow=SLOW)
        self.suite('quick', test_ok=OK)
        a, b, b2 = self.start('--suite', 'slow'), self.start('--suite', 'slow'), self.start('--suite', 'slow')
        slots = self.root / 'slots'
        self.wait_for(lambda: all((slots / n).exists() and (slots / n).read_text().strip() for n in ('slot-0', 'slot-1', 'slot-2')), 'all three slots taken')
        c = self.start('--suite', 'quick')
        first = c.stdout.readline()
        while first.startswith('PR-CHECK budget'):   # the budget's line comes first (here: NONE, BUDGET=off)
            first = c.stdout.readline()
        self.assertRegex(first, r'PR-CHECK slot WAIT: place 1 of 1 in the queue; all 3 slots are taken \(pids \d+, \d+, \d+\)')
        self.assertIsNone(c.poll())
        a.send_signal(signal.SIGKILL)          # however a holder dies, the kernel frees its slot
        a.wait()
        rest = c.communicate(timeout=60)[0]
        self.assertEqual(c.returncode, 0, rest)
        self.assertRegex(rest, r'PR-CHECK slot [123] of 3 taken after \d+s in the queue')
        for x in (b, b2):
            x.send_signal(signal.SIGTERM)
        for x in (b, b2):
            x.wait(timeout=30)

    def test_no_slot_in_time_is_cannot_run(self):
        self.suite('slow', test_slow=SLOW)
        self.suite('quick', test_ok=OK)
        self.start('--suite', 'slow'), self.start('--suite', 'slow'), self.start('--suite', 'slow')
        slots = self.root / 'slots'
        self.wait_for(lambda: all((slots / n).exists() and (slots / n).read_text().strip() for n in ('slot-0', 'slot-1', 'slot-2')), 'all three slots taken')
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


if __name__ == '__main__':
    unittest.main()
