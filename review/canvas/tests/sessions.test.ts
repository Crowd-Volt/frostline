// node --test review/canvas/tests/sessions.test.ts
import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { perSession, Sessions } from '../src/lib/sessions.ts'

test('a tile hears when its name serves another session, not when the first is seen (SEC-3337 M2)', () => {
  const s = new Sessions()
  const heard: string[] = []
  const off = s.onChange('phone', () => heard.push('phone'))
  s.onChange('other', () => heard.push('other'))
  assert.equal(s.serve('phone', 'a'), true)
  assert.deepEqual(heard, []) // the first: the tile's feed is this session's from its start
  assert.equal(s.serve('phone', 'a'), false)
  s.serve('phone', 'b')
  assert.deepEqual(heard, ['phone'])
  s.serve('phone', null)
  assert.deepEqual(heard, ['phone', 'phone'])
  s.serve('phone', 'c') // after none: a fresh tile already started when the last one ended
  assert.deepEqual(heard, ['phone', 'phone'])
  s.serve('phone', 'd')
  off()
  s.serve('phone', 'e')
  assert.deepEqual(heard, ['phone', 'phone', 'phone'])
})

test("a tile's scene starts over when its name serves another session, and stops with the tile (SEC-3337 M2)", () => {
  const s = new Sessions()
  const log: string[] = []
  let n = 0
  s.serve('phone', 'a')
  const stop = perSession(
    (fn) => s.onChange('phone', fn),
    () => {
      const run = ++n
      log.push(`start ${run}`)
      return () => log.push(`stop ${run}`)
    },
  )
  s.serve('other', 'x')
  s.serve('phone', 'a')
  assert.deepEqual(log, ['start 1'])
  s.serve('phone', 'b')
  assert.deepEqual(log, ['start 1', 'stop 1', 'start 2']) // the last session's renderer ends before the new one starts
  stop()
  s.serve('phone', 'c')
  assert.deepEqual(log, ['start 1', 'stop 1', 'start 2', 'stop 2'])
})

test('SceneLayer draws each session through perSession (SEC-3337 M2)', () => {
  const src = readFileSync(new URL('../src/components/SceneLayer.tsx', import.meta.url), 'utf8')
  assert.match(src, /return perSession\(\(fn\) => host\.onSessionChange\(device, fn\), \(\) => drawScene\(el, host, device\)\)/)
})
