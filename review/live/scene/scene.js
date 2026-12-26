// The scene: every node of every context of one device, as the FLS1 ops built it, plus the playback session that applies
// commits at their host media time through a jitter buffer.

import { OP, TAG, FLAG, KIND, DEFAULT_FLAGS, LIMITS, FormatError, ANIM_KIND } from './fls1.js';
import { geometric, phase, prepare, KEY, spring } from './anim.js';

// Inline IMAGE and TILE bytes a Session holds, at most (only a session made with inline: true holds them; a live tile's
// images come as img records, decoded by draw.js's Images within its own budget).
export const INLINE_BYTES = 64 << 20;

const DEFAULTS = Object.freeze({
  bounds: [0, 0, 0, 0], position: [0, 0], anchor: [0.5, 0.5], zPosition: 0, transform: null, sublayerTransform: null,
  opacity: 1, flags: DEFAULT_FLAGS, cornerRadius: 0, cornerRadii: null, maskedCorners: 15, cornerCurve: 0, background: null,
  borderWidth: 0, borderColor: null, shadow: null, mask: 0, contents: null, tint: null, multiply: null, filters: null,
  backgroundFilters: null, compositingFilter: null, shape: null, gradient: null, timing: null, name: '', hostContext: 0,
  tile: null, unsupported: null, replicator: null, backdrop: null, portal: null, sdf: null,
  madeAt: -Infinity,    // media time of the message that made it
  holds: null, waits: null, mesh: null, filters2: null, shortFilters: null, contentsTransform: null, overrides: null,   // the contents as said, and what the feed's second form says beside them (fls1.js)
  unread: null,         // the animations of it the page does not evaluate: their key paths by their keys
  fadeUntil: -Infinity, // and the end of the last animation of it the page does not evaluate (a fade from one picture to another, a shadow's radius)
  movedAt: -Infinity,   // media time of the last commit that moved it (position, bounds or transform)
  saidAt: -Infinity,    // of the last one that changed what is not said of it
  otherAt: -Infinity,   // of the last one that gave it another picture, or took the one it had
  bornAt: -Infinity,    // of the one that put it on the screen: made it, put it among its parent's layers, or stopped hiding it
  old: false,   // its contents are from before the feed started over: probably still right, not said again yet (Scene.keepContents)
});

// A match animation's source as the scene keeps it, or null when its ids are not ids (a node id is a positive safe integer,
// a context id a non-negative one) or a key path is not a string.
export const DRAWN = 'drawn';   // the shape name under which a phone says what it drew of a glass or a soft edge
export const LARGE = 0.25;     // of the screen: what slides must be this large to count (a sheet, a keyboard, a pushed screen; not a title in the bar)
export const STRIDE_PT = 1 / 3;   // a pixel of the phone
export const MISSED_S = 0.8;   // the longest such silence seen was 0.76 s
export const AGAIN_S = 1;
export const MATCH_KEYS = 16;
const isId = (x, min) => Number.isSafeInteger(x) && x >= min;
const CORNERS = [[0, 0], [1, 0], [1, 1], [0, 1]];
function matchSource(a) {
  if (!isId(a.source, 1) || !isId(a.sourceCtx, 0)) return null;
  let keyPaths = null, whole = false;
  // a match-move by the four corners of both layers, as they are: place, scale and turn (fls1.js moveFlags: x, y, scale, rotation, unit coordinates; not the superlayer)
  if (a.kind === ANIM_KIND.MATCH_MOVE) whole = a.moveFlags === 31 && Array.isArray(a.points) && a.points.length === 4 && a.points.every((p, i) => p[0] === CORNERS[i][0] && p[1] === CORNERS[i][1]);
  if (a.kind === ANIM_KIND.MATCH_PROPERTY) {
    if (!Array.isArray(a.keys) || a.keys.length > MATCH_KEYS || !a.keys.every(k => typeof k === 'string')) return null;
    keyPaths = Object.freeze(a.keys.slice());
  }
  return Object.freeze({ kind: a.kind, source: a.source, sourceCtx: a.sourceCtx, keyPaths, whole });
}

