#!/usr/bin/env python3
"""diffsmoke.py: the differential smoke runner, Mac vs Frostline (lab 4 L4-0153; wave 6, efficiency plan 11-11).

One generic smoke flow per app (apps/wave6/PLAN.md "Smoke flow"), run untuned on Frostline; every screenshot step is compared
with the Mac's screenshot and tree of the same step. A step counts only if both match:
  image  layout-level SSIM >= IMG_T (grey, 1x points, status bar and home indicator masked, half scale, blurred)
  tree   recall of the Mac's on-screen labels in Frostline's look --raw >= TREE_T (n/a when the Mac step has < 3 labels)
Each app gets one primary failure signature (the first failure in pipeline order: build -> install/launch -> first frame ->
flow -> diff) and at most one secondary; signatures cluster across apps.

  diffsmoke.py stamp   APPDIR [--out FLOW.json]               write the app's smoke flow (Mac flow.json if it has one, else the
                                                               plan's template, labels filled from the Mac's first-screen tree)
  diffsmoke.py run     APPDIR --out DIR [--bundle X.app] [--cli FL] [--device dK] [--work DIR]
                                                               unpack app.tar.gz, stamp, `run.py --flow`, compare, write
                                                               DIR/<app>.diffsmoke.json
  diffsmoke.py compare --mac APPDIR/mac --linux RUN/<name> [--canvas]   compare one finished flow run (JSON to stdout)
  diffsmoke.py batch   apps/wave6 --out DIR [--only A,B] [--cli FL]      every complete app with no result yet, one at a time
  diffsmoke.py report  --root apps/wave6 --results DIR [DIR...]         RESULTS.md + CLUSTERS.md from every *.diffsmoke.json
  diffsmoke.py rescore DIR/*.diffsmoke.json --apps apps/wave6           re-score kept runs under the current rules
  diffsmoke.py pair    MAC.png LINUX.png [--mac-tree T] [--linux-tree T]  score one pair (calibration)

APPDIR = apps/wave6/<app>/ as the Mac ships it: app.tar.gz, BUILD.md, mac/ (step shots NN*.png, trees NN*.txt = XCUITest
debugDescription or NN*.json, notes). Steps pair by their two-digit number (Mac `step02.png` or `02-tab-2.png` = Frostline
`02-tab-2`). Needs Pillow + numpy.
"""
import argparse
import copy
import glob
import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent            # scoreboard/tools
SB = HERE.parent                                  # scoreboard
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import device_size  # noqa: E402
W1, H1 = device_size.DEFAULT                       # points; the scoreboard's screenshots are 1x; compare() takes the Mac set's size
TOP_PT, BOTTOM_PT = 54, 34                        # status bar + island; home indicator: masked in every image score

# ---- thresholds (calibrated on lab 4, t54: see AGENT-INTERFACE.md "diffsmoke" and PERF turn 54) -------------------------
IMG_T = 0.60          # layout SSIM: same screen >= this
CANVAS_T = 0.50       # games/engine canvases (animated; no labels): coarse SSIM at 1/8 scale; weak (cross-app pairs reach 0.70)
TREE_T = 0.50         # Mac label recall
AX_IMG_T = 0.85      # a tree miss on a screen that looks the same (SSIM >= this) is an accessibility gap: ax:missing:<label>
TREE_MIN_LABELS = 3   # fewer Mac labels: the tree check is n/a (canvases, image-only screens)
BLANK_DOM = 0.985     # one quantised colour covers this share of the frame below the status bar: blank

TEMPLATE_STEPS = [
    {"screenshot": "00-first"}, {"ui_tree": "00-first"},
    {"tap_any": ["Allow", "Don’t Allow", "Not Now", "OK"], "wait": 4, "optional": True},
    {"tap_any": ["@ONBOARD", "Skip", "Continue", "Get Started", "Not Now", "Close", "close"], "wait": 4, "optional": True},
    {"wait_stable": 700, "optional": True}, {"screenshot": "01-after-onboarding"}, {"ui_tree": "01-after-onboarding"},
    {"tap_label": "@TAB2", "exact": True, "wait": 5, "optional": True},
    {"wait_stable": 700, "optional": True}, {"screenshot": "02-tab-2"}, {"ui_tree": "02-tab-2"},
    {"tap_label": "@ROW1", "wait": 5, "optional": True},
    {"tap": [201, 260], "optional": True, "note": "fallback when the label step is skipped: the first row area", "@FALLBACK": True},
    {"wait_stable": 700, "optional": True}, {"screenshot": "03-row-1"}, {"ui_tree": "03-row-1"},
    {"back": True, "optional": True},
    {"wait_stable": 700, "optional": True}, {"screenshot": "04-back"}, {"ui_tree": "04-back"},
    {"tap_label": "@TAB1", "exact": True, "wait": 5, "optional": True},
    {"wait_stable": 700, "optional": True}, {"screenshot": "05-tab-1"}, {"ui_tree": "05-tab-1"},
    {"alive": True}]
CANVAS_STEPS = [   # PLAN variant "games and engine canvases": centre, then lower third, inside a recording; waits, not wait_stable
    {"screenshot": "00-first"}, {"ui_tree": "00-first"},
    {"tap_any": ["Allow", "Don’t Allow", "Not Now", "OK"], "wait": 4, "optional": True},
    {"wait": 3}, {"screenshot": "01-after-onboarding"}, {"ui_tree": "01-after-onboarding"},
    {"record_start": "smoke", "seconds": 20},
    {"tap": [201, 437], "optional": True}, {"wait": 3}, {"screenshot": "02-tab-2"}, {"ui_tree": "02-tab-2"},
    {"tap": [201, 700], "optional": True}, {"wait": 3}, {"screenshot": "03-row-1"}, {"ui_tree": "03-row-1"},
    {"record_stop": "smoke", "min_new_frames": 2},
    {"alive": True}]
RULES = ('v7: image AND tree; tree = chrome labels always, content labels unless the image is near-identical (>= 0.85); keyboard and its intro sheet '
         'excluded; replay waits for the Mac-appeared control; a Mac press replays the point the Mac logged (t54); v7: a Mac back replays '
         'agent-device\'s literal back (the tap it made on the Mac\'s screen), the mac-back caveat only for runs that used frostline key back (t55); '
         'v7.1: a Mac swipe replays agent-device\'s path, 100 ms move + hold (default 100 ms) + lift, as multitouch at 8 ms frames (t92); '
         'v7.2: that path is played with XCTest semantics (one eased move over the whole time, 60 Hz; lab 2 #643, t93)')
TEMPLATE_NOS = {'00', '01', '02', '03', '04', '05'}
CANVAS_IDS = {'S1', 'S2', 'R7'}   # plus every G-row (PLAN: "Games and engine canvases (G-rows, R7, S1, S2)")


# ---- the plan's registry ----------------------------------------------------------------------------------------------
def plan_registry(root):
    """{id: {id, name, repo, family, internal}} from apps/wave6/PLAN.md's app tables"""
    reg, fam = {}, None
    p = Path(root) / 'PLAN.md'
    if not p.exists():
        return reg
    for line in p.read_text().splitlines():
        if line.startswith('## '):   # app tables live under "## The apps" only (the results-table example repeats S1)
            fam = None
        m = re.match(r'### [A-Z]\. (.+?) \(\d+\)', line)
        if m:
            fam = m.group(1)
            continue
        m = re.match(r'\| ([A-Z]\d+) \| ([^|]+?) \| ([^|]+?) \|', line)
        if m and fam:
            reg[m.group(1)] = {'id': m.group(1), 'name': m.group(2).strip(), 'repo': m.group(3).strip(), 'family': fam,
                               'internal': 'internal-only' in line}
    return reg


def slug(x):
    return re.sub(r'[^a-z0-9]+', '', x.lower())


def plan_entry(reg, app_dir):
    """match apps/wave6/<dir> to its PLAN row: an id prefix (s1-inferno, S1_...), else the name or repo name"""
    d = Path(app_dir).name
    m = re.match(r'([A-Za-z]\d+)(?:[-_ ]|$)', d)
    if m and m.group(1).upper() in reg:
        return reg[m.group(1).upper()]
    sd = slug(d)
    for e in reg.values():
        names = {slug(e['name']), slug(e['repo'].split('/')[-1]), slug(e['name'].split(' (')[0])}
        if sd in names or any(n and (n.startswith(sd) or sd.startswith(n)) for n in names if len(n) >= 4):
            return e
    return {'id': '?', 'name': d, 'repo': '?', 'family': '?', 'internal': False}


def is_canvas(e):
    return e.get('id', '?')[:1] == 'G' or e.get('id') in CANVAS_IDS


def mac_results(root):
    """apps/wave6/mac-results.tsv rows keyed by every app-ish column value (slugged); the header names the columns"""
    p = Path(root) / 'mac-results.tsv'
    out = {}
    if not p.exists():
        return out
    lines = [x for x in p.read_text().splitlines() if x.strip() and not x.startswith('#')]
    if not lines:
        return out
    head = [h.strip().lower() for h in lines[0].split('\t')]
    for ln in lines[1:]:
        row = dict(zip(head, [c.strip() for c in ln.split('\t')]))
        for k in ('app', 'dir', 'id', 'name', 'slug'):
            if row.get(k):
                out[slug(row[k])] = row
    return out


def mac_row(mr, app_dir, e):
    rf = Path(app_dir) / 'mac-results.row'   # the Mac's own row: app, family, build, signing, minutes, first screen, verdict
    if rf.exists():
        c = rf.read_text(errors='replace').rstrip('\n').split('\t')
        if len(c) >= 3:
            return {'app': c[0], 'family': c[1] if len(c) > 1 else '', 'build': c[2], 'signing': c[3] if len(c) > 3 else '',
                    'first_screen': c[5] if len(c) > 5 else '', 'verdict': c[6] if len(c) > 6 else ''}
    for k in (Path(app_dir).name, e.get('id', ''), e.get('name', '')):
        if slug(k) in mr:
            return mr[slug(k)]
    return None


