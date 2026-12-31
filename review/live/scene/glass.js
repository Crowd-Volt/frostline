// Liquid Glass on the page. The device does not draw Apple's glass: DisplayHost draws it with our own CPU model
// (runtime/arm-display/glass/glass_cpu.c, fg_render), so the page draws the same model as one SkSL shader over the same
// inputs, and matches the device's pixels without knowing Apple's kernels. Every constant and formula below is that file's;
// the names in comments are its own (fg_material, fg_face, fg_geometry, fg_shadow_params). Units: device pixels of the
// surface the shader draws into, k pixels per point (the device draws at k = 1; fg_scale_inputs scales its inputs the same
// way at 3x).

export const GLASS_MAX_SHAPES = 8;   // FG_MAX_SHAPES

// fg_default_tuning: the model's global parameters (fit by the glass lanes against the iOS 26.5 simulator; none per app)
export const TUNE = Object.freeze({
  outerScale: 0.5, rimIntensity: 0.20, rimBandPt: 1.5, rimColorMix: 0.60, shadowOpacity: 0.08, shadowGain: 0.146,
  shadowPow: 0.308, shadowSigk: 0.667, shadowOffPt: 8, blurK: 1.6,
  pmChan: 0.016, pmChanL: 0.725, pmChanN: 1, adLmax: 0.411, adRel: 0.8665, adW0: 0.517, adW: 1.212,
  adSpan: 0.591, adF0: 0.272, adF: 0.771, chCap: 2, adLmaxL: 1, adRelL: 0, adLb0: 0.485, adBl: 0.106, adLf0: -0.052,
  adFl: 0.780, adLwmin: 0.95, toneMode: 1, adLbmin: 0.6,
});

// The blur under a glass (fg_blur_level): Core Animation halves the backdrop it captured again and again, and a pixel reads between two levels, by its depth
// in the shape. The variance along an axis of what a read of level i holds is LEVEL_A + LEVEL_B 4^i texels of the first one's grid; CELL is what the capture has per
// point (a quarter of 3 px, what UIKit gives most glass: the feed does not say it).
const LEVELS = 7, CELL = 0.75;   // WIDE_SKSL names its seven pictures one by one
const TAP0 = 0.10546875, TAP1 = 0.0902099609375, TAP2 = 0.05633544921875, TAP11 = 0.07708740234375;
const LEVEL_W = 0.25 + 4 * (8 * TAP2 + 4 * TAP11 + 2 * TAP1), LEVEL_B = LEVEL_W / 3 + 1 / 6, LEVEL_A = 1 / 12 - LEVEL_W / 3;
const levelVar = i => LEVEL_A + LEVEL_B * 4 ** i;
// radius: blurK x BlurRadius x opacity in texels of the capture; ratio: (our 0.5 grid's texels a point / the capture's) squared
export function blurLevel(radius, ratio) {
  const l = Math.min(LEVELS - 1, Math.max(0, Math.log2(radius < 2 ? 1 + radius / 2 : radius)));
  if (Math.abs(ratio - 1) < 2e-3) return l;
  let i = Math.min(LEVELS - 2, Math.floor(l));
  const v = (levelVar(i) + (levelVar(i + 1) - levelVar(i)) * (l - i)) * ratio;
  i = Math.min(LEVELS - 2, Math.floor(0.5 * Math.log2(Math.max((v - LEVEL_A) / LEVEL_B, 1))));
  return i + Math.min(1, Math.max(0, (v - levelVar(i)) / (levelVar(i + 1) - levelVar(i))));
}

// fg_material: the face levels and fill of a material at backdrop luma L. m: {black, white, fill: [r, g, b, a]} the app's
// own inputs (glassBackground inputFaceColorMatrixBlack / White / FillColor)
export function material(m, L, t = TUNE) {
  let b = m.black, w = m.white;
  const f = m.fill.slice();
  let La = L < 0 ? 0 : L > t.adLmax ? t.adLmax : L;
  if (w < 0.75) {   // dark-range face
    const wa = t.adRel * w + (1 - t.adRel) * t.adW0 + t.adW * La; if (wa > w) w = wa;
    const bb = w - t.adSpan; if (bb > b) b = bb;
    const fa = t.adRel * f[3] + (1 - t.adRel) * t.adF0 + t.adF * La; if (f[3] > 0.001 && fa > f[3]) f[3] = fa;
  } else if (b > t.adLbmin && w >= t.adLwmin) {   // light-range face (the regular light glass only)
    La = L < 0 ? 0 : L > t.adLmaxL ? t.adLmaxL : L;
    const ba = t.adRelL * b + (1 - t.adRelL) * t.adLb0 - t.adBl * La; if (ba < b) b = ba < 0 ? 0 : ba;
    const fa = t.adRelL * f[3] + (1 - t.adRelL) * t.adLf0 + t.adFl * La; if (f[3] > 0.001 && fa > f[3]) f[3] = fa;
  }
  if (f[3] > 1) f[3] = 1;
  return { black: b, white: w, fill: f };
}

// the luma the device adapts to: the mean Rec.709 luma of the region's 2x2-averaged capture, quantized down to 1/31 (fg_render
// step 4; the device eases toward it over 250 ms, so at rest they agree)
export const lumaLevel = Y => Math.floor(31 * Y) / 31;

