"""lab 4 parity plan: parity_board.py. The store (verify, sidecars, refusal, index pin), the strict image pair (masks, SSIM,
pixel share) and the step directions (false pass first, false fail, diverge, Mac runs that were not valid).
Run (from canon/stack/scoreboard/tools): python3 -m unittest tests/test_parity_board.py"""
import hashlib
import importlib.util
import io
import json
import tarfile
import tempfile
import sys
import unittest
from pathlib import Path
from unittest import mock

spec = importlib.util.spec_from_file_location('parity_board_t', Path(__file__).resolve().parents[1] / 'parity_board.py')
P = importlib.util.module_from_spec(spec)
spec.loader.exec_module(P)


def _png(path, fill, box=None, boxfill=0):
    from PIL import Image, ImageDraw
    im = Image.new('L', (P.W1, P.H1), fill)
    if box:
        ImageDraw.Draw(im).rectangle(box, fill=boxfill)
    im.save(path)


def _app(root, name, files, sidecar=None):
    d = Path(root) / name
    (d / 'mac').mkdir(parents=True)
    lines = []
    for rel, data in files.items():
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        (d / rel).write_bytes(data)
        lines.append('%s  %s' % (hashlib.sha256(data).hexdigest(), rel))
    (d / 'SHA256SUMS').write_text('\n'.join(lines) + '\n')
    return d


class Namesakes(unittest.TestCase):
    """elements with one identity (two map clusters "2 places") are paired by place: tree order differs between runs"""

    @staticmethod
    def node(y, **kw):
        n = {'type': 'other', 'type_raw': 1, 'id': '', 'label': '2 places', 'frame': [100, y, 40, 40], 'enabled': True}
        n.update(kw)
        return n

    def test_swapped_order_agrees(self):
        mac = [self.node(100, hittable=True), self.node(400, hittable=False)]
        r = P.tree_pair(mac, [self.node(401, hittable=False), self.node(100, hittable=True)])
        self.assertTrue(r['ok'], r)
        self.assertEqual((r['present'], r['missing_count'], r['extra_count']), (2, 0, 0))

    def test_what_differs_by_place_still_differs(self):
        mac = [self.node(100, hittable=True), self.node(400, hittable=False)]
        r = P.tree_pair(mac, [self.node(400, hittable=True), self.node(100, hittable=False)])
        self.assertEqual((len(r['hit_false_pass']), len(r['hit_false_fail'])), (1, 1))
        r = P.tree_pair(mac, [self.node(403), self.node(100)])
        self.assertEqual([f['max_pt'] for f in r['frame_off']], [3])
        self.assertFalse(r['ok'])

    def test_the_missing_and_the_extra_one_are_chosen_by_place(self):
        mac = [self.node(100), self.node(250), self.node(400)]
        r = P.tree_pair(mac, [self.node(400), self.node(100)])
        self.assertEqual((r['missing_count'], r['frame_off']), (1, []))
        m, l = P.keyed_pair(mac, [self.node(400), self.node(100)])
        self.assertEqual([m[k]['frame'][1] for k in m if k not in l], [250])
        m, l = P.keyed_pair(mac[::2], [self.node(250), self.node(400), self.node(100)])
        self.assertEqual([l[k]['frame'][1] for k in l if k not in m], [250])

    def test_as_many_pairs_within_tolerance_as_there_can_be(self):
        # nearest-first would take 3.0 with 1.6 (1.4 pt) and leave 0 with 4.5; both pair within 2 pt the other way
        r = P.tree_pair([self.node(0), self.node(3.0)], [self.node(4.5), self.node(1.6)])
        self.assertTrue(r['ok'], r)

    def test_stacked_namesakes_keep_tree_order(self):
        mac = [self.node(100, hittable=True), self.node(100, hittable=False)]
        self.assertTrue(P.tree_pair(mac, [dict(n) for n in mac])['ok'])
        self.assertFalse(P.tree_pair(mac, [dict(n) for n in mac[::-1]])['ok'])


