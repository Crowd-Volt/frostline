// A drag scrolls on the page at once; the device's pictures catch up. Each picture is drawn where the page has scrolled to: moved
// by how far the finger went less how far the device had scrolled when it made that picture. The device tells how far it scrolled
// through the edge's moved cells (review/edge/moved.go: these cells show what was that many pixels further down), so a picture
// that comes late is put where it belongs, and once the device is where the finger is, the page shows its pictures as they are.
//
// All lengths are the picture's pixels; up is positive (a finger that goes up moves the content up). Only up and down: the edge
// finds no sideways moves, and a drag that starts sideways is left to the device.

export interface Area {
  x: number
  y: number
  w: number
  h: number
}

const SLOP = 10 // points a finger goes before the app scrolls (UIScrollView's own)
const DECELERATION = 0.998 // per ms, UIScrollView's normal rate: a fling goes v * RATE / (1 - RATE) further
const LEAD_ALONE = 900 // ms the page may lead a device that has not moved at all; then it was not a scroll after all
const SETTLE = 160 // ms to ease the last difference away once the device rests
const REST = 280 // ms without a moved picture, after the fling: the device rests
const KEEP = 48 // frames whose offset is known
const STILL = 60 // ms a finger stood still before it left: no fling
const WAIT_MOST = 3000 // ms the page may wait, after a whole swipe is up, for the device's first move: then it was no scroll

/** the round trip of the page's input, as its answers came back (lib/tiles.ts): how long one takes, and how much that varies.
 *  As TCP keeps it (RFC 6298), of inputs that went out once only, so an answer is never matched to the wrong send */
export class RoundTrip {
  srtt = 0
  rttvar = 0
  take(ms: number) {
    if (!(ms > 0 && ms < 20000)) return
    if (!this.srtt) {
      this.srtt = ms
      this.rttvar = ms / 2
      return
    }
    this.rttvar += (Math.abs(ms - this.srtt) - this.rttvar) / 4
    this.srtt += (ms - this.srtt) / 8
  }
}

/** ms a whole swipe waits, once the finger is up, for the device's first moved picture before the page gives up its lead. The
 *  swipe goes out, the device scrolls, the picture comes back: a round trip and more, and on a lossy link each lost packet of the
 *  picture costs another. 0 (no input answered yet): the page ends the drag as it always did */
export function waitFor(t: { srtt: number; rttvar: number } | null | undefined): number {
  if (!t?.srtt) return 0
  return Math.min(WAIT_MOST, Math.round(2 * t.srtt + 4 * t.rttvar))
}

/** the drawn list's own lead (review/live/scene/lead.js). It hears from the drawing which rows are there and where the list ends, so while
 *  the device is drawn it has the finger, and what this file does with pictures rests */
export interface DrawnLead {
  d: object | null
  down(x: number, y: number, now: number): void
  move(x: number, y: number, now: number): void
  up(now: number, wait: number): void
  heard(m: SceneHeard, now: number): void
  step(now: number): boolean
  drop(): void
}

/** the drawn tile (review/live/scene/renderer.js): a drag moves the layer that scrolls under the finger, not the picture */
export interface SceneScroll {
  pick(x: number, y: number): void
  scrollBy(id: number, dx: number, dy: number): void
  settle(id: number): void
}

/** what the drawn tile says of that layer: which it is ({t: 'scroller'}; id 0: none), and where the device has it now */
export interface SceneHeard {
  t: string
  id: number
  y?: number
  rect?: number[]
}

