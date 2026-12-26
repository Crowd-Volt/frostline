// The page's rule on the drawer's Tile: node --test tools/shown.test.mjs
import test from 'node:test'
import assert from 'node:assert/strict'
import { SOFT, Tile } from '../tile.js'
import { Node } from '../scene.js'
import { FLAG, KIND } from '../fls1.js'
import { scrollerAt } from '../scroll.js'
import { shown } from '../shown.js'

const Shown = shown(Tile, SOFT, scrollerAt, FLAG.HIDDEN)
const world = () => {
  let now = 1000, n = 1
  const timers = new Map(), said = []
  const host = { frame: (f) => host.later(f, 16), later: (f, ms) => { timers.set(n, { at: now + Math.max(0, ms), f }); return n++ }, cancel: (id) => timers.delete(id), now: () => now, state: (s) => said.push([now, s.mode]), say() {} }
  const run = (ms) => { for (const end = now + ms; now < end; now++) for (const [id, t] of [...timers]) if (t.at <= now) { timers.delete(id); t.f() } }
  const tile = new Shown(host); tile.size = { w: 402, h: 874 }   // the drawer learns from each drawing how large the next may be
  return { tile, said, run, mode: () => said.at(-1)?.[1] }
}

test('the drawer has no field that hides a method of this rule', () => {
  const { tile } = world(), hidden = Object.getOwnPropertyNames(Shown.prototype).filter((k) => k !== 'constructor' && Object.hasOwn(tile, k))
  assert.deepEqual(hidden, [])
})

test('what this rule replaces or calls is still there in the drawer', () => {
  for (const k of ['accept', 'holds', 'next', 'settle', 'stamp', 'tell', 'draw', 'pick', 'lead']) assert.equal(typeof Tile.prototype[k], 'function', k)
  const { tile } = world()
  for (const k of ['counter', 'session', 'host', 'began', 'track', 'shift', 'shown', 'scheduled', 'off', 'drawnAt', 'live', 'backoff', 'grace']) assert.ok(k in tile, k)
})

test('a drawing that is late gives way to the picture, and comes back once it has caught up for a while', () => {
  const { tile, run, mode } = world(); tile.moves = true
  tile.shown = true; tile.drawnAt = 5; tile.began = { start: 1000, over: false, decode: 0 }
  tile.settle(); assert.equal(mode(), 'scene')
  tile.stamp(5.1); run(40); assert.equal(mode(), 'scene', 'not yet late')
  run(20); assert.equal(mode(), 'frames', 'the picture is the newer truth')
  tile.drawnAt = 5.2; tile.began = { start: 1050, over: false, decode: 0 }; tile.settle(); assert.equal(mode(), 'frames', 'not at once')
  run(200); assert.equal(mode(), 'scene')
})

test('a movement that is mostly holes is the pictures\'; at rest its drawing stays', () => {
  const { tile, run, mode } = world()
  const draw = (cut) => { tile.counter.cut = cut; tile.began = { start: 0, over: false, decode: 0 }; tile.shown = true; tile.settle() }
  let moves = true; tile.session.scene.strides = () => moves
  draw(0.4); assert.equal(mode(), 'frames')
  moves = false; run(600); draw(0.4); assert.equal(mode(), 'scene')
  moves = true; draw(0.1); assert.equal(mode(), 'scene', 'a bar\'s glass is little enough')
})

test('under the finger the drawing stays though the feed starts over; without the finger the pictures have it', () => {
  const { tile, run, mode } = world()
  let missed = false, sure = true
  tile.live = true; tile.session.scene.missed = () => missed; tile.session.clock.sure = () => sure
  // as Tile.draw does: unsure where things are, it gives the screen away
  const draw = (cut = 0) => { tile.counter.cut = cut; tile.shown = !missed && sure; tile.began = { start: tile.host.now(), over: false, decode: 0 }; tile.settle() }
  tile.track = { id: 7, y: 0 }; tile.shift = { id: 7, dx: 0, dy: 200, from: 0 }
  draw(); assert.equal(mode(), 'scene')
  missed = true; draw(); assert.equal(mode(), 'scene', 'the finger knows where the list is'); assert.equal(tile.shown, true)
  draw(0.6); assert.equal(mode(), 'frames', 'mostly holes: not even then')
  run(400); draw(); assert.equal(mode(), 'frames', 'and what was given away does not come back while it is unsure')
  missed = false; draw(); run(400); draw(); assert.equal(mode(), 'scene')
  missed = true; draw(); assert.equal(mode(), 'scene'); tile.shift = null; draw(); assert.equal(mode(), 'frames', 'the lead is used up')
  missed = false; run(400); tile.shift = { id: 7, dx: 0, dy: 200, from: 0 }; draw(); run(400); draw(); assert.equal(mode(), 'scene')
  sure = false; draw(); assert.equal(mode(), 'scene', 'a finger needs no clock'); tile.shift = null; draw(); assert.equal(mode(), 'frames')
  sure = true; run(400); tile.shift = { id: 7, dx: 0, dy: 200, from: 0 }; draw(); run(400); draw(); assert.equal(mode(), 'scene')
  tile.live = false; tile.shown = false; tile.tell(); assert.equal(mode(), 'frames', 'the stream is lost')
})

