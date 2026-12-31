"""device-sizes step 1: the device profiles (canon/stack/devices), run.py's profile loader, environment and generated
capabilities record, and launch.py's devicetype resolution. Host-only; nothing is launched."""
import copy
import hashlib
import importlib.util
import json
import plistlib
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
DEVICES = HERE.parents[1] / 'devices'


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


launch = load('launch_under_test', HERE.parent / 'launch.py')
dp = load('device_profile_under_test', REPO / 'runtime/app-runner/device_profile.py')

# The step 0 Mac probe: points, portrait safe area,
# status bar, corner radius, model, subtype, main-screen-class.
MAC = {
    'iphone-16': ([393, 852], 59, 34, 54, 55, 'iPhone17,3', 2556, 30),
    'iphone-17': ([402, 874], 62, 34, 54, 62, 'iPhone18,3', 2622, 36),
    'iphone-air': ([420, 912], 68, 34, 54, 62, 'iPhone18,4', 2736, 39),
    'iphone-16-plus': ([430, 932], 59, 34, 54, 55, 'iPhone17,4', 2796, 31),
    'iphone-17-pro-max': ([440, 956], 62, 34, 54, 62, 'iPhone18,2', 2868, 37),
}

# The per-size keys of the kit's iPhone 17 capabilities record, as the installed 4.37.8.4 kit has them (values only).
BASE17 = {'capabilities': {
    'ArtworkTraits': {'ArtworkDeviceIdiom': 'phone', 'ArtworkDeviceProductDescription': 'iPhone 17', 'ArtworkDeviceScaleFactor': 3.0,
                      'ArtworkDeviceSubType': 2622, 'ArtworkDisplayGamut': 'P3', 'ArtworkDynamicDisplayMode': '0',
                      'CompatibleDeviceFallback': 'iPhone17,1', 'DevicePerformanceMemoryClass': 8, 'GraphicsFeatureSetClass': 'APPLE10',
                      'GraphicsFeatureSetFallbacks': 'APPLE9:APPLE8:APPLE7:APPLE6:APPLE5:APPLE4:APPLE3:APPLE3v1:APPLE2:APPLE1:GLES2,0'},
    'DeviceCornerRadius': 62.0, 'DeviceSupportsDynamicIsland': True, 'HasThinBezel': True, 'HomeButtonType': 2,
    'IsLargeFormatPhone': True, 'MainScreenClass': 18, 'ModelNumber': 'A3258', 'RegulatoryModelNumber': 'A3258',
    'ScreenDimensionsCapability': {'main-screen-class': 36, 'main-screen-height': 874, 'main-screen-orientation': 0.0,
                                   'main-screen-pitch': 153, 'main-screen-scale': 1.0, 'main-screen-width': 402},
    'ThinningProductType': 'iPhone18,3', 'graphicsFeatureSetClass': 'APPLE10',
    'graphicsFeatureSetFallbacks': 'APPLE9:APPLE8:APPLE7:APPLE6:APPLE5:APPLE4:APPLE3:APPLE3v1:APPLE2:APPLE1:GLES2,0',
    'marketing-name': 'iPhone 17', 'memoryClass': 8, 'modelIdentifier': 'iPhone18,3', 'subtype': 2622,
    'telephony': True, 'wifi': True}}


