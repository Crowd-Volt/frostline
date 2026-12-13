"""lab 4 L4-0152: frostline_record against a fake compositor that writes FRAMES/display.present + display.rgba the way
genuine_ca_output.m does (seq odd, copy, count/time, seq even). Every presented frame is kept once, in order, with its own
present time; a kit without the record falls back to observed times; eased swipes are deterministic."""
import json
import mmap
import os
import struct
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import frostline_record as REC  # noqa: E402
from _scratch import run_folder_tmp  # noqa: E402

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it

W, H = 40, 30
N = W * H * 4


class FakeCompositor(threading.Thread):
    def __init__(self, fr, frames, period, present_record=True, taken=None):
        """taken: a callable giving the count of the newest frame the recorder has taken. With it the compositor presents
        the next frame only after the recorder has had its turn at this one (at most 5 s), so a test of what the recorder
        does with each present does not depend on the recorder thread getting CPU within 8 ms on a loaded box."""
        super().__init__(daemon=True)
        self.fr, self.frames, self.period, self.rec, self.taken = Path(fr), frames, period, present_record, taken
        (self.fr / 'display.rgba').write_bytes(b'\0' * N)
        f = open(self.fr / 'display.rgba', 'r+b')
        self.fb = mmap.mmap(f.fileno(), N)
        if present_record:
            (self.fr / 'display.present').write_bytes(b'\0' * 4096)
            g = open(self.fr / 'display.present', 'r+b')
            self.pr = mmap.mmap(g.fileno(), 4096)
            struct.pack_into('<IIQQQddIIII', self.pr, 0, REC.MAGIC, 1, 0, 0, 0, 0.0, 0.0, W, H, 1, 0)
        self.times = []

    def run(self):
        seq = 0
        for i in range(self.frames):
            px = bytes([i % 256, (i * 7) % 256, 0, 255]) * (W * H)
            if self.rec:
                struct.pack_into('<Q', self.pr, 8, seq | 1)
            self.fb[:N] = px
            t = time.clock_gettime_ns(time.CLOCK_MONOTONIC)
            self.times.append(t)
            if self.rec:
                struct.pack_into('<QQdd', self.pr, 16, i + 1, t, t / 1e9, t / 1e9)
                seq = (seq | 1) + 1
                struct.pack_into('<Q', self.pr, 8, seq)
            time.sleep(self.period)
            if self.taken:
                t_end = time.monotonic() + 5.0
                while self.taken() < i + 1 and time.monotonic() < t_end:
                    time.sleep(0.0005)


