"""lazy tap: a flow tapOn answers at its first visible effect; the next tapOn's ready wait checks
only its own target's box; every other step, and the end of the flow, pays the pending settle. No device or runtime commands.

tapsplit 12-13 (MEASURED, lab, bench flow, ParityLab): after a tab tap the app draws until ~0.76 s (content 0.12-0.30 s, the
tapped button's bounce 0.40/0.49 s, a mid-content box at 0.76 s), so the full settle took ~920 ms of each ~1.1 s tab step."""

import collections
import os
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock
from unittest.mock import patch

from _activity import Sequence
from test_flow_maestro import APP, F
from test_flow_tap_retry import btn

W, H = 402, 874
SIZE = W * H * 4


class Clock:
    def __init__(self, t: float = 0.0) -> None:
        self.t = t

    def monotonic(self) -> float:
        return self.t

    def time(self) -> float:
        return 100 + self.t

    def sleep(self, seconds: float) -> None:
        self.t = round(self.t + seconds, 8)


def screen(*boxes: "tuple[int, int, int, int]") -> bytes:
    """a black frame with white boxes (x0, y0, x1, y1)"""
    raw = bytearray(SIZE)
    for x0, y0, x1, y1 in boxes:
        for y in range(y0, y1):
            raw[(y * W + x0) * 4 : (y * W + x1) * 4] = b"\xff" * ((x1 - x0) * 4)
    return bytes(raw)


META = {
    "quality": "valid",
    "source": {"present": [1, 2], "rgba": [3, 4]},
    "count": 1,
    "present_ns": 1,
    "seq_before": 2,
    "torn_attempts": 0,
}


def settle(
    clock: Clock,
    at: "Callable[[float], bytes]",
    ms: int,
    pending_until: float = -1.0,
    *,
    timeout: float = 3,
    min_s: float = 0.0,
    region: "tuple[int, int, int, int] | None" = None,
    first_effect: "dict[str, Any] | None" = None,
) -> "tuple[bool, dict]":
    """flow_settle on frames at(t)"""
    evidence: dict = {}
    with (
        patch.object(F, "screen_size", lambda s=None, raw=None: (W, H)),
        patch.object(F, "animation_pending", lambda s: clock.t < pending_until),
    ):
        ok = F.flow_settle(
            {},
            ms,
            timeout,
            clock=clock,
            frame=lambda s: (at(clock.t), dict(META)),
            evidence=evidence,
            min_s=min_s,
            region=region,
            first_effect=first_effect,
        )
    return ok, evidence


OLD, NEW = screen((0, 300, 402, 400)), screen((0, 500, 402, 600))
CARET = screen((0, 300, 402, 400), (85, 497, 87, 521))


def effect(
    base: bytes, region: "tuple[int, int, int, int] | None" = None
) -> "dict[str, Any]":
    """a first_effect argument: the pre-tap frame, the box its effect is looked for in"""
    return {"base": base, "region": region}


