// node --test tools/lead.test.mjs: a list under the finger, and the phone that repeats the drag after it
import test from 'node:test'
import assert from 'node:assert/strict'
import { BARE, Lead } from '../lead.js'

test('while the phone repeats the drag the list stands where the finger left it', () => {
  const said = [], lead = new Lead((m) => said.push(m)), last = () => said.filter((m) => m.t === 'shift').at(-1)
  let now = 0, y = 100                                    // y: the phone's own place, as the drawer has it
  const drawn = () => y + last().dy + (last().from - y)   // tile.js lead(): counted from where the page measured
  lead.down(200, 700, now); lead.heard({ t: 'scroller', id: 7, y, rect: [0, 0, 402, 874] }, now)
  for (let i = 1; i <= 30; i++) { now += 10; lead.move(200, 700 - i * 10, now); lead.step(now) }
  now += 100; lead.move(200, 400, now); lead.up(now, 300); lead.step(now)   // held still, then up: no fling
  assert.equal(drawn(), 100 + 290)                        // 300 less the 10 a list does not follow
  for (let i = 1; i <= 29; i++) {
    now += 16; y += 10; assert.equal(drawn(), 390, 'the phone moved on and the page has not heard of it')
    lead.heard({ t: 'scrolled', id: 7, y }, now); lead.step(now); assert.equal(drawn(), 390)
  }
  for (let i = 0; i < 60; i++) { now += 16; lead.step(now) }
  assert.deepEqual([last().dy, y], [0, 390], 'and in the end it is the phone\'s own place')
})

test('the place is said again when only it changes', () => {
  const said = [], lead = new Lead((m) => said.push(m))
  lead.down(200, 700, 0); lead.heard({ t: 'scroller', id: 7, y: 0, rect: [0, 0, 402, 874] }, 0)
  lead.move(200, 600, 10); lead.step(10); lead.heard({ t: 'scrolled', id: 7, y: 20 }, 20); lead.move(200, 580, 20); lead.step(20)
  assert.deepEqual(said.filter((m) => m.t === 'shift').map((m) => [m.dy, m.from]), [[90, 0], [90, 20]])
})

test('flick after flick: the second finger finds the list where it stands, and the phone catches up with both', () => {
  const said = [], lead = new Lead((m) => said.push(m)), last = () => said.filter((m) => m.t === 'shift').at(-1)
  let now = 0, y = 0
  const drawn = () => y + last().dy + (last().from - y), flick = () => { for (let i = 1; i <= 10; i++) { now += 10; lead.move(200, 700 - i * 20, now); lead.step(now) } lead.up(now, 400); lead.step(now) }
  lead.down(200, 700, now); lead.heard({ t: 'scroller', id: 7, y, rect: [0, 0, 402, 874] }, now); flick()
  for (let i = 0; i < 10; i++) { now += 16; lead.step(now) }
  const stood = drawn(); assert.ok(stood > 190 + 250, String(stood))
  lead.down(200, 700, now); assert.equal(said.at(-1).t, 'pick', 'it is not told to let go'); lead.heard({ t: 'renamed', id: 7, to: 8 }, now)
  lead.heard({ t: 'scroller', id: 8, y, rect: [0, 0, 402, 874] }, now); assert.equal(last().id, 8); assert.ok(Math.abs(drawn() - stood) < 1)
  now += 10; lead.move(200, 660, now); lead.step(now); assert.ok(Math.abs(drawn() - stood - 30) < 1, 'and it follows from there')
})

test('a tap on a list that is still led lets it go to where the phone is', () => {
  const said = [], lead = new Lead((m) => said.push(m)), last = () => said.filter((m) => m.t === 'shift').at(-1)
  let now = 0
  lead.down(200, 700, now); lead.heard({ t: 'scroller', id: 7, y: 0, rect: [0, 0, 402, 874] }, now); now += 50; lead.move(200, 600, now); lead.step(now); lead.up(now, 300)
  now += 20; lead.step(now); lead.down(200, 400, now); lead.heard({ t: 'scroller', id: 7, y: 0, rect: [0, 0, 402, 874] }, now); assert.ok(last().dy > 80)
  now += 30; lead.up(now, 0); for (let i = 0; i < 60; i++) { now += 16; lead.step(now) }
  assert.equal(last().dy, 0); assert.equal(lead.d, null)
})

test('where the phone itself sees past the last row there is none: the list is not led there', () => {   // Settings' end at 318, its last row ends at 1080; its beginning at -168, the first row from -52
  for (const [y, from, to, way] of [[318, -52, 1080, 1], [-168, -52, 767, -1]]) {
    let now = 0, most = 0; const lead = new Lead((m) => { if (m.t === 'shift') most = Math.max(most, m.dy * way) })
    lead.down(200, 437 + way * 220, now); lead.heard({ t: 'scroller', id: 7, y, rect: [0, 0, 402, 874] }, now); lead.heard({ t: 'reach', id: 7, top: -52, last: null }, now); lead.heard({ t: 'rows', id: 7, from, to }, now)
    for (let i = 1; i <= 8; i++) { now += 16; lead.move(200, 437 + way * (220 - i * 55), now); lead.step(now) }
    lead.up(now, 700); for (let i = 0; i < 40; i++) { now += 16; lead.step(now) }
    assert.equal(most, 0)
  }
})