def mac_failed(row):
    """the Mac's own verdict: build failed, or the Mac run failed (mac-limited)"""
    if not row:
        return None
    txt = ' '.join('%s=%s' % (k, v) for k, v in row.items()).lower()
    for k in ('build', 'build_ok', 'build_status', 'status', 'result'):
        v = (row.get(k) or '').lower()
        if v.startswith(('fail', 'build:', 'error')):
            return 'build:' + (row.get('stage') or row.get('build_stage') or v.split(':', 1)[-1] or 'failed').strip()
    vd = (row.get('verdict') or row.get('note') or '').lower()
    m = re.match(r'\s*(mac:[\w-]+)', vd)
    if m:   # the Mac's own signature (mac-results: "mac:crash-at-launch — SIGABRT @…")
        return m.group(1)
    if vd and not vd.startswith('usable') and re.search(r'\b(crash\w*|blank|not usable|hang\w*|stuck)\b', vd):
        return 'mac:' + re.search(r'\b(crash\w*|blank|not usable|hang\w*|stuck)\b', vd).group(1).replace(' ', '-')
    for k in ('mac_valid', 'mac', 'run', 'launch'):
        v = (row.get(k) or '').lower()
        if v in ('no', 'false', '0', 'x', '✗') or v.startswith(('mac:', 'crash', 'fail')):
            return 'mac:' + (v.split(':', 1)[-1] if ':' in v else 'invalid')
    if 'build:' in txt and 'build:ok' not in txt:
        return 'build:' + re.search(r'build:([\w-]+)', txt).group(1)
    return None


# ---- trees ------------------------------------------------------------------------------------------------------------
XC_LINE = re.compile(r"^(\s*)(?:→)?([A-Za-z]+), 0x[0-9a-f]+(?:, \{\{([-\d.]+), ([-\d.]+)\}, \{([-\d.]+), ([-\d.]+)\}\})?(.*)$")
XC_ATTR = {k: re.compile(r"%s: '(.*?)'(?=, [A-Za-z]+(?:: |,|$)|, (?:Selected|Disabled|Focused)|$)" % k)
           for k in ('identifier', 'label', 'value', 'placeholderValue')}


def parse_xcui(text):
    """XCUITest debugDescription -> [{type, f: [x, y, w, h], label, identifier, value, depth}]"""
    nodes = []
    for ln in text.splitlines():
        m = XC_LINE.match(ln)
        if not m or m.group(2) in ('Attributes', 'Element', 'Path', 'Query'):
            continue
        n = {'type': m.group(2), 'depth': len(m.group(1))}
        if m.group(3) is not None:
            n['f'] = [float(m.group(i)) for i in (3, 4, 5, 6)]
        rest = m.group(7) or ''
        for k, rx in XC_ATTR.items():
            a = rx.search(rest)
            if a:
                n[k] = a.group(1)
        nodes.append(n)
    return nodes


AD_LINE = re.compile(r'^\s*@e(\d+)(?:~\S+)?\s+\[([\w-]+)\](?:\s+"(.*)")?\s*$')


def parse_agent(text):
    """agent-device snapshot (`@eN [role] "label"`, the Mac's per-step snap-NN-*.txt) -> nodes; the first node is the app itself"""
    nodes = []
    for ln in text.splitlines():
        m = AD_LINE.match(ln)
        if not m:
            continue
        if not nodes and m.group(2) in ('other', 'application'):
            nodes.append({'type': 'Application', 'label': m.group(3)})
            continue
        nodes.append({'type': m.group(2), 'label': m.group(3) or '', 'depth': len(ln) - len(ln.lstrip())})
    return nodes


def agent_json_nodes(raw):
    """lab 4 L4-0203 (wave 7): agent-device `snapshot --json` ({success, data: {nodes: [{type, label, rect, ...}]}}), the Mac's
    snap-NN-*.json -> nodes with frames; the first node (the application) is typed Application, as parse_agent does. Before
    this the .json sorted ahead of the .txt twin and loaded as no labels, so every wave 7 step was scored on the image alone."""
    nodes = []
    for i, n in enumerate(raw):
        if not isinstance(n, dict):
            continue
        r = n.get('rect') or {}
        node = {'type': 'Application' if i == 0 and (n.get('subrole') == 'UIApplication' or n.get('type') == 'Application')
                else (n.get('type') or ''), 'label': n.get('label') or n.get('value') or '', 'depth': n.get('depth', 0)}
        if all(k in r for k in ('x', 'y', 'width', 'height')):
            node['f'] = [r['x'], r['y'], r['width'], r['height']]
        if n.get('identifier'):
            node['id'] = n['identifier']
        nodes.append(node)
    return nodes


def load_tree(path):
    """a Mac (.txt XCUITest dump or .json nodes) or Frostline (.tree.json / usable.full.json) tree -> node list"""
    if not path or not Path(path).exists():
        return None
    t = Path(path).read_text(errors='replace')
    if path.endswith('.json'):
        try:
            d = json.loads(t)
        except ValueError:
            return None
        if isinstance(d, dict) and isinstance(d.get('data'), dict) and isinstance(d['data'].get('nodes'), list):
            return agent_json_nodes(d['data']['nodes'])
        return d.get('nodes') if isinstance(d, dict) else d
    if re.search(r'^\s*@e\d+', t, re.M):
        return parse_agent(t)
    return parse_xcui(t)


# the system keyboard and its one-time intro sheet: in the Mac's snapshot, outside the app's own tree on Frostline (t54: S5, U1)
KEYBOARD = {'dictate', 'emoji', 'next keyboard', 'shift', 'delete', 'return', 'space', 'more', '123', 'abc', '#+=', 'globe',
            'hide keyboard', 'inputview', 'typing predictions', 'uicontinuouspathintroductionview', 'keyboard', 'predictive',
            'speed up your typing by sliding your finger across the letters to compose a word.',
            'speed up your typing by sliding your finger across the letters to compose a word', 'type english and hindi',
            'tap to switch scripts.', 'tap to switch scripts',
            # lab 4 L4-0203 (wave 7, Xcode 27.2 Mac): the bilingual keyboard intro card, one label over two lines
            'type both languages on the same keyboard. tap to switch scripts.', 'type both languages on the same keyboard.'}
KEYBOARD_INTRO = {'speed up your typing by sliding your finger across the letters to compose a word.', 'type english and hindi',
                  'speed up your typing by sliding your finger across the letters to compose a word',
                  'type both languages on the same keyboard. tap to switch scripts.', 'type both languages on the same keyboard.'}
CLOCK = re.compile(r'^\s*\d{1,2}:\d{2}(\s*[AP]M)?\s*$|^\s*\d+\s*%\s*$')
NOISE = re.compile(r'^_Tt|^[A-Z][A-Za-z]+(View|Controller|Hosting)\b|^UI[A-Z]|^\W*$')
FOLD = str.maketrans({'‘': "'", '’': "'", '“': '"', '”': '"', ' ': ' ', '…': '...'})

# lab 2 t61 (C166): calendar dates compare in one order. A simulator takes its region from the host Mac, so a Mac on a day-first
# region labels a date "Sunday, 1 November" where Frostline's en_US device says "Sunday, November 1" (MEASURED W1 Logseq, lab 4
# t67: the calendar popover's 30 date buttons are all in Frostline's look --raw, yet 04-back/05-tab-1 scored recall 0.147 and
# ax:missing:sunday-1-november). Folded labels put the day after the month and drop the comma before a year.
_MONTHS = r'(january|february|march|april|may|june|july|august|september|october|november|december|' \
          r'jan|feb|mar|apr|jun|jul|aug|sep|sept|oct|nov|dec)'
DAY_FIRST = re.compile(r'\b(\d{1,2}) ' + _MONTHS + r'\b')
DAY_YEAR = re.compile(r'\b' + _MONTHS + r' (\d{1,2}),? (\d{4})\b')


def date_order(v):
    """a folded label with English day-first dates as month-first ("sunday, 1 november" -> "sunday, november 1")"""
    if not any(ch.isdigit() for ch in v):
        return v
    return DAY_YEAR.sub(r'\1 \2 \3', DAY_FIRST.sub(r'\2 \1', v))


UNITS = [(re.compile(r'(?<![\w/])(?:km/h|kph|kmh|mph|miles per hour|kilometers per hour|kilometres per hour)(?![\w/])'), '<speed>'),
         (re.compile(r'^([\d.,]*\s?)(?:km|mi|miles?|kilomet(?:er|re)s?)$'), r'\1<dist>'),   # "km", "1km", "12.3 miles"
         (re.compile(r'°\s?[cf]\b'), '<deg>')]


def unit_fold(v):
    """lab 4 L4-0208: a folded label with its measurement units neutral, so a metric Mac (km/h, km) and Frostline's en_US
    (MPH, miles) compare equal (Overland). Whole unit words only; the numbers stay (a converted value still differs)."""
    if not any(u in v for u in ('km', 'mi', 'mph', 'kph', '°')):
        return v
    for rx, rep in UNITS:
        v = rx.sub(rep, v)
    return v


def on_screen(n, size=None):
    size = size or (W1, H1)
    f = n.get('f')
    if not f:
        return True
    cx, cy = f[0] + f[2] / 2, f[1] + f[3] / 2
    w, h = size
    top = 0 if w > h else TOP_PT
    return 0 <= cx <= w and top <= cy <= h and f[2] > 0 and f[3] > 0 and f[2] * f[3] < w * h * 0.95


CHROME = {'button', 'navigationbar', 'tab', 'tabbar', 'toolbar', 'switch', 'link', 'searchfield', 'segmentedcontrol', 'menuitem',
          'menubutton', 'slider', 'textfield', 'securetextfield', 'alert', 'sheet', 'stepper', 'picker', 'toggle', 'checkbox'}


def role_class(n):
    """chrome (controls and bars: the app's own structure) or content (cells, text, images: data that may differ per install)"""
    t = re.sub(r'[^a-z]', '', str(n.get('type') or '').lower())
    if t in CHROME or n.get('button') is True:
        return 'chrome'
    return 'content'


def labels(nodes, size=None):
    """the comparable on-screen labels (folded) -> chrome|content, in tree order; class names, clock/battery and empty strings dropped"""
    size = size or (W1, H1)
    out = {}
    cell = None   # (depth, folded label) of the last cell: what is inside a row is the row's data
    for n in nodes or []:
        if str(n.get('type') or '').lower() in ('application', 'window', 'keyboard', 'key', 'statusbar', 'status-bar'):
            continue
        t = str(n.get('type') or '').lower()
        lab = str(n.get('label') or '').casefold()
        d = n.get('depth', 0)
        if t == 'cell':
            cell = (d, lab)
            in_cell = False
        else:
            in_cell = bool(cell) and ((d > cell[0]) or (cell[1] and lab.startswith(cell[1])))
            if cell and not in_cell:
                cell = None
        if not on_screen(n, size):
            continue
        for k in ('label',):
            v = n.get(k)
            if not v:
                continue
            v = unit_fold(date_order(' '.join(str(v).translate(FOLD).split()).casefold()))   # lab 2 t61 C166, L4-0208
            if len(v) < 2 or CLOCK.match(v) or NOISE.match(str(n.get(k))) or v in KEYBOARD or v.startswith('memoji_'):
                continue
            if out.get(v[:80]) != 'chrome':
                out[v[:80]] = 'content' if (in_cell or t == 'cell') else role_class(n)
    if any((str(n.get('label') or '').casefold().strip() in KEYBOARD_INTRO) for n in nodes or []):
        out.pop('continue', None)   # the keyboard intro sheet's own button
    return out


