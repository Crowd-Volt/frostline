"""An explicit resource-only view over an authenticated runtime.

DYLD_ROOT_PATH remains the original image tree. This view supplies the measured
missing font and, optionally, the pinned CoreGlyphs data bundle. It never writes
the base tree, replaces code, or copies the shared bundle into a run prefix.
"""
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat

RELATIVE = 'System/Library/Fonts/Core/SFUI.ttf'
FONT_SHA = '0916a44449b8303315b6ce681ad43ade2dae7890afaed85469fd5a4e45c545ea'
FONT_SIZE = 7921268
FULL_MANIFEST = '0bd90aa92eb39b568660ac9878b064740f8d26c52a7b67590e4e3a811880bcb9'
FULL_RECEIPT = 'a33d16727f7a2c041e16f80b71f6e6cebc4de5ac88ba9b33536d172daa62b231'
GLYPH_RECEIPT = 'c55b877eccf21cf315308226bd56c37a9c2a76accf4fd5b5ace23c497e67965b'
GLYPH_RELATIVE = 'System/Library/PrivateFrameworks/SFSymbols.framework/CoreGlyphs.bundle'
GLYPH_ALIAS = 'System/Library/CoreServices/CoreGlyphs.bundle'
GLYPH_ALIAS_TARGET = '../PrivateFrameworks/SFSymbols.framework//CoreGlyphs.bundle'
RUNTIME_PREFIX = 'Contents/Resources/RuntimeRoot/'