test('a second finger on a list that is still led keeps the drawing until it leads itself', () => {
  const { tile, run, mode } = world()
  tile.live = true; tile.session.scene.missed = () => true; tile.session.clock.sure = () => true; tile.schedule = () => {}
  tile.told = 'scene'; tile.track = { id: 7, y: 0 }; tile.shift = { id: 7, dx: 0, dy: 200, from: 0 }
  tile.pick(200, 400); tile.track = { id: 7, y: 0 }; assert.equal(tile.shift, null)   // nothing scrolls there
  tile.shown = false; tile.tell(); assert.equal(mode(), 'scene')
  run(400); tile.shown = false; tile.tell(); assert.equal(mode(), 'frames', 'it never led')
})

test('the feed starts over and numbers its layers anew: the list the finger leads is found again, and the page is told', () => {
  const { tile } = world(), says = [], scene = tile.session.scene
  tile.host.say = (m) => says.push(m); tile.schedule = () => {}; tile.ready = () => true
  const page = (list, y) => {   // a screen, what the list lies in, the list; from 417 on numbered as ParityLab's feed does it. A new feed has layers of its own (Scene.apply, a new Session)
    scene.nodes = new Map(); scene.scrolled.clear(); scene.contexts.set(9, 1); scene.top = 9
    for (const [id, kids, bounds] of [[1, [list - 1], [0, 0, 402, 874]], [list - 1, [list], [0, 0, 402, 700]], [list, [], [0, y, 402, 700]]]) scene.nodes.set(id, Object.assign(new Node(id, KIND.LAYER ?? 0, 9), { kids, bounds, anchor: [0, 0], position: [0, 0] }))
    scene.scrolled.add(list)
  }
  page(417, 0); tile.pick(200, 400); assert.equal(says.at(-1).id, 417); assert.equal(says.length, 1, 'nothing lies in it: how far it goes is not known')
  tile.shiftBy(417, 0, 300, 0); assert.equal(tile.lead().dy, 300)
  page(418, 200); const s = tile.lead(); assert.deepEqual([s.id, s.dy], [418, 100], 'the phone has moved 200 of the 300')
  assert.deepEqual(says.at(-1), { t: 'renamed', id: 417, to: 418 })
  tile.shiftBy(417, 0, 999, 0); assert.equal(tile.lead().dy, 100, 'what was on its way with the old number is not taken')
  tile.pick(200, 300); assert.equal(tile.lead().dy, 100, 'the next flick finds the list where it stands')
})

test('a new feed in the middle of a flick: the old number is another layer in it, and nothing is said of its place', () => {
  const { tile, run } = world(), says = [], places = () => says.filter((m) => m.t !== 'renamed').map((m) => [m.t, m.id, m.y])
  tile.host.say = (m) => says.push(m); tile.schedule = () => {}; tile.ready = () => true
  const feed = (list, y, whole = true) => {   // as Ignite's list on a real phone: its parent is as large as the list, and always at 0
    const scene = tile.session.scene = Object.assign(Object.create(Object.getPrototypeOf(tile.session.scene)), tile.session.scene, { nodes: new Map(), scrolled: new Set([list]), contexts: new Map([[9, 1]]), top: 9 })
    if (!whole) return
    for (const [id, kids, bounds] of [[1, [list + 1], [0, 0, 402, 874]], [list + 1, [list], [0, 0, 402, 700]], [list, [], [0, y, 402, 700]]]) scene.nodes.set(id, Object.assign(new Node(id, KIND.LAYER ?? 0, 9), { kids, bounds, anchor: [0, 0], position: [0, 0] }))
  }
  feed(1411, 8000); tile.pick(200, 400); tile.shiftBy(1411, 0, 300, 8000); says.length = 0
  feed(0, 0, false); assert.equal(tile.lead(), null); tile.scrolled(); assert.deepEqual(says, [], 'nothing has come yet: not a word')
  feed(1411, 0); assert.equal(tile.lead(), null, 'what holds it is there first'); tile.scrolled(); assert.deepEqual(says, [])
  feed(1410, 8120); assert.equal(tile.lead().dy, 180); tile.scrolled()
  assert.deepEqual(says[0], { t: 'renamed', id: 1411, to: 1410 }); assert.deepEqual(places(), [['scrolled', 1410, 8120]])
  feed(1410, 0); assert.equal(tile.lead(), null); run(1100); assert.equal(tile.lead().dy, 180 + 8120); tile.scrolled(); assert.deepEqual(says.at(-1), { t: 'scrolled', id: 1410, y: 0 }, 'it is at its beginning indeed')
  feed(0, 0, false); tile.lead(); tile.scrolled(); run(1600); tile.lead(); tile.scrolled(); assert.deepEqual(says.at(-1), { t: 'scroller', id: 0 }, 'it is gone for good')
})