class Store(unittest.TestCase):
    def test_add_verify_sidecar_index(self):
        with tempfile.TemporaryDirectory() as t:
            src = _app(Path(t) / 'src', 'W7-99-probe', {'app.tar.gz': b'bundle', 'mac/00-first.png': b'png'})
            (src / '._app.tar.gz').write_bytes(b'appledouble')          # dropped on add
            (src / 'flow.json').write_text('{}')                        # lab-made: refused unless named in --ignore
            store = Path(t) / 'store'; store.mkdir()
            r = P.store_add([src], store, 'ios26.5-23F77', 'xcode27.2', 'test')
            self.assertFalse(r[0]['added']); self.assertIn('unlisted: flow.json', r[0]['why'])
            r = P.store_add([src], store, 'ios26.5-23F77', 'xcode27.2', 'test', ignore=['flow.json'])
            self.assertTrue(r[0]['added'])
            d = store / 'ios26.5-23F77/xcode27.2/W7-99-probe'
            self.assertFalse((d / '._app.tar.gz').exists())
            self.assertEqual(json.loads((d / 'CAPTURE.json').read_text())['dropped_unlisted'], ['flow.json'])
            row = Path(t) / 'mac-results.row'; row.write_text('W7-99-probe\twave7\tok\n')
            self.assertTrue(P.store_sidecar(store, 'W7-99-probe', row, 'mirror')['added'])
            self.assertEqual(P.verify_app(d), [])
            doc, h1 = P.store_index(store)
            self.assertEqual(len(doc['apps']), 1)
            (d / 'mac-results.row').write_text('changed\n')            # a changed sidecar no longer verifies
            self.assertIn('sidecar differs or missing: mac-results.row', P.verify_app(d))
            doc, h2 = P.store_index(store)
            self.assertEqual(doc['apps'], []); self.assertNotEqual(h1, h2)
            with self.assertRaises(SystemExit):                          # never replaces a capture with other content
                P.store_add([_app(Path(t) / 'src2', 'W7-99-probe', {'app.tar.gz': b'other'})], store, 'ios26.5-23F77',
                            'xcode27.2', 'x')

    def test_tar_source(self):
        with tempfile.TemporaryDirectory() as t:
            src = _app(Path(t) / 'src', 'W7-98-tar', {'app.tar.gz': b'b', 'mac/00-first.png': b'p'})
            tp = Path(t) / 'x.tar.gz'
            with tarfile.open(tp, 'w:gz') as tf:
                tf.add(src, arcname='W7-98-tar')
            store = Path(t) / 'store'; store.mkdir()
            self.assertTrue(P.store_add([tp], store, 'ios26.5-23F77', None, 's')[0]['added'])
            self.assertTrue((store / 'ios26.5-23F77/xcode-unknown/W7-98-tar/SHA256SUMS').exists())


class Images(unittest.TestCase):
    def test_strict_pair_and_masks(self):
        with tempfile.TemporaryDirectory() as t:
            a, b, c = (Path(t) / n for n in ('a.png', 'b.png', 'c.png'))
            _png(a, 200, (40, 300, 360, 380), 30)
            _png(b, 200, (40, 300, 360, 380), 30)
            _png(c, 200, (40, 500, 360, 580), 30)                      # the same bar 200 pt lower
            ssim, diff = P.strict_pair(a, b)
            self.assertGreater(ssim, 0.99); self.assertEqual(diff, 0.0)
            ssim, diff = P.strict_pair(a, c)
            self.assertLess(ssim, P.IMG_T); self.assertGreater(diff, P.PIX_FRAC)
            _png(b, 200, (40, 300, 360, 380), 30); _png(c, 200, (40, 300, 360, 380), 30)
            from PIL import Image, ImageDraw
            im = Image.open(c); ImageDraw.Draw(im).rectangle((0, 0, 401, 50), fill=0); im.save(c)   # status bar differs
            self.assertGreater(P.strict_pair(b, c)[0], 0.99)          # always masked
            im = Image.open(c); ImageDraw.Draw(im).rectangle((100, 600, 300, 700), fill=0); im.save(c)
            self.assertGreater(P.strict_pair(b, c)[1], 0.0)
            self.assertEqual(P.strict_pair(b, c, [{'x': 100, 'y': 600, 'w': 201, 'h': 101}])[1], 0.0)   # a declared live region


class Directions(unittest.TestCase):
    def _ds(self, t, steps, mac_valid=True):
        lin = Path(t) / 'lin'; lin.mkdir(exist_ok=True)
        for s in steps:
            if s.get('_lin'):
                _png(lin / (s['step'] + '.png'), 200)
        return {'app': 'X', 'mac_valid': mac_valid, 'lin_dir': str(lin),
                'steps': [{k: v for k, v in s.items() if not k.startswith('_')} for s in steps]}

    def test_rows(self):
        with tempfile.TemporaryDirectory() as t:
            ds = self._ds(t, [
                {'step': '00-first', 'verdict': 'match', 'ssim': 0.97, 'recall': 1.0, 'mac_labels': 5, '_lin': True},
                {'step': '01-a', 'verdict': 'tree', 'ssim': 0.97, 'recall': 0.5, 'mac_labels': 6, '_lin': True},
                {'step': '02-b', 'verdict': 'blank', 'mac_blank': True, '_lin': True},          # Apple blank, Frostline drew
                {'step': '03-mac-only', 'verdict': 'missing'},                                   # Frostline never got there
                {'step': '04-c', 'verdict': 'blank', 'linux_blank': True, 'mac_blank': True}])
            r = P.score_app(ds, None, [])
            got = [x['result'] for x in r['steps']]
            self.assertEqual(got, ['agree', 'diverge', 'false_pass', 'false_fail', 'both_fail'])
            self.assertEqual((r['compared'], r['agree'], r['false_pass'], r['false_fail'], r['diverge']), (4, 1, 1, 1, 1))
            self.assertEqual(r['score'], 0.25)
            self.assertEqual(r['steps'][0]['mode'], 'coarse')

    def test_mac_run_not_valid(self):
        with tempfile.TemporaryDirectory() as t:
            ds = self._ds(t, [
                {'step': '00-first', 'verdict': 'match', 'ssim': 0.97, 'recall': 1.0, 'mac_labels': 5, '_lin': True},
                {'step': '01-a', 'verdict': 'diff', 'ssim': 0.5, 'recall': 1.0, 'mac_labels': 5, '_lin': True},
                {'step': '02-mac-only', 'verdict': 'missing'}], mac_valid=False)
            got = [x['result'] for x in P.score_app(ds, None, [])['steps']]
            self.assertEqual(got, ['agree', 'false_pass', 'both_fail'])   # Frostline went on where Apple's run did not

    def test_summary_headline_first(self):
        with tempfile.TemporaryDirectory() as t:
            res = Path(t) / 'res'; res.mkdir()
            ds = self._ds(t, [{'step': '00-first', 'verdict': 'blank', 'mac_blank': True, '_lin': True}])
            (res / 'X.diffsmoke.json').write_text(json.dumps(ds))
            s = P.score([str(res)], None, Path(t) / 'out', 'kit', None, True)
            self.assertEqual(s['false_pass'], 1)
            self.assertTrue((Path(t) / 'out/SUMMARY.md').read_text().startswith('**False passes (pass on Frostline, fail on Apple): 1**'))
            self.assertEqual(json.loads((Path(t) / 'out/X.parity.json').read_text())['false_pass'], 1)




