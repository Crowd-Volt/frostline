"""Screen labels, roles, frames, ref handling and presented-pixel verdicts."""
import argparse
import base64
import contextlib
import hashlib
import json
import math
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from frostline_commands.defaults import DEFAULT_LABEL_LIMIT as DEFAULT_LABEL_LIMIT

BYTES_PER_PX = 4
BAR_CLASSES = ('NavigationBar', 'TabBar', 'Toolbar', 'ToolBar', 'AlertController')
BAR_BUTTON_CLASSES = ('TabButton', 'ToolbarButton', 'BarButton', 'AlertAction')


def blank_pct(raw, w, h, skip_rows=0, step=3):
    """the share of the screen (in percent) that is the single most common colour, sampled every `step` pixels below the
    status bar. ~100 = a blank or one-colour screen; a normal screen of text on a background is 60 to 95."""
    if not raw or len(raw) < w * h * BYTES_PER_PX:
        return None, None
    counts = {}
    n = 0
    for y in range(skip_rows, h, step):
        row = y * w * BYTES_PER_PX
        for x in range(0, w, step):
            px = raw[row + x * BYTES_PER_PX: row + x * BYTES_PER_PX + 3]
            counts[px] = counts.get(px, 0) + 1
            n += 1
    if not n:
        return None, None
    px, top = max(counts.items(), key=lambda kv: kv[1])
    return round(100.0 * top / n, 1), '#%02x%02x%02x' % (px[0], px[1], px[2])


def changed_share(raw, last, w, h, skip_rows=0, step=2):
    """the share (0..1) of sampled pixels that differ from the last look's frame; None without a comparable last frame"""
    if not raw or not last or len(raw) != len(last):
        return None
    if raw == last:
        return 0.0
    diff = n = 0
    for y in range(skip_rows, h, step):
        a = y * w * BYTES_PER_PX
        ra, rb = raw[a:a + w * BYTES_PER_PX], last[a:a + w * BYTES_PER_PX]
        if ra == rb:
            n += len(range(0, w, step))
            continue
        for x in range(0, w, step):
            n += 1
            if ra[x * BYTES_PER_PX:x * BYTES_PER_PX + 3] != rb[x * BYTES_PER_PX:x * BYTES_PER_PX + 3]:
                diff += 1
    return round(diff / n, 4) if n else None


def content_hash(raw, w, skip_rows=0):
    """sha256 of the frame below the status bar (a clock tick does not count as a change)"""
    return hashlib.sha256(raw[skip_rows * w * BYTES_PER_PX:]).hexdigest() if raw else None


def hosted_owner(node):
    """Expose the view service's name without its routing identifiers."""
    process = node.get('process')
    return {'process': process} if node.get('synthetic') == 'hosted' and isinstance(process, str) and process else {}


def screen_nodes(nodes, limit=DEFAULT_LABEL_LIMIT, w=402, h=874, *, verbose=False):
    """Summarize the tree without making unlabelled or hidden nodes actionable."""
    rows, seen, hidden, sample = [], set(), {}, []
    control_rows, in_bar = set(), set()
    sample_limit = DEFAULT_LABEL_LIMIT if limit is None else limit
    for n in nodes:
        cls = n.get('cls') or ''
        bar = n.get('p') in in_bar or any(part in cls for part in BAR_CLASSES)
        if bar and n.get('i') is not None:
            in_bar.add(n['i'])
        control = any(part in cls for part in BAR_BUTTON_CLASSES) or bool(
            n.get('button') and (bar or n.get('synthetic') == 'system-alert'))
        name = n.get('label') or n.get('text') or n.get('id')
        center = n.get('c')
        reason = None
        if n.get('vis') is False:
            reason = 'occluded' if n.get('occluded') else 'not_visible'
        elif not name:
            reason = 'unlabelled'
        elif not center:
            reason = 'no_center'
        else:
            x, y = map(float, center[:2])
            if not (0 <= x <= w and 0 <= y <= h):
                reason = 'offscreen'
            else:
                key = (name, int(x), int(y))
                if control:
                    control_rows.add(key)
                if key in seen:
                    reason = 'duplicate'
        if reason:
            hidden[reason] = hidden.get(reason, 0) + 1
            if len(sample) < sample_limit:
                sample.append((n, reason))
            continue
        seen.add(key)
        f = n.get('f')
        label = '<secure field>' if n.get('secure') or n.get('isSecure') else str(name)[:120]
        row = {'label': label, 'x': round(x, 1), 'y': round(y, 1), 'button': bool(n.get('button')),
               'role': _role(n, name) or 'text'}
        if isinstance(n.get('id'), str) and not (n.get('secure') or n.get('isSecure')):
            row['id'] = n['id'][:120]
        if f and len(f) == 4 and all(v is not None for v in f):
            row['w'], row['h'] = round(float(f[2]), 1), round(float(f[3]), 1)
            row['frame'] = [round(float(v), 1) for v in f]
        if verbose:
            row.update(hosted_owner(n))
        rows.append((key, row))
    rows.sort(key=lambda pair: (round(pair[1]['y'] / 8.0), pair[1]['x']))
    selected = rows
    if limit is not None and len(rows) > limit:
        # Reserve space for controls in bars and alerts, then display the chosen rows in screen order.
        first = sorted(range(len(rows)), key=lambda index: rows[index][0] not in control_rows)[:limit]
        selected = [rows[index] for index in sorted(first)]
        hidden['over_limit'] = len(rows) - limit
    result = {'labels': [row for _, row in selected], 'labels_total': len(rows), 'nodes_total': len(nodes)}
    if hidden:
        result['nodes_hidden'] = hidden
    if not rows and sample:
        result['nodes'] = [dict({k: node[k] for k in ('i', 'p', 'cls', 'c', 'f', 'vis') if k in node}, reason=reason)
                           for node, reason in sample]
    return result


