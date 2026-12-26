#!/usr/bin/env python3
"""What a page does with a state map (MAP-FORMAT.md): where a screen is on it, and what an input does there without a device.

A page that plays an app from its map holds a place: a node and how far the node's list is scrolled (`offset`, in points).
A scroll moves the offset within the node's range, drawn by the page itself (review/live/scene/scroll.js moves the layer). A
tap is answered from the map when the node has an edge for the control under the finger; a text field opens the page's own
keyboard, and only its submit needs a device. Everything else is a miss: a frozen device is woken at the node.

  m = MapPlay.load(MAP_DIR)
  place = m.locate(rows)                   # a screen's rows (a look's) -> Place(node, offset), or None
  m.tap(place, x, y)                       # -> Answer(kind='edge'|'stay'|'field'|'miss', to=Place|None, edge, why)
  m.scroll(place, dy)                      # -> Answer(kind='scroll', to=Place) or a miss
  m.back(place)                            # -> the node's back edge, or a miss

A node's key is review/preview/states.py's tree hash of the node at rest, so a map and a flow's review bundle name a screen
alike. Stdlib only.
"""
from __future__ import annotations

import json
import re
import sys
from dataclasses import dataclass
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / 'preview'))
import states  # noqa: E402  (review/preview/states.py: the screen key a review bundle uses)

FIELD = 'field'            # the kit's role for a text field (canon/go/domain/observe/labels.go kindRole); secure ones too
CONTROLS = ('button', 'tab', 'switch', 'link')   # the kit's roles a tap can act on; 'text' and 'field' are not controls
GRID = states.GRID_PT
SAME_PT = 6                # two rows are one when their centres are this close (the kit's same_row)


def key_of(tree: dict, ignore: list = ()) -> str:
    """the screen key: states.py's, the one a review bundle's checkpoint gets (diff.py --ignore takes the same patterns)"""
    return states.tree_hash(states.norm_rows(tree['rows'], ignore, states.status_bar(tree)))


def patterns(m: dict) -> list:
    """a map's own --ignore patterns (map.json key.ignore), compiled"""
    return [re.compile(x) for x in ((m.get('key') or {}).get('ignore') or [])]


def row_name(row: dict) -> str:
    return '%s|%s' % (row.get('role') or '', states.norm_text(row.get('label') or ''))


def target_of(row: dict) -> dict:
    """how a page names the control under a finger: its accessibility id when it has one, else role and label (normalised)"""
    if row.get('id'):
        return {'id': row['id']}
    return {'role': row.get('role') or '', 'label': states.norm_text(row.get('label') or '')}


def target_key(t: dict | None) -> str:
    return json.dumps(t or {}, sort_keys=True)


def body_rows(tree: dict) -> list[dict]:
    """the rows a place is made of: under the status bar that a screen of this size has, not the system keyboard's keys"""
    out, bar = [], states.status_bar(tree)
    for r in tree.get('rows') or []:
        c = r.get('c') if isinstance(r, dict) else None
        if not (isinstance(c, list) and len(c) == 2 and isinstance(c[1], (int, float))):
            continue
        if c[1] < bar or r.get('keyboard'):
            continue
        out.append(r)
    return out


def frame_of(r: dict) -> list | None:
    """a row's frame in points, from the size look's labels gave it (the crawl keeps it on the row)"""
    if isinstance(r.get('size'), list) and len(r['size']) == 2:
        w, h = r['size']
        return [r['c'][0] - w / 2, r['c'][1] - h / 2, w, h]
    return None


def under(rows: list[dict], x: float, y: float, f_of=frame_of) -> dict | None:
    """the row a tap at (x, y) lands on: the smallest whose frame holds the point (frames from f_of(row), else a 44 pt box
    round the centre, the least a control is), controls before text"""
    best = None
    for r in rows:
        f = f_of(r) if f_of else None
        if not f:
            c = r['c']
            f = [c[0] - 22, c[1] - 22, 44, 44]
        if f[0] <= x <= f[0] + f[2] and f[1] <= y <= f[1] + f[3]:
            rank = (0 if r.get('role') in CONTROLS or r.get('role') == FIELD else 1, f[2] * f[3])
            if best is None or rank < best[0]:
                best = (rank, r)
    return best[1] if best else None


@dataclass
class Place:
    node: str
    offset: float = 0.0


@dataclass
class Answer:
    kind: str                      # edge, stay, field, scroll, miss
    to: Place | None = None
    edge: dict | None = None
    why: str = ''

    @property
    def mapped(self) -> bool:
        return self.kind != 'miss'


