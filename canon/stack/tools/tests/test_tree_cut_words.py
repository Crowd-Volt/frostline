"""Soak 11-25 (B18): a tree read the observer cut at its limits says so in words, in ui-tree, look and wait-for, instead of listing
the part it read as if it were the whole screen. The observer reads the app from the bottom of the z-order up, so a cut loses the
frontmost layer (a sheet, an alert) unless it kept that layer on purpose."""

import os
import sys
import unittest
from pathlib import Path
from typing import Any

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-cut-"))
sys.argv = ["frostline"]
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
import frostline_human as H  # noqa: E402
import test_wait_for_failfast as W  # noqa: E402

CUT: dict[str, Any] = {
    "truncated": 1,
    "cap_nodes": 5000,
    "cap_visited": 30000,
    "frontmost_nodes": 43,
    "visited": 29000,
}
NODES = [{"i": 0, "label": "Settings", "c": [201, 425.5], "vis": True, "button": True}]


class Words(unittest.TestCase):
    def test_a_read_that_was_not_cut_says_nothing(self) -> None:
        for reply in (
            {},
            {"truncated": 0},
            {"truncated": None},
            {"truncated": False},
            {"nodes": NODES},
        ):
            self.assertIsNone(H.tree_cut(reply), reply)

    def test_a_cut_read_names_the_limits_and_what_was_kept(self) -> None:
        cut = H.tree_cut(CUT)
        assert cut is not None
        self.assertIn("at most 5000 nodes listed or 30000 views read", cut["note"])
        self.assertIn("its 43 nodes are here", cut["note"])
        self.assertIn("may still be incomplete", cut["note"])
        self.assertIn("search this same cut list", cut["note"])
        self.assertIn("take a screenshot", cut["next"])
        self.assertIn("ui-tree without --all", cut["next"])

    def test_an_older_observer_says_the_frontmost_layer_may_be_missing(self) -> None:
        cut = H.tree_cut({"truncated": True})
        assert cut is not None
        self.assertIn("at most 5000 nodes listed or 30000 views read", cut["note"])
        self.assertIn("those controls may be missing", cut["note"])
        self.assertNotIn("nodes are here", cut["note"])

    def test_counts_that_are_not_usable_fall_back_to_the_limits(self) -> None:
        for bad in ("7", -1, 0, 1.5, None, True, [1]):
            cut = H.tree_cut(
                {
                    "truncated": 1,
                    "cap_nodes": bad,
                    "cap_visited": bad,
                    "frontmost_nodes": bad,
                }
            )
            assert cut is not None
            self.assertIn(
                "at most 5000 nodes listed or 30000 views read", cut["note"], bad
            )
        zero = H.tree_cut({"truncated": 1, "frontmost_nodes": 0})
        assert zero is not None
        self.assertIn("its 0 nodes are here", zero["note"])


class Renderers(unittest.TestCase):
    def test_the_human_look_renderer_prints_the_note(self) -> None:
        cut = H.tree_cut(CUT)
        assert cut is not None
        import frostline_ui as U

        look = H.r_look(
            U.UI(json_out=True),
            {
                "verdict": "ok",
                "labels": [],
                "tree_note": cut["note"],
                "tree_next": cut["next"],
            },
            None,
        )
        self.assertEqual(
            (look[1].strip(), look[2].strip()), (cut["note"], "next: " + cut["next"])
        )


class WaitFor(unittest.TestCase):
    def test_a_timeout_on_a_cut_tree_says_the_label_may_be_in_the_part_not_listed(
        self,
    ) -> None:
        class Dev(W.Dev):
            def tree(self) -> dict[str, Any]:
                return dict(
                    CUT,
                    status="ok",
                    run_ms=40.0,
                    nodes=[dict(n) for n in self.screen()[0]],
                )

        try:
            Dev(W.launcher()).run(label="Email", gone=False, timeout=2.0)
        except (F.Fail, W.fl.Fail) as error:
            self.assertEqual(error.kind, "timeout")
            self.assertIn("no visible node labelled 'Email'", error.message)
            self.assertIn(
                "at most 5000 nodes listed or 30000 views read", error.message
            )
            self.assertTrue(error.extra.get("truncated"))
        else:
            self.fail("the wait should have timed out")

    def test_gone_on_a_cut_tree_is_flagged_as_not_proven(self) -> None:
        class Dev(W.Dev):
            def tree(self) -> dict[str, Any]:
                return dict(
                    CUT,
                    status="ok",
                    run_ms=40.0,
                    nodes=[dict(n) for n in self.screen()[0]],
                )

        answer = Dev(W.launcher()).run(label="Nowhere", gone=True, timeout=2.0)
        self.assertTrue(answer["gone"])
        self.assertTrue(answer["truncated"])
        self.assertIn("gone is not proven", answer["note"])
        self.assertIn("frostline screenshot", answer["note"])

    def test_gone_on_a_whole_tree_is_not_flagged(self) -> None:
        answer = W.Dev(W.launcher()).run(label="Nowhere", gone=True, timeout=2.0)
        self.assertTrue(answer["gone"])
        self.assertNotIn("truncated", answer)
        self.assertNotIn("not proven", answer.get("note", ""))

    def test_a_timeout_on_a_whole_tree_does_not_mention_a_cut(self) -> None:
        try:
            W.Dev(W.launcher()).run(label="Email", gone=False, timeout=2.0)
        except (F.Fail, W.fl.Fail) as error:
            self.assertNotIn("one tree read keeps", error.message)
            self.assertNotIn("truncated", error.extra)
        else:
            self.fail("the wait should have timed out")


if __name__ == "__main__":
    unittest.main()
