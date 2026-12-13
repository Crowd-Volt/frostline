"""frostline_motion.py (lab 4 L4-0196, L4-0197): the capture side of the motion export and the contact strip of `record --strip`.
Pure Python (no numpy), so it runs wherever the CLI runs. The analysis (what moved, curve fits, stutter, timelines) is the Go
analyzer's: `frostline record analyze TAKE` (canon/go/domain/motion); record --element asks it for the region's moves.

Source: the app's per-frame layer export (text_input.m verb "motion", L4-0196). Every display-link tick of the app, the observer
writes the layers whose presentation values changed (frame in screen points, opacity, effective opacity, transform scale /
rotation / translation, hidden) to FRAMES/frostline-motion.jsonl, a two-segment ring. Times are the app's CACurrentMediaTime,
which is the device's CLOCK_MONOTONIC (MEASURED lab 4 t74: the two agree within 6 us), so under `up --time-scale N` they are app
time, and they share a clock with `frostline record` (display.present).

A motion directory (DIR/motion of `record DIR --layers`):
  motion.jsonl     the export (older segment first), every line as the app wrote it
  tree-start.json  ui-tree when the take's layer export starts; tree-stop.json at stop (labels for elements the layer records cannot name)
  summary.json     counts, walk cost, and `moved`: the elements that moved most
"""
import json
import math
import os
import struct
import zlib
from pathlib import Path


class MotionError(Exception):
    pass


# ---------------------------------------------------------------------------------------------------------------- loading
SEGMENTS = ('frostline-motion.1.jsonl', 'frostline-motion.jsonl')   # the ring, older first
READ_MAX = 1 << 30   # above the observer's largest ring (text_input.m motion_into: bytes= at most 512 MiB)
LINE_MAX = 4 << 20   # above a tick's F record (at most 8000 layers of ~100 bytes)


def segment_files(frames_dir):
    return [p for p in (Path(frames_dir) / name for name in SEGMENTS) if p.is_file()]


def _lines(fd, size):
    """the lines of FD's first SIZE bytes, in 1 MiB reads; a line over LINE_MAX is dropped"""
    at, carry = 0, b''
    while at < size and (block := os.pread(fd, min(size - at, 1 << 20), at)):
        at += len(block)
        *lines, carry = (carry + block).split(b'\n')
        yield from lines
        carry = carry if len(carry) <= LINE_MAX else b''
    yield carry


