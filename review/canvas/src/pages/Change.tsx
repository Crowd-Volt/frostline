// Change: what a run changed against its base, in flow order. The headline is the sentence; the strip proves it; any
// state opens large (before | after) and can come alive on a device in place.
import { AnimatePresence, LayoutGroup, motion, useReducedMotion } from 'motion/react'
import type { ReactNode } from 'react'
import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Island, type IslandMessage } from '../components/Island'
import { Penguin } from '../components/Penguin'
import { Phone } from '../components/Phone'
import { RADIUS } from '../lib/layout'
import { ArrowLeft, ChevronLeft, ChevronRight, External } from '../components/ui/icons'
import { Button, cx, Tip } from '../components/ui/primitives'
import type { Change, ChangeState, StateClass } from '../lib/change'
import { headline, loadChange, sayStep, subline, textPairs } from '../lib/change'
import { Host } from '../lib/host'
import { useHost, useViewport } from '../lib/hooks'

const TOP = 56
const ASPECT = 874 / 402

function stateFromHash(): string | null {
  return new URLSearchParams(location.hash.replace(/^#/, '')).get('s')
}

export function ChangePage({ basePath }: { basePath: string }) {
  const [c, setC] = useState<Change | null>(null)
  const [err, setErr] = useState<string | null>(null)
  const [sel, setSelRaw] = useState<string | null>(stateFromHash)
  const vp = useViewport()
  const live = useTakeover()

  useEffect(() => {
    loadChange(basePath).then(setC, (e) => setErr(String(e.message || e)))
  }, [basePath])
  useEffect(() => {
    const on = () => setSelRaw(stateFromHash())
    addEventListener('popstate', on)
    return () => removeEventListener('popstate', on)
  }, [])
  useEffect(() => {
    if (c) document.title = `${headline(c)} · ${c.pr ? `#${c.pr.number}` : c.title}`
  }, [c])

  const setSel = useCallback((s: string | null, push = true) => {
    const h = new URLSearchParams(location.hash.replace(/^#/, ''))
    if (s) h.set('s', s)
    else h.delete('s')
    const url = location.pathname + (h.toString() ? '#' + h.toString() : '')
    if (push) history.pushState(null, '', url)
    else history.replaceState(null, '', url)
    setSelRaw(s)
  }, [])

  const states = c?.states || []
  const cur = sel ? states.find((s) => s.id === sel) || null : null

  // keys: ←/→ move between states, Esc goes back to the strip (no animation on keys)
  useEffect(() => {
    const on = (e: KeyboardEvent) => {
      if (e.metaKey || e.ctrlKey || e.altKey) return
      const t = e.target as HTMLElement | null
      if (t?.closest('input, textarea, [data-device-input]')) return
      if (!cur) return
      const i = states.indexOf(cur)
      if (e.key === 'ArrowRight' && i < states.length - 1) setSel(states[i + 1].id, false)
      else if (e.key === 'ArrowLeft' && i > 0) setSel(states[i - 1].id, false)
      else if (e.key === 'Escape' && !live.session) setSel(null)
    }
    addEventListener('keydown', on)
    return () => removeEventListener('keydown', on)
  }, [cur, states, setSel, live.session])

  if (err) return <Message title="This run can’t be shown" text={err} />
  if (!c) return <Loading />

  const island: IslandMessage | null = live.island(cur)
  return (
    <div className="relative h-full">
      <header className="pointer-events-none fixed inset-x-0 top-0 z-30 flex h-14 items-center justify-between px-6">
        <div className="pointer-events-auto">
          {cur ? (
            <button className="press -ml-1.5 inline-flex h-8 items-center gap-2 rounded-[9px] px-1.5 text-ui text-fg-2 outline-none hover:text-fg" onClick={() => setSel(null)}>
              <ArrowLeft />
              All screens
            </button>
          ) : (
            <span className="text-ui font-semibold tracking-[-0.01em] text-fg">Frostline</span>
          )}
        </div>
        <div className="pointer-events-auto">
          {c.pr?.url ? (
            <a href={c.pr.url} target="_blank" rel="noreferrer" className="press inline-flex h-8 items-center gap-1.5 rounded-[9px] px-2.5 text-ui text-fg-2 outline-none hover:bg-white/[0.06] hover:text-fg">
              Pull request #{c.pr.number} <External size={14} />
            </a>
          ) : null}
        </div>
      </header>
      <Island msg={island} />
      <LayoutGroup>
        <StripView c={c} vp={vp} sel={cur} onOpen={(s) => setSel(s)} />
        <AnimatePresence>{cur ? <Focus key="focus" c={c} s={cur} vp={vp} onPick={(id) => setSel(id, false)} live={live} /> : null}</AnimatePresence>
      </LayoutGroup>
    </div>
  )
}

// ---- the strip -------------------------------------------------------------------------------------------------------

const TAG: Record<StateClass, string> = {
  changed: 'Changed', new: 'New', removed: 'Removed', unchanged: 'Unchanged', renamed: 'Renamed', 'not-reached': 'Not reached',
}
const big = (s: ChangeState) => s.cls === 'changed' || s.cls === 'new' || s.cls === 'removed' || s.cls === 'renamed'

function StripView({ c, vp, sel, onOpen }: { c: Change; vp: { w: number; h: number }; sel: ChangeState | null; onOpen: (id: string) => void }) {
  const reduce = useReducedMotion()
  const pad = vp.w < 1100 ? 32 : 48
  const W = vp.w - pad * 2
  const nL = c.states.filter(big).length
  const nS = c.states.length - nL
  const gap = 24
  const small = nL ? 0.5 : 1
  const byW = (W - (c.states.length - 1) * gap) / (nL + nS * small || 1)
  const avail = vp.h - TOP - 150 - 96
  const byH = (avail - 40) / ASPECT
  const L = Math.max(150, Math.floor(Math.min(byW, byH, nL ? 260 : 200)))
  const S = Math.round(L * small)
  const hl = headline(c)
  const sub = subline(c)
  const repo = c.pr?.repo || c.head.repo
  // the strip and the words above it share one centred column, as wide as the strip (never narrower than a line of text)
  const stripW = c.states.reduce((n, s) => n + (big(s) ? L : S), 0) + (c.states.length - 1) * gap + (c.flow.result === 'broken' && c.flow.brokeAt?.view ? L + gap : 0)
  const colW = Math.min(W, Math.max(stripW, 720))
  return (
    <motion.div
      layoutScroll
      className="absolute inset-0 overflow-auto"
      style={{ paddingTop: TOP }}
      animate={{ opacity: sel ? 0 : 1 }}
      transition={{ duration: sel ? 0.12 : reduce ? 0.15 : 0.22, delay: sel ? 0 : 0.05 }}
      inert={sel ? true : undefined}
    >
      <div className="mx-auto" style={{ paddingInline: pad, width: colW + pad * 2, maxWidth: '100%' }}>
        <div className="pt-6">
          <div className="truncate text-ui text-fg-2">
            {repo ? <span>{repo}</span> : null}
            {c.pr ? <span className="text-fg-3"> · </span> : null}
            {c.pr ? <span>#{c.pr.number} {c.pr.title}</span> : c.head.label ? <span> · {c.head.label}</span> : null}
          </div>
          <h1 className={cx('mt-2 text-head font-semibold', c.flow.result === 'broken' ? 'text-red' : 'text-fg')}>{hl}</h1>
          <p className="mt-1.5 max-w-[760px] text-body text-fg-2">{sub}</p>
        </div>
        <div className="mt-10 flex items-end pb-10" style={{ gap }}>
          {c.states.map((s) => {
            const isBig = big(s)
            const w = isBig ? L : S
            const side = s.head || s.base
            const isSel = sel?.id === s.id
            return (
              <button
                key={s.id}
                className="group flex shrink-0 flex-col text-left outline-none"
                style={{ width: w }}
                onClick={() => onOpen(s.id)}
                aria-label={`${s.label}, ${TAG[s.cls].toLowerCase()}`}
              >
                {isSel ? (
                  <div style={{ width: w, height: Math.round(w * ASPECT) }} />
                ) : (
                  <Phone
                    width={w}
                    layoutId={'state:' + s.id}
                    still={side?.view}
                    dim={s.cls === 'removed'}
                    className={cx(
                      'transition-[opacity,filter] duration-200',
                      !isBig && 'opacity-55 group-hover:opacity-90',
                      isBig && '[@media(hover:hover)]:group-hover:brightness-[1.05]',
                    )}
                  >
                    {s.cls === 'changed' ? <Boxes boxes={s.boxes} w={w} grid={c.grid} thin /> : null}
                  </Phone>
                )}
                <div className="mt-3 min-h-[36px]">
                  <div className={cx('truncate text-ui', isBig ? 'font-medium text-fg' : 'text-fg-3 group-hover:text-fg-2')}>{s.label}</div>
                  {isBig ? (
                    <div className={cx('text-ui', s.cls === 'changed' || s.cls === 'new' ? 'text-blue-text' : s.cls === 'removed' ? 'text-fg-3' : 'text-fg-2')}>{TAG[s.cls]}</div>
                  ) : null}
                </div>
              </button>
            )
          })}
          {c.flow.result === 'broken' && c.flow.brokeAt?.view ? (
            <div className="flex shrink-0 flex-col" style={{ width: L }}>
              <Phone width={L} still={c.flow.brokeAt.view} ring={null} className="outline outline-1 outline-red/60" />
              <div className="mt-3 min-h-[36px]">
                <div className="truncate text-ui font-medium text-fg">Step {c.flow.brokeAt.step}</div>
                <div className="text-ui text-red">Broke here</div>
              </div>
            </div>
          ) : null}
        </div>
      </div>
    </motion.div>
  )
}

function Boxes({ boxes, w, grid, thin }: { boxes: { x: number; y: number; w: number; h: number }[]; w: number; grid: [number, number]; thin?: boolean }) {
  const k = w / grid[0]
  return (
    <>
      {boxes.map((b, i) => (
        <span
          key={i}
          className={cx('pointer-events-none absolute rounded-[3px] border-blue', thin ? 'border' : 'border-[1.5px]')}
          style={{ left: b.x * k - 2, top: b.y * k - 2, width: b.w * k + 4, height: b.h * k + 4 }}
        />
      ))}
    </>
  )
}

// ---- one state, large ------------------------------------------------------------------------------------------------

type Mode = 'side' | 'swipe' | 'flip'

function Focus({ c, s, vp, onPick, live }: { c: Change; s: ChangeState; vp: { w: number; h: number }; onPick: (id: string) => void; live: Takeover }) {
  const reduce = useReducedMotion()
  const [mode, setMode] = useState<Mode>('side')
  const [flip, setFlip] = useState<'after' | 'before'>('after')
  const [outline, setOutline] = useState(true)
  // an unchanged screen is one picture: there is nothing to compare
  const pair = !!(s.head && s.base) && s.cls !== 'unchanged'
  const panelW = 320
  // one phone size and one stage width for every state and every mode of the change (the control row and the label row
  // are always reserved), so neither moving between states nor changing mode moves anything, and the phones always end
  // above the navigator
  const navH = 84
  const avail = vp.h - TOP - 20 - 44 - 28 - navH - 8
  const anyPair = c.states.some((x) => !!(x.head && x.base) && x.cls !== 'unchanged')
  const twoUp = pair && mode === 'side' && !live.session
  const maxByW = anyPair ? (vp.w - 96 - panelW - 56 - 24) / 2 : vp.w - 96 - panelW - 56
  const w = Math.max(200, Math.floor(Math.min(avail / ASPECT, maxByW, 402)))
  const h = Math.round(w * ASPECT)
  const stageW = anyPair ? w * 2 + 24 : w
  // the zoom from the strip is the one shared transition: paging to another state swaps in place (keys never animate)
  const opened = useRef<string | null>(s.id)
  useEffect(() => {
    if (s.id !== opened.current) opened.current = null
  }, [s.id])
  const lid = opened.current === s.id ? 'state:' + s.id : undefined
  const first = useRef(true)
  useEffect(() => {
    first.current = false
  }, [])

  useEffect(() => {
    setFlip('after')
  }, [s.id])
  useEffect(() => {
    const on = (e: KeyboardEvent) => {
      const t = e.target as HTMLElement | null
      if (t?.closest('input, textarea, button, [data-device-input]')) return
      if (e.key === ' ' && pair && mode === 'flip') {
        e.preventDefault()
        setFlip((f) => (f === 'after' ? 'before' : 'after'))
      }
    }
    addEventListener('keydown', on)
    return () => removeEventListener('keydown', on)
  }, [pair, mode])

  const after = s.head
  const before = s.base
  const main = after || before!

  const label = (t: string, sub?: string) => (
    <div className="mb-2 flex h-5 items-baseline gap-1.5 text-ui">
      <span className="text-fg">{t}</span>
      {sub ? <span className="text-fg-3">{sub}</span> : null}
    </div>
  )
  const short = (r?: string) => (r ? r.slice(0, 7) : '')

  let stage: ReactNode
  if (live.session && live.session.state === s.id) {
    stage = (
      <div>
        {label('Live', live.session.base ? 'base' : 'this pull request')}
        <LiveScreen t={live} w={w} still={(live.session.base ? before : after)?.view} lid={lid} />
      </div>
    )
  } else if (twoUp) {
    stage = (
      <div className="flex" style={{ gap: 24 }}>
        <div>
          {label('Before', short(c.base?.revision))}
          <Phone width={w} still={before!.view}>
            {outline ? <Boxes boxes={s.boxes} w={w} grid={c.grid} /> : null}
          </Phone>
        </div>
        <div>
          {label('After', short(c.head.revision))}
          <Phone width={w} layoutId={lid} still={after!.view}>
            {outline ? <Boxes boxes={s.boxes} w={w} grid={c.grid} /> : null}
          </Phone>
        </div>
      </div>
    )
  } else if (pair && mode === 'swipe') {
    stage = (
      <div>
        {label('Before  |  After', 'drag the line')}
        <Swipe w={w} before={before!.view} after={after!.view} layoutId={lid} />
      </div>
    )
  } else if (pair && mode === 'flip') {
    stage = (
      <div>
        {label(flip === 'after' ? 'After' : 'Before', 'Space or click flips')}
        <button className="block outline-none" onClick={() => setFlip((f) => (f === 'after' ? 'before' : 'after'))} aria-label="Flip between before and after">
          <Phone width={w} layoutId={lid} still={flip === 'after' ? after!.view : before!.view}>
            {outline ? <Boxes boxes={s.boxes} w={w} grid={c.grid} /> : null}
          </Phone>
        </button>
      </div>
    )
  } else {
    stage = (
      <div>
        {label(s.cls === 'new' ? 'New in this change' : s.cls === 'removed' ? 'Removed by this change' : 'Unchanged')}
        <Phone width={w} layoutId={lid} still={main.view} dim={s.cls === 'removed'} />
      </div>
    )
  }

  return (
    <div className="absolute inset-0 flex flex-col" style={{ paddingTop: TOP }}>
      <div className="flex min-h-0 flex-1 items-start justify-center gap-14 pt-5">
        <div className="flex flex-col items-center">
          {pair && !live.session ? (
            <motion.div
              initial={first.current ? { opacity: 0 } : false}
              animate={{ opacity: 1, transition: { delay: reduce ? 0 : 0.06, duration: 0.18 } }}
              exit={{ opacity: 0, transition: { duration: 0.06 } }}
              className="absolute top-[64px] flex items-center gap-3"
            >
              <Segmented value={mode} onChange={setMode} options={[['side', 'Side by side'], ['swipe', 'Swipe'], ['flip', 'Flip']]} />
              {mode !== 'swipe' ? (
                <label className="flex cursor-pointer items-center gap-1.5 text-ui text-fg-2 select-none">
                  <input type="checkbox" checked={outline} onChange={(e) => setOutline(e.target.checked)} className="size-3.5 accent-[var(--color-blue)]" />
                  Outline changes
                </label>
              ) : null}
            </motion.div>
          ) : null}
          <div key={s.id} className="flex justify-center" style={{ marginTop: 44, width: stageW }}>
            {stage}
          </div>
        </div>
        <motion.aside
          style={{ width: panelW, height: h + 28 }}
          className="flex flex-col"
          initial={reduce ? { opacity: 0 } : { opacity: 0, x: 10 }}
          animate={{ opacity: 1, x: 0, transition: { delay: reduce ? 0 : 0.1, duration: 0.26, ease: [0.23, 1, 0.32, 1] } }}
          exit={{ opacity: 0, transition: { duration: 0.08 } }}
        >
          <StatePanel c={c} s={s} live={live} />
        </motion.aside>
      </div>
      <Navigator c={c} s={s} onPick={onPick} />
    </div>
  )
}

function Segmented<T extends string>({ value, onChange, options }: { value: T; onChange: (v: T) => void; options: [T, string][] }) {
  return (
    <div role="tablist" className="flex h-8 items-center rounded-[10px] border border-line bg-raised p-0.5">
      {options.map(([v, l]) => (
        <button
          key={v}
          role="tab"
          aria-selected={value === v}
          onClick={() => onChange(v)}
          className={cx('h-full rounded-[8px] px-2.5 text-ui outline-none', value === v ? 'bg-white/[0.09] text-fg' : 'text-fg-2 hover:text-fg')}
        >
          {l}
        </button>
      ))}
    </div>
  )
}

function Swipe({ w, before, after, layoutId }: { w: number; before: string; after: string; layoutId?: string }) {
  const [x, setX] = useState(0.5)
  const box = useRef<HTMLDivElement>(null)
  const drag = useRef(false)
  const move = (clientX: number) => {
    const r = box.current!.getBoundingClientRect()
    setX(Math.max(0, Math.min(1, (clientX - r.left) / r.width)))
  }
  return (
    <Phone width={w} layoutId={layoutId} still={after}>
      <div
        ref={box}
        className="absolute inset-0 cursor-ew-resize touch-none"
        onPointerDown={(e) => {
          drag.current = true
          box.current?.setPointerCapture(e.pointerId)
          move(e.clientX)
        }}
        onPointerMove={(e) => drag.current && move(e.clientX)}
        onPointerUp={() => (drag.current = false)}
        tabIndex={0}
        role="slider"
        aria-label="Before and after divider"
        aria-valuenow={Math.round(x * 100)}
        aria-valuemin={0}
        aria-valuemax={100}
        onKeyDown={(e) => {
          if (e.key === 'ArrowLeft') setX((v) => Math.max(0, v - 0.05))
          if (e.key === 'ArrowRight') setX((v) => Math.min(1, v + 0.05))
          if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') e.stopPropagation()
        }}
      >
        <img src={before} alt="" draggable={false} className="absolute inset-0 size-full object-cover" style={{ clipPath: `inset(0 ${(1 - x) * 100}% 0 0)` }} />
        <div className="absolute inset-y-0 w-px bg-white shadow-[0_0_0_1px_rgba(0,0,0,0.25)]" style={{ left: `${x * 100}%` }}>
          <div className="absolute top-1/2 left-1/2 grid size-7 -translate-x-1/2 -translate-y-1/2 place-items-center rounded-full bg-white text-black shadow-[0_4px_14px_rgba(0,0,0,0.4)]">
            <svg width="14" height="14" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" strokeLinejoin="round">
              <path d="M6 4 2.5 8 6 12M10 4l3.5 4-3.5 4" />
            </svg>
          </div>
        </div>
      </div>
    </Phone>
  )
}

function StatePanel({ c, s, live }: { c: Change; s: ChangeState; live: Takeover }) {
  // text first; an image's file name (from the screen's accessibility labels) is one quiet "Image" line after the text
  const pairs = useMemo(() => {
    const all = textPairs(s.removed, s.added)
    return [...all.filter((p) => !isImage(p)), ...all.filter(isImage)]
  }, [s.removed, s.added])
  const steps = s.into.map(sayStep)
  const texts = pairs.filter((p) => !isImage(p))
  const images = pairs.length - texts.length
  return (
    <div className="flex min-h-0 flex-1 flex-col pt-7">
      <div className="flex items-baseline gap-2">
        <h2 className="text-body font-semibold text-fg">{s.label}</h2>
        <span className={cx('text-ui', s.cls === 'changed' || s.cls === 'new' ? 'text-blue-text' : 'text-fg-2')}>{TAG[s.cls]}</span>
      </div>

      <div className="mt-5 min-h-0 flex-1 overflow-y-auto pr-1">
        {s.cls === 'changed' ? (
          <Section title="What changed">
            {texts.length ? (
              <ul className="flex flex-col gap-2.5">
                {texts.slice(0, 6).map((p, i) => (
                  <li key={i} className="text-ui">
                    <TextChange p={p} />
                  </li>
                ))}
                {texts.length > 6 ? <li className="text-ui text-fg-3">and {texts.length - 6} more</li> : null}
                {images ? <li className="text-ui text-fg-3">{images === 1 ? 'An image changed too.' : `${images} images changed too.`}</li> : null}
              </ul>
            ) : (
              <p className="text-ui text-fg-2">
                {images ? (images === 1 ? 'An image changed. ' : `${images} images changed. `) : 'Only the picture changed: colours, shapes or images. '}
                No text changed.
              </p>
            )}
          </Section>
        ) : null}
        {s.ignored.length ? (
          <p className="mb-5 text-ui text-fg-3">
            Not counted: {s.ignored.length === 1 ? 'one region' : `${s.ignored.length} regions`} the app changes by itself ({[...new Set(s.ignored.map((x) => x.why))].join(', ')}).
          </p>
        ) : null}
        {steps.length ? (
          <Section title="How it got here">
            <ol className="flex flex-col gap-1">
              {steps.map((t, i) => (
                <li key={i} className="flex gap-2 text-ui text-fg-2">
                  <span className="tnum w-4 shrink-0 text-right text-fg-3">{i + 1}</span>
                  <span className="min-w-0">{t}</span>
                </li>
              ))}
            </ol>
          </Section>
        ) : null}
      </div>
      <div className="shrink-0 border-t border-line pt-4">
        <TryLive c={c} s={s} live={live} />
      </div>
    </div>
  )
}

function Section({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="mb-6">
      <h3 className="mb-2 text-ui font-medium text-fg-2">{title}</h3>
      {children}
    </section>
  )
}

const IMAGE = /^\S*\.(png|jpe?g|gif|webp|heic|svg|pdf)$/i
const isImage = (p: { before: string | null; after: string | null }) => [p.before, p.after].some((t) => t !== null && IMAGE.test(t))

/** a text change, read as one line: only the words around it, the old words struck through, the new ones marked. A text
 * that changed almost entirely shows both versions, one under the other. */
const DEL = 'text-fg-3 line-through decoration-fg-2 decoration-[1.5px]'
const INS = 'rounded-[3px] bg-blue/25 px-0.5 text-fg no-underline box-decoration-clone'
function TextChange({ p }: { p: { before: string | null; after: string | null; b?: [number, number]; a?: [number, number] } }) {
  if (p.before === null)
    return (
      <span className="block break-words text-fg-2">
        <span className="text-fg-3">Added </span>
        <ins className={INS}>{q(p.after!)}</ins>
      </span>
    )
  if (p.after === null)
    return (
      <span className="block break-words text-fg-2">
        <span className="text-fg-3">Removed </span>
        <del className={DEL}>{q(p.before)}</del>
      </span>
    )
  const [b0, b1] = p.b || [0, p.before.length]
  const [a0, a1] = p.a || [0, p.after.length]
  const changed = Math.max(b1 - b0, a1 - a0)
  if (changed > Math.max(p.before.length, p.after.length) * 0.6) {
    return (
      <span className="block break-words">
        <del className={cx('block', DEL)}>{p.before}</del>
        <span className="mt-0.5 block">
          <ins className={INS}>{p.after}</ins>
        </span>
      </span>
    )
  }
  const head = p.before.slice(0, b0)
  const tail = p.before.slice(b1)
  const pre = head.length > 26 ? '…' + head.slice(head.length - 24).replace(/^\S*\s/, '') : head
  const post = tail.length > 26 ? tail.slice(0, 24).replace(/\s\S*$/, '') + '…' : tail
  return (
    <span className="block break-words text-fg-2">
      {pre}
      {b1 > b0 ? <del className={DEL}>{p.before.slice(b0, b1)}</del> : null}
      {b1 > b0 && a1 > a0 ? ' ' : null}
      {a1 > a0 ? <ins className={INS}>{p.after.slice(a0, a1)}</ins> : null}
      {post}
    </span>
  )
}
const q = (t: string) => `“${t.length > 80 ? t.slice(0, 79) + '…' : t}”`

function Navigator({ c, s, onPick }: { c: Change; s: ChangeState; onPick: (id: string) => void }) {
  const i = c.states.indexOf(s)
  return (
    <div className="flex h-[84px] shrink-0 items-center justify-center gap-3">
      <Tip text="Previous (←)" side="top">
        <button className="press grid size-8 place-items-center rounded-[9px] text-fg-2 outline-none hover:bg-white/[0.07] hover:text-fg disabled:opacity-30" disabled={i <= 0} onClick={() => onPick(c.states[i - 1].id)} aria-label="Previous screen">
          <ChevronLeft />
        </button>
      </Tip>
      <div className="flex items-end gap-2">
        {c.states.map((x) => {
          const side = x.head || x.base
          const on = x.id === s.id
          return (
            <Tip key={x.id} text={`${x.label} · ${TAG[x.cls].toLowerCase()}`} side="top">
              <button className="flex flex-col items-center gap-1.5 outline-none" onClick={() => onPick(x.id)} aria-label={x.label} aria-current={on ? 'true' : undefined}>
                <img
                  src={side?.thumb || undefined}
                  alt=""
                  draggable={false}
                  className={cx('h-[56px] w-[26px] object-cover', on ? 'opacity-100' : 'opacity-50 hover:opacity-85')}
                  style={{ borderRadius: 26 * RADIUS * 1.1, boxShadow: on ? '0 0 0 1.5px var(--color-bg), 0 0 0 3px var(--color-blue)' : '0 0 0 1px rgb(255 255 255 / 0.1)' }}
                />
                <span className={cx('size-1 rounded-full', x.cls === 'unchanged' ? 'bg-transparent' : x.cls === 'changed' || x.cls === 'new' ? 'bg-blue' : 'bg-fg-2')} />
              </button>
            </Tip>
          )
        })}
      </div>
      <Tip text="Next (→)" side="top">
        <button className="press grid size-8 place-items-center rounded-[9px] text-fg-2 outline-none hover:bg-white/[0.07] hover:text-fg disabled:opacity-30" disabled={i >= c.states.length - 1} onClick={() => onPick(c.states[i + 1].id)} aria-label="Next screen">
          <ChevronRight />
        </button>
      </Tip>
    </div>
  )
}

// ---- try it live (take over) -----------------------------------------------------------------------------------------

interface Session {
  id: string
  state: string
  label: string
  base: boolean
  phase: 'starting' | 'live' | 'failed'
  why?: string
  viewer?: string
  host?: Host
  device?: string
  ms?: number
}

interface Takeover {
  health: { takeover: boolean; why?: string | null } | null
  session: Session | null
  start: (c: Change, s: ChangeState, base: boolean) => void
  end: () => void
  island: (cur: ChangeState | null) => IslandMessage | null
}

function useTakeover(): Takeover {
  const [health, setHealth] = useState<Takeover['health']>(null)
  const [session, setSession] = useState<Session | null>(null)
  const ref = useRef<Session | null>(null)
  ref.current = session
  useEffect(() => {
    fetch('/api/health')
      .then((r) => (r.ok ? r.json() : { takeover: false, why: 'Take over is off on this server.' }))
      .then(setHealth)
      .catch(() => setHealth({ takeover: false, why: 'This copy is read-only: take over needs the Frostline review server.' }))
  }, [])
  const end = useCallback(() => {
    const s = ref.current
    if (!s) return
    setSession(null)
    if (s.id) fetch('/api/takeover/' + encodeURIComponent(s.id), { method: 'DELETE' }).catch(() => {})
  }, [])
  useEffect(() => {
    // closing the tab ends the session: the same DELETE as Stop, kept alive past the page (a beacon can only POST)
    const on = () => {
      const s = ref.current
      if (s?.id) fetch('/api/takeover/' + encodeURIComponent(s.id), { method: 'DELETE', keepalive: true }).catch(() => {})
    }
    addEventListener('pagehide', on)
    return () => removeEventListener('pagehide', on)
  }, [])
  const start = useCallback((_c: Change, s: ChangeState, base: boolean) => {
    const side = base ? s.base : s.head
    if (!side) return
    const t0 = performance.now()
    setSession({ id: '', state: s.id, label: s.label, base, phase: 'starting' })
    ;(async () => {
      const r = await fetch('/api/takeover', { method: 'POST', headers: { 'content-type': 'application/json' }, body: JSON.stringify({ run: side.run, checkpoint: side.checkpoint }) }).catch(() => null)
      const j = r ? await r.json().catch(() => ({})) : {}
      if (!r || !r.ok || !j.id) {
        setSession((x) => x && { ...x, phase: 'failed', why: j.message || j.why || (r?.status === 409 ? 'Another live session is using the lab. Try again in a moment.' : 'The device could not start.') })
        return
      }
      setSession((x) => x && { ...x, id: j.id })
      for (;;) {
        await new Promise((f) => setTimeout(f, 150))
        if (!ref.current || ref.current.id !== j.id) return
        const q = await fetch('/api/takeover/' + encodeURIComponent(j.id)).then((x) => x.json()).catch(() => null)
        if (!q) continue
        if (q.state === 'live') {
          const ms = Math.round(performance.now() - t0)
          if (q.live?.origin && q.live?.grant && q.live?.device) {
            const h = new Host(q.live.origin, q.live.grant)
            h.start()
            setSession((x) => x && { ...x, phase: 'live', host: h, device: q.live.device, ms })
          } else setSession((x) => x && { ...x, phase: 'live', viewer: q.viewer_url, ms })
          return
        }
        if (q.state === 'refused' || q.state === 'failed' || q.state === 'ended') {
          setSession((x) => x && { ...x, phase: 'failed', why: q.why || q.error || 'The device could not reach this state.' })
          return
        }
      }
    })()
  }, [])
  const island = (cur: ChangeState | null): IslandMessage | null => {
    const s = session
    if (!s) return null
    if (s.phase === 'starting') return { key: 'start:' + s.state, tone: 'busy', text: <>Starting {s.label}…</> }
    if (s.phase === 'live')
      return {
        key: 'live:' + s.state,
        tone: 'control',
        text: <>Live · {s.label}{cur?.id !== s.state ? <span className="text-fg-2"> · on another screen</span> : null}</>,
        action: { label: 'Done', onClick: end },
      }
    return null
  }
  return { health, session, start, end, island }
}

function TryLive({ c, s, live }: { c: Change; s: ChangeState; live: Takeover }) {
  const off = !live.health?.takeover
  const mine = live.session && live.session.state === s.id
  if (mine && live.session!.phase === 'failed')
    return (
      <div>
        <p className="mb-3 text-ui text-fg-2">{live.session!.why}</p>
        <Button variant="quiet" onClick={live.end}>
          Back to the picture
        </Button>
      </div>
    )
  if (mine)
    return (
      <div className="flex items-center gap-2">
        <Button variant="primary" onClick={live.end}>
          Done
        </Button>
        <span className="text-ui text-fg-3">{live.session!.phase === 'live' && live.session!.ms ? `live in ${(live.session!.ms / 1000).toFixed(1)} s` : 'Starting…'}</span>
      </div>
    )
  // no buttons that cannot work: where there is no lab, one quiet line says so
  if (off) return live.health ? <p className="text-ui text-fg-3">{live.health.why || 'Trying a screen on a device isn’t available here.'}</p> : null
  return (
    <div>
      <div className="flex items-center gap-2">
        {s.head ? (
          <Button variant="primary" disabled={!!live.session} onClick={() => live.start(c, s, false)}>
            Try it live
          </Button>
        ) : null}
        {s.base ? (
          <Button variant={s.head ? 'ghost' : 'primary'} disabled={!!live.session} onClick={() => live.start(c, s, true)}>
            Try the base
          </Button>
        ) : null}
      </div>
      <p className="mt-2 text-ui text-fg-3">A device opens at exactly this screen, in about half a second.</p>
    </div>
  )
}

function LiveScreen({ t, w, still, lid }: { t: Takeover; w: number; still?: string; lid?: string }) {
  const s = t.session!
  const reduce = useReducedMotion()
  useHost(s.host || dummy)
  useEffect(() => {
    if (!s.host || !s.device) return
    return s.host.watch(s.device, ['frames'])
  }, [s.host, s.device])
  return (
    <div className="relative">
      <Phone width={w} layoutId={lid} still={s.phase !== 'live' || s.viewer ? still : undefined} host={s.host} device={s.device} drive={!!s.host} onFirstTouch={async () => (await s.host!.claim(s.device!)).ok} ring="blue">
        {s.phase === 'live' && s.viewer ? <iframe src={s.viewer} title="Live device" className="absolute inset-0 size-full border-0" allow="autoplay" /> : null}
        <AnimatePresence>
          {s.phase === 'starting' ? (
            <motion.div
              className="absolute inset-0"
              initial={{ opacity: 0 }}
              animate={{ opacity: 1 }}
              exit={{ opacity: 0, transition: { duration: 0.18 } }}
              style={{ backdropFilter: reduce ? undefined : 'blur(6px) saturate(0.8)', background: 'rgb(0 0 0 / 0.18)' }}
            />
          ) : null}
        </AnimatePresence>
      </Phone>
    </div>
  )
}
const dummy = new Host('', '')

// ---- loading and errors ----------------------------------------------------------------------------------------------

function Loading() {
  const [late, setLate] = useState(false)
  useEffect(() => {
    const t = setTimeout(() => setLate(true), 400)
    return () => clearTimeout(t)
  }, [])
  return <div className="grid h-full place-items-center">{late ? <Penguin scale={4} walk /> : null}</div>
}

function Message({ title, text }: { title: string; text: string }) {
  return (
    <div className="grid h-full place-items-center px-6">
      <div className="max-w-[420px] text-center">
        <h1 className="text-body font-semibold text-fg">{title}</h1>
        <p className="mt-2 text-ui text-fg-2">{text}</p>
      </div>
    </div>
  )
}