class Profiles(unittest.TestCase):
    def test_the_five_sizes_load_and_match_the_mac(self):
        ios26 = [p.stem for p in DEVICES.glob('iphone-*.json') if 'requires_runtime' not in json.loads(p.read_text())]
        self.assertEqual(sorted(ios26), sorted(MAC))
        for pid, (pts, top, bottom, bar, corner, model, subtype, msc) in MAC.items():
            d = dp.load(DEVICES / (pid + '.json'))
            self.assertEqual(d['id'], pid)
            self.assertEqual(d['screen']['points'], pts)
            self.assertEqual(d['screen']['pixels'], [pts[0] * 3, pts[1] * 3])
            self.assertEqual((d['chrome']['safe_area_portrait']['top'], d['chrome']['safe_area_portrait']['bottom']), (top, bottom))
            self.assertEqual(d['chrome']['status_bar_height'], bar)
            self.assertEqual(d['chrome']['display_corner_radius'], corner)
            self.assertEqual(d['identity']['device_corner_radius'], corner)
            self.assertEqual(d['identity']['model_identifier'], model)
            self.assertEqual(d['identity']['artwork_subtype'], subtype)
            self.assertEqual(d['identity']['main_screen_class'], msc)
            x, y, w, h = d['chrome']['island_exclusion_rect']
            self.assertAlmostEqual(x + w / 2, pts[0] / 2, delta=0.5)   # centred
            self.assertNotIn('MainScreenClass', json.dumps(d['identity']).replace('MainScreenClass is not set', ''))

    def test_one_default_and_it_keeps_todays_values(self):
        defaults = [p.stem for p in DEVICES.glob('*.json') if json.loads(p.read_text())['default']]
        self.assertEqual(defaults, [launch.DEVICE_TYPE_DEFAULT])
        d = dp.load(DEVICES / 'iphone-17.json')
        self.assertEqual(d['chrome']['island_exclusion_rect'], [138.33, 14, 125.34, 36.67])   # root ruling: the gate does not move
        self.assertEqual(d['identity']['main_screen_pitch_at_scale_3'], 459)
        self.assertEqual(dp.env(d), {'FROSTLINE_SCREEN_PT': '402,874', 'FROSTLINE_SCREEN_SAFE': '62,34',
                                                     'FROSTLINE_SCREEN_ISLAND': '138.33,14,125.34,36.67'})

    def test_loader_refuses_bad_profiles(self):
        good = json.loads((DEVICES / 'iphone-16.json').read_text())
        bad = [('schema', lambda d: d.update(schema=2)), ('id', lambda d: d.update(id='../x')),
               ('screen.points', lambda d: d['screen'].update(points=[852, 393])),
               ('screen.points', lambda d: d['screen'].update(points=[393.5, 852])),
               ('chrome.safe_area_portrait', lambda d: d['chrome']['safe_area_portrait'].update(top=-1)),
               ('chrome.island_exclusion_rect', lambda d: d['chrome'].update(island_exclusion_rect=[300, 11, 125, 36])),
               ('identity.model_identifier', lambda d: d['identity'].update(model_identifier='iPhone17,3\nX')),
               ('identity.artwork_subtype', lambda d: d['identity'].update(artwork_subtype=2622)),
               ('identity.dynamic_island', lambda d: d['identity'].update(dynamic_island=1))]
        with tempfile.TemporaryDirectory() as t:
            for why, change in bad:
                d = copy.deepcopy(good)
                change(d)
                p = Path(t) / 'p.json'
                p.write_text(json.dumps(d))
                with self.assertRaises(ValueError, msg=why) as cm:
                    dp.load(p)
                self.assertIn(why.split('.')[0], str(cm.exception))


# lab 3 v187: the iPhone Duo device type (Xcode 27.2, inbox/fold/FOLD-FINDINGS-mac-1121.md): two integrated panels,
# Apple boots it on iOS 27.1+ only. One profile per fixed posture; screen = that posture's panel.
DUO = {'iphone-duo': ('open', 3, [669, 951], 55, 2034), 'iphone-duo-closed': ('closed', 1, [466, 678], 59, 2034)}


