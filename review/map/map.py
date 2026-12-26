#!/usr/bin/env python3
"""map.py: an app's state map, crawled on a live Frostline device, for a page that plays the app without one.

  map.py crawl APP --out DIR [--device NAME] [--up] [--budget 10m] [--from-map OLD_DIR] [--depth 3] [--priority VISITS.json]...
  map.py visit MAP_DIR [--device NAME] [--visitor random|person] [--steps 60] [--seed 1]

`crawl` walks one device running APP with taps, slow drags and backs, and writes a self-contained folder (MAP-FORMAT.md):
map.json, each node's accessibility tree, scene and picture, each edge's transition, and the scene's images once each. A
node's key is review/preview/states.py's tree hash of the screen at rest, the key a flow's review bundle gives the same
screen, so a crawled map and a bundle diff by key (review/preview/diff.py reads both). A list's scroll is part of its node: the
crawl drags it to the end and keeps the rows it showed, in content points, so a page scrolls it locally and a control it
revealed is an edge of the same node. Text fields are named, never typed into: a page answers them with its own keyboard and
wakes a device for the submit only.

With --from-map it walks the old map node by node along the old paths, checks each node's key on arrival, keeps every node
whose key is the same with its edges and files, and replays and explores only from nodes that are new or whose key changed. An
unchanged app needs one relaunch and no scene session.

`visit` is a scripted visitor on a live device. Each input is played on the device and asked of the map first (play.py): an
input the map answers and the device then agrees with is a hit.

It uses the public `frostline` CLI only: `look --only all --json` for the screen (its rows are the rows a flow's observe step
writes), `scene` for the scene records (docs/scene/FLS1.md §11), `tap`, `swipe`, `key back`, `type` and `relaunch`. The crawl
is meant to become `frostline map crawl` with these flags.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import random
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import play  # noqa: E402  (beside this file)
from play import FIELD, CONTROLS, MapPlay, Place, body_rows, key_of, states, target_key, target_of  # noqa: E402

FORMAT = 'frostline.map/1'
QUIET_S = 0.8           # a transition ends after this long without a scene commit
TRANSITION_CAP_S = 6.0  # or after this long, for a screen that never settles (its edge says so)
SETTLE_AGAIN_S = 1.0    # a re-crawl looks again this much later before it calls a screen changed
BACK_CAP_S = 1.2        # the back key's: on a screen with no back it changes nothing, and an animated screen never settles
RETURN = re.compile(r'(^|[^a-z])(home|back|close|done|cancel|dismiss)([^a-z]|$)', re.I)   # an app's own way back
SWEEP_MOST = 12         # drags down one list, at most
DRAG_PT = 300           # how far one drag moves the finger
SECURE_LABEL = '<secure field>'   # the kit's label for a secure field (canon/go/domain/observe/match.go SecureFieldLabel)


class Cli:
    """one device, through the public frostline CLI"""

    def __init__(self, name: str):
        self.name = name
        self.calls = 0

    def run(self, *argv: str, timeout: float = 180) -> dict:
        self.calls += 1
        r = subprocess.run(['frostline', '--device', self.name, *argv, '--json'], capture_output=True, text=True, timeout=timeout)
        try:
            return json.loads(r.stdout)
        except ValueError:
            return {'ok': False, 'raw': r.stdout[-300:], 'stderr': r.stderr[-300:]}

    def look(self) -> dict:
        """the screen: the flow's observe rows (look's rows without their refs), each with its accessibility id and whether it
        is a button where look's labels say so"""
        j = self.run('look', '--only', 'all', '--all-labels')
        return screen_of(j)

    def tap(self, x: float, y: float):
        self.run('tap', '%.1f' % x, '%.1f' % y)

    def key(self, k: str):
        self.run('key', k)

    def type(self, text: str):
        self.run('type', text)

    def drag(self, x: float, y1: float, y2: float):
        """a slow pan, so the list does not coast: 300 points of finger move it 290 (MEASURED, ParityLab, kit 4.38.48; a
        400 ms swipe held at its end still coasted 655)"""
        self.run('swipe', '%.1f' % x, '%.1f' % y1, '%.1f' % x, '%.1f' % y2, '800', '--curve', 'pan', '--settle')

    def fling(self, x: float, y1: float, y2: float):
        self.run('swipe', '%.1f' % x, '%.1f' % y1, '%.1f' % x, '%.1f' % y2)

    def relaunch(self, clear: bool = False):
        self.run('relaunch', *(['--clear-state'] if clear else []), timeout=300)

    def picture(self, path: Path):
        subprocess.run(['frostline', '--device', self.name, 'look', '--now', '--labels', '0', '--out', str(path)],
                       capture_output=True, timeout=60)

    def scene(self) -> 'Scene':
        return Scene(['frostline', '--device', self.name, 'scene'])

    def facts(self) -> tuple[dict | None, str]:
        dev = self.run('status').get('device_type')
        kit = subprocess.run(['frostline', 'version'], capture_output=True, text=True).stdout.split(' (')[0].strip()
        return dev, kit


def screen_of(look: dict) -> dict:
    ids = {}
    for lab in look.get('labels') or []:
        if isinstance(lab, dict) and lab.get('x') is not None:
            ids[(lab.get('label'), round(lab['x']), round(lab['y']))] = lab
    rows = []
    for r in look.get('rows') or []:
        if not isinstance(r, dict):
            continue
        row = {k: v for k, v in r.items() if k != 'ref'}
        c = row.get('c') or [0, 0]
        lab = ids.get((row.get('label'), round(c[0]), round(c[1])))
        if lab is not None:
            if lab.get('id'):
                row['id'] = lab['id']
            if lab.get('button'):
                row['button'] = True
            if lab.get('w') and lab.get('h'):
                row['size'] = [lab['w'], lab['h']]
        rows.append(row)
    return {'w': look.get('w'), 'h': look.get('h'), 'rows': rows, 'labels': look.get('labels') or []}


