"""frostline_lookdiff.py (agent-loop lane): what changed between two looks, as text, and baselines that report and never fail.

    frostline look --diff last                  what changed since your last look (this account, this device)
    frostline look --diff baseline:NAME         ... since the baseline NAME
    frostline look --save-baseline NAME         keep this look (a 1x PNG and its labels) as .frostline/baselines/NAME.png / .json

The answer is a `diff` object: labels added, removed and moved (the status bar is left out: its clock always differs), the screen
regions that changed as boxes with the share of the box that differs, and one sentence. It reports; it never fails a run: a
baseline that is missing, from another screen size, or from another kit is said so in the answer, with ok: true.
Pixels are compared only when both looks are 1x, the same size and the same kit; labels are compared whenever both exist.

Runs as the caller (the installed `frostline` is the client, which reads and writes your folders). Baselines live in the
project's .frostline/baselines/ (they travel with the repository: look before you commit one, a look can show account data),
or ~/.frostline/baselines/ outside a project. The last look is kept under ~/.local/state/frostline/looks/.
"""
import base64
import json
import os
import re
import stat
import struct
import tempfile
import time
import zlib
from collections import Counter
from pathlib import Path
from typing import Any

MASKS = {'status-bar': (0, 0, 402, 59), 'home-indicator': (0, 840, 402, 34)}   # points, 402 x 874; a caller masks by name or by x,y,w,h
CELL = 16                  # points: the grid regions are found on
STEP = 2                   # every second pixel is compared
MAX_REGIONS = 8
MAX_LABELS_SHOWN = 40
MOVED_POINTS = 4.0
MAX_PNG_BYTES = 8 << 20
MAX_PIXELS = 4_500_000      # a phone at 3x is 3.2 million; a picture above this is refused, not decoded
NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$')
BASELINE_DIR = ('.frostline', 'baselines')


class PngTooBig(ValueError):
    pass


class DiffError(Exception):
    def __init__(self, kind, message, **extra):
        super().__init__(message)
        self.kind, self.message, self.extra = kind, message, extra


# ------------------------------------------------------------------------------------------------ PNG (our own writer's kind)

def decode_png(data):
    """(w, h, RGBA bytes) of an 8-bit RGB or RGBA PNG, else None. Frostline writes these; a picture from elsewhere may not decode."""
    if not data or data[:8] != b'\x89PNG\r\n\x1a\n' or len(data) > MAX_PNG_BYTES:
        return None
    pos, idat, head = 8, [], None
    try:
        while pos + 8 <= len(data):
            n, kind = struct.unpack('>I4s', data[pos:pos + 8])
            body = data[pos + 8:pos + 8 + n]
            pos += 12 + n
            if kind == b'IHDR':
                head = struct.unpack('>IIBBBBB', body)
            elif kind == b'IDAT':
                idat.append(body)
            elif kind == b'IEND':
                break
        if not head:
            return None
        w, h, depth, ctype, _, _, interlace = head
        if w * h > MAX_PIXELS:
            raise PngTooBig('a picture of %d x %d (%d pixels) is above the %d pixels compared' % (w, h, w * h, MAX_PIXELS))
        if depth != 8 or ctype not in (2, 6) or interlace or not 0 < w <= 4096 or not 0 < h <= 8192:
            return None
        bpp = 3 if ctype == 2 else 4
        want = h * (w * bpp + 1)
        d = zlib.decompressobj()
        raw = d.decompress(b''.join(idat), want + 1)   # a bound, not a starting size: more than the header says is a bomb
        if len(raw) != want or d.unconsumed_tail:
            return None
        stride = w * bpp
        out = bytearray(w * h * 4)
        prev = bytearray(stride)
        for y in range(h):
            f = raw[y * (stride + 1)]
            line = bytearray(raw[y * (stride + 1) + 1:(y + 1) * (stride + 1)])
            if f == 1:
                for i in range(bpp, stride):
                    line[i] = (line[i] + line[i - bpp]) & 255
            elif f == 2:
                for i in range(stride):
                    line[i] = (line[i] + prev[i]) & 255
            elif f == 3:
                for i in range(stride):
                    left = line[i - bpp] if i >= bpp else 0
                    line[i] = (line[i] + ((left + prev[i]) >> 1)) & 255
            elif f == 4:
                for i in range(stride):
                    a = line[i - bpp] if i >= bpp else 0
                    b, c = prev[i], (prev[i - bpp] if i >= bpp else 0)
                    pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                    line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
            elif f != 0:
                return None
            prev = line
            if bpp == 4:
                out[y * w * 4:(y + 1) * w * 4] = line
            else:
                row = out[y * w * 4:(y + 1) * w * 4]
                row[0::4], row[1::4], row[2::4], row[3::4] = line[0::3], line[1::3], line[2::3], b'\xff' * w
                out[y * w * 4:(y + 1) * w * 4] = row
        return w, h, bytes(out)
    except PngTooBig:
        raise
    except (zlib.error, struct.error, IndexError, ValueError, MemoryError):
        return None


