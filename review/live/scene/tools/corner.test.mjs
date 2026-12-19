// Continuous corners: the device's curve per corner, cut at the rect's midlines.
// node --test review/live/scene/tools/corner.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { CUBICS, REACH, clipCorner, cornerCurve } from '../corner.js';
import { CURVE, shapePath } from '../draw.js';
import { FILL, I, STRIDE, compose } from '../compose.js';
import { KIND, OP, TAG, decodeMessage, encodeMessage } from '../fls1.js';
import { Scene } from '../scene.js';

// a CanvasKit whose path builder keeps the outline
function outline(rect, radii, smooth) {
  const pts = [], ops = [];
  const CK = {
    XYWHRect: (x, y, w, h) => [x, y, w, h],
    PathBuilder: function () {
      return { addRect: r => ops.push(['rect', r]), addRRect: r => ops.push(['rrect', [...r]]), moveTo: (x, y) => pts.push([x, y]),
        lineTo: (x, y) => pts.push([x, y]), close: () => ops.push(['close']), detachAndDelete: () => ({}) };
    },
  };
  shapePath(CK, rect, radii, smooth);
  return { pts, ops };
}
const near = (a, b, eps = 1e-6) => Math.abs(a - b) <= eps;
const has = (pts, x, y) => pts.some(p => near(p[0], x, 1e-4) && near(p[1], y, 1e-4));

test('the curve: from (REACH, 0) on the top edge to (0, REACH) on the left, x falling and y rising all the way', () => {
  const c = cornerCurve(16);
  assert.deepEqual(c[0], [REACH, 0]);
  assert.ok(near(c[c.length - 1][0], 0) && near(c[c.length - 1][1], REACH));
  for (let i = 1; i < c.length; i++) assert.ok(c[i][0] <= c[i - 1][0] && c[i][1] >= c[i - 1][1], `step ${i}`);
  // the three cubics join, and the curve is symmetric about the diagonal
  for (let k = 1; k < 3; k++) assert.deepEqual(CUBICS[k][0], CUBICS[k - 1][3]);
  for (const [x, y] of c) {
    const m = c.reduce((d, [u, v]) => Math.min(d, Math.hypot(u - y, v - x)), Infinity);
    assert.ok(m < 0.02, `(${x}, ${y}) mirrored is ${m} from the curve`);
  }
});

test('clipCorner: the whole curve when it fits, cut at the crossing (and kept there) when it does not', () => {
  const c = cornerCurve(8);
  assert.equal(clipCorner(c, 10, 100, 100).length, c.length);
  const cut = clipCorner(c, 10, 12, 100);   // the curve leaves the top edge at 15.29: it starts on the midline x = 12
  assert.ok(near(cut[0][0], 12) && cut[0][1] > 0 && cut[0][1] < 0.05, `starts at ${cut[0]}`);
  assert.ok(cut.every(([x, y]) => x <= 12 + 1e-9 && y <= 100));
  const both = clipCorner(c, 10, 12, 12);
  assert.ok(near(both[0][0], 12) && near(both[both.length - 1][1], 12));
});

test('a rect: continuous corners leave each edge REACH radii from the corner and the path stays inside the rect', () => {
  const { pts, ops } = outline([10, 20, 300, 60], [10, 10, 10, 10], 0);
  assert.deepEqual(ops, [['close']]);
  assert.ok(pts.every(([x, y]) => x >= 10 - 1e-9 && x <= 310 + 1e-9 && y >= 20 - 1e-9 && y <= 80 + 1e-9));
  const d = REACH * 10;
  for (const [x, y] of [[310 - d, 20], [310, 20 + d], [310, 80 - d], [310 - d, 80], [10 + d, 80], [10, 80 - d], [10, 20 + d], [10 + d, 20]])
    assert.ok(has(pts, x, y), `missing (${x}, ${y})`);
  // clockwise (y down): positive shoelace area, a little less than the circular rounded rect's (the curve starts sooner)
  let a = 0;
  for (let i = 0; i < pts.length; i++) { const [x0, y0] = pts[i], [x1, y1] = pts[(i + 1) % pts.length]; a += x0 * y1 - x1 * y0; }
  a /= 2;
  const circular = 300 * 60 - 4 * (100 - Math.PI * 25);
  assert.ok(a < circular && a > circular - 4 * 10, `area ${a} vs circular ${circular}`);
});