class DualPanel(unittest.TestCase):
    def test_duo_profiles_match_the_mac_device_type(self):
        for pid, (posture, panel, pts, corner, subtype) in DUO.items():
            d = dp.load(DEVICES / (pid + '.json'))
            self.assertEqual((d['posture'], d['screen']['panel'], d['screen']['points']), (posture, panel, pts))
            self.assertEqual(d['screen']['pixels'], [pts[0] * 3, pts[1] * 3])
            self.assertEqual((d['chrome']['display_corner_radius'], d['identity']['artwork_subtype']), (corner, subtype))
            self.assertEqual((d['identity']['model_identifier'], d['identity']['product_class']), ('iPhone19,4', 'V68'))
            self.assertEqual({p['id']: p['points'] for p in d['panels']}, {1: [466, 678], 3: [669, 951]})
            self.assertEqual({p['id']: p['corner_radii'] for p in d['panels']}, {1: [8, 59], 3: [55]})
            self.assertFalse(d['default'])
            self.assertEqual(d['unmeasured'], [])
            self.assertIsNone(d['identity']['main_screen_class'])   # MEASURED: such a phone gives no answer
            self.assertEqual(launch.device_profile_path(pid), DEVICES / (pid + '.json'))

    def test_each_posture_screen_is_one_of_its_two_panels(self):
        for pid, (posture, panel, _pts, _corner, _subtype) in DUO.items():
            d = dp.load(DEVICES / (pid + '.json'))
            self.assertIn(posture, ('closed', 'open'))
            ids = [p['id'] for p in d['panels']]
            self.assertEqual(len(ids), len(set(ids)))
            mine = next(p for p in d['panels'] if p['id'] == panel)
            self.assertEqual([mine[k] for k in ('points', 'scale', 'pixels')],
                             [d['screen'][k] for k in ('points', 'scale', 'pixels')])
            self.assertRegex(d['requires_runtime']['min_version'], r'^[0-9]+\.[0-9]+$')
            self.assertTrue(all(isinstance(k, str) and k for k in d['unmeasured']))


class IPad(unittest.TestCase):
    """The iPad (A16): 1640 x 2360 px at 264 ppi (Apple's specifications), 820 x 1180 pt at 2x, no sensor housing."""
    pad = dp.load(DEVICES / 'ipad-a16.json')

    def test_the_screen_is_apples_and_twice_the_points(self):
        self.assertEqual((self.pad['screen']['points'], self.pad['screen']['scale'], self.pad['screen']['pixels']),
                         ([820, 1180], 2, [1640, 2360]))
        self.assertEqual(self.pad['identity']['artwork_subtype'], 2360)
        self.assertFalse(self.pad['default'])

    def test_every_process_hears_pad_and_no_island(self):
        e = dp.env(self.pad)
        self.assertEqual((e['FROSTLINE_SCREEN_PT'], e['FROSTLINE_SCREEN_IDIOM']), ('820,1180', 'pad'))
        self.assertNotIn('FROSTLINE_SCREEN_ISLAND', e)

    def test_the_runner_takes_the_ipads_pictures_and_an_edge_without_a_housing(self):
        self.assertEqual((dp.asset_suffix(self.pad), dp.display_edge(self.pad)), ('ipad', '2360'))
        runner = (REPO / 'runtime/app-runner/run.py').read_text()
        self.assertEqual(runner.count('SIMULATOR_LEGACY_ASSET_SUFFIX=profiles.asset_suffix(device_profile)'), 1)
        self.assertEqual(runner.count("env['FROSTLINE_UIS_DISPLAY_EDGE'] = profiles.display_edge(device_profile)"), 1)

    def test_the_record_is_an_ipads_with_nothing_left_of_the_phone(self):
        base = plistlib.loads((HERE.parents[1] / 'capabilities/iphone-17.capabilities.plist').read_bytes())
        c = dp.capabilities(base, self.pad)['capabilities']
        self.assertEqual((c['idiom'], c['ipad'], c['ArtworkTraits']['ArtworkDeviceIdiom'], c['device-name']), ('pad', True, 'pad', 'iPad Simulator'))
        self.assertEqual((c['telephony'], c['sms'], c['contains-cellular-radio'], c['DeviceSupportsDynamicIsland']), (False,) * 4)
        for phone_only in ('IsLargeFormatPhone', 'cellular-data', 'MainScreenClass'):
            self.assertNotIn(phone_only, c)
        self.assertEqual(c['ScreenDimensionsCapability'], {'main-screen-class': 23, 'main-screen-height': 1180, 'main-screen-orientation': 0.0,
                                                           'main-screen-pitch': 132, 'main-screen-scale': 1.0, 'main-screen-width': 820})
        self.assertNotIn('iPhone', json.dumps(c))

    def test_half_an_ipad_is_refused(self):
        good = json.loads((DEVICES / 'ipad-a16.json').read_text())
        phone = json.loads((DEVICES / 'iphone-16.json').read_text())
        bad = [('idiom', dict(good, idiom='tv')), ('capabilities', {k: v for k, v in good.items() if k != 'capabilities'}),
               ('chrome.island_exclusion_rect', dict(good, chrome=dict(good['chrome'], island_exclusion_rect=[300, 11, 125, 36]))),
               ('identity.model_identifier', dict(good, identity=dict(good['identity'], model_identifier='iPhone17,3'))),
               ('identity.model_identifier', dict(phone, identity=dict(phone['identity'], model_identifier='iPad15,7')))]
        with tempfile.TemporaryDirectory() as t:
            for why, d in bad:
                (Path(t) / 'p.json').write_text(json.dumps(d))
                with self.assertRaises(ValueError, msg=why) as cm:
                    dp.load(Path(t) / 'p.json')
                self.assertEqual(str(cm.exception), why)


