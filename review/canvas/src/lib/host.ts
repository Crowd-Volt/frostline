// The page's one connection to a Frostline host (CONTRACT v1): the device list, one multiplexed stream, leases and input.
// Frames never pass through React: a phone subscribes to its device's pictures and draws them itself.
import { type Screen, screenOf } from './screen'
import { Sessions } from './sessions'
import { LocalScroll, waitFor } from './localscroll'
import { appName, upName } from './contract'
import type { CallRow, DeviceRow, DevicesReply, InputBody, Kind, Orientation, StreamRecord } from './contract'
import { type Edge, type LinkWords, Tiles } from './tiles'
import { pictureMedia } from './media'
import { onItsSide, shown, shownPoint, type Turn, turnOf } from './layout'
import { notProven, Proof, type Proven } from './proof'
import { keep } from './last'
import { type Opening, takeToken, TOKEN_KEY } from './opening'

/** a device's screen as it is now: something a canvas can draw */
export type Picture = ImageBitmap | HTMLCanvasElement

export interface CallEntry {
  n: number
  row: CallRow
  /** a person made it: you (this page's link sent it) or someone (another link). Unset for an agent's call, a flow's, and a
   *  shell's (the core says person, but no page sent it) */
  who?: 'you' | 'someone'
  /** an agent's call a person's hold refused: it never ran, and the agent waits */
  held?: boolean
  /** what you told the agent as you gave it back: this page's own words (the host keeps them out of the call row) */
  note?: string
}

interface Live {
  size: { w: number; h: number } | null
  /** how the app stands on the panel, as the live session last said */
  orientation: Orientation | null
  live: boolean
  /** its screen, as the live session last said: held (no frame comes) or shown */
  screen: Screen
  /** the device session the picture is of: a later device with the same name is another one */
  session: string | null
  bitmap: Picture | null
  /** when the device rendered that picture, as live.py said (lib/media.ts); behind the edge the edge says it */
  media?: number
  behind: number
  drawDue: boolean
  seq: number
  calls: CallEntry[]
  seen: Set<string>
}

export type LeaseResult = { ok: true } | { ok: false; why: string; message?: string }

/** a device you asked the host to start, until it is listed (or its job failed) */
export interface Starting {
  name: string
  app: string
  up: string
  job: string | null
  since: number
  /** the app of the phone that is stopped first, to make room */
  stops?: string
  /** how often a full machine is asked again: what a stopped phone held may take a moment to come back */
  again?: number
}
/** a start that came to nothing */
export interface Failed {
  app: string
  up: string
  /** the machine has no room for one more */
  full: boolean
  /** the core's own words */
  why: string
}

const KEEP_CALLS = 400
/** how a stream carries a device's pictures (Host.pictures) */
export type Pictures = 'all' | 'slow' | 'none'

/** the link asks for the probes' hooks on globalThis (#probe=1): never in an ordinary page, where any script of the origin
 *  could reach the renderer through them */
export const probing = typeof location !== 'undefined' && new URLSearchParams(location.hash.slice(1)).get('probe') === '1'

const BEAT_MS = 500 // live.py's BEAT_S: with --drawn the stream says this often when it was written
const REST_MS = 20_000 // a hidden page keeps its streams this long: a look at another tab costs nothing

const ASK_MS = 6000 // the device list takes a fifth of a second here; over the farthest link a few trips more
const QUIET_MS = 14_000 // the stream says something at least every 10 s (live.py's PING_S): silent for longer, its line is gone
const KEEP_MS = 3000 // a phone's picture is kept for its next opening so long after it came

/** a device row's app is the bundle's folder ("wikipedia.app"); /v1/apps names it by what it is started with ("wikipedia") */
function withDisplay(x: DeviceRow, names: Map<string, string>): DeviceRow {
  const up = (x.app || '').replace(/\.app$/i, '')
  const display = names.get(up) || (up === 'Preferences' ? 'Settings' : undefined) // iOS's own app, as the phone names it
  return display ? { ...x, display } : x
}

const HELD_KEY = 'frostline.held' // sessionStorage: this tab only
const LEASE_MS = 45_000 // live.py's LEASE_S
const GONE_MS = 30_000 // a phone that is stopped is off the host's list by then

function heldBefore(): Map<string, string> {
  try {
    const got = JSON.parse(sessionStorage.getItem(HELD_KEY) || 'null')
    sessionStorage.removeItem(HELD_KEY)
    return new Map(got && Date.now() - got.at < LEASE_MS ? Object.entries(got.ids as Record<string, string>) : [])
  } catch {
    return new Map()
  }
}

export class Host {
  readonly origin: string
  private readonly token: string
  /** every request with the token goes through it: none before the server proved it holds the token (lib/proof.ts) */
  private readonly proof: Proof
  devices: DeviceRow[] = []
  scope: 'host' | 'grant' = 'host'
  grantDevice: string | null = null
  /** a take-over link's own grant id, as its inputs carry it on the stream */
  grantId: string | null = null
  private inputs = 0
  private told = new Map<string, string>() // a give-back's note, until its call row comes
  private gaveBack = new Map<string, number>() // the ask (its start) a give-back answers: hidden from the click on, also in a list read before it ended
  replay = false
  /** foreign: the server on this address could not show it holds this page's token, so the page sent it nothing */
  status: 'connecting' | 'ok' | 'token' | 'offline' | 'foreign' = 'connecting'
  version = 0

