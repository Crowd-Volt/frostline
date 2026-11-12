"""lab 4 L4-0155: frame checks for games and maps that labels cannot make. Pure functions over PNGs; JSON-safe results
with numbers only (no pixels leave the lab).

- pan(rec_dir, region, axis, from_s, to_s): the camera's lateral motion in a `frostline record` take. Block matching
  (24 px blocks at half resolution, a 10-20 px search that grows with the frame interval) between consecutive frames inside region (points of the frame's interface orientation, L4-0174; None = the whole frame); per pair
  the median block motion along axis (half-resolution px, + = content moved toward +axis), summed over the pairs whose frame time falls in
  [from_s, to_s). A kart steering left or right yaws the camera, so the sum's sign follows the steer (SuperTuxKart, MEASURED
  t56, fresh launch each: left +190/+196/+208, right -149/-151/-178, accelerate only +2/+4.5, along y = the game's x axis).
- geometry(png, region): is map geometry drawn in region? Edge density (share of pixels whose luma gradient passes
  EDGE_DELTA), luma standard deviation, the number of distinct colours (16-level quantised) and the dominant colour's share.
  A flat land or sea fill with a few labels is one colour with almost no edges; coastlines, roads and borders split it.
"""
SCREEN_W, SCREEN_H = 402.0, 874.0
EDGE_DELTA = 18       # a luma step this large between neighbours is an edge
BLOCK, SEARCH = 24, 10


def _np():
    import numpy as np
    return np


def point_size(size):
    """L4-0174: the frame's size in points. Since lab 2's C119 a landscape app's screenshots, and since L4-0157 its record
    frames, are upright interface pictures (874x402 points), so a region is in that picture's orientation"""
    return (SCREEN_H, SCREEN_W) if size[0] > size[1] else (SCREEN_W, SCREEN_H)


def _region_px(size, region):
    w, h = size
    pw, ph = point_size(size)
    if region is None:   # L4-0174: the whole frame, in either orientation
        return 0, 0, w, h
    sx, sy = w / pw, h / ph
    x, y, rw, rh = region
    return int(x * sx), int(y * sy), int((x + rw) * sx), int((y + rh) * sy)


def _luma(png, region):
    from PIL import Image
    np = _np()
    im = Image.open(png).convert('L')
    box = _region_px(im.size, region)
    return np.asarray(im.crop(box), dtype=np.float32)


def _pair_motion(a, b, axis, dt_ms=66.0):
    """median block motion along axis from frame b (earlier) to frame a (later), in half-resolution pixels. The search
    radius grows with the frame interval (a 6 fps take moves ~2x further per pair than a 13 fps one), 10..20 px."""
    np = _np()
    a, b = a[::2, ::2], b[::2, ::2]
    h, w = a.shape
    S, B = max(SEARCH, min(20, int(dt_ms / 7.0))), BLOCK
    ny, nx = (h - 2 * S) // B, (w - 2 * S) // B
    if ny < 1 or nx < 1:
        return None
    core = a[S:S + ny * B, S:S + nx * B]
    tex = core.reshape(ny, B, nx, B).std(axis=(1, 3)) >= 6
    if not tex.any():
        return None
    best = np.full((ny, nx), np.inf, dtype=np.float32)
    mv = np.zeros((ny, nx), dtype=np.float32)
    for dy in range(-S, S + 1):
        for dx in range(-S, S + 1, 2):
            sh = b[S + dy:S + dy + ny * B, S + dx:S + dx + nx * B]
            sad = np.abs(core - sh).reshape(ny, B, nx, B).mean(axis=(1, 3))
            better = sad < best
            best = np.where(better, sad, best)
            # the block now at p was at p + d in the earlier frame: it moved by -d
            mv = np.where(better, -(dy if axis == 'y' else dx), mv)
    return float(np.median(mv[tex]))


def pan(rec_dir, region, axis='y', from_s=0.0, to_s=1e9):
    import json
    from pathlib import Path
    rec = Path(rec_dir)
    try:
        frames = json.loads((rec / 'frames.json').read_text())['frames']
    except (OSError, ValueError, KeyError) as e:
        return {'error': 'no frames.json: %s' % e}
    files = sorted((rec / 'frames').glob('*.png'))
    if not files or len(files) != len(frames):
        return {'error': 'frames: %d PNGs for %d rows (a --raw take is not supported)' % (len(files), len(frames))}
    total, pairs, moving, prev, prev_t = 0.0, 0, 0, None, 0.0
    for f, p in zip(frames, files):
        t = float(f.get('t_ms') or 0) / 1000.0
        cur = _luma(p, region) if from_s - 1.5 <= t < to_s else None
        if cur is not None and prev is not None and from_s <= t < to_s:
            m = _pair_motion(cur, prev, axis, (t - prev_t) * 1000.0)
            if m is not None:
                total += m
                pairs += 1
                moving += m != 0
        prev, prev_t = cur, t
    return {'pan_px': round(total, 1), 'pairs': pairs, 'moving_pairs': moving, 'axis': axis, 'window_s': [from_s, to_s]}


def geometry(png, region):
    np = _np()
    from PIL import Image
    a = _luma(png, region)
    if a.size == 0:
        return {'error': 'empty region'}
    gx = np.abs(np.diff(a, axis=1))[:-1, :]
    gy = np.abs(np.diff(a, axis=0))[:, :-1]
    edges = float(((gx > EDGE_DELTA) | (gy > EDGE_DELTA)).mean())
    im = Image.open(png).convert('RGB')
    rgb = np.asarray(im.crop(_region_px(im.size, region)), dtype=np.uint8) // 16
    flat = rgb.reshape(-1, 3)
    uniq, counts = np.unique(flat, axis=0, return_counts=True)
    # dominant: the share of the region in its most common (16-level) colour. A flat land fill under a few labels is ~0.95+;
    # sea, land, borders and roads split it.
    return {'edge_frac': round(edges, 4), 'luma_std': round(float(a.std()), 1), 'colours16': int(len(uniq)),
            'dominant': round(float(counts.max()) / max(1, flat.shape[0]), 3)}