export class LocalScroll {
  /** where the device's scrolling happens on its screen, as the edge's moves showed it; null: not known for this screen yet */
  area: Area | null = null
  private offsets = new Map<number, number>() // frame → how far the device had scrolled in it, since the page began counting
  private shown = 0 // the frame on the screen
  private drag: {
    from: number // the device's offset when the finger came down
    y0: number
    x0: number
    scale: number // pixels a point
    began: number
    streamed: boolean // the device has the finger as it moves; else the whole swipe goes once the finger is up
    lead: number // how far the finger has scrolled the page
    way: { t: number; y: number }[]
    sideways: boolean | null
    up: { t: number; lead: number; v: number } | null // the finger left: the page flings from here
    restAt: number
    ease: { t: number; from: number } | null
    wait: number // this.wait as the drag began
  } | null = null
  /** the drawn tile, while the device is drawn in the page */
  scene: SceneScroll | null = null
  /** its lead: set and taken away with it */
  drawn: DrawnLead | null = null
  /** ms from an input to the server's answer (Host.trip) */
  trip = 300
  /** a finger came down on this device's screen */
  touched: (() => void) | null = null
  private downAt = 0
  // the drawn layer this drag moves: its bounds origin as the device has it, and its box, in pixels; sent: the lead last told
  private layer: { id: number; y: number; area: Area; sent: number } | null = null
  /** the phone that draws this device: told when a drag begins, so it draws every frame until the drag ends */
  wake: (() => void) | null = null
  /** ms a whole swipe waits for the device's first move after the finger is up (waitFor): set from the link before each drag */
  wait = 0
  /** for a probe: when the page first moved by itself, and when the device was where the page is */
  readonly stats = { localAt: 0, deviceAt: 0, caughtAt: 0, began: 0 }

  // ---- what the device did ------------------------------------------------------------------------------------------------
  /** a frame is on the screen; base is the frame it was made from, by how far its moved cells moved (0: none moved) */
  frame(seq: number, base: number, by: number, moved: Area | null, now: number) {
    const known = this.offsets.get(base)
    const off = (known ?? this.offsets.get(this.shown) ?? 0) + by
    this.offsets.set(seq, off)
    if (this.offsets.size > KEEP) this.offsets.delete(this.offsets.keys().next().value!)
    this.shown = seq
    if (this.layer) return // the drawn layer says how far the device went
    if (this.drag && off !== this.drag.from && !this.stats.deviceAt) this.stats.deviceAt = now
    if (moved) {
      // a few frames of one scroll show all of the area between them: what stood still in one may have moved in the next
      this.area = this.area && overlaps(this.area, moved) ? union(this.area, moved) : moved
      if (this.drag) this.drag.restAt = now + REST
    }
  }

  /** another session of the device: nothing the page knew of its scrolling holds. The phone and the drawn tile stay */
  reset() {
    this.drawn?.drop()
    if (this.layer?.sent) this.scene?.settle(this.layer.id)
    this.layer = null
    this.drag = null
    this.area = null
    this.offsets.clear()
    this.shown = 0
  }

  /** the screen is another one: what scrolled before says nothing of it */
  changed() {
    if (!this.drag) this.area = null
  }

  // ---- what the finger does -----------------------------------------------------------------------------------------------
  begin(x: number, y: number, scale: number, now: number, streamed = true) {
    this.touched?.()
    if (this.drawn) {
      this.drag = null
      this.downAt = now
      this.drawn.down(x, y, now)
      this.wake?.()
      return
    }
    this.drag = {
      from: this.offsets.get(this.shown) ?? 0, x0: x, y0: y, scale, began: now, streamed, lead: 0, way: [{ t: now, y }], sideways: null, up: null,
      restAt: now + REST, ease: null, wait: this.wait,
    }
    this.stats.began = now
    this.stats.localAt = 0
    this.stats.deviceAt = 0
    this.stats.caughtAt = 0
    if (this.layer) this.scene?.settle(this.layer.id)
    this.layer = null
    this.scene?.pick(x, y)
    this.wake?.()
  }

