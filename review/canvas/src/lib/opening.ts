// What the opening (src/boot.ts) began and the page goes on with. See there.
import { type Last, lasts } from './last'
import { type Room, shape, stage } from './layout'
import { Proof } from './proof'

export const TOKEN_KEY = 'frostline.token' // sessionStorage: this tab only

export interface Opening {
  token: string
  proof: Proof
  /** the phone this page opens on, as far as is known before the host has answered: the link's, or the one seen last */
  device: string | null
  /** and what this browser knows of it */
  last: Last | null
  picture: ImageBitmap | null
  devices: Promise<Response> | null
  /** the stream of that phone: which (Host.wanted's words for it) and its answer */
  stream: { key: string; answer: Promise<Response>; abort: AbortController } | null
  /** a phone stands on the page already, before the page's own */
  drawn: boolean
}

declare global {
  // eslint-disable-next-line no-var
  var frostlineOpening: Opening | undefined
}

/** the token from the address (#t=), kept for the tab and taken out of the address bar */
export function takeToken(): string {
  const h = new URLSearchParams(location.hash.replace(/^#/, ''))
  const token = h.get('t') || ''
  if (!token) return sessionStorage.getItem(TOKEN_KEY) || ''
  sessionStorage.setItem(TOKEN_KEY, token)
  h.delete('t')
  const rest = h.toString()
  history.replaceState(null, '', location.pathname + location.search + (rest ? '#' + rest : ''))
  return token
}

/** the page as it is now, as lib/hooks.ts reads it */
export function room(): Required<Room> {
  const css = getComputedStyle(document.documentElement)
  const px = (side: string) => parseFloat(css.getPropertyValue('--safe-' + side)) || 0
  const { clientWidth: w, clientHeight: h } = document.documentElement
  return { w, h, safe: { t: px('t'), r: px('r'), b: px('b'), l: px('l') } }
}

/** one phone's stream, as Host.wanted names it: what an open phone asks for first */
export const streamKey = (name: string) => `${encodeURIComponent(name)}:calls%2Bframes`

export function begin() {
  if (/^\/r\//.test(location.pathname)) return // a change under review has a page of its own
  document.documentElement.classList.add('devices')
  document.querySelector('meta[name=viewport]')?.setAttribute('content', 'width=device-width, initial-scale=1, minimum-scale=1, viewport-fit=cover')
  const hash = new URLSearchParams(location.hash.replace(/^#/, ''))
  const token = takeToken()
  if (!token) return
  const proof = new Proof('', token)
  const known = lasts(token)
  const all = hash.has('all')
  // a link that names no phone opens on the one that was open last, if it was open by itself; the host's answer corrects it
  const device = hash.get('d') || (!all && known[0]?.alone ? known[0].name : null)
  const last = known.find((k) => k.name === device) || null
  const o: Opening = {
    token, proof, device, picture: null, stream: null, last,
    drawn: !all && (!!device || !known.length),
    devices: proof.request('/v1/devices', { cache: 'no-store' }),
  }
  o.devices?.catch(() => {}) // whoever reads it hears it
  if (device) ask(o, device)
  globalThis.frostlineOpening = o
  if (o.drawn) draw(o, last?.picture() ?? null)
}

function ask(o: Opening, device: string) {
  const key = streamKey(device)
  const abort = new AbortController()
  const answer = o.proof.request(`/v1/stream?d=${key}&tiles=1`, { signal: abort.signal, cache: 'no-store' })
  answer.catch(() => {})
  o.stream = { key, answer, abort }
}

/** the phone before the page's own: the same place, size and picture (components/Phone.tsx draws the same elements) */
function draw(o: Opening, blob: Blob | null) {
  const own = o.last && { w: o.last.w, h: o.last.h }
  const at = stage(room(), own)
  const box = document.createElement('div')
  box.id = 'opening'
  const { radius } = shape(at.w, own)
  box.style.cssText = `left:${at.x}px;top:${at.y}px;width:${at.w}px;height:${at.h}px;border-radius:${radius}px`
  if (at.body) {
    const body = document.createElement('i')
    body.className = 'phone-body'
    body.style.cssText = `inset:${-at.body}px;border-radius:${radius + at.body}px`
    box.append(body)
  }
  const screen = document.createElement('div')
  screen.className = 'phone-screen'
  screen.dataset.plate = ''
  box.append(screen)
  document.body.append(box)
  if (!blob || !o.last) return
  const turn = o.last.turn
  createImageBitmap(blob)
    .then((b) => {
      o.picture = b
      const c = document.createElement('canvas')
      c.width = b.width
      c.height = b.height
      c.dataset.last = ''
      c.style.cssText = panel(at.w, at.h, turn)
      c.getContext('2d')?.drawImage(b, 0, 0)
      screen.append(c)
    })
    .catch(() => {})
}

/** the panel's own picture, turned so that its app is upright, in a screen of w by h */
export function panel(w: number, h: number, turn: number): string {
  if (!turn) return `width:${w}px;height:${h}px`
  const [pw, ph] = turn === 180 ? [w, h] : [h, w]
  return `width:${pw}px;height:${ph}px;transform-origin:0 0;transform:translate(${turn === 270 ? 0 : w}px,${turn === 90 ? 0 : h}px) rotate(${turn}deg)`
}

/** the page's own phone stands there now */
export function handedOver() {
  document.getElementById('opening')?.remove()
}
