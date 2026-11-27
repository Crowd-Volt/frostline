"""Device profile lookup and per-run screen geometry for Frostline CLI tools (device-sizes step 1).

Profiles live in stack/devices/<id>.json (canon/stack/devices in the repo; <kit>/stack/devices in an installed kit).
Each run records its screen size in result.json (`device_profile.points` and `screen_scale.framebuffer_px`), in the
display.present header, and in session.json (`device_type` and `devicetype.<id>` in `variant`). Older runs without any
of these fall back to the default iPhone 17 class screen (402 x 874 pt). Standard library only.
"""
import hashlib
import json
import re
import struct
from pathlib import Path

DEFAULT_ID = 'iphone-17'
DEFAULT_NAME = 'iPhone 17'
DEFAULT_SCREEN = (402, 874)
DEFAULT_SCALE = 3

_PRESENT_HDR = struct.Struct('<4sIQQQddIIII')
_PRESENT_MAGIC = b'FLPR'
_DEVICETYPE_RE = re.compile(r'(?:^|\+)devicetype\.([a-z0-9][a-z0-9-]{1,40})(?:$|\+)')
_SCREENSCALE_RE = re.compile(r'(?:^|\+)screenscale\.([123])(?:$|\+)')
_DIMS_RE = re.compile(r'^\s*(\d{3,4})\s*[xX×,]\s*(\d{3,4})\s*$')

_CACHE = {}   # (dir_str, sig) -> list[dict]


def devices_dir(devices=None):
    if devices is not None:
        return Path(devices)
    return Path(__file__).resolve().parents[1] / 'devices'


def _norm(text):
    return re.sub(r'[\s_-]+', ' ', str(text or '').strip().lower())


def _valid_pair(pair):
    if not (isinstance(pair, (list, tuple)) and len(pair) == 2):
        return None
    w, h = pair
    if isinstance(w, bool) or isinstance(h, bool) or not (isinstance(w, int) and isinstance(h, int)):
        return None
    if not (200 <= w <= 2000 and 200 <= h <= 3000):
        return None
    return (w, h)


def load_profiles(devices=None):
    """All valid device profiles from stack/devices/*.json, sorted by width then id."""
    d = devices_dir(devices)
    if not d.is_dir():
        return []
    paths = sorted(d.glob('*.json'))
    try:
        sig = tuple((p.name, p.stat().st_mtime_ns, p.stat().st_size) for p in paths)
    except OSError:
        sig = None
    key = (str(d), sig)
    if sig is not None and key in _CACHE:
        return _CACHE[key]
    out = []
    for p in paths:
        try:
            raw = p.read_bytes()
            obj = json.loads(raw)
        except (OSError, ValueError):
            continue
        if not isinstance(obj, dict) or not isinstance(obj.get('id'), str):
            continue
        pts = _valid_pair((obj.get('screen') or {}).get('points'))
        if not pts:
            continue
        entry = dict(obj)
        entry['_path'] = str(p)
        entry['_sha256'] = hashlib.sha256(raw).hexdigest()
        out.append(entry)
    out.sort(key=lambda x: (x['screen']['points'][0], x['screen']['points'][1], x['id']))
    if sig is not None:
        if len(_CACHE) > 16:
            _CACHE.clear()
        _CACHE[key] = out
    return out


def list_types(devices=None):
    """Public summary rows for `frostline devices types`."""
    rows = []
    for d in load_profiles(devices):
        sc = d.get('screen') or {}
        ch = d.get('chrome') or {}
        ident = d.get('identity') or {}
        covers = [c['model'] for c in d.get('covers') or [] if isinstance(c, dict) and c.get('model')]
        rows.append({
            'id': d['id'],
            'name': d.get('name') or d['id'],
            'default': bool(d.get('default')),
            'family': d.get('family'),
            'points': list(sc.get('points') or DEFAULT_SCREEN),
            'pixels': list(sc.get('pixels') or [DEFAULT_SCREEN[0] * DEFAULT_SCALE, DEFAULT_SCREEN[1] * DEFAULT_SCALE]),
            'scale': int(sc.get('scale') or DEFAULT_SCALE),
            'ppi': sc.get('ppi'),
            'diagonal_in': sc.get('diagonal_in'),
            'covers': covers,
            'model_identifier': ident.get('model_identifier'),
            'safe_area_portrait': ch.get('safe_area_portrait'),
            'status_bar_height': ch.get('status_bar_height'),
            'display_corner_radius': ch.get('display_corner_radius'),
            'requires_runtime': (d.get('requires_runtime') or {}).get('min_version'),   # iPhone Duo: 27.1
            'posture': d.get('posture'),
            'unmeasured': d.get('unmeasured', []),   # inferred placeholders: a layout made against them is provisional
            'profile_sha256': d.get('_sha256'),
        })
    return rows


