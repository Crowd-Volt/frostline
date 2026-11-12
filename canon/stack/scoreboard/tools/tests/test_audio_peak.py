"""lab 4 L4-0172: the scoreboard audio step passes quiet, sparse sounds by peak (min_peak) and still fails silence."""
import os
import struct
import sys
import tempfile
import unittest
import wave
from pathlib import Path

HERE = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(HERE))
sys.argv = ['run.py']
import run as R   # noqa: E402


class AudioPeak(unittest.TestCase):
    def check(self, samples, spec):
        d = tempfile.mkdtemp()
        os.makedirs(os.path.join(d, 'audio'))
        with wave.open(os.path.join(d, 'audio', 'device.wav'), 'wb') as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(1000)
            w.writeframes(b''.join(struct.pack('<h', x) for x in samples))
        old = R.session
        R.session = lambda dev: {'frames': d}
        try:
            return R.audio_check('d1', spec)
        finally:
            R.session = old

    def test_sparse_sound_passes_by_peak_only_when_asked(self):
        quiet = [0] * 9999 + [1200]   # RMS 0.00037, peak 0.0366
        self.assertFalse(self.check(quiet, {'min_rms': 0.001, 'seconds': 10})['ok'])
        r = self.check(quiet, {'min_rms': 0.001, 'min_peak': 0.01, 'seconds': 10})
        self.assertTrue(r['ok'])
        self.assertGreater(r['peak'], 0.03)

    def test_silence_fails(self):
        r = self.check([0] * 10000, {'min_rms': 0.001, 'min_peak': 0.01, 'seconds': 10})
        self.assertFalse(r['ok'])
        self.assertIn('silent', r['message'])


if __name__ == '__main__':
    unittest.main()
