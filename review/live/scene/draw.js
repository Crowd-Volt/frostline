// The scene drawer: compose.js's display list drawn with Skia CanvasKit (WebGL), and the drawn-vs-cut area counter.
//
// A quad is its rounded rect (circular or continuous corners) in its own plane, mapped to the screen by its 3x3 homography,
// inside the clips above it. Groups are save layers: opacity, and a mask drawn into the group with DstIn. A CUT quad is a
// node the drawer cannot draw: the same rect, filled from the device's latest frame (the device's own pixels, so the
// picture is never wrong, only as sharp as the frame). An image that has not arrived yet is drawn the same way.
// Colours are sRGB values and blend in sRGB, as the device composites.

import { FILL, I, wholeFrame } from './compose.js';
import { FLAG } from './fls1.js';
import { clipCorner, cornerCurve } from './corner.js';
import { Budget, COST, DECODE_BUDGET } from './budget.js';
import { EdgePainter, GlassPainter } from './glass.js';

// draw.js stretched(): the three parts of a picture from left to right and from top to bottom, k x k texels to a pixel by the step from left to right, premultiplied values averaged
const STRETCH_SKSL = `
uniform shader img;
uniform float4 xs;
uniform float4 ys;
uniform float4 us;
uniform float4 vs;
uniform float3 steps;
float at(float p, float4 a, float4 b) {
  if (p < a.y) return b.x + (a.y > a.x ? (p - a.x) * (b.y - b.x) / (a.y - a.x) : 0);
  if (p < a.z) return b.y + (p - a.y) * (b.z - b.y) / (a.z - a.y);
  return b.z + (a.w > a.z ? (p - a.z) * (b.w - b.z) / (a.w - a.z) : 0);
}
half4 main(float2 p) {
  float s = p.x < xs.y ? steps.x : p.x < xs.z ? steps.y : steps.z;
  float2 c = float2(at(p.x, xs, us), at(p.y, ys, vs));
  float k = s < 1.5 ? 1 : clamp(floor(s + 0.5), 2, 4);
  float d = s / k;
  half4 sum = half4(0);
  for (int j = 0; j < 4; j++) {
    if (float(j) >= k) break;
    for (int i = 0; i < 4; i++) {
      if (float(i) >= k) break;
      float2 q = k > 1.5 ? c + (float2(float(i), float(j)) - (k - 1) * 0.5) * d : c;
      sum += img.eval(clamp(q, float2(us.x, vs.x) + 0.01, float2(us.w, vs.w) - 0.01));
    }
  }
  return sum / half(k * k);
}
`;

// An image drawn at least AREA_MIN times smaller than its texels (and not by a whole k: exact) is area-reduced on the CPU:
// MEASURED 12-17 on Wikipedia's 1920 x 960 photo in 370 x 377 (2.55:1), pixels over 8/255 against the device: area 14.7 %
// (PIL BOX), Skia's trilinear mipmaps 35.1 %, mip nearest 28.7 %, bilinear 39.3 %, Mitchell 40.7 %, CatmullRom 46.7 %.
// AREA_BLOCK: the made part of the pixel grid grows in these steps.
export const AREA_MIN = 1.25, AREA_BLOCK = 64;
// An RGBA picture reduced by 1.25 up to (not including) 3.5 along both axes is drawn as the device draws it (MEASURED 12-18
// on 11 Wikipedia photos, 0.63:1 to 3.27:1, each at its best 1/8-px fit; over8 = pixels over 8/255): the device takes
// n = floor(ratio + 0.5) samples per pixel along each axis, at the centres of n equal parts of the pixel. With n = 1 it
// filters bilinear (1.35:1: 0.06 % against area's 2.20 %). With n >= 2 it takes the nearest texel at each sample and averages
// them (2.00:1 with n = 2: 0.00 %, MAE 0.125; 2.55:1 with n = 3: 0.04 %, MAE 0.008; area 4.4-11.9 % on the same photos).
// The rule is floor(ratio + 0.5), written out: Python's round(2.5) is 2. Fitted for n = 1, 2, 3 only. A8 masks, images
// reduced below 1.25 or by 3.5 and more, and anything not whole and axis-aligned keep the paths they had (reduction()).
export const SAMPLE_MIN = 1.25, SAMPLE_MAX = 3.5;
export function samples(ratio) { return Math.max(1, Math.floor(ratio + 0.5)); }
// which reduction an image drawn by H (a 3x3 row-major matrix) into rect takes: 'device' (the sampling above), 'area'
// (each pixel's footprint averaged, Images.areaReduced), or null (neither: Skia draws it with mipmaps). Only a whole,
// unflipped image under a scale and a move gets either; exact() (a whole k:1, aligned) is tried before both.
export function reduction(H, rect, uv, nine, iw, ih, a8) {
  if (H[1] !== 0 || H[3] !== 0 || H[6] !== 0 || H[7] !== 0 || H[8] !== 1 || H[0] <= 0 || H[4] <= 0) return null;
  if (!(uv[2] > uv[0] && uv[3] > uv[1]) || !whole(nine, rect)) return null;
  const rx = (uv[2] - uv[0]) * iw / (H[0] * rect[2]), ry = (uv[3] - uv[1]) * ih / (H[4] * rect[3]);
  if (!(rx >= AREA_MIN && ry >= AREA_MIN)) return null;
  if (!a8 && rx >= SAMPLE_MIN && rx < SAMPLE_MAX && ry >= SAMPLE_MIN && ry < SAMPLE_MAX) return 'device';
  return 'area';
}
const REDUCE_MAX = 8;   // the largest k of a 1:1 reduction (each of its pixels reads k x k): a 3x image on a 1x canvas is 3. Past it, the mipmaps
const BUSY = 4;   // the squares of a picture, in its pixels, over which its neighbours' differences are summed
export const DOUBT = 9;   // a stand-in this much in doubt is told (of 255). MEASURED on Wikipedia's article coming in: from here on squares are off, and none below
const CELL = 4;   // the counter's grid, in canvas pixels
const IDENTITY = [1, 0, 0, 0, 1, 0, 0, 0, 1];

// rect [x, y, w, h], radii [tl, tr, br, bl], smooth: -1 circular corners, >= 0 continuous corners
export function shapePath(CK, rect, radii, smooth) {
  const b = new CK.PathBuilder();
  addShape(CK, b, rect, radii, smooth);
  return b.detachAndDelete();
}

export const CURVE = cornerCurve(8);

function addShape(CK, p, rect, radii, smooth) {
  const [x, y, w, h] = rect;
  if (radii.every(r => r <= 0)) { p.addRect(CK.XYWHRect(x, y, w, h)); return; }
  if (smooth < 0) {
    const [tl, tr, br, bl] = radii;
    p.addRRect(Float32Array.of(x, y, x + w, y + h, tl, tl, tr, tr, br, br, bl, bl));
    return;
  }
  // continuous corners: the device's corner curve (radius 1, top-left, from the top edge to the left edge) per corner,
  // each cut at the rect's midlines; clockwise from the top-right corner. compose clamps each radius to half the rect and
  // drops empty or non-finite rects; the shape does not rely on that: a rect with no room or a
  // side that is not finite is a plain rect, a radius that is not a positive number is a square corner, and one past half
  // is half
  const half = Math.min(w, h) / 2;
  if (!(half > 0) || !Number.isFinite(w) || !Number.isFinite(h)) { p.addRect(CK.XYWHRect(x, y, w, h)); return; }
  const pts = [];
  const corner = (r0, ox, oy, sx, sy, reverse) => {
    const r = r0 > 0 ? Math.min(r0, half) : 0;
    if (r <= 0) { pts.push([ox, oy]); return; }
    const c = clipCorner(CURVE, r, w / 2, h / 2);
    if (reverse) c.reverse();
    for (const [cx, cy] of c) pts.push([ox + sx * cx, oy + sy * cy]);
  };
  const [tl, tr, br, bl] = radii;
  corner(tr, x + w, y, -1, 1, false);
  corner(br, x + w, y + h, -1, -1, true);
  corner(bl, x, y + h, 1, -1, false);
  corner(tl, x, y, 1, 1, true);
  if (pts.length < 3) { p.addRect(CK.XYWHRect(x, y, w, h)); return; }
  p.moveTo(pts[0][0], pts[0][1]);
  for (let i = 1; i < pts.length; i++) p.lineTo(pts[i][0], pts[i][1]);
  p.close();
}

function inv3(h) {
  const [a, b, c, d, e, f, g, k, l] = h;
  const A = e * l - f * k, B = -(d * l - f * g), C = d * k - e * g;
  const det = a * A + b * B + c * C;
  if (!Number.isFinite(det) || Math.abs(det) < 1e-12) return null;
  const s = 1 / det;
  return [A * s, -(b * l - c * k) * s, (b * f - c * e) * s, B * s, (a * l - c * g) * s, -(a * f - c * d) * s, C * s,
    -(a * k - b * g) * s, (a * e - b * d) * s];
}
const apply3 = (h, x, y) => { const w = h[6] * x + h[7] * y + h[8]; return [(h[0] * x + h[1] * y + h[2]) / w, (h[3] * x + h[4] * y + h[5]) / w, w]; };

