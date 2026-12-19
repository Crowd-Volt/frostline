/** what a device's live session says of its screen: shown, or held with no frame coming (the app at Home, the device
 *  locked, the display not drawing). The server sends a plain frame for a held screen; the page names the state over it. */
export type Screen = 'home' | 'locked' | 'stalled' | 'shown'

const WORDS: Record<Exclude<Screen, 'shown'>, string> = { home: 'At Home', locked: 'Locked', stalled: 'Not responding' }

/** a status record's screen, or null for a word this page does not know (it keeps what it had) */
export function screenOf(v: unknown): Screen | null {
  return v === 'home' || v === 'locked' || v === 'stalled' || v === 'shown' ? v : null
}

/** what the page shows for a screen: nothing while it is shown */
export function screenWords(s: Screen): string | null {
  return s === 'shown' ? null : WORDS[s]
}
