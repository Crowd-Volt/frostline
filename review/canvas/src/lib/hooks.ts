import { useCallback, useEffect, useState, useSyncExternalStore } from 'react'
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

export interface Viewport {
  w: number
  h: number
  /** what the browser's phone keeps for its notch and its home bar (viewport-fit=cover) */
  safe: { t: number; r: number; b: number; l: number }
}

function viewport(): Viewport {
  const css = getComputedStyle(document.documentElement)
  const px = (side: string) => parseFloat(css.getPropertyValue('--safe-' + side)) || 0
  // the page's own size, not innerWidth: Safari counts that at whatever zoom the turn of a phone leaves for a moment
  const { clientWidth: w, clientHeight: h } = document.documentElement
  return { w, h, safe: { t: px('t'), r: px('r'), b: px('b'), l: px('l') } }
}

export function useViewport(): Viewport {
  const [v, setV] = useState(viewport)
  useEffect(() => {
    const on = () => setV(viewport())
    on()
    // a turned phone does not always tell its window (`resize`), but the page's root always has its new size
    const root = new ResizeObserver(on)
    root.observe(document.documentElement)
    addEventListener('resize', on)
    return () => {
      root.disconnect()
      removeEventListener('resize', on)
    }
  }, [])
  return v
}

/** how much of the page's foot the keyboard of the browser's own phone covers: the page itself does not get smaller for it */
export function useKeyboard(): number {
  const [h, setH] = useState(0)
  useEffect(() => {
    const v = window.visualViewport
    if (!v) return
    const on = () => {
      const covered = Math.round(window.innerHeight - v.height - v.offsetTop)
      setH(v.scale === 1 && covered > 60 ? covered : 0)
    }
    on()
    v.addEventListener('resize', on)
    v.addEventListener('scroll', on)
    return () => {
      v.removeEventListener('resize', on)
      v.removeEventListener('scroll', on)
    }
  }, [])
  return h
}

/** the address: which device is open (#d=), or that all of them are wanted (#all=1). Neither: the page chooses */
export function useHashDevice(): [string | null, boolean, (d: string | null, o?: { replace?: boolean }) => void] {
  const read = () => {
    const h = new URLSearchParams(location.hash.replace(/^#/, ''))
    return { d: h.get('d'), all: h.has('all') }
  }
  const [at, setAt] = useState(read)
  useEffect(() => {
    const on = () => setAt(read())
    addEventListener('hashchange', on)
    addEventListener('popstate', on)
    return () => {
      removeEventListener('hashchange', on)
      removeEventListener('popstate', on)
    }
  }, [])
  const set = useCallback((next: string | null, o?: { replace?: boolean }) => {
    const h = new URLSearchParams(location.hash.replace(/^#/, ''))
    h.delete('d')
    h.delete('all')
    if (next) h.set('d', next)
    else h.set('all', '1')
    // zooming in and out are places you can go back to; a device that went away is replaced, not kept
    const url = location.pathname + location.search + '#' + h.toString()
    if (o?.replace) history.replaceState(null, '', url)
    else history.pushState(null, '', url)
    setAt({ d: next, all: !next })
  }, [])
  return [at.d, at.all, set]
}

export function useNow(ms: number): number {
  const [n, setN] = useState(() => Date.now())
  useEffect(() => {
    const t = setInterval(() => setN(Date.now()), ms)
    return () => clearInterval(t)
  }, [ms])
  return n
}
