"""bg-idle (12-18): what `wait --for background-idle` and `status` see of the load-order pass.

MEASURED (density-publish on lab 4, then lab 8, 0.1.0 = 4.38.47, labctl restore + install): after the shared-cache build the
load-order pass records the first-touch order of every recently launched app on the background device, about 50 s an app.
Every 600 s background-idle wait timed out saying only "load-order pass, eta_s=None", and while the bench's own devices were up
the pass did nothing but wait for them, still counted as busy. Now the pass says where it is (wait.go gives the eta from its
pace: TestWaitOnALongPassNamesItsProgress), and one that may not begin writes down when its recordings are due and ends (12-23):
nothing runs and nothing is locked until then, and status and wait name them (TestWaitAnswersBesideARecordingThatIsDueAndNamesIt).
Run: python3 canon/ci/pr_check.py --suite canon/stack/tools --only test_bg_idle"""

import argparse
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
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

    def test_a_damaged_holder_record_stays_busy(self) -> None:
        """SEC-3453 F3: an unreadable holder or a progress that is not a record never reads as idle"""
        self.assertIs(FW.background(None, True, {}, False)["running"], True)
        o = FW.background(
            {"pid": 1, "kind": "reorder", "progress": "twelve"}, True, {}, False
        )
        self.assertEqual((o["running"], "progress" in o), (True, False))

    def test_only_the_holder_notes_in_its_record(self) -> None:
        rec = json.loads(self.holder.read_text())
        self.holder.write_text(
            json.dumps(dict(rec, pid=rec["pid"] + 1))
        )  # another worker took the lock since
        F._bg_holder_note(progress="x")
        self.assertNotIn("progress", json.loads(self.holder.read_text()))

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


