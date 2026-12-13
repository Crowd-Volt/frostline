"""The one pinned TextInputUI bundle, normalized to independent read-only copies.

Original hardlink targets are receipt metadata only. Never open those targets or
admit another framework. No Apple bytes are embedded in this helper.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import stat

FRAMEWORK = 'System/Library/PrivateFrameworks/TextInputUI.framework'
RUNTIME_PREFIX = 'Contents/Resources/RuntimeRoot/'
def _runtime_pins():
    spec = importlib.util.spec_from_file_location('frostline_runtime_pins_tiu', Path(__file__).with_name('runtime_pins.py'))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


_PINS = _runtime_pins()
# the default runtime's Mac-captured pins (iOS-version-as-data: from the runtime descriptors, not literals here)
_DEFAULT = _PINS.ADDITIONS[_PINS.DEFAULT_BUILD]
FULL_MANIFEST = _DEFAULT['source_full_manifest_sha256']
FULL_RECEIPT = _DEFAULT['source_full_receipt_sha256']


def _pinned_runtime(record):
    """The record names the default runtime, whose pins FULL_MANIFEST/FULL_RECEIPT are (B8 accepted the default pair only)."""
    return _PINS.default_runtime(record.get('runtime_version'), record.get('runtime_build'))
ENTRIES_SHA = '4b8757cdf8a9a997de94b37b2fdd1c5e5dd91a86ecf57ba9b79dc4c616a54793'
NORMALIZATION = 'Manifest hardlinks copied as independent byte-identical regular files (nlink1); original file/dir modes preserved; no symlinks or source aliases.'
ENTRY_COUNT = 240
COUNTS = {'dir': 58, 'file': 170, 'hardlink': 12}
FILE_BYTES = 12212982
BINARY_SHA = 'ac3ad3539a6aa31a3f9fa87c1da197b4405e89afe8462a1c446a60e08dfac0a9'
BINARY_SIZE = 2572160
CONSUMER = {
    'path': RUNTIME_PREFIX + 'System/Library/PrivateFrameworks/UIKitCore.framework/UIKitCore',
    'sha256': 'f5177ba651c3b539f77626b97f78473a6ea173a96349959b9e697ed322c03295',
}


def canonical(rows):
    return (json.dumps(rows, sort_keys=True, separators=(',', ':')) + '\n').encode()


def identity(path):
    s = Path(path).lstat()
    return metadata(s)


def metadata(s):
    return dict(device=s.st_dev, inode=s.st_ino, mode=s.st_mode, size=s.st_size,
                nlink=s.st_nlink, uid=s.st_uid, gid=s.st_gid,
                mtime_ns=s.st_mtime_ns, ctime_ns=s.st_ctime_ns)


def confined(path):
    path = Path(path).absolute()
    assert '..' not in path.parts, 'TextInputUI path contains parent traversal'
    assert path.resolve(strict=True) == path, 'TextInputUI path contains a symlink'
    return path


def read_file(path, expected=None):
    before = identity(path)
    assert stat.S_ISREG(before['mode']), 'TextInputUI file is not regular'
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as source:
        assert metadata(os.fstat(source.fileno())) == before, 'TextInputUI open identity changed'
        payload = source.read()
        assert metadata(os.fstat(source.fileno())) == before, 'TextInputUI file changed while reading'
    assert identity(path) == before, 'TextInputUI path changed while reading'
    digest = hashlib.sha256(payload).hexdigest()
    if expected is not None:
        assert digest == expected, 'TextInputUI file hash changed'
    return before, digest, payload


def entries(receipt):
    rows = receipt['source_entries']
    assert len(rows) == ENTRY_COUNT, 'TextInputUI source entry count changed'
    assert receipt['source_entries_sha256'] == ENTRIES_SHA
    assert hashlib.sha256(canonical(rows)).hexdigest() == ENTRIES_SHA, 'TextInputUI original rows differ from pin'
    result, counts, total = {}, dict.fromkeys(COUNTS, 0), 0
    canonical_root = PurePosixPath(RUNTIME_PREFIX + FRAMEWORK)
    for entry in rows:
        path = PurePosixPath(entry['path'])
        assert path.as_posix() == entry['path'] and not path.is_absolute() and '..' not in path.parts, 'TextInputUI source path is not confined'
        local = path.relative_to(canonical_root).as_posix()
        assert local not in result, 'duplicate TextInputUI source path'
        kind = entry['type']
        assert kind in counts, 'unsupported TextInputUI source type'
        counts[kind] += 1
        if kind == 'dir':
            assert entry['mode'] == 0o40755
        else:
            assert entry['mode'] in (0o100644, 0o100755)
            assert type(entry['size']) is int and entry['size'] >= 0
            assert len(entry['sha256']) == 64
            total += entry['size']
        result[local] = entry
    assert counts == COUNTS and total == FILE_BYTES, 'TextInputUI source shape changed'
    assert result['.']['type'] == 'dir'
    for local in result:
        assert all(str(p) in result and result[str(p)]['type'] == 'dir'
                   for p in PurePosixPath(local).parents), 'TextInputUI missing parent directory'
    assert result['TextInputUI']['type'] == 'file'
    assert result['TextInputUI']['sha256'] == BINARY_SHA and result['TextInputUI']['size'] == BINARY_SIZE
    return result


def installed_mode(entry):
    return 0o40700 if entry['type'] == 'dir' else (0o100555 if entry['mode'] & 0o111 else 0o100444)


def scan(root, expected, *, installed=False, subset=False, unaliased=True):
    """Bounded inventory, including root; reject unknown nodes before descending."""
    result = {}

    def visit(path, local):
        assert local in expected, 'unexpected TextInputUI bundle entry: ' + local
        entry = expected[local]
        before = identity(path)
        mode = installed_mode(entry) if installed else entry['mode']
        assert before['mode'] == mode, 'TextInputUI node type or mode changed: ' + local
        item = dict(identity=before)
        if entry['type'] == 'dir':
            for child in sorted(path.iterdir()):
                visit(child, child.relative_to(root).as_posix())
        else:
            assert not unaliased or before['nlink'] == 1, 'TextInputUI file has hardlinks'
            assert before['size'] == entry['size'], 'TextInputUI file size changed'
            _, digest, _ = read_file(path, entry['sha256'])
            item['sha256'] = digest
        assert identity(path) == before, 'TextInputUI node changed during inventory'
        result[local] = item

    visit(root, '.')
    assert subset or result.keys() == expected.keys(), 'TextInputUI bundle inventory incomplete'
    return result


def verify(directory, digest):
    directory = confined(directory)
    before = identity(directory)
    assert stat.S_ISDIR(before['mode']), 'TextInputUI input is not a directory'
    assert {p.name for p in directory.iterdir()} == {'receipt.json', 'bundle'}, 'TextInputUI input inventory changed'
    receipt_identity, actual_digest, payload = read_file(directory / 'receipt.json', digest)
    assert receipt_identity['nlink'] == 1, 'TextInputUI receipt has hardlinks'
    receipt = json.loads(payload)
    assert set(receipt) == {'kind', 'runtime_version', 'runtime_build', 'source_full_manifest_sha256',
                            'source_full_receipt_sha256', 'framework_relative', 'consumer',
                            'source_entries', 'source_entries_sha256', 'binary_sha256', 'normalization'}, 'TextInputUI receipt fields changed'
    assert receipt['kind'] == 'pinned-runtime-additive-framework-input'
    assert _pinned_runtime(receipt), 'runtime is not a pinned build'
    assert receipt['source_full_manifest_sha256'] == FULL_MANIFEST
    assert receipt['source_full_receipt_sha256'] == FULL_RECEIPT
    assert receipt['framework_relative'] == FRAMEWORK
    assert receipt['consumer'] == CONSUMER, 'TextInputUI UIKit consumer changed'
    assert receipt['binary_sha256'] == BINARY_SHA
    assert receipt['normalization'] == NORMALIZATION
    expected = entries(receipt)
    nodes = scan(directory / 'bundle', expected)
    assert identity(directory) == before, 'TextInputUI input root changed during verification'
    return dict(directory=str(directory), receipt_sha256=actual_digest,
                directory_identity=before, receipt_identity=receipt_identity,
                source_entries=receipt['source_entries'], nodes=nodes)


def base_state(base, expected):
    base = confined(base)
    consumer = confined(base / CONSUMER['path'][len(RUNTIME_PREFIX):])
    consumer_identity, digest, _ = read_file(consumer, CONSUMER['sha256'])
    framework = base / FRAMEWORK
    # Even an absent leaf must not cross a symlinked parent in the base.
    ancestor = framework
    while not os.path.lexists(ancestor):
        ancestor = ancestor.parent
    confined(ancestor)
    nodes = scan(framework, expected, subset=True, unaliased=False) if os.path.lexists(framework) else None
    return dict(base=str(base), consumer=dict(path=str(consumer), identity=consumer_identity, sha256=digest), nodes=nodes)


def prepare(directory, digest, base):
    source = verify(directory, digest)
    expected = {str(PurePosixPath(e['path']).relative_to(RUNTIME_PREFIX + FRAMEWORK)): e
                for e in source['source_entries']}
    return dict(input=source, base=base_state(base, expected))


def install(prepared, destination):
    """Create a new leaf only. An existing authenticated base subset is never edited."""
    source = prepared['input']
    assert prepare(source['directory'], source['receipt_sha256'], prepared['base']['base']) == prepared, 'TextInputUI source/base changed before install'
    expected = {str(PurePosixPath(e['path']).relative_to(RUNTIME_PREFIX + FRAMEWORK)): e
                for e in source['source_entries']}
    destination = Path(destination).absolute()
    confined(destination.parent)
    assert not os.path.lexists(destination), 'TextInputUI destination already exists'
    bundle = Path(source['directory']) / 'bundle'
    for local, entry in sorted(expected.items(), key=lambda pair: (len(PurePosixPath(pair[0]).parts), pair[0])):
        target = destination / local
        if entry['type'] == 'dir':
            target.mkdir(mode=0o700)
            target.chmod(0o700)
        else:
            origin = bundle / local
            with os.fdopen(os.open(origin, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as f, target.open('xb') as out:
                assert metadata(os.fstat(f.fileno())) == source['nodes'][local]['identity'], 'TextInputUI source changed before copy'
                shutil.copyfileobj(f, out)
                assert metadata(os.fstat(f.fileno())) == source['nodes'][local]['identity'], 'TextInputUI source changed during copy'
            target.chmod(stat.S_IMODE(installed_mode(entry)))
    nodes = scan(destination, expected, installed=True)
    record = dict(prepared, destination=str(destination), copies=[
        dict(relative=local, source=str(bundle / local), destination=str(destination / local),
             source_identity=source['nodes'][local]['identity'], installed=nodes[local])
        for local in sorted(expected)])
    return after(record)


def launched(record):
    """The record a launch's end check compares with: each copy's ctime as the mounted view shows it when the launch starts,
    everything else as installed. The store's publish (frostline_store.py) makes a built view root's after these copies were
    recorded, which changes every node's ctime once and before any launch mounts it; within a launch no change is allowed."""
    copies = [dict(c, installed=dict(c['installed'], identity=dict(c['installed']['identity'],
                                                                   ctime_ns=os.lstat(c['destination']).st_ctime_ns)))
              for c in record['copies']]
    return dict(record, copies=copies)


