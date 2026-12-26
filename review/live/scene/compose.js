// The compositor's front half: walks a scene at a media time and produces a backend-neutral display list of quads, in
// device pixels. Same geometry as the render server: a layer maps to its parent by
//   T(position, zPosition) * transform * T(-(anchor * size) - bounds.origin),
// a parent's sublayerTransform applies about its anchor point, and every layer but a transform layer flattens its
// sublayers into its plane, so every layer's plane maps to the screen by a 3x3 homography. Each quad carries that
// homography, its rounded rect (circular or continuous corners), its fill and the clips above it; the backends turn the
// list into GPU work. Group opacity and masks become offscreen groups.

import { KIND, FLAG, GRAVITY, IMG_FORMAT, SPACE, GRADIENT_TYPE, LIMITS, ANIM_KIND, FILTER_RULES } from './fls1.js';
import { phase, sample, applySubKey, subKeyBase, SUB_KEYS, mat4mul, KEY, FILTER_INPUTS } from './anim.js';
import { flatten, fillMask, pathPoints, strokeMask, REFUSED } from './raster.js';
import { Budget, COST } from './budget.js';
import { GLASS_MAX_SHAPES, glassPlan } from './glass.js';
import { DRAWN } from './scene.js';

export const FILL = Object.freeze({ SOLID: 0, IMAGE: 1, IMAGE_A8: 2, GRADIENT: 3, PLACEHOLDER: 4, GROUP: 5, GROUP_MASKED: 6,
  MASK_A8: 7, CUT: 8, SHADOW: 9, BACKDROP: 10 });
export const MAX_CLIPS = 3;
// Instance layout (floats). The shaders read the same offsets.
export const I = Object.freeze({
  HINV: 0, H: 9, RECT: 18, RADII: 22, SMOOTH: 26, BORDER: 27, KIND: 28, OPACITY: 29, COLOR: 30, UV: 34, NINE: 38,
  GRAD: 46, DCLIP: 52, NCLIP: 56, PAD: 57, CLIPS: 60, CLIP_STRIDE: 18,
});
export const STRIDE = 116;   // 60 + 3 * 18 = 114, rounded up to a multiple of 4

const IDENT4 = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];
const FLATTEN = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1];
const T4 = (x, y, z = 0) => [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, x, y, z, 1];
const S4 = (x, y) => [x, 0, 0, 0, 0, y, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];

// ---- colour ----------------------------------------------------------------------------------------------------------

const srgbEncode = v => (v <= 0.0031308 ? 12.92 * v : 1.055 * Math.pow(v, 1 / 2.4) - 0.055);
const srgbDecode = v => (v <= 0.04045 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4));
const clamp01 = v => (v < 0 ? 0 : v > 1 ? 1 : v);

// A colour (straight, in its own space) -> sRGB straight [r,g,b,a] clamped to the sRGB gamut.
export function toSRGB(c) {
  if (!c) return [0, 0, 0, 0];
  let { r, g, b } = c;
  switch (c.space) {
    case SPACE.EXT_LINEAR_SRGB: r = srgbEncode(clamp01(r)); g = srgbEncode(clamp01(g)); b = srgbEncode(clamp01(b)); break;
    case SPACE.P3: {
      const R = srgbDecode(r), G = srgbDecode(g), B = srgbDecode(b);   // P3 uses the sRGB transfer curve
      r = srgbEncode(clamp01(1.2249 * R - 0.2247 * G));
      g = srgbEncode(clamp01(-0.0420 * R + 1.0419 * G));
      b = srgbEncode(clamp01(-0.0197 * R - 0.0786 * G + 1.0979 * B));
      break;
    }
    default: break;   // sRGB, extended sRGB (clamped) and unresolved draw as sRGB
  }
  return [clamp01(r), clamp01(g), clamp01(b), clamp01(c.a)];
}
const colorVec = c => (c ? [c.r, c.g, c.b, c.a] : [0, 0, 0, 0]);
const vecColor = (v, space) => ({ r: v[0], g: v[1], b: v[2], a: v[3], space });

// ---- small matrix helpers ------------------------------------------------------------------------------------------

export function homography(m) { return [m[0], m[4], m[12], m[1], m[5], m[13], m[3], m[7], m[15]]; }   // row-major 3x3
export function inv3(h) {
  const [a, b, c, d, e, f, g, k, l] = h;
  const A = e * l - f * k, B = -(d * l - f * g), C = d * k - e * g;
  const det = a * A + b * B + c * C;
  if (!Number.isFinite(det) || Math.abs(det) < 1e-12) return null;
  const s = 1 / det;
  return [A * s, -(b * l - c * k) * s, (b * f - c * e) * s, B * s, (a * l - c * g) * s, -(a * f - c * d) * s, C * s,
    -(a * k - b * g) * s, (a * e - b * d) * s];
}
export function apply3(h, x, y) { const w = h[6] * x + h[7] * y + h[8]; return [(h[0] * x + h[1] * y + h[2]) / w, (h[3] * x + h[4] * y + h[5]) / w, w]; }
const isAxisAligned = h => Math.abs(h[1]) < 1e-9 && Math.abs(h[3]) < 1e-9 && Math.abs(h[6]) < 1e-12 && Math.abs(h[7]) < 1e-12 && h[0] > 0 && h[4] > 0;

function deviceBox(h, x, y, w, ht) {
  const pts = [apply3(h, x, y), apply3(h, x + w, y), apply3(h, x, y + ht), apply3(h, x + w, y + ht)];
  if (pts.some(p => !(p[2] > 1e-6))) return null;   // crosses behind the eye: the caller uses its clip box
  let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
  for (const [px, py] of pts) { x0 = Math.min(x0, px); y0 = Math.min(y0, py); x1 = Math.max(x1, px); y1 = Math.max(y1, py); }
  return [x0, y0, x1, y1];
}
const intersect = (a, b) => [Math.max(a[0], b[0]), Math.max(a[1], b[1]), Math.min(a[2], b[2]), Math.min(a[3], b[3])];
const empty = b => !(b[2] > b[0] && b[3] > b[1]);
const area = b => Math.max(0, b[2] - b[0]) * Math.max(0, b[3] - b[1]);

// ---- presentation values ---------------------------------------------------------------------------------------------

function byKey(node) {
  const m = new Map();
  const put = e => { const k = e.group ? e.anim.key : e.key; let l = m.get(k); if (!l) m.set(k, (l = [])); l.push(e); };
  const walk = (a, group) => {
    if (a.kind === ANIM_KIND.GROUP) { for (const c of a.children) walk(c, a); return; }
    put(group ? { group, anim: a } : a);
  };
  for (const a of node.anims.values()) walk(a, null);
  return m;
}

// The node's properties at media time t, animations applied.
export function present(node, t) {
  const v = {
    bounds: node.bounds, position: node.position, anchor: node.anchor, zPosition: node.zPosition, transform: node.transform,
    sublayerTransform: node.sublayerTransform, opacity: node.opacity, cornerRadius: node.cornerRadius,
    cornerRadii: node.cornerRadii, hidden: (node.flags & FLAG.HIDDEN) !== 0, stroke: node.shape ? node.shape.stroke : null,
    background: node.background, borderWidth: node.borderWidth, borderColor: node.borderColor,
    contentsRect: node.contents && node.contents.rect, strokeStart: node.shape ? node.shape.strokeStart : 0,
    strokeEnd: node.shape ? node.shape.strokeEnd : 1, fill: node.shape ? node.shape.fill : null,
    shadowOpacity: node.shadow ? node.shadow.opacity : 0, mesh: node.mesh || null, filters: node.filters, tint: node.tint, multiply: node.multiply, shadow: node.shadow,
    contentsTransform: node.contentsTransform,
  };
  if (!node.anims.size) return v;
  const k = byKey(node), get = key => k.get(key);
  let l;
  if ((l = get(KEY.POSITION))) v.position = sample(l, v.position, t);
  if ((l = get(KEY.POSITION_X))) v.position = [sample(l, [v.position[0]], t)[0], v.position[1]];
  if ((l = get(KEY.POSITION_Y))) v.position = [v.position[0], sample(l, [v.position[1]], t)[0]];
  if ((l = get(KEY.BOUNDS))) v.bounds = sample(l, v.bounds, t);
  if ((l = get(KEY.BOUNDS_SIZE))) { const s = sample(l, v.bounds.slice(2), t); v.bounds = [v.bounds[0], v.bounds[1], s[0], s[1]]; }
  if ((l = get(KEY.BOUNDS_ORIGIN))) { const o = sample(l, v.bounds.slice(0, 2), t); v.bounds = [o[0], o[1], v.bounds[2], v.bounds[3]]; }
  if ((l = get(KEY.ANCHOR_POINT))) v.anchor = sample(l, v.anchor, t);
  if ((l = get(KEY.Z_POSITION))) v.zPosition = sample(l, [v.zPosition], t)[0];
  if ((l = get(KEY.OPACITY))) v.opacity = clamp01(sample(l, [v.opacity], t)[0]);
  if ((l = get(KEY.TRANSFORM))) v.transform = sample(l, v.transform || IDENT4, t);
  for (const sk of SUB_KEYS) {
    if ((l = get(sk))) v.transform = applySubKey(sk, v.transform, sample(l, subKeyBase(sk, v.transform), t), false);
  }
  if ((l = get(KEY.SUBLAYER_TRANSFORM))) v.sublayerTransform = sample(l, v.sublayerTransform || IDENT4, t);
  if ((l = get(KEY.CORNER_RADIUS))) v.cornerRadius = Math.max(0, sample(l, [v.cornerRadius], t)[0]);
  if ((l = get(KEY.BORDER_WIDTH))) v.borderWidth = Math.max(0, sample(l, [v.borderWidth], t)[0]);
  if ((l = get(KEY.BACKGROUND_COLOR))) v.background = vecColor(sample(l, colorVec(v.background), t), v.background ? v.background.space : 0);
  if ((l = get(KEY.BORDER_COLOR))) v.borderColor = vecColor(sample(l, colorVec(v.borderColor), t), v.borderColor ? v.borderColor.space : 0);
  if ((l = get(KEY.CONTENTS_RECT)) && v.contentsRect) v.contentsRect = sample(l, v.contentsRect, t);
  if ((l = get(KEY.STROKE_START))) v.strokeStart = clamp01(sample(l, [v.strokeStart], t)[0]);
  if ((l = get(KEY.STROKE_END))) v.strokeEnd = clamp01(sample(l, [v.strokeEnd], t)[0]);
  if ((l = get(KEY.FILL_COLOR))) v.fill = vecColor(sample(l, colorVec(v.fill), t), v.fill ? v.fill.space : 0);
  if ((l = get(KEY.STROKE_COLOR))) v.stroke = vecColor(sample(l, colorVec(v.stroke), t), v.stroke ? v.stroke.space : 0);
  if ((l = get(KEY.CORNER_RADII))) {
    const base = v.cornerRadii || [v.cornerRadius, v.cornerRadius, v.cornerRadius, v.cornerRadius];
    v.cornerRadii = sample(l, base, t).map(x => Math.max(0, x));
  }
  if ((l = get(KEY.SHADOW_OPACITY))) v.shadowOpacity = clamp01(sample(l, [v.shadowOpacity], t)[0]);
  if ((l = get(KEY.HIDDEN))) v.hidden = sample(l, [v.hidden ? 1 : 0], t)[0] >= 0.5;
  if ((l = get(KEY.CONTENTS_TRANSFORM))) v.contentsTransform = sample(l, v.contentsTransform || [1, 0, 0, 1, 0, 0], t);
  if ((l = get(KEY.CONTENTS_COLOR)) && v.contentsRect) {
    const which = node.contents.format === IMG_FORMAT.A8 ? 'tint' : 'multiply', own = v[which] || { r: 1, g: 1, b: 1, a: 1, space: 0 };
    v[which] = vecColor(sample(l, colorVec(own), t), own.space);
  }
  if (v.shadow && (l = get(KEY.SHADOW_RADIUS))) v.shadow = { ...v.shadow, radius: Math.max(0, sample(l, [v.shadow.radius], t)[0]) };
  if (v.shadow && (l = get(KEY.SHADOW_OFFSET))) v.shadow = { ...v.shadow, offset: sample(l, v.shadow.offset, t) };
  for (const key of k.keys()) if (typeof key === 'string') {   // an input of a filter it has: that filter with the value of now
    const [, type, name] = key.split('.');
    v.filters = (v.filters || []).map(f => { if (f.type !== type) return f; const was = f.params[name], now = sample(get(key), typeof was === 'number' ? [was] : was || Array(FILTER_INPUTS[key]).fill(0), t); return { ...f, params: { ...f.params, [name]: FILTER_INPUTS[key] === 1 ? now[0] : now } }; });
  }
  if ((l = get(KEY.MESH))) {
    const still = (l[0].anim || l[0]).still, own = v.mesh && [v.mesh.x.length, v.mesh.y.length, ...v.mesh.x.flat(), ...v.mesh.y.flat()];
    const m = sample(l.filter(e => (e.anim || e).still.length === still.length), own && own.length === still.length && own[0] === still[0] ? own : still, t), nx = m[0];
    const lines = (from, n) => Array.from({ length: n }, (_, i) => [m[from + 2 * i], m[from + 2 * i + 1]]);
    v.mesh = { x: lines(2, nx), y: lines(2 + 2 * nx, m[1]) };
  }
  return v;
}

// ---- the walk --------------------------------------------------------------------------------------------------------

// Display list: items in paint order.
//   {t:'quad', inst: Float32Array(STRIDE), tex: null | {image: hash} | {mask: key} | {gradient: true}}
//   {t:'group', inst, box, items, mask, fx}   items drawn offscreen over the integer device box, with mask's coverage when it
//                                         is a list, then drawn back; fx (or null): {steps, vibrant, blend} (filterFx, BLENDS)
//   {t:'backdrop', inst, box, steps, inGroup, group}   what lies below the node's rounded rect, its steps applied (drawBackdrop);
//                                         with group, the sample its group's capture took instead
//   {t:'capture', box, group}             a captureOnly backdrop: the surface's pixels in box become its group's sample
// Every step is charged to one Budget before it runs, the drawer's share of it included (its pixels, clips and layers).
// Past the budget, past CUTS pieces cut from the frame, or when something of the scene cannot be drawn as it is (a number
// that is none, more gradients than there are ramps), nothing of it is drawn: the whole tile is the frame (`over`).
export const CUTS = 256;
// the drawer holds one sample per backdrop group until the draw ends: at most this many views of pixels in all, else the
// whole frame
export const CAPTURE_VIEWS = 2;
export const RAMPS = 256;
export const MASK_BYTES = 64 << 20;   // the masks one draw holds
function spend(st, n) {
  if (!st.budget.charge(n)) st.over = true;
  return st.over;
}
function giveUp(st, why) { st.over = true; st.list.note(why); }

// The tile as the device's frame, whole: one cut the size of the target.
export function wholeFrame(size) {
  const list = new DisplayList(), view = [0, 0, size[0], size[1]], ident = [1, 0, 0, 0, 1, 0, 0, 0, 1];
  list.over = true; list.stats.cuts = list.stats.quads = 1;
  list.items.push({ t: 'quad', tex: null, inst: instance({ dclip: view, clips: [] }, ident, ident, view, [0, 0, 0, 0], -1, FILL.CUT, 1, {}) });
  return list;
}

export class DisplayList {
  constructor() {
    this.over = false;        // the scene asked for too much, or for what cannot be drawn: this is wholeFrame's list
    this.moving = false;      // something drawn is animating at this time
    this.next = Infinity;     // the media time the next animation of something drawn starts
    this.items = []; this.images = new Map(); this.masks = new Map(); this.ramps = [];
    this.near = [];           // device boxes drawn a little differently from the device, told and not cut
    this.stats = { quads: 0, groups: 0, placeholders: 0, cuts: 0, unsupported: {}, culled: 0, nonfinite: 0 };
  }
  note(what) { this.stats.unsupported[what] = (this.stats.unsupported[what] || 0) + 1; }
}

// Compose the scene at media time t into a list for a target of `size` device pixels, the scene drawn at `scale` px/pt.
export function compose(scene, t, { scale = 1, size = [scene.size[0], scene.size[1]], maskCache = null,
  budget = new Budget(), shift = null, cutOld = false } = {}) {
  const list = new DisplayList();
  list.edges = scene.edges;
  const root = scene.rootNode();
  const view = [0, 0, size[0], size[1]];
  if (!root) return list;
  const st = { scene, t, list, maskCache: maskCache || new Map(), seen: new Set(), usedMasks: new Set(),
    budget, cuts: 0, maskBytes: 0, over: false, shift, stack: new Set(), placed: new Map(), parents: null, portals: 0,
    hides: hiddenSources(scene, budget), sourceAt: new Map(), scale, size, glassUsed: new Set(), faint: [],
    captures: new Map(), captureCap: CAPTURE_VIEWS * area(view), captured: 0, cutOld };
  const ctx = { M: S4(scale, scale), clips: [], dclip: view, alpha: 1, depth: 0, out: list.items, bounds: null, t, group: false,
    through: 1, plain: true, portal: null, born: -Infinity, moved: -Infinity };
  drawNode(st, root, ctx, null);
  if (maskCache) for (const k of maskCache.keys()) if (!st.usedMasks.has(k)) maskCache.delete(k);
  if (!st.over) { seenOnly(list); list.stats.work = budget.spent; return list; }
  const whole = wholeFrame(size);
  whole.stats.work = budget.spent; whole.stats.unsupported = list.stats.unsupported;
  return whole;
}

