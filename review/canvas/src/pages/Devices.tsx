// Devices: one phone, and one line under it (One); or all of them, when there are several (All). The phone you open grows out of
// its place among the others and goes back to it.
import { AnimatePresence, LayoutGroup, motion, useReducedMotion } from 'motion/react'
import type { ReactNode } from 'react'
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { One } from '../components/One'
import { Phone } from '../components/Phone'
import { StartApp } from '../components/StartApp'
import { notify } from '../components/Toast'
import { cx } from '../components/ui/primitives'
import { activity } from '../lib/activity'
import type { DeviceRow } from '../lib/contract'
import { appName, isAgent, testWords } from '../lib/contract'
import { copyText } from '../lib/copy'
import { useHashDevice, useHost, useNow, useViewport, useWatch, type Viewport } from '../lib/hooks'
import type { Host } from '../lib/host'
import { ASPECT, BODY, CAPTION, GAP_X, GAP_Y, grid, HAND_GAP_X, HAND_MIN_W, inHand, MIN_W, shape } from '../lib/layout'
import { handedOver } from '../lib/opening'
import { standing } from '../lib/standing'

const HOUSE = [0.22, 1, 0.36, 1] as const

function order(devices: DeviceRow[]): DeviceRow[] {
  // stable: agents first (they are what you watch), then the rest; each by the app's name, as the captions read
  return [...devices].sort(
    (a, b) => Number(isAgent(b)) - Number(isAgent(a)) || appName(a).localeCompare(appName(b), undefined, { sensitivity: 'base' }) || a.name.localeCompare(b.name),
  )
}

export function DevicesPage({ host }: { host: Host }) {
  useHost(host)
  const vp = useViewport()
  const [linked, all, go] = useHashDevice()
  const devices = useMemo(() => order(host.devices), [host.devices])
  const grant = host.scope === 'grant'
  const answered = host.status === 'ok'

  useEffect(() => {
    host.start()
  }, [host])

  // which phone: the link's; a grant's own; the only one there is. Before the host has answered, the one the opening stands on
  let open: string | null = linked
  if (grant && host.grantDevice) open = host.grantDevice
  else if (!open && !all) {
    if (!answered) open = host.guess()
    else if (devices.length + host.starting.length === 1) open = devices[0]?.name ?? host.starting[0].name
  }
  // and the address says so from then on: a second phone that starts does not take the first one away
  useEffect(() => {
    if (answered && open && open !== linked) go(open, { replace: true })
  }, [answered, open, linked, go])

  const giveBack = useCallback(
    async (name: string, note?: string) => {
      const r = await host.release(name, note?.trim() || undefined)
      if (r && !r.ok) notify(r.message || 'The phone could not be given back.')
    },
    [host],
  )
  // ⌘↩ gives an agent its phone back, wherever you are; Esc leaves a phone for the others, once nothing on it is open
  useEffect(() => {
    const on = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') {
        const held = host.held().find((n) => {
          const d = host.device(n)
          return d && isAgent(d)
        })
        if (!held) return
        e.preventDefault()
        giveBack(held)
      } else if (e.key === 'Escape' && open && !grant && !e.defaultPrevented && devices.some((d) => d.name !== open)) {
        if ((e.target as HTMLElement | null)?.closest('[role="menu"],[role="dialog"],[role="listbox"]')) return
        go(null)
      }
    }
    addEventListener('keydown', on)
    return () => removeEventListener('keydown', on)
  }, [host, open, grant, giveBack, go, devices])

  // the tab says whose phone it shows, and that an agent waits, also from the background
  const needs = devices.filter((d) => d.needs).length
  const d = open ? host.device(open) : undefined
  const title = (needs ? `(${needs}) ` : '') + (d ? appName(d) : 'Frostline')
  useEffect(() => {
    document.title = title
  }, [title])

  let body: ReactNode
  if (host.status === 'token') body = <Words title="This link has ended" run="frostline view" says="Get a new one where your phones run." />
  else if (host.status === 'foreign') body = <Words title="This isn’t your page" run="frostline view" says="Something else answers here now, and it was sent nothing. Get a new link where your phones run." />
  else if (answered && !devices.length && !host.starting.length && !open)
    // a host with apps installed has had an agent on it: start one. A bare host: connect an agent
    body = host.apps === null && !grant && !host.replay ? null : host.apps?.length ? <Nothing host={host} onStarted={go} /> : <FirstRun />
  else
    body = (
      <LayoutGroup>
        {answered && !grant ? <All host={host} devices={devices} vp={vp} open={open} onOpen={go} /> : null}
        <AnimatePresence>
          {open !== null ? (
            <One key={open} host={host} name={open} vp={vp} grant={grant} others={devices.filter((x) => x.name !== open)} onOpen={go} onGiveBack={giveBack} />
          ) : null}
        </AnimatePresence>
      </LayoutGroup>
    )

  // the opening's phone goes as this page's stands on its place, in the same frame
  const drawn = !!body
  useLayoutEffect(() => {
    if (drawn) handedOver()
  }, [drawn])
  return <main className="relative h-full">{body}</main>
}

