// A page whose code or styles were lost on their way (a phone that went from Wi-Fi to its carrier, a tunnel) stays as it is for
// good: a browser asks for a page's own files once. Its opening listens for that, and opens the page again as soon as the file
// can be had, which then comes from the browser's cache.

const AGAIN_MS = 1000

interface File {
  tagName?: string
  rel?: string
  src?: string
  href?: string
}

/** the file an error on the page is about, when the page cannot be without it. A preload that fails is asked for again by the code */
export function needed(f: File | null): string | null {
  if (f?.tagName === 'SCRIPT') return f.src || null
  return f?.tagName === 'LINK' && f.rel === 'stylesheet' ? f.href || null : null
}

/** the page opens again this often in a row, and no more: a file that is gone for good would have it do so for ever */
const MOST = 3
const ROW_MS = 30_000 // so long after the last time it is another row

/** whether the page may open again at now, and what to keep of it. kept: what was kept the last time */
export function another(kept: string | null, now: number): string | null {
  const [n, at] = (kept || '0 0').split(' ').map(Number)
  const before = now - at < ROW_MS ? n : 0
  return before < MOST ? `${before + 1} ${now}` : null
}

/** ask for file until an answer comes, then open the page again, once however many files were lost. An answer that is no file
 *  (the server was updated in between, and has others) is one too: the page then comes with the new names */
export function comeBack(on: Pick<EventTarget, 'addEventListener'>, ask: (file: string) => Promise<unknown>, open: () => void, wait = AGAIN_MS) {
  let lost = false
  on.addEventListener('error', (e) => {
    const file = needed(e.target as File | null)
    if (!file || lost) return
    lost = true
    const look = () => ask(file).then(open, () => setTimeout(look, wait))
    setTimeout(look, wait)
  }, true)
}

/** what stands where the line would, when opening again did not help. In styles of its own: the page's may be what is missing */
export function sayLost() {
  const p = document.createElement('p')
  p.setAttribute('role', 'alert')
  p.textContent = 'This page didn’t load completely. Reload it, or restart frostline view on your machine.'
  p.style.cssText = 'position:fixed;z-index:99;left:50%;bottom:calc(10px + var(--safe-b));transform:translateX(-50%);box-sizing:border-box;width:max-content;max-width:min(calc(100vw - 24px),380px);margin:0;padding:12px 20px;border-radius:22px;background:Canvas;color:CanvasText;box-shadow:var(--cast);font:500 14px/20px system-ui,sans-serif;text-wrap:balance'
  document.body.append(p)
}