def verdict(blank, changed, n_labels):
    """one word for an agent that only wants to know whether to look closer"""
    if blank is not None and blank >= 99.5 and not n_labels:
        return 'blank'
    if changed is False:
        return 'unchanged'
    return 'ok'


def zoom_box(target, nodes, w, h):
    """Resolve a visible target and bound its crop before asking for a native render."""
    if not target or len(target) > 256:
        raise ValueError('zoom takes a label, accessibility id, or x,y,w,h in points')
    try:
        box = tuple(map(float, target.split(',')))
    except ValueError:
        box = ()
    if len(box) != 4:
        frames = {
            tuple(node['f']) for node in nodes
            if node.get('vis') is not False and node.get('f')
            and not (node.get('secure') or node.get('isSecure'))
            and target in (node.get('id'), node.get('label'), node.get('text'))
        }
        if len(frames) != 1:
            raise ValueError('zoom needs one visible match or an explicit region')
        box = frames.pop()
    if not all(type(v) in (float, int) and math.isfinite(v) for v in box):
        raise ValueError('zoom rectangle takes four finite numbers')
    x, y, width, height = box
    if width <= 0 or height <= 0 or x >= w or y >= h or x + width <= 0 or y + height <= 0:
        raise ValueError('zoom rectangle must overlap the screen and have positive size')
    left, top = max(0, math.floor(x - 4)), max(0, math.floor(y - 4))
    right, bottom = min(w, math.ceil(x + width + 4)), min(h, math.ceil(y + height + 4))
    if (right - left) * (bottom - top) * 9 > 150_000:
        raise ValueError('zoom crop is too large; choose a smaller region or use screenshot --native')
    return left, top, right - left, bottom - top


def crop_rgba(raw, w, h, box):
    x, y, width, height = box
    if len(raw) != w * h * 4 or x < 0 or y < 0 or x + width > w or y + height > h:
        raise ValueError('crop does not fit the frame')
    return b''.join(raw[(row * w + x) * 4:(row * w + x + width) * 4]
                    for row in range(y, y + height))


# ------------------------------------------------------------------------------------------------ rows and refs (agent-loop lane)
# `look --only buttons|fields|text|all`: the screen as short rows with dense `@eN~sG` refs (N = reading order, G = screen
# generation, agent-device ADR 0014 shape). Every mutating action expires the old ref frame before dispatch and returns the
# settled change (appeared, disappeared, moved) plus the interactive rows that follow under the next generation.
import re

REF_RE = re.compile(r'^@?e([1-9][0-9]{0,3})(?:~[sg]([1-9][0-9]{0,15}))?$')
ONLY_ROLES = {
    'buttons': ('button', 'tab', 'switch', 'link'),
    'fields': ('field',),
    'text': ('text',),
    'all': ('button', 'tab', 'switch', 'link', 'field', 'text'),
}
FIELD_CLASSES = ('TextField', 'TextView', 'SearchField', 'SecureText')
CONTROL_CLASSES = ('Button', 'Switch', 'Slider', 'Stepper', 'Segment', 'Toggle', 'Link', 'Control')
KB_CLASSES = ('UIKB', 'UIKeyboard', 'UIRemoteKeyboard', 'TUIPrediction', 'UIInputSetContainer', 'UIInputSetHost')
MIN_CONTROL_PX = 10.0
NEAR_PT = 160.0
MAX_ROWS = 200