class FirstEffect(unittest.TestCase):
    def test_returns_at_the_first_change_from_the_pre_tap_frame(self) -> None:
        clock, eff = Clock(), effect(OLD)
        ok, ev = settle(
            clock,
            lambda t: NEW if t >= 0.12 else OLD,
            F.FLOW_TAP_QUIET_MS,
            min_s=F.FLOW_FIRST_CHANGE_S,
            first_effect=eff,
        )
        self.assertIs(ok, True)
        self.assertEqual(ev["reason"], "first-effect")
        self.assertGreaterEqual(eff["s"], 0.12)
        self.assertLess(
            eff["s"], 0.2
        )  # one sample after the change, not the full settle (0.12 + 134 ms + sampling)

    def test_an_effect_drawn_before_the_first_sample_counts(self) -> None:
        clock, eff = Clock(), effect(OLD)
        ok, ev = settle(
            clock,
            lambda t: NEW,
            F.FLOW_TAP_QUIET_MS,
            min_s=F.FLOW_FIRST_CHANGE_S,
            first_effect=eff,
        )
        self.assertEqual((ok, ev["reason"], eff["s"]), (True, "first-effect", 0.0))

    def test_no_effect_is_todays_settle(self) -> None:
        runs = []
        for eff in (effect(OLD), None):
            clock = Clock()
            ok, ev = settle(
                clock,
                lambda t: OLD,
                F.FLOW_TAP_QUIET_MS,
                min_s=F.FLOW_FIRST_CHANGE_S,
                first_effect=eff,
            )
            runs.append((ok, ev["reason"], clock.t))
        self.assertEqual(runs[0], runs[1])
        self.assertEqual(runs[0][:2], (True, "quiet"))
        self.assertGreaterEqual(runs[0][2], F.FLOW_FIRST_CHANGE_S)

    def test_a_caret_blink_is_no_effect(self) -> None:
        clock, eff = Clock(), effect(OLD)
        ok, ev = settle(
            clock,
            lambda t: CARET if int(t * 10) % 2 else OLD,
            F.FLOW_TAP_QUIET_MS,
            min_s=F.FLOW_FIRST_CHANGE_S,
            first_effect=eff,
        )
        self.assertNotEqual(ev["reason"], "first-effect")
        self.assertNotIn("s", eff)

    def test_a_target_region_effect_ignores_motion_elsewhere(self) -> None:
        # the earlier tap's content box (y 300-400) keeps changing; the tapped button (y 800-840) highlights at 0.1 s
        box = (100, 792, 200, 848)
        moving = lambda t: screen((0, 300 + int(t * 100) % 50, 402, 400))  # noqa: E731

        def lit(t: float) -> bytes:
            return screen((0, 300 + int(t * 100) % 50, 402, 400), (110, 800, 190, 840))

        clock, eff = Clock(), effect(moving(0), box)
        ok, ev = settle(
            clock,
            lambda t: lit(t) if t >= 0.1 else moving(t),
            F.FLOW_TAP_QUIET_MS,
            min_s=F.FLOW_FIRST_CHANGE_S,
            first_effect=eff,
        )
        self.assertEqual(ev["reason"], "first-effect")
        self.assertGreaterEqual(eff["s"], 0.1)
        clock, eff = Clock(), effect(moving(0), box)
        settle(
            clock,
            moving,
            F.FLOW_TAP_QUIET_MS,
            min_s=F.FLOW_FIRST_CHANGE_S,
            first_effect=eff,
            timeout=1.0,
        )
        self.assertNotIn(
            "s", eff
        )  # the motion outside the box is not this tap's effect


