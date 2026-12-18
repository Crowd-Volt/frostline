// The page's half of the edge's scene feed (INTERFACE-edge-feed.md, "Wire of the scene feed"; review/edge/scene.go).
// The edge sends a device's scene as kind-3 parts over many connections: STREAM slices of one raw-deflate stream of FLS1
// messages, IMAGE parts by hash, and STATUS. Feed puts them back in order, inflates them, and hands the renderer the same
// records live.py would (renderer.js accept(rec, body)), so the renderer and its worker do not change. What the page says
// back (read, again, covers) goes to `say`, which the page sends as [3, index, bytes]. It never asks for an image by name: an
// image whose parts stop coming (the scene let it go) is dropped once it has waited IMAGE_STALE_MS and room is short.
//
//   const feed = new Feed(renderer, bytes => sendKind3(index, bytes), { known, onStream });
//   feed.part(body)   // each kind-3 body from the edge (after its index byte)
//   feed.lost()       // the renderer lost its place (tile.lost): a fresh stream
//   feed.anew()       // the page's link to the edge is a new one: its streams count from the start again
//   feed.end()        // the tile goes away
//
// A tile can be made while its device's scene already streams (the grid's tile gives way to the focused one, #3383): that
// stream's STATUS went before it was there, so `known` (the newest stream the page opened for the device, which onStream
// hears) is asked for again at once, and the edge starts a stream of its own from the base.

const PART_STREAM = 1, PART_IMAGE = 2, PART_STATUS = 3;
export const HOLD_BYTES = 2 << 20;     // parts of a newer stream, or out of order, held before giving up and asking again
export const IMAGE_BYTES = 64 << 20;   // image parts held unfinished, all images together
export const IMAGE_STALE_MS = 10000;   // an unfinished image no part has come for in this long gives its room to a new one
export const MESSAGE_BYTES = 16 << 20; // one FLS1 message (FLS1.md §9)
export const SAY_MS = 200;             // how often the page says how far it is, at most
export const JOIN_MS = 1000;           // a tile made while its scene streams asks for a stream of its own this often (the edge's
                                       // againFloor), until one opens
const JOINS = 10;
const COVER_MS = 1000;                 // and its coverage, at most this often when it has not changed
const TAG_NAMES = { 0x10: 'hello', 0x11: 'snapshot', 0x12: 'commit', 0x13: 'clock', 0x14: 'tile', 0x16: 'bye' };

const hex = b => Array.from(b, x => x.toString(16).padStart(2, '0')).join('');
const u16 = (b, o) => b[o] | (b[o + 1] << 8);
const u32 = (b, o) => (b[o] | (b[o + 1] << 8) | (b[o + 2] << 16) | (b[o + 3] << 24)) >>> 0;

export class Feed {
  // renderer: {accept(rec, body), stats() -> {mode, drawn, cut, missing}}; say(Uint8Array): to the edge
  constructor(renderer, say, { now = () => performance.now(), Decompression = globalThis.DecompressionStream, known = -1,
    onStream = () => {} } = {}) {
    this.r = renderer; this.sayRaw = say; this.now = now; this.Decompression = Decompression; this.onStream = onStream;
    this.stream = -1; this.at = 0; this.parts = new Map(); this.held = 0;
    this.newer = new Map(); this.newerBytes = 0;   // parts of streams above this one: stream -> [body]
    this.images = new Map(); this.imageBytes = 0;   // "hash:level" -> {total, got: Map(offset -> bytes), n}
    this.writer = null; this.buf = new Uint8Array(0); this.n = 0;
    this.saidAt = -1; this.saidTime = 0; this.cover = null; this.coverTime = 0; this.timer = null; this.ended = false;
    this.stats = { parts: 0, bytes: 0, messages: 0, images: 0, streams: 0, again: 0, dropped: 0, joins: 0 };
    this.known = Number.isInteger(known) ? known : -1;
    this.later();   // say at once that this tile draws nothing yet, so the edge sends its pictures (review/edge/scene.go covers)
    this.join();
  }

  part(body) {
    if (this.ended || !body || body.length < 1) return;
    this.stats.parts++; this.stats.bytes += body.length;
    try {
      if (body[0] === PART_STATUS) this.status(JSON.parse(new TextDecoder().decode(body.subarray(1))));
      else if (body[0] === PART_STREAM && body.length >= 7) this.slice(u16(body, 1), u32(body, 3), body.subarray(7));
      else if (body[0] === PART_IMAGE && body.length >= 26) this.image(body);
    } catch (e) {
      console.error('a scene part the page could not take: ' + e);
      this.again();
    }
    this.later();
  }

