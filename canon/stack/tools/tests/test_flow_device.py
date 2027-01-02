"""Maestro's steps that change the phone around the app, and those that type something made up: each is read before the flow runs, and each is
the `frostline` command that it stands for."""

import argparse
import collections
import json
import os
import random
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-flow-device-"))
sys.argv = ["frostline"]
import frostline_core as F  # noqa: E402
import frostline_flow_device as FD  # noqa: E402

APP = "dev.example.app"


def parse(step: object) -> dict:
    path = Path("flow.yaml")
    return F.flow_parse(
        [step],
        path,
        [path],
        {},
        {"commands": collections.Counter()},
        {"appId": APP},
    )[0]


class Read(unittest.TestCase):
    def test_every_form_that_maestro_takes(self) -> None:
        for step in (
            "hideKeyboard",
            {"hideKeyboard": {"optional": True}},
            {"setOrientation": "LANDSCAPE_LEFT"},
            {"setOrientation": {"orientation": "portrait", "label": "upright"}},
            {"setLocation": {"latitude": 52.5266, "longitude": "13.4155"}},
            {"setLocation": {"latitude": "${LAT}", "longitude": 1}},
            {"travel": {"points": ["0.0,0.0", "0.1, 0.0"], "speed": 7900}},
            {"setDarkMode": "enabled"},
            "toggleDarkMode",
            "assertDarkMode",
            "assertLightMode",
            {"setClipboard": "two words"},
            {"setPermissions": {"permissions": {"camera": "deny"}}},
            "inputRandomText",
            {"inputRandomNumber": {"length": 4}},
            "inputRandomEmail",
            "inputRandomPersonName",
            "inputRandomCityName",
            "inputRandomCountryName",
            "inputRandomColorName",
        ):
            with self.subTest(step=step):
                parse(step)

    def test_what_no_phone_can_do_is_refused_before_the_flow_runs(self) -> None:
        for step, why in (
            ({"setOrientation": "sideways"}, "LANDSCAPE_LEFT"),
            ("setOrientation", "needs an argument"),
            ({"setLocation": {"latitude": 91, "longitude": 0}}, "latitude"),
            ({"setLocation": {"latitude": 1}}, "needs longitude"),
            ({"travel": {"points": ["1,2"]}}, "2 to 100"),
            ({"travel": {"points": ["1,2", "3"]}}, "a point is"),
            ({"travel": {"points": ["1,2", "3,4"], "speed": 0}}, "above 0"),
            ({"setDarkMode": "sometimes"}, "enabled or disabled"),
            ({"setDarkMode": {"state": "enabled"}}, "state"),
            ({"setPermissions": {"permissions": {"camera": "maybe"}}}, "camera"),
            (
                {"setPermissions": {"appId": "dev.other", "permissions": {}}},
                "one app per session",
            ),
            ({"inputRandomText": {"length": "long"}}, "whole number"),
            ({"toggleDarkMode": "now"}, "no single value"),
        ):
            with (
                self.subTest(step=step),
                self.assertRaisesRegex(F.FlowSpecError, why),
            ):
                parse(step)


