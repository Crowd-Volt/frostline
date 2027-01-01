// node --test review/canvas/tests/layout.test.ts
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { ASPECT, focusSize, grid, HAND_GAP_X, HAND_MIN_W, handSize, inHand, onItsSide, panelPoint, shape, shown, shownPoint, turnOf } from '../src/lib/layout.ts'

test('an iPhone either way and a small tablet upright are in the hand, a desk is not', () => {
  for (const [w, h] of [[390, 844], [430, 932], [375, 667], [844, 390], [932, 430], [768, 1024], [820, 1180]]) assert.equal(inHand(w, h), true, `${w}x${h}`)
  for (const [w, h] of [[1440, 900], [1280, 800], [1024, 768], [1920, 1080]]) assert.equal(inHand(w, h), false, `${w}x${h}`)
})

test('an open phone fills the hand: all of the width or all of the height that its buttons leave', () => {
  for (const [w, h] of [[390, 844], [430, 932], [375, 667], [390, 664], [844, 390], [768, 1024]]) {
    const s = handSize(w, h)
    assert.equal(s.sideways, w > h)
    assert.ok(s.w <= w && s.h <= h, `${w}x${h}: ${s.w}x${s.h} fits`)
    const room = s.sideways ? h : h - 48
    if (s.sideways) assert.ok(s.h > h - 8, `${w}x${h}: on its side the phone has the whole height, it is ${s.h}`)
    assert.ok(s.w === 402 || s.w > w - 4 || s.h > room - 20, `${w}x${h}: ${s.w}x${s.h} leaves nothing it could use`)
  }
  assert.ok(handSize(390, 844).w > 350)
})

test('on a desk an open phone is as large as it was', () => {
  assert.deepEqual(focusSize(1440 - 416 - 96, 900 - 132), { w: 353, h: 767 })
})

test('on an iPhone two phones of the list stand side by side, one has the page', () => {
  const list = (n: number) => grid(n, 390 - 32, 844 - 84, ASPECT, HAND_MIN_W, HAND_GAP_X)
  assert.deepEqual([list(1).cols, list(2).cols, list(5).cols], [1, 2, 2])
  assert.equal(list(1).w, 300)
  assert.ok(list(5).w * 2 + HAND_GAP_X <= 358)
})

// The page draws a phone in the shape of its screen: a click is a share of the picture, so a stretched one lands elsewhere than it looks.
test('a phone has the shape of its own screen, and the one of an iPhone 17 until it says so', () => {
  assert.deepEqual(shape(402, null), { height: 874, radius: 55 })
  assert.deepEqual(shape(201, { w: 402, h: 874 }), { height: 437, radius: 27 })
  assert.deepEqual(shape(466, { w: 466, h: 678 }), { height: 678, radius: 55 }) // a phone that folds, closed
  assert.deepEqual(shape(669, { w: 669, h: 951 }), { height: 951, radius: 55 }) // and opened
})

test('the phone in focus is as large as the window lets it, never above its own size', () => {
  assert.deepEqual(focusSize(2000, 2000), { w: 402, h: 874 })
  assert.deepEqual(focusSize(2000, 2000, 951 / 669, 669), { w: 669, h: 951 })
  assert.deepEqual(focusSize(900, 700, 951 / 669, 669), { w: 492, h: 699 })
})

test('a phone that folds is shown as the hand holds it: opened, its panel lies on its side', () => {
  const inner = { w: 669, h: 951 }
  const outer = { w: 466, h: 678 }
  assert.equal(onItsSide('open', inner), true)
  assert.equal(onItsSide('half', inner), true)
  assert.equal(onItsSide('open', outer), false) // told of the fold before the other screen's size has come
  assert.equal(onItsSide('closed', outer), false)
  assert.equal(onItsSide(null, inner), false) // a tablet stands as its panel does
  assert.equal(onItsSide('open', null), false)
  assert.deepEqual(shown(inner, turnOf(null, true)), { w: 951, h: 669 })
  assert.deepEqual(shown(outer, turnOf(null, false)), outer)
})

test('a click on the shown screen lands on the same spot of the panel', () => {
  const inner = { w: 669, h: 951 }
  // a quarter turn clockwise: the panel's top left corner is the shown screen's top right one
  assert.deepEqual(panelPoint(1, 0, inner, 90), { x: 0, y: 0 })
  assert.deepEqual(panelPoint(0, 0, inner, 90), { x: 0, y: 951 })
  assert.deepEqual(panelPoint(0, 1, inner, 90), { x: 669, y: 951 })
  assert.deepEqual(panelPoint(0.25, 0.5, { w: 400, h: 800 }, 0), { x: 100, y: 400 })
})

// The core's own rule (canon/go/domain/model/interface.go DisplayPoint), for a place 100 from the left and 50 from the top as the app has it.
test('a phone that was turned is shown with its app upright, and a click goes where the app is', () => {
  const panel = { w: 402, h: 874 }
  for (const [stands, size, want] of [
    [1, { w: 402, h: 874 }, { x: 100, y: 50 }],
    [2, { w: 402, h: 874 }, { x: 302, y: 824 }],
    [3, { w: 874, h: 402 }, { x: 352, y: 100 }], // landscape right: the device was turned to its left
    [4, { w: 874, h: 402 }, { x: 50, y: 774 }],
  ] as const) {
    const turn = turnOf(stands, false)
    assert.deepEqual(shown(panel, turn), size)
    const got = panelPoint(100 / size.w, 50 / size.h, panel, turn)
    assert.deepEqual({ x: Math.round(got.x), y: Math.round(got.y) }, want)
    const back = shownPoint(got.x, got.y, panel, turn)
    assert.deepEqual({ x: Math.round(back.x), y: Math.round(back.y) }, { x: 100, y: 50 })
  }
  assert.equal(turnOf(1, true), 0) // the inner screen of a phone that folds, turned upright
  assert.equal(turnOf(4, true), turnOf(null, true)) // and as it is held
})

test('in the hand a phone that folds is as large as the room lets its own shape be', () => {
  const s = handSize(390, 844, 951 / 669, 669)
  assert.deepEqual([s.w, s.h], [390, 554])
})
