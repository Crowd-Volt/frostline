// Portals, cycles and hostile scenes (SEC-3389 FU1, FU4 and its fuzz probe). This file imports only what main's compose.js
// exported before glass B part 2b, so each test runs on main too and fails there for what it checks, not for an import.
// node --test review/live/scene/tools/portal.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { KIND, OP, TAG, decodeMessage, encodeMessage } from '../fls1.js';
import { CUTS, FILL, I, compose } from '../compose.js';
import { Budget } from '../budget.js';
import { Scene } from '../scene.js';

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

test('a portal naming itself is cut, and the rest of the tile draws', () => {
  const l = compose(portalScene(TRANSFORM | POSITION, 4), 0);
  assert.deepEqual(reasons(l), ['cut portal source']);
  assert.equal(l.over, false);
  assert.equal(reds(l).length, 1);
  // with hidesSourceLayer it hides itself, as on the device: neither drawn nor cut
  const hid = compose(portalScene(TRANSFORM | POSITION | HIDES, 4), 0);
  assert.deepEqual([reasons(hid), hid.stats.unsupported['portal source hidden'], hid.over, reds(hid).length], [[], 1, false, 1]);
});

test('a cycle in the kids lists gives the tile up to the frame (SEC-3389 FU1)', () => {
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
  // portal 4 replays 20, in which portal 21 is a portal in a portal
  const l = compose(scene([node(2, [100, 300, 200, 100]), node(3, [10, 10, 50, 20], { background: red }), node(20, [0, 0, 100, 100]),
    node(21, [0, 0, 100, 100], {}, KIND.PORTAL), node(4, [0, 0, 400, 800], {}, KIND.PORTAL)], { 1: [2, 4], 2: [3, 20], 20: [21] },
  s => { s.nodes.get(21).portal = { source: 2, flags: TRANSFORM | POSITION }; s.nodes.get(4).portal = { source: 20, flags: TRANSFORM | POSITION }; }), 0);
  assert.equal(l.over, false);
  assert.deepEqual(reasons(l), ['cut portal cycle', 'cut portal in portal']);
  assert.equal(l.stats.portals, 1);
  assert.equal(reds(l).length, 1);
});

test('portals whose source no drawn node places: each is cut, and the cuts cap ends the walks (SEC-3389 probe)', () => {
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

test('fuzz: 300 hostile scenes (kid cycles, any portal source and flags, filters, backdrops, blends) never throw (SEC-3389 probe)', () => {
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