// Images by hash (PNG bytes from the scene source), and the device's latest frame. The PNGs are kept as they came, within
// ENCODED_BYTES (a PNG past it is refused, and cut from the frame as one not yet here); their pixels are decoded for the
// draw that first needs them and held within IMAGE_BYTES, the least recently drawn freed first. A PNG's own header gives
// its decoded size, so one larger than the budget alone is never decoded, and a draw whose images do not fit the budget
// together is the whole frame: it would decode them all again each time.
export const IMAGE_BYTES = 256 << 20;
export const ENCODED_BYTES = 128 << 20;
export const REDUCED_BYTES = 32 << 20;   // the reductions held beside them
const PNG = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a];

// An image's width and height from its header, or null when the bytes are none of what the edge sends: a PNG (its IHDR), a
// JPEG (its frame header; the edge's photos, level 1) or a lossless WebP (its VP8L header; level 2).
export function imageSize(b) {
  if (!b || b.length < 24) return null;
  const tag = o => String.fromCharCode(b[o], b[o + 1], b[o + 2], b[o + 3]);
  if (PNG.every((v, i) => b[i] === v)) {
    if (tag(12) !== 'IHDR') return null;
    const u32 = o => ((b[o] << 24) >>> 0) + (b[o + 1] << 16) + (b[o + 2] << 8) + b[o + 3];
    return [u32(16), u32(20)];
  }
  if (tag(0) === 'RIFF' && tag(8) === 'WEBP') {
    if (b.length < 25 || tag(12) !== 'VP8L' || b[20] !== 0x2f) return null;
    const bits = b[21] | (b[22] << 8) | (b[23] << 16) | (b[24] << 24);   // 14 bits each, width - 1 then height - 1
    return [(bits & 0x3fff) + 1, ((bits >>> 14) & 0x3fff) + 1];
  }
  if (b[0] === 0xff && b[1] === 0xd8) {
    for (let o = 2; o + 9 <= b.length;) {   // segments up to the frame header (SOF0-15, less DHT C4, JPG C8 and DAC CC)
      if (b[o] !== 0xff) return null;
      const m = b[o + 1];
      if (m === 0xff) { o++; continue; }
      if (m >= 0xc0 && m <= 0xcf && m !== 0xc4 && m !== 0xc8 && m !== 0xcc) {
        const h = (b[o + 5] << 8) | b[o + 6], w = (b[o + 7] << 8) | b[o + 8];
        return w && h ? [w, h] : null;
      }
      if (m === 0xd9 || m === 0xda) return null;   // the end, or the scan, before any frame header
      o += 2 + ((b[o + 2] << 8) | b[o + 3]);
    }
  }
  return null;
}

// Whether a nine-part's centre is the whole rect. Both come through float32 (x + w rounds once more on the way), so equal
// means within a ten-thousandth of a point: UIKit centres a label at 6.4e-7, and === sent every such label to the mipmaps.
export function whole(nine, rect) {
  return Math.abs(nine[0] - rect[0]) < 1e-4 && Math.abs(nine[1] - rect[1]) < 1e-4 &&
    Math.abs(nine[2] - rect[0] - rect[2]) < 1e-4 && Math.abs(nine[3] - rect[1] - rect[3]) < 1e-4;
}

// The device's taps for one axis (see SAMPLE_MIN): for each of n pixels from k0, [texel, weight] pairs. a0..a1 is the image's
// part in texels, s texels per pixel, o the part's start inside the first pixel (in pixels), t0..t1 the texels read. A tap
// past the part takes its edge texel. At most DEVICE_TAPS samples per pixel whatever s is (reduction() keeps s under 3.5).
export const DEVICE_TAPS = 4;
export function deviceTaps(n, k0, a0, a1, s, o, t0, t1) {
  const out = [], m = Math.min(DEVICE_TAPS, samples(s)), lo = Math.max(t0, Math.floor(a0)), hi = Math.min(t1, Math.ceil(a1)) - 1;
  const at = t => Math.min(hi, Math.max(lo, t));
  for (let i = 0; i < n; i++) {
    const a = a0 + (k0 + i - o) * s, sp = [];
    if (m === 1) {   // bilinear at the pixel's centre
      const c = a + s / 2 - 0.5, t = Math.floor(c), f = c - t;
      if (1 - f > 0) sp.push(at(t), 1 - f);
      if (f > 0) sp.push(at(t + 1), f);
    } else {         // the nearest texel at each of m sample centres
      for (let q = 0; q < m; q++) sp.push(at(Math.floor(a + (q + 0.5) / m * s)), 1 / m);
    }
    out.push(sp);
  }
  return out;
}

