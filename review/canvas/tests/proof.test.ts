// node --test review/canvas/tests/proof.test.ts
import assert from 'node:assert/strict'
import { createHmac } from 'node:crypto'
import { readdirSync, readFileSync, statSync } from 'node:fs'
import { join } from 'node:path'
import { test } from 'node:test'
import { FRESH_MS, hmacHex, Proof, Unproven, notProven } from '../src/lib/proof.ts'

const TOKEN = 'T'.repeat(43)
const ORIGIN = 'http://127.0.0.1:7447'

function hmac(key: string, message: string): string {
  return createHmac('sha256', key).update(message).digest('hex')
}

interface Asked {
  url: string
  init: RequestInit
}

/** a server on ORIGIN as the page sees it: holding: the token it holds (null: it answers a proof with none) */
function server(holding: string | null, opts: { status?: number; host?: string; down?: boolean } = {}) {
  const asked: Asked[] = []
  const fetcher = (async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const url = String(input)
    asked.push({ url, init })
    if (opts.down) throw new TypeError('Failed to fetch')
    const u = new URL(url)
    if (u.pathname === '/v1/proof') {
      if (opts.status) return new Response('{}', { status: opts.status })
      const n = u.searchParams.get('n')!
      const proof = holding ? hmac(holding, `frostline-view proof ${opts.host || u.host} ${n}`) : 'f'.repeat(64)
      return Response.json({ proof })
    }
    return Response.json({ devices: [] })
  }) as typeof fetch
  return { asked, fetcher }
}

/** the requests of asked that carried the token, anywhere */
function carried(asked: Asked[]): Asked[] {
  return asked.filter((a) => (a.url + JSON.stringify(a.init)).includes(TOKEN))
}

test('the HMAC is RFC 2104 HMAC-SHA256, from WebCrypto and from the plain-JS fallback alike', async () => {
  for (const [key, message] of [
    ['key', 'The quick brown fox jumps over the lazy dog'],
    [TOKEN, 'frostline-view id'],
    ['k'.repeat(64), 'a block-long key'],
    ['κ'.repeat(70), 'a key longer than a block is hashed first: ünïcode'],
  ]) {
    const want = hmac(key, message)
    assert.equal(await hmacHex(key, message), want)
    assert.equal(await hmacHex(key, message, null), want, 'without crypto.subtle (plain http on a tailnet)')
  }
  assert.equal(await hmacHex('', '', null), hmac('', ''))
})

test('a server that holds the token is proven, and only then gets the token', async () => {
  const { asked, fetcher } = server(TOKEN)
  const p = new Proof(ORIGIN, TOKEN, { fetch: fetcher })
  const r = await p.request('/v1/devices', { cache: 'no-store' })
  assert.equal(r.status, 200)
  assert.equal(asked.length, 2)
  const ask = new URL(asked[0].url)
  assert.equal(ask.pathname, '/v1/proof')
  assert.match(ask.searchParams.get('k')!, /^[0-9a-f]{16}$/)
  assert.equal(ask.searchParams.get('k'), hmac(TOKEN, 'frostline-view id').slice(0, 16))
  assert.match(ask.searchParams.get('n')!, /^[0-9a-f]{32}$/)
  assert.deepEqual(carried(asked.slice(0, 1)), [], 'the proof question carries no token')
  assert.equal((asked[1].init.headers as Record<string, string>).Authorization, 'Bearer ' + TOKEN)
  assert.equal(await p.token(), TOKEN)
})

test('a server that does not hold the token, or answers for another address, gets nothing', async () => {
  for (const [what, s, why] of [
    ['another token', server('X'.repeat(43)), 'foreign'],
    ['no proof at all', server(null), 'foreign'],
    ["another address's proof (passed on from a server that listens elsewhere)", server(TOKEN, { host: '127.0.0.1:41733' }), 'foreign'],
    ['no such route', server(TOKEN, { status: 404 }), 'foreign'],
    ['another Host refused', server(TOKEN, { status: 421 }), 'foreign'],
    ['no such link there', server(TOKEN, { status: 401 }), 'token'],
    ['too many proofs', server(TOKEN, { status: 429 }), 'busy'],
    ['nothing listens', server(TOKEN, { down: true }), 'offline'],
  ] as const) {
    const p = new Proof(ORIGIN, TOKEN, { fetch: s.fetcher })
    await assert.rejects(p.request('/v1/devices'), (e: unknown) => e instanceof Unproven && e.why === why, what)
    assert.equal(await p.token(), null, what)
    assert.deepEqual(carried(s.asked), [], what)
    assert.ok(s.asked.every((a) => new URL(a.url).pathname === '/v1/proof'), what)
  }
})

