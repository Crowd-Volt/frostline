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
_RESULT = [None, None]   # one slot, the call's own device: [(app_run, st_ino, st_mtime_ns, st_size), parsed result.json]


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
    return (w, h) if type(w) is int and type(h) is int and 200 <= w <= 2000 and 200 <= h <= 3000 else None   # not bool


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


def screens(profile: dict | None) -> list[tuple[int, int]]:
    """[(w, h), (w, h)]: both screens of a phone that is folded while its app runs (`device posture`), in points; [] for every other device.
    The rule is the runner's own (device_profile.py screens): a dual-panel profile that says the chrome of both panels."""
    panels = (profile or {}).get('panels') if (profile or {}).get('family') == 'dual-panel' else None
    if not isinstance(panels, list) or len(panels) != 2 or not all(isinstance(p, dict) and p.get('chrome') for p in panels):
        return []
    return [tuple(p['points']) for p in panels]


def profile_summary(profile, scale=None):
    """Compact device_type record written into session.json and reported by status/up/devices."""
    sc = profile.get('screen') or {}
    pts = list(sc.get('points') or DEFAULT_SCREEN)
    two = screens(profile)   # points: the screen the phone starts with; which of the two is lit, the core reads beside each picture
    return {
        'id': profile['id'],
        'name': profile.get('name') or profile['id'],
        'points': pts,
        'scale': int(scale) if scale else int(sc.get('scale') or DEFAULT_SCALE),
        'profile_sha256': profile.get('_sha256'),
        **({'screens': [list(size) for size in two]} if two else {}),
    }


def profile_for_size(w, h, devices=None):
    for p in load_profiles(devices):
        if tuple(p['screen']['points']) == (w, h):
            return p
    return None


def scale_for_size(w: int, h: int, devices: str | Path | None = None) -> int:
    """How many pixels a point has in a full picture (--scale native) of a screen of W x H points, upright or on its side: the device's
    own number, else the default device's."""
    p = profile_for_size(min(w, h), max(w, h), devices)
    return int(p['screen']['scale']) if p else DEFAULT_SCALE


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
        import frostline_runs as FRU  # frames/ is the guest's: no link, no FIFO, bounded
        raw = FRU.read_guest_file(Path(frames_dir) / 'display.present', _PRESENT_HDR.size)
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
    import frostline_runs as FRU
    try:   # parsed once per (inode, mtime, size): the runner rewrites it by atomic replace, so a settle poll re-parses it only then
        st = (path := Path(app_run) / 'result.json').lstat()   # lstat: a planted link is its own key, and read_guest_json refuses it
    except (OSError, TypeError):   # no app_run, or no record yet
        return None
    key = (str(app_run), st.st_ino, st.st_mtime_ns, st.st_size)
    if _RESULT[0] != key:
        _RESULT[:] = key, FRU.read_guest_json(path)   # device-rewritable: no link, no FIFO, bounded
    return _RESULT[1]


def read_run_device(s, devices=None, default=DEFAULT_SCREEN):
    """Resolve device type and screen geometry from a session/run dict.

    Priority for screen points (of a phone with two screens: which of them is lit, by display.present, comes before all):
      1. result.json (`device_profile.points`, else `screen_scale.framebuffer_px`)
      2. display.present header (`width, height`)
      3. session['device_type']['points']
      4. `devicetype.<id>` in session['variant']
      5. fallback `default` (402 x 874)
    """
    s = s if isinstance(s, dict) else {}
    variant = s.get('variant') or ''
    v_scale = _variant_scale(variant)
    res = _read_result_json(s.get('app_run') or None) or {}
    dp, sc, ident = (res[k] if isinstance(res.get(k), dict) else None for k in ('device_profile', 'screen_scale', 'device_identity'))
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
    two = screens(prof)
    if two and (lit := read_present_size(s.get('frames'))) in two:
        pts, source = lit, 'display.present'   # the screen that is lit now: the device says which, of the two sizes the profile names
    elif two and tuple(pts) not in two:
        pts, source = tuple(prof['screen']['points']), 'session.device_type'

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


def device_screens(s: dict, devices: Path | None = None) -> list[tuple[int, int]]:
    """screens() of the device that session S runs"""
    try:
        return screens(resolve_type(read_run_device(s, devices=devices)['id'], devices=devices))
    except ValueError:
        return []


def interface_for(s: dict, device: int, devices: Path | None = None) -> int:
    """The interface orientation (UIInterfaceOrientation) that goes with the phone held as DEVICE (UIDeviceOrientation 1 to 4): the same
    number, but a quarter turn on where the lit screen of a phone with two lies in it on its side (screen_geometry.h fl_interface_on)"""
    if not device_screens(s, devices=devices):
        return device
    kind = read_run_device(s, devices=devices)
    lit = [p for p in resolve_type(kind['id'], devices=devices)['panels'] if tuple(p['points']) == tuple(kind['points'])]
    return {1: 4, 2: 3, 3: 1, 4: 2}[device] if lit and lit[0].get('upright') == 'landscapeLeft' else device


def folded(s: dict, devices: Path | None = None) -> dict:
    """What `frostline status` says of a phone with two screens while it runs: how it is folded and the screen that is lit (device_type and
    screen of the answer: the session's record holds the screen it was started with). {} for every other device."""
    if not device_screens(s, devices=devices):
        return {}
    kind = read_run_device(s, devices=devices)
    kind.pop('source')
    (w, h), n = kind['points'], kind['scale']
    out = {'device_type': kind, 'screen': {'points': [w, h], 'pixels': [w * n, h * n], 'scale': n}}
    import frostline_runs as FRU  # frames/ is the guest's: no link, no FIFO, bounded
    said = re.match(rb'seq=\d+ posture=(closed|half|open) ', FRU.read_guest_file(Path(s.get('frames') or '/nonexistent') / 'posture', 1024))
    if said:
        out['posture'] = said[1].decode()
    return out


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
