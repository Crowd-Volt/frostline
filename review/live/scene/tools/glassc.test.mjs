// Glass (lane C, page): a glassBackground backdrop draws the device's own glass model (glass.js) over the shapes of its SDF
// layers, each element placed where its match source is.   node --test review/live/scene/tools/glassc.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { ANIM_KIND, KIND, LIMITS, OP, TAG, decodeMessage, encodeMessage } from '../fls1.js';
import { Budget, COST } from '../budget.js';
import { FILL, I, GLASS_PARAMS, GLASS_MOVED_PT, GLASS_SETTLE_S, GLASS_PER_FRAME, compose } from '../compose.js';
import { Drawer } from '../draw.js';
import { Scene } from '../scene.js';
import { GLASS_MAX_SHAPES } from '../glass.js';

const white = { space: 0, r: 1, g: 1, b: 1, a: 1 };
const node = (id, rect, more = {}, kind = KIND.LAYER) => [{ op: OP.NODE, id, kind, ctx: 1 }, { op: OP.PROPS, id, props: {
  bounds: [0, 0, rect[2], rect[3]], position: [rect[0] + rect[2] / 2, rect[1] + rect[3] / 2], anchor: [0.5, 0.5], ...more } }];
function scene(nodes, kids, after) {
  const s = new Scene();
  s.size = [400, 800];
  const kidOps = Object.entries(kids).map(([id, k]) => ({ op: OP.KIDS, id: +id, kids: k }));
  s.apply(decodeMessage(encodeMessage({ tag: TAG.SNAPSHOT, seq: 1, media: 0, display: 1, ops: [{ op: OP.CTX, ctx: 1, root: 1 },
    ...node(1, [0, 0, 400, 800], { background: white }), ...nodes.flat(), ...kidOps] }).subarray(4)));
  if (after) after(s);
  return s;
}
const flat = items => items.flatMap(i => (i.t === 'group' ? [i, ...flat(i.items), ...(i.mask ? flat(i.mask) : [])] : [i]));
const cuts = l => flat(l.items).filter(i => i.t === 'quad' && i.inst[I.KIND] === FILL.CUT);
const reasons = l => Object.keys(l.stats.unsupported).filter(k => k.startsWith('cut ')).sort();
// this glass lies against the screen's sides and bottom, as the keyboard's does: its rim there is the device's own (compose cutGlassRim)
const onlyRim = l => { assert.equal(l.stats.unsupported['part glass rim'], 1); assert.deepEqual(cuts(l).map(c => [...c.inst.subarray(I.RECT, I.RECT + 4)].map(Math.round)),
  [[0, 520, 4, 280], [396, 520, 4, 280], [0, 796, 400, 4], [0, 774, 26, 26], [374, 774, 26, 26]]); };
const glassOf = l => flat(l.items).filter(i => i.t === 'glass');
// the keyboard's material (glass_cpu.h): black 0.45, white 0.9, fill (0.91, 0.93, 0.98) at 0.3, InnerRefractionHeight 0
const KB = { inputBlurRadius: 10, inputFaceColorMatrixBlack: 0.45, inputFaceColorMatrixWhite: 0.9, inputFaceColorMatrixSaturation: 1,
  inputFaceColorMatrixFillColor: [0.273, 0.279, 0.294, 0.3, 0], inputRefractionOpacity: 0, inputInnerRefractionHeight: 0 };
const PILL = { ...KB, inputFaceColorMatrixBlack: 0.75, inputFaceColorMatrixWhite: 1, inputFaceColorMatrixFillColor: [0.1, 0.1, 0.1, 0.1, 0],
  inputBlurRadius: 2, inputRefractionOpacity: 1, inputInnerRefractionAmount: -44.8, inputInnerRefractionHeight: 14 };
const glassFilter = params => [{ type: 'glassBackground', params }];

