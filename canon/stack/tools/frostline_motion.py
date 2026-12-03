"""frostline_motion.py (lab 4 L4-0196, L4-0197): `frostline motion` and the contact strip of `record --strip`. Pure Python (no numpy), so it runs wherever the CLI runs.

Source: the app's per-frame layer export (text_input.m verb "motion", L4-0196). Every display-link tick of the app, the observer
writes the layers whose presentation values changed (frame in screen points, opacity, effective opacity, transform scale /
rotation / translation, hidden) to FRAMES/frostline-motion.jsonl, a two-segment ring. Times are the app's CACurrentMediaTime,
which is the device's CLOCK_MONOTONIC (MEASURED lab 4 t74: the two agree within 6 us), so under `up --time-scale N` they are app
time, and they share a clock with `frostline record` (display.present).

A motion directory (what `motion stop DIR` writes):
  motion.jsonl     the export (older segment first), every line as the app wrote it
  tree-start.json  ui-tree at `motion start`; tree-stop.json at stop (labels for elements the layer records cannot name)
  summary.json     counts, walk cost, and `moved`: the elements that moved most

Analysis (`motion analyze`): for one element, every channel (cx, cy, w, h, opacity, scale, rotation) that changed is cut into
moves (a run of changing samples between two rests). Each move is normalised to progress p = (v - from) / (to - from) and fitted
by least squares (Nelder-Mead) with a continuous start time:
  linear        p = u,             u = (t - t0) / D clamped to [0, 1]
  cubic-bezier  p = B(u)           free control points; named when within 0.03 of a standard curve
                                   (linear, ease-in, ease-out, ease-in-out, iOS default ease (0.25,0.1,0.25,1))
  spring        p = 1 - e^(-z w t) (cos(wd t) + z w / wd sin(wd t))   (mass 1, zero initial velocity; CASpringAnimation)
                reported as response 2 pi / w, damping ratio z, bounce 1 - z (iOS 17 terms), stiffness w^2, damping 2 z w
The class with the lowest residual wins, with a penalty per free parameter (a spring must beat the bezier clearly, or show an
overshoot past 0.5 %). Duration = D for a curve; for a spring, the settle time (last sample more than 0.5 pt / 0.002 opacity / 0.002
scale from its final value). residual_rms is in progress units (0.01 = 1 % of the move).
"""
import json
import math
import os
import struct
import tempfile
import zlib
from pathlib import Path

CH = ('x', 'y', 'w', 'h', 'opacity', 'eff_opacity', 'sx', 'sy', 'rot', 'tx', 'ty', 'hidden')
CHANNELS = ('cx', 'cy', 'w', 'h', 'opacity', 'sx', 'sy', 'rot')   # what analyze looks at (eff_opacity via --channel)
EPS = {'cx': 0.25, 'cy': 0.25, 'w': 0.25, 'h': 0.25, 'x': 0.25, 'y': 0.25, 'opacity': 0.002, 'eff_opacity': 0.002,
       'sx': 0.001, 'sy': 0.001, 'rot': 0.001, 'tx': 0.25, 'ty': 0.25}
SETTLE = {'cx': 0.5, 'cy': 0.5, 'w': 0.5, 'h': 0.5, 'x': 0.5, 'y': 0.5, 'opacity': 0.002, 'eff_opacity': 0.002,
          'sx': 0.002, 'sy': 0.002, 'rot': 0.002, 'tx': 0.5, 'ty': 0.5}
NAMED = {'linear': (0.0, 0.0, 1.0, 1.0), 'ease-in': (0.42, 0.0, 1.0, 1.0), 'ease-out': (0.0, 0.0, 0.58, 1.0),
         'ease-in-out': (0.42, 0.0, 0.58, 1.0), 'ease (iOS default)': (0.25, 0.1, 0.25, 1.0)}
REST_S = 0.05   # a move ends when the value has not changed for this long (app seconds)


class MotionError(Exception):
    pass


# ---------------------------------------------------------------------------------------------------------------- loading
def segment_files(frames_dir):
    fr = Path(frames_dir)
    return [p for p in (fr / 'frostline-motion.1.jsonl', fr / 'frostline-motion.jsonl') if p.is_file()]


class Motion:
    """the export, replayed: frames [(n, t, m, ts, tt, us, nl)], layers {id: record}, per-layer sparse changes"""

    def __init__(self, src):
        src = Path(src)
        files = [src] if src.is_file() else ([src / 'motion.jsonl'] if (src / 'motion.jsonl').is_file() else segment_files(src))
        if not files:
            raise MotionError('no motion export in %s (frostline motion start, then stop DIR)' % src)
        self.dir = src if src.is_dir() else src.parent
        self.meta, self.layers, self.frames, self.end = None, {}, [], None
        self.changes = {}     # id -> [(frame index, values tuple or None for gone)]
        last_n = -1
        for f in files:
            with open(f, errors='replace') as fh:
                for line in fh:
                    try:
                        r = json.loads(line)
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


def resolve(mo, element):
    """layer id for --element: an id (number or #id), else a label (layer ax/text/identifier/name, exact then contains; the
    outermost matching layer wins), else a ui-tree node with that label matched to the layer whose frame fits it best"""
    if element is None:
        raise MotionError('--element LABEL|ID is required (frostline motion analyze shows what moved)')
    e = str(element).lstrip('#')
    if e.isdigit():
        if int(e) not in mo.layers:
            raise MotionError('no layer %s in this export' % e)
        return int(e)
    want = fold(element)
    for exact in (True, False):
        hits = [lid for lid, L in mo.layers.items() if lid in mo.changes and any(
            (fold(L[k]) == want if exact else want in fold(L[k])) for k in ('ax', 'tx', 'ai', 'n') if L.get(k))]
        if hits:
            hs = set(hits)
            outer = [h for h in hits if not _has_ancestor_in(mo, h, hs)]
            outer.sort(key=lambda h: (-mo.activity(h), mo.depth(h)))
            return outer[0]
    for tree in (mo.tree_start, mo.tree_stop):
        node = _tree_node(tree, want)
        if node:
            lid = _match_frame(mo, node['f'], mo.frames[0][1] if tree is mo.tree_start else mo.frames[-1][1])
            if lid:
                return lid
    raise MotionError('no element labelled %r in this export (frostline motion analyze DIR shows what moved)' % element)


