// Shape layers on the CPU: a path flattened in device space and rasterized to an A8 coverage mask with exact area
// coverage (signed-area accumulation), so a shape's edges match a box render the way the SDF rects do. Strokes are a
// distance-to-polyline coverage (round joins and caps; butt and square caps are drawn round in v1). The renderer uploads
// the mask and draws it as a tinted quad.

//
// Each step charges `budget` before it runs (budget.js); one that is refused returns REFUSED, never a part of the shape.

import { VERB } from './fls1.js';
import { COST } from './budget.js';

export const REFUSED = Symbol('past the budget');
const MAX_STEPS = 64;   // points one curve becomes, at most

// The most points flatten can make of a path.
export function pathPoints(path) {
  if (path.points === undefined) {
    let n = 0;
    for (const v of path.verbs) n += v === VERB.QUAD || v === VERB.CUBIC ? MAX_STEPS : 1;
    path.points = n;
  }
  return path.points;
}

// path {verbs, coords} + 2x3 affine [a b c d tx ty] -> arrays of subpaths, each {pts: [x0,y0,x1,y1,...], closed}
export function flatten(path, m) {
  const [a, b, c, d, tx, ty] = m;
  const X = (x, y) => a * x + c * y + tx, Y = (x, y) => b * x + d * y + ty;
  const subs = [];
  let cur = null, k = 0, sx = 0, sy = 0, lx = 0, ly = 0;
  const start = (x, y) => { cur = { pts: [x, y], closed: false }; subs.push(cur); sx = x; sy = y; };
  const line = (x, y) => { if (!cur) start(lx, ly); cur.pts.push(x, y); };
  for (const v of path.verbs) {
    const p = path.coords;
    switch (v) {
      case VERB.MOVE: lx = X(p[k], p[k + 1]); ly = Y(p[k], p[k + 1]); start(lx, ly); k += 2; break;
      case VERB.LINE: lx = X(p[k], p[k + 1]); ly = Y(p[k], p[k + 1]); line(lx, ly); k += 2; break;
      case VERB.QUAD: {
        const x1 = X(p[k], p[k + 1]), y1 = Y(p[k], p[k + 1]), x2 = X(p[k + 2], p[k + 3]), y2 = Y(p[k + 2], p[k + 3]);
        const n = segments(Math.hypot(x1 - lx, y1 - ly) + Math.hypot(x2 - x1, y2 - y1));
        for (let i = 1; i <= n; i++) { const t = i / n, u = 1 - t; line(u * u * lx + 2 * u * t * x1 + t * t * x2, u * u * ly + 2 * u * t * y1 + t * t * y2); }
        lx = x2; ly = y2; k += 4; break;
      }
      case VERB.CUBIC: {
        const x1 = X(p[k], p[k + 1]), y1 = Y(p[k], p[k + 1]), x2 = X(p[k + 2], p[k + 3]), y2 = Y(p[k + 2], p[k + 3]);
        const x3 = X(p[k + 4], p[k + 5]), y3 = Y(p[k + 4], p[k + 5]);
        const n = segments(Math.hypot(x1 - lx, y1 - ly) + Math.hypot(x2 - x1, y2 - y1) + Math.hypot(x3 - x2, y3 - y2));
        for (let i = 1; i <= n; i++) {
          const t = i / n, u = 1 - t;
          line(u * u * u * lx + 3 * u * u * t * x1 + 3 * u * t * t * x2 + t * t * t * x3,
            u * u * u * ly + 3 * u * u * t * y1 + 3 * u * t * t * y2 + t * t * t * y3);
        }
        lx = x3; ly = y3; k += 6; break;
      }
      case VERB.CLOSE: if (cur) { cur.closed = true; lx = sx; ly = sy; cur = null; } break;
      default: break;
    }
  }
  return subs;
}

const segments = len => Math.max(1, Math.min(MAX_STEPS, Math.ceil(Math.sqrt(len) * 1.5)));

function bounds(subs, pad) {
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (const s of subs) for (let i = 0; i < s.pts.length; i += 2) {
    x0 = Math.min(x0, s.pts[i]); x1 = Math.max(x1, s.pts[i]); y0 = Math.min(y0, s.pts[i + 1]); y1 = Math.max(y1, s.pts[i + 1]);
  }
  if (x0 === Infinity) return null;
  return [Math.floor(x0 - pad), Math.floor(y0 - pad), Math.ceil(x1 + pad), Math.ceil(y1 + pad)];
}

