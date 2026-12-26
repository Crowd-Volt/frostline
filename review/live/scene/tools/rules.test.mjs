// The viewer's own rules, under node's runner: node --test review/live/scene/tools/rules.test.mjs
// (the check runners have no node: run it beside a change to these files; the PR names the run).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { ANIM_KIND, CALC, FILL, FormatError, GRAVITY, IMG_FORMAT, OP, TAG, decodeMessage, encodeMessage } from '../fls1.js';
import { KEY, phase, prepare, progress, sample, spring } from '../anim.js';
import { DEVICE_TAPS, Drawer, IMAGE_BYTES, Images, deviceTaps, imageSize, reduction, samples, whole as wholeImage } from '../draw.js';
import { BACKLOG, Clock, HEARD_S, INLINE_BYTES, MISSED_S, Session } from '../scene.js';
import { FIRST_DRAW_MS, PINGS_LOST, PING_MS, STARTS, START_MS, Watchdog, sceneRenderer } from '../renderer.js';
import { SIZES, Size, CALM_S, FIDGET_S, MOVE_MS, BACKOFF_FIRST_MS, BACKOFF_MAX_MS, BACKOFF_MS, Backoff, HOLD_MS, MEDIA_MOST, SLOW_MS, Tile, pictureMedia, GRACE_MS, HOLD_LEAST_MS, COLD_MOST_MS, LAG_MS } from '../tile.js';
import { FIRST, WARM } from '../warm.js';
import { Budget, COST, DRAW_BUDGET } from '../budget.js';
import { PAD_BLOCK, PAD_MOST, padded } from '../compose.js';

const NOPATH = '0'.repeat(32);
const commit = anim => encodeMessage({ tag: TAG.COMMIT, seq: 1, media: 0, ops: [{ op: OP.ANIM, id: 1, key: 'k', anim }] }).subarray(4);
const decodeAnim = anim => decodeMessage(commit(anim)).ops[0].anim;
const base = { begin: 0, duration: 1, speed: 1, fill: FILL.BOTH, keyPath: 'opacity' };
const springAnim = s => ({ ...base, kind: ANIM_KIND.SPRING, from: [0], to: [1], tf: null, spring: { velocity: 0, settling: 1, ...s } });
const keyframes = (values, keyTimes, tfs) => ({ ...base, kind: ANIM_KIND.KEYFRAME, calc: CALC.LINEAR, values: values.map(v => [v]), keyTimes, tfs, path: NOPATH });

test('a spring with damping 0 is accepted, stays finite, and mass or stiffness 0 is refused', () => {
  const a = decodeAnim(springAnim({ mass: 1, stiffness: 100, damping: 0 }));
  assert.equal(a.spring.damping, 0);
  for (const t of [0.01, 0.5, 1, 10, 1e6]) assert.ok(Number.isFinite(spring(a.spring, t)), `t ${t}`);
  assert.throws(() => decodeAnim(springAnim({ mass: 0, stiffness: 100, damping: 1 })), FormatError);
  assert.throws(() => decodeAnim(springAnim({ mass: 1, stiffness: 0, damping: 1 })), FormatError);
  assert.throws(() => decodeAnim(springAnim({ mass: 1, stiffness: 1, damping: 1e-45 })), FormatError);   // subnormal
  assert.equal(spring({ mass: 1, stiffness: 1, damping: -1 }, 1), 1);   // still unevaluable: at rest, never NaN
});

test('a duration of forever (an infinite one on the device) holds the start value and never asks for a redraw', () => {
  // FLS1 5.4: the tap sends Core Animation's HUGE_VAL duration as 1e38, as it sends an endless repeat
  const held = decodeAnim({ ...base, kind: ANIM_KIND.BASIC, begin: 447.79, duration: 1e38, from: [0.5], to: [1], tf: null });
  assert.equal(held.duration, Math.fround(1e38));
  for (const t of [447.79, 448, 500, 1e6]) {
    assert.equal(sample([prepare(held)], [1], t)[0], 0.5, `t ${t}`);
    assert.deepEqual(phase(held, t), { moving: false, next: Infinity });
    assert.ok(progress(held, t).p < 1e-30);
  }
  assert.deepEqual(phase(held, 400), { moving: false, next: 447.79 });   // before it begins: its start is the next change
  // a repeatDuration short of forever still ends it: the page wakes at its end, and then it is gone
  const bounded = decodeAnim({ ...base, kind: ANIM_KIND.BASIC, begin: 100, duration: 1e38, repeatDuration: 2, from: [0.5], to: [1], tf: null, fill: FILL.NONE, flags: 0 });
  assert.deepEqual(phase(bounded, 101), { moving: false, next: 102 });
  assert.equal(progress(bounded, 103), null);
  assert.deepEqual(phase(bounded, 103), { moving: false, next: Infinity });
  // a duration short of forever still moves, and ends
  const once = decodeAnim({ ...base, kind: ANIM_KIND.BASIC, begin: 447.79, duration: 0.25, from: [0.5], to: [1], tf: null });
  assert.deepEqual(phase(once, 447.8), { moving: true, next: 447.79 + 0.25 });
});

test('key-time and timing-function counts are not the wire\'s to refuse; key times out of order are', () => {
  assert.doesNotThrow(() => decodeAnim(keyframes([0, 1, 2], [0, 1], [])));
  assert.doesNotThrow(() => decodeAnim(keyframes([0, 1, 2], [], [[0.4, 0, 0.6, 1]])));
  assert.throws(() => decodeAnim(keyframes([0, 1, 2], [0, 0.6, 0.5], [])), FormatError);
  assert.throws(() => decodeAnim(keyframes([0, 1], [0, 1.5], [])), FormatError);
  assert.throws(() => decodeAnim(keyframes([0, 1], [], [[1.5, 0, 0.5, 1]])), FormatError);   // cubic x out of [0,1]
});

test('key times count only when one per value, timing functions only when one per interval', () => {
  const at = (a, t) => sample([prepare(decodeAnim(a))], [0], t)[0];
  // 3 values, 2 key times: even spacing (value 1 at the middle)
  assert.ok(Math.abs(at(keyframes([0, 1, 2], [0, 0.9], []), 0.5) - 1) < 1e-6);
  // 3 values, 3 key times: used (value 1 at 0.9)
  assert.ok(Math.abs(at(keyframes([0, 1, 2], [0, 0.9, 1], []), 0.9) - 1) < 1e-6);
  // 3 values, 1 timing function: linear
  assert.ok(Math.abs(at(keyframes([0, 1, 2], [], [[0.9, 0, 1, 0.1]]), 0.25) - 0.5) < 1e-6);
  // 3 values, 2 timing functions: used (ease-in, slow start)
  assert.ok(at(keyframes([0, 1, 2], [], [[0.9, 0, 1, 0.1], [0.9, 0, 1, 0.1]]), 0.25) < 0.3);
});

// A CanvasKit stand-in: images are their claimed sizes, nothing is drawn.
function fakeCK() {
  const ck = { made: 0, live: 0 };
  ck.MakeImageFromEncoded = b => {
    const wh = imageSize(b);
    if (!wh) return null;
    ck.made++; ck.live++;
    const img = { width: () => wh[0], height: () => wh[1], delete: () => { ck.live--; }, makeCopyWithDefaultMipmaps: () => null };
    return img;
  };
  return ck;
}
function png(w, h) {
  const b = new Uint8Array(33);
  b.set([0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0, 0, 0, 13, 73, 72, 68, 82]);
  new DataView(b.buffer).setUint32(16, w); new DataView(b.buffer).setUint32(20, h);
  return b;
}

test('an area reduction averages each pixel\'s footprint, texels in part by their share, by alpha, inside the contents rect', () => {
  const ck = { ColorType: {}, AlphaType: {}, ColorSpace: {}, MakeImage: (info, data) => ({ width: () => info.width, height: () => info.height, data, delete() {} }) };
  const im = new Images(ck), red = [0, 50, 100, 150, 200], alpha = [255, 255, 255, 255, 255];
  const texels = (r, a) => ({ width: () => r.length, height: () => 1, delete() {},
    readPixels: (x, y, info) => Uint8Array.from(r.slice(x, x + info.width).flatMap((v, i) => [v, 0, 0, a[x + i]])) });
  const budget = { spent: 0, limit: 1e9, charge(n) { this.spent += n; } };
  const reds = o => [...o.data].filter((_, i) => i % 4 === 0);
  im.map.set('h', texels(red, alpha));
  assert.deepEqual(reds(im.areaReduced('h', [0, 0, 5, 1], 2, 1, 0, 0, [0, 0, 2, 1], budget)), [40, 160]);
  // half a pixel in: the edge pixels hold only the texels they cover
  assert.deepEqual(reds(im.areaReduced('h', [0, 0, 5, 1], 2, 1, 0.5, 0, [0, 0, 3, 1], budget)), [10, 100, 190]);
  // only the columns asked for; and the contents rect ends at texel 4: the fifth never counts
  assert.deepEqual(reds(im.areaReduced('h', [0, 0, 5, 1], 2, 1, 0.5, 0, [1, 0, 2, 1], budget)), [100]);
  assert.deepEqual(reds(im.areaReduced('h', [0, 0, 4, 1], 2, 1, 0.5, 0, [0, 0, 3, 1], budget)), [0, 75, 150]);
  // a clear texel adds no colour
  im.map.set('a', texels(red, [255, 255, 0, 255, 255]));
  const o = im.areaReduced('a', [0, 0, 4, 1], 2, 1, 0, 0, [0, 0, 2, 1], budget);
  assert.deepEqual([o.data[4], o.data[7]], [150, 128]);
  // a full budget: not made in this draw
  assert.equal(im.areaReduced('h', [0, 0, 5, 1], 3, 1, 0, 0, [0, 0, 3, 1], { spent: 1, limit: 1, charge() {} }), undefined);
});

test('the device takes floor(ratio + 0.5) samples per pixel: 2.5 is 3, not Python\'s round-half-even 2', () => {
  assert.deepEqual([0.5, 1, 1.4999, 1.5, 2, 2.4999, 2.5, 3, 3.4999, 3.5].map(samples), [1, 1, 1, 2, 2, 2, 3, 3, 3, 4]);
  const at = taps => taps.map(sp => sp.filter((_, i) => i % 2 === 0));
  // 2:1, two samples per pixel at its quarter points: the nearest texels 0,1 and 2,3
  assert.deepEqual(at(deviceTaps(2, 0, 0, 4, 2, 0, 0, 4)), [[0, 1], [2, 3]]);
  // 2.5:1, three samples per pixel (at 0.42, 1.25, 2.08 and 2.92, 3.75, 4.58 texels)
  assert.deepEqual(at(deviceTaps(2, 0, 0, 5, 2.5, 0, 0, 5)), [[0, 1, 2], [2, 3, 4]]);
  assert.deepEqual(deviceTaps(1, 0, 0, 5, 2.5, 0, 0, 5)[0].filter((_, i) => i % 2 === 1), [1 / 3, 1 / 3, 1 / 3]);
  // just under 2.5: two
  assert.deepEqual(at(deviceTaps(1, 0, 0, 5, 2.4999, 0, 0, 5)), [[0, 1]]);
  // 1.4:1, one: bilinear at the pixel's centre (0.7 texels in: 0.8 of texel 0, 0.2 of texel 1)
  const [b] = deviceTaps(1, 0, 0, 7, 1.4, 0, 0, 7);
  assert.deepEqual([b[0], b[2]], [0, 1]); assert.ok(Math.abs(b[1] - 0.8) < 1e-9 && Math.abs(b[3] - 0.2) < 1e-9);
  // a tap past the part takes its edge texel: half a pixel in, the first sample of 2:1 falls before texel 0
  assert.deepEqual(at(deviceTaps(1, 0, 0, 4, 2, 0.5, 0, 4)), [[0, 0]]);
  assert.deepEqual(at(deviceTaps(1, 2, 0, 4, 2, 0, 0, 4)), [[3, 3]]);
});

test('which reduction an image takes: device sampling only for a whole, upright RGBA image reduced 1.25 to 3.5', () => {
  const I3 = [1, 0, 0, 0, 1, 0, 0, 0, 1], rect = [10, 20, 100, 50], nine = [10, 20, 110, 70], uv = [0, 0, 1, 1];
  const path = (iw, ih, o = {}) => reduction(o.H ?? I3, rect, o.uv ?? uv, o.nine ?? nine, iw, ih, o.a8 ?? false);
  assert.equal(path(125, 63), 'device');                    // 1.25 x 1.26
  assert.equal(path(250, 125), 'device');                   // 2.5: three samples
  assert.equal(path(349, 174), 'device');                   // 3.49
  assert.equal(path(350, 175), 'area');                     // 3.5: past what was fitted
  assert.equal(path(250, 175), 'area');                     // 2.5 across, exactly 3.5 down
  assert.equal(path(350, 125), 'area');                     // exactly 3.5 across
  assert.equal(path(800, 400), 'area');                     // 8
  assert.equal(path(124, 62), null);                        // under 1.25: Skia's filter
  assert.equal(path(60, 30), null);                         // enlarged
  assert.equal(path(250, 50), null);                        // one axis 1:1
  assert.equal(path(250, 400), 'area');                     // one axis 2.5, the other 8: not both in the fitted range
  assert.equal(path(250, 125, { a8: true }), 'area');       // A8 masks (symbols) keep the area reduction
  assert.equal(path(240, 125, { uv: [0, 0, 0.5, 1] }), null);   // half the image: 1.2 x 2.5, under 1.25 on x
  assert.equal(path(500, 125, { uv: [0, 0, 0.5, 1] }), 'device');   // a part, both axes 2.5
  // not upright, not whole: neither
  const r = Math.SQRT1_2;
  assert.equal(path(250, 125, { H: [r, -r, 0, r, r, 0, 0, 0, 1] }), null);            // rotated
  assert.equal(path(250, 125, { H: [1, 0.2, 0, 0, 1, 0, 0, 0, 1] }), null);           // skewed
  assert.equal(path(250, 125, { H: [1, 0, 0, 0, 1, 0, 0.001, 0, 1] }), null);         // perspective
  assert.equal(path(250, 125, { H: [-1, 0, 0, 0, 1, 0, 0, 0, 1] }), null);            // mirrored
  assert.equal(path(250, 125, { H: [0, 0, 0, 0, 1, 0, 0, 0, 1] }), null);             // scaled to nothing across
  assert.equal(path(250, 125, { H: [1, 0, 0, 0, 0, 0, 0, 0, 1] }), null);             // scaled to nothing down
  assert.equal(path(250, 125, { uv: [0, 1, 1, 0] }), null);                           // flipped contents
  assert.equal(path(250, 125, { nine: [20, 30, 100, 60] }), null);                    // a nine-part
  assert.equal(path(125, 63, { H: [0.5, 0, 3, 0, 0.5, 4, 0, 0, 1] }), 'device');     // scaled 0.5 and moved: 2.5
});

test('the device reduction takes nearest samples, and bilinear at n = 1, where the area reduction averages', () => {
  const ck = { ColorType: {}, AlphaType: {}, ColorSpace: {}, MakeImage: (info, data) => ({ width: () => info.width, height: () => info.height, data, delete() {} }) };
  const im = new Images(ck), budget = { spent: 0, limit: 1e9, charge(n) { this.spent += n; } };
  // two equal rows, drawn into one: 2:1 down, so both axes are in the device kind's range
  const texels = r => ({ width: () => r.length, height: () => 2, delete() {},
    readPixels: (x, y, info) => Uint8Array.from(Array.from({ length: info.height }, () => r.slice(x, x + info.width).flatMap(v => [v, 0, 0, 255])).flat()) });
  const reds = o => [...o.data].filter((_, i) => i % 4 === 0);
  im.map.set('h', texels([0, 50, 100, 150, 200]));
  // 2.5:1: three samples each (texels 0,1,2 and 2,3,4); area weighs the shared texel by half
  assert.deepEqual(reds(im.areaReduced('h', [0, 0, 5, 2], 2, 1, 0, 0, [0, 0, 2, 1], budget, 'device')), [50, 150]);
  assert.deepEqual(reds(im.areaReduced('h', [0, 0, 5, 2], 2, 1, 0, 0, [0, 0, 2, 1], budget)), [40, 160]);
  // 1.25:1: bilinear at 0.125 and 1.375 texels
  im.map.set('k', texels([0, 80, 160, 240, 255]));
  assert.deepEqual(reds(im.areaReduced('k', [0, 0, 5, 2], 4, 1, 0, 0, [0, 0, 2, 1], budget, 'device')), [10, 110]);
  // only the columns asked for read the same taps: column 1 alone
  assert.deepEqual(reds(im.areaReduced('k', [0, 0, 5, 2], 4, 1, 0, 0, [1, 0, 2, 1], budget, 'device')), [110]);
});

test('an A8 image keeps the area reduction: image() passes its format on to area()', () => {
  const d = Object.create(Drawer.prototype), seen = [];
  d.CK = { Color4f: (...a) => a, ColorFilter: { MakeBlend: () => ({ delete() {} }) }, BlendMode: {}, ClipOp: {} };
  d.canvas = { clipPath() {} }; d.paint = { setColor() {}, setColorFilter() {} };
  d.exact = () => false; d.area = (...a) => { seen.push(a[8]); return true; };
  const img = { width: () => 250, height: () => 125 };
  for (const a8 of [true, false]) d.image(new Float32Array(256), [1, 0, 0, 0, 1, 0, 0, 0, 1], 'h', img, [0, 0, 100, 50], [0, 0, 0, 0], null, [1, 1, 1, 1], 1, a8);
  assert.deepEqual(seen, [true, false]);
});

// a seeded source for the hostile cases below: the same cases on every run
function seeded(seed) { return () => { seed = (seed + 0x6d2b79f5) | 0; let t = Math.imul(seed ^ (seed >>> 15), 1 | seed); t ^= t + Math.imul(t ^ (t >>> 7), 61 | t); return ((t ^ (t >>> 14)) >>> 0) / 4294967296; }; }

test('the device taps stay inside the texels read, weigh 1 in all, and take at most DEVICE_TAPS samples whatever the ratio', () => {
  const rand = seeded(3382), rnd = (a, b) => a + rand() * (b - a);
  for (let it = 0; it < 20000; it++) {   // as areaReduced calls it (a seeded fuzz)
    const W = Math.floor(rnd(1, 3000)), u0 = rand() < .3 ? 0 : rnd(0, W - 1), u1 = rand() < .3 ? W : rnd(u0 + 1e-3, W);
    const dw = (u1 - u0) / rnd(1.25, 3.5), ox = rand(), sx = (u1 - u0) / dw;
    const c0 = Math.floor(rnd(-5, dw + 5)), c1 = c0 + Math.floor(rnd(1, 70));
    const tx0 = Math.max(0, Math.floor(u0), Math.floor(u0 + (c0 - ox) * sx) - 1), tx1 = Math.min(W, Math.ceil(u1), Math.ceil(u0 + (c1 - ox) * sx) + 1);
    if (!(tx1 > tx0)) continue;
    for (const sp of deviceTaps(c1 - c0, c0, u0, u1, sx, ox, tx0, tx1)) {
      let sum = 0;
      for (let k = 0; k < sp.length; k += 2) { assert.ok(Number.isInteger(sp[k]) && sp[k] >= tx0 && sp[k] < tx1); sum += sp[k + 1]; }
      assert.ok(Math.abs(sum - 1) < 1e-9 && sp.length <= 2 * DEVICE_TAPS);
    }
  }
  // called directly with a 100:1 part, or 1e30:1: four samples a pixel, no more
  for (const s of [100, 1e30]) assert.deepEqual(deviceTaps(2, 0, 0, 200, s, 0, 0, 200).map(sp => sp.length), [8, 8]);
});

