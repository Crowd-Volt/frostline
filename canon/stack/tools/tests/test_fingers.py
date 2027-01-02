"""`record --video --touches`: the phone's touch log and the dots drawn from it. The phone's half (runtime/arm-iohid-transport/touch_log.h) is
compiled and called here; the drawing runs on a real video when ffmpeg is there."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.dont_write_bytecode = True
import frostline_fingers as FINGERS  # noqa: E402
import frostline_record as REC  # noqa: E402
from _scratch import run_folder_tmp  # noqa: E402

run_folder_tmp()  # a device's frames folder: read and written beneath its anchor, as in production

ROOT = Path(__file__).resolve().parents[4]
S = 10**9
W, H = 120, 240
CALLER = """#include <stdlib.h>
#include "touch_log.h"
int main(int n, char **v) { fl_touch_log(v[1], atoi(v[2]), atoi(v[3]), atof(v[4]), atof(v[5])); return n != 6; }
"""


def touch(
    at: float, phase: int, x: float = 10, y: float = 20, finger: int = 0
) -> FINGERS.Touch:
    return FINGERS.Touch(round(at * S), finger, phase, x, y)


class Case(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)


class PhoneTest(Case):
    def setUp(self) -> None:
        super().setUp()
        (self.d / "t.c").write_text(CALLER)
        header = ROOT / "runtime/arm-iohid-transport"
        argv = [
            "cc",
            "-Wall",
            "-Wextra",
            "-Werror",
            "-D_GNU_SOURCE",
            f"-I{header}",
            "-o",
            str(self.d / "t"),
            str(self.d / "t.c"),
        ]
        subprocess.run(argv, check=True, capture_output=True, text=True)
        self.frames = self.d / "run" / "frames"
        self.frames.mkdir(parents=True)
        self.log = self.frames / FINGERS.LOG

    def tap(self, *row: object) -> None:
        subprocess.run([str(self.d / "t"), str(self.log), *map(str, row)], check=True)

    def test_a_touch_is_noted_only_while_a_take_asks_for_it(self) -> None:
        self.tap(0, 0, 1, 2)
        self.assertFalse(self.log.exists())
        with FINGERS.Watch(self.frames) as watch:
            self.tap(0, 0, 201.25, 541)
            self.tap(4, 2, 7, 8)
        rows = [(t.finger, t.phase, t.x, t.y) for t in watch.touches]
        self.assertEqual(rows, [(0, 0, 201.2, 541.0), (4, 2, 7.0, 8.0)])
        self.assertLessEqual(watch.touches[0].ns, watch.touches[1].ns)
        self.assertFalse(
            self.log.exists(), "the places of a tapped PIN stay on no disk"
        )

    def test_a_link_in_its_place_is_not_written_through(self) -> None:
        kept = self.d / "kept"
        kept.write_text("mine")
        self.log.symlink_to(kept)
        self.tap(0, 0, 1, 2)
        self.assertEqual(kept.read_text(), "mine")

    def test_both_ways_a_touch_takes_are_noted(self) -> None:
        """a plan's steps, one finger and several, and XCTest's own events, each after the app has taken it"""
        source = (
            ROOT / "runtime/arm-iohid-transport/iohid_touch_injector.m"
        ).read_text()
        self.assertEqual(source.count("touch_seen("), 5)  # itself and the four


class ParseTest(unittest.TestCase):
    def test_a_line_that_the_phone_did_not_write_is_left_out(self) -> None:
        raw = b"5 0 0 1.0 2.0\nx\n6 9 0 1 1\n7 0 7 1 1\n8 0 1 nan 1\n9 0 1 1e99 1\n-1 0 1 1 1\n10 0 1\n4 0 2 3.0 4.0\n11 0 1 \xff 1"
        self.assertEqual([t.ns for t in FINGERS.parse(raw)], [4, 5])


class ShownTest(unittest.TestCase):
    def test_a_tap_is_seen_long_enough(self) -> None:
        rows = FINGERS.shown([touch(11, 0), touch(11.05, 2)], 10 * S, 5)[0]
        self.assertEqual(rows, [(1.0, 10, 20), (1.05, 10, 20), (1.2, None, None)])

    def test_a_second_tap_takes_the_dot_with_it(self) -> None:
        rows = FINGERS.shown(
            [touch(11, 0), touch(11.05, 2), touch(11.1, 0, 50), touch(11.5, 2, 50)],
            10 * S,
            5,
        )[0]
        self.assertEqual([r[1] for r in rows], [10, 10, 50, 50, None])
        self.assertEqual(rows[-1][0], 11.5 - 10)

    def test_a_finger_that_was_down_before_the_take_is_there_from_the_start(
        self,
    ) -> None:
        rows = FINGERS.shown([touch(9, 0), touch(12, 1, 30)], 10 * S, 5)[0]
        self.assertEqual(rows, [(0.0, 10, 20), (2.0, 30, 20)])

    def test_touches_outside_the_video_are_none_of_it(self) -> None:
        self.assertEqual(
            FINGERS.shown([touch(1, 0), touch(1.1, 2), touch(20, 0)], 10 * S, 5), {}
        )


class DrawTest(Case):
    def setUp(self) -> None:
        super().setUp()
        if not REC.ffmpeg():
            self.skipTest("no ffmpeg")
        # two pictures in three seconds, blue: a screen that stands still while it is tapped
        source = f"color=c=0x2040c0:s={W}x{H}:r=1:d=2"
        argv = [
            str(REC.ffmpeg()),
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            source,
            "-f",
            "lavfi",
            "-i",
            "sine=d=3",
            "-pix_fmt",
            "yuv420p",
        ]
        subprocess.run(
            [*argv, *REC.VIDEO_COLOUR_TAGS, str(self.d / REC.VIDEO)],
            check=True,
            capture_output=True,
            timeout=60,
        )

    def pixel(self, at: float, x: int, y: int) -> tuple[int, ...]:
        argv = [
            str(REC.ffmpeg()),
            "-v",
            "error",
            "-ss",
            str(at),
            "-i",
            str(self.d / REC.VIDEO),
            "-frames:v",
            "1",
        ]
        argv += ["-vf", f"crop=2:2:{x}:{y}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
        return tuple(
            subprocess.run(argv, check=True, capture_output=True, timeout=60).stdout[:3]
        )

    def test_the_dot_is_where_the_finger_was_and_only_then(self) -> None:
        # points are half the pixels here; a second finger comes later
        touches = [
            touch(11, 0, 15, 30),
            touch(11.5, 1, 45, 100),
            touch(12, 2, 45, 100),
            touch(12, 0, 15, 30, 1),
            touch(12.5, 2, 15, 30, 1),
        ]
        said = FINGERS.draw(self.d, touches, 10 * S, 3.0, 2, REC)
        self.assertEqual(said, {"touches": 2, "drawn": True})
        blue = self.pixel(0.5, 30, 60)
        self.assertGreater(blue[2], 150, blue)
        self.assertLess(blue[0], 60, blue)
        for at, x, y, dotted in (
            (1.2, 30, 60, True),
            (1.2, 90, 200, False),
            (1.7, 30, 60, False),
            (1.7, 90, 200, True),
            (2.3, 30, 60, True),
            (2.3, 90, 200, False),
            (2.8, 30, 60, False),
        ):
            with self.subTest(at=at, x=x):
                red = self.pixel(at, x, y)[0]
                self.assertEqual(red > blue[0] + 10, dotted, (red, blue))
        self.assertEqual(sorted(p.name for p in self.d.iterdir()), [REC.VIDEO])
        info = subprocess.run(
            [str(REC.ffmpeg()), "-i", str(self.d / REC.VIDEO)],
            capture_output=True,
            text=True,
            timeout=60,
        ).stderr
        self.assertIn("Audio: aac", info)
        self.assertIn("60 fps", info)
        self.assertIn("Duration: 00:00:03.0", info)

    def test_a_video_that_cannot_be_drawn_on_stays(self) -> None:
        before = (self.d / REC.VIDEO).read_bytes()
        with mock.patch.object(REC, "write_video", return_value="no room"):
            said = FINGERS.draw(self.d, [touch(11, 0)], 10 * S, 3.0, 2, REC)
        self.assertEqual((said["drawn"], "no room" in said["why"]), (False, True))
        self.assertEqual((self.d / REC.VIDEO).read_bytes(), before)
        self.assertEqual([p.name for p in self.d.iterdir()], [REC.VIDEO])

    def test_a_take_without_a_touch_says_so(self) -> None:
        said = FINGERS.draw(self.d, [], 10 * S, 3.0, 2, REC)
        self.assertEqual(said["drawn"], False)
        self.assertIn("no finger", said["why"])


if __name__ == "__main__":
    unittest.main()