  private live = new Map<string, Live>()
  private frameSubs = new Map<string, Set<(b: Picture | null) => void>>()
  private sessions = new Sessions()
  private scrolls = new Map<string, LocalScroll>()
  private stayedSubs = new Map<string, Set<(upright: boolean) => void>>()
  private sceneSubs = new Map<string, Set<(part: Uint8Array) => void>>()
  // the scene's own records, as live.py sends them when no edge stands between (the edge sends parts instead: sceneSubs)
  private sceneRecSubs = new Map<string, Set<(rec: StreamRecord, body: Uint8Array | null) => void>>()
  // the stream the page reads now (live.py's X-Frostline-Stream), and how each device's pictures are on it, when not 'all'
  private streamId: string | null = null
  private picturesSet = new Map<string, Pictures>()
  // the newest scene stream a tile opened for each name, on this link to the edge: a tile made later asks for it again
  private sceneStreams = new Map<string, number>()
  private sceneLinkSubs = new Set<() => void>()
  /** the devices whose scene has begun on this stream, and whether a tile came after that: it needs the scene from its start */
  private sceneFed = new Set<string>()
  private anew = false
  /** the stream's beats (--drawn): the quickest one's way, how much longer the last one took, and when it came */
  private beat: { least: number; lag: number; heard: number } | null = null
  /** what the link says of drawing: scene=1, scene=0, or nothing, and then the server says it (`frostline view --drawn`) */
  private readonly sceneWord = new URLSearchParams(location.hash.slice(1)).get('scene')
  /** the page draws devices from their scene where it can: a picture stays under it, and is cut from where not */
  drawn = this.sceneWord === '1'
  /** ms from an input to the server's answer, as they come */
  trip = 300
  private listeners = new Set<() => void>()
  private interest = new Map<number, { name: string; kinds: Kind[] }>()
  private nextInterest = 1
  private streamKey = ''
  private streamAbort: AbortController | null = null
  private tiles: Tiles | null = null
  private heardAt = 0 // when the link last said how old the pictures are
  private restreamTimer = 0
  private restTimer = 0
  private resting = false // nobody has seen the page for a while: it streams only what it drives
  private pollTimer = 0
  private bumpQueued = false
  /** the leases this tab had before it was reloaded, while the host may still keep them */
  private before = new Map<string, string>()
  private leases = new Map<string, { id: string; since: number; renew: number }>()
  starting: Starting[] = []
  /** the starts that failed, by the phone's name, until it is started again */
  failed = new Map<string, Failed>()
  /** devices this page asked to stop, until they leave the list */
  stopping = new Set<string>()
  /** the host's installed apps (host scope; null until loaded, [] when it cannot list them) */
  apps: { up: string; name: string }[] | null = null
  private appsAsked = false
  private jobsTimer = 0

  /** what the opening asked for before this page's code was there (lib/opening.ts): read once, in place of asking again */
  private opening: Opening | null
  /** since when nothing comes from the host (performance.now), or null while it does */
  lostAt: number | null = null
  private bytesAt = 0
  private stream_ = false // a stream is open
  private soon = false // the host is there and was too busy to list its phones: ask again soon, and keep what it said last
  private ready: Set<string> | null = null // the phones that were up when the host last answered
  private letGo = new Map<string, number>() // when this page gave a phone back: the host's list says so a moment later
  private keeping = new Map<string, { type: string; data: Uint8Array }>()

  constructor(origin = '', token = '', opening: Opening | null = null) {
    this.origin = origin
    this.token = token
    this.opening = opening
    this.proof = opening?.proof ?? new Proof(origin, token)
  }

  /** the server was not proven to hold the token: nothing was sent, and the page says why. A server that does not know the
   *  token is not trusted to make the tab forget it either */
  private unproven(why: Exclude<Proven, 'ok'>) {
    if (why === 'foreign' || why === 'token') this.status = why
    else this.away()
    this.bump()
  }

  /** a request with the token, to a proven server only (lib/proof.ts); throws Unproven, having said why, when it is not */
  private async authed(path: string, init: RequestInit = {}): Promise<Response> {
    try {
      return await this.proof.request(path, init)
    } catch (e) {
      const why = notProven(e)
      if (why) this.unproven(why)
      throw e
    }
  }

  /** the host refused the token: the tab forgets it too, so a reload asks for a new one. Only the page's own
   * token: a take-over's grant was never stored. */
  private refused() {
    this.status = 'token'
    if (this.token && sessionStorage.getItem(TOKEN_KEY) === this.token) sessionStorage.removeItem(TOKEN_KEY)
  }

  /** with what the opening already has (src/boot.ts), or from the address alone where no opening ran */
  static fromPage(): Host {
    const o = globalThis.frostlineOpening
    return o ? new Host('', o.token, o) : new Host('', takeToken())
  }

  /** nothing comes from the host, or it does again */
  private heard(comes: boolean) {
    const lost = comes ? null : (this.lostAt ?? performance.now())
    if (lost === this.lostAt) return
    this.lostAt = lost
    this.bump()
  }

  // ---- React glue ------------------------------------------------------------------------------------------------
  subscribe = (fn: () => void) => {
    this.listeners.add(fn)
    return () => this.listeners.delete(fn)
  }
  snapshot = () => this.version
  private bump() {
    if (this.bumpQueued) return
    this.bumpQueued = true
    queueMicrotask(() => {
      this.bumpQueued = false
      this.version++
      for (const fn of this.listeners) fn()
    })
  }

