#!/usr/bin/env python3
"""Lab 4 L4-0109: tap-by-text coverage of first screens (OCR of usable.png against usable.full.json, the full first-screen tree).
For every app directory with usable.png and usable.full.json:
  text targets = visible interactive nodes (button/link trait, a tap point) whose DRAWN text the tree knows: the node's own
                 text (UILabel/UIButton title/field text), a web element's text, or a visible text-drawing descendant inside
                 its frame (UILabel, RN paragraph, SwiftUI/web static text) -> does `tap --text TEXT --ocr-only` land
                 inside the node's frame? hit = some OCR match has its centre in the frame (2 pt slack); unique = it is
                 the only match (no --nth needed); wrong = matches exist but none inside the frame.
  label only   = named interactive nodes with no known drawn text (accessibility label, icon name): tappable by label;
                 label_read = OCR also finds the label inside the frame (so the label is drawn too).
  unlabelled   = visible interactive nodes without a usable name -> does OCR read text inside the frame (a line of 3+
                 letters/digits, confidence >= 60; then the agent can tap it by that text)?
  union        = interactive nodes tappable by label (ui-tree) or by text (OCR) / all interactive nodes.
Usage: text_coverage.py RESULTS_DIR [--kit KIT_TOOLS_DIR] [--json OUT] [--crops DIR]. Needs FROSTLINE_OCR_HOME or tesseract."""
import argparse, json, sys, unicodedata
from pathlib import Path


def usable_name(s):
    return isinstance(s, str) and any(unicodedata.category(ch)[0] in 'LN' and not (0xE000 <= ord(ch) <= 0xF8FF) for ch in s) \
        and any(unicodedata.category(ch)[0] == 'L' for ch in s)


TEXT_CLS = ('Label', 'Paragraph', 'TextView', 'StaticText', 'Text')


def drawn_text(n, kids, byi):
    """the text the node draws, as far as the tree knows (None if unknown)"""
    if usable_name(n.get('text')):
        return n['text']
    if n.get('web') and usable_name(n.get('label')) and not n.get('name_from'):
        return n['label']
    f = n.get('f') or [0, 0, 0, 0]
    stack, seen = list(kids.get(n['i'], [])), 0
    while stack and seen < 200:
        k = byi[stack.pop(0)]
        seen += 1
        name = k.get('label') or k.get('text')
        cls = k.get('cls') or ''
        if k.get('vis') and usable_name(name) and (k.get('statictext') or any(t in cls for t in TEXT_CLS)) and 'TextField' not in cls \
                and inside([k['f'][0] + k['f'][2] / 2, k['f'][1] + k['f'][3] / 2], f):
            return name
        stack += kids.get(k['i'], [])
    return None


def inside(c, f, slack=2):
    return f[0] - slack <= c[0] <= f[0] + f[2] + slack and f[1] - slack <= c[1] <= f[1] + f[3] + slack


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('results')
    ap.add_argument('--kit', default=str(Path.home() / 'c414p/prefix/stack/tools'))
    ap.add_argument('--json')
    ap.add_argument('--crops')
    a = ap.parse_args()
    sys.path.insert(0, a.kit)
    import frostline_ocr as O
    from PIL import Image
    apps, T = {}, dict(targets=0, hit=0, unique=0, wrong=0, label_only=0, label_read=0, unlabelled=0, unlabelled_text=0, interactive=0,
                       union=0, ocr_ms=0)
    for d in sorted(p for p in Path(a.results).iterdir() if p.is_dir()):
        png, tree = d / 'usable.png', d / 'usable.full.json'
        if not png.is_file() or not tree.is_file():
            continue
        t = json.loads(tree.read_text())
        nodes = t.get('nodes', t) if isinstance(t, dict) else t
        im = Image.open(png).convert('RGBA')
        r = O.read(im.tobytes(), im.width, im.height)
        inter, seen = [], set()
        for n in nodes:   # one per (name, frame): UIKit reports some tab buttons twice
            if n.get('vis') and n.get('c') and (n.get('button') or n.get('link')):
                key = (n.get('label') or n.get('text'), tuple(n.get('f') or ()))
                if key[0] and key in seen:
                    continue
                seen.add(key)
                inter.append(n)
        row = dict(targets=0, hit=0, unique=0, wrong=0, label_only=0, label_read=0, unlabelled=0, unlabelled_text=0,
                   interactive=len(inter), union=0, ocr_ms=r['ms'], misses=[], unlabelled_read=[])
        byi = {n['i']: n for n in nodes}
        kids = {}
        for n in nodes:
            kids.setdefault(n.get('p'), []).append(n['i'])
        for n in inter:
            name = next((n.get(k) for k in ('label', 'text') if usable_name(n.get(k))), None)
            drawn = drawn_text(n, kids, byi)
            f = n.get('f') or [0, 0, 0, 0]
            if drawn:
                name = drawn
                row['targets'] += 1
                ms = O.find(r['lines'], name)
                ins = [m for m in ms if inside(m['c'], f)]
                if ins:
                    row['hit'] += 1
                    row['unique'] += len(ms) == 1
                else:
                    row['wrong'] += bool(ms)
                    row['misses'].append({'name': name[:60], 'cls': n.get('cls'), 'f': f, 'web': bool(n.get('web')),
                                          'ocr': [m['text'] for m in ms][:3],
                                          'read_inside': [ln['text'] for ln in r['lines'] if inside([ln['box'][0] + ln['box'][2] / 2, ln['box'][1] + ln['box'][3] / 2], f)][:3]})
                row['union'] += 1
            elif name:   # accessibility label or icon name only: tappable by label
                row['union'] += 1
                row['label_only'] += 1
                row['label_read'] += any(inside(m['c'], f) for m in O.find(r['lines'], name))
            else:
                row['unlabelled'] += 1
                txt = [ln['text'] for ln in r['lines'] if inside([ln['box'][0] + ln['box'][2] / 2, ln['box'][1] + ln['box'][3] / 2], f)
                       and usable_name(ln['text']) and ln['conf'] >= 60 and sum(ch.isalnum() for ch in ln['text']) >= 3]
                if txt:
                    row['unlabelled_text'] += 1
                    row['union'] += 1
                    row['unlabelled_read'].append({'cls': n.get('cls'), 'f': f, 'text': txt[:2]})
        if a.crops and row['misses']:
            cd = Path(a.crops); cd.mkdir(parents=True, exist_ok=True)
            for k, m in enumerate(row['misses']):
                f = m['f']
                box = (max(0, int(f[0]) - 6), max(0, int(f[1]) - 6), min(im.width, int(f[0] + f[2]) + 6), min(im.height, int(f[1] + f[3]) + 6))
                if box[2] > box[0] and box[3] > box[1]:
                    im.crop(box).save(cd / ('%s-%02d.png' % (d.name, k)))
        apps[d.name] = row
        for k in T:
            T[k] += row[k]
    T['apps'] = len(apps)
    T['hit_share'] = round(T['hit'] / T['targets'], 3) if T['targets'] else None
    T['union_share'] = round(T['union'] / T['interactive'], 3) if T['interactive'] else None
    T['ocr_ms_mean'] = round(T['ocr_ms'] / len(apps)) if apps else None
    out = {'apps': apps, 'total': T}
    if a.json:
        Path(a.json).write_text(json.dumps(out, indent=1))
    print(json.dumps(out, indent=1))


if __name__ == '__main__':
    main()
