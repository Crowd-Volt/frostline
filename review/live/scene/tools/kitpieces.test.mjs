// node --test review/live/scene/tools/kitpieces.test.mjs: CanvasKit's wasm in gzipped pieces over several lanes (renderer.js kitPieces)
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { gzipSync } from 'node:zlib';
import { createHash } from 'node:crypto';
import { kitPieces, pinned, PinError, KIT_PIECE, KIT_LANES, KIT_RAMP_MS } from '../renderer.js';
import { sha256Hex } from '../sha256.js';

let seed = 7;
const wasm = Uint8Array.from({ length: 3 * KIT_PIECE + 12345 }, () => {   // noise: gzip keeps it 3+ pieces long
  seed ^= seed << 13; seed ^= seed >>> 17; seed ^= seed << 5; return seed & 255;
});

const PIN = 'abcdef012345' + '6'.repeat(52);

// a server for canvaskit.wasm.gz as live.py serves it: piece n at /canvaskit/<pin12>/<n>.gz, 200, its total in a header; 404
// for another pin or past the end. The k-th answer can be late, short, of another file (tag or total), or not a 200.
function server(packed, { pin = PIN, tag = '"t"', late = () => 0, short = -1, tagAt = -1, totalAt = -1, statusAt = -1, lostAt = -1 } = {}) {
  const asked = [], urls = [];
  let n = 0;
  const fetchFn = async (url, init) => {
    urls.push(url);
    const m = /^\/canvaskit\/([0-9a-f]{12})\/(0|[1-9][0-9]*)\.gz$/.exec(url);
    assert.ok(m, url);
    assert.equal(init.headers, undefined, 'a piece is asked for by its URL alone');
    const i = Number(m[2]), a = i * KIT_PIECE;
    asked.push(a);
    const k = n++;
    await new Promise((f, no) => {
      const t = setTimeout(f, late(a, k));
      init.signal?.addEventListener('abort', () => { clearTimeout(t); no(new DOMException('aborted', 'AbortError')); });
    });
    if (m[1] !== pin.slice(0, 12) || a >= packed.length || i === lostAt) return new Response('no', { status: 404 });
    const end = Math.min(a + KIT_PIECE, packed.length);
    const body = packed.slice(a, k === short ? end - 1 : end);
    return new Response(body, { status: k === statusAt ? 206 : 200, headers: {
      'X-Frostline-Kit-Gz': String(k === totalAt ? packed.length + KIT_PIECE : packed.length), ETag: k === tagAt ? '"other"' : tag } });
  };
  return { fetchFn, asked, urls };
}

const bytes = async (stream) => new Uint8Array(await new Response(stream).arrayBuffer());

test('the pieces, however late each comes, join and inflate to the wasm; each is a URL of the pin and its number', async () => {
  const packed = gzipSync(wasm, { level: 9 });
  const s = server(packed, { late: (a) => (a / KIT_PIECE) % 2 ? 30 : 0 });   // every other piece comes late
  assert.deepEqual(await bytes(await kitPieces('/canvaskit/', s.fetchFn, PIN)), wasm);
  const times = s.asked.reduce((m, a) => m.set(a, (m.get(a) || 0) + 1), new Map());
  assert.ok([...times.values()].every((t) => t <= 2), 'a piece was asked for more than twice');
  assert.ok(s.urls.includes('/canvaskit/abcdef012345/0.gz') && s.urls.includes('/canvaskit/abcdef012345/3.gz'), s.urls.join(' '));
});

test('a piece stuck on its lane is asked for again, and the first answer wins', async () => {
  const packed = gzipSync(wasm, { level: 9 });
  const s = server(packed, { late: (a, k) => (a === KIT_PIECE && k < KIT_LANES ? 10000 : 5) });   // piece 1's first ask stalls
  const t0 = Date.now();
  assert.deepEqual(await bytes(await kitPieces('/canvaskit/', s.fetchFn, PIN)), wasm);
  assert.ok(Date.now() - t0 < 2000, `it waited ${Date.now() - t0} ms for the stuck lane`);
  assert.equal(s.asked.filter((a) => a === KIT_PIECE).length, 2);
});

