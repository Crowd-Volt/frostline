"""lab 5 r9: an app that asks for a permission at launch is ready when its system alert is on screen. Since 4.37.5 the alert
deactivates the app's scene (as on a device), so the ui-ready milestone cannot come before someone answers it, and `up`
waited out the 10 s settle fallback (MEASURED on a lab box, NetNewsWire: up 10.4 s on 4.37.4, 18.8 s on 4.37.5)."""
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

sys.dont_write_bytecode = True
TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-ready-alert-'))
sys.argv = ['frostline']
import frostline_core as F  # noqa: E402
from _scratch import run_folder_tmp  # noqa: E402

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it

ALERT = (b'frostline-scene-deactivation sent reasons=0x0->0x1000 why=system-alert\n'
         b'frostline-system-alert show serial=1 pid=7 title="\xe2\x80\x9cNetNewsWire\xe2\x80\x9d Would Like to Send You Notifications" '
         b'message="Notifications may include alerts." buttons=2\n')
BOOT = b'frostline-milestone name=first-window class=UIWindow mono_us=1\nfrostline-milestone name=main-runloop mono_us=2\n'
READY = b'frostline-milestone name=ui-ready checks=1 held=inactive:0 mono_us=3\n'


class Watch(unittest.TestCase):
    def setUp(self):
        self.run = Path(scratch_dir(self.addCleanup, prefix='fl-ready-run-'))
        self.log = self.run / 'stderr.log'
        self.log.write_bytes(BOOT)
        self.now = [1000.0]
        self.me, self.real_sleep = threading.get_ident(), time.sleep
        self.frame = bytes([1, 2, 3, 255]) * (F.SCREEN_W * F.SCREEN_H // 2) + bytes([9, 9, 9, 255]) * (F.SCREEN_W * F.SCREEN_H // 2)
        self.p = [mock.patch.object(F.time, 'time', lambda: self.now[0]), mock.patch.object(F.time, 'sleep', self.sleep),
                  mock.patch.object(F, 'frame_bytes', lambda s, **kwargs: self.frame), mock.patch.object(F, 'context_id', lambda p: 7),
                  mock.patch.object(F, 'frames', lambda s: self.run), mock.patch.object(F, 'boot_breakdown', lambda s, x: {})]
        for p in self.p:
            p.start()
        self.addCleanup(lambda: [p.stop() for p in self.p])

    def sleep(self, d):
        # time.sleep is patched for the whole process: a thread an earlier test left behind (a server loop) that sleeps
        # must not move this test's clock (seen once in three overlapping runs: ready None, the 30 s limit used up)
        if threading.get_ident() != self.me:
            return self.real_sleep(d)
        self.now[0] += d

    def watch(self, limit=30.0):
        w = F.ReadyWatch({'app_run': str(self.run), 'app': {}}, grace=60.0)
        t0 = self.now[0]
        while self.now[0] - t0 < limit and w.ready() is None:
            w.poll()
            self.sleep(w.interval())
        return w, self.now[0] - t0

    def test_an_alert_at_launch_is_ready_without_the_settle_wait(self):
        self.log.write_bytes(BOOT + ALERT)
        w, took = self.watch()
        self.assertEqual(w.by, 'system-alert')
        self.assertLess(took, 1.0)
        self.assertGreaterEqual(took, F.ReadyWatch.ALERT_S)
        self.assertIn('Would Like to Send You Notifications', w.reason)
        self.assertIn('then tap a button', w.reason)
        self.assertIsNotNone(w.sha)

    def test_without_an_alert_the_settle_fallback_is_unchanged(self):
        w, took = self.watch()
        self.assertEqual(w.by, 'settled')
        self.assertGreaterEqual(took, F.ReadyWatch.EARLY_S)

    def test_ui_ready_still_wins(self):
        self.log.write_bytes(BOOT + READY + ALERT)
        w, took = self.watch()
        self.assertEqual(w.by, 'ui-ready')

    def test_an_app_without_a_window_of_its_own_is_ready_with_that_reason_and_no_picture(self) -> None:
        self.log.write_bytes(BOOT + b'frostline-milestone name=no-window looks=41 idle=40 armed_s=10.4 mono_us=3\n')
        self.frame = b''
        w, took = self.watch(limit=5.0)
        self.assertEqual(w.by, 'no-window')
        self.assertLess(took, 1.0)
        self.assertIn('has not opened a window of its own', w.reason)
        self.assertIsNone(w.sha)

    def test_a_start_records_where_the_app_writes_before_its_first_picture_and_hears_that_it_has_no_window(self) -> None:
        said, run = [], [None]
        with mock.patch.object(F, 'own_app_run', lambda s: run[0]):
            words = F.StartWords({}, lambda **kw: said.append(kw))
            self.assertFalse(words.look())
            self.assertEqual(said, [])
            run[0] = self.run
            self.now[0] += 1
            self.assertFalse(words.look())
            self.assertEqual(said, [{'app_run': str(self.run)}])
            with self.log.open('ab') as log:
                log.write(b'frostline-milestone name=no-window looks=41 idle=40 armed_s=10.4 mono_us=3\n')
            self.assertFalse(words.look())   # not twice in the same half second
            self.now[0] += 1
            self.assertTrue(words.look())
            self.assertEqual(len(said), 1)

    def test_no_first_ui_no_alert_readiness(self):
        self.log.write_bytes(BOOT + ALERT)
        self.frame = b''
        w, took = self.watch(limit=5.0)
        self.assertIsNone(w.ready())

    def test_the_switch(self):
        self.log.write_bytes(BOOT + ALERT)
        with mock.patch.object(F.ReadyWatch, 'ALERT_S', 0.0):
            w, took = self.watch()
        self.assertEqual(w.by, 'settled')


if __name__ == '__main__':
    unittest.main()
