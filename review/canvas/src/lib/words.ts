// A call on a device, said in plain words. Calls come from an agent (`frostline` verbs, d.* calls), a person, or a flow
// run (Maestro commands). Internal calls (verbs that start with "_") are not shown.
import type { CallRow } from './contract'
import type { CallEntry } from './host'

const q = (s: string) => `“${s.length > 48 ? s.slice(0, 47) + '…' : s}”`
const KEYS: Record<string, string> = {
  return: 'Return', escape: 'Escape', backspace: 'Delete', delete: 'Forward delete', tab: 'Tab', back: 'Back',
  dismiss: 'Dismiss', up: 'Up', down: 'Down', left: 'Left', right: 'Right',
}

const POSTURES: Record<string, string> = { closed: 'Close the phone', half: 'Half open the phone', open: 'Open the phone' }

/** flags out, values kept: ["tap", "--contains", "Rain", "--wait", "5"] -> {args: ["Rain"], flags: {contains: true, wait: "5"}} */
function parse(argv: string[]) {
  const args: string[] = []
  const flags: Record<string, string | true> = {}
  const valued = new Set(['wait', 'ms', 'scale', 'tail', 'grep', 'name', 'minutes', 'app', 'timeout', 'ui-timeout', 'out', 'device', 'into', 'via', 'why'])
  for (let i = 1; i < argv.length; i++) {
    const a = argv[i]
    if (a.startsWith('--')) {
      const [k, v] = a.slice(2).split('=')
      if (v !== undefined) flags[k] = v
      else if (valued.has(k) && i + 1 < argv.length) flags[k] = argv[++i]
      else flags[k] = true
    } else args.push(a)
  }
  return { args, flags }
}

function swipeWord(nums: number[]): string {
  const [x1, y1, x2, y2] = nums
  if ([x1, y1, x2, y2].some((n) => Number.isNaN(n))) return 'Swipe'
  const dx = x2 - x1
  const dy = y2 - y1
  if (Math.abs(dy) >= Math.abs(dx)) return dy < 0 ? 'Swipe up' : 'Swipe down'
  return dx < 0 ? 'Swipe left' : 'Swipe right'
}

// not something done to the app: the core's own verbs, and `live` and `scene` (a viewer's stream of the screen, this page's included)
const VIEWING = new Set(['live', 'scene', 'version', 'doctor'])
export function isInternal(row: CallRow): boolean {
  const v = row.argv?.[0] || ''
  // `device hold` is the page keeping a person's control (taken, then renewed while they drive): the rail shows what they did
  return v.startsWith('_') || VIEWING.has(v) || (v === 'device' && row.argv?.[1] === 'hold')
}

const REF = /^@e\d+(~s\d+)?$/
/** what a `type` call typed, or null when it is not shown: `type --secret` takes its text on stdin (the page's own typing
 *  goes that way), so the call log keeps only that something was typed */
function typedWords(row: CallRow): string | null {
  const argv = row.argv || []
  if (argv[0] !== 'type' || argv.includes('--secret')) return null
  const { args } = parse(argv)
  const words = args.filter((a) => !REF.test(a))
  return words.length ? words.join(' ') : null
}