test('a file of fewer pieces than lanes ends the lanes past it, however soon their 404s come', async () => {
  const small = gzipSync(wasm.subarray(0, 1000));
  const s = server(small, { late: (a) => (a ? 0 : 30) });   // the pieces past the end answer before the one there is
  assert.deepEqual(await bytes(await kitPieces('/canvaskit/', s.fetchFn, PIN)), wasm.subarray(0, 1000));
});

test('another pin, a short piece, a missing piece or a file that changes midway rejects, and the page fetches whole', async () => {
  const packed = gzipSync(wasm, { level: 9 });
  const none = async () => new Response('no', { status: 404 });
  await assert.rejects(kitPieces('/canvaskit/', none, PIN));
  await assert.rejects(kitPieces('/canvaskit/', server(packed, { pin: 'f'.repeat(64) }).fetchFn, PIN));   // the server's pin is another
  await assert.rejects(kitPieces('/canvaskit/', server(packed, { short: 2 }).fetchFn, PIN), /short/);
  await assert.rejects(kitPieces('/canvaskit/', server(packed, { tagAt: 3 }).fetchFn, PIN), /changed/);
  await assert.rejects(kitPieces('/canvaskit/', server(packed, { totalAt: 2 }).fetchFn, PIN), /changed/);
  await assert.rejects(kitPieces('/canvaskit/', server(packed, { lostAt: 1 }).fetchFn, PIN), /missing|changed/);
});

test('a piece that is not a 200, or says no size, rejects', async () => {
  const packed = gzipSync(wasm, { level: 9 });
  await assert.rejects(kitPieces('/canvaskit/', server(packed, { statusAt: 2 }).fetchFn, PIN), /status 206/);
  const nosize = async (url) => new Response(packed.slice(0, KIT_PIECE), { status: 200, headers: { ETag: '"t"' } });
  await assert.rejects(kitPieces('/canvaskit/', nosize, PIN), /no CanvasKit pieces/);
});

test('the page takes CanvasKit only when its bytes are the pinned ones (SEC-3357 F3)', () => {
  const pins = { 'canvaskit.wasm': createHash('sha256').update(wasm).digest('hex') };
  assert.equal(pinned('canvaskit.wasm', wasm, pins), wasm);
  const other = wasm.slice(); other[1000] ^= 1;
  assert.throws(() => pinned('canvaskit.wasm', other, pins), (e) => e instanceof PinError && /not the pinned CanvasKit/.test(e.message));
  assert.throws(() => pinned('canvaskit.js', wasm, pins), PinError);   // no pin for it: never run
});

test('sha256 is SHA-256', () => {
  assert.equal(sha256Hex(new TextEncoder().encode('abc')), 'ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad');
  assert.equal(sha256Hex(new Uint8Array(0)), 'e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855');
  for (const n of [55, 56, 63, 64, 65, 119, 120, 1000, KIT_PIECE + 3]) {
    const b = wasm.subarray(0, n);
    assert.equal(sha256Hex(b), createHash('sha256').update(b).digest('hex'), String(n));
  }
});

test('lanes leave the page two of its six connections', () => {
  assert.ok(KIT_LANES <= 4, `${KIT_LANES} lanes`);
});

// loadCanvasKit on a page whose server sends CanvasKit that is not the pin: a fresh copy of the module for each, since the
// page keeps its answer
async function pageWith(serve, pins) {
  const asked = [];
  const fetch0 = globalThis.fetch;
  globalThis.fetch = async (url, init = {}) => { asked.push(String(url)); return serve(String(url), init); };
  try {
    const { loadCanvasKit, PinError: Pin } = await import(`../renderer.js?page=${Math.random()}`);
    const got = await loadCanvasKit('/canvaskit/', pins).then(() => null, (e) => e);
    const again = await loadCanvasKit('/canvaskit/', pins).then(() => null, (e) => e);
    return { got, again, asked, Pin };
  } finally {
    globalThis.fetch = fetch0;
  }
}

