// The one line under a phone. It is the page's only voice and its only control: it says whose phone this is and what is true of
// it, and a click opens it, in place, into what can be done. One surface for all of it: it grows and shrinks around one point that
// stands still, and it cuts what is on it, so no word is ever beside it, stretched, or off its place. In the hand the same
// surface grows upwards into a list a thumb can use.
import { animate, AnimatePresence, motion, useMotionValue, useReducedMotion } from 'motion/react'
import type { ReactNode } from 'react'
import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import type { Does, Standing } from '../lib/standing'
import { ArrowLeft, More } from './ui/icons'
import { cx } from './ui/primitives'

/** what came of an action: done, or the reason it could not be, said at the control itself */
export type Came = { ok: true; word?: string } | { ok: false; why: string }

export interface Act {
  id: string
  word: string
  /** in a list, quietly at its end: what a person should know before they press it */
  note?: string | null
  /** while it runs */
  doing?: string
  /** why it cannot be done now: the control says so when it is pressed, and nothing is tried */
  cannot?: string | null
  run: () => Promise<Came | void> | Came | void
  /** pressed in: what it shows is open */
  on?: boolean
  /** ask once more first: these words */
  sure?: string
  danger?: boolean
  /** the line closes again once it is done */
  closes?: boolean
}

export type Open = 'no' | 'acts' | 'more' | 'note' | 'room' | 'why'
const SAID_MS = 2600
const HOUSE = [0.22, 1, 0.36, 1] as const

interface Props {
  standing: Standing
  open: Open
  onOpen: (o: Open) => void
  acts: Act[]
  more: Act[]
  /** the phones one of which may go, when the machine is full */
  room: Act[]
  /** why it did not start, in the core's own words: a click on the line shows them */
  why: string | null
  hand: boolean
  /** in the hand, with the page on its side: there is less room */
  sideways?: boolean
  onDoes: (d: Does) => void
  onNote: (note: string) => void
  /** something to say for a moment, about a touch */
  notice: string | null
  /** keys go to the phone: say so, with the way out */
  typing: boolean
  onTypingDone: () => void
  draft: string
  onDraft: (s: string) => void
}

