// The session beside a device: what was done on it, newest at the bottom, each call in plain words. Every row is an
// AI SDK UI tool part (dynamic-tool), rendered by AI Elements' Tool, so a chat with the agent can join this thread later.
import type { DynamicToolUIPart } from 'ai'
import { AnimatePresence, motion } from 'motion/react'
import { Fragment, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { useStickToBottomContext } from 'use-stick-to-bottom'
import type { CallRow, DeviceRow } from '../lib/contract'
import { agentClient, appName, isAgent as isAgentRow } from '../lib/contract'
import type { CallEntry } from '../lib/host'
import { foldLoops } from '../lib/loops'
import { copyText } from '../lib/copy'
import { clock, duration, isInternal, sayEntry, sayError } from '../lib/words'
import { Conversation, ConversationContent, ConversationScrollButton } from './ai/conversation'
import { Tool } from './ai/tool'
import { notify } from './Toast'
import { cx } from './ui/primitives'

export function toPart(c: CallEntry): DynamicToolUIPart {
  const r = c.row.result
  const base = { type: 'dynamic-tool' as const, toolName: c.row.argv?.[0] || 'call', toolCallId: `${c.n}:${c.row.t}`, title: sayEntry(c) }
  if (!r) return { ...base, state: 'input-available', input: { argv: c.row.argv } }
  if (c.held) return { ...base, state: 'output-available', input: { argv: c.row.argv }, output: r }
  if (r.ok === false) return { ...base, state: 'output-error', input: { argv: c.row.argv }, errorText: sayError(c.row) || 'Failed' }
  return { ...base, state: 'output-available', input: { argv: c.row.argv }, output: r }
}

export function driverLine(d: DeviceRow): string | null {
  const client = agentClient(d)
  if (client) return `Agent (${client})`
  if (d.replay?.driver?.kind === 'flow') return `Flow run · ${d.replay.driver.title}`
  if (d.agent) return 'Agent session'
  return null
}

/** the device's name, when it says more than the app's: agents name their devices ("a-review"), and twins differ by it */
export function deviceTag(d: DeviceRow): string | null {
  const slug = appName(d).toLowerCase().replace(/[^a-z0-9]+/g, '-')
  return d.name === slug || d.name.replace(/-\d+$/, '') === slug ? null : d.name
}

// the page's own typing: `type --secret`, the text on stdin, sent in pieces as a person types (an agent's typing has its words)
const isPageTyping = (row: CallRow) =>
  row.argv?.[0] === 'type' && row.argv.includes('--secret') && !row.argv.some((a) => a.startsWith('--into')) && row.result?.ok === true
const TYPING_PAUSE_S = 5
/** the row a piece of typing goes on in: this person's last one, if it is typing too and no older than a pause. An agent's calls
 *  may have come between the two pieces. -1 when there is none */
const sameTyping = (rows: Shown[], c: CallEntry) => {
  const i = rows.findLastIndex((x) => x.c.who || isPageTyping(x.c.row))
  const last = rows[i]?.c
  return last && isPageTyping(last.row) && last.who === c.who && c.row.t - last.row.t < TYPING_PAUSE_S ? i : -1
}
const outcome = (c: CallEntry) => (c.held ? 'held' : !c.row.result ? 'running' : c.row.result.ok === false ? 'failed:' + (sayError(c.row) || '') : 'ok')
// what makes a row the same call in a loop: its words and how it ended (an error's wording may vary between passes)
const sameCall = (x: Shown) => (x.c.row.result ? `${x.title}\0${x.c.held ? 'held' : x.c.row.result.ok === false}` : null)

interface Shown {
  c: CallEntry
  n: number
  key: string
  title: string
}

/** actions: in the hand, where the session comes in a sheet, the device's own buttons stand under its name */
export function Session({ device, calls, footer, actions }: { device: DeviceRow; calls: CallEntry[]; footer?: React.ReactNode; actions?: React.ReactNode }) {
  // the rail reads as what happened: the same call again folds into one row ("Read the screen ×3", failures too), and
  // what a person typed in pieces is one row
  const shown = useMemo(() => {
    const out: Shown[] = []
    for (const c of calls) {
      if (isInternal(c.row)) continue
      const prev = out[out.length - 1]
      const title = sayEntry(c)
      const typing = isPageTyping(c.row) ? sameTyping(out, c) : -1
      if (typing >= 0) {
        out[typing] = { ...out[typing], c }
      } else if (prev && prev.title === title && outcome(prev.c) === outcome(c) && !!c.row.result) {
        out[out.length - 1] = { ...prev, c, n: prev.n + 1 }
      } else out.push({ c, n: 1, key: `${c.n}:${c.row.t}`, title })
    }
    return out
  }, [calls])
  const recording = !!device.replay
  const recorded = device.replay?.recorded ? new Date(device.replay.recorded) : null
  const tag = deviceTag(device)
  const line = recording
    ? [driverLine(device) || 'Recorded run', recorded ? `recorded ${recorded.toLocaleDateString(undefined, { month: 'short', day: 'numeric' })}` : device.type].filter(Boolean).join(' · ')
    : [driverLine(device), device.type || 'iPhone'].filter(Boolean).join(' · ')
  // the footer (a hint, or the card of who has control) lies over the rail's bottom and the rail ends with room for it: the
  // scroller keeps one size, so a card coming or going never reads as you scrolling up (the rail would stop following)
  const foot = useRef<HTMLDivElement>(null)
  const [footH, setFootH] = useState(0)
  const hasFooter = !!footer
  useLayoutEffect(() => {
    const el = foot.current
    if (!el) return setFootH(0)
    const ro = new ResizeObserver(() => setFootH(el.offsetHeight))
    setFootH(el.offsetHeight)
    ro.observe(el)
    return () => ro.disconnect()
  }, [hasFooter])
  return (
    <section className="relative flex h-full min-h-0 w-full flex-col" aria-label="Session">
      <header className="shrink-0 px-2 pb-3">
        <h2 className="text-body font-semibold text-fg">{appName(device)}</h2>
        <p className="mt-0.5 truncate text-ui text-fg-2">
          {line}
          {tag ? <span className="text-fg-3"> · {tag}</span> : null}
        </p>
      </header>
      {actions ?? <div className="mx-2 h-px shrink-0 bg-line" />}
      {shown.length ? (
        <Conversation className="min-h-0">
          {actions ? null : <TopFade />}
          <ConversationContent className="gap-px px-0 pt-2 pb-2">
            <Rows shown={shown} />
            <div aria-hidden className="shrink-0" style={{ height: footH }} />
          </ConversationContent>
          <ConversationScrollButton style={{ bottom: footH + 12 }} />
        </Conversation>
      ) : (
        <div className="flex-1 px-2 py-4 text-ui text-fg-3">
          {recording
            ? 'Nothing was done on this device in the recording.'
            : isAgentRow(device)
              ? 'The agent hasn’t acted on this device yet.'
              : 'Calls made on this device, and what you type, show here.'}
        </div>
      )}
      {footer ? (
        <div
          ref={foot}
          className={cx('absolute inset-x-0 bottom-0 pt-3 before:pointer-events-none before:absolute before:inset-x-0 before:-top-5 before:h-5 before:bg-linear-to-t before:to-transparent', actions ? 'bg-raised before:from-raised' : 'bg-bg before:from-bg')}
        >
          {footer}
        </div>
      ) : null}
    </section>
  )
}

function Rows({ shown }: { shown: Shown[] }) {
  // a row you open stays where it is: the rail stops following the newest call until you go back down
  const { stopScroll } = useStickToBottomContext()
  // an agent retrying a plan: the same calls over and over read once, as their latest pass with ×N (foldLoops)
  const items = useMemo(() => foldLoops(shown, sameCall), [shown])
  const newest = shown[shown.length - 1]
  return (
    <>
      {items.map((it) =>
        it.kind === 'one' ? (
          <Row key={it.row.key} x={it.row} emphasis={it.row === newest} onOpen={stopScroll} />
        ) : (
          <Loop key={it.passes[0][0].key} passes={it.passes} newest={newest} onOpen={stopScroll} />
        ),
      )}
    </>
  )
}

function Row({ x, emphasis, onOpen }: { x: Shown; emphasis: boolean; onOpen: () => void }) {
  const ms = x.c.row.result?.ms
  return (
    <Tool
      part={toPart(x.c)}
      title={x.title}
      emphasis={emphasis}
      onOpen={onOpen}
      tone={x.c.held ? 'held' : x.c.who ? 'person' : undefined}
      sub={x.c.held ? 'Held: a person has the controls' : x.c.note ? `“${x.c.note}”` : undefined}
      meta={x.n > 1 ? `×${x.n}` : typeof ms === 'number' && ms >= 1000 ? duration(ms) : undefined}
    >
      <CallDetail row={x.c.row} />
    </Tool>
  )
}

/** a loop: one line that says so (×N), then its latest pass; opened, every pass in order, each named */
function Loop({ passes, newest, onOpen }: { passes: Shown[][]; newest: Shown; onOpen: () => void }) {
  const [all, setAll] = useState(false)
  const body = passes[passes.length - 1]
  const rows = (pass: Shown[]) => pass.map((x) => <Row key={x.key} x={x} emphasis={x === newest} onOpen={onOpen} />)
  return (
    <div className="flex flex-col gap-px">
      <button
        className="flex w-full items-start gap-2.5 rounded-[8px] px-2 py-[7px] text-left outline-none hover:bg-white/[0.04] focus-visible:bg-white/[0.05]"
        aria-expanded={all}
        aria-label={`The same ${body.length} calls, ${passes.length} times. ${all ? 'Show the latest only' : 'Show every pass'}`}
        onClick={() => {
          if (!all) onOpen()
          setAll(!all)
        }}
      >
        <LoopGlyph />
        <span className="min-w-0 flex-1 truncate text-ui text-fg-2">The same {body.length} calls</span>
        <span className="tnum flex shrink-0 items-center gap-1 pt-px text-meta text-fg-3">
          ×{passes.length}
          <svg width="10" height="10" viewBox="0 0 10 10" aria-hidden className={`transition-transform duration-200 ease-out ${all ? 'rotate-180' : ''}`}>
            <path d="M2.5 4l2.5 2.5L7.5 4" fill="none" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
        </span>
      </button>
      <div className="ml-[13px] flex flex-col gap-px border-l border-line pl-[3px]">
        <AnimatePresence initial={false}>
          {all ? (
            <motion.div
              key="earlier"
              className="flex flex-col gap-px overflow-hidden"
              initial={{ height: 0, opacity: 0 }}
              animate={{ height: 'auto', opacity: 1 }}
              exit={{ height: 0, opacity: 0 }}
              transition={{ duration: 0.22, ease: [0.23, 1, 0.32, 1] }}
            >
              {passes.slice(0, -1).map((pass, j) => (
                <Fragment key={pass[0].key}>
                  <PassLabel>Pass {j + 1}</PassLabel>
                  {rows(pass)}
                </Fragment>
              ))}
              <PassLabel>Pass {passes.length}, the latest</PassLabel>
            </motion.div>
          ) : null}
        </AnimatePresence>
        {rows(body)}
      </div>
    </div>
  )
}

const PassLabel = ({ children }: { children: React.ReactNode }) => <div className="px-2 pt-2 pb-0.5 text-meta text-fg-3">{children}</div>

function LoopGlyph() {
  return (
    <span className="mt-[3px] grid size-3 shrink-0 place-items-center text-fg-3" aria-hidden>
      <svg width="12" height="12" viewBox="0 0 12 12">
        <path d="M2.2 6.6A3.8 3.8 0 0 0 9.4 8M9.8 5.4A3.8 3.8 0 0 0 2.6 4" fill="none" stroke="currentColor" strokeWidth="1.2" strokeLinecap="round" />
        <path d="M2.4 1.8v2.4h2.4M9.6 10.2V7.8H7.2" fill="none" stroke="currentColor" strokeWidth="1.2" strokeLinecap="round" strokeLinejoin="round" />
      </svg>
    </span>
  )
}

/** the edge fades only once rows have scrolled under it, so the first row never reads as cut */
function TopFade() {
  const { scrollRef } = useStickToBottomContext()
  const [on, setOn] = useState(false)
  useEffect(() => {
    const el = scrollRef.current
    if (!el) return
    const f = () => setOn(el.scrollTop > 2)
    f()
    el.addEventListener('scroll', f, { passive: true })
    return () => el.removeEventListener('scroll', f)
  }, [scrollRef])
  return <div className={`pointer-events-none absolute inset-x-0 top-0 z-10 h-5 bg-linear-to-b from-bg to-transparent transition-opacity duration-150 ${on ? 'opacity-100' : 'opacity-0'}`} />
}

// what the developer who opens a row wants: the exact call, when, and what came back, as words rather than a dump
const NOISE = new Set(['ok', 'ms', 'cmd', 'schema', 'plan', 'hint', 'next', 'message', 'why', 'error'])
function CallDetail({ row }: { row: CallRow }) {
  const r = row.result
  const fields: [string, string][] = []
  if (r) {
    if (r.ok === false && typeof r.error === 'string') fields.push(['error', r.error])
    for (const [k, v] of Object.entries(r)) {
      if (NOISE.has(k) || k.startsWith('_') || v === null || v === undefined || v === '') continue
      if (typeof v === 'string') fields.push([k, v.length > 60 ? v.slice(0, 59) + '…' : v])
      else if (typeof v === 'number' || typeof v === 'boolean') fields.push([k, String(v)])
      else if (Array.isArray(v)) fields.push([k, `${v.length} ${v.length === 1 ? 'item' : 'items'}`])
      if (fields.length >= 6) break
    }
  }
  const argv = (row.argv || []).filter((a) => a !== '--').map((a) => (/[\s"']/.test(a) ? JSON.stringify(a) : a))
  return (
    <div className="mt-1 flex flex-col gap-2">
      <div className="text-meta text-fg-3">
        {clock(row.t)}
        {typeof r?.ms === 'number' ? ` · took ${duration(r.ms)}` : ''}
      </div>
      <code className="block rounded-[6px] border border-line bg-well px-2 py-1.5 font-mono text-meta break-words text-fg-2">{argv.join(' ')}</code>
      {fields.length ? (
        <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-0.5 text-meta">
          {fields.map(([k, v]) => (
            <div key={k} className="contents">
              <dt className="text-fg-3">{k.replace(/_/g, ' ')}</dt>
              <dd className="min-w-0 truncate text-fg-2">{v}</dd>
            </div>
          ))}
        </dl>
      ) : null}
      {r ? (
        <button
          className="press self-start text-meta text-fg-3 outline-none hover:text-fg-2"
          onClick={async () => {
            const ok = await copyText(JSON.stringify({ argv: row.argv, result: r }, null, 2))
            notify(ok ? 'The call and its result are copied as JSON.' : 'This browser did not let the page copy it.')
          }}
        >
          Copy as JSON
        </button>
      ) : null}
    </div>
  )
}