test('CanvasKit that is not the pin is never compiled, on the pieces and on the whole file, and is not asked for again', async () => {
  const js = new TextEncoder().encode('var CanvasKitInit;');
  const hex = (b) => createHash('sha256').update(b).digest('hex');
  const packed = gzipSync(wasm, { level: 9 });
  const pieces = server(packed, { pin: hex('another') });   // the server's pieces are of the pin the page asks for
  const whole = (url) => new Response(url.endsWith('.gz') ? 'no' : url.endsWith('.js') ? js : wasm, { status: url.endsWith('.gz') ? 404 : 200 });
  const inPieces = (url, init) => (url.endsWith('.gz') ? pieces.fetchFn(url, init) : new Response(url.endsWith('.js') ? js : 'never'));
  for (const [how, serve, pins, bad] of [
    ['whole file, its wasm', whole, { 'canvaskit.js': hex(js), 'canvaskit.wasm': hex('another') }, 'canvaskit.wasm'],
    ['pieces, their wasm', inPieces, { 'canvaskit.js': hex(js), 'canvaskit.wasm': hex('another') }, 'canvaskit.wasm'],
    ['whole file, its js', whole, { 'canvaskit.js': hex('another'), 'canvaskit.wasm': hex(wasm) }, 'canvaskit.js'],
  ]) {
    const { got, again, asked, Pin } = await pageWith(serve, pins);
    assert.ok(got instanceof Pin, `${how}: ${got}`);
    assert.match(got.message, new RegExp(`^${bad.replace('.', '\\.')} is not the pinned CanvasKit`), how);
    assert.equal(again, got, `${how}: asked again`);
    assert.equal(asked.filter((u) => u.endsWith('canvaskit.js')).length, 1, how);
    // every URL is under its own file's pin: a new pin is a new URL, so no cached file of the pin before is taken
    assert.ok(asked.includes(`/canvaskit/${pins['canvaskit.js'].slice(0, 12)}/canvaskit.js`), `${how}: ${asked}`);
    assert.ok(asked.every((u) => u.startsWith(`/canvaskit/${pins[u.endsWith('.js') ? 'canvaskit.js' : 'canvaskit.wasm'].slice(0, 12)}/`)), `${how}: ${asked}`);
    if (serve === inPieces) assert.ok(!asked.some((u) => u.endsWith('/canvaskit.wasm')), 'the whole file was asked for too');
    else if (bad === 'canvaskit.wasm') assert.ok(asked.includes(`/canvaskit/${pins['canvaskit.wasm'].slice(0, 12)}/canvaskit.wasm`), `${how}: ${asked}`);
  }
});

test('one lane first; every lane once a piece came or after KIT_RAMP_MS, whichever is sooner', async () => {
  let s2 = 11;
  const big = Uint8Array.from({ length: 12 * KIT_PIECE }, () => { s2 ^= s2 << 13; s2 ^= s2 >>> 17; s2 ^= s2 << 5; return s2 & 255; });
  const packed = gzipSync(big, { level: 9 });
  for (const late of [20, KIT_RAMP_MS + 400]) {   // a piece before the ramp's end, and none in it
    const s = server(packed, { late: () => late });
    let out = 0, came = 0, most = 0;
    const log = [], t0 = Date.now();   // at each ask: how many were out, how many had come, when
    const fetchFn = async (url, init) => {
      log.push([out, came, Date.now() - t0]); most = Math.max(most, ++out);
      try { return await s.fetchFn(url, init); } finally { out--; came++; }
    };
    assert.deepEqual(await bytes(await kitPieces('/canvaskit/', fetchFn, PIN)), big, `late ${late}`);
    assert.deepEqual(log[0].slice(0, 2), [0, 0]);
    assert.equal(most, KIT_LANES, `late ${late}: ${most} out at most`);
    if (late < KIT_RAMP_MS) assert.deepEqual(log[1].slice(0, 2), [0, 1], 'a second lane opened before the first piece came');
    else {
      assert.ok(log[1][2] >= KIT_RAMP_MS - 50 && log[1][1] === 0, `the second lane at ${log[1][2]} ms with ${log[1][1]} come`);
      assert.deepEqual(log.slice(1, KIT_LANES).map((a) => a[0]), [1, 2, 3], 'the rest at once when the ramp ends');
    }
  }
});