def _has_ancestor_in(mo, lid, ids):
    p, seen = mo.layers.get(lid, {}).get('p'), set()
    while p and p not in seen:
        if p in ids:
            return True
        seen.add(p)
        p = mo.layers.get(p, {}).get('p')
    return False


def _tree_node(tree, want):
    nodes = (tree or {}).get('nodes') or []
    for exact in (True, False):
        for n in nodes:
            for k in ('label', 'text', 'id'):
                if n.get(k) and n.get('f') and (fold(n[k]) == want if exact else want in fold(n[k])):
                    return n
    return None


def _match_frame(mo, f, t):
    best, score = None, 0.0
    for lid in mo.changes:
        v = value_at(mo, lid, t)
        if not v:
            continue
        s = iou(f, v[:4])
        if s > score:
            best, score = lid, s
    return best if score >= 0.5 else None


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


# --------------------------------------------------------------------------------------------------------------- timeline
def channel_of(v, ch):
    if v is None:
        return None
    if ch == 'cx':
        return v[0] + v[2] / 2
    if ch == 'cy':
        return v[1] + v[3] / 2
    return v[CH.index(ch)]


def timeline(mo, lid, every=1):
    rows = []
    for k, (t, v) in enumerate(mo.series(lid)):
        if k % every:
            continue
        if v is None:
            rows.append({'t': round(t - mo.t0, 6), 'gone': True})
            continue
        rows.append({'t': round(t - mo.t0, 6), 'x': v[0], 'y': v[1], 'w': v[2], 'h': v[3], 'cx': round(v[0] + v[2] / 2, 3),
                     'cy': round(v[1] + v[3] / 2, 3), 'opacity': v[4], 'eff_opacity': v[5], 'sx': v[6], 'sy': v[7],
                     'rot': v[8], 'tx': v[9], 'ty': v[10], 'hidden': bool(v[11])})
    return rows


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


# ---------------------------------------------------------------------------------------------------------------- fitting
def bezier(u, x1, y1, x2, y2):
    """y of the cubic bezier (0,0)(x1,y1)(x2,y2)(1,1) at x = u (Newton, then bisection)"""
    if u <= 0:
        return 0.0
    if u >= 1:
        return 1.0
    cx, bx = 3 * x1, 3 * (x2 - x1) - 3 * x1
    ax = 1 - cx - bx
    cy, by = 3 * y1, 3 * (y2 - y1) - 3 * y1
    ay = 1 - cy - by
    s = u
    for _ in range(8):
        x = ((ax * s + bx) * s + cx) * s - u
        d = (3 * ax * s + 2 * bx) * s + cx
        if abs(x) < 1e-7:
            break
        if abs(d) < 1e-6:
            break
        s -= x / d
    if not (0 <= s <= 1) or abs(((ax * s + bx) * s + cx) * s - u) > 1e-5:
        lo, hi = 0.0, 1.0
        s = u
        for _ in range(40):
            x = ((ax * s + bx) * s + cx) * s
            if abs(x - u) < 1e-7:
                break
            if x < u:
                lo = s
            else:
                hi = s
            s = (lo + hi) / 2
    return ((ay * s + by) * s + cy) * s


def spring(t, w, z):
    if t <= 0:
        return 0.0
    if z < 1:
        wd = w * math.sqrt(1 - z * z)
        return 1 - math.exp(-z * w * t) * (math.cos(wd * t) + z * w / wd * math.sin(wd * t))
    if z == 1:
        return 1 - math.exp(-w * t) * (1 + w * t)
    r = math.sqrt(z * z - 1)
    a, b = -w * (z - r), -w * (z + r)
    return 1 - (b * math.exp(a * t) - a * math.exp(b * t)) / (b - a)


def nelder_mead(f, x0, steps, iters=600, tol=1e-12):
    n = len(x0)
    pts = [list(x0)] + [[x0[j] + (steps[j] if j == i else 0) for j in range(n)] for i in range(n)]
    vals = [f(p) for p in pts]
    for _ in range(iters):
        order = sorted(range(n + 1), key=lambda i: vals[i])
        pts, vals = [pts[i] for i in order], [vals[i] for i in order]
        if abs(vals[-1] - vals[0]) < tol:
            break
        c = [sum(p[j] for p in pts[:-1]) / n for j in range(n)]
        xr = [c[j] + (c[j] - pts[-1][j]) for j in range(n)]
        fr = f(xr)
        if fr < vals[0]:
            xe = [c[j] + 2 * (c[j] - pts[-1][j]) for j in range(n)]
            fe = f(xe)
            pts[-1], vals[-1] = (xe, fe) if fe < fr else (xr, fr)
        elif fr < vals[-2]:
            pts[-1], vals[-1] = xr, fr
        else:
            xc = [c[j] + 0.5 * (pts[-1][j] - c[j]) for j in range(n)]
            fc = f(xc)
            if fc < vals[-1]:
                pts[-1], vals[-1] = xc, fc
            else:
                for i in range(1, n + 1):
                    pts[i] = [pts[0][j] + 0.5 * (pts[i][j] - pts[0][j]) for j in range(n)]
                    vals[i] = f(pts[i])
    i = min(range(n + 1), key=lambda k: vals[k])
    return pts[i], vals[i]


def _clamp01(v):
    return 0.0 if v < 0 else 1.0 if v > 1 else v


