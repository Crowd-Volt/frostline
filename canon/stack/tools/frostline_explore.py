"""frostline explore (lab 5 r14): a bounded crawler that does the hand walk.

It starts an app, taps every hittable element it has not tried (breadth first, within a budget of screens and minutes),
returns with back / dismiss / relaunch-and-replay, and for every screen keeps the screenshot, the tree, the tap's effect, the
settle time, a stats sample and the log lines since the last step. Cheap detectors run on each screen (see DETECTORS).
Output: explore.json, sheet.md, sheet.html, screens/NN.png in --out. `diff` compares two crawls (3x against scale 1, or a
release against the previous one).

The device is driven only through the CLI's own verbs, handed in as `call(argv) -> dict`, so the crawler sees what an agent
sees and a fake device can stand in for tests. It never types, never taps a secure field and never taps a label on the skip
list.
"""
import argparse
import collections
import hashlib
import html
import json
import re
import struct
import time
import zlib
from collections.abc import Callable
from pathlib import Path

VERSION = 2
POINTS_W = 402.0
SKIP = (r'\b(delete|remove|erase|reset|clear (all|data|history)|sign ?(in|out|up)|log ?(in|out)|logout|login|join|register|buy|pay|'
        r'purchase|checkout|donate|subscribe|upgrade|send|post|publish|submit|call|share|invite|unsubscribe|block|report|'
        r'continue with|apple pay|paypal|venmo|allow tracking|rate (us|this)|write a review|scan)\b')
DISMISS = ('Close', 'Cancel', 'Done', 'Not Now', 'Dismiss', 'OK', 'dismiss popup', 'Skip', 'Skip for now')
ALERT_ALLOW = ('Allow', 'Allow While Using App', 'Allow Once', 'OK', 'Continue')
ALERT_DENY = ("Don’t Allow", "Don't Allow", 'Not Now', 'Cancel')
# what an app says on its own screen when something failed (NetNewsWire's Error Log: "The request timed out."); STRONG names a
# failure, WEAK is a word that is often a title or a menu row ("Error Log") and counts only in running text
ERROR_TEXT = re.compile(r"(NSURLErrorDomain|-100[1-9]\b|timed out|time-?out\b|(could ?n.t|could not|can.t|cannot) (load|connect|refresh|fetch|open|find|complete|reach|download|sync|save|send|sign|log|verify|update|get|retrieve|parse|read|play|start|process|be (loaded|completed|found|reached|opened|read|saved|sent|verified|established))\b|"
                        r"failed to\b|unable to\b|something went wrong|network error|no internet|slow connection|connection (was )?lost|"
                        r"(you are|you.re|appear to be|currently) offline|try again|\b(4\d\d|5\d\d) (error|not found|forbidden)|internal server error|an error occurred)", re.I)
ERROR_WEAK = re.compile(r"\b(errors?|failed|failure)\b", re.I)
LOG_ERROR = re.compile(r'(NSURLErrorDomain|Code=-10\d\d|-1001\b|timed out|HTTP/\d(\.\d)? [45]\d\d|status(?: code)?[=: ]+[45]\d\d\b|'
                       r'Terminating app|uncaught exception|\*\*\* Assertion|Fatal error|EXC_BAD|SIGABRT|Unhandled (JS )?Exception|'
                       r'TypeError:|ReferenceError:|Invariant Violation)', re.I)
STATUS_CLS = ('_UIStatusBar', 'UIStatusBar')
KEYBOARD_CLS = ('UIKeyboard', 'UIKB', 'UIInputSet', 'UISystemInputAssistant', 'TUI', '_UIKB')
TEXT_CLS = ('Label', 'Text', 'Paragraph', 'StaticText')
SEVERITY = {'app-gone': 0, 'sign-in-failed': 0, 'holes': 1, 'log-errors': 1, 'error-text': 1, 'text-not-drawn': 2, 'empty-button': 2, 'blurred-text': 2,
            'never-settles': 3, 'alert-left': 3, 'tap-no-effect': 4, 'tap-covered': 4, 'memory-growth': 4, 'slow-settle': 5,
            'not-reproducible': 5, 'verb-fault': 5}
CONF = {'high': 0, 'medium': 1, 'low': 2}
DETECTORS = ('holes', 'text-not-drawn', 'blurred-text', 'empty-button', 'error-text', 'log-errors', 'never-settles', 'alert-left',
             'tap-no-effect', 'tap-covered', 'memory-growth', 'slow-settle', 'app-gone', 'not-reproducible', 'verb-fault')


# ------------------------------------------------------------------------------------------------------------------ pixels
def png_read(path):
    """(w, h, rgba) of an 8-bit RGB or RGBA PNG written by the CLI (filter 0 rows); None when it is anything else"""
    b = Path(path).read_bytes()
    pos, w, h, bpp, idat = 8, 0, 0, 4, []
    while pos < len(b):
        ln, tag = struct.unpack('>I4s', b[pos:pos + 8])
        data = b[pos + 8:pos + 8 + ln]
        if tag == b'IHDR':
            w, h, bd, ct = struct.unpack('>IIBB', data[:10])
            if bd != 8 or ct not in (2, 6):
                return None
            bpp = 3 if ct == 2 else 4
        elif tag == b'IDAT':
            idat.append(data)
        pos += 12 + ln
    raw = zlib.decompress(b''.join(idat))
    stride = w * bpp + 1
    if len(raw) != stride * h or any(raw[y * stride] for y in range(0, h, 97)):
        return None
    pixels = b''.join(raw[y * stride + 1:(y + 1) * stride] for y in range(h))
    if bpp == 3:
        rgba = bytearray(b'\xff' * (w * h * 4))
        rgba[0::4], rgba[1::4], rgba[2::4] = pixels[0::3], pixels[1::3], pixels[2::3]
        pixels = bytes(rgba)
    return w, h, pixels


class Image:
    def __init__(self, w, h, rgba, points_w=POINTS_W):
        self.w, self.h, self.px, self.scale = w, h, rgba, w / float(points_w)

    def rect(self, f, inset=0.0):
        """a frame in points -> (x0, y0, x1, y1) in pixels, inset by a share of each side, clipped; None when empty"""
        x, y, w, h = f
        x0, y0 = int((x + w * inset) * self.scale), int((y + h * inset) * self.scale)
        x1, y1 = int((x + w * (1 - inset)) * self.scale), int((y + h * (1 - inset)) * self.scale)
        x0, y0, x1, y1 = max(0, x0), max(0, y0), min(self.w, x1), min(self.h, y1)
        return (x0, y0, x1, y1) if x1 - x0 >= 4 and y1 - y0 >= 4 else None

    def measure(self, r, step=1):
        """{'range': luma spread, 'sharp': biggest step between neighbours / range, 'edges': strong steps per 100 px,
        'alpha_min'} over a pixel rect; green stands in for luma"""
        x0, y0, x1, y1 = r
        lo, hi, top, strong, n, amin = 255, 0, 0, 0, 0, 255
        rows = []
        for y in range(y0, y1, step):
            o = (y * self.w + x0) * 4
            row = self.px[o:o + (x1 - x0) * 4]
            g = row[1::4]
            rows.append(g)
            lo, hi = min(lo, min(g)), max(hi, max(g))
            amin = min(amin, min(row[3::4]))
        rng = hi - lo
        if rng > 6:
            cut = max(12, rng * 0.3)
            for g in rows:
                d = [abs(a - b) for a, b in zip(g, g[1:])]
                top = max(top, max(d))
                strong += sum(1 for v in d if v >= cut)
                n += len(d)
        return {'range': rng, 'sharp': round(top / rng, 2) if rng > 6 else 0.0, 'edges': round(100.0 * strong / n, 2) if n else 0.0,
                'alpha_min': amin, 'lo': lo, 'hi': hi}

    def holes(self):
        """bounding boxes (points) of pixels with alpha below 255, grouped by runs of rows"""
        a = self.px[3::4]
        if a.count(255) == len(a):
            return []
        boxes, cur = [], None
        for y in range(self.h):
            row = a[y * self.w:(y + 1) * self.w]
            if row.count(255) == self.w:
                if cur:
                    boxes.append(cur)
                    cur = None
                continue
            xs = [i for i, v in enumerate(row) if v != 255]
            cur = [min(xs[0], cur[0]), cur[1], max(xs[-1], cur[2]), y, cur[4] + len(xs)] if cur else [xs[0], y, xs[-1], y, len(xs)]
        if cur:
            boxes.append(cur)
        s = self.scale
        return [{'f': [round(b[0] / s, 1), round(b[1] / s, 1), round((b[2] - b[0] + 1) / s, 1), round((b[3] - b[1] + 1) / s, 1)],
                 'pixels': b[4]} for b in boxes if b[4] >= 16]

    def crop_png(self, r, path):
        x0, y0, x1, y1 = r
        w, h = x1 - x0, y1 - y0
        from frostline_record import png
        raw = b''.join(self.px[(y * self.w + x0) * 4:(y * self.w + x1) * 4] for y in range(y0, y1))
        Path(path).write_bytes(png(raw, w, h))


# -------------------------------------------------------------------------------------------------------------------- tree
def norm(s):
    s = re.sub(r'\d+', '#', str(s or '').strip().lower())
    return re.sub(r'\s+', ' ', s)[:60]


def _is(cls, names):
    return any(str(cls or '').startswith(n) or n in str(cls or '') for n in names)


