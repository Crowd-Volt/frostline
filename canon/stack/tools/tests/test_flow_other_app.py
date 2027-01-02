"""A flow runs one app. A launchApp of another one fails at its step, or warns there when it is optional, as with Maestro when the app is not on the
phone; a dry run says so before."""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-flow-other-"))
sys.argv = ["frostline"]
import frostline_core as F  # noqa: E402

WHY = "one app per session (dev.example.app)"


class OtherApp(unittest.TestCase):
    def play(self, steps: str, *extra: str) -> dict:
        folder = Path(scratch_dir(prefix="fl-flow-other-flow-")).resolve()
        flow = folder / "main.yaml"
        flow.write_text("appId: dev.example.app\n---\n" + steps)
        session = {"id": "s", "state": "ready", "run": str(folder)}
        session["app"] = {"bundle_id": "dev.example.app"}
        with (
            mock.patch.object(F, "read_session", return_value=session),
            mock.patch.object(F, "live_session", return_value=session),
            mock.patch.object(F, "supervisor_alive", return_value=True),
            mock.patch.object(F, "_launch_up", side_effect=AssertionError("started")),
        ):
            args = F.parser().parse_args(["test", "flow", str(flow), *extra])
            return F.cmd_flow(args)

    def test_an_optional_one_warns_and_the_flow_goes_on(self) -> None:
        for app in ("dev.other.app", "${OTHER}"):
            with self.subTest(app=app):
                said = self.play(
                    f"- launchApp: {{appId: '{app}', optional: true}}\n- assertTrue: true\n",
                    "-e",
                    "OTHER=dev.third.app",
                )
                self.assertTrue(said["ok"], said)
                first, second = said["steps"]
                self.assertEqual(
                    (first["status"], second["status"]), ("warned", "passed")
                )
                self.assertIn(WHY, first["detail"]["optional_failed"])

    def test_any_other_fails_at_its_step(self) -> None:
        with self.assertRaisesRegex(
            F.Fail,
            r"step 2 \(launchApp\) failed: launchApp appId dev.other.app: one app",
        ):
            self.play("- assertTrue: true\n- launchApp: {appId: dev.other.app}\n")

    def test_a_dry_run_says_so_before(self) -> None:
        flow = "- launchApp: {appId: dev.other.app}\n"
        said = self.play(flow, "--dry-run")
        self.assertIn(WHY, said["warning"])
        self.assertIn("main.yaml step 1", said["warning"])
        self.assertNotIn("warning", self.play("- launchApp\n", "--dry-run"))

    def test_to_stop_another_app_is_refused_as_before(self) -> None:
        for cmd in ("stopApp", "killApp", "clearState"):
            with (
                self.subTest(cmd=cmd),
                self.assertRaisesRegex(F.Fail, "one app per session"),
            ):
                self.play(f"- {cmd}: {{appId: dev.other.app, optional: true}}\n")


if __name__ == "__main__":
    unittest.main()
