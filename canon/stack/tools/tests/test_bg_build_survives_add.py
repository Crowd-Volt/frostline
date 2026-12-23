"""lab 4 t95: a foreground launch ends the background ORDER RECORDING, never the shared-cache build's own launch, also before
its generation has a staging directory; and a stopped build does not use up one of the key's two tries.
MEASURED before (3 fresh 4-vCPU VMs, 4.37.3 + verdict flush): the installer's build got 'stop requested' 4 s after the user's
first `frostline add`, every lazy retry was stopped the same way, and no shared cache existed 31 min after the install.
Run: python3 -m unittest canon/stack/tools/tests/test_bg_build_survives_add.py"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-bgadd-"))
sys.argv = ["frostline"]
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
import session_store_fake as SSF  # noqa: E402


class StopOnUp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        (root / "devices" / F.BG_DEVICE).mkdir(parents=True)
        self.root = root
        self.calls = []
        self.p = [
            mock.patch.object(F, "AGENT_ROOT", root),
            mock.patch.object(F, "BG_RECORD", root / "bgcache.json"),
            mock.patch.object(F, "INSTALLED", True),
            mock.patch.object(F, "_bg_generating", lambda: False),
            mock.patch.object(F, "supervisor_alive", lambda s: True),
            mock.patch.object(
                F.subprocess,
                "run",
                lambda *a, **k: self.calls.append(a[0]) or mock.Mock(returncode=0),
            ),
        ]
        for x in self.p:
            x.start()

    def tearDown(self):
        for x in self.p:
            x.stop()
        self.tmp.cleanup()

    def session(self, sid, state):
        SSF.put(self.root / "devices" / F.BG_DEVICE, {"id": sid, "state": "ready"})
        (self.root / "bgcache.json").write_text(json.dumps({"state": state}))

    def test_the_build_launch_is_not_stopped_before_its_generation(self):
        self.session("bgcache-20261117T153030", "building")
        self.assertIsNone(F._bg_stop_recording())
        self.assertEqual(self.calls, [])

    def test_an_order_recording_is_still_stopped(self):
        self.session("prewarm-order-089f53ff-1794923480", "done")
        r = F._bg_stop_recording()
        self.assertEqual(r["session"], "prewarm-order-089f53ff-1794923480")
        self.assertTrue(any("down" in c for c in self.calls))

    def test_a_finished_build_session_left_live_is_stopped(self):
        self.session(
            "bgcache-20261117T153030", "done"
        )  # the build is done; what still runs on its device is a recording
        self.assertIsNotNone(F._bg_stop_recording())


class TryCount(unittest.TestCase):
    def test_a_stopped_build_is_no_try(self):
        src = (HERE / "frostline_core.py").read_text()
        self.assertIn(
            "stopped = (up.get('message') or up.get('error')) == 'stop requested'", src
        )
        self.assertIn(
            "if dc.get('key') and not ok and not stopped and not 0 < n <= CORE_LOST_RETRIES:",
            src,
        )


class PausedForADevice(unittest.TestCase):
    """onboarding-3 (root 12-16): a first up that fits only with the shared-cache build paused (the core's `_admit` answered
    preempt) holds the build paused for its device's life, at most PREEMPT_MAX_S of frozen time; then the build stops and is
    queued for that device's down. MEASURED before (.43, 2 vCPU / 7.7 GiB): `frostline --device d1 up settings` beside the build
    was refused "the box is full: 0.0 GiB is free over the reserve of 6.7 GiB"."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.live, self.calls, self.thawed = {"s1"}, [], []
        self.p = [
            mock.patch.object(F, "BG_FROZEN", root / "bgcache.frozen"),
            mock.patch.object(F, "BG_WANT", root / "bgcache.want"),
            mock.patch.object(F, "AGENT_ROOT", root),
            mock.patch.object(F, "BG_RECORD", root / "bgcache.json"),
            mock.patch.object(F, "_bg_generating", lambda: True),
            mock.patch.object(F, "_bg_fg_live", lambda: False),
            mock.patch.object(F, "_preempt_alive", lambda sid, dev: sid in self.live),
            mock.patch.object(F, "_bg_thaw", lambda: self.thawed.append(1)),
            mock.patch.object(
                F.subprocess,
                "run",
                lambda *a, **k: self.calls.append(a[0]) or mock.Mock(returncode=0),
            ),
        ]
        for x in self.p:
            x.start()
        (root / "bgcache.json").write_text(
            json.dumps({"state": "building", "app": "/a.app", "frozen_s": 30})
        )
        build = mock.patch.object(
            F.SS,
            "read",
            lambda key: {"id": "bgcache-1"} if key == F.BG_DEVICE else None,
        )
        build.start()
        self.addCleanup(build.stop)
        F._bg_frozen_write(
            F._bb().preempt_hold(
                {"unit": "b.service", "since": F.time.time(), "t": 0}, "s1", "d1"
            )
        )

    def tearDown(self) -> None:
        for x in self.p:
            x.stop()
        self.tmp.cleanup()

    def test_the_build_stays_paused_while_the_device_runs(self) -> None:
        F._bg_release_if_due()
        F._bg_hold()
        self.assertEqual((self.thawed, self.calls), ([], []))
        self.assertEqual(F._bg_frozen_rec()["preempt"], {"s1": "d1"})

    def test_it_resumes_when_the_device_goes_down(self) -> None:
        self.live.clear()
        F._bg_release_if_due()
        self.assertEqual(self.thawed, [1])

    def test_past_its_bound_the_build_stops_and_waits_for_the_down(self) -> None:
        rec = F._bg_frozen_rec()
        F._bg_frozen_write(
            dict(rec, since=F.time.time() - F._bb().PREEMPT_MAX_S + 31)
        )  # with 30 s frozen before: 1 s left
        F._bg_release_if_due()
        self.assertEqual((self.thawed, self.calls), ([], []))
        F._bg_frozen_write(dict(rec, since=F.time.time() - F._bb().PREEMPT_MAX_S + 30))
        F._bg_release_if_due()
        self.assertEqual(self.thawed, [1])
        self.assertIn(
            ["--session", "bgcache-1"],
            [c[c.index("--session") :][:2] for c in self.calls],
        )
        want = F._bg_want_read()
        self.assertEqual(
            (want["app"], want["preempt"], want["why"]),
            (
                "/a.app",
                {"s1": "d1"},
                f"paused by a device past {F._bb().PREEMPT_MAX_S} s",
            ),
        )
        self.assertIsNone(F._bg_yield_to_build())  # queued while its device runs
        self.assertTrue(F.BG_WANT.exists())
        self.live.clear()
        with mock.patch.object(
            F, "_cache_spawn", return_value={"state": "building"}
        ) as spawn:
            self.assertEqual(
                F._bg_yield_to_build(), {"state": "building"}
            )  # taken at the device's down
        self.assertEqual(spawn.call_args[0][0], "/a.app")
        self.assertFalse(F.BG_WANT.exists())


class PreemptHolder(unittest.TestCase):
    """onboarding-3 lab 5 (12-16): a device's down refilled a warm-pool standby on that device, and the standby took the pause
    over; a free standby is the host's (it yields to any up), so only the device's own session holds the build paused."""

    def alive(self, rec: dict) -> bool:
        with (
            mock.patch.object(F.SS, "read", lambda key: rec),
            mock.patch.object(F, "supervisor_alive", lambda s: True),
        ):
            return F._preempt_alive("s1", "d1")

    def test_a_free_standby_never_holds_the_build(self) -> None:
        self.assertTrue(self.alive({"id": "s1", "state": "ready"}))
        self.assertFalse(
            self.alive({"id": "s1", "state": "standby", "standby": {"pool": True}})
        )
        self.assertTrue(
            self.alive(
                {
                    "id": "s1",
                    "state": "booting",
                    "standby": {"pool": True, "claimed_at": 1.0},
                }
            )
        )
        self.assertFalse(self.alive({"id": "s2", "state": "ready"}))


if __name__ == "__main__":
    unittest.main()