test('once kitPieces is done, on the pieces or on a failure, no ramp timer is left and nothing more is asked for (SEC-3406 FU-1)', async () => {
  const packed = gzipSync(wasm, { level: 9 });
  const set = globalThis.setTimeout, clear = globalThis.clearTimeout, ramps = new Set();
  globalThis.setTimeout = (f, ms, ...a) => {
    const id = set(() => { ramps.delete(id); f(...a); }, ms);
    if (ms === KIT_RAMP_MS) ramps.add(id);
    return id;
  };
  globalThis.clearTimeout = (id) => { ramps.delete(id); clear(id); };
  try {
    const cases = [
      ['the pieces', server(packed).fetchFn, (p) => p.then(bytes)],
      ['a 404 at the first piece', async () => new Response('no', { status: 404 }), (p) => assert.rejects(p)],
      ['a short piece', server(packed, { short: 0 }).fetchFn, (p) => assert.rejects(p, /short/)],
    ];
    for (const [name, inner, settle] of cases) {
      let asked = 0;
      await settle(kitPieces('/canvaskit/', (url, init) => { asked++; return inner(url, init); }, PIN));
      assert.equal(ramps.size, 0, `${name}: a ramp timer is still set`);
      const done = asked;
      await new Promise((f) => set(f, KIT_RAMP_MS + 100));
      assert.equal(asked, done, `${name}: ${asked - done} asked for after kitPieces was done`);
    }
  } finally { globalThis.setTimeout = set; globalThis.clearTimeout = clear; }
});

// Chrome holds a second request for a URL whose answer it is still writing to its cache until the first is done: an ask again
// that goes through the cache comes no sooner than the first. This fetch does the same for every ask that is not no-store.
function cacheLocked(inner) {
  const writing = new Map(), log = [];
  const fetchFn = async (url, init) => {
    log.push({ url, cache: init.cache, aborted: false, done: false });
    const me = log[log.length - 1];
    init.signal?.addEventListener('abort', () => { me.aborted = true; });
    if (init.cache !== 'no-store') {
      while (writing.has(url)) await writing.get(url).catch(() => {});
      const p = inner(url, init).then(async (r) => { const b = await r.arrayBuffer(); me.done = true; return new Response(b, r); });
      writing.set(url, p);
      p.finally(() => writing.delete(url)).catch(() => {});
      return p;
    }
    const r = await inner(url, init);
    me.done = true;
    return r;
  };
  return { fetchFn, log };
}

test('a piece stuck on its lane is asked for again around the browser\'s cache; the first ask is left to finish, so the next visit has it', async () => {
  const packed = gzipSync(wasm, { level: 9 });
  const s = server(packed, { late: (a, k) => (a === KIT_PIECE && k < KIT_LANES ? 1500 : 5) });   // piece 1's first ask stalls
  const c = cacheLocked(s.fetchFn);
  const { kitPieces: kp } = await import(`../renderer.js?locked=${Math.random()}`);   // a module no earlier load left asking around the cache
  const t0 = Date.now();
  assert.deepEqual(await bytes(await kp('/canvaskit/', c.fetchFn, PIN)), wasm);
  assert.ok(Date.now() - t0 < 1000, `it waited ${Date.now() - t0} ms for the stuck lane`);
  const one = c.log.filter((x) => x.url.endsWith('/1.gz'));
  assert.deepEqual(one.map((x) => x.cache), [undefined, 'no-store'], 'the ask again goes around the cache, the first does not');
  assert.ok(!one[0].aborted, 'the first ask, which fills the cache, was ended');
  await new Promise((f) => setTimeout(f, 1700));
  assert.ok(one[0].done, 'the first ask did not finish');
  assert.ok(c.log.filter((x) => x.cache !== 'no-store').every((x) => !x.aborted), 'an ask through the cache was ended');
});

test('a failure ends every ask at once, a stuck one too, and rejects without waiting for it', async () => {
  const packed = gzipSync(wasm, { level: 9 });
  const s = server(packed, { late: (a) => (a === 0 ? 60000 : 5), short: 2 });   // piece 0 stuck a minute; the third answer short
  const t0 = Date.now();
  await assert.rejects(kitPieces('/canvaskit/', s.fetchFn, PIN), /short/);
  assert.ok(Date.now() - t0 < 2000, `it waited ${Date.now() - t0} ms for the stuck ask`);
});

