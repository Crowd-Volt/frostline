// node --test review/canvas/tests/standing.test.ts
import assert from 'node:assert/strict'
import { registerHooks } from 'node:module'
import { test } from 'node:test'
import type { DeviceRow } from '../src/lib/contract.ts'
import type { Facts } from '../src/lib/standing.ts'
import type { CallEntry } from '../src/lib/host.ts'

// the page's files name each other without an ending, as its build reads them
registerHooks({ resolve: (name, from, next) => next(/^\.{1,2}\/[^.]+$/.test(name) ? name + '.ts' : name, from) })
const { lag, standing } = await import('../src/lib/standing.ts')
const { activity } = await import('../src/lib/activity.ts')

const row = (o: Partial<DeviceRow> = {}): DeviceRow => ({ name: 'one', app: 'Counter.app', state: 'ready', paused: false, label: null, agent: false, type: 'iPhone 17', standby: false, points: [402, 874], watched: true, driven: false, ...o })
const facts = (o: Partial<Facts> = {}): Facts => ({
  link: 'one', device: row(), was: { app: 'Counter', agent: false }, answered: true, lost: null, waiting: null, starting: null, behind: 0, stopping: false, holds: false,
  screen: 'shown', activity: { last: null, failing: 0, background: false }, grant: false, others: 0, now: 1_000_000, ...o,
})
const said = (o: Partial<Facts>) => standing(facts(o)).says

test('a phone that works has its name and nothing else', () => {
  assert.deepEqual(standing(facts()), { name: 'Counter', says: null, tone: 'quiet' })
})

test('a short wait says nothing, a longer one says what it waits for, a long one for how long', () => {
  const opening = { answered: false, device: undefined, was: null }
  assert.equal(said({ ...opening, waiting: 600 }), null)
  assert.equal(said({ ...opening, waiting: 1500 }), 'Connecting')
  assert.equal(standing(facts({ ...opening, waiting: 1500 })).since, undefined)
  assert.equal(standing(facts({ ...opening, waiting: 6200 })).since, 6)
  assert.equal(said({ waiting: 600 }), null)
  assert.equal(said({ waiting: 1500 }), 'Connecting')
})

test('a phone on its way says how far it is', () => {
  assert.equal(said({ device: row({ state: 'booting' }), starting: 800 }), 'Starting the phone')
  assert.equal(said({ device: row({ state: 'launching' }), starting: 2400 }), 'Opening the app')
  assert.equal(said({ device: undefined, starting: 100 }), 'Starting the phone')
})

test('a phone that ended can be started again, but not an agent’s, nor from a link to one phone', () => {
  assert.deepEqual([said({ device: undefined }), standing(facts({ device: undefined })).does], ['Ended', 'start'])
  assert.equal(standing(facts({ device: undefined, was: { app: 'Counter', agent: true } })).does, undefined)
  assert.equal(standing(facts({ device: undefined, was: { app: 'Counter', agent: true }, others: 2 })).does, 'devices')
  assert.equal(standing(facts({ device: undefined, grant: true })).does, undefined)
})

test('a link to a phone nobody knows names it, and leads to the others when there are some', () => {
  const s = standing(facts({ device: undefined, was: null, others: 1 }))
  assert.deepEqual([s.name, s.says, s.does], ['one', 'Not running', 'devices'])
})

test('a lost link is said before anything else, and why nothing can be done stands beside every action', () => {
  const s = standing(facts({ lost: 5200, device: row({ needs: { why: 'a code' } }) }))
  assert.deepEqual([s.says, s.since, s.away], ['Reconnecting', 5, 'No connection'])
  assert.equal(said({ lost: 300 }), null)
  assert.equal(said({ lost: 3000, answered: false }), 'Can’t reach your machine')
})

test('an agent: its newest call; what it asks; your hands on its phone', () => {
  const agent = row({ agent: true, name: 'a-one' })
  const last = { n: 1, row: { t: 990, argv: ['tap', 'Week'], result: { ok: true } } }
  const activity = { last, failing: 0, background: false }
  assert.equal(said({ device: agent, activity }), 'Tap “Week”')
  assert.equal(said({ device: agent, activity, now: 1_200_000 }), 'Tap “Week”, 3 min ago')
  assert.deepEqual([standing(facts({ device: { ...agent, needs: { why: 'Enter the code' } }, activity })).tone, said({ device: { ...agent, needs: { why: 'Enter the code' } } })], ['needs', 'Enter the code'])
  assert.deepEqual([said({ device: { ...agent, driven: 'you' }, holds: true }), standing(facts({ device: { ...agent, driven: 'you' }, holds: true })).does], ['You have control', 'back'])
  assert.equal(said({ activity }), null, 'what was done on your own phone you see on it')
})

test('another phone’s agent asks: said here only while this phone has nothing to say', () => {
  const asks = { app: 'Mail', why: 'Sign in' }
  assert.deepEqual([standing(facts({ asks })).name, standing(facts({ asks })).does], ['Mail', 'show'])
  assert.equal(standing(facts({ asks, behind: 3 })).name, 'Counter')
})

test("a viewer's stream is nothing done to the app", () => {
  const row = (...argv: string[]) => ({ row: { argv, result: { ok: true } } }) as unknown as CallEntry
  const tap = row('tap', 'General')
  assert.equal(activity([tap, row('scene'), row('live')]).last, tap)
})

test('your own hold never makes your phone somebody else’s', () => {
  // the host's list cannot tell whose hold it is, or left before this page had it
  assert.equal(said({ device: row({ driven: 'other' }), holds: true }), null)
  assert.equal(said({ device: row({ driven: 'other' }), holds: false }), 'In use')
})

test('a slow connection is said when it lasts, and until the picture has caught up', () => {
  const said: number[] = []
  for (const ms of [300, 1400, 2300, 1600, 3100, 4300, 3200, 1000, 900, 1500]) said.push(lag(ms, said.at(-1) ?? 0))
  assert.deepEqual(said, [0, 0, 2, 2, 2, 4, 4, 1, 0, 0])
})

test('a start that came to nothing says so, and what can be done', () => {
  const none = { device: undefined, others: 2 }
  const at = (o: Partial<Facts>) => { const s = standing(facts({ ...none, ...o })); return [s.says, s.does] }
  assert.deepEqual(at({ failed: { full: true } }), ['Your machine is full', 'room'])
  assert.deepEqual(at({ failed: { full: true }, others: 0 }), ['Your machine is full', 'again'], 'no phone here can go')
  assert.deepEqual(at({ failed: { full: false } }), ['Couldn’t start', 'again'])
  assert.deepEqual(at({ starting: 100, stops: 'Settings' }), ['Stopping Settings', undefined])
})