// A page with a list in it, as Ice Cubes' and Wikipedia's feeds have it on a real phone (recordings, 12-23): {id: [kids, bounds, top, flags]}
const lay = (scene, all) => {
  scene.contexts.set(9, 1); scene.top = 9; scene.version++
  for (const id of [...scene.nodes.keys()]) if (!(id in all)) { scene.nodes.delete(id); scene.scrolled.delete(id) }
  for (const [id, [kids, bounds, top = 0, flags = 0]] of Object.entries(all)) scene.nodes.set(+id, Object.assign(scene.nodes.get(+id) ?? new Node(+id, KIND.LAYER, 9), { kids, bounds, position: [0, top], anchor: [0, 0], flags }))
}
const rows = (n, from) => Object.fromEntries(Array.from({ length: n }, (_, i) => [from + i, [[], [0, 0, 402, 300], 300 * i]]))

test('in the middle of one feed the list gets another number: the page goes on with the list, not with what has the old number now', () => {
  const { tile, run } = world(), says = [], scene = tile.session.scene, glass = [0, 0, 402, 874], first = rows(40, 100), ids = Object.keys(first).map(Number)
  tile.host.say = (m) => says.push(m); tile.schedule = () => {}; tile.ready = () => true
  lay(scene, { 1: [[213], glass], 213: [ids, [0, 5000, 402, 874], 0, 2], ...first }); scene.scrolled.add(213)
  tile.pick(200, 400); tile.shiftBy(213, 0, 200, 5000); assert.equal(tile.lead().dy, 200); says.length = 0
  // the old number holds the list now, as large as it and at 0; the list lies at another and has two rows in three of those it had
  const more = { ...Object.fromEntries(Object.entries(first).slice(10)), ...rows(12, 200) }, now = Object.keys(more).map(Number)
  lay(scene, { 1: [[213], glass], 213: [[800], glass], 800: [now, [0, 5080, 402, 874], 0, 2], ...more })
  const s = tile.lead(); assert.deepEqual([s.id, s.dy], [800, 120], 'the phone has moved 80 of the 200'); tile.scrolled()
  assert.deepEqual(says.filter((m) => m.t !== 'reach'), [{ t: 'renamed', id: 213, to: 800 }, { t: 'scrolled', id: 800, y: 5080 }], 'not a word of the 0')
  // the next finger: the number that holds the list now still has the mark that the phone scrolled it, and the list has none (MEASURED: Ice Cubes and Wikipedia, 8 and 11 moments of 100)
  scene.scrolled.add(213); scene.scrolled.delete(800); tile.pick(200, 400); assert.equal(tile.track.id, 800); tile.shiftBy(800, 0, 120, 5080); says.length = 0
  // and once more, and the old one is gone
  lay(scene, { 1: [[863], glass], 863: [now, [0, 5150, 402, 874], 0, 2], ...more }); assert.deepEqual([tile.lead().id, tile.lead().dy], [863, 50])
  // to its beginning it may go
  lay(scene, { 1: [[863], glass], 863: [now, [0, 0, 402, 874], 0, 2], ...more }); assert.equal(tile.lead().id, 863)
})

