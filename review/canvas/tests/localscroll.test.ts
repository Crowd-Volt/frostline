// node --test review/canvas/tests/localscroll.test.ts (Node 22.18+ reads the types away)
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { LocalScroll } from '../src/lib/localscroll.ts'

const AREA = { x: 0, y: 300, w: 1206, h: 2000 }
const S = 3 // pixels a point

function scrolled(): LocalScroll {
  const l = new LocalScroll()
  l.frame(1, 0, 40, AREA, 0) // the page has seen this screen scroll
  return l
}

test('the page moves with the finger before the device does', () => {
  const l = scrolled()
  l.begin(200, 600, S, 1000)
  l.move(200, 500, 1050)
  assert.equal(l.shift(1050), (100 - 10) * S)
})

test('a picture the device made after it scrolled is drawn less far', () => {
  const l = scrolled()
  l.begin(200, 600, S, 1000)
  l.move(200, 500, 1050)
  l.frame(2, 1, 200, AREA, 1100)
  assert.equal(l.shift(1100), 270 - 200)
  l.frame(3, 2, 70, AREA, 1150)
  assert.equal(l.shift(1150), 0)
})

test('a late picture is placed from the frame it was made from, not the one on the screen', () => {
  const l = scrolled()
  l.begin(200, 600, S, 1000)
  l.move(200, 500, 1050)
  l.frame(2, 1, 100, AREA, 1100)
  l.frame(3, 1, 150, AREA, 1110) // made from frame 1 too: 150 from where 1 was, not from where 2 was
  assert.equal(l.shift(1110), 270 - 150)
})

test('a screen the page has not seen scroll stays as the device shows it, then follows once it has', () => {
  const l = new LocalScroll()
  l.begin(200, 600, S, 1000)
  l.move(200, 500, 1050)
  assert.equal(l.shift(1050), 0)
  l.frame(1, 0, 30, AREA, 1300)
  assert.equal(l.shift(1300), 270 - 30)
})

test('a sideways drag is the device\'s alone, and ends with the finger', () => {
  const l = scrolled()
  l.begin(200, 600, S, 1000)
  l.move(300, 590, 1050)
  assert.equal(l.shift(1050), 0)
  l.end(1100)
  assert.equal(l.active, false)
})

test('a device that does not move at all was no scroll: the page gives up its lead', () => {
  const l = scrolled()
  l.begin(200, 600, S, 1000)
  l.move(200, 500, 1050)
  assert.notEqual(l.shift(1500), 0)
  assert.equal(l.shift(2000), 0)
})

test('a fling goes on on the page, and the difference eases away once the device rests', () => {
  const l = scrolled()
  l.begin(200, 600, S, 1000)
  for (let t = 0; t <= 100; t += 10) l.move(200, 600 - t * 2, 1000 + t) // 2 points a ms
  l.end(1100)
  const lead = (200 - 10) * S
  const at = l.shift(1300)
  assert.ok(at > lead, `flings past the finger: ${at} > ${lead}`)
  // the device stops short of the page (the end of its content) and rests: the page eases back to it and the drag ends
  l.frame(2, 1, 400, AREA, 1350)
  let t = 1360
  while (l.active && t < 6000) {
    l.shift(t)
    t += 16
  }
  assert.equal(l.active, false)
  assert.ok(t < 1350 + 280 + 160 + 2500 + 32, `ended at ${t}`)
  assert.ok(l.stats.localAt >= 1000 && l.stats.caughtAt > l.stats.localAt)
})

test('the page never leads by more than most of the area', () => {
  const l = scrolled()
  l.begin(200, 860, S, 1000)
  l.move(200, 0, 1050)
  assert.equal(l.shift(1050), Math.round(AREA.h * 0.6))
})

test('a whole swipe: the page leads until the device has had time to answer after the finger is up', () => {
  const l = scrolled()
  l.begin(200, 600, S, 1000, false)
  l.move(200, 400, 2000) // a slow drag of a second
  assert.equal(l.shift(2000), (200 - 10) * S)
  l.end(2100)
  assert.notEqual(l.shift(2600), 0) // the swipe is on its way
  l.frame(2, 1, 300, AREA, 2700)
  assert.ok(Math.abs(l.shift(2700)) < 600 - 300 + 50)
})

// ---- a drawn tile: the layer under the finger moves, not the picture --------------------------------------------------------
function drawn() {
  const l = new LocalScroll()
  const said: unknown[][] = []
  l.scene = {
    pick: (x, y) => said.push(['pick', x, y]),
    scrollBy: (id, dx, dy) => said.push(['by', id, dx, dy]),
    settle: (id) => said.push(['settle', id]),
  }
  return { l, said }
}

test('on a drawn tile the picked layer moves with the finger and the picture stays', () => {
  const { l, said } = drawn()
  l.begin(200, 600, S, 1000)
  assert.deepEqual(said, [['pick', 200, 600]])
  l.heard({ t: 'scroller', id: 46, y: 50, rect: [0, 0, 402, 874] }, 1005)
  l.move(200, 500, 1050)
  assert.equal(l.shift(1050), 0)
  assert.deepEqual(said.at(-1), ['by', 46, 0, 90])
  l.heard({ t: 'scrolled', id: 46, y: 110 }, 1100) // the device went 60 of the 90 points
  l.shift(1100)
  assert.deepEqual(said.at(-1), ['by', 46, 0, 30])
})

test('a drawn tile with nothing to scroll under the finger: nothing moves on the page', () => {
  const { l, said } = drawn()
  l.begin(200, 600, S, 1000)
  l.heard({ t: 'scroller', id: 0 }, 1005)
  l.move(200, 500, 1050)
  assert.equal(l.shift(1050), 0)
  assert.equal(said.length, 1)
})

test('once the device has caught up and rests, the layer is the device\'s again', () => {
  const { l, said } = drawn()
  l.begin(200, 600, S, 1000)
  l.heard({ t: 'scroller', id: 46, y: 0, rect: [0, 0, 402, 874] }, 1005)
  l.move(200, 500, 1050)
  l.shift(1050)
  l.end(2000) // a slow lift: no fling
  l.heard({ t: 'scrolled', id: 46, y: 85 }, 2010)
  for (let t = 2020; t < 3000 && l.active; t += 16) l.shift(t)
  assert.equal(l.active, false)
  assert.deepEqual(said.at(-1), ['settle', 46])
})

test('a finger that stops before it leaves does not fling', () => {
  const l = scrolled()
  l.begin(200, 600, S, 1000)
  for (let i = 1; i <= 10; i++) l.move(200, 600 - i * 20, 1000 + i * 16)
  l.end(1160 + 150)
  assert.equal(l.shift(1600), (200 - 10) * S)
})