def parse_ref(x):
    """parse `@e2~s4` or `@e2` (optional `@`, optional `~sG`/`~gG`) -> ('@e2', 4 | None), or None"""
    if not isinstance(x, str):
        return None
    m = REF_RE.match(x.strip())
    if not m:
        return None
    return ('@e%d' % int(m.group(1)), int(m.group(2)) if m.group(2) else None)


def is_ref(x):
    return parse_ref(x) is not None


def norm_ref(x):
    p = parse_ref(x)
    if not p:
        return x
    return ('%s~s%d' % p) if p[1] is not None else p[0]


def _role(n, name):
    cls = n.get('cls') or ''
    if n.get('noint') or n.get('disabled') or n.get('hit') is False:
        return 'text' if name and not (n.get('secure') or n.get('isSecure')) else None
    if n.get('field') or n.get('secure') or n.get('isSecure') or any(p in cls for p in FIELD_CLASSES):
        return 'field'
    if cls.endswith('Label') and not n.get('button'):
        return 'text' if name else None
    if 'Switch' in cls or 'Toggle' in cls:
        return 'switch'
    if ('Tab' in cls and ('Button' in cls or 'Item' in cls)) or n.get('role') == 'tab':
        return 'tab'
    if n.get('link'):
        return 'link'
    if n.get('button') or any(p in cls for p in BAR_BUTTON_CLASSES) or any(p in cls for p in CONTROL_CLASSES):
        return 'button'
    return 'text' if name else None


def _where(x, y, w, h):
    v = 'top' if y < h / 3.0 else 'bottom' if y > 2 * h / 3.0 else 'middle'
    hz = 'left' if x < w / 3.0 else 'right' if x > 2 * w / 3.0 else 'center'
    if v == 'middle':
        return 'center' if hz == 'center' else hz
    return v if hz == 'center' else '%s %s' % (v, hz)


def _in_keyboard(n, by_idx):
    """True only when the node or a UIKit ancestor carries a keyboard view class or explicit keyboard flag (never guessed by y)"""
    cur, depth = n, 0
    while cur is not None and depth < 32:
        if cur.get('keyboard'):
            return True
        cls = cur.get('cls') or ''
        if any(k in cls for k in KB_CLASSES):
            return True
        p = cur.get('p')
        if p is None or p < 0 or p == cur.get('i'):
            break
        cur = by_idx.get(p)
        depth += 1
    return False


