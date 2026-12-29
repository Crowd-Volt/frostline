"""Automatic retention of run and launch records (frostline_gc.auto) and the runner's temporary view spill.

Soak lab 6: 207 launches in two hours held 10.4 GiB of records, 7.9 GiB of it view-record-lists.json (a temporary file the runner
reads once, at the end of the launch). The runner now removes it (canon/stack/runner/tests/test_view_spill.py); these tests cover the
rest: a record whose runner never got to remove it, and the bounds that keep the records from filling a shared box.
Run: python3 -m unittest canon/stack/tools/tests/test_gc_auto.py"""

import fcntl
import inspect
import itertools
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import IO
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-gcauto-"))
sys.argv = ["frostline"]
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
import frostline_gc as GC  # noqa: E402
from _names import RUNNER_PY, STATE_RUN_DIR  # noqa: E402

MIB = 1 << 20
REPO = HERE.parents[2]
CORE = (HERE / "frostline_core.py").read_text()


def apparent_bytes(
    path: str | os.PathLike, cap_files: int = 400000
) -> tuple[int, bool]:
    """tree_bytes by length, independent of the file system's block accounting"""
    total = 0
    for root, _, files in os.walk(path):
        for name in files:
            total += os.lstat(os.path.join(root, name)).st_size
    return total, True


