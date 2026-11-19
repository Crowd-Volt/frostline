"""lab 5 r14: frostline explore with a fake device: order, safety list, return, detectors, diff."""
from _scratch import scratch_dir
import json
import re
import tempfile
import unittest
from pathlib import Path

import frostline_explore as X


def node(i, label, f, cls='UILabel', button=False, **kw):
    return dict({'i': i, 'label': label, 'f': f, 'c': [f[0] + f[2] / 2, f[1] + f[3] / 2], 'cls': cls, 'vis': True, 'button': button}, **kw)


def rgba(w, h, fill=(255, 255, 255, 255)):
    return bytearray(bytes(fill) * (w * h))


def paint(px, w, x0, y0, x1, y1, fn):
    for y in range(y0, y1):
        for x in range(x0, x1):
            px[(y * w + x) * 4:(y * w + x) * 4 + 4] = bytes(fn(x, y))


class FakeApp:
    """Home (Go B, Delete all, Password) -> B (Back, Error text) ; `back` returns Home"""
    def __init__(self):
        self.at, self.calls, self.cursor = 'home', [], 0
        self.trees = {
            'home': [node(0, 'Home', [150, 60, 100, 30]), node(1, 'Go B', [20, 200, 100, 40], 'UIButton', True),
                     node(2, 'Delete all', [20, 260, 100, 40], 'UIButton', True),
                     node(3, '<secure field>', [20, 320, 200, 40], 'UITextField', True),
                     node(4, '9:41', [50, 20, 40, 20], '_UIStatusBarStringView')],
            'b': [node(0, 'Detail', [150, 60, 100, 30]), node(1, 'The request timed out. (NSURLErrorDomain -1001)', [20, 200, 300, 40]),
                  node(2, 'Nothing', [20, 300, 100, 40], 'UIButton', True)]}

    def __call__(self, argv, timeout=120):
        self.calls.append(argv)
        v = argv[0]
        if v == 'up':
            return {'ok': True, 'up_s': 1.0, 'session': 's'}
        if v == 'ui-tree':
            return {'ok': True, 'nodes': self.trees[self.at]}
        if v == 'tap':
            x, y = float(argv[1]), float(argv[2])
            hit = next((n for n in self.trees[self.at] if n['f'][0] <= x <= n['f'][0] + n['f'][2] and n['f'][1] <= y <= n['f'][1] + n['f'][3]), None)
            moved = self.at == 'home' and hit and hit['label'] == 'Go B'
            if moved:
                self.at = 'b'
            return {'ok': True, 'effect': {'screen_changed': bool(moved), 'tree_changed': bool(moved), 'covered': False}, 'settle_ms': 300}
        if v == 'back':
            ok = self.at == 'b'
            self.at = 'home'
            return {'ok': ok}
        if v == 'screenshot':
            w, h = 402, 874
            px = rgba(w, h)
            if self.at == 'b':
                paint(px, w, 300, 400, 320, 420, lambda x, y: (0, 0, 0, 0))
            Path(argv[2]).write_bytes(png(w, h, bytes(px)))
            return {'ok': True, 'w': w, 'h': h}
        if v == 'stats':
            return {'ok': True, 'app': {'cpu_pct': 5.0, 'rss_mb': 500}, 'display': {'screen_changes_per_s': 0.0}}
        if v == 'logs':
            self.cursor += 1
            return {'ok': True, 'cursor': self.cursor, 'lines': ['GET /x HTTP/1.1 500'] if self.at == 'b' and argv[1] == '--native' else []}
        return {'ok': True, 'still': True}


def png(w, h, px):
    import struct
    import zlib
    rows = b''.join(b'\x00' + px[y * w * 4:(y + 1) * w * 4] for y in range(h))
    ch = lambda t, d: struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xffffffff)
    return b'\x89PNG\r\n\x1a\n' + ch(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 6, 0, 0, 0)) + ch(b'IDAT', zlib.compress(rows, 1)) + ch(b'IEND', b'')


