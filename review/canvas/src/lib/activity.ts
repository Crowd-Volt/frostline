// What a device's calls say about it right now, for the one line under its phone: the newest call, how many of the newest
// calls failed in a row, and whether the app was sent to the background. All of it is read from the calls themselves
// (their argv and the core's own result), never guessed.
import type { CallEntry } from './host'
import { isInternal } from './words'

export interface Activity {
  /** the newest call the rail shows */
  last: CallEntry | null
  /** how many of the newest calls failed, one after another */
  failing: number
  /** the app is in the background: sent there by `device home`, or a call was refused because it was there */
  background: boolean
}

// calls that only read the device: they say nothing about whether the app is in front
const READS = new Set(['look', 'screenshot', 'wait', 'expect', 'logs', 'status', 'record'])

export function activity(calls: CallEntry[]): Activity {
  let last: CallEntry | null = null
  let failing = 0
  let counting = true
  let background: boolean | null = null
  for (let i = calls.length - 1; i >= 0; i--) {
    const row = calls[i].row
    // a call a person's hold refused never ran: it says nothing about the app, and the agent is not failing, it waits
    if (isInternal(row) || calls[i].held) continue
    if (!last) last = calls[i]
    const r = row.result
    const failed = r?.ok === false
    if (counting) {
      if (failed) failing++
      else if (r) counting = false
    }
    if (background === null) {
      const [verb, sub] = row.argv || []
      if (verb === 'device' && sub === 'home' && r?.ok) background = true
      else if (verb === 'device' && sub === 'foreground' && r?.ok) background = false
      else if (failed && r?.why === 'background') background = true
      // any other answer from the app's screen (a tap that found nothing, a type with no field) means the app was in front
      else if (failed && r?.error !== 'busy') background = false
      else if (r?.ok && !READS.has(verb)) background = false
    }
    if (!counting && background !== null) break
  }
  return { last, failing, background: !!background }
}

/** "now", "40 s ago", "3 min ago", "2 h ago" */
export function ago(t: number, now = Date.now()): string {
  const s = Math.max(0, Math.round(now / 1000 - t))
  if (s < 10) return 'now'
  if (s < 60) return `${s} s ago`
  if (s < 3600) return `${Math.floor(s / 60)} min ago`
  return `${Math.floor(s / 3600)} h ago`
}
