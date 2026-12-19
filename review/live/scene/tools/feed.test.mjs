// The page's half of the scene feed (feed.js), under node's runner: node --test review/live/scene/tools/feed.test.mjs
import { test, mock } from 'node:test';
import assert from 'node:assert/strict';
import { deflateRawSync, createDeflateRaw, constants } from 'node:zlib';
import { Feed, IMAGE_BYTES, IMAGE_STALE_MS, JOIN_MS, SAY_MS } from '../feed.js';

// one framed FLS1 message: u32 BE length, tag, u32 LE seq, filler
function message(tag, seq, pad) {
  const m = new Uint8Array(4 + 1 + 4 + pad);
  new DataView(m.buffer).setUint32(0, 1 + 4 + pad);
  m[4] = tag;
  new DataView(m.buffer).setUint32(5, seq, true);
  for (let i = 9; i < m.length; i++) m[i] = (seq * 7 + i) % 5;
  return m;
}

// a raw-deflate stream flushed after each message, as scene.go writes it
function deflated(messages) {
  const z = createDeflateRaw({ level: 6 });
  const out = [];
  z.on('data', c => out.push(c));
  for (const m of messages) { z.write(m); z.flush(constants.Z_SYNC_FLUSH); }
  return new Promise(r => z.end(() => r(Buffer.concat(out))));
}

const status = obj => { const j = new TextEncoder().encode(JSON.stringify(obj)); const b = new Uint8Array(1 + j.length); b[0] = 3; b.set(j, 1); return b; };
function streamPart(n, offset, bytes) {
  const b = new Uint8Array(7 + bytes.length), v = new DataView(b.buffer);
  b[0] = 1; v.setUint16(1, n, true); v.setUint32(3, offset, true); b.set(bytes, 7);
  return b;
}
function imagePart(hash, level, offset, total, bytes) {
  const b = new Uint8Array(26 + bytes.length), v = new DataView(b.buffer);
  b[0] = 2; b.set(hash, 1); b[17] = level; v.setUint32(18, offset, true); v.setUint32(22, total, true); b.set(bytes, 26);
  return b;
}

function fakeRenderer() {
  const got = { recs: [], seqs: [], images: new Map(), resyncs: 0, off: 0 };
  return {
    got,
    accept(rec, body) {
      got.recs.push(rec);
      if (rec.resync) got.resyncs++;
      if (rec.source === 'status' && rec.scene === 0) got.off++;
      if (rec.img) got.images.set(rec.img, body);
      if (rec.fls1) got.seqs.push(new DataView(body.buffer, body.byteOffset).getUint32(5, true));
    },
    stats: () => ({ mode: 'scene', drawn: 0.8, cut: 0.2, missing: 0 }),
  };
}
const settle = () => new Promise(r => setTimeout(r, 50));
// until `done` holds, or the deadline: decompression takes as long as the box gives it, so a fixed settle is not enough under load
const until = async (done, ms = 5000) => { for (const end = Date.now() + ms; !done() && Date.now() < end;) await settle(); };

test('stream parts out of order, repeated and cut differently on resend come out as every message once, in order', async () => {
  const msgs = [message(0x10, 0, 20), message(0x11, 1, 3000)];
  for (let s = 2; s < 200; s++) msgs.push(message(0x12, s, (s * 37) % 900));
  const z = await deflated(msgs);
  const parts = [];
  for (let o = 0; o < z.length;) { const n = 1 + ((o * 31) % 700); parts.push(streamPart(1, o, z.subarray(o, o + n))); o += n; }
  // a resend cut another way: one part split in two, offsets inside earlier parts
  for (let o = 50; o < z.length; o += 997) parts.push(streamPart(1, o, z.subarray(o, o + 333)));
  for (let i = parts.length - 1; i > 0; i--) { const j = (i * 7919) % (i + 1); [parts[i], parts[j]] = [parts[j], parts[i]]; }
  const r = fakeRenderer(), said = [];
  const f = new Feed(r, b => said.push(JSON.parse(new TextDecoder().decode(b))));
  parts.unshift(status({ stream: 1, w: 402, h: 874 }));
  for (const p of parts) f.part(p);
  await until(() => r.got.seqs.length >= msgs.length);
  assert.deepEqual(r.got.seqs, msgs.map((_, i) => i));
  assert.equal(r.got.resyncs, 1);
  f.tell();
  assert.ok(said.some(s => s.read && s.read[0] === 1 && s.read[1] === z.length), JSON.stringify(said.slice(-3)));
  assert.ok(said.some(s => s.covers === false && s.drawn === 0.8));
  f.end();
});