class PhonesStayAsTheyWere(unittest.TestCase):
    """What is made of a phone's description, byte for byte, as before the first iPad (sha256 of env and record, taken on 491f0c6d with
    the record below, so that a new answer in the real one does not touch this test)."""
    RECORD = {'capabilities': {'ScreenDimensionsCapability': {'main-screen-width': 402, 'main-screen-height': 874, 'main-screen-scale': 1,
                                                        'main-screen-pitch': 153},
                              'ArtworkTraits': {'ArtworkDeviceIdiom': 'phone', 'ArtworkDeviceSubType': 2622}, 'telephony': True, 'idiom': 'phone'}}
    BEFORE = {'iphone-16-plus': '19ffeabcca676f95',
              'iphone-16': 'f326dd9a90274b62',
              'iphone-17-pro-max': '434d98b7b9738da9',
              'iphone-17': '016f95dbe65c645a',
              'iphone-air': '071f71ee29a29372'}

    def test_not_a_byte_of_an_iphone_changes(self):
        now = {}
        for p in sorted(DEVICES.glob('iphone-*.json')):
            d = dp.load(p)
            if dp.screens(d):   # TwoScreens below
                continue
            given = json.dumps(dp.env(d)).encode() + plistlib.dumps(dp.capabilities(copy.deepcopy(self.RECORD), d), fmt=plistlib.FMT_XML, sort_keys=True)
            now[p.stem] = hashlib.sha256(given).hexdigest()[:16]
        self.assertEqual(now, self.BEFORE)

    def test_a_phones_pictures_and_edge_are_the_ones_of_before(self):
        self.assertEqual((dp.asset_suffix(None), dp.display_edge(None)), ('iphone', '2622,138.33,14,125.34,36.67'))
        for p in sorted(DEVICES.glob('iphone-*.json')):
            d = dp.load(p)
            rect = d['chrome']['island_exclusion_rect']
            if dp.screens(d):   # the phone's own answers are the outer screen's, whichever it starts with; no bar is laid out around the camera
                self.assertEqual(dp.display_edge(d), '2034,399,30,37,37', p.stem)
                self.assertNotIn('FROSTLINE_SCREEN_ISLAND', dp.env(d), p.stem)
                said = dp.capabilities({'capabilities': {'ScreenDimensionsCapability': {'main-screen-class': 1}}}, d)['capabilities']
                self.assertEqual(said['ScreenDimensionsCapability'], {'main-screen-width': 466, 'main-screen-height': 678}, p.stem)
                continue
            self.assertEqual((dp.asset_suffix(d), dp.display_edge(d)),
                             ('iphone', '%d,%g,%g,%g,%g' % (d['identity']['artwork_subtype'], *rect)), p.stem)


