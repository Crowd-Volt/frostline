"""lab 5 r5: wait loops read the ui-tree only when the display presented since the last read (TreeWait).
Numbers behind it (a lab box, sealed 4.37.2): a read of a busy app's home (833 views) takes 36-43 ms of the app's main thread;
the idle screen presents 0.2 frames a second."""

import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
_state = tempfile.TemporaryDirectory()
os.environ.setdefault("FROSTLINE_STATE", _state.name)
spec = importlib.util.spec_from_file_location("fl_tw", HERE / "frostline_core.py")
fl = importlib.util.module_from_spec(spec)
sys.argv = ["frostline"]
spec.loader.exec_module(fl)


class Sim:
    """a fake device: a clock, a present count, and a tree that changes when told to"""

    def __init__(self, run_ms=40.0):
        self.t, self.count, self.reads, self.run_ms = 100.0, 7, 0, run_ms
        self.label = "Home"
        self.presents_per_s = 0.0
        self.appear_at = None

    def clock(self):
        return self.t

    def sleep(self, d):
        before = self.t
        self.t += d
        self.count += int(self.t * self.presents_per_s) - int(
            before * self.presents_per_s
        )
        if self.appear_at is not None and before < self.appear_at <= self.t:
            self.label, self.count = (
                "Done",
                self.count + 1,
            )  # a view appears: the display presents it

    def tree(self):
        self.reads += 1
        return {
            "status": "ok",
            "run_ms": self.run_ms,
            "nodes": [
                {
                    "i": 0,
                    "label": self.label,
                    "vis": True,
                    "c": [10, 10],
                    "f": [0, 0, 20, 20],
                }
            ],
        }

    def wait(self, period=0.25):
        return fl.TreeWait(
            {},
            period,
            read=self.tree,
            count=lambda: self.count,
            clock=self.clock,
            sleep=self.sleep,
        )

    def run(self, tw, seconds):
        end = self.t + seconds
        while self.t < end:
            tw.read()
            tw.pause()


class TreeWaitRule(unittest.TestCase):
    def setUp(self):
        patch = mock.patch.dict(fl.os.environ)
        patch.start()
        self.addCleanup(patch.stop)
        fl.os.environ.pop("FROSTLINE_TREE_WAIT", None)

    def test_still_screen_is_read_once_per_force_period_not_four_times_a_second(self):
        sim = Sim()
        tw = sim.wait()
        sim.run(tw, 10.0)
        self.assertLessEqual(sim.reads, 10.0 / fl.TREE_WAIT_FORCE_S + 2)
        self.assertGreaterEqual(
            sim.reads, 10.0 / fl.TREE_WAIT_FORCE_S - 1
        )  # a change that draws nothing is still seen
        self.assertGreater(tw.checks, 80)  # the count itself is checked every 0.1 s

    def test_a_presented_change_is_read_on_the_next_check(self):
        sim = Sim()
        tw = sim.wait()
        tw.read()
        sim.appear_at = sim.t + 0.93
        seen_at = None
        for _ in range(100):
            tw.pause()
            if tw.read()["nodes"][0]["label"] == "Done":
                seen_at = sim.t
                break
        self.assertIsNotNone(seen_at)
        self.assertLessEqual(seen_at - sim.appear_at, fl.TREE_WAIT_CHECK_S + 1e-6)
        self.assertEqual(sim.reads, 2)

    def test_animating_screen_reads_stay_inside_the_main_thread_budget(self):
        sim = Sim(run_ms=40.0)
        sim.presents_per_s = 60.0
        sim.run(sim.wait(), 10.0)
        share = sim.reads * 0.040 / 10.0
        self.assertLessEqual(share, fl.TREE_WAIT_BUDGET * 1.2)
        self.assertGreaterEqual(sim.reads, 10)  # still at least one read a second

    def test_small_tree_keeps_the_old_rate_while_animating(self):
        sim = Sim(run_ms=8.0)
        sim.presents_per_s = 60.0
        sim.run(sim.wait(0.25), 10.0)
        self.assertGreaterEqual(sim.reads, 30)
        self.assertLessEqual(sim.reads, 41)

    def test_no_present_record_or_switch_off_reads_every_period(self):
        for off in ("record", "switch"):
            sim = Sim()
            if off == "switch":
                fl.os.environ["FROSTLINE_TREE_WAIT"] = "0"
                tw = sim.wait()
            else:
                fl.os.environ.pop("FROSTLINE_TREE_WAIT", None)
                tw = fl.TreeWait(
                    {},
                    0.25,
                    read=sim.tree,
                    count=lambda: None,
                    clock=sim.clock,
                    sleep=sim.sleep,
                )
            sim.run(tw, 10.0)
            self.assertEqual(sim.reads, 40, off)

    def test_last_reads_again_only_after_a_reused_tree(self):
        sim = Sim()
        tw = sim.wait()
        tw.read()
        tw.last()
        self.assertEqual(sim.reads, 1)
        sim.sleep(0.1)
        tw.read()
        self.assertFalse(tw.fresh)
        tw.last()
        self.assertEqual(sim.reads, 2)

    def test_count_is_taken_before_the_read(self):
        # a frame presented while the tree is being walked must cause another read
        sim = Sim()
        tw = sim.wait()

        def slow_tree():
            sim.count += 1
            return sim.tree()

        tw._read = slow_tree
        tw.read()
        sim.sleep(1.0)
        tw.read()
        self.assertEqual(sim.reads, 2)


class PresentCount(unittest.TestCase):
    """r7: present_count is the ACTIVITY count (display.present + 192: prepared CA updates that damaged the screen, drawn or
    not); render on demand draws no frame for an unobserved screen, so the present count would stand still"""

    def test_reads_the_count_and_refuses_torn_or_foreign_records(self):
        from _activity import present_bytes

        with tempfile.TemporaryDirectory() as d:
            s = {"frames": d}
            self.assertIsNone(fl.present_count(s))
            for data, want in (
                (present_bytes(count=41), 41),
                (present_bytes(count=41, seq=3), None),
                (present_bytes(count=41, magic=1), None),
                (present_bytes(count=41, version=2), None),
                (present_bytes(present_count=9, activity=False), None),
                (b"short", None),
            ):
                (Path(d) / "display.present").write_bytes(data)
                self.assertEqual(fl.present_count(s), want)


if __name__ == "__main__":
    unittest.main()