def fit_move(ts, ps, t_rest, t_first, t_last):
    """fits for one normalised move: ts app seconds, ps progress. t_rest = last sample at rest before it, t_first = first moved
    sample, t_last = first sample of the final rest. Returns {class: fit}"""
    n = len(ts)
    fits = {}
    t0g = (t_rest + t_first) / 2
    Dg = max(1e-3, t_last - t0g)

    def sse_curve(fn):
        return lambda q: sum((fn(_clamp01((t - q[0]) / q[1]) if q[1] > 1e-4 else 1.0, q) - p) ** 2 for t, p in zip(ts, ps)) + \
            (1e3 if q[1] <= 1e-4 else 0.0)
    # linear
    lin_fn = sse_curve(lambda u, q: u)
    q, e = nelder_mead(lin_fn, [t0g, Dg], [Dg / 10, Dg / 10])
    fits['linear'] = {'t0': q[0], 'duration': q[1], 'sse': e, 'k': 2}
    # bezier, from a few named starts
    best = None
    for name, (x1, y1, x2, y2) in NAMED.items():
        fn = lambda q: sum((bezier(_clamp01((t - q[0]) / q[1]) if q[1] > 1e-4 else 1.0, _clamp01(q[2]), q[3], _clamp01(q[4]), q[5]) - p) ** 2
                           for t, p in zip(ts, ps)) + (1e3 if q[1] <= 1e-4 else 0.0)
        q, e = nelder_mead(fn, [t0g, Dg, x1, y1, x2, y2], [Dg / 10, Dg / 10, 0.1, 0.1, 0.1, 0.1], iters=900)
        if best is None or e < best[1]:
            best = (q, e)
    q, e = best
    fits['cubic-bezier'] = {'t0': q[0], 'duration': q[1], 'control_points': [round(_clamp01(q[2]), 3), round(q[3], 3),
                                                                             round(_clamp01(q[4]), 3), round(q[5], 3)], 'sse': e, 'k': 6}
    # spring: start at the rest/first midpoint; omega from the time to first reach the target
    over = max(ps) > 1.0
    reach = next((t for t, p in zip(ts, ps) if p >= 0.98), t_last)
    best = None
    for z0 in (0.3, 0.5, 0.7, 0.9, 1.0):
        w0 = max(1.0, 2.5 / max(1e-3, reach - t0g))
        fn = lambda q: sum((spring(t - q[0], q[1], q[2]) - p) ** 2 for t, p in zip(ts, ps)) + \
            (1e3 if q[1] <= 0 or q[2] <= 0.01 or q[2] > 3 else 0.0)
        q, e = nelder_mead(fn, [t0g, w0, z0], [Dg / 10, w0 / 4, 0.1], iters=700)
        if best is None or e < best[1]:
            best = (q, e)
    q, e = best
    fits['spring'] = {'t0': q[0], 'omega': q[1], 'zeta': q[2], 'sse': e, 'k': 3, 'overshoot_seen': over}
    for f in fits.values():
        f['rms'] = math.sqrt(f['sse'] / max(1, n))
    return fits


def classify(fits, n, max_p):
    """pick the class: least residual with a penalty per parameter; a spring needs a real overshoot or a clear win"""
    def score(f):
        return n * math.log(max(f['sse'], 1e-12) / max(n, 1)) + f['k'] * math.log(max(n, 2)) * 1.5
    lin, bez, spr = fits['linear'], fits['cubic-bezier'], fits['spring']
    if max_p > 1.005 and spr['zeta'] < 1:
        return 'spring'
    cands = [('linear', lin), ('cubic-bezier', bez)]
    if spr['rms'] < 0.6 * min(lin['rms'], bez['rms']):
        cands.append(('spring', spr))
    return min(cands, key=lambda c: score(c[1]))[0]


def name_bezier(cp):
    best, dist = None, 9.0
    for name, ref in NAMED.items():
        d = max(abs(bezier(u / 40.0, *cp) - bezier(u / 40.0, *ref)) for u in range(41))
        if d < dist:
            best, dist = name, d
    return (best if dist <= 0.03 else None), round(dist, 4)


def find_moves(ts, vs, ch):
    """[(i_rest, i_first, i_last)]: i_rest = last sample at the old value, i_first = first changed sample, i_last = first
    sample of the new rest (the value then holds for REST_S)"""
    eps = EPS.get(ch, 0.25)
    moves, i, n = [], 1, len(vs)
    while i < n:
        if vs[i] is None or vs[i - 1] is None or abs(vs[i] - vs[i - 1]) <= eps * 0.2:
            i += 1
            continue
        i_rest, i_first = i - 1, i
        j, last_change = i, i
        while j < n and vs[j] is not None:
            if abs(vs[j] - vs[j - 1]) > eps * 0.2:
                last_change = j
            elif ts[j] - ts[last_change] >= REST_S:
                break
            j += 1
        if abs(vs[last_change] - vs[i_rest]) > eps or max(abs(v - vs[i_rest]) for v in vs[i_first:last_change + 1]) > eps * 4:
            moves.append((i_rest, i_first, last_change))
        i = max(j, last_change + 1)
    # a spring's late swings are smaller than the rest threshold for a moment at each turn: a small move soon after a big one is
    # the same motion's tail, not a new move (MEASURED lab 4 t74: CASpringAnimation zeta 0.5 split at 1.1 s, 1.2 pt left)
    merged = []
    for m in moves:
        if merged:
            p = merged[-1]
            amp_p = abs(vs[p[2]] - vs[p[0]]) + max(abs(v - vs[p[0]]) for v in vs[p[1]:p[2] + 1])
            amp_m = max(abs(v - vs[m[0]]) for v in vs[m[1]:m[2] + 1])
            if ts[m[0]] - ts[p[2]] < 0.3 and amp_m < 0.1 * amp_p:
                merged[-1] = (p[0], p[1], m[2])
                continue
        merged.append(m)
    return merged