// Everything fg_render reads, for one glass group: g = {shapes: [{x, y, w, h, radii: [tl, tr, bl, br] | null, cont}] in device
// pixels, hh (the material's h in points: InnerRefractionHeight / 0.25), flat, smooth (points), mat: {black, white, sat,
// fill, blur, refr, inAmt, inH, shadow, shadowR, tone, clamp} (the app's inputs, points), lights: null | {curvature,
// key/fill: {color, height, angle, spread, amount, heightScale, heightOffset, spreadScale, spreadOffset}}, M: null | the
// SDF layer's 20-number matrix, cap: null | [x, y, w, h] the backdrop layer's rect (device pixels), clip: null | [x0, y0, x1, y1]
// the surface's own bounds, tint: null | {M: the backdrop-aware vibrant matrix (20 numbers), op: its opacity}}, k pixels per point,
// L the luma level. Returns the shader's uniforms, the blur's lowest and highest level and the region (fg_render's rx..rx1, and
// the shadow's box beyond it), or null when the group draws nothing (fg_render's early returns).
export function glassPlan(g, k, L, t = TUNE) {
  const n = Math.min(g.shapes.length, GLASS_MAX_SHAPES);
  const hhPt = g.hh;
  if (n <= 0 || !(hhPt * k > 1)) return null;
  const H = hhPt * k;
  const mat = g.mat;
  // the face's range (fg_material): 0 dark, 1 light, 2 neutral; its luma-chroma mix
  const range = mat.white < 0.75 ? 0 : mat.black > 0.4 ? 1 : 2;
  // the blur's radius in texels of the capture, whole in the middle of the shape and half from 1 pt inside its edge
  const radius = t.blurK * Math.max(0, mat.blur) * CELL, ratio = (0.5 * k / CELL) ** 2;
  const lmin = blurLevel(0.5 * radius, ratio), lmax = blurLevel(radius, ratio);
  // L: the luma level, or null for the shader to take it from the region's mean (the `meanc` child) and adapt there
  const lev = L === null ? { black: mat.black, white: mat.white, fill: mat.fill.slice(0, 4) } : material(mat, L, t);
  const adapt = L !== null ? 0 : mat.white < 0.75 ? 1 : mat.black > t.adLbmin && mat.white >= t.adLwmin ? 2 : 0;
  const chan = range === 1 ? t.pmChanL : range === 2 ? t.pmChanN : t.pmChan;
  // the holding tone of materials the light-range fit does not cover
  const toned = !(range === 1 && mat.black > t.adLbmin && mat.white >= t.adLwmin);
  // the lens (fg_geometry): inner inward along the normal over `band`, the outer ring over 0.125 h
  const band = mat.inH > 0 ? mat.inH * k : 0.25 * H;
  const inner = g.flat || !(mat.refr > 0) ? 0 : (mat.inAmt !== 0 ? mat.inAmt * k : -0.8 * H);
  const oband = 0.125 * H, outer = g.flat ? 0 : t.outerScale * 0.2 * H * 0.30;
  // the shadow (fg_shadow_params, model 1)
  const op = mat.shadow > 0 ? mat.shadow : t.shadowOpacity, sr = (mat.shadowR > 0 ? mat.shadowR : 24) * k;
  const A = t.shadowGain * Math.pow(op, t.shadowPow), sig = Math.max(1, sr * t.shadowSigk), off = t.shadowOffPt * k;
  // region: the shapes' box grown by 0.2 h; the shadow's box (fg_shadow_box) beyond it
  let bx0 = Infinity, by0 = Infinity, bx1 = -Infinity, by1 = -Infinity;
  for (let i = 0; i < n; i++) {
    const s = g.shapes[i];
    bx0 = Math.min(bx0, s.x); by0 = Math.min(by0, s.y); bx1 = Math.max(bx1, s.x + s.w); by1 = Math.max(by1, s.y + s.h);
  }
  const m = 0.2 * H, r = 2.4 * sig;
  // both clipped to the surface the glass draws into (fg_render's destination window: the region never reads past it)
  const c = g.clip || [-Infinity, -Infinity, Infinity, Infinity];
  const clip = b => [Math.max(b[0], c[0]), Math.max(b[1], c[1]), Math.min(b[2], c[2]), Math.min(b[3], c[3])];
  const region = clip([Math.floor(bx0 - m), Math.floor(by0 - m), Math.ceil(bx1 + m), Math.ceil(by1 + m)]);
  if (region[2] - region[0] < 2 || region[3] - region[1] < 2) return null;
  const shadowBox = clip([Math.floor(bx0 - Math.max(m, r)), Math.floor(by0 - Math.max(m, r - off)),
    Math.ceil(bx1 + Math.max(m, r)), Math.ceil(by1 + Math.max(m, r + off))]);
  // the capture rect (fg_capture_rect): the backdrop rect and the shapes, in whole pixels
  let cap = [region[0], region[1], region[2], region[3]];
  if (g.cap) {
    let cx0 = g.cap[0], cy0 = g.cap[1], cx1 = g.cap[0] + g.cap[2], cy1 = g.cap[1] + g.cap[3];
    cx0 = Math.min(cx0, bx0); cy0 = Math.min(cy0, by0); cx1 = Math.max(cx1, bx1); cy1 = Math.max(cy1, by1);
    cap = [Math.max(region[0], Math.floor(cx0 + 0.5)), Math.max(region[1], Math.floor(cy0 + 0.5)),
      Math.min(region[2], Math.floor(cx1 + 0.5)), Math.min(region[3], Math.floor(cy1 + 0.5))];
  }
  // the blurred grid's scale (fg_render): a large panel (one rounded rect whose short side is above h + 4 pt, region at least 20000 px) that is nowhere
  // sharper than the next level takes that one's grid, 0.25; everything else the 0.5 grid
  const s0 = g.shapes[0], rad0 = s0.radii;
  const panel = n === 1 && !!rad0 && rad0.some(x => x > 0) && Math.min(s0.w, s0.h) > H + 4;   // the scaled inputs: H + 4 px
  const area = (region[2] - region[0]) * (region[3] - region[1]);
  const grid = panel && area >= 20000 && lmin >= 0.75 ? 0.25 : 0.5, from = grid === 0.25 ? 1 : 0;
  const u = new Float32Array(UNIFORMS);
  for (let i = 0; i < n; i++) {
    const s = g.shapes[i];
    u.set([s.x, s.y, s.w, s.h], U.SH + 4 * i);
    if (s.radii) u.set(s.radii.map(x => (x > 0 ? x : 0)), U.CR + 4 * i);
    u[U.CONT + i] = s.cont ? 1 : 0;
  }
  u[U.N] = n; u[U.SMOOTH] = (g.smooth || 0) * k;
  u.set([band, inner, oband, outer], U.LENS);
  u.set([from, t.rimBandPt * k, t.rimIntensity, t.rimColorMix], U.BANDS);
  u.set([mat.sat, lev.black, lev.white - lev.black, chan], U.FACE0);
  u.set([t.chCap, toned ? mat.tone || 0 : 0, toned ? mat.clamp || 0 : 0, toned ? t.toneMode : 0], U.FACE1);
  u.set(lev.fill, U.FILL);
  u.set([A, sig, off, 1], U.SHAD);
  u.set(cap, U.CAP);
  u.set(region, U.REGION);
  const lights = g.lights;
  u.set([lights ? 1 : 0, lights ? lights.curvature : 0, g.M ? 1 : 0, 0], U.HL);
  if (lights) {
    ['key', 'fill'].forEach((name, j) => {
      const h = lights[name];
      u.set(h.color, U.LC + 4 * j);
      u.set([(h.height * h.heightScale + h.heightOffset) * k, h.angle, h.spread * h.spreadScale + h.spreadOffset, h.amount], U.LP + 4 * j);
    });
  }
  if (g.M) for (let r2 = 0; r2 < 3; r2++) u.set([g.M[r2 * 5], g.M[r2 * 5 + 1], g.M[r2 * 5 + 2], g.M[r2 * 5 + 4]], U.MAT + 4 * r2);
  u[U.GRID] = grid;
  u.set([radius, ratio, -0.5 * H, -k], U.BLUR);
  u[U.ADAPT] = adapt;
  // the backdrop-aware tint (fg_tint_over): rows r, g, b of its colour matrix, their alpha column, and its opacity
  if (g.tint) {
    const T = g.tint.M;
    for (let r2 = 0; r2 < 3; r2++) u.set([T[r2 * 5], T[r2 * 5 + 1], T[r2 * 5 + 2], T[r2 * 5 + 4]], U.TM + 4 * r2);
    u.set([T[3], T[8], T[13], g.tint.op], U.TMA);
  }
  // the one shape is a picture of distances (compose shapeFar): where it lies, and what its values are in device pixels; its size is the painter's to say
  if (g.far) { const s = g.shapes[0], f = g.far, px = 0.5 * (s.w / f.w + s.h / f.h); u.set([s.x, s.y, s.w, s.h], U.FAR); u.set([f.zero * px, (f.one - f.zero) * px, 0, 0], U.FARQ); }
  return { uniforms: u, levels: [from, Math.max(from, Math.ceil(lmax))], grid, region, shadowBox, L, far: g.far ? g.far.image.hash : null };
}

