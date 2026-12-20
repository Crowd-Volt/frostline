// smoke.mjs: the page's end-to-end smoke in a real browser, run under rig.sh (LINK_UPSTREAM: a real live.py --scene, e.g. on a lab
// over `ssh -L`). RUNS cold browsers, one after
// the other: each loads the page, has the wasm it got checked by sha256 (EXPECT_WASM), waits for the drawn scene, takes the device,
// scrolls it (WARM + N drags), checks the scene still draws and cuts (the cut share is device frames: glass and what the drawer does not
// draw), gives it back, and saves a screenshot. Prints one JSON line per run and a SMOKE PASS|FAIL line. Any page error fails it.
import { createRequire } from 'node:module'
import { createHash } from 'node:crypto'
import { gunzipSync } from 'node:zlib'
import { writeFileSync } from 'node:fs'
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
const sleep = (ms) => new Promise((f) => setTimeout(f, ms))
const URL_ = process.env.LINK_URL + '&probe=1&scene=1', NAME = process.env.NAME || 'x', RUNS = Number(process.env.RUNS || 3)
const N = Number(process.env.N || 2), WARM = Number(process.env.WARM || 2), WANT = process.env.EXPECT_WASM, SHOTS = process.env.SHOTS || '.'
const fails = [], NEED_SCENE = process.env.NEED_SCENE !== '0'

