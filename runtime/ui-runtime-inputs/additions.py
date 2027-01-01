"""Additive runtime tree: the pinned libobjc trampolines file plus hash-pinned
genuine iOS 26.5 resource files for the resource view.

The trampolines image keeps the single-file contract (identical constants and
checks; installed into <prefix>/usr/lib). In addition the receipt lists
`resources`: genuine runtime files (relative to RuntimeRoot) that the
authenticated resource view installs as read-only copies (resource_view.py,
kind 'addition'), so they are part of the view's verified inventory instead of
being written into it afterwards. The receipt kind string predates the move out
of the lab 3 copy and is kept so sealed receipts stay valid.

  python3 additions.py make --trampolines DIR --template DIR --out DIR
  -> prints the receipt sha256 to pass as --runtime-additions-receipt.

Version as data (lab 3 v189): the pins that used to be 23F77 constants are a row of RUNTIME_PINS (read from the runtime
descriptors), chosen by the receipt's runtime_build. `derive` builds the same tree for another runtime from an existing (verified) one:

  python3 additions.py derive --base DIR --base-receipt SHA --runtime-root RuntimeRoot --out DIR

Every genuine resource of the base is taken from the new runtime's RuntimeRoot at the same relative path (bytes and
execute bit of the new runtime; a path the new runtime does not have is listed as `missing` and left out), the
trampolines image is the new runtime's own usr/lib/libobjc-trampolines.dylib, and Frostline-made files (no runtime
origin) are carried byte for byte, except a stub that stood in for a file the new runtime ships itself.
"""
import argparse
import errno
import hashlib
import json
import os
from pathlib import Path
import plistlib
import shutil
import stat

import importlib.util


def _runtime_pins():
    spec = importlib.util.spec_from_file_location('frostline_runtime_pins_add', Path(__file__).with_name('runtime_pins.py'))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


_PINS = _runtime_pins()
# runtime_build -> the pins verify() checks, from the runtime descriptors (canon/stack/runtimes/<key>.json
# pins.additions; lab 3 v189 #1220 made them a per-build table, the descriptors hold it now). None = the runtime has no
# such record (24B8117 comes from `frostline setup`, not a Mac capture with a full receipt; its trampolines come
# straight from the runtime layer, without a separate receipt).
RUNTIME_PINS = {build: {k: row[k] for k in ('runtime_version', 'source_full_receipt_sha256', 'source_full_manifest_sha256',
                                            'trampolines_receipt_sha256', 'sha256', 'size')}
                for build, row in _PINS.ADDITIONS.items()}
_DEFAULT = RUNTIME_PINS[_PINS.DEFAULT_BUILD]   # `make` builds the default runtime's tree
FULL_RECEIPT = _DEFAULT['source_full_receipt_sha256']
FULL_MANIFEST = _DEFAULT['source_full_manifest_sha256']
NAME = 'libobjc-trampolines.dylib'
RELATIVE = 'usr/lib/' + NAME
SHA256 = _DEFAULT['sha256']
SIZE = _DEFAULT['size']
TRAMPOLINES_RECEIPT = _DEFAULT['trampolines_receipt_sha256']
KIND = 'lab3-pinned-runtime-additive-tree-input'
RESOURCES = 'resources'
assert all(row['relative'] == RELATIVE for row in _PINS.ADDITIONS.values()), 'trampolines path differs from ' + RELATIVE
GENUINE_ORIGIN = '/Library/Developer/CoreSimulator/'   # a resource whose origin is a runtime path (not Frostline-made)


def runtime_pins(record):
    """The RUNTIME_PINS row for this receipt; refuses a build without one or a receipt that differs from it."""
    build = record.get('runtime_build')
    assert build in RUNTIME_PINS, 'no runtime additions pins for runtime build %r' % (build,)
    pins = RUNTIME_PINS[build]
    assert record.get('runtime_version') == pins['runtime_version'], 'runtime version differs from its build pins'
    for key in ('source_full_receipt_sha256', 'source_full_manifest_sha256', 'trampolines_receipt_sha256'):
        assert record.get(key) == pins[key], key + ' differs from the %s pins' % build
    return pins


