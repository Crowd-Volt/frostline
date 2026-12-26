// A device drawn in the browser from its scene (review/live/scene: renderer.js in a worker, feed.js for the edge's parts). It sits
// over the phone's own canvas, which keeps showing the device's pictures: the renderer shows its drawing only once its first scene
// is whole, and cuts what it cannot draw from the newest picture, which the page hands it as a bitmap.
import { useEffect, useRef } from 'react'
// @ts-expect-error plain JS, the page's half of the scene feed
import { Feed } from '../../../live/scene/feed.js'
// @ts-expect-error plain JS, the drawn list's lead under the finger
import { Lead } from '../../../live/scene/lead.js'
// @ts-expect-error plain JS, the drawn renderer
import { loadCanvasKit, sceneRenderer } from '../../../live/scene/renderer.js'
import { type Host, type Picture, type Pictures, probing } from '../lib/host'
import type { DrawnLead, SceneHeard } from '../lib/localscroll'
import { perSession } from '../lib/sessions'

const PICTURES_MS = 100 // the renderer is given a new picture at most this often: it cuts only what it cannot draw
const WHOLE_MS = 1000 // the renderer drew the whole screen (or all but a sliver) for this long: fewer pictures, or none
const SLIVER = 0.05 // a share of the screen cut from pictures this small needs only a picture every 2 s
const LOOK_MS = 250 // how often the page reads the renderer's counter
const AGAIN_MS = [3000, 10_000, 30_000, 60_000] // a drawing that stopped answering is asked for again after this
const TOUCH_MS = 1500 // after a touch every picture comes for this long: a new screen that cannot be drawn has its picture by then

interface Renderer {
  mount(el: HTMLElement): void
  unmount(): void
  accept(rec: object, body: Uint8Array | null): void
  /** media: when the device rendered the picture (lib/media.ts), undefined when no one said */
  picture(bm: ImageBitmap, media?: number): void
  stats(): { mode: string; drawn: number; cut: number; missing: number; worker?: boolean; hung?: number }
  pick(x: number, y: number): void
  scrollBy(id: number, dx: number, dy: number): void
  settle(id: number): void
  lead(m: object): void
}

export function SceneLayer({ host, device }: { host: Host; device: string }) {
  const box = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const el = box.current
    if (!el) return
    // CanvasKit is megabytes: fetched now, beside the feed, not once the first scene record has come (renderer.js keeps it)
    loadCanvasKit().catch(() => {})
    // another session on this name: the renderer and its feed start over, so nothing of the last session's scene is drawn
    return perSession((fn) => host.onSessionChange(device, fn), () => drawScene(el, host, device))
  }, [host, device])
  return <div ref={box} data-scene className="pointer-events-none absolute inset-0" />
}

/** the scene of device's session drawn into el, until what it returns is called */
function drawScene(el: HTMLElement, host: Host, device: string): () => void {
  let feed: { part(b: Uint8Array): void; lost(): void; anew(): void; end(): void } | null = null
  // a drag scrolls the drawn layer under the finger on the page at once; the device's commits catch up (lib/localscroll.ts)
  const local = host.local(device)
  const r: Renderer = sceneRenderer(device, {
    ownPictures: true,
    lost: () => feed?.lost(),
    changed: () => look(), // the pictures show now, or no longer: not only a quarter of a second later
    scroll: (m: SceneHeard) => local.heard(m, performance.now()),
  })
  r.mount(el)
  local.scene = r
  const lead: DrawnLead = new Lead((m: object) => r.lead(m))
  local.drawn = lead
  if (probing) (globalThis as { frostlineScene?: Renderer }).frostlineScene = r // its mode, and how much it draws
  // a tile made while the scene streams (the grid's tile gave way to the focused one) asks for the stream the page has open
  feed = new Feed(r, (said: Uint8Array) => host.sayScene(device, said), {
    known: host.sceneStream(device),
    onStream: (n: number) => host.openedScene(device, n),
  })
  if (probing) (globalThis as { frostlineSceneFeed?: unknown }).frostlineSceneFeed = feed
  const offParts = host.onScene(device, (part) => feed?.part(part))
  const offLink = host.onSceneLink(() => feed?.anew())
  // live.py's own records, when the page reads it with no edge between: the renderer takes them as they come
  const offRecs = host.onSceneRecord(device, (rec, body) => r.accept(rec, body))
  const unwatch = host.watch(device, ['scene'])
  // pictures only while the renderer needs them: once it draws the whole screen (nothing cut from a picture, nothing missing)
  // for WHOLE_MS they stop, and they come back at once when anything is cut or the scene stops
  // Under a drawing without pictures lies the last one that came, of a screen that may be long gone. So a touch asks for them at once
  // (TOUCH_MS): where the drawing then does not know, there is a picture of now
  let since = 0
  let was: Pictures = 'all'
  let touchedAt = -Infinity
  let hung = 0
  let again = 0
  const look = () => {
    const s = r.stats()
    const now = performance.now()
    if ((s.hung ?? 0) > hung) {
      again = window.setTimeout(() => host.sceneAgain(device), AGAIN_MS[Math.min(hung, AGAIN_MS.length - 1)])
      hung = s.hung ?? 0
    }
    const want: Pictures = s.mode !== 'scene' || s.missing > 0 || s.cut > SLIVER || now - touchedAt < TOUCH_MS ? 'all' : s.cut === 0 ? 'none' : 'slow'
    if (want === 'all') host.pictures(device, 'all') // at once: something shows that only a picture has
    else if (want !== was) since = now
    else if (now - since >= WHOLE_MS) host.pictures(device, want)
    was = want
  }
  const looks = window.setInterval(look, LOOK_MS)
  local.touched = () => {
    touchedAt = performance.now()
    look()
  }
  // the newest picture, as a bitmap, not more often than PICTURES_MS
  let last = 0
  let due = 0
  let busy = false
  const give = async (p: Picture | null) => {
    if (!p || busy) return
    const wait = last + PICTURES_MS - performance.now()
    if (wait > 0) {
      clearTimeout(due)
      due = window.setTimeout(() => give(host.lastFrame(device)), wait)
      return
    }
    busy = true
    last = performance.now()
    // read with the picture, before anything else can draw on it: the frame on the screen as the bitmap is made of it
    // a picture that comes once in a while (slow) says nothing of when the scene is: the scene runs on its own clock
    const media = host.picturesOf(device) === 'all' ? host.pictureMedia(device) : undefined
    try {
      r.picture(await createImageBitmap(p), media)
    } catch {
      // a picture of no size yet
    } finally {
      busy = false
    }
  }
  give(host.lastFrame(device))
  const offFrames = host.onFrame(device, give)
  return () => {
    clearTimeout(due)
    clearTimeout(again)
    clearInterval(looks)
    host.pictures(device, 'all')
    offFrames()
    offRecs()
    offParts()
    offLink()
    unwatch()
    feed?.end()
    if (local.scene === r) local.scene = null
    if (local.drawn === lead) local.drawn = local.touched = null
    r.unmount()
  }
}
