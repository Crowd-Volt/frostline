// A cut that something opaque covers, painted later, shows nothing: compose.js seenOnly. node --test drawer/tools/covered.test.mjs
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { FLAG, KIND, OP, TAG, decodeMessage, encodeMessage } from '../fls1.js';
import { FILL, I, compose } from '../compose.js';
import { Scene } from '../scene.js';

const node = (id, rect, more = {}, kind = KIND.LAYER) => [{ op: OP.NODE, id, kind, ctx: 1 }, { op: OP.PROPS, id, props: {
  bounds: [0, 0, rect[2], rect[3]], position: [rect[0] + rect[2] / 2, rect[1] + rect[3] / 2], anchor: [0.5, 0.5], ...more } }];
const color = (a = 1) => ({ space: 0, r: 1, g: 1, b: 1, a });
// Wikipedia's top, 12-23: 2 a layer the tap cannot say, from above the screen to 221; 3 the bar's white, 176 high, painted later
function scene(change = () => {}, bar = [0, 0, 400, 176], cut = [-120, -221, 640, 442], order = [2, 3]) {
  const s = new Scene();
  s.size = [400, 800];
  s.apply(decodeMessage(encodeMessage({ tag: TAG.SNAPSHOT, seq: 1, media: 0, display: 1, ops: [{ op: OP.CTX, ctx: 1, root: 1 },
    ...node(1, [0, 0, 400, 800]), ...node(2, cut), ...node(3, bar, { background: color() }), ...node(4, [0, 0, 400, 800]), { op: OP.KIDS, id: 1, kids: [...order, 4] }] }).subarray(4)));
  const at = id => s.nodes.get(id);
  for (const n of s.nodes.values()) n.flags = FLAG.DOUBLE_SIDED | FLAG.GROUP_OPACITY;
  at(2).unsupported = ['contentsSurface'];
  change(at, s);
  return s;
}
const flat = items => items.flatMap(i => [i, ...(i.items ? flat(i.items) : []), ...(i.mask ? flat(i.mask) : [])]);
const cuts = (s, o) => flat(compose(s, 0, o).items).filter(i => i.t === 'quad' && i.inst[I.KIND] === FILL.CUT).map(i => Array.from(i.inst.slice(I.DCLIP, I.DCLIP + 4)));
const whole = [[0, 0, 400, 800]];

test('a cut under an opaque layer goes as far as it can be seen, and no further', () => {
  assert.deepEqual(cuts(scene()), [[0, 176, 400, 221]]);
  assert.deepEqual(cuts(scene(), { scale: 2, size: [800, 1600] }), [[0, 352, 800, 442]]);
  assert.deepEqual(cuts(scene(undefined, [0, 0, 400, 300])), [], 'all of it is covered');
  assert.deepEqual(cuts(scene(undefined, [0, 0, 400, 176.5])), [[0, 176, 400, 221]], 'half a pixel covers none');
  assert.deepEqual(cuts(scene(undefined, [0, 100, 400, 300])), [[0, 0, 400, 100]], 'from below');
  assert.deepEqual(cuts(scene(undefined, [0, 0, 150, 800])), [[150, 0, 400, 221]], 'from the side');
});

test('what does not hide it leaves it whole', () => {
  const as = (change, ...more) => assert.deepEqual(cuts(scene(change, ...more)), whole);
  as(undefined, undefined, undefined, [3, 2]);                              // painted before it
  as(at => { at(3).background = color(0.99); });                            // seen through
  as(at => { at(3).opacity = 0.9; });
  as(at => { at(3).flags |= FLAG.HIDDEN; });
  as(undefined, [10, 0, 380, 176]);                                         // not from edge to edge
  as(undefined, [0, 60, 400, 80]);                                          // a stripe in its middle: a cut is one box
  as(at => { at(3).transform = [0.98, 0.17, 0, 0, -0.17, 0.98, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1]; });
  as(at => { at(3).filters = [{ type: 'gaussianBlur', params: { inputRadius: 4 } }]; });      // soft edges
  as(at => { at(3).compositingFilter = [{ type: 'plusD', params: {} }]; });
});

test('the ring of a shadow that cannot be drawn is covered like a layer; a corner\'s cut stays, whatever is painted there', () => {
  assert.deepEqual(cuts(scene(at => { at(2).unsupported = ['shadow']; at(2).position = [200, 75]; at(2).bounds = [0, 0, 532, 150]; })), [[0, 176, 400, 214]], 'from 150 to 214');
  const s = scene(at => { at(2).unsupported = ['cornerRadii']; at(2).background = color(); at(2).position = [200, 88]; at(2).bounds = [0, 0, 400, 176]; });
  assert.equal(cuts(s).length, 4, 'its corners, under its own white and the bar\'s');
  assert.deepEqual(cuts(scene(at => { at(3).unsupported = ['cornerRadii']; }))[0], whole[0], 'and a layer whose corners are not known hides nothing');
});

test('round corners hide only between them', () => {
  assert.deepEqual(cuts(scene(at => { at(3).cornerRadius = 20; at(3).maskedCorners = 15; }, [0, -20, 400, 196])), [[0, 156, 400, 221]]);
});

test('a cut inside a group is covered too, and what covers inside a group is not counted', () => {
  assert.deepEqual(cuts(scene(at => { at(4).kids = [2]; at(4).opacity = 0.5; at(1).kids = [4, 3]; })), [[0, 176, 400, 221]]);
  assert.deepEqual(cuts(scene(at => { at(4).kids = [3]; at(4).opacity = 0.5; at(1).kids = [2, 4]; })), whole);
});
