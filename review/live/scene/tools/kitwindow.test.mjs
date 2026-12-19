// When a starting worker has START_MS: only from its 'kitting' (it took the kit message) to 'scripted', never from the page
// posting the kit message. Its own file: loadCanvasKit keeps the page's CanvasKit for every later tile.
// node --test review/live/scene/tools/kitwindow.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import { KIT_PINS, PINGS_LOST, PING_MS, START_MS, sceneRenderer } from '../renderer.js';

const script = new TextEncoder().encode('/* canvaskit.js */');
const wasm = Uint8Array.of(0, 0x61, 0x73, 0x6d, 1, 0, 0, 0);   // the smallest module that compiles
const hex = b => createHash('sha256').update(b).digest('hex');
const pins = { 'canvaskit.js': hex(script), 'canvaskit.wasm': hex(wasm) };

function page() {
  const el = () => ({ style: {}, append() {}, after() {}, remove() {}, querySelectorAll: () => [], getBoundingClientRect: () => ({ width: 10, height: 20 }),
    transferControlToOffscreen: () => ({}) });
  const env = { now: 0, beat: null, workers: [] };
  const fakes = { document: { createElement: el }, window: {}, location: { href: 'http://x/' }, getComputedStyle: () => ({ position: 'relative' }),
    OffscreenCanvas: class {}, ResizeObserver: class { observe() {} disconnect() {} },
    fetch: async url => (String(url).endsWith('canvaskit.js') ? new Response(script) : String(url).endsWith('canvaskit.wasm') ? new Response(wasm)
      : new Response(null, { status: 404 })),
    performance: { now: () => env.now }, setInterval: fn => { env.beat = fn; return 1; }, clearInterval: () => { env.beat = null; },
    Worker: class { constructor() { this.posted = []; this.ended = null; env.workers.push(this); } postMessage(m) { this.posted.push(m.t); } terminate() { this.ended = env.now; } } };
  const had = Object.fromEntries(Object.keys(fakes).map(k => [k, Object.getOwnPropertyDescriptor(globalThis, k)]));
  for (const [k, value] of Object.entries(fakes)) Object.defineProperty(globalThis, k, { value, configurable: true, writable: true });
  const error = console.error;
  console.error = () => {};
  env.r = sceneRenderer('d', { retries: [1e6], canvaskit: 'http://x/kit/', [KIT_PINS]: pins });
  env.r.mount(el());
  env.done = () => {
    env.r.unmount();
    console.error = error;
    for (const [k, d] of Object.entries(had)) if (d) Object.defineProperty(globalThis, k, d); else delete globalThis[k];
  };
  // a worker that is up and has been sent the kit message, with the page's own CanvasKit compiled
  env.started = async () => {
    env.r.accept({ source: 'scene', scene: 1, w: 10, h: 20 }, null);
    const w = env.workers.at(-1);
    w.onmessage({ data: { t: 'up' } });
    for (let i = 0; i < 500 && !w.posted.includes('kit'); i++) await new Promise(f => setTimeout(f, 1));
    assert.ok(w.posted.includes('kit'), 'the kit message was posted');
    return w;
  };
  env.silent = (w, most) => { const at = env.now; while (w.ended === null && env.now - at < most) { env.now += PING_MS; env.beat(); } return w.ended === null ? null : w.ended - at; };
  return env;
}

test('a worker still taking records queued before its kit message has PINGS_LOST, not START_MS', async () => {
  const p = page();
  try {
    const w = await p.started();
    assert.equal(p.silent(w, START_MS), (PINGS_LOST + 1) * PING_MS);   // it never said 'kitting'
  } finally { p.done(); }
});

test('from its \'kitting\' to \'scripted\' a worker has START_MS: canvaskit.js may come over the link', async () => {
  const p = page();
  try {
    const w = await p.started();
    w.onmessage({ data: { t: 'kitting' } });
    assert.equal(p.silent(w, 2 * START_MS), START_MS + PING_MS);
  } finally { p.done(); }
});

test('the worker itself says \'kitting\' when it takes the kit message, before canvaskit.js and \'scripted\'', async () => {
  // worker.js as it is, in a context of its own: postMessage and importScripts are the page's ends of it
  const file = fileURLToPath(new URL('../worker.js', import.meta.url)), said = [];
  const ctx = { postMessage: m => said.push(m.t), importScripts: () => said.push('importScripts'), console: { error() {}, log() {} },
    setTimeout, clearTimeout, performance };
  ctx.self = ctx;
  vm.createContext(ctx);
  new vm.Script(readFileSync(file, 'utf8'), { filename: file, importModuleDynamically: vm.constants.USE_MAIN_CONTEXT_DEFAULT_LOADER }).runInContext(ctx);
  await ctx.onmessage({ data: { t: 'start', canvas: {} } });
  ctx.onmessage({ data: { t: 'kit', script: 'http://x/canvaskit.js', base: 'http://x/', module: {} } });
  for (let i = 0; i < 500 && !said.includes('kit'); i++) await new Promise(f => setTimeout(f, 1));
  const at = t => said.indexOf(t);
  assert.ok(at('kitting') >= 0, said.join(' '));
  assert.ok(at('kitting') < at('importScripts') && at('importScripts') < at('scripted') && at('scripted') < at('kit'), said.join(' '));
});
