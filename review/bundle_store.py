"""Run bundles on disk (FORMAT.md, frostline.review/1): verify, list and resolve files.

A bundle is a folder whose SHA256SUMS names every other file. Its id is the first 16 hex digits of the SHA-256 of that
SHA256SUMS file, so a bundle cannot change under its id. Stdlib only: a Mac runner and the review server share it.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

FORMAT = 'frostline.review/1'
SUMS = 'SHA256SUMS'
ID_RE = re.compile(r'^[0-9a-f]{16}$')
PATH_RE = re.compile(r'^(bundle\.json|cp/[a-z0-9][a-z0-9-]{0,47}(\.png|\.jpg|\.thumb\.jpg|\.tree\.json)|broke/screen(\.png|\.jpg|\.thumb\.jpg)'
                     r'|clips/[a-z0-9-]{1,48}--[a-z0-9-]{1,48}\.mp4)$')


class BundleError(Exception):
    pass


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def write_sums(folder: Path) -> str:
    """Write SHA256SUMS for every file under FOLDER and return the bundle id."""
    lines = []
    for p in sorted(folder.rglob('*')):
        if p.is_symlink():
            raise BundleError('a bundle holds no links: %s' % p.relative_to(folder))
        if not p.is_file() or p.name == SUMS:
            continue
        rel = p.relative_to(folder).as_posix()
        if not PATH_RE.match(rel):
            raise BundleError('not a bundle path: %s' % rel)
        lines.append('%s  %s\n' % (sha256_file(p), rel))
    data = ''.join(lines).encode()
    (folder / SUMS).write_bytes(data)
    return hashlib.sha256(data).hexdigest()[:16]


def read_sums(folder: Path) -> dict[str, str]:
    sums = {}
    for line in (folder / SUMS).read_text().splitlines():
        digest, _, rel = line.partition('  ')
        if not re.fullmatch(r'[0-9a-f]{64}', digest) or not PATH_RE.match(rel) or rel in sums:
            raise BundleError('bad %s line: %r' % (SUMS, line[:120]))
        sums[rel] = digest
    if 'bundle.json' not in sums:
        raise BundleError('%s does not list bundle.json' % SUMS)
    return sums


def bundle_id(folder: Path) -> str:
    return hashlib.sha256((folder / SUMS).read_bytes()).hexdigest()[:16]


def verify(folder: Path, deep: bool = True) -> dict:
    """The bundle's bundle.json, after checking the format and (DEEP) every file's digest. Raises BundleError."""
    try:
        sums = read_sums(folder)
    except FileNotFoundError as e:
        raise BundleError('no %s' % SUMS) from e
    for rel, digest in sums.items():
        p = folder / rel
        if p.is_symlink() or not p.is_file():
            raise BundleError('missing file: %s' % rel)
        if deep and sha256_file(p) != digest:
            raise BundleError('digest mismatch: %s' % rel)
    extra = {p.relative_to(folder).as_posix() for p in folder.rglob('*') if p.is_file()} - set(sums) - {SUMS}
    if extra:
        raise BundleError('files not in %s: %s' % (SUMS, ', '.join(sorted(extra)[:5])))
    run = json.loads((folder / 'bundle.json').read_text())
    check_run(run, sums)
    return run


def check_run(run: dict, files) -> None:
    if not isinstance(run, dict) or run.get('format') != FORMAT:
        raise BundleError('bundle.json is not %s' % FORMAT)
    cps = run.get('checkpoints')
    flow = run.get('flow')
    broke = isinstance(flow, dict) and flow.get('result') == 'broken'
    if not isinstance(cps, list) or not cps and not broke:   # a run that broke before its first state has none
        raise BundleError('bundle.json has no checkpoints')
    ids = set()
    for cp in cps:
        cid = cp.get('id') if isinstance(cp, dict) else None
        if not isinstance(cid, str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,47}', cid) or cid in ids:
            raise BundleError('bad checkpoint id: %r' % (cid,))
        ids.add(cid)
        for key in ('image', 'view', 'thumb', 'tree'):
            if cp.get(key) is not None and cp[key] not in files:
                raise BundleError('checkpoint %s names a file the bundle lacks: %s' % (cid, cp[key]))
    if isinstance(flow, dict):
        declared = {d.get('id') for d in flow.get('declared') or () if isinstance(d, dict)}
        if ids - declared:
            raise BundleError('checkpoints the flow does not declare: %s' % ', '.join(sorted(ids - declared)))
        for key in ('image', 'view', 'thumb'):
            ref = (flow.get('broke_at') or {}).get(key)
            if ref is not None and ref not in files:
                raise BundleError('broke_at names a file the bundle lacks: %s' % ref)
    for t in run.get('transitions') or ():
        if t.get('to') not in ids or (t.get('from') is not None and t['from'] not in ids):
            raise BundleError('transition names an unknown checkpoint: %r' % t)
        if t.get('clip') is not None and t['clip'] not in files:
            raise BundleError('transition names a missing clip: %s' % t['clip'])
    for a in run.get('actions') or ():
        if a.get('into') is not None and a['into'] not in ids:
            raise BundleError('action %r leads into an unknown checkpoint' % a.get('i'))


def summary(bid: str, run: dict) -> dict:
    return {'id': bid, 'title': run.get('title'), 'app': (run.get('app') or {}).get('name'),
            'revision': (run.get('source') or {}).get('revision'), 'label': (run.get('source') or {}).get('label'),
            'created': run.get('created'), 'checkpoints': len(run.get('checkpoints') or ())}


class Store:
    """Bundles under ROOT/<id>/, verified once each (deep) and then served from memory."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self._ok: dict[str, tuple[float, dict, dict]] = {}

    def get(self, bid: str):
        """(run, sums) of a verified bundle, or None."""
        if not ID_RE.match(bid):
            return None
        folder = self.root / bid
        try:
            mtime = (folder / SUMS).stat().st_mtime
        except OSError:
            return None
        hit = self._ok.get(bid)
        if hit and hit[0] == mtime:
            return hit[1], hit[2]
        try:
            if bundle_id(folder) != bid:
                return None
            run = verify(folder)
            sums = read_sums(folder)
        except (BundleError, OSError, ValueError):
            return None
        self._ok[bid] = (mtime, run, sums)
        return run, sums

    def file(self, bid: str, rel: str):
        got = self.get(bid)
        if not got or rel not in got[1]:
            return None
        return self.root / bid / rel

    def runs(self) -> list[dict]:
        out = []
        for d in self.root.iterdir() if self.root.exists() else ():
            got = self.get(d.name) if d.is_dir() else None
            if got:
                out.append(summary(d.name, got[0]))
        out.sort(key=lambda r: r.get('created') or '', reverse=True)
        return out

    def add(self, folder: Path) -> str:
        """Move a finished bundle folder into the store (same file system) and return its id."""
        run = verify(folder)
        bid = bundle_id(folder)
        dest = self.root / bid
        if dest.exists():
            return bid
        os.replace(folder, dest)
        self._ok.pop(bid, None)
        del run
        return bid
