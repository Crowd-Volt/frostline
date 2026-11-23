"""lab 3 v189: additions.py pins are data per runtime build (RUNTIME_PINS). A receipt is checked against its own build's row;
a build without a row, or a receipt whose fields differ from its row, is refused; 23F77 keeps its old constants."""
import importlib.util
from pathlib import Path
import unittest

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


if __name__ == '__main__':
    unittest.main()
