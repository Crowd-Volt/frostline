"""device-sizes step 1 (2026-11-20): one device profile per iPhone screen size (canon/stack/devices/<id>.json, written by
Frostline from public specifications and numbers observed on the Mac simulator; a private note).
run.py loads this module from SRC; launch.py passes the chosen profile as --device-profile. Without a profile run.py
behaves exactly as before (the iPhone 17 class screen, 402 x 874 pt). Standard library only."""
import copy
import json
import plistlib
import re
from pathlib import Path

SCHEMA = 1
POSTURES = ('closed', 'half', 'open')
REGION = r'(?:occlusion|surface|division):[0-9.]+(?:,[0-9.]+){3}(?:(?:,[0-9.]+){4})?(?::-?[A-Za-z]{1,40})?'   # host_scene.m CVSceneRegionsFromSpec
REGIONS = r'(?:%s(?:;%s)*)?' % (REGION, REGION)
UPRIGHT = {'portrait': 1, 'landscapeLeft': 4}   # an app's UIInterfaceOrientation on a panel while the phone is held upright
CLOCK = ('column', 'column_landscape', 'across', 'across_landscape')


def num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def idiom(profile):
    """'pad' for an iPad's profile, else 'phone' (a profile that does not say, and no profile)"""
    return (profile or {}).get('idiom', 'phone')


def asset_suffix(profile):
    """SIMULATOR_LEGACY_ASSET_SUFFIX: whose pictures (name~ipad, name~iphone) the frameworks take"""
    return {'pad': 'ipad', 'phone': 'iphone'}[idiom(profile)]


def display_edge(profile):
    """FROSTLINE_UIS_DISPLAY_EDGE: the screen's artwork subtype and, on a phone, the rectangle of its sensor housing; no iPad has one"""
    if not profile:
        return '2622,138.33,14,125.34,36.67'
    rect = (screens(profile) or [profile])[0]['chrome'].get('island_exclusion_rect') or []   # of two screens the first: the phone's answers are its
    return ','.join(['%d' % profile['identity']['artwork_subtype'], *('%g' % v for v in rect)])


def island(chrome, width):
    """the sensor housing's rectangle [x, y, w, h] in points, checked against a screen WIDTH points wide; None: it is not one"""
    ir = chrome.get('island_exclusion_rect')
    return ir if (isinstance(ir, list) and len(ir) == 4 and all(num(v) and v >= 0 for v in ir) and ir[2] > 0 and ir[3] > 0
                  and ir[0] + ir[2] <= width and ir[1] + ir[3] <= 120) else None


def screens(profile):
    """the panels of a phone with two screens (family dual-panel), each with its own chrome: the app moves between them while it runs
    (`device posture`). [] for every other device and for a profile that does not say both."""
    panels = (profile or {}).get('panels') if (profile or {}).get('family') == 'dual-panel' else None
    return panels if isinstance(panels, list) and len(panels) == 2 and all(isinstance(p, dict) and p.get('chrome') for p in panels) else []


def corners(chrome):
    """the corner radii [top left, bottom left, bottom right, top right] in points: display_corner_radii, or display_corner_radius for all"""
    return chrome.get('display_corner_radii') or [chrome['display_corner_radius']] * 4


def screen_rows(profile):
    """FROSTLINE_SCREENS (screen_geometry.h fl_screens): one row for each screen, all numbers in points"""
    rows = []
    for p in screens(profile):
        c, clock, size = p['chrome'], p['chrome']['clock'], p['chrome']['size_classes']
        rows.append('%d:' % p['id'] + ','.join('%g' % v for v in (
            *p['points'], UPRIGHT[p.get('upright', 'portrait')], c['status_bar_height'], c['status_bar_height_landscape'], *corners(c),
            *(c['island_exclusion_rect'] or (0, 0, 0, 0)), *clock['strip'], c['safe_area_portrait']['bottom'],
            *(v for k in CLOCK for v in clock[k]), clock['keeps_corner'], size['compact_width_to'], size['regular_height_from'])))
    return ';'.join(rows)


def main_points(profile):
    """[w, h] in points of the screen the phone's own answers are about (MobileGestalt, UIScreen.main): of two screens the first, also while
    the other is lit"""
    return list((screens(profile) or [profile['screen']])[0]['points'])