def recall(mac, lin):
    """share of Mac labels Frostline shows (equal, or one contains the other when both have >= 4 characters)"""
    if not mac:
        return None, []
    miss = []
    for m in mac:   # tree order: the first missing label is the highest on screen
        if m in lin or any(len(m) >= 4 and len(x) >= 4 and (m in x or x in m) for x in lin):
            continue
        miss.append(m)
    return round(1 - len(miss) / len(mac), 3), miss


def split_recall(mac, lin):
    """(chrome recall, chrome missing, n chrome, content recall, content missing, n content)"""
    ch = {k: v for k, v in mac.items() if v == 'chrome'}
    co = {k: v for k, v in mac.items() if v != 'chrome'}
    rc, mc = recall(ch, lin)
    ro, mo = recall(co, lin)
    return rc, mc, len(ch), ro, mo, len(co)


def tab_items(nodes):
    """tab-bar button labels, left to right (XCUITest TabBar subtree, or Frostline buttons in the bottom bar)"""
    out = []
    for i, n in enumerate(nodes or []):
        if n.get('type') == 'TabBar':
            d = n['depth']
            for c in nodes[i + 1:]:
                if c['depth'] <= d:
                    break
                if c.get('type') == 'Button' and c.get('label') and c.get('f'):
                    out.append((c['f'][0], c['label']))
            break
    seen, res = set(), []
    for _, l in sorted(out):
        if l not in seen:
            seen.add(l)
            res.append(l)
    return res


def first_row(nodes):
    """the first list row (a Cell's first label) or else the first content button below the navigation bar"""
    for i, n in enumerate(nodes or []):
        if n.get('type') == 'Cell' and on_screen(n):
            d = n['depth']
            for c in nodes[i + 1:]:
                if c['depth'] <= d:
                    break
                if c.get('label') and c.get('type') in ('StaticText', 'Button', 'Other') and not NOISE.match(c['label']):
                    return c['label']
            if n.get('label'):
                return n['label']
    bars = []
    for i, n in enumerate(nodes or []):
        if n.get('type') in ('TabBar', 'NavigationBar', 'Toolbar'):
            bars.append((n['depth'], i))
    def in_bar(j):
        for d, i in bars:
            if i < j and all(nodes[k]['depth'] > d for k in range(i + 1, j + 1)):
                return True
        return False
    for j, n in enumerate(nodes or []):
        f = n.get('f')
        if n.get('type') == 'Button' and n.get('label') and f and f[1] > 120 and on_screen(n) and not in_bar(j):
            return n['label']
    return None


# ---- images -----------------------------------------------------------------------------------------------------------
def _np():
    import numpy as np
    from PIL import Image, ImageFilter
    return np, Image, ImageFilter


def load_img(path):
    """RGB at 1x points: 402x874 portrait, or 874x402 landscape (iPhone landscape: no status bar)"""
    np, Image, _ = _np()
    im = Image.open(path).convert('RGB')
    size = (H1, W1) if im.size[0] > im.size[1] else (W1, H1)
    return im if im.size == size else im.resize(size, Image.LANCZOS)


def masked(im):
    if im.size[0] > im.size[1]:   # landscape: the home indicator only (bottom 21 pt)
        return im.crop((0, 0, im.size[0], im.size[1] - 21))
    return im.crop((0, TOP_PT, W1, H1 - BOTTOM_PT))


def ssim(a, b, k=7):
    np = _np()[0]
    a, b = np.asarray(a, dtype=np.float64), np.asarray(b, dtype=np.float64)

    def box(x):
        c = np.cumsum(np.cumsum(np.pad(x, ((1, 0), (1, 0))), axis=0), axis=1)
        return (c[k:, k:] - c[:-k, k:] - c[k:, :-k] + c[:-k, :-k]) / (k * k)
    ma, mb = box(a), box(b)
    va, vb, cov = box(a * a) - ma * ma, box(b * b) - mb * mb, box(a * b) - ma * mb
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
    s = ((2 * ma * mb + c1) * (2 * cov + c2)) / ((ma * ma + mb * mb + c1) * (va + vb + c2))
    return float(s.mean())


