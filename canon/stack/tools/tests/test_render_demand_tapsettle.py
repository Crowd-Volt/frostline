"""Render on demand (#1261), r8 parity2 A/B: a tap that settles reads pixels (a pixel lease from before the input until the settle
ends); the signal-only settle stays as the fallback and never calls a running animation settled.

a private note: tap medians were 2.0-2.2 s against stock's 1.35-1.66 s (the activity settle ends when QuartzCore's
animation ends, the pixel settle at the last visible change), and a spinner screen read settled while it still moved."""

import argparse
import contextlib
import os
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Callable, Mapping
from itertools import count
from pathlib import Path
from typing import Any
from unittest import mock

from _scratch import scratch_dir

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="demand-tap-test-"))

import frostline_core as F  # noqa: E402
import frostline_demand as D  # noqa: E402
from test_render_demand_review1261 import Frames  # noqa: E402

W, H = 402, 874


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.dev = Frames()
        self.addCleanup(self.dev.close)
        self.fr = self.dev.fr
        self.s = {"id": "tap", "state": "ready", "frames": str(self.fr)}
        for p in (
            mock.patch.object(F, "screen_size", lambda s=None, raw=None: (W, H)),
            mock.patch.object(F, "session_time_scale", lambda s: 1),
        ):
            p.start()
            self.addCleanup(p.stop)

    def pending(self, value: bool) -> None:
        (self.fr / "animation-pending").write_bytes(b"1\n" if value else b"0\n")

    def advance(self, box: tuple[int, int, int, int] = (0, 300, 402, 100)) -> None:
        a = D.activity(self.fr)
        assert a is not None
        self.dev.record(count=a["count"] + 1, ns=2, box=box)


class SpinnerNeverSettles(Base):
    """r8: `tap` on a screen that starts a UIActivityIndicatorView settled in 0.73 s with no `animating` region while the
    spinner kept moving: QuartzCore ran an animation (animation-pending 1) that sent the host no updates to prove it moved"""

    def test_a_running_animation_that_sends_no_updates_does_not_read_as_still(
        self,
    ) -> None:
        self.pending(True)
        t0 = time.monotonic()
        r = F._watch_screen_activity(self.s, 0.1, 0.6, no_change_s=0.2)
        self.assertFalse(r["settled"], r)
        self.assertIn("animation", r.get("uncertain", ""))
        self.assertGreaterEqual(
            time.monotonic() - t0, 0.55
        )  # it held to the deadline, it did not settle early

    def test_the_same_screen_without_an_animation_settles_at_once(self) -> None:
        self.pending(False)
        r = F._watch_screen_activity(self.s, 0.1, 2.0, no_change_s=0.2)
        self.assertTrue(r["settled"], r)

    def test_a_missing_pending_file_is_no_animation(self) -> None:
        r = F._watch_screen_activity(self.s, 0.1, 2.0, no_change_s=0.2)
        self.assertTrue(r["settled"], r)

    def test_a_pending_animation_that_ends_settles_after_it(self) -> None:
        self.pending(True)
        threading.Timer(0.3, self.pending, args=(False,)).start()
        t0 = time.monotonic()
        r = F._watch_screen_activity(self.s, 0.1, 3.0, no_change_s=0.2)
        self.assertTrue(r["settled"], r)
        self.assertGreaterEqual(time.monotonic() - t0, 0.3)

    def test_a_proven_loop_in_a_small_box_still_lets_the_wait_end(self) -> None:
        self.pending(True)
        box = (180, 400, 40, 40)
        stop = threading.Event()

        def spin() -> None:
            while not stop.is_set():
                self.advance(box)
                time.sleep(0.15)

        t = threading.Thread(target=spin, daemon=True)
        t.start()
        self.addCleanup(t.join, 2)
        self.addCleanup(stop.set)
        r = F._watch_screen_activity(self.s, 0.2, 4.0, no_change_s=0.3)
        stop.set()
        self.assertTrue(
            r["settled"] and r["animating"], r
        )  # reported as an animation region, not as a still screen

    def test_a_tap_on_the_spinner_screen_says_so(self) -> None:
        # the whole verb: Settle.finish reports settled false on this screen, never "settled: true" without a region
        self.pending(True)
        st = F.Settle.__new__(F.Settle)
        st.s, st.n, st.limit, st.base = self.s, 1, 1.2, F.present_count(self.s)
        got = F.watch_screen(
            self.s,
            F.SETTLE_QUIET_S,
            st.limit,
            base=st.base,
            no_change_s=F.SETTLE_NO_CHANGE_S,
        )
        self.assertFalse(got["settled"], got)


