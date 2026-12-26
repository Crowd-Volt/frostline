// FLS1 v1.0: the scene stream's wire format (docs/scene/FLS1.md), decoded from untrusted bytes.
//
// The stream starts in DisplayHost, a guest process, so every byte is hostile: each read is bounds-checked, every size and
// count has a hard cap (LIMITS), numbers must be finite, and a bad message throws FormatError without touching the scene.
// The decoder never allocates more than the bytes it was given justify.
//
// Framing: u32 BE length (tag + payload), u8 tag, payload little-endian. Trace files start "FLS1TRC\0", u16 major, u16 minor.
// The encoder (encodeMessage, encodeTrace) is for the tests' synthetic fixtures; hosts write the same bytes.

export const MAJOR = 1;
export const MINOR = 0;
export const TRACE_MAGIC = 'FLS1TRC\0';

export const TAG = Object.freeze({ HELLO: 0x10, SNAPSHOT: 0x11, COMMIT: 0x12, CLOCK: 0x13, TILE: 0x14, IMAGE: 0x15, BYE: 0x16,
  FEATURES: 0x20, RESYNC: 0x21, TOUCH: 0x22, KEY: 0x23 });

export const OP = Object.freeze({ CTX: 0x01, CTXDROP: 0x02, NODE: 0x03, DROP: 0x04, KIDS: 0x05, PROPS: 0x06, PATH: 0x07,
  ANIM: 0x08, UNANIM: 0x09 });

export const KIND = Object.freeze({
  LAYER: 0, HOST_LINK: 1, SHAPE: 2, GRADIENT: 3, TRANSFORM_3D: 4, REPLICATOR: 5, BACKDROP: 6, PORTAL: 7, SDF: 8,
  SDF_ELEMENT: 9, SURFACE: 10, TILE: 11, EMITTER: 12, TEXT: 13,
});
export const KIND_COUNT = 14;

// Property groups: bit -> group, values follow in bit order.
export const G = Object.freeze({
  BOUNDS: 0, POSITION: 1, ANCHOR: 2, Z: 3, TRANSFORM: 4, SUBLAYER_TRANSFORM: 5, OPACITY: 6, FLAGS: 7, CORNERS: 8,
  BACKGROUND: 9, BORDER: 10, SHADOW: 11, MASK: 12, CONTENTS: 13, TINT: 14, FILTERS: 15, BACKGROUND_FILTERS: 16,
  COMPOSITING_FILTER: 17, SHAPE: 18, GRADIENT: 19, TIMING: 20, NAME: 21, HOST: 22, TILE: 23, UNSUPPORTED: 24,
  REPLICATOR: 25, BACKDROP: 26, PORTAL: 27, SDF: 28,
  // Form 2's (`frostline scene --form 2`; live.py asks for form 1, which has none of them). WAITS: the picture the node waits for, or
  // one that stands in for it, as CONTENTS. MESH: a mesh that moves the lines of a grid. FILTERS2: the filters in full.
  // CONTENTS_TRANSFORM moves the contents inside the node, a b c d tx ty: UIKit places a symbol, whose picture is cut to its ink, with it.
  WAITS: 29, MESH: 30, FILTERS2: 31, CONTENTS_TRANSFORM: 32,
});
const G_COUNT = 33;

export const FLAG = Object.freeze({ HIDDEN: 1, MASKS_TO_BOUNDS: 2, DOUBLE_SIDED: 4, GEOMETRY_FLIPPED: 8, GROUP_OPACITY: 16,
  EDGE_AA: 32, RASTERIZE: 64, OPAQUE: 128 });
export const DEFAULT_FLAGS = FLAG.DOUBLE_SIDED | FLAG.GROUP_OPACITY;

export const SPACE = Object.freeze({ SRGB: 0, P3: 1, EXT_LINEAR_SRGB: 2, EXT_SRGB: 3, UNRESOLVED: 255 });
export const IMG_FORMAT = Object.freeze({ RGBA8: 0, A8: 1, RGBA16F: 2 });
export const GRAVITY = Object.freeze({
  RESIZE: 0, RESIZE_ASPECT: 1, RESIZE_ASPECT_FILL: 2, CENTER: 3, TOP: 4, BOTTOM: 5, LEFT: 6, RIGHT: 7, TOP_LEFT: 8,
  TOP_RIGHT: 9, BOTTOM_LEFT: 10, BOTTOM_RIGHT: 11,
});
export const GRADIENT_TYPE = Object.freeze({ AXIAL: 0, RADIAL: 1, CONIC: 2 });
export const VERB = Object.freeze({ MOVE: 0, LINE: 1, QUAD: 2, CUBIC: 3, CLOSE: 4 });
const VERB_FLOATS = [2, 2, 4, 6, 0];

export const ANIM_KIND = Object.freeze({ BASIC: 0, KEYFRAME: 1, SPRING: 2, GROUP: 3, TRANSITION: 4, MATCH_PROPERTY: 5,
  MATCH_MOVE: 6 });
export const ANIM_FLAG = Object.freeze({ AUTOREVERSES: 1, ADDITIVE: 2, CUMULATIVE: 4, REMOVED_ON_COMPLETION: 8,
  BEGIN_RELATIVE: 16 });
export const FILL = Object.freeze({ REMOVED: 0, FORWARDS: 1, BACKWARDS: 2, BOTH: 3 });
export const CALC = Object.freeze({ LINEAR: 0, DISCRETE: 1, PACED: 2, CUBIC: 3, CUBIC_PACED: 4 });

// Feature bits (section 8). What this viewer core draws natively.
export const FEATURE = Object.freeze({ SCENE: 1, CONTINUOUS_CORNERS: 2, MASKS: 4, SHAPES: 8, GRADIENTS: 16, SHADOWS: 32,
  TRANSFORMS_3D: 64, MATCH_ANIMATIONS: 1 << 17 });
export const VIEWER_FEATURES = FEATURE.SCENE | FEATURE.CONTINUOUS_CORNERS | FEATURE.MASKS | FEATURE.SHAPES | FEATURE.GRADIENTS |
  FEATURE.TRANSFORMS_3D;

// Hard caps. A message past any of them is refused whole.
export const LIMITS = Object.freeze({
  frameBytes: 16 << 20, opsPerMessage: 1 << 18, nodes: 1 << 16, kids: 1 << 14, contexts: 256, pathVerbs: 1 << 16,
  keyframes: 4096, imageSide: 16384, imagePixels: 64 << 20, string: 4096, params: 64, floats: 4096,
  gradientStops: 64, dashes: 64, animDepth: 4, groupChildren: 64, unsupported: 64, animsPerNode: 64, depth: 512,
});

