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
    rect = [] if idiom(profile) == 'pad' else profile['chrome']['island_exclusion_rect']
    return ','.join(['%d' % profile['identity']['artwork_subtype'], *('%g' % v for v in rect)])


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
    if pad:   # no iPad has a sensor housing in its screen
        if ir is not None:
            raise ValueError('chrome.island_exclusion_rect')
    elif not (isinstance(ir, list) and len(ir) == 4 and all(num(v) and v >= 0 for v in ir) and ir[2] > 0 and ir[3] > 0
            and ir[0] + ir[2] <= pts[0] and ir[1] + ir[3] <= 120):
        raise ValueError('chrome.island_exclusion_rect')
    for k in ('status_bar_height', 'display_corner_radius'):
        if not (num(c.get(k)) and 0 < c[k] <= 200):
            raise ValueError('chrome.' + k)
    for k in ('simulator_device_name', 'model_identifier', 'product_class', 'marketing_name', 'model_number',
              'graphics_feature_set_class', 'graphics_feature_set_fallbacks'):
        if not (isinstance(i.get(k), str) and 0 < len(i[k]) <= 200 and '\n' not in i[k]):
            raise ValueError('identity.' + k)
    if not re.fullmatch(('iPad' if pad else 'iPhone') + r'[0-9]{1,3},[0-9]{1,3}', i['model_identifier']):
        raise ValueError('identity.model_identifier')
    for k in ('artwork_subtype', 'memory_class', 'main_screen_class', 'home_button_type'):
        if not (isinstance(i.get(k), int) and not isinstance(i.get(k), bool) and i[k] >= 0):
            raise ValueError('identity.' + k)
    if i['artwork_subtype'] != pts[1] * s['scale']:
        raise ValueError('identity.artwork_subtype is not the pixel height')
    for k in ('device_corner_radius', 'main_screen_pitch_at_scale_3'):
        if not (num(i.get(k)) and 0 < i[k] <= 1000):
            raise ValueError('identity.' + k)
    for k in ('dynamic_island', 'is_large_format_phone', 'has_thin_bezel'):
        if not isinstance(i.get(k), bool):
            raise ValueError('identity.' + k)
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
    return {**e, 'FROSTLINE_SCREEN_ISLAND': ','.join('%g' % v for v in profile['chrome']['island_exclusion_rect'])}


def capabilities(base, profile):
    """the device's capabilities record: BASE (the kit's iPhone 17 record, plistlib form) with the profile's per-size answers.
    Every key apps read that differs between the Mac probe's five sizes is set from the profile; MainScreenClass is removed
    (the simulator answers null for it; root ruling 2026-11-20); CompatibleDeviceFallback is kept only on the default profile
    (the simulator's ArtworkTraits answer leaves it out)."""
    caps = copy.deepcopy(base)
    c = caps.setdefault('capabilities', {})
    i, (w, h) = profile['identity'], profile['screen']['points']
    dims = dict(c.get('ScreenDimensionsCapability') or {})
    dims.update({'main-screen-width': w, 'main-screen-height': h, 'main-screen-class': i['main_screen_class']})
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
    if idiom(profile) == 'pad':   # the rest of the record is the iPhone's: an iPad answers its own, and nothing the iPhone's alone has
        own = {'ScreenDimensionsCapability', 'ArtworkTraits', 'DeviceCornerRadius', 'DeviceSupportsDynamicIsland', 'HomeButtonType',
               'HasThinBezel', 'ModelNumber', 'RegulatoryModelNumber', 'ThinningProductType', 'modelIdentifier', 'marketing-name',
               'memoryClass', 'subtype', 'graphicsFeatureSetClass', 'graphicsFeatureSetFallbacks'}
        dims['main-screen-pitch'] = round(i['main_screen_pitch_at_scale_3'] / 3)   # the record states the 1x screen
        art.update(profile['capabilities']['artwork'])
        caps['capabilities'] = {**{k: v for k, v in c.items() if k in own}, **profile['capabilities']['answers']}
    return caps
