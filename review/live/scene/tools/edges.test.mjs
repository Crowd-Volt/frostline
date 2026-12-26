// The edge of a layer that lies between two pixels, and a picture with a stretched middle made smaller: node --test drawer/tools/edges.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { FLAG, KIND, OP, TAG, decodeMessage, encodeMessage } from '../fls1.js';
import { Scene } from '../scene.js';
import { kit, paint, png } from './paint.mjs';

const CK = await kit(), skip = CK ? false : 'no CanvasKit on this machine';
const black = { space: 0, r: 0, g: 0, b: 0, a: 1 }, hash = c => c.repeat(32);
const layer = (id, x, y, w, h, more = {}) => [{ op: OP.NODE, id, kind: KIND.LAYER, ctx: 1 },
  { op: OP.PROPS, id, props: { bounds: [0, 0, w, h], position: [x + w / 2, y + h / 2], anchor: [0.5, 0.5], flags: FLAG.DOUBLE_SIDED | FLAG.GROUP_OPACITY, ...more } }];
function scene(...layers) {
  const s = new Scene(); s.size = [60, 40];
  s.apply(decodeMessage(encodeMessage({ tag: TAG.SNAPSHOT, seq: 1, media: 0, display: 1, ops: [{ op: OP.CTX, ctx: 1, root: 1 }, ...layer(1, 0, 0, 60, 40), ...layers.flat(),
    { op: OP.KIDS, id: 1, kids: layers.map(l => l[0].id) }] }).subarray(4)));
  return s;
}
const contents = (h, w, ht, more = {}) => ({ contents: { type: 'image', hash: hash(h), w, h: ht, format: 0, scale: 3, rect: [0, 0, 1, 1], center: [0, 0, 1, 1], gravity: 0, minFilter: 0, magFilter: 0, flipped: false, ...more } });
const dark = png(30, 30, new Uint8Array(30 * 30 * 4).map((_, i) => (i % 4 === 3 ? 255 : 0)));
const soft = FLAG.DOUBLE_SIDED | FLAG.GROUP_OPACITY | FLAG.EDGE_AA, at = 10 + 1 / 3;
// what the columns 9, 10, 11 and 19, 20, 21 hold of a black layer 10 1/3 to 20 1/3
const across = s => { const p = paint(CK, s); return [9, 10, 11, 19, 20, 21].map(x => p.at(x, 15)[0]); };
const near = (got, want) => got.forEach((v, i) => assert.ok(Math.abs(v - want[i]) <= 3, `${got} for ${want}`));

test('a phone that says which layers have soft edges: by their share of the pixel, or whole where its middle is inside', { skip }, () => {
  const other = layer(9, 50, 30, 2, 2, { flags: soft });   // somewhere on the screen a layer with soft edges: this phone says it
  const share = [255, 85, 0, 0, 170, 255], whole = [255, 0, 0, 0, 255, 255];
  near(across(scene(layer(2, at, 5, 10, 20, { background: black }), other)), whole);
  near(across(scene(layer(2, at, 5, 10, 20, { background: black, flags: soft }), other)), share);
});

test('the same for a picture', { skip }, () => {
  const other = layer(9, 50, 30, 2, 2, { flags: soft }), images = { [hash('a')]: dark };
  const row = s => { const p = paint(CK, s, { images }); return [9, 10, 11, 19, 20, 21].map(x => p.at(x, 10)[0]); };
  near(row(scene(layer(2, at, 5, 10, 10, contents('a', 30, 30)), other)), [255, 0, 0, 0, 255, 255]);
  near(row(scene(layer(2, at, 5, 10, 10, { ...contents('a', 30, 30), flags: soft }), other)), [255, 85, 0, 0, 170, 255]);
});

test('a phone that says nothing of edges: as before, a plain colour soft and a picture whole', { skip }, () => {
  const images = { [hash('a')]: dark };
  const row = s => { const p = paint(CK, s, { images }); return [9, 10, 11, 19, 20, 21].map(x => p.at(x, 10)[0]); };
  near(row(scene(layer(2, at, 5, 10, 20, { background: black }))), [255, 85, 0, 0, 170, 255]);
  near(row(scene(layer(2, at, 5, 10, 10, contents('a', 30, 30)))), [255, 0, 0, 0, 255, 255]);
});

// 33 x 33 texels at 3x: a grey border of 3 texels round white, its middle texel stretched over the layer (React Native's borders)
const ring = png(33, 33, new Uint8Array(33 * 33 * 4).map((_, i) => { const x = (i >> 2) % 33, y = Math.floor((i >> 2) / 33); return i % 4 === 3 || (x >= 3 && x < 30 && y >= 3 && y < 30) ? 255 : 120; }));
test('a border picture with a stretched middle has the same border at 1x as at 3x', { skip }, () => {
  const s = () => scene(layer(2, 5, 5, 50, 30, contents('b', 33, 33, { center: [16 / 33, 16 / 33, 1 / 33, 1 / 33] }))), images = { [hash('b')]: ring };
  const one = paint(CK, s(), { images }), three = paint(CK, s(), { images, scale: 3 });
  for (const [x, y] of [[5, 20], [54, 20], [30, 5], [30, 34], [6, 20], [53, 20], [30, 6], [30, 33], [30, 20], [5, 5], [6, 6]]) {
    const mean = [0, 1, 2].map(c => [0, 1, 2].flatMap(j => [0, 1, 2].map(i => three.at(x * 3 + i, y * 3 + j)[c])).reduce((a, b) => a + b) / 9);
    one.at(x, y).forEach((v, c) => assert.ok(Math.abs(v - mean[c]) <= 3, `${x},${y}: ${one.at(x, y)} for ${mean}`));
  }
});
