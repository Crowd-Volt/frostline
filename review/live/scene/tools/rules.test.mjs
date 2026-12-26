// The viewer's own rules, under node's runner: node --test review/live/scene/tools/rules.test.mjs
// (the check runners have no node: run it beside a change to these files; the PR names the run).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { ANIM_KIND, CALC, FILL, FormatError, GRAVITY, IMG_FORMAT, OP, TAG, decodeMessage, encodeMessage } from '../fls1.js';
import { KEY, phase, prepare, progress, sample, spring } from '../anim.js';
import { DEVICE_TAPS, Drawer, IMAGE_BYTES, Images, deviceTaps, imageSize, reduction, samples, whole as wholeImage } from '../draw.js';
import { BACKLOG, Clock, INLINE_BYTES, Session } from '../scene.js';
import { FIRST_DRAW_MS, PINGS_LOST, PING_MS, STARTS, START_MS, Watchdog, sceneRenderer } from '../renderer.js';
import { BACKOFF_MAX_MS, BACKOFF_MS, Backoff, HOLD_MS, MEDIA_MOST, SLOW_MS, Tile, pictureMedia } from '../tile.js';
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
  assert.equal(r.drawTime(10.2), 10.0);                                // held to the picture
  assert.equal(r.held, true);
  r.accept({ source: 'frames', media: 10.1 }, new Uint8Array(4));
  assert.equal(r.drawTime(10.25), 10.1);                               // and moves on with the next one
  r.accept({ source: 'frames', media: 9.9 }, new Uint8Array(4));     // an older picture never takes the scene back
  assert.equal(r.drawTime(10.3), 10.1);
  r.accept({ source: 'frames', media: 10.2 }, new Uint8Array(4));
  cut(0);
  assert.equal(r.drawTime(10.35), 10.35);                              // nothing cut: the scene's own clock
  assert.equal(r.held, false);
  cut(0.3);
  r.accept({ source: 'frames', media: 10.4 }, new Uint8Array(4));
  assert.equal(r.drawTime(10.4 + HOLD_MS / 1000 + 0.01), 10.4 + HOLD_MS / 1000 + 0.01);   // pictures stopped: no hold
  r.counter.cut = 0; r.counter.missing = 0.1; r.drawnAt = null;      // an image not here yet is cut from the picture too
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
import { Scene } from '../scene.js';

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
  const nested = n => sceneOf([{ op: OP.CTX, ctx: 1, root: 1 }, ...box(1, 1, 400, 800), ...round(2, 40, 40), ...Array.from({ length: n - 1 }, (_, k) => round(k + 3, 400, 800)).flat(),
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
  for (let wait = BACKOFF_MS; wait < 2 * BACKOFF_MAX_MS; wait *= 2) {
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
    assert.deepEqual([last().mode, last().lost, h.told.length], ['frames', 1, told + 1], name);
    for (let seq = 4; seq < 9; seq++) { send(commit(seq, 50)); h.t += 100; h.run(); }   // the old stream goes on
    assert.deepEqual([x(), last().mode, h.told.length, h.frames.length, tile.session.pending.length], [10, 'frames', told + 1, 0, 0], name);
    send(snapshot(9, 70)); send(commit(10, 80)); h.t += 100; h.run();
    assert.deepEqual([x(), last().mode, last().lost], [80, 'scene', 1], name);
    send(commit(12, 90));   // and a second loss is another
    assert.deepEqual([last().mode, last().lost], ['frames', 2], name);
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

// Form 2's groups (29 waits, 30 mesh, 31 filters2, 32 contentsTransform) read what canon/go/domain/fls1 form2_test.go reads, and refuse what it refuses.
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
  };
  for (const [name, change] of Object.entries(bad)) assert.throws(() => read(change), FormatError, name);
});

test('a turned layer keeps its size on the way: a quarter, half a turn, and a flip, a move and a scale mix as before', () => {
  const at = (from, to, f) => sample([{ kind: ANIM_KIND.BASIC, key: KEY.TRANSFORM, begin: 0, duration: 1, speed: 1, timeOffset: 0, repeat: 0,
    repeatDuration: 0, flags: 0, fill: 3, from, to, by: null, tf: null }], null, f).map(x => +x.toFixed(4) + 0);
  const flat = (a, b, c, d, x = 0, y = 0) => [a, b, 0, 0, c, d, 0, 0, 0, 0, 1, 0, x, y, 0, 1], one = flat(1, 0, 0, 1), e = 0.01, k = Math.cos(e);
  assert.deepEqual(at(one, flat(0, 1, -1, 0), 0.5), flat(0.7071, 0.7071, -0.7071, 0.7071));
  const mid = at(flat(-k, -Math.sin(e), Math.sin(e), -k), one, 0.5);
  assert.ok(Math.abs(Math.hypot(mid[0], mid[1]) - 1) < 0.002 && Math.abs(mid[0]) < 0.01, `${mid}`);
  assert.deepEqual(at(flat(-1, 0, 0, 1), one, 0.5), flat(0, 0, 0, 1));
  assert.deepEqual(at(flat(2, 0, 0, 2, 10, 20), one, 0.5), flat(1.5, 0, 0, 1.5, 5, 10));
});
