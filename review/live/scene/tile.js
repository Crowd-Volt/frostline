// One live tile's scene, off the page: it takes the device's records, keeps the scene and its images, and draws it. It runs
// in the tile's own worker (worker.js) on an OffscreenCanvas; renderer.js is the page's half. Nothing here touches the DOM.
//
// The page shows the device's pictures until this says mode 'scene': CanvasKit is loaded, a SNAPSHOT is applied, and every
// image it draws is here. From then on a layer this cannot draw is cut from the device's latest frame.

import { compose } from './compose.js';
import { Drawer, Images } from './draw.js';
import { FormatError, OP, TAG, decodeMessage } from './fls1.js';
import { LARGE, Clock, MISSED_S, Session } from './scene.js';
import { scrollerAt } from './scroll.js';
import { Warmer } from './warm.js';

export const SLOW_MS = 250;       // a draw past this (the GPU included), twice in a row, is too slow for the tile: it backs off
export const BACKOFF_FIRST_MS = 250;   // the first time off, from the end of the draw: the first tap on a page without a graphics card is two slow draws, for what they draw is made then, and the next take 30 ms (MEASURED 12-22)
export const BACKOFF_MS = 1000;   // the second time off; doubled each time again, up to BACKOFF_MAX_MS
export const BACKOFF_MAX_MS = 30000;
const CALM_MS = 10000;            // this long without trouble: the next time off is the first again
const QUICK = 5;                  // and so it is after this many quick draws in a row, when the last one was for slow draws: a machine that is too slow has none
export const EARLY_BYTES = 64 << 20;   // image bytes held for CanvasKit while it loads; past this the tile keeps to its pictures
export const GRACE_MS = 1500;     // the stream starts over (a new HELLO, a cut, a loss): the last drawing stays this long for the new SNAPSHOT
// A motion this cannot draw sharp: more than SOFT of the screen would be cut from the picture. The last sharp drawing stays until
// the motion is in (nothing came for QUIET_MS), or HOLD_MOST_MS; then it plays from its start at its own speed, each cut from the
// picture of that very moment, and ends on the settled screen. Only while something slides, scales or turns: a screen that is swapped, a text or a
// fade is shown at once, its soft parts told, for a person waits for the answer to a tap
export const SOFT = 0.15;         // a bar's glass buttons are less: such a motion plays as it comes
const CUT_LEAST = 0.01;           // less than this cut (a corner, an icon) does not tie the scene to the picture's time
export const QUIET_MS = 140;
export const STILL_MS = 250;      // nothing came for this long and nothing moves: the next commit is an answer, and is drawn at once (Clock.begin)
export const HOLD_LEAST_MS = 450; // the device may move for this long with no word: an animation is said once, and its pictures are on their way
export const HOLD_MOST_MS = 1200;
const STEP = 0.034;               // and plays by steps of at most this, however long a draw takes: nothing of it is skipped
const BEHIND_MOST = 4;
// Commits that waited (behind pictures on the line, behind a lost packet) come all at once, and each says where a list was: when most of them move one
// and the same layer they are played from the first one on, CATCH times as fast as the device was, or as much faster as it takes to be in time again after CATCH_S. After a silence of CATCH_MOST_S they are not,
// and a screen that is swapped, or anything an animation moves, is shown as it is now.
export const CATCH = 2, CATCH_S = 0.3, CATCH_MOST_S = 1;
const RING = 48;                  // pictures kept for it,
export const RING_BYTES = 96 << 20;   // of so many bytes in all: 48 of a whole phone's screen at three pixels a point would be 579 MB. The oldest goes first, onto the glass
export const COLD_MOST_MS = 8000;  // for this long at most what moves is left to the pictures, while the effects are made ready; then it is drawn, ready or not
export const REST_S = 0.5;       // no layer moved for this long: contents from before a restart are cut from the picture, which is the truth now
export const HOLD_MS = 1000;      // a picture this much older than the scene's clock holds the scene no longer (pictures stopped)
export const LAG_MS = 150;        // and while it does, the scene is never further behind its clock than this: late pictures do not make it stand, or jump
export const BEFORE_S = 1;         // a hole waits this long for a picture made after its layer came; then the last one shows: a layer made anew with the same pixels brings no new picture
export const LAG_FIRST_MS = 50;   // before the first picture of a motion: there may be none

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