// ---- all of them ----------------------------------------------------------------------------------------------------

function All({ host, devices, vp, open, onOpen }: { host: Host; devices: DeviceRow[]; vp: Viewport; open: string | null; onOpen: (n: string) => void }) {
  const reduce = useReducedMotion()
  const hand = inHand(vp.w, vp.h)
  const small = Math.min(vp.w, vp.h) < 500
  const padX = small ? 16 : vp.w < 1100 ? 32 : 48
  const gapX = small ? HAND_GAP_X : GAP_X + 8
  const top0 = 28 + vp.safe.t
  const W = vp.w - padX * 2 - vp.safe.l - vp.safe.r
  const H = vp.h - top0 - vp.safe.b - 84
  const starting = host.starting.filter((s) => !devices.some((d) => d.name === s.name))
  // an iPhone on its side shows its row of phones whole, as near as it can
  const maxW = small && vp.w > vp.h ? Math.max(HAND_MIN_W, Math.floor((H - CAPTION) / ASPECT)) : undefined
  const g = grid(devices.length + starting.length, W, H, ASPECT, small ? HAND_MIN_W : MIN_W, gapX, maxW)
  const rowH = Math.round(g.w * ASPECT) + CAPTION
  const blockH = g.rows * rowH + (g.rows - 1) * GAP_Y
  const top = g.scrolls || hand ? 0 : Math.max(0, Math.round((H - blockH) / 2))
  const now = useNow(15000)
  // two phones of one app are told apart by their own names
  const twins = useMemo(() => {
    const n = new Map<string, number>()
    for (const d of devices) n.set(appName(d), (n.get(appName(d)) || 0) + 1)
    return n
  }, [devices])
  return (
    <motion.div
      layoutScroll
      className="absolute inset-0 overflow-y-auto"
      style={{ paddingTop: top0 }}
      initial={false}
      animate={{ opacity: open ? 0 : 1 }}
      transition={{ duration: open ? 0.12 : reduce ? 0.15 : 0.24, ease: HOUSE, delay: open ? 0 : 0.06 }}
      aria-hidden={open ? true : undefined}
      inert={open ? true : undefined}
    >
      <h1 className="sr-only">Devices</h1>
      <div
        className="mx-auto grid justify-center"
        style={{ paddingTop: top, paddingBottom: 96 + vp.safe.b, gridTemplateColumns: `repeat(${g.cols}, ${g.w}px)`, columnGap: gapX, rowGap: GAP_Y, width: W + padX * 2, paddingInline: padX }}
      >
        <AnimatePresence initial={false}>
          {devices.map((d) => (
            <Tile key={d.name} host={host} d={d} w={g.w} body={small ? 0 : Math.round(g.w * BODY)} hidden={!!open} isOpen={open === d.name} twin={(twins.get(appName(d)) || 0) > 1} now={now} onOpen={() => onOpen(d.name)} />
          ))}
        </AnimatePresence>
      </div>
      {!open && host.apps?.length ? (
        <div className="fixed inset-x-0 flex justify-center" style={{ bottom: 20 + vp.safe.b }}>
          <StartApp host={host} onStarted={onOpen} />
        </div>
      ) : null}
    </motion.div>
  )
}

