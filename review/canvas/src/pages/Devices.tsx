// Devices: every live device on the host (overview), and one device up close (focus). One page, two zoom levels: the
// phone you open grows into the focus position and shrinks back into its slot.
import { AnimatePresence, LayoutGroup, motion, useReducedMotion } from 'motion/react'
import type { ReactNode } from 'react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Island, type IslandMessage, Spinner } from '../components/Island'
import { Penguin } from '../components/Penguin'
import { Phone } from '../components/Phone'
import { deviceTag, driverLine, Session } from '../components/Session'
import { notify } from '../components/Toast'
import { ArrowLeft, Copy, Link as LinkIcon, More, Plus, Rotate, Stop } from '../components/ui/icons'
import { Button, cx, Menu, MenuContent, MenuItem, MenuLabel, MenuSeparator, MenuTrigger, Tip } from '../components/ui/primitives'
import type { DeviceRow } from '../lib/contract'
import { agentClient, appName, isAgent } from '../lib/contract'
import type { Host, Starting } from '../lib/host'
import * as Popover from '@radix-ui/react-popover'
import { useHashDevice, useHost, useNow, useViewport, useWatch } from '../lib/hooks'
import { activity, ago, type Activity } from '../lib/activity'
import { CAPTION, focusSize, GAP_X, GAP_Y, grid } from '../lib/layout'
import { sayEntry } from '../lib/words'

const TOP = 56
const UNDO_MS = 2000

function order(devices: DeviceRow[]): DeviceRow[] {
  // stable: agents first (they are what you watch), then the rest; each by the app's name, as the captions read
  return [...devices].sort(
    (a, b) => Number(isAgent(b)) - Number(isAgent(a)) || appName(a).localeCompare(appName(b), undefined, { sensitivity: 'base' }) || a.name.localeCompare(b.name),
  )
}

/** your touches reach an agent's device, but until the host says who drives (S3), the agent can still act: say "driving",
 * and "control" only once the agent waits */
const controlWord = (d: DeviceRow) => (typeof d.driven === 'string' ? 'You have control' : 'You’re driving')

type Tone = 'needs' | 'control' | 'failing' | 'quiet'
/** the one line under a phone: what is true of the device now, most important first */
function statusOf(d: DeviceRow, host: Host, act: Activity, now: number): { text: string; tone: Tone } {
  if (host.starting.some((s) => s.name === d.name)) return { text: 'Starting…', tone: 'quiet' }
  if (host.stopping.has(d.name)) return { text: 'Stopping…', tone: 'quiet' }
  if (d.needs) return { text: `Needs you · ${d.needs.why}`, tone: 'needs' }
  if (host.holds(d.name) && isAgent(d)) return { text: controlWord(d), tone: 'control' }
  if (d.driven === 'other' || (d.driven === true && !host.holds(d.name))) return { text: 'Someone else is driving', tone: 'quiet' }
  if (d.test && !host.holds(d.name)) return { text: 'Runs a test', tone: 'quiet' }
  if (d.paused) return { text: d.label ? `Paused · ${d.label}` : 'Paused', tone: 'quiet' }
  if (act.background) return { text: 'The app is in the background', tone: 'quiet' }
  if (act.failing >= 2) return { text: `${act.failing} calls failed in a row`, tone: 'failing' }
  if (act.last && !d.replay) {
    const when = now / 1000 - act.last.row.t > 60 ? ` · ${ago(act.last.row.t, now)}` : ''
    if (act.failing === 1) return { text: `${sayEntry(act.last)} failed${when}`, tone: 'failing' }
    return { text: sayEntry(act.last) + when, tone: 'quiet' }
  }
  if (d.replay) return { text: d.label || driverLine(d) || 'Recorded run', tone: 'quiet' }
  if (isAgent(d)) return { text: driverLine(d) || 'Agent session', tone: 'quiet' }
  return { text: d.label || d.type || 'iPhone', tone: 'quiet' }
}

