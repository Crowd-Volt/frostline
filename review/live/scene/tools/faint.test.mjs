// What cannot be drawn and is too faint to be seen is left out, not cut (compose.js FAINT): node --test drawer/tools/faint.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { FLAG, IMG_FORMAT, KIND, OP, TAG, decodeMessage, encodeMessage } from '../fls1.js';
import { FAINT, FILL, I, compose } from '../compose.js';
import { Scene } from '../scene.js';

const node = (id, rect, more = {}, kind = KIND.LAYER) => [{ op: OP.NODE, id, kind, ctx: 1 }, { op: OP.PROPS, id, props: {
  bounds: [0, 0, rect[2], rect[3]], position: [rect[0] + rect[2] / 2, rect[1] + rect[3] / 2], anchor: [0.5, 0.5], ...more } }];
function scene(nodes, kids, after = () => {}) {
  const s = new Scene();
  s.size = [400, 800];
  s.apply(decodeMessage(encodeMessage({ tag: TAG.SNAPSHOT, seq: 1, media: 0, display: 1, ops: [{ op: OP.CTX, ctx: 1, root: 1 },
    ...node(1, [0, 0, 400, 800]), ...nodes.flat(), ...Object.entries(kids).map(([id, k]) => ({ op: OP.KIDS, id: +id, kids: k }))] }).subarray(4)));
  for (const n of s.nodes.values()) n.flags = FLAG.DOUBLE_SIDED | FLAG.GROUP_OPACITY;
  s.says = true;   // this phone says what it drew of the soft edges, too
  after(s, id => s.nodes.get(id));
  return s;
}
const flat = items => items.flatMap(i => [i, ...(i.items ? flat(i.items) : []), ...(i.mask ? flat(i.mask) : [])]);
const said = s => { const l = compose(s, 0); return { cuts: flat(l.items).filter(i => i.t === 'quad' && i.inst[I.KIND] === FILL.CUT).length, notes: Object.keys(l.stats.unsupported).filter(k => /^(cut|faint)/.test(k)) }; };
const unsaid = n => { n.unsupported = ['contentsSurface']; };
// the scroll edge's layer: 2 in the bar 5, over the page 3
const edge = (opacity, more = () => {}) => scene([node(2, [-120, -100, 642, 286], { opacity }), node(3, [0, 0, 400, 800], { background: { space: 0, r: 1, g: 1, b: 1, a: 1 } }), node(5, [0, 0, 400, 100])],
  { 1: [3, 5], 5: [2] }, (s, at) => { unsaid(at(2)); more(s, at); });
const left = { cuts: 0, notes: ['faint host contentsSurface'] }, cut = { cuts: 1, notes: ['cut host contentsSurface'] };

test('a layer the tap cannot say is left out at 3 of 255, and cut above that', () => {
  assert.ok(FAINT * 255 < 3.05);
  assert.deepEqual(said(edge(3 / 255)), left);
  assert.deepEqual(said(edge(1 / 255)), left);
  assert.deepEqual(said(edge(3.1 / 255)), cut);
  assert.deepEqual(said(edge(1)), cut);
});

test('a phone that does not say what it drew of the soft edge under such a layer: cut as before', () => {
  assert.deepEqual(said(edge(1 / 255, s => { s.says = false; })), cut);
});

test('what counts is how faint it is in all: its own opacity times that of what it lies in', () => {
  assert.deepEqual(said(edge(0.1, (s, at) => { at(5).opacity = 0.1; })), left);
  assert.deepEqual(said(edge(0.1, (s, at) => { at(5).opacity = 0.2; })), cut);
  assert.deepEqual(said(edge(0.1, (s, at) => { at(5).opacity = 0.1; at(5).flags = FLAG.DOUBLE_SIDED; })), left, 'without a group of its own, too');
});