class Motion:
    """the export, replayed: frames [(n, t, m, ts, tt, us, nl)], layers {id: record}, per-layer sparse changes"""

    def __init__(self, src):
        src = Path(src)
        export = src if src.is_file() else src / 'motion.jsonl'
        if export.is_file():   # the export record --layers wrote
            fds = [os.open(export, os.O_RDONLY | os.O_CLOEXEC)]
        else:   # a live frames folder: the app's ring, as guest files (no link, nor a swapped folder; a FIFO never blocks)
            import frostline_runs as FRU
            fds = [fd for name in SEGMENTS if (fd := FRU.open_guest_file(src / name)) is not None]
        if not fds:
            raise MotionError('no motion export in %s (frostline record DIR --layers)' % src)
        self.dir = src if src.is_dir() else src.parent
        self.meta, self.layers, self.frames, self.end = None, {}, [], None
        self.changes = {}     # id -> [(frame index, values tuple or None for gone)]
        last_n, budget = -1, READ_MAX
        try:
            for fd in fds:   # never past the size at open, READ_MAX in all
                size = min(os.fstat(fd).st_size, budget)
                budget -= size
                for line in _lines(fd, size):
                    try:
                        r = json.loads(line.decode('utf-8', 'replace'))
                    except ValueError:
                        continue   # a torn last line of a live segment
                    k = r.get('k')
                    if k == 'meta':
                        self.meta = self.meta or r
                    elif k == 'L':
                        self.layers.setdefault(r['id'], r)
                    elif k == 'F':
                        if r['n'] <= last_n:
                            continue   # the newer segment's keyframe repeats nothing new in time
                        last_n = r['n']
                        i = len(self.frames)
                        self.frames.append((r['n'], r['t'], r.get('m'), r.get('ts'), r.get('tt'), r.get('us'), r.get('nl')))
                        for c in r.get('ch', []):
                            self.changes.setdefault(int(c[0]), []).append((i, tuple(c[1:])))
                        for g in r.get('gone', []):
                            self.changes.setdefault(int(g), []).append((i, None))
                    elif k == 'end':
                        self.end = r
        finally:
            for fd in fds:
                os.close(fd)
        if not self.frames:
            raise MotionError('the export in %s has no frames yet' % src)
        self.t0 = self.frames[0][1]
        self.tree_start = _read_json(self.dir / 'tree-start.json')
        self.tree_stop = _read_json(self.dir / 'tree-stop.json')

    def series(self, lid):
        """[(t, values or None)] for every frame from the layer's first appearance (values carried between changes)"""
        ch = self.changes.get(lid)
        if not ch:
            return []
        out, k, cur = [], 0, None
        for i in range(ch[0][0], len(self.frames)):
            while k < len(ch) and ch[k][0] == i:
                cur = ch[k][1]
                k += 1
            out.append((self.frames[i][1], cur))
        return out

    def name(self, lid):
        L = self.layers.get(lid, {})
        return L.get('ax') or L.get('tx') or L.get('ai') or L.get('n')

    def describe(self, lid):
        L = self.layers.get(lid, {})
        d = {'id': lid, 'label': self.name(lid), 'class': L.get('v') or L.get('c'), 'layer_class': L.get('c'), 'parent': L.get('p')}
        if not d['label']:   # script-driven and SwiftUI leaves often have no label: name the nearest labelled ancestor
            p, seen = L.get('p'), 0
            while p and seen < 40:
                if self.name(p):
                    d['within'] = self.name(p)
                    d['within_id'] = p
                    break
                p, seen = self.layers.get(p, {}).get('p'), seen + 1
        return {k: v for k, v in d.items() if v is not None}

    def depth(self, lid):
        d, seen = 0, set()
        while lid and lid not in seen:
            seen.add(lid)
            lid = self.layers.get(lid, {}).get('p')
            d += 1
        return d

    def activity(self, lid):
        """how much an element moved: summed |change| of its centre (points) + 100 x opacity + 100 x scale, over the export"""
        s = [v for _, v in self.series(lid) if v]
        tot = 0.0
        for a, b in zip(s, s[1:]):
            tot += abs((b[0] + b[2] / 2) - (a[0] + a[2] / 2)) + abs((b[1] + b[3] / 2) - (a[1] + a[3] / 2))
            tot += 100 * abs(b[5] - a[5]) + 100 * abs(b[6] - a[6]) + 100 * abs(b[7] - a[7])
        return tot


def _read_json(p):
    try:
        return json.loads(Path(p).read_text())
    except (OSError, ValueError):
        return None


def fold(x):
    return str(x).casefold().strip()


def _has_ancestor_in(mo, lid, ids):
    p, seen = mo.layers.get(lid, {}).get('p'), set()
    while p and p not in seen:
        if p in ids:
            return True
        seen.add(p)
        p = mo.layers.get(p, {}).get('p')
    return False


def iou(a, b):
    ax0, ay0, ax1, ay1 = a[0], a[1], a[0] + a[2], a[1] + a[3]
    bx0, by0, bx1, by1 = b[0], b[1], b[0] + b[2], b[1] + b[3]
    iw, ih = max(0.0, min(ax1, bx1) - max(ax0, bx0)), max(0.0, min(ay1, by1) - max(ay0, by0))
    inter = iw * ih
    union = a[2] * a[3] + b[2] * b[3] - inter
    return inter / union if union > 0 else 0.0


def value_at(mo, lid, t):
    v = None
    for tt, val in mo.series(lid):
        if tt > t:
            break
        v = val
    return v