def analyze(mo, lid, channels=None, min_move=None):
    ser = [(t, v) for t, v in mo.series(lid)]
    if not ser:
        raise MotionError('element %s never appeared in the export' % lid)
    ts = [t for t, _ in ser]
    out = []
    for ch in channels or CHANNELS:
        vs = [channel_of(v, ch) for _, v in ser]
        for i_rest, i_first, i_last in find_moves(ts, vs, ch):
            v_from, v_to = vs[i_rest], vs[i_last]
            if abs(v_to - v_from) < (min_move if min_move is not None else EPS.get(ch, 0.25) * 4):
                continue
            # fit window: from the rest sample to REST_S after the end (the settle tail matters for a spring)
            j = i_last
            while j + 1 < len(ts) and ts[j + 1] - ts[i_last] <= max(REST_S, 0.1) and vs[j + 1] is not None:
                j += 1
            k0 = max(0, i_rest - 2)
            ks = [k for k in range(k0, j + 1) if vs[k] is not None]   # a layer can be absent just before it moves in
            wt = [ts[k] for k in ks]
            wp = [(vs[k] - v_from) / (v_to - v_from) for k in ks]
            fits = fit_move(wt, wp, ts[i_rest], ts[i_first], ts[i_last])
            max_p = max(wp)
            cls = classify(fits, len(wt), max_p)
            f = fits[cls]
            settle_tol = SETTLE.get(ch, 0.5)
            last_off = max((k for k in range(i_first, i_last + 1) if vs[k] is not None and abs(vs[k] - v_to) > settle_tol), default=i_first)
            settle_t = ts[min(last_off + 1, len(ts) - 1)]
            m = {'channel': ch, 'from': round(v_from, 4), 'to': round(v_to, 4), 'class': cls,
                 'start_s': round(f['t0'] - mo.t0, 5), 'measured': {
                     'first_moved_s': round(ts[i_first] - mo.t0, 5), 'last_rest_before_s': round(ts[i_rest] - mo.t0, 5),
                     'settled_s': round(settle_t - mo.t0, 5), 'samples': i_last - i_rest + 1,
                     'frame_step_ms': round(1000 * (ts[i_last] - ts[i_rest]) / max(1, i_last - i_rest), 2)},
                 'residual_rms': round(f['rms'], 5), 'overshoot_pct': round(max(0.0, (max_p - 1) * 100), 2)}
            if cls == 'spring':
                w, z = f['omega'], f['zeta']
                m['spring'] = {'response_s': round(2 * math.pi / w, 4), 'damping_ratio': round(z, 4), 'bounce': round(1 - z, 4),
                               'stiffness': round(w * w, 3), 'damping': round(2 * z * w, 3), 'mass': 1,
                               'overshoot_pct_model': round(100 * math.exp(-math.pi * z / math.sqrt(1 - z * z)), 2) if z < 1 else 0.0}
                m['duration_s'] = round(settle_t - f['t0'], 4)
                m['settle_s'] = m['duration_s']
            else:
                m['duration_s'] = round(f['duration'], 4)
                m['settle_s'] = round(settle_t - f['t0'], 4)
                if cls == 'cubic-bezier':
                    m['cubic_bezier'] = f['control_points']
                    nm, dist = name_bezier(f['control_points'])
                    m['curve'] = nm or 'custom'
                    m['nearest_named_distance'] = dist
                else:
                    m['curve'] = 'linear'
            m['alternatives'] = {k: round(v['rms'], 5) for k, v in fits.items()}
            if ts[i_last] - ts[-1] > -REST_S or ser[i_last][1] is None:   # still moving when the export ended
                m['truncated'] = True
                m['note'] = 'the export ended before this move settled: duration and class are of the part seen (record longer)'
            sp = fits['spring']
            if cls != 'spring' and sp['rms'] <= 1.25 * f['rms'] and sp['zeta'] > 0:
                # a critically damped spring and an ease curve can look alike over one move (MEASURED: NetNewsWire's sheet,
                # bezier rms 0.0069, spring zeta 1.02 rms 0.0079): give the agent both readings
                w, z = sp['omega'], sp['zeta']
                m['also_fits'] = {'class': 'spring', 'residual_rms': round(sp['rms'], 5), 'response_s': round(2 * math.pi / w, 4),
                                  'damping_ratio': round(z, 4), 'stiffness': round(w * w, 3), 'damping': round(2 * z * w, 3)}
            out.append(m)
    out.sort(key=lambda m: m['start_s'])
    return out


