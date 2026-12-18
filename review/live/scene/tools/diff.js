// Pixel diff against the box frame: the share of pixels whose largest channel difference is over 8/255 (the fidelity bar
// is < 1 %), the mean absolute difference, and a heat map (red = over the bar, grey = the box frame dimmed).

export const BAR = 8;

export function diffRGBA(a, b, w, h, bar = BAR) {
  let over = 0, sum = 0, max = 0;
  const heat = new Uint8ClampedArray(w * h * 4);
  for (let i = 0, n = w * h * 4; i < n; i += 4) {
    const d = Math.max(Math.abs(a[i] - b[i]), Math.abs(a[i + 1] - b[i + 1]), Math.abs(a[i + 2] - b[i + 2]));
    sum += d; if (d > max) max = d;
    const bad = d > bar;
    if (bad) over++;
    const g = ((a[i] + a[i + 1] + a[i + 2]) / 3) * 0.3;
    heat[i] = bad ? 255 : g; heat[i + 1] = bad ? 48 : g; heat[i + 2] = bad ? 48 : g; heat[i + 3] = 255;
  }
  return { over, pixels: w * h, pct: (100 * over) / (w * h), mae: sum / (w * h), max, heat };
}

// RGBA bytes of an image URL, decoded without colour management (the box frame's bytes as they are).
export async function imageRGBA(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${url}: HTTP ${r.status}`);
  const bm = await createImageBitmap(await r.blob(), { premultiplyAlpha: 'none', colorSpaceConversion: 'none' });
  const c = new OffscreenCanvas(bm.width, bm.height), g = c.getContext('2d', { colorSpace: 'srgb' });
  g.drawImage(bm, 0, 0);
  return { w: bm.width, h: bm.height, data: g.getImageData(0, 0, bm.width, bm.height).data };
}