def moved(mo, top=15):
    """elements that moved, most first, one per labelled subtree (a label's own text layer folds into its view)"""
    scored = [(mo.activity(lid), lid) for lid in mo.changes]
    scored = [x for x in scored if x[0] > 1.0]
    # equal motion: the outermost layer first (a view before its own text layer, which carries the same label)
    scored.sort(key=lambda x: (-round(x[0], 1), mo.depth(x[1])))
    out, seen_labels = [], set()
    for a, lid in scored:
        name = mo.name(lid)
        if name and name in seen_labels:
            continue
        if name:
            seen_labels.add(name)
        d = mo.describe(lid)
        d['activity'] = round(a, 1)
        out.append(d)
        if len(out) >= top:
            break
    return out


# ------------------------------------------------------------------------------------------------------------- PNG helpers
def png_read(path):
    """(w, h, rgba bytes) of an 8-bit RGBA/RGB PNG (the recorder writes filter 0; other filters decoded too)"""
    b = Path(path).read_bytes()
    pos, w, h, ct, idat = 8, 0, 0, 6, []
    while pos < len(b):
        ln, tag = struct.unpack('>I4s', b[pos:pos + 8])
        data = b[pos + 8:pos + 8 + ln]
        if tag == b'IHDR':
            w, h, bd, ct = struct.unpack('>IIBB', data[:10])
            if bd != 8 or ct not in (2, 6):
                raise MotionError('unsupported PNG %s' % path)
        elif tag == b'IDAT':
            idat.append(data)
        pos += 12 + ln
    bpp = 4 if ct == 6 else 3
    raw = zlib.decompress(b''.join(idat))
    stride = w * bpp
    rows, prev = [], bytearray(stride)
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
                line[i] = (line[i] + ((line[i - bpp] if i >= bpp else 0) + prev[i]) // 2) & 255
        elif f == 4:
            for i in range(stride):
                a = line[i - bpp] if i >= bpp else 0
                c = prev[i - bpp] if i >= bpp else 0
                p = a + prev[i] - c
                pa, pb, pc = abs(p - a), abs(p - prev[i]), abs(p - c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else prev[i] if pb <= pc else c)) & 255
        rows.append(bytes(line))
        prev = line
    px = b''.join(rows)
    if bpp == 3:
        out = bytearray(w * h * 4)
        out[0::4], out[1::4], out[2::4], out[3::4] = px[0::3], px[1::3], px[2::3], b'\xff' * (w * h)
        px = bytes(out)
    return w, h, px


def png_write(path, w, h, rgba):
    from frostline_record import SRGB_CHUNK
    rows = b''.join(b'\x00' + rgba[y * w * 4:(y + 1) * w * 4] for y in range(h))

    def chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff)
    Path(path).write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 6, 0, 0, 0)) + SRGB_CHUNK +
                           chunk(b'IDAT', zlib.compress(rows, 6)) + chunk(b'IEND', b''))


class Canvas:
    def __init__(self, w, h, bg=(255, 255, 255, 255)):
        self.w, self.h = w, h
        self.px = bytearray(bytes(bg) * (w * h))

    def put(self, x, y, c):
        if 0 <= x < self.w and 0 <= y < self.h:
            o = (y * self.w + x) * 4
            self.px[o:o + 4] = bytes(c)

    def rect(self, x, y, w, h, c):
        for yy in range(max(0, y), min(self.h, y + h)):
            o = (yy * self.w + max(0, x)) * 4
            n = max(0, min(self.w, x + w) - max(0, x))
            self.px[o:o + n * 4] = bytes(c) * n

    def blit(self, x, y, w, h, rgba):
        for yy in range(h):
            if 0 <= y + yy < self.h:
                x0, x1 = max(0, x), min(self.w, x + w)
                if x1 > x0:
                    o = ((y + yy) * self.w + x0) * 4
                    self.px[o:o + (x1 - x0) * 4] = rgba[(yy * w + (x0 - x)) * 4:(yy * w + (x1 - x)) * 4]

    def text(self, x, y, s, c=(0, 0, 0, 255), scale=2):
        for ch in str(s):
            g = FONT.get(ch.lower(), FONT['?'])
            for r, bits in enumerate(g):
                for k in range(5):
                    if bits >> (4 - k) & 1:
                        self.rect(x + k * scale, y + r * scale, scale, scale, c)
            x += 6 * scale
        return x

    def save(self, path):
        png_write(path, self.w, self.h, bytes(self.px))


