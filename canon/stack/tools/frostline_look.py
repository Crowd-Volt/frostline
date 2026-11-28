"""Screen labels, roles, frames, ref handling and presented-pixel verdicts."""
import hashlib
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
