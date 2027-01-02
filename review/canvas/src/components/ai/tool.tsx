// AI Elements' Tool (copy-in pattern), restyled: one call on the device as an AI SDK UI tool part. Closed, it is one line in
// plain words; opened, it shows the exact call and its result for the developer who wants them.
import type { DynamicToolUIPart } from 'ai'
import type { ReactNode } from 'react'
import { useState } from 'react'
import { cx } from '../ui/primitives'

/** tone: person, a person's own input (a blue dot); held, an agent's call a person's hold refused: it never ran, so it is not
 *  a failure (a blue ring, and `sub` says why) */
export function Tool({ part, title, meta, emphasis, onOpen, tone, sub, children }: { part: DynamicToolUIPart; title: ReactNode; meta?: ReactNode; emphasis?: boolean; onOpen?: () => void; tone?: 'person' | 'held'; sub?: ReactNode; children?: ReactNode }) {
  const [open, setOpen] = useState(false)
  const failed = part.state === 'output-error' && tone !== 'held'
  return (
    <div className={cx('group rounded-[8px]', open && 'bg-tint')}>
      <button
        className="flex w-full items-start gap-3 rounded-[10px] px-3 py-[7px] text-left outline-none hover:bg-tint pointer-coarse:py-3"
        aria-expanded={open}
        onClick={() => {
          if (!open) onOpen?.()
          setOpen(!open)
        }}
      >
        <span className="min-w-0 flex-1">
          <span className={cx('block truncate text-ui', emphasis || failed ? 'text-fg' : 'text-fg-2', tone === 'held' && 'line-through decoration-fg-2/60')}>{title}</span>
          {failed ? <span className="mt-0.5 line-clamp-2 block text-ui text-fg-2">{part.errorText}</span> : null}
          {sub ? <span className="mt-0.5 line-clamp-2 block text-ui text-blue-text">{sub}</span> : null}
        </span>
        {tone && !failed ? <ToneGlyph tone={tone} /> : <StateGlyph state={part.state} />}
        {meta ? <span className="tnum shrink-0 pt-px text-meta text-fg-2">{meta}</span> : null}
      </button>
      {open ? <div className="px-3 pb-3">{children}</div> : null}
    </div>
  )
}

function ToneGlyph({ tone }: { tone: 'person' | 'held' }) {
  return tone === 'person' ? (
    <span className="mt-[3px] grid size-3 shrink-0 place-items-center" aria-label="a person">
      <span className="size-[7px] rounded-full bg-blue" />
    </span>
  ) : (
    <span className="mt-[3px] grid size-3 shrink-0 place-items-center" aria-label="held">
      <span className="size-[7px] rounded-full border border-blue" />
    </span>
  )
}

function StateGlyph({ state }: { state: DynamicToolUIPart['state'] }) {
  if (state === 'output-error')
    return (
      <span className="mt-[3px] grid size-3 shrink-0 place-items-center" aria-label="failed">
        <span className="size-[7px] rounded-full bg-red" />
      </span>
    )
  if (state === 'input-available' || state === 'input-streaming')
    return (
      <span className="mt-[3px] grid size-3 shrink-0 place-items-center" aria-label="running">
        <span className="size-[7px] rounded-full border border-fg-2" />
      </span>
    )
  return null // a call that did what it should needs no mark
}
