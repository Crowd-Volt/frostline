// One quiet line at the bottom for a moment ("Link copied"). Same path in and out (Emil: spatial consistency).
import { AnimatePresence, motion, useReducedMotion } from 'motion/react'
import { useEffect, useState } from 'react'

type Note = { id: number; text: string }
let push: ((t: string) => void) | null = null
let seq = 0

export function notify(text: string) {
  push?.(text)
}

export function Toaster() {
  const [note, setNote] = useState<Note | null>(null)
  const reduce = useReducedMotion()
  useEffect(() => {
    push = (text) => setNote({ id: ++seq, text })
    return () => {
      push = null
    }
  }, [])
  useEffect(() => {
    if (!note) return
    const t = setTimeout(() => setNote((n) => (n && n.id === note.id ? null : n)), 2600)
    return () => clearTimeout(t)
  }, [note])
  return (
    <div className="pointer-events-none fixed inset-x-0 bottom-6 z-50 flex justify-center px-4 pointer-coarse:bottom-[calc(var(--safe-b)+60px)]">
      <AnimatePresence>
        {note ? (
          <motion.div
            key={note.id}
            initial={reduce ? { opacity: 0 } : { opacity: 0, y: 12 }}
            animate={{ opacity: 1, y: 0 }}
            exit={reduce ? { opacity: 0 } : { opacity: 0, y: 12, transition: { duration: 0.15 } }}
            transition={{ type: 'spring', bounce: 0, duration: 0.3 }}
            className="rounded-full border border-line bg-pop px-3.5 py-2 text-center text-ui text-fg shadow-[0_10px_30px_rgba(0,0,0,0.5)] pointer-coarse:border-transparent pointer-coarse:shadow-[0_6px_24px_rgba(0,0,0,0.2)]"
            role="status"
          >
            {note.text}
          </motion.div>
        ) : null}
      </AnimatePresence>
    </div>
  )
}
