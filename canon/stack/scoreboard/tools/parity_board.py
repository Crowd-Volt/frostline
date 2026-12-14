#!/usr/bin/env python3
"""parity_board.py: parity with Apple's simulator, scored per app and overall (lab 4, parity plan 11-16).

Same bundle, same steps, on Apple's simulator (stored Mac captures) and on Frostline. The headline is the dangerous direction:
steps that pass on Frostline but fail on Apple (false pass); the annoying direction (fails on Frostline, passes on Apple: false
fail) is counted separately; steps where both ran but the screens disagree are "diverge". Output is machine readable: one JSON
per app and summary.json (canon gates on it), plus SUMMARY.md whose first line is the false-pass count.

The parity store (captures are a release input): STORE/<runtime>/<xcode>/<app-id>/ holds app.tar.gz, mac/, SHA256SUMS over every
file and CAPTURE.json; STORE/INDEX.json lists every app with the sha256 of its SHA256SUMS, and its own sha256 pins the capture
set a board used. An app whose SHA256SUMS does not verify is refused.

  parity_board.py store-add SRC... --store S --runtime ios26.5-23F77 [--xcode xcode27.2] [--source TEXT]
                                                  SRC = a Mac app dir or a .tar.gz of one (AppleDouble files dropped)
  parity_board.py store-index --store S [--set N] (re)write INDEX.json (or INDEX.<N>.json for a labelled set); prints its sha256
  parity_board.py store-add-set OUT --store S --runtime R --xcode X --set N --seed JSON   a ParityHarness batch as a labelled set
  parity_board.py store-verify --store S          every app against its SHA256SUMS
  parity_board.py score --results DIR... --store S --out OUT --kit LABEL [--masks MASKS.json] [--rescore-only]
                                                  one <app>.parity.json per *.diffsmoke.json + summary.json + SUMMARY.md
  parity_board.py score-xct --mac DIR --lin DIR --out OUT --kit LABEL [--masks M] [--store S] [--apps A..]
                                                  board v2: the ParityHarness XCUITest on both sides, per step and per element

score-xct results per step: agree (every check present agrees), diverge (a check failed), blank (Frostline's capture is one
colour, nothing drawn: never an agreement, counted as compared), false_pass / false_fail / both_fail (the step's own result
differs), no_valid_mac_reference (audited in parity-masks.json, or the Mac capture is itself one colour; not compared).

Modes per step (recorded in each step row):
  strict   both screenshots available: SSIM at 1x points (grey, unblurred, masks applied) >= IMG_T and the share of unmasked
           pixels that differ by more than PIX_D <= PIX_FRAC; tree: recall of Apple's labels in Frostline's >= TREE_T
  coarse   no Apple PNG (re-score of stored diffsmoke rows only): diffsmoke's layout SSIM >= COARSE_IMG_T and recall >= TREE_T.
           Labelled; never mixed with strict in one number without saying so.
Stored captures record each side's screens, not each side's step results, so in stored mode the directions mean: false pass =
Frostline has a non-blank screen where Apple's is blank, or the Mac run was not valid (mac-results.row) and Frostline's screen
differs from Apple's (Frostline went on where Apple's run did not); false fail = Apple has the step and Frostline never reached it
or drew it blank. Both present but different on a valid Mac run = diverge (no direction).
Exact per-step directions come from captures with XCUITest/Maestro results (Mac batch 1).
"""
import argparse
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
import device_size  # noqa: E402

W1, H1 = device_size.DEFAULT   # points; score_xct sets them from the capture set (device_size.size_of_set)
TOP_PT, BOTTOM_PT = 54, 34          # the pre-sizes status-bar height + island, home indicator: always masked; the image
                                    # compare now takes the status bar's height from device_size.status_bar_pt per size
IMG_T = 0.92                        # strict SSIM at 1x
PIX_D, PIX_FRAC = 24, 0.01          # strict per-pixel: no grey value within 24 in the other image's 3x3 neighbourhood (a 1 px
                                    # shift is antialiasing, not layout) on more than 1 % of unmasked pixels = differ
COARSE_IMG_T = 0.90                 # diffsmoke's layout SSIM (blurred, half scale) when no Apple PNG is stored
TREE_T = 0.90                       # recall of Apple's on-screen labels
VERSION = 1
SCALE = 1                           # compare size in pixels per point: 1 = downscale Apple's @3x PNG to 402x874 (day 1-2 boards);
                                    # 3 = compare at Apple's native 1206x2622 (a Frostline kit that renders 3x; a 1x Frostline PNG is
                                    # upscaled and will differ on every edge). Set by --scale; masks and margins scale with it.


def sha(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()


# ------------------------------------------------------------------------------------------------------------------ store

def _sums(app_dir):
    out = {}
    for line in (Path(app_dir) / 'SHA256SUMS').read_text().splitlines():
        m = re.match(r'([0-9a-f]{64})\s+\*?(.+)$', line.strip())
        if m:
            name = m.group(2)
            out[name[2:] if name.startswith('./') else name] = m.group(1)   # lab 4 t102: lstrip('./') ate the dot of './.t0'
    return out


def verify_app(app_dir):
    """[] when every file listed in SHA256SUMS matches and every file is listed (but SHA256SUMS/CAPTURE.json), else problems"""
    app_dir = Path(app_dir)
    if not (app_dir / 'SHA256SUMS').is_file():
        return ['no SHA256SUMS']
    sums, probs = _sums(app_dir), []
    try:   # sidecars: files the Mac shipped beside SHA256SUMS (mac-results.row), pinned in CAPTURE.json with their source
        side = json.loads((app_dir / 'CAPTURE.json').read_text()).get('sidecars') or {}
    except (OSError, ValueError):
        side = {}
    for rel, rec in side.items():
        p = app_dir / rel
        if not p.is_file() or sha(p) != rec.get('sha256'):
            probs.append('sidecar differs or missing: ' + rel)
    sums = dict(sums, **{rel: None for rel in side})
    for rel, d in sums.items():
        if d is None:
            continue
        p = app_dir / rel
        if not p.is_file():
            probs.append('missing: ' + rel)
        elif sha(p) != d:
            probs.append('differs: ' + rel)
    for p in sorted(app_dir.rglob('*')):
        rel = str(p.relative_to(app_dir))
        if p.is_file() and rel not in sums and rel not in ('SHA256SUMS', 'CAPTURE.json'):
            probs.append('unlisted: ' + rel)
    return probs


def _drop_appledouble(root):
    for p in list(Path(root).rglob('._*')):
        if p.is_file():
            p.unlink()


def store_add(srcs, store, runtime, xcode, source, ignore=()):
    store = Path(store)
    rows = []
    for src in srcs:
        src = Path(src)
        tmp = Path(tempfile.mkdtemp(prefix='.add-', dir=store))
        try:
            if src.is_dir():
                shutil.copytree(src, tmp / src.name, symlinks=True)
            else:
                with tarfile.open(src) as t:
                    t.extractall(tmp, filter='data')
            _drop_appledouble(tmp)
            apps = [p for p in tmp.iterdir() if p.is_dir()]
            for app in apps:
                dropped = []
                for rel in ignore:   # lab-made files next to a Mac capture (diffsmoke's stamped flow.json etc.): named, recorded
                    q = app / rel
                    if q.is_file() and rel not in _sums(app):
                        q.unlink(); dropped.append(rel)
                probs = verify_app(app)
                if probs:
                    rows.append({'app': app.name, 'added': False, 'why': probs[:5]})
                    continue
                xc = xcode
                if not xc:
                    b = (app / 'BUILD.md').read_text(errors='replace') if (app / 'BUILD.md').exists() else ''
                    m = re.search(r'Xcode\s+([0-9.]+)', b)
                    xc = 'xcode' + m.group(1) if m else 'xcode-unknown'
                dest = store / runtime / xc / app.name
                if dest.exists():
                    if verify_app(dest) == [] and _sums(dest) == _sums(app):
                        rows.append({'app': app.name, 'added': False, 'why': ['already in the store, same SHA256SUMS'], 'path': str(dest)})
                        continue
                    raise SystemExit('parity store: %s exists with other content; refusing to replace a capture' % dest)
                dest.parent.mkdir(parents=True, exist_ok=True)
                (app / 'CAPTURE.json').write_text(json.dumps({
                    'app': app.name, 'runtime': runtime, 'xcode': xc, 'source': source or str(src),
                    'added': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'sums_sha256': sha(app / 'SHA256SUMS'),
                    'bundle_sha256': _sums(app).get('app.tar.gz'), 'dropped_unlisted': dropped}, indent=1))
                os.replace(app, dest)
                rows.append({'app': app.name, 'added': True, 'path': str(dest)})
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    return rows


def store_sidecar(store, app, src, source):
    """add a file the Mac shipped beside an app's SHA256SUMS (e.g. mac-results.row) to a stored app, pinned in CAPTURE.json"""
    d = store_apps(store).get(app)
    if d is None:
        raise SystemExit('parity store: no app %s' % app)
    src = Path(src); dest = d / src.name
    if src.name in _sums(d) or src.name in ('SHA256SUMS', 'CAPTURE.json'):
        raise SystemExit('parity store: %s is already a capture file' % src.name)
    cap = json.loads((d / 'CAPTURE.json').read_text())
    side = cap.setdefault('sidecars', {})
    if dest.exists() and side.get(src.name, {}).get('sha256') == sha(dest) and sha(src) == sha(dest):
        return {'app': app, 'sidecar': src.name, 'added': False, 'why': 'same file already pinned'}
    shutil.copyfile(src, dest)
    side[src.name] = {'sha256': sha(dest), 'source': source or str(src),
                      'added': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}
    (d / 'CAPTURE.json').write_text(json.dumps(cap, indent=1))
    return {'app': app, 'sidecar': src.name, 'added': True}


def _capture_set(d):
    try:
        return json.loads((Path(d) / 'CAPTURE.json').read_text()).get('set')
    except (OSError, ValueError):
        return None


def store_apps(store, capture_set=None):
    """{app-id: dir} for every app dir in the store (runtime/xcode/app) of one capture set (None = the unlabelled wave 6
    en-GB set behind INDEX.json); '_set' dirs hold a set's shared files and are not apps"""
    out = {}
    for d in sorted(Path(store).glob('*/*/*')):
        if d.is_dir() and not d.name.startswith('_') and (d / 'SHA256SUMS').exists() and _capture_set(d) == capture_set:
            out[d.name] = d
    return out


def index_name(capture_set=None):
    return 'INDEX.json' if not capture_set else 'INDEX.%s.json' % capture_set


def store_add_set(src, store, runtime, xcode, capture_set, seed, source, ignore=('result.xcresult',)):
    """add one ParityHarness batch (Mac batch layout: OUT/SHA256SUMS over apps/<app>/..., env/, build/, motion/, video/ ...)
    as a LABELLED capture set: STORE/RUNTIME/XCODE@SET/<app>/ with the app's own SHA256SUMS (split from the batch's) and
    STORE/RUNTIME/XCODE@SET/_set/ with the rest. Every CAPTURE.json carries the set name and the device seed, so a pinned
    en-US/UTC set never mixes silently with the en-GB wave 6 set; each set has its own INDEX (index_name)."""
    src, store = Path(src), Path(store)
    sums = _sums(src)
    probs = [('missing: ' + r) for r in sums if not (src / r).is_file()]
    probs += [('differs: ' + r) for r in sums if (src / r).is_file() and sha(src / r) != sums[r]]
    if probs:
        raise SystemExit('parity store: batch does not match its SHA256SUMS: %s' % probs[:5])
    root = store / runtime / ('%s@%s' % (xcode, capture_set))
    if root.exists():
        raise SystemExit('parity store: %s exists; refusing to replace a capture set' % root)
    groups = {}
    for rel, d in sums.items():
        parts = rel.split('/')
        key = parts[1] if parts[0] == 'apps' and len(parts) > 2 else '_set'
        groups.setdefault(key, {})['/'.join(parts[2:]) if key != '_set' else rel] = (rel, d)
    unlisted = sorted(str(p.relative_to(src)) for p in src.rglob('*') if p.is_file() and not p.name.startswith('._')
                      and str(p.relative_to(src)) not in sums and p.name != 'SHA256SUMS'
                      and not any(x in p.parts for x in ignore))
    dropped = sorted({str(p.relative_to(src)).split('/' + x)[0] + '/' + x for x in ignore for p in src.rglob(x)})
    tmp = Path(tempfile.mkdtemp(prefix='.addset-', dir=store))
    rows = []
    try:
        now = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
        for key, files in sorted(groups.items()):
            d = tmp / key
            for rel_in, (rel_src, digest) in files.items():
                q = d / rel_in; q.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src / rel_src, q)
            (d / 'SHA256SUMS').write_text(''.join('%s  ./%s\n' % (files[r][1], r) for r in sorted(files)))
            (d / 'CAPTURE.json').write_text(json.dumps({
                'app': key, 'runtime': runtime, 'xcode': xcode, 'set': capture_set, 'seed': seed,
                'source': source or str(src), 'added': now, 'sums_sha256': sha(d / 'SHA256SUMS'),
                'batch_sums_sha256': sha(src / 'SHA256SUMS'),
                'dropped_unlisted': (dropped + unlisted) if key == '_set' else []}, indent=1))
            probs = verify_app(d)
            if probs:
                raise SystemExit('parity store: split %s does not verify: %s' % (key, probs[:5]))
            rows.append({'app': key, 'files': len(files)})
        root.parent.mkdir(parents=True, exist_ok=True)
        os.replace(tmp, root)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return {'set': capture_set, 'path': str(root), 'apps': rows, 'dropped_unlisted': dropped + unlisted}


