// node --test review/canvas/tests/localscroll.test.ts (Node 22.18+ reads the types away)
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { LocalScroll, RoundTrip, waitFor } from '../src/lib/localscroll.ts'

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

// ---- a whole swipe on a slow link waits for the device's first move ------------------------------------------------------------
// round trips as the page measures them on review/tests/link/rig.sh (an input's answer): the link's RTT/loss each way
function trip(...ms: number[]): RoundTrip {
  const t = new RoundTrip()
  for (const m of ms) t.take(m)
  return t
}
const LAN = trip(4, 3, 5, 4, 3) // 0/0
const LOSSY5 = trip(280, 275, 290, 560, 280, 282) // 270/5: now and then a lost packet goes again
const LOSSY20 = trip(290, 560, 285, 850, 300, 570, 280) // 270/20

test('the wait is twice the round trip and four times its spread, never more than 3 s, and 0 before any input was answered', () => {
  assert.equal(waitFor(null), 0)
  assert.equal(waitFor(new RoundTrip()), 0)
  assert.ok(waitFor(LAN) < 50, `0/0: ${waitFor(LAN)}`)
  const w5 = waitFor(LOSSY5), w20 = waitFor(LOSSY20)
  assert.ok(w5 > 900 && w5 < w20, `270/5: ${w5}, 270/20: ${w20}`)
  assert.ok(w20 > 1400 && w20 < 3000, `270/20: ${w20}`)
  assert.equal(waitFor(trip(2500, 2600, 2400)), 3000)
  const t = trip(100)
  assert.deepEqual([t.srtt, t.rttvar], [100, 50]) // RFC 6298's first measure
  t.take(300)
  assert.deepEqual([t.srtt, t.rttvar], [125, 87.5])
  t.take(0)
  t.take(25000) // not a round trip
  assert.deepEqual([t.srtt, t.rttvar], [125, 87.5])
})

/** a whole swipe up of 200 points over 200 ms, up at 1200; then shift each frame till the drag ends. frames: [t, by] */
function swipe(wait: number, frames: [number, number][] = []) {
  const l = scrolled()
  l.wait = wait
  l.begin(200, 600, S, 1000, false)
  for (let t = 10; t <= 200; t += 10) l.move(200, 600 - t, 1000 + t)
  l.end(1200)
  const shifts: number[] = []
  let t = 1200
  for (; l.active && t < 9000; t += 16) {
    for (const [at, by] of frames) if (at > t - 16 && at <= t) l.frame(at, 1, by, AREA, t)
    shifts.push(l.shift(t))
  }
  return { l, shifts, ended: t - 1200 }
}

test('on a link that answers at once the wait changes nothing', () => {
  const today = swipe(0)
  const lan = swipe(waitFor(LAN))
  assert.deepEqual(lan.shifts, today.shifts)
  const caught = swipe(waitFor(LAN), [[1350, 300]])
  assert.deepEqual(caught.shifts, swipe(0, [[1350, 300]]).shifts)
  assert.ok(caught.l.stats.deviceAt > 0)
})

test('a device whose first move comes late on a lossy link is followed, not given up', () => {
  const late: [number, number][] = [[1200 + 1400, 150], [1200 + 1450, 300], [1200 + 1500, 450]]
  const today = swipe(0, late)
  assert.equal(today.l.stats.deviceAt, 0) // the drag had ended: the page snapped back, then the picture jumped
  const w = swipe(waitFor(LOSSY20), late)
  assert.ok(w.l.stats.deviceAt >= 1200 + 1400, 'the first moved picture was the device following the page')
  assert.notEqual(w.shifts[Math.floor(1300 / 16)], 0) // still leading 1.3 s after the finger left
})

test('a swipe the device never answers with a move eases back once the wait is over, at the latest at the cap', () => {
  const today = swipe(0)
  for (const t of [LOSSY5, LOSSY20, trip(2500, 2600, 2400)]) {
    const w = waitFor(t)
    const s = swipe(w)
    assert.ok(s.ended <= today.ended + w, `ended ${s.ended} ms after the finger, today ${today.ended} + wait ${w}`)
    assert.ok(s.ended <= 3000 + 160 + 32, `ended ${s.ended}: past the cap`)
    // no jump back: it eases from where the lead was
    const end = s.shifts.slice(-12).filter((x) => x)
    for (let i = 1; i < end.length; i++) assert.ok(Math.abs(end[i]) <= Math.abs(end[i - 1]), `eases: ${end}`)
    assert.ok(Math.abs(end[0]) > 100 && Math.abs(end.at(-1)!) < Math.abs(end[0]) / 2, `eases from the lead: ${end}`)
  }
})

test('a whole swipe on a screen the page has not seen scroll waits for its first moved picture, then follows', () => {
  const run = (wait: number) => {
    const l = new LocalScroll()
    l.wait = wait
    l.begin(200, 600, S, 1000, false)
    for (let t = 10; t <= 200; t += 10) l.move(200, 600 - t, 1000 + t)
    l.end(1200)
    let t = 1200
    for (; l.active && t < 1200 + 1400; t += 16) assert.equal(l.shift(t), 0) // nothing to move yet
    l.frame(2, 1, 150, AREA, t) // the device's first move shows where it scrolls
    return { l, r: l.shift(t + 16) }
  }
  const today = run(0)
  assert.equal(today.l.stats.deviceAt, 0) // ended at up + REST: the late picture jumps
  const w = run(waitFor(LOSSY20))
  assert.ok(w.l.stats.deviceAt > 0 && w.l.active)
  assert.ok(w.r > 0, `the page leads from there: ${w.r}`) // the fling, less what the device went
})

test('a drag the device had as it went (streamed) does not wait: its moves were on their way all along', () => {
  const run = (wait: number) => {
    const l = scrolled()
    l.wait = wait
    l.begin(200, 600, S, 1000)
    for (let t = 10; t <= 200; t += 10) l.move(200, 600 - t, 1000 + t)
    l.end(1200)
    let t = 1200
    for (; l.active && t < 9000; t += 16) l.shift(t)
    return t
  }
  assert.equal(run(waitFor(LOSSY20)), run(0))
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

test('while the device is drawn, the drawing\'s own lead has the finger, and no picture is moved', () => {
  const l = scrolled()
  const said: unknown[] = []
  let touched = 0
  l.touched = () => touched++
  l.trip = 100
  l.drawn = {
    d: null,
    down: (...a) => said.push(['down', ...a]),
    move: (...a) => said.push(['move', ...a]),
    up: (...a) => said.push(['up', ...a]),
    heard: (...a) => said.push(['heard', ...a]),
    step: (now) => { said.push(['step', now]); return true },
    drop: () => said.push(['drop']),
  }
  l.begin(200, 600, S, 1000, false)
  l.move(200, 500, 1050)
  l.heard({ t: 'scroller', id: 7, y: 0, rect: [0, 0, 402, 700] }, 1060)
  assert.equal(l.shift(1070), 0)
  l.end(1200)
  l.reset()
  assert.deepEqual(said, [['down', 200, 600, 1000], ['move', 200, 500, 1050], ['heard', { t: 'scroller', id: 7, y: 0, rect: [0, 0, 402, 700] }, 1060], ['step', 1070], ['up', 1200, 200 + 200 + 250], ['drop']])
  assert.equal(touched, 1)
  assert.equal(l.active, false)
  l.drawn = { ...l.drawn, d: {} }
  assert.equal(l.active, true)
})
