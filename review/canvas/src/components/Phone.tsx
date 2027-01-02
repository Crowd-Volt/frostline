// The phone: a device's own screen, and on a desk the body around it (body), so that it stands on the page as a thing of its own
// whatever its app shows. In the hand the screen has all the room.
// Live mode draws the host's frames (never through React). Drive mode relays touches, scrolls and typing to the device.
import { motion } from 'motion/react'
import type { CSSProperties, ReactNode } from 'react'
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { type InputBody, pressed } from '../lib/contract'
import type { Host, Picture } from '../lib/host'
import { OneFinger, tapOf } from '../lib/press'
import { panelPoint, shape } from '../lib/layout'
import { screenWords } from '../lib/screen'
import { SceneLayer } from './SceneLayer'
import { cx } from './ui/primitives'

interface Props {
  width: number
  layoutId?: string
  className?: string
  style?: CSSProperties
  /** live: the device's frames */
  host?: Host
  device?: string
  /** a still picture instead (a captured state) */
  still?: string
  /** relay input to the device */
  drive?: boolean
  /** called on the first touch; return false to swallow it (taking control is the whole gesture) */
  onFirstTouch?: () => Promise<boolean>
  /** a wheel over the phone may take control (a person's device), not only a touch */
  wheelTakes?: boolean
  onInputRefused?: () => void
  children?: ReactNode
  /** words in the screen's place, over the last picture too: nothing comes of it now */
  instead?: string | null
  dim?: boolean
  ring?: 'blue' | 'orange' | null
  label?: string
  /** how thick the phone's body is around the screen; 0 or not given: the screen alone */
  body?: number
  /** the page says elsewhere what is true of this phone (the line under it): nothing is written over its screen */
  plain?: boolean
  /** it takes its new size at once: the page moves it itself (it turns) */
  atOnce?: boolean
  /** what the input layer is called to a screen reader (it says what a click does) */
  inputLabel?: string
}

interface Touch {
  id: number
  x: number
  y: number
  down: boolean
}