class MapPlay:
    def __init__(self, m: dict, trees: dict[str, dict]):
        self.m = m
        self.ignore = patterns(m)
        self.nodes = {n['key']: n for n in m.get('nodes') or []}
        self.trees = trees
        self.edges: dict[tuple[str, str], dict] = {}
        self.backs: dict[str, dict] = {}
        for e in m.get('edges') or []:
            inp = e.get('input') or {}
            if inp.get('verb') == 'tap':
                self.edges.setdefault((e['from'], target_key(inp.get('target'))), e)
            elif inp.get('verb') == 'key' and inp.get('key') == 'back':
                self.backs.setdefault(e['from'], e)
        # each node's rows: at rest, and the content its list shows when scrolled (rows in content points: y + offset)
        self.rest: dict[str, list[dict]] = {}
        self.content: dict[str, list[dict]] = {}
        for k, n in self.nodes.items():
            t = trees.get(k) or {}
            self.rest[k] = body_rows(t)
            self.content[k] = [r for r in (n.get('scroll') or {}).get('content') or []]

    @classmethod
    def load(cls, root) -> 'MapPlay':
        root = Path(root)
        m = json.loads((root / 'map.json').read_text())
        trees = {}
        for n in m.get('nodes') or []:
            p = root / n['tree']
            trees[n['key']] = json.loads(p.read_text()) if p.is_file() else {}
        return cls(m, trees)

    # where a screen is
    def locate(self, tree: dict) -> Place | None:
        """the node a screen shows, and how far its list is scrolled: the node whose key it has (at rest), else the scrollable
        node whose content holds the screen's rows at one offset"""
        k = key_of(tree, self.ignore)
        if k in self.nodes:
            return Place(k, 0.0)
        body = body_rows(tree)
        if not body:
            return None
        best = None
        for nk, n in self.nodes.items():
            sc = n.get('scroll')
            if not sc or not self.content[nk]:
                continue
            got = self._fit(nk, body, sc)
            if got and (best is None or got[1] > best[1]):
                best = (Place(nk, got[0]), got[1])
        return best[0] if best and best[1] >= 0.9 else None

    def _fit(self, nk: str, body: list[dict], sc: dict) -> tuple[float, float] | None:
        """(offset, share of the screen's rows the node explains at it): fixed rows where they are at rest, the others in the
        content at y - offset"""
        fixed = {(row_name(r), round(r['c'][0] / GRID), round(r['c'][1] / GRID)) for r in self.rest[nk] if r.get('fixed')}
        fixed |= {(row_name(r), round(r['c'][0] / GRID), round(r['c'][1] / GRID)) for r in sc.get('fixed') or []}
        content: dict[str, list[dict]] = {}
        for r in self.content[nk]:
            content.setdefault(row_name(r), []).append(r)
        guesses = []
        for r in body:
            for c in content.get(row_name(r), []):
                if abs(c['c'][0] - r['c'][0]) <= SAME_PT:
                    guesses.append(c['c'][1] - r['c'][1])
        if not guesses:
            return None
        guesses.sort()
        off = guesses[len(guesses) // 2]
        lo, hi = sc.get('range') or [0, 0]
        if off < lo - SAME_PT or off > hi + SAME_PT:
            return None
        ok = 0
        for r in body:
            if (row_name(r), round(r['c'][0] / GRID), round(r['c'][1] / GRID)) in fixed:
                ok += 1
                continue
            if any(abs(c['c'][0] - r['c'][0]) <= SAME_PT and abs(c['c'][1] - off - r['c'][1]) <= SAME_PT
                   for c in content.get(row_name(r), [])):
                ok += 1
        return off, ok / len(body)

    def rows_at(self, place: Place) -> list[dict]:
        """what the screen shows at a place, in screen points: the rest rows when not scrolled, else the fixed rows and the
        content moved by the offset"""
        if not place.offset:
            return self.rest.get(place.node, [])
        sc = self.nodes[place.node].get('scroll') or {}
        tree = self.trees.get(place.node) or {}
        bar, h = states.status_bar(tree), tree.get('h') or 874
        out = [r for r in self.rest.get(place.node, []) if r.get('fixed')] + list(sc.get('fixed') or [])
        for r in self.content.get(place.node, []):
            y = r['c'][1] - place.offset
            if bar <= y <= h:
                out.append({**r, 'c': [r['c'][0], y]})
        return out

    # what an input does
    def tap(self, place: Place | None, x: float, y: float) -> Answer:
        if place is None:
            return Answer('miss', why='off-map')
        row = under(self.rows_at(place), x, y)
        if row is None:
            return Answer('stay', to=place, why='nothing there')
        if row.get('role') == FIELD:
            return Answer('field', to=place, why='local keyboard; its submit wakes a device')
        e = self.edges.get((place.node, target_key(target_of(row))))
        if e is None and row.get('id'):     # an edge the crawl named by its label (a tree with no ids)
            e = self.edges.get((place.node, target_key({'role': row.get('role') or '', 'label': states.norm_text(row.get('label') or '')})))
        if e is not None:
            to = Place(e['to'], place.offset if e['to'] == place.node else 0.0)
            return Answer('edge', to=to, edge=e)
        if row.get('role') not in CONTROLS:
            return Answer('stay', to=place, why='not a control')
        return Answer('miss', why='unmapped-control')

    def scroll(self, place: Place | None, dy: float) -> Answer:
        """dy: how far the content moves up (a finger moving up by dy)"""
        if place is None:
            return Answer('miss', why='off-map')
        sc = self.nodes[place.node].get('scroll')
        if not sc:
            return Answer('stay', to=place, why='nothing scrolls')
        lo, hi = sc.get('range') or [0, 0]
        return Answer('scroll', to=Place(place.node, max(lo, min(hi, place.offset + dy))))

    def back(self, place: Place | None) -> Answer:
        if place is None:
            return Answer('miss', why='off-map')
        e = self.backs.get(place.node)
        if e is None:
            return Answer('miss', why='unmapped-back')
        return Answer('edge', to=Place(e['to'], 0.0), edge=e)

    def same(self, want: Place | None, tree: dict) -> bool:
        """the screen is where the map said: the node, and the offset within a grid step or two"""
        if want is None:
            return False
        got = self.locate(tree)
        if got is None or got.node != want.node:
            return False
        return abs(got.offset - want.offset) <= 2 * GRID + SAME_PT
