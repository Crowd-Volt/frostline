// Pictures as the edge sends them (review/edge/tiles.go): a frame is a device's screen at one moment, in a few packets that come
// over several connections in any order. It is drawn whole or not at all, so the page never shows a mix of two screens: while a
// packet is late the last whole frame stays, or the next one takes its place. Sharper parts of the frame on the screen follow one
// by one. This also carries the person's input, on a connection no picture uses.

import { RoundTrip } from './localscroll'
import { FrameMedia, mediaRecord } from './media'

/** how a picture connection gets the token for its first message (lib/proof.ts): only from a server proven to hold it */
export interface Gate {
  /** the token once the server is proven, else null: the connection then ends with nothing sent */
  token(): Promise<string | null>
  /** a connection closed: the next one may reach another listener, so the server proves itself again first */
  lost(): void
}

export interface Edge {
  source: 'edge'
  viewer: string
  cell: number
  /** connections with pictures, beside the one for input (a browser counts these apart from its six for requests) */
  lanes: number
  levels: { head: string; span: number }[]
}
export interface Answer {
  id: number
  status: number
  body?: { message?: string }
}
export interface LinkWords {
  source: 'link'
  behind: Record<string, number>
  answers: Answer[]
}

const TILES = 1
const WORDS = 2
const SCENE = 3 // a part of a device's scene (review/edge/feedwire.go): [3, number, clock, index, part]
const MEDIA = 4 // when the device rendered a frame (review/edge/media.go): [4, its media record as JSON]
const PACKET_HEAD = 9
const STRIP_HEAD = 15
const TILE_HEAD = 4
const WINDOW = 256
const MOVED = 255 // the level of cells that show what was elsewhere on the screen
const KEPT = 24 // frames

interface Screen {
  device: string
  canvas: HTMLCanvasElement
  ink: CanvasRenderingContext2D
  cols: number
  seq: Uint32Array // per cell: the picture it is drawn from
  level: Uint8Array
  shown: number // the frame on the screen
  frames: Map<number, { base: number; parts: number; strips: Map<number, Strip> }> // not whole yet
  small: Map<number, CanvasRenderingContext2D>
  sharper: Strip[] // for a frame that is not on the screen yet
  kept: Map<number, HTMLCanvasElement> // what frames showed that one on its way may start from
  spare: HTMLCanvasElement[]
  media: FrameMedia // when the device rendered the frame on the screen
}

interface Strip {
  seq: number
  base: number
  level: number
  count: number
  table: Uint8Array
  bmp: ImageBitmap | null // null: cells that moved, named in the table
}

export interface Moved {
  seq: number
  base: number
  /** pixels the most cells moved up by (review/edge/moved.go); 0: none moved */
  by: number
  /** the cells that moved so, as a box */
  area: { x: number; y: number; w: number; h: number } | null
  /** most of the screen came anew: another screen */
  anew: boolean
}

interface Said {
  id: number
  device: string
  run: number
  body: object
  at: number
  first: number // when it first went out
  again: boolean // it went more than once: its answer says nothing of the round trip
  done: (a: Answer) => void
}

const decoder = new TextDecoder()
const encoder = new TextEncoder()

/** past a JPEG's segments to its frame header (SOF0): its height is 5 bytes in */
function heightAt(head: Uint8Array): number {
  let at = 2
  while (head[at + 1] !== 0xc0) at += 2 + head[at + 2] * 256 + head[at + 3]
  return at + 5
}

export class Tiles {
  private heads: Uint8Array[]
  private heightAt: number[] // where a level's header says how tall the picture is
  private screens = new Map<number, Screen>()
  private early: Uint8Array[] = []
  private lanes: (WebSocket | null)[] = []
  private closed = false
  private drawn = new Set<number>()
  private newest = 0
  private clock = 0
  private newestAt = 0
  private receiptDue = false
  private turn = 0
  private ids = 0
  private run = 0
  private waiting = new Map<number, Said>()
  /** how long the edge takes to answer an input, measured on the inputs the page sends anyway: no probe of its own */
  readonly trip = new RoundTrip()
  private resend = 0
  private beside = performance.now()

