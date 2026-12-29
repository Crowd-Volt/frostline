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
import errno
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import re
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
_spec = importlib.util.spec_from_file_location('frostline_runtime_pins_rv', Path(__file__).with_name('runtime_pins.py'))
_PINS = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_PINS)
_pinned_runtime = _PINS.pins_for   # the pins row of the record's own runtime build, else None
GLYPH_RECEIPT = 'c55b877eccf21cf315308226bd56c37a9c2a76accf4fd5b5ace23c497e67965b'
GLYPH_RELATIVE = 'System/Library/PrivateFrameworks/SFSymbols.framework/CoreGlyphs.bundle'
GLYPH_ALIAS = 'System/Library/CoreServices/CoreGlyphs.bundle'
GLYPH_ALIAS_TARGET = '../PrivateFrameworks/SFSymbols.framework//CoreGlyphs.bundle'
DARLING_HOST_ROOT = '/Volumes/SystemRoot'
# Existing owned Landlock helper: ABI >= 3 handles writes, replacement and truncate.
ICU_WRITE_GUARD_SHA = '5940a8fcdc28e8b5e67cdc4851eea06ef28dd3343681a58462a9382513e7690c'
GLYPH_IMAGE_HASHES = {
    'usr/lib/dyld_sim': '13e618780deeb4b3d93d1c9306f4a96744782a9399c1578acc9d8a211a0159bf',
    'usr/lib/system/libdyld.dylib': '4acd7af11b89c041c64e0af76ac33757f2e424be97868fb12c510bd85fb28674',
    'System/Library/PrivateFrameworks/SFSymbols.framework/SFSymbols': '27d6f05d8cd6e4ec645807d0be1a7f41cb55c2d4fe5041d821a6105689b827d2',
}
# lab 2 wave 1 (P76): CoreUI finds DesignLibrary-iOS.bundle (the named system colour .car repositories) next to its own
# image. A view symlink makes dyld map the base path, where the composed runtime has no bundle; so when the runtime
# additions carry that bundle, the view also holds a byte-identical pinned copy of the CoreUI image (as SFSymbols for
# CoreGlyphs). Without the bundle in the additions nothing changes.
COREUI_IMAGE_HASHES = {
    'System/Library/PrivateFrameworks/CoreUI.framework/CoreUI': '38df5b9b0642ded24f10bd88f96ad9939a12b0a52b2855dfaac3ff1323290513',
}
COREUI_BUNDLE = 'System/Library/PrivateFrameworks/CoreUI.framework/DesignLibrary-iOS.bundle/'
# lab 2 glass phase K (P83): the same for UIKitCore. UIKit's artwork manager opens Artwork.bundle next to the UIKitCore image
# (MEASURED, parity probe sheet scene: NSInternalInconsistencyException "The UIKit artwork manager should never be nil ...
# UIKit_Artwork.bundle inside UIKitCore.framework is missing" from -[_UIRoundedRectShadowView _loadImageIfNecessary]). The
# composed runtime has no Artwork.bundle; the base layer does. So with the base layer the view also holds a byte-identical
# pinned copy of the UIKitCore image (the same 23F77 bytes in the composed runtime and the base layer). Without the base
# layer nothing changes.
UIKITCORE_IMAGE_HASHES = {
    'System/Library/PrivateFrameworks/UIKitCore.framework/UIKitCore': 'f5177ba651c3b539f77626b97f78473a6ea173a96349959b9e697ed322c03295',
}


def image_set(relatives, base_layer=False):
    """the pinned image copies for a view whose runtime additions are `relatives` (and with the base layer or not)"""
    s = set(GLYPH_IMAGE_HASHES)
    if any(r.startswith(COREUI_BUNDLE) for r in relatives):
        s |= set(COREUI_IMAGE_HASHES)
    if base_layer:
        s |= set(UIKITCORE_IMAGE_HASHES)
    return s
RUNTIME_PREFIX = 'Contents/Resources/RuntimeRoot/'
# lab 3 v73 (L3-0380): view reuse. An ext4 symlink whose target is 60 bytes or longer gets its own 4 KiB block, journaled as
# metadata: the 68,137 such links of a view (median target 170 bytes) are ~270 MB through a 64 MB journal (the lab disks' size),
# so every creating call ended up in __jbd2_log_wait_for_space -> jbd2_log_do_checkpoint (MEASURED lab 3 v73: 436 us per link
# alone on the lab disk, 99% off-CPU there; a 40-byte target 10.5 us; link() of an existing symlink inode 9.3 us). A kit update
# changes few view entries, so view_cache sets LINK_DONOR to the previous generation's links ({'root', 'cut', 'links': relative
# -> target text}) and a link whose text is identical becomes a hard link of that donor's symlink inode (a symlink's text is
# fixed for the life of its inode). after() still reads every link back against the record, so a reused view is checked exactly
# as a fresh one. Kill switch: FROSTLINE_VIEW_REUSE=0 (view_cache does not set a donor).
LINK_DONOR = None


def _symlink(q, target):
    d = LINK_DONOR
    if d is not None:
        rel = os.fspath(q)[d['cut']:]
        if d['links'].get(rel) == target:
            try:
                os.link(d['root'] + '/' + rel, q, follow_symlinks=False)
                d['linked'] += 1
                return
            except OSError:
                d['failed'] += 1
        else:
            d['new'] += 1
    os.symlink(target, q)


# Folder links. Most links of a view are host escapes, whose text is a whole host path (72,851 of 77,818, 69,121 of
# them .lproj folders; median 155 bytes), so by the ext4 rule above a first view spent 18 s of its 51 s on them (MEASURED, 4
# processors, 64 MB journal; the same links with short texts: 0.6 s). They lead into few folders (2,390), so each such folder is
# one link of its own, FOLDERS/<number>, and an escape is '../../../.d/<number>/<name>'. Only the spelling is shorter: the record
# keeps the whole text, and after() puts it together again and checks it as before. A guest follows two links then in place of one,
# and a start pays for that at each of them (MEASURED: +0.16 s of 7.3 s with every escape short), so an escape that every start
# reads keeps its whole text: the languages a bundle falls back to, and all that is no language. A link that is no escape keeps its
# text too: the paths of images run through those, and the guest resolves a path without an absolute link in one step (D349).
FOLDERS = '.d'
ALWAYS_READ = frozenset(('en.lproj', 'Base.lproj', 'English.lproj'))
_THROUGH_FOLDER = re.compile(r'((?:\.\./)*)(' + re.escape(FOLDERS) + r'/[0-9]+)/([^/]+)', re.DOTALL)


def _through_folder(relative, text):
    """(folder link, name) when the view link `relative` with `text` leads through a folder link of its own view, else None"""
    m = _THROUGH_FOLDER.fullmatch(text)
    return (m.group(2), m.group(3)) if m and m.group(1) == '../' * relative.count('/') else None


def whole_texts(links):
    """every link of a view {relative: text} with its whole text and without the folder links: equal for two views that say the
    same, also when one of them was built before there were folder links"""
    out = {}
    for relative, text in links.items():
        if not relative.startswith(FOLDERS + '/'):
            through = _through_folder(relative, text)
            out[relative] = links[through[0]] + '/' + through[1] if through and through[0] in links else text
    return out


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
    cut = len(str(directory)) + 1   # canon4.9 P83: string paths (same keys as Path.relative_to, without its parsing cost)
    for parent, dirs, files in os.walk(directory, followlinks=False):
        for name in dirs + files:
            path = os.path.join(parent, name)
            result[path[cut:]] = os.lstat(path).st_mode
    return result


# canon4.9 P83: the launch-time view build with the full base layer resolved ~58k paths component by component
# (Path.resolve: one lstat per path component; 978k lstat calls in install + after, MEASURED offline). The view's
# 29k links share a few thousand canonical parent directories, so the parent's canonical path is memoized and only the
# last component is checked (and followed when it is a link). Same result as str(Path(p).resolve(strict=True)) for the
# absolute paths used here; the memo is cleared at the start of install() and of after().
_CANONICAL_DIRS = {}


def _resolved(path, depth=0):
    p = os.fspath(path)
    parent, name = os.path.split(p)
    if not parent or not name or name in ('.', '..') or not p.startswith('/') or depth > 40:
        return str(Path(p).resolve(strict=True))
    d = _CANONICAL_DIRS.get(parent)
    if d is None:
        d = _CANONICAL_DIRS[parent] = str(Path(parent).resolve(strict=True))
    full = d + '/' + name if d != '/' else '/' + name
    if not stat.S_ISLNK(os.lstat(full).st_mode):   # strict: a missing entry raises FileNotFoundError
        return full
    target = os.readlink(full)
    return _resolved(target if target.startswith('/') else d + '/' + target, depth + 1)


def _within(path, root):
    """PurePath(path).is_relative_to(root) for normalized absolute path strings."""
    root = root.rstrip('/') or '/'
    return path == root or path.startswith(root + '/' if root != '/' else '/')


def _font_pins(record):
    """(pins row, sha256, size) of the font for the record's own runtime build. A runtime that brings every file itself has its font in
    its descriptor (pins.font); its row says null for a receipt that no Mac captured, and the record must say the same."""
    row = _PINS.ADDITIONS.get(record.get('runtime_build')) or {}
    if row.get('font') and row['runtime_version'] == record.get('runtime_version'):
        return row, row['font']['sha256'], row['font']['size']
    return _pinned_runtime(record), FONT_SHA, FONT_SIZE


def _files_in_view(build):
    """The files that a view of this runtime holds itself, by their place: {relative: {sha256, size}} (the descriptor's pins.files_in_view).

    iOS 27's font parser takes a font of moving strokes (PingFang, all of Chinese and Japanese) only when the file's real path, links followed,
    lies under the simulator's root. As a link of the view it leads into the runtime, so the font was turned down and every such character was an
    empty box (MEASURED iOS 27.2: FontParser's IsSystemPath answers 0 for it). iOS 26.5 does not ask, and has no such file here."""
    return {f['relative']: f for f in (_PINS.ADDITIONS.get(build) or {}).get('files_in_view', ())}


