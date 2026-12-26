// Glass B part 2b (page only): layer filters, vibrant matrices, backdrops, destIn/sourceIn and portals.
// node --test review/live/scene/tools/glass.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { ANIM_KIND, KIND, LIMITS, OP, TAG, decodeMessage, encodeMessage } from '../fls1.js';
import { BACKDROP_SCALE_SIGMA, BLENDS, CAPTURE_VIEWS, FILL, I, PORTAL, PORTAL_REPLAYS, compose, filterFx } from '../compose.js';
import { Budget, COST } from '../budget.js';
import { Drawer, PLUS_DARKER } from '../draw.js';
import { MATCH_KEYS, Scene } from '../scene.js';

const red = { space: 0, r: 1, g: 0, b: 0, a: 1 };
const M2 = [0.5, 0, 0, 0, 0.1, 0, 0.5, 0, 0, 0.1, 0, 0, 0.5, 0, 0.1, 0, 0, 0, 1, 0];
const node = (id, rect, more = {}, kind = KIND.LAYER) => [{ op: OP.NODE, id, kind, ctx: 1 }, { op: OP.PROPS, id, props: {
  bounds: [0, 0, rect[2], rect[3]], position: [rect[0] + rect[2] / 2, rect[1] + rect[3] / 2], anchor: [0.5, 0.5], ...more } }];
// a scene: root 1 (400 x 800, red) and NODES under it as KIDS says; `after` edits nodes the test writer cannot write
function scene(nodes, kids, after) {
  const s = new Scene();
  s.size = [400, 800];
  const kidOps = Object.entries(kids).map(([id, k]) => ({ op: OP.KIDS, id: +id, kids: k }));
  s.apply(decodeMessage(encodeMessage({ tag: TAG.SNAPSHOT, seq: 1, media: 0, display: 1, ops: [{ op: OP.CTX, ctx: 1, root: 1 },
    ...node(1, [0, 0, 400, 800], { background: red }), ...nodes.flat(), ...kidOps] }).subarray(4)));
  if (after) after(s);
  return s;
}
const flat = items => items.flatMap(i => (i.t === 'group' ? [i, ...flat(i.items), ...(i.mask ? flat(i.mask) : [])] : [i]));
const cuts = l => flat(l.items).filter(i => i.t === 'quad' && i.inst[I.KIND] === FILL.CUT);
const reasons = l => Object.keys(l.stats.unsupported).filter(k => k.startsWith('cut ')).sort();
const rectOf = i => [...i.inst.subarray(I.RECT, I.RECT + 4)];
const Hof = i => [...i.inst.subarray(I.H, I.H + 9)].map(x => +x.toFixed(4));
const f32 = a => Array.from(Float32Array.from(a));   // what the wire carries

test('filterFx: blurs and colour matrices in order, vibrant only alone, anything else says why', () => {
  assert.deepEqual(filterFx([{ type: 'gaussianBlur', params: { inputRadius: 4 } }, { type: 'colorMatrix', params: { inputColorMatrix: M2 } }]),
    { steps: [{ blur: 4 }, { matrix: M2 }], vibrant: null });
  assert.deepEqual(filterFx([{ type: 'gaussianBlur', params: { inputRadius: 0 } }]), { steps: [], vibrant: null });   // does nothing
  assert.equal(filterFx([{ type: 'gaussianBlur', params: {} }]), 'filter gaussianBlur');   // CA's default radius: not known here
  assert.deepEqual(filterFx([{ type: 'vibrantColorMatrix', params: { inputColorMatrix: M2, inputBackdropAware: 1 } }]), { steps: [], vibrant: M2 });
  assert.equal(filterFx([{ type: 'vibrantColorMatrix', params: { inputColorMatrix: M2 } }, { type: 'colorMatrix', params: { inputColorMatrix: M2 } }]),
    'filter vibrantColorMatrix');
  assert.deepEqual(filterFx([{ type: 'colorSaturate', params: { inputAmount: 1 } }]), { steps: [], vibrant: null });   // identity
  assert.equal(filterFx([{ type: 'colorSaturate', params: {} }]), 'filter colorSaturate');   // CA's default amount: not known here
  const sat = filterFx([{ type: 'gaussianBlur', params: { inputRadius: 4 } }, { type: 'colorSaturate', params: { inputAmount: 1.8 } }]);
  assert.deepEqual(sat.steps[0], { blur: 4 });
  const m = sat.steps[1].matrix, grey = [0.5, 0.5, 0.5, 1], red = [1, 0, 0, 1];
  const apply = (M, c) => [0, 1, 2, 3].map(i => M[5 * i] * c[0] + M[5 * i + 1] * c[1] + M[5 * i + 2] * c[2] + M[5 * i + 3] * c[3] + M[5 * i + 4]);
  apply(m, grey).forEach((x, i) => assert.ok(Math.abs(x - grey[i]) < 1e-9, 'a grey keeps its value'));
  const out = apply(m, red);
  assert.ok(Math.abs(out[0] - (1 + 0.8 * (1 - 0.2126))) < 1e-9 && out[1] < 0 && out[3] === 1);   // more saturated; the drawer clamps
  assert.deepEqual(filterFx([{ type: 'colorBrightness', params: { inputAmount: 0.1 } }]).steps, [{ matrix: [1, 0, 0, 0, 0.1, 0, 1, 0, 0, 0.1, 0, 0, 1, 0, 0.1, 0, 0, 0, 1, 0] }]);
  assert.equal(filterFx([{ type: 'luminanceCurveMap', params: { inputValues: [0.1, 0.2, 0.7, 0.9] } }]), 'filter luminanceCurveMap');
  assert.equal(filterFx([{ type: 'gaussianBlur', params: { inputRadius: 1e9 } }]).steps[0].blur, 500);   // bounded as before
  assert.deepEqual(filterFx(null), { steps: [], vibrant: null });
  const pair = a => filterFx([{ type: 'opacityPair', params: { inputAmount: a } }]);
  assert.deepEqual([pair(0.4), pair(0), pair(1).none], [{ steps: [], vibrant: null, pair: 0.4 }, { steps: [], vibrant: null }, true]);
  assert.equal(filterFx([{ type: 'opacityPair', params: { inputAmount: 0.4 } }, { type: 'gaussianBlur', params: { inputRadius: 4 } }]), 'filter opacityPair');   // beside another: not looked at
});

