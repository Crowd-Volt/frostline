"""lab 4 L4-0196, L4-0197: frostline_motion's export loader (delta frames, gone layers, the two-segment ring) and moved list, the
strip PNG, ui-tree --diff and the `next` every error kind carries. The analysis is the Go analyzer's (`record analyze`,
canon/go/cli/recordanalyze, held to the old Python fitter's answers by its oracle test)."""
import json
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

from _scratch import run_folder_tmp

run_folder_tmp()   # fixtures in a device run folder: the motion export is opened beneath it, as in production
_kit = tempfile.TemporaryDirectory()   # frostline.py resolves a kit at import (as test_public_help does)
os.environ.setdefault('FROSTLINE_HOME', _kit.name)
os.environ.setdefault('FROSTLINE_STATE', _kit.name)

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import frostline_motion as M  # noqa: E402

FPS = 60.0


def samples(fn, t_start, dur, v0, v1, pad=0.3, fps=FPS, phase=0.37):
    """values of v0 -> v1 along progress fn(t - t_start), sampled at fps with the start between two frames"""
    out, k = [], 0
    while True:
        t = (k + phase) / fps
        if t > t_start + dur + pad:
            break
        out.append((t, v0 + (v1 - v0) * fn(t - t_start)))
        k += 1
    return out


def export(tmp, tracks, gone_at=None, split_at=None):
    """write a motion.jsonl like the observer does: tracks {label: [(t, cx)]} on a shared frame clock (same t for all)"""
    ids = {lab: i + 2 for i, lab in enumerate(tracks)}
    lines = [{'k': 'meta', 'v': 1, 'seg': 1, 'screen': [402, 874]}, {'k': 'L', 'id': 1, 'p': 0, 'c': 'UIWindowLayer', 'v': 'UIWindow'}]
    for lab, i in ids.items():
        lines.append({'k': 'L', 'id': i, 'p': 1, 'c': 'CALayer', 'v': 'UIView', 'ax': lab})
        lines.append({'k': 'L', 'id': i + 100, 'p': i, 'c': '_UILabelLayer', 'v': 'UILabel', 'ax': lab})
    ts = [t for t, _ in next(iter(tracks.values()))]
    prev = {}
    seg2 = []
    for n, t in enumerate(ts):
        ch = []
        if n == 0:
            ch.append([1, 0, 0, 402, 874, 1, 1, 1, 1, 0, 0, 0, 0])
        for lab, i in ids.items():
            v = tracks[lab][n][1]
            if prev.get(i) != v or n == 0:
                ch.append([i, v - 40, 100, 80, 60, 1, 1, 1, 1, 0, 0, 0, 0])
                ch.append([i + 100, v - 36, 118, 76, 24, 1, 1, 1, 1, 0, 0, 0, 0])
                prev[i] = v
        rec = {'k': 'F', 'n': n + 1, 't': 1000.0 + t, 'm': 1000.0 + t, 'ch': ch}
        if gone_at is not None and n == gone_at:
            rec['gone'] = [ids[list(ids)[-1]]]
        (seg2 if split_at is not None and n >= split_at else lines).append(rec)
    p = Path(tmp)
    if split_at is None:
        (p / 'motion.jsonl').write_text(''.join(json.dumps(x) + '\n' for x in lines))
    else:   # the ring: frostline-motion.1.jsonl (older), frostline-motion.jsonl (newer, opens with meta + layers + a keyframe)
        (p / 'frostline-motion.1.jsonl').write_text(''.join(json.dumps(x) + '\n' for x in lines))
        head = [x for x in lines if x['k'] in ('meta', 'L')]
        key = dict(seg2[0])
        key['ch'] = [[1, 0, 0, 402, 874, 1, 1, 1, 1, 0, 0, 0, 0]] + [
            [i, tracks[lab][split_at][1] - 40, 100, 80, 60, 1, 1, 1, 1, 0, 0, 0, 0] for lab, i in ids.items()]
        (p / 'frostline-motion.jsonl').write_text(''.join(json.dumps(x) + '\n' for x in head + [key] + seg2[1:]))
    return ids


def clamp(u):
    return 0.0 if u < 0 else 1.0 if u > 1 else u


class ExportTest(unittest.TestCase):
    def test_ring_segments_and_gone(self):
        tr = samples(lambda t: clamp(t / 0.6), 0.2, 0.6, 60, 340)
        tr2 = samples(lambda t: clamp(t / 0.3), 0.3, 0.3, 60, 200)[:len(tr)]
        tr = tr[:len(tr2)]
        with tempfile.TemporaryDirectory() as tmp:
            ids = export(tmp, {'A': tr, 'B': tr2}, gone_at=40, split_at=20)
            mo = M.Motion(tmp)   # reads the two ring files, older first
            self.assertEqual(len(mo.frames), len(tr))
            self.assertEqual([f[0] for f in mo.frames], list(range(1, len(tr) + 1)))
            ser = mo.series(ids['B'])
            self.assertIsNone(ser[-1][1])   # gone from frame 40
            self.assertIsNotNone(ser[39][1])
            self.assertEqual(M.moved(mo)[0]['label'], 'A')