class TargetLocalQuiet(unittest.TestCase):
    BOX = (100, 792, 200, 848)

    def test_quiet_in_the_box_while_content_elsewhere_draws(self) -> None:
        clock = Clock()
        moving = lambda t: screen((0, 300 + int(t * 100) % 50, 402, 400))  # noqa: E731
        ok, ev = settle(clock, moving, 250, region=self.BOX, timeout=2.0)
        self.assertIs(ok, True)  # no animation running: the box alone decides
        self.assertLess(clock.t, 0.35)
        self.assertNotIn("anim_wait_ms", ev)
        self.assertEqual(ev["region"], list(self.BOX))
        clock = Clock()
        ok, _ = settle(clock, moving, 250, timeout=1.0)
        self.assertIs(ok, False)  # the whole screen never rests

    def test_the_animation_flag_holds_a_target_local_wait(self) -> None:
        # guard a: the box is quiet from the start, content elsewhere moves, QuartzCore reports a running animation until 0.6 s
        clock = Clock()
        moving = lambda t: screen((0, 300 + int(t * 100) % 50, 402, 400))  # noqa: E731
        ok, ev = settle(
            clock, moving, 250, region=self.BOX, pending_until=0.6, timeout=2.0
        )
        self.assertIs(ok, True)
        self.assertGreaterEqual(
            clock.t, 0.75
        )  # the flag off for 250 ms too (last seen on at the 0.55 s sample)
        self.assertGreaterEqual(ev["anim_wait_ms"], 450)
        clock = Clock()
        ok, ev = settle(
            clock, moving, 250, region=self.BOX, pending_until=5.0, timeout=1.0
        )
        self.assertIs(
            ok, False
        )  # an animation that never ends: the box alone never lets the tap go
        self.assertGreater(ev["anim_wait_ms"], 0)

    def test_a_caret_keeps_the_flag_on_the_rest_of_the_screen_decides(self) -> None:
        # a focused field's caret keeps QuartzCore's flag on for good: a proven blink lets the wait end once nothing else moves
        clock = Clock()
        blink = lambda t: CARET if int(t * 10) % 2 else OLD  # noqa: E731
        ok, ev = settle(
            clock, blink, 250, region=self.BOX, pending_until=99, timeout=2.0
        )
        self.assertIs(ok, True)
        self.assertEqual(ev["masked_outside"], [85, 497, 87, 521])
        # the caret and the earlier tap's content both draw: the flag still holds the tap
        clock = Clock()
        both = lambda t: screen(  # noqa: E731
            (0, 300, 402, 400 - int(t * 100) % 50),
            *(((85, 497, 87, 521),) if int(t * 10) % 2 else ()),
        )
        ok, _ = settle(clock, both, 250, region=self.BOX, pending_until=99, timeout=1.0)
        self.assertIs(ok, False)

    def test_a_change_in_the_box_restarts_the_window(self) -> None:
        clock = Clock()
        ok, _ = settle(
            clock,
            lambda t: screen((110, 800, 190, 840)) if t >= 0.2 else OLD,
            250,
            region=self.BOX,
        )
        self.assertIs(ok, True)
        self.assertGreaterEqual(clock.t, 0.45)

    def test_region_of_a_target(self) -> None:
        with (
            patch.object(F, "scene_orientation", return_value=1),
            patch.object(F, "screen_size", return_value=(W, H)),
        ):
            self.assertEqual(
                F._target_region({}, {"f": [100, 800, 80, 40]}), (92, 792, 188, 848)
            )
            self.assertEqual(
                F._target_region({}, {"f": [0, 60, 50, 50]}), (0, 100, 58, 118)
            )  # clipped to the content
            self.assertIsNone(
                F._target_region({}, {"f": [0, 40, 50, 40]})
            )  # all in the status rows
            self.assertIsNone(
                F._target_region({}, {"f": [0, 100, 402, 600]})
            )  # half the content or more
        with (
            patch.object(F, "scene_orientation", return_value=3),
            patch.object(F, "screen_size", return_value=(W, H)),
        ):
            self.assertIsNone(F._target_region({}, {"f": [100, 800, 80, 40]}))


GEN = ("frames", "42")
INBOX = dict(btn("Inbox"), id="inbox")


