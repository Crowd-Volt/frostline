"""p-flow-tap-2: a flow tapOn sent at the tail of a transition, dropped, and never retried. Mocked device, shaped on CI run
47911902061 step 195. MEASURED (step record, failure screenshot; kit before #2338): the ready wait started 0.01 s after a
present, reached 250 ms of quiet, the tap went to "Open: closed", no retry ran, and 20 s later the same menu was on screen
with that row where the tap had gone. INFERRED: the pop's remaining frames drew after the tap, which blocked the no-change
retry (it needed a screen with no redraw at all).

Rule: a tap whose ready wait started while the last update was broad (half the screen or more: a transition, not a control's
own redraw) is a tap sent into motion. Once the screen came to rest after it, a broad last update is that motion's, and the
tree decides alone (Maestro's retryTapIfNoChange). A small last update still blocks the retry. The record keeps only the last
update's box, so a control with no state in the tree whose own redraw came before the transition's last broad frame is tapped
twice (pinned below); UIKit and native stacks drop touches during transitions, so that window is a JS-driven transition's."""

import unittest
from pathlib import Path
from typing import Any
from unittest.mock import patch

from _activity import Sequence
from test_flow_maestro import F
from test_flow_tap_retry import btn, frame

STEP_195 = {
    "waited": True,
    "wait_s": 0.319,
    "quiet": True,
    "last_present_s": 0.01,
    "motion": True,
}
POP_TAIL = (0, 100, 402, 874)  # the pop's last frame: the content below the status rows
CHECKBOX = (20, 400, 60, 440)


class RetryAfterTapIntoMotion(unittest.TestCase):
    def run_tap(
        self,
        ready: dict[str, Any],
        frames: list[Any],
        settled: bool = True,
        after: list[dict[str, Any]] | None = None,
    ) -> tuple[dict[str, Any], list[Any]]:
        taps: list[Any] = []
        same = [btn("Open: closed")]
        trees = [same, after if after is not None else same, same]
        with (
            patch.object(
                F,
                "flow_find",
                side_effect=lambda s, sel, t, *top: (btn("Open: closed"), same),
            ),
            patch.object(
                F,
                "get_tree",
                side_effect=lambda s: {
                    "nodes": trees.pop(0) if len(trees) > 1 else trees[0]
                },
            ),
            patch.object(F, "screen_activity", side_effect=Sequence(frames).read),
            patch.object(F, "screen_size", return_value=(402, 874)),
            patch.object(
                F, "send_plan", side_effect=lambda s, plan, **k: taps.append(plan)
            ),
            patch.object(F, "flow_settle", return_value=settled),
            patch.object(F, "plan_tap", side_effect=lambda x, y, **k: (x, y)),
            patch.object(F, "_ready_to_tap", return_value=ready),
        ):
            out = F.flow_step(
                {},
                {"cmd": "tapOn", "arg": {"id": "qh-lab-closed"}},
                Path("/tmp"),
                {"session": {"device": "t"}},
            )
        return out, taps

    def test_step_195_dropped_tap_is_retried(self) -> None:
        # the pop finished drawing after the tap and the menu is unchanged: tap once more
        out, taps = self.run_tap(STEP_195, [frame(), frame(POP_TAIL)])
        self.assertEqual(len(taps), 2)
        self.assertTrue(out["retried"])

    def test_local_redraw_after_motion_keeps_the_guard(self) -> None:
        # a checkbox that only redraws, tapped right after a scroll: the redraw is the tap's, tapped once
        out, taps = self.run_tap(STEP_195, [frame(), frame(CHECKBOX)])
        self.assertEqual(len(taps), 1)
        self.assertNotIn("retried", out)

    def test_just_under_half_the_screen_keeps_the_guard(self) -> None:
        out, taps = self.run_tap(STEP_195, [frame(), frame((0, 100, 402, 100 + 436))])
        self.assertEqual(len(taps), 1)

    def test_tree_changed_after_motion_is_not_retried(self) -> None:
        # the tap opened the next screen: its own transition drew the whole screen, and the tree changed
        out, taps = self.run_tap(
            STEP_195, [frame(), frame(POP_TAIL)], after=[btn("Was this helpful?")]
        )
        self.assertEqual(len(taps), 1)

    def test_screen_that_never_rests_keeps_the_guard(self) -> None:
        out, taps = self.run_tap(STEP_195, [frame(), frame(POP_TAIL)], settled=False)
        self.assertEqual(len(taps), 1)

    def test_waited_without_broad_motion_keeps_the_guard(self) -> None:
        # the ready wait ran for a caret blink or a spinner: a whole-screen redraw after the tap is the tap's own
        out, taps = self.run_tap(
            {"waited": True, "quiet": True, "last_present_s": 0.02},
            [frame(), frame(POP_TAIL)],
        )
        self.assertEqual(len(taps), 1)

    def test_own_redraw_then_the_transition_tail_is_retried(self) -> None:
        # pinned limit: only the last update's box is kept, so a stateless control's redraw followed by the transition's
        # last broad frame reads as motion alone
        out, taps = self.run_tap(STEP_195, [frame(), frame(CHECKBOX, POP_TAIL)])
        self.assertEqual(len(taps), 2)

    def test_tap_from_a_still_screen_keeps_the_guard(self) -> None:
        # no ready wait: the screen had been still for 250 ms, so a whole-screen redraw after the tap is the tap's own
        # (a theme switch), never a retry
        out, taps = self.run_tap({"waited": False}, [frame(), frame(POP_TAIL)])
        self.assertEqual(len(taps), 1)


class ReadySeesMotion(unittest.TestCase):
    def ready(
        self, age: float | None, box: tuple[int, int, int, int] | None
    ) -> dict[str, Any]:
        record = None if box is None else {"count": 7, "box": box}
        with (
            patch.object(F, "_last_present_age", return_value=age),
            patch.object(F, "screen_activity", return_value=record),
            patch.object(F, "screen_size", return_value=(402, 874)),
            patch.object(F, "flow_settle", return_value=True),
            patch.object(F, "animation_pending", return_value=False),
        ):
            return F._ready_to_tap({}, 2.0)

    def test_broad_last_update_is_motion(self) -> None:
        self.assertTrue(self.ready(0.01, (0, 100, 402, 774)).get("motion"))

    def test_caret_blink_is_not_motion(self) -> None:
        self.assertNotIn("motion", self.ready(0.01, (85, 497, 2, 24)))

    def test_unknown_age_is_not_motion(self) -> None:
        # a --time-scale session or a held device clock: no age, so no claim that the screen was moving
        out = self.ready(None, (0, 100, 402, 774))
        self.assertTrue(out["waited"])
        self.assertNotIn("motion", out)

    def test_no_record_is_not_motion(self) -> None:
        self.assertNotIn("motion", self.ready(0.01, None))

    def test_still_screen_does_not_wait(self) -> None:
        self.assertEqual(self.ready(0.4, (0, 100, 402, 774)), {"waited": False})


if __name__ == "__main__":
    unittest.main()