class StripTest(unittest.TestCase):
    def test_strip_png(self):
        with tempfile.TemporaryDirectory() as tmp:
            rec = Path(tmp)
            (rec / 'frames').mkdir()
            rows = []
            for i in range(5):
                w, h = 40, 60
                px = bytes([i * 50, 0, 255 - i * 50, 255]) * (w * h)
                M.png_write(rec / 'frames' / ('%06d.png' % i), w, h, px)
                rows.append({'i': i, 't_ms': i * 100.0, 'present_ns': int((5 + i * 0.1) * 1e9)})
            (rec / 'frames.json').write_text(json.dumps({'frames': rows, 'scale': 1, 'time_base': 'app'}))
            r = M.strip(rec, rec / 'strip.png', every_ms=50, cols=3, start_ms=0)
            self.assertEqual(r['tiles'], 9)
            self.assertEqual(r['frames'], [0, 0, 1, 1, 2, 2, 3, 3, 4])   # the frame on screen at each step
            w, h, px = M.png_read(rec / 'strip.png')
            self.assertEqual(w, 3 * (40 + 6) + 6)
            r = M.strip(rec, rec / 'crop.png', count=3, crop=(10, 10, 20, 20))
            self.assertEqual(r['tile'], [20, 20])
            self.assertEqual(r['times_ms'], [0, 158.5, 317])   # default window: just before the first change to the last frame
            self.assertEqual(r['window_ms'], [83, 400])


class CliTest(unittest.TestCase):
    def test_every_error_kind_has_next(self):
        src = (HERE.parent / 'frostline_core.py').read_text()
        kinds = set(re.findall(r"Fail\('([a-z-]+)'", src))
        sys.path.insert(0, str(HERE.parent))
        import frostline_core as F
        missing = sorted(k for k in kinds if not F.default_next(k, 'x'))
        self.assertEqual(missing, [], 'error kinds without a next step')
        self.assertEqual(F.NEXT_BY_KIND['no-session'].said('d1')['next'], 'frostline app list')
        self.assertEqual(F.NEXT_BY_KIND['busy'].said('d1')['next'], 'frostline device list')

    def test_tree_diff(self):
        import frostline_core as F
        a = [{'i': 0, 'label': 'Home', 'cls': 'UILabel', 'f': [0, 0, 50, 20], 'vis': True},
             {'i': 1, 'label': 'Card', 'cls': 'UIView', 'f': [10, 100, 80, 60], 'vis': True},
             {'i': 2, 'label': 'Old', 'cls': 'UILabel', 'f': [0, 300, 50, 20], 'vis': True}]
        b = [{'i': 0, 'label': 'Home', 'cls': 'UILabel', 'f': [0, 0, 50, 20], 'vis': True},
             {'i': 1, 'label': 'Card', 'cls': 'UIView', 'f': [210, 100, 80, 60], 'vis': True},
             {'i': 2, 'label': 'New', 'cls': 'UIButton', 'f': [0, 300, 50, 20], 'vis': True}]
        d = F.tree_diff(a, b)
        self.assertEqual([x['label'] for x in d['added']], ['New'])
        self.assertEqual([x['label'] for x in d['removed']], ['Old'])
        self.assertEqual([(x['label'], x['was'][0], x['f'][0]) for x in d['changed']], [('Card', 10, 210)])
        self.assertEqual(d['same'], 1)

    def test_parser_has_the_new_commands(self):
        import frostline_core as F
        p = F.parser()
        for gone in (['motion', 'stop', '/tmp/m'], ['motion', 'analyze', '/tmp/m'], ['watch', 'Card', '--during', 'tap Go']):
            with self.assertRaises(SystemExit):   # §8 (d): the layer export rides a take; the readers are `record analyze`
                p.parse_args(gone)
        a = p.parse_args(['record', '/tmp/t', '--slowmo', '8', '--strip', '--layers'])
        self.assertEqual((a.slowmo, a.strip, a.layers), (8, True, True))
        a = p.parse_args(['wait', 'Done', '--gone', '--timeout', '5'])
        self.assertTrue(a.gone)
        a = p.parse_args(['look', '--raw', '--diff'])
        self.assertTrue(a.diff)


if __name__ == '__main__':
    unittest.main()
