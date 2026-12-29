"""lab 3 v152: the system demand jobs (geod, FileProvider, searchd, wcd, nanoregistryd, CoreAuthentication) are hosted for a UI
test's app under test too, as for an app launch; unit-test runs (no app under test) keep the old rule; nouisysd turns it off for
UI tests, nosysd for everything. Under XCUITest a MapKit app asked for com.apple.geod 1000+ times, got 124, and never drew a
tile (Toga on the board's route, MEASURED lab 3 v152). Host-only; nothing is launched.
Run: python3 -m unittest canon/stack/runner/tests/test_uitest_system_jobs.py"""
import importlib.util
import re
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = (HERE.parent / 'launch.py').read_text()
spec = importlib.util.spec_from_file_location('launch_under_test', HERE.parent / 'launch.py')
launch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launch)


def rule():
    """the two lines that decide, as a function of (xct, tokens, flags) -> jobs added"""
    m = re.search(r"^    ui_sysd = (.+)\n    if (.+):\n        for j in system_demand_jobs\(tokens, runtime\):", SRC, re.M)
    assert m, 'launch.py has no ui_sysd rule before the loop over the system demand jobs'

    def decide(xct, tokens, base_layer=True):
        class A:
            pass
        args = A(); args.xct = '/x/xct.json' if xct is not None else None
        flags = ['--runtime-base-layer'] if base_layer else []
        ns = {'xct': xct, 'tokens': set(tokens), 'args': args, 'flags': flags}
        ns['ui_sysd'] = eval(m.group(1), {}, ns)
        return eval(m.group(2), {}, ns)
    return decide


class UITestSystemJobs(unittest.TestCase):
    TABLE = [
        # name, xct config (None = app launch), tokens, hosted
        ('app launch', None, set(), True),
        ('app launch, nosysd', None, {'nosysd'}, False),
        ('UI test with an app under test', {'mode': 'ui', 'ui_target': {'path': '/apps/T.app'}}, set(), True),
        ('UI test, nouisysd', {'mode': 'ui', 'ui_target': {'path': '/apps/T.app'}}, {'nouisysd'}, False),
        ('UI test, nosysd', {'mode': 'ui', 'ui_target': {'path': '/apps/T.app'}}, {'nosysd'}, False),
        ('hosted unit test (no app under test)', {'mode': 'hosted'}, set(), False),
        ('logic test', {'mode': 'logic'}, set(), False),
    ]

    def test_table(self):
        decide = rule()
        for name, xct, tokens, want in self.TABLE:
            with self.subTest(name):
                self.assertEqual(bool(decide(xct, tokens)), want)

    def test_an_app_of_ios_27_asks_usernotificationsd(self):
        """MEASURED on iOS 27.2 without that job: requestAuthorization answered no with NSCocoaErrorDomain 4099, and nobody was asked."""
        daemon = 'com.apple.usernotificationsd'
        for runtime, there in ((None, False), ('ios-26.5-23F77-arm64', False), ('ios-27.2-24B8117-arm64', True), ('ios-28.0-25A123-arm64', True)):
            with self.subTest(runtime):
                jobs = launch.system_demand_jobs(set(), runtime)
                self.assertEqual(jobs, launch.SYSTEM_DEMAND_JOBS + ((daemon,) if there else ()))
        self.assertEqual(set(launch.SYSTEM_DEMAND_JOBS) - set(launch.system_demand_jobs({'noliveact'}, None)), {'com.apple.liveactivitiesd', 'com.apple.chronod'})

    def test_needs_the_runtime_base_layer(self):
        self.assertFalse(rule()({'mode': 'ui', 'ui_target': {'path': '/apps/T.app'}}, set(), base_layer=False))

    def test_nouisysd_is_an_accepted_token_and_geod_is_a_system_job(self):
        self.assertIn('nouisysd', launch.ACCEPTED_TOKENS)
        self.assertIn('com.apple.geod', launch.SYSTEM_DEMAND_JOBS)
        self.assertIn('com.apple.medialibraryd', launch.SYSTEM_DEMAND_JOBS)  # Settings > About on the services route
        self.assertIn('com.apple.assetsd', launch.SYSTEM_DEMAND_JOBS)  # PhotoKit: PHPhotosErrorDomain 3301 without it
        self.assertIn('com.apple.contactsd', launch.SYSTEM_DEMAND_JOBS)  # Contacts: CNErrorDomain 1 without it


if __name__ == '__main__':
    unittest.main()