// ---- a link that breaks: a reset or a body cut off is asked for again, the pieces that came are kept, and a load that cannot
// finish says so in plain words. Each test takes a fresh copy of the module: the kept pieces are the module's.
const fresh = () => import(`../renderer.js?link=${Math.random()}`);
const reset = () => Object.assign(new TypeError('Failed to fetch'), { cause: 'ERR_CONNECTION_RESET' });
// breaks(i, k): whether the k-th ask (from 0) for piece i is reset before its answer (fetch rejects), or 'body' after it
// (its body fails while it is read)
function breaking(packed, breaks, opts = {}) {
  const s = server(packed, opts), n = new Map();
  const fetchFn = async (url, init) => {
    const m = /\/(\d+)\.gz$/.exec(url);
    const i = m ? Number(m[1]) : -1, k = n.get(i) || 0;
    n.set(i, k + 1);
    const how = m && breaks(i, k);
    if (how === true) { s.urls.push(url); throw reset(); }
    const r = await s.fetchFn(url, init);
    if (how !== 'body') return r;
    return { status: r.status, headers: r.headers, arrayBuffer: async () => { throw reset(); } };
  };
  return { ...s, fetchFn, asks: (i) => n.get(i) || 0 };
}

test('a reset before or during a piece is asked for again, through the cache, and the load finishes', async () => {
  const { kitPieces: kp } = await fresh();
  const packed = gzipSync(wasm, { level: 9 });
  for (const how of [true, 'body']) {
    const s = breaking(packed, (i, k) => (i === 1 && k < 2 ? how : false));
    assert.deepEqual(await bytes(await kp('/canvaskit/', s.fetchFn, PIN)), wasm, String(how));
    assert.ok(s.asks(1) >= 3 && s.asks(1) <= 4, `${how}: piece 1 asked ${s.asks(1)} times`);
  }
});

test('a piece reset KIT_TRIES times fails the load with a KitLinkError the tile shows in plain words', async () => {
  const { kitPieces: kp, KitLinkError: E, KIT_TRIES: T, kitFailed, KIT_SLOW } = await fresh();
  const packed = gzipSync(wasm, { level: 9 });
  const s = breaking(packed, (i) => i === 2);
  const e = await kp('/canvaskit/', s.fetchFn, PIN).then(() => null, (x) => x);
  assert.ok(e instanceof E, String(e));
  assert.equal(s.asks(2), T);
  assert.ok(!e.final, 'a failure of the pieces is tried again by the tile');
  assert.ok(kitFailed(e).startsWith(KIT_SLOW), kitFailed(e));
  assert.match(KIT_SLOW, /could not load over this link/);
});

test('the pieces that came are kept when the link fails the load: the next call asks only for the rest', async () => {
  const { kitPieces: kp } = await fresh();
  const packed = gzipSync(wasm, { level: 9 });
  const n = Math.ceil(packed.length / KIT_PIECE);
  const first = breaking(packed, (i) => i === 2);
  await assert.rejects(kp('/canvaskit/', first.fetchFn, PIN));
  const second = server(packed);
  assert.deepEqual(await bytes(await kp('/canvaskit/', second.fetchFn, PIN)), wasm);
  const asked = second.urls.map((u) => Number(/(\d+)\.gz$/.exec(u)[1])).filter((i) => i < n);
  assert.deepEqual([...new Set(asked)], [2], `asked again for ${asked}`);
  const third = server(packed);   // a load that finished keeps nothing
  assert.deepEqual(await bytes(await kp('/canvaskit/', third.fetchFn, PIN)), wasm);
  assert.ok(third.urls.some((u) => u.endsWith('/0.gz')), 'the pieces of a finished load were kept');
});