export class FormatError extends Error {
  constructor(msg) { super(`FLS1: ${msg}`); this.name = 'FormatError'; }
}

// ---- reading -------------------------------------------------------------------------------------------------------

const HEX = Array.from({ length: 256 }, (_, i) => i.toString(16).padStart(2, '0'));
const UTF8 = new TextDecoder('utf-8', { fatal: true });
const finite = v => { if (!Number.isFinite(v)) throw new FormatError('non-finite number'); return v; };
const clamp01 = v => (v < 0 ? 0 : v > 1 ? 1 : v);

export class Reader {
  constructor(bytes, start = 0, end = bytes.length) {
    this.b = bytes; this.p = start; this.end = end;
    this.dv = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  }
  need(n) { if (!(n >= 0) || this.p + n > this.end) throw new FormatError('truncated'); }
  left() { return this.end - this.p; }
  u8() { this.need(1); return this.b[this.p++]; }
  u16() { this.need(2); const v = this.dv.getUint16(this.p, true); this.p += 2; return v; }
  u32() { this.need(4); const v = this.dv.getUint32(this.p, true); this.p += 4; return v; }
  u64() { this.need(8); const lo = this.dv.getUint32(this.p, true), hi = this.dv.getUint32(this.p + 4, true); this.p += 8; return hi * 4294967296 + lo; }
  f32() { this.need(4); const v = this.dv.getFloat32(this.p, true); this.p += 4; return finite(v); }
  f64() { this.need(8); const v = this.dv.getFloat64(this.p, true); this.p += 8; return finite(v); }
  f32s(n) { this.need(4 * n); const a = new Array(n); for (let i = 0; i < n; i++) a[i] = this.f32(); return a; }
  // unsigned LEB128 up to 2^53 (ids and counts stay exact JS numbers; larger values are refused)
  vu() {
    let v = 0, mul = 1;
    for (let i = 0; i < 8; i++) {
      const c = this.u8();
      v += (c & 0x7f) * mul;
      if (!(c & 0x80)) { if (v > Number.MAX_SAFE_INTEGER) throw new FormatError('varint too large'); return v; }
      mul *= 128;
    }
    throw new FormatError('varint too long');
  }
  count(cap, what) { const n = this.vu(); if (n > cap) throw new FormatError(`${what} ${n} > ${cap}`); return n; }
  hash() { this.need(16); let s = ''; for (let i = 0; i < 16; i++) s += HEX[this.b[this.p++]]; return s; }
  str() {
    const n = this.count(LIMITS.string, 'string');
    this.need(n);
    let s;
    try { s = UTF8.decode(this.b.subarray(this.p, this.p + n)); } catch { throw new FormatError('bad UTF-8'); }
    this.p += n;
    return s;
  }
  rest() { const v = this.b.subarray(this.p, this.end); this.p = this.end; return v; }
  done() { if (this.p !== this.end) throw new FormatError(`${this.end - this.p} trailing bytes`); }
}

const ZERO_HASH = '0'.repeat(32);

export function readColor(r) {
  const space = r.u8();
  if (space > SPACE.EXT_SRGB && space !== SPACE.UNRESOLVED) throw new FormatError(`colour space ${space}`);
  return { space, r: r.f32(), g: r.f32(), b: r.f32(), a: clamp01(r.f32()) };
}

// CATransform3D's m11..m44 (row vectors) read as a column-major matrix for column vectors: the same numbers.
function readMat(r) {
  const n = r.u8();
  if (n === 6) { const [a, b, c, d, tx, ty] = r.f32s(6); return [a, b, 0, 0, c, d, 0, 0, 0, 0, 1, 0, tx, ty, 0, 1]; }
  if (n === 16) return r.f32s(16);
  throw new FormatError(`matrix of ${n}`);
}
export const isIdentity = m => !m || m.every((v, i) => v === (i % 5 === 0 ? 1 : 0));

function readValue(r) {   // filter / sdf parameter value (5.3)
  const t = r.u8();
  switch (t) {
    case 0: return r.f32();
    case 1: return r.f32s(r.u8());
    case 2: return readColor(r);
    case 3: return { hash: r.hash() };
    case 4: return r.str();
    case 5: return readMat(r);
    case 6: return { node: r.vu() };
    default: throw new FormatError(`value type ${t}`);
  }
}

// ---- filter rules (FLS1 5.3) -----------------------------------------------------------------------------------------
// The filters a frame may carry, exactly as the guest's reader ships them. Guest twin: runtime/arm-genuine-ca/scene_tap_qc.h
// stq_fdefs_23F77 (stq_filter, stq_filters), stq_blends_23F77 (stq_compositing) and stq_backdrop; Go twin: canon/go/domain/fls1
// (the host's decoder). review/tests/test_live.py holds these tables equal to the guest's. A frame that breaks one is refused
// whole: /frames is guest-writable, so the viewer checks what the reader checked.
// [type, [[parameter, the length of its Vector (1: a scalar)], ...]]
export const FILTER_TABLE = [
  ['gaussianBlur', [['inputRadius', 1], ['inputNormalizeEdges', 1], ['inputDither', 1]]],
  ['colorSaturate', [['inputAmount', 1]]],
  ['colorBrightness', [['inputAmount', 1]]],
  ['colorMatrix', [['inputColorMatrix', 20]]],
  ['vibrantColorMatrix', [['inputColorMatrix', 20], ['inputClamp', 1], ['inputClampPreserveHue', 1], ['inputBackdropAware', 1]]],
  ['glassBackground', [['inputBlurRadius', 1], ['inputFaceColorMatrixBlack', 1], ['inputFaceColorMatrixWhite', 1],
    ['inputFaceColorMatrixSaturation', 1], ['inputFaceColorMatrixFillColor', 5], ['inputRefractionOpacity', 1],
    ['inputInnerRefractionAmount', 1], ['inputInnerRefractionHeight', 1], ['inputSDRShadowOpacity', 1],
    ['inputShadowRadius', 1], ['inputSDRHoldingToneWhite', 1], ['inputClamp', 1]]],
];
// compositingFilter: one of these, with no parameters
export const BLEND_TABLE = [
  'normalBlendMode', 'sourceOver', 'sourceIn', 'sourceOut', 'sourceAtop', 'destOver', 'destIn', 'destOut', 'destAtop', 'xor',
  'copy', 'clear', 'plusD', 'plusL', 'multiplyBlendMode', 'screenBlendMode', 'overlayBlendMode', 'darkenBlendMode',
  'lightenBlendMode', 'colorDodgeBlendMode', 'colorBurnBlendMode', 'softLightBlendMode', 'hardLightBlendMode',
  'differenceBlendMode', 'exclusionBlendMode',
];
export const FILTER_RULES = Object.freeze({
  filters: 8,             // filters in one list, at most
  params: 12,             // parameters in one filter, at most (and each named once): the guest's STQ_FSHIP
  value: 1e4,             // every parameter value within +-value
  blurRadius: 500,        // gaussianBlur's inputRadius within 0..blurRadius
  backdropScaleMin: 1 / 256,  // a backdrop's scale within [backdropScaleMin, backdropScale] (no tiny or denormal scale)
  backdropScale: 4,
  backdropFlags: 1,       // a backdrop's flags at most this (captureOnly), or backdropOff alone; its group '' or 'g' and 16 lowercase hex digits
  backdropOff: 2,         // form 2: a backdrop that is switched off, it takes nothing of what lies below
  sourceOver: Object.freeze(['normalBlendMode', 'sourceOver']),   // compositing names the reader ships as no filter (source-over)
  springRatioMin: 1e-6,   // a spring's stiffness / mass, as float32s, within [springRatioMin, springRatioMax]
  springRatioMax: 1e8,
  keyframes: 64,          // a keyframe animation's values (at least 1), key times and timing functions, each at most
});
const BACKDROP_GROUP = /^g[0-9a-f]{16}$/;
const FILTERS = new Map(FILTER_TABLE.map(([t, ps]) => [t, new Map(ps)]));
const BLENDS = new Set(BLEND_TABLE);

