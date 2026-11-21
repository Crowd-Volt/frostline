"""Exercise the shared hosted-test bundle copy with hard-linked products."""
import importlib.util
import hashlib
import os
from pathlib import Path
import sqlite3
import tempfile
import unittest

from _names import RUNNER_PY

ROOT = Path(__file__).resolve().parents[4]
spec = importlib.util.spec_from_file_location('hosted_bundle_runner', ROOT / RUNNER_PY)
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


class WritableBundle(unittest.TestCase):
    def test_sqlite_migration_never_changes_product_or_host(self):
        for bundle_name in ('UnitTests.xctest', 'OtherTests.xctest'):
            with self.subTest(bundle=bundle_name), tempfile.TemporaryDirectory() as temp:
                root = Path(temp)
                products = root / 'products'; products.mkdir()
                original = products / 'database.sqlite'
                with sqlite3.connect(original) as db:
                    db.execute('create table old_schema(value)')
                original.chmod(0o444)
                digest = hashlib.sha256(original.read_bytes()).digest()
                app = root / 'App.app'; bundle = app / 'PlugIns' / bundle_name
                bundle.mkdir(parents=True)
                os.link(original, bundle / original.name)
                (app / 'App').write_bytes(b'host')
                prefix = root / 'device'; prefix.mkdir()
                xct = {'mode': 'hosted', 'child_env': {'XCTestBundlePath': '@APP@/PlugIns/' + bundle_name}}
                record = {}
                test_copy = runner.copy_hosted_test_bundle(app, prefix, xct, record)
                self.assertEqual(test_copy, prefix / 'frostline-tests' / bundle_name)
                self.assertEqual(record['xct_writable_bundle']['path'], str(test_copy))
                copied = test_copy / original.name
                self.assertNotEqual(original.stat().st_ino, copied.stat().st_ino)
                with sqlite3.connect(copied) as db:
                    db.execute('alter table old_schema add column migrated integer')
                self.assertEqual(hashlib.sha256(original.read_bytes()).digest(), digest)
                self.assertEqual(original.stat().st_mode & 0o777, 0o444)
                self.assertEqual((app / 'App').read_bytes(), b'host')
                self.assertFalse((prefix / 'frostline-tests' / 'App').exists())