def layout_ssim(a, b, div=2, blur=1.0, k=7):
    """grey, masked, 1/div scale, Gaussian blur: text antialiasing and font hinting drop out, layout and colour blocks stay"""
    _, Image, ImageFilter = _np()
    out = []
    for im in (a, b):
        g = masked(im).convert('L')
        g = g.resize((g.size[0] // div, g.size[1] // div), Image.BOX)
        out.append(g.filter(ImageFilter.GaussianBlur(blur)) if blur else g)
    return round(ssim(out[0], out[1], k), 3)


def blank(im):
    q = {}
    small = masked(im).resize((60, 120))
    for r, g, b in small.getdata():
        c = (r >> 4, g >> 4, b >> 4)
        q[c] = q.get(c, 0) + 1
    return max(q.values()) / (60 * 120) >= BLANK_DOM


def score_pair(mac_png, lin_png, mac_tree=None, lin_tree=None, canvas=False):
    r = {}
    if not mac_png or not Path(mac_png).exists():
        return {'verdict': 'no-mac'}
    if not lin_png or not Path(lin_png).exists():
        return {'verdict': 'missing', 'why': 'no Frostline screenshot (the flow did not reach this step)'}
    a, b = load_img(mac_png), load_img(lin_png)
    if a.size != b.size:   # one is landscape, the other portrait: the frame may hold the right picture turned 90 degrees
        _, Image, _ = _np()
        rot = {}
        for deg, tr in ((90, Image.ROTATE_90), (270, Image.ROTATE_270)):
            br = b.transpose(tr)
            rot[deg] = layout_ssim(a, br.resize(a.size) if br.size != a.size else br)
        deg = max(rot, key=rot.get)
        r.update(ssim_rotated=rot[deg], rotated_deg=deg, mac_blank=blank(a), linux_blank=blank(b), verdict='orientation',
                 why='Mac %s, Frostline %s' % ('landscape' if a.size[0] > a.size[1] else 'portrait',
                                               'landscape' if b.size[0] > b.size[1] else 'portrait'))
        if r['linux_blank'] and not r['mac_blank']:
            r['verdict'] = 'blank'
        elif rot[deg] >= IMG_T:
            r['why'] += '; the picture matches turned %d degrees (SSIM %.3f): the frame is not in interface orientation' % (deg, rot[deg])
            r['rotated_match'] = True
        ml, ll = labels(load_tree(mac_tree), a.size), labels(load_tree(lin_tree), b.size)
        r['mac_labels'], r['linux_labels'] = len(ml), len(ll)
        r['recall'], r['missing'] = recall(ml, ll)
        r['missing'] = r['missing'][:8]
        return r
    r['ssim'] = layout_ssim(a, b)
    r['ssim_coarse'] = layout_ssim(a, b, div=8, blur=1.5, k=5)
    r['mac_blank'], r['linux_blank'] = blank(a), blank(b)
    ml, ll = labels(load_tree(mac_tree), a.size), labels(load_tree(lin_tree), b.size)
    r['mac_labels'], r['linux_labels'] = len(ml), len(ll)
    rc, miss = recall(ml, ll)
    r['recall'], r['missing'] = rc, miss[:8]
    img_ok = (r['ssim_coarse'] >= CANVAS_T) if canvas else (r['ssim'] >= IMG_T)
    # rule v2 (t54, after S5 GRDBDemo: its seed names are random per install, MEASURED Mac note): chrome labels (controls, bars,
    # tabs) must be there; content labels (cells, text) must be there unless the image matches (same layout, other data)
    cr, cmiss, cn, tr, tmiss, tn = split_recall(ml, ll)
    r['recall_chrome'], r['recall_content'] = cr, tr
    if mac_tree is None or len(ml) < TREE_MIN_LABELS:
        tree_ok = None
    else:
        chrome_ok = cn < 2 or cr >= TREE_T
        content_ok = tn < TREE_MIN_LABELS or tr >= TREE_T or (r['ssim'] or 0) >= AX_IMG_T   # same picture, other data
        tree_ok = chrome_ok and content_ok
        r['missing'] = (cmiss + tmiss)[:8] if not chrome_ok else (tmiss + cmiss)[:8]
    r['image_ok'], r['tree_ok'] = img_ok, tree_ok
    if r['linux_blank'] and not r['mac_blank']:
        r['verdict'] = 'blank'
    elif img_ok and tree_ok is not False:
        r['verdict'] = 'match'
    elif tree_ok is False and r['missing']:
        r['verdict'] = 'tree'
    else:
        r['verdict'] = 'diff'
    return r


# ---- the Mac side -----------------------------------------------------------------------------------------------------
def step_no(name):
    m = re.match(r'(?:step|snap)?[-_]?(\d{2})(?:[-_.]|$)', Path(name).name)
    return m.group(1) if m else None


def mac_steps(mac_dir):
    """{'00': {'png': path, 'tree': path}, ...} from mac/; the first png per number wins (sorted)"""
    out = {}
    if not mac_dir or not Path(mac_dir).is_dir():
        return out
    for p in sorted(glob.glob(str(Path(mac_dir) / '**' / '*'), recursive=True)):
        n = step_no(p)
        if n is None or Path(p).is_dir():
            continue
        e = out.setdefault(n, {})
        if p.endswith('.png'):
            e.setdefault('png', p)
        elif p.endswith(('.txt', '.json')) and not p.endswith('flow.json'):
            e.setdefault('tree', p)
    return out


def mac_first_tree(steps):
    for n in ('01', '00'):
        t = (steps.get(n) or {}).get('tree')
        if t:
            nodes = load_tree(t)
            if nodes and any(x.get('f') for x in nodes):   # the template needs frames (tab order, rows)
                return nodes
    return None


# ---- flow stamping ----------------------------------------------------------------------------------------------------
SHOT = re.compile(r'/mac/(\d{2}-[\w.-]+)\.png\b')
ALLOW = ["Allow", "Allow While Using App", "OK", "Continue"]
DENY = ["Don\u2019t Allow", "Don't Allow", "Not Now", "Cancel"]


def appeared(block):
    """the first label that appeared after a Mac action (agent-device `+ @eN [role] "label"` diff lines), controls first"""
    adds = re.findall(r'^\+ @e\d+(?:~\S+)?\s+\[([\w-]+)\]\s+"([^"\n]{1,60})"', block, re.M)
    adds = [(r, l) for r, l in adds if l.strip() and not NOISE.match(l)]
    for r, l in adds:
        if re.sub(r'[^a-z]', '', r.lower()) in CHROME:
            return l
    return adds[0][1] if adds else None


# agent-device (callstack, iOS runner `tapInAppBackControl`, read in 0.21.36): `back` = backInApp. It taps (1) the first hittable
# button of any navigation bar, else (2) the top-region button whose label/identifier contains back/close/cancel (that order),
# else (3) a fixed top-leading point. Root's decision (t55): `frostline key back` keeps its meaning; diffsmoke replays the Mac's
# literal back, a tap where agent-device tapped.
BACK_WORDS = ('back', 'close', 'cancel')
NAV_KIDS = {'text', 'button', 'image', 'other', 'static-text'}


def xcui_trees(mac_dir):
    """every XCUITest dump the Mac shipped (frames), nodes with each one's nearest container type"""
    out = []
    for p in sorted(glob.glob(str(Path(mac_dir) / '**' / '*.txt'), recursive=True)):
        t = Path(p).read_text(errors='replace')
        if re.search(r'^\s*@e\d+', t, re.M) or 'Element subtree' not in t:
            continue
        nodes, stack = parse_xcui(t), []
        for n in nodes:
            while stack and stack[-1]['depth'] >= n['depth']:
                stack.pop()
            n['in_nav'] = any(x['type'] == 'NavigationBar' for x in stack)
            stack.append(n)
        out.append(nodes)
    return out


def mac_back_target(snap_nodes, xtrees, nav_titles):
    """the step that replays the Mac's `agent-device back` on the screen the Mac had (its snapshot just before the back):
    {'tap': [x, y]} at the point agent-device tapped, or {'back': True} when that was a real back button (its label is an
    earlier navigation title, or 'Back'), or a tap_label for a nav-bar menu/settings toggle (tapped by label, so it lands
    where Frostline draws it now: landscape and sheet layouts move nav-bar buttons). Also returns how."""
    def frame_of(label, nav):
        for nodes in xtrees:
            for n in nodes:
                if n['type'] == 'Button' and n.get('f') and (n.get('label') or '') == label and (not nav or n.get('in_nav')):
                    return n['f']
        return None
    win = next((n['f'] for nodes in xtrees for n in nodes if n['type'] == 'Window' and n.get('f')), [0.0, 0.0, float(W1), float(H1)])
    inset = next((n['f'][1] for nodes in xtrees for n in nodes if n['type'] == 'NavigationBar' and n.get('f')), 62.0)
    nodes = snap_nodes or []
    here = {(n.get('label') or '').casefold() for n in nodes if n.get('type') == 'navigation-bar'}
    for i, n in enumerate(nodes):           # (1) the first button of a navigation bar
        if n.get('type') != 'navigation-bar':
            continue
        for k in nodes[i + 1:]:
            if k.get('type') not in NAV_KIDS:
                break
            if k.get('type') == 'button' and k.get('label'):
                lab = k['label']
                real_back = lab.casefold() == 'back' or (lab.casefold() in nav_titles and lab.casefold() not in here)
                f = frame_of(lab, True)
                if f and real_back:   # a real back button with a Mac frame: tap where agent-device tapped (the element's centre)
                    return {'tap': [round(f[0] + f[2] / 2), round(f[1] + f[3] / 2)], 'wait': 1, 'label_on_mac': lab}, \
                        {'how': 'first nav-bar button', 'label': lab}
                if real_back:
                    # a real back button (it names the screen before; no Mac frame): frostline key back presses that same button
                    return {'back': True}, {'how': 'nav-bar back button (frostline key back presses it)', 'label': lab}
                # a nav-bar menu/settings toggle (not a back button): tap it by label so it lands where Frostline
                # draws it now (landscape and sheet layouts move nav-bar buttons; the Mac's first-screen frame does not)
                return {'tap_label': lab, 'exact': True, 'wait': 4}, {'how': 'first nav-bar button (by label)', 'label': lab}
    top = win[1] + min(max(win[3] * 0.22, 96), 180)
    cands = []
    for n in nodes:                         # (2) back / close / cancel in the top region
        lab = (n.get('label') or '')
        if n.get('type') != 'button' or not lab:
            continue
        rank = next((j for j, w in enumerate(BACK_WORDS) if w in lab.casefold()), None)
        f = frame_of(lab, False)
        if rank is not None and f and win[1] <= f[1] + f[3] / 2 <= top:
            cands.append((rank, f[1], f[0], lab, f))
    if cands:
        rank, _, _, lab, f = min(cands)
        return {'tap': [round(f[0] + f[2] / 2), round(f[1] + f[3] / 2)], 'wait': 1, 'label_on_mac': lab}, \
            {'how': 'top-region %s button' % BACK_WORDS[rank], 'label': lab}
    x = win[0] + min(max(win[2] * 0.08, 28), 44)   # (3) agent-device's top-leading fallback point
    y = win[1] + min(max(inset + 22, 56), 96)
    return {'tap': [round(x), round(y)], 'wait': 1}, {'how': 'top-leading fallback point'}


def mac_location(args):
    if len(args) != 4 or args[:2] != ['location', 'set']:
        return None
    try:
        lat, lon = map(float, args[2:])
    except ValueError:
        return None
    if not (-90 <= lat <= 90 and -180 <= lon <= 180):
        return None
    return '%s_%s' % (args[2], args[3])


def initial_location(text):
    first = SHOT.search(text)
    prelude = text[:first.start()] if first else text
    matches = re.findall(r'agent-device settings ([^\n]+)', prelude)
    valid = [mac_location(m.split()) for m in matches]
    return next((x for x in reversed(valid) if x is not None), None)


W7_HEAD = re.compile(r'^== (\d{2}-[\w.-]+|end): ?(.*)$', re.M)
W7_SHOT = re.compile(r'^shot (\d{2}-[\w.-]+) (\d+x\d+)', re.M)


def normalize_mac_log(text):
    """lab 4 L4-0203 (wave 7): the Mac's wave 7 logs name each step in its header (`== 01-close: press 357 144   # notes`)
    and log its shot as `shot 01-close 1206x2622 portrait`; wave 6 logs carry the agent-device command line and the PNG path.
    Rewrite wave 7 headers and shots into the wave 6 shape, so one replay reads both. Wave 6 text is returned unchanged."""
    if not W7_HEAD.search(text) or re.search(r'^== \S*agent-device ', text, re.M):
        return text

    def head(m):
        cmd = re.sub(r'\s+#.*$', '', m.group(2))        # the Mac operator's notes
        cmd = re.sub(r'\s*;\s*wait \d+s?\s*$', '', cmd)  # `open X --relaunch ; wait 8s`
        return '== agent-device ' + cmd.strip()
    text = W7_HEAD.sub(head, text)
    return W7_SHOT.sub(lambda m: '/mac/%s.png (%s)' % (m.group(1), m.group(2)), text)


def replay_mac_log(text, ax_nodes=None, mac_dir=None):
    """the Mac's own smoke actions (mac/flow.log, agent-device) as scoreboard steps, in order: every action optional (the
    comparison, not the action, decides), wait_stable after each, screenshot + ui_tree at each of the Mac's screenshots.
    Returns (steps, unmapped actions)."""
    w7 = normalize_mac_log(text)
    wave7, text = w7 != text, w7
    steps, unmapped, labels_seen, roles = [], [], {}, {}
    caveat, known, caveats = None, set(), {}
    xtrees = xcui_trees(mac_dir) if mac_dir else []
    nav_titles, last_shot, backs = set(), None, []
    blocks = re.split(r'^== ', text, flags=re.M)
    for b in blocks:
        for m in re.finditer(r'@e(\d+)(?:~\S+)?\s+\[([\w-]+)\]\s+"([^"\n]*)"', b):
            labels_seen[m.group(1)] = m.group(3)
            roles[m.group(1)] = m.group(2)
    labels_now = {}
    for b in blocks:
        first = b.splitlines()[0] if b.strip() else ''
        cmdm = re.search(r'agent-device\s+(\S+)\s*(.*)$', first)
        rc = re.search(r'^rc=(\d+)', b, re.M)
        ok = rc is None or rc.group(1) == '0'
        if cmdm:
            cmd, args = cmdm.group(1), cmdm.group(2).split()
            args = [x for x in args if not x.startswith('--')]
            st = None
            if cmd in ('open', 'appstate', 'snapshot', 'screenshot', 'wait', 'is'):
                st = {'alive': True} if cmd == 'appstate' else None
            elif cmd == 'alert' and args[:1] == ['accept']:
                st = {'tap_any': ALLOW, 'wait': 3}
            elif cmd == 'alert' and args[:1] == ['dismiss']:
                st = {'tap_any': DENY, 'wait': 3}
            elif cmd in ('press', 'click', 'tap') and len(args) >= 2 and all(re.fullmatch(r'-?\d+(\.\d+)?', x) for x in args[:2]):
                st = {'tap': [round(float(args[0])), round(float(args[1]))]}
            elif cmd in ('press', 'click', 'tap') and args and args[0].startswith('@e'):
                ref = re.match(r'@e(\d+)', args[0]).group(1)
                lab = labels_now.get(ref) or labels_seen.get(ref)
                st = {'tap_label': lab, 'exact': True, 'wait': 4} if lab else None
                if lab and roles.get(ref) == 'cell':   # a row is data (it can differ per install): tap where the Mac's row was
                    f = next((n['f'] for n in ax_nodes or [] if n.get('f') and (n.get('label') or '').casefold() == lab.casefold()
                              and on_screen(n)), None)
                    if f:   # agent-device presses the element's centre: the row (the Cell enclosing that label), not the text
                        cx, cy = f[0] + f[2] / 2, f[1] + f[3] / 2
                        cells = [n['f'] for n in ax_nodes if n.get('type') == 'Cell' and n.get('f') and on_screen(n)
                                 and n['f'][0] <= cx <= n['f'][0] + n['f'][2] and n['f'][1] <= cy <= n['f'][1] + n['f'][3]]
                        if cells:
                            f = min(cells, key=lambda c: c[2] * c[3])
                        st = {'tap': [round(f[0] + f[2] / 2), round(f[1] + f[3] / 2)], 'wait': 1, 'label_on_mac': lab}
                at = re.search(r'Tapped @e%s\s*\((-?[\d.]+),\s*(-?[\d.]+)\)' % ref, b)
                if at:   # the point the Mac actually pressed (agent-device logs it): the most faithful replay
                    st = {'tap': [round(float(at.group(1))), round(float(at.group(2)))], 'wait': 1, 'label_on_mac': lab}
                if not lab and not at:
                    unmapped.append(first[:120])
            elif cmd in ('press', 'click', 'tap') and args:
                st = {'tap_label': ' '.join(args).strip('"\''), 'exact': True, 'wait': 4}
            elif cmd == 'back':
                snap = (Path(mac_dir) / ('snap-%s.txt' % last_shot)) if mac_dir and last_shot else None
                snap_nodes = parse_agent(snap.read_text(errors='replace')) if snap and snap.exists() else None
                if not ok and re.search(r'back control is not available', b):
                    # agent-device found nothing to tap and sent nothing: the literal replay is no action
                    st = {'wait': 1}
                    backs.append({'how': 'mac: no back control, nothing sent', 'after': last_shot})
                elif snap_nodes:
                    st, bh = mac_back_target(snap_nodes, xtrees, nav_titles)
                    backs.append(dict(bh, after=last_shot))
                else:   # no Mac tree for the screen the back started on: Frostline's own back (and the caveat below)
                    st = {'back': True}
                    backs.append({'how': 'no Mac snapshot before the back: frostline key back', 'after': last_shot})
                new = [l for r_, l in re.findall(r'^\+ @e\d+(?:~\S+)?\s+\[([\w-]+)\]\s+"([^"\n]{1,60})"', b, re.M)
                       if l.casefold() not in known and not NOISE.match(l)]
                if len(new) >= 2 and st.get('back'):   # the Mac's back revealed labels never seen before and the replay is
                    caveat = 'mac-back-not-navigation'   # frostline key back, not the Mac's literal tap (no Mac snapshot)
            elif cmd == 'swipe' and len(args) >= 4 and all(re.fullmatch(r'-?\d+(\.\d+)?', x) for x in args[:4]):
                # lab 4 t92 (lab 2 t117/t118): agent-device's own swipe path (0.21.38 RunnerSynthesizedGesture.m RunnerSwipePointerPath):
                # down at X1,Y1, move to X2,Y2 in 100 ms (RunnerSwipeMovementDurationSeconds), hold there for the command's duration
                # (5th argument, default 100 ms), lift. The old 300 ms linear swipe was a slower gesture (BikeShare -375 pt).
                x1, y1, x2, y2 = [round(float(x)) for x in args[:4]]
                hold = int(float(args[4])) if len(args) >= 5 and re.fullmatch(r'\d+(\.\d+)?', args[4]) else 100
                # lab 4 t93 (lab 2 t120, PR #643): played with XCTest's semantics, as testmanagerd plays it on Apple's simulator: a
                # down/move/up path is ONE eased move (Recap's curve, 60 Hz) from the down point to the lift point over the whole time,
                # with no resting finger. A kit without #643 ignores the key and plays frames (run.py flags that row).
                st = {'multitouch': [[[0, x1, y1], [100, x2, y2], [100 + hold, x2, y2]]], 'frame_ms': 8, 'semantics': 'xctest'}
            elif cmd == 'scroll' and len(args) >= 4 and all(re.fullmatch(r'-?\d+(\.\d+)?', x) for x in args[:4]):
                st = {'swipe': [round(float(x)) for x in args[:4]] + [300]}   # agent-device's eased controlled scroll: not read yet
            elif cmd == 'settings' and not last_shot and mac_location(args):
                pass   # replayed as the launch location; later location changes stay explicitly unmapped
            elif cmd in ('fill', 'type') and wave7 and ok and args:
                # lab 4 L4-0208 (wave 7): the Mac typed into a field (`fill @e8 Lab`: agent-device focuses the element, then
                # types). Replayed as frostline's focus + type (scoreboard type step with focus = the field's label), so a
                # Continue the text enables is enabled here too (OutRun). Wave 6 replays keep skipping typing (unchanged scores).
                ref = re.match(r'@e(\d+)', args[0]) if cmd == 'fill' else None
                words = re.sub(r'^(?:fill|type)\s+(?:@e\d+\S*\s+)?', '', cmdm.group(1) + ' ' + cmdm.group(2)).strip()
                value = re.sub(r'\s+--\S+(\s+\S+)?', '', words).strip().strip('"\'')
                lab = (labels_now.get(ref.group(1)) or labels_seen.get(ref.group(1))) if ref else None
                if ref and not lab and mac_dir and last_shot:   # wave 7 keeps the refs in the shot's snapshot, not the log
                    snap = Path(mac_dir) / ('snap-%s.txt' % last_shot)
                    m = re.search(r'^\s*@e%s(?:~\S+)?\s+\[[\w-]+\]\s+"([^"\n]+)"' % ref.group(1),
                                  snap.read_text(errors='replace'), re.M) if snap.exists() else None
                    lab = m.group(1) if m else None
                if value and len(value) <= 200:
                    st = {'type': value, 'wait': 1}
                    if lab:
                        st['focus'] = lab
                else:
                    unmapped.append(first[:120])
            elif cmd in ('fill', 'type', 'keyboard'):
                unmapped.append('typing is not part of the wave 6 smoke: ' + cmd)
            else:
                unmapped.append(first[:120])
            if st:
                if 'alive' not in st:
                    st['optional'] = True
                    st['note'] = 'mac: %s %s (rc %s)' % (cmd, ' '.join(args)[:60], 'ok' if ok else 'failed')
                steps.append(st)
                if 'alive' not in st:
                    # rule v3 (t54, after S5): the Mac's `--settle` waited for its screen to change; wait (at most 6 s) for the
                    # first control the Mac saw appear, so a slower transition is not photographed half-way
                    seen = appeared(b)
                    if seen:
                        steps.append({'expect': seen, 'contains': True, 'wait': 6, 'optional': True,
                                      'note': 'mac: appeared after this action'})
                    steps.append({'wait_stable': 700, 'optional': True})
        if not (cmdm and cmdm.group(1) == 'back'):
            known |= {m.group(1).casefold() for m in re.finditer(r'@e\d+(?:~\S+)?\s+\[[\w-]+\]\s+"([^"\n]*)"', b)}
        labels_now = {m.group(1): m.group(2) for m in re.finditer(r'@e(\d+)(?:~\S+)?\s+\[[\w-]+\]\s+"([^"\n]*)"', b)} or labels_now
        nav_titles |= {m.group(1).casefold() for m in re.finditer(r'@e\d+(?:~\S+)?\s+\[navigation-bar\]\s+"([^"\n]+)"', b)
                       if not (cmdm and cmdm.group(1) == 'back')}
        for sm in SHOT.finditer(b):
            steps += [{'screenshot': sm.group(1)}, {'ui_tree': sm.group(1)}]
            last_shot = sm.group(1)
            if caveat:
                caveats[sm.group(1)[:2]] = caveat
    if steps and 'alive' not in steps[-1]:
        steps.append({'alive': True})
    return steps, unmapped, caveats, backs


def stamp(app_dir, e=None):
    """the app's smoke flow: the Mac's own filled flow if it shipped one, else the plan's template with the FILL labels taken
    from the Mac's first-screen tree; a FILL with no Mac label drops that tap (the fallback tap point stays)"""
    app_dir = Path(app_dir)
    f, how = _stamp(app_dir, e)
    return f, how


def is_cached_stamp(flow):
    """lab 4 L4-0249: a flow.json that `diffsmoke.py stamp --out` wrote into the app dir (its source names this tool) is a
    cache of an earlier stamp, not a flow the Mac (or a person) wrote: it carries the replay rules of the harness that wrote it."""
    return isinstance(flow, dict) and str(flow.get('source') or '').startswith('diffsmoke.py stamp')


def _stamp(app_dir, e=None):
    cached = None
    for c in (app_dir / 'flow.json', app_dir / 'mac' / 'flow.json'):
        if c.exists():
            f = json.loads(c.read_text())
            if is_cached_stamp(f):
                # lab 4 L4-0249 (t84, MEASURED): wave 7's staged W7-05 flow.json predated L4-0208 (no `fill` replay), so a
                # 4.35 sweep from that dir read OutRun 6/12 where the current rules give 12/12. A cached stamp is re-made from
                # the Mac's evidence under the current rules; flows with any other source (hand-edited, the Mac's own) stay.
                cached = cached or str(c)
                continue
            f.setdefault('source', str(c))
            return f, {'source': 'mac flow.json'}
    f, how = _stamp_from_mac(app_dir, e)
    if cached:
        how['cached_stamp_ignored'] = cached
    return f, how


def _stamp_from_mac(app_dir, e=None):
    e = e or plan_entry(plan_registry(app_dir.parent), app_dir)
    canvas = is_canvas(e)
    log = app_dir / 'mac' / 'flow.log'
    if log.exists():
        ax = load_tree(str(app_dir / 'mac' / 'ax-tree.txt'))
        steps, unmapped, caveats, backs = replay_mac_log(log.read_text(errors='replace'), ax, app_dir / 'mac')
        if any('screenshot' in x for x in steps):
            flow = {'wave': 6, 'launch': {'timeout_s': 180, 'retries': 0}, 'budget_s': 300,
                    'usable': {'wait_s': 60, 'min_colors': 6, 'note': 'first screen drawn: non-blank, settled'},
                    'core': {'gate': None, 'steps': steps},
                    'source': 'diffsmoke.py stamp (L4-0153): the Mac smoke actions replayed from mac/flow.log'}
            location = initial_location(normalize_mac_log(log.read_text(errors='replace')))
            if location:
                flow['launch']['variant'] = 'location.' + location
            return flow, {'location': location, 'source': 'mac flow.log', 'canvas': canvas, 'unmapped': unmapped, 'caveats': caveats, 'back_replay': backs}
    nodes = mac_first_tree(mac_steps(app_dir / 'mac'))
    fill = {'ONBOARD': None, 'TAB2': None, 'TAB1': None, 'ROW1': None}
    if nodes:
        tabs = tab_items(nodes)
        if len(tabs) >= 2:
            fill['TAB1'], fill['TAB2'] = tabs[0], tabs[1]
        fill['ROW1'] = first_row(nodes)
    steps = []
    for st in copy.deepcopy(CANVAS_STEPS if canvas else TEMPLATE_STEPS):
        if st.pop('@FALLBACK', False) and fill['ROW1']:
            continue   # the label step has a real label; no blind tap
        k = next(iter(st))
        v = st[k]
        if isinstance(v, str) and v.startswith('@'):
            if not fill[v[1:]]:
                continue
            st[k] = fill[v[1:]]
        elif isinstance(v, list):
            v = [fill.get(x[1:]) if isinstance(x, str) and x.startswith('@') else x for x in v]
            st[k] = [x for x in v if x]
        steps.append(st)
    flow = {'wave': 6, 'launch': {'timeout_s': 180, 'retries': 0}, 'budget_s': 240,
            'usable': {'wait_s': 60, 'min_colors': 6,
                       'note': 'first screen drawn: non-blank, settled; labels are not required (games, canvases)'},
            'core': {'gate': None, 'steps': steps},
            'source': 'diffsmoke.py stamp (L4-0153): PLAN template%s; labels from the Mac first-screen tree: %s' % (
                ' (canvas variant)' if canvas else '', json.dumps({k: v for k, v in fill.items() if v}, ensure_ascii=False))}
    return flow, {'source': 'template', 'canvas': canvas, 'fill': fill, 'mac_tree': bool(nodes)}


# ---- signatures -------------------------------------------------------------------------------------------------------
PLUMBING = {'__pthread_kill', 'pthread_kill', 'abort', 'objc_exception_throw', '__cxa_throw', 'swift_runtime_on_report',
            '_assertionFailure', '__exceptionPreprocess', 'objc_exception_rethrow', '_swift_runtime_on_report',
            '_swift_stdlib_reportFatalErrorInFile', '_swift_stdlib_reportFatalError', 'raise', '__abort', 'abort_with_payload',
            '__abort_with_payload', 'std::terminate', '_objc_terminate', '__cxxabiv1::__terminate', 'libsystem_kernel.dylib',
            'libsystem_c.dylib', 'libsystem_pthread.dylib', 'libc++abi.dylib', 'libobjc.A.dylib', 'libswiftCore.dylib',
            'CoreFoundation'}
FRAME = re.compile(rb'^\s*\d+\s+(\S+)\s+0x[0-9a-f]+\s+(\S+)', re.M)


def norm(s, n=60):
    s = re.sub(r'0x[0-9a-fA-F]+', '', s)
    s = re.sub(r'[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f-]{14,}', '', s)
    s = re.sub(r'\b\d{3,}\b', 'N', s)
    s = re.sub(r'\s+', '-', s.strip())
    s = re.sub(r'[^\w.@:+/-]', '', s)
    return s[:n].strip('-')


def top_frame(log, start=0):
    """the first backtrace frame's module after skipping abort/throw plumbing"""
    for m in FRAME.finditer(log, start):
        mod, sym = m.group(1).decode(errors='replace'), m.group(2).decode(errors='replace')
        if mod in PLUMBING or sym in PLUMBING or sym.lstrip('_') in PLUMBING:
            continue
        return Path(mod).name
    return None


def read_logs(app_run, cap=48 << 20):
    out = b''
    for f in ('stderr.log', 'stdout.log'):
        try:
            with open(Path(app_run) / f, 'rb') as h:
                h.seek(0, 2)
                n = h.tell()
                h.seek(max(0, n - cap))
                out += h.read() + b'\n'
        except (OSError, TypeError):
            pass
    return out


def crash_sig(row, log):
    """crash:<what>@<top frame module> | dyld:sym:<s>@<image> | dyld:lib:<path> from the app's own logs and run.py's classify"""
    m = re.search(rb"Symbol not found: (\S+)[\s\S]{0,200}?(?:Expected in|Referenced from):? (?:<[0-9A-F-]+> )?(\S+)", log)
    if m:
        return 'dyld:sym:%s@%s' % (m.group(1).decode(errors='replace'), Path(m.group(2).decode(errors='replace')).name)
    m = re.search(rb'Library not loaded: (\S+)', log)
    if m:
        return 'dyld:lib:%s' % m.group(1).decode(errors='replace')
    sig = row.get('signature') or ''
    pos = 0
    what = None
    m = re.search(rb"Terminating app due to uncaught exception '([^']+)'", log)
    if m:
        what, pos = m.group(1).decode(errors='replace'), m.start()
    else:
        m = re.search(rb'Fatal error: ([^\n]{0,80})', log)
        if m:
            what, pos = 'swift-fatal:' + norm(m.group(1).decode(errors='replace'), 40), m.start()
        else:
            m = re.search(rb'Assertion failure in ([^\n]{0,80})', log)
            if m:
                what, pos = 'assertion:' + norm(m.group(1).decode(errors='replace'), 40), m.start()
    if what is None:
        m = re.search(r'(SIG[A-Z]+|exit\(\d+\)|signal \d+|exit status \d+)', sig)
        what = m.group(1) if m else (norm(sig, 40) if sig else None)
    if what is None:
        return None
    tf = top_frame(log, pos)
    if not tf:   # Darling's own fault record: `native-fault-symbol ... what=pc ... image=<module>` (first frame not in plumbing)
        for m in re.finditer(rb'native-fault-symbol tid=\d+ what=(pc|lr|f\d+) addr=0x[0-9A-Fa-f]+ image=(\S+)', log):
            mod = m.group(2).decode(errors='replace')
            if mod not in PLUMBING:
                tf = Path(mod).name
                break
    return 'crash:%s%s' % (norm(what, 50), '@' + tf if tf else '')


HOSTS = re.compile(rb'(?:NSErrorFailingURL(?:String)?Key=|failing URL[^h]{0,8}|Task <[^>]+> .{0,40}?)(https?://[A-Za-z0-9.-]+)')


def net_hosts(log):
    """hosts the app failed to reach (URL-loading errors in its log); loopback excluded"""
    out = {}
    for m in HOSTS.finditer(log):
        h = re.sub(rb'^https?://', b'', m.group(1)).decode(errors='replace').lower()
        if h in ('localhost', '127.0.0.1') or h.startswith('127.'):
            continue
        out[h] = out.get(h, 0) + 1
    return sorted(out, key=lambda h: -out[h])


def signatures(row, steps, log, mac_fail):
    """(primary, secondary) in pipeline order: build/mac -> install/launch -> crash -> first frame -> flow -> diff"""
    sigs = []
    if mac_fail:
        sigs.append(mac_fail)
    launch = row.get('launch')
    if launch in ('launch-failed', 'runner-error', 'not-landed'):
        why = (row.get('launch_error') or launch or '').lower()
        m = re.search(r'spawn[^0-9]*(\d+)|entitlement[- ]([\w.-]+)|appex[- ]([\w.-]+)', why)
        sigs.append('install:' + (('spawn-' + m.group(1)) if m and m.group(1) else ('entitlement-' + m.group(2)) if m and m.group(2)
                                    else ('appex-' + m.group(3)) if m and m.group(3) else norm(why, 40) or 'failed'))
    cs = crash_sig(row, log) if log else None
    dead = launch == 'no-ui' or not row.get('alive_at_end', True) or (row.get('usable_detail') or {}).get('why') == 'crashed after first UI'
    if cs and (dead or cs.startswith('dyld:')):
        sigs.append(cs)
    elif dead and launch != 'no-ui':
        sigs.append('crash:no-message')
    if launch == 'no-ui' and not cs:
        sigs.append('stuck:first-ui')
    if launch == 'ui' and not row.get('usable'):
        px = ((row.get('usable_detail') or {}).get('pixels') or {})
        sigs.append('blank:00-first' if px.get('blank') else 'stuck:first-ui')
    failed = [s for s in row.get('steps') or [] if not s.get('ok') and not s.get('optional')]
    if failed and failed[0].get('step') not in ('alive',):
        f = failed[0]
        sigs.append('flow:%s:%s' % (f.get('step'), norm(f.get('error') or 'failed', 30)))
    # a Mac that failed has nothing to compare against; an app with no first screen is named by its crash / launch signature
    for s in ([] if (mac_fail or '').startswith('mac:') or not row.get('usable') else steps):
        v = s.get('verdict')
        if v == 'blank':
            sigs.append('blank:%s' % s['step'])
        elif v == 'orientation':
            sigs.append('orientation:frame-not-rotated' if s.get('rotated_match') else
                        'orientation:%s' % s.get('why', '').split(',')[0].replace('Mac ', 'mac-'))
        elif v == 'tree' and s.get('replay'):
            sigs.append('replay:%s' % s['replay'])
        elif v == 'tree' and (s.get('ssim') or 0) >= AX_IMG_T:   # drawn like the Mac, but the labels are not in the look --raw
            sigs.append('ax:missing:%s' % norm(s['missing'][0], 40))
        elif v == 'tree':
            sigs.append('tree:missing:%s' % norm(s['missing'][0], 40))
        elif v in ('diff', 'missing') and s.get('replay'):
            sigs.append('replay:%s' % s['replay'])
        elif v in ('diff', 'missing'):
            sigs.append('diff:%s' % s['step'])
    hosts = net_hosts(log) if log else []
    if hosts and sigs:
        sigs.insert(1, 'network:%s' % hosts[0])
    elif hosts:
        pass   # a reachable-less host with every step matching is not a failure
    seen = []
    for s in sigs:
        if s not in seen:
            seen.append(s)
    return (seen[0] if seen else 'ok'), (seen[1] if len(seen) > 1 else None)


# ---- compare one run --------------------------------------------------------------------------------------------------
def compare(mac_dir, lin_dir, canvas=False, caveats=None, back_how=None):
    global W1, H1
    W1, H1 = device_size.size_of_set(mac_dir)   # t116: the Mac set's own size (402x874 without a device-type.json)
    """back_how: how Frostline's back went ('edge-swipe' = no back item on screen; None = not recorded, runs before L4-0153)"""
    ms = mac_steps(mac_dir)
    lin = Path(lin_dir)
    tags = sorted({p.stem for p in lin.glob('[0-9][0-9]-*.png')})
    by_no = {t[:2]: t for t in tags}
    nos = sorted(set(ms) | set(by_no))
    out = []
    for n in nos:
        t = by_no.get(n)
        m = ms.get(n) or {}
        if not t and n not in TEMPLATE_NOS:   # a Mac-only extra step (not in the template, not replayed): reported, not scored
            out.append({'step': '%s-mac-extra' % n, 'verdict': 'no-mac', 'mac_png': Path(m['png']).name if m.get('png') else None,
                        'why': 'Mac-only extra step (not in mac/flow.log or the template)'})
            continue
        r = score_pair(m.get('png'), str(lin / (t + '.png')) if t else None, m.get('tree'),
                       str(lin / (t + '.tree.json')) if t else None, canvas)
        r['step'] = t or ('%s-mac-only' % n)
        if (caveats or {}).get(n) and r.get('verdict') not in ('match', 'no-mac') and back_how in (None, 'edge-swipe'):
            r['replay'] = caveats[n]
        r['mac_png'] = Path(m['png']).name if m.get('png') else None
        out.append(r)
    return out


# ---- run one app ------------------------------------------------------------------------------------------------------
def sha256(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()


def unpack(app_dir, work):
    """app.tar.gz -> WORK/<app>/…/X.app (once; the archive's sha256 is recorded, and checked against BUILD.md when it names one)"""
    tgz = Path(app_dir) / 'app.tar.gz'
    if not tgz.exists():
        return None, {'error': 'no app.tar.gz'}
    sha = sha256(tgz)
    info = {'sha256': sha}
    bm = Path(app_dir) / 'BUILD.md'
    if bm.exists():
        named = re.findall(r'\b[0-9a-f]{64}\b', bm.read_text())
        if named:
            info['sha256_matches_build_md'] = sha in named
    dest = Path(work) / Path(app_dir).name / ('%s-v2' % sha[:12])
    if not dest.exists():
        tmp = dest.with_suffix('.tmp')
        tmp.mkdir(parents=True, exist_ok=True)
        with tarfile.open(tgz) as t:
            keep = []
            for m in t.getmembers():
                if m.name.startswith('/') or '..' in Path(m.name).parts:
                    return None, dict(info, error='unsafe path in app.tar.gz: %s' % m.name[:80])
                if Path(m.name).name.startswith('._'):   # macOS tar's AppleDouble xattr records: packaging, not bundle files
                    continue
                keep.append(m)
            kw = {'filter': 'tar'} if sys.version_info >= (3, 12) else {}
            t.extractall(tmp, members=keep, **kw)
        tmp.rename(dest)
    apps = sorted((a for a in dest.glob('**/*.app') if not a.name.startswith('._')), key=lambda p: (len(p.parts), str(p)))
    apps = [a for a in apps if not any(x.endswith('.app') for x in a.parts[len(dest.parts):-1])]
    if not apps:
        return None, dict(info, error='no .app in app.tar.gz')
    want = re.search(r'app_tree_sha256=([0-9a-f]{64})', bm.read_text()) if bm.exists() else None
    if want:
        info['app_tree_sha256_matches'] = app_tree_sha256(apps[0]) == want.group(1)
    return apps[0], info


def app_tree_sha256(app):
    """the Mac's BUILD.md digest: sha256 over the sorted `sha256sum ./path` lines of every file in the .app"""
    files = sorted('./' + str(p.relative_to(app)) for p in app.rglob('*') if p.is_file() and not p.is_symlink())
    h = hashlib.sha256()
    for f in files:
        h.update(('%s  %s\n' % (sha256(app / f[2:]), f)).encode())
    return h.hexdigest()


def run_app(a):
    app_dir = Path(a.app_dir).resolve()
    root = app_dir.parent
    e = plan_entry(plan_registry(root), app_dir)
    out = Path(a.out).resolve()
    out.mkdir(parents=True, exist_ok=True)
    name = app_dir.name
    res = {'app': name, 'id': e['id'], 'name': e['name'], 'family': e['family'], 'internal': e['internal'],
           'ts': time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()), 'kit': a.kit_label, 'rules': RULES}
    mf = mac_failed(mac_row(mac_results(root), app_dir, e))
    ms = mac_steps(app_dir / 'mac')
    res['mac_steps'] = sorted(ms)
    res['mac_valid'] = not mf and bool(ms)
    bundle, info = (Path(a.bundle), {}) if a.bundle else unpack(app_dir, a.work)
    res['bundle'] = info
    if mf and mf.startswith('build:') or bundle is None:
        res.update(usable=False, first_screen=False, smoke=False, steps=[], primary=mf or 'build:no-bundle', secondary=None,
                   note=info.get('error'))
        return write_res(out, name, res)
    flow, how = stamp(app_dir, e)
    res['flow'] = how
    fpath = out / 'flows' / ('%s.json' % name)
    fpath.parent.mkdir(exist_ok=True)
    fpath.write_text(json.dumps(flow, indent=1, ensure_ascii=False) + '\n')
    cmd = [sys.executable, '-B', str(SB / 'run.py'), '--flow', str(fpath), '--app', str(bundle), '--out', str(out / 'runs')]
    if a.cli:
        cmd += ['--cli', a.cli]
    if a.device:
        cmd += ['--device', a.device]
    if getattr(a, 'variant', None):
        cmd += ['--variant', a.variant]
    t0 = time.time()
    env = dict(os.environ, OS_ACTIVITY_MODE='disable', PYTHONDONTWRITEBYTECODE='1')
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL, timeout=a.timeout, env=env)
        last = [x for x in p.stdout.decode(errors='replace').splitlines() if x.startswith('{')]
        rep = json.loads(last[-1]) if last else {'ok': False, 'error': 'no output', 'stderr': p.stderr.decode(errors='replace')[-400:]}
    except subprocess.TimeoutExpired:
        rep = {'ok': False, 'error': 'diffsmoke timeout %ss' % a.timeout}
    res['flow_s'] = round(time.time() - t0, 1)
    res['flow_report'] = {k: rep.get(k) for k in ('ok', 'usable', 'core', 'steps_ok', 'steps_total', 'why', 'output',
                                                    'secret_audit_left', 'error', 'message')}
    row = {}
    if rep.get('output') and (Path(rep['output']) / 'report.json').exists():
        row = json.loads((Path(rep['output']) / 'report.json').read_text()).get('row') or {}
    lin_dir = Path(rep['output']) / fpath.stem if rep.get('output') else None
    back_how = next((x.get('how') for x in row.get('steps') or [] if x.get('step') == 'back'), None)
    steps = compare(app_dir / 'mac', lin_dir, how.get('canvas', False), how.get('caveats'), back_how) if lin_dir and lin_dir.exists() else []
    if not row.get('usable'):   # no first screen: the comparison is not run past it
        steps = [s for s in steps if s['step'].startswith('00')]
    log = read_logs(row.get('app_run')) if row.get('app_run') else b''
    res['steps'] = steps
    res['usable'] = bool(row.get('usable')) and bool(row.get('alive_at_end', True))
    res['launch'] = row.get('launch')
    res['first_ui_s'] = row.get('first_ui_s')
    res['faults'] = row.get('faults')
    res['run_signature'] = row.get('signature')
    res['core'] = row.get('core')
    scored = [s for s in steps if s.get('verdict') != 'no-mac']
    res['steps_ok'] = sum(1 for s in scored if s['verdict'] == 'match')
    res['steps_total'] = len(scored)
    s0 = next((s for s in steps if s['step'].startswith('00')), None)
    res['first_screen'] = bool(s0 and s0.get('verdict') == 'match')
    res['smoke'] = bool(res['usable'] and row.get('core') == 'pass' and scored and res['steps_ok'] == len(scored))
    res['primary'], res['secondary'] = signatures(row, scored, log, mf)
    if mf:
        res['mac_limited'] = mf
    res['lin_dir'] = str(lin_dir) if lin_dir else None
    return write_res(out, name, res)


def complete(app_dir):
    """the Mac finished shipping this app: mac-results.row, and every file SHA256SUMS lists is present and matches"""
    d = Path(app_dir)
    sums = d / 'SHA256SUMS'
    if not (d / 'mac-results.row').exists() or not sums.exists():
        return False
    for ln in sums.read_text().splitlines():
        m = re.match(r'([0-9a-f]{64})\s+\*?(.+)$', ln.strip())
        if m and (not (d / m.group(2)).is_file() or sha256(d / m.group(2)) != m.group(1)):
            return False
    return True


def batch(a):
    """every complete app dir under ROOT (or --only), one at a time, skipping apps that already have a result in --out"""
    root = Path(a.root)
    only = set(a.only.split(',')) if a.only else None
    rc = 0
    for d in sorted(p for p in root.iterdir() if p.is_dir() and not p.name.startswith(('.', '_'))):
        if only and d.name not in only:
            continue
        if (Path(a.out) / ('%s.diffsmoke.json' % d.name)).exists():
            print(json.dumps({'app': d.name, 'skipped': 'has a result (the first run is the number)'}), flush=True)
            continue
        if not complete(d):
            print(json.dumps({'app': d.name, 'skipped': 'not complete yet (SHA256SUMS / mac-results.row)'}), flush=True)
            continue
        a.app_dir, a.bundle = str(d), None
        rc |= run_app(a)
    return rc


def rescore(a):
    """re-score finished runs with the current rules (no app is run again): steps, verdicts and signatures from the kept run dir,
    the Mac dir and the app's logs; the run's own time stays, `rescored` records the rule change"""
    for p in a.results:
        res = json.loads(Path(p).read_text())
        if not res.get('lin_dir'):
            print(json.dumps({'app': res['app'], 'skipped': 'no run dir'}))
            continue
        app_dir = Path(a.apps) / res['app']
        lin = Path(res['lin_dir'])
        row = json.loads((lin.parent / 'report.json').read_text()).get('row') or {}
        how = stamp(app_dir)[1]   # the replay caveats under the current rules
        if 'back_replay' not in (res.get('flow') or {}) and how.get('back_replay'):
            # the kept run predates the literal back replay (t55): its back was frostline key back; keep the old caveat rule
            how['caveats'] = legacy_back_caveats(app_dir)
        res.setdefault('flow', {})['caveats'] = how.get('caveats')
        back_how = next((x.get('how') for x in row.get('steps') or [] if x.get('step') == 'back'), None)
        steps = compare(app_dir / 'mac', lin, (res.get('flow') or {}).get('canvas', False), how.get('caveats'), back_how)
        if not row.get('usable'):
            steps = [s for s in steps if s['step'].startswith('00')]
        log = read_logs(row.get('app_run')) if row.get('app_run') else b''
        scored = [s for s in steps if s.get('verdict') != 'no-mac']
        mf = mac_failed(mac_row(mac_results(app_dir.parent), app_dir, {'id': res.get('id'), 'name': res.get('name')}))
        res['steps'] = steps
        res['steps_ok'] = sum(1 for s in scored if s['verdict'] == 'match')
        res['steps_total'] = len(scored)
        s0 = next((s for s in steps if s['step'].startswith('00')), None)
        res['first_screen'] = bool(s0 and s0.get('verdict') == 'match')
        res['smoke'] = bool(res['usable'] and row.get('core') == 'pass' and scored and res['steps_ok'] == len(scored))
        res['mac_valid'] = not mf and bool(mac_steps(app_dir / 'mac'))
        res['primary'], res['secondary'] = signatures(row, scored, log, mf)
        res.setdefault('rescored', []).append({'at': time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()), 'rules': RULES})
        write_res(Path(p).parent, res['app'], res)
    return 0