test('a vibrant or colour-matrix layer is a group the drawer filters, not a cut; one it cannot filter is still cut', () => {
  const draw = filters => compose(scene([node(2, [100, 300, 200, 100], { background: red, filters })], { 1: [2] }), 0, { budget: new Budget() });
  const v = draw([{ type: 'vibrantColorMatrix', params: { inputColorMatrix: M2 } }]);
  assert.deepEqual(cuts(v), []);
  const g = v.items.find(i => i.t === 'group');
  assert.deepEqual(g.fx, { steps: [], vibrant: f32(M2), blend: null });
  const m = draw([{ type: 'colorMatrix', params: { inputColorMatrix: M2 } }]).items.find(i => i.t === 'group');
  assert.deepEqual(m.fx.steps, [{ matrix: f32(M2) }]);
  const s = draw([{ type: 'colorBrightness', params: {} }]);
  assert.deepEqual(reasons(s), ['cut filter colorBrightness']);
  assert.equal(cuts(s).length, 1);
});

test('a blurred layer: sigma in device pixels, the group grows by three sigma, and it costs more than the same group unblurred', () => {
  const draw = r => compose(scene([node(2, [100, 300, 200, 100], { background: red, opacity: 0.5, flags: 16 | 4,
    filters: [{ type: 'gaussianBlur', params: { inputRadius: r } }] }), node(3, [0, 0, 10, 10], { background: red })], { 1: [2], 2: [3] }),
  0, { scale: 2, size: [800, 1600], budget: new Budget() });
  const b = draw(5), plain = draw(0);
  const gb = b.items.find(i => i.t === 'group'), gp = plain.items.find(i => i.t === 'group');
  assert.deepEqual(gb.fx.steps, [{ blur: 10 }]);   // radius 5 points at 2 px a point
  assert.deepEqual(gb.box, [gp.box[0] - 30, gp.box[1] - 30, gp.box[2] + 30, gp.box[3] + 30]);
  assert.ok(b.stats.work > plain.stats.work);
});

test('destIn, sourceIn and plusD blend into their parent, which becomes a group; other blend modes are still cut', () => {
  const draw = type => compose(scene([node(2, [0, 0, 400, 200], { background: red }), node(3, [0, 0, 400, 200], { background: red }),
    node(4, [0, 0, 400, 100], { background: red, compositingFilter: [{ type, params: {} }] })], { 1: [2], 2: [3, 4] }), 0);
  for (const [type, mode] of Object.entries(BLENDS)) {
    const l = draw(type), parent = l.items.find(i => i.t === 'group');
    assert.ok(parent, type);
    const kid = parent.items.find(i => i.t === 'group');
    assert.equal(kid.fx.blend, mode);
    assert.deepEqual(cuts(l), []);
  }
  assert.deepEqual(reasons(draw('multiplyBlendMode')), ['cut compositingFilter multiplyBlendMode']);
  assert.equal(BLENDS.plusD, 'PlusDarker');
  assert.deepEqual(reasons(draw('plusL')), ['cut compositingFilter plusL']);
});

test('a backdrop: captureOnly draws nothing, scale blurs, its filters run on the sample, scale 0 and vibrant are cut', () => {
  const draw = (backdrop, more = {}, wrap = false) => compose(scene([
    ...(wrap ? [node(5, [0, 0, 400, 400], { opacity: 0.5, flags: 16 | 4 })] : []),
    node(2, [0, 0, 400, 100], { backdrop, ...more }, KIND.BACKDROP)], wrap ? { 1: [5], 5: [2] } : { 1: [2] }), 0, { scale: 2, size: [800, 1600] });
  const items = l => flat(l.items).filter(i => i.t === 'backdrop');
  const cap = draw({ group: 'g0123456789abcdef', scale: 0.5, flags: 1 });
  assert.deepEqual([items(cap).length, cuts(cap).length], [0, 0]);
  const half = draw({ group: '', scale: 0.5, flags: 0 });
  assert.deepEqual(items(half).map(i => [i.steps, i.inGroup, i.box]), [[[{ blur: BACKDROP_SCALE_SIGMA }], false, [0, 0, 800, 200]]]);
  const one = draw({ group: '', scale: 1, flags: 0 });
  assert.deepEqual([items(one).length, cuts(one).length], [0, 0]);   // the sample as it is: what is there already
  const blur = draw({ group: '', scale: 1, flags: 0 }, { filters: [{ type: 'gaussianBlur', params: { inputRadius: 10 } }, { type: 'colorMatrix', params: { inputColorMatrix: M2 } }] });
  assert.deepEqual(items(blur)[0].steps, [{ blur: 20 }, { matrix: f32(M2) }]);
  assert.deepEqual(reasons(draw({ group: '', scale: 0, flags: 0 })), ['cut backdrop placeholder']);
  assert.deepEqual(reasons(draw({ group: '', scale: 1, flags: 0 }, { filters: [{ type: 'vibrantColorMatrix', params: { inputColorMatrix: M2 } }] })),
    ['cut backdrop filter vibrantColorMatrix']);
  assert.equal(items(draw({ group: '', scale: 0.5, flags: 0 }, {}, true))[0].inGroup, true);
});