// A filter list as the wire carries it (5.3), then checked against the guest reader's rules. Parameters are a
// null-prototype map, so no name (__proto__, constructor) reaches Object.prototype.
function readFilters(r, compositing = false) {
  const n = r.u8();
  if (n > FILTER_RULES.filters && !r.asReader) throw new FormatError(`filters ${n}`);
  const out = [];
  for (let i = 0; i < n; i++) {
    const type = r.str(), np = r.u8(), params = Object.create(null);
    if (np > FILTER_RULES.params && !r.asReader) throw new FormatError(`params ${np}`);
    let twice = null;
    for (let k = 0; k < np; k++) {
      const name = r.str(), v = readValue(r);
      if (Object.hasOwn(params, name)) twice = name;
      params[name] = v;
    }
    out.push({ type, params, np, twice });
  }
  const why = filterRuleBroken(out, compositing);
  if (why) {
    if (!r.asReader) throw new FormatError(why);
    r.tiled = true;   // a recording made before the reader's rules: the list the reader ships instead (none, node tiled)
    return [];
  }
  return out.map(({ type, params }) => ({ type, params }));
}

// The first of the guest reader's filter rules a list breaks, or null.
function filterRuleBroken(list, compositing) {
  if (list.length > FILTER_RULES.filters) return `filters ${list.length}`;
  for (const { type, params, np, twice } of list) {
    if (np > FILTER_RULES.params) return `params ${np}`;
    const rule = compositing ? (BLENDS.has(type) ? new Map() : null) : FILTERS.get(type);
    if (!rule) return `filter type ${type}`;
    if (compositing && FILTER_RULES.sourceOver.includes(type)) return `compositing ${type}: the reader ships source-over as no filter`;
    if (twice !== null) return `filter ${type} parameter ${twice} twice`;
    for (const name of Object.keys(params)) {
      const v = params[name], len = rule.get(name);
      if (len === undefined) return `filter ${type} parameter ${name}`;
      const xs = len === 1 ? (typeof v === 'number' ? [v] : null) : (Array.isArray(v) && v.length === len ? v : null);
      if (!xs) return `filter ${type} parameter ${name} is not ${len} value${len === 1 ? '' : 's'}`;
      for (const x of xs) {
        if (!(x >= -FILTER_RULES.value && x <= FILTER_RULES.value)) return `filter ${type} parameter ${name} value`;
        if (type === 'gaussianBlur' && name === 'inputRadius' && !(x >= 0 && x <= FILTER_RULES.blurRadius)) return 'blur radius';
      }
    }
  }
  return null;
}

// Form 2's filter list (stq_filters_full): any type and parameter by a plain name, each value one to FULL.numbers numbers, or an
// empty string where the device has the name of a layer. A viewer draws those it knows and leaves out the node of any other.
const FULL = Object.freeze({ params: 64, numbers: 20, value: 1e6, lines: 8 });
const PLAIN_NAME = /^\w{1,63}$/;
function readFullFilters(r) {
  const n = r.u8();
  if (n > FILTER_RULES.filters) throw new FormatError(`filters ${n}`);
  const out = [];
  for (let i = 0; i < n; i++) {
    const type = r.str(), np = r.u8(), params = Object.create(null);
    if (!PLAIN_NAME.test(type) || np > FULL.params) throw new FormatError(`filter type of ${type.length} characters, params ${np}`);
    for (let k = 0; k < np; k++) {
      const name = r.str(), v = readValue(r), xs = typeof v === 'number' ? [v] : v;
      const plain = v === '' || Array.isArray(xs) && xs.length > 0 && xs.length <= FULL.numbers && xs.every(x => Math.abs(x) <= FULL.value);
      if (!PLAIN_NAME.test(name) || !plain || Object.hasOwn(params, name)) throw new FormatError(`filter ${type} parameter ${name}`);
      params[name] = v;
    }
    out.push({ type, params });
  }
  return out;
}

// A mesh (form 2): line i across (x) or down (y) goes from [0] to [1], both in the unit square of the node's bounds, and what is
// between two lines is stretched with them. null: no mesh.
function readMesh(r) {
  const nx = r.u8();
  if (nx === 0) return null;
  const ny = r.u8();
  if (nx < 2 || ny < 2 || nx > FULL.lines || ny > FULL.lines) throw new FormatError(`mesh ${nx} x ${ny}`);
  const lines = n => {
    const ls = Array.from({ length: n }, () => r.f32s(2));
    for (const k of [0, 1]) {
      if (ls[0][k] !== 0 || ls[n - 1][k] !== 1 || ls.some((l, i) => i > 0 && l[k] < ls[i - 1][k])) throw new FormatError('mesh lines');
    }
    return ls;
  };
  return { x: lines(nx), y: lines(ny) };
}