function clipBox(b, clip) {
  const r = [Math.max(b[0], clip[0]), Math.max(b[1], clip[1]), Math.min(b[2], clip[2]), Math.min(b[3], clip[3])];
  return r[2] > r[0] && r[3] > r[1] ? r : null;
}

// Exact-area coverage of a closed polygon set. acc gets the signed area deltas; a running sum gives the winding.
function accumulateLine(acc, w, h, x0, y0, x1, y1) {
  if (y0 === y1) return;
  let dir = 1;
  if (y0 > y1) { dir = -1; [x0, x1] = [x1, x0]; [y0, y1] = [y1, y0]; }
  const dxdy = (x1 - x0) / (y1 - y0);
  let x = x0;
  if (y0 < 0) { x -= y0 * dxdy; y0 = 0; }
  if (y1 > h) y1 = h;
  if (y0 >= y1) return;
  const W = w + 2;
  for (let y = Math.floor(y0); y < Math.ceil(y1); y++) {
    const row = y * W;
    const dy = Math.min(y + 1, y1) - Math.max(y, y0);
    const xn = x + dxdy * dy;
    const dd = dy * dir;
    const xa = Math.max(0, Math.min(w, Math.min(x, xn))), xb = Math.max(0, Math.min(w, Math.max(x, xn)));
    const fa = Math.floor(xa), cb = Math.ceil(xb);
    if (cb <= fa + 1) {
      const xm = 0.5 * (xa + xb) - fa;
      acc[row + fa] += dd * (1 - xm);
      acc[row + fa + 1] += dd * xm;
    } else {
      const s = 1 / (xb - xa), f0 = xa - fa, a0 = 0.5 * s * (1 - f0) * (1 - f0), f1 = xb - cb + 1, am = 0.5 * s * f1 * f1;
      acc[row + fa] += dd * a0;
      if (cb === fa + 2) acc[row + fa + 1] += dd * (1 - a0 - am);
      else {
        const a1 = s * (1.5 - f0);
        acc[row + fa + 1] += dd * (a1 - a0);
        for (let xi = fa + 2; xi < cb - 1; xi++) acc[row + xi] += dd * s;
        const a2 = a1 + (cb - fa - 3) * s;
        acc[row + cb - 1] += dd * (1 - a2 - am);
      }
      acc[row + cb] += dd * am;
    }
    x = xn;
  }
}

export function fillMask(subs, evenOdd, clip, budget) {
  let box = bounds(subs, 1);
  if (!box || !(box = clipBox(box, clip))) return null;
  const [bx, by] = box, w = box[2] - bx, h = box[3] - by;
  if (!budget.charge(w * h * COST.MASK_PIXEL)) return REFUSED;
  let cells = 0;   // the rows an edge runs through, and the columns it crosses on the way
  for (const s of subs) {
    const p = s.pts, n = p.length;
    for (let i = 0; i < n; i += 2) {
      const j = (i + 2) % n;
      cells += 2 + Math.min(h, Math.abs(p[j + 1] - p[i + 1])) + Math.min(w, Math.abs(p[j] - p[i]));
    }
  }
  if (!budget.charge(cells * COST.EDGE)) return REFUSED;
  const acc = new Float32Array((w + 2) * h + 2);
  for (const s of subs) {
    const p = s.pts, n = p.length / 2;
    for (let i = 0; i < n; i++) {
      const j = (i + 1) % n;   // fills close every subpath
      accumulateLine(acc, w, h, p[2 * i] - bx, p[2 * i + 1] - by, p[2 * j] - bx, p[2 * j + 1] - by);
    }
  }
  const data = new Uint8Array(w * h), W = w + 2;
  for (let y = 0; y < h; y++) {
    let sum = 0;
    for (let x = 0; x < w; x++) {
      sum += acc[y * W + x];
      let v = Math.abs(sum);
      if (evenOdd) { v %= 2; if (v > 1) v = 2 - v; } else if (v > 1) v = 1;
      data[y * w + x] = Math.round(v * 255);
    }
  }
  return { x: bx, y: by, w, h, data };
}

