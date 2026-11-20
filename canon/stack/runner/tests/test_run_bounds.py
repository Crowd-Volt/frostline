"""canon4.37.5: `frostline up --minutes N` takes any whole number of minutes (#686), so the launcher AND the runner must take
any bound from 60 to 86400 seconds. On the installed 4.37.5 r1 `up --minutes 5` passed the CLI and launch.py and died in
run.py: "--late-ui-observer requires --ui-observer and --seconds 600" (the runner still knew four bounds only).
Run: python3 -m unittest canon/stack/runner/tests/test_run_bounds.py"""
import re
import unittest
from pathlib import Path
from _names import RUNNER_PY

REPO = Path(__file__).resolve().parents[4]
RUN = (REPO / RUNNER_PY).read_text()
LAUNCH = (REPO / 'canon/stack/runner/launch.py').read_text()


class RunBounds(unittest.TestCase):
    def bound_ok(self):
        m = re.search(r'^def run_bound_ok\(seconds\):\n(?:    .*\n)+', RUN, re.M)
        self.assertTrue(m, 'run.py has no run_bound_ok()')
        ns = {}
        exec(m.group(0), ns)
        return ns['run_bound_ok']

    def test_runner_takes_every_bound_the_launcher_can_send(self):
        ok = self.bound_ok()
        for s in (60, 300, 600, 900, 1380, 3600, 5400, 86400):
            self.assertTrue(ok(s), s)
        for s in (0, 59, 86401):
            self.assertFalse(ok(s), s)

    def test_no_check_is_left_on_the_four_old_bounds(self):
        self.assertNotIn('seconds in RUN_BOUNDS', RUN)
        self.assertNotIn('seconds not in RUN_BOUNDS', RUN)
        self.assertIn('assert 1 <= args.seconds <= 86400', RUN)

    def test_launcher_range_is_the_runner_range(self):
        self.assertIn("choices=range(60, 86401)", LAUNCH)


if __name__ == '__main__':
    unittest.main()
