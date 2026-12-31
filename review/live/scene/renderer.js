// The drawn renderer of a live tile (FROM-live-canvas CONTRACT v1: renderers.scene = (device, tile) => Renderer).
//
// This is the page's half, and it does no scene work: it shows the device's pictures (the `frames` source), hands the
// records to the tile's own worker (worker.js, tile.js), and shows the worker's drawing over the pictures once that says
// its first scene is whole. The pictures are there from the first one, with or without CanvasKit, so a tile is never blank.
//
// A watchdog ends a worker that stops answering, and the tile is pictures again: what a scene can cost is bounded in the
// worker (budget.js), and whatever that misses still cannot hold up the page or anyone's input.
//
// tile.lost(), when the page gives one, is called once for each time the worker lost its place in the stream (a commit is
// missing, or could not be applied). The tile shows pictures from then on, and the scene again after the next SNAPSHOT, so the
// page should ask for one: the server sends none unasked.
//
// The tile's corner shows the counter: the share of the screen drawn, and the share cut from the frames.

import { CANVASKIT_SHA256 } from './kitpins.js';
import { sha256Hex } from './sha256.js';

const KIT = '/canvaskit/';   // live.py serves the kit's CanvasKit here (canon/stack/kit/fetch_canvaskit.py)
const MAX_SCALE = 3;         // device pixels per point, at most: a tile is never drawn finer than the device itself
const RETRY_MS = [2000, 5000, 15000];   // a CanvasKit that did not load is asked for again after each; then the tile keeps to pictures
export const PING_MS = 500;        // the watchdog asks this often

/** the folder of CanvasKit's name at base: its pin, 12 hex (live.py CANVASKIT_PATH). Every CanvasKit URL is under its file's
 * pin and never changes, so a new pin is new URLs: no cached canvaskit.js of the pin before is run with a new wasm */
export const kitDir = (base, name, pins = CANVASKIT_SHA256) => `${base}${String(pins[name]).slice(0, 12)}/`;
export const PINGS_LOST = 4;       // this many asked in a row with no answer: the worker hangs
export const START_MS = 60000;     // a worker's script, and its canvaskit.js, may take this long: they come over the page's link
// CanvasKit's start and the first draw after it may take this long: shaders, the first images on the GPU, on a software GL
// the first frame read back. MEASURED 2026-12-19, headless Chrome on a loaded 16-CPU box: 1.5-2.4 s, which PINGS_LOST
// ended for good in 3 of 6 cold loads
export const FIRST_DRAW_MS = 10000;
export const STARTS = 3;           // workers one tile may start; each after the first needs a new HELLO
export const QUEUED_BYTES = 96 << 20;   // sent to a worker and not taken yet; past this it is ended as one that hangs

export const KIT_PIECE = 128 << 10;   // canvaskit.wasm.gz comes in pieces this size (live.py CANVASKIT_PIECE)
export const KIT_RAMP_MS = 500;    // the first lane alone this long, unless a piece comes sooner: the page's stream is answered in it
export const KIT_LANES = 4;           // fetched this many at once: a browser opens at most 6 connections to one server; the
                                      // page's stream holds one, and one stays free for its calls and input

/** CanvasKit bytes that are not the pinned ones: never run, and never asked for again on this page */
export class PinError extends Error {}

/** bytes, when their SHA-256 is name's pin; else a PinError that says so */
export function pinned(name, bytes, pins = CANVASKIT_SHA256) {
  const got = sha256Hex(bytes);
  if (got !== pins[name]) {
    throw new PinError(`${name} is not the pinned CanvasKit (sha256 ${got.slice(0, 12)}…, pinned ${String(pins[name]).slice(0, 12)}…): it is not run`);
  }
  return bytes;
}

/** CanvasKit did not come over this link: every try of a piece broke, or the deadline passed (final: the tile keeps to
 * pictures until the page is loaded again) */
