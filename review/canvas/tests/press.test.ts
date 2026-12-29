// node --test review/canvas/tests/press.test.ts
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { tapOf } from '../src/lib/press.ts'

test('a quick tap leaves its length to the server, a held one is as long as the finger was down', () => {
  assert.deepEqual(tapOf(10, 20, 70), { kind: 'tap', x: 10, y: 20 })
  assert.deepEqual(tapOf(10, 20, 299), { kind: 'tap', x: 10, y: 20 })
  assert.deepEqual(tapOf(10, 20, 800), { kind: 'tap', x: 10, y: 20, ms: 800 })
  assert.deepEqual(tapOf(10, 20, 60_000), { kind: 'tap', x: 10, y: 20, ms: 9900 })
})
