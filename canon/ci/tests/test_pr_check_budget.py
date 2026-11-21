"""canon/ci/pr_check.py's memory budget: the check runs in a transient systemd user scope with MemoryMax, its scratch has a cap,
the limits are printed first, an oversized check is stopped alone with a clear line, and its folder is removed.

Every test runs a COPY of pr_check.py in a made-up repository (as test_pr_check.py does). The scope tests need a reachable
systemd user manager and are skipped without one (a CI runner); the refusal tests fake its absence."""
import importlib.util
import os
import shutil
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
class T(unittest.TestCase):
    def test_greedy(self):
        open(os.environ['FL_TEST_MARK'], 'w').write(str(os.getpid()))
        blocks = [bytearray(os.urandom(1) * (16 << 20)) for _ in range(25)]
        time.sleep(60)
'''

# 5 MB into the scratch every 0.2 s for 30 s: the 2 s watchdog sees it pass a 20 MB cap long before the end
WRITER = '''
import os, tempfile, time, unittest
class T(unittest.TestCase):
    def test_writes(self):
        open(os.environ['FL_TEST_MARK'], 'w').write(str(os.getpid()))
        with open(os.path.join(tempfile.gettempdir(), 'big'), 'wb') as f:
            for _ in range(150):
                f.write(b'x' * (5 << 20)); f.flush()
                time.sleep(0.2)
'''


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
        self.env = dict(os.environ, TMPDIR=str(self.tmp), FROSTLINE_PR_CHECK_SLOT_DIR=str(self.root / 'slots'), FL_TEST_MARK=str(self.mark))
        for k in ('FROSTLINE_PR_CHECK_SLOT_HELD', 'FROSTLINE_PR_CHECK_BUDGET_HELD', 'FROSTLINE_PR_CHECK_RUN_DIR', 'FROSTLINE_PR_CHECK_BUDGET',
                  'FROSTLINE_PR_CHECK_MEM_MAX', 'FROSTLINE_PR_CHECK_SCRATCH_MAX'):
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

    # ---- in a scope

    @unittest.skipUnless(HAVE_SCOPE, 'no systemd user manager here')
    def test_the_limits_come_first_and_a_clean_run_reports_its_peaks(self):
        rc, out = self.run_check('--suite', self.suite('s', test_ok=OK))
        self.assertEqual(rc, 0, out)
        first = next(l for l in out.splitlines() if l.startswith('PR-CHECK'))
        self.assertRegex(first, r'^PR-CHECK budget: MemoryMax \S+ \S+ \(RAM and tmpfs pages together, no swap; .* scratch at most '
                                r'\S+ \S+ in \S+frostline-pr-check-\S+ \(\S+\), scope frostline-pr-check-\d+\.scope')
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
            self.assertIn('PR-CHECK FAIL budget: the check reached MemoryMax 150 MB', out)
            self.assertLess(time.monotonic() - t0, 50, 'stopped at the limit, not after the test\'s 60 s')
            self.assertEqual(os.listdir(self.tmp), [], 'the run folder is removed')
            pid = int(self.mark.read_text())
            self.assertFalse(os.path.exists('/proc/%d' % pid), 'the greedy test process is gone')
            self.assertIsNone(bystander.poll(), 'a process outside the check is untouched')
        finally:
            bystander.kill()
            bystander.wait()

    @unittest.skipUnless(HAVE_SCOPE, 'no systemd user manager here')
    def test_scratch_over_its_cap_stops_the_check(self):
        self.env['FROSTLINE_PR_CHECK_SCRATCH_MAX'] = '20M'
        rc, out = self.run_check('--suite', self.suite('s', test_writes=WRITER))
        self.assertEqual(rc, 1, out)
        self.assertRegex(out, r'PR-CHECK FAIL budget: the scratch passed its cap \(\S+ MB > 20 MB in ')
        self.assertEqual(os.listdir(self.tmp), [])
        self.assertFalse(os.path.exists('/proc/%d' % int(self.mark.read_text())))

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
