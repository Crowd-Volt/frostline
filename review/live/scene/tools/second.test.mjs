// The feed's second form (a word with a plus: said after all): node --test drawer/tools/second.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { FormatError, KIND, OP, TAG, decodeMessage, encodeMessage } from '../fls1.js';
import { FILL, I, compose } from '../compose.js';
import { Scene } from '../scene.js';

const hash = c => c.repeat(32), picture = h => ({ type: 'image', hash: h, w: 30, h: 30, format: 0, scale: 3, rect: [0, 0, 1, 1], center: [0, 0, 1, 1], gravity: 0, minFilter: 0, magFilter: 0, flipped: false });
const msg = (tag, ops) => decodeMessage(encodeMessage({ tag, seq: 1, media: 0, display: 1, ops }).subarray(4));
const layer = (id, w, h, more = {}) => [{ op: OP.NODE, id, kind: KIND.LAYER, ctx: 1 }, { op: OP.PROPS, id, props: { bounds: [0, 0, w, h], position: [w / 2, h / 2], anchor: [0.5, 0.5], ...more } }];
function scene(props) {
  const s = new Scene(); s.size = [400, 800];
  s.apply(msg(TAG.SNAPSHOT, [{ op: OP.CTX, ctx: 1, root: 1 }, ...layer(1, 400, 800), ...layer(2, 100, 100, props), { op: OP.KIDS, id: 1, kids: [2] }]));
  return s;
}
const more = (s, props) => { s.apply(msg(TAG.COMMIT, [{ op: OP.PROPS, id: 2, props }])); return s; };
const kinds = s => compose(s, 0).items.filter(i => i.t === 'quad').map(i => [i.inst[I.KIND], i.tex && i.tex.image]);

test('the second form reads back as it was written', () => {
  const props = { waits: picture(hash('a')), mesh: { x: [[0, 0], [0.5, 0.25], [1, 1]], y: [[0, 0], [1, 1]] }, filters2: [{ type: 'glassForeground', params: { inputEdgeEnd: 0.5, inputColorMatrix: [1, 2, 3] } }] };
  const p = scene(props).nodes.get(2);
  assert.deepEqual([p.waits, p.mesh], [props.waits, props.mesh]);
  assert.deepEqual(JSON.parse(JSON.stringify(p.filters2)), props.filters2);
  assert.equal(scene({ mesh: null }).nodes.get(2).mesh, null);
  assert.throws(() => scene({ mesh: { x: Array(17).fill([0, 0]), y: [[0, 0], [1, 1]] } }), FormatError);
});

test('a picture that is on its way has its name and place: the layer is that picture, and what it says later counts', () => {
  const s = scene({ unsupported: ['+contents'], waits: picture(hash('a')) });
  assert.deepEqual(kinds(s), [[FILL.IMAGE, hash('a')]]);
  assert.deepEqual(kinds(scene({ unsupported: ['contents'] })), [[FILL.CUT, null]]);
  assert.deepEqual(kinds(scene({ unsupported: ['+contents'] })), [[FILL.CUT, null]]);   // a plus with nothing behind it
  assert.deepEqual(kinds(more(s, { unsupported: [], waits: null, contents: picture(hash('b')) })), [[FILL.IMAGE, hash('b')]]);
  assert.deepEqual(kinds(more(s, { contents: null })), []);
});

test('a filter this page does not draw is cut by its name, one it does is drawn', () => {
  const cuts = p => Object.keys(compose(scene(p), 0).stats.unsupported).filter(k => k.startsWith('cut '));
  const full = { background: { space: 0, r: 1, g: 0, b: 0, a: 1 }, unsupported: ['+filters'] };
  assert.deepEqual(cuts({ ...full, filters2: [{ type: 'displacementMap', params: { inputAmount: 1 } }] }), ['cut filter displacementMap']);
  assert.deepEqual(cuts({ ...full, filters2: [{ type: 'gaussianBlur', params: { inputRadius: 2 } }] }), []);
  assert.deepEqual(cuts({ ...full, unsupported: ['+meshTransform'] }), ['cut host +meshTransform']);
});
