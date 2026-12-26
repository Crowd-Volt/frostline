// The effects, drawn once out of sight. A browser builds a shader program the first time a kind of paint is drawn, and the draw
// waits for it: on a cold page the first movement stood still for as long. These are small made-up layers, one for each kind of
// paint the drawer knows in each kind of clip apps put it in. Each goes through the real compose and Drawer onto a surface nobody
// sees, in the tile's own context (programs belong to it).
//
// Each is drawn on its own: drawn together, neighbours share one draw and one program, and the plain one is never built.
// The commonest come first, and the caller may stop between any two.

import { compose } from './compose.js';
import { Budget } from './budget.js';
import { Images } from './draw.js';
import { FLAG, IMG_FORMAT, KIND } from './fls1.js';
import { Node, Scene } from './scene.js';

const F = FLAG.DOUBLE_SIDED | FLAG.GROUP_OPACITY, CLIP = F | FLAG.MASKS_TO_BOUNDS;
const rgb = (r, g, b, a = 1) => ({ space: 0, r, g, b, a });
const GREY = rgb(0.5, 0.5, 0.55), HALF = rgb(0, 0.5, 1, 0.5);
const MATRIX = [1.2, -0.05, 0, 0, -0.2, 0, 1.15, 0, 0, -0.2, 0, -0.05, 1.2, 0, -0.2, 0, 0, 0, 1, 0];
const blur = r => ({ type: 'gaussianBlur', params: { inputRadius: r } }), matrix = { type: 'colorMatrix', params: { inputColorMatrix: MATRIX } };
const blend = type => ({ compositingFilter: [{ type, params: {} }] });
const GLASS = { inputSDRHoldingToneWhite: 0.97, inputShadowRadius: 24, inputClamp: 1.07, inputInnerRefractionHeight: 20, inputBlurRadius: 4,
  inputInnerRefractionAmount: -60, inputRefractionOpacity: 0.3, inputFaceColorMatrixBlack: 0.5, inputFaceColorMatrixFillColor: [0.4, 0.4, 0.4, 0.4, 0],
  inputFaceColorMatrixWhite: 1.03, inputFaceColorMatrixSaturation: 1, inputSDRShadowOpacity: 0.24 };

const picture = (hash, more = {}) => ({ contents: { type: 'image', hash, w: 48, h: 48, format: hash === 'mask' ? IMG_FORMAT.A8 : 0, scale: 3,
  rect: [0, 0, 1, 1], center: [0, 0, 1, 1], gravity: 0, minFilter: 0, magFilter: 0, flipped: false, ...more } });
const nine = { center: [0.4, 0.4, 0.2, 0.2] };

// [x, y, w, h, properties, kids, kind]. What a layer holds is laid out in its own points.
const at = (x, y, w, h, props = {}, kids = [], kind = KIND.LAYER) => ({ x, y, w, h, props, kids, kind });

