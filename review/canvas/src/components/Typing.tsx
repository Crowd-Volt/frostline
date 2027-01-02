// Typing into a phone on purpose ("Type"): on a desk its screen takes the keys, as after a click; in the hand a field nobody sees
// brings up the keyboard of the browser's own phone, and what is typed there goes on.
import { useEffect, useLayoutEffect, useRef } from 'react'
import type { InputBody } from '../lib/contract'
import type { Host } from '../lib/host'

const KEPT = '\u200b' // in the field, so that deleting has something to delete

export function Typing({ host, name, hand, layer, onEnd, onRefused }: { host: Host; name: string; hand: boolean; layer: () => HTMLElement | null; onEnd: () => void; onRefused: () => void }) {
  const field = useRef<HTMLInputElement>(null)
  const end = useRef(onEnd)
  end.current = onEnd
  // one request at a time, in order; letters typed while one is out go together
  const waits = useRef<InputBody[]>([])
  const busy = useRef(false)
  const send = async (b: InputBody) => {
    const q = waits.current
    const last = q[q.length - 1]
    if (b.kind === 'type' && last?.kind === 'type' && last.text.length + b.text.length <= 200) last.text += b.text
    else q.push({ ...b })
    if (busy.current) return
    busy.current = true
    for (let next = q.shift(); next; next = q.shift())
      if (!(await host.input(name, next))) {
        q.length = 0
        onRefused()
      }
    busy.current = false
  }
  useLayoutEffect(() => {
    const el = hand ? field.current : layer()
    if (!el) return end.current()
    el.focus({ preventScroll: true })
    const gone = () => end.current()
    el.addEventListener('blur', gone)
    return () => {
      el.removeEventListener('blur', gone)
      el.blur()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [hand])
  const composing = useRef(false)
  const take = () => {
    const el = field.current!
    const text = el.value.replaceAll(KEPT, '')
    if (!el.value) send({ kind: 'key', name: 'backspace', person: true })
    else if (text) send({ kind: 'type', text, person: true })
    el.value = KEPT
  }
  useEffect(() => {
    if (field.current) field.current.value = KEPT
  }, [])
  if (!hand) return null
  return (
    <input
      ref={field}
      aria-label={`Type into ${name}`}
      autoCapitalize="off"
      autoComplete="off"
      autoCorrect="off"
      spellCheck={false}
      className="pointer-events-none fixed bottom-0 left-1/2 size-px text-[16px] opacity-0"
      onCompositionStart={() => (composing.current = true)}
      onCompositionEnd={() => {
        composing.current = false
        take()
      }}
      onInput={() => composing.current || take()}
      onKeyDown={(e) => {
        if (e.key !== 'Enter') return
        e.preventDefault()
        send({ kind: 'key', name: 'return', person: true })
      }}
    />
  )
}
