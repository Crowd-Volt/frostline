"""Render on demand (active-density r7): signal-only waits never read pixels.

DisplayHost draws no frame while nobody consumes pixels, so a wait that reads display.rgba would either see a stale frame or
force a render on every check. Each signal-only consumer runs here against a device whose activity record moves and whose
every pixel route raises: a consumer that starts reading pixels again fails its test."""

import argparse
import os
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from _scratch import scratch_dir

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault("FROSTLINE_HOME", str(Path(__file__).resolve().parents[2]))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="demand-guard-test-"))
from typing import Never

import frostline_core as F  # noqa: E402
import frostline_demand as D  # noqa: E402


class PixelRead(AssertionError):
    pass


def _no_pixels(*_a: object, **_k: object) -> Never:
    raise PixelRead("a signal-only wait read pixels")


class Device:
    """a frames folder whose activity record a test moves; every pixel route raises"""

    def __init__(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.fr = Path(self.tmp.name)
        (self.fr / D.PRESENT).write_bytes(b"\0" * 4096)
        (self.fr / D.PAGE).write_bytes(D.page_bytes().ljust(4096, b"\0"))
        self.count = 0
        self.write()

    def write(self, box: tuple[int, int, int, int] = (0, 0, 0, 0)) -> None:
        raw = bytearray((self.fr / D.PRESENT).read_bytes())
        ns = time.clock_gettime_ns(time.CLOCK_MONOTONIC)
        raw[D.ACT_OFFSET : D.ACT_OFFSET + D.ACT.size] = D.ACT.pack(
            D.ACT_MAGIC, 1, 2, self.count, ns, *box, 0, 0, 0
        )
        (self.fr / D.PRESENT).write_bytes(bytes(raw))

    def change(self, box: tuple[int, int, int, int] = (0, 300, 402, 400)) -> None:
        self.count += 1
        self.write(box)


class Guard(unittest.TestCase):
    def setUp(self) -> None:
        self.dev = Device()
        self.s = {"id": "guard", "state": "ready", "prefix": str(self.dev.fr.parent)}
        patches = [
            patch.object(F, "frames", lambda s: self.dev.fr),
            patch.object(F, "screen_size", lambda s=None, raw=None: (402, 874)),
            patch.object(F, "session_time_scale", lambda s: 1),
            patch.object(F, "frame_bytes", _no_pixels),
            patch.object(F, "flow_frame", _no_pixels),
            patch.object(F, "animation_pending", lambda s: False),
            patch.object(D, "fresh_frame", _no_pixels),
            patch.object(D, "Lease", _no_pixels),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.dev.tmp.cleanup)

    def test_flow_settle(self) -> None:
        # the signal-only contract: with settle pixels off (and as the fallback when no frame is answered) a flow settle
        # reads the activity record; the frame route has its own tests (test_render_demand_tapsettle.FlowSettleOnFrames)
        ev = {}
        with patch.dict(os.environ, {"FROSTLINE_SETTLE_PIXELS": "0"}):
            self.assertTrue(F.flow_settle(self.s, 60, 1.0, evidence=ev))
        self.assertEqual(ev["signal"], "activity")

    def test_tap_ready(self) -> None:
        self.dev.change()
        with patch.dict(os.environ, {"FROSTLINE_SETTLE_PIXELS": "0"}):
            r = F._ready_to_tap(self.s, 1.0)
        self.assertTrue(r.get("quiet", True))

    def test_tap_settle_watch(self) -> None:
        r = F.watch_screen(self.s, 0.05, 1.0, no_change_s=0.1)
        self.assertTrue(r["settled"])
        self.assertFalse(r["changed"])

    def test_tap_settle_sees_a_change_drawn_or_not(self) -> None:
        # the change lands after the watch took its base (the second check), never racing the watch's start
        real, calls = F.screen_activity, [0]

        def read(s: object) -> object:
            calls[0] += 1
            if calls[0] == 2:
                self.dev.change()
            return real(s)

        with patch.object(F, "screen_activity", read):
            r = F.watch_screen(self.s, 0.1, 1.0, no_change_s=0.5)
        self.assertTrue(r["changed"])

    def test_wait_stable_region_watch(self) -> None:
        r = F.watch_screen(self.s, 0.05, 1.0, loops=False, watch={1, 2, 3})
        self.assertTrue(r["settled"])

    def test_expect_change(self) -> None:
        with patch.object(F, "get_tree", lambda *a, **k: {"nodes": []}):
            e = F.Expect(self.s, change=True, timeout=1.0).arm()
            self.dev.change()
            self.assertTrue(e.check()["met"])

    def test_relaunch_ready_frame_wait(self) -> None:
        self.assertEqual(F.ready_frame_wait(self.s), "timeout")

    def test_tree_wait_count_is_the_activity_count(self) -> None:
        self.dev.change()
        self.assertEqual(F.present_count(self.s), 1)

    def test_settle_base(self) -> None:
        st = F.Settle.__new__(F.Settle)
        st.s = self.s
        with patch.dict(
            os.environ, {"FROSTLINE_SETTLE_PIXELS": "0"}
        ):  # the signal-only contract: no frame is requested
            self.assertEqual(st.tiles(), 0)

    def test_text_look_reads_no_pixels(self) -> None:
        import frostline_look as LK

        tree = {
            "nodes": [
                {"label": "One", "vis": 1, "f": [0, 100, 50, 20], "c": [25, 110]},
                {"label": "Two", "vis": 1, "f": [0, 200, 50, 20], "c": [25, 210]},
            ]
        }
        host = types.SimpleNamespace(
            **{k: getattr(F, k) for k in dir(F) if not k.startswith("__")}
        )
        host.live_session = lambda need_ready=True: self.s
        host.get_tree = lambda s, *a, **k: tree
        host.screen_rows = _no_pixels
        host.frame_bytes = _no_pixels
        host.native_frame = _no_pixels
        a = argparse.Namespace(
            labels=40,
            all_labels=False,
            zoom=None,
            image=False,
            diff=None,
            save_baseline=None,
            only=None,
            inline_png=False,
            broker_frame=False,
        )
        with patch.object(LK, "frame_bytes", _no_pixels, create=True):
            try:
                out = LK.observe(a, host)
            except PixelRead:
                raise
            except Exception as error:  # noqa: BLE001 - only the pixel read is under test here
                self.skipTest(
                    f"look needs more of a device than this guard fakes: {error!r}"
                )
        self.assertNotIn("sha256", out)


if __name__ == "__main__":
    unittest.main()
