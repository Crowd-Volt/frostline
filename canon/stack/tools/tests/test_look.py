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

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-look-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
import frostline_look as LK  # noqa: E402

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
        self.assertEqual(rows[2], {'label': 'Tapped 0', 'x': 201.0, 'y': 476.5, 'button': True, 'role': 'button', 'frame': [148.0, 459.0, 106.0, 35.0], 'w': 106.0, 'h': 35.0})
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

    def test_text_look_reads_no_pixels(self) -> None:
        """r7: DisplayHost draws nothing while nobody consumes pixels; a text look on a described screen is the tree only"""
        with mock.patch.object(F, 'frame_bytes', side_effect=AssertionError('a text look read pixels')):
            o = self.look()
        self.assertEqual((o['w'], o['h'], o['scale'], o['native']), (W, H, 1, False))
        self.assertNotIn('sha256', o)
        self.assertNotIn('blank_pct', o)
        self.assertNotIn('image_b64', o)
        self.assertEqual((o['labels_total'], o['labels'][2]['label'], o['verdict']), (4, 'Tapped 0', 'ok'))

    def test_first_look_then_unchanged_then_changed(self):
        o = self.look('--image')
        self.assertEqual((o['w'], o['h'], o['scale'], o['native']), (W, H, 1, False))
        self.assertNotIn('path', o)
        self.assertEqual(len(o['sha256']), 64)
        self.assertIsNone(o['changed_vs_last'])
        self.assertTrue(90 < o['blank_pct'] < 99)
        self.assertEqual((o['labels_total'], o['labels'][2]['label'], o['verdict']), (4, 'Tapped 0', 'ok'))
        o = self.look('--image')
        self.assertEqual((o['changed_vs_last'], o['changed_share'], o['verdict']), (False, 0.0, 'unchanged'))
        self.raw = frame(boxes=[(0, 437, W, 874, (0, 0, 0))])
        o = self.look('--image')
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
        self.assertEqual(F.cmd_screenshot(F.parser().parse_args(['screenshot', str(dest)]))['path'], str(dest))
        self.assertTrue(dest.read_bytes().startswith(b'\x89PNG'))
        o = self.look('--image')
        self.assertTrue(base64.b64decode(o['image_b64']).startswith(b'\x89PNG'))

    def test_not_ready_gives_the_frame_without_labels(self):
        self.s['state'] = 'launching'
        o = self.look()
        self.assertEqual((o['state'], o['labels']), ('launching', []))
        self.assertIn('labels need a ready screen', o['labels_error'])

    def test_default_observes_labels_even_without_any_frame(self):
        self.raw = None
        with mock.patch.object(F, 'native_frame') as render:
            observed = self.look()
        render.assert_not_called()
        self.assertEqual(observed['labels'][2]['role'], 'button')
        self.assertEqual(observed['labels'][2]['frame'], [148, 459, 106, 35])
        self.assertNotIn('blank_pct', observed)
        self.assertNotIn('image_b64', observed)

    def test_installed_cli_delivers_json_pixels_without_saving_a_png(self):
        import contextlib
        import io

        import frostline_client_main as client

        def handover(argv, **kwargs):
            words = [arg for arg in argv[argv.index('look') + 1:] if arg != '--json']
            return mock.Mock(returncode=0, stdout=json.dumps(self.look(*words)).encode())

        def installed(*args: object):
            output = io.StringIO()
            with (mock.patch.object(sys, 'argv', ['frostline', '--device', 'fixture', 'look', *args, '--json']),
                  contextlib.redirect_stdout(output), self.assertRaises(SystemExit) as stopped):
                client.main()
            self.assertEqual(stopped.exception.code, 0)
            return json.loads(output.getvalue())

        with (mock.patch.object(client, 'dispatch_extension'),
              mock.patch.object(client, 'read_default_device', return_value=None),
              mock.patch.object(client, 'DEVICE_ARG', None),
              mock.patch.object(client.subprocess, 'run', side_effect=handover),
              mock.patch.dict(os.environ, {'XDG_STATE_HOME': self.tmp.name})):
            ordinary = installed()
            self.assertNotIn('image_b64', ordinary)
            installed('--image')   # r7: a text look reads no pixels, so the --diff below compares with the last look that did
            self.raw = frame(boxes=[(100, 400, 300, 500, (0, 0, 255)), (19, 201, 20, 202, (1, 2, 3))])
            delta = installed('--diff')
            self.assertEqual(delta['diff']['bounds'], {'x': 19, 'y': 201, 'w': 1, 'h': 1})
            self.assertIn('image_b64', delta)
            self.assertNotIn('_presented', delta)
            self.assertIn('image_b64', installed('--image'))
            self.assertEqual(list(Path(self.tmp.name).rglob('*.png')), [])

    def test_inline_image_and_native_element_crop(self):
        import frostline_lookdiff as LD

        native = bytes((10, 20, 30, 255)) * (W * H * 9)
        node = dict(NODES[1], label='Continue', id='continue')
        with (mock.patch.object(F, 'get_tree', return_value={'nodes': [node, NODES[0], NODES[2]]}),
              mock.patch.object(F, 'native_frame', return_value=(native, W * 3, H * 3, {'scale': 3})) as render):
            displayed = self.look('--image')
            render.assert_not_called()
            self.assertEqual(LD.decode_png(base64.b64decode(displayed['image_b64']))[:2], (W, H))
            for selector in ('Continue', 'continue', '148,459,106,35'):
                close = self.look('--zoom', selector)
                self.assertEqual(LD.decode_png(base64.b64decode(close['image_b64']))[:2], (342, 129))
                self.assertEqual(close['image_scale'], 3)
                self.assertEqual(close['image_bounds'], {'x': 144, 'y': 455, 'w': 114, 'h': 43})
            self.assertEqual(render.call_count, 3)
            render.assert_called_with(self.s, scale=3)
            with self.assertRaises(F.Fail):
                self.look('--zoom', '0,0,402,874')
            self.assertEqual(render.call_count, 3)

    def test_change_region_and_auto_eyes(self):
        import frostline_lookdiff as LD

        self.look('--image')   # r7: --diff compares with the last look that read pixels (a text look keeps none)
        still = self.look('--diff')
        self.assertEqual(still['diff']['sentence'], 'No visible change')
        self.assertNotIn('image_b64', still)
        self.raw = frame(boxes=[(100, 400, 300, 500, (0, 0, 255)), (20, 200, 24, 206, (1, 2, 3))])
        changed = self.look('--diff')
        bounds = changed['diff']['bounds']
        self.assertEqual((bounds['x'], bounds['y'], bounds['w'], bounds['h']), (20, 200, 4, 6))
        self.assertEqual(LD.decode_png(base64.b64decode(changed['image_b64']))[:2], (4, 6))
        (Path(self.s['run']) / 'last-action.json').write_text('{}')
        self.assertNotIn('image_reason', self.look())   # r7: a described screen after an action is the tree, not pixels
        self.assertEqual(self.look('--diff')['diff']['sentence'], 'No visible change')
        with mock.patch.object(F, 'get_tree', return_value={'nodes': NODES, 'system_alert': {'title': 'Permission'}}):
            self.assertEqual(self.look()['image_reason'], 'system-alert')
        with mock.patch.object(F, 'get_tree', return_value={'nodes': NODES[:1]}):
            self.assertEqual(self.look()['image_reason'], 'sparse-tree')
        with mock.patch.object(F, 'get_tree', return_value={'nodes': []}):
            self.raw = frame((0, 0, 0))
            self.assertEqual(self.look()['image_reason'], 'blank')

    def test_broker_returns_fixture_crop_and_diff_as_mcp_images(self):
        import frostline_lookdiff as LD
        import frostline_mcp as MCP
        import frostline_run as RUN

        def cli(argv, _run_id):
            if argv[3] == 'tap':
                self.raw = frame(boxes=[(100, 400, 300, 500, (0, 0, 255)), (20, 200, 24, 206, (1, 2, 3))])
                return {'ok': True}
            if argv[3] == 'screenshot':
                return F.cmd_screenshot(F.parser().parse_args(argv[3:]))
            return self.look(*argv[4:])

        def call(op, **args: object):
            return broker.handle({'op': op, 'args': args})

        with mock.patch.dict(os.environ, {'XDG_STATE_HOME': self.tmp.name}):
            broker = RUN.Broker(cli, run_id='fixture', journal=False, capture_images=True, device='d1')
            self.assertTrue(call('look')['ok'])
            self.assertEqual(broker.images, [])
            self.assertTrue(call('tap', x=20, y=200)['ok'])
            self.assertTrue(call('look', diff=True)['image_attached'])
            self.assertTrue(call('look', image=True)['image_attached'])
            native = bytes((10, 20, 30, 255)) * (W * H * 9)
            with mock.patch.object(F, 'native_frame', return_value=(native, W * 3, H * 3, {'scale': 3})):
                self.assertTrue(call('look', zoom={'x': 20, 'y': 200, 'w': 20, 'h': 22})['image_attached'])
            self.assertEqual(call('look', image=True)['error'], 'budget')
            self.assertTrue(call('look')['ok'])
            png = call('screenshot', path='out/proof.png')
            self.assertTrue(png['ok'], png)
            handle = png['artifact']
            self.assertEqual(handle['kind'], 'screenshot')
            retained = call('artifacts', action='read', id=handle['id'])
            self.assertTrue(base64.b64decode(retained['data_b64']).startswith(b'\x89PNG'))
        blocks = MCP.tool_result({'ok': True}, broker.images)['content']
        self.assertEqual([b['type'] for b in blocks], ['text', 'image', 'image', 'image'])
        self.assertEqual([LD.decode_png(base64.b64decode(b['data']))[:2] for b in blocks[1:]],
                         [(4, 6), (W, H), (84, 90)])

    def test_failed_expectation_attaches_inline_without_broker_artifacts(self) -> None:
        import frostline_run as RUN

        e = object.__new__(F.Expect)
        e.s, e.step = self.s, 'fixture'
        with mock.patch.object(F, 'RUN_OWNER_ONLY', True):
            evidence = e._evidence(NODES)
        self.assertNotIn('screenshot', evidence)
        self.assertFalse((Path(self.s['run']) / 'expect').exists())
        broker = RUN.Broker(mock.Mock(return_value=dict(evidence, ok=False, error='expectation')),
                            run_id='expect-fixture', journal=False, capture_images=True)
        result = broker.handle({'op': 'device', 'args': {'path': 'expect', 'options': {'visible': ['Missing']}}})
        self.assertEqual(result['error'], 'expectation')
        self.assertTrue(result['image_attached'])
        self.assertEqual(broker.image_reasons, [{'index': 1, 'reason': 'failed-expectation'}])

    def test_rotated_look_still_displays_labels_on_the_right(self) -> None:
        node = {'i': 4, 'label': 'Right edge', 'vis': True, 'hit': False, 'c': [200, 134]}
        with mock.patch.object(F, 'get_tree', return_value={'nodes': [node]}), mock.patch.object(F, 'scene_orientation', return_value=4):
            row = self.look()
        self.assertEqual([(label['label'], label['x'], label['y']) for label in row['labels']], [('Right edge', 740.0, 200.0)])

    def test_look_reports_structural_nodes_on_a_modal_without_labels(self) -> None:
        node = {'i': 4, 'cls': 'UIControl', 'vis': True, 'c': [100, 200]}
        with mock.patch.object(F, 'get_tree', return_value={'nodes': [node]}):
            row = self.look()
        self.assertEqual(row['labels'], [])
        self.assertEqual(row['nodes_total'], 1)
        self.assertEqual(row['nodes_hidden'], {'unlabelled': 1})
        self.assertEqual(row['nodes'], [dict(node, reason='unlabelled')])

    def test_alpha_zero_capture_preserves_rgb(self) -> None:
        import argparse
        import io

        from frostline_record import Recorder
        from frostline_report import _frame_to_png
        from PIL import Image

        color = (38, 87, 175)
        self.raw = bytes((*color, 0)) * (W * H)

        def cli(argv, timeout) -> tuple[int, str, str]:
            return 0, json.dumps(self.look(*argv[1:])), ''

        def check_png(data: bytes, size: tuple[int, int]) -> None:
            with Image.open(io.BytesIO(data)) as png:
                self.assertEqual((png.mode, png.size, png.getpixel((0, 0))), ('RGB', size, color))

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




if __name__ == '__main__':
    unittest.main()
