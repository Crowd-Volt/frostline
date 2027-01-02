// One phone, and the line under it. All the page knows and can do about a phone goes through that line (Line.tsx); what an agent
// did on it stands beside it once you ask for it.
import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { activity } from '../lib/activity'
import { appName, type DeviceRow, folds, type InputBody, isAgent, testWords, upName } from '../lib/contract'
import { copyText } from '../lib/copy'
import { useKeyboard, useWatch, type Viewport } from '../lib/hooks'
import type { Host } from '../lib/host'
import { inHand, LINE, PANEL, PANEL_GAP, stage } from '../lib/layout'
import { type Does, lag, standing } from '../lib/standing'
import { type Act, type Came, Line, type Open } from './Line'
import { Phone } from './Phone'
import { Session } from './Session'
import { Sheet } from './Sheet'
import { Typing } from './Typing'

const MOVE = { type: 'spring' as const, bounce: 0, duration: 0.42 }
const TURNS_MS = 5000 // a phone that turns has turned by then; an app that stays says so after about 3 s
const CALLS = 'frostline.calls' // whether the calls stand open, in this browser

const opened = () => {
  try {
    return localStorage.getItem(CALLS) === '1'
  } catch {
    return false
  }
}

interface Props {
  host: Host
  /** '' while the page does not know yet which phone it will be */
  name: string
  vp: Viewport
  grant: boolean
  others: DeviceRow[]
  onOpen: (name: string | null) => void
  onGiveBack: (name: string, note?: string) => void
}