export function Line(p: Props) {
  const reduce = useReducedMotion()
  const box = useRef<HTMLDivElement>(null)
  const { open, onOpen } = p
  // a press beside the line closes it. By mouse a press on the phone is the phone's as well; in the hand it is not (One)
  useEffect(() => {
    if (open === 'no') return
    const away = (e: PointerEvent) => {
      if (!box.current?.contains(e.target as Node)) onOpen('no')
    }
    addEventListener('pointerdown', away, true)
    return () => removeEventListener('pointerdown', away, true)
  }, [open, onOpen])
  // who opened it with the keyboard goes on inside it, and comes back to it
  const was = useRef(open)
  useEffect(() => {
    if (was.current === open) return
    const back = was.current !== 'no' && open === 'no'
    was.current = open
    const el = box.current
    if (!el || (back && !el.contains(document.activeElement) && document.activeElement !== document.body)) return
    requestAnimationFrame(() => on.current?.querySelector<HTMLElement>(open === 'note' ? 'input' : open === 'why' ? 'p' : 'button')?.focus({ preventScroll: true }))
  }, [open])

  const list = p.hand && (open === 'acts' || open === 'more' || open === 'room')
  const face = open !== 'no' ? open : p.typing ? 'typing' : p.standing.tone === 'control' ? 'control' : 'says'
  const empty = face === 'says' && !p.standing.name && !p.standing.says && !p.notice

  // the surface follows the size of what is on it now
  const width = useMotionValue(0)
  const height = useMotionValue(44)
  const on = useRef<HTMLDivElement>(null)
  useLayoutEffect(() => {
    const el = on.current
    if (!el) return
    const fit = () => {
      const [w, h] = [el.offsetWidth, el.offsetHeight]
      if (!w) return
      const spring = { type: 'spring' as const, bounce: 0, duration: 0.36 }
      if (!width.get() || reduce) {
        width.jump(w)
        height.jump(h)
      } else {
        if (Math.abs(width.get() - w) > 0.5) animate(width, w, spring)
        if (Math.abs(height.get() - h) > 0.5) animate(height, h, spring)
      }
    }
    fit()
    const o = new ResizeObserver(fit)
    o.observe(el)
    return () => o.disconnect()
  }, [face, reduce, width, height])

  return (
    <motion.div
      ref={box}
      className="line-surface relative overflow-hidden"
      initial={false}
      animate={{ opacity: empty ? 0 : 1, borderRadius: list ? 26 : 22 }}
      transition={{ duration: 0.2 }}
      style={{ width, height }}
      onKeyDown={(e) => {
        if (e.key === 'Escape' && open !== 'no') {
          e.stopPropagation()
          e.preventDefault()
          onOpen(open === 'more' ? 'acts' : 'no')
        } else if (e.key === 'ArrowRight' || e.key === 'ArrowLeft' || e.key === 'ArrowDown' || e.key === 'ArrowUp') {
          const all = [...(on.current?.querySelectorAll<HTMLElement>('button') || [])]
          const at = all.indexOf(document.activeElement as HTMLElement)
          if (at < 0 || all.length < 2) return
          e.preventDefault()
          all[(at + (e.key === 'ArrowRight' || e.key === 'ArrowDown' ? 1 : all.length - 1)) % all.length].focus()
        }
      }}
    >
      <AnimatePresence initial={false}>
        <motion.div
          key={face}
          data-at={face}
          className="absolute bottom-0 left-1/2 w-max"
          initial={{ opacity: 0, x: '-50%' }}
          animate={{ opacity: 1, x: '-50%', transition: { duration: 0.16, delay: reduce ? 0 : 0.07, ease: 'linear' } }}
          exit={{ opacity: 0, x: '-50%', pointerEvents: 'none', transition: { duration: 0.08, ease: 'linear' } }}
        >
          <div ref={(el) => { if (el && el.parentElement?.dataset.at === face) on.current = el }} className={cx('flex', face === 'why' ? '' : list ? cx('flex-col p-2', p.sideways ? 'w-[230px]' : 'w-[min(calc(100vw-24px),380px)]') : 'h-11 items-center justify-center')}>
          {face === 'says' ? (
            <Says {...p} />
          ) : face === 'control' ? (
            <Control {...p} />
          ) : face === 'typing' ? (
            <div className="flex items-center gap-2 pr-1 pl-4">
              <span className="text-say text-fg-2">Typing into {p.standing.name}</span>
              <Word onClick={p.onTypingDone}>Done</Word>
            </div>
          ) : face === 'note' ? (
            <Note {...p} />
          ) : face === 'why' ? (
            <p tabIndex={-1} className="w-[min(calc(100vw-24px),380px)] outline-none px-5 py-3 text-ui text-balance text-fg-2 select-text first-letter:uppercase">{p.why}</p>
          ) : face === 'room' ? (
            <Acts key={face} all={p.room} list={list} close={() => onOpen('no')} lead={<span className={cx('shrink-0 text-fg-2', list ? 'px-4 pt-2 pb-1 text-ui' : 'pr-1 pl-4 text-say')}>{list ? 'Stop one to make room' : 'Stop one'}</span>} tail={null} />
          ) : (
            <Acts key={face} all={face === 'acts' ? p.acts : p.more} list={list} close={() => onOpen('no')} lead={face === 'more' ? <Word label="Back" list={list} onClick={() => onOpen('acts')}>{list ? 'Back' : <ArrowLeft />}</Word> : null}
              tail={face === 'acts' && p.more.length ? <Word label="More" list={list} onClick={() => onOpen('more')}>{list ? 'More' : <More />}</Word> : null} />
          )}
          </div>
        </motion.div>
      </AnimatePresence>
    </motion.div>
  )
}