test('kept pieces are dropped when the server\'s file is another (ETag or size) or the pin is another', async () => {
  const packed = gzipSync(wasm, { level: 9 });
  const other = wasm.slice(); other.reverse();
  const packed2 = gzipSync(other, { level: 9 });
  for (const [name, then, pin2, want] of [
    ['another ETag', server(packed2, { tag: '"t2"' }), PIN, other],
    ['another pin', server(packed2, { tag: '"t"', pin: 'fedcba987654' + '0'.repeat(52) }), 'fedcba987654' + '0'.repeat(52), other],
  ]) {
    const { kitPieces: kp } = await fresh();
    await assert.rejects(kp('/canvaskit/', breaking(packed, (i) => i === 2).fetchFn, PIN));
    assert.deepEqual(await bytes(await kp('/canvaskit/', then.fetchFn, pin2)), want, name);
    assert.ok(then.urls.some((u) => u.endsWith('/0.gz')) && then.urls.some((u) => u.endsWith('/1.gz')), `${name}: ${then.urls}`);
  }
  // a file that changes under a load drops what came, and the try after asks for every piece
  const { kitPieces: kp } = await fresh();
  await assert.rejects(kp('/canvaskit/', server(packed, { tagAt: 2, late: (a) => a / 1000 }).fetchFn, PIN), /changed/);
  const after = server(packed);
  assert.deepEqual(await bytes(await kp('/canvaskit/', after.fetchFn, PIN)), wasm);
  assert.ok(after.urls.some((u) => u.endsWith('/0.gz')), after.urls.join(' '));
});

test('a link that broke never falls back to the whole file; a server with no pieces does', async () => {
  const js = new TextEncoder().encode('var CanvasKitInit;');
  const hex = (b) => createHash('sha256').update(b).digest('hex');
  const pins = { 'canvaskit.js': hex(js), 'canvaskit.wasm': PIN };
  const packed = gzipSync(wasm, { level: 9 });
  const pieces = breaking(packed, (i) => i === 1);
  const asked = [];
  const { loadCanvasKit, KitLinkError: E } = await fresh();
  const e = await loadCanvasKit('/canvaskit/', pins, { fetchFn: async (url, init) => { asked.push(url); return url.endsWith('.js') ? new Response(js) : pieces.fetchFn(url, init); } })
    .then(() => null, (x) => x);
  assert.ok(e instanceof E, String(e));
  assert.ok(!asked.some((u) => u.endsWith('/canvaskit.wasm')), `the whole file was asked for: ${asked}`);
  // no pieces at all (404 for piece 0, or no X-Frostline-Kit-Gz): the whole file, which here is not the pin
  for (const none of [() => new Response('no', { status: 404 }), () => new Response(packed.slice(0, KIT_PIECE), { status: 200 })]) {
    const got = [];
    const { loadCanvasKit: load, PinError: Pin } = await fresh();
    const r = await load('/canvaskit/', pins, { fetchFn: async (url) => { got.push(url); return url.endsWith('.js') ? new Response(js) : url.endsWith('.gz') ? none() : new Response(wasm.subarray(0, 9)); } })
      .then(() => null, (x) => x);
    assert.ok(r instanceof Pin, String(r));
    assert.ok(got.some((u) => u.endsWith('/canvaskit.wasm')), got.join(' '));
  }
});

test('CanvasKit not in by the deadline: every ask ends, the error is final, says so in plain words, and is not tried again', async () => {
  const js = new TextEncoder().encode('var CanvasKitInit;');
  const pins = { 'canvaskit.js': createHash('sha256').update(js).digest('hex'), 'canvaskit.wasm': PIN };
  const packed = gzipSync(wasm, { level: 9 });
  const s = server(packed, { late: () => 60000 });   // every piece a minute away
  let open = 0, asked = 0;
  const { loadCanvasKit, KitLinkError: E, kitFailed, KIT_SLOW } = await fresh();
  const fetchFn = async (url, init) => {
    asked++; open++;
    try { return url.endsWith('.js') ? new Response(js) : await s.fetchFn(url, init); } finally { open--; }
  };
  const t0 = Date.now();
  const e = await loadCanvasKit('/canvaskit/', pins, { fetchFn, deadline: 400 }).then(() => null, (x) => x);
  assert.ok(e instanceof E && e.final, String(e));
  assert.ok(Date.now() - t0 < 1500, `${Date.now() - t0} ms`);
  assert.ok(kitFailed(e).startsWith(KIT_SLOW), kitFailed(e));
  await new Promise((f) => setTimeout(f, 50));
  assert.equal(open, 0, `${open} asks still out`);
  const n = asked;
  assert.equal(await loadCanvasKit('/canvaskit/', pins, { fetchFn, deadline: 400 }).then(() => null, (x) => x), e, 'tried again');
  assert.equal(asked, n);
});