// A backdrop group as the guest's reader writes it (stq_backdrop): scale in [1/256, 4], flags 0, 1 or (off, in no group) 2, the group
// '' or 'g' and 16 lowercase hex digits (a keyed hash, F7); or its placeholder for one it does not ship (no group, scale 0,
// flags 0, beside an unsupported "backdrop": the node is tiled).
function readBackdrop(r) {
  const b = { group: r.str(), scale: r.f32(), flags: r.u8() };
  const placeholder = b.group === '' && b.scale === 0 && b.flags === 0;
  if (placeholder) return b;
  if (!(b.scale >= FILTER_RULES.backdropScaleMin && b.scale <= FILTER_RULES.backdropScale)) throw new FormatError(`backdrop scale ${b.scale}`);
  if (r.asReader) return b;   // a recording made before the reader hashed groups
  if (b.flags > FILTER_RULES.backdropFlags && (b.flags !== FILTER_RULES.backdropOff || b.group !== '')) throw new FormatError(`backdrop flags ${b.flags}`);
  if (b.group !== '' && !BACKDROP_GROUP.test(b.group)) throw new FormatError(`backdrop group of ${b.group.length} characters`);
  return b;
}

const DIMS_COLOR = 4;
function readAval(r) {   // animation value (5.4) -> float array, or {hash}
  const t = r.u8();
  switch (t) {
    case 0: return [r.f32()];
    case 1: return r.f32s(r.u8());
    case 2: { const c = readColor(r); return [c.r, c.g, c.b, c.a].slice(0, DIMS_COLOR); }
    case 3: return readMat(r);
    case 4: return { hash: r.hash() };
    case 5: return [r.u8() ? 1 : 0];
    default: throw new FormatError(`anim value type ${t}`);
  }
}

const MIN_NORMAL32 = 2 ** -126;   // the smallest normal float32

function readTiming(r) {
  const t = r.u8();
  if (t === 0) return null;   // linear
  if (t === 1) {
    const c = r.f32s(4);   // the bezier solver takes x as time: both control points' x within [0,1] (y may overshoot)
    if (!(c[0] >= 0 && c[0] <= 1 && c[2] >= 0 && c[2] <= 1)) throw new FormatError('timing control x out of [0,1]');
    return c;
  }
  throw new FormatError(`timing ${t}`);
}

function readAnim(r, depth = 0) {
  if (depth > LIMITS.animDepth) throw new FormatError('animation nesting');
  const a = { kind: r.u8(), begin: r.f64(), duration: r.f32(), speed: r.f32(), timeOffset: r.f64(), repeat: r.f32(),
    repeatDuration: r.f32(), flags: r.u8(), fill: r.u8(), keyPath: r.str() };
  if (a.fill > FILL.BOTH) throw new FormatError(`fill mode ${a.fill}`);
  if (!(a.duration >= 0)) a.duration = 0;
  switch (a.kind) {
    case ANIM_KIND.BASIC: case ANIM_KIND.SPRING: {
      const present = r.u8();
      if (present & 1) a.from = readAval(r);
      if (present & 2) a.to = readAval(r);
      if (present & 4) a.by = readAval(r);
      a.tf = readTiming(r);
      if (a.kind === ANIM_KIND.SPRING) {
        a.spring = { mass: r.f32(), stiffness: r.f32(), damping: r.f32(), velocity: r.f32(), overdamp: r.u8() !== 0, settling: r.f32() };
        // the oscillator divides by mass and stiffness: each a normal positive float32; damping 0 (an undamped spring) or
        // normal. The host's decoder and the guest's tap check the same (FLS1 5.4)
        const s = a.spring, normal = v => v >= MIN_NORMAL32 && v <= 3.4028234663852886e38;
        if (!(normal(s.mass) && normal(s.stiffness) && (s.damping === 0 || normal(s.damping)))) throw new FormatError('spring parameters');
        const ratio = Math.fround(s.stiffness / s.mass);   // float32 division, as the guest and the host compute it
        if (!(ratio >= Math.fround(FILTER_RULES.springRatioMin) && ratio <= FILTER_RULES.springRatioMax)) throw new FormatError('spring stiffness/mass');
      }
      break;
    }
    case ANIM_KIND.KEYFRAME: {
      a.calc = r.u8();
      const n = r.count(LIMITS.keyframes, 'keyframes');
      a.values = []; for (let i = 0; i < n; i++) a.values.push(readAval(r));
      const nt = r.count(LIMITS.keyframes, 'key times');
      a.keyTimes = r.f32s(nt);
      const nf = r.count(LIMITS.keyframes, 'timing functions');
      a.tfs = []; for (let i = 0; i < nf; i++) a.tfs.push(readTiming(r));
      // 1 to 64 values, at most 64 key times and timing functions, key times in [0,1] never decreasing (the guest checks the
      // same). Whether the lists' counts fit the values is not the wire's to check: anim.js uses each only when it fits (FLS1 5.4)
      const k = FILTER_RULES.keyframes;
      if (!r.asReader && (n === 0 || n > k || nt > k || nf > k)) throw new FormatError(`keyframes ${n}, key times ${nt}, timing functions ${nf}`);
      let prev = 0;
      for (const t of a.keyTimes) { if (!(t >= prev && t <= 1)) throw new FormatError('key times'); prev = t; }
      const ph = r.hash(); a.path = ph === ZERO_HASH ? null : ph;
      a.rotationMode = r.u8();
      break;
    }
    case ANIM_KIND.GROUP: {
      const n = r.count(LIMITS.groupChildren, 'group children');
      a.children = []; for (let i = 0; i < n; i++) a.children.push(readAnim(r, depth + 1));
      break;
    }
    case ANIM_KIND.TRANSITION:
      a.transition = { type: r.str(), subtype: r.str(), start: r.f32(), end: r.f32(), filter: readFilters(r) };
      break;
    case ANIM_KIND.MATCH_PROPERTY: {
      a.source = r.vu(); a.sourceCtx = r.vu();
      const n = r.u8(); a.keys = []; for (let i = 0; i < n; i++) a.keys.push(r.str());
      a.matchFlags = r.u8();
      break;
    }
    case ANIM_KIND.MATCH_MOVE: {
      a.source = r.vu(); a.sourceCtx = r.vu();
      const n = r.count(LIMITS.floats, 'points'); a.points = []; for (let i = 0; i < n; i++) a.points.push(r.f32s(2));
      a.moveFlags = r.u8();
      break;
    }
    default: throw new FormatError(`animation kind ${a.kind}`);
  }
  return a;
}

function readContents(r) {
  const kind = r.u8();
  if (kind === 0) return null;
  if (kind > 2) throw new FormatError(`contents kind ${kind}`);
  const c = kind === 1 ? { type: 'image', hash: r.hash(), w: r.vu(), h: r.vu(), format: r.u8() }
    : { type: 'surface', id: r.vu(), w: r.vu(), h: r.vu() };
  if (kind === 1) checkImage(c.w, c.h, c.format);
  c.scale = r.f32(); c.rect = r.f32s(4); c.center = r.f32s(4); c.gravity = r.u8(); c.minFilter = r.u8(); c.magFilter = r.u8();
  c.flipped = (r.u8() & 1) === 1;
  if (!(c.scale > 0)) c.scale = 1;
  if (c.gravity > GRAVITY.BOTTOM_RIGHT) throw new FormatError(`gravity ${c.gravity}`);
  return c;
}