def store_index(store, capture_set=None):
    store = Path(store)
    apps, bad = [], []
    for name, d in store_apps(store, capture_set).items():
        probs = verify_app(d)
        if probs:
            bad.append({'app': name, 'why': probs[:5]})
            continue
        rel = d.relative_to(store)
        apps.append({'app': name, 'path': str(rel), 'runtime': rel.parts[0], 'xcode': rel.parts[1], 'sums_sha256': sha(d / 'SHA256SUMS'),
                     'capture_sha256': sha(d / 'CAPTURE.json') if (d / 'CAPTURE.json').exists() else None})
    doc = {'version': VERSION, 'apps': apps, 'refused': bad}
    if capture_set:
        doc['set'] = capture_set
        seeds = {json.dumps(json.loads((d / 'CAPTURE.json').read_text()).get('seed'), sort_keys=True)
                 for d in store_apps(store, capture_set).values()}
        doc['seed'] = json.loads(seeds.pop()) if len(seeds) == 1 else sorted(seeds)
        doc['set_files'] = []
        for d in sorted(store.glob('*/*@%s/_set' % capture_set)):
            probs = verify_app(d)
            doc['set_files'].append({'path': str(d.relative_to(store)), 'sums_sha256': sha(d / 'SHA256SUMS'), 'ok': not probs})
    p = store / index_name(capture_set)
    tmp = p.with_name('.' + p.name + '.tmp')
    tmp.write_text(json.dumps(doc, indent=1, sort_keys=True) + '\n')
    os.replace(tmp, p)
    return doc, sha(p)


# ------------------------------------------------------------------------------------------------------------------ images

def _px(v):
    return int(round(v * SCALE))


def _load_grey(path):
    from PIL import Image
    import numpy as np
    im = Image.open(path).convert('L')
    size = (_px(W1), _px(H1))
    if im.size != size:
        im = im.resize(size, Image.BILINEAR)
    return np.asarray(im, dtype=np.float64)


def _mask(masks):
    import numpy as np
    W, H = _px(W1), _px(H1)
    m = np.zeros((H, W), dtype=bool)
    m[:_px(device_size.status_bar_pt((W1, H1))), :] = True   # t117: the status bar's own height per device size
    m[H - _px(BOTTOM_PT):, :] = True
    for r in masks or ():
        x, y, w, h = (_px(v) for v in (r['x'], r['y'], r['w'], r['h']))
        m[max(0, y):max(0, y + h), max(0, x):max(0, x + w)] = True
    return m


def _box(a, k=7):
    import numpy as np
    c = np.cumsum(np.cumsum(np.pad(a, ((1, 0), (1, 0))), 0), 1)
    return (c[k:, k:] - c[:-k, k:] - c[k:, :-k] + c[:-k, :-k]) / (k * k)


def strict_pair(mac_png, lin_png, masks=()):
    """(ssim, differing pixel share) at 1x with masked regions equal on both sides"""
    import numpy as np
    a, b, m = _load_grey(mac_png), _load_grey(lin_png), _mask(masks)
    a = a.copy(); b = b.copy()
    a[m] = 0; b[m] = 0
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
    mu_a, mu_b = _box(a), _box(b)
    va, vb, cov = _box(a * a) - mu_a ** 2, _box(b * b) - mu_b ** 2, _box(a * b) - mu_a * mu_b
    s = ((2 * mu_a * mu_b + c1) * (2 * cov + c2)) / ((mu_a ** 2 + mu_b ** 2 + c1) * (va + vb + c2))
    keep = ~_box(m.astype(np.float64)).astype(bool)   # windows that touch no masked pixel
    ssim = float(s[keep].mean()) if keep.any() else 1.0
    diff = float((_far(a, b) & _far(b, a) & ~m).sum() / max(1, (~m).sum()))
    return round(ssim, 4), round(diff, 4)


def _far(a, b):
    """pixels of A with no value of B within PIX_D in B's 3x3 neighbourhood (MEASURED parity d1: text antialiasing after the
    Mac's 3x -> 1x scale differs by a pixel on every glyph edge; a layout shift of 3 pt or a new shape still counts)"""
    import numpy as np
    p = np.pad(b, 1, mode='edge')
    stack = [p[dy:dy + b.shape[0], dx:dx + b.shape[1]] for dy in range(3) for dx in range(3)]
    lo, hi = np.min(stack, axis=0), np.max(stack, axis=0)
    return (a < lo - PIX_D) | (a > hi + PIX_D)


# ------------------------------------------------------------------------------------------------------------------ board

def _step_png(app_dir, mac_png):
    if not app_dir or not mac_png:
        return None
    p = Path(app_dir) / 'mac' / mac_png
    return p if p.is_file() else None


def score_app(ds, app_dir, masks):
    """one app's parity row from its diffsmoke result (and the stored Apple PNGs when there are any)"""
    lin_dir = Path(ds.get('lin_dir') or '')
    mac_valid = bool(ds.get('mac_valid'))
    rows, counts = [], {'compared': 0, 'agree': 0, 'false_pass': 0, 'false_fail': 0, 'diverge': 0, 'strict': 0, 'coarse': 0}
    for s in ds.get('steps') or []:
        step = s.get('step') or ''
        lin_png = lin_dir / (step + '.png') if step else None
        # diffsmoke lists Apple's steps: 'missing' = Apple has the step, Frostline never reached it
        lin_ok = s.get('verdict') != 'missing' and not step.endswith('-mac-only') and bool(lin_png and lin_png.is_file()) \
            and s.get('linux_blank') is not True
        mac_ok = s.get('mac_blank') is not True
        row = {'step': step}
        if lin_ok and not mac_ok:
            row['result'] = 'false_pass'
        elif mac_ok and not lin_ok:
            row['result'] = 'false_fail' if mac_valid else 'both_fail'
        elif not mac_ok and not lin_ok:
            row['result'] = 'both_fail'
        else:
            mp = _step_png(app_dir, s.get('mac_png'))
            recall = s.get('recall')
            tree_ok = recall is None or (s.get('mac_labels') or 0) < 3 or recall >= TREE_T
            if mp is not None:
                ssim, diff = strict_pair(mp, lin_png, masks)
                img_ok = ssim >= IMG_T and diff <= PIX_FRAC
                row.update(mode='strict', ssim=ssim, pixel_diff=diff)
                counts['strict'] += 1
            else:
                img_ok = (s.get('ssim') or 0) >= COARSE_IMG_T
                row.update(mode='coarse', ssim_layout=s.get('ssim'))
                counts['coarse'] += 1
            row.update(recall=recall, image_ok=img_ok, tree_ok=tree_ok, missing=(s.get('missing') or [])[:5])
            # a Mac run that was not valid (stuck, blank later): where Frostline's screen differs, Frostline went on where Apple
            # did not: the dangerous direction; where they match, both reached the same state
            row['result'] = 'agree' if img_ok and tree_ok else ('diverge' if mac_valid else 'false_pass')
        if row['result'] != 'both_fail':
            counts['compared'] += 1
            counts[row['result']] += 1
        rows.append(row)
    score = round(counts['agree'] / counts['compared'], 4) if counts['compared'] else None
    return {'version': VERSION, 'app': ds.get('app') or ds.get('name'), 'mac_valid': mac_valid, 'kit': ds.get('kit'),
            'diffsmoke_primary': ds.get('primary'), 'score': score, **counts, 'steps': rows,
            'capture': str(app_dir) if app_dir else None,
            'capture_sums_sha256': sha(Path(app_dir) / 'SHA256SUMS') if app_dir else None}