# ------------------------------------------------------------------------------------------------------- board v2 (XCUITest)
def _node(i, t, tid, label, frame, hit=None, enabled=True, type_name='button'):
    n = {'i': i, 'type_raw': t, 'type': type_name, 'id': tid, 'label': label, 'frame': frame, 'enabled': enabled}
    if hit is not None:
        n['hittable'] = hit
    return n


def _side(root, app, steps, trees, pngs=None, motion=None):
    d = Path(root) / app
    d.mkdir(parents=True)
    (d / 'steps.jsonl').write_text(''.join(json.dumps(s) + '\n' for s in steps))
    for name, nodes in trees.items():
        (d / (name + '.tree.json')).write_text(json.dumps({'nodes': nodes}))
    for name, (fill, box) in (pngs or {}).items():
        _png(d / (name + '.png'), fill, box)
    for name, text in (motion or {}).items():
        (d / ('motion-%s.jsonl' % name)).write_text(text)
    return d


def _motion(label, y0, y1, dur, n=90):
    """a motion export with one labelled layer moving y0 -> y1 by smoothstep over dur seconds, 60 Hz"""
    lines = [json.dumps({'k': 'meta', 'v': 1, 'pid': 1, 'seg': 1, 'screen': [402, 874], 'scale': 3.0, 't': 0, 'm': 0}),
             json.dumps({'k': 'L', 'id': 1, 'p': 0, 'c': 'CALayer', 'v': 'UIView', 'ax': label})]
    for f in range(n):
        t = f / 60
        u = min(1.0, max(0.0, (t - 0.2) / dur))
        y = y0 + (y1 - y0) * (u * u * (3 - 2 * u))
        lines.append(json.dumps({'k': 'F', 'n': f + 1, 't': t, 'm': t, 'ts': t, 'tt': t + 1 / 60, 'nl': 1, 'us': 5,
                                 'ch': [[1, 40, round(y, 2), 320, 200, 1, 1, 1, 1, 0, 0, 0, 0]]}))
    return '\n'.join(lines) + '\n'


