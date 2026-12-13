"""lab 3 v193: the runner's warm-pool standby. The claim request is taken
from the host-owned control folder once (renamed to .taken), never from the run folder; a second request is never read; the
claimed app's data store must be STATE/appdata/<device>/<bundle id>; the wait ends on the claim, a teardown or the bound."""

import importlib.util
import json
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[4]
spec = importlib.util.spec_from_file_location('provider_runner_standby', ROOT / 'runtime/demoapp-launch/run.py')
runner = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)
lspec = importlib.util.spec_from_file_location('launch_standby', Path(__file__).resolve().parent.parent / 'launch.py')
launch = importlib.util.module_from_spec(lspec)
lspec.loader.exec_module(launch)


class FakeDevice:
    pid, returncode = 1, None

    def poll(self):
        return self.returncode


class Standby(unittest.TestCase):
    def setUp(self):
        old = os.umask(0o022)
        self.addCleanup(os.umask, old)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.r = Path(tmp.name)
        self.run = self.r / 'demoapp-launch/r/20261122T150000Z-abcd'
        self.run.mkdir(parents=True)
        self.ctl = self.r / 'control' / self.run.name
        self.ctl.mkdir(parents=True)
        os.chmod(self.ctl, 0o700)

    def write(self, name, body):
        # as control_write does: a reader woken by the create must never see an empty file (lab 3 v197: the wait test read
        # one when the box was busy, RERUN-PASSED in pr_check)
        tmp = self.ctl / ('.' + name + '.tmp')
        tmp.write_text(json.dumps(body))
        os.replace(tmp, self.ctl / name)

    def test_claim_is_taken_once(self):
        self.write(runner.STANDBY_CLAIM, {'app': '/x/A.app'})
        first = runner.standby_claim_take(self.ctl)
        self.assertEqual(first['body'], {'app': '/x/A.app'})
        self.assertFalse((self.ctl / runner.STANDBY_CLAIM).exists())
        self.assertTrue((self.ctl / 'frostline-claim.taken').exists())
        self.assertIsNone(runner.standby_claim_take(self.ctl))

    def test_claim_in_run_folder_is_never_taken(self):
        (self.run / runner.STANDBY_CLAIM).write_text('{}')
        self.assertIsNone(runner.standby_claim_take(self.ctl))

    def test_a_broken_claim_body_is_empty(self):
        (self.ctl / runner.STANDBY_CLAIM).write_text('[1, 2]')
        self.assertEqual(runner.standby_claim_take(self.ctl)['body'], {})

    def test_wait_returns_teardown_bound_and_claim(self):
        dead = threading.Event()
        (self.ctl / 'teardown').write_text('')
        self.assertEqual(runner.standby_wait(self.ctl, FakeDevice(), 5, dead, None), (None, 'teardown'))
        (self.ctl / 'teardown').unlink()
        self.assertEqual(runner.standby_wait(self.ctl, FakeDevice(), 0, dead, None), (None, 'bound'))
        dev = FakeDevice()
        dev.returncode = 9
        self.assertEqual(runner.standby_wait(self.ctl, dev, 5, dead, None)[1], 'device host exited (9)')
        dead.set()
        self.assertEqual(runner.standby_wait(self.ctl, FakeDevice(), 5, dead, None), (None, 'darlingserver died'))

    def test_wait_wakes_on_the_claim(self):
        watch = runner._load_watch_module()
        self.assertIsNotNone(watch)
        threading.Timer(0.3, lambda: self.write(runner.STANDBY_CLAIM, {'app': '/y/B.app'})).start()
        t0 = time.monotonic()
        claim, why = runner.standby_wait(self.ctl, FakeDevice(), 30, threading.Event(), watch)
        self.assertEqual(why, 'claimed')
        self.assertEqual(claim['body']['app'], '/y/B.app')
        self.assertLess(time.monotonic() - t0, 5)

    def test_claim_after_lookup_keeps_its_wakeup(self) -> None:
        watch = runner._load_watch_module()
        self.assertIsNotNone(watch)
        take, poll = runner.standby_claim_take, watch.poll_fds
        body = {'app': '/y/late.app'}

        def insert_after_miss(control: Path) -> dict | None:
            claim = take(control)
            if claim is None:
                self.write(runner.STANDBY_CLAIM, body)
            return claim

        def require_event(fds: list[int], _timeout: float) -> list[int]:
            ready = poll(fds, 0)
            self.assertTrue(ready, 'the claim event was drained after the lookup')
            return ready

        with (mock.patch.object(runner, 'standby_claim_take', side_effect=insert_after_miss),
              mock.patch.object(watch, 'poll_fds', side_effect=require_event)):
            claim, why = runner.standby_wait(self.ctl, FakeDevice(), 30, threading.Event(), watch)
        self.assertEqual(why, 'claimed')
        self.assertEqual(claim['body'], body)

    def test_store_must_be_this_state_and_bundle(self):
        good = self.r / 'appdata/d1/com.example.app'
        self.assertTrue(runner.standby_store_ok(good, 'com.example.app', self.r))
        good.mkdir(parents=True)
        self.assertTrue(runner.standby_store_ok(good, 'com.example.app', self.r))
        # `up --device auto` claims a slot's standby with the data of `default`: another data folder than the slot's own
        self.assertTrue(runner.standby_store_ok(self.r / 'appdata/default/com.example.app', 'com.example.app', self.r))
        self.assertFalse(runner.standby_store_ok(good, 'com.other.app', self.r))
        self.assertFalse(runner.standby_store_ok(self.r / 'elsewhere/d1/com.example.app', 'com.example.app', self.r))
        self.assertFalse(runner.standby_store_ok(self.r / 'appdata/com.example.app', 'com.example.app', self.r))
        link = self.r / 'appdata/d1/com.link.app'
        os.symlink(self.r / 'elsewhere', link)
        self.assertFalse(runner.standby_store_ok(link, 'com.link.app', self.r))


class Token(unittest.TestCase):
    def test_standby_is_a_token_that_needs_the_device_host(self):
        self.assertIn('standby', launch.ACCEPTED_TOKENS)
        src = (Path(__file__).resolve().parent.parent / 'launch.py').read_text()
        self.assertIn("flags += ['--standby-claim']", src)
        self.assertIn("assert 'device' in tokens and 'norelaunch' not in tokens", src)


if __name__ == '__main__':
    unittest.main()