def verify(directory, digest):
    directory = Path(directory).resolve(strict=True)
    receipt = directory / 'receipt.json'
    assert sha(receipt) == digest, 'font receipt differs from launch pin'
    r = json.loads(receipt.read_text())
    assert r['kind'] == 'pinned-runtime-additive-file-input'
    pins, font_sha, font_size = _font_pins(r)
    assert pins, 'runtime is not a pinned build'
    assert r['source_full_manifest_sha256'] == pins['source_full_manifest_sha256']
    assert r['source_full_receipt_sha256'] == pins['source_full_receipt_sha256']
    e = r['entry']
    assert e['path'] == 'Contents/Resources/RuntimeRoot/' + RELATIVE
    assert e['type'] == 'file' and e['mode'] == 0o100644
    assert e['sha256'] == font_sha and e['size'] == font_size
    assert {p.name for p in directory.iterdir()} == {'receipt.json', 'SFUI.ttf'}
    f = directory / 'SFUI.ttf'
    assert not f.is_symlink() and f.is_file()
    assert f.stat().st_size == font_size and sha(f) == font_sha
    return {'directory': str(directory), 'receipt_sha256': digest,
            'source': str(f), 'entry': e, 'build': r['runtime_build']}


def _metadata_identity(metadata):
    return {'device': metadata.st_dev, 'inode': metadata.st_ino,
            'mode': metadata.st_mode, 'size': metadata.st_size,
            'nlink': metadata.st_nlink}


def _identity(path):
    return _metadata_identity(Path(path).lstat())


def _file_identity(path):
    m = os.lstat(path)
    assert stat.S_ISREG(m.st_mode), 'not a file: ' + str(path)
    return {'device': m.st_dev, 'inode': m.st_ino, 'size': m.st_size, 'mtime_ns': m.st_mtime_ns}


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
    assert (pins := _pinned_runtime(r)), 'runtime is not a pinned build'
    assert r['source_full_manifest_sha256'] == pins['source_full_manifest_sha256']
    assert r['source_full_receipt_sha256'] == pins['source_full_receipt_sha256']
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
    assert (pins := _pinned_runtime(r)), 'runtime is not a pinned build'
    assert r['source_full_manifest_sha256'] == pins['source_full_manifest_sha256']
    assert r['source_full_receipt_sha256'] == pins['source_full_receipt_sha256']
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
    assert (pins := _pinned_runtime(r)), 'runtime is not a pinned build'
    assert r['source_full_manifest_sha256'] == pins['source_full_manifest_sha256']
    assert r['source_full_receipt_sha256'] == pins['source_full_receipt_sha256']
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
    expected = dict(GLYPH_IMAGE_HASHES, **COREUI_IMAGE_HASHES, **UIKITCORE_IMAGE_HASHES)[relative]   # at call time (tests patch GLYPH_IMAGE_HASHES)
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


# lab 2 wave 1b (P77): a sealed read-only base layer of the genuine 23F77 RuntimeRoot (base_layer.py) below the composed
# runtime. The view serves every layer entry the composed runtime lacks; the composed runtime, the runtime additions and
# the pinned image copies keep precedence. A directory both trees have becomes a real view directory when the layer adds
# a name to it (merge); a layer-only entry is a relative link to the layer, except that symlinks are recreated in the
# view with their manifest target (absolute targets made relative to the view root, so they resolve against the
# simulator root, not the host) and layer-only directories on the path of such a symlink are expanded. Without a base
# layer nothing in the view changes.
def _parent(rel):
    return rel.rpartition('/')[0]   # REL is a walk's own name; path objects took 12 of a plan's 14 s (MEASURED 12-23)


def _view_symlink_target(rel, target):
    """the layer symlink target as a link that stays inside the view root"""
    if target.startswith('/'):
        target = os.path.relpath(target.lstrip('/') or '.', _parent(rel) or '.')
    resolved = os.path.normpath(os.path.join(_parent(rel), target))
    assert resolved != '..' and not resolved.startswith('../') and not os.path.isabs(resolved), \
        'base layer symlink escapes the view root: ' + rel
    return target, resolved


# canon4.8 (P79): the simulator's /private/var is the device data area (the prefix), never the runtime's: a complete
# RuntimeRoot (frostline setup) carries private/var as 21 empty directories; served from the read-only layer they made
# darlingserver's prefix setup fail (c4.8-b1/d1/d2: 'cannot create directories: Permission denied .../private/var/log').
# The Mac-copied layer (lab 2 full-1) has no private/var, so this is the configuration lab 2 validated.
LAYER_EXCLUDED = ('private/var',)


def _file_sha(path):   # canon4.10 P102
    import hashlib
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for b in iter(lambda: f.read(1 << 22), b''):
            h.update(b)
    return h.hexdigest()


# lab 2 L2-LS-0019: LaunchServices' system scan roots (what the genuine lsd/MobileInstallation enumerate when they seed the
# runtime's system store: MEASURED lab 2 ls13, 158 apps, 16 CoreServices apps, 28 + 124 framework items, 172 ExtensionKit
# items). The scanner opens each directory it walks without following a final link and lists it with getattrlistbulk,
# so a directory link (the view's layer-only and composed entries) answers ENOTDIR (MEASURED ls10: "Failed to open
# .../runtime-resources/Applications/ ... 20") and a bundle link is not a bundle. With ls_bundles every directory from a
# scan root down to each .app / .appex bundle is a real view directory (a merge when the composed runtime has it, else an
# expanded layer directory); the bundles' contents stay links, as everywhere else in the view.
LS_SCAN_ROOTS = ('Applications', 'System/Library/CoreServices', 'System/Library/ExtensionKit', 'System/Library/Frameworks',
                 'System/Library/PrivateFrameworks')
LS_BUNDLE_SUFFIXES = ('.app', '.appex')
# lab 2 C19: directories whose plain files LaunchServices registers as definitions: ExtensionKit extension points (*.appexpt,
# EXExtensionPointDefinition plists). The scanner opens them as it opens bundle containers, so a directory link was skipped:
# MEASURED lab 2 turn 6, the seeded store had 0 .appexpt records while it held QuickLookUIExtension.appex, and every ExtensionKit
# query came back empty (QLPreviewController: "No extensions could be found matching ... com.apple.quicklook.UIExtensionPoint").
# With ls_bundles they are real view directories and their files hard links, like a bundle's own files.
# lab 2 C46: directories whose readers open files with O_NOFOLLOW (libsystem_featureflags): materialised as files, never links
NOFOLLOW_DIRS = ('System/Library/FeatureFlags',)
# canon4.12 r18: only these domain files (every domain readable doubled cold-launch CPU, darlingserver x5; see the verdict)
# lab 2 t117: + TCC.plist. tccd draws its privacy prompts' header icon (service icon + privacy hand badge, sent to SpringBoard as
# SBUserNotificationHeaderImagePath) only when TCC/iconImprovements is on (and SwiftUI/Solarium); as a link the domain read as
# missing, so every prompt was the plain alert and Apple-side taps missed its buttons (MEASURED Overland Motion prompt: no
# "#tccIcon" log line from tccd, debuglogs.tccd). TCC flags are read by tccd only, so the cold-launch cost stays.
# + VSA.plist: the TV provider service (videosubscriptionsd) looks its subscriptions up at its start in the way that VSA/FederatedV2
# names, and throws when the feature reads as off (MEASURED iOS 26.5: "Security task is required when FederatedV2 feature is disabled",
# at every start). Only VideoSubscriberAccount asks for that domain.
# + FamilyControls.plist: its agent ends at once with "The Family Controls feature is not enabled" (MEASURED iOS 26.5); on a Mac it runs once an app is
# there. Only FamilyControls and the frameworks beside it ask for that domain.
# + MobileTimerFlags.plist: with core_data off the alarm service never opens the name of AlarmKit, and an app that asks for its alarms stands still
# (MEASURED iOS 26.5). Only that service asks for the domain.
# This holds where the folder is opened for an added file, on the default runtime. iOS 27.2 brings its own lists and has no added file, so its folder
# is one link and all of them are read, as Apple laid them out.
NOFOLLOW_FILES = {'System/Library/FeatureFlags/Domain/TextInputUI.plist', 'System/Library/FeatureFlags/Domain/UIKit.plist',
                  'System/Library/FeatureFlags/Domain/Keyboards.plist', 'System/Library/FeatureFlags/Domain/TCC.plist',
                  'System/Library/FeatureFlags/Domain/VSA.plist', 'System/Library/FeatureFlags/Domain/FamilyControls.plist',
                  'System/Library/FeatureFlags/Domain/MobileTimerFlags.plist'}


def _nofollow_dir(rel):
    return any(rel == d or rel.startswith(d + '/') for d in NOFOLLOW_DIRS)


def _nofollow_file(rel):
    return rel in NOFOLLOW_FILES   # canon4.12 r18


LS_DEFINITION_DIRS = ('System/Library/ExtensionKit/ExtensionPoints',)
LS_VIEW_RULES = 'bundles+definition-dirs+framework-plugins/5'   # lab 2 C19: enters the LaunchServices content key (a rule change reseeds)


def _is_framework_plugins(rel):
    """lab 2 C30: a framework's PlugIns directory under a scan root. MobileInstallation walks every framework's PlugIns without
    following a final link; a directory link there answered ENOTDIR (MEASURED lab 2 fs7b: MessageUI, QuickLook, EmailCore,
    DataDetectorsCore, InAppMessages, PromotedContentProxy). On a Mac it is a real directory, so it is one in the view too; its
    entries stay links (bundles inside are expanded by the bundle rule above)."""
    return (PurePosixPath(rel).name == 'PlugIns' and _parent(rel).endswith('.framework')
            and any(rel.startswith(r + '/') for r in LS_SCAN_ROOTS))
LS_HARDLINK_SUFFIXES = LS_BUNDLE_SUFFIXES + ('.framework', '.bundle')   # a framework that carries scanned bundles is scanned itself
MODULE_DIRS_ON = os.environ.get('FROSTLINE_VIEW_MODULE_DIRS', '1') != '0'   # lab 2 C115 (framework bundle-module directories)
ASSET_DATA_ON = os.environ.get('FROSTLINE_VIEW_ASSET_DATA', '1') != '0'   # lab 2 C171 (bundled MobileAsset AssetData directories)
INROOT_LINKS_ON = os.environ.get('FROSTLINE_VIEW_INROOT_LINKS', '1') != '0'   # lab 2 C181 (composed links to merged bundles)


# Settings pane bundles (PR #2983): NSBundle resolves a linked pane bundle into the layer, outside the simulator root, so
# PreferencesExtended doubled the root ("pluginDoesNotExist") and -[NSBundle classNamed:] refused code behind a host escape:
# pane bundles and their folders are real view directories and their Mach-O files hard links, else checked copies.
PANE_ROOTS = ('System/Library/PreferenceBundles', 'System/Cryptexes/App/System/Library/PreferenceBundles',
              'System/Cryptexes/OS/System/Library/PreferenceBundles')