class BoardV2(unittest.TestCase):
    def test_directions(self):
        with tempfile.TemporaryDirectory() as t:
            ms = [{'step': 's0', 'ok': True}, {'step': 's1', 'ok': False, 'why': 'target exists, not hittable'},
                  {'step': 's2', 'ok': True}, {'step': 's3', 'ok': False}, {'step': 's4', 'ok': True}]
            ls = [{'step': 's0', 'ok': True}, {'step': 's1', 'ok': True}, {'step': 's2', 'ok': False, 'why': 'expect missing: X'},
                  {'step': 's3', 'ok': False}]
            _side(t + '/mac', 'a', ms, {}); _side(t + '/lin', 'a', ls, {})
            r = P.score_xct_app('a', t + '/mac/a', t + '/lin/a')
            res = {x['step']: x['result'] for x in r['steps']}
            self.assertEqual(res, {'s0': 'agree', 's1': 'false_pass', 's2': 'false_fail', 's3': 'both_fail', 's4': 'false_fail'})
            self.assertEqual((r['false_pass'], r['false_fail'], r['compared'], r['lin_missing']), (1, 2, 4, 1))

    def test_mac_app_absent_steps_are_both_fail(self):
        """12-14 N3-Avalonia: the app crashed at launch on the Mac too (crash report beside its captures), so every Mac capture
        holds the home screen and `"tree": "snapshot failed"` (XCUITest cannot read an app that is not running). Those steps
        scored false_fail against Frostline and sat in the denominator. Any app whose Mac tree read failed at a step was not
        running there: the step is both_fail; a step with no capture (launch) is too when no Mac capture ever read the app."""
        gone = 'snapshot failed'
        with tempfile.TemporaryDirectory() as t:   # crashed at launch: launch ok, every capture unreadable
            ms = [{'step': 'launch', 'do': 'launch', 'ok': True}, {'step': '00', 'ok': True, 'png': '00.png', 'tree': gone},
                  {'step': '01', 'ok': False, 'tree': gone, 'why': 'none of the labels is a hittable button'},
                  {'step': '02', 'ok': True, 'png': '02.png', 'tree': gone}]
            _side(t + '/mac', 'a', ms, {}); _side(t + '/lin', 'a', [{'step': 'launch', 'ok': False}], {})
            r = P.score_xct_app('a', t + '/mac/a', t + '/lin/a')
            self.assertEqual({x['step']: x['result'] for x in r['steps']},
                             {'launch': 'both_fail', '00': 'both_fail', '01': 'both_fail', '02': 'both_fail'})
            self.assertEqual((r['compared'], r['score'], r['false_fail'], r['both_fail']), (0, None, 0, 4))
            self.assertEqual(r['steps'][1]['mac_why'], P.MAC_APP_ABSENT)
        with tempfile.TemporaryDirectory() as t:   # crashed mid-run: only the unreadable step leaves the denominator
            nodes = [_node(1, 9, 'go', 'Go', [151, 36, 100, 44], hit=True)]
            ms = [{'step': 'launch', 'do': 'launch', 'ok': True}, {'step': 's0', 'ok': True, 'tree': 's0.tree.json'},
                  {'step': 's1', 'ok': True, 'tree': gone}]
            ls = [{'step': 'launch', 'ok': True}, {'step': 's0', 'ok': True, 'tree': 's0.tree.json'},
                  {'step': 's1', 'ok': True, 'tree': 's1.tree.json'}]
            _side(t + '/mac', 'a', ms, {'s0': nodes}); _side(t + '/lin', 'a', ls, {'s0': nodes, 's1': nodes})
            r = P.score_xct_app('a', t + '/mac/a', t + '/lin/a')
            self.assertEqual({x['step']: x['result'] for x in r['steps']}, {'launch': 'agree', 's0': 'agree', 's1': 'both_fail'})
            self.assertEqual((r['compared'], r['score']), (2, 1.0))

    def test_tree_pair(self):
        mac = [_node(0, 2, '', 'App', [0, 0, 402, 874], type_name='application'),
               _node(1, 9, 'go', 'Go', [151, 36, 100, 44], hit=True),
               _node(2, 9, '', 'Later', [10, 500, 100, 44], hit=False),
               _node(3, 48, 'late.taps', 'taps=1', [10, 600, 100, 20], type_name='staticText'),
               _node(4, 75, '', 'Row 1', [0, 100, 402, 82.33], type_name='cell'),
               _node(5, 9, '', 'Gone', [0, 0, 10, 10])]
        lin = [_node(0, 2, '', 'App', [0, 0, 402, 874], type_name='application'),
               _node(1, 9, 'go', 'Go', [151, 37, 100, 44], hit=True),          # 1 pt: within FRAME_PT
               _node(2, 9, '', 'Later', [10, 500, 100, 44], hit=True),         # Frostline: hittable, Apple: not
               _node(3, 48, 'late.taps', 'taps=0', [10, 600, 100, 20], type_name='staticText'),
               _node(4, 75, '', 'Row 1', [0, 103, 402, 83], type_name='cell'),  # 3 pt lower
               _node(6, 9, '', 'Extra', [0, 0, 10, 10])]
        r = P.tree_pair(mac, lin)
        self.assertFalse(r['ok'])
        self.assertEqual(r['hit_false_pass'], ["button 'Later'"])
        self.assertEqual([x['element'] for x in r['frame_off']], ["cell 'Row 1'"])
        self.assertEqual(r['missing'], ["button 'Gone'"])
        self.assertEqual(r['extra'], ["button 'Extra'"])
        # the echo element is matched by id; its differing label is a behaviour row, not a missing element
        self.assertEqual(r['behaviour_diff'], [{'id': 'late.taps', 'mac': 'taps=1', 'lin': 'taps=0'}])
        self.assertTrue(P.tree_pair(mac, mac)['ok'])

    def test_step_checks_and_summary(self):
        with tempfile.TemporaryDirectory() as t:
            nodes = [_node(1, 9, 'go', 'Go', [151, 36, 100, 44], hit=True)]
            st = [{'step': 'a', 'ok': True, 'png': 'a.png', 'tree': 'a.tree.json'},
                  {'step': 'b', 'ok': True, 'png': 'b.png', 'tree': 'b.tree.json'}]
            card = (40, 100, 120, 140)
            _side(t + '/mac', 'x', st, {'a': nodes, 'b': nodes}, {'a': (240, card), 'b': (240, card)})
            _side(t + '/lin', 'x', st, {'a': nodes, 'b': nodes}, {'a': (240, card), 'b': (240, (40, 300, 360, 600))})
            s = P.score_xct(t + '/mac', t + '/lin', t + '/out', 'test kit')
            self.assertEqual((s['agree'], s['diverge'], s['false_pass']), (1, 1, 0))
            self.assertEqual(s['failed_checks']['image'], 1)
            md = (Path(t) / 'out' / 'SUMMARY.md').read_text().splitlines()[0]
            self.assertTrue(md.startswith('**False passes (step passes on Frostline, fails on Apple): 0**'))
            self.assertIn('scale-1x', s['known_divergences'])
            self.assertIn('## Known divergences', (Path(t) / 'out' / 'SUMMARY.md').read_text())

    def test_motion_pair(self):
        """the board reads both exports with `record analyze` (the Go analyzer), as the front runs it"""
        sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'tools' / 'tests'))
        import record_analyze_front
        front = record_analyze_front.front()
        if front is None:
            self.skipTest('no Go toolchain to build record analyze')
        analyze = P._record_analyze(str(front))
        with tempfile.TemporaryDirectory() as t:
            a, b, c = Path(t) / 'a.jsonl', Path(t) / 'b.jsonl', Path(t) / 'c.jsonl'
            a.write_text(_motion('Card', 900, 470, 0.5)); b.write_text(_motion('Card', 900, 470, 0.5))
            c.write_text(_motion('Card', 900, 470, 0.8))
            same = P.motion_pair(a, b, analyze=analyze)
            self.assertTrue(same['ok'], same)
            slow = P.motion_pair(a, c, analyze=analyze)
            self.assertFalse(slow['ok'])
            self.assertTrue(any('duration' in (m.get('why') or '') for m in slow['moves']), slow)
            gone = Path(t) / 'gone.jsonl'
            gone.write_text(_motion('Other', 900, 470, 0.5))
            self.assertEqual(P.motion_pair(a, gone, analyze=analyze)['moves'][0]['why'], 'not found on Frostline')
            broken = P.motion_pair(a, Path(t) / 'missing.jsonl', analyze=analyze)
            self.assertIsNone(broken['ok'])
            self.assertIn('no motion export in', broken['why'])

    def test_motion_pair_without_the_front_is_not_scored(self):
        with mock.patch.object(P, '_front', return_value=None):
            r = P.motion_pair('a.jsonl', 'b.jsonl')
        self.assertEqual(r, {'ok': None, 'why': 'the frostline front (record analyze) was not found'})