test('parts of a newer stream that come before its STATUS are held, and an old stream is dropped', async () => {
  const z1 = await deflated([message(0x10, 0, 10), message(0x11, 1, 100), message(0x12, 2, 50)]);
  const z2 = await deflated([message(0x10, 0, 10), message(0x11, 9, 100), message(0x12, 10, 50)]);
  const r = fakeRenderer();
  const f = new Feed(r, () => {});
  f.part(status({ stream: 1, w: 1, h: 1 }));
  f.part(streamPart(1, 0, z1));
  await until(() => r.got.seqs.length >= 3);
  f.part(streamPart(2, 0, z2.subarray(0, 40)));      // before its STATUS
  f.part(status({ stream: 2, w: 1, h: 1 }));
  f.part(streamPart(2, 40, z2.subarray(40)));
  f.part(streamPart(1, 0, z1));                      // late, of the old stream
  f.part(status({ off: 'bye', stream: 1 }));         // an old stream's end is ignored
  await until(() => r.got.seqs.length >= 6);
  await settle();                                    // and nothing more comes after
  assert.deepEqual(r.got.seqs, [0, 1, 2, 0, 9, 10]);
  assert.equal(r.got.off, 0);
  f.part(status({ off: 'bye', stream: 2 }));
  assert.equal(r.got.off, 1);
  f.end();
});

test('an image comes whole from parts in any order, once; a broken stream asks again', async () => {
  const png = new Uint8Array(5000).map((_, i) => i % 251), hash = new Uint8Array(16).fill(0xab);
  const r = fakeRenderer(), said = [];
  const f = new Feed(r, b => said.push(JSON.parse(new TextDecoder().decode(b))));
  f.part(imagePart(hash, 1, 3000, 5000, png.subarray(3000)));
  f.part(imagePart(hash, 1, 0, 5000, png.subarray(0, 3000)));
  f.part(imagePart(hash, 1, 0, 5000, png.subarray(0, 3000)));   // a second copy after it is whole starts a new one: never completes
  assert.deepEqual(r.got.images.get('ab'.repeat(16)), png);
  assert.equal([...r.got.recs].filter(x => x.img).length, 1);
  f.part(status({ stream: 4, w: 1, h: 1 }));
  f.part(streamPart(4, 0, new Uint8Array([0xff, 0xff, 0xff, 0xff, 0xff])));   // not deflate
  await until(() => said.some(s => s.again === 4));
  assert.ok(said.some(s => s.again === 4), JSON.stringify(said));
  f.end();
});

test('unfinished images give their room back once no part has come for long (SEC-3337 L1)', () => {
  let t = 0;
  const r = fakeRenderer(), f = new Feed(r, () => {}, { now: () => t });
  const big = IMAGE_BYTES / 4, part = new Uint8Array(1000), hash = i => new Uint8Array(16).fill(i);
  for (let i = 1; i <= 4; i++) f.part(imagePart(hash(i), 1, 0, big, part));   // four quarters reserved, none finished
  assert.equal(f.imageBytes, IMAGE_BYTES);
  f.part(imagePart(hash(5), 1, 0, 100, new Uint8Array(100)));
  assert.equal(f.stats.dropped, 1);                                            // no room yet: all four are fresh
  t = IMAGE_STALE_MS / 2;
  f.part(imagePart(hash(4), 1, 1000, big, part));                              // the fourth goes on coming
  t = IMAGE_STALE_MS + 1;
  f.part(imagePart(hash(6), 1, 0, 100, new Uint8Array(100)));                  // a small one, whole: room from the oldest stale one
  assert.equal(r.got.images.size, 1);
  assert.equal(f.images.size, 3);
  f.end();
});