def after(record):
    source = record['input']
    assert prepare(source['directory'], source['receipt_sha256'], record['base']['base']) == {
        'input': source, 'base': record['base']}, 'TextInputUI source/base changed after install'
    expected = {str(PurePosixPath(e['path']).relative_to(RUNTIME_PREFIX + FRAMEWORK)): e
                for e in source['source_entries']}
    destination = confined(record['destination'])
    nodes = scan(destination, expected, installed=True)
    assert len(record['copies']) == ENTRY_COUNT
    assert {c['relative'] for c in record['copies']} == expected.keys(), 'TextInputUI copy set changed'
    for copy in record['copies']:
        local = copy['relative']
        origin = Path(source['directory']) / 'bundle' / local
        assert copy == dict(relative=local, source=str(origin), destination=str(destination / local),
                            source_identity=source['nodes'][local]['identity'], installed=nodes[local]), 'TextInputUI installed identity/hash changed'
        identity_pair = lambda s: (s['device'], s['inode'])
        assert identity_pair(nodes[local]['identity']) != identity_pair(source['nodes'][local]['identity']), 'TextInputUI copy aliases input'
        base_nodes = record['base']['nodes']
        if base_nodes and local in base_nodes:
            assert identity_pair(nodes[local]['identity']) != identity_pair(base_nodes[local]['identity']), 'TextInputUI copy aliases base'
    return record


def expected_inventory(record):
    """The finite authenticated 240-node leaf, for the enclosing view inventory."""
    after(record)
    return {FRAMEWORK if c['relative'] == '.' else FRAMEWORK + '/' + c['relative']:
            c['installed']['identity']['mode'] for c in record['copies']}
