// The sheet of a page in the hand: what stands beside a phone on a desk comes over it here, from the foot of the page or, when
// the page lies on its side, from its right edge. It leaves the way it came: a touch beside it, a pull on its head, or Esc.
import { AnimatePresence, motion, useDragControls, useReducedMotion } from 'motion/react'
import type { ReactNode } from 'react'
import { useEffect, useRef } from 'react'
import { type Viewport, useKeyboard } from '../lib/hooks'
import { cx } from './ui/primitives'

export function Sheet({ open, onClose, sideways, rows, vp, label, children }: { open: boolean; onClose: () => void; sideways: boolean; rows: number; vp: Viewport; label: string; children: ReactNode }) {
  return <AnimatePresence>{open ? <Panel onClose={onClose} sideways={sideways} rows={rows} vp={vp} label={label}>{children}</Panel> : null}</AnimatePresence>
}

function Panel({ onClose, sideways, rows, vp, label, children }: { onClose: () => void; sideways: boolean; rows: number; vp: Viewport; label: string; children: ReactNode }) {
  const reduce = useReducedMotion()
  const drag = useDragControls()
  const box = useRef<HTMLDivElement>(null)
  const keyboard = useKeyboard()
  // the reader of the page goes into the sheet with it, and back to where it was
  useEffect(() => {
    const was = document.activeElement as HTMLElement | null
    box.current?.focus({ preventScroll: true })
    return () => was?.focus?.({ preventScroll: true })
  }, [])
  const most = sideways ? vp.h - keyboard : Math.min(560, Math.round(vp.h * 0.72), vp.h - keyboard - vp.safe.t - 12)
  const away = sideways ? { x: '100%' } : { y: '100%' }
  const spring = { type: 'spring' as const, bounce: 0, duration: 0.36 }
  return (
    <div className="pointer-events-auto fixed inset-0 z-50">
      <motion.div
        className="absolute inset-0 touch-none bg-black/25"
        initial={{ opacity: 0 }}
        animate={{ opacity: 1 }}
        exit={{ opacity: 0 }}
        transition={{ duration: 0.2 }}
        onClick={onClose}
      />
      <motion.div
        ref={box}
        role="dialog"
        aria-modal="true"
        aria-label={label}
        tabIndex={-1}
        onKeyDown={(e) => {
          if (e.key === 'Escape') {
            e.stopPropagation()
            onClose()
          }
        }}
        className={cx('absolute flex flex-col bg-raised shadow-[0_0_60px_rgba(0,0,0,0.35)] outline-none', sideways ? 'top-0 right-0 rounded-l-[20px]' : 'inset-x-0 mx-auto max-w-[520px] rounded-t-[20px]')}
        style={{
          // as high as what is on it, so that the phone behind it is seen as long as there is room
          height: sideways ? most : Math.min(most, 64 + Math.max(1, rows) * 46),
          ...(sideways
            ? { width: Math.min(420, Math.round(vp.w * 0.56)) + vp.safe.r, paddingRight: vp.safe.r, paddingTop: vp.safe.t, paddingBottom: keyboard ? 0 : vp.safe.b }
            : { bottom: keyboard, paddingBottom: keyboard ? 0 : vp.safe.b }),
        }}
        initial={reduce ? { opacity: 0 } : away}
        animate={reduce ? { opacity: 1 } : { x: 0, y: 0 }}
        exit={reduce ? { opacity: 0 } : { ...away, transition: { duration: 0.2, ease: [0.4, 0, 1, 1] } }}
        transition={spring}
        drag={sideways ? 'x' : 'y'}
        dragControls={drag}
        dragListener={false}
        dragConstraints={{ top: 0, left: 0, right: 0, bottom: 0 }}
        dragElastic={sideways ? { left: 0, right: 1 } : { top: 0, bottom: 1 }}
        onDragEnd={(_, i) => {
          const [far, fast] = sideways ? [i.offset.x, i.velocity.x] : [i.offset.y, i.velocity.y]
          if (far > 90 || fast > 500) onClose()
        }}
      >
        {/* the head of the sheet is what a finger pulls; the rows below it scroll */}
        <div className="absolute inset-x-0 top-0 z-10 h-16 touch-none" onPointerDown={(e) => drag.start(e)} aria-hidden />
        <div className="flex min-h-0 flex-1 flex-col px-3 pt-5 pb-3">{children}</div>
      </motion.div>
    </div>
  )
}
