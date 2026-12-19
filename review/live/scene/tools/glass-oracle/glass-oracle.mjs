// The page's glass (glass.js: GlassPainter, the SkSL port of fg_render) against the device's own C model on the same inputs:
// each case's backdrop goes through runtime/arm-display/glass/glass_cpu.c (drv.c, built here with cc) and through the page in
// headless Chrome with the pinned CanvasKit; every pixel the glass can touch (its shadow box) is compared.
//   node review/live/scene/tools/glass-oracle/glass-oracle.mjs --canvaskit DIR [--cases FILE] [--out DIR] [--gpu swiftshader|gpu]
// Prints one line per case (pixels within 8/255, p90 / p99 / max of the largest channel difference) and exits 1 when a case has
// a pixel past 8/255. Tool only: CanvasKit is not in the repo (kit/fetch_canvaskit.py), so this is not a page test.
import { launch, serve, openPage } from '../browser.mjs';
import { readFileSync, writeFileSync, mkdtempSync, mkdirSync } from 'node:fs';
import { execFileSync } from 'node:child_process';
import { tmpdir } from 'node:os';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const HERE = dirname(fileURLToPath(import.meta.url));
const SCENE = resolve(HERE, '../..'), REPO = resolve(SCENE, '../../..'), GLASS = join(REPO, 'runtime/arm-display/glass');
const arg = (name, dflt) => { const i = process.argv.indexOf(name); return i > 0 ? process.argv[i + 1] : dflt; };
const kit = arg('--canvaskit');
if (!kit) { console.error('glass-oracle: --canvaskit DIR (canvaskit.js and canvaskit.wasm) is required'); process.exit(2); }
const cases = JSON.parse(readFileSync(arg('--cases', join(HERE, 'cases.json')), 'utf8'));
const out = arg('--out', null) || mkdtempSync(join(tmpdir(), 'glass-oracle-'));
mkdirSync(out, { recursive: true });
const W = 402, H = 360, TOL = 8;

execFileSync('cc', ['-std=gnu11', '-O2', '-w', '-I', join(REPO, 'runtime/arm-display'), '-I', GLASS, join(HERE, 'drv.c'),
  join(GLASS, 'glass_cpu.c'), '-o', join(out, 'drv'), '-lm']);

// a backdrop: a white page; 'mixed' adds dark text-like bars, a coloured block and a gradient
function backdrop(kind) {
  const b = new Uint8Array(W * H * 4);
  for (let y = 0; y < H; y++) for (let x = 0; x < W; x++) {
    let r = 255, g = 255, bl = 255;
    if (kind !== 'white') {
      if (y % 22 < 12 && (x * 7 + y * 3) % 97 < 70 && x > 12 && x < 390) { r = 20; g = 22; bl = 28; }
      if (x > 220 && x < 380 && y > 40 && y < 170) { r = 40 + (x - 220); g = 90 + (y - 40) / 2; bl = 200 - (x - 220) / 2; }
      if (y > 250) { const t = (y - 250) / 110; r = 255 * (1 - t) + 30 * t; g = 120; bl = 60 + 150 * t; }
    }
    const i = (y * W + x) * 4; b[i] = r; b[i + 1] = g; b[i + 2] = bl; b[i + 3] = 255;
  }
  return b;
}
// the luma level the device holds at rest: the region's mean Rec.709 luma, quantized down to 1/31 (glass.js lumaLevel)
function luma(b, reg) {
  let s = 0, n = 0;
  for (let y = Math.max(0, reg[1]); y < Math.min(H, reg[3]); y++) for (let x = Math.max(0, reg[0]); x < Math.min(W, reg[2]); x++) {
    const i = (y * W + x) * 4; s += (0.2126 * b[i] + 0.7152 * b[i + 1] + 0.0722 * b[i + 2]) / 255; n++;
  }
  return Math.floor(31 * s / n) / 31;
}
function params(c, L) {
  const g = c.g, m = g.mat, l = [`size ${W} ${H}`, `L ${L}`, `k ${c.k}`, `hh ${g.hh}`, `flat ${g.flat ? 1 : 0}`, `smooth ${g.smooth || 0}`];
  for (const s of g.shapes) l.push(`shape ${s.x} ${s.y} ${s.w} ${s.h} ${(s.radii || [0, 0, 0, 0]).join(' ')} ${s.cont ? 1 : 0}`);
  l.push(`pm ${m.black} ${m.white} ${m.sat} ${m.fill.join(' ')} ${m.blur} ${m.refr} ${m.inAmt} ${m.inH} ${m.shadow} ${m.shadowR} ${m.tone} ${m.clamp}`);
  if (g.lights) {
    const h = g.lights;
    l.push(`hl ${h.curvature} ` + ['key', 'fill'].map(n => { const q = h[n]; return [...q.color, q.height, q.angle, q.spread, q.amount,
      q.heightScale, q.heightOffset, q.spreadScale, q.spreadOffset].join(' '); }).join(' '));
  }
  if (g.M) l.push(`M ${g.M.join(' ')}`);
  if (g.cap) l.push(`cap ${g.cap.join(' ')}`);
  if (g.tint) l.push(`tint ${g.tint.op} ${g.tint.M.join(' ')}`);
  return l.join('\n') + '\n';
}