// uniform offsets, in floats, in the shader's declaration order
const U = { SH: 0, CR: 32, CONT: 64, N: 72, SMOOTH: 73, LENS: 76, BANDS: 80, FACE0: 84, FACE1: 88, FILL: 92, SHAD: 96, CAP: 100,
  ORIGIN: 74, REGION: 104, HL: 108, LC: 112, LP: 120, MAT: 128, GRID: 140, ADAPT: 141, TM: 142, TMA: 154, FAR: 158, FARQ: 162, BLUR: 166 };
const UNIFORMS = 170;

// what the two programs that know the shapes share: the uniforms and the distance to the shapes. bands: the blur's lowest level, then the rim's width,
// intensity and colour mix
const SHAPES_SKSL = `
uniform shader dist;
uniform float4 sh[8];
uniform float4 cr[8];
uniform float cont[8];
uniform float nShapes;
uniform float smoothK;
uniform float2 origin;
uniform float4 lens;
uniform float4 bands;
uniform float4 face0;
uniform float4 face1;
uniform float4 fillc;
uniform float4 shad;
uniform float4 cap;
uniform float4 region;
uniform float4 hl;
uniform float4 lcol[2];
uniform float4 lpar[2];
uniform float4 M[3];
uniform float gscale;
uniform float adapt;
uniform float4 tm[3];
uniform float4 tma;
uniform float4 fr;
uniform float4 fq;
uniform float4 blurp;

const float CONT_K = 1.52866483;
const float CONT_P = 3.276;

float capsule(float2 p, float4 s, out float2 nrm) {
  float hw = s.z * 0.5, hh = s.w * 0.5, r = min(hw, hh);
  float2 d = p - (s.xy + float2(hw, hh));
  float ax = abs(d.x) - (hw - r), ay = abs(d.y) - (hh - r);
  float sx = d.x < 0 ? -1 : 1, sy = d.y < 0 ? -1 : 1;
  if (ax > 0 && ay > 0) { float l = sqrt(ax * ax + ay * ay); nrm = float2(sx * ax / l, sy * ay / l); return l - r; }
  nrm = ax > ay ? float2(sx, 0) : float2(0, sy);
  float m = max(ax, ay);
  return (ax > 0 ? ax : (ay > 0 ? ay : m)) - r;
}

float rrect(float2 p, float4 s, float4 rad, float cn, out float2 nrm) {
  float hw = s.z * 0.5, hh = s.w * 0.5, m = min(hw, hh);
  float2 d = p - (s.xy + float2(hw, hh));
  float sx = d.x < 0 ? -1 : 1, sy = d.y < 0 ? -1 : 1;
  float r = d.y < 0 ? (d.x < 0 ? rad.x : rad.y) : (d.x < 0 ? rad.z : rad.w);
  r = clamp(r, 0, m);
  float R = r; bool pn = false;
  if (cn > 0.5 && r > 0 && r * CONT_K <= m) { R = r * CONT_K; pn = true; }
  float ax = abs(d.x) - (hw - R), ay = abs(d.y) - (hh - R);
  if (ax > 0 && ay > 0 && R > 0) {
    if (!pn) { float l = sqrt(ax * ax + ay * ay); nrm = float2(sx * ax / l, sy * ay / l); return l - R; }
    float u = ax / R, v = ay / R, up = pow(u, CONT_P), vp = pow(v, CONT_P);
    float nn = pow(up + vp, 1 / CONT_P);
    float gx = pow(u / nn, CONT_P - 1), gy = pow(v / nn, CONT_P - 1), gl = sqrt(gx * gx + gy * gy);
    nrm = float2(sx * gx / gl, sy * gy / gl);
    return R * (nn - 1) / gl;
  }
  nrm = ax > ay ? float2(sx, 0) : float2(0, sy);
  if (ax > 0) return ax - R;
  if (ay > 0) return ay - R;
  return max(ax, ay) - R;
}

// a shape that is a picture of distances (sdf_grid.h): bilinear in it, beyond it the way to its edge more; its normal from half a texel each way
float farAt(float2 p) {
  float2 c = clamp(p, fr.xy, fr.xy + fr.zw);
  return fq.x + fq.y * dist.eval((c - fr.xy) / fr.zw * (fq.zw - 1) + 0.5).a + length(p - c);
}
float farSdf(float2 p, out float2 nrm) {
  float e = 0.5 * min(fr.z / (fq.z - 1), fr.w / (fq.w - 1));
  float2 g = float2(farAt(p + float2(e, 0)) - farAt(p - float2(e, 0)), farAt(p + float2(0, e)) - farAt(p - float2(0, e)));
  float l = length(g); nrm = l > 1e-6 ? g / l : float2(0, 1);
  return farAt(p);
}

// the union of the shapes: the polynomial smooth minimum over smoothK when it is above half a pixel, else the plain minimum
float sdf(float2 p, out float2 nrm) {
  if (fq.z > 1.5) return farSdf(p, nrm);
  float best = 1e9; float2 bn = float2(0, 1);
  bool sm = smoothK > 0.5 && nShapes > 1.5;
  for (int i = 0; i < 8; i++) {
    if (float(i) >= nShapes) break;
    // the shape: a rounded rect when it has radii, else a capsule (arrays index by the loop counter only: SkSL's ES2 rule)
    float4 rad = cr[i]; float2 t; float d;
    if (rad.x > 0 || rad.y > 0 || rad.z > 0 || rad.w > 0) d = rrect(p, sh[i], rad, cont[i], t);
    else d = capsule(p, sh[i], t);
    if (sm) {
      if (i == 0) { best = d; bn = t; continue; }
      float h = clamp(0.5 + 0.5 * (best - d) / smoothK, 0, 1);
      best = best * (1 - h) + d * h - smoothK * h * (1 - h);
      bn = bn * (1 - h) + t * h;
      float l = length(bn); bn = l > 1e-6 ? bn / l : t;
    } else if (d < best) { best = d; bn = t; }
  }
  nrm = bn;
  return best;
}
`;

