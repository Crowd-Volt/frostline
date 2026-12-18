// Local scroll on a drawn tile: which layer scrolls under a finger. The page moves that layer's bounds origin ahead of the
// device (compose's shift) and the device's own commits catch up; review/canvas/src/lib/localscroll.ts keeps the lead.
//
// A layer scrolls when the device has moved its bounds origin up or down at one size (Scene.scrolled: a UIScrollView sets
// its bounds origin to its content offset), or, on a screen the device has not scrolled yet, when it clips and either its
// bounds origin is not at 0 up or down (a content inset) or sublayers reach past its bounds up or down. Of those under the point, the one drawn last wins, as a hit test would find it.

import { present, homography, inv3, apply3 } from './compose.js';
import { mat4mul } from './anim.js';
import { FLAG, KIND, LIMITS } from './fls1.js';

const IDENT4 = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];
const FLATTEN = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1];
const T4 = (x, y, z = 0) => [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, x, y, z, 1];
const S4 = (x, y) => [x, 0, 0, 0, 0, y, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1];
export const LEAST_HEIGHT = 100;   // points: a clipping layer lower than this is a field or a chip, not a list
const NODES = 4096;                // layers one pick looks at, at most

// The layer that scrolls under (x, y), in screen points, at media time t: {id, y: its bounds origin y, rect: [x, y, w, h] on
// the screen in points}, or null.
export function scrollerAt(scene, t, x, y) {
  const root = scene.rootNode();
  if (!root) return null;
  let best = null, left = NODES;
  const seen = new Set();
  const walk = (node, M, depth) => {
    if (--left < 0 || depth > LIMITS.depth) return;
    const v = present(node, t);
    if (v.hidden || v.opacity <= 0.001) return;
    const [bx, by, bw, bh] = v.bounds;
    let L = mat4mul(T4(v.position[0], v.position[1], v.zPosition), v.transform || IDENT4);
    L = mat4mul(L, T4(-(v.anchor[0] * bw) - bx, -(v.anchor[1] * bh) - by));
    const W = mat4mul(M, L), H = homography(W), Hi = inv3(H);
    if (!Hi) return;
    const p = apply3(Hi, x, y);
    const inside = p[2] > 0 && p[0] >= bx && p[0] <= bx + bw && p[1] >= by && p[1] <= by + bh;
    if (inside && scrolls(scene, node, v, t)) best = { id: node.id, y: node.bounds[1], rect: screenRect(H, v.bounds) };
    if (!inside && (node.flags & FLAG.MASKS_TO_BOUNDS)) return;   // what it clips is not under the point either
    let K = W;
    if (v.sublayerTransform) {
      const ax = bx + v.anchor[0] * bw, ay = by + v.anchor[1] * bh;
      K = mat4mul(mat4mul(mat4mul(K, T4(ax, ay)), v.sublayerTransform), T4(-ax, -ay));
    }
    if (node.flags & FLAG.GEOMETRY_FLIPPED) K = mat4mul(mat4mul(K, T4(0, by * 2 + bh)), S4(1, -1));
    if (node.kind !== KIND.TRANSFORM_3D) K = mat4mul(K, FLATTEN);
    if (node.kind === KIND.HOST_LINK && node.hostContext && !seen.has(node.hostContext)) {
      const r = scene.nodes.get(scene.contexts.get(node.hostContext));
      if (r) { seen.add(node.hostContext); walk(r, K, depth + 1); seen.delete(node.hostContext); }
    }
    let kids = node.kids.map(id => scene.nodes.get(id)).filter(k => k && k !== node);
    if (kids.some(k => k.zPosition !== 0)) kids = kids.map((k, i) => [k, i]).sort((a, b) => a[0].zPosition - b[0].zPosition || a[1] - b[1]).map(e => e[0]);
    for (const k of kids) walk(k, K, depth + 1);
  };
  walk(root, IDENT4, 0);
  return best;
}

function scrolls(scene, node, v, t) {
  const [, by, , bh] = v.bounds;
  if (bh < LEAST_HEIGHT) return false;
  if (scene.scrolled.has(node.id)) return true;
  if (!(node.flags & FLAG.MASKS_TO_BOUNDS)) return false;
  if (by !== 0) return true;   // a clipping layer with its origin moved: a scroll view at an inset or an offset
  for (const id of node.kids) {
    const k = scene.nodes.get(id);
    if (!k) continue;
    const kv = present(k, t), top = kv.position[1] - kv.anchor[1] * kv.bounds[3];
    if (top < by - 1 || top + kv.bounds[3] > by + bh + 1) return true;
  }
  return false;
}

// the bounds' box on the screen, in points, inside the screen's own
function screenRect(H, [bx, by, bw, bh]) {
  const c = [[bx, by], [bx + bw, by], [bx, by + bh], [bx + bw, by + bh]].map(([a, b]) => apply3(H, a, b));
  const xs = c.map(q => q[0]), ys = c.map(q => q[1]);
  const x0 = Math.min(...xs), y0 = Math.min(...ys);
  return [x0, y0, Math.max(...xs) - x0, Math.max(...ys) - y0];
}
