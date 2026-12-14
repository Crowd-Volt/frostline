"""lab 3 v163: relaunch requests live in the run's host-owned control folder R/control/<run name>/ (0700, outside every guest
write root); a request the device writes into its run folder is never taken. Each device keeps its own run folders: launch.py
(prepare_run) makes the run folder and the control folder on the host before the device's tree starts, and the runner
(run_folders_check) only checks them. Both modules are loaded without launch infrastructure."""

import importlib.util
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[4]
spec = importlib.util.spec_from_file_location('provider_runner', ROOT / 'runtime/demoapp-launch/run.py')
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)
spec = importlib.util.spec_from_file_location('launch_under_test', Path(__file__).resolve().parent.parent / 'launch.py')
launch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(launch)


class ControlDir(unittest.TestCase):
    def setUp(self):
        old = os.umask(0o022)   # launch.py runs with the caller's umask, not the runner's 077
        self.addCleanup(os.umask, old)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.r = Path(tmp.name)
        os.chmod(self.r, 0o700)

    def prepared(self):
        return runner.run_folders_check(self.r, launch.prepare_run(self.r))

    def test_the_host_names_and_makes_the_folders(self):
        name = launch.prepare_run(self.r)
        self.assertRegex(name, r'^\d{8}T\d{6}Z-[0-9a-f]{4}$')
        self.assertTrue(runner.RUN_NAME.fullmatch(name))
        for folder in ('demoapp-launch', 'demoapp-launch/r', 'demoapp-launch/r/' + name, 'control', 'control/' + name):
            st = os.lstat(self.r / folder)
            self.assertEqual((stat.S_ISDIR(st.st_mode), stat.S_IMODE(st.st_mode)), (True, 0o700), folder)
        run, ctl = runner.run_folders_check(self.r, name)
        self.assertEqual((run, ctl), (self.r / 'demoapp-launch/r' / name, self.r / 'control' / name))
        for guest_root in ('tmp', 'demoapp-launch', 'arm-dnssd'):
            self.assertFalse(ctl.is_relative_to(self.r / guest_root))
        self.assertNotEqual(launch.prepare_run(self.r), name)

    def test_the_host_makes_the_dns_sd_output(self):
        name = launch.prepare_run(self.r)
        out = self.r / 'arm-dnssd/runs' / name
        st = os.lstat(out)
        self.assertEqual((st.st_mode, list(out.iterdir())), (stat.S_IFDIR | 0o700, []))
        self.assertEqual(stat.S_IMODE(os.lstat(self.r / 'arm-dnssd/runs').st_mode), 0o700)
        got, identity = runner.dns_output_check(self.r, name)
        self.assertEqual((got, identity['inode'], identity['mode']), (out, st.st_ino, st.st_mode))

    def test_the_runner_takes_only_a_host_made_fresh_run(self):
        with self.assertRaises(SystemExit):
            runner.run_folders_check(self.r, None)   # no --run-name: the runner never names a run itself
        with self.assertRaises(SystemExit):
            runner.run_folders_check(self.r, '../control')
        with self.assertRaises(RuntimeError):
            runner.run_folders_check(self.r, '20261120T150000Z-abcd')   # nothing made on the host
        name = launch.prepare_run(self.r)
        (self.r / 'demoapp-launch/r' / name / 'runner.lock').write_text('')
        with self.assertRaisesRegex(RuntimeError, 'not fresh'):
            runner.run_folders_check(self.r, name)
        name = launch.prepare_run(self.r)
        os.rmdir(self.r / 'control' / name)
        (self.r / 'control' / name).symlink_to(self.r / 'demoapp-launch/r' / name)
        with self.assertRaises(RuntimeError):
            runner.run_folders_check(self.r, name)
        name = launch.prepare_run(self.r)
        os.chmod(self.r / 'control' / name, 0o755)
        with self.assertRaises(RuntimeError):
            runner.run_folders_check(self.r, name)

    def test_a_request_in_the_run_folder_is_not_taken(self):
        run, ctl = self.prepared()
        (run / 'frostline-relaunch-2.req').write_text(json.dumps({'clear_state': True}))
        self.assertIsNone(runner.relaunch_take(ctl))
        self.assertTrue((run / 'frostline-relaunch-2.req').exists())
        (ctl / 'frostline-relaunch-2.req').write_text(json.dumps({'generation': 2}))
        got = runner.relaunch_take(ctl)
        self.assertEqual((got['request'], got['body']), ('frostline-relaunch-2.req', {'generation': 2}))
        self.assertTrue((ctl / 'frostline-relaunch-2.taken').exists())
        self.assertIsNone(runner.relaunch_take(ctl))

    def test_a_control_root_that_is_a_link_or_shared_is_refused(self):
        elsewhere = self.r / 'tmp/elsewhere'
        elsewhere.mkdir(parents=True, mode=0o700)
        (self.r / 'control').symlink_to(elsewhere)
        with self.assertRaises(SystemExit):
            launch.prepare_run(self.r)
        self.assertEqual(list(elsewhere.iterdir()), [])
        (self.r / 'control').unlink()
        (self.r / 'control').mkdir(mode=0o755)
        os.chmod(self.r / 'control', 0o755)
        with self.assertRaises(SystemExit):
            launch.prepare_run(self.r)

    def test_a_chain_is_restarted_unasked_only_while_its_relaunch_still_waits(self):
        _, ctl = self.prepared()
        due = runner.relaunch_retry_due
        self.assertTrue(due(ctl, 2, 'frostline-relaunch-2.req', 5.0, 600.0))
        self.assertFalse(due(ctl, 1, None, 5.0, 600.0))          # `up`'s own launch is not a relaunch
        self.assertFalse(due(ctl, 3, 'auto-retry', 5.0, 600.0))  # once
        self.assertFalse(due(ctl, 2, 'r', 91.0, 600.0))
        self.assertFalse(due(ctl, 2, 'r', 5.0, 100.0))
        (ctl / 'relaunch-over.g2').write_text('{}')              # the call ended: its generation is on the record
        self.assertFalse(due(ctl, 2, 'r', 5.0, 600.0))
        self.assertTrue(due(ctl, 3, 'r', 5.0, 600.0))            # the next relaunch waits again

    def test_folders_of_removed_runs_are_pruned_on_the_host(self):
        gone = self.r / 'control/20261119T000000Z-0000'
        gone.mkdir(parents=True, mode=0o700)
        os.chmod(self.r / 'control', 0o700)
        keep = self.r / 'control/notes'
        keep.mkdir()
        live = launch.prepare_run(self.r)
        launch.prepare_run(self.r)
        self.assertFalse(gone.exists())
        self.assertTrue(keep.exists())
        self.assertTrue((self.r / 'control' / live).is_dir())   # its run folder is there

    def test_the_runner_never_lists_or_makes_shared_folders(self):
        src = (ROOT / 'runtime/demoapp-launch/run.py').read_text()
        self.assertNotIn('def control_dir_create', src)
        self.assertNotIn("os.listdir(base)", src)
        self.assertNotIn("time.strftime('%Y%m%dT%H%M%SZ', time.gmtime()) + '-' + secrets.token_hex(2)", src)
        launch_src = (Path(__file__).resolve().parent.parent / 'launch.py').read_text()
        self.assertIn("run_name = prepare_run(FL_STATE)\n    flags += ['--run-name', run_name]", launch_src)


if __name__ == '__main__':
    unittest.main()
