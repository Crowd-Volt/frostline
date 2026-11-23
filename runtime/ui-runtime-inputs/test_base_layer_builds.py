"""lab 3 v190: base_layer.py seals and verifies any runtime build pinned in MANIFESTS (version as data), selects the row by
the manifest's own digest, keeps 23F77 receipts byte-identical (the `checks` text), and refuses an unpinned manifest or a
receipt whose build/version/manifest triple is not a pinned row. Synthetic files only.
Run with PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s runtime/ui-runtime-inputs -p 'test_base_layer_builds.py'."""
import hashlib
import importlib.util
import json
import lzma
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest import mock

spec = importlib.util.spec_from_file_location('base_layer_v190', Path(__file__).with_name('base_layer.py'))
bl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bl)
PRE = bl.MANIFEST_PREFIX


def tree_and_manifest(root, files, links):
    rows = [{'path': PRE + 'usr', 'type': 'dir', 'mode': 0o40755}]
    for rel, data in files.items():
        p = root / 'RuntimeRoot' / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        rows.append({'path': PRE + rel, 'type': 'file', 'mode': 0o100644, 'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()})
    for rel, target in links.items():
        os.symlink(target, root / 'RuntimeRoot' / rel)
        rows.append({'path': PRE + rel, 'type': 'symlink', 'mode': 0o120777, 'target': target})
    raw = ''.join(json.dumps(r, sort_keys=True) + '\n' for r in sorted(rows, key=lambda r: r['path'])).encode()
    return raw


class Builds(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        for dp, dn, fn in os.walk(self.root):
            for n in dn:
                p = os.path.join(dp, n)
                if not os.path.islink(p):
                    os.chmod(p, 0o755)
        self.tmp.cleanup()

    def seal(self, build, version, target='/System/Library/Frameworks/X.framework'):
        layer = self.root / ('layer-' + build)
        (layer / 'RuntimeRoot').mkdir(parents=True)
        raw = tree_and_manifest(layer, {'usr/a.dylib': b'abc'}, {'usr/x': target})
        manifest = self.root / ('m-%s.jsonl.xz' % build)
        manifest.write_bytes(lzma.compress(raw))
        pins = dict(bl.MANIFESTS, **{build: (version, hashlib.sha256(raw).hexdigest())})
        with mock.patch.object(bl, 'MANIFESTS', pins):
            digest, record = bl.make(layer, manifest, label='t')
            bl.verify(layer, digest)
        return layer, digest, record, pins

    def test_second_build_is_sealed_with_its_own_identity(self):
        layer, digest, record, pins = self.seal('24B8117', '27.2')
        self.assertEqual((record['runtime_build'], record['runtime_version']), ('24B8117', '27.2'))
        self.assertEqual(record['source_full_manifest_sha256'], pins['24B8117'][1])
        self.assertIn('pinned 24B8117 manifest', record['checks'])
        self.assertEqual(stat.S_IMODE((layer / 'RuntimeRoot').lstat().st_mode), 0o555)
        with self.assertRaises(AssertionError):   # the same receipt without its row is refused
            bl.verify(layer, digest)

    def test_unpinned_manifest_is_refused(self):
        layer = self.root / 'layer-x'
        (layer / 'RuntimeRoot').mkdir(parents=True)
        manifest = self.root / 'm-x.jsonl.xz'
        manifest.write_bytes(lzma.compress(tree_and_manifest(layer, {'usr/a.dylib': b'abc'}, {})))
        with self.assertRaises(AssertionError):
            bl.make(layer, manifest)

    def test_23F77_receipt_text_is_unchanged(self):
        self.assertEqual(bl.FULL_MANIFEST, '0bd90aa92eb39b568660ac9878b064740f8d26c52a7b67590e4e3a811880bcb9')
        self.assertEqual(bl.MANIFESTS['23F77'], ('26.5', bl.FULL_MANIFEST))
        self.assertEqual(bl.checks_text('23F77'),
                         'every entry is in the pinned 23F77 manifest with the same type; files match its size and sha256; '
                         'symlinks match its target text; parents present; tree made read-only before the stat digest')

    def test_link_target_is_part_of_the_pin(self):
        layer, digest, record, pins = self.seal('24B8117', '27.2')
        with mock.patch.object(bl, 'MANIFESTS', pins):
            self.assertEqual(bl.verify(layer, digest, deep=True)['entries']['usr/x'], ('l', '/System/Library/Frameworks/X.framework'))


if __name__ == '__main__':
    unittest.main()