def _known_md(known_path):
    """the known-divergence rows (parity-known.json beside the scoreboard unless given), for SUMMARY.md and summary.json"""
    p = Path(known_path) if known_path else Path(__file__).resolve().parents[1] / 'parity-known.json'
    try:
        rows = json.loads(p.read_text()).get('rows') or []
    except (OSError, ValueError):
        return [], []
    md = ['', '## Known divergences (%d, from %s)' % (len(rows), p.name), '', '| row | Apple | Frostline | owner |', '|---|---|---|---|']
    md += ['| %s | %s | %s | %s |' % (r.get('id'), r.get('apple'), r.get('frostline'), r.get('owner')) for r in rows]
    return md, [r.get('id') for r in rows]


def score(results, store, out, kit, masks_path, rescore_only, known=None):
    out = Path(out); out.mkdir(parents=True, exist_ok=True)
    masks = json.loads(Path(masks_path).read_text()) if masks_path else {}
    apps = store_apps(store) if store else {}
    index_sha = sha(Path(store) / 'INDEX.json') if store and (Path(store) / 'INDEX.json').exists() else None
    refused, rows = [], []
    for f in sorted(p for d in results for p in glob.glob(str(Path(d) / '*.diffsmoke.json'))):
        ds = json.loads(Path(f).read_text())
        name = ds.get('app') or Path(f).name.split('.')[0]
        app_dir = None if rescore_only else apps.get(name)
        if app_dir is not None:
            probs = verify_app(app_dir)
            if probs:
                refused.append({'app': name, 'why': probs[:5]})
                continue
        r = score_app(ds, app_dir, (masks.get('*') or []) + (masks.get(name) or []))
        r['kit_label'] = kit
        (out / (name + '.parity.json')).write_text(json.dumps(r, indent=1))
        rows.append(r)
    tot = {k: sum(r[k] for r in rows) for k in ('compared', 'agree', 'false_pass', 'false_fail', 'diverge', 'strict', 'coarse')}
    scored = [r['score'] for r in rows if r['score'] is not None]
    summary = {'version': VERSION, 'kit': kit, 'false_pass': tot['false_pass'],
               'overall': round(sum(scored) / len(scored), 4) if scored else None, 'apps': len(rows), **tot,
               'mode': 'coarse (stored diffsmoke rows, no Apple PNGs)' if rescore_only or not tot['strict'] else
                       ('strict' if not tot['coarse'] else 'mixed: strict %d steps, coarse %d' % (tot['strict'], tot['coarse'])),
               'store_index_sha256': index_sha, 'refused': refused,
               'per_app': [{k: r[k] for k in ('app', 'score', 'false_pass', 'false_fail', 'diverge', 'agree', 'compared', 'mac_valid')}
                           for r in rows],
               'thresholds': {'IMG_T': IMG_T, 'PIX_D': PIX_D, 'PIX_FRAC': PIX_FRAC, 'COARSE_IMG_T': COARSE_IMG_T, 'TREE_T': TREE_T},
               'compare_scale': SCALE}
    (out / 'summary.json').write_text(json.dumps(summary, indent=1))
    md = ['**False passes (pass on Frostline, fail on Apple): %d** across %d apps' % (tot['false_pass'], len(rows)), '',
          '# Parity board: %s' % kit, '',
          '- overall score %s (mean of per-app agree/compared); false fails %d; diverge %d; agree %d of %d compared steps' % (
              summary['overall'], tot['false_fail'], tot['diverge'], tot['agree'], tot['compared']),
          '- mode: %s; capture store INDEX sha256 %s' % (summary['mode'], index_sha or '(none: re-score of stored rows)'),
          '- refused (capture does not verify): %s' % (', '.join(x['app'] for x in refused) or 'none'), '',
          '| app | score | false pass | false fail | diverge | agree/compared |', '|---|---:|---:|---:|---:|---:|']
    for r in sorted(rows, key=lambda r: (-r['false_pass'], r['score'] if r['score'] is not None else 2, r['app'])):
        md.append('| %s%s | %s | %d | %d | %d | %d/%d |' % (r['app'], '' if r['mac_valid'] else ' (Mac run not valid)',
                  r['score'] if r['score'] is not None else '-', r['false_pass'], r['false_fail'], r['diverge'], r['agree'], r['compared']))
    kmd, kids = _known_md(known)
    summary['known_divergences'] = kids
    (out / 'summary.json').write_text(json.dumps(summary, indent=1))
    (out / 'SUMMARY.md').write_text('\n'.join(md + kmd) + '\n')
    return summary


# ------------------------------------------------------------------------------------------------------- board v2 (XCUITest)
# Mac batch 1 (inbox/lab4/parity/mac-batch-1): the same ParityHarness XCUITest runs on Apple's simulator and on Frostline and
# writes, per app, <app>/steps.jsonl (one result per step: ok, why, settle), <app>/<step>.png, <app>/<step>.tree.json (the
# XCUITest snapshot flattened: type_raw, id, label, value, frame, enabled, selected, hittable for interactive nodes) and
# motion-<step>.jsonl (the motion export: Frostline's observer on Linux, ParityMotion.dylib on Apple's simulator).
# score-xct compares the two sides step by step:
#   (c) direction  mac ok / lin ok: both ok -> compared; lin ok and mac not -> false_pass; mac ok and lin not -> false_fail
#   (a) tree       per Apple element (type, id, label; namesakes are paired by place, not tree order): present, hittable (both
#                  directions), frame within FRAME_PT, enabled; Frostline-only elements are counted as extra
#   (b) image      strict_pair at 1x points (as v1), landscape aware
#   (e) behaviour  every element whose id has a probe prefix (env., sheets., alerts., pickers., kb., late., nav., motion.)
#                  must carry the same label: the probe echoes its state there
#   (d) motion     for the elements that moved most on Apple's side: per channel the largest move, same class, duration
#                  within MOTION_DT (one 60 Hz frame), end value within 0.5 pt / 0.01, spring damping ratio within 5 %
# A compared step agrees when every check present agrees; otherwise it diverges, and the row names which checks failed.
FRAME_PT = 2.0
MOTION_DT = 1 / 60
PROBE_PREFIXES = ('env.', 'sheets.', 'alerts.', 'pickers.', 'kb.', 'late.', 'nav.', 'motion.')
FOLDS = ()   # (regex, replacement) pairs applied to labels on both sides (dates, units); none by default
RULES_PATH = Path(__file__).resolve().parents[1] / 'parity-masks.json'
NO_VALID_MAC_REFERENCE = 'no_valid_mac_reference'
LIVE_NUM = re.compile(r'\d[\d.,]*\s?[KMB]?(?![A-Za-z])')


def load_rules(path=None):
    """lab 4 t93: the step rules (parity-masks.json beside the scoreboard unless given; 'none' = no rules) and their sha256.
    A rule = {id, app, step (regexes), reason, lines_may_differ (see emptied_lines), regions: [[x, y, w, h] points], image_regions (default: regions), keep: [element
    name regexes regions never drop], live_labels: [regexes], fold_labels: [[regex, replacement]] (t117: fold the matched text,
    e.g. a random UUID, on both sides and mask the folded label's own frame in the image), fold_line_only: true (a folded text
    is as wide as its words: only its line and height are compared, not its x and width)}: a step whose screen is not
    deterministic on either side (a looping animation, a list from a live server) is compared outside those parts only; the
    board lists every masked step."""
    if path == 'none':
        return [], None
    p = Path(path) if path else RULES_PATH
    if not p.is_file():
        return [], None
    raw = p.read_bytes()
    return json.loads(raw).get('rules', []), hashlib.sha256(raw).hexdigest()


def step_rules(rules, app, step):
    return [r for r in rules or () if not r.get(NO_VALID_MAC_REFERENCE)
            and re.fullmatch(r.get('app', '.*'), app) and re.fullmatch(r.get('step', '.*'), step)]


def invalid_mac_references(rules, index_sha):
    """Exact step identities tied to an audited pinned Mac index."""
    return {(r['app'], r['step']): r['reason'] for r in rules or ()
            if r.get(NO_VALID_MAC_REFERENCE) is True and index_sha and r['index_sha256'] == index_sha}


def _in_regions(frame, regions):
    """the element's centre lies in one of the regions"""
    if not frame or len(frame) != 4:
        return False
    cx, cy = frame[0] + frame[2] / 2.0, frame[1] + frame[3] / 2.0
    return any(x <= cx <= x + w and y <= cy <= y + h for x, y, w, h in regions)


LINE_TYPES = ('staticText', 'button', 'link', 'textField', 'secureTextField', 'searchField', 'switch', 'cell', 'tab',
              'menuItem', 'segmentedControl', 'slider')
LINE_MAX_PT = 200   # a taller element is a container, not a line
LINE_PT = 2


def emptied_lines(rules, mac, lin, mac_img=None, lin_img=None, screen=(402.0, 874.0)):
    """what a `regions` rule may NOT hide: a line Apple drew and Linux left empty. The region leaves out what a line says
    (live, random or clock content); for each text or control in it that Apple drew, Linux must still have a labelled element
    on the same line (top and height within LINE_PT, overlapping across) and, with both pictures, ink in Apple's frame. A feed
    that never loaded fails although its elements and pixels are masked. A rule opts out with `lines_may_differ` only when
    the NUMBER or place of the lines itself varies. mac / lin: the nodes before the rules ('frame' or 'f')."""
    import drawn
    regions = [r for ru in rules or () if not ru.get('lines_may_differ') for r in ru.get('regions') or ()]
    if not regions:
        return []
    if mac_img is not None and lin_img is not None and mac_img.size != lin_img.size:
        mac_img = mac_img.resize(lin_img.size)
    here = [x.get('f') or x.get('frame') for x in lin or () if x.get('label')]
    here = [f for f in here if f and len(f) == 4]
    out = []
    for n in mac or ():
        f = n.get('frame')
        if n.get('type') not in LINE_TYPES or not _in_regions(f, regions) or f[3] > LINE_MAX_PT:
            continue
        sx, sy = 402.0 / screen[0], 874.0 / screen[1]   # drawn.py measures in 402x874 points
        box = {'f': [f[0] * sx, f[1] * sy, f[2] * sx, f[3] * sy]}
        if mac_img is not None and not drawn.drawn(None, box, mac_img):
            continue
        line = any(abs(g[1] - f[1]) <= LINE_PT and abs(g[3] - f[3]) <= LINE_PT and g[0] < f[0] + f[2] and f[0] < g[0] + g[2]
                   for g in here)
        if not line or (lin_img is not None and drawn.drawn(None, box, lin_img) is False):
            out.append('empty line under a rule: %s %r' % (n.get('type'), n.get('label') or n.get('id')))
    return out


