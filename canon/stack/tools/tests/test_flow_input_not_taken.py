"""A flow step whose input nobody took fails, whatever kind of input it was. The app had no connection for its touches (it was
refused one at its start, 3 in 1,262 starts), the injector said "abort, nothing sent", and the step was told as passed: a test run
then blamed the next step, or nobody. Here every step sends to a phone that answers its inputs as the injector does."""

import json
import os
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from typing import Any, cast
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parents[1]))
from _scratch import run_folder_tmp, scratch_dir  # noqa: E402

os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-not-taken-"))
sys.argv = ["frostline"]
import frostline_core as F  # noqa: E402
from frostline_commands import input as commands  # noqa: E402

run_folder_tmp()

FIELD = {
    "c": [100, 300],
    "f": [50, 280, 100, 40],
    "label": "Count",
    "text": "Count",
    "id": "count",
    "cls": "UIButton",
    "vis": True,
}
# every step that sends input: its arguments. inputText goes through `type`, which has its own rows in test_input_no_window
STEPS: dict[str, list[Any]] = {
    "tapOn": [{"text": "Count"}, {"point": "50%,50%"}],
    "longPressOn": [{"text": "Count"}, {"point": "50%,50%"}],
    "doubleTapOn": [{"text": "Count"}],
    "eraseText": [3],
    "pressKey": ["Enter", "ctrl+left", {"key": "a", "hold": "20ms"}],
    "scroll": [None],
    "swipe": [
        {"direction": "UP"},
        {"start": "50%,70%", "end": "50%,30%"},
        {"direction": "LEFT", "from": {"text": "Count"}},
    ],
    "scrollUntilVisible": [{"element": {"text": "Not there"}, "timeout": 500}],
    "twoFingerRotate": [{"center": "50%,50%", "duration": 100}],
}
# no finger and no key of ours in them: they start, end or fold the phone, look, or wait
NO_INPUT = {
    "launchApp", "stopApp", "killApp", "openLink", "clearState", "clearKeychain", "devicePosture", "assertVisible", "assertNotVisible",
    "assertPixel", "assertTrue", "extendedWaitUntil", "waitForAnimationToEnd", "takeScreenshot", "assertScreenshot", "startRecording", "stopRecording",
    "copyTextFrom", "runFlow", "retry", "repeat", "assertDarkMode", "assertLightMode", "setDarkMode", "toggleDarkMode", "setClipboard",
    "setLocation", "travel", "setOrientation", "setPermissions", "hideKeyboard", "addMedia", "runScript",
    "evalScript",
}  # fmt: skip
ELSEWHERE = {
    "inputText",
    "pasteText",
    "back",
    *(f"inputRandom{kind}" for kind in F.FD.MADE_UP),
}  # `type` and `back`: below, and test_input_no_window


class NotTaken(unittest.TestCase):
    def setUp(self) -> None:
        self.frames = (
            Path(
                tempfile.mkdtemp(dir=scratch_dir(self.addCleanup, dir=run_folder_tmp()))
            )
            / "p"
            / "frames"
        )
        self.frames.mkdir(parents=True)
        self.s = {
            "id": f"not-taken-{id(self)}",
            "context": 7,
            "frames": str(self.frames),
        }
        F.STATE.mkdir(parents=True, exist_ok=True)
        quiet = {"quiet": True, "waited": 0}
        for name, value in {
            "frames": lambda _s: self.frames,
            "_raise_if_app_exited": lambda _s: None,
            "expire_rows": lambda _s: None,
            "context_id": lambda *_a, **_k: 7,
            "app_pid": lambda _s: 42,
            "read_session": lambda: self.s,
            "live_session": lambda *_a, **_k: self.s,
            "supervisor_alive": lambda _s: True,
            "flow_settle": lambda *_a, **_k: None,
            "_settle_after_flow_tap": lambda *_a: True,
            "_pay_pending_settle": lambda *_a: None,
            "_ready_to_tap": lambda *_a, **_k: quiet,
            "_app_cpu_wait": lambda _s: None,
            "flow_find": lambda _s, sel, *_a: (
                FIELD if sel.get("text") == "Count" or "point" in sel else None,
                [FIELD],
            ),
            "flow_pass": lambda *_a: ([], ""),
            "flow_uncovered": lambda _s, _arg, nd, nodes, *_a: (nd, nodes, None),
            "get_tree": lambda *_a, **_k: {"nodes": [FIELD]},
            "text_cmd": lambda *_a, **_k: {"status": "no-first-responder"},
            "screen_size": lambda *_a, **_k: (402, 874),
            "scene_orientation": lambda _s: 1,
            "session_time_scale": lambda _s=None: 1,
        }.items():
            fake = mock.patch.object(F, name, value)
            fake.start()
            self.addCleanup(fake.stop)
        hold = mock.patch.object(F.FRAME, "frame_step_hold", lambda *_a: None)
        hold.start()
        self.addCleanup(hold.stop)

    def phone(self, *answers: dict[str, Any]) -> None:
        """the phone's answer to each input it gets, in order (iohid_touch_injector.m write_plan_result)"""
        for old in self.frames.glob("frostline-*"):
            old.unlink()
        F.counter_set(self.s, "plan", 1)
        for n, answer in enumerate(answers, 1):
            (self.frames / f"frostline-plan-result-{n}.json").write_text(
                json.dumps({"plan": n, "errno": 0, **answer})
            )

    def sent(self) -> int:
        return len(list(self.frames.glob("frostline-input-plan-*.bin")))

    def step(self, cmd: str, arg: object) -> dict:
        return F.flow_step(
            self.s, {"cmd": cmd, "arg": arg}, Path("/tmp"), {"session": self.s}
        )

    def test_every_kind_of_step_fails_and_is_sent_twice_at_most(self) -> None:
        nothing = {"status": "abort", "errno": 57, "sent": 0}
        for cmd, args in STEPS.items():
            for arg in args:
                with self.subTest(cmd=cmd, arg=arg):
                    self.phone(*[nothing] * 6)
                    with self.assertRaisesRegex(F.Fail, "nothing took the input"):
                        self.step(cmd, arg)
                    self.assertEqual(self.sent(), 2)

    def test_an_input_that_arrived_in_part_is_not_sent_again(self) -> None:
        for cmd, args in STEPS.items():
            with self.subTest(cmd=cmd):
                self.phone({"status": "abort", "sent": 1}, {"status": "done"})
                with self.assertRaisesRegex(F.Fail, "broke off"):
                    self.step(cmd, args[0])
                self.assertEqual(self.sent(), 1)

    def test_a_step_whose_second_try_arrives_is_passed(self) -> None:
        self.phone({"status": "abort", "sent": 0}, {"status": "done"})
        self.assertEqual(self.step("tapOn", {"point": "50%,50%"})["tap"], [201, 437])
        self.assertEqual(self.sent(), 2)

    def test_back_fails_too(self) -> None:
        self.phone(*[{"status": "abort", "sent": 0}] * 4)
        with (
            mock.patch.object(F, "present_count", lambda _s: 1),
            self.assertRaisesRegex(F.Fail, "nothing took the input"),
        ):
            commands.back(Namespace(), cast(Any, F))
        self.assertEqual(self.sent(), 2)

    def test_no_kind_of_step_is_forgotten(self) -> None:
        self.assertEqual(set(F.COMMAND_KEYS), set(STEPS) | NO_INPUT | ELSEWHERE)


if __name__ == "__main__":
    unittest.main()