def chrome(n):
    """status bar and keyboard nodes: never part of a screen's identity, never tapped"""
    lab = str(n.get('label') or '')
    return (_is(n.get('cls'), STATUS_CLS) or _is(n.get('cls'), KEYBOARD_CLS) or lab.endswith('_key') or
            lab in ('inputView', 'UIKeyboardLayoutStar Preview', 'Typing Predictions', 'CenterPageView', 'SystemInputAssistantView'))


def visible(nodes, screen_h=874.0):
    out = []
    for n in nodes:
        f = n.get('f') or [0, 0, 0, 0]
        if n.get('vis') is False or len(f) != 4 or f[2] <= 0 or f[3] <= 0:
            continue
        if f[0] >= POINTS_W or f[1] >= screen_h or f[0] + f[2] <= 0 or f[1] + f[3] <= 0:
            continue
        out.append(n)
    return out


def signature(nodes):
    """the set that identifies a screen: (class, normalised label) of its visible, labelled, non-chrome nodes"""
    return frozenset((str(n.get('cls')), norm(n.get('label'))) for n in nodes if n.get('label') and not chrome(n))


def same_screen(a, b, share=0.8):
    if not a and not b:
        return True
    return len(a & b) >= share * max(len(a), len(b))


def keyboard_up(nodes):
    return any(_is(n.get('cls'), KEYBOARD_CLS) or str(n.get('label') or '').endswith('_key') for n in nodes)


def secure(n):
    return 'ecure' in str(n.get('cls') or '') or str(n.get('label') or '') == '<secure field>' or \
        set(str(n.get('value') or 'x')) == {'•'}


def shape_of(nodes):
    """a screen's layout without its words: which classes sit in which columns (web page content left out)"""
    return frozenset((str(n.get('cls')), round(n['f'][0] / 16), round(n['f'][2] / 16)) for n in nodes
                     if not n.get('_cov') and not chrome(n) and not n.get('web') and 'WKWeb' not in str(n.get('cls')))


def candidates(nodes, skip_re, only_re=None, per_screen=10, screen_h=874.0, more=None, per_group=2):
    """what to tap on a screen, in order: tab bar, navigation bar, then top to bottom; one per (label, class); two rows per list"""
    picked, later, seen, groups, banned = [], [], set(), collections.Counter(), []
    def tappable(n):   # a button, or a labelled list cell (many apps' rows carry no button trait)
        return n.get('button') or (n.get('label') and 'Cell' in str(n.get('cls')) and not n.get('noint'))
    rows = sorted((n for n in nodes if tappable(n) and not n.get('disabled') and not chrome(n) and not secure(n)),
                  key=lambda n: (0 if 'TabB' in str(n.get('cls')) or (n['f'][1] > screen_h - 90) else 1 if n['f'][1] < 110 else 2,
                                 n['f'][1], n['f'][0]))
    skipped = []
    for n in rows:
        lab = str(n.get('label') or '')
        f = n['f']
        if f[2] < 8 or f[3] < 8 or f[2] * f[3] > POINTS_W * screen_h * 0.6:
            continue
        # an unlabelled control is told apart by where it is (T3 Code's tab buttons carry no label on its first screen)
        # and so is a list row: its label is often only its accessory's ("Forward" on every row of NetNewsWire's Settings)
        key = (lab.strip().lower(), str(n.get('cls'))) if lab.strip() and 'Cell' not in str(n.get('cls')) else (
            lab.strip().lower(), str(n.get('cls')), round(f[0] / 8), round(f[1] / 8))
        if key in seen:
            continue
        seen.add(key)
        if skip_re.search(lab) or (only_re and not only_re.search(lab)):
            skipped.append(lab)
            banned.append(f)
            continue
        # one candidate per place: a row and the label inside it are one tap. The labelled one is kept (the skip list reads labels)
        cx, cy = f[0] + f[2] / 2.0, f[1] + f[3] / 2.0
        same = next((c for c in picked + later if abs(c['f'][1] + c['f'][3] / 2.0 - cy) < 10 and (
            c['f'][0] <= cx <= c['f'][0] + c['f'][2] or f[0] <= c['f'][0] + c['f'][2] / 2.0 <= f[0] + f[2])), None)
        if same is not None:
            if lab.strip() and not same['label'].strip():
                same.update(label=lab, cls=str(n.get('cls')), f=f, c=[round(v, 1) for v in (n.get('c') or [cx, cy])])
            continue
        g = (str(n.get('cls')), round(f[0] / 8), round(f[2] / 8))
        groups[g] += 1
        c = {'label': lab, 'cls': str(n.get('cls')), 'c': [round(v, 1) for v in (n.get('c') or [f[0] + f[2] / 2, f[1] + f[3] / 2])], 'f': f}
        if groups[g] > per_group and f[1] > 110 and f[1] < screen_h - 90:
            later.append(c)
            continue
        picked.append(c)
    def safe(c):   # nothing at the place of a skipped label is tapped under another name (an unlabelled row around "Delete")
        cx, cy = c['f'][0] + c['f'][2] / 2.0, c['f'][1] + c['f'][3] / 2.0
        return not any((b[0] <= cx <= b[0] + b[2] and b[1] <= cy <= b[1] + b[3]) or
                       (c['f'][0] <= b[0] + b[2] / 2.0 <= c['f'][0] + c['f'][2] and c['f'][1] <= b[1] + b[3] / 2.0 <= c['f'][1] + c['f'][3])
                       for b in banned)
    picked, later = [c for c in picked if safe(c)], [c for c in later if safe(c)]
    if more is not None:
        more.extend(picked[per_screen:] + later)
    return picked[:per_screen], skipped, max(0, len(picked) - per_screen) + len(later)


def node_key(n):
    f = n.get('f') or [0, 0, 0, 0]
    return (str(n.get('label') or '')[:60], str(n.get('cls')), round(f[0] / 4), round(f[1] / 4), round(f[2] / 4), round(f[3] / 4))


def node_keys(nodes):
    return frozenset(node_key(n) for n in nodes if n.get('label'))


def find_node(nodes, action):
    """the node an earlier action tapped, in a new read of the same screen: same label and class, nearest centre"""
    best, dist = None, None
    for n in nodes:
        if str(n.get('label') or '') == action['label'] and str(n.get('cls')) == action['cls']:
            c = n.get('c') or [0, 0]
            d = abs(c[0] - action['c'][0]) + abs(c[1] - action['c'][1])
            if dist is None or d < dist:
                best, dist = n, d
    return best


def mark_covered(nodes):
    """sets n['_cov'] on nodes Apple's hit test says another view covers (ui-tree --hit: hit false). A node whose touch goes to
    its own container or content (a label inside its button) is not covered."""
    by = {n.get('i'): n for n in nodes if n.get('i') is not None}

    def above(child, anc):   # is node index anc on child's parent chain?
        for _ in range(60):
            n = by.get(child)
            if n is None:
                return False
            child = n.get('p')
            if child == anc:
                return True
        return False
    takers = collections.Counter()
    for n in nodes:
        if n.get('hit') is False:
            t = n.get('hit_by')
            if t is None or not (t == n.get('i') or above(n.get('i'), t) or above(t, n.get('i'))):
                n['_cov'] = True
                takers[t] += 1
    if not any('hit' in n for n in nodes):
        return
    # the kit has the hit test, yet some nodes carry none (web page content, hosted view services): unknown. They are never
    # judged by their pixels, and one whose centre lies inside a view that covers other nodes (a sheet) is taken as covered
    sheets = [by[t]['f'] for t, k in takers.items() if k >= 2 and t in by]
    for n in nodes:
        if 'hit' not in n:
            n['_unk'] = True
            c = n.get('c') or [n['f'][0] + n['f'][2] / 2.0, n['f'][1] + n['f'][3] / 2.0]
            if any(f[0] <= c[0] <= f[0] + f[2] and f[1] <= c[1] <= f[1] + f[3] for f in sheets):
                n['_cov'] = True


def in_bar(n, screen_h):
    f, cls = n['f'], str(n.get('cls'))
    mid = f[1] + f[3] / 2.0
    return mid < 110 or mid > screen_h - 95 or 'TabB' in cls or 'UITabButton' in cls or 'NavigationBar' in cls


FIELD_CLS = ('SearchTextField', 'SearchField', 'SearchBarTextField', 'UITextField', 'TextInput')


# --------------------------------------------------------------------------------------------------------------- detectors
def text_node(n):
    return bool(n.get('label')) and not n.get('button') and _is(n.get('cls'), TEXT_CLS) and not chrome(n)


