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
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat

FULL_RECEIPT = 'a33d16727f7a2c041e16f80b71f6e6cebc4de5ac88ba9b33536d172daa62b231'
FULL_MANIFEST = '0bd90aa92eb39b568660ac9878b064740f8d26c52a7b67590e4e3a811880bcb9'
NAME = 'libobjc-trampolines.dylib'
RELATIVE = 'usr/lib/' + NAME
SHA256 = 'a215d8697e03efe24c181f63e3dc05beb408e8c4869e13dad91a11d8fe3dbf92'
SIZE = 68256
TRAMPOLINES_RECEIPT = '094d473b5ea86c1632212de71462b20641146bfda403582afbc3e17eccaeab8b'
KIND = 'lab3-pinned-runtime-additive-tree-input'
RESOURCES = 'resources'


def sha(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def _tree(directory):
    """relative path -> 'dir' | 'file'; refuses symlinks and other types."""
    out = {}
    for root, dirnames, filenames in os.walk(directory):
        for name in dirnames + filenames:
            p = Path(root) / name
            mode = p.lstat().st_mode
            rel = str(p.relative_to(directory))
            if stat.S_ISDIR(mode):
                out[rel] = 'dir'
            elif stat.S_ISREG(mode):
                out[rel] = 'file'
            else:
                raise AssertionError('additive tree entry is not a plain file or directory: ' + rel)
    return out


def verify(directory, digest):
    directory = Path(directory).resolve(strict=True)
    receipt = directory / 'receipt.json'
    assert sha(receipt) == digest, 'additive runtime receipt differs from its launch pin'
    record = json.loads(receipt.read_text())
    assert record['kind'] == KIND
    assert record['source_full_receipt_sha256'] == FULL_RECEIPT
    assert record['source_full_manifest_sha256'] == FULL_MANIFEST
    assert record['runtime_version'] == '26.5' and record['runtime_build'] == '23F77'
    assert record['trampolines_receipt_sha256'] == TRAMPOLINES_RECEIPT
    entry = record['entry']
    assert entry['path'] == 'Contents/Resources/RuntimeRoot/' + RELATIVE
    assert entry['type'] == 'file' and entry['size'] == SIZE and entry['sha256'] == SHA256
    assert entry['mode'] == 0o100755
    source = directory / NAME
    assert not source.is_symlink() and source.is_file()
    assert source.stat().st_size == SIZE and sha(source) == SHA256
    resources = []
    expected = {NAME: 'file', 'receipt.json': 'file', RESOURCES: 'dir'}
    for item in record['resources']:
        relative = item['relative']
        assert not relative.startswith('/') and '..' not in Path(relative).parts, 'resource path escapes'
        assert relative != RELATIVE
        path = directory / RESOURCES / relative
        assert not path.is_symlink() and path.is_file(), 'resource missing: ' + relative
        assert path.stat().st_size == item['size'] and sha(path) == item['sha256'], 'resource bytes changed: ' + relative
        mode = item.get('mode', 0o444)
        assert mode in (0o444, 0o555), 'resource mode is neither read-only nor read-only executable: ' + relative
        expected[RESOURCES + '/' + relative] = 'file'
        for parent in Path(RESOURCES + '/' + relative).parents:
            if str(parent) != '.':
                expected[str(parent)] = 'dir'
        resources.append({'relative': relative, 'source': str(path), 'size': item['size'],
                          'sha256': item['sha256'], 'origin': item['origin'], 'mode': mode})
    assert _tree(directory) == expected, 'additive tree inventory changed'
    return {'directory': str(directory), 'receipt_sha256': digest, 'file': str(source),
            'sha256': SHA256, 'bytes': SIZE, 'install_relative': RELATIVE,
            'source_full_receipt_sha256': FULL_RECEIPT, 'source_full_manifest_sha256': FULL_MANIFEST,
            'resources': resources}


def install(directory, digest, prefix, prefix_files):
    record = verify(directory, digest)
    destination = Path(prefix) / RELATIVE
    assert RELATIVE not in prefix_files and not destination.exists() and not destination.is_symlink()
    assert destination.parent.resolve().is_relative_to(Path(prefix).resolve())
    with open(record['file'], 'rb') as source, destination.open('xb') as out:
        shutil.copyfileobj(source, out)
    destination.chmod(0o755)
    assert sha(destination) == SHA256
    prefix_files[RELATIVE] = SHA256
    return dict(record, installed=str(destination), prefix_binding=RELATIVE,
                scope='One genuine receipt/hash-bound runtime image plus hash-pinned genuine resource files '
                      'that the resource view installs as authenticated read-only copies.')


def after(record):
    verified = verify(record['directory'], record['receipt_sha256'])
    assert verified['resources'] == record['resources'], 'additive resources changed'
    assert sha(record['installed']) == SHA256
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
    v = sub.add_parser('verify')
    v.add_argument('--directory', required=True)
    v.add_argument('--receipt', required=True)
    args = ap.parse_args()
    if args.cmd == 'make':
        digest, count = make(args.trampolines, args.template, args.out, args.origin,
                             [tuple(item.split('=', 1)) for item in args.origin_map], args.reason)
        print(json.dumps({'directory': str(Path(args.out).resolve()), 'receipt_sha256': digest, 'resources': count}))
    else:
        r = verify(args.directory, args.receipt)
        print(json.dumps({'ok': True, 'resources': len(r['resources'])}))
