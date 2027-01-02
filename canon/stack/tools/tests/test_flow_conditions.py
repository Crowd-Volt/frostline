"""`when:` of runFlow and repeat as Maestro has it: how long a condition is looked up for, and which text holds."""

import time
import unittest
from typing import Any
from unittest import mock

from test_flow_maestro import F
from test_search_the_rest import F as R
from test_search_the_rest import Screen, node


class Late(Screen):
    """A whole screen in each look, which takes 0.1 s; AT seconds after the start "Ask" comes and "Wait" goes."""

    def __init__(self, at: float) -> None:
        super().__init__()
        self.change = self.t + at

    def tree(self, *_: object, **__: object) -> dict[str, object]:
        self.extras.append("")
        self.t += 0.1
        label = "Ask" if self.t >= self.change else "Wait"
        return {"status": "ok", "run_ms": 100, "nodes": [node(0, label)]}


class HowLong(unittest.TestCase):
    def when(
        self, at: float, acted: float | None, **when: object
    ) -> tuple[bool, float, int]:
        """whether WHEN holds on a screen that changes AT seconds from now, the seconds it took and the looks; the last action was ACTED seconds ago"""
        screen = Late(at)
        state = {} if acted is None else {"_acted": screen.t - acted}
        began = screen.t
        env = mock.Mock(secret_values=list)
        with (
            screen.patched(),
            mock.patch.object(R.MAE, "substitute", lambda value, *_: value),
        ):
            holds, _ = R._flow_when({"id": "x"}, when, env, {}, state)
        return holds, screen.t - began, len(screen.extras)

    def test_what_comes_or_goes_seconds_later_counts(self) -> None:
        """One second was the limit: the commands were skipped without a word"""
        for when in ({"visible": {"text": "Ask"}}, {"notVisible": {"text": "Wait"}}):
            for acted in (0, None):
                with self.subTest(when=when, acted=acted):
                    holds, took, _ = self.when(5, acted, **when)
                    self.assertTrue(holds)
                    self.assertLess(took, 6)
            self.assertFalse(
                self.when(5, 4, **when)[0], "3 s were left since the last action"
            )

    def test_the_wait_ends_seven_seconds_after_the_last_action(self) -> None:
        holds, took, _ = self.when(99, 0, visible={"text": "Ask"})
        self.assertFalse(holds)
        self.assertAlmostEqual(took, 7, delta=0.6)

    def test_the_next_condition_looks_once(self) -> None:
        holds, took, looks = self.when(99, 8, visible={"text": "Ask"})
        self.assertEqual((holds, looks), (False, 1))
        self.assertLess(took, 0.2)
        self.assertTrue(self.when(0, 8, visible={"text": "Ask"})[0])


class WhatIsAnAction(unittest.TestCase):
    def test_a_look_is_none_and_a_tap_is_one(self) -> None:
        runner = F._FlowRun(lambda _: None, F.MAE.Env({}))
        for cmd, acts in {"tapOn": True, "openLink": True, "assertVisible": False, "takeScreenshot": False}.items():  # fmt: skip
            runner.state["_acted"] = 0
            with mock.patch.object(F._FlowRun, "execute", return_value={}):
                runner.step({"n": 1, "cmd": cmd, "arg": None}, F.MAE.Env({}), "")
            self.assertEqual(runner.state["_acted"] > 0, acts, cmd)
        self.assertLessEqual(runner.state["_acted"], time.monotonic())


class WhatHolds(unittest.TestCase):
    def test_a_text_that_says_no_is_no(self) -> None:
        """-e SKIP=false: a value from the command line is a text, and any text ran the commands"""
        steps: list[dict[str, Any]] = [
            {"n": 1, "cmd": "runFlow", "arg": {"when": {"true": "${SKIP}"}}, "sub": []}
        ]
        for value, holds in {"false": False, "False": False, "0": False, "0.0": False, "": False, "null": False, "undefined": False,
                             "true": True, "1": True, "no": True, "NULL": True}.items():  # fmt: skip
            env = F.MAE.Env({"SKIP": value})
            with self.subTest(value=value):
                self.assertEqual(
                    F._flow_when({}, steps[0]["arg"]["when"], env, {})[0], holds
                )
                runner = F._FlowRun(lambda _: None, env)
                step = {"n": 1, "cmd": "assertTrue", "arg": "${SKIP}"}
                if holds:
                    runner.step(step, env, "")
                else:
                    with self.assertRaises(F._FlowStop):
                        runner.step(step, env, "")
        for value, holds in ((True, True), (False, False), (0, False), (2, True)):
            self.assertEqual(
                F._flow_when({}, {"true": value}, F.MAE.Env({}), {})[0], holds
            )


if __name__ == "__main__":
    unittest.main()
