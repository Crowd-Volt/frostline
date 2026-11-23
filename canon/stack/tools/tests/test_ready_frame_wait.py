"""ReadyWatch waits for changed pixels when the ready commit cannot be identified."""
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
                mock.patch.object(F, 'frame_bytes', side_effect=lambda s: b'old' if c.t < 0.4 else b'new'), \
                mock.patch.object(F, 'content_sha', side_effect=lambda raw, w=None: raw), \
                mock.patch.object(F.time, 'sleep', c.sleep), \
                mock.patch.object(F.ReadyWatch, '_find', return_value=True), \
                mock.patch.object(F, '_milestone_lines', return_value=(b'frostline-milestone name=ui-ready mono_us=1', 1)):
            w = F.ReadyWatch({})
            w.poll()
        self.assertEqual(w.frame_wait, 'changed')
        self.assertGreaterEqual(c.t, 0.4)

    def test_unchanged_pixels_keep_the_full_wait(self):
        c = Clock()
        with mock.patch.object(F, 'frame_bytes', return_value=None), mock.patch.object(F.time, 'sleep', c.sleep):
            self.assertEqual(F.ready_frame_wait({}), 'timeout')
        self.assertAlmostEqual(c.t, 1.0)


if __name__ == '__main__':
    unittest.main()