  /** the drawn tile answered a pick, or the device moved the layer it picked */
  heard(m: SceneHeard, now: number) {
    if (this.drawn) {
      this.drawn.heard(m, now)
      return
    }
    const d = this.drag
    if (m.t === 'scroller') {
      const r = m.rect
      if (!d || !m.id || typeof m.y !== 'number' || !r || r.length !== 4) {
        this.layer = null
        return
      }
      const s = d.scale
      this.layer = { id: m.id, y: m.y * s, area: { x: r[0] * s, y: r[1] * s, w: r[2] * s, h: r[3] * s }, sent: 0 }
      d.from = this.layer.y
    } else if (m.t === 'scrolled' && this.layer && m.id === this.layer.id && typeof m.y === 'number' && d) {
      this.layer.y = m.y * d.scale
      if (this.layer.y !== d.from && !this.stats.deviceAt) this.stats.deviceAt = now
      d.restAt = now + REST
    }
  }

  move(x: number, y: number, now: number) {
    if (this.drawn) {
      this.drawn.move(x, y, now)
      return
    }
    const d = this.drag
    if (!d || d.up) return
    const dy = d.y0 - y
    if (d.sideways === null && Math.hypot(x - d.x0, dy) > SLOP) d.sideways = Math.abs(x - d.x0) > Math.abs(dy)
    if (d.sideways !== false) return
    d.lead = Math.sign(dy) * Math.max(0, Math.abs(dy) - SLOP) * d.scale
    d.way.push({ t: now, y })
    while (d.way.length > 2 && now - d.way[0].t > 80) d.way.shift()
  }

  /** the finger left. A drag that scrolled flings on, as the device's will */
  end(now: number) {
    if (this.drawn) {
      // the device has the whole drag only now, and plays it as long as it took: until then the list stands where the finger left it
      this.drawn.up(now, now - this.downAt + 2 * this.trip + 250)
      this.wake?.()
      return
    }
    const d = this.drag
    if (!d) return
    if (d.sideways !== false) {
      this.drag = null
      return
    }
    // pixels a ms, up positive. A whole swipe reaches the device as one straight move of its whole time: it flings as fast as that
    const a = d.streamed ? d.way[0] : { t: d.began, y: d.y0 }
    const b = d.way[d.way.length - 1]
    // a finger that stood still before it left throws nothing (UIScrollView's own velocity is of the last moves only)
    const still = d.streamed && now - b.t > STILL
    const v = b.t - a.t > 8 && !still ? ((a.y - b.y) * d.scale) / (b.t - a.t) : 0
    d.up = { t: now, lead: d.lead, v }
    d.restAt = Math.max(d.restAt, now + REST)
  }

  /** a drag is on the page now: draw by shift() each frame */
  get active(): boolean {
    return !!this.drag || !!this.drawn?.d
  }

  /** how far up the page shows the device's newest picture, more than the device has scrolled in it. 0: as it is. Ends the
   *  drag once the device has caught up and rests. On a drawn tile it moves the picked layer instead, and the picture stays */
  shift(now: number): number {
    if (this.drawn) {
      this.drawn.step(now)
      return 0
    }
    const r = this.lead(now)
    const k = this.layer
    if (!k) return r
    const scale = this.drag?.scale || 1
    if (!this.drag) {
      this.layer = null
      this.scene?.settle(k.id)
    } else if (r !== k.sent) {
      k.sent = r
      this.scene?.scrollBy(k.id, 0, r / scale)
    }
    return 0
  }

