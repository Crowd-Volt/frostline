// How big the phones are. The overview never shrinks a phone below MIN_W (about half scale: an app's layout and its large
// text stay legible). Columns reflow with the window; past that the page scrolls and the next row peeks in.

import type { Orientation } from './contract'

export const ASPECT = 874 / 402
export const RADIUS = 55 / 402 // the screen corner of an iPhone 17, as a share of its width
export const MIN_W = 200
export const MAX_W = 300
export const MAX_W_MANY = 280
export const GAP_X = 32
export const HAND_MIN_W = 140 // on an iPhone two phones stand side by side: the list is for finding one, the open phone for reading it
export const HAND_GAP_X = 16
export const GAP_Y = 36
export const CAPTION = 48

/** how high a phone of a width is and how round, by its own screen in points (null: not known yet, an iPhone 17's). A phone that folds
 * changes its shape while you watch. */
export function shape(width: number, screen: { w: number; h: number } | null): { height: number; radius: number } {
  const { w, h } = screen || { w: 402, h: 874 }
  return { height: Math.round((width * h) / w), radius: Math.round((width * RADIUS * 402) / w) }
}

export interface Screen {
  w: number
  h: number
}

/** whether the lit screen is the inner one of a phone that folds. Its panel is taller than wide, but it is held on its side: the page
 * shows it a quarter turn clockwise, as the hand has it. The outer screen is 466 points wide, the inner one 669. */
export function onItsSide(posture: string | null | undefined, screen: Screen | null): boolean {
  return !!posture && !!screen && screen.w > 600
}

/** how far the page turns a panel's picture clockwise, so that what it shows is upright */
export type Turn = 0 | 90 | 180 | 270
const TURNS: Record<Orientation, Turn> = { 1: 0, 2: 180, 3: 270, 4: 90 }

/** the turn for an app that stands so on the panel (null: not known yet, as the phone is held) */
export function turnOf(stands: Orientation | null, onSide: boolean): Turn {
  return stands ? TURNS[stands] : onSide ? 90 : 0
}

/** the size of a screen as the page shows it */
export function shown(screen: Screen, turn: Turn): Screen {
  return turn % 180 ? { w: screen.h, h: screen.w } : screen
}

/** a place on the shown screen (0 to 1 from its left and its top) in the panel's own points, which is what the device takes */
export function panelPoint(left: number, top: number, screen: Screen, turn: Turn): { x: number; y: number } {
  const [x, y] = turn === 90 ? [top, 1 - left] : turn === 180 ? [1 - left, 1 - top] : turn === 270 ? [1 - top, left] : [left, top]
  return { x: x * screen.w, y: y * screen.h }
}

/** the other way round: a place in the panel's points in points of the shown screen */
export function shownPoint(x: number, y: number, screen: Screen, turn: Turn): { x: number; y: number } {
  return panelPoint(x / screen.w, y / screen.h, shown(screen, turn), ((360 - turn) % 360) as Turn)
}

export interface Grid {
  w: number
  cols: number
  rows: number
  scrolls: boolean
}

/** a page in the hand (an iPhone either way, a small tablet upright): there is no room for the session beside a phone, so an
 *  open phone has the screen to itself and the session waits behind one button */
export const inHand = (w: number, h: number) => w < 840 || h < 500

export const BAR = 48 // the row of buttons under an open phone, or the columns beside it when the page lies on its side
const EDGE = 8

/** the open phone in the hand: as large as the room allows, never above the device's own size at 1x. sideways: the buttons
 *  stand beside it, where the room is */
export function handSize(W: number, H: number, aspect = ASPECT, maxW = 402): { w: number; h: number; sideways: boolean } {
  const sideways = W > H
  const [roomW, roomH] = sideways ? [W - 2 * BAR, H - 4] : [W, H - BAR - EDGE]
  const w = Math.max(1, Math.min(maxW, Math.floor(roomW), Math.floor(roomH / aspect)))
  return { w, h: Math.round(w * aspect), sideways }
}

/** the phone width and columns for n devices in an area of width W and height H */
export function grid(n: number, W: number, H: number, aspect = ASPECT, minW = MIN_W, gapX = GAP_X, maxW = MAX_W): Grid {
  if (n <= 0) return { w: 0, cols: 0, rows: 0, scrolls: false }
  const cap = Math.min(maxW, n === 1 ? MAX_W : MAX_W_MANY)
  let best: Grid | null = null
  for (let rows = 1; rows <= n; rows++) {
    const cols = Math.ceil(n / rows)
    const byW = (W - (cols - 1) * gapX) / cols
    const byH = ((H - (rows - 1) * GAP_Y) / rows - CAPTION) / aspect
    const w = Math.floor(Math.min(byW, byH, cap))
    if (w >= minW && (!best || w > best.w)) best = { w, cols, rows, scrolls: false }
  }
  if (best) return best
  // they do not all fit at MIN_W: as many columns as fit at MIN_W or more, then scroll
  const cols = Math.max(1, Math.min(n, Math.floor((W + gapX) / (minW + gapX))))
  const w = Math.floor(Math.min(cap, (W - (cols - 1) * gapX) / cols))
  return { w, cols, rows: Math.ceil(n / cols), scrolls: true }
}

/** the focused phone: as tall as the window allows, never above the device's own size at 1x */
export function focusSize(W: number, H: number, aspect = ASPECT, maxW = 402): { w: number; h: number } {
  const h = Math.max(320, H)
  const w = Math.min(maxW, Math.floor(h / aspect), Math.floor(W))
  return { w, h: Math.round(w * aspect) }
}