# ------------------------------------------------------------------------------------------------ the comparison

def parse_masks(items, size=None):
    """the rectangles (x, y, w, h in points) a caller left out of the comparison: a name (status-bar, home-indicator) or x,y,w,h.
    Nothing is masked unless asked: a title in the top rows is part of the screen."""
    named = MASKS
    if size and len(size) == 2 and size[0] > 0 and size[1] > 0:
        sw, sh = int(size[0]), int(size[1])
        named = {'status-bar': (0, 0, sw, 59), 'home-indicator': (0, max(0, sh - 34), sw, 34)}
    out = []
    for item in items or []:
        for part in str(item).split(';'):
            part = part.strip()
            if not part:
                continue
            if part in named:
                out.append((part, named[part]))
                continue
            try:
                x, y, w, h = [int(v) for v in part.split(',')]
                if min(x, y) < 0 or min(w, h) <= 0:
                    raise ValueError
            except ValueError:
                raise DiffError('usage', '--mask takes %s or x,y,w,h in points (got %r)' % (', '.join(named), part), next='frostline help look') from None
            out.append((part, (x, y, w, h)))
    return out


def _masked(x, y, masks):
    return any(mx <= x < mx + mw and my <= y < my + mh for _, (mx, my, mw, mh) in masks)


def diff_labels(old, new, masks=()):
    """{added, removed, moved, unchanged} between two label lists [{label, x, y}]; labels whose centre is in a mask are left out"""
    old = [r for r in old or [] if not _masked(r.get('x', 0), r.get('y', 0), masks)]
    new = [r for r in new or [] if not _masked(r.get('x', 0), r.get('y', 0), masks)]
    a, b = Counter(r['label'] for r in old), Counter(r['label'] for r in new)
    added, removed = b - a, a - b
    moved = []
    for name in sorted(set(a) & set(b)):
        if a[name] == 1 and b[name] == 1:
            o = next(r for r in old if r['label'] == name)
            n = next(r for r in new if r['label'] == name)
            if abs(o['x'] - n['x']) > MOVED_POINTS or abs(o['y'] - n['y']) > MOVED_POINTS:
                moved.append({'label': name, 'from': [o['x'], o['y']], 'to': [n['x'], n['y']]})
    same = sum((a & b).values()) - len(moved)
    def show(counts):   # a label that appears 13 times is listed once, as "Forward x13"
        return ['%s x%d' % (k, n) if n > 1 else k for k, n in sorted(counts.items())]
    return {'added': show(added), 'removed': show(removed), 'moved': moved, 'unchanged': same}


