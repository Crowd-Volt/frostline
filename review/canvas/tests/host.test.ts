// node --test review/canvas/tests/host.test.ts
import assert from 'node:assert/strict'
import { registerHooks } from 'node:module'
import { test } from 'node:test'

// the page's files name each other without an ending, as its build reads them. tiles.ts is only for a stream from the edge, and
// Node cannot take its types away: an empty one stands for it
registerHooks({
  resolve: (name, from, next) =>
    name === './tiles'
      ? { url: 'data:text/javascript,export class Tiles {}', shortCircuit: true }
      : next(/^\.{1,2}\/[^.]+$/.test(name) ? name + '.ts' : name, from),
})
Object.assign(globalThis, { location: new URL('http://127.0.0.1:1/') }) // the page's own address
const { Host } = await import('../src/lib/host.ts')

test('a new stream says anew which phones are live: what an earlier one said no longer counts', async () => {
  const host = new Host('http://127.0.0.1:1', 'T'.repeat(43))
  let says: object[] = []
  Object.assign(host, { authed: async () => new Response(says.map((r) => JSON.stringify(r) + '\n').join('')) })
  const stream = () => (host as unknown as { read(key: string, ac: AbortController): Promise<void> }).read('phone:frames', new AbortController())

  says = [{ device: 'phone', source: 'status', live: 1, w: 402, h: 874, session: 'a' }]
  await stream()
  assert.equal(host.isLive('phone'), true)
  // its live session ended while the page watched another phone, so nobody told the page; the server names only phones that are live
  says = []
  let drawn = 0
  host.subscribe(() => drawn++)
  await stream()
  assert.equal(host.isLive('phone'), false)
  assert.ok(drawn > 0) // and the page draws that, without waiting for its next look at the list
})

test('the server says whether the page draws; the link has the last word', async () => {
  const drawn = async (hash: string, says: object) => {
    Object.assign(globalThis, { location: new URL('http://127.0.0.1:1/' + hash) })
    const host = new Host('http://127.0.0.1:1', 'T'.repeat(43))
    Object.assign(host, { authed: async () => new Response(JSON.stringify({ devices: [], scope: 'grant', device: 'phone', ...says })) })
    await host.refresh()
    Object.assign(globalThis, { location: new URL('http://127.0.0.1:1/') })
    return host.drawn
  }
  assert.equal(await drawn('', {}), false)
  assert.equal(await drawn('', { drawn: true }), true)
  assert.equal(await drawn('#scene=0', { drawn: true }), false)
  assert.equal(await drawn('#scene=1', {}), true)
})

/** a host whose stream says what the test puts on it; paths: every stream it asked for */
function streaming() {
  Object.assign(globalThis, { window: globalThis })
  const host = new Host('http://127.0.0.1:1', 'T'.repeat(43))
  const paths: string[] = []
  const asked: [string, unknown][] = []
  let out: ReadableStreamDefaultController<Uint8Array>
  Object.assign(host, {
    authed: async (path: string, { signal, method, body: said }: { signal: AbortSignal; method?: string; body?: unknown }) => {
      if (method === 'POST') {
        asked.push([path, said])
        return new Response(null, { status: says.again })
      }
      paths.push(path)
      const body = new ReadableStream<Uint8Array>({ start: (c) => void (out = c) })
      signal.addEventListener('abort', () => out.error(new Error('aborted')))
      return new Response(body, { headers: { 'X-Frostline-Stream': '5f' } })
    },
  })
  const say = async (r: object) => {
    out.enqueue(new TextEncoder().encode(JSON.stringify(r) + '\n'))
    await wait(5)
  }
  return { host, paths, asked, say }
}
const says = { again: 200 }
const wait = (ms: number) => new Promise((f) => setTimeout(f, ms))

