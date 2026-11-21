"""lab 3 v163: relaunch requests live in the run's host-owned control folder R/control/<run name>/ (0700, outside every guest
write root); a request the device writes into its run folder is never taken. run.py needs the lab runtime to import, so its
control-folder functions are taken from the source."""

import ast
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[4]
NAMES = ('CONTROL_NAME', 'control_dir_create', 'relaunch_take')


def runner_defs(out_root):
    src = (ROOT / 'runtime/demoapp-launch/run.py').read_text()
    tree = ast.parse(src)
    keep = [n for n in tree.body if (isinstance(n, ast.FunctionDef) and n.name in NAMES) or
            (isinstance(n, ast.Assign) and any(getattr(t, 'id', None) in NAMES for t in n.targets))]
    ns = {'os': os, 're': re, 'stat': stat, 'shutil': shutil, 'json': json, 'time': time, 'Path': Path,
          'workspace': type('W', (), {'output_root': staticmethod(lambda: out_root)})}
    exec(compile(ast.Module(body=keep, type_ignores=[]), 'run.py', 'exec'), ns)
    return ns


class ControlDir(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.r = Path(tmp.name)
        self.run = self.r / 'demoapp-launch/r/20261120T150000Z-abcd'
        self.run.mkdir(parents=True)
        self.ns = runner_defs(self.r)

    def test_folder_is_private_and_outside_the_run(self):
        ctl = self.ns['control_dir_create'](self.run)
        self.assertEqual(ctl, self.r / 'control' / self.run.name)
        self.assertEqual(stat.S_IMODE(ctl.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((self.r / 'control').stat().st_mode), 0o700)
        for guest_root in ('tmp', 'demoapp-launch', 'arm-dnssd'):
            self.assertFalse(ctl.is_relative_to(self.r / guest_root))

    def test_a_request_in_the_run_folder_is_not_taken(self):
        ctl = self.ns['control_dir_create'](self.run)
        (self.run / 'frostline-relaunch-2.req').write_text(json.dumps({'clear_state': True}))
        self.assertIsNone(self.ns['relaunch_take'](ctl))
        self.assertTrue((self.run / 'frostline-relaunch-2.req').exists())
        (ctl / 'frostline-relaunch-2.req').write_text(json.dumps({'generation': 2}))
        got = self.ns['relaunch_take'](ctl)
        self.assertEqual((got['request'], got['body']), ('frostline-relaunch-2.req', {'generation': 2}))
        self.assertTrue((ctl / 'frostline-relaunch-2.taken').exists())
        self.assertIsNone(self.ns['relaunch_take'](ctl))

    def test_a_control_root_that_is_a_link_or_shared_is_refused(self):
        elsewhere = self.r / 'tmp/elsewhere'
        elsewhere.mkdir(parents=True, mode=0o700)
        (self.r / 'control').symlink_to(elsewhere)
        with self.assertRaises(RuntimeError):
            self.ns['control_dir_create'](self.run)
        self.assertEqual(list(elsewhere.iterdir()), [])
        (self.r / 'control').unlink()
        (self.r / 'control').mkdir(mode=0o755)
        os.chmod(self.r / 'control', 0o755)
        with self.assertRaises(RuntimeError):
            self.ns['control_dir_create'](self.run)

    def test_folders_of_removed_runs_are_pruned(self):
        gone = self.r / 'control/20261119T000000Z-0000'
        gone.mkdir(parents=True, mode=0o700)
        os.chmod(self.r / 'control', 0o700)
        keep = self.r / 'control/notes'
        keep.mkdir()
        self.ns['control_dir_create'](self.run)
        self.assertFalse(gone.exists())
        self.assertTrue(keep.exists())


if __name__ == '__main__':
    unittest.main()