  private lead(now: number): number {
    const d = this.drag
    if (!d) return 0
    const area = this.layer?.area ?? this.area
    const device = (this.layer ? this.layer.y : (this.offsets.get(this.shown) ?? 0)) - d.from
    // a device that has not moved at all: either its picture is still on its way, or this was no scroll
    // (a whole swipe reaches the device only after the finger is up)
    const since = d.streamed ? d.began : d.up ? d.up.t : now
    // a whole swipe on a slow link: its first moved picture may come after LEAD_ALONE, so the page waits as long as the link says,
    // then eases back as it would have without the wait
    const waited = !d.streamed && d.up ? d.wait : 0
    const waiting = !!waited && !device && now - since <= waited
    if (d.sideways !== false || !area) {
      // nothing to move on the page: a tap, a sideways drag, or a screen whose scrolling the page has not seen yet (its first moved
      // picture shows it, so a whole swipe waits for that too)
      if (d.up && !waiting && now > d.restAt) this.drag = null
      return 0
    }
    let lead = d.lead
    if (d.up) {
      const t = now - d.up.t
      lead = d.up.lead + (d.up.v * (1 - DECELERATION ** t)) / -Math.log(DECELERATION)
    }
    let r = lead - device
    if (!device && !waiting && now - since > LEAD_ALONE + waited) r = 0
    const most = area.h * 0.6
    r = Math.max(-most, Math.min(most, r))
    if (r && !this.stats.localAt) this.stats.localAt = now
    if (Math.abs(r) < 3 * d.scale && device && !this.stats.caughtAt) this.stats.caughtAt = now
    const flung = d.up && now - d.up.t > Math.min(2500, Math.abs(d.up.v) * 900)
    if (d.up && !waiting && (flung || now > d.restAt)) {
      d.ease ||= { t: now, from: r }
      const k = Math.min(1, (now - d.ease.t) / SETTLE)
      r = d.ease.from * (1 - k * (2 - k))
      if (k >= 1) {
        if (!this.stats.caughtAt) this.stats.caughtAt = now
        this.drag = null
        return 0
      }
    }
    return Math.round(r)
  }

  /** draw the device's picture as the page has scrolled it: the area moved up by r, what it does not have yet in the colour at its
   *  edge, and the rest as it is */
  /** for probes: the device's picture last drawn, and by how much it was moved */
  last: { picture: CanvasImageSource; r: number } | null = null

  draw(ink: CanvasRenderingContext2D, picture: CanvasImageSource, r: number) {
    this.last = { picture, r }
    ink.drawImage(picture, 0, 0)
    const area = this.area
    if (!r || !area) return
    ink.save()
    ink.beginPath()
    ink.rect(area.x, area.y, area.w, area.h)
    ink.clip()
    // what the page has not got yet: the colour at the area's edge, where the content comes from
    ink.fillStyle = this.fill(picture, area, r > 0 ? area.y + area.h - 2 : area.y + 1)
    ink.fillRect(area.x, area.y, area.w, area.h)
    // only what was inside the area moves: a bar below or above it stays where it is
    const h = area.h - Math.abs(r)
    if (h > 0) {
      if (r > 0) ink.drawImage(picture, area.x, area.y + r, area.w, h, area.x, area.y, area.w, h)
      else ink.drawImage(picture, area.x, area.y, area.w, h, area.x, area.y - r, area.w, h)
    }
    ink.restore()
  }

  private paint: { c: OffscreenCanvas | HTMLCanvasElement; at: number; colour: string } | null = null
  /** the colour at the left margin of that row, read once per drag */
  private fill(picture: CanvasImageSource, area: Area, y: number): string {
    const at = (this.stats.began || 1) * (y > area.y + 1 ? 1 : -1)
    if (this.paint?.at === at) return this.paint.colour
    const c = this.paint?.c || (typeof OffscreenCanvas === 'function' ? new OffscreenCanvas(1, 1) : document.createElement('canvas'))
    const ink = c.getContext('2d', { willReadFrequently: true }) as CanvasRenderingContext2D | null
    let colour = '#fff'
    if (ink) {
      ink.drawImage(picture, area.x + 6, y, 1, 1, 0, 0, 1, 1)
      const [red, green, blue] = ink.getImageData(0, 0, 1, 1).data
      colour = `rgb(${red} ${green} ${blue})`
    }
    this.paint = { c, at, colour }
    return colour
  }
}

function overlaps(a: Area, b: Area): boolean {
  return a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h
}

function union(a: Area, b: Area): Area {
  const x = Math.min(a.x, b.x)
  const y = Math.min(a.y, b.y)
  return { x, y, w: Math.max(a.x + a.w, b.x + b.w) - x, h: Math.max(a.y + a.h, b.y + b.h) - y }
}
