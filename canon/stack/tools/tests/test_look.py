"""tooling lane (TOOLING-GAP-AUDIT row 9): `frostline look`: screenshot path, size, scale, hash, changed_vs_last, blank_pct
and the top labels in one call.
Run: python3 -m unittest canon/stack/tools/tests/test_look.py"""
import base64
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', tempfile.mkdtemp(prefix='fl-look-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline as F   # noqa: E402
import frostline_look as LK   # noqa: E402
import frostline_mcp as M   # noqa: E402

W, H = F.SCREEN_W, F.SCREEN_H


def frame(bg=(255, 255, 255), boxes=()):
    raw = bytearray(bytes(bg) + b'\xff') * (W * H)
    for x0, y0, x1, y1, col in boxes:
        for y in range(y0, y1):
            raw[(y * W + x0) * 4:(y * W + x1) * 4] = (bytes(col) + b'\xff') * (x1 - x0)
    return bytes(raw)


NODES = [{'i': 0, 'label': 'Hello from Linux (SwiftUI)', 'c': [201, 425.5], 'f': [32.5, 408.5, 337, 34], 'button': False},
         {'i': 1, 'label': 'Tapped 0', 'c': [201, 476.5], 'f': [148, 459, 106, 35], 'button': True},
         {'i': 2, 'label': '11:07', 'c': [74, 32], 'f': [52, 21, 44, 22], 'button': False},
         {'i': 3, 'label': 'Tapped 0', 'c': [201, 476.5], 'f': [148, 459, 106, 35], 'button': False},
         {'i': 4, 'label': 'Hidden', 'c': [10, 10], 'vis': False}, {'i': 5, 'label': 'Offscreen', 'c': [900, 10]},
         {'i': 6, 'c': [5, 5]}, {'i': 7, 'label': 'hunter2', 'c': [100, 600], 'secure': True}]


class Pure(unittest.TestCase):
    def test_blank_pct(self):
        self.assertEqual(LK.blank_pct(frame(), W, H), (100.0, '#ffffff'))
        pct, col = LK.blank_pct(frame((0, 0, 0), [(0, 200, W, 537, (255, 0, 0))]), W, H, 100)
        self.assertEqual(col, '#000000')
        self.assertTrue(55 < pct < 58, pct)
        self.assertEqual(LK.blank_pct(b'short', W, H), (None, None))

    def test_changed_share(self):
        a, b = frame(), frame(boxes=[(0, 437, W, 874, (0, 0, 0))])
        self.assertEqual(LK.changed_share(a, a, W, H), 0.0)
        self.assertAlmostEqual(LK.changed_share(a, b, W, H), 0.5, places=2)
        self.assertIsNone(LK.changed_share(a, None, W, H))
        clock = frame(boxes=[(50, 20, 100, 40, (0, 0, 0))])   # only the status bar differs
        self.assertEqual(LK.changed_share(a, clock, W, H, skip_rows=100), 0.0)
        self.assertEqual(LK.content_hash(a, W, 100), LK.content_hash(clock, W, 100))
        self.assertNotEqual(LK.content_hash(a, W, 100), LK.content_hash(b, W, 100))

    def test_labels(self):
        rows, total = LK.labels(NODES)
        self.assertEqual([r['label'] for r in rows], ['11:07', 'Hello from Linux (SwiftUI)', 'Tapped 0', '<secure field>'])
        self.assertEqual(total, 4)
        self.assertEqual(rows[2], {'label': 'Tapped 0', 'x': 201.0, 'y': 476.5, 'button': True, 'w': 106.0, 'h': 35.0})
        self.assertNotIn('hunter2', json.dumps(rows))
        self.assertEqual(len(LK.labels(NODES, 2)[0]), 2)

    def test_verdict(self):
        self.assertEqual(LK.verdict(100.0, None, 0), 'blank')
        self.assertEqual(LK.verdict(100.0, None, 3), 'ok')
        self.assertEqual(LK.verdict(80.0, False, 3), 'unchanged')
        self.assertEqual(LK.verdict(80.0, True, 3), 'ok')


