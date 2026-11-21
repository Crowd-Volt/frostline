"""Fingerprints and fresh pins for an explicitly requested action acknowledgement."""
import hashlib
import json
import os
import re
from pathlib import Path
import tempfile

ACTIONS = frozenset(('tap', 'double-tap', 'tap-label', 'swipe', 'hold', 'pinch', 'multitouch', 'key', 'type', 'back'))
KEY = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}')
MAX_PINS = 6
LIKELY_PINS = 3


def digest(obj):
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def configured(argv):
    before = argv[:argv.index('--')] if '--' in argv else argv
    i = 0
    while i < len(before) and before[i].startswith('-'):
        opt = before[i].split('=', 1)[0]
        i += 2 if opt in ('--device', '-d', '--format', '--output') and '=' not in before[i] else 1
    return bool(i < len(before) and before[i] in ACTIONS and any(word.split('=', 1)[0] == '--surprise-key' for word in before[i + 1:]))


def point_masked(x, y, masks):
    return any(mx <= x < mx + mw and my <= y < my + mh for mx, my, mw, mh in masks)


def tree_digest(rows, masks):
    tree = []
    for row in rows:
        x, y = row['c']
        if not point_masked(x, y, masks):
            tree.append({key: value for key, value in row.items() if key not in ('base', 'ref', 'gen') and not key.startswith('_')})
    return digest(tree)


def pixels_digest(raw, width, height, masks):
    stride = width * 4
    if not raw or len(raw) != stride * height:
        return None
    view = memoryview(raw)
    h = hashlib.sha256()
    h.update(f'{width}x{height}:'.encode())
    for y in range(height):
        row = view[y * stride:(y + 1) * stride]
        x = 0
        for left, right in sorted((max(0, mx), min(width, mx + mw))
                                  for mx, my, mw, mh in masks if my <= y < my + mh and mx < width):
            if left > x:
                h.update(row[x * 4:left * 4])
            x = max(x, right)
        h.update(row[x * 4:])
    return h.hexdigest()


def observe(before, after, changes, config, screen, action, scope, pixels, *, full_after=None):
    from frostline_look import public_row

    masks, keep = config['masks'], config['keep']
    unfiltered = after if full_after is None else full_after
    if not before or not after or not unfiltered or not scope or (config['visual'] and not pixels):
        return None
    if not screen:
        return None
    changed = {r['ref'] for kind, rows in changes.items() if kind != 'disappeared' for r in rows}
    candidates = [r for r in after if r.get('hittable') is not False and not r.get('keyboard')]
    requested = []
    for target in keep:
        found = [r for r in candidates if (r.get('label') or r.get('desc') or '').casefold() == target.casefold()]
        if not found:
            return None
        requested.extend(found)
    likely = sorted((r for r in candidates if r['role'] != 'text'),
                    key=lambda r: (r['ref'] not in changed, r['c'][1], r['c'][0]))
    chosen = list({r['ref']: r for r in requested}.values())
    if len(chosen) > MAX_PINS:
        return None
    for row in likely:
        if len(chosen) >= LIKELY_PINS:
            break
        if row not in chosen:
            chosen.append(row)
    return {
        'scope': digest([scope, action, screen, config['visual'], masks]),
        'tree': tree_digest(unfiltered, masks),
        'pixels': pixels,
        'pins': [public_row(row) for row in chosen],
    }


def _action_disqualified(reply):
    effect = reply.get('effect')
    if isinstance(effect, dict) and effect:
        if (effect.get('covered') or effect.get('target_hittable') is False
                or effect.get('screen_may_be_stale') or effect.get('note')):
            return True
        if not (effect.get('screen_changed') or effect.get('tree_changed')):
            return True
    submit = reply.get('submit')
    if submit is False or (isinstance(submit, dict) and (
            submit.get('ok') is False or bool(submit.get('error')) or bool(submit.get('note')))):
        return True
    if reply.get('warning'):
        return True
    if isinstance(reply.get('check'), str) and reply['check'].startswith('unverified'):
        return True
    return False


def apply(project, key, visual, reply):
    evidence = reply.pop('_surprise', None)
    if (not project or not isinstance(evidence, dict) or reply.get('ok') is not True
            or not reply.get('settled') or not reply.get('gen') or 'expect' in reply or _action_disqualified(reply)):
        return reply
    scope = evidence.get('scope')
    tree, pixels = evidence.get('tree'), evidence.get('pixels')
    if not scope or not tree or (visual and not pixels):
        return reply
    state = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state')
    path = state / 'frostline' / 'surprise' / digest([project, key]) / 'baseline.json'
    expected = {'scope': scope, 'tree': tree, 'pixels': pixels if visual else None}
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        previous = json.loads(path.read_text()) if path.is_file() else {}
        if not isinstance(previous, dict):
            previous = {}
        matched = bool(previous) and all(previous.get(field) == value for field, value in expected.items())
        if previous and not matched:
            return reply   # a mismatch must never overwrite baseline.json
        count = int(previous.get('count', 0)) + 1 if matched else 1
        with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as output:
            tmp = Path(output.name)
            try:
                json.dump(dict(expected, count=count), output)
                output.flush()
                os.replace(tmp, path)
            finally:
                tmp.unlink(missing_ok=True)
    except (OSError, ValueError, TypeError):
        return reply
    if not matched:
        return reply
    out = {'ok': True, 'cmd': reply.get('cmd'), 'settled': True, 'settle_ms': reply.get('settle_ms'),
           **({'settle_wall_ms': reply['settle_wall_ms']} if 'settle_wall_ms' in reply else {}),
           **({'effect': reply['effect']} if 'effect' in reply else {}),
           **({'notes': reply['notes']} if 'notes' in reply else {}),
           'gen': reply['gen'], 'surprise': 'as expected', 'matches': count, 'rows': evidence.get('pins') or []}
    return out
