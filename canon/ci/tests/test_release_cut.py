"""release_cut.py, a release of the public repository from the signing box: what it refuses before anything is signed (the tag,
SHA256SUMS against the folder, one kit with one installer pinned to it and the sample, the kit's release claim against the
commit's series-at.json) and the signature check that runs before any upload. Nothing here talks to GitHub or the vault."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location('release_cut', HERE.parent / 'release_cut.py')
assert SPEC is not None and SPEC.loader is not None
R = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(R)
COMMIT = 'c' * 40


def kit_bytes(tree: dict) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w') as t:
        data = json.dumps({'darling_tree': tree}).encode()
        info = tarfile.TarInfo('./stack/core.json')
        info.size = len(data)
        t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class Assets(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.tree = {'release_series': True, 'series_release': '1.2.3', 'series_private_commit': COMMIT}
        kit = self.dir / 'frostline-kit-1.2.3.tar'
        kit.write_bytes(kit_bytes(self.tree))
        installer = self.dir / 'install-1.2.3.sh'
        installer.write_text('#!/bin/bash\nKIT_PIN_NAME=""\nKIT_PIN_SHA256=""\n')
        pin_kit = R.load('pin_kit_t', R.ROOT / 'canon/stack/kit/pin_kit.py')
        pin_kit.pin(installer, kit)
        (self.dir / 'frostline-sample-paritylab-1.2.3.tar.gz').write_bytes(b'sample')
        self.write_sums()

    def write_sums(self) -> None:
        rows = sorted(p for p in self.dir.iterdir() if p.name not in ('SHA256SUMS', R.SIGNATURE))
        (self.dir / 'SHA256SUMS').write_text(''.join('%s  %s\n' % (hashlib.sha256(p.read_bytes()).hexdigest(), p.name) for p in rows))

    def test_a_release_folder_passes(self) -> None:
        rows = R.read_sums(self.dir)
        self.assertEqual(R.kit_and_installer(self.dir, rows, '1.2.3'), 'frostline-kit-1.2.3.tar')
        tree = R.kit_claim(self.dir / 'frostline-kit-1.2.3.tar')
        self.assertIsNone(R.claim_refusal(tree, '1.2.3', {'release': '1.2.3', 'private_commit': COMMIT}))

    def test_a_tag_is_vxyz(self) -> None:
        self.assertEqual(R.release_of('v1.2.3'), '1.2.3')
        for bad in ('1.2.3', 'v1.2', 'alpha-1.2.3', 'v1.2.3-rc1'):
            with self.subTest(bad=bad), self.assertRaises(R.Refused):
                R.release_of(bad)

    def test_sums_must_be_the_folder(self) -> None:
        (self.dir / 'extra.txt').write_text('x')
        with self.assertRaises(R.Refused):
            R.read_sums(self.dir)
        self.write_sums()
        R.read_sums(self.dir)
        (self.dir / 'extra.txt').write_text('changed')
        with self.assertRaises(R.Refused):
            R.read_sums(self.dir)

    def test_an_installer_not_pinned_to_the_kit_or_no_sample_is_refused(self) -> None:
        (self.dir / 'install-1.2.3.sh').write_text('#!/bin/bash\nKIT_PIN_NAME=""\nKIT_PIN_SHA256=""\n')
        self.write_sums()
        with self.assertRaises(R.Refused):
            R.kit_and_installer(self.dir, R.read_sums(self.dir), '1.2.3')
        self.setUp()
        (self.dir / 'frostline-sample-paritylab-1.2.3.tar.gz').unlink()
        self.write_sums()
        with self.assertRaises(R.Refused):
            R.kit_and_installer(self.dir, R.read_sums(self.dir), '1.2.3')

    def test_the_claim_must_be_the_release_and_the_commit_s_series(self) -> None:
        at = {'release': '1.2.3', 'private_commit': COMMIT}
        for tree, at_ in ((dict(self.tree, release_series=False), at), (dict(self.tree, series_release='1.2.4'), at),
                          (self.tree, dict(at, private_commit='d' * 40)), (self.tree, dict(at, release='1.2.4'))):
            with self.subTest(tree=tree, at=at_):
                self.assertIsNotNone(R.claim_refusal(tree, '1.2.3', at_))


class Signature(unittest.TestCase):
    def test_only_a_signature_of_these_bytes_under_the_key_passes(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            key, pub, sums = Path(d) / 'k.pem', Path(d) / 'k.pub', Path(d) / 'SHA256SUMS'
            subprocess.run(['openssl', 'genpkey', '-algorithm', 'EC', '-pkeyopt', 'ec_paramgen_curve:P-256', '-out', str(key)],
                           check=True, capture_output=True)
            subprocess.run(['openssl', 'pkey', '-in', str(key), '-pubout', '-out', str(pub)], check=True, capture_output=True)
            sums.write_bytes(b'%s  a\n' % (b'0' * 64))
            sig = subprocess.run(['openssl', 'dgst', '-sha256', '-sign', str(key), str(sums)], check=True, capture_output=True).stdout
            R.check_signature(sums.read_bytes(), sig, pub)
            with self.assertRaises(R.Refused):
                R.check_signature(sums.read_bytes() + b'x', sig, pub)


if __name__ == '__main__':
    unittest.main()
