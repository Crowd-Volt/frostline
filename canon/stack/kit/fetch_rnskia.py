#!/usr/bin/env python3
"""Make CACHE/rnskia (the React Native Skia headers the runner compiles RN apps against) from the public npm package.

  fetch_rnskia.py CACHE [--archive FILE]

CACHE is the kit build's inputs `cache` folder; seal.py and make_kit412.py read rnskia/ from there.

The tree is the package's cpp/skia/include/ and cpp/skia/modules/skcms/, byte for byte: @shopify/react-native-skia 2.4.18
(its licence and Skia's: stack/legal/THIRD-PARTY-NOTICES, which every kit carries). The archive's sha256 and the finished tree's digest (seal.py tree_digest,
the recipe's rnskia_include.tree_sha256) are both checked; on any difference nothing is written. --archive uses a copy
already on disk instead of downloading it. MEASURED 2026-12-11: the 380 files equal the build lab's tree, digest below.
"""
import argparse
import hashlib
import json
import shutil
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

URL = 'https://registry.npmjs.org/@shopify/react-native-skia/-/react-native-skia-2.4.18.tgz'
ARCHIVE_SHA256 = 'a7d8ddfa2aba749a992d26f4a4b414853c36d20ae3ecc12e9fb697359832fb1a'
TREE_SHA256 = 'adc65e5247951a658b54bf5c26f5355db93fd9da99f47f70ea84c61277391bbc'
FILES = 380
# package paths kept, relative to the package root; each lands under rnskia/ with the leading package/ removed
KEEP = ('cpp/skia/include/', 'cpp/skia/modules/skcms/')


def sha(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def tree_digest(root):
    """seal.py's tree_digest: sha256 of the sorted {relative path: file sha256} JSON."""
    files = {str(p.relative_to(root)): sha(p) for p in sorted(root.rglob('*')) if p.is_file()}
    return hashlib.sha256(json.dumps(files, sort_keys=True).encode()).hexdigest(), len(files)


def extract(archive, out):
    """Write the kept headers of ARCHIVE under OUT (regular files only, mode 0644). Members outside the kept part are
    skipped (nothing outside it is written); a link, or a path with '..' or an absolute name, in the kept part is refused."""
    with tarfile.open(archive, 'r:gz') as tf:
        for m in tf.getmembers():
            name = m.name[len('package/'):] if m.name.startswith('package/') else None
            if name is None or not name.startswith(KEEP):
                continue
            parts = Path(name).parts
            if '..' in parts or Path(name).is_absolute():
                raise SystemExit('fetch_rnskia: unsafe path in the archive: %s' % m.name)
            if m.isdir():
                continue
            if not m.isfile():
                raise SystemExit('fetch_rnskia: not a regular file in the archive: %s' % m.name)
            dest = out / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            with tf.extractfile(m) as src, open(dest, 'wb') as dst:
                shutil.copyfileobj(src, dst)
            dest.chmod(0o644)


def build(cache, archive, archive_sha256=ARCHIVE_SHA256, tree_sha256=TREE_SHA256, files=FILES):
    if sha(archive) != archive_sha256:
        raise SystemExit('fetch_rnskia: %s is not the pinned archive (sha256 %s)' % (archive, archive_sha256))
    target = Path(cache) / 'rnskia'
    with tempfile.TemporaryDirectory(prefix='rnskia-', dir=str(Path(cache))) as scratch:
        made = Path(scratch) / 'rnskia'
        extract(archive, made)
        digest, count = tree_digest(made)
        if (digest, count) != (tree_sha256, files):
            raise SystemExit('fetch_rnskia: the tree is %s (%d files), the pin %s (%d files)' % (digest, count, tree_sha256, files))
        # the checked tree replaces the old one; not atomic: a crash between the two steps leaves no rnskia/, and
        # the next run makes it again
        if target.exists():
            shutil.rmtree(target)
        made.rename(target)
    return target


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('cache', type=Path, help="the inputs' cache folder to write rnskia/ into")
    ap.add_argument('--archive', type=Path, help='the pinned archive, already downloaded')
    args = ap.parse_args(argv)
    if not args.cache.is_dir():
        raise SystemExit('fetch_rnskia: %s is not a folder' % args.cache)
    with tempfile.TemporaryDirectory(prefix='rnskia-dl-') as scratch:
        archive = args.archive
        if archive is None:
            archive = Path(scratch) / 'react-native-skia.tgz'
            with urllib.request.urlopen(URL, timeout=120) as r, open(archive, 'wb') as f:
                shutil.copyfileobj(r, f)
        target = build(args.cache, archive)
    print('rnskia', target, TREE_SHA256[:12], FILES, 'files')
    return 0


if __name__ == '__main__':
    sys.exit(main())