class Run(unittest.TestCase):
    def setUp(self) -> None:
        # below the state folder, as a phone's: what lies elsewhere is not read
        self.frames = F.R / "frames"
        self.frames.mkdir(parents=True, exist_ok=True)
        (self.frames / "appearance").unlink(missing_ok=True)
        self.session: dict = {"app": {"bundle_id": APP}}
        self.said: dict = {"ok": True}
        self.ran: list[list[str]] = []
        for name, stand_in in (
            ("frames", lambda _s: self.frames),
            ("flow_settle", lambda *_a, **_k: None),
            ("via_front", lambda _me, words: words),
        ):
            patch = mock.patch.object(F, name, stand_in)
            patch.start()
            self.addCleanup(patch.stop)

    def step(self, step: object, **state: object) -> dict:
        def run(argv: list[str], **_kw: object) -> subprocess.CompletedProcess:
            self.ran.append(argv)
            return subprocess.CompletedProcess(
                argv, 0 if self.said["ok"] else 1, json.dumps(self.said) + "\n", ""
            )

        self.state = {"session": self.session, **state}
        with mock.patch.object(F.subprocess, "run", run):
            return F._flow_step(self.session, parse(step), self.frames, self.state)

    def test_each_is_the_command_that_it_stands_for(self) -> None:
        for step, words in (
            ("hideKeyboard", "key dismiss --json"),
            (
                {"setOrientation": "LANDSCAPE_LEFT"},
                "device rotate landscape-left --json",
            ),
            ({"setOrientation": "upsideDown"}, "device rotate upside-down --json"),
            ({"setDarkMode": "enabled"}, "device appearance dark --json"),
            (
                {"setLocation": {"latitude": -33.8688, "longitude": 151.2093}},
                "device location set --json -- -33.8688,151.2093",
            ),
            (
                {"travel": {"points": ["-1,2", "-1.1, 2"]}},
                "device location --speed 4 route --json -- -1,2 -1.1,2",
            ),
            (
                {"setPermissions": {"permissions": {"camera": "deny"}}},
                f"device privacy revoke {APP} camera --json",
            ),
        ):
            with self.subTest(step=step):
                self.ran = []
                self.step(step)
                self.assertEqual([" ".join(argv) for argv in self.ran], [words])

    def test_a_refusal_fails_the_step_with_the_phones_words(self) -> None:
        self.said = {"ok": False, "message": "the keyboard is the app's own"}
        with self.assertRaisesRegex(F.StepFailed, "hideKeyboard.*the app's own"):
            self.step("hideKeyboard")

    def test_travel_goes_on_when_it_has_arrived(self) -> None:
        self.said = {"ok": True, "seconds": 7, "metres": 105}
        with mock.patch.object(F.time, "sleep") as slept:
            self.step({"travel": {"points": ["1,2", "1.001,2"], "speed": 15}})
        slept.assert_called_once_with(7.0)

    def test_dark_and_light(self) -> None:
        self.step("assertLightMode")
        with self.assertRaisesRegex(F.StepFailed, "the phone is light"):
            self.step("assertDarkMode")
        self.step("toggleDarkMode")
        (self.frames / "appearance").write_text("2\n")  # as the phone writes it
        self.step("assertDarkMode")
        with self.assertRaisesRegex(F.StepFailed, "the phone is dark"):
            self.step("assertLightMode")
        self.step("toggleDarkMode")
        self.assertEqual([argv[2] for argv in self.ran], ["dark", "light"])
        (self.frames / "appearance").unlink()
        self.session["variant"] = "uisdark"  # `up --appearance dark`
        self.step("assertDarkMode")

    def test_the_phone_is_changed_while_the_app_is_stopped(self) -> None:
        self.step({"setLocation": {"latitude": 1, "longitude": 2}}, stopped=True)
        with self.assertRaisesRegex(F.StepFailed, "stopped"):
            self.step("hideKeyboard", stopped=True)

    def test_the_clipboard_is_what_paste_text_types(self) -> None:
        self.step({"setClipboard": "two words"})
        self.assertEqual((self.state["copied"], self.ran), ("two words", []))

    def test_what_is_made_up_is_typed(self) -> None:
        typed = []

        def cmd_type(a: argparse.Namespace) -> dict:
            typed.append(a.text)
            return {"ok": True}

        with mock.patch.object(F, "cmd_type", cmd_type):
            said = self.step({"inputRandomNumber": {"length": 5}})
        self.assertEqual(typed, [said["text"]])
        self.assertRegex(typed[0], r"\A[1-9]\d{4}\Z")


class MadeUp(unittest.TestCase):
    def test_the_forms(self) -> None:
        for cmd, arg, form in (
            ("inputRandomText", {}, r"[a-z0-9]{8}"),
            ("inputRandomText", {"length": 0}, r"[a-z0-9]{8}"),
            ("inputRandomNumber", {"length": 1}, r"[1-9]"),
            ("inputRandomEmail", {}, r"[a-z]+\.[a-z]+\d{4}@example\.com"),
            ("inputRandomPersonName", {}, r"[A-Z][a-z]+ [A-Z][a-z]+"),
            ("inputRandomCityName", {}, r"[A-Z][a-z]+"),
            ("inputRandomCountryName", {}, r"[A-Z][a-z]+"),
            ("inputRandomColorName", {}, r"[a-z]+"),
        ):
            for seed in range(20):
                with self.subTest(cmd=cmd, seed=seed):
                    self.assertRegex(
                        FD.made_up(cmd, arg, random.Random(seed)), rf"\A{form}\Z"
                    )


if __name__ == "__main__":
    unittest.main()