const apart = (a, b) => { let d = 0; for (let i = 0; i < a.length; i++) d = Math.max(d, Math.abs(a[i] - b[i])); return d; };
const IDENT = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];
// how far the corners of a layer go from one transform to another, `half` of its longer side from the middle
const turned = (a, b, half) => { if (a === b) return 0; let d = 0; for (let i = 0; i < 16; i++) d = Math.max(d, Math.abs((a || IDENT)[i] - (b || IDENT)[i]) * (i >= 12 ? 1 : half)); return d; };
// A spring from a place to a place that has less than a pixel to go, now and for the rest of its time (looked at 60 times a second). Of any other animation this is not said
function nearEnd(a, t) {
  if (a.kind !== ANIM_KIND.SPRING || !a.from || !a.to || a.repeat > 1 || a.repeatDuration > 0 || !(a.duration < 10) || a.key !== KEY.POSITION && a.key !== KEY.POSITION_X && a.key !== KEY.POSITION_Y && a.key !== KEY.BOUNDS && a.key !== KEY.BOUNDS_ORIGIN) return false;
  const far = apart(a.from, a.to), speed = a.speed || 1, at = (t - a.begin) * speed + (a.timeOffset || 0);
  const step = Math.max(speed / 60, (a.duration - at) / 600);   // the app chooses the speed: a spring slowed to a millionth has 600 looks too, not a thousand million. They are counted: a hair before the end a step is too small to move x at all
  for (let x = at, looks = 0; x < a.duration && looks <= 600; x += step, looks++) if (Math.abs(1 - spring(a.spring, Math.max(0, x))) * far >= STRIDE_PT) return false;
  return true;
}

export class Node {
  constructor(id, kind, ctx) {
    this.id = id; this.kind = kind; this.ctx = ctx; this.kids = [];
    this.anims = new Map();   // key -> prepared animation, in the order added (the order they apply in)
    this.skipped = 0;         // animations the core does not evaluate (match-*, transitions, unknown key paths)
    this.matched = new Set(); // keys of its match animations: the node is cut while it has one (the page does not evaluate them)
    // key -> a match animation's source, frozen {kind, source, sourceCtx, keyPaths} (keyPaths: a match-property's, at most
    // MATCH_KEYS; null for a match-move): ids only, resolved where they are read (glass elements: compose). Kept beside
    // `matched`, never more of them than LIMITS.animsPerNode; one whose ids are not ids is not kept (its node stays cut)
    this.matchSources = new Map();
    Object.assign(this, DEFAULTS);
  }
}

const OVERRIDES = 'portalOverrides';
export class Scene {
  constructor() {
    this.nodes = new Map();
    this.contexts = new Map();   // ctx id -> root node id
    this.top = 0;                // the display context
    this.paths = new Map();      // hash -> {verbs, coords}
    this.images = new Map();     // hash -> {w, h, format, bytes}: inline IMAGE messages
    this.tiles = new Map();      // tile id -> {codec, bytes, w, h, version}
    this.inlineBytes = 0;        // the bytes in images and tiles, within INLINE_BYTES
    this.animated = new Set();   // nodes with at least one animation
    this.scrolled = new Set();   // nodes whose bounds origin moved up or down at one size: the device scrolled them
    this.size = [402, 874]; this.scale = 3;
    this.version = 0;            // bumps on every applied change: the renderer's dirty signal
    this.media = 0;              // media time of the last applied commit
    this.movedAt = -Infinity;    // and of the last one that moved a layer
    this.strodeAt = -Infinity;   // and of the last one that moved a large layer by a pixel or more (strides)
    this.startAt = -Infinity;    // and of the last SNAPSHOT
    this.missedAt = -Infinity;   // and of the last one, soon after another, that found layers moved that no commit had told of (missed)
    this.seq = 0; this.gaps = 0; this.skippedAnims = 0;
    this.edges = false;          // the feed says which layers have soft edges (FLAG.EDGE_AA): an older phone never does
    this.says = false;           // this phone says what it drew of its glasses and soft edges (compose.js DRAWN)
  }

  reset() {
    this.nodes.clear(); this.contexts.clear(); this.paths.clear(); this.animated.clear(); this.scrolled.clear(); this.top = 0;
    this.images.clear(); this.tiles.clear(); this.inlineBytes = 0;
    this.version++;
  }