/** "Tap “Podcast”", "Type “reviewer@example.com”", "Freeze the clock" */
export function say(row: CallRow): string {
  const argv = row.argv || []
  const verb = (argv[0] || '').trim()
  const { args, flags } = parse(argv)
  const a0 = args[0] ?? ''
  switch (verb) {
    // a flow run's commands (Maestro)
    case 'launchApp': return 'Launch the app'
    case 'tapOn': return a0 ? `Tap ${q(a0)}` : 'Tap'
    case 'inputText': return a0 ? `Type ${q(a0)}` : 'Type text'
    case 'eraseText': return 'Erase the text'
    case 'assertVisible':
    case 'extendedWaitUntil': return a0 ? `Wait for ${q(a0)}` : 'Wait'
    case 'assertNotVisible': return a0 ? `Wait for ${q(a0)} to go` : 'Wait'
    case 'scrollUntilVisible': return a0 ? `Scroll to ${q(a0)}` : 'Scroll'
    case 'runFlow': return 'Run a sub-flow'
    // frostline verbs
    case 'up': return a0 ? `Start ${a0.replace(/\.app$/, '').split('/').pop()}` : 'Start the app'
    case 'down': return 'Stop the app'
    case 'relaunch': return 'Relaunch the app'
    case 'tap': {
      if (args.length >= 2 && args.every((x) => /^-?\d+(\.\d+)?$/.test(x))) return `Tap at ${Math.round(+args[0])}, ${Math.round(+args[1])}`
      return a0 ? `Tap ${flags.contains ? q('…' + a0 + '…') : q(a0)}` : 'Tap'
    }
    case 'swipe': return swipeWord(args.map(Number))
    case 'scroll': return a0 ? `Scroll ${a0}` : 'Scroll'
    case 'type': {
      const text = typedWords(row)
      if (text) return `Type ${q(text)}`
      return typeof flags.into === 'string' ? `Type into ${q(flags.into)}` : 'Type text'
    }
    case 'key': return a0 === 'back' ? 'Go back' : `Press ${KEYS[a0] || a0 || 'a key'}`
    case 'back': return 'Go back'
    case 'home': return 'Go home'
    case 'rotate': return a0 ? `Rotate to ${a0.replace('-', ' ')}` : 'Rotate'
    case 'device': {
      if (a0 === 'home') return 'Send the app to the background'
      if (a0 === 'foreground') return 'Bring the app back'
      if (a0 === 'rotate') return args[1] ? `Rotate to ${args[1].replace('-', ' ')}` : 'Rotate'
      if (a0 === 'posture') return POSTURES[args[1]] || 'Fold the phone'
      if (a0 === 'open-url') return 'Open a link'
      if (a0 === 'release') return 'Controls given back'
      if (a0 === 'ask') {
        const why = typeof flags.why === 'string' ? flags.why : args[1]
        return why ? `Ask for a person: ${q(why)}` : 'Ask for a person'
      }
      return a0 ? `Device: ${a0}` : 'Device'
    }
    case 'look':
    case 'screenshot': return 'Read the screen'
    case 'expect': return 'Check the screen'
    case 'wait': return flags.still ? 'Wait for the screen to settle' : 'Wait'
    case 'logs': return typeof flags.grep === 'string' ? `Search the logs for ${q(flags.grep)}` : 'Read the logs'
    case 'autopsy': return 'Look into the failure'
    case 'execute':
    case 'run': return a0 ? `Run ${a0}` : 'Run a script'
    case 'record': return 'Record the screen'
    case 'frame': {
      if (a0 === 'freeze') return 'Freeze the clock'
      if (a0 === 'resume') return 'Resume the clock'
      if (a0 === 'step') {
        const n = Number(args[1] || 1)
        return n === 1 ? 'Step one frame' : `Step ${n} frames`
      }
      return 'Frame control'
    }
    default:
      return [verb, ...args].join(' ').trim() || 'A call'
  }
}

/** what a person did, said as theirs: "You typed", "You tapped", "Someone swiped up". The page's typing goes on stdin, so
 *  its words are never on the row; a tap's point says nothing a reader wants */
function sayPerson(row: CallRow, who: 'you' | 'someone'): string {
  const s = who === 'you' ? 'You' : 'Someone'
  const argv = row.argv || []
  const { args } = parse(argv)
  switch (argv[0]) {
    case 'type': return `${s} typed`
    case 'tap': return `${s} tapped`
    case 'swipe': return `${s} ${swipeWord(args.map(Number)).replace('Swipe', 'swiped')}`
    case 'key': return args[0] === 'back' ? `${s} went back` : `${s} pressed ${KEYS[args[0]] || args[0] || 'a key'}`
    case 'device':
      if (args[0] === 'home') return `${s} sent the app to the background`
      if (args[0] === 'rotate') return `${s} rotated the phone`
      if (args[0] === 'posture') return `${s} ${args[1] === 'closed' ? 'closed' : args[1] === 'half' ? 'half opened' : 'opened'} the phone`
  }
  return `${s}: ${say(row)}`
}

/** a rail row's words: a person's input as theirs, anything else as say() has it */
export function sayEntry(c: CallEntry): string {
  return c.who ? sayPerson(c.row, c.who) : say(c.row)
}

/** the error, said plainly: "found nothing", "timed out" */
export function sayError(row: CallRow): string | null {
  const r = row.result
  if (!r || r.ok !== false) return null
  const words: Record<string, string> = {
    'not-found': 'Found nothing to tap',
    timeout: 'Timed out',
    usage: 'Refused',
    unsupported: 'Not supported here',
    busy: 'The device was busy',
    'no-ui': 'The app showed no screen',
  }
  // the core's own message says it best ("no visible node labelled 'Save'"); our words only when it sent none
  const msg = typeof r.message === 'string' ? r.message.replace(/\s+/g, ' ').trim() : ''
  if (msg) return msg.charAt(0).toUpperCase() + msg.slice(1)
  return (r.error && words[r.error]) || (r.error ? r.error.charAt(0).toUpperCase() + r.error.slice(1).replace(/-/g, ' ') : 'Failed')
}

export function duration(ms: number | undefined): string {
  if (ms === undefined || !Number.isFinite(ms)) return ''
  if (ms < 1000) return `${Math.round(ms)} ms`
  if (ms < 60000) return `${(ms / 1000).toFixed(ms < 10000 ? 1 : 0)} s`
  return `${Math.floor(ms / 60000)} min ${Math.round((ms % 60000) / 1000)} s`
}

export function clock(t: number): string {
  return new Date(t * 1000).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', second: '2-digit' })
}