test('what holds the list and has one old row number in it is not the list', () => {   // a real phone's feed: 1104 with 38 in it became 1130, and 1102, with two in it, had the number of one of them
  const { tile } = world(), says = [], scene = tile.session.scene, glass = [0, 0, 402, 874], first = rows(38, 100), ids = Object.keys(first).map(Number)
  tile.host.say = (m) => says.push(m); tile.schedule = () => {}; tile.ready = () => true
  lay(scene, { 1: [[213], glass], 213: [ids, [0, 5000, 402, 874], 0, 2], ...first }); scene.scrolled.add(213)
  tile.pick(200, 400); tile.shiftBy(213, 0, 200, 5000); tile.lead(); says.length = 0
  const left = Object.fromEntries(Object.entries(first).slice(1)), now = Object.keys(left).map(Number)
  lay(scene, { 1: [[212], glass], 7: [[], [0, 0, 10, 10]], 212: [[7, 100], glass], 100: [[213], glass], 213: [[800], glass, 0, 2], 800: [now, [0, 5080, 402, 874], 0, 2], ...left })
  assert.deepEqual([tile.lead().id, tile.lead().dy], [800, 120]); assert.deepEqual(says.filter((m) => m.t === 'renamed'), [{ t: 'renamed', id: 213, to: 800 }])
  // the same while the number stays with what holds it: it has a row's old number, and is at 0
  tile.pick(200, 400); tile.shiftBy(800, 0, 120, 5080); tile.lead()
  lay(scene, { 1: [[800], glass], 800: [[101, 900], glass, 0, 2], 101: [[], glass], 900: [now.slice(1), [0, 5150, 402, 874], 0, 2], ...Object.fromEntries(Object.entries(left).slice(1)) })
  assert.deepEqual([tile.lead().id, tile.lead().dy], [900, 50])
})

test('the list is drawn where its rows are: a page behind the phone goes on to the first that is left, one ahead of it half a glass past the last', () => {
  const { tile } = world(), scene = tile.session.scene, glass = [0, 0, 402, 874], put = (y, from, n) => { const r = Object.fromEntries(Array.from({ length: n }, (_, i) => [100 + from + i, [[90], [0, 0, 402, 300], 300 * (from + i)]])); lay(scene, { 1: [[2], glass], 90: [[], [0, 0, 40, 40]], 2: [Object.keys(r).map(Number), [0, y, 402, 874], 0, 2], ...r }) }
  const at = () => scene.nodes.get(2).bounds[1] + tile.lead().dy
  tile.host.say = () => {}; tile.schedule = () => {}; tile.ready = () => true
  put(3000, 10, 4); scene.scrolled.add(2); tile.pick(200, 700)
  tile.shiftBy(2, 0, 300, 3000, 1); assert.equal(at(), 3300); tile.shiftBy(2, 0, 900, 3000, 1); assert.equal(at(), 4200 - 874 + 437, 'ahead: no further than half a glass past the last row')
  tile.shiftBy(2, 0, 1000, 3000, 1); put(4900, 16, 4)     // it draws late: the phone has flown past where the page is, and rows 4000 to 4800 are gone
  assert.equal(at(), 4800, 'behind: where the first row is that is left')
  tile.shiftBy(2, 0, 100, 4900, 1); assert.equal(at(), 5000); tile.shiftBy(2, 0, -200, 4900, -1); assert.equal(at(), 4700, 'a finger that turns round is ahead of the phone again')
  tile.shiftBy(2, 0, -700, 4900, -1); assert.equal(at(), 4800 - 437)
})

test('a list with a new number between two fingers keeps what was seen of its end; another list as high does not get it', () => {
  const { tile } = world(), says = [], scene = tile.session.scene, glass = [0, 0, 402, 874]; tile.host.say = (m) => says.push(m); tile.schedule = () => {}; tile.ready = () => true
  const list = (first, y) => [[...(first ? [3] : []), 4, 5, 6], [0, y, 402, 874], 0, 2], in_ = { 3: [[], [0, 0, 402, 1848], -1748], 4: [[], [0, 0, 402, 2748], 100], 5: [[9], [0, 0, 370, 100], 0], 6: [[9], [0, 0, 370, 1000], 100], 9: [[], [0, 0, 9, 9]] }
  const last = () => says.filter((m) => m.t === 'reach').at(-1)?.last
  lay(scene, { 1: [[2], glass], 2: list(true, 0), ...in_ }); scene.scrolled.add(2); tile.pick(200, 400); assert.equal(last(), 1100 - 874)
  lay(scene, { 1: [[7], glass], 7: list(false, 150), ...in_ }); scene.scrolled.add(7); says.length = 0; tile.pick(200, 400); assert.equal(last(), 1100 - 874, 'its first section is far above and not there')
  lay(scene, { 1: [[2, 7], glass], 2: list(true, 30), 7: list(false, 150), ...in_ }); tile.pick(200, 400); says.length = 0; tile.hung.id = 2; tile.track = { id: 7, y: 150 }; tile.finger.seen = null; tile.reach(); assert.equal(last(), null, 'the other list is there still')
})

