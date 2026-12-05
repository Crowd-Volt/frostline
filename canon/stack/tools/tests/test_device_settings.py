"""lab 2 C188 (t155): device settings. `frostline up` / `frostline test` --reduce-motion, --non-blinking-cursor, --autocorrect,
--prediction [on|off] become launch tokens set.<name>.<on|off>, launch.py passes run.py --device-setting name=on|off, and run.py
seeds one preference key each (DEVICE_SETTINGS) in the device user's and the managed preference file, kept for later launches.
Run: python3 canon/ci/pr_check.py --suite canon/stack/tools --only test_device_settings"""
import ast
import os
import plistlib
import re
import sys
import tempfile
import unittest
from pathlib import Path

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-devset-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402

LAUNCH = (HERE.parent / 'runner/launch.py').read_text()
RUN_PY = HERE.parents[2] / 'runtime/demoapp-launch/run.py'


def _run_py_defs():
    """DEVICE_SETTINGS and seed_device_preferences from run.py's source (run.py itself needs the lab runtime to import)."""
    tree = ast.parse(RUN_PY.read_text())
    keep = [n for n in tree.body if (isinstance(n, ast.Assign) and any(getattr(t, 'id', '') == 'DEVICE_SETTINGS' for t in n.targets))
            or (isinstance(n, ast.FunctionDef) and n.name in ('seed_device_preferences', 'accessibility_on'))]
    ns = {'Path': Path, 'plistlib': plistlib}
    exec(compile(ast.Module(body=keep, type_ignores=[]), str(RUN_PY), 'exec'), ns)
    return ns


class DeviceSettings(unittest.TestCase):
    def test_up_flag_forms(self):
        p = F.parser()
        # SURFACE-V2 census: `up` no longer takes the device-setting flags (test xctest keeps them)
        with self.assertRaises(SystemExit):
            p.parse_args(['up', 'X.app', '--reduce-motion'])
        a = p.parse_args(['up', 'X.app'])
        self.assertEqual([getattr(a, d, None) for _, d in F.DEVICE_SETTING_FLAGS], [None] * 4)

    def test_test_flags(self):
        a = F.parser().parse_args(['test', 'xctest', 'X.app', '--reduce-motion', 'off', '--prediction', 'off'])
        self.assertEqual((a.reduce_motion, a.prediction, a.autocorrect), ('off', 'off', None))

    def test_tokens_match_launch_and_run_py(self):
        token = re.search(r"DEVICE_SETTING_TOKEN = r'(.+)'", LAUNCH).group(1)
        names = set(_run_py_defs()['DEVICE_SETTINGS'])
        self.assertEqual({n for n, _ in F.DEVICE_SETTING_FLAGS}, names)
        for n in names:
            for v in ('on', 'off'):
                self.assertTrue(re.fullmatch(token, 'set.%s.%s' % (n, v)))
        self.assertIsNone(re.fullmatch(token, 'set.reducemotion.maybe'))
        self.assertIn("flags += ['--device-setting', '%s=%s' % tuple(t.split('.')[1:])]", LAUNCH)

    def test_seed_keeps_other_keys_and_starts_from_saved_copy(self):
        ns = _run_py_defs()
        with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as t:
            prefix, store = Path(t) / 'p', Path(t) / 'store'
            saved = store / 'home/Library/Preferences/com.apple.keyboard.preferences.plist'
            saved.parent.mkdir(parents=True)
            saved.write_bytes(plistlib.dumps({'KeyboardPrediction': False, 'DidShowContinuousPathIntroduction': True}))
            paths, now = ns['seed_device_preferences'](prefix, 'com.apple.keyboard.preferences', {'KeyboardAutocorrection': False}, store)
            self.assertEqual(now, {'KeyboardPrediction': False, 'DidShowContinuousPathIntroduction': True, 'KeyboardAutocorrection': False})
            self.assertEqual(plistlib.loads(paths[1].read_bytes()), {'KeyboardAutocorrection': False})
            self.assertTrue(str(paths[1]).endswith('Library/Managed Preferences/mobile/com.apple.keyboard.preferences.plist'))

    def test_no_flag_keeps_saved_value_over_a_fresh_seed_file(self):
        # MEASURED on lab 2 before the fix: the keyboard intro seed wrote a fresh file and a saved "autocorrect off" was lost
        ns = _run_py_defs()
        with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as t:
            prefix, store = Path(t) / 'p', Path(t) / 'store'
            saved = store / 'home/Library/Preferences/com.apple.keyboard.preferences.plist'
            saved.parent.mkdir(parents=True)
            saved.write_bytes(plistlib.dumps({'KeyboardAutocorrection': False, 'DidShowContinuousPathIntroduction': True}))
            fresh = prefix / 'Users/runner/Library/Preferences/com.apple.keyboard.preferences.plist'
            fresh.parent.mkdir(parents=True)
            fresh.write_bytes(plistlib.dumps({'DidShowContinuousPathIntroduction': True}))
            paths, now = ns['seed_device_preferences'](prefix, 'com.apple.keyboard.preferences', {}, store)
            self.assertEqual(plistlib.loads(fresh.read_bytes())['KeyboardAutocorrection'], False)
            self.assertFalse(paths[1].exists())   # no flag: no managed file

    def test_no_flag_nothing_saved_leaves_domain_alone(self):
        ns = _run_py_defs()
        with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as t:
            paths, now = ns['seed_device_preferences'](Path(t) / 'p', 'com.apple.keyboard.preferences', {}, Path(t) / 'store')
            self.assertEqual(now, {})
            self.assertFalse(paths[0].exists() or paths[1].exists())