class TwoScreens(unittest.TestCase):
    """A phone that folds while an app runs: both screens and the three postures are in its profile, a profile that says half of it is
    refused, and every other device answers none of it."""

    def setUp(self):
        self.open, self.closed = (dp.load(DEVICES / ('iphone-duo%s.json' % s)) for s in ('', '-closed'))

    def test_both_profiles_are_one_phone(self):
        self.assertEqual((self.open['panels'], self.open['postures']), (self.closed['panels'], self.closed['postures']))
        outer, inner = (p['points'] for p in dp.screens(self.open))
        self.assertEqual((self.closed['screen']['points'], self.open['screen']['points']), (outer, inner))
        for d in (self.open, self.closed):
            self.assertEqual(dp.framebuffer(d), [max(outer[0], inner[0]), max(outer[1], inner[1])])
            rows = dp.env(d)['FROSTLINE_SCREENS'].split(';')
            self.assertEqual([r.split(':')[1].split(',')[:2] for r in rows], [[str(v) for v in s] for s in (outer, inner)])
            self.assertEqual([r.count(',') for r in rows], [26, 26])   # screen_geometry.h FL_SCREEN_ROW_NUMBERS: 28 with the id

    def test_every_other_device_has_one_screen(self):
        for p in sorted(DEVICES.glob('*.json')):
            d = dp.load(p)
            if d.get('family') != 'dual-panel':
                self.assertEqual((dp.screens(d), dp.postures(d), dp.framebuffer(d)), ([], {}, d['screen']['points']), p.stem)
                self.assertNotIn('FROSTLINE_SCREENS', dp.env(d), p.stem)

    def test_the_line_names_the_screen_the_hinge_and_the_regions(self):
        want = {'closed': (1, '1,0'), 'half': (3, '2,2.33504'), 'open': (3, '3,3.14159')}
        for name, (panel, hinge) in want.items():
            self.assertEqual(dp.posture_line(self.open, name, 7), 'seq=7 posture=%s screen=%d hinge=%s regions=%s\n' % (
                name, panel, hinge, self.open['postures'][name]['regions']))

    def test_a_screen_says_how_it_lies_its_corners_and_its_clock(self):
        chrome = {'status_bar_height': 2, 'status_bar_height_landscape': 1, 'island_exclusion_rect': None, 'display_corner_radii': [8, 9, 59, 58],
                  'display_corner_radius': 59, 'safe_area_portrait': {'bottom': 34}, 'size_classes': {'compact_width_to': 7, 'regular_height_from': 9},
                  'clock': {'strip': [84, 82], 'column': [1, 2], 'column_landscape': [3, 4], 'across': [5, 6], 'across_landscape': [7, 8], 'keeps_corner': True}}
        d = copy.deepcopy(self.closed)
        d['panels'][0].update(chrome=chrome, upright='landscapeLeft')
        self.assertEqual(dp.screen_rows(d).split(';')[0], '1:466,678,4,2,1,8,9,59,58,0,0,0,0,84,82,34,1,2,3,4,5,6,7,8,1,7,9')
        self.assertEqual(dp.corners({'display_corner_radius': 55}), [55] * 4)

    def test_a_profile_that_says_half_of_it_is_refused(self):
        def broken(change):
            d = copy.deepcopy(self.open)
            change(d)
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / 'p.json'
                path.write_text(json.dumps(d))
                with self.assertRaises(ValueError) as e:
                    dp.load(path)
            return str(e.exception)
        self.assertEqual(broken(lambda d: d.pop('postures')), 'postures.closed')
        self.assertEqual(broken(lambda d: d['postures']['half'].update(panel=2)), 'postures.half')
        self.assertEqual(broken(lambda d: d['postures']['half'].update(regions='division:1,2\nseq=9')), 'postures.half')
        self.assertEqual(broken(lambda d: d['postures']['open']['hinge'].update(angle=7)), 'postures.open')
        self.assertEqual(broken(lambda d: d.update(posture='closed')), 'posture is not the screen it starts with')
        self.assertEqual(broken(lambda d: d['panels'][0].update(id=3)), 'panels are not two screens')
        self.assertEqual(broken(lambda d: d['panels'][0]['chrome'].pop('status_bar_height')), 'panels[0].chrome.status_bar_height')
        self.assertEqual(broken(lambda d: d['panels'][1]['chrome'].update(status_bar_height=20)), 'screen is not the panel it names')
        self.assertEqual(broken(lambda d: d['panels'][1].update(upright='landscapeRight')), 'panels[1].upright')
        self.assertEqual(broken(lambda d: d['panels'][0]['chrome']['clock'].pop('across')), 'panels[0].chrome.clock')
        self.assertEqual(broken(lambda d: d['panels'][0]['chrome']['size_classes'].update(compact_width_to=-1)), 'panels[0].chrome.size_classes')
        self.assertEqual(broken(lambda d: d['identity'].update(artwork_subtype=2853)), 'identity.artwork_subtype is not the pixel height')


