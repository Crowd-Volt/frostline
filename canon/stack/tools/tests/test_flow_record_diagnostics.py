"""Capture persistence and motion completion regressions; no device required."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from test_flow_maestro import F, M
import frostline_audio as AUDIO
import frostline_motion as MOTION
import frostline_record as REC


class CaptureDiagnostics(unittest.TestCase):
    def test_writer_redacts_before_initial_persistence_and_truncation(self):
        secret = "CANARY'\\key\t尾-1234567890"
        for encode_raises in (False, True):
            for prefix in ('', 'x' * 175):
                with self.subTest(encode_raises=encode_raises, boundary=bool(prefix)), tempfile.TemporaryDirectory() as td:
                    root = Path(td)

                    def capture(rec):
                        rec.w = rec.h = rec.scale = 1
                        rec.clock = 'present'
                        rec.started_ns, rec.ended_ns = 0, 1000000
                        rec.counts = dict(missed=0, torn_retries=0, restarts=0, first_count=0, last_count=0)
                        rec.q.put((0, b'\0' * 4))
                        rec.q.put(None)
                        with patch.object(REC, 'png', side_effect=OSError(prefix + secret)):
                            rec._writer()
                        return rec.finish()

                    with patch.object(F, 'read_session', return_value={'id': 'owned'}), \
                         patch.object(F, 'slowmo_check'), patch.object(F, 'frames', return_value=root), \
                         patch.object(AUDIO, 'find', return_value=None), \
                         patch.object(REC.Recorder, 'run', capture), \
                         patch.object(REC, 'encode', side_effect=OSError('encoder startup failed') if encode_raises else None,
                                      return_value={'video': None, 'encode_status': 'unavailable'}):
                        recorder = F._FlowRecorder(root / 'take', {'id': 'owned'}, lambda v: M.redact_values(v, [secret]))
                        result = recorder.stop()
                    self.assertFalse(result['ok'])
                    self.assertIsNone(recorder.pid)
                    for name in ('summary.json', 'frames.json', 'flow-recorder-result.json'):
                        stored = (recorder.out / name).read_text()
                        self.assertNotIn('CANARY', stored)
                        self.assertNotIn('1234567890', stored)
                    self.assertIn('<redacted>', (recorder.out / 'summary.json').read_text())

    def test_motion_stop_publishes_summary_and_last_pointer(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            with patch.object(F, 'STATE', root), patch.object(F, 'text_cmd', return_value={}), \
                 patch.object(F, '_stage_umask'), patch.object(F, 'frames', return_value=root), \
                 patch.object(F, '_motion_state', return_value=root / 'missing'), \
                 patch.object(F, 'get_tree', return_value={}), patch.object(F, 'session_time_scale', return_value=1), \
                 patch.object(MOTION, 'collect', return_value=(root, 0)), \
                 patch.object(MOTION, 'segment_files', return_value=[]), \
                 patch.object(MOTION, 'Motion', return_value=SimpleNamespace(frames=[])), \
                 patch.object(MOTION, 'span_s', return_value=0), patch.object(MOTION, 'moved', return_value=[]):
                result = F.motion_stop({}, root)
            self.assertTrue(result['ok'])
            self.assertEqual(json.loads((root / 'summary.json').read_text()), result)
            self.assertEqual(json.loads((root / F.MOTION_LAST).read_text()), {'dir': str(root)})


if __name__ == '__main__':
    unittest.main()