export function DevicesPage({ host }: { host: Host }) {
  useHost(host)
  const vp = useViewport()
  const [focus, setFocus] = useHashDevice()
  const devices = useMemo(() => order(host.devices), [host.devices])
  const focused = focus ? devices.find((d) => d.name === focus) : undefined
  const grantOnly = host.scope === 'grant'

  // a device that goes away (stopped here, by its agent, or at the end of its time) says so; if you were looking at it,
  // the page zooms out, and the link no longer reopens a device that is gone
  const was = useRef(new Map<string, DeviceRow>())
  useEffect(() => {
    if (host.status !== 'ok') return
    const now = new Map(devices.map((d) => [d.name, d]))
    const gone = [...was.current.values()].filter((d) => !now.has(d.name))
    was.current = now
    if (!gone.length) return
    notify(gone.length === 1 ? `${appName(gone[0])} stopped.` : `${gone.length} devices stopped.`)
    if (focus && gone.some((d) => d.name === focus)) setFocus(null, { replace: true })
  }, [devices, host.status, focus, setFocus])

  useEffect(() => {
    host.start()
  }, [host])
  // a grant reaches one device: that device is the page
  useEffect(() => {
    if (grantOnly && host.grantDevice && focus !== host.grantDevice) setFocus(host.grantDevice)
  }, [grantOnly, host.grantDevice, focus, setFocus])

  const giveBack = useCallback(
    async (name: string) => {
      const note = drafts.get(name)?.trim()
      drafts.delete(name)
      const r = await host.release(name, note || undefined)
      if (!r) return
      if (!r.ok) notify(r.message || 'The device could not be given back.')
      else if (r.answered) notify(note ? 'Given back. The agent has your note.' : 'Given back. The agent goes on.')
    },
    [host],
  )

  // ⌘↩ gives an agent its device back; Esc leaves the device (the phone's own Esc first stops typing into it)
  useEffect(() => {
    const on = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') {
        const held = host.held().filter((n) => {
          const d = host.device(n)
          return d && isAgent(d)
        })
        if (held.length) {
          e.preventDefault()
          giveBack(held[0])
        }
      } else if (e.key === 'Escape' && focus && !grantOnly && !e.defaultPrevented) {
        const t = e.target as HTMLElement | null
        if (t?.closest('[role="menu"],[role="dialog"],[role="listbox"]')) return
        setFocus(null)
      }
    }
    addEventListener('keydown', on)
    return () => removeEventListener('keydown', on)
  }, [host, focus, grantOnly, giveBack, setFocus])

  // the tab says "needs you" even when it is in the background
  const needs = devices.filter((d) => d.needs)
  useEffect(() => {
    document.title = needs.length ? `(${needs.length}) Frostline` : 'Frostline'
  }, [needs.length])

  // a device you started says when it is ready, with the way in; it never opens by itself. A failure says why.
  const [ready, setReady] = useState<{ name: string; app: string } | null>(null)
  useEffect(
    () =>
      host.onStart((e) => {
        if (!e.ok) notify(`${e.app} couldn’t start: ${e.why}`)
        else setReady({ name: e.name, app: e.app })
      }),
    [host],
  )
  useEffect(() => {
    if (!ready) return
    if (focus === ready.name) return setReady(null)
    const t = setTimeout(() => setReady(null), 8000)
    return () => clearTimeout(t)
  }, [ready, focus])

  const island = islandFor(host, devices, focus, setFocus, giveBack, ready)

  let body: ReactNode
  if (host.status === 'token') body = <NeedsLink />
  else if (host.status === 'foreign') body = <NotYours />
  else if (host.status === 'connecting') body = null
  else if (host.status === 'offline' && !devices.length) body = <Offline />
  else if (!devices.length && !host.starting.length)
    // a host with apps installed has had an agent on it: nothing is running, start one. A bare host: connect an agent.
    body = host.apps === null && host.scope === 'host' && !host.replay ? null : host.apps?.length ? <NothingRunning host={host} /> : <FirstRun />
  else
    body = (
      <LayoutGroup>
        <Overview host={host} devices={devices} starting={host.starting} vp={vp} focus={focused ? focused.name : null} onOpen={setFocus} />
        <AnimatePresence>{focused ? <Focus key={focused.name} host={host} d={focused} vp={vp} grantOnly={grantOnly} onClose={() => setFocus(null)} onGiveBack={giveBack} /> : null}</AnimatePresence>
      </LayoutGroup>
    )

  return (
    <div className="relative h-full">
      <TopBar
        left={
          focused && !grantOnly ? (
            <button className="press -ml-1.5 inline-flex h-8 items-center gap-2 rounded-[9px] px-1.5 text-ui text-fg-2 outline-none hover:text-fg" onClick={() => setFocus(null)}>
              <ArrowLeft />
              All devices
            </button>
          ) : (
            <span className="text-ui font-semibold tracking-[-0.01em] text-fg">Frostline</span>
          )
        }
        right={!focused && host.status === 'ok' && !grantOnly && (devices.length || host.starting.length) ? <NewDevice host={host} /> : null}
      />
      <Island msg={island} />
      {body}
    </div>
  )
}

// a note for the agent, as you write it beside a device you hold: Give back (the card's, or ⌘↩) sends it
const drafts = new Map<string, string>()

