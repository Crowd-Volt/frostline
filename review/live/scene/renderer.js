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

let kit = null;
// CanvasKit compiled once per page (off its thread), for every tile's worker, from bytes checked against the pins on every
// path. Rejects when this server has none, and with a PinError when what came is not the pinned CanvasKit.
export function loadCanvasKit(base = KIT, pins = CANVASKIT_SHA256) {   // pins: tests only
  if (!kit) {
    kit = (async () => {
      // canvaskit.js into this page's cache now: a worker's importScripts blocks it, and on a slow link a worker that waits
      // seconds for it answers no ping, so its watchdog would end it as one that hangs
      const script = fetch(kitDir(base, 'canvaskit.js', pins) + 'canvaskit.js').then(r => { if (!r.ok) throw new Error('this server has no CanvasKit'); return r.arrayBuffer(); })
        .then(b => pinned('canvaskit.js', b, pins));
      script.catch(() => {});
      const packed = await kitPieces(base, fetch, pins['canvaskit.wasm']).catch(() => null);
      let wasm = packed && await new Response(packed).arrayBuffer().catch(() => null);
      if (!wasm) {   // a server without pieces, or pieces that did not inflate: the whole file, on one connection
        const r = await fetch(kitDir(base, 'canvaskit.wasm', pins) + 'canvaskit.wasm');
        if (!r.ok) throw new Error('this server has no CanvasKit');
        wasm = await r.arrayBuffer();
      }
      pinned('canvaskit.wasm', wasm, pins);
      const [module] = await Promise.all([WebAssembly.compile(wasm), script]);
      return module;
    })();
    kit.catch(e => { if (!(e instanceof PinError)) kit = null; });   // a later tile tries again, unless it was not the pin
  }
  return kit;
}

// canvaskit.wasm.gz in KIT_PIECE pieces on KIT_LANES connections at once, each lane taking the next piece when its last is in:
// one connection on a lossy link carries little (270 ms losing 5 %: ~25 KB/s), and a slow lane holds back one piece, not a
// fifth of the file. Piece n is base + <the wasm's pin, 12 hex>/<n>.gz, a URL of its own that the server says never changes:
// the browser keeps each piece for the next visit (ranges of one URL asked for at once over a slow link are not kept), and a
// new pin is new URLs. Once no piece is left to ask for, a free lane asks again for the piece out longest, and the first answer
// wins: a piece whose lane lost a run of packets would otherwise hold up the whole file. The pieces, in order, are inflated as
// they are joined. Anything unexpected rejects: the caller then fetches the whole file.
export async function kitPieces(base, fetchFn = fetch, pin = CANVASKIT_SHA256['canvaskit.wasm']) {
  const url = i => `${kitDir(base, 'canvaskit.wasm', { 'canvaskit.wasm': pin })}${i}.gz`;
  const pieces = [], out = new Map();   // out: piece -> { at, aborts } for the pieces asked for and not in yet
  let size = Infinity, known = false, next = 0, tag = null, failed = null;
  const take = async (i, again) => {
    const from = i * KIT_PIECE, stop = new AbortController();
    const o = out.get(i) || { at: performance.now(), aborts: [] };
    o.aborts.push(stop); out.set(i, o);
    if (again) o.again = true;
    let r;
    try {
      r = await fetchFn(url(i), { signal: stop.signal });
    } catch (e) { if (pieces[i]) return; throw e; }   // the other ask for it won, and this one was let go
    if (r.status === 404 && i > 0) {   // past a small file's end: no other piece of it may say it goes on
      if (known && from < size) throw new Error('a CanvasKit piece is missing');
      size = Math.min(size, from); out.delete(i); return;
    }
    const total = Number(r.headers.get('X-Frostline-Kit-Gz'));
    if (r.status !== 200 || !Number.isSafeInteger(total) || total <= from) throw new Error('no CanvasKit pieces here');
    if (tag === null) tag = r.headers.get('ETag'); else if (r.headers.get('ETag') !== tag) throw new Error('CanvasKit changed');
    if (total > size || (known && total !== size)) throw new Error('CanvasKit changed');
    size = total; known = true;
    let body;
    try { body = new Uint8Array(await r.arrayBuffer()); } catch (e) { if (pieces[i]) return; throw e; }
    if (body.length !== Math.min(KIT_PIECE, size - from)) throw new Error('a short CanvasKit piece');
    if (pieces[i]) return;
    pieces[i] = body; out.delete(i);
    for (const a of o.aborts) if (a !== stop) a.abort();
    widen();   // a piece came: every lane
  };
  const lane = async () => {
    while (!failed) {
      if (next * KIT_PIECE < size) { await take(next++, false); continue; }
      let oldest = null;   // nothing new to ask for: the piece out longest, if no lane asked for it twice yet
      for (const [i, o] of out) if (!o.again && (oldest === null || o.at < out.get(oldest).at)) oldest = i;
      if (oldest === null) return;
      await take(oldest, true);
    }
  };
  // one lane first, and the rest after KIT_RAMP_MS or once a piece came: the page's stream is asked for at the same moment on
  // the same link, and four lanes at once held its answer back (270 ms / 5 %: 0.5 s more, a cold visit's first picture later)
  const lanes = [], open = () => lanes.push(lane().catch(e => { failed = failed || e; }));
  const widen = () => { clearTimeout(ramp); while (lanes.length < KIT_LANES) open(); };
  const ramp = setTimeout(widen, KIT_RAMP_MS);
  open();
  for (let k = 0; k < lanes.length; k++) await lanes[k];   // lanes grows while the ones in it run
  clearTimeout(ramp);
  if (failed) { for (const o of out.values()) for (const a of o.aborts) a.abort(); throw failed; }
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

export function sceneRenderer(device, tile = {}) {
  let screen = null, picture = null, canvas = null, badge = null, seen = null;
  let worker = null, dog = null, beat = 0, retry = 0, starts = 0, hung = 0, queued = 0, frameOut = false, frameNext = null, nextMedia = null;
  let size = null, mounted = false, latest = null, latestMedia, showing = false, painted = 0;   // latestMedia: its render time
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
  };

  // ---- the worker ----
  const box = () => {
    const r = screen.getBoundingClientRect(), ratio = Math.min(window.devicePixelRatio || 1, MAX_SCALE);
    return { w: Math.round(r.width * ratio), h: Math.round(r.height * ratio) };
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
      else if (data.t === 'scroller' || data.t === 'scrolled') { if (typeof tile.scroll === 'function') tile.scroll(data); }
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
      // the server may only be busy; CanvasKit that is not the pin stays refused
      if (left.length && !(e instanceof PinError)) { retry = setTimeout(() => load(left.slice(1)), left[0]); return; }
      if (e instanceof PinError) console.error(e.message);
      dead = true; end(false); stats.mode = 'none';
      if (badge) badge.textContent = e.message;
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