export function Phone(p: Props) {
  const { width } = p
  const stands = p.host && p.device && !p.still ? p.host.stands(p.device) : null
  const { height, radius } = shape(width, stands)
  // the panel as the device has it, turned so that its app is upright
  const turn = stands?.turn ?? 0
  const panel: CSSProperties = turn
    ? {
        ...(turn === 180 ? { width, height } : { width: height, height: width }),
        transformOrigin: '0 0',
        transform: `translate(${turn === 270 ? 0 : width}px, ${turn === 90 ? 0 : height}px) rotate(${turn}deg)`,
      }
    : { width: '100%', height: '100%' }
  const canvas = useRef<HTMLCanvasElement>(null)
  const box = useRef<HTMLDivElement>(null)
  const [hasFrame, setHasFrame] = useState(() => !!(p.host && p.device && !p.still && p.host.lastFrame(p.device)))
  const [slow, setSlow] = useState(false)
  // the picture this browser kept of it stands there until the phone's own has come, and goes as that one shows
  const kept = p.host && p.device && !p.still ? p.host.kept(p.device) : null
  const [before, setBefore] = useState(() => !hasFrame && !!kept)
  useEffect(() => {
    if (!hasFrame || !before) return
    const t = setTimeout(() => setBefore(false), 260)
    return () => clearTimeout(t)
  }, [hasFrame, before])

  // frames: draw the last one at once (a remount after a zoom shows no gap), then every new one
  useLayoutEffect(() => {
    if (!p.host || !p.device || p.still) return
    const host = p.host
    const name = p.device
    const draw = (b: Picture | null) => {
      const c = canvas.current
      if (!c) return
      if (!b) {
        c.width = c.height = 0
        setHasFrame(false)
        return
      }
      if (c.width !== b.width || c.height !== b.height) {
        c.width = b.width
        c.height = b.height
      }
      const ink = c.getContext('2d')
      if (ink) local.draw(ink, b, local.shift(performance.now()))
      setHasFrame(true)
    }
    // while a drag scrolls on the page, every frame of the browser's draws the device's newest picture where the page has it
    const local = host.local(name)
    let loop = 0
    const tick = () => {
      loop = 0
      const b = host.lastFrame(name)
      if (b) draw(b)
      if (local.active) loop = requestAnimationFrame(tick)
    }
    local.wake = () => {
      if (!loop) loop = requestAnimationFrame(tick)
    }
    const last = host.lastFrame(name)
    if (last) draw(last)
    const off = host.onFrame(name, (b) => (loop ? undefined : draw(b)))
    const t = window.setTimeout(() => setSlow(true), 500)
    return () => {
      off()
      clearTimeout(t)
      cancelAnimationFrame(loop)
      if (local.wake) local.wake = null
    }
  }, [p.host, p.device, p.still])

  const around = p.body ?? 0
  const ring =
    p.ring === 'orange'
      ? `0 0 0 ${around + 2}px var(--color-bg), 0 0 0 ${around + 4}px var(--color-orange)`
      : p.ring === 'blue'
        ? `0 0 0 ${around + 2}px var(--color-bg), 0 0 0 ${around + 4}px var(--color-blue)`
        : around
          ? undefined
          : '0 0 0 1px var(--color-edge)'

  return (
    <motion.div
      ref={box}
      layoutId={p.layoutId}
      layout={p.layoutId ? true : undefined}
      transition={{ layout: p.atOnce ? { duration: 0 } : { type: 'spring', bounce: 0, duration: 0.42 } }}
      className={cx('relative shrink-0', p.className)}
      style={{ width, height, borderRadius: radius, boxShadow: ring, ...p.style }}
      aria-label={p.label}
    >
      {around ? <i aria-hidden className="phone-body" style={{ inset: -around, borderRadius: radius + around }} /> : null}
      <div className="phone-screen">
        {p.still ? (
          <img src={p.still} alt="" draggable={false} className="absolute inset-0 size-full select-none object-cover" />
        ) : (
          <div data-panel={turn ? 'turned' : ''} className="absolute left-0 top-0" style={panel}>
            <canvas ref={canvas} className={cx('size-full', before || !p.plain ? '' : 'transition-opacity duration-200')} style={{ opacity: hasFrame ? 1 : 0 }} />
            {p.host?.drawn && p.device && width > 200 ? <SceneLayer host={p.host} device={p.device} /> : null}
          </div>
        )}
        {before && kept ? <Before kept={kept} w={width} h={height} gone={hasFrame} /> : null}
        {p.instead ? (
          <div className={cx('pointer-events-none absolute inset-0 grid place-items-center bg-plate text-center text-fg-2', width > 200 ? 'px-6 text-ui' : 'px-3 text-meta')}>
            {p.instead}
          </div>
        ) : !p.plain && !p.still && !hasFrame && slow ? (
          <div className="absolute inset-0 grid place-items-center text-meta text-fg-2">Connecting…</div>
        ) : null}
        {p.dim ? <div className="pointer-events-none absolute inset-0 bg-black/45" /> : null}
        {p.children}
        {p.host && p.device && !p.still ? <Held host={p.host} device={p.device} small={width <= 200} plain={p.plain} /> : null}
        {p.host && p.device && !p.still && !p.plain && width > 200 ? <Age host={p.host} device={p.device} /> : null}
        {p.drive && p.host && p.device ? (
          <Relay host={p.host} device={p.device} onFirstTouch={p.onFirstTouch} onRefused={p.onInputRefused} wheelTakes={p.wheelTakes} label={p.inputLabel} />
        ) : null}
      </div>
    </motion.div>
  )
}