// Cuts are drawn last, over everything, so a cut under something opaque hid what is drawn above both: in Wikipedia one layer the tap cannot say, 221 points high and at 0.012 of full strength, lies under the
// bar's white, 176 high, and took the title and the search field from the drawer (MEASURED, 12-23). What is covered whole by one opaque layer painted later is not seen, whatever it is: a cut goes as far as
// its box is not covered, when what is left is one box. Only the cut of a whole layer or of a shadow's ring, which lies under its layer (`all`): that of a corner says that the layer's own drawing is not right there. Counted as covering: a plain colour without a clip of its own, a turn, a filter or a group around it, of a layer of which the tap says all, in whole pixels, between its round corners.
const COVERS = 16;
function seenOnly(list) {
  const over = [], c = [0, 0, 0, 0];
  const trim = items => { for (const it of items) { if (it.items) trim(it.items); if (it.mask) trim(it.mask); if (it.all) shrink(it); } };
  const shrink = it => {
    const f = it.inst, b = deviceBox(f.subarray(I.H, I.H + 9), f[I.RECT], f[I.RECT + 1], f[I.RECT + 2], f[I.RECT + 3]);
    if (!b) return;
    for (let i = 0; i < 4; i++) c[i] = i < 2 ? Math.max(b[i], f[I.DCLIP + i]) : Math.min(b[i], f[I.DCLIP + i]);
    let less = false;
    for (let again = true; again && !empty(c);) {
      again = false;
      for (const o of over) for (const [a, x] of [[1, 0], [0, 1]]) {   // from edge to edge in x: less high; in y: less wide
        if (o[x] > c[x] || o[x + 2] < c[x + 2]) continue;
        if (o[a] <= c[a] && o[a + 2] > c[a]) { c[a] = Math.min(o[a + 2], c[a + 2]); again = less = true; }
        if (o[a + 2] >= c[a + 2] && o[a] < c[a + 2]) { c[a + 2] = Math.max(o[a], c[a]); again = less = true; }
        if (empty(c)) break;
      }
    }
    if (!less) return;
    if (empty(c)) { it.covered = true; list.note('cut covered'); return; }
    f.set(c, I.DCLIP); list.note('cut covered in part');
  };
  for (let i = list.items.length - 1; i >= 0; i--) {
    const it = list.items[i], f = it.inst;
    if (over.length) trim([it]);
    if (it.t !== 'quad' || f[I.KIND] !== FILL.SOLID || over.length >= COVERS || f[I.NCLIP] || !(f[I.OPACITY] >= 1) || !(f[I.COLOR + 3] >= 1) || it.node.unsupported && it.node.unsupported.length) continue;
    const H = f.subarray(I.H, I.H + 9);
    if (H[1] || H[3] || H[6] || H[7] || !(H[0] > 0 && H[4] > 0 && H[8] > 0)) continue;
    const r = Math.max(f[I.RADII], f[I.RADII + 1], f[I.RADII + 2], f[I.RADII + 3]), b = deviceBox(H, f[I.RECT], f[I.RECT + 1] + r, f[I.RECT + 2], f[I.RECT + 3] - 2 * r);
    if (!b) continue;
    const o = [Math.ceil(Math.max(b[0], f[I.DCLIP])), Math.ceil(Math.max(b[1], f[I.DCLIP + 1])), Math.floor(Math.min(b[2], f[I.DCLIP + 2])), Math.floor(Math.min(b[3], f[I.DCLIP + 3]))];
    if (!empty(o)) over.push(o);
  }
  if (list.stats.unsupported['cut covered']) { const keep = items => items.filter(it => { if (it.items) it.items = keep(it.items); if (it.mask) it.mask = keep(it.mask); return !it.covered; }); list.items = keep(list.items); }
}

function grow(ctx, box) {
  if (!ctx.bounds || !box) return;
  const b = ctx.bounds;
  b[0] = Math.min(b[0], box[0]); b[1] = Math.min(b[1], box[1]); b[2] = Math.max(b[2], box[2]); b[3] = Math.max(b[3], box[3]);
}

function cornerRadii(node, v, w, h) {
  const half = Math.min(w, h) / 2, m = node.maskedCorners;
  const r = v.cornerRadii || [v.cornerRadius, v.cornerRadius, v.cornerRadius, v.cornerRadius];   // tl, tr, br, bl
  // maskedCorners bits: 1 minX minY (tl), 2 maxX minY (tr), 4 minX maxY (bl), 8 maxX maxY (br)
  const on = [m & 1, m & 2, m & 8, m & 4];
  return r.map((x, i) => (on[i] ? Math.min(x, half) : 0));
}

// -1 circular corners, 0 continuous ones (draw.js cuts the device's curve at the rect's midlines when the radius nears half)
function smoothFor(node, radii) {
  return node.cornerCurve && Math.max(...radii) > 0 ? 0 : -1;
}

// the node, its subtree and its group; st.stack holds the nodes being drawn. Only a kids cycle reaches here with a node
// already on it (a portal whose source is on it is cut 'portal cycle' before it draws): CA's trees have none, so the stream
// is not one the device drew, and the whole tile goes to the frame, as the depth guard did before
function drawNode(st, node, parentCtx, parentKind) {
  if (st.stack.has(node.id)) { giveUp(st, 'cycle'); return; }
  st.stack.add(node.id);
  try { drawNodeBody(st, node, parentCtx, parentKind); } finally { st.stack.delete(node.id); }
}

function drawNodeBody(st, node, parentCtx, parentKind) {
  const { list } = st;
  const portalRoot = parentCtx.portal && parentCtx.portal.root === node.id;
  // a portal's hidden source is drawn only through the portal (the device does not draw it in its own place)
  if (st.hides.has(node.id) && !portalRoot) { list.note('portal source hidden'); return; }
  if (!parentCtx.portal) st.placed.set(node.id, parentCtx.M);   // where its parent put it: a portal's source is found from here
  if (st.glassUsed.has(node.id)) return;   // an SDF layer a glass drew as its shapes (drawGlass)
  st.node = node;   // the node whose quads are emitted now (the census tool reads it; the parent takes it back after each kid)
  const born = Math.max(parentCtx.born, node.bornAt), moved = Math.max(parentCtx.moved, node.movedAt);
  const since = st.since = Math.max(born, Math.min(node.otherAt, moved));   // for each item: emit
  if (st.over || spend(st, COST.NODE + COST.LIST * (node.kids.length + (node.unsupported ? node.unsupported.length : 0)
    + (node.filters ? node.filters.length : 0) + (node.compositingFilter ? node.compositingFilter.length : 0)))) return;
  if (parentCtx.depth > LIMITS.depth) { giveUp(st, 'depth'); return; }
  // the node's own time space (timing group), outside in
  const t = node.timing ? (parentCtx.t - node.timing.begin) * node.timing.speed + node.timing.offset : parentCtx.t;
  if (node.anims.size) {
    let weight = 0;
    for (const a of node.anims.values()) weight += a.weight;
    if (spend(st, COST.ANIM * weight)) return;
    for (const a of node.anims.values()) {
      const ph = phase(a, t);
      if (ph.moving || (node.timing && ph.next < Infinity)) list.moving = true;   // its own time space: redrawn while it runs
      else if (ph.next < list.next && !parentCtx.timed) list.next = ph.next;
      if (ph.next < Infinity && parentCtx.timed) list.moving = true;
    }
  }
  let v = present(node, t);
  if (v.hidden) return;
  // a portal draws its source at the source's own opacity only when it matches it
  if (portalRoot && !(parentCtx.portal.flags & PORTAL.MATCHES_OPACITY)) v = { ...v, opacity: 1 };
  if (portalRoot) v = shownAs(v, parentCtx.portal);
  // the page scrolls this layer ahead of the device (scroll.js): its bounds origin moves by the page's lead
  if (st.shift && node.id === st.shift.id) v = { ...v, bounds: [v.bounds[0] + st.shift.dx, v.bounds[1] + st.shift.dy, v.bounds[2], v.bounds[3]] };
  if (node.skipped) list.stats.skippedAnims = (list.stats.skippedAnims || 0) + node.skipped;
  if (node.unsupported && node.unsupported.length) for (const u of node.unsupported) list.note(`host ${u}`);
  let opacity = v.opacity * parentCtx.alpha;
  if (parentCtx.pair && v.opacity < 0.999 && comesOver(st, node, parentCtx.sibs)) opacity *= parentCtx.pair;
  if (v.opacity <= 0.001) return;
  const [bx, by, bw, bh] = v.bounds;
  const follows = node.matched.size ? matchedPlace(st, node, v, parentCtx) : null;
  const W = follows || mat4mul(parentCtx.M, localMatrix(v));
  const H = homography(W), Hinv = inv3(H);
  if (!Hinv) return;
  if (!(node.flags & FLAG.DOUBLE_SIDED) && node.transform && (H[0] * H[4] - H[1] * H[3]) * H[8] < 0) return;

  // a node the drawer cannot draw is cut from the device's own frame: its rect, its subtree, at full alpha (the frame has it)
  if (st.scene.says && glassMatter(st, node)) { list.note('glass matter'); return; }
  if (st.scene.says && bareSdf(st, node)) { list.note('shapes alone'); return; }
  if (st.scene.says && node.kind === KIND.PORTAL && (v.filters || []).some(f => f.type === LENS)) { list.note('lens draws nothing'); return; }
  let why = cutReason(st, node, v, W, parentCtx, !!follows), mesh = null;
  if (!why && v.mesh && typeof (mesh = meshPlan(v, H)) === 'string') { why = mesh; mesh = null; }
  if (why && st.scene.says && faint(st, node, v, parentCtx, H)) { list.note(`faint ${why}`); return; }
  if (why) {
    list.note(`cut ${why}`);
    list.stats.cuts++;
    const bw0 = v.bounds[2], bh0 = v.bounds[3], r0 = cornerRadii(node, v, bw0, bh0);
    emit(st, { ...parentCtx, alpha: 1 }, H, Hinv, v.bounds, r0, smoothFor(node, r0), FILL.CUT, { all: true });
    if (isGlass(node)) cutGlassShadow(st, parentCtx, node, v, H, Hinv);
    return;
  }
  if (hole(node)) {
    if (!punch(st, parentCtx, v, H, cornerRadii(node, v, v.bounds[2], v.bounds[3]))) { list.note('cut hole'); list.stats.cuts++; emit(st, { ...parentCtx, alpha: 1 }, H, Hinv, v.bounds, [0, 0, 0, 0], -1, FILL.CUT, { all: true }); }
    return;
  }
  const from = parentCtx.out.length;
  const part = partialCuts(node);
  for (const u of part) list.note(`part ${u}`);
  if (part.length) cutParts(st, parentCtx, H, Hinv, v.bounds, part);
  const masked = node.mask ? st.scene.nodes.get(node.mask) : null;
  const hasKids = node.kids.length > 0 || node.kind === KIND.HOST_LINK;
  // filters on the layer's own pixels, the vibrant matrix, a blend onto what is below, and a parent whose kids blend (Core
  // Animation's group blending: a destIn or sourceIn kid blends with its siblings, not the whole screen; INFERRED from
  // allowsGroupBlending's default) are all drawn offscreen
  const ffx = node.kind === KIND.BACKDROP ? null : filterFx(v.filters);
  if (ffx && ffx.none) { list.note('drawn as nothing'); return; }
  const blend = blendOf(node);
  const pair = ffx && ffx.pair || 0;
  const fx = (ffx && (ffx.steps.length || ffx.vibrant)) || blend || pair ? { steps: ffx ? ffx.steps : [], vibrant: ffx ? ffx.vibrant : null, blend, ...(pair ? { pair } : {}) } : null;
  const isolate = kidsBlend(st, node);
  const group = masked || (v.opacity < 0.999 && (node.flags & FLAG.GROUP_OPACITY) && hasKids) || fx || isolate || mesh;
  let ctx = { ...parentCtx, born, moved, alpha: group ? 1 : opacity, depth: parentCtx.depth + 1, pair: pair || parentCtx.pair || 0, t, timed: parentCtx.timed || !!node.timing,
    through: parentCtx.through * v.opacity, plain: parentCtx.plain && !masked && !fx && !isolate && !mesh && !node.skipped };
  let groupItems = null;
  if (group) {
    groupItems = []; ctx.out = groupItems; ctx.bounds = [Infinity, Infinity, -Infinity, -Infinity]; ctx.group = true;
  }

  const rad = cornerRadii(node, v, bw, bh), smooth = smoothFor(node, rad);
  const quad = (kind, extra) => emit(st, ctx, H, Hinv, [bx, by, bw, bh], rad, smooth, kind, extra);

  // 0. the shadow, under everything the layer draws and outside its own clip; one the drawer cannot shape is the frame's
  let cast = -1;
  if (node.shadow && v.shadowOpacity > 0 && !part.includes('shadow') && !drawShadow(st, ctx, node, v, H, Hinv, rad, smooth)) {
    cast = ctx.out.length;   // the shadow of what the layer holds: once that is known (castShadow)
  }
  if (st.over) return;
  // 1. background, 2. contents (clipped to the bounds' rounded rect when masksToBounds), 3. sublayers, 4. border
  if (v.background && v.background.a > 0) quad(FILL.SOLID, { color: toSRGB(v.background) });
  if (node.kind === KIND.GRADIENT && node.gradient) drawGradient(st, ctx, node, H, Hinv, v, rad, smooth);
  if (node.unsupported && node.unsupported.includes('+contentsSmall') && !(st.scale === 1 && !older(node.contents, bw) && onPixels(H))) nearly(st, ctx, node, H, [bx, by, bw, bh]);
  let inner = ctx;
  if (v.masks ?? !!(node.flags & FLAG.MASKS_TO_BOUNDS)) inner = pushClip(ctx, H, Hinv, [bx, by, bw, bh], rad, smooth, st.list);
  if (node.kind === KIND.BACKDROP) drawBackdrop(st, ctx, node, v, H, Hinv, rad, smooth, W);
  if (inner) {
    if (node.contents && node.kind !== KIND.SHAPE) drawContents(st, inner, node, v, W, H, Hinv, rad, smooth);
    if (node.kind === KIND.SHAPE && node.shape) drawShape(st, inner, node, v, W);
    if (node.kind === KIND.PORTAL) drawPortal(st, ctx, node, v, H, Hinv, rad, smooth);
    if (st.over) return;
    const kidCtx = { ...inner, M: kidMatrix(node, v, W), from: group ? 0 : from };
    if (node.kind === KIND.HOST_LINK && node.hostContext) {
      const rootId = st.scene.contexts.get(node.hostContext);
      if (rootId && !st.seen.has(node.hostContext)) {
        st.seen.add(node.hostContext);
        const r = st.scene.nodes.get(rootId);
        if (r) drawNode(st, r, kidCtx, node.kind);
        st.seen.delete(node.hostContext);
      } else if (rootId) list.note('host cycle');
    }
    let kids = blurMask(node) ? [] : node.kids.map(id => st.scene.nodes.get(id)).filter(k => k && k !== node);
    // zPosition orders siblings when any is non-zero (stable otherwise); a transform-3d node sorts by depth the same way in v1
    if (kids.some(k => k.zPosition !== 0)) kids = kids.map((k, i) => [k, i]).sort((a, b) => a[0].zPosition - b[0].zPosition || a[1] - b[1]).map(x => x[0]);
    kidCtx.sibs = kids;   // the siblings in drawing order (a glass finds its material layer among them: glassSibling)
    for (const kid of kids) { if (st.over) return; drawNode(st, kid, kidCtx, node.kind); st.node = node; st.since = since; }
  }
  if (v.borderWidth > 0 && v.borderColor && v.borderColor.a > 0) {
    quad(FILL.SOLID, { color: toSRGB(v.borderColor), border: v.borderWidth });
  }

  if (cast >= 0 && !st.over && !(st.scene.says && !masked && !fx && !mesh && castShadow(st, ctx, v, H, cast))) {
    const over = ctx.out.splice(cast);   // under what the layer draws
    list.note('part shadow');
    cutParts(st, parentCtx, H, Hinv, v.bounds, ['shadow']);
    for (const i of over) ctx.out.push(i);
  }
  if (!group || st.over) return;
  // the group: its own bounds, the mask's, the clip
  let box = ctx.bounds;
  if (mesh) box = [box[0] - mesh.reach, box[1] - mesh.reach, box[2] + mesh.reach, box[3] + mesh.reach];
  let maskItems = null, maskBox = null;
  if (masked) {
    maskItems = [];
    const mctx = { ...parentCtx, M: mat4mul(W, node.kind === KIND.TRANSFORM_3D ? IDENT4 : FLATTEN), alpha: 1, plain: false, out: maskItems,
      bounds: [Infinity, Infinity, -Infinity, -Infinity], depth: parentCtx.depth + 1, clips: [], dclip: parentCtx.dclip };
    // a shape on its way from one path to another (a popover that opens: a value the feed does not say): the path it goes to, and what it shows is told as near
    const loose = masked.kind === KIND.SHAPE && !!masked.shape && !!masked.unsupported && masked.unsupported.length === 1 && masked.unsupported[0] === 'anim-value';
    const cutsBefore = list.stats.cuts;
    drawNode(st, loose ? Object.assign(Object.create(Object.getPrototypeOf(masked)), masked, { unsupported: null }) : masked, mctx, node.kind);
    if (list.stats.cuts > cutsBefore) {   // the mask, or a part of it, is not known: what it shows of the layer is not either
      const b = intersect(box, parentCtx.dclip), ident = [1, 0, 0, 0, 1, 0, 0, 0, 1];
      list.note('cut mask');
      if (!empty(b)) emit(st, { ...parentCtx, alpha: 1 }, ident, ident, [b[0], b[1], b[2] - b[0], b[3] - b[1]], [0, 0, 0, 0], -1, FILL.CUT, { all: true });
      return;
    }
    maskBox = mctx.bounds;
    box = intersect(box, maskBox);
    if (loose) { const b = intersect(box, parentCtx.dclip); if (!empty(b)) { list.note('mask on its way'); list.near.push(b); } }
  }
  // a blur spreads the group's pixels: the layer reaches three sigma (device pixels) further, and is charged for it
  const dfx = fx ? deviceFx(fx, H) : null;
  const reach = dfx ? Math.ceil(3 * dfx.steps.reduce((m, s) => Math.max(m, s.blur || 0), 0)) : 0;
  if (reach > 0 && !empty(box)) box = [box[0] - reach, box[1] - reach, box[2] + reach, box[3] + reach];
  box = intersect(box, parentCtx.dclip);
  if (empty(box)) return;
  box = [Math.floor(box[0]) - 1, Math.floor(box[1]) - 1, Math.ceil(box[2]) + 1, Math.ceil(box[3]) + 1];
  box = intersect(box, [Math.floor(parentCtx.dclip[0]), Math.floor(parentCtx.dclip[1]), Math.ceil(parentCtx.dclip[2]), Math.ceil(parentCtx.dclip[3])]);
  if (empty(box)) return;
  const ident = [1, 0, 0, 0, 1, 0, 0, 0, 1];
  const inst = instance(parentCtx, ident, ident, [box[0], box[1], box[2] - box[0], box[3] - box[1]], [0, 0, 0, 0], -1,
    masked ? FILL.GROUP_MASKED : FILL.GROUP, opacity, { color: [1, 1, 1, 1], uv: [0, 0, 1, 1] });
  if (!finite(inst)) { list.stats.nonfinite++; giveUp(st, 'a number that is none'); return; }
  // each filter step and the vibrant matrix's backdrop layer is one more pass over the box; so is plusD's blender, which reads
  // what is below it (on WebGL a copy of the box; SEC-3462 FU-2)
  const passes = fx ? fx.steps.length + (fx.vibrant ? 2 : 0) + (fx.blend === 'plusD' || fx.pair ? 1 : 0) : 0;
  if (spend(st, (COST.GROUP + area(box) * COST.LAYER_PIXEL) * (masked ? 2 : 1) + area(box) * COST.LAYER_PIXEL * passes +
    COST.CLIP * parentCtx.clips.length)) return;
  list.stats.groups++;
  parentCtx.out.push({ t: 'group', inst, box, items: groupItems, mask: maskItems, fx: dfx, mesh });
  grow(parentCtx, box);
}