def apply_step_rules(rules, nodes):
    """(nodes compared, image masks from the rules, counts): elements inside a rule region are left out; a live label (regex)
    keeps the element with its numbers folded to '#', and its frame is masked in the image; a fold_labels pattern
    ([[regex, replacement]], lab 4 t117) keeps the element with the matched text folded (a random UUID) and masks its
    frame in the image the same way; with a rule's fold_line_only a folded element's x and width are not compared (its words set them), its line and height are"""
    regions = [tuple(r) for ru in rules for r in ru.get('regions') or ()]
    live = [re.compile(x) for ru in rules for x in ru.get('live_labels') or ()]
    folds = [(re.compile(x), rep) for ru in rules for x, rep in ru.get('fold_labels') or ()]
    line_only = any(ru.get('fold_line_only') for ru in rules)   # a folded text (a clock, a date) is as wide as its words: only its line and height are compared
    keep = [re.compile(x) for ru in rules for x in ru.get('keep') or ()]   # element names ("type 'label'") regions never drop
    out, masks, dropped, folded = [], [], 0, 0
    for n in nodes:
        name = '%s %r' % (n.get('type'), ' '.join(str(n.get('label') or n.get('id') or '').split()))
        if n.get('type') not in ('application', 'window') and _in_regions(n.get('frame'), regions) and \
                not any(rx.fullmatch(name) for rx in keep):
            dropped += 1
            continue
        lab = str(n.get('label') or '')
        squashed = ' '.join(lab.split())
        if lab and any(rx.fullmatch(squashed) for rx in live):
            n = dict(n, label=LIVE_NUM.sub('#', squashed)); folded += 1
            f = n.get('frame')
            if f and len(f) == 4:
                masks.append({'x': f[0], 'y': f[1], 'w': f[2], 'h': f[3]})
        elif lab and folds:
            x = squashed
            for rx, rep in folds:
                x = rx.sub(rep, x)
            if x != squashed:
                n = dict(n, label=x, folded_text=line_only); folded += 1
                f = n.get('frame')
                if f and len(f) == 4:
                    masks.append({'x': f[0], 'y': f[1], 'w': f[2], 'h': f[3]})
        out.append(n)
    img = [tuple(r) for ru in rules for r in (ru['image_regions'] if 'image_regions' in ru else ru.get('regions') or ())]
    return out, masks + [{'x': x, 'y': y, 'w': w, 'h': h} for x, y, w, h in img], {'dropped': dropped, 'live': folded}


def _steps_jsonl(d):
    out = {}
    p = Path(d) / 'steps.jsonl'
    if p.is_file():
        for line in p.read_text(errors='replace').splitlines():
            try:
                r = json.loads(line)
            except ValueError:
                continue
            out[r.get('step')] = r
    else:   # the runner could not write out/: the PARITY-STEP lines of its log
        for q in (Path(d) / 'parity-lines.txt', Path(d) / 'xcodebuild.log'):
            if q.is_file():
                for line in q.read_text(errors='replace').splitlines():
                    if line.startswith('PARITY-STEP '):
                        try:
                            r = json.loads(line[len('PARITY-STEP '):])
                        except ValueError:
                            continue
                        out[r.get('step')] = r
                break
    return out


def _fold_label(x):
    x = ' '.join(str(x or '').split())
    for rx, rep in FOLDS:
        x = re.sub(rx, rep, x)
    return x


def _tree_nodes(path):
    try:
        doc = json.loads(Path(path).read_text())
    except (OSError, ValueError):
        return None
    nodes = doc.get('nodes') if isinstance(doc, dict) else doc
    return nodes if isinstance(nodes, list) else None


def _keyed(nodes):
    """{(type_raw, id, label, k): node} for nodes that name themselves (an id or a label); k = occurrence in tree order"""
    out, seen = {}, {}
    for n in nodes:
        t, i, l = n.get('type_raw'), n.get('id') or '', _fold_label(n.get('label'))
        if i.startswith(PROBE_PREFIXES):
            l = ''   # a probe echo: its label is the value, compared as behaviour, not as identity
        if not i and not l:
            continue
        if n.get('type') in ('application', 'window'):
            continue
        base = (t, i, l)
        k = seen.get(base, 0); seen[base] = k + 1
        out[base + (k,)] = n
    return out


def _frames(a, b):
    """the two frames as compared (fold_line_only: y and height) and their largest difference in pt, None when not comparable"""
    fa, fb = a.get('frame') or [0] * 4, b.get('frame') or [0] * 4
    if (a.get('folded_text') or b.get('folded_text')) and len(fa) == 4 and len(fb) == 4:
        fa, fb = [fa[1], fa[3]], [fb[1], fb[3]]
    return fa, fb, max(abs(x - y) for x, y in zip(fa, fb)) if len(fa) == len(fb) and fa else None


def _assign(cost):
    """the least-total-cost one-to-one assignment of a rows <= columns matrix of integers: [column of row 0, ...] (Hungarian)"""
    n, m = len(cost), len(cost[0])
    u, v, p, way = [0] * (n + 1), [0] * (m + 1), [0] * (m + 1), [0] * (m + 1)
    for i in range(1, n + 1):
        p[0], j0 = i, 0
        low, used = [float('inf')] * (m + 1), [False] * (m + 1)
        while p[j0]:
            used[j0] = True
            i0, delta, j1 = p[j0], float('inf'), 0
            for j in range(1, m + 1):
                if not used[j]:
                    cur = cost[i0 - 1][j - 1] - u[i0] - v[j]
                    if cur < low[j]:
                        low[j], way[j] = cur, j0
                    if low[j] < delta:
                        delta, j1 = low[j], j
            for j in range(m + 1):
                if used[j]:
                    u[p[j]] += delta; v[j] -= delta
                else:
                    low[j] -= delta
            j0 = j1
        while j0:
            p[j0], j0 = p[way[j0]], way[j0]
    out = [0] * n
    for j in range(1, m + 1):
        if p[j]:
            out[p[j] - 1] = j - 1
    return out


def keyed_pair(mac_nodes, lin_nodes, frame_pt=FRAME_PT):
    """(mac, lin) as _keyed, the Linux side re-keyed so that equal keys are one pair. Elements pair only within one identity
    (type, id, label). Among namesakes (two map clusters "2 places") tree order differs from run to run, so they are paired by
    place: as many pairs within frame_pt as there can be, then the least total offset, then tree order."""
    m, l = _keyed(mac_nodes), _keyed(lin_nodes)
    groups = {}
    for side, d in enumerate((m, l)):
        for key in d:
            groups.setdefault(key[:3], ([], []))[side].append(key)
    out = {}
    for base, (mk, lk) in groups.items():
        partner = {}   # Linux key -> Mac key
        if mk and lk:
            def cost(i, j):
                off = _frames(m[mk[i]], l[lk[j]])[2] or 0
                return ((off > frame_pt) * 10 ** 15) + round(off * 1000) * 10 ** 6 + abs(i - j)
            if len(mk) <= len(lk):
                got = _assign([[cost(i, j) for j in range(len(lk))] for i in range(len(mk))])
                partner = {lk[j]: mk[i] for i, j in enumerate(got)}
            else:
                got = _assign([[cost(i, j) for i in range(len(mk))] for j in range(len(lk))])
                partner = {lk[j]: mk[i] for j, i in enumerate(got)}
        spare = len(mk)   # unpaired Linux elements get keys no Mac element has
        for key in lk:
            if key in partner:
                out[key] = partner[key]
            else:
                out[key] = base + (spare,); spare += 1
    return m, {out[key]: n for key, n in l.items()}


TIME_LABEL = re.compile(r'\d{1,2}:\d{2}(?:\s?[APap][Mm])?')


def drop_status_bar_clock(nodes, w=None, top_pt=None):
    """(kept nodes, dropped count), lab 4 t117: the status-bar clock ("7:21" vs "12:52") differs by the hour the capture
    ran at, not by rendering — lab 3 v166 MEASURED 33-35 of 38 parityprobe screenshots per gate run differing from the
    passing gate only in the clock box. An element whose whole label is a time and whose centre sits in the status bar's
    clock corner (left third of the screen, above the status bar's own height, device_size.status_bar_pt) is left out of
    the tree compare at every supported device size; nothing else is."""
    w = W1 if w is None else w
    top = device_size.status_bar_pt((W1, H1)) if top_pt is None else top_pt
    kept, dropped = [], 0
    for n in nodes:
        f = n.get('frame')
        lab = ' '.join(str(n.get('label') or '').split())
        if f and len(f) == 4 and lab and TIME_LABEL.fullmatch(lab) and n.get('type') not in ('application', 'window') \
                and (f[1] + f[3] / 2.0) <= top and (f[0] + f[2] / 2.0) <= w / 3.0:
            dropped += 1
            continue
        kept.append(n)
    return kept, dropped


def tree_pair(mac_nodes, lin_nodes, frame_pt=FRAME_PT):
    """per-element compare of two XCUITest snapshots (Apple's is the reference)"""
    mac_nodes, dm = drop_status_bar_clock(mac_nodes)
    lin_nodes, dl = drop_status_bar_clock(lin_nodes)
    m, l = keyed_pair(mac_nodes, lin_nodes, frame_pt)
    r = {'mac_elements': len(m), 'lin_elements': len(l), 'present': 0, 'missing': [], 'extra': [], 'frame_off': [],
         'hit_false_pass': [], 'hit_false_fail': [], 'enabled_diff': [], 'behaviour_diff': [], 'status_bar_clock': dm + dl}
    for key, a in m.items():
        b = l.get(key)
        name = '%s %r' % (a.get('type') or key[0], key[1] or key[2])
        if b is None:
            r['missing'].append(name)
            continue
        r['present'] += 1
        fa, fb, off = _frames(a, b)
        if off is not None and off > frame_pt:
            r['frame_off'].append({'element': name, 'mac': fa, 'lin': fb, 'max_pt': round(off, 3)})
        ha, hb = a.get('hittable'), b.get('hittable')
        if ha is not None and hb is not None and ha != hb:
            (r['hit_false_pass'] if hb else r['hit_false_fail']).append(name)
        if a.get('enabled') != b.get('enabled'):
            r['enabled_diff'].append({'element': name, 'mac': a.get('enabled'), 'lin': b.get('enabled')})
    for key in l:
        if key not in m:
            r['extra'].append('%s %r' % (l[key].get('type') or key[0], key[1] or key[2]))
    # behaviour: the probe's echo elements, matched by id alone (their label IS the value)
    mid = {n.get('id'): _fold_label(n.get('label')) for n in mac_nodes if str(n.get('id') or '').startswith(PROBE_PREFIXES)}
    lid = {n.get('id'): _fold_label(n.get('label')) for n in lin_nodes if str(n.get('id') or '').startswith(PROBE_PREFIXES)}
    for i, v in sorted(mid.items()):
        if lid.get(i) != v:
            r['behaviour_diff'].append({'id': i, 'mac': v, 'lin': lid.get(i)})
    r['ok'] = not (r['missing'] or r['frame_off'] or r['hit_false_pass'] or r['hit_false_fail'] or r['enabled_diff']
                   or r['behaviour_diff'])
    for k in ('missing', 'extra'):
        r[k + '_count'] = len(r[k]); r[k] = r[k][:12]
    return r