  // ---- devices ---------------------------------------------------------------------------------------------------
  start() {
    if (this.pollTimer) return
    let turn = 0
    this.before = heldBefore()
    setTimeout(() => this.before.clear(), LEASE_MS)
    const loop = async () => {
      const mine = ++turn
      await this.refresh()
      if (mine !== turn) return // another one began meanwhile
      // a line that says nothing for longer than it ever does is gone, whatever the browser thinks of it
      if (this.stream_ && !document.hidden && performance.now() - this.bytesAt > QUIET_MS) this.streamAbort?.abort()
      this.pollTimer = window.setTimeout(loop, document.hidden ? 10000 : this.lostAt === null && !this.soon ? 3000 : 1000)
    }
    loop()
    addEventListener('online', () => {
      clearTimeout(this.pollTimer)
      loop()
    })
    addEventListener('offline', () => this.heard(false))
    const seen = () => {
      clearTimeout(this.restTimer)
      if (document.hidden) {
        this.restTimer = window.setTimeout(() => {
          this.resting = true
          this.restream()
        }, REST_MS)
        return
      }
      this.resting = false
      this.restream()
      this.refresh()
    }
    document.addEventListener('visibilitychange', seen)
    if (document.hidden) seen()
    addEventListener('pagehide', () => {
      // a reload: what this tab held it goes on holding, should the give-back not get out (Safari lets none out of a reload)
      if (this.leases.size) sessionStorage.setItem(HELD_KEY, JSON.stringify({ at: Date.now(), ids: Object.fromEntries([...this.leases].map(([name, l]) => [name, l.id])) }))
      for (const name of [...this.leases.keys()]) this.release(name, undefined, true)
    })
  }

  async refresh() {
    if (!this.token) {
      this.status = 'token'
      this.bump()
      return
    }
    try {
      const early = this.opening?.devices
      if (this.opening) this.opening.devices = null
      this.soon = false
      const r = await (early ?? this.authed('/v1/devices', { cache: 'no-store', signal: AbortSignal.timeout(ASK_MS) }))
      if (r.status === 401) {
        this.refused()
      } else if (r.ok) {
        const d: DevicesReply = await r.json()
        this.scope = d.scope
        this.grantDevice = d.device
        this.grantId = d.grant ?? null
        this.replay = !!d.replay
        if (this.sceneWord === null) this.drawn = !!d.drawn
        this.status = 'ok'
        if (this.stream_ || !this.streamKey) this.heard(true)
        if (!this.appsAsked && this.scope === 'host' && !this.replay) this.loadApps()
        const names = new Map((this.apps || []).map((a) => [a.up, a.name]))
        this.devices = (d.devices || []).filter((x) => !x.standby && x.state !== 'standby').map((x) => this.withAsk(withDisplay(x, names))).map((x) => (x.driven === 'other' && (this.before.has(x.name) || performance.now() - (this.letGo.get(x.name) ?? -Infinity) < 5000) ? { ...x, driven: false } : x))
        // a device that is gone takes your control of it along (no renewals for it, no "You have control" left behind)
        for (const [name, l] of [...this.leases]) {
          if (this.devices.some((x) => x.name === name)) continue
          clearTimeout(l.renew)
          this.leases.delete(name)
        }
        // a phone this page waits for is there (again): a new stream asks for its picture now, not at the server's next look
        if (this.stream_ && this.ready && this.devices.some((x) => x.state === 'ready' && !this.ready!.has(x.name) && !this.isLive(x.name) && [...this.interest.values()].some((i) => i.name === x.name))) {
          this.anew = true
          this.restream()
        }
        this.ready = new Set(this.devices.filter((x) => x.state === 'ready').map((x) => x.name))
        for (const name of [...this.stopping]) if (!this.devices.some((x) => x.name === name)) this.stopping.delete(name)
      } else if (r.status === 503) this.soon = true
      else this.away()
    } catch (e) {
      const why = notProven(e) // (the opening asked before this page could say why it was refused)
      if (why) this.unproven(why)
      else this.away()
    }
    this.bump()
  }

  /** the host did not answer. Once it has, what it said stays on the page: the phones are still there, the link is not */
  private away() {
    if (this.status === 'connecting') this.status = 'offline'
    this.heard(false)
  }

  device(name: string): DeviceRow | undefined {
    return this.devices.find((d) => d.name === name)
  }

  private async loadApps() {
    this.appsAsked = true
    try {
      const r = await this.authed('/v1/apps', { cache: 'no-store' })
      const j = r.ok ? await r.json() : { apps: [] }
      this.apps = [...(j.apps || [])].sort((a: { up: string; name: string }, b: { up: string; name: string }) => a.name.localeCompare(b.name, undefined, { sensitivity: 'base' }) || a.up.localeCompare(b.up))
    } catch {
      this.apps = []
    }
    const names = new Map((this.apps || []).map((a) => [a.up, a.name]))
    this.devices = this.devices.map((x) => withDisplay(x, names))
    this.bump()
  }

  // ---- starting a device ------------------------------------------------------------------------------------------
  /** POST /v1/devices; the device is "starting" at once, until /v1/devices lists it or its start fails (this.failed).
   *  stop: this phone goes first, to make room */
  async startDevice(app: { up: string; name: string }, name: string, stop?: DeviceRow): Promise<void> {
    const s: Starting = { name, app: app.name, up: app.up, job: null, since: Date.now(), stops: stop && appName(stop) }
    this.failed.delete(name)
    this.starting = [...this.starting.filter((x) => x.name !== name), s]
    this.bump()
    if (stop) {
      if (!(await this.gone(stop.name))) return this.couldNot(s, `${appName(stop)} could not be stopped`)
      s.stops = undefined
      s.since = Date.now()
      s.again = 3
      this.bump()
    }
    return this.askFor(s)
  }