// Viewer-side bounds (FLS1 5.3): every blur radius, colour-matrix value and backdrop scale the drawer uses goes through
// these, whatever a frame carried (the decoder refuses what the guest's reader would not ship; this holds even if it did not).
const clampTo = (x, lo, hi) => (x >= lo ? (x <= hi ? x : hi) : lo);   // NaN -> lo
export function boundedFilter(f) {
  const params = Object.create(null);
  for (const [k, v] of Object.entries(f.params || {})) {
    if (k === 'inputRadius') params[k] = clampTo(+v, 0, FILTER_RULES.blurRadius);
    else if (Array.isArray(v)) params[k] = v.map(x => clampTo(x, -FILTER_RULES.value, FILTER_RULES.value));
    else params[k] = clampTo(+v, -FILTER_RULES.value, FILTER_RULES.value);
  }
  if (f.type === 'colorMatrix' || f.type === 'vibrantColorMatrix') {
    const m = params.inputColorMatrix;
    if (!Array.isArray(m) || m.length !== 20) params.inputColorMatrix = [1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 1, 0];
  }
  return { type: f.type, params };
}
export function boundedBackdrop(b) {
  return { group: b.group, flags: b.flags, scale: clampTo(b.scale, FILTER_RULES.backdropScaleMin, FILTER_RULES.backdropScale) };
}

// The guest's two reasons that cost only part of a node (scene_tap_qc.h, "Viewer tiling by reason"; FLS1 5.2 group 24): the
// node and its subtree draw, and the frame fills what the reason covers. "shadow": the ring outside the bounds. "cornerRadii"
// (an elliptical or unreadable corner: group 8 keeps the layer's own cornerRadius; circular per-corner radii ship as group 8): the four corner squares. Neither reason says how large, so both are bounded here.
const PART_CUTS = new Set(['shadow', 'cornerRadii']);
export const SHADOW_RING = 64;     // points outside the bounds
export const CORNER_SQUARE = 64;   // points along each edge, at most half the shorter side
function partialCuts(node) {
  return node.unsupported ? node.unsupported.filter(u => PART_CUTS.has(u)) : [];
}
function cutParts(st, ctx, H, Hinv, [x, y, w, h], part) {
  const cut = (rect, all) => {   // by the part's own edges: a full-screen window's ring is off the screen and is not cut at all
    if (empty(intersect(deviceBox(H, ...rect) || ctx.dclip, ctx.dclip))) return;
    emit(st, { ...ctx, alpha: 1 }, H, Hinv, rect, [0, 0, 0, 0], -1, FILL.CUT, { all });
  };
  if (part.includes('shadow')) {
    const m = SHADOW_RING;
    cut([x - m, y - m, w + 2 * m, m], true); cut([x - m, y + h, w + 2 * m, m], true);
    cut([x - m, y, m, h], true); cut([x + w, y, m, h], true);
  }
  if (part.includes('cornerRadii')) {
    const c = Math.min(CORNER_SQUARE, Math.min(w, h) / 2);
    cut([x, y, c, c]); cut([x + w - c, y, c, c]); cut([x, y + h - c, c, c]); cut([x + w - c, y + h - c, c, c]);
  }
}

// A word with a plus in front: a reason of the feed's first form, for a reader of the second, where it is said after all (fls1.js WAITS, MESH, FILTERS2).
// Drawn when this page draws what is said; else the layer is cut as for the plain word.
// `+contentsSmall`: a stand-in of one pixel a point for a picture the display server makes itself (a page that opens): for a movement, and told as near on a
// screen of more pixels (drawNodeBody). At rest the device's own picture is sharper.
// Of another width than one pixel a point it is no stand-in of what the layer shows now but the picture that place had last, up to two seconds ago (the feed says so while
// the new one is on its way): something stands there, and nobody knows whether it is the same
const older = (c, w) => !!c && Math.abs(c.w - w) > 1.5;
const onPixels = H => H[0] === 1 && H[4] === 1 && H[1] === 0 && H[3] === 0 && H[6] === 0 && H[7] === 0 && Math.abs(H[2] - Math.round(H[2])) < 1e-3 && Math.abs(H[5] - Math.round(H[5])) < 1e-3;
// a stand-in is told as near: whole when it may be another picture; else only where it is likely to be off: where its neighbours differ and its pixels fall between the
// screen's (draw.js doubt). MEASURED, Wikipedia's article coming in at 1x: 3 to 17 % of the blocks are off, all of them on letters and photos
function nearly(st, ctx, node, H, rect) {
  const box = deviceBox(H, ...rect), c = node.contents, b = box && intersect(box, ctx.dclip);
  if (!b || empty(b)) return;
  if (!older(c, rect[2]) && c && c.gravity === 0 && !c.flipped && isAxisAligned(H) && c.rect.every((x, i) => x === (i > 1 ? 1 : 0))) b.busy = { hash: c.hash, H, rect, scale: st.scale, op: ctx.alpha, over: !ctx.group };
  st.list.near.push(b);
}
function saidAfterAll(st, node, word) {
  if (word === '+contents') return !!node.contents;
  if (word === '+contentsTransform') return !!node.contentsTransform;
  if (word === '+contentsSmall') return !!node.contents && !st.cutOld;
  if (word === '+anim-keypath' || word === '+anim-value') return !node.unread || !node.unread.size;
  if (word === '+overrides') return !!node.overrides && Object.entries(node.overrides).every(([k, x]) => Object.hasOwn(OVER, k) && numbers(x).length === OVER[k][0]);
  if (word === '+backdrop') return true;   // it may filter in place: the same pixels
  if (word === '+meshTransform') return !!node.mesh || [...node.anims.values()].some(a => a.key === KEY.MESH);
  if (word === '+filters') return !!node.filters2;   // whether they can be drawn is asked of them below, as of any other
  return false;
}
// A layer drawn through a flat grid (a tab change bends both pages a little): the lines in device pixels, from where to where. Null when no line moves by
// what an eye could see; a word when this page cannot draw it.
const MESH_STILL = 1 / 32;   // of a pixel
function meshPlan(v, H) {
  const [x, y, w, h] = v.bounds;
  if (H[1] || H[3] || H[6] || H[7] || !(H[0] > 0 && H[4] > 0 && H[8] > 0)) return 'mesh turned';
  const along = (l, o, s, k, m) => l.map(([a, b]) => [((o + a * s) * k + m) / H[8], ((o + b * s) * k + m) / H[8]]);
  const p = { x: along(v.mesh.x, x, w, H[0], H[2]), y: along(v.mesh.y, y, h, H[4], H[5]), reach: 0 };
  for (const l of [p.x, p.y]) for (let i = 0; i < l.length; i++) {
    if (i && !(l[i][0] >= l[i - 1][0] && l[i][1] >= l[i - 1][1])) return 'mesh folded';
    p.reach = Math.max(p.reach, Math.abs(l[i][0] - l[i][1]));
  }
  return p.reach < MESH_STILL ? null : p;
}
// Why the drawer cannot draw this node itself (null: it can).
// The text cursor (a thin bar that blinks for ever) between two pixels: the device leaves its half pixels out on one side or on both, which it does not
// do to a button (MEASURED 12-22: bars from 202.5 to 208.5 and 248.56 to 254.44 px; the same rule for all layers broke 32 moments of buttons).
function caretOffGrid(st, node, W) {
  const [bx, , bw] = node.bounds;
  if (!(bw > 0 && bw <= 4) || !node.background || !node.anims.size || ![...node.anims.values()].some(a => a.kind === ANIM_KIND.KEYFRAME && a.repeat > 1e6)) return false;
  return [bx, bx + bw].some(x => { const p = W[0] * x + W[12]; return Math.abs(p - Math.round(p)) > 0.05; });
}
// A plain square box inside a capsule (a switch's knob in its track): the device draws it round, and the feed says corner radius 0 (MEASURED 12-22,
// Settings). Told by its place: within a capsule beside it or beside a layer it fills, a little in from its edges and nearly as high.
function squareInCapsule(st, node) {
  const v = present(node, st.t);
  let [, , w, h] = v.bounds, x = 0, y = 0, id = node.id;
  if (v.cornerRadius || v.cornerRadii || node.shape || node.mask || w > 64 || h > 64 || !(w > 4 && h > 4)) return false;
  for (let n = node, nv = v, up = 0; up < 3; up++) {
    const p = st.scene.nodes.get(parents(st).get(id));
    if (!p || nv.transform && [0, 5].some(i => nv.transform[i] !== 1) || nv.transform && [1, 4, 12, 13].some(i => nv.transform[i])) return false;
    x += nv.position[0] - nv.anchor[0] * nv.bounds[2] - (up ? nv.bounds[0] : 0); y += nv.position[1] - nv.anchor[1] * nv.bounds[3] - (up ? nv.bounds[1] : 0);
    for (const k of p.kids) {
      if (k === id) break;
      const b = st.scene.nodes.get(k); if (!b || !b.background) continue;
      const bv = present(b, st.t), bw = bv.bounds[2], bh = bv.bounds[3], bx = bv.position[0] - bv.anchor[0] * bw, by = bv.position[1] - bv.anchor[1] * bh;
      if (!bv.hidden && bw > bh && bv.cornerRadius >= bh / 2 - 0.5 && h >= bh * 0.6 && x >= bx + 1 && y >= by + 1 && x + w <= bx + bw - 1 && y + h <= by + bh - 1) return true;
    }
    n = p; nv = present(p, st.t); id = p.id;
  }
  return false;
}
// What cannot be drawn is left out, and not cut, when nobody can see it: laid over the rest at an opacity of 3 of 255 or less in all (its own times that of everything it lies in), it changes no pixel by more
// than 3 of 255, whatever it holds, were it black on white. A cut there costs far more: it shows the frame over all that is drawn above it, too. The scroll edge of iOS 26 has such a layer behind each bar,
// 642 points wide, a surface whose pixels the tap does not say (MEASURED 12-22 and 12-23 in Settings, Wikipedia and Ice Cubes: 12 to 39 % of the screen was cut, most of it for this layer).
// Not where 3 of 255 need not stay 3 of 255: a mask, a mixing rule or a filter on it or on what it lies in, siblings that mix, a colour brighter than white; nor a layer that others read (a backdrop, a
// portal, the shapes of a glass), nor sublayers that are not one picture before they fade; and where two such layers lie over each other only as long as both together are that faint.
// Glass drawn above it reads what is below it: there the difference goes through the glass's own colours (compared by pixels).
export const FAINT = 3 / 255 + 1e-4;
const READ = new Set([KIND.BACKDROP, KIND.PORTAL, KIND.SDF, KIND.SDF_ELEMENT, KIND.HOST_LINK, KIND.REPLICATOR, KIND.EMITTER]);
const some = l => !!l && l.length > 0, wide = c => !!c && c.space !== SPACE.SRGB && c.space !== SPACE.P3;
function faint(st, node, v, ctx, H) {
  const a = ctx.through * v.opacity;
  if (!(a <= FAINT) || !ctx.plain || node.skipped || node.matched && node.matched.size || node.mask || node.shadow || some(node.filters) || some(node.compositingFilter) || some(node.backgroundFilters)) return false;
  if (some(node.kids) && !(node.flags & FLAG.GROUP_OPACITY) || !tame(st, node, { n: 64 })) return false;
  const box = deviceBox(H, ...v.bounds) || ctx.dclip;
  let sum = a;
  for (const f of st.faint) if (!empty(intersect(f.box, box))) sum += f.a;
  if (sum > FAINT) return false;
  st.faint.push({ box, a });
  return true;
}
// nothing in it that others read, that mixes or that is drawn many times over, and no colour brighter than white; more than 64 layers are not looked through
const HOLDS = new Set(['contents', 'contentsSurface', 'cornerRadii']);   // the tap's words for what a layer holds, whatever that is; any other may be a way of mixing
function tame(st, node, left) {
  if (--left.n < 0 || node.unsupported && node.unsupported.some(u => !HOLDS.has(u)) || some(node.compositingFilter) || some(node.filters) || some(node.backgroundFilters) || READ.has(node.kind) || node.contents && node.contents.format === IMG_FORMAT.RGBA16F || wide(node.background) || wide(node.borderColor)) return false;
  return node.kids.every(id => { const k = st.scene.nodes.get(id); return !k || tame(st, k, left); });
}
function cutReason(st, node, v, W, ctx, follows) {
  if (node.kind !== KIND.BACKDROP && node.kind !== KIND.PORTAL && drawsAsPlaceholder(node.kind)) return `kind ${node.kind}`;
  if (node.matched && node.matched.size && !follows) return 'match animation';   // it follows a source the page does not evaluate yet
  if (node.contents && node.contents.type !== 'image') return 'surface contents';
  if (node.contents && cropped(node)) return 'contents cropped';
  if (node.contents && onSheet(node)) return 'contents sheet';
  if (caretOffGrid(st, node, W)) return 'cursor between pixels';
  if (node.background && !node.contents && !node.kids.length && squareInCapsule(st, node)) return 'corners not said';
  const said = node.kind === KIND.BACKDROP && node.sdf && node.sdf.shape === DRAWN;   // what is not said of its filter is in what the phone drew
  if (st.t < node.fadeUntil && !said) { st.list.next = Math.min(st.list.next, node.fadeUntil); return 'animation'; }
  if (node.old && st.cutOld) return 'contents from before';   // the screen rests: the device's picture is the truth
  const whole = (node.unsupported || []).find(u => !PART_CUTS.has(u) && !(said && GLASS_LOOKS.has(u)) && !saidAfterAll(st, node, u));
  if (whole !== undefined) return `host ${whole}`;
  if (node.kind === KIND.BACKDROP) { const why = backdropReason(st, node, v, ctx); if (why) return why; }
  else { const fx = filterFx(v.filters); if (typeof fx === 'string') return fx; if (fx.pair && blendOf(node)) return 'filter opacityPair'; }
  if (node.kind === KIND.PORTAL) { const why = portalReason(st, node, ctx, W); if (why) return why; }
  if (node.backgroundFilters && node.backgroundFilters.length) return `backgroundFilter ${node.backgroundFilters[0].type}`;
  for (const f of node.compositingFilter || []) if (f.type !== 'normalBlendMode' && !Object.hasOwn(BLENDS, f.type) && !hole(node)) return `compositingFilter ${f.type}`;
  if (node.kind === KIND.SHAPE && (Math.abs(W[3]) > 1e-9 || Math.abs(W[7]) > 1e-9)) return 'shape in 3D';
  if (node.kind === KIND.GRADIENT && node.gradient && node.gradient.type !== GRADIENT_TYPE.AXIAL &&
    node.gradient.type !== GRADIENT_TYPE.RADIAL && node.gradient.type !== GRADIENT_TYPE.CONIC) return 'gradient type';
  return null;
}

// ---- glass B part 2b (page only): layer filters, backdrops, destIn/sourceIn, portals -------------------------------------

// local -> parent sublayer space: T(position, z) * transform * T(-(anchor * size) - bounds.origin)
function localMatrix(v) {
  const [bx, by, bw, bh] = v.bounds;
  const L = mat4mul(T4(v.position[0], v.position[1], v.zPosition), v.transform || IDENT4);
  return mat4mul(L, T4(-(v.anchor[0] * bw) - bx, -(v.anchor[1] * bh) - by));
}
// what the node's sublayers are drawn under: about its anchor, with the sublayer transform, flattened unless this is a
// transform layer
function kidMatrix(node, v, W) {
  const [bx, by, bw, bh] = v.bounds;
  let K = W;
  if (v.sublayerTransform) {
    const ax = bx + v.anchor[0] * bw, ay = by + v.anchor[1] * bh;
    K = mat4mul(mat4mul(mat4mul(K, T4(ax, ay)), v.sublayerTransform), T4(-ax, -ay));
  }
  if (node.flags & FLAG.GEOMETRY_FLIPPED) K = mat4mul(mat4mul(K, T4(0, by * 2 + bh)), S4(1, -1));
  if (node.kind !== KIND.TRANSFORM_3D) K = mat4mul(K, FLATTEN);
  return K;
}