function islandFor(
  host: Host,
  devices: DeviceRow[],
  focus: string | null,
  open: (d: string) => void,
  giveBack: (n: string) => void,
  ready: { name: string; app: string } | null,
): IslandMessage | null {
  // control is news only on an agent's device: there it is the agent's work you are holding up, and you give it back
  const held = host.held().map((n) => host.device(n)).filter((d): d is DeviceRow => !!d && isAgent(d))
  if (held.length) {
    const d = held[0]
    return {
      key: 'control:' + d.name,
      tone: 'control',
      text: <>{controlWord(d)} · <span className="text-fg-2">{appName(d)}</span></>,
      // beside the open device its card has the button, with the note: one Give back at a time
      action: focus === d.name ? undefined : { label: 'Give back', onClick: () => giveBack(d.name) },
    }
  }
  const needs = devices.filter((d) => d.needs).sort((a, b) => (a.needs?.since || 0) - (b.needs?.since || 0))
  if (needs.length === 1) {
    const d = needs[0]
    const claim = agentClient(d)
    const who = claim ? `An agent (${claim})` : 'An agent'   // the client's name is its own claim
    return {
      key: 'needs:' + d.name,
      tone: 'needs',
      text: <>{who} needs you · <span className="text-fg-2">{d.needs!.why}</span></>,
      action: focus === d.name ? undefined : { label: 'Show', onClick: () => open(d.name) },
    }
  }
  if (needs.length > 1) {
    return { key: 'needs:many', tone: 'needs', text: `${needs.length} agents need you`, action: { label: 'Show the first', onClick: () => open(needs[0].name) } }
  }
  if (host.starting.length) {
    const s = host.starting[host.starting.length - 1]
    return { key: 'starting:' + s.name, tone: 'busy', text: host.starting.length === 1 ? <>Starting {s.app}…</> : <>Starting {host.starting.length} devices…</> }
  }
  if (ready && focus !== ready.name && devices.some((d) => d.name === ready.name)) {
    return { key: 'ready:' + ready.name, tone: 'quiet', text: <span className="text-fg">{ready.app} is ready</span>, action: { label: 'Open', onClick: () => open(ready.name) } }
  }
  if (!devices.length) return null
  if (host.replay) return { key: 'replay', tone: 'quiet', text: <>Replay · {devices.length} recorded {devices.length === 1 ? 'device' : 'devices'}</> }
  const agents = devices.filter(isAgent).length
  const parts = [`${devices.length} ${devices.length === 1 ? 'device' : 'devices'}`]
  if (agents) parts.push(`${agents} ${agents === 1 ? 'agent' : 'agents'} working`)
  return { key: 'quiet:' + parts.join(), tone: 'quiet', text: parts.join(' · ') }
}

function TopBar({ left, right }: { left: ReactNode; right?: ReactNode }) {
  // the bar has the page's own black behind it, fading out below, so phones scrolled under it never show through words
  return (
    <header className="pointer-events-none fixed inset-x-0 top-0 z-30 flex h-14 items-center justify-between bg-linear-to-b from-bg from-60% to-bg/0 px-6">
      <div className="pointer-events-auto flex items-center">{left}</div>
      <div className="pointer-events-auto flex items-center gap-2">{right}</div>
    </header>
  )
}

// ---- overview -------------------------------------------------------------------------------------------------------

function Overview({ host, devices, starting, vp, focus, onOpen }: { host: Host; devices: DeviceRow[]; starting: Starting[]; vp: { w: number; h: number }; focus: string | null; onOpen: (n: string) => void }) {
  const padX = vp.w < 1100 ? 32 : 48
  const W = vp.w - padX * 2
  const H = vp.h - TOP - 28
  const pending = starting.filter((s) => !devices.some((d) => d.name === s.name))
  const g = grid(devices.length + pending.length, W, H)
  const reduce = useReducedMotion()
  const rowH = Math.round(g.w * (874 / 402)) + CAPTION
  const blockH = g.rows * rowH + (g.rows - 1) * GAP_Y
  const top = g.scrolls ? 20 : Math.max(20, Math.round((H - blockH) / 2) - 6)
  // two devices of one app are told apart by the device's own name
  const twins = useMemo(() => {
    const n = new Map<string, number>()
    for (const d of devices) n.set(appName(d), (n.get(appName(d)) || 0) + 1)
    return n
  }, [devices])
  const now = useNow(15000)
  return (
    <motion.div
      layoutScroll
      className="absolute inset-0 overflow-y-auto"
      style={{ paddingTop: TOP }}
      animate={{ opacity: focus ? 0 : 1 }}
      transition={{ duration: focus ? 0.12 : reduce ? 0.15 : 0.24, ease: [0.23, 1, 0.32, 1], delay: focus ? 0 : 0.06 }}
      aria-hidden={focus ? true : undefined}
      inert={focus ? true : undefined}
    >
      <div
        className="mx-auto grid justify-center"
        style={{ paddingTop: top, paddingBottom: 48, gridTemplateColumns: `repeat(${g.cols}, ${g.w}px)`, columnGap: GAP_X, rowGap: GAP_Y, width: W + padX * 2, paddingInline: padX }}
      >
        <AnimatePresence initial={false}>
          {devices.map((d) => (
            <Tile key={d.name} host={host} d={d} w={g.w} hidden={!!focus} isFocus={focus === d.name} twin={(twins.get(appName(d)) || 0) > 1} now={now} onOpen={() => onOpen(d.name)} />
          ))}
        </AnimatePresence>
        {pending.map((s) => (
          <StartingTile key={'starting:' + s.name} s={s} w={g.w} />
        ))}
      </div>
    </motion.div>
  )
}

