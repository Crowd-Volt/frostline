// A layer seen through a flat grid, as a tab change draws its two pages: node --test drawer/tools/mesh.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { KIND, OP, TAG, decodeMessage, encodeMessage } from '../fls1.js';
import { compose, present } from '../compose.js';
import { Scene } from '../scene.js';
import { kit, paint } from './paint.mjs';

const msg = ops => decodeMessage(encodeMessage({ tag: TAG.SNAPSHOT, seq: 1, media: 0, display: 1, ops }).subarray(4));
const col = (r, g, b) => ({ space: 0, r, g, b, a: 1 });
const layer = (id, [x, y, w, h], more = {}) => [{ op: OP.NODE, id, kind: KIND.LAYER, ctx: 1 }, { op: OP.PROPS, id, props: { bounds: [0, 0, w, h], position: [x + w / 2, y + h / 2], anchor: [0.5, 0.5], ...more } }];
const still = [[0, 0], [0.25, 0.25], [0.75, 0.75], [1, 1]], flat = m => [m.x.length, m.y.length, ...m.x.flat(), ...m.y.flat()];
const moved = { x: [[0, 0], [0.25, 0.35], [0.75, 0.85], [1, 1]], y: still };
// a page of 100x100 at 20,20: white, with a red block from 25 to 75
function scene(props, ops = []) {
  const s = new Scene(); s.size = [140, 140];
  s.apply(msg([{ op: OP.CTX, ctx: 1, root: 1 }, ...layer(1, [0, 0, 140, 140], { background: col(0, 0, 1) }), ...layer(2, [20, 20, 100, 100], { background: col(1, 1, 1), ...props }),
    ...layer(3, [25, 25, 50, 50], { background: col(1, 0, 0) }), { op: OP.KIDS, id: 1, kids: [2] }, { op: OP.KIDS, id: 2, kids: [3] }, ...ops]));
  return s;
}
const anim = (from, to) => ({ op: OP.ANIM, id: 2, key: 'm', anim: { kind: 0, begin: 0, duration: 1, speed: 1, timeOffset: 0, repeat: 0, repeatDuration: 0, flags: 1, fill: 3, keyPath: 'meshTransform', tf: null, from: flat(from), to: flat(to), by: null } });
const cuts = s => Object.keys(compose(s, 0.5).stats.unsupported).filter(k => k.startsWith('cut '));

test('a grid that is still costs no surface; one that is said is drawn, and one that is not is cut', () => {
  assert.deepEqual(cuts(scene({ unsupported: ['+meshTransform'], mesh: { x: still, y: still } })), []);
  assert.deepEqual(compose(scene({ mesh: { x: still, y: still } }), 0).items.map(i => i.t), ['quad', 'quad', 'quad']);
  assert.deepEqual(compose(scene({ mesh: moved }), 0).items.map(i => i.t), ['quad', 'group']);
  assert.deepEqual(cuts(scene({ unsupported: ['+meshTransform'] })), ['cut host +meshTransform']);
  assert.deepEqual(cuts(scene({ mesh: moved, transform: [0, 1, 0, 0, -1, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1] })), ['cut mesh turned']);
  assert.throws(() => scene({ mesh: { x: [[0, 0], [0.5, 0.7], [0.6, 0.6], [1, 1]], y: still } }), /mesh lines/);   // the host refuses it too
});

test('an animated grid is mixed line by line, from no grid too', () => {
  const s = scene({ unsupported: ['+meshTransform', '+anim-value'] }, [anim({ x: still, y: still }, moved)]);
  assert.deepEqual(cuts(s), []);
  const v = present(s.nodes.get(2), 0.5);
  assert.ok(Math.abs(v.mesh.x[1][1] - 0.3) < 1e-6 && v.mesh.x[1][0] === 0.25, JSON.stringify(v.mesh));
  const other = scene({ unsupported: ['+anim-value'] }, [anim({ x: still, y: still }, { x: still.slice(0, 3), y: still })]);
  assert.deepEqual(cuts(other), ['cut animation']);   // two grids that do not fit
});

test('what is drawn stands where the grid puts it', async t => {
  const CK = await kit();
  if (!CK) { t.skip('no CanvasKit here'); return; }
  const red = p => [255, 0, 0].every((v, i) => Math.abs(p[i] - v) < 3), white = p => p.every(v => v > 252);
  const a = paint(CK, scene({ mesh: moved }));   // the block's sides at 25 and 75 of 100 are drawn at 35 and 85
  assert.ok(white(a.at(50, 70)) && red(a.at(58, 70)) && red(a.at(103, 70)) && white(a.at(107, 70)), `${a.at(50, 70)} ${a.at(58, 70)} ${a.at(103, 70)} ${a.at(107, 70)}`);
  assert.deepEqual(a.at(10, 10), [0, 0, 255]);
  assert.equal(a.said.cut, 0);
});
