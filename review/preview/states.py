#!/usr/bin/env python3
"""A set of app states keyed by the hash of their normalised accessibility tree: what `diff.py` compares.

Two sources make one today and one more later:

- a review bundle (FORMAT.md): each checkpoint (a flow's `takeScreenshot`) is a state, named by its id. The steps between
  checkpoints are its edges, and the flow's `broke_at` is a broken edge.
- a state map (`map.json`, the crawler's folder): each node is a state, keyed by its tree hash, and each edge is the recorded
  input that led from one node to the next. `load_map` reads the shape documented in README.md; the crawler writes it.

The diff never asks which source a set came from. A state has a `key` (the tree hash), an optional `name` (a flow's checkpoint
id; a crawled node may have none), its tree rows, its picture and the inputs that reached it.

Normalising a tree drops what changes on its own between two runs of one build: the status bar (clock, radios, battery), the
system keyboard's keys (one row says it is shown), a list's scroll indicator (shown for a moment after a scroll), clock
times, dates and timestamps, relative times ("5 min ago", a feed's "· 22s"), long hex and UUID ids, and whatever the caller's `ignore` patterns
match. Positions are rounded to a grid, so a sub-point shift is not a change but a moved row is. A row whose label had a token put
in keeps its line but not its centre across or its width: the text that changed on its own changed its width too. Stdlib only.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field, replace
from pathlib import Path

STATUS_BAR_PT = 59      # an upright phone's; rows whose centre is above it are the status bar's
PAD_STATUS_BAR_PT = 29  # an iPad's, upright and on its side: its bar is 24 high, and a phone's 54
PAD_SHORT_PT = 744      # the short side of the smallest iPad. The widest phone, unfolded, has 669
GRID_PT = 4             # centres and sizes are rounded to this grid

# Self-changing text, replaced by a token before hashing. Order matters: a timestamp before the date and the time in it.
NOISE = [
    ('timestamp', re.compile(r'\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?\b')),
    ('date', re.compile(r'\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}/\d{1,2}/\d{2,4}\b')),
    ('date', re.compile(r'\b(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.? \d{1,2}(, \d{4})?\b', re.I)),
    ('date', re.compile(r'\b\d{1,2} (Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*\.?( \d{4})?\b', re.I)),
    ('weekday', re.compile(r'\b(Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)\b|\b(Mon|Tue|Wed|Thu|Fri|Sat|Sun),')),
    ('time', re.compile(r'\b\d{1,2}:\d{2}(:\d{2})?(\s?[AaPp]\.?[Mm]\.?)?(?!\d)')),
    ('ago', re.compile(r'\b\d+\s*(s|sec|second|m|min|minute|h|hr|hour|d|day|w|wk|week|mo|month|y|yr|year)s?\.?\s+ago\b', re.I)),
    ('ago', re.compile(r'\b(just now|yesterday|today|tomorrow)\b', re.I)),
    # a feed's short age: "22s", "3m", "1h" or "now" as the whole label, or as a whole piece between dots ("Bob · 3m · Edited")
    ('ago', re.compile(r'(?:^|(?<=[·•]))\s*(?:now|\d{1,3}\s?[smh])(?=\s*(?:$|[·•]))')),
    ('id', re.compile(r'\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b', re.I)),
    ('id', re.compile(r'\b[0-9a-f]{12,}\b', re.I)),
]
# the radios and the battery: never a state's content, wherever they sit
STATUS_LABEL = re.compile(r'(\bWi-?Fi bars?\b|\bcellular\b|\bsignal\b|\bbattery\b|\bbars\b|\bcharging\b)', re.I)
SPACES = re.compile(r'[\s\u00a0\u202f\u2009]+')
# a list's scroll indicator: in the tree for a second or two after any scroll ("Vertical scroll bar, 2 pages", value "0%")
SCROLL_BAR = re.compile(r'^(Vertical|Horizontal) scroll bar\b', re.I)


def status_bar(tree) -> int:
    """How far down the status bar reaches on the screen a tree is of, by the tree's own size (`w` and `h`). A phone on its side shows
    none: its first row is the app's. A tree that does not say its size is an upright phone's."""
    w, h = (tree.get('w'), tree.get('h')) if isinstance(tree, dict) else (None, None)
    if not all(isinstance(v, (int, float)) and v > 0 for v in (w, h)):
        return STATUS_BAR_PT
    if min(w, h) >= PAD_SHORT_PT:
        return PAD_STATUS_BAR_PT
    return 0 if w > h else STATUS_BAR_PT


def norm_text(text, ignore: list[re.Pattern] = ()) -> str:
    if not isinstance(text, str):
        return ''
    t = SPACES.sub(' ', text).strip()
    for pat in ignore:
        t = pat.sub('<ignored>', t)
    for token, pat in NOISE:
        t = pat.sub('<%s>' % token, t)
    return t


def _grid(v) -> int | None:
    return int(round(float(v) / GRID_PT)) * GRID_PT if isinstance(v, (int, float)) else None


def norm_rows(rows: list, ignore: list[re.Pattern] = (), status_bar_pt: float = STATUS_BAR_PT) -> list[dict]:
    """The tree as the diff sees it: reading order kept, the status bar dropped, text and positions normalised."""
    out = []
    keyboard = False
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict):
            continue
        if r.get('keyboard') is True:   # the system keyboard: its keys vary by machine (a Dictate key on one, not another)
            keyboard = True
            continue
        c = r.get('c') if isinstance(r.get('c'), list) and len(r.get('c')) == 2 else None
        label = r.get('label') if isinstance(r.get('label'), str) else ''
        if c is not None and isinstance(c[1], (int, float)) and c[1] < status_bar_pt:
            continue
        if STATUS_LABEL.search(label) and (c is None or c[1] < status_bar_pt * 2):
            continue
        if SCROLL_BAR.match(label):
            continue
        row = {'role': str(r.get('role') or ''), 'label': norm_text(label, ignore)}
        if isinstance(r.get('value'), str) and r['value'].strip():
            row['value'] = norm_text(r['value'], ignore)
        # text that changed on its own changes its own width ("#9" and "#10"): a row with a token in its label keeps its line,
        # not its centre across or its width
        holed = row['label'] != SPACES.sub(' ', label).strip()
        if c is not None:
            row['at'] = [None if holed else _grid(c[0]), _grid(c[1])]
        f = r.get('f')
        if isinstance(f, list) and len(f) == 4:
            row['size'] = [None if holed else _grid(f[2]), _grid(f[3])]
        out.append(row)
    if keyboard:
        out.append({'role': 'keyboard', 'label': 'shown'})   # whether it is up is the state's; its layout is not
    return out


def tokened(rows: list, ignore: list[re.Pattern] = (), status_bar_pt: float = STATUS_BAR_PT) -> list[tuple[str, str]]:
    """(the normalised row as a line, its text as the app drew it) for each row whose text had a token put in"""
    out = []
    for r in rows if isinstance(rows, list) else []:
        for row in norm_rows([r], ignore, status_bar_pt):
            said = [SPACES.sub(' ', t).strip() for t in (r.get('label'), r.get('value')) if isinstance(t, str) and t.strip()]
            if row['role'] != 'keyboard' and said != [t for t in (row['label'], row.get('value')) if t]:
                out.append((row_line(row), ' = '.join(said)))
    return out


def tree_hash(rows: list[dict]) -> str:
    """16 hex digits of SHA-256 over the normalised rows, in order: the state's key."""
    blob = json.dumps(rows, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()
    return hashlib.sha256(blob).hexdigest()[:16]


def row_line(r: dict) -> str:
    """one row as a line of the tree diff"""
    s = '%s "%s"' % (r.get('role') or '?', r.get('label', ''))
    if r.get('value'):
        s += ' = "%s"' % r['value']
    if r.get('at'):
        s += ' @%s,%s' % tuple(r['at'])
    if r.get('size'):
        s += ' %sx%s' % tuple(r['size'])
    return s


def shape(rows: list[dict]) -> list[str]:
    """the rows without positions, for matching a state whose layout moved"""
    return ['%s|%s' % (r.get('role'), r.get('label')) for r in rows]


def similarity(a: list[dict], b: list[dict]) -> float:
    """rows shared as a multiset (role and text, not position), over the larger tree's rows"""
    if not a and not b:
        return 1.0
    pool: dict[str, int] = {}
    for k in shape(a):
        pool[k] = pool.get(k, 0) + 1
    common = 0
    for k in shape(b):
        if pool.get(k, 0) > 0:
            pool[k] -= 1
            common += 1
    return common / max(len(a), len(b))


@dataclass
class State:
    key: str                     # tree hash of the normalised rows
    name: str | None             # a flow's checkpoint id; None for a crawled node with no name
    label: str
    order: int
    rows: list[dict]             # normalised
    raw_rows: list = field(default_factory=list)
    tokened: list[tuple[str, str]] = field(default_factory=list)   # the rows with a token, and what the app wrote there
    image: Path | None = None    # the display picture (a file on disk)
    into: list[str] = field(default_factory=list)   # the inputs that led here ("tap Log in")
    step: str | None = None
    shot: Path | None = None     # the lossless picture, and the tree's width in points: what cover.py reads
    width: float | None = None
    bar: float = STATUS_BAR_PT   # how far down its status bar reaches
    lines: list[str] = field(init=False, repr=False)   # each row as text, to look rows up by

    def __post_init__(self):
        self.lines = [row_line(r) for r in self.rows]


def without(state: State, rows: set[int]) -> State:
    """the state without the rows at these places, keyed by the ones it keeps"""
    if not rows:
        return state
    kept = [r for i, r in enumerate(state.rows) if i not in rows]
    return replace(state, rows=kept, key=tree_hash(kept))


@dataclass
class StateSet:
    source: str                  # 'bundle' or 'map'
    root: Path
    states: list[State]
    declared: list[str] | None   # names the flow declares (None: unknown, the reached ones count)
    broken: dict | None          # the flow's broke_at, or a map's failed edge
    steps_total: int | None = None
    steps_run: int | None = None
    meta: dict = field(default_factory=dict)   # app, revision, label, repo

    def by_name(self) -> dict[str, State]:
        return {s.name: s for s in self.states if s.name}


def _inside(root: Path, rel) -> Path | None:
    """a file named by the bundle, only when it is a plain relative path inside it"""
    if not isinstance(rel, str) or not rel or rel.startswith('/') or any(p in ('', '.', '..') for p in rel.split('/')):
        return None
    p = (root / rel)
    try:
        p.resolve().relative_to(root.resolve())
    except ValueError:
        return None
    return p if p.is_file() and not p.is_symlink() else None


def _read_tree(root: Path, rel) -> tuple[list, float | None, int]:
    """its rows, its width in points, and how far down its status bar reaches"""
    p = _inside(root, rel)
    if p is None:
        return [], None, STATUS_BAR_PT
    try:
        t = json.loads(p.read_text())
    except (ValueError, OSError):
        return [], None, STATUS_BAR_PT
    if not isinstance(t, dict):
        return [], None, STATUS_BAR_PT
    w = t.get('w')
    return t.get('rows', []), w if isinstance(w, (int, float)) and 0 < w < 10_000 else None, status_bar(t)


def _verb_target(a: dict) -> str:
    verb = a.get('verb') or (a.get('flow') or {}).get('cmd') or '?'
    t = a.get('target') or {}
    target = t.get('label') or t.get('text') or t.get('id') if isinstance(t, dict) else None
    if verb == 'type' and not a.get('secret') and isinstance(a.get('text'), str):
        target = a['text']
    return ('%s %s' % (verb, target)).strip() if target else str(verb)


def load_bundle(root: Path, ignore: list[re.Pattern] = ()) -> StateSet:
    root = Path(root)
    b = json.loads((root / 'bundle.json').read_text())
    into: dict[str, list[str]] = {}
    for a in b.get('actions') or []:
        if isinstance(a, dict) and isinstance(a.get('into'), str) and a.get('verb') not in ('wait',):
            into.setdefault(a['into'], []).append(_verb_target(a))
    states = []
    for i, cp in enumerate(b.get('checkpoints') or []):
        if not isinstance(cp, dict) or not isinstance(cp.get('id'), str):
            continue
        raw, width, bar = _read_tree(root, cp.get('tree'))
        rows = norm_rows(raw, ignore, bar)
        states.append(State(key=tree_hash(rows), name=cp['id'], label=cp.get('label') or cp['id'], order=i, rows=rows,
                            raw_rows=raw, image=_inside(root, cp.get('view')) or _inside(root, cp.get('image')),
                            into=into.get(cp['id'], []), step=cp.get('step'), shot=_inside(root, cp.get('image')), width=width, bar=bar))
    flow = b.get('flow') if isinstance(b.get('flow'), dict) else {}
    declared = [d.get('id') for d in flow.get('declared') or [] if isinstance(d, dict) and isinstance(d.get('id'), str)] or None
    broken = None
    if flow.get('result') == 'broken' and isinstance(flow.get('broke_at'), dict):
        broken = dict(flow['broke_at'])
        broken['image_path'] = _inside(root, broken.get('view')) or _inside(root, broken.get('image'))
    elif not flow and (b.get('runner') or {}).get('flow_ok') is False:
        broken = {'error': 'the flow failed (this bundle has no flow record of where)'}
    src = b.get('source') or {}
    meta = {'app': (b.get('app') or {}).get('name'), 'revision': src.get('revision'), 'label': src.get('label'),
            'repo': src.get('repo'), 'title': b.get('title'), 'flow': flow.get('file'), 'scale': (b.get('viewport') or {}).get('scale'),
            'device': (b.get('viewport') or {}).get('device')}
    return StateSet('bundle', root, states, declared, broken, flow.get('steps_total'), flow.get('steps_run'), meta)


def load_map(root: Path, ignore: list[re.Pattern] = ()) -> StateSet:
    """A crawled state map: map.json with nodes and edges (README.md, "The state-map seam"). A node's key is recomputed from
    its tree with this module's normalisation, so a map and a bundle of one build give the same keys."""
    root = Path(root)
    m = json.loads((root / 'map.json').read_text())
    nodes = [n for n in m.get('nodes') or [] if isinstance(n, dict)]
    edges = [e for e in m.get('edges') or [] if isinstance(e, dict)]
    into: dict[str, list[str]] = {}
    broken = None
    for e in edges:
        inp = e.get('input') if isinstance(e.get('input'), dict) else {}
        line = _verb_target(inp) if inp else 'input'
        if e.get('ok') is False and broken is None:
            broken = {'step': e.get('from'), 'cmd': inp.get('verb'), 'target': ((inp.get('target') or {}).get('label')
                      if isinstance(inp.get('target'), dict) else None), 'error': e.get('error') or 'the input failed on replay'}
        if isinstance(e.get('to'), str):
            into.setdefault(e['to'], []).append(line)
    states = []
    for i, n in enumerate(nodes):
        raw, width, bar = _read_tree(root, n.get('tree'))
        rows = norm_rows(raw, ignore, bar)
        nid = n.get('key') if isinstance(n.get('key'), str) else None
        states.append(State(key=tree_hash(rows), name=n.get('name') if isinstance(n.get('name'), str) else None,
                            label=n.get('label') or n.get('name') or ('state %s' % (nid or i)), order=i, rows=rows, raw_rows=raw,
                            image=_inside(root, n.get('view')) or _inside(root, n.get('image')), into=into.get(nid or '', []),
                            shot=_inside(root, n.get('image')), width=width, bar=bar))
    meta = {k: m.get(k) for k in ('app', 'revision', 'label', 'repo', 'title')}
    meta['device'] = m['device'].get('id') if isinstance(m.get('device'), dict) else None
    return StateSet('map', root, states, None, broken, None, None, meta)


def load(root: Path, ignore: list[re.Pattern] = ()) -> StateSet:
    root = Path(root)
    if (root / 'bundle.json').is_file():
        found = load_bundle(root, ignore)
    elif (root / 'map.json').is_file():
        found = load_map(root, ignore)
    else:
        raise FileNotFoundError('%s holds neither bundle.json (a review bundle) nor map.json (a state map)' % root)
    for s in found.states:
        s.tokened = tokened(s.raw_rows, ignore, s.bar)
    return found