function Tile({ host, d, w, hidden, isFocus, twin, now, onOpen }: { host: Host; d: DeviceRow; w: number; hidden: boolean; isFocus: boolean; twin: boolean; now: number; onOpen: () => void }) {
  useWatch(host, hidden ? null : d.name, ['frames', 'calls'])
  const calls = host.calls(d.name)
  const act = useMemo(() => activity(calls), [calls])
  const st = statusOf(d, host, act, now)
  const h = Math.round(w * (874 / 402))
  const ring = d.needs ? 'orange' : host.holds(d.name) && isAgent(d) ? 'blue' : null
  const reduce = useReducedMotion()
  const tag = twin ? deviceTag(d) || d.name : null
  return (
    <motion.div
      layout={reduce ? false : 'position'}
      className="flex flex-col"
      style={{ width: w }}
      initial={{ opacity: 0, scale: 0.98 }}
      animate={{ opacity: host.stopping.has(d.name) ? 0.45 : 1, scale: 1 }}
      exit={{ opacity: 0, scale: 0.96, transition: { duration: 0.18 } }}
      transition={{ duration: 0.25, ease: [0.23, 1, 0.32, 1], layout: { type: 'spring', bounce: 0, duration: 0.4 } }}
    >
      <button
        className="group relative block rounded-[12%/5.5%] text-left outline-none"
        style={{ width: w, height: h }}
        onClick={onOpen}
        aria-label={`Open ${appName(d)}`}
      >
        {isFocus ? (
          <div style={{ width: w, height: h }} />
        ) : (
          <Phone
            width={w}
            layoutId={'phone:' + d.name}
            host={host}
            device={d.name}
            ring={ring}
            className="transition-[filter] duration-200 [@media(hover:hover)]:group-hover:brightness-[1.06]"
          />
        )}
      </button>
      <div className="mt-3 min-h-[36px] px-0.5">
        <div className="truncate text-ui font-medium text-fg">
          {appName(d)}
          {tag ? <span className="font-normal text-fg-3"> · {tag}</span> : null}
        </div>
        <div className={cx('flex items-center gap-1.5 truncate text-ui', st.tone === 'needs' ? 'text-orange' : st.tone === 'control' ? 'text-blue-text' : 'text-fg-2')}>
          {st.tone === 'failing' ? <span className="size-[6px] shrink-0 rounded-full bg-red" aria-label="failing" /> : null}
          <span className="truncate">{st.text}</span>
        </div>
      </div>
    </motion.div>
  )
}

/** a device on its way: the phone's shape, quiet, with how long it has taken so far */
function StartingTile({ s, w }: { s: Starting; w: number }) {
  const h = Math.round(w * (874 / 402))
  const [, tick] = useState(0)
  useEffect(() => {
    const t = setInterval(() => tick((n) => n + 1), 1000)
    return () => clearInterval(t)
  }, [])
  const secs = Math.max(0, Math.round((Date.now() - s.since) / 1000))
  return (
    <motion.div className="flex flex-col" style={{ width: w }} initial={{ opacity: 0, scale: 0.98 }} animate={{ opacity: 1, scale: 1 }} transition={{ duration: 0.25, ease: [0.23, 1, 0.32, 1] }}>
      <div className="grid place-items-center border border-line bg-raised" style={{ width: w, height: h, borderRadius: w * (55 / 402) }}>
        <Spinner size={18} />
      </div>
      <div className="mt-3 min-h-[36px] px-0.5">
        <div className="truncate text-ui font-medium text-fg">{s.app}</div>
        <div className="tnum truncate text-ui text-fg-2">Starting{secs >= 2 ? ` · ${secs} s` : '…'}</div>
      </div>
    </motion.div>
  )
}

// ---- one device ------------------------------------------------------------------------------------------------------

