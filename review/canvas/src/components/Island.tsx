// The island: the page's one voice. It says the single most important thing right now, and offers the one action that
// goes with it. It morphs only when its message changes (a rare event), never per agent call.
import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import type { ReactNode } from 'react'
import { cx } from './ui/primitives'

export interface IslandMessage {
  key: string
  tone: 'quiet' | 'needs' | 'control' | 'busy'
  text: ReactNode
  action?: { label: string; onClick: () => void; hint?: string }
  onClick?: () => void
}

/** inHand: a tint in place of the outline, and words that need it take a second line */
export function Island({ msg, inHand, className = 'pointer-events-none fixed inset-x-0 top-[10px] z-40 flex justify-center' }: { msg: IslandMessage | null; inHand?: boolean; className?: string }) {
  const reduce = useReducedMotion()
  const spring = reduce ? { duration: 0.15 } : { type: 'spring' as const, bounce: 0.18, duration: 0.5 }
  return (
    <div className={className}>
      <AnimatePresence>
        {msg ? (
          <motion.div
            layout
            key="island"
            initial={reduce ? { opacity: 0 } : { opacity: 0, scale: 0.92, filter: 'blur(4px)' }}
            animate={{ opacity: 1, scale: 1, filter: 'blur(0px)' }}
            exit={reduce ? { opacity: 0 } : { opacity: 0, scale: 0.94, filter: 'blur(4px)', transition: { duration: 0.16 } }}
            transition={spring}
            style={{ borderRadius: 999 }}
            role="status"
            aria-live="polite"
            className={cx(
              'pointer-events-auto flex max-w-full items-center overflow-hidden pl-3.5',
              inHand ? 'min-h-11 py-1' : 'h-9 border bg-island/95 shadow-[0_10px_30px_rgba(0,0,0,0.5)] backdrop-blur-md',
              msg.action ? 'pr-1' : 'pr-3.5',
              inHand
                ? msg.tone === 'needs' ? 'bg-needs' : msg.tone === 'control' ? 'bg-control' : 'bg-raised-2'
                : msg.tone === 'needs' ? 'border-orange/35' : msg.tone === 'control' ? 'border-blue/35' : 'border-line',
              msg.onClick ? 'cursor-pointer' : '',
            )}
            onClick={msg.onClick}
          >
            <AnimatePresence mode="popLayout" initial={false}>
              <motion.div
                key={msg.key}
                layout="position"
                initial={reduce ? { opacity: 0 } : { opacity: 0, y: 6, filter: 'blur(3px)' }}
                animate={{ opacity: 1, y: 0, filter: 'blur(0px)' }}
                exit={reduce ? { opacity: 0 } : { opacity: 0, y: -6, filter: 'blur(3px)', transition: { duration: 0.12 } }}
                transition={reduce ? { duration: 0.15 } : { type: 'spring', bounce: 0, duration: 0.32 }}
                className={cx('flex min-w-0 items-center gap-2.5 text-ui', !inHand && 'whitespace-nowrap')}
              >
                {msg.tone === 'needs' ? <span className="size-2 shrink-0 rounded-full bg-orange" /> : null}
                {msg.tone === 'control' ? <span className="size-2 shrink-0 rounded-full bg-blue" /> : null}
                {msg.tone === 'busy' ? <Spinner /> : null}
                <span className={cx(inHand ? 'line-clamp-2' : 'truncate', msg.tone === 'quiet' ? 'text-fg-2' : 'text-fg')}>{msg.text}</span>
                {msg.action ? (
                  <button
                    className={cx(
                      'press ml-1 inline-flex h-7 shrink-0 items-center gap-1.5 rounded-full px-3 text-ui font-medium',
                      inHand && 'h-9 px-4',
                      msg.tone === 'needs' ? 'bg-orange text-orange-ink' : 'bg-blue text-blue-ink',
                    )}
                    onClick={(e) => {
                      e.stopPropagation()
                      msg.action!.onClick()
                    }}
                  >
                    {msg.action.label}
                    {msg.action.hint ? <kbd className="font-sans text-meta opacity-70">{msg.action.hint}</kbd> : null}
                  </button>
                ) : null}
              </motion.div>
            </AnimatePresence>
          </motion.div>
        ) : null}
      </AnimatePresence>
    </div>
  )
}

export function Spinner({ size = 14 }: { size?: number }) {
  return (
    <svg className="spin text-fg-2" width={size} height={size} viewBox="0 0 16 16" aria-hidden="true">
      <circle cx="8" cy="8" r="6" fill="none" stroke="currentColor" strokeOpacity=".22" strokeWidth="2" />
      <path d="M14 8a6 6 0 0 0-6-6" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
    </svg>
  )
}
