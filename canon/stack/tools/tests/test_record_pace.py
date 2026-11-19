"""lab 5 r9 (DOGFOOD-2 N5): a take says how many frames it holds against the frames a 60 fps motion of that length would
show, the longest hold, and what to try. A slow-motion take of a transition kept 4 frames (0, 90, 98, 131 ms) and its
summary said "composed None fps and None new fps": nothing an agent could act on."""
from _scratch import scratch_dir
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-pace-'))
import frostline_human as H   # noqa: E402
import frostline_record as R   # noqa: E402
import frostline_ui as U   # noqa: E402


class Pace(unittest.TestCase):
    def test_the_dogfood_take_says_what_is_missing_and_what_to_try(self):
        p = R.motion_pace([0, 90, 98, 131], ts_n=8)
        self.assertEqual((p['presented'], p['expected'], p['full']), (4, 9, False))
        self.assertEqual((p['longest_hold_ms'], p['longest_hold_frames']), (90.0, 5))
        self.assertEqual(p['suggest_time_scale'], 16)
        for part in ('4 frames presented in 131 ms of motion (app time)', 'would show about 9', 'longest hold 90 ms (5 frames)',
                     'At time scale 8 the app has 8 x 16.7 = 133 host ms', '--time-scale 16',
                     'the same count means the app draws this few'):
            self.assertIn(part, p['line'])

    def test_a_full_take_says_every_frame(self):
        p = R.motion_pace([i * 1000.0 / 60 for i in range(31)], ts_n=16)
        self.assertEqual((p['presented'], p['expected'], p['full'], p['late']), (31, 31, True, 0))
        self.assertNotIn('suggest_time_scale', p)
        self.assertTrue(p['line'].startswith('every frame: 31 presented'))

    def test_real_time_names_the_time_scale_as_the_way(self):
        p = R.motion_pace([0, 50, 100, 150, 200], ts_n=1)
        self.assertFalse(p['full'])
        self.assertEqual(p['suggest_time_scale'], 2)
        self.assertIn('this device runs at real time', p['line'].lower())

    def test_a_pause_between_two_motions_is_not_a_held_frame(self):
        t = [i * 1000.0 / 60 for i in range(13)]                 # 200 ms of motion
        t += [t[-1] + 783 + i * 1000.0 / 60 for i in range(13)]  # a 783 ms pause, then 200 ms more
        p = R.motion_pace(t, ts_n=8)
        self.assertEqual((p['pauses'], p['longest_pause_ms'], p['presented'], p['expected'], p['full']), (1, 783.0, 26, 26, True))
        self.assertLess(p['longest_hold_ms'], 17)
        self.assertIn('1 pause between motions, longest 783 ms', p['line'])
        self.assertTrue(p['line'].startswith('every frame: 26 presented'))
        p = R.motion_pace([0, 400, 900], ts_n=2)
        self.assertIsNone(p['full'])
        self.assertIn('separate changes', p['line'])

    def test_nothing_or_one_frame(self):
        self.assertEqual(R.motion_pace([])['line'], 'nothing moved while recording')
        self.assertIn('changed once', R.motion_pace([12.0])['line'])
        self.assertIsNone(R.motion_pace([12.0])['full'])

    def test_plain_output_shows_the_line_only_when_frames_are_short(self):
        ui = U.UI(json_out=False)
        short = R.motion_pace([0, 90, 98, 131], ts_n=8)
        lines = H.render(ui, 'record', {'ok': True, 'kept': 4, 'out': '/tmp/x', 'pace': short, 'pace_line': short['line']})
        self.assertTrue(any(x.strip().startswith('Pace') and '--time-scale 16' in x for x in lines))
        full = R.motion_pace([i * 1000.0 / 60 for i in range(31)])
        lines = H.render(ui, 'record', {'ok': True, 'kept': 31, 'out': '/tmp/x', 'pace': full, 'pace_line': full['line']})
        self.assertFalse(any('Pace' in x for x in lines))


if __name__ == '__main__':
    unittest.main()