export function One({ host, name, vp, grant, others, onOpen, onGiveBack }: Props) {
  useWatch(host, name || null, ['frames', 'calls'])
  const reduce = useReducedMotion()
  const hand = inHand(vp.w, vp.h)
  const d = host.device(name)
  const calls = host.calls(name)
  const act = useMemo(() => activity(calls), [calls])
  const agent = !!d && isAgent(d)
  const holds = host.holds(name)
  const replay = !!d?.replay || host.replay

  // what it was when it was last here, for a phone that is gone: this page's own memory, or the browser's
  const row = useRef<DeviceRow | null>(null)
  if (d) row.current = d
  const knew = host.knew(name)
  const mine = host.starting.find((s) => s.name === name)
  const failed = d || mine ? undefined : host.failed.get(name)
  const asked = mine ?? failed
  const was = asked ? { app: asked.app, up: asked.up, agent: false } : row.current ? { app: appName(row.current), up: upName(row.current), agent: isAgent(row.current) } : knew ? { app: knew.app, up: knew.up, agent: false } : null

  // time passes for the words that say how long
  const [now, setNow] = useState(() => performance.now())
  useEffect(() => {
    const t = setInterval(() => setNow(performance.now()), 500)
    return () => clearInterval(t)
  }, [])
  const began = useRef(performance.now())
  const shows = host.isLive(name) && !!host.lastFrame(name)
  if (shows) began.current = Infinity
  else if (began.current === Infinity) began.current = now
  // the wait for a picture begins once the phone is up
  const up = d?.state === 'ready'
  const wasUp = useRef(up)
  if (up && !wasUp.current && !shows) began.current = performance.now()
  wasUp.current = up
  const [notice, setNotice] = useState<string | null>(null)
  const noticeTimer = useRef(0)
  const say = useCallback((s: string) => {
    setNotice(s)
    clearTimeout(noticeTimer.current)
    noticeTimer.current = window.setTimeout(() => setNotice(null), 2600)
  }, [])

  const late = useRef(0)
  late.current = lag(host.behind(name), late.current)
  const asks = others.find((o) => o.needs)
  const s = standing({
    link: name, device: d, was, answered: host.status === 'ok', activity: act, holds, grant, others: others.length, screen: host.screen(name),
    lost: host.lostAt === null ? null : now - host.lostAt,
    waiting: shows || d?.test ? null : Math.max(0, now - began.current),
    starting: mine ? Date.now() - mine.since : null, stops: mine?.stops, failed,
    behind: late.current,
    stopping: host.stopping.has(name),
    asks: asks ? { app: appName(asks), why: asks.needs!.why } : null,
    now: Date.now(),
  })
  const ended = host.status === 'ok' && !d && !mine

  // ---- taking and giving the controls
  // your own phone is yours while you are on it: leaving it lets it go (an agent's waits for Give back)
  useEffect(
    () => () => {
      const r = host.device(name)
      if (r && !isAgent(r) && host.holds(name)) host.release(name)
    },
    [host, name],
  )
  const claim = useCallback(async (): Promise<Came> => {
    if (replay) return { ok: false, why: 'This is a recording' }
    const r = await host.claim(name)
    if (r.ok) return { ok: true }
    return { ok: false, why: r.why === 'in-use' ? 'Someone else is using it' : r.why === 'scope' ? 'This link doesn’t reach it' : r.why === 'offline' ? 'No connection' : 'Can’t be used right now' }
  }, [host, name, replay])
  // the first touch takes control. On an agent's phone, and on one that runs a test, it does only that: nothing reaches the
  // screen, so a stray click never disturbs the work
  const firstTouch = useCallback(async () => {
    const c = await claim()
    if (!c.ok) say(c.why)
    return c.ok && !!d && !isAgent(d) && !d.test
  }, [claim, say, d])
  const [draft, setDraft] = useState('')
  useEffect(() => {
    if (!holds) setDraft('') // control that ended takes its draft along: no later give-back sends words you cannot see
  }, [holds])

  // ---- what the line does
  const [open, setOpen] = useState<Open>('no')
  const [typing, setTyping] = useState(false)
  const [beside, setBeside] = useState(opened)
  const [sheet, setSheet] = useState(false)
  const showCalls = (on: boolean) => {
    if (hand) return setSheet(on)
    setBeside(on)
    try {
      localStorage.setItem(CALLS, on ? '1' : '0')
    } catch {
      /* a private window: open until the page goes */
    }
  }
  const phone = useRef<HTMLDivElement>(null)
  const app = s.name || 'It'
  const stayed = useRef<((upright: boolean) => void) | null>(null)
  useEffect(() => host.onStayed(name, (upright) => stayed.current?.(upright)), [host, name])
  const stood = host.stands(name)
  const standsNow = useRef(stood)
  standsNow.current = stood

  const send = async (b: InputBody): Promise<Came> => {
    if (!host.holds(name)) {
      const c = await claim()
      if (!c.ok) return c
    }
    return (await host.input(name, b)) ? { ok: true } : { ok: false, why: 'It didn’t reach the phone' }
  }
  const rotate = async (): Promise<Came> => {
    const from = standsNow.current
    lean(phone.current, from?.asHeld === false, !!reduce) // the press is answered at once: the phone begins to go; it goes round, or comes back
    const answer = new Promise<Came>((done) => {
      const end = (c: Came) => {
        clearInterval(look)
        clearTimeout(late)
        stayed.current = null
        done(c)
      }
      stayed.current = (upright) => end({ ok: false, why: `This app only works ${upright ? 'upright' : 'on its side'}` })
      const look = setInterval(() => standsNow.current?.turn !== from?.turn && end({ ok: true }), 60)
      const late = setTimeout(() => end({ ok: false, why: 'It didn’t turn' }), TURNS_MS)
    })
    const sent = await send({ kind: 'rotate', to: from?.asHeld === false ? 'portrait' : 'landscape-left' })
    return sent.ok ? answer : sent
  }
  const shoot = async (): Promise<Came> => {
    const got = await host.shot(name)
    if (typeof got === 'string') return { ok: false, why: got }
    flash(phone.current, !!reduce)
    const a = document.createElement('a')
    a.href = URL.createObjectURL(got)
    a.download = `${app} ${new Date().toLocaleString('sv').replaceAll(':', '.')}.png`
    a.click()
    setTimeout(() => URL.revokeObjectURL(a.href), 10_000)
    return { ok: true, word: 'Saved' }
  }
  const type = async () => {
    const c = host.holds(name) ? ({ ok: true } as Came) : await claim()
    if (c.ok) setTyping(true)
    return c
  }
  const copy = async (link: string | null, word: string): Promise<Came> => {
    if (!link) return { ok: false, why: 'This link can’t share it' }
    if (!(await copyText(link))) window.prompt('Copy this link', link)
    return { ok: true, word }
  }

  const cannot = s.away || (replay ? 'This is a recording' : null)
  const acts: Act[] = !name || failed || (ended && !was) ? [] : [
    { id: 'rotate', word: 'Rotate', doing: 'Turning', cannot, run: rotate },
    { id: 'shot', word: 'Screenshot', doing: 'Taking it', cannot: s.away || (host.screen(name) !== 'shown' ? 'Nothing is shown' : null), run: shoot },
    { id: 'type', word: 'Type', cannot, run: type, closes: true },
    { id: 'calls', word: 'Activity', on: hand ? undefined : beside, run: () => showCalls(hand || !beside), closes: true },
    ...(grant ? [] : [{ id: 'devices', word: 'Devices', run: () => onOpen(null), closes: true }]),
  ]
  const more: Act[] = !d ? [] : [
    ...(d.posture && !replay ? folds(d.posture).map(([to, word]) => ({ id: 'fold-' + to, word, cannot, run: () => send({ kind: 'fold', to }) })) : []),
    { id: 'link', word: 'Copy link', run: () => copy(`${location.origin}${location.pathname}#d=${encodeURIComponent(name)}`, 'Copied') },
    ...(grant || replay ? [] : [
      { id: 'share', word: 'Share for an hour', cannot: s.away ? s.away : null, run: async () => copy(await host.share(name), 'Link copied') },
      { id: 'stop', word: 'Stop', sure: agent ? 'Stop it? The agent loses it' : 'Stop it?', danger: true, cannot: s.away ? s.away : null, closes: true,
        run: async (): Promise<Came> => ((await host.stop(name)) ? { ok: true } : { ok: false, why: 'It can’t be stopped here' }) },
    ]),
  ]
  const does = async (what: Does) => {
    if (what === 'devices') onOpen(null)
    else if (what === 'show' && asks) onOpen(asks.name)
    else if (what === 'back') {
      onGiveBack(name, draft)
      setOpen('no')
    } else if (what === 'room') setOpen('room')
    else if (was) host.startDevice({ up: was.up, name: was.app }, name)
  }
  // a full machine: which phone goes is for the person to say. Nothing here knows whose work is on them, so none is proposed
  const few = hand ? 5 : 4
  const canGo: Act[] = !failed?.full || !was ? [] : [...others].sort((a, b) => +isAgent(a) - +isAgent(b)).slice(0, others.length > few ? few - 1 : few).map((o) => ({
    id: o.name,
    word: others.some((x) => x !== o && appName(x) === appName(o)) ? `${appName(o)} ${o.name}` : appName(o),
    note: isAgent(o) ? 'An agent uses it' : o.test ? 'Runs a test' : o.driven === 'other' ? 'In use' : null,
    sure: isAgent(o) ? 'Stop it? The agent loses it' : o.test ? 'Stop it? Its test is lost' : `Stop ${appName(o)}?`,
    cannot: o.driven === 'other' ? 'Someone else is using it' : null,
    run: () => void host.startDevice({ up: was.up, name: was.app }, name, o),
    closes: true,
  }))
  if (canGo.length && others.length > few) canGo.push({ id: 'devices', word: 'All devices', run: () => onOpen(null), closes: true })

  // ---- where it all stands
  const keyboard = useKeyboard()
  const panel = beside && !hand && !!name && !ended
  const room = keyboard && typing ? { ...vp, h: vp.h - keyboard, safe: { ...vp.safe, b: 0 } } : vp
  const at = stage(room, stood ?? knew, panel)
  // it turned: the same phone goes round to where it stands now, in one movement
  const turn = stood?.turn ?? knew?.turn ?? 0
  const before = useRef({ turn, at })
  const turned = before.current.turn !== turn
  useLayoutEffect(() => {
    const from = before.current
    before.current = { turn, at }
    if (from.turn !== turn && !reduce) goRound(phone.current, from, { turn, at })
  })
  const line = (
    <Line
      standing={s} open={open} onOpen={setOpen} acts={acts} more={more} room={canGo} why={failed?.why ?? null} hand={hand} sideways={at.sideways} onDoes={does} notice={notice}
      onNote={(note) => {
        onGiveBack(name, note)
        setOpen('no')
      }}
      typing={typing} onTypingDone={() => setTyping(false)} draft={draft} onDraft={setDraft}
    />
  )
  const fade = { initial: { opacity: 0 }, animate: { opacity: 1, transition: { duration: 0.2 } }, exit: { opacity: 0, transition: { duration: 0.08 } } }
  return (
    <div className={cx2(hand)}>
      <h1 className="sr-only">{s.name || 'Frostline'}</h1>
      <div ref={phone} className="pointer-events-auto absolute" style={{ left: at.x, top: at.y }}>
        <Phone
          width={at.w}
          body={at.body}
          plain
          atOnce={turned}
          layoutId={name ? 'phone:' + name : undefined}
          host={name ? host : undefined}
          device={name || undefined}
          drive={!!d}
          ring={holds && agent ? 'blue' : d?.needs ? 'orange' : null}
          instead={d ? testWords(d, host.isLive(name), holds, false) : null}
          onFirstTouch={firstTouch}
          wheelTakes={!agent && !replay}
          inputLabel={replay ? 'Recorded screen: it plays back and can’t be used' : agent && !holds ? 'The agent’s phone: click to take over' : undefined}
          onInputRefused={() => say('That didn’t reach the phone')}
        >
          {/* bright is live. One that is gone, on its way or out of reach keeps what it showed last, dimmed */}
          <motion.div aria-hidden className="pointer-events-none absolute inset-0 bg-bg" initial={false} animate={{ opacity: ended || host.stopping.has(name) ? 0.62 : s.away && host.lastFrame(name) ? 0.4 : 0 }} transition={{ duration: 0.3 }} />
        </Phone>
      </div>
      {/* in the hand the list lies over the phone: a tap beside it closes it (Line) and goes no further */}
      {hand && open !== 'no' ? <div className="pointer-events-auto fixed inset-0 z-10" /> : null}
      <motion.div
        layout={reduce ? false : 'position'}
        transition={{ layout: MOVE }}
        {...fade}
        className="pointer-events-none absolute z-20 flex justify-center"
        style={
          hand
            ? at.sideways
              ? { right: vp.safe.r + 8, bottom: vp.safe.b + 8 }
              : { left: 0, width: vp.w, bottom: (keyboard && typing ? keyboard : vp.safe.b) + 9 }
            : { left: at.x + at.w / 2 - vp.w / 2, width: vp.w, top: at.y + at.h + at.body + Math.max(8, Math.round((vp.h - at.y - at.h - at.body - 44) / 2)), height: Math.min(LINE, 44) }
        }
      >
        <div className="pointer-events-auto self-end">{line}</div>
      </motion.div>
      <AnimatePresence>
        {panel && d ? (
          <motion.aside
            key="calls"
            className="pointer-events-auto absolute"
            style={{ left: at.x + at.w + at.body + PANEL_GAP, top: at.y, width: PANEL, height: at.h }}
            initial={reduce ? { opacity: 0 } : { opacity: 0, x: -12 }}
            animate={{ opacity: 1, x: 0, transition: { delay: reduce ? 0 : 0.1, duration: 0.3, ease: [0.22, 1, 0.36, 1] } }}
            exit={{ opacity: 0, transition: { duration: 0.1 } }}
          >
            <Session device={d} calls={calls} />
          </motion.aside>
        ) : null}
      </AnimatePresence>
      {hand && d ? (
        <Sheet open={sheet} onClose={() => setSheet(false)} rows={calls.length} sideways={at.sideways} vp={vp} label={`Activity on ${app}`}>
          <Session device={d} calls={calls} sheet />
        </Sheet>
      ) : null}
      {typing ? <Typing host={host} name={name} hand={hand} layer={() => phone.current?.querySelector<HTMLElement>('[data-device-input]') ?? null} onEnd={() => setTyping(false)} onRefused={() => say('That didn’t reach the phone')} /> : null}
    </div>
  )
}