class AccessibilitySeed(unittest.TestCase):
    """fix-keep-read8: a device's first launch seeds accessibility on as its later launches already had it (the first tree read
    saved it in the device's preferences), so the AccessibilityBundles load at launch, never inside the first screen read."""

    @staticmethod
    def args(**on: bool) -> object:
        flags = ('ax_systemwide_server', 'no_lazy_accessibility_runtime', 'lazy_accessibility_switch_only', 'accessibility_runtime')
        return type('Args', (), {f: on.get(f, False) for f in flags})()

    def test_the_default_and_axrt_seed_it_on(self) -> None:
        on = _run_py_defs()['accessibility_on']
        self.assertTrue(on(self.args(), {}))
        self.assertTrue(on(self.args(accessibility_runtime=True), {}))

    def test_axswitch_and_noaxlazy_leave_it(self) -> None:
        on = _run_py_defs()['accessibility_on']
        self.assertFalse(on(self.args(lazy_accessibility_switch_only=True), {}))
        self.assertFalse(on(self.args(no_lazy_accessibility_runtime=True), {}))

    def test_axrt_wins_over_axswitch_and_noaxlazy_as_in_the_env_chain(self) -> None:
        on = _run_py_defs()['accessibility_on']
        self.assertTrue(on(self.args(accessibility_runtime=True, no_lazy_accessibility_runtime=True), {}))
        self.assertTrue(on(self.args(accessibility_runtime=True, lazy_accessibility_switch_only=True), {}))

    def test_the_veto_holds_in_every_mode(self) -> None:
        on = _run_py_defs()['accessibility_on']
        for args in (self.args(), self.args(accessibility_runtime=True), self.args(ax_systemwide_server=True)):
            self.assertFalse(on(args, {'FROSTLINE_UITEST_AX_SEED': '0'}))

    def test_a_ui_test_run_seeds_it_unless_told_not_to(self) -> None:
        on = _run_py_defs()['accessibility_on']
        self.assertTrue(on(self.args(ax_systemwide_server=True, no_lazy_accessibility_runtime=True), {}))
        self.assertFalse(on(self.args(ax_systemwide_server=True, no_lazy_accessibility_runtime=True), {'FROSTLINE_UITEST_AX_SEED': '0'}))


if __name__ == '__main__':
    unittest.main()
