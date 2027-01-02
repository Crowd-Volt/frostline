// Start an installed app on a new device: a short list to type into (a host can have dozens of apps).
import * as Popover from '@radix-ui/react-popover'
import { useEffect, useMemo, useState } from 'react'
import type { Host } from '../lib/host'
import { notify } from './Toast'
import { cx } from './ui/primitives'

const RECENT = 'frostline.recent-apps'

/** strong: it is the page's one action */
export function StartApp({ host, strong = false, onStarted }: { host: Host; strong?: boolean; onStarted: (name: string) => void }) {
  const apps = host.apps
  const [open, setOpen] = useState(false)
  const [q, setQ] = useState('')
  const [at, setAt] = useState(0)
  // the apps you started last come first (kept in this browser), then every installed app
  const [recent, setRecent] = useState<string[]>(() => {
    try {
      return JSON.parse(localStorage.getItem(RECENT) || '[]')
    } catch {
      return []
    }
  })
  const shown = useMemo(() => {
    const t = q.trim().toLowerCase()
    const all = (apps || []).filter((a) => !t || a.name.toLowerCase().includes(t) || a.up.toLowerCase().includes(t))
    if (t) return all.map((a) => ({ a, group: '' }))
    const first = recent.map((up) => all.find((a) => a.up === up)).filter((a): a is { up: string; name: string } => !!a)
    if (!first.length) return all.map((a) => ({ a, group: '' }))
    return [...first.map((a) => ({ a, group: 'Recent' })), ...all.map((a) => ({ a, group: 'All apps' }))]
  }, [apps, q, recent])
  useEffect(() => setAt(0), [q])
  // two installs with one display name are told apart by the name they start with
  const twins = useMemo(() => {
    const seen = new Map<string, number>()
    for (const a of apps || []) seen.set(a.name, (seen.get(a.name) || 0) + 1)
    return new Set([...seen].filter(([, n]) => n > 1).map(([k]) => k))
  }, [apps])
  if (!apps || !apps.length) return null
  const start = async (a: { up: string; name: string }) => {
    setOpen(false)
    setQ('')
    const next = [a.up, ...recent.filter((x) => x !== a.up)].slice(0, 4)
    setRecent(next)
    try {
      localStorage.setItem(RECENT, JSON.stringify(next))
    } catch {
      /* private mode: no recents */
    }
    const base = a.name.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 40) || 'device'
    const taken = new Set([...host.devices.map((d) => d.name), ...host.starting.map((x) => x.name)])
    let name = base
    for (let i = 2; taken.has(name); i++) name = `${base}-${i}`
    const r = await host.startDevice(a, name)
    if (!r.ok) return notify(`${a.name} couldn’t start: ${r.why}`)
    onStarted(name) // and its place on the page is there at once: it says how far it is
  }
  const onKey = (e: React.KeyboardEvent) => {
    if (e.key === 'ArrowDown') {
      e.preventDefault()
      setAt((i) => Math.min(shown.length - 1, i + 1))
    } else if (e.key === 'ArrowUp') {
      e.preventDefault()
      setAt((i) => Math.max(0, i - 1))
    } else if (e.key === 'Enter' && shown[at]) {
      e.preventDefault()
      start(shown[at].a)
    }
  }
  return (
    <Popover.Root open={open} onOpenChange={setOpen}>
      <Popover.Trigger asChild>
        <button className={cx('press h-11 rounded-full px-5 text-say outline-none', strong ? 'bg-fg text-bg' : 'line-surface text-fg')}>Start an app</button>
      </Popover.Trigger>
      <Popover.Portal>
        <Popover.Content align="center" sideOffset={10} collisionPadding={12} className="menu line-surface z-50 w-[320px] max-w-[calc(100vw-24px)] overflow-hidden rounded-[22px]">
          <input
            autoFocus={!matchMedia('(pointer: coarse)').matches} // under a finger the list comes first, not the keyboard
            value={q}
            onChange={(e) => setQ(e.target.value)}
            onKeyDown={onKey}
            placeholder="Find an app"
            aria-label="Find an app to start"
            className="h-12 w-full bg-transparent px-5 text-say text-fg outline-none placeholder:text-fg-3 pointer-coarse:text-[16px]"
          />
          <div role="listbox" aria-label="Installed apps" className="max-h-[min(320px,46vh)] overflow-y-auto px-2 pb-2">
            {shown.length ? (
              shown.map(({ a, group }, i) => (
                <div key={group + a.up}>
                  {group && group !== shown[i - 1]?.group ? <div className="px-3 pt-3 pb-1 text-meta text-fg-2">{group}</div> : null}
                  <button
                    role="option"
                    aria-selected={i === at}
                    ref={i === at ? (el) => el?.scrollIntoView({ block: 'nearest' }) : undefined}
                    onPointerMove={() => setAt(i)}
                    onClick={() => start(a)}
                    className={cx('flex h-9 w-full items-center justify-between gap-3 rounded-[14px] px-3 text-left text-say text-fg outline-none pointer-coarse:h-12', i === at && 'bg-tint')}
                  >
                    <span className="truncate">{a.name}</span>
                    {a.up.toLowerCase() !== a.name.toLowerCase() || twins.has(a.name) ? <span className="truncate-fade min-w-0 text-meta text-fg-2">{a.up}</span> : null}
                  </button>
                </div>
              ))
            ) : (
              <div className="px-3 py-2 text-say text-fg-2">No app by that name</div>
            )}
          </div>
        </Popover.Content>
      </Popover.Portal>
    </Popover.Root>
  )
}