test('areaReduced refuses the device kind out of its range and never reads past the pixels read back', () => {
  const ck = { ColorType: {}, AlphaType: {}, ColorSpace: {}, MakeImage: (info, data) => ({ width: () => info.width, height: () => info.height, data, delete() {} }) };
  const guard = n => new Proxy(new Uint8Array(n).fill(200), { get(t, p) {
    if (typeof p === 'string' && /^-?\d+$/.test(p)) { const i = +p; if (i < 0 || i >= n) throw new Error(`index ${i} of ${n}`); return t[i]; }
    const v = t[p]; return typeof v === 'function' ? v.bind(t) : v; } });
  const img = (W, H) => ({ width: () => W, height: () => H, delete() {}, readPixels: (x, y, info) => {
    assert.ok(x >= 0 && y >= 0 && x + info.width <= W && y + info.height <= H); return guard(info.width * info.height * 4); } });
  const im = new Images(ck), budget = { spent: 0, limit: 1e15, charge(n) { this.spent += n; } };
  // a 100:1 part asked for as 'device': refused (the caller draws it as before); as 'area' it is made
  im.map.set('big', img(400, 4));
  assert.equal(im.areaReduced('big', [0, 0, 400, 4], 4, 4, 0, 0, [0, 0, 4, 4], budget, 'device'), null);
  assert.ok(im.areaReduced('big', [0, 0, 400, 4], 4, 4, 0, 0, [0, 0, 4, 4], budget, 'area'));
  const rand = seeded(1218), rnd = (a, b) => a + rand() * (b - a);
  const bad = [NaN, Infinity, -Infinity, -0, 0, -1, 1e-300, 1e300, Number.MIN_VALUE], cases = [];
  for (let it = 0; it < 1500; it++) {   // hostile parts, sizes, phases and columns (seeded)
    const W = Math.floor(rnd(1, 600)), H = Math.floor(rnd(1, 600)), u0 = rnd(-50, W + 50), v0 = rnd(-50, H + 50);
    const c0 = Math.floor(rnd(-70, 300)), r0 = Math.floor(rnd(-70, 300));
    cases.push([W, H, [u0, v0, u0 + rnd(-5, W), v0 + rnd(-5, H)], rnd(-2, 300), rnd(-2, 300), rnd(-0.5, 1.5), rnd(-0.5, 1.5),
      [c0, r0, c0 + Math.floor(rnd(0, 64)), r0 + Math.floor(rnd(0, 64))]]);
  }
  for (const v of bad) cases.push([10, 10, [0, 0, v, 10], 4, 4, 0, 0, [0, 0, 4, 4]], [10, 10, [0, 0, 10, 10], v, 4, 0, 0, [0, 0, 4, 4]], [10, 10, [0, 0, 10, 10], 4, 4, v, 0, [0, 0, 4, 4]]);
  cases.forEach(([W, H, part, dw, dh, ox, oy, box], i) => {
    im.map.set('h' + i, img(W, H));
    for (const kind of ['device', 'area']) im.areaReduced('h' + i, part, dw, dh, ox, oy, box, budget, kind);
  });
});

test('images are sized from what the edge sends: a PNG, its JPEG photos and its lossless WebPs', () => {
  // a JPEG as Go's encoder writes one: SOI, DQT, then the frame header (SOF0: length, precision, height, width)
  const jpeg = (w, h, sof = 0xc0) => Uint8Array.of(0xff, 0xd8, 0xff, 0xdb, 0, 4, 0, 0, 0xff, sof, 0, 11, 8, h >> 8, h & 255, w >> 8, w & 255, 1, 1, 0x11, 0,
    0xff, 0xda, 0, 2, 0xff, 0xd9);
  assert.deepEqual(imageSize(jpeg(828, 552)), [828, 552]);
  assert.deepEqual(imageSize(jpeg(300, 4000, 0xc2)), [300, 4000]);         // progressive
  assert.equal(imageSize(jpeg(300, 200, 0xc4)), null);                     // a table, then the scan: no frame header
  assert.equal(imageSize(jpeg(0, 200)), null);
  assert.equal(imageSize(jpeg(828, 552).subarray(0, 14)), null);           // cut short
  // a lossless WebP: RIFF, WEBP, the VP8L chunk, its signature and 14 bits each of width - 1 and height - 1
  const webp = (w, h, sig = 0x2f, chunk = 'VP8L') => {
    const b = new Uint8Array(30), bits = (w - 1) | ((h - 1) << 14);
    b.set([...'RIFF'].map(c => c.charCodeAt(0)), 0); b.set([...'WEBP'].map(c => c.charCodeAt(0)), 8);
    b.set([...chunk].map(c => c.charCodeAt(0)), 12); b[20] = sig;
    b[21] = bits & 255; b[22] = (bits >>> 8) & 255; b[23] = (bits >>> 16) & 255; b[24] = (bits >>> 24) & 255;
    return b;
  };
  assert.deepEqual(imageSize(webp(1206, 2622)), [1206, 2622]);
  assert.deepEqual(imageSize(webp(16384, 1)), [16384, 1]);
  assert.equal(imageSize(webp(10, 10, 0x2e)), null);
  assert.equal(imageSize(webp(10, 10, 0x2f, 'VP8 ')), null);                // lossy: the edge never sends one
  assert.equal(imageSize(webp(10, 10).subarray(0, 24)), null);
  const im = new Images(fakeCK(), 4 * 1000 * 1000, 100);
  assert.ok(im.put('j', jpeg(400, 300)) && im.put('w', webp(400, 300)));   // before, both were refused as of no size
});

test('PNGs are kept within their cap, decoded when drawn, and decoded pixels stay within their budget', () => {
  const ck = fakeCK(), im = new Images(ck, 4 * 1000 * 1000, 100);   // ~ 2.25 decoded 600x600 images (with mipmaps)
  assert.deepEqual(imageSize(png(600, 600)), [600, 600]);
  assert.equal(imageSize(Uint8Array.of(1, 2, 3)), null);
  assert.ok(im.put('a', png(600, 600)) && im.put('b', png(600, 600)) && im.put('c', png(600, 600)));
  assert.equal(ck.made, 0);             // nothing is decoded before it is drawn
  assert.ok(im.get('a') && im.get('b'));
  im.get('a');                          // a drawn since: b goes first
  assert.ok(im.get('c'));
  assert.deepEqual([...im.map.keys()], ['a', 'c']);
  assert.ok(im.bytes <= im.budget);
  assert.ok(im.get('b'));               // drawn again: decoded again
  assert.equal(ck.made, 4);
  assert.equal(im.put('huge', png(4096, 4096)), false);   // past the budget alone: refused from its header
  assert.equal(im.put('junk', Uint8Array.of(1, 2, 3)), false);
  assert.equal(im.put('d', png(600, 600)), false);        // past the PNG cap (100 bytes, 3 held)
  im.keep(new Set(['c']));
  assert.ok(!im.get('a') && im.get('c'));
  assert.equal(ck.live, 1);
  assert.equal(im.encodedBytes, 33);
  assert.ok(IMAGE_BYTES >= 64 << 20);
});

test('a live session ignores inline IMAGE and TILE; an inline one caps their bytes and a SNAPSHOT clears them', () => {
  const img = (hash, n) => ({ tag: TAG.IMAGE, hash, format: 0, w: 1, h: 1, bytes: new Uint8Array(n) });
  const live = new Session();
  live.receive(img('a', 10));
  assert.equal(live.scene.images.size, 0);
  const s = new Session({ inline: true });
  s.receive(img('a', INLINE_BYTES - 10));
  s.receive(img('b', 100));
  assert.equal(s.scene.images.size, 1);
  assert.equal(s.errors, 1);
  s.receive({ tag: TAG.SNAPSHOT, seq: 1, media: 0, display: 1, ops: [] });
  assert.equal(s.scene.images.size, 0);
  assert.equal(s.scene.inlineBytes, 0);
});

// A worker's surroundings for a Tile, by hand: its frames run when asked, its clock is set, its surface counts flushes.
function fakeHost() {
  const h = { t: 0, frames: [], timers: [], told: [], gpu: true,
    frame: f => h.frames.push(f), later: (f, ms) => { h.timers.push({ f, at: h.t + ms }); return h.timers.length; }, cancel: n => { if (n) h.timers[n - 1] = null; },
    now: () => h.t, state: s => h.told.push(s), surface: () => ({ canvas: {}, flush() {}, done: () => h.gpu, delete() {} }) };
  h.run = () => { for (const f of h.frames.splice(0)) f(); };
  return h;
}

test('a tile holds early images within its cap, keeps only what a checkpoint names, and past the cap keeps to pictures', () => {
  const r = new Tile(fakeHost());
  const body = n => new Uint8Array(n);
  r.accept({ source: 'scene', img: 'a' }, body(1000));
  r.accept({ source: 'scene', img: 'b' }, body(2000));
  assert.equal(r.stats().early, 3000);
  r.accept({ source: 'scene', keep: ['b'] }, new Uint8Array());
  assert.equal(r.stats().early, 2000);
  r.accept({ source: 'scene', img: 'c' }, body(64 << 20));
  assert.equal(r.stats().early, 0);
  assert.equal(r.stats().off, true);
  r.accept({ source: 'scene', img: 'd' }, body(10));
  assert.equal(r.stats().early, 0);       // ignored from now on
});

test('while anything is cut, the scene is drawn at the newest picture\'s render time, never back, and not past HOLD_MS (item I)', () => {
  const r = new Tile(fakeHost());
  const cut = share => { r.counter.cut = share; };
  r.accept({ source: 'frames' }, new Uint8Array(4));                 // an older core: no capture time, nothing is held
  cut(0.3);
  assert.equal(r.drawTime(10.2), 10.2);
  assert.equal(r.held, false);
  r.drawnAt = null;
  r.accept({ source: 'frames', media: 10.0 }, new Uint8Array(4));
  assert.equal(r.drawTime(10.12), 10.0);                               // held to the picture
  assert.equal(r.held, true);
  r.accept({ source: 'frames', media: 10.1 }, new Uint8Array(4));
  assert.equal(r.drawTime(10.24), 10.1);                               // and moves on with the next one
  r.accept({ source: 'frames', media: 9.9 }, new Uint8Array(4));     // an older picture never takes the scene back
  assert.equal(r.drawTime(10.245), 10.1);
  assert.ok(Math.abs(r.drawTime(10.3) - 10.3 + LAG_MS / 1000) < 1e-9);  // pictures that are late: this far behind, and it goes on
  r.accept({ source: 'frames', media: 10.2 }, new Uint8Array(4));
  cut(0);
  assert.equal(r.drawTime(10.35), 10.35);                              // nothing cut: the scene's own clock
  assert.equal(r.held, false);
  cut(0.3);
  r.accept({ source: 'frames', media: 10.4 }, new Uint8Array(4));
  assert.equal(r.drawTime(10.4 + HOLD_MS / 1000 + 0.01), 10.4 + HOLD_MS / 1000 + 0.01);   // pictures stopped: no hold
  r.counter.cut = 0.1; r.drawnAt = null;                             // an image not here yet is cut from the picture too, and counts as cut (Drawer.cut)
  r.accept({ source: 'frames', media: 20 }, new Uint8Array(4));
  assert.equal(r.drawTime(20.1), 20);
});

test('a picture rendered ahead of the scene\'s clock holds nothing: the scene is never drawn past now (SEC-3460 F4)', () => {
  const r = new Tile(fakeHost());
  r.counter.cut = 0.3;
  r.accept({ source: 'frames', media: 10.2 + 1000 }, new Uint8Array(4));
  assert.equal(r.drawTime(10.2), 10.2);
  assert.equal(r.held, false);
  assert.equal(r.drawnAt, 10.2);                                       // and never-go-back is not set past now either
  r.accept({ source: 'frames', media: 10.25 }, new Uint8Array(4));
  assert.equal(r.drawTime(10.3), 10.25);
});

test('a held scene wakes by the hold\'s end, and a new picture while held draws it again (SEC-3460 F4)', () => {
  const { h, tile } = shownTile();
  tile.drawer = { draw: () => ({ over: false, waiting: 0, later: false, missing: 0, cut: 0.3, drawn: 1 }) };
  tile.sharp = false;                                                 // a screen that was cut before: nothing sharp to keep
  h.t += 2000; tile.schedule(); h.run();                              // a draw that cut something, 2 s in
  tile.stamp(tile.session.clock.now() - 0.05);                          // the picture is 50 ms behind the scene
  h.t += 16; tile.schedule(); h.run();
  assert.equal(tile.held, true);
  const timer = h.timers.at(-1);
  assert.ok(timer && timer.at - h.t > 0 && timer.at - h.t <= HOLD_MS, 'pictures that stop do not stall the held scene');
  timer.f(); h.run();
  assert.equal(h.frames.length, 0);
  h.run();
  const draws = tile.counter.draws;
  tile.stamp(tile.session.clock.now() - 0.02);                          // a newer picture while held: drawn at its time
  assert.equal(tile.dirty || h.frames.length > 0, true);
  h.run();
  assert.equal(tile.counter.draws, draws + 1);
  tile.stamp(tile.frameMedia);                                          // the same time again changes nothing
  assert.equal(h.frames.length, 0);
});

test('a picture\'s render time is taken only as a finite positive number', () => {
  for (const v of [undefined, null, '10', true, -1, 0, NaN, Infinity, 1e300, MEDIA_MOST]) assert.equal(pictureMedia(v), null, String(v));
  assert.equal(pictureMedia(716.25), 716.25);
  const r = new Tile(fakeHost());
  r.bitmap({ close() {} }, 12.5);
  assert.equal(r.frameMedia, 12.5);
  r.bitmap({ close() {} });
  assert.equal(r.frameMedia, null);
});

test('the pictures kept for a held motion are bounded in bytes too: the oldest goes onto the glass, and none that is there is let go', () => {
  const kept = (width, height, n) => {
    const r = new Tile(fakeHost()), closed = [];
    let glass = null;
    r.images = { setFrameBitmap: bm => { glass?.close(); glass = bm; return true; } };
    r.wait = {};
    for (let i = 0; i < n; i++) r.bitmap({ i, width, height, close() { closed.push(i); } }, 1 + i / 60);
    return [r.ring.map(p => p.bm.i), glass?.i ?? null, closed];
  };
  assert.deepEqual(kept(1206, 2622, 10), [[3, 4, 5, 6, 7, 8, 9], 2, [0, 1]]);   // seven of 12.6 MB are 88
  assert.deepEqual(kept(402, 874, 50), [Array.from({ length: 48 }, (_, i) => i + 2), 1, [0]]);
  assert.deepEqual(kept(9000, 9000, 2), [[1], 0, []]);   // one is always kept: it is the newest there is
});

// ---- filters and backdrops: the guest reader's rules (SEC-3271 F4, F5) ----------------------------------------------
import { BLEND_TABLE, FILTER_RULES, FILTER_TABLE } from '../fls1.js';
import { boundedBackdrop, boundedFilter } from '../compose.js';

const props = p => decodeMessage(encodeMessage({ tag: TAG.COMMIT, seq: 1, media: 0, ops: [{ op: OP.PROPS, id: 1, props: p }] }).subarray(4)).ops[0].props;
const filt = (type, params) => props({ filters: [{ type, params }] }).filters[0];
const I20 = [1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 1, 0];

test('every filter the guest ships decodes; anything else is refused whole', () => {
  assert.equal(filt('gaussianBlur', { inputRadius: 12, inputNormalizeEdges: 1 }).params.inputRadius, 12);
  assert.deepEqual(filt('colorMatrix', { inputColorMatrix: I20 }).params.inputColorMatrix.length, 20);
  assert.equal(filt('vibrantColorMatrix', { inputColorMatrix: I20, inputClamp: 1, inputClampPreserveHue: 0, inputBackdropAware: 1 }).params.inputClamp, 1);
  assert.equal(filt('colorBrightness', { inputAmount: -1e4 }).params.inputAmount, -1e4);
  const GLASS = { inputBlurRadius: 1.333, inputFaceColorMatrixBlack: 0.85, inputFaceColorMatrixWhite: 1.03,
    inputFaceColorMatrixSaturation: 1, inputFaceColorMatrixFillColor: [0.25, 0.25, 0.25, 0.25, 0], inputRefractionOpacity: 0.3,
    inputInnerRefractionAmount: -28, inputInnerRefractionHeight: 8.75, inputSDRShadowOpacity: 0.08, inputShadowRadius: 24,
    inputSDRHoldingToneWhite: 0.97, inputClamp: 1.07 };
  assert.deepEqual([...filt('glassBackground', GLASS).params.inputFaceColorMatrixFillColor].map(x => Math.round(x * 100) / 100), [0.25, 0.25, 0.25, 0.25, 0]);
  assert.equal(filt('glassBackground', {}).type, 'glassBackground');   // the reader may ship its type alone (shared)
  assert.equal(props({ compositingFilter: [{ type: 'multiplyBlendMode', params: {} }] }).compositingFilter[0].type, 'multiplyBlendMode');
  const refused = [
    ['an unknown type', () => filt('pixellate', {})],
    ['an unknown parameter', () => filt('gaussianBlur', { inputQuality: 1 })],
    ['another type\'s parameter', () => filt('colorSaturate', { inputRadius: 1 })],
    ['a vector where a scalar goes', () => filt('colorSaturate', { inputAmount: [1, 2] })],
    ['a matrix of 16', () => filt('colorMatrix', { inputColorMatrix: I20.slice(0, 16) })],
    ['a scalar where the matrix goes', () => filt('colorMatrix', { inputColorMatrix: 1 })],
    ['a value past 1e4', () => filt('colorBrightness', { inputAmount: 10001 })],
    ['a matrix value past -1e4', () => filt('colorMatrix', { inputColorMatrix: [...I20.slice(0, 19), -20000] })],
    ['a blur radius past 500', () => filt('gaussianBlur', { inputRadius: 500.5 })],
    ['a negative blur radius', () => filt('gaussianBlur', { inputRadius: -1 })],
    ['9 filters', () => props({ filters: Array(9).fill({ type: 'colorSaturate', params: { inputAmount: 1 } }) })],
    ['a compositing filter not in the blend table', () => props({ compositingFilter: [{ type: 'gaussianBlur', params: {} }] })],
    ['a compositing filter with a parameter', () => props({ compositingFilter: [{ type: 'xor', params: { inputAmount: 1 } }] })],
    ['an unknown background filter', () => props({ backgroundFilters: [{ type: 'pixellate', params: {} }] })],
    ['a glass input the reader leaves out', () => filt('glassBackground', { inputFaceOpacity: 1 })],
    ['a glass fill of 4', () => filt('glassBackground', { inputFaceColorMatrixFillColor: [1, 1, 1, 1] })],
    ['a glass fill as one value', () => filt('glassBackground', { inputFaceColorMatrixFillColor: 1 })],
    ['a glass value past 1e4', () => filt('glassBackground', { inputShadowRadius: 10001 })],
  ];
  for (const [why, f] of refused) assert.throws(f, FormatError, why);
  assert.equal(props({ filters: Array(8).fill({ type: 'colorSaturate', params: { inputAmount: 1 } }) }).filters.length, 8);
  assert.equal(FILTER_TABLE.length, 6);
  assert.ok(FILTER_TABLE.every(([, ps]) => ps.length <= FILTER_RULES.params));
  assert.equal(BLEND_TABLE.length, 25);
});

