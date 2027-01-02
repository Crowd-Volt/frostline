// node --test review/canvas/tests/last.test.ts
import assert from 'node:assert/strict'
import { beforeEach, test } from 'node:test'
import { keep, type Last, lasts } from '../src/lib/last.ts'

const store = new Map<string, string>()
let room = Infinity
Object.assign(globalThis, {
  localStorage: {
    getItem: (k: string) => store.get(k) ?? null,
    setItem: (k: string, v: string) => {
      if (v.length > room) throw new Error('QuotaExceededError')
      store.set(k, v)
    },
  },
})
const phone = (name: string, at = 1): Last => ({ name, app: 'Secret App', up: 'secret', w: 402, h: 874, turn: 0, alone: true, at })
const picture = new TextEncoder().encode('the picture of a screen, longer than one block of the cipher, which has thirty-two bytes')
beforeEach(() => {
  store.clear()
  room = Infinity
})

test('a picture comes back whole for the link that kept it', async () => {
  keep('token-a', phone('one'), 'image/jpeg', picture)
  const [got] = lasts('token-a')
  assert.equal(got.app, 'Secret App')
  const blob = got.picture()!
  assert.equal(blob.type, 'image/jpeg')
  assert.deepEqual(new Uint8Array(await blob.arrayBuffer()), picture)
})

test('whoever has no such link reads neither the picture nor what it is of', () => {
  keep('token-a', phone('one'), 'image/jpeg', picture)
  assert.deepEqual(lasts('token-b'), [])
  const raw = store.get('frostline.last')!
  const seen = raw + JSON.parse(raw).map((k: { what: string; data: string }) => atob(k.what) + atob(k.data)).join()
  for (const word of ['token-a', 'Secret', 'one"', 'the picture']) assert.ok(!seen.includes(word), word)
})

test('the same picture is hidden another way each time', () => {
  keep('token-a', phone('one'), 'image/jpeg', picture)
  const first = JSON.parse(store.get('frostline.last')!)[0].data
  keep('token-a', phone('one'), 'image/jpeg', picture)
  const rows = JSON.parse(store.get('frostline.last')!)
  assert.equal(rows.length, 1, 'one picture a phone')
  assert.notEqual(rows[0].data, first)
})

test('six phones at most, the newest first, and fewer when the browser has no room', () => {
  for (let i = 0; i < 9; i++) keep('token-a', phone('p' + i, i), 'image/jpeg', picture)
  assert.deepEqual(lasts('token-a').map((l) => l.name), ['p8', 'p7', 'p6', 'p5', 'p4', 'p3'])
  room = 1400
  keep('token-a', phone('new', 99), 'image/jpeg', picture)
  assert.equal(lasts('token-a')[0].name, 'new')
  assert.ok(lasts('token-a').length < 6)
})

test('what somebody else wrote there breaks nothing', () => {
  for (const bad of ['{', '7', '[null,{"of":1}]', '[{"of":"x","salt":"","what":"%","type":"","data":"%"}]']) {
    store.set('frostline.last', bad)
    assert.deepEqual(lasts('token-a'), [])
  }
})