// root 1 > backdrop 2 (glass over 0,500 400x300) > SDF 3 > layer 4 > element 5; `el` the element's own props;
// `more` nodes and kids; `after` edits what the test writer cannot write
function glassScene({ params = KB, el = {}, more = [], kids = {}, after, elKind = KIND.SDF_ELEMENT } = {}) {
  return scene([node(2, [0, 500, 400, 300], { backdrop: { group: '', scale: 1, flags: 0 } }, KIND.BACKDROP),
    node(3, [0, 0, 400, 300], {}, KIND.SDF), node(4, [0, 0, 400, 300]), node(5, [0, 20, 400, 280], el, elKind), ...more],
  { 1: [2], 2: [3], 3: [4], 4: [5], ...kids }, s => {
    s.nodes.get(2).filters = glassFilter(params);
    s.nodes.get(3).sdf = { shape: '', params: Object.assign(Object.create(null), { smoothness: 8 }) };
    if (after) after(s);
  });
}
const matchBounds = (source, sourceCtx = 1, key = 'match-bounds') => ({ op: OP.ANIM, id: 5, key, anim: { kind: ANIM_KIND.MATCH_PROPERTY,
  begin: 0, duration: 0, speed: 1, timeOffset: 0, repeatCount: 0, repeatDuration: 0, flags: 0, fill: 0, keyPath: '', source, sourceCtx,
  keys: ['bounds', 'position'], matchFlags: 0 } });

test('a glass backdrop is one glass item over its SDF shapes, nothing of it cut but its rim along the screen; its SDF layers are not drawn again', () => {
  const l = compose(glassScene({ el: { corners: { radius: 28, masked: 3, curve: 1 } } }), 0);
  assert.deepEqual(reasons(l), []);
  onlyRim(l);
  const [g] = glassOf(l);
  assert.ok(g, 'a glass item');
  assert.equal(l.stats.glass, 1);
  // the plan: one rounded rect at 0,520 400x280, top corners 28 continuous; flat (no InnerRefractionHeight): h its short side
  const u = g.plan.uniforms;
  assert.deepEqual([...u.subarray(0, 4)], [0, 520, 400, 280]);
  assert.deepEqual([...u.subarray(32, 36)], [28, 28, 0, 0]);
  assert.equal(u[64], 1);
  assert.equal(u[72], 1);
  assert.equal(u[73], 8, 'the SDF layer smoothness');
  // flat glass takes h from the shapes' short side (glass_ca.c glass-4): 280, so it is no panel (short side > h + 4): the 0.5 grid
  assert.equal(g.plan.grid, 0.5);
  assert.deepEqual(g.box, [0, 464, 400, 800]);   // the region and the shadow's, clipped to the screen
});

test('scale: shapes, radii and smoothness in device pixels', () => {
  const l = compose(glassScene({ params: PILL, el: { corners: { radius: 10, masked: 15, curve: 0 } } }), 0, { scale: 3, size: [1200, 2400] });
  const u = glassOf(l)[0].plan.uniforms;
  assert.deepEqual([...u.subarray(0, 4)], [0, 1560, 1200, 840]);
  assert.deepEqual([...u.subarray(32, 36)], [30, 30, 30, 30]);
  assert.equal(u[73], 24);
});

test('an element takes its rect and radii from its match-bounds source, wherever the source is', () => {
  // source 6: a 200 x 60 capsule-ish card at 100,600 under root (drawn before the backdrop: root's first kid)
  const s = glassScene({ params: PILL, more: [node(6, [100, 600, 200, 60], { corners: { radius: 30, masked: 15, curve: 1 } })], kids: { 1: [6, 2] } });
  s.apply({ tag: TAG.COMMIT, seq: 2, media: 0, ops: [matchBounds(6)] });
  // in the picture of the commit that made it the phone has no glass yet, and the page is to draw again when it may
  const early = compose(s, 0);
  assert.deepEqual(reasons(early), ['cut glass moving']);
  assert.equal(early.next, GLASS_SETTLE_S);
  const l = compose(s, 1);
  assert.deepEqual(reasons(l), []);
  const u = glassOf(l)[0].plan.uniforms;
  assert.deepEqual([...u.subarray(0, 4)], [100, 600, 200, 60]);
  assert.deepEqual([...u.subarray(32, 36)], [30, 30, 30, 30]);
  // a source drawn after the backdrop is found from its ancestors (sourcePlace)
  const s2 = glassScene({ params: PILL, more: [node(6, [100, 600, 200, 60], { corners: { radius: 30, masked: 15, curve: 0 } })], kids: { 1: [2, 6] } });
  s2.apply({ tag: TAG.COMMIT, seq: 2, media: 0, ops: [matchBounds(6)] });
  assert.deepEqual([...glassOf(compose(s2, 1))[0].plan.uniforms.subarray(0, 4)], [100, 600, 200, 60]);
});

