import builtins
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _scratch import run_folder_tmp
from tests.test_motion import M

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it


class StripLimits(unittest.TestCase):
    def recording(self, root):
        rec = Path(root)
        (rec / 'frames').mkdir()
        M.png_write(rec / 'frames/000000.png', 2, 2, b'\0\0\0\xff' * 4)
        (rec / 'frames.json').write_text(json.dumps({'frames': [
            {'i': 0, 't_ms': 0}, {'i': 0, 't_ms': 1000}]}))
        return rec

    def test_interval_sampling_never_iterates_beyond_200(self):
        def bounded_range(*args):
            values = builtins.range(*args)
            if len(values) > 200:
                raise AssertionError('unbounded sample iteration')
            return values
        with tempfile.TemporaryDirectory() as d:
            rec = self.recording(d)
            with mock.patch.object(M, 'range', bounded_range, create=True), mock.patch.object(M.Canvas, 'save'):
                result = M.strip(rec, rec/'strip.png', every_ms=1e-12)
            self.assertEqual(result['tiles'], 200)

    def test_tiny_interval_does_not_overflow_sample_count(self):
        with tempfile.TemporaryDirectory() as d:
            rec = self.recording(d)
            result = M.strip(rec, rec/'strip.png', every_ms=1e-310)
            self.assertEqual(result['tiles'], 200)

    def test_invalid_intervals_and_columns_have_clear_errors(self):
        with tempfile.TemporaryDirectory() as d:
            rec = self.recording(d)
            for interval in (0, -1, float('nan'), float('inf')):
                with mock.patch.object(M, 'Canvas', side_effect=AssertionError('allocation before validation')), \
                        self.subTest(interval=interval), self.assertRaisesRegex(M.MotionError, '--every.*finite.*positive'):
                    M.strip(rec, rec/'strip.png', every_ms=interval)
            for cols in (0, -1, 65, 10**9):
                with mock.patch.object(M, 'Canvas', side_effect=AssertionError('allocation before validation')), \
                        self.subTest(cols=cols), self.assertRaisesRegex(M.MotionError, '--cols.*1.*64'):
                    M.strip(rec, rec/'strip.png', cols=cols)
            for cols in (1, 64):
                self.assertEqual(M.strip(rec, rec/'strip.png', cols=cols, count=2)['cols'], cols)

    def test_nonfinite_window_refused(self):
        with tempfile.TemporaryDirectory() as d:
            rec = self.recording(d)
            for start, end in ((float('nan'), 100), (0, float('inf'))):
                with self.assertRaisesRegex(M.MotionError, 'finite'):
                    M.strip(rec, rec/'strip.png', start_ms=start, end_ms=end)

    def test_canvas_limit_precedes_allocation(self):
        with tempfile.TemporaryDirectory() as d:
            rec = self.recording(d)
            with mock.patch.object(M, 'png_read', return_value=(2, 100_000_000, b'')), \
                    mock.patch.object(M, 'Canvas', side_effect=AssertionError('allocation before pixel limit')) as canvas:
                with self.assertRaisesRegex(M.MotionError, 'canvas.*pixel'):
                    M.strip(rec, rec/'strip.png', count=2)
                canvas.assert_not_called()


class ExportLimits(unittest.TestCase):
    def test_collect_streams_segments_in_order(self):
        with tempfile.TemporaryDirectory() as d:
            fr, out = Path(d)/'frames', Path(d)/'out'
            fr.mkdir()
            (fr/'frostline-motion.1.jsonl').write_bytes(b'old\n')
            (fr/'frostline-motion.jsonl').write_bytes(b'new\n')
            with mock.patch.object(Path, 'read_bytes', side_effect=AssertionError('whole segment read')):
                path, size = M.collect(fr, out)
            self.assertEqual(path.read_bytes(), b'old\nnew\n')
            self.assertEqual(size, 8)

    def test_collect_output_follows_the_umask_like_the_rest_of_the_export(self):
        # lab 5 r5: the installed client stages the output (umask 000) and copies it back as the caller; a 0600
        # motion.jsonl owned by the service user made the layer export's stop (now `record --layers`) fail to hand it over
        import os
        import stat
        for umask, want in ((0o000, 0o666), (0o022, 0o644), (0o077, 0o600)):
            with tempfile.TemporaryDirectory() as d:
                fr, out = Path(d)/'frames', Path(d)/'out'
                fr.mkdir()
                (fr/'frostline-motion.jsonl').write_bytes(b'new\n')
                before = os.umask(umask)
                try:
                    path, _ = M.collect(fr, out)
                    (out/'sibling.json').write_text('{}')
                finally:
                    os.umask(before)
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), want)
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), stat.S_IMODE((out/'sibling.json').stat().st_mode))
                self.assertEqual([p.name for p in out.iterdir() if p.name.startswith('.motion-')], [])

    def test_growing_export_is_copied_to_its_size_at_open(self) -> None:
        import os
        with tempfile.TemporaryDirectory() as d:
            fr, out = Path(d)/'frames', Path(d)/'out'
            fr.mkdir()
            out.mkdir()
            source = fr/'frostline-motion.jsonl'
            source.write_bytes(b'x')
            real_pread = os.pread

            def pread(fd: int, n: int, at: int) -> bytes:
                with source.open('ab') as grow:   # the app writes on while the export is copied
                    grow.write(b'y' * 4096)
                return real_pread(fd, n, at)
            with mock.patch.object(M.os, 'pread', pread):
                path, size = M.collect(fr, out, max_mb=2e-6)
            self.assertEqual((path.read_bytes(), size), (b'x', 1))
            self.assertEqual([p.name for p in out.iterdir()], ['motion.jsonl'])

    def test_export_over_budget_keeps_the_previous_output(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            fr, out = Path(d)/'frames', Path(d)/'out'
            fr.mkdir()
            out.mkdir()
            (fr/'frostline-motion.jsonl').write_bytes(b'xxx')
            (out/'motion.jsonl').write_bytes(b'previous export')
            with self.assertRaisesRegex(M.MotionError, 'over --max-mb'):
                M.collect(fr, out, max_mb=2e-6)
            self.assertEqual((out/'motion.jsonl').read_bytes(), b'previous export')
            self.assertEqual([p.name for p in out.iterdir()], ['motion.jsonl'])

    def test_invalid_export_budgets_refused(self):
        with tempfile.TemporaryDirectory() as d:
            for limit in (0, -1, float('nan'), float('inf')):
                with self.assertRaisesRegex(M.MotionError, '--max-mb.*finite.*positive'):
                    M.collect(d, Path(d)/'out', max_mb=limit)

    def test_loader_iterates_jsonl_without_readlines(self):
        class Lines:
            def __init__(self, stream): self.stream = stream
            def __enter__(self): return self
            def __exit__(self, *args): self.stream.close()
            def __iter__(self): return iter(self.stream)
            def readlines(self): raise AssertionError('whole JSONL buffered')
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/'motion.jsonl'
            path.write_text(json.dumps({'k': 'F', 'n': 1, 't': 1, 'ch': []})+'\n')
            with mock.patch.object(M, 'open', side_effect=lambda *a, **kw: Lines(builtins.open(*a, **kw)), create=True):
                self.assertEqual(len(M.Motion(path).frames), 1)