def framebuffer(profile):
    """[w, h] in points of what the phone draws into: its screen, or of two screens the larger side of either (screen_geometry.h)"""
    return [max(v) for v in zip(*(p['points'] for p in screens(profile)))] or list(profile['screen']['points'])


def postures(profile):
    """{'closed'|'half'|'open': {panel, hinge {status, angle}, regions}} of a phone with two screens: the screen that is lit, what the hinge
    says (UIHingeStatus and radians) and the scene regions an app is told of (host_scene.m CVSceneRegionsFromSpec). {} for every other device."""
    return profile['postures'] if screens(profile) else {}


def posture_line(profile, name, seq):
    """/frames/posture (screen_geometry.h fl_posture_parse): the posture NAME, as the runner writes it before the phone starts and
    `device posture` while it runs"""
    p = postures(profile)[name]
    return 'seq=%d posture=%s screen=%d hinge=%d,%.6g regions=%s\n' % (seq, name, p['panel'], p['hinge']['status'], p['hinge']['angle'], p['regions'])


def posture_words(profile):
    """FROSTLINE_POSTURES (uitest_hinge.h): posture_line of closed, half and open without its number, '|' between them"""
    return '|'.join(posture_line(profile, name, 0).strip().removeprefix('seq=0 ') for name in ('closed', 'half', 'open'))


def screens_problem(d):
    """what is wrong with the two screens of the profile D, None: nothing, or it has one"""
    both = screens(d)
    for n, p in enumerate(both):
        w = 'panels[%d]' % n
        pts, c = p.get('points'), p['chrome']
        if not (isinstance(p.get('id'), int) and isinstance(pts, list) and len(pts) == 2
                and all(isinstance(v, int) and not isinstance(v, bool) and 200 <= v <= 1400 for v in pts)):
            return w + '.points'
        if p.get('upright', 'portrait') not in UPRIGHT:
            return w + '.upright'
        if not all(isinstance(c.get(k), dict) and all(num(c[k].get(side)) and 0 <= c[k][side] <= 200 for side in ('top', 'left', 'bottom', 'right'))
                   for k in ('safe_area_portrait', 'safe_area_landscape')):
            return w + '.chrome.safe_area'
        for k in ('status_bar_height', 'status_bar_height_landscape'):
            if not (num(c.get(k)) and 0 <= c[k] <= 200):
                return w + '.chrome.' + k
        clock, size = c.get('clock') or {}, c.get('size_classes') or {}
        if not (isinstance(clock.get('keeps_corner'), bool) and all(isinstance(clock.get(k), list) and len(clock[k]) == 2 and all(num(v) and 0 <= v <= 300 for v in clock[k])
                                                                    for k in ('strip', *CLOCK))):
            return w + '.chrome.clock'
        if not all(num(size.get(k)) and 0 <= size[k] <= 1400 for k in ('compact_width_to', 'regular_height_from')):
            return w + '.chrome.size_classes'
        if not (isinstance(corners({'display_corner_radius': None, **c}), list) and len(corners({'display_corner_radius': None, **c})) == 4
                and all(num(v) and 0 <= v <= 200 for v in corners({'display_corner_radius': None, **c}))):
            return w + '.chrome.display_corner_radius'
        if c.get('island_exclusion_rect') is not None and not island(c, pts[0]):   # none: nothing of the housing lies in this screen
            return w + '.chrome.island_exclusion_rect'
    if both and (both[0]['id'] == both[1]['id'] or both[0]['points'] == both[1]['points']):
        return 'panels are not two screens'
    lit = [p for p in both if p['id'] == d['screen'].get('panel')]
    if both and not (lit and lit[0]['points'] == d['screen']['points'] and all(d['chrome'].get(k) == v for k, v in lit[0]['chrome'].items())):
        return 'screen is not the panel it names'
    ways = d.get('postures')
    for name in POSTURES if both else ():
        p = ways.get(name) if isinstance(ways, dict) else None
        hinge = (p or {}).get('hinge') or {}
        if not (isinstance(p, dict) and p.get('panel') in (both[0]['id'], both[1]['id']) and hinge.get('status') in (1, 2, 3)
                and num(hinge.get('angle')) and 0 <= hinge['angle'] <= 6.2832
                and isinstance(p.get('regions'), str) and re.fullmatch(REGIONS, p['regions']) and len(p['regions']) < 512):
            return 'postures.' + name
    if both and ways[d.get('posture') if d.get('posture') in POSTURES else 'open']['panel'] != d['screen']['panel']:
        return 'posture is not the screen it starts with'
    return None