def _front():
    """the kit's front: `frostline record analyze` is the one motion analysis (the Go analyzer)"""
    kit = Path(os.environ.get('FROSTLINE_HOME', '/opt/frostline'))
    for p in (kit / 'libexec/frostline-client/frostline-linux-arm64', shutil.which('frostline')):
        if p and os.access(p, os.X_OK):
            return str(p)
    return None


def _record_analyze(front):
    """analyze(path, *words): the reply of `frostline record analyze PATH WORDS --json`; a refusal raises ValueError with its message"""
    def analyze(path, *words):
        done = subprocess.run([front, 'record', 'analyze', str(path), *words, '--json'], capture_output=True, text=True,
                              timeout=300, check=False)
        lines = done.stdout.strip().splitlines()
        try:
            reply = json.loads(lines[-1]) if lines else {}
        except ValueError:
            reply = {}
        if done.returncode != 0 or reply.get('ok') is not True:
            raise ValueError(reply.get('message') or done.stderr.strip()[-300:] or 'exit %d' % done.returncode)
        return reply
    return analyze


def _main_moves(moves):
    """the largest move per channel of one element"""
    best = {}
    for m in moves:
        if m.get('truncated'):
            continue
        cur = best.get(m['channel'])
        if cur is None or abs(m['to'] - m['from']) > abs(cur['to'] - cur['from']):
            best[m['channel']] = m
    return best


def motion_pair(mac_jsonl, lin_jsonl, top=5, analyze=None):
    """the elements that moved most on Apple's side, found by label on Frostline's: class, duration, end value, spring ratio"""
    if analyze is None:
        front = _front()
        if front is None:
            return {'ok': None, 'why': 'the frostline front (record analyze) was not found'}
        analyze = _record_analyze(front)
    try:
        moved = analyze(mac_jsonl, '--top', str(top * 3))['moved']
        analyze(lin_jsonl, '--top', '1')
    except Exception as e:   # noqa: BLE001 (an unreadable export is a row, not a crash)
        return {'ok': None, 'why': 'export not readable: %s' % e}
    rows, ok = [], True
    for d in moved:
        label = d.get('label')
        if not label:
            continue
        try:
            moves_b = analyze(lin_jsonl, '--element', label)['moves']
        except Exception:   # noqa: BLE001
            rows.append({'element': label, 'ok': False, 'why': 'not found on Frostline'}); ok = False
            continue
        a, b = _main_moves(analyze(mac_jsonl, '--element', '#%d' % d['id'])['moves']), _main_moves(moves_b)
        for ch, x in a.items():
            y = b.get(ch)
            row = {'element': label, 'channel': ch, 'mac': {k: x.get(k) for k in ('class', 'duration_s', 'to', 'curve')}}
            if y is None:
                row.update(ok=False, why='no move on Frostline')
            else:
                row['lin'] = {k: y.get(k) for k in ('class', 'duration_s', 'to', 'curve')}
                tol_end = 0.01 if ch in ('opacity', 'sx', 'sy', 'rot') else 0.5
                why = []
                if x['class'] != y['class']:
                    why.append('class %s vs %s' % (x['class'], y['class']))
                if abs(x['duration_s'] - y['duration_s']) > MOTION_DT:
                    why.append('duration %.3f vs %.3f s' % (x['duration_s'], y['duration_s']))
                if abs(x['to'] - y['to']) > tol_end:
                    why.append('end %.3f vs %.3f' % (x['to'], y['to']))
                if x.get('spring') and y.get('spring'):
                    za, zb = x['spring']['damping_ratio'], y['spring']['damping_ratio']
                    if za and abs(za - zb) / za > 0.05:
                        why.append('damping ratio %.3f vs %.3f' % (za, zb))
                row.update(ok=not why, why='; '.join(why) or None)
            ok = ok and row['ok']
            rows.append(row)
        if len({r['element'] for r in rows}) >= top:
            break
    return {'ok': ok if rows else None, 'moves': rows}


def _orient_size(path):
    from PIL import Image
    with Image.open(path) as im:
        return im.size[0] > im.size[1]


def image_pair(mac_png, lin_png, masks=()):
    """strict_pair, landscape aware: a landscape pair is compared at 874x402 with only the home indicator masked"""
    if not (_orient_size(mac_png) and _orient_size(lin_png)):
        return strict_pair(mac_png, lin_png, masks)
    import numpy as np
    from PIL import Image
    size = (_px(H1), _px(W1))
    def grey(p):
        im = Image.open(p).convert('L')
        return np.asarray(im if im.size == size else im.resize(size, Image.BILINEAR), dtype=np.float64)
    a, b = grey(mac_png), grey(lin_png)
    m = np.zeros((size[1], size[0]), dtype=bool); m[size[1] - _px(21):, :] = True
    a = a.copy(); b = b.copy(); a[m] = 0; b[m] = 0
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
    mu_a, mu_b = _box(a), _box(b)
    va, vb, cov = _box(a * a) - mu_a ** 2, _box(b * b) - mu_b ** 2, _box(a * b) - mu_a * mu_b
    s = ((2 * mu_a * mu_b + c1) * (2 * cov + c2)) / ((mu_a ** 2 + mu_b ** 2 + c1) * (va + vb + c2))
    keep = ~_box(m.astype(np.float64)).astype(bool)
    diff = float((_far(a, b) & _far(b, a) & ~m).sum() / max(1, (~m).sum()))
    return round(float(s[keep].mean()), 4), round(diff, 4)


BLANK_D, BLANK_FRAC = 8, 0.0005   # blank: fewer than BLANK_FRAC of the pixels (status bar and home indicator left out) differ by
                                  # more than BLANK_D grey levels from the median. Measured on the 4.38.31 board and the pinned
                                  # Mac set (1,716 captures): every one-colour capture is 0.0, the emptiest real screen 0.0029
                                  # (K3-Confetti); BLANK_D below PIX_D keeps low-contrast cards and skeleton loaders non-blank.


def blank_capture(png):
    """a capture with nothing drawn: one colour (black, white or any) outside the status bar and home indicator. Nothing on it
    can be compared, so it never agrees: a Frostline blank is its own result (`blank`), a Mac blank is no valid reference.
    (4.37.x XCTest screenshots were all black; G4-Swifty360's video and G11-LOVE draw black; F5-AppFlowy once drew white.)"""
    import numpy as np
    from PIL import Image
    with Image.open(png) as im:
        if im.mode.startswith('I'):   # 16- or 32-bit grey: to 8-bit levels without clipping
            a = np.asarray(im, dtype=np.float64)[..., None] * (255.0 / 65535)   # PNG grey holds at most 16 bits
        else:   # every colour channel: red beside green at equal brightness is a picture
            a = np.asarray(im.convert('RGB'), dtype=np.float64)
    h, w = a.shape[:2]
    if w > h:   # landscape: no status bar, the home indicator along the bottom (image_pair's landscape mask)
        a = a[:h - int(round(h * 21 / W1))]
    else:
        a = a[int(round(h * device_size.status_bar_pt((W1, H1)) / H1)):h - int(round(h * BOTTOM_PT / H1))]
    if a.size == 0:
        return True
    a = a.reshape(-1, a.shape[-1])
    return float((np.abs(a - np.median(a, axis=0)) > BLANK_D).any(axis=1).mean()) < BLANK_FRAC


MAC_BLANK = 'the Mac capture is blank (one colour): nothing to compare against'
COMPARED = ('agree', 'diverge', 'blank')   # results where both pictures and trees were compared
MAC_TREE_GONE = 'snapshot failed'   # the harness's tree when XCUITest could not read the app: it was not running
MAC_APP_ABSENT = 'the app was not running on the Mac (crashed or never loaded): nothing to compare against'