// one level of the blur from the one before (fg_halve): 13 taps, each the 2x2 average the bilinear read between four texels is; `size` the new level's
export const LEVEL_SKSL = `
uniform shader src;
uniform float2 size;
half4 tap(float2 p) { return src.eval(2 * clamp(p, float2(0.5), size - 0.5)); }
half4 main(float2 p) {
  return ${TAP0} * tap(p) + ${TAP1} * (tap(p + float2(1, 0)) + tap(p - float2(1, 0)) + tap(p + float2(0, 1)) + tap(p - float2(0, 1)))
    + ${TAP2} * (tap(p + float2(2, 0)) + tap(p - float2(2, 0)) + tap(p + float2(0, 2)) + tap(p - float2(0, 2)))
    + ${TAP11} * (tap(p + float2(1, 1)) + tap(p + float2(1, -1)) + tap(p + float2(-1, 1)) + tap(p - float2(1, 1)));
}
`;

// the blurred picture the lens reads (fg_wide), on the grid of its lowest level: every texel read between the two levels its depth in the shape asks for.
// blurp: the radius in the capture's texels, the ratio (blurLevel), and the depths where the opacity is 1 and 0.5
export const WIDE_SKSL = `
uniform shader l0;
uniform shader l1;
uniform shader l2;
uniform shader l3;
uniform shader l4;
uniform shader l5;
uniform shader l6;
${SHAPES_SKSL}
const float LA = ${LEVEL_A}, LB = ${LEVEL_B};
float levelVar(float i) { return LA + LB * exp2(2 * i); }
float levelAt(float S) {
  float r = blurp.x * (1 - 0.5 * clamp((S - blurp.z) / (blurp.w - blurp.z), 0, 1));
  float l = clamp(log2(r < 2 ? 1 + r * 0.5 : r), 0, ${LEVELS - 1}.0);
  if (abs(blurp.y - 1) >= 2e-3) {
    float i = min(floor(l), ${LEVELS - 2}.0), v = mix(levelVar(i), levelVar(i + 1), l - i) * blurp.y;
    i = min(floor(0.5 * log2(max((v - LA) / LB, 1))), ${LEVELS - 2}.0);
    l = i + clamp((v - levelVar(i)) / (levelVar(i + 1) - levelVar(i)), 0, 1);
  }
  return max(l, bands.x);
}
half4 readLevel(float i, float2 p) {   // p in texels of level 0
  p *= exp2(-i);
  if (i < 0.5) return l0.eval(p);
  if (i < 1.5) return l1.eval(p);
  if (i < 2.5) return l2.eval(p);
  if (i < 3.5) return l3.eval(p);
  if (i < 4.5) return l4.eval(p);
  if (i < 5.5) return l5.eval(p);
  return l6.eval(p);
}
half4 main(float2 xy) {
  float2 nrm; float S = sdf(floor(xy / gscale) + 0.5 + region.xy, nrm);
  float l = levelAt(S), i = floor(l), f = l - i; float2 p = xy * exp2(bands.x);
  half4 c = readLevel(i, p);
  if (f > 0) c = mix(c, readLevel(i + 1, p), half(f));
  return c;
}
`;