// How large what moves is drawn, on a machine that cannot draw it in time at its full size (no graphics card, or a weak one): as much smaller as it takes for a draw within MOVE_MS,
// never under one pixel a point, until the screen rests for CALM_S; then once at its full size. MEASURED without a card (SwiftShader), Wikipedia's article opening: 280 ms a
// picture at three pixels a point, 47 at one. The dearer of two draws in a row does not count (a program built, a picture decoded); up again after QUICK_DRAWS with room to spare
// A cursor blinks as long as its field is open: when nothing larger moved for FIDGET_S the screen is drawn at its full size all the same, and no more than half of the time goes to it.
// Where one such drawing takes longer than FIDGET_MOST_MS (a keyboard's glass without a graphics card: 1.3 s, MEASURED) the page shows its pictures instead: a worker that
// draws for two seconds counts as hung
export const MOVE_MS = 30, CALM_S = 0.25, FIDGET_S = 1, FIDGET_MOST_MS = 400, SIZES = Object.freeze([1, 2 / 3, 1 / 2, 1 / 3]);
const QUICK_DRAWS = 30;
export class Size {
  constructor() { this.at = 0; this.last = 0; this.quick = 0; }
  // a draw at `size` of the full one took `ms`, of a screen with `density` pixels a point at full size. True: what moves is drawn smaller than it was from now on
  drawn(ms, size, density) {
    const full = ms / size ** 2, sure = Math.min(full, this.last), was = this.at, fits = k => k < SIZES.length && SIZES[k] * density >= 0.999;
    this.last = full;
    while (fits(this.at + 1) && sure * SIZES[this.at] ** 2 > MOVE_MS) this.at++;
    this.quick = this.at === was && this.at && full * SIZES[this.at - 1] ** 2 < MOVE_MS / 2 ? this.quick + 1 : 0;
    if (this.quick >= QUICK_DRAWS) { this.at--; this.quick = 0; }
    return this.at > was;
  }
}

// When a scene costs too much, how long the tile shows the frame instead.
export class Backoff {
  constructor() { this.until = 0; this.wait = BACKOFF_FIRST_MS; this.slow = this.quick = 0; this.dear = false; }
  resting(now) { return now < this.until; }
  // a draw ended at `now` after `ms`; over: it asked for more than its budget. True when the tile now rests.
  drawn(now, ms, over) {
    this.slow = ms > SLOW_MS ? this.slow + 1 : 0;
    this.quick = !over && ms < SLOW_MS / 2 ? this.quick + 1 : 0;
    if (!over && this.slow < 2) {
      if (now - this.until > CALM_MS || this.quick >= QUICK && !this.dear) this.wait = BACKOFF_FIRST_MS;
      return false;
    }
    this.slow = 0; this.dear = over;   // dear: the scene is, not the machine
    this.until = now + this.wait;
    this.wait = Math.min(Math.max(this.wait * 2, BACKOFF_MS), BACKOFF_MAX_MS);
    return true;
  }
}

