"""lab 5 r9 (DOGFOOD-2 run-1 item 12; lab 4: 67 fixed waits left on screens that never settle): wait-stable on a screen
that keeps moving. --or-after answers ok with still: false and what moves, --region / --ignore choose what is watched,
--allow-moving sets how much may keep moving, and the timeout failure says what kept moving."""

import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from _scratch import scratch_dir

sys.dont_write_bytecode = True
TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-wsm-"))
sys.argv = ["frostline"]
import frostline_core as F  # noqa: E402

NT = F.TILE_COLS * F.TILE_ROWS
TOP = set(range(0, 36))  # the upper half: a map, a game scene


def menu(t):
    """the upper half animates forever (a different frame every sample), the lower half is still"""
    f = [0] * NT
    for i in TOP:
        f[i] = int(t * 1000) + i
    return f


def looping(t):
    """four frames that come back every 0.4 s, over the upper half"""
    f = [0] * NT
    phase = int(round(t * 10)) % 4
    for i in TOP:
        f[i] = phase + 1
    return f


def feed(frames, limit=6.0, step=0.05, **kw):
    w = F.ScreenWatch(None, 0.25, size=(402, 874), **kw)
    t = 0.0
    while t < limit:
        r = w.feed(t, frames(t))
        if r:
            return r, t, w
        t += step
    return None, t, w


class Watch(unittest.TestCase):
    def test_a_large_animation_never_settles_and_is_described(self):
        r, t, w = feed(menu)
        self.assertIsNone(r)
        m = w.moving()
        self.assertEqual(set(m["tiles"]), TOP)
        self.assertEqual(m["pct"], 50.0)
        self.assertEqual(
            F._tiles_rect(m["tiles"], size=(402, 874))[:2], [0, F.STATUS_ROWS]
        )
        self.assertIsNone(w.loop_ms())

    def test_ignoring_the_animation_settles(self):
        watch = set(range(NT)) - TOP
        r, t, w = feed(menu, watch=watch)
        self.assertEqual(r, {"still": True, "animating": None})
        self.assertLess(t, 0.4)
        self.assertFalse(w.changed)  # nothing that is watched changed

    def test_watching_only_the_still_part_settles_and_the_moving_part_does_not(self):
        self.assertTrue(feed(menu, watch=set(range(40, 72)))[0])
        self.assertIsNone(feed(menu, watch=set(range(0, 12)))[0])

    def test_allow_moving_lets_a_larger_share_keep_moving(self):
        self.assertIsNone(feed(menu)[0])  # 50 % > the default 12 %
        r, t, w = feed(menu, loop_share=0.6)
        self.assertTrue(r["still"])
        self.assertEqual(
            r["animating"][3], 6 * ((F.SCREEN_H - F.STATUS_ROWS) // F.TILE_ROWS)
        )
        self.assertGreaterEqual(t, F.LOOP_HOLD_S - 0.06)

    def test_a_loop_reports_its_period(self):
        r, t, w = feed(looping, step=0.1)
        self.assertIsNone(r)
        self.assertEqual(w.loop_ms(), 400)

    def test_whole_frame_hold_restarts_after_status_bar_change_and_missing_frame(self):
        # r7: the activity record; --full-frame counts the status rows, and no record never counts toward the hold
        clock = [0.0]

        def activity(_session):
            if clock[0] < 0.2:
                return {
                    "count": 1,
                    "ns": 0,
                    "box": (0, 0, 402, 874),
                    "served": 0,
                    "rasterized": 0,
                }
            if clock[0] < 0.4:
                return {
                    "count": 2,
                    "ns": 0,
                    "box": (300, 10, 60, 30),
                    "served": 0,
                    "rasterized": 0,
                }  # the status bar
            if clock[0] < 0.55:
                return None
            return {
                "count": 2,
                "ns": 0,
                "box": (300, 10, 60, 30),
                "served": 0,
                "rasterized": 0,
            }

        def sleep(seconds):
            clock[0] += seconds

        fake_time = SimpleNamespace(monotonic=lambda: clock[0], sleep=sleep)
        with (
            mock.patch.object(F, "time", fake_time),
            mock.patch.object(F, "screen_activity", side_effect=activity),
            mock.patch.object(F, "session_time_scale", return_value=1),
            mock.patch.object(F, "screen_size", return_value=(402, 874)),
            mock.patch.object(
                F, "frame_bytes", side_effect=AssertionError("wait-stable read pixels")
            ),
        ):
            out = F.watch_screen({}, 0.5, 2, loops=False, full_frame=True)
        self.assertTrue(out["settled"])
        self.assertEqual(out["changes"], 1)
        self.assertGreaterEqual(out["wall_ms"], 1050)
        base = bytes(F.FB_BYTES)
        changed = bytes([1]) + base[1:]
        self.assertEqual(F.tile_hashes(base), F.tile_hashes(changed))
        self.assertNotEqual(
            F.tile_hashes(base, full_frame=True),
            F.tile_hashes(changed, full_frame=True),
        )

    def test_tiles_in_a_rectangle(self):
        self.assertEqual(
            F.tiles_in([0, 0, F.SCREEN_W, F.SCREEN_H], size=(402, 874)), set(range(NT))
        )
        th = (F.SCREEN_H - F.STATUS_ROWS) // F.TILE_ROWS
        self.assertEqual(
            F.tiles_in([0, F.STATUS_ROWS, F.SCREEN_W, th], size=(402, 874)),
            set(range(F.TILE_COLS)),
        )
        self.assertEqual(F.tiles_in([1, F.STATUS_ROWS + 1, 2, 2], size=(402, 874)), {0})
        self.assertEqual(
            F.tiles_in([0, 0, 402, 50], size=(402, 874)), set()
        )  # the status bar is never watched


if __name__ == "__main__":
    unittest.main()
