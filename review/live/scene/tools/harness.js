// The drawer's measuring harness (tools only, never served by live.py): renders a recorded trace with CanvasKit at each box
// frame's media time and diffs it against the box frame. scene-diff.mjs drives it through window.sv.

import { Budget } from '../budget.js';
import { compose } from '../compose.js';
import { Drawer, Images } from '../draw.js';
import { Trace } from './player.js';
import { diffRGBA, imageRGBA } from './diff.js';
import { TAG, TRACE_MAGIC } from '../fls1.js';
import { AS_READER, sceneRenderer } from '../renderer.js';

let CK = null, drawer = null;
async function kit() {
  if (!CK) {
    CK = await window.CanvasKitInit({ locateFile: f => '/ck/' + f });
    drawer = new Drawer(CK);
  }
  return CK;
}

async function bytes(url) {
  const r = await fetch(url);
  return r.ok ? new Uint8Array(await r.arrayBuffer()) : null;
}

// The box frame as the device's live frame would carry it (JPEG at q 0.7): what a cut node is filled from.
// lossless: the box frame's own PNG, so what is left is the drawer's and not the JPEG's.
async function frameJPEG(url, lossless = false) {
  if (lossless) return bytes(url);
  const bm = await createImageBitmap(await (await fetch(url)).blob());
  const c = new OffscreenCanvas(bm.width, bm.height);
  c.getContext('2d').drawImage(bm, 0, 0);
  return new Uint8Array(await (await c.convertToBlob({ type: 'image/jpeg', quality: 0.7 })).arrayBuffer());
}

async function renderAt(trace, t, images, w, h, scale) {
  const s = trace.sessionAt(t);
  const list = compose(s.scene, t, { scale, size: [w, h] });
  for (const [hash] of list.images) if (!images.arrived(hash)) { const b = await bytes(trace.imageUrl(hash)); if (b) images.put(hash, b); }
  const canvas = document.createElement('canvas');
  canvas.width = w; canvas.height = h;
  const surface = CK.MakeWebGLCanvasSurface(canvas, CK.ColorSpace.SRGB);
  if (!surface) throw new Error('no WebGL surface');
  const t0 = performance.now();
  const count = drawer.draw(surface.getCanvas(), list, images, [w, h], { budget: new Budget(Infinity),   // every image now
    snap: Object.assign(r => surface.makeImageSnapshot(r), { offscreen: (w2, h2) => surface.makeSurface({ width: w2, height: h2,
      alphaType: CK.AlphaType.Premul, colorType: CK.ColorType.RGBA_8888, colorSpace: CK.ColorSpace.SRGB }) }) });
  surface.flush();
  const ms = performance.now() - t0;
  const px = surface.getCanvas().readPixels(0, 0, { width: w, height: h, colorType: CK.ColorType.RGBA_8888,
    alphaType: CK.AlphaType.Unpremul, colorSpace: CK.ColorSpace.SRGB });
  const grid = drawer.grid, cols = drawer.cols;
  surface.delete();
  return { px, list, count, ms, grid, cols, errors: s.errors };
}

function toPNG(px, w, h) {
  const c = new OffscreenCanvas(w, h);
  c.getContext('2d').putImageData(new ImageData(new Uint8ClampedArray(px.buffer, px.byteOffset, px.length), w, h), 0, 0);
  return c.convertToBlob({ type: 'image/png' }).then(b => new Promise(r => { const f = new FileReader(); f.onload = () => r(f.result); f.readAsDataURL(b); }));
}

// A recorder that sent premultiplied colours where FLS1 says straight (sheet-detent's teal at 0.25): divide them back,
// to see what the drawer shows with the spec's colours. A check of the reference, never of the drawer.
function unpremultiply(v) {
  if (!v || typeof v !== 'object' || ArrayBuffer.isView(v)) return;
  if (Array.isArray(v)) { for (const x of v) unpremultiply(x); return; }
  if ('space' in v && 'r' in v && 'g' in v && 'b' in v && 'a' in v && v.a > 0 && v.a < 1) {
    v.r = Math.min(1, v.r / v.a); v.g = Math.min(1, v.g / v.a); v.b = Math.min(1, v.b / v.a);
    return;
  }
  for (const k in v) unpremultiply(v[k]);
}

// The trace file's framed messages as they are (length + message), in order: the bodies of `fls1` records.
async function frames(tr) {
  const b = await bytes(tr.base + (tr.meta.stream || 'stream.fls1'));
  let p = String.fromCharCode(...b.subarray(0, 8)) === TRACE_MAGIC ? 12 : 0;
  const out = [];
  while (p + 4 <= b.length) {
    const n = ((b[p] << 24) >>> 0) + (b[p + 1] << 16) + (b[p + 2] << 8) + b[p + 3];
    out.push(b.subarray(p, p + 4 + n));
    p += 4 + n;
  }
  return out;
}

