// Animation sampling: what the render server computes for a layer property at a media time, in our own math.
//
// Basic (from/to/by + a cubic timing function), keyframe (linear or discrete, keyTimes, per-segment cubics) and spring
// (closed-form damped harmonic oscillator, under-, critically and over-damped) animations, with begin, speed, timeOffset,
// repeat, autoreverse and fill modes. Animations on one property apply in the order they were added; additive ones add
// to the value below them.

import { ANIM_KIND, ANIM_FLAG, FILL, CALC } from './fls1.js';

// Animated key paths the viewer core evaluates, and their value sizes. Anything else renders at the model value.
export const KEY = Object.freeze({
  POSITION: 0, BOUNDS: 1, OPACITY: 2, TRANSFORM: 3, BACKGROUND_COLOR: 4, CORNER_RADIUS: 5, BOUNDS_SIZE: 6, BOUNDS_ORIGIN: 7,
  POSITION_X: 8, POSITION_Y: 9, TRANSFORM_SCALE: 10, TRANSFORM_SCALE_X: 11, TRANSFORM_SCALE_Y: 12, TRANSFORM_ROTATION_Z: 13,
  TRANSFORM_TRANSLATION_X: 14, TRANSFORM_TRANSLATION_Y: 15, BORDER_WIDTH: 16, BORDER_COLOR: 17, SHADOW_OPACITY: 18,
  CONTENTS_RECT: 19, STROKE_END: 20, STROKE_START: 21, FILL_COLOR: 22, SUBLAYER_TRANSFORM: 23, Z_POSITION: 24,
  ANCHOR_POINT: 25, CORNER_RADII: 26, HIDDEN: 27, STROKE_COLOR: 28, TRANSFORM_SCALE_XY: 29, MESH: 30,
  CONTENTS_TRANSFORM: 31, CONTENTS_COLOR: 32, SHADOW_RADIUS: 33, SHADOW_OFFSET: 34,
});
export const KEY_DIM = [2, 4, 1, 16, 4, 1, 2, 2, 1, 1, 1, 1, 1, 1, 1, 1, 1, 4, 1, 4, 1, 1, 4, 16, 1, 2, 8, 1, 4, 2, 0, 6, 4, 1, 2];
// the ones that slide, scale or turn a layer, and whether an animation really does (one from a place to the same place does not)
const PLACES = new Set([KEY.POSITION, KEY.POSITION_X, KEY.POSITION_Y, KEY.BOUNDS, KEY.BOUNDS_SIZE, KEY.BOUNDS_ORIGIN, KEY.TRANSFORM, KEY.TRANSFORM_SCALE, KEY.TRANSFORM_SCALE_X,
  KEY.TRANSFORM_SCALE_Y, KEY.TRANSFORM_SCALE_XY, KEY.TRANSFORM_ROTATION_Z, KEY.TRANSFORM_TRANSLATION_X, KEY.TRANSFORM_TRANSLATION_Y, KEY.SUBLAYER_TRANSFORM, KEY.ANCHOR_POINT]);