def diff_regions(old, new, w, h, masks=(), *, bounds=False):
    """{changed_pct, regions: [{x, y, w, h, pct}]}: the parts of the whole picture that differ (RGBA bytes, same size), except the
    masks. Every STEP-th pixel in both directions is compared. Regions are 4-connected blocks of CELL x CELL points that hold a
    different pixel; pct is the share of that box's compared pixels that differ."""
    cols, rows = (w + CELL - 1) // CELL, (h + CELL - 1) // CELL
    hits = [[0] * cols for _ in range(rows)]
    samples = [[0] * cols for _ in range(rows)]
    total = differing = 0
    step = 1 if bounds else STEP
    left, top, right, bottom = w, h, -1, -1
    for y in range(0, h, step):
        a = y * w * 4
        ra, rb = old[a:a + w * 4], new[a:a + w * 4]
        cy = y // CELL
        row_masks = [m for m in masks if m[1][1] <= y < m[1][1] + m[1][3]]
        if ra == rb and not row_masks:
            for x in range(0, w, step):
                samples[cy][x // CELL] += 1
            total += len(range(0, w, step))
            continue
        for x in range(0, w, step):
            if row_masks and _masked(x, y, row_masks):
                continue
            i = x * 4
            total += 1
            samples[cy][x // CELL] += 1
            if ra[i:i + 3] != rb[i:i + 3]:
                differing += 1
                hits[cy][x // CELL] += 1
                if bounds:
                    left, top, right, bottom = min(left, x), min(top, y), max(right, x), max(bottom, y)
    seen = set()
    regions = []
    for r in range(rows):
        for c in range(cols):
            if not hits[r][c] or (r, c) in seen:
                continue
            stack, cells = [(r, c)], []
            seen.add((r, c))
            while stack:
                cr, cc = stack.pop()
                cells.append((cr, cc))
                for nr, nc in ((cr + 1, cc), (cr - 1, cc), (cr, cc + 1), (cr, cc - 1)):
                    if 0 <= nr < rows and 0 <= nc < cols and hits[nr][nc] and (nr, nc) not in seen:
                        seen.add((nr, nc))
                        stack.append((nr, nc))
            r0, r1 = min(x[0] for x in cells), max(x[0] for x in cells)
            c0, c1 = min(x[1] for x in cells), max(x[1] for x in cells)
            hit = sum(hits[x][y] for x, y in cells)
            area = sum(samples[x][y] for x in range(r0, r1 + 1) for y in range(c0, c1 + 1)) or 1
            regions.append({'x': c0 * CELL, 'y': r0 * CELL, 'w': min(w, (c1 + 1) * CELL) - c0 * CELL,
                            'h': min(h, (r1 + 1) * CELL) - r0 * CELL, 'pct': round(100.0 * hit / area, 1), '_hit': hit})
    regions.sort(key=lambda g: -g['_hit'])
    for g in regions:
        g.pop('_hit')
    out = {'changed_pct': round(100.0 * differing / total, 2) if total else 0.0, 'regions': regions[:MAX_REGIONS]}
    if bounds and differing:
        out['bounds'] = {'x': left, 'y': top, 'w': right - left + 1, 'h': bottom - top + 1}
    if len(regions) > MAX_REGIONS:
        out['regions_more'] = len(regions) - MAX_REGIONS
    return out


MAX_PRESENTED_PIXELS = 402 * 874


def take_presented(result):
    """Consume the private controller frame and validate its dimensions before using it."""
    encoded = result.pop('_presented', None)
    session = result.pop('_look_session', None)
    action = result.pop('_look_action', None)
    w, h = result.get('w'), result.get('h')
    if (not isinstance(encoded, str) or not isinstance(session, str) or type(w) is not int or type(h) is not int
            or not 0 < w * h <= MAX_PRESENTED_PIXELS or len(encoded) > 4 * ((MAX_PRESENTED_PIXELS * 4 + 2) // 3)):
        return None
    try:
        raw = base64.b64decode(encoded, validate=True)
    except ValueError:
        return None
    return (session, w, h, action, raw) if len(raw) == w * h * 4 else None


def perceive(result, current, previous, *, picture=False, diff=False, after_action=False, masks=(), auto=True, allow_image=True):
    """Add the verdict and select one image from a presented frame and its previous observation."""
    import frostline_look as LK
    import frostline_record as REC

    ready = result.get('state') == 'ready'
    labels = result.get('labels_total', result.get('rows_total'))
    shown = labels if isinstance(labels, int) else 0
    if not current:
        if diff:
            result['diff'] = {'comparable': False, 'sentence': 'No presented frame is available'}
        return None
    _, w, h, action, raw = current
    before = previous[-1] if previous and previous[:3] == current[:3] else None
    changed = LK.content_hash(raw, w, 59 if h > w else 0) != LK.content_hash(before, w, 59 if h > w else 0) if before else None
    result['changed_vs_last'] = changed
    if before is not None:
        result['changed_share'] = LK.changed_share(raw, before, w, h, 59 if h > w else 0) if changed else 0.0
    result['verdict'] = LK.verdict(result.get('blank_pct'), changed, shown)
    observed_action = previous and previous[:3] == current[:3] and action and action != previous[3]
    reason = ('system-alert' if result.get('system_alert') else
              'blank' if result['verdict'] == 'blank' else
              'unchanged-after-action' if ((changed is False and (after_action or observed_action))
                                          or (changed is None and after_action == 'unchanged')) else
              'sparse-tree' if ready and labels is not None and shown < 2 else None)
    if diff:
        if before is None:
            result['diff'] = {'comparable': False, 'sentence': 'No earlier look to compare with'}
        else:
            delta = diff_regions(before, raw, w, h, masks, bounds=True)
            box = delta.get('bounds')
            result['diff'] = dict(delta, comparable=True, sentence='Visible change' if box else 'No visible change')
            if box:
                rect = tuple(box[k] for k in ('x', 'y', 'w', 'h'))
                return REC.png(LK.crop_rgba(raw, w, h, rect), rect[2], rect[3], 1) if allow_image else None
        return None
    if reason and auto and not picture:
        result['image_reason'] = reason
    return REC.png(raw, w, h, 1) if allow_image and (picture or (reason and auto)) else None


def presented_history(path, current=None):
    """Read or replace a single bounded caller-local frame in one atomic file."""
    if current is None:
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, 'rb') as source:
                if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                    return None
                session, w, h, action = json.loads(source.readline(1024))
                if type(w) is int and type(h) is int and 0 < w * h <= MAX_PRESENTED_PIXELS:
                    raw = source.read(w * h * 4 + 1)
                    if len(raw) == w * h * 4:
                        return session, w, h, action, raw
        except (OSError, ValueError, TypeError):
            pass
        return None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as staged:
            temporary = Path(staged.name)
            try:
                staged.write(json.dumps(current[:4]).encode() + b'\n' + current[4])
                staged.close()
                temporary.replace(path)
            finally:
                temporary.unlink(missing_ok=True)
    except OSError:
        pass


def sentence(diff):
    """one line: 'labels: 2 added, 1 removed, 1 moved; 3 regions changed (8.4% of the screen), the largest 402x120 at 0,420'"""
    lab = diff.get('labels') or {}
    def count(k):
        if k == 'moved':
            return len(lab[k])
        return sum(int(x.rsplit(' x', 1)[1]) if re.search(r' x\d+$', x) else 1 for x in lab[k]) + lab.get(k + '_more', 0)
    parts = ['%d %s' % (count(k), k) for k in ('added', 'removed', 'moved') if lab.get(k)]
    text = 'labels: ' + ', '.join(parts) if parts else 'no label changed'
    if diff.get('regions') is not None:
        n = len(diff['regions']) + diff.get('regions_more', 0)
        if n:
            g = diff['regions'][0]
            text += '; %d region%s changed (%s%% of the screen), the largest %dx%d at %d,%d' % (n, '' if n == 1 else 's', diff['changed_pct'], g['w'], g['h'], g['x'], g['y'])
        else:
            text += '; no sampled pixel changed'
    elif diff.get('pixels_skipped'):
        text += '; pixels not compared (%s)' % diff['pixels_skipped']
    return text


def compare(cur, prev, against, masks=()):
    """cur, prev = {'png': bytes, 'labels': [...], 'meta': {w, h, scale, kit, app}}. Returns the `diff` object; never raises on a bad prev.
    The whole frame is compared except the masks the caller named."""
    out = {'against': against}
    if not prev:
        out.update(comparable=False, reason='nothing to compare with yet', sentence='no earlier look to compare with')
        return out
    out['labels'] = diff_labels(prev.get('labels'), cur.get('labels'), masks)
    cm, pm = cur['meta'], prev.get('meta') or {}
    skip = None
    if pm.get('app') and cm.get('app') and pm['app'] != cm['app']:
        skip = 'another app: %s, now %s' % (pm['app'], cm['app'])
    elif (pm.get('w'), pm.get('h')) != (cm.get('w'), cm.get('h')) or pm.get('scale') != cm.get('scale'):
        skip = 'another size or scale: %sx%s at %sx, now %sx%s at %sx' % (pm.get('w'), pm.get('h'), pm.get('scale'), cm.get('w'), cm.get('h'), cm.get('scale'))
    elif pm.get('kit') and cm.get('kit') and pm['kit'] != cm['kit']:
        skip = 'another kit: %s, now %s (pixels differ a little between kits)' % (pm['kit'], cm['kit'])
    elif cm.get('scale') != 1:
        skip = 'only 1x looks are compared'
    if skip is None:
        try:
            a, b = decode_png(prev.get('png')), decode_png(cur.get('png'))
        except PngTooBig as e:
            a = b = None
            skip = 'a picture is too large to compare: %s' % e
        except MemoryError:
            a = b = None
            skip = 'a picture is too large to compare'
        if skip is None:
            if not a or not b or a[:2] != b[:2]:
                skip = 'a picture could not be read'
            else:
                out.update(diff_regions(a[2], b[2], b[0], b[1], masks))
                out['compared'] = {'area': 'the whole %dx%d frame' % (b[0], b[1]) + (' except ' + ', '.join(n for n, _ in masks) if masks else ''),
                                   'step': STEP, 'masked': [n for n, _ in masks]}
    if skip:
        out['pixels_skipped'] = skip
    out['comparable'] = skip is None
    out['sentence'] = sentence(out)
    lab = out['labels']
    for key in ('added', 'removed'):
        if len(lab[key]) > MAX_LABELS_SHOWN:
            lab[key + '_more'] = len(lab[key]) - MAX_LABELS_SHOWN
            lab[key] = lab[key][:MAX_LABELS_SHOWN]
    return out


# ------------------------------------------------------------------------------------------------ files

def _private_dir(path):
    os.makedirs(path, mode=0o700, exist_ok=True)
    return Path(path)


def state_dir(device):
    base = os.environ.get('XDG_STATE_HOME') or os.path.join(os.path.expanduser('~'), '.local', 'state')
    return _private_dir(Path(base) / 'frostline' / 'looks' / (re.sub(r'[^A-Za-z0-9._-]', '_', device or 'default')[:48] or 'default'))


def baseline_dir(start=None):
    """(folder, in_project): the project's .frostline/baselines/ (shared like the repository), else ~/.frostline/baselines/ (yours alone)"""
    if start is not None:
        project = Path(start) / BASELINE_DIR[0]
        try:
            info = project.lstat()
        except OSError:
            pass
        else:
            if stat.S_ISDIR(info.st_mode) and info.st_uid in (os.getuid(), 0):
                return project / BASELINE_DIR[1], True
    return Path(os.path.expanduser('~')) / BASELINE_DIR[0] / BASELINE_DIR[1], False


def _read(png_path, json_path):
    try:
        for p in (png_path, json_path):
            st = os.lstat(p)
            if not stat.S_ISREG(st.st_mode) or st.st_uid not in (os.getuid(), 0) or st.st_size > MAX_PNG_BYTES:
                return None
        meta = json.loads(Path(json_path).read_text())
        return {'png': Path(png_path).read_bytes(), 'labels': meta.get('labels') or [], 'meta': meta.get('meta') or {}}
    except (OSError, ValueError):
        return None


def _write(png_path, json_path, png, labels, meta, mode=0o600):
    for path, data in ((png_path, png), (json_path, json.dumps({'labels': labels, 'meta': meta}, indent=1).encode())):
        tmp = '%s.%d' % (path, os.getpid())
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, mode)
        with os.fdopen(fd, 'wb') as f:
            f.write(data)
        os.replace(tmp, path)


def load_last(device):
    d = state_dir(device)
    return _read(d / 'last.png', d / 'last.json')


def store_last(device, cur):
    d = state_dir(device)
    _write(d / 'last.png', d / 'last.json', cur['png'], cur['labels'], cur['meta'])


def load_baseline(name: str, start: Path | str | None=None):
    if not NAME_RE.match(name or ''):
        raise DiffError('usage', 'a baseline name is letters, digits, . _ - (at most 64)', next='frostline help look')
    d, _ = baseline_dir(start)
    got = _read(d / (name + '.png'), d / (name + '.json'))
    return got, d


def save_baseline(name: str, cur: dict[str, Any], start: Path | str | None=None) -> dict[str, Any]:
    if not NAME_RE.match(name or ''):
        raise DiffError('usage', 'a baseline name is letters, digits, . _ - (at most 64)', next='frostline help look')
    d, in_project = baseline_dir(start)
    # in a project the files are the repository's (readable like the rest of it); in your home they are yours alone
    os.makedirs(d, mode=0o755 if in_project else 0o700, exist_ok=True)
    if not in_project:
        os.chmod(d, 0o700)
        os.chmod(d.parent, 0o700)
    meta = dict(cur['meta'], saved_utc=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), note='a look can show account data: read it before you commit it')
    _write(d / (name + '.png'), d / (name + '.json'), cur['png'], cur['labels'], meta, 0o644 if in_project else 0o600)
    return {'name': name, 'png': str(d / (name + '.png')), 'json': str(d / (name + '.json')), 'labels': len(cur['labels']),
            'in_project': in_project, 'warning': 'a look can show account data (names, emails, balances): read the picture before you commit it'}


def apply(result: dict[str, Any], png: bytes, args: dict[str, Any], device: str | None, start: Path | str | None=None, kit: str | None=None, app: str | None=None) -> dict[str, Any]:
    """add `diff` and `baseline` to a look RESULT (a dict with labels) made with PNG bytes. args: {'diff': 'last'|'baseline:NAME'|None,
    'save_baseline': NAME|None, 'mask': [names or x,y,w,h]}. Always keeps the look's own ok; a problem with the comparison is said inside `diff`."""
    cur = {'png': png, 'labels': [{'label': r['label'], 'x': r['x'], 'y': r['y']} for r in result.get('labels') or []],
           'meta': {'w': result.get('w'), 'h': result.get('h'), 'scale': result.get('scale') or 1, 'kit': kit, 'app': app, 'device': device or 'default'}}
    want = args.get('diff')
    if want:
        try:
            sz = (int(result['w']), int(result['h'])) if result.get('w') and result.get('h') else None
            masks = parse_masks(args.get('mask'), size=sz)
            if want == 'last':
                result['diff'] = compare(cur, load_last(device), 'last', masks)
            elif want.startswith('baseline:'):
                prev, d = load_baseline(want[9:], start)
                diff = compare(cur, prev, want, masks)
                if prev is None:
                    diff['sentence'] = 'no baseline %s in %s' % (want[9:], d)
                    diff['next'] = 'frostline look --save-baseline %s' % want[9:]
                result['diff'] = diff
            else:
                raise DiffError('usage', '--diff takes last or baseline:NAME', next='frostline help look')
        except DiffError as e:
            result['diff'] = {'against': want, 'comparable': False, 'reason': e.message, 'sentence': e.message}
    if args.get('save_baseline'):
        result['baseline'] = save_baseline(args['save_baseline'], cur, start)
    if want or args.get('save_baseline') or args.get('remember', True):
        try:
            store_last(device, cur)
        except OSError:
            pass
    return result


def lines(result: dict[str, Any]) -> list[str]:
    """the diff and baseline parts of a look as text"""
    out = []
    d = result.get('diff')
    if d:
        out.append('diff vs %s: %s' % (d['against'], d.get('sentence')))
        lab = d.get('labels') or {}
        for key, mark in (('added', '+'), ('removed', '-')):
            for name in lab.get(key, []):
                out.append('  %s %s' % (mark, name))
        for m in lab.get('moved', []):
            out.append('  ~ %s  %s -> %s' % (m['label'], tuple(m['from']), tuple(m['to'])))
        for g in d.get('regions') or []:
            out.append('  region %d,%d %dx%d  %s%% changed' % (g['x'], g['y'], g['w'], g['h'], g['pct']))
        if d.get('next'):
            out.append('  Next: %s' % d['next'])
    b = result.get('baseline')
    if b:
        out.append('saved baseline %s: %s (%d labels)' % (b['name'], b['png'], b['labels']))
        out.append('  ! %s' % b['warning'])
    return out