/** the phone's last picture, as the opening drew it (lib/opening.ts) */
function Before({ kept, w, h, gone }: { kept: { picture: ImageBitmap; turn: number }; w: number; h: number; gone: boolean }) {
  const canvas = useRef<HTMLCanvasElement>(null)
  useLayoutEffect(() => {
    const c = canvas.current
    if (!c) return
    c.width = kept.picture.width
    c.height = kept.picture.height
    c.getContext('2d')?.drawImage(kept.picture, 0, 0)
  }, [kept.picture])
  const turned = kept.turn % 180 !== 0
  return (
    <canvas
      ref={canvas}
      data-last=""
      aria-hidden
      className="pointer-events-none transition-opacity duration-200"
      style={{
        opacity: gone ? 0 : undefined,
        width: turned ? h : w,
        height: turned ? w : h,
        transformOrigin: '0 0',
        transform: kept.turn ? `translate(${kept.turn === 270 ? 0 : w}px, ${kept.turn === 90 ? 0 : h}px) rotate(${kept.turn}deg)` : undefined,
      }}
    />
  )
}

/** a held screen (the app at Home, the device locked, the display not drawing): no frame comes, so the page covers the
 *  picture and the drawn scene with the device's plain ground and names the state */
function Held({ host, device, small, plain }: { host: Host; device: string; small: boolean; plain?: boolean }) {
  const [words, setWords] = useState<string | null>(null)
  useEffect(() => {
    const t = setInterval(() => setWords(screenWords(host.screen(device))), 250)
    return () => clearInterval(t)
  }, [host, device])
  if (!words) return null
  return (
    <div role="status" data-screen={host.screen(device)} className="pointer-events-none absolute inset-0 z-10 grid place-items-center bg-plate">
      {plain ? null : <span className={small ? 'text-meta text-fg-2' : 'text-body text-fg-2'}>{words}</span>}
    </div>
  )
}

/** how old the picture is, once a person would notice: what they see is then not what the device shows */
function Age({ host, device }: { host: Host; device: string }) {
  const [old, setOld] = useState(0)
  const [oneWay, setOneWay] = useState(false)
  useEffect(() => {
    const t = setInterval(() => {
      const ms = host.behind(device)
      setOld(ms > 1000 ? Math.round(ms / 1000) : 0)
      setOneWay(host.oneWay())
    }, 250)
    return () => clearInterval(t)
  }, [host, device])
  if (!old && !oneWay) return null
  return (
    <div role="status" data-picture-age={old} className="pointer-events-none absolute inset-x-0 top-[7%] z-10 flex justify-center">
      <span className="rounded-full bg-black/75 px-3 py-1 text-meta text-white tabular-nums">
        {old ? `Slow connection · picture ${old} s old` : 'Only one connection gets through: pictures may lag'}
      </span>
    </div>
  )
}

/** a finger's way as at most 40 places: all of the last tenth of a second, which is the fling, and the rest evenly */
export function ownWay(way: [number, number, number][]): [number, number, number][] {
  const ms = way[way.length - 1][0]
  const late = way.filter((w) => w[0] > ms - 100).slice(-16)
  const early = way.slice(0, way.length - late.length)
  const n = 40 - late.length
  const some = early.length <= n ? early : Array.from({ length: n }, (_, i) => early[Math.floor((i * early.length) / n)])
  return [...some, ...late].map(([t, x, y]) => [Math.min(t, 9900), x, y])
}