// The tile's pixels as the page shows them: the picture, and the worker's drawing over it when it is shown.
function grab(el, w, h) {
  return new Promise(resolve => requestAnimationFrame(() => {
    const c = new OffscreenCanvas(w, h), g = c.getContext('2d', { willReadFrequently: true });
    for (const e of el.querySelectorAll('canvas')) if (e.style.visibility !== 'hidden') g.drawImage(e, 0, 0, w, h);
    resolve(g.getImageData(0, 0, w, h).data);
  }));
}

window.sv = {
  // The renderer a live tile uses, fed the trace as `frostline scene` and live.py send it (scene, fls1 and img records,
  // and the box frame as the frames source), against the box frame: the whole path a page takes, not the drawer alone.
  async live(dir, opts = {}) {
    const tr = await Trace.load(dir, { asReader: !!opts.asReader }), raw = await frames(tr);
    const rows = [];
    for (const b of tr.meta.box || []) {
      if (opts.only && b.label !== opts.only) continue;
      if (opts.file && !b.file.endsWith(opts.file)) continue;
      const url = tr.base + b.file, t = Math.max(b.render_media ?? b.media, tr.start);
      const box = await imageRGBA(url);
      const el = document.createElement('div');
      el.style.cssText = `width:${box.w}px;height:${box.h}px`;
      document.body.append(el);
      const r = sceneRenderer('fixture', { canvaskit: '/ck/', jitter: 0, [AS_READER]: !!opts.asReader });
      r.mount(el);
      r.accept({ source: 'scene', scene: 1, w: tr.size[0], h: tr.size[1] }, null);
      const used = new Set();
      for (const n of tr.sessionAt(t).scene.nodes.values()) if (n.contents && n.contents.hash) used.add(n.contents.hash);
      for (const h of used) { const png = await bytes(tr.imageUrl(h)); if (png) r.accept({ source: 'scene', img: h }, png); }
      for (let k = 0; k < tr.messages.length; k++) {
        const m = tr.messages[k];
        if (m.tag !== TAG.HELLO && m.media !== undefined && m.media > t) break;
        const head = { source: 'scene', fls1: k + 1, tag: m.tag };
        if (m.tag === TAG.SNAPSHOT) head.images = [...used];
        r.accept(head, raw[k]);
      }
      if (!opts.noFrame) r.accept({ source: 'frames', frame: 1 }, await frameJPEG(url, opts.lossless));
      const t0 = performance.now();
      while (performance.now() - t0 < 5000 && r.stats().mode !== 'scene') await new Promise(res => setTimeout(res, 20));
      // the scene's pixels, not the picture's: a slow machine sends the tile back to its pictures now and then
      let px = null;
      for (let k = 0; k < 100 && !px; k++) {
        await new Promise(res => setTimeout(res, 100));   // the frame it said so of is presented
        const n = r.stats().draws, got = await grab(el, box.w, box.h);
        if (r.stats().mode === 'scene' && n > 0 && el.querySelectorAll('canvas')[1]?.style.visibility === 'visible') px = got;
      }
      if (!px) throw new Error(`${b.file}: the tile never showed its scene: ${JSON.stringify(r.stats())}`);
      const d = diffRGBA(box.data, px, box.w, box.h);
      const st = r.stats();
      const row = { file: b.file, label: b.label, pct: d.pct, mae: d.mae, mode: st.mode, drawn: st.drawn, cut: st.cut + st.missing,
        badge: el.textContent, errors: st.errors };
      if (opts.heat) { row.heat = await toPNG(new Uint8Array(d.heat.buffer), box.w, box.h); row.view = await toPNG(px, box.w, box.h); }
      rows.push(row);
      r.unmount();
      el.remove();
    }
    return rows;
  },

  // Every box frame of the trace: the share of pixels over the bar, overall and on the drawn part only.
  async diff(dir, opts = {}) {
    await kit();
    if (opts.filter) { drawer.filter = CK.FilterMode[opts.filter[0]]; drawer.mipmap = CK.MipmapMode[opts.filter[1]]; }
    const tr = await Trace.load(dir, { asReader: !!opts.asReader });
    if (opts.unpremultiply) unpremultiply(tr.messages);
    const images = new Images(CK);
    const out = [];
    for (const b of tr.meta.box || []) {
      if (opts.only && b.label !== opts.only) continue;
      if (opts.file && !b.file.endsWith(opts.file)) continue;
      // a frame before the trace's first message shows its SNAPSHOT (the reference sets' pairing rule)
      const url = tr.base + b.file, t = Math.max(b.render_media ?? b.media, tr.start);
      const box = await imageRGBA(url);
      if (!opts.noFrame) images.setFrame(await frameJPEG(url, opts.lossless));
      const r = await renderAt(tr, t, images, box.w, box.h, box.w / tr.size[0]);
      const d = diffRGBA(box.data, r.px, box.w, box.h);
      // the drawn part alone: pixels whose counter cell is not cut
      let over = 0, n = 0, undrawn = 0;
      for (let y = 0; y < box.h; y++) for (let x = 0; x < box.w; x++) {
        if (r.grid[Math.floor(y / 4) * r.cols + Math.floor(x / 4)]) { undrawn++; continue; }
        const i = (y * box.w + x) * 4;
        n++;
        if (Math.max(Math.abs(box.data[i] - r.px[i]), Math.abs(box.data[i + 1] - r.px[i + 1]), Math.abs(box.data[i + 2] - r.px[i + 2])) > 8) over++;
      }
      // wholePct: the whole frame, a pixel the scene does not draw (cut or missing) counted as different
      const row = { file: b.file, label: b.label, media: t, pct: d.pct, mae: d.mae, max: d.max, drawnPct: n ? (100 * over) / n : 0,
        wholePct: (100 * (over + undrawn)) / (box.w * box.h),
        drawn: r.count.drawn, cut: r.count.cut, missing: r.count.missing, quads: r.count.quads, ms: r.ms, errors: r.errors,
        unsupported: r.list.stats.unsupported };
      if (opts.heat) { row.heat = await toPNG(new Uint8Array(d.heat.buffer), box.w, box.h); row.view = await toPNG(r.px, box.w, box.h); }
      out.push(row);
    }
    images.clear();
    return out;
  },

  // census (tools only): per frame, the pixels over 8/255 in drawn cells and the cut or missing cells, by the node last drawn
  // over each cell, with what each such node is
  async census(dir, opts = {}) {
    await kit();
    const tr = await Trace.load(dir, { asReader: !!opts.asReader });
    const images = new Images(CK), out = [];
    drawer.owner = true;
    const feat = n => {
      const c = n.contents;
      return { id: n.id, kind: n.kind, ctx: n.ctx, kids: n.kids.length, bounds: n.bounds && n.bounds.map(v => Math.round(v)),
        contents: c ? { type: c.type, format: c.format, w: c.w, h: c.h, gravity: c.gravity, scale: c.scale, rect: c.rect, center: c.center } : null,
        mask: !!n.mask, filters: n.filters ? n.filters.map(f => f.type ?? f.name ?? '?') : null, cf: n.compositingFilter || null,
        backdrop: !!n.backdrop, unsupported: n.unsupported || null, anims: [...n.anims.keys()].length, opacity: n.opacity,
        corner: n.cornerRadius || 0, shadow: !!n.shadow, tint: !!n.tint, background: !!n.background, border: !!n.border,
        keys: Object.keys(n).filter(k => n[k] != null && n[k] !== false && !['id', 'kind', 'ctx', 'kids', 'anims', 'skipped'].includes(k)) };
    };
    try {
      for (const b of tr.meta.box || []) {
        if (opts.only && b.label !== opts.only) continue;
        const url = tr.base + b.file, t = Math.max(b.render_media ?? b.media, tr.start);
        const box = await imageRGBA(url);
        images.setFrame(await frameJPEG(url, true));
        const r = await renderAt(tr, t, images, box.w, box.h, box.w / tr.size[0]);
        const og = drawer.ownerGrid, nodes = drawer.ownerNodes, cols = r.cols;
        const by = new Map(), get = k => { let e = by.get(k); if (!e) by.set(k, e = { over: 0, px: 0, cut: 0, missing: 0, softDark: 0, softLight: 0, hard: 0, ring: 0, ringDark: 0 }); return e; };
        // opts.ring: [px, test(node)]: pixels outside every matching node's box and within px of one (a shadow's reach)
        let ringMask = null;
        if (opts.ring) {
          const [reach, test] = [opts.ring[0], new Function('n', 'return ' + opts.ring[1])];
          const boxes = nodes.map((n, k) => test(n) && drawer.ownerBoxes[k]).filter(Boolean);
          ringMask = new Uint8Array(box.w * box.h);
          for (const [x0, y0, x1, y1] of boxes)
            for (let y = Math.max(0, Math.floor(y0 - reach)); y < Math.min(box.h, Math.ceil(y1 + reach)); y++)
              for (let x = Math.max(0, Math.floor(x0 - reach)); x < Math.min(box.w, Math.ceil(x1 + reach)); x++) ringMask[y * box.w + x] = 1;
          for (const [x0, y0, x1, y1] of boxes)
            for (let y = Math.max(0, Math.ceil(y0)); y < Math.min(box.h, Math.floor(y1)); y++)
              for (let x = Math.max(0, Math.ceil(x0)); x < Math.min(box.w, Math.floor(x1)); x++) ringMask[y * box.w + x] = 0;
        }
        let over = 0, n = 0;
        for (let y = 0; y < box.h; y++) for (let x = 0; x < box.w; x++) {
          const g = Math.floor(y / 4) * cols + Math.floor(x / 4), k = og ? og[g] : 0;
          const e = get(k);
          if (r.grid[g] === 1) { e.cut++; continue; }
          if (r.grid[g] === 2) { e.missing++; continue; }
          const i = (y * box.w + x) * 4;
          n++; e.px++;
          const dm = Math.max(Math.abs(box.data[i] - r.px[i]), Math.abs(box.data[i + 1] - r.px[i + 1]), Math.abs(box.data[i + 2] - r.px[i + 2]));
          if (dm > 8) {   // soft: at most 32/255 off (a shadow, an edge's coverage, a resampling); dark: the device is darker
            over++; e.over++;
            const dark = box.data[i] + box.data[i + 1] + box.data[i + 2] < r.px[i] + r.px[i + 1] + r.px[i + 2];
            if (dm > 32) e.hard++; else if (dark) e.softDark++; else e.softLight++;
            if (ringMask && ringMask[y * box.w + x]) { e.ring++; if (dark && dm <= 32) e.ringDark++; }
          }
        }
        const rows = [];
        for (const [k, e] of by) rows.push({ ...e, node: k ? feat(nodes[k - 1]) : null });
        out.push({ file: b.file, label: b.label, drawnPx: n, over, drawnPct: n ? 100 * over / n : 0,
          wholePct: 100 * (over + box.w * box.h - n) / (box.w * box.h), rows: rows.filter(x => x.over || x.cut || x.missing) });
      }
    } finally { drawer.owner = false; images.clear(); }
    return out;
  },

  // Is a bad frame the wrong picture or the wrong instant? The frame at index k against the scene at its time + each shift
  // (ms), and the scene at its own time against the box frames around it. Both over the drawn cells alone, no frame fill.
  async offsets(dir, files, shifts, around, opts = {}) {
    await kit();
    const tr = await Trace.load(dir, { asReader: !!opts.asReader }), images = new Images(CK), all = tr.meta.box || [], rows = [];
    // over the cells drawn in both r and mask (the frame's own scene), and the share of mask's drawn cells that is: a scene
    // that cuts more is not a better match
    const score = (box, r, mask) => {
      let over = 0, n = 0, all = 0;
      for (let y = 0; y < box.h; y++) for (let x = 0; x < box.w; x++) {
        const g = Math.floor(y / 4) * r.cols + Math.floor(x / 4);
        if (mask.grid[g]) continue;
        all++;
        if (r.grid[g]) continue;
        const i = (y * box.w + x) * 4;
        n++;
        if (Math.max(Math.abs(box.data[i] - r.px[i]), Math.abs(box.data[i + 1] - r.px[i + 1]), Math.abs(box.data[i + 2] - r.px[i + 2])) > 8) over++;
      }
      return [n ? (100 * over) / n : 100, all ? n / all : 0];
    };
    const timeOf = b => Math.max(b.render_media ?? b.media, tr.start);
    for (const f of files) {
      const k = all.findIndex(b => b.file.endsWith(f)), box = await imageRGBA(tr.base + all[k].file), t = timeOf(all[k]);
      const at = d => renderAt(tr, t + d / 1000, images, box.w, box.h, box.w / tr.size[0]);
      const time = [], near = [], own = await at(0);
      for (const d of shifts) time.push([d, ...score(box, d ? await at(d) : own, own)]);
      for (let n = -around; n <= around; n++) {
        const b = all[k + n];
        if (b) near.push([n, Math.round((timeOf(b) - t) * 1e4) / 10, ...score(n ? await imageRGBA(tr.base + b.file) : box, own, own)]);
      }
      rows.push({ file: f, t, time, near });
    }
    images.clear();
    return rows;
  },
};
window.svReady = true;
