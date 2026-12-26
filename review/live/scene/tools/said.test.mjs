// The phone's word about each glass it drew (runtime/arm-genuine-ca/scene_glass.h): the page draws just that.   node --test drawer/tools/said.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { ANIM_KIND, KIND, OP, TAG, decodeMessage, encodeMessage } from '../fls1.js';
import { FILL, I, compose, glassSaid } from '../compose.js';
import { EdgePainter } from '../glass.js';
import { Scene } from '../scene.js';
import { kit, paint, png } from './paint.mjs';

const white = { space: 0, r: 1, g: 1, b: 1, a: 1 };
const node = (id, rect, more = {}, kind = KIND.LAYER) => [{ op: OP.NODE, id, kind, ctx: 1 }, { op: OP.PROPS, id, props: {
  bounds: [0, 0, rect[2], rect[3]], position: [rect[0] + rect[2] / 2, rect[1] + rect[3] / 2], anchor: [0.5, 0.5], ...more } }];
const PILL = { inputBlurRadius: 2, inputFaceColorMatrixBlack: 0.75, inputFaceColorMatrixWhite: 1, inputFaceColorMatrixSaturation: 1, inputFaceColorMatrixFillColor: [0.1, 0.1, 0.1, 0.1, 0],
  inputRefractionOpacity: 1, inputInnerRefractionAmount: -44.8, inputInnerRefractionHeight: 14 };
// root 1 > backdrop 2 (glass, 40,100 200x56) > SDF 3 > element 5, and beside it the glass's material layer 6
function scene(said, after) {
  const s = new Scene();
  s.size = [400, 800];
  s.apply(decodeMessage(encodeMessage({ tag: TAG.SNAPSHOT, seq: 1, media: 1, display: 1, ops: [{ op: OP.CTX, ctx: 1, root: 1 }, ...node(1, [0, 0, 400, 800], { background: white }),
    ...node(2, [40, 100, 200, 56], { backdrop: { group: '', scale: 1, flags: 0 } }, KIND.BACKDROP), ...node(3, [0, 0, 200, 56], {}, KIND.SDF), ...node(5, [0, 0, 200, 56], {}, KIND.SDF_ELEMENT),
    ...node(6, [40, 100, 200, 56], {}, KIND.SDF), { op: OP.KIDS, id: 1, kids: [2, 6] }, { op: OP.KIDS, id: 2, kids: [3] }, { op: OP.KIDS, id: 3, kids: [5] }] }).subarray(4)));
  s.nodes.get(2).filters = [{ type: 'glassBackground', params: PILL }];
  s.nodes.get(6).filters = [{ type: 'vibrantColorMatrix', params: { inputColorMatrix: [1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 1, 0] } }];
  if (said) s.nodes.get(2).sdf = { shape: 'drawn', params: Object.assign(Object.create(null), said) };
  if (after) after(s);
  return s;
}
const M = [56, 0, 0, 0.75, 1, 1, 0.1, 0.1, 0.1, 0.1, 2, 1, -44.8, 14, 0.08, 24, 0, 0];
const SAID = { n: 1, s0: [60, 110, 180, 50, 25, 25, 25, 25, 1], m: M, l: [0.5, 0.5, 1, 0] };
const flat = items => items.flatMap(i => (i.t === 'group' ? [i, ...flat(i.items), ...(i.mask ? flat(i.mask) : [])] : [i]));
const cuts = l => flat(l.items).filter(i => i.t === 'quad' && i.inst[I.KIND] === FILL.CUT);
const reasons = l => Object.keys(l.stats.unsupported).filter(k => k.startsWith('cut ') && k !== 'cut kind 8').sort();   // (kind 8: the glass's material layer, cut with it)
const glassOf = l => flat(l.items).filter(i => i.t === 'glass');
const at = (s, t = 1, scale = 1) => compose(s, t, { scale, size: [400 * scale, 800 * scale] });
const first = g => [...g.plan.uniforms.subarray(0, 4)];

test('a glass is drawn where the phone says it drew it, not where its layer is', () => {
  assert.deepEqual(first(glassOf(at(scene(null)))[0]), [40, 100, 200, 56]);
  const l = at(scene(SAID));
  assert.deepEqual([first(glassOf(l)[0]), cuts(l).length, glassOf(l)[0].plan.L], [[60, 110, 180, 50], 0, 0.5]);
  assert.deepEqual(first(glassOf(at(scene(SAID), 1, 3))[0]), [180, 330, 540, 150]);
});