def resolve_type(spec, devices=None):
    """Resolve an id (`iphone-16`), a model name (`iPhone 16 Pro`), or `WxH` (`393x852` / `1179x2556`) to its profile."""
    if not isinstance(spec, str) or not spec.strip():
        raise ValueError(_unknown_msg(spec, devices))
    profiles = load_profiles(devices)
    raw = spec.strip()
    norm = _norm(raw)
    # 1. Exact id match (case-insensitive, _ treated like -)
    slug = re.sub(r'[_\s]+', '-', raw.lower())
    for p in profiles:
        if p['id'].lower() == slug or p['id'].lower() == raw.lower():
            return p
    # 2. Model name match (profile name or any entry in covers)
    for p in profiles:
        names = [p.get('name') or '', (p.get('identity') or {}).get('simulator_device_name') or '']
        names += [c.get('model') or '' for c in p.get('covers') or [] if isinstance(c, dict)]
        if any(n and _norm(n) == norm for n in names):
            return p
    # 3. Dimensions match: WxH in points (or pixels)
    m = _DIMS_RE.match(raw)
    if m:
        w, h = int(m.group(1)), int(m.group(2))
        for p in profiles:
            pts = tuple(p['screen']['points'])
            pxs = tuple(p['screen'].get('pixels') or ())
            if (w, h) == pts or (w, h) == pxs:
                return p
    raise ValueError(_unknown_msg(spec, devices, profiles))


def _unknown_msg(spec, devices=None, profiles=None):
    profiles = load_profiles(devices) if profiles is None else profiles
    known = ', '.join('%s (%dx%d)' % (p['id'], p['screen']['points'][0], p['screen']['points'][1]) for p in profiles)
    return 'unknown device type %r (known: %s)' % (spec, known or 'none')


def profile_summary(profile, scale=None):
    """Compact device_type record written into session.json and reported by status/up/devices."""
    sc = profile.get('screen') or {}
    pts = list(sc.get('points') or DEFAULT_SCREEN)
    return {
        'id': profile['id'],
        'name': profile.get('name') or profile['id'],
        'points': pts,
        'scale': int(scale) if scale else int(sc.get('scale') or DEFAULT_SCALE),
        'profile_sha256': profile.get('_sha256'),
    }


def profile_for_size(w, h, devices=None):
    for p in load_profiles(devices):
        if tuple(p['screen']['points']) == (w, h):
            return p
    return None


def size_for_bytes(nbytes, devices=None):
    """If NBYTES equals W * H * 4 for a known device profile, return (W, H); else None."""
    if not isinstance(nbytes, int) or nbytes <= 0 or nbytes % 4 != 0:
        return None
    for p in load_profiles(devices):
        w, h = p['screen']['points']
        if w * h * 4 == nbytes:
            return (w, h)
    return None


def size_for_body_bytes(nbytes, status_rows=100, devices=None):
    """If NBYTES equals (H - status_rows) * W * 4 for a known profile, return (W, H); else None."""
    if not isinstance(nbytes, int) or nbytes <= 0 or nbytes % 4 != 0:
        return None
    for p in load_profiles(devices):
        w, h = p['screen']['points']
        if (h - status_rows) * w * 4 == nbytes:
            return (w, h)
    return None


def read_present_size(frames_dir):
    """Read (width, height) from FRAMES/display.present, or None if unavailable."""
    if not frames_dir:
        return None
    try:
        with open(Path(frames_dir) / 'display.present', 'rb') as f:
            raw = f.read(_PRESENT_HDR.size)
        if len(raw) != _PRESENT_HDR.size:
            return None
        h = _PRESENT_HDR.unpack(raw)
        if h[0] != _PRESENT_MAGIC or h[1] != 1:
            return None
        return _valid_pair((h[7], h[8]))
    except (OSError, struct.error):
        return None


