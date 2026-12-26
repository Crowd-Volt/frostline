// Portals, cycles and hostile scenes, with a fuzz probe. This file imports only what main's compose.js
// exported before glass B part 2b, so each test runs on main too and fails there for what it checks, not for an import.
// node --test review/live/scene/tools/portal.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { FLAG, KIND, OP, TAG, decodeMessage, encodeMessage } from '../fls1.js';
import { CUTS, FILL, I, PORTALS_DEEP, compose } from '../compose.js';
import { Budget } from '../budget.js';
import { Scene } from '../scene.js';
import { kit, paint } from './paint.mjs';

// FLS1 group 27's flags, as numbers (docs/scene/FLS1.md): 1 hidesSourceLayer, 4 matchesTransform, 8 matchesPosition
const HIDES = 1, TRANSFORM = 4, POSITION = 8;
const red = { space: 0, r: 1, g: 0, b: 0, a: 1 };
const node = (id, rect, more = {}, kind = KIND.LAYER) => [{ op: OP.NODE, id, kind, ctx: 1 }, { op: OP.PROPS, id, props: {
  bounds: [0, 0, rect[2], rect[3]], position: [rect[0] + rect[2] / 2, rect[1] + rect[3] / 2], anchor: [0.5, 0.5], ...more } }];
function scene(nodes, kids, after) {
  const s = new Scene();
  s.size = [400, 800];
  const kidOps = Object.entries(kids).map(([id, k]) => ({ op: OP.KIDS, id: +id, kids: k }));
  s.apply(decodeMessage(encodeMessage({ tag: TAG.SNAPSHOT, seq: 1, media: 0, display: 1, ops: [{ op: OP.CTX, ctx: 1, root: 1 },
    ...node(1, [0, 0, 400, 800]), ...nodes.flat(), ...kidOps] }).subarray(4)));
  if (after) after(s);
  return s;
}
const reasons = l => Object.keys(l.stats.unsupported).filter(k => k.startsWith('cut ')).sort();
const reds = l => l.items.filter(i => i.t === 'quad' && i.inst[I.KIND] === FILL.SOLID && i.inst[I.RECT + 2] === 50);
// root 1 > card 2 (at 100,300) > source 3 (a red 50 x 20); root 1 > portal 4 (full screen) naming SOURCE
const portalScene = (flags, source = 3) => scene([node(2, [100, 300, 200, 100]), node(3, [10, 10, 50, 20], { background: red }),
  node(4, [0, 0, 400, 800], {}, KIND.PORTAL)], { 1: [2, 4], 2: [3] }, s => { s.nodes.get(4).portal = { source, flags }; });

test('a portal matching position and transform draws its source a second time, where the source is', () => {
  const l = compose(portalScene(TRANSFORM | POSITION), 0);
  assert.deepEqual(reasons(l), []);
  assert.equal(l.stats.portals, 1);
  assert.equal(reds(l).length, 2);   // main cut every portal: one red, and 'cut kind 7'
});

test('what a portal lays over its source is drawn, and a word this page does not know cuts the portal', () => {
  // the portal (0, 0, 100, 60) shows card 2 (200 x 100, at 100, 300) in its middle: its red at 10, 10 of the card
  const at = over => { const s = scene([node(2, [100, 300, 200, 100]), node(3, [10, 10, 50, 20], { background: red }), node(4, [0, 0, 100, 60], {
    unsupported: ['+overrides'], filters2: [{ type: 'portalOverrides', params: over }] }, KIND.PORTAL)], { 1: [2, 4], 2: [3] }, s => { s.nodes.get(4).portal = { source: 2, flags: HIDES }; });
    s.says = true; const l = compose(s, 0); return reasons(l).length ? reasons(l) : reds(l).map(i => { const H = i.inst.subarray(I.H, I.H + 9), [x, y, w, h] = i.inst.subarray(I.RECT, I.RECT + 4);
      return [H[0] * x + H[2], H[4] * y + H[5], H[0] * w, H[4] * h].map(v => Math.round(v * 1000) / 1000); })[0]; };
  assert.deepEqual(at({ transform_scale: 0.5 }), [5, 10, 25, 10]);
  assert.deepEqual(at({ transform: [1.2, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1] }), [-58, -10, 60, 20]);
  assert.deepEqual(at({ position: [100, 50], opacity: 1 }), [10, 10, 50, 20]);
  // what UIKit's zoom into a picture lays over: nothing of the layer's own but what it holds (the fifth number of a colour is its headroom)
  assert.deepEqual(at({ cornerRadius: 0, masksToBounds: 0, shadowOpacity: 0, borderWidth: 0, backgroundColor: [0, 0, 0, 0, 1] }), [-40, -10, 50, 20]);
  assert.deepEqual(at({ backgroundColor: [0, 0, 0, 0] }), ['cut host +overrides']);
  assert.deepEqual(at({ transform_rotation_z: 1 }), ['cut host +overrides']);
  assert.deepEqual(at({ transform_scale: [0.5, 0.5] }), ['cut host +overrides']);
});