# ---------------------------------------------------------------------------------------------------------------- stutter
def stutter(mo, lid=None, period_s=None):
    """display-link ticks the app missed (main thread busy: no tick, so no app frame) on its own clock; with an element, also
    ticks where it held still in the middle of a move"""
    ts = [f[1] for f in mo.frames]
    d = sorted(b - a for a, b in zip(ts, ts[1:]))
    if not d:
        return {'frames': len(ts), 'hitches': []}
    P = period_s or d[len(d) // 2]
    hitches = []
    for a, b in zip(mo.frames, mo.frames[1:]):
        dt = b[1] - a[1]
        if dt > 1.5 * P:
            hitches.append({'t_s': round(a[1] - mo.t0, 4), 'gap_ms': round(dt * 1000, 2), 'missed': int(round(dt / P)) - 1})
    span = ts[-1] - ts[0]
    out = {'frames': len(ts), 'span_s': round(span, 4), 'period_ms': round(P * 1000, 3), 'target_fps': round(1 / P, 2),
           'app_fps': round((len(ts) - 1) / span, 2) if span > 0 else None, 'missed_total': sum(h['missed'] for h in hitches),
           'hitches': hitches, 'source': 'the app\'s display-link ticks (its own frame clock, app time)'}
    if lid is not None:
        ser = mo.series(lid)
        held = []
        for ch in ('cx', 'cy', 'opacity', 'sx'):
            vs = [channel_of(v, ch) for _, v in ser]
            st = [t for t, _ in ser]
            for i_rest, i_first, i_last in find_moves(st, vs, ch):
                for k in range(i_first + 1, i_last):
                    if vs[k] is not None and vs[k - 1] is not None and abs(vs[k] - vs[k - 1]) <= EPS[ch] * 0.2 and \
                            abs(vs[k + 1] - vs[k]) > EPS[ch] * 0.2:
                        held.append({'t_s': round(st[k] - mo.t0, 4), 'channel': ch})
        out['element'] = mo.describe(lid)
        out['element_held_frames'] = held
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
    rows = b''.join(b'\x00' + rgba[y * w * 4:(y + 1) * w * 4] for y in range(h))

    def chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff)
    Path(path).write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 6, 0, 0, 0)) +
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

    def line(self, x0, y0, x1, y1, c, wid=1):
        n = int(max(abs(x1 - x0), abs(y1 - y0))) + 1
        for i in range(n + 1):
            x, y = x0 + (x1 - x0) * i / n, y0 + (y1 - y0) * i / n
            self.rect(int(round(x)) - wid // 2, int(round(y)) - wid // 2, wid, wid, c)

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
    """L4-0231: the export's span: first to last frame, or the capture window (motion start to stop) when longer (a still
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


def strip(rec_dir, out_png, every_ms=None, count=12, start_ms=None, end_ms=None, cols=None, crop=None, tile_w=None,
          motion=None, element=None, times=None):
    """a contact sheet: the frame on screen at fixed app-time steps, labelled with the time (ms from start_ms). crop = x,y,w,h in
    points, or an element of a motion export (its bounds over the window, padded). Returns a summary dict."""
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
    mo, lid = None, None
    if motion is not None and element is not None:
        mo = motion if isinstance(motion, Motion) else Motion(motion)
        lid = resolve(mo, element)
    # default window: the element's moves (with --element), else from just before the first changed frame to the last one
    a0, b0 = t_first, t_last
    epoch = _rec_epoch_s(fj, rows)
    if lid is not None and epoch is not None and start_ms is None and end_ms is None:
        ms = analyze(mo, lid)
        if ms:
            s0 = min(m['start_s'] for m in ms) + mo.t0
            s1 = max(m['start_s'] + max(m['duration_s'], m.get('settle_s') or 0) for m in ms) + mo.t0
            a0, b0 = max(t_first, (s0 - epoch) * 1000 - 50), min(t_last, (s1 - epoch) * 1000 + 100)
    elif len(rows) > 2:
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
    if lid is not None:
        boxes = []
        for t, _ in picks:
            v = value_at(mo, lid, epoch + t / 1000.0) if epoch is not None else None
            if v:
                boxes.append(v[:4])
        if boxes:
            x0 = min(bx[0] for bx in boxes) - 12
            y0 = min(bx[1] for bx in boxes) - 12
            x1 = max(bx[0] + bx[2] for bx in boxes) + 12
            y1 = max(bx[1] + bx[3] for bx in boxes) + 12
            crop = (x0, y0, x1 - x0, y1 - y0)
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


# ------------------------------------------------------------------------------------------------------------------- plot
def plot(mo, lid, move, out_png, w=640, h=360):
    """one move: the samples (dots) and the fitted curve (line), progress against app time"""
    ser = mo.series(lid)
    ch = move['channel']
    t0 = move['start_s'] + mo.t0
    D = max(move['duration_s'], move.get('settle_s') or 0, 0.05)
    lo, hi = t0 - 0.1 * D, t0 + 1.25 * D
    pts = [(t, channel_of(v, ch)) for t, v in ser if v and lo <= t <= hi]
    a, b = move['from'], move['to']
    prog = [(t, (v - a) / (b - a)) for t, v in pts]
    pmin = min([0.0] + [p for _, p in prog]) - 0.05
    pmax = max([1.0] + [p for _, p in prog]) + 0.08
    cv = Canvas(w, h)
    L, R, T, B = 56, 16, 34, 40
    X = lambda t: L + (t - lo) / (hi - lo) * (w - L - R)
    Y = lambda p: h - B - (p - pmin) / (pmax - pmin) * (h - T - B)
    for p in (0.0, 1.0):
        cv.line(L, Y(p), w - R, Y(p), (210, 210, 210, 255))
    cv.line(L, h - B, w - R, h - B, (120, 120, 120, 255))
    cv.line(L, T, L, h - B, (120, 120, 120, 255))
    cv.text(4, int(Y(1.0)) - 7, '1.0', (90, 90, 90, 255))
    cv.text(4, int(Y(0.0)) - 7, '0.0', (90, 90, 90, 255))
    prev = None
    for i in range(201):
        t = lo + (hi - lo) * i / 200
        p = _model(move, t - t0)
        q = (X(t), Y(p))
        if prev:
            cv.line(prev[0], prev[1], q[0], q[1], (230, 80, 40, 255), 2)
        prev = q
    for t, p in prog:
        cv.rect(int(X(t)) - 2, int(Y(p)) - 2, 5, 5, (30, 90, 220, 255))
    title = '%s %s %s' % (mo.name(lid) or ('#%d' % lid), ch, move['class'])
    if move.get('curve'):
        title += ' ' + move['curve']
    if move.get('spring'):
        title += ' zeta=%.2f resp=%.3fs' % (move['spring']['damping_ratio'], move['spring']['response_s'])
    cv.text(8, 8, title[:50], (20, 20, 20, 255))
    cv.text(L, h - B + 10, 'dur %.0f ms  overshoot %.1f%%  rms %.3f' % (move['duration_s'] * 1000, move['overshoot_pct'],
                                                                         move['residual_rms']), (20, 20, 20, 255))
    cv.save(out_png)
    return str(out_png)


def _model(move, dt):
    if move['class'] == 'spring':
        s = move['spring']
        return spring(dt, 2 * math.pi / s['response_s'], s['damping_ratio'])
    u = _clamp01(dt / move['duration_s']) if move['duration_s'] > 0 else 1.0
    if move['class'] == 'linear':
        return u
    return bezier(u, *move['cubic_bezier'])


# ------------------------------------------------------------------------------------------------------------ export copy
def collect(frames_dir, out_dir, max_mb=512):
    """Merge the ring's segments in bounded chunks, enforcing the budget during copying."""
    try:
        limit = float(max_mb) * 1e6
    except (TypeError, ValueError, OverflowError):
        limit = float('nan')
    if not math.isfinite(limit) or limit <= 0:
        raise MotionError('--max-mb must be finite and positive')
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    segs = segment_files(frames_dir)
    total = sum(p.stat().st_size for p in segs)
    if total > limit:
        raise MotionError('the export is %.0f MB, over --max-mb %g' % (total / 1e6, max_mb))
    tmp = None
    try:
        # lab 5 r5: not tempfile (always 0600, which also zeroes the stage directory's ACL mask): the installed client's
        # caller could not read motion.jsonl back out of its stage ("Permission denied", stage left behind). 0666 under
        # the process umask is what every other file of the export gets (frostline.py _stage_umask).
        tmp = out / ('.motion-%d-%s' % (os.getpid(), os.urandom(6).hex()))
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_CLOEXEC', 0), 0o666)
        with os.fdopen(fd, 'wb') as target:
            total = 0
            for segment in segs:
                with segment.open('rb') as source:
                    while True:
                        block = source.read(1 << 20)
                        if not block:
                            break
                        total += len(block)
                        if total > limit:
                            raise MotionError('the export grew over --max-mb %g while copying' % max_mb)
                        target.write(block)
        os.replace(tmp, out / 'motion.jsonl')
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)
    return out / 'motion.jsonl', total