class LazyTapOn(unittest.TestCase):
    def run_tap(
        self,
        state: dict,
        ready: "list[dict]",
        effect_s: "float | None",
        nodes: "list[dict] | None" = None,
        env: str = "1",
        activity: "Callable[[], object] | None" = None,
        reads: "list[list[dict]] | None" = None,
    ) -> "tuple[dict, list, list, list]":
        """one tapOn by id; ready: what each _ready_to_tap returns; effect_s: when the tap's settle sees its first effect;
        reads: the nodes of each tree read after the lookup (the last one repeats)"""
        taps: list = []
        readies: list = []
        settles: list = []
        trees = [nodes or [INBOX]]
        script = list(reads or [])

        def tree(s: object) -> dict:
            if script:
                trees.append(script.pop(0))
            return {"nodes": trees[-1]}

        ready = list(ready)

        def fake_ready(
            s: object,
            timeout: float,
            same: object = None,
            region: object = None,
            keep: "dict | None" = None,
        ) -> dict:
            readies.append({"region": region, "same": same})
            if keep is not None:
                keep["raw"] = OLD
            return ready.pop(0)

        def fake_settle(
            s: object,
            ms: int = 500,
            timeout: float = 3.0,
            *,
            evidence: dict,
            first_effect: "dict | None" = None,
            **k: object,
        ) -> bool:
            settles.append(
                {"ms": ms, "timeout": timeout, "first_effect": first_effect, **k}
            )
            evidence.update(
                counts={"missing": 0, "torn": 0, "restart": 0},
                last_sha="sha",
                quiet_since=5.0,
            )
            if first_effect is not None and effect_s is not None:
                first_effect["s"] = effect_s
                evidence["reason"] = "first-effect"
            return True

        with (
            patch.dict(os.environ, {"FROSTLINE_FLOW_LAZY_TAP": env}),
            patch.object(
                F,
                "flow_find",
                side_effect=lambda s, sel, t, *top: (trees[0][0], trees[0]),
            ),
            patch.object(F, "get_tree", side_effect=tree),
            patch.object(F, "screen_activity", side_effect=activity or (lambda: None)),
            patch.object(F, "screen_size", return_value=(W, H)),
            patch.object(F, "scene_orientation", return_value=1),
            patch.object(F, "_ui_generation", return_value=GEN),
            patch.object(
                F, "send_plan", side_effect=lambda s, plan, **k: taps.append(plan)
            ),
            patch.object(F, "plan_tap", side_effect=lambda x, y, **k: (x, y)),
            patch.object(F, "flow_settle", side_effect=fake_settle),
            patch.object(F, "_ready_to_tap", side_effect=fake_ready),
        ):
            out = F.flow_step(
                {}, {"cmd": "tapOn", "arg": {"id": "inbox"}}, Path("/tmp"), state
            )
        return out, taps, readies, settles

    def pending(self) -> dict:
        import time

        return {
            "session": {"device": "t"},
            "_pending_settle": (GEN, time.monotonic(), "old", 1.0),
        }

    def test_first_effect_answers_and_leaves_the_settle_pending(self) -> None:
        state: dict[str, Any] = {"session": {"device": "t"}}
        out, taps, readies, settles = self.run_tap(
            state, [{"waited": True, "quiet": True, "wait_s": 0.3}], 0.12
        )
        self.assertEqual(
            (out["lazy"], out["first_effect_ms"], out["ready_scope"]),
            (True, 120, "screen"),
        )
        self.assertIsNone(readies[0]["region"])
        self.assertEqual(
            settles[0]["first_effect"]["base"], OLD
        )  # the ready wait's last frame is the pre-tap base
        self.assertEqual(len(taps), 1)
        self.assertEqual(state["_pending_settle"][0], GEN)
        self.assertNotIn("retried", out)

    def test_pending_settle_makes_the_next_ready_target_local(self) -> None:
        state = self.pending()
        out, _, readies, settles = self.run_tap(
            state, [{"waited": True, "quiet": True, "wait_s": 0.25}], 0.05
        )
        self.assertEqual(out["ready_scope"], "target")
        self.assertEqual(
            readies[0]["region"], (110, 490, 394, 562)
        )  # btn f=[118,498,268,56] padded by 8
        self.assertEqual(
            settles[0]["first_effect"]["region"], readies[0]["region"]
        )  # its effect is looked for in that box
        self.assertNotIn(
            "paid_settle", out
        )  # nothing paid: the new tap's settle supersedes the old one
        self.assertTrue(out["lazy"])
        self.assertEqual(out["ready_frame_stable_reads"], 2)

    def test_target_frame_must_hold_across_two_reads(self) -> None:
        # guard a: the box was quiet and the first read after it has the frame of the lookup, but the next read has moved it
        # (a slide whose pixels in the box did not change): no target-local tap
        state = self.pending()
        slid = dict(INBOX, f=[118, 503, 268, 56], c=[252, 531])
        out, _, readies, _ = self.run_tap(
            state,
            [{"waited": True, "quiet": True}, {"waited": True, "quiet": True}],
            0.1,
            reads=[[INBOX], [slid]],
        )
        self.assertEqual(out["ready_scope"], "screen")
        self.assertEqual(
            (out["ready_target"]["frame_stable_reads"], out["ready_target"]["moved"]),
            (1, True),
        )
        self.assertEqual([r["region"] is None for r in readies], [False, True])
        self.assertIn("paid_settle", out)

    def test_target_missing_after_the_wait_is_not_stable(self) -> None:
        state = self.pending()
        out, _, _, _ = self.run_tap(
            state,
            [{"waited": True, "quiet": True}, {"waited": True, "quiet": True}],
            0.1,
            reads=[[], [INBOX]],
        )
        self.assertEqual(
            (out["ready_scope"], out["ready_target"]["frame_stable_reads"]),
            ("screen", 0),
        )

    def test_animation_wait_is_evidence(self) -> None:
        state = self.pending()
        out, _, _, _ = self.run_tap(
            state, [{"waited": True, "quiet": True, "anim_wait_ms": 310}], 0.05
        )
        self.assertEqual((out["ready_scope"], out["anim_wait_ms"]), ("target", 310))

    def test_target_that_moved_falls_back_to_the_whole_screen(self) -> None:
        state = self.pending()
        moved = [dict(btn("Inbox"), f=[118, 520, 268, 56], c=[252, 548])]
        with patch.object(F, "_refind", return_value=moved[0]):
            out, _, readies, settles = self.run_tap(
                state,
                [{"waited": True, "quiet": True}, {"waited": True, "quiet": True}],
                0.1,
            )
        self.assertEqual(out["ready_scope"], "screen")
        self.assertTrue(out["ready_target"]["moved"])
        self.assertEqual([r["region"] is None for r in readies], [False, True])
        self.assertIn(
            "paid_settle", out
        )  # the pending settle was finished before the whole-screen wait
        self.assertEqual(settles[0]["ms"], F.FLOW_TAP_QUIET_MS)
        self.assertEqual(
            settles[0]["same"], ("old", 1.0)
        )  # the content seen at the first effect seeds the pay

    def test_target_not_quiet_falls_back(self) -> None:
        state = self.pending()
        out, _, readies, _ = self.run_tap(
            state,
            [
                {"waited": True, "quiet": False, "moving": True},
                {"waited": True, "quiet": True},
            ],
            0.1,
        )
        self.assertEqual(
            (out["ready_scope"], out["ready_target"]["quiet"]), ("screen", False)
        )
        self.assertIn("paid_settle", out)

    def test_no_effect_is_todays_full_settle_and_retry(self) -> None:
        state: dict[str, Any] = {"session": {"device": "t"}}
        out, taps, _, _ = self.run_tap(
            state,
            [{"waited": True, "quiet": True}],
            None,
            activity=Sequence(["still", "still"]).read,
        )
        self.assertFalse(out["lazy"])
        self.assertNotIn("_pending_settle", state)
        self.assertEqual(state["_pixel_floor"], (GEN, "sha", 5.0))
        self.assertEqual(
            (len(taps), out.get("retried")), (2, True)
        )  # nothing changed: Maestro's retry, as today

    def test_switch_off_is_todays_tap(self) -> None:
        state = self.pending()
        out, _, readies, settles = self.run_tap(
            state, [{"waited": True, "quiet": True}], 0.1, env="0"
        )
        self.assertFalse(out["lazy"])
        self.assertIsNone(readies[0]["region"])
        self.assertNotIn(
            "first_effect", {k for s in settles for k, v in s.items() if v is not None}
        )

    def test_ready_that_gave_up_moving_is_not_lazy(self) -> None:
        state: dict[str, Any] = {"session": {"device": "t"}}
        out, _, _, settles = self.run_tap(
            state, [{"waited": True, "quiet": False, "moving": True}], 0.1
        )
        self.assertFalse(out["lazy"])
        self.assertIsNone(settles[-1]["first_effect"])


