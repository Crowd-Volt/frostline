"""lab 3 v122 (L3-0434): swipes move on the 8 ms schedule at any length; swipes up to 960 ms keep their exact plans."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from _scratch import scratch_dir

sys.dont_write_bytecode = True
TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-swipe-'))
sys.argv = ['frostline']
import frostline_core as F  # noqa: E402


def old_plan(x0, y0, x1, y1, ms, ease=None):
    """The plan before L3-0434 (moves capped at 120)."""
    curve = F.ease_curve(ease)
    moves = max(4, min(120, int(ms // 8)))
    due = lambda i: int(round(i * ms / float(moves)))
    per = lambda i: max(1, due(i + 1) - due(i))
    out = [F.step(F.STEP_DOWN, x0, y0, per(0))]
    for i in range(1, moves + 1):
        t = curve(i / float(moves))
        out.append(F.step(F.STEP_MOVE, x0 + (x1 - x0) * t, y0 + (y1 - y0) * t, per(i)))
    out.append(F.step(F.STEP_UP, x1, y1, 0))
    return out


class SwipeRate(unittest.TestCase):
    def test_short_swipes_unchanged(self):
        for ms in (16, 100, 300, 600, 800, 960):
            for ease in (None, 'ease-out'):
                self.assertEqual(F.plan_swipe(200, 700, 200, 200, ms, ease), old_plan(200, 700, 200, 200, ms, ease), (ms, ease))

    def test_long_swipes_keep_the_8ms_schedule(self):
        for ms in (1000, 5000, 10000, 20000, 60000):
            plan = F.plan_swipe(100, 250, 300, 650, ms)
            self.assertEqual(len(plan), ms // 8 + 2)
            self.assertLessEqual(len(plan), F.PLAN_MAX_STEPS)

    def test_kill_switch_restores_the_cap(self):
        with patch.dict(os.environ, {'FROSTLINE_SWIPE_MAX_MOVES': '120'}):
            self.assertEqual(F.plan_swipe(200, 700, 200, 200, 10000, kick=False), old_plan(200, 700, 200, 200, 10000))   # lab 5 r6: without the start kick

    def test_long_multitouch_is_not_resampled(self):
        path = [[(t, 200 + t / 100.0, 400) for t in range(0, 6501, 50)]]
        plan, fm = F.plan_multitouch_fit(path, 16, size=(402, 874))
        self.assertEqual(fm, 16)
        self.assertLessEqual(len(plan), F.PLAN_MAX_STEPS)


if __name__ == '__main__':
    unittest.main()