test('left plain by the phone: nothing of it is drawn and nothing cut, whatever its inputs say', () => {
  const l = at(scene({ n: 0 }, s => { s.nodes.get(2).filters[0].params = {}; }));
  assert.deepEqual([glassOf(l).length, cuts(l).length, l.stats.unsupported['glass left plain']], [0, 0, 1]);
});

test('a moving glass and one whose inputs animate unsaid are drawn from the word, and cut without it', () => {
  const slide = s => s.applyOp({ op: OP.ANIM, id: 2, key: 'p', anim: { kind: ANIM_KIND.BASIC, begin: 1, duration: 1, speed: 1, timeOffset: 0, repeatCount: 0, repeatDuration: 0, flags: 4, fill: 0,
    keyPath: 'position.y', from: [600], to: [0], by: null, timing: null } });
  const unsaid = s => { for (const id of [2, 6]) s.nodes.get(id).unsupported = ['anim-keypath']; };
  for (const [after, why] of [[slide, 'cut glass moving'], [unsaid, 'cut host anim-keypath']]) {
    const no = at(scene(null, after), 1.2), yes = at(scene(SAID, after), 1.2);
    assert.ok(reasons(no).includes(why), `${why}: ${reasons(no)}`);
    assert.deepEqual([glassOf(yes).length, cuts(yes).length, first(glassOf(yes)[0])], [1, 0, [60, 110, 180, 50]]);
  }
  const other = at(scene(SAID, s => { s.nodes.get(2).unsupported = ['contents']; }));   // what is not of its inputs is still told
  assert.deepEqual(reasons(other), ['cut host contents']);
});

test('the brightness goes to its goal by the clock, and the page wakes for it', () => {
  const s = scene({ ...SAID, l: [0.2, 0.65, 1, 0] });
  const L = t => { const l = at(s, t); return [+glassOf(l)[0].plan.L.toFixed(3), l.moving]; };
  assert.deepEqual([L(1), L(1.1), L(1.25), L(9)], [[0.2, true], [0.38, true], [0.65, false], [0.65, false]]);
  assert.equal(+glassSaid({ sdf: { shape: 'drawn', params: { ...SAID, l: [0.6, 0.1, 1, 0.5] } } }, 1.6, 1).L.toFixed(3), 0.42);
});

test('the tint: over all its shapes it is drawn, over some of them the shapes are told', () => {
  const t = [...Array(18).fill(0), 0.3, 0, 0.25];
  const all = at(scene({ ...SAID, t: [...t, 1] })), two = { ...SAID, n: 2, s1: [250, 110, 50, 50, 25, 25, 25, 25, 1] };
  assert.deepEqual([glassOf(all)[0].plan.uniforms[157], cuts(all).length], [0.25, 0]);
  assert.equal(cuts(at(scene({ ...two, t: [...t, 3] }))).length, 0);
  const some = at(scene({ ...two, t: [...t, 2] }));
  assert.deepEqual([cuts(some).length, some.stats.unsupported['part glass tint']], [2, 1]);
});

test('a word that is not whole, or a part no word can say, is told', () => {
  const why = p => reasons(at(scene({ ...SAID, ...p })));
  for (const p of [{ n: 9 }, { n: 1.5 }, { n: 2 }, { n: -1 }, { s0: [1, 2, 3] }, { s0: [60, 110, NaN, 50, 0, 0, 0, 0, 0] }, { s0: [60, 1e9, 180, 50, 0, 0, 0, 0, 0] }, { s0: [60, 110, -1, 50, 0, 0, 0, 0, 0] },
    { m: M.slice(1) }, { m: M.map((x, i) => (i === 4 ? 0.1 : x)) }, { l: [0.5, 2, 1, 0] }, { l: undefined }, { c: [1, 2] }, { t: [1] }]) assert.deepEqual(why(p), ['cut glass word'], JSON.stringify(p));
  assert.deepEqual([why({ odd: 1 }), why({ odd: 2 }), why({ odd: 12 })], [['cut glass shape grid'], ['cut glass material'], []]);
  assert.deepEqual(first(glassOf(at(scene(SAID, s => { s.nodes.get(2).sdf.shape = 'other'; })))[0]), [40, 100, 200, 56]);   // not this word: as without one
});