// A layer's filters the drawer applies itself, as {steps, vibrant}; else why not (a string). steps run in list order on the
// layer's own pixels (its subtree drawn offscreen): {blur: radius} a Gaussian of that sigma in layer units (Core Animation's
// gaussianBlur inputRadius, as CIGaussianBlur's radius is its sigma: INFERRED, not fitted), {matrix: 20 numbers} a colour
// matrix on straight colour, clamped. vibrant: vibrantColorMatrix, the matrix applied to what lies below the layer and mixed
// in by the layer's own alpha (sw_vibrant.h, MEASURED from QuartzCore: CA's function 0x34 on the destination, and 0x33 on
// the backdrop captured in place, which here are the same pixels), drawn only as the layer's one filter. A blur of radius 0
// does nothing; a blur with no radius takes Core Animation's default, which is not known here: cut.
// colorSaturate as a colour matrix: each channel s x itself + (1 - s) x the luma, with Rec. 709's weights (the W3C
// saturate()'s). INFERRED for CA's colorSaturate; the census holds it to the device's pixels (Ice Cubes' header and sheet
// backdrops, amount 1.8).
export const SATURATE_LUMA = Object.freeze([0.2126, 0.7152, 0.0722]);
export function saturateMatrix(s) {
  const [r, g, b] = SATURATE_LUMA, k = 1 - s;
  return [r * k + s, g * k, b * k, 0, 0,
    r * k, g * k + s, b * k, 0, 0,
    r * k, g * k, b * k + s, 0, 0,
    0, 0, 0, 1, 0];
}
const PAIR_GONE = 0.998;   // READ in 23F77, render_opacity_pair_filter: from there on nothing is drawn
// luminanceCurveMap is not drawn: its formula is known (a grey through a Bezier of four values, READ in QuartzCore's shader), but what the phone makes of Ice Cubes' badge with it
// changes from picture to picture over the same photo by up to 20 levels (MEASURED 12-25)
export function filterFx(filters) {
  const list = filters || [], steps = [];
  let vibrant = null, pair = 0;   // pair: opacityPair's amount, out = c (1 - a) / (1 - a x alpha) (READ, function 0x55): over the same thing drawn at that opacity below, the two together are the thing itself
  for (const f0 of list) {
    const f = boundedFilter(f0);
    if (f.type === 'gaussianBlur') {
      if (f.params.inputRadius === undefined) return 'filter gaussianBlur';
      if (f.params.inputRadius > 0) steps.push({ blur: f.params.inputRadius });
    } else if (f.type === 'colorMatrix') steps.push({ matrix: f.params.inputColorMatrix });
    else if (f.type === 'colorSaturate') {
      if (f.params.inputAmount === undefined) return 'filter colorSaturate';   // CA's default amount: not known here
      if (f.params.inputAmount !== 1) steps.push({ matrix: saturateMatrix(f.params.inputAmount) });
    }
    else if (f.type === 'colorBrightness' && f.params.inputAmount !== undefined) { const b = f.params.inputAmount; if (b) steps.push({ matrix: [1, 0, 0, 0, b, 0, 1, 0, 0, b, 0, 0, 1, 0, b, 0, 0, 0, 1, 0] }); }
    else if (f.type === 'vibrantColorMatrix' && list.length === 1) vibrant = f.params.inputColorMatrix;
    else if (f.type === 'opacityPair' && f.params.inputAmount > PAIR_GONE) return { steps, vibrant: null, none: true };
    else if (f.type === 'opacityPair' && list.length === 1 && f.params.inputAmount !== undefined) pair = Math.max(0, f.params.inputAmount);
    else if (f.type === 'multiplyColor' && floats(f.params.inputColor, 5) && f.params.inputColor[3] > 0) {   // premultiplied, as every colour of a filter
      const [r, g, b, a] = f.params.inputColor; steps.push({ matrix: [r / a, 0, 0, 0, 0, 0, g / a, 0, 0, 0, 0, 0, b / a, 0, 0, 0, 0, 0, a, 0] });
    }
    else if (f.type === 'displacementMap' && f.params.inputAmount === 0) continue;
    else return `filter ${f.type}`;
  }
  return pair ? { steps, vibrant, pair } : { steps, vibrant };
}

// compositing filters drawn as a blend onto what the parent's group holds below the layer
// plusD (Core Animation's plus-darker, kCGBlendModePlusDarker: R = max(0, 1 - ((1 - D) + (1 - S))) on opaque colours) has no
// CanvasKit mode: the drawer runs it as a blender of its own (draw.js PLUS_DARKER)
export const BLENDS = Object.freeze({ destIn: 'DstIn', sourceIn: 'SrcIn', plusD: 'PlusDarker' });
function blendOf(node) {
  for (const f of node.compositingFilter || []) if (Object.hasOwn(BLENDS, f.type)) return f.type;
  return null;
}
// whether a sublayer (or the context a host link shows) blends: the node is then drawn as its own group. A hidden one does not: the glass
// button's label has a hidden destIn beside it, and as a group of its own the label's vibrant matrix saw nothing below it (the back arrow
// of ParityLab and Settings was not there)
function kidsBlend(st, node) {
  for (const id of node.kids) { const k = st.scene.nodes.get(id); if (k && k !== node && blendOf(k) && !present(k, st.t).hidden) return true; }
  if (node.kind === KIND.HOST_LINK && node.hostContext) {
    const r = st.scene.nodes.get(st.scene.contexts.get(node.hostContext));
    if (r && blendOf(r)) return true;
  }
  return false;
}

// A plain opaque box that takes away what its siblings before it drew (destOut): under the pill of iOS 26's tab bar, where the pill shows the icon in its own colour.
// Core Animation draws the siblings into a group of their own and wipes the box there. Drawn here without the group, for the icons' vibrant matrix reads the glass below them:
// what lies wholly in the box is left out, what lies partly in it cannot be split and is cut
const hole = n => n.kind === KIND.LAYER && !!n.compositingFilter && n.compositingFilter.length === 1 && n.compositingFilter[0].type === 'destOut' && !!n.background && n.background.a >= 1 && n.opacity >= 1 && !n.anims.size && !n.kids.length && !n.contents && !n.shadow && !n.mask &&
  !(n.borderWidth > 0) && !some(n.filters) && !some(n.unsupported);
const HOLE_EDGE = 0.02;   // of a pixel
// whether a box on the screen reaches out of a rounded one at a corner (both upright, the box inside the other's rect)
function pastCorner(b, box, radii, k) {
  for (let i = 0; i < 4; i++) {   // tl, tr, br, bl
    const r = radii[i] * k, dx = i === 0 || i === 3 ? b[0] - box[0] : box[2] - b[2], dy = i < 2 ? b[1] - box[1] : box[3] - b[3];
    if (dx < r && dy < r && Math.hypot(r - dx, r - dy) > r + HOLE_EDGE) return true;
  }
  return false;
}
function itemBox(st, it, dclip) {
  if (it.box) return it.box;
  const f = it.inst, [x, y, w, h] = f.slice(I.RECT, I.RECT + 4);
  const b = deviceBox(Array.from(f.slice(I.H, I.H + 9)), x, y, w, h);
  return b && intersect(b, Array.from(f.slice(I.DCLIP, I.DCLIP + 4)));
}
function punch(st, ctx, v, H, radii) {
  const box = deviceBox(H, ...v.bounds), from = ctx.from || 0;
  if (!box || H[1] || H[3] || H[6] || H[7]) return false;
  const seen = intersect(box, ctx.dclip), out = ctx.out;
  if (empty(seen)) return true;
  if (spend(st, COST.LIST * (out.length - from))) return true;
  const gone = new Set();
  for (let i = from; i < out.length; i++) {
    const b = itemBox(st, out[i], ctx.dclip);
    if (!b) return false;
    if (empty(b) || empty(intersect(b, box))) continue;
    if (!(b[0] >= box[0] - HOLE_EDGE && b[1] >= box[1] - HOLE_EDGE && b[2] <= box[2] + HOLE_EDGE && b[3] <= box[3] + HOLE_EDGE) || pastCorner(b, box, radii, Math.abs(H[0] / H[8]))) return false;
    gone.add(i);
  }
  if (gone.size) { const left = out.slice(from).filter((_, i) => !gone.has(i + from)); out.length = from; for (const q of left) out.push(q); }
  st.list.note('hole');
  return true;
}

// a group's fx with its blur sigmas in device pixels at the layer's scale, capped like a shadow's
function deviceFx(fx, H) {
  const det = Math.abs(H[0] * H[4] - H[1] * H[3]) / (H[8] * H[8]), scale = Number.isFinite(det) ? Math.sqrt(det) : 0;
  const steps = fx.steps.map(s => (s.blur !== undefined ? { blur: Math.min(SHADOW_SIGMA_PX_MAX, s.blur * scale) } : s));
  return { steps, vibrant: fx.vibrant, blend: fx.blend ? BLENDS[fx.blend] : null, ...(fx.pair ? { pair: fx.pair } : {}) };
}

// A backdrop (kind 6) samples what lies below it in its rounded rect, its own filters applied to the sample (filterFx's
// steps; a vibrant matrix there is not drawn). captureOnly draws nothing. The sample's scale blurs it as a box reduction and
// a linear enlargement do: BACKDROP_SCALE_SIGMA x (1/scale - 1) device pixels (INFERRED, not fitted). Backdrops with one
// group name share one sample on the device. A captureOnly backdrop takes it where it is painted (a capture item); a later
// backdrop of its group draws that sample, not what is below itself. The iOS 26 scroll edge is that pair: the capture sits
// under the scrolled content, so the visible backdrop shows the plain background through the fade (MEASURED Wikipedia
// 12-19: the device is the page's pixels under white at 0.82 = 0.851 x the mask, stdev 0.01 per row). A group whose
// capture is not before it in paint order samples what is below it, as the first of a group does on the device (INFERRED).
export const BACKDROP_FLAG = Object.freeze({ CAPTURE_ONLY: 1, OFF: 2 });
export const BACKDROP_SCALE_SIGMA = 0.5;
// A backdrop in a portal that does not allow backdrop groups (allowsBackdropGroups): whether it may take the group's sample is not known. One without a group takes what lies
// below it there as anywhere (MEASURED by pixels, Ice Cubes' page in its zoom)
const inPortal = (node, ctx) => !!ctx.portal && !(ctx.portal.flags & PORTAL.BACKDROP_GROUPS) && node.backdrop.group !== '';
function backdropReason(st, node, v, ctx) {
  if (!node.backdrop) return 'kind 6';
  if (!(node.backdrop.scale > 0)) return 'backdrop placeholder';   // scale 0: the tap's marker for one it does not ship
  if (isGlass(node)) return glassReason(st, node, ctx);
  if (edgeSaid(node) === 'word') return 'backdrop word';
  if (edgeSaid(node)) return inPortal(node, ctx) ? 'backdrop in portal' : null;
  if (node.backdrop.flags & BACKDROP_FLAG.OFF) return null;
  const fx = filterFx(v.filters);
  if (typeof fx === 'string') return `backdrop ${fx}`;
  if (fx.vibrant) return 'backdrop filter vibrantColorMatrix';
  if (inPortal(node, ctx)) return 'backdrop in portal';
  return null;
}
function drawBackdrop(st, ctx, node, v, H, Hinv, rad, smooth, W) {
  const b = boundedBackdrop(node.backdrop);
  if (b.flags & BACKDROP_FLAG.CAPTURE_ONLY) { captureBackdrop(st, ctx, b, v, H); return; }
  if (isGlass(node)) { drawGlass(st, ctx, node, v, H, Hinv, rad, smooth, W); return; }
  const edge = edgeSaid(node);
  if (edge && !edge.sigma) return;   // the phone left it plain
  if (node.backdrop.flags & BACKDROP_FLAG.OFF) return;   // it takes nothing of what lies below: its own colour is all there is
  const fx = edge ? { steps: [] } : filterFx(v.filters);
  if (typeof fx === 'string') return;   // cutReason cut it
  const own = deviceFx(fx, H).steps;
  const scaleSigma = b.scale < 1 && !edge ? Math.min(SHADOW_SIGMA_PX_MAX, BACKDROP_SCALE_SIGMA * (1 / b.scale - 1)) : 0;
  const steps = scaleSigma > 0 ? [{ blur: scaleSigma }, ...own] : own;
  let box = deviceBox(H, ...v.bounds) || ctx.dclip;
  box = intersect(box, ctx.dclip);
  box = [Math.floor(box[0]), Math.floor(box[1]), Math.ceil(box[2]), Math.ceil(box[3])];   // whole pixels: the drawer may snap them
  if (empty(box)) { st.list.stats.culled++; return; }
  // its group's sample, when the group's capture came before it and holds its whole box
  const cap = b.group ? st.captures.get(b.group) : null;
  const group = cap && cap[0] <= box[0] && cap[1] <= box[1] && cap[2] >= box[2] && cap[3] >= box[3] ? b.group : null;
  if (!steps.length && !group && !edge) return;   // the sample unchanged is what is there already
  // the snapshot of what is below (the drawer's snap; none for a group's shared sample), each step, and the draw
  if (spend(st, COST.GROUP + area(box) * COST.LAYER_PIXEL * ((edge ? 4 : steps.length) + (group ? 1 : 2)) + COST.CLIP * ctx.clips.length)) return;
  const inst = instance(ctx, H, Hinv, v.bounds, rad, smooth, FILL.BACKDROP, ctx.alpha, {});
  if (!finite(inst)) { st.list.stats.nonfinite++; giveUp(st, 'a number that is none'); return; }
  const soft = edge ? { y: edge.y * st.scale, h: edge.h * st.scale, sigma: Math.min(SHADOW_SIGMA_PX_MAX, edge.sigma * st.scale), grid: Math.min(1, b.scale) } : null;
  ctx.out.push({ t: 'backdrop', inst, box, steps, soft, inGroup: !!ctx.group, group, node: st.node, since: st.since });
  st.list.stats.backdrops = (st.list.stats.backdrops || 0) + 1;
  grow(ctx, box);
}

// ---- glass (lane C): a backdrop whose one filter is glassBackground draws the device's own glass model (glass.js) -------
// The device does not draw Apple's glass: DisplayHost's glass_ca.c replaces the glassBackground filter with our CPU model
// (glass_cpu.c fg_render), so the page draws the same model over the same inputs. Its inputs: the filter's (the material),
// the backdrop's rect (the capture), and the shapes: the backdrop's SDF layers (kind 8) and their SDF elements (kind 9), each
// element where its match animation's source is (glass_hint.m reads match-bounds' sourceLayer: the element's own geometry is
// zero) or, with none, where it is itself. Anything it cannot place cuts the whole glass (never a shape at 0,0).
export const GLASS_FILTER = 'glassBackground';
// the material's inputs, as glass_hint.m's "P" line names them (glass_ca.c fg_mat)
export const GLASS_PARAMS = Object.freeze({ blur: 'inputBlurRadius', black: 'inputFaceColorMatrixBlack', white: 'inputFaceColorMatrixWhite',
  sat: 'inputFaceColorMatrixSaturation', fill: 'inputFaceColorMatrixFillColor', refr: 'inputRefractionOpacity',
  inAmt: 'inputInnerRefractionAmount', inH: 'inputInnerRefractionHeight', shadow: 'inputSDRShadowOpacity',
  shadowR: 'inputShadowRadius', tone: 'inputSDRHoldingToneWhite', clamp: 'inputClamp' });
const GLASS_DEPTH = 8;   // glass_hint gh_elements: elements at most this deep under the backdrop
// at most this many glasses are drawn in one compose; the rest are cut ('glass cap'). Each makes up to 18 offscreen surfaces
// (the grid, the mean chain, the blur's levels: glass.js GlassPainter) that the budget's 4 group passes do not price; a
// cap bounds them (18 x GLASS_PER_FRAME) where charging each surface would need compose to repeat the painter's plan.
// Twice the most an app drew (MEASURED glasses per compose: Ice Cubes 5, Settings 3, Bluesky 1, Wikipedia 1)
export const GLASS_PER_FRAME = 10;
const GLASS_NODES = 64;   // the nodes one glass walks (its SDF layers and elements), and those its material layer's check walks
const GLASS_OFFSCREEN_PT = 64;   // gh_elements: an element further than this off the screen is parked, not drawn
// The device matches a capture to the app's hints by where the app's own (model) layers are (glass_ca.c: shapes within 4 pt of
// the capture, flat glass within 16), and an unmatched capture stays the untouched backdrop. While an animation carries the
// backdrop (MEASURED Bluesky: the keyboard's 250 ms slide in, every frame without its glass on the device), the capture is
// where the animation has it and no hint is there. So a glass whose backdrop is more than GLASS_MOVED_PT from where its model
// values put it is cut ('glass moving'): the frame has what the device drew. 3, not glass_ca's 4: on that slide the device
// drew the glass 2.7 pt out and not 3.8 pt out (MEASURED, one transition; INFERRED: its frame shows a render a little older
// than the frame's time).
export const GLASS_MOVED_PT = 3;
// The same when commits carry it and no animation (a sheet that closes): the device shows what is behind it, sharp, and no glass (MEASURED
// 12-22, ParityLab's sheet, both recordings). So a glass is cut for this long after a commit moved it or a layer it sits in.
export const GLASS_SETTLE_S = 0.05;
const isGlass = node => !!node.filters && node.filters.some(f => f.type === GLASS_FILTER);
const num = x => (typeof x === 'number' && Number.isFinite(x) ? x : null);