class ReadyAge(unittest.TestCase):
    """guard a: with a settle pending, no present for 250 ms is not "over" while QuartzCore reports a running animation"""

    def ready(
        self, pending: bool, region: "tuple[int, int, int, int] | None"
    ) -> "tuple[dict, list]":
        calls: list = []

        def fake_settle(
            s: object, ms: int, timeout: float, *, evidence: dict, **k: object
        ) -> bool:
            calls.append(k)
            return True

        with (
            patch.object(F, "_last_present_age", return_value=1.0),
            patch.object(F, "animation_pending", return_value=pending),
            patch.object(F, "screen_activity", return_value=None),
            patch.object(F, "screen_size", return_value=(W, H)),
            patch.object(F, "flow_settle", side_effect=fake_settle),
        ):
            return F._ready_to_tap({}, 2.0, region=region), calls

    def test_a_running_animation_sends_a_target_wait_to_the_box(self) -> None:
        out, calls = self.ready(True, (92, 792, 188, 848))
        self.assertTrue(out["waited"])
        self.assertEqual(calls[0]["region"], (92, 792, 188, 848))

    def test_without_an_animation_the_record_still_answers(self) -> None:
        self.assertEqual(
            self.ready(False, (92, 792, 188, 848)), ({"waited": False}, [])
        )
        self.assertEqual(
            self.ready(True, None), ({"waited": False}, [])
        )  # the whole-screen wait: today's rule


