"""Render on demand (active-density r7): signal-only waits never read pixels.

DisplayHost draws no frame while nobody consumes pixels, so a wait that reads display.rgba would either see a stale frame or
force a render on every check. Each signal-only consumer runs here against a device whose activity record moves and whose
every pixel route raises: a consumer that starts reading pixels again fails its test."""

import os
import sys
import tempfile
import time
import unittest
from collections.abc import Mapping, Sequence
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
        # the signal-only contract: with settle pixels off, and when no frame is answered, the activity record judges alone; with
        # them the picture does (ExpectChangeByThePicture)
        with (
            patch.object(F, "get_tree", lambda *a, **k: {"nodes": []}),
            patch.dict(os.environ, {"FROSTLINE_SETTLE_PIXELS": "0"}),
        ):
            e = F.Expect(self.s, change=True, timeout=1.0).arm()
            self.dev.change()
            self.assertTrue(e.check()["met"])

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


GLASS = (0, 13, 402, 861)  # a tab bar's glass, which moves under every touch
W, H = 402, 874
SAVE = {
    "i": 1,
    "vis": True,
    "label": "Save",
    "cls": "UILabel",
    "c": [90, 300],
    "f": [70, 290, 40, 20],
}


def picture(*spots: tuple[int, int]) -> bytes:
    """a white screen with a black 4 by 4 square at each place"""
    raw = bytearray(b"\xff" * (W * H * 4))
    for x, y in spots:
        for row in range(y, y + 4):
            at = (row * W + x) * 4
            raw[at : at + 16] = b"\0" * 16
    return bytes(raw)


