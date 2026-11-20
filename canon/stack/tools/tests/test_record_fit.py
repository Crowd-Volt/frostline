"""Founder's agent (11-19): a 95 s take at 3x, time scale 6, --max-mb 40000: the 600 s host cap, the frames' size and the session's
remaining time were found out one failure at a time. `record` now refuses up front with the arithmetic and says what fits, and
--fps / --every keep at most one presented frame per interval of APP time.
Run: python3 -m unittest canon/stack/tools/tests/test_record_fit.py"""
from _scratch import scratch_dir
import json
import os
import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-rfit-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline as F   # noqa: E402
import frostline_record as REC   # noqa: E402
from test_record import FakeCompositor   # noqa: E402
from test_record_live import FakeDisplayHost, shot, W, H   # noqa: E402


def args(*argv):
    a = F.parser().parse_args(['record', '/tmp/x'] + list(argv))
    a.seconds = F.dur(a.seconds, '--seconds', 's')
    return a


def frames_dir(scale=3, w=402, h=874):
    d = Path(scratch_dir(prefix='fl-rfit-f-'))   # removed at exit
    (d / 'display.present').write_bytes(struct.pack('<IIQQQddIIII', REC.MAGIC, 1, 0, 1, 1, 0.0, 0.0, w * scale, h * scale, scale, 0) + b'\0' * 64)
    return d


class Fit(unittest.TestCase):
    def test_what_a_frame_costs(self):
        d = frames_dir(1)
        for argv, mb, sc in (([], 1.4, 1), (['--native'], 12.6, 3), (['--native', '--scale', '2'], 5.6, 2), (['--native', '--scale', '1'], 1.4, 1)):
            with self.subTest(argv=argv):
                got, scale = F.record_frame_mb({'variant': ''}, args(*argv), d)
                self.assertEqual((round(got, 1), scale), (mb, sc))
        self.assertEqual(F.record_frame_mb({'variant': 'screenscale.2'}, args('--native'), d)[1], 2)   # the session's own scale

    def test_the_host_cap_message_has_the_arithmetic_and_what_fits(self):
        a = args('--seconds', '95')
        with self.assertRaises(F.Fail) as c:
            F.record_fit(a, {}, 7, frames_dir(), None)
        m = c.exception.message
        self.assertIn('--seconds 95 x time scale 7 = 665 host seconds', m)
        self.assertIn('over the 600 s', m)
        self.assertIn('Fits: --seconds 85.7 at this scale', m)
        self.assertIn('time scale of at most 6 for 95 s', m)
        F.record_fit(args('--seconds', '95'), {}, 6, frames_dir(), None)   # 570 host s fits

    def test_the_session_must_outlast_the_take(self):
        a = args('--seconds', '60')
        with self.assertRaises(F.Fail) as c:
            F.record_fit(a, {'bound_end': 1000.0 + 120}, 6, frames_dir(), None, now=1000.0)
        m = c.exception.message
        self.assertIn('60 x time scale 6 = 360 host seconds', m)
        self.assertIn('120 host seconds left (20 app s)', m)
        self.assertIn('Fits: --seconds 19.1 now', m)
        fit = F.record_fit(a, {'bound_end': 1000.0 + 400}, 6, frames_dir(), None, now=1000.0)
        self.assertEqual(fit['session_remaining_s'], 400.0)

    def test_a_capped_presented_take_that_cannot_fit_max_mb_is_refused_with_the_arithmetic(self):
        a = args('--seconds', '95', '--max-mb', '1000', '--fps', '15', '--scale', '3')
        with self.assertRaises(F.Fail) as c:
            F.record_fit(a, {'variant': ''}, 1, frames_dir(3), F.record_interval_ms(a))
        m = c.exception.message
        self.assertIn('95 app s at 15 frames/s = 1425 frames', m)
        self.assertIn('--fps ', m)

    def test_a_native_take_counts_presented_frames_and_says_fps_does_not_help(self):
        """canon 4.37.8.3: the device writes every present raw, so --fps cannot make a native take fit --max-mb, and the hint must not say it can"""
        a = args('--native', '--seconds', '95', '--max-mb', '4000', '--fps', '15')
        fit = F.record_fit(a, {'variant': ''}, 1, frames_dir(1), F.record_interval_ms(a))   # a warning, not a refusal: most screens are still
        self.assertEqual((fit['counted'], fit['expected_frames_max']), ('presents', 95 * 60))
        self.assertAlmostEqual(fit['expected_mb_max'], 95 * 60 * fit['frame_mb'], delta=3)
        w = fit['warning']
        self.assertIn('counts PRESENTED frames, not the frames kept', w)
        self.assertIn('does not help here', w)
        self.assertNotIn('Cap it with --fps', w)
        self.assertIn('--scale 2 is 5.6 MB a frame', w)
        ok = args('--native', '--seconds', '95', '--max-mb', '80000', '--fps', '15')
        self.assertNotIn('warning', F.record_fit(ok, {'variant': ''}, 1, frames_dir(1), F.record_interval_ms(ok)))

    def test_uncapped_is_a_warning_not_a_refusal(self):
        a = args('--native', '--seconds', '95', '--max-mb', '4096')
        fit = F.record_fit(a, {'variant': ''}, 1, frames_dir(1), None)
        self.assertIn('presents 60 a second', fit['warning'])
        self.assertIn('759 MB per app second', fit['warning'])
        self.assertIn('--max-mb 4096 is full after 5.4 app s', fit['warning'])
        self.assertNotIn('warning', F.record_fit(args('--native', '--seconds', '3', '--max-mb', '4096'), {'variant': ''}, 1, frames_dir(1), None))

    def test_fps_and_every(self):
        self.assertAlmostEqual(F.record_interval_ms(args('--fps', '15')), 66.667, places=2)
        self.assertEqual(F.record_interval_ms(args('--every', '100')), 100.0)
        self.assertIsNone(F.record_interval_ms(args()))
        for bad in (['--fps', '15', '--every', '100'], ['--fps', '0'], ['--fps', '500'], ['--every', '0.5'], ['--fps', 'nan']):
            with self.subTest(bad=bad):
                with self.assertRaises(F.Fail):
                    F.record_interval_ms(args(*bad))

    def test_raw_with_video_is_refused_before_the_take(self):
        a = args('--raw', '--video', '--seconds', '5')
        with self.assertRaises(F.Fail) as c:
            F.cmd_record(a, session={'id': 's', 'frames': str(frames_dir())})
        self.assertIn('drop --raw', c.exception.message)
        self.assertIn('12.6 MB', c.exception.message)


