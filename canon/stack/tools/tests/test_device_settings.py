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
            or (isinstance(n, ast.FunctionDef) and n.name == 'seed_device_preferences')]
    ns = {'Path': Path, 'plistlib': plistlib}
    exec(compile(ast.Module(body=keep, type_ignores=[]), str(RUN_PY), 'exec'), ns)
    return ns


class DeviceSettings(unittest.TestCase):
    def test_up_flag_forms(self):
        p = F.parser()
        a = p.parse_args(['up', 'X.app', '--reduce-motion', '--autocorrect', 'off', '--prediction', 'off', '--non-blinking-cursor'])
        self.assertEqual((a.reduce_motion, a.autocorrect, a.prediction, a.non_blinking_cursor), ('on', 'off', 'off', 'on'))
        a = p.parse_args(['up', 'X.app'])
        self.assertEqual([getattr(a, d) for _, d in F.DEVICE_SETTING_FLAGS], [None] * 4)

    def test_test_flags(self):
        a = F.parser().parse_args(['test', 'X.app', '--reduce-motion', 'off', '--prediction', 'off'])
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


if __name__ == '__main__':
    unittest.main()
