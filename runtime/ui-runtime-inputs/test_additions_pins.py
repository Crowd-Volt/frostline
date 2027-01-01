"""lab 3 v189: additions.py pins are data per runtime build (RUNTIME_PINS). A receipt is checked against its own build's row;
a build without a row, or a receipt whose fields differ from its row, is refused; 23F77 keeps its old constants."""
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

spec = importlib.util.spec_from_file_location('additions_under_test', Path(__file__).resolve().parent / 'additions.py')
A = importlib.util.module_from_spec(spec)
spec.loader.exec_module(A)


def record(build):
    pins = A.RUNTIME_PINS[build]
    return {k: pins[k] for k in ('runtime_version', 'source_full_receipt_sha256', 'source_full_manifest_sha256',
                                 'trampolines_receipt_sha256')} | {'runtime_build': build}


class Pins(unittest.TestCase):
    def test_23f77_row_is_the_old_constants(self):
        row = A.runtime_pins(record('23F77'))
        self.assertEqual((row['sha256'], row['size']), (A.SHA256, A.SIZE))
        self.assertEqual(row['source_full_receipt_sha256'], A.FULL_RECEIPT)
        self.assertEqual(row['trampolines_receipt_sha256'], A.TRAMPOLINES_RECEIPT)

    def test_27_2_row(self):
        row = A.runtime_pins(record('24B8117'))
        self.assertEqual(row['runtime_version'], '27.2')
        self.assertIsNone(row['source_full_receipt_sha256'])

    def test_unknown_build_refused(self):
        r = record('23F77')
        r['runtime_build'] = '99Z1'
        with self.assertRaises(AssertionError):
            A.runtime_pins(r)

    def test_mismatched_fields_refused(self):
        r = record('24B8117')
        r['runtime_version'] = '26.5'
        with self.assertRaises(AssertionError):
            A.runtime_pins(r)
        r = record('23F77')
        r['source_full_manifest_sha256'] = '0' * 64
        with self.assertRaises(AssertionError):
            A.runtime_pins(r)


class Tree(unittest.TestCase):
    """verify() of a whole input folder: every file of the receipt with its bytes, and nothing besides"""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name).resolve() / 'input'
        (self.dir / 'resources').mkdir(parents=True)
        image = b'image'
        (self.dir / A.NAME).write_bytes(image)
        digest = lambda data: hashlib.sha256(data).hexdigest()   # noqa: E731
        pins = {'sha256': digest(image), 'size': len(image), 'source_full_receipt_sha256': 'r', 'source_full_manifest_sha256': 'm'}
        patch = mock.patch.object(A, 'runtime_pins', lambda record: pins)
        patch.start()
        self.addCleanup(patch.stop)
        rows = []
        for i in range(300):
            relative = 'Library/%d/deep/file %d' % (i % 7, i)
            file = self.dir / 'resources' / relative
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(b'%d' % i)
            rows.append({'relative': relative, 'size': len(b'%d' % i), 'sha256': digest(b'%d' % i), 'origin': 'o'})
        self.file = self.dir / 'resources/Library/3/deep/file 3'
        self.write(rows)

    def write(self, rows):
        text = json.dumps({'kind': A.KIND, 'runtime_build': 'b', 'resources': rows, 'entry': {
            'path': 'Contents/Resources/RuntimeRoot/' + A.RELATIVE, 'type': 'file', 'size': 5, 'mode': 0o100755, 'sha256': hashlib.sha256(b'image').hexdigest()}})
        (self.dir / 'receipt.json').write_text(text)
        self.rows, self.digest = rows, hashlib.sha256(text.encode()).hexdigest()

    def refused(self, why):
        with self.assertRaisesRegex(AssertionError, why):
            A.verify(self.dir, self.digest)

    def test_a_whole_folder_passes_and_costs_no_object_for_each_file(self):
        made = []

        class Counted(type(Path())):
            def __init__(self, *a):
                made.append(a)
                super().__init__(*a)
        with mock.patch.object(A, 'Path', Counted):
            record = A.verify(self.dir, self.digest)
        self.assertEqual((len(record['resources']), record['resources'][3]['source']), (300, str(self.file)))
        self.assertLess(len(made), 50)   # 6,800 before: with 800 files 60 ms of each boot of a phone

    def test_a_start_reads_the_files_once(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location('additions_verdicts', Path(A.__file__).with_name('verdicts.py'))
        V = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(V)
        folder = self.dir.parent / 'store'
        folder.mkdir(mode=0o700)
        read = []
        real = A.sha

        def start():   # the store read anew and written at the end, as a start does; how many files were hashed
            store = V.Store(folder, [])
            self.assertTrue(store.enabled, store.reason)
            del read[:]
            try:
                return A.verify_kept(self.dir, self.digest, store), len(read)
            finally:
                store.flush()
        with mock.patch.object(A, 'sha', lambda p: read.append(p) or real(p)), mock.patch.object(V, 'RACY_S', -1), \
                mock.patch.object(V, 'LOCAL_FS', frozenset(V._mount_types().values())):
            whole = A.verify(self.dir, self.digest)
            first, again = start(), start()
            self.assertEqual((first[0], again[0]), (whole, whole))
            self.assertEqual((first[1], again[1]), (303, 3))   # its own code, the receipt and the library stay
            self.file.chmod(0o444)   # any change: all of them, once
            self.assertEqual([start()[1], start()[1]], [303, 3])
            with mock.patch.object(A, 'RUNTIME_PINS', {'other': {}}):
                self.assertEqual(start()[1], 303)
            self.assertEqual(start()[1], 303)
            self.file.chmod(0o644)
            self.file.write_bytes(b'4')
            for _ in range(2):   # a tree that is refused is not kept
                with self.assertRaisesRegex(AssertionError, 'resource bytes changed'):
                    start()
            self.file.write_bytes(b'3')
            self.assertEqual([start()[1], start()[1]], [303, 3])
            (self.dir / 'resources/more').write_bytes(b'')
            with self.assertRaisesRegex(AssertionError, 'inventory changed'):
                start()
            (self.dir / 'resources/more').unlink()
            self.assertEqual(start()[1], 303)
            (self.dir / 'receipt.json').write_text('{}')
            with self.assertRaisesRegex(AssertionError, 'receipt differs'):
                start()

    def test_changed_bytes(self):
        self.file.write_bytes(b'4')
        self.refused('resource bytes changed: Library/3/deep/file 3')

    def test_a_file_that_is_gone_or_a_link(self):
        self.file.unlink()
        self.refused('resource missing: Library/3/deep/file 3')
        self.file.symlink_to(self.dir / 'resources/Library/4/deep/file 4')
        self.refused('resource missing: Library/3/deep/file 3')

    def test_something_besides(self):
        more = self.dir / 'resources/Library/3/more'
        more.write_bytes(b'')
        self.refused('inventory changed')
        more.unlink()
        more.symlink_to('deep')
        self.refused('not a plain file or directory: resources/Library/3/more')
        more.unlink()
        more.mkdir()
        self.refused('inventory changed')

    def test_a_name_that_leaves_the_folder(self):
        self.write([dict(self.rows[0], relative='Library/../../x')])
        self.refused('resource path escapes')


if __name__ == '__main__':
    unittest.main()