  status(s) {
    if (!s || typeof s !== 'object') return;
    if (typeof s.off === 'string') {
      if (s.stream === this.stream) { this.close(); this.r.accept({ source: 'status', scene: 0, why: s.off }, null); }
      return;
    }
    const n = s.stream;
    if (!Number.isInteger(n) || n <= this.stream) return;   // an older stream's, or a repeat
    this.open(n, +s.w || 0, +s.h || 0);
  }

  open(n, w, h) {
    this.close();
    this.stream = n; this.at = 0; this.parts = new Map(); this.held = 0; this.buf = new Uint8Array(0);
    // images on their way stay: image parts belong to no stream, and the edge sends only the rest of a half-sent one
    this.saidAt = -1; this.stats.streams++;
    this.onStream(n);
    const ds = new this.Decompression('deflate-raw');
    this.writer = ds.writable.getWriter();
    this.writer.closed.catch(() => {});
    this.pump(ds.readable.getReader(), n);
    this.r.accept({ source: 'scene', resync: 1 }, null);
    this.r.accept({ source: 'scene', scene: 1, w, h }, null);
    for (const b of this.newer.get(n) || []) this.slice(n, u32(b, 3), b.subarray(7));
    for (const k of [...this.newer.keys()]) if (k <= n) this.newer.delete(k);
    this.newerBytes = [...this.newer.values()].flat().reduce((a, b) => a + b.length, 0);
  }

  close() {
    if (this.writer) { const w = this.writer; this.writer = null; w.abort().catch(() => {}); }
  }

  slice(n, offset, bytes) {
    if (n > this.stream) {   // its STATUS is on another connection, still on its way
      if ((this.newerBytes += bytes.length + 7) > HOLD_BYTES) { this.newer.clear(); this.newerBytes = 0; this.again(); return; }
      const b = new Uint8Array(7 + bytes.length);
      b[0] = PART_STREAM; b[1] = n & 255; b[2] = n >> 8; b.set([offset & 255, (offset >> 8) & 255, (offset >> 16) & 255, offset >>> 24], 3);
      b.set(bytes, 7);
      if (!this.newer.has(n)) this.newer.set(n, []);
      this.newer.get(n).push(b);
      return;
    }
    if (n < this.stream || !this.writer || offset + bytes.length <= this.at) return;
    if (!this.parts.has(offset) || this.parts.get(offset).length < bytes.length) {
      this.held += bytes.length - (this.parts.get(offset)?.length || 0);
      this.parts.set(offset, bytes.slice());
    }
    if (this.held > HOLD_BYTES) { this.again(); return; }
    // in order: a part may overlap what is already in (a resend can be cut otherwise than the first time)
    for (let moved = true; moved;) {
      moved = false;
      for (const [o, b] of this.parts) {
        if (o + b.length <= this.at) { this.parts.delete(o); this.held -= b.length; continue; }
        if (o > this.at) continue;
        this.parts.delete(o); this.held -= b.length;
        const fresh = b.subarray(this.at - o);
        this.at += fresh.length;
        this.writer.write(fresh).catch(() => {});
        moved = true;
      }
    }
  }

  // the inflated bytes, split into framed FLS1 messages, to the renderer in order
  async pump(reader, n) {
    try {
      for (;;) {
        const { value, done } = await reader.read();
        if (done || n !== this.stream) return;
        const all = new Uint8Array(this.buf.length + value.length);
        all.set(this.buf); all.set(value, this.buf.length);
        let o = 0;
        while (all.length - o >= 5) {
          const len = ((all[o] << 24) >>> 0) + (all[o + 1] << 16) + (all[o + 2] << 8) + all[o + 3];
          if (len < 1 || len > MESSAGE_BYTES) throw new Error('a scene message of ' + len + ' bytes');
          if (all.length - o < 4 + len) break;
          const m = all.slice(o, o + 4 + len);
          o += 4 + len;
          this.stats.messages++;
          this.r.accept({ source: 'scene', fls1: ++this.n, tag: TAG_NAMES[m[4]] || 'other' }, m);
        }
        this.buf = all.slice(o);
        if (this.buf.length > MESSAGE_BYTES + 4) throw new Error('a scene message past its cap');
      }
    } catch (e) {
      if (n === this.stream && !this.ended) { console.error('the scene stream could not be read: ' + e); this.again(); }
    }
  }