// a PROPS op whose filter carries the given (name, scalar) parameters in order: the writer cannot repeat a key
function rawFilterProps(type, params) {
  const enc = new TextEncoder(), out = [];
  const str = s => { const b = enc.encode(s); out.push(b.length, ...b); };   // vu length < 128
  const f32 = x => out.push(...new Uint8Array(Float32Array.of(x).buffer));
  out.push(TAG.COMMIT, 0, 0, 0, 1, ...new Uint8Array(8), 1, OP.PROPS, 1);
  const bit = 15;                         // the filters group
  let m = 2 ** bit; const vu = []; while (m >= 128) { vu.push((m & 127) | 128); m = Math.floor(m / 128); } vu.push(m);
  out.push(...vu, 1);
  str(type); out.push(params.length);
  for (const [k, v] of params) { str(k); out.push(0); f32(v); }
  return Uint8Array.from(out);
}

test('a parameter named twice, or named __proto__ / constructor, is refused and pollutes nothing', () => {
  assert.equal(decodeMessage(rawFilterProps('gaussianBlur', [['inputRadius', 3]])).ops[0].props.filters[0].params.inputRadius, 3);
  assert.throws(() => decodeMessage(rawFilterProps('gaussianBlur', [['inputRadius', 0], ['inputRadius', 70]])), /twice/);
  for (const name of ['__proto__', 'constructor', 'toString', 'hasOwnProperty']) {
    assert.throws(() => decodeMessage(rawFilterProps('gaussianBlur', [[name, 1]])), FormatError, name);
  }
  assert.equal({}.inputRadius, undefined);
  assert.equal(Object.prototype.polluted, undefined);
  const p = decodeMessage(rawFilterProps('gaussianBlur', [['inputRadius', 1]])).ops[0].props.filters[0].params;
  assert.equal(Object.getPrototypeOf(p), null);
});

test('a filter carries at most FILTER_RULES.params (12) parameters: 13 is refused for its count, before its names are read', () => {
  assert.equal(FILTER_RULES.params, 12);
  const names = ['inputBlurRadius', 'inputFaceColorMatrixBlack', 'inputFaceColorMatrixWhite', 'inputFaceColorMatrixSaturation',
    'inputRefractionOpacity', 'inputInnerRefractionAmount', 'inputInnerRefractionHeight', 'inputSDRShadowOpacity', 'inputShadowRadius',
    'inputSDRHoldingToneWhite', 'inputClamp'];
  const ok = decodeMessage(rawFilterProps('glassBackground', names.map(n => [n, 1]))).ops[0].props.filters[0];
  assert.equal(Object.keys(ok.params).length, 11);
  // 12: within the count, refused only for the name the table does not have
  assert.throws(() => decodeMessage(rawFilterProps('glassBackground', [...names, 'inputExtra'].map(n => [n, 1]))), /parameter inputExtra/);
  // 13: refused for the count, whatever the names
  assert.throws(() => decodeMessage(rawFilterProps('glassBackground', [...names, 'inputExtra', 'inputMore'].map(n => [n, 1]))), /params 13/);
});

test('a backdrop scale is in [1/256, 4] as the guest checks it, or the guest\'s placeholder for one it does not ship', () => {
  assert.equal(props({ backdrop: { group: 'g0123456789abcdef', scale: 0.25, flags: 1 } }).backdrop.scale, 0.25);
  assert.equal(props({ backdrop: { group: '', scale: 4, flags: 0 } }).backdrop.scale, 4);
  assert.equal(props({ backdrop: { group: '', scale: 1 / 256, flags: 0 } }).backdrop.scale, 1 / 256);
  assert.equal(props({ backdrop: { group: '', scale: 0, flags: 0 } }).backdrop.scale, 0);   // placeholder: tiled
  for (const scale of [4.5, -1, NaN, Infinity, 1.4e-45, 0.0039]) assert.throws(() => props({ backdrop: { group: '', scale, flags: 0 } }), FormatError, `scale ${scale}`);
  assert.throws(() => props({ backdrop: { group: 'g0123456789abcdef', scale: 0, flags: 0 } }), FormatError);
});

test('the drawer\'s bounds clamp blur, colour matrices and backdrop scale whatever a frame carried', () => {
  assert.equal(boundedFilter({ type: 'gaussianBlur', params: { inputRadius: 1e9 } }).params.inputRadius, FILTER_RULES.blurRadius);
  assert.equal(boundedFilter({ type: 'gaussianBlur', params: { inputRadius: NaN } }).params.inputRadius, 0);
  const m = boundedFilter({ type: 'colorMatrix', params: { inputColorMatrix: [...I20.slice(0, 19), -1e30] } }).params.inputColorMatrix;
  assert.equal(m[19], -FILTER_RULES.value);
  assert.deepEqual(boundedFilter({ type: 'colorMatrix', params: { inputColorMatrix: [1, 2] } }).params.inputColorMatrix, I20);
  assert.equal(boundedFilter({ type: 'colorBrightness', params: { inputAmount: -1e9 } }).params.inputAmount, -FILTER_RULES.value);
  assert.equal(boundedBackdrop({ group: '', scale: 1.4e-45, flags: 0 }).scale, 1 / 256);
  assert.equal(boundedBackdrop({ group: '', scale: 1e9, flags: 0 }).scale, FILTER_RULES.backdropScale);
});

test('a tool replaying an old recording gets the reader\'s answer to a broken list; the renderer refuses it', () => {
  const old = [
    rawFilterProps('glassBackground', [['inputRadius', 1]]),
    rawFilterProps('gaussianBlur', [['inputRadius', 3], ['inputQuality', 1]]),
    rawFilterProps('gaussianBlur', [['inputRadius', 900]]),
    rawFilterProps('gaussianBlur', [['inputRadius', 3], ['inputRadius', 4]]),
  ];
  for (const bytes of old) {
    assert.throws(() => decodeMessage(bytes), FormatError);
    const p = decodeMessage(bytes, { asReader: true }).ops[0].props;
    assert.deepEqual(p.filters, []);
    assert.deepEqual(p.unsupported, ['filters']);
  }
  const ok = decodeMessage(rawFilterProps('gaussianBlur', [['inputRadius', 3]]), { asReader: true }).ops[0].props;
  assert.equal(ok.filters[0].params.inputRadius, 3);
  assert.equal(ok.unsupported, undefined);
});

test('the guest reader\'s rules on main (SEC re-check N4): backdrop flags and group, source-over, spring ratio, 64 keyframes', () => {
  assert.equal(props({ backdrop: { group: 'g0123456789abcdef', scale: 1, flags: 1 } }).backdrop.flags, 1);
  assert.equal(props({ backdrop: { group: '', scale: 1, flags: 1 } }).backdrop.group, '');
  for (const [why, backdrop] of [['flags 3', { group: '', scale: 1, flags: 3 }], ['off in a group', { group: 'g0123456789abcdef', scale: 1, flags: 2 }], ['flags 255', { group: '', scale: 1, flags: 255 }],
    ['a group the reader did not hash', { group: 'blurGroup', scale: 1, flags: 0 }],
    ['upper-case hex', { group: 'g0123456789ABCDEF', scale: 1, flags: 0 }],
    ['one digit short', { group: 'g0123456789abcde', scale: 1, flags: 0 }],
    ['a group carrying a line', { group: '\n{"device":"beta"}\n', scale: 1, flags: 0 }]]) {
    assert.throws(() => props({ backdrop }), FormatError, why);
  }
  for (const type of ['normalBlendMode', 'sourceOver']) {
    assert.throws(() => props({ compositingFilter: [{ type, params: {} }] }), FormatError, type);
  }
  assert.doesNotThrow(() => decodeAnim(springAnim({ mass: 1, stiffness: 1e8, damping: 0 })));
  assert.throws(() => decodeAnim(springAnim({ mass: 1e-3, stiffness: 1e6, damping: 0 })), FormatError);   // ratio 1e9
  assert.throws(() => decodeAnim(springAnim({ mass: 1e6, stiffness: 0.5, damping: 0 })), FormatError);    // ratio 5e-7
  const n = k => Array.from({ length: k }, (_, i) => i);
  assert.doesNotThrow(() => decodeAnim(keyframes(n(64), n(64).map(() => 0), n(64).map(() => [0, 0, 1, 1]))));
  assert.throws(() => decodeAnim(keyframes([], [], [])), FormatError);
  assert.throws(() => decodeAnim(keyframes(n(65), [], [])), FormatError);
  assert.throws(() => decodeAnim(keyframes([0, 1], n(65).map(() => 0), [])), FormatError);
  assert.throws(() => decodeAnim(keyframes([0, 1], [], n(65).map(() => [0, 0, 1, 1]))), FormatError);
});

// ---- what the guest cannot ship costs only the part it says (scene_tap_qc.h, "Viewer tiling by reason") -------------------
import { CUTS, FILL as FILLS, I, RAMPS, SHADOW_SIGMA_PX_MAX, compose } from '../compose.js';
import { FLAG, KIND, LIMITS } from '../fls1.js';
import { Node, Scene } from '../scene.js';

test('"shadow" cuts the ring outside a node and "cornerRadii" its corner squares; the node draws; any other reason cuts it whole', () => {
  const red = { space: 0, r: 1, g: 0, b: 0, a: 1 };
  const node = (id, rect, unsupported) => [{ op: OP.NODE, id, kind: KIND.LAYER, ctx: 1 }, { op: OP.PROPS, id, props: {
    bounds: [0, 0, rect[2], rect[3]], position: [rect[0] + rect[2] / 2, rect[1] + rect[3] / 2], anchor: [0.5, 0.5],
    background: red, ...(unsupported ? { unsupported } : {}) } }];
  const draw = unsupported => {
    const s = new Scene();
    s.size = [400, 800];
    s.apply(decodeMessage(encodeMessage({ tag: TAG.SNAPSHOT, seq: 1, media: 0, display: 1, ops: [{ op: OP.CTX, ctx: 1, root: 1 },
      ...node(1, [0, 0, 400, 800], ['shadow']), ...node(2, [100, 300, 200, 100], unsupported),
      { op: OP.KIDS, id: 1, kids: [2] }] }).subarray(4)));
    const quads = compose(s, 0).items.filter(i => i.t === 'quad').map(i => ({ kind: i.inst[I.KIND], rect: [...i.inst.subarray(I.RECT, I.RECT + 4)] }));
    return { solid: quads.filter(q => q.kind === FILLS.SOLID).map(q => q.rect), cut: quads.filter(q => q.kind === FILLS.CUT).map(q => q.rect) };
  };
  // the app's own root carries the window's shadow: its ring is off the screen, so nothing is cut and everything draws
  assert.deepEqual(draw(null), { solid: [[0, 0, 400, 800], [0, 0, 200, 100]], cut: [] });
  const ring = draw(['shadow']);
  assert.equal(ring.solid.length, 2);
  assert.deepEqual(ring.cut, [[-64, -64, 328, 64], [-64, 100, 328, 64], [-64, 0, 64, 100], [200, 0, 64, 100]]);
  const corners = draw(['cornerRadii']);
  assert.equal(corners.solid.length, 2);
  assert.deepEqual(corners.cut, [[0, 0, 50, 50], [150, 0, 50, 50], [0, 50, 50, 50], [150, 50, 50, 50]]);
  assert.deepEqual(draw(['shadow', 'mask']), { solid: [[0, 0, 400, 800]], cut: [[0, 0, 200, 100]] });
});

test('a shadow draws under its layer: the rounded rect moved by the offset, its path when sent; one it cannot shape cuts the ring', () => {
  const red = { space: 0, r: 1, g: 0, b: 0, a: 1 }, half = { space: 0, r: 1, g: 0, b: 0, a: 0.5 };
  const path = { hash: 'ef'.repeat(16), verbs: new Uint8Array([0, 1, 1, 1, 4]), coords: new Float32Array([0, 0, 200, 0, 200, 100, 0, 100]) };
  const shadow = (p, opacity = 0.13) => ({ color: { space: 0, r: 0.125, g: 0.129, b: 0.133, a: 1 }, opacity, radius: 10, offset: [0, 2], path: p });
  const draw = (props, kind = KIND.LAYER) => {
    const s = new Scene();
    s.size = [400, 800];
    s.apply(decodeMessage(encodeMessage({ tag: TAG.SNAPSHOT, seq: 1, media: 0, display: 1, ops: [{ op: OP.PATH, path }, { op: OP.CTX, ctx: 1, root: 1 },
      { op: OP.NODE, id: 1, kind: KIND.LAYER, ctx: 1 }, { op: OP.PROPS, id: 1, props: { bounds: [0, 0, 400, 800], position: [200, 400], anchor: [0.5, 0.5], background: red } },
      { op: OP.NODE, id: 2, kind, ctx: 1 }, { op: OP.PROPS, id: 2, props: { bounds: [0, 0, 200, 100], position: [200, 350], anchor: [0.5, 0.5],
        cornerRadius: 10, ...props } }, { op: OP.KIDS, id: 1, kids: [2] }] }).subarray(4)));
    return compose(s, 0).items.filter(i => i.t === 'quad').map(i => ({ kind: i.inst[I.KIND], rect: [...i.inst.subarray(I.RECT, I.RECT + 4)],
      shape: [...i.inst.subarray(I.NINE, I.NINE + 4)], sigma: i.inst[I.BORDER], a: i.inst[I.COLOR + 3], mask: i.tex && i.tex.mask }));
  };
  // no path, an opaque background: the bounds' rounded rect at (0, 2), sigma the radius, before the layer's own fill
  const [, sh, fill] = draw({ background: red, shadow: shadow(NOPATH) });
  assert.equal(sh.kind, FILLS.SHADOW);
  assert.deepEqual(sh.shape, [0, 2, 200, 102]);
  assert.equal(sh.sigma, 10);
  assert.ok(Math.abs(sh.a - 0.13) < 1e-6);
  assert.deepEqual(sh.rect, [-31, -29, 262, 162]);
  assert.equal(fill.kind, FILLS.SOLID);
  // the path's mask, in device pixels with its edge pixel: the layer sits at (100, 300)
  const p = draw({ background: red, shadow: shadow(path.hash) })[1];
  assert.equal(p.kind, FILLS.SHADOW);
  assert.ok(p.mask);
  assert.deepEqual(p.shape, [99, 301, 301, 403]);
  // no path and a translucent background, or contents: the ring is the frame's and the layer draws
  for (const props of [{ background: half, shadow: shadow(NOPATH) }, { background: null, shadow: shadow(NOPATH) }]) {
    const q = draw(props);
    assert.ok(!q.some(x => x.kind === FILLS.SHADOW));
    assert.equal(q.filter(x => x.kind === FILLS.CUT).length, 4);
  }
  // opacity 0: nothing at all
  assert.deepEqual(draw({ background: red, shadow: shadow(NOPATH, 0) }).map(x => x.kind), [FILLS.SOLID, FILLS.SOLID]);
});

test('a shadow is charged as an offscreen pass, and its blur is at most SHADOW_SIGMA_PX_MAX device pixels at any scale', () => {
  const red = { space: 0, r: 1, g: 0, b: 0, a: 1 };
  const path = { hash: 'ef'.repeat(16), verbs: new Uint8Array([0, 1, 1, 1, 4]), coords: new Float32Array([0, 0, 20, 0, 20, 10, 0, 10]) };
  const shadow = p => ({ color: { space: 0, r: 0, g: 0, b: 0, a: 1 }, opacity: 0.5, radius: 10, offset: [0, 2], path: p });
  const draw = (props, k = 1) => {
    const s = new Scene();
    s.size = [400, 800];
    s.apply(decodeMessage(encodeMessage({ tag: TAG.SNAPSHOT, seq: 1, media: 0, display: 1, ops: [{ op: OP.PATH, path }, { op: OP.CTX, ctx: 1, root: 1 },
      { op: OP.NODE, id: 1, kind: KIND.LAYER, ctx: 1 }, { op: OP.PROPS, id: 1, props: { bounds: [0, 0, 400, 800], position: [200, 400], anchor: [0.5, 0.5], background: red } },
      { op: OP.NODE, id: 2, kind: KIND.LAYER, ctx: 1 }, { op: OP.PROPS, id: 2, props: { bounds: [0, 0, 20, 10], position: [200, 350], anchor: [0.5, 0.5],
        transform: [k, 0, 0, 0, 0, k, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1], background: red, ...props } }, { op: OP.KIDS, id: 1, kids: [2] }] }).subarray(4)));
    const list = compose(s, 0);
    return { work: list.stats.work, quads: list.items.filter(i => i.t === 'quad').map(i => ({ kind: i.inst[I.KIND], sigma: i.inst[I.BORDER], mask: i.tex && i.tex.mask })) };
  };
  // F4: at 10x the rounded rect's blur (reach 31 pt = 310 px) covers the whole 400 x 800 view: it costs at least that area
  // at LAYER_PIXEL, over the PIXEL its quad pays
  const plain = draw({}, 10).work, rect = draw({ shadow: shadow(NOPATH) }, 10);
  assert.ok(rect.quads.some(q => q.kind === FILLS.SHADOW));
  assert.ok(rect.work - plain >= 400 * 800 * (COST.LAYER_PIXEL + COST.PIXEL), `${rect.work - plain}`);
  // F5: at 100x a radius of 10 asks a sigma of 1000 px: the rect's (in layer units, under the scale) and the path's (in
  // device pixels) are cut to SHADOW_SIGMA_PX_MAX
  const big = draw({ shadow: shadow(NOPATH) }, 100).quads.find(q => q.kind === FILLS.SHADOW);
  assert.ok(Math.abs(big.sigma * 100 - SHADOW_SIGMA_PX_MAX) < 1e-3, `${big.sigma}`);
  const p = draw({ shadow: shadow(path.hash) }, 30).quads.find(q => q.kind === FILLS.SHADOW);
  assert.ok(p && p.mask);
  assert.equal(p.sigma, SHADOW_SIGMA_PX_MAX);
});

// ---- what a scene may ask of the page: compose's budget, and numbers that are none --------------
const box = (id, ctx, w, h, more = {}, kind = KIND.LAYER) => [{ op: OP.NODE, id, kind, ctx }, { op: OP.PROPS, id, props: {
  bounds: [0, 0, w, h], position: [w / 2, h / 2], anchor: [0.5, 0.5], background: { space: 0, r: 1, g: 0, b: 0, a: 1 }, ...more } }];
const sceneOf = ops => {
  const s = new Scene();
  s.size = [400, 800];
  s.apply(decodeMessage(encodeMessage({ tag: TAG.SNAPSHOT, seq: 1, media: 0, display: 1, ops }).subarray(4)));
  return s;
};
// n contexts, each drawing the next one through two links: 2^n - 1 nodes to draw from 3n
function doubling(n) {
  const ops = [];
  for (let c = 1; c <= n; c++) {
    const id = 3 * c;
    ops.push({ op: OP.CTX, ctx: c, root: id }, ...box(id, c, 400, 800));
    if (c === n) break;
    for (const k of [1, 2]) ops.push(...box(id + k, c, 400, 800, { hostContext: c + 1 }, KIND.HOST_LINK));
    ops.push({ op: OP.KIDS, id, kids: [id + 1, id + 2] });
  }
  return sceneOf(ops);
}
const whole = list => {
  assert.equal(list.over, true);
  assert.deepEqual(list.items.map(i => [i.t, i.inst[I.KIND], ...i.inst.subarray(I.RECT, I.RECT + 4)]), [['quad', FILLS.CUT, 0, 0, 400, 800]]);
};

// The scene is the frame whole, and what was spent on finding that out is the budget and one refused charge: counted work,
// never the time it took (a loaded runner is slow at anything). The refused step itself did not run.
function bounded(s, most = DRAW_BUDGET) {
  const budget = new Budget();
  let done = 0;
  const charge = budget.charge.bind(budget);
  budget.charge = n => { const ok = charge(n); if (ok) done += n; return ok; };
  const list = compose(s, 0, { budget });
  whole(list);
  assert.ok(done <= most, `${done} spent`);
  return list;
}