// The device says what it drew of a glass (kit after 0.3.0, runtime/arm-genuine-ca/scene_glass.h): the sdf group of the backdrop's node, with the shape name
// "drawn". Its glass takes shapes and material from the app's words, ten times a second, so while a sheet or a page moves it is off its layer by some points or
// not there at all; no layer says so. With the word the page draws just that, until the next one: null: not said; {none}: the backdrop left as it is; a string:
// said, and not to be drawn from it. FLS1 values from /frames, which the guest may write: every number is checked.
const GLASS_LOOKS = new Set(['anim-keypath', 'anim-value', 'filters', '+anim-keypath', '+anim-value', '+filters', 'backdrop', '+backdrop']);   // what the feed leaves unsaid of a glass's inputs
const SAID_PT = 1e4;   // no place on a screen is further out
const floats = (x, n) => Array.isArray(x) && x.length === n && x.every(Number.isFinite);
export function glassSaid(node, t, k) {
  if (!node.sdf || node.sdf.shape !== DRAWN) return null;
  const p = node.sdf.params || {}, n = num(p.n);
  if (n === null || !(n >= 0 && n <= GLASS_MAX_SHAPES) || n % 1) return 'glass word';
  if (!n) return { none: true };
  const odd = num(p.odd) ?? 0;
  if (odd & 3 && !(odd & 1 && n === 1)) return odd & 1 ? 'glass shape grid' : 'glass material';
  const shapes = [];
  for (let i = 0; i < n; i++) {
    const s = p[`s${i}`];
    if (!floats(s, 9) || s.some(x => Math.abs(x) > SAID_PT) || s[2] < 0 || s[3] < 0) return 'glass word';
    shapes.push({ x: s[0] * k, y: s[1] * k, w: s[2] * k, h: s[3] * k, radii: s.slice(4, 8).map(x => x * k), cont: s[8] > 0 });
  }
  const m = p.m, l = p.l, c = p.c;
  if (!floats(m, 18) || m.some(x => Math.abs(x) > SAID_PT) || !(m[4] > m[3]) || !floats(l, 4) || !(l[0] >= 0 && l[0] <= 1 && l[1] >= 0 && l[1] <= 1) || c !== undefined && !floats(c, 4)) return 'glass word';
  const [hh, flat, smooth, black, white, sat, r, g, b, a, blur, refr, inAmt, inH, shadow, shadowR, tone, clamp] = m;
  let tint = null;
  if (p.t !== undefined) {
    if (!floats(p.t, 22)) return 'glass word';
    if (p.t[20] > 0) tint = { M: p.t.slice(0, 20), op: Math.min(1, p.t[20]), over: p.t[21] };
  }
  const d = Math.max(0, t - l[2] - l[3]) * GLASS_EASE, L = l[0] < l[1] ? Math.min(l[1], l[0] + d) : Math.max(l[1], l[0] - d);
  return { L, tint, far: !!(odd & 1), eases: L !== l[1], g: { shapes, hh, flat: flat > 0, smooth, mat: { black, white, sat, fill: [r, g, b, a], blur, refr, inAmt, inH, shadow, shadowR, tone, clamp },
    lights: null, M: null, cap: c ? c.map(x => x * k) : null } };
}
const GLASS_EASE = 1.8;   // glass_cpu.c fg_render: the brightness goes to its goal by 0.45 in 250 ms

// The same for the soft edge under iOS 26's bars (variableBlur, a filter the feed has no words for): the phone's own model blurs its rect by `sigma` at the top and not at
// all at the bottom (glass_cpu.c fg_vblur; glass.js EdgePainter). Null: not said; sigma 0: the phone left what is below as it is
function edgeSaid(node) {
  if (!node.sdf || node.sdf.shape !== DRAWN || isGlass(node)) return null;
  const v = (node.sdf.params || {}).v;
  if (v === undefined) return { sigma: 0 };
  return floats(v, 5) && v.every(x => Math.abs(x) <= SAID_PT) && v[3] > 0 && v[4] >= 0 && v[4] <= FILTER_RULES.blurRadius ? { y: v[1], h: v[3], sigma: v[4] } : 'word';
}

// What lies in a soft edge's layer says where it blurs (variableBlur's inputSourceSublayerName) and is not drawn itself. MEASURED by pixels, Settings' list: drawn, its shadow by a portal made
// the band under the bar 13 to 15 levels too dark while the edge came
const blurMask = node => node.kind === KIND.BACKDROP && !isGlass(node) && !!node.filters && node.filters.some(f => f.type === 'variableBlur' && f.params && 'inputSourceSublayerName' in f.params);

// the material from the filter's inputs, as glass_ca.c takes them (out-of-range shadow and lens inputs mean "not given"); a
// string says why it cannot be drawn
function glassMaterial(params) {
  const P = GLASS_PARAMS, n = k => num(params[P[k]]);
  const black = n('black'), white = n('white'), blur = n('blur');
  if (black === null || white === null || !(white > black)) return 'glass material';
  // a spring overshoots BlurRadius a little below 0 (MEASURED Settings: -0.02): the model's sigma is clamped to half a pixel
  // (glass_cpu.c fg_render; glassPlan here), so any radius within +-500 draws as the device does
  if (blur === null || blur < -500 || blur > 500) return 'glass blur';
  // the render tree's colour: r, g, b premultiplied by a, a, then 0 (MEASURED lab 7: the keyboard's 0.91, 0.93, 0.98 at 0.3
  // arrives as 0.273, 0.279, 0.294, 0.3, 0); the model takes it straight (glass_hint's KVC value), so it is divided back
  // no fill set: glass_ca's hint material holds zeros (memset, glass_ca.c); MEASURED Settings: 25 filters without one
  const f5 = params[P.fill] === undefined ? [0, 0, 0, 0, 0] : params[P.fill];
  if (!f5 || f5.length !== 5 || f5[4] !== 0 || ![...f5].every(Number.isFinite)) return 'glass fill';
  const fa = f5[3], rgb = [0, 1, 2].map(i => (fa > 0 ? f5[i] / fa : 0));
  if (!(fa >= 0 && fa <= 1) || !rgb.every(x => x >= -1e-4 && x <= 1 + 1e-4)) return 'glass fill';
  const fill = [...rgb.map(x => Math.min(1, Math.max(0, x))), fa];
  const sat = n('sat'), refr = n('refr') ?? 0, inAmt = n('inAmt') ?? 0, inH = n('inH') ?? 0;
  const shadow = n('shadow') ?? 0, shadowR = n('shadowR') ?? 0;
  const lens = inH > 0 && inH < 200 && Math.abs(inAmt) < 400;
  return { black, white, blur, fill: [...fill], sat: sat > 0 ? sat : 1, refr, inAmt: lens ? inAmt : 0, inH: lens ? inH : 0,
    shadow: shadow > 0 && shadow < 1 ? shadow : 0, shadowR: shadowR > 0 && shadowR < 200 ? shadowR : 0,
    tone: n('tone') ?? 0, clamp: n('clamp') ?? 0, H: inH * 4 };
}

// one element's device rect and radii (device pixels), from its match source when it has one; null: off the screen
// (parked); a string: why not
function glassElement(st, el, W, t) {
  let src = el, Wsrc = W;
  if (el.matchSources.size || el.matched.size) {
    let m = null;
    for (const [key, ms] of el.matchSources) if (key === 'match-bounds' || (ms.keyPaths && ms.keyPaths.includes('bounds'))) { m = ms; break; }
    if (!m) return 'glass element match';
    src = st.scene.nodes.get(m.source);
    if (!src || src.ctx !== m.sourceCtx || src === el) return 'glass element source';
    const M = sourcePlace(st, src, t);
    if (!M) return 'glass element source place';
    // a shape a commit has just made or moved: the phone's glass is not there for that picture (MEASURED by pixels, ParityLab's back button as a page comes and goes:
    // its words alone, no shadow). Where the phone says its glass this is not asked
    const since = Math.max(src.movedAt, src.madeAt ?? -Infinity);
    if (t - since < GLASS_SETTLE_S) { st.list.next = Math.min(st.list.next, since + GLASS_SETTLE_S); return 'glass moving'; }
    const vs = present(src, t);
    if (vs.hidden) return null;
    Wsrc = mat4mul(M, localMatrix(vs));
  }
  const v = present(src, t);
  if (v.hidden) return null;
  const H = homography(Wsrc);
  if (!isAxisAligned(H)) return 'glass element transform';
  const [bx, by, bw, bh] = v.bounds;
  if (!(bw > 0.5 && bh > 0.5)) return null;   // gh_elements: a shape of no size is not one
  const a = apply3(H, bx, by), b = apply3(H, bx + bw, by + bh);
  const k = st.scale, off = GLASS_OFFSCREEN_PT * k, scr = st.size;
  if (b[0] < -off || b[1] < -off || a[0] > scr[0] + off || a[1] > scr[1] + off) return null;
  const sx = H[0] / H[8], r = cornerRadii(src, v, bw, bh);   // tl, tr, br, bl
  return { x: a[0], y: a[1], w: b[0] - a[0], h: b[1] - a[1], radii: [r[0], r[1], r[3], r[2]].map(x => x * sx), cont: !!src.cornerCurve };
}

// the glass's inputs (glass.js glassPlan's g) and the SDF layers it draws as its shapes; a string says why not
function glassInputs(st, node, v, W) {
  const fs = node.filters;
  if (fs.length !== 1) return 'glass filters';
  const mat = glassMaterial(fs[0].params || {});
  if (typeof mat === 'string') return mat;
  const t = st.t, shapes = [], used = [];
  let smooth = 0, budget = GLASS_NODES;
  // each node walked is charged with its kid list before anything of it is computed (a fanned-out tree shared
  // by many glasses, its ids repeated, was once walked uncharged); its matrix is built only once the walk has room for it
  const walk = (n, K, depth, inSdf) => {
    if (typeof budget === 'string') return;
    if (--budget < 0) { budget = 'glass tree'; return; }
    if (spend(st, COST.NODE + COST.LIST * n.kids.length)) { budget = 'glass tree'; return; }
    const vn = present(n, t);
    if (vn.hidden) return;
    const Wn = mat4mul(K, localMatrix(vn));
    if (n.kind === KIND.SDF_ELEMENT) {
      const e = glassElement(st, n, Wn, t);
      if (typeof e === 'string') { budget = e; return; }
      if (e) { if (shapes.length >= GLASS_MAX_SHAPES) { budget = 'glass shapes'; return; } shapes.push(e); }
      return;
    }
    if (n.kind === KIND.SDF) {
      const sm = n.sdf && n.sdf.params ? num(n.sdf.params.smoothness) : null;
      if (sm !== null && sm > smooth) smooth = sm;
    } else if (inSdf && n.kind !== KIND.LAYER) { budget = `glass kind ${n.kind}`; return; }
    if (depth >= GLASS_DEPTH) return;
    const Kn = kidMatrix(n, vn, Wn);
    for (const id of n.kids) {
      if (typeof budget === 'string') return;
      const kid = st.scene.nodes.get(id);
      if (kid && kid !== n) walk(kid, Kn, depth + 1, inSdf || n.kind === KIND.SDF);
    }
  };
  const K = kidMatrix(node, v, W);   // the backdrop's own kid list was charged when drawNodeBody reached it
  for (const id of node.kids) {
    if (typeof budget === 'string') break;
    const kid = st.scene.nodes.get(id);
    if (!kid || kid === node) continue;
    if (kid.kind !== KIND.SDF) return 'glass backdrop kid';   // the backdrop holds only its SDF layers ("@0")
    used.push(kid.id);
    walk(kid, K, 1, true);
  }
  if (typeof budget === 'string') return budget;
  if (!shapes.length) return 'glass no shapes';
  const k = st.scale;
  // flat glass (no InnerRefractionHeight: H < 4) has no lens; its h is the shapes' short side (glass_ca.c glass-4)
  const flat = mat.H * k < 4 * k;
  const hh = flat ? Math.min(...shapes.map(sh => Math.min(sh.w, sh.h))) / k : mat.H;
  const H = homography(W), bb = deviceBox(H, ...v.bounds);
  const cap = bb ? [bb[0], bb[1], bb[2] - bb[0], bb[3] - bb[1]] : null;
  return { g: { shapes, hh, flat, smooth, mat, lights: null, M: null, cap, clip: [0, 0, st.size[0], st.size[1]] }, used };
}

// The glass's material layer: an SDF sibling after the backdrop that carries one vibrantColorMatrix and draws nothing of its
// own (SDF layers, empty layers and portals of the glass's shapes). glass_hint gh_tint: a plain matrix is UIKit's per-
// appearance material, which the model leaves out (pm_mk 0) and CA's software renderer never draws: drawn as nothing. A
// backdrop-aware one is the tint, drawn over the glass inside its shapes (fg_tint_over), at its opacity times the matrix's
// alpha term. null: no such sibling; a string: one that is not this shape (it is drawn, or cut, on its own).
const VIBRANT = 'vibrantColorMatrix';
function glassSibling(st, node, sibs, used, said = false) {
  const at = sibs.indexOf(node);
  if (at < 0) return null;
  const inGlass = new Set();
  // the glass's own nodes, at most GLASS_NODES + 1, each charged with its kid list before it is scanned
  const mark = (id, d) => {
    if (d > GLASS_DEPTH || inGlass.size > GLASS_NODES || inGlass.has(id)) return;
    inGlass.add(id);
    const n = st.scene.nodes.get(id);
    if (!n || spend(st, COST.NODE + COST.LIST * n.kids.length)) return;
    for (const k of n.kids) { if (st.over || inGlass.size > GLASS_NODES) return; mark(k, d + 1); }
  };
  for (const id of used) mark(id, 0);
  if (st.over) return 'budget';
  for (const s of sibs.slice(at + 1)) {
    if (s.kind !== KIND.SDF || !s.filters || !s.filters.some(f => f.type === VIBRANT)) continue;
    if (s.filters.length !== 1) return 'filters';
    // something it draws itself: contents, a shadow, a fill or a border, a match it follows, what the host could not ship
    const own = n => { const v = present(n, st.t);
      return !!(n.contents || n.shadow || (n.unsupported || []).some(u => !(said && GLASS_LOOKS.has(u))) || n.matched && n.matched.size ||
        v.background && v.background.a > 0 || v.borderWidth > 0); };
    if (own(s)) return 'own';
    let budget = GLASS_NODES;
    const quiet = n => {
      if (--budget < 0 || spend(st, COST.NODE + COST.LIST * n.kids.length)) return false;
      if (own(n) || (n.filters || []).length) return false;
      if (n.kind === KIND.PORTAL) return !!(n.portal && inGlass.has(n.portal.source)) && !n.kids.length;
      if (n.kind !== KIND.LAYER && n.kind !== KIND.SDF && n.kind !== KIND.SDF_ELEMENT) return false;
      return n.kids.every(id => { const k = st.scene.nodes.get(id); return !k || k === n || quiet(k); });
    };
    if (!s.kids.every(id => { const k = st.scene.nodes.get(id); return !k || k === s || quiet(k); })) return 'content';
    const vs = present(s, st.t);
    if (said || vs.hidden || vs.opacity <= 0.001) return { id: s.id, tint: null };   // drawn as nothing on the device too
    const p = s.filters[0].params || {}, M = p.inputColorMatrix;
    if (!M || M.length !== 20 || ![...M].every(Number.isFinite)) return 'matrix';
    if (!num(p.inputBackdropAware)) return { id: s.id, tint: null };   // the plain material: nothing drawn
    const op = vs.opacity * M[18];
    return { id: s.id, tint: op > 0 ? { M: [...M], op: Math.min(1, op) } : null };
  }
  return null;
}

// The matter of a glass (an SDF layer with a vibrant matrix) that stands apart from the glass, in a group before it (UIKit's glass containers): where the phone says what it
// drew of each glass, its tint is in that, and the layer itself is nothing (scene.says)
function glassMatter(st, node) {
  if (node.kind !== KIND.SDF || !node.filters || node.filters.length !== 1 || node.filters[0].type !== VIBRANT || node.contents || node.shadow || node.borderWidth > 0 || node.background && node.background.a > 0) return false;
  let left = GLASS_NODES;
  const quiet = id => {
    const n = st.scene.nodes.get(id);
    if (!n) return true;
    if (--left < 0 || spend(st, COST.NODE + COST.LIST * n.kids.length) || n.contents || n.shadow || n.borderWidth > 0 || n.background && n.background.a > 0 || (n.filters || []).length) return false;
    if (n.kind !== KIND.LAYER && n.kind !== KIND.SDF && n.kind !== KIND.SDF_ELEMENT) return false;
    return n.kids.every(k => k === id || quiet(k));
  };
  return node.kids.every(quiet);
}
// An SDF layer without filters that belongs to no glass: the shapes of a lens or a highlight, for a filter to read. The phone draws nothing of it. Nor of the lens of
// a tab bar's pill and the light along its bar (glassDisplacement, keyFillHighlight), whatever lies in them: MEASURED by pixels, Wikipedia's bar at rest and under its dim
const NO_PICTURE = new Set(['output', 'glassDisplacement', 'keyFillHighlight']);
function bareSdf(st, node) {
  return node.kind === KIND.SDF && !!node.sdf && NO_PICTURE.has(node.sdf.shape) && !node.contents && !node.shadow && !(node.borderWidth > 0) && !(node.background && node.background.a > 0) && !some(node.unsupported);
}
// Where a layer that follows another stands (CAMatchMoveAnimation by all four corners, x, y, scale and turn): on its source, wherever that is drawn. Null: not known here.
// Only between layers of one size: what Core Animation does with others has not been looked at
const SAME_SIZE = 0.01;
function matchedPlace(st, node, v, ctx) {
  if (node.matched.size !== 1 || node.matchSources.size !== 1 || ctx.portal) return null;
  const [m] = node.matchSources.values();
  if (!m.whole) return null;
  const src = st.scene.nodes.get(m.source);
  if (!src || src === node || src.ctx !== m.sourceCtx || src.matched.size) return null;
  const vs = present(src, st.t), b = v.bounds, s = vs.bounds;
  if (vs.hidden || Math.abs(b[2] - s[2]) > SAME_SIZE || Math.abs(b[3] - s[3]) > SAME_SIZE) return null;
  const M = sourcePlace(st, src, st.t);
  return M && mat4mul(mat4mul(M, localMatrix(vs)), T4(s[0] - b[0], s[1] - b[1]));
}
// What stands in a glass that comes or goes (a search field's words) is shown by a portal with the lens glassForeground: this phone draws nothing of it (MEASURED by pixels, Settings: the
// field's glass stands empty for half a second. A fault of the phone's, not of the page: where it is mended, this goes)
const LENS = 'glassForeground';
function glassReason(st, node, ctx) {
  if (inPortal(node, ctx)) {
    const said = glassSaid(node, st.t, st.scale);
    if (!said || !said.none) return 'backdrop in portal';   // the phone drew nothing of it: nothing to take
  }
  return null;   // the inputs are read where it is drawn (drawGlass), which cuts it with its reason when they fail
}
// whose child each layer is (the root of a host link's context: the link)
function parents(st) {
  if (!st.up) {
    st.up = new Map();
    if (spend(st, COST.LIST * st.scene.nodes.size)) return st.up;
    for (const n of st.scene.nodes.values()) {
      for (const k of n.kids) if (!st.up.has(k)) st.up.set(k, n.id);
      if (n.kind === KIND.HOST_LINK && n.hostContext) {
        const r = st.scene.contexts.get(n.hostContext);
        if (r !== undefined && !st.up.has(r)) st.up.set(r, n.id);
      }
    }
  }
  return st.up;
}