function Focus({ host, d, vp, grantOnly, onClose, onGiveBack }: { host: Host; d: DeviceRow; vp: { w: number; h: number }; grantOnly: boolean; onClose: () => void; onGiveBack: (n: string) => void }) {
  useWatch(host, d.name, ['frames', 'calls'])
  const reduce = useReducedMotion()
  const calls = host.calls(d.name)
  // the rail is always there, so nothing moves under your finger: taking control, or a first call arriving, only fills it
  const railW = vp.w >= 1180 ? 360 : 320
  const gap = 56
  const avail = vp.h - TOP - 76
  const size = focusSize(vp.w - (railW + gap) - 96, avail)
  // "Undo" goes after UNDO_MS without waiting for another render (the card's Give back stays)
  const [, setTick] = useState(0)
  useEffect(() => {
    const since = host.heldSince(d.name)
    if (!since) return
    const left = UNDO_MS - (performance.now() - since)
    if (left <= 0) return
    const t = setTimeout(() => setTick((n) => n + 1), left + 20)
    return () => clearTimeout(t)
  })
  const [notice, setNotice] = useState<string | null>(null)
  const holds = host.holds(d.name)
  const since = host.heldSince(d.name)
  const noticeTimer = useRef(0)
  const agent = isAgent(d)
  const replay = !!d.replay || host.replay
  const act = useMemo(() => activity(calls), [calls])
  // your own device is yours while you are on it: leaving it lets it go (an agent's waits for Give back)
  useEffect(
    () => () => {
      const row = host.device(d.name)
      if (row && !isAgent(row) && host.holds(d.name)) host.release(d.name)
    },
    [host, d.name],
  )

  const say1 = (s: string) => {
    setNotice(s)
    clearTimeout(noticeTimer.current)
    noticeTimer.current = window.setTimeout(() => setNotice(null), 3600)
  }

  // the first touch takes control. On an agent's device it does only that: nothing reaches the screen, so a stray click
  // never disturbs the agent's work; nor on a phone that runs a test, whose screen shows only then. Elsewhere the touch
  // goes through at once.
  const takeControl = useCallback(async (): Promise<boolean> => {
    if (d.replay || host.replay) {
      say1('This is a recording: it plays back, and can’t be driven.')
      return false
    }
    const r = await host.claim(d.name)
    if (r.ok) return !isAgent(d) && !d.test
    if (r.why === 'replay') say1('This is a recording: it plays back, and can’t be driven.')
    else if (r.why === 'in-use') say1('Someone else has this device right now. You can watch.')
    else if (r.why === 'scope') say1('This link doesn’t reach this device.')
    else say1('The controls are unavailable right now.')
    return false
  }, [host, d])

  const control = async (body: Parameters<Host['input']>[1]) => {
    if (!host.holds(d.name) && !(await takeControlFor(body))) return
    host.input(d.name, body)
  }
  // a button (rotate) works on a device you are not holding yet: it takes control, as a touch would
  const takeControlFor = async (_: Parameters<Host['input']>[1]) => {
    if (d.replay || host.replay) {
      say1('This is a recording: it plays back, and can’t be driven.')
      return false
    }
    const r = await host.claim(d.name)
    if (!r.ok) say1(r.why === 'in-use' ? 'Someone else has this device right now. You can watch.' : 'The controls are unavailable right now.')
    return r.ok
  }

  // how to use the phone, said once, under the session; on an agent's device, what holding it means
  const undo = holds && agent && !!since && performance.now() - since < UNDO_MS
  const [note, setNote] = useState(() => drafts.get(d.name) || '')
  const writeNote = (s: string) => {
    const one = s.replace(/[\r\n]+/g, ' ')
    setNote(one)
    drafts.set(d.name, one)
  }
  useEffect(() => {
    if (holds) return
    setNote('')
    drafts.delete(d.name)       // control that lapsed takes its draft along: no later give-back sends words you cannot see
  }, [holds, d.name])
  const footer = holds && agent ? (
    <div className="rounded-[10px] border border-blue/30 bg-blue/[0.07] px-3 py-2.5">
      <div className="flex min-h-[38px] items-start justify-between gap-3">
        <div className="min-w-0">
          <div className="text-ui font-medium text-fg">{controlWord(d)}</div>
          <div className="text-ui text-fg-2">
            {d.needs ? (
              <>
                The agent asked: <span className="text-fg">{d.needs.why}</span>
              </>
            ) : typeof d.driven === 'string' ? (
              'The agent waits until you give it back.'
            ) : (
              /* the agent only waits once the host says who drives (S3: driven is "you" | "agent" | "other"); until then, say what is true */
              'Your touches reach the app. The agent can still act.'
            )}
          </div>
        </div>
        <AnimatePresence initial={false}>
          {undo ? (
            <motion.div initial={{ opacity: 0 }} animate={{ opacity: 1 }} exit={{ opacity: 0, transition: { duration: 0.2 } }}>
              <Button variant="primary" size="sm" onClick={() => onGiveBack(d.name)}>
                Undo
              </Button>
            </motion.div>
          ) : null}
        </AnimatePresence>
      </div>
      {/* what you did, for the agent: its ask answers with it. One line; the agent reads it as facts, never as orders */}
      <form
        className="mt-2.5 flex items-center gap-2"
        onSubmit={(e) => {
          e.preventDefault()
          onGiveBack(d.name)
        }}
      >
        <input
          value={note}
          onChange={(e) => writeNote(e.target.value)}
          maxLength={500}
          placeholder="Note for the agent"
          aria-label="A note for the agent"
          className="min-w-0 flex-1 rounded-[7px] border border-line bg-black/30 px-2 py-[5px] text-ui text-fg outline-none placeholder:text-fg-3 focus:border-blue/50"
        />
        <Button variant="primary" size="sm" type="submit">
          Give back <kbd className="font-sans text-meta opacity-70">⌘↩</kbd>
        </Button>
      </form>
    </div>
  ) : d.needs ? (
    <div className="rounded-[10px] border border-orange/30 bg-orange/[0.07] px-3 py-2.5">
      <div className="text-ui font-medium text-orange">Needs you</div>
      <div className="mt-0.5 text-ui text-fg">{d.needs.why}</div>
      <div className="mt-1.5 text-ui text-fg-2">Click the phone to take control.</div>
    </div>
  ) : (
    <p className="px-2 text-ui text-fg-3">
      {replay
        ? 'A recording: it plays back, and can’t be driven.'
        : agent
          ? 'The agent is using this phone. Click it to take over.'
          : 'Click to tap, drag to swipe, type to enter text.'}
    </p>
  )

  return (
    <div className="pointer-events-none absolute inset-0" style={{ paddingTop: TOP }}>
      <div className="flex h-full items-start justify-center" style={{ paddingTop: 8 }}>
        <div className="pointer-events-auto flex items-start" style={{ gap }}>
          <div className="flex flex-col items-center">
            <Phone
              width={size.w}
              layoutId={'phone:' + d.name}
              host={host}
              device={d.name}
              drive
              ring={holds && agent ? 'blue' : d.needs ? 'orange' : null}
              onFirstTouch={takeControl}
              wheelTakes={!agent && !replay}
              inputLabel={replay ? 'Recorded device screen: it plays back and can’t be driven' : agent && !holds ? 'The agent’s device screen: click to take over' : undefined}
              onInputRefused={() => say1('That touch didn’t reach the device.')}
              style={{ boxShadow: undefined }}
              className="shadow-[0_30px_80px_rgba(0,0,0,0.55)]"
            >
              {d.test && !holds ? (
                <div className="pointer-events-none absolute inset-0 grid place-items-center bg-[#050505] px-6 text-center text-ui text-fg-2">
                  This phone runs a test, so its screen is not shown. Click to see it and use it.
                </div>
              ) : null}
              {act.background ? (
                <div className="pointer-events-none absolute inset-0 grid place-items-center bg-black/55">
                  <span className="rounded-full bg-[#141414]/90 px-3 py-1.5 text-ui text-fg-2">The app is in the background</span>
                </div>
              ) : null}
              {/* a note about a touch shows where the finger was, over the screen: it takes no room and is never cut off */}
              <AnimatePresence>
                {notice ? (
                  <motion.div
                    key="notice"
                    initial={{ opacity: 0, y: 6 }}
                    animate={{ opacity: 1, y: 0, transition: { duration: 0.18, ease: [0.23, 1, 0.32, 1] } }}
                    exit={{ opacity: 0, transition: { duration: 0.12 } }}
                    className="pointer-events-none absolute inset-x-0 bottom-[6%] flex justify-center px-[8%]"
                  >
                    <span role="status" className="rounded-[14px] bg-[#141414]/92 px-3 py-1.5 text-center text-ui text-fg shadow-[0_8px_24px_rgba(0,0,0,0.4)]">
                      {notice}
                    </span>
                  </motion.div>
                ) : null}
              </AnimatePresence>
            </Phone>
            <motion.div
              className="mt-4 flex h-8 items-center gap-1"
              initial={{ opacity: 0 }}
              animate={{ opacity: 1, transition: { delay: reduce ? 0 : 0.18, duration: 0.2 } }}
              exit={{ opacity: 0, transition: { duration: 0.08 } }}
            >
              {!replay ? (
                <Button variant="ghost" size="sm" onClick={() => control({ kind: 'rotate', to: 'landscape-left' })}>
                  <Rotate /> Rotate
                </Button>
              ) : null}
              <DeviceMenu host={host} d={d} grantOnly={grantOnly} replay={replay} onStopped={onClose} />
            </motion.div>
          </div>
          <motion.div
            className="flex flex-col"
            style={{ width: railW, height: size.h }}
            initial={reduce ? { opacity: 0 } : { opacity: 0, x: 10 }}
            animate={{ opacity: 1, x: 0, transition: { delay: reduce ? 0 : 0.12, duration: 0.26, ease: [0.23, 1, 0.32, 1] } }}
            exit={{ opacity: 0, transition: { duration: 0.08 } }}
          >
            <Session device={d} calls={calls} footer={footer} />
          </motion.div>
        </div>
      </div>
    </div>
  )
}