test('where a phone makes rows ahead of the glass a flick runs on through them without a word of the phone', () => {
  for (const [rows, most] of [[null, 0.6 * 874], [[1900, 2990], 0.6 * 874], [[1126, 3748], 874]]) for (const way of [1, -1]) {   // at 2000: no word of rows, the glass and a bit, a glass more on each side
    let now = 0, sent = 0; const lead = new Lead((m) => { if (m.t === 'shift') sent = m.dy })
    lead.down(200, 437 + way * 220, now); lead.heard({ t: 'scroller', id: 7, y: 2000, rect: [0, 0, 402, 874] }, now); if (rows) lead.heard({ t: 'rows', id: 7, from: rows[0], to: rows[1] }, now)
    for (let i = 1; i <= 8; i++) { now += 16; lead.move(200, 437 + way * (220 - i * 55), now); lead.step(now) }
    lead.up(now, 700); for (let i = 0; i < 40; i++) { now += 16; lead.step(now) }
    assert.ok(Math.abs(sent * way - most) < 3, `${sent} for ${way * most}`)
  }
})

test('a list is led no further than half of the glass past the rows that are there, and goes on when more come', () => {
  const said = [], lead = new Lead((m) => said.push(m)), dy = () => said.filter((m) => m.t === 'shift').at(-1)?.dy ?? 0
  let now = 0
  const flick = () => { lead.down(200, 700, now); lead.heard({ t: 'scroller', id: 7, y: 0, rect: [0, 0, 402, 874] }, now); for (let i = 1; i <= 10; i++) { now += 13; lead.move(200, 700 - i * 45, now); lead.step(now) } lead.up(now, 400); for (let i = 0; i < 12; i++) { now += 16; lead.step(now) } }
  flick(); assert.ok(dy() > 440, `${dy()}: what is there is not known`); lead.drop(); said.length = 0
  lead.down(200, 700, now); lead.heard({ t: 'scroller', id: 7, y: 0, rect: [0, 0, 402, 874] }, now); lead.heard({ t: 'rows', id: 7, from: 0, to: 900 }, now)
  for (let i = 1; i <= 10; i++) { now += 13; lead.move(200, 700 - i * 50, now); lead.step(now) } lead.up(now, 400)
  const most = 900 - 874 + 874 * BARE; assert.ok(Math.abs(dy() - most) < 1, `${dy()} for ${most}`)
  lead.heard({ t: 'rows', id: 7, from: 0, to: 1400 }, now); now += 16; lead.step(now); assert.ok(dy() > most && dy() < most + 120, `${dy()}: on, and no leap`)
  // back up from 2000, the rows from 1950 on
  lead.drop(); lead.down(200, 300, now); lead.heard({ t: 'scroller', id: 7, y: 2000, rect: [0, 0, 402, 874] }, now); lead.heard({ t: 'rows', id: 7, from: 1950, to: 2900 }, now)
  for (let i = 1; i <= 10; i++) { now += 13; lead.move(200, 300 + i * 50, now); lead.step(now) } assert.ok(Math.abs(dy() + 50 + 874 * BARE) < 1, String(dy()))
  // rows that end above the glass, as the phone has it: never back behind the phone
  lead.heard({ t: 'rows', id: 7, from: 2600, to: 2700 }, now); now += 16; lead.step(now); assert.ok(Math.abs(dy()) < 1, String(dy()))
})

test('a finger that comes down just as the list gets another number finds it where it stands', () => {   // MEASURED in films, 12-23: the place was no number, and the whole flick was not led
  const said = [], lead = new Lead((m) => said.push(m)); let now = 0
  lead.down(200, 700, now); lead.heard({ t: 'scroller', id: 7, y: 1000, rect: [0, 0, 402, 874] }, now); now = 50; lead.move(200, 500, now); lead.step(now); lead.up(now, 300)
  now = 60; lead.heard({ t: 'renamed', id: 7, to: 8 }, now); lead.down(200, 700, now); lead.heard({ t: 'scroller', id: 8, y: 1000, rect: [0, 0, 402, 874] }, now)
  now = 76; lead.move(200, 600, now); lead.step(now); const last = said.filter((m) => m.t === 'shift').at(-1); assert.deepEqual([last.id, last.from, last.dy], [8, 1000, 190 + 90])
})

test('a list whose end is not known goes on past its last row, as far as half of the glass; one whose end is known stops there', () => {
  const run = (last) => { const said = [], lead = new Lead((m) => said.push(m)); let now = 0; lead.down(200, 700, now); lead.heard({ t: 'scroller', id: 7, y: 0, rect: [0, 0, 402, 874] }, now); lead.heard({ t: 'reach', id: 7, top: 0, last }, now); lead.heard({ t: 'rows', id: 7, from: 0, to: 1142 }, now)
    for (let i = 1; i <= 10; i++) { now += 13; lead.move(200, 700 - i * 45, now); lead.step(now) } return said.filter((m) => m.t === 'shift').at(-1).dy }
  assert.equal(run(268), 268); assert.equal(run(null), 440)
})