test('a tile that comes while the scene streams gets it from its start, and the page\'s other devices go on', async () => {
  const { host, paths, asked, say } = streaming()
  const off = host.watch('phone', ['frames', 'scene'])
  host.onSceneRecord('phone', () => {})
  await wait(90)
  assert.equal(paths.length, 1) // the first tile is there before the scene is
  const heard: unknown[] = []
  await say({ device: 'phone', source: 'scene', scene: 1, w: 402, h: 874 })
  host.onSceneRecord('phone', (rec) => heard.push(rec))
  await wait(90)
  assert.deepEqual(asked, [['/v1/stream/5f/again', '{"device":"phone"}']])
  await say({ device: 'phone', source: 'scene', scene: 1, w: 402, h: 874 })
  assert.equal(heard.length, 1)
  host.sceneAgain('phone') // the drawing stopped answering: the same
  await wait(90)
  assert.equal(asked.length, 2)
  assert.equal(paths.length, 1) // the page's stream is the one it was
  says.again = 404 // a server without this: the page opens its stream again
  host.sceneAgain('phone')
  await wait(90)
  assert.equal(paths.length, 2)
  says.again = 200
  off()
  await wait(90)
})

test('the beats of the stream say how far the page is behind', async () => {
  const { host, say } = streaming()
  const off = host.watch('phone', ['frames'])
  await wait(90)
  await say({ device: 'phone', source: 'status', live: 1, w: 402, h: 874, session: 'a' })
  assert.equal(host.behind('phone'), 0) // a server without beats says nothing of it
  await say({ at: performance.now() })
  assert.ok(host.behind('phone') < 100)
  await say({ at: performance.now() - 3000 }) // written three seconds before it came
  assert.ok(Math.abs(host.behind('phone') - 3000) < 100, `${host.behind('phone')}`)
  await say({ at: performance.now() })
  await wait(700) // and silence counts from the beat that is due
  assert.ok(Math.abs(host.behind('phone') - 200) < 100, `${host.behind('phone')}`)
  off()
  await wait(90)
})

test('a phone is shown as its app stands, whoever turned it, and the page hears when its app stayed', async () => {
  const { host, say } = streaming()
  const off = host.watch('phone', ['frames', 'calls'])
  await wait(90)
  await say({ device: 'phone', source: 'status', live: 1, w: 402, h: 874, session: 'a' })
  assert.deepEqual(host.stands('phone'), { w: 402, h: 874, turn: 0, asHeld: true })
  await say({ device: 'phone', source: 'status', orientation: 3 })
  assert.deepEqual(host.stands('phone'), { w: 874, h: 402, turn: 270, asHeld: false })
  // what you did is told as you saw it: up the shown screen is across the panel
  await say({ device: 'phone', source: 'input', input: 1, kind: 'swipe', ok: true, by: 'person', grant: 'host', x1: 100, y1: 437, x2: 300, y2: 437 })
  assert.deepEqual(host.calls('phone').at(-1)?.row.argv, ['swipe', '437', '302', '437', '102'])
  // a new live session says how it stands itself, or that it is not known yet
  await say({ device: 'phone', source: 'status', live: 1, w: 402, h: 874, session: 'a', orientation: 4 })
  assert.equal(host.stands('phone')?.turn, 90)
  await say({ device: 'phone', source: 'status', live: 1, w: 402, h: 874, session: 'b' })
  assert.equal(host.stands('phone')?.turn, 0)

  const heard: boolean[] = []
  const quiet = host.onStayed('phone', (upright) => heard.push(upright))
  const stayed = { device: 'phone', source: 'input', input: 0, kind: 'rotate', ok: true, followed: false, interface: 'portrait', by: 'person' }
  await say({ ...stayed, grant: 'host' })
  await say({ ...stayed, grant: 'another' }) // somebody else pressed it
  await say({ device: 'phone', source: 'status', screen: 'home' })
  await say({ ...stayed, grant: 'host' }) // the app is out of sight: nothing is known of it
  assert.deepEqual(heard, [true])
  quiet()
  off()
})

test('a host too busy to list its phones, or out of reach, takes none of them from the page', async () => {
  const host = new Host('http://127.0.0.1:1', 'T'.repeat(43))
  const row = { name: 'phone', app: 'Toy.app', state: 'ready', standby: false }
  let says = () => Response.json({ devices: [row], scope: 'host', device: null })
  Object.assign(host, { authed: async () => says(), appsAsked: true })
  await host.refresh()
  assert.deepEqual([host.status, host.devices.length, host.lostAt], ['ok', 1, null])
  says = () => Response.json({ error: 'busy' }, { status: 503 })
  await host.refresh()
  assert.deepEqual([host.status, host.devices.length, host.lostAt], ['ok', 1, null], 'busy: nothing is wrong with the link')
  says = () => {
    throw new TypeError('Failed to fetch')
  }
  await host.refresh()
  assert.deepEqual([host.status, host.devices.length], ['ok', 1])
  assert.notEqual(host.lostAt, null, 'the link is down, and since when')
  says = () => Response.json({ devices: [row], scope: 'host', device: null })
  await host.refresh()
  assert.equal(host.lostAt, null)
})