class FlowSettleNeverCallsARunningAnimationStill(Base):
    def test_a_running_animation_that_sends_no_updates_holds_the_flow_wait(
        self,
    ) -> None:
        self.pending(True)
        ev: dict[str, object] = {}
        self.assertFalse(F._flow_settle_activity(self.s, 100, 0.6, evidence=ev))
        self.assertEqual(ev["reason"], "animation-running")

    def test_the_same_screen_without_an_animation_is_still(self) -> None:
        self.pending(False)
        ev: dict[str, object] = {}
        self.assertTrue(F._flow_settle_activity(self.s, 100, 2.0, evidence=ev))
        self.assertEqual(ev["reason"], "quiet")


class PixelSettleAsksPerPoll(Base):
    """r9: render during the settle ate the CPU saving (B 0.63 against stock's 0.70 cores per device bursty, 1.30 against 0.96
    nonstop at 4 devices): a held lease draws every frame (60 a second). The settle now asks DisplayHost for one frame per
    poll, at most SETTLE_PIXEL_HZ a second: nothing is drawn before it, between its polls or after the decision."""

    def setUp(self) -> None:
        super().setUp()
        (self.fr / "display.rgba").write_bytes(bytes(W * H * 4))
        p = mock.patch.object(F, "frames", lambda s: self.fr)
        p.start()
        self.addCleanup(p.stop)

    def requests(self) -> int:
        return self.dev.head()[1]

    def frames_feed(self, sequence: list[bytes]) -> Callable[[object], bytes]:
        """frame_bytes returns the next frame of the sequence every call, then the last one for good"""
        seq = list(sequence)

        def read(s: object) -> bytes:
            return seq.pop(0) if len(seq) > 1 else seq[0]

        return read

    def test_the_render_rate_is_a_small_constant(self) -> None:
        self.assertLessEqual(F.SETTLE_PIXEL_HZ, 20)
        self.assertGreaterEqual(
            F.SETTLE_PIXEL_HZ, 12
        )  # the 0.25 s quiet window still sees at least three samples
        self.assertGreaterEqual(F.SETTLE_QUIET_S * F.SETTLE_PIXEL_HZ, 3)

    def test_a_still_screen_costs_at_most_the_rate_cap_in_requested_frames(
        self,
    ) -> None:
        self.dev.serve()
        t0 = time.monotonic()
        r = F.watch_screen(
            self.s, 0.25, 1.2, no_change_s=5.0, pixels=True
        )  # nothing changes: it runs to its limit
        took = time.monotonic() - t0
        self.assertEqual(r.get("signal"), "pixels", r)
        self.assertLessEqual(
            self.requests(), F.SETTLE_PIXEL_HZ * took + 3
        )  # the cap, with the first and last poll
        self.assertGreaterEqual(self.requests(), 5)  # and it did look
        self.assertGreaterEqual(
            r["frames"], 5
        )  # the result says how many frames the settle looked at

    def test_nothing_is_asked_for_or_held_once_the_settle_has_decided(self) -> None:
        self.dev.serve()
        F.watch_screen(self.s, 0.1, 2.0, no_change_s=0.2, pixels=True)
        asked = self.requests()
        time.sleep(0.3)
        self.assertEqual(self.requests(), asked)  # no further request
        self.assertEqual(
            self.dev.head()[2], 0
        )  # and no lease beat: DisplayHost has nothing to draw for this device
        self.assertFalse(D.leased(self.fr))

    def test_no_pixels_are_asked_for_unless_the_caller_says_so(self) -> None:
        self.dev.serve()
        r = F.watch_screen(self.s, 0.1, 2.0, no_change_s=0.3)
        self.assertEqual(r.get("signal"), "activity")
        self.assertEqual(self.requests(), 0)

    def test_the_switch_keeps_every_settle_on_the_activity_signal(self) -> None:
        self.dev.serve()
        with mock.patch.dict(os.environ, {"FROSTLINE_SETTLE_PIXELS": "0"}):
            r = F.watch_screen(self.s, 0.1, 2.0, no_change_s=0.3, pixels=True)
        self.assertEqual(r.get("signal"), "activity")
        self.assertEqual(self.requests(), 0)

    def test_the_pixel_settle_ends_when_the_pixels_stop_not_when_the_animation_does(
        self,
    ) -> None:
        # r8: the sheet's pixels stopped at ~0.9 s while QuartzCore reported its spring for ~1.6 s: stock ends at the pixels
        self.pending(True)  # QuartzCore still reports an animation ...
        a, b = bytes(W * H * 4), bytes([9]) * (W * H * 4)
        calls = [0]

        def read(s: object) -> bytes:
            calls[0] += 1
            return (
                a if calls[0] < 4 else b
            )  # ... but the screen changed once and then stood still

        t0 = time.monotonic()
        with mock.patch.object(F, "frame_bytes", read):
            r = F.watch_screen(self.s, 0.2, 5.0, no_change_s=0.7, pixels=True)
        self.assertEqual(r.get("signal"), "pixels", r)
        self.assertTrue(r["settled"] and r["changed"], r)
        self.assertLess(time.monotonic() - t0, 1.4)

    def test_a_spinner_in_the_pixels_is_a_loop_or_not_settled_never_still(self) -> None:
        frames = []
        for i in range(60):
            raw = bytearray(W * H * 4)
            y = 400 * W * 4 + 180 * 4 + (i % 4) * 4000
            raw[y : y + 200] = (
                bytes([255]) * 200
            )  # a small region cycling through four states
            frames.append(bytes(raw))
        count = [-1]

        def read(s: object) -> bytes:
            count[0] += 1
            return frames[count[0] % len(frames)]

        with mock.patch.object(F, "frame_bytes", read):
            r = F.watch_screen(self.s, 0.2, 4.0, no_change_s=0.7, pixels=True)
        self.assertEqual(r.get("signal"), "pixels", r)
        self.assertTrue(r["animating"] or not r["settled"], r)

    def test_a_frame_that_is_never_answered_falls_back_to_the_activity_signal(
        self,
    ) -> None:
        with mock.patch.object(
            F, "SETTLE_FRAME_TIMEOUT_S", 0.05
        ):  # nobody serves the page
            t0 = time.monotonic()
            r = F.watch_screen(self.s, 0.1, 2.0, no_change_s=0.3, pixels=True)
        self.assertEqual(r.get("signal"), "activity", r)
        self.assertLess(time.monotonic() - t0, 1.5)

    def test_a_host_that_stops_answering_hands_over_after_four_misses(self) -> None:
        reads = [0]

        def read(s: object) -> bytes | None:
            reads[0] += 1
            return bytes(W * H * 4) if reads[0] <= 2 else None

        with mock.patch.object(F, "frame_bytes", read):
            r = F.watch_screen(self.s, 0.2, 3.0, no_change_s=5.0, pixels=True)
        self.assertEqual(r.get("signal"), "activity", r)
        self.assertLessEqual(reads[0], 2 + 4 + 1)