def sha(path):
    digest = hashlib.sha256()
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as source:
        assert stat.S_ISREG(os.fstat(source.fileno()).st_mode), 'hash input is not a regular file'
        for chunk in iter(lambda: source.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def inventory(directory):
    """Include directories and link nodes without following any link."""
    assert stat.S_ISDIR(directory.lstat().st_mode), 'resource directory is not a real directory'
    result = {}
    for parent, dirs, files in os.walk(directory, followlinks=False):
        for name in dirs + files:
            path = Path(parent) / name
            result[str(path.relative_to(directory))] = path.lstat().st_mode
    return result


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


def verify_glyph(directory, digest):
    assert digest == GLYPH_RECEIPT, 'CoreGlyphs receipt differs from source pin'
    directory = Path(directory)
    assert stat.S_ISDIR(directory.lstat().st_mode), 'CoreGlyphs input root is not a real directory'
    directory = directory.resolve(strict=True)
    receipt = directory / 'receipt.json'
    assert receipt.lstat().st_mode == 0o100600, 'CoreGlyphs receipt type or mode changed'
    assert sha(receipt) == digest, 'CoreGlyphs receipt differs from launch pin'
    r = json.loads(receipt.read_text())
    assert r['kind'] == 'pinned-runtime-additive-bundle-input'
    assert r['runtime_version'] == '26.5' and r['runtime_build'] == '23F77'
    assert r['source_full_manifest_sha256'] == FULL_MANIFEST
    assert r['source_full_receipt_sha256'] == FULL_RECEIPT
    assert r['canonical_path'] == GLYPH_RELATIVE
    canonical = PurePosixPath(RUNTIME_PREFIX + GLYPH_RELATIVE)
    expected = {'receipt.json': 0o100600}
    files = []
    assert len(r['entries']) == 19
    for entry in r['entries']:
        path = PurePosixPath(entry['path'])
        assert path.as_posix() == entry['path'] and '..' not in path.parts
        relative = path.relative_to(canonical)
        local = str(PurePosixPath('bundle') / relative)
        assert local not in expected, 'duplicate CoreGlyphs input entry'
        if entry['type'] == 'dir':
            assert entry['mode'] == 0o40755
        else:
            # Acquisition materializes the two original hardlink roles as bytes.
            assert entry['type'] in ('file', 'hardlink') and entry['mode'] == 0o100644
            files.append((local, entry))
        expected[local] = entry['mode']
    assert expected.get('bundle') == 0o40755
    alias = r['alias']
    assert alias['path'] == RUNTIME_PREFIX + GLYPH_ALIAS
    assert alias['type'] == 'symlink' and alias['mode'] == 0o120755
    assert alias['target'] == GLYPH_ALIAS_TARGET
    assert inventory(directory) == expected, 'CoreGlyphs input inventory, types, or modes changed'
    for local, entry in files:
        path = directory / local
        assert path.stat().st_size == entry['size'], 'CoreGlyphs input size changed'
        assert sha(path) == entry['sha256'], 'CoreGlyphs input bytes changed'
    return {'directory': str(directory), 'receipt_sha256': digest,
            'source': str(directory / 'bundle'), 'canonical_path': GLYPH_RELATIVE,
            'alias_path': GLYPH_ALIAS, 'alias_target': GLYPH_ALIAS_TARGET}


def install(directory, digest, prefix, runtime_root, *, glyph_directory=None, glyph_digest=None):
    assert (glyph_directory is None) == (glyph_digest is None), 'CoreGlyphs input and receipt must be paired'
    r = verify(directory, digest)
    glyph = verify_glyph(glyph_directory, glyph_digest) if glyph_directory is not None else None
    base = Path(runtime_root).resolve(strict=True)
    root = Path(prefix) / 'runtime-resources'
    root.mkdir(mode=0o700)
    links = []
    additions = [(Path(RELATIVE).parts, 'font')]
    if glyph:
        additions += [(Path(GLYPH_RELATIVE).parts, 'glyph'), (Path(GLYPH_ALIAS).parts, 'alias')]

    def branch(source, destination, depth, additions):
        destination.mkdir(mode=0o700, exist_ok=depth == 0)
        assert not os.path.lexists(source) or source.is_dir(), 'resource branch is not a base directory'
        selected = {parts[depth] for parts, _ in additions}
        for p in sorted(source.iterdir()) if source.exists() else []:
            if p.name in selected:
                continue
            q = destination / p.name
            q.symlink_to(p, target_is_directory=p.is_dir())
            links.append({'relative': str(q.relative_to(root)), 'target': str(p),
                          'resolved': str(p.resolve(strict=True))})
        for name in sorted(selected):
            children = [(parts, kind) for parts, kind in additions if parts[depth] == name]
            q, original = destination / name, source / name
            parts, kind = children[0]
            if depth + 1 < len(parts):
                branch(original, q, depth + 1, children)
                continue
            if kind == 'alias':
                assert not os.path.lexists(original) or (
                    original.is_symlink() and os.readlink(original) == GLYPH_ALIAS_TARGET
                ), 'CoreGlyphs alias differs in base runtime'
                q.symlink_to(GLYPH_ALIAS_TARGET, target_is_directory=True)
            else:
                assert not os.path.lexists(original), kind + ' already exists in base runtime'
                if kind == 'font':
                    with open(r['source'], 'rb') as f, q.open('xb') as out:
                        shutil.copyfileobj(f, out)
                    q.chmod(0o444)
                    assert sha(q) == FONT_SHA
                else:
                    q.symlink_to(glyph['source'], target_is_directory=True)

    branch(base, root, 0, additions)
    r.update(view_root=str(root), base_runtime_root=str(base), symlinks=links,
             view_root_resolved=str(root.resolve(strict=True)),
             installed_font=str(root / RELATIVE),
             scope='Resource-only view: one genuine font plus explicit symlinks to the authenticated base. DYLD_ROOT_PATH and runtime image authentication remain unchanged.')
    if glyph:
        r.update(glyph_input=glyph, installed_glyph_bundle=str(root / GLYPH_RELATIVE),
                 installed_glyph_alias=str(root / GLYPH_ALIAS),
                 scope='Resource-only view: one genuine font, the verified shared CoreGlyphs data bundle and its genuine alias, plus explicit symlinks to the authenticated base. DYLD_ROOT_PATH and runtime image authentication remain unchanged.')
    return after(r)


def after(r):
    verify(r['directory'], r['receipt_sha256'])
    root = Path(r['view_root'])
    assert root.lstat().st_mode == 0o40700, 'resource view root type or mode changed'
    assert str(root.resolve(strict=True)) == r['view_root_resolved'], 'resource view root moved'
    base = Path(r['base_runtime_root'])
    assert base.is_dir() and str(base.resolve(strict=True)) == str(base), 'base runtime root moved'
    expected = {x['relative'] for x in r['symlinks']} | {RELATIVE}
    glyph = None
    if 'glyph_input' in r:
        glyph = verify_glyph(r['glyph_input']['directory'], r['glyph_input']['receipt_sha256'])
        assert glyph == r['glyph_input'], 'CoreGlyphs input identity changed'
        expected |= {GLYPH_RELATIVE, GLYPH_ALIAS}
    directories = {str(parent) for leaf in expected for parent in Path(leaf).parents if str(parent) != '.'}
    actual = inventory(root)
    assert set(actual) == expected | directories, 'resource view inventory changed'
    for directory in directories:
        assert actual[directory] == 0o40700, 'resource view branch type or mode changed'
    assert actual[RELATIVE] == 0o100444, 'installed font type or mode changed'
    assert sha(root / RELATIVE) == FONT_SHA
    for link in r['symlinks']:
        p = root / link['relative']
        assert p.is_symlink() and os.readlink(p) == link['target']
        assert str(p.resolve(strict=True)) == link['resolved']
        assert Path(link['target']).is_relative_to(base)
    if glyph:
        for relative, target in ((GLYPH_RELATIVE, glyph['source']), (GLYPH_ALIAS, GLYPH_ALIAS_TARGET)):
            p = root / relative
            assert p.is_symlink() and os.readlink(p) == target, 'CoreGlyphs overlay link changed'
            assert str(p.resolve(strict=True)) == glyph['source'], 'CoreGlyphs overlay escaped its input'
    return dict(r, resource_view_unchanged=True)
