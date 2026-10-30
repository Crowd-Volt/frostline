"""An explicit resource-only view over an authenticated runtime.

DYLD_ROOT_PATH remains the original image tree. This view supplies the one
measured missing font for CoreText, without writing that tree or replacing code.
"""
import hashlib
import json
import os
from pathlib import Path
import shutil

RELATIVE = 'System/Library/Fonts/Core/SFUI.ttf'
FONT_SHA = '0916a44449b8303315b6ce681ad43ade2dae7890afaed85469fd5a4e45c545ea'
FONT_SIZE = 7921268
FULL_MANIFEST = '0bd90aa92eb39b568660ac9878b064740f8d26c52a7b67590e4e3a811880bcb9'
FULL_RECEIPT = 'a33d16727f7a2c041e16f80b71f6e6cebc4de5ac88ba9b33536d172daa62b231'


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def verify(directory, digest):
    directory = Path(directory).resolve(strict=True)
    receipt = directory / 'receipt.json'
    assert sha(receipt) == digest, 'font receipt differs from launch pin'
    r = json.loads(receipt.read_text())
    assert r['kind'] == 'pinned-runtime-additive-file-input'
    assert r['runtime_version'] == '26.5' and r['runtime_build'] == '23F77'
    assert r['source_full_manifest_sha256'] == FULL_MANIFEST
    assert r['source_full_receipt_sha256'] == FULL_RECEIPT
    e = r['entry']
    assert e['path'] == 'Contents/Resources/RuntimeRoot/' + RELATIVE
    assert e['type'] == 'file' and e['mode'] == 0o100644
    assert e['sha256'] == FONT_SHA and e['size'] == FONT_SIZE
    assert {p.name for p in directory.iterdir()} == {'receipt.json', 'SFUI.ttf'}
    f = directory / 'SFUI.ttf'
    assert not f.is_symlink() and f.is_file()
    assert f.stat().st_size == FONT_SIZE and sha(f) == FONT_SHA
    return {'directory': str(directory), 'receipt_sha256': digest,
            'source': str(f), 'entry': e}


def install(directory, digest, prefix, runtime_root):
    r = verify(directory, digest)
    base = Path(runtime_root).resolve(strict=True)
    root = Path(prefix) / 'runtime-resources'
    root.mkdir(mode=0o700)
    links = []
    parts = Path(RELATIVE).parts

    def branch(source, destination, depth):
        destination.mkdir(mode=0o700, exist_ok=depth == 0)
        for p in sorted(source.iterdir()) if source.exists() else []:
            if p.name == parts[depth]:
                continue
            q = destination / p.name
            q.symlink_to(p, target_is_directory=p.is_dir())
            links.append({'relative': str(q.relative_to(root)), 'target': str(p),
                          'resolved': str(p.resolve(strict=True))})
        q = destination / parts[depth]
        if depth + 1 == len(parts):
            assert not (source / parts[depth]).exists(), 'font already exists in base runtime'
            with open(r['source'], 'rb') as f, q.open('xb') as out:
                shutil.copyfileobj(f, out)
            q.chmod(0o444)
            assert sha(q) == FONT_SHA
        else:
            branch(source / parts[depth], q, depth + 1)

    branch(base, root, 0)
    r.update(view_root=str(root), base_runtime_root=str(base), symlinks=links,
             installed_font=str(root / RELATIVE),
             scope='Resource-only view: one genuine font plus explicit symlinks to the authenticated base. DYLD_ROOT_PATH and runtime image authentication remain unchanged.')
    return after(r)


def after(r):
    verify(r['directory'], r['receipt_sha256'])
    root = Path(r['view_root'])
    assert sha(root / RELATIVE) == FONT_SHA
    expected = {x['relative'] for x in r['symlinks']} | {RELATIVE}
    actual = set()
    for parent, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            p = Path(parent) / name
            if p.is_symlink() or p.is_file():
                actual.add(str(p.relative_to(root)))
    assert actual == expected, 'resource view inventory changed'
    for link in r['symlinks']:
        p = root / link['relative']
        assert p.is_symlink() and os.readlink(p) == link['target']
        assert str(p.resolve(strict=True)) == link['resolved']
        assert Path(link['target']).is_relative_to(Path(r['base_runtime_root']))
    return dict(r, resource_view_unchanged=True)
