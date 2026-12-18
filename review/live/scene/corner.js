// Continuous ("squircle") corners as a signed distance field.
//
// The corner model is the published corner-smoothing construction (a cubic, a circular arc on the same circle as a plain
// rounded corner, and a mirrored cubic; described in Figma's "Desperately seeking squircles" and the figma-squircle
// implementation), our own code. SMOOTHING sets how far the curve runs along each edge: (1 + SMOOTHING) * radius.
//
// The field is tabulated once per smoothing level in units of the radius, over the corner window [-MARGIN, EXTENT] on both
// axes, corner at the origin, inside toward +x/+y. The shader samples it bilinearly and blends between levels, which is
// how a small rect (whose edges cannot hold the full curve) gets less smoothing, as the construction prescribes.

export const SMOOTHING = 0.6;
export const LEVELS = 7;               // smoothing 0, 0.1, ... 0.6
export const LEVEL_STEP = 0.1;
export const EXTENT = 1.75;            // > 1 + max smoothing
export const MARGIN = 1.0;
export const SIZE = 128;               // texels per side per level (about 0.02 radius per texel)

// The corner curve from the top edge (p, 0) to the left edge (0, p), radius 1.
export function cornerCurve(xi, steps = 64) {
  const r = 1, p = (1 + xi) * r;
  const rad = d => (d * Math.PI) / 180;
  const arcMeasure = 90 * (1 - xi);
  const L = Math.sin(rad(arcMeasure / 2)) * r * Math.SQRT2;
  const alpha = (90 - arcMeasure) / 2, p34 = r * Math.tan(rad(alpha / 2)), beta = 45 * xi;
  const c = p34 * Math.cos(rad(beta)), d = c * Math.tan(rad(beta));
  const b = (p - L - c - d) / 3, a = 2 * b;
  const pts = [];
  const bez = (P0, P1, P2, P3) => {
    for (let i = 0; i <= steps; i++) {
      const t = i / steps, u = 1 - t;
      pts.push([u * u * u * P0[0] + 3 * u * u * t * P1[0] + 3 * u * t * t * P2[0] + t * t * t * P3[0],
        u * u * u * P0[1] + 3 * u * u * t * P1[1] + 3 * u * t * t * P2[1] + t * t * t * P3[1]]);
    }
  };
  const P3 = [p - a - b - c, d], P4 = [P3[0] - L, P3[1] + L];
  bez([p, 0], [p - a, 0], [p - a - b, 0], P3);
  // the arc: on the circle of radius r about (r, r), from P3 to P4
  const a0 = Math.atan2(P3[1] - r, P3[0] - r), a1 = Math.atan2(P4[1] - r, P4[0] - r);
  let da = a1 - a0; if (da > 0) da -= 2 * Math.PI;   // clockwise in y-down: from -90deg toward -180deg
  for (let i = 1; i < steps; i++) { const t = a0 + (da * i) / steps; pts.push([r + r * Math.cos(t), r + r * Math.sin(t)]); }
  bez(P4, [P4[0] - d, P4[1] + c], [P4[0] - d, P4[1] + b + c], [0, p]);
  return pts;
}

function segDist(px, py, ax, ay, bx, by) {
  const vx = bx - ax, vy = by - ay, wx = px - ax, wy = py - ay;
  const l = vx * vx + vy * vy, t = l > 0 ? Math.max(0, Math.min(1, (wx * vx + wy * vy) / l)) : 0;
  const dx = wx - t * vx, dy = wy - t * vy;
  return Math.sqrt(dx * dx + dy * dy);
}

// Float32Array SIZE x (SIZE * LEVELS): signed distance in radius units (> 0 outside).
export function buildAtlas() {
  const out = new Float32Array(SIZE * SIZE * LEVELS), far = EXTENT + 4;
  for (let l = 0; l < LEVELS; l++) {
    const curve = cornerCurve(l * LEVEL_STEP, 32);
    // boundary polyline: along the top edge from far to the curve, the curve, down the left edge to far
    const poly = [[far, 0], ...curve, [0, far]];
    // inside polygon: the boundary closed through (far, far)
    const ring = [...poly, [far, far]];
    for (let j = 0; j < SIZE; j++) {
      const y = -MARGIN + ((j + 0.5) / SIZE) * (EXTENT + MARGIN);
      for (let i = 0; i < SIZE; i++) {
        const x = -MARGIN + ((i + 0.5) / SIZE) * (EXTENT + MARGIN);
        let d = Infinity;
        for (let k = 0; k + 1 < poly.length; k++) d = Math.min(d, segDist(x, y, poly[k][0], poly[k][1], poly[k + 1][0], poly[k + 1][1]));
        let inside = false;
        for (let k = 0, m = ring.length - 1; k < ring.length; m = k++) {
          const [xi, yi] = ring[k], [xj, yj] = ring[m];
          if ((yi > y) !== (yj > y) && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) inside = !inside;
        }
        out[(l * SIZE + j) * SIZE + i] = inside ? -d : d;
      }
    }
  }
  return out;
}

// Float32 -> IEEE half bits, for an r16float upload.
export function toHalf(f32) {
  const out = new Uint16Array(f32.length), fb = new Float32Array(1), ub = new Uint32Array(fb.buffer);
  for (let i = 0; i < f32.length; i++) {
    fb[0] = f32[i]; const u = ub[0];
    const s = (u >>> 16) & 0x8000, e = ((u >>> 23) & 0xff) - 112; let m = u & 0x7fffff;
    if (e <= 0) out[i] = s;
    else if (e >= 31) out[i] = s | 0x7bff;
    else { let h = s | (e << 10) | (m >> 13); if (m & 0x1000) h++; out[i] = h; }
  }
  return out;
}

let cached = null;
export function atlasHalf() { if (!cached) cached = toHalf(buildAtlas()); return cached; }
