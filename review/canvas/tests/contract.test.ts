// node --test review/canvas/tests/contract.test.ts
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { folds, pressed, testWords } from '../src/lib/contract.ts'

test('a phone that runs a test is covered while the server sends nothing of it, for everybody alike', () => {
  const words = 'This phone runs a test, so its screen is not shown. Click to see it and use it.'
  const phone = { test: true }
  assert.equal(testWords(phone, false, false, false), words)
  assert.equal(testWords(phone, false, false, true), 'Not shown during a test') // the tile in the list
  assert.equal(testWords(phone, false, true, false), 'Connecting…') // you just took the controls
  // the pictures come once somebody holds the controls: whoever holds them, and a second person who only watches
  for (const holds of [true, false]) for (const tile of [true, false]) assert.equal(testWords(phone, true, holds, tile), null)
})

test('what somebody types over a phone says that a person typed it', () => {
  assert.deepEqual(pressed('t'), { kind: 'type', text: 't', person: true })
  assert.deepEqual(pressed('Enter'), { kind: 'key', name: 'return', person: true })
  for (const key of ['Shift', 'F5', 'Dead']) assert.equal(pressed(key), null)
})

test('a phone with two screens can be folded the two ways it is not', () => {
  assert.deepEqual(folds('closed'), [['half', 'Half open'], ['open', 'Open']])
  assert.deepEqual(folds('half'), [['closed', 'Close'], ['open', 'Open']])
  assert.deepEqual(folds('open'), [['closed', 'Close'], ['half', 'Half open']])
})

test('a phone that runs no test is never covered by its words', () => {
  for (const d of [{}, { test: false }]) for (const live of [true, false]) assert.equal(testWords(d, live, false, false), null)
})
