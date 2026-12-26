"""lab 4 L4-0155: key chords/timelines, hold plans that fit the injector, the recorder's time-scale clock mapping."""
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-keys-'))
sys.argv = ['frostline']
import frostline_core as F  # noqa: E402
import frostline_record as REC  # noqa: E402

U = lambda s: struct.unpack('<IIddII', s)   # noqa: E731


class Keys(unittest.TestCase):
    def test_chord_names(self):
        self.assertEqual(F.key_chord('cmd+left'), [('cmd', 227), ('left', 80)])
        self.assertEqual(F.key_usage('ArrowUp'), ('up', 82))
        with self.assertRaises(F.Fail):
            F.key_usage('volumeup')

    def test_zero_hold_chord_releases_after_press(self):
        ev = [(0, True, 227), (0, True, 80), (0, False, 80), (0, False, 227)]
        steps, _ = F.plan_key_timeline(ev)
        self.assertEqual([(U(s)[0], U(s)[5]) for s in steps],
                         [(F.STEP_KEY_DOWN, 227), (F.STEP_KEY_DOWN, 80), (F.STEP_KEY_UP, 80), (F.STEP_KEY_UP, 227)])

    def test_timeline_overlap_and_repress(self):
        steps, total = F.plan_key_timeline([(0, True, 82), (3500, False, 82), (1000, True, 80), (2500, False, 80)])
        self.assertEqual(total, 3500)
        self.assertEqual([U(s)[1] for s in steps], [1000, 1500, 1000, 0])
        steps, _ = F.plan_key_timeline([(0, True, 4), (1000, False, 4), (1000, True, 4), (2000, False, 4)])
        self.assertEqual([U(s)[0] for s in steps], [F.STEP_KEY_DOWN, F.STEP_KEY_UP, F.STEP_KEY_DOWN, F.STEP_KEY_UP])


class Hold(unittest.TestCase):
    def test_20s_hold_fits(self):
        plan, fm = F.plan_multitouch_fit([[(0, 105, 165), (20000, 105, 165)]], 50, size=(402, 874))
        self.assertLessEqual(len(plan), F.PLAN_MAX_STEPS)
        self.assertEqual(fm, 50)
        self.assertEqual(sum(U(s)[1] for s in plan if U(s)[0] == F.STEP_TOUCH_FRAME), 20000)
        phases = [U(s)[5] for s in plan if U(s)[0] == F.STEP_FINGER]
        self.assertEqual((phases[0], phases[-1]), (F.PH_DOWN, F.PH_UP))

    def test_long_drag_resampled(self):
        # lab 3 v122 (L3-0434): the injector takes 8192 steps, so a 20 s drag keeps its frames; only a longer one is resampled
        plan, fm = F.plan_multitouch_fit([[(0, 105, 165), (300, 185, 165), (20000, 186, 110)]], 50, size=(402, 874))
        self.assertLessEqual(len(plan), F.PLAN_MAX_STEPS)
        self.assertEqual(fm, 50)
        plan, fm = F.plan_multitouch_fit([[(0, 105, 165), (300, 185, 165), (600000, 186, 110)]], 50, size=(402, 874))
        self.assertLessEqual(len(plan), F.PLAN_MAX_STEPS)
        self.assertGreater(fm, 50)


class BackOrientation(unittest.TestCase):
    def test_edge_stays_on_interface_left(self):
        for o in (1,2,3,4):
            edge, points = F.back_edge(o, (402, 874))
            self.assertEqual(edge[0], 2)
            self.assertEqual(edge[1], F.interface_size(o, (402, 874))[1] / 2)
            self.assertEqual(F.to_interface(o, *points[:2], size=(402, 874)), tuple(edge[:2]))
            self.assertEqual(F.to_interface(o, *points[2:], size=(402, 874)), tuple(edge[2:]))


class RecordTimeScale(unittest.TestCase):
    def test_host_to_device(self):
        r = REC.Recorder('/nonexistent', scratch_dir(self.addCleanup), 1, time_scale=(4, 1000))
        self.assertEqual(r.dev_ns(5000), 2000)   # E + (h - E) / N
        r1 = REC.Recorder('/nonexistent', scratch_dir(self.addCleanup), 1)
        self.assertEqual(r1.dev_ns(5000), 5000)


if __name__ == '__main__':
    unittest.main()