test('a missing or dangling match source cuts the glass, and nothing is drawn at 0,0', () => {
  for (const [op, why] of [[matchBounds(99), 'cut glass element source'], [matchBounds(6, 7), 'cut glass element source'],
    [matchBounds(5), 'cut glass element source'], [matchBounds(6, 1, 'match-opacity'), 'cut glass element match']]) {
    const s = glassScene({ params: PILL, more: [node(6, [100, 600, 200, 60])], kids: { 1: [6, 2] } });
    if (op.anim.keys && op.key === 'match-opacity') op.anim.keys = ['opacity'];
    s.apply({ tag: TAG.COMMIT, seq: 2, media: 0, ops: [op] });
    const l = compose(s, 0);
    assert.deepEqual(reasons(l), [why], JSON.stringify(op.anim.source));
    assert.deepEqual(glassOf(l), []);
    const c = cuts(l);
    assert.equal(c.length, 1, 'the backdrop alone: its SDF layers are not cut again');
    assert.deepEqual([...c[0].inst.subarray(I.RECT, I.RECT + 4)], [0, 0, 400, 300]);   // the backdrop's own rect, in its plane
  }
  // a source whose ids are not ids is not kept: the element is matched with no source
  const s = glassScene({ params: PILL });
  s.apply({ tag: TAG.COMMIT, seq: 2, media: 0, ops: [matchBounds(0)] });
  assert.deepEqual(reasons(compose(s, 0)), ['cut glass element match']);
  // a source in a tree this walk never placed, with no placed ancestor (its own context's root unseen)
  const s3 = glassScene({ params: PILL, more: [node(6, [100, 600, 200, 60])] });   // 6 is in no one's kids
  s3.apply({ tag: TAG.COMMIT, seq: 2, media: 0, ops: [matchBounds(6)] });
  assert.deepEqual(reasons(compose(s3, 0)), ['cut glass element source place']);
});

test('a glass the feed has only just told in full stays cut for GLASS_SETTLE_S, and the page wakes when that is over', () => {
  const s = glassScene({ params: PILL });
  s.apply({ tag: TAG.COMMIT, seq: 2, media: 1, ops: [{ op: OP.PROPS, id: 2, props: { unsupported: [] } }] });
  const at = t => { const l = compose(s, t); return [reasons(l), glassOf(l).length, l.next]; };
  assert.deepEqual(at(1.01), [['cut glass moving'], 0, 1 + GLASS_SETTLE_S]);
  assert.deepEqual(at(1.06).slice(0, 2), [[], 1]);
});

// a 1 s linear slide of `id`'s position from `dy` points below its model place back to it
const slide = (id, model, dy) => ({ op: OP.ANIM, id, key: 'slide', anim: { kind: ANIM_KIND.BASIC, begin: 0, duration: 1, speed: 1, timeOffset: 0,
  repeatCount: 0, repeatDuration: 0, flags: 0, fill: 0, keyPath: 'position', from: [model[0], model[1] + dy], to: model, by: null, timing: null } });