class ServedUnchanged(Base):
    """r10: how DisplayHost answered a settle's frame requests (display.present + 256): by a raster, or without one because the
    damage was empty and the framebuffer already held the tree. The settle result reports both for its own frames."""

    def setUp(self) -> None:
        super().setUp()
        (self.fr / "display.rgba").write_bytes(bytes(W * H * 4))
        p = mock.patch.object(F, "frames", lambda s: self.fr)
        p.start()
        self.addCleanup(p.stop)

    def settle_with_answers(self, answer_as: str) -> dict[str, Any]:
        stats = D.stats(self.fr)
        counts = {key: stats[key] if stats else 0 for key in ("rendered", "unchanged")}
        fresh_frame = D.fresh_frame

        def fresh(frames: D.PathLike, timeout: float | None = None) -> dict[str, Any]:
            elapsed = 0.0

            def answer(delay: float) -> None:
                nonlocal elapsed
                elapsed += delay
                counts[answer_as] += 1
                self.dev.answers(**counts)
                self.dev.record(count=1, ns=1, served=self.dev.head()[1])

            return fresh_frame(frames, timeout, sleep=answer, clock=lambda: elapsed)

        # Drive the real demand page and settle loop without depending on host scheduling.
        samples = count(0.0, 0.125)
        with mock.patch.object(D, "fresh_frame", side_effect=fresh):
            return F.watch_screen(
                self.s,
                0.25,
                1.0,
                no_change_s=5.0,
                pixels=True,
                read_time=lambda: next(samples),
                wait=lambda _: None,
            )

    def test_the_stats_record_is_read(self) -> None:
        self.assertIsNone(D.stats(self.fr))
        self.dev.answers(rendered=4, unchanged=9)
        self.assertEqual(
            D.stats(self.fr), {"rendered": 4, "unchanged": 9, "requests": 13}
        )

    def test_the_settle_result_says_how_its_frames_were_answered(self) -> None:
        self.dev.answers(
            rendered=100, unchanged=100
        )  # earlier traffic is not this settle's
        r = self.settle_with_answers("unchanged")
        self.assertEqual(r.get("signal"), "pixels", r)
        self.assertGreaterEqual(r["frames_served_unchanged"], 4, r)
        self.assertEqual(r["frames_rendered"], 0, r)

    def test_rendered_frames_are_counted_as_rendered(self) -> None:
        r = self.settle_with_answers("rendered")
        self.assertGreaterEqual(r["frames_rendered"], 4, r)
        self.assertEqual(r["frames_served_unchanged"], 0, r)

    def test_an_older_display_host_reports_no_split(self) -> None:
        self.dev.serve()  # answers, writes no stats record
        r = F.watch_screen(self.s, 0.25, 0.8, no_change_s=5.0, pixels=True)
        self.assertNotIn("frames_rendered", r)
        self.assertNotIn("frames_served_unchanged", r)

    def test_an_answer_without_a_raster_is_accepted_only_for_the_hosts_own_request(
        self,
    ) -> None:
        # the answer is the record's served counter reaching the host's own request number, as for a rendered frame
        self.dev.answers(
            unchanged=50
        )  # a forged or old stats record changes nothing about when a frame counts as answered
        self.dev.record(count=1, ns=1, served=3)
        r = D.fresh_frame(self.fr, timeout=0.1)
        self.assertFalse(r["served"], r)  # served 3 is not an answer to request 4


