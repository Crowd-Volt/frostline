"""ReadyWatch requests the current screen after the ready marker."""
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


class Wait(unittest.TestCase):
    def test_ready_accepts_a_fresh_frame_without_another_activity_update(self):
        watcher = F.ReadyWatch({})
        with mock.patch.object(F, 'frame_bytes', return_value=b'unchanged pixels') as frame, \
                mock.patch.object(F, 'present_count', side_effect=AssertionError('waited for more damage')):
            watcher._mark_ready(b'root=Fixture', 1)
        frame.assert_called_once_with({}, timeout=1.0)
        self.assertEqual(watcher.by, 'ui-ready')
        self.assertEqual(watcher.frame_wait, 'served')

    def test_unanswered_frame_request_keeps_the_ready_milestone(self):
        watcher = F.ReadyWatch({})
        with mock.patch.object(F, 'frame_bytes', return_value=None):
            watcher._mark_ready(b'root=Fixture', 1)
        self.assertEqual(watcher.by, 'ui-ready')
        self.assertEqual(watcher.frame_wait, 'timeout')
        self.assertIsNone(watcher.sha)

    def test_first_ui_skips_pixels_from_the_retiring_scene(self):
        watcher = F.ReadyWatch({}, previous_context=7)
        with mock.patch.object(F, 'frames', return_value=Path('/unused')), \
                mock.patch.object(F, 'context_id', side_effect=[7, None, 8]), \
                mock.patch.object(F, 'screen_size', return_value=(1, F.STATUS_ROWS + 2)), \
                mock.patch.object(F, 'frame_bytes', return_value=bytes(4 * (F.STATUS_ROWS + 1)) + bytes([1, 2, 3, 4])) as frame:
            self.assertIsNone(watcher.poll_first())
            self.assertIsNone(watcher.poll_first())
            frame.assert_not_called()
            self.assertIsNotNone(watcher.poll_first())
        frame.assert_called_once_with({})


if __name__ == '__main__':
    unittest.main()
