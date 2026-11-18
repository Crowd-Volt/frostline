"""`frostline look`: the screen in one call (tooling lane, TOOLING-GAP-AUDIT row 9).

Why: looking at the screen was a four-step loop (screenshot 871 calls, copy the image back 417, open it 926, script a pixel
check 475). `look` saves the screenshot and answers the questions those scripts asked: how big, which scale, did it change
since the last look, how much of it is blank, and what is on it (the top labels with their centres).

Pure helpers: they take the raw 402x874 RGBA frame the CLI already reads."""
import hashlib

BYTES_PER_PX = 4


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


def labels(nodes, limit=20, w=402, h=874):
    """the visible labelled elements, top to bottom then left to right: [{label, x, y, button, w, h}] (centres in points).
    A control and its own label at one point are listed once; off-screen and hidden nodes are left out."""
    rows, seen = [], set()
    for n in nodes or []:
        name = n.get('label') or n.get('text') or n.get('id')
        c = n.get('c') or None
        if not name or not c or n.get('vis') is False:
            continue
        x, y = float(c[0]), float(c[1])
        if not (0 <= x <= w and 0 <= y <= h):
            continue
        key = (name, int(x), int(y))
        if key in seen:
            continue
        seen.add(key)
        f = n.get('f') or [None, None, None, None]
        row = {'label': str(name)[:120], 'x': round(x, 1), 'y': round(y, 1), 'button': bool(n.get('button'))}
        if f[2] is not None:
            row['w'], row['h'] = round(float(f[2]), 1), round(float(f[3]), 1)
        if n.get('secure') or n.get('isSecure'):
            row['label'] = '<secure field>'
        rows.append(row)
    rows.sort(key=lambda r: (round(r['y'] / 8.0), r['x']))
    return rows[:limit], len(rows)


def verdict(blank, changed, n_labels):
    """one word for an agent that only wants to know whether to look closer"""
    if blank is not None and blank >= 99.5 and not n_labels:
        return 'blank'
    if changed is False:
        return 'unchanged'
    return 'ok'
