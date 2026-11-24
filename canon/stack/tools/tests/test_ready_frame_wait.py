"""ReadyWatch waits for the screen to change when the ready commit cannot be identified (r7: the activity count, never pixels)."""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

sys.dont_write_bytecode = True
TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-ready-frame-'))
sys.argv = ['frostline']
import frostline_core as F  # noqa: E402


class Clock:
    def __init__(self):
        self.t = 0.0

    def sleep(self, d):
        self.t += d



class Wait(unittest.TestCase):
    def test_render_in_flight_at_marker_cannot_release_ready(self):
        c = Clock()
        with mock.patch.object(F, 'display_present_ns', return_value=(1300, 1200), create=True), \
                mock.patch.object(F, 'present_count', side_effect=lambda s, **k: 5 if c.t < 0.4 else 6), \
                mock.patch.object(F, 'frame_bytes', return_value=None), \
                mock.patch.object(F.time, 'sleep', c.sleep), \
                mock.patch.object(F.ReadyWatch, '_find', return_value=True), \
                mock.patch.object(F, '_milestone_lines', return_value=(b'frostline-milestone name=ui-ready mono_us=1', 1)):
            w = F.ReadyWatch({})
            w.poll()
        self.assertEqual(w.frame_wait, 'changed')   # the activity count moved at 0.4 s; no frame was compared
        self.assertGreaterEqual(c.t, 0.4)

    def test_unchanged_screen_keeps_the_full_wait(self):
        c = Clock()
        with mock.patch.object(F, 'screen_activity', return_value=None), mock.patch.object(F.time, 'sleep', c.sleep):
            self.assertEqual(F.ready_frame_wait({}), 'timeout')
        self.assertAlmostEqual(c.t, 1.0)


if __name__ == '__main__':
    unittest.main()
