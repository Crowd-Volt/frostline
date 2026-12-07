"""Every scenario dserver_safety_probe.c accepts runs in the core build's gate (run_dserver_safety_test.sh's default list).

A scenario outside the default list never runs in a core build, so it can sit there unable to pass and nobody sees it."""

import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
TESTS = REPO / 'canon/darling/tests'


class SafetyScenarios(unittest.TestCase):
    def test_the_probe_has_no_scenario_the_gate_skips(self):
        probe, runner = TESTS / 'dserver_safety_probe.c', TESTS / 'run_dserver_safety_test.sh'
        if not (probe.is_file() and runner.is_file()):
            self.skipTest('the public export omits the Darling tests')
        accepted = set(re.findall(r'strcmp\(\s*scenario\s*,\s*"([^"]+)"\s*\)', probe.read_text()))
        default = re.search(r'\$\{SCENARIOS:-([^}]+)\}', runner.read_text())
        self.assertIsNotNone(default, 'run_dserver_safety_test.sh no longer has a default scenario list')
        self.assertTrue(accepted)
        self.assertEqual(accepted, set(default.group(1).split()))


if __name__ == '__main__':
    unittest.main()