def tree_file(tree: dict) -> dict:
    """the tree as a review bundle writes it (FORMAT.md): w, h, rows; the rows keep their id, button and size besides"""
    return {'w': tree.get('w'), 'h': tree.get('h'), 'rows': tree.get('rows') or []}


def frame_of(r: dict) -> list | None:
    if r.get('size'):
        w, h = r['size']
        return [r['c'][0] - w / 2, r['c'][1] - h / 2, w, h]
    return None


def controls(tree: dict) -> list[dict]:
    return [r for r in body_rows(tree) if (r.get('role') in CONTROLS or r.get('button')) and r.get('role') != FIELD]


def fields(tree: dict) -> list[dict]:
    return [r for r in body_rows(tree) if r.get('role') == FIELD]


def find(tree: dict, target: dict) -> dict | None:
    want = target_key(target)
    for r in body_rows(tree):
        if target_key(target_of(r)) == want:
            return r
    return None


class Scene:
    """one `frostline scene` session, read on a thread. Keeps what a late viewer needs (the scene record, HELLO, the newest
    SNAPSHOT or checkpoint, the images it names, every record since: review/live/live.py's SceneSource), and a timed log of
    every record, for transitions"""

    def __init__(self, argv: list[str]):
        self.p = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        self.lock = threading.Lock()
        self.head = self.hello = self.base = None
        self.names: list[str] = []
        self.images: dict[str, tuple[dict, bytes]] = {}
        self.since: list[tuple[dict, bytes]] = []
        self.timed: list[tuple[float, dict, bytes]] = []
        self.last_commit = time.monotonic()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        out = self.p.stdout
        while True:
            line = out.readline()
            if not line:
                break
            try:
                rec = json.loads(line)
            except ValueError:
                break
            body = out.read(rec['bytes']) if rec.get('bytes') else b''
            if 'ok' in rec:
                continue
            now = time.monotonic()
            with self.lock:
                if 'scene' in rec:
                    self.head = (rec, body)
                elif 'img' in rec:
                    self.images[str(rec['img'])] = (rec, body)
                    self.since.append((rec, body))
                elif 'checkpoint' in rec or rec.get('tag') == 'snapshot':
                    self._rebase((rec, body), rec.get('images') or [])
                elif rec.get('tag') == 'hello':
                    self.hello, self.base, self.since = (rec, body), None, []
                elif self.base is not None:
                    self.since.append((rec, body))
                if rec.get('tag') in ('commit', 'snapshot'):
                    self.last_commit = now
                if 'checkpoint' not in rec:
                    self.timed.append((now, rec, body))
                    if len(self.timed) > 20000:
                        del self.timed[:10000]

    def _rebase(self, rec, names):
        self.names = [str(n) for n in names]
        keep = set(self.names)
        self.images = {h: r for h, r in self.images.items() if h in keep}
        self.base, self.since = rec, []

    def ready(self, timeout: float = 30) -> bool:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            with self.lock:
                if self.base is not None:
                    return True
            time.sleep(0.05)
        return False

    def catchup(self) -> list[tuple[dict, bytes]]:
        with self.lock:
            out = [r for r in (self.head, self.hello) if r]
            out += [self.images[n] for n in self.names if n in self.images]
            return out + ([self.base] if self.base else []) + list(self.since)

    def between(self, a: float, b: float) -> list[tuple[dict, bytes]]:
        with self.lock:
            return [(r, body) for t, r, body in self.timed if a <= t <= b]

    def quiet(self, since: float, cap: float = TRANSITION_CAP_S) -> tuple[float, bool]:
        """when the screen settled after since: no commit for QUIET_S; settled False when it never did within the cap"""
        end = since + cap
        while time.monotonic() < end:
            with self.lock:
                last = max(self.last_commit, since)
            if time.monotonic() - last >= QUIET_S:
                return last, True
            time.sleep(0.03)
        return end, False

    def close(self):
        try:
            self.p.stdin.close()
            self.p.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            self.p.kill()


def pack(recs: list[tuple[dict, bytes]]) -> bytes:
    """records in the relay's own framing (FLS1.md §11): a JSON line, then exactly `bytes` bytes; images left out"""
    out = bytearray()
    for rec, body in recs:
        if 'img' in rec:
            continue
        r = dict(rec)
        if body:
            r['bytes'] = len(body)
        out += json.dumps(r, separators=(',', ':'), sort_keys=True).encode() + b'\n' + body
    return bytes(out)