// the glass: `sharp` is the capture of the draw box (its top-left at `origin`, device pixels) and `blurred` the region's
// blur at gscale (0.5: texel j covers region pixels 2j and 2j + 1; 0.25: 4j to 4j + 3), both image shaders in their own pixel coordinates,
// bilinear and clamped at their edges; it writes the box's final pixels
export const GLASS_SKSL = `
uniform shader sharp;
uniform shader blurred;
uniform shader meanc;
${SHAPES_SKSL}
// a tap of the capture: pixel-index coordinates u (pixel centres at whole numbers, as fg_bilinear), mirrored at the capture
// rect's edge when the pixel itself lies inside it (fg_cap_mirror), clamped at the region's edge by the image's tile mode
float mirror(float u, float lo, float hi) {
  if (u < lo) u = 2 * lo - 1 - u; else if (u > hi - 1) u = 2 * hi - 1 - u;
  return clamp(u, lo, hi - 1);
}
half4 tapSharp(float2 u, bool incap) {
  if (incap) u = float2(mirror(u.x, cap.x, cap.z), mirror(u.y, cap.y, cap.w));
  u = clamp(u, region.xy, region.zw - 1);
  return sharp.eval(u + 0.5 - origin);
}

// fg_material at the default tuning (TUNE): the face levels and fill alpha at the region's luma level; adapt 1 the dark
// range, 2 the regular light glass, 0 as the plan gave them
const float AD_LMAX = ${TUNE.adLmax}, AD_REL = ${TUNE.adRel}, AD_W0 = ${TUNE.adW0}, AD_W = ${TUNE.adW}, AD_SPAN = ${TUNE.adSpan};
const float AD_F0 = ${TUNE.adF0}, AD_F = ${TUNE.adF}, AD_LMAXL = ${TUNE.adLmaxL}, AD_RELL = ${TUNE.adRelL}, AD_LB0 = ${TUNE.adLb0};
const float AD_BL = ${TUNE.adBl}, AD_LF0 = ${TUNE.adLf0}, AD_FL = ${TUNE.adFl};
float4 levels() {   // black, white - black, fill alpha, unused
  float b = face0.y, w = face0.y + face0.z, fa = fillc.a;
  if (adapt > 0.5) {
    half4 m = meanc.eval(float2(0.5));
    float L = floor(31 * (0.2126 * m.r + 0.7152 * m.g + 0.0722 * m.b)) / 31;
    if (adapt < 1.5) {
      float La = clamp(L, 0, AD_LMAX);
      float wa = AD_REL * w + (1 - AD_REL) * AD_W0 + AD_W * La; if (wa > w) w = wa;
      float bb = w - AD_SPAN; if (bb > b) b = bb;
      float f2 = AD_REL * fa + (1 - AD_REL) * AD_F0 + AD_F * La; if (fa > 0.001 && f2 > fa) fa = f2;
    } else {
      float La = clamp(L, 0, AD_LMAXL);
      float ba = AD_RELL * b + (1 - AD_RELL) * AD_LB0 - AD_BL * La; if (ba < b) b = max(ba, 0);
      float f2 = AD_RELL * fa + (1 - AD_RELL) * AD_LF0 + AD_FL * La; if (fa > 0.001 && f2 > fa) fa = f2;
    }
  }
  return float4(b, w - b, min(fa, 1), 0);
}

// fg_face: saturation, levels on the luma with the chroma following (capped gain), the fill at its alpha, the holding tone
half3 face(half3 c, float4 lv) {
  float sat = face0.x, black = lv.x, ws = lv.y, chan = face0.w, fa = lv.z;
  float L = 0.2126 * c.r + 0.7152 * c.g + 0.0722 * c.b;
  float r = L > 1e-4 ? (black + ws * L) / L : 0;
  float g = r * (1 - chan) + ws * chan;
  if (face1.x > 0 && g > face1.x) g = face1.x;
  if (chan < 0) g = 1;
  float vl = black + ws * L;
  half3 o;
  for (int k = 0; k < 3; k++) {
    float ck = k == 0 ? c.r : (k == 1 ? c.g : c.b);
    float cs = L + sat * (ck - L);
    float v = chan < 0 || L > 1e-4 ? vl + g * (cs - L) : black * (1 - chan) + (black + ws * cs) * chan;
    float fk = k == 0 ? fillc.r : (k == 1 ? fillc.g : fillc.b);
    v = v * (1 - fa) + fk * fa;
    float tone = face1.y, clampv = face1.z, tmode = face1.w;
    if (tmode > 0.5 && tone > 0 && tone < 1) {
      if (tmode < 1.5) v *= tone;
      else if (v > tone && clampv > tone) v = tone + (v - tone) * (1 - tone) / (clampv - tone);
    }
    if (k == 0) o.r = half(clamp(v, 0, 1)); else if (k == 1) o.g = half(clamp(v, 0, 1)); else o.b = half(clamp(v, 0, 1));
  }
  return o;
}

// erfc, Abramowitz and Stegun 7.1.26 (|error| < 1.5e-7)
float erfcA(float x) {
  float z = abs(x), t = 1 / (1 + 0.3275911 * z);
  float y = t * (0.254829592 + t * (-0.284496736 + t * (1.421413741 + t * (-1.453152027 + t * 1.061405429)))) * exp(-z * z);
  return x >= 0 ? y : 2 - y;
}

half4 main(float2 xy) {
  float2 u = floor(xy);                 // this pixel's index; its centre is u + 0.5
  float2 pc = u + 0.5;
  bool inRegion = u.x >= region.x && u.y >= region.y && u.x < region.z && u.y < region.w;
  bool incap = u.x >= cap.x && u.x < cap.z && u.y >= cap.y && u.y < cap.w;
  half4 b0 = sharp.eval(pc - origin);   // the pixel itself (outside the region too: the shadow's ring)
  half4 outc = b0;
  float2 nrm; float S = sdf(pc, nrm);
  if (inRegion) {
    float band = lens.x, inner = lens.y, oband = lens.z, outer = lens.w;
    if (S < 0.5) {
      float tt = clamp(-S / band, 0, 1), uu = 1 - tt;
      float d = inner * (1 - sqrt(1 - uu * uu));
      float al = clamp(0.5 - S, 0, 1);
      float2 q = pc + nrm * d;          // region-local in the device; absolute here
      // the blurred grid (gscale of the region's resolution: 0.5 or 0.25), texel j covering region pixels j / gscale on
      half4 c = blurred.eval((q - region.xy) * gscale);
      half3 f = face(c.rgb, levels());
      float rim = 0, ring = 0;
      if (hl.x > 0.5) {
        // the SDF key and fill highlight (sdf_key_fill_highlight's equations, glass_cpu.c phase Q)
        float p = -S, fw = max(abs(nrm.x) + abs(nrm.y), 1e-4);
        for (int j = 0; j < 2; j++) {
          float height = lpar[j].x, ang = lpar[j].y, spread = lpar[j].z, amount = lpar[j].w;
          float wj = 0;
          if (height > 0 && spread > 0 && amount > 0 && p <= height + fw * 0.5) {
            float ny = hl.w > 0.5 ? -nrm.y : nrm.y;
            float dt = nrm.x * cos(ang) - ny * sin(ang), cutoff = cos(spread);
            float angular = clamp((dt - cutoff) / max(1 - cutoff, 1e-6), 0, 1);
            float uq = clamp(p / height, 0, 1);
            float radial = (uq < 1 ? 1 : 0) * (1 - hl.y) + (1 - uq) * hl.y;
            radial *= clamp(p / fw + 0.5, 0, 1) * clamp((height - p) / fw + 0.5, 0, 1);
            float v = radial * angular;
            wj = v / max(1 + (1 - v) * (1 / amount - 2), 1e-6) * lcol[j].a;
          }
          if (j == 0) rim = wj; else ring = wj;
        }
        if (ring > 0 || rim > 0) {
          float a = min(1, rim + ring);
          half3 base = f;
          for (int k = 0; k < 3; k++) {
            float v = 1;
            if (hl.z > 0.5) v = clamp(dot(M[k].xyz, float3(base)) + M[k].w, 0, 1);
            float bk = k == 0 ? base.r : (k == 1 ? base.g : base.b);
            float lk = k == 0 ? lcol[0].r * rim + lcol[1].r * ring : (k == 1 ? lcol[0].g * rim + lcol[1].g * ring : lcol[0].b * rim + lcol[1].b * ring);
            float o = bk * (1 - a) + v * lk;
            if (k == 0) f.r = half(o); else if (k == 1) f.g = half(o); else f.b = half(o);
          }
        }
      } else if (S > -bands.y) {
        // the legacy rim: two lobes at the upper left and lower right, and the backdrop's colour 1.5 pt out
        float wr = clamp(1 + S / bands.y, 0, 1);
        float ny = hl.w > 0.5 ? nrm.y : -nrm.y;
        float th = atan(ny, nrm.x), lobe = 0;
        for (int j = 0; j < 2; j++) {
          float dd = th - (j == 0 ? 2.35619449 : -0.78539816);
          if (dd > 3.14159265) dd -= 6.2831853;
          if (dd < -3.14159265) dd += 6.2831853;
          if (abs(dd) < 0.78539816) { float cs = cos(2 * dd); lobe += cs * cs; }
        }
        rim = bands.z * lobe * wr; ring = bands.w * wr * wr;
        if (rim > 0 || ring > 0) {
          half4 rc = tapSharp(pc + nrm * (bands.y) - 0.5, incap);   // 1.5 pt out: rimBand is 1.5 pt
          f = half3(min(float3(f) + rim + ring * float3(rc.rgb), float3(1)));
        }
      }
      half4 o = b0;
      if (S > -0.5) o = tapSharp(pc + nrm * outer - 0.5, incap);
      outc = half4(f * half(al) + o.rgb * half(1 - al), b0.a);
    } else if (S < oband) {
      float f2 = 1 - S / oband, d = outer * f2 * f2;
      if (d > 0) outc = half4(tapSharp(pc + nrm * d - 0.5, incap).rgb, b0.a);
    }
  }
  if (S > 0 && shad.w > 0.5) {
    float2 t2; float so = sdf(pc - float2(0, shad.z), t2);
    float dk = shad.x * 0.5 * erfcA(so * (0.70710678 / shad.y));
    outc.rgb *= half(1 - dk);
  }
  if (tma.w > 0) {
    // the tint over the finished glass (fg_tint_over): inside the shapes, the un-premultiplied colour through its matrix
    float a = clamp(0.5 - S, 0, 1) * tma.w, A = outc.a;
    if (a > 0 && A > 0) {
      float3 c = float3(outc.rgb) / A;
      float3 v = clamp(float3(dot(tm[0].xyz, c) + tma.x * A + tm[0].w, dot(tm[1].xyz, c) + tma.y * A + tm[1].w,
                              dot(tm[2].xyz, c) + tma.z * A + tm[2].w), 0, 1);
      outc.rgb = half3((c * (1 - a) + v * a) * A);
    }
  }
  return outc;
}
`;