export class Images {
  constructor(CK, budget = IMAGE_BYTES, encodedBudget = ENCODED_BYTES) {
    this.CK = CK; this.budget = budget; this.encodedBudget = encodedBudget;
    this.encoded = new Map();   // hash -> {bytes, cost}: every image the scene may draw
    this.encodedBytes = 0;
    this.map = new Map();       // hash -> decoded image, least recently drawn first
    this.cost = new Map();      // hash -> its decoded bytes (with its reductions)
    this.bytes = 0;
    this.small = new Map();     // hash/k/qx/qy -> a reduction, least recently drawn first
    this.smallBytes = 0;
    this.frame = null; this.frameBitmap = null; this.frameSize = [0, 0];
    this.decodeMs = 0;         // spent decoding and reducing: the caller clears it
  }
  // Makes ready the images a draw needs (hashes), decoding within `budget`: 'all' when every one that came can be drawn
  // now, 'some' when the rest wait for the next draw (they are cut from the frame meanwhile), 'never' when they do not fit
  // together. One is always decoded, so a draw that asks again gets there.
  prepare(hashes, budget) {
    let need = 0;
    const want = [];
    for (const h of hashes) {
      const e = this.encoded.get(h);
      if (!e) continue;
      need += e.cost;
      if (need > this.budget) return 'never';
      if (this.map.has(h)) this.get(h); else want.push([h, e]);   // held: most recently drawn now, so evicted last
    }
    let done = 0;
    const t0 = performance.now();
    for (const [h, e] of want) {
      if (done && budget.spent + e.pixels * COST.DECODE_PIXEL > budget.limit) { this.decodeMs += performance.now() - t0; return 'some'; }
      budget.charge(e.pixels * COST.DECODE_PIXEL);
      this.get(h);
      done++;
    }
    this.decodeMs += performance.now() - t0;
    return 'all';
  }
  arrived(hash) { return this.encoded.has(hash); }
  held(hash) { return this.map.get(hash) || null; }
  // how much a picture's neighbours differ, to the right and down, summed over squares of BUSY pixels: made once, held with the few last asked for. Null: not here, or its
  // pixels cannot be read
  busy(hash) {
    this.busies ??= new Map();
    if (this.busies.has(hash)) return this.busies.get(hash);
    const img = this.held(hash);
    if (!img) return null;
    const CK = this.CK, w = img.width(), h = img.height();
    if (!(w > 1 && h > 1 && w * h <= 4e6)) return null;
    const p = img.readPixels(0, 0, { width: w, height: h, colorType: CK.ColorType.RGBA_8888, alphaType: CK.AlphaType.Premul, colorSpace: CK.ColorSpace.SRGB });
    if (!p) return null;
    const cols = Math.ceil(w / BUSY), rows = Math.ceil(h / BUSY), X = new Uint16Array(cols * rows), Y = new Uint16Array(cols * rows), W = w * 4;
    let solid = true;
    for (let y = 0; y < h; y++) for (let x = 0, o = y * W; x < w; x++, o += 4) {
      let dx = 0, dy = 0; const right = x + 1 < w ? 4 : 0, down = y + 1 < h ? W : 0, k = (y / BUSY | 0) * cols + (x / BUSY | 0);
      if (p[o + 3] !== 255) solid = false;
      for (let c = o; c < o + 3; c++) { const r = Math.abs(p[c + right] - p[c]), b = Math.abs(p[c + down] - p[c]); if (r > dx) dx = r; if (b > dy) dy = b; }
      X[k] += dx; Y[k] += dy;
    }
    const m = { x: X, y: Y, cols, rows, w, h, solid };
    this.busies.set(hash, m);
    if (this.busies.size > 8) this.busies.delete(this.busies.keys().next().value);
    return m;
  }
  put(hash, bytes) {
    if (this.encoded.has(hash)) return true;
    const wh = imageSize(bytes);
    // RGBA pixels and their mipmaps (a third more)
    const cost = wh ? Math.ceil(wh[0] * wh[1] * 4 * 4 / 3) : Infinity;
    if (!(cost <= this.budget) || this.encodedBytes + bytes.length > this.encodedBudget) return false;
    this.encoded.set(hash, { bytes, cost, pixels: wh[0] * wh[1] }); this.encodedBytes += bytes.length;
    return true;
  }
  // frees the least recently drawn decoded images until need more bytes fit the budget
  evict(need) {
    for (const h of [...this.map.keys()]) {
      if (this.bytes + need <= this.budget) break;
      this.undecode(h);
    }
  }
  undecode(hash) {
    const img = this.map.get(hash);
    if (img) img.delete();
    this.map.delete(hash);
    this.bytes -= this.cost.get(hash) || 0; this.cost.delete(hash);
    for (const [key, r] of this.small) if (key.split('/')[0] === hash) this.unreduce(key, r);
  }
  unreduce(key, r) {
    if (r) { this.smallBytes -= r.width() * r.height() * 4; r.delete(); }
    this.small.delete(key);
  }
  drop(hash) {
    this.undecode(hash);
    const e = this.encoded.get(hash);
    if (e) { this.encodedBytes -= e.bytes.length; this.encoded.delete(hash); }
  }
  // the decoded image, decoded now when it is not held
  get(hash) {
    let img = this.map.get(hash);
    if (img) { this.map.delete(hash); this.map.set(hash, img); return img; }   // most recently drawn last
    const e = this.encoded.get(hash);
    if (!e) return null;
    this.evict(e.cost);
    img = this.CK.MakeImageFromEncoded(e.bytes);
    if (!img) { this.drop(hash); return null; }
    // contents are drawn smaller than their pixels (3x images on a 1x or 3x canvas, scaled layers): mipmaps make the
    // reduction an area filter, as the device's own render is
    const mip = img.makeCopyWithDefaultMipmaps();
    if (mip) { img.delete(); img = mip; }
    this.map.set(hash, img); this.cost.set(hash, e.cost); this.bytes += e.cost;
    return img;
  }
  // The image reduced k times as the device's software raster does it at 1x: each pixel is the mean of k x k texels'
  // sRGB values, weighted by alpha (a premultiplied box filter), the blocks starting qx, qy texels before the image's
  // first (the layer sits at a fraction of a pixel). undefined: the budget has no room for it in this draw. A block past the
  // image's edge repeats the edge texel: the device draws an edge pixel whole when its centre is inside (see exact).
  reduced(hash, k, qx, qy, budget) {
    const key = `${hash}/${k}/${qx}/${qy}`;
    let r = this.small.get(key);
    if (r !== undefined) { this.small.delete(key); this.small.set(key, r); return r; }
    r = null;
    const img = this.held(hash);
    if (img) {
      const CK = this.CK, iw = img.width(), ih = img.height(), cost = (iw + k) * (ih + k) * COST.REDUCE_PIXEL;
      if (budget.spent > 0 && budget.spent + cost > budget.limit) return undefined;
      budget.charge(cost);
      const t0 = performance.now(), size = Math.ceil((iw + qx) / k) * Math.ceil((ih + qy) / k) * 4;
      for (const [old, o] of this.small) { if (this.smallBytes + size <= REDUCED_BYTES) break; this.unreduce(old, o); }
      const info = { width: iw, height: ih, colorType: CK.ColorType.RGBA_8888, alphaType: CK.AlphaType.Unpremul, colorSpace: CK.ColorSpace.SRGB };
      const px = img.readPixels(0, 0, info);
      if (px) {
        const w = Math.ceil((iw + qx) / k), h = Math.ceil((ih + qy) / k), out = new Uint8Array(w * h * 4), n = k * k;
        for (let y = 0; y < h; y++) {
          for (let x = 0; x < w; x++) {
            let s0 = 0, s1 = 0, s2 = 0, s3 = 0;
            for (let vv = y * k - qy; vv < y * k - qy + k; vv++) {
              const v = Math.max(0, Math.min(ih - 1, vv));
              for (let uu = x * k - qx; uu < x * k - qx + k; uu++) {
                const u = Math.max(0, Math.min(iw - 1, uu));
                const o = (v * iw + u) * 4, al = px[o + 3];
                s0 += px[o] * al; s1 += px[o + 1] * al; s2 += px[o + 2] * al; s3 += al;
              }
            }
            const o = (y * w + x) * 4;
            out[o + 3] = Math.round(s3 / n);
            if (s3 > 0) { out[o] = Math.round(s0 / s3); out[o + 1] = Math.round(s1 / s3); out[o + 2] = Math.round(s2 / s3); }
          }
        }
        r = CK.MakeImage({ ...info, width: w, height: h }, out, w * 4);
        if (r) this.smallBytes += w * h * 4;
      }
      this.decodeMs += performance.now() - t0;
    }
    this.small.set(key, r);
    return r;
  }
  // The part [u0, v0, u1, v1] (texels) of the image drawn over dw x dh pixels starting ox, oy into the first pixel (both in
  // [0, 1)): each pixel the mean of the texels' sRGB values over its footprint, each texel weighted by the share of it inside
  // and by alpha (a premultiplied area filter: what the device's 1x software raster shows for a picture it reduces by a
  // fraction, MEASURED 12-17 on Wikipedia's 1920 x 960 photo in 370 x 377: see AREA_MIN). Only the columns c0..c1 and rows
  // r0..r1 of that pixel grid are made. undefined: the budget has no room for it in this draw.
  areaReduced(hash, [u0, v0, u1, v1], dw, dh, ox, oy, [c0, r0, c1, r1], budget, kind = 'area') {
    const key = `${hash}/${kind}/${[u0, v0, u1, v1, dw, dh, ox, oy].map(x => x.toFixed(3)).join(',')}/${c0},${r0},${c1},${r1}`;
    let r = this.small.get(key);
    if (r !== undefined) { this.small.delete(key); this.small.set(key, r); return r; }
    r = null;
    const img = this.held(hash);
    const w = c1 - c0, h = r1 - r0, sx = (u1 - u0) / dw, sy = (v1 - v0) / dh;
    // the device kind only inside the range it was fitted on (reduction() chose it; this is its own check, up to rounding)
    const inRange = x => x >= SAMPLE_MIN * (1 - 1e-9) && x < SAMPLE_MAX * (1 + 1e-9);
    if (kind === 'device' && !(inRange(sx) && inRange(sy))) return null;
    // the texels behind columns c0..c1 and rows r0..r1
    // (a bilinear tap reaches one texel past a pixel's footprint: the device kind reads one more each side, inside the part)
    const m = kind === 'device' ? 1 : 0;
    const tx0 = Math.max(0, m ? Math.floor(u0) : 0, Math.floor(u0 + (c0 - ox) * sx) - m);
    const tx1 = Math.min(img ? img.width() : 0, m ? Math.ceil(u1) : Infinity, Math.ceil(u0 + (c1 - ox) * sx) + m);
    const ty0 = Math.max(0, m ? Math.floor(v0) : 0, Math.floor(v0 + (r0 - oy) * sy) - m);
    const ty1 = Math.min(img ? img.height() : 0, m ? Math.ceil(v1) : Infinity, Math.ceil(v0 + (r1 - oy) * sy) + m);
    if (img && w > 0 && h > 0 && tx1 > tx0 && ty1 > ty0) {
      const CK = this.CK, cost = ((tx1 - tx0) * (ty1 - ty0) + (ty1 - ty0) * w) * COST.REDUCE_PIXEL;
      if (budget.spent > 0 && budget.spent + cost > budget.limit) return undefined;
      budget.charge(cost);
      const t0 = performance.now(), size = w * h * 4;
      for (const [old, o] of this.small) { if (this.smallBytes + size <= REDUCED_BYTES) break; this.unreduce(old, o); }
      const tw = tx1 - tx0, th = ty1 - ty0;
      const info = { width: tw, height: th, colorType: CK.ColorType.RGBA_8888, alphaType: CK.AlphaType.Unpremul, colorSpace: CK.ColorSpace.SRGB };
      const px = img.readPixels(tx0, ty0, info);
      if (px) {
        // one pixel's footprint along an axis, inside [a0, a1]: [texel, weight] pairs, the weights the share of each texel inside it
        const spans = (n, k0, a0, a1, s, o, t0, t1) => {
          const out = [];
          for (let i = 0; i < n; i++) {
            const a = Math.max(a0 + (k0 + i - o) * s, a0), b = Math.min(a0 + (k0 + i + 1 - o) * s, a1), sp = [];
            for (let t = Math.max(t0, Math.floor(a)); t < Math.min(t1, Math.ceil(b)); t++) {
              const wt = Math.min(b, t + 1) - Math.max(a, t);
              if (wt > 0) sp.push(t, wt);
            }
            out.push(sp);
          }
          return out;
        };
        const make = kind === 'device' ? deviceTaps : spans;
        const xs = make(w, c0, u0, u1, sx, ox, tx0, tx1), ys = make(h, r0, v0, v1, sy, oy, ty0, ty1);
        // across: each texel row into w premultiplied sums (r g b a weight); then down
        const row = new Float64Array(th * w * 5);
        for (let y = 0; y < th; y++) {
          for (let i = 0; i < w; i++) {
            const sp = xs[i], o = (y * w + i) * 5;
            let s0 = 0, s1 = 0, s2 = 0, s3 = 0, sw = 0;
            for (let k = 0; k < sp.length; k += 2) {
              const q = (y * tw + sp[k] - tx0) * 4, wt = sp[k + 1], al = px[q + 3] * wt;
              s0 += px[q] * al; s1 += px[q + 1] * al; s2 += px[q + 2] * al; s3 += al; sw += wt;
            }
            row[o] = s0; row[o + 1] = s1; row[o + 2] = s2; row[o + 3] = s3; row[o + 4] = sw;
          }
        }
        const out = new Uint8Array(w * h * 4);
        for (let j = 0; j < h; j++) {
          const sp = ys[j];
          for (let i = 0; i < w; i++) {
            let s0 = 0, s1 = 0, s2 = 0, s3 = 0, sw = 0;
            for (let k = 0; k < sp.length; k += 2) {
              const o = ((sp[k] - ty0) * w + i) * 5, wt = sp[k + 1];
              s0 += row[o] * wt; s1 += row[o + 1] * wt; s2 += row[o + 2] * wt; s3 += row[o + 3] * wt; sw += row[o + 4] * wt;
            }
            const o = (j * w + i) * 4;
            if (sw > 0) out[o + 3] = Math.round(s3 / sw);
            if (s3 > 0) { out[o] = Math.round(s0 / s3); out[o + 1] = Math.round(s1 / s3); out[o + 2] = Math.round(s2 / s3); }
          }
        }
        r = CK.MakeImage({ ...info, width: w, height: h }, out, w * 4);
        if (r) this.smallBytes += w * h * 4;
      }
      this.decodeMs += performance.now() - t0;
    }
    this.small.set(key, r);
    return r;
  }
  keep(names) {
    for (const h of [...this.encoded.keys()]) if (!names.has(h)) this.drop(h);
  }
  // the device's frame as the page composed it (an ImageBitmap). A worker has no document for CanvasKit's own path, so its
  // pixels are read through an OffscreenCanvas; the bitmap is closed
  setFrameBitmap(bm) {
    const w = bm.width, h = bm.height, CK = this.CK;
    let img = null, kept = null;
    // a texture from the bitmap: no copy through the CPU (12 MB a picture at 3x, read back every picture, held the worker
    // past its watchdog on a busy screen). The image draws from the bitmap, so the bitmap lives as long as it does
    try {
      img = CK.MakeLazyImageFromTextureSource(bm, { width: w, height: h, alphaType: CK.AlphaType.Premul,
        colorType: CK.ColorType.RGBA_8888, colorSpace: CK.ColorSpace.SRGB });
      if (img) kept = bm;
    } catch { img = null; }
    if (!img) {
      try {
        if (!this.scratch || this.scratch.width !== w || this.scratch.height !== h) this.scratch = new OffscreenCanvas(w, h);
        const ink = this.scratch.getContext('2d', { willReadFrequently: true });
        ink.drawImage(bm, 0, 0);
        const px = ink.getImageData(0, 0, w, h).data;
        img = CK.MakeImage({ width: w, height: h, alphaType: CK.AlphaType.Unpremul, colorType: CK.ColorType.RGBA_8888,
          colorSpace: CK.ColorSpace.SRGB }, px, 4 * w);
      } catch { /* no OffscreenCanvas here: the tile keeps to pictures */ }
    }
    if (!kept) bm.close();
    if (!img) return false;
    if (this.frame) this.frame.delete();
    if (this.frameBitmap) this.frameBitmap.close();
    this.frame = img;
    this.frameBitmap = kept;
    this.frameSize = [w, h];
    return true;
  }
  setFrame(bytes) {
    const img = this.CK.MakeImageFromEncoded(bytes);
    if (!img) return false;
    if (this.frame) this.frame.delete();
    if (this.frameBitmap) { this.frameBitmap.close(); this.frameBitmap = null; }
    this.frame = img;
    this.frameSize = [img.width(), img.height()];
    return true;
  }
  clear() {
    for (const img of this.map.values()) img.delete();
    for (const img of this.small.values()) if (img) img.delete();
    this.map.clear(); this.cost.clear(); this.bytes = 0; this.small.clear(); this.smallBytes = 0; this.encoded.clear(); this.encodedBytes = 0; if (this.frame) this.frame.delete(); this.frame = null; if (this.frameBitmap) { this.frameBitmap.close(); this.frameBitmap = null; } }
}