// Whether the first n commits came in a lump, though they were made one after the other, and most of them move one and the same layer: a list that
// scrolls, a sheet under a finger. (That they wait here says nothing: the drawing may be waiting for a picture.)
function goesOn(q, n) {
  if (n < 3) return false;
  const made = q[n - 1].media - q[0].media;
  if (made <= STEP || (q[n - 1].came - q[0].came) / 1000 > made / 2) return false;
  const by = new Map(); let most = 0;
  for (let i = 0; i < n; i++) {
    for (const id of new Set(q[i].ops.filter(o => o.op === OP.PROPS && (o.props.bounds || o.props.position)).map(o => o.id))) { const k = (by.get(id) || 0) + 1; by.set(id, k); most = Math.max(most, k); }
  }
  return most > n / 2;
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
    this.sizing = new Size(); this.small = 1; this.movedLast = this.commitLast = -Infinity;   // how much smaller than the target the last drawing was; the media time something last moved in it, and of the last commit in it
    this.track = null;   // the layer a finger scrolls on the page {id, y}: its bounds origin goes back to the page as it changes
    this.shift = null;   // and how far ahead of the device the page has it {id, dx, dy}, in points
    this.counter = { drawn: 0, old: 0, cut: 0, missing: 0, waiting: 0, frames: 0, draws: 0, refused: 0, errors: 0, lost: 0, over: 0, slow: 0, ms: 0,
      work: 0, ahead: 0, mode: 'frames' };
    this.sharp = false;       // what is on the screen is this drawing, with next to nothing cut
    this.wait = null;         // a held motion: {from: its media time, began, came: when something last came}
    this.behind = 0;          // seconds the drawing runs behind the clock, to play a held motion
    this.late = null;         // commits that waited, being played: {t: the media time shown, clock: the clock's then, speed}
    this.ring = [];           // its pictures, oldest first: {bm, media}
    this.warmer = null; this.warmMs = 0; this.warmFrom = null;   // warm.js: the effects, drawn once out of sight
    this.grace = 0;
    this.commitAt = this.commitMedia = -Infinity; this.began0 = undefined; this.moves = false; this.pictured = true;   // when the last commit came; whether the last drawing had something moving; and whether a picture came since it began
    this.reset();
  }

  // The stream starts over. The clock goes on: it is the device's, not the stream's; and so do the layers' contents, until told anew
  reset() {
    const clock = this.session?.clock ?? new Clock({ jitter: this.jitter, now: () => this.host.now() / 1000, adapt: true });
    const scene = this.session?.scene;
    this.session = new Session({ clock });
    if (scene) this.session.scene = scene;
    this.grace = this.host.now() + GRACE_MS;
    this.live = false; this.drawnAt = null; this.held = false; this.late = null;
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

  stop() { this.off = true; this.warmer?.delete(); this.warmer = null; this.live = false; this.dropEarly(); this.lastFrame = null; if (this.images) this.images.keep(new Set()); this.tell(); }

  resize(w, h) { this.target = [w, h]; this.schedule(); }

  stats() { return { ...this.counter, moves: this.moves || this.session.pending.length > 0 ? 1 : 0, phone: this.session?.clock.estimate?.(this.host.now() / 1000) ?? null, early: this.earlyBytes, off: this.off }; }   // moves: the next drawing is due at the next frame; phone: its time now, but for the way here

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

  // the size to draw at, media time t, n commits applied since the last draw: the target, or less of it while something moves on a slow machine
  room(t, n) {
    const scene = this.session.scene; this.fidget = scene.fidgets(t);
    if (!this.fidget && scene.motion(t).moving || n > 1 || n && scene.media - this.commitLast < CALM_S) this.movedLast = t;
    this.commitLast = scene.media;
    if (this.shift) this.movedLast = t;   // led by the page. Not `track`: that is the list the last finger found, long after the finger is gone
    const moves = t - Math.max(this.movedLast, scene.movedAt) < (this.fidget ? FIDGET_S : CALM_S);
    this.coarse = this.fidget && !moves && this.sizing.at > 0 && this.sizing.last > FIDGET_MOST_MS;   // small, and not for a moment: told, as pictures
    return this.sizing.at && (moves || this.coarse) ? SIZES[this.sizing.at] : 1;
  }

  fit(k = this.small) {
    const [w, h] = this.target.map(v => Math.max(1, Math.round(v * k)));
    this.small = k;
    if (this.surface && this.surface.w === w && this.surface.h === h) return true;
    if (this.surface) this.surface.delete();
    this.surface = this.host.surface(this.CK, w, h);
    if (!this.surface) { this.stop(); return false; }   // no WebGL here
    this.surface.w = w; this.surface.h = h;
    // the programs belong to the context: a surface made on the same one finds them ready
    if (this.surface.fresh !== false && this.surface.snap?.offscreen) {
      this.warmer?.delete();
      this.warmer = new Warmer(this.CK, this.drawer, this.surface.snap.offscreen, [w, h], w / this.size.w); this.warmMs = 0; this.warmFrom = null;
    }
    return true;
  }

  // the common effects are not ready: what moves would stand still while they are made
  cold() { return !!this.warmer && !this.warmer.common && this.host.now() - (this.warmFrom ??= this.host.now()) < COLD_MOST_MS; }

  // One effect is made ready, when there is nothing else to do; the next one waits its turn behind whatever came meanwhile
  warm() {
    this.warming = null;
    if (!this.warmer || this.off || !this.surface) return;
    if (this.began !== null || this.ready() && (this.dirty || this.wait || this.behind) && !this.cold()) return;   // the next still draw goes on with it
    if (!this.surface.done()) { this.warmSoon(4); return; }
    const t = this.host.now(), more = this.warmer.step();
    this.warmFrom ??= t;
    if (more) this.surface.flush();
    this.warmMs += this.host.now() - t;
    Object.assign(this.counter, { warmed: this.warmer.at, warmMs: this.warmMs });
    if (!more) this.warmer = null;
    else this.warmSoon();
    if (this.dirty) this.next();
  }
  warmSoon(ms = 0) { if (this.warmer) this.warming ??= this.host.later(() => this.warm(), ms); }

  draw() {
    if (!this.ready()) {
      if (this.CK && this.size && this.target[0] > 0 && this.target[1] > 0 && this.fit()) this.warmSoon();   // nothing to show yet: a good time for it
      const left = this.grace - this.host.now();
      if (this.shown && left > 0) this.wake(left);   // the last drawing stays: never a soft picture between two sharp ones
      else if (this.shown) { this.shown = this.sharp = false; this.tell(); }
      return;
    }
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
    const clock = this.session.clock.now() ?? 0, now = this.replayTime(clock, start), t = this.drawTime(now), scene = this.session.scene;
    const waited = this.session.pending.length;
    this.session.pictured(this.frameMedia);
    this.session.drain(t);
    if (this.session.lost) { this.lose(); return; }
    if (this.cold() && scene.motion(t).moving) {   // told: the page has its pictures for it
      this.letGo();
      this.counter.cold = (this.counter.cold || 0) + 1;
      if (this.shown) { this.shown = this.sharp = false; this.tell(); }
      this.warmSoon(); this.wake(30);
      return;
    }
    const was = this.surface;
    if (!this.fit(this.wait ? this.small : this.room(t, waited - this.session.pending.length))) return;
    const { w, h } = this.surface;
    const list = compose(scene, t, { scale: w / this.size.w, size: [w, h], shift: this.lead(), cutOld: t - scene.movedAt > REST_S && !scene.motion(t).moving });
    this.scrolled();
    this.images.decodeMs = 0;
    const n = this.drawer.draw(this.surface.canvas, list, this.images, [w, h], { snap: this.surface.snap || null, unsure: scene.missed(t),
      pictured: this.frameMedia === null ? null : Math.max(this.frameMedia, t - BEFORE_S) });
    if (n.before > -Infinity) list.next = Math.min(list.next, n.before + BEFORE_S + 0.001);
    this.moves = list.moving;
    const soft = n.cut + n.missing > SOFT;
    const held = !n.over && this.surface === was && this.holds(soft && (!!this.wait || scene.slides(t, LARGE * this.size.w * this.size.h)), t, start, soft);
    if (!held) { this.surface.flush();   // a surface of another size begins empty: what is drawn on it is shown
      this.sharp = !soft && !n.over; if (this.sharp) this.sharpAt = t; }   // not flushed: the screen keeps the last drawing
    Object.assign(this.counter, { drawn: n.drawn, old: n.old || 0, cut: n.cut, missing: n.missing, waiting: n.waiting, work: list.stats.work || 0,
      ahead: this.shift ? this.shift.dy : 0, why: list.stats.unsupported, held: held ? 1 : 0, told: held ? this.counter.told : scene.media });   // told: the phone's time of the last word in what is on the glass
    this.counter.draws++;
    if (n.over) this.counter.over++;
    this.began = { start, over: n.over, decode: this.images.decodeMs };
    // the page switches over once the stream is applied and the frame is under every cut, and stays while the scene lives. An
    // image that has not come (the verb holds a layer that keeps changing until it rests) is cut from the frame until it does
    if (held) { this.began = null; this.tell('scene'); this.wake(30); return; }
    if (n.over) this.shown = false;
    // the page changes from its pictures to this only while the screen is still (or after a while): not in the middle of a motion
    // (a hole whose picture is too old does not keep it back: the pictures are of the screen before as a whole);
    // what moves is drawn only by a clock that is sure: else its pictures are what the device shows
    else if (list.moving && !this.session.clock.sure() || scene.missed(t)) { this.shown = false; this.counter.unsure = (this.counter.unsure || 0) + 1; }
    else if ((n.missing === 0 || n.before > -Infinity) && (this.shown || !list.moving || start - (this.could ??= start) > GRACE_MS)) this.shown = true;
    if (this.coarse) this.shown = false;
    if (this.held) {   // until the next picture; or the most it may lag, while there is something to show; or the hold's end
      const on = list.moving || this.session.pending.length > 0;
      if (on && t > this.frameMedia) this.schedule(); else this.wake((this.frameMedia + (on ? this.lag() : HOLD_MS / 1000) - now) * 1000 + 1);
    }
    else if (n.later || this.session.pending.length || this.behind || this.late) this.schedule();
    else if (list.moving) { if (this.coarse) this.wake(500); else if (this.fidget && this.small > SIZES[this.sizing.at]) this.wake(this.counter.ms); else this.schedule(); }
    else {
      const sharp = this.small < 1 ? Math.max(this.movedLast, scene.movedAt) + CALM_S - t + 0.005 : Infinity;   // the screen rests: once more, at its full size
      if (n.old) this.wake(Math.min(sharp, list.next - t, Math.max(scene.movedAt + REST_S, scene.missedAt + MISSED_S) - t + 0.01) * 1000);
      else if (Math.min(sharp, list.next) < Infinity) this.wake(Math.min(sharp, list.next - t) * 1000);
    }
    if (this.surface.done()) this.settle(); else this.next();
  }

  // Whether this drawing is kept off the screen: it would put soft parts where the last one was sharp. Not under a finger (the
  // list follows it), and not while a held motion plays
  holds(soft, t, at) {   // (a page with a rule of its own hears too, last, whether this drawing has soft parts at all)
    if (this.wait) { this.wait.ready = !soft; return true; }   // ready: what was missing has come, and it can be drawn sharp after all
    if (!soft || !this.sharp || !this.shown || this.track || this.behind) return false;
    this.wait = { from: Math.min(t, this.sharpAt ?? t), began: at, came: at };
    return true;
  }

  // the media time to draw: the clock's, or where a held motion stands or plays
  replayTime(clock, at) {
    if (this.wait) {
      const { from, began, came, ready } = this.wait;
      if (!ready && (at - came < QUIET_MS || at - began < HOLD_LEAST_MS) && at - began < HOLD_MOST_MS) return from;
      this.behind = Math.max(0, clock - from);
      this.wait = null;
    }
    if (this.behind) {
      const t = Math.min(clock - this.behind, (this.drawnAt ?? clock) + STEP);
      this.behind = clock - t;
      while (this.ring.length && this.ring[0].media <= t) this.show(this.ring.shift());
      // played to its end: back to the clock, while nothing moves
      const { moving, next } = this.session.scene.motion(t);
      if (!this.session.pending.length && !this.ring.length && !moving && !(next < clock) || this.behind > BEHIND_MOST) { this.letGo(); this.sharp = false; } else return t;
    }
    return this.catchUp(clock);
  }

  // the media time to draw while commits that waited are played, else the clock's. An animation runs by the clock and is never turned back
  catchUp(clock) {
    const q = this.session.pending, late = this.late, off = this.began0;
    this.began0 = undefined;
    // the line was silent and not the device: what looked like an answer was the first of a list's steps, all here by now. The clock is as it was before it
    if (off !== undefined && goesOn(q, q.length)) { this.session.clock.off = off; clock = this.session.clock.now(); }
    if (late) {
      late.t += Math.max(0, clock - late.clock) * late.speed; late.clock = clock;
      if (q.length && late.t < clock) return late.t;
      this.late = null;
      return clock;
    }
    let n = 0;
    while (n < q.length && q[n].media <= clock) n++;
    if (!this.shown || !goesOn(q, n) || clock - q[0].media > CATCH_MOST_S || this.session.scene.motion(clock).moving) return clock;
    this.late = { t: q[0].media, clock, speed: Math.max(CATCH, 1 + (clock - q[0].media) / CATCH_S) };
    return this.late.t;
  }

  show({ bm, media }) { this.frameMedia = media; this.images.setFrameBitmap(bm); }

  letGo() { this.behind = 0; this.wait = null; this.late = null; for (const p of this.ring) p.bm.close(); this.ring = []; }

  // Item I: a cut cell shows the device's picture, so the scene beside it is drawn at that picture's moment, or a scroll shows
  // rows twice (Settings, MEASURED: a picture 100 ms behind its scene puts the fling's p90 at 10 %, 0 ms at 2 %). While the
  // last draw cut anything, the scene's time is held at the newest picture's render time; it never goes back, and a picture
  // older than HOLD_MS holds nothing. Pictures that come late hold it back by LAG_MS at most. With no cut, or a picture with no time (an older core), the scene runs on its own clock.
  lag() { return (this.pictured ? LAG_MS : LAG_FIRST_MS) / 1000; }

  drawTime(now) {
    if (this.behind) { this.held = false; this.drawnAt = now; return now; }   // a held motion plays with its own pictures, in step
    const m = this.frameMedia, cut = this.counter.cut > CUT_LEAST;   // what is missing shows no picture: nothing to be in step with
    let t = m !== null && cut && now - m < HOLD_MS / 1000 ? Math.min(now, Math.max(m, now - this.lag())) : now;
    if (this.drawnAt !== null && t < this.drawnAt) t = Math.min(now, this.drawnAt);
    this.held = t < now;
    this.drawnAt = t;
    return t;
  }

  // the last draw is through the GPU: its time is known, and only now may the page show it
  settle() {
    const { start, over, decode } = this.began, now = this.host.now();
    this.began = null;
    this.counter.ms = now - start; this.counter.small = this.small;
    // decoding is the images' own work, done once; it is bounded per draw and says nothing about the scene's
    const lower = !over && this.sizing.drawn(now - start - decode, this.small, this.target[0] / this.size.w);
    if (!over && (lower || this.small > SIZES[this.sizing.at])) this.backoff.slow = 0;   // too slow at this size, and there is a smaller one for what moves
    else if (this.backoff.drawn(now, now - start - decode, over)) {
      if (!over) this.counter.slow++;
      if (over || this.dirty) this.shown = false;   // a screen at rest keeps its drawing: it is still the device's
      this.wake(this.backoff.until - now);
    }
    this.tell(this.shown ? 'scene' : 'frames');
    this.warmSoon();
  }

  // A finger came down at (x, y), in the device's points: the layer under it that scrolls, for the page to move ahead of the
  // device. The page hears {t: 'scroller', id, y, rect}; id 0: nothing scrolls there.
  pick(x, y) {
    const scene = this.session.scene, s = this.ready() ? scrollerAt(scene, this.session.clock.now() ?? 0, +x, +y) : null;
    this.shift = null;
    this.letGo();   // a finger is on it: live from here
    this.track = s ? { id: s.id, y: s.y } : null;
    this.host.say(s ? { t: 'scroller', id: s.id, y: s.y, rect: s.rect } : { t: 'scroller', id: 0 });
    this.schedule();
  }

  // The page has the tracked layer this far ahead of the device, in points; 0, 0: as the device has it. from: the bounds origin y the page measured that
  // from (the last 'scrolled' it heard). The device may have moved since, and the page hears of it a frame or two late: without `from` the list shakes by
  // that much for as long as the device follows the finger. A page that gives it says so again when either of the two changes
  shiftBy(id, dx, dy, from) {
    if (!this.track || id !== this.track.id) return;
    const was = this.shift;
    this.shift = dx || dy ? { id, dx: +dx || 0, dy: +dy || 0, from: typeof from === 'number' && Number.isFinite(from) ? from : null } : null;
    if (was?.dx !== this.shift?.dx || was?.dy !== this.shift?.dy || was?.from !== this.shift?.from) this.schedule();
  }

  // the lead as it is to be drawn now
  lead() {
    const s = this.shift, n = s && s.from !== null ? this.session.scene.nodes.get(s.id) : null;
    return n ? { id: s.id, dx: s.dx, dy: s.dy + s.from - n.bounds[1] } : s;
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
    for (const n of this.session.scene.nodes.values()) if (n.old) set.add(n.contents.hash);
    if (this.images) this.images.keep(set);
    for (const [h, b] of this.early) if (!set.has(h)) { this.early.delete(h); this.earlyBytes -= b.length; }
  }

  accept(rec, body) {
    if (rec.source === 'scene') this.record(rec, body);
    else if (rec.source === 'frames') this.frame(body, rec.media);
    else if (rec.source === 'status' && rec.scene === 0) { this.live = false; this.grace = 0; this.keep([]); this.schedule(); }   // the session ended
  }

  record(rec, body) {
    if (this.off) return;
    if (this.wait && (rec.img || rec.tag === 'commit' || 'fls1' in rec && rec.tag !== 'clock')) this.wait.came = this.host.now();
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
    m.came = this.host.now();
    this.session.receive(m);
    if (m.tag === TAG.COMMIT) {
      const at = this.host.now(), last = this.commitAt, still = m.media - this.commitMedia > STILL_MS / 1000;
      this.commitAt = at; this.commitMedia = m.media;
      if (!this.session.lost && at - last > STILL_MS && !this.moves && !this.behind && !this.wait) { const off = this.session.clock.begin?.(m.media); this.began0 = still ? undefined : off; this.pictured = false; }
      this.host.say?.({ t: 'came', media: m.media });
    }
    if (this.session.lost) { this.lose(); return; }
    if (m.tag === TAG.SNAPSHOT) { this.live = true; this.keep(rec.images); }
    if (m.tag === TAG.BYE) this.live = false;
    this.schedule();
  }

  // What is held is not the device's scene any more: the page shows its pictures until the next SNAPSHOT, and asks for one
  // (renderer.js, tile.lost). Once for each loss: what still comes of the old stream says nothing new.
  lose() {
    if (this.live) { this.counter.lost++; this.live = false; this.grace = this.host.now() + GRACE_MS; this.tell(this.shown ? 'scene' : 'frames'); }
    this.schedule();
  }

  // the frame as a bitmap the page composed (behind the edge the page has tiles, not an encoded picture)
  bitmap(bm, media) {
    if (!bm || this.off) { if (bm) bm.close(); return; }
    this.counter.frames++;
    const m = pictureMedia(media);
    if ((this.wait || this.behind) && this.images && m !== null) {   // for when its moment is played
      if (this.wait) this.wait.came = this.host.now();
      this.ring.push({ bm, media: m });
      while (this.ring.length > RING || this.ring.length > 1 && this.ring.reduce((n, p) => n + p.bm.width * p.bm.height * 4, 0) > RING_BYTES) this.show(this.ring.shift());
      this.schedule();
      return;
    }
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
    if (m !== this.frameMedia) { this.frameMedia = m; this.pictured = true; if (this.held) this.schedule(); }
  }
}
