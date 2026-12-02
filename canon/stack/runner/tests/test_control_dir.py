"""lab 3 v163: relaunch requests live in the run's host-owned control folder R/control/<run name>/ (0700, outside every guest
write root); a request the device writes into its run folder is never taken. The provider is loaded without launch infrastructure."""

import importlib.util
import json
import os
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[4]
spec = importlib.util.spec_from_file_location('provider_runner', ROOT / 'runtime/demoapp-launch/run.py')
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)


class ControlDir(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.r = Path(tmp.name)
        self.run = self.r / 'demoapp-launch/r/20261120T150000Z-abcd'
        self.run.mkdir(parents=True)
        self.workspace = SimpleNamespace(output_root=lambda: self.r)

    def test_folder_is_private_and_outside_the_run(self):
        ctl = runner.control_dir_create(self.run, self.workspace)
        self.assertEqual(ctl, self.r / 'control' / self.run.name)
        self.assertEqual(stat.S_IMODE(ctl.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((self.r / 'control').stat().st_mode), 0o700)
        for guest_root in ('tmp', 'demoapp-launch', 'arm-dnssd'):
            self.assertFalse(ctl.is_relative_to(self.r / guest_root))

    def test_a_request_in_the_run_folder_is_not_taken(self):
        ctl = runner.control_dir_create(self.run, self.workspace)
        (self.run / 'frostline-relaunch-2.req').write_text(json.dumps({'clear_state': True}))
        self.assertIsNone(runner.relaunch_take(ctl))
        self.assertTrue((self.run / 'frostline-relaunch-2.req').exists())
        (ctl / 'frostline-relaunch-2.req').write_text(json.dumps({'generation': 2}))
        got = runner.relaunch_take(ctl)
        self.assertEqual((got['request'], got['body']), ('frostline-relaunch-2.req', {'generation': 2}))
        self.assertTrue((ctl / 'frostline-relaunch-2.taken').exists())
        self.assertIsNone(runner.relaunch_take(ctl))

    def test_a_control_root_that_is_a_link_or_shared_is_refused(self):
        elsewhere = self.r / 'tmp/elsewhere'
        elsewhere.mkdir(parents=True, mode=0o700)
        (self.r / 'control').symlink_to(elsewhere)
        with self.assertRaises(RuntimeError):
            runner.control_dir_create(self.run, self.workspace)
        self.assertEqual(list(elsewhere.iterdir()), [])
        (self.r / 'control').unlink()
        (self.r / 'control').mkdir(mode=0o755)
        os.chmod(self.r / 'control', 0o755)
        with self.assertRaises(RuntimeError):
            runner.control_dir_create(self.run, self.workspace)

    def test_a_chain_is_restarted_unasked_only_while_its_relaunch_still_waits(self):
        ctl = runner.control_dir_create(self.run, self.workspace)
        due = runner.relaunch_retry_due
        self.assertTrue(due(ctl, 2, 'frostline-relaunch-2.req', 5.0, 600.0))
        self.assertFalse(due(ctl, 1, None, 5.0, 600.0))          # `up`'s own launch is not a relaunch
        self.assertFalse(due(ctl, 3, 'auto-retry', 5.0, 600.0))  # once
        self.assertFalse(due(ctl, 2, 'r', 91.0, 600.0))
        self.assertFalse(due(ctl, 2, 'r', 5.0, 100.0))
        (ctl / 'relaunch-over.g2').write_text('{}')              # the call ended: its generation is on the record
        self.assertFalse(due(ctl, 2, 'r', 5.0, 600.0))
        self.assertTrue(due(ctl, 3, 'r', 5.0, 600.0))            # the next relaunch waits again

    def test_folders_of_removed_runs_are_pruned(self):
        gone = self.r / 'control/20261119T000000Z-0000'
        gone.mkdir(parents=True, mode=0o700)
        os.chmod(self.r / 'control', 0o700)
        keep = self.r / 'control/notes'
        keep.mkdir()
        runner.control_dir_create(self.run, self.workspace)
        self.assertFalse(gone.exists())
        self.assertTrue(keep.exists())


if __name__ == '__main__':
    unittest.main()