const cx2 = (hand: boolean) => 'pointer-events-none absolute inset-0 overflow-hidden' + (hand ? ' touch-none' : '')

interface Stood {
  turn: number
  at: { x: number; y: number; w: number; h: number }
}
/** from how it stood to how it stands: it begins where it was, turned back, and goes round */
function goRound(box: HTMLElement | null, was: Stood, is: Stood) {
  if (!box) return
  const way = ((((is.turn - was.turn) % 360) + 540) % 360) - 180 // the short way round
  const quarter = Math.abs(way) === 90
  const mid = (a: Stood['at']) => [a.x + a.w / 2, a.y + a.h / 2]
  const [x0, y0] = mid(was.at)
  const [x1, y1] = mid(is.at)
  const scale = (quarter ? was.at.h : was.at.w) / is.at.w
  // it may have begun to lean already: it goes on from there
  const m = new DOMMatrix(getComputedStyle(box).transform)
  const leans = (Math.atan2(m.b, m.a) * 180) / Math.PI
  for (const a of box.getAnimations()) a.cancel()
  box.animate([{ transform: `translate(${x0 - x1}px, ${y0 - y1}px) rotate(${leans - way}deg) scale(${scale})` }, { transform: 'none' }], { duration: 560, easing: 'cubic-bezier(0.32, 0.72, 0, 1)' })
}

/** a hand begins to turn it: it leans that way, and comes back when its app stays as it stands */
function lean(box: HTMLElement | null, back: boolean, reduce: boolean) {
  const most = `rotate(${back ? 5 : -5}deg)`
  if (!reduce) box?.animate([{ transform: 'none' }, { transform: most, offset: 0.35, easing: 'cubic-bezier(0.32, 0.72, 0, 1)' }, { transform: 'none' }], { duration: 760, easing: 'cubic-bezier(0.22, 1, 0.36, 1)' })
}

/** a screenshot was taken: the screen blinks once, as the phone's own does */
function flash(box: HTMLElement | null, reduce: boolean) {
  const screen = box?.querySelector('.phone-screen')
  if (!screen || reduce) return
  const f = document.createElement('i')
  f.style.cssText = 'position:absolute;inset:0;background:#fff;pointer-events:none'
  screen.append(f)
  f.animate([{ opacity: 0.85 }, { opacity: 0 }], { duration: 320, easing: 'cubic-bezier(0.22,1,0.36,1)' }).onfinish = () => f.remove()
}
