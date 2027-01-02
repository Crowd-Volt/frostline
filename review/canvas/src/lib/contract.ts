// The live canvas server's CONTRACT v1 (review/live/live.py, lane live-canvas), as the page reads it.
// Fields marked "later" are asks S2–S5 of FLOWS-canvas-ui.md. The page shows them when a server sends them and shows nothing
// in their place until then: no state here is ever guessed.

export type Points = [number, number]

/** the MCP client an agent's session named at its start (S5): the agent's own words about itself, never an identity a
 * check relies on, so the page shows it as what the agent says it is */
export interface AgentClient {
  name: string
  version?: string
  project?: string
}

/** an agent asked for a person (later: S2) */
export interface Needs {
  why: string
  since?: number
}

export interface DeviceRow {
  name: string
  app: string | null
  /** the page's own field: the app's display name from /v1/apps (the row's `app` is the name it is started by) */
  display?: string
  state: string | null
  paused: boolean
  label: string | null
  /** an agent session's device (a- name) */
  agent: boolean
  /** the agent's client, as it named itself (S5) */
  client?: AgentClient | null
  type: string | null
  posture?: Posture | null
  standby: boolean
  points: Points | null
  watched: boolean
  /** v1: true while any browser holds the lease. Later (S3): who drives */
  driven: boolean | 'you' | 'agent' | 'other'
  needs?: Needs | null
  /** it runs a test: its screen is sent only while somebody holds its controls, so that a page nobody looks at takes nothing from the test */
  test?: boolean
  /** only from the dev replay server: this device replays a recorded run */
  replay?: { recorded: string | null; driver: { kind: string; title?: string; file?: string | null } | null } | null
}

export interface DevicesReply {
  devices: DeviceRow[]
  scope: 'host' | 'grant'
  device: string | null
  /** a take-over link's own grant id; null for the host token */
  grant?: string | null
  review: string | null
  replay?: boolean
  /** the page draws devices from their scenes unless its link says scene=0 (`frostline view --drawn`) */
  drawn?: boolean
}

export interface CallResult {
  ok?: boolean
  ms?: number
  error?: string
  message?: string
  [k: string]: unknown
}

export interface CallRow {
  t: number
  argv: string[]
  result?: CallResult
  cut?: boolean
}

/** who made a call: the core says agent (an MCP or Code Mode call) or person (the CLI: this page's own inputs, or a shell) */
export type By = 'agent' | 'person'

export type StreamRecord =
  | { source: 'status'; device: string; live?: 0 | 1; session?: string | null; w?: number; h?: number; why?: string; needs?: Needs | null; screen?: string; orientation?: Orientation }
  | { source: 'frames'; device: string; frame: number; w: number; h: number; type: string; bytes: number; media?: number }
  | { source: 'calls'; device: string; call: number; row: CallRow; by?: By | null; grant?: string; status?: 'held' }
  | { source: 'calls'; device: string; resync: 'calls' }
  | { source: 'input'; device: string; input: number; kind: string; ok: boolean; sent_ms?: number; error?: string; by?: By; grant?: string; t?: number; name?: string; x?: number; y?: number; x1?: number; y1?: number; x2?: number; y2?: number; followed?: boolean; interface?: string }
  | { source: string; device: string; [k: string]: unknown }

/** how the app stands on the device's panel (UIInterfaceOrientation): upright, upside down, landscape right, landscape left */
export type Orientation = 1 | 2 | 3 | 4

export type Kind = 'frames' | 'calls' | 'scene'

/** how a phone with two screens is folded (null on every other device) */
export type Posture = 'closed' | 'half' | 'open'

export type InputBody =
  /** ms: how long the finger was down, for a long press */
  | { kind: 'tap'; x: number; y: number; ms?: number }
  | { kind: 'swipe'; x1: number; y1: number; x2: number; y2: number; ms: number }
  /** one finger's own way, [ms, x, y] each, from down to up: for a device the page draws, whose list has gone that way already */
  | { kind: 'touch'; way: [number, number, number][] }
  /** person: somebody's hand typed it, so the device corrects it as at its own keyboard */
  | { kind: 'type'; text: string; person?: true }
  | { kind: 'key'; name: string; person?: true }
  | { kind: 'home' }
  | { kind: 'rotate'; to: 'portrait' | 'landscape-left' | 'landscape-right' | 'upside-down' }
  | { kind: 'fold'; to: Posture }

/** the ways to fold a phone that is folded so: the two it is not */
export function folds(now: Posture): [Posture, string][] {
  const ways: [Posture, string][] = [['closed', 'Close'], ['half', 'Half open'], ['open', 'Open']]
  return ways.filter(([to]) => to !== now)
}

const KEYS: Record<string, string> = {
  Enter: 'return', Backspace: 'backspace', Delete: 'delete', Tab: 'tab', ArrowUp: 'up', ArrowDown: 'down', ArrowLeft: 'left', ArrowRight: 'right',
}

/** a key that somebody pressed over a device (KeyboardEvent.key), as the device's input; null for one it does not take */
export function pressed(key: string): InputBody | null {
  if (key.length === 1) return { kind: 'type', text: key, person: true }
  return KEYS[key] ? { kind: 'key', name: KEYS[key], person: true } : null
}

export function appName(d: Pick<DeviceRow, 'app' | 'name' | 'display'>): string {
  if (d.display) return d.display
  const a = (d.app || '').replace(/\.app$/i, '').trim()
  return a || (d.name === '-' ? 'This device' : d.name)
}

/** the name `frostline up` starts the device's app by */
export function upName(d: Pick<DeviceRow, 'app'>): string {
  const up = (d.app || '').replace(/\.app$/i, '').trim()
  return up === 'Preferences' ? 'settings' : up
}

export function isAgent(d: DeviceRow): boolean {
  return !!d.agent
}

/** what stands in a phone's screen while it runs a test and the server sends nothing of it, or null when its pictures come. Once
 *  somebody holds its controls they come to everybody who watches: so it asks whether they come (Host.isLive), not who holds it */
export function testWords(d: Pick<DeviceRow, 'test'>, live: boolean, holds: boolean, tile: boolean): string | null {
  if (!d.test || live) return null
  if (holds) return 'Connecting…'
  return tile ? 'Not shown during a test' : 'This phone runs a test, so its screen is not shown. Click to see it and use it.'
}

/** what the agent says it is, for an agent's device only: "says Claude Code 2.1 · ignite". The client names itself, so the
 * page never shows it as a fact or a label of its own */
export function agentClient(d: DeviceRow): string | null {
  const c = d.agent ? d.client : null
  if (!c?.name) return null
  return `says ${c.name}${c.version ? ' ' + c.version : ''}${c.project ? ' · ' + c.project : ''}`
}
