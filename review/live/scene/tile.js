// One live tile's scene, off the page: it takes the device's records, keeps the scene and its images, and draws it. It runs
// in the tile's own worker (worker.js) on an OffscreenCanvas; renderer.js is the page's half. Nothing here touches the DOM.
//
// The page shows the device's pictures until this says mode 'scene': CanvasKit is loaded, a SNAPSHOT is applied, and every
// image it draws is here. From then on a layer this cannot draw is cut from the device's latest frame.

import { compose } from './compose.js';
import { Drawer, Images } from './draw.js';
import { FormatError, TAG, decodeMessage } from './fls1.js';
import { Clock, Session } from './scene.js';
import { scrollerAt } from './scroll.js';

export const SLOW_MS = 250;       // a draw past this (the GPU included), twice in a row, is too slow for the tile: it backs off
export const BACKOFF_MS = 1000;   // the first time off, from the end of the draw; doubled each time again, up to BACKOFF_MAX_MS
export const BACKOFF_MAX_MS = 30000;
const CALM_MS = 10000;            // this long without trouble: the next time off is the first again
export const EARLY_BYTES = 64 << 20;   // image bytes held for CanvasKit while it loads; past this the tile keeps to its pictures
export const HOLD_MS = 1000;      // a picture this much older than the scene's clock holds the scene no longer (pictures stopped)

// the most a render time may be (seconds of CLOCK_MONOTONIC, below a century of uptime): live.py's MEDIA_MOST, and the
// resident worker's and the core's renderMediaMost; canon/ci/tests/test_render_media_bound.py pins all four to one number
export const MEDIA_MOST = 3.2e9;

// When a picture was rendered, on the scene's media clock (live.py's `media`), or null: an older core says none.
export function pictureMedia(v) {
  return typeof v === 'number' && Number.isFinite(v) && v > 0 && v < MEDIA_MOST ? v : null;
}

// One framed FLS1 message (u32 big-endian length, then the message) -> the decoded message.
function unframe(body, opts) {
  if (!body || body.length < 5) throw new FormatError('scene record without a message');
  const n = ((body[0] << 24) >>> 0) + (body[1] << 16) + (body[2] << 8) + body[3];
  if (n !== body.length - 4) throw new FormatError('scene record length');
  return decodeMessage(body.subarray(4), opts);
}

// When a scene costs too much, how long the tile shows the frame instead.
export class Backoff {
  constructor() { this.until = 0; this.wait = BACKOFF_MS; this.slow = 0; }
  resting(now) { return now < this.until; }
  // a draw ended at `now` after `ms`; over: it asked for more than its budget. True when the tile now rests.
  drawn(now, ms, over) {
    this.slow = ms > SLOW_MS ? this.slow + 1 : 0;
    if (!over && this.slow < 2) {
      if (now - this.until > CALM_MS) this.wait = BACKOFF_MS;
      return false;
    }
    this.slow = 0;
    this.until = now + this.wait;
    this.wait = Math.min(this.wait * 2, BACKOFF_MAX_MS);
    return true;
  }
}

// host: {frame(fn) -> an animation frame, later(fn, ms) -> a timer, cancel(timer), now() -> ms, state(stats) -> tell the
// page, surface(CK, w, h) -> {canvas, flush(), done() -> has the GPU finished the last flush, delete()} or null}
export class Tile {
  constructor(host, { jitter = 0.05, asReader = false } = {}) {
    this.host = host; this.jitter = jitter; this.asReader = asReader;
    this.CK = null; this.drawer = null; this.images = null; this.surface = null;
    this.session = null; this.size = null; this.target = [0, 0];
    this.scheduled = false; this.dirty = false; this.timer = null; this.live = false; this.shown = false; this.began = null;
    this.early = new Map(); this.earlyBytes = 0;   // images that came before CanvasKit loaded
    this.lastFrame = null;                         // and the latest frame
    this.frameMedia = null;   // when the latest frame was rendered (pictureMedia), null when it did not say
    this.drawnAt = null; this.held = false;   // the media time last drawn; whether it was held back to the picture's
    this.off = false;   // no CanvasKit, or more early images than EARLY_BYTES: scene records are ignored, pictures only
    this.backoff = new Backoff();
    this.track = null;   // the layer a finger scrolls on the page {id, y}: its bounds origin goes back to the page as it changes
    this.shift = null;   // and how far ahead of the device the page has it {id, dx, dy}, in points
    this.counter = { drawn: 0, cut: 0, missing: 0, waiting: 0, frames: 0, draws: 0, refused: 0, errors: 0, lost: 0, over: 0, slow: 0, ms: 0,
      work: 0, ahead: 0, mode: 'frames' };
    this.reset();
  }

  reset() {
    this.session = new Session({ clock: new Clock({ jitter: this.jitter, now: () => this.host.now() / 1000 }) });
    this.live = false; this.drawnAt = null; this.held = false;
  }