  private async askFor(s: Starting): Promise<void> {
    if (!this.starting.includes(s)) return
    let r: Response
    try {
      r = await this.authed('/v1/devices', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ app: s.up, name: s.name }),
      })
    } catch {
      return this.couldNot(s, 'Your machine did not answer')
    }
    const j = await r.json().catch(() => ({}))
    if (!r.ok) return this.couldNot(s, j.message || j.error || `Your machine said ${r.status}`)
    s.job = j.id || null
    this.pollJobs()
  }

  private couldNot(s: Starting, why: string, full = false) {
    this.starting = this.starting.filter((x) => x !== s)
    this.failed.set(s.name, { app: s.app, up: s.up, full, why })
    this.bump()
  }

  /** stop a phone and wait until the host no longer lists it */
  private async gone(name: string): Promise<boolean> {
    if (!(await this.stop(name))) return false
    for (const since = Date.now(); Date.now() - since < GONE_MS; ) {
      await new Promise((f) => setTimeout(f, 500))
      await this.refresh()
      if (this.status === 'ok' && !this.devices.some((d) => d.name === name)) return true
    }
    this.stopping.delete(name)
    return false
  }

  private pollJobs() {
    if (this.jobsTimer) return
    const tick = async () => {
      this.jobsTimer = 0
      if (!this.starting.length) return
      let jobs: { id: string; state: string; why?: string; error?: string }[] = []
      try {
        const r = await this.authed('/v1/jobs', { cache: 'no-store' })
        if (r.ok) jobs = (await r.json()).jobs || []
      } catch {
        /* the next tick asks again */
      }
      await this.refresh()
      const still: Starting[] = []
      const failed: [Starting, string, boolean][] = []
      for (const s of this.starting) {
        const job = s.job ? jobs.find((x) => x.id === s.job) : undefined
        const listed = this.devices.some((d) => d.name === s.name)
        if (job?.state === 'failed' && job.error === 'full' && s.again) {
          s.again--
          s.job = null
          still.push(s)
          setTimeout(() => this.askFor(s), 2000)
        } else if (job?.state === 'failed') failed.push([s, job.why || 'It gave no reason', job.error === 'full'])
        else if (listed && job?.state !== 'running') continue
        else still.push(s)
      }
      this.starting = still
      for (const f of failed) this.couldNot(...f)
      this.bump()
      if (still.length) this.jobsTimer = window.setTimeout(tick, 1500)
    }
    this.jobsTimer = window.setTimeout(tick, 700)
  }

  // ---- what the page watches -------------------------------------------------------------------------------------
  /** say which of a device's sources a component needs; returns the function that takes it back */
  watch(name: string, kinds: Kind[]): () => void {
    const id = this.nextInterest++
    this.interest.set(id, { name, kinds })
    this.restream()
    return () => {
      this.interest.delete(id)
      this.restream()
    }
  }

  private wanted(): string {
    const m = new Map<string, Set<Kind>>()
    for (const { name, kinds } of this.interest.values()) {
      if (this.resting && !this.leases.has(name)) continue
      const s = m.get(name) || new Set<Kind>()
      kinds.forEach((k) => s.add(k))
      m.set(name, s)
    }
    return [...m.entries()]
      .sort(([a], [b]) => a.localeCompare(b))
      .map(([n, k]) => `${encodeURIComponent(n)}:${[...k].sort().join('%2B')}`)
      .join(',')
  }

  private restream() {
    clearTimeout(this.restreamTimer)
    this.restreamTimer = window.setTimeout(() => {
      const key = this.wanted()
      if (key === this.streamKey && this.streamAbort && !this.anew) return
      this.anew = false
      this.streamAbort?.abort()
      this.streamAbort = null
      this.streamKey = key
      if (!key || !this.token) return
      const ac = new AbortController()
      this.streamAbort = ac
      this.read(key, ac)
        .catch(() => {})
        .finally(() => {
          if (this.streamAbort === ac) {
            // it ended by itself: this page stops one only to open another
            this.streamAbort = null
            this.streamKey = ''
            this.stream_ = false
            this.heard(false)
            window.setTimeout(() => this.restream(), 1000)
          }
        })
    }, 60)
  }

  private async read(key: string, ac: AbortController) {
    const early = this.opening?.stream
    if (this.opening) this.opening.stream = null
    let r: Response | null = null
    if (early?.key === key) {
      ac.signal.addEventListener('abort', () => early.abort.abort())
      r = await early.answer.catch(() => null)
    } else early?.abort.abort()
    r ??= await this.authed(`/v1/stream?d=${key}&tiles=1`, { signal: ac.signal, cache: 'no-store' })
    if (r.status === 401) {
      this.refused()
      this.bump()
      return
    }
    if (!r.ok || !r.body) throw new Error('stream ' + r.status)
    // a new stream starts with every picture on
    this.streamId = r.headers.get('X-Frostline-Stream')
    this.picturesSet.clear()
    this.sceneFed.clear()
    this.beat = null
    // and says first which phones are live, naming no other: a live session that ended while no stream watched it is over
    for (const s of this.live.values()) s.live = false
    this.bump()
    // the proof holds while this stream is open; once it ends, whatever listens there next proves itself first
    const ended = this.proof.hold()
    ac.signal.addEventListener('abort', () => this.untile())
    this.stream_ = true
    this.bytesAt = performance.now()
    if (this.status === 'ok') this.heard(true)
    try {
      await this.records(r.body.getReader())
    } finally {
      ended()
      if (this.streamAbort === ac || !this.streamAbort) this.stream_ = false
      if (this.streamAbort === ac) this.untile()
    }
  }

  private untile() {
    this.tiles?.close()
    this.tiles = null
  }

  private async records(reader: ReadableStreamDefaultReader<Uint8Array>) {
    const dec = new TextDecoder()
    let buf = new Uint8Array(0)
    let head: (StreamRecord & { bytes?: number }) | null = null
    for (;;) {
      const { value, done } = await reader.read()
      if (done) return
      this.bytesAt = performance.now()
      const merged = new Uint8Array(buf.length + value.length)
      merged.set(buf)
      merged.set(value, buf.length)
      buf = merged
      let off = 0
      for (;;) {
        if (!head) {
          const nl = buf.indexOf(10, off)
          if (nl < 0) break
          head = JSON.parse(dec.decode(buf.subarray(off, nl)))
          off = nl + 1
        }
        const n = head?.bytes || 0
        if (buf.length - off < n) break
        const body = n ? buf.slice(off, off + n) : null
        off += n
        const rec = head!
        head = null
        this.accept(rec, body)
      }
      buf = buf.slice(off)
    }
  }

  private state(name: string): Live {
    let s = this.live.get(name)
    if (!s) {
      s = { size: null, orientation: null, live: false, screen: 'shown', session: null, bitmap: null, behind: 0, drawDue: false, seq: 0, calls: [], seen: new Set() }
      this.live.set(name, s)
    }
    return s
  }

  /** the edge's own records (review/edge): how its tiles are cut, a screen's size, tiles while no connection of theirs is up */
  private edge(rec: { source: string; [k: string]: unknown }, body: Uint8Array | null): boolean {
    switch (rec.source) {
      case 'edge':
        this.untile()
        this.heardAt = performance.now()
        // a new link: the edge's scene streams for this page count from the start again
        this.sceneStreams.clear()
        this.sceneLinkSubs.forEach((fn) => fn())
        this.tiles = new Tiles(this.origin || location.origin, this.proof, rec as unknown as Edge, (name, c) => this.show(name, c), (w) => this.linkWords(w), (name, m) => {
          const l = this.local(name)
          if (m.anew) l.changed()
          l.frame(m.seq, m.base, m.by, m.area, performance.now())
        }, (name, part) => {
          for (const fn of this.sceneSubs.get(name) || []) fn(part)
        })
        return true
      case 'grid':
        this.serves(rec.device as string, (rec.session as string) || null)
        this.tiles?.grid(rec.index as number, rec.device as string, rec.w as number, rec.h as number)
        return true
      case 'tiles': // over the stream while no connection beside it is up: pictures, or a part of a scene
        if (body?.[0] === 3) this.tiles?.scene(body)
        else if (body) this.tiles?.packet(body)
        return true
      case 'link':
        this.tiles?.words(rec as unknown as LinkWords)
        return true
      case 'media': // when the device rendered a frame, over the stream while no connection beside it is up
        this.tiles?.media(rec)
        return true
      default:
        return false
    }
  }

  /** the name now is this device session: another one's picture leaves the page */
  private serves(name: string, session: string | null) {
    const s = this.state(name)
    if (s.session === session) return
    s.session = session
    this.sessions.serve(name, session)
    this.tiles?.forget(name)
    this.scrolls.get(name)?.reset()
    if (!s.bitmap) return
    if (s.bitmap instanceof ImageBitmap) s.bitmap.close()
    s.bitmap = null
    for (const fn of this.frameSubs.get(name) || []) fn(null)
  }

  private linkWords(w: LinkWords) {
    this.heardAt = performance.now()
    for (const [name, ms] of Object.entries(w.behind || {})) this.state(name).behind = ms
  }

  /** keep a phone's picture for its next opening: the newest one's own bytes, a while after it came, so a phone in motion costs
   *  nothing. Nothing of a phone that runs a test, of a held screen (locked, at Home), nor for a link to one phone, which ends:
   *  whoever had it keeps no picture of it */
  private keep(name: string, type: string, data: Uint8Array) {
    const waits = this.keeping.has(name)
    this.keeping.set(name, { type, data })
    if (waits) return
    setTimeout(() => {
      const { type, data } = this.keeping.get(name)!
      this.keeping.delete(name)
      const d = this.device(name)
      const stands = this.stands(name)
      if (this.scope !== 'host' || this.replay || !d || d.test || this.stopping.has(name) || !stands || this.state(name).screen !== 'shown') return
      const alone = new Set([...this.interest.values()].map((i) => i.name)).size === 1
      const put = () => keep(this.token, { name, app: appName(d), up: upName(d), alone, w: stands.w, h: stands.h, turn: stands.turn, at: Date.now() }, type, data)
      if (typeof requestIdleCallback === 'function') requestIdleCallback(put, { timeout: 2000 })
      else put()
    }, KEEP_MS)
  }

  /** the browser's network lets no second connection through: pictures share the one everything else is on */
  oneWay(): boolean {
    return !!this.tiles && this.tiles.alone > 6000
  }

  /** the device's screen, as its live session last said: held screens have a plain frame the page names */
  screen(name: string): Screen {
    return this.live.get(name)?.screen ?? 'shown'
  }

  /** how old the picture of a device is, in ms, as far as the page knows: what the link said last, and its silence since */
  behind(name: string): number {
    const s = this.live.get(name)
    if (!s?.live) return 0
    if (!this.tiles) return this.beat ? this.beat.lag + Math.max(0, performance.now() - this.beat.heard - BEAT_MS) : 0
    const silence = performance.now() - this.heardAt - 900 // it speaks every 0.4 s
    return Math.max(0, s.behind) + Math.max(0, silence)
  }

  /** a device's screen changed: its phones draw it once in the next frame, however many tiles came */
  private show(name: string, c: Picture) {
    const s = this.state(name)
    s.bitmap = c
    if (s.drawDue) return
    s.drawDue = true
    const draw = () => {
      s.drawDue = false
      if (s.bitmap) for (const fn of this.frameSubs.get(name) || []) fn(s.bitmap)
    }
    if (document.hidden) setTimeout(draw, 100)
    else requestAnimationFrame(draw)
  }

  private accept(rec: StreamRecord & { bytes?: number }, body: Uint8Array | null) {
    if (this.edge(rec, body)) return
    if ('at' in rec && typeof rec.at === 'number') {
      const heard = performance.now()
      const least = Math.min(this.beat?.least ?? Infinity, heard - rec.at)
      this.beat = { least, lag: heard - rec.at - least, heard }
      return
    }
    if (!('device' in rec) || typeof rec.device !== 'string') return
    const s = this.state(rec.device)
    switch (rec.source) {
      case 'status': {
        const r = rec as Extract<StreamRecord, { source: 'status' }>
        if (r.live !== undefined) s.live = r.live === 1 // the others say who drives, or what an agent asks
        if (r.live !== undefined) s.screen = 'shown' // a session starts shown, and one that ended holds nothing
        const screen = screenOf(r.screen)
        if (screen) s.screen = screen
        if (r.live === 1) this.serves(rec.device, r.session || null)
        if (r.w && r.h) s.size = { w: r.w, h: r.h }
        if (r.live === 1 || r.orientation) s.orientation = r.orientation ?? null
        if ('scene' in r) this.toScene(rec.device, rec, null) // the scene is off (or busy): the renderer shows pictures
        this.bump()
        return
      }
      case 'scene':
        this.toScene(rec.device, rec, body)
        return
      case 'frames': {
        const r = rec as Extract<StreamRecord, { source: 'frames' }>
        if (!body) return
        const seq = r.frame
        const of = s.session
        createImageBitmap(new Blob([body as BlobPart], { type: r.type || 'image/jpeg' }))
          .then((bmp) => {
            if (seq < s.seq || of !== s.session) return bmp.close()
            s.seq = seq
            const old = s.bitmap
            s.bitmap = bmp
            s.media = pictureMedia(r.media)
            for (const fn of this.frameSubs.get(rec.device) || []) fn(bmp)
            if (old instanceof ImageBitmap) old.close()
            this.keep(rec.device, r.type || 'image/jpeg', body)
          })
          .catch(() => {})
        return
      }
      case 'calls': {
        if ('resync' in rec) return // the snapshot that follows is deduplicated below
        const r = rec as Extract<StreamRecord, { source: 'calls'; call: number }>
        const key = `${r.call}:${r.row?.t}`
        if (s.seen.has(key)) return
        s.seen.add(key)
        const entry: CallEntry = { n: r.call, row: r.row }
        if (r.by === 'person' && r.grant) entry.who = this.sentByMe(r.grant) ? 'you' : 'someone'
        if (r.status === 'held') entry.held = true
        const told = this.told.get(rec.device)
        if (told && r.by === 'person' && r.row.argv?.[0] === 'device' && r.row.argv[1] === 'release') {
          entry.note = told
          this.told.delete(rec.device)
        }
        this.addCall(s, entry)
        if (r.row.argv?.includes('posture')) this.refresh() // folded: the buttons under it name the other two
        return
      }
      case 'input': {
        // what a page sent down the device's live session, not through a call: the rail shows it among the calls, when it was
        // sent, and one that did not reach the device as a failure
        const r = rec as Extract<StreamRecord, { source: 'input' }>
        if (r.by !== 'person' || !r.grant) return
        // an app that is out of sight (at Home, locked) turns with nobody: that says nothing of how it works
        if (r.followed === false && s.screen === 'shown' && this.sentByMe(r.grant)) this.stayedSubs.get(rec.device)?.forEach((fn) => fn(r.interface === 'portrait'))
        const at = (x: unknown, y: unknown) => {
          const p = shownPoint(Number(x), Number(y), this.size(rec.device) || { w: 402, h: 874 }, this.stands(rec.device)?.turn ?? 0)
          return [String(Math.round(p.x)), String(Math.round(p.y))]
        }
        const argv = r.kind === 'tap' ? ['tap', ...at(r.x, r.y)] : r.kind === 'swipe' ? ['swipe', ...at(r.x1, r.y1), ...at(r.x2, r.y2)]
          : r.kind === 'type' ? ['type', '--secret'] : r.kind === 'key' ? ['key', String(r.name)] : null
        if (!argv) return
        const result = r.ok ? { ok: true } : { ok: false, message: r.error || 'It did not reach the device' }
        this.addCall(s, { n: -++this.inputs, row: { t: r.t ?? Date.now() / 1000, argv, result }, who: this.sentByMe(r.grant) ? 'you' : 'someone' })
        return
      }
      default:
        return
    }
  }

  // ---- what a phone reads ----------------------------------------------------------------------------------------
  /** fn gets each picture, and null when the one on the screen is no longer this device's */
  onFrame(name: string, fn: (b: Picture | null) => void): () => void {
    let set = this.frameSubs.get(name)
    if (!set) this.frameSubs.set(name, (set = new Set()))
    set.add(fn)
    return () => set!.delete(fn)
  }
  /** fn hears that the phone was turned from this page and its app stayed as it stood, upright or on its side */
  onStayed(name: string, fn: (upright: boolean) => void): () => void {
    let set = this.stayedSubs.get(name)
    if (!set) this.stayedSubs.set(name, (set = new Set()))
    set.add(fn)
    return () => set!.delete(fn)
  }
  /** fn hears that the name now serves another session than the one it served: what a tile drew of that one is not this one's
   * Not for the first session a name is seen with */
  onSessionChange(name: string, fn: () => void): () => void {
    return this.sessions.onChange(name, fn)
  }
  /** fn gets each part of the device's scene feed (review/edge/scene.go) */
  onScene(name: string, fn: (part: Uint8Array) => void): () => void {
    let set = this.sceneSubs.get(name)
    if (!set) this.sceneSubs.set(name, (set = new Set()))
    set.add(fn)
    return () => set!.delete(fn)
  }
  /** fn gets each of the device's scene records as live.py sends them (no edge between): renderer.js takes them as they are */
  onSceneRecord(name: string, fn: (rec: StreamRecord, body: Uint8Array | null) => void): () => void {
    let set = this.sceneRecSubs.get(name)
    if (!set) this.sceneRecSubs.set(name, (set = new Set()))
    set.add(fn)
    // the grid's tile gave way to the open one, or another session began: what came before says where the scene starts, so it has to come whole
    if (this.sceneFed.has(name)) this.sceneAgain(name)
    return () => set!.delete(fn)
  }
  /** the device's scene comes from its start again, and the page's other devices go on. The edge has its own way (scene/feed.js) */
  sceneAgain(name: string) {
    if (this.tiles) return
    const sid = this.streamId
    const whole = () => {
      if (this.streamId !== sid) return // it is another stream by now, and that one began anew
      this.anew = true
      this.restream()
    }
    if (!sid) return whole()
    this.authed(`/v1/stream/${sid}/again`, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ device: name }) })
      .then((r) => !r.ok && whole())
      .catch(() => {}) // the line is gone, and the stream with it
  }
  private toScene(name: string, rec: StreamRecord, body: Uint8Array | null) {
    this.sceneFed.add(name)
    for (const fn of this.sceneRecSubs.get(name) || []) fn(rec, body)
  }
  /** how the page's stream carries the device's pictures: all, slow (one every 2 s) or none. A tile that draws the whole
   *  screen from the scene turns them off (they are most of a busy device's bytes), slow while it cuts only a sliver, and
   *  all as soon as it cuts more. Only on a stream live.py serves itself: the edge's tiles take pictures their own way */
  pictures(name: string, want: Pictures) {
    const sid = this.streamId
    const was = this.picturesSet.get(name) ?? 'all'
    if (!sid || this.tiles || want === was) return
    this.picturesSet.set(name, want)
    this.authed(`/v1/stream/${sid}/pictures`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ device: name, on: want !== 'none', slow: want === 'slow' }),
    })
      .then((r) => {
        // a stream that has ended, or a server without the switch: the pictures stay as they were on it
        if (!r.ok && this.streamId === sid) this.picturesSet.set(name, was)
      })
      .catch(() => {})
  }
  /** what pictures(name) last set: a picture that comes once in a while is not the moment the scene is drawn at */
  picturesOf(name: string): Pictures {
    return this.picturesSet.get(name) ?? 'all'
  }
  /** the newest scene stream a tile opened for the name on this link, or -1 */
  sceneStream(name: string): number {
    return this.sceneStreams.get(name) ?? -1
  }
  /** a tile opened this scene stream of the name's */
  openedScene(name: string, stream: number) {
    if (stream > this.sceneStream(name)) this.sceneStreams.set(name, stream)
  }
  /** fn hears that the page's link to the edge is a new one, whose scene streams count from the start */
  onSceneLink(fn: () => void): () => void {
    this.sceneLinkSubs.add(fn)
    return () => this.sceneLinkSubs.delete(fn)
  }
  /** what the device's scene tile says back to its feed */
  sayScene(name: string, said: Uint8Array) {
    this.tiles?.sayScene(name, said)
  }

  /** a drag on this device's screen scrolls on the page first (lib/localscroll.ts) */
  local(name: string): LocalScroll {
    let l = this.scrolls.get(name)
    if (!l) this.scrolls.set(name, (l = new LocalScroll()))
    l.wait = waitFor(this.tiles?.trip) // as the link is now: each drag asks for it as it begins
    l.trip = this.trip
    if (probing) Object.assign(globalThis, { frostlineLocal: l, frostlineTrip: this.tiles?.trip }) // when the page and the device moved
    return l
  }
  /** the picture this browser kept of the phone the page opened on, until its own comes */
  kept(name: string): { picture: ImageBitmap; turn: number } | null {
    const o = this.opening
    return o?.picture && o.last?.name === name ? { picture: o.picture, turn: o.last.turn } : null
  }
  /** the phone the opening stands on before the host has answered: '' when it does not know which, null when it drew none */
  guess(): string | null {
    const o = this.opening
    return o?.drawn ? (o.device ?? '') : null
  }
  /** what the opening knew of a phone before the host listed it */
  knew(name: string) {
    return this.opening?.last?.name === name ? this.opening.last : null
  }
  lastFrame(name: string): Picture | null {
    return this.live.get(name)?.bitmap || null
  }
  /** when the device rendered the picture lastFrame gives now, or undefined when no one said */
  pictureMedia(name: string): number | undefined {
    return this.tiles ? this.tiles.mediaOf(name) : this.live.get(name)?.media
  }
  size(name: string): { w: number; h: number } | null {
    const s = this.live.get(name)?.size
    if (s) return s
    const p = this.device(name)?.points
    return p ? { w: p[0], h: p[1] } : null
  }
  /** the screen as the page shows it, how the panel is turned for it (lib/layout.ts), and whether that is as the phone is held */
  stands(name: string): { w: number; h: number; turn: Turn; asHeld: boolean } | null {
    const panel = this.size(name)
    if (!panel) return null
    const onSide = onItsSide(this.device(name)?.posture, panel)
    const turn = turnOf(this.live.get(name)?.orientation ?? null, onSide)
    return { ...shown(panel, turn), turn, asHeld: turn === turnOf(null, onSide) }
  }
  isLive(name: string): boolean {
    return !!this.live.get(name)?.live
  }
  private addCall(s: Live, entry: CallEntry) {
    // a new array each time: the rail memoizes on it, so an in-place push would never reach the screen
    const next = [...s.calls, entry].sort((a, b) => a.row.t - b.row.t || a.n - b.n)
    s.calls = next.length > KEEP_CALLS ? next.slice(next.length - KEEP_CALLS) : next
    this.bump()
  }

  /** the input's grant is this page's own: the host token's inputs say "host", a take-over link's its grant id */
  private sentByMe(grant: string): boolean {
    return grant === (this.scope === 'host' ? 'host' : this.grantId)
  }

  calls(name: string): CallEntry[] {
    return this.live.get(name)?.calls || []
  }

  // ---- the controls ----------------------------------------------------------------------------------------------
  holds(name: string): boolean {
    return this.leases.has(name)
  }
  heldSince(name: string): number | null {
    return this.leases.get(name)?.since ?? null
  }
  held(): string[] {
    return [...this.leases.keys()]
  }

  async claim(name: string): Promise<LeaseResult> {
    const mine = this.leases.get(name)
    try {
      const r = await this.authed(`/v1/d/${encodeURIComponent(name)}/lease`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ lease: mine?.id ?? this.before.get(name) ?? null }),
      })
      const j = await r.json().catch(() => ({}))
      this.before.delete(name)
      if (r.ok && j.lease) {
        clearTimeout(mine?.renew)
        const renew = window.setTimeout(() => this.claim(name), 15000)
        this.leases.set(name, { id: j.lease, since: mine?.since ?? performance.now(), renew })
        this.bump()
        return { ok: true }
      }
      if (mine) {
        clearTimeout(mine.renew)
        this.leases.delete(name)
        this.bump()
      }
      return { ok: false, why: j.error || String(r.status), message: j.message }
    } catch {
      return { ok: false, why: 'offline' }
    }
  }

  /** a device row without the ask your give-back answers; a later ask shows */
  private withAsk(d: DeviceRow): DeviceRow {
    return d.needs?.since && d.needs.since === this.gaveBack.get(d.name) ? { ...d, needs: null } : d
  }

  /** stop a device: your control of it first, then the device. Its tile says "Stopping…" until the host drops it. */
  async stop(name: string): Promise<boolean> {
    await this.release(name)
    const r = await this.authed(`/v1/d/${encodeURIComponent(name)}`, { method: 'DELETE' }).catch(() => null)
    if (!r || !(r.status === 202 || r.ok)) return false
    this.stopping.add(name)
    this.bump()
    setTimeout(() => this.refresh(), 1200)
    return true
  }

  /** the phone's screen now, in its own pixels, as a PNG; or why there is none */
  async shot(name: string): Promise<Blob | string> {
    try {
      const r = await this.authed(`/v1/d/${encodeURIComponent(name)}/still?now=1`, { cache: 'no-store' })
      if (r.ok) return await r.blob()
      return r.status === 429 ? 'The phone is busy' : 'No picture to take'
    } catch {
      return 'No connection'
    }
  }

  /** give a device back; note: what you did, for the agent that asked (one line, at most 500 characters). The answer says
   *  whether an agent's ask got the note (answered), or why not (message) */
  async release(name: string, note?: string, beacon = false): Promise<{ ok: boolean; answered?: boolean; message?: string } | null> {
    const mine = this.leases.get(name)
    if (!mine) return null
    clearTimeout(mine.renew)
    this.leases.delete(name)
    this.letGo.set(name, performance.now())
    if (note) this.told.set(name, note)
    else this.told.delete(name)
    const ask = this.devices.find((x) => x.name === name)?.needs
    if (ask?.since) this.gaveBack.set(name, ask.since)
    this.devices = this.devices.map((x) => this.withAsk(x))
    this.bump()
    const r = await this.authed(`/v1/d/${encodeURIComponent(name)}/lease`, {
      method: 'DELETE',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(note ? { lease: mine.id, note } : { lease: mine.id }),
      keepalive: beacon,
    }).catch(() => null)
    const j = r ? await r.json().catch(() => ({})) : {}
    if (!j.answered && this.gaveBack.delete(name)) this.refresh() // the ask still waits: show it again
    if (!r) return { ok: false, message: 'The device could not be reached.' }
    return { ok: r.ok, answered: !!j.answered, message: typeof j.message === 'string' ? j.message : undefined }
  }

  async input(name: string, body: InputBody): Promise<boolean> {
    const mine = this.leases.get(name)
    if (!mine) return false
    for (let attempt = 0; attempt < 4; attempt++) {
      const t = performance.now()
      const r = await this.give(name, { lease: this.leases.get(name)?.id, ...body })
      if (!r) return false
      if (r.status === 202 || r.ok) {
        this.trip += (performance.now() - t - this.trip) / 4
        return true
      }
      if (r.status === 503 || r.status === 429) {
        // not live yet, or earlier input still on its way (429 says how long): this one waits its turn, in order
        const wait = r.status === 429 ? Math.min(r.retry || 1, 5) * 1000 : 250
        await new Promise((f) => setTimeout(f, wait))
        continue
      }
      if (r.status === 409) {
        if (!this.leases.has(name)) return false // given back meanwhile: an input never takes the controls back
        const again = await this.claim(name)
        if (!again.ok) return false
        continue
      }
      return false
    }
    return false
  }

  /** one input to the host: on the edge's connection for input when there is one (it keeps their order), else as a request */
  private async give(name: string, body: object): Promise<{ ok: boolean; status: number; retry: number } | null> {
    if (this.tiles?.open_) {
      const a = await this.tiles.input(name, body)
      return a.status ? { ok: a.status < 300, status: a.status, retry: 0 } : null
    }
    const r = await this.authed(`/v1/d/${encodeURIComponent(name)}/input`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    }).catch(() => null)
    return r && { ok: r.ok, status: r.status, retry: Number(r.headers.get('Retry-After')) || 0 }
  }

  /** a link to one device for an hour ("Share access"): the grant's link, or null when the host gave none */
  async share(name: string): Promise<string | null> {
    const r = await this.authed('/v1/grants', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ device: name, minutes: 60 }),
    }).catch(() => null)
    const j = r && r.ok ? await r.json().catch(() => null) : null
    return typeof j?.token === 'string' ? `${location.origin}${location.pathname}#t=${j.token}&d=${encodeURIComponent(name)}` : null
  }
}