test('a glass an animation carries more than GLASS_MOVED_PT from its model place is cut (glass moving); nearer, it draws', () => {
  assert.equal(GLASS_MOVED_PT, 3);
  const at = (s, t) => { const l = compose(s, t); return [reasons(l), glassOf(l).length]; };
  // the backdrop's own slide: 20 pt out at 0, 10 at 0.5, 3.5 at 0.825 (cut); 2.5 at 0.875, 2 at 0.9 (drawn); over at 2
  const own = glassScene({ more: [slide(2, [200, 650], 20)] });
  for (const t of [0, 0.5, 0.825]) assert.deepEqual(at(own, t), [['cut glass moving'], 0], `t ${t}`);
  for (const t of [0.875, 0.9, 2]) assert.deepEqual(at(own, t), [[], 1], `t ${t}`);
  // cut: the backdrop's rect from the frame, its SDF layers with it (not drawn again)
  const l = compose(own, 0);
  assert.equal(cuts(l).length, 1);
  assert.deepEqual(flat(l.items).filter(i => i.t === 'quad' && i.inst[I.KIND] !== FILL.CUT && i.inst[I.KIND] !== FILL.SOLID), []);
  // an ancestor's slide (the root's) moves it as much
  const root = glassScene({ more: [slide(1, [200, 400], 20)] });
  assert.deepEqual(at(root, 0.5), [['cut glass moving'], 0]);
  assert.deepEqual(at(root, 0.9), [[], 1]);
  // and across a host link: root 1 > link 6 (hosting context 2) ; context 2's root 7 > the backdrop; the link slides
  const linked = moving => glassScene({ kids: { 1: [6], 7: [2] }, more: [
    { op: OP.CTX, ctx: 2, root: 7 }, node(6, [0, 0, 400, 800], { hostContext: 2 }, KIND.HOST_LINK), node(7, [0, 0, 400, 800]),
    ...(moving ? [slide(6, [200, 400], 20)] : [])] });
  assert.deepEqual(at(linked(false), 0.5), [[], 1]);
  assert.deepEqual(at(linked(true), 0.5), [['cut glass moving'], 0]);
  assert.deepEqual(at(linked(true), 0.9), [[], 1]);
  // an animation that moves nothing (opacity) on an ancestor leaves it drawn; under it, the root's slide still counts (the walk
  // starts at the highest animated ancestor, not the nearest)
  const fadeOp = id => ({ op: OP.ANIM, id, key: 'fade', anim: { ...slide(id, [0, 0], 0).anim, keyPath: 'opacity', from: [0.9], to: [1] } });
  const fade = more => glassScene({ kids: { 1: [8], 8: [2] }, more: [node(8, [0, 0, 400, 800]), fadeOp(8), ...more] });
  assert.deepEqual(at(fade([]), 0.5), [[], 1]);
  assert.deepEqual(at(fade([slide(1, [200, 400], 20)]), 0.5), [['cut glass moving'], 0]);
});

// A fanned-out tree: 100 glass backdrops share one SDF layer whose 16384 kids are all A, A's all B, B's all A.
// Before, each glass walked it uncharged (10.4 s for 1,688 of the budget); now every node walked is charged with its kid list
// before it is read, so the budget runs out and the frame goes to the device's picture, in milliseconds
test('a fanned-out tree shared by many glasses is charged as it is walked: the budget ends it, not the watchdog', () => {
  const N = 100, F = LIMITS.kids, bd = Array.from({ length: N }, (_, i) => 100 + i);
  const s = scene([...bd.map(id => node(id, [0, 500, 400, 300], { backdrop: { group: '', scale: 1, flags: 0 } }, KIND.BACKDROP)),
    node(2, [0, 0, 400, 300], {}, KIND.SDF), node(3, [0, 0, 10, 10]), node(4, [0, 0, 10, 10])],
  { 1: bd, ...Object.fromEntries(bd.map(id => [id, [2]])), 2: Array(F).fill(3), 3: Array(F).fill(4), 4: Array(F).fill(3) }, sc => {
    for (const id of bd) sc.nodes.get(id).filters = glassFilter(KB);
    sc.nodes.get(2).sdf = { shape: '', params: Object.assign(Object.create(null), { smoothness: 8 }) };
  });
  const budget = new Budget(), t0 = performance.now();
  const l = compose(s, 0, { budget });
  const ms = performance.now() - t0;
  assert.ok(budget.spent >= COST.LIST * F * 64, `charged ${budget.spent}: one glass's 64 nodes, each with its 16384 kids`);
  assert.deepEqual(reasons(l), ['cut glass tree']);
  assert.equal(glassOf(l).length, 0);
  assert.equal(l.items.length, 1, 'over the budget: the whole frame from the device');
  assert.ok(ms < 3000, `${ms} ms`);   // MEASURED 9 ms here (the uncharged walk: 10.4 s)
  // the backdrop's own kid list is charged too: 16384 times one SDF layer with no kids
  const b2 = new Budget();
  const l2 = compose(scene([node(100, [0, 500, 400, 300], { backdrop: { group: '', scale: 1, flags: 0 } }, KIND.BACKDROP),
    node(2, [0, 0, 400, 300], {}, KIND.SDF)], { 1: [100], 100: Array(F).fill(2) }, sc => {
    sc.nodes.get(100).filters = glassFilter(KB);
    sc.nodes.get(2).sdf = { shape: '', params: Object.assign(Object.create(null), { smoothness: 8 }) };
  }), 0, { budget: b2 });
  assert.deepEqual(reasons(l2), ['cut glass tree']);
  assert.ok(b2.spent >= COST.LIST * F, `charged ${b2.spent}`);
});