  image(body) {
    const hash = hex(body.subarray(1, 17)), level = body[17], offset = u32(body, 18), total = u32(body, 22);
    const bytes = body.subarray(26);
    if (total < 1 || total > MESSAGE_BYTES || offset + bytes.length > total) return;
    const key = hash + ':' + level;
    let im = this.images.get(key);
    const t = this.now();
    if (!im) {
      if (this.imageBytes + total > IMAGE_BYTES) this.evict(t, total);
      if (this.imageBytes + total > IMAGE_BYTES) { this.stats.dropped++; return; }
      im = { total, got: new Map(), n: 0, t };
      this.images.set(key, im);
      this.imageBytes += total;
    }
    if (im.total !== total || im.got.has(offset)) return;
    im.t = t;
    im.got.set(offset, bytes.slice());
    im.n += bytes.length;
    if (im.n < total) return;
    const whole = new Uint8Array(total);
    let filled = 0;
    for (const [o, b] of im.got) { whole.set(b, o); filled += b.length; }
    this.images.delete(key); this.imageBytes -= total;
    if (filled < total) return;   // overlapping parts: wait for a resend that fills it
    this.stats.images++;
    this.r.accept({ source: 'scene', img: hash, level }, whole);
  }

  // unfinished images no part has come for in IMAGE_STALE_MS, oldest first, until `room` more fits
  evict(t, room) {
    const stale = [...this.images].filter(([, im]) => t - im.t > IMAGE_STALE_MS).sort((a, b) => a[1].t - b[1].t);
    for (const [key, im] of stale) {
      if (this.imageBytes + room <= IMAGE_BYTES) return;
      this.images.delete(key); this.imageBytes -= im.total;
    }
  }

  again() {
    if (this.stream < 0) return;
    this.stats.again++;
    this.say({ again: this.stream });
  }

  lost() { this.again(); }

  // a stream the tile knows is on, though not from its start: asked for again (the edge restarts it, from the base, at most
  // once in its againFloor) until a stream opens, at most JOINS times
  join(tries = JOINS) {
    if (this.ended || this.stream >= 0 || this.known < 0 || tries <= 0) return;
    this.stats.joins++;
    this.say({ again: this.known });
    setTimeout(() => this.join(tries - 1), JOIN_MS);   // a no-op once a stream opened or the tile went
  }

  // the page's link to the edge is new: the edge's streams for it count from the start, so what this feed had is of no
  // stream it will see again. The tile shows pictures until the new link's first stream is whole
  anew() {
    if (this.ended) return;
    const had = this.stream >= 0;
    this.close();
    this.stream = -1; this.at = 0; this.parts = new Map(); this.held = 0; this.buf = new Uint8Array(0);
    this.newer.clear(); this.newerBytes = 0; this.saidAt = -1; this.known = -1;
    if (had) this.r.accept({ source: 'status', scene: 0, why: 'link' }, null);
    this.later();
  }

  say(obj) {
    const b = new TextEncoder().encode(JSON.stringify(obj));
    if (b.length <= 1024) this.sayRaw(b);
  }

  // what the page has read, and whether it draws all of the screen: at most every SAY_MS
  later() {
    if (this.timer || this.ended) return;
    this.timer = setTimeout(() => { this.timer = null; this.tell(); }, SAY_MS);
  }

  tell() {
    const t = this.now();
    if (this.stream >= 0 && this.at !== this.saidAt) { this.saidAt = this.at; this.say({ read: [this.stream, this.at] }); }
    const s = this.r.stats ? this.r.stats() : null;
    if (s) {
      const covers = s.mode === 'scene' && (s.cut || 0) + (s.missing || 0) === 0;
      const drawn = Math.round(Math.max(0, Math.min(1, +s.drawn || 0)) * 100) / 100;
      const c = covers + ':' + drawn;
      if (c !== this.cover || t - this.coverTime > COVER_MS) { this.cover = c; this.coverTime = t; this.say({ covers, drawn, stream: this.stream }); }
    }
  }

  end() {
    this.ended = true; this.close();
    clearTimeout(this.timer); this.timer = null;
    this.parts.clear(); this.newer.clear(); this.images.clear();
  }
}