PANE_BUNDLES_ON = os.environ.get('FROSTLINE_VIEW_PREF_BUNDLES', '1') != '0'


def switched_off():
    """The kill switches of this file that are thrown. Each changes the plan or the view, so each is part of the name that a kept one gets (run.py,
    base_layer_cache.cached_plan): else a first start with a switch would leave its plan and its view to every later start. As a rule none."""
    said = os.environ.get
    return [name for name, on in (
        ('module_dirs', MODULE_DIRS_ON), ('asset_data', ASSET_DATA_ON), ('inroot_links', INROOT_LINKS_ON), ('pref_bundles', PANE_BUNDLES_ON),
        ('ci_plugins', said('FROSTLINE_VIEW_CI_PLUGINS') != '0'), ('small_copies', said('FROSTLINE_VIEW_COPY_ALL') != '1'),
        ('resource_dir_escape', said('FROSTLINE_VIEW_RESOURCE_DIR_ESCAPE') != '0'), ('sibling_copy', said('FROSTLINE_VIEW_SIBLING_COPY') != '0')) if not on]


def _pane_bundle(rel):   # a .bundle below a PANE_ROOTS folder with no .bundle between
    return rel.endswith('.bundle') and any(rel.startswith(t + '/') and not any(
        p.endswith('.bundle') for p in PurePosixPath(rel[len(t) + 1:]).parent.parts) for t in PANE_ROOTS)


def _pane_code(rel, source):   # a Mach-O file directly in a Settings pane bundle
    with open(source, 'rb') as f:
        return PANE_BUNDLES_ON and _pane_bundle(_parent(rel)) and f.read(4) in (b'\xcf\xfa\xed\xfe', b'\xca\xfe\xba\xbe')


def _extension_host_executable(plan, rel):
    """rel is the executable of a framework under a scan root that carries app extensions. LaunchServices registers a
    framework's PlugIns/Extensions only when that executable is a regular Mach-O at its view path (MEASURED: a host escape,
    a relative link into the layer and a non-Mach-O file each left them out, and the document browser stayed white)."""
    parent = _parent(rel)
    if plan is None or not plan.get('ls_bundles') or not parent.endswith('.framework'):
        return False
    if PurePosixPath(rel).name != PurePosixPath(parent).name[:-len('.framework')] or not any(rel.startswith(r + '/') for r in LS_SCAN_ROOTS):
        return False
    return any(c.endswith('.appex') for d in ('/PlugIns', '/Extensions') for c in plan['children'].get(parent + d, ()))


def _inroot_link(here, target, merge):
    """lab 2 C181 (t155): the composed runtime's relative symlink `here` -> `target` when it should be recreated in the view: its
    target stays inside the runtime root and names a directory the view materialises (a base-layer merge directory). The 18
    cryptex frameworks are such links in the composed runtime (System/Library/PrivateFrameworks/WebCore.framework ->
    ../../../System/Cryptexes/OS/System/Library/PrivateFrameworks/WebCore.framework, as in Apple's RuntimeRoot). A view link to
    the composed link instead resolved into the composed cryptex copy, which holds only the binary and Info.plist, so CFBundle
    found no localizations there: WebCore's AX role names ("main", "navigation", "article", "web dialog") read "localized string
    not found" in the XCUITest tree (MEASURED lab 2 t155: strace of the app and its WebContent, English.lproj/Base.lproj ENOENT
    under derived/.../Cryptexes/OS/.../WebCore.framework; 36 steps of the 4.37.8 board). The view's own cryptex bundle carries
    the base layer's .lproj, so the in-view link reaches them. Returns the link text or None."""
    if not target or target.startswith('/'):
        return None
    resolved = os.path.normpath(os.path.join(here or '.', target))
    if resolved in ('.', '..') or resolved.startswith('../') or os.path.isabs(resolved):
        return None
    return target if resolved in merge else None


def _macho_identity(path):
    """lab 2 C14 (L2-SS-0006 in P116): (size, LC_UUID) of a thin 64-bit Mach-O regular file, else None; load commands only"""
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as f:
            st = os.fstat(f.fileno())
            if not stat.S_ISREG(st.st_mode):
                return None
            head = f.read(32)
            if len(head) < 32 or head[:4] != b'\xcf\xfa\xed\xfe':
                return None
            ncmds, sizeofcmds = int.from_bytes(head[16:20], 'little'), int.from_bytes(head[20:24], 'little')
            cmds = f.read(min(sizeofcmds, 1 << 20))
    except OSError:
        return None
    off = 0
    for _ in range(ncmds):
        if off + 8 > len(cmds):
            return None
        cmd, size = int.from_bytes(cmds[off:off + 4], 'little'), int.from_bytes(cmds[off + 4:off + 8], 'little')
        if cmd == 0x1b and size >= 24:
            return (st.st_size, cmds[off + 8:off + 24].hex())
        if size < 8:
            return None
        off += size
    return None


def _process_executable(path):
    """A thin arm64 MH_EXECUTE, a program: the dyld cache holds none (it knows its images by inode, so those are never copied)"""
    try:
        with open(path, 'rb') as f:
            head = f.read(16)
    except OSError:
        return False
    return head[:4] == b'\xcf\xfa\xed\xfe' and head[12:] == b'\x02\x00\x00\x00'


# Programs that Frostline starts itself, by their path in the view. Behind a link out of the view such a process has no main bundle, and
# trustd ends at the first question: no certificate is judged. The default runtime's added files bring both, one with its own files neither.
DAEMON_PROGRAMS = ('usr/libexec/trustd', 'usr/libexec/securityd')


VIEW_COPY_MAX = 1 << 16   # canon4.26 P193
VIEW_COPY_ALWAYS = ('.plist', '.strings', '.stringsdict', '.loctable', '.json', '.car')


def _copy_layer_file(rel, size):
    """canon4.26 P193: whether a layer file that cannot be hard linked (EXDEV) becomes a checked copy in the view
    (FROSTLINE_VIEW_COPY_ALL=1: every such file, as P102 shipped)"""
    if os.environ.get('FROSTLINE_VIEW_COPY_ALL') == '1':
        return True
    return size <= VIEW_COPY_MAX or (rel.endswith(VIEW_COPY_ALWAYS) and size <= 64 << 20)