test('the scroll bar is no row', () => {   // Settings near its end, a real phone's feed: the bar keeps to the glass, 89 above its lower edge, and the last row ends above it
  const { tile } = world(), says = [], scene = tile.session.scene; tile.host.say = (m) => says.push(m); tile.schedule = () => {}; tile.ready = () => true
  const put = (y) => lay(scene, { 1: [[2], [0, 0, 402, 874]], 2: [[3, 4, 5, 128], [0, y, 402, 874], 0, 2], 3: [[], [0, 0, 434, 4544], -1748], 4: [[9], [0, 0, 370, 100], 0], 5: [[9], [0, 0, 370, 948], 100], 9: [[], [0, 0, 9, 9]], 128: [[9], [0, 0, 3, 423], y + 362] })
  put(0); scene.scrolled.add(2); tile.pick(200, 400); assert.deepEqual(says.filter((m) => m.t === 'rows' || m.t === 'reach'), [{ t: 'rows', id: 2, from: 0, to: 1048 }, { t: 'reach', id: 2, top: 0, last: 1048 - 874 }])
  put(420); says.length = 0; tile.lead(); assert.deepEqual(says, [], 'past the end, as the phone bounces: it is still the end')
})

test('what keeps to the glass while the list moves is no row', () => {   // Wikipedia at 2425 to 2721, a real phone's feed: 540 and 710 are of its bars
  const { tile } = world(), says = [], scene = tile.session.scene; tile.host.say = (m) => says.push(m); tile.schedule = () => {}; tile.ready = () => true
  const put = (y) => lay(scene, { 1: [[2], [0, 0, 402, 874]], 2: [[540, 539, 687, 710], [0, y, 402, 874], 0, 2], 540: [[9], [0, 0, 402, 791], y], 710: [[9], [0, 0, 402, 791], y], 539: [[9], [0, 0, 402, 525], 2425], 687: [[9], [0, 0, 402, 327], 3035], 9: [[], [0, 0, 9, 9]] })
  const row = () => { const r = says.filter((m) => m.t === 'rows').at(-1); return [r.from, r.to] }
  put(2500); scene.scrolled.add(2); tile.pick(200, 400); assert.deepEqual(row(), [2425, 3362]); put(2721); tile.lead(); assert.deepEqual(row(), [2425, 3362], '3512 with them')
  put(2721.5); tile.lead(); put(2300); tile.lead(); assert.deepEqual(row(), [2425, 3362], '2300 with them')
})

test('while the list is looked for the drawing stands, and nothing is said of its place; a list that is gone is gone', () => {
  const { tile, run } = world(), says = [], scene = tile.session.scene, glass = [0, 0, 402, 874], first = rows(40, 100), holds = () => tile.holds(false, 10, tile.host.now(), false)
  tile.host.say = (m) => says.push(m); tile.schedule = () => {}; tile.ready = () => true; tile.told = 'scene'
  lay(scene, { 1: [[213], glass], 213: [Object.keys(first).map(Number), [0, 5000, 402, 874], 0, 2], ...first }); scene.scrolled.add(213)
  tile.pick(200, 400); tile.shiftBy(213, 0, 200, 5000); tile.lead(); assert.equal(holds(), false); says.length = 0
  lay(scene, { 1: [[214], glass], 214: [[], glass] }); assert.equal(tile.lead(), null); tile.scrolled(); assert.deepEqual(says, [])
  assert.equal(holds(), true, 'rather still than back to where the phone has it'); run(300); assert.equal(holds(), false)
  run(1300); tile.lead(); assert.equal(holds(), false); tile.scrolled(); assert.deepEqual(says.at(-1), { t: 'scroller', id: 0 })
})