// what the phone's own code wrote (canon/stack/runner/tests/test_glass_said.py's driver: `walk 5 6 tint 2 cap luma 0.2 0.65 send 5.5`)
const WIRE = '0000014512020000000000000000001640010602808080800105647261776e07016e00000000400273300109000020410000000000005842000000000000000000000000000000000000000000000000027331010900000000000000000000000000003042000000000000000000000000000000000000803f016d0112000030420000000000004040000000000000003f000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000c3f5883f0163010400000000000000000000c94300000000017401160000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000000009a99993e000000000000803e00000040016c0104cdcc4c3e6666263f0000a0400000003f';
test('the bytes the phone writes are read here', () => {
  const m = decodeMessage(Uint8Array.from(Buffer.from(WIRE, 'hex')).subarray(4));
  const { sdf } = m.ops[0].props, g = glassSaid({ sdf }, 5.6, 2);
  assert.deepEqual([m.media, sdf.shape, g.g.shapes.length, g.g.shapes[0].x, g.g.shapes[1].cont, g.g.hh, g.g.smooth, g.g.cap[2], g.tint.over], [5.5, 'drawn', 2, 20, true, 44, 3, 804, 2]);
  assert.deepEqual([+g.L.toFixed(3), +g.g.mat.white.toFixed(3), +g.g.mat.clamp.toFixed(3)], [0.38, 0.5, 1.07]);
});

// ---- the soft edge under a bar ----------------------------------------------------------------------------------------------------------------------
// 2: the backdrop with a filter the feed has no words for
const edge = (v, more = () => {}) => scene(null, s => { const n = s.nodes.get(2); n.filters = null; n.backdrop = { group: '', scale: 0.5, flags: 0 }; n.unsupported = ['filters']; n.kids = []; s.nodes.get(1).kids = [2];
  if (v !== null) { n.sdf = { shape: 'drawn', params: v }; s.says = true; } more(n, s); });
const drops = l => flat(l.items).filter(i => i.t === 'backdrop');

test('a soft edge is drawn as the phone says it blurred it, in the backdrop\'s own pixels; without the word it is cut', () => {
  assert.deepEqual(reasons(at(edge(null))), ['cut host filters']);
  const l = at(edge({ n: 0, v: [0, 90, 402, 76, 6] }), 1, 3);
  assert.deepEqual([reasons(l), drops(l).map(d => d.soft)], [[], [{ y: 270, h: 228, sigma: 18, grid: 0.5 }]]);
  const plain = at(edge({ n: 0 }));
  assert.deepEqual([reasons(plain), drops(plain)], [[], []]);
  for (const v of [[1], [0, 0, 402, 0, 6], [0, 0, 402, 76, -1], [0, 0, 402, 76, 501], [0, 1e6, 402, 76, 6], [0, NaN, 402, 76, 6], 'x']) assert.deepEqual(reasons(at(edge({ n: 0, v }))), ['cut backdrop word'], JSON.stringify(v));
  assert.deepEqual(reasons(at(edge({ n: 0, v: [0, 90, 402, 76, 6] }, n => { n.unsupported = ['filters', 'mask']; }))), ['cut host mask']);
});

test('what lies in a soft edge\'s layer is where it blurs, and is not drawn', () => {
  const kid = (type, params) => at(edge({ n: 0, v: [0, 90, 402, 76, 6] }, (n, s) => { n.unsupported = ['+filters']; n.filters = [{ type, params }]; n.kids = [3]; Object.assign(s.nodes.get(3), { kind: KIND.LAYER, kids: [], background: { space: 0, r: 0, g: 0, b: 0, a: 1 } }); }));
  const dark = l => flat(l.items).filter(i => i.t === 'quad' && i.node && i.node.id === 3).length;
  assert.equal(dark(kid('variableBlur', { inputRadius: 1, inputSourceSublayerName: '' })), 0);
  assert.equal(dark(kid('gaussianBlur', { inputRadius: 1 })), 1, 'any other backdrop shows what it holds');
});