def rows_of(nodes, w=402, h=874, gen=None, only='all'):
    """every row on the screen, in reading order, with dense `@eN` (or `@eN~sG`) refs. Includes unlabeled hittable controls
    with a description and passes through honest traits present in the tree (selected, checked, heading, value, placeholder, keyboard)."""
    by_idx = {n['i']: n for n in nodes if isinstance(n, dict) and n.get('i') is not None}
    cand, seen = [], set()
    for n in nodes:
        if n.get('vis') is False or not n.get('c'):
            continue
        name = n.get('label') or n.get('text') or n.get('id')
        role = _role(n, name)
        if role is None:
            continue
        x, y = float(n['c'][0]), float(n['c'][1])
        if not (0 <= x <= w and 0 <= y <= h):
            continue
        f = n.get('f')
        if not name and (not f or len(f) != 4 or any(v is None for v in f) or float(f[2]) < MIN_CONTROL_PX or float(f[3]) < MIN_CONTROL_PX
                         or (float(f[2]) > w * 0.9 and float(f[3]) > h * 0.5)):   # too small to tap, or a whole-screen container
            continue
        secure = bool(n.get('secure') or n.get('isSecure'))
        label = '<secure field>' if secure else (str(name)[:120] if name else None)
        key = (label, int(x), int(y))
        if key in seen:
            continue
        seen.add(key)
        row = {'label': label, 'role': role, 'c': [round(x, 1), round(y, 1)],
               'f': [round(float(v), 1) for v in f] if f and len(f) == 4 and all(v is not None for v in f) else None}
        if n.get('selected'):
            row['selected'] = True
        if 'checked' in n and n['checked'] is not None:
            row['checked'] = bool(n['checked'])
        if n.get('header') or n.get('heading'):
            row['heading'] = True
        val = n.get('value')
        if not secure and val not in (None, '') and str(val) != label:
            row['value'] = str(val)[:120]
        ph = n.get('placeholder')
        if not secure and ph not in (None, ''):
            row['placeholder'] = str(ph)[:120]
        if _in_keyboard(n, by_idx):
            row['keyboard'] = True
        cand.append(row)
    named = [r for r in cand if r['label']]
    keep = []
    for r in cand:
        if r['label'] is None and any(abs(o['c'][0] - r['c'][0]) <= 3 and abs(o['c'][1] - r['c'][1]) <= 3 for o in named):
            continue   # the unlabeled twin of a labelled control at the same centre
        keep.append(r)
    keep = [r for r in keep if r['role'] in ONLY_ROLES[only]]
    keep.sort(key=lambda r: (round(r['c'][1] / 8.0), r['c'][0]))
    out = []
    for idx, r in enumerate(keep[:MAX_ROWS], 1):
        base = '@e%d' % idx
        r['base'] = base
        r['ref'] = ('%s~s%d' % (base, gen)) if gen is not None else base
        if r['label'] is None:
            near = min((o for o in named if o is not r), default=None,
                       key=lambda o: (o['c'][0] - r['c'][0]) ** 2 + (o['c'][1] - r['c'][1]) ** 2)
            size = ('%gx%g, ' % (r['f'][2], r['f'][3])) if r['f'] else ''
            where = _where(r['c'][0], r['c'][1], w, h)
            near_txt = ''
            if near and ((near['c'][0] - r['c'][0]) ** 2 + (near['c'][1] - r['c'][1]) ** 2) ** 0.5 <= NEAR_PT:
                near_txt = ", near '%s'" % near['label'][:30]
            r['desc'] = 'unlabeled %s %s%s%s' % (r['role'], size, where, near_txt)
        out.append(r)
    return out


PUBLIC_TRAITS = ('desc', 'value', 'placeholder', 'selected', 'checked', 'heading', 'keyboard')


def public_row(r):
    """what an agent reads: ref, role, label (when named), tap centre, and any traits present in the tree"""
    row = {'ref': r['ref'], 'role': r['role']}
    if r.get('label') is not None:
        row['label'] = r['label']
    row['c'] = r['c']
    for k in PUBLIC_TRAITS:
        if k in r and r[k] is not None:
            row[k] = r[k]
    return row


def only_rows(rows, only):
    roles = ONLY_ROLES[only]
    return [public_row(r) for r in rows if r['role'] in roles]


def same_row(saved, now):
    """the row a ref meant is still where it was: same label and role, centre within 6 points"""
    return (saved.get('label') == now.get('label') and saved.get('role') == now.get('role')
            and abs(saved['c'][0] - now['c'][0]) <= 6 and abs(saved['c'][1] - now['c'][1]) <= 6)


def format_row(r) -> str:
    """one-line human form matching `@e2 [button] "Get Started"` shape"""
    text = ('"%s"' % r['label'][:40]) if r.get('label') else r.get('desc', '')
    tags = []
    if r.get('selected'):
        tags.append('selected')
    if 'checked' in r:
        tags.append('checked' if r['checked'] else 'unchecked')
    if r.get('heading'):
        tags.append('heading')
    if r.get('keyboard'):
        tags.append('keyboard')
    if r.get('value'):
        tags.append('val=%r' % r['value'][:24])
    if r.get('placeholder'):
        tags.append('placeholder=%r' % r['placeholder'][:24])
    suffix = ('  [' + ', '.join(tags) + ']') if tags else ''
    return '  %-8s %-9s %-42s %g,%g%s' % (r['ref'], '[%s]' % r['role'], text, r['c'][0], r['c'][1], suffix)


