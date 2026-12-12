"""Maestro's device buttons in `frostline test flow`: pressKey Home, Lock and Power send the app to the background through the
Go core's `device home` (never the keyboard's Home key), the steps after it are refused until launchApp or openLink brings the
app back, and the volume buttons, which a simulator does not have, are refused when the flow is read."""

import collections
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-buttons-"))
sys.argv = ["frostline"]
import frostline_core as F  # noqa: E402

APP = "dev.example.app"


def parse(arg: str) -> dict:
    path = Path("flow.yaml")
    return F.flow_parse(
        [{"pressKey": arg}],
        path,
        [path],
        {},
        {"commands": collections.Counter()},
        {"appId": APP},
    )[0]


class Buttons(unittest.TestCase):
    def setUp(self) -> None:
        self.scenes = []
        self.keys = []
        session = {"id": "s", "state": "running"}
        for name, value in (
            ("flow_scene", self.scenes.append),
            ("send_plan", lambda *a, **k: self.keys.append(a)),
            ("flow_settle", lambda *a, **k: None),
            ("read_session", lambda: session),
            ("supervisor_alive", lambda s: True),
            ("live_session", lambda: session),
            ("app_pid", lambda s: 42),
            ("flow_launch_options", lambda *a: None),
            ("cmd_relaunch", lambda a: {"relaunch_s": 1.0, "generation": 2}),
        ):
            patcher = mock.patch.object(F, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.state = {"session": session}

    def step(self, cmd: str, arg: object) -> dict:
        return F.flow_step(
            self.state["session"], {"cmd": cmd, "arg": arg}, Path("/tmp"), self.state
        )

    def test_home_lock_and_power_send_the_app_to_the_background_not_a_key(self) -> None:
        for key in ("Home", "Lock", "Power", "home"):
            with self.subTest(key=key):
                self.scenes.clear()
                self.assertEqual(
                    self.step("pressKey", key), {"key": key.lower(), "background": True}
                )
                self.assertEqual(self.scenes, ["home"])
                self.assertEqual(self.keys, [])
                self.state.pop("background")

    def test_the_steps_after_it_wait_for_launch_app_or_open_link(self) -> None:
        self.step("pressKey", "Home")
        with self.assertRaisesRegex(
            F.StepFailed, "in the background after pressKey Home"
        ):
            self.step("tapOn", "General")
        self.assertEqual(
            self.step("launchApp", {"stopApp": False}),
            {"relaunched": False, "foreground": True},
        )
        self.assertEqual(self.scenes, ["home", "foreground"])
        self.assertNotIn("background", self.state)

    def test_a_relaunch_brings_it_back_without_a_scene_request(self) -> None:
        self.step("pressKey", "Lock")
        self.assertEqual(self.step("launchApp", {})["relaunched"], "native")
        self.assertEqual(self.scenes, ["home"])
        self.assertNotIn("background", self.state)

    def test_open_link_brings_it_back_first(self) -> None:
        self.step("pressKey", "Power")
        with (
            mock.patch.object(F, "registered_url_schemes", return_value={"app"}),
            mock.patch.object(F, "deliver_url", return_value="app"),
        ):
            self.step("openLink", {"link": "app://x"})
        self.assertEqual(self.scenes, ["home", "foreground"])

    def test_the_keyboard_keys_still_go_to_the_field(self) -> None:
        self.step("pressKey", "Enter")
        self.assertEqual(self.scenes, [])
        self.assertEqual(len(self.keys), 1)


class Parse(unittest.TestCase):
    def test_volume_buttons_are_refused_with_the_reason(self) -> None:
        for key in ("Volume Up", "Volume Down"):
            with (
                self.subTest(key=key),
                self.assertRaisesRegex(
                    F.FlowSpecError, "a simulator has no volume buttons"
                ),
            ):
                parse(key)

    def test_the_buttons_and_keys_are_read(self) -> None:
        for key in ("Home", "Lock", "Power", "Enter", "Left"):
            with self.subTest(key=key):
                parse(key)


class Scene(unittest.TestCase):
    def run_scene(self, stdout: str, code: int = 0) -> mock._Call:
        done = subprocess.CompletedProcess([], code, stdout=stdout, stderr="")
        with (
            mock.patch.object(F, "INSTALLED", True),
            mock.patch.object(F.subprocess, "run", return_value=done) as run,
        ):
            F.flow_scene("home")
        return run.call_args

    def test_it_asks_the_installed_core_for_the_verb(self) -> None:
        call = self.run_scene(json.dumps({"ok": True, "background": True}) + "\n")
        self.assertEqual(call.args[0][0], F.KIT_FRONT)
        self.assertEqual(call.args[0][-2:], ["device", "home"])

    def test_a_refusal_fails_the_step_with_its_answer(self) -> None:
        with self.assertRaisesRegex(F.StepFailed, "device home failed: .*not up yet"):
            self.run_scene(json.dumps({"ok": False, "message": "not up yet"}), code=1)


if __name__ == "__main__":
    unittest.main()