test('a finger on a cropped photo in a list leads the list', () => {
  const { tile } = world(), says = [], scene = tile.session.scene, glass = [0, 0, 402, 874]
  tile.host.say = (m) => says.push(m); tile.schedule = () => {}; tile.ready = () => true
  // 7: a photo 402 high in a frame 253 high, 8: the picture itself
  const all = { 1: [[2], glass], 2: [[3, 4], glass, 0, 2], 3: [[7], [0, 0, 402, 500], 200], 4: [[9], [0, 0, 402, 3000], 700], 9: [[], [0, 0, 9, 9]], 7: [[8], [0, 0, 370, 253], 60, 2], 8: [[], [0, 0, 370, 402], -75] }
  lay(scene, all); tile.pick(200, 400); assert.equal(tile.track.id, 2, 'nothing has scrolled yet: the one with the most beyond its edges')
  assert.deepEqual(says.filter((m) => m.t === 'scroller').at(-1), { t: 'scroller', id: 2, y: 0, rect: [0, 0, 402, 874] })
  scene.scrolled.add(2); says.length = 0; tile.pick(200, 400); assert.equal(tile.track.id, 2)
  tile.shiftBy(2, 0, 90, 0); assert.deepEqual([tile.lead().id, tile.lead().dy], [2, 90])
  // a list in the list that the phone has scrolled is the one under the finger
  lay(scene, { ...all, 7: [[8], [40, 0, 370, 253], 60, 2] }); scene.scrolled.add(7); tile.pick(200, 400); assert.equal(tile.track.id, 7)
})

test('the page is told how far the list goes, and again when more lies in it', () => {
  const { tile } = world(), says = [], scene = tile.session.scene
  tile.host.say = (m) => says.push(m); tile.schedule = () => {}; tile.ready = () => true
  scene.contexts.set(9, 1); scene.top = 9
  const put = (id, kids, bounds, position, flags = 0) => scene.nodes.set(id, Object.assign(new Node(id, KIND.LAYER, 9), { kids, bounds, position, flags, anchor: [0.5, 0.5] }))
  put(1, [2], [0, 0, 402, 874], [201, 437]); put(2, [3, 4], [0, -62, 402, 874], [201, 437]); put(3, [], [0, 0, 402, 1500], [201, 750]); put(4, [], [0, 0, 402, 9000], [201, 4500], FLAG.HIDDEN); scene.scrolled.add(2)
  tile.pick(200, 400); assert.deepEqual(says.at(-1), { t: 'reach', id: 2, top: 0, last: 1500 - 874 })
  tile.lead(); assert.equal(says.length, 2, 'said once')
  scene.nodes.get(3).bounds = [0, 0, 402, 2000]; scene.nodes.get(3).position = [201, 1000]; scene.version++
  tile.lead(); assert.deepEqual(says.at(-1), { t: 'reach', id: 2, top: 0, last: 2000 - 874 })
})

test('a layer with nothing in it that hangs over the list at both ends makes it no longer', () => {   // Ice Cubes' home on a real phone, 12-23: the list was led onto an empty glass
  const { tile } = world(), says = [], scene = tile.session.scene
  tile.host.say = (m) => says.push(m); tile.schedule = () => {}; tile.ready = () => true
  scene.contexts.set(9, 1); scene.top = 9
  const put = (id, kids, [w, h], top, more = {}) => scene.nodes.set(id, Object.assign(new Node(id, KIND.LAYER, 9), { kids, bounds: [0, 0, w, h], position: [201, top + h / 2], anchor: [0.5, 0.5], flags: 0, ...more }))
  put(1, [2], [402, 874], 0); put(2, [3, 4, 5, 6], [402, 874], 0, { bounds: [0, 1913, 402, 874] }); scene.scrolled.add(2)
  put(3, [], [402, 11445], -1748)                                        // two screens over it at each end
  put(4, [40], [402, 874], 1913); put(40, [], [402, 170], 0)              // the bars' edges: they stay on the glass
  put(5, [50], [402, 623], 2103); put(50, [], [300, 20], 40)
  put(6, [60], [402, 432], 2726); put(60, [], [40, 40], 12)
  tile.pick(200, 400); assert.deepEqual(says.at(-1), { t: 'reach', id: 2, top: 0, last: 11445 - 4 * 874 - 874 })
  tile.lead(); assert.equal(tile.counter.bare, null, 'the phone has it')
  tile.shiftBy(2, 0, -10, 1913); tile.lead(); assert.equal(tile.counter.bare, 190, 'the phone itself sees above the first row that is there: no further')
  tile.shiftBy(2, 0, 600, 1913); tile.lead(); assert.equal(tile.counter.bare, 1913 + 600 + 874 - 3158, 'and below the last')
  assert.deepEqual([tile.counter.at, tile.counter.led, tile.counter.past, tile.counter.own], [2513, 600, -2513, -1913], 'its beginning is nearer than its end')
  tile.shiftBy(2, 0, 5600, 1913); tile.lead(); assert.deepEqual([tile.counter.at, tile.counter.led, tile.counter.own], [3158 - 437, 3158 - 437 - 1913, -1913], 'wanted past the end, drawn where rows are')
  scene.nodes.get(3).bounds = [0, 0, 402, 12981]; scene.nodes.get(3).position = [201, 12981 / 2 - 1748]; scene.version++
  tile.lead(); assert.deepEqual(says.at(-1), { t: 'reach', id: 2, top: 0, last: 12981 - 4 * 874 - 874 }, 'more was loaded')
  scene.nodes.get(3).kids = [60]; scene.version++
  tile.lead(); assert.deepEqual(says.at(-1), { t: 'reach', id: 2, top: -1748, last: 12981 - 1748 - 874 }, 'with something in it, it is what it is')
  scene.nodes.delete(3); put(7, [], [402, 1838], 3011); scene.nodes.get(2).kids = [7, 4, 5, 6]; scene.version++
  tile.lead(); assert.deepEqual(says.at(-1), { t: 'reach', id: 2, top: 0, last: 3158 - 874 }, 'it is known of this list that they hang over')
})

