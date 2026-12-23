"""Sealed read-only base layer of a genuine iOS simulator RuntimeRoot (a pinned runtime build) for the resource view.

The composed runtime the resource view links to is one RN app's load closure (3,178 of 727,863 manifest entries).
A base layer is any subset of the genuine RuntimeRoot (the wave-1 dependency closure today, the complete runtime
later) laid out at its manifest-relative paths under DIR/RuntimeRoot. Every entry is checked against the pinned full
manifest of its runtime build (MANIFESTS, from the runtime descriptors: the decompressed manifest.jsonl sha256 per
build; FULL_MANIFEST is the default runtime's) when the layer is sealed: files by size
and sha256, directories by type, symlinks by their exact target text. Nothing else may be present. Sealing makes the
tree read-only (directories 0555, files 0444 or 0555 as in the manifest) and writes:

  DIR/inventory.jsonl.xz   one sorted line per entry: relative path, type, mode, size, sha256 / symlink target
  DIR/receipt.json         kind, runtime, manifest pin, counts, complete flag, inventory sha256 and a stat digest
                           (path, type, mode, size, mtime_ns, inode, symlink target of every entry after sealing)

The receipt's own sha256 is the pin (the recipe records it). At launch verify() re-checks the receipt pin and the
inventory sha256 and recomputes the stat digest from one lstat walk (no file reads; the deep byte check is
`verify --deep`). The layer only adds entries the composed runtime lacks; the composed runtime and the runtime
additions keep precedence in the view (resource_view.py). The full runtime replaces the closure by sealing a new
directory; nothing in the view changes.

  python3 base_layer.py make --directory DIR --manifest manifest.jsonl.xz [--label TEXT]   -> receipt sha256
  python3 base_layer.py verify --directory DIR --receipt SHA [--deep]
"""
import argparse
import concurrent.futures
import hashlib
import json
import lzma
import os
from pathlib import Path, PurePosixPath
import stat
import importlib.util


def _runtime_pins():
    spec = importlib.util.spec_from_file_location('frostline_runtime_pins_bl', Path(__file__).with_name('runtime_pins.py'))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m

KIND = 'frostline-runtime-base-layer'
_PINS = _runtime_pins()
# The pinned full runtime manifests, as data (canon/stack/runtimes/<key>.json pins.base_layer): runtime build ->
# (runtime version, decompressed manifest sha256). A manifest selects its row by its own digest (lab 3 v190, #1232).
MANIFESTS = _PINS.MANIFESTS
FULL_MANIFEST = MANIFESTS[_PINS.DEFAULT_BUILD][1]   # the default runtime's
# fingerprint -> (build, version, full-manifest digest): what an import with no manifest is sealed as (pins.base_layer)
INVENTORIES = _PINS.INVENTORIES


def pins_digest(build):
    """of the pins that a check of runtime BUILD's layer reads: another runtime's pins leave the verdicts of this one as they are"""
    return _PINS.digest({'manifest': MANIFESTS.get(build), 'inventories': {k: v for k, v in INVENTORIES.items() if v[0] == build}})


MANIFEST_PREFIX = 'Contents/Resources/RuntimeRoot/'
ROOT = 'RuntimeRoot'
INVENTORY = 'inventory.jsonl.xz'
TYPES = {'file': 'f', 'hardlink': 'f', 'dir': 'd', 'symlink': 'l'}


