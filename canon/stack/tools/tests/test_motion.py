"""lab 4 L4-0196, L4-0197: frostline_motion's curve fitter on synthetic data (60 Hz samples with a start between frames), the
export loader (delta frames, gone layers, the two-segment ring), element resolution, stutter, the strip PNG, ui-tree --diff and
the `next` every error kind carries."""
import json
import math
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path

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


class FitterTest(unittest.TestCase):
    def fit(self, fn, dur, v0=60.0, v1=340.0, t_start=0.2, ch='cx'):
        tr = samples(fn, t_start, dur, v0, v1)
        with tempfile.TemporaryDirectory() as tmp:
            export(tmp, {'Box': tr})
            mo = M.Motion(tmp)
            lid = M.resolve(mo, 'Box')
            moves = M.analyze(mo, lid, [ch])
        self.assertEqual(len(moves), 1, moves)
        m = moves[0]
        self.assertAlmostEqual(m['start_s'] + 0.0, t_start - tr[0][0], delta=1.0 / FPS)
        return m

    def test_linear(self):
        m = self.fit(lambda t: clamp(t / 0.6), 0.6)
        self.assertEqual(m['class'], 'linear')
        self.assertAlmostEqual(m['duration_s'], 0.6, delta=0.5 / FPS)

    def test_ease_in_out(self):
        m = self.fit(lambda t: M.bezier(clamp(t / 0.8), 0.42, 0, 0.58, 1), 0.8)
        self.assertEqual(m['class'], 'cubic-bezier')
        self.assertEqual(m['curve'], 'ease-in-out')
        self.assertAlmostEqual(m['duration_s'], 0.8, delta=0.5 / FPS)

    def test_ease_in_and_out(self):
        self.assertEqual(self.fit(lambda t: M.bezier(clamp(t / 0.4), 0.42, 0, 1, 1), 0.4)['curve'], 'ease-in')
        self.assertEqual(self.fit(lambda t: M.bezier(clamp(t / 0.5), 0, 0, 0.58, 1), 0.5)['curve'], 'ease-out')

    def test_ios_default_ease(self):
        self.assertEqual(self.fit(lambda t: M.bezier(clamp(t / 0.35), 0.25, 0.1, 0.25, 1), 0.35)['curve'], 'ease (iOS default)')

    def test_custom_bezier(self):
        m = self.fit(lambda t: M.bezier(clamp(t / 0.5), 0.2, 0.9, 0.1, 1.0), 0.5)
        self.assertEqual(m['class'], 'cubic-bezier')
        self.assertEqual(m['curve'], 'custom')
        for got, want in zip(m['cubic_bezier'], (0.2, 0.9, 0.1, 1.0)):
            self.assertAlmostEqual(got, want, delta=0.08)

    def test_underdamped_spring(self):   # CASpringAnimation mass 1, stiffness 100, damping 10: omega 10, zeta 0.5
        m = self.fit(lambda t: M.spring(t, 10.0, 0.5), 1.5)
        self.assertEqual(m['class'], 'spring')
        self.assertAlmostEqual(m['spring']['damping_ratio'], 0.5, delta=0.01)
        self.assertAlmostEqual(m['spring']['stiffness'], 100, delta=2)
        self.assertAlmostEqual(m['overshoot_pct'], 16.3, delta=1.0)
        self.assertAlmostEqual(m['spring']['overshoot_pct_model'], 16.3, delta=0.5)

    def test_ios17_bounce_spring(self):   # springDuration 0.5 bounce 0.3 = response 0.5 s, damping ratio 0.7
        m = self.fit(lambda t: M.spring(t, 2 * math.pi / 0.5, 0.7), 1.0)
        self.assertEqual(m['class'], 'spring')
        self.assertAlmostEqual(m['spring']['response_s'], 0.5, delta=0.01)
        self.assertAlmostEqual(m['spring']['bounce'], 0.3, delta=0.02)
        self.assertAlmostEqual(m['overshoot_pct'], 4.6, delta=1.0)

    def test_critically_damped_spring_is_not_a_line(self):
        m = self.fit(lambda t: M.spring(t, 12.0, 1.0), 1.0)
        self.assertIn(m['class'], ('spring', 'cubic-bezier'))
        self.assertLess(m['residual_rms'], 0.01)

    def test_move_cut_by_the_end_is_truncated(self):
        tr = samples(lambda t: clamp(t / 0.6), 0.2, 0.6, 60, 340, pad=-0.3)   # the export stops half way
        with tempfile.TemporaryDirectory() as tmp:
            export(tmp, {'Box': tr})
            mo = M.Motion(tmp)
            m = M.analyze(mo, M.resolve(mo, 'Box'), ['cx'])[0]
        self.assertTrue(m.get('truncated'))

    def test_opacity_fade(self):
        tr = samples(lambda t: M.bezier(clamp(t / 0.5), 0, 0, 0.58, 1), 0.1, 0.5, 1.0, 0.2)
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)
            lines = [{'k': 'L', 'id': 2, 'p': 0, 'c': 'CALayer', 'v': 'UIView', 'ax': 'Fade'}]
            for n, (t, v) in enumerate(tr):
                lines.append({'k': 'F', 'n': n + 1, 't': t, 'ch': [[2, 0, 0, 10, 10, v, v, 1, 1, 0, 0, 0, 0]]})
            (p / 'motion.jsonl').write_text(''.join(json.dumps(x) + '\n' for x in lines))
            mo = M.Motion(p)
            ms = M.analyze(mo, M.resolve(mo, 'fade'))
        self.assertEqual([m['channel'] for m in ms], ['opacity'])
        self.assertEqual(ms[0]['curve'], 'ease-out')
        self.assertAlmostEqual(ms[0]['duration_s'], 0.5, delta=0.5 / FPS)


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
            self.assertEqual(M.resolve(mo, 'A'), ids['A'])   # the view, not its label layer
            self.assertEqual(M.resolve(mo, str(ids['A'] + 100)), ids['A'] + 100)
            self.assertEqual(M.resolve(mo, '#%d' % ids['A']), ids['A'])
            self.assertEqual(M.analyze(mo, ids['A'], ['cx'])[0]['class'], 'linear')
            self.assertEqual(M.moved(mo)[0]['label'], 'A')
            rows = M.timeline(mo, ids['A'])
            self.assertEqual(len(rows), len(tr))
            self.assertAlmostEqual(rows[-1]['cx'], 340, delta=0.01)
            with self.assertRaises(M.MotionError):
                M.resolve(mo, 'Nope')

    def test_tree_fallback_by_frame(self):
        tr = samples(lambda t: clamp(t / 0.3), 0.1, 0.3, 60, 200)
        with tempfile.TemporaryDirectory() as tmp:
            ids = export(tmp, {'A': tr})
            p = Path(tmp) / 'motion.jsonl'
            lines = [json.loads(x) for x in p.read_text().splitlines()]
            for x in lines:   # a SwiftUI-like layer: no label on the layer itself
                x.pop('ax', None)
            p.write_text(''.join(json.dumps(x) + '\n' for x in lines))
            (Path(tmp) / 'tree-start.json').write_text(json.dumps({'nodes': [{'label': 'Card', 'f': [20, 100, 80, 60], 'vis': True}]}))
            mo = M.Motion(tmp)
            self.assertEqual(M.resolve(mo, 'Card'), ids['A'])

    def test_stutter(self):
        ts = [k / 60.0 for k in range(120)]
        ts = ts[:50] + [t + 0.1 for t in ts[56:]]   # the main thread sleeps ~100 ms: 6 ticks lost, a 116.7 ms gap
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / 'motion.jsonl'
            p.write_text(''.join(json.dumps({'k': 'F', 'n': n + 1, 't': t, 'ch': []}) + '\n' for n, t in enumerate(ts)))
            r = M.stutter(M.Motion(p))
        self.assertEqual(len(r['hitches']), 1)
        self.assertAlmostEqual(r['hitches'][0]['gap_ms'], 1000 * (ts[50] - ts[49]), delta=0.01)
        self.assertEqual(r['hitches'][0]['missed'], round((ts[50] - ts[49]) * 60) - 1)
        self.assertAlmostEqual(r['period_ms'], 16.667, delta=0.01)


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
        self.assertIn('frostline up', F.default_next('no-session', 'tap'))
        self.assertIn('frostline down', F.default_next('busy', 'up'))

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
        a = p.parse_args(['motion', 'analyze', '/tmp/m', '--element', 'Card', '--plot', '/tmp/c.png'])
        self.assertEqual((a.cmd, a.action, a.dir, a.element), ('motion', 'analyze', '/tmp/m', 'Card'))
        a = p.parse_args(['record', '/tmp/t', '--slowmo', '8', '--strip'])
        self.assertEqual((a.slowmo, a.strip), (8, True))
        a = p.parse_args(['strip', '/tmp/t', '--every', '50', '--from', '100'])
        self.assertEqual((a.every, getattr(a, 'from')), (50.0, 100.0))
        a = p.parse_args(['wait-for', 'Done', '--gone', '--timeout', '5'])
        self.assertTrue(a.gone)
        a = p.parse_args(['ui-tree', '--diff'])
        self.assertTrue(a.diff)


if __name__ == '__main__':
    unittest.main()