class PendingAsserts(unittest.TestCase):
    """guard b: with a lazy tap's settle pending, an assert's answer counts only when the next read gives it again"""

    def run_assert(
        self, step: dict, rows: list, pending: bool = True
    ) -> "tuple[dict, int, float]":
        now = 0.0
        script = iter(rows)
        current: Any = None
        reads = 0

        tree: dict = {}

        def read(force: bool = False) -> dict:
            nonlocal current, reads, now, tree
            current = next(script, current)
            reads += 1
            now += 0.03  # a tree read
            tree = {"nodes": current}
            return tree

        def pause() -> None:
            nonlocal now
            now += 0.3

        # last(): as TreeWait's, the tree of the last read again (it was fresh)
        tree_wait = mock.Mock(read=read, last=lambda: tree, pause=pause, fresh=True)
        parsed = F.flow_parse(
            [step],
            Path("flow.yaml"),
            [Path("flow.yaml")],
            {},
            {"commands": collections.Counter()},
            {"appId": APP},
        )[0]
        state: dict = {"session": {"id": "fixture"}}
        if pending:
            state["_pending_settle"] = (GEN, 0.0, "a", 0.0)
        with (
            mock.patch.object(F, "TreeWait", return_value=tree_wait),
            mock.patch.object(F.time, "time", side_effect=lambda: now),
            mock.patch.object(F, "session_time_scale", return_value=1),
            mock.patch.dict(F.DUR_ECHO),
        ):
            out = F._flow_step({}, parsed, None, state)
        self.assertIn(
            "_pending_settle", state
        ) if pending else None  # an assert does not pay
        return out, reads, now

    @staticmethod
    def node(y: float) -> dict:
        return {
            "i": 1,
            "label": "Inbox",
            "vis": True,
            "c": [50, y + 10],
            "f": [10, y, 80, 20],
        }

    def test_visible_mid_slide_waits_for_a_frame_that_holds(self) -> None:
        rows = [[self.node(400)], [self.node(300)], [self.node(200)], [self.node(200)]]
        out, reads, _ = self.run_assert({"assertVisible": "Inbox"}, rows)
        self.assertEqual(out["settled_by"], "frame-stable")
        self.assertEqual(reads, 4)
        self.assertEqual(out["matched"][0]["f"], [10, 200, 80, 20])

    def test_a_still_element_costs_one_more_read(self) -> None:
        out, reads, now = self.run_assert(
            {"assertVisible": "Inbox"}, [[self.node(200)]]
        )
        self.assertEqual((out["settled_by"], reads), ("frame-stable", 2))
        self.assertLess(now, 0.1)  # no pause between the two reads

    def test_not_visible_must_be_absent_twice(self) -> None:
        rows = [[], [self.node(200)], [], []]
        out, reads, _ = self.run_assert({"assertNotVisible": "Inbox"}, rows)
        self.assertEqual(
            (out.get("absent"), out["settled_by"], reads), (True, "absent-twice", 4)
        )

    def test_extended_wait_shares_the_guard(self) -> None:
        rows = [[self.node(400)], [self.node(300)], [self.node(300)]]
        out, reads, _ = self.run_assert(
            {"extendedWaitUntil": {"visible": "Inbox", "timeout": 5000}}, rows
        )
        self.assertEqual((out["settled_by"], reads), ("frame-stable", 3))

    def test_always_moving_fails_within_the_assert_timeout(self) -> None:
        rows = [[self.node(400 - 5 * k)] for k in range(80)]
        with self.assertRaises(F.StepFailed):
            self.run_assert(
                {"extendedWaitUntil": {"visible": "Inbox", "timeout": 2000}}, rows
            )

    def test_nothing_pending_is_todays_assert(self) -> None:
        out, reads, _ = self.run_assert(
            {"assertVisible": "Inbox"},
            [[self.node(400)], [self.node(300)]],
            pending=False,
        )
        self.assertEqual(reads, 1)
        self.assertNotIn("settled_by", out)