const { server, url } = await serve({ '/': SCENE, '/ck/': kit, '/o/': out, '/p/': HERE });
const { browser, close } = await launch({ gpu: arg('--gpu', 'swiftshader') });
let bad = 0;
try {
  const page = await openPage(browser, `${url}/p/page.html`);
  for (let i = 0; i < 100 && !(await page.evaluate('!!window.ready')); i++) await new Promise(r => setTimeout(r, 100));
  for (const c of cases) {
    const bd = backdrop(c.backdrop || 'mixed');
    writeFileSync(join(out, `${c.name}.in.rgba`), bd);
    const sh = c.g.shapes, m = 0.2 * c.g.hh * c.k;
    const reg = [Math.min(...sh.map(s => s.x)) - m, Math.min(...sh.map(s => s.y)) - m, Math.max(...sh.map(s => s.x + s.w)) + m,
      Math.max(...sh.map(s => s.y + s.h)) + m].map(Math.round);
    const L = luma(bd, reg);
    writeFileSync(join(out, `${c.name}.params`), params(c, L));
    execFileSync(join(out, 'drv'), [join(out, `${c.name}.params`), join(out, `${c.name}.in.rgba`), join(out, `${c.name}.dev.rgba`)]);
    c.g.clip = [0, 0, W, H];
    const r = await page.evaluate(`runCase(${JSON.stringify({ ...c, W, H, L, input: `/o/${c.name}.in.rgba` })})`);
    if (!r.ok) { console.log(`${c.name}: the page drew nothing`); bad++; continue; }
    const pg = Buffer.from(r.px, 'base64'), dev = readFileSync(join(out, `${c.name}.dev.rgba`));
    writeFileSync(join(out, `${c.name}.page.rgba`), pg);
    const [x0, y0, x1, y1] = r.shadowBox.map((v, j) => Math.max(0, Math.min(j % 2 ? H : W, v)));
    const d = []; let ok = 0;
    for (let y = y0; y < y1; y++) for (let x = x0; x < x1; x++) {
      const i = (y * W + x) * 4; let mx = 0;
      for (let k = 0; k < 3; k++) mx = Math.max(mx, Math.abs(pg[i + k] - dev[i + k]));
      d.push(mx); if (mx <= TOL) ok++;
    }
    d.sort((a, b) => a - b);
    const at = q => d[Math.min(d.length - 1, Math.floor(d.length * q))];
    if (ok < d.length) bad++;
    console.log(`${c.name.padEnd(16)} grid ${r.grid}  ${(100 * ok / d.length).toFixed(2)} % of ${d.length} px within ${TOL}/255  p90 ${at(0.9)}  p99 ${at(0.99)}  max ${d[d.length - 1]}`);
  }
  for (const l of page.logs) console.log('page:', l);
} finally { await close(); server.close(); }
console.log(bad ? `glass-oracle: ${bad} case(s) past ${TOL}/255 (${out})` : `glass-oracle: every case within ${TOL}/255 (${out})`);
process.exit(bad ? 1 : 0);