def sha(path):
    digest = hashlib.sha256()
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as source:
        assert stat.S_ISREG(os.fstat(source.fileno()).st_mode), 'hash input is not a regular file'
        for chunk in iter(lambda: source.read(1 << 20), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _walk(root):
    """relative path -> lstat result, never following links; refuses anything but dirs, files and symlinks."""
    out = {}
    for parent, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            path = os.path.join(parent, name)
            s = os.lstat(path)
            assert stat.S_ISDIR(s.st_mode) or stat.S_ISREG(s.st_mode) or stat.S_ISLNK(s.st_mode), \
                'base layer entry is not a directory, file or symlink: ' + path
            out[os.path.relpath(path, root)] = s
    return out


def _stat_digest(root, walked):
    h = hashlib.sha256()
    for rel in sorted(walked):
        s = walked[rel]
        target = os.readlink(os.path.join(root, rel)) if stat.S_ISLNK(s.st_mode) else ''
        h.update(('%s\0%o\0%d\0%d\0%d\0%s\n' % (rel, s.st_mode, s.st_size if not stat.S_ISDIR(s.st_mode) else 0,
                                                s.st_mtime_ns, s.st_ino, target)).encode())
    return h.hexdigest()


def build_of(manifest_sha256):
    """(runtime build, runtime version) of a pinned full manifest digest."""
    for build, (version, digest) in MANIFESTS.items():
        if digest == manifest_sha256:
            return build, version
    raise AssertionError('manifest differs from every pinned full runtime manifest')


def checks_text(build):
    """The receipt's `checks` field (23F77 receipts keep their exact bytes)."""
    return ('every entry is in the pinned %s manifest with the same type; files match its size and sha256; '
            'symlinks match its target text; parents present; tree made read-only before the stat digest' % build)


def manifest_entries(manifest, with_pin=False):
    """relative path -> manifest row for every RuntimeRoot entry; the decompressed bytes must be a MANIFESTS pin.
    with_pin=True also returns (build, version, digest)."""
    digest = hashlib.sha256()
    rows = {}
    with lzma.open(manifest, 'rb') as f:
        for line in f:
            digest.update(line)
            try:
                row = json.loads(line)
            except ValueError:
                continue
            p = row.get('path', '')
            if p.startswith(MANIFEST_PREFIX):
                rows[p[len(MANIFEST_PREFIX):]] = row
    build, version = build_of(digest.hexdigest())
    return (rows, (build, version, digest.hexdigest())) if with_pin else rows


def tree_inventory(root, jobs=6, walked=None, hasher=None):
    """The canonical inventory of a runtime tree read from the tree itself (no manifest): the rows make() writes, the same
    bytes for every genuine copy (path, kind, canonical mode, size, sha256, link text; no mtime, owner or link count).
    HASHER (default sha) is called once per file path. Returns (rows, payload sha256)."""
    root = Path(root)
    walked = _walk(root) if walked is None else walked
    inventory, files = [], []
    for rel in sorted(walked):
        s = walked[rel]
        if stat.S_ISDIR(s.st_mode):
            inventory.append({'p': rel, 't': 'd', 'm': 0o40555})
        elif stat.S_ISLNK(s.st_mode):
            inventory.append({'p': rel, 't': 'l', 'm': 0o120755, 'l': os.readlink(root / rel)})
        else:
            item = {'p': rel, 't': 'f', 'm': 0o100555 if s.st_mode & 0o111 else 0o100444, 's': s.st_size}
            inventory.append(item)
            files.append(item)
    with concurrent.futures.ThreadPoolExecutor(jobs) as pool:
        for item, digest in zip(files, pool.map(lambda i: (hasher or sha)(root / i['p']), files)):
            item['h'] = digest
    return inventory, hashlib.sha256(_payload(inventory)).hexdigest()


def _payload(inventory):
    return ''.join(json.dumps(item, sort_keys=True, separators=(',', ':')) + '\n' for item in inventory).encode()


def make(directory, manifest, label=None, jobs=6, inventory_pin=None):
    """Seal DIRECTORY/RuntimeRoot. With MANIFEST every entry is checked against that pinned full manifest. Without one (the
    import-only kit ships none) the tree's own canonical inventory must have the digest INVENTORY_PIN, the runtime's
    fingerprint (runtime descriptor pins.base_layer.inventory_sha256): every byte, link text, exec bit and path then equals
    the runtime that digest was taken from."""
    directory = Path(directory).resolve(strict=True)
    root = directory / ROOT
    assert stat.S_ISDIR(root.lstat().st_mode), 'base layer root is not a real directory'
    assert {p.name for p in directory.iterdir()} == {ROOT}, 'base layer directory holds more than RuntimeRoot'
    if manifest is None:
        return _make_pinned(directory, root, inventory_pin, label, jobs)
    rows, (build, version, manifest_sha) = manifest_entries(manifest, with_pin=True)
    walked = _walk(root)
    inventory, files = [], []
    for rel in sorted(walked):
        s = walked[rel]
        row = rows.get(rel)
        assert row is not None, 'not in the %s manifest: %s' % (build, rel)
        kind = TYPES.get(row.get('type'))
        if stat.S_ISDIR(s.st_mode):
            assert kind == 'd', 'type differs from manifest: ' + rel
            inventory.append({'p': rel, 't': 'd', 'm': 0o40555})
        elif stat.S_ISLNK(s.st_mode):
            assert kind == 'l', 'type differs from manifest: ' + rel
            target = os.readlink(root / rel)
            assert target == row['target'], 'symlink target differs from manifest: ' + rel
            inventory.append({'p': rel, 't': 'l', 'm': 0o120755, 'l': target})
        else:
            assert kind == 'f', 'type differs from manifest: ' + rel
            assert s.st_size == row['size'], 'size differs from manifest: ' + rel
            mode = 0o100555 if row['mode'] & 0o111 else 0o100444
            inventory.append({'p': rel, 't': 'f', 'm': mode, 's': row['size'], 'h': row['sha256']})
            files.append((rel, row['sha256']))
        for parent in PurePosixPath(rel).parents:
            if str(parent) != '.':
                assert str(parent) in walked, 'parent missing: ' + rel
    with concurrent.futures.ThreadPoolExecutor(jobs) as pool:
        for rel, (got, want) in zip([r for r, _ in files], pool.map(lambda rw: (sha(root / rw[0]), rw[1]), files)):
            assert got == want, 'bytes differ from manifest: ' + rel
    return _write_sealed(directory, root, inventory, build, version, manifest_sha, len(rows), label)


def _make_pinned(directory, root, pin, label, jobs):
    assert pin and pin in INVENTORIES, 'no runtime fingerprint pins this import (pins.base_layer.inventory_sha256)'
    build, version, manifest_sha = INVENTORIES[pin]
    inventory, digest = tree_inventory(root, jobs)
    assert digest == pin, 'the runtime differs from the %s runtime this kit pins (inventory %s, not %s)' % (build, digest[:12], pin[:12])
    return _write_sealed(directory, root, inventory, build, version, manifest_sha, len(inventory), label)


def _write_sealed(directory, root, inventory, build, version, manifest_sha, manifest_entries_n, label):
    # Read-only: files first, then directories bottom-up (symlink modes are not settable on Linux).
    for item in inventory:
        if item['t'] == 'f':
            os.chmod(root / item['p'], item['m'] & 0o7777)
    for item in sorted((i for i in inventory if i['t'] == 'd'), key=lambda i: -len(i['p'])):
        os.chmod(root / item['p'], 0o555)
    os.chmod(root, 0o555)
    payload = _payload(inventory)
    (directory / INVENTORY).write_bytes(lzma.compress(payload))
    walked = _walk(root)
    counts = {t: sum(1 for i in inventory if i['t'] == t) for t in ('f', 'd', 'l')}
    record = {
        'kind': KIND, 'version': 1, 'runtime_version': version, 'runtime_build': build,
        'label': label or '', 'root': ROOT,
        'source_full_manifest_sha256': manifest_sha,
        'manifest_runtime_entries': manifest_entries_n,
        'entries': len(inventory), 'files': counts['f'], 'directories': counts['d'], 'symlinks': counts['l'],
        'bytes': sum(i.get('s', 0) for i in inventory),
        'complete': len(inventory) == manifest_entries_n,
        'inventory_sha256': hashlib.sha256(payload).hexdigest(),
        'inventory_xz_sha256': sha(directory / INVENTORY),
        'root_mode': root.lstat().st_mode,
        'stat_digest': _stat_digest(root, walked),
        'checks': checks_text(build),
    }
    (directory / 'receipt.json').write_text(json.dumps(record, indent=1, sort_keys=True) + '\n')
    os.chmod(directory / 'receipt.json', 0o444)
    os.chmod(directory / INVENTORY, 0o444)
    digest = sha(directory / 'receipt.json')
    verify(directory, digest)
    return digest, record


def checks_text(build):
    """The receipt's `checks` field (23F77 receipts keep their exact bytes)."""
    return ('every entry is in the pinned %s manifest with the same type; files match its size and sha256; '
            'symlinks match its target text; parents present; tree made read-only before the stat digest' % build)


def _inventory(directory, record):
    payload = lzma.decompress((Path(directory) / INVENTORY).read_bytes())
    assert hashlib.sha256(payload).hexdigest() == record['inventory_sha256'], 'base layer inventory changed'
    return [json.loads(line) for line in payload.splitlines()]


def verify(directory, digest, deep=False):
    """Launch check: receipt pin, inventory pin, and the stat digest of one lstat walk. deep=True rehashes files."""
    directory = Path(directory)
    assert stat.S_ISDIR(directory.lstat().st_mode), 'base layer directory is not a real directory'
    directory = directory.resolve(strict=True)
    receipt = directory / 'receipt.json'
    assert stat.S_ISREG(receipt.lstat().st_mode), 'base layer receipt is not a regular file'
    assert sha(receipt) == digest, 'base layer receipt differs from its launch pin'
    record = json.loads(receipt.read_text())
    assert record['kind'] == KIND and record['version'] == 1
    assert MANIFESTS.get(record['runtime_build']) == (record['runtime_version'], record['source_full_manifest_sha256']), \
        'base layer runtime is not a pinned build'
    assert {p.name for p in directory.iterdir()} == {ROOT, 'receipt.json', INVENTORY}, 'base layer directory contents changed'
    root = directory / ROOT
    assert root.lstat().st_mode == record['root_mode'], 'base layer root type or mode changed'
    inventory = _inventory(directory, record)
    assert len(inventory) == record['entries']
    walked = _walk(root)
    assert set(walked) == {i['p'] for i in inventory}, 'base layer entries changed'
    assert _stat_digest(root, walked) == record['stat_digest'], 'base layer metadata changed since sealing'
    entries = {}
    for item in inventory:
        s = walked[item['p']]
        assert s.st_mode == item['m'] or item['t'] == 'l', 'base layer mode changed: ' + item['p']
        entries[item['p']] = (item['t'], item.get('l'))
    if deep:
        for item in inventory:
            if item['t'] == 'f':
                assert sha(root / item['p']) == item['h'], 'base layer bytes changed: ' + item['p']
            elif item['t'] == 'l':
                assert os.readlink(root / item['p']) == item['l'], 'base layer symlink changed: ' + item['p']
    return {'directory': str(directory), 'root': str(root), 'receipt_sha256': digest, 'label': record['label'],
            'entries_count': record['entries'], 'complete': record['complete'], 'bytes': record['bytes'],
            'stat_digest': record['stat_digest'], 'inventory_sha256': record['inventory_sha256'],
            'deep_checked': bool(deep), 'entries': entries}


def after(record):
    """Re-verify after the launch; the layer must be unchanged (same receipt, same stat digest)."""
    again = verify(record['directory'], record['receipt_sha256'])
    assert again['stat_digest'] == record['stat_digest'], 'base layer changed during the launch'
    return dict({k: v for k, v in record.items() if k != 'entries'}, unchanged_after=True)


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='cmd', required=True)
    m = sub.add_parser('make')
    m.add_argument('--directory', required=True)
    m.add_argument('--manifest', required=True)
    m.add_argument('--label')
    m.add_argument('--jobs', type=int, default=6)
    v = sub.add_parser('verify')
    v.add_argument('--directory', required=True)
    v.add_argument('--receipt', required=True)
    v.add_argument('--deep', action='store_true')
    a = ap.parse_args()
    if a.cmd == 'make':
        digest, record = make(a.directory, a.manifest, a.label, a.jobs)
        print(json.dumps({'receipt_sha256': digest, 'entries': record['entries'], 'files': record['files'],
                          'symlinks': record['symlinks'], 'bytes': record['bytes'], 'complete': record['complete']}))
    else:
        r = verify(a.directory, a.receipt, a.deep)
        print(json.dumps({'ok': True, 'entries': r['entries_count'], 'complete': r['complete'], 'deep': r['deep_checked']}))
