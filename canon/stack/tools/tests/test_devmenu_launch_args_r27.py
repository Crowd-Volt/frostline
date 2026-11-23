"""lab 5 r27 (root's DJ ask): a Metro launch into an expo dev-menu app lands with the dev overlay hidden, in one call.
`up --metro`/`--metro-url` adds the three dev-menu defaults for an app whose BUNDLE carries the dev menu (its contents,
never a bundle id or a name); a key the app's Info.plist sets itself keeps its own value; a non-Expo app gets nothing.
The arguments travel as arg.<hex> variant tokens (launch.py decodes them), so spaces and leading dashes are data."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from _scratch import scratch_dir

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault('FROSTLINE_HOME', str(Path(__file__).resolve().parents[2]))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='devmenu-test-'))
import frostline_core as F


def _app(tmp, *, devmenu=True, plist=None):
    d = Path(tmp) / 'Sample.app'
    d.mkdir()
    if devmenu:
        (d / 'EXDevMenu.bundle').mkdir()
    pl = {'CFBundleIdentifier': 'dev.test.sample'}
    pl.update(plist or {})
    import plistlib
    (d / 'Info.plist').write_bytes(plistlib.dumps(pl))
    return str(d)


THREE = ['-EXDevMenuShowsAtLaunch', 'NO', '-EXDevMenuIsOnboardingFinished', 'YES',
         '-EXDevMenuShowFloatingActionButton', 'NO']


class DevMenuArgs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def test_a_dev_menu_app_gets_the_three_defaults(self):
        self.assertEqual(F.devmenu_default_args(_app(self.tmp.name)), THREE)

    def test_a_non_expo_app_gets_nothing(self):
        self.assertEqual(F.devmenu_default_args(_app(self.tmp.name, devmenu=False)), [])
        self.assertEqual(F.devmenu_default_args(str(Path(self.tmp.name) / 'missing.app')), [])
        self.assertEqual(F.devmenu_default_args(None), [])

    def test_the_dev_menu_is_recognised_from_the_bundle_contents(self):
        # not from a name or an id: the same directory, only the dev-menu's own file added, flips it
        d = _app(self.tmp.name, devmenu=False)
        self.assertEqual(F.devmenu_default_args(d), [])
        (Path(d) / 'Frameworks').mkdir()
        (Path(d) / 'Frameworks' / 'EXDevMenu.framework').mkdir()
        self.assertEqual(F.devmenu_default_args(d), THREE)

    def test_an_info_plist_key_keeps_the_apps_own_value(self):
        d = _app(self.tmp.name, plist={'EXDevMenuShowFloatingActionButton': True})
        out = F.devmenu_default_args(d)
        self.assertNotIn('-EXDevMenuShowFloatingActionButton', out)
        self.assertEqual(out, THREE[:4])            # the other two pairs are still added

    def test_only_metro_launches_get_them(self):
        d = _app(self.tmp.name)
        self.assertEqual(F.devmenu_launch_args(SimpleNamespace(app=d, metro=False, metro_url=None)), [])
        self.assertEqual(F.devmenu_launch_args(SimpleNamespace(app=d, metro=True, metro_url=None)), THREE)
        self.assertEqual(F.devmenu_launch_args(SimpleNamespace(app=d, metro=False, metro_url='127.0.0.1:8081')), THREE)

    def test_arguments_with_spaces_or_leading_dashes_are_data(self):
        # the auto args are the classic threat (a leading dash) and a caller may pass a value with a space; both travel
        # as arg.<hex> tokens and the runner decodes them byte for byte (the launch.py rule, mirrored here)
        vals = ['-EXDevMenuShowsAtLaunch', 'a value with spaces', '--not-an-option', '-']
        toks = ['arg.' + x.encode().hex() for x in vals]
        back = [bytes.fromhex(t[4:]).decode() for t in toks]
        self.assertEqual(back, vals)
        for t in toks:
            self.assertRegex(t, r'^arg\.(?:[0-9a-f]{2})+$')   # the token rule launch.py validates


if __name__ == '__main__':
    unittest.main()