  // Applies one SNAPSHOT or COMMIT. All or nothing for the caps: they are checked before anything changes.
  apply(msg) {
    let added = 0, ctxAdded = 0;
    const fresh = msg.tag === TAG.SNAPSHOT;
    for (const o of msg.ops) {
      if (o.op === OP.NODE && (fresh || !this.nodes.has(o.id))) added++;
      else if (o.op === OP.DROP && !fresh && this.nodes.has(o.id)) added--;
      else if (o.op === OP.CTX && (fresh || !this.contexts.has(o.ctx))) ctxAdded++;
      if ((o.op === OP.NODE || o.op === OP.PROPS || o.op === OP.KIDS || o.op === OP.ANIM) && o.id === 0) throw new FormatError('node id 0');
    }
    const base = fresh ? 0 : this.nodes.size, baseCtx = fresh ? 0 : this.contexts.size;
    if (base + added > LIMITS.nodes) throw new FormatError(`nodes ${base + added} > ${LIMITS.nodes}`);
    if (baseCtx + ctxAdded > LIMITS.contexts) throw new FormatError('contexts');
    this.nextMedia = msg.media;
    const before = fresh ? this.nodes : null;
    if (fresh) { this.nodes = new Map(); this.reset(); this.top = msg.display; }
    else if (msg.seq !== this.seq + 1) this.gaps++;
    for (const o of msg.ops) this.applyOp(o);
    if (fresh) for (const [id, n] of this.nodes) {   // a snapshot tells what is there, not since when: as before for the layers that were known, unknown for a page's first
      const p = before.get(id);
      if (p) { n.bornAt = p.bornAt; n.otherAt = p.otherAt; } else if (!before.size) n.bornAt = -Infinity;
    }
    if (before && before.size) this.keepContents(before);
    this.media = msg.media; this.seq = msg.seq;
    this.version++;
  }

  // The feed started over: its SNAPSHOT leaves out the pictures the reader has yet to read again (unsupported "contents"). A layer that had one keeps it, marked `old`, when it is the same layer at the same size. MEASURED on a list that starts
  // over: 2261 of 2265 such pictures came again the same (why/graft.mjs). The drawer tells every old one until its own word comes.
  keepContents(before) {
    let moved = false;
    for (const [id, n] of this.nodes) {
      const p = before.get(id);
      if (p && (p.position[0] !== n.position[0] || p.position[1] !== n.position[1] || p.bounds[0] !== n.bounds[0] || p.bounds[1] !== n.bounds[1])) moved = true;
      if (p && this.strode(p, n)) this.strodeAt = this.nextMedia;
      if (n.contents || !n.unsupported || !n.unsupported.includes('contents')) continue;
      const was = p;
      if (!was || !was.contents || was.contents.type !== 'image' || was.kind !== n.kind || was.ctx !== n.ctx || was.name !== n.name ||
        was.bounds[2] !== n.bounds[2] || was.bounds[3] !== n.bounds[3] || (was.unsupported || []).includes('contents')) continue;
      n.contents = was.contents; n.old = true;
      n.unsupported = n.unsupported.filter(u => u !== 'contents');
    }
    const t = this.nextMedia;
    if (moved) { this.movedAt = t; if (t - this.startAt < AGAIN_S) this.missedAt = t; }
    this.startAt = t;
  }