// the point on the outline nearest (x, y)
const dist = (pts, x, y) => pts.reduce((d, p) => Math.min(d, Math.hypot(p[0] - x, p[1] - y)), Infinity);
test('radius half the side: each corner cut at the midlines, so a square comes to a point at each edge midpoint', () => {
  const sq = outline([0, 0, 120, 120], [60, 60, 60, 60], 0).pts;
  // the curve crosses the midline about 1 % of the radius in from the edge: the two corners meet there, on the midline
  for (const [x, y] of [[60, 0], [120, 60], [60, 120], [0, 60]]) assert.ok(dist(sq, x, y) < 0.012 * 60, `square ${dist(sq, x, y)} from (${x}, ${y})`);
  assert.equal(sq.filter(([x]) => near(x, 60, 1e-9)).length, 4, 'both corners on each horizontal edge stop on x = 60');
  assert.ok(sq.every(([x, y]) => x >= -1e-9 && x <= 120 + 1e-9 && y >= -1e-9 && y <= 120 + 1e-9));
  const cap = outline([0, 0, 80, 32], [16, 16, 16, 16], 0).pts;
  for (const [x, y] of [[80, 16], [0, 16]]) assert.ok(dist(cap, x, y) < 0.012 * 16, `capsule ${dist(cap, x, y)} from (${x}, ${y})`);
  for (const [x, y] of [[80 - REACH * 16, 0], [REACH * 16, 32]]) assert.ok(has(cap, x, y), `capsule missing (${x}, ${y})`);
});

test('per-corner radii: a corner with no radius is a square corner; circular corners stay one RRect', () => {
  const { pts } = outline([0, 0, 200, 88], [26, 26, 0, 0], 0);
  assert.ok(has(pts, 200, 88) && has(pts, 0, 88));
  assert.ok(has(pts, 200 - REACH * 26, 0) && has(pts, 200, REACH * 26));
  const { ops } = outline([0, 0, 200, 88], [26, 26, 0, 0], -1);
  assert.deepEqual(ops, [['rrect', [0, 0, 200, 88, 26, 26, 26, 26, 0, 0, 0, 0]]]);
});

test('compose: a continuous node draws with smooth 0, a circular one with -1, whatever its size', () => {
  const s = new Scene();
  s.size = [400, 800];
  const node = (id, rect, more) => [{ op: OP.NODE, id, kind: KIND.LAYER, ctx: 1 }, { op: OP.PROPS, id, props: {
    bounds: [0, 0, rect[2], rect[3]], position: [rect[0] + rect[2] / 2, rect[1] + rect[3] / 2], anchor: [0.5, 0.5],
    background: { space: 0, r: 1, g: 0, b: 0, a: 1 }, ...more } }];
  s.apply(decodeMessage(encodeMessage({ tag: TAG.SNAPSHOT, seq: 1, media: 0, display: 1, ops: [{ op: OP.CTX, ctx: 1, root: 1 },
    ...node(1, [0, 0, 400, 800], {}), ...node(2, [10, 10, 120, 120], { corners: { radius: 60, curve: 1 } }),
    ...node(3, [10, 200, 120, 40], { corners: { radius: 10 } }), { op: OP.KIDS, id: 1, kids: [2, 3] }] }).subarray(4)));
  const quads = compose(s, 0).items.filter(i => i.t === 'quad' && i.inst[I.KIND] === FILL.SOLID);
  assert.deepEqual(quads.map(q => q.inst[I.SMOOTH]), [-1, 0, -1]);
});