def moved(a: dict, b: dict) -> tuple[float, list[dict], list[dict]]:
    """how far a list moved between two screens (b's rows are a's moved up by dy), the rows that stayed put, and the rows that
    moved: matched by role and label, dy the median of the moves"""
    at: dict[str, list[dict]] = {}
    for r in body_rows(a):
        at.setdefault(play.row_name(r), []).append(r)
    moves, fixed = [], []
    for r in body_rows(b):
        for s in at.get(play.row_name(r), []):
            if abs(s['c'][0] - r['c'][0]) <= play.SAME_PT:
                d = s['c'][1] - r['c'][1]
                if abs(d) <= 1:
                    fixed.append(r)
                else:
                    moves.append(d)
                break
    if not moves:
        return 0.0, fixed, []
    moves.sort()
    dy = moves[len(moves) // 2]
    return dy, fixed, [r for r in body_rows(b) if r not in fixed]


class Crawl:
    def __init__(self, a, dev: Cli):
        self.a, self.dev, self.out = a, dev, Path(a.out)
        for sub in ('nodes', 'edges', 'assets'):
            (self.out / sub).mkdir(parents=True, exist_ok=True)
        self.t0 = time.monotonic()
        self.deadline = self.t0 + a.budget
        self.nodes: dict[str, dict] = {}
        self.trees: dict[str, dict] = {}
        self.edges: list[dict] = []
        self.missing: list[dict] = []
        self.scene: Scene | None = None
        self.stats = {'inputs': 0, 'relaunches': 0, 'backs': 0, 'drags': 0, 'looks': 0, 'nodes_kept': 0, 'nodes_changed': 0,
                      'nodes_new': 0, 'edges_kept': 0, 'edges_replayed': 0, 'scene_sessions': 0}
        self.old = None
        if a.from_map:
            self.old_dir = Path(a.from_map)
            self.old = json.loads((self.old_dir / 'map.json').read_text())
        self.priority = load_priority(a.priority or [])
        if self.old and a.ignore is None:
            a.ignore = (self.old.get('key') or {}).get('ignore') or []
        self.ignore = [re.compile(x) for x in a.ignore or []]

    # the device
    def log(self, msg: str):
        print('%7.1fs %s' % (time.monotonic() - self.t0, msg), flush=True)

    def left(self) -> bool:
        return time.monotonic() < self.deadline

    def look(self) -> tuple[dict, str]:
        self.stats['looks'] += 1
        t = self.dev.look()
        return t, key_of(t, self.ignore)

    def open_scene(self):
        if self.scene is not None:
            self.scene.close()
        self.scene = self.dev.scene()
        self.stats['scene_sessions'] += 1
        if not self.scene.ready():
            self.log('no SNAPSHOT from the scene session in 30 s')
        self.scene.quiet(time.monotonic())

    def run_input(self, inp: dict) -> tuple[float, float, bool]:
        t = time.monotonic()
        if inp['verb'] == 'tap':
            self.dev.tap(*inp['point'])
        elif inp['verb'] == 'key':
            self.dev.key(inp['key'])
        self.stats['inputs'] += 1
        if self.scene is None:
            return t, time.monotonic(), True
        end, settled = self.scene.quiet(t, BACK_CAP_S if inp['verb'] == 'key' else TRANSITION_CAP_S)
        return t, end, settled

    def relaunch(self, with_scene: bool = True):
        self.stats['relaunches'] += 1
        self.dev.relaunch(self.a.clear_state)
        # a scene session open across a relaunch stays up but carries nothing more (MEASURED on kit 4.38.48): a new one
        if with_scene or self.scene is not None:
            self.open_scene()

    def model(self) -> MapPlay:
        return MapPlay({'nodes': list(self.nodes.values()), 'edges': self.edges, 'key': {'ignore': self.a.ignore or []}}, self.trees)

    def where(self) -> tuple[dict, str, Place | None]:
        tree, k = self.look()
        return tree, k, self.model().locate(tree)

    def to_rest(self, node: str) -> bool:
        """the node's list back at its top: the status bar's scroll-to-top, else drags down"""
        tree, k, p = self.where()
        if k == node:
            return True
        if p is None or p.node != node:
            return False
        if states.status_bar(tree):     # a phone on its side has none: that point is the app's
            self.dev.tap(self.dev_w() / 2, 12)
            self.stats['inputs'] += 1
        for _ in range(SWEEP_MOST + 2):
            tree, k, p = self.where()
            if k == node or p is None or p.node != node:
                return k == node
            h = tree.get('h') or 874
            self.dev.drag(tree.get('w', 402) / 2, h * 0.3, h * 0.3 + DRAG_PT)
            self.stats['drags'] += 1
        return self.look()[1] == node

    def dev_w(self) -> float:
        t = next(iter(self.trees.values()), {})
        return t.get('w') or 402

    def onward(self, node: str) -> bool:
        """from a node on node's path (the back key often lands on one), the rest of node's path: no relaunch"""
        tree, here, p = self.where()
        if p is None or p.node not in self.nodes:
            return False
        have, want = self.nodes[p.node]['path'], self.nodes[node]['path']
        if want[:len(have)] != have:
            return False
        if p.offset:
            self.to_rest(p.node)
        for inp in want[len(have):]:
            self.replay(inp)
        tree, here, p = self.where()
        return p is not None and p.node == node

    def go_to(self, node: str) -> bool:
        """from a fresh launch, replay the inputs that reached node"""
        self.relaunch()
        for inp in self.nodes[node]['path']:
            self.replay(inp)
        return self.look()[1] == node

    def replay(self, inp: dict) -> tuple[float, float, bool]:
        """an edge's input again: scrolled to where its control shows, and tapped where that control is now"""
        if inp['verb'] != 'tap':
            return self.run_input(inp)
        tree, _ = self.look()
        row = find(tree, inp['target'])
        drags = 0
        while row is None and inp.get('scroll') and drags < SWEEP_MOST:
            h = tree.get('h') or 874
            self.dev.drag(tree.get('w', 402) / 2, h * 0.7, h * 0.7 - DRAG_PT)
            self.stats['drags'] += 1
            drags += 1
            tree, _ = self.look()
            row = find(tree, inp['target'])
        point = row['c'] if row else inp['point']
        return self.run_input({**inp, 'point': point})

    def back_to(self, node: str, frm: str | None) -> bool:
        """the back key the first time from a node (kept as the node's back edge: a page answers a back from it), then a known
        edge from here to node (an app's own Home or Back control), the back key, the rest of node's path from where that
        lands, and last a relaunch and node's path. node at any scroll counts"""
        self.stats['backs'] += 1
        tree, here, p = self.where()
        if p is not None and p.node == node:
            return True
        src = p.node if p is not None else here
        if src in self.nodes and not any(e['from'] == src and e['input']['verb'] == 'key' for e in self.edges):
            if self.back_key(src, node):
                return True
            tree, here, p = self.where()
            if p is not None and p.node == node:
                return True
        for e in self.edges:
            if e['from'] == here and e['to'] == node and e['input']['verb'] == 'tap':
                self.replay(e['input'])
                tree, here, p = self.where()
                if p is not None and p.node == node:
                    return True
                break
        if src in self.nodes and self.home_control(src, node):
            return True
        if any(e['from'] == src and e['input']['verb'] == 'key' and e['to'] != src for e in self.edges):
            self.run_input({'verb': 'key', 'key': 'back'})
            tree, here, p = self.where()
            if p is not None and p.node == node:
                return True
        return self.onward(node) or self.go_to(node)

    def home_control(self, src: str, node: str) -> bool:
        """an app's own Home, Back, Close or Done on src, tapped (and kept as src's edge): True when it reached node or a node
        on node's path, from where the rest of the path goes on"""
        for row, _ in self.candidates(src):
            t = target_of(row)
            if not RETURN.search(t.get('id') or t.get('label') or '') or self.explored(src, t):
                continue
            inp = {'verb': 'tap', 'point': [round(row['c'][0], 1), round(row['c'][1], 1)], 'target': t}
            t0, end, settled = self.run_input(inp)
            tree, k, p = self.where()
            to = p.node if p is not None else self.record_node(tree, self.nodes[src]['path'] + [inp])[0]
            self.record_edge(src, inp, t0, end, settled, to)
            if to == node or self.onward(node):
                return True
            return False
        return False

    def back_key(self, src: str, node: str | None = None) -> bool:
        """the back key from src, recorded as src's back edge; True when it reached node"""
        inp = {'verb': 'key', 'key': 'back'}
        t, end, settled = self.run_input(inp)
        tree, k, p = self.where()
        to = p.node if p is not None else self.record_node(tree, self.nodes[src]['path'] + [inp])[0]
        self.record_edge(src, inp, t, end, settled, to)
        return node is not None and to == node

    # the map
    def record_node(self, tree: dict, path: list[dict], scene: bool = True) -> tuple[str, bool]:
        k = key_of(tree, self.ignore)
        if k in self.nodes:
            return k, False
        self.trees[k] = tree_file(tree)
        (self.out / 'nodes' / (k + '.tree.json')).write_text(json.dumps(self.trees[k], sort_keys=True))
        node = {'key': k, 'id': k, 'tree': 'nodes/%s.tree.json' % k, 'path': path,
                'anchor': {'labels': [states.norm_text(r.get('label') or '') for r in controls(tree)][:3]}}
        if scene and self.scene is not None:
            recs = self.scene.catchup()
            raw = pack(recs)
            self.put_images(recs)
            (self.out / 'nodes' / (k + '.scene')).write_bytes(raw)
            node.update(scene='nodes/%s.scene' % k, images=[str(r['img']) for r, _ in recs if 'img' in r], scene_bytes=len(raw),
                        scene_gz_bytes=len(gzip.compress(raw, 6, mtime=0)), images_bytes=sum(len(b) for r, b in recs if 'img' in r))
        if self.a.pictures:
            self.dev.picture(self.out / 'nodes' / (k + '.png'))
            if (self.out / 'nodes' / (k + '.png')).is_file():
                node['image'] = 'nodes/%s.png' % k
        free = []
        for r in fields(tree):
            f = {'target': target_of(r), 'c': r['c'], 'role': FIELD, 'secure': r.get('label') == SECURE_LABEL, 'live_only': True}
            free.append(f)
            self.missing.append({'what': 'free-text', 'node': k, **f})
        node['free_text'] = free
        self.nodes[k] = node
        self.stats['nodes_new'] += 1
        return k, True

    def put_images(self, recs):
        for r, body in recs:
            if 'img' in r and not (self.out / 'assets' / (str(r['img']) + '.png')).exists():
                (self.out / 'assets' / (str(r['img']) + '.png')).write_bytes(body)

    def record_edge(self, frm: str, inp: dict, t: float, end: float, settled: bool, to: str) -> dict:
        e = {'from': frm, 'to': to, 'input': inp, 'ms': round((end - t) * 1000), 'settled': settled}
        if self.scene is not None:
            recs = self.scene.between(t, end + 0.01)
            raw = pack(recs)
            name = 'edges/%s--%s--%d.scene' % (frm, to, len(self.edges))
            (self.out / name).write_bytes(raw)
            self.put_images(recs)
            e.update(transition=name, commits=sum(1 for r, _ in recs if r.get('tag') == 'commit'), bytes=len(raw),
                     gz_bytes=len(gzip.compress(raw, 6, mtime=0)), images=[str(r['img']) for r, _ in recs if 'img' in r])
        self.edges.append(e)
        return e

    def sweep(self, node: str, tree: dict):
        """drag the node's list to its end, a drag at a time: the rows it shows on the way, in content points, the rows that
        never move, and the range. Then back to the top"""
        h, w = tree.get('h') or 874, tree.get('w') or 402
        offset, content, fixed, steps = 0.0, {}, None, []
        for r in body_rows(tree):
            content[(play.row_name(r), round(r['c'][0]), round(r['c'][1]))] = r
        prev = tree
        for _ in range(SWEEP_MOST):
            if not self.left():
                break
            self.dev.drag(w / 2, h * 0.7, h * 0.7 - DRAG_PT)
            self.stats['drags'] += 1
            cur, k = self.look()
            dy, still, went = moved(prev, cur)
            if dy < 2:
                break
            offset += dy
            steps.append(round(dy, 1))
            fixed = still if fixed is None else [r for r in fixed if any(play.row_name(r) == play.row_name(s) for s in still)]
            for r in went:
                c = [r['c'][0], round(r['c'][1] + offset, 1)]
                content.setdefault((play.row_name(r), round(c[0]), round(c[1])), {**r, 'c': c})
            prev = cur
        if not steps:
            return
        fixed_names = {(play.row_name(r), round(r['c'][0]), round(r['c'][1])) for r in fixed or []}
        rows = [r for kk, r in content.items() if kk not in fixed_names]
        self.nodes[node]['scroll'] = {'range': [0, round(offset, 1)], 'steps': steps, 'drag_pt': DRAG_PT,
                                      'slop_pt': round(DRAG_PT - sorted(steps)[len(steps) // 2], 1) if len(steps) > 1 else None,
                                      'fixed': fixed or [], 'content': sorted(rows, key=lambda r: (r['c'][1], r['c'][0]))}
        if not self.to_rest(node):
            self.log('%s: could not scroll back to the top' % node[:8])

    def candidates(self, node: str) -> list[tuple[dict, float]]:
        """what the crawl taps on a node: its controls at rest, then those its list reveals (with how far it scrolls first);
        the ones visitors tap most first (--priority), then in reading order"""
        rest = self.trees[node]
        out, seen = [], set()
        for r in controls(rest):
            k = target_key(target_of(r))
            if k not in seen:
                seen.add(k)
                out.append((r, 0.0))
        sc = self.nodes[node].get('scroll')
        h = self.trees[node].get('h') or 874
        for r in controls({**rest, 'rows': (sc or {}).get('content') or []}):
            k = target_key(target_of(r))
            if k not in seen:
                seen.add(k)
                out.append((r, max(0.0, r['c'][1] - h * 0.6)))
        out.sort(key=lambda x: (-self.priority.get(target_key(target_of(x[0])), 0), x[1] > 0, x[0]['c'][1] if not x[1] else x[1],
                                x[0]['c'][0]))
        return out[:self.a.actions] if self.a.actions else out

    def explored(self, node: str, target: dict) -> bool:
        k = target_key(target)
        return any(e['from'] == node and target_key(e['input'].get('target')) == k for e in self.edges)

    def depth(self, node: str) -> int:
        return sum(1 for inp in self.nodes[node]['path'] if inp['verb'] == 'tap')

    def crawl_from(self, start: str):
        """breadth first from start: every control of a node before the nodes they lead to. A visitor taps the first screens
        most, so they are mapped whole before the crawl goes deeper"""
        queue = [start]
        while queue and self.left():
            n = queue.pop(0)
            tree, here, p = self.where()
            if (p is None or p.node != n) and not self.reach(n):
                self.log('could not reach %s' % n[:8])
                continue
            queue += [m for m in self.explore(n) if self.depth(m) <= self.a.depth]

    def reach(self, node: str) -> bool:
        """to node from wherever the device is: on along its path from a node of it (backing up to one, a few times at most),
        else a relaunch and its path"""
        for _ in range(4):
            if self.onward(node):
                return True
            tree, here, p = self.where()
            if p is not None and p.node == node:
                return True
            if p is not None and not self.nodes[p.node]['path']:
                break       # the root, and node is not on from it: relaunch
            self.run_input({'verb': 'key', 'key': 'back'})
        return self.go_to(node)

    def explore(self, node: str) -> list[str]:
        """tap each of node's controls once, back to node after each; the new nodes found"""
        found: list[str] = []
        if 'scroll' not in self.nodes[node] and not self.nodes[node].get('swept'):
            self.nodes[node]['swept'] = True
            self.sweep(node, self.trees[node])
        for row, scroll in self.candidates(node):
            if not self.left():
                return found
            target = target_of(row)
            if self.explored(node, target):
                continue
            tree, here, p = self.where()
            if p is None or p.node != node:
                if not self.back_to(node, None) or not self.left():
                    self.log('lost the way back to %s' % node[:8])
                    return found
            inp = {'verb': 'tap', 'point': [round(row['c'][0], 1), round(row['c'][1], 1)], 'target': target}
            if scroll:
                inp['scroll'] = round(scroll, 1)
            if not scroll:
                self.to_rest(node)
            tree, _ = self.look()
            now = find(tree, target)
            if now is None and scroll:
                self.replay_scroll_to(tree, target)
                tree, _ = self.look()
                now = find(tree, target)
            if now is None:
                continue
            inp['point'] = [round(now['c'][0], 1), round(now['c'][1], 1)]
            t, end, settled = self.run_input(inp)
            tree2, k2, p2 = self.where()
            if p2 is not None and p2.node == node:
                to = node
                new = False
            else:
                to, new = self.record_node(tree2, self.nodes[node]['path'] + [inp])
            self.record_edge(node, inp, t, end, settled, to)
            self.log('%s -[%s]-> %s%s' % (node[:8], json.dumps(target)[:48], to[:8], ' new' if new else ''))
            if new:
                found.append(to)
            if to != node:
                if not self.left():
                    return found
                if not self.back_to(node, to):
                    self.log('lost the way back to %s' % node[:8])
                    return found
        return found

    def replay_scroll_to(self, tree: dict, target: dict):
        h, w = tree.get('h') or 874, tree.get('w') or 402
        for _ in range(SWEEP_MOST):
            self.dev.drag(w / 2, h * 0.7, h * 0.7 - DRAG_PT)
            self.stats['drags'] += 1
            tree, _ = self.look()
            if find(tree, target) is not None:
                return

    # --from-map
    def recheck(self) -> list[str]:
        """walk the old map along its paths, checking each node's key on arrival. A node whose key is the same is kept as it was,
        with its edges and files; the nodes to explore are those that are new or changed. No scene session unless one is"""
        old_nodes = {n['key']: n for n in self.old['nodes']}
        kids: dict[str, list[tuple[str, dict]]] = {}
        for k, n in old_nodes.items():
            if n['path']:
                parent = self.old_parent(n, old_nodes)
                if parent is not None:
                    kids.setdefault(parent, []).append((k, n['path'][-1]))
        root = self.old['root']
        tree, k = self.look()
        if k != root:
            self.log('the root changed: %s -> %s: a whole crawl' % (root[:8], k[:8]))
            self.stats['nodes_changed'] += 1
            self.relaunch()
            tree, _ = self.look()
            k, _ = self.record_node(tree, [])
            self.crawl_from(k)
            return
        self.keep(root, tree)

        def visit(node: str):
            for kid, inp in sorted(kids.get(node, []), key=lambda x: x[1].get('scroll', 0)):
                if not self.left():
                    return
                self.replay(inp)
                tree, k = self.look()
                if k != kid:            # with no scene session nothing waited for the screen to settle: once more, later
                    time.sleep(SETTLE_AGAIN_S)
                    tree, k = self.look()
                if k == kid:
                    self.keep(kid, tree)
                    self.log('%s kept' % kid[:8])
                    visit(kid)
                elif (p := self.model().locate(tree)) is None or p.node not in self.nodes:
                    self.changed(node, kid, inp)
                if not self.back_to_old(node):
                    self.log('lost the way back to %s' % node[:8])
                    return
        visit(root)

    def changed(self, node: str, kid: str, inp: dict):
        """an input of an unchanged node now reaches a screen with another key: the scene session opens (the first time), the
        input runs again for its transition, and the new screen is crawled from there"""
        self.stats['nodes_changed'] += 1
        if self.scene is None:
            self.open_scene()
        if not self.back_to_old(node):
            return
        t, end, settled = self.replay(inp)
        tree, _ = self.look()
        if key_of(tree, self.ignore) == kid:   # the same screen after all: kept, not crawled again
            self.stats['nodes_changed'] -= 1
            self.keep(kid, tree)
            return
        nk, new = self.record_node(tree, self.nodes[node]['path'] + [inp])
        self.stats['edges_replayed'] += 1
        self.record_edge(node, inp, t, end, settled, nk)
        self.log('%s changed: now %s' % (kid[:8], nk[:8]))
        if new and self.depth(nk) <= self.a.depth:
            self.crawl_from(nk)

    def old_parent(self, n: dict, old_nodes: dict) -> str | None:
        want = n['path'][:-1]
        return next((k for k, m in old_nodes.items() if m['path'] == want), None)

    def back_to_old(self, node: str) -> bool:
        tree, here, p = self.where()
        if p is not None and p.node == node:
            return True
        for e in self.edges:
            if e['from'] == here and e['to'] == node:
                self.replay(e['input'])
                tree, here, p = self.where()
                if p is not None and p.node == node:
                    return True
                break
        self.stats['backs'] += 1
        self.run_input({'verb': 'key', 'key': 'back'})
        tree, here, p = self.where()
        if p is not None and p.node == node:
            return True
        if self.onward(node):
            return True
        self.relaunch(with_scene=False)
        for inp in self.nodes[node]['path']:
            self.replay(inp)
        return self.look()[1] == node

    def keep(self, k: str, tree: dict):
        """an old node whose key is the same: its files and its edges, as they were"""
        n = next(x for x in self.old['nodes'] if x['key'] == k)
        for f in [n.get('tree'), n.get('scene'), n.get('image')]:
            if f and (self.old_dir / f).is_file() and not (self.out / f).exists():
                shutil.copyfile(self.old_dir / f, self.out / f)
        for h in n.get('images') or []:
            src = self.old_dir / 'assets' / (h + '.png')
            if src.is_file() and not (self.out / 'assets' / src.name).exists():
                shutil.copyfile(src, self.out / 'assets' / src.name)
        self.trees[k] = json.loads((self.old_dir / n['tree']).read_text())
        self.nodes[k] = dict(n)
        self.nodes[k]['kept'] = True
        self.stats['nodes_kept'] += 1
        for f in n.get('free_text') or []:
            self.missing.append({'what': 'free-text', 'node': k, **f})
        for e in self.old['edges']:
            if e['from'] == k:
                e2 = dict(e)
                if e.get('transition') and (self.old_dir / e['transition']).is_file():
                    shutil.copyfile(self.old_dir / e['transition'], self.out / e['transition'])
                for h in e.get('images') or []:
                    src = self.old_dir / 'assets' / (h + '.png')
                    if src.is_file() and not (self.out / 'assets' / src.name).exists():
                        shutil.copyfile(src, self.out / 'assets' / src.name)
                e2['kept'] = True
                self.edges.append(e2)
                self.stats['edges_kept'] += 1

    def run(self) -> dict:
        if self.a.up:
            j = self.dev.run('up', self.a.app, '--minutes', '120', timeout=600)
            if not j.get('ok'):
                sys.exit('up failed: %s' % json.dumps(j)[:400])
        if self.old:
            self.relaunch(with_scene=False)
            self.recheck()
            # an old edge whose end is no longer in the map goes: that screen changed, and the input's new edge is in
            keys = set(self.nodes)
            gone = [e for e in self.edges if e.get('kept') and e['to'] not in keys]
            self.edges = [e for e in self.edges if e not in gone]
            self.stats['edges_kept'] -= len(gone)
            self.stats['edges_dropped'] = len(gone)
            self.log('recheck: %d nodes kept, %d changed, %d new; %d edges kept, %d dropped' % (
                self.stats['nodes_kept'], self.stats['nodes_changed'], self.stats['nodes_new'], self.stats['edges_kept'], len(gone)))
        else:
            self.relaunch()
            tree, _ = self.look()
            root, _ = self.record_node(tree, [])
            self.crawl_from(root)
        if self.scene is not None:
            self.scene.close()
        return self.write()

    def write(self) -> dict:
        secs = time.monotonic() - self.t0
        for n in self.nodes.values():
            n.pop('swept', None)
        assets = sorted(p.name for p in (self.out / 'assets').iterdir())
        nb = sorted(n['scene_bytes'] for n in self.nodes.values() if 'scene_bytes' in n)
        ng = sorted(n['scene_gz_bytes'] for n in self.nodes.values() if 'scene_gz_bytes' in n)
        eb = sorted(e['bytes'] for e in self.edges if 'bytes' in e)
        eg = sorted(e['gz_bytes'] for e in self.edges if 'gz_bytes' in e)
        mid = lambda v: v[len(v) // 2] if v else None   # noqa: E731
        p95 = lambda v: v[min(len(v) - 1, int(len(v) * 0.95))] if v else None   # noqa: E731
        dev, kit = self.dev.facts()
        root = self.old['root'] if self.old and self.old['root'] in self.nodes else next(iter(self.nodes))
        bars = sorted({states.status_bar(self.trees.get(k) or {}) for k in self.nodes})   # one, but for an app that turns the screen
        m = {'format': FORMAT, 'created': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
             'app': {'name': self.a.app}, 'device': dev, 'kit': kit, 'root': root, 'from_map': self.a.from_map,
             'key': {'by': 'review/preview/states.py tree_hash(norm_rows(rows, ignore)) of the node at rest',
                     'status_bar_pt': bars if len(bars) > 1 else bars[0], 'grid_pt': states.GRID_PT, 'ignore': self.a.ignore or []},
             'nodes': list(self.nodes.values()), 'edges': self.edges, 'missing': self.missing,
             'assets': {'count': len(assets), 'bytes': sum((self.out / 'assets' / a).stat().st_size for a in assets)},
             'crawl': {'secs': round(secs, 1), 'budget_s': self.a.budget, 'nodes': len(self.nodes), 'edges': len(self.edges),
                       'self_edges': sum(e['from'] == e['to'] for e in self.edges),
                       'unsettled_edges': sum(not e.get('settled', True) for e in self.edges),
                       'scrolling_nodes': sum(1 for n in self.nodes.values() if n.get('scroll')),
                       'node_bytes_p50': mid(nb), 'node_gz_p50': mid(ng), 'node_bytes_max': nb[-1] if nb else None,
                       'edge_bytes_p50': mid(eb), 'edge_gz_p50': mid(eg), 'edge_bytes_p95': p95(eb), 'edge_gz_p95': p95(eg),
                       'cli_calls': self.dev.calls, **self.stats}}
        (self.out / 'map.json').write_text(json.dumps(m, indent=1, sort_keys=True))
        files = sorted(p for p in self.out.rglob('*') if p.is_file() and p.name != 'SHA256SUMS')
        (self.out / 'SHA256SUMS').write_text(''.join('%s  %s\n' % (hashlib.sha256(p.read_bytes()).hexdigest(), p.relative_to(self.out))
                                                     for p in files))
        return m


def load_priority(paths: list[str]) -> dict[str, int]:
    """how often visitors tapped each control (target_key -> taps), from `visit` logs: the crawl taps those first"""
    out: dict[str, int] = {}
    for p in paths:
        j = json.loads(Path(p).read_text())
        for r in j.get('rows') or []:
            if r.get('kind') == 'tap' and r.get('target'):
                k = target_key(r['target'])
                out[k] = out.get(k, 0) + 1
    return out


# ---- scripted visitors ----------------------------------------------------------------------------------------------------

def visit(a, model=None, dev: Cli | None = None) -> dict:
    """a scripted visitor on a live device. Each input is asked of the map (model: play.MapPlay, or any object with its locate,
    tap, scroll, back and same) and then played on the device. A hit: the map answered it, and the device agrees.

    random (seed 1 reproduces the first measurement's visitor): a random control (85 %), the back key (8 %) or a quick swipe (7 %)
    person: the larger and higher a control the likelier it is tapped (55 %), a slow drag down or up the list (15 %), the back
    key (10 %), a text field typed into and submitted (10 %), a tap off any control (10 %)"""
    model = model or MapPlay.load(a.map)
    dev = dev or Cli(a.device)
    rnd = random.Random(a.seed)
    dev.relaunch()
    time.sleep(2)
    rows_out = []

    def screen():
        return dev.look()

    def where(tree):
        return model.locate_tree(tree) if hasattr(model, 'locate_tree') else model.locate(tree)

    def same(want, tree):
        return model.same_tree(want, tree) if hasattr(model, 'same_tree') else model.same(want, tree)

    for i in range(a.steps):
        tree = screen()
        place = where(tree)
        h, w = tree.get('h') or 874, tree.get('w') or 402
        r = rnd.random()
        rec = {'i': i, 'node': place.node if place else None, 'offset': round(place.offset, 1) if place else None}
        cs = controls(tree)
        if a.visitor == 'random':
            kind = 'tap' if r < 0.85 and cs else 'back' if r < 0.93 else 'swipe'
        else:
            fs = fields(tree)
            kind = ('tap' if cs else 'miss-tap') if r < 0.55 else 'drag' if r < 0.70 else 'back' if r < 0.80 else \
                ('type' if fs else 'tap' if cs else 'miss-tap') if r < 0.90 else 'miss-tap'
        if kind == 'tap':
            if a.visitor == 'random':
                row = rnd.choice(cs)
            else:
                weights = [max(1.0, (frame_of(x) or [0, 0, 44, 44])[2] * (frame_of(x) or [0, 0, 44, 44])[3]) / (1 + x['c'][1] / 400)
                           for x in cs]
                row = rnd.choices(cs, weights=weights)[0]
            x, y = row['c']
            ans = model.tap(place, x, y)
            rec.update(target=target_of(row), role=row.get('role'))
            dev.tap(x, y)
        elif kind == 'miss-tap':
            x, y = rnd.uniform(20, w - 20), rnd.uniform(states.status_bar(tree) + 10, h - 40)
            ans = model.tap(place, x, y)
            dev.tap(x, y)
        elif kind == 'type':
            row = rnd.choice(fields(tree))
            x, y = row['c']
            ans = model.tap(place, x, y)
            dev.tap(x, y)
            time.sleep(0.6)
            dev.type('hello')
            rec.update(target=target_of(row), role=row.get('role'), field=ans.kind)
            # the field and the typing are the page's own; the submit wakes a device: always a miss of the map
            dev.key('return')
            kind = 'submit'
            ans = play.Answer('miss', why='free-text submit (live only)')
        elif kind == 'back':
            ans = model.back(place)
            dev.key('back')
        elif kind == 'swipe':
            ans = model.scroll(place, 200)
            dev.fling(200, 600, 400)
        else:   # drag
            down = rnd.random() < 0.7
            dy = DRAG_PT if down else -DRAG_PT
            sc = (model.nodes.get(place.node) or {}).get('scroll') if place else None
            slop = (sc or {}).get('slop_pt') or 0
            ans = model.scroll(place, dy - slop if down else dy + slop)
            dev.drag(w / 2, h * 0.7 if down else h * 0.3, h * 0.7 - DRAG_PT if down else h * 0.3 + DRAG_PT)
        time.sleep(1.2)
        after = screen()
        if kind in ('swipe', 'drag') and ans.kind == 'scroll':
            # a fling's end is the page's own physics; the place it ends at is where the device is, if the node still holds it
            got = where(after)
            hit = got is not None and got.node == ans.to.node
        else:
            hit = ans.mapped and same(ans.to, after)
        why = '' if hit else ans.why if not ans.mapped else 'wrong-place'
        if not hit and ans.mapped and kind not in ('swipe', 'drag'):
            time.sleep(1.5)
            if same(ans.to, screen()):
                why = 'timing'
        known = where(after) is not None
        rec.update(kind=kind, answer=ans.kind, hit=hit, why=why, landed=key_of(after, getattr(model, 'ignore', ())), landed_known=known)
        rows_out.append(rec)
        if not known and rnd.random() < 0.5:   # a visitor who got lost goes home
            dev.relaunch()
            time.sleep(2)
    taps = [x for x in rows_out if x['kind'] == 'tap']
    summary = {'visitor': a.visitor, 'seed': a.seed, 'steps': len(rows_out), 'taps': len(taps), 'tap_hits': sum(x['hit'] for x in taps),
               'hits': sum(x['hit'] for x in rows_out),
               'by_kind': {k: [sum(x['hit'] for x in rows_out if x['kind'] == k), sum(1 for x in rows_out if x['kind'] == k)]
                           for k in sorted({x['kind'] for x in rows_out})},
               'misses': {}}
    for x in rows_out:
        if not x['hit']:
            summary['misses'][x['why'] or '?'] = summary['misses'].get(x['why'] or '?', 0) + 1
    out = Path(a.out) if getattr(a, 'out', None) else Path(a.map) / ('visit-%s-%d.json' % (a.visitor, a.seed))
    out.write_text(json.dumps({'summary': summary, 'rows': rows_out}, indent=1))
    return summary


def parse_budget(s: str) -> float:
    m = re.fullmatch(r'(\d+(?:\.\d+)?)(s|m|h)?', s)
    if not m:
        raise argparse.ArgumentTypeError('a budget is like 600s, 10m or 1h')
    return float(m.group(1)) * {'s': 1, 'm': 60, 'h': 3600, None: 1}[m.group(2)]


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog='map.py', description=__doc__.split('\n\n')[0])
    sub = ap.add_subparsers(dest='cmd', required=True)
    c = sub.add_parser('crawl', help='crawl APP into a map folder')
    c.add_argument('app')
    c.add_argument('--out', required=True)
    c.add_argument('--device', default='map')
    c.add_argument('--up', action='store_true', help='start the device with APP first (else it must be up with APP)')
    c.add_argument('--budget', type=parse_budget, default=600.0)
    c.add_argument('--from-map', help='an earlier map folder: check its nodes by key, explore only new or changed ones')
    c.add_argument('--depth', type=int, default=3)
    c.add_argument('--actions', type=int, default=0, help='at most this many controls tapped per node (0: all)')
    c.add_argument('--priority', action='append', help='a `visit` log: the controls visitors tapped most are crawled first')
    c.add_argument('--no-pictures', dest='pictures', action='store_false', help='no PNG per node (a diff page shows none)')
    c.add_argument('--clear-state', action='store_true', help='relaunch with --clear-state between paths')
    c.add_argument('--ignore', action='append', metavar='REGEX',
                   help="text that changes on its own (diff.py --ignore takes the same): left out of every node's key")
    v = sub.add_parser('visit', help='a scripted visitor on a live device: how many of its inputs the map answers')
    v.add_argument('map')
    v.add_argument('--device', default='map')
    v.add_argument('--visitor', choices=('random', 'person'), default='random')
    v.add_argument('--steps', type=int, default=60)
    v.add_argument('--seed', type=int, default=1)
    v.add_argument('--out')
    a = ap.parse_args(argv)
    if a.cmd == 'visit':
        print(json.dumps(visit(a)))
        return 0
    m = Crawl(a, Cli(a.device)).run()
    print(json.dumps(m['crawl']))
    return 0


if __name__ == '__main__':
    sys.exit(main())