def legacy_back_caveats(app_dir):
    """the t54 caveats: replay with no Mac snapshots, so every back is frostline key back"""
    log = Path(app_dir) / 'mac' / 'flow.log'
    return replay_mac_log(log.read_text(errors='replace'), None, None)[2] if log.exists() else {}


def write_res(out, name, res):
    p = Path(out) / ('%s.diffsmoke.json' % name)
    p.write_text(json.dumps(res, indent=1, ensure_ascii=False) + '\n')
    print(json.dumps({k: res.get(k) for k in ('app', 'id', 'usable', 'first_screen', 'smoke', 'steps_ok', 'steps_total',
                                               'primary', 'secondary')}, ensure_ascii=False), flush=True)
    return 0


# ---- reports ----------------------------------------------------------------------------------------------------------
OWNERS = [('replay:', 'lab 4 (harness)'), ('ax:', 'canon / lab 2 (hosted or unlabelled UI)'), ('orientation:', 'lab 3 (DisplayHost) / canon'), ('crash:', 'by top frame: WebKit/JSC = lab 4; Darling/dyld = lab 3; else canon'), ('dyld:', 'lab 3'), ('jit:', 'lab 3'),
          ('renderer:', 'lab 3'), ('hang:', 'lab 3'), ('stuck:', 'canon (integration) → lab 3 if a hang'), ('blank:', 'lab 3 (renderer)'),
          ('install:', 'canon'), ('network:', 'lab 4 (fixtures/egress)'), ('flow:', 'lab 2 (input)'), ('tree:', 'lab 2 (AX) / canon'),
          ('diff:', 'lab 4 triage → owner'), ('build:', 'Mac / build stream'), ('mac:', 'mac-limited (no owner)')]


