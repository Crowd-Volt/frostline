"""lab 2 t174, t175: sharingd's post-UI prewarm (C73) follows the device profile: on in warm (the default), off in lean (it starts on
the first lookup of one of its names), kept by pwsharingd or FROSTLINE_PREWARM_SHARINGD=1. The C50 locationd prewarm is not part of
the profile: it stays on app launches in both. Host-only; nothing is launched."""
import ast
import importlib.util
import os
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
LAUNCH = HERE.parent / 'launch.py'
spec = importlib.util.spec_from_file_location('launch_under_test', LAUNCH)
launch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launch)
SHARE = {'sharingd'}


class SharingdPrewarm(unittest.TestCase):
    def test_warm_by_default_lean_on_demand(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertTrue(launch.sharingd_prewarm_requested(SHARE))
            self.assertTrue(launch.sharingd_prewarm_requested(SHARE | {'demand'}))
            self.assertFalse(launch.sharingd_prewarm_requested(SHARE | {'lean'}))
            self.assertFalse(launch.sharingd_prewarm_requested(SHARE | {'lean', 'demand'}))

    def test_lean_opt_back_in_by_token_or_environment(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertTrue(launch.sharingd_prewarm_requested(SHARE | {'lean', 'pwsharingd'}))
        with patch.dict(os.environ, {'FROSTLINE_PREWARM_SHARINGD': '1'}, clear=True):
            self.assertTrue(launch.sharingd_prewarm_requested(SHARE | {'lean'}))
        with patch.dict(os.environ, {'FROSTLINE_PREWARM_SHARINGD': '0'}, clear=True):
            self.assertFalse(launch.sharingd_prewarm_requested(SHARE), 'the environment can turn the warm default off')

    def test_nothing_to_warm_without_the_share_group_and_noprewarmui_wins(self):
        with patch.dict(os.environ, {'FROSTLINE_PREWARM_SHARINGD': '1'}, clear=True):
            self.assertFalse(launch.sharingd_prewarm_requested(set()))
            self.assertFalse(launch.sharingd_prewarm_requested({'pwsharingd'}))
            self.assertFalse(launch.sharingd_prewarm_requested(SHARE | {'pwsharingd', 'noprewarmui'}))
            self.assertFalse(launch.sharingd_prewarm_requested(SHARE | {'noprewarmui'}))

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


if __name__ == '__main__':
    unittest.main()