const wholeWasm = (g) => {
  if (g.some((x) => x.path.endsWith('/canvaskit.wasm') && x.status === 200)) return true
  const gz = g.filter((x) => x.status === 206 && x.range); if (!gz.length) return false
  const total = Number(/\/(\d+)/.exec(gz[0].range)[1]); let have = 0
  for (const x of gz) { const m = /bytes (\d+)-(\d+)/.exec(x.range); if (m) have += Number(m[2]) - Number(m[1]) + 1 }
  return have >= total
}
const one = async (run) => {
  const b = await chromium.launch({ executablePath: process.env.CHROME || '/usr/bin/google-chrome', args: ['--no-sandbox'] })
  const ctx = await b.newContext({ viewport: { width: 1440, height: 1000 }, bypassCSP: true })
  const p = await ctx.newPage()
  p.setDefaultTimeout(180000)
  const errors = [], ck = [], r = { run, name: NAME }
  p.on('pageerror', (e) => errors.push(String(e).slice(0, 200)))
  p.on('console', (m) => { if (m.type() === 'error') errors.push('console: ' + m.text().slice(0, 200)) })
  const t0 = Date.now()
  ctx.on('response', async (res) => {
    const u = new URL(res.url())
    if (!u.pathname.includes('/canvaskit/')) return
    const at = Date.now() - t0
    try { const body = await res.body(); ck.push({ path: u.pathname, status: res.status(), range: res.headers()['content-range'] || '', bytes: body.length, body, at }) }
    catch (e) { ck.push({ path: u.pathname, status: res.status(), bytes: -1, at, err: String(e).slice(0, 80) }) }
  })
  await p.goto(URL_, { timeout: 180000, waitUntil: 'commit' })
  await p.waitForFunction(() => [...document.querySelectorAll('canvas')].some((c) => c.getBoundingClientRect().width > 200 && c.width > 300 && getComputedStyle(c).opacity === '1'), null, { timeout: 180000, polling: 250 })
  r.first_picture_ms = Date.now() - t0
  if (NEED_SCENE) { await p.waitForFunction(() => globalThis.frostlineScene && globalThis.frostlineScene.stats().mode === 'scene', null, { timeout: 180000, polling: 250 }); r.scene_ms = Date.now() - t0 }
  else { // CanvasKit loads before any scene: wait for its wasm to have come whole (the page's own ranges) or 180 s
    const end = Date.now() + 180000
    while (Date.now() < end) { const g = ck.filter((x) => x.path.includes('canvaskit.wasm')); if (g.length && wholeWasm(g)) break; await sleep(250) }
  }
  await sleep(3000)
  const s0 = await p.evaluate(() => globalThis.frostlineScene ? globalThis.frostlineScene.stats() : { mode: 'none', drawn: 0, cut: 0, missing: 0 })
  r.mode = s0.mode; r.drawn = +s0.drawn.toFixed(3); r.cut = +s0.cut.toFixed(3); r.missing = +s0.missing.toFixed(3)
  // the wasm it got: canvaskit.wasm whole, or canvaskit.wasm.gz in ranges, put together by their starts
  const wasm = ck.filter((x) => x.path.endsWith('/canvaskit.wasm') && x.status === 200)
  const gz = ck.filter((x) => x.path.endsWith('/canvaskit.wasm.gz') && x.status === 206 && x.body)
  let bytes = null
  const pieces = new Map()   // /canvaskit/<pin12>/<n>.gz: the pieces, by n (a repeat ask is the same bytes)
  for (const x of ck) { const m = /^\/canvaskit\/[0-9a-f]{12}\/(\d+)\.gz$/.exec(x.path); if (m && x.status === 200 && x.body) pieces.set(Number(m[1]), x.body) }
  if (wasm.length) bytes = wasm[0].body
  else if (pieces.size) {
    const n = Math.max(...pieces.keys()) + 1
    if (pieces.size === n) { try { bytes = gunzipSync(Buffer.concat([...Array(n).keys()].map((i) => pieces.get(i)))) } catch (e) { r.wasm_note = 'pieces did not inflate: ' + e.code } }
    else r.wasm_note = `${pieces.size} of ${n} pieces in`
  } else if (gz.length) {
    const parts = new Map()
    for (const x of gz) { const m = /bytes (\d+)-(\d+)\/(\d+)/.exec(x.range); if (m) parts.set(Number(m[1]), x.body) }
    const total = Number(/\/(\d+)/.exec(gz[0].range)[1]), buf = Buffer.alloc(total)
    for (const [a, body] of parts) body.copy(buf, a)
    try { bytes = gunzipSync(buf) } catch (e) { r.wasm_note = 'ranges not all in: ' + e.code }   // a lossy round may end before
  }
  r.wasm_sha256 = bytes ? createHash('sha256').update(bytes).digest('hex') : null
  r.wasm_bytes = bytes ? bytes.length : null
  r.ck_wire_bytes = ck.reduce((n, x) => n + Math.max(0, x.bytes), 0)
  r.ck_requests = ck.length
  r.ck_first_ms = ck.length ? Math.min(...ck.map((x) => x.at)) : null
  r.ck_last_ms = ck.length ? Math.max(...ck.map((x) => x.at)) : null
  if (WANT && r.wasm_sha256 !== WANT) fails.push(`run ${run}: wasm ${r.wasm_sha256} is not ${WANT}`)
  if (NEED_SCENE && !(r.drawn > 0)) fails.push(`run ${run}: nothing drawn`)
  if (NEED_SCENE && !(r.cut > 0)) fails.push(`run ${run}: nothing cut from device frames`)
  if (NEED_SCENE && !r.wasm_sha256) fails.push(`run ${run}: no whole wasm came`)
  // take the device and scroll it
  const big = async () => { let best; for (const c of await p.locator('canvas').all()) { const q = await c.boundingBox(); if (q && (!best || q.width > best.width)) best = q } return best }
  let box = await big()
  if (!(await p.locator('[data-device-input]').count())) { await p.mouse.click(box.x + box.width / 2, box.y + 12); await sleep(2500); box = await big() }
  const at = (x, y) => [box.x + (x * box.width) / 402, box.y + (y * box.height) / 874]
  await p.mouse.click(...at(200, 14)); await sleep(3000); box = await big()
  const drags = []
  for (let n = 0; n < WARM + N; n++) {
    const up = n % 2 === 0, y0 = up ? 640 : 300, dist = up ? -300 : 300
    await p.mouse.move(...at(200, y0)); await sleep(300); await p.mouse.down()
    for (let i = 1; i <= 20; i++) { await p.mouse.move(...at(200, y0 + (dist * i) / 20)); await sleep(15) }
    await p.mouse.up(); await sleep(4000)
    const s = await p.evaluate(() => ({ ...(globalThis.frostlineLocal?.stats || {}) }))
    if (n >= WARM) drags.push({ local_ms: s.localAt ? Math.round(s.localAt - s.began) : -1, device_ms: s.deviceAt ? Math.round(s.deviceAt - s.began) : -1 })
  }
  r.drags = drags
  if (!drags.some((d) => d.device_ms >= 0)) fails.push(`run ${run}: the device never followed a drag`)
  const tBack = Date.now()   // while the device scrolls the tile shows frames; once it rests the scene is drawn again
  if (NEED_SCENE) await p.waitForFunction(() => globalThis.frostlineScene && globalThis.frostlineScene.stats().mode === 'scene', null, { timeout: Number(process.env.BACK_MS || 20000), polling: 250 }).catch(() => {})
  r.scene_back_ms = Date.now() - tBack
  const s1 = await p.evaluate(() => globalThis.frostlineScene ? globalThis.frostlineScene.stats() : { mode: 'none', drawn: 0, cut: 0 })
  r.after = { mode: s1.mode, drawn: +s1.drawn.toFixed(3), cut: +s1.cut.toFixed(3), pictures: s1.pictures }
  if (process.env.AFTER_REQUIRED !== '0' && NEED_SCENE && (s1.mode !== 'scene' || !(s1.drawn > 0))) fails.push(`run ${run}: no drawn scene after scrolling (${s1.mode})`)
  await p.screenshot({ path: `${SHOTS}/ck-${NAME}-${run}.png` })
  const give = p.getByRole('button', { name: /Give back/ })
  if (await give.count()) { await give.first().click(); await sleep(2000) }
  r.errors = errors
  if (errors.length) fails.push(`run ${run}: ${errors.length} page errors`)
  console.log(JSON.stringify(r))
  await b.close()
}
for (let i = 1; i <= RUNS; i++) await one(i)
console.log(fails.length ? 'SMOKE FAIL ' + fails.join('; ') : 'SMOKE PASS')
process.exit(fails.length ? 1 : 0)
