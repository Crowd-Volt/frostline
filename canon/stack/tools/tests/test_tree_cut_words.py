"""Soak 11-25 (B18): a tree read the observer cut at its limits says so in words, in ui-tree, look and wait-for, instead of listing
the part it read as if it were the whole screen. The observer reads the app from the bottom of the z-order up, so a cut loses the
frontmost layer (a sheet, an alert) unless it kept that layer on purpose."""

import io
import os
import sys
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any
from unittest import mock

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


class UiTree(unittest.TestCase):
    def read(self, tree: dict[str, Any], *argv: str) -> dict[str, Any]:
        with (
            mock.patch.object(F, "live_session", lambda *a, **k: {"id": "s"}),
            mock.patch.object(F, "get_tree", lambda s, al, extra="", **k: tree),
            mock.patch.object(F, "scene_orientation", lambda s: 1),
            mock.patch.object(F, "screen_size", lambda s: (402, 874)),
            mock.patch.object(F, "interface_size", lambda o, size=None: (402, 874)),
        ):
            return F.cmd_ui_tree(F.parser().parse_args(["ui-tree", *argv]))

    def test_the_json_says_it_and_carries_the_numbers(self) -> None:
        out = self.read(dict(CUT, nodes=NODES))
        self.assertEqual(
            (
                out["truncated"],
                out["cap_nodes"],
                out["cap_visited"],
                out["frontmost_nodes"],
            ),
            (1, 5000, 30000, 43),
        )
        self.assertIn("at most 5000 nodes listed", out["truncated_note"])
        self.assertIn("take a screenshot", out["truncated_next"])

    def test_a_read_that_was_not_cut_has_no_note(self) -> None:
        out = self.read({"truncated": 0, "nodes": NODES})
        self.assertNotIn("truncated_note", out)
        self.assertNotIn("cap_nodes", out)

    def test_the_text_rows_say_it_first(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf), self.assertRaises(SystemExit):
            self.read(dict(CUT, nodes=NODES), "--text")
        lines = buf.getvalue().splitlines()
        self.assertTrue(lines[0].startswith("1 labelled elements on screen"))
        self.assertIn("at most 5000 nodes listed", lines[1])
        self.assertTrue(lines[2].lstrip().startswith("next: take a screenshot"))
        self.assertIn("Settings", lines[3])

    def test_the_text_rows_of_an_uncut_read_are_as_before(self) -> None:
        buf = io.StringIO()
        with redirect_stdout(buf), self.assertRaises(SystemExit):
            self.read({"nodes": NODES}, "--text")
        self.assertEqual(len(buf.getvalue().splitlines()), 2)

    def test_the_human_look_and_tree_renderers_print_the_note(self) -> None:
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


class Look(unittest.TestCase):
    """the Python look (Code Mode's run-session) says it too; the native look's reply has the same three fields"""

    def look(self, tree: dict[str, Any]) -> dict[str, Any]:
        import json
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "run").mkdir()
            (root / "app").mkdir()
            (root / "app" / "result.json").write_text(
                json.dumps({"screen_scale": {"app": 3}})
            )
            session = {
                "id": "agent-x",
                "state": "ready",
                "run": str(root / "run"),
                "app_run": str(root / "app"),
            }
            with (
                mock.patch.object(F, "live_session", lambda need_ready=True: session),
                mock.patch.object(F, "frame_bytes", lambda s: b""),
                mock.patch.object(F, "scene_orientation", lambda s: 1),
                mock.patch.object(F, "STATE", root),
                mock.patch.object(F, "get_tree", lambda s, all_nodes=False: tree),
            ):
                return F.cmd_look(F.parser().parse_args(["look"]))

    def test_a_cut_tree_says_so_in_the_reply(self) -> None:
        out = self.look(
            dict(
                CUT,
                nodes=[
                    {
                        "i": 0,
                        "label": "Settings",
                        "c": [201, 425.5],
                        "f": [150, 400, 100, 50],
                        "button": True,
                    }
                ],
            )
        )
        self.assertIs(out["tree_truncated"], True)
        self.assertIn("at most 5000 nodes listed or 30000 views read", out["tree_note"])
        self.assertIn("take a screenshot", out["tree_next"])
        self.assertEqual([row["label"] for row in out["labels"]], ["Settings"])

    def test_a_whole_tree_has_none_of_the_three_fields(self) -> None:
        out = self.look(
            {
                "nodes": [
                    {
                        "i": 0,
                        "label": "Settings",
                        "c": [201, 425.5],
                        "f": [150, 400, 100, 50],
                    }
                ]
            }
        )
        for key in ("tree_truncated", "tree_note", "tree_next"):
            self.assertNotIn(key, out)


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
