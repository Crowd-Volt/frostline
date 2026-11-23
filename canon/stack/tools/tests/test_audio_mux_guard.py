"""lab 4 L4-0171: `audio --mux` uses the take's own session capture and refuses a capture that is not the take's; run names
are single-use."""
import json
import os
import struct
import sys
import tempfile
import types
import unittest
from pathlib import Path

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-mux-'))
sys.argv = ['frostline']
import frostline_core as F  # noqa: E402


def capture(d, epoch_ns, seconds=10, rate=48000):
    d.mkdir(parents=True)
    n = seconds * rate
    (d / 'device.wav').write_bytes(b'RIFF' + struct.pack('<I', 36 + n * 4) + b'WAVE' + b'\0' * 32 + b'\0' * (n * 4))
    (d / 'device.json').write_text(json.dumps({'rate': rate, 'epoch': {'monotonic_ns': epoch_ns}}))


def take(d, t0_ns, frames=30):
    d.mkdir(parents=True)
    (d / 'frames.json').write_text(json.dumps({'frames': [{'i': i, 'present_ns': t0_ns + i * 100000000, 't_ms': i * 100.0}
                                                          for i in range(frames)]}))


class MuxGuard(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(scratch_dir(self.addCleanup, prefix='fl-mux-t-'))

    def args(self, mux):
        return types.SimpleNamespace(mux=str(mux), out=str(self.tmp / 'o.mp4'), fps=30, window=1.0, per_window=False)

    def test_window_reports_offsets(self):
        import frostline_audio as FA
        capture(self.tmp / 'run/audio', 100 * 10**9)
        take(self.tmp / 'take', 108 * 10**9)
        w = F._mux_window(FA, self.tmp / 'run/audio', self.tmp / 'take')
        self.assertEqual((w['audio_start_s'], w['audio_end_s'], w['video_s']), (-8.0, 2.0, 2.9))
        self.assertEqual(w['overlap_s'], 2.0)

    def test_refuses_take_without_source_session(self) -> None:
        out = self.tmp / 'take'
        take(out, 108 * 10**9)
        with self.assertRaises(F.Fail) as e:
            F.cmd_audio(self.args(out))
        self.assertEqual(e.exception.kind, 'permission')
        self.assertIn('no verifiable source session', e.exception.message)

    def test_single_user_refuses_invalid_recording_source(self) -> None:
        from unittest.mock import patch
        out = self.tmp / 'take'
        take(out, 108 * 10**9)
        for ident in ({}, []):
            with self.subTest(ident=ident), patch.object(F.USERS, 'multi_user', return_value=False):
                (out / 'session.json').write_text(json.dumps(ident))
                with self.assertRaises(F.Fail) as e:
                    F.cmd_audio(self.args(out))
                self.assertEqual(e.exception.kind, 'permission')

    def test_refuses_capture_of_another_take(self):
        capture(self.tmp / 'run/audio', 144 * 10**9)   # a later capture: +36 s against the take
        take(self.tmp / 'take', 108 * 10**9)
        (self.tmp / 'take/session.json').write_text(json.dumps({'session': 's1', 'run': str(self.tmp / 'run'),
                                                                'frames': str(self.tmp / 'gone'), 'audio_epoch_monotonic_ns': 100 * 10**9}))
        with self.assertRaises(F.Fail) as e:
            F.cmd_audio(self.args(self.tmp / 'take'))
        self.assertEqual(e.exception.kind, 'mismatch')
        self.assertIn('window', e.exception.extra)

    def test_refuses_no_overlap(self):
        capture(self.tmp / 'run/audio', 144 * 10**9)
        take(self.tmp / 'take', 108 * 10**9)
        (self.tmp / 'take/session.json').write_text(json.dumps({'session': 's1', 'run': str(self.tmp / 'run')}))
        with self.assertRaises(F.Fail) as e:
            F.cmd_audio(self.args(self.tmp / 'take'))
        self.assertIn('does not overlap', e.exception.message)


if __name__ == '__main__':
    unittest.main()
