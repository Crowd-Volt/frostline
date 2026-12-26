// A live tile's worker: Tile (tile.js) on the page's OffscreenCanvas. A classic worker, because CanvasKit's loader is a
// classic script (importScripts); its modules come by import(), so a vite build of the page needs
// worker.rollupOptions.output.inlineDynamicImports. renderer.js starts it, watches it, and ends it when it
// stops answering, so nothing here can hold up the page.

const modules = Promise.all([import('./tile.js'), import('./shown.js'), import('./scroll.js'), import('./fls1.js')]);
const kitStart = import('./kitinit.js');
postMessage({ t: 'up' });   // this script is here: the watchdog's START_MS was for its coming over the link
let tile = null, canvas = null, context = null;   // context: CanvasKit's own on the canvas, kept over a resize with its shader programs
const queue = [];   // messages that came before the modules loaded

const host = {
  frame: fn => (self.requestAnimationFrame ? self.requestAnimationFrame(fn) : setTimeout(fn, 16)),
  later: (fn, ms) => setTimeout(fn, ms),
  cancel: id => clearTimeout(id),
  now: () => performance.now(),
  state: stats => postMessage({ t: 'state', stats }),
  say: m => postMessage(m),
  surface(CK, w, h) {
    canvas.width = w; canvas.height = h;
    let s = null;
    const fresh = !context;
    try {
      context ??= CK.MakeWebGLContext(CK.GetWebGLContext(canvas));
      if (context) s = CK.MakeOnScreenGLSurface(context, w, h, CK.ColorSpace.SRGB);
    } catch { /* none here: the pictures stay */ }
    if (!s) return null;
    const gl = canvas.getContext('webgl2');   // the context CanvasKit made; null when it is WebGL 1
    let fence = null;
    return {
      canvas: s.getCanvas(), fresh,
      // a backdrop inside a group samples the surface, and glass its grid on GPU surfaces beside it (Drawer.draw's snap)
      snap: Object.assign(r => s.makeImageSnapshot(r), { offscreen: (w, h) => s.makeSurface({ width: w, height: h,
        alphaType: CK.AlphaType.Premul, colorType: CK.ColorType.RGBA_8888, colorSpace: CK.ColorSpace.SRGB }) }),
      flush() {
        s.flush();
        if (gl) { if (fence) gl.deleteSync(fence); fence = gl.fenceSync(gl.SYNC_GPU_COMMANDS_COMPLETE, 0); gl.flush(); }
      },
      // whether the GPU is through with the last flush. Without it the time of a draw is only the time to ask for it, and
      // draws pile up in a GPU the whole page shares.
      done() {
        if (!fence) return true;
        const r = gl.clientWaitSync(fence, 0, 0);
        if (r === gl.TIMEOUT_EXPIRED) return false;
        gl.deleteSync(fence); fence = null;
        return true;
      },
      delete() { if (fence) gl.deleteSync(fence); s.delete(); },
    };
  },
};

async function kit({ script, base, module }) {   // base: the folder of the pinned canvaskit.wasm (renderer.js kitDir)
  if (!module) { tile.kit(null); return; }
  postMessage({ t: 'kitting' });   // the kit message is taken: from here to 'scripted' only canvaskit.js, which may come over the link
  try {
    try { importScripts(script); } finally { postMessage({ t: 'scripted' }); }   // the link's part is done
    // the page compiled it once for every tile; each worker has its own memory
    const { startCanvasKit } = await kitStart;
    const CK = await startCanvasKit(self.CanvasKitInit, module, base);
    tile.kit(CK);
  } catch (e) {
    console.error('CanvasKit in the worker: ' + e);
    tile.kit(null);
  }
  postMessage({ t: 'kit' });
}

function take(m) {
  if (m.t === 'bitmap') { tile.bitmap(m.bitmap, m.media); postMessage({ t: 'took', n: 0, frame: true }); }
  else if (m.t === 'rec') { tile.accept(m.rec, m.body); postMessage({ t: 'took', n: m.body ? m.body.length : 0, frame: m.rec.source === 'frames' }); }
  else if (m.t === 'size') tile.resize(m.w, m.h);
  else if (m.t === 'kit') kit(m);
  else if (m.t === 'pick') tile.pick(m.x, m.y);
  else if (m.t === 'shift') tile.shiftBy(m.id, m.dx, m.dy, m.from, m.way);
  else if (m.t === 'grid') postMessage({ t: 'grid', grid: tile.drawer?.grid?.slice() ?? null, cols: tile.drawer?.cols ?? 0 });
}

onmessage = async ({ data }) => {
  if (data.t === 'ping') { postMessage({ t: 'pong', n: data.n }); return; }
  if (tile) { take(data); return; }
  queue.push(data);
  if (data.t !== 'start') return;
  canvas = data.canvas;
  const [{ SOFT, Tile }, { shown }, { scrollerAt }, { FLAG }] = await modules;
  tile = new (shown(Tile, SOFT, scrollerAt, FLAG.HIDDEN))(host, data);   // the pictures show instead while too much of what moves cannot be drawn
  for (const m of queue.splice(0)) if (m.t !== 'start') take(m);
};
