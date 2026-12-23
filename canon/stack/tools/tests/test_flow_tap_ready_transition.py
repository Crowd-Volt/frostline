"""p-flow-tap-ready: a flow tapOn right after a navigation. Mocked device, shaped on CI run 47911902061 (step records).

Step 194 tapped "Go back"; step 195's ready wait started 0.01 s after a present, saw 250 ms of pixel quiet (wait 0.319 s) and
tapped "Open: closed" while the pop was still running; the tap was dropped, the transition kept drawing, so the no-change retry
did not fire and step 196 timed out. Before the fix the ready wait ignored QuartzCore's running animation (Go's quietWait for
`tap --text` does not), and the retry needed a still screen even when the tap went out while the screen still drew."""

import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

from _activity import Sequence
from test_flow_maestro import F
from test_flow_tap_retry import btn, frame

type Settle = tuple[bool, dict[str, Any]]


class Clock:
    """a FlowClock: the ready wait's settles are mocked and advance it; the activity wait sleeps on it"""

    def __init__(self) -> None:
        self.t = 100.0

    def monotonic(self) -> float:
        return self.t

    def time(self) -> float:
        return self.t

    def sleep(self, seconds: float, /) -> object:
        self.t += max(seconds, 0.05)
        return None


class ReadyHoldsForRunningAnimation(unittest.TestCase):
    def ready(
        self,
        pending: bool,
        pixels: Settle,
        activity: Settle | None = None,
        timeout: float = 2.0,
    ) -> tuple[dict[str, Any], list[str]]:
        """pixels: the pixel settle's (quiet, evidence); activity: the activity settle's, None = it must not run"""
        clock, calls = Clock(), []

        def settle(kind: str, result: Settle | None) -> Callable[..., bool]:
            def run(
                s: object,
                ms: int,
                limit: float,
                evidence: dict[str, Any] | None = None,
                same: tuple[str, float] | None = None,
            ) -> bool:
                self.assertIsNotNone(result, f"the {kind} settle ran")
                assert result is not None
                calls.append(kind)
                self.assertEqual(ms, 250)
                self.assertLessEqual(limit, 100.0 + timeout - clock.t)
                clock.t += (
                    0.3 if result[0] else limit
                )  # step 195: 0.319 s to 250 ms of pixel quiet
                if evidence is not None:
                    evidence.update(result[1])
                return result[0]

            return run

        with (
            patch.object(F, "_last_present_age", return_value=0.01),
            patch.object(F, "flow_settle", side_effect=settle("pixel", pixels)),
            patch.object(
                F, "_flow_settle_activity", side_effect=settle("activity", activity)
            ),
            patch.object(F, "animation_pending", return_value=pending),
            patch.object(F, "time", clock),
        ):
            return F._ready_to_tap({}, timeout), calls

    def test_stalled_transition_is_waited_out_on_the_activity_record(self) -> None:
        out, calls = self.ready(True, (True, {}), (True, {"reason": "quiet"}))
        self.assertEqual(calls, ["pixel", "activity"])
        self.assertTrue(out["quiet"])
        self.assertTrue(out["held_for_animation"])
        self.assertNotIn("moving", out)

    def test_transition_still_drawing_at_the_limit_is_moving(self) -> None:
        out, calls = self.ready(
            True, (True, {}), (False, {"reason": "content-changed"})
        )
        self.assertEqual(
            (calls, out["quiet"], out.get("moving")),
            (["pixel", "activity"], False, True),
        )

    def test_flag_alone_at_the_limit_is_not_moving(self) -> None:
        # a flag that never clears and draws nothing: not ready, but nothing the tap's settle sees is a transition's
        out, _ = self.ready(True, (True, {}), (False, {"reason": "animation-running"}))
        self.assertFalse(out["quiet"])
        self.assertNotIn("moving", out)

    def test_settled_screen_is_not_held(self) -> None:
        out, calls = self.ready(False, (True, {}))
        self.assertEqual((calls, out["quiet"]), (["pixel"], True))
        self.assertNotIn("held_for_animation", out)

    def test_caret_seen_by_the_pixels_is_not_held(self) -> None:
        out, calls = self.ready(True, (True, {"masked": {"why": "caret"}}))
        self.assertEqual((calls, out["quiet"]), (["pixel"], True))

    def test_pixels_still_changing_at_the_limit(self) -> None:
        out, calls = self.ready(True, (False, {"reason": "content-changed"}))
        self.assertEqual(
            (calls, out["quiet"], out.get("moving")), (["pixel"], False, True)
        )


class FocusedCaretHold(unittest.TestCase):
    """REV-2338: a focused field's caret keeps the animation flag on. When no blink fell in the pixels' 250 ms, the hold must
    still end once a blink is seen (the activity wait's loop rule), not run to the limit."""

    def test_caret_blink_ends_the_hold(self) -> None:
        caret = (85, 497, 87, 521)
        blink = Sequence(
            ["still"] * 6
            + [frame(caret)]
            + ["still"] * 6
            + [frame(caret)]
            + ["still"] * 40
        )
        clock = Clock()
        with (
            patch.object(F, "screen_activity", side_effect=blink.read),
            patch.object(F, "screen_size", return_value=(402, 874)),
            patch.object(F, "animation_pending", return_value=True),
        ):
            quiet = F._flow_settle_activity({}, 250, 2.0, clock=clock)
        self.assertTrue(quiet)
        self.assertLess(clock.t - 100.0, 2.0)


class RetryAfterTapWhileMoving(unittest.TestCase):
    def run_tap(
        self, ready: dict[str, Any], frames: list[Any], settled: bool = True
    ) -> tuple[dict[str, Any], list[Any]]:
        taps: list[Any] = []
        same = [btn("Open: closed")]
        with (
            patch.object(
                F,
                "flow_find",
                side_effect=lambda s, sel, t, *top: (btn("Open: closed"), same),
            ),
            patch.object(F, "get_tree", side_effect=lambda s: {"nodes": same}),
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

    def test_tap_while_moving_retries_on_an_unchanged_tree(self) -> None:
        # the transition kept drawing after the dropped tap, then rested; the tree is the menu's, as before: tap once more
        ready = {"waited": True, "quiet": False, "moving": True}
        out, taps = self.run_tap(ready, [frame(), frame((0, 100, 402, 874))])
        self.assertEqual(len(taps), 2)
        self.assertTrue(out["retried"])

    def test_screen_that_never_rests_keeps_the_redraw_guard(self) -> None:
        ready = {"waited": True, "quiet": False, "moving": True}
        out, taps = self.run_tap(
            ready, [frame(), frame((20, 400, 60, 440))], settled=False
        )
        self.assertEqual(len(taps), 1)

    def test_not_ready_without_drawing_keeps_the_redraw_guard(self) -> None:
        # the flag alone held the wait to its limit (a caret never seen): a checkbox that only redraws is tapped once
        out, taps = self.run_tap(
            {"waited": True, "quiet": False}, [frame(), frame((20, 400, 60, 440))]
        )
        self.assertEqual(len(taps), 1)

    def test_tap_on_a_ready_screen_keeps_the_redraw_guard(self) -> None:
        out, taps = self.run_tap(
            {"waited": True, "quiet": True}, [frame(), frame((20, 400, 60, 440))]
        )
        self.assertEqual(len(taps), 1)
        self.assertNotIn("retried", out)


if __name__ == "__main__":
    unittest.main()
