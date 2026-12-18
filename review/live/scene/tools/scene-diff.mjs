#!/usr/bin/env node
// scene-diff: renders FLS1 fixtures in headless Chrome at each box frame's media time and prints the pixel diff
// (share of pixels whose largest channel differs by more than 8/255; the fidelity bar is < 1 %).
//
//   node review/live/scene/tools/scene-diff.mjs --canvaskit DIR [--gpu swiftshader|gpu] [--only rest|motion] [--no-frame]
//        [--heat OUTDIR] [--json] FIXTURE_DIR...
//   node ... --canvaskit DIR --offsets 00003.png,00004.png [--shifts -33,-17,0,17,33] [--around 3] FIXTURE_DIR
//        (is it the wrong picture or the wrong instant: the frame against the scene at shifted times, and against its neighbours)
// DIR holds canvaskit.js and canvaskit.wasm (canon/stack/kit/fetch_canvaskit.py). --no-frame: cut nodes get no frame
// pixels (what the drawer alone gets right).
// Exit status 0 when every frame is under --bar (default 1.0 %), 1 otherwise.
import { launch, serve, openPage } from './browser.mjs';
import { kitDir } from '../renderer.js';
import { writeFile, mkdir } from 'node:fs/promises';
import { resolve, basename, dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const args = process.argv.slice(2), opt = { gpu: 'swiftshader', bar: 1.0, heat: null, json: false, canvaskit: null, only: null, noFrame: false };
const dirs = [];
for (let i = 0; i < args.length; i++) {
  const a = args[i];
  if (a === '--gpu') opt.gpu = args[++i];
  else if (a === '--canvaskit') opt.canvaskit = resolve(args[++i]);
  else if (a === '--only') opt.only = args[++i];
  else if (a === '--no-frame') opt.noFrame = true;
  else if (a === '--lossless') opt.lossless = true;   // cut parts filled from the box frame itself, not a JPEG of it
  else if (a === '--unpremultiply') opt.unpremultiply = true;
  else if (a === '--renderer') opt.renderer = true;   // through renderer.js, fed as live.py feeds a tile   // the reference sent premultiplied colours (sheet-detent)
  else if (a === '--filter') opt.filter = args[++i].split(',');   // e.g. Linear,None (CanvasKit FilterMode, MipmapMode)
  else if (a === '--file') opt.file = args[++i];
  else if (a === '--as-reader') opt.asReader = true;   // a recording made before the reader's filter rules (fls1.js decodeMessage)
  else if (a === '--bar') opt.bar = Number(args[++i]);
  else if (a === '--heat') opt.heat = args[++i];
  else if (a === '--json') opt.json = true;
  else if (a === '--offsets') opt.offsets = args[++i].split(',');
  else if (a === '--census') opt.census = true;   // per frame and node: the diff pixels and cut cells (sv.census), as JSON
  else if (a === '--ring') opt.ring = [Number(args[++i].split(':')[0]), args[i].split(':').slice(1).join(':')];   // census: px:test(n), a shadow's reach
  else if (a === '--shifts') opt.shifts = args[++i].split(',').map(Number);
  else if (a === '--around') opt.around = Number(args[++i]);
  else dirs.push(resolve(a));
}
if (!dirs.length || !opt.canvaskit) { console.error('usage: scene-diff.mjs --canvaskit DIR [options] FIXTURE_DIR...'); process.exit(2); }
const here = dirname(fileURLToPath(import.meta.url));
const mounts = { '/': join(here, '..'), '/tools/': here, '/ck/': opt.canvaskit };
for (const name of ['canvaskit.js', 'canvaskit.wasm']) mounts[kitDir('/ck/', name)] = opt.canvaskit;   // the renderer's URLs: under the pins
dirs.forEach((d, i) => { mounts[`/fx${i}/`] = d; });
const { server, url } = await serve(mounts);
const { browser, close } = await launch({ gpu: opt.gpu });
let worst = 0, failed = false;
try {
  const page = await openPage(browser, `${url}/tools/harness.html`);
  for (let k = 0; k < 100 && !(await page.evaluate('!!window.svReady')); k++) await new Promise(r => setTimeout(r, 50));
  const results = {};
  for (let i = 0; i < dirs.length; i++) {
    if (opt.census) {
      results[dirs[i]] = await page.evaluate(`sv.census('/fx${i}/', ${JSON.stringify({ only: opt.only, asReader: !!opt.asReader, ring: opt.ring })})`);
      continue;
    }
    if (opt.offsets) {
      const rows = await page.evaluate(`sv.offsets('/fx${i}/', ${JSON.stringify(opt.offsets)}, ${JSON.stringify(opt.shifts || [-33, -17, -8, 0, 8, 17, 33])}, ${opt.around ?? 3}, ${JSON.stringify({ asReader: !!opt.asReader })})`);
      results[dirs[i]] = rows;
      const best = (v, j) => v.filter(x => x[j + 1] >= 0.95).reduce((a, b) => (b[j] < a[j] ? b : a));   // over at least 95 % of what the frame's own scene draws
      for (const r of opt.json ? [] : rows) {
        const b = best(r.time, 1), n = best(r.near, 2), own = r.near.find(x => x[0] === 0);
        console.log(`${basename(dirs[i])}  ${r.file}  own ${own[2].toFixed(3)} %  best shift ${b[0]} ms ${b[1].toFixed(3)} %  best box frame ${n[0]} (${n[1]} ms) ${n[2].toFixed(3)} %`);
      }
      continue;
    }
    const o = JSON.stringify({ heat: !!opt.heat, only: opt.only, noFrame: opt.noFrame, lossless: !!opt.lossless, filter: opt.filter, file: opt.file, unpremultiply: !!opt.unpremultiply, asReader: !!opt.asReader });
    if (opt.renderer) {
      const rows = await page.evaluate(`sv.live('/fx${i}/', ${o})`);
      results[dirs[i]] = rows;
      for (const r of rows) {
        worst = Math.max(worst, r.pct);
        if (r.pct >= opt.bar || r.mode !== 'scene' || r.errors) failed = true;
        if (opt.heat) {
          const out = join(opt.heat, basename(dirs[i]));
          await mkdir(out, { recursive: true });
          const name = basename(r.file, '.png');
          await writeFile(join(out, `${name}.heat.png`), Buffer.from(r.heat.split(',')[1], 'base64'));
          await writeFile(join(out, `${name}.view.png`), Buffer.from(r.view.split(',')[1], 'base64'));
          delete r.heat; delete r.view;
        }
        if (!opt.json) console.log(`${basename(dirs[i])}  ${basename(r.file)} ${r.label}  renderer ${r.pct.toFixed(3)} %  mode ${r.mode}` +
          `  badge "${r.badge}"  errors ${r.errors}`);
      }
      continue;
    }
    const rows = await page.evaluate(`sv.diff('/fx${i}/', ${o})`);
    results[dirs[i]] = rows;
    for (const r of rows) {
      worst = Math.max(worst, r.pct);
      if (r.pct >= opt.bar) failed = true;
      if (opt.heat) {
        const out = join(opt.heat, basename(dirs[i]));
        await mkdir(out, { recursive: true });
        const name = basename(r.file, '.png');
        await writeFile(join(out, `${name}.heat.png`), Buffer.from(r.heat.split(',')[1], 'base64'));
        await writeFile(join(out, `${name}.view.png`), Buffer.from(r.view.split(',')[1], 'base64'));
        delete r.heat; delete r.view;
      }
      if (!opt.json) {
        const uns = Object.entries(r.unsupported).map(([k, v]) => `${k} ${v}`).join(', ');
        console.log(`${basename(dirs[i])}  ${basename(r.file)} ${r.label}  ${r.pct.toFixed(3)} %  drawn-only ${r.drawnPct.toFixed(3)} %  whole ${r.wholePct.toFixed(3)} %` +
          `  drawn ${(100 * r.drawn).toFixed(1)} %  cut ${(100 * r.cut).toFixed(1)} %  mae ${r.mae.toFixed(2)}  ${r.ms.toFixed(1)} ms` +
          (r.errors ? `  errors ${r.errors}` : '') + (uns ? `  ${uns}` : ''));
      }
    }
  }
  if (opt.json) console.log(JSON.stringify(results, null, 1));
  else console.log(`worst ${worst.toFixed(3)} % (bar ${opt.bar} %): ${failed ? 'OVER' : 'UNDER'}`);
  if (page.logs.length) console.error(page.logs.join('\n'));
} finally {
  await close();
  server.close();
}
process.exit(failed ? 1 : 0);