test('an image half sent when the stream restarts is finished by the rest of its parts (SEC-3337 N3)', () => {
  const r = fakeRenderer(), f = new Feed(r, () => {});
  const hash = new Uint8Array(16).fill(9), whole = new Uint8Array(3000).map((_, i) => i & 255);
  f.part(status({ stream: 1, w: 1, h: 1 }));
  f.part(imagePart(hash, 0, 0, whole.length, whole.subarray(0, 1000)));       // its first part, on stream 1
  f.part(status({ stream: 2, w: 1, h: 1 }));                                   // the stream restarts
  f.part(imagePart(hash, 0, 1000, whole.length, whole.subarray(1000, 2000)));  // the edge sends only the rest
  f.part(imagePart(hash, 0, 2000, whole.length, whole.subarray(2000)));
  assert.equal(r.got.images.size, 1, 'the image never completed');
  assert.equal(f.imageBytes, 0);
  f.end();
});

test('the page says which stream its coverage is of (SEC-3337 M2)', async () => {
  const r = fakeRenderer(), said = [];
  const f = new Feed(r, b => said.push(JSON.parse(new TextDecoder().decode(b))));
  f.part(status({ stream: 3, w: 1, h: 1 }));
  f.part(status({ stream: 1, w: 1, h: 1 }));                                   // a lower stream's: ignored
  await settle(); await new Promise(res => setTimeout(res, 250));
  const cover = said.find(x => 'covers' in x);
  assert.equal(cover && cover.stream, 3, JSON.stringify(said));
  f.end();
});

// #3383: the grid's tile gives way to the focused one while the device's scene streams. The new tile's feed never sees that
// stream's STATUS: it asks for the stream again at once, and says it draws nothing, so the edge sends pictures meanwhile.
test('a tile made while its scene streams asks for that stream again at once, then each JOIN_MS until one opens', () => {
  mock.timers.enable({ apis: ['setTimeout'] });
  try {
    const r = fakeRenderer(), said = [];
    r.stats = () => ({ mode: 'frames', drawn: 0, cut: 1, missing: 0 });
    const opened = [];
    const f = new Feed(r, b => said.push(JSON.parse(new TextDecoder().decode(b))), { known: 4, onStream: n => opened.push(n) });
    assert.deepEqual(said, [{ again: 4 }]);   // at once, before any part
    mock.timers.tick(SAY_MS);
    assert.deepEqual(said.slice(1), [{ covers: false, drawn: 0, stream: -1 }]);
    mock.timers.tick(JOIN_MS);
    assert.deepEqual(said.filter(x => 'again' in x), [{ again: 4 }, { again: 4 }]);
    f.part(status({ stream: 5, w: 1, h: 1 }));   // the edge's answer: a stream of its own, from the base
    assert.deepEqual(opened, [5]);
    for (let i = 0; i < 10; i++) mock.timers.tick(JOIN_MS);
    assert.equal(said.filter(x => 'again' in x).length, 2, JSON.stringify(said));
    f.end();
  } finally {
    mock.timers.reset();
  }
});

test('a tile made with no stream on asks for none (a page that loads does not restart its first stream)', () => {
  mock.timers.enable({ apis: ['setTimeout'] });
  try {
    const said = [];
    const f = new Feed(fakeRenderer(), b => said.push(JSON.parse(new TextDecoder().decode(b))));
    for (let i = 0; i < 20; i++) mock.timers.tick(JOIN_MS);
    assert.deepEqual(said.filter(x => 'again' in x), []);
    f.end();
  } finally {
    mock.timers.reset();
  }
});