// how far (points) the backdrop's corners are from where its model values (no animation) put them; 0 when no ancestor up to
// the scene's root, through host links, animates. The walk starts under the highest animated ancestor's own placement
// (st.placed: the matrix its parent drew it under, which no animation below changes); a chain this walk did not place
// (inside a portal's source) counts as not moved.
function glassMoved(st, node, v, W) {
  parents(st);
  const chain = [];   // the ancestors, nearest first
  const settling = n => {   // moved, or only just told in full
    const at = n.unsupported ? Math.max(n.movedAt, n.saidAt) : n.movedAt;
    return st.t - at < GLASS_SETTLE_S && ((st.list.next = Math.min(st.list.next, at + GLASS_SETTLE_S)), true);
  };
  if (settling(node)) return Infinity;
  let top = -1;
  for (let id = st.up.get(node.id); id !== undefined && chain.length <= LIMITS.depth; id = st.up.get(id)) {
    const n = st.scene.nodes.get(id);
    if (!n) break;
    chain.push(n);
    if (settling(n)) return Infinity;
    if (n.anims.size) top = chain.length - 1;
  }
  if (top < 0 && !node.anims.size) return 0;
  const from = top < 0 ? node : chain[top];
  let M = st.placed.get(from.id);
  if (!M || spend(st, COST.NODE * (top + 2))) return 0;
  const still = n => {
    const s = present(n.anims.size ? { ...n, anims: new Map() } : n, 0);
    return st.shift && n.id === st.shift.id ? { ...s, bounds: [s.bounds[0] + st.shift.dx, s.bounds[1] + st.shift.dy, s.bounds[2], s.bounds[3]] } : s;
  };
  for (let i = top; i >= 0; i--) { const s = still(chain[i]); M = kidMatrix(chain[i], s, mat4mul(M, localMatrix(s))); }
  const s0 = still(node), W0 = mat4mul(M, localMatrix(s0));
  const H1 = homography(W), H0 = homography(W0);
  const [x, y, w, h] = v.bounds, [x0, y0, w0, h0] = s0.bounds;
  let d = 0;
  for (const [u, t] of [[0, 0], [1, 0], [0, 1], [1, 1]]) {
    const a = apply3(H1, x + u * w, y + t * h), b = apply3(H0, x0 + u * w0, y0 + t * h0);
    if (!(a[2] > 1e-6 && b[2] > 1e-6)) return Infinity;   // behind the eye: no place to match
    d = Math.max(d, Math.hypot(a[0] - b[0], a[1] - b[1]));
  }
  return d / st.scale;
}

// a glass that is cut takes its shadow with it: the device draws that outside the glass's rect. Inputs that spring a hair below 0 as a glass goes
// (radius -0.02, opacity -0.0001) still give the whole shade, until they are 0 or more (MEASURED 12-22, Settings' search field: 0.4 s of it)
function cutGlassShadow(st, ctx, node, v, H, Hinv) {
  const p = node.filters.find(f => f.type === GLASS_FILTER).params || {}, r = num(p.inputShadowRadius) ?? 0;
  if (!r || !num(p.inputSDRShadowOpacity)) return;
  st.list.note('part glass shadow');
  cutParts(st, ctx, H, Hinv, v.bounds, ['shadow']);
}

// Glass that lies against the screen's edges (the keyboard's): the device draws its rim there fainter than the model, and none at the
// bottom (MEASURED 12-22, up to 17 levels; why is not known). Its outer RIM points are the device's own.
const RIM = 4, RIM_CORNER = 26;   // and the squares its lower corners' curve runs through
function cutGlassRim(st, ctx, shapes) {
  const k = st.scale, [W, S] = st.size, ident = [1, 0, 0, 0, 1, 0, 0, 0, 1];
  for (const { x, y, w, h } of shapes) {
    if (y + h < S - k || x > k || x + w < W - k) continue;
    st.list.note('part glass rim');
    for (const r of [[x, y, RIM * k, h], [x + w - RIM * k, y, RIM * k, h], [x, y + h - RIM * k, w, RIM * k], [x, y + h - RIM_CORNER * k, RIM_CORNER * k, RIM_CORNER * k], [x + w - RIM_CORNER * k, y + h - RIM_CORNER * k, RIM_CORNER * k, RIM_CORNER * k]]) emit(st, { ...ctx, alpha: 1 }, ident, ident, r, [0, 0, 0, 0], -1, FILL.CUT, {});
  }
}

const glassBelow = node => { const p = node.filters.find(f => f.type === GLASS_FILTER).params || {}; return num(p.inputShadowRadius) < 0 || num(p.inputSDRShadowOpacity) < 0; };

// a glass whose device says what it drew: the shapes, the material and the brightness of that very picture
// the picture of distances that is the one shape of a glass (form 2's `+shape`: SwiftUI's popover with its arrow): the SDF element in it that holds one, whose
// 0 and 255 mean `zero` and `one` points from the edge, below 0 inside. Null: none, more than one, or it is not said
function shapeFar(st, node) {
  const found = [], look = [...node.kids];
  for (let i = 0; i < look.length && i < 64; i++) {
    const k = st.scene.nodes.get(look[i]);
    if (!k || k.kind !== KIND.SDF && k.kind !== KIND.SDF_ELEMENT && k.kind !== KIND.LAYER) continue;
    if (k.kind === KIND.SDF_ELEMENT && k.sdf && k.sdf.shape === 'contents') found.push(k); else look.push(...k.kids);
  }
  if (found.length !== 1) return null;
  const e = found[0], p = e.sdf.params || {}, zero = num(p.zero), one = num(p.one), c = e.contents;
  if (!c || c.type !== 'image' || zero === null || one === null || Math.abs(zero) > 1e3 || Math.abs(one) > 1e3 || !(e.bounds[2] > 0 && e.bounds[3] > 0) || (e.unsupported || []).some(u => u !== '+shape')) return null;
  return { image: c, zero, one, w: e.bounds[2], h: e.bounds[3] };
}
function drawSaidGlass(st, ctx, node, v, H, Hinv, rad, smooth, said) {
  const used = [];
  for (const id of node.kids) { const k = st.scene.nodes.get(id); if (k && k.kind === KIND.SDF) { used.push(id); st.glassUsed.add(id); } }
  const sib = glassSibling(st, node, ctx.sibs || [], used, true);
  if (sib && typeof sib !== 'string') st.glassUsed.add(sib.id);
  else if (sib) st.list.note(`glass sibling ${sib}`);
  if (said.none) { st.list.note('glass left plain'); return; }
  const g = { ...said.g, tint: said.tint, clip: [0, 0, st.size[0], st.size[1]] };
  paintGlass(st, ctx, node, v, H, Hinv, rad, smooth, g, said.L);
  if (said.eases) st.list.moving = true;
  if (said.tint && said.tint.over !== (1 << g.shapes.length) - 1) {   // the tint goes over some of the shapes only: the model here knows one tint for all
    st.list.note('part glass tint');
    const ident = [1, 0, 0, 0, 1, 0, 0, 0, 1];
    for (const s of g.shapes) emit(st, { ...ctx, alpha: 1 }, ident, ident, [s.x, s.y, s.w, s.h], [0, 0, 0, 0], -1, FILL.CUT, {});
  }
  cutGlassRim(st, ctx, g.shapes);
}
function drawGlass(st, ctx, node, v, H, Hinv, rad, smooth, W) {
  let said = (st.glassN || 0) >= GLASS_PER_FRAME ? null : glassSaid(node, st.t, st.scale);
  if (said && said.far && !(said.g.far = shapeFar(st, node))) said = 'glass shape grid';
  if (said && typeof said !== 'string') { drawSaidGlass(st, ctx, node, v, H, Hinv, rad, smooth, said); return; }
  const inp = said ? said : (st.glassN || 0) >= GLASS_PER_FRAME ? 'glass cap'
    : !(glassMoved(st, node, v, W) <= GLASS_MOVED_PT) ? 'glass moving' : glassBelow(node) ? 'glass inputs' : glassInputs(st, node, v, W);
  if (typeof inp === 'string') {
    // cut as cutReason cuts a node: its rect from the frame at full alpha, its SDF layers with it (not cut again)
    st.list.note(`cut ${inp}`); st.list.stats.cuts++;
    emit(st, { ...ctx, alpha: 1 }, H, Hinv, v.bounds, rad, smooth, FILL.CUT, {});
    cutGlassShadow(st, ctx, node, v, H, Hinv);
    for (const id of node.kids) { const k = st.scene.nodes.get(id); if (k && k.kind === KIND.SDF) st.glassUsed.add(id); }
    return;
  }
  const sib = glassSibling(st, node, ctx.sibs || [], inp.used);
  if (typeof sib === 'string') { st.list.note(`glass sibling ${sib}`); }
  else if (sib) inp.g.tint = sib.tint;
  for (const id of inp.used) st.glassUsed.add(id);
  if (sib && typeof sib !== 'string') st.glassUsed.add(sib.id);
  if (paintGlass(st, ctx, node, v, H, Hinv, rad, smooth, inp.g, null)) cutGlassRim(st, ctx, inp.g.shapes);
}
function paintGlass(st, ctx, node, v, H, Hinv, rad, smooth, g, L) {
  const plan = glassPlan(g, st.scale, L);
  if (!plan) return false;   // the model draws nothing here (fg_render's early return)
  let box = intersect(plan.shadowBox, ctx.dclip);
  box = [Math.floor(box[0]), Math.floor(box[1]), Math.ceil(box[2]), Math.ceil(box[3])];
  if (empty(box)) { st.list.stats.culled++; return false; }
  const r = plan.region, gpx = area(r) * plan.grid * plan.grid;
  // the box and region snapshots, the grid passes (and the mean's), the blur, the shader over the box
  if (spend(st, COST.GROUP * 4 + (2 * area(box) + area(r) + gpx * 4) * COST.LAYER_PIXEL + COST.CLIP * ctx.clips.length)) return false;
  const inst = instance(ctx, H, Hinv, v.bounds, rad, smooth, FILL.BACKDROP, ctx.alpha, {});
  if (!finite(inst) || !plan.uniforms.every(Number.isFinite)) { st.list.stats.nonfinite++; giveUp(st, 'a number that is none'); return false; }
  if (g.far) st.list.images.set(g.far.image.hash, g.far.image);
  ctx.out.push({ t: 'glass', inst, box, plan, node: st.node, since: st.since });
  st.glassN = (st.glassN || 0) + 1;
  st.list.stats.glass = (st.list.stats.glass || 0) + 1;
  grow(ctx, box);
  return true;
}

// a captureOnly backdrop with a group name: the surface's pixels in its box, as painted so far, are the group's sample.
// Inside an offscreen group (ctx.group) the drawer's snap sees the surface below every open layer, so the sample misses
// what that group has drawn so far (as a backdrop in a group does); the scroll edge's capture sits in no such group.
function captureBackdrop(st, ctx, b, v, H) {
  if (!b.group) return;
  let box = deviceBox(H, ...v.bounds);
  if (!box) return;
  box = intersect(box, ctx.dclip);
  box = [Math.floor(box[0]), Math.floor(box[1]), Math.ceil(box[2]), Math.ceil(box[3])];
  if (empty(box)) return;
  // a newer sample of the group replaces the older one in the drawer
  const old = st.captures.get(b.group), held = st.captured - (old ? area(old) : 0) + area(box);
  if (held > st.captureCap) { giveUp(st, 'captures'); return; }
  if (spend(st, area(box) * COST.LAYER_PIXEL)) return;
  st.captured = held;
  ctx.out.push({ t: 'capture', box, group: b.group });
  st.captures.set(b.group, box);
}

// A portal (kind 7) draws its source's subtree again. FLS1 group 27's flags: 1 hidesSourceLayer (the source is drawn only
// through its portals), 2 matchesOpacity (the source's own opacity applies; else it is drawn opaque), 4 matchesTransform,
// 8 matchesPosition (the source where it is on the screen, seen through the portal's rounded rect: INFERRED from the
// scroll-edge masks, which lie over their sources), 16 allowsBackdropGroups (backdrops in the source are drawn; else they
// are cut). The page draws only portals that match both position and transform, or neither; any other flag bit, a flag it does not
// know (an older or newer tap), a source it cannot place, a portal inside a portal's source, a source being drawn (a
// cycle) and replays past PORTAL_REPLAYS are cut from the frame.
export const PORTAL = Object.freeze({ HIDES_SOURCE: 1, MATCHES_OPACITY: 2, MATCHES_TRANSFORM: 4, MATCHES_POSITION: 8,
  BACKDROP_GROUPS: 16, HIDES_IN_OTHERS: 32 });   // 32: not in another portal's copy either, which this page never draws a hidden source in
const PORTAL_KNOWN = 63;
export const PORTAL_REPLAYS = 32;
export const PORTALS_DEEP = 3;   // Ice Cubes' zoom: the page by a portal, in it the post by one that moves it, in that the soft edge of its bar
function hiddenSources(scene, budget) {
  const hides = new Set();
  budget.charge(COST.LIST * scene.nodes.size);
  for (const n of scene.nodes.values()) {
    // whatever else its flags say: the device hides the source, so the page never draws it in its own place either
    if (n.kind === KIND.PORTAL && n.portal && n.portal.source && (n.portal.flags & PORTAL.HIDES_SOURCE)) hides.add(n.portal.source);
  }
  return hides;
}
function portalReason(st, node, ctx, W) {
  const p = node.portal;
  if (!p || !p.source) return 'kind 7';
  if (p.flags & ~PORTAL_KNOWN) return 'portal flags';
  // neither its place nor its transform: the source stands with its middle at the portal's anchor, straight (read in
  // iOS 26.5's QuartzCore, Updater::prepare_portal). One of the two alone is cut. Either way as a sublayer of it, clipped only when the portal clips (drawPortal):
  // Ice Cubes' page in its zoom is shown by a portal of no size at all (MEASURED, pixels)
  const own = !(p.flags & (PORTAL.MATCHES_POSITION | PORTAL.MATCHES_TRANSFORM));
  if (!own && !(p.flags & PORTAL.MATCHES_POSITION)) return 'portal position';
  if (!own && !(p.flags & PORTAL.MATCHES_TRANSFORM)) return 'portal transform';
  // Cycles across contexts (in the tap and on the page): a source in another context can host this portal's context again, a
  // cycle the tap cannot see. So portals in a portal's replay go PORTALS_DEEP deep, a source on the stack is a
  // cycle, the replays are capped at PORTAL_REPLAYS, and each replayed node is charged to the budget as any other
  if (ctx.portal && ctx.portal.deep >= PORTALS_DEEP) return 'portal in portal';
  const src = st.scene.nodes.get(p.source);
  if (!src || src === node) return 'portal source';
  if (st.stack.has(src.id)) return 'portal cycle';
  for (let p = ctx.portal; p; p = p.outer) for (let up = parents(st), id = p.root, n = 0; id !== undefined; id = up.get(id)) if (id === src.id || ++n > LIMITS.depth) return 'portal cycle';   // it holds what the outer portal shows
  if (st.portals >= PORTAL_REPLAYS) return 'portal replays';
  if (own) {
    const v = present(node, ctx.t), place = [v.anchor[0] * v.bounds[2], v.anchor[1] * v.bounds[3]];
    st.sourceAt.set(node.id, { M: kidMatrix(node, v, W), place });
    return null;
  }
  const M = ctx.portal ? replayPlace(st, src, ctx.portal, ctx.t) : sourcePlace(st, src, ctx.t);
  if (M === false) return 'portal in portal';   // the outer portal shows its source somewhere else, and this one's is not in it
  if (!M) return 'portal source place';
  st.sourceAt.set(node.id, { M, place: null });
  return null;
}
// the matrix the source's parent draws it under, from the nearest of its ancestors this walk has placed (its context's
// root at the furthest: a portal's source is in the portal's context, the tap resolves no other); null when none is
function sourcePlace(st, src, t) {
  if (!st.parents) {
    st.parents = new Map();
    if (spend(st, COST.LIST * st.scene.nodes.size)) return null;
    for (const n of st.scene.nodes.values()) for (const k of n.kids) if (!st.parents.has(k)) st.parents.set(k, n.id);
  }
  const path = [];
  let id = src.id;
  while (!st.placed.has(id)) {
    path.push(id);
    id = st.parents.get(id);
    if (id === undefined || path.length > LIMITS.depth) return null;
  }
  // from that ancestor down to the source's parent (none when the source itself was placed)
  let M = st.placed.get(id);
  for (const cid of path.length ? [id, ...path.slice(1).reverse()] : []) {
    const n = st.scene.nodes.get(cid);
    if (!n || spend(st, COST.NODE)) return null;
    const v = present(n, t);
    M = kidMatrix(n, v, mat4mul(M, localMatrix(v)));
  }
  return M;
}
// Where a portal's source stands for a portal that is itself shown by one: in what the outer one shows, moved as that is, when it lies in it; else in its own place, unless one of the
// portals around shows things somewhere else (false: not known then)
function replayPlace(st, src, portal, t) {
  const up = parents(st);
  let moved = false;
  for (let p = portal; p; p = p.outer) {
    const path = [];
    let id = src.id;
    while (id !== undefined && id !== p.root && path.length <= LIMITS.depth) { path.push(id); id = up.get(id); }
    if (id === p.root) {
      let M = p.M;
      if (!path.length) return M;
      for (const cid of [id, ...path.slice(1).reverse()]) {
        const n = st.scene.nodes.get(cid);
        if (!n || spend(st, COST.NODE)) return null;
        let v = present(n, t);
        if (cid === p.root) v = shownAs(v, p);
        M = kidMatrix(n, v, mat4mul(M, localMatrix(v)));
      }
      return M;
    }
    moved ||= !!p.place;
  }
  return moved ? false : sourcePlace(st, src, t);
}
// UIKit's zoom shows what it goes from and what it goes to over each other, each in a portal, twice: once whole, and once under opacityPair. In that second copy the phone lays
// the upper of the two on by its opacity times the pair's amount (MEASURED, Ice Cubes' photo, five pictures of two recordings: 0.293 for 0.413 x 0.706, 0.516 for 0.593 x 0.866)
const comesOver = (st, node, sibs) => { const k = node.kids.length === 1 && !(node.flags & FLAG.GROUP_OPACITY) && st.scene.nodes.get(node.kids[0]); return !!k && k.kind === KIND.PORTAL && !!k.overrides && !!sibs && sibs[0] !== node; };
// A portal's source as the portal shows it: in the middle of the portal unless it keeps its place, and under what the portal lays over the source's own
// properties (READ, Updater::prepare_portal: set one after the other, last of all). A word not known here cuts the portal (saidAfterAll).
const numbers = x => (typeof x === 'number' ? [x] : Array.isArray(x) || ArrayBuffer.isView(x) ? Array.from(x) : []);
const scaled = (...at) => (v, x) => { const m = Array.from(v.transform || IDENT4); at.forEach((i, k) => { m[i] = x[k % x.length]; }); return { transform: m }; };
const OVER = Object.freeze({
  transform: [16, (v, x) => ({ transform: x })], opacity: [1, (v, x) => ({ opacity: clampTo(x[0], 0, 1) })], position: [2, (v, x) => ({ position: [x[0], x[1], ...v.position.slice(2)] })],
  position_x: [1, (v, x) => ({ position: [x[0], ...v.position.slice(1)] })], position_y: [1, (v, x) => ({ position: [v.position[0], x[0], ...v.position.slice(2)] })],
  bounds: [4, (v, x) => ({ bounds: x })], bounds_size: [2, (v, x) => ({ bounds: [v.bounds[0], v.bounds[1], x[0], x[1]] })],
  transform_scale: [1, scaled(0, 5, 10)], transform_scale_xy: [2, scaled(0, 5)], transform_scale_x: [1, scaled(0)], transform_scale_y: [1, scaled(5)],
  transform_translation: [2, scaled(12, 13)], transform_translation_x: [1, scaled(12)], transform_translation_y: [1, scaled(13)],
  cornerRadius: [1, (v, x) => ({ cornerRadius: Math.max(0, x[0]), cornerRadii: null })], borderWidth: [1, (v, x) => ({ borderWidth: Math.max(0, x[0]) })],
  shadowOpacity: [1, (v, x) => ({ shadowOpacity: clampTo(x[0], 0, 1) })], masksToBounds: [1, (v, x) => ({ masks: x[0] !== 0 })],
  backgroundColor: [5, (v, x) => ({ background: { space: 0, r: x[0], g: x[1], b: x[2], a: clampTo(x[3], 0, 1) } })],   // r g b a, then the headroom (INFERRED: UIKit says 0 0 0 0 1 beside a radius, a border and a shadow of 0)
});
function shownAs(v, portal) {
  if (portal.place) v = { ...v, position: portal.place, anchor: [0.5, 0.5], transform: null };
  for (const [k, x] of Object.entries(portal.over || {})) if (Object.hasOwn(OVER, k)) v = { ...v, ...OVER[k][1](v, numbers(x)) };
  return v;
}
function drawPortal(st, ctx, node, v, H, Hinv, rad, smooth) {
  const at = st.sourceAt.get(node.id), src = st.scene.nodes.get(node.portal.source);
  st.sourceAt.delete(node.id);
  if (!at || !src) return;
  const pctx = node.flags & FLAG.MASKS_TO_BOUNDS ? pushClip(ctx, H, Hinv, v.bounds, rad, smooth) : ctx;
  if (!pctx) return;
  st.portals++;
  st.list.stats.portals = (st.list.stats.portals || 0) + 1;
  drawNode(st, src, { ...pctx, M: at.M, portal: { flags: node.portal.flags, root: src.id, place: at.place, over: node.overrides, M: at.M, outer: ctx.portal, deep: ctx.portal ? ctx.portal.deep + 1 : 1 } }, KIND.PORTAL);
}