// Trims the polylines to [start, end] of the total length and applies a dash pattern.
function trimAndDash(subs, start, end, dashes, phase, budget) {
  const segs = [];
  for (const s of subs) {
    const p = s.closed ? [...s.pts, s.pts[0], s.pts[1]] : s.pts;
    for (let i = 0; i + 3 < p.length; i += 2) segs.push([p[i], p[i + 1], p[i + 2], p[i + 3]]);
  }
  const total = segs.reduce((n, g) => n + Math.hypot(g[2] - g[0], g[3] - g[1]), 0);
  const lo = start * total, hi = end * total;
  const dashSum = dashes.reduce((n, x) => n + x, 0);
  const steps = len => Math.max(1, Math.ceil(len / (dashSum > 0 ? 0.5 : len || 1)));
  let work = 0;
  for (const [x0, y0, x1, y1] of segs) work += steps(Math.hypot(x1 - x0, y1 - y0));
  if (!budget.charge(work * (COST.POINT + dashes.length * COST.LIST))) return REFUSED;
  const on = pos => {
    if (pos < lo || pos > hi) return false;
    if (!(dashSum > 0)) return true;
    let q = (pos + (phase || 0)) % dashSum; if (q < 0) q += dashSum;
    for (let i = 0; i < dashes.length; i++) { if (q < dashes[i]) return i % 2 === 0; q -= dashes[i]; }
    return true;
  };
  const out = [];
  let pos = 0;
  for (const [x0, y0, x1, y1] of segs) {
    const len = Math.hypot(x1 - x0, y1 - y0), n = steps(len);
    for (let i = 0; i < n; i++) {
      const t0 = i / n, t1 = (i + 1) / n, mid = pos + len * (t0 + t1) / 2;
      if (on(mid)) out.push([x0 + (x1 - x0) * t0, y0 + (y1 - y0) * t0, x0 + (x1 - x0) * t1, y0 + (y1 - y0) * t1]);
    }
    pos += len;
  }
  return out;
}

export function strokeMask(subs, width, start, end, dashes, phase, clip, budget) {
  if (!(width > 0) || end <= start) return null;
  const segs = trimAndDash(subs, start, end, dashes, phase, budget);
  if (segs === REFUSED) return REFUSED;
  if (!segs.length) return null;
  const half = width / 2;
  let box = bounds([{ pts: segs.flat() }], half + 1);
  if (!box || !(box = clipBox(box, clip))) return null;
  const [bx, by] = box, w = box[2] - bx, h = box[3] - by;
  const reach = ([x0, y0, x1, y1]) => [Math.max(bx, Math.floor(Math.min(x0, x1) - half - 1)), Math.max(by, Math.floor(Math.min(y0, y1) - half - 1)),
    Math.min(box[2], Math.ceil(Math.max(x0, x1) + half + 1)), Math.min(box[3], Math.ceil(Math.max(y0, y1) + half + 1))];
  let tested = 0;
  for (const s of segs) { const [l, t, r, b] = reach(s); tested += 4 + Math.max(0, r - l) * Math.max(0, b - t); }
  if (!budget.charge(w * h * COST.MASK_PIXEL) || !budget.charge(tested * COST.STROKE_PIXEL)) return REFUSED;
  const data = new Uint8Array(w * h);
  for (const seg of segs) {
    const [x0, y0, x1, y1] = seg, [sx0, sy0, sx1, sy1] = reach(seg);
    const vx = x1 - x0, vy = y1 - y0, l = vx * vx + vy * vy;
    for (let y = sy0; y < sy1; y++) for (let x = sx0; x < sx1; x++) {
      const px = x + 0.5 - x0, py = y + 0.5 - y0;
      const t = l > 0 ? Math.max(0, Math.min(1, (px * vx + py * vy) / l)) : 0;
      const d = Math.hypot(px - t * vx, py - t * vy);
      const cov = Math.max(0, Math.min(1, half + 0.5 - d));
      const i = (y - by) * w + (x - bx), v = Math.round(cov * 255);
      if (v > data[i]) data[i] = v;
    }
  }
  return { x: bx, y: by, w, h, data };
}