class FailureShot(unittest.TestCase):
    """guard c: the failure screenshot waits (at most 1 s) for a still screen when lazy taps are on"""

    def shoot(self, env: str) -> "tuple[list, dict]":
        order: list = []

        def fake_settle(
            s: object, ms: int, timeout: float, *, evidence: dict, **k: object
        ) -> bool:
            order.append(("settle", ms, timeout))
            return True

        failure: dict = {}
        with (
            patch.dict(os.environ, {"FROSTLINE_FLOW_LAZY_TAP": env}),
            patch.object(F, "flow_settle", side_effect=fake_settle),
            patch.object(
                F,
                "frame_bytes",
                side_effect=lambda s: order.append(("frame",)) or b"raw",
            ),
            patch.object(F, "_ui_generation", return_value=GEN),
        ):
            self.assertEqual(
                F._failure_frame({}, {"_pixel_floor": (GEN, "sha", 3.0)}, failure),
                b"raw",
            )
        return order, failure

    def test_settles_first_bounded(self) -> None:
        order, failure = self.shoot("1")
        self.assertEqual([o[0] for o in order], ["settle", "frame"])
        self.assertEqual(order[0][1], F.FLOW_TAP_QUIET_MS)
        self.assertLessEqual(order[0][2], 1.0)
        self.assertTrue(failure["screenshot_settled"]["quiet"])

    def test_switch_off_is_todays_picture(self) -> None:
        order, failure = self.shoot("0")
        self.assertEqual((order, failure), ([("frame",)], {}))


class Payers(unittest.TestCase):
    def step(self, cmd: str, state: dict) -> "tuple[dict, list]":
        paid: list = []

        def pay(s: object, st: dict) -> dict:
            paid.append(st.pop("_pending_settle"))
            return {"paid_ms": 5, "quiet": True}

        with (
            patch.object(F, "_pay_pending_settle", side_effect=pay),
            patch.object(F, "_flow_step_strict", return_value={}),
        ):
            out = F.flow_step(None, {"cmd": cmd, "arg": {}}, Path("/tmp"), state)
        return out, paid

    def test_other_steps_pay(self) -> None:
        for cmd in (
            "inputText",
            "swipe",
            "takeScreenshot",
            "waitForAnimationToEnd",
            "pressKey",
            "copyTextFrom",
            "launchApp",
        ):
            out, paid = self.step(cmd, {"_pending_settle": (GEN, 0.0, "a", 0.0)})
            self.assertEqual(
                (len(paid), out.get("paid_settle", {}).get("paid_ms")), (1, 5), cmd
            )

    def test_polling_asserts_do_not_pay(self) -> None:
        for cmd in ("assertVisible", "assertNotVisible", "extendedWaitUntil"):
            state = {"_pending_settle": (GEN, 0.0, "a", 0.0)}
            out, paid = self.step(cmd, state)
            self.assertEqual((paid, "_pending_settle" in state), ([], True), cmd)

    def test_pay_seeds_with_the_first_effect_content_within_the_tap_limit(self) -> None:
        import time

        calls = []

        def fake_settle(
            s: object, ms: int, timeout: float, *, evidence: dict, same: object = None
        ) -> bool:
            calls.append((ms, timeout, same))
            evidence.update(
                counts={"missing": 0, "torn": 0, "restart": 0},
                last_sha="new",
                quiet_since=9.0,
            )
            return True

        state = {"_pending_settle": (GEN, time.monotonic() - 1.0, "mid", 4.0)}
        with (
            patch.object(F, "flow_settle", side_effect=fake_settle),
            patch.object(F, "_ui_generation", return_value=GEN),
        ):
            out = F._pay_pending_settle({}, state)
        self.assertTrue(out["quiet"])
        ms, timeout, same = calls[0]
        self.assertEqual((ms, same), (F.FLOW_TAP_QUIET_MS, ("mid", 4.0)))
        self.assertLess(timeout, F.FLOW_TAP_SETTLE_S - 0.9)
        self.assertEqual(state["_pixel_floor"], (GEN, "new", 9.0))
        self.assertNotIn("_pending_settle", state)

    def test_another_app_generation_pays_nothing(self) -> None:
        state = {"_pending_settle": (GEN, 0.0, "mid", 4.0)}
        with (
            patch.object(F, "flow_settle", side_effect=AssertionError("paid")),
            patch.object(F, "_ui_generation", return_value=("frames", "43")),
        ):
            self.assertEqual(F._pay_pending_settle({}, state)["paid_ms"], 0)


if __name__ == "__main__":
    unittest.main()