# ------------------------------------------------------------------------------------------------------------------ take (change points)
# `frostline take`: what a take's frame rows say, as text, and which frames deserve a tile. Pure functions
# of frames.json rows (t_ms = app ms from the start; content_new / flicker where the recorder knows the pixels).
TAKE_SLOT_MS = 1000.0 / 60       # a 60 Hz present slot
TAKE_JOIN_MS = 250.0             # presents closer than this belong to one change
TAKE_PAUSE_MS = 100.0            # a gap longer than this inside a change is a pause, not a slow frame
TAKE_LATE = 1.5                  # an interval over this many slots is late
TAKE_GAP = 2.0                   # ... and over this many slots (up to the pause) is a gap in the motion


def take_analysis(rows, still_ms=800.0):
    """{changes, still_at_ms, late, gaps, flicker, change_source}: the change timeline and the anomalies a take shows, from its frame rows.
    A row that carries content_new says whether its pixels are new; a row without it (a native take) counts as a change: every present."""
    known = any('content_new' in r for r in rows)
    moving = [r for r in rows if not r.get('before_start') and r.get('i', 1) != 0 and r.get('t_ms') is not None]
    ch = [r for r in moving if r.get('content_new', True)]
    segs = []
    for r in ch:
        t = float(r['t_ms'])
        if segs and t - segs[-1]['end_ms'] <= TAKE_JOIN_MS:
            segs[-1]['end_ms'], segs[-1]['frames'] = t, segs[-1]['frames'] + 1
        else:
            segs.append({'start_ms': t, 'end_ms': t, 'frames': 1})
    for sg in segs:
        sg['start_ms'], sg['end_ms'] = round(sg['start_ms'], 1), round(sg['end_ms'], 1)
    last_t = float(rows[-1]['t_ms']) if rows and rows[-1].get('t_ms') is not None else 0.0
    still_at = segs[-1]['end_ms'] if segs else None
    late, worst, gaps = 0, 0.0, []
    for sg in segs:
        ts = [float(r['t_ms']) for r in ch if sg['start_ms'] - 0.05 <= float(r['t_ms']) <= sg['end_ms'] + 0.05]
        for x, y in zip(ts, ts[1:]):
            d = y - x
            if d > TAKE_LATE * TAKE_SLOT_MS and d <= TAKE_PAUSE_MS:
                late += 1
                worst = max(worst, d)
                if d > TAKE_GAP * TAKE_SLOT_MS and len(gaps) < 8:
                    gaps.append({'t_ms': round(x, 1), 'gap_ms': round(d, 1)})
    flick = [round(float(r['t_ms']), 1) for r in moving if r.get('flicker')][:8]
    return {'changes': segs, 'still_at_ms': still_at, 'last_present_ms': round(last_t, 1),
            'late': {'count': late, 'worst_ms': round(worst, 1)}, 'gaps': gaps, 'flicker_ms': flick,
            'change_source': 'pixels' if known else 'presents'}


def take_tiles(an, n=12, first_ms=0.0):
    """app-ms of the n frames worth a tile: the frame before the motion, the start and end of every change, the first still frame, then the
    rest spent inside the changes in proportion to their length (an 800 ms animation in a 20 s take gets most of the tiles)"""
    segs = an['changes']
    if not segs:
        return [round(first_ms, 1)]
    anchors = [first_ms]
    for sg in segs:
        anchors += [max(first_ms, sg['start_ms'] - 17.0), sg['start_ms'], sg['end_ms']]
    anchors.append(max(an['last_present_ms'], segs[-1]['end_ms'] + 1.0))
    anchors = sorted(set(round(t, 1) for t in anchors))
    out = []
    for t in anchors:   # drop an anchor that is within a frame of the one before it
        if not out or t - out[-1] >= 12.0:
            out.append(t)
    if len(out) > n:   # more anchors than tiles: keep the first and last, thin the middle evenly
        keep = [out[0]] + [out[round(k * (len(out) - 1) / (n - 1))] for k in range(1, n - 1)] + [out[-1]]
        out = sorted(set(keep))
    spare = n - len(out)
    total = sum(max(1.0, sg['end_ms'] - sg['start_ms']) for sg in segs)
    extra = []
    for sg in segs:
        span = sg['end_ms'] - sg['start_ms']
        k = int(spare * max(1.0, span) / total)
        for j in range(1, k + 1):
            extra.append(round(sg['start_ms'] + span * j / (k + 1), 1))
    return sorted(set(out + extra))[:n]


