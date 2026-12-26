// The pill of iOS 26's tab bar: a box that takes away what its siblings drew, a layer that follows another, shapes that draw nothing; and where a symbol
// lies in its layer.   node --test drawer/tools/hole.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { ANIM_FLAG, ANIM_KIND, KIND, OP, TAG, decodeMessage, encodeMessage } from '../fls1.js';
import { FILL, I, apply3, compose } from '../compose.js';
import { Scene, Session } from '../scene.js';
import { kit, paint, png } from './paint.mjs';

const ink = { space: 0, r: 0, g: 0, b: 0, a: 1 }, hash = c => c.repeat(32);
const node = (id, [x, y, w, h], more = {}, kind = KIND.LAYER) => [{ op: OP.NODE, id, kind, ctx: 1 }, { op: OP.PROPS, id, props: { bounds: [0, 0, w, h], position: [x + w / 2, y + h / 2], anchor: [0.5, 0.5], ...more } }];
const follow = (id, source, more = {}) => ({ op: OP.ANIM, id, key: 'm', anim: { kind: ANIM_KIND.MATCH_MOVE, begin: 0, duration: 1e30, speed: 1, timeOffset: 0, repeatCount: 0, repeatDuration: 0, flags: 0, fill: 3,
  keyPath: '', source, sourceCtx: 1, points: [[0, 0], [1, 0], [1, 1], [0, 1]], moveFlags: 31, ...more } });
function scene(nodes, kids, more = []) {
  const s = new Scene(); s.size = [400, 800];
  s.apply(decodeMessage(encodeMessage({ tag: TAG.SNAPSHOT, seq: 1, media: 0, display: 1, ops: [{ op: OP.CTX, ctx: 1, root: 1 }, ...node(1, [0, 0, 400, 800]), ...nodes.flat(),
    ...Object.entries(kids).map(([id, k]) => ({ op: OP.KIDS, id: +id, kids: k }))] }).subarray(4)));
  s.apply({ tag: TAG.COMMIT, seq: 2, media: 0, ops: more });
  return s;
}
const flat = items => items.flatMap(i => (i.items ? [i, ...flat(i.items)] : [i]));
const box = i => { const f = i.inst, H = Array.from(f.slice(I.H, I.H + 9)), [x, y, w, h] = f.slice(I.RECT, I.RECT + 4), a = apply3(H, x, y), b = apply3(H, x + w, y + h); return [a[0], a[1], b[0] - a[0], b[1] - a[1]].map(v => +v.toFixed(3)); };
const drawn = l => flat(l.items).filter(i => i.t === 'quad').map(i => [i.inst[I.KIND] === FILL.CUT ? 'cut' : 'drawn', ...box(i)]);
const wipe = { background: ink, compositingFilter: [{ type: 'destOut', params: {} }] };
// a bar 2 with icons 3 and 4, a hole 5 that follows the pill 6, and the pill over it
const bar = (icon, more = [follow(5, 6)], hole = wipe, pill = { background: ink }) => scene([node(2, [20, 700, 360, 60]), node(3, icon, { background: ink }), node(4, [200, 10, 40, 40], { background: ink }), node(5, [0, 0, 77, 54], hole),
  node(6, [104, 3, 77, 54], pill)], { 1: [2], 2: [3, 4, 5, 6] }, more);

test('what lies under the pill is left out, what lies beside it stays, and no group is made', () => {
  const l = compose(bar([110, 10, 40, 40]), 0);
  assert.deepEqual(drawn(l), [['drawn', 220, 710, 40, 40], ['drawn', 124, 703, 77, 54]]);
  assert.equal(flat(l.items).filter(i => i.t === 'group').length, 0);
});

test('what lies partly under it cannot be split: the box is the phone\'s own picture', () => {
  const l = compose(bar([80, 10, 40, 40], undefined, wipe, {}), 0);
  assert.deepEqual(drawn(l).filter(q => q[0] === 'cut').map(q => q.slice(1)), [[124, 703, 77, 54]]);
  assert.equal(l.stats.unsupported['cut hole'], 1);
});

test('only a plain opaque box is such a hole', () => {
  for (const more of [{ opacity: 0.5 }, { background: { ...ink, a: 0.5 } }]) {
    const l = compose(bar([110, 10, 40, 40], [follow(5, 6)], { ...wipe, ...more }), 0);
    assert.equal(l.stats.unsupported['cut compositingFilter destOut'], 1, JSON.stringify(more));
  }
});

test('a hole with round corners takes what lies in its curve, and what reaches out of it at a corner cannot be split', () => {
  const at = icon => { const l = compose(bar(icon, undefined, { ...wipe, corners: { radius: 27 } }, {}), 0); return [l.stats.unsupported['hole'] || 0, l.stats.unsupported['cut hole'] || 0]; };
  assert.deepEqual(at([118, 10, 49, 40]), [1, 0]);   // 14 and 7 from the corner's sides: 24 from the middle of its curve
  assert.deepEqual(at([110, 10, 60, 40]), [0, 1]);   // 6 and 7: 29
  assert.deepEqual(at([105, 4, 70, 52]), [0, 1]);
});