export class KitLinkError extends Error {
  constructor(message, final = false) { super(message); this.final = final; }
}
/** the server serves no pieces (404 for piece 0, or no X-Frostline-Kit-Gz): only then is the whole file asked for */
export class NoPieces extends Error {}

export const KIT_TRIES = 4;          // a piece whose connection broke (a reset, a fetch or a body that failed) is asked for
export const KIT_AGAIN_MS = 500;     // this many times in all, the next try after KIT_AGAIN_MS times the tries so far
// CanvasKit not in by this long after the page first asked for it: the tile keeps to pictures and says why, instead of
// waiting on. MEASURED 12-19 at 270 ms / 20 % each way: the transfer took 61-76 s on a cold visit, its longest piece 41 s;
// this is more than twice the slowest, and a link it cuts short is one on which the scene could not be used anyway
export const KIT_DEADLINE_MS = 180000;
export const KIT_SLOW = 'the drawn scene could not load over this link: pictures only';

/** what the tile says when CanvasKit did not load: in plain words when it was the link */
export const kitFailed = e => (e instanceof KitLinkError && !e.final ? `${KIT_SLOW} (${e.message})` : e.message);

let kit = null, kitBegan = null;
// CanvasKit compiled once per page (off its thread), for every tile's worker, from bytes checked against the pins on every
// path. Rejects when this server has none, with a PinError when what came is not the pinned CanvasKit, and with a
// KitLinkError when the link did not carry it: a final one once KIT_DEADLINE_MS from the page's first ask has passed.
export function loadCanvasKit(base = KIT, pins = CANVASKIT_SHA256, { fetchFn = fetch, deadline = KIT_DEADLINE_MS } = {}) {   // all but base: tests only
  if (!kit) {
    if (kitBegan === null) kitBegan = performance.now();
    const until = new AbortController(), timer = setTimeout(() => until.abort(), Math.max(0, kitBegan + deadline - performance.now()));
    const late = () => new KitLinkError(`${KIT_SLOW} (CanvasKit not in after ${Math.round(deadline / 1000)} s)`, true);
    kit = (async () => {
      // canvaskit.js into this page's cache now: a worker's importScripts blocks it, and on a slow link a worker that waits
      // seconds for it answers no ping, so its watchdog would end it as one that hangs
      const script = fetchFn(kitDir(base, 'canvaskit.js', pins) + 'canvaskit.js', { signal: until.signal })
        .then(r => { if (!r.ok) throw new Error('this server has no CanvasKit'); return r.arrayBuffer(); })
        .then(b => pinned('canvaskit.js', b, pins));
      script.catch(() => {});
      const pieces = async () => new Response(await kitPieces(base, fetchFn, pins['canvaskit.wasm'], until.signal)).arrayBuffer();
      let wasm, fromPieces = false;
      try {
        wasm = await pieces(); fromPieces = true;
      } catch (e) {
        if (until.signal.aborted) throw late();
        if (!(e instanceof NoPieces)) throw e;   // a link that broke is not mended by one connection for the whole file
        const r = await fetchFn(kitDir(base, 'canvaskit.wasm', pins) + 'canvaskit.wasm', { signal: until.signal });
        if (!r.ok) throw new Error('this server has no CanvasKit');
        wasm = await r.arrayBuffer();
      }
      try {
        pinned('canvaskit.wasm', wasm, pins);
      } catch (e) {
        // pieces that joined but are not the pin: the browser's cache may hold every piece of another file under these URLs,
        // which say they never change, so a page that asked through it again would fail the same way on every visit. Ask
        // the server once for every piece (cache: 'reload'), which also replaces what the cache held; still not the pin is
        // refused, and the next call asks the server too
        if (!(e instanceof PinError) || !fromPieces) throw e;
        markReload();
        wasm = await pieces();
        try { pinned('canvaskit.wasm', wasm, pins); } catch (again) { markReload(); throw again; }
      }
      const [module] = await Promise.all([WebAssembly.compile(wasm), script]);
      return module;
    })().catch(e => { throw until.signal.aborted && !(e instanceof PinError) ? late() : e; })
      .finally(() => clearTimeout(timer));
    kit.catch(e => { if (!(e instanceof PinError) && !e.final) kit = null; });   // a later try resumes, unless it is final
  }
  return kit;
}