test('a node with a match animation is cut until the animation goes; a portal is cut', () => {
  const s = sceneOf([{ op: OP.CTX, ctx: 1, root: 1 }, ...box(1, 1, 400, 800), ...box(2, 1, 50, 50, {}, KIND.PORTAL),
    { op: OP.KIDS, id: 1, kids: [2] }]);
  const move = { kind: ANIM_KIND.MATCH_MOVE, begin: 0, duration: 0.5, speed: 1, timeOffset: 0, repeatCount: 0, repeatDuration: 0, flags: 0,
    fill: 0, keyPath: '', source: 2, sourceCtx: 1, points: [[0.5, 0.5]], moveFlags: 3 };
  s.apply({ tag: TAG.COMMIT, seq: 2, media: 0, ops: [{ op: OP.ANIM, id: 1, key: 'k', anim: move }] });
  assert.equal(compose(s, 0).stats.unsupported['cut match animation'], 1);
  assert.equal(compose(s, 0).stats.unsupported['cut kind 7'], undefined);   // inside the cut node: not reached
  s.apply({ tag: TAG.COMMIT, seq: 3, media: 0, ops: [{ op: OP.UNANIM, id: 1, key: 'k' }] });
  const after = compose(s, 0).stats.unsupported;
  assert.equal(after['cut match animation'], undefined);
  assert.equal(after['cut kind 7'], 1);
});

test('a scene whose contexts double at every level costs a bounded walk, and then the tile is the frame', () => {
  const small = compose(doubling(6), 0);
  assert.equal(small.over, false);
  assert.equal(small.items.length, 2 ** 6 - 1 + 2 ** 6 - 2);   // every root once per way to it, and every link
  for (const n of [18, 21, 200]) bounded(doubling(n));   // unbounded: 1.3 s at 18, 13 s at 21
});

test('cut regions are counted: past CUTS the tile is the frame, whatever asked for them', () => {
  const rings = n => sceneOf([{ op: OP.CTX, ctx: 1, root: 1 }, ...box(1, 1, 400, 800),
    ...Array.from({ length: n }, (_, k) => box(k + 2, 1, 50, 50, { position: [200, 400], unsupported: ['shadow'] })).flat(),
    { op: OP.KIDS, id: 1, kids: Array.from({ length: n }, (_, k) => k + 2) }]);
  assert.equal(compose(rings(CUTS / 4), 0).over, false);
  whole(compose(rings(CUTS / 4 + 1), 0));
  bounded(rings(16000), DRAW_BUDGET / 4);   // CUTS stops it long before the budget
});

test('shapes count by the pixels of their masks', () => {
  const path = { hash: 'ab'.repeat(16), verbs: new Uint8Array([0, 1, 1, 1, 4]), coords: new Float32Array([0, 0, 400, 0, 400, 800, 0, 800]) };
  const shape = { path: path.hash, fill: { space: 0, r: 0, g: 0, b: 0, a: 1 }, stroke: { space: 0, r: 0, g: 0, b: 0, a: 0 }, lineWidth: 1,
    strokeStart: 0, strokeEnd: 1, evenOdd: false, cap: 0, join: 0, miterLimit: 10, dashes: [], dashPhase: 0 };
  const of = n => sceneOf([{ op: OP.PATH, path }, { op: OP.CTX, ctx: 1, root: 1 }, ...box(1, 1, 400, 800),
    ...Array.from({ length: n }, (_, k) => box(k + 2, 1, 400, 800, { shape, background: { space: 0, r: 0, g: 0, b: 0, a: 0 } }, KIND.SHAPE)).flat(),
    { op: OP.KIDS, id: 1, kids: Array.from({ length: n }, (_, k) => k + 2) }]);
  const one = compose(of(1), 0);
  assert.ok(one.stats.work > 400 * 800 * COST.MASK_PIXEL, `${one.stats.work}`);
  whole(compose(of(600), 0));
});

// a number that is none cannot be drawn, and a picture without it is not the device's: the tile is the frame (W4c)
test('a scene with a quad whose numbers overflow is the frame', () => {
  const huge = [1e38, 0, 0, 0, 0, 1e38, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];
  const s = sceneOf([{ op: OP.CTX, ctx: 1, root: 1 }, ...box(1, 1, 400, 800), ...box(2, 1, 10, 10, { transform: huge }),
    ...box(3, 1, 10, 10, { transform: huge, unsupported: ['shadow'] }), ...box(4, 1, 20, 20),
    { op: OP.KIDS, id: 1, kids: [2, 3, 4] }]);
  const inner = sceneOf([{ op: OP.CTX, ctx: 1, root: 1 }, ...box(1, 1, 400, 800, { sublayerTransform: huge }), ...box(2, 1, 1e30, 1e30, { position: [0, 0], transform: huge }),
    { op: OP.KIDS, id: 1, kids: [2] }]);
  for (const sc of [s, inner]) {
    const list = compose(sc, 0);
    whole(list);
    assert.ok(list.stats.unsupported['a number that is none'] > 0);
    for (const it of list.items) assert.ok(it.inst.every(Number.isFinite), 'a number that is none reached the drawer');
  }
});

// UIKit centres a label at 6.4e-7 and the matrices are float32: such an image is still whole and on the pixel grid, so it
// draws its 1:1 reduction (sharp) and not the mipmaps.
test('an image a float32 rounding off the pixel grid is drawn 1:1', () => {
  const rect = [6.4e-7, 0, 60, 20];
  const nine = [...new Float32Array([rect[0], 0, Math.fround(rect[0]) + 60, 20]), 0, 0, 1, 1];
  assert.equal(wholeImage(nine, rect), true);
  for (const k of [0, 1, 2, 3]) assert.equal(wholeImage(nine.map((v, i) => (i === k ? v + 0.01 : v)), rect), false, `side ${k}`);
  assert.equal(wholeImage([NaN, 0, 60, 20], rect), false);
  const draw = x => {   // one 3x label at x, at scale 1: the reduction's phase asked for, and the pixel it lands on
    const got = {};
    const CK = { LTRBRect: (...r) => r, FilterMode: {}, MipmapMode: {} };
    const images = { reduced: (hash, k, qx, qy) => { Object.assign(got, { k, qx, qy }); return { width: () => 61, height: () => 21 }; } };
    const self = Object.assign(Object.create(Drawer.prototype),
      { CK, images, reduce: true, reduced: 0, canvas: { drawImageRectOptions: (img, src, dst) => { got.dst = dst; } } });
    const ok = self.exact([1, 0, x, 0, 1, 10, 0, 0, 1], 'h', { width: () => 180, height: () => 60 }, rect, [0, 0, 1, 1], nine, null);
    return { ok, qx: got.qx, left: got.dst && Math.round(got.dst[0] + x) };
  };
  assert.deepEqual(draw(245), { ok: true, qx: 0, left: 245 });
  assert.deepEqual(draw(244.9999990), { ok: true, qx: 0, left: 245 });      // not the end of pixel 244
  assert.deepEqual(draw(244 + 2 / 3), { ok: true, qx: 2, left: 245 });
  assert.equal(draw(244.5).ok, false);                                      // between texels: filtered
});

// k was once round(image width / drawn width) with no limit, and each reduced pixel reads k x k: a 183-byte
// scene with a 100x100 image in a layer 1e-18 pt wide hung the page
test('an image is reduced by 2 to 8 and no more', () => {
  const tried = size => {
    let k = 0;
    const self = Object.assign(Object.create(Drawer.prototype),
      { CK: {}, images: { reduced: (hash, n) => { k = n; return null; } }, reduce: true, reduced: 0, canvas: null });
    const rect = [0, 0, size, size];
    assert.equal(self.exact([1, 0, 0, 0, 1, 0, 0, 0, 1], 'h', { width: () => 100, height: () => 100 }, rect, [0, 0, 1, 1], [0, 0, size, size, 0, 0, 1, 1], null), false);
    return k;
  };
  assert.deepEqual([100, 50, 12.5].map(tried), [0, 2, 8]);
  for (const size of [100 / 9, 1, 1 / 256, 1e-18, 1e-300, 0]) assert.equal(tried(size), 0, `${size} pt`);
});

// ---- one budget, charged before the work ------------------------------------------------------------
const many = (n, f, more = []) => {   // n children of the root, 16000 to a group
  const ops = [], tops = [];
  for (let k = 0, id = 2; k < n;) {
    const g = id++, kids = [];
    tops.push(g); ops.push(...box(g, 1, 400, 800, { background: null }));
    for (let j = 0; j < 16000 && k < n; j++, k++) { kids.push(id); ops.push(...f(id++, k)); }
    ops.push({ op: OP.KIDS, id: g, kids });
  }
  return sceneOf([...more, { op: OP.CTX, ctx: 1, root: 1 }, ...box(1, 1, 400, 800), ...ops, { op: OP.KIDS, id: 1, kids: tops }]);
};
const small = (k, more) => ({ bounds: [0, 0, 20, 20], position: [20 + (k * 7) % 360, 20 + (k * 3) % 760], ...more });
const WHITE = { space: 0, r: 1, g: 1, b: 1, a: 1 };
const shapeOf = (path, more = {}) => ({ path, fill: WHITE, stroke: null, lineWidth: 1, strokeStart: 0, strokeEnd: 1, evenOdd: false, cap: 0,
  join: 0, miterLimit: 10, dashes: [], dashPhase: 0, ...more });

test('animations are charged for every one they hold, groups within groups too', () => {
  const leaf = i => ({ ...base, kind: ANIM_KIND.SPRING, from: [0.5], to: [0.9], duration: 1e5, tf: null, spring: { mass: 1, stiffness: 100 + i, damping: 1, velocity: 0, settling: 1e5 } });
  const group = { ...base, kind: ANIM_KIND.GROUP, keyPath: '', duration: 1e5, children: Array.from({ length: 64 }, (_, i) => leaf(i)) };
  const of = n => many(n, (id, k) => [...box(id, 1, 20, 20, small(k)), ...Array.from({ length: 64 }, (_, i) => ({ op: OP.ANIM, id, key: 'a' + i, anim: group }))]);
  bounded(of(40));   // 163,840 springs
  const one = compose(of(1), 0);
  assert.equal(one.over, false);
  assert.ok(one.stats.work >= 64 * 64 * COST.ANIM, `${one.stats.work}`);
  assert.equal(one.moving, true);
});

test('a gradient is charged per stop before its ramp is made, and more than there are ramps is the frame', () => {
  const colors = n => Array.from({ length: n }, (_, i) => ({ ...WHITE, r: i / n }));
  const of = (n, stops) => many(n, (id, k) => box(id, 1, 20, 20, small(k, { background: null, gradient: { type: 0, colors: colors(stops) } }), KIND.GRADIENT));
  bounded(of(10900, 64));
  assert.ok(compose(of(10, 64), 0).stats.work - compose(of(10, 2), 0).stats.work >= 10 * 62 * 256 * COST.RAMP * 0.99);
  assert.equal(compose(of(RAMPS, 2), 0).over, false);
  assert.ok(bounded(of(RAMPS + 1, 2)).stats.unsupported.gradients);
});

test('a path is charged for its points before it is flattened, and a shape for its edges and dashes before they are drawn', () => {
  const hash = 'cd'.repeat(16), n = 60000, verbs = new Uint8Array(n).fill(3), coords = new Float32Array(2 + 6 * (n - 1));
  verbs[0] = 0;
  for (let i = 0; i < coords.length; i++) coords[i] = 5000 + (i * 7919) % 3000;   // off the screen: its mask is nothing
  const one = more => many(1, id => box(id, 1, 20, 20, { background: null, shape: shapeOf(hash, more) }, KIND.SHAPE), [{ op: OP.PATH, path: { hash, verbs, coords } }]);
  bounded(one({}));
  // 2,000 edges as tall as the screen: 4 M cells of 320,000 pixels
  const zig = { hash, verbs: new Uint8Array(4000).fill(1), coords: new Float32Array(8000) };
  zig.verbs[0] = 0;
  for (let i = 0; i < 4000; i++) zig.coords.set([(i * 37) % 400, i % 2 ? 800 : 0], 2 * i);
  const zigzag = (count, more) => many(count, id => box(id, 1, 400, 800, { background: null, shape: shapeOf(hash, more) }, KIND.SHAPE), [{ op: OP.PATH, path: zig }]);
  bounded(zigzag(1, { fill: null, stroke: WHITE, lineWidth: 3 }));
  const line = { hash, verbs: new Uint8Array([0, 1]), coords: new Float32Array([0, 10, 1e9, 10]) };   // 2e9 dashes
  bounded(many(1, id => box(id, 1, 400, 800, { background: null, shape: shapeOf(hash, { fill: null, stroke: WHITE, dashes: [1, 1] }) }, KIND.SHAPE), [{ op: OP.PATH, path: line }]));
});

test('clips, layers and the pixels of every quad are charged', () => {
  const round = { corners: { radius: 30, curve: 1 }, flags: FLAG.MASKS_TO_BOUNDS | FLAG.DOUBLE_SIDED, background: null };
  const clips = n => sceneOf([{ op: OP.CTX, ctx: 1, root: 1 }, ...box(1, 1, 400, 800), ...box(2, 1, 400, 800, round), ...box(3, 1, 398, 798, round),
    { op: OP.KIDS, id: 1, kids: [2] }, { op: OP.KIDS, id: 2, kids: [3] },
    ...Array.from({ length: n }, (_, k) => box(k + 10, 1, 20, 20, small(k))).flat(), { op: OP.KIDS, id: 3, kids: Array.from({ length: n }, (_, k) => k + 10) }]);
  const work = s => compose(s, 0).stats.work;
  assert.ok(work(clips(100)) - work(many(100, (id, k) => box(id, 1, 20, 20, small(k)))) >= 200 * COST.CLIP);
  bounded(clips(16000));
  const layers = n => sceneOf([{ op: OP.CTX, ctx: 1, root: 1 }, ...box(1, 1, 400, 800),   // each a half-clear layer over one quad
    ...Array.from({ length: n }, (_, k) => [...box(2 * k + 2, 1, 400, 800, { opacity: 0.5, background: null, flags: FLAG.GROUP_OPACITY | FLAG.DOUBLE_SIDED }),
      ...box(2 * k + 3, 1, 400, 800), { op: OP.KIDS, id: 2 * k + 2, kids: [2 * k + 3] }]).flat(), { op: OP.KIDS, id: 1, kids: Array.from({ length: n }, (_, k) => 2 * k + 2) }]);
  assert.ok(work(layers(10)) >= 10 * 400 * 800 * (COST.LAYER_PIXEL + COST.PIXEL));
  bounded(layers(6000));
  bounded(many(3000, id => box(id, 1, 400, 800)));                        // overdraw: 3,000 screens of pixels
  assert.equal(compose(many(3000, (id, k) => box(id, 1, 20, 20, small(k))), 0).over, false);   // as many small ones are fine
});

test('a quad under more clips than an instance holds is cut from the frame, never drawn without one', () => {
  const round = (id, w, h) => box(id, 1, w, h, { position: [w / 2, h / 2], background: null, corners: { radius: 5 }, flags: FLAG.MASKS_TO_BOUNDS | FLAG.DOUBLE_SIDED });
  const nested = n => sceneOf([{ op: OP.CTX, ctx: 1, root: 1 }, ...box(1, 1, 400, 800), ...round(2, 40, 40), ...Array.from({ length: n - 1 }, (_, k) => round(k + 3, 400, 800 - k)).flat(),
    ...box(90, 1, 400, 800), ...Array.from({ length: n }, (_, k) => ({ op: OP.KIDS, id: k + 2, kids: [k + 2 < n + 1 ? k + 3 : 90] })), { op: OP.KIDS, id: 1, kids: [2] }]);
  const kinds = s => compose(s, 0).items.map(i => i.inst[I.KIND]);
  assert.deepEqual(kinds(nested(3)), [FILLS.SOLID, FILLS.SOLID]);
  assert.deepEqual(kinds(nested(4)), [FILLS.SOLID, FILLS.CUT]);
});

test('images are decoded a draw\'s worth at a time, and a draw whose images do not fit together decodes none', () => {
  const ck = fakeCK(), im = new Images(ck, 4 * 1000 * 1000, 10000);   // two 600x600, with their mipmaps
  const cost = 600 * 600 * COST.DECODE_PIXEL;
  for (const h of 'abcd') im.put(h, png(600, 600));
  assert.equal(im.prepare(['a', 'b', 'c'], new Budget(1e9)), 'never');
  assert.equal(ck.made, 0);
  assert.equal(im.prepare(['a', 'b'], new Budget(cost / 2)), 'some');   // always one, so it gets there
  assert.equal(ck.made, 1);
  assert.equal(im.prepare(['a', 'b'], new Budget(cost / 2)), 'all');
  assert.equal(im.prepare(['a', 'b', 'not here'], new Budget(0)), 'all');
  assert.equal(ck.made, 2);                                             // held: not decoded again
  assert.equal(im.prepare(['c', 'a'], new Budget(1e9)), 'all');
  assert.deepEqual([...im.map.keys()], ['a', 'c']);                      // b went, not the one this draw uses
});

// ---- the second guard, and when the tile switches from pictures ------------------------------------------------------------
test('a scene that costs too much rests from the end of the draw, twice as long each time', () => {
  const b = new Backoff();
  let t = 1000;
  assert.equal(b.drawn(t, SLOW_MS + 1, false), false);   // one slow draw is the machine's
  assert.equal(b.drawn(t, 1, false), false);
  assert.equal(b.drawn(t, SLOW_MS + 1, false), false);
  for (let wait = BACKOFF_FIRST_MS; wait < 2 * BACKOFF_MAX_MS; wait = Math.max(2 * wait, BACKOFF_MS)) {   // the first is short: what a screen needs for the first time is made in it
    const ms = Math.min(wait, BACKOFF_MAX_MS);
    assert.equal(b.drawn(t, 1, true), true);
    assert.ok(b.resting(t + ms - 1) && !b.resting(t + ms), `${ms}`);
    t += ms;
  }
  b.drawn(t + 20000, 1, false);   // calm since: the next is the first again
  b.drawn(t + 20000, 1, true);
  assert.ok(!b.resting(t + 20000 + BACKOFF_MS));
  const two = new Backoff();
  two.drawn(0, SLOW_MS + 1, false);
  assert.equal(two.drawn(0, SLOW_MS + 1, false), true);
});

test('the watchdog ends a worker that does not answer, and never one whose page slept', () => {
  const d = new Watchdog();
  let t = 0;
  const tick = (ms = PING_MS) => d.tick(t += ms);
  for (let i = 0; i < START_MS / PING_MS; i++) assert.equal(tick(), false);   // its script is still on its way over the link
  d.answer();
  for (let i = 0; i < 50; i++) { assert.equal(tick(), false); d.answer(); }
  for (let i = 0; i < PINGS_LOST; i++) assert.equal(tick(), false);
  assert.equal(tick(), true);
  const s = new Watchdog();
  t = 0;
  for (let i = 0; i < 50; i++) assert.equal(s.tick(t += 60000), false);   // a hidden tab's timers: once a minute
  const never = new Watchdog();
  t = 0;
  let ended = false;
  for (let i = 0; i <= START_MS / PING_MS && !ended; i++) ended = never.tick(t += PING_MS);
  assert.ok(ended, 'a worker that never answers is ended once START_MS is up');
  const k = new Watchdog();
  t = 0;
  k.answer();
  k.kit(true);   // CanvasKit starting: the worker may be busy for seconds
  for (let i = 0; i < START_MS / PING_MS; i++) assert.equal(k.tick(t += PING_MS), false);
  k.kit(false);
  for (let i = 0; i < PINGS_LOST; i++) assert.equal(k.tick(t += PING_MS), false);
  assert.equal(k.tick(t += PING_MS), true);   // up: the usual count again
});

