"""Device sizes step 1 (tools): dynamic screen geometry across all 5 iPhone profiles,
`up --device-type`, `devices types`, status geometry, readiness/screenshot/tap/flow,
viewer name fix, MCP/serve/dev/report/lookdiff/explore contracts."""
import argparse
import importlib.util
import json
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent
REPO = TOOLS.parents[2]
DEVICES = TOOLS.parent / 'devices'
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(HERE))
from _scratch import scratch_dir   # noqa: E402

os.environ.setdefault('FROSTLINE_HOME', str(TOOLS.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-ds-tools-'))

import frostline as F   # noqa: E402
import frostline_devices as DEV   # noqa: E402
import frostline_dev as FD   # noqa: E402
import frostline_explore as FX   # noqa: E402
import frostline_human as FH   # noqa: E402
import frostline_lookdiff as LD   # noqa: E402
import frostline_mcp as MCP   # noqa: E402
import frostline_report as FR   # noqa: E402
import frostline_serve as FS   # noqa: E402
import frostline_view as FV   # noqa: E402

FIVE = {
    'iphone-16': (393, 852),
    'iphone-17': (402, 874),
    'iphone-air': (420, 912),
    'iphone-16-plus': (430, 932),
    'iphone-17-pro-max': (440, 956),
}


def make_rgba(w, h, color=(20, 40, 60, 255), body_color=None):
    if body_color is None:
        return bytes(color) * (w * h)
    top = bytes(color) * (w * min(F.STATUS_ROWS, h))
    bot = bytes(body_color) * (w * max(0, h - F.STATUS_ROWS))
    return top + bot


def write_present(frames_dir, w, h, seq=2, count=1, present_ns=123456789):
    hdr = struct.pack('<IIQQQddIIII', 0x52504c46, 1, seq, count, present_ns, 0.0, 0.0, w, h, 1, 0)
    (Path(frames_dir) / 'display.present').write_bytes(hdr)


class DeviceProfilesCatalog(unittest.TestCase):
    def test_list_types_returns_five_profiles_with_one_default(self):
        types = DEV.list_types(DEVICES)
        self.assertEqual([t['id'] for t in types],
                         ['iphone-16', 'iphone-17', 'iphone-air', 'iphone-16-plus', 'iphone-17-pro-max'])
        defaults = [t['id'] for t in types if t['default']]
        self.assertEqual(defaults, ['iphone-17'])
        for t in types:
            w, h = FIVE[t['id']]
            self.assertEqual(t['points'], [w, h])
            self.assertEqual(t['pixels'], [w * 3, h * 3])
            self.assertEqual(t['scale'], 3)
            self.assertTrue(t['profile_sha256'] and len(t['profile_sha256']) == 64)

    def test_resolve_type_accepts_id_model_and_dimensions(self):
        cases = [
            ('iphone-16', 'iphone-16'),
            ('IPHONE-16', 'iphone-16'),
            ('iPhone 15', 'iphone-16'),
            ('iPhone 15 Pro', 'iphone-16'),
            ('393x852', 'iphone-16'),
            ('393,852', 'iphone-16'),
            ('1179x2556', 'iphone-16'),
            ('iPhone 16 Pro', 'iphone-17'),
            ('iPhone 17 Pro', 'iphone-17'),
            ('402x874', 'iphone-17'),
            ('iPhone Air', 'iphone-air'),
            ('420x912', 'iphone-air'),
            ('iPhone 15 Pro Max', 'iphone-16-plus'),
            ('iPhone 16 Plus', 'iphone-16-plus'),
            ('430x932', 'iphone-16-plus'),
            ('iPhone 16 Pro Max', 'iphone-17-pro-max'),
            ('iPhone 17 Pro Max', 'iphone-17-pro-max'),
            ('440x956', 'iphone-17-pro-max'),
            ('1320x2868', 'iphone-17-pro-max'),
        ]
        for spec, want in cases:
            self.assertEqual(DEV.resolve_type(spec, DEVICES)['id'], want, spec)
        for bad in ('', 'iphone-12', '../iphone-17', '100x200'):
            with self.assertRaises(ValueError, msg=bad) as cm:
                DEV.resolve_type(bad, DEVICES)
            self.assertIn('iphone-16', str(cm.exception))

    def test_run_device_resolution_priority_and_backward_compat(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            app_run = root / 'app_run'
            frames = root / 'frames'
            app_run.mkdir()
            frames.mkdir()

            # 1. Backward compatibility: empty / legacy session falls back to 402x874
            info = DEV.read_run_device({}, DEVICES)
            self.assertEqual(info['points'], [402, 874])
            self.assertEqual(info['id'], 'iphone-17')
            self.assertEqual(info['source'], 'default')

            # 2. Variant token devicetype.<id>
            info = DEV.read_run_device({'variant': 'uisdark+devicetype.iphone-air'}, DEVICES)
            self.assertEqual(info['points'], [420, 912])
            self.assertEqual(info['id'], 'iphone-air')
            self.assertEqual(info['source'], 'variant')

            # 3. display.present overrides variant
            write_present(frames, 430, 932)
            info = DEV.read_run_device({'frames': str(frames), 'variant': 'devicetype.iphone-air'}, DEVICES)
            self.assertEqual(info['points'], [430, 932])
            self.assertEqual(info['source'], 'display.present')

            # 4. result.json screen_scale.framebuffer_px overrides display.present
            (app_run / 'result.json').write_text(json.dumps({
                'screen_scale': {'app': 3, 'framebuffer_px': [440, 956], 'display_px': [1320, 2868]}
            }))
            info = DEV.read_run_device({'app_run': str(app_run), 'frames': str(frames)}, DEVICES)
            self.assertEqual(info['points'], [440, 956])
            self.assertEqual(info['source'], 'result.screen_scale')

            # 5. result.json device_profile.points is highest priority
            (app_run / 'result.json').write_text(json.dumps({
                'device_profile': {'id': 'iphone-16', 'name': 'iPhone 16', 'points': [393, 852], 'sha256': 'a' * 64},
                'screen_scale': {'app': 3, 'framebuffer_px': [393, 852], 'display_px': [1179, 2556]},
            }))
            info = DEV.read_run_device({'app_run': str(app_run), 'frames': str(frames)}, DEVICES)
            self.assertEqual(info['points'], [393, 852])
            self.assertEqual(info['id'], 'iphone-16')
            self.assertEqual(info['name'], 'iPhone 16')
            self.assertEqual(info['source'], 'result.device_profile')


class DynamicFrameAndReadiness(unittest.TestCase):
    def test_frame_bytes_accepts_every_profile_size_and_rejects_mismatch(self):
        with tempfile.TemporaryDirectory() as td:
            for pid, (w, h) in FIVE.items():
                d = Path(td) / pid
                fr = d / 'frames'
                ar = d / 'app_run'
                fr.mkdir(parents=True)
                ar.mkdir(parents=True)
                (ar / 'result.json').write_text(json.dumps({
                    'device_profile': {'id': pid, 'name': pid, 'points': [w, h], 'sha256': '0' * 64},
                }))
                s = {'frames': str(fr), 'app_run': str(ar)}
                # Wrong-size frame is rejected
                (fr / 'display.rgba').write_bytes(b'\x00' * (w * h * 4 - 4))
                self.assertIsNone(F.frame_bytes(s), pid)
                # Exact profile-sized frame is accepted
                raw = make_rgba(w, h, (1, 2, 3, 255))
                (fr / 'display.rgba').write_bytes(raw)
                got = F.frame_bytes(s)
                self.assertIsNotNone(got, pid)
                self.assertEqual(len(got), w * h * 4)

    def test_ready_watch_reaches_first_ui_and_settles_at_393x852(self):
        """Regression for PR #1064 blocker #1: ReadyWatch must see 393x852 frames and become ready."""
        with tempfile.TemporaryDirectory() as td:
            fr = Path(td) / 'frames'
            ar = Path(td) / 'app_run'
            fr.mkdir()
            ar.mkdir()
            (ar / 'result.json').write_text(json.dumps({
                'device_profile': {'id': 'iphone-16', 'name': 'iPhone 16', 'points': [393, 852], 'sha256': '1' * 64},
            }))
            (ar / 'stderr.log').write_text('')
            # Non-uniform body so ReadyWatch counts it as real content
            w, h = 393, 852
            raw = bytearray(make_rgba(w, h, (0, 0, 0, 255), (255, 255, 255, 255)))
            raw[(F.STATUS_ROWS + 10) * w * 4:(F.STATUS_ROWS + 20) * w * 4] = b'\x10\x20\x30\xff' * (w * 10)
            (fr / 'display.rgba').write_bytes(bytes(raw))
            s = {'frames': str(fr), 'app_run': str(ar), 'id': 'test-393', 't_up': 0.0}
            with mock.patch.object(F, 'context_id', return_value=42), \
                    mock.patch.object(F, 'boot_breakdown', return_value={'milestones': {}}):
                rw = F.ReadyWatch(s, grace=0.0, settle=False)
                rw.t0 = 0.0
                self.assertIsNotNone(rw.poll_first())
                for _ in range(4):
                    rw.poll()
                self.assertIsNotNone(rw.ready())
                self.assertEqual(rw.by, 'frame-stable')

    def test_screenshot_and_look_at_393x852_and_landscape(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fr, ar, run = root / 'frames', root / 'app_run', root / 'run'
            for p in (fr, ar, run):
                p.mkdir()
            w, h = 393, 852
            (ar / 'result.json').write_text(json.dumps({
                'device_profile': {'id': 'iphone-16', 'name': 'iPhone 16', 'points': [w, h], 'sha256': '2' * 64},
                'screen_scale': {'app': 3, 'framebuffer_px': [w, h], 'display_px': [w * 3, h * 3]},
            }))
            raw = make_rgba(w, h, (5, 5, 5, 255), (40, 80, 120, 255))
            (fr / 'display.rgba').write_bytes(raw)
            s = {'id': 's393', 'state': 'ready', 'frames': str(fr), 'app_run': str(ar), 'run': str(run)}

            # Portrait screenshot
            out_png = root / 'p.png'
            with mock.patch.object(F, 'live_session', return_value=s):
                res = F.cmd_screenshot(argparse.Namespace(path=str(out_png), native=False, scale=None))
            self.assertEqual((res['w'], res['h']), (393, 852))
            self.assertEqual(LD.decode_png(out_png.read_bytes())[:2], (393, 852))

            # Landscape screenshot (orientation 3)
            (fr / 'scene-orientation').write_text('3\n')
            out_land = root / 'l.png'
            with mock.patch.object(F, 'live_session', return_value=s):
                res_l = F.cmd_screenshot(argparse.Namespace(path=str(out_land), native=False, scale=None))
            self.assertEqual((res_l['w'], res_l['h']), (852, 393))
            self.assertEqual(LD.decode_png(out_land.read_bytes())[:2], (852, 393))

            # Look at 393x852 portrait
            (fr / 'scene-orientation').write_text('1\n')
            with mock.patch.object(F, 'live_session', return_value=s), \
                    mock.patch.object(F, 'get_tree', return_value={'nodes': []}):
                lk = F.cmd_look(argparse.Namespace(
                    path=str(root / 'look.png'), native=False, scale=None, labels=20, all_labels=False,
                    diff=None, save_baseline=None, mask=None, inline_png=False))
            self.assertEqual((lk['w'], lk['h']), (393, 852))
            self.assertEqual(lk['app_scale'], 3)
            self.assertTrue(lk['content_sha256'])

    def test_tap_bounds_and_rotation_follow_device_size(self):
        s393 = {'variant': 'devicetype.iphone-16'}
        s440 = {'variant': 'devicetype.iphone-17-pro-max'}

        # 393x852 accepts (392, 851) and rejects (395, 851)
        sent = []
        with mock.patch.object(F, 'live_session', return_value=s393), \
                mock.patch.object(F, 'scene_orientation', return_value=1), \
                mock.patch.object(F, 'send_plan', side_effect=lambda s, p: (sent.append(p) or 1, {'status': 'done'})):
            r = F.cmd_tap(argparse.Namespace(x=392.0, y=851.0, hold=80, text=None))
            self.assertTrue(r['ok'])
            with self.assertRaises(F.Fail) as cm:
                F.cmd_tap(argparse.Namespace(x=395.0, y=851.0, hold=80, text=None))
            self.assertEqual(cm.exception.kind, 'usage')
            self.assertEqual(cm.exception.extra['screen'], [393, 852])

        # 440x956 accepts (435, 950) which would fail on 402x874
        with mock.patch.object(F, 'live_session', return_value=s440), \
                mock.patch.object(F, 'scene_orientation', return_value=1), \
                mock.patch.object(F, 'send_plan', return_value=(1, {'status': 'done'})):
            r = F.cmd_tap(argparse.Namespace(x=435.0, y=950.0, hold=80, text=None))
            self.assertTrue(r['ok'])

        # Round-trip orientation mapping at 393x852
        for o in (1, 2, 3, 4):
            dx, dy = F.to_display(o, 100.0, 200.0, size=(393, 852))
            ix, iy = F.to_interface(o, dx, dy, size=(393, 852))
            self.assertAlmostEqual(ix, 100.0)
            self.assertAlmostEqual(iy, 200.0)

    def test_tiles_pixel_and_flow_helpers_work_at_non_default_sizes(self):
        for pid, (w, h) in (('iphone-16', (393, 852)), ('iphone-17-pro-max', (440, 956))):
            raw = bytearray(make_rgba(w, h, (10, 10, 10, 255), (20, 30, 40, 255)))
            th = F.tile_hashes(bytes(raw), size=(w, h))
            self.assertEqual(len(th), F.TILE_COLS * F.TILE_ROWS)
            self.assertEqual(F.tiles_in([0, 0, w, h], size=(w, h)), set(range(F.TILE_COLS * F.TILE_ROWS)))
            # Pixel spec near the bottom-right corner of 440x956
            spec = F.pixel_spec('%d,%d=141e28' % (w - 2, h - 2), size=(w, h))
            ok, _ = F.pixel_look(bytes(raw), spec, size=(w, h))
            self.assertTrue(ok, pid)
            # Flow point percentage scales with device size
            px, py = F.flow_point('50%,50%', size=(w, h))
            self.assertAlmostEqual(px, w / 2.0)
            self.assertAlmostEqual(py, h / 2.0)
            # flow_frame validates against session's dynamic size
            with tempfile.TemporaryDirectory() as td:
                fr = Path(td)
                write_present(fr, w, h)
                (fr / 'display.rgba').write_bytes(bytes(raw))
                got, meta = F.flow_frame({'frames': str(fr), 'variant': 'devicetype.' + pid})
                self.assertEqual(meta['quality'], 'valid')
                self.assertEqual(len(got), w * h * 4)


class CliAndStatusContracts(unittest.TestCase):
    def test_device_type_variant_helper(self):
        a = argparse.Namespace(device_type='iPhone 15', variant='', scale=None)
        summary = F._device_type_variant(a)
        self.assertEqual(a.variant, 'devicetype.iphone-16')
        self.assertEqual(summary['id'], 'iphone-16')
        self.assertEqual(summary['points'], [393, 852])

        # Duplicate specification fails cleanly
        dup = argparse.Namespace(device_type='iphone-16', variant='devicetype.iphone-17', scale=None)
        with self.assertRaises(F.Fail) as cm:
            F._device_type_variant(dup)
        self.assertEqual(cm.exception.kind, 'usage')

        # Unknown device type points caller to `frostline devices types`
        bad = argparse.Namespace(device_type='iphone-99', variant='', scale=None)
        with self.assertRaises(F.Fail) as cm:
            F._device_type_variant(bad)
        self.assertEqual(cm.exception.kind, 'usage')
        self.assertIn('devices types', cm.exception.extra.get('next', ''))

    def test_devices_types_command_and_human_renderer(self):
        args = F.parser().parse_args(['devices', 'types'])
        self.assertEqual(args.action, 'types')
        res = F.cmd_devices(args)
        self.assertTrue(res['ok'])
        self.assertEqual(res['default'], 'iphone-17')
        self.assertEqual(len(res['types']), 5)
        ui = F.U.UI(json_out=False)
        lines = FH.r_devices(ui, res, F.CFG)
        text = '\n'.join(lines)
        self.assertIn('iphone-16', text)
        self.assertIn('393x852', text)
        self.assertIn('iphone-17-pro-max', text)
        self.assertIn('440x956', text)

    def test_status_limits_scales_frame_mb_from_device_profile(self):
        # Default 402x874
        lim17 = F.status_limits(None)['take']['frame_mb']
        self.assertEqual(lim17, {'presented': 1.41, 'native_2x': 5.6, 'native_3x': 12.6})
        # 393x852
        lim16 = F.status_limits({'variant': 'devicetype.iphone-16'})['take']['frame_mb']
        self.assertEqual(lim16, {'presented': 1.34, 'native_2x': 5.4, 'native_3x': 12.1})
        # 440x956 (DESIGN-device-sizes.md: 15.1 MB at 3x)
        lim_pm = F.status_limits({'variant': 'devicetype.iphone-17-pro-max'})['take']['frame_mb']
        self.assertEqual(lim_pm, {'presented': 1.68, 'native_2x': 6.7, 'native_3x': 15.1})

    def test_up_test_explore_parsers_accept_device_type(self):
        p = F.parser()
        self.assertEqual(p.parse_args(['up', 'settings', '--device-type', 'iphone-16']).device_type, 'iphone-16')
        self.assertEqual(p.parse_args(['test', '/tmp/x', '--device-type', '420x912']).device_type, '420x912')
        self.assertEqual(p.parse_args(['explore', 'Demo', '--device-type', 'iphone-air']).device_type, 'iphone-air')


class CrossToolContracts(unittest.TestCase):
    def test_viewer_name_fix_and_dynamic_screen_config(self):
        # Default name is iPhone 17 (not iPhone 17 Pro)
        self.assertEqual(FV.View._row('solo', True, 'Demo', 'ready')['name'], 'iPhone 17')
        self.assertEqual(FV.View._row('d1', True, 'Demo', 'ready')['name'], 'iPhone 17 (d1)')
        self.assertEqual(FV.View._row('d2', True, 'Demo', 'ready', device_name='iPhone 16')['name'], 'iPhone 16 (d2)')

        # screen_config sends dynamic 393x852 (and landscape 852x393)
        with tempfile.TemporaryDirectory() as td:
            fr = Path(td)
            sent = []
            s = {'frames': str(fr), 'variant': 'devicetype.iphone-16'}
            o, sz = FV.screen_config(s, sent.append)
            self.assertEqual((o, sz), (1, (393, 852)))
            self.assertEqual(json.loads(sent[-1][1:])['width'], 393)
            self.assertEqual(json.loads(sent[-1][1:])['height'], 852)

            (fr / 'scene-orientation').write_text('3\n')
            o2, sz2 = FV.screen_config(s, sent.append)
            self.assertEqual((o2, sz2), (3, (852, 393)))
            self.assertEqual(json.loads(sent[-1][1:])['width'], 852)
            self.assertEqual(json.loads(sent[-1][1:])['height'], 393)

    def test_report_collect_live_frame_accepts_393x852(self):
        with tempfile.TemporaryDirectory() as td:
            fr = Path(td) / 'frames'
            shots = Path(td) / 'shots'
            fr.mkdir()
            shots.mkdir()
            (fr / 'display.rgba').write_bytes(make_rgba(393, 852, (9, 9, 9, 255)))
            s = {'state': 'booting', 'frames': str(fr), 'variant': 'devicetype.iphone-16'}
            self.assertEqual(FR.collect_live_frame(s, shots), 1)
            self.assertTrue((shots / 'live-booting.png').is_file())

    def test_lookdiff_masks_scale_to_screen_size(self):
        m = dict(LD.parse_masks(['status-bar', 'home-indicator'], size=(393, 852)))
        self.assertEqual(m['status-bar'], (0, 0, 393, 59))
        self.assertEqual(m['home-indicator'], (0, 818, 393, 34))

    def test_mcp_serve_dev_explore_plumbing(self):
        self.assertIn('--device-type=iphone-16', MCP.argv_for('up', {'app': 'Demo', 'device_type': 'iphone-16'}))
        self.assertIn('--device-type=393x852', MCP.argv_for('test', {'target': '/tmp/x', 'device_type': '393x852'}))
        self.assertIn('device_type', MCP.SHORT_KEYS)
        self.assertIn('screen', MCP.SHORT_KEYS)
        dev_schema = next(sc for n, _, sc in MCP.TOOLS if n == 'devices')
        self.assertIn('types', dev_schema['properties'])

        rec = {'name': 'u', 'scopes': ['drive'], 'devices': ['d1'], 'hash': 'h'}
        self.assertIn('--device-type=iPhone 16 Pro', FS.checked_argv(rec, ['up', 'Demo', '--device-type', 'iPhone 16 Pro']))
        self.assertEqual(FS.checked_argv(rec, ['devices', 'types']), ['devices', 'types'])
        types_payload = json.dumps({'ok': True, 'types': [{'id': 'iphone-16'}]}).encode()
        self.assertEqual(FS.only_my_devices(types_payload, ['d1']), types_payload)

        launch = []
        self.assertEqual(FD.take_up_option(['--device-type', 'iphone-air'], 0, launch), 2)
        self.assertEqual(launch, ['--device-type=iphone-air'])

        img = FX.Image(1179, 2556, b'', points_w=393.0)
        self.assertAlmostEqual(img.scale, 3.0)

    def test_make_kit_ships_frostline_devices(self):
        src = (REPO / 'canon/stack/kit/make_kit412.py').read_text()
        self.assertIn("'frostline_devices.py'", src)


if __name__ == '__main__':
    unittest.main()
