// What the one line under a phone says: whose phone it is, and what is true of it now, most important first. Everything the page
// has to say about a phone is said there and nowhere else. Pure, so that every state can be tested without a phone.
import type { Activity } from './activity'
import { ago } from './activity'
import { appName, type DeviceRow, isAgent } from './contract'
import type { Screen } from './screen'
import { screenWords } from './screen'
import { sayEntry } from './words'

export type Does = 'start' | 'again' | 'room' | 'devices' | 'back' | 'show'
export interface Standing {
  /** the phone's app: the line's first word */
  name: string
  /** what is true of it now; null: it works, and there is nothing to say */
  says: string | null
  tone: 'quiet' | 'needs' | 'control' | 'failing'
  /** seconds this has lasted, once that is worth knowing */
  since?: number
  /** the one thing to do about it */
  does?: Does
  /** touches do not reach it now: the page's other actions say so */
  away?: string
}

export interface Facts {
  /** the phone's own name, as the link has it: for one nothing else is known of */
  link: string
  /** the host's row; undefined: not listed */
  device: DeviceRow | undefined
  /** the last row it had here, or its app's name as this browser remembers it */
  was: { app: string; agent: boolean } | null
  /** the host has answered since the page opened */
  answered: boolean
  /** ms nothing came from the host, or null */
  lost: number | null
  /** ms this page waits for the phone's first live picture; null once it has come */
  waiting: number | null
  /** ms since this page asked for its start, or null */
  starting: number | null
  /** the app of the phone that is stopped first, to make room for it */
  stops?: string
  /** its start came to nothing. full: the machine has no room for one more */
  failed?: { full: boolean } | null
  /** s the picture is behind the phone, 0 while nobody would notice */
  behind: number
  stopping: boolean
  holds: boolean
  screen: Screen
  activity: Activity
  /** the link is for one phone: nothing is started from it */
  grant: boolean
  /** other phones are there, and one of them whose agent asks for a person */
  others: number
  asks?: { app: string; why: string } | null
  now: number
}

const PATIENT = 1200 // a wait shorter than this says nothing: most links answer before one has read a word
const COUNT = 4000 // and from here on it says how long it has been

/** the seconds to say of a picture that is ms behind, after was were said: one late moment is no slow connection, what was said goes
 *  only once the picture has caught up, and the number stands until it is two seconds off, for it would change with every picture */
export const lag = (ms: number, was: number) => (ms < (was ? 1000 : 2000) ? 0 : was && Math.abs(ms / 1000 - was) < 2 ? was : Math.min(99, Math.floor(ms / 1000)))

const seconds = (ms: number | null) => (ms !== null && ms >= COUNT ? Math.floor(ms / 1000) : undefined)

export function standing(f: Facts): Standing {
  const d = f.device
  const name = d ? appName(d) : f.was?.app || ''
  const quiet = (says: string | null, more: Partial<Standing> = {}): Standing => ({ name, says, tone: 'quiet', ...more })

  // the link is gone: nothing else that was known is sure any more
  if (f.lost !== null && f.lost >= PATIENT)
    return f.answered
      ? quiet('Reconnecting', { since: seconds(f.lost), away: 'No connection' })
      : quiet('Can’t reach your machine', { since: seconds(f.lost), away: 'No connection' })
  if (!f.answered) return quiet((f.waiting ?? 0) >= PATIENT ? 'Connecting' : null, { since: seconds(f.waiting), away: 'Still connecting' })

  if (f.stopping) return quiet('Stopping', { away: 'Stopping' })
  if (f.starting !== null && (!d || d.state !== 'ready')) return quiet(f.stops ? `Stopping ${f.stops}` : startWords(d), { since: seconds(f.starting), away: 'Still starting' })
  if (!d && f.failed) return quiet(f.failed.full ? 'Your machine is full' : 'Couldn’t start', { does: f.failed.full && f.others ? 'room' : 'again', away: 'Not running' })
  if (!d)
    return f.was
      ? quiet('Ended', { does: f.grant || f.was.agent ? (f.others ? 'devices' : undefined) : 'start', away: 'It has ended' })
      : quiet('Not running', { name: f.link, does: f.others ? 'devices' : undefined, away: 'Not running' })
  if (d.state === 'booting' || d.state === 'launching') return quiet(startWords(d), { since: seconds(f.waiting), away: 'Still starting' })

  if (f.holds && isAgent(d)) return { name, says: typeof d.driven === 'string' ? 'You have control' : 'You’re driving', tone: 'control', does: 'back' }
  if (d.needs) return { name, says: d.needs.why, tone: 'needs' }
  if (f.behind) return quiet(`Slow connection, ${f.behind} s behind`)
  if (d.test && !f.holds) return quiet('Runs a test')
  if (f.waiting !== null && f.waiting >= PATIENT) return quiet('Connecting', { since: seconds(f.waiting), away: 'Still connecting' })
  if (f.asks) return { name: f.asks.app, says: f.asks.why, tone: 'needs', does: 'show' }
  if (!f.holds && (d.driven === 'other' || d.driven === true)) return quiet('In use')
  if (d.paused) return quiet('Paused')
  const held = screenWords(f.screen)
  if (held) return quiet(held)
  if (f.activity.background) return quiet('In the background')

  // an agent at work: its newest call, in plain words. What you do yourself you see on the phone
  const last = f.activity.last
  if (last && !last.who && !d.replay && isAgent(d)) {
    if (f.activity.failing >= 2) return { name, says: `${f.activity.failing} calls failed in a row`, tone: 'failing' }
    const late = f.now / 1000 - last.row.t > 60 ? `, ${ago(last.row.t, f.now)}` : ''
    return f.activity.failing ? { name, says: `${sayEntry(last)} failed${late}`, tone: 'failing' } : quiet(sayEntry(last) + late)
  }
  return quiet(null)
}

const startWords = (d: DeviceRow | undefined) => (d?.state === 'launching' ? 'Opening the app' : 'Starting the phone')
