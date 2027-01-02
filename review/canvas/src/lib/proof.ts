// The page sends its token only to a server that first shows it holds that token. On a shared box every account's server
// listens on 127.0.0.1: while one account's server is down, another account's process may take its port, and then the open
// page, a reload or a reconnect would hand that process the token. So before its first request, and again after anything that
// could mean a new listener (a request that failed to connect, a stream that ended, a picture connection that closed), the page
// asks GET /v1/proof with a fresh nonce and the token's key id. Only a server holding the token can answer
// HMAC-SHA256(token, "frostline-view proof HOST NONCE"); HOST is the address this page asks, so the answer of a server that
// listens elsewhere does not pass here. The token itself never goes with the question.
//
// This file is the one place the page writes `Authorization`: every request with the token goes through Proof.request.
// @ts-expect-error plain JS, the page's SHA-256 where WebCrypto is missing
import { sha256Hex } from '../../../live/scene/sha256.js'

/** a proof holds this long on its own; a stream opened on the proven server holds it for as long as that stream stays open */
export const FRESH_MS = 5000

/** what asking for the proof found: ok, or why nothing was sent. foreign: the server there does not hold the token */
export type Proven = 'ok' | 'foreign' | 'token' | 'offline' | 'busy'

/** a request was not made: the server is not proven to hold the token */
export class Unproven extends Error {
  readonly why: Exclude<Proven, 'ok'>
  constructor(why: Exclude<Proven, 'ok'>) {
    super('not sent: ' + why)
    this.name = 'Unproven'
    this.why = why
  }
}

/** why a request was not made, or null when that is not what went wrong. By its name: the opening (src/boot.ts) is a bundle of
 *  its own, with a class of its own */
export const notProven = (e: unknown): Exclude<Proven, 'ok'> | null => (e instanceof Error && e.name === 'Unproven' ? (e as Unproven).why : null)

const encoder = new TextEncoder()

function hex(b: Uint8Array): string {
  return Array.from(b, (x) => x.toString(16).padStart(2, '0')).join('')
}

function unhex(h: string): Uint8Array {
  const out = new Uint8Array(h.length / 2)
  for (let i = 0; i < out.length; i++) out[i] = parseInt(h.slice(2 * i, 2 * i + 2), 16)
  return out
}

function joined(a: Uint8Array, b: Uint8Array): Uint8Array {
  const out = new Uint8Array(a.length + b.length)
  out.set(a)
  out.set(b, a.length)
  return out
}

/** HMAC-SHA256(key, message) in hex: WebCrypto where the page has it (loopback and https are secure contexts), else the
 *  page's plain-JS SHA-256 (a tailnet address over http is not one, and has no crypto.subtle) */
export async function hmacHex(key: string, message: string, subtle: SubtleCrypto | null = globalThis.crypto?.subtle ?? null): Promise<string> {
  const k = encoder.encode(key)
  const m = encoder.encode(message)
  if (subtle) {
    const ck = await subtle.importKey('raw', k as BufferSource, { name: 'HMAC', hash: 'SHA-256' }, false, ['sign'])
    return hex(new Uint8Array(await subtle.sign('HMAC', ck, m as BufferSource)))
  }
  const block = new Uint8Array(64) // RFC 2104
  block.set(k.length > 64 ? unhex(sha256Hex(k)) : k)
  const pad = (x: number) => block.map((b) => b ^ x)
  return sha256Hex(joined(pad(0x5c), unhex(sha256Hex(joined(pad(0x36), m)))))
}

/** the same two hex strings, compared in time that does not depend on where they differ */
function same(a: string, b: string): boolean {
  if (a.length !== b.length) return false
  let d = 0
  for (let i = 0; i < a.length; i++) d |= a.charCodeAt(i) ^ b.charCodeAt(i)
  return d === 0
}

export interface ProofOptions {
  fetch?: typeof fetch
  now?: () => number
  random?: (n: number) => Uint8Array
}

/** one token and the server it goes to */
export class Proof {
  /** where the page asks ('' for its own address) */
  readonly origin: string
  private readonly secret: string
  private at = -Infinity // when the last proof passed; -Infinity: none holds
  private holding = 0 // streams opened on the proven server and still open
  private asking: Promise<Proven> | null = null
  private readonly fetcher: typeof fetch
  private readonly now: () => number
  private readonly random: (n: number) => Uint8Array

  /** token: the page's (the host's, or a grant's) */
  constructor(origin: string, token: string, options: ProofOptions = {}) {
    this.origin = origin
    this.secret = token
    this.fetcher = options.fetch || ((input, init) => fetch(input, init))
    this.now = options.now || (() => performance.now())
    this.random = options.random || ((n) => crypto.getRandomValues(new Uint8Array(n)))
  }

  get hasToken(): boolean {
    return !!this.secret
  }

  /** the server answered for the token lately, and nothing since says the listener may have changed */
  valid(): boolean {
    return this.holding > 0 || this.now() - this.at < FRESH_MS
  }

  /** something says the listener may be another one now: the next request proves the server again */
  lost() {
    this.at = -Infinity
    this.holding = 0
  }

  /** a stream opened on the proven server: the proof holds while it is open; its end (returned) means the server may be gone */
  hold(): () => void {
    this.holding++
    let ended = false
    return () => {
      if (ended) return
      ended = true
      this.lost()
    }
  }

  /** prove the server holds the token, unless a proof holds now; one question at a time */
  ensure(): Promise<Proven> {
    if (!this.secret) return Promise.resolve('token')
    if (this.valid()) return Promise.resolve('ok')
    if (!this.asking) this.asking = this.ask().finally(() => (this.asking = null))
    return this.asking
  }

  /** the address this page asks, as its Host header names it */
  private host(): string {
    return (this.origin ? new URL(this.origin).host : location.host).toLowerCase()
  }

  private async ask(): Promise<Proven> {
    const nonce = hex(this.random(16))
    const key = (await hmacHex(this.secret, 'frostline-view id')).slice(0, 16)
    let r: Response
    try {
      r = await this.fetcher(`${this.origin}/v1/proof?k=${key}&n=${nonce}`, { cache: 'no-store', credentials: 'omit' })
    } catch {
      return 'offline'
    }
    if (r.status === 401) return 'token'
    if (r.status === 429) return 'busy'
    if (!r.ok) return 'foreign'
    const said = await r.json().catch(() => null)
    const want = await hmacHex(this.secret, `frostline-view proof ${this.host()} ${nonce}`)
    if (typeof said?.proof !== 'string' || !same(said.proof, want)) return 'foreign'
    this.at = this.now()
    return 'ok'
  }

  /** a request with the token, made only once the server is proven; a request that could not connect voids the proof */
  async request(path: string, init: RequestInit = {}): Promise<Response> {
    const proven = await this.ensure()
    if (proven !== 'ok') throw new Unproven(proven)
    const headers = { ...((init.headers as Record<string, string>) || {}), Authorization: 'Bearer ' + this.secret }
    try {
      return await this.fetcher(this.origin + path, { ...init, headers })
    } catch (e) {
      this.lost()
      throw e
    }
  }

  /** the token for a connection that carries it in its first message (the edge's picture connections): null unless proven */
  async token(): Promise<string | null> {
    return (await this.ensure()) === 'ok' ? this.secret : null
  }
}