test('a tab that is reloaded goes on with the phone it held, though its give-back never got out', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout', 'Date'] })
  const kept = new Map<string, string>()
  const left: (() => void)[] = []
  Object.assign(globalThis, {
    window: globalThis, document: { hidden: false, addEventListener() {} },
    addEventListener: (what: string, f: () => void) => what === 'pagehide' && left.push(f),
    sessionStorage: { getItem: (k: string) => kept.get(k) ?? null, setItem: (k: string, v: string) => kept.set(k, v), removeItem: (k: string) => kept.delete(k) },
  })
  const row = { name: 'phone', app: 'Toy.app', state: 'ready', standby: false, driven: 'other' }
  const asked: unknown[] = []
  const page = () => {
    const host = new Host('http://127.0.0.1:1', 'T'.repeat(43))
    Object.assign(host, {
      appsAsked: true,
      authed: async (path: string, init?: RequestInit) => {
        if (init?.method === 'DELETE') throw new TypeError('Load failed')
        if (path.endsWith('/lease')) {
          asked.push(JSON.parse(init!.body as string).lease)
          return Response.json({ lease: 'L1' })
        }
        return Response.json({ devices: [row], scope: 'host', device: null })
      },
    })
    host.start()
    return host
  }
  await page().claim('phone')
  left.at(-1)!()
  const again = page()
  await again.refresh()
  assert.equal(again.devices[0].driven, false, 'its own hold is nobody else’s')
  await again.claim('phone')
  assert.deepEqual(asked, [null, 'L1'], 'the same lease goes on')
  // and the host's lease ends by itself: one that was left long ago is forgotten
  left.at(-1)!()
  t.mock.timers.tick(46_000)
  await page().claim('phone')
  assert.equal(asked.at(-1), null)
})

test('a full machine: a start says why it failed, and after one phone is stopped it starts', async (t) => {
  t.mock.timers.enable({ apis: ['setTimeout', 'Date'] })
  const settled = async () => { for (let i = 0; i < 20; i++) { t.mock.timers.tick(500); await new Promise((f) => setImmediate(f)) } }
  const host = new Host('http://127.0.0.1:1', 'T'.repeat(43))
  let rows = [{ name: 'one', app: 'Settings.app', state: 'ready', standby: false }]
  let full = true
  let late: number | null = null // the room comes back one refusal after the phone went
  const asked: string[] = []
  Object.assign(host, {
    appsAsked: true,
    authed: async (path: string, init?: RequestInit) => {
      if (init?.method) asked.push(`${init.method} ${path}`)
      if (init?.method === 'DELETE') { rows = []; late = 1; return Response.json({}, { status: 202 }) }
      if (init?.method === 'POST') { if (late !== null && late-- === 0) full = false; if (!full) rows = [{ name: 'two', app: 'Counter.app', state: 'ready', standby: false }]; return Response.json({ id: full ? 'j1' : 'j2' }, { status: 202 }) }
      if (path === '/v1/jobs') return Response.json({ jobs: [{ id: 'j1', state: 'failed', error: 'full', why: 'the box is full: 1 GiB is free' }, { id: 'j2', state: 'done' }] })
      return Response.json({ devices: rows, scope: 'host', device: null })
    },
  })
  await host.refresh()
  host.startDevice({ up: 'Counter', name: 'Counter' }, 'two')
  assert.equal(host.starting[0].app, 'Counter', 'at once')
  await settled()
  assert.deepEqual([host.starting.length, host.failed.get('two')], [0, { app: 'Counter', up: 'Counter', full: true, why: 'the box is full: 1 GiB is free' }])
  host.startDevice({ up: 'Counter', name: 'Counter' }, 'two', host.device('one'))
  assert.equal(host.starting[0].stops, 'Settings')
  assert.equal(host.failed.size, 0)
  await settled()
  assert.deepEqual(asked, ['POST /v1/devices', 'DELETE /v1/d/one', 'POST /v1/devices', 'POST /v1/devices'])
  assert.deepEqual([host.starting.length, host.failed.size, host.devices.map((d) => d.name)], [0, 0, ['two']])
})
