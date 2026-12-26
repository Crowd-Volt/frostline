"""lab 4 L4-0189 (dogfood 4.34 #4): `frostline setup --derive --xctest-platform` takes Xcode.app (as the alpha docs say), its
Contents or Contents/Developer, the iPhoneSimulator.platform, or that platform's Developer folder; anything else is refused
with every place it looked at, and setup's hint table turns that into one line with the Xcode.app form.
Run: python3 -m unittest canon/stack/tools/tests/test_xctest_platform_forms.py"""
from _scratch import scratch_dir
import importlib.util
import plistlib
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('frostline_derive_xf', TOOLS / 'frostline_derive.py')
D = importlib.util.module_from_spec(spec)
sys.dont_write_bytecode = True
spec.loader.exec_module(D)

PLAT = 'Contents/Developer/Platforms/iPhoneSimulator.platform/Developer'


class PlatformForms(unittest.TestCase):
    def setUp(self):
        self.t = Path(scratch_dir(self.addCleanup))
        self.xcode = self.t / 'Xcode.app'
        self.dev = self.xcode / PLAT
        (self.dev / 'Library/Frameworks/XCTest.framework').mkdir(parents=True)
        (self.dev / 'Library/Frameworks/XCTest.framework/XCTest').write_bytes(b'x' * 64)

    def test_every_documented_form_resolves_to_the_platform_developer_dir(self):
        for p in (self.xcode, self.xcode / 'Contents', self.xcode / 'Contents/Developer',
                  self.xcode / 'Contents/Developer/Platforms/iPhoneSimulator.platform', self.dev):
            self.assertEqual(D.platform_developer(p), self.dev, p)

    def test_files_are_found_from_xcode_app(self):
        found = D.xctest_platform_files(str(self.xcode), {'entries': []})
        self.assertEqual(found['_root'], str(self.dev))
        self.assertEqual(len([k for k in found if k != '_root']), 1)

    def test_a_folder_the_service_user_cannot_read_names_the_copy(self) -> None:
        closed = str(self.t / 'My Xcode.app')
        with self.assertRaises(SystemExit) as e:   # a path that is not there is not readable either
            D.xctest_platform_files(closed, {'entries': []})
        self.assertIn(f"cp -r '{closed}' /var/tmp/", str(e.exception))

    def test_a_folder_without_the_platform_names_what_is_missing(self):
        empty = self.t / 'NotXcode.app'
        (empty / 'Contents/Developer').mkdir(parents=True)
        with self.assertRaises(SystemExit) as cm:
            D.platform_developer(empty, str(empty))
        msg = str(cm.exception)
        self.assertIn(str(empty / PLAT / 'Library/Frameworks'), msg)
        self.assertIn('Xcode.app (26.6 or later)', msg)
        self.assertTrue(msg[-600:].find('holds no iPhoneSimulator platform') >= 0)   # setup keeps the last 600 chars

    def test_the_xcode_release_is_read_from_dtxcode_not_the_framework_version(self) -> None:
        # XCTest.framework says 16.0 in every Xcode 26; a hosted macos-26 runner's Xcode 26.6 (17F113) was refused as "16.0"
        info = self.dev / 'Library/Frameworks/XCTest.framework/Info.plist'
        for dtxcode, release in (('2660', (26, 6)), ('2720', (27, 2)), ('2630', (26, 3))):
            info.write_bytes(plistlib.dumps({'CFBundleShortVersionString': '16.0', 'DTXcode': dtxcode, 'DTXcodeBuild': '17F109'}))
            self.assertEqual(D.xctest_version(self.dev), ('16.0', '17F109', release))
        self.assertGreaterEqual((26, 6), D.XCT_MIN)
        self.assertLess((26, 3), D.XCT_MIN)
        info.unlink()
        self.assertEqual(D.xctest_version(self.dev), (None, None, ()))

    def test_a_derive_refused_on_an_installed_box_names_the_installer_next(self) -> None:
        found = importlib.util.spec_from_file_location('frostline_setup_xf', TOOLS / 'frostline_setup.py')
        assert found is not None and found.loader is not None
        setup = importlib.util.module_from_spec(found)
        found.loader.exec_module(setup)
        _, why, nxt = setup.explain('derive failed: derive: this install keeps its launch inputs in the shared store, which only '
                                    'the installer writes: sudo bash /k/install/install.sh --yes --xctest-platform /x/Developer\n', '/c')
        self.assertIn('only the installer writes', why)
        self.assertEqual(nxt['next'], 'sudo bash /opt/frostline/install/install.sh --yes')
        self.assertIn('--xctest-platform', nxt['hint'])

    def test_no_hint_names_the_derive_command_an_installed_box_refuses(self) -> None:
        for name in ('frostline_setup.py', 'frostline_exec.py', 'frostline_test.py', 'frostline_cliux.py'):
            live = [line for line in (TOOLS / name).read_text().splitlines() if not line.lstrip().startswith('#')]
            self.assertEqual([line for line in live if 'setup --derive --xctest-platform' in line], [], name)

    def test_setup_hint_matches(self):
        src = (TOOLS / 'frostline_setup.py').read_text()
        self.assertIn("('holds no iPhoneSimulator platform'", src)
        self.assertLess(src.index("('holds no iPhoneSimulator platform'"), src.index("('needs ', 'Not enough free disk space.'"))


if __name__ == '__main__':
    unittest.main()