// the pieces of the last kitPieces that did not finish because the link broke, for the next to resume from: { pin, tag,
// size, pieces }. Dropped when the pieces were of another pin, another ETag or size, short, or did not join to the pin.
let held = null;
// a load failed because the pieces were of two files (another ETag or size under one pin): the browser's cache may hold
// pieces of a file the server no longer serves, which it would give again on every try. The next call asks for every piece
// from the server (cache: 'reload'), and that answer replaces what the cache held.
let reload = false;
/** the next kitPieces asks the server for every piece, not the browser's cache */
export function markReload() { reload = true; }
export const KIT_MAX_GZ = 64 << 20;   // the most the pieces may claim to be in all (live.py CANVASKIT_MAX)

// canvaskit.wasm.gz in KIT_PIECE pieces on KIT_LANES connections at once, each lane taking the next piece when its last is in:
// one connection on a lossy link carries little (270 ms losing 5 %: ~25 KB/s), and a slow lane holds back one piece, not a
// fifth of the file. Piece n is base + <the wasm's pin, 12 hex>/<n>.gz, a URL of its own that the server says never changes:
// the browser keeps each piece for the next visit (ranges of one URL asked for at once over a slow link are not kept), and a
// new pin is new URLs. Once no piece is left to ask for, a free lane asks again for the piece out longest, and the first answer
// wins: a piece whose lane lost a run of packets would otherwise hold up the whole file. That second ask goes around the
// browser's cache (no-store): Chrome holds a second request for a URL whose answer it is still writing to its cache until the
// first is done, so an ordinary second ask only ever came with the first (MEASURED 12-19 at 270 ms / 20 %, 12 of 12 asks
// again). The first ask is left to finish when the second wins, so the piece is kept for the next visit.
// A piece whose connection broke is asked for again, KIT_TRIES times in all; the pieces that came are kept for the next call
// (held) when the link fails it, so a try after it resumes. What says the server's file is not the one asked for (another
// ETag or size, a short piece, a status but 200) fails at once; NoPieces says the server has none. until: a signal that ends
// every ask and rejects. The pieces, in order, are inflated as they are joined.
export async function kitPieces(base, fetchFn = fetch, pin = CANVASKIT_SHA256['canvaskit.wasm'], until = null) {
  const url = i => `${kitDir(base, 'canvaskit.wasm', { 'canvaskit.wasm': pin })}${i}.gz`;
  const pieces = [], out = new Map();   // out: piece -> { at, aborts } for the pieces asked for and not in yet
  const all = new Set();   // every ask's AbortController, until it ends: a failure ends them all
  let size = Infinity, known = false, next = 0, tag = null, failed = null, whole = false, done, stopped, resumed = false;
  if (held && held.pin === pin) { ({ tag, size } = held); known = resumed = true; held.pieces.forEach((b, i) => { pieces[i] = b; }); }
  held = null;
  const fresh = reload;   // every first ask from the server, not from the browser's cache
  const joined = new Promise(f => { done = f; });   // every piece is in, while a first ask that lost may still be finishing
  const ended = new Promise(f => { stopped = f; });   // the load failed
  const changed = m => Object.assign(new Error(m), { drop: true });   // the server's file is not the one the pieces are of
  const fail = e => { if (!failed) { failed = e; for (const a of all) a.abort(); stopped(); } };
  const rest = ms => new Promise(f => { const t = setTimeout(f, ms); ended.then(() => { clearTimeout(t); f(); }); });
  const take = async (i, again) => {
    for (;;) {
      const stop = new AbortController();
      const o = out.get(i) || { at: performance.now(), aborts: [], broke: 0 };   // broke: its asks the link broke, both lanes'
      if (again) { o.aborts.push(stop); o.again = true; }   // only a second ask is ended when the other wins
      out.set(i, o); all.add(stop);
      let broke = null;
      try { await ask(i, i * KIT_PIECE, stop, again, o); } catch (e) { if (!e.link) throw e; broke = e; } finally { all.delete(stop); }
      if (!broke || pieces[i] || failed) return;
      if (++o.broke >= KIT_TRIES) throw new KitLinkError(`a CanvasKit piece did not come in ${KIT_TRIES} tries: ${broke.message}`);
      await rest(KIT_AGAIN_MS * o.broke);
      if (pieces[i] || failed) return;
    }
  };
  const link = e => Object.assign(new Error(String(e && e.message || e)), { link: true });   // the connection, not the server
  const ask = async (i, from, stop, again, o) => {
    let r;
    try {
      r = await fetchFn(url(i), again ? { signal: stop.signal, cache: 'no-store' } : fresh ? { signal: stop.signal, cache: 'reload' } : { signal: stop.signal });
    } catch (e) { if (pieces[i] || stop.signal.aborted) return; throw link(e); }   // the other ask won, or this one was ended
    if (r.status === 404 && i > 0) {   // past a small file's end: no other piece of it may say it goes on
      if (known && from < size) throw changed('a CanvasKit piece is missing');
      size = Math.min(size, from); out.delete(i); return;
    }
    const total = Number(r.headers.get('X-Frostline-Kit-Gz'));
    if (i === 0 && (r.status === 404 || (r.status === 200 && !r.headers.has('X-Frostline-Kit-Gz')))) throw new NoPieces('no CanvasKit pieces here');
    if (r.status !== 200) throw new Error(`a CanvasKit piece came with status ${r.status}`);
    if (!Number.isSafeInteger(total) || total <= from) throw changed('no CanvasKit pieces here');
    if (total > KIT_MAX_GZ) throw changed(`CanvasKit pieces said ${total} bytes in all, more than ${KIT_MAX_GZ}`);
    if (resumed && (r.headers.get('ETag') !== tag || total !== size)) {   // the server's file is another: none of the kept pieces
      pieces.length = 0; tag = null; size = Infinity; known = false; next = 0;
    }
    resumed = false;
    if (tag === null) tag = r.headers.get('ETag'); else if (r.headers.get('ETag') !== tag) throw changed('CanvasKit changed');
    if (total > size || (known && total !== size)) throw changed('CanvasKit changed');
    size = total; known = true;
    let body;
    try { body = new Uint8Array(await r.arrayBuffer()); } catch (e) { if (pieces[i] || stop.signal.aborted) return; throw link(e); }
    if (body.length !== Math.min(KIT_PIECE, size - from)) throw changed('a short CanvasKit piece');
    if (pieces[i]) return;
    pieces[i] = body; out.delete(i);
    for (const a of o.aborts) if (a !== stop) a.abort();
    if (pieces.filter(Boolean).length * KIT_PIECE >= size) { whole = true; done(); } else widen();   // a piece came: every lane
  };
  const lane = async () => {
    while (!failed && !whole) {
      if (next * KIT_PIECE < size) { const i = next++; if (!pieces[i]) await take(i, false); continue; }
      let oldest = null;   // nothing new to ask for: the piece out longest, if no lane asked for it twice yet
      for (const [i, o] of out) if (!o.again && (oldest === null || o.at < out.get(oldest).at)) oldest = i;
      if (oldest === null) return;
      await take(oldest, true);
    }
  };
  if (until) {
    if (until.aborted) fail(new KitLinkError('CanvasKit did not come in time'));
    else until.addEventListener('abort', () => fail(new KitLinkError('CanvasKit did not come in time')), { once: true });
  }
  // one lane first, and the rest after KIT_RAMP_MS or once a piece came: the page's stream is asked for at the same moment on
  // the same link, and four lanes at once held its answer back (270 ms / 5 %: 0.5 s more, a cold visit's first picture later)
  const lanes = [], open = () => lanes.push(lane().catch(fail));
  const widen = () => { clearTimeout(ramp); if (!failed && !whole) while (lanes.length < KIT_LANES) open(); };
  const ramp = setTimeout(widen, KIT_RAMP_MS);
  if (known && pieces.filter(Boolean).length * KIT_PIECE >= size) { whole = true; done(); } else open();
  const settled = (async () => { for (let k = 0; k < lanes.length; k++) await lanes[k]; })();   // lanes grows while they run
  await Promise.race([joined, ended, settled]);
  clearTimeout(ramp);
  if (failed) {
    // the link failed it: the next call resumes from what came. What says the file changed keeps nothing, and has the next
    // call ask the server for every piece; past the deadline there is no next call, so nothing is kept either
    if (!failed.drop && !(failed instanceof NoPieces) && known && !until?.aborted) held = { pin, tag, size, pieces: pieces.slice() };
    if (failed.drop) reload = true;
    throw failed;
  }
  reload = false;
  for (let i = 0; !known || i * KIT_PIECE < size; i++) if (!known || !pieces[i]) throw new Error('a CanvasKit piece is missing');
  return new Blob(pieces).stream().pipeThrough(new DecompressionStream('gzip'));
}