// ---- hostile values (SEC-3488 F1, F2): compose keeps these out; the shape and the curve hold without it -------------------
const MAXPTS = 4 * (CURVE.length + 2);   // per corner: the curve's points plus at most two midline crossings
const inRect = ([x, y], [rx, ry, w, h]) => x >= rx - 1e-6 * Math.abs(w) && x <= rx + w + 1e-6 * Math.abs(w) &&
  y >= ry - 1e-6 * Math.abs(h) && y <= ry + h + 1e-6 * Math.abs(h);

test('shapePath: NaN, infinite, negative and huge radii never throw; the outline stays in the rect, its size bounded', () => {
  const bad = [NaN, Infinity, -Infinity, -5, 0, 1e-30, 5, 60, 1e6, 3.4e38];
  const rects = [[0, 0, 120, 120], [10, 20, 300, 60], [0, 0, 80, 32], [5, 5, 1e-30, 1e-30], [0, 0, 3e38, 3e38]];
  let n = 0;
  for (const rect of rects) for (const a of bad) for (const b of bad) {
    const { pts, ops } = outline(rect, [a, b, a, b], 0);
    n++;
    if (ops.some(o => o[0] === 'rect')) { assert.equal(pts.length, 0); continue; }
    assert.ok(pts.length >= 4 && pts.length <= MAXPTS, `${pts.length} points for ${rect} r ${a}/${b}`);
    for (const q of pts) assert.ok(Number.isFinite(q[0]) && Number.isFinite(q[1]) && inRect(q, rect), `${q} outside ${rect} r ${a}/${b}`);
  }
  assert.equal(n, 500);
});

test('shapePath: a radius past half draws as half, whether all four corners are past it or one is (SEC-3508 FU-A)', () => {
  const rect = [10, 20, 120, 52], half = 26;
  for (const big of [200, 1e6, 3.4e38, Infinity]) {
    const all = outline(rect, [big, big, big, big], 0), want = outline(rect, [half, half, half, half], 0);
    assert.ok(want.pts.length > 4);
    assert.deepEqual(all, want, `radius ${big}`);
    const one = outline(rect, [8, big, 8, 8], 0), oneWant = outline(rect, [8, half, 8, 8], 0);
    assert.deepEqual(one, oneWant, `one corner at ${big}`);
  }
});

test('shapePath: zero, negative, denormal and non-finite sizes are a plain rect, not a throw', () => {
  for (const [w, h] of [[0, 40], [40, 0], [-40, 30], [30, -1], [1e-45, 1e-45], [NaN, 40], [40, Infinity * 0], [40, Infinity],
    [Infinity, 40], [Infinity, Infinity], [-Infinity, 40]]) {
    const { pts, ops } = outline([0, 0, w, h], [10, 10, 10, 10], 0);
    if (w === 1e-45) {   // a denormal still has room: four square-ish corners, all inside
      assert.ok(ops.some(o => o[0] === 'rect') || pts.every(q => inRect(q, [0, 0, w, h])), `${w}x${h}`);
      continue;
    }
    assert.deepEqual(ops, [['rect', [0, 0, w, h]]], `${w}x${h}`);
    assert.equal(pts.length, 0);
  }
});

test('the border inset (a ring: the rect and its inset with radii less the width) holds for any width', () => {
  for (const border of [0.5, 2, 13, 25.9]) {   // the drawer insets only while the rect is wider than 2 x border
    const rect = [0, 0, 120, 52], radii = [26, 26, 26, 26];
    const inner = [border, border, 120 - 2 * border, 52 - 2 * border];
    const outer = outline(rect, radii, 0).pts, ring = outline(inner, radii.map(r => Math.max(0, r - border)), 0);
    assert.ok(outer.length <= MAXPTS && (ring.ops.some(o => o[0] === 'rect') || ring.pts.length <= MAXPTS));
    for (const q of ring.pts) assert.ok(inRect(q, inner), `border ${border}: ${q}`);
  }
});