def score_xct_app(app, mac_dir, lin_dir, masks=(), analyze=None, lin_shots=None, rules=(), invalid_steps=None):
    """lin_shots: a dir of <step>.png taken by the host (frostline look) when the harness wrote its own <step>.png;
    used instead of the harness PNG on Frostline (whose XCTest screenshot can be black)"""
    mac_dir, lin_dir = Path(mac_dir), Path(lin_dir)
    ms, ls = _steps_jsonl(mac_dir), _steps_jsonl(lin_dir)
    counts = {'compared': 0, 'agree': 0, 'false_pass': 0, 'false_fail': 0, 'diverge': 0, 'blank': 0, 'both_fail': 0, 'lin_missing': 0,
              NO_VALID_MAC_REFERENCE: 0}
    fails = {'image': 0, 'image_blank': 0, 'tree_missing': 0, 'frame': 0, 'hittable': 0, 'enabled': 0, 'behaviour': 0, 'motion': 0, 'lines': 0}
    rows = []
    reads = [x.get('tree') == MAC_TREE_GONE for x in ms.values() if x.get('tree')]
    never_loaded = bool(reads) and all(reads)   # no Mac capture ever read the app: its uncaptured steps (launch) go too
    for step, a in ms.items():
        b = ls.get(step)
        row = {'step': step, 'do': a.get('do'), 'mac_ok': a.get('ok'), 'lin_ok': None if b is None else b.get('ok')}
        invalid_reason = (invalid_steps or {}).get((app, step))
        if not invalid_reason and (a.get('tree') == MAC_TREE_GONE or (never_loaded and not a.get('tree'))):
            row.update(result='both_fail', mac_why=MAC_APP_ABSENT, lin_why=None if b is None else b.get('why'))
            counts['both_fail'] += 1; counts['lin_missing'] += b is None
            rows.append(row)
            continue
        if not invalid_reason and b is not None and a.get('ok') and b.get('ok') and a.get('png') and \
                (mac_dir / a['png']).is_file() and blank_capture(mac_dir / a['png']):
            invalid_reason = MAC_BLANK   # both ran the step: nothing to compare. A step Frostline fails still counts below.
        if invalid_reason:
            row.update(result=NO_VALID_MAC_REFERENCE, reason=invalid_reason)
        elif b is None:
            row['result'] = 'false_fail' if a.get('ok') else 'both_fail'
            row['why'] = 'Frostline never reached this step'
            counts['lin_missing'] += 1
        elif b.get('ok') and not a.get('ok'):
            row.update(result='false_pass', mac_why=a.get('why'))
        elif a.get('ok') and not b.get('ok'):
            row.update(result='false_fail', lin_why=b.get('why'))
        elif not a.get('ok') and not b.get('ok'):
            row.update(result='both_fail', mac_why=a.get('why'), lin_why=b.get('why'))
        else:
            checks = {}
            sr = step_rules(rules, app, step)   # lab 4 t93: parity-masks.json rules for this step
            ta = _tree_nodes(mac_dir / a['tree']) if a.get('tree') else None
            tb = _tree_nodes(lin_dir / b['tree']) if b.get('tree') else None
            step_masks = []
            unruled = (ta, tb)
            if sr:
                cm = cl = {'dropped': 0, 'live': 0}
                if ta is not None:
                    ta, mm, cm = apply_step_rules(sr, ta); step_masks += mm
                if tb is not None:
                    tb, ml, cl = apply_step_rules(sr, tb); step_masks += ml
                if ta is None and tb is None:   # no trees: the regions still mask the image
                    step_masks += [{'x': x, 'y': y, 'w': w, 'h': h} for ru in sr
                                   for x, y, w, h in (ru['image_regions'] if 'image_regions' in ru else ru.get('regions') or ())]
                row['masked'] = {'rules': [ru['id'] for ru in sr], 'mac': cm, 'lin': cl}
            lp = (Path(lin_shots) / b['png']) if lin_shots and b.get('png') and (Path(lin_shots) / b['png']).is_file() else \
                (lin_dir / b['png'] if b.get('png') else None)
            lin_blank = False
            if a.get('png') and lp is not None and (mac_dir / a['png']).is_file() and lp.is_file():
                if blank_capture(lp):
                    lin_blank = True
                    fails['image_blank'] += 1
                    checks['image'] = {'ok': False, 'blank': True, 'why': 'the Frostline capture is blank (one colour): nothing drawn'}
                else:
                    ss, px = image_pair(mac_dir / a['png'], lp, list(masks) + step_masks)
                    checks['image'] = {'ssim': ss, 'pixel_diff': px, 'ok': ss >= IMG_T and px <= PIX_FRAC,
                                       'lin_source': 'host' if lin_shots and lp.parent == Path(lin_shots) else 'xctest'}
                    fails['image'] += not checks['image']['ok']
            if ta is not None and tb is not None:
                t = tree_pair(ta, tb)
                checks['tree'] = t
                fails['tree_missing'] += bool(t['missing_count']); fails['frame'] += bool(t['frame_off'])
                fails['hittable'] += bool(t['hit_false_pass'] or t['hit_false_fail']); fails['enabled'] += bool(t['enabled_diff'])
                fails['behaviour'] += bool(t['behaviour_diff'])
                if t['hit_false_pass']:
                    row['hittable_false_pass'] = t['hit_false_pass']   # Frostline says hittable where Apple does not
            if sr and None not in unruled:
                pics = (None, None)
                if checks.get('image', {}).get('ok') is not None and not _orient_size(mac_dir / a['png']):
                    from PIL import Image
                    pics = tuple(Image.open(p).convert('RGB') for p in (mac_dir / a['png'], lp))
                empty = emptied_lines(sr, unruled[0], unruled[1], *pics, screen=(W1, H1))
                if empty:
                    checks['lines'] = {'ok': False, 'empty': empty[:8], 'empty_count': len(empty)}
                    fails['lines'] += 1
            ja, jb = mac_dir / ('motion-%s.jsonl' % step), lin_dir / ('motion-%s.jsonl' % step)
            if ja.is_file() and jb.is_file():
                checks['motion'] = motion_pair(ja, jb, analyze=analyze)
                fails['motion'] += checks['motion'].get('ok') is False
            row['checks'] = checks
            bad = [k for k, c in checks.items() if c.get('ok') is False]
            row['result'] = 'blank' if lin_blank else 'diverge' if bad else 'agree'
            if bad:
                row['failed'] = bad
        counts[row['result']] += 1
        if row['result'] not in ('both_fail', NO_VALID_MAC_REFERENCE):
            counts['compared'] += 1
        rows.append(row)
    extra = sorted(set(ls) - set(ms))
    score = round(counts['agree'] / counts['compared'], 4) if counts['compared'] else None
    return {'version': VERSION, 'board': 'v2-xct', 'app': app, 'score': score, **counts, 'failed_checks': fails,
            'lin_only_steps': extra, 'steps': rows}


def app_compare_scale(mode, shots_dir):
    """lab 4 t92: the image compare scale for one app. mode 1/2/3 = that scale for every app. mode 'auto' = 3 when Frostline's
    screenshots of the app are native 3x (1206 px wide: a 4.37.2+ kit, PR #630, with `frostline look --scale native`), else 1:
    apps the kit keeps at 1x (Flutter, games, SpriteKit/GLKit/GLES; known row scale-1x) are compared as on the 1x boards."""
    if mode != 'auto':
        return int(mode)
    from PIL import Image
    for png in sorted(Path(shots_dir).glob('*.png'))[:3] if Path(shots_dir).is_dir() else []:
        try:
            with Image.open(png) as im:
                if min(im.size) >= 3 * W1 - 2:
                    return 3
        except OSError:
            continue
    return 1


def score_xct(mac_root, lin_root, out, kit, masks_path=None, apps=None, store=None, known=None, capture_set=None, lin_shots=None,
              scale_mode=None, rules_path=None):
    """every app dir under MAC_ROOT that has a steps file, against the same app dir under LIN_ROOT"""
    global SCALE, W1, H1
    scale_mode = scale_mode if scale_mode is not None else SCALE
    g_scale = SCALE
    W1, H1 = device_size.size_of_set(mac_root)      # t116: the capture set's own size (402x874 for every set before the sizes work)
    out = Path(out); out.mkdir(parents=True, exist_ok=True)
    masks = json.loads(Path(masks_path).read_text()) if masks_path else {}
    rules, rules_sha = load_rules(rules_path)
    ip = Path(store) / index_name(capture_set) if store else None
    index_sha = sha(ip) if ip and ip.exists() else None
    invalid_steps = invalid_mac_references(rules, index_sha)
    front = _front()
    analyze = _record_analyze(front) if front else None
    rows = []
    for d in sorted(Path(mac_root).iterdir()):
        if not d.is_dir() or (apps and d.name not in apps):
            continue
        if not ((d / 'steps.jsonl').is_file() or (d / 'parity-lines.txt').is_file()):
            continue
        SCALE = app_compare_scale(scale_mode, (Path(lin_shots) / d.name) if lin_shots else Path(lin_root) / d.name)
        r = score_xct_app(d.name, d, Path(lin_root) / d.name, (masks.get('*') or []) + (masks.get(d.name) or []), analyze=analyze,
                          lin_shots=(Path(lin_shots) / d.name) if lin_shots else None, rules=rules, invalid_steps=invalid_steps)
        r['kit_label'] = kit
        r['compare_scale'] = SCALE
        (out / (d.name + '.xct-parity.json')).write_text(json.dumps(r, indent=1))
        rows.append(r)
    tot = {k: sum(r[k] for r in rows) for k in ('compared', 'agree', 'false_pass', 'false_fail', 'diverge', 'blank', 'both_fail', 'lin_missing',
                                                 NO_VALID_MAC_REFERENCE)}
    fails = {k: sum(r['failed_checks'][k] for r in rows) for k in (rows[0]['failed_checks'] if rows else {})}
    scored = [r['score'] for r in rows if r['score'] is not None]
    summary = {'version': VERSION, 'board': 'v2-xct', 'kit': kit, 'capture_set': capture_set or '(unlabelled wave 6 en-GB)',
               'store_index': ip.name if ip else None, 'false_pass': tot['false_pass'],
               'hittable_false_pass_steps': sum(1 for r in rows for s in r['steps'] if s.get('hittable_false_pass')),
               'overall': round(sum(scored) / len(scored), 4) if scored else None, 'apps': len(rows), **tot,
               'failed_checks': fails, 'store_index_sha256': index_sha,
               **({'device_points': [W1, H1]} if (W1, H1) != device_size.DEFAULT else {}),
               'per_app': [{k: r[k] for k in ('app', 'score', 'false_pass', 'false_fail', 'diverge', 'blank', 'agree', 'compared',
                                              NO_VALID_MAC_REFERENCE)} for r in rows],
               'thresholds': {'IMG_T': IMG_T, 'PIX_D': PIX_D, 'PIX_FRAC': PIX_FRAC, 'FRAME_PT': FRAME_PT, 'MOTION_DT': MOTION_DT},
               'compare_scale': scale_mode, 'app_compare_scale': {r['app']: r['compare_scale'] for r in rows},
               'rules_sha256': rules_sha,
               'no_valid_mac_reference_steps': [
                   {'app': r['app'], 'step': step['step'], 'reason': step['reason']}
                   for r in rows for step in r['steps'] if step['result'] == NO_VALID_MAC_REFERENCE],
               'masked_steps': [{'app': r['app'], 'step': s['step'], **s['masked']} for r in rows for s in r['steps'] if s.get('masked')]}
    SCALE = g_scale
    (out / 'summary.json').write_text(json.dumps(summary, indent=1))
    md = ['**False passes (step passes on Frostline, fails on Apple): %d**; steps where Frostline calls an element hittable '
          'and Apple does not: %d' % (tot['false_pass'], summary['hittable_false_pass_steps']), '',
          '# Parity board v2 (XCUITest on both sides): %s' % kit, '',
          '- overall %s; agree %d of %d compared; false fails %d; diverge %d; blank %d; Frostline never reached %d' % (
              summary['overall'], tot['agree'], tot['compared'], tot['false_fail'], tot['diverge'], tot['blank'], tot['lin_missing']),
          '- failed checks (steps): %s' % ', '.join('%s %d' % kv for kv in fails.items()),
          '- capture set %s; store %s sha256 %s' % (summary['capture_set'], summary['store_index'], index_sha or '(not given)'), '',
          '| app | score | false pass | false fail | diverge | blank | agree/compared |', '|---|---:|---:|---:|---:|---:|---:|']
    for r in sorted(rows, key=lambda r: (-r['false_pass'], r['score'] if r['score'] is not None else 2, r['app'])):
        md.append('| %s | %s | %d | %d | %d | %d | %d/%d |' % (r['app'], r['score'] if r['score'] is not None else '-', r['false_pass'],
                  r['false_fail'], r['diverge'], r['blank'], r['agree'], r['compared']))
    if summary['no_valid_mac_reference_steps']:
        md += ['', '## No valid Mac reference', '']
        md += ['- {app} {step}: {reason}'.format(**row) for row in summary['no_valid_mac_reference_steps']]
    if summary['masked_steps']:
        rd = {ru['id']: ru.get('reason', '') for ru in rules}
        md += ['', '## Steps compared outside masked parts (parity-masks.json %s)' % (rules_sha or '')[:12], '']
        md += ['- %s %s: %s (elements left out: Apple %d, Frostline %d; live labels folded %d/%d; labels folded %d/%d): %s' % (
            m['app'], m['step'], ', '.join(m['rules']), m['mac']['dropped'], m['lin']['dropped'], m['mac']['live'], m['lin']['live'],
            m['mac'].get('folded', 0), m['lin'].get('folded', 0),
            '; '.join(rd.get(i, '') for i in m['rules'])) for m in summary['masked_steps']]
    kmd, kids = _known_md(known)
    summary['known_divergences'] = kids
    (out / 'summary.json').write_text(json.dumps(summary, indent=1))
    (out / 'SUMMARY.md').write_text('\n'.join(md + kmd) + '\n')
    return summary


