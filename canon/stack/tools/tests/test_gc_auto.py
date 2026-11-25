"""Automatic retention of run and launch records (frostline_gc.auto) and the runner's temporary view spill.

Soak lab 6: 207 launches in two hours held 10.4 GiB of records, 7.9 GiB of it view-record-lists.json (a temporary file the runner
reads once, at the end of the launch). The runner now removes it (canon/stack/runner/tests/test_view_spill.py); these tests cover the
rest: a record whose runner never got to remove it, and the bounds that keep the records from filling a shared box.
Run: python3 -m unittest canon/stack/tools/tests/test_gc_auto.py"""

import itertools
import json
import os
import sys
import tempfile
import time
import unittest
from collections.abc import Callable
from pathlib import Path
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
        self.assertEqual(self.auto()["skipped"], "another pass is running")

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


class Wiring(unittest.TestCase):
    """Guard: the default install path runs the pass at launch and at session end, and never fails either over housekeeping."""

    def test_preflight_runs_it_before_the_free_space_check(self) -> None:
        body = CORE[CORE.index("def preflight():") : CORE.index("def cmd_selftest")]
        self.assertIn("auto_gc(", body)
        self.assertLess(body.index("auto_gc("), body.index("statvfs"))

    def test_the_session_end_drops_the_spill_then_runs_the_pass(self) -> None:
        body = CORE[
            CORE.index("def _supervise_end(") : CORE.index(
                "# ---- go-device-worker: the parked supervisor"
            )
        ]
        self.assertIn("GC.drop_spill(app_run, GC.launch_roots(R))", body)
        self.assertLess(body.index("GC.drop_spill"), body.index("auto_gc()"))
        self.assertLess(
            body.index("update(state=terminal_state"),
            body.index("GC.drop_spill"),
            "after the session says ended",
        )

    def test_auto_gc_never_raises_and_hands_the_pass_both_sets(self) -> None:
        with mock.patch.object(GC, "auto", side_effect=OSError("disk gone")):
            out = F.auto_gc()
        self.assertEqual(out["ran"], False)
        self.assertIn("disk gone", out["error"])
        with mock.patch.object(GC, "auto", return_value={"ran": True}) as auto:
            with mock.patch.object(F, "session_files", return_value=[]):
                self.assertEqual(F.auto_gc(budget_s=5.0), {"ran": True})
        args, kw = auto.call_args
        self.assertEqual((args[0], args[1]), (F.R, F.RUNS))
        self.assertEqual(kw["budget_s"], 5.0)

    def test_live_sessions_are_passed_as_live_and_every_session_as_protected(
        self,
    ) -> None:
        tmp = Path(
            tempfile.mkdtemp(
                prefix="fl-gcauto-s-", dir=scratch_dir(prefix="fl-gcauto-")
            )
        )
        files = {
            "a": {"state": "ready", "run": "/r/a", "app_run": "/l/a"},
            "b": {"state": "ended", "run": "/r/b", "app_run": "/l/b"},
        }
        paths = []
        for name, body in files.items():
            (tmp / name).write_text(json.dumps(body))
            paths.append(tmp / name)
        with (
            mock.patch.object(GC, "auto", return_value={}) as auto,
            mock.patch.object(F, "session_files", return_value=paths),
            mock.patch.object(F, "supervisor_alive", return_value=True),
        ):
            F.auto_gc()
        args, _ = auto.call_args
        self.assertEqual(sorted(args[3]), ["/l/a", "/l/b", "/r/a", "/r/b"])
        self.assertEqual(sorted(args[4]), ["/l/a", "/r/a"])


if __name__ == "__main__":
    unittest.main()
