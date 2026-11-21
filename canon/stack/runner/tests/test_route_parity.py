"""lab 2 t148: route parity between `frostline test` (a test run with an app) and `frostline up`. Every launch.py line that keeps
something off in test runs (`not args.xct` / `not xct`) must name its reason with `# route-exception: NAME`, NAME listed in
TEST_ROUTE_EXCEPTIONS; the gates route parity lifts use app_route (TEST_ROUTE_PARITY_GATES). Host-only; nothing is launched."""
import importlib.util
import re
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE.parent / 'launch.py'
spec = importlib.util.spec_from_file_location('launch_under_test_route', SRC)
launch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launch)


class RouteParity(unittest.TestCase):
    def test_every_test_only_gate_is_listed(self):
        bad = []
        for n, line in enumerate(SRC.read_text().splitlines(), 1):
            code = line.split('#', 1)[0]
            if not re.search(r'\bnot (args\.)?xct\b', code):
                continue
            m = re.search(r'# route-exception: ([a-z_]+)', line)
            if not m or m.group(1) not in launch.TEST_ROUTE_EXCEPTIONS:
                bad.append('launch.py:%d %s' % (n, line.strip()[:120]))
        self.assertEqual(bad, [], 'a job or flag kept off in test runs needs `# route-exception: NAME` (TEST_ROUTE_EXCEPTIONS) '
                                  'or app_route (route parity)')

    def test_parity_gates_use_app_route(self):
        self.assertGreaterEqual(SRC.read_text().count(' app_route and '), len(launch.TEST_ROUTE_PARITY_GATES))

    def test_decision(self):
        for name, mode, tokens, want in [('app launch', None, set(), True), ('hosted, default (on since t149)', 'hosted', set(), True), ('ui, default', 'ui', set(), True),
                                         ('hosted, notestparity', 'hosted', {'notestparity'}, False), ('logic, default', 'logic', set(), False),
                                         ('hosted, testparity', 'hosted', {'testparity'}, True),
                                         ('ui, testparity', 'ui', {'testparity'}, True),
                                         ('logic, testparity', 'logic', {'testparity'}, False),
                                         ('both tokens: off wins', 'hosted', {'testparity', 'notestparity'}, False)]:
            with self.subTest(name):
                self.assertIs(launch.test_route_parity(mode, tokens), want)


if __name__ == '__main__':
    unittest.main()