// ---- a browser cache that holds pieces of a file the server no longer serves under the same pin (another gzip of it)
test('pieces of two files under one pin fail the load once; the next try asks the server for every piece, and recovers', async () => {
  const { kitPieces: kp } = await fresh();
  const old = gzipSync(wasm, { level: 1 }), now = gzipSync(wasm, { level: 9 });   // the ETag says which: another gzip of one pin
  const before = server(old, { tag: '"old"' }), s = server(now, { tag: '"new"' });
  const cache = new Map(), inits = [];
  for (const i of [0, 2]) cache.set(`/canvaskit/abcdef012345/${i}.gz`, i);   // the browser kept two pieces of the old file
  const fetchFn = async (url, init) => {
    inits.push({ url, cache: init.cache });
    if (!init.cache && cache.has(url)) return before.fetchFn(url, init);   // the stale piece, from the browser's cache
    const r = await s.fetchFn(url, init);
    if (init.cache === 'reload') cache.delete(url);   // the server's answer replaces what the cache held
    return r;
  };
  await assert.rejects(kp('/canvaskit/', fetchFn, PIN), /changed/);
  inits.length = 0;
  assert.deepEqual(await bytes(await kp('/canvaskit/', fetchFn, PIN)), wasm, 'the try after did not recover');
  assert.ok(inits.length && inits.every((x) => x.cache === 'reload' || x.cache === 'no-store'), JSON.stringify(inits));
  inits.length = 0;   // a load that finished asks through the cache again
  assert.deepEqual(await bytes(await kp('/canvaskit/', fetchFn, PIN)), wasm);
  assert.ok(inits.every((x) => x.cache === undefined || x.cache === 'no-store'), JSON.stringify(inits));
});

test('the deadline counts from the page\'s first ask for CanvasKit, not from each try', async () => {
  const js = new TextEncoder().encode('var CanvasKitInit;');
  const pins = { 'canvaskit.js': createHash('sha256').update(js).digest('hex'), 'canvaskit.wasm': PIN };
  const packed = gzipSync(wasm, { level: 9 });
  const { loadCanvasKit, KitLinkError: E } = await fresh();
  let tries = 0;
  const slow = server(packed, { late: () => 60000 });
  const fetchFn = async (url, init) => {
    if (url.endsWith('.js')) return new Response(js);
    if (tries === 0) {   // the first try: the server is busy after 700 ms, which the tile tries again
      await new Promise((f) => setTimeout(f, 700));
      return new Response('busy', { status: 503 });
    }
    return slow.fetchFn(url, init);
  };
  const deadline = 1000, t0 = Date.now();
  const first = await loadCanvasKit('/canvaskit/', pins, { fetchFn, deadline }).then(() => null, (x) => x);
  assert.ok(first && !(first instanceof E) && !first.final, String(first));
  tries++;
  const t1 = Date.now();
  const second = await loadCanvasKit('/canvaskit/', pins, { fetchFn, deadline }).then(() => null, (x) => x);
  assert.ok(second instanceof E && second.final, String(second));
  assert.ok(Date.now() - t1 < deadline - 250, `the second try waited ${Date.now() - t1} ms: its own deadline, not what was left`);
  assert.ok(Date.now() - t0 >= deadline - 50, `${Date.now() - t0} ms in all`);
});

test('kept pieces are keyed by size too: the same ETag with another size asks for every piece', async () => {
  const { kitPieces: kp } = await fresh();
  const packed = gzipSync(wasm, { level: 9 });
  const longer = new Uint8Array(wasm.length + 2 * KIT_PIECE); longer.set(wasm); longer.set(wasm.subarray(0, 2 * KIT_PIECE), wasm.length);
  const packed2 = gzipSync(longer, { level: 9 });
  assert.notEqual(packed.length, packed2.length);
  await assert.rejects(kp('/canvaskit/', breaking(packed, (i) => i === 2).fetchFn, PIN));
  const then = server(packed2, { tag: '"t"' });   // the same ETag as the kept pieces
  assert.deepEqual(await bytes(await kp('/canvaskit/', then.fetchFn, PIN)), longer);
  assert.ok(then.urls.some((u) => u.endsWith('/0.gz')) && then.urls.some((u) => u.endsWith('/1.gz')), then.urls.join(' '));
});