// a paint -> its layer, about 60 x 40 points with its corner at (x, y)
const SHAPE = { path: 'p', fill: GREY, stroke: null, lineWidth: 1, strokeStart: 0, strokeEnd: 1, evenOdd: false, cap: 0, join: 0, miterLimit: 10, dashes: [], dashPhase: 0 };
const shadow = (r, more) => ({ shadow: { color: rgb(0, 0, 0), opacity: 0.6, radius: r, offset: [0, 2], path: null }, ...more });
const PAINTS = {
  solid: (x, y) => at(x, y, 60, 40, { background: GREY }),
  large: (x, y) => at(x, y, 340, 500, { borderWidth: 1, borderColor: HALF, cornerRadius: 26, cornerCurve: 1 }),   // a ring this size is drawn another way
  soft: (x, y) => at(x, y, 60, 40.3, { background: GREY }),   // an edge inside a pixel: the same shader blends another way, so it is another program
  round: (x, y) => at(x, y, 60, 40, { background: GREY, cornerRadius: 8 }),
  curve: (x, y) => at(x, y, 60, 40, { background: GREY, cornerRadius: 10, cornerCurve: 1 }),
  image: (x, y) => at(x, y, 16, 16, picture('clear')),
  imageSoft: (x, y) => at(x + 0.4, y + 0.3, 21, 19, picture('clear')),
  imageEdge: (x, y) => at(x + 0.4, y + 0.3, 44, 44, picture('clear')),   // near its own size, so not reduced first
  tinted: (x, y) => at(x, y, 16, 16, { ...picture('mask'), tint: GREY }),
  tintedSoft: (x, y) => at(x + 0.4, y + 0.3, 21, 19, { ...picture('mask'), tint: GREY }),
  nine: (x, y) => at(x, y, 60, 40, picture('clear', nine)),
  shape: (x, y) => at(x, y, 60, 40, { shape: SHAPE }, [], KIND.SHAPE),
  border: (x, y) => at(x, y, 60, 40, { borderWidth: 1, borderColor: GREY, cornerRadius: 10, cornerCurve: 1 }),
  cutCurve: (x, y) => at(x + 0.4, y + 0.3, 60, 40, { unsupported: ['made up'], cornerRadius: 20, cornerCurve: 1 }),   // glass that moves
  shadow: (x, y) => at(x, y, 60, 40, shadow(8, { cornerRadius: 10 })),
  cut: (x, y) => at(x, y, 60, 40, { unsupported: ['made up'] }),
  cutSoft: (x, y) => at(x + 0.4, y + 0.3, 60, 40, { unsupported: ['made up'] }),   // what the drawer cannot draw: from the device's picture
};
const FEW = ['solid', 'soft', 'image', 'imageSoft', 'imageEdge', 'tinted', 'curve', 'cut', 'cutSoft', 'cutCurve'];
// a clip -> the layers inside it
const CLIPS = {
  none: k => k,
  rect: k => [at(20.4, 20.3, 90, 50, { flags: CLIP }, k)],
  round: k => [at(20, 20, 90, 50, { flags: CLIP, cornerRadius: 12 }, k)],
  curve: k => [at(20, 20, 90, 50, { flags: CLIP, cornerRadius: 14, cornerCurve: 1 }, k)],
  circle: k => [at(20, 20, 40, 40, { flags: CLIP, cornerRadius: 20 }, k)],
  two: k => [at(20, 20, 90, 50, { flags: CLIP, cornerRadius: 14, cornerCurve: 1 }, [at(4, 4, 80, 40, { flags: CLIP, cornerRadius: 9, cornerCurve: 1 }, k)])],
  sheet: k => [at(0, 60, 402, 814, { flags: CLIP, cornerRadii: [38, 38, 0, 0], cornerCurve: 1 }, k)],
};
const inClip = (clip, names) => names.map(n => [`${n} in ${clip}`, () => CLIPS[clip]([clip === 'none' ? PAINTS[n](20, 20) : PAINTS[n](-4, -3)])]);   // over the clip's corner: well inside it, there is no clip
const back = (r, more = [], props = {}) => at(10, 10, 100, 60, { backdrop: { group: '', scale: 1, flags: 0 }, filters: [blur(r), ...more], ...props }, [], KIND.BACKDROP);
const GROUND = () => at(0, 0, 402, 300, { background: rgb(0.9, 0.7, 0.4) });
const glass = more => at(20, 20, 160, 50, { backdrop: { group: '', scale: 1, flags: 0 }, filters: [{ type: 'glassBackground', params: { ...GLASS, ...more } }] },
  [at(0, 0, 160, 50, { sdf: { params: { smoothness: 0 } } }, [at(0, 0, 160, 50, { cornerRadius: 25, cornerCurve: 1 }, [], KIND.SDF_ELEMENT)], KIND.SDF)], KIND.BACKDROP);
const PX = [0.3, 0.6, 1, 2, 3, 3.9];   // blurs, in pixels: the program depends on the sigma's size; a larger one is a smaller picture's

// [name, (pixels a point) -> layers]
const ALL = [
  ...inClip('none', Object.keys(PAINTS).filter(n => !['curve', 'cut', 'cutSoft', 'imageEdge'].includes(n))), ...inClip('sheet', FEW), ...inClip('curve', ['solid', 'soft', 'image', 'imageSoft', 'imageEdge', 'tinted', 'tintedSoft', 'curve', 'cut', 'cutSoft', 'cutCurve', 'nine', 'shape']),
  ...inClip('round', FEW), ...inClip('rect', ['image', 'tinted', 'cut', 'cutSoft']), ...inClip('circle', FEW), ...inClip('two', FEW),
  ['faded', () => [at(20, 20, 90, 60, { opacity: 0.5 }, [PAINTS.solid(4, 4), PAINTS.image(8, 8)])]],
  ['faded in curve', () => CLIPS.curve([at(4, 4, 80, 40, { opacity: 0.5 }, [PAINTS.solid(4, 4), PAINTS.image(8, 8)])])],
  ['faded in sheet', () => CLIPS.sheet([at(4, 4, 390, 700, { opacity: 0.5 }, [PAINTS.solid(4, 4), PAINTS.image(8, 8)])])],
  ['masked', () => [at(20, 20, 90, 60, { mask: at(0, 0, 90, 60, { background: GREY, cornerRadius: 14, cornerCurve: 1 }) }, [PAINTS.solid(4, 4)])]],
  ['masked by an image', () => [at(20, 20, 90, 60, { mask: at(0, 0, 90, 60, picture('mask')) }, [PAINTS.solid(4, 4)])]],
  ...PX.flatMap(px => [[`blur ${px}`, k => [at(20, 20, 60, 40, { filters: [blur(px / k)], background: GREY })]], [`backdrop ${px}`, k => [GROUND(), back(px / k)]]]),
  ['blur, large', k => [at(20, 20, 200, 90, { filters: [blur(12 / k)], background: GREY })]], ['backdrop, large', k => [GROUND(), back(20 / k, [matrix])]],
  ['backdrop in curve', k => [GROUND(), back(4 / k, [matrix], { cornerRadius: 14, cornerCurve: 1 })]],
  ['plusD', () => [GROUND(), at(20, 20, 60, 40, {}, [at(0, 0, 60, 40, { background: GREY }), at(4, 4, 16, 16, { ...picture('clear'), ...blend('plusD') })])]],
  ['glass', () => [GROUND(), glass({})]],
];
// The ones that 3 or more of 14 recordings needed, the most needed first. What moves waits for these.
const COMMON = ['solid in none', 'soft in none', 'tinted in none', 'tintedSoft in none', 'shape in none', 'masked', 'shadow in none', 'image in none',
  'border in none', 'imageSoft in none', 'solid in sheet', 'soft in sheet', 'solid in curve', 'soft in curve', 'image in curve', 'cut in sheet', 'cutSoft in sheet', 'cutCurve in none', 'cutCurve in sheet', 'cutCurve in curve', 'cut in curve', 'cutSoft in curve', 'imageEdge in curve', 'faded', 'large in none', 'blur, large',
  'backdrop, large', 'glass', 'round in none', 'nine in none', 'backdrop 2', 'blur 2', 'tinted in rect', 'backdrop 0.3', 'blur 3.9', 'cut in circle'];