test('CanvasKit\'s start and the first draw have FIRST_DRAW_MS, once, from canvaskit.js in; every draw after has PINGS_LOST', () => {
  assert.ok(FIRST_DRAW_MS < START_MS && FIRST_DRAW_MS >= 4000);   // first: an unbounded allowance would loop below, not fail
  let t = 0;
  const d = new Watchdog();
  d.answer(); d.kit(true); d.first(t);   // canvaskit.js is in ('scripted'): CanvasKit starts, then the first draw
  for (let i = 0; i < FIRST_DRAW_MS / PING_MS - 1; i++) assert.equal(d.tick(t += PING_MS), false, `${i}`);
  assert.equal(d.tick(t += PING_MS), true, 'a first draw that never ends is ended once FIRST_DRAW_MS is up');
  const e = new Watchdog();
  t = 0;
  e.answer(); e.kit(true); e.first(t);
  for (let i = 0; i < 2 * PINGS_LOST; i++) assert.equal(e.tick(t += PING_MS), false);   // 4 s on a slow machine: still drawing
  e.first(t);                           // 'kit' after 'scripted': the deadline stays where it was
  e.drew();                             // its first 'state': drawn
  for (let i = 0; i < PINGS_LOST; i++) assert.equal(e.tick(t += PING_MS), false);
  assert.equal(e.tick(t += PING_MS), true);   // the usual count again
  e.answer(); e.first(t);               // a late 'kit' never gives a drawn worker the first draw's allowance again
  for (let i = 0; i < PINGS_LOST; i++) assert.equal(e.tick(t += PING_MS), false);
  assert.equal(e.tick(t += PING_MS), true);
});

test('once the first draw\'s deadline is set, kit(true) gives no START_MS back; a state before the kit does not take it away', () => {
  let t = 0;
  const d = new Watchdog();
  d.answer(); d.kit(true); d.first(t);
  d.kit(true);                          // a second kit(true) after canvaskit.js is in
  let beats = 0;
  while (!d.tick(t += PING_MS)) beats++;
  assert.equal(t, FIRST_DRAW_MS, 'ended at the deadline, not START_MS');
  const e = new Watchdog();
  t = 0;
  e.answer(); e.kit(true); e.first(t); e.drew();
  e.kit(true);
  for (let i = 0; i < PINGS_LOST; i++) assert.equal(e.tick(t += PING_MS), false);
  assert.equal(e.tick(t += PING_MS), true, 'a drawn worker keeps PINGS_LOST');
  const f = new Watchdog();               // the tile said 'state' before the kit message was taken
  t = 0;
  f.answer(); f.drew(); f.kit(true);
  while (!f.tick(t += PING_MS));
  assert.equal(t, START_MS + PING_MS, 'canvaskit.js still has START_MS');
});

test('the first draw\'s allowance is a deadline: a worker that answers past it without drawing has PINGS_LOST (SEC-3489 FU-1)', () => {
  let t = 0;
  const d = new Watchdog();
  d.answer(); d.kit(true); d.first(t);
  for (let i = 0; i < 60; i++) { assert.equal(d.tick(t += PING_MS), false); d.answer(); }   // 30 s answering, no 'state'
  d.first(t);                           // a 'kit' that comes late does not move the deadline
  for (let i = 0; i < PINGS_LOST; i++) assert.equal(d.tick(t += PING_MS), false);
  assert.equal(d.tick(t += PING_MS), true, 'ended after PINGS_LOST + 1 beats');
  const half = new Watchdog();          // silent from halfway through: ended at the deadline, not FIRST_DRAW_MS after
  t = 0;
  half.answer(); half.kit(true); half.first(t);
  for (let i = 0; i < FIRST_DRAW_MS / PING_MS / 2; i++) { half.tick(t += PING_MS); half.answer(); }
  let beats = 0;
  while (!half.tick(t += PING_MS)) beats++;
  assert.equal(t, FIRST_DRAW_MS);
  assert.ok(beats < FIRST_DRAW_MS / PING_MS, `${beats}`);
});

test('the tile says scene once CanvasKit is here and the stream is applied, with what has not come cut from the frame', () => {
  const h = fakeHost(), tile = new Tile(h), framed = m => encodeMessage(m);
  const drawn = { over: false, waiting: 0, later: false, missing: 0, cut: 0, drawn: 1 };
  const last = () => h.told.at(-1)?.mode;
  const snapshot = framed({ tag: TAG.SNAPSHOT, seq: 1, media: 0, display: 1, ops: [{ op: OP.CTX, ctx: 1, root: 1 }, ...box(1, 1, 400, 800)] });
  tile.resize(400, 800);
  tile.accept({ source: 'scene', scene: 1, w: 400, h: 800 }, null);
  tile.accept({ source: 'scene', fls1: 1 }, framed({ tag: TAG.HELLO, size: [400, 800], scale: 3, media: 0 }));
  tile.accept({ source: 'scene', fls1: 2, images: [] }, snapshot);
  h.run();
  assert.equal(last(), undefined);                 // no CanvasKit: not a word
  Object.assign(tile, { CK: {}, images: { keep() {}, put() {}, decodeMs: 0 }, drawer: { draw: () => ({ ...drawn }) } });
  drawn.missing = 0.2;                             // no frame under a cut yet: the pictures
  tile.schedule(); h.run();
  assert.equal(last(), 'frames');
  drawn.missing = 0; drawn.waiting = 1; drawn.later = true;   // an image held or late is cut from the frame
  tile.schedule(); h.run();
  assert.equal(last(), 'scene');
  drawn.waiting = 0; drawn.later = false;
  tile.schedule(); h.run();
  assert.equal(last(), 'scene');
  drawn.waiting = 1;                               // and stays
  tile.schedule(); h.run();
  assert.equal(last(), 'scene');
  drawn.over = true;                               // too much: the pictures, and not a draw until the rest is over
  tile.schedule(); h.run();
  assert.equal(last(), 'frames');
  const n = tile.counter.draws;
  tile.schedule(); h.run(); h.run();
  assert.equal(tile.counter.draws, n);
  drawn.over = false; drawn.waiting = 0; h.t += BACKOFF_MS + 1;
  tile.schedule(); h.run();
  assert.equal(last(), 'scene');
  h.gpu = false;                                   // what the GPU has not finished is not the page's to show yet
  const told = h.told.length;
  tile.schedule(); h.run();
  assert.equal(h.told.length, told);
  h.gpu = true; h.run();
  assert.equal(h.told.length, told + 1);
  h.gpu = false;                                   // and a GPU still at the last draw is not given another
  tile.schedule(); h.run();
  const m = tile.counter.draws;
  tile.schedule(); h.run(); h.run();
  assert.equal(tile.counter.draws, m);
  h.gpu = true; h.run();
  assert.equal(tile.counter.draws, m + 1);         // what changed meanwhile, once
  h.gpu = false; tile.schedule(); h.run();
  h.gpu = true;
  for (let i = 0; i < 5; i++) h.run();
  assert.equal(tile.counter.draws, m + 2);         // and a still scene is not drawn again for the GPU's answer
  assert.equal(h.frames.length, 0);
  tile.accept({ source: 'status', scene: 0 }, null); h.run();
  assert.equal(last(), 'frames');                  // the session ended
});

test('an animation that starts later is drawn when it starts', () => {
  const s = sceneOf([{ op: OP.CTX, ctx: 1, root: 1 }, ...box(1, 1, 400, 800), { op: OP.ANIM, id: 1, key: 'a', anim: { ...springAnim({ mass: 1, stiffness: 100, damping: 10 }), begin: 5 } }]);
  let list = compose(s, 1);
  assert.deepEqual([list.moving, list.next], [false, 5]);
  list = compose(s, 5.5);
  assert.equal(list.moving, true);
  assert.deepEqual([compose(s, 9).moving, compose(s, 9).next], [false, Infinity]);
});

// A tile in scene mode with one box at x = 0, seq 1; send(m) gives it one FLS1 message.
function shownTile() {
  const h = fakeHost(), tile = new Tile(h);
  const send = m => tile.accept({ source: 'scene', fls1: 1 }, encodeMessage(m));
  const snapshot = (seq, x = 0) => ({ tag: TAG.SNAPSHOT, seq, media: h.t / 1000, display: 1, ops: [{ op: OP.CTX, ctx: 1, root: 1 }, ...box(1, 1, 400, 800), at(x)] });
  const at = x => ({ op: OP.PROPS, id: 1, props: { position: [x, 0] } });
  const commit = (seq, x) => ({ tag: TAG.COMMIT, seq, media: h.t / 1000, ops: [at(x)] });
  const x = () => tile.session.scene.nodes.get(1).position[0];
  tile.resize(400, 800);
  tile.accept({ source: 'scene', scene: 1, w: 400, h: 800 }, null);
  Object.assign(tile, { CK: {}, images: { keep() {}, put() {}, decodeMs: 0 },
    drawer: { draw: () => ({ over: false, waiting: 0, later: false, missing: 0, cut: 0, drawn: 1 }) } });
  send({ tag: TAG.HELLO, size: [400, 800], scale: 3, media: 0 });
  send(snapshot(1));
  h.run();
  assert.equal(h.told.at(-1).mode, 'scene');
  return { h, tile, send, snapshot, commit, at, x, last: () => h.told.at(-1) };
}

test('a hidden tab draws nothing for 100 s and then shows the device as it is, with no commit left out', () => {
  const { h, tile, send, commit, x, last } = shownTile();
  for (let i = 1; i <= 6000; i++) { h.t = i * 1000 / 60; send(commit(i + 1, i)); }   // and not one animation frame
  assert.equal(tile.session.pending.length, BACKLOG);
  h.t += 1000; h.run();
  assert.equal(x(), 6000);
  assert.deepEqual([tile.session.pending.length, tile.session.errors, tile.session.scene.gaps, last().mode, last().lost], [0, 0, 0, 'scene', 0]);
});

test('a missing commit, one that cannot be read and one that cannot be applied: pictures, said once, until the next SNAPSHOT', () => {
  const contexts = Array.from({ length: LIMITS.contexts }, (_, i) => ({ op: OP.CTX, ctx: i + 2, root: 1 }));   // with the one it has: past the cap
  const breaks = {
    missing: ({ send, commit }) => send(commit(4, 30)),
    unreadable: ({ tile }) => tile.accept({ source: 'scene', fls1: 1 }, Uint8Array.of(0, 0, 0, 1, 0x12)),
    'too many contexts': ({ h, send }) => { send({ tag: TAG.COMMIT, seq: 3, media: h.t / 1000, ops: contexts }); h.t += 100; h.run(); },
  };
  for (const [name, brk] of Object.entries(breaks)) {
    const all = shownTile(), { h, tile, send, snapshot, commit, x, last } = all;
    send(commit(2, 10)); h.t += 100; h.run();
    assert.equal(x(), 10, name);
    const told = h.told.length;
    brk(all);
    assert.deepEqual([last().mode, last().lost, h.told.length], ['scene', 1, told + 1], name);   // the last drawing stays for a while
    for (let seq = 4; seq < 9; seq++) { send(commit(seq, 50)); h.t += 100; h.run(); }   // the old stream goes on
    assert.deepEqual([x(), last().mode, h.told.length, h.frames.length, tile.session.pending.length], [10, 'scene', told + 1, 0, 0], name);
    send(snapshot(9, 70)); send(commit(10, 80)); h.t += 100; h.run();
    assert.deepEqual([x(), last().mode, last().lost], [80, 'scene', 1], name);
    send(commit(12, 90));   // and a second loss is another
    assert.deepEqual([last().mode, last().lost], ['scene', 2], name);
    h.t += GRACE_MS; tile.schedule(); h.run();
    assert.equal(last().mode, 'frames', name);                             // no SNAPSHOT came: pictures
  }
});

test('a SNAPSHOT that cannot be applied leaves no scene, and a commit past the backlog that cannot be applied is a loss', () => {
  const s = new Session({ clock: new Clock({ now: () => 0 }) });
  const node = id => ({ op: OP.PROPS, id, props: { position: [1, 1] } });   // id 0 is refused
  s.receive({ tag: TAG.SNAPSHOT, seq: 1, media: 0, display: 1, ops: [node(0)] });
  assert.ok(s.lost);
  s.receive({ tag: TAG.SNAPSHOT, seq: 1, media: 0, display: 1, ops: [{ op: OP.CTX, ctx: 1, root: 1 }, ...box(1, 1, 400, 800)] });
  assert.ok(!s.lost);
  s.receive({ tag: TAG.COMMIT, seq: 2, media: 1, ops: [node(0)] });
  for (let i = 1; i < BACKLOG; i++) s.receive({ tag: TAG.COMMIT, seq: i + 2, media: 1, ops: [node(1)] });
  assert.deepEqual([s.lost, s.pending.length], [false, BACKLOG]);
  s.receive({ tag: TAG.COMMIT, seq: BACKLOG + 2, media: 1, ops: [node(1)] });
  s.receive({ tag: TAG.COMMIT, seq: BACKLOG + 3, media: 1, ops: [node(1)] });   // it follows, and is not kept
  assert.deepEqual([s.lost, s.pending.length, s.errors], [true, 0, 2]);
});

test('the page is told of each loss once, by each worker it starts', () => {
  const el = () => ({ style: {}, append() {}, after() {}, remove() {}, querySelectorAll: () => [], getBoundingClientRect: () => ({ width: 10, height: 20 }),
    transferControlToOffscreen: () => ({}) });
  const fakes = { document: { createElement: el }, window: {}, location: { href: 'http://x/' }, getComputedStyle: () => ({ position: 'relative' }),
    OffscreenCanvas: class {}, ResizeObserver: class { observe() {} disconnect() {} }, fetch: () => Promise.reject(new Error('no kit')),
    Worker: class { constructor() { fakes.last = this; } postMessage() {} terminate() {} } };
  const had = Object.fromEntries(Object.keys(fakes).map(k => [k, Object.getOwnPropertyDescriptor(globalThis, k)]));
  for (const [k, value] of Object.entries(fakes)) Object.defineProperty(globalThis, k, { value, configurable: true, writable: true });
  const error = console.error;
  console.error = () => {};
  let lost = 0;
  const r = sceneRenderer('d', { retries: [1e6], lost: () => lost++ });
  try {
    r.mount(el());
    const session = () => r.accept({ source: 'scene', scene: 1, w: 10, h: 20 }, null);
    const state = n => fakes.last.onmessage({ data: { t: 'state', stats: { mode: 'frames', drawn: 0, cut: 0, missing: 0, lost: n } } });
    session();
    const seen = [0, 1, 1, 2].map(n => { state(n); return lost; });
    assert.deepEqual(seen, [0, 1, 1, 2]);
    fakes.last.onerror({ message: 'gone' });   // it failed; a new session starts another, which counts from 0
    assert.equal(lost, 2);
    session();
    state(1);
    assert.equal(lost, 3);
  } finally {
    r.unmount();
    console.error = error;
    for (const [k, d] of Object.entries(had)) if (d) Object.defineProperty(globalThis, k, d); else delete globalThis[k];
  }
});

test('a first draw that takes seconds keeps its worker; a draw after it that stops answering ends it', () => {
  assert.ok(FIRST_DRAW_MS < START_MS && FIRST_DRAW_MS >= 4000);   // first: an unbounded allowance would loop below, not fail
  const el = () => ({ style: {}, append() {}, after() {}, remove() {}, querySelectorAll: () => [], getBoundingClientRect: () => ({ width: 10, height: 20 }),
    transferControlToOffscreen: () => ({}) });
  let now = 0, beat = null;
  const fakes = { document: { createElement: el }, window: {}, location: { href: 'http://x/' }, getComputedStyle: () => ({ position: 'relative' }),
    OffscreenCanvas: class {}, ResizeObserver: class { observe() {} disconnect() {} }, fetch: () => new Promise(() => {}),
    performance: { now: () => now }, setInterval: fn => { beat = fn; return 1; }, clearInterval: () => {},
    Worker: class { constructor() { fakes.last = this; this.ended = false; } postMessage() {} terminate() { this.ended = true; } } };
  const had = Object.fromEntries(Object.keys(fakes).map(k => [k, Object.getOwnPropertyDescriptor(globalThis, k)]));
  for (const [k, value] of Object.entries(fakes)) Object.defineProperty(globalThis, k, { value, configurable: true, writable: true });
  const error = console.error;
  console.error = () => {};
  const r = sceneRenderer('d', { retries: [1e6] });
  const silent = ms => { for (let t = 0; t < ms; t += PING_MS) { now += PING_MS; beat(); } };
  try {
    r.mount(el());
    r.accept({ source: 'scene', scene: 1, w: 10, h: 20 }, null);
    const w = fakes.last, say = data => w.onmessage({ data });
    say({ t: 'up' });
    say({ t: 'scripted' });
    say({ t: 'kit' });
    silent(FIRST_DRAW_MS - 2 * PING_MS);   // MEASURED first draws of 1.5-2.4 s on a loaded box: 4 lost pings ended them
    assert.equal(w.ended, false);
    say({ t: 'state', stats: { mode: 'scene', drawn: 1, cut: 0, missing: 0 } });
    silent((PINGS_LOST - 1) * PING_MS);
    assert.equal(w.ended, false);
    silent(2 * PING_MS);
    assert.equal(w.ended, true);
    assert.equal(r.stats().hung, 1);
  } finally {
    r.unmount();
    console.error = error;
    for (const [k, d] of Object.entries(had)) if (d) Object.defineProperty(globalThis, k, d); else delete globalThis[k];
  }
});

test('a worker that hangs in its first draw is ended at FIRST_DRAW_MS; the next session starts another, at most STARTS (SEC-3489 FU-2)', () => {
  const el = () => ({ style: {}, append() {}, after() {}, remove() {}, querySelectorAll: () => [], getBoundingClientRect: () => ({ width: 10, height: 20 }),
    transferControlToOffscreen: () => ({}) });
  let now = 0, beat = null, made = 0;
  const fakes = { document: { createElement: el }, window: {}, location: { href: 'http://x/' }, getComputedStyle: () => ({ position: 'relative' }),
    OffscreenCanvas: class {}, ResizeObserver: class { observe() {} disconnect() {} }, fetch: () => new Promise(() => {}),
    performance: { now: () => now }, setInterval: fn => { beat = fn; return 1; }, clearInterval: () => { beat = null; },
    Worker: class { constructor() { made++; fakes.last = this; this.ended = null; } postMessage() {} terminate() { this.ended = now; } } };
  const had = Object.fromEntries(Object.keys(fakes).map(k => [k, Object.getOwnPropertyDescriptor(globalThis, k)]));
  for (const [k, value] of Object.entries(fakes)) Object.defineProperty(globalThis, k, { value, configurable: true, writable: true });
  const error = console.error;
  console.error = () => {};
  const renderers = [];
  try {
    // a worker that says canvaskit.js is in, then hangs in its first draw: ended FIRST_DRAW_MS after, never before
    const hang = r => {
      r.accept({ source: 'scene', scene: 1, w: 10, h: 20 }, null);
      const w = fakes.last;
      if (w.ended !== null || !beat) return null;
      w.onmessage({ data: { t: 'up' } });
      w.onmessage({ data: { t: 'scripted' } });
      const at = now;
      for (let i = 0; i < 1000 && w.ended === null; i++) { now += PING_MS; beat(); }
      return w.ended - at;
    };
    const one = sceneRenderer('d', { retries: [1e6] });
    renderers.push(one);
    one.mount(el());
    assert.equal(hang(one), FIRST_DRAW_MS);
    assert.deepEqual([one.stats().mode, one.stats().hung], ['frames', 1]);
    one.accept({ source: 'scene', scene: 1, w: 10, h: 20 }, null);   // a new session: a new worker, which draws
    const w = fakes.last;
    w.onmessage({ data: { t: 'up' } });
    w.onmessage({ data: { t: 'scripted' } });
    w.onmessage({ data: { t: 'kit' } });
    w.onmessage({ data: { t: 'state', stats: { mode: 'scene', drawn: 1, cut: 0, missing: 0 } } });
    assert.deepEqual([one.stats().mode, one.stats().worker, made], ['scene', true, 2]);

    made = 0;
    const capped = sceneRenderer('d', { retries: [1e6] });
    renderers.push(capped);
    capped.mount(el());
    const ends = [];
    assert.ok(STARTS >= 1 && STARTS <= 3, `${STARTS}`);   // the cap SEC-3489 read: 3 workers x FIRST_DRAW_MS a session
    for (let i = 0; i < 10; i++) { const ms = hang(capped); if (ms !== null) ends.push(ms); }
    assert.equal(made, STARTS);
    assert.deepEqual(ends, Array(STARTS).fill(FIRST_DRAW_MS));
    assert.deepEqual([capped.stats().hung, capped.stats().worker, capped.stats().mode], [STARTS, false, 'frames']);
  } finally {
    for (const r of renderers) r.unmount();
    console.error = error;
    for (const [k, d] of Object.entries(had)) if (d) Object.defineProperty(globalThis, k, d); else delete globalThis[k];
  }
});

