#!/usr/bin/env python3
"""Offline execution of the production prefix-temp block, without guest binaries."""
import ast
import os
from pathlib import Path
import shutil
import tempfile
from types import SimpleNamespace
import unittest

SOURCE = Path(__file__).resolve().parents[4] / 'runtime/demoapp-launch/run.py'
TREE = ast.parse(SOURCE.read_text())
BLOCK = next(n for n in ast.walk(TREE) if isinstance(n, ast.If)
             and ast.unparse(n.test).startswith('not args.no_prefix_tmp and'))
CODE = compile(ast.Module(body=[BLOCK], type_ignores=[]), str(SOURCE), 'exec')


class TempOrdering(unittest.TestCase):
    def initialize(self, prefix, disabled=False, switch='1'):
        record = {}
        exec(CODE, dict(Path=Path, os=os, prefix=str(prefix), record=record,
                       args=SimpleNamespace(no_prefix_tmp=disabled), fl_switch=lambda _: switch))
        return record

    def test_app_cleanup_cannot_remove_device_fallback(self):
        with tempfile.TemporaryDirectory() as directory:
            prefix = Path(directory)
            record = self.initialize(prefix)
            home = prefix / 'Users/runner'
            (home / 'tmp').mkdir(parents=True)
            (home / 'Documents').mkdir()
            (home / 'Documents/keep').write_text('saved state')
            shutil.rmtree(home / 'tmp')
            fallback = prefix / 'var/tmp'
            self.assertTrue(fallback.is_dir(), 'daemon fallback absent after app clears TMPDIR')
            self.assertEqual(fallback.stat().st_mode & 0o7777, 0o1777)
            self.assertEqual(fallback.stat().st_uid, os.getuid())
            self.assertEqual(fallback.stat().st_gid, os.getgid())
            (fallback / 'probe').write_text('writable')
            self.assertEqual((home / 'Documents/keep').read_text(), 'saved state')
            self.assertEqual(record['prefix_tmp']['fallback'], '/var/tmp')
            self.assertEqual((prefix / 'tmp').resolve(), prefix / 'private/tmp')
            self.initialize(prefix)
            self.assertEqual((fallback / 'probe').read_text(), 'writable')

    def test_existing_kill_switches(self):
        for disabled, switch in ((True, '1'), (False, '0')):
            with tempfile.TemporaryDirectory() as directory:
                prefix = Path(directory)
                self.assertEqual(self.initialize(prefix, disabled, switch), {})
                self.assertEqual(list(prefix.iterdir()), [])

    def test_before_guest_admission_and_outside_home_seed(self):
        # In main(), the block runs before the device home is made and before the generation loop (_generations), which starts
        # the device host and the servers. The other way into _generations, a runner the parked Go worker execs back
        # (runner_resume_main), goes on with a run whose prefix this block already set up.
        main = next(n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name == 'main')
        self.assertTrue(main.lineno < BLOCK.lineno <= main.end_lineno, 'the prefix-temp block is not in main()')
        calls = [n for n in ast.walk(main) if isinstance(n, ast.Call)]
        loop = [n for n in calls if isinstance(n.func, ast.Name) and n.func.id == '_generations']
        self.assertTrue(loop, 'main() no longer calls _generations')
        self.assertTrue(all(BLOCK.end_lineno < n.lineno for n in loop))
        starts = [n for n in calls if isinstance(n.func, ast.Name) and n.func.id == 'device_host_start']
        servers = [n for n in calls if isinstance(n.func, ast.Attribute) and n.func.attr == 'Server']
        self.assertTrue(all(BLOCK.end_lineno < n.lineno for n in starts + servers))
        generations = next(n for n in TREE.body if isinstance(n, ast.FunctionDef) and n.name == '_generations')
        self.assertTrue(any(isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == 'device_host_start'
                            for n in ast.walk(generations)), 'the device host no longer starts in _generations')
        home = [n for n in calls if isinstance(n.func, ast.Attribute) and n.func.attr == 'mkdir'
                and 'Users/runner' in ast.unparse(n.func.value)]
        self.assertTrue(home, 'main() no longer makes the device home')
        self.assertLess(BLOCK.end_lineno, min(n.lineno for n in home))

if __name__ == '__main__':
    unittest.main()