class Box(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        # ZFS reports a file written a moment ago as one 512-byte block: measure what the tests wrote, not what the file system says
        patch = mock.patch.object(GC, "tree_bytes", apparent_bytes)
        patch.start()
        self.addCleanup(patch.stop)
        self.runs, self.lr = self.root / "runs", self.root / STATE_RUN_DIR / "r"
        self.runs.mkdir(parents=True)
        self.lr.mkdir(parents=True)
        self.now = time.time()

    def record(
        self,
        parent: Path,
        name: str,
        age_h: float,
        size: int = 0,
        spill: int = 0,
        finished: bool | None = True,
        pin: bool = False,
    ) -> Path:
        """a record whose newest change is AGE_H hours old, SIZE bytes of incompressible data and a SPILL byte spill file"""
        d = parent / name
        d.mkdir()
        if size:
            (d / "stderr.log").write_bytes(os.urandom(size))
        if spill:
            (d / GC.SPILL_FILE).write_bytes(os.urandom(spill))
        if finished is not None:
            (d / "result.json").write_text(
                json.dumps(
                    {
                        "status": "ok",
                        **(
                            {"finished_utc": "2026-11-25T11:00:00Z"} if finished else {}
                        ),
                    }
                )
            )
        if pin:
            (d / "PINNED").write_text("keep\n")
        t = self.now - age_h * 3600
        for x in list(d.iterdir()) + [d]:
            os.utime(x, (t, t), follow_symlinks=False)
        return d

    def total(self) -> int:
        return sum(
            GC.tree_bytes(p)[0] for root in (self.runs, self.lr) for p in root.iterdir()
        )

    def auto(
        self,
        protected: tuple | list = (),
        live: tuple | list = (),
        env: dict | None = None,
        force: bool = False,
        budget_s: float = 20.0,
        clock: Callable[[], float] = time.time,
    ) -> dict:
        return GC.auto(
            self.root,
            self.runs,
            self.lr,
            list(protected),
            list(live),
            GC.pins(self.root, {}),
            env=env or {},
            now=self.now,
            force=force,
            budget_s=budget_s,
            clock=clock,
        )


class Defaults(unittest.TestCase):
    def test_the_default_bounds(self) -> None:
        cfg = GC.auto_settings({})
        self.assertEqual(
            (cfg["off"], cfg["older_than_h"], cfg["keep"], cfg["every_s"]),
            (False, 24.0, 20, 600.0),
        )
        self.assertEqual(cfg["max_bytes"], 4_000_000_000)

    def test_env_changes_the_bounds_and_zero_turns_one_off(self) -> None:
        cfg = GC.auto_settings(
            {"FROSTLINE_RUNS_MAX_GB": "1.5", "FROSTLINE_RUNS_MAX_AGE_H": "0"}
        )
        self.assertEqual((cfg["max_bytes"], cfg["older_than_h"]), (1_500_000_000, 0.0))
        self.assertEqual(
            GC.auto_settings({"FROSTLINE_RUNS_MAX_GB": "lots"})["max_bytes"],
            4_000_000_000,
        )
        self.assertTrue(GC.auto_settings({"FROSTLINE_GC_AUTO": "0"})["off"])


class Spill(Box):
    def test_an_ended_runners_spill_goes_and_the_rest_of_its_record_stays(self) -> None:
        done = self.record(self.lr, "done", 0.5, size=MIB, spill=3 * MIB, finished=True)
        out = self.auto()
        self.assertFalse((done / GC.SPILL_FILE).exists())
        self.assertTrue(
            (done / "stderr.log").exists() and (done / "result.json").exists(),
            "only the spill is removed",
        )
        self.assertEqual(
            [(r["why"], r["bytes"]) for r in out["spills"]], [("finished", 3 * MIB)]
        )
        self.assertLess(
            self.total(),
            2 * MIB,
            "a launch record left over after teardown holds no view spill",
        )

    def test_a_live_young_unfinished_or_pinned_record_keeps_its_spill(self) -> None:
        live = self.record(
            self.lr, "live", 30, spill=MIB, finished=True
        )  # a session says its runner is live
        young = self.record(
            self.lr, "young", 1, spill=MIB, finished=False
        )  # no finished_utc, changed an hour ago
        bare = self.record(
            self.lr, "bare", 2, spill=MIB, finished=None
        )  # no result.json at all
        pinned = self.record(self.lr, "pinned", 30, spill=MIB, finished=True, pin=True)
        out = self.auto(
            live=[str(live)],
            env={"FROSTLINE_RUNS_MAX_AGE_H": "0", "FROSTLINE_RUNS_MAX_GB": "0"},
        )
        self.assertEqual(out["spills"], [])
        for d in (live, young, bare, pinned):
            self.assertTrue((d / GC.SPILL_FILE).exists(), d.name)

    def test_a_runner_killed_before_its_end_leaves_a_spill_only_until_the_stale_bound(
        self,
    ) -> None:
        killed = self.record(
            self.lr, "killed", GC.SPILL_STALE_H + 1, spill=MIB, finished=False
        )
        self.auto(env={"FROSTLINE_RUNS_MAX_AGE_H": "0", "FROSTLINE_RUNS_MAX_GB": "0"})
        self.assertFalse((killed / GC.SPILL_FILE).exists())
        self.assertGreater(
            GC.SPILL_STALE_H, 24, "longer than the longest launch (up --minutes 1440)"
        )

    def test_a_link_in_the_spills_place_is_unlinked_never_followed(self) -> None:
        d = self.record(self.lr, "linked", 1, finished=True)
        victim = self.root / "victim"
        victim.write_text("keep")
        os.symlink(victim, d / GC.SPILL_FILE)
        self.auto(env={"FROSTLINE_RUNS_MAX_AGE_H": "0", "FROSTLINE_RUNS_MAX_GB": "0"})
        self.assertEqual(victim.read_text(), "keep")
        self.assertFalse(os.path.lexists(d / GC.SPILL_FILE))

    def test_drop_spill_refuses_a_record_outside_the_launch_folder(self) -> None:
        elsewhere = self.record(self.root, "elsewhere", 1, spill=MIB)
        self.assertEqual(GC.drop_spill(elsewhere, [self.lr]), 0)
        self.assertTrue((elsewhere / GC.SPILL_FILE).exists())
        inside = self.record(self.lr, "inside", 1, spill=MIB)
        self.assertEqual(GC.drop_spill(inside, [self.lr]), MIB)
        self.assertEqual(
            GC.drop_spill(inside, [self.lr]), 0, "nothing left is not an error"
        )
        link = self.root / "alias"
        os.symlink(inside, link)
        self.assertEqual(GC.drop_spill(link, [self.lr]), 0)

    def test_the_runners_file_name_is_the_one_gc_removes(self) -> None:
        runner = REPO / RUNNER_PY
        if not runner.is_file():
            self.skipTest(RUNNER_PY + " is outside this buildkit-only copy")
        self.assertIn(f"VIEW_SPILL_FILE = '{GC.SPILL_FILE}'", runner.read_text())


class Bounds(Box):
    ENV = {"FROSTLINE_RUNS_MAX_AGE_H": "0"}

    def fill(self, n: int = 30, size: int = MIB) -> None:
        for i in range(n):
            self.record(
                self.lr if i % 2 else self.runs, f"r{i:02d}", 1 + i * 0.5, size=size
            )  # r00 newest

    def test_the_size_bound_caps_the_total_and_removes_oldest_first(self) -> None:
        self.fill()
        cap = 8 * MIB
        with mock.patch.object(GC, "AUTO_KEEP_NEWEST", 3):
            out = self.auto(env={**self.ENV, "FROSTLINE_RUNS_MAX_GB": str(cap / 1e9)})
        self.assertLessEqual(self.total(), cap)
        self.assertGreater(
            self.total(), cap - 2 * MIB, "it stops when the bound holds, not before"
        )
        names = sorted(p.name for root in (self.runs, self.lr) for p in root.iterdir())
        self.assertEqual(
            names,
            [f"r{i:02d}" for i in range(len(names))],
            "what is left is the newest, with no gap",
        )
        self.assertEqual(out["removed_count"], 30 - len(names))
        self.assertGreaterEqual(out["freed_bytes"], (30 - len(names)) * MIB)

    def test_pinned_in_use_young_and_the_newest_are_never_taken_by_size(self) -> None:
        self.fill(12)
        pinned = self.record(self.lr, "pinned", 400, size=MIB, pin=True)
        busy = self.record(self.runs, "busy", 300, size=MIB)
        young = self.record(self.lr, "young-but-last", 0.1, size=MIB)
        with mock.patch.object(GC, "AUTO_KEEP_NEWEST", 2):
            out = self.auto(
                protected=[str(busy)],
                env={**self.ENV, "FROSTLINE_RUNS_MAX_GB": "0.000001"},
            )
        for d in (pinned, busy, young, self.runs / "r00"):
            self.assertTrue(d.exists(), d.name)
        self.assertEqual(out["refused_count"], 0)
        self.assertEqual(sorted(p.name for p in self.runs.iterdir()), ["busy", "r00"])
        self.assertEqual(
            sorted(p.name for p in self.lr.iterdir()),
            ["pinned", "young-but-last"],
            "the rest went: the newest 2 are kept",
        )

    def test_the_age_bound_takes_old_records_beyond_the_newest_kept(self) -> None:
        for i in range(8):
            self.record(self.lr, f"n{i}", 0.5 + i)  # newer than 24 h
        for i in range(5):
            self.record(self.lr, f"old{i}", 30 + i)
        with mock.patch.object(GC, "AUTO_KEEP_NEWEST", 10):
            self.auto(env={"FROSTLINE_RUNS_MAX_GB": "0"})
        self.assertEqual(
            sorted(p.name for p in self.lr.iterdir()),
            sorted([f"n{i}" for i in range(8)] + ["old0", "old1"]),
            "the newest 10 stay whatever their age; older than 24 h goes beyond that",
        )

    def test_each_bound_off_is_off(self) -> None:
        self.fill(10)
        before = self.total()
        with mock.patch.object(GC, "AUTO_KEEP_NEWEST", 1):
            self.auto(
                env={"FROSTLINE_RUNS_MAX_AGE_H": "0", "FROSTLINE_RUNS_MAX_GB": "0"}
            )
        self.assertEqual(self.total(), before)

    def test_records_under_fifteen_minutes_old_are_never_taken_by_size(self) -> None:
        # in flight and in no session: a background build, a test output folder, a launch record before its session names it
        young = [
            self.record(self.lr, "young1", 0.05, size=MIB),
            self.record(self.runs, "young2", 0.1, size=MIB),
        ]
        old = [self.record(self.lr, f"old{i}", 2 + i, size=MIB) for i in range(4)]
        with mock.patch.object(GC, "AUTO_KEEP_NEWEST", 0):
            self.auto(env={**self.ENV, "FROSTLINE_RUNS_MAX_GB": "0.000001"})
        for d in young:
            self.assertTrue(d.exists(), d.name)
        for d in old:
            self.assertFalse(d.exists(), d.name)

    def test_a_pass_that_ran_out_of_time_removes_nothing_wrongly(self) -> None:
        self.fill(10)
        ticks = itertools.count(0, 100)
        with mock.patch.object(GC, "AUTO_KEEP_NEWEST", 1):
            self.auto(
                env={**self.ENV, "FROSTLINE_RUNS_MAX_GB": "0.000001"},
                budget_s=50,
                clock=lambda: next(ticks),
            )
        self.assertEqual(
            sum(1 for root in (self.runs, self.lr) for _ in root.iterdir()),
            10,
            "no time to measure: nothing is removed",
        )


class Running(Box):
    """a launch record whose runner may still be alive is protected by its own evidence, not by a session naming it"""

    def test_a_quiet_live_record_survives_the_size_and_age_passes(self) -> None:
        quiet = self.record(
            self.lr, "quiet", 5, size=MIB, finished=False
        )  # result.json, no finished_utc, quiet for 5 h
        bare = self.record(
            self.lr, "bare", 6, size=MIB, finished=None
        )  # no result.json yet
        gone = self.record(self.lr, "gone", 7, size=MIB, finished=True)
        self.record(self.lr, "newer", 1, size=MIB, finished=True)
        with mock.patch.object(GC, "AUTO_KEEP_NEWEST", 0):
            out = self.auto(
                env={
                    "FROSTLINE_RUNS_MAX_GB": "0.000001",
                    "FROSTLINE_RUNS_MAX_AGE_H": "2",
                }
            )
        self.assertTrue(
            quiet.exists() and bare.exists(),
            "no finished_utc and a change within 26 h: a runner may be alive",
        )
        self.assertFalse(gone.exists())
        self.assertEqual(out["running_records"], 2)

    def test_a_record_with_no_finish_and_no_change_for_26_hours_has_no_runner(
        self,
    ) -> None:
        dead = self.record(
            self.lr, "dead", GC.SPILL_STALE_H + 1, size=MIB, finished=False
        )
        with mock.patch.object(GC, "AUTO_KEEP_NEWEST", 0):
            self.auto(
                env={"FROSTLINE_RUNS_MAX_GB": "0", "FROSTLINE_RUNS_MAX_AGE_H": "2"}
            )
        self.assertFalse(dead.exists())

    def test_the_agent_run_folders_are_not_judged_by_a_result_json(self) -> None:
        old = self.record(self.runs, "agent-old", 40, size=MIB)
        with mock.patch.object(GC, "AUTO_KEEP_NEWEST", 0):
            self.auto(env={"FROSTLINE_RUNS_MAX_GB": "0"})
        self.assertFalse(old.exists())


class RunnerLock(Box):
    """the runner holds RUNNER_LOCK for its life: a free lock is a runner gone, however it ended (12-07, lab 6: `down` kills the
    runner before it writes finished_utc, and 1582 of 1583 records were held as live past the size bound)"""

    def runner(self, d: Path) -> subprocess.Popen:
        """a stand-in runner: a child holding D's lock until it is killed"""
        child = subprocess.Popen(
            [
                sys.executable,
                "-c",
                "import fcntl, os, sys, time\n"
                "fd = os.open(sys.argv[1], os.O_WRONLY | os.O_CREAT, 0o600)\n"
                "fcntl.flock(fd, fcntl.LOCK_EX)\nprint('held', flush=True)\ntime.sleep(600)\n",
                str(d / GC.RUNNER_LOCK),
            ],
            stdout=subprocess.PIPE,
            text=True,
        )
        stdout = child.stdout
        assert stdout is not None
        self.addCleanup(lambda: (child.kill(), child.wait(), stdout.close()))
        self.assertEqual(stdout.readline().strip(), "held")
        t = self.now - 5 * 3600
        for x in [*d.iterdir(), d]:
            os.utime(x, (t, t), follow_symlinks=False)
        return child

    def bounded(self, force: bool = False) -> dict:
        with mock.patch.object(GC, "AUTO_KEEP_NEWEST", 0):
            return self.auto(
                env={
                    "FROSTLINE_RUNS_MAX_GB": "0.000001",
                    "FROSTLINE_RUNS_MAX_AGE_H": "2",
                },
                force=force,
            )

    def test_a_live_runners_record_is_held_whatever_its_result_says(self) -> None:
        d = self.record(self.lr, "live", 5, size=MIB, finished=True)
        self.runner(d)
        self.assertTrue(GC._running(d, self.now))
        self.assertFalse(GC._finished(d))
        out = self.bounded()
        self.assertTrue(d.exists())
        self.assertEqual(out["running_records"], 1)

    def test_the_list_a_person_asks_for_leaves_a_live_runners_record_too(self) -> None:
        """`gc` and `gc --free-to N`, for a phone that runs and whose session does not name this record"""
        live = self.record(self.lr, "live", 200, size=MIB, finished=True)
        done = self.record(self.lr, "done", 200, size=MIB, finished=True)
        self.runner(live)
        for need in (0, 10 * MIB):
            pl = GC.plan(
                self.runs, self.lr, [], set(), 72, 0, self.now, need_bytes=need
            )
            self.assertEqual([x["path"] for x in pl["remove"]], [str(done)])
            self.assertEqual(pl["kept"]["in_use"], [str(live)])

    def test_a_killed_runners_record_is_finished_and_goes(self) -> None:
        d = self.record(
            self.lr, "killed", 5, size=MIB, finished=False
        )  # no finished_utc: killed before its end
        child = self.runner(d)
        child.kill()
        child.wait()
        self.assertIs(GC._runner_holds(d), False)
        self.assertFalse(GC._running(d, self.now))
        self.assertTrue(GC._finished(d))
        self.bounded()
        self.assertFalse(d.exists())

    def test_a_runner_killed_after_a_pass_is_finished_at_the_next(self) -> None:
        """the facts index measured it while its runner lived; the kill changes nothing in the record, so the index reads its
        lock again rather than keep the fact for an hour"""
        d = self.record(self.lr, "killed-later", 5, size=MIB, finished=False)
        child = self.runner(d)
        out = self.bounded()
        self.assertTrue(d.exists())
        self.assertEqual(out["running_records"], 1)
        child.kill()
        child.wait()
        self.now += 60
        out = self.bounded(force=True)
        self.assertEqual(out["running_records"], 0)
        self.assertFalse(d.exists())

    def test_a_record_from_before_the_lock_keeps_the_finished_rule(self) -> None:
        old_live = self.record(self.lr, "old-live", 5, size=MIB, finished=False)
        old_done = self.record(self.lr, "old-done", 6, size=MIB, finished=True)
        self.assertIsNone(GC._runner_holds(old_live))
        self.assertTrue(GC._running(old_live, self.now))
        self.assertFalse(GC._running(old_done, self.now))
        self.bounded()
        self.assertTrue(old_live.exists())
        self.assertFalse(old_done.exists())

    def test_a_lock_it_cannot_read_is_held(self) -> None:
        if os.geteuid() == 0:
            self.skipTest("root reads a mode 000 file")
        d = self.record(self.lr, "unreadable", 5, size=MIB, finished=True)
        lock = d / GC.RUNNER_LOCK
        lock.touch(mode=0o000)
        self.addCleanup(lock.chmod, 0o600)
        t = self.now - 5 * 3600
        for x in (lock, d):
            os.utime(x, (t, t), follow_symlinks=False)
        self.assertIs(GC._runner_holds(d), True)
        self.assertTrue(GC._running(d, self.now))
        self.bounded()
        self.assertTrue(d.exists())

    def test_the_runners_lock_name_is_the_one_gc_reads(self) -> None:
        runner = REPO / RUNNER_PY
        if not runner.is_file():
            self.skipTest(RUNNER_PY + " is outside this buildkit-only copy")
        self.assertIn(f"RUNNER_LOCK = '{GC.RUNNER_LOCK}'", runner.read_text())


class Backlog(Box):
    """deleting is bounded by the pass budget; the next pass goes on"""

    def test_a_backlog_is_worked_off_over_several_passes(self) -> None:
        for i in range(12):
            self.record(self.lr, f"b{i:02d}", 30 + i, size=MIB, finished=True)
        ticks = itertools.count(0, 1.0)  # every clock() read costs one second
        env = {"FROSTLINE_RUNS_MAX_GB": "0"}
        with mock.patch.object(GC, "AUTO_KEEP_NEWEST", 0):
            first = self.auto(env=env, budget_s=5.0, clock=lambda: next(ticks))
            left = sum(1 for _ in self.lr.iterdir())
            self.assertTrue(0 < left < 12, "some were removed, not all")
            self.assertEqual(first["removed_count"] + left, 12)
            self.assertEqual(first["deferred_count"], left)
            self.assertTrue(json.loads((self.root / GC.AUTO_STAMP).read_text())["more"])
            self.assertEqual(
                sorted(p.name for p in self.lr.iterdir()),
                [f"b{i:02d}" for i in range(left)],
                "the oldest went first",
            )
            quick = self.auto(env=env, budget_s=5.0, clock=lambda: next(ticks))
            self.assertEqual(quick["ran"], False, "not again in the same instant")
            self.now += GC.AUTO_MORE_EVERY_S + 1
            self.assertTrue(
                self.auto(env=env, budget_s=1000, clock=lambda: next(ticks))["ran"]
            )
        self.assertEqual(
            list(self.lr.iterdir()),
            [],
            "a minute later the pass goes on until nothing is left",
        )
        self.assertFalse(json.loads((self.root / GC.AUTO_STAMP).read_text())["more"])

    def test_the_held_records_are_resolved_once_not_once_per_removal(self) -> None:
        """lab 6 (MEASURED): 56 removals each resolved all ~2,000 held records again: 207,622 realpath calls, 14.7 of a 20.5 CPU-s pass"""
        for i in range(40):
            self.record(self.lr, f"old{i:02d}", 30 + i, finished=True)
        held = [
            self.record(self.lr, f"held{i:03d}", 0.1, finished=None) for i in range(150)
        ]
        calls = []
        real = os.path.realpath
        env = {"FROSTLINE_RUNS_MAX_GB": "0"}
        with (
            mock.patch.object(GC, "AUTO_KEEP_NEWEST", 0),
            mock.patch.object(
                GC.os.path, "realpath", lambda p, **k: calls.append(p) or real(p, **k)
            ),
        ):
            out = self.auto(protected=[str(p) for p in held], env=env, budget_s=1000)
        self.assertEqual(out["removed_count"], 40)
        self.assertEqual(
            sorted(p.name for p in self.lr.iterdir()), sorted(p.name for p in held)
        )
        # one resolve per held record, plus a few per scanned record: far below removals x held (40 x 150 = 6,000)
        self.assertLess(len(calls), 3 * (150 + 190), len(calls))


class Diagnosis(Box):
    """a spill the runner kept because its verification failed waits for the stale bound"""

    def test_a_kept_spill_survives_the_finished_rule_the_session_end_and_goes_stale(
        self,
    ) -> None:
        d = self.record(self.lr, "failed", 1, spill=MIB, finished=True)
        (d / GC.SPILL_KEPT).write_text("after() failed\n")
        self.auto(env={"FROSTLINE_RUNS_MAX_AGE_H": "0", "FROSTLINE_RUNS_MAX_GB": "0"})
        self.assertTrue(
            (d / GC.SPILL_FILE).exists(), "finished does not release a kept spill"
        )
        self.assertEqual(GC.drop_spill(d, [self.lr]), 0, "nor does the session end")
        self.assertTrue((d / GC.SPILL_FILE).exists())
        self.now += (GC.SPILL_STALE_H + 1) * 3600
        t = self.now - 3600 * (GC.SPILL_STALE_H + 2)
        for x in [*d.iterdir(), d]:
            os.utime(x, (t, t))
        out = self.auto(
            env={"FROSTLINE_RUNS_MAX_AGE_H": "0", "FROSTLINE_RUNS_MAX_GB": "0"},
            force=True,
        )
        self.assertFalse((d / GC.SPILL_FILE).exists())
        self.assertFalse((d / GC.SPILL_KEPT).exists(), "the marker goes with the spill")
        self.assertEqual([r["why"] for r in out["spills"]], ["stale"])

    def test_dropping_a_kept_spill_keeps_the_records_age(self) -> None:
        # REV-2271 finding 2: the marker's unlink after the age was restored made every stale kept spill's record look new
        d = self.record(self.lr, "failed", 1, spill=MIB, finished=True)
        (d / GC.SPILL_KEPT).write_text("after() failed\n")
        t = self.now - 3600 * (GC.SPILL_STALE_H + 2)
        for x in [*d.iterdir(), d]:
            os.utime(x, (t, t))
        self.assertEqual(GC.drop_spill(d, [self.lr], force=True), MIB)
        self.assertFalse((d / GC.SPILL_KEPT).exists(), "the marker goes with the spill")
        self.assertAlmostEqual(
            os.stat(d).st_mtime,
            t,
            delta=1,
            msg="the record keeps the age of the runner's last write",
        )

    def test_the_runners_marker_name_is_the_one_gc_reads(self) -> None:
        runner = REPO / RUNNER_PY
        if not runner.is_file():
            self.skipTest(RUNNER_PY + " is outside this buildkit-only copy")
        self.assertIn(f"VIEW_SPILL_KEPT = '{GC.SPILL_KEPT}'", runner.read_text())


class Progress(Box):
    """a slow disk still gets records removed, and a pass that cannot make progress does not ask for another a minute later"""

    def slow(self, cost: float = 1.0) -> tuple[Callable[[], float], mock._patch]:
        clock_now = [0.0]

        def tree(path: str | os.PathLike, cap_files: int = 400000) -> tuple[int, bool]:
            clock_now[0] += cost  # every measurement costs a second
            return apparent_bytes(path)

        return (lambda: clock_now[0]), mock.patch.object(GC, "tree_bytes", tree)

    def test_measuring_cannot_starve_the_age_deletions(self) -> None:
        # the review probe: 30 finished records aged 30-59 h, keep 20, the cap on and the box under it, 5 s budget, 1 s per measurement
        for i in range(30):
            self.record(self.lr, f"p{i:02d}", 30 + i, size=MIB, finished=True)
        clock, patch = self.slow()
        left = []
        with patch, mock.patch.object(GC, "AUTO_KEEP_NEWEST", 20):
            for n in range(4):
                self.now += (
                    700 if n > 1 else 61 * n
                )  # a minute after a pass that left work, ten after one that did not
                out = self.auto(
                    env={"FROSTLINE_RUNS_MAX_GB": "4"}, budget_s=5.0, clock=clock
                )
                left.append(sum(1 for _ in self.lr.iterdir()))
                self.assertTrue(out["ran"], n)
        self.assertEqual(left[0] < 30, True, "the first pass removed something")
        self.assertEqual(
            sorted(p.name for p in self.lr.iterdir()),
            [f"p{i:02d}" for i in range(20)],
            "the newest 20 stay, the rest went",
        )
        self.assertTrue(all(a >= b for a, b in zip(left, left[1:], strict=False)), left)

    def test_at_least_one_record_per_pass_even_when_the_budget_is_gone(self) -> None:
        for i in range(5):
            self.record(self.lr, f"q{i}", 30 + i, size=MIB, finished=True)
        ticks = itertools.count(0, 100)  # the budget is spent before the first deletion
        with mock.patch.object(GC, "AUTO_KEEP_NEWEST", 0):
            out = self.auto(
                env={"FROSTLINE_RUNS_MAX_GB": "0"},
                budget_s=1.0,
                clock=lambda: next(ticks),
            )
        self.assertEqual(out["removed_count"], 1)
        self.assertEqual(out["deferred_count"], 4)
        self.assertTrue(json.loads((self.root / GC.AUTO_STAMP).read_text())["more"])
        with mock.patch.object(GC, "AUTO_KEEP_NEWEST", 0):
            self.now += GC.AUTO_MORE_EVERY_S + 1
            self.assertEqual(
                self.auto(
                    env={"FROSTLINE_RUNS_MAX_GB": "0"},
                    budget_s=1.0,
                    clock=lambda: next(ticks),
                )["removed_count"],
                1,
            )
        self.assertEqual(
            sum(1 for _ in self.lr.iterdir()), 3, "each pass takes the next oldest"
        )

    def test_a_pass_that_removed_nothing_does_not_ask_for_another_in_a_minute(
        self,
    ) -> None:
        for i in range(6):
            self.record(self.lr, f"s{i}", 1 + i, size=MIB, finished=True)
        clock, patch = self.slow()
        with patch, mock.patch.object(GC, "AUTO_KEEP_NEWEST", 0):
            out = self.auto(
                env={"FROSTLINE_RUNS_MAX_AGE_H": "0", "FROSTLINE_RUNS_MAX_GB": "4"},
                budget_s=2.0,
                clock=clock,
            )
        self.assertEqual(
            out["removed_count"],
            0,
            "under the cap and no time to measure it all: nothing to take",
        )
        self.assertFalse(json.loads((self.root / GC.AUTO_STAMP).read_text())["more"])

    def test_the_age_pass_runs_before_any_measuring(self) -> None:
        for i in range(3):
            self.record(self.lr, f"old{i}", 40 + i, size=MIB, finished=True)
        calls: list[list[str]] = []

        with (
            mock.patch.object(
                GC,
                "_cap_items",
                side_effect=lambda *a, **k: (
                    calls.append(sorted(p.name for p in self.lr.iterdir())) or []
                ),
            ),
            mock.patch.object(GC, "AUTO_KEEP_NEWEST", 0),
        ):
            self.auto(env={"FROSTLINE_RUNS_MAX_GB": "4"})
        self.assertEqual(
            calls, [[]], "the old records were already gone when the size pass looked"
        )

    def test_the_spill_drop_step_stops_at_the_budget_after_one(self) -> None:
        for i in range(6):
            self.record(self.lr, f"d{i}", 1 + i, spill=MIB, finished=True)
        clock_now = [0.0]

        def clock() -> float:
            clock_now[0] += 1.0
            return clock_now[0]

        done = GC.trim_spills([self.lr], set(), [], self.now, t_end=3.0, clock=clock)
        self.assertTrue(1 <= len(done) < 6, len(done))


class Refused(Box):
    def test_a_list_nothing_can_remove_stops_at_the_budget_and_does_not_ask_for_a_minute(
        self,
    ) -> None:
        for i in range(40):
            self.record(self.lr, f"r{i:02d}", 30 + i, size=MIB, finished=True)
        clock_now = [0.0]
        measured: list[str] = []

        def tree(path: str | os.PathLike, cap_files: int = 400000) -> tuple[int, bool]:
            clock_now[0] += 1.0
            measured.append(str(path))
            return apparent_bytes(path)

        with (
            mock.patch.object(GC, "tree_bytes", tree),
            mock.patch.object(GC, "AUTO_KEEP_NEWEST", 0),
            mock.patch.object(GC.shutil, "rmtree", side_effect=OSError(13, "denied")),
        ):
            out = self.auto(
                env={"FROSTLINE_RUNS_MAX_GB": "0"},
                budget_s=5.0,
                clock=lambda: clock_now[0],
            )
        self.assertEqual(out["removed_count"], 0)
        self.assertLessEqual(
            len(measured), 6, "a few attempts, then the budget stops it"
        )
        self.assertEqual(out["refused_count"], len(measured))
        self.assertGreater(out["deferred_count"], 30)
        self.assertFalse(
            json.loads((self.root / GC.AUTO_STAMP).read_text())["more"],
            "nothing was removed: no retry in a minute",
        )


class CapIncomplete(Box):
    def fill(self) -> None:
        for i in range(40):
            self.record(self.lr, f"c{i:02d}", 1 + i * 0.5, size=MIB, finished=True)

    def test_a_cap_that_ran_out_of_time_says_so(self) -> None:
        self.fill()
        clock_now = [0.0]

        def tree(path: str | os.PathLike, cap_files: int = 400000) -> tuple[int, bool]:
            clock_now[0] += 1.0
            return apparent_bytes(path)

        with mock.patch.object(GC, "tree_bytes", tree):
            out = self.auto(
                env={
                    "FROSTLINE_RUNS_MAX_AGE_H": "0",
                    "FROSTLINE_RUNS_MAX_GB": str(10 * MIB / 1e9),
                },
                budget_s=5.0,
                clock=lambda: clock_now[0],
            )
        self.assertEqual(out["removed_count"], 0)
        self.assertTrue(out["cap_incomplete"])
        self.assertTrue(
            json.loads((self.root / GC.AUTO_STAMP).read_text())["cap_incomplete"]
        )

    def test_a_cap_that_was_checked_does_not(self) -> None:
        self.fill()
        with mock.patch.object(GC, "AUTO_KEEP_NEWEST", 3):
            out = self.auto(
                env={
                    "FROSTLINE_RUNS_MAX_AGE_H": "0",
                    "FROSTLINE_RUNS_MAX_GB": str(10 * MIB / 1e9),
                }
            )
        self.assertNotIn("cap_incomplete", out)
        self.assertFalse(
            json.loads((self.root / GC.AUTO_STAMP).read_text())["cap_incomplete"]
        )

    def test_a_cap_with_no_time_left_to_start_says_so(self) -> None:
        self.fill()
        ticks = itertools.count(0, 100)
        out = self.auto(
            env={"FROSTLINE_RUNS_MAX_AGE_H": "0", "FROSTLINE_RUNS_MAX_GB": "4"},
            budget_s=1.0,
            clock=lambda: next(ticks),
        )
        self.assertTrue(out["cap_incomplete"])

    def test_the_cap_off_is_never_incomplete(self) -> None:
        self.fill()
        out = self.auto(
            env={"FROSTLINE_RUNS_MAX_AGE_H": "0", "FROSTLINE_RUNS_MAX_GB": "0"}
        )
        self.assertNotIn("cap_incomplete", out)


class Stderr(Box):
    """a finished launch record's stderr.log is cut to head + marker + tail"""

    K = 8 * MIB

    def noisy(
        self, name: str = "noisy", size: int = 20 * MIB, finished: bool | None = True
    ) -> Path:
        d = self.record(self.lr, name, 3, finished=finished)
        head, tail = b"H" * self.K, b"T" * self.K
        (d / "stderr.log").write_bytes(head + b"M" * (size - 2 * self.K) + tail)
        os.chmod(d / "stderr.log", 0o640)
        t = self.now - 3 * 3600
        os.utime(d / "stderr.log", (t, t))
        os.utime(d, (t, t))
        return d

    def run_pass(self) -> dict:
        return self.auto(
            env={"FROSTLINE_RUNS_MAX_AGE_H": "0", "FROSTLINE_RUNS_MAX_GB": "0"}
        )

    def test_head_and_tail_stay_with_a_marker_between(self) -> None:
        d = self.noisy()
        folder, mtime = (d.stat().st_mtime_ns, (d / "stderr.log").stat().st_mtime_ns)
        out = self.run_pass()
        data = (d / "stderr.log").read_bytes()
        self.assertEqual(data[: self.K], b"H" * self.K)
        self.assertEqual(data[-self.K :], b"T" * self.K)
        middle = data[self.K : -self.K]
        self.assertIn(b"frostline gc:", middle)
        self.assertIn(str(20 * MIB - 2 * self.K).encode(), middle)
        self.assertLess(len(middle), 200)
        self.assertEqual(
            [r["bytes"] for r in out["stderr_trimmed"]],
            [20 * MIB - 2 * self.K - len(middle)],
        )
        self.assertEqual(out["freed_bytes"], out["stderr_trimmed"][0]["bytes"])
        self.assertEqual(stat.S_IMODE((d / "stderr.log").stat().st_mode), 0o640)
        self.assertEqual(
            (d / "stderr.log").stat().st_mtime_ns, mtime, "the file keeps its time"
        )
        self.assertEqual(d.stat().st_mtime_ns, folder, "and the record keeps its age")
        self.assertEqual(
            sorted(p.name for p in d.iterdir()),
            ["result.json", "stderr.log"],
            "no temporary file is left",
        )

    def test_it_is_done_once(self) -> None:
        d = self.noisy()
        self.run_pass()
        before = (d / "stderr.log").read_bytes()
        self.now += 700
        out = self.run_pass()
        self.assertEqual(out["stderr_trimmed"], [])
        self.assertEqual((d / "stderr.log").read_bytes(), before)

    def test_a_small_log_and_a_log_just_over_the_keep_are_left(self) -> None:
        small = self.noisy("small", 2 * self.K)
        edge = self.noisy("edge", 2 * self.K + 4096)
        self.assertEqual(self.run_pass()["stderr_trimmed"], [])
        self.assertEqual((small / "stderr.log").stat().st_size, 2 * self.K)
        self.assertEqual((edge / "stderr.log").stat().st_size, 2 * self.K + 4096)

    def test_unfinished_pinned_live_and_held_records_are_not_touched(self) -> None:
        running = self.noisy("running", finished=False)
        bare = self.noisy("bare", finished=None)
        pinned = self.noisy("pinned")
        (pinned / "PINNED").write_text("keep\n")
        live = self.noisy("live")
        out = self.auto(
            live=[str(live)],
            env={"FROSTLINE_RUNS_MAX_AGE_H": "0", "FROSTLINE_RUNS_MAX_GB": "0"},
        )
        self.assertEqual(out["stderr_trimmed"], [])
        for d in (running, bare, pinned, live):
            self.assertEqual((d / "stderr.log").stat().st_size, 20 * MIB, d.name)

    def test_the_trim_alone_needs_the_runner_to_have_finished(self) -> None:
        running = self.noisy("running", finished=False)
        self.assertEqual(GC.trim_stderr([self.lr], set(), [], self.now), [])
        self.assertEqual((running / "stderr.log").stat().st_size, 20 * MIB)

    def test_a_link_is_not_followed(self) -> None:
        d = self.record(self.lr, "linked", 3, finished=True)
        victim = self.root / "victim.log"
        victim.write_bytes(b"v" * (20 * MIB))
        os.symlink(victim, d / "stderr.log")
        self.run_pass()
        self.assertEqual(victim.stat().st_size, 20 * MIB)
        self.assertTrue(os.path.islink(d / "stderr.log"))

    def test_the_budget_stops_it_after_one(self) -> None:
        for i in range(4):
            self.noisy(f"n{i}")
        ticks = itertools.count(
            100, 100
        )  # the budget is spent when the second record comes up
        out = GC.trim_stderr(
            [self.lr], set(), [], self.now, t_end=1.0, clock=lambda: next(ticks)
        )
        self.assertEqual(len(out), 1)

    def test_a_failure_leaves_the_log_whole_and_no_temporary_file(self) -> None:
        d = self.noisy()
        with mock.patch.object(GC.os, "replace", side_effect=OSError(5, "io")):
            GC.trim_stderr([self.lr], set(), [], self.now)
        self.assertEqual((d / "stderr.log").stat().st_size, 20 * MIB)
        self.assertFalse((d / ".stderr.log.trim").exists())

    def lined(self, name: str = "lined", lines: int = 400000) -> tuple[Path, bytes]:
        d = self.record(self.lr, name, 3, finished=True)
        data = b"".join(
            b"line %07d darling: some diagnostic text here\n" % i for i in range(lines)
        )
        (d / "stderr.log").write_bytes(data)
        t = self.now - 3 * 3600
        os.utime(d / "stderr.log", (t, t))
        return d, data

    def test_the_cut_is_on_line_boundaries_and_the_marker_says_where_the_tail_was(
        self,
    ) -> None:
        d, data = self.lined()
        self.assertGreater(len(data), 2 * self.K + 4096)
        self.run_pass()
        new = (d / "stderr.log").read_bytes()
        marker_at = new.index(b"frostline gc:")
        head, rest = new[:marker_at], new[marker_at:]
        marker, tail = rest[: rest.index(b"\n") + 1], rest[rest.index(b"\n") + 1 :]
        self.assertTrue(
            head.endswith(b"\n") and head.startswith(b"line 0000000"),
            "the head ends on a whole line, with no blank line before the marker",
        )
        self.assertTrue(
            tail.startswith(b"line ") and tail.endswith(b"\n"),
            "the tail starts on a whole line",
        )
        self.assertEqual(data[: len(head)], head)
        at = int(marker.split(b"the next line is at byte ")[1].split(b" ")[0])
        self.assertEqual(
            data[at:], tail, "the marker names where the tail began in the original"
        )
        self.assertEqual(
            int(marker.split()[2]), at - len(head), "and how many bytes were removed"
        )
        self.assertLessEqual(len(head), self.K)
        self.assertLessEqual(len(tail), self.K)
        self.assertEqual(new.count(b"\n\n"), 0)

    def test_a_log_with_no_newline_gets_the_marker_on_its_own_line(self) -> None:
        d = self.noisy()
        self.run_pass()
        data = (d / "stderr.log").read_bytes()
        self.assertEqual(data[self.K : self.K + 14], b"\nfrostline gc:")
        self.assertTrue(data[self.K :].split(b"T")[0].endswith(b"\n"))

    def test_the_last_session_of_a_device_is_not_cut(self) -> None:
        d = self.noisy("last")
        out = self.auto(
            protected=[str(d)],
            env={"FROSTLINE_RUNS_MAX_AGE_H": "0", "FROSTLINE_RUNS_MAX_GB": "0"},
        )
        self.assertEqual(out["stderr_trimmed"], [])
        self.assertEqual(
            (d / "stderr.log").stat().st_size,
            20 * MIB,
            "in protected, not live: kept whole",
        )

    def test_the_protected_alias_spelling_counts(self) -> None:
        d = self.noisy("aliased")
        alias = self.root / "alias-root"
        os.symlink(self.lr, alias)
        self.assertEqual(GC.trim_stderr([alias], set(), [str(d)], self.now), [])
        self.assertEqual((d / "stderr.log").stat().st_size, 20 * MIB)

    def test_a_log_written_in_the_last_fifteen_minutes_is_not_cut(self) -> None:
        d = self.noisy("fresh")
        for age_s, cut in ((5, False), (14 * 60, False), (16 * 60, True)):
            t = self.now - age_s
            os.utime(d / "stderr.log", (t, t))
            self.assertEqual(
                bool(GC.trim_stderr([self.lr], set(), [], self.now)), cut, age_s
            )
            if cut:
                break

    def test_a_disk_without_room_for_the_copy_is_left_alone(self) -> None:
        d = self.noisy("tight")
        small = (
            os.statvfs_result((4096, 4096, 100000, 100, 100, 0, 0, 0, 0, 255))
            if hasattr(os, "statvfs_result")
            else None
        )
        self.assertIsNotNone(small)
        with mock.patch.object(GC.os, "statvfs", return_value=small):
            self.assertEqual(GC.trim_stderr([self.lr], set(), [], self.now), [])
        self.assertEqual((d / "stderr.log").stat().st_size, 20 * MIB)
        self.assertEqual(
            len(GC.trim_stderr([self.lr], set(), [], self.now)),
            1,
            "with room it is cut",
        )

    def test_what_the_age_pass_removes_is_not_cut_first(self) -> None:
        old = self.noisy("old")
        t = self.now - 40 * 3600
        for x in (old / "stderr.log", old / "result.json", old):
            os.utime(x, (t, t))
        cut: list[bool] = []
        real = GC._trim_one

        def watching(path: Path, keep: int) -> tuple[int, int]:
            cut.append(True)
            return real(path, keep)

        with (
            mock.patch.object(GC, "_trim_one", watching),
            mock.patch.object(GC, "AUTO_KEEP_NEWEST", 0),
        ):
            out = self.auto(env={"FROSTLINE_RUNS_MAX_GB": "0"})
        self.assertFalse(old.exists())
        self.assertEqual(
            (cut, out["stderr_trimmed"]), ([], []), "removed, not copied first"
        )

    def test_small_logs_cost_no_result_json_read(self) -> None:
        for i in range(5):
            d = self.record(self.lr, f"s{i}", 3, finished=True)
            (d / "stderr.log").write_bytes(b"x" * 1000)
        with mock.patch.object(GC, "_finished", side_effect=AssertionError("read")):
            self.assertEqual(GC.trim_stderr([self.lr], set(), [], self.now), [])

    def test_the_budget_is_checked_before_every_cut_even_after_a_failure(self) -> None:
        for i in range(4):
            self.noisy(f"n{i}")
        calls: list[Path] = []
        status: dict = {}
        ticks = itertools.count(100, 100)

        def failing(path: Path, keep: int) -> tuple[int, int]:
            calls.append(path)
            raise OSError(5, "io")

        with mock.patch.object(GC, "_trim_one", failing):
            out = GC.trim_stderr(
                [self.lr],
                set(),
                [],
                self.now,
                t_end=1.0,
                clock=lambda: next(ticks),
                status=status,
            )
        self.assertEqual(
            (len(calls), out, status),
            (1, [], {"deferred": True}),
            "one attempt, then the budget stops it",
        )

    def test_a_deferred_cut_asks_for_another_pass_soon(self) -> None:
        for i in range(4):
            self.noisy(f"n{i}")
        ticks = itertools.count(0, 100)
        env = {"FROSTLINE_RUNS_MAX_AGE_H": "0", "FROSTLINE_RUNS_MAX_GB": "0"}
        out = self.auto(env=env, budget_s=150.0, clock=lambda: next(ticks))
        self.assertTrue(out["stderr_deferred"])
        self.assertTrue(json.loads((self.root / GC.AUTO_STAMP).read_text())["more"])
        self.now += GC.AUTO_MORE_EVERY_S + 1
        ticks2 = itertools.count(0, 1)
        out2 = self.auto(env=env, budget_s=1000.0, clock=lambda: next(ticks2))
        self.assertFalse(json.loads((self.root / GC.AUTO_STAMP).read_text())["more"])
        self.assertEqual(len(out["stderr_trimmed"]) + len(out2["stderr_trimmed"]), 4)

    def test_a_record_that_finished_in_the_last_fifteen_minutes_is_not_cut(
        self,
    ) -> None:
        d = self.noisy("justdone")  # the log has been quiet for 3 h
        for age_s, cut in ((5, False), (14 * 60, False), (16 * 60, True)):
            t = self.now - age_s
            os.utime(d / "result.json", (t, t))
            self.assertEqual(
                bool(GC.trim_stderr([self.lr], set(), [], self.now)), cut, age_s
            )
            if cut:
                break

    def test_one_huge_line_keeps_its_first_and_last_bytes_not_almost_nothing(
        self,
    ) -> None:
        d = self.record(self.lr, "huge", 3, finished=True)
        data = b"first\n" + b"x" * (30 * MIB) + b"\nlast\n"
        (d / "stderr.log").write_bytes(data)
        t = self.now - 3 * 3600
        os.utime(d / "stderr.log", (t, t))
        self.assertEqual(len(GC.trim_stderr([self.lr], set(), [], self.now)), 1)
        new = (d / "stderr.log").read_bytes()
        self.assertGreater(
            len(new), 2 * self.K, "the first and last 8 MiB are kept, not 11 bytes"
        )
        self.assertLess(len(new), 2 * self.K + 300)
        self.assertTrue(new.startswith(b"first\n"))
        self.assertTrue(new.endswith(b"x\nlast\n"))
        self.assertIn(
            b"\nfrostline gc:",
            new,
            "no newline in the head: the marker gets its own line",
        )

    def test_the_cut_is_on_disk_before_it_replaces_the_log(self) -> None:
        self.noisy("durable")
        order: list[str] = []
        real_replace, real_fsync = os.replace, os.fsync

        def replace(a: str | os.PathLike, b: str | os.PathLike) -> None:
            order.append("replace")
            real_replace(a, b)

        def fsync(fd: int) -> None:
            order.append("fsync")
            real_fsync(fd)

        with (
            mock.patch.object(GC.os, "replace", replace),
            mock.patch.object(GC.os, "fsync", fsync),
        ):
            self.assertEqual(len(GC.trim_stderr([self.lr], set(), [], self.now)), 1)
        self.assertEqual(order, ["fsync", "replace"])

    def test_a_stale_temporary_or_a_link_in_its_place_does_not_block_or_get_followed(
        self,
    ) -> None:
        d = self.noisy("stale")
        victim = self.root / "victim"
        victim.write_text("keep")
        os.symlink(victim, d / ".stderr.log.trim")
        self.assertEqual(len(GC.trim_stderr([self.lr], set(), [], self.now)), 1)
        self.assertEqual(victim.read_text(), "keep")
        self.assertFalse(os.path.lexists(d / ".stderr.log.trim"))
        e = self.noisy("stale2")
        (e / ".stderr.log.trim").write_bytes(b"left by a pass that died")
        self.assertEqual(len(GC.trim_stderr([self.lr], set(), [], self.now)), 1)
        self.assertLess((e / "stderr.log").stat().st_size, 17 * MIB)

    def test_the_trimmed_records_count_under_the_size_cap(self) -> None:
        for i in range(3):
            self.noisy(f"n{i}")
        before = self.total()
        self.run_pass()
        self.assertLess(self.total(), before - 3 * 3 * MIB)


class Full(Box):
    """finished is read from the end of result.json, whatever its size"""

    def test_a_large_full_record_result_counts_as_finished(self) -> None:
        d = self.record(self.lr, "full", 3, finished=None)
        (d / "result.json").write_text(
            json.dumps(
                {"lists": ["x" * 100] * 400000, "finished_utc": "2026-11-25T11:00:00Z"}
            )
        )
        self.assertGreater((d / "result.json").stat().st_size, GC.RESULT_TAIL * 100)
        self.assertTrue(GC._finished(d))
        self.assertFalse(GC._running(d, self.now))

    def test_a_large_unfinished_result_is_still_running(self) -> None:
        d = self.record(self.lr, "live", 3, finished=None)
        (d / "result.json").write_text(
            json.dumps({"finished_utc_note": "x", "lists": ["y"] * 400000})
        )
        self.assertTrue(GC._running(d, self.now))

    def test_a_marker_buried_in_the_middle_is_not_the_runner_finishing(self) -> None:
        d = self.record(self.lr, "nested", 3, finished=None)
        (d / "result.json").write_text(
            json.dumps(
                {
                    "nested": {"finished_utc": "x"},
                    "pad": "z" * (GC.RESULT_TAIL * 2),
                    "status": "running",
                }
            )
        )
        self.assertTrue(
            GC._running(d, self.now),
            "an old key deep in the file does not release the hold",
        )


class Mtime(Box):
    def test_dropping_a_spill_does_not_restart_the_clock_of_a_crashed_record(
        self,
    ) -> None:
        d = self.record(
            self.lr,
            "crashed",
            GC.SPILL_STALE_H + 1,
            size=MIB,
            spill=MIB,
            finished=False,
        )
        self.auto(env={"FROSTLINE_RUNS_MAX_AGE_H": "0", "FROSTLINE_RUNS_MAX_GB": "0"})
        self.assertFalse((d / GC.SPILL_FILE).exists())
        self.assertFalse(
            GC._running(d, self.now), "the unlink moved the folder's own time only"
        )
        with mock.patch.object(GC, "AUTO_KEEP_NEWEST", 0):
            self.auto(env={"FROSTLINE_RUNS_MAX_GB": "0"}, force=True)
        self.assertFalse(d.exists(), "gone on the next pass, not 26 h later")


class Pass(Box):
    def test_at_most_one_pass_in_ten_minutes_and_force_overrides(self) -> None:
        first = self.auto()
        self.assertTrue(first["ran"])
        stamp = json.loads((self.root / GC.AUTO_STAMP).read_text())
        self.assertEqual(stamp["t"], self.now)
        second = self.auto()
        self.assertEqual(second["ran"], False)
        self.assertIn("ran 0 s ago", second["skipped"])
        self.assertTrue(self.auto(force=True)["ran"])
        later = GC.auto(
            self.root, self.runs, self.lr, [], [], set(), env={}, now=self.now + 601
        )
        self.assertTrue(later["ran"])

    def test_the_off_switch(self) -> None:
        d = self.record(self.lr, "done", 40, spill=MIB, finished=True)
        out = self.auto(env={"FROSTLINE_GC_AUTO": "0"})
        self.assertFalse(out["ran"])
        self.assertTrue(d.exists() and (d / GC.SPILL_FILE).exists())
        self.assertFalse((self.root / GC.AUTO_STAMP).exists())

    def test_a_pass_already_running_is_not_joined(self) -> None:
        import fcntl

        fd = os.open(self.root / "gc-auto.lock", os.O_WRONLY | os.O_CREAT, 0o600)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX)
        with mock.patch.object(GC.time, "sleep") as waits:
            self.assertEqual(self.auto()["skipped"], "another pass is running")
        waits.assert_not_called()

    def joined(self, held_s: float, stamped: bool) -> tuple[dict, float, list[float]]:
        """a pass with JOIN and 5 s, beside one that holds the lock for HELD_S -> (its answer, when it ended, the T_END it worked with)"""
        stamp, at = self.root / GC.AUTO_STAMP, [0.0]
        stamp.unlink(missing_ok=True)

        def sleep(s: float) -> None:
            at[0] += s
            if at[0] >= held_s:
                if stamped:
                    stamp.write_text(json.dumps({"t": self.now}))
                fcntl.flock(other, fcntl.LOCK_UN)

        with (
            open(self.root / "gc-auto.lock", "w") as other,
            mock.patch.object(GC.time, "sleep", sleep),
            mock.patch.object(GC, "trim_spills", return_value=[]) as trims,
        ):
            fcntl.flock(other, fcntl.LOCK_EX)
            out = GC.auto(
                self.root,
                self.runs,
                self.lr,
                [],
                [],
                set(),
                env={},
                now=self.now,
                budget_s=5.0,
                clock=lambda: at[0],
                join=True,
            )
        return out, at[0], [c.args[4] for c in trims.call_args_list]

    def test_a_call_without_room_waits_for_the_pass_that_runs(self) -> None:
        """within its own budget, and the wait counts to it: what it does itself ends when it would have ended alone"""
        for held_s, stamped, said in (
            (3, False, None),  # that pass ended without a word: this one runs
            (3, True, "ran 0 s ago"),
            (99, False, "another pass is running"),
        ):
            with self.subTest(held_s=held_s, stamped=stamped):
                out, ended, worked_to = self.joined(held_s, stamped)
                self.assertEqual((out["ran"], out.get("skipped")), (not said, said))
                self.assertAlmostEqual(ended, min(held_s, 5.0), delta=0.06)
                self.assertEqual(worked_to, [] if said else [5.0])

    def test_the_budget_is_counted_by_a_clock_that_nobody_sets(self) -> None:
        """the machine's clock went back an hour while a call waited: it waited as long as the other pass took, not its five seconds"""
        self.assertIs(
            inspect.signature(GC.auto).parameters["clock"].default, time.monotonic
        )

    def test_what_is_pinned_while_a_call_waits_stays(self) -> None:
        """the caller read the pins before the wait"""
        pins = self.root / "gc-pins.json"
        for text, names in (('{"pins": ["kept"]}', {"mine", "kept"}), ("{", None)):
            (self.root / GC.AUTO_STAMP).unlink(missing_ok=True)
            pins.unlink(missing_ok=True)
            with (
                self.subTest(text=text),
                open(self.root / "gc-auto.lock", "w") as other,
                mock.patch.object(GC, "trim_spills", return_value=[]) as trims,
            ):
                fcntl.flock(other, fcntl.LOCK_EX)

                def sleep(_s: float, text: str = text, other: IO[str] = other) -> None:
                    pins.write_text(text)
                    fcntl.flock(other, fcntl.LOCK_UN)

                with mock.patch.object(GC.time, "sleep", sleep):
                    out = GC.auto(
                        self.root,
                        self.runs,
                        self.lr,
                        [],
                        [],
                        {"mine"},
                        env={},
                        now=self.now,
                        join=True,
                    )
                self.assertEqual((out["ran"], "error" in out), (bool(names), not names))
                if names:
                    self.assertLessEqual(names, trims.call_args.args[1])

    def test_a_failure_inside_the_pass_is_reported_not_raised(self) -> None:
        with mock.patch.object(GC, "trim_spills", side_effect=RuntimeError("boom")):
            out = self.auto()
        self.assertTrue(out["ran"])
        self.assertIn("boom", out["error"])
        self.assertTrue(
            (self.root / GC.AUTO_STAMP).exists(),
            "a failing pass still waits its ten minutes",
        )

    def test_a_record_it_cannot_remove_is_left_and_reported(self) -> None:
        self.record(self.lr, "old", 40, size=MIB)
        with (
            mock.patch.object(GC.shutil, "rmtree", side_effect=OSError(13, "denied")),
            mock.patch.object(GC, "AUTO_KEEP_NEWEST", 0),
        ):
            out = self.auto(env={"FROSTLINE_RUNS_MAX_GB": "0"})
        self.assertEqual((out["removed_count"], out["refused_count"]), (0, 1))
        self.assertTrue((self.lr / "old").exists())