test('clipCorner is never empty for 0 < r <= the smaller half, and keeps at most two crossings', () => {
  const c = cornerCurve(8);
  for (const [hx, hy] of [[60, 60], [150, 30], [40, 16], [1e-30, 1e-30], [3e38, 3e38]])
    for (const k of [1e-6, 0.01, 0.3, 0.5, 0.75, 1]) {
      const r = k * Math.min(hx, hy), out = clipCorner(c, r, hx, hy);
      assert.ok(out.length >= 2 && out.length <= c.length + 2, `${out.length} points for r ${r} in ${hx}x${hy}`);
      assert.ok(out.every(([x, y]) => x <= hx * (1 + 1e-12) && y <= hy * (1 + 1e-12)));
    }
});

test('compose end to end with stream extremes: smooth is -1 or 0, radii within half, and every shape draws', () => {
  const s = new Scene();
  s.size = [400, 800];
  const node = (id, rect, more) => [{ op: OP.NODE, id, kind: KIND.LAYER, ctx: 1 }, { op: OP.PROPS, id, props: {
    bounds: [0, 0, rect[2], rect[3]], position: [rect[0] + rect[2] / 2, rect[1] + rect[3] / 2], anchor: [0.5, 0.5],
    background: { space: 0, r: 1, g: 0, b: 0, a: 1 }, ...more } }];
  const big = 3.4e38, kids = [];
  const cases = [
    [[10, 10, 1e-30, 1e-30], { corners: { radius: big, curve: 1 } }],
    [[10, 40, 120, 52], { corners: { radii: [big, big, 26, 26, 0, 0, 0, 0], curve: 1 }, border: { width: 2, color: { space: 0, r: 0, g: 0, b: 0, a: 1 } } }],
    [[10, 120, 80, 32], { corners: { radius: 1e6, curve: 1 }, flags: 2 }],
    [[10, 200, 120, 120], { corners: { radius: 60, curve: 1 }, flags: 2, border: { width: 1e6, color: { space: 0, r: 0, g: 0, b: 0, a: 1 } } }],
    [[10, 340, 3e38, 40], { corners: { radius: big, curve: 0 } }],
  ];
  const ops = [{ op: OP.CTX, ctx: 1, root: 1 }, ...node(1, [0, 0, 400, 800], {})];
  cases.forEach(([rect, more], i) => { ops.push(...node(2 + i, rect, more)); kids.push(2 + i); });
  ops.push(...node(20, [2, 2, 20, 20], { corners: { radius: big, curve: 1 } }), { op: OP.KIDS, id: 4, kids: [20] });   // inside a continuous clip
  ops.push({ op: OP.KIDS, id: 1, kids });
  s.apply(decodeMessage(encodeMessage({ tag: TAG.SNAPSHOT, seq: 1, media: 0, display: 1, ops }).subarray(4)));
  const quads = [];
  const walk = items => { for (const i of items) { if (i.t === 'quad') quads.push(i); if (i.items) walk(i.items); if (i.mask) walk(i.mask); } };
  walk(compose(s, 0, { scale: 3 }).items);
  assert.ok(quads.length >= 5, `${quads.length} quads`);
  const f32 = v => Math.fround(v);
  for (const q of quads) {
    const f = q.inst;
    assert.equal(f.length, STRIDE);
    const shapes = [[f.subarray(I.RECT, I.RECT + 4), f.subarray(I.RADII, I.RADII + 4), f[I.SMOOTH]]];
    for (let c = 0; c < f[I.NCLIP]; c++) {
      const o = I.CLIPS + c * I.CLIP_STRIDE;
      shapes.push([f.subarray(o + 9, o + 13), f.subarray(o + 13, o + 17), f[o + 17]]);
    }
    for (const [rect, radii, smooth] of shapes) {
      assert.ok(smooth === -1 || smooth === 0, `smooth ${smooth}`);
      const half = f32(Math.min(rect[2], rect[3]) / 2);
      for (const r of radii) assert.ok(r >= 0 && r <= half * (1 + 1e-6), `radius ${r} over half ${half} of ${[...rect]}`);
      const { pts } = outline([...rect], [...radii], smooth);
      assert.ok(pts.length <= MAXPTS);
    }
  }
});
