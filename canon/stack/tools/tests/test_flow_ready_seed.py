"""The flow tap's ready wait counts the quiet the previous tap's settle proved, when its content is still on screen.

tapsplit 12-13 (MEASURED, lab, bench flow, ParityLab): a tab tap's ready wait took 270-356 ms to re-prove 250 ms of pixel quiet
that the previous tap's settle had already proved. The display keeps presenting unchanged frames, so neither the present-age
shortcut nor the present-time seed applies. The settle hands on its last content sha and the instant that content went quiet;
a first frame with the same content starts the window there. No device or runtime commands."""

import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from _scratch import run_folder_tmp, scratch_dir

run_folder_tmp()
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("FROSTLINE_HOME", str(Path(__file__).resolve().parents[2]))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="ready-seed-test-"))
import frostline_core as F  # noqa: E402


class Clock:
    def __init__(self, t: float = 0.0) -> None:
        self.t = t

    def monotonic(self) -> float:
        return self.t

    def time(self) -> float:
        return 100 + self.t

    def sleep(self, seconds: float) -> None:
        self.t = round(self.t + seconds, 8)


class ReadySeed(unittest.TestCase):
    W, H = 402, 874

    def settle(
        self,
        clock: Clock,
        screen: "list[bytes]",
        ms: int,
        *,
        same: "tuple[str, float] | None" = None,
        flip_at: "float | None" = None,
        pending_until: float = -1.0,
        min_s: float = 0.0,
    ) -> "tuple[bool, dict]":
        """flow_settle on frames that are screen[0], or screen[1] from flip_at on"""
        meta = {
            "quality": "valid",
            "source": {"present": [1, 2], "rgba": [3, 4]},
            "count": 1,
            "present_ns": 1,
            "seq_before": 2,
            "torn_attempts": 0,
        }

        def sample(s: object) -> "tuple[bytes, dict[str, object]]":
            return (
                screen[1] if flip_at is not None and clock.t >= flip_at else screen[0]
            ), dict(meta)

        evidence: dict = {}
        with (
            patch.object(F, "screen_size", lambda s=None, raw=None: (self.W, self.H)),
            patch.object(F, "animation_pending", lambda s: clock.t < pending_until),
        ):
            ok = F.flow_settle(
                {},
                ms,
                3,
                clock=clock,
                frame=sample,
                evidence=evidence,
                same=same,
                min_s=min_s,
            )
        return ok, evidence

    def screens(self) -> "tuple[bytes, bytes]":
        size = self.W * self.H * 4
        return bytes(size), bytes([255]) * size

    def tap_then_ready(
        self,
        after: "bytes | None" = None,
        pending_until: float = -1.0,
        seed: bool = True,
    ) -> float:
        """a tap's settle (its screen changes at 0.1 s), then the next ready wait at 0.6 s: how long the ready wait took"""
        old, new = self.screens()
        clock = Clock()
        ok, ev = self.settle(
            clock,
            [old, new],
            F.FLOW_TAP_QUIET_MS,
            flip_at=0.1,
            min_s=F.FLOW_FIRST_CHANGE_S,
        )
        self.assertIs(ok, True)
        self.assertEqual(
            ev["quiet_since"], 0.1
        )  # the content the settle left went quiet at its last change
        clock.t = 0.6
        start = clock.t
        ok, _ = self.settle(
            clock,
            [after if after is not None else new],
            int(F.TAP_QUIET_S * 1000),
            same=(ev["last_sha"], ev["quiet_since"]) if seed else None,
            pending_until=pending_until,
        )
        self.assertIs(ok, True)
        return clock.t - start

    def test_the_settled_content_still_on_screen_needs_no_new_quiet(self) -> None:
        self.assertLess(
            self.tap_then_ready(), 0.07
        )  # the first frame: quiet since 0.1 s, 0.5 s ago

    def test_without_the_seed_the_wait_proves_250_ms_again(self) -> None:
        self.assertGreaterEqual(
            self.tap_then_ready(seed=False), 0.25
        )  # today's wait (270-356 ms MEASURED)

    def test_other_content_is_no_seed(self) -> None:
        old, _ = self.screens()
        self.assertGreaterEqual(self.tap_then_ready(after=old), 0.25)

    def test_a_running_animation_still_holds_the_wait(self) -> None:
        self.assertGreaterEqual(
            self.tap_then_ready(pending_until=0.9), 0.3
        )  # QuartzCore animates with unchanged pixels

    def test_a_change_after_the_first_frame_restarts_the_window(self) -> None:
        old, new = self.screens()
        clock = Clock(1.0)
        # a seed only 100 ms old: the window is still open when the screen changes, and the change starts it again
        ok, _ = self.settle(
            clock,
            [new, old],
            250,
            same=(F.content_sha(new, w=self.W), 0.9),
            flip_at=1.05,
        )
        self.assertIs(ok, True)
        self.assertGreaterEqual(clock.t, 1.05 + 0.25)

    def test_the_tap_settle_hands_on_its_content_in_this_app_generation(self) -> None:
        def settle(s: object, *a: object, evidence: dict, **k: object) -> bool:
            evidence.update(
                counts={"missing": 0, "torn": 0, "restart": 0},
                last_sha="abc",
                quiet_since=12.5,
            )
            return True

        state: dict = {}
        with (
            patch.object(F, "flow_settle", side_effect=settle),
            patch.object(F, "_ui_generation", return_value=("frames", "42")),
        ):
            self.assertIs(F._settle_after_flow_tap({}, state), True)
        self.assertEqual(state["_pixel_floor"], (("frames", "42"), "abc", 12.5))


if __name__ == "__main__":
    unittest.main()
