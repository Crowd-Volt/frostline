// How big the phones are. The overview never shrinks a phone below MIN_W (about half scale: an app's layout and its large
// text stay legible). Columns reflow with the window; past that the page scrolls and the next row peeks in.

export const ASPECT = 874 / 402
export const MIN_W = 200
export const MAX_W = 300
export const MAX_W_MANY = 280
export const GAP_X = 32
export const GAP_Y = 36
export const CAPTION = 48

export interface Grid {
  w: number
  cols: number
  rows: number
  scrolls: boolean
}

/** the phone width and columns for n devices in an area of width W and height H */
export function grid(n: number, W: number, H: number, aspect = ASPECT): Grid {
  if (n <= 0) return { w: 0, cols: 0, rows: 0, scrolls: false }
  const cap = n === 1 ? MAX_W : MAX_W_MANY
  let best: Grid | null = null
  for (let rows = 1; rows <= n; rows++) {
    const cols = Math.ceil(n / rows)
    const byW = (W - (cols - 1) * GAP_X) / cols
    const byH = ((H - (rows - 1) * GAP_Y) / rows - CAPTION) / aspect
    const w = Math.floor(Math.min(byW, byH, cap))
    if (w >= MIN_W && (!best || w > best.w)) best = { w, cols, rows, scrolls: false }
  }
  if (best) return best
  // they do not all fit at MIN_W: as many columns as fit at MIN_W or more, then scroll
  const cols = Math.max(1, Math.min(n, Math.floor((W + GAP_X) / (MIN_W + GAP_X))))
  const w = Math.floor(Math.min(cap, (W - (cols - 1) * GAP_X) / cols))
  return { w, cols, rows: Math.ceil(n / cols), scrolls: true }
}

/** the focused phone: as tall as the window allows, never above the device's own size at 1x */
export function focusSize(W: number, H: number, aspect = ASPECT, maxW = 402): { w: number; h: number } {
  const h = Math.max(320, H)
  const w = Math.min(maxW, Math.floor(h / aspect), Math.floor(W))
  return { w, h: Math.round(w * aspect) }
}