test('the edge\'s painter: the sample halved to the backdrop\'s pixels, three blurs of a third, two thirds and all, one shader; nothing without a surface of its own', () => {
  const log = [], obj = (what, more = {}) => { const o = { what, live: true, ...more, delete() { assert.ok(o.live, what); o.live = false; } }; log.push(o); return o; };
  const image = (w, h) => obj('image', { w, h, makeShaderOptions: (a, b, c, d, m) => obj('shade', { m, w }) });
  const surf = (w, h) => obj('surface', { w, h, getCanvas: () => ({ drawRect() {}, drawImage() {} }), makeImageSnapshot: () => image(w, h) });
  const CK = { TileMode: { Clamp: 0 }, FilterMode: { Linear: 1 }, MipmapMode: { None: 0 }, XYWHRect: (...a) => a, LTRBRect: (...a) => a, ImageFilter: { MakeBlur: x => obj('blur', { x }) },
    Paint: function () { return obj('paint', { setShader() {}, setImageFilter() {} }); }, RuntimeEffect: { Make: () => ({ makeShaderWithChildren: (u, kids) => obj('effect', { u, kids: kids.map(k => [k.w, k.m]) }) }) } };
  const drawn = [], canvas = { drawRect: r => drawn.push(r) }, paint = { setShader() {} }, soft = { y: 270, h: 228, sigma: 18, grid: 0.5 };
  assert.equal(new EdgePainter(CK).draw(canvas, soft, image(1206, 228), [0, 270, 1206, 498], [0, 270, 1206, 498], paint, { offscreen: surf }), true);
  assert.deepEqual(log.filter(o => o.what === 'blur').map(o => o.x), [3, 6, 9]);
  const [e] = log.filter(o => o.what === 'effect');
  assert.deepEqual([e.u, e.kids], [[270, 228], Array(4).fill([603, [2, 0, 0, 0, 2, 270, 0, 0, 1]])]);
  assert.deepEqual(drawn, [[0, 270, 1206, 498]]);
  assert.equal(log.filter(o => o.live).length, 1, 'only the sample, which is the caller\'s');
  assert.equal(new EdgePainter(CK).draw(canvas, soft, image(4, 4), [0, 0, 4, 4], [0, 0, 4, 4], paint, null), false);
});

const picture = (hash, w, h, more = {}) => ({ type: 'image', hash, w, h, format: 1, scale: 1, rect: [0, 0, 1, 1], center: [0, 0, 1, 1], gravity: 0, minFilter: 0, magFilter: 0, flipped: false, ...more });
// a glass whose one shape is a picture of distances: a rounded box of 180 x 50 told as one, 32 points of room on each side
const HASH = '0123456789abcdef0123456789abcdef', FAR_W = 180, FAR_H = 50;
const boxAt = (x, y) => { const qx = Math.abs(x - FAR_W / 2) - FAR_W / 2 + 25, qy = Math.abs(y - FAR_H / 2) - FAR_H / 2 + 25; return Math.hypot(Math.max(qx, 0), Math.max(qy, 0)) + Math.min(Math.max(qx, qy), 0) - 25; };
const farPicture = () => { const px = new Uint8Array(FAR_W * FAR_H * 4); for (let y = 0; y < FAR_H; y++) for (let x = 0; x < FAR_W; x++) px[(y * FAR_W + x) * 4 + 3] = Math.round(Math.min(1, Math.max(0, (32 - boxAt(x / (FAR_W - 1) * FAR_W, y / (FAR_H - 1) * FAR_H)) / 64)) * 255); return png(FAR_W, FAR_H, px); };
const far = (more = {}) => s => Object.assign(s.nodes.get(5), { sdf: { shape: 'contents', params: { zero: 32, one: -32 } }, contents: picture(HASH, FAR_W, FAR_H), unsupported: ['+shape'], bounds: [0, 0, FAR_W, FAR_H], ...more });

test('a glass whose shape is a picture of distances is drawn from it, and cut when a part of that is not said', async t => {
  const said = { ...SAID, odd: 1 }, ok = at(scene(said, far()));
  assert.deepEqual([glassOf(ok).length, reasons(ok), [...ok.images.keys()]], [1, [], [HASH]]);
  for (const more of [{ contents: null }, { sdf: { shape: 'contents', params: { zero: 32 } } }, { unsupported: ['contents'] }, { bounds: [0, 0, 0, 50] }]) assert.deepEqual(reasons(at(scene(said, far(more)))), ['cut glass shape grid']);
  const CK = await kit();
  if (!CK) return t.skip('no CanvasKit here');
  const stripes = s => Object.assign(s.nodes.get(1), { background: { space: 0, r: 0.9, g: 0.4, b: 0.2, a: 1 } });
  const a = paint(CK, scene({ ...SAID, s0: [60, 110, 180, 50, 25, 25, 25, 25, 0] }, stripes), { t: 1 }), b = paint(CK, scene(said, s => { stripes(s); far()(s); }), { t: 1, images: { [HASH]: farPicture() } });
  assert.equal(b.said.missing + b.said.cut, 0);
  let most = 0, where;
  for (let y = 90; y < 190; y += 2) for (let x = 40; x < 260; x += 2) { const d = Math.max(...a.at(x, y).map((v, i) => Math.abs(v - b.at(x, y)[i]))); if (d > most) { most = d; where = [x, y]; } }
  assert.ok(most <= 16, `a quarter of a pixel at its edge (a step of the picture), no more; the same box as numbers and as a picture: ${most} of 255 apart at ${where}`);
  assert.notDeepEqual(b.at(150, 135), b.at(10, 700));   // and it is a glass at all
});