  applyOp(o) {
    switch (o.op) {
      case OP.CTX: this.contexts.set(o.ctx, o.root); break;
      case OP.CTXDROP:
        this.contexts.delete(o.ctx);
        for (const [id, n] of this.nodes) if (n.ctx === o.ctx) { this.nodes.delete(id); this.animated.delete(id); this.scrolled.delete(id); }
        break;
      case OP.NODE: { const n = new Node(o.id, o.kind, o.ctx); n.madeAt = n.bornAt = this.nextMedia; this.nodes.set(o.id, n); this.animated.delete(o.id); break; }
      case OP.DROP: this.nodes.delete(o.id); this.animated.delete(o.id); this.scrolled.delete(o.id); break;
      case OP.KIDS: {
        const n = this.nodes.get(o.id);
        if (!n) break;
        const had = new Set(n.kids);
        for (const id of o.kids) if (!had.has(id)) { const k = this.nodes.get(id); if (k) k.bornAt = this.nextMedia; }
        n.kids = o.kids; break;
      }
      case OP.PROPS: {
        const n = this.nodes.get(o.id);
        if (!n) break;
        const b = o.props.bounds, p = o.props.position;
        if (n.madeAt === this.nextMedia) { /* a new layer: this is where it is, not a move */ } else if (b && (b[0] !== n.bounds[0] || b[1] !== n.bounds[1]) || p && (p[0] !== n.position[0] || p[1] !== n.position[1]) || 'transform' in o.props) this.movedAt = n.movedAt = this.nextMedia;
        if (n.madeAt !== this.nextMedia && this.strode(n, o.props)) this.strodeAt = this.nextMedia;
        if (o.props.flags & FLAG.EDGE_AA) this.edges = true;
        if (o.props.sdf && o.props.sdf.shape === DRAWN) this.says = true;
        if (o.props.unsupported && n.madeAt !== this.nextMedia) n.saidAt = this.nextMedia;
        if ('contents' in o.props && n.contents && n.contents.hash !== o.props.contents?.hash) n.otherAt = this.nextMedia;
        if ('flags' in o.props && n.flags & FLAG.HIDDEN && !(o.props.flags & FLAG.HIDDEN)) n.bornAt = this.nextMedia;
        if (b && b[1] !== n.bounds[1] && b[3] === n.bounds[3] && n.bounds[3] > 0 && this.scrolled.size < LIMITS.nodes) this.scrolled.add(o.id);
        if (n.old && ('contents' in o.props || 'unsupported' in o.props || b && (b[2] !== n.bounds[2] || b[3] !== n.bounds[3]))) {   // its own word
          n.old = false;
          if (!('contents' in o.props)) { n.contents = null; if (!('unsupported' in o.props)) n.unsupported = [...(n.unsupported || []), 'contents']; }
        }
        Object.assign(n, o.props);
        if ('contents' in o.props) n.holds = o.props.contents;
        if ('contents' in o.props || 'waits' in o.props) n.contents = n.holds || n.waits;   // the picture it waits for: known by name before it comes
        if ('filters' in o.props) n.shortFilters = o.props.filters;
        if ('filters2' in o.props) {   // what a portal lays over its source comes in the same list (KEY PATH with _ for a dot: its numbers); it is no filter
          n.overrides = (o.props.filters2 || []).find(f => f.type === OVERRIDES)?.params || null;
          if (n.overrides) n.filters2 = o.props.filters2.filter(f => f.type !== OVERRIDES);
        }
        if ('filters' in o.props || 'filters2' in o.props) n.filters = n.filters2 && n.filters2.length ? n.filters2 : n.shortFilters;
        break;
      }
      case OP.PATH: if (this.paths.size < LIMITS.nodes) this.paths.set(o.path.hash, o.path); break;
      case OP.ANIM: {
        const n = this.nodes.get(o.id);
        if (!n) break;
        n.anims.delete(o.key);          // a replaced animation moves to the end, as a re-added one does
        if (n.unread) n.unread.delete(o.key);
        n.matched.delete(o.key); n.matchSources.delete(o.key);
        const p = prepare(o.anim);
        if (!p) {
          if (o.anim.kind === ANIM_KIND.MATCH_MOVE || o.anim.kind === ANIM_KIND.MATCH_PROPERTY) {
            n.matched.add(o.key);
            const m = matchSource(o.anim);
            if (m && n.matchSources.size < LIMITS.animsPerNode) n.matchSources.set(o.key, m);
          }
          else if (Number.isFinite(o.anim.duration) && o.anim.duration < 60) n.fadeUntil = Math.max(o.anim.begin, 0) + o.anim.duration / (o.anim.speed > 0 ? o.anim.speed : 1);
          (n.unread ??= new Map()).set(o.key, o.anim.keyPath || '');
          n.skipped++; this.skippedAnims++; break;
        }
        if (n.anims.size >= LIMITS.animsPerNode) break;
        n.anims.set(o.key, p);
        this.animated.add(o.id);
        break;
      }
      case OP.UNANIM: {
        const n = this.nodes.get(o.id);
        if (n) { n.anims.delete(o.key); if (n.unread) n.unread.delete(o.key); n.matched.delete(o.key); n.matchSources.delete(o.key); if (!n.anims.size) this.animated.delete(o.id); }
        break;
      }
      default: throw new FormatError(`op ${o.op}`);
    }
  }

  // Is anything moving at media time t, and when does the next animation start or stop. An idle scene schedules nothing.
  // Whether an animation slides, scales or turns a large layer at t, `least` points of area: not a fade, a colour, a title, a cursor's blink
  slides(t, least = 0) {
    for (const id of this.animated) {
      const n = this.nodes.get(id);
      if (!n || n.bounds[2] * n.bounds[3] < least) continue;
      const nt = n.timing ? (t - n.timing.begin) * n.timing.speed + n.timing.offset : t;
      for (const a of n.anims.values()) if (geometric(a) && phase(a, nt).moving) return true;
    }
    return false;
  }