def owner(sig, overrides=None):
    if overrides and sig in overrides:
        return overrides[sig]
    if sig.startswith('crash:') and re.search(r'@(libmonosgen|libmono|libcoreclr|libhermes|hermes|Flutter|App\.framework)', sig):
        return 'lab 3 (JIT runtime on Darling)'
    if sig.startswith('crash:') and re.search(r'@(WebKit|JavaScriptCore|WebCore)', sig):
        return 'lab 4 (WebKit)'
    if sig.startswith('crash:') and re.search(r'@(AVFAudio|AudioToolbox|CoreAudio|AVFoundation)', sig):
        return 'lab 2 (audio)'
    if sig.startswith('crash:') and re.search(r'@(Metal|libGLES|OpenGLES|QuartzCore|CoreImage|SceneKit|SpriteKit)', sig):
        return 'lab 3 (renderer)'
    for pre, o in OWNERS:
        if sig.startswith(pre):
            return o
    return 'canon'


def yn(x):
    return '✓' if x else '✗' if x is not None else '—'


def report(a):
    rows = []
    for d in a.results:
        for p in sorted(Path(d).glob('*.diffsmoke.json')):
            rows.append(json.loads(p.read_text()))
    latest = {}
    for r in sorted(rows, key=lambda r: r['ts']):
        latest[r['app']] = r   # one row per app: the newest run (an app is never re-run to improve its number; reruns are noted)
    runs = {}
    for r in rows:
        runs.setdefault(r['app'], []).append(r)
    reg = plan_registry(a.root)
    order = {k: i for i, k in enumerate(reg)}
    ov = json.loads(Path(a.owners).read_text()) if getattr(a, 'owners', None) else {}
    final = sorted(latest.values(), key=lambda r: order.get(r['id'], 999))
    n = len(final)
    mv = [r for r in final if r.get('mac_valid')]
    n_mac = len(mv)
    us = sum(1 for r in final if r.get('usable'))
    fs = sum(1 for r in final if r.get('first_screen'))
    sm = sum(1 for r in final if r.get('smoke'))
    mus, mfs, msm = (sum(1 for r in mv if r.get(k)) for k in ('usable', 'first_screen', 'smoke'))
    L = ['# Wave 6 results (differential smoke, `diffsmoke.py`, L4-0153/L4-0154)', '',
         'Generated by `scoreboard/tools/diffsmoke.py report`. **Every row is the first, untuned run** (MEASURED on lab 4), except '
         'harness-only re-runs, which the row\'s notes name with the first run\'s score (nothing is tuned per app). A step '
         'counts only when Frostline matches the Mac: layout SSIM ≥ %.2f (games/canvases: coarse SSIM ≥ %.2f) **and** Mac-label '
         'recall ≥ %.2f (n/a under %d Mac labels). Status bar and home indicator masked.' % (IMG_T, CANVAS_T, TREE_T, TREE_MIN_LABELS), '',
         '**Mac-valid apps (the headline):** usable **%d/%d**; first screen matches the Mac **%d/%d**; smoke pass **%d/%d**. '
         'All %d apps run (incl. mac-limited): usable %d/%d.' % (mus, n_mac, mfs, n_mac, msm, n_mac, n, us, n), '',
         'Kits: %s. Rules: %s.' % (', '.join('%s (%d)' % (k or '?', v) for k, v in sorted(
             {r.get('kit'): sum(1 for x in final if x.get('kit') == r.get('kit')) for r in final}.items(), key=lambda kv: -kv[1])),
             sorted({(r.get('rescored') or [{}])[-1].get('rules') or r.get('rules') or '?' for r in final})[-1].split(':')[0]), '',
         '| # | app | family | mac_valid | usable | first screen | smoke | steps ok / total | primary signature | secondary | first UI (s) | notes |',
         '|---|---|---|---|---|---|---|---|---|---|---|---|']
    for r in final:
        worst = [s for s in r.get('steps') or [] if s.get('verdict') not in ('match', 'no-mac')]
        note = ', '.join('%s %s (ssim %s, recall %s)' % (s['step'], s['verdict'], s.get('ssim'), s.get('recall')) for s in worst[:2])
        if len(runs.get(r['app'], [])) > 1:
            note += ' (%d runs; newest shown)' % len(runs[r['app']])
        if r.get('notes'):
            note += ' ' + r['notes']
        if r.get('rerun'):
            note += ' rerun %s' % r['rerun']
        if r.get('internal'):
            note += ' internal-only: screenshots stay in the lab'
        L.append('| %s | %s | %s | %s | %s | %s | %s | %s/%s | `%s` | %s | %s | %s |' % (
            r['id'], r['name'], r['family'], yn(r.get('mac_valid')), yn(r.get('usable')), yn(r.get('first_screen')), yn(r.get('smoke')),
            r.get('steps_ok', 0), r.get('steps_total', 0), r.get('primary'), ('`%s`' % r['secondary']) if r.get('secondary') else '',
            r.get('first_ui_s') if r.get('first_ui_s') is not None else '—', note.strip(', ')))
    Path(a.root, 'RESULTS.md').write_text('\n'.join(L) + '\n')
    cl = {}
    for r in final:
        for k, s in (('primary', r.get('primary')), ('secondary', r.get('secondary'))):
            if not s or s == 'ok':
                continue
            c = cl.setdefault(s, {'apps': [], 'families': set(), 'primary': 0, 'repro': None})
            c['apps'].append(r['id'] if r['id'] != '?' else r['app'])
            c['families'].add(r['family'])
            c['primary'] += k == 'primary'
            if not c['repro']:
                ld = r.get('lin_dir') or ''
                c['repro'] = 'diffsmoke.py run apps/wave6/%s --out OUT; evidence runs/%s' % (r['app'], '/'.join(Path(ld).parts[-2:]) if ld else '-')
    C = ['# Wave 6 failure clusters (`diffsmoke.py report`, L4-0153/L4-0154)', '',
         'One row per signature, ranked by app count (primary + secondary). A signature is `class:detail`, normalised (no addresses, '
         'PIDs or UUIDs; modules as basenames; the top frame skips abort/throw plumbing). The repro is the first app in the row. '
         'MEASURED on lab 4; owners are proposed.', '',
         '| rank | signature | apps (n) | as primary | families | proposed owner | repro |', '|---|---|---|---|---|---|---|']
    for i, (s, c) in enumerate(sorted(cl.items(), key=lambda kv: (-len(kv[1]['apps']), -kv[1]['primary'], kv[0])), 1):
        C.append('| %d | `%s` | %s (%d) | %d | %s | %s | `%s` |' % (i, s, ', '.join(c['apps']), len(c['apps']), c['primary'],
                                                                      ', '.join(sorted(c['families'])), owner(s, ov), c['repro']))
    prim = [r['primary'] for r in final if r.get('primary') not in (None, 'ok') and not r['primary'].startswith(('mac:', 'build:'))]
    if prim:
        top = sorted({p: prim.count(p) for p in prim}.items(), key=lambda kv: -kv[1])[:5]
        C += ['', 'Top 5 primary signatures cover %d of %d failing Mac-valid apps (%.0f%%).' % (
            sum(v for _, v in top), len(prim), 100.0 * sum(v for _, v in top) / len(prim))]
    Path(a.root, 'CLUSTERS.md').write_text('\n'.join(C) + '\n')
    print(json.dumps({'apps': n, 'usable': us, 'first_screen': fs, 'smoke': sm, 'clusters': len(cl)}))
    return 0


