"""A launch of a caller's folder copies the build the core filed for it, or nothing: another call may file its own build under the
same folder name before the copy (every Flutter app is a Runner.app).

Run: cd canon/stack/tools && python3 -m unittest tests.test_filed_build"""

import os
import plistlib
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from _scratch import scratch_dir

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-filed-"))
sys.argv = ["frostline"]
import frostline_core as F  # noqa: E402


def build_of(app: Path) -> str:
    """appstore.buildOf, in Go"""
    st = app.stat()
    return f"{st.st_ino:x}-{st.st_ctime_ns:x}"


class FiledBuild(unittest.TestCase):
    def setUp(self) -> None:
        self.state = Path(scratch_dir(self.addCleanup))
        self.registry = self.state / "apps"
        self.staged = self.state / "frostline-apps"
        self.registry.mkdir(mode=0o700)
        self.staged.mkdir()
        for name, value in {
            "CFG": SimpleNamespace(state=self.state),
            "APPS": self.staged,
            "DEVICE": "d1",
            "_verdict_helper": lambda: None,
        }.items():
            self.enterContext(patch.object(F, name, value))
        self.enterContext(patch.object(F.H, "FILED_BUILD", ""))

    def file(self, bundle_id: str) -> Path:
        """files a build as Runner, as the core does: a whole new folder by one rename"""
        new = self.state / f"new-{bundle_id}" / "Runner.app"
        new.mkdir(parents=True)
        plist = {"CFBundleIdentifier": bundle_id, "CFBundleExecutable": "Runner"}
        (new / "Info.plist").write_bytes(plistlib.dumps(plist))
        (new / "Runner").write_bytes(bundle_id.encode())
        app = self.registry / "Runner.app"
        if app.exists():
            os.rename(app, self.state / f"old-{bundle_id}")
        os.rename(new, app)
        return app

    def test_the_build_filed_for_the_launch_is_copied(self) -> None:
        app = self.file("com.example.mine")
        F.H.FILED_BUILD = build_of(app)
        self.assertEqual(F.stage_app(app)[2]["bundle_id"], "com.example.mine")
        self.assertEqual(F.stage_live(app)[2]["bundle_id"], "com.example.mine")

    def test_a_build_filed_over_it_is_refused_and_named(self) -> None:
        app = self.file("com.example.mine")
        F.H.FILED_BUILD = build_of(app)
        F.stage_live(app)
        slot = F.live_slot("com.example.mine")
        before = build_of(slot)
        self.file("com.example.other")
        copies = sorted(self.staged.iterdir())
        for stage in (F.stage_app, F.stage_live):
            with (
                self.subTest(stage=stage.__name__),
                self.assertRaises(F.Fail) as caught,
            ):
                stage(app)
            self.assertEqual(caught.exception.kind, "busy")
            self.assertEqual(caught.exception.extra["filed_now"], "com.example.other")
            self.assertIn("com.example.other", str(caught.exception))
            self.assertEqual(caught.exception.extra["next"], "the same command again")
        self.assertEqual(sorted(self.staged.iterdir()), copies)  # nothing was copied
        self.assertEqual(build_of(slot), before)  # a running app's slot is not touched
        self.assertFalse(F.live_slot("com.example.other").exists())

    def test_a_build_that_was_removed_is_refused(self) -> None:
        app = self.file("com.example.mine")
        F.H.FILED_BUILD = build_of(app)
        os.rename(app, self.state / "removed")
        for stage in (F.stage_app, F.stage_live):
            with (
                self.subTest(stage=stage.__name__),
                self.assertRaises(F.Fail) as caught,
            ):
                stage(app)
            self.assertEqual(caught.exception.extra["filed_now"], "none")

    def test_a_launch_by_name_takes_what_is_filed_last(self) -> None:
        self.file("com.example.mine")
        app = self.file("com.example.other")
        self.assertEqual(F.stage_app(app)[2]["bundle_id"], "com.example.other")


if __name__ == "__main__":
    unittest.main()