test('a glass walks at most 64 nodes and GLASS_DEPTH levels: past either, its shapes are not found', () => {
  // 70 empty layers beside the element's layer under the SDF layer: past 64 nodes, the glass is cut (glass tree)
  const wide = glassScene({ more: Array.from({ length: 70 }, (_, i) => node(200 + i, [0, 0, 10, 10])),
    kids: { 3: [...Array.from({ length: 70 }, (_, i) => 200 + i), 4] } });
  assert.deepEqual(reasons(compose(wide, 0)), ['cut glass tree']);
  assert.deepEqual(reasons(compose(glassScene({ more: Array.from({ length: 50 }, (_, i) => node(200 + i, [0, 0, 10, 10])),
    kids: { 3: [...Array.from({ length: 50 }, (_, i) => 200 + i), 4] } }), 0)), [], 'within 64 nodes it draws');
  // the element under a chain of layers: found within GLASS_DEPTH (8) levels, not past it
  const chain = n => glassScene({ more: Array.from({ length: n }, (_, i) => node(300 + i, [0, 0, 400, 300])),
    kids: { 3: [300], ...Object.fromEntries(Array.from({ length: n }, (_, i) => [300 + i, [i + 1 < n ? 301 + i : 4]])) } });
  assert.equal(glassOf(compose(chain(4), 0)).length, 1);
  assert.deepEqual(reasons(compose(chain(8), 0)), ['cut glass no shapes']);
});

test('a shape whose numbers pass float32 once scaled gives the frame up (a number that is none), never a glass of Infinity', () => {
  const l = compose(glassScene({ el: { bounds: [0, 0, 2e38, 280] } }), 0, { scale: 3, size: [1200, 2400] });
  assert.equal(glassOf(l).length, 0);
  assert.ok(l.stats.unsupported['a number that is none'], JSON.stringify(Object.keys(l.stats.unsupported)));
  assert.equal(l.items.length, 1, 'the whole frame from the device');
  assert.equal(glassOf(compose(glassScene({ el: { bounds: [0, 0, 2e30, 280] } }), 0, { scale: 3, size: [1200, 2400] })).length, 1);
});

test('at most GLASS_PER_FRAME glasses are drawn in one compose; past that each is cut (glass cap)', () => {
  // n glasses, each its own backdrop > SDF > element, 40 pt apart down the screen
  const many = n => {
    const nodes = [], kids = { 1: [] };
    for (let i = 0; i < n; i++) {
      const b = 1000 + 3 * i, sdf = b + 1, el = b + 2;
      nodes.push(node(b, [0, 40 * i, 400, 30], { backdrop: { group: '', scale: 1, flags: 0 } }, KIND.BACKDROP),
        node(sdf, [0, 0, 400, 30], {}, KIND.SDF), node(el, [10, 0, 380, 30], {}, KIND.SDF_ELEMENT));
      kids[1].push(b); kids[b] = [sdf]; kids[sdf] = [el];
    }
    return scene(nodes, kids, sc => {
      for (let i = 0; i < n; i++) {
        sc.nodes.get(1000 + 3 * i).filters = glassFilter(KB);
        sc.nodes.get(1001 + 3 * i).sdf = { shape: '', params: Object.assign(Object.create(null), { smoothness: 8 }) };
      }
    });
  };
  const at = compose(many(GLASS_PER_FRAME), 0);
  assert.deepEqual([glassOf(at).length, reasons(at)], [GLASS_PER_FRAME, []]);
  const past = compose(many(GLASS_PER_FRAME + 2), 0);
  assert.deepEqual([glassOf(past).length, reasons(past)], [GLASS_PER_FRAME, ['cut glass cap']]);
  assert.equal(cuts(past).length, 2);
});