// Draws one display list onto a CanvasKit canvas of size [w, h] pixels. Returns the counter:
// {drawn, old, cut, missing} as shares of the screen (old: drawn with contents from before the feed started over, so only probably
// right; cut: from the frame; missing: cut with no frame yet), and quads.
// Core Animation's plusD on premultiplied colours: what each side lacks of full coverage (its "darkness", a - c) adds up and
// is taken from the result's coverage, which is plus-lighter's min(1, Sa + Da). On opaque colours this is the documented
// max(0, 1 - ((1 - D) + (1 - S))); over nothing (Da = 0) it is the source; a clear source leaves the destination.
export const PLUS_DARKER = `vec4 main(vec4 s, vec4 d) {
  float a = min(1.0, s.a + d.a);
  return vec4(max(vec3(0.0), vec3(a) - ((vec3(d.a) - d.rgb) + (vec3(s.a) - s.rgb))), a);
}`;

// Core Animation's opacityPair (compose filterFx), a: its amount, o: the layer's own opacity, taken after it
export const OPACITY_PAIR = `uniform float a, o;
vec4 main(vec4 s, vec4 d) {
  vec4 c = s * o * (1.0 - a) / max(1e-4, 1.0 - a * s.a);
  return c + d * (1.0 - c.a);
}`;   // never write to s: with this CanvasKit a blender that does draws nothing (MEASURED)

export class Drawer {
  constructor(CK) {
    this.CK = CK;
    this.paint = new CK.Paint();
    this.paint.setAntiAlias(true);
    this.masks = new Map();   // mask key -> Alpha_8 image
    this.captures = new Map();   // backdrop group -> [image or null, box], for one draw (capture, releaseCaptures)
    this.filter = CK.FilterMode.Linear; this.mipmap = CK.MipmapMode.Linear; this.reduce = true; this.fine = new Set();
  }

  // `budget` is for the images: what it has no room for waits for the next draw, cut from the frame in this one (`waiting`
  // counts those and the images that have not come). The list's own cost was charged when compose made it.
  // `snap(box)`: the surface's pixels in the integer device box as an image the caller owns, drawn so far below every open
  // layer (CanvasKit's makeImageSnapshot); without it a backdrop inside a group is cut from the frame.
  // snap.offscreen(w, h): a GPU surface of that size (glass draws its grid there); without it glass is cut.
  draw(canvas, list, images, size, { clear = [0, 0, 0, 1], budget = new Budget(DECODE_BUDGET), snap = null, unsure = false, pictured = null } = {}) {
    const CK = this.CK;
    this.canvas = canvas; this.list = list; this.images = images; this.size = size; this.snap = snap;
    const cols = Math.ceil(size[0] / CELL), rows = Math.ceil(size[1] / CELL);
    this.grid = new Uint8Array(cols * rows); this.cols = cols; this.rows = rows;
    if (this.owner) { this.ownerGrid = new Int32Array(cols * rows); this.ownerNodes = []; this.ownerBoxes = []; }
    this.pictured = pictured; this.before = -Infinity; this.quads = 0; this.reduced = 0; this.cuts = []; this.waiting = 0; this.later = false; this.budget = budget;
    const ready = images.prepare(list.images.keys(), budget);
    if (ready === 'never') { const why = list.stats; this.list = list = wholeFrame(size); list.stats.unsupported = { ...why.unsupported, 'image bytes': 1 }; }
    if (ready === 'some') this.later = true;
    canvas.clear(CK.Color4f(...clear));
    const used = new Set();
    this.usedMasks = used;
    this.fine = new Set((list.near || []).filter(b => b.busy).map(b => b.busy.hash));
    try { this.items(list.items); } finally { this.releaseCaptures(); }
    // cuts last: the frame holds the device's final pixels, so whatever the scene draws above a cut node is in it already
    for (const cut of this.cuts) this.drawCut(cut);
    for (const [k, img] of this.masks) if (!used.has(k)) { img.delete(); this.masks.delete(k); }
    this.doubts = null;
    for (const b of list.near || []) if (!b.busy || !this.doubt(b)) this.mark({ [I.DCLIP]: b[0], [I.DCLIP + 1]: b[1], [I.DCLIP + 2]: b[2], [I.DCLIP + 3]: b[3] }, IDENTITY, [b[0], b[1], b[2] - b[0], b[3] - b[1]], 4);   // drawn, but not to the pixel (compose.js nearCorners)
    if (this.doubts) this.tellDoubts();
    if (unsure) for (let k = 0; k < this.grid.length; k++) if (!this.grid[k] || this.grid[k] === 4) this.grid[k] = 3;   // drawn, but where it is now is not known (scene.js missed)
    let cut = 0, missing = 0, old = 0, near = 0;
    for (const c of this.grid) { if (c === 1) cut++; else if (c === 2) missing++; else if (c === 3) old++; else if (c === 4) near++; }
    const n = this.grid.length || 1;
    return { drawn: 1 - (cut + missing + old + near) / n, old: old / n, near: near / n, cut: cut / n, missing: missing / n, quads: this.quads, reduced: this.reduced,
      waiting: this.waiting, later: this.later, over: list.over, before: this.before };
  }

  items(list) {
    for (const it of list) {
      if (it.t === 'quad') this.quad(it.inst, it.tex, it.node, it.since);
      else if (it.t === 'backdrop') this.backdrop(it);
      else if (it.t === 'glass') this.glass(it);
      else if (it.t === 'capture') this.capture(it);
      else this.group(it);
    }
  }

  // fx steps (compose filterFx, sigmas in device pixels) as one image filter, run in order; `made` collects what to delete
  chain(steps, tile, made) {
    const CK = this.CK;
    let f = null;
    for (const s of steps) {
      if (s.blur !== undefined) f = CK.ImageFilter.MakeBlur(s.blur, s.blur, tile, f);
      else { const m = CK.ColorFilter.MakeMatrix(s.matrix); made.push(m); f = CK.ImageFilter.MakeColorFilter(m, f); }
      made.push(f);
    }
    return f;
  }