class Scale(unittest.TestCase):
    def test_compare_at_3x(self):
        """a 1 pt layout shift is 1 px at 1x (inside the 3x3 antialiasing tolerance) but 3 px at --scale 3: only 3x counts it"""
        from PIL import Image, ImageDraw
        with tempfile.TemporaryDirectory() as t:
            a, b = Path(t) / 'a.png', Path(t) / 'b.png'
            for p, dy in ((a, 0), (b, 3)):
                im = Image.new('L', (P.W1 * 3, P.H1 * 3), 240)
                d = ImageDraw.Draw(im)
                for y in range(400, 2400, 36):
                    d.rectangle([60, y + dy, 1140, y + dy + 11], fill=40)
                im.save(p)
            try:
                P.SCALE = 3
                s3, d3 = P.strict_pair(a, b)
                self.assertEqual(P._mask(()).shape, (P.H1 * 3, P.W1 * 3))
            finally:
                P.SCALE = 1
            s1, d1 = P.strict_pair(a, b)
            self.assertLessEqual(d1, P.PIX_FRAC)
            self.assertGreater(d3, P.PIX_FRAC)


def _batch(root, apps):
    """a Mac batch OUT dir: apps/<app>/{steps.jsonl,x.png}, env/, one SHA256SUMS over everything"""
    out = Path(root) / 'out'; lines = []
    files = {'env/xcode-version.txt': b'Xcode 27.2\n', 'summary.txt': b'ok\n'}
    for a in apps:
        files['apps/%s/steps.jsonl' % a] = b'{"step":"s0","ok":true}\n'
        files['apps/%s/s0.tree.json' % a] = b'[]'
    for rel, data in files.items():
        (out / rel).parent.mkdir(parents=True, exist_ok=True); (out / rel).write_bytes(data)
        lines.append('%s  ./%s' % (hashlib.sha256(data).hexdigest(), rel))
    (out / 'SHA256SUMS').write_text('\n'.join(lines) + '\n')
    (out / 'apps' / apps[0] / 'result.xcresult').mkdir(); (out / 'apps' / apps[0] / 'result.xcresult' / 'Info.plist').write_bytes(b'x')
    return out


class StoreSet(unittest.TestCase):
    def test_labelled_set_has_its_own_index_and_never_joins_the_old_one(self):
        with tempfile.TemporaryDirectory() as t:
            store = Path(t) / 'store'; store.mkdir()
            old = _app(t, 'F1-Old', {'a.png': b'1'})
            P.store_add([old], store, 'rt', 'xcode27.2', 'old')
            _, h_old = P.store_index(store)
            r = P.store_add_set(_batch(t, ['probe', 'other']), store, 'rt', 'xcode27.2', 'b1', {'locale': 'en_US'}, 'test')
            self.assertEqual(sorted(x['app'] for x in r['apps']), ['_set', 'other', 'probe'])
            self.assertEqual(r['dropped_unlisted'], ['apps/probe/result.xcresult'])
            doc, h_new = P.store_index(store, 'b1')
            self.assertEqual(sorted(a['app'] for a in doc['apps']), ['other', 'probe'])
            self.assertEqual(doc['seed'], {'locale': 'en_US'})
            self.assertTrue(all(x['ok'] for x in doc['set_files']))
            self.assertTrue((store / 'INDEX.b1.json').is_file())
            doc_old, h_old2 = P.store_index(store)   # the unlabelled index is unchanged by the new set
            self.assertEqual([a['app'] for a in doc_old['apps']], ['F1-Old']); self.assertEqual(h_old, h_old2)
            with self.assertRaises(SystemExit):   # a set is never replaced
                P.store_add_set(_batch(Path(t) / 'again', ['probe']), store, 'rt', 'xcode27.2', 'b1', {}, 'test')

    def test_batch_must_match_its_sums(self):
        with tempfile.TemporaryDirectory() as t:
            out = _batch(t, ['probe']); (out / 'summary.txt').write_bytes(b'changed')
            with self.assertRaises(SystemExit):
                P.store_add_set(out, t, 'rt', 'x', 'b1', {}, 's')


