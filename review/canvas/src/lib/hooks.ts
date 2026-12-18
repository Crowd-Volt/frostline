import { useEffect, useState, useSyncExternalStore } from 'react'
import type { Kind } from './contract'
import type { Host } from './host'

export function useHost(host: Host): number {
  return useSyncExternalStore(host.subscribe, host.snapshot)
}

export function useWatch(host: Host, name: string | null, kinds: Kind[]) {
  const key = kinds.join('+')
  useEffect(() => {
    if (!name) return
    return host.watch(name, key.split('+') as Kind[])
  }, [host, name, key])
}

export function useViewport(): { w: number; h: number } {
  const [v, setV] = useState(() => ({ w: window.innerWidth, h: window.innerHeight }))
  useEffect(() => {
    const on = () => setV({ w: window.innerWidth, h: window.innerHeight })
    addEventListener('resize', on)
    return () => removeEventListener('resize', on)
  }, [])
  return v
}

/** the #d= part of the address: which device is in focus */
export function useHashDevice(): [string | null, (d: string | null, o?: { replace?: boolean }) => void] {
  const read = () => new URLSearchParams(location.hash.replace(/^#/, '')).get('d')
  const [d, setD] = useState<string | null>(read)
  useEffect(() => {
    const on = () => setD(read())
    addEventListener('hashchange', on)
    addEventListener('popstate', on)
    return () => {
      removeEventListener('hashchange', on)
      removeEventListener('popstate', on)
    }
  }, [])
  const set = (next: string | null, o?: { replace?: boolean }) => {
    const h = new URLSearchParams(location.hash.replace(/^#/, ''))
    if (next) h.set('d', next)
    else h.delete('d')
    const s = h.toString()
    // zooming in and out are places you can go back to; a device that went away is replaced, not kept
    const url = location.pathname + location.search + (s ? '#' + s : '')
    if (o?.replace) history.replaceState(null, '', url)
    else history.pushState(null, '', url)
    setD(next)
  }
  return [d, set]
}

export function useNow(ms: number): number {
  const [n, setN] = useState(() => Date.now())
  useEffect(() => {
    const t = setInterval(() => setN(Date.now()), ms)
    return () => clearInterval(t)
  }, [ms])
  return n
}