class Crawl(unittest.TestCase):
    def crawl(self):
        app = FakeApp()
        d = scratch_dir()
        out = X.Explorer(app, d, 'Fake', screens=5, minutes=5).run()
        return app, Path(d), out

    def test_visits_both_screens_and_returns(self):
        app, d, out = self.crawl()
        self.assertEqual(out['counts']['screens'], 2)
        self.assertEqual(out['run']['stop'], 'every candidate tried')
        self.assertTrue((d / 'explore.json').is_file() and (d / 'sheet.md').is_file() and (d / 'sheet.html').is_file())
        self.assertEqual(json.loads((d / 'explore.json').read_text())['screens'][1]['via'], '0 > Go B')

    def test_never_types_never_taps_skip_list_or_secure_field(self):
        app, d, out = self.crawl()
        self.assertFalse([c for c in app.calls if c[0] in ('type', 'key', 'swipe')])
        tapped = [s['label'] for s in out['steps'] if s.get('kind') == 'tap']
        self.assertEqual(tapped, ['Go B', 'Nothing'])
        self.assertIn('Delete all', out['screens'][0]['skipped'])

    def test_findings(self):
        app, d, out = self.crawl()
        got = {f['detector'] for f in out['findings']}
        self.assertLessEqual({'holes', 'error-text', 'log-errors', 'tap-no-effect'}, got)
        self.assertEqual(out['findings'][0]['rank'], 1)
        hole = next(f for f in out['findings'] if f['detector'] == 'holes')
        self.assertEqual(hole['f'], [300.0, 400.0, 20.0, 20.0])
        self.assertTrue((d / hole['crop']).is_file())

    def test_diff_same_crawl_has_nothing(self):
        _, _, a = self.crawl()
        _, _, b = self.crawl()
        r = X.diff(a, b, '3x', '1x')
        self.assertEqual((r['only_in_3x'], r['only_in_1x'], r['screens']['matched']), ([], [], 2))
        b['findings'] = [f for f in b['findings'] if f['detector'] != 'holes']
        r = X.diff(a, b, '3x', '1x')
        self.assertEqual([f['detector'] for f in r['only_in_3x']], ['holes'])
        self.assertIn('holes', X.diff_md(r))


class Pixels(unittest.TestCase):
    def image(self):
        w, h = 402, 300
        px = rgba(w, h)
        paint(px, w, 20, 20, 200, 40, lambda x, y: (0, 0, 0, 255) if (x // 3) % 2 else (255, 255, 255, 255))        # sharp text
        paint(px, w, 20, 60, 200, 80, lambda x, y: (0, 0, 0, 255) if (x // 3) % 2 else (255, 255, 255, 255))
        paint(px, w, 20, 100, 200, 120, lambda x, y: (0, 0, 0, 255) if (x // 3) % 2 else (255, 255, 255, 255))
        paint(px, w, 20, 140, 200, 160, lambda x, y: (0, 0, 0, 255) if (x // 3) % 2 else (255, 255, 255, 255))
        paint(px, w, 20, 180, 200, 200, lambda x, y: (int(127 + 100 * __import__('math').sin(x / 9.0)),) * 3 + (255,))   # soft
        return X.Image(w, h, bytes(px))

    def test_sharp_soft_flat_and_empty_button(self):
        nodes = [node(i, 'row %d' % i, [20, 20 + 40 * i, 180, 20]) for i in range(4)] + [
            node(4, 'soft words', [20, 180, 180, 20]), node(5, 'missing words', [20, 230, 180, 20]),
            node(6, 'Profile', [300, 230, 40, 40], 'UIButton', True)]
        got = {(f['detector'], f['label']) for f in X.detect_pixels(self.image(), nodes, 300, True)}
        self.assertEqual(got, {('blurred-text', 'soft words'), ('text-not-drawn', 'missing words'), ('empty-button', 'Profile')})

    def test_candidates_order_and_list_rows(self):
        nodes = [node(i, 'Row %d' % i, [0, 200 + 50 * i, 402, 44], 'Cell', True) for i in range(6)] + [
            node(9, 'Search', [320, 800, 60, 60], '_UITabButton', True), node(10, 'Pay now', [20, 150, 80, 30], 'UIButton', True)]
        picked, skipped, over = X.candidates(nodes, re.compile(X.SKIP, re.I))
        self.assertEqual([p['label'] for p in picked], ['Search', 'Row 0', 'Row 1'])
        self.assertEqual(skipped, ['Pay now'])


if __name__ == '__main__':
    unittest.main()