class Cap(unittest.TestCase):
    def test_the_composed_recorder_keeps_one_frame_per_interval_of_app_time(self):
        with tempfile.TemporaryDirectory() as d:
            fr, out = Path(d) / 'frames', Path(d) / 'out'
            fr.mkdir()
            FakeCompositor(fr, 200, 0.01).start()
            summ = REC.Recorder(fr, out, 3.0, interval_ms=100).run()
            rows = json.loads((out / 'frames.json').read_text())['frames']
            self.assertGreater(summ['fps_cap']['dropped'], 20)
            self.assertEqual(summ['fps_cap']['every_ms'], 100.0)
            self.assertLess(summ['frames'], 40)
            ts = [r['present_ns'] for r in rows[1:]]
            self.assertTrue(all(b - a >= 99e6 for a, b in zip(ts, ts[1:])), [round((b - a) / 1e6) for a, b in zip(ts, ts[1:])])
            self.assertEqual(len(list((out / 'frames').glob('*.png'))), summ['frames'])

    def test_the_native_recorder_keeps_the_same_frames_in_the_raw_file(self):
        with tempfile.TemporaryDirectory() as d:
            fr, host, out = Path(d) / 'frames', Path(d) / 'host', Path(d) / 'out'
            fr.mkdir()
            FakeDisplayHost(fr, 120, 0.1).start()
            summ = REC.NativeRecorder(fr, host, out, 2.5, raw=True, first_frame=shot, interval_ms=100).run()
            meta = json.loads((out / 'frames.json').read_text())
            rows = meta['frames']
            self.assertGreater(summ['fps_cap']['dropped'], 20)
            moving = [r for r in rows if not r.get('before_start')]
            ns = [r['present_ns'] for r in moving]
            self.assertTrue(all(b - a >= 99e6 for a, b in zip(ns, ns[1:])))
            raw = (out / 'frames.raw').read_bytes()
            frame = W * 3 * H * 3 * 4
            self.assertEqual(len(raw), frame * len(rows))   # frame 0 + the kept frames, nothing else
            for r in moving:   # the fake host fills frame i with byte i%256, and presents count 8+i: the right raw frame is behind each row
                i = r['count'] - 8
                self.assertEqual(raw[r['i'] * frame], i % 256)

    def test_without_a_cap_nothing_changes(self):
        with tempfile.TemporaryDirectory() as d:
            fr, out = Path(d) / 'frames', Path(d) / 'out'
            fr.mkdir()
            FakeCompositor(fr, 50, 0.01).start()
            summ = REC.Recorder(fr, out, 1.0).run()
            self.assertNotIn('fps_cap', summ)


if __name__ == '__main__':
    unittest.main()