test('a layer that follows another by its four corners stands on it, moved and scaled as it is; any other way of following is cut', () => {
  const at = (more, pill = {}) => compose(scene([node(2, [0, 0, 77, 54], { background: ink }), node(3, [100, 100, 77, 54], pill)], { 1: [2, 3] }, [follow(2, 3, more)]), 0);
  assert.deepEqual(drawn(at({})), [['drawn', 100, 100, 77, 54]]);
  assert.deepEqual(drawn(at({}, { transform: [2, 0, 0, 0, 0, 2, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1] })), [['drawn', 61.5, 73, 154, 108]]);
  for (const more of [{ moveFlags: 3 }, { points: [[0.5, 0.5]] }, { source: 9 }, { sourceCtx: 2 }]) assert.equal(at(more).stats.unsupported['cut match animation'], 1, JSON.stringify(more));
  assert.equal(at({}, { bounds: [0, 0, 80, 54] }).stats.unsupported['cut match animation'], 1);   // another size: not looked at
});

test('a layer whose mask cannot be drawn is cut where it draws, however small the mask says it is', () => {
  const l = compose(scene([node(2, [10, 10, 100, 60], { background: ink, mask: 3 }), node(3, [0, 0, 0, 0], { unsupported: ['anim-value'] })], { 1: [2] }), 0);
  assert.deepEqual(drawn(l), [['cut', 9, 9, 102, 62]]);
  assert.equal(l.stats.unsupported['cut mask'], 1);
});

test('shapes that a filter reads draw nothing where the phone says so; any other effect is cut', () => {
  const at = shape => { const s = scene([node(2, [10, 10, 77, 54], shape ? { sdf: { shape } } : {}, KIND.SDF), node(3, [0, 0, 77, 54], {}, KIND.SDF_ELEMENT)], { 1: [2], 2: [3] }); s.says = true; return drawn(compose(s, 0)); };
  for (const none of ['output', 'glassDisplacement', 'keyFillHighlight']) assert.deepEqual(at(none), [], none);
  assert.deepEqual(at('fill'), [['cut', 10, 10, 77, 54]]);
  assert.deepEqual(at(''), [['cut', 10, 10, 77, 54]]);   // not said: it may be a fill
});

test('a layer that is nothing but a shadow without a path is the shadow of its bounds, where the phone says what it leaves out', () => {
  const glow = { shadow: { color: { ...ink, r: 1, g: 1, b: 1 }, opacity: 1, radius: 80, offset: [0, 0] } };
  const at = says => { const s = scene([node(2, [100, 100, 60, 60], glow)], { 1: [2] }); s.says = says; return compose(s, 0); };
  assert.equal(at(true).stats.cuts, 0);
  assert.equal(flat(at(true).items).filter(i => i.t === 'quad' && i.inst[I.KIND] === FILL.CUT).length, 0);
  assert.ok(flat(at(true).items).length > 0);
  assert.ok(flat(at(false).items).some(i => i.t === 'quad' && i.inst[I.KIND] === FILL.CUT || i.t !== 'quad'));
});

test('a transform that adds comes after the layer\'s own', () => {
  const s = scene([node(2, [100, 100, 40, 40], { background: ink, transform: [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 30, 0, 0, 1] })], { 1: [2] }, [{ op: OP.ANIM, id: 2, key: 'z', anim: { kind: ANIM_KIND.BASIC, begin: 0, duration: 1,
    speed: 1, timeOffset: 0, repeatCount: 0, repeatDuration: 0, flags: ANIM_FLAG.ADDITIVE, fill: 3, keyPath: 'transform', from: [2, 0, 0, 0, 0, 2, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1], to: [2, 0, 0, 0, 0, 2, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1] } }]);
  assert.deepEqual(drawn(compose(s, 0.5)), [['drawn', 140, 80, 80, 80]]);   // moved by 30, then all of it twice as large: 60 to the right
});

test('a symbol lies in its layer where the feed says; without the numbers it is cut', () => {
  const picture = { type: 'image', hash: hash('a'), w: 21, h: 36, format: 1, scale: 3, rect: [0, 0, 1, 1], center: [0, 0, 1, 1], gravity: 0, minFilter: 0, magFilter: 0, flipped: false };
  const at = more => compose(scene([node(2, [10, 10, 10, 14], { contents: picture, ...more })], { 1: [2] }), 0);
  assert.deepEqual(drawn(at({ unsupported: ['+contentsTransform'], contentsTransform: [0.7, 0, 0, 0.75, 1, 2] })), [['drawn', 11, 12, 7, 10.5]]);
  assert.deepEqual(drawn(at({ unsupported: ['+contentsTransform'] })).map(q => q[0]), ['cut']);
  assert.deepEqual(at({}).stats.unsupported['cut contents cropped'], 1);
});