export const FIRST = COMMON.length;
export const WARM = [...COMMON.map(n => ALL.find(w => w[0] === n)), ...ALL.filter(w => !COMMON.includes(w[0]))];

function put(s, l) {
  const n = new Node(s.nodes.size + 1, l.kind, 1), { mask, ...props } = l.props;
  s.nodes.set(n.id, n);
  Object.assign(n, { flags: F, bounds: [0, 0, l.w, l.h], position: [l.x + l.w / 2, l.y + l.h / 2] }, props);
  n.kids = l.kids.map(k => put(s, k));
  if (mask) n.mask = put(s, mask);
  return n.id;
}

// the pictures the scene draws, already decoded: one as it is, one read as coverage
function pictures(CK) {
  const images = new Images(CK), S = 48, info = { width: S, height: S, colorType: CK.ColorType.RGBA_8888, colorSpace: CK.ColorSpace.SRGB };
  for (const hash of ['clear', 'mask']) {   // as a PNG decodes
    const px = new Uint8Array(S * S * 4).map((_, i) => (i % 4 === 3 ? 160 : (i * 7) % 160));
    const img = CK.MakeImage({ ...info, alphaType: CK.AlphaType.Unpremul }, px, S * 4), mip = img.makeCopyWithDefaultMipmaps();
    if (mip) img.delete();
    images.encoded.set(hash, { bytes: new Uint8Array(0), cost: S * S * 6, pixels: S * S });
    images.map.set(hash, mip || img); images.cost.set(hash, S * S * 6); images.bytes += S * S * 6;
  }
  const px = new Uint8Array(S * S * 4).fill(255);
  images.frame = CK.MakeImage({ ...info, alphaType: CK.AlphaType.Opaque }, px, S * 4); images.frameSize = [S, S];
  return images;
}


export class Warmer {
  // offscreen(w, h) -> a surface in the tile's own context
  constructor(CK, drawer, offscreen, size, scale) {
    this.CK = CK; this.drawer = drawer; this.size = size; this.scale = scale; this.at = 0;
    this.surface = offscreen(size[0], size[1]);
    this.snap = Object.assign(r => this.surface.makeImageSnapshot(r), { offscreen });
    this.images = this.surface ? pictures(CK) : null;
  }
  get common() { return !this.surface || this.at >= FIRST; }
  get done() { return !this.surface || this.at >= WARM.length; }
  // the next one; false when there is none left
  step() {
    if (this.done) { this.delete(); return false; }
    const [name, make] = WARM[this.at++], s = new Scene();
    s.size = [this.size[0] / this.scale, this.size[1] / this.scale];
    s.paths.set('p', { hash: 'p', verbs: [0, 1, 1, 1], coords: [2, 2, 50, 6, 40, 38, 6, 30] });
    s.contexts.set(1, put(s, at(0, 0, 402, 874, {}, make(this.scale)))); s.top = 1;
    const list = compose(s, 0, { scale: this.scale, size: this.size });
    // the drawer is the tile's own: what it says of the screen (its grid of what it did not draw) is of the screen's last drawing, not of these. Without this a resting screen
    // had no hole by its own word, and the phone sent no picture for the one it had
    const { grid, cols, rows, ownerGrid, ownerNodes, ownerBoxes } = this.drawer;
    this.drawer.draw(this.surface.getCanvas(), list, this.images, this.size, { budget: new Budget(Infinity), snap: this.snap });
    Object.assign(this.drawer, { grid, cols, rows, ownerGrid, ownerNodes, ownerBoxes });
    this.surface.flush();
    this.why = list.stats.unsupported; this.name = name;
    return true;
  }
  delete() { this.images?.clear(); this.surface?.delete(); this.images = this.surface = null; }
}
