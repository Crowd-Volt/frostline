import type { InputBody } from './contract'

const LONG_MS = 300 // from here on a press is held on purpose: iOS calls half a second a long press
const MOST_MS = 9900 // the longest the server plays

/** a finger that stayed where it came down. The device has it only once it is up, so a quick tap leaves its length to the
 *  server, whose press is short; one that was held is as long there as it was here */
export function tapOf(x: number, y: number, held: number): InputBody {
  return held < LONG_MS ? { kind: 'tap', x, y } : { kind: 'tap', x, y, ms: Math.min(MOST_MS, held) }
}

type Pointer = Pick<PointerEvent, 'button' | 'isPrimary' | 'pointerId'>

/** the one finger that drives: the first to come down, until it is up. Another that comes meanwhile (a hand that holds the
 *  phone) is nobody's: neither its place nor its lift is the first one's */
export class OneFinger {
  private id: number | null = null

  /** whether this one drives from now on. A new first finger always does: the last one's lift may never have been told */
  down(e: Pointer): boolean {
    if (e.button !== 0 || (this.id !== null && !e.isPrimary)) return false
    this.id = e.pointerId
    return true
  }
  is(e: Pick<Pointer, 'pointerId'>): boolean {
    return e.pointerId === this.id
  }
  /** whether it was the one that drives; it no longer does */
  up(e: Pick<Pointer, 'pointerId'>): boolean {
    if (!this.is(e)) return false
    this.id = null
    return true
  }
}