// a session whose phone says its glasses: a commit at 1 s brings one, its word comes at `word`
const glass = { filters: [{ type: 'glassBackground', params: {} }] }, clock = { observe() {}, now() { return null; } };
function told(word, { says = true, more = [], picture = null } = {}) {
  const s = new Session({ clock });
  s.receive({ tag: TAG.SNAPSHOT, seq: 1, media: 0, display: 1, ops: [{ op: OP.CTX, ctx: 1, root: 1 }, ...node(1, [0, 0, 400, 800])] });
  s.scene.says = says;
  s.receive({ tag: TAG.COMMIT, seq: 2, media: 1, ops: [...node(2, [0, 0, 400, 60], glass, KIND.BACKDROP), { op: OP.KIDS, id: 1, kids: [2] }] });
  let seq = 2;
  for (const [media, ops] of more) s.receive({ tag: TAG.COMMIT, seq: ++seq, media, ops });
  if (word) s.receive({ tag: TAG.COMMIT, seq: ++seq, media: word, ops: [{ op: OP.PROPS, id: 2, props: { sdf: { shape: 'drawn', params: { n: 0 } } } }] });
  s.pictured(picture);
  return t => { s.drain(t); return s.scene.nodes.has(2); };
}

test('new glass comes into the scene with the word of what the phone drew of it, not before', () => {
  const at = told(1.005);
  assert.deepEqual([at(1), at(1.0049), at(1.005)], [false, false, true]);
  assert.equal(told(1.005, { says: false })(1), true);   // a phone that says nothing of its glasses: nothing to wait for
  const never = told(null);
  assert.deepEqual([never(1.03), never(1.036)], [false, true]);   // no word: not longer than this
  assert.equal(told(null, { picture: 1.02 })(1.01), false);   // the phone's own picture of 1.02 is here; its word may be on its way
  assert.equal(told(null, { picture: 1.02, more: [[1.03, []]] })(1.01), true);   // something later has come: the picture had none
  assert.equal(told(null, { picture: 1, more: [[1.03, []]] })(1.01), false);   // a picture of the moment itself was made before the commit
  assert.equal(told(1.2)(1), true);   // known to come much later: the phone drew it without one
  const other = at => told(null, { more: [[at, [{ op: OP.PROPS, id: 1, props: { sdf: { shape: 'drawn', params: { n: 0 } } } }]]] });
  assert.deepEqual([other(1.01)(1.0099), other(1.01)(1.01), other(1)(1.02)], [false, true, false]);   // a picture that says another glass and not this; one from before the commit says nothing of it
  assert.equal(told(null, { more: [[1.01, [{ op: OP.DROP, id: 2 }, { op: OP.KIDS, id: 1, kids: [] }]]] })(1.01), false);   // gone before it was ever drawn
});

test('a mask on its way from one path to another is drawn with the path it goes to, and told as near', () => {
  const shape = { path: hash('a'), fill: ink, stroke: { ...ink, a: 0 }, lineWidth: 1, strokeStart: 0, strokeEnd: 1, evenOdd: false, cap: 0, join: 0, miterLimit: 10, dashes: [], dashPhase: 0 };
  const at = words => { const s = scene([node(2, [50, 50, 100, 60], { background: ink }), node(3, [0, 0, 100, 60], {}, KIND.SHAPE)], { 1: [2] });
    s.paths.set(hash('a'), { verbs: [0, 1, 1, 1, 4], coords: [0, 0, 100, 0, 100, 60, 0, 60] }); s.nodes.get(2).mask = 3; Object.assign(s.nodes.get(3), { shape, unsupported: words }); return compose(s, 0); };
  const on = at(['anim-value']);
  assert.deepEqual([on.stats.unsupported['mask on its way'], on.stats.unsupported['cut mask'], on.near.length], [1, undefined, 1]);
  assert.deepEqual([at(['shapeProps']).stats.unsupported['cut mask'], at(['anim-value', 'shapeProps']).stats.unsupported['cut mask'], at(null).near.length], [1, 1, 0]);
});

test('a stand-in for a picture is told only where it is likely to be off: on what is busy, when it lies between the pixels', async t => {
  const CK = await kit();
  if (!CK) return t.skip('no CanvasKit here');
  const w = 200, h = 200, px = new Uint8Array(w * h * 4);   // the left half letters (stripes), the right half one colour
  for (let y = 0; y < h; y++) for (let x = 0; x < w; x++) { const v = x < 100 && x % 3 === 0 ? 0 : 230; px.set([v, v, v, 255], (y * w + x) * 4); }
  const name = 'ffeeddccbbaa99887766554433221100', c = { type: 'image', hash: name, w, h, format: 0, scale: 1, rect: [0, 0, 1, 1], center: [0, 0, 1, 1], gravity: 0, minFilter: 0, magFilter: 0, flipped: false };
  const near = (x, more = {}) => paint(CK, scene([node(2, [x, 100, 200, 200], { contents: c, unsupported: ['+contentsSmall'], ...more })], { 1: [2] }), { images: { [name]: png(w, h, px) } }).said.near * 400 * 800 / 1e4;
  assert.equal(near(100), 0);   // pixel on pixel: the picture itself
  const between = near(100.5);
  assert.ok(between > 1.7 && between < 2.4, `the busy half, of 4: ${between}`);
  assert.ok(near(100, { contents: { ...c, w: 600, h: 600, scale: 3 } }) > 3.9);   // not one pixel a point: the picture that place had last, nobody knows whether it still holds
});