test('a list whose end no layer says is told to have none, and is told it when one does', () => {   // Wikipedia: its rows are made as they are needed
  const { tile } = world(), says = [], scene = tile.session.scene; tile.host.say = (m) => says.push(m); tile.schedule = () => {}; tile.ready = () => true
  const first = rows(4, 100); lay(scene, { 1: [[2], [0, 0, 402, 874]], 2: [Object.keys(first).map(Number), [0, 0, 402, 874], 0, 2], ...first }); scene.scrolled.add(2)
  tile.pick(200, 400); assert.deepEqual(says.slice(1), [{ t: 'reach', id: 2, top: 0, last: null }])
  lay(scene, { 1: [[2], [0, 0, 402, 874]], 2: [[...Object.keys(first).map(Number), 9000], [0, 0, 402, 874], 0, 2], ...first, 9000: [[], [0, 0, 402, 5000]] })
  tile.lead(); assert.deepEqual(says.at(-1), { t: 'reach', id: 2, top: 0, last: 5000 - 874 })
})

test('what the feed says while nothing large moves to the eye does not bring the pictures back', () => {
  const { tile, run, mode } = world(), draw = () => { tile.counter.cut = 0.18; tile.began = { start: tile.host.now(), over: false, decode: 0 }; tile.shown = true; tile.settle() }
  tile.session.scene.strides = () => false; tile.session.scene.motion = () => ({ moving: true, next: Infinity })   // a scroll bar fades
  draw(); assert.equal(mode(), 'scene')
  for (let i = 0; i < 20; i++) { tile.toldAt = tile.host.now(); draw(); run(16); assert.equal(mode(), 'scene') }
})

test('the drawing does not trip over its own slow pace when it may come back', () => {
  const { tile, run, mode, said } = world(); let moves = true, media = 1
  tile.session.scene.strides = () => moves
  const draw = () => { tile.counter.cut = 0.3; tile.drawnAt = media; tile.began = { start: tile.host.now(), over: false, decode: 0 }; tile.shown = true; tile.settle() }
  draw(); assert.equal(mode(), 'frames'); moves = false
  // a picture each 33 ms, a drawing each 90: each picture waits longer than LATE_MS for it
  for (let ms = 0; ms < 330; ms++) { if (ms % 33 === 0) { media += 0.033; tile.stamp(media) } if (ms % 90 === 89) draw(); run(1) }
  assert.equal(mode(), 'scene'); assert.ok(said.find(([, m]) => m === 'scene')[0] < 1000 + 90 + 160 + 20)
  // but a drawing that is really late, once it has been back for a while, gives way
  for (let ms = 0; ms < 260; ms++) { if (ms % 33 === 0) { media += 0.033; tile.stamp(media) } run(1) }
  assert.equal(mode(), 'frames')
})