class Sampler:
    """a scripted flow_frame that counts its calls"""

    def __init__(self, sequence: Callable[[int], bytes]) -> None:
        self.sequence, self.calls = sequence, [0]

    def __call__(self, s: Mapping[str, object]) -> tuple[bytes | None, dict[str, Any]]:
        n = self.calls[0] = self.calls[0] + 1
        meta = {
            "quality": "valid",
            "source": {"present": [1, 2], "rgba": [3, 4]},
            "count": n,
            "present_ns": 1_000_000_000 + n,
            "seq_before": 2,
            "torn_attempts": 0,
        }
        return self.sequence(n), meta


class FlowSettleOnFrames(Base):
    """main's flow settle (#1377: pixel quiet with a caret/loop mask) on render on demand: the same mechanism as a tap's settle.
    One requested frame per poll (flow_frame asks DisplayHost), the mask applied to those frames, and the activity record (with
    the animation-pending hold) when no frame is answered."""

    BASE = bytes(W * H * 4)

    def frame_with(
        self, box: tuple[int, int, int, int] | None, value: int = 255
    ) -> bytes:
        raw = bytearray(self.BASE)
        if box is not None:
            x, y, w, h = box
            for row in range(y, y + h):
                start = (row * W + x) * 4
                raw[start : start + w * 4] = bytes([value]) * (w * 4)
        return bytes(raw)

    def sampler(self, sequence: Callable[[int], bytes]) -> Sampler:
        """flow_frame's answer for frame n of a scripted screen: a valid frame with a moving present count"""
        return Sampler(sequence)

    def settle(
        self, sample: Sampler, ms: int = 400, timeout: float = 2.5
    ) -> tuple[bool, dict[str, Any]]:
        ev: dict[str, Any] = {}
        got = F.flow_settle(self.s, ms, timeout, evidence=ev, frame=sample)
        return got, ev

    def test_a_blinking_caret_settles_and_is_masked_on_requested_frames(self) -> None:
        caret = (100, 400, 2, 30)  # a thin box, on and off every sample
        sample = self.sampler(lambda n: self.frame_with(caret if n % 2 else None))
        got, ev = self.settle(sample)
        self.assertTrue(got, ev)
        self.assertEqual(ev["masked"]["why"], "thin blinking region (text caret)")

    def test_a_looping_thin_region_is_masked_the_way_the_pixel_settle_masks_it(
        self,
    ) -> None:
        states = [
            (50, 300, 3, 20),
            (50, 300, 3, 40),
        ]  # a thin marker that alternates in place
        sample = self.sampler(lambda n: self.frame_with(states[n % 2]))
        got, ev = self.settle(sample)
        self.assertTrue(got, ev)
        self.assertIn("masked", ev)
        self.assertLessEqual(ev["masked"]["bounds"][3] - ev["masked"]["bounds"][1], 64)

    def test_a_spinner_never_settles_early(self) -> None:
        states = [
            (180, 400, 40, 40),
            (190, 410, 20, 20),
            (180, 400, 40, 20),
            (200, 420, 20, 20),
        ]
        sample = self.sampler(
            lambda n: self.frame_with(states[n % 4], value=60 * (n % 4 + 1))
        )
        t0 = time.monotonic()
        got, ev = self.settle(sample, ms=400, timeout=1.5)
        self.assertFalse(got, ev)
        self.assertNotEqual(ev["reason"], "quiet")
        self.assertGreaterEqual(time.monotonic() - t0, 1.4)  # it held to the deadline

    def test_a_still_screen_settles_after_the_quiet_window(self) -> None:
        sample = self.sampler(lambda n: self.BASE)
        t0 = time.monotonic()
        got, ev = self.settle(sample, ms=300, timeout=2.0)
        self.assertTrue(got, ev)
        self.assertLess(time.monotonic() - t0, 1.0)

    def test_the_default_sampler_asks_for_a_frame_per_poll_and_never_reads_the_file_itself(
        self,
    ) -> None:
        sample = self.sampler(lambda n: self.BASE)
        with (
            mock.patch.object(F, "flow_frame", sample),
            mock.patch.object(F, "frames", lambda s: self.fr),
            mock.patch.object(F, "screen_size", lambda s=None, raw=None: (W, H)),
        ):
            t0 = time.monotonic()
            ev: dict[str, Any] = {}
            got = F.flow_settle(self.s, 400, 2.0, evidence=ev)
            took = time.monotonic() - t0
        self.assertTrue(got, ev)
        self.assertLessEqual(sample.calls[0], F.SETTLE_PIXEL_HZ * took + 2)
        self.assertNotIn(
            "signal", ev
        )  # the pixel wait (the activity wait names its signal)
        self.assertFalse(
            (self.fr / "display.rgba").exists()
        )  # nothing here reads the file: flow_frame is the only reader

    def test_frames_that_are_not_answered_fall_back_to_the_activity_record(
        self,
    ) -> None:
        def nothing(s: object) -> tuple[None, dict[str, object]]:
            return None, {
                "quality": "render-unanswered",
                "source": None,
                "producer_health": "unknown",
                "torn_attempts": 0,
            }

        with (
            mock.patch.object(F, "flow_frame", nothing),
            mock.patch.object(F, "frames", lambda s: self.fr),
            mock.patch.object(F, "screen_size", lambda s=None, raw=None: (W, H)),
        ):
            ev: dict[str, Any] = {}
            got = F.flow_settle(self.s, 200, 2.0, evidence=ev)
        self.assertTrue(got, ev)  # the record is quiet
        self.assertEqual(ev["signal"], "activity")

    def test_the_fallback_still_holds_while_an_animation_runs(self) -> None:
        (self.fr / "animation-pending").write_bytes(b"1\n")

        def nothing(s: object) -> tuple[None, dict[str, object]]:
            return None, {
                "quality": "render-unanswered",
                "source": None,
                "producer_health": "unknown",
                "torn_attempts": 0,
            }

        with (
            mock.patch.object(F, "flow_frame", nothing),
            mock.patch.object(F, "frames", lambda s: self.fr),
            mock.patch.object(F, "screen_size", lambda s=None, raw=None: (W, H)),
        ):
            ev: dict[str, Any] = {}
            got = F.flow_settle(self.s, 200, 1.2, evidence=ev)
        self.assertFalse(got, ev)
        self.assertEqual(ev["reason"], "animation-running")

    def test_the_switch_keeps_a_flow_settle_on_the_activity_record(self) -> None:
        sample = self.sampler(lambda n: self.BASE)
        with (
            mock.patch.dict(os.environ, {"FROSTLINE_SETTLE_PIXELS": "0"}),
            mock.patch.object(F, "flow_frame", sample),
            mock.patch.object(F, "frames", lambda s: self.fr),
        ):
            ev: dict[str, Any] = {}
            F.flow_settle(self.s, 200, 1.0, evidence=ev)
        self.assertEqual(sample.calls[0], 0)
        self.assertEqual(ev["signal"], "activity")