class Due(unittest.TestCase):
    """a recording waits for a long pause as a note: no process, no lock. Before (4.38.48): up to 1800 s in a process that held BG_LOCK"""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.sessions: dict[str, dict[str, Any]] = {}
        self.stale: list[dict[str, Any]] = []
        self.spawned: list[tuple[tuple, dict]] = []
        self.did: list[str] = []
        ra = self.root / "readahead"
        ra.mkdir()
        for name, value in (
            ("AGENT_ROOT", self.root),
            ("BG_HOLDER", self.root / "bgcache.holder"),
            ("BG_WANT", self.root / "bgcache.want"),
            ("BG_LOCK", self.root / "bgcache.lock"),
            ("BG_DUE", self.root / "bgcache.due"),
            ("BG_RECORD", self.root / "bgcache.json"),
            ("BG_STARTING", self.root / "bgcache.starting"),
            ("REORDER_LOAD_MAX", 0),
            ("INSTALLED", True),
            ("DEVICE", "mine"),
            ("readahead_dir", lambda: ra),
            ("stored_sessions", lambda *_a: self.sessions),
            ("supervisor_alive", lambda s: s.get("state") == "ready"),
            ("_order_stale", lambda: list(self.stale)),
            ("_order_stale_edit", lambda _fn: list(self.stale)),
            ("_kbd_needed", lambda: None),
            ("_setup_order_apps", lambda: []),
            ("_order_launches", lambda: None),
            ("_cache_spawn", self.spawn),
            ("_prewarm_order", self.record),
            ("_bg_cpus", lambda: "0"),
        ):
            p = mock.patch.object(F, name, value)
            p.start()
            self.addCleanup(p.stop)
        apps = [{"path": f"/apps/{n}.app"} for n in ("A", "B", "C")]
        for target, name, value in (
            (F.H, "list_apps", lambda _cfg: apps),
            (F.time, "sleep", self.never),
        ):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.pending("/apps/A.app", "/apps/B.app", "/apps/C.app")

    def never(self, s: float) -> None:
        raise AssertionError(f"something waited for {s} s")

    def spawn(self, *a: object, **kw: object) -> dict[str, Any]:
        self.spawned.append((a, kw))
        return {"state": "building"}

    def record(self, _me: object, _env: object, path: Path, *_a: object, **_k: object) -> dict[str, Any]:  # fmt: skip
        self.did.append(path.name)
        return {"app": str(path), "ok": True}

    def pending(self, *apps: str) -> None:
        F.BG_RECORD.write_text(
            json.dumps(
                {
                    "state": "done",
                    "app": "/apps/A.app",
                    "result": {"dyld_cache": {"key": "k" * 64}},
                    "reorder_pending": list(apps),
                }
            )
        )

    def ended(self, ago: float) -> None:
        self.sessions["mine"] = {
            "device": "mine",
            "state": "ended",
            "t_up": time.time() - ago - 60,
            "ended": time.time() - ago,
        }

    def noted(self) -> dict[str, Any] | None:
        return json.loads(F.BG_DUE.read_text()) if F.BG_DUE.exists() else None

    def order_pass(self) -> dict[str, Any]:
        return F.cmd_cache_build(
            argparse.Namespace(
                reorder_only=True, app="/apps/A.app", variant="", why="x"
            )  # fmt: skip
        )

    def test_a_pass_that_may_not_begin_notes_when_and_lets_the_lock_go(self) -> None:
        self.ended(40)
        out = self.order_pass()
        self.assertEqual(self.did, [])
        self.assertEqual(len(out["pending"]), 3)
        self.assertFalse(F._bg_busy(), "it still holds the lock")
        due = self.noted()
        assert due is not None
        self.assertAlmostEqual(due["at"] - time.time(), F.REORDER_QUIET_S - 40, delta=3)
        # status and wait: nothing runs, and what is due and when
        bg = F._background_state()
        self.assertIs(bg["running"], False)
        self.assertAlmostEqual(bg["due"]["in_s"], F.REORDER_QUIET_S - 40, delta=3)
        self.assertEqual(bg["due"]["apps"], ["A.app", "B.app", "C.app"])
        self.assertRegex(bg["due"]["why"], r"^a device was in use 4\d s ago")

    def test_a_long_pause_records_every_app(self) -> None:
        self.ended(F.REORDER_QUIET_S + 1)
        self.assertEqual(self.order_pass()["pending"], [])
        self.assertEqual(self.did, ["A.app", "B.app", "C.app"])
        self.assertIsNone(self.noted())
        self.assertNotIn("due", F._background_state())

    def test_somebody_who_comes_back_during_a_pass_ends_it(self) -> None:
        """the recording gives way and its record is kept (test_order_recording_gives_way); the rest is due after the next long pause"""
        self.ended(F.REORDER_QUIET_S + 1)

        def interrupted(me: object, env: object, path: Path, *_a: object, **_k: object) -> dict[str, Any]:  # fmt: skip
            row = self.record(me, env, path)
            self.sessions["mine"] = {"device": "mine", "state": "ready", "t_up": time.time() + 1}  # fmt: skip
            return row

        with mock.patch.object(F, "_prewarm_order", interrupted):
            out = self.order_pass()
        self.assertEqual(self.did, ["A.app"])
        self.assertEqual(len(out["pending"]), 3)
        self.assertFalse(F._bg_busy())
        due = self.noted()
        assert due is not None
        self.assertAlmostEqual(due["at"] - time.time(), F.REORDER_QUIET_S, delta=3)
        self.assertEqual(due["why"], "devices are up: mine")

    def test_a_queued_cache_build_goes_before_the_next_recording(self) -> None:
        F.BG_WANT.write_text("{}")
        self.assertEqual(F._order_held(), "a shared-cache build is queued")
        self.assertIsNone(self.noted())

    def test_why_a_host_is_not_quiet(self) -> None:
        """SEC-3453 F3: a loaded host and a store that does not answer are never quiet"""
        with (
            mock.patch.object(F, "REORDER_LOAD_MAX", 0.75),
            mock.patch.object(F.os, "sched_getaffinity", return_value={0, 1}),
            mock.patch.object(F.os, "getloadavg", return_value=(2.4, 1.0, 1.0)),
        ):
            self.assertEqual(F._order_held(), "load 1.2 per CPU, over 0.75")
        silent = mock.Mock(side_effect=F.SS.SessionStoreError("no answer"))
        with mock.patch.object(F, "stored_sessions", silent):
            self.assertEqual(F._order_held(), "the session store did not answer")
        due = self.noted()
        assert due is not None
        self.assertAlmostEqual(due["at"] - time.time(), F.REORDER_QUIET_S, delta=3)

    def test_a_down_only_notes(self) -> None:
        self.ended(1)
        out = F._cache_reorder_kick()
        self.assertEqual((out["state"], len(out["apps"])), ("due", 3))
        self.assertAlmostEqual(out["at"] - time.time(), F.REORDER_QUIET_S - 1, delta=3)
        self.assertEqual(self.spawned, [])
        self.pending()  # nothing is left to record: the note goes too
        self.assertIsNone(F._cache_reorder_kick())
        self.assertIsNone(self.noted())

    def test_what_the_core_starts_when_the_time_has_come(self) -> None:
        def now() -> dict[str, Any] | None:
            F._order_due(time.time() - 1, "x")
            self.spawned.clear()
            return F.cmd_cache_kick(
                argparse.Namespace(
                    app=None,
                    after_down=False,
                    retention=False,
                    build=False,
                    order_due=True,
                )  # fmt: skip
            )["order_records"]

        self.ended(F.REORDER_QUIET_S + 1)
        self.assertEqual(now(), {"state": "building"})
        self.assertTrue(self.spawned[0][1]["reorder_only"])
        self.assertIsNone(self.noted(), "one that fails would start every minute")

        self.ended(100)  # a phone was used since the note
        due = now()
        assert due is not None
        self.assertAlmostEqual(due["in_s"], F.REORDER_QUIET_S - 100, delta=3)
        self.assertEqual(self.spawned, [])

        self.ended(F.REORDER_QUIET_S + 1)
        with mock.patch.object(F, "_bg_busy", return_value=True):
            due = now()
        assert due is not None
        self.assertEqual(due["why"], "another background job goes first")
        self.assertEqual(self.spawned, [])

        self.pending()  # an `up` recorded it meanwhile
        self.assertIsNone(now())
        self.assertEqual((self.spawned, self.noted()), ([], None))

    def test_a_queue_that_cannot_be_locked_or_read_never_breaks_status(self) -> None:
        F._order_due(time.time() + 100, "x")
        self.assertIn("due", F._background_state())
        full = mock.Mock(side_effect=OSError(24, "Too many open files"))
        with mock.patch.object(F, "_order_stale_edit", full):  # it takes no lock
            self.assertIn("due", F._background_state())
        with mock.patch.object(F, "_order_work", full):
            self.assertNotIn("due", F._background_state())

    def test_a_note_that_does_not_read_is_no_recording(self) -> None:
        for text in ("", "[]", '{"why": "x"}', '{"at": null}'):
            F.BG_DUE.write_text(text)
            self.assertIsNone(F._bg_due(), text)


if __name__ == "__main__":
    unittest.main()