// tile[AS_READER]: tools only (fls1.js decodeMessage opts.asReader), for a recording made before the reader's filter
// rules: those lists play tiled. A symbol, so no tile a page builds from JSON can carry it.
export const AS_READER = Symbol('asReader');
// tile[KIT_PINS]: tests only, CanvasKit pins other than the kit's (loadCanvasKit's pins). A symbol, as AS_READER.
export const KIT_PINS = Symbol('kitPins');

// Asks a worker whether it answers. tick() every PING_MS; answer() when it does. A tick that itself came late (the page
// slept, or its tab was hidden) proves nothing about the worker, and starts the count again. A worker that is starting has
// START_MS, not PINGS_LOST pings, only while it waits on the link: until it says it is up (its script is still coming, on a
// slow link seconds), and from its 'kitting' (it took the kit message: kit(true)) until it says canvaskit.js is in. The page
// posting the kit message is not that moment: records queued before it are CPU work, with PINGS_LOST
// (MEASURED 2026-12-19 on a 270 ms / 20 % link: kit to 'scripted' 14-18 ms, canvaskit.js being in the page's cache).
// From then (first(now)) starting CanvasKit and the
// first draw have FIRST_DRAW_MS, counted from that moment and once per worker: work the page's machine sets the pace of.
// The allowance ends at the worker's first word about a draw (drew()) or FIRST_DRAW_MS after first(), whichever comes
// first, so a stream that never lets the tile draw (no SNAPSHOT, no root) gets no more than FIRST_DRAW_MS (SEC-3489
// FU-1). Every other draw, and every record, has PINGS_LOST like any other: a record that hangs a worker ends it in 2 s,
// or in what is left of FIRST_DRAW_MS while that runs.
export class Watchdog {
  constructor() { this.asked = 0; this.last = null; this.up = false; this.starting = false; this.since = null; this.drawn = false; }
  tick(now) {
    const late = this.last !== null && now - this.last > 3 * PING_MS;
    this.last = now;
    if (late) this.asked = 0;
    const most = !this.up || this.starting ? START_MS / PING_MS : this.drawing(now) ? FIRST_DRAW_MS / PING_MS : PINGS_LOST;
    return ++this.asked > most;   // true: it hangs
  }
  answer() { this.asked = 0; this.up = true; }
  // once the first draw's deadline is set nothing gives START_MS back. Every real draw comes after it; a 'state' before the
  // kit (a stream can make the tile post one) leaves canvaskit.js its START_MS
  kit(starting) { this.asked = 0; this.starting = starting && this.since === null; }
  // canvaskit.js is in: CanvasKit's start and the first draw are next. The deadline is set once: a later kit() or first()
  // never moves it, and none comes back after drew()
  first(now) { this.asked = 0; this.starting = false; if (this.since === null && !this.drawn) this.since = now; }
  drawing(now) { return !this.drawn && this.since !== null && now - this.since < FIRST_DRAW_MS; }
  drew() { this.asked = 0; this.drawn = true; }
}