function DeviceMenu({ host, d, grantOnly, replay, onStopped }: { host: Host; d: DeviceRow; grantOnly: boolean; replay: boolean; onStopped: () => void }) {
  // stopping ends the app and its device, and on an agent's device the agent's work: the first choice asks, the second does
  const [arm, setArm] = useState(false)
  const copyLink = async () => {
    const url = `${location.origin}${location.pathname}#d=${encodeURIComponent(d.name)}`
    await navigator.clipboard.writeText(url).catch(() => {})
    notify('Link copied. It opens this device for anyone signed in to this host.')
  }
  const share = async () => {
    const link = await host.share(d.name)
    if (!link) return notify('Sharing isn’t available here.')
    await navigator.clipboard.writeText(link).catch(() => {})
    notify('Link copied. It reaches this device only, for an hour.')
  }
  const stop = async () => {
    if (await host.stop(d.name)) onStopped()
    else notify('This device can’t be stopped from here.')
  }
  return (
    <Menu onOpenChange={(o) => !o && setArm(false)}>
      <Tip text="More">
        <MenuTrigger asChild>
          <button aria-label="More" className="press grid size-8 place-items-center rounded-[9px] text-fg-2 outline-none hover:bg-white/[0.07] hover:text-fg">
            <More />
          </button>
        </MenuTrigger>
      </Tip>
      <MenuContent align="start">
        <MenuLabel>
          {appName(d)} · {d.type || 'iPhone'}
        </MenuLabel>
        <MenuItem onSelect={copyLink}>
          <LinkIcon /> Copy link
        </MenuItem>
        {!grantOnly && !replay ? (
          <MenuItem onSelect={share}>
            <Copy /> Share access for an hour
          </MenuItem>
        ) : null}
        {!grantOnly && !replay ? (
          <>
            <MenuSeparator />
            <MenuItem
              danger
              onSelect={(e) => {
                if (!arm) {
                  e.preventDefault()
                  setArm(true)
                } else stop()
              }}
            >
              <Stop /> {arm ? (isAgent(d) ? 'Stop it? The agent loses this device' : `Stop ${appName(d)}? Click again`) : 'Stop device'}
            </MenuItem>
          </>
        ) : null}
      </MenuContent>
    </Menu>
  )
}

