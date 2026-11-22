"""lab 4 t91: an Xcode 27.2 UI-test target (IsUITestBundle + IsXCTRunnerHostedTestBundle, no IsAppHostedTestBundle) is hosted."""
from _scratch import scratch_dir
import os, plistlib, sys, tempfile, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault('FROSTLINE_HOME', str(Path(__file__).resolve().parents[2]))   # alone, as in a suite: frostline_test needs a kit to import
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='l4t91-'))
import frostline_test as ft   # noqa: E402

XCODE272_UI = {'BlueprintName': 'ParityHarness', 'IsUITestBundle': True, 'IsXCTRunnerHostedTestBundle': True,
               'TestBundlePath': '__TESTHOST__/PlugIns/ParityHarness.xctest',
               'TestHostPath': '__TESTROOT__/Debug-iphonesimulator/ParityHarness-Runner.app',
               'UITargetAppPath': '__TESTROOT__/Debug-iphonesimulator/ParityProbe.app'}


class Hosted(unittest.TestCase):
    def test_xcode272_ui_target_is_hosted(self):
        self.assertTrue(ft._hosted(XCODE272_UI))

    def test_app_hosted_and_logic(self):
        self.assertTrue(ft._hosted({'IsAppHostedTestBundle': True}))
        self.assertFalse(ft._hosted({'BlueprintName': 'Logic', 'TestBundlePath': '__TESTROOT__/Debug-iphonesimulator/L.xctest'}))

    def test_targets_reports_hosted(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / 'x.xctestrun'
            p.write_bytes(plistlib.dumps({'ParityHarness': XCODE272_UI}))
            self.assertEqual(ft.targets(p)[0]['hosted'], True)


if __name__ == '__main__':
    unittest.main()