test('the list has another number: what the page has it ahead by is said again', () => {
  const said = [], lead = new Lead((m) => said.push(m))
  lead.down(200, 700, 0); lead.heard({ t: 'scroller', id: 417, y: 0, rect: [0, 0, 402, 874] }, 0); lead.move(200, 600, 10); lead.step(10)
  lead.heard({ t: 'renamed', id: 417, to: 418 }, 20); lead.step(20); assert.deepEqual([said.at(-1).id, said.at(-1).dy], [418, 90])
})

test('a list is not led past its end, nor above its beginning; the phone\'s own bounce is shown', () => {
  const said = [], lead = new Lead((m) => said.push(m)), last = () => said.filter((m) => m.t === 'shift').at(-1)
  let now = 0, y = -62
  const drawn = () => y + (last() ? last().dy + last().from - y : 0), at = (v, frames = 1) => { y = v; for (let i = 0; i < frames; i++) { now += 16; if (!i) lead.heard({ t: 'scrolled', id: 7, y }, now); lead.step(now) } }
  const flick = (to) => { for (let i = 1; i <= 10; i++) { now += 13; lead.move(200, 500 + (to - 500) * i / 10, now); lead.step(now) } lead.up(now, 400); for (let i = 0; i < 20; i++) { now += 16; lead.step(now) } }
  lead.down(200, 500, now); lead.heard({ t: 'scroller', id: 7, y, rect: [0, 0, 402, 874] }, now); lead.heard({ t: 'reach', id: 7, top: 0, last: 600 }, now)
  flick(50); assert.ok(drawn() > 455 && drawn() <= 462.5, 'six tenths of its height ahead at most, and softly up to there: ' + drawn())
  at(300, 12); assert.equal(Math.round(drawn()), 600, 'its end'); at(560); assert.equal(Math.round(drawn()), 600); at(700); assert.equal(Math.round(drawn()), 700, 'the bounce'); at(634); assert.equal(Math.round(drawn()), 634)
  lead.down(200, 500, now); lead.heard({ t: 'scroller', id: 7, y, rect: [0, 0, 402, 874] }, now); lead.heard({ t: 'reach', id: 7, top: 0, last: 600 }, now)
  flick(850); const far = drawn(); assert.ok(far >= 109.5 && far < 117, String(far)); at(100, 15); assert.equal(Math.round(drawn()), 0, 'its beginning'); at(-62); assert.equal(Math.round(drawn()), -62)
})

// a phone that does the drag again and then lets the list go: its places come every 80 ms, 50 ms late
const fly = (more, pause = 0) => {
  const said = [], lead = new Lead((m) => said.push(m)), film = [], v = 1.6, begins = 200 + 250
  const place = (t) => t < begins ? 0 : t < begins + 150 ? (t - begins) / 150 * 230 : 230 + v * more * 499.5 * (1 - 0.998 ** (t - begins - 150))
  let now = 0, y = 0, next = 0
  lead.down(200, 700, 0); lead.heard({ t: 'scroller', id: 7, y: 0, rect: [0, 0, 402, 653] }, 0)
  for (let i = 1; i <= 15; i++) { now += 10; lead.move(200, 700 - i * 16, now); lead.step(now); film.push(lead.k.at + lead.k.sent) }
  lead.up(now, 402)
  for (; now < 6000; now += 1000 / 60) {
    if (now >= next && !(pause && now > 1100 && now < 1100 + pause)) { next = now + 80; const at = Math.round(place(now - 50) * 3) / 3; if (at !== y) { y = at; lead.heard({ t: 'scrolled', id: 7, y }, now) } }
    lead.step(now); film.push(lead.k ? lead.k.at + lead.k.sent : y)
  }
  const steps = film.slice(1).map((x, i) => x - film[i])
  return { most: Math.max(...steps), back: steps.reduce((a, d) => a + Math.max(0, -d), 0), stop: film.at(-1), phone: y, over: !lead.d }
}

test('the phone lets the list go farther, or less far, than the page thought: put right while it moves, no leap, and it ends where the phone is', () => {
  for (const more of [0.7, 0.85, 1, 1.2, 1.6]) {
    const f = fly(more), say = more + ' ' + JSON.stringify(f)
    assert.ok(f.over && f.stop === f.phone, say); assert.ok(f.most < 30, 'the finger went 27 points in a picture: ' + say); assert.ok(f.back < (more < 0.8 ? 90 : 25), say)
  }
})

test('the phone says nothing for a while in the middle of the flight: the list does not leave its way', () => {
  const f = fly(1.1, 400); assert.ok(f.over && f.stop === f.phone && f.most < 30 && f.back < 25, JSON.stringify(f))
})