// ---- the drawer, against a CanvasKit that records -----------------------------------------------------------------
function recordingCK() {
  const log = [], live = new Set();
  const obj = (what, extra = {}) => { const o = { what, ...extra, delete() { live.delete(o); } }; live.add(o); return o; };
  const CK = {
    log, live,
    BlendMode: { SrcOver: 'SrcOver', DstIn: 'DstIn', SrcIn: 'SrcIn' }, TileMode: { Decal: 'Decal', Clamp: 'Clamp' },
    ClipOp: { Intersect: 'Intersect' }, FillType: { EvenOdd: 'EvenOdd' }, FilterMode: { Linear: 1 }, MipmapMode: { Linear: 1 },
    LTRBRect: (a, b, c, d) => [a, b, c, d], XYWHRect: (x, y, w, h) => [x, y, x + w, y + h], Color4f: (...c) => c,
    Paint: function () { const p = obj('paint', { alpha: 1, blend: 'SrcOver', filter: null }); p.setAlphaf = a => { p.alpha = a; };
      p.setBlendMode = m => { p.blend = m; }; p.setBlender = b => { p.blend = b.what; }; p.setImageFilter = f => { p.filter = f; }; p.setAntiAlias = () => {}; return p; },
    PathBuilder: function () { const b = { addRect() {}, addRRect() {}, moveTo() {}, lineTo() {}, close() {}, detachAndDelete: () => obj('path') }; return b; },
    ImageFilter: { MakeBlur: (x, y, t, inner) => obj('blur', { x, t, inner }), MakeColorFilter: (cf, inner) => obj('cf', { cf, inner }) },
    ColorFilter: { MakeMatrix: m => obj('matrix', { m }) },
    RuntimeEffect: { MakeForBlender: sksl => obj('effect', { sksl, makeBlender: () => obj('blender:' + sksl.length) }) },
  };
  const canvas = { save: () => log.push(['save']), restore: () => log.push(['restore']), concat() {}, clipRect() {}, clipPath() {},
    saveLayer: (p, b, back) => log.push(['saveLayer', p ? { alpha: p.alpha, blend: p.blend, filter: p.filter && p.filter.what } : null, b, back ? back.what : null]),
    drawImage: (img, x, y, p) => log.push(['drawImage', img.what, x, y, p.filter && p.filter.what]) };
  return { CK, canvas };
}
function drawer(CK, canvas, snap) {
  const d = new Drawer(CK);
  Object.assign(d, { canvas, snap, cuts: [], images: { frame: true }, cols: 100, rows: 100, grid: new Uint8Array(10000), owner: false });
  CK.live.delete(d.paint);   // the drawer's own paint lives as long as it does
  return d;
}

test('the drawer: vibrant starts from the matrix of what is below and keeps the items\' coverage; blend and steps go on the layer', () => {
  const s = scene([node(2, [100, 300, 200, 100], { background: red, filters: [{ type: 'vibrantColorMatrix', params: { inputColorMatrix: M2 } }] })], { 1: [2] });
  const g = compose(s, 0).items.find(i => i.t === 'group');
  const { CK, canvas } = recordingCK();
  drawer(CK, canvas).group({ ...g, items: [] });
  const layers = CK.log.filter(e => e[0] === 'saveLayer');
  assert.deepEqual(layers.map(e => [e[1].blend, e[3]]), [['SrcOver', 'cf'], ['DstIn', null]]);
  assert.equal(CK.live.size, 0, 'every filter and paint deleted');
  const { CK: ck2, canvas: c2 } = recordingCK();
  drawer(ck2, c2).group({ ...g, items: [], fx: { steps: [{ blur: 3 }], vibrant: null, blend: 'DstIn' } });
  assert.deepEqual(ck2.log.filter(e => e[0] === 'saveLayer').map(e => e[1]), [{ alpha: 1, blend: 'DstIn', filter: 'blur' }]);
  assert.equal(ck2.live.size, 0);
});

test('the drawer: plusD draws back through one plus-darker blender, made once and freed with the drawer', () => {
  const s = scene([node(2, [100, 300, 200, 100], { background: red, compositingFilter: [{ type: 'plusD', params: {} }] })], { 1: [2] });
  const g = flat(compose(s, 0).items).find(i => i.t === 'group' && i.fx && i.fx.blend);
  assert.equal(g.fx.blend, 'PlusDarker');
  const { CK, canvas } = recordingCK();
  const d = drawer(CK, canvas);
  d.group({ ...g, items: [] }); d.group({ ...g, items: [] });
  const blends = CK.log.filter(e => e[0] === 'saveLayer').map(e => e[1].blend);
  assert.deepEqual(blends, [`blender:${PLUS_DARKER.length}`, `blender:${PLUS_DARKER.length}`]);
  assert.equal([...CK.live].filter(o => o.what.startsWith('blender')).length, 1, 'one blender, kept');
  assert.equal([...CK.live].filter(o => o.what === 'effect').length, 0, 'the effect is freed once the blender is made');
  d.delete();
  assert.equal([...CK.live].filter(o => o.what !== 'paint').length, 0);
});

