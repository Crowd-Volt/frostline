// node --test review/live/scene/tools/kitinit.test.mjs: a worker's CanvasKit starts from the page's module, never the link
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { startCanvasKit } from '../kitinit.js';

// (module (func (export "f") (result i32) i32.const 42))
const WASM = Uint8Array.from([0, 97, 115, 109, 1, 0, 0, 0, 1, 5, 1, 96, 0, 1, 127, 3, 2, 1, 0, 7, 5, 1, 1, 102, 0, 0, 10, 6, 1, 4, 0, 65, 42, 11]);

// CanvasKit 0.42's loader, as its canvaskit.js does it: fetch locateFile('canvaskit.wasm') and instantiateStreaming that
const loader = scope => async (m) => {
  const asked = scope.fetch(m.locateFile('canvaskit.wasm'), { credentials: 'same-origin' });
  const other = await scope.fetch(m.locateFile('other.bin'));
  const { instance } = await scope.WebAssembly.instantiateStreaming(asked, {});
  return { f: instance.exports.f, other };
};

test("CanvasKit in a worker instantiates the page's module and takes nothing of the wasm from the link", async () => {
  const module = await WebAssembly.compile(WASM);
  const fetched = [];
  const network = async (url) => { fetched.push(String(url)); return new Response('else'); };
  const streaming = () => { throw new Error('the link'); };
  const scope = { fetch: network, WebAssembly: { instantiate: WebAssembly.instantiate.bind(WebAssembly), instantiateStreaming: streaming } };
  const kit = await startCanvasKit(loader(scope), module, 'http://h/canvaskit/', scope);
  assert.equal(kit.f(), 42);
  assert.deepEqual(fetched, ['http://h/canvaskit/other.bin']);   // what is not the wasm still goes to the server
  assert.equal(await kit.other.text(), 'else');
  assert.equal(scope.fetch, network);                            // and afterwards the worker's own again
  assert.equal(scope.WebAssembly.instantiateStreaming, streaming);
});

test("a loader that fails leaves the worker's fetch as it was", async () => {
  const module = await WebAssembly.compile(WASM);
  const network = async () => new Response('');
  const scope = { fetch: network, WebAssembly: { instantiate: WebAssembly.instantiate.bind(WebAssembly), instantiateStreaming: null } };
  await assert.rejects(startCanvasKit(async () => { throw new Error('no'); }, module, 'http://h/canvaskit/', scope));
  assert.equal(scope.fetch, network);
});