test('a portal naming itself is cut, and the rest of the tile draws', () => {
  const l = compose(portalScene(TRANSFORM | POSITION, 4), 0);
  assert.deepEqual(reasons(l), ['cut portal source']);
  assert.equal(l.over, false);
  assert.equal(reds(l).length, 1);
  // with hidesSourceLayer it hides itself, as on the device: neither drawn nor cut
  const hid = compose(portalScene(TRANSFORM | POSITION | HIDES, 4), 0);
  assert.deepEqual([reasons(hid), hid.stats.unsupported['portal source hidden'], hid.over, reds(hid).length], [[], 1, false, 1]);
});

test('a cycle in the kids lists gives the tile up to the frame', () => {
  const l = compose(scene([node(2, [0, 0, 100, 100], { background: red }), node(3, [0, 0, 50, 50], { background: red })],
    { 1: [2], 2: [3], 3: [2] }), 0);
  assert.equal(l.over, true);
  assert.equal(l.stats.unsupported.cycle, 1);   // main reached the depth guard first ('depth')
  // a node listed twice is no cycle: it draws twice
  const twice = compose(scene([node(2, [0, 0, 100, 100]), node(3, [0, 0, 50, 20], { background: red })], { 1: [2, 2], 2: [3] }), 0);
  assert.equal(twice.over, false);
  assert.equal(reds(twice).length, 2);
});

test('a portal whose source holds a portal back to the first one\'s place: each cut once, drawn once, bounded (C13)', () => {
  // 1 > 2 > [3 red, 20 > portal 21 naming 2]; 1 > portal 4 naming 20. Drawing 2, portal 21 finds 2 on the stack (a cycle);
  // portal 4 replays 20, in which portal 21 names what holds 20
  const l = compose(scene([node(2, [100, 300, 200, 100]), node(3, [10, 10, 50, 20], { background: red }), node(20, [0, 0, 100, 100]),
    node(21, [0, 0, 100, 100], {}, KIND.PORTAL), node(4, [0, 0, 400, 800], {}, KIND.PORTAL)], { 1: [2, 4], 2: [3, 20], 20: [21] },
  s => { s.nodes.get(21).portal = { source: 2, flags: TRANSFORM | POSITION }; s.nodes.get(4).portal = { source: 20, flags: TRANSFORM | POSITION }; }), 0);
  assert.equal(l.over, false);
  assert.deepEqual(reasons(l), ['cut portal cycle']);
  assert.equal(l.stats.unsupported['cut portal cycle'], 2);
  assert.equal(l.stats.portals, 1);
  assert.equal(reds(l).length, 1);
});

test('portals whose source no drawn node places: each is cut, and the cuts cap ends the walks', () => {
  const N = 2000, CH = 510, nodes = [], kids = {}, pids = [];
  for (let i = 0; i < CH; i++) { nodes.push(node(100000 + i, [0, 0, 1, 1])); if (i) kids[100000 + i - 1] = [100000 + i]; }
  for (let i = 0; i < N; i++) { nodes.push(node(2 + i, [0, 0, 1, 1], {}, KIND.PORTAL)); pids.push(2 + i); }
  kids[1] = pids;
  const s = scene(nodes, kids, s => { for (const id of pids) s.nodes.get(id).portal = { source: 100000 + CH - 1, flags: TRANSFORM | POSITION }; });
  for (const budget of [undefined, new Budget(Infinity)]) {
    const l = compose(s, 0, budget ? { budget } : {});
    assert.equal(l.over, true);
    assert.ok(l.stats.unsupported['cut portal source place'] <= CUTS + 1);
  }
});