test('the asks stop after JOINS tries, and when the tile goes', () => {
  mock.timers.enable({ apis: ['setTimeout'] });
  try {
    const said = [], asks = () => said.filter(x => 'again' in x).length;
    const f = new Feed(fakeRenderer(), b => said.push(JSON.parse(new TextDecoder().decode(b))), { known: 2 });
    for (let i = 0; i < 60; i++) mock.timers.tick(JOIN_MS);
    assert.equal(asks(), 10);
    const g = new Feed(fakeRenderer(), b => said.push(JSON.parse(new TextDecoder().decode(b))), { known: 2 });
    g.end();
    for (let i = 0; i < 5; i++) mock.timers.tick(JOIN_MS);
    assert.equal(asks(), 11);
    f.end();
  } finally {
    mock.timers.reset();
  }
});

test('a known stream that is no integer asks for nothing', () => {
  mock.timers.enable({ apis: ['setTimeout'] });
  try {
    const said = [];
    for (const known of [2.5, '3', NaN, null, Infinity]) {
      const f = new Feed(fakeRenderer(), b => said.push(JSON.parse(new TextDecoder().decode(b))), { known });
      for (let i = 0; i < 3; i++) mock.timers.tick(JOIN_MS);
      f.end();
    }
    assert.deepEqual(said.filter(x => 'again' in x), []);
  } finally {
    mock.timers.reset();
  }
});

test('a remounted tile draws the scene within a JOIN_MS of its ask, from a stream the edge starts for it', async () => {
  const msgs = [message(0x10, 0, 10), message(0x11, 7, 2000), message(0x12, 8, 300)];
  const z = await deflated(msgs);
  // the edge: stream 2 is on; an ask for it again starts stream 3 from the base (scene.go hear / due), on the next turn
  const edge = { stream: 2, tiles: [] };
  const sayTo = b => {
    const m = JSON.parse(new TextDecoder().decode(b));
    if (m.again !== edge.stream) return;
    edge.stream++;
    setTimeout(() => {
      for (const t of edge.tiles) { t.part(status({ stream: edge.stream, w: 402, h: 874 })); t.part(streamPart(edge.stream, 0, z)); }
    }, 0);
  };
  let known = -1;
  const first = new Feed(fakeRenderer(), sayTo, { onStream: n => (known = n) });
  edge.tiles.push(first);
  first.part(status({ stream: 2, w: 402, h: 874 }));
  first.part(streamPart(2, 0, z));
  await settle();
  first.end();   // the grid's tile goes, the focused one comes
  edge.tiles = [];
  const r = fakeRenderer(), t0 = performance.now();
  const again = new Feed(r, sayTo, { known });
  edge.tiles.push(again);
  for (let i = 0; i < 20 && r.got.seqs.length < 3; i++) await settle();
  assert.equal(known, 2);
  assert.deepEqual(r.got.seqs, [0, 7, 8]);
  assert.equal(r.got.resyncs, 1);
  assert.ok(performance.now() - t0 < JOIN_MS, 'the scene came after ' + (performance.now() - t0) + ' ms');
  again.end();
});

test('a new link to the edge starts the feed over: its first stream opens though lower, pictures until then', async () => {
  const z = await deflated([message(0x10, 0, 10), message(0x11, 1, 100)]);
  const r = fakeRenderer();
  const f = new Feed(r, () => {});
  f.part(status({ stream: 4, w: 1, h: 1 }));
  f.part(streamPart(4, 0, z));
  await until(() => r.got.seqs.length >= 2);
  await settle();
  assert.deepEqual(r.got.seqs, [0, 1]);
  f.anew();
  assert.equal(r.got.off, 1);   // the tile shows pictures until the new link's stream is whole
  f.part(status({ stream: 1, w: 1, h: 1 }));
  f.part(streamPart(1, 0, z));
  await until(() => r.got.seqs.length >= 4);
  await settle();
  assert.deepEqual(r.got.seqs, [0, 1, 0, 1]);
  assert.equal(r.got.resyncs, 2);
  f.end();
});
