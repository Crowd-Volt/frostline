#!/usr/bin/env python3
"""Make CACHE/canvaskit (the CanvasKit the live canvas draws device scenes with) from the public npm package.

  fetch_canvaskit.py CACHE [--archive FILE]

CACHE is the kit build's inputs `cache` folder; make_kit412.py puts canvaskit/ into the kit as stack/canvaskit/, beside
canvaskit-NOTICES.txt (the licences of everything canvaskit.wasm links: stack/legal/THIRD-PARTY-NOTICES names them).

The files are the package's bin/canvaskit.js and bin/canvaskit.wasm, byte for byte: canvaskit-wasm 0.42.0 (its licence is
in stack/legal/components.json). The archive's sha256 and each file's sha256 are checked; on any difference nothing is written. --archive uses a
copy already on disk instead of downloading it. The kit is the only place the browser's copy comes from: live.py serves
it, checked against FILES again at its start, and nothing reaches out for it while serving.
"""
import argparse
import hashlib
import shutil
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

VERSION = '0.42.0'
URL = 'https://registry.npmjs.org/canvaskit-wasm/-/canvaskit-wasm-%s.tgz' % VERSION
ARCHIVE_SHA256 = 'ba667f46830ac2a70c6d76ab2c1ac790b0d15a2bf6ed2c842ce97231478b1f80'
# the files kept, from the package's bin/; review/live/live.py pins the same two (a test holds them equal)
FILES = {
    'canvaskit.js': '443777592179808354031cf411d8d43cac9f6b98d1227123c5c22d401b0fbf7f',
    'canvaskit.wasm': '25ebed8e60158c5854f8dc807b936daca21354f8bfb6a2231266b0a93812f301',
}
MAX_FILE = 64 << 20   # a member larger than this is not the pinned file: refused before it is read


def sha(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def extract(archive, out):
    """Write package/bin/<name> of ARCHIVE for each name in FILES under OUT (mode 0644). Every other member is skipped;
    a kept name that is not a regular file is refused."""
    out.mkdir(parents=True, exist_ok=True)
    found = set()
    with tarfile.open(archive, 'r:gz') as tf:
        for m in tf.getmembers():
            name = m.name[len('package/bin/'):] if m.name.startswith('package/bin/') else None
            if name not in FILES:
                continue
            if not m.isfile() or m.size > MAX_FILE:
                raise SystemExit('fetch_canvaskit: package/bin/%s is not a regular file of the pinned size' % name)
            with tf.extractfile(m) as src, open(out / name, 'wb') as dst:
                shutil.copyfileobj(src, dst)
            (out / name).chmod(0o644)
            found.add(name)
    missing = sorted(set(FILES) - found)
    if missing:
        raise SystemExit('fetch_canvaskit: the archive has no %s' % ', '.join(missing))


def check(folder):
    """FOLDER holds exactly the pinned files, each of its pinned sha256; a SystemExit names the first that differs."""
    folder = Path(folder)
    if not folder.is_dir():
        raise SystemExit('fetch_canvaskit: no %s: run kit/fetch_canvaskit.py CACHE' % folder)
    names = sorted(p.name for p in folder.iterdir())
    if names != sorted(FILES):
        raise SystemExit('fetch_canvaskit: %s holds %s, not %s' % (folder, names, sorted(FILES)))
    for name, want in FILES.items():
        if sha(folder / name) != want:
            raise SystemExit('fetch_canvaskit: %s/%s is not the pinned file (sha256 %s)' % (folder, name, want))
    return folder


def canvaskit_dir(cache):
    """CACHE/canvaskit, checked: what make_kit412.py puts into the kit"""
    return check(Path(cache) / 'canvaskit')


def build(cache, archive, archive_sha256=ARCHIVE_SHA256):
    if sha(archive) != archive_sha256:
        raise SystemExit('fetch_canvaskit: %s is not the pinned archive (sha256 %s)' % (archive, archive_sha256))
    target = Path(cache) / 'canvaskit'
    with tempfile.TemporaryDirectory(prefix='canvaskit-', dir=str(Path(cache))) as scratch:
        made = Path(scratch) / 'canvaskit'
        extract(archive, made)
        check(made)
        # the checked files replace the old ones; not atomic: a crash between the two steps leaves no canvaskit/, and the
        # next run makes it again
        if target.exists():
            shutil.rmtree(target)
        made.rename(target)
    return target


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('cache', type=Path, help="the inputs' cache folder to write canvaskit/ into")
    ap.add_argument('--archive', type=Path, help='the pinned archive, already downloaded')
    args = ap.parse_args(argv)
    if not args.cache.is_dir():
        raise SystemExit('fetch_canvaskit: %s is not a folder' % args.cache)
    with tempfile.TemporaryDirectory(prefix='canvaskit-dl-') as scratch:
        archive = args.archive
        if archive is None:
            archive = Path(scratch) / 'canvaskit-wasm.tgz'
            with urllib.request.urlopen(URL, timeout=120) as r, open(archive, 'wb') as f:
                if f.write(r.read(MAX_FILE + 1)) > MAX_FILE:   # the pinned archive is far smaller: never fill the disk
                    raise SystemExit('fetch_canvaskit: %s is larger than %d bytes, not the pinned archive' % (URL, MAX_FILE))
        target = build(args.cache, archive)
    print('canvaskit', VERSION, target, ' '.join('%s %s' % (n, h[:12]) for n, h in FILES.items()))
    return 0


if __name__ == '__main__':
    sys.exit(main())