# ---- main -------------------------------------------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    s = sub.add_parser('stamp')
    s.add_argument('app_dir')
    s.add_argument('--out')
    r = sub.add_parser('run')
    r.add_argument('app_dir')
    r.add_argument('--out', required=True)
    r.add_argument('--bundle')
    r.add_argument('--work', default=os.path.expanduser('~/.cache/diffsmoke'))
    r.add_argument('--cli')
    r.add_argument('--device')
    r.add_argument('--kit-label', default='')
    r.add_argument('--variant', help='canon variant tokens (e.g. hostedtree) passed through to run.py --variant')
    r.add_argument('--timeout', type=int, default=900)
    c = sub.add_parser('compare')
    c.add_argument('--mac', required=True)
    c.add_argument('--linux', required=True)
    c.add_argument('--canvas', action='store_true')
    p = sub.add_parser('report')
    p.add_argument('--root', required=True)
    p.add_argument('--results', nargs='+', required=True)
    p.add_argument('--owners', help='JSON {signature: owner and why}: root/lab routing that the class alone cannot tell')
    b = sub.add_parser('batch')
    b.add_argument('root')
    b.add_argument('--out', required=True)
    b.add_argument('--only')
    b.add_argument('--work', default=os.path.expanduser('~/.cache/diffsmoke'))
    b.add_argument('--cli')
    b.add_argument('--device')
    b.add_argument('--kit-label', default='')
    b.add_argument('--timeout', type=int, default=900)
    rs = sub.add_parser('rescore')
    rs.add_argument('results', nargs='+')
    rs.add_argument('--apps', required=True, help='the apps/wave6 dir the runs came from')
    q = sub.add_parser('pair')
    q.add_argument('mac')
    q.add_argument('linux')
    q.add_argument('--mac-tree')
    q.add_argument('--linux-tree')
    q.add_argument('--canvas', action='store_true')
    a = ap.parse_args()
    if a.cmd == 'stamp':
        f, how = stamp(a.app_dir)
        txt = json.dumps(f, indent=1, ensure_ascii=False) + '\n'
        if a.out:
            Path(a.out).write_text(txt)
            print(json.dumps(how, ensure_ascii=False))
        else:
            sys.stdout.write(txt)
        return 0
    if a.cmd == 'run':
        return run_app(a)
    if a.cmd == 'compare':
        print(json.dumps(compare(a.mac, a.linux, a.canvas), indent=1, ensure_ascii=False))
        return 0
    if a.cmd == 'report':
        return report(a)
    if a.cmd == 'rescore':
        return rescore(a)
    if a.cmd == 'batch':
        return batch(a)
    if a.cmd == 'pair':
        print(json.dumps(score_pair(a.mac, a.linux, a.mac_tree, a.linux_tree, a.canvas), ensure_ascii=False))
        return 0


if __name__ == '__main__':
    sys.exit(main())