test('a padded backing store is cut to its bounds; a picture larger than its layer is not', () => {
  const img = (w, h, format = IMG_FORMAT.RGBA8) => ({ w, h, format }), all = [0, 0, 1, 1];
  const at3 = { type: 'image', scale: 3, gravity: GRAVITY.LEFT };
  // MEASURED 12-17, Wikipedia home: a 289 x 34 pt label in an 896 x 102 buffer, a 224 x 38 pt one in 672 x 128
  assert.deepEqual(padded(img(896, 102), at3, all, 289, 34), [0, 0, 867 / 896, 1]);
  assert.deepEqual(padded(img(672, 128), at3, all, 224, 38), [0, 0, 1, 114 / 128]);
  assert.equal(padded(img(432, 69), at3, all, 144, 23), all);                          // the bounds' own size
  assert.equal(padded(img(250, 296), at3, all, 40 / 3, 40 / 3), all);                  // a photo far larger than its layer
  assert.equal(padded(img(59, 42), at3, all, 20 / 3, 14 / 3), all);                    // not whole blocks
  assert.equal(padded(img(896, 102), { ...at3, type: 'surface' }, all, 289, 34), all); // a surface is its own size
  const part = [0, 0.1, 1, 0.8];
  assert.equal(padded(img(896, 102), at3, part, 289, 34), part);                      // the app chose a contentsRect
  assert.equal(padded(img(PAD_BLOCK * 20, 30), at3, all, (PAD_BLOCK * 20 - PAD_MOST) / 3, 10), all);   // past PAD_MOST
  assert.equal(padded(img(896, 102), { ...at3, scale: 0 }, all, 289, 34), all);
  // a text mask scaled into its layer is a backing store (512 px into 486, drawn 1:1 on the device); a picture is not
  const resize = { ...at3, gravity: GRAVITY.RESIZE };
  assert.deepEqual(padded(img(512, 54, IMG_FORMAT.A8), resize, all, 162, 18), [0, 0, 486 / 512, 1]);
  assert.equal(padded(img(128, 128), resize, all, 40, 40), all);
  assert.equal(padded(img(120, 80), resize, all, 20, 40 / 3), all);                   // fix-type's thumbnail, twice its size
});

test('a motion that would be drawn soft waits behind the last sharp drawing, then plays from its start with its own pictures', () => {
  const { h, tile } = shownTile();
  const seen = [];
  let cut = 0;
  tile.drawer = { draw: () => { seen.push(tile.drawnAt); return { over: false, waiting: 0, later: false, missing: 0, cut, drawn: 1 - cut }; } };
  const flushed = [];
  tile.surface.flush = () => flushed.push(tile.frameMedia);
  tile.images.setFrameBitmap = () => true;
  h.t += 500; tile.schedule(); h.run();
  assert.equal(tile.sharp, true);
  tile.session.scene.slides = () => true;                        // something large slides
  const kept = flushed.length, t0 = tile.session.clock.now();
  cut = 0.4; h.t += 16; tile.schedule(); h.run();
  assert.equal(flushed.length, kept);                            // not shown: the sharp one stays
  assert.equal(h.told.at(-1).mode, 'scene');
  for (let i = 1; i <= 4; i++) { h.t += 33; tile.bitmap({ close() {} }, t0 + 0.033 * i); h.run(); }
  assert.equal(flushed.length, kept);
  h.t += HOLD_LEAST_MS; tile.schedule(); h.run();                 // it is in: from its start, late by as much as it was held
  assert.ok(tile.behind > 0.2 && tile.drawnAt < t0 + 0.06, `${tile.behind} ${tile.drawnAt - t0}`);
  for (let i = 0; i < 12; i++) { h.t += 16; h.run(); }
  const pictures = [...new Set(flushed.slice(kept))].filter((m) => m > t0);
  assert.equal(pictures.length, 4);                              // each picture at its moment, none skipped
  assert.deepEqual(pictures, [...pictures].sort((a, b) => a - b));
  cut = 0; h.t += 16; tile.schedule(); h.run(); h.t += 16; h.run();
  assert.deepEqual([tile.behind, tile.ring.length, tile.sharp], [0, 0, true]);
});

test('a stream that starts over does not show a soft picture between two drawings', () => {
  const { h, tile, send, snapshot, last } = shownTile();
  tile.reset(); tile.schedule(); h.run();
  assert.equal(last().mode, 'scene');
  send(snapshot(1, 20)); h.t += 100; h.run();
  assert.equal(last().mode, 'scene');
});

test('the drawing runs further behind a link that bunches, and goes back when it is steady, never by a jump', () => {
  let t = 0;
  const c = new Clock({ jitter: 0.05, now: () => t, adapt: true });
  const run = (late) => { let was = null; for (let i = 0; i < 300; i++) { t += 1 / 60; c.observe(t - 0.1 - (i % 6 === 0 ? late : 0)); const n = c.now(); if (was !== null) assert.ok(n >= was); was = n; } };
  run(0); assert.ok(Math.abs(c.jitter - 0.05) < 0.01, `${c.jitter}`);
  run(0.12); assert.ok(c.jitter > 0.12 && c.jitter < 0.15, `${c.jitter}`);
  c.setRate(t - 3, 1); const before = c.now(); t += 1 / 60; assert.ok(c.now() >= before);   // a late word that it goes on moves nothing
  run(0); assert.ok(c.jitter < 0.06, `${c.jitter}`);
});

// The CLOCK's rate field: kit 4.38.48 writes the screen's scale there, a right one the time scale. The page draws the same for both.
// One run of a device: its clock at `speed` of ours, a CLOCK each second of its own, a commit each 33 ms from `touch` on, each
// message read `late(i)` s late by the box and come `link(i)` s later. Returns the worst error of a moment drawn as sure, in our
// seconds, and when it was first sure.
function clockRun({ speed, said, touch = 0, late = () => 0, link = () => 0.05, seconds = 20 }) {
  let t = 0; const c = new Clock({ jitter: 0.05, now: () => t, adapt: true }), media = x => 1000 + x * speed, ev = [];
  for (let x = touch, i = 0; x < seconds; x += 1 / speed, i++) { const read = x + late(i); ev.push([read + link(i), () => c.setRate(media(x), said, (7000 + read) * 1e9)]); }
  for (let x = touch, i = 0; x < seconds; x += 0.033, i++) ev.push([x + link(i), () => c.observe(media(x))]);
  ev.push([link(0), () => c.observe(media(0))]);   // the HELLO
  ev.sort((a, b) => a[0] - b[0]);
  let worst = 0, sureAt = null;
  for (let k = 0, i = 0; i < seconds * 60; i++) {
    const x = i / 60; while (k < ev.length && ev[k][0] <= x) { t = ev[k][0]; ev[k++][1](); }
    t = x; const n = c.now(); if (n === null || !c.sure()) continue;
    sureAt ??= x; if (x > touch) worst = Math.max(worst, (n - media(x)) / speed);   // ahead of the device: a moment that has not been
  }
  return { worst, sureAt, rate: c.rate };
}

test("the device's clock is timed by the page, whatever its CLOCKs say, at any screen scale and any time scale", () => {
  for (const speed of [1, 0.5, 0.25, 0.1]) for (const said of [1, 2, 3, speed]) {
    const r = clockRun({ speed, said, seconds: 20 / speed });
    assert.ok(Math.abs(r.rate - speed) < 0.001 && r.worst < 0.02, `clock ${speed}, field ${said}: ${JSON.stringify(r)}`);
  }
});

test('a screen that was still is drawn from its first touch, and never on a clock that is not sure', () => {
  const first = clockRun({ speed: 1, said: 3, touch: 2.5 });
  assert.ok(first.sureAt < 2.6, JSON.stringify(first));            // the first word after the HELLO is enough
  const late = clockRun({ speed: 1, said: 3, late: i => (i ? 0 : 0.32) });   // Ignite, MEASURED: the first CLOCK read 0.32 s late
  assert.ok(late.rate === 1 && late.worst < 0.02, JSON.stringify(late));
  const link = clockRun({ speed: 1, said: 3, touch: 1.5, link: i => 0.115 + (i % 5 === 0 ? 0.3 : 0) });   // and a link that holds one in five
  assert.ok(link.rate === 1 && link.worst < 0.02 && link.sureAt < 2.2, JSON.stringify(link));
});

test('a page that joins late trusts the HELLO and first CLOCK when their stamps agree, and does not run behind for the burst it joined in', () => {
  let t = 100; const join = (speed, off) => {
    const c = new Clock({ jitter: 0.05, now: () => t, adapt: true });
    c.hello(1000, 7e9); for (let i = 0; i < 40; i++) c.observe(1000 + i / 40 * 60 * speed); c.setRate(1000 + 60 * speed, 3, (67 + off) * 1e9);   // a minute, in one go
    return c;
  };
  const c = join(1, 0); assert.equal(c.sure(), true);
  for (let i = 0; i < 30; i++) { t += 1 / 60; c.observe(1060 + (t - 100)); c.now(); }
  assert.ok(Math.abs(c.now() - (1060 + t - 100 - 0.05)) < 0.01, `${c.now() - 1060 - t + 100}`);
  assert.equal(join(1, 2.57).sure(), false);                       // a device whose clock paused: Ignite, MEASURED
  assert.equal(join(0.5, 30).sure(), false);
});

test('a pause between two CLOCKs is not a slower clock, and a clock that hears nothing says so', () => {
  let t = 0; const c = new Clock({ jitter: 0.05, now: () => t, adapt: true }), clock = m => c.setRate(m, 3, (1 + t) * 1e9);
  clock(10); assert.equal(c.sure(), false);                       // one word: how fast it runs is not known
  t = 1; clock(11); c.now(); assert.deepEqual([c.rate, c.sure()], [1, true]);
  t = 1 + HEARD_S; c.now(); assert.equal(c.sure(), true);
  t = 4; c.now(); assert.equal(c.sure(), false);                  // `frame freeze`: no word for 3 s
  t = 5; clock(12.3); assert.equal(c.rate, 1);                    // 1.3 s of its time in 4 s of ours: it stood still
  assert.ok(Math.abs(c.now() - 12.25) < 0.01 && c.sure());        // and it is where the device is now, not where it would have been
  t = 6; clock(13.3); c.now(); assert.deepEqual([c.rate, c.sure()], [1, true]);
  t = 8; clock(14.3); assert.equal(c.rate, 1); t = 10; clock(15.3); assert.equal(c.rate, 0.5);   // twice the same: it is slower
  t = 11; clock(15.3); assert.deepEqual([c.rate, c.now()], [0, 15.3]);                           // it stands, and says so
  c.observe(15.3 + 1 / 60); assert.equal(c.now(), 15.3 + 1 / 60);                                 // a step is shown at once
  t = 12; clock(16.3); assert.equal(c.rate, 1);
  t = 13; clock(2); assert.deepEqual([c.rate, c.sure()], [1, false]);                             // started again under the same name
});

test('a CLOCK that can only mean the rate is taken at its word at once: 1 on a 3x screen, 0 as it stands, however soon after the last one', () => {
  let t = 0; const c = new Clock({ jitter: 0.05, now: () => t, adapt: true }), clock = (m, said) => c.setRate(m, said, (1 + t) * 1e9);
  c.hello(10, 1e9, 3); clock(10, 1); assert.deepEqual([c.rate, c.sure()], [1, true]);
  t = 0.1; clock(10.1, 0); assert.deepEqual([c.rate, c.now(), c.sure()], [0, 10.1, true]);          // frozen 0.1 s after the last CLOCK
  t = 9; assert.deepEqual([c.now(), c.sure()], [10.1, true]);
  clock(10.1, 1); t = 9.1; c.observe(10.2); assert.ok(c.rate === 1 && c.sure() && Math.abs(c.now() - 10.15) < 0.01, `${c.now()}`);   // and on
  clock(10.2, 0.25); assert.deepEqual([c.rate, c.sure()], [0.25, true]);
  const old = new Clock({ jitter: 0.05, now: () => t, adapt: true });                                // today's kits: the scale, which says nothing
  old.hello(10, 1e9, 3); old.setRate(10, 3, 1e9); assert.deepEqual([old.rate, old.sure()], [1, false]);
  const one = new Clock({ jitter: 0.05, now: () => t, adapt: true });                                // a 1x screen: 1 may be either
  one.hello(10, 1e9, 1); one.setRate(10, 1, 1e9); assert.equal(one.sure(), false);
});

test('what moves is left to the pictures until the common effects are ready, for a stated time at most; a still screen is drawn meanwhile', () => {
  for (const slow of [false, true]) {
    const { h, tile, send, commit, last } = shownTile(), warmer = { at: 0, get common() { return this.at >= 3; }, step() { if (this.at === 5) return false; this.at++; return true; }, delete() {} };
    const timers = () => { for (const [i, t] of h.timers.entries()) if (t && t.at <= h.t) { h.timers[i] = null; t.f(); } };
    tile.warmer = warmer;
    tile.session.scene.motion = () => ({ moving: true, next: Infinity });
    send(commit(2, 5));
    h.t += 100; h.run();
    assert.equal(last().mode, 'frames');                                    // told: the page shows its pictures
    if (slow) { h.gpu = false; for (let i = 0; i < COLD_MOST_MS / 50; i++) { h.t += 50; timers(); h.run(); } h.gpu = true; assert.equal(warmer.at < 3, true); }
    for (let i = 0; i < 40; i++) { h.t += 20; timers(); h.run(); }
    assert.equal(slow || warmer.common, true);
    assert.equal(tile.cold(), false);
  }
  assert.ok(FIRST > 20 && WARM.length > FIRST && WARM.every(w => w && typeof w[1] === 'function') && new Set(WARM.map(w => w[0])).size === WARM.length);
});

test('a feed that starts over: a layer keeps its picture until its own word comes, marked old; the same layer at the same size only', () => {
  const s = new Session({ clock: { t: 0, observe() {}, setRate() {}, now() { return 0; } } }), img = hash => ({ type: 'image', hash, w: 10, h: 10, format: 0, scale: 1, rect: [0, 0, 1, 1], center: [0, 0, 1, 1], gravity: 0, minFilter: 0, magFilter: 0, flipped: false });
  const A = 'a'.repeat(32), B = 'b'.repeat(32), start = (media, seq, more) => { s.receive({ tag: TAG.SNAPSHOT, seq, media, display: 1, ops: [{ op: OP.CTX, ctx: 1, root: 1 }, ...box(1, 1, 400, 800), ...more, { op: OP.KIDS, id: 1, kids: [2, 3] }] }); };
  const wait = { unsupported: ['contents', 'shapeProps'] }, n = id => s.scene.nodes.get(id);
  start(1, 1, [...box(2, 1, 50, 20, { contents: img(A), position: [0, 100] }), ...box(3, 1, 50, 20, { contents: img(A) })]);
  start(2, 5, [...box(2, 1, 50, 20, { ...wait, position: [0, 100] }), ...box(3, 1, 60, 20, wait)]);
  assert.deepEqual([n(2).old, n(2).contents.hash, n(2).unsupported], [true, A, ['shapeProps']]);
  assert.deepEqual([n(3).old, n(3).contents, n(3).unsupported], [false, null, wait.unsupported]);   // another size: another picture
  assert.equal(s.scene.missed(2.1), false);                                                          // nothing had moved
  start(2.5, 9, [...box(2, 1, 50, 20, { ...wait, position: [0, 60] }), ...box(3, 1, 60, 20, wait)]);
  assert.equal(n(2).old, true);                                                                       // and over a second start
  assert.deepEqual([s.scene.missed(2.6), s.scene.missed(2.51 + MISSED_S)], [true, false]);               // it had moved, unsaid: where it is now is not sure
  s.receive({ tag: TAG.COMMIT, seq: 10, media: 3.1, ops: [{ op: OP.PROPS, id: 2, props: { contents: img(B), unsupported: [] } }] }); s.drain(4);
  assert.deepEqual([n(2).old, n(2).contents.hash], [false, B]);
  start(5, 20, box(2, 1, 50, 20, wait)); assert.equal(n(2).old, true);
  s.receive({ tag: TAG.COMMIT, seq: 21, media: 5.1, ops: [{ op: OP.PROPS, id: 2, props: { unsupported: ['contents'] } }] }); s.drain(6);
  assert.deepEqual([n(2).old, n(2).contents], [false, null]);                                         // a new picture is on its way: the old one is not it
});

test('what is told before the feed starts over is not taken for missed', () => {
  const { h, tile, send, commit, snapshot } = shownTile();
  h.t = 1000; send(commit(2, 30)); send({ tag: TAG.HELLO, size: [400, 800], scale: 3, media: 1 }); send(snapshot(9, 30));
  assert.equal(tile.session.scene.missed(1.1), false);
  h.t = 1200; send({ tag: TAG.HELLO, size: [400, 800], scale: 3, media: 1.2 }); send(snapshot(12, 90));
  assert.equal(tile.session.scene.missed(1.3), true);                                                // twice within a second, and moved unsaid
  h.t = 9000; send({ tag: TAG.HELLO, size: [400, 800], scale: 3, media: 9 }); send(snapshot(15, 10));
  assert.equal(tile.session.scene.missed(9.1), false);                                               // once: a new beginning
});