test('the glass is cut, saying why, for inputs it cannot draw', () => {
  const why = o => reasons(compose(glassScene(o), 0));
  assert.deepEqual(why({ params: { ...KB, inputFaceColorMatrixWhite: 0.4 } }), ['cut glass material']);
  assert.deepEqual(why({ params: { ...KB, inputFaceColorMatrixBlack: NaN } }), ['cut glass material']);
  assert.deepEqual(why({ params: { ...KB, inputBlurRadius: -501 } }), ['cut glass blur']);
  assert.deepEqual(why({ params: { ...KB, inputBlurRadius: 1e6 } }), ['cut glass blur']);
  assert.deepEqual(why({ params: { ...KB, inputBlurRadius: -0.02 } }), []);   // a spring's overshoot: sigma clamps, as on the device
  const { inputFaceColorMatrixFillColor: _f, ...noFill } = KB;
  assert.deepEqual(why({ params: noFill }), []);   // no fill set: zeros, as glass_ca's hint material holds
  assert.deepEqual(why({ params: { ...KB, inputFaceColorMatrixFillColor: [1, 1, 1, 1] } }), ['cut glass fill']);   // 4: not the tree's form
  assert.deepEqual(why({ params: { ...KB, inputFaceColorMatrixFillColor: [0.3, 0.3, 0.6, 0.3, 0] } }), ['cut glass fill']);   // b past a
  assert.deepEqual(why({ params: { ...KB, inputFaceColorMatrixFillColor: [0.3, 0.3, 0.3, 0.3, 1] } }), ['cut glass fill']);   // a 5th not 0
  assert.deepEqual(why({ after: s => { s.nodes.get(2).filters.push({ type: 'gaussianBlur', params: { inputRadius: 3 } }); } }), ['cut glass filters']);
  assert.deepEqual(why({ more: [node(7, [0, 0, 10, 10])], kids: { 2: [3, 7] } }), ['cut glass backdrop kid']);
  assert.deepEqual(why({ more: [node(7, [0, 0, 10, 10], {}, KIND.SHAPE)], kids: { 4: [5, 7] } }), ['cut glass kind 2']);
  assert.deepEqual(why({ el: { transform: [0, 1, 0, 0, -1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1] } }), ['cut glass element transform']);
  const many = Array.from({ length: GLASS_MAX_SHAPES + 1 }, (_, i) => node(10 + i, [0, 30 * i, 40, 20], {}, KIND.SDF_ELEMENT));
  assert.deepEqual(why({ more: many, kids: { 4: many.map((_, i) => 10 + i) } }), ['cut glass shapes']);
  assert.deepEqual(why({ el: { bounds: [0, 0, 0, 0] } }), ['cut glass no shapes']);   // a shape of no size is none
  // an element parked far off the screen is not a shape (gh_elements), the others are
  const parked = [node(10, [-4080, 20, 100, 40], {}, KIND.SDF_ELEMENT)];
  const l = compose(glassScene({ more: parked, kids: { 4: [5, 10] } }), 0);
  assert.equal(glassOf(l)[0].plan.uniforms[72], 1);
});

test('GLASS_PARAMS are the names glass_hint.m reads (the P line)', () => {
  assert.deepEqual(Object.values(GLASS_PARAMS).sort(), ['inputBlurRadius', 'inputClamp', 'inputFaceColorMatrixBlack',
    'inputFaceColorMatrixFillColor', 'inputFaceColorMatrixSaturation', 'inputFaceColorMatrixWhite', 'inputInnerRefractionAmount',
    'inputInnerRefractionHeight', 'inputRefractionOpacity', 'inputSDRHoldingToneWhite', 'inputSDRShadowOpacity', 'inputShadowRadius']);
});

// ---- the drawer ----------------------------------------------------------------------------------------------------------
function recordingCK() {
  const log = [], live = new Set();
  const obj = (what, extra = {}) => { const o = { what, ...extra, delete() { live.delete(o); } }; live.add(o); return o; };
  const surf = (w, h) => obj('surface', { w, h, getCanvas: () => ({ drawRect: (r, p) => log.push(['grid', w, h, p.shader.what, p.shader.kids]) }),
    makeImageSnapshot: () => obj('image', { w, h, makeShaderOptions: () => obj('imageShader') }) });
  const CK = {
    log, live, surf,
    BlendMode: { Src: 'Src', SrcOver: 'SrcOver' }, TileMode: { Clamp: 'Clamp' }, FilterMode: { Linear: 1 }, MipmapMode: { None: 0 },
    ClipOp: { Intersect: 'Intersect' }, LTRBRect: (a, b, c, d) => [a, b, c, d], XYWHRect: (x, y, w, h) => [x, y, x + w, y + h],
    Paint: function () { const p = obj('paint'); p.setShader = sh => { p.shader = sh; }; p.setBlendMode = m => { p.blend = m; };
      p.setImageFilter = f => { p.filter = f; }; p.setAntiAlias = () => {}; return p; },
    RuntimeEffect: { Make: () => obj('effect', { makeShaderWithChildren: (u, kids) => obj('glassShader', { u, kids: kids.length }) }) },
  };
  const canvas = { save: () => log.push(['save']), restore: () => log.push(['restore']), concat() {}, clipRect() {}, clipPath() {},
    drawRect: (r, p) => log.push(['draw', r, p.blend, p.shader && p.shader.what]) };
  return { CK, canvas };
}
function drawer(CK, canvas, snap) {
  const d = new Drawer(CK);
  Object.assign(d, { canvas, snap, cuts: [], images: { frame: true }, cols: 200, rows: 400, grid: new Uint8Array(80000), owner: false });
  CK.live.delete(d.paint);
  return d;
}

