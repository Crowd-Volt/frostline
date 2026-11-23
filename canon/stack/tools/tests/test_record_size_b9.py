"""dj-field B9 (DJ field report 2026-11-23): the fixed 4096 MB --max-mb default was full after 48 s of a take on a moving
screen (1.41 MB frames x 60/s) and the take ended there; DJ had to pass --fps 30 --max-mb 26000 by hand.

Run: python3 -m unittest canon/stack/tools/tests/test_record_size_b9.py
"""

import argparse
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True
import frostline_record as REC  # noqa: E402


def ns(**kw: object) -> argparse.Namespace:
    return argparse.Namespace(
        **{"max_mb": None, "seconds": 600.0, "out": tempfile.gettempdir(), **kw}
    )


class SizeTake(unittest.TestCase):
    def test_a_30_fps_ten_minute_take_is_sized_for_its_frames(self) -> None:
        a = ns()
        with mock.patch.object(REC, "_free_mb", return_value=100_000):
            self.assertEqual(REC.size_take(a, 1000 / 30, lambda: 1.41), 1000 / 30)
        self.assertEqual(
            a.max_mb, 26_713
        )  # 600 s x 30 x 1.41 MB x 1.05 + 64: DJ's hand-made 26000, by itself
        self.assertAlmostEqual(a.max_mb_auto["rate"], 30.0)

    def test_no_fps_sizes_for_60_and_the_disk_bounds_it(self) -> None:
        a = ns(seconds=60.0)
        with mock.patch.object(REC, "_free_mb", return_value=100_000):
            REC.size_take(a, None, lambda: 1.41)
        self.assertEqual(a.max_mb, 5_394)
        a = ns()
        with mock.patch.object(REC, "_free_mb", return_value=10_000):
            REC.size_take(a, None, lambda: 1.41)
        self.assertEqual(
            a.max_mb, 10_000 - REC.DISK_RESERVE_MB
        )  # record_fit then warns with the real fill time

    def test_an_explicit_max_mb_is_kept(self) -> None:
        a = ns(max_mb=4096)
        REC.size_take(a, None, lambda: 1.41)
        self.assertEqual(a.max_mb, 4096)
        self.assertFalse(hasattr(a, "max_mb_auto"))

    def test_a_frame_size_that_cannot_be_read_keeps_the_old_default(self) -> None:
        a = ns()

        def broken() -> float:
            raise OSError("no frames")

        with mock.patch.object(REC, "_free_mb", return_value=100_000):
            REC.size_take(a, None, broken)
        self.assertEqual(a.max_mb, REC.DEFAULT_MAX_MB)

    def test_free_space_walks_up_to_an_existing_folder(self) -> None:
        self.assertGreater(
            REC._free_mb(Path(tempfile.gettempdir()) / "no" / "such" / "take"), 0
        )


if __name__ == "__main__":
    unittest.main()