def _variant_device_id(variant):
    m = _DEVICETYPE_RE.search(variant or '')
    return m.group(1) if m else None


def _variant_scale(variant):
    m = _SCREENSCALE_RE.search(variant or '')
    return int(m.group(1)) if m else None


def _read_result_json(app_run):
    if not app_run:
        return None
    try:
        obj = json.loads((Path(app_run) / 'result.json').read_text())
        return obj if isinstance(obj, dict) else None
    except (OSError, ValueError):
        return None


def read_run_device(s, devices=None, default=DEFAULT_SCREEN):
    """Resolve device type and screen geometry from a session/run dict.

    Priority for screen points:
      1. result.json (`device_profile.points`, else `screen_scale.framebuffer_px`)
      2. display.present header (`width, height`)
      3. session['device_type']['points']
      4. `devicetype.<id>` in session['variant']
      5. fallback `default` (402 x 874)
    """
    s = s if isinstance(s, dict) else {}
    variant = s.get('variant') or ''
    v_scale = _variant_scale(variant)
    res = _read_result_json(s.get('app_run'))
    dp = (res or {}).get('device_profile') if isinstance((res or {}).get('device_profile'), dict) else None
    sc = (res or {}).get('screen_scale') if isinstance((res or {}).get('screen_scale'), dict) else None
    ident = (res or {}).get('device_identity') if isinstance((res or {}).get('device_identity'), dict) else None
    dt = s.get('device_type') if isinstance(s.get('device_type'), dict) else None

    pts = None
    source = 'default'
    if dp:
        pts = _valid_pair(dp.get('points'))
        if pts:
            source = 'result.device_profile'
    if not pts and sc:
        pts = _valid_pair(sc.get('framebuffer_px'))
        if pts:
            source = 'result.screen_scale'
    if not pts:
        pts = read_present_size(s.get('frames'))
        if pts:
            source = 'display.present'
    if not pts and dt:
        pts = _valid_pair(dt.get('points'))
        if pts:
            source = 'session.device_type'
    v_id = _variant_device_id(variant)
    v_prof = None
    if v_id:
        try:
            v_prof = resolve_type(v_id, devices=devices)
        except ValueError:
            v_prof = None
    if not pts and v_prof:
        pts = tuple(v_prof['screen']['points'])
        source = 'variant'
    if not pts:
        pts = tuple(default)

    prof = None
    for cand in ((dp or {}).get('id'), (dt or {}).get('id'), v_id):
        if cand:
            try:
                prof = resolve_type(cand, devices=devices)
                break
            except ValueError:
                pass
    if prof is None:
        prof = profile_for_size(pts[0], pts[1], devices=devices)

    app_scale = sc.get('app') if sc and isinstance(sc.get('app'), int) and sc['app'] in (1, 2, 3) else None
    scale = app_scale or (dt or {}).get('scale') or v_scale or ((prof or {}).get('screen') or {}).get('scale') or DEFAULT_SCALE
    dev_id = (dp or {}).get('id') or (dt or {}).get('id') or (prof['id'] if prof else (v_id or DEFAULT_ID))
    dev_name = ((dp or {}).get('name') or (ident or {}).get('name') or (dt or {}).get('name')
                or (prof['name'] if prof else DEFAULT_NAME))
    sha = (dp or {}).get('sha256') or (dt or {}).get('profile_sha256') or (prof['_sha256'] if prof else None)
    return {
        'id': dev_id,
        'name': dev_name,
        'points': [pts[0], pts[1]],
        'scale': int(scale),
        'profile_sha256': sha,
        'source': source,
    }


def screen_size(s=None, raw=None, devices=None, default=DEFAULT_SCREEN):
    """Return (w, h) in display points for session S and/or raw RGBA bytes RAW."""
    if isinstance(s, dict) and s:
        info = read_run_device(s, devices=devices, default=default)
        if info['source'] != 'default':
            return tuple(info['points'])
    if raw is not None:
        inferred = size_for_bytes(len(raw), devices=devices)
        if inferred:
            return inferred
    return tuple(default)
