"""lab 4 L4-0138 (TRIAGE #35): a pass must need drawn content.

The look --raw comes from the app's accessibility model, which exists whether or not the app drew anything: Habo and Open Food
Facts (Flutter, no Metal) list their onboarding labels over a white screen, and passed usable and core on labels alone
(canon4.20 runs, MEASURED). These checks look at the frame instead:

- ink(png, frame): the share of pixels inside a node's frame (points on 402x874) that differ from that box's own dominant
  colour. Text, an icon or a control's edge gives ink; a label whose box is one flat colour was not drawn.
- drawn(png, node): ink above INK_MIN (and at least INK_PX pixels).
- frame_blank(png): the content area below the status bar is (almost) one colour, as run.py's pixstats.
- label_nodes(nodes): the nodes a drawn-label count may use: a label, a frame on screen below the status bar, and not a
  backdrop (a node covering most of the screen, e.g. Flutter's LaunchBackground).

Pure functions over a PNG; run.py adds the OCR fallback (`frostline _ocr --text`) for a node whose frame is off.
upright=True (run.py): frames are points of the picture's own interface orientation, as the tree gives them: a landscape app's
screenshot is an upright 874x402 picture (lab 2 C119) with no status bar band (as run.py pixstats). Without it every frame is
mapped on portrait 402x874 (parity_board scales its frames to that). fix-ax-usable (MEASURED, SpaceQuest, 8 of 8 runs): mapped
on portrait, a landscape game's labels never had ink, and the usable check re-polled until the ship died."""
SCREEN_W, SCREEN_H = 402.0, 874.0
STATUS_BAR_PT = 54     # as run.py STATUS_BAR_PX: the clock and indicators are drawn by the host, not the app
INK_DELTA = 40         # a channel differing this much from the box's dominant colour counts as ink
INK_MIN = 0.004        # share of the box
INK_PX = 6             # and at least this many pixels
BACKDROP = 0.6         # a node covering more than this share of the screen is a backdrop, not a label


def screen(im, upright=False):
    """(width, height, status bar) in points: the picture's own orientation when upright, else portrait 402x874"""
    if upright and im.size[0] > im.size[1]:
        return SCREEN_H, SCREEN_W, 0
    return SCREEN_W, SCREEN_H, STATUS_BAR_PT


def _image(png):
    from PIL import Image
    im = png if hasattr(png, 'getpixel') else Image.open(png)
    return im.convert('RGB')


def _box(im, frame, upright=False):
    w, h = im.size
    pw, ph, bar = screen(im, upright)
    sx, sy = w / pw, h / ph
    x, y, fw, fh = [float(v) for v in frame[:4]]
    x0, y0 = max(0, int(x * sx)), max(int(bar * sy), int(y * sy))
    x1, y1 = min(w, int((x + fw) * sx + 0.999)), min(h, int((y + fh) * sy + 0.999))
    return (x0, y0, x1, y1) if x1 - x0 >= 2 and y1 - y0 >= 2 else None


def ink(png, frame, im=None, upright=False):
    """(share, pixels) of ink inside frame, or None when the frame is off screen (or above the status bar line)"""
    im = im or _image(png)
    b = _box(im, frame, upright)
    if not b:
        return None
    px = list(im.crop(b).getdata())
    counts = {}
    for r, g, bl in px:
        q = (r >> 4, g >> 4, bl >> 4)
        counts[q] = counts.get(q, 0) + 1
    q = max(counts, key=counts.get)
    dom = [(c << 4) + 8 for c in q]
    n = sum(1 for p in px if max(abs(p[0] - dom[0]), abs(p[1] - dom[1]), abs(p[2] - dom[2])) > INK_DELTA)
    return round(n / float(len(px)), 4), n


def drawn(png, node, im=None, upright=False):
    """True / False for a node with a frame, None when its frame is not on screen"""
    f = node.get('f') if isinstance(node, dict) else node
    if not f:
        return None
    r = ink(png, f, im, upright)
    if r is None:
        return None
    return r[0] >= INK_MIN and r[1] >= INK_PX


def label_nodes(nodes, clock=None, size=(SCREEN_W, SCREEN_H, STATUS_BAR_PT)):
    sw, sh, bar = size
    out = []
    for n in nodes or []:
        f, lab = n.get('f'), (n.get('label') or '').strip()
        if not f or not lab or (clock and clock.match(lab)):
            continue
        x, y, w, h = [float(v) for v in f[:4]]
        if w * h > BACKDROP * sw * sh or y + h <= bar or x >= sw or y >= sh or x + w <= 0:
            continue
        out.append(n)
    return out


def summary(png, nodes, clock=None, upright=False):
    """{'labels': N on screen, 'drawn': M with ink, 'undrawn_sample': [...]} for the tree's label nodes"""
    im = _image(png)
    ls = label_nodes(nodes, clock, screen(im, upright))
    ok, bad = [], []
    for n in ls:
        d = drawn(None, n, im, upright)
        (ok if d else bad).append(n.get('label'))
    return {'labels': len(ls), 'drawn': len(ok), 'undrawn_sample': sorted(set(bad))[:6]}


def frame_blank(png, max_dominant=0.985, upright=False):
    im = _image(png)
    w, h = im.size
    pw, ph, bar = screen(im, upright)
    top = int(h * bar / ph)
    q = [(r >> 4, g >> 4, b >> 4) for r, g, b in im.crop((0, top, w, h)).resize((60, 120)).getdata()]
    counts = {}
    for c in q:
        counts[c] = counts.get(c, 0) + 1
    dom = max(counts.values()) / float(len(q))
    return dom >= max_dominant, round(dom, 3)