// Draws one glass group on a CanvasKit canvas: what the canvas holds in `box` (device pixels, whole) becomes the glass over
// it. snap(box) returns the surface's pixels there as an image the caller then owns (Drawer.draw's snap); snap.offscreen(w, h)
// a GPU surface of that size for the grid. Steps: the box and the region as images; the region 2x2-averaged, and from that
// the blur's levels and the picture read between them; the average halved down to 1 x 1, the mean the shader adapts the face to;
// the shader over the box. Returns false, drawing nothing, when it cannot (no snap, no offscreen, a shader CanvasKit
// refuses): the caller cuts the group then.
export class GlassPainter {
  constructor(CK) { this.CK = CK; this.effects = undefined; }

  // the three programs, or null when CanvasKit refuses one
  fx() {
    if (this.effects === undefined) {
      const made = [];
      try { for (const s of [GLASS_SKSL, WIDE_SKSL, LEVEL_SKSL]) { const e = this.CK.RuntimeEffect.Make(s); if (!e) break; made.push(e); } } catch { /* refused */ }
      this.effects = made.length === 3 ? made : null;
      if (!this.effects) for (const e of made) e.delete();
    }
    return this.effects;
  }

  // far: the picture of distances, when the plan's shape is one
  draw(canvas, plan, box, snap, far = null) {
    const CK = this.CK, fx = this.fx();
    if (!fx || !snap || !snap.offscreen || plan.far && !far) return false;
    const made = [];
    const keep = o => { if (o) made.push(o); return o; };
    try {
      const [rx0, ry0, rx1, ry1] = plan.region;
      const img = keep(snap(box)), reg = keep(snap([rx0, ry0, rx1, ry1]));
      if (!img || !reg) return false;
      const sampled = (im, m) => keep(im.makeShaderOptions(CK.TileMode.Clamp, CK.TileMode.Clamp, CK.FilterMode.Linear, CK.MipmapMode.None, m));
      // a shader over a whole new picture of that size
      const onto = (sh, w, h) => {
        const s = keep(snap.offscreen(w, h));
        if (!s) return null;
        const p = keep(new CK.Paint());
        p.setShader(sh);
        s.getCanvas().drawRect(CK.XYWHRect(0, 0, w, h), p);
        return [keep(s.makeImageSnapshot()), w, h];
      };
      // 2x2 average (fg_down: an odd last row or column averages what it has, the clamped taps here)
      const half = (src, w, h) => onto(sampled(src, [0.5, 0, 0, 0, 0.5, 0, 0, 0, 1]), Math.ceil(w / 2), Math.ceil(h / 2));
      const g = half(reg, rx1 - rx0, ry1 - ry0);
      if (!g) return false;
      // the mean (only when the shader adapts: the plan's L was null)
      let mean = g;
      if (plan.uniforms[U.ADAPT] > 0) while (mean && (mean[1] > 1 || mean[2] > 1)) mean = half(mean[0], mean[1], mean[2]);
      if (!mean) return false;
      const levels = [g], [from, to] = plan.levels;
      for (let i = 1; i <= to; i++) {
        const [im, w, h] = levels[i - 1], ow = Math.ceil(w / 2), oh = Math.ceil(h / 2), l = onto(keep(fx[2].makeShaderWithChildren([ow, oh], [sampled(im)])), ow, oh);
        if (!l) return false;
        levels.push(l);
      }
      const u = plan.uniforms.slice();
      u[U.ORIGIN] = box[0]; u[U.ORIGIN + 1] = box[1];
      if (plan.far) { u[U.FARQ + 2] = far.width(); u[U.FARQ + 3] = far.height(); }
      const dist = sampled(plan.far ? far : mean[0]);
      const wide = onto(keep(fx[1].makeShaderWithChildren(Array.from(u), [...Array.from({ length: LEVELS }, (_, i) => sampled(levels[Math.min(i, to)][0])), dist])),
        levels[from][1], levels[from][2]);
      if (!wide) return false;
      const shader = keep(fx[0].makeShaderWithChildren(Array.from(u), [sampled(img), sampled(wide[0]), sampled(mean[0]), dist]));
      const p = keep(new CK.Paint());
      p.setShader(shader); p.setBlendMode(CK.BlendMode.Src);
      canvas.drawRect(CK.LTRBRect(box[0], box[1], box[2], box[3]), p);
      return true;
    } catch {
      return false;   // CanvasKit refused a step (a lost context, a surface it could not make): the caller cuts the group
    } finally {
      for (const o of made.reverse()) o.delete();
    }
  }
}