def settled_diff(before_nodes, after_nodes, w=402, h: int=874, gen: int | None=1, max_diff: int=20, max_removed: int=8, max_rows: int=20, only: str | None=None) -> tuple[dict[str, list[dict[str, Any]]], list[dict[str, Any]], list[dict[str, Any]], int]:
    """compare two trees for a settled action response: (changes, after_rows, interactive_rows, interactive_total).
    Costs no extra tree read. Non-keyboard rows are ranked ahead of keyboard keys so form controls stay visible."""
    before = rows_of(before_nodes or (), w, h, only=only or 'all')
    after = rows_of(after_nodes or (), w, h, gen=gen, only=only or 'all')

    def _sig(r: dict[str, Any]):
        return (r['role'], r.get('label') or r.get('desc') or '')

    buckets = {}
    for b in before:
        buckets.setdefault(_sig(b), []).append(b)
    appeared, moved, updated, matched_before = [], [], [], set()
    for a in after:
        pool = [b for b in buckets.get(_sig(a), ()) if id(b) not in matched_before]
        if not pool:
            appeared.append(a)
            continue
        best = min(pool, key=lambda b: (a['c'][0] - b['c'][0]) ** 2 + (a['c'][1] - b['c'][1]) ** 2)
        matched_before.add(id(best))
        if any(a.get(trait) != best.get(trait) for trait in PUBLIC_TRAITS):
            updated.append(public_row(a))
        if abs(a['c'][0] - best['c'][0]) > 8.0 or abs(a['c'][1] - best['c'][1]) > 8.0:
            item = {'ref': a['ref'], 'role': a['role'], 'from': best['c'], 'to': a['c']}
            if a.get('label') is not None:
                item['label'] = a['label']
            elif a.get('desc'):
                item['desc'] = a['desc']
            moved.append(item)
    disappeared = [b for b in before if id(b) not in matched_before]

    appeared.sort(key=lambda r: (bool(r.get('keyboard')), round(r['c'][1] / 8.0), r['c'][0]))
    disappeared.sort(key=lambda r: (bool(r.get('keyboard')), round(r['c'][1] / 8.0), r['c'][0]))

    def _gone(b: dict[str, Any]):
        item = {'role': b['role'], 'c': b['c']}
        if b.get('label') is not None:
            item['label'] = b['label']
        elif b.get('desc'):
            item['desc'] = b['desc']
        return item

    changes = {}
    if appeared:
        changes['appeared'] = [public_row(r) for r in appeared[:max_diff]]
    if disappeared:
        changes['disappeared'] = [_gone(r) for r in disappeared[:max_removed]]
    if moved:
        changes['moved'] = moved[:max_diff]
    if updated:
        changes['updated'] = updated[:max_diff]

    visible = after if only else [r for r in after if r['role'] != 'text']
    ranked = sorted(visible, key=lambda r: (bool(r.get('keyboard')), round(r['c'][1] / 8.0), r['c'][0]))
    return changes, after, [public_row(r) for r in ranked[:max_rows]], len(visible)