def load(path):
    """the profile at PATH, checked; ValueError names the first problem"""
    d = json.loads(Path(path).read_text())
    if not isinstance(d, dict) or d.get('schema') != SCHEMA:
        raise ValueError('schema is not %d' % SCHEMA)
    if not isinstance(d.get('id'), str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]{1,40}', d['id']):
        raise ValueError('id')
    if idiom(d) not in ('phone', 'pad'):
        raise ValueError('idiom')
    pad = idiom(d) == 'pad'
    s, c, i = d.get('screen') or {}, d.get('chrome') or {}, d.get('identity') or {}
    pts = s.get('points')
    if not (isinstance(pts, list) and len(pts) == 2 and all(isinstance(v, int) and not isinstance(v, bool) for v in pts)
            and 200 <= pts[0] < pts[1] <= 1400):
        raise ValueError('screen.points')
    if s.get('scale') not in (2, 3):
        raise ValueError('screen.scale')
    sa = c.get('safe_area_portrait') or {}
    if not (num(sa.get('top')) and num(sa.get('bottom')) and 0 <= sa['top'] <= 200 and 0 <= sa['bottom'] <= 200):
        raise ValueError('chrome.safe_area_portrait')
    ir = c.get('island_exclusion_rect')
    if ir is None and (pad or screens(d)):   # no iPad has a sensor housing in its screen, and of two screens one may have none
        pass
    elif pad or not island(c, pts[0]):
        raise ValueError('chrome.island_exclusion_rect')
    for k in ('status_bar_height', 'display_corner_radius'):
        if not (num(c.get(k)) and 0 < c[k] <= 200 or screens(d) and c.get(k) == 0):
            raise ValueError('chrome.' + k)
    for k in ('simulator_device_name', 'model_identifier', 'product_class', 'marketing_name', 'model_number',
              'graphics_feature_set_class', 'graphics_feature_set_fallbacks'):
        if not (isinstance(i.get(k), str) and 0 < len(i[k]) <= 200 and '\n' not in i[k]):
            raise ValueError('identity.' + k)
    if not re.fullmatch(('iPad' if pad else 'iPhone') + r'[0-9]{1,3},[0-9]{1,3}', i['model_identifier']):
        raise ValueError('identity.model_identifier')
    for k in ('artwork_subtype', 'memory_class', 'main_screen_class', 'home_button_type'):
        if not (isinstance(i.get(k), int) and not isinstance(i.get(k), bool) and i[k] >= 0
                or k == 'main_screen_class' and screens(d) and k in i and i[k] is None):   # None: such a phone gives no answer
            raise ValueError('identity.' + k)
    for k in ('device_corner_radius', 'main_screen_pitch_at_scale_3'):
        if not (num(i.get(k)) and 0 < i[k] <= 1000):
            raise ValueError('identity.' + k)
    for k in ('dynamic_island', 'is_large_format_phone', 'has_thin_bezel'):
        if not isinstance(i.get(k), bool):
            raise ValueError('identity.' + k)
    if not isinstance(i.get('action_button', True), bool):
        raise ValueError('identity.action_button')
    if screens_problem(d):
        raise ValueError(screens_problem(d))
    if i['artwork_subtype'] != main_points(d)[1] * s['scale']:
        raise ValueError('identity.artwork_subtype is not the pixel height')
    if pad:
        k = d.get('capabilities') or {}
        if i['dynamic_island'] or not isinstance(k.get('artwork'), dict) or not isinstance(k.get('answers'), dict) or k['answers'].get('idiom') != 'pad':
            raise ValueError('capabilities')
    return d


def runtime_refusal(profile, runtime_root):
    """None when PROFILE can run on the runtime at RUNTIME_ROOT, else why not. Only requires_runtime.min_version gates
    (the iPhone Duo: 27.1; every canon kit ships an older runtime); an unreadable runtime version is refused too."""
    need = ((profile or {}).get('requires_runtime') or {}).get('min_version')
    if not need:
        return None
    try:
        have = plistlib.loads((Path(runtime_root) / 'System/Library/CoreServices/SystemVersion.plist').read_bytes())['ProductVersion']
        if tuple(map(int, have.split('.'))) >= tuple(map(int, need.split('.'))):
            return None
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        have = '(unknown)'
    return 'device type %s needs iOS %s or later; this runtime is iOS %s' % (profile['id'], need, have)