class RecordTest(unittest.TestCase):
    def test_frame_budget_counts_samples_and_clips_overlapping_intervals(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            frames = root / 'frames'
            frames.mkdir()
            old = root / 'frames.g1'
            old.mkdir()
            (old / 'frame-budget.events').write_text('1 100000000 B\n1 200000000 P\n1 300000000 E\n')
            (frames / 'frame-budget.events').write_text(
                '2 400000000 B\n2 500000000 P\n3 550000000 B\n2 600000000 P\n'
                '3 650000000 P\n2 700000000 E\n3 750000000 P\npartial\n')
            self.assertEqual(REC.frame_budget(frames, 250000000, 725000000, 2),
                             {'throttled_samples': 3, 'throttled_ms': 750.0, 'active': True})
            budget = REC.frame_budget(frames, 250000000, 725000000, 2, present_ns=[800000000])
            self.assertEqual((budget['recorded_frames'], budget['recorded_fps_wall']), (0, 0.0))

    def test_frame_budget_distinguishes_old_kit_from_no_throttle(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            frames = root / 'frames'
            frames.mkdir()
            self.assertIsNone(REC.frame_budget(frames, 0, 1000000000))
            (frames / 'frame-budget.events').write_text('1 100000000 S\n')
            self.assertEqual(REC.frame_budget(frames, 0, 1000000000),
                             {'throttled_samples': 0, 'throttled_ms': 0.0, 'active': False})

    def test_frame_delivery_counts_a_quiet_end_in_app_time(self):
        delivery = REC.frame_delivery([100000000, 8300000000], 0, 95000000000, 6)
        self.assertEqual(delivery, {'longest_gap_ms': 86700.0, 'longest_gap_at_ms': 8300.0,
                                    'tail_gap_ms': 86700.0, 'time_base': 'app'})

    def test_every_presented_frame_kept_with_its_time(self):
        with tempfile.TemporaryDirectory() as d:
            fr, out = Path(d) / 'frames', Path(d) / 'out'
            fr.mkdir()
            # What this holds: a present the recorder gets a turn at is kept, once, with the compositor's own time and in
            # order. It does NOT hold "the recorder keeps up with 120 Hz whatever the box does": that failed at load 23
            # (one missed frame, 2026-11-18) and is a property of the box; the product reports it as `missed`. So the
            # compositor waits for the recorder to take each frame (FakeCompositor taken=) instead of racing it.
            rec = REC.Recorder(fr, out, 30.0, writers=2)
            comp = FakeCompositor(fr, 120, 1 / 120.0, taken=lambda: rec.rows[-1]['count'] if rec.rows else 0)
            t = threading.Thread(target=lambda: setattr(self, 'summ', rec.run()))
            t.start()
            time.sleep(0.2)
            comp.start()
            comp.join()
            time.sleep(0.2)
            (out / 'stop').write_text('')
            t.join(10)
            s = self.summ
            self.assertEqual(s['clock'], 'present')
            self.assertEqual(s['missed'], 0)
            self.assertEqual(s['kept'], s['presented'])
            rows = json.loads((out / 'frames.json').read_text())['frames']
            counts = [r['count'] for r in rows if not r.get('before_start')]
            self.assertEqual(counts, list(range(counts[0], counts[0] + len(counts))))
            byc = {i + 1: t for i, t in enumerate(comp.times)}
            for r in rows:
                if r['count']:
                    self.assertEqual(r['present_ns'], byc[r['count']])   # the compositor's own time, never resampled
            self.assertEqual(len(list((out / 'frames').glob('*.png'))), len(rows))
            lines = (out / 'timestamps.txt').read_text().splitlines()
            self.assertEqual(lines[0], '# timestamp format v2')
            self.assertEqual(len(lines) - 1, len(rows))
            self.assertIn('option framerate 1000', (out / 'frames.ffconcat').read_text())

    def test_observed_fallback(self):
        with tempfile.TemporaryDirectory() as d:
            fr, out = Path(d) / 'frames', Path(d) / 'out'
            fr.mkdir()
            comp = FakeCompositor(fr, 20, 0.02, present_record=False)
            comp.start()
            s = REC.Recorder(fr, out, 1.0, raw=True, writers=1, size=(W, H)).run()
            comp.join()
            self.assertEqual(s['clock'], 'observed')
            self.assertIsNone(s['presented'])
            self.assertGreater(s['kept'], 5)

    def test_flicker_is_not_new_content(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            r = REC.Recorder(out, out, 1)
            r.w, r.h, r.scale, r.clock, r.err = W, H, 1, 'present', None
            r.started_ns, r.ended_ns = 0, 10 ** 9
            r.counts = {'missed': 0, 'torn_retries': 0, 'restarts': 0, 'first_count': 1, 'last_count': 10}
            a, b = b'a' * N, b'b' * N
            for i in range(10):
                h = r._region_hash(a if i % 2 else b)
                recent = r.region_hashes[-REC.RECENT:]
                r.rows.append({'i': i, 'count': i + 1, 'present_ns': i * 16_666_667, 'content_new': h not in recent,
                               'flicker': len(recent) >= 2 and h == recent[-2] and h != recent[-1]})
                r.region_hashes.append(h)
            s = r.finish()
            self.assertEqual(s['content']['new_frames'], 1)
            self.assertGreater(s['content']['flicker_frac'], 0.7)


class OrientationTest(unittest.TestCase):
    def test_asymmetric_pixels_all_orientations(self):
        # display rows [0,1,2], [3,4,5]; expected interface rows come from C119's screen mapping.
        data = b''.join(bytes([i, 0, 0, 255]) for i in range(6))
        for orientation, expected in [(1, [0,1,2,3,4,5]), (2, [5,4,3,2,1,0]),
                                      (3, [2,5,1,4,0,3]), (4, [3,0,4,1,5,2])]:
            self.assertEqual(list(REC.upright(data, 3, 2, orientation)[::4]), expected)

    def test_landscape_record_dimensions_and_region(self):
        with tempfile.TemporaryDirectory() as d:
            fr, out = Path(d) / 'frames', Path(d) / 'out'
            fr.mkdir()
            comp = FakeCompositor(fr, 3, .03, present_record=False)
            (fr / 'scene-orientation').write_text('3\n')
            r = REC.Recorder(fr, out, .1, size=(W,H), region=(0,0,H,W), raw=True)
            s = r.run()
            self.assertEqual((s['width'],s['height']), (H,W))
            self.assertEqual(s['orientation'], 3)
            self.assertEqual((out / 'frames.raw').stat().st_size, N)

    def test_compiler_counters_are_preserved_in_summary(self):
        for payload in ({'gl_shader_build_failed': 5, 'gl_shader_counter_active': True,
                         'metal_pipeline_failed': 2, 'gl_interpreter_forced': False}, []):
            with self.subTest(payload=payload), tempfile.TemporaryDirectory() as d:
                out = Path(d)
                (out / 'shader-counters.json').write_text(json.dumps(payload))
                r = REC.Recorder(out, out, 1)
                r.w, r.h, r.scale, r.clock = W, H, 1, 'present'
                r.started_ns, r.ended_ns = 0, 10 ** 9
                r.counts = {'missed': 0, 'torn_retries': 0, 'restarts': 0, 'first_count': 0, 'last_count': 0}
                summary = r.finish()
                if isinstance(payload, dict):
                    for key, value in payload.items():
                        self.assertEqual(summary[key], value)
                    self.assertEqual(json.loads((out / 'summary.json').read_text())['gl_shader_build_failed'], 5)
                else:
                    self.assertNotIn('gl_shader_build_failed', summary)


if __name__ == '__main__':
    unittest.main()
