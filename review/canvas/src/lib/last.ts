// The last picture of each phone, kept in this browser, so that a phone you open again stands there before anything of it has
// come over the link. It is the screen of somebody's app, and on a shared machine another account's server may one day answer on
// this address (lib/proof.ts): so it is written in a cipher only the link's own token opens, and goes with the token.
// @ts-expect-error plain JS, the page's SHA-256 where WebCrypto is missing
import { sha256Hex } from '../../../live/scene/sha256.js'

const AT = 'frostline.last'
const MOST = 6 // phones; the one seen longest ago goes first
const BIGGEST = 400_000 // bytes of one picture: localStorage has about 5 MB

export interface Last {
  name: string
  /** the app's name, as the line under the phone says it, and the name it is started by */
  app: string
  up: string
  /** the phone's screen as it stood: points, and how far the page turned its picture */
  w: number
  h: number
  turn: number
  /** it was open by itself, not one of several: the page opens on it again */
  alone: boolean
  /** ms of the clock when it was seen */
  at: number
}
/** as it is stored: what it is of is hidden as well, all but whose link's it is */
interface Kept {
  /** the first half of a hash of the token, so that another link's pictures are left alone */
  of: string
  salt: string
  what: string
  type: string
  data: string
}

const bytesOf = (s: string) => Uint8Array.from(s, (c) => c.charCodeAt(0) & 255)
const unhex = (h: string) => Uint8Array.from(h.match(/../g) || [], (x) => parseInt(x, 16))
const owner = (token: string) => sha256Hex(bytesOf('frostline-view last of ' + token)).slice(0, 16)

/** SHA-256 in counter mode over the token and a salt used once: the same call hides and shows */
export function veil(token: string, salt: string, data: Uint8Array): Uint8Array {
  const key = sha256Hex(bytesOf(`frostline-view last ${token} ${salt}`))
  const out = new Uint8Array(data.length)
  for (let at = 0; at < data.length; at += 32) {
    const pad = unhex(sha256Hex(bytesOf(`${key} ${at / 32}`)))
    for (let i = 0; i < 32 && at + i < data.length; i++) out[at + i] = data[at + i] ^ pad[i]
  }
  return out
}

function hide(token: string, salt: string, data: Uint8Array): string {
  const hidden = veil(token, salt, data)
  let text = ''
  for (let i = 0; i < hidden.length; i += 8192) text += String.fromCharCode(...hidden.subarray(i, i + 8192))
  return btoa(text)
}
const show = (token: string, salt: string, text: string) => veil(token, salt, bytesOf(atob(text)))

function all(): Kept[] {
  try {
    const got = JSON.parse(localStorage.getItem(AT) || '[]')
    return Array.isArray(got) ? got.filter((k) => k && ['of', 'salt', 'what', 'type', 'data'].every((f) => typeof k[f] === 'string')) : []
  } catch {
    return []
  }
}

function read(token: string, k: Kept): Last | null {
  try {
    const l = JSON.parse(new TextDecoder().decode(show(token, k.salt + 'w', k.what)))
    return typeof l?.name === 'string' && l.w > 0 && l.h > 0 ? l : null
  } catch {
    return null
  }
}

/** what is known of the phones this link saw, newest first */
export function lasts(token: string): (Last & { picture: () => Blob | null })[] {
  const of = owner(token)
  return all()
    .filter((k) => k.of === of)
    .flatMap((k) => {
      const l = read(token, k)
      if (!l) return []
      const picture = () => {
        try {
          return new Blob([show(token, k.salt, k.data) as BlobPart], { type: k.type })
        } catch {
          return null
        }
      }
      return [{ ...l, picture }]
    })
    .sort((a, b) => b.at - a.at)
}

export function keep(token: string, last: Last, type: string, data: Uint8Array) {
  if (!data.length || data.length > BIGGEST) return
  const of = owner(token)
  const salt = Array.from(crypto.getRandomValues(new Uint8Array(16)), (x) => x.toString(16).padStart(2, '0')).join('')
  const mine: Kept = { of, salt, type, what: hide(token, salt + 'w', new TextEncoder().encode(JSON.stringify(last))), data: hide(token, salt, data) }
  let rows = [mine, ...all().filter((k) => k.of !== of || read(token, k)?.name !== last.name)].slice(0, MOST)
  // no room, or a private window: fewer, then none. A phone without one opens on a plain screen
  for (; rows.length; rows = rows.slice(0, -1)) {
    try {
      return localStorage.setItem(AT, JSON.stringify(rows))
    } catch {
      /* one fewer */
    }
  }
}