# 5x7 glyphs (rows of 5 bits), enough for times, numbers and short labels
FONT = {k: v for k, v in {
    '0': (14, 17, 19, 21, 25, 17, 14), '1': (4, 12, 4, 4, 4, 4, 14), '2': (14, 17, 1, 2, 4, 8, 31), '3': (31, 2, 4, 2, 1, 17, 14),
    '4': (2, 6, 10, 18, 31, 2, 2), '5': (31, 16, 30, 1, 1, 17, 14), '6': (6, 8, 16, 30, 17, 17, 14), '7': (31, 1, 2, 4, 8, 8, 8),
    '8': (14, 17, 17, 14, 17, 17, 14), '9': (14, 17, 17, 15, 1, 2, 12), '.': (0, 0, 0, 0, 0, 12, 12), '-': (0, 0, 0, 31, 0, 0, 0),
    '+': (0, 4, 4, 31, 4, 4, 0), '=': (0, 0, 31, 0, 31, 0, 0), ' ': (0,) * 7, ':': (0, 12, 12, 0, 12, 12, 0), '%': (24, 25, 2, 4, 8, 19, 3),
    '(': (2, 4, 8, 8, 8, 4, 2), ')': (8, 4, 2, 2, 2, 4, 8), ',': (0, 0, 0, 0, 12, 4, 8), '/': (1, 1, 2, 4, 8, 16, 16), '?': (14, 17, 1, 2, 4, 0, 4), '#': (10, 10, 31, 10, 31, 10, 10), '_': (0, 0, 0, 0, 0, 0, 31),
    '[': (14, 8, 8, 8, 8, 8, 14), ']': (14, 2, 2, 2, 2, 2, 14),
    'a': (0, 0, 14, 1, 15, 17, 15), 'b': (16, 16, 22, 25, 17, 17, 30), 'c': (0, 0, 14, 16, 16, 17, 14), 'd': (1, 1, 13, 19, 17, 17, 15),
    'e': (0, 0, 14, 17, 31, 16, 14), 'f': (6, 9, 8, 28, 8, 8, 8), 'g': (0, 15, 17, 17, 15, 1, 14), 'h': (16, 16, 22, 25, 17, 17, 17),
    'i': (4, 0, 12, 4, 4, 4, 14), 'j': (2, 0, 6, 2, 2, 18, 12), 'k': (16, 16, 18, 20, 24, 20, 18), 'l': (12, 4, 4, 4, 4, 4, 14),
    'm': (0, 0, 26, 21, 21, 17, 17), 'n': (0, 0, 22, 25, 17, 17, 17), 'o': (0, 0, 14, 17, 17, 17, 14), 'p': (0, 0, 30, 17, 30, 16, 16),
    'q': (0, 0, 13, 19, 15, 1, 1), 'r': (0, 0, 22, 25, 16, 16, 16), 's': (0, 0, 14, 16, 14, 1, 30), 't': (8, 8, 28, 8, 8, 9, 6),
    'u': (0, 0, 17, 17, 17, 19, 13), 'v': (0, 0, 17, 17, 17, 10, 4), 'w': (0, 0, 17, 17, 21, 21, 10), 'x': (0, 0, 17, 10, 4, 10, 17),
    'y': (0, 0, 17, 17, 15, 1, 14), 'z': (0, 0, 31, 2, 4, 8, 31)}.items()}


def span_s(mo, window_s=None):
    """L4-0231: the export's span: first to last frame, or the capture window (the layer export's start to stop) when longer (a still
    screen exports one frame, which read as a 0 s span)"""
    span = mo.frames[-1][1] - mo.t0
    if window_s is None:
        w = _read_json(mo.dir / 'motion-window.json')
        window_s = w.get('window_s') if isinstance(w, dict) else None
    return round(max(span, float(window_s or 0)), 4)