def observe(a: argparse.Namespace, host: SimpleNamespace) -> dict[str, Any]:
    """Read accessibility and available presented pixels. Zoom alone asks for a native render."""
    import frostline_lookdiff as LD

    limit = None if getattr(a, 'all_labels', False) else a.labels
    if limit is not None and limit < 0:
        raise host.Fail('usage', '--labels takes a nonnegative count')
    zoom, image = getattr(a, 'zoom', None), getattr(a, 'image', False)
    diff = getattr(a, 'diff', None)
    if sum(bool(v) for v in (zoom, image, diff)) > 1:
        raise host.Fail('usage', 'choose one of --image, --zoom and --diff')
    if getattr(a, 'save_baseline', None) or diff not in (None, 'last'):
        raise host.Fail('usage', 'named baselines use the installed frostline command')
    s = host.live_session(need_ready=False)
    # active-density r7: a text look reads the accessibility tree only. Pixels (one fresh render of the current tree) are
    # read when the caller asks for an image, a zoom, a diff or the broker's frame, or when the tree cannot describe the
    # screen (not ready, or fewer than two labels: a game, a canvas, a blank screen) or a system alert covers it, where the
    # image is the answer. A text look keeps no pixel history: --diff compares with the last look that read pixels.
    raw = None
    size = host.screen_size(s)
    orientation = host.scene_orientation(s)
    w, h = host.interface_size(orientation, size=size)
    out: dict[str, Any] = dict(host.url_routes(s), ok=True, state=s.get('state'), w=w, h=h, scale=1, native=False)
    with contextlib.suppress(OSError, ValueError, KeyError, TypeError):
        out['app_scale'] = (json.loads((Path(s['app_run']) / 'result.json').read_text()).get('screen_scale') or {}).get('app')
    if orientation != 1:
        out['orientation'] = orientation
    nodes = []
    only = getattr(a, 'only', None)
    if s.get('state') == 'ready' and (only or limit != 0 or zoom):
        try:
            if only:
                rows, gen, tree = host.screen_rows(s, return_tree=True, scope=only)
                out.update(gen=gen, rows=only_rows(rows, only), rows_total=len(rows))
            else:
                tree = host.get_tree(s, False)
            nodes = host.nodes_to_interface(orientation, tree.get('nodes', []), size=size) if orientation != 1 else tree.get('nodes', [])
            if not only and limit != 0:
                out.update(screen_nodes(nodes, limit, w, h, verbose=host.GFLAGS['verbose']))
                shown, total = len(out['labels']), out['labels_total']
                if shown < total:
                    out['labels_note'] = f"{shown} of {total} labels shown. Pass --all-labels to see all."
            if tree.get('system_alert'):
                out['system_alert'] = tree['system_alert']
        except host.Fail as error:
            out.update({'rows': [], 'rows_error': error.message} if only else
                       {'labels': [], 'labels_total': 0, 'labels_error': error.message})
    elif only or limit != 0:
        reason = f"session is {s.get('state')}: labels need a ready screen"
        out.update({'rows': [], 'rows_error': reason} if only else {'labels': [], 'labels_error': reason})

    current = None
    shown = out.get('labels_total', out.get('rows_total', 0))
    # --perception-wire only changes how the answer is handed back (the caller makes the picture); it never asks for pixels.
    # --broker-frame does ask: the installed frontend sends it for the looks it must compare or keep (--diff, --save-baseline)
    if (image or diff or zoom or getattr(a, 'inline_png', False) or getattr(a, 'broker_frame', False)
            or s.get('state') != 'ready' or not isinstance(shown, int) or shown < 2
            or out.get('system_alert')):
        raw = host.frame_bytes(s)
    if raw:
        out['sha256'] = hashlib.sha256(raw).hexdigest()
        out['content_sha256'] = content_hash(raw, size[0], host.STATUS_ROWS)
        out['blank_pct'], out['dominant_colour'] = blank_pct(raw, *size, host.STATUS_ROWS)
        raw, w, h = host.interface_frame(raw, orientation, size=size)
        out.update(w=w, h=h)
        stamp = None
        try:
            stamp = host.action_evidence_path(s).stat().st_mtime_ns
        except (OSError, KeyError):
            pass
        identity = f"{s.get('id')}:{s.get('generation', 0)}"
        current = (identity, w, h, stamp, raw)
    out['verdict'] = verdict(out.get('blank_pct'), None, out.get('labels_total', out.get('rows_total', 0)))
    if out['verdict'] == 'blank':
        out['next'] = 'frostline wait-stable --timeout 20, then frostline doctor --last if it stays blank'

    inline = getattr(a, 'inline_png', False)
    if zoom:
        if s.get('state') != 'ready':
            raise host.Fail('no-session', 'native observation needs a ready screen')
        try:
            box = zoom_box(zoom, nodes, w, h)
        except ValueError as error:
            raise host.Fail('usage', str(error)) from error
        pixels, nw, nh, _ = host.native_frame(s, scale=3)
        pixels, nw, nh = host.rotate_upright(pixels, nw, nh, orientation)
        if (nw, nh) != (3 * w, 3 * h):
            raise host.Fail('device-failed', 'native frame does not match the interface at 3x')
        rect = tuple(v * 3 for v in box)
        pixels, nw, nh = crop_rgba(pixels, nw, nh, rect), rect[2], rect[3]
        out.update(image_scale=3, image_bounds=dict(zip(('x', 'y', 'w', 'h'), box, strict=True)))
        out['png_b64'] = base64.b64encode(host.png_bytes(pixels, w=nw, h=nh)).decode()
    elif inline and raw:
        out['png_b64'] = base64.b64encode(host.png_bytes(raw, w=w, h=h)).decode()

    if getattr(a, 'broker_frame', False) or getattr(a, 'perception_wire', False):
        if current and getattr(a, 'remember_frame', False):
            out.update(_presented=base64.b64encode(current[4]).decode(), _look_session=current[0], _look_action=current[3])
        return out
    # The installed frontend keeps history as the caller. Direct CLI runs use their own state.
    history = host.STATE / 'look-perception.rgba'
    previous = LD.presented_history(history)
    png = LD.perceive(out, current, previous, picture=image, diff=bool(diff), auto=not (zoom or inline))
    if current:
        LD.presented_history(history, current)
    if own := out.pop('png_b64', None):
        out['image_b64'] = own
        if inline:
            out['png_b64'] = own
    elif png:
        out['image_b64'] = base64.b64encode(png).decode()
    return out