test('the drawer: a plusD blender that does not compile is asked for once, and its groups are cut from the frame (SEC-3462 FU-1)', () => {
  const s = scene([node(2, [100, 300, 200, 100], { background: red, compositingFilter: [{ type: 'plusD', params: {} }] })], { 1: [2] });
  const g = flat(compose(s, 0).items).find(i => i.t === 'group' && i.fx && i.fx.blend);
  const builds = {
    'a compile that fails (CanvasKit logs it and gives null)': CK => { CK.RuntimeEffect = { MakeForBlender: () => { CK.asked++; return null; } }; },
    'a blender that is not made': CK => { CK.RuntimeEffect = { MakeForBlender: () => { CK.asked++; return { makeBlender: () => null, delete() {} }; } }; },
    'a build without runtime effects': CK => { delete CK.RuntimeEffect; CK.asked = 1; },
  };
  for (const [why, make] of Object.entries(builds)) {
    const { CK, canvas } = recordingCK();
    CK.asked = 0;
    make(CK);
    const d = drawer(CK, canvas);
    for (let k = 0; k < 3; k++) assert.doesNotThrow(() => d.group({ ...g, items: [] }), why);
    assert.equal(CK.asked, 1, `${why}: compiled once, never again`);
    assert.deepEqual(CK.log, [], `${why}: nothing drawn, no save left open`);
    assert.equal(d.cuts.length, 3, why);
    assert.ok(d.grid.some(x => x === 1), `${why}: its cells count as cut`);
    assert.equal([...CK.live].filter(o => o.what !== 'paint').length, 0, `${why}: nothing kept`);
    assert.equal([...CK.live].length, 0, `${why}: no paint leaked`);
    d.delete();
  }
});

test('the budget charges a plusD group one pass over its box more than a destIn group (SEC-3462 FU-2)', () => {
  const work = type => {
    const list = compose(scene([node(2, [100, 300, 200, 100], { background: red, compositingFilter: [{ type, params: {} }] })], { 1: [2] }), 0);
    return { work: list.stats.work, box: flat(list.items).find(i => i.t === 'group' && i.fx && i.fx.blend).box };
  };
  const plusD = work('plusD'), destIn = work('destIn');
  assert.deepEqual(plusD.box, destIn.box);
  const [x0, y0, x1, y1] = plusD.box;
  const extra = plusD.work - destIn.work, pass = (x1 - x0) * (y1 - y0) * COST.LAYER_PIXEL;
  assert.ok(pass > 0 && Math.abs(extra - pass) < 1e-9 * pass, `${extra} vs ${pass}`);
});

test('the drawer: a backdrop in a group samples the surface through snap, and without snap is cut from the frame', () => {
  const s = scene([node(5, [0, 0, 400, 400], { opacity: 0.5, flags: 16 | 4 }), node(2, [0, 0, 400, 100], { backdrop: { group: '', scale: 0.5, flags: 0 } }, KIND.BACKDROP)],
    { 1: [5], 5: [2] });
  const b = flat(compose(s, 0).items).find(i => i.t === 'backdrop');
  const asked = [];
  const { CK, canvas } = recordingCK();
  const d = drawer(CK, canvas, r => { asked.push(r); return { what: 'snapshot', delete() {} }; });
  d.backdrop(b);
  assert.deepEqual(asked, [b.box]);
  assert.deepEqual(CK.log.filter(e => e[0] === 'drawImage'), [['drawImage', 'snapshot', b.box[0], b.box[1], 'blur']]);
  assert.equal(CK.live.size, 0);
  const { CK: ck2, canvas: c2 } = recordingCK();
  const d2 = drawer(ck2, c2, null);
  d2.backdrop(b);
  assert.equal(d2.cuts.length, 1);
  assert.ok(d2.grid.some(x => x === 1), 'its cells count as cut');
  // Snap there, but no snapshot of the box (off the surface): cut the same way, nothing drawn
  const { CK: ck4, canvas: c4 } = recordingCK();
  const d4 = drawer(ck4, c4, () => null);
  d4.backdrop(b);
  assert.equal(d4.cuts.length, 1);
  assert.ok(d4.grid.some(x => x === 1));
  assert.deepEqual(ck4.log.filter(e => e[0] === 'drawImage' || e[0] === 'saveLayer'), []);
  assert.equal(ck4.live.size, 0);
  // outside a group: the box's own snapshot, its edge going on (the device's capture ends at the bounds: MEASURED Ice Cubes'
  // alert), no layer; with no snapshot of the box, or no snap, a backdrop layer, Clamp at the screen's edge
  const top = flat(compose(scene([node(2, [0, 0, 400, 100], { backdrop: { group: '', scale: 0.5, flags: 0 } }, KIND.BACKDROP)], { 1: [2] }), 0).items).find(i => i.t === 'backdrop');
  assert.equal(top.inGroup, false);
  const asked5 = [];
  const { CK: ck5, canvas: c5 } = recordingCK();
  const d5 = drawer(ck5, c5, r => { asked5.push(r); return { what: 'snapshot', delete() {} }; });
  d5.backdrop(top);
  assert.deepEqual(asked5, [top.box]);
  assert.deepEqual(ck5.log.filter(e => e[0] === 'drawImage'), [['drawImage', 'snapshot', top.box[0], top.box[1], 'blur']]);
  assert.deepEqual(ck5.log.filter(e => e[0] === 'saveLayer'), []);
  assert.equal(d5.cuts.length, 0);
  assert.equal(ck5.live.size, 0);
  for (const sn of [null, () => null]) {
    const { CK: ck3, canvas: c3 } = recordingCK();
    const d3 = drawer(ck3, c3, sn);
    d3.backdrop(top);
    assert.deepEqual(ck3.log.filter(e => e[0] === 'saveLayer').map(e => e[3]), ['blur']);
    assert.deepEqual(ck3.log.filter(e => e[0] === 'drawImage'), []);
    assert.equal(d3.cuts.length, 0);
    assert.equal(ck3.live.size, 0);
  }
});