  constructor(
    private base: string,
    private gate: Gate,
    private edge: Edge,
    private onPicture: (device: string, c: HTMLCanvasElement) => void,
    private onWords: (w: LinkWords) => void,
    /** a frame is on the screen: how far its moved cells moved, where they are, and whether most of the screen is new */
    private onMoved: (device: string, m: Moved) => void = () => {},
    /** a part of a device's scene feed, for its tile's feed.js */
    private onScene: (device: string, part: Uint8Array) => void = () => {},
  ) {
    this.heads = edge.levels.map((l) => Uint8Array.from(atob(l.head), (c) => c.charCodeAt(0)))
    this.heightAt = this.heads.map(heightAt)
    for (let i = 0; i <= edge.lanes; i++) this.open(i)
    this.resend = window.setInterval(() => this.sayAgain(), 100)
  }

  close() {
    this.closed = true
    clearInterval(this.resend)
    for (const ws of this.lanes) ws?.close()
    for (const s of this.waiting.values()) s.done({ id: s.id, status: 0 })
    this.waiting.clear()
  }

  private open(i: number) {
    let ws: WebSocket
    try {
      ws = new WebSocket(this.base.replace(/^http/, 'ws') + '/v1/pictures')
    } catch {
      return // this page may not open one: its pictures come over the stream
    }
    ws.binaryType = 'arraybuffer'
    let up = false
    ws.onopen = () => {
      // the token goes only to a server that proved it holds it: a reconnect may reach a new listener on this port
      this.gate.token().then((token) => {
        if (!token || this.closed || ws.readyState !== WebSocket.OPEN) return ws.close()
        up = true
        ws.send(JSON.stringify({ viewer: this.edge.viewer, token, talk: i === 0 }))
        this.lanes[i] = ws
      })
    }
    ws.onmessage = (e) => {
      const bytes = new Uint8Array(e.data as ArrayBuffer)
      if (bytes[0] === TILES) this.packet(bytes)
      else if (bytes[0] === SCENE) this.scene(bytes)
      else if (bytes[0] === MEDIA) this.mediaSaid(bytes.subarray(1))
      else if (bytes[0] === WORDS) this.words(JSON.parse(decoder.decode(bytes.subarray(1))))
    }
    ws.onclose = () => {
      this.lanes[i] = null
      if (this.closed) return
      if (up) this.gate.lost()
      setTimeout(() => !this.closed && this.open(i), up ? 300 : 3000)
    }
  }

  /** a device's screen ended: what still comes of it is not drawn */
  forget(device: string) {
    for (const [i, s] of this.screens) if (s.device === device) this.screens.delete(i)
  }

  /** a device's screen has this size from now on */
  grid(index: number, device: string, w: number, h: number) {
    this.forget(device)
    const canvas = document.createElement('canvas')
    canvas.width = w
    canvas.height = h
    const n = Math.ceil(w / this.edge.cell) * Math.ceil(h / this.edge.cell)
    this.screens.set(index, {
      device, canvas, ink: canvas.getContext('2d')!, cols: Math.ceil(w / this.edge.cell), seq: new Uint32Array(n), level: new Uint8Array(n).fill(255),
      shown: 0, frames: new Map(), sharper: [], small: new Map(), kept: new Map(), spare: [], media: new FrameMedia(),
    })
    const early = this.early
    this.early = []
    for (const p of early) this.packet(p)
  }