function readProps(r, mask) {
  if (mask >= 2 ** G_COUNT) throw new FormatError(`unknown property group in mask ${mask}`);
  const has = bit => Math.floor(mask / 2 ** bit) % 2 === 1;
  const v = {};
  r.tiled = false;
  if (has(G.BOUNDS)) v.bounds = r.f32s(4);
  if (has(G.POSITION)) v.position = r.f32s(2);
  if (has(G.ANCHOR)) v.anchor = r.f32s(2);
  if (has(G.Z)) v.zPosition = r.f32();
  if (has(G.TRANSFORM)) { const m = readMat(r); v.transform = isIdentity(m) ? null : m; }
  if (has(G.SUBLAYER_TRANSFORM)) { const m = readMat(r); v.sublayerTransform = isIdentity(m) ? null : m; }
  if (has(G.OPACITY)) v.opacity = clamp01(r.f32());
  if (has(G.FLAGS)) v.flags = r.vu() & 0xff;
  if (has(G.CORNERS)) {
    const mode = r.u8();
    if (mode === 0) { v.cornerRadius = Math.max(0, r.f32()); v.cornerRadii = null; }
    else if (mode === 1) {
      // per corner (rx, ry): top-left, top-right, bottom-right, bottom-left. Elliptical corners draw with min(rx, ry).
      const c = r.f32s(8);
      v.cornerRadii = [0, 1, 2, 3].map(i => Math.max(0, Math.min(c[2 * i], c[2 * i + 1])));
      v.cornerRadius = Math.max(...v.cornerRadii);
    } else throw new FormatError(`corner mode ${mode}`);
    v.maskedCorners = r.u8() & 15; v.cornerCurve = r.u8() & 1;
  }
  if (has(G.BACKGROUND)) v.background = readColor(r);
  if (has(G.BORDER)) { v.borderWidth = Math.max(0, r.f32()); v.borderColor = readColor(r); }
  if (has(G.SHADOW)) {
    const color = readColor(r), opacity = clamp01(r.f32()), radius = Math.max(0, r.f32()), offset = r.f32s(2), path = r.hash();
    v.shadow = { color, opacity, radius, offset, path: path === ZERO_HASH ? null : path };
  }
  if (has(G.MASK)) v.mask = r.vu();
  if (has(G.CONTENTS)) v.contents = readContents(r);
  if (has(G.TINT)) {
    const n = r.u8();
    if (n > 2) throw new FormatError(`tints ${n}`);
    v.tint = null; v.multiply = null;
    for (let i = 0; i < n; i++) { const role = r.u8(), c = readColor(r); if (role === 0) v.tint = c; else if (role === 1) v.multiply = c; }
  }
  if (has(G.FILTERS)) v.filters = readFilters(r);
  if (has(G.BACKGROUND_FILTERS)) v.backgroundFilters = readFilters(r);
  if (has(G.COMPOSITING_FILTER)) { v.compositingFilter = readFilters(r, true); if (v.compositingFilter.length > 1) throw new FormatError('compositing filters'); }
  if (has(G.SHAPE)) {
    const path = r.hash();
    const s = { path: path === ZERO_HASH ? null : path, fill: readColor(r), stroke: readColor(r), lineWidth: Math.max(0, r.f32()),
      strokeStart: clamp01(r.f32()), strokeEnd: clamp01(r.f32()), evenOdd: r.u8() === 1, cap: r.u8(), join: r.u8(), miterLimit: r.f32() };
    const nd = r.u8();
    if (nd > LIMITS.dashes) throw new FormatError(`dashes ${nd}`);
    s.dashes = r.f32s(nd).map(x => Math.max(0, x)); s.dashPhase = r.f32();
    v.shape = s;
  }
  if (has(G.GRADIENT)) {
    const type = r.u8(), n = r.u8();
    if (type > GRADIENT_TYPE.CONIC) throw new FormatError(`gradient type ${type}`);
    if (n > LIMITS.gradientStops) throw new FormatError(`gradient stops ${n}`);
    const colors = [], locations = [];
    for (let i = 0; i < n; i++) { colors.push(readColor(r)); locations.push(r.f32()); }
    v.gradient = { type, colors, locations, start: r.f32s(2), end: r.f32s(2) };
  }
  if (has(G.TIMING)) { const begin = r.f64(), speed = r.f32(), offset = r.f64(); v.timing = (begin === 0 && speed === 1 && offset === 0) ? null : { begin, speed, offset }; }
  if (has(G.NAME)) v.name = r.str();
  if (has(G.HOST)) v.hostContext = r.vu();
  if (has(G.TILE)) { v.tile = { id: r.vu(), space: r.u8(), rect: r.f32s(4) }; if (v.tile.space > 1) throw new FormatError('tile space'); }
  if (has(G.UNSUPPORTED)) {
    const n = r.u8(); if (n > LIMITS.unsupported) throw new FormatError('unsupported list');
    v.unsupported = []; for (let i = 0; i < n; i++) v.unsupported.push(r.str());
  }
  if (has(G.REPLICATOR)) {
    v.replicator = { count: r.count(1024, 'replicator count'), transform: readMat(r), delay: r.f64(), color: readColor(r), delta: r.f32s(4) };
  }
  if (has(G.BACKDROP)) v.backdrop = readBackdrop(r);
  if (has(G.PORTAL)) v.portal = { source: r.vu(), flags: r.u8() };
  if (has(G.SDF)) {
    const shape = r.str(), n = r.u8(), params = Object.create(null);   // null prototype: see readFilters
    if (n > LIMITS.params) throw new FormatError(`sdf params ${n}`);
    for (let i = 0; i < n; i++) {
      const name = r.str();
      if (Object.hasOwn(params, name)) throw new FormatError(`sdf parameter ${name} twice`);
      params[name] = readValue(r);
    }
    v.sdf = { shape, params };
  }
  if (has(G.WAITS)) v.waits = readContents(r);
  if (has(G.MESH)) v.mesh = readMesh(r);
  if (has(G.FILTERS2)) v.filters2 = readFullFilters(r);
  if (has(G.CONTENTS_TRANSFORM)) {
    v.contentsTransform = r.f32s(6);
    if (v.contentsTransform.some(x => Math.abs(x) > FULL.value)) throw new FormatError('contentsTransform');
  }
  if (r.tiled) v.unsupported = [...(v.unsupported || []), 'filters'];   // asReader only
  return v;
}