def detect_pixels(img, nodes, screen_h, hit=False):
    """holes, text not drawn, blurred text, empty buttons on one screenshot. Returns findings without screen ids.
    hit: the tree carries Apple's hit test, so covered nodes are known and skipped. Without it "is in the tree but not drawn" is
    judged only inside bars, and a bar where most of it is flat is taken as hidden (a tab bar under a pushed screen): elsewhere a
    flat frame is usually a view under a sheet or clipped by a scroll view (MEASURED r14: 0 true of 60-odd rows outside bars)."""
    out = []
    for hole in img.holes():
        out.append({'detector': 'holes', 'confidence': 'high', 'f': hole['f'], 'label': None,
                    'evidence': {'transparent_pixels': hole['pixels']},
                    'what': 'the frame has %d transparent pixels (alpha below 255) in a %g x %g pt box' % (
                        hole['pixels'], hole['f'][2], hole['f'][3])})
    texts = []
    kb = [n['f'][1] for n in nodes if _is(n.get('cls'), KEYBOARD_CLS) and n['f'][1] > 300]
    kb_top = min(kb) if kb else 1e9   # the keyboard is its own window: what it hides still passes the hit test (Bark's tab bar)
    for n in nodes:
        f = n['f']
        if f[1] + f[3] / 2.0 >= kb_top:
            continue
        if chrome(n) or n.get('_cov') or n.get('_unk') or f[3] > 90 or f[1] < 0 or f[1] + f[3] > screen_h or f[0] < 0 or f[0] + f[2] > POINTS_W:
            continue   # covered, or partly off the screen (a carousel's next card): not a drawing fault
        field = _is(n.get('cls'), FIELD_CLS) and (n.get('label') or n.get('value') or n.get('text')) and f[2] >= 60
        if text_node(n) or field or (n.get('button') and n.get('label') and 14 <= f[2] <= 130 and 14 <= f[3] <= 70):
            r = img.rect(f, 0.0 if text_node(n) else 0.1 if field else 0.22)
            if r:
                texts.append((n, r, img.measure(r), 'field' if field and not text_node(n) else 'text' if text_node(n) else 'button'))
    sharp = sorted(m['sharp'] for n, r, m, kind in texts if kind == 'text' and m['range'] >= 60)
    typical = sharp[len(sharp) // 2] if len(sharp) >= 4 else None
    flat = lambda kind, m: m['range'] <= 10 if kind == 'text' else (m['range'] <= 20 and m['edges'] < 0.5)
    hidden = set()
    if not hit:   # per bar (top, bottom): mostly flat = the bar is not on screen
        for name, test in (('top', lambda n: n['f'][1] + n['f'][3] / 2.0 < 110), ('bottom', lambda n: n['f'][1] + n['f'][3] / 2.0 > screen_h - 95)):
            rows = [(kind, m) for n, r, m, kind in texts if kind != 'field' and test(n)]
            if rows and sum(1 for kind, m in rows if flat(kind, m)) > 0.5 * len(rows):
                hidden.add(name)
    for n, r, m, kind in texts:
        lab = str(n.get('label') or n.get('value') or n.get('text'))[:60]
        base = {'label': lab, 'cls': str(n.get('cls')), 'f': n['f'], 'evidence': dict(m), '_rect': r}
        mid = n['f'][1] + n['f'][3] / 2.0
        judged = hit or (in_bar(n, screen_h) and not (('top' in hidden and mid < 110) or ('bottom' in hidden and mid > screen_h - 95)))
        if kind in ('text', 'field'):
            if len(lab.strip()) < 2:
                continue
            if kind == 'text' and m['range'] <= 10:
                if judged:
                    out.append(dict(base, detector='text-not-drawn', confidence='medium' if hit else 'low',
                                    what='"%s" is in the tree but its frame is one flat colour' % lab))
            # MEASURED (Wikipedia article search on r2): the blurred field reads 0.07, sharp text on the same screens 0.88-0.99
            elif typical and m['range'] >= 40 and m['sharp'] < 0.5 * typical and m['sharp'] < 0.3 and (hit or kind == 'field' or in_bar(n, screen_h)):
                out.append(dict(base, detector='blurred-text', confidence='medium',
                                what='"%s" is drawn soft: sharpest step %.2f of its contrast, this screen\'s text is typically %.2f' % (
                                    lab, m['sharp'], typical)))
        elif m['range'] <= 20 and m['edges'] < 0.5 and judged:
            # MEASURED (Wikipedia Settings on canon 4.37.6 r2): a glass pill without its glyph spans 17 levels; a glyph spans 100+
            out.append(dict(base, detector='empty-button', confidence='medium' if m['range'] <= 6 else 'low',
                            what='button "%s" draws nothing inside: a flat fill (%d..%d)' % (lab, m['lo'], m['hi'])))
    return out


def detect_tree(nodes):
    """error text the app itself shows, on any screen. Covered nodes and web page content are not read (an article may say
    "failed"); a weak word counts only in running text that is not a control"""
    out, seen = [], set()
    for n in nodes:
        if chrome(n) or n.get('_cov') or n.get('web') or 'WKWeb' in str(n.get('cls')):
            continue
        for key in ('label', 'value', 'text'):
            t = str(n.get(key) or '')
            if len(t) > 200:
                continue   # an article or a post, not a message from the app
            m = ERROR_TEXT.search(t)
            weak = None if m or re.search(r'\bno (errors?|failures?)\b', t, re.I) else ERROR_WEAK.search(t)
            control = n.get('button') or 'Cell' in str(n.get('cls')) or 'Segment' in str(n.get('cls'))
            if weak and (control or len(t.split()) < 3):
                weak = None
            if not (m or weak) or norm(t) in seen:
                continue
            seen.add(norm(t))
            out.append({'detector': 'error-text', 'confidence': 'high' if m and not control else 'medium' if m else 'low',
                        'label': t[:120], 'cls': str(n.get('cls')), 'f': n.get('f'), 'evidence': {'match': (m or weak).group(0)},
                        'what': 'the screen shows an error: "%s"' % t[:120].replace('\n', ' ')})
            break
    return out


# ----------------------------------------------------------------------------------------------------------------- crawler
class Budget:
    def __init__(self, screens, minutes, clock=time.time):
        self.screens, self.end, self.clock = screens, clock() + minutes * 60.0, clock

    def time_left(self):
        return self.end - self.clock()


def fingerprint(sig):
    """a short stable name for a screen's signature (the screen graph's key in explore.json)"""
    return hashlib.sha1(json.dumps(sorted(sig)).encode()).hexdigest()[:12]


class Explorer:
    def __init__(self, call, out, app, screens=40, minutes=10.0, per_screen=10, scale=None, skip=None, only=None, alerts='allow',
                 clear_state=False, note=None, clock=time.time, up_args=(), depth=3, sign_in=(), signed_in=None, device_type=None):
        self.call, self.out, self.app = call, Path(out), app
        self.per_screen, self.scale, self.alerts, self.clear_state, self.up_args = per_screen, scale, alerts, clear_state, list(up_args)
        self.device_type = device_type
        self.skip_re = re.compile(SKIP + ('|' + skip if skip else ''), re.I)
        self.only_re = re.compile(only, re.I) if only else None
        self.budget = Budget(screens, minutes, clock)
        self.clock, self.note = clock, note or (lambda s: None)
        self.screens, self.steps, self.findings, self.verbs = [], [], [], collections.Counter()
        self.log_cursor, self.screen_w, self.screen_h, self.t0 = {}, POINTS_W, 874.0, clock()
        self.relaunches, self.rss0, self.depth = 0, None, depth
        self.hit = None       # None: not asked yet; True: this kit's ui-tree --hit marks covered nodes; False: it does not
        self.edges = {}       # the screen graph: screen id -> {other screen id: the action that went there}
        self.dead = set()     # (screen id, action key) that did not do what the graph said
        self.globals = {}     # (label, class) of a tab-bar item -> the screen it opens from anywhere
        self.seen_bar = {}    # (label, class) of a bottom-bar item -> {from screen: to screen}
        self.pred = {}        # (label, class, x, y) of a bar control -> the screen it opened from two different screens
        self.seen_ctl = {}
        self.moves = collections.Counter()
        self.up_argv = None
        self.sign_in, self.signed_in = list(sign_in), signed_in
        self.sign_in_failed = False

    # -- device verbs ----------------------------------------------------------------------------------------------------
    def verb(self, *argv, **kw):
        quiet = kw.pop('quiet', False)
        t = self.clock()
        r = self.call([str(a) for a in argv], **kw) or {}
        r['_s'] = round(self.clock() - t, 2)
        self.verbs[argv[0]] += 1
        if not quiet and not r.get('ok') and r.get('error') not in (None, 'timeout', 'not-found', 'not-navigated', 'no-effect'):
            self.finding('verb-fault', 'low', None, 'frostline %s answered %s: %s' % (
                ' '.join(str(a) for a in argv[:3]), r.get('error'), str(r.get('message'))[:160]), {'argv': [str(a) for a in argv][:6]})
        return r

    def tree(self):
        """ui-tree, with Apple's hit test per node when this kit has it (lab 2's #612: hit, hit_by, hit_by_cls)"""
        if self.hit is not False:
            r = self.verb('ui-tree', '--hit', quiet=True)
            if r.get('ok') or r.get('error') in ('gone', 'no-session'):
                if self.hit is None and r.get('ok'):
                    self.hit = any('hit' in n for n in r.get('nodes') or [])
                    self.note('ui-tree --hit: %s' % ('per-node hit test' if self.hit else 'no hit field in this kit; pixel checks keep to bars'))
                return r
            self.hit = False
            self.note('ui-tree --hit is not in this kit; pixel checks keep to bars')
        return self.verb('ui-tree')

    def read(self, settled=None):
        """one observation: the settled tree (alerts answered), as {'nodes', 'sig', 'settle'}. settled: the input verb before
        this read already waited for the screen (its own settle), so no second wait"""
        ws = {'still': True, 'by': 'verb'} if settled else self.verb('wait-stable', 500, '--timeout', 8)
        tree = self.tree()
        for _ in range(3):
            alert = tree.get('system_alert')
            if not alert:
                break
            want = ALERT_ALLOW if self.alerts == 'allow' else ALERT_DENY
            labels = {str(n.get('label')) for n in tree.get('nodes') or []}
            order = [b for b in want if b in labels] or list(want)   # the alert's buttons are in the tree when it is up
            pick, r = None, {}
            for pick in order[:3]:
                r = self.verb('tap-label', pick, '--settle-timeout', 4)
                if r.get('ok'):
                    break
            self.steps.append({'kind': 'alert', 'alert': alert if isinstance(alert, dict) else str(alert), 'answered': pick if r.get('ok') else None})
            if not r.get('ok'):
                self.finding('alert-left', 'medium', None, 'a system alert stayed on screen: %s' % json.dumps(alert)[:160], {})
                break
            self.verb('wait-stable', 500, '--timeout', 8)
            tree = self.tree()
        nodes = visible(tree.get('nodes') or [], self.screen_h)
        mark_covered(nodes)
        return {'nodes': nodes, 'sig': signature([n for n in nodes if not n.get('_cov')]), 'settle': ws, 'tree_ok': bool(tree.get('ok')),
                'gone': tree.get('error') in ('gone', 'no-session')}

    def logs_since(self):
        hits = []
        for kind in ('--native', '--js'):
            if self.log_cursor.get(kind) == 'off':
                continue
            argv = ['logs', kind, '--tail', 400] + (['--cursor', self.log_cursor[kind]] if kind in self.log_cursor else [])
            r = self.verb(*argv, quiet=True)
            if not r.get('ok'):
                self.log_cursor[kind] = 'off'
                continue
            first = kind not in self.log_cursor
            cur = r.get('cursor', r.get('next_cursor'))
            if cur is None:
                self.log_cursor[kind] = 'off'
            else:
                self.log_cursor[kind] = cur
            if first and cur is not None:
                continue   # lines before the crawl's first step are the launch: not this step's
            for line in r.get('lines') or []:
                text = line if isinstance(line, str) else str(line.get('msg') or line.get('message') or line.get('line') or line)
                if LOG_ERROR.search(text):
                    hits.append(text[:240])
        return hits

    # -- records ---------------------------------------------------------------------------------------------------------
    def finding(self, detector, confidence, screen, what, evidence, **more):
        self.findings.append(dict({'detector': detector, 'confidence': confidence, 'screen': screen, 'what': what, 'evidence': evidence}, **more))

    def is_tab(self, action):
        f = action.get('f') or [0, 0, 0, 0]
        return 'TabB' in action['cls'] or 'UITabButton' in action['cls'] or f[1] + f[3] / 2.0 > self.screen_h - 95

    def sibling(self, action, obs, parent=None):
        """did this tap switch tabs? A bar item that is still there, uncovered, on the screen it opened. Such a screen sits
        beside the one it came from, not below it: one tap from the first screen, with no way 'back'"""
        if action.get('kind') == 'swipe' or not self.is_tab(action):
            return False
        real = 'TabB' in action['cls'] or 'UITabButton' in action['cls']
        if not real and parent is not None and same_screen(parent['_shape'], shape_of(obs['nodes']), 0.75):
            return False   # a hand-made bar item that gives the same layout again: a toolbar action (next article), not a tab
        cx, cy = action['f'][0] + action['f'][2] / 2.0, action['f'][1] + action['f'][3] / 2.0
        return bool((real or self.hit) and any(n.get('button') and not n.get('_cov') and abs(n['f'][0] + n['f'][2] / 2.0 - cx) < 12 and
                                               abs(n['f'][1] + n['f'][3] / 2.0 - cy) < 12 for n in obs['nodes']))

    def record_screen(self, obs, path, via, parent=None):
        sid = len(self.screens)
        if parent is not None and self.sibling(path[-1], obs, parent):
            self.globals[self.gkey(path[-1])] = sid
            path, parent = [path[-1]], None
        shot = self.out / 'screens' / ('%02d.png' % sid)
        r = self.verb('screenshot', '--native', str(shot))
        sc = {'id': sid, 'path': path, 'depth': len(path), 'via': via, 'fp': fingerprint(obs['sig']), 'sig': sorted(obs['sig']),
              'labels': len(obs['sig']), 'shot': 'screens/%02d.png' % sid, 'parent': parent['id'] if parent is not None else None,
              'w': r.get('w'), 'h': r.get('h'), 'keyboard': keyboard_up(obs['nodes']), 't_s': round(self.clock() - self.t0, 1),
              'title': self.title(obs['nodes'])}
        (self.out / 'screens' / ('%02d' '.tree.json' % sid)).write_text(json.dumps(obs['nodes']))
        if r.get('ok') and r.get('h') and r.get('w'):
            self.screen_h = round(r['h'] * POINTS_W / r['w'], 1)
        sc.update(_keys=node_keys(obs['nodes']), _sig=obs['sig'],
                  _btn={self.gkey({'label': str(n.get('label') or ''), 'cls': str(n.get('cls')), 'f': n['f']})
                        for n in obs['nodes'] if n.get('button') and not n.get('_cov')})
        under = frozenset()
        if not self.hit and parent is not None and len(parent['_sig'] & obs['sig']) >= 0.6 * len(parent['_sig']):
            under = parent['_keys']   # no hit test in this kit: what an overlay carried over from the screen below is taken as covered
        kb = [n['f'][1] for n in obs['nodes'] if _is(n.get('cls'), KEYBOARD_CLS) and n['f'][1] > 300]
        kb_top = min(kb) if kb else 1e9   # nothing at or under the keyboard is a tap candidate (its keys are not all marked as chrome)
        fresh = [n for n in obs['nodes'] if not n.get('_cov') and n['f'][1] + n['f'][3] / 2.0 < kb_top and
                 not (under and n.get('label') and node_key(n) in under)]
        scrolled = bool(path) and path[-1].get('kind') == 'swipe'
        cap = max(3, self.per_screen - 2 * (len(path) - (1 if scrolled else 0)))
        more = []
        cands, skipped, over = candidates(fresh, self.skip_re, self.only_re, cap, self.screen_h, more, per_group=6 if scrolled else 2)
        if len(path) <= 1 and not scrolled and len(obs['sig']) >= 8 and not keyboard_up(obs['nodes']):
            sc['scrolled'] = True   # the first screen and the ones a tap away are scrolled once in the first pass
            cands.append({'kind': 'swipe', 'label': 'scroll down', 'cls': 'scroll', 'f': [0, 0, 0, 0], 'c': [201, round(self.screen_h * 0.5)],
                          'xy': [201, round(self.screen_h * 0.72), 201, round(self.screen_h * 0.3)]})
        sc['_more'] = more
        sc['_shape'] = shape_of(obs['nodes'])
        twin = next((x for x in self.screens if parent is not None and (x.get('parent') == parent['id'] or x is parent) and
                     x.get('twin_of') is None and path[-1].get('kind') != 'swipe' and same_screen(x['_shape'], sc['_shape'], 0.75)), None)
        if twin is not None:   # the same layout opened from the same screen (another feed, another article): explored once
            sc['twin_of'], sc['_more'], cands = twin['id'], cands + more, []
        sc.update(candidates=cands, skipped=skipped[:20], not_tried_over_budget=over, covered_nodes=sum(1 for n in obs['nodes'] if n.get('_cov')))
        sc['overlay_of'] = parent['id'] if (under or (parent is not None and sc['covered_nodes'] >= 3)) else None
        st = self.verb('stats', '--seconds', 1)
        app, disp = st.get('app') or {}, st.get('display') or {}
        sc['stats'] = {'cpu_pct': app.get('cpu_pct'), 'rss_mb': app.get('rss_mb'), 'screen_changes_per_s': disp.get('screen_changes_per_s'),
                       'app_fps': (st.get('app_frames') or {}).get('fps') if isinstance(st.get('app_frames'), dict) else None}
        if self.rss0 is None:
            self.rss0 = app.get('rss_mb')
        self.screens.append(sc)
        for f in detect_tree(obs['nodes']):
            self.findings.append(dict(f, screen=sid))
        img = None
        try:
            got = (r.get('_frame') or png_read(shot)) if r.get('ok') else None
            img = Image(*got, points_w=self.screen_w) if got else None
        except (OSError, ValueError, zlib.error, struct.error):
            img = None
        if img:
            k = 0
            for f in detect_pixels(img, obs['nodes'], self.screen_h, bool(self.hit)):
                rect = f.pop('_rect', None) or img.rect(f['f'])
                if under and f.get('label') is not None and node_key(f) in under:
                    sc['not_judged_under_overlay'] = sc.get('not_judged_under_overlay', 0) + 1
                    continue
                if rect and k < 12:
                    pad = int(10 * img.scale)
                    big = (max(0, rect[0] - pad), max(0, rect[1] - pad), min(img.w, rect[2] + pad), min(img.h, rect[3] + pad))
                    name = 'crops/%02d-%s-%d.png' % (sid, f['detector'], k)
                    img.crop_png(big, self.out / name)
                    f['crop'] = name
                    k += 1
                self.findings.append(dict(f, screen=sid))
        else:
            sc['pixels'] = 'not read'
        if obs['settle'].get('still') is False or obs['settle'].get('error') == 'timeout':
            self.finding('never-settles', 'medium', sid, 'the screen was still changing after 8 s', {'animating': obs['settle'].get('animating')})
        self.note('screen %d (depth %d) "%s": %d labels, %d to tap, via %s' % (sid, sc['depth'], sc['title'], sc['labels'], len(cands), via or 'launch'))
        self.partial()
        return sc

    def partial(self):
        try:   # a crawl that is stopped from outside still leaves what it saw
            (self.out / 'explore.partial.json').write_text(json.dumps({'partial': True, 'screens': [
                {k: v for k, v in s.items() if not k.startswith('_')} for s in self.screens], 'steps': self.steps, 'findings': self.findings}))
        except OSError:
            pass

    @staticmethod
    def title(nodes):
        tops = sorted((n for n in nodes if n.get('label') and not chrome(n) and not n.get('_cov') and 40 <= n['f'][1] <= 140 and not n.get('button')),
                      key=lambda n: (-n['f'][3], n['f'][1]))
        return str(tops[0]['label'])[:40] if tops else ''

    def known(self, sig):
        fp = fingerprint(sig)
        for sc in self.screens:
            if sc['fp'] == fp:
                return sc
        for sc in self.screens:
            if same_screen(sc['_sig'], sig):
                return sc
        return None

    # -- moving: the screen graph ---------------------------------------------------------------------------------------
    @staticmethod
    def akey(action):
        return (action.get('kind', 'tap'), action.get('label'), action.get('cls'))

    @staticmethod
    def ckey(action):
        f = action.get('f') or [0, 0, 0, 0]
        return (action.get('label'), action.get('cls'), round(f[0] / 8), round(f[1] / 8))

    def gkey(self, action):
        """the name of a bar item across screens: a real tab button by its label; a hand-made bottom bar's item by where it is
        (T3 Code's tab buttons have no label on the first screen and one on the others)"""
        f = action.get('f') or [0, 0, 0, 0]
        cls = str(action.get('cls'))
        if action.get('label') and ('TabB' in cls or 'UITabButton' in cls):
            return (action['label'], cls)
        if f[3] and f[1] + f[3] / 2.0 > self.screen_h - 95:
            return ('@bar', round((f[0] + f[2] / 2.0) / 8), round((f[1] + f[3] / 2.0) / 8))
        return (action.get('label'), cls) if action.get('label') else ('', cls, round(f[0] / 8), round(f[1] / 8))

    def act(self, action, nodes):
        if action.get('kind') == 'swipe':
            return self.verb('swipe', *(action['xy'] + ['--duration', 300, '--settle-timeout', 4]))
        return self.tap(action, nodes)

    def tap(self, action, nodes):
        n = find_node(nodes, action)
        if n is None and action.get('global') and action['label'] != '@bar':
            return {'ok': False, 'error': 'not-found'}   # the tab-bar item is not on this screen after all
        c = (n.get('c') if n else None) or action['c']
        return self.verb('tap', c[0], c[1], '--settle-timeout', 6)

    def learn(self, frm, to, action):
        """one walked transition goes into the graph; a tab-bar item is remembered as going to its screen from anywhere"""
        if frm is None or to is None or frm['id'] == to['id']:
            return
        self.edges.setdefault(frm['id'], {})[to['id']] = action
        if action.get('kind', 'tap') != 'tap' or action.get('how') or action.get('cls') == 'outside':
            return   # only the crawl's own taps teach tab-bar items; a Close or Done that led somewhere does not
        key = self.gkey(action)
        f = action.get('f') or [0, 0, 0, 0]
        if f[1] + f[3] / 2.0 < 110 or f[1] + f[3] / 2.0 > self.screen_h - 95:
            seen = self.seen_ctl.setdefault(self.ckey(action), {})
            seen[frm['id']] = to['id']
            if len(seen) >= 2 and len(set(seen.values())) == 1:
                self.pred[self.ckey(action)] = to['id']
            elif len(set(seen.values())) > 1:
                self.pred[self.ckey(action)] = None
        if 'TabB' in action['cls'] or 'UITabButton' in action['cls']:
            self.globals[key] = to['id']
        elif f[1] + f[3] / 2.0 > self.screen_h - 95:   # a hand-made tab bar: believed after two screens agree
            seen = self.seen_bar.setdefault(key, {})
            seen[frm['id']] = to['id']
            if len(seen) >= 2 and len(set(seen.values())) == 1:
                self.globals[key] = to['id']
            elif len(set(seen.values())) > 1:
                self.globals.pop(key, None)

    def hops(self, sid):
        """what the graph says leaves screen sid: walked edges, tab-bar items it shows, and one untried 'return' to its parent"""
        sc = self.screens[sid]
        out = dict(self.edges.get(sid, {}))
        for key, to in self.globals.items():
            # without a hit test a sheet's tree still lists the tab bar under it: tab items are not trusted on an overlay
            if key in sc['_btn'] and to != sid and to not in out and (self.hit or sc.get('overlay_of') is None):
                out[to] = {'kind': 'tap', 'label': key[0], 'cls': key[1], 'global': True, 'c': [key[1] * 8, key[2] * 8] if key[0] == '@bar' else [0, 0]}
        if sc.get('parent') is not None and sc['parent'] not in out and not sc.get('no_return'):
            out[sc['parent']] = {'kind': 'return'}
        return {to: a for to, a in out.items() if (sid, self.akey(a)) not in self.dead}

    def route(self, a, b, limit=6):
        """the actions from known screen a to screen b along the graph (at most `limit`), or None"""
        seen, queue = {a}, collections.deque([(a, [])])
        while queue:
            at, path = queue.popleft()
            if at == b:
                return path
            if len(path) >= limit:
                continue
            for to, action in self.hops(at).items():
                if to not in seen:
                    seen.add(to)
                    queue.append((to, path + [(to, action)]))
        return None

    def returns(self, obs, here):
        """ways off the screen in obs, cheapest first: [(how, action)]. A way that did nothing here before is left out."""
        nodes = [n for n in obs['nodes'] if not n.get('_cov')]
        out = []
        btn = {}
        for n in nodes:
            if n.get('button') or n.get('label') == 'dismiss popup':
                btn.setdefault(str(n.get('label') or ''), n)
        overlay = keyboard_up(obs['nodes']) or (here is not None and here.get('overlay_of') is not None) or any(n.get('_cov') for n in obs['nodes'])
        dismiss = [d for d in DISMISS if d in btn]
        backs = [n for n in nodes if n.get('button') and (n.get('id') == 'BackButton' or 'BackButton' in str(n.get('cls')) or
                                                           str(n.get('label')) in ('Back', 'Go back', 'back'))]
        if overlay and dismiss:
            out.append(('dismiss', self.as_action(btn[dismiss[0]])))
        if backs:
            out.append(('back-control', self.as_action(sorted(backs, key=lambda n: -n['f'][2])[0])))
        if dismiss and not overlay:
            out.append(('dismiss', self.as_action(btn[dismiss[0]])))
        if overlay:
            out.append(('swipe-down', {'kind': 'swipe', 'label': 'swipe-down', 'cls': '', 'xy': [201, 130, 201, 830]}))
            out.append(('tap-outside', {'kind': 'tap', 'label': '', 'cls': 'outside', 'c': [201, 70]}))
        if not backs and not overlay:   # the blind left-edge swipe costs 6 s when nothing answers it: never over a sheet
            out.append(('edge-swipe', {'kind': 'back', 'label': 'back', 'cls': ''}))
        sid = here['id'] if here is not None else None
        return [(how, a) for how, a in out if (sid, self.akey(a)) not in self.dead]

    @staticmethod
    def as_action(n):
        f = n['f']
        return {'kind': 'tap', 'label': str(n.get('label') or ''), 'cls': str(n.get('cls')), 'f': f,
                'c': [round(v, 1) for v in (n.get('c') or [f[0] + f[2] / 2, f[1] + f[3] / 2])]}

    def do(self, action, obs):
        kind = action.get('kind', 'tap')
        if kind == 'swipe':
            r = self.verb('swipe', *(action['xy'] + ['--duration', 250, '--settle-timeout', 3]))
        elif kind == 'back':
            r = self.verb('back', '--timeout', 1.5)
        elif action.get('cls') == 'outside':
            r = self.verb('tap', action['c'][0], action['c'][1], '--settle-timeout', 3)
        else:
            r = self.tap(action, obs['nodes'])
        return self.read(r.get('settled'))

    def hop(self, obs, here, action, how, want=None):
        """one move off `here`; the transition it really made goes into the graph. Returns (obs, the known screen now on)."""
        t = self.clock()
        new = self.do(action, obs)
        now = self.known(new['sig'])
        moved = not same_screen(obs['sig'], new['sig'])
        self.moves[how] += 1
        self.steps.append({'kind': 'move', 'how': how, 'from': here['id'] if here is not None else self.title(obs['nodes']) or '?',
                           'to': now['id'] if now is not None else None,
                           'label': action.get('label'), 'ok': moved, 's': round(self.clock() - t, 2), 't_s': round(self.clock() - self.t0, 1)})
        if here is not None:
            if not moved or (want is not None and (now is None or now['id'] != want)):
                self.dead.add((here['id'], self.akey(action)))   # the graph was wrong here: not asked again
                if action.get('global') and now is not None and moved:
                    self.globals.pop(self.gkey(action) if action.get('f') else (action['label'], action['cls']), None)
                    self.globals.pop(('@bar', round(action['c'][0] / 8), round(action['c'][1] / 8)), None)
            if moved and now is not None:
                self.learn(here, now, dict(action, how=how))
                if how != 'route' and here.get('return') is None:
                    here['return'] = {'how': how, 'label': action.get('label'), 'to': now['id']}   # this screen's way back, kept
        return new, now

    def move_to(self, target, obs):
        """from the screen in obs to `target` without a relaunch: along the graph, else one step back at a time (dismiss, the
        back control, swipe down, tap outside) until the graph knows the way. None when lost."""
        tries, blind = 0, set()   # blind: ways already tried from a screen the graph does not know
        while tries < 8 and self.budget.time_left() > -60:
            here = self.known(obs['sig'])
            if here is not None and here['id'] == target['id']:
                return obs
            if obs['gone']:
                return None
            tries += 1
            path = self.route(here['id'], target['id']) if here is not None else None
            if path and path[0][1].get('kind') != 'return':
                obs, _ = self.hop(obs, here, path[0][1], 'route', want=path[0][0])
                continue
            ways = [w for w in self.returns(obs, here) if here is not None or self.akey(w[1]) not in blind]
            if here is None and ways:
                blind.add(self.akey(ways[0][1]))
            if not ways:
                if here is not None:
                    here['no_return'] = True
                return None
            if here is not None and path is None and here.get('parent') is None and not here.get('overlay_of'):
                return None   # the first screen, or one with no way back known to lead anywhere: lost
            obs, now = self.hop(obs, here, ways[0][1], ways[0][0])
        return None

    def ensure_signed_in(self):
        if not self.sign_in:
            return True
        if self.verb('find', self.signed_in, quiet=True).get('ok'):
            return True
        flow = self.verb(*self.sign_in, quiet=True, timeout=120)
        self.sign_in_failed = not (flow.get('ok') and self.verb('find', self.signed_in, '--wait', 10, quiet=True).get('ok'))
        if self.sign_in_failed:
            self.finding('sign-in-failed', 'high', None, 'The sign-in flow did not reach the signed-in screen.', {})
        return not self.sign_in_failed

    def replay(self, target):
        """lost: relaunch (or a fresh start, when the crawl began from cleared state) and walk the graph or the taps again"""
        self.relaunches += 1
        if self.clear_state and self.up_argv:
            self.verb('down')
            r = self.verb(*self.up_argv, timeout=900)
        else:
            r = self.verb('relaunch', timeout=180)
        if not r.get('ok') or not self.ensure_signed_in():
            return None
        obs = self.read()
        got = self.move_to(target, obs) if self.known(obs['sig']) is not None and target['path'] else None
        if got is not None:
            return got
        if got is None and target['path']:
            obs = self.read()
            if self.known(obs['sig']) is not self.screens[0]:
                r = self.verb('relaunch', timeout=180)
                if not r.get('ok') or not self.ensure_signed_in():
                    return None
                obs = self.read()
        for action in target['path']:
            self.act(action, obs['nodes'])
            obs = self.read()
        if same_screen(target['_sig'], obs['sig']):
            return obs
        if not target.get('lost') and not self.clear_state:
            target['lost'] = True
            self.finding('not-reproducible', 'low', target['id'], 'screen %d was not reached again by replaying its %d taps after a relaunch' % (
                target['id'], len(target['path'])), {'path': [a['label'] for a in target['path']]})
        return None

    # -- the crawl -------------------------------------------------------------------------------------------------------
    def open_actions(self, sc):
        if sc.get('done') or sc.get('lost') or sc['depth'] >= self.depth:
            return []
        out = []
        for c in sc['candidates']:
            if c.get('tried'):
                continue
            to = self.globals.get(self.gkey(c)) if c.get('kind') != 'swipe' else None
            if to is None and c['label'] and c.get('kind') != 'swipe':
                to = self.pred.get(self.ckey(c))
            if to is not None:
                c['tried'], c['inferred_to'] = True, to   # a tab-bar item already walked (or this screen's own tab): taken as known
                continue
            out.append(c)
        if not out:
            sc['done'] = True
        return out

    def pick(self, at):
        """where to tap next: the screen we are on while it has something untried (no return to pay), else the nearest one"""
        if at is not None and self.open_actions(at):
            return at
        best = None
        if not any(self.open_actions(sc) for sc in self.screens):
            for sc in self.screens:   # a later pass: the list rows held back, and one scroll down per screen
                if sc.get('lost') or sc['depth'] >= self.depth:
                    continue
                extra = [] if sc.get('twin_of') is not None else [sc['_more'].pop(0) for _ in range(min(6, len(sc.get('_more') or [])))]
                if not sc.get('scrolled') and not sc.get('keyboard') and sc['labels'] >= 8 and (sc['path'][-1].get('kind') != 'swipe' if sc['path'] else True):
                    sc['scrolled'] = True
                    extra.insert(0, {'kind': 'swipe', 'label': 'scroll down', 'cls': 'scroll', 'f': [0, 0, 0, 0], 'c': [201, round(self.screen_h * 0.5)],
                                  'xy': [201, round(self.screen_h * 0.72), 201, round(self.screen_h * 0.3)]})
                if extra:
                    sc['candidates'] += extra
                    sc['done'] = False
        for sc in self.screens:
            if not self.open_actions(sc):
                continue
            path = self.route(at['id'], sc['id']) if at is not None else None
            cost = (len(path) if path is not None else 20 + sc['depth'], sc['depth'], sc['id'])
            if best is None or cost < best[0]:
                best = (cost, sc)
        return best[1] if best else None

    def run(self):
        (self.out / 'screens').mkdir(parents=True, exist_ok=True)
        (self.out / 'crops').mkdir(exist_ok=True)
        argv = ['up', self.app] + (['--scale', self.scale] if self.scale else []) + \
            (['--device-type', self.device_type] if self.device_type else []) + (['--clear-state'] if self.clear_state else []) + \
            ['--minutes', int(self.budget.time_left() / 60) + 8] + self.up_args
        self.up_argv = argv
        up = self.verb(*argv, timeout=900)
        pts = (up.get('device_type') or {}).get('points')
        if isinstance(pts, (list, tuple)) and len(pts) == 2:
            self.screen_w, self.screen_h = float(pts[0]), float(pts[1])
        run = {'app': self.app, 'scale': self.scale, 'up_s': up.get('up_s'), 'ready_by': up.get('ready_by'), 'session': up.get('session'),
               'clear_state': self.clear_state, 'depth': self.depth}
        if not up.get('ok'):
            self.finding('app-gone', 'high', None, 'up failed: %s %s' % (up.get('error'), str(up.get('message'))[:200]), {})
            return self.finish(run, 'up failed')
        if not self.ensure_signed_in():
            return self.finish(run, 'sign-in failed')
        self.logs_since()
        obs = self.read()
        at = self.record_screen(obs, [], None)
        stop, n = None, 0
        while not stop:
            if self.budget.time_left() <= 0:
                stop = 'time budget'
                break
            sc = self.pick(at)
            if sc is None:
                stop = 'every candidate tried'
                break
            if at is None or at['id'] != sc['id']:
                got = self.move_to(sc, obs) or self.replay(sc)
                if self.sign_in_failed:
                    return self.finish(run, 'sign-in failed')
                if got is None:
                    sc['misses'] = sc.get('misses', 0) + 1
                    if sc['misses'] >= 2:
                        sc['lost'] = True
                    obs = self.read()
                    at = self.known(obs['sig'])
                    continue
                obs, at = got, sc
            action = self.open_actions(sc)[0]
            action['tried'] = True
            before = obs
            t = self.act(action, obs['nodes'])
            obs = self.read(t.get('settled'))
            n += 1
            eff = t.get('effect') or {}
            step = {'kind': 'tap', 'from': sc['id'], 'label': action['label'], 'cls': action['cls'], 'c': action['c'],
                    'ok': t.get('ok'), 'effect': {k: eff.get(k) for k in ('screen_changed', 'tree_changed', 'target_hittable', 'covered', 'target')},
                    'tap_s': t.get('_s'), 'settle_ms': t.get('settle_ms'), 'still': obs['settle'].get('still', obs['settle'].get('ok')),
                    't_s': round(self.clock() - self.t0, 1)}
            moved = not same_screen(sc['_sig'], obs['sig'])
            if moved or n % 4 == 0:   # the logs are read when the screen changes and every fourth tap, not on every tap
                errs = self.logs_since()
                if errs:
                    step['log_errors'] = errs[:8]
                    self.finding('log-errors', 'medium', sc['id'], '%d error line%s in the logs by the tap on "%s": %s' % (
                        len(errs), '' if len(errs) == 1 else 's', action['label'][:40], errs[0][:140]), {'lines': errs[:8]}, label=errs[0][:60])
            if obs['gone']:
                step['result'] = 'app gone'
                self.steps.append(step)
                self.finding('app-gone', 'high', sc['id'], 'the app was gone after tapping "%s"' % action['label'][:60], {}, label=action['label'])
                obs = self.replay(sc)
                if self.sign_in_failed:
                    return self.finish(run, 'sign-in failed')
                obs = obs or self.read()
                at = self.known(obs['sig'])
                continue
            if eff.get('covered'):
                self.finding('tap-covered', 'low', sc['id'], '"%s" is covered by another view at its centre' % action['label'][:60],
                             {'target': eff.get('target')}, label=action['label'], f=action['f'])
            if not moved:
                changed = eff.get('screen_changed') or eff.get('tree_changed') or obs['sig'] != before['sig']
                step['result'] = 'same screen, changed' if changed else 'no effect'
                if action.get('kind') == 'swipe':
                    if changed:   # scrolled, still the same screen: back to where its recorded tap points are
                        self.verb('swipe', 201, round(self.screen_h * 0.3), 201, round(self.screen_h * 0.72), '--duration', 300, '--settle-timeout', 4)
                        obs = self.read()
                elif self.is_tab(action):
                    self.globals.setdefault(self.gkey(action), sc['id'])   # a bar item that stays here is this screen's own tab
                elif not changed and not eff.get('covered'):
                    self.finding('tap-no-effect', 'low', sc['id'], 'tapping "%s" changed nothing' % action['label'][:60], {'tap': action['c']},
                                 label=action['label'], f=action['f'])
                at = sc
            else:
                hit = self.known(obs['sig'])
                if hit:
                    step['result'], step['to'] = 'known screen', hit['id']
                    self.learn(sc, hit, action)
                    at = hit
                elif len(self.screens) >= self.budget.screens:
                    step['result'] = 'new screen, over the screen budget'
                    at = None
                else:
                    new = self.record_screen(obs, sc['path'] + [action], '%d > %s' % (sc['id'], action['label'][:30]), parent=sc)
                    step['result'], step['to'] = 'new screen', new['id']
                    self.learn(sc, new, action)
                    if action.get('kind') == 'swipe':
                        self.edges.setdefault(new['id'], {})[sc['id']] = {'kind': 'swipe', 'label': 'scroll up', 'cls': 'scroll', 'xy': [
                            201, round(self.screen_h * 0.3), 201, round(self.screen_h * 0.72)]}
                    at = new
                if isinstance(t.get('settle_ms'), (int, float)) and t['settle_ms'] > 4000:
                    self.finding('slow-settle', 'low', step.get('to', sc['id']), 'tapping "%s" took %.1f s to settle' % (
                        action['label'][:40], t['settle_ms'] / 1000.0), {'settle_ms': t['settle_ms']}, label=action['label'])
            self.steps.append(step)
        return self.finish(run, stop)

    def finish(self, run, stop):
        st = self.verb('stats', '--seconds', 2) if self.screens else {}
        rss1 = (st.get('app') or {}).get('rss_mb')
        if self.rss0 and rss1 and rss1 - self.rss0 > max(200, 0.3 * self.rss0):
            self.finding('memory-growth', 'medium', None, 'app memory grew %d -> %d MB over %d screens' % (self.rss0, rss1, len(self.screens)),
                         {'rss_first_mb': self.rss0, 'rss_last_mb': rss1})
        self.verb('down')
        untried = sum(1 for s in self.screens if not s.get('done'))
        taps = sum(1 for s in self.steps if s.get('kind') == 'tap')
        graph = {str(a): {str(b): {k: v for k, v in act.items() if k in ('kind', 'label', 'how')} for b, act in to.items()} for a, to in self.edges.items()}
        for s in self.screens:
            for k in [k for k in s if k.startswith('_')]:
                s.pop(k)
        ranked = rank(self.findings)
        seconds = round(self.clock() - self.t0, 1)
        out = {'ok': stop != 'sign-in failed', 'explore_version': VERSION, 'run': dict(run, stop=stop, seconds=seconds,
                                                                    relaunches=self.relaunches, rss_first_mb=self.rss0, rss_last_mb=rss1,
                                                                    hit_test=bool(self.hit), step_s=round(seconds / taps, 1) if taps else None,
                                                                    max_depth=max([s['depth'] for s in self.screens] or [0])),
               'budget': {'screens': self.budget.screens, 'per_screen': self.per_screen, 'depth': self.depth},
               'counts': {'screens': len(self.screens), 'screens_not_finished': untried, 'steps': len(self.steps),
                          'taps': taps, 'moves': dict(self.moves), 'findings': len(ranked),
                          'by_detector': dict(collections.Counter(f['detector'] for f in ranked)), 'verbs': dict(self.verbs)},
               'findings': ranked, 'screens': self.screens, 'graph': graph, 'steps': self.steps}
        (self.out / 'explore.json').write_text(json.dumps(out, indent=1))
        try:
            (self.out / 'explore.partial.json').unlink()
        except OSError:
            pass
        (self.out / 'sheet.md').write_text(sheet_md(out))
        (self.out / 'sheet.html').write_text(sheet_html(out))
        return out


def rank(findings):
    """one row per (detector, label) with the screens that show it; ordered by severity class, confidence, spread"""
    merged = collections.OrderedDict()
    for f in findings:
        key = (f['detector'], norm(f.get('label')) if f.get('label') else f['what'][:50])
        if key in merged:
            m = merged[key]
            if f.get('screen') is not None and f['screen'] not in m['screens']:
                m['screens'].append(f['screen'])
            continue
        merged[key] = dict(f, screens=[f['screen']] if f.get('screen') is not None else [])
    out = sorted(merged.values(), key=lambda f: (SEVERITY.get(f['detector'], 9), CONF.get(f['confidence'], 3), -len(f['screens'])))
    for i, f in enumerate(out, 1):
        f['rank'] = i
    return out


# ------------------------------------------------------------------------------------------------------------------ sheets
def sheet_md(o):
    r, c = o['run'], o['counts']
    L = ['# explore: %s%s' % (r['app'], ' at scale %s' % r['scale'] if r.get('scale') else ''), '',
         '%d screens (deepest %s), %d taps in %.0f s, %s s a tap (stop: %s; %d relaunches; returns: %s; hit test: %s). First screen %s s. Memory %s -> %s MB.' % (
             c['screens'], r.get('max_depth'), c['taps'], r['seconds'], r.get('step_s'), r['stop'], r['relaunches'],
             ', '.join('%s %d' % kv for kv in sorted((c.get('moves') or {}).items())) or 'none', 'yes' if r.get('hit_test') else 'no',
             r.get('up_s'), r.get('rss_first_mb'), r.get('rss_last_mb')), '',
         '## Findings (%d)' % c['findings'], '', '| # | Detector | Confidence | Screens | What | Crop |', '|---|---|---|---|---|---|']
    for f in o['findings']:
        L.append('| %d | %s | %s | %s | %s | %s |' % (f['rank'], f['detector'], f['confidence'], ', '.join(str(s) for s in f['screens']) or '-',
                                                    f['what'].replace('|', '/').replace('\n', ' '), f.get('crop') or ''))
    L += ['', '## Screens', '', '| # | Title | Reached by | Labels | Tapped | CPU % | RSS MB | Changes/s | Picture |', '|---|---|---|---|---|---|---|---|---|']
    for s in o['screens']:
        st = s.get('stats') or {}
        L.append('| %d | %s | %s | %d | %d | %s | %s | %s | %s |' % (s['id'], s.get('title') or '', s.get('via') or 'launch', s['labels'],
                                                                 len(s['candidates']), st.get('cpu_pct'), st.get('rss_mb'),
                                                                 st.get('screen_changes_per_s'), s['shot']))
    L += ['', '## Taps', '', '| From | Label | Result | Settle ms |', '|---|---|---|---|']
    for s in o['steps']:
        if s.get('kind') == 'tap':
            L.append('| %s | %s | %s%s | %s |' % (s['from'], s['label'][:40].replace('|', '/').replace('\n', ' '), s.get('result'),
                                               (' -> %s' % s['to']) if 'to' in s else '', s.get('settle_ms')))
    return '\n'.join(L) + '\n'


def sheet_html(o):
    e = html.escape
    r, c = o['run'], o['counts']
    by = collections.defaultdict(list)
    for f in o['findings']:
        for s in f['screens'] or [None]:
            by[s].append(f)
    H = ['<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>explore %s</title>' % e(str(r['app'])),
         '<style>body{font:15px system-ui;margin:16px;background:#fafafa;color:#111}table{border-collapse:collapse}td,th{padding:6px 10px;'
         'text-align:left;vertical-align:top}tr:nth-child(even){background:#f0f0f0}.s{display:flex;gap:16px;margin:20px 0;flex-wrap:wrap}'
         '.s img{width:200px;border-radius:12px;background:#f0f}.c img{max-width:260px;background:#f0f}.high{color:#b00020}.medium{color:#9a5b00}'
         '.low{color:#555}</style>',
         '<h1>explore: %s%s</h1>' % (e(str(r['app'])), ' at scale %s' % r['scale'] if r.get('scale') else ''),
         '<p>%d screens, %d taps in %.0f s (stop: %s). Memory %s to %s MB. Pictures sit on magenta so transparent pixels show.</p>' % (
             c['screens'], c['taps'], r['seconds'], e(str(r['stop'])), r.get('rss_first_mb'), r.get('rss_last_mb')),
         '<h2>Findings</h2><table><tr><th>#</th><th>Detector</th><th>Confidence</th><th>Screens</th><th>What</th><th>Crop</th></tr>']
    for f in o['findings']:
        H.append('<tr><td>%d</td><td>%s</td><td class="%s">%s</td><td>%s</td><td>%s</td><td class="c">%s</td></tr>' % (
            f['rank'], e(f['detector']), f['confidence'], f['confidence'], ', '.join(str(s) for s in f['screens']) or '-', e(f['what']),
            '<img src="%s">' % e(f['crop']) if f.get('crop') else ''))
    H.append('</table><h2>Screens</h2>')
    for s in o['screens']:
        st = s.get('stats') or {}
        H.append('<div class="s"><img src="%s" loading="lazy"><div><b>%d. %s</b><br>reached by: %s<br>%d labels, %d tapped, CPU %s %%, RSS %s MB<ul>%s</ul></div></div>' % (
            e(s['shot']), s['id'], e(s.get('title') or ''), e(s.get('via') or 'launch'), s['labels'], len(s['candidates']), st.get('cpu_pct'),
            st.get('rss_mb'), ''.join('<li class="%s">%s: %s</li>' % (f['confidence'], e(f['detector']), e(f['what'])) for f in by.get(s['id'], []))))
    return '\n'.join(H) + '\n'


# -------------------------------------------------------------------------------------------------------------------- diff
def _fkey(f):
    return (f['detector'], norm(f.get('label')) if f.get('label') else norm(f['what'])[:40])


def diff(a, b, name_a='A', name_b='B'):
    """two crawls: findings only in one, screens reached in one only, and number changes beyond a noise band"""
    sa = [(s, frozenset(tuple(x) for x in s['sig'])) for s in a['screens']]
    sb = [(s, frozenset(tuple(x) for x in s['sig'])) for s in b['screens']]
    pairs, used = [], set()
    for s, sig in sa:
        best = None
        for t, sig2 in sb:
            if t['id'] in used or not same_screen(sig, sig2, 0.7):
                continue
            best = t
            break
        if best:
            used.add(best['id'])
            pairs.append((s, best))
    only_a = [s for s, _ in sa if s['id'] not in {p[0]['id'] for p in pairs}]
    only_b = [t for t, _ in sb if t['id'] not in used]
    fa, fb = {_fkey(f): f for f in a['findings']}, {_fkey(f): f for f in b['findings']}
    slim = lambda f: {k: f.get(k) for k in ('detector', 'confidence', 'screens', 'what', 'crop')}
    numbers = []
    for s, t in pairs:
        x, y = s.get('stats') or {}, t.get('stats') or {}
        for key, band in (('cpu_pct', 15.0), ('rss_mb', 150.0)):
            if isinstance(x.get(key), (int, float)) and isinstance(y.get(key), (int, float)) and abs(x[key] - y[key]) > band:
                numbers.append({'screen_a': s['id'], 'screen_b': t['id'], 'title': s.get('title'), 'what': key, name_a: x[key], name_b: y[key]})
    out = {'ok': True, 'a': name_a, 'b': name_b, 'screens': {name_a: len(sa), name_b: len(sb), 'matched': len(pairs)},
           'only_in_' + name_a: [slim(fa[k]) for k in fa if k not in fb], 'only_in_' + name_b: [slim(fb[k]) for k in fb if k not in fa],
           'in_both': len([k for k in fa if k in fb]),
           'screens_only_in_' + name_a: [{'id': s['id'], 'title': s.get('title'), 'via': s.get('via')} for s in only_a],
           'screens_only_in_' + name_b: [{'id': s['id'], 'title': s.get('title'), 'via': s.get('via')} for s in only_b],
           'numbers': numbers,
           'first_screen_s': {name_a: a['run'].get('up_s'), name_b: b['run'].get('up_s')}}
    return out


def diff_md(d):
    a, b = d['a'], d['b']
    L = ['# explore diff: %s against %s' % (a, b), '',
         'Screens: %d in %s, %d in %s, %d matched. Findings in both: %d.' % (d['screens'][a], a, d['screens'][b], b, d['screens']['matched'], d['in_both']), '']
    for name in (a, b):
        rows = d['only_in_' + name]
        L += ['## Findings only in %s (%d)' % (name, len(rows)), ''] + ['- %s (%s, screens %s): %s' % (
            f['detector'], f['confidence'], f['screens'], f['what']) for f in rows] + ['']
        rows = d['screens_only_in_' + name]
        L += ['## Screens reached only in %s (%d)' % (name, len(rows)), ''] + ['- %d "%s" via %s' % (s['id'], s['title'], s['via']) for s in rows] + ['']
    L += ['## Numbers that differ', ''] + ['- screen "%s": %s %s vs %s' % (n['title'], n['what'], n[a], n[b]) for n in d['numbers']]
    return '\n'.join(L) + '\n'


# ------------------------------------------------------------------------------------------------------------------- board
KINDS = {'holes': 'transparent pixels in the frame', 'error-text': 'an error the app shows on its own screen',
         'log-errors': 'error lines in the logs', 'app-gone': 'the app exited or did not start', 'blurred-text': 'text drawn soft',
         'never-settles': 'a screen that never stops changing', 'alert-left': 'a system alert left on screen',
         'memory-growth': 'memory grew over the crawl', 'slow-settle': 'a tap that took over 4 s to settle',
         'tap-no-effect': 'a tap that changed nothing', 'tap-covered': 'a control covered at its centre',
         'not-reproducible': 'a screen not reached again after a relaunch', 'verb-fault': 'a frostline verb failed',
         'net-failures': 'connections that timed out or were reset'}


def kind_of(f, screen_h=874.0):
    """the cluster a finding belongs to across apps"""
    d = f['detector']
    if d in ('empty-button', 'text-not-drawn'):
        fr = f.get('f') or [0, 200, 0, 0]
        mid = fr[1] + fr[3] / 2.0
        where = 'tab bar' if mid > screen_h - 95 else 'navigation bar' if mid < 110 else 'content'
        return '%s in the %s' % ('a control drawn empty' if d == 'empty-button' else 'text in the tree but not drawn', where)
    return KINDS.get(d, d)


def board(named):
    """[(name, crawl)] -> one ranking across apps and the findings clustered by kind"""
    apps, rows = [], []
    for name, o in named:
        r, c = o['run'], o['counts']
        apps.append({'app': name, 'screens': c['screens'], 'taps': c['taps'], 'seconds': r['seconds'], 'step_s': r.get('step_s'),
                     'relaunches': r['relaunches'], 'max_depth': r.get('max_depth'), 'stop': r['stop'], 'up_s': r.get('up_s'),
                     'hit_test': r.get('hit_test'), 'findings': c['findings'], 'by_detector': c['by_detector'],
                     'rss_mb': [r.get('rss_first_mb'), r.get('rss_last_mb')]})
        for f in o['findings']:
            rows.append(dict({k: f.get(k) for k in ('detector', 'confidence', 'screens', 'what', 'crop', 'label', 'f')}, app=name, kind=kind_of(f)))
    rows.sort(key=lambda f: (SEVERITY.get(f['detector'], 9), CONF.get(f['confidence'], 3), -len(f['screens'] or [])))
    for i, f in enumerate(rows, 1):
        f['rank'] = i
    clusters = collections.OrderedDict()
    for f in rows:
        c = clusters.setdefault(f['kind'], {'kind': f['kind'], 'findings': 0, 'apps': [], 'examples': []})
        c['findings'] += 1
        if f['app'] not in c['apps']:
            c['apps'].append(f['app'])
            if len(c['examples']) < 4:
                c['examples'].append({'app': f['app'], 'rank': f['rank'], 'what': f['what'], 'crop': f.get('crop'), 'screens': f['screens']})
    return {'ok': True, 'apps': apps, 'findings': rows, 'clusters': sorted(clusters.values(), key=lambda c: (-len(c['apps']), -c['findings']))}


def board_md(b, top=40):
    cell = lambda v: str(v).replace('|', '/').replace('\n', ' ')
    L = ['# explore board: %d apps, %d findings' % (len(b['apps']), len(b['findings'])), '', '## Clusters', '',
         '| Kind | Apps | Findings | Which apps | Example |', '|---|---|---|---|---|']
    for c in b['clusters']:
        e = c['examples'][0]
        L.append('| %s | %d | %d | %s | %s: %s |' % (c['kind'], len(c['apps']), c['findings'], ', '.join(c['apps'][:12]), e['app'], cell(e['what'])[:110]))
    L += ['', '## Findings ranked across apps (top %d)' % top, '', '| # | App | Detector | Confidence | Screens | What | Crop |', '|---|---|---|---|---|---|---|']
    for f in b['findings'][:top]:
        L.append('| %d | %s | %s | %s | %s | %s | %s |' % (f['rank'], f['app'], f['detector'], f['confidence'],
                                                         ', '.join(str(x) for x in f['screens'] or []) or '-', cell(f['what'])[:150], f.get('crop') or ''))
    L += ['', '## Per app', '', '| App | Screens | Deepest | Taps | s a tap | Relaunches | First screen s | Stop | Findings |', '|---|---|---|---|---|---|---|---|---|']
    for a in b['apps']:
        L.append('| %s | %d | %s | %d | %s | %d | %s | %s | %s |' % (a['app'], a['screens'], a['max_depth'], a['taps'], a['step_s'], a['relaunches'], a['up_s'],
                                                                 a['stop'], ', '.join('%s %d' % kv for kv in sorted(a['by_detector'].items())) or 'none'))
    return '\n'.join(L) + '\n'


def read_report(
    a: argparse.Namespace,
    read_crawl: Callable[[str], dict],
    fail: Callable[..., Exception],
    stage_output: Callable[[Path], None],
) -> dict:
    """Read previously saved crawl evidence through the caller's reader."""
    if a.app == 'diff':
        if len(a.more) != 2:
            raise fail('usage', 'frostline explore diff A B: two explore output directories (or their explore.json)',
                       next='frostline explore diff /tmp/x3 /tmp/x1')
        docs = []
        for d in a.more:
            try:
                docs.append(read_crawl(d))
            except (OSError, ValueError):
                raise fail('not-found', f'no crawl at {d}', next=f'frostline explore APP --out {d}') from None
        names = [x.strip() for x in (a.names or 'A,B').split(',')][:2]
        r = diff(docs[0], docs[1], *names)
        r['markdown'] = diff_md(r)
        if a.out:
            stage_output(Path(a.out).resolve())
            Path(a.out).mkdir(parents=True, exist_ok=True)
            (Path(a.out) / 'diff.json').write_text(json.dumps(r, indent=1))
            (Path(a.out) / 'diff.md').write_text(r['markdown'])
        return r
    if a.app == 'board':   # lab 5 r15: many crawls, one ranking across apps and the findings clustered by kind
        named = []
        for d in a.more:
            f = Path(d)
            f = f / 'explore.json' if f.is_dir() else f
            try:
                named.append((f.parent.name, read_crawl(d)))
            except (OSError, ValueError):
                continue   # a crawl that left no explore.json (stopped from outside) is not in the board
        if not named:
            raise fail('usage', 'frostline explore board DIR [DIR ...]: explore output directories', next='frostline explore board /tmp/x/*')
        r = board(named)
        r['markdown'] = board_md(r)
        if a.out:
            stage_output(Path(a.out).resolve())
            Path(a.out).mkdir(parents=True, exist_ok=True)
            (Path(a.out) / 'board.json').write_text(json.dumps(r, indent=1))
            (Path(a.out) / 'board.md').write_text(r['markdown'])
            return {'ok': True, 'out': a.out, 'apps': len(r['apps']), 'findings': len(r['findings']), 'clusters': r['clusters'][:8]}
        return r
    raise fail('usage', 'explore takes diff or board for saved crawl evidence')
