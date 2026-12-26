"""Device sizes step 1 (tools): dynamic screen geometry across all 5 iPhone profiles,
`up --device-type`, `devices types`, status geometry, readiness/screenshot/tap/flow,
MCP/serve/dev/report contracts."""
import argparse
import json
import os
import plistlib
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
from _scratch import scratch_dir  # noqa: E402

os.environ.setdefault('FROSTLINE_HOME', str(TOOLS.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-ds-tools-'))

import frostline_core as F  # noqa: E402
import frostline_devices as DEV  # noqa: E402

FIVE = {
    'iphone-16': (393, 852),
    'iphone-17': (402, 874),
    'iphone-air': (420, 912),
    'iphone-16-plus': (430, 932),
    'iphone-17-pro-max': (440, 956),
}
DUO = {'iphone-duo-closed': (466, 678), 'iphone-duo': (669, 951)}   # lab 3 v187: iOS 27.1+ only (requires_runtime)


def make_rgba(w, h, color=(20, 40, 60, 255), body_color=None):
    if body_color is None:
        return bytes(color) * (w * h)
    top = bytes(color) * (w * min(F.STATUS_ROWS, h))
    bot = bytes(body_color) * (w * max(0, h - F.STATUS_ROWS))
    return top + bot


def write_present(frames_dir, w, h, seq=2, count=1, present_ns=123456789):
    hdr = struct.pack('<IIQQQddIIII', 0x52504c46, 1, seq, count, present_ns, 0.0, 0.0, w, h, 1, 0)
    (Path(frames_dir) / 'display.present').write_bytes(hdr)


from _scratch import run_folder_tmp  # noqa: E402
from frostline_commands import tap  # noqa: E402

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it


class DeviceProfilesCatalog(unittest.TestCase):
    def test_the_public_device_table_is_the_device_data(self) -> None:
        text = (REPO / 'docs/compatibility.md').read_text()
        section = text.split('## Devices and iOS version\n', 1)[1].split('\n## ', 1)[0]
        rows = {}
        for line in section.splitlines():
            cells = [c.strip() for c in line.strip('|').split('|')]
            if line.startswith(('| iPhone', '| iPad')):
                rows[cells[1].strip('`')] = (cells[0].removesuffix(' (the default)'), cells[0].endswith('(the default)'), cells[2], cells[3])
        want = {}
        for p in DEV.load_profiles(DEVICES):
            if p.get('requires_runtime'):
                self.assertIn(f"`{p['id']}`", section)
                continue
            models = [c['model'] for c in p['covers'] if c['model'] != p['name']]
            w, h = p['screen']['points']
            want[p['id']] = (p['name'], bool(p.get('default')), f'{w} x {h}', ', '.join(models))
        self.assertEqual(rows, want)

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

    def test_screen_size_parses_result_json_once_until_it_is_rewritten(self):
        # perf-blitz-01 (py-spy, MEASURED 25.7 % of a flow worker): every settle poll re-read and re-parsed result.json
        import frostline_runs as FRU
        with tempfile.TemporaryDirectory() as td:
            app_run = Path(td)
            path = app_run / 'result.json'
            path.write_text(json.dumps({'device_profile': {'id': 'iphone-16', 'points': [393, 852]}}))
            s = {'app_run': str(app_run)}
            with mock.patch.object(FRU, 'read_guest_json', wraps=FRU.read_guest_json) as reads:
                for _ in range(20):
                    self.assertEqual(DEV.screen_size(s, devices=DEVICES), (393, 852))
                self.assertEqual(reads.call_count, 1)

                # the runner rewrites the record by atomic replace: a new inode is read again
                tmp = app_run / '.result.tmp'
                tmp.write_text(json.dumps({'device_profile': {'id': 'iphone-air', 'points': [420, 912]}}))
                os.replace(tmp, path)
                self.assertEqual(DEV.screen_size(s, devices=DEVICES), (420, 912))
                self.assertEqual(reads.call_count, 2)

                # an in-place rewrite of the same size and inode: a new mtime is read again
                st = path.stat()
                path.write_text(json.dumps({'device_profile': {'id': 'iphone-air', 'points': [440, 956]}}))
                self.assertEqual(path.stat().st_size, st.st_size)
                os.utime(path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000))
                self.assertEqual(DEV.screen_size(s, devices=DEVICES), (440, 956))
                self.assertEqual(reads.call_count, 3)

                # removed: no stale geometry
                path.unlink()
                self.assertEqual(DEV.screen_size(s, devices=DEVICES), DEV.DEFAULT_SCREEN)


class DynamicFrameAndReadiness(unittest.TestCase):
    def setUp(self) -> None:
        # frames folders with a frame and no DisplayHost: the request for a fresh frame is not under test here
        env = mock.patch.dict(os.environ, {'FROSTLINE_DEMAND': '0'})
        env.start()
        self.addCleanup(env.stop)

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

    def test_tap_bounds_and_rotation_follow_device_size(self):
        s393 = {'variant': 'devicetype.iphone-16'}
        s440 = {'variant': 'devicetype.iphone-17-pro-max'}

        # 393x852 accepts (392, 851) and rejects (395, 851)
        sent = []
        with mock.patch.object(F, 'live_session', return_value=s393), \
                mock.patch.object(F, 'scene_orientation', return_value=1), \
                mock.patch.object(F, 'send_plan', side_effect=lambda s, p: (sent.append(p) or 1, {'status': 'done'})):
            r = tap.run(tap.TapArgs(x=392.0, y=851.0), F.CommandHost(vars(F)))
            self.assertTrue(r['ok'])
            with self.assertRaises(F.Fail) as cm:
                tap.run(tap.TapArgs(x=395.0, y=851.0), F.CommandHost(vars(F)))
            self.assertEqual(cm.exception.kind, 'usage')
            self.assertEqual(cm.exception.extra['screen'], [393, 852])

        # 440x956 accepts (435, 950) which would fail on 402x874
        with mock.patch.object(F, 'live_session', return_value=s440), \
                mock.patch.object(F, 'scene_orientation', return_value=1), \
                mock.patch.object(F, 'send_plan', return_value=(1, {'status': 'done'})):
            r = tap.run(tap.TapArgs(x=435.0, y=950.0), F.CommandHost(vars(F)))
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


class ControlServerScreen(unittest.TestCase):
    """The server that takes the pictures refuses a frame of another size than the screen's, and a tap outside it. Told 402 x 874 for
    every device, it gave no picture of any device but the iPhone 17 and refused taps near the far corner of the larger ones."""

    def told(self, session: dict) -> tuple:
        with mock.patch.object(F, 'INSTALLED', True), mock.patch.object(F.G, 'channel_fd', return_value=3):
            rec = F._control_record({'id': 's1', 'frames': '/nowhere', 'variant': '', **session})
        return rec['screen_w'], rec['screen_h']

    def test_it_is_told_the_own_screen_of_every_device_there_is(self) -> None:
        profiles = DEV.load_profiles(DEVICES)   # the product's own list: the next device is in it by itself
        self.assertEqual({p['id'] for p in profiles}, {p.stem for p in DEVICES.glob('*.json')})
        self.assertGreater(len({tuple(p['screen']['points']) for p in profiles}), 1)
        for p in profiles:
            with self.subTest(p['id']):
                self.assertEqual(self.told({'variant': 'devicetype.' + p['id']}), tuple(p['screen']['points']))

    def test_a_device_that_names_no_type_goes_by_its_frame_else_the_default(self) -> None:
        self.assertEqual(self.told({}), (402, 874))
        with tempfile.TemporaryDirectory() as td:
            write_present(td, 440, 956)
            self.assertEqual(self.told({'frames': td}), (440, 956))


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

        # Unknown device type points caller to `frostline device types`
        bad = argparse.Namespace(device_type='iphone-99', variant='', scale=None)
        with self.assertRaises(F.Fail) as cm:
            F._device_type_variant(bad)
        self.assertEqual(cm.exception.kind, 'usage')
        self.assertIn('device types', cm.exception.extra.get('next', ''))

    def test_an_app_for_iphone_only_is_refused_on_an_ipad_and_nowhere_else(self) -> None:
        pads = [p['id'] for p in DEV.load_profiles(DEVICES) if p.get('idiom') == 'pad']
        phones = [p['id'] for p in DEV.load_profiles(DEVICES) if p.get('idiom') != 'pad']
        self.assertTrue(pads)
        with tempfile.TemporaryDirectory() as td:
            app = Path(td) / 'My App.app'
            app.mkdir()
            for families, refused in (([1], True), (1, True), (['1'], True), ([1, 1], True), ([], False), ([1, 2], False), ([2], False), ('2', False),
                                      ('1,2', False), ([1.0, 2.0], False), ([6], False), (None, False)):
                info = {'CFBundleIdentifier': 'org.example.app', **({} if families is None else {'UIDeviceFamily': families})}
                (app / 'Info.plist').write_bytes(plistlib.dumps(info))
                for device in [*pads, *phones, None]:
                    with self.subTest(families=families, device=device):
                        if refused and device in pads:
                            with self.assertRaises(F.Fail) as cm:
                                F._app_for_device(app, device)
                            self.assertEqual(cm.exception.kind, 'unsupported')
                            self.assertIn('My App.app is made for iPhone only', str(cm.exception))
                            self.assertEqual(cm.exception.extra['next'], f"frostline up '{app}' --device-type iphone-17")
                        else:
                            F._app_for_device(app, device)
            (app / 'Info.plist').write_bytes(plistlib.dumps({'UIDeviceFamily': [1]}))
            for typed, instead in ((['My App', '--device-type', 'iPad Air (5th generation)', '--dev'], "up 'My App' --device-type iphone-17 --dev"),
                                   (['--device-type=ipad-a16', 'x/My.app'], 'up --device-type iphone-17 x/My.app'),
                                   (['x/My.app', '--variant', 'devicetype.ipad-a16'], f"up '{app}' --device-type iphone-17")):
                with self.assertRaises(F.Fail) as cm:   # what was typed, with the device changed
                    F._app_for_device(app, pads[0], typed)
                self.assertEqual(cm.exception.extra['next'], 'frostline ' + instead)
            with self.assertRaises(F.Fail) as cm:   # a relaunch: this iPad has to go first
                F._app_for_device(app, pads[0], running=True)
            again = 'this device is an iPad: take the device down if you started it, then start the app again with --device-type iphone-17'
            self.assertEqual((cm.exception.extra['next'], cm.exception.extra['hint']), ('frostline status', again))
            with mock.patch.object(F, 'DEVICE', 'pad1'), self.assertRaises(F.Fail) as cm:
                F._app_for_device(app, pads[0], running=True)
            self.assertEqual((cm.exception.extra['next'], cm.exception.extra['hint']), ('frostline --device pad1 status', again))
            (app / 'Info.plist').write_bytes(b'not a plist')
            F._app_for_device(app, pads[0])   # the start itself says what is wrong with it

    def test_a_test_run_asks_the_same_of_the_app_under_test(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            for path, families in (('target/Shop.app', [1]), ('expanded/Host.app', [1]), ('expanded/Runner.app', [1, 2])):
                (Path(td) / path).mkdir(parents=True)
                (Path(td) / path / 'Info.plist').write_bytes(plistlib.dumps({'UIDeviceFamily': families}))
            ui = {'hosted': True, 'app_name': 'Runner.app', 'ui_target': {'path': str(Path(td) / 'target/Shop.app')}}
            for receipt, name in ((ui, 'Shop.app'), ({'hosted': True, 'app_name': 'Host.app'}, 'Host.app')):
                for a in (argparse.Namespace(device_type='iPad (A16)', variant=''), argparse.Namespace(device_type=None, variant='devicetype.ipad-a16')):
                    with self.subTest(app=name), self.assertRaises(F.Fail) as cm:
                        F._app_for_test(a, td, receipt)
                    self.assertIn(name + ' is made for iPhone only', str(cm.exception))
                    self.assertEqual(cm.exception.extra['hint'], 'the same command with --device-type iphone-17')
                    self.assertEqual(a.variant, '' if a.device_type else 'devicetype.ipad-a16')   # the start adds the token itself
                F._app_for_test(argparse.Namespace(device_type=None, variant=''), td, receipt)
            pad = argparse.Namespace(device_type='ipad-a16', variant='')
            F._app_for_test(pad, td, {'hosted': True, 'app_name': 'Runner.app'})
            F._app_for_test(pad, td, {'hosted': False, 'app_name': 'Debug-iphonesimulator'})   # a test bundle without an app
        test = (Path(F.__file__).resolve().parent / 'frostline_commands/lifecycle.py').read_text()
        self.assertLess(test.index('host._app_for_test(a, d, receipt)'), test.index('host._launch_up('))

    def test_a_scale_above_the_devices_own_is_refused(self) -> None:
        for device, scale, fine in (('ipad-a16', 3, False), ('ipad-a16', 2, True), ('ipad-a16', 1, True), ('iphone-17', 3, True), (None, 3, True)):
            a = argparse.Namespace(device_type=device, variant='', scale=scale)
            with self.subTest(device=device, scale=scale):
                if fine:
                    self.assertEqual(F._device_type_variant(a)['scale'], scale)
                    continue
                with self.assertRaises(F.Fail) as cm:
                    F._device_type_variant(a)
                self.assertEqual(cm.exception.kind, 'usage')
                self.assertIn('has a 2x screen; --scale 3 is more than it has', str(cm.exception))
                self.assertEqual(cm.exception.extra['hint'], 'the same command with --scale 2, or without --scale')

    def test_up_asks_whether_the_app_is_for_the_device(self) -> None:   # (relaunch: test_relaunch_app_differs)
        tools = Path(F.__file__).resolve().parent
        up = (tools / 'frostline_commands/up_effects.py').read_text()
        self.assertRegex(up, r'host\._app_for_device\(\s+a\.app,\s+str\(device_type_info\["id"\]\),\s+getattr\(a, "_typed_argv", None\),\s+tree=filed')
        self.assertLess(up.index('a.app = hit'), up.index('host._app_for_device('))   # the app the name stands for

    def test_up_and_test_parsers_accept_device_type(self):
        p = F.parser()
        self.assertEqual(p.parse_args(['up', 'settings', '--device-type', 'iphone-16']).device_type, 'iphone-16')
        self.assertEqual(p.parse_args(['test', 'xctest', '/tmp/x', '--device-type', '420x912']).device_type, '420x912')


class CrossToolContracts(unittest.TestCase):
    def setUp(self) -> None:
        env = mock.patch.dict(os.environ, {'FROSTLINE_DEMAND': '0'})
        env.start()
        self.addCleanup(env.stop)

    def test_make_kit_ships_frostline_devices(self):
        src = (REPO / 'canon/stack/kit/make_kit412.py').read_text()
        self.assertIn("'frostline_devices.py'", src)


if __name__ == '__main__':
    unittest.main()