def _step_checks(row):
    """{check: True/False} for one compared step (None = not measured)"""
    c = row.get('checks') or {}
    t = c.get('tree')
    out = {'image': (c.get('image') or {}).get('ok'), 'motion': (c.get('motion') or {}).get('ok')}
    if t:
        out.update(tree_present=not t['missing_count'], tree_frame=not t['frame_off'],
                   tree_hittable=not (t['hit_false_pass'] or t['hit_false_fail']), tree_enabled=not t['enabled_diff'],
                   behaviour=not t['behaviour_diff'])
    return out


def _elements(row):
    t = (row.get('checks') or {}).get('tree')
    if not t:
        return None
    return {'mac': t['mac_elements'], 'present': t['present'], 'frame_off': len(t['frame_off']),
            'hit_false_pass': len(t['hit_false_pass']), 'hit_false_fail': len(t['hit_false_fail']), 'enabled_diff': len(t['enabled_diff'])}


def _motion_parts(row):
    """per moved element/channel on Apple's side: class, duration (one frame), end value"""
    m = (row.get('checks') or {}).get('motion') or {}
    out = []
    for mv in m.get('moves') or []:
        why = mv.get('why') or ''
        found = 'lin' in mv
        out.append({'class': found and 'class ' not in why, 'duration': found and 'duration ' not in why,
                    'end': found and 'end ' not in why, 'found': found})
    return out


def majority(run_dirs, out, kit, store=None, capture_set=None):
    """board v2 over N runs of the same harness on Frostline (each a score-xct output dir): per step the majority result
    (ties: the worse one); a step whose result differs between runs is listed as flaky with every run's result."""
    out = Path(out); out.mkdir(parents=True, exist_ok=True)
    order = ['false_pass', 'blank', 'diverge', 'false_fail', 'both_fail', 'agree']   # tie-break: worse first (a blank is never explained away as content; parity_honest calls it flaky only when a run agreed)
    outcomes = [*order, NO_VALID_MAC_REFERENCE]
    apps = sorted({p.name[:-len('.xct-parity.json')] for d in run_dirs for p in Path(d).glob('*.xct-parity.json')})
    rows, tot_el, tot_mo = [], {}, {'moves': 0, 'class': 0, 'duration': 0, 'end': 0, 'found': 0}
    for app in apps:
        runs = [json.loads((Path(d) / (app + '.xct-parity.json')).read_text()) for d in run_dirs
                if (Path(d) / (app + '.xct-parity.json')).is_file()]
        steps = {}
        for k, r in enumerate(runs):
            for st in r['steps']:
                steps.setdefault(st['step'], [None] * len(runs))[k] = st
        app_rows, flaky = [], []
        counts = {x: 0 for x in outcomes}
        checks = {}
        for name, per in steps.items():
            res = all_res = [p['result'] if p else 'false_fail' for p in per]
            if MAC_BLANK in {p.get('reason') for p in per if p} and res.count(NO_VALID_MAC_REFERENCE) * 2 <= len(res):
                # the Mac picture is blank, so a run where both passed has nothing to compare; the runs where Frostline failed
                # the step are the majority or a tie, and they count
                per = [p for p in per if not (p and p['result'] == NO_VALID_MAC_REFERENCE)]
                res = [p['result'] if p else 'false_fail' for p in per]
            if NO_VALID_MAC_REFERENCE in res:
                reasons = {p['reason'] for p in per if p and p['result'] == NO_VALID_MAC_REFERENCE}
                if len(reasons) != 1 or (set(res) != {NO_VALID_MAC_REFERENCE} and reasons != {MAC_BLANK}):
                    raise SystemExit(f'{app} {name}: mixed Mac reference validity across runs')
                counts[NO_VALID_MAC_REFERENCE] += 1
                if len(set(all_res)) > 1:   # Mac blank: Frostline failed the step in a minority of runs
                    flaky.append({'step': name, 'runs': all_res, 'majority': NO_VALID_MAC_REFERENCE})
                app_rows.append({'step': name, 'majority': NO_VALID_MAC_REFERENCE, 'runs': all_res, 'reason': reasons.pop()})
                continue
            cnt = {x: res.count(x) for x in order}
            best = max(order, key=lambda x: (cnt[x], -order.index(x)))
            counts[best] += 1
            if len(set(all_res)) > 1:
                flaky.append({'step': name, 'runs': all_res, 'majority': best})
            # per-check majority over the runs where the step was compared
            per_c = [_step_checks(p) for p in per if p and p['result'] in COMPARED]
            for ck in {k for pc in per_c for k in pc}:
                vals = [pc.get(ck) for pc in per_c if pc.get(ck) is not None]
                if vals:
                    ok = sum(vals) * 2 > len(vals)   # a tie counts as not ok
                    c = checks.setdefault(ck, {'steps': 0, 'ok': 0}); c['steps'] += 1; c['ok'] += bool(ok)
            # elements and motion parts from the first compared run (the median run would need a full re-match)
            rep = next((p for p in per if p and p['result'] in COMPARED), None)
            if rep:
                el = _elements(rep)
                if el:
                    for k2, v in el.items():
                        tot_el[k2] = tot_el.get(k2, 0) + v
                for mp in _motion_parts(rep):
                    tot_mo['moves'] += 1
                    for k2 in ('class', 'duration', 'end', 'found'):
                        tot_mo[k2] += bool(mp[k2])
            # lab 4 t92 (gate): an element Frostline calls hittable where Apple does not, in most of the runs that compared the step
            efp = {}
            for p in per:
                if p and p['result'] in COMPARED:
                    for e in ((p.get('checks') or {}).get('tree') or {}).get('hit_false_pass') or []:
                        efp[e] = efp.get(e, 0) + 1
            n_cmp = sum(1 for p in per if p and p['result'] in COMPARED)
            row = {'step': name, 'majority': best, 'runs': all_res}
            if any(v * 2 > n_cmp for v in efp.values()):
                row['hit_false_pass'] = sorted(e for e, v in efp.items() if v * 2 > n_cmp)
            app_rows.append(row)
        compared = sum(counts[x] for x in order if x != 'both_fail')
        rows.append({'app': app, 'runs': len(runs), 'score': round(counts['agree'] / compared, 4) if compared else None,
                     'compared': compared, **counts, 'checks': checks, 'flaky_steps': flaky, 'steps': app_rows,
                     'compare_scale': sorted({r.get('compare_scale', 1) for r in runs})})
    tot = {x: sum(r[x] for r in rows) for x in outcomes}
    compared = sum(r['compared'] for r in rows)
    ck_tot = {}
    for r in rows:
        for k, v in r['checks'].items():
            c = ck_tot.setdefault(k, {'steps': 0, 'ok': 0}); c['steps'] += v['steps']; c['ok'] += v['ok']
    ip = Path(store) / index_name(capture_set) if store else None
    index_sha = sha(ip) if ip and ip.exists() else None
    run_summaries = [json.loads((Path(d) / 'summary.json').read_text()) if (Path(d) / 'summary.json').is_file() else {}
                     for d in run_dirs]
    if any(st.get('reason') != MAC_BLANK for r in rows for st in r['steps'] if st['majority'] == NO_VALID_MAC_REFERENCE):
        source_indices = {run.get('store_index_sha256') for run in run_summaries}
        if len(source_indices) != 1 or None in source_indices or (store and index_sha not in source_indices):
            raise SystemExit('no valid Mac reference rows require the same scored Mac index; rescore each run')
        index_sha = next(iter(source_indices))
    summary = {'version': VERSION, 'board': 'v2-xct-majority', 'kit': kit, 'runs': [str(d) for d in run_dirs],
               'capture_set': capture_set, 'store_index': ip.name if ip else None,
               'store_index_sha256': index_sha,
               'false_pass': tot['false_pass'], 'overall_steps': round(tot['agree'] / compared, 4) if compared else None,
               'overall_apps_mean': round(sum(r['score'] for r in rows if r['score'] is not None) / max(1, sum(1 for r in rows if r['score'] is not None)), 4),
               'compared': compared, **tot, 'checks': ck_tot, 'elements': tot_el, 'motion_parts': tot_mo,
               'flaky_steps': sum(len(r['flaky_steps']) for r in rows),
               'no_valid_mac_reference_steps': [
                   {'app': r['app'], 'step': step['step'], 'reason': step['reason']}
                   for r in rows for step in r['steps'] if step['majority'] == NO_VALID_MAC_REFERENCE],
               'rules_sha256': sorted({str(run.get('rules_sha256')) for run in run_summaries if run}),
               'compare_scale': sorted({str(json.loads((Path(d) / 'summary.json').read_text()).get('compare_scale', 1))
                                        for d in run_dirs if (Path(d) / 'summary.json').is_file()}) or ['1'],
               'per_app': [{k: r[k] for k in ('app', 'runs', 'score', 'compared', *outcomes)} for r in rows]}
    (out / 'majority.json').write_text(json.dumps({'summary': summary, 'apps': rows}, indent=1))
    return summary, rows


GATE_DOC = 'canon/valtools/lab4-parity/board-v2/GATE.md'


def _known_rows(known_path):
    p = Path(known_path) if known_path else Path(__file__).resolve().parents[1] / 'parity-known.json'
    return json.loads(p.read_text()).get('rows', []) if p.exists() else []