function drawsAsPlaceholder(kind) {
  return kind !== KIND.LAYER && kind !== KIND.HOST_LINK && kind !== KIND.SHAPE && kind !== KIND.GRADIENT && kind !== KIND.TRANSFORM_3D;
}

// The device's edge of a large continuous corner lies up to a pixel further in than the curve (MEASURED ignite-push@3x, the pushed
// screen's 62 points: 9 blocks along the sides wrong, all smaller corners right). It is drawn, and the thin strips where it shows are
// told as near: along the side edges, from NEAR_CORNER[0] to [1] radii from the corner, NEAR_CORNER_PT wide.
export const NEAR_CORNER_LEAST = 45, NEAR_CORNER = [0.7, 1.4], NEAR_CORNER_PT = 4;
function nearCorners(list, H, rect, radii, dclip) {
  if (!isAxisAligned(H)) return;
  const [x, y, w, h] = rect, tell = (x0, r, top) => {
    if (r < NEAR_CORNER_LEAST) return;
    const a = NEAR_CORNER[0] * r, b = Math.min(NEAR_CORNER[1] * r, h / 2);
    const box = intersect(deviceBox(H, x0, top ? y + a : y + h - b, NEAR_CORNER_PT, b - a) || dclip, dclip);
    if (!empty(box)) list.near.push(box);
  };
  tell(x, radii[0], true); tell(x + w - NEAR_CORNER_PT, radii[1], true); tell(x + w - NEAR_CORNER_PT, radii[2], false); tell(x, radii[3], false);
}

// masksToBounds: an axis-aligned square clip folds into the device clip rect; anything else is a general clip.
// Whether a box on the screen lies well inside a rounded clip: then the clip takes nothing from what is drawn in the box. A corner of continuous curvature begins 1.53
// radii from the corner; half a pixel is left for the soft edge
function clears(c, box) {
  const [x, y, w, h] = c.rect;
  for (const [px, py] of [[box[0] - 1, box[1] - 1], [box[2] + 1, box[1] - 1], [box[0] - 1, box[3] + 1], [box[2] + 1, box[3] + 1]]) {
    const q = apply3(c.Hinv, px, py);
    if (!(q[2] > 1e-6 && q[0] >= x && q[1] >= y && q[0] <= x + w && q[1] <= y + h)) return false;
    const r = 1.6 * c.radii[q[1] < y + h / 2 ? (q[0] < x + w / 2 ? 0 : 1) : q[0] < x + w / 2 ? 3 : 2];
    if (Math.min(q[0] - x, x + w - q[0]) < r && Math.min(q[1] - y, y + h - q[1]) < r) return false;
  }
  return true;
}
function pushClip(ctx, H, Hinv, rect, radii, smooth, list = null) {
  const square = radii.every(r => r === 0);
  if (square && isAxisAligned(H)) {
    const a = apply3(H, rect[0], rect[1]), b = apply3(H, rect[0] + rect[2], rect[1] + rect[3]);
    const dclip = intersect(ctx.dclip, [a[0], a[1], b[0], b[1]]);
    return empty(dclip) ? null : { ...ctx, dclip };
  }
  let dclip = ctx.dclip;
  const box = deviceBox(H, ...rect);
  if (box) { dclip = intersect(dclip, box); if (empty(dclip)) return null; }
  // the same rect rounded twice (UIKit rounds a card's upper corners on one layer and its lower ones on the next): once, each corner by the larger radius
  const twin = ctx.clips.find(c => c.smooth === smooth && c.rect.every((x, i) => Math.abs(x - rect[i]) < 0.01) && Array.from(c.Hinv).every((x, i) => Math.abs(x - Hinv[i]) < 1e-3));
  const own = { Hinv, rect, radii: twin ? radii.map((r, i) => Math.max(r, twin.radii[i])) : radii, smooth }, held = twin ? ctx.clips.filter(c => c !== twin) : ctx.clips;
  const clips = [...(held.length >= MAX_CLIPS ? held.filter(c => !clears(c, dclip)) : held), own];
  if (smooth >= 0 && list) nearCorners(list, H, rect, radii, dclip);
  return { ...ctx, dclip, clips: clips.length > MAX_CLIPS ? clips.slice(clips.length - MAX_CLIPS) : clips,
    droppedClips: ctx.droppedClips || clips.length > MAX_CLIPS };
}

function instance(ctx, H, Hinv, rect, radii, smooth, kind, opacity, o) {
  const f = new Float32Array(STRIDE);
  f.set(Hinv, I.HINV); f.set(H, I.H); f.set(rect, I.RECT); f.set(radii, I.RADII);
  f[I.SMOOTH] = smooth; f[I.BORDER] = o.border || 0; f[I.KIND] = kind; f[I.OPACITY] = opacity;
  const c = o.color || [0, 0, 0, 0];
  f.set([c[0] * c[3], c[1] * c[3], c[2] * c[3], c[3]], I.COLOR);   // premultiplied
  f.set(o.uv || [0, 0, 1, 1], I.UV);
  f.set(o.nine || [rect[0], rect[1], rect[0] + rect[2], rect[1] + rect[3], ...(o.uv || [0, 0, 1, 1])], I.NINE);
  if (o.grad) f.set(o.grad, I.GRAD);
  f.set(ctx.dclip, I.DCLIP);
  f[I.NCLIP] = ctx.clips.length;
  // pad: one device pixel in local units, from the scale at the rect's centre
  const cx = rect[0] + rect[2] / 2, cy = rect[1] + rect[3] / 2;
  const p0 = apply3(H, cx, cy), px = apply3(H, cx + 1, cy), py = apply3(H, cx, cy + 1);
  const sc = Math.sqrt(Math.abs((px[0] - p0[0]) * (py[1] - p0[1]) - (px[1] - p0[1]) * (py[0] - p0[0]))) || 1;
  f[I.PAD] = Math.min(1e4, 1.5 / sc);
  ctx.clips.forEach((c, i) => {
    const o2 = I.CLIPS + i * I.CLIP_STRIDE;
    f.set(c.Hinv, o2); f.set(c.rect, o2 + 9); f.set(c.radii, o2 + 13); f[o2 + 17] = c.smooth;
  });
  return f;
}

// Whether every number of an instance is one: extreme bounds and transforms overflow float32, and what a GPU does with an
// Infinity or a NaN is its own affair, so such a quad is not drawn (SEC re-check N6).
function finite(f) {
  let s = 0;
  for (let i = 0; i < f.length; i++) s += f[i] * 0;
  return s === 0;
}

function emit(st, ctx, H, Hinv, rect, radii, smooth, kind, o) {
  if (!(rect[2] > 0 && rect[3] > 0)) return;
  let box = deviceBox(H, rect[0] - 1, rect[1] - 1, rect[2] + 2, rect[3] + 2) || ctx.dclip;
  box = intersect(box, ctx.dclip);
  if (empty(box)) { st.list.stats.culled++; return; }
  if (ctx.droppedClips && kind !== FILL.CUT) { kind = FILL.CUT; st.list.note('cut clip depth'); }   // a clip is missing: the frame has it
  if (kind === FILL.CUT && ++st.cuts > CUTS) giveUp(st, 'cuts');
  if (spend(st, COST.QUAD + COST.CLIP * ctx.clips.length + COST.PIXEL * area(box))) return;
  const inst = instance(ctx, H, Hinv, rect, radii, smooth, kind, ctx.alpha, o);
  if (!finite(inst)) { st.list.stats.nonfinite++; giveUp(st, 'a number that is none'); return; }
  if (kind !== FILL.CUT && o.image) st.list.images.set(o.tex.image, o.image);
  ctx.out.push({ t: 'quad', inst, tex: o.tex || null, node: st.node, since: st.since, all: o.all });   // since: the media time from which what is there is there: a picture made before shows something else
  st.list.stats.quads++;
  grow(ctx, box);
}

// ---- shadows -----------------------------------------------------------------------------------------------------------

// Core Animation's shadowRadius as the Gaussian's sigma, in layer units (MEASURED 12-17 on Wikipedia's feed cards, radius
// 10, opacity 0x21: the device's edge, 200 rows least-squares, fits sigma 10.00 and alpha 0.128), and the largest radius
// drawn (larger ones are clamped, as the filters' radii are).
export const SHADOW_SIGMA = 1;
export const SHADOW_RADIUS_MAX = 100;
// the blur's sigma in device pixels at most, whatever the layer's scale: its cost never rests on Skia's own caps
export const SHADOW_SIGMA_PX_MAX = 256;
// A shadow is the layer's shape blurred, offset by shadowOffset (layer units), in shadowColor at shadowOpacity, under the
// layer. Its shape: shadowPath when sent; without one, Core Animation shadows the layer's own alpha, drawn here only when
// that is the rounded rect of the bounds (an opaque background, no contents, a plain layer). False: not drawn (the ring is
// cut from the frame).
// a layer with nothing but a shadow and no path: a soft-edged box, the shadow of its bounds. The mask of iOS 26's bar edge in a portal, the glow under a finger on glass (MEASURED by pixels, both)
const bareShadow = n => n.kind === KIND.LAYER && !!n.shadow && !n.shadow.path && !n.contents && !n.background && !n.kids.length && !(n.borderWidth > 0) && !some(n.unsupported);
// Whether what a layer without a colour of its own shows is its own rounded rect, full: then its shadow is that rect's, as Core Animation takes it from
// what the layer holds. The pages of a push are such layers: a holder with the shadow, in it one that clips, in that the page. Kept narrow: one
// layer that can be seen, of the same place, that clips by the same corners, and in it somewhere an opaque one that covers it.
function fillsItself(st, node, v, t) {
  if (node.contents || node.mask || node.shape || some(node.filters) || some(node.unsupported) || node.kids.length > 8 || spend(st, COST.NODE * node.kids.length)) return false;
  const seen = node.kids.map(id => st.scene.nodes.get(id)).filter(Boolean).map(n => [n, present(n, t)]).filter(([, k]) => !k.hidden && k.opacity > 0.001);
  const same = (a, b) => JSON.stringify(a || null) === JSON.stringify(b || null);
  // a backdrop of the very same rounded rect under it (what a page dims as it comes in) adds nothing to the shape
  if (seen.length === 2 && seen[0][0].kind === KIND.BACKDROP && seen[0][1].bounds.every((x, i) => Math.abs(x - v.bounds[i]) < 0.01) && same(seen[0][0].cornerRadii, node.cornerRadii) && seen[0][0].cornerRadius === node.cornerRadius) seen.shift();
  if (seen.length !== 1) return false;
  const [kid, k] = seen[0];
  if (!(kid.flags & FLAG.MASKS_TO_BOUNDS) || !same(kid.cornerRadii, node.cornerRadii) || kid.cornerRadius !== node.cornerRadius) return false;
  return covers(st, kid, k, v.bounds, t, 0);
}
// Whether the layer paints all of `box` (in its parent's own points) opaque, by itself or by one below it
function covers(st, n, v, [x, y, w, h], t, depth) {
  if (depth > 6 || v.hidden || v.opacity < 0.999 || v.transform || v.sublayerTransform || n.kind !== KIND.LAYER || n.mask || some(n.filters) || some(n.compositingFilter)) return false;
  const [bx, by, bw, bh] = v.bounds, x0 = v.position[0] - v.anchor[0] * bw, y0 = v.position[1] - v.anchor[1] * bh, e = 0.01;
  const inside = x0 <= x + e && y0 <= y + e && x0 + bw >= x + w - e && y0 + bh >= y + h - e;
  if (inside && v.background && v.background.a >= 0.999 && !(depth && (v.cornerRadius || v.cornerRadii))) return true;
  if (!inside && n.flags & FLAG.MASKS_TO_BOUNDS || depth && n.flags & FLAG.MASKS_TO_BOUNDS && (v.cornerRadius || v.cornerRadii)) return false;
  const kids = n.kids.slice(0, 16);
  if (spend(st, COST.NODE * kids.length)) return false;
  return kids.some(id => { const k = st.scene.nodes.get(id); return k && covers(st, k, present(k, t), [x - x0 + bx, y - y0 + by, w, h], t, depth + 1); });
}
// A layer with a shadow, no path for it and no colour of its own: Core Animation takes the shadow from what the layer holds, whatever its shape (a card of two pieces on
// Wikipedia's map). What was drawn of it since `at` is drawn once more under itself, as its shadow alone. Not where a part of it is cut, reads what is below it or
// is cut off by a clip from above: there the shape is not known
const plainItems = items => items.every(i => (i.t === 'quad' ? i.inst[I.KIND] !== FILL.CUT : i.t === 'group' && !i.mesh && !(i.fx && (i.fx.vibrant || i.fx.blend || i.fx.pair)) && plainItems(i.items) && (!i.mask || plainItems(i.mask))));
function castShadow(st, ctx, v, H, at) {
  const items = ctx.out.slice(at), s = v.shadow, k = Math.sqrt(Math.abs((H[0] * H[4] - H[1] * H[3]) / (H[8] * H[8])));
  if (!items.length) return true;   // nothing in it: no shadow
  if (!isAxisAligned(H) || !(k > 0) || items.length > 200 || !plainItems(items)) return false;
  let box = null;
  for (const i of items) { const b = i.box || deviceBox(i.inst.subarray(I.H, I.H + 9), ...i.inst.subarray(I.RECT, I.RECT + 4)); if (!b) return false; box = box ? [Math.min(box[0], b[0]), Math.min(box[1], b[1]), Math.max(box[2], b[2]), Math.max(box[3], b[3])] : [...b]; }
  const sigma = Math.min(clampTo(s.radius, 0, SHADOW_RADIUS_MAX) * SHADOW_SIGMA * k, SHADOW_SIGMA_PX_MAX), reach = Math.ceil(3 * sigma) + 1, c = toSRGB(s.color);
  const dx = clampTo(s.offset[0], -1e4, 1e4) * H[0] / H[8], dy = clampTo(s.offset[1], -1e4, 1e4) * H[4] / H[8], clip = ctx.dclip;
  if (box[0] < clip[0] || box[1] < clip[1] || box[2] > clip[2] || box[3] > clip[3] || !(c[3] * v.shadowOpacity > 0)) return !(c[3] * v.shadowOpacity > 0);
  let out = [Math.floor(box[0] + Math.min(0, dx)) - reach, Math.floor(box[1] + Math.min(0, dy)) - reach, Math.ceil(box[2] + Math.max(0, dx)) + reach, Math.ceil(box[3] + Math.max(0, dy)) + reach];
  if (spend(st, COST.GROUP + 2 * area(intersect(out, clip)) * COST.LAYER_PIXEL + COST.QUAD * items.length)) return true;
  out = intersect(out, [Math.floor(clip[0]), Math.floor(clip[1]), Math.ceil(clip[2]), Math.ceil(clip[3])]);
  if (empty(out)) return true;
  const ident = [1, 0, 0, 0, 1, 0, 0, 0, 1], inst = instance(ctx, ident, ident, [out[0], out[1], out[2] - out[0], out[3] - out[1]], [0, 0, 0, 0], -1, FILL.GROUP, 1, { color: [1, 1, 1, 1], uv: [0, 0, 1, 1] });
  if (!finite(inst)) return false;
  ctx.out.splice(at, 0, { t: 'group', inst, box: out, items, mask: null, fx: { steps: [], cast: { dx, dy, sigma, color: [c[0], c[1], c[2], c[3] * v.shadowOpacity] } }, mesh: null });
  grow(ctx, out);
  return true;
}
function drawShadow(st, ctx, node, v, H, Hinv, rad, smooth) {
  const s = v.shadow, [bx, by, bw, bh] = v.bounds;
  const c = toSRGB(s.color), color = [c[0], c[1], c[2], c[3] * v.shadowOpacity];
  if (!(color[3] > 0)) return true;
  const sigma = clampTo(s.radius, 0, SHADOW_RADIUS_MAX) * SHADOW_SIGMA;
  const dx = clampTo(s.offset[0], -1e4, 1e4), dy = clampTo(s.offset[1], -1e4, 1e4);
  const a = H[0] / H[8], b = H[3] / H[8], cc = H[1] / H[8], d = H[4] / H[8], det = Math.abs(a * d - b * cc);
  // a blur draws offscreen: its area is charged as a group's is, LAYER_PIXEL a device pixel, within the view
  const blurCost = px => Math.min(px, area(ctx.dclip)) * COST.LAYER_PIXEL;
  if (!s.path) {
    if (node.kind !== KIND.LAYER || node.contents || !(v.background && v.background.a >= 0.999) && !(st.scene.says && bareShadow(node)) && !fillsItself(st, node, v, ctx.t)) return false;
    const scale = Math.sqrt(det), sig = scale > 0 ? Math.min(sigma, SHADOW_SIGMA_PX_MAX / scale) : sigma;
    const reach = 3 * sig + 1;
    if (spend(st, blurCost((bw + 2 * reach) * (bh + 2 * reach) * det))) return true;
    emit(st, ctx, H, Hinv, [bx + dx - reach, by + dy - reach, bw + 2 * reach, bh + 2 * reach], rad, smooth, FILL.SHADOW,
      { color, border: sig, nine: [bx + dx, by + dy, bx + dx + bw, by + dy + bh, 0, 0, 1, 1] });
    return true;
  }
  const path = st.scene.paths.get(s.path);
  if (!path || Math.abs(H[6]) > 1e-9 || Math.abs(H[7]) > 1e-9) return false;
  // the path in device pixels, moved by the offset in layer units; sigma in device pixels at the layer's scale
  const m = [a, b, cc, d, H[2] / H[8] + a * dx + cc * dy, H[5] / H[8] + b * dx + d * dy];
  const sd = Math.min(SHADOW_SIGMA_PX_MAX, sigma * Math.sqrt(det)), reach = Math.ceil(3 * sd + 1);
  const clip = [Math.floor(ctx.dclip[0]) - reach, Math.floor(ctx.dclip[1]) - reach, Math.ceil(ctx.dclip[2]) + reach, Math.ceil(ctx.dclip[3]) + reach];
  const key = `shadow|${s.path}|${m.map(x => x.toFixed(4)).join(',')}|${clip.join(',')}`;
  if (spend(st, COST.QUAD)) return true;
  let mask = st.maskCache.get(key);
  if (mask === undefined) {
    if (spend(st, COST.POINT * pathPoints(path))) return true;
    mask = fillMask(flatten(path, m), false, clip, st.budget);
    if (mask === REFUSED) return false;
    st.maskCache.set(key, mask);
  }
  st.usedMasks.add(key);
  if (!mask) return true;
  if (!st.list.masks.has(key) && (st.maskBytes += mask.data.length) > MASK_BYTES) { giveUp(st, 'shape masks'); return true; }
  st.list.masks.set(key, mask);
  if (spend(st, blurCost(area(intersect([mask.x - reach, mask.y - reach, mask.x + mask.w + reach, mask.y + mask.h + reach], ctx.dclip))))) return true;
  const ident = [1, 0, 0, 0, 1, 0, 0, 0, 1];
  emit(st, ctx, ident, ident, [mask.x - reach, mask.y - reach, mask.w + 2 * reach, mask.h + 2 * reach], [0, 0, 0, 0], -1, FILL.SHADOW,
    { color, border: sd, tex: { mask: key }, nine: [mask.x, mask.y, mask.x + mask.w, mask.y + mask.h, 0, 0, 1, 1] });
  return true;
}