class XctMajority(unittest.TestCase):
    def _run(self, d, results, hit=()):
        d = Path(d); d.mkdir(parents=True)
        steps = [{'step': s, 'result': r, 'checks': {'tree': {'mac_elements': 2, 'present': 2, 'missing_count': 0, 'frame_off': [],
                  'hit_false_pass': list(hit), 'hit_false_fail': [], 'enabled_diff': [], 'behaviour_diff': []}}
                  if r in ('agree', 'diverge', 'blank') else {}, **({'reason': P.MAC_BLANK} if r == P.NO_VALID_MAC_REFERENCE else {})}
                 for s, r in results.items()]
        (d / 'app.xct-parity.json').write_text(json.dumps({'steps': steps}))
        return d

    def test_majority_and_flaky(self):
        with tempfile.TemporaryDirectory() as t:
            r1 = self._run(Path(t) / 'r1', {'a': 'agree', 'b': 'agree', 'c': 'false_pass'})
            r2 = self._run(Path(t) / 'r2', {'a': 'agree', 'b': 'diverge', 'c': 'agree'})
            r3 = self._run(Path(t) / 'r3', {'a': 'agree', 'b': 'diverge', 'c': 'agree'})
            sm, rows = P.majority([r1, r2, r3], Path(t) / 'out', 'k')
            self.assertEqual((sm['agree'], sm['diverge'], sm['false_pass']), (2, 1, 0))
            self.assertEqual(sm['flaky_steps'], 2)
            self.assertEqual(sm['elements']['mac'], 6)

    def test_blank_is_worse_than_agree_and_compared(self):
        with tempfile.TemporaryDirectory() as t:
            r1 = self._run(Path(t) / 'r1', {'a': 'blank', 'b': 'blank'})
            r2 = self._run(Path(t) / 'r2', {'a': 'agree', 'b': 'blank'})
            sm, rows = P.majority([r1, r2], Path(t) / 'out', 'k')
            self.assertEqual((sm['agree'], sm['blank'], sm['compared']), (0, 2, 2))   # a tie between blank and agree is blank
            self.assertEqual(sm['per_app'][0]['blank'], 2)

    def test_blank_runs_still_feed_the_element_gate(self):
        """REV-2268 #1: a blank run's tree was compared; its hittable false pass must reach the gate"""
        with tempfile.TemporaryDirectory() as t:
            runs = [self._run(Path(t) / r, {'a': 'blank'}, hit=["button 'Pay'"]) for r in ('r1', 'r2', 'r3')]
            sm, rows = P.majority(runs, Path(t) / 'out', 'k')
            self.assertEqual(rows[0]['steps'][0].get('hit_false_pass'), ["button 'Pay'"])

    def test_mac_blank_step_still_counts_where_frostline_failed_it(self):
        """REV-2268 #3/#4: the Mac-blank exclusion holds only where both ran the step; no store index is needed for it"""
        nv = P.NO_VALID_MAC_REFERENCE
        for res, want in ((['false_fail', nv], 'false_fail'), ([nv, nv, 'false_fail'], nv), ([nv, nv], nv)):
            with tempfile.TemporaryDirectory() as t:
                runs = [self._run(Path(t) / ('r%d' % i), {'a': r}) for i, r in enumerate(res)]
                sm, rows = P.majority(runs, Path(t) / 'out', 'k')   # no --store
                self.assertEqual(rows[0]['steps'][0]['majority'], want, res)
                self.assertEqual(sm['compared'], 0 if want == nv else 1)
                self.assertEqual(rows[0]['steps'][0]['runs'], res)   # every run listed, and a mixed step is flaky
                self.assertEqual(sm['flaky_steps'], int(len(set(res)) > 1))