export function geometric(a) {
  if (a.kind === ANIM_KIND.GROUP) return a.children.some(geometric);
  return PLACES.has(a.key) && !(a.from && a.to && a.from.every((x, i) => Math.abs(x - a.to[i]) < 1e-3));
}
const KEY_PATHS = {
  position: KEY.POSITION, bounds: KEY.BOUNDS, opacity: KEY.OPACITY, transform: KEY.TRANSFORM,
  backgroundColor: KEY.BACKGROUND_COLOR, cornerRadius: KEY.CORNER_RADIUS, 'bounds.size': KEY.BOUNDS_SIZE,
  'bounds.origin': KEY.BOUNDS_ORIGIN, 'position.x': KEY.POSITION_X, 'position.y': KEY.POSITION_Y,
  'transform.scale': KEY.TRANSFORM_SCALE, 'transform.scale.x': KEY.TRANSFORM_SCALE_X, 'transform.scale.y': KEY.TRANSFORM_SCALE_Y,
  'transform.scale.xy': KEY.TRANSFORM_SCALE_XY,
  'transform.rotation': KEY.TRANSFORM_ROTATION_Z, 'transform.rotation.z': KEY.TRANSFORM_ROTATION_Z,
  'transform.translation.x': KEY.TRANSFORM_TRANSLATION_X, 'transform.translation.y': KEY.TRANSFORM_TRANSLATION_Y,
  borderWidth: KEY.BORDER_WIDTH, borderColor: KEY.BORDER_COLOR, shadowOpacity: KEY.SHADOW_OPACITY,
  contentsRect: KEY.CONTENTS_RECT, strokeEnd: KEY.STROKE_END, strokeStart: KEY.STROKE_START, fillColor: KEY.FILL_COLOR,
  strokeColor: KEY.STROKE_COLOR, sublayerTransform: KEY.SUBLAYER_TRANSFORM, zPosition: KEY.Z_POSITION,
  anchorPoint: KEY.ANCHOR_POINT, cornerRadii: KEY.CORNER_RADII, hidden: KEY.HIDDEN, meshTransform: KEY.MESH,
  contentsTransform: KEY.CONTENTS_TRANSFORM, contentsMultiplyColor: KEY.CONTENTS_COLOR, shadowRadius: KEY.SHADOW_RADIUS, shadowOffset: KEY.SHADOW_OFFSET,
};
// An input of a filter goes by its own path, when the page draws that filter: how many numbers it has. A glass's own inputs are not among them: what they
// draw the phone says itself (compose.js glassSaid).
export const FILTER_INPUTS = { 'filters.vibrantColorMatrix.inputColorMatrix': 20, 'filters.colorMatrix.inputColorMatrix': 20, 'filters.gaussianBlur.inputRadius': 1, 'filters.colorSaturate.inputAmount': 1,
  'filters.opacityPair.inputAmount': 1, 'filters.displacementMap.inputAmount': 1 };
export const keyOf = path => (Object.hasOwn(KEY_PATHS, path) ? KEY_PATHS[path] : Object.hasOwn(FILTER_INPUTS, path) ? path : -1);

// Normalises a decoded animation for sampling: its key id, values sized to the key (colours drop the space, cornerRadii's
// (rx, ry) pairs become one radius per corner). Returns null for what the core does not evaluate (counted by the caller).
export function prepare(a) {
  if (a.kind === ANIM_KIND.GROUP) {
    const children = a.children.map(prepare).filter(Boolean);
    return children.length ? { ...a, children, weight: children.reduce((n, c) => n + c.weight, 1), keys: new Set(children.flatMap(c => (c.kind === ANIM_KIND.GROUP ? [...c.keys] : [c.key]))) } : null;
  }
  if (a.kind === ANIM_KIND.TRANSITION || a.kind === ANIM_KIND.MATCH_PROPERTY || a.kind === ANIM_KIND.MATCH_MOVE) return null;
  const key = keyOf(a.keyPath);
  if (key === -1) return null;
  const dim = typeof key === 'string' ? FILTER_INPUTS[key] : KEY_DIM[key];
  const fit = v => {
    if (!v || v.hash) return undefined;
    if (key === KEY.CORNER_RADII && v.length === 8) return [0, 1, 2, 3].map(i => Math.min(v[2 * i], v[2 * i + 1]));
    if (key === KEY.CORNER_RADII) return v.length === 4 ? v : undefined;
    if (key === KEY.TRANSFORM || key === KEY.SUBLAYER_TRANSFORM) return v.length === 16 ? v : undefined;
    if (key === KEY.MESH) return v[0] > 1 && v[1] > 1 && v.length === 2 + 2 * (v[0] + v[1]) ? v : undefined;   // a flat grid (fls1.js readMesh) as one list: how many lines each way, then their pairs
    if (v.length >= dim) return v.slice(0, dim);
    return undefined;
  };
  const out = { ...a, key, from: fit(a.from), to: fit(a.to), by: fit(a.by) };
  if (a.kind === ANIM_KIND.KEYFRAME) {
    out.values = a.values.map(fit);
    if (out.values.some(v => v === undefined)) return null;
  }
  if (key === KEY.MESH) {   // grids are mixed line by line: only ones with the same lines
    const all = [out.from, out.to, out.by, ...(out.values || [])].filter(Boolean);
    if (!all.length || all.some(v => v[0] !== all[0][0] || v[1] !== all[0][1])) return null;
    out.still = all[0].map((x, i) => (i > 1 && i % 2 ? all[0][i - 1] : x));   // the same lines where they stand: what a layer without a grid is
  }
  // what sampling it costs, in animations: a keyframe animation looks for its interval
  out.weight = 1 + (a.keyTimes ? a.keyTimes.length / 64 : 0);
  return out;
}

