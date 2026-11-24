"""Shared image decoding, screen perception, and comparison helpers."""
import base64
import json
import os
import re
import stat
import struct
import tempfile
import zlib
from collections import Counter
from pathlib import Path

MASKS = {'status-bar': (0, 0, 402, 59), 'home-indicator': (0, 840, 402, 34)}   # points, 402 x 874; a caller masks by name or by x,y,w,h
CELL = 16                  # points: the grid regions are found on
STEP = 2                   # every second pixel is compared
MAX_REGIONS = 8
MOVED_POINTS = 4.0
MAX_PNG_BYTES = 8 << 20
MAX_PIXELS = 4_500_000      # a phone at 3x is 3.2 million; a picture above this is refused, not decoded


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


def perceive(result, current, previous, *, picture=False, diff=False, after_action=False, auto=True, allow_image=True):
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
            delta = diff_regions(before, raw, w, h, bounds=True)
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


# ------------------------------------------------------------------------------------------------ files

def _private_dir(path):
    os.makedirs(path, mode=0o700, exist_ok=True)
    return Path(path)


def state_dir(device):
    base = os.environ.get('XDG_STATE_HOME') or os.path.join(os.path.expanduser('~'), '.local', 'state')
    return _private_dir(Path(base) / 'frostline' / 'looks' / (re.sub(r'[^A-Za-z0-9._-]', '_', device or 'default')[:48] or 'default'))
