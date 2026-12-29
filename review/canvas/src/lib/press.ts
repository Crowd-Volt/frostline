import type { InputBody } from './contract'

const LONG_MS = 300 // from here on a press is held on purpose: iOS calls half a second a long press
const MOST_MS = 9900 // the longest the server plays

/** a finger that stayed where it came down. The device has it only once it is up, so a quick tap leaves its length to the
 *  server, whose press is short; one that was held is as long there as it was here */
export function tapOf(x: number, y: number, held: number): InputBody {
  return held < LONG_MS ? { kind: 'tap', x, y } : { kind: 'tap', x, y, ms: Math.min(MOST_MS, held) }
}