function Tile({ host, d, w, body, hidden, isOpen, twin, now, onOpen }: { host: Host; d: DeviceRow; w: number; body: number; hidden: boolean; isOpen: boolean; twin: boolean; now: number; onOpen: () => void }) {
  useWatch(host, hidden ? null : d.name, ['frames', 'calls'])
  const calls = host.calls(d.name)
  const act = useMemo(() => activity(calls), [calls])
  const s = standing({
    link: d.name, device: d, was: null, answered: true, lost: host.lostAt === null ? null : performance.now() - host.lostAt, waiting: null, starting: null, behind: 0,
    stopping: host.stopping.has(d.name), holds: host.holds(d.name), screen: host.screen(d.name), activity: act, grant: false, others: 0, now,
  })
  const h = shape(w, host.stands(d.name)).height
  const reduce = useReducedMotion()
  return (
    <motion.div
      layout={reduce ? false : 'position'}
      className="flex flex-col"
      style={{ width: w }}
      initial={{ opacity: 0 }}
      animate={{ opacity: host.stopping.has(d.name) ? 0.45 : 1 }}
      exit={{ opacity: 0, transition: { duration: 0.18 } }}
      transition={{ duration: 0.25, ease: HOUSE, layout: { type: 'spring', bounce: 0, duration: 0.4 } }}
    >
      <button className="tile group relative block text-left outline-none" style={{ width: w, height: h, borderRadius: shape(w, null).radius }} onClick={onOpen} aria-label={`Open ${appName(d)}${s.says ? ', ' + s.says : ''}`}>
        {isOpen ? null : (
          <Phone width={w} body={body} plain layoutId={'phone:' + d.name} host={host} device={d.name} instead={testWords(d, host.isLive(d.name), host.holds(d.name), true)} />
        )}
      </button>
      <div className="px-0.5" style={{ marginTop: body + 10, height: CAPTION - 10 }}>
        <div className="truncate-fade text-say text-fg">
          {appName(d)}
          {twin ? <span className="text-fg-2"> {d.name}</span> : null}
        </div>
        {s.says ? (
          <div className="flex items-center gap-1.5 text-ui text-fg-2">
            {s.tone === 'quiet' ? null : <i aria-hidden className={cx('size-1.5 shrink-0 rounded-full', s.tone === 'needs' ? 'bg-orange' : s.tone === 'failing' ? 'bg-red' : 'bg-blue')} />}
            <span className="truncate-fade min-w-0">{s.says}</span>
          </div>
        ) : null}
      </div>
    </motion.div>
  )
}

// ---- no phone -------------------------------------------------------------------------------------------------------

function Centered({ children }: { children: ReactNode }) {
  return (
    <motion.div className="absolute inset-0 grid place-items-center px-6 pb-[6vh]" initial={{ opacity: 0 }} animate={{ opacity: 1 }} transition={{ duration: 0.24 }}>
      <div className="flex max-w-[400px] flex-col items-center text-center">{children}</div>
    </motion.div>
  )
}

/** why there is no phone here, and the one thing that mends it */
function Words({ title, says, run }: { title: string; says: string; run?: string }) {
  return (
    <Centered>
      <h1 className="text-head text-fg">{title}</h1>
      <p className="mt-2 text-row text-balance text-fg-2">{says}</p>
      {run ? <Run line={run} /> : null}
    </Centered>
  )
}

/** a command to take away */
function Run({ line }: { line: string }) {
  const [copied, setCopied] = useState(false)
  const timer = useRef(0)
  return (
    <button
      className="press line-surface mt-7 flex h-11 max-w-full items-center gap-4 rounded-full pr-4 pl-5 outline-none"
      onClick={async () => {
        if (!(await copyText(line))) return window.prompt('Copy this line', line)
        setCopied(true)
        clearTimeout(timer.current)
        timer.current = window.setTimeout(() => setCopied(false), 1600)
      }}
    >
      <code className="truncate-fade min-w-0 font-mono text-ui text-fg">{line}</code>
      <span className="shrink-0 text-ui text-fg-2">{copied ? 'Copied' : 'Copy'}</span>
    </button>
  )
}

function Nothing({ host, onStarted }: { host: Host; onStarted: (n: string) => void }) {
  return (
    <Centered>
      <h1 className="text-head text-fg">Nothing is running</h1>
      <div className="mt-6">
        <StartApp host={host} strong onStarted={onStarted} />
      </div>
    </Centered>
  )
}

function FirstRun() {
  return <Words title="Connect your agent" says="Paste this into Claude Code or Codex. It sets Frostline up and gives your agent an iPhone." run="Install this: https://raw.githubusercontent.com/crowd-volt/frostline/main/SKILL.md" />
}