def _layer_plan(base, layer, branches=(), ls_bundles=False, modes=None):
    """MODES: {name below BASE: mode}, '' for BASE itself, of a caller that has just read them (base_layer_cache.cached_plan)"""
    entries = {k: v for k, v in layer['entries'].items()
               if not any(k == x or k.startswith(x + '/') for x in LAYER_EXCLUDED)}
    children = {}
    for rel in entries:
        parent, _, name = rel.rpartition('/')
        children.setdefault(parent, set()).add(name)
    base_modes = modes or {'': base.lstat().st_mode}
    cut, stack = len(os.path.join(base, '')), [] if modes else [str(base)]   # names cut from one string: a runtime that is its own layer has 820,000 entries
    while stack:
        try:
            it = os.scandir(stack.pop())
        except OSError:   # a folder that cannot be read is left out, as os.walk does
            continue
        with it:
            for e in it:
                base_modes[e.path[cut:]] = e.stat(follow_symlinks=False).st_mode
                if e.is_dir(follow_symlinks=False):
                    stack.append(e.path)
    merge, shadowed = set(), []
    for rel in sorted(entries):
        if rel in base_modes:
            continue
        parent = _parent(rel)
        if parent not in base_modes:
            continue    # below a layer-only node: installed with it
        if not stat.S_ISDIR(base_modes[parent]):
            shadowed.append(rel)    # the composed runtime has a non-directory there; it keeps precedence
            continue
        node = parent
        while node:
            merge.add(node)
            node = _parent(node)
    expand = set()
    for rel, (kind, target) in entries.items():
        if kind != 'l':
            continue
        _, resolved = _view_symlink_target(rel, target)
        if target.startswith('/'):
            common = ''
        else:
            a, b = PurePosixPath(_parent(rel)).parts, PurePosixPath(resolved).parts
            k = 0
            while k < len(a) and k < len(b) and a[k] == b[k]:
                k += 1
            common = '/'.join(a[:k])
        node = _parent(rel)
        while node and node != common:
            expand.add(node)
            node = _parent(node)
    for x in LAYER_EXCLUDED:   # canon4.8 P79: a linked ancestor would expose the excluded subtree; expand it instead
        if x in layer['entries']:
            node = _parent(x)
            while node:
                expand.add(node)
                node = _parent(node)
    # lab 2 glass phase K (P83b): a layer-only resource bundle directly inside a framework the composed runtime has (a merge
    # directory) is a real view directory of links, not a directory link: NSBundle lstat()s the bundle path, reads the link
    # and gives up (MEASURED: UIKitCore.framework/Artwork.bundle, artwork manager nil -> sheet presentation abort).
    # Its regular files are hard links to the layer's bytes (the same file system), not relative links that climb out of the
    # view: CoreFoundation reads such a link (Artwork.bundle/Info.plist, MEASURED: readlinkat, then the abort) and gives up.
    hardlink_dirs = set()
    for rel, (kind, target) in entries.items():
        parent = _parent(rel)
        # lab 2 C101: and a compiled Core Data model (.momd) the same way: Core Data getattrlist()s the model path without following
        # it and refused the link ("file is zero bytes", no model), so assetsd threw 'Cannot create an NSPersistentStoreCoordinator
        # with a nil model' at every start (MEASURED lab 2 t45: PhotoLibraryServices.framework/photos.momd, a layer-only directory)
        if kind == 'd' and rel.endswith(('.bundle', '.momd')) and parent.endswith('.framework') and parent in merge:
            expand.add(rel)
            hardlink_dirs.add(rel)
        # lab 2 C115: a framework's bundle-module directory (a layer-only directory directly inside a framework, holding loadable
        # .bundle modules) is a real view directory, and so is each module bundle (its regular files hard links, as above).
        # FileProvider lists FileProvider.framework/OverrideBundles with NSFileManager, which opens it without following a final
        # link: the view's directory link answered ENOTDIR (MEASURED lab 2 t52 p6), so no framework override loaded, the bookmark
        # extension of every picked file failed with "No valid file provider found from URL" and the document picker never
        # returned a pick. On a Mac these are real directories. FROSTLINE_VIEW_MODULE_DIRS=0 = off (enters the view key).
        if (kind == 'd' and parent.endswith('.framework') and parent in merge and MODULE_DIRS_ON
                and any(c.endswith('.bundle') for c in children.get(rel, ()))):
            expand.add(rel)
            for c in children[rel]:
                if c.endswith('.bundle') and entries.get(rel + '/' + c, ('',))[0] == 'd':
                    expand.add(rel + '/' + c)
                    hardlink_dirs.add(rel + '/' + c)
    # lab 3 v59 L3-0329: CoreImage loads its plug-in filters (CIBarcode.cifilter: the QR, Aztec, Code 128 and PDF417 generators;
    # CIInpainting, CIVisionFilters, PortraitFilters) by enumerating <Foundation's bundle path>/../../CoreImage and loading each
    # .cifilter bundle. A layer-only System/Library/CoreImage was a directory link: the enumeration returned no entries and every
    # plug-in filter was nil (MEASURED v59: [CIFilter QRCodeGenerator] nil in the device; CompatProbe's coreimage.cpu-filters
    # crashed in swift_getObjectType(nil) once its context rendered). The directory is a real view directory and each bundle is
    # one too, with hard-linked files, as P83b's framework resource bundles. FROSTLINE_VIEW_CI_PLUGINS=0 = off.
    if os.environ.get('FROSTLINE_VIEW_CI_PLUGINS') != '0':
        for rel, (kind, target) in entries.items():
            if kind == 'd' and (rel == 'System/Library/CoreImage' or
                                (_parent(rel) == 'System/Library/CoreImage' and rel.endswith('.cifilter'))):
                expand.add(rel)
                if rel != 'System/Library/CoreImage':
                    hardlink_dirs.add(rel)
    for rel in (r for r, (kind, _) in entries.items() if PANE_BUNDLES_ON and kind == 'd' and _pane_bundle(r)):   # PANE_ROOTS
        hardlink_dirs.add(rel)
        expand.update(str(p) for p in PurePosixPath(rel).parents if str(p) != '.')
        expand.add(rel)
    ls_dirs = set()
    if ls_bundles:   # lab 2 L2-LS-0019
        for rel, (kind, target) in entries.items():
            # also the bundles lsd registers by path at boot (CoreServices' own .bundle children: MobileCoreTypes.bundle holds
            # the system UTType declarations; MEASURED lsa12: a link there is "Error -43 registering path")
            if kind == 'd' and (rel.endswith(LS_BUNDLE_SUFFIXES) and any(rel.startswith(r + '/') for r in LS_SCAN_ROOTS)
                                or rel.endswith('.bundle') and _parent(rel) == 'System/Library/CoreServices'
                                or _is_framework_plugins(rel) and children.get(rel)):   # lab 2 C30 (an empty one stays a link)
                node = rel
                while node and node not in ls_dirs:
                    ls_dirs.add(node)
                    node = _parent(node)
        for rel in LS_DEFINITION_DIRS:   # lab 2 C19
            if entries.get(rel, ('',))[0] == 'd' or (rel in base_modes and stat.S_ISDIR(base_modes[rel])):
                node = rel
                while node and node not in ls_dirs:
                    ls_dirs.add(node)
                    node = _parent(node)
        for rel in sorted(ls_dirs):
            if rel in base_modes:
                if stat.S_ISDIR(base_modes[rel]):
                    node = rel
                    while node:
                        merge.add(node)
                        node = _parent(node)
            else:
                expand.add(rel)
        # MobileInstallation lstat()s a bundle's Info.plist and refuses a link ("Expected Info.plist file ... found mode
        # 0120777", MEASURED lab 2 lsa2: 0 apps scanned), so a bundle's own regular files are hard links, as P83b's
        # framework resource bundles: layer-only bundles from the layer, composed bundles from the composed runtime (P116 record).
        hardlink_dirs |= {d for d in ls_dirs if (d.endswith(LS_HARDLINK_SUFFIXES) or d in LS_DEFINITION_DIRS) and d not in base_modes}
    for rel in DAEMON_PROGRAMS:
        if entries.get(rel, ('',))[0] == 'f' and rel in base_modes:
            merge.update(str(up) for up in PurePosixPath(rel).parents if str(up) != '.')
    ls_composed = {d for d in ls_dirs if d.endswith(LS_HARDLINK_SUFFIXES) and d in base_modes and stat.S_ISDIR(base_modes[d])}
    if ls_bundles:
        # the scanner also opens every other framework the view materialises (a merge directory) and lstat()s its Info.plist
        # (MEASURED lsa4: 62 merge frameworks, e.g. PDFKit, refused); on a Mac every framework is a real bundle
        for d in merge:
            if d.endswith('.framework') and any(_parent(d) == r for r in LS_SCAN_ROOTS):
                ls_composed.add(d)
                hardlink_dirs.add(d)
    return {'entries': entries, 'ls_composed_bundles': ls_composed, 'ls_bundles': bool(ls_bundles), 'children': children, 'merge': merge, 'expand': expand, 'shadowed': shadowed,
            'ls_bundle_dirs': len(ls_dirs),
            'excluded': len(layer['entries']) - len(entries),
            'hardlink_dirs': hardlink_dirs, 'root': Path(layer['root'])}


_RESOURCE_ONLY = {}


def _resource_only_dir(source):
    """lab 3 v120 (L3-0430): a directory linked into a materialised bundle that holds no Mach-O image (VectorKit.framework/
    metal_libraries: AlloyCommonLibrary.metallib) is a resource directory like an .lproj: the exact Darling host escape. Its
    relative link climbs out of the vchroot and is clamped when the guest reaches the bundle through /runtime-resources, as
    every process does when the dyld shared cache is off (dyld names images by their guest path): NSBundle found no
    metal_libraries, VectorKit built its CommonLibrary from 0 bytes and every MapKit map was blank (MEASURED lab 3 v120:
    OpenGpxTracker, Toga MapView). Code directories (a Mach-O anywhere inside, as vImage.framework/Libraries) keep their
    relative links (canon4.19 P225). Up to 2,000 entries are checked; more is treated as code. FROSTLINE_VIEW_RESOURCE_DIR_ESCAPE=0
    = .lproj only, as before."""
    if os.environ.get('FROSTLINE_VIEW_RESOURCE_DIR_ESCAPE', '1') == '0':
        return False
    key = os.fspath(source)
    if key not in _RESOURCE_ONLY:
        ok, n = True, 0
        for top, dirs, files in os.walk(key):
            for f in files:
                n += 1
                if n > 2000:
                    ok = False
                    break
                try:
                    with open(os.path.join(top, f), 'rb') as h:
                        if h.read(4) in (b'\xcf\xfa\xed\xfe', b'\xce\xfa\xed\xfe', b'\xca\xfe\xba\xbe', b'\xbe\xba\xfe\xca'):
                            ok = False
                            break
                except OSError:
                    pass
            if not ok:
                break
        _RESOURCE_ONLY[key] = ok
    return _RESOURCE_ONLY[key]


def _link_target(source, parent, memo):
    source = os.fspath(source)
    parent = os.fspath(parent)
    directory, name = os.path.split(source)
    key = (directory, parent)
    if key not in memo:
        memo[key] = os.path.relpath(directory, parent)
    relative = memo[key]
    return name if relative == '.' else relative + '/' + name


def _ancestor_directories(leaves):
    result = set()
    for leaf in leaves:
        parent = os.path.dirname(leaf)
        while parent and parent not in result:
            result.add(parent)
            parent = os.path.dirname(parent)
    return result