// ---- contents ----------------------------------------------------------------------------------------------------------

// A layer's backing store comes in a buffer larger than it needs, in whole 32-pixel blocks: a 289 pt label at 3x (867 px)
// is an 896 px image whose last 29 columns were never drawn (black in an opaque buffer). Core Animation shows only the
// top-left part the bounds cover, at 1:1 (MEASURED 12-17, Wikipedia home feed: 40 of 83 images padded, three checked against
// the device's frame, left and resize gravity). The tap names the buffer's size, so an image a little larger than its bounds,
// in whole blocks, is cut to them here: a text or symbol (A8) whatever its gravity, an RGBA one only when its gravity does
// not scale it (a picture scaled into its layer, a 120 x 80 thumbnail in 60 x 40 px, is the app's choice). A tap that
// reads QuartzCore's padding (scene_tap_qc.h, image +0x1c) sends only the valid part, which this leaves alone; the cut is
// for streams from kits before it.
// A symbol's picture is cut to its ink (UIKit), and where in the layer the ink goes is not in the feed: the arrow at the end of a Settings row
// is 7 x 12 pt in a layer of 10.3 x 14, said to fill it, and the device draws it at its own size, 2.7 pt from the left; the back arrow of a glass
// button is 11 x 19 in 16.3 x 23, said to fit it, and is drawn 1.4 pt from the left (MEASURED 12-22). Known by: a coverage smaller
// than its layer both ways that is said to fill it, or to fit it and has another shape. One that fits in its own shape is an app's icon (React Native), and is
// really enlarged (both compared with the device's pixels, drawer/why/small.mjs: 5 symbols, 4 icons). Where a feed's second form gives the place
// (contentsTransform) nothing has to be guessed.
function cropped({ contents: c, bounds: [, , w, h], contentsTransform }) {
  if (contentsTransform || c.format !== IMG_FORMAT.A8 || c.gravity !== GRAVITY.RESIZE && c.gravity !== GRAVITY.RESIZE_ASPECT || c.rect[2] !== 1 || c.rect[3] !== 1 || c.center[2] !== 1 || c.center[3] !== 1) return false;
  const iw = c.w / c.scale, ih = c.h / c.scale;
  return iw > 2 && ih > 2 && iw < w - 0.5 && ih < h - 0.5 && w < 64 && h < 64 && (c.gravity === GRAVITY.RESIZE || Math.abs(iw * h / (ih * w) - 1) > 0.003);
}
// Pictures of an asset catalog can lie together on one sheet. The device shows the layer's part of it; the feed says the whole sheet and that all of it is
// shown (MEASURED 12-23, Wikipedia: its name in the top bar is 125 x 24 pt, the sheet 187 x 61 with a white block beside the name; 7 such pictures in that
// app, none in 46 recordings of five others). Known by: a coverage larger than its layer both ways, said to fill it, of another shape (over a tenth off).
function onSheet({ contents: c, bounds: [, , w, h] }) {
  if (c.format !== IMG_FORMAT.A8 || c.gravity !== GRAVITY.RESIZE || c.rect[0] !== 0 || c.rect[1] !== 0 || c.rect[2] !== 1 || c.rect[3] !== 1 || c.center[2] !== 1 || c.center[3] !== 1 || !(w > 0 && h > 0)) return false;
  const rw = c.w / c.scale / w, rh = c.h / c.scale / h;
  return rw > 1 && rh > 1 && Math.max(rw / rh, rh / rw) > 1.1;
}
export const PAD_BLOCK = 32, PAD_MOST = 64;
export function padded(img, c, cr, bw, bh) {
  if (c.type !== 'image' || cr[0] !== 0 || cr[1] !== 0 || cr[2] !== 1 || cr[3] !== 1 || !(c.scale > 0)) return cr;
  const scales = c.gravity === GRAVITY.RESIZE || c.gravity === GRAVITY.RESIZE_ASPECT || c.gravity === GRAVITY.RESIZE_ASPECT_FILL;
  if (img.format !== IMG_FORMAT.A8 && scales) return cr;
  const cut = (n, b) => { const px = Math.ceil(b * c.scale - 1e-3); return n > px && n - px < PAD_MOST && n % PAD_BLOCK === 0 ? px / n : 1; };
  const sw = cut(img.w, bw), sh = cut(img.h, bh);
  return sw === 1 && sh === 1 ? cr : [0, 0, sw, sh];
}

function drawContents(st, ctx, node, v, W, H, Hinv, rad, smooth) {
  const c = node.contents;
  const img = c;   // the contents name the image's pixel size and format
  const [bx, by, bw, bh] = v.bounds, cr = padded(img, c, v.contentsRect || c.rect, bw, bh);
  const iw = img.w * cr[2] / c.scale, ih = img.h * cr[3] / c.scale;   // the image's size in points
  let dx = bx, dy = by, dw = bw, dh = bh;
  const g = c.gravity;
  if (g === GRAVITY.RESIZE_ASPECT || g === GRAVITY.RESIZE_ASPECT_FILL) {
    const s = g === GRAVITY.RESIZE_ASPECT ? Math.min(bw / iw, bh / ih) : Math.max(bw / iw, bh / ih);
    dw = iw * s; dh = ih * s; dx = bx + (bw - dw) / 2; dy = by + (bh - dh) / 2;
  } else if (g !== GRAVITY.RESIZE) {
    dw = iw; dh = ih;
    // gravity names in the spec's y-down space: "top" is the minimum y
    const right = g === GRAVITY.RIGHT || g === GRAVITY.TOP_RIGHT || g === GRAVITY.BOTTOM_RIGHT;
    const left = g === GRAVITY.LEFT || g === GRAVITY.TOP_LEFT || g === GRAVITY.BOTTOM_LEFT;
    const top = g === GRAVITY.TOP || g === GRAVITY.TOP_LEFT || g === GRAVITY.TOP_RIGHT;
    const bottom = g === GRAVITY.BOTTOM || g === GRAVITY.BOTTOM_LEFT || g === GRAVITY.BOTTOM_RIGHT;
    dx = right ? bx + bw - dw : left ? bx : bx + (bw - dw) / 2;
    dy = top ? by : bottom ? by + bh - dh : by + (bh - dh) / 2;
  }
  const uv = c.flipped ? [cr[0], cr[1] + cr[3], cr[0] + cr[2], cr[1]] : [cr[0], cr[1], cr[0] + cr[2], cr[1] + cr[3]];
  let nine;
  const cc = c.center;
  if (g === GRAVITY.RESIZE && cc && !(cc[0] === 0 && cc[1] === 0 && cc[2] === 1 && cc[3] === 1)) {
    // contentsCenter (unit coords of the contents rect): the edges keep their size in points, the centre stretches
    const capL = cc[0] * iw, capR = (1 - cc[0] - cc[2]) * iw, capT = cc[1] * ih, capB = (1 - cc[1] - cc[3]) * ih;
    const sx = capL + capR > dw ? dw / (capL + capR) : 1, sy = capT + capB > dh ? dh / (capT + capB) : 1;
    nine = [dx + capL * sx, dy + capT * sy, dx + dw - capR * sx, dy + dh - capB * sy,
      uv[0] + cc[0] * cr[2], uv[1] + cc[1] * cr[3], uv[0] + (cc[0] + cc[2]) * cr[2], uv[1] + (cc[1] + cc[3]) * cr[3]];
  }
  // the image draws inside the bounds' rounded rect only when the layer clips; otherwise as a plain rect
  const clipped = node.flags & FLAG.MASKS_TO_BOUNDS;
  // an A8 mask draws coverage x its tint (white when none, FLS1 5.2 group 14); RGBA contents x the multiply colour
  const tinted = img.format === IMG_FORMAT.A8;
  const tint = tinted ? (v.tint ? toSRGB(v.tint) : [1, 1, 1, 1]) : v.multiply ? toSRGB(v.multiply) : [1, 1, 1, 1];
  const m = v.contentsTransform;   // moves the picture within the layer's own coordinates (READ in 23F77, Layer::append_contents_transform)
  if (m && m.some((x, i) => Math.abs(x - (i === 0 || i === 3 ? 1 : 0)) > 1e-6)) {
    H = homography(mat4mul(W, [m[0], m[1], 0, 0, m[2], m[3], 0, 0, 0, 0, 1, 0, m[4], m[5], 0, 1])); Hinv = inv3(H);
    if (!Hinv) return;
  }
  emit(st, ctx, H, Hinv, [dx, dy, dw, dh], clipped && dx === bx && dy === by && dw === bw && dh === bh ? rad : [0, 0, 0, 0],
    smooth, tinted ? FILL.IMAGE_A8 : FILL.IMAGE, { color: tint, uv, nine, tex: { image: c.hash },
      image: { w: c.w, h: c.h, format: c.format } });
}

function drawGradient(st, ctx, node, H, Hinv, v, rad, smooth) {
  const g = node.gradient;
  if (!g.colors.length) return;
  if (st.list.ramps.length >= RAMPS) { giveUp(st, 'gradients'); return; }
  if (spend(st, COST.RAMP * 256 * g.colors.length)) return;
  // a 256-texel ramp per gradient; the shader maps the local point to t
  const ramp = new Uint8Array(256 * 4), cols = g.colors.map(toSRGB), loc = g.locations;
  for (let i = 0; i < 256; i++) {
    const x = i / 255;
    let k = 0; while (k < cols.length - 1 && x > loc[k + 1]) k++;
    let c;
    if (x <= loc[0]) c = cols[0];
    else if (k >= cols.length - 1) c = cols[cols.length - 1];
    else { const f = (x - loc[k]) / Math.max(1e-6, loc[k + 1] - loc[k]); c = cols[k].map((y, j) => y + (cols[k + 1][j] - y) * f); }
    ramp[i * 4] = Math.round(c[0] * c[3] * 255); ramp[i * 4 + 1] = Math.round(c[1] * c[3] * 255);
    ramp[i * 4 + 2] = Math.round(c[2] * c[3] * 255); ramp[i * 4 + 3] = Math.round(c[3] * 255);
  }
  const row = st.list.ramps.push(ramp) - 1;
  const [bx, by, bw, bh] = v.bounds;
  const sp = [bx + g.start[0] * bw, by + g.start[1] * bh], ep = [bx + g.end[0] * bw, by + g.end[1] * bh];
  emit(st, ctx, H, Hinv, v.bounds, rad, smooth, FILL.GRADIENT,
    { color: [1, 1, 1, 1], grad: [g.type, row, sp[0], sp[1], ep[0], ep[1]], tex: { gradient: true } });
  if (g.type !== GRADIENT_TYPE.AXIAL && g.type !== GRADIENT_TYPE.RADIAL && g.type !== GRADIENT_TYPE.CONIC) st.list.note('gradient type');
}

function drawShape(st, ctx, node, v, W) {
  const s = node.shape, path = s.path && st.scene.paths.get(s.path);
  if (!path) return;
  const H = homography(W);
  if (Math.abs(H[6]) > 1e-9 || Math.abs(H[7]) > 1e-9) { st.list.note('shape in 3D'); return; }
  const m = [H[0] / H[8], H[3] / H[8], H[1] / H[8], H[4] / H[8], H[2] / H[8], H[5] / H[8]];
  const clip = [Math.floor(ctx.dclip[0]), Math.floor(ctx.dclip[1]), Math.ceil(ctx.dclip[2]), Math.ceil(ctx.dclip[3])];
  const lineScale = Math.sqrt(Math.abs(m[0] * m[3] - m[1] * m[2]));
  const ident = [1, 0, 0, 0, 1, 0, 0, 0, 1];
  const parts = [];
  if (v.fill && v.fill.a > 0) parts.push(['f', toSRGB(v.fill)]);
  if (v.stroke && v.stroke.a > 0 && s.lineWidth > 0) parts.push(['s', toSRGB(v.stroke)]);
  for (const [what, color] of parts) {
    if (spend(st, COST.QUAD + COST.LIST * s.dashes.length)) return;
    const key = `${what}|${s.path}|${m.map(x => x.toFixed(4)).join(',')}|${clip.join(',')}|${s.evenOdd}|${s.lineWidth}|${v.strokeStart.toFixed(4)}|${v.strokeEnd.toFixed(4)}|${s.dashes.join(',')}|${s.dashPhase}`;
    let mask = st.maskCache.get(key);
    if (mask === undefined) {
      if (spend(st, COST.POINT * pathPoints(path))) return;
      const subs = flatten(path, m);
      mask = what === 'f' ? fillMask(subs, s.evenOdd, clip, st.budget)
        : strokeMask(subs, s.lineWidth * lineScale, v.strokeStart, v.strokeEnd, s.dashes.map(d => d * lineScale), s.dashPhase * lineScale, clip, st.budget);
      if (mask === REFUSED) { giveUp(st, 'shape'); return; }
      st.maskCache.set(key, mask);
    }
    st.usedMasks.add(key);
    if (!mask) continue;
    if (!st.list.masks.has(key) && (st.maskBytes += mask.data.length) > MASK_BYTES) { giveUp(st, 'shape masks'); return; }
    st.list.masks.set(key, mask);
    emit(st, ctx, ident, ident, [mask.x, mask.y, mask.w, mask.h], [0, 0, 0, 0], -1, FILL.MASK_A8,
      { color, uv: [0, 0, 1, 1], tex: { mask: key } });
  }
}