/** pointer, wheel and keys → the device's input, in its interface points */
function Relay({ host, device, onFirstTouch, onRefused, wheelTakes, label }: { host: Host; device: string; onFirstTouch?: () => Promise<boolean>; onRefused?: () => void; wheelTakes?: boolean; label?: string }) {
  const layer = useRef<HTMLDivElement>(null)
  const [touch, setTouch] = useState<Touch | null>(null)
  // a touch remembers its claim: the lease reply can land after the finger is up (a click is ~50 ms, a claim ~100+)
  const down = useRef<{ x: number; y: number; t: number; ready: Promise<boolean>; local: boolean; way: [number, number, number][] } | null>(null)
  const wheel = useRef<{ x: number; y: number; dx: number; dy: number; timer: number } | null>(null)
  // a person's input goes one request at a time, in the order they made it; letters typed while one is out go together
  const queue = useRef<InputBody[]>([])
  const sending = useRef(false)
  const ids = useRef(0)
  const [finger] = useState(() => new OneFinger())
  const claiming = useRef<Promise<boolean> | null>(null)

  const toPoints = (clientX: number, clientY: number) => {
    const r = layer.current!.getBoundingClientRect()
    const size = host.size(device) || { w: 402, h: 874 }
    const { x, y } = panelPoint((clientX - r.left) / r.width, (clientY - r.top) / r.height, size, host.stands(device)?.turn ?? 0)
    return { x: Math.round(x * 10) / 10, y: Math.round(y * 10) / 10, cssX: clientX - r.left, cssY: clientY - r.top }
  }
  const send = async (b: InputBody) => {
    if (!host.holds(device)) return
    const q = queue.current
    const last = q[q.length - 1]
    if (b.kind === 'type' && last?.kind === 'type' && last.text.length + b.text.length <= 200) last.text += b.text
    else q.push({ ...b })
    if (sending.current) return
    sending.current = true
    try {
      for (let next = q.shift(); next; next = q.shift()) {
        if (await host.input(device, next)) continue
        q.length = 0 // what came after it was meant for a screen that never came
        onRefused?.()
      }
    } finally {
      sending.current = false
    }
  }

  useEffect(() => {
    const el = layer.current!
    const onWheel = (e: WheelEvent) => {
      e.preventDefault()
      // scrolling over a person's phone takes control like a touch; over an agent's it never does (too easy by accident)
      if (!host.holds(device)) {
        if (!wheelTakes || !onFirstTouch) return
        if (!claiming.current) claiming.current = onFirstTouch().finally(() => setTimeout(() => (claiming.current = null), 0))
      }
      const p = toPoints(e.clientX, e.clientY)
      const w = wheel.current || { x: p.x, y: p.y, dx: 0, dy: 0, timer: 0 }
      const r = el.getBoundingClientRect()
      const size = host.size(device) || { w: 402, h: 874 }
      const turn = host.stands(device)?.turn ?? 0
      const [from, to] = [panelPoint(0, 0, size, turn), panelPoint(e.deltaX / r.width, e.deltaY / r.height, size, turn)]
      w.dx += to.x - from.x
      w.dy += to.y - from.y
      clearTimeout(w.timer)
      w.timer = window.setTimeout(async () => {
        const g = wheel.current
        wheel.current = null
        if (!g) return
        if (!host.holds(device) && claiming.current) await claiming.current
        const clamp = (v: number, lo: number, hi: number) => Math.max(lo, Math.min(hi, v))
        const dy = clamp(g.dy, -size.h * 0.6, size.h * 0.6)
        const dx = clamp(g.dx, -size.w * 0.6, size.w * 0.6)
        if (Math.abs(dy) < 4 && Math.abs(dx) < 4) return
        if (!host.holds(device)) return
        // content follows the wheel: scrolling down moves the content up
        const x1 = clamp(g.x, 40, size.w - 40)
        const y1 = clamp(g.y - (dy < 0 ? 0 : 0), 80, size.h - 80)
        send({ kind: 'swipe', x1, y1, x2: clamp(x1 - dx, 8, size.w - 8), y2: clamp(y1 - dy, 60, size.h - 40), ms: 260 })
      }, 110)
      wheel.current = w
    }
    el.addEventListener('wheel', onWheel, { passive: false })
    return () => el.removeEventListener('wheel', onWheel)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [host, device])

  return (
    <div
      ref={layer}
      tabIndex={0}
      role="application"
      aria-label={label || 'Device screen: click to tap, drag to swipe, type to enter text'}
      data-device-input
      className="finger absolute inset-0 touch-none outline-none select-none [-webkit-touch-callout:none]"
      onPointerDown={async (e) => {
        if (!finger.down(e)) return
        layer.current?.focus({ preventScroll: true })
        layer.current?.setPointerCapture(e.pointerId)
        const p = toPoints(e.clientX, e.clientY)
        const id = ++ids.current
        setTouch({ id, x: p.cssX, y: p.cssY, down: true })
        // the first touch takes control; on an agent's device it does only that (onFirstTouch says false: swallow it)
        const ready = !host.holds(device) && onFirstTouch ? onFirstTouch() : Promise.resolve(true)
        const d = { x: p.x, y: p.y, t: performance.now(), ready, local: false, way: [[0, p.x, p.y]] as [number, number, number][] }
        down.current = d
        // the page scrolls at once; the device has the whole swipe once it is up
        if (!host.holds(device) && !(await ready)) return
        if (down.current !== d || !host.holds(device)) return
        const b = host.lastFrame(device)
        const size = host.size(device)
        if (b && size) {
          host.local(device).begin(d.x, d.y, b.width / size.w, performance.now(), false)
          d.local = true
        }
      }}
      onPointerMove={(e) => {
        if (!down.current || !finger.is(e)) return
        const p = toPoints(e.clientX, e.clientY)
        down.current.way.push([Math.round(performance.now() - down.current.t), p.x, p.y])
        if (down.current.local) host.local(device).move(p.x, p.y, performance.now())
        setTouch((t) => (t ? { ...t, x: p.cssX, y: p.cssY } : t))
      }}
      onPointerUp={async (e) => {
        if (!finger.up(e)) return
        const d = down.current
        down.current = null
        setTouch((t) => (t ? { ...t, down: false } : t))
        if (!d) return
        const p = toPoints(e.clientX, e.clientY)
        if (d.local) {
          host.local(device).move(p.x, p.y, performance.now())
          host.local(device).end(performance.now())
        }
        const held = Math.round(performance.now() - d.t)
        const ms = Math.max(50, Math.min(3000, held))
        if (!(await d.ready)) return
        const dist = Math.hypot(p.x - d.x, p.y - d.y)
        if (dist < 8) send(tapOf(p.x, p.y, held))
        else if (d.local && host.local(device).drawn) send({ kind: 'touch', way: ownWay([...d.way, [ms, p.x, p.y]]) })
        else send({ kind: 'swipe', x1: d.x, y1: d.y, x2: p.x, y2: p.y, ms })
      }}
      onContextMenu={(e) => e.preventDefault()} // a long press is the app's, not the browser's menu
      onPointerCancel={(e) => {
        if (!finger.up(e)) return
        if (down.current?.local) host.local(device).end(performance.now())
        down.current = null
        setTouch(null)
      }}
      onKeyDown={(e) => {
        if (e.metaKey || e.ctrlKey || e.altKey) return
        if (e.key === 'Escape') {
          // typing into a phone you hold: the first Esc stops typing, like leaving a text field; otherwise it goes on
          // to the page, which closes the device
          ;(e.currentTarget as HTMLElement).blur()
          if (!host.holds(device)) return
          e.preventDefault()
          return
        }
        if (!host.holds(device)) return
        const input = pressed(e.key)
        if (!input) return
        send(input)
        e.preventDefault()
      }}
    >
      {touch ? (
        <span
          key={touch.id}
          className={cx('touch-dot pointer-events-none absolute size-9 -translate-x-1/2 -translate-y-1/2 rounded-full', touch.down ? 'is-down' : 'is-up')}
          style={{ left: touch.x, top: touch.y }}
          onAnimationEnd={() => setTouch((t) => (t && !t.down ? null : t))}
        />
      ) : null}
    </div>
  )
}