test('backdrop groups: a captureOnly backdrop takes its group\'s sample, and a later backdrop of the group draws it', () => {
  const G = 'g0123456789abcdef', H = 'gfedcba9876543210';
  const bd = (id, rect, backdrop) => node(id, rect, { backdrop }, KIND.BACKDROP);
  const list = (nodes, order) => compose(scene(nodes, { 1: order }), 0, { scale: 2, size: [800, 1600] });
  const pick = (l, t) => flat(l.items).filter(i => i.t === t);
  // the scroll edge: the capture under the content (3), the visible one above it at scale 0.5 and with scale 1 (no steps)
  const content = node(3, [0, 0, 400, 400], { background: red });
  for (const scale of [0.5, 1]) {
    const l = list([bd(2, [0, 0, 400, 100], { group: G, scale: 0.5, flags: 1 }), content, bd(4, [0, 0, 400, 100], { group: G, scale, flags: 0 })], [2, 3, 4]);
    assert.deepEqual(pick(l, 'capture').map(i => [i.group, i.box]), [[G, [0, 0, 800, 200]]]);
    assert.deepEqual(pick(l, 'backdrop').map(i => [i.group, i.box]), [[G, [0, 0, 800, 200]]], `scale ${scale}`);
    assert.ok(l.items.findIndex(i => i.t === 'capture') < l.items.findIndex(i => i.t === 'backdrop'), 'the capture is painted first');
  }
  // no capture before it in paint order, another group, or a capture smaller than it: it samples what is below itself
  const after = list([content, bd(4, [0, 0, 400, 100], { group: G, scale: 0.5, flags: 0 }), bd(2, [0, 0, 400, 100], { group: G, scale: 0.5, flags: 1 })], [3, 4, 2]);
  assert.deepEqual(pick(after, 'backdrop').map(i => i.group), [null]);
  const other = list([bd(2, [0, 0, 400, 100], { group: H, scale: 0.5, flags: 1 }), content, bd(4, [0, 0, 400, 100], { group: G, scale: 0.5, flags: 0 })], [2, 3, 4]);
  assert.deepEqual(pick(other, 'backdrop').map(i => i.group), [null]);
  const small = list([bd(2, [0, 0, 400, 50], { group: G, scale: 0.5, flags: 1 }), content, bd(4, [0, 0, 400, 100], { group: G, scale: 0.5, flags: 0 })], [2, 3, 4]);
  assert.deepEqual(pick(small, 'backdrop').map(i => i.group), [null]);
  const one = list([bd(2, [0, 0, 400, 100], { group: H, scale: 0.5, flags: 1 }), content, bd(4, [0, 0, 400, 100], { group: G, scale: 1, flags: 0 })], [2, 3, 4]);
  assert.deepEqual(pick(one, 'backdrop'), []);   // its own sample unchanged: what is there already
  // a captureOnly backdrop without a group name takes nothing
  assert.deepEqual(pick(list([bd(2, [0, 0, 400, 100], { group: '', scale: 0.5, flags: 1 })], [2]), 'capture'), []);
});

test('the drawer: a group\'s sample is one snapshot, drawn where it was taken, kept for the group and freed after the draw', () => {
  const G = 'g0123456789abcdef';
  const bd = (id, backdrop, rect = [0, 0, 400, 100]) => node(id, rect, { backdrop }, KIND.BACKDROP);
  const l = compose(scene([bd(2, { group: G, scale: 0.5, flags: 1 }), node(3, [0, 0, 400, 400], { background: red }),
    bd(4, { group: G, scale: 0.5, flags: 0 }), bd(5, { group: G, scale: 1, flags: 0 }, [0, 20, 400, 50])], { 1: [2, 3, 4, 5] }), 0);
  const items = l.items.filter(i => i.t === 'capture' || i.t === 'backdrop');
  assert.deepEqual(items.map(i => [i.t, i.box]), [['capture', [0, 0, 400, 100]], ['backdrop', [0, 0, 400, 100]], ['backdrop', [0, 20, 400, 70]]]);
  const { CK, canvas } = recordingCK();
  const asked = [];
  const d = drawer(CK, canvas, r => { asked.push(r); const o = { what: 'snapshot', delete() { CK.live.delete(o); } }; CK.live.add(o); return o; });
  d.items(items);
  assert.deepEqual(asked, [items[0].box], 'one snapshot, at the capture');
  assert.deepEqual(CK.log.filter(e => e[0] === 'drawImage'), [['drawImage', 'snapshot', 0, 0, 'blur'], ['drawImage', 'snapshot', 0, 0, null]]);
  assert.equal(d.cuts.length, 0);
  assert.deepEqual([...CK.live].map(o => o.what), ['snapshot'], 'kept while the draw runs');
  d.capture(items[0]);   // the group captured again (a portal's replay): the newer sample, the older one freed
  assert.deepEqual([...CK.live].map(o => o.what), ['snapshot']);
  d.releaseCaptures();
  assert.equal(CK.live.size, 0);
  // no snap: the group has no sample, and its backdrops are cut from the frame
  const { CK: ck2, canvas: c2 } = recordingCK();
  const d2 = drawer(ck2, c2, null);
  d2.items(items);
  assert.equal(d2.cuts.length, 2);
  assert.ok(d2.grid.some(x => x === 1));
  assert.deepEqual(ck2.log.filter(e => e[0] === 'drawImage' || e[0] === 'saveLayer'), []);
  d2.releaseCaptures();
  assert.equal(ck2.live.size, 0);
});

