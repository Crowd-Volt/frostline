"""lab 4 t87: the time left does not swing with a short stall (blended with the stage's average rate)."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_ui as U


class Clock:
    t = 0.0

    def monotonic(self):
        return self.t


class RateTest(unittest.TestCase):
    def test_stall_does_not_explode_the_estimate(self):
        c = Clock()
        with patch.object(U.time, 'monotonic', c.monotonic):
            r = U.Rate()
            for i in range(0, 61):          # 60 s at 50 MB/s
                c.t = i
                r.add(i * 50e6)
            for i in range(61, 70):         # 9 s stall at 50 KB/s
                c.t = i
                r.add(60 * 50e6 + (i - 60) * 50e3)
            left = r.left(r.samples[-1][1], 17e9)
            self.assertLess(left, 20 * 60)  # window alone would say about 10 days
            self.assertGreater(left, 3 * 60)

    def test_early_stage_uses_the_window(self):
        c = Clock()
        with patch.object(U.time, 'monotonic', c.monotonic):
            r = U.Rate()
            for i in range(0, 6):
                c.t = i
                r.add(i * 10e6)
            self.assertAlmostEqual(r.left(50e6, 100e6), 5.0, places=3)


if __name__ == '__main__':
    unittest.main()