  // CanvasKit, or null when there is none: the pictures stay
  kit(CK) {
    if (!CK) { this.stop(); return; }
    this.CK = CK; this.drawer = new Drawer(CK); this.images = new Images(CK);
    for (const [h, b] of this.early) this.images.put(h, b);
    this.dropEarly();
    if (this.lastFrame) {
      if (this.lastFrame instanceof Uint8Array) this.images.setFrame(this.lastFrame); else this.images.setFrameBitmap(this.lastFrame);
      this.lastFrame = null;
    }
    this.schedule();
  }

  stop() { this.off = true; this.live = false; this.dropEarly(); this.lastFrame = null; if (this.images) this.images.keep(new Set()); this.tell(); }

  resize(w, h) { this.target = [w, h]; this.schedule(); }

  stats() { return { ...this.counter, early: this.earlyBytes, off: this.off }; }

  tell(mode = 'frames') {
    this.counter.mode = mode;
    this.host.state(this.stats());
  }

  ready() { return !!(this.CK && this.live && this.session.scene.rootNode() && this.size && this.target[0] > 0 && this.target[1] > 0); }

  // something changed: draw it
  schedule() { this.dirty = true; this.next(); }

  next() {
    if (this.scheduled || this.off) return;
    this.scheduled = true;
    this.host.frame(() => { this.scheduled = false; this.draw(); });
  }

  // a draw at media time `t` (an animation starts), or after `ms`
  wake(ms) {
    this.host.cancel(this.timer);
    this.timer = ms < Infinity ? this.host.later(() => this.schedule(), Math.min(Math.max(0, ms), 60000)) : null;
  }

  fit() {
    const [w, h] = this.target;
    if (this.surface && this.surface.w === w && this.surface.h === h) return true;
    if (this.surface) this.surface.delete();
    this.surface = this.host.surface(this.CK, w, h);
    if (!this.surface) { this.stop(); return false; }   // no WebGL here
    this.surface.w = w; this.surface.h = h;
    return true;
  }

  draw() {
    if (!this.ready()) { if (this.shown) { this.shown = false; this.tell(); } return; }
    if (this.began !== null) {   // the last draw: the GPU may still be at it, and its time counts as the scene's
      if (!this.surface.done()) { this.next(); return; }
      this.settle();
    }
    if (!this.dirty || !this.fit()) return;
    this.dirty = false;
    const start = this.host.now();
    if (this.backoff.resting(start)) {   // nothing is drawn: the page shows its pictures
      if (this.shown) { this.shown = false; this.tell(); }
      this.wake(this.backoff.until - start);
      return;
    }
    const now = this.session.clock.now() ?? 0, t = this.drawTime(now), [w, h] = this.target, scene = this.session.scene;
    this.session.drain(t);
    if (this.session.lost) { this.lose(); return; }
    const list = compose(scene, t, { scale: w / this.size.w, size: [w, h], shift: this.shift });
    this.scrolled();
    this.images.decodeMs = 0;
    const n = this.drawer.draw(this.surface.canvas, list, this.images, [w, h], { snap: this.surface.snap || null });
    this.surface.flush();
    Object.assign(this.counter, { drawn: n.drawn, cut: n.cut, missing: n.missing, waiting: n.waiting, work: list.stats.work || 0,
      ahead: this.shift ? this.shift.dy : 0 });
    this.counter.draws++;
    if (n.over) this.counter.over++;
    this.began = { start, over: n.over, decode: this.images.decodeMs };
    // the page switches over once the stream is applied and the frame is under every cut, and stays while the scene lives. An
    // image that has not come (the verb holds a layer that keeps changing until it rests) is cut from the frame until it does
    if (n.over) this.shown = false;
    else if (n.missing === 0) this.shown = true;
    if (this.held) this.wake((this.frameMedia + HOLD_MS / 1000 - now) * 1000);   // the next picture, or the hold's end
    else if (list.moving || n.later || this.session.pending.length) this.schedule();
    else if (list.next < Infinity) this.wake((list.next - t) * 1000);
    if (this.surface.done()) this.settle(); else this.next();
  }

  // Item I: a cut cell shows the device's picture, so the scene beside it is drawn at that picture's moment, or a scroll shows
  // rows twice (Settings, MEASURED: a picture 100 ms behind its scene puts the fling's p90 at 10 %, 0 ms at 2 %). While the
  // last draw cut anything, the scene's time is held at the newest picture's render time; it never goes back, and a picture
  // older than HOLD_MS holds nothing. With no cut, or a picture with no time (an older core), the scene runs on its own clock.
  drawTime(now) {
    const m = this.frameMedia, cut = this.counter.cut + this.counter.missing > 0;
    let t = m !== null && cut && now - m < HOLD_MS / 1000 ? Math.min(now, m) : now;
    if (this.drawnAt !== null && t < this.drawnAt) t = Math.min(now, this.drawnAt);
    this.held = t < now;
    this.drawnAt = t;
    return t;
  }

  // the last draw is through the GPU: its time is known, and only now may the page show it
  settle() {
    const { start, over, decode } = this.began, now = this.host.now();
    this.began = null;
    this.counter.ms = now - start;
    // decoding is the images' own work, done once; it is bounded per draw and says nothing about the scene's
    if (this.backoff.drawn(now, now - start - decode, over)) {
      if (!over) this.counter.slow++;
      this.shown = false;
      this.wake(this.backoff.until - now);
    }
    this.tell(this.shown ? 'scene' : 'frames');
  }