/** start an installed app on a new device: a short filterable list (a host can have dozens of apps) */
const RECENT = 'frostline.recent-apps'

function NewDevice({ host, hero = false }: { host: Host; hero?: boolean }) {
  const apps = host.apps
  const [open, setOpen] = useState(false)
  const [q, setQ] = useState('')
  const [at, setAt] = useState(0)
  // the apps you started last come first (kept in this browser), then every installed app
  const [recent, setRecent] = useState<string[]>(() => {
    try {
      return JSON.parse(localStorage.getItem(RECENT) || '[]')
    } catch {
      return []
    }
  })
  const shown = useMemo(() => {
    const t = q.trim().toLowerCase()
    const all = (apps || []).filter((a) => !t || a.name.toLowerCase().includes(t) || a.up.toLowerCase().includes(t))
    if (t) return all.map((a) => ({ a, group: '' }))
    const first = recent.map((up) => all.find((a) => a.up === up)).filter((a): a is { up: string; name: string } => !!a)
    if (!first.length) return all.map((a) => ({ a, group: '' }))
    return [...first.map((a) => ({ a, group: 'Recent' })), ...all.map((a) => ({ a, group: 'All apps' }))]
  }, [apps, q, recent])
  useEffect(() => setAt(0), [q])
  // two installs with one display name are told apart by the name they start with
  const twins = useMemo(() => {
    const seen = new Map<string, number>()
    for (const a of apps || []) seen.set(a.name, (seen.get(a.name) || 0) + 1)
    return new Set([...seen].filter(([, n]) => n > 1).map(([k]) => k))
  }, [apps])
  if (!apps || !apps.length) return null
  const start = async (a: { up: string; name: string }) => {
    setOpen(false)
    setQ('')
    const next = [a.up, ...recent.filter((x) => x !== a.up)].slice(0, 4)
    setRecent(next)
    try {
      localStorage.setItem(RECENT, JSON.stringify(next))
    } catch {
      /* private mode: no recents */
    }
    const base = a.name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 40) || 'device'
    const taken = new Set([...host.devices.map((d) => d.name), ...host.starting.map((x) => x.name)])
    let name = base
    for (let i = 2; taken.has(name); i++) name = `${base}-${i}`
    const r = await host.startDevice(a, name)
    if (!r.ok) notify(`${a.name} couldn’t start: ${r.why}`)
  }
  const onKey = (e: React.KeyboardEvent) => {
    if (e.key === 'ArrowDown') {
      e.preventDefault()
      setAt((i) => Math.min(shown.length - 1, i + 1))
    } else if (e.key === 'ArrowUp') {
      e.preventDefault()
      setAt((i) => Math.max(0, i - 1))
    } else if (e.key === 'Enter' && shown[at]) {
      e.preventDefault()
      start(shown[at].a)
    }
  }
  return (
    <Popover.Root open={open} onOpenChange={setOpen}>
      <Popover.Trigger asChild>
        {hero ? (
          <Button variant="primary" size="md">
            <Plus /> Start an app
          </Button>
        ) : (
          <Button variant="ghost" size="md">
            <Plus /> New device
          </Button>
        )}
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Content align={hero ? 'center' : 'end'} sideOffset={6} className="menu z-50 w-[300px] overflow-hidden rounded-[12px] border border-line bg-[#161616] shadow-[0_16px_40px_rgba(0,0,0,0.55)]">
          <input
            autoFocus
            value={q}
            onChange={(e) => setQ(e.target.value)}
            onKeyDown={onKey}
            placeholder="Start an app…"
            aria-label="Find an app to start"
            className="h-10 w-full border-b border-line bg-transparent px-3 text-ui text-fg outline-none placeholder:text-fg-3"
          />
          <div role="listbox" aria-label="Installed apps" className="max-h-[320px] overflow-y-auto p-1">
            {shown.length ? (
              shown.map(({ a, group }, i) => (
                <div key={group + a.up}>
                  {group && group !== shown[i - 1]?.group ? <div className="px-2 pt-2 pb-1 text-meta text-fg-3">{group}</div> : null}
                  <button
                    role="option"
                    aria-selected={i === at}
                    ref={i === at ? (el) => el?.scrollIntoView({ block: 'nearest' }) : undefined}
                    onPointerMove={() => setAt(i)}
                    onClick={() => start(a)}
                    className={cx('flex h-8 w-full items-center justify-between gap-3 rounded-[8px] px-2 text-left text-ui outline-none', i === at ? 'bg-white/[0.07] text-fg' : 'text-fg-2')}
                  >
                    <span className="truncate">{a.name}</span>
                    {a.up.toLowerCase() !== a.name.toLowerCase() || twins.has(a.name) ? <span className="truncate text-meta text-fg-3">{a.up}</span> : null}
                  </button>
                </div>
              ))
            ) : (
              <div className="px-2 py-2 text-ui text-fg-3">No installed app matches.</div>
            )}
          </div>
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  )
}