def _runtime(root, version):
    path = Path(root) / 'System/Library/CoreServices/SystemVersion.plist'
    path.parent.mkdir(parents=True)
    path.write_bytes(plistlib.dumps({'ProductVersion': version}))
    return root


class DuoRuntimeGate(unittest.TestCase):
    """The iPhone Duo needs iOS 27.1+; every canon kit ships 26.5. Only this gate keeps a Duo launch off that runtime."""

    def refusal(self, pid, version):
        profile = dp.load(DEVICES / (pid + '.json')) if pid else None
        with tempfile.TemporaryDirectory() as td:
            return dp.runtime_refusal(profile, _runtime(td, version) if version else Path(td) / 'missing')

    def test_duo_is_refused_below_27_1_and_accepted_from_it(self):
        for pid in DUO:
            for old in ('26.5', '27.0', '27'):
                self.assertIn('%s needs iOS 27.1 or later; this runtime is iOS %s' % (pid, old), self.refusal(pid, old))
            for new in ('27.1', '27.2', '27.10', '28', '28.0.1'):
                self.assertIsNone(self.refusal(pid, new), new)

    def test_an_unreadable_runtime_version_is_refused(self):
        for version in (None, '27.2 beta', ''):
            self.assertIn('this runtime is iOS (unknown)', self.refusal('iphone-duo', version), version)

    def test_the_other_sizes_and_no_profile_are_never_gated(self):
        for pid in [None, *MAC]:
            self.assertIsNone(self.refusal(pid, '26.5'))
            self.assertIsNone(self.refusal(pid, None))

    def test_main_refuses_right_after_the_runtime_is_selected(self):
        source = (REPO / 'runtime/app-runner/run.py').read_text()
        gate = source.index("profiles.runtime_refusal(device_profile, runtime['runtime_root'])):\n            raise RuntimeError(refusal)\n")
        self.assertLess(gate, source.index("preparation_stage('runtime-selected')"))
        self.assertIn("'unmeasured': device_profile.get('unmeasured', [])", source)


