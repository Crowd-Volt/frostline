// A device drawn in the browser from its scene (review/live/scene: renderer.js in a worker, feed.js for the edge's parts). It sits
// over the phone's own canvas, which keeps showing the device's pictures: the renderer shows its drawing only once its first scene
// is whole, and cuts what it cannot draw from the newest picture, which the page hands it as a bitmap.
import { useEffect, useRef } from 'react'
// @ts-expect-error plain JS, the page's half of the scene feed
import { Feed } from '../../../live/scene/feed.js'
// @ts-expect-error plain JS, the drawn renderer
import { loadCanvasKit, sceneRenderer } from '../../../live/scene/renderer.js'
import { type Host, type Picture, type Pictures, probing } from '../lib/host'
import type { SceneHeard } from '../lib/localscroll'
import { perSession } from '../lib/sessions'

const PICTURES_MS = 100 // the renderer is given a new picture at most this often: it cuts only what it cannot draw
const WHOLE_MS = 1000 // the renderer drew the whole screen (or all but a sliver) for this long: fewer pictures, or none
const SLIVER = 0.05 // a share of the screen cut from pictures this small needs only a picture every 2 s
const LOOK_MS = 250 // how often the page reads the renderer's counter

interface Renderer {
  mount(el: HTMLElement): void
  unmount(): void
  accept(rec: object, body: Uint8Array | null): void
  /** media: when the device rendered the picture (lib/media.ts), undefined when no one said */
  picture(bm: ImageBitmap, media?: number): void
  stats(): { mode: string; drawn: number; cut: number; missing: number; worker?: boolean }
  pick(x: number, y: number): void
  scrollBy(id: number, dx: number, dy: number): void
  settle(id: number): void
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
    scroll: (m: SceneHeard) => local.heard(m, performance.now()),
  })
  r.mount(el)
  local.scene = r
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
  let since = 0
  let was: Pictures = 'all'
  const look = window.setInterval(() => {
    const s = r.stats()
    const want: Pictures = s.mode !== 'scene' || s.missing > 0 || s.cut > SLIVER ? 'all' : s.cut === 0 ? 'none' : 'slow'
    const now = performance.now()
    if (want === 'all') host.pictures(device, 'all') // at once: something shows that only a picture has
    else if (want !== was) since = now
    else if (now - since >= WHOLE_MS) host.pictures(device, want)
    was = want
  }, LOOK_MS)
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
    clearInterval(look)
    host.pictures(device, 'all')
    offFrames()
    offRecs()
    offParts()
    offLink()
    unwatch()
    feed?.end()
    if (local.scene === r) local.scene = null
    r.unmount()
  }
}