test('what the feed does not say fully is told: a picture cut to its ink, a fade between two pictures; a hidden blend isolates nothing', () => {
  const sym = (w, h, gravity = GRAVITY.RESIZE) => ({ type: 'image', hash: 'c'.repeat(32), w, h, format: IMG_FORMAT.A8, scale: 3, rect: [0, 0, 1, 1], center: [0, 0, 1, 1], gravity, minFilter: 0, magFilter: 0, flipped: false });
  const make = (more, w = 10.33, h = 14) => { const s = new Session({ clock: { observe() {}, setRate() {}, now() { return 0; } } }).scene; s.apply({ tag: TAG.SNAPSHOT, seq: 1, media: 0, display: 1, ops: [{ op: OP.CTX, ctx: 1, root: 1 }, ...box(1, 1, 400, 800), ...box(2, 1, w, h, more), { op: OP.KIDS, id: 1, kids: [2] }] }); return s; };
  const why = (s, t = 0) => Object.keys(compose(s, t).stats.unsupported);
  assert.deepEqual(why(make({ contents: sym(21, 36) })), ['cut contents cropped']);                          // a Settings row's arrow
  assert.deepEqual(why(make({ contents: sym(33, 57, GRAVITY.RESIZE_ASPECT) }, 16.33, 23)), ['cut contents cropped']);   // the back arrow
  assert.deepEqual(why(make({ contents: sym(31, 42) })), []);                                                // it fills its layer
  assert.deepEqual(why(make({ contents: sym(30, 30, GRAVITY.RESIZE_ASPECT) }, 20, 20)), []);                 // an app's icon, enlarged in its own shape
  assert.deepEqual(why(make({ contents: sym(52, 52) }, 20, 20)), ['cut contents cropped']);                  // a symbol, though of its layer's shape
  assert.deepEqual(why(make({ contents: sym(66, 48, GRAVITY.RESIZE_ASPECT) }, 27.33, 20)), ['cut contents cropped']);   // the list symbol: 0.6 % off
  assert.deepEqual(why(make({ contents: { ...sym(21, 36), format: IMG_FORMAT.RGBA8 } })), []);
  assert.deepEqual(why(make({ contents: sym(562, 184) }, 125.33, 24)), ['cut contents sheet']);              // Wikipedia's name: a white block beside it on the same sheet, and the feed does not say which part is meant
  assert.deepEqual(why(make({ contents: sym(78, 54) }, 12, 17)), ['cut contents sheet']);                    // a small symbol's sheet, hardly higher than the layer
  assert.deepEqual(why(make({ contents: sym(120, 90) }, 20, 15)), []);                                       // a large picture made smaller in its own shape
  assert.deepEqual(why(make({ contents: { ...sym(562, 184), rect: [0.33, 0.6, 0.67, 0.39] } }, 125.33, 24)), []);   // the part is said
  assert.deepEqual(why(make({ contents: { ...sym(562, 184), format: IMG_FORMAT.RGBA8 } }, 125.33, 24)), []); // a photo stretched is the app's choice
  const s = make({ background: WHITE });
  s.apply({ tag: TAG.COMMIT, seq: 2, media: 1, ops: [{ op: OP.ANIM, id: 2, key: 'k', anim: { kind: ANIM_KIND.TRANSITION, begin: 1, duration: 0.25, speed: 1, transition: { type: 'fade' } } }] });
  assert.deepEqual([why(s, 1.1), compose(s, 1.1).next, why(s, 1.26)], [['cut animation'], 1.25, []]);
});

test("a square box inside a capsule is told, not drawn: a switch's knob, on, off and between; not a fill of the track, a badge or a bar of its own", () => {
  const at = (id, x, y, w, h, more) => box(id, 1, w, h, { position: [x + w / 2, y + h / 2], ...more });
  const why = (knob, track = { cornerRadius: 14 }, wrap = true) => {
    const s = new Session({ clock: { observe() {}, setRate() {}, now() { return 0; } } }).scene;
    s.apply({ tag: TAG.SNAPSHOT, seq: 1, media: 0, display: 1, ops: [{ op: OP.CTX, ctx: 1, root: 1 }, ...box(1, 1, 400, 800), ...at(2, 300, 100, 63, 28), ...at(3, 0, 0, 63, 28, { background: WHITE, ...track }),
      ...(wrap ? [...at(4, knob[0], knob[1], knob[2], knob[3]), ...at(5, 0, 0, knob[2], knob[3], { background: WHITE, ...knob[4] })] : at(5, ...knob.slice(0, 4), { background: WHITE, ...knob[4] })),
      { op: OP.KIDS, id: 1, kids: [2] }, { op: OP.KIDS, id: 2, kids: [3, wrap ? 4 : 5] }, ...(wrap ? [{ op: OP.KIDS, id: 4, kids: [5] }] : [])] });
    return Object.keys(compose(s, 0).stats.unsupported);
  };
  for (const x of [2, 12, 24]) for (const wrap of [true, false]) assert.deepEqual(why([x, 2, 37, 24], undefined, wrap), ['cut corners not said'], `${x} ${wrap}`);
  assert.deepEqual(why([24, 2, 37, 24, { cornerRadius: 12 }]), []);        // said: drawn
  assert.deepEqual(why([0, 0, 30, 28]), []);                               // fills the track from its edge
  assert.deepEqual(why([24, 10, 8, 8]), []);                               // a dot
  assert.deepEqual(why([24, 2, 37, 24], { cornerRadius: 4 }), []);         // in a box that is no capsule
});

test('a blinking bar between two pixels is told; on whole pixels, or a still or broad one, is drawn', () => {
  const why = (x, w = 2, blink = true, scale = 3) => {
    const s = new Session({ clock: { observe() {}, setRate() {}, now() { return 0; } } }).scene;
    s.apply({ tag: TAG.SNAPSHOT, seq: 1, media: 0, display: 1, ops: [{ op: OP.CTX, ctx: 1, root: 1 }, ...box(1, 1, 400, 800), ...box(2, 1, w, 22, { position: [x + w / 2, 100], cornerRadius: 1 }), { op: OP.KIDS, id: 1, kids: [2] },
      ...(blink ? [{ op: OP.ANIM, id: 2, key: 'blink', anim: { kind: ANIM_KIND.KEYFRAME, begin: 0, duration: 1, speed: 1, timeOffset: 0, repeat: 1e38, repeatDuration: 0, flags: 8, fill: 0, keyPath: 'opacity', calc: 1, values: [[1], [0]], keyTimes: [0, 0.5], tfs: [], path: null, rotationMode: 0 } }] : [])] });
    return Object.keys(compose(s, 0.1, { scale, size: [400 * scale, 800 * scale] }).stats.unsupported);
  };
  assert.deepEqual(why(67.5), ['cut cursor between pixels']);
  assert.deepEqual(why(82.83), ['cut cursor between pixels']);
  assert.deepEqual([why(32), why(67.5, 2, true, 2), why(67.5, 2, false), why(67.5, 20)], [[], [], [], []]);
});

test('a turned layer keeps its size on the way: half a turn goes through a quarter, and a flip, a move and a scale mix as before', () => {
  const at = (from, to, f) => sample([{ kind: ANIM_KIND.BASIC, key: KEY.TRANSFORM, begin: 0, duration: 1, speed: 1, timeOffset: 0, repeat: 0, repeatDuration: 0, flags: 0, fill: 3, from, to, by: null, tf: null }], null, f).map(x => +x.toFixed(3) + 0);
  const flat = (a, b, c, d, x = 0, y = 0) => [a, b, 0, 0, c, d, 0, 0, 0, 0, 1, 0, x, y, 0, 1], one = flat(1, 0, 0, 1), e = 0.01, k = Math.cos(e);
  const mid = at(flat(-k, -Math.sin(e), Math.sin(e), -k), one, 0.5);
  assert.ok(Math.abs(Math.hypot(mid[0], mid[1]) - 1) < 0.002 && Math.abs(mid[0]) < 0.01, `${mid}`);
  assert.deepEqual(at(flat(-1, 0, 0, 1), one, 0.5), flat(0, 0, 0, 1));
  assert.deepEqual(at(flat(2, 0, 0, 2, 10, 20), one, 0.5), flat(1.5, 0, 0, 1.5, 5, 10));
});

test('only a large layer that really slides, scales or turns holds the screen: a swap, a fade, a title or a cursor is shown at once', () => {
  const slides = (anim, w = 400, h = 700) => { const s = new Session({ clock: { observe() {}, setRate() {}, now() { return 0; } } }).scene;
    s.apply({ tag: TAG.SNAPSHOT, seq: 1, media: 0, display: 1, ops: [{ op: OP.CTX, ctx: 1, root: 1 }, ...box(1, 1, 400, 800), ...box(2, 1, w, h), { op: OP.KIDS, id: 1, kids: [2] }, ...(anim ? [{ op: OP.ANIM, id: 2, key: 'k', anim: { kind: ANIM_KIND.BASIC, begin: 0, duration: 1, speed: 1, timeOffset: 0, repeat: 0, repeatDuration: 0, flags: 0, fill: 0, by: null, tf: null, ...anim } }] : [])] });
    return [s.slides(0.5, 0.25 * 400 * 800), s.slides(1.5, 0.25 * 400 * 800)]; };
  const up = { keyPath: 'position', from: [200, 900], to: [200, 400] };
  assert.deepEqual(slides(up), [true, false]);                                     // and not after its end
  assert.deepEqual(slides({ keyPath: 'transform.scale.xy', from: [0.5], to: [1] }), [true, false]);
  assert.deepEqual([slides(null), slides({ keyPath: 'opacity', from: [0], to: [1] }), slides(up, 200, 44), slides({ ...up, from: [200, 400] })], [[false, false], [false, false], [false, false], [false, false]]);
  const { h, tile } = shownTile(); let cut = 0, flushed = 0;
  tile.drawer = { draw: () => ({ over: false, waiting: 0, later: false, missing: 0, cut, drawn: 1 - cut }) }; tile.surface.flush = () => flushed++;
  h.t += 500; tile.schedule(); h.run(); const before = flushed;
  cut = 0.4; h.t += 16; tile.schedule(); h.run();
  assert.deepEqual([flushed, tile.wait], [before + 1, null]);                      // a swap: soft in part, and on the screen
});

test('a screen that stood still answers at once and from the start of the motion; the buffer comes in while it moves, never by a jump', () => {
  for (const late of [0, 0.2]) {
    let t = 100; const c = new Clock({ jitter: 0.05, now: () => t, adapt: true }), D = 0.14;
    c.hello(10 - D, 1e9, 3); c.setRate(10 - D, 1, 1e9);
    for (let i = 0; i < 120; i++) { t += 1 / 60; if (i % 30 === 0) c.observe(10 + t - 100 - D); c.now(); }
    const media = 10 + t - 100 - D - late; c.observe(media); c.begin(media);       // `late`: it waited behind pictures
    assert.ok(Math.abs(c.now() - media - 1 / 60) < 1e-6, `${late}: ${c.now() - media}`);
    let was = c.now(); for (let i = 0; i < 120; i++) { t += 1 / 60; c.observe(10 + t - 100 - D); const n = c.now(), d = (n - was) * 60; assert.ok(d > 0.87 && d < 1.13, `${late} ${i}: ${d}`); was = n; }
    assert.ok(Math.abs(10 + t - 100 - D - c.now() - 0.05) < 0.012, `${late}: ${10 + t - 100 - D - c.now()} behind`);
  }
});

test('the sides of a large continuous corner are told as near and drawn all the same; not a small, a round or a turned one', () => {
  const near = (r, more = {}) => {
    const s = new Session({ clock: { observe() {}, setRate() {}, now() { return 0; } } }).scene;
    s.apply({ tag: TAG.SNAPSHOT, seq: 1, media: 0, display: 1, ops: [{ op: OP.CTX, ctx: 1, root: 1 }, ...box(1, 1, 402, 874), ...box(2, 1, 402, 874, { position: [201, 437], flags: 0x2 | 0x4, cornerRadius: r, cornerCurve: 1, ...more }), { op: OP.KIDS, id: 1, kids: [2] }] });
    const l = compose(s, 0, { scale: 1, size: [402, 874] });
    return [l.near.length, l.stats.cuts, l.near[0] && [...l.near[0]].map(x => Math.round(x))];
  };
  assert.deepEqual(near(62), [4, 0, [0, 43, 4, 87]]);
  assert.deepEqual([near(38)[0], near(62, { cornerCurve: 0 })[0]], [0, 0]);
});

// ignite-scroll over 80 ms, MEASURED 12-22: the box sends 23 pictures of new rows before the commit that names them, and the commits after it, which only move
// the list, wait behind them. [when the page got it, when it was made (ms after the press), where it puts the list]. The device's own largest step is 99 points.
const GAP = [[114, 28, -39], [129, 44, -88], [150, 61, -137], [166, 78, -186], [183, 94, -235], [311, 128, -310], [312, 134, -334], [312, 144, -383], [312, 178, -441], [312, 196, -479], [313, 200, -527],
  [318, 228, -618], [331, 244, -618], [348, 261, -703], [366, 278, -703], [385, 294, -744], [396, 311, -783], [414, 328, -857], [433, 344, -857]];
test('commits that waited behind pictures are played, quickly, and not skipped: no step much larger than the device\'s own, and in time again after as long as the gap was', () => {
  const { h, tile, send, at } = shownTile(), y = () => tile.session.scene.nodes.get(1).position[0], T = 3000; let i = 0, was = 0, most = 0, there = null;
  for (h.t = 500; h.t < T; h.t += 500) { tile.session.clock.observe((h.t - 84) / 1000); tile.schedule(); h.run(); }   // the line takes 84 ms, and the page has known it for a while
  for (let f = 0; f < 30; f++) {
    const now = T + f * 1000 / 60;
    for (; i < GAP.length && T + GAP[i][0] <= now; i++) { h.t = T + GAP[i][0]; send({ tag: TAG.COMMIT, seq: i + 2, media: (T + GAP[i][1]) / 1000, ops: i === 5 ? [at(GAP[i][2]), { op: OP.KIDS, id: 1, kids: [] }] : [at(GAP[i][2])] }); }
    h.t = now; for (const x of h.timers) if (x && x.at <= now && !x.ran) { x.ran = true; x.f(); } h.run();
    most = Math.max(most, Math.abs(y() - was)); was = y(); if (now > T + 311 && there === null && !tile.session.pending.some(m => m.media <= tile.session.clock.now())) there = now - T - 311;
  }
  assert.ok(most <= 130, `a step of ${most} points`);
  assert.ok(there !== null && there <= 94 + 2 * 1000 / 60, `in time after ${there} ms`);   // the clock is 94 ms past the first of them, and twice the speed makes that up in 94
  assert.equal(y(), -857);
});

test('a list the page leads stays under the finger while the device follows: the lead counts from where the page measured it', () => {
  for (const says of [true, false]) {
    const h = fakeHost(), tile = new Tile(h), send = m => tile.accept({ source: 'scene', fls1: 1 }, encodeMessage(m)), y = v => ({ op: OP.PROPS, id: 2, props: { bounds: [0, v, 400, 800] } }), said = []; h.say = m => said.push(m);
    let list = null; const shift = () => -list.items.find(q => q.node?.id === 3).inst[I.H + 5];
    Object.assign(tile, { CK: {}, images: { keep() {}, put() {}, decodeMs: 0 }, drawer: { draw: (c, l) => { list = l; return { over: false, waiting: 0, later: false, missing: 0, cut: 0, drawn: 1 }; } } });
    tile.resize(400, 800); tile.accept({ source: 'scene', scene: 1, w: 400, h: 800 }, null); send({ tag: TAG.HELLO, size: [400, 800], scale: 3, media: 0 });
    send({ tag: TAG.SNAPSHOT, seq: 1, media: 0, display: 1, ops: [{ op: OP.CTX, ctx: 1, root: 1 }, ...box(1, 1, 400, 800), ...box(2, 1, 400, 800, { flags: 0x2 | 0x4 }), ...box(3, 1, 400, 4000, { background: { space: 0, r: 1, g: 0, b: 0, a: 1 } }), { op: OP.KIDS, id: 1, kids: [2] }, { op: OP.KIDS, id: 2, kids: [3] }] });
    h.run(); const rest = shift(); tile.pick(200, 400); assert.equal(said.at(-1).id, 2);
    tile.shiftBy(2, 0, 290, says ? 0 : undefined); h.run(); const off = [];
    for (let i = 1; i <= 29; i++) {                                                   // the device does the same 290 points; the page hears of each step one frame late
      const heard = said.filter(m => m.t === 'scrolled').at(-1)?.y ?? 0; h.t += 1000 / 60;
      send({ tag: TAG.COMMIT, seq: i + 1, media: h.t / 1000 - 0.1, ops: [y(10 * i)] }); tile.shiftBy(2, 0, 290 - heard, says ? heard : undefined); h.run(); off.push(Math.round(shift() - rest - 290));
    }
    assert.deepEqual([Math.min(...off), Math.max(...off)], says ? [0, 0] : [0, 10], JSON.stringify(off));   // a page that does not say it: one step of the device off, as before
  }
});

test('after a pause of the line the first commit is drawn at once; a list whose steps all came with it is in time again soon, a screen that was swapped is not played', () => {
  const run = list => {
    const { h, tile, send, at } = shownTile(), clock = () => tile.session.clock.now(), T = 3000, D = 134, seen = [];
    for (h.t = 500; h.t < T; h.t += 500) { tile.session.clock.observe((h.t - D) / 1000); tile.schedule(); h.run(); }
    let seq = 2; const from = [];                                                      // made each 17 ms; those of 100 to 380 ms wait and come at 614 (ignite-scroll, 230 ms)
    for (let made = 0; made < 1200; made += 17) from.push([made < 100 ? made + D : Math.max(614, made + D), made]);
    for (let f = 0, i = 0; f < 90; f++) {
      h.t = T + f * 1000 / 60; const now = h.t;
      for (; i < from.length && T + from[i][0] <= now; i++) { h.t = T + from[i][0]; send({ tag: TAG.COMMIT, seq: seq++, media: (T + from[i][1]) / 1000, ops: list || i < 6 ? [at(i)] : [{ op: OP.PROPS, id: 1, props: { opacity: 1 - i / 1000 } }] }); }
      h.t = now; for (const x of h.timers) if (x && x.at <= now && !x.ran) { x.ran = true; x.f(); } h.run();
      seen.push([Math.round(now - T), Math.round(1000 * tile.drawnAt - T), Math.round(1000 * clock() - T), !!tile.late]);
    }
    return seen;
  };
  const list = run(true), first = list.find(r => r[0] >= 614), soon = list.find(r => r[0] >= 614 + 400);
  assert.ok(first[1] >= 100 && first[1] <= 140, `the first of them at once: ${first}`);
  assert.ok(soon[0] - soon[1] <= D_LATE, `0.4 s later ${soon[0] - soon[1]} ms behind the device`);
  assert.ok(!run(false).some(r => r[3]), 'a swap is not played');
});
const D_LATE = 134 + 50 + 60;   // the line, the buffer, and what the buffer may still have to come in

test('a hole shows the device\'s picture only when that was made after its layer was there: made, shown again, put back, or moved with other contents', () => {
  const s = new Session({ clock: { observe() {}, setRate() {}, now() { return 0; } } }).scene, V = 0x4, pic = { type: 'image', hash: 'ab'.repeat(16), w: 40, h: 20, format: 0, scale: 1, rect: [0, 0, 1, 1], center: [0, 0, 1, 1], gravity: 10, minFilter: 0, magFilter: 0, flipped: false };
  const snap = (seq, media) => s.apply({ tag: TAG.SNAPSHOT, seq, media, display: 1, ops: [{ op: OP.CTX, ctx: 1, root: 1 }, ...box(1, 1, 400, 800), ...box(2, 1, 200, 200), ...box(3, 1, 40, 20, { contents: pic, flags: V }), { op: OP.KIDS, id: 1, kids: [2] }, { op: OP.KIDS, id: 2, kids: [3] }] });
  let seq = 1; const commit = (media, ...ops) => s.apply({ tag: TAG.COMMIT, seq: ++seq, media, ops }), props = (id, p) => ({ op: OP.PROPS, id, props: p });
  const since = (id = 3) => { let r = null; const walk = l => { for (const i of l) { if (i.node?.id === id && i.t === 'quad') r = i.since; if (i.items) walk(i.items); } }; walk(compose(s, 99).items); return r; };
  snap(1, 5); assert.equal(since(), -Infinity);                                      // a page that has just come: not known, so the picture shows
  commit(6, props(3, { contents: { ...pic, hash: 'cd'.repeat(16) } })); assert.equal(since(), -Infinity);   // another text in the same place: the old one stays until the new one is here
  commit(7, props(2, { position: [120, 100] })); assert.equal(since(), 6);           // but not where the list has moved since
  commit(8, props(2, { flags: V | 1 })); commit(9, props(2, { flags: V })); assert.equal(since(), 9);   // a screen that was hidden
  commit(10, { op: OP.KIDS, id: 2, kids: [] }); commit(11, { op: OP.KIDS, id: 2, kids: [3] }); assert.equal(since(), 11);
  commit(12, ...box(4, 1, 40, 20, { contents: pic }), { op: OP.KIDS, id: 2, kids: [3, 4] }); assert.deepEqual([since(3), since(4)], [11, 12]);
  seq = 20; snap(20, 13); assert.equal(since(), 11);                                 // the feed started over: what was known is as old as it was
  // the drawer: only the picture that is new enough goes under the drawing
  const cut = (since, pictured, frame = {}) => { const d = Object.assign(Object.create(Drawer.prototype), { images: { frame }, pictured, before: -Infinity, cuts: [], mark(f, H, r, v) { this.told = v; } }); d.cut({}, since); return [d.cuts.length, d.told, d.before]; };
  assert.deepEqual([cut(12, 11.9), cut(12, 12), cut(12, null), cut(undefined, 1), cut(12, 11, null)], [[0, 2, 12], [1, 1, -Infinity], [1, 1, -Infinity], [1, 1, -Infinity], [1, 2, -Infinity]]);
});