test('nothing older than what stands on the glass replaces it: not a picture from before the movement, not a drawing behind the pictures', () => {
  const { tile, run, mode } = world(); let at = 10
  tile.session.scene.strides = () => true; tile.schedule = () => {}
  const draw = (cut, media) => { tile.drawnAt = media; tile.session.scene.media = media; const soft = cut > SOFT, held = tile.holds(false, media, tile.host.now(), soft); tile.counter.cut = cut
    if (held) tile.tell('scene'); else { tile.began = { start: tile.host.now(), over: false, decode: 0 }; tile.shown = true; tile.settle() } return held }
  tile.frameMedia = 9; assert.equal(draw(0, at), false); assert.equal(mode(), 'scene')
  assert.equal(draw(0.4, at += 0.05), true, 'the last whole drawing stands'); assert.equal(mode(), 'scene', 'the picture is from before it')
  run(50); tile.frameMedia = 10.02; assert.equal(draw(0.4, at += 0.05), false); assert.equal(mode(), 'frames', 'now it is as new')
  // back again: not while the drawing is behind
  tile.session.scene.strides = () => false; tile.frameMedia = 10.6; run(400); draw(0, 10.5); assert.equal(mode(), 'frames'); draw(0, 10.6); assert.equal(mode(), 'scene')
  // and no picture for a long time: the drawing goes on, holes and all
  tile.session.scene.strides = () => true; tile.frameMedia = 9; assert.equal(draw(0.4, 11), true); run(300); assert.equal(draw(0.4, 11.3), false)
})

test('a portal whose source is named one word late does not give the screen to the pictures; one that is never named does', () => {
  const { tile, run } = world(), scene = tile.session.scene, holds = (soft = true) => tile.holds(false, 10, tile.host.now(), soft)
  const portal = (id, source) => scene.nodes.set(id, Object.assign(new Node(id, KIND.PORTAL, 9), { kids: [], flags: 0, portal: { source, flags: 29 } }))
  tile.told = 'scene'; portal(5, 4); assert.equal(holds(), false)
  portal(5, 0); assert.equal(holds(), true); run(30); assert.equal(holds(), true); assert.equal(holds(false), false, 'whole enough')
  portal(5, 4); assert.equal(holds(), false, 'named again'); portal(5, 0); run(100); assert.equal(holds(), true, 'and lost again')
  run(59); assert.equal(holds(), true); run(1); assert.equal(holds(), false, 'it is never named')
  scene.nodes.delete(5); portal(6, 0); assert.equal(holds(), true, 'another'); scene.nodes.get(6).flags = FLAG.HIDDEN; assert.equal(holds(), false)
  scene.nodes.get(6).flags = 0; tile.told = 'frames'; assert.equal(holds(), false, 'the pictures are there already')
  // and what the page is told: the numbers are those of the drawing that is held back, not of the one on the glass
  tile.session.scene.strides = () => true; tile.shown = true; tile.told = 'scene'; portal(7, 0); tile.counter.cut = 0.4
  assert.equal(holds(), true); tile.tell('scene'); assert.equal(tile.told, 'scene')
  tile.shift = { id: 1, dx: 0, dy: 5 }; tile.counter.cut = 0.6; tile.tell('scene'); assert.equal(tile.told, 'scene', 'under a finger too'); tile.shift = null; tile.counter.cut = 0.4
  run(60); assert.equal(holds(), false); tile.tell('scene'); assert.equal(tile.told, 'frames', 'too long')
})

test('the picture that what stands on the glass has waited for shows when it comes, not when the next drawing is done', () => {
  const { tile, mode } = world(); tile.session.scene.strides = () => true; tile.schedule = () => {}
  tile.drawnAt = tile.session.scene.media = 10; tile.frameMedia = 9; tile.began = { start: tile.host.now(), over: false, decode: 0 }; tile.shown = true; tile.settle(); assert.equal(mode(), 'scene')
  tile.session.scene.media = 10.05; assert.equal(tile.holds(false, 10.05, tile.host.now(), true), true); tile.counter.cut = 0.4; tile.tell('scene'); assert.equal(mode(), 'scene')
  tile.stamp(9.9); assert.equal(mode(), 'scene', 'still from before it'); tile.stamp(10.03); assert.equal(mode(), 'frames')
})

test('a sharp drawing that has nothing more to show does not give way at once to a softer picture of the same screen', () => {
  for (const [moves, at80] of [[false, 'scene'], [true, 'frames']]) {
    const { tile, run, mode } = world(); tile.session.scene.strides = () => false
    tile.drawnAt = 1; tile.began = { start: tile.host.now(), over: false, decode: 0 }; tile.shown = true; tile.settle(); assert.equal(mode(), 'scene')
    tile.moves = moves; tile.stamp(1.05); run(80); assert.equal(mode(), at80); run(100); assert.equal(mode(), 'frames', 'but it does when the drawing really stays behind')
  }
})
