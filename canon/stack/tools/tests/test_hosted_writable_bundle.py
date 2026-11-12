"""Exercise the exact hosted-run generator substitution with hard-linked products."""
import ast
import hashlib
import os
from pathlib import Path
import sqlite3
import subprocess
import tempfile
import textwrap
import unittest

GENERATOR = Path(__file__).resolve().parents[2] / 'runner/gen_xct49.py'


class WritableBundle(unittest.TestCase):
    def test_sqlite_migration_never_changes_product_or_host(self):
        tree = ast.parse(GENERATOR.read_text())
        subs = ast.literal_eval(next(node.value for node in tree.body if isinstance(node, ast.Assign)
                                    and any(isinstance(t, ast.Name) and t.id == 'SUBS' for t in node.targets)))
        code = next(after for before, after in subs if 'test_source =' in after)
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
                ctx = dict(Path=Path, os=os, subprocess=subprocess, app=app, prefix=prefix, record={},
                           XCT={'mode': 'hosted', 'child_env': {'XCTestBundlePath': '@APP@/PlugIns/' + bundle_name}})
                exec(textwrap.dedent(code), ctx)
                copied = prefix / 'frostline-tests' / bundle_name / original.name
                self.assertNotEqual(original.stat().st_ino, copied.stat().st_ino)
                with sqlite3.connect(copied) as db:
                    db.execute('alter table old_schema add column migrated integer')
                self.assertEqual(hashlib.sha256(original.read_bytes()).digest(), digest)
                self.assertEqual(original.stat().st_mode & 0o777, 0o444)
                self.assertEqual((app / 'App').read_bytes(), b'host')
                self.assertFalse((prefix / 'frostline-tests' / 'App').exists())