// ---- portals ---------------------------------------------------------------------------------------------------------
// root 1 > card 2 (at 100,300) > source 3 (a red 50 x 20 at 10,10 in the card, opacity 0.5); root 1 > portal 4 (full screen)
test('a capture is charged as a layer\'s pixels, clipped to the view, and the samples held in one draw are capped', () => {
  const G = 'g0123456789abcdef', H = 'gfedcba9876543210', J = 'g00000000000000ff';
  const bd = (id, rect, backdrop) => node(id, rect, { backdrop }, KIND.BACKDROP);
  const run = (nodes, order) => { const budget = new Budget(); const l = compose(scene(nodes, { 1: order }), 0, { scale: 2, size: [800, 1600], budget }); return { l, spent: budget.spent }; };
  const caps = l => flat(l.items).filter(i => i.t === 'capture');
  // the charge: a captureOnly backdrop with a group costs its box's pixels as a layer's, one without a group nothing more
  const one = run([bd(2, [0, 0, 400, 100], { group: G, scale: 0.5, flags: 1 })], [2]);
  const none = run([bd(2, [0, 0, 400, 100], { group: '', scale: 0.5, flags: 1 })], [2]);
  assert.equal(one.spent - none.spent, 800 * 200 * COST.LAYER_PIXEL);
  // the box: clipped to the view, and charged as clipped
  const big = run([bd(2, [-100, -100, 1000, 2000], { group: G, scale: 0.5, flags: 1 })], [2]);
  assert.deepEqual(caps(big.l).map(i => i.box), [[0, 0, 800, 1600]]);
  assert.equal(big.spent - run([bd(2, [-100, -100, 1000, 2000], { group: '', scale: 0.5, flags: 1 })], [2]).spent, 800 * 1600 * COST.LAYER_PIXEL);
  // a grouped backdrop drawing the sample is charged one snapshot of its box (not the two of a backdrop in a group)
  const cap = bd(2, [0, 0, 400, 100], { group: G, scale: 0.5, flags: 1 });
  const drawsIt = run([cap, bd(4, [0, 0, 400, 100], { group: G, scale: 1, flags: 0 })], [2, 4]);
  const noSample = run([cap, bd(4, [0, 0, 400, 100], { group: H, scale: 1, flags: 0 })], [2, 4]);
  assert.equal(drawsIt.spent - noSample.spent, COST.GROUP + 800 * 200 * COST.LAYER_PIXEL);
  // the cap: CAPTURE_VIEWS full views held at once draw; one more sends the draw to the whole frame
  assert.equal(CAPTURE_VIEWS, 2);
  const full = (id, group) => bd(id, [0, 0, 400, 800], { group, scale: 0.5, flags: 1 });
  const two = run([full(2, G), full(3, H)], [2, 3]);
  assert.equal(two.l.over, false);
  assert.equal(caps(two.l).length, 2);
  const three = run([full(2, G), full(3, H), full(4, J)], [2, 3, 4]);
  assert.equal(three.l.over, true);
  assert.ok(three.l.stats.unsupported.captures, 'the cap says why');
  // the same group captured again replaces its sample: not held twice
  const again = run([full(2, G), full(3, G), full(4, G), full(5, H)], [2, 3, 4, 5]);
  assert.equal(again.l.over, false);
  assert.equal(caps(again.l).length, 4);
});

test('the drawer: a snap that throws frees each sample once, and the draw frees every sample it took', () => {
  const G = 'g0123456789abcdef', H = 'gfedcba9876543210';
  const { CK, canvas } = recordingCK();
  canvas.clear = () => {};
  let n = 0;
  const snap = () => {
    if (++n === 3) throw new Error('lost context');
    const o = { what: 'snapshot', freed: false, delete() { if (o.freed) throw new Error('deleted twice'); o.freed = true; CK.live.delete(o); } };
    CK.live.add(o); return o;
  };
  const d = drawer(CK, canvas, snap);
  const list = { items: [{ t: 'capture', box: [0, 0, 10, 10], group: G }, { t: 'capture', box: [0, 0, 10, 10], group: H },
    { t: 'capture', box: [0, 0, 10, 10], group: G }], images: new Map(), stats: {} };
  assert.throws(() => d.draw(canvas, list, { prepare: () => 'all' }, [100, 100], { snap }), /lost context/);
  assert.deepEqual([...CK.live].filter(o => o.what === 'snapshot'), [], 'both samples freed once, by the draw\'s release');
  assert.equal(d.captures.size, 0);
});

function portalScene(flags, { source = 3, more = {}, extra = [], kids = {} } = {}) {
  return scene([node(2, [100, 300, 200, 100], { transform: [2, 0, 0, 0, 0, 2, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1] }),
    node(3, [10, 10, 50, 20], { background: red, opacity: 0.5 }), node(4, [0, 0, 400, 800], more, KIND.PORTAL), ...extra],
  { 1: [2, 4], 2: [3], ...kids }, s => { s.nodes.get(4).portal = { source, flags }; });
}
const reds = l => flat(l.items).filter(i => i.t === 'quad' && i.inst[I.KIND] === FILL.SOLID && rectOf(i)[2] === 50);
const ALL = PORTAL.HIDES_SOURCE | PORTAL.MATCHES_TRANSFORM | PORTAL.MATCHES_POSITION | PORTAL.BACKDROP_GROUPS;