  // Whether a commit puts a large layer somewhere else, to the eye: a pixel or more from where it last did (small steps add up: a slow finger). A spring comes to
  // rest over half a second and more by hundredths of a point (MEASURED, Settings: 580 to 910 ms after the tap), and is at rest to whoever looks
  strode(n, to) {
    const b = to.bounds || n.bounds, p = to.position || n.position, m = 'transform' in to ? to.transform : n.transform, [w, h] = this.size;
    if (Math.max(b[2] * b[3], n.bounds[2] * n.bounds[3]) < LARGE * w * h) return false;
    const was = n.stood || (n.stood = { b: n.bounds, p: n.position, m: n.transform });
    if (apart(b, was.b) < STRIDE_PT && apart(p, was.p) < STRIDE_PT && turned(m, was.m, Math.max(b[2], b[3]) / 2) < STRIDE_PT) return false;
    n.stood = { b, p, m };
    return true;
  }
  // Something large slides now, to the eye: by commits of the last `within` seconds, or by an animation that has a pixel or more still to go
  strides(t, within) {
    if (t - this.strodeAt < within) return true;
    for (const id of this.animated) {
      const n = this.nodes.get(id);
      if (!n || n.bounds[2] * n.bounds[3] < LARGE * this.size[0] * this.size[1]) continue;
      const nt = n.timing ? (t - n.timing.begin) * n.timing.speed + n.timing.offset : t;
      for (const a of n.anims.values()) if (geometric(a) && phase(a, nt).moving && !nearEnd(a, nt)) return true;
    }
    return false;
  }

  // Whether all that moves at t is small: a cursor's blink, a spinner. A layer of no size may hold large ones, and is none of these
  fidgets(t) {
    let some = false;
    for (const id of this.animated) {
      const n = this.nodes.get(id);
      if (!n) continue;
      const nt = n.timing ? (t - n.timing.begin) * n.timing.speed + n.timing.offset : t, area = n.bounds[2] * n.bounds[3];
      for (const a of n.anims.values()) {
        const ph = phase(a, nt);
        if (!ph.moving && !(n.timing && ph.next < Infinity)) continue;
        if (!area || area >= LARGE * this.size[0] * this.size[1]) return false;
        some = true;
      }
    }
    return some;
  }

  motion(t) {
    let moving = false, next = Infinity;
    for (const id of this.animated) {
      const n = this.nodes.get(id);
      if (!n) continue;
      const nt = n.timing ? (t - n.timing.begin) * n.timing.speed + n.timing.offset : t;
      for (const a of n.anims.values()) {
        const ph = phase(a, nt);
        if (ph.moving) moving = true;
        if (ph.next < next && !n.timing) next = ph.next;
        if (n.timing && ph.next < Infinity) moving = true;   // a node with its own time space: redraw while it runs
      }
    }
    return { moving, next };
  }

  // A feed that starts over again and again says nothing of what moves in between: a list had gone up to 446 pt unsaid (why/silence.mjs).
  // One start is a new beginning: its SNAPSHOT is the device's. For MISSED_S after a second one within AGAIN_S showed such a move, silence does not mean that all stands still: where things are is not sure.
  missed(t) { return t - this.missedAt < MISSED_S; }

  rootNode() { const r = this.contexts.get(this.top); return r ? this.nodes.get(r) : null; }
  get count() { return this.nodes.size; }
}

export const isGroup = a => a.kind === ANIM_KIND.GROUP;
export { FLAG };

// ---- clock ---------------------------------------------------------------------------------------------------------

// The viewer shows host media time minus the jitter buffer D. The estimate follows the earliest arrival seen (the least
// delayed message).
//
// How fast the device's clock runs is worked out here. What a CLOCK says of it is taken at its word when it can only be a rate: under 1, or 1
// on a screen of another scale. Kit 4.38.48 writes the screen's scale there (CORE-NEEDS.md), 3 on a phone, and a scene drawn at three times its
// speed is over before it is seen; a real rate is never above 1.
// A device's clock runs at 1, or at 1/2 or less (--time-scale N, 2 and up), or stands (0), so two things tell:
//   - its media time over our time, message by message as they come: past a second, about 1 can only be 1. This is known at the first
//     touch of a screen that was still, whose CLOCKs come only then.
//   - two CLOCKs, by the box's stamps, for how much slower. The stamp is when the box READ the message, sometimes late: one pair can
//     be wrong either way, and a clock that paused measures slower than it runs. A change counts when two pairs in a row agree.
//     The HELLO's stamp is the device's own: with the first CLOCK's it says 1 exactly, or nothing.
// Until either has spoken the rate is 1 and sure() is false.
//
// adapt (a live tile): D follows how unevenly the messages come, a steady link the least and a bunching one up to BUFFER_MOST, and
// the clock moves to it by at most SLEW of the time that passes, so a motion runs a little faster or slower and never jumps. The
// earliest arrival is that of the last WINDOW_S: one stamp from the future does not hold for good.
export const BUFFER_MOST = 0.25;
export const SLEW = 0.125;
export const WINDOW_S = 4;
export const RATE_OVER_S = 0.25;   // two CLOCKs nearer than this say nothing of the rate: their stamps are a few ms apart in the tap
export const RATE_SAME = 0.03;     // two rates within this share of each other are the same
export const RATE_ONE = 0.75;      // from here up a rate is 1: the next one a device can have is a half
export const FRAME_S = 1 / 60;
export const HEARD_S = 1.5;        // the device sends a CLOCK for each second of its own, on a still screen too: past this much of its
                                   // time with no word it stands still (`frame freeze` sends none) or the link does: what moves is not drawn on its own
