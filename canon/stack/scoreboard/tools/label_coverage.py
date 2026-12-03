#!/usr/bin/env python3
"""Lab 4 L4-0105: tappable-label coverage of a first-screen look --raw.
interactive = visible node with a tap point and the button/link trait (UIControls carry it in the view walk);
labelled    = it (or, for an unlabelled control, a labelled descendant node fully inside its frame) has a usable name:
              label / text / id with at least one letter or digit (icon-font glyphs and blanks do not count).
Usage: label_coverage.py RESULTS_DIR [TREE_NAME=usable.tree.json] -> JSON per app + total."""
import json, sys, re, unicodedata
from pathlib import Path

def usable_name(s):
    if not s or not isinstance(s, str):
        return False
    return any(unicodedata.category(ch)[0] in 'LN' and not (0xE000 <= ord(ch) <= 0xF8FF) for ch in s)

def inside(a, b):   # frame a inside frame b (1 pt slack)
    return a[0] >= b[0] - 1 and a[1] >= b[1] - 1 and a[0] + a[2] <= b[0] + b[2] + 1 and a[1] + a[3] <= b[1] + b[3] + 1

def coverage(nodes):
    vis = [n for n in nodes if n.get('vis') and n.get('c')]
    inter = [n for n in vis if n.get('button') or n.get('link')]
    named = lambda n: any(usable_name(n.get(k)) for k in ('label', 'text', 'id'))
    by_parent = {}
    for n in nodes:
        by_parent.setdefault(n.get('p'), []).append(n)
    def desc_named(n, depth=0):
        if depth > 12:
            return False
        for ch in by_parent.get(n.get('i'), []):
            if ch.get('vis') and named(ch) and inside(ch.get('f') or [0, 0, 0, 0], n.get('f') or [0, 0, 0, 0]):
                return True
            if desc_named(ch, depth + 1):
                return True
        return False
    lab = [n for n in inter if named(n) or desc_named(n)]
    miss = sorted({n.get('cls') for n in inter if n not in lab})
    return {'interactive': len(inter), 'labelled': len(lab), 'unlabelled_classes': miss[:8]}

if __name__ == '__main__':
    root = Path(sys.argv[1]); name = sys.argv[2] if len(sys.argv) > 2 else 'usable.tree.json'
    out = {}
    for d in sorted(p for p in root.iterdir() if p.is_dir()):
        t = d / name
        if not t.is_file():
            continue
        try:
            nodes = json.loads(t.read_text()).get('nodes', [])
        except Exception:
            continue
        out[d.name] = coverage(nodes)
    I = sum(v['interactive'] for v in out.values()); L = sum(v['labelled'] for v in out.values())
    print(json.dumps({'apps': out, 'total': {'apps': len(out), 'interactive': I, 'labelled': L,
                                             'share': round(L / I, 3) if I else None}}, indent=1))
