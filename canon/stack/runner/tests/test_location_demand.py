"""lab 2 t150: the C50 locationd prewarm stays on app launches (nopwloc = off) and is opt-in on test runs (pwloc). Host-only; nothing is
launched."""
import importlib.util
import re
import unittest
from pathlib import Path
from _names import RUNNER_PY

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('launch_under_test', HERE.parent / 'launch.py')
launch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launch)
RUN = HERE.parents[3] / RUNNER_PY


class LocationOnDemand(unittest.TestCase):
    def test_pwloc_is_an_accepted_token(self):
        self.assertIn('pwloc', launch.ACCEPTED_TOKENS)
        self.assertIn('nopwloc', launch.ACCEPTED_TOKENS)

    def test_launch_prewarms_app_launches_and_tests_only_with_pwloc(self):
        src = (HERE.parent / 'launch.py').read_text()
        self.assertIn("flags += ['--location-prewarm'] if ('pwloc' in tokens or (not args.xct and 'nopwloc' not in tokens)) else []", src)

    def test_run_prewarms_locationd_only_when_asked(self):
        src = RUN.read_text()
        self.assertIn("ap.add_argument('--location-prewarm', action='store_true'", src)
        block = src[src.index("loc_label = 'com.apple.locationd'"):]
        guard = block[:block.index('location_usage = ')]
        self.assertIn("getattr(args, 'location_prewarm', False)", guard)
        # the only place run.py adds locationd to the prewarm list stays inside that guard
        self.assertEqual(len(re.findall(r"loc_pw = record\['launchd_jobs'\]\[loc_label\]\['tag'\] \+ '@0'", src)), 1)

    def test_no_simulated_location_unless_a_token_names_one(self):
        src = (HERE.parent / 'launch.py').read_text()
        self.assertIn("sim_location = locs[0][len('location.'):].replace('_', ',') if locs else None\n", src)
        self.assertNotIn('37.334922,-122.009033', src.split('sim_location = locs[0]')[1].split('\n')[0])
        self.assertIn("        if sim_location:\n            flags += ['--simulated-location', sim_location]\n", src)


if __name__ == '__main__':
    unittest.main()