class Index(Box):
    """go-port-lifecycle round 9 (MEASURED, lab 6): a pass stat'ed every file directly in every record three times (the age rule,
    the held list, the size rule) and walked every record's tree for the size rule, ~1.6 M stats and 4.5 s warm, every pass. The
    facts index (STATE/gc-index.json) measures a record once and again only when its folder changed or it may still be written;
    the facts only nominate, and a record is checked on the spot before it goes."""

    def counting(self) -> tuple[dict, list]:
        calls = {"entry": 0, "tree": 0}
        entry, tree = GC._entry_change, GC.tree_bytes

        def count_entry(p: Path) -> float:
            calls["entry"] += 1
            return entry(p)

        def count_tree(
            p: str | os.PathLike, cap_files: int = 400000
        ) -> tuple[int, bool]:
            calls["tree"] += 1
            return tree(p, cap_files)

        return calls, [
            mock.patch.object(GC, "_entry_change", count_entry),
            mock.patch.object(GC, "tree_bytes", count_tree),
        ]

    def passes(self, n: int, env: dict | None = None) -> list[dict]:
        calls, patches = self.counting()
        out = []
        with patches[0], patches[1]:
            for _ in range(n):
                before = dict(calls)
                r = self.auto(env=env or {"FROSTLINE_RUNS_MAX_GB": "4"}, force=True)
                r["calls"] = {k: calls[k] - before[k] for k in calls}
                out.append(r)
        return out

    def test_a_pass_over_unchanged_records_reads_no_record_again(self) -> None:
        for i in range(8):
            self.record(self.lr, f"f{i}", 1 + i, size=1000, finished=True)
            self.record(self.runs, f"r{i}", 1 + i, size=1000, finished=None)
        first, second = self.passes(2)
        self.assertEqual(
            first["calls"],
            {"entry": 16, "tree": 16},
            "the first pass measures each record once",
        )
        self.assertEqual(
            second["calls"],
            {"entry": 0, "tree": 0},
            "the next one reads only the folders",
        )
        self.assertEqual(second["records"], {"count": 16, "measured": 0})
        self.assertEqual(first["running_records"], second["running_records"])

    def test_a_record_whose_folder_changed_is_measured_again(self) -> None:
        d = self.record(self.lr, "f0", 2, size=1000, finished=True)
        self.record(self.lr, "f1", 3, size=1000, finished=True)
        self.passes(1)
        seen = d.stat().st_ctime_ns
        while (
            d.stat().st_ctime_ns == seen
        ):  # the index tells a change by it, and its clock ticks every 1 to 10 ms
            (d / "more.log").unlink(missing_ok=True)
            (d / "more.log").write_bytes(b"x" * 5000)
        _, again = self.passes(1) + self.passes(1)
        index = json.loads((self.root / GC.INDEX_FILE).read_text())["records"]
        self.assertEqual(
            index[str(d)]["bytes"],
            6000 + len((d / "result.json").read_bytes()),
            "its new size is the one kept",
        )
        self.assertEqual(again["calls"], {"entry": 0, "tree": 0})

    def test_a_record_that_may_still_be_written_is_measured_again_within_the_refresh_cap(
        self,
    ) -> None:
        for i in range(GC.INDEX_REFRESH + 6):
            self.record(self.lr, f"u{i:03d}", 1, size=10, finished=False)
        self.passes(1)
        self.assertEqual(
            self.passes(1)[0]["calls"]["entry"], 0, "not before INDEX_REMEASURE_S"
        )
        for d in (
            self.lr.iterdir()
        ):  # each runner wrote more, in place: no folder time moves
            with (d / "stderr.log").open("ab") as f:
                f.write(b"y" * 100)
        self.now += GC.INDEX_REMEASURE_S + 1
        later = self.passes(1)[0]
        self.assertEqual(
            later["calls"]["entry"], GC.INDEX_REFRESH, "at most INDEX_REFRESH a pass"
        )
        index = json.loads((self.root / GC.INDEX_FILE).read_text())["records"]
        grown = 110 + len((self.lr / "u000" / "result.json").read_bytes())
        self.assertEqual(
            sum(1 for r in index.values() if r.get("bytes") == grown),
            GC.INDEX_REFRESH,
            "a record measured again is sized again (REV-2271 M15)",
        )

    def test_a_record_written_since_it_was_measured_is_not_removed(self) -> None:
        """a writer that appends to a file changes no folder time: the index still says old, the check on the spot says young"""
        with mock.patch.object(GC, "AUTO_KEEP_NEWEST", 0):
            d = self.record(self.lr, "w0", 30, size=1000, finished=False)
            self.now -= 20 * 3600  # measured 20 h ago: 10 h old then
            self.passes(1, env={"FROSTLINE_RUNS_MAX_GB": "0"})
            self.now += 20 * 3600
            t = self.now - 600  # its runner wrote ten minutes ago
            os.utime(d / "stderr.log", (t, t))
            out = self.passes(1, env={"FROSTLINE_RUNS_MAX_GB": "0"})[0]
        self.assertTrue(d.exists())
        self.assertEqual(out["removed_count"], 0)

    def test_a_stale_index_takes_nothing_the_rules_keep(self) -> None:
        """the same records and bounds, with and without an index: the same records go"""

        def make() -> None:
            for i in range(30):
                self.record(self.lr, f"s{i:02d}", 20 + i, size=MIB, finished=True)
                self.record(
                    self.runs, f"r{i:02d}", 20 + i, size=MIB // 2, finished=None
                )

        env = {"FROSTLINE_RUNS_MAX_GB": str(10 * MIB / 1e9)}
        make()
        self.auto(env=env, force=True)
        with_index = sorted(
            p.name for root in (self.runs, self.lr) for p in root.iterdir()
        )
        for root in (self.runs, self.lr):
            for p in root.iterdir():
                shutil.rmtree(p)
        (self.root / GC.INDEX_FILE).unlink()
        make()
        self.passes(
            1, env={"FROSTLINE_RUNS_MAX_GB": "0", "FROSTLINE_RUNS_MAX_AGE_H": "0"}
        )  # an index, nothing removed
        self.auto(env=env, force=True)
        self.assertEqual(
            sorted(p.name for root in (self.runs, self.lr) for p in root.iterdir()),
            with_index,
        )

    def test_a_bad_index_is_read_as_none(self) -> None:
        self.record(self.lr, "old", 40, size=1000, finished=True)
        (self.root / GC.INDEX_FILE).write_text("{not json")
        with mock.patch.object(GC, "AUTO_KEEP_NEWEST", 0):
            out = self.auto(env={"FROSTLINE_RUNS_MAX_GB": "4"}, force=True)
        self.assertEqual(out["removed_count"], 1)
        self.assertEqual(
            json.loads((self.root / GC.INDEX_FILE).read_text())["records"], {}
        )

    def test_a_cut_log_is_measured_again(self) -> None:
        d = self.record(self.lr, "big", 2, size=3 * GC.STDERR_KEEP, finished=True)
        first = self.passes(
            1, env={"FROSTLINE_RUNS_MAX_GB": "4", "FROSTLINE_RUNS_MAX_AGE_H": "0"}
        )[0]
        self.assertTrue(first["stderr_trimmed"])
        self.passes(1)
        index = json.loads((self.root / GC.INDEX_FILE).read_text())["records"]
        self.assertEqual(index[str(d)]["bytes"], GC.tree_bytes(d)[0])

    def test_a_spill_dropped_this_pass_does_not_reorder_keep(self) -> None:
        """REV-2271 finding 1: dropping a spill that was a record's newest entry makes it older than its fact; the age rule leaves
        it to the next pass rather than let it hold a KEEP slot over a record that is really newer"""
        x = self.record(
            self.lr, "x", 40, size=10, finished=False
        )  # a runner from before the lock, killed
        (x / GC.SPILL_FILE).write_bytes(b"s" * 100)
        t = self.now - 25 * 3600
        for p in (x / GC.SPILL_FILE, x):
            os.utime(p, (t, t), follow_symlinks=False)
        w = self.record(self.lr, "w", 30, size=10, finished=True)
        with mock.patch.object(GC, "AUTO_KEEP_NEWEST", 1):
            self.auto(
                env={"FROSTLINE_RUNS_MAX_GB": "4", "FROSTLINE_RUNS_MAX_AGE_H": "1000"},
                force=True,
            )
            self.assertTrue(
                (x / GC.SPILL_FILE).exists(), "measured while its spill may be read"
            )
            self.now += 2 * 3600  # the spill is stale now: this pass drops it
            self.auto(
                env={"FROSTLINE_RUNS_MAX_GB": "4", "FROSTLINE_RUNS_MAX_AGE_H": "2"},
                force=True,
            )
        self.assertFalse((x / GC.SPILL_FILE).exists())
        self.assertTrue(w.exists(), "w is the newest record: the one KEEP keeps")

    def keep_rank(self, env: dict) -> Path:
        """b is indexed as the older record, then written in place (no folder time moves) so it is the newer one"""
        self.record(self.lr, "a", 30, size=MIB, finished=True)
        b = self.record(self.lr, "b", 40, size=MIB, finished=True)
        with mock.patch.object(GC, "AUTO_KEEP_NEWEST", 1):
            self.auto(
                env={"FROSTLINE_RUNS_MAX_GB": "4", "FROSTLINE_RUNS_MAX_AGE_H": "1000"},
                force=True,
            )
            with (b / "stderr.log").open("ab") as f:
                f.write(b"z")
            t = self.now - 26 * 3600
            os.utime(b / "stderr.log", (t, t))
            self.auto(env=env, force=True)
        return b

    def test_the_age_rule_checks_the_newest_kept_on_the_spot(self) -> None:
        """REV-2271 finding 4: the record the facts rank past KEEP is checked against the kept one's time before it goes"""
        b = self.keep_rank(
            {"FROSTLINE_RUNS_MAX_GB": "4", "FROSTLINE_RUNS_MAX_AGE_H": "2"}
        )
        self.assertTrue(b.exists(), "b is now newer than the record KEEP kept")

    def test_the_size_rule_checks_the_newest_kept_on_the_spot(self) -> None:
        b = self.keep_rank(
            {"FROSTLINE_RUNS_MAX_GB": str(MIB / 1e9), "FROSTLINE_RUNS_MAX_AGE_H": "0"}
        )
        self.assertTrue(b.exists(), "b is now newer than the record KEEP kept")

    def test_a_nominated_record_is_checked_on_the_spot(self) -> None:
        """the facts only nominate: _still_due reads the record again for its age, the newest KEEP and a live runner"""
        old = self.record(self.lr, "old", 5, size=10, finished=True)
        young = self.record(self.lr, "young", 0.1, size=10, finished=True)
        live = self.record(self.lr, "live", 5, size=10, finished=False)
        t_old = self.now - 5 * 3600

        def item(d: Path, **kw: object) -> dict:
            return {
                "kind": "launch",
                "path": str(d),
                "min_age_h": 1.0,
                "after": None,
                **kw,
            }

        self.assertTrue(GC._still_due(item(old), self.now))
        self.assertFalse(GC._still_due(item(young), self.now), "under its minimum age")
        self.assertFalse(
            GC._still_due(item(old, after=t_old - 60), self.now),
            "changed after the newest record the rule keeps",
        )
        self.assertTrue(GC._still_due(item(old, after=t_old + 60), self.now))
        self.now = t_old + (GC.SPILL_STALE_H - 1) * 3600  # its runner may be alive
        self.assertFalse(
            GC._still_due(item(live), self.now), "a runner that may be alive"
        )
        self.assertTrue(GC._still_due(item(live, kind="run"), self.now))

    def test_a_record_gc_spilled_leaves_this_passes_sums(self) -> None:
        """a spill removed in this pass leaves the record's measured size stale: the record is out of this pass's size sums
        (and measured again next pass), so it cannot push an older record past the bound"""
        with mock.patch.object(GC, "AUTO_KEEP_NEWEST", 0):
            a = self.record(
                self.lr, "a", 1, size=MIB // 2, spill=2 * MIB, finished=False
            )
            b = self.record(self.lr, "b", 3, size=MIB, finished=True)
            env = {
                "FROSTLINE_RUNS_MAX_GB": str(1.6 * MIB / 1e9),
                "FROSTLINE_RUNS_MAX_AGE_H": "0",
            }
            self.auto(
                env={
                    "FROSTLINE_RUNS_MAX_GB": str(10 * MIB / 1e9),
                    "FROSTLINE_RUNS_MAX_AGE_H": "0",
                },
                force=True,
            )  # measured
            self.assertTrue(
                (a / GC.SPILL_FILE).exists(), "a's runner may be alive: its spill stays"
            )
            self.assertGreater(
                json.loads((self.root / GC.INDEX_FILE).read_text())["records"][str(a)][
                    "bytes"
                ],
                2 * MIB,
            )
            (a / "result.json").write_text(
                json.dumps({"status": "ok", "finished_utc": "2026-11-25T11:00:00Z"})
            )
            t = self.now - 3600
            os.utime(a / "result.json", (t, t))
            out = self.auto(env=env, force=True)
        self.assertTrue(out["spills"], "a's spill went this pass")
        self.assertTrue(b.exists(), "a's old size did not count")
        self.assertEqual(out["removed_count"], 0)

    def test_a_record_not_due_on_the_spot_is_measured_again(self) -> None:
        with mock.patch.object(GC, "AUTO_KEEP_NEWEST", 0):
            d = self.record(self.lr, "w0", 30, size=1000, finished=True)
            self.now -= 20 * 3600
            self.passes(
                1, env={"FROSTLINE_RUNS_MAX_GB": "0", "FROSTLINE_RUNS_MAX_AGE_H": "0"}
            )
            self.now += 20 * 3600
            t = self.now - 600  # written ten minutes ago: the index still says 10 h
            os.utime(d / "stderr.log", (t, t))
            out = self.passes(1, env={"FROSTLINE_RUNS_MAX_GB": "0"})[0]
            again = self.passes(1, env={"FROSTLINE_RUNS_MAX_GB": "0"})[0]
        self.assertTrue(d.exists())
        self.assertEqual(out["removed_count"], 0)
        self.assertEqual(again["records"]["measured"], 1, "its facts were dropped")

    def test_records_past_the_size_bound_that_cannot_go_are_not_measured(self) -> None:
        with mock.patch.object(GC, "AUTO_KEEP_NEWEST", 1):
            self.record(self.lr, "a", 1, size=2 * MIB, finished=True)
            self.record(self.lr, "b", 2, size=MIB, finished=True)
            self.record(self.lr, "c", 3, size=MIB, finished=True, pin=True)
            self.record(self.lr, "d", 4, size=MIB, finished=True, pin=True)
            out = self.passes(
                1,
                env={
                    "FROSTLINE_RUNS_MAX_GB": str(MIB / 1e9),
                    "FROSTLINE_RUNS_MAX_AGE_H": "0",
                },
            )[0]
        self.assertEqual(out["removed_count"], 1, out)
        self.assertEqual(
            out["calls"]["tree"],
            2,
            "a and b: the pinned ones past the bound are never sized",
        )