test('not where 3 of 255 need not stay so: a mask, a mixing rule, a filter, on it or on what it lies in', () => {
  const blend = [{ type: 'destIn', params: {} }], filter = [{ type: 'colorSaturate', params: { inputAmount: 4 } }];
  for (const id of [2, 5]) {
    assert.deepEqual(said(edge(0.01, (s, at) => { at(id).compositingFilter = blend; })).notes, ['cut host contentsSurface'], `mixing ${id}`);
    assert.deepEqual(said(edge(0.01, (s, at) => { at(id).filters = filter; })).notes, ['cut host contentsSurface'], `filter ${id}`);
    assert.deepEqual(said(edge(0.01, (s, at) => { at(id).mask = 3; })).notes, ['cut host contentsSurface'], `mask ${id}`);
  }
  assert.deepEqual(said(edge(0.01, (s, at) => { at(2).backgroundFilters = filter; })).notes, ['cut host contentsSurface']);
  assert.deepEqual(said(edge(0.01, (s, at) => { at(5).mask = 2; at(5).kids = []; at(5).background = { space: 0, r: 1, g: 0, b: 0, a: 1 }; })).notes, ['cut host contentsSurface', 'cut mask'], 'as a mask itself');
  // a sibling that mixes with it
  const s = scene([node(2, [0, 0, 300, 300], { opacity: 0.01 }), node(4, [0, 0, 300, 300], { background: { space: 0, r: 1, g: 1, b: 1, a: 1 } }), node(5, [0, 0, 400, 100])], { 1: [5], 5: [2, 4] },
    (_, at) => { unsaid(at(2)); at(4).compositingFilter = blend; });
  assert.deepEqual(said(s).notes, ['cut host contentsSurface']);
});

test('not a layer that others read, a colour brighter than white, or an opacity that is not known', () => {
  assert.deepEqual(said(edge(0.01, (s, at) => { at(2).kind = KIND.BACKDROP; })).cuts, 1);
  assert.deepEqual(said(edge(0.01, (s, at) => { at(2).kind = KIND.SDF; })).cuts, 1);
  assert.deepEqual(said(edge(0.01, (s, at) => { at(2).kind = KIND.REPLICATOR; at(2).unsupported = []; })), { cuts: 1, notes: [`cut kind ${KIND.REPLICATOR}`] }, 'copies lie over each other');
  assert.deepEqual(said(edge(0.01, (s, at) => { at(2).background = { space: 3, r: 4, g: 4, b: 4, a: 1 }; })), cut);
  assert.deepEqual(said(edge(0.01, (s, at) => { at(2).unsupported = ['contents']; at(2).contents = { type: 'image', format: IMG_FORMAT.RGBA16F, w: 1, h: 1, scale: 1, rect: [0, 0, 1, 1] }; })).cuts, 1);
  assert.deepEqual(said(edge(0.01, (s, at) => { at(2).skipped = 1; })), cut, 'an animation the tap could not send');
  assert.deepEqual(said(edge(0.01, (s, at) => { at(5).skipped = 1; })), cut);
  assert.deepEqual(said(edge(0.01, (s, at) => { at(2).unsupported = ['compositingFilter']; })).cuts, 1, 'how it mixes is not known');
});

test('sublayers fade as one picture, or it is cut; what they hold is looked at', () => {
  const nested = (more = () => {}) => scene([node(2, [0, 0, 300, 300], { opacity: 0.01 }), node(6, [0, 0, 300, 300]), node(7, [0, 0, 300, 300])], { 1: [2], 2: [6], 6: [7] }, (s, at) => { unsaid(at(2)); more(s, at); });
  assert.deepEqual(said(nested()), left);
  assert.deepEqual(said(nested((s, at) => { at(2).flags = FLAG.DOUBLE_SIDED; })), cut);
  assert.deepEqual(said(nested((s, at) => { at(7).kind = KIND.PORTAL; })), cut);
  assert.deepEqual(said(nested((s, at) => { at(7).background = { space: 2, r: 9, g: 9, b: 9, a: 1 }; })), cut);
  assert.deepEqual(said(nested((s, at) => { at(7).compositingFilter = [{ type: 'plusL', params: {} }]; })), cut);
  assert.deepEqual(said(nested((s, at) => { const many = []; for (let i = 0; i < 70; i++) { s.nodes.set(100 + i, Object.assign(Object.create(Object.getPrototypeOf(at(7))), at(7), { id: 100 + i, kids: [] })); many.push(100 + i); } at(7).kids = many; })), cut, 'too many to look through');
});

test('two of them over each other are left out only while both together are that faint', () => {
  const two = (a, b, y) => scene([node(2, [0, 0, 300, 100], { opacity: a / 255 }), node(4, [0, y, 300, 100], { opacity: b / 255 })], { 1: [2, 4] }, (s, at) => { unsaid(at(2)); unsaid(at(4)); });
  assert.equal(said(two(3, 3, 100)).cuts, 0, 'beside each other');
  assert.equal(said(two(3, 3, 99)).cuts, 1);
  assert.equal(said(two(1.5, 1.5, 0)).cuts, 0);
});