export class Clock {
  constructor({ jitter = 0.15, now = () => performance.now() / 1000, adapt = false } = {}) {
    this.jitter = jitter; this.nowFn = now;
    this.anchorMedia = null; this.anchorLocal = 0; this.rate = 1;
    this.adapt = adapt; this.least = jitter; this.came = []; this.off = null; this.asked = 0;
    this.mark = null;   // the CLOCK the next one is measured from {media, mono: seconds}
    this.known = false; this.once = null;     // whether the rate was worked out or said; another one, seen once
    this.first = null;                        // the message arrivals are measured from, until the rate is known {local, media}
    this.heard = -Infinity;                   // the newest media time the device sent
    this.scale = 1;                           // the screen's, from the HELLO: what an older kit's CLOCK says instead of the rate
  }
  estimate(local) { return this.anchorMedia === null ? null : this.anchorMedia + (local - this.anchorLocal) * this.rate; }
  // Whether what moves may be drawn by this clock: it knows how fast the device's runs, and has heard of it lately
  sure() { return !this.adapt || this.known && this.ahead() < HEARD_S; }
  ahead() { return this.off === null ? 0 : this.nowFn() * this.rate + this.off - this.heard; }
  // A message stamped `media` arrived now.
  observe(media) {
    this.heard = media < this.heard - 1 ? media : Math.max(this.heard, media);   // far back: another device's clock
    const local = this.nowFn(), est = this.estimate(local);
    if (est === null || media > est || (this.rate === 0 && media !== est)) { this.anchorMedia = media; this.anchorLocal = local; }
    if (!this.adapt) return;
    if (!this.known) {
      const f = this.first ??= { local, media }, r = local - f.local >= 1 ? (media - f.media) / (local - f.local) : 0;
      if (r >= RATE_ONE && r <= 1 / RATE_ONE) this.sureNow();   // the rate held is 1 while none is known
      else if (r > 1 || media < f.media) this.first = { local, media };   // the first came late, or from long ago: a page that joined
    }
    this.came.push({ local, o: media - local * this.rate });
    while (this.came.length > 1 && (this.came.length > 240 || local - this.came[0].local > WINDOW_S)) this.came.shift();
  }
  // The rate is known. Nothing that moves was drawn before, and what came until now came in one go as the page joined: how late that
  // was says nothing of the link, so neither the buffer nor the drawing's place is kept from it.
  sureNow() { if (!this.known) { this.known = true; this.first = null; this.came = []; this.off = null; } }
  // The screen stood still and this message moves it: it is drawn now, from its own time on. The buffer, which a still screen does not need, comes in by SLEW
  // while it moves; a message that was late is played from its start and catches up the same way.
  begin(media) {
    if (!this.adapt || this.off === null || !(this.rate > 0)) return;
    const local = this.nowFn(), off = media + FRAME_S - local * this.rate;   // one frame on: so does the first of the device's own frames that shows it
    const was = this.off;
    if (Math.abs(off - was) <= 0.5) { this.off = off; this.asked = local; return was; }   // was: to take it back (Tile.catchUp)
  }
  hello(media, mono = 0, scale = 1) { this.scale = scale; this.observe(media); if (mono > 0 && !this.mark) this.mark = { media, mono: mono / 1e9, hello: true }; }
  // A CLOCK: the device's media time at `mono` ns of the box's clock. Without a mono (0) `said` is the rate.
  setRate(media, said, mono = 0) {
    const rate = mono > 0 ? this.measured(media, mono / 1e9, said) : said;
    if (this.adapt && rate === this.rate && this.anchorMedia !== null) { this.observe(media); return; }   // it only says that it goes on
    this.rate = rate; this.anchorMedia = media; this.anchorLocal = this.nowFn(); this.came = []; this.off = null;
    if (this.adapt) this.observe(media);
  }
  measured(media, mono, said) {
    const m = this.mark, over = m ? mono - m.mono : 0, told = said < 1 || said === 1 && this.scale > 1;
    if (!told && m && over >= 0 && over < RATE_OVER_S && media >= m.media) return this.rate;
    this.mark = { media, mono };
    const other = m && (over < 0 || media < m.media);   // another device's clock: nothing of the last one holds
    if (other) { this.known = false; this.once = this.first = null; }
    if (told) { this.once = null; this.sureNow(); return said; }
    if (!m || other) return this.known ? this.rate : 1;
    const got = (media - m.media) / over;
    if (m.hello) { if (!this.known && Math.abs(got - 1) <= RATE_SAME) this.sureNow(); return this.rate; }
    const r = got >= RATE_ONE ? 1 : got < RATE_SAME ? 0 : got;
    if (r === 0) { this.sureNow(); this.once = null; return 0; }
    if (this.rate === 0) { this.known = false; this.first = null; return 1; }   // it goes on: how fast is seen again
    // it stood still for longer than the buffer: what came before says nothing of when things come now
    if (over - (media - m.media) / this.rate > BUFFER_MOST) this.came = [];
    const same = x => x !== null && Math.abs(r - x) <= RATE_SAME * r;
    if (same(this.rate) || same(this.once)) { this.sureNow(); this.once = null; return same(this.rate) ? this.rate : r; }
    this.once = r;
    return this.rate;
  }
  // The media time the viewer draws now; null before the first message.
  now() {
    const local = this.nowFn();
    if (this.adapt && this.rate > 0 && this.came.length) {   // offsets in the device's seconds, waits in ours
      const first = Math.max(...this.came.map(c => c.o)), late = this.came.map(c => (first - c.o) / this.rate).sort((a, b) => a - b);
      this.jitter = Math.min(BUFFER_MOST, Math.max(this.least, late[Math.floor(0.95 * late.length)] + 0.008));
      const goal = first - this.jitter * this.rate, most = SLEW * this.rate * Math.max(0, local - this.asked);
      this.off = this.off === null || Math.abs(goal - this.off) > 0.5 ? goal : this.off + Math.max(-most, Math.min(most, goal - this.off));
      this.asked = local;
      return local * this.rate + this.off;
    }
    const e = this.estimate(local);
    return e === null ? null : e - this.jitter * this.rate;
  }
}