  async packet(bytes: Uint8Array) {
    const came = performance.now()
    const v = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength)
    const number = v.getUint32(1)
    const clock = v.getUint32(5)
    if (this.drawn.has(number)) return
    if (bytes.length > PACKET_HEAD + STRIP_HEAD) {
      const s = this.screens.get(bytes[PACKET_HEAD])
      if (!s) {
        if (this.early.length < 64) this.early.push(bytes) // its size is still on its way, on the stream
        return
      }
      await this.strip(s, v, bytes)
    }
    this.drawn.add(number)
    if (number > this.newest) {
      this.newest = number
      this.clock = clock
      this.newestAt = came
      for (const n of this.drawn) if (n + 2 * WINDOW < number) this.drawn.delete(n)
    }
    this.receipt()
  }

  /** a scene part: counted as read like any packet, so the edge's feed hears it came, and given to the device's feed */
  scene(bytes: Uint8Array) {
    if (bytes.length < PACKET_HEAD + 2) return
    const v = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength)
    const number = v.getUint32(1)
    if (this.drawn.has(number)) return // the same packet over a second connection
    const s = this.screens.get(bytes[PACKET_HEAD])
    if (!s) return // its device's grid is still on its way: the edge sends it again, unread
    this.onScene(s.device, bytes.subarray(PACKET_HEAD + 1))
    this.drawn.add(number)
    if (number > this.newest) {
      this.newest = number
      this.clock = v.getUint32(5)
      this.newestAt = performance.now()
      for (const n of this.drawn) if (n + 2 * WINDOW < number) this.drawn.delete(n)
    }
    this.receipt()
  }

  /** the edge's media record, over the stream or the connection for talk: a frame's render time, kept with the frame */
  media(rec: unknown) {
    const m = mediaRecord(rec)
    if (m) this.screens.get(m.index)?.media.heard(m.seq, m.media)
  }

  private mediaSaid(line: Uint8Array) {
    try {
      this.media(JSON.parse(decoder.decode(line)))
    } catch {
      // not JSON: the frame shows without it
    }
  }

  /** when the device rendered the frame its screen shows, if the edge said */
  mediaOf(device: string): number | undefined {
    for (const s of this.screens.values()) if (s.device === device) return s.media.shown
    return undefined
  }

  /** what a device's scene tile says to its feed on the edge: [3, index, at most 1 KB] */
  sayScene(device: string, said: Uint8Array) {
    if (said.length > 1024) return
    for (const [index, s] of this.screens) {
      if (s.device !== device) continue
      const out = new Uint8Array(2 + said.length)
      out[0] = SCENE
      out[1] = index
      out.set(said, 2)
      this.send(out)
    }
  }

  /** read a packet's tiles: they stand under each other in one JPEG, sent without the header all of their level share */
  private async strip(s: Screen, v: DataView, bytes: Uint8Array) {
    const at = PACKET_HEAD
    const seq = v.getUint32(at + 1)
    const base = v.getUint32(at + 5)
    const level = bytes[at + 9]
    const count = bytes[at + 10]
    const part = v.getUint16(at + 11)
    const parts = v.getUint16(at + 13)
    // the screen is past this frame. A sharper part may be of an earlier one: what has not changed since still wants it, and the
    // edge takes this page's word that it has it
    if (parts && seq <= s.shown) return
    if (level === MOVED) {
      this.part(s, seq, base, parts, part, { seq, base, level, count, table: bytes.slice(at + STRIP_HEAD), bmp: null })
      return
    }
    const tall = count * this.edge.cell
    const head = this.heads[level].slice()
    head[this.heightAt[level]] = tall >> 8
    head[this.heightAt[level] + 1] = tall & 255
    const table = bytes.subarray(at + STRIP_HEAD, at + STRIP_HEAD + count * TILE_HEAD)
    const jpeg = [head, bytes.subarray(at + STRIP_HEAD + count * TILE_HEAD), new Uint8Array([0xff, 0xd9])]
    const bmp = await createImageBitmap(new Blob(jpeg as BlobPart[], { type: 'image/jpeg' })).catch(() => null)
    if (!bmp) return
    const strip: Strip = { seq, base, level, count, table, bmp }
    if (!parts) {
      if (base > s.shown) {
        s.sharper.push(strip)
        if (s.sharper.length > WINDOW) s.sharper.shift()!.bmp!.close()
      } else {
        this.draw(s, [strip], true)
        this.onPicture(s.device, s.canvas)
      }
      return
    }
    if (seq <= s.shown) return bmp.close()
    this.part(s, seq, base, parts, part, strip)
  }

  private part(s: Screen, seq: number, base: number, parts: number, part: number, strip: Strip) {
    let f = s.frames.get(seq)
    if (!f) s.frames.set(seq, (f = { base, parts, strips: new Map() }))
    f.strips.get(part)?.bmp?.close()
    f.strips.set(part, strip)
    // the newest whole frame the screen can go to; and from there again, for one that was read before the frame it builds on
    for (let next = this.whole(s); next; next = this.whole(s)) this.commit(s, next)
  }

  private whole(s: Screen): number {
    let best = 0
    for (const [seq, f] of s.frames) {
      if (seq <= best || f.strips.size !== f.parts || f.base > s.shown) continue
      const moves = [...f.strips.values()].some((p) => !p.bmp)
      if (!moves || f.base === s.shown || s.kept.has(f.base)) best = seq
    }
    return best
  }

  /** draw a frame, in one go: no picture of the browser's own shows half of it */
  private commit(s: Screen, seq: number) {
    const f = s.frames.get(seq)!
    const strips = [...f.strips.values()]
    // the frames on their way may start from what is shown now
    if (s.shown) this.keep(s)
    const most = { by: 0, cells: 0, area: null as Moved['area'] }
    for (const p of strips) if (!p.bmp) this.shift(s, p, s.kept.get(f.base)!, most)
    const tiles = strips.filter((p) => p.bmp)
    const drawn = tiles.length ? this.draw(s, tiles, false) : 0
    this.onMoved(s.device, { seq, base: f.base, by: most.by, area: most.area, anew: !most.cells && drawn > s.seq.length / 2 })
    s.shown = seq
    s.media.showing(seq)
    for (const [n, old] of s.kept) {
      if (n >= f.base) continue
      s.kept.delete(n)
      if (s.spare.length < 4) s.spare.push(old)
    }
    for (const [n, old] of s.frames) {
      if (n > seq) continue
      if (n < seq) for (const one of old.strips.values()) one.bmp?.close()
      s.frames.delete(n)
    }
    const later = s.sharper
    s.sharper = []
    for (const one of later) {
      if (one.base > seq) s.sharper.push(one)
      else this.draw(s, [one], true)
    }
    this.onPicture(s.device, s.canvas)
  }

  /** keep the screen as it is, for the frames that start from it */
  private keep(s: Screen) {
    const c = s.spare.pop() || document.createElement('canvas')
    if (c.width !== s.canvas.width || c.height !== s.canvas.height) {
      c.width = s.canvas.width
      c.height = s.canvas.height
    }
    c.getContext('2d')!.drawImage(s.canvas, 0, 0)
    s.kept.set(s.shown, c)
    if (s.kept.size > KEPT) s.kept.delete(s.kept.keys().next().value!)
  }

  /** cells that show what another part of an earlier frame showed (review/edge/moved.go) */
  private shift(s: Screen, p: Strip, from: HTMLCanvasElement, most: { by: number; cells: number; area: Moved['area'] }) {
    const { cell } = this.edge
    const set = (s.seq.length + 7) >> 3
    const v = new DataView(p.table.buffer, p.table.byteOffset, p.table.byteLength)
    for (let k = 0; k < p.count; k++) {
      const at = k * (2 + set)
      const by = v.getInt16(at)
      const cells = new Path2D()
      let n = 0
      const rows = new Uint16Array(Math.ceil(s.seq.length / s.cols))
      for (let i = 0; i < s.seq.length; i++) {
        if (!((p.table[at + 2 + (i >> 3)] >> (i & 7)) & 1)) continue
        s.seq[i] = p.seq
        s.level[i] = MOVED // whatever comes is sharper
        const cx = (i % s.cols) * cell
        const cy = Math.floor(i / s.cols) * cell
        cells.rect(cx, cy, cell, cell)
        n++
        rows[cy / cell]++
      }
      if (n > most.cells) {
        // what scrolls is the longest band of rows that moved nearly whole: a bar over the content moves in part only
        let best = [0, 0]
        for (let r = 0, from = -1; r <= rows.length; r++) {
          if (r < rows.length && rows[r] >= s.cols * 0.6) {
            if (from < 0) from = r
          } else if (from >= 0) {
            if (r - from > best[1] - best[0]) best = [from, r]
            from = -1
          }
        }
        most.cells = n
        most.by = by
        most.area = best[1] - best[0] >= 3 ? { x: 0, y: best[0] * cell, w: s.canvas.width, h: Math.min(best[1] * cell, s.canvas.height) - best[0] * cell } : null
      }
      s.ink.save()
      s.ink.clip(cells)
      s.ink.drawImage(from, 0, -by)
      s.ink.restore()
    }
  }

  /** put strips of one level where they belong; a sharper one only where the screen still shows the picture it is of. Coarse
   *  tiles are put together small and drawn large once, so no seam shows where two of them meet */
  private draw(s: Screen, strips: Strip[], sharper: boolean): number {
    const { cell, levels } = this.edge
    let drawn = 0
    const span = levels[strips[0].level].span
    const small = span > 1 ? this.small(s, span) : null
    const cells = new Path2D()
    for (const p of strips) {
      for (let t = 0; t < p.count; t++) {
        const [x, y, high, low] = p.table.subarray(t * TILE_HEAD, (t + 1) * TILE_HEAD)
        const mask = (high << 8) | low
        const bmp = p.bmp!
        small?.drawImage(bmp, 0, t * cell, cell, cell, (x / span) * cell, (y / span) * cell, cell, cell)
        for (let b = 0; b < span * span; b++) {
          if (!((mask >> b) & 1)) continue
          const cx = x + (b % span)
          const cy = y + Math.floor(b / span)
          const i = cy * s.cols + cx
          if (sharper && (s.seq[i] > p.seq || p.level >= s.level[i])) continue
          s.seq[i] = p.seq
          s.level[i] = p.level
          drawn++
          if (small) cells.rect(cx * cell, cy * cell, cell, cell)
          else s.ink.drawImage(bmp, 0, t * cell, cell, cell, cx * cell, cy * cell, cell, cell)
        }
      }
      p.bmp!.close()
    }
    if (!small) return drawn
    s.ink.save()
    s.ink.clip(cells)
    s.ink.drawImage(small.canvas, 0, 0, small.canvas.width * span, small.canvas.height * span)
    s.ink.restore()
    return drawn
  }

  /** where a screen's coarse tiles are put together */
  private small(s: Screen, span: number): CanvasRenderingContext2D {
    let ink = s.small.get(span)
    if (!ink) {
      const c = document.createElement('canvas')
      c.width = Math.ceil(s.cols / span) * this.edge.cell
      c.height = Math.ceil(s.seq.length / s.cols / span) * this.edge.cell
      s.small.set(span, (ink = c.getContext('2d')!))
    }
    return ink
  }

  /** say what is on the screen, once it is: after the frame that shows it. On every connection in turn, so a lost one costs little */
  private receipt() {
    if (this.receiptDue) return
    this.receiptDue = true
    const say = () => {
      this.receiptDue = false
      const out = new Uint8Array(1 + 10 + WINDOW / 8 + 5 * this.screens.size)
      const v = new DataView(out.buffer)
      out[0] = TILES
      v.setUint32(1, this.newest)
      v.setUint32(5, this.clock)
      v.setUint16(9, Math.min(65535, performance.now() - this.newestAt))
      for (let i = 0; i < WINDOW; i++) if (this.drawn.has(this.newest - i)) out[11 + (i >> 3)] |= 1 << (i & 7)
      let at = 11 + WINDOW / 8
      for (const [index, s] of this.screens) {
        out[at] = index
        v.setUint32(at + 1, s.shown)
        at += 5
      }
      this.send(out)
    }
    if (document.hidden) setTimeout(say, 50)
    else requestAnimationFrame(() => setTimeout(say, 0))
  }

  private send(out: Uint8Array, copies = 1) {
    for (let i = 0; i < this.lanes.length && copies > 0; i++) {
      const ws = this.lanes[this.turn++ % this.lanes.length]
      if (ws?.readyState !== WebSocket.OPEN) continue
      ws.send(out as BufferSource)
      copies--
    }
  }

  // ---- input ---------------------------------------------------------------------------------------------------------
  /** the connection for input is there */
  get open_(): boolean {
    return this.lanes[0]?.readyState === WebSocket.OPEN
  }

  /** for how long, in ms, no connection beside the stream has been up */
  get alone(): number {
    if (this.lanes.some((ws) => ws?.readyState === WebSocket.OPEN)) this.beside = performance.now()
    return performance.now() - this.beside
  }

  /** hand one input to the host: it gets them in this order, each once */
  input(device: string, body: object): Promise<Answer> {
    return new Promise((done) => {
      const now = performance.now()
      const s: Said = { id: ++this.ids, device, run: this.run, body, at: now, first: now, again: false, done }
      this.waiting.set(s.id, s)
      this.say(s)
    })
  }

  private say(s: Said) {
    const done = Math.min(this.ids, ...[...this.waiting.keys()].map((id) => id - 1))
    const text = encoder.encode(JSON.stringify({ id: s.id, device: s.device, run: s.run, done, body: s.body }))
    const out = new Uint8Array(1 + text.length)
    out[0] = WORDS
    out.set(text, 1)
    if (s.at !== s.first) s.again = true
    s.at = performance.now()
    if (!s.again) s.first = s.at
    this.send(out, 4) // small, and what it starts is waited for: a lost packet on some does not hold it up
  }

  private sayAgain() {
    for (const s of this.waiting.values()) if (performance.now() - s.at > 1500) this.say(s) // a connection closed under it
  }

  words(w: LinkWords) {
    for (const a of w.answers || []) {
      const s = this.waiting.get(a.id)
      if (!s) continue
      this.waiting.delete(a.id)
      if (!s.again && a.status) this.trip.take(performance.now() - s.first)
      if (a.status >= 300 && s.run === this.run) this.run++ // what went out before this was known is not played either
      s.done(a)
    }
    if (w.answers?.length) {
      // the host may forget them
      const text = encoder.encode(JSON.stringify({ id: 0, done: Math.min(this.ids, ...[...this.waiting.keys()].map((id) => id - 1)) }))
      const out = new Uint8Array(1 + text.length)
      out[0] = WORDS
      out.set(text, 1)
      this.send(out)
    }
    this.onWords(w)
  }
}
