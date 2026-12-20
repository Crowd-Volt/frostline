// measure.mjs [--json]: a person's clicks and keys in a real browser, to the pixels that answer them. Run it under rig.sh.
// Reads the stamps the stand-in device draws (device.py): when each picture was drawn, and the taps and keys in it.
import { createRequire } from 'node:module'
// PLAYWRIGHT_MODULES is the node_modules folder that holds playwright-core; there is no default
function need(name) {
  const value = process.env[name]
  if (!value) {
    console.error(`${name} is not set: the node_modules folder that holds playwright-core`)
    process.exit(2)
  }
  return value
}
const { chromium } = createRequire(need('PLAYWRIGHT_MODULES'))('playwright-core')
const TAPS = Number(process.env.LINK_TAPS || 20), KEYS = Number(process.env.LINK_KEYS || 12)
const sleep = (ms) => new Promise((f) => setTimeout(f, ms))
const browser = await chromium.launch({ executablePath: process.env.CHROME || '/usr/bin/google-chrome', args: ['--no-sandbox'] })
const page = await browser.newPage({ viewport: { width: 1440, height: 900 }, bypassCSP: true })
page.setDefaultTimeout(120000)
const t0 = Date.now()
for (let i = 0; ; i++) try { await page.goto(process.env.LINK_URL, { timeout: 120000, waitUntil: 'commit' }); break } catch (e) { if (i > 3) throw e; await sleep(1000) }
// every animation frame: the stamps on the largest canvas, and the time
await page.waitForFunction(() => [...document.querySelectorAll('canvas')].some((c) => c.getBoundingClientRect().width > 200 && c.width > 100 && getComputedStyle(c).opacity === '1'), null, { timeout: 180000 })
const first = Date.now() - t0
await page.evaluate(() => {
  const s = document.createElement('canvas'); s.width = 402; s.height = 100
  const x = s.getContext('2d', { willReadFrequently: true })
  window.seen = []
  const read = (f, y) => { let v = 0; for (let i = 0; i < 12; i++) if (f[((y + 15) * 402 + 20 + i * 30 + 15) * 4] > 127) v |= 1 << i; return v }
  const tick = () => {
    const c = [...document.querySelectorAll('canvas')].sort((a, b) => b.getBoundingClientRect().width - a.getBoundingClientRect().width)[0]
    if (c && c.width > 100) {
      x.drawImage(c, 0, 0, c.width, (c.height * 100) / 874, 0, 0, 402, 100)
      const f = x.getImageData(0, 0, 402, 100).data
      const now = Date.now(), at = read(f, 8) * 4096 + read(f, 38), both = read(f, 68), taps = both >> 6, keys = both & 63, last = window.seen[window.seen.length - 1]
      if (!last || last.at !== at || last.taps !== taps || last.keys !== keys) window.seen.push({ now, at, taps, keys, age: ((now & 0xffffff) - at) & 0xffffff, w: c.width })
    }
    requestAnimationFrame(tick)
  }
  tick()
})
const big = async () => { let best; for (const c of await page.locator('canvas').all()) { const b = await c.boundingBox(); if (b && (!best || b.width > best.width)) best = b } return best }
const last = () => page.evaluate(() => window.seen[window.seen.length - 1])
const until = async (field, value, ms) => { const end = Date.now() + ms; while (Date.now() < end) { const r = await page.evaluate(([f, v]) => window.seen.find((s) => s[f] >= v), [field, value]); if (r) return r.now; await sleep(20) } return null }
const out = { first_picture_ms: first, tap_ms: [], key_ms: [], age_ms: [], local_ms: [] }
const b = await big(), at = (x, y) => [b.x + (x * b.width) / 402, b.y + (y * b.height) / 874]
if (process.env.LINK_SCROLL === '1') {
  await sleep(Number(process.env.LINK_WATCH_MS || 30000))
} else {
  for (let i = 0; i < TAPS; i++) {
    const was = (await last()).taps, t = Date.now()
    await page.mouse.click(...at(200, 500))
    const seen = await until('taps', was + 1, 30000)
    out.tap_ms.push(seen ? seen - t : 30000)
    await sleep(700 + Math.random() * 600)
  }
  for (let i = 0; i < KEYS; i++) {
    const was = (await last()).keys, t = Date.now()
    await page.keyboard.press('abcdefgh'[i % 8])
    const seen = await until('keys', was + 1, 30000)
    out.key_ms.push(seen ? seen - t : 30000)
    await sleep(300 + Math.random() * 300)
  }
}
const seen = await page.evaluate(() => window.seen)
// the age of what is on the screen, sampled every 50 ms: each picture's, growing until the next one replaces it, while there was a
// newer one to show (a still screen's picture is not old)
const pics = seen.filter((s) => s.age < 4e6)
for (let i = 0; i + 1 < pics.length; i++) if (process.env.LINK_SCROLL === '1') for (let t = pics[i].now; t < pics[i + 1].now; t += 50) out.age_ms.push(pics[i].age + t - pics[i].now)
else out.age_ms.push(pics[i].age)
const q = (a, p) => { const s = [...a].sort((x, y) => x - y); return s.length ? Math.round(s[Math.max(0, Math.ceil(p * s.length) - 1)]) : null }
const sum = (a) => ({ n: a.length, p50: q(a, 0.5), p95: q(a, 0.95), max: q(a, 1) })
console.log(JSON.stringify({ first_picture_ms: first, tap: sum(out.tap_ms), key: sum(out.key_ms), age: sum(out.age_ms), pictures: pics.length, per_s: pics.length > 1 ? +(1000 * pics.length / (pics[pics.length - 1].now - pics[0].now)).toFixed(1) : 0, taps: out.tap_ms, keys: out.key_ms, ages: out.age_ms.map(Math.round), widths: [...new Set(pics.map((p) => p.w))] }))
await browser.close()