export const BACKLOG = 4096;   // commits that wait for their time; past this the oldest is applied early (a hidden tab draws nothing)

// Glass that a commit brings is on the device's screen with its next picture, and that picture's own message says what was drawn of it (Scene.says): MEASURED on seven
// recordings, 2 to 5 ms later, up to 29 in a busy app, at a picture's very moment. The bars of a list that flicks bring new glass ten times a second, and each time the
// page drew a hole for as long. So such a commit is due when the device showed it: at that word. No longer than WORD_S: where the word is known to come later than that, a
// picture without one lay between (MEASURED: 3 of some 600), and the commit is due when it was made
const WORD_S = 0.035;
function newGlass(m) {
  let ids = null;
  for (const o of m.ops) {
    if (o.op === OP.NODE && o.kind === KIND.BACKDROP) (ids ??= new Map()).set(o.id, false);
    else if (ids && o.op === OP.PROPS && ids.has(o.id)) {
      if (o.props.sdf && o.props.sdf.shape === DRAWN) ids.delete(o.id);
      else if ((o.props.filters || o.props.filters2 || []).some(f => f.type === 'glassBackground') || (o.props.unsupported || []).includes('filters')) ids.set(o.id, true);
    }
  }
  if (ids) for (const [id, glass] of ids) if (!glass) ids.delete(id);
  return ids && ids.size ? ids : null;
}
// what this commit says of the glasses that commits before it brought. A picture's message says all glass whose look is new in it: a later one that says another glass and not
// this shows that the picture came without (covered, or not on the screen), and nothing more is to wait for
function answer(pending, m) {
  for (const q of pending) {
    if (!q.brings || !q.brings.size) continue;
    let picture = false;
    for (const o of m.ops) {
      const word = o.op === OP.PROPS && !!o.props.sdf && o.props.sdf.shape === DRAWN;
      if (word || o.op === OP.DROP) { if (q.brings.delete(o.id)) q.told = m.media; picture ||= word && m.media > q.media; }
    }
    if (picture && q.brings.size) { q.brings.clear(); q.told = m.media; }
  }
}