// ---- empty, first run, and no link ----------------------------------------------------------------------------------

function Centered({ children }: { children: ReactNode }) {
  return <div className="absolute inset-0 grid place-items-center px-6">{children}</div>
}

function NothingRunning({ host }: { host: Host }) {
  return (
    <Centered>
      <motion.div
        className="flex max-w-[400px] flex-col items-center text-center"
        initial={{ opacity: 0, y: 8 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.4, ease: [0.23, 1, 0.32, 1] }}
      >
        <Penguin scale={5} />
        <h1 className="mt-7 text-head font-semibold text-fg">Nothing is running</h1>
        <p className="mt-2 text-body text-fg-2">Start one of your apps on an iPhone, or ask your agent to. Devices show up here as they start.</p>
        <div className="mt-6">
          <NewDevice host={host} hero />
        </div>
      </motion.div>
    </Centered>
  )
}

function FirstRun() {
  const line = 'Install this: https://raw.githubusercontent.com/crowd-volt/frostline/main/SKILL.md'
  const [copied, setCopied] = useState(false)
  return (
    <Centered>
      <motion.div
        className="flex max-w-[440px] flex-col items-center text-center"
        initial={{ opacity: 0, y: 8 }}
        animate={{ opacity: 1, y: 0 }}
        transition={{ duration: 0.4, ease: [0.23, 1, 0.32, 1] }}
      >
        <Penguin scale={6} />
        <h1 className="mt-7 text-head font-semibold text-fg">Connect your agent</h1>
        <p className="mt-2 text-body text-fg-2">Paste this into Claude Code or Codex. It installs Frostline and gives your agent an iPhone that runs your app.</p>
        <div className="mt-6 flex w-full items-center gap-2 rounded-[10px] border border-line bg-raised p-1.5 pl-3">
          <code className="min-w-0 flex-1 truncate text-left font-mono text-ui text-fg">{line}</code>
          <Button
            variant="primary"
            size="sm"
            onClick={async () => {
              await navigator.clipboard.writeText(line).catch(() => {})
              setCopied(true)
              setTimeout(() => setCopied(false), 1600)
            }}
          >
            {copied ? 'Copied' : 'Copy'}
          </Button>
        </div>
        <p className="mt-4 text-ui text-fg-3">
          Already on the box? Run <code className="font-mono text-fg-2">frostline mcp install</code>
        </p>
      </motion.div>
    </Centered>
  )
}

function NeedsLink() {
  return (
    <Centered>
      <div className="max-w-[420px] text-center">
        <h1 className="text-body font-semibold text-fg">This page needs its link</h1>
        <p className="mt-2 text-ui text-fg-2">
          Open the address the host printed when it started. It ends in <code className="font-mono text-fg">#t=…</code>, which signs this tab in.
        </p>
      </div>
    </Centered>
  )
}

function NotYours() {
  return (
    <Centered>
      <div className="max-w-[420px] text-center">
        <h1 className="text-body font-semibold text-fg">This server is not yours</h1>
        <p className="mt-2 text-ui text-fg-2">
          Whatever answers on this address could not show it holds your link’s token, so the page sent it nothing. Your own
          server may have stopped and another account taken its port. Run <code className="font-mono text-fg">frostline view</code> again
          and open the link it prints.
        </p>
      </div>
    </Centered>
  )
}

function Offline() {
  return (
    <Centered>
      <div className="max-w-[420px] text-center">
        <h1 className="text-body font-semibold text-fg">Can’t reach the host</h1>
        <p className="mt-2 text-ui text-fg-2">This page keeps trying. Your devices are still running.</p>
      </div>
    </Centered>
  )
}
