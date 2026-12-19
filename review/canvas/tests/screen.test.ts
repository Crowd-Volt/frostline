// node --test review/canvas/tests/screen.test.ts
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { screenOf, screenWords } from '../src/lib/screen.ts'

test('a held screen is named, a shown one is not, and an unknown word changes nothing', () => {
  assert.equal(screenWords('home'), 'At Home')
  assert.equal(screenWords('locked'), 'Locked')
  assert.equal(screenWords('stalled'), 'Not responding')
  assert.equal(screenWords('shown'), null)
  for (const w of ['home', 'locked', 'stalled', 'shown']) assert.equal(screenOf(w), w)
  for (const w of ['asleep', '', 'Locked', null, undefined, 1, { screen: 'locked' }]) assert.equal(screenOf(w), null)
})
