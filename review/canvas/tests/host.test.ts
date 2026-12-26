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
