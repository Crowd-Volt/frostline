// node --test review/canvas/tests/layout.test.ts
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { ASPECT, focusSize, grid, HAND_GAP_X, HAND_MIN_W, handSize, inHand } from '../src/lib/layout.ts'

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
