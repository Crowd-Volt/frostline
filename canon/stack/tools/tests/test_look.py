"""tooling lane (TOOLING-GAP-AUDIT row 9): `frostline look`: screenshot path, size, scale, hash, changed_vs_last, blank_pct
and the top labels in one call.
Run: python3 -m unittest canon/stack/tools/tests/test_look.py"""
from _scratch import scratch_dir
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
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-look-'))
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
        summary = LK.screen_nodes(NODES)
        rows, total = summary['labels'], summary['labels_total']
        self.assertEqual([r['label'] for r in rows], ['11:07', 'Hello from Linux (SwiftUI)', 'Tapped 0', '<secure field>'])
        self.assertEqual(total, 4)
        self.assertEqual(rows[2], {'label': 'Tapped 0', 'x': 201.0, 'y': 476.5, 'button': True, 'w': 106.0, 'h': 35.0})
        self.assertNotIn('hunter2', json.dumps(rows))
        self.assertEqual(summary['nodes_hidden'], {'duplicate': 1, 'not_visible': 1, 'offscreen': 1, 'unlabelled': 1})
        capped = LK.screen_nodes(NODES, 2)
        self.assertEqual(len(capped['labels']), 2)
        self.assertEqual(capped['nodes_hidden']['over_limit'], 2)

    def test_fallback_describes_filtered_nodes_without_exposing_their_label(self):
        tree = [
            {'i': 0, 'cls': 'UIControl', 'vis': True, 'c': [50, 50], 'button': True},
            {'i': 1, 'cls': 'UIButton', 'vis': False, 'label': 'Behind the modal', 'occluded': 'app'},
            {'i': 2, 'cls': 'UITextField', 'label': 'private', 'secure': True},
        ]
        summary = LK.screen_nodes(tree)
        self.assertEqual(summary['labels'], [])
        self.assertEqual(summary['nodes_total'], 3)
        self.assertEqual([row['reason'] for row in summary['nodes']], ['unlabelled', 'occluded', 'no_center'])
        self.assertNotIn('Behind the modal', json.dumps(summary))
        self.assertNotIn('private', json.dumps(summary))

    def test_landscape_uses_interface_point_bounds(self):
        node = {'i': 4, 'label': 'On the right', 'c': [740, 200], 'vis': True}
        self.assertEqual(LK.screen_nodes([node], w=874, h=402)['labels'][0]['label'], 'On the right')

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

    def test_hosted_owner_and_coordinates_in_look_wait_and_tap(self):
        import argparse

        # Lab 2's picker contract: the hosted tree is already in display points.
        process = 'com.apple.DocumentManager.Service'
        hosted = {'i': 4, 'p': 1, 'hi': 2, 'pid': 4242, 'cls': 'UIButton', 'label': 'Cancel',
                  'synthetic': 'hosted', 'process': process, 'c': [42, 160], 'f': [22, 142, 40, 36],
                  'vis': True, 'button': True}
        nodes = [hosted]
        tid = mock.Mock(read=lambda: {'nodes': nodes}, reads=1, checks=1)
        with mock.patch.object(F, 'get_tree', return_value={'nodes': nodes}), \
                mock.patch.object(F, 'TreeWait', return_value=tid), mock.patch.object(F, 'find_nodes', return_value=(nodes, nodes)), \
                mock.patch.object(F, 'send_plan', return_value=(1, {'status': 'done'})):
            for verbose in (False, True):
                with mock.patch.dict(F.GFLAGS, verbose=verbose):
                    look = self.look()['labels'][0]
                    wait = F.cmd_wait_for(F.parser().parse_args(['wait-for', 'Cancel']))['node']
                    tap = F.cmd_tap_label(argparse.Namespace(label='Cancel', index=None, hold=0, no_settle=True))
                    self.assertEqual([look['x'], look['y']], [42, 160])
                    self.assertEqual(wait['c'], tap['tap'])
                    for row in (look, wait, tap):
                        self.assertEqual(row.get('process'), process if verbose else None)
                        self.assertNotIn('pid', row)
                        self.assertNotIn('hi', row)

    def test_picker_labels_on_the_cli_and_mcp(self):
        # Lab 2 t153, c3-s1/t-open.json. The hosted tab bar is at y=822.
        picker = json.loads((Path(__file__).with_name('fixtures') / 'document-picker-tree.json').read_text())
        tabs = {'Recents', 'Shared', 'Browse'}
        with mock.patch.object(F, 'get_tree', return_value={'nodes': picker}):
            normal = self.look()
            self.assertEqual(len(normal['labels']), 34)
            self.assertNotIn('labels_note', normal)
            capped = self.look('--labels', '20')
            self.assertEqual(len(capped['labels']), 20)
            self.assertEqual({r['label'] for r in capped['labels'] if r['y'] == 822}, tabs)
            self.assertIn('20 of 34 labels shown', capped['labels_note'])
            self.assertTrue(any('--all-labels' in line for line in F.H.render(F.UIO, 'look', capped)))
            full = self.look('--all-labels')
            self.assertEqual(normal['labels'], full['labels'])
            self.assertIn('Browse', [row['label'] for row in full['labels']])

            def cli(argv, timeout):
                return 0, json.dumps(self.look(*argv[1:])), ''

            def mcp_look(**params):
                reply = M.call_look([], params, False)
                return json.loads(reply['content'][-1]['text'])

            with mock.patch.object(M, 'cli', side_effect=cli):
                limited = mcp_look(labels=20, changed_since=normal['content_sha256'])
                self.assertIn('all_labels', limited['labels_note'])
                self.assertEqual(limited['next'], {'tool': 'look', 'arguments': {'all_labels': True}})
                self.assertEqual(mcp_look(all_labels=True)['labels'], full['labels'])

    def test_tree_summary_surfaces_the_sheet_before_the_feeds(self):
        # NetNewsWire walks the feeds before the Feedbin sheet in the same window.
        nodes = [{'i': i, 'p': -1, 'label': f'Feed {i}', 'vis': True, 'c': [180, 200 + i]}
                 for i in range(70)]
        nodes += [{'i': 70, 'p': -1, 'label': 'Feedbin', 'vis': True, 'c': [200, 110]},
                  {'i': 71, 'p': 70, 'label': 'Cancel', 'vis': True, 'c': [58, 110], 'button': True}]
        with mock.patch.object(F, 'get_tree', return_value={'nodes': nodes}):
            tree = F.cmd_ui_tree(F.parser().parse_args(['ui-tree']))
            self.assertEqual(tree['nodes'], nodes)
            compact = F.cmd_ui_tree(F.parser().parse_args(['ui-tree', '--compact']))
            look = self.look()['labels']
            self.assertEqual([row['label'] for row in compact['nodes'][:2]], ['Cancel', 'Feedbin'])
            self.assertEqual([row['label'] for row in look[:2]], ['Cancel', 'Feedbin'])
            lines = F.H.r_tree(F.UIO, tree, F.CFG)
            self.assertIn('Cancel', lines[1])
            self.assertIn('Feedbin', lines[2])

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

    def test_rotated_look_still_displays_labels_on_the_right(self):
        node = {'i': 4, 'label': 'Right edge', 'vis': True, 'hit': False, 'c': [200, 134]}
        with mock.patch.object(F, 'get_tree', return_value={'nodes': [node]}), mock.patch.object(F, 'scene_orientation', return_value=4):
            row = self.look()
        self.assertEqual([(label['label'], label['x'], label['y']) for label in row['labels']], [('Right edge', 740.0, 200.0)])

    def test_look_reports_structural_nodes_on_a_modal_without_labels(self):
        node = {'i': 4, 'cls': 'UIControl', 'vis': True, 'c': [100, 200]}
        with mock.patch.object(F, 'get_tree', return_value={'nodes': [node]}):
            row = self.look()
        self.assertEqual(row['labels'], [])
        self.assertEqual(row['nodes_total'], 1)
        self.assertEqual(row['nodes_hidden'], {'unlabelled': 1})
        self.assertEqual(row['nodes'], [dict(node, reason='unlabelled')])

    def test_alpha_zero_capture_preserves_rgb(self):
        import argparse
        import io

        from PIL import Image
        from frostline_record import Recorder
        from frostline_report import _frame_to_png
        from frostline_view import jpeg_encoder

        color = (38, 87, 175)
        self.raw = bytes((*color, 0)) * (W * H)

        def cli(argv, timeout):
            return 0, json.dumps(self.look(*argv[1:])), ''

        def check_png(data, size):
            with Image.open(io.BytesIO(data)) as png:
                self.assertEqual((png.mode, png.size, png.getpixel((0, 0))), ('RGB', size, color))

        with mock.patch.object(M, 'cli', side_effect=cli):
            reply = M.call_look([], {'image': True}, False)
        check_png(base64.b64decode(reply['content'][0]['data']), (W, H))

        path = Path(self.tmp.name) / 'shot.png'
        self.assertTrue(F.cmd_screenshot(argparse.Namespace(path=str(path)))['ok'])
        check_png(path.read_bytes(), (W, H))

        native = (bytes((*color, 0)) * 16, 4, 4, {'scale': 3})
        frames = []
        with mock.patch.object(F, 'native_frame', return_value=native):
            args = argparse.Namespace(path=str(path), native=True)
            F.cmd_screenshot(args, on_frame=lambda *frame: frames.append(frame))
        self.assertEqual(frames, [native[:3]])
        check_png(path.read_bytes(), (4, 4))

        root = Path(self.tmp.name)
        (root / 'frames').mkdir()
        rec = Recorder(root, root, seconds=1, size=(4, 4))
        rec.w, rec.h = 4, 4
        rec.q.put((0, native[0]))
        rec.q.put(None)
        rec._writer()
        check_png((root / 'frames/000000.png').read_bytes(), (4, 4))
        check_png(_frame_to_png(self.raw), (W, H))

        enc = jpeg_encoder()
        with Image.open(io.BytesIO(enc(native[0], 4, 4, 95))) as jpg:
            self.assertEqual(jpg.mode, 'RGB')
            self.assertTrue(all(abs(actual - expected) <= 3 for actual, expected in zip(jpg.getpixel((0, 0)), color)))

    def test_unchanged_mcp_look_returns_a_nonempty_fallback_tree(self):
        raw = dict(ok=True, labels=[], content_sha256='1' * 64,
                   png_b64=base64.b64encode(b'png').decode(),
                   nodes_total=1, nodes_hidden={'unlabelled': 1}, nodes=[{'i': 0, 'reason': 'unlabelled'}])
        with mock.patch.object(M, 'cli', return_value=(0, json.dumps(raw), '')):
            reply = M.call_tool('look', {'changed_since': raw['content_sha256']})
        row = json.loads(next(block['text'] for block in reply['content'] if block['type'] == 'text'))
        self.assertFalse(row['changed'])
        self.assertEqual(row['nodes_hidden'], {'unlabelled': 1})
        self.assertEqual(row['nodes'], raw['nodes'])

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