class Wiring(unittest.TestCase):
    """Guard: the default install path starts the pass from a launch and after a clean stop's answer, detached (never on either's
    path, unless the launch is below its disk floor), and never fails either over housekeeping."""

    def preflight(self, free: list[float]) -> tuple[mock.Mock, mock.Mock]:
        """F.preflight with the state disk's free space reading FREE in turn, a floor of 10 GB and no process scan"""
        gc, popen = (
            mock.Mock(return_value={"ran": True}),
            mock.Mock(return_value=mock.Mock(pid=4242)),
        )
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(F, "_state_free_gb", side_effect=free),
            mock.patch.object(F.FC, "min_free_gb", return_value=10.0),
            mock.patch.object(F, "auto_gc", gc),
            mock.patch.object(F, "DEVICE", "d1"),
            mock.patch.object(F, "INSTALLED", True),
            mock.patch.object(F, "AGENT_ROOT", Path(tmp)),
            mock.patch.object(F.subprocess, "Popen", popen),
        ):
            self.free_after = F.preflight()
        return gc, popen

    def test_a_launch_above_its_floor_runs_no_pass_and_starts_none(self) -> None:
        """go-port-lifecycle round 10 (root's ruling): the pass (up to 5 s here before) is off the launch's path; the core starts it
        after the answer when it is due (ports.JobRetention), so the runtime has no launcher of its own"""
        gc, popen = self.preflight([100.0])
        gc.assert_not_called()
        popen.assert_not_called()

    def test_a_launch_below_its_floor_runs_the_pass_first_then_checks_again(
        self,
    ) -> None:
        gc, popen = self.preflight([5.0, 50.0])
        gc.assert_called_once_with(budget_s=5.0, join=True)
        popen.assert_not_called()
        self.assertEqual(self.free_after, 50.0)

    def test_a_launch_still_below_its_floor_is_refused(self) -> None:
        with self.assertRaises(F.Fail) as raised:
            self.preflight([5.0, 6.0])
        self.assertEqual(raised.exception.kind, "disk")

    def test_the_core_reads_the_stamp_the_pass_writes(self) -> None:
        """the core decides whether a pass is due from this stamp (hostfacts retentionDue): its name, its keys and both waits"""
        source = HERE.parents[1] / "go/adapters/hostfacts/retention_linux.go"
        if not source.is_file():
            self.skipTest("the Go core is outside this copy")
        go = source.read_text()
        self.assertRegex(go, rf'retentionStamp\s+= "{re.escape(GC.AUTO_STAMP)}"')
        self.assertRegex(
            go, rf"retentionEvery\s+= {int(GC.AUTO_EVERY_S)} \* time.Second"
        )
        self.assertRegex(
            go, rf"retentionMoreEvery\s+= {int(GC.AUTO_MORE_EVERY_S)} \* time.Second"
        )
        self.assertIn('json:"t"', go)
        self.assertIn('json:"more"', go)
        with tempfile.TemporaryDirectory() as tmp:
            root, now = Path(tmp), 1_000_000.0
            for t, more, want in (
                (now - 30, False, False),
                (now - 601, False, True),
                (now - 30, True, False),
                (now - 61, True, True),
            ):
                (root / GC.AUTO_STAMP).write_text(json.dumps({"t": t, "more": more}))
                with mock.patch.object(GC.time, "time", return_value=now):
                    self.assertEqual(
                        GC.auto(
                            root, root / "runs", root / "lr", [], [], set(), env={}
                        )["ran"],
                        want,
                        (t, more),
                    )

    def test_the_session_end_drops_the_spill_and_runs_no_pass(self) -> None:
        body = CORE[
            CORE.index("def _supervise_end(") : CORE.index(
                "# ---- go-device-worker: the parked supervisor"
            )
        ]
        self.assertIn("GC.drop_spill(app_run, GC.launch_roots(R))", body)
        self.assertLess(
            body.index("update(state=terminal_state"),
            body.index("GC.drop_spill"),
            "after the session says ended",
        )

    def test_a_due_pass_never_holds_the_supervisors_exit(self) -> None:
        """go-port-lifecycle round 8 (MEASURED): `down` waits for the supervisor's exit, and the session end ran a due
        retention pass first (4-15 s with the pass due, every time; at random otherwise). The end returns while a pass would
        still be running, and starts none."""
        import threading

        run = Path(scratch_dir())
        release = threading.Event()
        entered = threading.Event()

        def slow_pass(*_a: object, **_kw: object) -> dict:
            entered.set()
            release.wait(10)
            return {"ran": True}

        done = threading.Event()
        with (
            mock.patch.object(GC, "auto", side_effect=slow_pass) as auto,
            mock.patch.object(F, "stored_sessions", return_value={}),
            mock.patch.object(F, "_forward_dir", return_value=run),
            mock.patch.object(F, "reap_leftovers", return_value=([], [])),
            mock.patch.object(F, "release_dead_mounts"),
            mock.patch.object(F, "_frame_logs_finish", return_value={}),
            mock.patch.object(F, "own_app_run", return_value=None),
        ):
            end = threading.Thread(
                target=lambda: (
                    F._supervise_end({}, mock.Mock(), run / "stop", mock.Mock()),
                    done.set(),
                ),
                daemon=True,
            )
            end.start()
            finished = done.wait(5)
            release.set()
            end.join(10)
        self.assertTrue(finished, "the session end waited for the retention pass")
        self.assertFalse(entered.is_set())
        auto.assert_not_called()

    def test_auto_gc_never_raises_and_hands_the_pass_both_sets(self) -> None:
        with mock.patch.object(GC, "auto", side_effect=OSError("disk gone")):
            out = F.auto_gc()
        self.assertEqual(out["ran"], False)
        self.assertIn("disk gone", out["error"])
        with mock.patch.object(GC, "auto", return_value={"ran": True}) as auto:
            with mock.patch.object(F, "stored_sessions", return_value={}):
                self.assertEqual(F.auto_gc(budget_s=5.0), {"ran": True})
                F.auto_gc(join=True)
        self.assertEqual([c.kwargs["join"] for c in auto.call_args_list], [False, True])
        args, kw = auto.call_args_list[0]
        self.assertEqual((args[0], args[1]), (F.R, F.RUNS))
        self.assertEqual(kw["budget_s"], 5.0)

    def test_what_an_older_version_learned_of_the_services_goes(self) -> None:
        agent = Path(scratch_dir(self.addCleanup))
        (agent / "services-learned.json").mkdir()  # one that cannot go
        (agent / "services-learned-2.json").write_text('{"com.demo": {"state": "on"}}')
        (agent / "bgcache.due").write_text("{}")
        with (
            mock.patch.object(F, "AGENT_ROOT", agent),
            mock.patch.object(F, "stored_sessions", return_value={}),
            mock.patch.object(GC, "auto", return_value={"ran": True}),
        ):
            self.assertEqual(F.auto_gc(), {"ran": True})
        self.assertEqual(
            sorted(p.name for p in agent.iterdir()),
            ["bgcache.due", "services-learned.json"],
        )

    def test_live_sessions_are_passed_as_live_and_every_session_as_protected(
        self,
    ) -> None:
        files = {
            "a": {"state": "ready", "run": "/r/a", "app_run": "/l/a"},
            "b": {"state": "ended", "run": "/r/b", "app_run": "/l/b"},
        }
        with (
            mock.patch.object(GC, "auto", return_value={}) as auto,
            mock.patch.object(F, "stored_sessions", return_value=files),
            mock.patch.object(F, "supervisor_alive", return_value=True),
        ):
            F.auto_gc()
        args, _ = auto.call_args
        self.assertEqual(sorted(args[3]), ["/l/a", "/l/b", "/r/a", "/r/b"])
        self.assertEqual(sorted(args[4]), ["/l/a", "/r/a"])

    def test_a_finished_proofs_record_is_not_held_by_the_automatic_pass(self) -> None:
        files = {
            "proof-0123456789": {"state": "ended", "run": "/r/p", "app_run": "/l/p"},
            "rowan-2": {"state": "ended", "run": "/r/b", "app_run": "/l/b"},
        }
        with (
            mock.patch.object(GC, "auto", return_value={}) as auto,
            mock.patch.object(F, "stored_sessions", return_value=files),
        ):
            F.auto_gc()
        args, _ = auto.call_args
        self.assertEqual(sorted(args[3]), ["/l/b", "/r/b"])

    def test_the_saved_data_pass_is_given_the_appdata_folder_and_only_the_live_devices(
        self,
    ) -> None:
        files = {
            "a-live": {"state": "ready", "run": "/r/a", "app_run": "/l/a"},
            "a-gone": {"state": "ended", "run": "/r/b", "app_run": "/l/b"},
        }
        with (
            mock.patch.object(GC, "auto", return_value={}) as auto,
            mock.patch.object(F, "stored_sessions", return_value=files),
            mock.patch.object(F, "supervisor_alive", return_value=True),
        ):
            F.auto_gc()
        _, kw = auto.call_args
        self.assertEqual(kw["appdata_root"], F.APP_DATA)
        self.assertEqual(kw["live_devices"], {"a-live"})

    def test_a_proofs_saved_data_waits_for_its_records_end_and_for_a_pin(self) -> None:
        def session(state: str, run: str) -> dict:
            return {"state": state, "run": f"/r/{run}", "app_run": f"/l/{run}"}

        files = {
            "proof-0000000001": session("starting", "unsupervised"),
            "proof-0000000002": session("ready", "orphaned"),
            "proof-0000000003": session("ended", "pinned-run"),
            "proof-0000000004": session("ended", "done"),
            "proof-0000000005": session("failed", "failed"),
            "a-orphaned": session("ready", "agent"),
        }
        with (
            mock.patch.object(GC, "auto", return_value={}) as auto,
            mock.patch.object(GC, "pins", return_value={"pinned-run"}),
            mock.patch.object(F, "stored_sessions", return_value=files),
            mock.patch.object(F, "supervisor_alive", return_value=False),
        ):
            F.auto_gc()
        _, kw = auto.call_args
        self.assertEqual(
            kw["live_devices"],
            {"proof-0000000001", "proof-0000000002", "proof-0000000003"},
        )

    def test_a_live_sessions_device_is_named_as_its_saved_data_key_names_it(
        self,
    ) -> None:
        files = {"@rowan@proof-0000000006": {"state": "ready"}}
        with (
            mock.patch.object(GC, "auto", return_value={}) as auto,
            mock.patch.object(F, "stored_sessions", return_value=files),
            mock.patch.object(F, "supervisor_alive", return_value=True),
        ):
            F.auto_gc()
        _, kw = auto.call_args
        self.assertEqual(kw["live_devices"], {"proof-0000000006"})