// ---- timing curves ------------------------------------------------------------------------------------------------

// y(x) of the cubic Bezier (0,0) (x1,y1) (x2,y2) (1,1): Newton steps on x(t), bisection when the slope is flat.
export function cubic(tf, x) {
  const x1 = Math.min(1, Math.max(0, tf[0])), y1 = tf[1], x2 = Math.min(1, Math.max(0, tf[2])), y2 = tf[3];   // x is time
  if (x <= 0) return 0;
  if (x >= 1) return 1;
  if (x1 === y1 && x2 === y2) return x;   // linear
  const cx = 3 * x1, bx = 3 * (x2 - x1) - cx, ax = 1 - cx - bx;
  const cy = 3 * y1, by = 3 * (y2 - y1) - cy, ay = 1 - cy - by;
  const sx = t => ((ax * t + bx) * t + cx) * t, dx = t => (3 * ax * t + 2 * bx) * t + cx;
  let t = x;
  for (let i = 0; i < 8; i++) {
    const e = sx(t) - x;
    if (Math.abs(e) < 1e-7) return ((ay * t + by) * t + cy) * t;
    const d = dx(t);
    if (Math.abs(d) < 1e-6) break;
    t -= e / d;
  }
  let lo = 0, hi = 1; t = x;
  for (let i = 0; i < 40; i++) {
    const v = sx(t);
    if (Math.abs(v - x) < 1e-7) break;
    if (v < x) lo = t; else hi = t;
    t = (lo + hi) / 2;
  }
  return ((ay * t + by) * t + cy) * t;
}

const finite = x => (Number.isFinite(x) ? x : 1);   // a ratio past float range: the spring is at its target

// Fraction of the way from 0 to 1 a spring has travelled after t seconds (velocity in fractions per second, toward 1).
export function spring(s, t) {
  if (t <= 0) return 0;
  // the decoder refuses these (damping may be 0: an undamped spring); one that still cannot be evaluated is at rest at its
  // target, never NaN
  if (!(s.mass >= 2 ** -126 && s.stiffness >= 2 ** -126 && (s.damping === 0 || s.damping >= 2 ** -126))) return 1;
  const w0 = Math.sqrt(s.stiffness / s.mass), v0 = s.velocity || 0;
  let zeta = s.damping / (2 * Math.sqrt(s.stiffness * s.mass));
  if (zeta > 1 && !s.overdamp) zeta = 1;   // overdamping is treated as critical unless allowed
  if (zeta < 1) {
    const wd = w0 * Math.sqrt(1 - zeta * zeta);
    return finite(1 - Math.exp(-zeta * w0 * t) * (Math.cos(wd * t) + ((zeta * w0 - v0) / wd) * Math.sin(wd * t)));
  }
  if (zeta === 1) return finite(1 - Math.exp(-w0 * t) * (1 + (w0 - v0) * t));
  const r = w0 * Math.sqrt(zeta * zeta - 1), l1 = -zeta * w0 + r, l2 = -zeta * w0 - r;
  // x(t) = 1 - (A e^{l1 t} + B e^{l2 t}), A + B = 1, A l1 + B l2 = -v0
  const A = (-v0 - l2) / (l1 - l2), B = 1 - A;
  return finite(1 - (A * Math.exp(l1 * t) + B * Math.exp(l2 * t)));
}

