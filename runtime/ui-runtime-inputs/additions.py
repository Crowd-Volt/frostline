"""Exact additive runtime file for the observed libobjc dynamic-load request.

It is copied into a new private prefix, never into historical runtime trees.
The expected bytes were independently matched to the pinned full manifest.
"""
import hashlib
import json
from pathlib import Path
import shutil

FULL_RECEIPT = 'a33d16727f7a2c041e16f80b71f6e6cebc4de5ac88ba9b33536d172daa62b231'
FULL_MANIFEST = '0bd90aa92eb39b568660ac9878b064740f8d26c52a7b67590e4e3a811880bcb9'
NAME = 'libobjc-trampolines.dylib'
RELATIVE = 'usr/lib/' + NAME
SHA256 = 'a215d8697e03efe24c181f63e3dc05beb408e8c4869e13dad91a11d8fe3dbf92'
SIZE = 68256


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def verify(directory, digest):
    directory = Path(directory).resolve(strict=True)
    receipt = directory / 'receipt.json'
    assert sha(receipt) == digest, 'additive runtime receipt differs from its launch pin'
    record = json.loads(receipt.read_text())
    assert record['kind'] == 'pinned-runtime-additive-file-input'
    assert record['source_full_receipt_sha256'] == FULL_RECEIPT
    assert record['source_full_manifest_sha256'] == FULL_MANIFEST
    assert record['runtime_version'] == '26.5' and record['runtime_build'] == '23F77'
    entry = record['entry']
    assert entry['path'] == 'Contents/Resources/RuntimeRoot/' + RELATIVE
    assert entry['type'] == 'file' and entry['size'] == SIZE and entry['sha256'] == SHA256
    assert entry['mode'] == 0o100755
    source = directory / NAME
    assert not source.is_symlink() and source.is_file()
    assert source.stat().st_size == SIZE and sha(source) == SHA256
    assert {p.name for p in directory.iterdir()} == {NAME, 'receipt.json'}
    return {'directory': str(directory), 'receipt_sha256': digest, 'file': str(source),
            'sha256': SHA256, 'bytes': SIZE, 'install_relative': RELATIVE,
            'source_full_receipt_sha256': FULL_RECEIPT, 'source_full_manifest_sha256': FULL_MANIFEST}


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
                scope='One genuine receipt/hash-bound runtime image; all other image admission unchanged; historical inputs untouched.')


def after(record):
    verify(record['directory'], record['receipt_sha256'])
    assert sha(record['installed']) == SHA256
    return dict(record, source_and_installed_unchanged_after=True)