  // a group: its items offscreen, then its mask's coverage (DstIn), drawn back at its opacity. fx: the steps filter its
  // pixels as they are drawn back; blend draws them back with that mode; vibrant (sw_vibrant.h): the layer starts as the
  // matrix applied to what is below it, the items' coverage keeps it (DstIn), and it is drawn back over what is below:
  // below + (M(below) - below) x coverage, clamped as the matrix filter clamps.
  group({ inst, box: b, items, mask, fx, mesh, since }) {
    const CK = this.CK, c = this.canvas, made = [];
    const cut = () => this.cut({ f: inst, H: Array.from(inst.subarray(I.H, I.H + 9)), rect: Array.from(inst.subarray(I.RECT, I.RECT + 4)), radii: Array.from(inst.subarray(I.RADII, I.RADII + 4)), smooth: inst[I.SMOOTH] }, since);
    let bent = null;
    if (mesh && !(bent = this.bent(b, items, mask, mesh))) { cut(); return; }
    // a plusD group on a build whose blender did not compile is cut from the frame
    if (fx && fx.blend === 'PlusDarker' && !this.plusDarker()) {
      if (bent) for (const o of bent) o.delete();
      cut();
      return;
    }
    const pair = fx && fx.pair ? this.pairBlender(fx.pair, inst[I.OPACITY]) : null;
    if (fx && fx.pair && !pair) { if (bent) for (const o of bent) o.delete(); cut(); return; }
    c.save();
    this.clip(inst);
    const p = new CK.Paint();
    p.setAlphaf(pair ? 1 : inst[I.OPACITY]);
    if (pair) { p.setBlender(pair); made.push(pair); }
    if (fx && fx.blend === 'PlusDarker') p.setBlender(this.plusDarker());
    else if (fx && fx.blend) p.setBlendMode(CK.BlendMode[fx.blend]);
    if (fx && fx.cast) { const q = fx.cast, f = CK.ImageFilter.MakeDropShadowOnly(q.dx, q.dy, q.sigma, q.sigma, CK.Color4f(...q.color), null); p.setImageFilter(f); made.push(f); }
    if (fx && fx.steps.length) p.setImageFilter(this.chain(fx.steps, CK.TileMode.Decal, made));
    const bounds = CK.LTRBRect(b[0], b[1], b[2], b[3]);
    let back = null;
    if (fx && fx.vibrant) { const m = CK.ColorFilter.MakeMatrix(fx.vibrant); made.push(m); back = CK.ImageFilter.MakeColorFilter(m, null); made.push(back); }
    c.saveLayer(p, bounds, back);
    let keep = null;
    if (back) { keep = new CK.Paint(); keep.setBlendMode(CK.BlendMode.DstIn); c.saveLayer(keep, bounds); }
    if (bent) { const q = new CK.Paint(); q.setShader(bent[0]); q.setAntiAlias(false); c.drawVertices(bent[1], CK.BlendMode.Dst, q); q.delete(); for (const o of bent) o.delete(); }
    else this.items(items);
    if (mask && !bent) {
      const m = new CK.Paint();
      m.setBlendMode(CK.BlendMode.DstIn);
      c.saveLayer(m, bounds);
      this.items(mask);
      c.restore();
      m.delete();
    }
    if (keep) { c.restore(); keep.delete(); }
    c.restore();
    c.restore();
    p.delete();
    for (const o of made) o.delete();
  }

  // a group seen through a grid (compose meshPlan): its items and its mask on a surface of their own, as [shader, vertices, image] to draw it with; what is
  // glass in it bends what this surface holds. Null without surfaces (snap.offscreen).
  bent(b, items, mask, mesh) {
    const CK = this.CK, outer = this.canvas, snap = this.snap, w = b[2] - b[0], h = b[3] - b[1], s = snap && snap.offscreen ? snap.offscreen(w, h) : null;
    if (!s) return null;
    const c = this.canvas = s.getCanvas();
    this.snap = Object.assign(r => s.makeImageSnapshot(r.map((v, i) => v - b[i % 2])), { offscreen: snap.offscreen });
    try {
      c.clear(CK.Color4f(0, 0, 0, 0)); c.save(); c.translate(-b[0], -b[1]);
      this.items(items);
      if (mask) { const m = new CK.Paint(); m.setBlendMode(CK.BlendMode.DstIn); c.saveLayer(m); this.items(mask); c.restore(); m.delete(); }
      c.restore();
    } finally { this.canvas = outer; this.snap = snap; }
    const image = s.makeImageSnapshot(), at = [], from = [], ix = [], n = mesh.x.length;
    s.delete();
    for (const [y0, y1] of mesh.y) for (const [x0, x1] of mesh.x) { at.push(x1, y1); from.push(x0 - b[0], y0 - b[1]); }
    for (let j = 0; j + 1 < mesh.y.length; j++) for (let i = 0; i + 1 < n; i++) { const k = j * n + i; ix.push(k, k + 1, k + n, k + 1, k + n + 1, k + n); }
    return [image.makeShaderOptions(CK.TileMode.Decal, CK.TileMode.Decal, CK.FilterMode.Linear, CK.MipmapMode.None), CK.MakeVertices(CK.VertexMode.Triangles, at, from, null, ix), image];
  }

  // a captureOnly backdrop (compose captureBackdrop): the surface's pixels in box, drawn so far, become its group's sample
  // (snap); without one the group has no sample, and its backdrops are cut from the frame
  capture({ box: b, group }) {
    const old = this.captures.get(group);
    this.captures.delete(group);   // first: a snap that throws must not leave the freed sample for releaseCaptures
    if (old && old[0]) old[0].delete();
    this.captures.set(group, [this.snap ? this.snap([b[0], b[1], b[2], b[3]]) : null, b]);
  }

  releaseCaptures() {
    for (const [img] of this.captures.values()) if (img) img.delete();
    this.captures.clear();
  }

  // a backdrop (compose drawBackdrop): what lies below its rounded rect, the steps applied at its opacity. The sample is the
  // surface's own pixels in the box (snap), blurred with the box's edge going on (Clamp): the device's capture ends at the
  // layer's bounds (MEASURED Ice Cubes' Add Account alert: 2.10 % of the drawn pixels off at its edges sampled past the box,
  // 1.35 % clamped at it, more at every margin tried). Inside a group the group's layer holds nothing below it yet, so the
  // snapshot is the only sample: without snap, or with no snapshot of the box, it is cut from the frame.
  // Outside one, with no snapshot, the backdrop layer samples what is below (the screen's edge going on).
  // With group, the sample is the one its group's capture took (this.captures), drawn where it was taken; none taken: cut.
  backdrop({ inst: f, box: b, steps, soft, inGroup, group, since }) {
    const CK = this.CK, c = this.canvas;
    const H = Array.from(f.subarray(I.H, I.H + 9)), Hinv = Array.from(f.subarray(I.HINV, I.HINV + 9));
    const rect = Array.from(f.subarray(I.RECT, I.RECT + 4)), radii = Array.from(f.subarray(I.RADII, I.RADII + 4));
    const smooth = f[I.SMOOTH];
    const cap = group ? this.captures.get(group) : null;
    const shared = cap && cap[0] ? cap : null;
    const img = shared ? null : this.snap ? this.snap([b[0], b[1], b[2], b[3]]) : null;
    if ((group && !shared) || (!group && inGroup && !img)) {
      this.cut({ f, H, rect, radii, smooth }, since);
      return;
    }
    const made = [];
    c.save();
    this.clip(f);
    const shape = shapePath(CK, rect, radii, smooth);
    c.concat(H); c.clipPath(shape, CK.ClipOp.Intersect, true); c.concat(Hinv);
    shape.delete();
    const p = new CK.Paint();
    p.setAlphaf(f[I.OPACITY]);
    if (soft) {   // the soft edge under a bar: the phone's own model of it
      if (!this.edgePainter) this.edgePainter = new EdgePainter(CK);
      const ok = this.edgePainter.draw(c, soft, shared ? shared[0] : img, shared ? shared[1] : b, b, p, this.snap);
      c.restore(); p.delete(); if (img) img.delete();
      if (!ok) this.cut({ f, H, rect, radii, smooth }, since);
      return;
    }
    const filter = this.chain(steps, CK.TileMode.Clamp, made);
    if (shared) {
      p.setImageFilter(filter);
      c.drawImage(shared[0], shared[1][0], shared[1][1], p);   // the group's sample is kept for its other backdrops
    } else if (img) {
      p.setImageFilter(filter);
      c.drawImage(img, b[0], b[1], p);
      img.delete();
    } else {
      c.saveLayer(p, CK.LTRBRect(b[0], b[1], b[2], b[3]), filter);
      c.restore();
    }
    c.restore();
    p.delete();
    for (const o of made) o.delete();
  }

  // a glass group (compose glassItem, glass.js): the device's own glass model over what the surface holds in the box. It needs
  // the surface's pixels (snap) and a GPU surface for its grid (snap.offscreen); without them, or when CanvasKit refuses the
  // shader, the group is cut from the frame as a backdrop is.
  glass({ inst: f, box: b, plan, since }) {
    const c = this.canvas;
    if (!this.glassPainter) this.glassPainter = new GlassPainter(this.CK);
    c.save();
    this.clip(f);
    const ok = this.glassPainter.draw(c, plan, b, this.snap, plan.far ? this.images.held(plan.far) : null);
    if (!ok && plan.far && !this.images.held(plan.far)) this.waiting++;
    c.restore();
    if (ok) return;
    const H = Array.from(f.subarray(I.H, I.H + 9)), rect = Array.from(f.subarray(I.RECT, I.RECT + 4));
    this.cut({ f, H, rect, radii: Array.from(f.subarray(I.RADII, I.RADII + 4)), smooth: f[I.SMOOTH] }, since);
  }

