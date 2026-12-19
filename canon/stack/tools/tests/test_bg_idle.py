"""bg-idle (12-18): what `wait --for background-idle` and `status` see of the load-order pass.

MEASURED (density-publish on lab 4, then lab 8, 0.1.0 = 4.38.47, labctl restore + install): after the shared-cache build the
load-order pass records the first-touch order of every recently launched app on the background device, about 50 s an app.
Every 600 s background-idle wait timed out saying only "load-order pass, eta_s=None", and while the bench's own devices were up
the pass did nothing but wait for them, still counted as busy (wait.go now honours "deferred" only while a device is up:
TestWaitHonoursADeferredPassOnlyWhileDevicesAreUp). Now the pass says where it is (wait.go gives the eta from its
pace: TestWaitOnALongPassNamesItsProgress), and a pass that waits for the caller's devices to go down is deferred, not busy.
Run: python3 canon/ci/pr_check.py --suite canon/stack/tools --only test_bg_idle"""

import contextlib
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-bgidle-"))
sys.argv = ["frostline"]
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
import frostline_wait as FW  # noqa: E402


class Holder(unittest.TestCase):
    """the pass's holder record, as the worker writes it and `status` reads it"""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.holder = Path(self.tmp.name) / "bgcache.holder"
        for name, value in (
            ("BG_HOLDER", self.holder),
            ("BG_WANT", Path(self.tmp.name) / "bgcache.want"),
            ("REORDER_LOAD_MAX", 0),
        ):
            p = mock.patch.object(F, name, value)
            p.start()
            self.addCleanup(p.stop)
        F._bg_holder_write("reorder")

    def seen(self) -> dict:
        """what status and wait show of the job now"""
        return FW.background(
            json.loads(self.holder.read_text()),
            True,
            {"reorder": [{"seconds": 60.0}]},
            False,
        )

    def wait_once(self, sessions: dict, alive: bool = True) -> tuple[bool, list[dict]]:
        """_wait_fg_quiet with SESSIONS for its first look and a quiet host after it: (its answer, what was seen while it waited)"""
        seen: list[dict] = []
        looks = iter([sessions])

        def sleep(_s: float) -> None:
            seen.append(self.seen())

        with (
            mock.patch.object(
                F, "stored_sessions", side_effect=lambda: next(looks, {})
            ),
            mock.patch.object(F, "supervisor_alive", return_value=alive),
            mock.patch.object(F.time, "sleep", side_effect=sleep),
        ):
            ok = F._wait_fg_quiet(time.time() + 60)
        return ok, seen

    def test_a_pass_waiting_for_the_accounts_devices_is_marked_deferred(self) -> None:
        ok, seen = self.wait_once(
            {
                "d1": {"device": "d1", "state": "ready"},
                "d2": {"device": "d2", "state": "ready"},
            }
        )
        self.assertTrue(ok)
        self.assertEqual(len(seen), 1)
        # still running here: wait.go honours deferred only while a device of the account is up
        self.assertIs(seen[0]["running"], True)
        self.assertEqual(seen[0]["job"], "load-order pass")
        self.assertEqual(
            seen[0]["deferred"], "waits for these devices to go down: d1, d2"
        )
        self.assertNotIn("deferred", self.seen())  # recording again: busy
        self.assertIs(self.seen()["running"], True)

    def test_a_pass_that_is_about_to_run_stays_busy_and_says_why(self) -> None:
        recent = {
            "d1": {"device": "d1", "state": "ended", "ended": time.time() - 5}
        }  # a caller's down 5 s ago
        ok, seen = self.wait_once(recent, alive=False)
        self.assertTrue(ok)
        self.assertIs(seen[0]["running"], True)
        self.assertNotIn("deferred", seen[0])
        self.assertRegex(
            seen[0]["waiting"],
            r"^a quiet host: a foreground session changed [45] s ago, it needs 20 s$",
        )
        self.assertNotIn("waiting", self.seen())

    def wait_held_by(self, **patches: object) -> dict:
        """_wait_fg_quiet whose first look is held by PATCHES (then a quiet host): what was seen while it waited"""
        seen: list[dict] = []
        with contextlib.ExitStack() as stack:
            stack.enter_context(
                mock.patch.object(F, "supervisor_alive", return_value=True)
            )
            stack.enter_context(
                mock.patch.object(
                    F.time, "sleep", side_effect=lambda _s: seen.append(self.seen())
                )
            )
            for name, value in patches.items():
                stack.enter_context(mock.patch.object(F, name, value))
            self.assertTrue(F._wait_fg_quiet(time.time() + 60))
        self.assertEqual(len(seen), 1)
        return seen[0]

    def test_load_and_a_silent_store_are_waits_never_deferred(self) -> None:
        """SEC-3453 F3: only the account's devices defer the pass; a loaded host or a store that does not answer keeps it busy"""
        loads = iter([(2.4, 1.0, 1.0)])
        with (
            mock.patch.object(F.os, "sched_getaffinity", return_value={0, 1}),
            mock.patch.object(
                F.os, "getloadavg", side_effect=lambda: next(loads, (0.1, 0.1, 0.1))
            ),
        ):
            held = self.wait_held_by(
                REORDER_LOAD_MAX=0.75, stored_sessions=mock.Mock(return_value={})
            )
        self.assertEqual((held["running"], held.get("deferred")), (True, None))
        self.assertEqual(held["waiting"], "a quiet host: load 1.2 per CPU, over 0.75")
        answers = iter([F.SS.SessionStoreError("no answer")])

        def store() -> dict:
            err = next(answers, None)
            if err:
                raise err
            return {}

        held = self.wait_held_by(stored_sessions=mock.Mock(side_effect=store))
        self.assertEqual((held["running"], held.get("deferred")), (True, None))
        self.assertEqual(
            held["waiting"], "a quiet host: the session store did not answer"
        )

    def test_a_damaged_holder_record_stays_busy(self) -> None:
        """SEC-3453 F3: an unreadable holder or a progress that is not a record never reads as idle"""
        self.assertIs(FW.background(None, True, {}, False)["running"], True)
        o = FW.background(
            {"pid": 1, "kind": "reorder", "progress": "twelve"}, True, {}, False
        )
        self.assertEqual((o["running"], "progress" in o), (True, False))

    def test_a_loaded_host_keeps_the_pass_busy(self) -> None:
        with (
            mock.patch.object(F, "REORDER_LOAD_MAX", 0.75),
            mock.patch.object(F.os, "sched_getaffinity", return_value={0, 1}),
            mock.patch.object(F.os, "getloadavg", return_value=(2.4, 1.0, 1.0)),
        ):
            quiet, _, why = F._fg_quiet(0)
        self.assertEqual(
            (quiet, why), (False, ("load", "a quiet host: load 1.2 per CPU, over 0.75"))
        )

    def test_only_the_holder_notes_in_its_record(self) -> None:
        rec = json.loads(self.holder.read_text())
        self.holder.write_text(
            json.dumps(dict(rec, pid=rec["pid"] + 1))
        )  # another worker took the lock since
        F._bg_holder_note(deferred="x")
        self.assertNotIn("deferred", json.loads(self.holder.read_text()))

    def test_the_pass_notes_its_place_from_its_own_start(self) -> None:
        F._bg_progress(0, 40, "/apps/Bluesky.app")
        began = json.loads(self.holder.read_text())["progress"]["began"]
        self.assertEqual(
            self.seen()["progress"],
            {
                "done": 0,
                "total": 40,
                "skipped": 0,
                "app": "Bluesky.app",
                "began": began,
            },
        )
        self.assertNotIn(
            "typical_s", self.seen()
        )  # its eta is wait.go's, from this pass's pace
        with mock.patch.object(F.time, "time", return_value=began + 500):
            F._bg_progress(10, 40, "/apps/Wikipedia.app")
        self.assertEqual(
            self.seen()["progress"],
            {
                "done": 10,
                "total": 40,
                "skipped": 0,
                "app": "Wikipedia.app",
                "began": began,
            },
        )
        with mock.patch.object(F.time, "time", return_value=began + 900):
            F._bg_progress(
                0, 3, "/apps/Ice Cubes.app"
            )  # the next pass (stale records) starts its own pace
        self.assertEqual(self.seen()["progress"]["began"], round(began + 900, 1))

    def test_the_reorder_pass_reports_each_app_and_clears_it_after(self) -> None:
        apps = [{"path": f"/apps/{n}.app"} for n in ("A", "B", "C")]
        places = []

        def record_one(*_a: object, **_k: object) -> dict:
            places.append(json.loads(self.holder.read_text())["progress"])
            return {"app": "x", "ok": True}

        ra = Path(self.tmp.name) / "readahead"
        ra.mkdir()
        with (
            mock.patch.object(F, "readahead_dir", return_value=ra),
            mock.patch.object(F, "INSTALLED", True),
            mock.patch.object(F.H, "list_apps", return_value=apps),
            mock.patch.object(F, "_setup_order_apps", return_value=[]),
            mock.patch.object(F, "_order_launches", return_value=None),
            mock.patch.object(F, "_bg_record_one", side_effect=record_one),
            mock.patch.object(
                F, "_maps_gen", side_effect=[False, True, False]
            ),  # B's record maps the generation already
        ):
            rows = F._bg_reorder(["frostline"], {}, "k" * 64)
        self.assertEqual(len(rows), 2)
        self.assertEqual(
            [(p["done"], p["total"], p["skipped"], p["app"]) for p in places],
            [
                (0, 3, 0, "A.app"),
                (2, 3, 1, "C.app"),
            ],  # SEC-3453 F6: B counted as already current
        )
        self.assertNotIn("progress", json.loads(self.holder.read_text()))


if __name__ == "__main__":
    unittest.main()