test('the drawer: glass snapshots the box and region, builds its grids on offscreen surfaces, draws the shader with Src', () => {
  const g = glassOf(compose(glassScene({ params: PILL, el: { corners: { radius: 20, masked: 15, curve: 0 } } }), 0))[0];
  const { CK, canvas } = recordingCK();
  const asked = [];
  const image = r => { const s = CK.surf(r[2] - r[0], r[3] - r[1]), im = s.makeImageSnapshot(); s.delete(); return im; };
  const snap = Object.assign(r => { asked.push(r); return image(r); }, { offscreen: (w, h) => CK.surf(w, h) });
  const d = drawer(CK, canvas, snap);
  d.glass(g);
  assert.deepEqual(asked, [g.box, g.plan.region]);
  const draws = CK.log.filter(e => e[0] === 'draw');
  assert.deepEqual(draws, [['draw', g.box, 'Src', 'glassShader']]);
  // the average, the blur's levels (one picture read each) and the picture read between them (the seven levels and the distances)
  const levels = CK.log.filter(e => e[0] === 'grid' && e[4] === 1).map(e => e.slice(1, 3)), wide = CK.log.filter(e => e[0] === 'grid' && e[4] === 8);
  const w = g.plan.region[2] - g.plan.region[0], h = g.plan.region[3] - g.plan.region[1], over = n => [Math.ceil(w / n), Math.ceil(h / n)];
  assert.deepEqual(levels, Array.from({ length: g.plan.levels[1] }, (_, i) => over(4 << i)));
  assert.deepEqual(wide.map(e => e.slice(1, 3)), [over(2 << g.plan.levels[0])]);
  assert.equal(d.cuts.length, 0);
  const effect = [...CK.live].filter(o => o.what === 'effect');
  assert.equal(effect.length, 3, 'the compiled programs live with the drawer');
  assert.equal(CK.live.size, 3, 'everything else deleted');
});

test('the drawer: glass without snap, without offscreen, or with a shader CanvasKit refuses is cut from the frame', () => {
  const g = glassOf(compose(glassScene({ params: PILL, el: { corners: { radius: 20, masked: 15, curve: 0 } } }), 0))[0];
  for (const kind of ['nosnap', 'nooff', 'noeffect', 'nosnapshot']) {
    const { CK, canvas } = recordingCK();
    if (kind === 'noeffect') CK.RuntimeEffect.Make = () => { throw new Error('sksl'); };
    const image = r => { const s = CK.surf(r[2] - r[0], r[3] - r[1]), im = s.makeImageSnapshot(); s.delete(); return im; };
    const snap = kind === 'nosnap' ? null : Object.assign(r => (kind === 'nosnapshot' ? null : image(r)),
      kind === 'nooff' ? {} : { offscreen: (w, h) => CK.surf(w, h) });
    const d = drawer(CK, canvas, snap);
    d.glass(g);
    assert.equal(d.cuts.length, 1, kind);
    assert.ok(d.grid.some(x => x === 1), kind);
    assert.deepEqual(CK.log.filter(e => e[0] === 'draw'), [], kind);
    assert.equal([...CK.live].filter(o => o.what !== 'effect').length, 0, kind);
  }
});