def gate(majority_path, baseline_path, known=None, kit_hash=None):
    """lab 4 t92: the release gate root accepted on 11-17 (board v2, majority of N runs on the pinned capture set):
    0 step or element false passes outside parity-known.json; no app with fewer agreeing steps than the last
    sealed kit (baseline); at most baseline["max_flaky"] (3) flaky steps; the board's INDEX is the baseline's."""
    doc = json.loads(Path(majority_path).read_text())
    sm, apps = doc['summary'], doc['apps']
    base = json.loads(Path(baseline_path).read_text())
    known_rows = _known_rows(known)
    kel = [(row['id'], item) for row in known_rows for item in (row.get('element_false_pass') or [])]
    checks = []
    def chk(name, ok, detail):
        checks.append({'check': name, 'ok': bool(ok), 'detail': detail})
    idx = sm.get('store_index_sha256')
    chk('index', idx == base['index_sha256'], 'board INDEX %s, baseline INDEX %s (%s)' % ((idx or 'none')[:12], base['index_sha256'][:12],
                                                                                    base.get('capture_set')))
    bs, ms = str(base.get('scale', 1)), [str(x) for x in sm.get('compare_scale') or ['1']]
    chk('scale', ms == [bs], 'board scored at scale %s, baseline at %s%s' % ('/'.join(ms), bs, '' if ms == [bs] else
        ' (not comparable: rescore the same runs with score-xct --scale %s)' % bs))
    rs = sm.get('rules_sha256') or ['None']
    chk('rules', len(rs) == 1 and (not base.get('rules_sha256') or rs[0] == base['rules_sha256']),
        'runs scored under parity-masks %s%s' % ('/'.join(x[:12] for x in rs), '' if len(rs) == 1 else ' (mixed: rescore every run)')
        + ('' if not base.get('rules_sha256') or rs == [base['rules_sha256']] else ', baseline under %s: rescore' % base['rules_sha256'][:12]))
    chk('runs', len(sm.get('runs') or []) >= base.get('min_runs', 3), '%d runs (need %d)' % (len(sm.get('runs') or []), base.get('min_runs', 3)))
    known_steps = {
        (item['app'], item['step']): {'known': row['id'], 'reason': item['reason']}
        for row in known_rows for item in (row.get('step_false_pass') or [])
        if idx and item['index_sha256'] == idx
    }
    fps = [(r['app'], st['step']) for r in apps for st in r['steps'] if st['majority'] == 'false_pass']
    unknown_steps = [key for key in fps if key not in known_steps]
    covered_steps = [{'app': app, 'step': step, **known_steps[(app, step)]}
                     for app, step in fps if (app, step) in known_steps]
    chk('step_false_pass', not unknown_steps, '%d step false passes outside parity-known %s (%d known: %s)' % (
        len(unknown_steps), unknown_steps[:5], len(covered_steps), [item['known'] for item in covered_steps]))
    unknown, covered = [], []
    for r in apps:
        for st in r['steps']:
            for e in st.get('hit_false_pass') or []:
                hit = next((rid for rid, m in kel if re.fullmatch(m.get('app', '.*'), r['app']) and
                            re.fullmatch(m.get('step', '.*'), st['step']) and re.fullmatch(m.get('element', '.*'), e)), None)
                (covered if hit else unknown).append({'app': r['app'], 'step': st['step'], 'element': e, **({'known': hit} if hit else {})})
    chk('element_false_pass', not unknown, '%d outside parity-known (%d known: %s)' % (
        len(unknown), len(covered), sorted({c['known'] for c in covered})) + (' first: %s' % unknown[:3] if unknown else ''))
    by_app = {r['app']: r for r in apps}
    low = []
    for app, n in sorted(base['agree'].items()):
        got = by_app[app]['agree'] if app in by_app else None
        if got is None or got < n:
            low.append('%s %s<%d' % (app, got, n))
    chk('agree_per_app', not low, ('below the last seal: ' + ', '.join(low)) if low else
        'every app >= the last seal (%s; total %d vs %d)' % (base.get('seal'), sm.get('agree', 0), sum(base['agree'].values())))
    nf = sm.get('flaky_steps', 0)
    chk('flaky', nf <= base.get('max_flaky', 3), '%d flaky steps (max %d)' % (nf, base.get('max_flaky', 3)))
    ok = all(c['ok'] for c in checks)
    return {'gate': 'PASS' if ok else 'FAIL', 'kit': sm.get('kit'), 'kit_hash': kit_hash, 'index_sha256': idx,
            'capture_set': sm.get('capture_set'), 'baseline': {k: base.get(k) for k in ('seal', 'index_sha256')},
            'agree': sm.get('agree'), 'compared': sm.get('compared'), NO_VALID_MAC_REFERENCE: sm.get(NO_VALID_MAC_REFERENCE, 0), 'checks': checks,
            'step_false_pass': {'unknown': unknown_steps, 'known': covered_steps},
            'element_false_pass': {'unknown': unknown, 'known': covered}, 'doc': GATE_DOC}


def main(argv=None):
    ap = argparse.ArgumentParser(prog='parity_board.py')
    sub = ap.add_subparsers(dest='cmd', required=True)
    a = sub.add_parser('store-add'); a.add_argument('src', nargs='+'); a.add_argument('--store', required=True)
    a.add_argument('--runtime', required=True); a.add_argument('--xcode'); a.add_argument('--source')
    a.add_argument('--ignore', default='', help='comma list of unlisted lab-made files to drop (recorded in CAPTURE.json)')
    i = sub.add_parser('store-index'); i.add_argument('--store', required=True)
    i.add_argument('--set', dest='capture_set', help='index one labelled capture set (writes INDEX.<set>.json)')
    v = sub.add_parser('store-verify'); v.add_argument('--store', required=True); v.add_argument('--set', dest='capture_set')
    b = sub.add_parser('store-add-set', help='add a ParityHarness batch (OUT dir with one SHA256SUMS) as a labelled capture set')
    b.add_argument('src'); b.add_argument('--store', required=True); b.add_argument('--runtime', required=True)
    b.add_argument('--xcode', required=True); b.add_argument('--set', dest='capture_set', required=True)
    b.add_argument('--seed', required=True, help='JSON: the device seed (locale, keyboards, tz, appearance, clock)')
    b.add_argument('--source')
    c = sub.add_parser('store-sidecar'); c.add_argument('--store', required=True); c.add_argument('--app', required=True)
    c.add_argument('file'); c.add_argument('--source')
    s = sub.add_parser('score'); s.add_argument('--results', nargs='+', required=True); s.add_argument('--store')
    s.add_argument('--out', required=True); s.add_argument('--kit', required=True); s.add_argument('--masks')
    s.add_argument('--known', help='known-divergence rows (default: parity-known.json beside the scoreboard)')
    s.add_argument('--scale', type=int, choices=(1, 2, 3), default=1, help='compare at N pixels per point (3 = Apple native)')
    s.add_argument('--rescore-only', action='store_true', help='ignore stored captures: coarse re-score of the diffsmoke rows')
    x = sub.add_parser('score-xct', help='board v2: ParityHarness results on both sides (Mac batch 1 layout)')
    x.add_argument('--mac', required=True, help='dir of <app>/ folders from the Mac (steps.jsonl, PNGs, trees, motion)')
    x.add_argument('--lin', required=True, help='dir of <app>/ folders from the same harness on Frostline')
    x.add_argument('--out', required=True); x.add_argument('--kit', required=True); x.add_argument('--masks')
    x.add_argument('--store'); x.add_argument('--apps', nargs='*'); x.add_argument('--known')
    x.add_argument('--set', dest='capture_set', help='the capture set whose INDEX the board pins')
    x.add_argument('--lin-shots', help='dir of <app>/<step>.png host screenshots used instead of the harness PNGs on Frostline')
    x.add_argument('--rules', help='step rules (default: parity-masks.json beside the scoreboard; none = no rules)')
    x.add_argument('--scale', choices=('1', '2', '3', 'auto'), default='1',
                   help='image compare scale: 1 (default, the 1x boards), 3 (Apple native), auto (3 per app whose Frostline shots are native)')
    mj = sub.add_parser('score-xct-majority', help='board v2 over several Frostline runs (score-xct output dirs): majority per step')
    mj.add_argument('runs', nargs='+'); mj.add_argument('--out', required=True); mj.add_argument('--kit', required=True)
    mj.add_argument('--store'); mj.add_argument('--set', dest='capture_set')
    g = sub.add_parser('gate', help='lab 4 t92: PASS/FAIL of a majority board against the accepted release gate')
    g.add_argument('majority', help='score-xct-majority output (majority.json or its dir)')
    g.add_argument('--baseline', default=str(Path(__file__).resolve().parents[1] / 'parity-gate.json'),
                   help='the last seal\'s numbers (default: parity-gate.json beside the scoreboard)')
    g.add_argument('--known'); g.add_argument('--kit-hash', help='the kit content hash, printed with the verdict')
    g.add_argument('--json', action='store_true', help='the whole verdict as JSON (default: a short text block)')
    a = ap.parse_args(argv)
    global SCALE
    SCALE = int(getattr(a, 'scale', 1) or 1) if str(getattr(a, 'scale', 1) or 1) in ('1', '2', '3') else 1   # 'auto' is per app (score_xct)
    if a.cmd == 'store-add':
        for r in store_add(a.src, a.store, a.runtime, a.xcode, a.source, [x for x in a.ignore.split(',') if x]):
            print(json.dumps(r))
    elif a.cmd == 'store-sidecar':
        print(json.dumps(store_sidecar(a.store, a.app, a.file, a.source)))
    elif a.cmd == 'score-xct-majority':
        sm, _ = majority(a.runs, a.out, a.kit, a.store, a.capture_set)
        print(json.dumps({k: v for k, v in sm.items() if k != 'per_app'}))
    elif a.cmd == 'gate':
        mp = Path(a.majority)
        v = gate(mp / 'majority.json' if mp.is_dir() else mp, a.baseline, a.known, a.kit_hash)
        if a.json:
            print(json.dumps(v, indent=1))
        else:
            print('parity gate: %s  kit %s  INDEX %s (%s)  agree %s/%s comparable, no valid Mac reference %s' % (
                v['gate'], v['kit_hash'] or v['kit'], (v['index_sha256'] or 'none')[:12],
                v['capture_set'], v['agree'], v['compared'], v[NO_VALID_MAC_REFERENCE]))
            for c in v['checks']:
                print('  %-4s %-19s %s' % ('ok' if c['ok'] else 'FAIL', c['check'], c['detail']))
        return 0 if v['gate'] == 'PASS' else 1
    elif a.cmd == 'store-add-set':   # lab 4 t93: this branch's elif was lost (the call sat after gate's return)
        print(json.dumps(store_add_set(a.src, a.store, a.runtime, a.xcode, a.capture_set, json.loads(a.seed), a.source)))
    elif a.cmd == 'store-index':
        doc, h = store_index(a.store, a.capture_set)
        print(json.dumps({'apps': len(doc['apps']), 'refused': doc['refused'], 'index_sha256': h}))
    elif a.cmd == 'store-verify':
        bad = {n: verify_app(d) for n, d in store_apps(a.store, a.capture_set).items()}
        print(json.dumps({n: p[:5] for n, p in bad.items() if p} or {'ok': len(bad)}))
        return 1 if any(bad.values()) else 0
    elif a.cmd == 'score-xct':
        print(json.dumps({k: v for k, v in score_xct(a.mac, a.lin, a.out, a.kit, a.masks, a.apps, a.store, a.known, a.capture_set, a.lin_shots,
                                                     a.scale if a.scale == 'auto' else int(a.scale), a.rules).items()
                          if k not in ('per_app', 'masked_steps')}))
    else:
        print(json.dumps({k: v for k, v in score(a.results, a.store, a.out, a.kit, a.masks, a.rescore_only, a.known).items()
                          if k not in ('per_app',)}))
    return 0


if __name__ == '__main__':
    sys.exit(main())