test('the proof holds a while; a failed connection, or a stream that ended, has the next request prove the server again', async () => {
  let now = 1000
  const s = server(TOKEN)
  const p = new Proof(ORIGIN, TOKEN, { fetch: s.fetcher, now: () => now })
  const proofs = () => s.asked.filter((a) => a.url.includes('/v1/proof')).length
  await p.request('/v1/devices')
  await p.request('/v1/apps')
  assert.equal(proofs(), 1)
  now += FRESH_MS + 1
  await p.request('/v1/devices')
  assert.equal(proofs(), 2, 'a proof older than FRESH_MS is asked again')
  const ended = p.hold() // a stream opened on the proven server
  now += 10 * FRESH_MS
  await p.request('/v1/devices')
  assert.equal(proofs(), 2, 'an open stream keeps the proof')
  ended() // the stream ended: the server may have gone, and another listener taken its port
  await p.request('/v1/devices')
  assert.equal(proofs(), 3)
  p.lost() // a picture connection closed
  assert.equal(p.valid(), false)
  await p.token()
  assert.equal(proofs(), 4)
})

test('a request that cannot connect voids the proof: a squatter on the port after a restart gets nothing', async () => {
  let holder: string | null = TOKEN
  let down = false
  const asked: Asked[] = []
  const fetcher = (async (input: RequestInfo | URL, init: RequestInit = {}) => {
    const url = String(input)
    asked.push({ url, init })
    if (down) throw new TypeError('Failed to fetch')
    const u = new URL(url)
    if (u.pathname === '/v1/proof') {
      return Response.json({ proof: holder ? hmac(holder, `frostline-view proof ${u.host} ${u.searchParams.get('n')}`) : 'x' })
    }
    return Response.json({})
  }) as typeof fetch
  const p = new Proof(ORIGIN, TOKEN, { fetch: fetcher })
  await p.request('/v1/devices')
  down = true // the server ended
  await assert.rejects(p.request('/v1/devices'), TypeError)
  down = false
  holder = null // another account's process listens on the port now
  const before = asked.length
  await assert.rejects(p.request('/v1/devices'), (e: unknown) => e instanceof Unproven && e.why === 'foreign')
  assert.equal(await p.token(), null)
  assert.deepEqual(carried(asked.slice(before)), [])
})

test('one question at a time, however many requests wait on it', async () => {
  const s = server(TOKEN)
  const p = new Proof(ORIGIN, TOKEN, { fetch: s.fetcher })
  await Promise.all([p.request('/v1/devices'), p.request('/v1/apps'), p.token(), p.ensure()])
  assert.equal(s.asked.filter((a) => a.url.includes('/v1/proof')).length, 1)
})

test('no page source but lib/proof.ts writes an Authorization header or reads the token for a request', () => {
  const src = new URL('../src/', import.meta.url).pathname
  const files: string[] = []
  const walk = (dir: string) => {
    for (const name of readdirSync(dir)) {
      const path = join(dir, name)
      if (statSync(path).isDirectory()) walk(path)
      else if (/\.(ts|tsx)$/.test(name)) files.push(path)
    }
  }
  walk(src)
  const writers = files.filter((f) => /Authorization|Bearer/.test(readFileSync(f, 'utf8'))).map((f) => f.slice(src.length))
  assert.deepEqual(writers, ['lib/proof.ts'])
  const tiles = readFileSync(join(src, 'lib/tiles.ts'), 'utf8')
  assert.match(tiles, /this\.gate\.token\(\)/, 'a picture connection takes its token from the proof')
  assert.doesNotMatch(tiles, /private token/)
})

test('why nothing was sent is known from the opening’s own class of error too (src/boot.ts is a bundle of its own)', () => {
  class Unproven extends Error {
    readonly why = 'foreign'
    name = 'Unproven'
  }
  assert.equal(notProven(new Unproven()), 'foreign')
  assert.equal(notProven(new TypeError('Failed to fetch')), null)
})
