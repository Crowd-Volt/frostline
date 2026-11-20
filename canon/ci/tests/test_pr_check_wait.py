"""pr_check.py --wait: queue and run with the output in a log, print at most 15 lines (lane trace audit 1120, pattern 7).
Run: python3 -m unittest canon/ci/tests/test_pr_check_wait.py"""
import importlib.util
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CI = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('pr_check_wait_under_test', CI / 'pr_check.py')
PC = importlib.util.module_from_spec(spec)
spec.loader.exec_module(PC)

FAIL_LOG = '''PR-CHECK slot 1 of 3 taken after 0s in the queue
All checks passed!
PR-CHECK lint PASS rules=E9,F63,F7,F82 roots=6 0s
FAIL: test_own_force_matches_parser (test_users_security.L2Functional.test_own_force_matches_parser)
----------------------------------------------------------------------
AssertionError: Items in the first set but not the second:
PR-CHECK rerun suite=canon/stack/tools: 1 failed, running them once more, alone
FAIL: test_own_force_matches_parser (test_users_security.L2Functional.test_own_force_matches_parser)
PR-CHECK tests FAIL suite=canon/stack/tools unittest=2124 scripts=5 413s: unittest 1 failed twice (same run locally: python3 canon/ci/pr_check.py --suite canon/stack/tools)
PR-CHECK tests PASS suite=canon/ci unittest=68 scripts=0 10s
PR-CHECK temp PASS: 0 leftover entries
PR-CHECK FAIL 443s (+58s in the queue)
'''
PASS_LOG = '''PR-CHECK slot 1 of 3 taken after 250s in the queue
PR-CHECK tests PASS suite=canon/stack/tools unittest=2083 scripts=5 416s rerun_passed=1
PR-CHECK temp PASS: 0 leftover entries
PR-CHECK RERUN-PASSED: 1 tests failed, then passed when run again alone. Each is a bug to report to the lane that owns the test:
  RERUN-PASSED canon/stack/tools: test_record_stream.Stream.test_a_burst
PR-CHECK PASS 443s rerun_passed=1 (+250s in the queue)
'''


class Summary(unittest.TestCase):
    def test_a_failure_names_the_test_and_the_log(self):
        out = PC.summarize(FAIL_LOG, 1, '/tmp/x.log')
        self.assertTrue(out[0].startswith('PR-CHECK FAIL 443s (+58s in the queue)'))
        self.assertTrue(out[0].endswith('log: /tmp/x.log'))
        self.assertIn('tests FAIL suite=canon/stack/tools unittest=2124', ' '.join(out))
        self.assertEqual(sum('test_own_force_matches_parser' in l for l in out), 1)   # once, not once per run of it
        self.assertLessEqual(len(out), 15)

    def test_a_pass_still_names_the_rerun_passed_tests(self):
        out = PC.summarize(PASS_LOG, 0, '/tmp/y.log')
        self.assertTrue(out[0].startswith('PR-CHECK PASS 443s rerun_passed=1'))
        self.assertIn('RERUN-PASSED canon/stack/tools: test_record_stream.Stream.test_a_burst', out)

    def test_many_failures_are_cut_at_fifteen_lines_and_say_how_many_more(self):
        log = ''.join('FAIL: test_n%d (m.C.test_n%d)\n' % (i, i) for i in range(40)) + 'PR-CHECK FAIL 9s\n'
        out = PC.summarize(log, 1, '/tmp/z.log')
        self.assertEqual(len(out), 15)
        self.assertRegex(out[-1], r'\(\+\d+ more lines: see the log\)')

    def test_lint_lines_and_a_missing_verdict(self):
        out = PC.summarize('canon/x.py:3:1: F821 undefined name `y`\nPR-CHECK lint FAIL rules=F82 0s: fix the lines above\n', 1, '/l')
        self.assertTrue(out[0].startswith('PR-CHECK FAIL rc=1') or out[0].startswith('PR-CHECK FAIL'))
        self.assertIn('canon/x.py:3:1: F821 undefined name `y`', out)
        self.assertIn('(no verdict line', PC.summarize('', 1, '/l')[0])


class EndToEnd(unittest.TestCase):
    def run_wait(self, *args):
        with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as d:
            log = os.path.join(d, 'run.log')
            p = subprocess.run([sys.executable, str(CI / 'pr_check.py'), '--wait', '--log', log, *args], capture_output=True, text=True,
                               timeout=300, env=dict(os.environ, TMPDIR=d))
            return p, (Path(log).read_text() if os.path.exists(log) else '')

    def test_a_passing_run_prints_few_lines_and_keeps_the_whole_log(self):
        p, log = self.run_wait('--suite', 'canon/ci', '--only', 'test_normalize_headers')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        lines = p.stdout.splitlines()
        self.assertLessEqual(len(lines), 15)
        self.assertTrue(lines[0].startswith('PR-CHECK PASS'), lines)
        self.assertIn('PR-CHECK tests PASS', log)      # the whole output is in the log, not on the screen
        self.assertNotIn('PR-CHECK tests PASS', p.stdout)

    def test_a_run_that_cannot_start_says_so_with_the_same_status(self):
        p, log = self.run_wait('--suite', 'canon/no-such-suite')
        self.assertEqual(p.returncode, 2)
        self.assertIn('CANNOT RUN', p.stdout)
        self.assertLessEqual(len(p.stdout.splitlines()), 15)


if __name__ == '__main__':
    unittest.main()