class SettleBase(Base):
    def setUp(self) -> None:
        super().setUp()
        (self.fr / "display.rgba").write_bytes(bytes(W * H * 4))
        p = mock.patch.object(F, "frames", lambda s: self.fr)
        p.start()
        self.addCleanup(p.stop)

    def settle(self) -> F.Settle:
        st = F.Settle.__new__(F.Settle)
        st.s, st.verify, st.clock_rect = self.s, False, None
        return st

    def test_the_base_is_a_tile_list_when_a_frame_is_answered_and_a_count_when_not(
        self,
    ) -> None:
        st = self.settle()
        with mock.patch.object(F, "SETTLE_FRAME_TIMEOUT_S", 0.05):
            self.assertIsInstance(st.tiles(), int)
        self.dev.serve()
        self.assertIsInstance(st.tiles(), list)
        with mock.patch.dict(os.environ, {"FROSTLINE_SETTLE_PIXELS": "0"}):
            self.assertIsInstance(st.tiles(), int)

    def test_settle_wanted_matches_what_from_args_does(self) -> None:
        self.assertTrue(F.Settle.wanted(argparse.Namespace(cmd="tap", no_wait=False)))
        self.assertFalse(F.Settle.wanted(argparse.Namespace(cmd="tap", no_wait=True)))
        self.assertFalse(
            F.Settle.wanted(argparse.Namespace(cmd="status", no_wait=False))
        )

    def test_no_lease_is_held_around_a_tap_any_more(self) -> None:
        text = (TOOLS / "frostline_core.py").read_text()
        self.assertNotIn("tap_lease", text)
        body = text[text.index("    def verified_wait(self") :]
        finish = body[body.index("    def finish(self, out") :]
        self.assertIn(
            "SETTLE_NO_CHANGE_S, pixels=True)",
            finish[: finish.index("moving = w['animating']")],
        )
        self.assertIn("pixels=True)", body[: body.index("    def finish(self, out")])

    def test_wait_stable_asks_for_pixels_and_holds_no_lease(self) -> None:
        seen: dict[str, object] = {}

        def watch(
            s: object, quiet: float, limit: float, **kw: object
        ) -> dict[str, object]:
            seen.update(kw, leased=D.leased(self.fr))
            return {
                "settled": True,
                "changed": False,
                "changes": 0,
                "app_ms": 1,
                "wall_ms": 1,
                "animating": None,
            }

        a = argparse.Namespace(
            ms=500,
            timeout=15,
            whole=False,
            or_after=None,
            region=None,
            ignore=None,
            allow_moving=None,
        )
        with (
            mock.patch.object(F, "live_session", lambda *x, **k: self.s),
            mock.patch.object(F, "watch_screen", watch),
            mock.patch.object(F, "get_tree", lambda s: {"nodes": []}),
            mock.patch.object(F, "frame_bytes", lambda s: b"x"),
            contextlib.suppress(F.Fail),
        ):
            F.cmd_wait_stable(a)
        self.assertIs(seen["pixels"], True)
        self.assertIs(seen["leased"], False)

    def test_a_lease_still_costs_a_render_only_while_it_is_held(self) -> None:
        # record and UI tests keep the lease; it lets go of DisplayHost's clock at once (beat 0)
        self.dev.serve()
        with D.Lease(self.fr, beat_s=0.05):
            self.assertGreaterEqual(self.dev.head()[2], 1)
        self.assertEqual(self.dev.head()[2], 0)


