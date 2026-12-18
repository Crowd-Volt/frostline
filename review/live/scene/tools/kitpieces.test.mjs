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
  await assert.rejects(kitPieces('/canvaskit/', server(packed, { statusAt: 2 }).fetchFn, PIN), /no CanvasKit pieces/);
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