test('fuzz: 300 hostile scenes (kid cycles, any portal source and flags, filters, backdrops, blends) never throw', () => {
  let seed = 3389;
  const rnd = () => ((seed = (seed * 1103515245 + 12345) >>> 0) / 2 ** 32);
  const pick = a => a[Math.floor(rnd() * a.length)];
  const kinds = [KIND.LAYER, KIND.PORTAL, KIND.BACKDROP, KIND.HOST_LINK, KIND.TRANSFORM_3D];
  const filt = () => pick([[], [{ type: 'gaussianBlur', params: { inputRadius: rnd() * 500 } }],
    [{ type: 'vibrantColorMatrix', params: { inputColorMatrix: Array.from({ length: 20 }, () => (rnd() - 0.5) * 2e4 * 0.99) } }],
    [{ type: 'colorMatrix', params: { inputColorMatrix: Array.from({ length: 20 }, () => rnd()) } }, { type: 'gaussianBlur', params: { inputRadius: 3 } }]]);
  let drawn = 0;
  for (let it = 0; it < 300; it++) {
    const n = 2 + Math.floor(rnd() * 60), nodes = [], kids = {};
    for (let i = 2; i < n; i++) {
      const k = pick(kinds), more = { opacity: rnd(), filters: filt() };
      if (rnd() < 0.3) more.compositingFilter = [{ type: pick(['destIn', 'sourceIn', 'xor']), params: {} }];
      if (k === KIND.BACKDROP && rnd() < 0.8) more.backdrop = { group: '', scale: pick([1 / 256, 0.5, 1, 4]), flags: pick([0, 1]) };
      nodes.push(node(i, [rnd() * 400, rnd() * 800, rnd() * 400, rnd() * 400], more, k));
    }
    for (let i = 1; i < n; i++) kids[i] = Array.from({ length: Math.floor(rnd() * 4) }, () => 1 + Math.floor(rnd() * (n - 1)));
    const s = scene(nodes, kids, s => { for (const nd of s.nodes.values()) if (nd.kind === KIND.PORTAL && rnd() < 0.9)
      nd.portal = { source: Math.floor(rnd() * (n + 2)), flags: Math.floor(rnd() * 256) }; });
    for (const budget of [undefined, new Budget(1e7)]) {
      const l = compose(s, rnd() * 5, budget ? { budget } : {});
      if (!l.over) drawn++;
    }
  }
  assert.ok(drawn > 0, 'some scenes draw (not every one is given up)');
});

test('a portal shows all of its source, whatever its own size, and one more portal in it that has a place there', () => {
  // Ice Cubes' zoom: 4, of no size, shows 3, which holds the portal 5 of 6
  const s = (outer, deep) => compose(scene([node(2, [0, 0, 400, 800], { opacity: 0.0001 }), node(3, [10, 10, 50, 20], { background: red }), node(4, [0, 0, 0, 0], {}, KIND.PORTAL),
    node(5, [0, 0, 5, 5], {}, KIND.PORTAL), node(6, [200, 300, 50, 40], { background: red }), node(7, [0, 0, 5, 5], {}, KIND.PORTAL)], { 1: [2, 4], 2: [3, 6], 3: [5], 6: deep ? [7] : [] },
  x => { x.nodes.get(4).portal = { source: 3, flags: outer }; x.nodes.get(5).portal = { source: 6, flags: TRANSFORM | POSITION }; x.nodes.get(7).portal = { source: 6, flags: TRANSFORM | POSITION }; }), 0);
  const both = s(TRANSFORM | POSITION);
  assert.deepEqual([reasons(both), reds(both).length], [[], 2]);
  assert.deepEqual(reasons(s(HIDES)), ['cut portal in portal']);   // shown somewhere else: where the inner one would be is not known
  assert.deepEqual(reasons(s(TRANSFORM | POSITION, true)), ['cut portal cycle']);   // 7, in 6, names 6
});

