// A change: one run's states against its base's, in flow order (review/FORMAT.md + statediff's diff.json).
// The page reads files only; no device runs for it.

export type StateClass = 'changed' | 'new' | 'removed' | 'unchanged' | 'renamed' | 'not-reached'

export interface Box {
  x: number
  y: number
  w: number
  h: number
}

export interface Side {
  run: string
  checkpoint: string
  view: string // url of the display picture
  thumb: string
  step?: string
}

export interface ChangeState {
  id: string
  label: string
  cls: StateClass
  order: number
  head: Side | null
  base: Side | null
  boxes: Box[]
  ignored: { why: string; box: Box }[]
  changedPct: number | null
  added: string[]
  removed: string[]
  into: string[]
}

export interface Change {
  head: { bundle: string; repo?: string; revision?: string; label?: string; created?: string; app?: string }
  base: { bundle: string; revision?: string; label?: string } | null
  pr: { repo: string; number: number; title: string; url: string | null } | null
  title: string
  app: string | null
  states: ChangeState[]
  summary: { changed: number; new: number; removed: number; unchanged: number }
  flow: { result: 'passed' | 'broken'; brokeAt?: { step: number; cmd?: string; target?: string; error?: string; view?: string }; total?: number; run?: number }
  grid: [number, number]
}

const RUN_ID = /^[0-9a-f]{16}$/
const PR_URL = /^https:\/\/github\.com\/[\w.-]+\/[\w.-]+\/pull\/\d+$/

/** A bundle's own file under its run's folder: a run id and a plain relative path (no empty, `.` or `..` part), each part
 * encoded. '' for anything else: a crafted bundle cannot point the page's requests elsewhere on the server. */
export function runFile(run: unknown, file: unknown): string {
  if (typeof run !== 'string' || !RUN_ID.test(run) || typeof file !== 'string') return ''
  const parts = file.split('/')
  return parts.some((p) => p === '' || p === '.' || p === '..') ? '' : `/r/${run}/${parts.map(encodeURIComponent).join('/')}`
}

/** The pull request's address, only when it is a GitHub pull request's own; null hides the link. */
export function prUrl(url: unknown): string | null {
  return typeof url === 'string' && PR_URL.test(url) ? url : null
}

/* eslint-disable @typescript-eslint/no-explicit-any */
export async function loadChange(basePath: string): Promise<Change> {
  const bundle = await fetch(basePath + 'bundle.json').then((r) => {
    if (!r.ok) throw new Error('This run has no bundle here.')
    return r.json()
  })
  const diff: any = await fetch(basePath + 'diff.json').then((r) => (r.ok ? r.json() : null)).catch(() => null)
  const headId = basePath.split('/').filter(Boolean).pop() || ''
  const url = runFile
  const flow = bundle.flow || {}
  const brokeAt = flow.result === 'broken' && flow.broke_at
    ? { step: flow.broke_at.step, cmd: flow.broke_at.cmd, target: flow.broke_at.target, error: flow.broke_at.error,
        view: flow.broke_at.view ? url(headId, flow.broke_at.view) : undefined }
    : undefined

  let states: ChangeState[]
  if (diff && Array.isArray(diff.states)) {
    states = diff.states.map((s: any): ChangeState => {
      const side = (x: any): Side | null =>
        x ? { run: x.takeover?.run, checkpoint: x.takeover?.checkpoint, view: url(x.takeover?.run, x.view), thumb: url(x.takeover?.run, x.thumb), step: x.step } : null
      return {
        id: s.id,
        label: s.label || s.id,
        cls: s.class,
        order: s.order ?? 0,
        head: side(s.head),
        base: side(s.base),
        boxes: (s.score?.boxes || []).map((b: any) => ({ x: b.x, y: b.y, w: b.w, h: b.h })),
        ignored: (s.score?.ignored || []).map((b: any) => ({ why: b.why || 'noise', box: { x: b.x, y: b.y, w: b.w, h: b.h } })),
        changedPct: typeof s.score?.changed_pct === 'number' ? s.score.changed_pct : null,
        added: s.text?.added || [],
        removed: s.text?.removed || [],
        into: s.into || [],
      }
    })
    states.sort((a, b) => a.order - b.order)
  } else {
    // a run with nothing to compare with: its states, as they are
    states = (bundle.checkpoints || []).map((c: any, i: number): ChangeState => ({
      id: c.id, label: c.label || c.id, cls: 'unchanged', order: i,
      head: { run: headId, checkpoint: c.id, view: url(headId, c.view), thumb: url(headId, c.thumb) },
      base: null, boxes: [], ignored: [], changedPct: null, added: [], removed: [], into: [],
    }))
  }
  const count = (k: StateClass) => states.filter((s) => s.cls === k).length
  return {
    head: { bundle: headId, repo: bundle.source?.repo, revision: bundle.source?.revision, label: bundle.source?.label, created: bundle.created, app: bundle.app?.name },
    base: diff?.base ? { bundle: diff.base.bundle, revision: diff.base.revision, label: diff.base.label } : null,
    pr: diff?.pr ? { ...diff.pr, url: prUrl(diff.pr.url) } : null,
    title: bundle.title || 'Run',
    app: bundle.app?.name || null,
    states,
    summary: { changed: count('changed'), new: count('new'), removed: count('removed'), unchanged: count('unchanged') },
    flow: { result: flow.result === 'broken' ? 'broken' : 'passed', brokeAt, total: flow.steps_total, run: flow.steps_run },
    grid: (diff?.grid_pt as [number, number]) || [bundle.viewport?.w / (bundle.viewport?.scale || 1) || 402, bundle.viewport?.h / (bundle.viewport?.scale || 1) || 874],
  }
}