class IconSets(Box):
    """the runtime's drawn icons (run.py icon_set): a set no phone started from for a month goes, also in the pass nobody asks for"""

    def setUp(self) -> None:
        super().setUp()
        self.sets = self.root / "protected/icon-sets"
        for name, days in (("used", 1), ("unused", 31)):
            (self.sets / name).mkdir(parents=True)
            (self.sets / name / "x.isdata").write_bytes(b"picture")
            doc = self.sets / name / "complete.json"
            doc.write_text("{}")
            at = time.time() - days * 86400
            os.utime(doc, (at, at))
        (self.sets / ".lock").touch()

    def left(self) -> list[str]:
        return sorted(p.name for p in self.sets.iterdir() if p.is_dir())

    def test_only_an_unused_set_goes_and_only_when_asked_to(self) -> None:
        self.assertEqual(GC.retire_icon_sets(self.sets, remove=False), ["unused"])
        self.assertEqual(self.left(), ["unused", "used"])
        self.assertEqual(GC.retire_icon_sets(self.sets), ["unused"])
        self.assertEqual(self.left(), ["used"])
        self.assertEqual(GC.retire_icon_sets(self.root / "none"), [])
        self.assertEqual(GC.retire_icon_sets(self.sets, unused_s=0), ["used"])
        self.assertEqual(self.left(), [])

    def test_a_set_that_does_not_say_when_it_was_used_goes(self) -> None:
        (self.sets / "used/complete.json").unlink()
        self.assertEqual(GC.retire_icon_sets(self.sets), ["unused", "used"])

    def test_a_phone_that_reads_or_writes_a_set_is_not_disturbed(self) -> None:
        with open(self.sets / ".lock", "rb") as phone:
            fcntl.flock(phone, fcntl.LOCK_SH)
            self.assertEqual(GC.retire_icon_sets(self.sets), [])
        self.assertEqual(self.left(), ["unused", "used"])

    def test_the_automatic_pass_takes_them_along(self) -> None:
        out = GC.auto(self.root, self.runs, self.lr, [], [], set(), icon_sets=self.sets)
        self.assertEqual(out.get("icon_sets"), ["unused"])
        self.assertEqual(self.left(), ["used"])


if __name__ == "__main__":
    unittest.main()