test('a portal matching position and transform draws its source where the source is, and a hidden source only there', () => {
  const plain = compose(portalScene(PORTAL.MATCHES_TRANSFORM | PORTAL.MATCHES_POSITION), 0);
  const both = reds(plain);
  assert.equal(both.length, 2);   // in its own place and through the portal
  assert.deepEqual(Hof(both[0]), Hof(both[1]));   // the same place on the screen
  assert.equal(plain.stats.portals, 1);
  const hidden = reds(compose(portalScene(ALL), 0));
  assert.equal(hidden.length, 1);
  assert.deepEqual(Hof(hidden[0]), Hof(both[0]));
  assert.ok(Math.abs(hidden[0].inst[I.OPACITY] - 1) < 1e-6, 'drawn opaque: the portal does not match opacity');
  const op = reds(compose(portalScene(ALL | PORTAL.MATCHES_OPACITY), 0));
  assert.ok(Math.abs(op[0].inst[I.OPACITY] - 0.5) < 1e-6);
  assert.equal(op[0].inst[I.NCLIP] >= 0, true);
});

test('a portal is cut, never drawn, for any flag the page does not know or does not draw; its hidden source stays hidden', () => {
  for (const [flags, why] of [[ALL | 64, 'cut portal flags'], [ALL | 128, 'cut portal flags'], [PORTAL.HIDES_SOURCE | PORTAL.MATCHES_TRANSFORM, 'cut portal position'],
    [PORTAL.HIDES_SOURCE | PORTAL.MATCHES_POSITION, 'cut portal transform']]) {
    const l = compose(portalScene(flags), 0);
    assert.deepEqual(reasons(l), [why], `flags ${flags}`);
    assert.equal(cuts(l).length, 1);
    assert.equal(reds(l).length, 0, `flags ${flags}: the source is hidden on the device, so not drawn here either`);
  }
  // no hidesSource bit: an unknown flag still cuts the portal, and the source draws in its own place
  const l = compose(portalScene(PORTAL.MATCHES_TRANSFORM | PORTAL.MATCHES_POSITION | 64), 0);
  assert.deepEqual([reasons(l), reds(l).length], [['cut portal flags'], 1]);
  assert.deepEqual(reasons(compose(portalScene(ALL, { source: 0 }), 0)), ['cut kind 7']);
  assert.deepEqual(reasons(compose(portalScene(ALL, { source: 99 }), 0)), ['cut portal source']);
});

test('a portal whose source holds it is a cycle, replays past the cap are cut, and a portal in a portal\'s source draws', () => {
  // the portal is inside its own source (source 2 holds 4)
  const cyc = compose(scene([node(2, [0, 0, 400, 800], { background: red }), node(4, [0, 0, 100, 100], {}, KIND.PORTAL)], { 1: [2], 2: [4] },
    s => { s.nodes.get(4).portal = { source: 2, flags: ALL & ~PORTAL.HIDES_SOURCE }; }), 0);
  assert.ok(reasons(cyc).includes('cut portal cycle'));
  // hiding a source that holds its own portal: the source is never drawn, so neither is the portal
  const hid = compose(scene([node(2, [0, 0, 400, 800], { background: red }), node(4, [0, 0, 100, 100], {}, KIND.PORTAL)], { 1: [2], 2: [4] },
    s => { s.nodes.get(4).portal = { source: 2, flags: ALL }; }), 0);
  assert.deepEqual([reasons(hid), hid.stats.portals || 0], [[], 0]);
  // the source holds another portal (of node 8, beside the card): it draws in its own place and through the portal
  const nested = compose(scene([node(2, [100, 300, 200, 100], {}), node(3, [10, 10, 50, 20], { background: red }), node(4, [0, 0, 400, 800], {}, KIND.PORTAL),
    node(6, [0, 0, 10, 10], {}, KIND.PORTAL), node(8, [0, 0, 20, 20], { background: red })], { 1: [2, 4, 8], 2: [3], 3: [6] },
  s => { s.nodes.get(4).portal = { source: 3, flags: ALL & ~PORTAL.HIDES_SOURCE }; s.nodes.get(6).portal = { source: 8, flags: ALL & ~PORTAL.HIDES_SOURCE }; }), 0);
  assert.equal(nested.stats.portals, 3);   // 6 in its own place, 4, and 6 through it
  assert.deepEqual(reasons(nested), []);
  // many portals of one source: PORTAL_REPLAYS drawn, the rest cut
  const many = [], ids = [];
  for (let i = 0; i < PORTAL_REPLAYS + 5; i++) { many.push(node(100 + i, [0, 0, 400, 800], {}, KIND.PORTAL)); ids.push(100 + i); }
  const l = compose(scene([node(2, [100, 300, 200, 100], {}), node(3, [10, 10, 50, 20], { background: red }), ...many], { 1: [2, ...ids], 2: [3] },
    s => { for (const id of ids) s.nodes.get(id).portal = { source: 3, flags: ALL & ~PORTAL.HIDES_SOURCE }; }), 0, { budget: new Budget(Infinity) });
  assert.equal(l.stats.portals, PORTAL_REPLAYS);
  assert.equal(l.stats.unsupported['cut portal replays'], 5);
});

