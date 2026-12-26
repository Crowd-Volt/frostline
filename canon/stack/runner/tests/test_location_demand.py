"""lab 2 t150: the C50 locationd prewarm stays on app launches (nopwloc = off) and is opt-in on test runs (pwloc). Host-only; nothing is
launched."""
import ast
import importlib.util
import plistlib
import re
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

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

    def jobs(self, usage, standby):
        """the jobs that run.py's own rule leaves a phone which starts with an app of these Info.plist keys"""
        loc = ['com.apple.locationd', 'com.apple.nanoregistryd', 'com.apple.systemstatusd']
        rule = next(n for n in ast.walk(ast.parse(RUN.read_text())) if isinstance(n, ast.If)
                    and ast.unparse(n.test) == 'any((j in args.launchd_demand_job for j in loc_jobs))')
        with tempfile.TemporaryDirectory() as app:
            (Path(app) / 'Info.plist').write_bytes(plistlib.dumps(dict.fromkeys(usage, 'words')))
            args = SimpleNamespace(launchd_demand_job=[*loc, 'com.apple.geod'], launchd_job=[*loc, 'com.apple.geod'], prebuilt_record=None, standby_claim=standby)
            said = {'args': args, 'app': app, 'record': {}, 'loc_jobs': tuple(loc), 'plistlib': plistlib, 'Path': Path}
            exec(compile(ast.Module(body=[rule], type_ignores=[]), 'run.py', 'exec'), said)
        self.assertEqual(args.launchd_job, args.launchd_demand_job)
        self.assertEqual(said['record']['location_services']['hosted'], loc[0] in args.launchd_job)
        return args.launchd_job

    def test_a_warm_phone_has_the_location_for_the_app_that_claims_it(self):
        """MEASURED on iOS 26.5: a warm phone starts with Settings, which declares no use of the location; an app that does claimed it and found
        no locationd, while the same app's own start had one."""
        self.assertEqual(self.jobs([], standby=False), ['com.apple.geod'])
        self.assertIn('com.apple.locationd', self.jobs(['NSLocationWhenInUseUsageDescription'], standby=False))
        self.assertIn('com.apple.locationd', self.jobs([], standby=True))


if __name__ == '__main__':
    unittest.main()
