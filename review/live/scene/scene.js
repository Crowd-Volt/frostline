// The scene: every node of every context of one device, as the FLS1 ops built it, plus the playback session that applies
// commits at their host media time through a jitter buffer.

import { OP, TAG, FLAG, DEFAULT_FLAGS, LIMITS, FormatError, ANIM_KIND } from './fls1.js';
import { phase, prepare } from './anim.js';

// Inline IMAGE and TILE bytes a Session holds, at most (only a session made with inline: true holds them; a live tile's
// images come as img records, decoded by draw.js's Images within its own budget).
export const INLINE_BYTES = 64 << 20;

const DEFAULTS = Object.freeze({
  bounds: [0, 0, 0, 0], position: [0, 0], anchor: [0.5, 0.5], zPosition: 0, transform: null, sublayerTransform: null,
  opacity: 1, flags: DEFAULT_FLAGS, cornerRadius: 0, cornerRadii: null, maskedCorners: 15, cornerCurve: 0, background: null,
  borderWidth: 0, borderColor: null, shadow: null, mask: 0, contents: null, tint: null, multiply: null, filters: null,
  backgroundFilters: null, compositingFilter: null, shape: null, gradient: null, timing: null, name: '', hostContext: 0,
  tile: null, unsupported: null, replicator: null, backdrop: null, portal: null, sdf: null,
});

// A match animation's source as the scene keeps it, or null when its ids are not ids (a node id is a positive safe integer,
// a context id a non-negative one) or a key path is not a string.
export const MATCH_KEYS = 16;
const isId = (x, min) => Number.isSafeInteger(x) && x >= min;
function matchSource(a) {
  if (!isId(a.source, 1) || !isId(a.sourceCtx, 0)) return null;
  let keyPaths = null;
  if (a.kind === ANIM_KIND.MATCH_PROPERTY) {
    if (!Array.isArray(a.keys) || a.keys.length > MATCH_KEYS || !a.keys.every(k => typeof k === 'string')) return null;
    keyPaths = Object.freeze(a.keys.slice());
  }
  return Object.freeze({ kind: a.kind, source: a.source, sourceCtx: a.sourceCtx, keyPaths });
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
    this.seq = 0; this.gaps = 0; this.skippedAnims = 0;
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
    if (fresh) { this.reset(); this.top = msg.display; }
    else if (msg.seq !== this.seq + 1) this.gaps++;
    for (const o of msg.ops) this.applyOp(o);
    this.media = msg.media; this.seq = msg.seq;
    this.version++;
  }

  applyOp(o) {
    switch (o.op) {
      case OP.CTX: this.contexts.set(o.ctx, o.root); break;
      case OP.CTXDROP:
        this.contexts.delete(o.ctx);
        for (const [id, n] of this.nodes) if (n.ctx === o.ctx) { this.nodes.delete(id); this.animated.delete(id); this.scrolled.delete(id); }
        break;
      case OP.NODE: this.nodes.set(o.id, new Node(o.id, o.kind, o.ctx)); this.animated.delete(o.id); break;
      case OP.DROP: this.nodes.delete(o.id); this.animated.delete(o.id); this.scrolled.delete(o.id); break;
      case OP.KIDS: { const n = this.nodes.get(o.id); if (n) n.kids = o.kids; break; }
      case OP.PROPS: {
        const n = this.nodes.get(o.id);
        if (!n) break;
        const b = o.props.bounds;
        if (b && b[1] !== n.bounds[1] && b[3] === n.bounds[3] && n.bounds[3] > 0 && this.scrolled.size < LIMITS.nodes) this.scrolled.add(o.id);
        Object.assign(n, o.props);
        break;
      }
      case OP.PATH: if (this.paths.size < LIMITS.nodes) this.paths.set(o.path.hash, o.path); break;
      case OP.ANIM: {
        const n = this.nodes.get(o.id);
        if (!n) break;
        n.anims.delete(o.key);          // a replaced animation moves to the end, as a re-added one does
        n.matched.delete(o.key); n.matchSources.delete(o.key);
        const p = prepare(o.anim);
        if (!p) {
          if (o.anim.kind === ANIM_KIND.MATCH_MOVE || o.anim.kind === ANIM_KIND.MATCH_PROPERTY) {
            n.matched.add(o.key);
            const m = matchSource(o.anim);
            if (m && n.matchSources.size < LIMITS.animsPerNode) n.matchSources.set(o.key, m);
          }
          n.skipped++; this.skippedAnims++; break;
        }
        if (n.anims.size >= LIMITS.animsPerNode) break;
        n.anims.set(o.key, p);
        this.animated.add(o.id);
        break;
      }
      case OP.UNANIM: {
        const n = this.nodes.get(o.id);
        if (n) { n.anims.delete(o.key); n.matched.delete(o.key); n.matchSources.delete(o.key); if (!n.anims.size) this.animated.delete(o.id); }
        break;
      }
      default: throw new FormatError(`op ${o.op}`);
    }
  }

  // Is anything moving at media time t, and when does the next animation start or stop. An idle scene schedules nothing.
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

  rootNode() { const r = this.contexts.get(this.top); return r ? this.nodes.get(r) : null; }
  get count() { return this.nodes.size; }
}