# ------------------------------------------------------------------------------------------------------------------ take: jumps and assertions
def position_jumps(mo, lid, min_pt=30.0, ratio=3.0):
    """[(t_ms, points)] where an element's centre moved at least MIN_PT points in one frame while the frames either side of it barely moved or moved
    RATIO times less: a snap, or a missed frame, not an animation (an ease's biggest step is not isolated like that)"""
    rows = [r for r in timeline(mo, lid) if not r.get('gone')]
    steps = [(rows[i]['t'], math.hypot(rows[i]['cx'] - rows[i - 1]['cx'], rows[i]['cy'] - rows[i - 1]['cy'])) for i in range(1, len(rows))]
    out = []
    for i, (t, d) in enumerate(steps):
        if d < min_pt:
            continue
        near = max([steps[j][1] for j in (i - 1, i + 1) if 0 <= j < len(steps)] or [0.0])
        if d >= ratio * near:
            out.append((round(t * 1000.0, 1), round(d, 1)))
    return out[:8]


FLAG_KINDS = (('position jump', 'position-jump'), ('late change', 'late-change'), ('flicker', 'flicker'), ('gaps of', 'gap'), ('blank screen', 'blank'),
              ('were not recorded', 'missed'), ('never still', 'never-still'), ('ended early', 'ended-early'), ('ended at --max-s', 'ended-at-max-s'))


def flag_kind(text):
    for needle, kind in FLAG_KINDS:
        if needle in text:
            return kind
    return 'other'


_ASSERT_NUM = r'(-?\d+(?:\.\d+)?)'


def parse_assertions(specs):
    """the --assert / assert lines of a take as checks: `still_at<=MS`, `still_at=LO..HI`, `changes=N` (also >= <=), `late_frames<=N`, `no:KIND` (flicker, gap,
    late-change, blank, missed, position-jump, never-still), `moved:ELEMENT`, `duration:ELEMENT=LO..HI` (ms), `curve:ELEMENT=NAME`, `overshoot:ELEMENT<=PCT`.
    A line that is none of these is refused up front, naming the forms: a check that cannot be read must not pass."""
    import re
    checks = []
    for raw in specs or ():
        text = str(raw).strip()
        m = (re.fullmatch(r'(still_at|changes|late_frames|frames)\s*(<=|>=|=)\s*' + _ASSERT_NUM, text)
             or re.fullmatch(r'(still_at)\s*(=)\s*' + _ASSERT_NUM + r'\.\.' + _ASSERT_NUM, text))
        if m:
            g = m.groups()
            checks.append({'text': text, 'kind': 'number', 'what': g[0], 'op': '..' if len(g) == 4 else g[1],
                           'lo': float(g[2 if len(g) == 4 else 2]), 'hi': float(g[3]) if len(g) == 4 else None})
            continue
        m = re.fullmatch(r'no:([a-z-]+)', text)
        if m and m.group(1) in [k for _, k in FLAG_KINDS]:
            checks.append({'text': text, 'kind': 'no', 'flag': m.group(1)})
            continue
        m = re.fullmatch(r'moved:(.+)', text)
        if m:
            checks.append({'text': text, 'kind': 'moved', 'element': m.group(1).strip()})
            continue
        m = re.fullmatch(r'duration:(.+?)\s*=\s*' + _ASSERT_NUM + r'\.\.' + _ASSERT_NUM, text)
        if m:
            checks.append({'text': text, 'kind': 'duration', 'element': m.group(1).strip(), 'lo': float(m.group(2)), 'hi': float(m.group(3))})
            continue
        m = re.fullmatch(r'curve:(.+?)\s*=\s*([a-z-]+)', text)
        if m:
            checks.append({'text': text, 'kind': 'curve', 'element': m.group(1).strip(), 'name': m.group(2)})
            continue
        m = re.fullmatch(r'overshoot:(.+?)\s*<=\s*' + _ASSERT_NUM, text)
        if m:
            checks.append({'text': text, 'kind': 'overshoot', 'element': m.group(1).strip(), 'max': float(m.group(2))})
            continue
        raise MotionError('cannot read the assertion %r. Forms: still_at<=MS, still_at=LO..HI, changes=N (or >=, <=), late_frames<=N, no:KIND (%s), moved:ELEMENT, '
                          'duration:ELEMENT=LO..HI, curve:ELEMENT=NAME, overshoot:ELEMENT<=PCT' % (text, ', '.join(k for _, k in FLAG_KINDS)))
    return checks


def check_assertions(checks, result):
    """[{assert, ok, got, why}] for each parsed check against a take's result dict; no picture is needed to read it"""
    out = []
    kinds = {flag_kind(f) for f in result.get('flags') or ()}
    moves = {m.get('element'): m.get('moves') or [] for m in result.get('motion') or ()}
    counts = {'still_at': result.get('still_at_ms'), 'changes': len(result.get('changes') or ()), 'late_frames': (result.get('late_frames') or {}).get('count'),
              'frames': (result.get('frames') or {}).get('kept')}

    def row(c, ok, got, why=None):
        out.append({'assert': c['text'], 'ok': bool(ok), 'got': got, **({'why': why} if why and not ok else {})})

    for c in checks:
        k = c['kind']
        if k == 'number':
            got = counts.get(c['what'])
            if got is None:
                row(c, False, None, '%s is not known for this take (the screen never changed, or it was not measured)' % c['what'])
            elif c['op'] == '..':
                row(c, c['lo'] <= got <= c['hi'], got, '%s is %s, outside %g..%g' % (c['what'], got, c['lo'], c['hi']))
            else:
                ok = {'<=': got <= c['lo'], '>=': got >= c['lo'], '=': got == c['lo']}[c['op']]
                row(c, ok, got, '%s is %s, not %s %g' % (c['what'], got, c['op'], c['lo']))
        elif k == 'no':
            row(c, c['flag'] not in kinds, c['flag'] in kinds and [f for f in result.get('flags') or () if flag_kind(f) == c['flag']][:1], 'the take flagged it')
        elif k in ('moved', 'duration', 'curve', 'overshoot'):
            ms = moves.get(c['element'])
            if ms is None:
                row(c, False, None, 'no motion was measured for %r (pass it to --motion / motion)' % c['element'])
            elif not ms:
                row(c, False, None, '%r did not move' % c['element'])
            elif k == 'moved':
                row(c, True, len(ms))
            elif k == 'duration':
                durs = [m.get('duration_ms') for m in ms if m.get('duration_ms') is not None]
                row(c, durs and all(c['lo'] <= d <= c['hi'] for d in durs), durs, 'a duration is outside %g..%g ms' % (c['lo'], c['hi']))
            elif k == 'curve':
                curves = [m.get('curve') for m in ms]
                row(c, all(x == c['name'] for x in curves), curves, 'the fitted curve is not %s' % c['name'])
            else:
                shoots = [m.get('overshoot_pct') or 0 for m in ms]
                row(c, all(x <= c['max'] for x in shoots), shoots, 'overshoot is over %g %%' % c['max'])
    return out


