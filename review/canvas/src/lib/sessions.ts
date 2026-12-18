// Which device session each name serves, and who hears that it is another one now: a tile drawn from the last session's scene
// must start over, not keep drawing it over the new session's device.

export class Sessions {
  private of = new Map<string, string | null>()
  private subs = new Map<string, Set<() => void>>()

  /** the name serves this session now; true when that is a change. Those listening hear it when a known session is replaced,
   *  not when a name is first seen: a tile's feed is that first session's from its start */
  serve(name: string, session: string | null): boolean {
    const was = this.of.has(name) ? this.of.get(name)! : null
    if (this.of.has(name) && was === session) return false
    this.of.set(name, session)
    if (was !== null) for (const fn of this.subs.get(name) || []) fn()
    return true
  }

  onChange(name: string, fn: () => void): () => void {
    let set = this.subs.get(name)
    if (!set) this.subs.set(name, (set = new Set()))
    set.add(fn)
    return () => set!.delete(fn)
  }
}

/** runs start now, and again each time the name serves another session, stopping the last run first; what it returns stops
 *  it all. A tile's scene starts this way, so its renderer and feed never outlive the session they draw. */
export function perSession(onChange: (fn: () => void) => () => void, start: () => () => void): () => void {
  let stop = start()
  const off = onChange(() => {
    stop()
    stop = start()
  })
  return () => {
    off()
    stop()
  }
}