  // A part that is not drawn: the device's picture shows through it. Not a picture made before what is there was there (`since`): it shows the screen
  // before, in the middle of the new one (MEASURED 12-22 on a real phone, live/evidence/old-screen-in-a-hole.png). What the scene has under it shows
  // then, and it counts as missing
  cut(c, since) {
    const old = !!this.images.frame && this.pictured !== null && since > this.pictured + 0.0005;
    if (old) this.before = Math.max(this.before, since); else this.cuts.push(c);
    this.mark(c.f, c.H, c.rect, this.images.frame && !old ? 1 : 2);
  }

  // the device clip rect and the rounded clips above the quad
  clip(f) {
    const CK = this.CK, c = this.canvas;
    c.clipRect(CK.LTRBRect(f[I.DCLIP], f[I.DCLIP + 1], f[I.DCLIP + 2], f[I.DCLIP + 3]), CK.ClipOp.Intersect, false);
    for (let k = 0; k < f[I.NCLIP]; k++) {
      const o = I.CLIPS + k * I.CLIP_STRIDE;
      const Hinv = Array.from(f.subarray(o, o + 9)), H = inv3(Hinv);
      if (!H) continue;
      const path = shapePath(CK, Array.from(f.subarray(o + 9, o + 13)), Array.from(f.subarray(o + 13, o + 17)), f[o + 17]);
      c.concat(H);   // into the clip's plane, clip, and back (a restore would drop the clip too)
      c.clipPath(path, CK.ClipOp.Intersect, true);
      c.concat(Hinv);
      path.delete();
    }
  }

  quad(f, tex, node, since) {
    const CK = this.CK, c = this.canvas;
    const kind = f[I.KIND], H = Array.from(f.subarray(I.H, I.H + 9));
    const rect = Array.from(f.subarray(I.RECT, I.RECT + 4)), radii = Array.from(f.subarray(I.RADII, I.RADII + 4));
    const smooth = f[I.SMOOTH], opacity = f[I.OPACITY];
    const a = f[I.COLOR + 3], col = a > 0 ? [f[I.COLOR] / a, f[I.COLOR + 1] / a, f[I.COLOR + 2] / a, a] : [0, 0, 0, 0];
    this.quads++;
    // the edge of a layer that lies between two pixels: by its share of the pixel (true), whole or not at all (false), or not said (null: an older phone)
    this.soft = this.list.edges && node ? !!(node.flags & FLAG.EDGE_AA) : null;
    if (this.owner && node) this.own(f, Array.from(f.subarray(I.H, I.H + 9)), Array.from(f.subarray(I.RECT, I.RECT + 4)), node);
    c.save();
    this.clip(f);
    c.concat(H);
    let shape = shapePath(CK, rect, radii, smooth);
    const p = this.paint;
    p.setShader(null); p.setColorFilter(null); p.setBlendMode(CK.BlendMode.SrcOver);
    let image = null;
    const pictured = kind === FILL.IMAGE || kind === FILL.IMAGE_A8;
    if (pictured) image = tex && tex.image ? this.images.held(tex.image) : null;
    if (pictured && !image && (this.later || !this.images.arrived(tex.image))) this.waiting++;
    const cut = () => this.cut({ f, H, rect, radii, smooth }, since);
    if (kind === FILL.CUT || (pictured && !image)) cut();
    else switch (kind) {
      case FILL.SOLID: case FILL.PLACEHOLDER: {
        p.setColor(CK.Color4f(col[0], col[1], col[2], col[3] * opacity));
        const border = f[I.BORDER];
        if (border > 0 && rect[2] > 2 * border && rect[3] > 2 * border) {   // a border is the ring inside the edge
          const b = new CK.PathBuilder();
          addShape(CK, b, rect, radii, smooth);
          addShape(CK, b, [rect[0] + border, rect[1] + border, rect[2] - 2 * border, rect[3] - 2 * border], radii.map(r => Math.max(0, r - border)), smooth);
          b.setFillType(CK.FillType.EvenOdd);
          shape.delete();
          shape = b.detachAndDelete();
        }
        const hard = this.soft === false && !(border > 0) && radii.every(r => r === 0);
        if (hard) p.setAntiAlias(false);
        c.drawPath(shape, p);
        if (hard) p.setAntiAlias(true);
        break;
      }
      case FILL.IMAGE: case FILL.IMAGE_A8:
        if (!this.image(f, H, tex.image, image, rect, radii, shape, col, opacity, kind === FILL.IMAGE_A8)) { this.waiting++; this.later = true; cut(); }
        else if (node && node.old) this.mark(f, H, rect, 3);
        break;
      case FILL.GRADIENT: this.gradient(f, shape, opacity); break;
      case FILL.MASK_A8: this.mask(tex, rect, col, opacity); break;
      case FILL.SHADOW: this.shadow(f, tex, radii, smooth, col, opacity); break;
      default: break;
    }
    shape.delete();
    c.restore();
  }

  // false: its reduction waits for the next draw
  image(f, H, hash, img, rect, radii, shape, col, opacity, a8) {
    const CK = this.CK, c = this.canvas, p = this.paint;
    const square = radii.every(r => r === 0);
    // A8: the image's coverage x the tint; RGBA: the image x the multiply colour
    p.setColor(CK.Color4f(1, 1, 1, opacity));
    if (a8 || col[0] !== 1 || col[1] !== 1 || col[2] !== 1 || col[3] !== 1) {
      const tint = CK.ColorFilter.MakeBlend(CK.Color4f(col[0], col[1], col[2], col[3]), a8 ? CK.BlendMode.SrcIn : CK.BlendMode.Modulate);
      p.setColorFilter(tint);
      tint.delete();   // the paint holds it
    }
    const iw = img.width(), ih = img.height();
    const uv = Array.from(f.subarray(I.UV, I.UV + 4)), nine = Array.from(f.subarray(I.NINE, I.NINE + 8));
    // a square rect needs no clip on the exact path: its edge pixels already hold the texels' share of them
    const exact = square ? this.exact(H, hash, img, rect, uv, nine, p) : false;
    if (exact === undefined) return false;
    if (exact) return true;
    c.clipPath(shape, CK.ClipOp.Intersect, !(square && this.soft === false));
    const area = this.area(f, H, hash, img, rect, uv, nine, p, a8);
    if (area === undefined) return false;
    if (area) return true;
    const flipY = uv[1] > uv[3];
    if (flipY) {   // the contents are stored bottom-up: draw them flipped about the rect's centre line
      c.translate(0, 2 * rect[1] + rect[3]); c.scale(1, -1);
      [uv[1], uv[3]] = [uv[3], uv[1]];
      [nine[1], nine[3]] = [2 * rect[1] + rect[3] - nine[3], 2 * rect[1] + rect[3] - nine[1]];
      [nine[5], nine[7]] = [nine[7], nine[5]];
    }
    const xs = [rect[0], nine[0], nine[2], rect[0] + rect[2]], ys = [rect[1], nine[1], nine[3], rect[1] + rect[3]];
    const us = [uv[0], nine[4], nine[6], uv[2]].map(u => u * iw), vs = [uv[1], nine[5], nine[7], uv[3]].map(v => v * ih);
    const plain = whole(nine, rect);
    if (!plain && this.stretched(H, img, xs, ys, us, vs, p)) return true;
    for (let j = 0; j < 3; j++) {
      for (let i = 0; i < 3; i++) {
        if (plain && (i !== 0 || j !== 0)) continue;
        const dst = plain ? CK.XYWHRect(rect[0], rect[1], rect[2], rect[3]) : CK.LTRBRect(xs[i], ys[j], xs[i + 1], ys[j + 1]);
        const src = plain ? CK.LTRBRect(us[0], vs[0], us[3], vs[3]) : CK.LTRBRect(us[i], vs[j], us[i + 1], vs[j + 1]);
        if (dst[2] <= dst[0] || dst[3] <= dst[1] || src[2] <= src[0] || src[3] <= src[1]) continue;
        if (plain && this.fine.has(hash)) c.drawImageRectCubic(img, src, dst, 0, 0.5, p);   // a stand-in between the pixels: sharper than bilinear, a fifth to a half fewer squares off (MEASURED)
        else c.drawImageRectOptions(img, src, dst, this.filter, this.mipmap, p);
      }
    }
    return true;
  }