test('a portal that matches neither place nor transform draws its source with its middle at its own anchor, straight', () => {
  // the source 3 stands at 110, 310 in its card and is turned; the portal 4 is 80 x 40 at 200, 600
  const s = (rect, more) => scene([node(2, [100, 300, 200, 100]), node(3, [10, 10, 50, 20], { background: red, transform: [0, 1, 0, 0, -1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1] }),
    node(4, rect, more, KIND.PORTAL)], { 1: [2, 4], 2: [3] }, x => { x.nodes.get(4).portal = { source: 3, flags: HIDES }; });
  const l = compose(s([200, 600, 80, 40]), 0);
  assert.deepEqual(reasons(l), []);
  const q = reds(l);
  assert.equal(q.length, 1);   // hidden in its own place
  const H = Array.from(q[0].inst.slice(I.H, I.H + 9)), r = Array.from(q[0].inst.slice(I.RECT, I.RECT + 4));
  assert.deepEqual([H[0], H[1], H[3], H[4], H[0] * r[0] + H[2], H[4] * r[1] + H[5]], [1, 0, 0, 1, 215, 610]);
  // larger than the portal: it is a sublayer of it, clipped only when the portal clips
  const clips = more => reds(compose(s([200, 600, 40, 40], more), 0)).map(i => i.inst[I.DCLIP + 2] - i.inst[I.DCLIP]);
  assert.deepEqual([clips(), clips({ flags: FLAG.DOUBLE_SIDED | FLAG.MASKS_TO_BOUNDS })], [[400], [40]]);
});

test('a backdrop without a group, and a glass of which the phone drew nothing, draw in any portal; the others are cut', () => {
  const at = ({ sdf, ...props }) => { const s = scene([node(2, [0, 0, 400, 800], { opacity: 0.0001 }), node(3, [10, 10, 50, 20], { background: red, ...props }, KIND.BACKDROP), node(4, [0, 0, 0, 0], {}, KIND.PORTAL)], { 1: [2, 4], 2: [3] },
    x => { x.nodes.get(4).portal = { source: 3, flags: TRANSFORM | POSITION }; x.nodes.get(3).sdf = sdf || null; x.says = true; }); return reasons(compose(s, 0)); };
  const group = 'g0123456789abcdef', glass = { filters: [{ type: 'glassBackground', params: {} }], backdrop: { group, scale: 1, flags: 0 } };
  assert.deepEqual(at({ backdrop: { group: '', scale: 1, flags: 0 } }), []);
  assert.deepEqual(at({ backdrop: { group, scale: 1, flags: 0 } }), ['cut backdrop in portal']);
  assert.deepEqual(at({ ...glass, sdf: { shape: 'drawn', params: { n: 0 } } }), []);
  assert.deepEqual(at(glass), ['cut backdrop in portal']);
});

test('a clip that takes nothing from what lies in it leaves room for the next: four rounded ones, a picture in the middle', () => {
  const clip = (id, r, rect = [0, 0, 400, 800]) => node(id, rect, { flags: FLAG.DOUBLE_SIDED | FLAG.MASKS_TO_BOUNDS, corners: { radius: r } });
  const at = rect => compose(scene([clip(2, 60), clip(3, 16, [0, 0, 400, 799]), clip(4, 62, [0, 0, 400, 798]), clip(5, 8, rect), node(6, [0, 0, 50, 90], { background: red })], { 1: [2], 2: [3], 3: [4], 4: [5], 5: [6] }), 0);
  assert.deepEqual([reasons(at([8, 100, 380, 200])), reds(at([8, 100, 380, 200])).length], [[], 1]);
  assert.deepEqual(reasons(at([0, 0, 380, 200])), ['cut clip depth']);   // in the corner every one of them counts
});

test('a rect rounded twice, above and below, is one clip with the larger radius at each corner', () => {
  const clip = (id, corners) => node(id, [0, 0, 400, 800], { flags: FLAG.DOUBLE_SIDED | FLAG.MASKS_TO_BOUNDS, corners });
  const l = compose(scene([clip(2, { radius: 60 }), clip(3, { radius: 62 }), clip(4, { radius: 8 }), node(5, [0, 0, 50, 90], { background: red })], { 1: [2], 2: [3], 3: [4], 4: [5] }), 0), f = reds(l)[0].inst;
  assert.deepEqual([f[I.NCLIP], ...f.subarray(I.CLIPS + 13, I.CLIPS + 17)], [1, 62, 62, 62, 62]);
});

test('a portal in what another portal moves stands with it: the soft edge of a bar in a page that zooms', () => {
  // 4 shows 3 with its middle at 300, 600: 3 stands at 110, 310 in its card and is 50 x 20. In it 5 shows 6, a sibling, by its place
  const s = (flags, more = []) => compose(scene([node(2, [100, 300, 200, 100]), node(3, [10, 10, 50, 20], { background: red }), node(4, [295, 595, 10, 10], {}, KIND.PORTAL), node(5, [0, 0, 5, 5], {}, KIND.PORTAL),
    node(6, [5, 5, 50, 4], { background: red })], { 1: [2, 4], 2: [3], 3: [6, 5] }, x => { x.nodes.get(4).portal = { source: 3, flags: HIDES }; x.nodes.get(5).portal = { source: 6, flags: TRANSFORM | POSITION | flags }; }), 0);
  const l = s(HIDES), at = reds(l).map(q => { const H = Array.from(q.inst.slice(I.H, I.H + 9)), r = q.inst.slice(I.RECT, I.RECT + 2); return [H[0] * r[0] + H[2], H[4] * r[1] + H[5]]; });
  assert.deepEqual([reasons(l), at], [[], [[275, 590], [280, 595]]]);   // 3 from 275, 590; what it holds, by the inner portal, 5 further in
});

