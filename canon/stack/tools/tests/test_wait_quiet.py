"""Wishlist (main, 11-19): `frostline wait --for quiet [--hold S]`. Three hand-written "background passes quiet" waits (a grep of the
state files plus `devices` live==0 held for 3 minutes) once called a box quiet while an older kit was still building its cache.
One verb knows every background job of the kit and every device, and the hold restarts on any activity.
Run: python3 -m unittest canon/stack/tools/tests/test_wait_quiet.py"""

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-wq-"))
sys.argv = ["frostline"]
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
import frostline_wait as FW  # noqa: E402

IDLE = {"job": None, "running": False, "queued": False}
SC = {
    "admitted_key": "current",
    "last_launch": "admitted",
    "background": "done",
    "build_queued": False,
}


class Hold(unittest.TestCase):
    def test_the_hold_restarts_on_any_activity(self):
        h = FW.Hold(180)
        self.assertEqual(h.update(True, 1000.0), (False, 0.0))
        self.assertEqual(h.update(True, 1100.0), (False, 100.0))
        self.assertEqual(
            h.update(False, 1150.0), (False, 0.0)
        )  # a job started: the 100 s do not count
        self.assertEqual(h.update(True, 1160.0), (False, 0.0))
        self.assertEqual(h.update(True, 1339.0), (False, 179.0))
        self.assertEqual(h.update(True, 1340.0), (True, 180.0))

    def test_no_hold_is_done_at_the_first_quiet_poll(self):
        self.assertEqual(FW.Hold(0).update(True, 5.0), (True, 0.0))
        self.assertEqual(FW.Hold(0).update(False, 5.0), (False, 0.0))

    def test_quiet_is_a_condition_and_idle_is_the_old_alias(self):
        self.assertEqual(FW.parse(["quiet"]), ("quiet", None))
        self.assertEqual(FW.parse(["idle"]), ("background-idle", None))
        self.assertIn("frostline ps", FW.NEXT["quiet"])


class Cli(unittest.TestCase):
    def wait(self, *argv, bg=IDLE, up=(), live: object = None, **patches):
        a = F.parser().parse_args(["wait"] + list(argv))
        ps = [
            mock.patch.object(F, "read_session", lambda: None),
            mock.patch.object(F, "_background_state", lambda: bg),
            mock.patch.object(F, "_shared_cache_state", lambda s=None: SC),
            mock.patch(
                "frostline_sessions.live",
                live or (lambda include_internal=True: list(up)),
            ),
        ] + [mock.patch.object(F, k, v) for k, v in patches.items()]
        for p in ps:
            p.start()
        try:
            return F.cmd_wait(a)
        finally:
            for p in ps:
                p.stop()

    def test_a_quiet_box_is_quiet_at_once_without_a_hold(self):
        out = self.wait("--for", "quiet")
        self.assertTrue(out["ok"])
        self.assertEqual(
            (out["seen"]["devices_up"], out["seen"]["quiet"], out["seen"]["hold_s"]),
            (0, True, 0.0),
        )

    def test_a_device_up_is_not_quiet_even_when_no_job_runs(self):
        with self.assertRaises(F.Fail) as c:
            self.wait("--for", "quiet", "--timeout", "0.3", up=[{"device": "d1"}])
        self.assertEqual(c.exception.kind, "timeout")
        self.assertEqual(
            (
                c.exception.extra["seen"]["devices_up"],
                c.exception.extra["seen"]["quiet"],
            ),
            (1, False),
        )
        self.assertIn("1 device(s) up", c.exception.extra["seen"]["busy"])
        self.assertIn("frostline ps", c.exception.extra["next"])

    def test_every_background_job_makes_it_not_quiet(self):
        for bg in (
            {"job": "shared-cache build", "running": True, "queued": False},
            {"job": "load-order pass", "running": True, "queued": False},
            {"job": "app registration", "running": True, "queued": False},
            {
                "job": "shared-cache build (queued: it starts when the device goes down)",
                "running": False,
                "queued": True,
            },
        ):
            with self.subTest(job=bg["job"]):
                with self.assertRaises(F.Fail) as c:
                    self.wait("--for", "quiet", "--timeout", "0.3", bg=bg)
                self.assertFalse(c.exception.extra["seen"]["quiet"])
                self.assertIn(bg["job"], c.exception.extra["seen"]["busy"])

    def test_the_hold_runs_from_the_first_quiet_poll_and_covers_the_timeout(self):
        out = self.wait("--for", "quiet", "--hold", "0.6", "--timeout", "30")
        self.assertTrue(out["ok"])
        self.assertGreaterEqual(out["seen"]["held_s"], 0.6)
        self.assertGreaterEqual(out["waited_s"], 0.6)
        with self.assertRaises(
            F.Fail
        ) as c:  # a hold longer than the timeout cannot finish
            self.wait("--for", "quiet", "--hold", "60", "--timeout", "0.5")
        self.assertEqual(c.exception.kind, "timeout")
        self.assertLess(c.exception.extra["seen"]["held_s"], 60)

    def test_activity_during_the_hold_restarts_it(self):
        states = iter(
            [
                False,
                False,
                True,
                True,
                True,
                True,
                True,
                True,
                True,
                True,
                True,
                True,
                True,
                True,
                True,
                True,
            ]
            + [True] * 200
        )
        calls = {"n": 0}

        def ps(include_internal=True):
            calls["n"] += 1
            return [{"device": "d1"}] if not next(states) else []

        out = self.wait("--for", "quiet", "--hold", "1.0", "--timeout", "30", live=ps)
        self.assertTrue(out["ok"])
        self.assertGreaterEqual(
            out["waited_s"], 1.0 + 0.25
        )  # two busy polls, then the full hold from the first quiet one

    def test_hold_belongs_to_quiet_only(self):
        for argv in (
            ("--for", "ready", "--hold", "5"),
            ("--for", "quiet", "--hold", "-1"),
            ("--for", "quiet", "--hold", "nan"),
        ):
            with self.subTest(argv=argv):
                with self.assertRaises(F.Fail) as c:
                    self.wait(*argv)
                self.assertEqual(c.exception.kind, "usage")

    def test_a_stalled_job_stops_the_wait_with_the_reason(self):
        bg = {
            "job": "shared-cache build",
            "running": True,
            "queued": False,
            "holder_pid": 4242,
            "holder_alive": False,
        }
        with mock.patch.object(
            FW.Progress, "stalled", lambda self, b: "its process is gone"
        ):
            with self.assertRaises(F.Fail) as c:
                self.wait("--for", "quiet", "--timeout", "30", bg=bg)
        self.assertEqual(c.exception.kind, "stalled")


if __name__ == "__main__":
    unittest.main()