test('backdrops in a portal\'s source draw only when the portal allows backdrop groups', () => {
  const bd = node(7, [0, 0, 40, 10], { backdrop: { group: 'g0123456789abcdef', scale: 0.5, flags: 0 } }, KIND.BACKDROP);
  const without = compose(portalScene(ALL & ~PORTAL.BACKDROP_GROUPS, { extra: [bd], kids: { 2: [3], 3: [7] } }), 0);
  assert.ok(reasons(without).includes('cut backdrop in portal'));
  const withIt = compose(portalScene(ALL, { extra: [bd], kids: { 2: [3], 3: [7] } }), 0);
  assert.ok(!reasons(withIt).includes('cut backdrop in portal'));
  assert.equal(flat(withIt.items).filter(i => i.t === 'backdrop').length, 1);
});

// ---- match sources (scene.js matchSources): ids kept beside `matched`, for the glass elements compose places ------------

const matchAnim = (kind, more) => ({ kind, begin: 0, duration: 0, speed: 1, timeOffset: 0, repeatCount: 0, repeatDuration: 0,
  flags: 0, fill: 0, keyPath: '', source: 2, sourceCtx: 1, ...(kind === ANIM_KIND.MATCH_MOVE ? { points: [[0.5, 0.5]], moveFlags: 3 }
    : { keys: ['bounds', 'position'], matchFlags: 0 }), ...more });
const animOp = (s, seq, ops) => s.apply({ tag: TAG.COMMIT, seq, media: 0, ops });

test('a match animation keeps its source beside `matched`, and goes with it', () => {
  const s = scene([node(2, [10, 10, 50, 50])], { 1: [2] });
  const keys = ['bounds', 'cornerRadii'];
  animOp(s, 2, [{ op: OP.ANIM, id: 2, key: 'p', anim: matchAnim(ANIM_KIND.MATCH_PROPERTY, { source: 7, sourceCtx: 3, keys }) },
    { op: OP.ANIM, id: 2, key: 'm', anim: matchAnim(ANIM_KIND.MATCH_MOVE, { source: 8 }) }]);
  const n = s.nodes.get(2);
  assert.deepEqual([...n.matched], ['p', 'm']);
  assert.deepEqual(n.matchSources.get('p'), { kind: ANIM_KIND.MATCH_PROPERTY, source: 7, sourceCtx: 3, keyPaths: ['bounds', 'cornerRadii'], whole: false });
  assert.deepEqual(n.matchSources.get('m'), { kind: ANIM_KIND.MATCH_MOVE, source: 8, sourceCtx: 1, keyPaths: null, whole: false });
  keys.push('opacity');   // the scene holds its own frozen copy
  assert.equal(n.matchSources.get('p').keyPaths.length, 2);
  assert.ok(Object.isFrozen(n.matchSources.get('p')) && Object.isFrozen(n.matchSources.get('p').keyPaths));
  // replaced by an animation the page plays: both go; removed: both go
  animOp(s, 3, [{ op: OP.ANIM, id: 2, key: 'p', anim: { kind: ANIM_KIND.BASIC, begin: 0, duration: 1, speed: 1, timeOffset: 0, repeatCount: 0,
    repeatDuration: 0, flags: 0, fill: 0, keyPath: 'opacity', from: [1], to: [0], by: null, timing: null } }]);
  assert.equal(n.matched.has('p'), false); assert.equal(n.matchSources.has('p'), false);
  animOp(s, 4, [{ op: OP.UNANIM, id: 2, key: 'm' }]);
  assert.equal(n.matched.size, 0); assert.equal(n.matchSources.size, 0);
});

test('a match animation whose ids are not ids, or with too many key paths, is matched (cut) but has no source', () => {
  const bad = [{ source: 0 }, { source: -1 }, { source: 1.5 }, { source: NaN }, { source: '3' }, { source: 2 ** 53 },
    { sourceCtx: -1 }, { sourceCtx: 0.5 }, { sourceCtx: undefined }, { keys: Array(MATCH_KEYS + 1).fill('bounds') }, { keys: [3] },
    { keys: 'bounds' }];
  for (const more of bad) {
    const s = scene([node(2, [10, 10, 50, 50])], { 1: [2] });
    animOp(s, 2, [{ op: OP.ANIM, id: 2, key: 'k', anim: matchAnim(more.keys ? ANIM_KIND.MATCH_PROPERTY : ANIM_KIND.MATCH_MOVE, more) }]);
    const n = s.nodes.get(2);
    assert.equal(n.matched.has('k'), true, JSON.stringify(more));
    assert.equal(n.matchSources.size, 0, JSON.stringify(more));
    assert.deepEqual(reasons(compose(s, 0)), ['cut match animation']);
  }
  // context 0 is an id (the display context's)
  const s = scene([node(2, [10, 10, 50, 50])], { 1: [2] });
  animOp(s, 2, [{ op: OP.ANIM, id: 2, key: 'k', anim: matchAnim(ANIM_KIND.MATCH_MOVE, { sourceCtx: 0 }) }]);
  assert.equal(s.nodes.get(2).matchSources.get('k').sourceCtx, 0);
});

test('a node keeps at most LIMITS.animsPerNode match sources', () => {
  const s = scene([node(2, [10, 10, 50, 50])], { 1: [2] });
  animOp(s, 2, Array.from({ length: LIMITS.animsPerNode + 5 }, (_, i) => ({ op: OP.ANIM, id: 2, key: `k${i}`, anim: matchAnim(ANIM_KIND.MATCH_MOVE) })));
  const n = s.nodes.get(2);
  assert.equal(n.matchSources.size, LIMITS.animsPerNode);
  assert.equal(n.matched.size, LIMITS.animsPerNode + 5);   // every one still cuts the node
});