function readPath(r) {
  const hash = r.hash(), nv = r.count(LIMITS.pathVerbs, 'path verbs');
  r.need(nv);
  const vb = r.b.slice(r.p, r.p + nv); r.p += nv;
  let need = 0;
  for (const x of vb) { if (x > VERB.CLOSE) throw new FormatError(`path verb ${x}`); need += VERB_FLOATS[x]; }
  const nf = r.count(LIMITS.pathVerbs * 6, 'path floats');
  if (nf !== need) throw new FormatError(`path floats ${nf}, verbs need ${need}`);
  const coords = new Float32Array(nf);
  for (let i = 0; i < nf; i++) coords[i] = r.f32();
  return { hash, verbs: vb, coords };
}

function readOps(r) {
  const n = r.count(LIMITS.opsPerMessage, 'ops'), ops = new Array(n);
  for (let i = 0; i < n; i++) {
    const op = r.u8();
    switch (op) {
      case OP.CTX: ops[i] = { op, ctx: r.vu(), root: r.vu() }; break;
      case OP.CTXDROP: ops[i] = { op, ctx: r.vu() }; break;
      case OP.NODE: { const id = r.vu(), kind = r.u8(), ctx = r.vu();
        if (kind >= KIND_COUNT) throw new FormatError(`node kind ${kind}`);
        ops[i] = { op, id, kind, ctx }; break; }
      case OP.DROP: ops[i] = { op, id: r.vu() }; break;
      case OP.KIDS: { const id = r.vu(), k = r.count(LIMITS.kids, 'kids'), kids = new Array(k);
        for (let j = 0; j < k; j++) kids[j] = r.vu();
        ops[i] = { op, id, kids }; break; }
      case OP.PROPS: { const id = r.vu(), mask = r.vu(); ops[i] = { op, id, mask, props: readProps(r, mask) }; break; }
      case OP.PATH: ops[i] = { op, path: readPath(r) }; break;
      case OP.ANIM: { const id = r.vu(), key = r.str(); ops[i] = { op, id, key, anim: readAnim(r) }; break; }
      case OP.UNANIM: ops[i] = { op, id: r.vu(), key: r.str() }; break;
      default: throw new FormatError(`opcode 0x${op.toString(16)}`);
    }
  }
  return ops;
}

function checkImage(w, h, format) {
  if (w < 1 || h < 1 || w > LIMITS.imageSide || h > LIMITS.imageSide || w * h > LIMITS.imagePixels) throw new FormatError(`image ${w}x${h}`);
  if (format > IMG_FORMAT.RGBA16F) throw new FormatError(`image format ${format}`);
}

// One message (tag + payload, without the length prefix) -> a plain object.
// opts.asReader: tools only (the reference recordings made before the guest reader's filter rules): a filter list that
// breaks them decodes as the reader ships it instead (no filters, the node unsupported "filters", so it is tiled) rather
// than refusing the message. Only the tools' harness passes it (renderer.js AS_READER); live.py and the page never do.
export function decodeMessage(bytes, opts = {}) {
  if (bytes.length < 1) throw new FormatError('empty message');
  const r = new Reader(bytes, 1), tag = bytes[0];
  r.asReader = !!opts.asReader;
  let m;
  switch (tag) {
    case TAG.HELLO:
      m = { tag, major: r.u16(), minor: r.u16(), size: r.f32s(2), scale: r.f32(), media: r.f64(), mono: r.u64(), features: r.vu(), device: r.str() };
      if (m.major !== MAJOR) throw new FormatError(`major version ${m.major}`);
      if (!(m.size[0] > 0 && m.size[1] > 0 && m.size[0] <= 16384 && m.size[1] <= 16384)) throw new FormatError('display size');
      if (!(m.scale > 0 && m.scale <= 8)) throw new FormatError('scale');
      break;
    case TAG.SNAPSHOT: m = { tag, seq: r.u32(), media: r.f64(), display: r.vu() }; m.ops = readOps(r); break;
    case TAG.COMMIT: m = { tag, seq: r.u32(), media: r.f64() }; m.ops = readOps(r); break;
    case TAG.CLOCK: m = { tag, media: r.f64(), mono: r.u64(), rate: r.f32() }; if (!(m.rate >= 0 && m.rate <= 64)) throw new FormatError('time scale'); break;
    case TAG.TILE: {
      m = { tag, id: r.vu(), media: r.f64(), codec: r.u8() };
      if (m.codec > 3) throw new FormatError(`tile codec ${m.codec}`);
      if (m.codec === 3) { m.w = r.vu(); m.h = r.vu(); checkImage(m.w, m.h, 0); }
      m.bytes = r.rest().slice();
      if (m.codec === 3 && m.bytes.length !== m.w * m.h * 4) throw new FormatError('tile size');
      break;
    }
    case TAG.IMAGE: m = { tag, hash: r.hash(), format: r.u8(), w: r.vu(), h: r.vu() }; checkImage(m.w, m.h, m.format); m.bytes = r.rest().slice(); break;
    case TAG.BYE: m = { tag, reason: r.str() }; break;
    default: throw new FormatError(`tag 0x${tag.toString(16)}`);
  }
  r.done();
  return m;
}

// Splits a byte stream into framed messages. feed() returns the complete ones; a partial tail waits for more bytes.
export class Framer {
  constructor(opts = {}) { this.buf = new Uint8Array(0); this.opts = opts; }
  feed(chunk) {
    let b = chunk;
    if (this.buf.length) { b = new Uint8Array(this.buf.length + chunk.length); b.set(this.buf); b.set(chunk, this.buf.length); }
    const out = [];
    let p = 0;
    while (b.length - p >= 4) {
      const n = b[p] * 16777216 + (b[p + 1] << 16) + (b[p + 2] << 8) + b[p + 3];
      if (n < 1 || n > LIMITS.frameBytes) throw new FormatError(`frame length ${n}`);
      if (b.length - p - 4 < n) break;
      out.push(decodeMessage(b.subarray(p + 4, p + 4 + n), this.opts));
      p += 4 + n;
    }
    this.buf = b.slice(p);
    return out;
  }
}

// A trace file (or bare concatenated messages) -> messages.
export function decodeTrace(bytes, opts = {}) {
  let start = 0;
  if (bytes.length >= 8 && String.fromCharCode(...bytes.subarray(0, 8)) === TRACE_MAGIC) {
    if (bytes.length < 12) throw new FormatError('trace header');
    const major = bytes[8] | (bytes[9] << 8);
    if (major !== MAJOR) throw new FormatError(`trace major ${major}`);
    start = 12;
  }
  const f = new Framer(opts), out = f.feed(bytes.subarray(start));
  if (f.buf.length) throw new FormatError(`${f.buf.length} bytes of a partial frame at the end`);
  return out;
}

