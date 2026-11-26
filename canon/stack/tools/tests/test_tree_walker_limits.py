"""The tree walker's limits and its pruning (soak 11-25, B18), pinned offline.

The walker is Objective-C that runs inside the app, so no unit test can run it here; its behaviour is proved on a device
(canon/valtools/sheet-kinds/prove_cap.sh). What these tests hold is the shape the review of the walker change asked for, so a
later edit cannot quietly undo it: the first pass keeps the stock limits, the second pass gets more, only the safe views are
skipped, nothing reaches for a view the walk does not already take through tree_subviews, a cap on what was scanned exists, and the
layers a cut appends hang under the nearest listed ancestor.
"""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
SOURCE = (ROOT / "runtime/demoapp-launch/text_input.m").read_text()
GO_CUT = (ROOT / "canon/go/domain/observe/treecut.go").read_text()


def body(name: str) -> str:
    """The text of the C function NAME: from its definition to the closing brace at the start of a line."""
    start = re.search(rf"^static [^\n;]*\b{name}\([^;]*?\) \{{\n", SOURCE, re.M)
    assert start, name
    end = SOURCE.index("\n}\n", start.end())
    return SOURCE[start.start() : end + 3]


def define(name: str) -> int:
    match = re.search(rf"^#define {name} (\d+)$", SOURCE, re.M)
    assert match, name
    return int(match.group(1))


class FirstPassKeepsTheStockLimits(unittest.TestCase):
    def test_the_limits_are_the_stock_ones(self) -> None:
        self.assertEqual(define("TREE_MAX_NODES"), 5000)
        self.assertEqual(define("TREE_MAX_VISITS"), 30000)

    def test_the_cli_words_name_the_same_limits(self) -> None:
        self.assertIn(f"TreeCapNodes   = {define('TREE_MAX_NODES')}", GO_CUT)
        self.assertIn(f"TreeCapVisited = {define('TREE_MAX_VISITS')}", GO_CUT)

    def test_the_first_pass_does_not_start_short_of_them(self) -> None:
        into = body("tree_into")
        before_cut = into[: into.index("BOOL base_cut")]
        self.assertNotIn(".node_cap", before_cut)
        self.assertNotIn(".visit_cap", before_cut)
        self.assertNotIn(".scan_cap", before_cut)

    def test_the_second_pass_gets_extra_not_the_same(self) -> None:
        into = body("tree_into")
        self.assertIn("state.node_cap = TREE_MAX_NODES + TREE_FRONT_NODES;", into)
        self.assertIn("state.visit_cap = TREE_MAX_VISITS + TREE_FRONT_VISITS;", into)
        self.assertIn("state.scan_cap = TREE_MAX_SCANNED + TREE_FRONT_SCANNED;", into)
        self.assertGreater(define("TREE_FRONT_NODES"), 0)
        self.assertGreater(define("TREE_FRONT_VISITS"), 0)

    def test_the_reply_reports_the_stock_limits(self) -> None:
        into = body("tree_into")
        self.assertIn('result[@"cap_nodes"] = @(TREE_MAX_NODES);', into)
        self.assertIn('result[@"cap_visited"] = @(TREE_MAX_VISITS);', into)
        self.assertIn('result[@"truncated"] = @(base_cut || TREE_FULL(&state));', into)


class OnlyTheSafeViewsAreSkipped(unittest.TestCase):
    def test_hidden_transparent_and_clipped_out_views_are_skipped(self) -> None:
        prunable = body("tree_prunable")
        self.assertIn("!shown || v.hidden || v.alpha <= 0.01", prunable)
        self.assertIn("CGRectIsNull(clip)", prunable)
        self.assertIn("if (!v.clipsToBounds) return NO;", prunable)

    def test_an_unclipped_view_is_never_judged_by_its_own_frame(self) -> None:
        prunable = body("tree_prunable")
        after_clip_test = prunable[prunable.index("if (!v.clipsToBounds) return NO;") :]
        self.assertIn("tree_view_frame(v)", after_clip_test)
        before_clip_test = prunable[
            : prunable.index("if (!v.clipsToBounds) return NO;")
        ]
        self.assertNotIn("tree_view_frame", before_clip_test)

    def test_no_subview_heuristic_and_no_private_subview_access(self) -> None:
        for name in ("tree_prunable", "tree_walk", "tree_walk_front"):
            text = body(name)
            self.assertNotRegex(
                text, r"\.subviews\b|\[\w+ subviews\]|_allSubviews", name
            )
        self.assertNotIn("tree_subviews_inside", SOURCE)
        self.assertNotIn("TREE_PRUNE_PROBE", SOURCE)

    def test_the_walk_takes_its_subviews_through_tree_subviews(self) -> None:
        self.assertIn("tree_subviews(v)", body("tree_walk"))
        self.assertIn("tree_subviews(v)", body("tree_walk_front"))

    def test_nothing_is_skipped_for_all_or_for_a_window(self) -> None:
        walk = body("tree_walk")
        self.assertIn(
            "if (!s->all && depth > 0 && tree_prunable(v, clip, shown))", walk
        )

    def test_what_was_scanned_is_capped_and_a_hit_is_a_cut(self) -> None:
        self.assertEqual(define("TREE_MAX_SCANNED"), 100000)
        macro = SOURCE[
            SOURCE.index("#define TREE_FULL(s)") : SOURCE.index(
                "\n\n", SOURCE.index("#define TREE_FULL(s)")
            )
        ]
        self.assertIn("(s)->visited + (s)->pruned", macro)
        self.assertIn("TREE_MAX_SCANNED", macro)
        self.assertIn("BOOL base_cut = TREE_FULL(&state);", body("tree_into"))


class AppendedLayersHangUnderTheirNearestListedAncestor(unittest.TestCase):
    def test_a_layer_root_is_not_parentless_when_an_ancestor_is_listed(self) -> None:
        front = body("tree_walk_front")
        self.assertNotRegex(front, r"tree_walk_declared_view\([^)]*,\s*-1\s*,")
        self.assertIn("indexOfObjectIdenticalTo", front)
        self.assertIn(
            "tree_walk_declared_view(path, screen, (int)path.count, parent, YES, s);",
            front,
        )

    def test_the_search_starts_at_the_nearest_ancestor_and_ends_at_the_window(
        self,
    ) -> None:
        front = body("tree_walk_front")
        self.assertIn("NSInteger parent = -1;", front)
        self.assertIn(
            "for (NSUInteger k = 1; k <= path.count && parent < 0; ++k)", front
        )
        self.assertIn("(k < path.count ? path[k] : window)", front)


if __name__ == "__main__":
    unittest.main()