/** the page's headline, verb first, only non-zero counts: "Adds 2 screens, changes 1." */
export function headline(c: Change): string {
  if (c.flow.result === 'broken' && c.flow.brokeAt) {
    const total = c.flow.total ? ` of ${c.flow.total}` : ''
    return `Flow broke at step ${c.flow.brokeAt.step}${total}.`
  }
  const parts: [string, number][] = [['Adds', c.summary.new], ['changes', c.summary.changed], ['removes', c.summary.removed]]
  const nz = parts.filter(([, n]) => n > 0)
  if (!nz.length) return `No visible change in ${c.states.length} ${c.states.length === 1 ? 'screen' : 'screens'}.`
  const words = nz.map(([v, n], i) => {
    const verb = i === 0 ? v[0].toUpperCase() + v.slice(1) : v.toLowerCase()
    return i === 0 ? `${verb} ${n} ${n === 1 ? 'screen' : 'screens'}` : `${verb} ${n}`
  })
  return words.join(', ') + '.'
}

/** the line under it: "New: Episode sheet, Feed error. Changed: Podcasts. 4 unchanged · flow passed." */
export function subline(c: Change): string {
  const names = (k: StateClass) => c.states.filter((s) => s.cls === k).map((s) => s.label)
  const out: string[] = []
  if (c.flow.result === 'broken' && c.flow.brokeAt) {
    const b = c.flow.brokeAt
    out.push(`${b.cmd ? b.cmd + ' ' : ''}${b.target ? '“' + b.target + '”' : ''} ${b.error ? '— ' + b.error : ''}`.trim() + '.')
  }
  const n = names('new')
  const ch = names('changed')
  const rm = names('removed')
  if (n.length) out.push(`New: ${n.join(', ')}.`)
  if (ch.length) out.push(`Changed: ${ch.join(', ')}.`)
  if (rm.length) out.push(`Removed: ${rm.join(', ')}.`)
  const tail = [c.summary.unchanged ? `${c.summary.unchanged} unchanged` : '', c.flow.result === 'passed' ? 'flow passed' : '']
    .filter(Boolean)
    .join(' · ')
  return [out.join(' '), tail].filter(Boolean).join(' ')
}

export interface TextPair {
  before: string | null
  after: string | null
  /** [start, end) of what differs, in each */
  b?: [number, number]
  a?: [number, number]
}

function similarity(a: string, b: string): number {
  let p = 0
  while (p < a.length && p < b.length && a[p] === b[p]) p++
  let s = 0
  while (s < a.length - p && s < b.length - p && a[a.length - 1 - s] === b[b.length - 1 - s]) s++
  return (p + s) / Math.max(a.length, b.length, 1)
}

const inWord = (c: string | undefined) => c !== undefined && /\S/.test(c)

/** [start, end) of what differs in BEFORE (b) and AFTER (a): the text between their common start and common end. A change
 * inside a word takes the whole word, so "&amp;" → "&" reads as one word for another, not as a kept "&" and a struck "amp;". */
export function span(before: string, after: string): { a: [number, number]; b: [number, number] } {
  let p = 0
  while (p < before.length && p < after.length && before[p] === after[p]) p++
  let s = 0
  while (s < before.length - p && s < after.length - p && before[before.length - 1 - s] === after[after.length - 1 - s]) s++
  while (p > 0 && inWord(before[p - 1]) && (inWord(before[p]) || inWord(after[p]))) p--
  while (s > 0 && inWord(before[before.length - s]) && (inWord(before[before.length - 1 - s]) || inWord(after[after.length - 1 - s]))) s--
  return { b: [p, before.length - s], a: [p, after.length - s] }
}

/** the text that changed, as before → after pairs (best match first), then what was only added or only removed */
export function textPairs(removed: string[], added: string[]): TextPair[] {
  const rm = [...new Set(removed)]
  const ad = [...new Set(added)]
  const out: TextPair[] = []
  const used = new Set<number>()
  for (const r of rm) {
    let best = -1
    let score = 0.5
    ad.forEach((x, i) => {
      if (used.has(i)) return
      const sc = similarity(r, x)
      if (sc > score) {
        score = sc
        best = i
      }
    })
    if (best >= 0) {
      used.add(best)
      const sp = span(r, ad[best])
      out.push({ before: r, after: ad[best], b: sp.b, a: sp.a })
    } else out.push({ before: r, after: null })
  }
  ad.forEach((x, i) => {
    if (!used.has(i)) out.push({ before: null, after: x })
  })
  return out
}

/** a flow step said plainly: "tap Podcast" → "Tap “Podcast”" */
export function sayStep(s: string): string {
  const m = s.match(/^(tap|type|swipe|wait|scroll|launch|open-url|eraseText|runFlow)\s*(.*)$/i)
  if (!m) return s.charAt(0).toUpperCase() + s.slice(1)
  const [, v, rest] = m
  const verb = v.toLowerCase()
  if (verb === 'erasetext') return 'Erase the text'
  if (verb === 'runflow') return 'Run a sub-flow'
  if (verb === 'launch') return 'Launch the app'
  if (verb === 'swipe') return rest ? `Swipe ${rest}` : 'Swipe'
  const cap = verb.charAt(0).toUpperCase() + verb.slice(1)
  return rest ? `${cap} “${rest}”` : cap
}