// ---- value maths ----------------------------------------------------------------------------------------------------

const lerpV = (a, b, f) => a.map((x, i) => x + (b[i] - x) * f);
const addV = (a, b) => a.map((x, i) => x + b[i]);

function isAffine(m) {
  return m[2] === 0 && m[3] === 0 && m[6] === 0 && m[7] === 0 && m[8] === 0 && m[9] === 0 && m[10] === 1 && m[11] === 0 &&
    m[14] === 0 && m[15] === 1;
}

// 2D decomposition (translate, rotate, scale, skew), so a rotation interpolates as a rotation, like the server does.
function decompose2(m) {
  let a = m[0], b = m[1], c = m[4], d = m[5];
  let sx = Math.hypot(a, b), sy, skew, rot;
  if (sx === 0) return null;
  a /= sx; b /= sx;
  skew = a * c + b * d; c -= a * skew; d -= b * skew;
  sy = Math.hypot(c, d);
  if (sy === 0) return null;
  c /= sy; d /= sy; skew /= sy;
  if (a * d - b * c < 0) { sx = -sx; a = -a; b = -b; skew = -skew; }
  rot = Math.atan2(b, a);
  return { tx: m[12], ty: m[13], sx, sy, rot, skew };
}

function recompose2(p) {
  const cs = Math.cos(p.rot), sn = Math.sin(p.rot);
  const a = cs * p.sx, b = sn * p.sx, c = (cs * p.skew - sn) * p.sy, d = (sn * p.skew + cs) * p.sy;
  return [a, b, 0, 0, c, d, 0, 0, 0, 0, 1, 0, p.tx, p.ty, 0, 1];
}

const IDENTITY = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];

export function mat4mul(a, b) {   // column-major a*b
  const o = new Array(16);
  for (let c = 0; c < 4; c++) for (let r = 0; r < 4; r++) {
    o[c * 4 + r] = a[r] * b[c * 4] + a[4 + r] * b[c * 4 + 1] + a[8 + r] * b[c * 4 + 2] + a[12 + r] * b[c * 4 + 3];
  }
  return o;
}

function lerpMatrix(a, b, f) {
  a = a || IDENTITY; b = b || IDENTITY;
  if (isAffine(a) && isAffine(b)) {
    const p = decompose2(a), q = decompose2(b);
    if (p && q) {
      let dr = q.rot - p.rot;
      if (dr > Math.PI) dr -= 2 * Math.PI; else if (dr < -Math.PI) dr += 2 * Math.PI;
      return recompose2({ tx: p.tx + (q.tx - p.tx) * f, ty: p.ty + (q.ty - p.ty) * f, sx: p.sx + (q.sx - p.sx) * f,
        sy: p.sy + (q.sy - p.sy) * f, rot: p.rot + dr * f, skew: p.skew + (q.skew - p.skew) * f });
    }
  }
  return lerpV(a, b, f);
}

// Transforms turn: the device takes a flat one apart (place, turn, scale, skew) and mixes those (MEASURED 12-22, Ignite's refresh spinner, 52 frames: it keeps
// its size through half a turn, where a mix of the matrices' numbers shrinks it to nothing). SPEC-FLS1 5.4 rule 4 says per element: that is wrong. One
// with depth is still mixed by its numbers.
function lerpValue(key, a, b, f) {
  if (key === KEY.TRANSFORM || key === KEY.SUBLAYER_TRANSFORM) return lerpMatrix(a, b, f);
  return lerpV(a, b, f);
}
export { lerpMatrix };
function addValue(key, a, b) {
  return key === KEY.TRANSFORM || key === KEY.SUBLAYER_TRANSFORM ? mat4mul(a || IDENTITY, b || IDENTITY) : addV(a, b);
}

// What an additive animation makes of the value so far. A transform comes after it: CATransform3DConcat(so far, its own) (READ, QuartzCore 23F77, Layer::set_transform_matrix)
const joined = (key, v, s) => (key === KEY.TRANSFORM || key === KEY.SUBLAYER_TRANSFORM ? mat4mul(s || IDENTITY, v || IDENTITY) : addV(v, s));