// what the worker says of the list under the finger (shown.js, scroll.js), for the page's lead.js
const LISTS = new Set(['scroller', 'scrolled', 'renamed', 'reach', 'rows']);

export function sceneRenderer(device, tile = {}) {
  let screen = null, picture = null, canvas = null, badge = null, seen = null;
  let worker = null, dog = null, beat = 0, retry = 0, starts = 0, hung = 0, queued = 0, frameOut = false, frameNext = null, nextMedia = null;
  let size = null, mounted = false, latest = null, latestMedia, showing = false, painted = 0;   // latestMedia: its render time
  const asked = [];   // who waits for told()
  let stats = { mode: 'frames', drawn: 0, cut: 0, missing: 0 }, lost = 0;   // lost: this worker's losses the page was told of
  let dead = false;   // no worker here, or the last one hung: the scene is ignored until a new HELLO starts another

  // ---- pictures ----
  const paint = async () => {   // the newest picture, one at a time, decoded off the page's thread
    if (showing || !latest || !picture) return;
    showing = true;
    const body = latest;
    let bm = null;
    try { bm = await createImageBitmap(new Blob([body])); } catch { /* not a picture */ }
    showing = false;
    if (!picture) { if (bm) bm.close(); return; }
    if (bm) {
      picture.width = bm.width; picture.height = bm.height;
      picture.getContext('bitmaprenderer').transferFromImageBitmap(bm);
      painted++;
      if (stats.mode !== 'scene' && canvas) canvas.style.visibility = 'hidden';   // only now: never a blank between the two
    }
    if (latest !== body) paint();
  };
  const label = () => {
    if (badge) badge.textContent = stats.mode === 'scene'
      ? `drawn ${Math.round(stats.drawn * 100)}% · tiled ${Math.round((stats.cut + stats.missing) * 100)}%` : 'frames';
  };
  const mode = next => {
    const was = stats.mode;
    stats = next;
    if (next.mode === 'scene') { if (canvas) canvas.style.visibility = 'visible'; }
    else if (was === 'scene') { if (tile.ownPictures) { if (canvas) canvas.style.visibility = 'hidden'; } else paint(); }
    label();
    if (next.lost > lost) { lost = next.lost; if (typeof tile.lost === 'function') tile.lost(); }
    if (was !== next.mode && typeof tile.changed === 'function') tile.changed();
  };

  // ---- the worker ----
  const box = () => {
    const r = screen.getBoundingClientRect(), ratio = Math.min(window.devicePixelRatio || 1, MAX_SCALE);
    // a screen the page lays on its side (a phone that folds, opened) is measured as it lies: the drawing has its own sides
    const [w, h] = (screen.offsetWidth > screen.offsetHeight) === (r.width > r.height) ? [r.width, r.height] : [r.height, r.width];
    return { w: Math.round(w * ratio), h: Math.round(h * ratio) };
  };
  const post = (m, transfer = []) => { if (worker) worker.postMessage(m, transfer); };

  function start() {
    if (worker || dead || !mounted) return;
    if (typeof Worker !== 'function' || typeof OffscreenCanvas !== 'function' || starts >= STARTS) { dead = true; return; }
    starts++;
    canvas = document.createElement('canvas');
    canvas.style.cssText = 'position:absolute;inset:0;display:block;width:100%;height:100%;visibility:hidden';
    if (picture) picture.after(canvas); else screen.append(canvas);
    const w = worker = new Worker(new URL('./worker.js', import.meta.url));
    if (frameNext && typeof frameNext.close === 'function') frameNext.close();   // a bitmap the last worker never took
    dog = new Watchdog(); lost = 0; queued = 0; frameOut = false; frameNext = null;
    w.onmessage = ({ data }) => {
      if (w !== worker) return;
      if (data.t === 'pong' || data.t === 'up') dog.answer();
      else if (data.t === 'kitting') dog.kit(true);
      else if (data.t === 'kit' || data.t === 'scripted') dog.first(performance.now());
      else if (data.t === 'state') { dog.drew(); mode(data.stats); }
      else if (LISTS.has(data.t)) { if (typeof tile.scroll === 'function') tile.scroll(data); }
      else if (data.t === 'grid') { for (const f of asked.splice(0)) f({ grid: data.grid, cols: data.cols }); }
      else if (data.t === 'took') {
        queued -= data.n;
        if (data.frame) { frameOut = false; if (frameNext) { const b = frameNext; frameNext = null; frame(b, nextMedia); } }
      }
    };
    w.onerror = e => { console.error('the scene worker failed: ' + (e.message || 'it did not load')); if (w === worker) end(true); };
    const off = canvas.transferControlToOffscreen();
    post({ t: 'start', canvas: off, jitter: tile.jitter ?? 0.05, asReader: tile[AS_READER] === true }, [off]);
    post({ t: 'size', ...box() });
    const pins = tile[KIT_PINS] || CANVASKIT_SHA256;
    const load = left => loadCanvasKit(tile.canvaskit, pins).then(module => {
      const base = new URL(tile.canvaskit || KIT, location.href).href;
      if (w === worker) { post({ t: 'kit', script: kitDir(base, 'canvaskit.js', pins) + 'canvaskit.js', base: kitDir(base, 'canvaskit.wasm', pins), module }); }
    }, e => {
      if (w !== worker) return;
      // the server may only be busy, or the link broke (the next try resumes from the pieces that came); CanvasKit that is
      // not the pin stays refused, and so does one past its deadline
      if (left.length && !(e instanceof PinError) && !e.final) { retry = setTimeout(() => load(left.slice(1)), left[0]); return; }
      if (e instanceof PinError) console.error(e.message);
      dead = true; end(false); stats.mode = 'none';
      if (badge) {   // said where a person sees it, over the pictures: the corner the counter uses is cut by the phone's frame
        badge.textContent = kitFailed(e);
        badge.dataset.kit = 'failed';
        Object.assign(badge.style, { right: 'auto', left: '50%', bottom: '14%', transform: 'translateX(-50%)', maxWidth: '80%', textAlign: 'center', zIndex: '1' });
      }
    });
    load(tile.retries || RETRY_MS);
    beat = setInterval(() => { if (dog.tick(performance.now())) end(true); else post({ t: 'ping' }); }, PING_MS);
    if (latest) frame(latest, latestMedia);
  }

  // ends the worker, whatever it is doing; the pictures go on
  function end(hang) {
    if (!worker) return;
    worker.terminate(); worker = null;
    clearInterval(beat); clearTimeout(retry);
    const old = canvas; canvas = null;
    if (hang) {
      hung++; dead = true;
      console.error(`the scene of ${device} stopped answering: its tile shows pictures`);
    }
    mode({ ...stats, mode: 'frames' });
    const gone = () => { if (old) old.remove(); };   // it holds its last drawing until the picture under it is the latest
    const at = painted;
    const wait = n => (painted > at || n === 0 || !latest ? gone() : setTimeout(() => wait(n - 1), 20));
    wait(50);
  }

  // A record for the worker. The body is copied and given away: the page's own buffer holds other records too.
  function send(rec, body) {
    const n = body ? body.length : 0;
    if ((queued += n) > QUEUED_BYTES) { end(true); return; }
    const own = body ? body.slice() : null;
    post({ t: 'rec', rec, body: own }, own ? [own.buffer] : []);
  }
  // the newest only: one at a time. An ImageBitmap is the page's own picture, given away. media: when the device rendered it
  // (live.py's `media`; undefined from an older core): the worker draws its scene at that moment where the picture shows
  function frame(body, media) {
    if (!worker) { if (body instanceof ImageBitmap) body.close(); return; }
    if (frameOut) { if (frameNext instanceof ImageBitmap) frameNext.close(); frameNext = body; nextMedia = media; return; }
    frameOut = true;
    if (body instanceof ImageBitmap) post({ t: 'bitmap', bitmap: body, media }, [body]);
    else send({ source: 'frames', media }, body);
  }

  return {
    kind: 'scene',
    sources: ['scene', 'frames'],
    mount(el) {
      screen = el; mounted = true;
      // tile.ownPictures: the page draws the device's pictures under the tile itself, and gives them by picture(bitmap)
      picture = tile.ownPictures ? null : document.createElement('canvas');
      if (picture) picture.style.cssText = 'display:block;width:100%;height:100%';
      badge = document.createElement('div');
      badge.style.cssText = 'position:absolute;right:6px;bottom:6px;font:11px/1.4 system-ui;padding:1px 6px;border-radius:4px;'
        + 'background:rgba(0,0,0,.55);color:#fff;pointer-events:none';
      if (getComputedStyle(el).position === 'static') el.style.position = 'relative';
      el.append(...(picture ? [picture] : []), badge);
      label();
      seen = new ResizeObserver(() => post({ t: 'size', ...box() }));
      seen.observe(el);
    },
    accept(rec, body) {
      if (!rec || !mounted) return;
      if (rec.source === 'frames') {
        if (!body || !body.length) return;
        latest = body.slice(); latestMedia = rec.media;
        if (stats.mode !== 'scene') paint();
        frame(latest, latestMedia);
      } else if (rec.source === 'scene') {
        if ('scene' in rec) {
          size = { w: +rec.w || 0, h: +rec.h || 0 };
          if (dead && starts < STARTS && typeof OffscreenCanvas === 'function') dead = false;   // a new session, from its start
        }
        if (!dead) { start(); send(rec, body); }
      } else if (rec.source === 'status' && rec.scene === 0) send(rec, null);
    },
    // the page shows its own pictures under the tile (tile.ownPictures): the worker cuts from this bitmap, newest only; media:
    // when the device rendered it, if the page knows (the edge says it with the frame)
    picture(bm, media) {
      if (!mounted || !bm) { if (bm) bm.close(); return; }
      if (dead && !worker) { bm.close(); return; }
      frame(bm, media);
    },
    size() { return size && size.w > 0 && size.h > 0 ? { w: size.w, h: size.h } : null; },
    // Local scroll (scroll.js): a finger came down at (x, y), in the device's points. tile.scroll hears {t: 'scroller', id, y,
    // rect} (id 0: nothing scrolls there), then {t: 'scrolled', id, y} each time the device moves that layer.
    pick(x, y) { if (stats.mode === 'scene') post({ t: 'pick', x, y }); else if (typeof tile.scroll === 'function') tile.scroll({ t: 'scroller', id: 0 }); },
    // the page draws that layer this far ahead of the device, in points; settle: as the device has it
    scrollBy(id, dx, dy) { post({ t: 'shift', id, dx, dy }); },
    settle(id) { post({ t: 'shift', id, dx: 0, dy: 0 }); },
    // what lead.js says to the drawing: {t: 'pick', x, y} and {t: 'shift', id, dx, dy, from, way}
    lead(m) { post(m); },
    // what of the screen is not drawn, or not just so: cells of 4 pixels, `cols` a row (0 drawn, 1 cut from the picture, 2 missing, 3 from
    // before the feed started over, 4 drawn if not to the pixel). null: nothing is drawn
    told() { return worker && stats.mode === 'scene' ? new Promise(f => { asked.push(f); post({ t: 'grid' }); }) : Promise.resolve(null); },
    stats() { return { ...stats, pictures: painted, worker: !!worker, hung, queued }; },
    unmount() {
      mounted = false;
      end(false);
      if (seen) seen.disconnect();
      for (const e of [picture, badge]) if (e) e.remove();
      for (const c of screen ? screen.querySelectorAll(':scope > canvas') : []) c.remove();
      picture = badge = screen = latest = null;
    },
  };
}
