"""`devicePosture` in `frostline test flow`: a phone that folds is folded through the Go core's `device posture`, the flow's next step sees
the screen that is lit then, and a word that is no posture is refused when the flow is read."""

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
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-posture-"))
sys.argv = ["frostline"]
import frostline_core as F  # noqa: E402


def parse(arg: object) -> dict:
    path = Path("flow.yaml")
    return F.flow_parse(
        [{"devicePosture": arg}],
        path,
        [path],
        {},
        {"commands": collections.Counter()},
        {"appId": "dev.example.app"},
    )[0]


class Parse(unittest.TestCase):
    def test_the_three_postures_and_the_movement(self) -> None:
        for arg in (
            "closed",
            "half",
            "open",
            {"state": "open", "motion": True},
            {"state": "half", "label": "book"},
        ):
            with self.subTest(arg=arg):
                self.assertEqual(parse(arg)["cmd"], "devicePosture")

    def test_another_word_is_refused_before_the_flow_runs(self) -> None:
        for arg in (
            "flat",
            None,
            {"motion": True},
            {"state": "open", "motion": "maybe"},
        ):
            with (
                self.subTest(arg=arg),
                self.assertRaisesRegex(F.FlowSpecError, "devicePosture"),
            ):
                parse(arg)


class Step(unittest.TestCase):
    def fold(self, arg: object, code: int, answer: dict) -> tuple[dict, list[str]]:
        asked: list[list[str]] = []

        def run(argv: list[str], **_: object) -> subprocess.CompletedProcess:
            asked.append(argv)
            return subprocess.CompletedProcess(
                argv, code, json.dumps(answer) + "\n", ""
            )

        session = {"id": "s", "state": "running"}
        with (
            mock.patch.object(F.subprocess, "run", run),
            mock.patch.object(F, "flow_settle") as settled,
        ):
            row = F.flow_step(
                session,
                {"cmd": "devicePosture", "arg": arg},
                Path("/tmp"),
                {"session": session},
            )
            settled.assert_called_once()
        return row, asked[0]

    def test_the_phone_is_folded_and_the_step_says_which_screen_is_lit(self) -> None:
        row, argv = self.fold("half", 0, {"ok": True, "screen": [951, 669]})
        self.assertEqual(row, {"posture": "half", "screen": [951, 669]})
        self.assertEqual(argv[-4:], ["device", "posture", "half", "--json"])
        _, argv = self.fold({"state": "open", "motion": True}, 0, {"ok": True})
        self.assertEqual(argv[-5:], ["device", "posture", "open", "--motion", "--json"])

    def test_a_phone_with_one_screen_fails_the_step_with_its_own_words(self) -> None:
        with self.assertRaisesRegex(F.StepFailed, "iphone-17 has one screen"):
            self.fold("half", 2, {"ok": False, "message": "iphone-17 has one screen."})

    def test_a_fold_without_an_answer_fails_the_step_and_not_the_flow(self) -> None:
        late = subprocess.TimeoutExpired(["frostline"], 60)
        with (
            mock.patch.object(F.subprocess, "run", side_effect=late),
            self.assertRaisesRegex(F.StepFailed, "no answer in 60 s"),
        ):
            F.flow_posture("half", motion=False)


if __name__ == "__main__":
    unittest.main()
