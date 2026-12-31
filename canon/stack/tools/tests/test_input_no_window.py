"""An input that no window on the screen could take fails: it is never answered with "ok". The injector says so with the status
"no-window" (iohid_touch_injector.m). Many callers of send_plan (a flow's steps) do not look at the status, so send_plan itself
fails. The result is written before the plan here, so nothing has to play the phone."""

import argparse
import importlib.util
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any, cast
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
TOOLS = HERE.parent
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
_state = tempfile.TemporaryDirectory()
os.environ.setdefault("FROSTLINE_STATE", _state.name)
spec = importlib.util.spec_from_file_location(
    "fl_input_no_window", TOOLS / "frostline_core.py"
)
assert spec is not None and spec.loader is not None
fl = importlib.util.module_from_spec(spec)
sys.argv = ["frostline"]
spec.loader.exec_module(fl)
from _scratch import run_folder_tmp  # noqa: E402

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it


class InputNoWindowTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.fr = Path(tmp.name) / "p" / "frames"
        self.fr.mkdir(parents=True)
        self.s = {"id": f"no-window-{id(self)}", "context": 7}
        fl.STATE.mkdir(parents=True, exist_ok=True)

    def send(self, *statuses: str, retry: bool = True, **more: int) -> tuple[int, dict]:
        """one input; the phone answers its first, second ... plan with STATUSES, and MORE beside each"""
        for n, status in enumerate(statuses, 1):
            (self.fr / f"frostline-plan-result-{n}.json").write_text(
                json.dumps({"plan": n, "status": status, "errno": 0, **more})
            )
        return fl._send_plan(
            self.s,
            fl.plan_tap(10, 20),
            5,
            retry,
            False,
            pinned_frames=self.fr,
            deadline=time.monotonic() + 30,
        )

    def test_it_fails_after_the_second_try(self) -> None:
        with self.assertRaises(fl.Fail) as e:
            self.send("no-window", "no-window")
        self.assertEqual(e.exception.kind, "device-failed")
        self.assertIn("nothing took the input", str(e.exception))
        self.assertTrue((self.fr / "frostline-input-plan-2.bin").exists())

    def test_who_sends_a_text_in_pieces_hears_it(self) -> None:
        self.assertEqual(self.send("no-window", retry=False)[1]["status"], "no-window")
        self.assertFalse((self.fr / "frostline-input-plan-2.bin").exists())

    def typed(self, *statuses: str) -> dict:
        """what a text sent key by key says; the phone answers its keys with STATUSES, and the field shows each key that arrived"""
        shown = {"field": ""}
        answers = iter(statuses)

        def send(_s: dict, _steps: list, **_more: object) -> tuple[int, dict]:
            status = next(answers)
            if status == "done":
                shown["field"] += "abc"[len(shown["field"])]
            return 1, {"status": status}

        with (
            mock.patch.object(fl, "send_plan", send),
            mock.patch.object(fl, "field_values", lambda *_: dict(shown)),
            mock.patch.object(fl, "_echo_append_caret", lambda *_: True),
        ):
            return fl.type_echo(self.s, "abc", ["a", "b", "c"], {"field": ""})

    def test_a_text_whose_window_goes_on_the_way_says_how_much_arrived(self) -> None:
        with mock.patch.object(fl, "plan_text_keys", lambda keys: keys):
            self.assertTrue(self.typed("done", "done", "done")["ok"])
            got = self.typed("done", "done", "no-window")
            self.assertEqual((got["ok"], got["confirmed_chars"]), (False, 2))
            with self.assertRaises(fl.Fail) as e:
                self.typed("no-window")
        self.assertIn("nothing took the input", str(e.exception))

    def test_a_key_sent_and_waited_for_says_it_too(self) -> None:
        ports = fl._AckPorts(self.s, ["a", "b"], None, False)
        status = {"status": "no-window"}
        with (
            mock.patch.object(fl, "send_plan", lambda *_a, **_k: (1, status)),
            mock.patch.object(fl, "plan_text_keys", lambda keys: keys),
        ):
            with self.assertRaises(fl.Fail):
                ports.key(0)
            status["status"] = "done"
            self.assertTrue(ports.key(0))
            status["status"] = "no-window"
            self.assertFalse(ports.key(1))  # one arrived: the caller tells how many

    def test_a_test_that_holds_its_finger_is_named(self) -> None:
        with self.assertRaises(fl.Fail) as e:
            self.send("finger-down")
        self.assertEqual(e.exception.kind, "busy")
        self.assertFalse(
            (self.fr / "frostline-input-plan-2.bin").exists()
        )  # the phone waited 3 s: no second wait
        self.assertIn("a UI test holds its finger", str(e.exception))
        with mock.patch.object(fl, "plan_text_keys", lambda keys: keys):
            with self.assertRaises(fl.Fail) as e:
                self.typed("finger-down")
            self.assertEqual(e.exception.kind, "busy")
            self.assertEqual(self.typed("done", "finger-down")["confirmed_chars"], 1)

    def test_a_window_that_came_meanwhile_takes_the_second_try(self) -> None:
        self.assertEqual(self.send("no-window", "done")[1]["status"], "done")

    def test_an_input_of_which_nothing_arrived_is_tried_once_more_and_then_fails(
        self,
    ) -> None:
        """an app that was refused its touches at its start: the second "nothing was sent" was told as sent"""
        with self.assertRaises(fl.Fail) as e:
            self.send("abort", "abort", sent=0)
        self.assertEqual(e.exception.kind, "device-failed")
        self.assertIn("does not listen for touches", str(e.exception))
        self.assertTrue((self.fr / "frostline-input-plan-2.bin").exists())
        self.assertFalse((self.fr / "frostline-input-plan-3.bin").exists())

    def test_only_done_is_sent(self) -> None:
        for status, says in (
            ("cancelled", "it was called back"),
            ("abort-read", "the phone could not read it"),
            ("something new", "did not say that the input arrived (something new)"),
        ):
            with self.subTest(status), self.assertRaises(fl.Fail) as e:
                fl.counter_set(self.s, "plan", 1)
                for old in self.fr.iterdir():
                    old.unlink()
                self.send(status, status)
            self.assertIn(says, str(e.exception))

    def test_a_first_key_that_nobody_took_says_so(self) -> None:
        """a text sent key by key or in pieces: with none there it fails as an input does, with some it says how many"""
        ports = fl._AckPorts(self.s, ["a", "b"], None, False)
        nothing = (1, {"status": "abort", "sent": 0})
        with (
            mock.patch.object(fl, "send_plan", lambda *_a, **_k: nothing),
            mock.patch.object(fl, "plan_text_keys", lambda keys: keys),
            self.assertRaisesRegex(fl.Fail, "does not listen for touches"),
        ):
            ports.key(0)

    def test_an_input_that_had_begun_is_never_sent_twice(self) -> None:
        """a tap whose finger was down would be two taps, a pinch two pinches; many callers do not look at the status, so it fails"""
        with self.assertRaises(fl.Fail) as e:
            self.send("abort", "done", sent=1)
        self.assertIn("broke off", str(e.exception))
        self.assertFalse((self.fr / "frostline-input-plan-2.bin").exists())

    def test_an_injector_that_does_not_say_how_much_may_have_sent_some(self) -> None:
        with self.assertRaises(fl.Fail):
            self.send("abort", "done")
        self.assertFalse((self.fr / "frostline-input-plan-2.bin").exists())

    def test_who_sends_a_text_in_pieces_hears_that_it_broke_off(self) -> None:
        self.assertEqual(self.send("abort", retry=False, sent=1)[1]["status"], "abort")

    def test_a_pinch_that_waited_for_the_app_says_how_long(self) -> None:
        from frostline_commands import input as commands

        for said, want in (({"stretched_ms": 320}, 320), ({}, None)):
            args = argparse.Namespace(x=201.0, y=437.0, scale=1.5, ms="600")
            with (
                mock.patch.object(fl, "live_session", lambda: self.s),
                mock.patch.object(fl, "screen_size", lambda *_: (402, 874)),
                mock.patch.object(fl, "scene_orientation", lambda *_: 1),
                mock.patch.object(fl, "session_time_scale", lambda *_: 1),
                mock.patch.object(fl, "action_point", lambda *_: (201.0, 437.0, {})),
                mock.patch.object(
                    fl, "send_plan", return_value=(1, {"status": "done", **said})
                ),
            ):
                got = commands.pinch(args, cast(Any, fl))
            self.assertEqual((got["ok"], got.get("stretched_ms")), (True, want))

    def test_done_is_done(self) -> None:
        self.assertEqual(self.send("done")[1]["status"], "done")


if __name__ == "__main__":
    unittest.main()
