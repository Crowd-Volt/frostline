import os
import struct
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_record as rec  # noqa: E402


class TrimVideo(unittest.TestCase):
    def test_trim_keeps_original_timestamps_and_uses_the_same_audio_spans(self):
        orig = 'ffconcat version 1.0\nfile a.png\nduration 1.0\nfile b.png\nduration 1.0\nfile b.png\n'
        edit, spans, removed = rec.trim_concat(orig, 0.25)
        self.assertEqual(spans, [(0, 0.25), (1, 1.25)])
        self.assertEqual(removed, 1.5)
        self.assertEqual(edit.count('duration 0.250000'), 2)
        with tempfile.TemporaryDirectory() as d:
            source, dest = Path(d) / 'in.wav', Path(d) / 'out.wav'
            with wave.open(str(source), 'wb') as raw:
                raw.setparams((1, 2, 8, 0, 'NONE', 'not compressed'))
                raw.writeframes(struct.pack('<16h', *range(16)))
            rec.trim_record_audio(source, dest, spans, 0)
            with wave.open(str(dest), 'rb') as out:
                self.assertEqual(struct.unpack('<4h', out.readframes(100)), (0, 1, 8, 9))

    def test_identical_presented_frames_form_one_idle_hold(self):
        source = 'ffconcat version 1.0\nfile a.png\nduration 0.3\nfile b.png\nduration 0.3\nfile c.png\nduration 0.3\n'
        edited, spans, removed = rec.trim_concat(source, 0.5, lambda file: file == 'c.png')
        self.assertEqual(edited.count('duration '), 2)
        self.assertIn('duration 0.500000', edited)
        self.assertAlmostEqual(removed, 0.1)
        self.assertEqual(len(spans), 2)

    @unittest.skipUnless(rec.ffmpeg(), 'ffmpeg unavailable')
    def test_mp4_clamps_idle_and_keeps_all_encoded_frames(self):
        from PIL import Image

        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            concat = root / 'frames.ffconcat'
            files = []
            for i, color in enumerate(('red', 'yellow', 'green')):
                name = str(i) + '.png'
                Image.new('RGB', (64, 32), color).save(root / name)
                files.append('file ' + name + '\noption framerate 1000\n')
            original = 'ffconcat version 1.0\n' + ''.join(f + 'duration 2.000000\n' for f in files) + files[-1]
            concat.write_text(original)
            result = rec.encode(root, 1, 1, video_format='mp4', trim_idle=0.25)
            self.assertEqual(result['encode_status'], 'complete', result)
            self.assertEqual(result['removed_idle_s'], 5.25)
            self.assertEqual(concat.read_text(), original)
            probe = subprocess.run([rec.ffmpeg(), '-v', 'error', '-i', result['video'], '-f', 'framecrc', '-'],
                                   check=True, capture_output=True, text=True)
            frames = [s for s in probe.stdout.splitlines() if s and not s.startswith('#')]
            self.assertEqual(len(frames), 4)
            self.assertTrue(os.path.isfile(result['video']))
