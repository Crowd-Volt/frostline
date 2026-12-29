// node --test review/canvas/tests/press.test.ts
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { OneFinger, tapOf } from '../src/lib/press.ts'

test('a quick tap leaves its length to the server, a held one is as long as the finger was down', () => {
  assert.deepEqual(tapOf(10, 20, 70), { kind: 'tap', x: 10, y: 20 })
  assert.deepEqual(tapOf(10, 20, 299), { kind: 'tap', x: 10, y: 20 })
  assert.deepEqual(tapOf(10, 20, 800), { kind: 'tap', x: 10, y: 20, ms: 800 })
  assert.deepEqual(tapOf(10, 20, 60_000), { kind: 'tap', x: 10, y: 20, ms: 9900 })
})

test('one finger drives: another that rests on the screen moves nothing, and its lift is not the first one’s', () => {
  const thumb = { button: 0, isPrimary: true, pointerId: 4 }
  const palm = { button: 0, isPrimary: false, pointerId: 5 }
  const f = new OneFinger()
  assert.equal(f.down(thumb), true)
  assert.equal(f.down(palm), false)
  assert.equal(f.is(palm), false)
  assert.equal(f.up(palm), false)
  assert.equal(f.is(thumb), true)
  assert.equal(f.up(thumb), true)
  assert.equal(f.up(thumb), false)
})

test('a lift that was never told does not lock the screen, and the right button is no finger', () => {
  const f = new OneFinger()
  f.down({ button: 0, isPrimary: true, pointerId: 4 })
  assert.equal(f.down({ button: 0, isPrimary: true, pointerId: 9 }), true)
  assert.equal(f.is({ pointerId: 9 }), true)
  assert.equal(new OneFinger().down({ button: 2, isPrimary: true, pointerId: 1 }), false)
})