/** the words of a phone's state, in two inks: its app, and what is true of it */
function Says({ standing: s, notice, onOpen, onDoes, acts, why }: Props) {
  const says = notice ?? s.says
  const act = !notice && s.does ? ({ start: 'Start again', again: 'Try again', room: 'Make room', devices: 'Show devices', back: 'Give back', show: 'Show' } as const)[s.does] : null
  const words = (
    <>
      {s.tone === 'needs' && !notice ? <i aria-hidden className="mr-2 size-2 shrink-0 rounded-full bg-orange" /> : null}
      {s.tone === 'failing' && !notice ? <i aria-hidden className="mr-2 size-2 shrink-0 rounded-full bg-red" /> : null}
      {s.name ? <span className="shrink-0 text-fg">{s.name}</span> : null}
      <Turning k={says ?? ''} className={s.name ? 'text-fg-2' : 'text-fg'} gap={!!s.name}>
        {says}
        {!notice && s.since ? <span className="tnum">, {s.since} s</span> : null}
      </Turning>
      {acts.length && !act ? <More aria-hidden className="ml-2 shrink-0 text-fg-3" /> : null}
    </>
  )
  return (
    <div className="flex items-center" role="status" aria-live="polite">
      {acts.length || why ? (
        <button
          className={cx('press flex h-11 max-w-[min(calc(100vw-32px),560px)] min-w-0 items-center rounded-full pl-5 text-say outline-none', act ? 'pr-3' : 'pr-4')}
          aria-haspopup="true"
          aria-expanded="false"
          onClick={() => onOpen(acts.length ? 'acts' : 'why')}
        >
          {words}
        </button>
      ) : (
        <span className={cx('flex h-11 min-w-0 items-center pl-5 text-say', act ? 'pr-3' : 'pr-5')}>{words}</span>
      )}
      {act ? (
        <span className="pr-1">
          <Word strong onClick={() => onDoes(s.does!)}>{act}</Word>
        </span>
      ) : null}
    </div>
  )
}

/** words that change in place: the new ones come as the old ones go, and the line under them never empties */
function Turning({ k, className, gap, children }: { k: string; className?: string; gap?: boolean; children: ReactNode }) {
  return (
    <span className={cx('relative inline-grid min-w-0', className)}>
      <AnimatePresence mode="popLayout" initial={false}>
        {k ? (
          <motion.span key={k} className={cx('min-w-0', gap && 'pl-2')} initial={{ opacity: 0, y: 5 }} animate={{ opacity: 1, y: 0, transition: { duration: 0.22, delay: 0.05, ease: HOUSE } }} exit={{ opacity: 0, y: -5, transition: { duration: 0.08 } }}>
            <Faded>{children}</Faded>
          </motion.span>
        ) : null}
      </AnimatePresence>
    </span>
  )
}

/** one line that fades out where it does not fit; never cut, never dots */
function Faded({ children }: { children: ReactNode }) {
  const el = useRef<HTMLSpanElement>(null)
  const [over, setOver] = useState(false)
  useLayoutEffect(() => {
    const e = el.current
    if (!e) return
    const look = () => setOver(e.scrollWidth > e.clientWidth + 1)
    look()
    const o = new ResizeObserver(look)
    o.observe(e)
    return () => o.disconnect()
  }, [children])
  return (
    <span ref={el} className={cx('block overflow-hidden whitespace-nowrap', over && 'fade-end')}>
      {children}
    </span>
  )
}

/** an agent's phone in your hands */
function Control({ standing: s, notice, hand, onOpen, onDoes, acts }: Props) {
  return (
    <div className="flex items-center gap-1 pr-1 pl-4" role="status">
      <button className="press flex h-11 items-center gap-2 rounded-full text-say text-fg outline-none" aria-haspopup="true" aria-expanded="false" onClick={() => acts.length && onOpen('acts')}>
        <i aria-hidden className="size-2 shrink-0 rounded-full bg-blue" />
        <Turning k={notice ?? s.says ?? ''}>{notice ?? s.says}</Turning>
      </button>
      <span className="w-2" />
      <Word onClick={() => onOpen('note')}>{hand ? 'Note' : 'Add a note'}</Word>
      <Word strong onClick={() => onDoes('back')}>Give back</Word>
    </div>
  )
}

