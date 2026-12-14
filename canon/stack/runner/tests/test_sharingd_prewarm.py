"""lab 2 t174, t175: sharingd's post-UI prewarm (C73) is opt-in in both device profiles (variant token pwsharingd); otherwise sharingd
starts on the first lookup of one of its names. The C50 locationd prewarm is not part of this: it stays on app launches in both
profiles. Host-only; nothing is launched."""
import ast
import importlib.util
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
LAUNCH = HERE.parent / 'launch.py'
spec = importlib.util.spec_from_file_location('launch_under_test', LAUNCH)
launch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launch)
SHARE = {'sharingd'}


class SharingdPrewarm(unittest.TestCase):
    def test_on_demand_in_both_profiles(self):
        for tokens in (SHARE, SHARE | {'demand'}, SHARE | {'lean'}, SHARE | {'lean', 'demand'}):
            self.assertFalse(launch.sharingd_prewarm_requested(tokens), tokens)

    def test_the_token_asks_for_the_early_start(self):
        self.assertTrue(launch.sharingd_prewarm_requested(SHARE | {'pwsharingd'}))
        self.assertTrue(launch.sharingd_prewarm_requested(SHARE | {'lean', 'pwsharingd'}))

    def test_nothing_to_warm_without_the_share_group_and_noprewarmui_wins(self):
        self.assertFalse(launch.sharingd_prewarm_requested({'pwsharingd'}))
        self.assertFalse(launch.sharingd_prewarm_requested(SHARE | {'pwsharingd', 'noprewarmui'}))

    def test_the_variant_token_is_accepted(self):
        for token in ('pwsharingd', 'lean'):
            self.assertIn(token, launch.ACCEPTED_TOKENS)

    def test_sharingd_at_ui_is_added_in_one_place_behind_the_predicate(self):
        tree = ast.parse(LAUNCH.read_text())
        found = [n for n in ast.walk(tree) if isinstance(n, ast.AugAssign) and isinstance(n.target, ast.Name)
                 and n.target.id == 'pw' and 'sharingd@ui' in ast.dump(n.value)]
        self.assertEqual(len(found), 1)
        value = found[0].value
        self.assertIsInstance(value, ast.IfExp)
        self.assertIn('sharingd_prewarm_requested', ast.dump(value.test))
        self.assertEqual(ast.literal_eval(value.orelse), [])
        self.assertEqual(LAUNCH.read_text().count("'sharingd@ui'"), 1)


class LocationStaysWarmInBothProfiles(unittest.TestCase):
    """Without sharingd's boot nothing else starts locationd, and a cold one fails a call made during launch (t174), so the C50
    prewarm is not tied to the profile: app launches prewarm unless nopwloc, test runs only with pwloc (t150)."""

    def test_the_flag_is_added_in_one_place_with_the_t150_condition(self):
        text = LAUNCH.read_text()
        self.assertEqual(text.count("'--location-prewarm'"), 1)
        self.assertIn("flags += ['--location-prewarm'] if ('pwloc' in tokens or (not args.xct and 'nopwloc' not in tokens)) else []", text)

    def test_no_profile_symbol_gates_it(self):
        text = LAUNCH.read_text()
        line = next(l for l in text.splitlines() if "'--location-prewarm'" in l)
        self.assertNotIn('lean', line)
        self.assertNotIn('device_profile', line)


class ShareGroupIcons(unittest.TestCase):
    """The share group brings the icon agent on the route without the services: without com.apple.iconservices every app icon
    in a share sheet's app row is a blank tile there (lab 5, .39), where the Mac sim draws it. Demand job only, never a prewarm."""

    def test_the_group_lists_the_icon_agent_and_file_coordination(self):
        self.assertIn('com.apple.iconservices.iconservicesagent', launch.SHARE_GROUP_JOBS)
        self.assertIn('com.apple.FileCoordination', launch.SHARE_GROUP_JOBS)

    def test_the_route_without_the_services_adds_the_group_in_the_sharegroup_block(self):
        text = LAUNCH.read_text()
        self.assertEqual(text.count('jobs = jobs + [j for j in SHARE_GROUP_JOBS if j not in jobs]'), 1)
        block = text[text.index('# route-exception: sharegroup'):]
        block = block[:block.index('\n    # ', 1)]
        self.assertIn('SHARE_GROUP_JOBS', block)

    def test_the_icon_agent_is_never_prewarmed(self):
        tree = ast.parse(LAUNCH.read_text())
        for n in ast.walk(tree):
            if isinstance(n, ast.AugAssign) and isinstance(n.target, ast.Name) and n.target.id == 'pw':
                self.assertNotIn('iconservices', ast.dump(n.value))


if __name__ == '__main__':
    unittest.main()
