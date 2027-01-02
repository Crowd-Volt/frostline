"""What earlier runs of a flow said: the things that came and went by themselves on the old version. Chance can show such a thing twice on the new
version and never in four plays of the old one, and then only the runs before know better. A file for each flow, JSON, no app's file in it. Stdlib only."""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path

DAYS = 30       # what nobody saw for so long is forgotten
MOST = 400      # things kept for one flow
LEAST = 2       # runs that have to have seen it, this one not counted: once is no habit


def _file(root: Path, a: dict) -> Path:
    return root / ('%s.json' % hashlib.sha256((a['steps']['file'] or a['name']).encode()).hexdigest()[:20])


def key(a: dict, d: dict) -> str:
    """What it is, whatever number stands in it, and on the way to which page: the same words on another page are another thing."""
    at = a['screens'][d['screen']] if d['screen'] < len(a['screens']) else {'into': ''}
    kind = {'size': 'look', 'area': 'look', 'gone': 'new'}.get(d['kind'], d['kind'])   # what comes by itself goes by itself
    return ' | '.join((kind, re.sub(r'\d+', '0', d['what']), re.sub(r'\d+', '0', at['into'].partition('?')[0])))


def _read(path: Path) -> dict:
    with contextlib.suppress(OSError, ValueError):
        said = json.loads(path.read_text())
        if isinstance(said, dict):
            return {k: v for k, v in said.items() if isinstance(v, list) and all(isinstance(t, (int, float)) for t in v)}
    return {}


def add(root: Path, a: dict, now: float | None = None) -> None:
    """Keeps what the old version did by itself in this answer, a time for each run. What the new one did in one play and not in another is left out: it may be
    a fault that comes now and then, and nobody may get used to that."""
    now = time.time() if now is None else now
    root.mkdir(parents=True, exist_ok=True)
    path = _file(root, a)
    kept = {k: [t for t in v if now - t < DAYS * 86400] for k, v in _read(path).items()}
    for k in {key(a, d) for d in a['differences'] if d['group'] == 'restless' and not d['once']}:
        kept.setdefault(k, []).append(round(now))
    rows = sorted(((k, v[-20:]) for k, v in kept.items() if v), key=lambda x: -x[1][-1])[:MOST]
    with tempfile.NamedTemporaryFile('w', dir=root, delete=False, suffix='.part') as f:
        json.dump(dict(rows), f, ensure_ascii=False)
    os.replace(f.name, path)   # two runs at once: one of them is forgotten, and neither file is half written


class Known:
    def __init__(self, root: Path, now: float | None = None) -> None:
        self.root, self.now, self.files = root, time.time() if now is None else now, {}

    def times(self, a: dict, d: dict) -> str | None:
        """'in 3 earlier runs' when it is a habit of this flow, or None"""
        if d['kind'] in ('crash', 'error', 'noeffect', 'stopped', 'slower'):
            return None   # a fault that comes now and then is still one
        path = _file(self.root, a)
        if path not in self.files:
            self.files[path] = _read(path)
        n = sum(self.now - t < DAYS * 86400 for t in self.files[path].get(key(a, d), []))
        return 'in %d earlier runs' % n if n >= LEAST else None