export const isGroup = a => a.kind === ANIM_KIND.GROUP;
export { FLAG };

// ---- clock ---------------------------------------------------------------------------------------------------------

// The viewer shows host media time minus the jitter buffer D. The estimate follows the earliest arrival seen (the least
// delayed message); CLOCK messages set the rate, so --time-scale and frame-step (rate 0) come for free.
export class Clock {
  constructor({ jitter = 0.15, now = () => performance.now() / 1000 } = {}) {
    this.jitter = jitter; this.nowFn = now;
    this.anchorMedia = null; this.anchorLocal = 0; this.rate = 1;
  }
  estimate(local) { return this.anchorMedia === null ? null : this.anchorMedia + (local - this.anchorLocal) * this.rate; }
  // A message stamped `media` arrived now.
  observe(media) {
    const local = this.nowFn(), est = this.estimate(local);
    if (est === null || media > est || (this.rate === 0 && media !== est)) { this.anchorMedia = media; this.anchorLocal = local; }
  }
  setRate(media, rate) {
    this.rate = rate; this.anchorMedia = media; this.anchorLocal = this.nowFn();
  }
  // The media time the viewer draws now; null before the first message.
  now() { const e = this.estimate(this.nowFn()); return e === null ? null : e - (this.rate === 0 ? 0 : this.jitter); }
}

export const BACKLOG = 4096;   // commits that wait for their time; past this the oldest is applied early (a hidden tab draws nothing)

// A device's live session: framed messages in, commits applied when the viewer clock reaches them.
//
// A commit that does not follow the one before it, or cannot be applied, ends what is known of the scene: `lost`, until the next
// SNAPSHOT. Nothing after it is applied, so a scene with a hole in it is never drawn as the device's.
export class Session {
  // inline: keep IMAGE and TILE messages (a recording's player); a live session ignores them (the host never sends them)
  constructor({ clock = new Clock(), onImage = null, inline = false } = {}) {
    this.scene = new Scene(); this.clock = clock; this.pending = []; this.onImage = onImage; this.inline = inline;
    this.hello = null; this.errors = 0; this.lastError = null;
    this.lost = false; this.seq = 0;   // seq: the last SNAPSHOT or COMMIT received
  }
  // One decoded message. A message that fails validation is dropped whole and counted.
  receive(m) {
    this.receiveOne(m);
    if (this.onReceive) this.onReceive(m);
  }
  receiveOne(m) {
    try {
      switch (m.tag) {
        case TAG.HELLO: this.hello = m; this.scene.size = m.size; this.scene.scale = m.scale; this.clock.observe(m.media); break;
        case TAG.BYE: this.bye = m.reason; break;
        case TAG.SNAPSHOT: this.pending.length = 0; this.lost = true; this.scene.apply(m); this.lost = false; this.seq = m.seq; this.clock.observe(m.media); break;
        case TAG.COMMIT:
          this.clock.observe(m.media);
          if (this.lost) break;
          if (m.seq !== this.seq + 1) { this.lose(new FormatError(`commit ${m.seq} after ${this.seq}`)); break; }
          this.seq = m.seq; this.pending.push(m);
          if (this.pending.length > BACKLOG) this.step(this.pending.shift());
          break;
        case TAG.CLOCK: this.clock.setRate(m.media, m.rate); break;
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
  // Applies every commit due at media time t. Returns true when the scene changed.
  drain(t) {
    let k = 0;
    while (k < this.pending.length && this.pending[k].media <= t) this.step(this.pending[k++]);
    if (k) this.pending.splice(0, k);
    return k > 0;
  }
  nextDue() { return this.pending.length ? this.pending[0].media : Infinity; }
}