# ------------------------------------------------------------------------------------------------------------------ strip
def record_frames(rec_dir):
    rec = Path(rec_dir)
    fj = _read_json(rec / 'frames.json')
    if not fj:
        raise MotionError('no frames.json in %s (frostline record DIR first)' % rec)
    rows = fj['frames'] if isinstance(fj, dict) else fj
    if not (rec / 'frames').is_dir():
        raise MotionError('%s has no frames/ (recorded with --raw?); strip reads the PNG frames' % rec)
    return fj, rows


def strip(rec_dir, out_png, every_ms=None, count=12, start_ms=None, end_ms=None, cols=None, crop=None, tile_w=None, times=None):
    """a contact sheet: the frame on screen at fixed app-time steps, labelled with the time (ms from start_ms). crop = x,y,w,h in
    points. Returns a summary dict."""
    if cols is not None and (not isinstance(cols, int) or isinstance(cols, bool) or not 1 <= cols <= 64):
        raise MotionError('--cols must be an integer from 1 to 64')
    if every_ms is not None and (not math.isfinite(every_ms) or every_ms <= 0):
        raise MotionError('--every must be finite and positive')
    fj, rows = record_frames(rec_dir)
    if not rows:
        raise MotionError('the recording kept no frames')
    t_first, t_last = rows[0]['t_ms'], rows[-1]['t_ms']
    if t_last <= t_first and isinstance(fj, dict) and fj.get('window_ms'):
        t_last = t_first + float(fj['window_ms'])   # L4-0231: a still screen (one kept frame) spans the whole recording
    # default window: from just before the first changed frame to the last one
    a0, b0 = t_first, t_last
    if len(rows) > 2:
        a0 = max(t_first, rows[1]['t_ms'] - 17)
    a = a0 if start_ms is None else start_ms
    b = b0 if end_ms is None else end_ms
    if not all(math.isfinite(value) for value in (a, b, b - a)):
        raise MotionError('strip window endpoints and duration must be finite')
    if b <= a:
        raise MotionError('empty window: --from %s --to %s (the recording spans %.0f..%.0f ms)' % (a, b, t_first, t_last))
    if times is not None:   # take: the tiles the caller chose (change points), in app ms from the start of the recording
        times = sorted(float(t) for t in times)[:200]
        if not times:
            raise MotionError('times is empty')
        a, b = times[0], times[-1] + 1
    elif every_ms is not None:
        times = (a + k * every_ms for k in range(200))
    else:
        count = max(2, min(200, count))
        times = (a + (b - a) * (k / (count - 1)) for k in range(count))
    picks = []
    j = 0
    for t in times:
        if t > b:
            break
        while j + 1 < len(rows) and rows[j + 1]['t_ms'] <= t:
            j += 1
        picks.append((t, rows[j]))
    W, H, _ = png_read(Path(rec_dir) / 'frames' / ('%06d.png' % picks[0][1]['i']))
    scale = int((fj.get('scale') if isinstance(fj, dict) else 1) or 1)
    if crop:
        cx, cy, cw, ch = [int(round(v * scale)) for v in crop]
        cx, cy = max(0, cx), max(0, cy)
        cw, ch = max(1, min(W - cx, cw)), max(1, min(H - cy, ch))
    else:
        cx, cy, cw, ch = 0, 0, W, H
    n = len(picks)
    cols = cols or (min(n, 6) if cw < W else min(n, 8))
    tw = tile_w or (cw if (cw <= 300 or (crop and cw <= 420)) else 200)   # a cropped element stays native size
    k = max(1, int(math.ceil(cw / float(tw))))
    tw, th = (cw + k - 1) // k, (ch + k - 1) // k
    rows_n = (n + cols - 1) // cols
    pad, lab = 6, 22
    canvas_w, canvas_h = cols * (tw + pad) + pad, rows_n * (th + lab + pad) + pad
    if canvas_w * canvas_h > 64_000_000:
        raise MotionError('strip canvas exceeds 64000000 pixels; reduce --cols or --count, or crop the frames')
    cv = Canvas(canvas_w, canvas_h, (24, 24, 28, 255))
    cache = {}
    for idx, (t, fr) in enumerate(picks):
        p = Path(rec_dir) / 'frames' / ('%06d.png' % fr['i'])
        if fr['i'] not in cache:
            cache.clear()
            cache[fr['i']] = png_read(p)
        w, h, px = cache[fr['i']]
        tile = bytearray(tw * th * 4)
        src = memoryview(px)
        for yy in range(th):
            sy = cy + yy * k
            if sy >= h:
                break
            line = src[(sy * w + cx) * 4:(sy * w + cx + cw) * 4]
            if k == 1:
                tile[yy * tw * 4:yy * tw * 4 + len(line)] = line
            else:
                arr = line.cast('I')[::k]
                seg = arr.tobytes()
                tile[yy * tw * 4:yy * tw * 4 + len(seg)] = seg
        gx, gy = pad + (idx % cols) * (tw + pad), pad + (idx // cols) * (th + lab + pad)
        cv.blit(gx, gy, tw, th, bytes(tile))
        cv.text(gx + 2, gy + th + 4, '%d ms' % round(t - a), (235, 235, 235, 255), 2)
    cv.save(out_png)
    return {'out': str(out_png), 'window_ms': [round(a, 1), round(b, 1)], 'tiles': n, 'cols': cols, 'tile': [tw, th], 'downscale': k, 'crop': [cx, cy, cw, ch] if crop else None,
            'times_ms': [round(t - a, 1) for t, _ in picks], 'frames': [fr['i'] for _, fr in picks],
            'time_base': (fj.get('time_base') if isinstance(fj, dict) else None) or 'device'}


def _rec_epoch_s(fj, rows):
    """the device clock (s) of a recording's t_ms = 0: present_ns of the first kept frame minus its t_ms"""
    if isinstance(fj, dict) and fj.get('origin_ns'):   # L4-0231: t_ms 0 is the recording's start, not frame 0's present
        return fj['origin_ns'] / 1e9
    r = rows[0]
    if r.get('present_ns') is None:
        return None
    return r['present_ns'] / 1e9 - r['t_ms'] / 1000.0


# ------------------------------------------------------------------------------------------------------------ export copy
def collect(frames_dir, out_dir, max_mb=512):
    """Merge the ring's segments in bounded chunks: refused (MotionError) when their sizes at open are over MAX_MB (the
    observer's ring: 64 MiB by default, at most 512 MiB, text_input.m motion_into)"""
    try:
        limit = float(max_mb) * 1e6
    except (TypeError, ValueError, OverflowError):
        limit = float('nan')
    if not math.isfinite(limit) or limit <= 0:
        raise MotionError('--max-mb must be finite and positive')
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    import frostline_runs as FRU  # FRAMES is the app's: no link (nor a swapped FRAMES), a FIFO never blocks, the size at open
    dfd = FRU.open_guest_dir(frames_dir)
    segs = []
    tmp = None
    try:
        for name in ('frostline-motion.1.jsonl', 'frostline-motion.jsonl') if dfd is not None else ():
            fd = FRU.open_guest_at(dfd, name)[0]
            if fd is not None:
                segs.append((fd, os.fstat(fd).st_size))
        total = sum(size for _, size in segs)
        if total > limit:
            raise MotionError('the export is %.0f MB, over --max-mb %g' % (total / 1e6, max_mb))
        # lab 5 r5: not tempfile (always 0600, which also zeroes the stage directory's ACL mask): the installed client's
        # caller could not read motion.jsonl back out of its stage ("Permission denied", stage left behind). 0666 under
        # the process umask is what every other file of the export gets.
        tmp = out / ('.motion-%d-%s' % (os.getpid(), os.urandom(6).hex()))
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_CLOEXEC', 0), 0o666)
        with os.fdopen(fd, 'wb') as target:
            total = 0
            for source, size in segs:   # never past the size at open: a segment the app grows meanwhile is not followed
                at = 0
                while at < size and (block := os.pread(source, min(size - at, 1 << 20), at)):
                    target.write(block)
                    at += len(block)
                total += at
        os.replace(tmp, out / 'motion.jsonl')
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
        for source, _ in segs:
            os.close(source)
        if dfd is not None:
            os.close(dfd)
    return out / 'motion.jsonl', total