def install(directory, digest, prefix, runtime_root, *, glyph_directory=None, glyph_digest=None,
            extra_font_directory=None, extra_font_digest=None, icu_directory=None, icu_digest=None,
            icu_shared=False, icu_shared_outputs=None, textinputui_directory=None, textinputui_digest=None,
            runtime_additions=None, base_layer=None, keep_composed_images=(), ls_bundles=False):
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
    _CANONICAL_DIRS.clear()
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
    image_names = image_set([res['relative'] for res in (runtime_additions or {}).get('resources', [])], base_layer is not None)
    images = {relative: _image_source(base, relative) for relative in sorted(image_names)} if glyph or tui else {}
    root = Path(prefix) / 'runtime-resources'
    root.mkdir(mode=0o700)
    links = []
    dangling_links = []   # lab 3 v192: relative runtime links whose target the runtime itself does not have
    additions = [(Path(RELATIVE).parts, 'font')]
    additions += [(Path(relative).parts, 'extra_font') for relative in extra_sources]
    additions += [(Path(relative).parts, 'icu') for relative in icu_sources]
    own_files, own_copies = _files_in_view(r['build']), []
    additions += [(Path(relative).parts, 'own_file') for relative in own_files]
    if glyph:
        additions += [(Path(GLYPH_RELATIVE).parts, 'glyph'), (Path(GLYPH_ALIAS).parts, 'alias')]
    if images:
        additions += [(Path(relative).parts, 'image') for relative in sorted(image_names)]
    if tui:
        additions += [(Path(textinputui.FRAMEWORK).parts, 'textinputui')]
    addition_sources = {item['relative']: item for item in (runtime_additions or {}).get('resources', [])}
    addition_copies = []
    taken = {tuple(parts) for parts, _ in additions}
    for relative in addition_sources:
        assert tuple(Path(relative).parts) not in taken, 'runtime addition collides with a view entry'
    additions += [(Path(relative).parts, 'addition') for relative in sorted(addition_sources)]

    branches = {'/'.join(parts[:i]) for parts, _ in additions for i in range(len(parts))}
    plan = _layer_plan(base, base_layer, branches, ls_bundles) if base_layer is not None else None
    layer_links, layer_symlinks, layer_dirs, layer_hardlinks = [], [], [], []
    relative_parents = {}
    folder_links = {}   # the text of a folder link -> its place in the view

    def escape_link(q, target):
        relative = str(q)[root_cut:]
        folder, name = os.path.split(target)
        if not name.endswith('.lproj') or name in ALWAYS_READ:
            return _symlink(q, target)
        if folder not in folder_links:
            if not folder_links:
                (root / FOLDERS).mkdir(mode=0o700)
            folder_links[folder] = '%s/%d' % (FOLDERS, len(folder_links))
            _symlink(root / folder_links[folder], folder)
        _symlink(q, '../' * relative.count('/') + folder_links[folder] + '/' + name)

    def layer_node(rel, q):
        kind, target = plan['entries'][rel]
        source = plan['root'] / rel
        if kind == 'l':
            view_target, _ = _view_symlink_target(rel, target)
            _symlink(q, view_target)   # lab 3 v73 (L3-0380)
            layer_symlinks.append({'relative': rel, 'target': view_target, 'layer_target': target})
        elif kind == 'd' and rel in plan['expand']:
            q.mkdir(mode=0o700)
            layer_dirs.append(rel)
            for name in sorted(plan['children'].get(rel, ())):
                layer_node(rel + '/' + name, q / name)
        elif kind != 'd' and (_parent(rel) in plan['hardlink_dirs'] or _nofollow_file(rel)) and stat.S_ISREG(source.lstat().st_mode):   # lab 2 C46
            m = source.lstat()
            try:
                os.link(source, q, follow_symlinks=False)
                layer_hardlinks.append({'relative': rel, 'source': str(source), 'device': m.st_dev, 'inode': m.st_ino, 'size': m.st_size})
            except OSError as error:   # canon4.10 P102: the layer on another mount (EXDEV): a checked copy instead of a link
                # tenancy P2: a layer file of root's (the shared store) cannot be linked by an account either: fs.protected_hardlinks
                # answers EPERM, and the shared-store views the installer prebuilt are used instead; a key it did not build copies.
                if error.errno not in (errno.EXDEV, errno.EPERM):
                    raise
                # A program runs from its view path, its process's bundle: behind an escape link it ran from the layer, which
                # LaunchServices has no bundle for (SafariViewService got no Safari container and crashed; no app extensions).
                if not (_copy_layer_file(rel, m.st_size) or _process_executable(source) or _extension_host_executable(plan, rel)
                        or _pane_code(rel, source)):
                    # canon4.26 P193: the layer as a read-only image would make every bundle file a copy (MEASURED: 7,296 files,
                    # 2.43 GB per view, more than a 14 GB CI disk has left). Only the files a scanner lstat()s or CoreFoundation
                    # reads as bundle metadata (plists, strings, anything <= 64 KiB: 5,338 files, 37 MB) and asset catalogs are
                    # copies; the rest of the large payload (Mach-O, images, model weights, metallibs) is the exact Darling host
                    # escape of the layer file, whose real path is the complete layer bundle (as C14's sibling links). Asset
                    # catalogs stay copies (+0.57 GB): behind escape links Settings drew every row icon as a missing-symbol glyph
                    # where the ext4 layer draws its placeholder (MEASURED canon4.26 fresh426s1, one A/B run each).
                    link = DARLING_HOST_ROOT + _resolved(source)
                    escape_link(q, link)
                    layer_links.append({'relative': rel, 'target': link, 'source': str(source), 'resolved': _resolved(source),
                                        'escape': True, 'image_payload': True})
                    return
                shutil.copyfile(source, q)
                os.chmod(q, stat.S_IMODE(m.st_mode))
                layer_hardlinks.append({'relative': rel, 'source': str(source), 'size': m.st_size, 'copied': True,
                                        'sha256': _file_sha(q), 'source_inode': m.st_ino})
        else:
            link, escape = sibling_link(q, source, _link_target(source, q.parent, relative_parents))   # lab 2 C14
            if not escape and q.parent in resource_sibling_dirs:   # canon4.13 P192
                link, escape = DARLING_HOST_ROOT + _resolved(source), True
            link, escape = bundle_dir_link(q, source, kind == 'd', link, escape)   # lab 2 C62
            (escape_link if escape else _symlink)(q, link)   # lab 3 v73 (L3-0380)
            layer_links.append({'relative': rel, 'target': link, 'source': str(source),
                                'resolved': _resolved(source), **({'escape': True} if escape else {})})

    root_cut = len(str(root)) + 1
    # canon4.11 P116 (audit rank 2): one rule instead of per-framework image copies or rebase allowlists. A framework
    # directory the view materialises (a layer merge or a runtime addition inside it) is the bundle its code must see:
    # CFBundle/NSBundle locate a framework's resources from its image path, and a symlinked executable realpaths into the
    # composed runtime, whose bundle lacks the layer's resources (MEASURED: UIKitCore Artwork.bundle, P83; CoreUI
    # DesignLibrary, P76; ManagedConfiguration defaultRestrictions.plist, lab 3 0190 strace ENOENT). So the executable is a
    # hard link of the composed file: the same inode and bytes (dyld matches an already-loaded image by file identity),
    # with its path in the view. Different mount or no link permission: a symlink, recorded as degraded.
    # An installed runtime composes its images as links into the layer (frostline_derive.py): they are not regular files here,
    # none of the hard links below applies to them, and their view link ends in the layer's complete bundle. What follows is
    # for the images derive keeps as real files (its LINK_KEEP, usr/lib). Never a copy of an image in framework_executable:
    # the dyld cache validates its images by inode and mtime.
    bundle_links, bundle_degraded = [], []
    ls_copies = []   # lab 2 L2-LS-0019
    inroot_links = []   # lab 2 C181
    layer_exec_dirs = {}   # lab 2 C14: view framework directory -> its layer executable (decided when the directory is made)

    def layer_executable(destination, source):
        """lab 2 C14: the base layer file this framework directory's executable is linked from, when the composed image cannot be
        linked (another file system) and the layer holds the same build (size and LC_UUID); None otherwise"""
        if plan is None or not destination.name.endswith('.framework'):
            return None
        stem = destination.name[:-len('.framework')]
        p = source / stem
        rel = str(destination / stem)[root_cut:]
        if stem in keep_composed_images or plan['entries'].get(rel, ('',))[0] != 'f':
            return None
        try:
            m = p.lstat()
        except OSError:
            return None
        if not stat.S_ISREG(m.st_mode) or m.st_dev == root.stat().st_dev:
            return None   # same file system: P116's own link of the composed file
        ident = _macho_identity(p)
        layer_file = plan['root'] / rel
        if ident is None or _macho_identity(layer_file) != ident or layer_file.lstat().st_dev != root.stat().st_dev:
            return None
        # a bundle that carries other images (dylibs, nested bundles) keeps its links: dyld loads those by install name
        # through the view, and an escape link would give them a second path identity (MEASURED lab 2 ice2: with
        # FontServices.framework's libFontParser/libGSFont and CorePrivate fonts behind escape links, Ice Cubes drew CJK as
        # missing glyphs)
        for d in (source, plan['root'] / str(destination)[root_cut:]):
            try:
                names = [e for e in os.scandir(d)]
            except OSError:
                continue
            for e in names:
                if e.name == stem:
                    continue
                if e.name.endswith(('.dylib', '.framework', '.bundle', '.appex', '.app', '.xpc')):
                    return None
                try:
                    if e.is_file(follow_symlinks=True):
                        with open(e.path, 'rb') as f:
                            if f.read(4) in (b'\xcf\xfa\xed\xfe', b'\xca\xfe\xba\xbe'):
                                return None
                except OSError:
                    pass
        return (layer_file, ident)

    def sibling_link(q, source, default):
        """lab 2 C14: in a directory whose image is a layer link, dyld reports the bundle at its guest view path, where the
        view's relative links climb out of the vchroot and are clamped (MEASURED turn 2 sd5), so each sibling is the exact
        Darling host escape of its resolved source instead"""
        if q.parent in layer_exec_dirs:
            return DARLING_HOST_ROOT + _resolved(source), True
        return default, False

    def bundle_dir_link(q, source, is_dir, default, escape):
        """lab 2 C62: a directory linked into a materialised bundle (.framework/.bundle/.app/.appex), e.g. an .lproj, is the exact
        Darling host escape of its resolved source. The relative link climbs out of the process vchroot and is clamped: in the
        guest, UIKitCore.framework/en.lproj resolved to /frostline-state/... and did not exist (MEASURED lab 2 t22ksN3: realpath
        /frostline-state, stat -1), so NSBundle found no UITableViewLocalizedSectionIndex.plist and +[UILocalizedIndexedCollation
        currentCollation] threw "Missing locale identifier in collation dictionary" (lab 4 TRIAGE #16, Swiftfin). Files keep their
        links (a second path identity for an image or a font matters; for a resource directory it does not)."""
        if escape or not q.parent.name.endswith(('.framework', '.bundle', '.app', '.appex')):
            return default, escape
        # canon4.19 P225: localized resource directories (.lproj) only. Every directory as a host escape (C62 as shipped) also turned
        # code directories such as vImage.framework/Libraries into /Volumes/SystemRoot links: with the dyld shared cache admitted,
        # libCGInterfaces.dylib no longer loaded there and UISwitch's gradient got a nil colour (MEASURED canon4.19 fresh VMs r1:
        # Bluesky aborted in CGGradientCreateWithColorsAndOptions before React Native started; home at 65-70 s instead of ~8 s)
        # lab 2 C171: and a bundled MobileAsset's AssetData directory (see the canon source)
        if is_dir and not q.name.endswith('.lproj') and not (ASSET_DATA_ON and q.name == 'AssetData' and q.parent.name.endswith('.bundle')) \
                and not _resource_only_dir(source):   # lab 3 v120 (L3-0430)
            return default, escape
        # lab 2 C71: in a cryptex bundle (System/Cryptexes/...) the bundle's own resource files (Info.plist, localization tables,
        # asset catalogs) are host escapes as well. A guest that reaches the bundle through the bare /runtime-resources path
        # (a view-service job loads its cryptex frameworks from the view, launcher.c C71) otherwise reads a clamped relative
        # link: the cryptex frameworks' Info.plist (-> derived runtime) did not resolve, so CFBundle had no identifier and
        # +[NSBundle bundleWithIdentifier:] returned nil for SafariServices (MEASURED t26 st3). Images and fonts keep their links.
        # Only cryptex bundles: everywhere else a resolvable Info.plist changes behaviour (MEASURED t26: OpenGLES then finds
        # GLEngine.bundle and faults in it, where EAGLContext(api:) was nil before). (canon4.20: merged with P225's .lproj rule)
        if not is_dir and ('/System/Cryptexes/' not in str(q) or
                           not q.name.endswith(('.plist', '.loctable', '.strings', '.stringsdict', '.car', '.json', '.html'))):
            return default, escape
        return DARLING_HOST_ROOT + _resolved(source), True

    def framework_executable(destination, p):
        if not destination.name.endswith('.framework') or p.name != destination.name[:-len('.framework')]:
            return False
        if destination in layer_exec_dirs:   # lab 2 C14
            layer_file, ident = layer_exec_dirs[destination]
            q = destination / p.name
            os.link(layer_file, q, follow_symlinks=False)
            lm = layer_file.lstat()
            bundle_links.append({'relative': str(q)[root_cut:], 'source': str(layer_file), 'composed': str(p), 'layer': True,
                                 'uuid': ident[1], 'device': lm.st_dev, 'inode': lm.st_ino, 'size': lm.st_size})
            return True
        m = p.lstat()
        if stat.S_ISLNK(m.st_mode):
            return extension_host_image(destination, p)
        if not stat.S_ISREG(m.st_mode):
            return False
        q = destination / p.name
        try:
            os.link(p, q, follow_symlinks=False)
        except OSError as error:
            if error.errno not in (errno.EXDEV, errno.EPERM, errno.EACCES):
                raise
            # lab 2 C14 (turn 2 L2-SS-0006 folded into this rule): the composed runtime on another file system (the lab layout:
            # tmpfs) cannot be linked, and the old symlink realpaths back into the composed bundle, which has no layer resources
            # (MEASURED lab 2 cvb4: sharingd aborts in PeopleSuggester +[_PSConfig _loadPlistNamed:abortOnFailure:], so the
            # system share sheet never answers). The base layer, on the view's file system, holds the same Apple build of the
            # image when its size and LC_UUID match: that file is linked instead. Images the provider itself maps by their
            # composed path (keep_composed_images, DisplayHost's pinned frameworks) keep the symlink: two identities of one
            # image in one process broke CA startup (MEASURED turn 2 sd4).
            rel = str(q)[root_cut:]
            layer_file = plan['root'] / rel if plan is not None else None
            if (error.errno == errno.EXDEV and layer_file is not None and p.name not in keep_composed_images
                    and plan['entries'].get(rel, ('',))[0] == 'f'):
                ident = _macho_identity(p)
                if ident is not None and _macho_identity(layer_file) == ident:
                    try:
                        os.link(layer_file, q, follow_symlinks=False)
                    except OSError as error2:
                        if error2.errno not in (errno.EXDEV, errno.EPERM, errno.EACCES):
                            raise
                    else:
                        lm = layer_file.lstat()
                        bundle_links.append({'relative': rel, 'source': str(layer_file), 'composed': str(p), 'layer': True,
                                             'uuid': ident[1], 'device': lm.st_dev, 'inode': lm.st_ino, 'size': lm.st_size})
                        return True
            bundle_degraded.append({'relative': rel, 'errno': error.errno})
            return False
        bundle_links.append({'relative': str(q)[root_cut:], 'source': str(p), 'device': m.st_dev, 'inode': m.st_ino, 'size': m.st_size})
        return True

    def extension_host_image(destination, p):
        """Such an executable composed as a link into the layer: the layer file's hard link, else a checked copy with its times."""
        q = destination / p.name
        rel = str(q)[root_cut:]
        if (p.name in keep_composed_images or not _extension_host_executable(plan, rel)
                or plan['entries'].get(rel, ('',))[0] != 'f'):
            return False
        layer_file = plan['root'] / rel
        ident = _macho_identity(layer_file)
        if ident is None or not os.path.samefile(p, layer_file):
            return False
        lm = layer_file.lstat()
        entry = {'relative': rel, 'source': str(layer_file), 'composed': str(p), 'layer': True, 'uuid': ident[1], 'size': lm.st_size}
        try:
            os.link(layer_file, q, follow_symlinks=False)
        except OSError as error:
            if error.errno not in (errno.EXDEV, errno.EPERM, errno.EACCES):
                raise
            shutil.copyfile(layer_file, q)
            os.chmod(q, stat.S_IMODE(lm.st_mode) & 0o555)
            os.utime(q, ns=(lm.st_atime_ns, lm.st_mtime_ns))
            bundle_links.append(dict(entry, copied=True, sha256=_file_sha(q), source_inode=lm.st_ino))
            return True
        bundle_links.append(dict(entry, device=lm.st_dev, inode=lm.st_ino))
        return True

    def program_copy(rel, p, q):
        """The program P of a runtime that has all its files itself, as a checked file of the view, recorded as the layer's."""
        source = plan['root'] / rel
        shutil.copyfile(p, q)
        os.chmod(q, 0o555)
        size, uuid = _macho_identity(q)
        bundle_links.append({'relative': rel, 'source': str(source), 'layer': True, 'copied': True, 'sha256': _file_sha(q),
                             'source_inode': source.lstat().st_ino, 'uuid': uuid, 'size': size})
        return True

    def ls_bundle_file(destination, p):
        here = str(destination)[root_cut:] if destination != root else ''
        # also every framework the view materialises for any reason (merge, runtime additions inside it) under a scan root
        if here not in plan['ls_composed_bundles'] and not (plan.get('ls_bundles') and here.endswith('.framework')
                                                            and _parent(here) in LS_SCAN_ROOTS):
            return False
        m = p.lstat()
        if not stat.S_ISREG(m.st_mode):
            return False
        q = destination / p.name
        try:
            os.link(p, q, follow_symlinks=False)
        except OSError as error:
            if error.errno not in (errno.EXDEV, errno.EPERM, errno.EACCES):
                raise
            if p.name == 'Info.plist' and m.st_size <= (1 << 20):
                # the composed runtime on another file system (the lab's tmpfs runtime): the one file the scanner lstat()s
                # becomes a checked read-only copy (as P102 for the layer); images stay links, never a second identity
                shutil.copyfile(p, q)
                os.chmod(q, 0o444)
                ls_copies.append({'relative': str(q)[root_cut:], 'source': str(p), 'size': m.st_size, 'sha256': _file_sha(q)})
                return True
            # A complete runtime is the composition and its own layer (iOS 27.2), so layer_node, which copies a bundle's program for the default
            # runtime, never sees it. As a link the program was none of the bundle's: LaunchServices' scanner of iOS 27 opens it with O_NOFOLLOW
            # and wants its real path inside the bundle (MEASURED 24B8117: "has missing or invalid CFBundleExecutable" for 540 bundles, a
            # database without one of iOS's apps and extensions: no photo picker, no Health sheet, no small pictures of files).
            if _process_executable(p) and _macho_identity(p) and os.path.samefile(base, plan['root']):
                return program_copy(str(q)[root_cut:], p, q)
            bundle_degraded.append({'relative': str(q)[root_cut:], 'errno': error.errno})
            return False
        bundle_links.append({'relative': str(q)[root_cut:], 'source': str(p), 'device': m.st_dev, 'inode': m.st_ino, 'size': m.st_size})
        return True

    nofollow_copies = []   # lab 2 C46

    def nofollow_file(destination, p):
        """lab 2 C46: libsystem_featureflags opens every flag plist with O_NOFOLLOW (MEASURED: open flags 0x1000104), so a
        view symlink reads as a missing file and every flag in it falls back to off. In a FeatureFlags directory the view
        materialises (any runtime addition inside it), each regular file is the composed file itself: a hard link, or a
        checked read-only copy when the composed runtime is on another file system (plists, at most 1 MiB)."""
        here = str(destination)[root_cut:] if destination != root else ''
        if not _nofollow_dir(here) or not _nofollow_file((here + '/' if here else '') + p.name):   # canon4.12 r18: allowlist
            return False
        m = p.lstat()
        if not stat.S_ISREG(m.st_mode):
            return False
        q = destination / p.name
        try:
            os.link(p, q, follow_symlinks=False)
            nofollow_copies.append({'relative': str(q)[root_cut:], 'source': str(p), 'device': m.st_dev, 'inode': m.st_ino, 'size': m.st_size})
        except OSError as error:
            if error.errno not in (errno.EXDEV, errno.EPERM, errno.EACCES) or m.st_size > (1 << 20):
                raise
            shutil.copyfile(p, q)
            os.chmod(q, 0o444)
            nofollow_copies.append({'relative': str(q)[root_cut:], 'source': str(p), 'size': m.st_size, 'copied': True, 'sha256': _file_sha(q)})
        return True

    def daemon_program(destination, p):
        rel = str(destination / p.name)[root_cut:]
        if rel not in DAEMON_PROGRAMS or plan is None or plan['entries'].get(rel, ('',))[0] != 'f' or p.is_symlink() or not _process_executable(p):
            return False
        return program_copy(rel, p, destination / p.name)

    resource_sibling_dirs = set()   # canon4.13 P192: view directories whose layer-only entries are host escapes

    def layer_sibling_candidate(destination, p):
        """canon4.13 (P192): the base-layer file layer_sibling_image would link for p, or None"""
        if p.name in keep_composed_images or p.is_symlink() or not p.is_file():
            return None
        rel = str(destination / p.name)[root_cut:]
        if plan['entries'].get(rel, ('',))[0] != 'f':
            return None
        layer_file = plan['root'] / rel
        ident = _macho_identity(p)
        return (layer_file, ident) if ident is not None and _macho_identity(layer_file) == ident else None

    def layer_sibling_image(destination, p):
        """canon4.13 (P192): in a view directory where the base layer adds entries the composed runtime lacks (resources an
        image finds beside itself, e.g. usr/lib/usd/usd/plugInfo.json), a regular Mach-O whose base-layer copy is the same
        build (size and LC_UUID) is a hard link of the base-layer file, so its real path has those siblings."""
        if destination not in resource_sibling_dirs:
            return False
        cand = layer_sibling_candidate(destination, p)
        if cand is None:
            return False
        layer_file, ident = cand
        rel = str(destination / p.name)[root_cut:]
        q = destination / p.name
        try:
            os.link(layer_file, q, follow_symlinks=False)
        except OSError as error:
            # canon4.26 (P193): the base layer served from a read-only image (squashfs) is another file system, so the hard
            # link fails with EXDEV. Returning False here left the old symlink into the composed runtime, whose directory has
            # no usd/plugInfo.json: Settings faulted in libusd_ms.dylib (ModelIO -> USD plugin registry, address 0x17) before
            # its first UI, and DisplayHost then died on teardown (MEASURED canon4.25 sq-vm-a). The image becomes a checked
            # copy of the layer file at the view path (as P102 does for layer files), so its real path keeps the siblings.
            # Kill-switch: FROSTLINE_VIEW_SIBLING_COPY=0 restores the pre-P193 symlink.
            if error.errno != errno.EXDEV or os.environ.get('FROSTLINE_VIEW_SIBLING_COPY', '1') == '0':
                return False
            lm = layer_file.lstat()
            shutil.copyfile(layer_file, q)
            os.chmod(q, stat.S_IMODE(lm.st_mode) & 0o555)
            if _macho_identity(q) != ident:
                os.unlink(q)
                return False
            bundle_links.append({'relative': rel, 'source': str(layer_file), 'composed': str(p), 'layer': True, 'sibling_resources': True,
                                 'copied': True, 'sha256': _file_sha(q), 'source_inode': lm.st_ino,
                                 'uuid': ident[1], 'size': lm.st_size})
            return True
        lm = layer_file.lstat()
        bundle_links.append({'relative': rel, 'source': str(layer_file), 'composed': str(p), 'layer': True, 'sibling_resources': True,
                             'uuid': ident[1], 'device': lm.st_dev, 'inode': lm.st_ino, 'size': lm.st_size})
        return True

    def own_file(q, source, pin):
        """a file of the runtime at its own place in the view: a second name of it where the file system allows one, else a copy"""
        relative = str(q)[root_cut:]
        assert stat.S_ISREG(source.lstat().st_mode) and source.lstat().st_size == pin['size'], 'the runtime has another ' + relative
        try:
            os.link(source, q, follow_symlinks=False)
        except OSError as error:
            if error.errno not in (errno.EXDEV, errno.EPERM, errno.EACCES, errno.EMLINK):
                raise
            shutil.copyfile(source, q)
            q.chmod(0o444)
        assert _file_sha(q) == pin['sha256'], 'the runtime has another ' + relative
        return {'relative': relative, 'source': str(source), 'sha256': pin['sha256'], 'identity': _file_identity(q)}

    def branch(source, destination, depth, additions):
        nonlocal tui_copy
        destination.mkdir(mode=0o700, exist_ok=depth == 0)
        le = layer_executable(destination, source) if source.is_dir() else None   # lab 2 C14
        if le is not None:
            layer_exec_dirs[destination] = le
        assert not os.path.lexists(source) or source.is_dir(), 'resource branch is not a base directory'
        selected = {parts[depth] for parts, _ in additions}
        if plan is not None:
            here = '' if destination == root else str(destination.relative_to(root))
            merged = {n for n in plan['children'].get(here, ()) if (here + '/' + n if here else n) in plan['merge']}
            base_names = {p.name for p in source.iterdir()} if source.exists() else set()
            for name in sorted(merged - selected):
                branch(source / name, destination / name, depth + 1, [])
            layer_only = sorted(plan['children'].get(here, set()) - base_names - selected - merged)
            regular = [x for x in (sorted(source.iterdir()) if source.exists() else []) if x.name not in selected and x.is_file() and not x.is_symlink()]
            if layer_only and len(regular) == 1 and layer_sibling_candidate(destination, regular[0]):   # one image + its resources
                resource_sibling_dirs.add(destination)   # canon4.13 P192
            for name in layer_only:
                layer_node(here + '/' + name if here else name, destination / name)
            selected = selected | merged
        else:
            layer_only = []
        for p in sorted(source.iterdir()) if source.exists() else []:
            if p.name in selected:
                continue
            if plan is not None and INROOT_LINKS_ON and p.is_symlink():   # lab 2 C181
                here = str(destination)[root_cut:] if destination != root else ''
                target = _inroot_link(here, os.readlink(p), plan['merge'])
                if target is not None:
                    q = destination / p.name
                    _symlink(q, target)   # lab 3 v73 (L3-0380)
                    inroot_links.append({'relative': str(q)[root_cut:], 'target': target, 'composed': str(p)})
                    continue
            if p.is_symlink() and not os.readlink(p).startswith('/') and not os.path.exists(p):   # lab 3 v192
                # A relative link that dangles in the runtime itself. iOS 27.2 (24B8117) ships them under the LaunchServices scan
                # roots, e.g. System/Library/Frameworks/ServiceExtensions.framework -> ../PrivateFrameworks/ServiceExtensions.framework
                # (MEASURED: 226 links there dangle, 2 directly in Frameworks). The ls_bundles view (L2-LS-0019) materialises
                # Frameworks, the strict resolution of each entry raised FileNotFoundError, and so no 27.2 launch could seed the
                # LaunchServices store (no system types: every app registration -10661). The view link names the runtime's own link
                # (the default relative target), so a guest sees the same dangling entry a simulator has; after() checks the link
                # text and that it still dangles.
                q = destination / p.name
                target = _link_target(p, q.parent, relative_parents)
                _symlink(q, target)
                dangling_links.append({'relative': str(q)[root_cut:], 'target': target, 'source': str(p), 'link': os.readlink(p)})
                continue
            if daemon_program(destination, p) or framework_executable(destination, p):   # canon4.11 P116
                continue
            if plan is not None and plan.get('ls_bundles') and ls_bundle_file(destination, p):   # lab 2 L2-LS-0019
                continue
            if nofollow_file(destination, p):   # lab 2 C46
                continue
            if layer_only and layer_sibling_image(destination, p):   # canon4.13 P192
                continue
            q = destination / p.name
            if p.is_symlink() and os.readlink(p).startswith('/'):
                # lab 3 v190: an absolute runtime link (Apple's '/System/...' text) keeps its own target, made relative inside the
                # view as a base-layer symlink is (_view_symlink_target). Resolving it on the host would look for the host's
                # /System (FileNotFoundError); it appears when a complete runtime is the composition (27.2 has no load closure).
                absolute = os.readlink(p)
                view_target, _ = _view_symlink_target(str(q)[root_cut:], absolute)
                _symlink(q, view_target)
                links.append({'relative': str(q)[root_cut:], 'target': view_target, 'source': str(p), 'absolute_target': absolute})
                continue
            # Keep the loader's working relative base-image links. Their native
            # resolution is authenticated below; this does not establish that
            # an external relative link works from a bare guest resource path.
            target, escape = sibling_link(q, p, _link_target(p, q.parent, relative_parents))   # lab 2 C14
            target, escape = bundle_dir_link(q, p, p.is_dir() and not p.is_symlink(), target, escape)   # lab 2 C62
            (escape_link if escape else _symlink)(q, target)   # lab 3 v73 (L3-0380)
            links.append({'relative': str(q)[root_cut:], 'target': target, 'source': str(p),
                          'resolved': _resolved(p), **({'escape': True} if escape else {})})
        for name in sorted(selected):
            children = [(parts, kind) for parts, kind in additions if parts[depth] == name]
            if not children:
                continue    # a base-layer merge directory, branched above
            q, original = destination / name, source / name
            parts, kind = children[0]
            if depth + 1 < len(parts):
                branch(original, q, depth + 1, children)
                continue
            if kind == 'textinputui':
                tui_copy = textinputui.install(tui, q)
            elif kind == 'addition':
                item = addition_sources[str(q.relative_to(root))]
                if os.path.lexists(original):
                    # "replaces": the one file of this runtime that a file of Xcode's stands in for (frostline_derive.py)
                    assert original.is_file() and sha(original) in (item['sha256'], item.get('replaces')), 'runtime addition differs from base file'
                with open(item['source'], 'rb') as f, q.open('xb') as out:
                    shutil.copyfileobj(f, out)
                q.chmod(item.get('mode', 0o444))
                assert sha(q) == item['sha256'], 'runtime addition copy bytes differ'
                addition_copies.append({'relative': item['relative'], 'source': item['source'],
                                        'destination': str(q), 'sha256': item['sha256'], 'size': item['size'],
                                        'mode': item.get('mode', 0o444)})
            elif kind == 'own_file':
                own_copies.append(own_file(q, original, own_files[str(q.relative_to(root))]))
            elif kind == 'alias':
                assert not os.path.lexists(original) or (
                    original.is_symlink() and os.readlink(original) == GLYPH_ALIAS_TARGET
                ), 'CoreGlyphs alias differs in base runtime'
                _symlink(q, GLYPH_ALIAS_TARGET)   # lab 3 v73 (L3-0380)
            elif kind == 'image':
                image = images[str(q.relative_to(root))]
                with open(image['source'], 'rb') as f, q.open('xb') as out:
                    shutil.copyfileobj(f, out)
                q.chmod(0o444)
                image.update(destination=str(q), mode=0o100444)
            else:
                assert not os.path.lexists(original) or (   # a runtime that brings its font itself: the very same bytes, or refused
                    kind == 'font' and original.is_file() and sha(original) == r['entry']['sha256']
                ), kind + ' already exists in base runtime'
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
                        _symlink(q, link['target'])   # lab 3 v73 (L3-0380)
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
                    assert sha(q) == r['entry']['sha256']
                else:
                    # A relative escape above the process vchroot is clamped
                    # when NSBundle reopens the bare /runtime-resources path.
                    _symlink(q, glyph_link['target'])   # lab 3 v73 (L3-0380)

    branch(base, root, 0, additions)
    if plan is not None:
        r.update(base_layer={k: v for k, v in base_layer.items() if k != 'entries'},
                 base_layer_links=layer_links, base_layer_symlinks=layer_symlinks, base_layer_hardlinks=layer_hardlinks,
                 base_layer_dirs=sorted(layer_dirs), base_layer_merge_dirs=sorted(plan['merge']),
                 base_layer_shadowed=plan['shadowed'], base_layer_excluded=plan['excluded'],
                 ls_bundle_dirs=plan['ls_bundle_dirs'])   # lab 2 L2-LS-0019
    if addition_sources:
        assert len(addition_copies) == len(addition_sources), 'runtime additions not all installed'
        r.update(addition_copies=sorted(addition_copies, key=lambda c: c['relative']),
                 runtime_additions_receipt_sha256=runtime_additions['receipt_sha256'])
    r.update(bundle_executable_links=bundle_links, bundle_executable_degraded=bundle_degraded)   # canon4.11 P116
    if ls_copies:
        r.update(ls_info_plist_copies=ls_copies)   # lab 2 L2-LS-0019
    if inroot_links:
        r.update(inroot_links=inroot_links)   # lab 2 C181
    if own_copies:
        r.update(files_in_view=own_copies)
    if nofollow_copies:
        r.update(nofollow_files=nofollow_copies)   # lab 2 C46
    if dangling_links:
        r.update(dangling_links=dangling_links)   # lab 3 v192
    if folder_links:
        r.update(folder_links=[{'relative': place, 'target': folder} for folder, place in folder_links.items()])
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
    _CANONICAL_DIRS.clear()
    assert verify(r['directory'], r['receipt_sha256'])['entry'] == r['entry'], 'font input entry changed'
    root = Path(r['view_root'])
    assert root.lstat().st_mode == 0o40700, 'resource view root type or mode changed'
    assert str(root.resolve(strict=True)) == r['view_root_resolved'], 'resource view root moved'
    base = Path(r['base_runtime_root'])
    assert base.is_dir() and str(base.resolve(strict=True)) == str(base), 'base runtime root moved'
    relative_parents = {}
    expected = {x['relative'] for x in r['symlinks']} | {RELATIVE}
    folders, used = {}, set()
    for link in r.get('folder_links', []):
        p = root / link['relative']
        assert p.is_symlink() and os.readlink(p) == link['target'], 'folder link changed'
        folders[link['relative']] = link['target']
    expected |= set(folders)

    def escape_text(link):
        """the whole text of an escape link as it is in the view now"""
        text = os.readlink(root / link['relative'])
        through = _through_folder(link['relative'], text)
        if through is None:
            return text
        used.add(through[0])
        return folders.get(through[0], '') + '/' + through[1]

    view_images = image_set([c['relative'] for c in r.get('addition_copies', [])], 'base_layer' in r)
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
        assert len(r['image_copies']) == len(view_images)
        assert {image['relative'] for image in r['image_copies']} == view_images, 'image copy set changed'
        expected |= {GLYPH_RELATIVE, GLYPH_ALIAS} | view_images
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
        expected |= set(tui_inventory) | view_images
        assert r['dyld_root'] == str(root), 'TextInputUI loader root changed'
        assert len(r['image_copies']) == len(view_images)
        assert {i['relative'] for i in r['image_copies']} == view_images, 'TextInputUI image copy set changed'
    if 'addition_copies' in r:
        expected |= {c['relative'] for c in r['addition_copies']}
    for copy in r.get('nofollow_files', []):   # lab 3 v190: branch()'s O_NOFOLLOW flag files (lab 2 C46) are view entries too
        q, m = root / copy['relative'], (root / copy['relative']).lstat()
        assert stat.S_ISREG(m.st_mode) and m.st_size == copy['size'], 'nofollow flag file changed'
        if copy.get('copied'):
            assert _file_sha(q) == copy['sha256'], 'nofollow flag file copy bytes changed'
        else:
            assert (m.st_dev, m.st_ino) == (copy['device'], copy['inode']), 'nofollow flag file link changed'
        expected.add(copy['relative'])
    # by what it is on the disk, not by its bytes again: it has 60 MB, and this runs before every start
    assert {f['relative'] for f in r.get('files_in_view', ())} == set(_files_in_view(r.get('build'))), 'the files that a view of this runtime holds itself changed'
    for own in r.get('files_in_view', ()):
        assert _file_identity(root / own['relative']) == own['identity'], 'a file of the runtime in the view changed'
        assert (root / own['relative']).resolve(strict=True) == Path(r['view_root_resolved']) / own['relative'], 'a file of the runtime leads out of the view'
        expected.add(own['relative'])
    if 'base_layer' in r:
        expected |= {x['relative'] for x in r['base_layer_links']} | {x['relative'] for x in r['base_layer_symlinks']}
        layer_root = Path(r['base_layer']['root'])
        for link in r['base_layer_links']:
            p = root / link['relative']
            if link.get('escape'):   # lab 2 C14: exact host escape of the resolved layer source
                assert p.is_symlink() and escape_text(link) == link['target'] == DARLING_HOST_ROOT + link['resolved'], 'base layer escape link changed'
                assert _within(link['source'], str(layer_root)) and os.path.lexists(link['resolved']), 'base layer escape link source missing'
                continue
            assert p.is_symlink() and os.readlink(p) == link['target'], 'base layer link changed'
            assert _resolved(p) == link['resolved'], 'base layer link target moved'
            assert _within(link['source'], str(layer_root)) and link['target'] == _link_target(link['source'], p.parent, relative_parents)
        for link in r['base_layer_symlinks']:
            p = root / link['relative']
            assert p.is_symlink() and os.readlink(p) == link['target'], 'base layer symlink changed'
            assert _view_symlink_target(link['relative'], link['layer_target'])[0] == link['target']
        for link in r.get('base_layer_hardlinks', []):
            p, m = root / link['relative'], (root / link['relative']).lstat()
            if link.get('copied'):   # canon4.10 P102
                assert stat.S_ISREG(m.st_mode) and m.st_size == link['size'] and _file_sha(p) == link['sha256'], 'base layer copy changed'
                assert Path(link['source']).is_relative_to(layer_root) and Path(link['source']).lstat().st_ino == link['source_inode'], 'base layer copy source moved'
                continue
            assert stat.S_ISREG(m.st_mode) and (m.st_dev, m.st_ino, m.st_size) == (link['device'], link['inode'], link['size']), 'base layer hard link changed'
            assert Path(link['source']).is_relative_to(layer_root) and Path(link['source']).lstat().st_ino == link['inode'], 'base layer hard link source moved'
        expected |= {x['relative'] for x in r.get('base_layer_hardlinks', [])}
        for d in r['base_layer_dirs'] + r['base_layer_merge_dirs']:
            assert stat.S_ISDIR((root / d).lstat().st_mode), 'base layer view directory changed'
    for link in r.get('bundle_executable_links', []):   # canon4.11 P116: same inode, size and composed source
        q, m = root / link['relative'], (root / link['relative']).lstat()
        if link.get('copied'):   # canon4.26 P193: checked copy of a base-layer image on another file system
            assert link.get('layer') and r.get('base_layer') and _within(link['source'], r['base_layer']['root']), 'framework executable copy source outside the layer'
            assert stat.S_ISREG(m.st_mode) and m.st_size == link['size'] and _file_sha(q) == link['sha256'], 'framework executable copy changed'
            assert Path(link['source']).lstat().st_ino == link['source_inode'] and _macho_identity(q) == (link['size'], link['uuid']), 'framework executable copy source moved'
            continue
        assert stat.S_ISREG(m.st_mode) and (m.st_dev, m.st_ino, m.st_size) == (link['device'], link['inode'], link['size']), 'framework executable link changed'
        if link.get('layer'):   # lab 2 C14: a base layer file with the composed image's size and LC_UUID
            assert r.get('base_layer') and _within(link['source'], r['base_layer']['root']), 'framework executable layer source outside the layer'
            assert Path(link['source']).lstat().st_ino == link['inode'] and _macho_identity(q) == (link['size'], link['uuid']), 'framework executable layer link changed'
            continue
        assert _within(link['source'], str(base)) and Path(link['source']).lstat().st_ino == link['inode'], 'framework executable source moved'
    expected |= {x['relative'] for x in r.get('bundle_executable_links', [])}
    for c in r.get('ls_info_plist_copies', []):   # lab 2 L2-LS-0019: checked Info.plist copies (composed runtime on another mount)
        q, m = root / c['relative'], (root / c['relative']).lstat()
        assert stat.S_ISREG(m.st_mode) and m.st_size == c['size'] and _file_sha(q) == c['sha256'], 'scanner Info.plist copy changed'
    expected |= {x['relative'] for x in r.get('ls_info_plist_copies', [])}
    for link in r.get('inroot_links', []):   # lab 2 C181: the composed link's own text, reaching a merged view bundle
        q = root / link['relative']
        assert q.is_symlink() and os.readlink(q) == link['target'], 'in-view link changed'
        assert _inroot_link(_parent(link['relative']), link['target'], set(r.get('base_layer_merge_dirs', ()))) == link['target'], 'in-view link target is not a merged bundle'
        assert os.readlink(link['composed']) == link['target'] and _within(link['composed'], str(base)), 'in-view link no longer the composed link'
    expected |= {x['relative'] for x in r.get('inroot_links', [])}
    for link in r.get('dangling_links', []):   # lab 3 v192: the runtime's own dangling link, unchanged and still dangling
        q = root / link['relative']
        assert q.is_symlink() and os.readlink(q) == link['target'], 'dangling view link changed'
        assert link['target'] == _link_target(link['source'], q.parent, relative_parents), 'dangling view link target moved'
        assert _within(link['source'], str(base)) and os.readlink(link['source']) == link['link'], 'runtime dangling link changed'
        assert not os.path.exists(link['source']), 'runtime dangling link now resolves (rebuild the view)'
    expected |= {x['relative'] for x in r.get('dangling_links', [])}
    directories = _ancestor_directories(expected)
    actual = inventory(root)
    for copy in r.get('addition_copies', []):
        destination = root / copy['relative']
        assert actual[copy['relative']] == 0o100000 | copy.get('mode', 0o444), 'runtime addition type or mode changed'
        assert sha(destination) == copy['sha256'], 'runtime addition bytes changed'
        assert destination.resolve(strict=True) == Path(r['view_root_resolved']) / copy['relative'], 'runtime addition escaped the view'
    assert set(actual) == expected | directories, 'resource view inventory changed: missing %s extra %s' % (
        sorted((expected | directories) - set(actual))[:4], sorted(set(actual) - (expected | directories))[:4])
    assert all(actual[p] == mode for p, mode in tui_inventory.items()), 'TextInputUI view inventory changed'
    for directory in directories:
        assert actual[directory] == 0o40700, 'resource view branch type or mode changed'
    assert actual[RELATIVE] == 0o100444, 'installed font type or mode changed'
    assert sha(root / RELATIVE) == r['entry']['sha256']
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
        if 'absolute_target' in link:   # lab 3 v190
            assert p.is_symlink() and os.readlink(p) == link['target'], 'absolute runtime link changed'
            assert _view_symlink_target(link['relative'], link['absolute_target'])[0] == link['target']
            assert _within(link['source'], str(base)) and os.readlink(link['source']) == link['absolute_target']
            continue
        if link.get('escape'):   # lab 2 C14
            assert p.is_symlink() and escape_text(link) == link['target'] == DARLING_HOST_ROOT + link['resolved']
            assert _within(link['source'], str(base)) and os.path.lexists(link['resolved'])
            continue
        assert p.is_symlink() and os.readlink(p) == link['target']
        assert _resolved(p) == link['resolved']
        assert _within(link['source'], str(base))
        assert link['target'] == _link_target(link['source'], p.parent, relative_parents)
    # each folder link is one that a checked escape goes through: none leads anywhere the escapes above do not
    assert used == set(folders), 'folder link without an escape link'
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