class Capabilities(unittest.TestCase):
    def test_default_record_is_the_kit_record_without_main_screen_class(self):
        out = dp.capabilities(BASE17, dp.load(DEVICES / 'iphone-17.json'))
        want = copy.deepcopy(BASE17)
        del want['capabilities']['MainScreenClass']
        want['capabilities'].update({'pearl-id': True, 'touch-id': False})   # the sensor, below
        self.assertEqual(out, want)
        self.assertIn('MainScreenClass', BASE17['capabilities'])   # the base is not changed

    def test_the_sensor_is_the_phones_own(self):
        """A phone without a home button has Face ID, one with it Touch ID: LAContext.biometryType reads these two."""
        for name in ('iphone-17', 'iphone-16'):
            has = dp.capabilities(copy.deepcopy(BASE17), dp.load(DEVICES / (name + '.json')))['capabilities']
            self.assertEqual((has['pearl-id'], has['touch-id']), (True, False), name)
        old = copy.deepcopy(dp.load(DEVICES / 'iphone-17.json'))
        old['identity']['home_button_type'] = 0
        has = dp.capabilities(copy.deepcopy(BASE17), old)['capabilities']
        self.assertEqual((has['pearl-id'], has['touch-id']), (False, True))

    def test_the_folding_phone_has_no_action_button(self):
        """Settings lists the button when MobileGestalt has it; Apple's iPhone Duo has no such row. Every other phone keeps the kit's word."""
        for p in sorted(DEVICES.glob('iphone-*.json')):
            has = dp.capabilities({'capabilities': {**BASE17['capabilities'], 'RingerButtonCapability': True}}, dp.load(p))['capabilities']
            self.assertIs(has['RingerButtonCapability'], not p.stem.startswith('iphone-duo'), p.stem)
        wrong = dp.load(DEVICES / 'iphone-duo.json')
        wrong['identity']['action_button'] = 0
        with tempfile.TemporaryDirectory() as t:
            (Path(t) / 'x.json').write_text(json.dumps(wrong))
            with self.assertRaisesRegex(ValueError, 'identity.action_button'):
                dp.load(Path(t) / 'x.json')

    def test_other_size_takes_every_per_size_answer(self):
        c = dp.capabilities(BASE17, dp.load(DEVICES / 'iphone-air.json'))['capabilities']
        self.assertEqual(c['ScreenDimensionsCapability'], {'main-screen-class': 39, 'main-screen-height': 912, 'main-screen-orientation': 0.0,
                                                           'main-screen-pitch': 153, 'main-screen-scale': 1.0, 'main-screen-width': 420})
        self.assertEqual((c['subtype'], c['ArtworkTraits']['ArtworkDeviceSubType']), (2736, 2736))
        self.assertEqual((c['modelIdentifier'], c['ThinningProductType'], c['marketing-name']), ('iPhone18,4', 'iPhone18,4', 'iPhone Air'))
        self.assertEqual((c['memoryClass'], c['ArtworkTraits']['DevicePerformanceMemoryClass']), (12, 12))
        self.assertEqual((c['ModelNumber'], c['RegulatoryModelNumber']), ('A3260', 'A3260'))
        self.assertNotIn('CompatibleDeviceFallback', c['ArtworkTraits'])
        self.assertNotIn('MainScreenClass', c)
        self.assertTrue(c['telephony'])   # keys that do not differ by size stay as the kit has them
        c16 = dp.capabilities(BASE17, dp.load(DEVICES / 'iphone-16.json'))['capabilities']
        self.assertEqual((c16['DeviceCornerRadius'], c16['graphicsFeatureSetClass'], c16['ArtworkTraits']['GraphicsFeatureSetClass']),
                         (55.0, 'APPLE9', 'APPLE9'))


class Launch(unittest.TestCase):
    def test_resolves_ids_and_names_the_known_ones(self):
        self.assertEqual(launch.device_profile_path('iphone-air'), DEVICES / 'iphone-air.json')
        for bad in ('iphone-99', '../iphone-17', 'iPhone 17', ''):
            with self.assertRaises(SystemExit) as cm:
                launch.device_profile_path(bad)
            self.assertIn('iphone-16-plus', str(cm.exception))


if __name__ == '__main__':
    unittest.main()
