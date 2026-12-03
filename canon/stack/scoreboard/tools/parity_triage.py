#!/usr/bin/env python3
"""parity_triage.py (lab 4, parity day 2): turn a parity board's diverging steps into evidence for a cause table.

  parity_triage.py --board BOARD_DIR --runs RUNS_DIR --out OUT [--apps A ...]

BOARD_DIR holds <app>.parity.json (parity_board.py score); each row names its capture dir (Apple's mac/<step>.png and
snap-<step>.json). RUNS_DIR holds diffsmoke's Frostline runs (*-flow-<app>/<app>/<step>.png and <step>.tree.json).
For every step that is not "agree" it writes:
  OUT/<app>.sheet.png   one row per step: Apple | Frostline | |difference| x3, at half of 1x points
  OUT/triage.json       per step: the best whole-screen shift (dy, dx within +-12 / +-2 pt) by correlation, the row bands that
                        differ, mean luminance per side, and the element-frame drift (Apple snap rects vs Frostline look --raw frames,
                        matched by label): per element dy and dh, so a layout that rounds to whole points at 1x shows as a drift
                        that grows down the screen (MEASURED parity d1: Bikeshare rows +0.67 pt each, +4.67 pt by row 8)
The cause is still a human (or agent) call made by looking at the sheet; this file makes the numbers next to it.
"""
import argparse
import json
from pathlib import Path

W1, H1, TOP, BOT = 402, 874, 54, 21


def _img(p):
    from PIL import Image
    im = Image.open(p).convert('RGB')
    return im if im.size == (W1, H1) else im.resize((W1, H1), Image.BILINEAR)


def _corr(a, b):
    a = a - a.mean(); b = b - b.mean()
    d = (float((a * a).sum()) * float((b * b).sum())) ** 0.5
    return float((a * b).sum()) / d if d else 0.0


def best_shift(a, b, dys=range(-12, 13), dxs=(-2, 0, 2)):
    c0 = _corr(a, b); best = (0, 0, c0)
    for dy in dys:
        for dx in dxs:
            if dy == 0 and dx == 0:
                continue
            aa = a[max(0, dy):a.shape[0] + min(0, dy), max(0, dx):a.shape[1] + min(0, dx)]
            bb = b[max(0, -dy):b.shape[0] + min(0, -dy), max(0, -dx):b.shape[1] + min(0, -dx)]
            c = _corr(aa, bb)
            if c > best[2]:
                best = (dy, dx, c)
    return round(c0, 3), [best[0], best[1]], round(best[2], 3)


def bands(diff, top=TOP, thresh=0.05, gap=8):
    rowfrac = diff.mean(axis=1); out = []; start = None
    for y, v in enumerate(rowfrac):
        if v > thresh and start is None:
            start = y
        if v <= thresh and start is not None:
            out.append([start + top, y + top]); start = None
    if start is not None:
        out.append([start + top, len(rowfrac) + top])
    merged = []
    for b in out:
        if merged and b[0] - merged[-1][1] < gap:
            merged[-1][1] = b[1]
        else:
            merged.append(b)
    return merged


def frame_drift(mac_snap, lin_tree):
    """[(apple y, dy, dh, label)] for elements both sides name the same (Apple: agent-device snap JSON; Frostline: look --raw)"""
    try:
        m = json.loads(Path(mac_snap).read_text())['data']['nodes']
        lin = json.loads(Path(lin_tree).read_text())
    except (OSError, ValueError, KeyError, TypeError):
        return []
    mm = {}
    for n in m:
        lab = (n.get('label') or '').strip().lower()
        if lab and n.get('rect'):
            mm.setdefault(lab, n['rect'])
    out = []
    for n in lin if isinstance(lin, list) else []:
        lab = (n.get('label') or '').strip().lower()
        f = n.get('f')
        if lab in mm and f and len(f) == 4:
            r = mm[lab]
            out.append((round(r['y'], 2), round(f[1] - r['y'], 2), round(f[3] - r['height'], 2), lab[:40]))
    return sorted(out)


def main(argv=None):
    import numpy as np
    from PIL import Image, ImageDraw
    ap = argparse.ArgumentParser(prog='parity_triage.py')
    ap.add_argument('--board', required=True); ap.add_argument('--runs', required=True); ap.add_argument('--out', required=True)
    ap.add_argument('--apps', nargs='*')
    a = ap.parse_args(argv)
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    rows = []
    for f in sorted(Path(a.board).glob('*.parity.json')):
        d = json.loads(f.read_text()); app = d['app']
        if a.apps and app not in a.apps:
            continue
        runs = sorted(Path(a.runs).glob('*-flow-%s' % app))
        if not runs or not d.get('capture'):
            continue
        lin = runs[-1] / app; cap = Path(d['capture']) / 'mac'
        sheet = []
        for s in d['steps']:
            if s.get('result') == 'agree':
                continue
            mp, lp = cap / (s['step'] + '.png'), lin / (s['step'] + '.png')
            if not mp.is_file() or not lp.is_file():
                rows.append({'app': app, 'step': s['step'], 'result': s.get('result'), 'note': 'a PNG is missing'})
                continue
            mi, li = _img(mp), _img(lp)
            ga = np.asarray(mi.convert('L'), float); gb = np.asarray(li.convert('L'), float)
            A, B = ga[TOP:H1 - BOT], gb[TOP:H1 - BOT]
            c0, shift, cb = best_shift(A, B)
            diff = np.abs(A - B) > 24
            drift = frame_drift(cap / ('snap-%s.json' % s['step']), lin / ('%s.tree.json' % s['step']))
            rows.append({'app': app, 'step': s['step'], 'result': s.get('result'), 'ssim': s.get('ssim'), 'pixel_diff': s.get('pixel_diff'),
                         'recall': s.get('recall'), 'missing': s.get('missing'), 'corr0': c0, 'best_shift': shift, 'corr_best': cb,
                         'diff_frac': round(float(diff.mean()), 3), 'bands': bands(diff)[:6],
                         'lum': [round(float(A.mean())), round(float(B.mean()))], 'frame_drift': drift[:24]})
            dimg = Image.fromarray(np.clip(np.abs(ga - gb) * 3, 0, 255).astype(np.uint8)).convert('RGB')
            sheet.append((s['step'], mi, li, dimg))
        if sheet:
            w, h = W1 // 2, H1 // 2
            S = Image.new('RGB', (w * 3 + 20, (h + 18) * len(sheet)), 'white'); dr = ImageDraw.Draw(S)
            for i, (st, mi, li, dimg) in enumerate(sheet):
                y = i * (h + 18)
                dr.text((4, y + 2), '%s %s   [Apple | Frostline | diff x3]' % (app, st), fill='black')
                for j, im in enumerate((mi, li, dimg)):
                    S.paste(im.resize((w, h), Image.LANCZOS), (j * (w + 10), y + 16))
            S.save(out / ('%s.sheet.png' % app))
    (out / 'triage.json').write_text(json.dumps(rows, indent=1))
    print(json.dumps({'steps': len(rows), 'apps': len({r['app'] for r in rows}), 'out': str(out)}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