class Blank(unittest.TestCase):
    """12-07: an all-black Frostline capture was 'not scored' and the step counted AGREE (G4-Swifty360's black video on every
    golden board). A one-colour capture on either side can never agree."""

    def _pic(self, d, name, fill, boxes=(), size=None, noise=0):
        import numpy as np
        from PIL import Image, ImageDraw
        w, h = size or (P.W1 * 3, P.H1 * 3)
        im = Image.new('L', (w, h), fill)
        for box, ink in boxes:
            ImageDraw.Draw(im).rectangle(box, fill=ink)
        if noise:
            a = np.asarray(im, dtype=np.int16) + np.random.default_rng(1).integers(-noise, noise + 1, (h, w))
            im = Image.fromarray(np.clip(a, 0, 255).astype(np.uint8))
        p = Path(d) / name
        im.save(p)
        return p

    def test_blank_capture(self):
        with tempfile.TemporaryDirectory() as t:
            status_bar = ((60, 40, 200, 90), 255)           # a clock in the status bar is not content
            for name, fill, boxes, noise in (('black', 0, [], 0), ('white', 255, [], 0), ('grey', 128, [], 0),
                                             ('video-noise', 6, [], 3), ('clock-only', 0, [status_bar], 0)):
                self.assertTrue(P.blank_capture(self._pic(t, name + '.png', fill, boxes, noise=noise)), name)
            for name, fill, boxes in (('glyph', 0, [((600, 1300, 660, 1360), 200)]),             # a 20 pt glyph on black
                                      ('card', 235, [((60, 300, 1140, 900), 221)]),               # a low-contrast card
                                      ('spinner', 255, [((580, 1290, 620, 1330), 150)])):         # a small spinner on white
                self.assertFalse(P.blank_capture(self._pic(t, name + '.png', fill, boxes)), name)
            from PIL import Image
            colour = Image.new('RGB', (P.W1, P.H1), (200, 0, 0))
            colour.paste((0, 100, 0), (40, 300, 360, 600))   # green on red, nearly equal grey
            colour.save(Path(t) / 'colour.png')
            self.assertFalse(P.blank_capture(Path(t) / 'colour.png'))
            Image.new('RGB', (P.W1, P.H1), (200, 0, 0)).save(Path(t) / 'red.png')
            self.assertTrue(P.blank_capture(Path(t) / 'red.png'))
            import numpy as np
            deep = np.full((P.H1, P.W1), 30000, dtype=np.uint16); deep[300:600, 40:360] = 20000
            Image.fromarray(deep).save(Path(t) / 'deep.png')   # 16-bit grey with content
            self.assertFalse(P.blank_capture(Path(t) / 'deep.png'))
            landscape = self._pic(t, 'land.png', 0, [((1000, 400, 1100, 500), 255)], size=(P.H1 * 3, P.W1 * 3))
            self.assertFalse(P.blank_capture(landscape))
            self.assertTrue(P.blank_capture(self._pic(t, 'land-black.png', 0, size=(P.H1 * 3, P.W1 * 3))))

    def _board(self, t, mac_fill, mac_boxes, lin_fill, lin_boxes):
        nodes = [_node(1, 9, 'go', 'Go', [151, 36, 100, 44], hit=True)]
        st = [{'step': 'a', 'ok': True, 'png': 'a.png', 'tree': 'a.tree.json'}]
        for side, fill, boxes in (('mac', mac_fill, mac_boxes), ('lin', lin_fill, lin_boxes)):
            d = _side(t + '/' + side, 'x', st, {'a': nodes})
            self._pic(d, 'a.png', fill, boxes, size=(P.W1, P.H1))
        return P.score_xct(t + '/mac', t + '/lin', t + '/out', 'test kit')

    def test_frostline_blank_is_its_own_result_and_never_agrees(self):
        video = [((40, 200, 360, 500), 90), ((100, 250, 300, 400), 200)]
        with tempfile.TemporaryDirectory() as t:
            s = self._board(t, 0, video, 0, [])           # Apple played the video, Frostline drew black (same tree)
            row = json.loads((Path(t) / 'out' / 'x.xct-parity.json').read_text())['steps'][0]
            self.assertEqual(row['result'], 'blank')
            self.assertEqual((s['agree'], s['blank'], s['compared'], s['per_app'][0]['score']), (0, 1, 1, 0.0))
            self.assertIs(row['checks']['image']['ok'], False)
            self.assertEqual(s['failed_checks']['image_blank'], 1)
            self.assertIn('blank 1', (Path(t) / 'out' / 'SUMMARY.md').read_text())
        with tempfile.TemporaryDirectory() as t:   # white is as blank as black
            self.assertEqual(self._board(t, 255, [((40, 200, 360, 260), 0)], 255, [])['blank'], 1)

    def test_mac_blank_with_frostline_never_reaching_the_step_is_a_false_fail(self):
        nodes = [_node(1, 9, 'go', 'Go', [151, 36, 100, 44], hit=True)]
        with tempfile.TemporaryDirectory() as t:
            d = _side(t + '/mac', 'x', [{'step': 'a', 'ok': True, 'png': 'a.png', 'tree': 'a.tree.json'}], {'a': nodes})
            self._pic(d, 'a.png', 0, size=(P.W1, P.H1))
            _side(t + '/lin', 'x', [], {})
            s = P.score_xct(t + '/mac', t + '/lin', t + '/out', 'test kit')
            self.assertEqual((s['false_fail'], s['compared'], s[P.NO_VALID_MAC_REFERENCE]), (1, 1, 0))

    def test_mac_blank_is_no_valid_reference_even_when_frostline_is_blank_too(self):
        for lin_boxes in ([], [((40, 200, 360, 500), 200)]):
            with tempfile.TemporaryDirectory() as t:
                s = self._board(t, 0, [], 0, lin_boxes)
                self.assertEqual((s['agree'], s['compared'], s[P.NO_VALID_MAC_REFERENCE]), (0, 0, 1))
                self.assertEqual(s['no_valid_mac_reference_steps'][0]['reason'], P.MAC_BLANK)