/** one line for the agent, given back with the phone: it reads it as what you did, never as an order */
function Note({ draft, onDraft, onNote, hand }: Props) {
  return (
    <form
      className={cx('flex items-center gap-1 pr-1 pl-5', hand ? 'w-[calc(100vw-24px)] max-w-[460px]' : 'w-[440px]')}
      onSubmit={(e) => {
        e.preventDefault()
        onNote(draft)
      }}
    >
      <input
        autoFocus // with the field, not a moment later: the first letter is already on its way
        value={draft}
        onChange={(e) => onDraft(e.target.value.replace(/[\r\n]+/g, ' '))}
        maxLength={500}
        enterKeyHint="send"
        placeholder="Tell the agent what you did"
        aria-label="A note for the agent"
        className="h-11 min-w-0 flex-1 bg-transparent text-say text-fg outline-none placeholder:text-fg-3 pointer-coarse:text-[16px]"
      />
      <Word strong submit>Give back</Word>
    </form>
  )
}

function Acts({ all, list, close, lead, tail }: { all: Act[]; list: boolean; close: () => void; lead: ReactNode; tail: ReactNode }) {
  const [sure, setSure] = useState<string | null>(null)
  const [now, setNow] = useState<{ id: string; word: string; bad?: boolean; busy?: boolean } | null>(null)
  const timer = useRef(0)
  const live = useRef(true)
  useEffect(() => {
    live.current = true
    return () => {
      live.current = false
      clearTimeout(timer.current)
    }
  }, [])
  const say = (id: string, word: string, bad: boolean) => {
    if (!live.current) return
    setNow({ id, word, bad })
    clearTimeout(timer.current)
    timer.current = window.setTimeout(() => setNow(null), SAID_MS)
  }
  const press = async (a: Act) => {
    if (now?.busy) return
    if (a.cannot) return say(a.id, a.cannot, true)
    if (a.sure && sure !== a.id) return setSure(a.id)
    setSure(null)
    clearTimeout(timer.current)
    if (a.doing) setNow({ id: a.id, word: a.doing, busy: true })
    const came = await a.run()
    if (came && !came.ok) return say(a.id, came.why, true)
    if (a.closes) return close()
    if (came?.word) say(a.id, came.word, false)
    else if (live.current) setNow(null)
  }
  return (
    <div className={cx('flex', list ? 'flex-col' : 'items-center px-1')} role="toolbar" aria-orientation={list ? 'vertical' : 'horizontal'}>
      {lead}
      {all.map((a) => {
        const mine = now?.id === a.id ? now : null
        return (
          <Word key={a.id} list={list} on={a.on} danger={a.danger} said={!!mine} aside={!!now && !mine} onClick={() => press(a)}>
            <Turning className={list ? '' : 'max-w-[190px]'} k={mine?.word ?? (sure === a.id ? a.sure! : a.word)}>{mine?.word ?? (sure === a.id ? a.sure : a.word)}</Turning>
            {list && a.note && !mine && sure !== a.id ? <span className="ml-auto shrink-0 pl-3 text-ui text-fg-2">{a.note}</span> : null}
          </Word>
        )
      })}
      {tail}
      <span className="sr-only" role="status">{now && !now.busy ? now.word : ''}</span>
    </div>
  )
}

/** a word you can press */
function Word({ children, onClick, strong, on, danger, list, said, aside, submit, label }: { children: ReactNode; onClick?: () => void; strong?: boolean; on?: boolean; danger?: boolean; list?: boolean; said?: boolean; aside?: boolean; submit?: boolean; label?: string }) {
  return (
    <button
      type={submit ? 'submit' : 'button'}
      aria-label={label}
      aria-pressed={on}
      onClick={onClick}
      className={cx(
        'press flex shrink-0 items-center whitespace-nowrap outline-none',
        list ? 'h-[min(52px,14vh)] w-full rounded-[18px] px-4 text-row' : 'h-9 rounded-full px-3.5 text-say',
        strong ? 'bg-fg text-bg' : danger ? 'text-red hover-tint' : on ? 'bg-tint text-fg' : said ? 'text-fg-2' : 'text-fg hover-tint',
        aside && 'opacity-40',
      )}
    >
      {children}
    </button>
  )
}
