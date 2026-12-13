"""lab 2 C188 (t155): device settings. `frostline up` / `frostline test` --reduce-motion, --non-blinking-cursor, --autocorrect,
--prediction [on|off] become launch tokens set.<name>.<on|off>, launch.py passes run.py --device-setting name=on|off, and run.py
seeds one preference key each (DEVICE_SETTINGS) in the device user's and the managed preference file, kept for later launches.
Run: python3 canon/ci/pr_check.py --suite canon/stack/tools --only test_device_settings"""
import ast
import contextlib
import errno
import hashlib
import os
import plistlib
import re
import secrets
import stat
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))   # _scratch, also when run from the repo root
from _scratch import scratch_dir  # noqa: E402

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
            or (isinstance(n, ast.Assign) and any(getattr(t, 'id', '') in ('_GDIR', 'SEED_PLIST_MAX') for t in n.targets))
            or (isinstance(n, ast.FunctionDef) and n.name in ('seed_device_preferences', 'accessibility_seed', 'guest_root', 'guest_dir',
                                                               'guest_parent', '_guest_temp', 'guest_write', 'guest_open', 'guest_read',
                                                               'guest_lstat', 'seed_plist_read'))]   # SEC-H2: the seed writes by folder fd
    ns = {'Path': Path, 'plistlib': plistlib, 'os': os, 'errno': errno, 'stat': stat, 'secrets': secrets, 'hashlib': hashlib,
          'contextlib': contextlib, 'contextmanager': contextlib.contextmanager}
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

    def test_no_flag_no_device_file_still_carries_the_saved_copy(self) -> None:
        # REV-2231 re-read: a `relaunch --clear-state` has no device file; the saved "autocorrect off" must still be written
        ns = _run_py_defs()
        with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as t:
            prefix, store = Path(t) / 'p', Path(t) / 'store'
            saved = store / 'home/Library/Preferences/com.apple.keyboard.preferences.plist'
            saved.parent.mkdir(parents=True)
            saved.write_bytes(plistlib.dumps({'KeyboardAutocorrection': False}))
            paths, now = ns['seed_device_preferences'](prefix, 'com.apple.keyboard.preferences', {}, store)
            self.assertEqual(plistlib.loads(paths[0].read_bytes()), {'KeyboardAutocorrection': False})
            self.assertFalse(paths[1].exists())

    def test_no_flag_nothing_saved_leaves_domain_alone(self):
        ns = _run_py_defs()
        with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as t:
            paths, now = ns['seed_device_preferences'](Path(t) / 'p', 'com.apple.keyboard.preferences', {}, Path(t) / 'store')
            self.assertEqual(now, {})
            self.assertFalse(paths[0].exists() or paths[1].exists())


class AccessibilitySeed(unittest.TestCase):
    """ax-launch-cost: the default mode writes the device's accessibility switch OFF at launch (a saved switch would load the
    AccessibilityBundles inside the launch, +1.5 s first_ui; the observer starts the AX runtime after the first frame); a UI
    test run and axrt write it on; noaxlazy writes nothing; FROSTLINE_UITEST_AX_SEED=0 writes nothing in every mode."""
    ON = {'ApplicationAccessibilityEnabled': True, 'AutomationEnabled': True}
    OFF = {'ApplicationAccessibilityEnabled': False, 'AutomationEnabled': False}

    @staticmethod
    def args(**on: bool) -> object:
        flags = ('ax_systemwide_server', 'no_lazy_accessibility_runtime', 'accessibility_runtime')
        return type('Args', (), {f: on.get(f, False) for f in flags})()

    def test_the_default_writes_it_off_and_axrt_on(self) -> None:
        seed = _run_py_defs()['accessibility_seed']
        self.assertEqual(seed(self.args(), {}), self.OFF)
        self.assertEqual(seed(self.args(accessibility_runtime=True), {}), self.ON)

    def test_noaxlazy_leaves_it(self) -> None:
        seed = _run_py_defs()['accessibility_seed']
        self.assertEqual(seed(self.args(no_lazy_accessibility_runtime=True), {}), {})

    def test_axrt_wins_over_noaxlazy_as_in_the_env_chain(self) -> None:
        seed = _run_py_defs()['accessibility_seed']
        self.assertEqual(seed(self.args(accessibility_runtime=True, no_lazy_accessibility_runtime=True), {}), self.ON)

    def test_the_veto_holds_in_every_mode(self) -> None:
        seed = _run_py_defs()['accessibility_seed']
        for args in (self.args(), self.args(accessibility_runtime=True), self.args(ax_systemwide_server=True)):
            self.assertEqual(seed(args, {'FROSTLINE_UITEST_AX_SEED': '0'}), {})

    def test_a_ui_test_run_seeds_it_unless_told_not_to(self) -> None:
        seed = _run_py_defs()['accessibility_seed']
        self.assertEqual(seed(self.args(ax_systemwide_server=True, no_lazy_accessibility_runtime=True), {}), self.ON)
        self.assertEqual(seed(self.args(ax_systemwide_server=True, no_lazy_accessibility_runtime=True), {'FROSTLINE_UITEST_AX_SEED': '0'}), {})


    def test_the_off_goes_to_the_user_file_only_and_leaves_the_managed_file(self) -> None:
        # REV-2231, MEASURED lab 5: a managed OFF outranks the app's own set, so the AX start's ON read back 0 at the first tree
        # read. The default OFF is written to the device user's file and the two keys leave the managed file (a saved ON too).
        ns = _run_py_defs()
        seed = dict({'KeyRepeatEnabled': False}, **ns['accessibility_seed'](self.args(), {}))
        with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as t:
            prefix = Path(t) / 'p'
            managed = prefix / 'Library/Managed Preferences/mobile/com.apple.Accessibility.plist'
            managed.parent.mkdir(parents=True)
            managed.write_bytes(plistlib.dumps(dict(self.ON, KeyRepeatEnabled=False, ReduceMotionEnabled=True)))   # #2184's file + a setting
            paths, now = ns['seed_device_preferences'](prefix, 'com.apple.Accessibility', seed, None,
                                                        user_only=[k for k, v in seed.items() if v is False and k in self.OFF])
            self.assertEqual(paths[1], managed)
            self.assertEqual(plistlib.loads(managed.read_bytes()), {'KeyRepeatEnabled': False, 'ReduceMotionEnabled': True})
            self.assertEqual({k: now[k] for k in self.OFF}, self.OFF)

    def test_an_on_seed_still_goes_to_both_files(self) -> None:
        ns = _run_py_defs()
        with tempfile.TemporaryDirectory(dir=os.environ.get('TMPDIR')) as t:
            paths, now = ns['seed_device_preferences'](Path(t) / 'p', 'com.apple.Accessibility', self.ON, None, user_only=[])
            self.assertEqual(plistlib.loads(paths[1].read_bytes()), self.ON)
            self.assertEqual(now, self.ON)

    def test_run_py_passes_the_off_keys_as_user_only(self) -> None:
        self.assertIn("user_only=[k for k, v in ax_ui.items() if v is False])", RUN_PY.read_text())

if __name__ == '__main__':
    unittest.main()
