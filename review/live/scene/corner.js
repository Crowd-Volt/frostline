// Continuous corners (Core Animation's cornerCurve continuous), as a polyline per corner.
//
// The curve is the device's own: a probe app on a Frostline device dumped UIKit's continuous rounded-rect path, whose corner
// is three cubics in units of the radius (the numbers below, the same at every radius tried). It leaves each edge REACH
// radii from the corner. Against the device's screen at 3x, shapes drawn with it are within 0.41 px up to a 30 pt radius.
//
// When the radius nears half the shorter side, the device neither shrinks the radius nor flattens the curve: each corner's
// curve is cut where it crosses the rect's midlines, so a square with a radius of half its side has points at its edge
// midpoints. clipCorner does the same: within 0.75 px of the screen at 3x on such squares, 0.2 px on a capsule.

export const REACH = 1.528665;   // radii along each edge from the corner

// [P0, P1, P2, P3] per cubic, the top-left corner at the origin, from the top edge (REACH, 0) to the left edge (0, REACH)
export const CUBICS = Object.freeze([
  [[REACH, 0], [1.088493, 0], [0.868407, 0], [0.631494, 0.074911]],
  [[0.631494, 0.074911], [0.372824, 0.169060], [0.169060, 0.372824], [0.074911, 0.631494]],
  [[0.074911, 0.631494], [0, 0.868407], [0, 1.088493], [0, REACH]],
]);

// The corner as points, radius 1, from the top edge to the left edge (x falls and y rises all the way).
export function cornerCurve(steps = 16) {
  const pts = [CUBICS[0][0]];
  for (const [p0, p1, p2, p3] of CUBICS) {
    for (let i = 1; i <= steps; i++) {
      const t = i / steps, u = 1 - t, a = u * u * u, b = 3 * u * u * t, c = 3 * u * t * t, d = t * t * t;
      pts.push([a * p0[0] + b * p1[0] + c * p2[0] + d * p3[0], a * p0[1] + b * p1[1] + c * p2[1] + d * p3[1]]);
    }
  }
  return pts;
}

// The curve scaled to radius r and cut to its quarter of the rect: x <= hx and y <= hy (half the rect's width and height,
// measured from this corner). Where it crosses a midline the crossing point itself is kept, so neighbouring corners meet.
export function clipCorner(curve, r, hx, hy) {
  const out = [], inside = p => p[0] <= hx && p[1] <= hy;
  const cross = (a, b) => {   // the point on a-b at the first midline it crosses
    let t = 1;
    if ((a[0] - hx) * (b[0] - hx) < 0) t = Math.min(t, (hx - a[0]) / (b[0] - a[0]));
    if ((a[1] - hy) * (b[1] - hy) < 0) t = Math.min(t, (hy - a[1]) / (b[1] - a[1]));
    return [a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1])];
  };
  let prev = null;
  for (const [cx, cy] of curve) {
    const p = [cx * r, cy * r];
    if (prev) {
      const pin = inside(prev), qin = inside(p);
      if (pin !== qin) out.push(cross(prev, p));
    }
    if (inside(p)) out.push(p);
    prev = p;
  }
  return out;
}