test('a hole that waits for a newer picture is drawn again when it comes, and after BEFORE_S with the one there is', () => {
  const { h, tile } = shownTile(), asked = []; let before = -Infinity;
  tile.drawer = { draw: (c, l, i, z, o) => { asked.push(o.pictured); return { over: false, waiting: 0, later: false, missing: 0.001, cut: 0, drawn: 0.999, before }; } };
  tile.session.clock.now = () => h.t / 1000; h.t = 5000; tile.frameMedia = 4.9; before = 4.95; tile.schedule(); h.run();
  assert.equal(asked.at(-1), 4.9);
  const next = Math.min(...h.timers.filter(Boolean).filter(x => x.at > h.t).map(x => x.at)); assert.ok(Math.abs(next - 5951) < 2, `${next}`);
  h.t = 5951; tile.schedule(); h.run(); assert.ok(asked.at(-1) > before);            // so the old picture counts as new enough
});

test('a hole whose picture is too old does not keep the page on its pictures: they are of the screen before as a whole', () => {
  const { h, tile } = shownTile(); let n = {};
  tile.drawer = { draw: () => ({ over: false, waiting: 0, later: false, missing: 0, cut: 0, drawn: 0.98, before: -Infinity, ...n }) };
  tile.session.clock.now = () => h.t / 1000; h.t = 5000; tile.frameMedia = 4.9;
  const draw = more => { n = more; h.t += 20; tile.shown = false; tile.could = -1e9; tile.schedule(); h.run(); return tile.shown; };
  assert.equal(draw({ cut: 0.02 }), true);                                           // a hole with the picture in it
  assert.equal(draw({ missing: 0.02, before: 4.95 }), true);                         // the same hole, its picture too old
  assert.equal(draw({ missing: 0.02 }), false);                                      // no picture at all: not yet
});

test('a hole that shows no picture does not hold the drawing back to the picture\'s time', () => {
  const { h, tile } = shownTile(), at = counter => { Object.assign(tile, { frameMedia: 4.9, drawnAt: 4.9, pictured: true, behind: 0 }); Object.assign(tile.counter, { cut: 0, missing: 0, ...counter }); return tile.drawTime(5); };
  assert.equal(at({ cut: 0.1 }), 4.9);          // in step with what shows in it
  assert.equal(at({ missing: 0.1 }), 5);
});

test('something large slides to the eye: a pixel or more; not a spring that comes to rest, not a scroll bar that fades, but a slow finger does', () => {
  const s = new Session({ clock: { observe() {}, setRate() {}, now() { return 0; } } }).scene; let seq = 1;
  s.apply({ tag: TAG.SNAPSHOT, seq, media: 5, display: 1, ops: [{ op: OP.CTX, ctx: 1, root: 1 }, ...box(1, 1, 402, 874), ...box(2, 1, 402, 600), ...box(3, 1, 3, 589), { op: OP.KIDS, id: 1, kids: [2, 3] }] });
  const commit = (media, ...ops) => s.apply({ tag: TAG.COMMIT, seq: ++seq, media, ops }), to = (id, x, y) => ({ op: OP.PROPS, id, props: { position: [x, y] } });
  const spring = (id, begin, from, to, more = {}) => ({ op: OP.ANIM, id, key: 'k', anim: { kind: ANIM_KIND.SPRING, keyPath: 'position', begin, duration: 1.2, speed: 1, timeOffset: 0, repeat: 0, repeatDuration: 0, fill: 0, flags: 0, from, to, spring: { mass: 1, stiffness: 300, damping: 34, velocity: 0 }, ...more } });
  assert.equal(s.strides(5.1, 0.25), false);
  commit(6, to(2, 0, 40)); assert.equal(s.strides(6.1, 0.25), true); assert.equal(s.strides(6.3, 0.25), false);
  for (let i = 1; i <= 15; i++) commit(6.3 + i / 60, to(2, 0, 40 + i * 0.02)); assert.equal(s.strides(6.56, 0.25), false);        // it comes to rest: 0.3 pt in all
  for (let i = 1; i <= 15; i++) commit(6.6 + i / 60, to(2, 0, 40.3 + i * 0.2)); assert.equal(s.strides(6.86, 0.25), true);         // a slow finger: each step is less than a pixel too
  commit(8, to(3, 0, 200)); assert.equal(s.strides(8.01, 0.25), false);                                                           // a scroll bar is not large
  commit(9, spring(2, 9, [0, 400], [0, 43.3]));
  assert.equal(s.motion(9.1).moving, true); assert.equal(s.strides(9.1, 0.25), true); assert.equal(s.motion(10.1).moving, true); assert.equal(s.strides(10.1, 0.25), false);
  commit(11, spring(3, 11, [0, 400], [0, 200])); assert.equal(s.motion(11.1).moving, true); assert.equal(s.strides(11.1, 0.25), false);
  seq = 30; s.apply({ tag: TAG.SNAPSHOT, seq, media: 12, display: 1, ops: [{ op: OP.CTX, ctx: 1, root: 1 }, ...box(1, 1, 402, 874), ...box(2, 1, 402, 600), { op: OP.PROPS, id: 2, props: { position: [0, 300] } }, { op: OP.KIDS, id: 1, kids: [2] }] });
  assert.equal(s.strides(12.1, 0.25), true);                                                                                      // moved while the feed said nothing
});

test('a page that draws quickly between two slow moments rests as short as the first time; one that is always slow, or a scene that costs too much, does not', () => {
  const rest = (b, t, over = false) => { b.drawn(t, SLOW_MS + 1, over); if (!over) b.drawn(t, SLOW_MS + 1, false); return b.until - t; };
  const b = new Backoff(); assert.equal(rest(b, 1000), BACKOFF_FIRST_MS);            // while the page starts
  for (let i = 0; i < 5; i++) b.drawn(2000 + i, 30, false);
  assert.equal(rest(b, 3000), BACKOFF_FIRST_MS);                                     // the first tap
  assert.equal(rest(b, 4000), BACKOFF_MS); assert.equal(rest(b, 6000), 2 * BACKOFF_MS);
  const c = new Backoff(); rest(c, 1000, true); for (let i = 0; i < 9; i++) c.drawn(2000 + i, 30, false); assert.equal(rest(c, 3000, true), BACKOFF_MS);
});

// A machine whose time goes by the pixels: `full` ms for the whole of a 1200 x 2400 canvas
function slowTile(full) {
  const { h, tile, send, commit } = shownTile(), sizes = [];
  h.surface = (_, w, hh) => { sizes.push([w, hh]); return { canvas: {}, flush() { h.t += full * w * hh / (1200 * 2400); }, done: () => true, delete() {} }; };
  tile.surface = null; tile.resize(1200, 2400); h.run();
  let seq = 1;
  const timers = () => { for (const [i, k] of h.timers.entries()) if (k && k.at <= h.t) { h.timers[i] = null; k.f(); } };
  return { h, tile, sizes, send, rest(ms) { for (const end = h.t + ms; h.t < end;) { h.t += 10; timers(); h.run(); } },
    move(n) { const took = []; for (let i = 0; i < n; i++) { h.t += 10; send(commit(++seq, seq)); const t = h.t; timers(); h.run(); took.push(h.t - t); } return took; } };
}

test('on a slow machine what moves is drawn smaller, and once at its full size when it rests', () => {
  const { tile, sizes, move, rest } = slowTile(200), took = move(12);
  assert.ok(took.slice(-6).every(ms => ms <= MOVE_MS), took.join(' '));
  assert.deepEqual(sizes, [[1200, 2400], [400, 800]]);   // one pixel a point, no less
  assert.equal(tile.counter.small, SIZES[3]);
  rest(1000 * CALM_S - 60); assert.deepEqual(sizes.length, 2);
  rest(400); assert.deepEqual([sizes.at(-1), tile.small, tile.shown], [[1200, 2400], 1, true]);
  move(9); assert.deepEqual(sizes.at(-1), [400, 800]);   // it is known now
  const quick = slowTile(20); quick.move(80); assert.deepEqual(quick.sizes, [[1200, 2400]]);
  // a list that a finger had moved is drawn at its full size as well, once it rests
  const led = slowTile(200); led.move(12); led.tile.track = { id: 1, y: 0 }; led.tile.shiftBy(1, 0, 40); led.rest(600);
  assert.equal(led.tile.small, SIZES[3]);   // the page still leads it
  led.tile.shiftBy(1, 0, 0); led.rest(1000 * CALM_S + 200); assert.deepEqual([led.sizes.at(-1), led.tile.small], [[1200, 2400], 1]);
});

test('a cursor that blinks does not keep the screen small: once nothing larger moves it is drawn at its full size, with half of the time left for other things', () => {
  const c = slowTile(200), blink = { kind: ANIM_KIND.BASIC, keyPath: 'opacity', begin: 0, duration: 1e6, speed: 1, timeOffset: 0, repeat: 0, repeatDuration: 0, flags: 0, fill: 0, from: [1], to: [0], by: null, tf: null };
  c.move(12); assert.equal(c.tile.small, SIZES[3]);
  c.h.t += 10; c.send({ tag: TAG.COMMIT, seq: 14, media: c.h.t / 1000, ops: [...box(7, 1, 2, 20), { op: OP.KIDS, id: 1, kids: [7] }, { op: OP.ANIM, id: 7, key: 'blink', anim: blink }] });
  c.rest(700); assert.equal(c.tile.small, SIZES[3]);          // a spinner that is soon gone turns smoothly
  c.rest(1000 * FIDGET_S); assert.equal(c.tile.small, 1);
  const { draws } = c.tile.counter, t = c.h.t, sizes = c.sizes.length; c.rest(4000);
  const n = c.tile.counter.draws - draws; assert.ok(n > 5 && n <= (c.h.t - t) / 400 + 1, `${n} drawings of 200 ms in ${c.h.t - t} ms`); assert.equal(c.sizes.length, sizes);
});

test('where a drawing at full size takes a second the page has its pictures while a cursor blinks, and the drawing again once it is gone', () => {
  const c = slowTile(900), blink = { kind: ANIM_KIND.BASIC, keyPath: 'opacity', begin: 0, duration: 1e6, speed: 1, timeOffset: 0, repeat: 0, repeatDuration: 0, flags: 0, fill: 0, from: [1], to: [0], by: null, tf: null };
  c.move(12); c.h.t += 10; c.send({ tag: TAG.COMMIT, seq: 14, media: c.h.t / 1000, ops: [...box(7, 1, 2, 20), { op: OP.KIDS, id: 1, kids: [7] }, { op: OP.ANIM, id: 7, key: 'blink', anim: blink }] });
  c.rest(1000 * FIDGET_S + 800); assert.deepEqual([c.tile.shown, c.tile.small, c.h.told.at(-1).mode], [false, SIZES[3], 'frames']);
  const { draws } = c.tile.counter; c.rest(3000); assert.ok(c.tile.counter.draws - draws <= 7); assert.equal(c.tile.small, SIZES[3]);   // never one of a second
  c.h.t += 10; c.send({ tag: TAG.COMMIT, seq: 15, media: c.h.t / 1000, ops: [{ op: OP.KIDS, id: 1, kids: [] }, { op: OP.DROP, id: 7 }] }); c.rest(3000);
  assert.deepEqual([c.tile.shown, c.tile.small], [true, 1]);
});

test('what counts as small: a layer under a quarter of the screen, and not one of no size, which may hold large ones', () => {
  const small = (...sizes) => sceneOf([{ op: OP.CTX, ctx: 1, root: 1 }, ...box(1, 1, 400, 800), ...sizes.flatMap(([w, h], i) => [...box(2 + i, 1, w, h),
    { op: OP.ANIM, id: 2 + i, key: 'k', anim: { ...base, kind: ANIM_KIND.BASIC, from: [0], to: [1], tf: null } }]), { op: OP.KIDS, id: 1, kids: sizes.map((_, i) => 2 + i) }]);
  assert.deepEqual([small(), small([2, 20]), small([2, 20], [400, 300]), small([2, 20], [0, 0])].map(s => s.fidgets(0.5)), [false, true, false, false]);
  assert.equal(small([2, 20]).fidgets(1.5), false);            // and not after its end
});

test('how much smaller: as little as it takes, one slow draw does not count, and a quick machine goes up again', () => {
  const s = new Size();
  assert.equal(s.drawn(400, 1, 3), false); assert.equal(s.drawn(10, 1, 3), false); assert.equal(s.at, 0);
  s.drawn(60, 1, 3); assert.equal(s.drawn(60, 1, 3), true); assert.equal(SIZES[s.at], 2 / 3);
  s.drawn(45, 2 / 3, 3); assert.equal(s.drawn(45, 2 / 3, 3), true); assert.equal(SIZES[s.at], 1 / 2);
  assert.equal(s.drawn(100, 1, 3), false);   // at rest, at the full size: known already
  for (let i = 0; i < 30; i++) s.drawn(5, 1 / 2, 3);
  assert.equal(SIZES[s.at], 2 / 3);
  const flat = new Size(); flat.drawn(400, 1, 1); assert.equal(flat.drawn(400, 1, 1), false); assert.equal(flat.at, 0);   // one pixel a point already: the pictures take over (Backoff)
  const two = new Size(); two.drawn(400, 1, 2); two.drawn(400, 1, 2); assert.equal(SIZES[two.at], 1 / 2);
});

test('the groups of form 2', () => {
  const read = change => {
    const p = { opacity: 0.5, unsupported: ['+meshTransform'],
      waits: { type: 'image', hash: '07'.repeat(16), w: 402, h: 874, format: 0, scale: 1 },
      mesh: { x: [[0, 0], [0.25, 0.5], [1, 1]], y: [[0, 0], [1, 1]] },
      filters2: [{ type: 'displacementMap', params: { inputAmount: 3, inputOffset: [1, 2], inputSourceSublayerName: '' } }],
      contentsTransform: [0.5, 0, 0, 0.75, 1, 12] };
    change?.(p);
    return decodeMessage(encodeMessage({ tag: TAG.COMMIT, seq: 2, media: 1, ops: [{ op: OP.PROPS, id: 3, props: p }] }).subarray(4)).ops[0].props;
  };
  const p = read();
  assert.equal(p.waits.w, 402);
  assert.deepEqual(p.mesh, { x: [[0, 0], [0.25, 0.5], [1, 1]], y: [[0, 0], [1, 1]] });
  assert.deepEqual({ ...p.filters2[0].params }, { inputAmount: 3, inputOffset: [1, 2], inputSourceSublayerName: '' });
  assert.deepEqual([...p.contentsTransform], [0.5, 0, 0, 0.75, 1, 12]);
  const none = read(p => { p.waits = p.mesh = null; p.filters2 = []; });
  assert.deepEqual([none.waits, none.mesh, none.filters2], [null, null, []]);
  const bad = {
    'one line': p => { p.mesh.x = [[0, 0]]; },
    'nine lines': p => { p.mesh.y = [...Array.from({ length: 8 }, () => [0, 0]), [1, 1]]; },
    'a line goes back': p => { p.mesh.x = [[0, 0], [0.5, 0.5], [0.25, 0.75], [1, 1]]; },
    'not from the edge': p => { p.mesh.x = [[0, 0.5], [1, 1]]; },
    'a type': p => { p.filters2[0].type = 'a b'; },
    'a name': p => { p.filters2[0].params = { '': 1 }; },
    'a layer\'s name': p => { p.filters2[0].params.inputSourceSublayerName = 'secret'; },
    'a number': p => { p.filters2[0].params.inputAmount = 2e6; },
    'a far place': p => { p.contentsTransform[4] = 2e6; },
    '21 numbers': p => { p.filters2[0].params.inputOffset = Array(21).fill(0); },
    'nine filters': p => { p.filters2 = Array.from({ length: 9 }, () => ({ type: 'colorInvert', params: {} })); },
    '65 parameters': p => { p.filters2[0].params = Object.fromEntries(Array.from({ length: 65 }, (_, i) => [`input${i}`, 1])); },
  };
  for (const [name, change] of Object.entries(bad)) assert.throws(() => read(change), FormatError, name);
  // a parameter said twice: which of the two it is nobody knows
  const twice = encodeMessage({ tag: TAG.COMMIT, seq: 2, media: 1, ops: [{ op: OP.PROPS, id: 3, props: { filters2: [{ type: 'displacementMap', params: { inputA: 1, inputB: 2 } }] } }] }).subarray(4);
  assert.equal(decodeMessage(twice).ops[0].props.filters2[0].params.inputB, 2);
  twice[Buffer.from(twice.buffer, twice.byteOffset, twice.length).indexOf('inputB') + 5] = 'A'.charCodeAt(0);
  assert.throws(() => decodeMessage(twice), FormatError);
});

// The app chooses how fast its animations run. Whether a large layer's spring is near its end is asked at every drawing: by the spring's own sixtieths of a
// second one slowed to a ten millionth had three thousand million of them, and the page's drawing stopped answering
test('a spring that hardly runs is looked at as often as any other', () => {
  const s = new Scene(); s.size = [402, 874];
  const n = new Node(1, KIND.LAYER, 1); n.bounds = [0, 0, 402, 874]; s.nodes.set(1, n); s.animated.add(1);
  let looks = 0;
  const a = prepare({ kind: ANIM_KIND.SPRING, begin: 0, duration: 5, speed: 1e-7, timeOffset: 0, repeat: 0, repeatDuration: 0, flags: 0, fill: 3, keyPath: 'position', from: [0, 0], to: [0.2, 0],
    spring: { get mass() { if (++looks > 1e5) throw new Error('it looks on and on'); return 1; }, stiffness: 100, damping: 10, velocity: 0 } });
  n.anims.set('a', a);
  assert.equal(s.strides(1, 0), false);   // it has less than a pixel to go
  assert.ok(looks > 0 && looks < 1e4, `${looks}`);
  // and the looks reach its end: one that stands on its place now, and swings past it later, is not near its end
  const swings = { mass: 1, stiffness: 100, damping: 1, velocity: 0 };
  let there = 0.1; while (spring(swings, there) < 1) there += 1e-5;
  n.anims.set('a', prepare({ kind: ANIM_KIND.SPRING, begin: 0, duration: 5, speed: Math.fround(1e-7), timeOffset: there, repeat: 0, repeatDuration: 0, flags: 0, fill: 3, keyPath: 'position', from: [0, 0], to: [100, 0], spring: swings }));
  assert.equal(s.strides(1, 0), true);
  n.anims.set('a', a);
  Object.assign(a, { speed: Math.fround(1e-30), timeOffset: 4.999999999999999 });   // a hair before its end: a six hundredth of what is left is nothing beside 5
  looks = 0;
  assert.equal(s.strides(1, 0), false);
  assert.ok(looks > 0 && looks < 1e4, `${looks}`);
});