# ------------------------------------------------------------------------------------------------------------------ take: the change map
def change_map(rec_dir, rows, out_png, cell_px=8, max_pairs=90, names=None, scale_w=402):
    """One image the size of ONE frame: each cell's brightness is how often it changed over the take's changed frames, and every connected region of change is
    boxed. Returns {path, width, height, regions: [{element, region [x, y, w, h] in points, first_change_ms, last_change_ms, changed_frames}]}, or None when
    nothing changed. NAMES(x, y, w, h) -> the label of the smallest on-screen element the box overlaps (the ui-tree), or None."""
    rec = Path(rec_dir)
    idx = [k for k, r in enumerate(rows) if r.get('i') is not None and (r.get('content_new', True) and not r.get('before_start') and r.get('i') != 0)]
    if not idx:
        return None
    seq = [idx[0] - 1] + idx if idx[0] > 0 else idx
    if len(seq) > max_pairs + 1:
        seq = [seq[round(k * (len(seq) - 1) / max_pairs)] for k in range(max_pairs + 1)]
    frames = []
    for k in seq:
        try:
            frames.append((rows[k], png_read(rec / 'frames' / ('%06d.png' % rows[k]['i']))))
        except (OSError, ValueError, MotionError):
            continue
    if len(frames) < 2:
        return None
    W, H = frames[0][1][0], frames[0][1][1]
    cols, bands = (W + cell_px - 1) // cell_px, (H + cell_px - 1) // cell_px
    count = [0] * (cols * bands)
    first, last = [None] * (cols * bands), [None] * (cols * bands)
    for (_ra, (wa, ha, pa)), (rb, (wb, hb, pb)) in zip(frames, frames[1:]):
        if (wa, ha) != (W, H) or (wb, hb) != (W, H):
            continue
        t = float(rb.get('t_ms') or 0.0)
        for by in range(bands):
            y0, y1 = by * cell_px, min(H, (by + 1) * cell_px)
            if pa[y0 * W * 4:y1 * W * 4] == pb[y0 * W * 4:y1 * W * 4]:
                continue   # the whole band is identical: no cell in it changed
            for bx in range(cols):
                x0, x1 = bx * cell_px, min(W, (bx + 1) * cell_px)
                if any(pa[(y * W + x0) * 4:(y * W + x1) * 4] != pb[(y * W + x0) * 4:(y * W + x1) * 4] for y in range(y0, y1)):
                    c = by * cols + bx
                    count[c] += 1
                    first[c] = t if first[c] is None else first[c]
                    last[c] = t
    top = max(count)
    if not top:
        return None
    # regions: 8-connected components of changed cells (the cells of one moving thing touch)
    seen, regions = set(), []
    for c0 in range(len(count)):
        if not count[c0] or c0 in seen:
            continue
        todo, comp = [c0], []
        seen.add(c0)
        while todo:
            c = todo.pop()
            comp.append(c)
            cy, cx = divmod(c, cols)
            for dy in (-1, 0, 1):
                for dx in (-1, 0, 1):
                    ny, nx = cy + dy, cx + dx
                    n = ny * cols + nx
                    if 0 <= ny < bands and 0 <= nx < cols and count[n] and n not in seen:
                        seen.add(n)
                        todo.append(n)
        regions.append(comp)
    pt = float(scale_w) / W   # pixels -> points
    out_regions, boxes = [], []
    for comp in sorted(regions, key=len, reverse=True)[:12]:
        xs = [c % cols for c in comp]
        ys = [c // cols for c in comp]
        x0, y0, x1, y1 = min(xs) * cell_px, min(ys) * cell_px, min(W, (max(xs) + 1) * cell_px), min(H, (max(ys) + 1) * cell_px)
        boxes.append((x0, y0, x1, y1))
        region = [round(x0 * pt), round(y0 * pt), round((x1 - x0) * pt), round((y1 - y0) * pt)]
        name = names(*region) if names else None
        out_regions.append({'element': name, 'region': region, 'first_change_ms': round(min(first[c] for c in comp), 1), 'last_change_ms': round(max(last[c] for c in comp), 1),
                            'changed_frames': max(count[c] for c in comp)})
    px = bytearray(b'\x18\x18\x1c\xff' * (W * H))
    for c, n in enumerate(count):
        if not n:
            continue
        v = 40 + int(215 * n / top)
        cy, cx = divmod(c, cols)
        row = bytes((v, v, v, 255)) * (min(W, (cx + 1) * cell_px) - cx * cell_px)
        for y in range(cy * cell_px, min(H, (cy + 1) * cell_px)):
            px[(y * W + cx * cell_px) * 4:(y * W + cx * cell_px) * 4 + len(row)] = row
    red = bytes((255, 60, 60, 255))
    for x0, y0, x1, y1 in boxes:
        for x in range(x0, x1):
            for y in (y0, y1 - 1):
                px[(y * W + x) * 4:(y * W + x) * 4 + 4] = red
        for y in range(y0, y1):
            for x in (x0, x1 - 1):
                px[(y * W + x) * 4:(y * W + x) * 4 + 4] = red
    png_write(out_png, W, H, bytes(px))
    return {'path': str(out_png), 'width': W, 'height': H, 'regions': out_regions, 'frames_compared': len(frames) - 1}