test('portals in portals end at three', () => {
  const N = 6, nodes = [node(2, [0, 0, 400, 800], { opacity: 0.0001 })], kids = { 1: [2, 20], 2: [] };
  for (let i = 0; i < N; i++) { nodes.push(node(10 + i, [i, i, 50, 20], { background: red }), node(20 + i, [0, 0, 5, 5], {}, KIND.PORTAL)); kids[2].push(10 + i); if (i) kids[9 + i] = [20 + i]; }
  const l = compose(scene(nodes, kids, x => { for (let i = 0; i < N; i++) x.nodes.get(20 + i).portal = { source: 10 + i, flags: TRANSFORM | POSITION }; }), 0);
  assert.deepEqual([reasons(l), reds(l).length], [['cut portal in portal'], PORTALS_DEEP]);
});

test('the shadow of a page that comes in is its rounded rect, also over the backdrop it dims with; anything else beside the page and it is told', () => {
  const page = (id, more = {}, kind) => node(id, [200, 0, 400, 800], { cornerRadius: 62, cornerCurve: 1, maskedCorners: 15, ...more }, kind);
  const at = beside => compose(scene([page(2, { shadow: { color: { space: 0, r: 0, g: 0, b: 0, a: 1 }, offset: [0, 0], radius: 12, opacity: 0.04 } }),
    beside, node(4, [0, 0, 400, 800], { cornerRadius: 62, cornerCurve: 1, maskedCorners: 15, flags: 20 | FLAG.MASKS_TO_BOUNDS }), node(5, [0, 0, 400, 800], { background: red })],
    { 1: [2], 2: [3, 4], 4: [5] }), 0);
  const shadows = l => l.items.filter(i => i.t === 'quad' && i.inst[I.KIND] === FILL.SHADOW).length;
  const same = at(node(3, [0, 0, 400, 800], { cornerRadius: 62, cornerCurve: 1, maskedCorners: 15, backdrop: { group: '', scale: 1, flags: 0 } }, KIND.BACKDROP));
  assert.equal(shadows(same), 1);
  assert.equal(same.stats.unsupported['part shadow'], undefined);
  const other = at(node(3, [0, 0, 40, 40], { background: red }));
  assert.equal(shadows(other), 0);
  assert.equal(other.stats.unsupported['part shadow'], 1);
});

test('the shadow of a layer without a path or a colour is that of what it holds, whatever its shape; a part that is cut and it is told', async t => {
  const card = (more = {}) => scene([node(2, [100, 100, 100, 80], { shadow: { color: { space: 0, r: 0, g: 0, b: 0, a: 1 }, offset: [0, 10], radius: 0.5, opacity: 0.5 } }),
    node(3, [0, 0, 100, 30], { background: red }), node(4, [0, 60, 60, 20], { background: red, ...more })], { 1: [2], 2: [3, 4] }, s => { s.says = true; });
  const l = compose(card(), 0), casts = l.items.filter(i => i.fx && i.fx.cast);
  assert.equal(casts.length, 1);
  assert.equal(l.stats.unsupported['part shadow'], undefined);
  const part = compose(card({ unsupported: ['contents'] }), 0);
  assert.deepEqual([part.items.some(i => i.fx && i.fx.cast), part.stats.unsupported['part shadow']], [false, 1]);
  const CK = await kit();
  if (!CK) return t.skip('no CanvasKit here');
  const p = paint(CK, card()), grey = p.at(150, 135);
  assert.ok(grey[0] > 120 && grey[0] < 135 && grey[0] === grey[2], `half black under the upper piece: ${grey}`);
  assert.deepEqual([p.at(150, 150), p.at(180, 185), p.at(150, 115)], [[255, 255, 255], [255, 255, 255], [255, 0, 0]]);   // none between the pieces, none where none is, the piece over it
});
