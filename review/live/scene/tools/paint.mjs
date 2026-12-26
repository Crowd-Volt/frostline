// Draws a scene in node, with CanvasKit's own software canvas: for the tests that ask what a pixel is. CANVASKIT: a folder with canvaskit.js and
// canvaskit.wasm (default: the newest one of an installed kit on this machine). kit() is null when there is none, and those tests are skipped.
import { existsSync, readdirSync } from 'node:fs';
import { createRequire } from 'node:module';
import { deflateSync } from 'node:zlib';
import { Budget, DECODE_BUDGET } from '../budget.js';
import { compose } from '../compose.js';
import { Drawer, Images } from '../draw.js';

const kits = '/opt/frostline-kits';
const folder = () => [process.env.CANVASKIT, ...(existsSync(kits) ? readdirSync(kits).sort().reverse().map(k => `${kits}/${k}/stack/canvaskit`) : [])].find(d => d && existsSync(`${d}/canvaskit.wasm`));
let made;
export function kit() {
  const d = folder();
  return made || (made = d ? createRequire(import.meta.url)(`${d}/canvaskit.js`)({ locateFile: f => `${d}/${f}` }) : Promise.resolve(null));
}

/** RGBA pixels as a PNG */
export function png(w, h, rgba) {
  const table = Array.from({ length: 256 }, (_, n) => { for (let k = 0; k < 8; k++) n = n & 1 ? 0xedb88320 ^ (n >>> 1) : n >>> 1; return n >>> 0; });
  const crc = b => { let c = ~0; for (const x of b) c = table[(c ^ x) & 255] ^ (c >>> 8); return ~c >>> 0; };
  const chunk = (type, data) => { const b = Buffer.concat([Buffer.from(type), data]), n = Buffer.alloc(4), c = Buffer.alloc(4); n.writeUInt32BE(data.length); c.writeUInt32BE(crc(b)); return Buffer.concat([n, b, c]); };
  const head = Buffer.alloc(13); head.writeUInt32BE(w, 0); head.writeUInt32BE(h, 4); head[8] = 8; head[9] = 6;
  const raw = Buffer.alloc(h * (w * 4 + 1)); for (let y = 0; y < h; y++) Buffer.from(rgba.buffer, rgba.byteOffset + y * w * 4, w * 4).copy(raw, y * (w * 4 + 1) + 1);
  return new Uint8Array(Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk('IHDR', head), chunk('IDAT', deflateSync(raw)), chunk('IEND', Buffer.alloc(0))]));
}

/** the scene at t, `scale` pixels a point: {at(x, y) -> [r, g, b], cuts, list} */
export function paint(CK, scene, { t = 0, scale = 1, images = {} } = {}) {
  const [w, h] = scene.size.map(v => Math.ceil(v * scale)), store = new Images(CK);
  for (const [hash, bytes] of Object.entries(images)) store.put(hash, bytes);
  const list = compose(scene, t, { scale, size: [w, h] }), s = CK.MakeSurface(w, h), drawer = new Drawer(CK);
  const snap = Object.assign(r => s.makeImageSnapshot(r), { offscreen: (w2, h2) => CK.MakeSurface(w2, h2) });
  let said;
  for (let k = 0; k < 20 && !(said && !said.later); k++) said = drawer.draw(s.getCanvas(), list, store, [w, h], { clear: [1, 1, 1, 1], budget: new Budget(DECODE_BUDGET), snap });
  const im = s.makeImageSnapshot(), px = im.readPixels(0, 0, { width: w, height: h, colorType: CK.ColorType.RGBA_8888, alphaType: CK.AlphaType.Unpremul, colorSpace: CK.ColorSpace.SRGB });
  im.delete(); s.delete();
  return { at: (x, y) => Array.from(px.subarray((y * w + x) * 4, (y * w + x) * 4 + 3)), said, list };
}
