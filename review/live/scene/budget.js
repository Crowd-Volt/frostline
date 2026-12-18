// What one draw may cost, whatever the scene asks. A few kilobytes can ask for billions of pixels, so
// every step that does work for the scene charges its cost here BEFORE it runs, and a step the budget refuses does not run:
// the tile then shows the device's frame, whole. The unit is about a microsecond of a slow laptop (its CPU for the walk,
// its GPU for the pixels).
//
// This is the first of two guards. The second (renderer.js) is a worker with a watchdog, for whatever a charge here misses.

export const DRAW_BUDGET = 60000;        // one draw, about 60 ms at worst; the five recorded screens need at most 8,700 at 3x
export const DECODE_BUDGET = 40000;      // images decoded and reduced for one draw; the rest wait for the next ones

export const COST = Object.freeze({
  NODE: 4,                // a node visited: its matrices, its context
  ANIM: 1.5,              // one animation sampled (a timing curve is solved by iteration)
  LIST: 0.05,             // an entry of a list that is scanned: kids, filters, key times
  QUAD: 12,               // an instance made, its path built, one draw call
  CLIP: 12,               // a rounded clip above a quad: a path, and the clip's own coverage
  GROUP: 40,              // an offscreen layer, its pixels apart
  PIXEL: 1 / 3000,        // a pixel filled once, anti-aliased and blended
  LAYER_PIXEL: 1 / 800,   // a pixel of an offscreen layer: cleared, drawn back, and its memory
  POINT: 0.03,            // a point of a flattened path
  EDGE: 0.012,            // a mask cell an edge crosses
  MASK_PIXEL: 0.006,      // a pixel of a shape's mask: summed, stored, uploaded
  STROKE_PIXEL: 0.02,     // a pixel tested against a stroke's segment
  RAMP: 0.004,            // one of a gradient's 256 steps, per stop
  DECODE_PIXEL: 1 / 90,   // a pixel of a PNG decoded, and its mipmaps
  REDUCE_PIXEL: 1 / 120,  // a pixel read to reduce an image
});

export class Budget {
  constructor(limit = DRAW_BUDGET) { this.limit = limit; this.spent = 0; this.over = false; }
  // True when n more may be spent. Once refused, refused for good: the draw is over.
  charge(n) {
    this.spent += n;
    if (!(this.spent <= this.limit)) this.over = true;   // a cost that is no number is past any budget
    return !this.over;
  }
}