class ExpectChangeByThePicture(unittest.TestCase):
    """`tap 200 600 --expect-change` on an empty place passed whenever the page had a tab bar: the bar's glass damages the whole
    screen for more than a second after every touch, without changing a pixel. The reply said effect.screen_changed: false beside it."""

    def judge(
        self,
        frames: Sequence[bytes | None],
        out: Mapping[str, object] | None = None,
        was: Sequence[bytes | None] = (),  # what moved before the input, look by look
        timeout: float = 0.3,
        rest: float | None = 0.03,  # how long before the input that was
        box: tuple[int, int, int, int] = GLASS,  # what the record names
        starved: bool = False,  # a busy machine had drawn nothing for a while
        visible: Sequence[str] = (),  # a label that is wanted too
    ) -> bool:
        """frames: the picture before the input (the last one, when something moved then), and those after it"""
        dev = Device()
        self.addCleanup(dev.tmp.cleanup)
        seen = iter(frames if not was else was)
        last: list[bytes | None] = [None]

        def frame(_s: object) -> bytes | None:
            last[0] = next(seen, last[0])
            if was:  # a frame that is asked for draws what moves
                age[0] = rest
            if acted:  # the glass is still moving while the picture is read
                dev.change(box)
            return last[0]

        acted: list[int] = []
        age = [rest if was and not starved else 60.0]
        now = [1000.0]  # a clock of its own: a busy machine makes no look late

        def tick(seconds: float) -> None:
            now[0] += seconds

        s = {"id": "guard", "state": "ready", "prefix": str(dev.fr.parent)}
        with (
            patch.object(F, "frames", lambda s: dev.fr),
            patch.object(F, "screen_size", lambda s=None, raw=None: (W, H)),
            patch.object(F, "session_time_scale", lambda s=None: 1),
            patch.object(F, "settle_frame", frame),
            patch.object(F.time, "time", lambda: now[0]),
            patch.object(F.time, "monotonic", lambda: now[0]),
            patch.object(F.time, "sleep", tick),
            patch.object(F, "_last_present_age", lambda s: age[0]),
            patch.object(
                F,
                "get_tree",
                lambda *a, **k: {"nodes": [SAVE]},
            ),
            patch.object(F, "forward_failure_indicators", lambda _id: []),
            patch.object(F.Expect, "_evidence", lambda self, nodes: {"visible": []}),
        ):
            e = F.Expect(s, visible, change=True, timeout=timeout).arm()
            if was:
                seen = iter(frames)
            acted.append(1)
            dev.change(box)
            e.acted(dict(out or {}))
            try:
                return bool(e.check()["met"])
            except F.Fail as failure:
                self.assertEqual(failure.kind, "expectation")
                self.assertEqual(failure.extra["unmet"], ["the screen changes"])
                return False

    def test_an_empty_place_beside_a_tab_bar_is_no_change(self) -> None:
        still = picture()
        self.assertFalse(self.judge([still]))
        self.assertFalse(self.judge([still], {"effect": {"screen_changed": False}}))

    def test_a_change_is_one(self) -> None:
        still, switch = picture(), picture((60, 170))
        self.assertTrue(self.judge([still, switch]))
        self.assertTrue(self.judge([still, still, still, switch]))  # it comes late
        # it changed and changed back while the settle watched
        self.assertTrue(self.judge([still], {"effect": {"screen_changed": True}}))

    def test_what_moved_before_is_none(self) -> None:
        turning = [picture((210 + 6 * (i % 4), 400)) for i in range(400)]
        moving = {"animating": [200, 390, 40, 40], "effect": {"screen_changed": False}}
        self.assertFalse(self.judge(turning, moving, turning, 2.5))
        self.assertFalse(self.judge(turning, moving, turning, 2.5, rest=None))
        self.assertFalse(self.judge(turning, moving, turning, 2.5, starved=True))
        late = [None, None, *turning]  # the first frames do not come
        self.assertFalse(self.judge(turning, moving, late, 2.5))
        # it goes, and the record's last update is the clock's
        clock = (55, 13, 292, 38)
        self.assertTrue(self.judge([picture()], None, turning, 2.5, box=clock))
        self.assertFalse(self.judge([picture()], timeout=2.5, box=clock))
        switch = picture((210, 400), (60, 170))
        self.assertTrue(self.judge([switch], moving, turning))

    def test_a_spinner_that_appears_is_a_change(self) -> None:
        # the settle says that it keeps moving, as it does of one that turned before
        turning = [picture((210 + 6 * (i % 4), 400)) for i in range(400)]
        moving = {"animating": [200, 390, 40, 40], "effect": {"screen_changed": False}}
        self.assertTrue(self.judge([picture(), *turning], moving, timeout=2.5))
        named = (200, 390, 40, 40)  # no glass: the record names the spinner
        self.assertTrue(
            self.judge([picture(), *turning], moving, timeout=2.5, box=named)
        )
        # beside a caret that blinked before: the settle's one region is around both
        blink = [picture(*[(70, 300)] * (i // 5 % 2)) for i in range(400)]
        both: list[bytes | None] = [
            picture((210 + 6 * (i % 4), 400), *[(70, 300)] * (i // 5 % 2))
            for i in range(400)
        ]
        around = dict(moving, animating=[0, 100, 402, 774])
        self.assertTrue(self.judge(both, around, blink, 2.5))
        # frames came for half a second only: a spinner would have been seen, a caret not
        half = [*[picture()] * 10, None]
        self.assertTrue(self.judge(both, around, half, 2.5))
        self.assertFalse(self.judge(blink, around, half, 2.5))
        self.assertFalse(
            self.judge(turning, moving, [*turning[:10], None], 2.5)
        )  # it turned then

    def test_a_caret_that_blinked_before_is_none(self) -> None:
        # beside a tab bar's glass every box of the record is the whole screen, and the settle takes the caret for a change
        still, caret = picture(), picture((70, 300))
        said = {"effect": {"screen_changed": True}}
        blink = ([caret] * 4 + [still] * 4) * 40
        self.assertFalse(self.judge(blink, said, blink, 2.5))
        few = [still, still, None]  # no frame comes any more: too few to know it
        self.assertFalse(self.judge(blink, said, few, 2.5))
        turning = [picture((210 + 6 * (i % 4), 400)) for i in range(1, 400)]
        self.assertFalse(self.judge(turning, said, few, 2.5))
        self.assertTrue(self.judge([picture((60, 170))], said, few, 2.5))
        # a switch beside it counts, and so does another page
        self.assertTrue(self.judge([picture((60, 170))], said, blink, 2.5))
        around = dict(said, animating=[0, 100, 402, 774])  # the settle's one region
        self.assertTrue(self.judge([picture((60, 170))], around, blink, 2.5))
        # one in the caret's own tile stands
        self.assertTrue(self.judge([picture((80, 310))], said, blink, 2.5))
        # a letter typed beside it, and it goes on blinking
        typed = ([picture((70, 300), (80, 310))] * 11 + [picture((80, 310))] * 9) * 9
        self.assertTrue(self.judge(typed, said, blink, 2.5))
        page = picture(*((x, y) for x in (20, 200, 380) for y in (150, 400, 700)))
        self.assertTrue(self.judge([page], said, blink, 2.5))

    def test_a_letter_beside_a_caret_is_a_change_and_the_caret_is_none(self) -> None:
        # one second, a look every 0.05 s: 1 is on, 2 off, with its fades; the last look before the input was in a fade,
        # which no look sees twice
        def cycle(add: int, fade: int) -> list[list[int]]:
            fades = {10: fade + 10, 15: fade + 15}
            return [[add + fades.get(i, 1 if i < 11 else 2)] for i in range(20)]

        def judge(was: list[list[int]], gap: float, looks: list[list[int]]) -> float:
            at = 0.0
            p = F.PictureChange(was[0], 1.0)
            for i, look in enumerate(was):
                p.before(i * 0.05, look)
            for i in range(120):
                at += 0.05 + (gap if i % 16 == 15 else 0.0)
                if p.feed(at, looks[i % len(looks)]):
                    return at
            return 0.0

        known = cycle(0, 5)[:16]
        self.assertEqual(judge(known, 0, cycle(0, 50)), 0)
        self.assertAlmostEqual(judge(known, 0, cycle(100, 5)), 1.1, delta=0.1)
        # it never stands as long as a caret does
        self.assertEqual(judge(known, 0, [[100 + i // 6] for i in range(120)]), 0)
        # the caret may have been back in the time without a look
        self.assertEqual(judge(known, 0.5, cycle(100, 5)), 0)
        # two looks in a fade are too few to know the caret
        self.assertEqual(judge([[30], [31]], 0, cycle(0, 5)), 0)

    def test_a_short_limit_takes_no_caret_for_a_change(self) -> None:
        # it stands for half a second, and half of a limit of one second is no longer than that
        blink = ([picture((70, 300))] * 11 + [picture()] * 9) * 20
        for timeout in (0.3, 0.8, 1.0, 1.2):
            self.assertFalse(self.judge(blink, None, blink, timeout), timeout)
        still = [picture((80, 310))]  # what stands is a change all the same
        self.assertTrue(self.judge(still, None, blink, 1.0))

    def test_beside_a_label_the_picture_is_still_looked_at(self) -> None:
        # the labels are read three times a second: too far apart to see that anything stands
        blink = ([picture((70, 300))] * 11 + [picture()] * 9) * 20
        switch = [picture((80, 310))]
        self.assertTrue(self.judge(switch, None, blink, 2.5, visible=["Save"]))
        self.assertFalse(self.judge(blink, None, blink, 2.5, visible=["Save"]))

    def test_what_moved_before_must_be_seen_to_stand(self) -> None:
        # a busy machine leaves a second between two looks: a caret that is the same in both has not stood for that second
        p = F.PictureChange([1, 2], 1.0)
        # nor was it watched for the second between two looks before the input
        looks = [(0, 2), (0.2, 2), (1.2, 2), (1.4, 1), (1.6, 1), (1.8, 1), (2.0, 1)]
        watched = [p.before(at, [1, tile]) for at, tile in looks]
        self.assertEqual(watched, [False] * 6 + [True])
        self.assertFalse(any(p.feed(at, [1, 2]) for at in (0, 1.1, 1.3, 1.5)))
        self.assertTrue(any(p.feed(at, [1, 2]) for at in (1.7, 1.9, 2.1, 2.3)))
        self.assertTrue(p.feed(2.5, [3, 1]))  # it did not move before

    def test_without_a_picture_the_record_judges(self) -> None:
        self.assertTrue(self.judge([None]))

    def test_a_picture_that_did_not_come_is_no_proof(self) -> None:
        self.assertFalse(self.judge([picture(), None]))


if __name__ == "__main__":
    unittest.main()