// ---- writing (synthetic fixtures and tests) --------------------------------------------------------------------------

export class Writer {
  constructor() { this.a = new Uint8Array(256); this.n = 0; this.dv = new DataView(this.a.buffer); }
  grow(k) {
    if (this.n + k <= this.a.length) return;
    let c = this.a.length * 2; while (c < this.n + k) c *= 2;
    const b = new Uint8Array(c); b.set(this.a.subarray(0, this.n)); this.a = b; this.dv = new DataView(b.buffer);
  }
  u8(v) { this.grow(1); this.a[this.n++] = v; return this; }
  u16(v) { this.grow(2); this.dv.setUint16(this.n, v, true); this.n += 2; return this; }
  u32(v) { this.grow(4); this.dv.setUint32(this.n, v, true); this.n += 4; return this; }
  u64(v) { this.u32(v % 4294967296); return this.u32(Math.floor(v / 4294967296)); }
  f32(v) { this.grow(4); this.dv.setFloat32(this.n, v, true); this.n += 4; return this; }
  f64(v) { this.grow(8); this.dv.setFloat64(this.n, v, true); this.n += 8; return this; }
  f32s(a) { for (const v of a) this.f32(v); return this; }
  vu(v) { do { let c = v % 128; v = Math.floor(v / 128); if (v) c |= 0x80; this.u8(c); } while (v); return this; }
  hash(h) { h = h || ZERO_HASH; if (!/^[0-9a-f]{32}$/.test(h)) throw new Error(`hash ${h}`); for (let i = 0; i < 32; i += 2) this.u8(parseInt(h.slice(i, i + 2), 16)); return this; }
  str(s) { const b = new TextEncoder().encode(s || ''); this.vu(b.length); return this.bytes(b); }
  bytes(b) { this.grow(b.length); this.a.set(b, this.n); this.n += b.length; return this; }
  out() { return this.a.slice(0, this.n); }
}

const CLEAR = { space: 0, r: 0, g: 0, b: 0, a: 0 };
function writeColor(w, c) { c = c || CLEAR; w.u8(c.space || 0).f32(c.r).f32(c.g).f32(c.b).f32(c.a); }
function writeMat(w, m) {
  if (!m) m = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];
  if (m.length === 6) w.u8(6).f32s(m); else w.u8(16).f32s(m);
}
function writeFilters(w, fs) {
  w.u8((fs || []).length);
  for (const f of fs || []) {
    w.str(f.type); const ps = Object.entries(f.params || {}); w.u8(ps.length);
    for (const [k, v] of ps) { w.str(k); if (typeof v === 'number') w.u8(0).f32(v); else if (Array.isArray(v)) w.u8(1).u8(v.length).f32s(v); else w.u8(4).str(String(v)); }
  }
}
function writeAval(w, v) {
  if (v && v.hash) return w.u8(4).hash(v.hash);
  if (v.length === 1) return w.u8(0).f32(v[0]);
  return w.u8(1).u8(v.length).f32s(v);
}
function writeTiming(w, tf) { if (!tf) w.u8(0); else w.u8(1).f32s(tf); }
function writeAnim(w, a) {
  w.u8(a.kind || 0).f64(a.begin).f32(a.duration ?? 0.25).f32(a.speed ?? 1).f64(a.timeOffset || 0).f32(a.repeat || 0)
    .f32(a.repeatDuration || 0).u8(a.flags || 0).u8(a.fill || 0).str(a.keyPath || '');
  switch (a.kind || 0) {
    case ANIM_KIND.BASIC: case ANIM_KIND.SPRING:
      w.u8((a.from ? 1 : 0) | (a.to ? 2 : 0) | (a.by ? 4 : 0));
      for (const v of [a.from, a.to, a.by]) if (v) writeAval(w, v);
      writeTiming(w, a.tf);
      if (a.kind === ANIM_KIND.SPRING) { const s = a.spring; w.f32(s.mass).f32(s.stiffness).f32(s.damping).f32(s.velocity || 0).u8(s.overdamp ? 1 : 0).f32(s.settling || a.duration || 0); }
      break;
    case ANIM_KIND.KEYFRAME:
      w.u8(a.calc || 0).vu(a.values.length); for (const v of a.values) writeAval(w, v);
      w.vu((a.keyTimes || []).length).f32s(a.keyTimes || []);
      w.vu((a.tfs || []).length); for (const t of a.tfs || []) writeTiming(w, t);
      w.hash(a.path).u8(a.rotationMode || 0);
      break;
    case ANIM_KIND.GROUP: w.vu(a.children.length); for (const c of a.children) writeAnim(w, c); break;
    default: throw new Error(`write anim kind ${a.kind}`);
  }
}

export function propsMask(p) {
  const names = ['bounds', 'position', 'anchor', 'zPosition', 'transform', 'sublayerTransform', 'opacity', 'flags', 'corners',
    'background', 'border', 'shadow', 'mask', 'contents', 'tint', 'filters', 'backgroundFilters', 'compositingFilter', 'shape',
    'gradient', 'timing', 'name', 'hostContext', 'tile', 'unsupported', 'replicator', 'backdrop', 'portal', 'sdf',
    'waits', 'mesh', 'filters2', 'contentsTransform'];
  let m = 0;
  names.forEach((k, i) => { if (p[k] !== undefined) m += 2 ** i; });
  return m;
}

function writeContents(w, c) {
  if (!c) { w.u8(0); return; }
  if (c.type === 'surface') w.u8(2).vu(c.id).vu(c.w).vu(c.h);
  else w.u8(1).hash(c.hash).vu(c.w).vu(c.h).u8(c.format || 0);
  w.f32(c.scale || 1).f32s(c.rect || [0, 0, 1, 1]).f32s(c.center || [0, 0, 1, 1]).u8(c.gravity || 0).u8(c.minFilter || 0)
    .u8(c.magFilter || 0).u8(c.flipped ? 1 : 0);
}

