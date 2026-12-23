"""The background's load-order recording and a phone somebody starts. The pass waits for a quiet host, then records an app with one or two
launches on its hidden device. It asked once, before all of it: between that and a launch it waits for tracers (up to 30 s for the one
of a phone that has just started) and evicts files, and the `up` of that phone had found no recording to stop yet. MEASURED lab 4,
12-23: the second launch (`-again`) began on top of a relaunch, which took 4.8 s instead of 1.2, once in 20 relaunches.
Run: python3 canon/ci/pr_check.py --suite canon/stack/tools --only test_order_recording_gives_way"""

import argparse
import json
import marshal
import os
import subprocess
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
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-orderway-"))
sys.argv = ["frostline"]
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402

WARM = '{"uncovered_frac": 0.9}'  # the files were found warm: record once more


class Recording(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.ra = Path(tmp.name)
        self.sessions: dict[str, dict[str, Any]] = {}
        self.did: list[str] = []
        self.starts_after = ""  # somebody starts a phone right after this step
        self.record = self.ra / "app.order.marshal"
        for name, value in (
            ("readahead_dir", lambda: self.ra),
            ("readahead_order_key", lambda app, variant: "app"),
            ("readahead_key", lambda app: "app"),
            ("_readahead_tracers", self.tracers),
            ("_bg_launch", self.launch),
            ("stored_sessions", lambda *a: self.sessions),
            ("down_own", lambda me, name, why: ["down", name]),
        ):
            p = mock.patch.object(F, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(F.subprocess, "run", self.run_tool)
        p.start()
        self.addCleanup(p.stop)

    def step(self, what: str) -> None:
        self.did.append(what)
        if what == self.starts_after:
            self.sessions["mine"] = {"device": "mine", "t_up": time.time()}

    def tracers(self, records: object = None, stop: object = None) -> list[int]:
        if records is None and stop is None:
            self.step("waited")
        return []

    def launch(self, argv: list[str], env: dict, timeout: float, **kw: Any) -> tuple:  # noqa: ANN401
        words = json.loads(kw["stdin"])["spec"]["words"]
        name = words[words.index("--name") + 1]
        self.record.write_bytes(
            marshal.dumps({"recorded": time.time() + 1, "stats": {"bytes": 1}})
        )
        self.step("again" if "-again-" in name else "first")
        return '{"ok": true}\n', "", 0, None

    def run_tool(
        self,
        argv: list[str],
        **kw: Any,  # noqa: ANN401
    ) -> subprocess.CompletedProcess[str]:
        for word in ("evict", "coverage", "down"):
            if word in argv:
                self.step(word)
        return subprocess.CompletedProcess(
            argv, 0, WARM if "coverage" in argv else "", ""
        )

    def pass_records(self) -> dict[str, Any]:
        return F._prewarm_order(
            ["frostline"],
            {},
            Path("/apps/A.app"),
            argparse.Namespace(variant=None, timeout=400),
            taken=F._ForegroundSince(time.time()),
        )

    def test_a_quiet_host_records_twice_as_before(self) -> None:
        row = self.pass_records()
        self.assertTrue(row["ok"], row)
        self.assertEqual(
            self.did,
            "waited evict first down coverage waited evict again down".split(),
        )

    def test_the_second_recording_does_not_begin_on_top_of_a_phone(self) -> None:
        for step in ("first", "coverage"):
            with self.subTest(started_after=step):
                self.did.clear()
                self.sessions.clear()
                self.starts_after = step
                row = self.pass_records()
                self.assertFalse(row["ok"], row)
                self.assertEqual(row["message"], F.ORDER_TAKEN)
                self.assertNotIn("again", self.did)
                self.assertEqual(
                    self.did.count("evict"), 1, "it evicted the files that phone reads"
                )

    def test_nothing_begins_when_the_phone_started_during_the_wait(self) -> None:
        self.starts_after = "waited"
        row = self.pass_records()
        self.assertEqual((row["ok"], row["message"]), (False, F.ORDER_TAKEN))
        self.assertEqual(self.did, ["waited"])

    def test_what_gave_way_leaves_the_record_from_before_and_is_due_again(
        self,
    ) -> None:
        """somebody took a waiting phone: its record says so in `claimed_at` alone"""
        claimed = {
            "device": "p1",
            "t_up": time.time() - 600,
            "standby": {"pool": True, "claimed_at": time.time() + 5},
        }

        def recorded(*_a: object, **kw: Any) -> dict[str, Any]:  # noqa: ANN401
            self.record.write_bytes(b"made of warm files")
            self.sessions["p1"] = claimed
            self.assertTrue(kw["taken"].is_set())
            self.sessions.clear()  # and is gone again
            return {"ok": False, "message": F.ORDER_TAKEN}

        with (
            mock.patch.object(F, "_prewarm_order", side_effect=recorded) as launches,
            mock.patch.object(F, "_order_held", side_effect=[None, "x"]) as held,
            mock.patch.object(F, "_bg_cpus", return_value="0"),
        ):
            row = F._bg_record_one(
                [], {}, self.record, b"from before", Path("/a"), None, []
            )
        self.assertEqual(launches.call_count, 1)
        self.assertEqual(held.call_count, 2)  # after it too: it notes the next time
        self.assertIn("discarded", row)
        self.assertEqual(self.record.read_bytes(), b"from before")


# An `up` as far as it matters here: it starts the tracer, then its session record comes. HOLD: it is killed before that.
UP = """
import argparse, os, sys, time
from pathlib import Path
sys.path.insert(0, sys.argv[1])
ra, app, how = Path(sys.argv[2]), sys.argv[3], sys.argv[4]
sys.argv = ["frostline"]
import frostline_core as F
F.readahead_dir = lambda: ra
stop = F.readahead_start(argparse.Namespace(app=app, variant=None))
if how == "first-ui":
    Path(stop).touch()
(ra / "somebody").touch()
if how == "hold":
    time.sleep(60)
print('{"ok": true}')
"""


class WhatALaunchThatGaveWayLeaves(unittest.TestCase):
    """with a real tracer: `down` finds the launch by its session record, and the tracer runs before there is one"""

    def leaves(self, how: str) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        ra = Path(tmp.name) / "readahead"
        ra.mkdir()
        app = Path(tmp.name) / "A.app"
        app.mkdir()
        record = ra / (F.readahead_order_key(str(app), None) + ".order.marshal")
        before = marshal.dumps({"version": 2, "recorded": 1.0, "order": []})
        record.write_bytes(before)
        me = [sys.executable, "-c", UP, str(HERE), str(ra), str(app), how]

        def sessions(*_a: object) -> dict[str, dict[str, Any]]:
            mine = {"device": "mine", "t_up": time.time()}
            return {"mine": mine} if (ra / "somebody").exists() else {}

        def end_tracers() -> None:
            for pid in F._readahead_tracers([record]):
                os.kill(pid, 9)

        self.addCleanup(end_tracers)
        with (
            mock.patch.object(F, "readahead_dir", lambda: ra),
            mock.patch.object(F, "RUNS", Path(tmp.name) / "runs"),
            mock.patch.object(F, "stored_sessions", sessions),
            mock.patch.object(F, "down_own", lambda *a: ["true"]),
            mock.patch.object(F, "_order_held", side_effect=[None, "x"]),
            mock.patch.object(F, "_bg_cpus", return_value="0"),
        ):
            row = F._bg_record_one(me, dict(os.environ), record, before, app, None, [])
        self.assertIn("discarded", row)
        self.assertEqual(F._readahead_tracers([record]), [], "its tracer runs on")
        self.assertEqual(record.read_bytes(), before)
        self.assertEqual([x.name for x in ra.glob(".trace-*.stop*")], [])

    def test_one_killed_before_its_session_record(self) -> None:
        self.leaves("hold")

    def test_one_past_its_first_screen(self) -> None:
        self.leaves("first-ui")


class GivesWay(unittest.TestCase):
    def test_a_launch_that_runs_ends_soon_after_a_phone_starts(self) -> None:
        sessions: dict[str, dict[str, Any]] = {}
        t = time.time()
        with mock.patch.object(F, "stored_sessions", lambda *a: sessions):
            cancel = F._ForegroundSince(t)
            self.assertFalse(cancel.is_set())
            sessions["mine"] = {"device": "mine", "t_up": time.time()}
            _, _, code, error = F._bg_launch(
                ["sleep", "60"], dict(os.environ), 60, cancel=cancel
            )
        self.assertEqual(code, 124, error)
        self.assertLess(time.time() - t, 20)

    def test_what_counts_as_somebody_starting_a_phone(self) -> None:
        now = time.time()
        for row, want in (
            ({"device": F.BG_DEVICE, "t_up": now}, False),  # the recording itself
            ({"device": "mine", "t_up": now - 60, "ended": now - 30}, False),
            ({"device": "mine", "t_up": now}, True),
            ({"device": None, "t_up": now}, True),  # the solo phone
            ({"device": "p1", "t_up": now, "standby": {"pool": True}}, False),
            (
                {
                    "device": "p1",
                    "t_up": now - 60,
                    "standby": {"pool": True, "claimed_at": now},
                },
                True,
            ),
        ):
            with (
                self.subTest(row=row),
                mock.patch.object(F, "stored_sessions", lambda *a, r=row: {"x": r}),
            ):
                self.assertEqual(F._ForegroundSince(now).is_set(), want)
        with mock.patch.object(
            F, "stored_sessions", side_effect=F.SS.SessionStoreError("no answer")
        ):
            self.assertTrue(F._ForegroundSince(now).is_set())


if __name__ == "__main__":
    unittest.main()