// Bluesky's keyboard (MEASURED tree, fd-bluesky-t1): beside the backdrop an SDF layer with one vibrantColorMatrix, holding
// only a portal of the glass's own shapes. glass_hint gh_tint: plain, UIKit's material (the model leaves it out); aware, the tint.
const MAT20 = [1.2024, -1.0014, -0.101, 0, 0.9, -0.2976, 0.4987, -0.1011, 0, 0.9, -0.2977, -1.0012, 1.3989, 0, 0.9, 0, 0, 0, 1, 0];
function withSibling({ aware = 0, opacity = 1, sibMore = {}, portalSource = 4, extra } = {}) {
  return glassScene({ params: PILL, el: { corners: { radius: 10, masked: 15, curve: 0 } },
    more: [node(11, [0, 500, 400, 300], { opacity, ...sibMore }, KIND.SDF), node(12, [0, 0, 400, 0], {}, KIND.PORTAL)],
    kids: { 1: [2, 11], 11: [12] }, after: s => {
      const p = Object.assign(Object.create(null), { inputColorMatrix: MAT20, inputClamp: 1, inputClampPreserveHue: 0 });
      if (aware) p.inputBackdropAware = 1;
      s.nodes.get(11).filters = [{ type: 'vibrantColorMatrix', params: p }];
      s.nodes.get(11).sdf = { shape: '', params: Object.create(null) };
      s.nodes.get(12).portal = { source: portalSource, flags: 0 };
      if (extra) extra(s);
    } });
}

test('a plain material layer beside the glass draws nothing: the glass alone, no tint', () => {
  const l = compose(withSibling(), 0);
  assert.deepEqual(reasons(l), []);
  onlyRim(l);
  const [g] = glassOf(l);
  assert.equal(g.plan.uniforms[157], 0, 'no tint');
});

test('a backdrop-aware material layer is the tint, over the glass at its opacity times the alpha term', () => {
  const l = compose(withSibling({ aware: 1, opacity: 0.5 }), 0);
  assert.deepEqual(reasons(l), []);
  onlyRim(l);
  const u = glassOf(l)[0].plan.uniforms;
  assert.deepEqual([...u.subarray(142, 146)].map(x => +x.toFixed(4)), [1.2024, -1.0014, -0.101, 0.9]);
  assert.deepEqual([...u.subarray(154, 158)].map(x => +x.toFixed(4)), [0, 0, 0, 0.5]);
});

test('a material layer with anything of its own is not taken by the glass: it is drawn, or cut, on its own', () => {
  for (const o of [{ sibMore: { background: white } }, { portalSource: 1 },
    { extra: s => { s.nodes.get(11).filters.push({ type: 'colorSaturate', params: Object.assign(Object.create(null), { inputAmount: 1 }) }); } }]) {
    const l = compose(withSibling(o), 0);
    assert.equal(glassOf(l).length, 1);
    assert.ok(reasons(l).length > 0, JSON.stringify([Object.keys(o), l.stats.unsupported]));   // the layer is cut by its own reason
    assert.equal(glassOf(l)[0].plan.uniforms[157], 0);
  }
});

test('a glass is cut, with its shadow, while commits move it or a layer above it, and drawn again once they stop', () => {
  const s = glassScene({ params: { ...KB, inputShadowRadius: 24, inputSDRShadowOpacity: 0.2 } }), say = (media, y) => s.apply({ tag: TAG.COMMIT, seq: 2, media, ops: [{ op: OP.PROPS, id: 1, props: { position: [200, 400 + y] } }] });
  assert.equal(glassOf(compose(s, 0)).length, 1);
  say(1, 5);
  const l = compose(s, 1.01);
  assert.deepEqual([glassOf(l).length, reasons(l), l.stats.unsupported['part glass shadow']], [0, ['cut glass moving'], 1]);
  assert.equal(glassOf(compose(s, 1.1)).length, 1);
});

test('a glass whose inputs spring below 0 as it goes is told with its shade; one with no shadow at all takes none', () => {
  const of = p => compose(glassScene({ params: { ...KB, ...p } }), 0);
  const going = of({ inputShadowRadius: -0.02, inputSDRShadowOpacity: -0.0001 });
  assert.deepEqual([glassOf(going).length, reasons(going), going.stats.unsupported['part glass shadow']], [0, ['cut glass inputs'], 1]);
  const none = of({ inputShadowRadius: 0, inputSDRShadowOpacity: 0 });
  assert.deepEqual([glassOf(none).length, none.stats.unsupported['part glass shadow']], [1, undefined]);
});