class Cli(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / 'run').mkdir()
        (root / 'app').mkdir()
        (root / 'app' / 'result.json').write_text(json.dumps({'screen_scale': {'app': 3}}))
        self.s = {'id': 'agent-x', 'state': 'ready', 'run': str(root / 'run'), 'app_run': str(root / 'app')}
        self.raw = frame(boxes=[(100, 400, 300, 500, (0, 0, 255))])
        self.ps = [mock.patch.object(F, 'live_session', lambda need_ready=True: self.s), mock.patch.object(F, 'frame_bytes', lambda s: self.raw),
                   mock.patch.object(F, 'scene_orientation', lambda s: 1), mock.patch.object(F, 'STATE', root),
                   mock.patch.object(F, 'get_tree', lambda s, all_nodes=False: {'nodes': NODES})]
        for p in self.ps:
            p.start()

    def tearDown(self):
        for p in self.ps:
            p.stop()
        self.tmp.cleanup()

    def look(self, *argv):
        return F.cmd_look(F.parser().parse_args(['look'] + list(argv)))

    def test_first_look_then_unchanged_then_changed(self):
        o = self.look()
        self.assertEqual((o['w'], o['h'], o['scale'], o['app_scale'], o['native']), (W, H, 1, 3, False))
        self.assertTrue(Path(o['path']).read_bytes().startswith(b'\x89PNG'))
        self.assertEqual(len(o['sha256']), 64)
        self.assertIsNone(o['changed_vs_last'])
        self.assertTrue(90 < o['blank_pct'] < 99)
        self.assertEqual((o['labels_total'], o['labels'][2]['label'], o['verdict']), (4, 'Tapped 0', 'ok'))
        o = self.look()
        self.assertEqual((o['changed_vs_last'], o['changed_share'], o['verdict']), (False, 0.0, 'unchanged'))
        self.raw = frame(boxes=[(0, 437, W, 874, (0, 0, 0))])
        o = self.look()
        self.assertEqual(o['changed_vs_last'], True)
        self.assertTrue(0.4 < o['changed_share'] < 0.6)

    def test_blank_screen_and_options(self):
        self.raw = frame((0, 0, 0))
        with mock.patch.object(F, 'get_tree', lambda s, all_nodes=False: {'nodes': []}):
            o = self.look()
        self.assertEqual((o['blank_pct'], o['dominant_colour'], o['verdict']), (100.0, '#000000', 'blank'))
        self.assertIn('wait-stable', o['next'])
        o = self.look('--labels', '0')
        self.assertNotIn('labels', o)
        dest = Path(self.tmp.name) / 'mine.png'
        self.assertEqual(self.look(str(dest), '--labels', '1')['path'], str(dest))
        o = self.look('--inline-png')
        self.assertTrue(base64.b64decode(o['png_b64']).startswith(b'\x89PNG'))

    def test_not_ready_gives_the_frame_without_labels(self):
        self.s['state'] = 'launching'
        o = self.look()
        self.assertEqual((o['state'], o['labels']), ('launching', []))
        self.assertIn('labels need a ready screen', o['labels_error'])

    def test_mcp_tool(self):
        self.assertIn('look', {n for n, _, _ in M.TOOLS})
        fake = json.dumps({'ok': True, 'cmd': 'look', 'w': 402, 'h': 874, 'blank_pct': 80.0, 'path': '/var/lib/x.png',
                           'png_b64': base64.b64encode(b'\x89PNG..').decode()})
        with mock.patch.object(M, 'cli', return_value=(0, fake, '')),                 mock.patch.object(M.sys, 'argv', ['frostline_mcp.py', '--no-look-path']):
            r = M.call_tool('look', {'labels': 5})
        self.assertEqual(r['content'][0]['type'], 'image')
        text = json.loads(r['content'][1]['text'])
        self.assertEqual((text['blank_pct'], 'png_b64' in text, 'path' in text), (80.0, False, False))


if __name__ == '__main__':
    unittest.main()
