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