# ---- lab 4 t92: the release gate --------------------------------------------------------------------------------------
def _gate_fixture(tmp, steps, flaky=0, runs=3, index='a' * 64):
    import json as _j
    from pathlib import Path as _P
    apps = {}
    for app, step, res, efp in steps:
        a = apps.setdefault(app, {'app': app, 'agree': 0, 'steps': []})
        row = {'step': step, 'majority': res, 'runs': [res] * runs}
        if efp:
            row['hit_false_pass'] = efp
        a['steps'].append(row)
        a['agree'] += res == 'agree'
    sm = {'kit': 'k', 'runs': ['r'] * runs, 'store_index_sha256': index, 'capture_set': 'mac-b1-pinned',
          'agree': sum(a['agree'] for a in apps.values()), 'compared': len(steps), 'flaky_steps': flaky}
    mp = _P(tmp) / 'majority.json'
    mp.write_text(_j.dumps({'summary': sm, 'apps': list(apps.values())}))
    bp = _P(tmp) / 'base.json'
    bp.write_text(_j.dumps({'index_sha256': 'a' * 64, 'seal': 's', 'max_flaky': 3, 'min_runs': 3, 'agree': {'x': 1, 'y': 0}}))
    kp = _P(tmp) / 'known.json'
    kp.write_text(_j.dumps({'rows': [{'id': 'alert', 'element_false_pass': [{'app': 'y', 'step': '00-first', 'element': "button 'Return'"}]}]}))
    return mp, bp, kp


class Gate(unittest.TestCase):
  def test_gate_pass_and_each_fail(self):
    import tempfile as _t
    with _t.TemporaryDirectory() as t:
        ok = [('x', 's1', 'agree', None), ('y', '00-first', 'diverge', ["button 'Return'"])]
        mp, bp, kp = _gate_fixture(t, ok)
        v = P.gate(mp, bp, kp, 'kh')
        assert v['gate'] == 'PASS', v['checks']
        assert v['element_false_pass']['known'][0]['known'] == 'alert'
        for steps, kw, failing in (
                ([('x', 's1', 'false_pass', None), ('x', 's2', 'agree', None), ('y', '00-first', 'agree', None)], {}, 'step_false_pass'),
                ([('x', 's1', 'agree', None), ('y', '01', 'diverge', ["button 'OK'"])], {}, 'element_false_pass'),
                ([('x', 's1', 'diverge', None), ('y', '00-first', 'agree', None)], {}, 'agree_per_app'),
                (ok, {'flaky': 4}, 'flaky'),
                (ok, {'runs': 1}, 'runs'),
                (ok, {'index': 'b' * 64}, 'index')):
            mp, bp, kp = _gate_fixture(t, steps, **kw)
            v = P.gate(mp, bp, kp)
            assert v['gate'] == 'FAIL' and [c['check'] for c in v['checks'] if not c['ok']] == [failing], (failing, v['checks'])


  def test_gate_known_step_false_pass_requires_exact_app_step_and_index(self):
    import json
    import tempfile
    with tempfile.TemporaryDirectory() as t:
        for app, step, index, expected in (
                ('y', '00-first', 'a' * 64, 'PASS'),
                ('y', '01-next', 'a' * 64, 'FAIL'),
                ('z', '00-first', 'a' * 64, 'FAIL'),
                ('y', '00-first', 'b' * 64, 'FAIL')):
            steps = [('x', 's1', 'agree', None), ('y', 'present', 'diverge', None), (app, step, 'false_pass', None)]
            majority, baseline, known = _gate_fixture(t, steps, index=index)
            data = json.loads(baseline.read_text())
            data['index_sha256'] = index
            baseline.write_text(json.dumps(data))
            known.write_text(json.dumps({'rows': [{
                'id': 'invalid-reference',
                'step_false_pass': [{'app': 'y', 'step': '00-first', 'index_sha256': 'a' * 64,
                                     'reason': 'reference shows the Home screen'}],
            }]}))
            verdict = P.gate(majority, baseline, known)
            self.assertEqual(verdict['gate'], expected)
            self.assertEqual(verdict['compared'], 3)
            self.assertEqual(len(verdict['step_false_pass']['known']), int(expected == 'PASS'))

  def test_gate_refuses_another_scale(self):
    import json as _j, tempfile as _t
    with _t.TemporaryDirectory() as t:
        mp, bp, kp = _gate_fixture(t, [('x', 's1', 'agree', None), ('y', '00-first', 'agree', None)])
        d = _j.loads(mp.read_text()); d['summary']['compare_scale'] = ['auto']; mp.write_text(_j.dumps(d))
        v = P.gate(mp, bp, kp)
        self.assertEqual([c['check'] for c in v['checks'] if not c['ok']], ['scale'])

  def test_auto_scale_per_app(self):
    import tempfile as _t
    from PIL import Image as _I
    with _t.TemporaryDirectory() as t:
        a, b = Path(t) / 'a', Path(t) / 'b'
        a.mkdir(); b.mkdir()
        _I.new('L', (1206, 2622)).save(a / 's.png'); _I.new('L', (402, 874)).save(b / 's.png')
        self.assertEqual((P.app_compare_scale('auto', a), P.app_compare_scale('auto', b), P.app_compare_scale(1, a),
                          P.app_compare_scale('auto', Path(t) / 'none')), (3, 1, 1, 1))


if __name__ == '__main__':
    unittest.main()


class SumsKeepDotfiles(__import__('unittest').TestCase):   # lab 4 t102: lstrip('./') turned './.t0' into 't0' (78/78 apps refused)
    def test_dot_file_listed_as_dot_slash(self):
        import tempfile
        from pathlib import Path
        d = Path(tempfile.mkdtemp())
        (d / '.t0').write_text('')
        (d / 'SHA256SUMS').write_text('e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855  ./.t0\n')
        self.assertEqual(list(P._sums(d)), ['.t0'])
        self.assertEqual(P.verify_app(d), [])