  // A finger came down at (x, y), in the device's points: the layer under it that scrolls, for the page to move ahead of the
  // device. The page hears {t: 'scroller', id, y, rect}; id 0: nothing scrolls there.
  pick(x, y) {
    const scene = this.session.scene, s = this.ready() ? scrollerAt(scene, this.session.clock.now() ?? 0, +x, +y) : null;
    this.shift = null;
    this.track = s ? { id: s.id, y: s.y } : null;
    this.host.say(s ? { t: 'scroller', id: s.id, y: s.y, rect: s.rect } : { t: 'scroller', id: 0 });
    this.schedule();
  }

  // the page has the tracked layer this far ahead of the device, in points; 0, 0: as the device has it
  shiftBy(id, dx, dy) {
    if (!this.track || id !== this.track.id) return;
    const was = this.shift;
    this.shift = dx || dy ? { id, dx: +dx || 0, dy: +dy || 0 } : null;
    if (was?.dx !== this.shift?.dx || was?.dy !== this.shift?.dy) this.schedule();
  }

  // where the device has the tracked layer in what is drawn now: the page's lead is measured from it
  scrolled() {
    const k = this.track;
    if (!k) return;
    const n = this.session.scene.nodes.get(k.id);
    if (!n) { this.track = this.shift = null; this.host.say({ t: 'scroller', id: 0 }); return; }
    if (n.bounds[1] !== k.y) { k.y = n.bounds[1]; this.host.say({ t: 'scrolled', id: k.id, y: k.y }); }
  }

  dropEarly() { this.early.clear(); this.earlyBytes = 0; }

  // the images the scene still uses (a SNAPSHOT's, or a checkpoint's keep record): every other is freed
  keep(names) {
    if (!Array.isArray(names)) return;
    const set = new Set(names.filter(h => typeof h === 'string'));
    if (this.images) this.images.keep(set);
    for (const [h, b] of this.early) if (!set.has(h)) { this.early.delete(h); this.earlyBytes -= b.length; }
  }

  accept(rec, body) {
    if (rec.source === 'scene') this.record(rec, body);
    else if (rec.source === 'frames') this.frame(body, rec.media);
    else if (rec.source === 'status' && rec.scene === 0) { this.live = false; this.keep([]); this.schedule(); }   // the session ended
  }

  record(rec, body) {
    if (this.off) return;
    if (rec.resync) { this.reset(); this.schedule(); return; }   // the server cut this stream: its snapshot follows
    if ('keep' in rec) { this.keep(rec.keep); return; }
    if ('scene' in rec) { this.size = { w: +rec.w || 0, h: +rec.h || 0 }; if (!(this.size.w > 0 && this.size.h > 0)) this.size = null; this.schedule(); return; }
    if (rec.refused) { this.counter.refused++; return; }
    if (rec.img) {
      if (this.images) this.images.put(rec.img, body);
      else if (!body || this.early.has(rec.img)) return;
      else if (this.earlyBytes + body.length > EARLY_BYTES) this.stop();
      else { this.early.set(rec.img, body); this.earlyBytes += body.length; }
      this.schedule();
      return;
    }
    if (!('fls1' in rec) && !('checkpoint' in rec)) return;
    let m;
    try {
      m = unframe(body, { asReader: this.asReader });
    } catch (e) {
      if (!(e instanceof FormatError)) throw e;
      this.counter.errors++;
      this.lose();
      return;
    }
    if (m.tag === TAG.HELLO) this.reset();
    this.session.receive(m);
    if (this.session.lost) { this.lose(); return; }
    if (m.tag === TAG.SNAPSHOT) { this.live = true; this.keep(rec.images); }
    if (m.tag === TAG.BYE) this.live = false;
    this.schedule();
  }

  // What is held is not the device's scene any more: the page shows its pictures until the next SNAPSHOT, and asks for one
  // (renderer.js, tile.lost). Once for each loss: what still comes of the old stream says nothing new.
  lose() {
    if (this.live) { this.counter.lost++; this.live = this.shown = false; this.tell(); }
    this.schedule();
  }

  // the frame as a bitmap the page composed (behind the edge the page has tiles, not an encoded picture)
  bitmap(bm, media) {
    if (!bm || this.off) { if (bm) bm.close(); return; }
    this.counter.frames++;
    this.stamp(media);
    if (!this.images) { if (this.lastFrame && !(this.lastFrame instanceof Uint8Array)) this.lastFrame.close(); this.lastFrame = bm; }
    else if (this.images.setFrameBitmap(bm)) this.schedule();
  }

  frame(body, media) {
    if (!body || this.off) return;
    this.counter.frames++;
    this.stamp(media);
    if (!this.images) this.lastFrame = body;
    else if (this.images.setFrame(body)) this.schedule();
  }

  // the newest picture's render time: a held scene moves on to it
  stamp(media) {
    const m = pictureMedia(media);
    if (m !== this.frameMedia) { this.frameMedia = m; if (this.held) this.schedule(); }
  }
}