// A device's live session: framed messages in, commits applied when the viewer clock reaches them.
//
// A commit that does not follow the one before it, or cannot be applied, ends what is known of the scene: `lost`, until the next
// SNAPSHOT. Nothing after it is applied, so a scene with a hole in it is never drawn as the device's.
export class Session {
  // inline: keep IMAGE and TILE messages (a recording's player); a live session ignores them (the host never sends them)
  constructor({ clock = new Clock(), onImage = null, inline = false } = {}) {
    this.scene = new Scene(); this.clock = clock; this.pending = []; this.onImage = onImage; this.inline = inline;
    this.hello = null; this.errors = 0; this.lastError = null;
    this.lost = false; this.seq = 0; this.heard = -Infinity;   // seq: the last SNAPSHOT or COMMIT received; heard: its media time
  }
  // One decoded message. A message that fails validation is dropped whole and counted.
  receive(m) {
    this.receiveOne(m);
    if (this.onReceive) this.onReceive(m);
  }
  receiveOne(m) {
    try {
      switch (m.tag) {
        case TAG.HELLO: this.hello = m; this.scene.size = m.size; this.scene.scale = m.scale; if (this.clock.hello) this.clock.hello(m.media, m.mono, m.scale); else this.clock.observe(m.media); break;
        case TAG.BYE: this.bye = m.reason; break;
        case TAG.SNAPSHOT:
          for (const c of this.pending.splice(0)) if (!this.lost) this.step(c);   // what was told is not missed (Scene.missed)
          this.pending.length = 0; this.lost = true; this.scene.apply(m); this.lost = false; this.seq = m.seq; this.clock.observe(m.media); break;
        case TAG.COMMIT:
          this.clock.observe(m.media);
          if (this.lost) break;
          if (m.seq !== this.seq + 1) { this.lose(new FormatError(`commit ${m.seq} after ${this.seq}`)); break; }
          if (this.scene.says) { if (this.pending.length) answer(this.pending, m); m.brings = newGlass(m); }
          this.seq = m.seq; this.heard = m.media; this.pending.push(m);
          if (this.pending.length > BACKLOG) this.step(this.pending.shift());
          break;
        case TAG.CLOCK: this.clock.setRate(m.media, m.rate, m.mono); break;
        case TAG.IMAGE: {
          if (!this.inline) break;
          const sc = this.scene, prev = sc.images.get(m.hash), n = m.bytes ? m.bytes.length : 0;
          const after = sc.inlineBytes - (prev ? prev.bytes.length : 0) + n;
          if (after > INLINE_BYTES) throw new FormatError('inline image bytes');
          sc.images.set(m.hash, { w: m.w, h: m.h, format: m.format, bytes: m.bytes }); sc.inlineBytes = after;
          if (this.onImage) this.onImage(m.hash); break;
        }
        case TAG.TILE: {
          if (!this.inline) break;
          const sc = this.scene, prev = sc.tiles.get(m.id), n = m.bytes ? m.bytes.length : 0;
          if (!prev && sc.tiles.size >= LIMITS.nodes) throw new FormatError('tiles');
          const after = sc.inlineBytes - (prev && prev.bytes ? prev.bytes.length : 0) + n;
          if (after > INLINE_BYTES) throw new FormatError('inline tile bytes');
          sc.tiles.set(m.id, { codec: m.codec, bytes: m.bytes, w: m.w, h: m.h, version: prev ? prev.version + 1 : 1 });
          sc.inlineBytes = after;
          if (this.onTile) this.onTile(m.id);
          break;
        }
        default: break;
      }
    } catch (e) {
      this.errors++; this.lastError = e;
      if (!(e instanceof FormatError)) throw e;
    }
  }
  lose(e) { this.errors++; this.lastError = e; this.lost = true; this.pending.length = 0; }
  step(m) {
    try { this.scene.apply(m); } catch (e) {
      if (!(e instanceof FormatError)) throw e;
      this.lose(e);
    }
  }
  // The page has the phone's own picture of that moment. What a commit before it still waits for was not in it, once all is here that the phone says of it: `all`, or
  // something said after it has come (the feed is in order, the pictures are beside it)
  pictured(media, all = false) {
    if (media === null || media === undefined || !Number.isFinite(media) || !all && !(this.heard > media)) return;
    for (const q of this.pending) if (q.brings && q.brings.size && q.media < media - 1e-6) { q.brings.clear(); q.told = q.media; }
  }
  // Applies every commit due at media time t. Returns true when the scene changed.
  drain(t) {
    let k = 0;
    while (k < this.pending.length && this.due(this.pending[k]) <= t) this.step(this.pending[k++]);
    if (k) this.pending.splice(0, k);
    return k > 0;
  }
  due(m) { return !m.brings ? m.media : m.brings.size ? m.media + WORD_S : m.told - m.media > WORD_S ? m.media : m.told; }
  nextDue() { return this.pending.length ? this.due(this.pending[0]) : Infinity; }
}