const HELD = 1e30;   // a duration at or past this (FLS1 sends forever as 1e38) is held at its start

// ---- local time -----------------------------------------------------------------------------------------------------

// The animation's progress at media time t: {p, f} where p is the progress in [0,1] of the current cycle, or null when the
// animation contributes nothing at t (not started without a backwards fill, or ended without a forwards fill).
function span(a) {
  const d = a.duration > 0 ? a.duration : 0.25, autorev = (a.flags & ANIM_FLAG.AUTOREVERSES) !== 0;
  const cycle = autorev ? 2 * d : d;
  const total = a.repeatDuration > 0 ? a.repeatDuration : cycle * (a.repeat > 0 ? a.repeat : 1);
  return { d, autorev, cycle, total, reps: total / cycle };
}

export function progress(a, t) {
  const { d, autorev, cycle, total, reps } = span(a);
  const speed = a.speed === 0 ? 0 : a.speed || 1;
  let local = (t - a.begin) * speed + (a.timeOffset || 0);
  if (local < 0) {
    if (a.fill !== FILL.BACKWARDS && a.fill !== FILL.BOTH) return null;
    local = 0;
  }
  if (local >= total) {
    if (a.flags & ANIM_FLAG.REMOVED_ON_COMPLETION) return null;
    if (a.fill !== FILL.FORWARDS && a.fill !== FILL.BOTH) return null;
    const endInCycle = total - Math.floor(reps + 1e-9) * cycle;   // a fractional repeat ends mid-cycle
    local = endInCycle > 1e-9 ? endInCycle : cycle;
  } else {
    local %= cycle;
  }
  let x = local;
  if (autorev && x > d) x = cycle - x;
  return { p: Math.min(1, x / d), local: x };
}

// What a redraw schedule needs: is the animation moving at t, and when does it next change state.
export function phase(a, t) {
  const speed = a.speed || 1;
  if (a.speed === 0) return { moving: false, next: Infinity };
  const { d, total } = span(a);
  const start = a.begin - (a.timeOffset || 0) / speed, end = start + total / speed;
  // a duration of forever (FLS1 5.4: past 1e30 on the device, HUGE_VAL among them) never leaves the start of its first pass:
  // nothing moves. It still begins, and it still ends when a repeatDuration short of forever bounds it
  if (d >= HELD) return { moving: false, next: t < start ? start : t < end && total < HELD ? end : Infinity };
  if (!Number.isFinite(end)) return { moving: t >= start, next: t < start ? start : Infinity };
  if (t < start) return { moving: false, next: start };
  if (t < end) return { moving: true, next: end };
  return { moving: false, next: Infinity, ended: true };
}

// ---- sampling -------------------------------------------------------------------------------------------------------

function sampleOne(a, base, t) {
  const pr = progress(a, t);
  if (!pr) return undefined;
  if (a.kind === ANIM_KIND.GROUP) return undefined;   // groups are expanded by the caller (sampleGroups)
  const key = a.key;
  if (a.kind === ANIM_KIND.KEYFRAME) {
    const vals = a.values, n = vals.length;
    if (n === 1) return vals[0];
    const kt = a.keyTimes && a.keyTimes.length === n ? a.keyTimes : null;
    const p = pr.p;
    if (a.calc === CALC.DISCRETE) {
      let i = 0;
      if (kt) { while (i < n - 1 && p >= kt[i + 1]) i++; } else i = Math.min(n - 1, Math.floor(p * n));
      return vals[i];
    }
    let i = 0;
    if (kt) { while (i < n - 2 && p > kt[i + 1]) i++; } else i = Math.min(n - 2, Math.floor(p * (n - 1)));
    const t0 = kt ? kt[i] : i / (n - 1), t1 = kt ? kt[i + 1] : (i + 1) / (n - 1);
    let seg = t1 > t0 ? (p - t0) / (t1 - t0) : 1;
    seg = Math.max(0, Math.min(1, seg));
    // one timing function per interval, or none: any other count is linear (the wire does not check it, FLS1 5.4)
    const tf = a.tfs && a.tfs.length === Math.max(n - 1, 1) ? a.tfs[i] : null;
    return lerpValue(key, vals[i], vals[i + 1], tf ? cubic(tf, seg) : seg);
  }
  const f = a.kind === ANIM_KIND.SPRING ? spring(a.spring, pr.local) : a.tf ? cubic(a.tf, pr.p) : pr.p;
  // from/to/by as Core Animation reads them: any two of three, else relative to the value below
  let from, to;
  if (a.from && a.to) { from = a.from; to = a.to; }
  else if (a.from && a.by) { from = a.from; to = addValue(key, a.from, a.by); }
  else if (a.by && a.to) { to = a.to; from = lerpValue(key, a.to, a.by, -1); }
  else if (a.from) { from = a.from; to = base; }
  else if (a.to) { from = base; to = a.to; }
  else if (a.by) { from = base; to = addValue(key, base, a.by); }
  else { from = base; to = base; }
  return lerpValue(key, from, to, f);
}

