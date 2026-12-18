// Which drawn layer a finger scrolls (scroll.js), and the page's lead on it (compose's shift):
// node --test review/live/scene/tools/scroll.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { Scene } from '../scene.js';
import { scrollerAt } from '../scroll.js';
import { compose, I } from '../compose.js';
import { OP, TAG, FLAG, DEFAULT_FLAGS } from '../fls1.js';

const node = (id, props) => [{ op: OP.NODE, id, kind: 0, ctx: 1 }, { op: OP.PROPS, id, props }];
const at = (x, y, w, h) => ({ bounds: [0, 0, w, h], position: [x + w / 2, y + h / 2] });

// a screen: a bar on top, a list under it that clips rows past its bounds, a short field that clips too
function screen() {
  const s = new Scene();
  s.apply({ tag: TAG.SNAPSHOT, seq: 1, media: 0, display: 1, ops: [
    { op: OP.CTX, ctx: 1, root: 1 },
    ...node(1, at(0, 0, 402, 874)),
    ...node(2, { ...at(0, 100, 402, 774), flags: DEFAULT_FLAGS | FLAG.MASKS_TO_BOUNDS }),
    ...node(3, { ...at(0, 0, 402, 2000), background: { r: 1, g: 1, b: 1, a: 1 } }),
    ...node(4, at(0, 0, 402, 88)),
    ...node(5, { ...at(20, 20, 300, 40), flags: DEFAULT_FLAGS | FLAG.MASKS_TO_BOUNDS }),
    ...node(6, at(0, 0, 600, 40)),
    { op: OP.KIDS, id: 1, kids: [2, 4] }, { op: OP.KIDS, id: 2, kids: [3] }, { op: OP.KIDS, id: 4, kids: [5] },
    { op: OP.KIDS, id: 5, kids: [6] },
  ] });
  return s;
}
const commit = (s, ops) => s.apply({ tag: TAG.COMMIT, seq: s.seq + 1, media: 0, ops });

test('a clipping layer whose rows reach past it scrolls under the finger', () => {
  const s = screen();
  const p = scrollerAt(s, 0, 200, 500);
  assert.equal(p.id, 2);
  assert.deepEqual(p.rect, [0, 100, 402, 774]);
  assert.equal(scrollerAt(s, 0, 200, 50), null);    // the bar: nothing scrolls there
  assert.equal(scrollerAt(s, 0, 100, 40), null);    // a field that clips is too low to be a list
});

test('a clipping layer at an inset is a list before it has scrolled, its rows short or not', () => {
  const s = screen();
  commit(s, [{ op: OP.PROPS, id: 3, props: { bounds: [0, 0, 402, 300], position: [201, 150] } }]);
  assert.equal(scrollerAt(s, 0, 200, 500), null);
  s.scrolled.clear();
  commit(s, [{ op: OP.PROPS, id: 2, props: { bounds: [0, -62, 402, 774] } }]);
  s.scrolled.clear();   // as a SNAPSHOT has it: never seen moving
  assert.equal(scrollerAt(s, 0, 200, 500).id, 2);
});

test('a layer the device scrolled is one, and its bounds origin is where the device has it', () => {
  const s = screen();
  commit(s, [{ op: OP.PROPS, id: 4, props: { bounds: [0, 30, 402, 88] } }, { op: OP.PROPS, id: 2, props: { bounds: [0, 250, 402, 774] } }]);
  assert.ok(s.scrolled.has(2));
  const p = scrollerAt(s, 0, 200, 500);
  assert.equal(p.id, 2);
  assert.equal(p.y, 250);
  assert.equal(scrollerAt(s, 0, 200, 50), null);   // the bar moved too, but it is too low to be a list
});

test("the page's lead moves only that layer's content", () => {
  const s = screen();
  const ty = shift => {
    const l = compose(s, 0, { scale: 1, size: [402, 874], shift });
    const q = l.items.filter(x => x.t === 'quad');
    assert.equal(q.length, 1);   // the one row with a background
    return q[0].inst[I.H + 5];
  };
  assert.equal(ty(null) - ty({ id: 2, dx: 0, dy: 60 }), 60);   // up by the lead
  assert.equal(ty({ id: 3, dx: 0, dy: 0 }), ty(null));
});