def env(profile):
    """the device environment every process of the device inherits (screen_geometry.h, status_bar.m, initialization.m)"""
    w, h = profile['screen']['points']
    sa = profile['chrome']['safe_area_portrait']
    e = {'FROSTLINE_SCREEN_PT': '%d,%d' % (w, h), 'FROSTLINE_SCREEN_SAFE': '%g,%g' % (sa['top'], sa['bottom'])}
    if idiom(profile) == 'pad':
        return {**e, 'FROSTLINE_SCREEN_IDIOM': 'pad'}
    if screens(profile):
        return {**e, 'FROSTLINE_SCREENS': screen_rows(profile)}
    if profile['chrome']['island_exclusion_rect']:
        e['FROSTLINE_SCREEN_ISLAND'] = ','.join('%g' % v for v in profile['chrome']['island_exclusion_rect'])
    return e


def capabilities(base, profile):
    """the device's capabilities record: BASE (the kit's iPhone 17 record, plistlib form) with the profile's per-size answers.
    Every key apps read that differs between the Mac probe's five sizes is set from the profile; MainScreenClass is removed
    (the simulator answers null for it; root ruling 2026-11-20); CompatibleDeviceFallback is kept only on the default profile
    (the simulator's ArtworkTraits answer leaves it out)."""
    caps = copy.deepcopy(base)
    c = caps.setdefault('capabilities', {})
    i, (w, h) = profile['identity'], main_points(profile)
    dims = dict(c.get('ScreenDimensionsCapability') or {})
    dims.update({'main-screen-width': w, 'main-screen-height': h, 'main-screen-class': i['main_screen_class']})
    if i['main_screen_class'] is None:
        del dims['main-screen-class']
    art = dict(c.get('ArtworkTraits') or {})
    art.update({'ArtworkDeviceProductDescription': i['marketing_name'], 'ArtworkDeviceSubType': i['artwork_subtype'],
                'DevicePerformanceMemoryClass': i['memory_class'], 'GraphicsFeatureSetClass': i['graphics_feature_set_class'],
                'GraphicsFeatureSetFallbacks': i['graphics_feature_set_fallbacks']})
    if not profile.get('default'):
        art.pop('CompatibleDeviceFallback', None)
    c.update({'ScreenDimensionsCapability': dims, 'ArtworkTraits': art,
              'DeviceCornerRadius': float(i['device_corner_radius']), 'DeviceSupportsDynamicIsland': i['dynamic_island'],
              'pearl-id': i['home_button_type'] == 2, 'touch-id': i['home_button_type'] != 2,   # 2 = no home button: Face ID
              'HomeButtonType': i['home_button_type'], 'IsLargeFormatPhone': i['is_large_format_phone'],
              'HasThinBezel': i['has_thin_bezel'], 'ModelNumber': i['model_number'], 'RegulatoryModelNumber': i['model_number'],
              'ThinningProductType': i['model_identifier'], 'modelIdentifier': i['model_identifier'],
              'marketing-name': i['marketing_name'], 'memoryClass': i['memory_class'], 'subtype': i['artwork_subtype'],
              'graphicsFeatureSetClass': i['graphics_feature_set_class'],
              'graphicsFeatureSetFallbacks': i['graphics_feature_set_fallbacks']})
    c.pop('MainScreenClass', None)
    if 'action_button' in i:   # Settings lists the button by this answer; a profile that says nothing keeps the kit's
        c['RingerButtonCapability'] = i['action_button']
    if idiom(profile) == 'pad':   # the rest of the record is the iPhone's: an iPad answers its own, and nothing the iPhone's alone has
        own = {'ScreenDimensionsCapability', 'ArtworkTraits', 'DeviceCornerRadius', 'DeviceSupportsDynamicIsland', 'HomeButtonType',
               'HasThinBezel', 'ModelNumber', 'RegulatoryModelNumber', 'ThinningProductType', 'modelIdentifier', 'marketing-name',
               'memoryClass', 'subtype', 'graphicsFeatureSetClass', 'graphicsFeatureSetFallbacks'}
        dims['main-screen-pitch'] = round(i['main_screen_pitch_at_scale_3'] / 3)   # the record states the 1x screen
        art.update(profile['capabilities']['artwork'])
        caps['capabilities'] = {**{k: v for k, v in c.items() if k in own}, **profile['capabilities']['answers']}
    return caps