def sha(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def _tree(directory):
    """relative path -> 'dir' | 'file'; refuses symlinks and other types."""
    out, folders = {}, ['']
    while folders:   # texts, not Paths: 1,000 files, read at each boot of a phone
        below = folders.pop()
        with os.scandir(os.path.join(directory, below)) as entries:
            for entry in entries:
                rel = below + entry.name
                mode = entry.stat(follow_symlinks=False).st_mode
                if stat.S_ISDIR(mode):
                    out[rel] = 'dir'
                    folders.append(rel + '/')
                elif stat.S_ISREG(mode):
                    out[rel] = 'file'
                else:
                    raise AssertionError('additive tree entry is not a plain file or directory: ' + rel)
    return out


def verify(directory, digest, unchanged=False):
    """the receipt's record, every file checked against it. UNCHANGED: the tree is as it was when all of it was checked (verify_kept)"""
    directory = Path(directory).resolve(strict=True)
    receipt = directory / 'receipt.json'
    assert sha(receipt) == digest, 'additive runtime receipt differs from its launch pin'
    record = json.loads(receipt.read_text())
    assert record['kind'] == KIND
    pins = runtime_pins(record)
    entry = record['entry']
    assert entry['path'] == 'Contents/Resources/RuntimeRoot/' + RELATIVE
    assert entry['type'] == 'file' and entry['size'] == pins['size'] and entry['sha256'] == pins['sha256']
    assert entry['mode'] == 0o100755
    source = directory / NAME
    assert not source.is_symlink() and source.is_file()
    assert source.stat().st_size == pins['size'] and sha(source) == pins['sha256']
    resources = []
    expected = {NAME: 'file', 'receipt.json': 'file', RESOURCES: 'dir'}
    for item in record['resources']:
        relative = item['relative']
        assert not relative.startswith('/') and '..' not in relative.split('/'), 'resource path escapes'
        assert relative != RELATIVE
        path = '%s/%s/%s' % (directory, RESOURCES, relative)
        if not unchanged:
            held = os.lstat(path) if os.path.lexists(path) else None
            assert held is not None and stat.S_ISREG(held.st_mode), 'resource missing: ' + relative
            assert held.st_size == item['size'] and sha(path) == item['sha256'], 'resource bytes changed: ' + relative
        mode = item.get('mode', 0o444)
        assert mode in (0o444, 0o555), 'resource mode is neither read-only nor read-only executable: ' + relative
        expected[RESOURCES + '/' + relative] = 'file'
        parent = os.path.dirname(RESOURCES + '/' + relative)
        while parent not in expected:
            expected[parent] = 'dir'
            parent = os.path.dirname(parent)
        resources.append({'relative': relative, 'source': path, 'size': item['size'],
                          'sha256': item['sha256'], 'origin': item['origin'], 'mode': mode,
                          **({'replaces': item['replaces']} if 'replaces' in item else {})})
    assert unchanged or _tree(directory) == expected, 'additive tree inventory changed'
    return {'directory': str(directory), 'receipt_sha256': digest, 'file': str(source),
            'sha256': pins['sha256'], 'bytes': pins['size'], 'install_relative': RELATIVE,
            'runtime_build': record['runtime_build'],
            'source_full_receipt_sha256': pins['source_full_receipt_sha256'],
            'source_full_manifest_sha256': pins['source_full_manifest_sha256'],
            'resources': resources}


def verify_kept(directory, digest, store):
    """verify() for a start: about 1,000 small files are read and hashed once, and looked at after that (verdicts.py Store.answer: the
    identity of every entry of the tree), for this receipt, these pins and this code. STORE None: every file, each time"""
    if store is None:
        return verify(directory, digest)
    tree = [str(Path(directory).resolve(strict=True))]
    about = [digest, tree[0], sha(__file__), hashlib.sha256(json.dumps(RUNTIME_PINS, sort_keys=True).encode()).hexdigest()]
    kept, before = store.answer('runtime-additions', about, tree)
    record = verify(directory, digest, unchanged=kept is True)
    if kept is not True:
        store.answer_record('runtime-additions', before, tree, True)
    return record


def install(directory, digest, prefix, prefix_files, store=None):
    record = verify_kept(directory, digest, store)
    destination = Path(prefix) / RELATIVE
    assert RELATIVE not in prefix_files and not destination.exists() and not destination.is_symlink()
    assert destination.parent.resolve().is_relative_to(Path(prefix).resolve())
    with open(record['file'], 'rb') as source, destination.open('xb') as out:
        shutil.copyfileobj(source, out)
    destination.chmod(0o755)
    assert sha(destination) == record['sha256']
    prefix_files[RELATIVE] = record['sha256']
    return dict(record, installed=str(destination), prefix_binding=RELATIVE,
                scope='One genuine receipt/hash-bound runtime image plus hash-pinned genuine resource files '
                      'that the resource view installs as authenticated read-only copies.')


def installed_digest(path, limit):
    """sha256 of the installed copy PATH in the device prefix (the guest's to write): opened O_NOFOLLOW|O_NONBLOCK (no link at
    the name followed, no FIFO waited on), hashed only as a regular file with one link of at most LIMIT bytes; else OSError"""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_size > limit:
            raise OSError(errno.EINVAL, 'not a regular file with one link of at most %d bytes' % limit, str(path))
        return hashlib.sha256(os.pread(fd, st.st_size, 0)).hexdigest()
    finally:
        os.close(fd)


def after(record, installed_sha=None):
    """the additions tree and the installed copy unchanged since install. INSTALLED_SHA: the installed copy's digest as the caller
    read it (the launch reads the guest-writable prefix by folder fd); without it the copy is read here through installed_digest()"""
    verified = verify(record['directory'], record['receipt_sha256'])
    assert verified['resources'] == record['resources'], 'additive resources changed'
    assert (installed_digest(record['installed'], verified['bytes']) if installed_sha is None else installed_sha) == verified['sha256']
    return dict(record, source_and_installed_unchanged_after=True)


def make(trampolines, template, out, origin, origin_map=None, reason=None):
    """origin_map: [(relative prefix, origin text)]; the longest matching prefix names a file's origin.
    A template file with any execute bit is installed read-only executable (0555), like the genuine file."""
    trampolines, template, out = Path(trampolines), Path(template), Path(out)
    assert sha(trampolines / 'receipt.json') == TRAMPOLINES_RECEIPT, 'trampolines receipt differs from its pin'
    base = json.loads((trampolines / 'receipt.json').read_text())
    assert base['entry']['sha256'] == SHA256 and sha(trampolines / NAME) == SHA256
    out.mkdir(mode=0o700)
    shutil.copyfile(trampolines / NAME, out / NAME)
    os.chmod(out / NAME, 0o755)
    resources = []
    for relative, kind in sorted(_tree(template).items()):
        if kind != 'file':
            continue
        destination = out / RESOURCES / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(template / relative, destination)
        executable = bool((template / relative).stat().st_mode & 0o111)
        os.chmod(destination, 0o555 if executable else 0o444)
        named = [(prefix, text) for prefix, text in (origin_map or []) if relative == prefix or relative.startswith(prefix.rstrip('/') + '/')]
        source_origin = max(named, key=lambda pt: len(pt[0]))[1] if named else origin + '/' + relative
        row = {'relative': relative, 'size': destination.stat().st_size, 'sha256': sha(destination), 'origin': source_origin}
        if executable:
            row['mode'] = 0o555
        resources.append(row)
    record = dict(base, kind=KIND, trampolines_receipt_sha256=TRAMPOLINES_RECEIPT, resources=resources,
                  resources_reason=reason or ('Genuine iOS 26.5 (23F77) runtime files the app stats under the resource view '
                                   'and does not find: usr/share/langid/langid.inv (LanguageIdentifier.c:630 abort), '
                                   'AutoFillUI.framework, CoreServices/SystemVersion.plist (strace, flow20/flow22).'))
    (out / 'receipt.json').write_text(json.dumps(record, indent=2, sort_keys=True) + '\n')
    digest = sha(out / 'receipt.json')
    verify(out, digest)
    return digest, len(resources)


def derive(base, base_digest, runtime_root, out, stand_ins=('usr/lib/libnetwork.dylib',),
           whole=('System/Library/Security/Certificates.bundle',)):
    """The base tree's resources for another runtime (see the module doc). stand_ins: Frostline-made files that stand in
    for a runtime file; dropped when the new runtime ships that path itself. Returns (receipt sha256, report)."""
    base_record = verify(base, base_digest)
    base_receipt = json.loads((Path(base) / 'receipt.json').read_text())
    root = Path(runtime_root).resolve(strict=True)
    sv = plistlib.loads((root / 'System/Library/CoreServices/SystemVersion.plist').read_bytes())
    build, version = str(sv['ProductBuildVersion']), str(sv['ProductVersion'])
    assert build in RUNTIME_PINS, 'add a RUNTIME_PINS row for %s first' % build
    pins = RUNTIME_PINS[build]
    trampolines = root / RELATIVE
    assert not trampolines.is_symlink() and trampolines.is_file(), 'runtime has no ' + RELATIVE
    assert trampolines.stat().st_size == pins['size'] and sha(trampolines) == pins['sha256'], 'trampolines differ from the pins'
    out = Path(out)
    out.mkdir(mode=0o700)
    shutil.copyfile(trampolines, out / NAME)
    os.chmod(out / NAME, 0o755)
    resources, missing, carried, dropped = [], [], [], []
    items = list(base_record['resources'])
    # whole: directories taken complete from the new runtime (the trust store's anchors change between releases)
    for top in whole:
        if any(i['relative'].startswith(top + '/') for i in items) and (root / top).is_dir():
            items = [i for i in items if not i['relative'].startswith(top + '/')]
            for relative, kind in sorted(_tree(root / top).items()):
                if kind == 'file':
                    items.append({'relative': top + '/' + relative, 'origin': GENUINE_ORIGIN + ' (whole ' + top + ')'})
    for item in items:
        relative = item['relative']
        genuine = item['origin'].startswith(GENUINE_ORIGIN)
        if genuine:
            source = root / relative
            if source.is_symlink() or not source.is_file():
                missing.append(relative)
                continue
            mode = 0o555 if source.stat().st_mode & 0o111 else 0o444
            origin = 'runtime %s (%s) RuntimeRoot/%s' % (version, build, relative)
        else:
            if relative in stand_ins and (root / relative).exists():
                dropped.append(relative)
                continue
            source, mode, origin = Path(item['source']), item['mode'], item['origin']
            carried.append(relative)
        destination = out / RESOURCES / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        os.chmod(destination, mode)
        row = {'relative': relative, 'size': destination.stat().st_size, 'sha256': sha(destination), 'origin': origin}
        if mode == 0o555:
            row['mode'] = 0o555
        resources.append(row)
    record = {k: v for k, v in base_receipt.items() if k not in ('resources', 'entry', 'source', 'source_file_unchanged')}
    record.update(kind=KIND, runtime_version=version, runtime_build=build, resources=resources,
                  source_full_receipt_sha256=pins['source_full_receipt_sha256'],
                  source_full_manifest_sha256=pins['source_full_manifest_sha256'],
                  trampolines_receipt_sha256=pins['trampolines_receipt_sha256'],
                  source='RuntimeRoot/' + RELATIVE, source_file_unchanged=True,
                  entry={'path': 'Contents/Resources/RuntimeRoot/' + RELATIVE, 'type': 'file', 'size': pins['size'],
                         'sha256': pins['sha256'], 'mode': 0o100755},
                  derived_from={'receipt_sha256': base_digest, 'runtime_build': base_receipt.get('runtime_build'),
                                'missing': missing, 'dropped_stand_ins': dropped})
    (out / 'receipt.json').write_text(json.dumps(record, indent=2, sort_keys=True) + '\n')
    digest = sha(out / 'receipt.json')
    verify(out, digest)
    return digest, {'resources': len(resources), 'missing': missing, 'carried': carried, 'dropped_stand_ins': dropped}


if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='cmd', required=True)
    m = sub.add_parser('make')
    m.add_argument('--trampolines', required=True)
    m.add_argument('--template', required=True)
    m.add_argument('--out', required=True)
    m.add_argument('--origin-map', action='append', default=[], metavar='PREFIX=ORIGIN')
    m.add_argument('--reason', default=None)
    m.add_argument('--origin', default='/Library/Developer/CoreSimulator/Volumes/iOS_23F77/Library/Developer/'
                   'CoreSimulator/Profiles/Runtimes/iOS 26.5.simruntime/Contents/Resources/RuntimeRoot')
    d = sub.add_parser('derive')
    d.add_argument('--base', required=True)
    d.add_argument('--base-receipt', required=True)
    d.add_argument('--runtime-root', required=True)
    d.add_argument('--out', required=True)
    v = sub.add_parser('verify')
    v.add_argument('--directory', required=True)
    v.add_argument('--receipt', required=True)
    args = ap.parse_args()
    if args.cmd == 'make':
        digest, count = make(args.trampolines, args.template, args.out, args.origin,
                             [tuple(item.split('=', 1)) for item in args.origin_map], args.reason)
        print(json.dumps({'directory': str(Path(args.out).resolve()), 'receipt_sha256': digest, 'resources': count}))
    elif args.cmd == 'derive':
        digest, report = derive(args.base, args.base_receipt, args.runtime_root, args.out)
        print(json.dumps(dict(report, directory=str(Path(args.out).resolve()), receipt_sha256=digest)))
    else:
        r = verify(args.directory, args.receipt)
        print(json.dumps({'ok': True, 'resources': len(r['resources'])}))
