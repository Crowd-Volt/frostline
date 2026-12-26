// Warming (warm.js) draws made-up layers with the tile's own drawer: node --test tools/warm.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { Warmer } from '../warm.js';

test("the drawer's word of what it did not draw stays the screen's while it warms", () => {
  const image = { makeCopyWithDefaultMipmaps: () => null, delete() {} };
  const CK = { ColorType: {}, ColorSpace: {}, AlphaType: {}, MakeImage: () => image };
  const grid = new Uint8Array([0, 1, 1, 0]); let draws = 0;
  const drawer = { grid, cols: 2, rows: 2, draw(canvas, list, images, size) { draws++; assert.equal(size[0], 402); this.grid = new Uint8Array(9); this.cols = this.rows = 3; } };
  const w = new Warmer(CK, drawer, () => ({ getCanvas: () => null, flush() {}, delete() {}, makeImageSnapshot: () => null }), [402, 874], 1);
  while (w.step()) assert.deepEqual([drawer.grid, drawer.cols, drawer.rows], [grid, 2, 2]);
  assert.ok(draws > 50, `${draws} made-up drawings`);
});