  // A whole, unflipped image drawn smaller than its texels by a fraction (not exact's whole k), axis-aligned: its device
  // sampling or its area reduction (reduction(), Images.areaReduced) over the pixels it covers, drawn 1:1. Only the pixels inside the clip box are made, in
  // blocks of AREA_BLOCK so a moving clip does not make them again every frame. True when drawn, false when it does not
  // apply, undefined when the budget has no room for it in this draw.
  area(f, H, hash, img, rect, uv, nine, p, a8 = false) {
    const iw = img.width(), ih = img.height(), kind = this.reduce ? reduction(H, rect, uv, nine, iw, ih, a8) : null;
    if (!kind) return false;
    const sub = [uv[0] * iw, uv[1] * ih, uv[2] * iw, uv[3] * ih], dw = H[0] * rect[2], dh = H[4] * rect[3];
    const X = H[0] * rect[0] + H[2], Y = H[4] * rect[1] + H[5], x0 = Math.floor(X), y0 = Math.floor(Y), ox = X - x0, oy = Y - y0;
    const W = Math.ceil(ox + dw), Hh = Math.ceil(oy + dh);
    // the clip box, in this grid's pixels, out to whole blocks
    const B = AREA_BLOCK, clipBox = f.subarray(I.DCLIP, I.DCLIP + 4);
    const c0 = Math.max(0, Math.floor((clipBox[0] - x0) / B) * B), r0 = Math.max(0, Math.floor((clipBox[1] - y0) / B) * B);
    const c1 = Math.min(W, Math.ceil((clipBox[2] - x0) / B) * B), r1 = Math.min(Hh, Math.ceil((clipBox[3] - y0) / B) * B);
    if (c1 <= c0 || r1 <= r0) return true;
    const small = this.images.areaReduced(hash, sub, dw, dh, ox, oy, [c0, r0, c1, r1], this.budget, kind);
    if (!small) return small === undefined ? undefined : false;
    const CK = this.CK;
    const dst = CK.LTRBRect((x0 + c0 - H[2]) / H[0], (y0 + r0 - H[5]) / H[4], (x0 + c1 - H[2]) / H[0], (y0 + r1 - H[5]) / H[4]);
    this.canvas.drawImageRectOptions(small, CK.LTRBRect(0, 0, c1 - c0, r1 - r0), dst, CK.FilterMode.Nearest, CK.MipmapMode.None, p);
    this.reduced++;
    return true;
  }

  // A whole, unflipped image whose pixels land on the canvas at exactly k:1 along both axes, at a whole number of texels
  // from the pixel grid, draws its k x k reduction 1:1 (what the device's 1x software raster shows). True when drawn,
  // undefined when the budget has no room for the reduction in this draw.
  exact(H, hash, img, rect, uv, nine, p) {
    if (!this.reduce || H[1] !== 0 || H[3] !== 0 || H[6] !== 0 || H[7] !== 0 || H[8] !== 1 || H[0] <= 0 || H[4] <= 0) return false;
    // a top-left part of the image (a padded backing store cut to its bounds, compose.js padded) reduces as the whole does
    if (uv[0] !== 0 || uv[1] !== 0 || !(uv[2] > 0 && uv[2] <= 1) || !(uv[3] > 0 && uv[3] <= 1)) return false;
    if (!whole(nine, rect)) return false;
    const iw = img.width() * uv[2], ih = img.height() * uv[3], dw = H[0] * rect[2], dh = H[4] * rect[3];
    const k = Math.round(iw / dw);
    if (!(k >= 2 && k <= REDUCE_MAX) || Math.abs(iw / dw - k) > 1e-3 || Math.abs(ih / dh - k) > 1e-3) return false;
    const X = H[0] * rect[0] + H[2], Y = H[4] * rect[1] + H[5];
    const tx = Math.round(X * k), ty = Math.round(Y * k);   // in texels, so 244.9999998 is pixel 245 and not the end of 244
    if (Math.abs(X * k - tx) > 0.02 || Math.abs(Y * k - ty) > 0.02) return false;
    const x0 = Math.floor(tx / k), y0 = Math.floor(ty / k), qx = tx - x0 * k, qy = ty - y0 * k;
    const small = this.images.reduced(hash, k, qx, qy, this.budget);
    if (!small) return small === undefined ? undefined : false;
    // the pixels whose centres are inside the image's rect, as the device covers them (no partial edge pixels)
    const ox = qx / k, oy = qy / k;
    const i0 = !this.soft && ox > 0.5 ? 1 : 0, j0 = !this.soft && oy > 0.5 ? 1 : 0;
    const i1 = this.soft ? small.width() : Math.min(small.width(), Math.ceil(dw + ox - 0.5 - 1e-6)), j1 = this.soft ? small.height() : Math.min(small.height(), Math.ceil(dh + oy - 0.5 - 1e-6));
    if (i1 <= i0 || j1 <= j0) return true;
    const CK = this.CK;
    if (this.soft) this.canvas.clipRect(CK.XYWHRect(rect[0], rect[1], rect[2], rect[3]), CK.ClipOp.Intersect, true);   // an edge pixel: its share of the picture
    // the destination in the layer's coordinates (H is a scale and a move here)
    const dst = CK.LTRBRect((x0 + i0 - H[2]) / H[0], (y0 + j0 - H[5]) / H[4], (x0 + i1 - H[2]) / H[0], (y0 + j1 - H[5]) / H[4]);
    this.canvas.drawImageRectOptions(small, CK.LTRBRect(i0, j0, i1, j1), dst, CK.FilterMode.Nearest, CK.MipmapMode.None, p);
    this.reduced++;
    return true;
  }

  // A picture with a stretched middle (contentsCenter), made smaller: the phone's sampler takes k x k texels to a pixel where the picture is k times as fine as the screen from
  // left to right, and one where it is not, the stretched middle (runtime/arm-genuine-ca/sw_minify.h). xs, ys: where the three parts end in the layer; us, vs: in the picture
  stretched(H, img, xs, ys, us, vs, p) {
    if (!this.reduce || H[1] || H[3] || H[6] || H[7] || !(H[0] > 0 && H[4] > 0)) return false;
    const step = i => (xs[i + 1] > xs[i] ? (us[i + 1] - us[i]) / ((xs[i + 1] - xs[i]) * H[0]) : 0);
    if (![0, 1, 2].some(i => step(i) >= 1.5 && step(i) <= 4.5)) return false;
    const CK = this.CK;
    if (this.stretch === undefined) { try { this.stretch = CK.RuntimeEffect.Make(STRETCH_SKSL) || null; } catch { this.stretch = null; } }
    if (!this.stretch) return false;
    const im = img.makeShaderOptions(CK.TileMode.Clamp, CK.TileMode.Clamp, CK.FilterMode.Nearest, CK.MipmapMode.None), sh = this.stretch.makeShaderWithChildren([...xs, ...ys, ...us, ...vs, step(0), step(1), step(2)], [im]);
    p.setShader(sh);
    if (this.soft === false) p.setAntiAlias(false);
    this.canvas.drawRect(CK.LTRBRect(xs[0], ys[0], xs[3], ys[3]), p);
    p.setAntiAlias(true); p.setShader(null); sh.delete(); im.delete();
    return true;
  }

  gradient(f, shape, opacity) {
    const CK = this.CK, p = this.paint;
    const [type, row, sx, sy, ex, ey] = Array.from(f.subarray(I.GRAD, I.GRAD + 6));
    const ramp = this.list.ramps[row];
    if (!ramp) return;
    const n = 16, colors = [], pos = [];
    for (let i = 0; i < n; i++) {   // the ramp is premultiplied; CanvasKit takes straight colours
      const k = Math.round((i * 255) / (n - 1)) * 4, a = ramp[k + 3] / 255;
      colors.push(CK.Color4f(a ? ramp[k] / 255 / a : 0, a ? ramp[k + 1] / 255 / a : 0, a ? ramp[k + 2] / 255 / a : 0, a));
      pos.push(i / (n - 1));
    }
    let sh = null;
    if (type === 0) sh = CK.Shader.MakeLinearGradient([sx, sy], [ex, ey], colors, pos, CK.TileMode.Clamp);
    else if (type === 1) sh = CK.Shader.MakeRadialGradient([sx, sy], Math.hypot(ex - sx, ey - sy), colors, pos, CK.TileMode.Clamp);
    else {
      const start = (Math.atan2(ey - sy, ex - sx) * 180) / Math.PI;
      sh = CK.Shader.MakeSweepGradient(sx, sy, colors, pos, CK.TileMode.Clamp, null, 0, start, start + 360);
    }
    p.setShader(sh); p.setAlphaf(opacity);
    this.canvas.drawPath(shape, p);
    p.setShader(null);
    sh.delete();
  }

  // a shape mask (compose drawShape) as an Alpha_8 image, kept while the list uses it
  maskImage(key) {
    const CK = this.CK, m = key && this.list.masks.get(key);
    if (!m) return null;
    let img = this.masks.get(key);
    if (!img) {
      img = CK.MakeImage({ width: m.w, height: m.h, alphaType: CK.AlphaType.Premul, colorType: CK.ColorType.Alpha_8,
        colorSpace: CK.ColorSpace.SRGB }, m.data, m.w);
      if (!img) return null;
      this.masks.set(key, img);
    }
    this.usedMasks.add(key);
    return img;
  }

  mask(tex, rect, col, opacity) {
    const CK = this.CK, p = this.paint, img = tex && this.maskImage(tex.mask);
    if (!img) return;
    p.setColor(CK.Color4f(col[0], col[1], col[2], col[3] * opacity));
    this.canvas.drawImageRect(img, CK.XYWHRect(0, 0, img.width(), img.height()), CK.XYWHRect(rect[0], rect[1], rect[2], rect[3]), p);
  }

