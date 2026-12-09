import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_human as H
import frostline_client as C


class Archives(unittest.TestCase):

    def test_snapshot_budget_includes_serialized_headers(self):
        with tempfile.TemporaryDirectory() as directory:
            app = Path(directory) / 'App.app'
            app.mkdir()
            (app / 'Info.plist').write_bytes(b'fixture')
            with patch.object(H, 'APP_ARCHIVE_BYTES', 512):
                with self.assertRaisesRegex(OSError, 'serialized app input'):
                    C.snapshot_archive(app)


class PlistIngestionLimits(unittest.TestCase):
    def test_app_metadata_rejects_large_and_untyped_plists(self) -> None:
        import plistlib

        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "Input.app"
            bundle.mkdir()
            plist = bundle / "Info.plist"
            for value in (["array"], {"CFBundleExecutable": 42}, {"CFBundleSupportedPlatforms": [False]}):
                plist.write_bytes(plistlib.dumps(value))
                self.assertIsNone(H.app_info(bundle))
            plist.write_bytes(plistlib.dumps({"CFBundleName": "a" * H.APP_PLIST_BYTES}))
            self.assertGreater(plist.stat().st_size, H.APP_PLIST_BYTES)
            with patch.object(plistlib, "loads", side_effect=AssertionError("parser reached for oversize plist")):
                self.assertIsNone(H.app_info(bundle))