// base: the model value as a float vector (or a matrix / null for identity). anims: the node's animations on this key, in
// the order they were added. Returns the presentation value.
export function sample(anims, base, t) {
  let v = base;
  for (const e of anims) {
    // a group's child: sampled in the group's local time
    let a = e, tt = t;
    if (e.group) {
      const gp = progress(e.group, t);
      if (!gp) continue;
      a = e.anim; tt = gp.local;
    }
    const s = sampleOne(a, v, tt);
    if (s === undefined) continue;
    v = (a.flags & ANIM_FLAG.ADDITIVE) ? joined(a.key, v, s) : s;
  }
  return v;
}

// Sub-key paths (transform.rotation.z and friends) act on the decomposed transform.
export function applySubKey(key, m, value, additive) {
  const p = decompose2(m || IDENTITY) || { tx: 0, ty: 0, sx: 1, sy: 1, rot: 0, skew: 0 };
  const v = value[0];
  const set = (k, x) => { p[k] = additive ? p[k] + x : x; };
  switch (key) {
    case KEY.TRANSFORM_SCALE: if (additive) { p.sx += v; p.sy += v; } else { p.sx = v; p.sy = v; } break;
    case KEY.TRANSFORM_SCALE_X: set('sx', v); break;
    case KEY.TRANSFORM_SCALE_Y: set('sy', v); break;
    case KEY.TRANSFORM_SCALE_XY: set('sx', v); set('sy', value.length > 1 ? value[1] : v); break;
    case KEY.TRANSFORM_ROTATION_Z: set('rot', v); break;
    case KEY.TRANSFORM_TRANSLATION_X: set('tx', v); break;
    case KEY.TRANSFORM_TRANSLATION_Y: set('ty', v); break;
    default: return m;
  }
  return recompose2(p);
}

export const SUB_KEYS = new Set([KEY.TRANSFORM_SCALE, KEY.TRANSFORM_SCALE_X, KEY.TRANSFORM_SCALE_Y, KEY.TRANSFORM_SCALE_XY, KEY.TRANSFORM_ROTATION_Z,
  KEY.TRANSFORM_TRANSLATION_X, KEY.TRANSFORM_TRANSLATION_Y]);

// The base (model) value of a sub key, read from the transform.
export function subKeyBase(key, m) {
  const p = decompose2(m || IDENTITY) || { tx: 0, ty: 0, sx: 1, sy: 1, rot: 0, skew: 0 };
  switch (key) {
    case KEY.TRANSFORM_SCALE: case KEY.TRANSFORM_SCALE_X: return [p.sx];
    case KEY.TRANSFORM_SCALE_Y: return [p.sy];
    case KEY.TRANSFORM_SCALE_XY: return [p.sx, p.sy];
    case KEY.TRANSFORM_ROTATION_Z: return [p.rot];
    case KEY.TRANSFORM_TRANSLATION_X: return [p.tx];
    case KEY.TRANSFORM_TRANSLATION_Y: return [p.ty];
    default: return [0];
  }
}