  // a shadow (compose drawShadow): the rounded rect in the NINE slots, or the path's mask there, blurred by the Gaussian's
  // sigma in the BORDER slot (layer units for the rect, device pixels for the mask)
  shadow(f, tex, radii, smooth, col, opacity) {
    const CK = this.CK, c = this.canvas, p = this.paint, sigma = f[I.BORDER];
    const n = f.subarray(I.NINE, I.NINE + 4), r = [n[0], n[1], n[2] - n[0], n[3] - n[1]];
    p.setColor(CK.Color4f(col[0], col[1], col[2], col[3] * opacity));
    if (tex && tex.mask) {
      const img = this.maskImage(tex.mask);
      if (!img) return;
      const blur = sigma > 0 ? CK.ImageFilter.MakeBlur(sigma, sigma, CK.TileMode.Decal, null) : null;
      p.setImageFilter(blur);
      c.drawImageRect(img, CK.XYWHRect(0, 0, img.width(), img.height()), CK.XYWHRect(r[0], r[1], r[2], r[3]), p);
      p.setImageFilter(null);
      if (blur) blur.delete();
      return;
    }
    const blur = sigma > 0 ? CK.MaskFilter.MakeBlur(CK.BlurStyle.Normal, sigma, true) : null;
    const shape = shapePath(CK, r, radii, smooth);
    p.setMaskFilter(blur);
    c.drawPath(shape, p);
    p.setMaskFilter(null);
    shape.delete();
    if (blur) blur.delete();
  }

  // the rect filled from the device's latest frame, inside the clips it had
  drawCut({ f, H, rect, radii, smooth }) {
    const CK = this.CK, c = this.canvas, fr = this.images.frame;
    c.save();
    this.clip(f);
    c.concat(H);
    const shape = shapePath(CK, rect, radii, smooth);
    c.clipPath(shape, CK.ClipOp.Intersect, true);
    shape.delete();
    const Hinv = inv3(H);
    if (Hinv) c.concat(Hinv);   // back to device pixels, inside the clip
    const p = this.paint;
    if (fr) {
      p.setColor(CK.Color4f(1, 1, 1, 1));
      c.drawImageRectOptions(fr, CK.XYWHRect(0, 0, fr.width(), fr.height()), CK.XYWHRect(0, 0, this.size[0], this.size[1]),
        CK.FilterMode.Linear, CK.MipmapMode.None, p);
    } else {
      p.setColor(CK.Color4f(0.55, 0.55, 0.6, 0.25));
      c.drawRect(CK.XYWHRect(0, 0, this.size[0], this.size[1]), p);
    }
    c.restore();
  }

  // census (tools only): the last node drawn over each cell
  own(f, H, rect, node) {
    if (!this.ownerGrid || this.ownerGrid.length !== this.grid.length) this.ownerGrid = new Int32Array(this.grid.length);
    let k = this.ownerNodes.indexOf(node);
    if (k < 0) { this.ownerNodes.push(node); k = this.ownerNodes.length - 1; }
    const pts = [[rect[0], rect[1]], [rect[0] + rect[2], rect[1]], [rect[0], rect[1] + rect[3]], [rect[0] + rect[2], rect[1] + rect[3]]]
      .map(([x, y]) => apply3(H, x, y));
    if (pts.some(q => !(q[2] > 1e-6))) return;
    if (!this.ownerBoxes) this.ownerBoxes = [];
    this.ownerBoxes[k] = [Math.min(...pts.map(q => q[0])), Math.min(...pts.map(q => q[1])), Math.max(...pts.map(q => q[0])), Math.max(...pts.map(q => q[1]))];
    const x0 = Math.max(f[I.DCLIP], Math.min(...pts.map(q => q[0]))), x1 = Math.min(f[I.DCLIP + 2], Math.max(...pts.map(q => q[0])));
    const y0 = Math.max(f[I.DCLIP + 1], Math.min(...pts.map(q => q[1]))), y1 = Math.min(f[I.DCLIP + 3], Math.max(...pts.map(q => q[1])));
    const i0 = Math.max(0, Math.floor(x0 / CELL)), i1 = Math.min(this.cols, Math.ceil(x1 / CELL));
    const j0 = Math.max(0, Math.floor(y0 / CELL)), j1 = Math.min(this.rows, Math.ceil(y1 / CELL));
    for (let j = j0; j < j1; j++) for (let i = i0; i < i1; i++) this.ownerGrid[j * this.cols + i] = k + 1;
  }

  mark(f, H, rect, v) {
    const pts = [[rect[0], rect[1]], [rect[0] + rect[2], rect[1]], [rect[0], rect[1] + rect[3]], [rect[0] + rect[2], rect[1] + rect[3]]]
      .map(([x, y]) => apply3(H, x, y));
    if (pts.some(q => !(q[2] > 1e-6))) return;
    const x0 = Math.max(f[I.DCLIP], Math.min(...pts.map(q => q[0]))), x1 = Math.min(f[I.DCLIP + 2], Math.max(...pts.map(q => q[0])));
    const y0 = Math.max(f[I.DCLIP + 1], Math.min(...pts.map(q => q[1]))), y1 = Math.min(f[I.DCLIP + 3], Math.max(...pts.map(q => q[1])));
    const i0 = Math.max(0, Math.floor(x0 / CELL)), i1 = Math.min(this.cols, Math.ceil(x1 / CELL));
    const j0 = Math.max(0, Math.floor(y0 / CELL)), j1 = Math.min(this.rows, Math.ceil(y1 / CELL));
    for (let j = j0; j < j1; j++) for (let i = i0; i < i1; i++) { const k = j * this.cols + i; if (v >= 3 ? !this.grid[k] : this.grid[k] !== 1) this.grid[k] = v; }
  }

  // How far a stand-in (one pixel a point, compose nearly) may be from the phone's own picture, a square of 8 points at a time: how much its neighbours differ, times how far
  // between two of its pixels the screen's fall; two of them that change into each other by their opacities. False: the picture cannot be asked, and the whole box is to be told
  doubt(b) {
    const { hash, H, rect, scale, op, over } = b.busy, m = this.images.busy(hash);
    if (!m) return false;
    const S = 8 * scale, cols = Math.ceil(this.size[0] / S), rows = Math.ceil(this.size[1] / S);
    this.doubts ??= { S, cols, rows, at: new Float32Array(cols * rows), lost: new Set() };
    const D = this.doubts;
    // along one axis: the picture's squares under each of ours, and how far between two pixels ours fall there, 0 to 1
    const axis = (n, h, t, r0, r1, size, many) => { const out = []; for (let i = 0; i < n; i++) {
      const at = x => ((x - t) / h - r0) * size / r1, a = at(i * S), z = at((i + 1) * S);
      let w = 0; if (scale > 1) w = 1; else { for (let k = 0; k < S; k++) { const u = at(i * S + k + 0.5) - 0.5, f = u - Math.floor(u); w += 2 * Math.min(f, 1 - f); } w = w < 0.01 * S ? 0 : 0.15 + 0.85 * w / S; }
      out.push(z <= 0 || a >= size ? null : [Math.max(0, Math.floor(a / BUSY)), Math.min(many - 1, Math.floor((z - 1e-3) / BUSY)), w]); } return out; };
    const X = axis(cols, H[0] / H[8], H[2] / H[8], rect[0], rect[2], m.w, m.cols), Y = axis(rows, H[4] / H[8], H[5] / H[8], rect[1], rect[3], m.h, m.rows);
    for (let j = Math.max(0, Math.floor(b[1] / S)); j < Math.min(rows, Math.ceil(b[3] / S)); j++) for (let i = Math.max(0, Math.floor(b[0] / S)); i < Math.min(cols, Math.ceil(b[2] / S)); i++) {
      if (!X[i] || !Y[j]) continue;
      const [u0, u1, wx] = X[i], [v0, v1, wy] = Y[j];
      let gx = 0, gy = 0;
      for (let v = v0; v <= v1; v++) for (let u = u0; u <= u1; u++) { gx += m.x[v * m.cols + u]; gy += m.y[v * m.cols + u]; }
      const n = (u1 - u0 + 1) * (v1 - v0 + 1) * BUSY * BUSY, k = j * cols + i;
      if (over && m.solid) D.at[k] *= 1 - op;
      D.at[k] += op * (gx * wx + gy * wy) / n;
    }
    return true;
  }
  tellDoubts() {
    const { S, cols, at } = this.doubts, n = S / CELL;
    for (let j = 0; j < this.rows; j++) for (let i = 0; i < this.cols; i++) { const k = j * this.cols + i; if (!this.grid[k] && at[Math.floor(j / n) * cols + Math.floor(i / n)] > DOUBT) this.grid[k] = 4; }
  }

  // plusD's blender, made once (compose BLENDS). A build without runtime effects, or one that refuses the SkSL (CanvasKit
  // logs and returns null), gives null, and that stays: the drawer never compiles it again
  pairBlender(a, o) {
    if (this.pairFx === undefined) { const RE = this.CK.RuntimeEffect; this.pairFx = RE && typeof RE.MakeForBlender === 'function' ? RE.MakeForBlender(OPACITY_PAIR) || null : null; }
    return this.pairFx ? this.pairFx.makeBlender([Math.min(1, a), o]) || null : null;
  }
  plusDarker() {
    if (this.plusD === undefined) {
      const RE = this.CK.RuntimeEffect, fx = RE && typeof RE.MakeForBlender === 'function' ? RE.MakeForBlender(PLUS_DARKER) : null;
      this.plusD = fx ? fx.makeBlender([]) || null : null;
      if (fx) fx.delete();
    }
    return this.plusD;
  }

  delete() {
    this.paint.delete(); for (const img of this.masks.values()) img.delete(); this.masks.clear();
    if (this.plusD) this.plusD.delete();
    if (this.pairFx) this.pairFx.delete();
    this.pairFx = null;
    this.plusD = null;
  }
}