test('a load the deadline ended keeps no pieces', async () => {
  const js = new TextEncoder().encode('var CanvasKitInit;');
  const pins = { 'canvaskit.js': createHash('sha256').update(js).digest('hex'), 'canvaskit.wasm': PIN };
  const packed = gzipSync(wasm, { level: 9 });
  const { loadCanvasKit, kitPieces: kp } = await fresh();
  const s = server(packed, { late: (a) => (a === 0 ? 5 : 60000) });   // piece 0 comes, the rest do not
  const e = await loadCanvasKit('/canvaskit/', pins, { fetchFn: async (url, init) => (url.endsWith('.js') ? new Response(js) : s.fetchFn(url, init)), deadline: 400 })
    .then(() => null, (x) => x);
  assert.ok(e && e.final, String(e));
  const after = server(packed);
  assert.deepEqual(await bytes(await kp('/canvaskit/', after.fetchFn, PIN)), wasm);
  assert.ok(after.urls.some((u) => u.endsWith('/0.gz')), `piece 0 was kept past the deadline: ${after.urls}`);
});

test('pieces that claim more than KIT_MAX_GZ in all fail at once', async () => {
  const { kitPieces: kp, KIT_MAX_GZ: most } = await fresh();
  assert.equal(most, 64 << 20);
  const packed = gzipSync(wasm, { level: 9 });
  const s = server(packed);
  const big = async (url, init) => { const r = await s.fetchFn(url, init); const h = new Headers(r.headers); h.set('X-Frostline-Kit-Gz', String(most + 1)); return new Response(await r.arrayBuffer(), { status: r.status, headers: h }); };
  await assert.rejects(kp('/canvaskit/', big, PIN), /more than/);
  assert.ok(s.urls.length <= KIT_LANES, `${s.urls.length} asked`);
});

// ---- a browser cache that holds every piece of another file under the pin's URLs: they join, and are not the pin
test('pieces that join but are not the pin are asked for once more from the server, which recovers; still not the pin is refused', async () => {
  const good = Uint8Array.from([0, 0x61, 0x73, 0x6d, 1, 0, 0, 0]);   // the smallest module there is
  const bad = Uint8Array.from([...good, 0, 4, 3, 0x62, 0x61, 0x64]);    // another one: a custom section
  const js = new TextEncoder().encode('var CanvasKitInit;');
  const pin = createHash('sha256').update(good).digest('hex');
  const pins = { 'canvaskit.js': createHash('sha256').update(js).digest('hex'), 'canvaskit.wasm': pin };
  const stale = server(gzipSync(bad), { pin });
  const through = (s, inits) => async (url, init) => {
    if (url.endsWith('.js')) return new Response(js);
    inits.push(init.cache);
    return (init.cache ? s : stale).fetchFn(url, init);   // an ask that may use the browser's cache gets the stale pieces
  };

  let m = await fresh(), inits = [];
  const module = await m.loadCanvasKit('/canvaskit/', pins, { fetchFn: through(server(gzipSync(good), { pin }), inits) });
  assert.ok(module instanceof WebAssembly.Module);
  assert.ok(inits.includes(undefined) && inits.includes('reload'), JSON.stringify(inits));

  m = await fresh(); inits = [];
  const e = await m.loadCanvasKit('/canvaskit/', pins, { fetchFn: through(stale, inits) }).then(() => null, (x) => x);
  assert.ok(e instanceof m.PinError, String(e));
  assert.ok(inits.includes('reload'), JSON.stringify(inits));
  inits.length = 0;   // and the call after it asks the server too
  await m.kitPieces('/canvaskit/', through(server(gzipSync(good), { pin }), inits), pin).then(bytes);
  assert.ok(inits.length && inits.every((x) => x === 'reload' || x === 'no-store'), JSON.stringify(inits));
});