// The soft edge under iOS 26's bars, as the phone's own model draws it (glass_cpu.c fg_vblur): the rect blurred at a third, two thirds and all of sigma, mixed from row
// to row by 1 - smoothstep, all at the top and none at the bottom. The phone does it in the backdrop's own pixels (`grid` of ours each) and enlarges what comes out.
export const EDGE_SKSL = `
uniform shader i0;
uniform shader i1;
uniform shader i2;
uniform shader i3;
uniform float2 span;
half4 main(float2 p) {
  float t = clamp((p.y - span.x) / span.y, 0, 1);
  float lv = 3 * (1 - t * t * (3 - 2 * t));
  if (lv < 1) return mix(i0.eval(p), i1.eval(p), half(lv));
  if (lv < 2) return mix(i1.eval(p), i2.eval(p), half(lv - 1));
  return mix(i2.eval(p), i3.eval(p), half(lv - 2));
}
`;
export class EdgePainter {
  constructor(CK) { this.CK = CK; this.effect = undefined; }
  // img: the sample, whose top left lies at `at`; box: what is drawn, device pixels; paint: with its opacity. False: nothing drawn
  draw(canvas, { y, h, sigma, grid }, img, at, box, paint, snap) {
    const CK = this.CK;
    if (this.effect === undefined) { try { this.effect = CK.RuntimeEffect.Make(EDGE_SKSL) || null; } catch { this.effect = null; } }
    if (!this.effect || !img || !snap || !snap.offscreen) return false;
    const made = [], keep = o => { if (o) made.push(o); return o; };
    try {
      const [w0, h0] = [box[2] - box[0], box[3] - box[1]], m = (sx, sy, x, z) => [sx, 0, x, 0, sy, z, 0, 0, 1];
      const shade = (im, mat) => keep(im.makeShaderOptions(CK.TileMode.Clamp, CK.TileMode.Clamp, CK.FilterMode.Linear, CK.MipmapMode.None, mat));
      let k = 1, cur = null, cw = w0, ch = h0;   // k: pixels of ours in one of the sample's
      const onto = (w, hh, draw) => { const s = keep(snap.offscreen(w, hh)); if (!s) return null; draw(s.getCanvas()); return keep(s.makeImageSnapshot()); };
      const fill = (src, mat, w, hh) => onto(w, hh, c => { const p = keep(new CK.Paint()); p.setShader(shade(src, mat)); c.drawRect(CK.XYWHRect(0, 0, w, hh), p); });
      cur = fill(img, m(1, 1, at[0] - box[0], at[1] - box[1]), cw, ch);
      while (cur && k * grid < 0.75 && cw > 1 && ch > 1) { cw = Math.ceil(cw / 2); ch = Math.ceil(ch / 2); k *= 2; cur = fill(cur, m(0.5, 0.5, 0, 0), cw, ch); }
      if (!cur) return false;
      const levels = [cur];
      for (let i = 1; i <= 3; i++) {
        const s = sigma / k * i / 3;
        const im = onto(cw, ch, c => { const p = keep(new CK.Paint()); if (s > 0.05) p.setImageFilter(keep(CK.ImageFilter.MakeBlur(s, s, CK.TileMode.Clamp, null))); c.drawImage(cur, 0, 0, p); });
        if (!im) return false;
        levels.push(im);
      }
      paint.setShader(keep(this.effect.makeShaderWithChildren([y, h], levels.map(im => shade(im, m(k, k, box[0], box[1]))))));
      canvas.drawRect(CK.LTRBRect(box[0], box[1], box[2], box[3]), paint);
      return true;
    } catch { return false; } finally { for (const o of made.reverse()) o.delete(); }
  }
}