// p uses the writer's own shape: corners {radius | radii[8], masked, curve}, border {width, color}, tint {a8, multiply}
function writeProps(w, p) {
  w.vu(propsMask(p));
  if (p.bounds !== undefined) w.f32s(p.bounds);
  if (p.position !== undefined) w.f32s(p.position);
  if (p.anchor !== undefined) w.f32s(p.anchor);
  if (p.zPosition !== undefined) w.f32(p.zPosition);
  if (p.transform !== undefined) writeMat(w, p.transform);
  if (p.sublayerTransform !== undefined) writeMat(w, p.sublayerTransform);
  if (p.opacity !== undefined) w.f32(p.opacity);
  if (p.flags !== undefined) w.vu(p.flags);
  if (p.corners !== undefined) {
    const c = p.corners;
    if (c.radii) w.u8(1).f32s(c.radii); else w.u8(0).f32(c.radius || 0);
    w.u8(c.masked ?? 15).u8(c.curve || 0);
  }
  if (p.background !== undefined) writeColor(w, p.background);
  if (p.border !== undefined) { w.f32(p.border.width); writeColor(w, p.border.color); }
  if (p.shadow !== undefined) { const s = p.shadow; writeColor(w, s.color); w.f32(s.opacity).f32(s.radius).f32s(s.offset).hash(s.path); }
  if (p.mask !== undefined) w.vu(p.mask);
  if (p.contents !== undefined) writeContents(w, p.contents);
  if (p.tint !== undefined) {
    const t = [];
    if (p.tint.a8) t.push([0, p.tint.a8]);
    if (p.tint.multiply) t.push([1, p.tint.multiply]);
    w.u8(t.length); for (const [role, c] of t) { w.u8(role); writeColor(w, c); }
  }
  if (p.filters !== undefined) writeFilters(w, p.filters);
  if (p.backgroundFilters !== undefined) writeFilters(w, p.backgroundFilters);
  if (p.compositingFilter !== undefined) writeFilters(w, p.compositingFilter);
  if (p.shape !== undefined) {
    const s = p.shape;
    w.hash(s.path); writeColor(w, s.fill); writeColor(w, s.stroke);
    w.f32(s.lineWidth ?? 1).f32(s.strokeStart ?? 0).f32(s.strokeEnd ?? 1).u8(s.evenOdd ? 1 : 0).u8(s.cap || 0).u8(s.join || 0)
      .f32(s.miterLimit ?? 10).u8((s.dashes || []).length).f32s(s.dashes || []).f32(s.dashPhase || 0);
  }
  if (p.gradient !== undefined) {
    const g = p.gradient;
    w.u8(g.type || 0).u8(g.colors.length);
    g.colors.forEach((c, i) => { writeColor(w, c); w.f32(g.locations ? g.locations[i] : g.colors.length > 1 ? i / (g.colors.length - 1) : 0); });
    w.f32s(g.start || [0.5, 0]).f32s(g.end || [0.5, 1]);
  }
  if (p.timing !== undefined) w.f64(p.timing.begin).f32(p.timing.speed).f64(p.timing.offset);
  if (p.name !== undefined) w.str(p.name);
  if (p.hostContext !== undefined) w.vu(p.hostContext);
  if (p.tile !== undefined) w.vu(p.tile.id).u8(p.tile.space || 0).f32s(p.tile.rect || [0, 0, 0, 0]);
  if (p.unsupported !== undefined) { w.u8(p.unsupported.length); for (const s of p.unsupported) w.str(s); }
  if (p.replicator !== undefined || p.portal !== undefined || p.sdf !== undefined) throw new Error('write: group not supported by the test writer');
  if (p.backdrop !== undefined) w.str(p.backdrop.group || '').f32(p.backdrop.scale).u8(p.backdrop.flags || 0);
  if (p.waits !== undefined) writeContents(w, p.waits);
  if (p.mesh !== undefined) {
    if (!p.mesh) w.u8(0);
    else { w.u8(p.mesh.x.length).u8(p.mesh.y.length); for (const l of [...p.mesh.x, ...p.mesh.y]) w.f32s(l); }
  }
  if (p.filters2 !== undefined) writeFilters(w, p.filters2);
  if (p.contentsTransform !== undefined) w.f32s(p.contentsTransform);
}

function writeOps(w, ops) {
  w.vu(ops.length);
  for (const o of ops) {
    w.u8(o.op);
    switch (o.op) {
      case OP.CTX: w.vu(o.ctx).vu(o.root); break;
      case OP.CTXDROP: w.vu(o.ctx); break;
      case OP.NODE: w.vu(o.id).u8(o.kind || 0).vu(o.ctx); break;
      case OP.DROP: w.vu(o.id); break;
      case OP.KIDS: w.vu(o.id).vu(o.kids.length); for (const k of o.kids) w.vu(k); break;
      case OP.PROPS: w.vu(o.id); writeProps(w, o.props); break;
      case OP.PATH: w.hash(o.path.hash).vu(o.path.verbs.length).bytes(o.path.verbs).vu(o.path.coords.length); for (const c of o.path.coords) w.f32(c); break;
      case OP.ANIM: w.vu(o.id).str(o.key); writeAnim(w, o.anim); break;
      case OP.UNANIM: w.vu(o.id).str(o.key); break;
      default: throw new Error(`write op ${o.op}`);
    }
  }
}

// A message object -> framed bytes.
export function encodeMessage(m) {
  const w = new Writer();
  w.u8(m.tag);
  switch (m.tag) {
    case TAG.HELLO: w.u16(m.major ?? MAJOR).u16(m.minor ?? MINOR).f32s(m.size).f32(m.scale).f64(m.media).u64(m.mono || 0).vu(m.features || 1).str(m.device || ''); break;
    case TAG.SNAPSHOT: w.u32(m.seq || 0).f64(m.media).vu(m.display); writeOps(w, m.ops); break;
    case TAG.COMMIT: w.u32(m.seq || 0).f64(m.media); writeOps(w, m.ops); break;
    case TAG.CLOCK: w.f64(m.media).u64(m.mono || 0).f32(m.rate ?? 1); break;
    case TAG.TILE: w.vu(m.id).f64(m.media).u8(m.codec); if (m.codec === 3) w.vu(m.w).vu(m.h); w.bytes(m.bytes); break;
    case TAG.IMAGE: w.hash(m.hash).u8(m.format).vu(m.w).vu(m.h).bytes(m.bytes); break;
    case TAG.BYE: w.str(m.reason || ''); break;
    default: throw new Error(`write tag ${m.tag}`);
  }
  const body = w.out(), out = new Uint8Array(body.length + 4);
  new DataView(out.buffer).setUint32(0, body.length, false);
  out.set(body, 4);
  return out;
}

export function encodeTrace(msgs) {
  const parts = [new TextEncoder().encode(TRACE_MAGIC), Uint8Array.of(MAJOR, 0, MINOR, 0), ...msgs.map(encodeMessage)];
  const out = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
  let o = 0; for (const p of parts) { out.set(p, o); o += p.length; }
  return out;
}