class XctestSuiteEnd(unittest.TestCase):
    """r8 E-sanity: the UI test method passed (and the screenshot was captured) but the CLI waited out the bound because no
    `Test Suite 'All tests' passed` line came: every selected case already had its result"""

    def run_watch(
        self, log: str, expect: list[str], quiet_s: float = 0.0
    ) -> tuple[str, bool]:
        import frostline_test as ft

        with tempfile.TemporaryDirectory() as td:
            run = Path(td)
            with (
                mock.patch.object(ft, "logs", lambda app_run: log),
                mock.patch.object(ft, "_proc_start", lambda pid: None),
                mock.patch.object(ft, "CASES_DONE_GRACE_S", quiet_s),
                mock.patch.object(ft.time, "sleep", lambda s: None),
            ):
                stop = ft.watch(
                    run,
                    lambda: True,
                    time.time() + 0.3,
                    test_hang=0,
                    stall=0,
                    expect=expect,
                )
            return stop, (run / "xct-stop").exists()

    LOG = (
        "launched actual-child pid=4242\n"
        "Test Case '-[R8UITests testDisplayScreenshot]' started.\n"
        "Test Case '-[R8UITests testDisplayScreenshot]' passed (5.727 seconds).\n"
    )

    def test_every_selected_case_reported_but_no_suite_line_ends_the_run_as_suite(
        self,
    ) -> None:
        stop, touched = self.run_watch(self.LOG, ["R8UITests/testDisplayScreenshot"])
        self.assertEqual(stop, "suite")
        self.assertTrue(touched)

    def test_a_case_still_missing_keeps_waiting_for_the_bound(self) -> None:
        stop, _ = self.run_watch(
            self.LOG, ["R8UITests/testDisplayScreenshot", "R8UITests/testTwo"]
        )
        self.assertEqual(stop, "bound")

    def test_a_case_that_started_and_has_no_result_is_not_done(self) -> None:
        log = "launched actual-child pid=4242\nTest Case '-[R8UITests testOne]' started.\n"
        stop, _ = self.run_watch(log, ["R8UITests/testOne"])
        self.assertEqual(stop, "bound")

    def test_the_grace_period_is_waited_before_the_run_is_ended(self) -> None:
        stop, _ = self.run_watch(
            self.LOG, ["R8UITests/testDisplayScreenshot"], quiet_s=3600.0
        )
        self.assertEqual(stop, "bound")

    def test_no_expected_list_changes_nothing(self) -> None:
        import frostline_test as ft

        with tempfile.TemporaryDirectory() as td:
            with (
                mock.patch.object(ft, "logs", lambda app_run: self.LOG),
                mock.patch.object(ft, "_proc_start", lambda pid: None),
                mock.patch.object(ft.time, "sleep", lambda s: None),
            ):
                self.assertEqual(
                    ft.watch(
                        Path(td), lambda: True, time.time() - 1, test_hang=0, stall=0
                    ),
                    "bound",
                )


if __name__ == "__main__":
    unittest.main()
