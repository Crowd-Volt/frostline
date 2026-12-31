"""Capture persistence and motion completion regressions; no device required."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_flow_maestro import F, M
import frostline_audio as AUDIO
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
                        rec.q.put((0, b'\0' * 4, 1, 1, 0))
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

if __name__ == '__main__':
    unittest.main()
