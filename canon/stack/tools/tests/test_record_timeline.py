"""lab 4 L4-0231: a recording's timeline starts at the record start. Frame 0 (on the screen when the recording began, presented
earlier) is shown from t=0, not held for its real age (lab 3: a 62 s still at the start of an 18 s take); a still screen spans
the whole window (strip: was 0..0 ms); the video lasts the take (the last frame stays up to the end).
Run: python3 -m unittest canon/stack/tools/tests/test_record_timeline.py"""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import frostline_motion as M  # noqa: E402
import frostline_record as REC  # noqa: E402

W, H = 8, 6
S = 10 ** 9


def take(out, presents, start, end):
    """finish() a recorder over frames presented at PRESENTS (ns, device clock) for a recording from START to END; PNG frames
    are written so strip can read them"""
    r = REC.Recorder(out, out, 1)
    r.w, r.h, r.scale, r.clock, r.err = W, H, 1, 'present', None
    r.started_ns, r.ended_ns = start, end
    r.counts = {'missed': 0, 'torn_retries': 0, 'restarts': 0, 'first_count': 1, 'last_count': len(presents)}
    (Path(out) / 'frames').mkdir(exist_ok=True)
    for i, p in enumerate(presents):
        r.rows.append({'i': i, 'count': i + 1, 'present_ns': p, 'content_new': True, 'flicker': False})
        r.region_hashes.append(i)
        (Path(out) / 'frames' / ('%06d.png' % i)).write_bytes(REC.png(bytes([i * 20 % 256, 0, 0, 255]) * (W * H), W, H))
    return r.finish(), json.loads((Path(out) / 'frames.json').read_text())


def concat_durations(out):
    lines = (Path(out) / 'frames.ffconcat').read_text().splitlines()
    return [float(x.split()[1]) for x in lines if x.startswith('duration ')]


class Timeline(unittest.TestCase):
    def test_static_screen(self):
        # one frame, presented 62 s before an 18 s recording; nothing new while it ran
        with tempfile.TemporaryDirectory() as d:
            s, fj = take(d, [100 * S], 162 * S, 180 * S)
            self.assertEqual(fj['frames'][0]['t_ms'], 0.0)
            self.assertTrue(fj['frames'][0]['before_start'])
            self.assertEqual(s['pre_roll_ms'], 62000.0)
            self.assertEqual(s['window_ms'], 18000.0)
            self.assertAlmostEqual(sum(concat_durations(d)), 18.0, places=3)   # the video is the take, not 62 + x s
            st = M.strip(d, Path(d) / 'strip.png', count=4)                      # was "empty window ... spans 0..0 ms"
            self.assertEqual(st['times_ms'][-1], 18000.0)

    def test_pre_roll_frame(self):
        # frame 0 from 5 s before the start, then motion at +1.0 s and +1.5 s into a 3 s take
        with tempfile.TemporaryDirectory() as d:
            s, fj = take(d, [95 * S, 101 * S, 101 * S + S // 2], 100 * S, 103 * S)
            self.assertEqual([r['t_ms'] for r in fj['frames']], [0.0, 1000.0, 1500.0])
            self.assertEqual(fj['origin_ns'], 100 * S)
            self.assertEqual(concat_durations(d), [1.0, 0.5, 1.5])               # the last frame up to the end of the take
            self.assertEqual(M._rec_epoch_s(fj, fj['frames']), 100.0)            # t_ms 0 = the recording's start
            self.assertEqual(s['kept'], 2)                                       # rates count frames presented while recording

    def test_older_pre_start_frames_dropped(self):
        with tempfile.TemporaryDirectory() as d:
            s, fj = take(d, [90 * S, 95 * S, 101 * S], 100 * S, 102 * S)
            self.assertEqual([r['t_ms'] for r in fj['frames']], [0.0, 1000.0])
            self.assertEqual(s['pre_roll_ms'], 5000.0)

    def test_normal_motion_take(self):
        # every frame inside the window: times relative to the start, rates unchanged
        with tempfile.TemporaryDirectory() as d:
            p = [100 * S + S // 10 + k * 16_666_667 for k in range(60)]
            s, fj = take(d, p, 100 * S, 102 * S)
            self.assertEqual(fj['frames'][0]['t_ms'], 100.0)
            self.assertEqual(s['pre_roll_ms'], 0.0)
            self.assertEqual(s['kept'], 60)
            self.assertAlmostEqual(s['fps'], 60.0, delta=0.1)
            self.assertAlmostEqual(sum(concat_durations(d)) + 0.1, 2.0, places=3)   # the first entry starts at 0.1 s

    def test_video_duration_matches_take(self):
        ff = REC.ffmpeg()
        probe = ff and (shutil.which('ffprobe') or (str(Path(ff).with_name('ffprobe')) if Path(ff).with_name('ffprobe').is_file() else None))
        if not probe:
            self.skipTest('no ffmpeg/ffprobe here (FROSTLINE_FFMPEG)')
        with tempfile.TemporaryDirectory() as d:
            take(d, [100 * S], 162 * S, 165 * S)
            r = REC.encode(d, None, 1)
            self.assertTrue(r['video'], r)
            dur = float(subprocess.run([probe, '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', r['video']],
                                       capture_output=True, text=True).stdout)
            self.assertAlmostEqual(dur, 3.0, delta=0.1)
        with tempfile.TemporaryDirectory() as d:   # pre-roll frame + two changes: the take is 3 s, the last frame lasts to its end
            take(d, [95 * S, 101 * S, 101 * S + S // 2], 100 * S, 103 * S)
            r = REC.encode(d, None, 1)
            dur = float(subprocess.run([probe, '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', r['video']],
                                       capture_output=True, text=True).stdout)
            self.assertAlmostEqual(dur, 3.0, delta=0.1)


class MotionSpan(unittest.TestCase):
    def test_still_screen_span_is_the_window(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / 'motion.jsonl').write_text(json.dumps({'k': 'meta', 'v': 1}) + '\n' +
                                                  json.dumps({'k': 'F', 'n': 1, 't': 50.0}) + '\n')
            mo = M.Motion(d)
            self.assertEqual(M.span_s(mo), 0.0)
            self.assertEqual(M.span_s(mo, 4.5), 4.5)
            (Path(d) / 'motion-window.json').write_text(json.dumps({'window_s': 4.5}))
            self.assertEqual(M.span_s(M.Motion(d)), 4.5)


if __name__ == '__main__':
    unittest.main()
