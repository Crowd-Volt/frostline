"""An authenticated font/resource view with optional byte-identical image copies.

Font-only views leave DYLD_ROOT_PATH on the original image tree. CoreGlyphs views
copy exactly dyld_sim, libdyld, and SFSymbols so the loader's real paths and genuine
framework bundle discovery can use this view. These copies retain pinned Apple
bytes; all other images remain base symlinks. The shared bundle uses Darling's
explicit /Volumes/SystemRoot host escape so its link also works from the bare
guest /runtime-resources path. It is never copied, and neither the base tree nor
the resource inputs are changed.

The default-off TextInputUI branch copies one exact 240-node framework and uses
the same three fixed loader image copies. It authenticates the UIKit consumer,
permits only a byte-identical base subset, and never changes the base.

ICU data remains independently copied by default. Explicit shared ICU mode needs
the CoreGlyphs namespace view and enforces the pinned inherited Landlock write
boundary before creating any shared link; unsupported confinement is refused.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat
import types

RELATIVE = 'System/Library/Fonts/Core/SFUI.ttf'
FONT_SHA = '0916a44449b8303315b6ce681ad43ade2dae7890afaed85469fd5a4e45c545ea'
FONT_SIZE = 7921268
EXTRA_FONTS = {
    'System/Library/Fonts/Core/Helvetica.ttc': {
        'size': 1195996,
        'sha256': 'e5af39f85fa200eb0dfe5783c21de76139d76edeee6f3cebbe795b9d2f6cd5a1',
    },
    'System/Library/Fonts/Core/LastResort.otf': {
        'size': 2532,
        'sha256': '31eee5cd991e615fa7c8288555ace70b1170b4c18e35cbd18cf49428aa41838c',
    },
}
ICU_FILES = {
    'usr/share/icu/icudt78l.dat': {
        'mode': 0o100444,
        'size': 35444704,
        'sha256': 'e95268c396c0ea5cfa122f754afbebebb631028a9451ed81c122e45028afed4b',
    },
    'usr/share/icu/icutzformat.txt': {
        'mode': 0o100644,
        'size': 3,
        'sha256': '327d09f9e798492441b2a7839e2ce11498c64ae4c36ea98e248b89c5fc3172fe',
    },
}
ICU_CONSUMER = {'path': 'Contents/Resources/RuntimeRoot/usr/lib/libicucore.A.dylib',
                'sha256': 'f8d22e1bbfd036f5e6b5bfdbe42a2452e5ab2499abc246739b4dc585e94cb269'}
FULL_MANIFEST = '0bd90aa92eb39b568660ac9878b064740f8d26c52a7b67590e4e3a811880bcb9'
FULL_RECEIPT = 'a33d16727f7a2c041e16f80b71f6e6cebc4de5ac88ba9b33536d172daa62b231'
GLYPH_RECEIPT = 'c55b877eccf21cf315308226bd56c37a9c2a76accf4fd5b5ace23c497e67965b'
GLYPH_RELATIVE = 'System/Library/PrivateFrameworks/SFSymbols.framework/CoreGlyphs.bundle'
GLYPH_ALIAS = 'System/Library/CoreServices/CoreGlyphs.bundle'
GLYPH_ALIAS_TARGET = '../PrivateFrameworks/SFSymbols.framework//CoreGlyphs.bundle'
DARLING_HOST_ROOT = '/Volumes/SystemRoot'
# Existing owned Landlock helper: ABI >= 3 handles writes, replacement and truncate.
ICU_WRITE_GUARD_SHA = '37bb29e113e949e6f265a39649659e5621d728f4f2b5f9a3b7459591fa0df106'
GLYPH_IMAGE_HASHES = {
    'usr/lib/dyld_sim': '13e618780deeb4b3d93d1c9306f4a96744782a9399c1578acc9d8a211a0159bf',
    'usr/lib/system/libdyld.dylib': '4acd7af11b89c041c64e0af76ac33757f2e424be97868fb12c510bd85fb28674',
    'System/Library/PrivateFrameworks/SFSymbols.framework/SFSymbols': '27d6f05d8cd6e4ec645807d0be1a7f41cb55c2d4fe5041d821a6105689b827d2',
}
RUNTIME_PREFIX = 'Contents/Resources/RuntimeRoot/'
_textinputui_spec = importlib.util.spec_from_file_location('pinned_textinputui', Path(__file__).with_name('textinputui.py'))
textinputui = importlib.util.module_from_spec(_textinputui_spec)
_textinputui_spec.loader.exec_module(textinputui)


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


def _metadata_identity(metadata):
    return {'device': metadata.st_dev, 'inode': metadata.st_ino,
            'mode': metadata.st_mode, 'size': metadata.st_size,
            'nlink': metadata.st_nlink}


def _identity(path):
    return _metadata_identity(Path(path).lstat())


def verify_extra_fonts(directory, digest):
    directory = Path(directory)
    assert stat.S_ISDIR(directory.lstat().st_mode), 'extra-font input root is not a real directory'
    directory = directory.resolve(strict=True)
    receipt = directory / 'receipt.json'
    assert stat.S_ISREG(receipt.lstat().st_mode), 'extra-font receipt is not a regular file'
    with os.fdopen(os.open(receipt, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as source:
        receipt_identity = _metadata_identity(os.fstat(source.fileno()))
        payload = source.read()
    assert hashlib.sha256(payload).hexdigest() == digest, 'extra-font receipt differs from launch pin'
    r = json.loads(payload)
    assert r['kind'] == 'pinned-runtime-additive-font-input'
    assert r['runtime_version'] == '26.5' and r['runtime_build'] == '23F77'
    assert r['source_full_manifest_sha256'] == FULL_MANIFEST
    assert r['source_full_receipt_sha256'] == FULL_RECEIPT
    entries = {}
    assert len(r['entries']) == len(EXTRA_FONTS), 'extra-font entry count changed'
    for entry in r['entries']:
        path = PurePosixPath(entry['path'])
        assert path.as_posix() == entry['path'] and '..' not in path.parts
        relative = str(path.relative_to(RUNTIME_PREFIX))
        assert relative in EXTRA_FONTS and relative not in entries, 'extra-font entry set changed'
        expected = EXTRA_FONTS[relative]
        assert entry['type'] == 'file' and entry['mode'] == 0o100644
        assert entry['size'] == expected['size'] and entry['sha256'] == expected['sha256']
        entries[relative] = entry
    expected_inventory = {'receipt.json': receipt.lstat().st_mode}
    expected_inventory.update({Path(relative).name: 0o100644 for relative in EXTRA_FONTS})
    assert inventory(directory) == expected_inventory, 'extra-font input inventory, types, or modes changed'
    fonts = []
    for relative in sorted(EXTRA_FONTS):
        source = directory / Path(relative).name
        identity = _identity(source)
        assert identity['size'] == EXTRA_FONTS[relative]['size'], 'extra-font input size changed'
        assert sha(source) == EXTRA_FONTS[relative]['sha256'], 'extra-font input bytes changed'
        assert _identity(source) == identity, 'extra-font source identity changed while hashing'
        fonts.append({'relative': relative, 'source': str(source),
                      'entry': entries[relative], 'identity': identity})
    return {'directory': str(directory), 'receipt_sha256': digest,
            'directory_identity': _identity(directory), 'receipt_identity': receipt_identity,
            'fonts': fonts}


def verify_icu(directory, digest):
    """The two genuine ICU data files libicucore opens under IPHONE_SIMULATOR_ROOT/usr/share/icu."""
    directory = Path(directory)
    assert stat.S_ISDIR(directory.lstat().st_mode), 'ICU input root is not a real directory'
    directory = directory.resolve(strict=True)
    receipt = directory / 'receipt.json'
    assert stat.S_ISREG(receipt.lstat().st_mode), 'ICU receipt is not a regular file'
    with os.fdopen(os.open(receipt, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as source:
        receipt_identity = _metadata_identity(os.fstat(source.fileno()))
        payload = source.read()
    assert hashlib.sha256(payload).hexdigest() == digest, 'ICU receipt differs from launch pin'
    r = json.loads(payload)
    assert r['kind'] == 'pinned-runtime-additive-icu-input'
    assert r['runtime_version'] == '26.5' and r['runtime_build'] == '23F77'
    assert r['source_full_manifest_sha256'] == FULL_MANIFEST
    assert r['source_full_receipt_sha256'] == FULL_RECEIPT
    assert r['consumer'] == ICU_CONSUMER, 'ICU consumer image changed'
    entries = {}
    assert len(r['entries']) == len(ICU_FILES), 'ICU entry count changed'
    for entry in r['entries']:
        path = PurePosixPath(entry['path'])
        assert path.as_posix() == entry['path'] and '..' not in path.parts
        relative = str(path.relative_to(RUNTIME_PREFIX))
        assert relative in ICU_FILES and relative not in entries, 'ICU entry set changed'
        expected = ICU_FILES[relative]
        # The genuine manifest mode (icudt78l.dat is read-only in the runtime); input copies are 0644.
        assert entry['type'] == 'file' and entry['mode'] == expected['mode']
        assert entry['size'] == expected['size'] and entry['sha256'] == expected['sha256']
        entries[relative] = entry
    expected_inventory = {'receipt.json': receipt.lstat().st_mode}
    expected_inventory.update({Path(relative).name: 0o100644 for relative in ICU_FILES})
    assert inventory(directory) == expected_inventory, 'ICU input inventory, types, or modes changed'
    files = []
    for relative in sorted(ICU_FILES):
        source = directory / Path(relative).name
        identity = _identity(source)
        assert identity['size'] == ICU_FILES[relative]['size'], 'ICU input size changed'
        assert sha(source) == ICU_FILES[relative]['sha256'], 'ICU input bytes changed'
        assert _identity(source) == identity, 'ICU source identity changed while hashing'
        files.append({'relative': relative, 'source': str(source),
                      'entry': entries[relative], 'identity': identity})
    return {'directory': str(directory), 'receipt_sha256': digest,
            'directory_identity': _identity(directory), 'receipt_identity': receipt_identity,
            'files': files}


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


def _image_source(base, relative):
    """Authenticate only one of the three fixed images needed by this view."""
    expected = GLYPH_IMAGE_HASHES[relative]
    source = base / relative
    metadata = source.lstat()
    assert stat.S_ISREG(metadata.st_mode), 'image source is not a regular file'
    assert source.resolve(strict=True) == source, 'image source path contains a symlink'
    assert sha(source) == expected, 'image source differs from pinned Apple bytes'
    return {'relative': relative, 'source': str(source), 'sha256': expected,
            'size': metadata.st_size, 'source_mode': metadata.st_mode,
            'source_nlink': metadata.st_nlink, 'source_device': metadata.st_dev,
            'source_inode': metadata.st_ino}


def _glyph_bundle_link(glyph):
    source = glyph['source']
    assert Path(source).is_absolute(), 'CoreGlyphs shared source is not absolute'
    return {'namespace': 'darling-host-escape', 'namespace_prefix': DARLING_HOST_ROOT,
            'target': DARLING_HOST_ROOT + source, 'source': source,
            'translation': 'Strip exactly the namespace prefix to obtain the authenticated absolute native source; the guest target is not a native host path.'}


def _canonical_directory(path):
    path = Path(path)
    assert path.is_absolute() and '..' not in path.parts, 'shared ICU needs canonical absolute paths'
    assert path.resolve(strict=True) == path, 'shared ICU path contains a symlink'
    assert stat.S_ISDIR(path.lstat().st_mode), 'shared ICU path is not a real directory'
    return path


def _path_binding(path):
    """Pin ancestors too; ignore changing directory sizes/link counts in run roots."""
    result = []
    for node in reversed((path, *path.parents)):
        s = node.lstat()
        result.append(dict(path=str(node), device=s.st_dev, inode=s.st_ino,
                           uid=s.st_uid, gid=s.st_gid, mode=s.st_mode))
    return result


def _shared_icu_input(icu):
    directory = _canonical_directory(icu['directory'])
    assert verify_icu(directory, icu['receipt_sha256']) == icu, 'shared ICU input identity changed'
    identities = {}
    for path in [directory / 'receipt.json', *(Path(item['source']) for item in icu['files'])]:
        assert path.resolve(strict=True) == path, 'shared ICU source path contains a symlink'
        s = path.lstat()
        assert stat.S_ISREG(s.st_mode) and s.st_nlink == 1, 'shared ICU source must be an unaliased regular file'
        identities[str(path)] = dict(_metadata_identity(s), uid=s.st_uid, gid=s.st_gid)
    return dict(ancestors=_path_binding(directory), files=identities)


def _icu_guard_source():
    path = Path(__file__).resolve().parent.parent / 'arm-cpu-query/source_guard.py'
    assert path.resolve(strict=True) == path, 'shared ICU guard path contains a symlink'
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as source:
        assert stat.S_ISREG(os.fstat(source.fileno()).st_mode), 'shared ICU guard is not a regular file'
        payload = source.read()
    assert hashlib.sha256(payload).hexdigest() == ICU_WRITE_GUARD_SHA, 'shared ICU write guard differs from pin'
    return path, payload


def _restrict_icu_writes(outputs):
    """Restrict this runner BEFORE creating links, servers or app children.

    This is an enforced inherited boundary, not a caller-supplied safety claim.
    The existing helper fails on non-Linux/aarch64 or missing Landlock ABI 3.
    Execute the authenticated bytes, avoiding a hash-then-import path race.
    """
    path, payload = _icu_guard_source()
    guard = types.ModuleType('shared_icu_write_guard')
    exec(compile(payload, str(path), 'exec'), guard.__dict__)
    return guard.restrict(outputs)


def _icu_protection(icu, prefix, outputs):
    assert outputs, 'shared ICU requires explicit confined output directories'
    source = _canonical_directory(icu['directory'])
    prefix = _canonical_directory(prefix)
    allowed = [_canonical_directory(p) for p in outputs]
    assert len(set(allowed)) == len(allowed), 'shared ICU output roots are duplicated'
    for output in allowed:
        assert not source.is_relative_to(output) and not output.is_relative_to(source), 'shared ICU input overlaps a writable root'
    assert any(prefix.is_relative_to(p) for p in allowed), 'shared ICU view is outside confined outputs'
    return dict(mechanism='Landlock', guard_sha256=ICU_WRITE_GUARD_SHA,
                allowed_outputs=[str(p) for p in allowed],
                output_bindings=[_path_binding(p) for p in allowed],
                prefix_binding=_path_binding(prefix), input_binding=_shared_icu_input(icu))


def _icu_data_link(item, root):
    # Same exact host-escape translation as the qualified CoreGlyphs bundle.
    source = Path(item['source'])
    assert source.is_absolute() and source.resolve(strict=True) == source, 'shared ICU native source changed'
    return dict(_glyph_bundle_link(item), relative=item['relative'],
                destination=str(root / item['relative']), source_identity=item['identity'],
                parent_binding=_path_binding((root / item['relative']).parent),
                size=item['entry']['size'], sha256=item['entry']['sha256'])


def install(directory, digest, prefix, runtime_root, *, glyph_directory=None, glyph_digest=None,
            extra_font_directory=None, extra_font_digest=None, icu_directory=None, icu_digest=None,
            icu_shared=False, icu_shared_outputs=None, textinputui_directory=None, textinputui_digest=None):
    assert (textinputui_directory is None) == (textinputui_digest is None), 'TextInputUI input and receipt must be paired'
    assert textinputui_directory is None or not icu_shared, 'TextInputUI with shared ICU is not qualified'
    assert (glyph_directory is None) == (glyph_digest is None), 'CoreGlyphs input and receipt must be paired'
    assert (extra_font_directory is None) == (extra_font_digest is None), 'extra-font input and receipt must be paired'
    assert (icu_directory is None) == (icu_digest is None), 'ICU input and receipt must be paired'
    assert type(icu_shared) is bool, 'shared ICU option must be boolean'
    assert icu_shared or icu_shared_outputs is None, 'shared ICU output roots require shared mode'
    if icu_shared:
        assert icu_directory is not None, 'shared ICU requires paired ICU input and receipt'
        assert glyph_directory is not None, 'shared ICU requires the qualified CoreGlyphs namespace view'
        _canonical_directory(icu_directory)
    r = verify(directory, digest)
    extra_fonts = verify_extra_fonts(extra_font_directory, extra_font_digest) if extra_font_directory is not None else None
    extra_sources = {font['relative']: font for font in extra_fonts['fonts']} if extra_fonts else {}
    extra_copies = []
    icu = verify_icu(icu_directory, icu_digest) if icu_directory is not None else None
    icu_sources = {item['relative']: item for item in icu['files']} if icu else {}
    icu_copies = []
    glyph = verify_glyph(glyph_directory, glyph_digest) if glyph_directory is not None else None
    glyph_link = _glyph_bundle_link(glyph) if glyph else None
    icu_links = []
    if icu_shared:
        protection = _icu_protection(icu, prefix, icu_shared_outputs)
        abi = _restrict_icu_writes(protection['allowed_outputs'])
        assert type(abi) is int and abi >= 3, 'shared ICU requires enforced Landlock ABI >= 3'
        assert _icu_protection(icu, prefix, icu_shared_outputs) == protection, 'shared ICU namespace changed during confinement'
        protection['abi'] = abi
    base = Path(runtime_root).resolve(strict=True)
    tui = textinputui.prepare(textinputui_directory, textinputui_digest, base) if textinputui_directory is not None else None
    tui_copy = None
    images = {relative: _image_source(base, relative) for relative in GLYPH_IMAGE_HASHES} if glyph or tui else {}
    root = Path(prefix) / 'runtime-resources'
    root.mkdir(mode=0o700)
    links = []
    additions = [(Path(RELATIVE).parts, 'font')]
    additions += [(Path(relative).parts, 'extra_font') for relative in extra_sources]
    additions += [(Path(relative).parts, 'icu') for relative in icu_sources]
    if glyph:
        additions += [(Path(GLYPH_RELATIVE).parts, 'glyph'), (Path(GLYPH_ALIAS).parts, 'alias')]
    if images:
        additions += [(Path(relative).parts, 'image') for relative in GLYPH_IMAGE_HASHES]
    if tui:
        additions += [(Path(textinputui.FRAMEWORK).parts, 'textinputui')]

    def branch(source, destination, depth, additions):
        nonlocal tui_copy
        destination.mkdir(mode=0o700, exist_ok=depth == 0)
        assert not os.path.lexists(source) or source.is_dir(), 'resource branch is not a base directory'
        selected = {parts[depth] for parts, _ in additions}
        for p in sorted(source.iterdir()) if source.exists() else []:
            if p.name in selected:
                continue
            q = destination / p.name
            # Keep the loader's working relative base-image links. Their native
            # resolution is authenticated below; this does not establish that
            # an external relative link works from a bare guest resource path.
            target = os.path.relpath(p, q.parent)
            q.symlink_to(target, target_is_directory=p.is_dir())
            links.append({'relative': str(q.relative_to(root)), 'target': target, 'source': str(p),
                          'resolved': str(p.resolve(strict=True))})
        for name in sorted(selected):
            children = [(parts, kind) for parts, kind in additions if parts[depth] == name]
            q, original = destination / name, source / name
            parts, kind = children[0]
            if depth + 1 < len(parts):
                branch(original, q, depth + 1, children)
                continue
            if kind == 'textinputui':
                tui_copy = textinputui.install(tui, q)
            elif kind == 'alias':
                assert not os.path.lexists(original) or (
                    original.is_symlink() and os.readlink(original) == GLYPH_ALIAS_TARGET
                ), 'CoreGlyphs alias differs in base runtime'
                q.symlink_to(GLYPH_ALIAS_TARGET, target_is_directory=True)
            elif kind == 'image':
                image = images[str(q.relative_to(root))]
                with open(image['source'], 'rb') as f, q.open('xb') as out:
                    shutil.copyfileobj(f, out)
                q.chmod(0o444)
                image.update(destination=str(q), mode=0o100444)
            else:
                assert not os.path.lexists(original), kind + ' already exists in base runtime'
                if kind == 'extra_font':
                    font = extra_sources[str(q.relative_to(root))]
                    with os.fdopen(os.open(font['source'], os.O_RDONLY | os.O_NOFOLLOW), 'rb') as f, q.open('xb') as out:
                        assert _metadata_identity(os.fstat(f.fileno())) == font['identity'], 'extra-font source identity changed before copy'
                        shutil.copyfileobj(f, out)
                    q.chmod(0o444)
                    extra_copies.append({'relative': font['relative'], 'source': font['source'],
                        'source_identity': font['identity'], 'destination': str(q),
                        'installed_identity': _identity(q), 'size': font['entry']['size'],
                        'sha256': font['entry']['sha256']})
                elif kind == 'icu':
                    item = icu_sources[str(q.relative_to(root))]
                    if icu_shared:
                        link = _icu_data_link(item, root)
                        q.symlink_to(link['target'])
                        icu_links.append(dict(link, installed_identity=_identity(q)))
                        continue
                    with os.fdopen(os.open(item['source'], os.O_RDONLY | os.O_NOFOLLOW), 'rb') as f, q.open('xb') as out:
                        assert _metadata_identity(os.fstat(f.fileno())) == item['identity'], 'ICU source identity changed before copy'
                        shutil.copyfileobj(f, out)
                    q.chmod(0o444)
                    icu_copies.append({'relative': item['relative'], 'source': item['source'],
                        'source_identity': item['identity'], 'destination': str(q),
                        'installed_identity': _identity(q), 'size': item['entry']['size'],
                        'sha256': item['entry']['sha256']})
                elif kind == 'font':
                    with open(r['source'], 'rb') as f, q.open('xb') as out:
                        shutil.copyfileobj(f, out)
                    q.chmod(0o444)
                    assert sha(q) == FONT_SHA
                else:
                    # A relative escape above the process vchroot is clamped
                    # when NSBundle reopens the bare /runtime-resources path.
                    q.symlink_to(glyph_link['target'], target_is_directory=True)

    branch(base, root, 0, additions)
    r.update(view_root=str(root), base_runtime_root=str(base), symlinks=links,
             view_root_resolved=str(root.resolve(strict=True)),
             installed_font=str(root / RELATIVE),
             scope='Resource-only view: one genuine font plus explicit symlinks to the authenticated base. DYLD_ROOT_PATH and runtime image authentication remain unchanged.')
    if glyph:
        r.update(glyph_input=glyph, installed_glyph_bundle=str(root / GLYPH_RELATIVE),
                 installed_glyph_alias=str(root / GLYPH_ALIAS),
                 glyph_bundle_link=glyph_link,
                 image_copies=list(images.values()), dyld_root=str(root),
                 scope='Genuine resource discovery view: one genuine font, the verified shared CoreGlyphs data bundle through an exact Darling host-escape link and its genuine alias, plus byte-identical pinned copies of exactly dyld_sim, libdyld, and SFSymbols. All other images remain base symlinks. DYLD_ROOT_PATH uses this view; original runtime images and authentication remain unchanged. No code implementation is substituted.')
    if tui:
        r.update(textinputui_bundle=tui_copy, image_copies=list(images.values()), dyld_root=str(root),
                 scope=(r['scope'] if glyph else 'Genuine resource discovery view: one genuine font and byte-identical pinned copies of exactly dyld_sim, libdyld and SFSymbols; other base images remain symlinks.') + ' The exact pinned TextInputUI framework is an independent read-only bundle copy; all three runtime roots use this view. No app or keyboard qualification is granted.')
    if extra_fonts:
        r.update(extra_font_input=extra_fonts, extra_font_copies=extra_copies,
                 scope=r['scope'] + ' Two optional genuine Helvetica and LastResort font files are independent read-only copies; no rendering or UI qualification is granted.')
    if icu:
        if icu_shared:
            r.update(icu_input=icu, icu_mode='shared', icu_links=icu_links,
                     icu_shared_protection=protection,
                     scope=r['scope'] + ' The two authenticated ICU data files use exact Darling host-escape links. The runner, server and app descendants inherit the pinned Landlock write boundary before links are installed; original inputs are outside every writable root. No Foundation, URL, app or parity qualification is granted.')
        else:
            r.update(icu_input=icu, icu_copies=icu_copies,
                     scope=r['scope'] + ' The two genuine ICU data files libicucore opens under the simulator root are independent read-only copies; no Foundation, URL, app or parity qualification is granted.')
    return after(r)


def after(r):
    verify(r['directory'], r['receipt_sha256'])
    root = Path(r['view_root'])
    assert root.lstat().st_mode == 0o40700, 'resource view root type or mode changed'
    assert str(root.resolve(strict=True)) == r['view_root_resolved'], 'resource view root moved'
    base = Path(r['base_runtime_root'])
    assert base.is_dir() and str(base.resolve(strict=True)) == str(base), 'base runtime root moved'
    expected = {x['relative'] for x in r['symlinks']} | {RELATIVE}
    extra_fonts = None
    if 'extra_font_input' in r:
        extra_fonts = verify_extra_fonts(r['extra_font_input']['directory'], r['extra_font_input']['receipt_sha256'])
        assert extra_fonts == r['extra_font_input'], 'extra-font source identity changed'
        assert len(r['extra_font_copies']) == len(EXTRA_FONTS)
        assert {font['relative'] for font in r['extra_font_copies']} == set(EXTRA_FONTS), 'extra-font copy set changed'
        expected |= set(EXTRA_FONTS)
    else:
        assert 'extra_font_copies' not in r, 'extra-font copies lack their authenticated input'
    icu = None
    icu_shared = r.get('icu_mode', 'copy') == 'shared'
    assert r.get('icu_mode', 'copy') in ('copy', 'shared'), 'unknown ICU mode'
    if 'icu_input' in r:
        icu = verify_icu(r['icu_input']['directory'], r['icu_input']['receipt_sha256'])
        assert icu == r['icu_input'], 'ICU source identity changed'
        if icu_shared:
            assert 'glyph_input' in r and 'icu_copies' not in r, 'shared ICU requires glyph mode and explicit links only'
            protection = r['icu_shared_protection']
            _icu_guard_source()
            assert type(protection['abi']) is int and protection['abi'] >= 3, 'shared ICU confinement missing'
            assert protection == dict(_icu_protection(icu, root.parent, protection['allowed_outputs']),
                                      abi=protection['abi']), 'shared ICU source or namespace identity changed'
            assert len(r['icu_links']) == len(ICU_FILES)
            assert {item['relative'] for item in r['icu_links']} == set(ICU_FILES), 'shared ICU link set changed'
        else:
            assert 'icu_links' not in r and 'icu_shared_protection' not in r, 'ICU copy mode contains shared bindings'
            assert len(r['icu_copies']) == len(ICU_FILES)
            assert {item['relative'] for item in r['icu_copies']} == set(ICU_FILES), 'ICU copy set changed'
        expected |= set(ICU_FILES)
    else:
        assert not icu_shared and not {'icu_copies', 'icu_links', 'icu_shared_protection'} & r.keys(), 'ICU resources lack their authenticated input'
    glyph = None
    if 'glyph_input' in r:
        glyph = verify_glyph(r['glyph_input']['directory'], r['glyph_input']['receipt_sha256'])
        assert glyph == r['glyph_input'], 'CoreGlyphs input identity changed'
        assert r['glyph_bundle_link'] == _glyph_bundle_link(glyph), 'CoreGlyphs namespace binding changed'
        assert r['dyld_root'] == str(root), 'image view loader root changed'
        assert len(r['image_copies']) == 3
        assert {image['relative'] for image in r['image_copies']} == set(GLYPH_IMAGE_HASHES), 'image copy set changed'
        expected |= {GLYPH_RELATIVE, GLYPH_ALIAS} | set(GLYPH_IMAGE_HASHES)
    else:
        if 'textinputui_bundle' not in r:
            assert 'image_copies' not in r and 'dyld_root' not in r, 'font-only view unexpectedly contains image copies'
    tui_inventory = {}
    if 'textinputui_bundle' in r:
        assert not icu_shared, 'TextInputUI with shared ICU is not qualified'
        tui = r['textinputui_bundle']
        assert tui['destination'] == str(root / textinputui.FRAMEWORK), 'TextInputUI destination escaped view'
        assert tui['base']['base'] == str(base), 'TextInputUI base binding changed'
        tui_inventory = textinputui.expected_inventory(tui)
        expected |= set(tui_inventory) | set(GLYPH_IMAGE_HASHES)
        assert r['dyld_root'] == str(root), 'TextInputUI loader root changed'
        assert len(r['image_copies']) == len(GLYPH_IMAGE_HASHES)
        assert {i['relative'] for i in r['image_copies']} == set(GLYPH_IMAGE_HASHES), 'TextInputUI image copy set changed'
    directories = {str(parent) for leaf in expected for parent in Path(leaf).parents if str(parent) != '.'}
    actual = inventory(root)
    assert set(actual) == expected | directories, 'resource view inventory changed'
    assert all(actual[p] == mode for p, mode in tui_inventory.items()), 'TextInputUI view inventory changed'
    for directory in directories:
        assert actual[directory] == 0o40700, 'resource view branch type or mode changed'
    assert actual[RELATIVE] == 0o100444, 'installed font type or mode changed'
    assert sha(root / RELATIVE) == FONT_SHA
    if extra_fonts:
        copies = {font['relative']: font for font in r['extra_font_copies']}
        for font in extra_fonts['fonts']:
            relative = font['relative']
            copy = copies[relative]
            destination = root / relative
            assert copy == {'relative': relative, 'source': font['source'],
                'source_identity': font['identity'], 'destination': str(destination),
                'installed_identity': copy['installed_identity'], 'size': font['entry']['size'],
                'sha256': font['entry']['sha256']}, 'extra-font copy binding changed'
            assert actual[relative] == 0o100444, 'extra-font copy type or mode changed'
            identity = _identity(destination)
            assert identity == copy['installed_identity'], 'extra-font installed identity changed'
            assert identity['nlink'] == 1, 'extra-font copy has hardlinks'
            assert (identity['device'], identity['inode']) != (font['identity']['device'], font['identity']['inode']), 'extra-font copy aliases its source'
            assert identity['size'] == font['entry']['size'] and sha(destination) == font['entry']['sha256'], 'extra-font copy bytes changed'
            assert destination.resolve(strict=True) == Path(r['view_root_resolved']) / relative, 'extra-font copy escaped the view'
    if icu_shared:
        links = {item['relative']: item for item in r['icu_links']}
        for item in icu['files']:
            relative = item['relative']
            link = links[relative]
            destination = root / relative
            assert link == dict(_icu_data_link(item, root), installed_identity=link['installed_identity']), 'shared ICU link binding changed'
            assert stat.S_ISLNK(actual[relative]), 'shared ICU node is not a link'
            assert _identity(destination) == link['installed_identity'], 'shared ICU installed link identity changed'
            target = os.readlink(destination)
            assert target == link['target'], 'shared ICU link target changed'
            # Never resolve this Darwin guest target as a native host path.
            translated = Path(target[len(DARLING_HOST_ROOT):])
            assert str(translated) == item['source'] and translated.resolve(strict=True) == translated, 'shared ICU host escape changed its source'
    elif icu:
        copies = {item['relative']: item for item in r['icu_copies']}
        for item in icu['files']:
            relative = item['relative']
            copy = copies[relative]
            destination = root / relative
            assert copy == {'relative': relative, 'source': item['source'],
                'source_identity': item['identity'], 'destination': str(destination),
                'installed_identity': copy['installed_identity'], 'size': item['entry']['size'],
                'sha256': item['entry']['sha256']}, 'ICU copy binding changed'
            assert actual[relative] == 0o100444, 'ICU copy type or mode changed'
            identity = _identity(destination)
            assert identity == copy['installed_identity'], 'ICU installed identity changed'
            assert identity['nlink'] == 1, 'ICU copy has hardlinks'
            assert (identity['device'], identity['inode']) != (item['identity']['device'], item['identity']['inode']), 'ICU copy aliases its source'
            assert identity['size'] == item['entry']['size'] and sha(destination) == item['entry']['sha256'], 'ICU copy bytes changed'
            assert destination.resolve(strict=True) == Path(r['view_root_resolved']) / relative, 'ICU copy escaped the view'
    for link in r['symlinks']:
        p = root / link['relative']
        assert p.is_symlink() and os.readlink(p) == link['target']
        assert str(p.resolve(strict=True)) == link['resolved']
        assert Path(link['source']).is_relative_to(base)
        assert link['target'] == os.path.relpath(link['source'], p.parent)
    if glyph or tui_inventory:
        for image in r['image_copies']:
            relative = image['relative']
            destination = root / relative
            assert image == dict(_image_source(base, relative), destination=str(destination), mode=0o100444), 'image source identity changed'
            assert actual[relative] == 0o100444, 'image copy type or mode changed'
            metadata = destination.stat()
            assert metadata.st_nlink == 1, 'image copy has hardlinks'
            assert (metadata.st_dev, metadata.st_ino) != (image['source_device'], image['source_inode']), 'image copy aliases its source'
            assert metadata.st_size == image['size'] and sha(destination) == image['sha256'], 'image copy bytes changed'
            assert destination.resolve(strict=True) == Path(r['view_root_resolved']) / relative, 'image copy realpath escaped loader root'
    if glyph:
        canonical = root / GLYPH_RELATIVE
        assert canonical.is_symlink(), 'CoreGlyphs canonical link type changed'
        target = os.readlink(canonical)
        assert target == r['glyph_bundle_link']['target'], 'CoreGlyphs overlay link changed'
        # This target is an absolute Darwin path, not a Linux path. Authenticate
        # its one permitted namespace translation against the rehashed input;
        # native resolve(canonical) cannot prove guest reachability.
        translated = Path(target[len(DARLING_HOST_ROOT):])
        assert str(translated) == glyph['source'], 'CoreGlyphs host escape changed its source'
        assert translated.resolve(strict=True) == translated, 'CoreGlyphs native source identity changed'
        alias = root / GLYPH_ALIAS
        assert alias.is_symlink() and os.readlink(alias) == GLYPH_ALIAS_TARGET, 'CoreGlyphs alias changed'
        assert Path(os.path.normpath(alias.parent / GLYPH_ALIAS_TARGET)) == canonical, 'CoreGlyphs alias escaped its canonical link'
    return dict(r, resource_view_unchanged=True)
