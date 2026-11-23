"""dj-field B10/B16 (DJ field report 2026-11-23): false covered / not-hittable / no-effect verdicts that stopped `do` sequences.

The cases are DJ's own results from the team box (agent-calls of run agent-20261123T090154-...-11), masked.
Run: python3 -m unittest canon/stack/tools/tests/test_tapjudge.py
"""

import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True
import frostline_do as DO  # noqa: E402
import frostline_tapjudge as TJ  # noqa: E402

LABEL = {
    "i": 7,
    "cls": "UILabel",
    "label": "Message DJ",
    "f": [32, 807, 313, 22],
    "hit": False,
    "hit_by": 6,
}
FIELD = {
    "cls": "RCTUITextView",
    "frame": [32, 799, 313, 38],
    "label": "Message DJ Message DJ",
}


class OwnField(unittest.TestCase):
    def test_the_field_holding_its_placeholder_takes_the_touch(self) -> None:
        self.assertTrue(TJ.own_field(FIELD, LABEL))

    def test_another_view_on_top_is_still_covering(self) -> None:
        self.assertFalse(
            TJ.own_field(
                {"cls": "UIView", "frame": [0, 700, 402, 174], "label": "Keyboard"},
                LABEL,
            )
        )  # text
        self.assertFalse(
            TJ.own_field(dict(FIELD, frame=[32, 810, 313, 38]), LABEL)
        )  # does not hold the label's frame
        self.assertFalse(TJ.own_field({"cls": "UIView"}, LABEL))  # no frame, no label
        self.assertFalse(TJ.own_field(None, LABEL))

    def test_a_cover_with_matching_text_is_still_occlusion(self) -> None:
        self.assertFalse(
            TJ.own_field(dict(FIELD, cls="UIView", frame=[0, 0, 402, 874]), LABEL)
        )

    def test_a_different_input_with_a_partial_label_is_still_occlusion(self) -> None:
        self.assertFalse(TJ.own_field(dict(FIELD, label="Message DJ support"), LABEL))


class Manifest(unittest.TestCase):
    def test_settling_verbs_ship_the_rejudge_module(self) -> None:
        manifest = json.loads((HERE / "verbs.json").read_text())
        for name in ("tap", "tap-label", "swipe", "type"):
            with self.subTest(name=name):
                self.assertIn("frostline_tapjudge.py", manifest["verbs"][name]["kit"])


class Fin:
    def __init__(
        self, base: list, after: list, sig: str | None, tree_after: str
    ) -> None:
        self.base, self._after, self.sig, self._tree = base, after, sig, tree_after

    def tiles(self) -> list:
        return self._after

    def tree(self) -> tuple:
        return 1, self._tree


class AfterAnimation(unittest.TestCase):
    def test_a_change_under_the_animation_counts_once_it_ends(self) -> None:
        effect = {
            "screen_changed": False,
            "tree_changed": False,
            "target_animating": True,
        }
        none = TJ.rejudge_after_animation(
            Fin(["a", "b"], ["a", "c"], "x", "x"),
            effect,
            lambda s: {"settled": True},
            lambda n: n,
        )
        self.assertFalse(none)
        self.assertEqual(
            (effect["screen_changed"], effect["judged_after_animation"]), (True, True)
        )

    def test_a_tree_change_after_the_animation_counts(self) -> None:
        effect = {"screen_changed": False, "tree_changed": False}
        self.assertFalse(
            TJ.rejudge_after_animation(
                Fin(["a"], ["a"], "x", "y"),
                effect,
                lambda s: {"settled": True},
                lambda n: n,
            )
        )
        self.assertTrue(effect["tree_changed"])

    def test_a_carousel_that_settles_on_its_next_slide_is_not_the_effect(self) -> None:
        effect = {"screen_changed": False, "tree_changed": False}
        fin = Fin(["a", "b"], ["a", "c"], "x", "x")  # tile 1 was the moving banner
        self.assertTrue(
            TJ.rejudge_after_animation(
                fin, effect, lambda s: {"settled": True}, lambda n: n, ignore={1}
            )
        )
        self.assertFalse(effect["screen_changed"])

    def test_nothing_changed_is_still_no_effect(self) -> None:
        effect = {"screen_changed": False, "tree_changed": False}
        self.assertTrue(
            TJ.rejudge_after_animation(
                Fin(["a"], ["a"], "x", "x"),
                effect,
                lambda s: {"settled": True},
                lambda n: n,
            )
        )

    def test_a_screen_that_keeps_moving_is_unjudged_not_failed(self) -> None:
        effect = {"screen_changed": False, "tree_changed": False}
        self.assertFalse(
            TJ.rejudge_after_animation(
                Fin(["a"], ["b"], "x", "x"),
                effect,
                lambda s: {"settled": False},
                lambda n: n,
            )
        )
        self.assertIn("kept animating", str(effect["unjudged"]))


class DoVerdict(unittest.TestCase):
    def test_dj_false_failures_no_longer_stop_a_sequence(self) -> None:
        # B10: tap 201 200 changed the screen and the tree; the tree's hittable guess was wrong
        raw = {
            "ok": True,
            "cmd": "tap",
            "effect": {
                "screen_changed": True,
                "tree_changed": True,
                "target_hittable": False,
                "covered": None,
            },
        }
        self.assertIsNone(DO.action_failure(raw))
        self.assertIsNone(
            DO.action_failure(dict(raw, effect=dict(raw["effect"], covered=True)))
        )
        # B16: a target that kept animating is unjudged
        self.assertIsNone(
            DO.action_failure(
                {
                    "ok": True,
                    "cmd": "tap-label",
                    "effect": {
                        "screen_changed": False,
                        "tree_changed": False,
                        "target_animating": True,
                        "unjudged": "kept animating",
                    },
                }
            )
        )

    def test_real_failures_still_fail(self) -> None:
        nothing = {"screen_changed": False, "tree_changed": False}
        self.assertEqual(
            DO.action_failure({"ok": True, "cmd": "tap", "effect": nothing}),
            "no-effect",
        )
        self.assertEqual(
            DO.action_failure(
                {
                    "ok": True,
                    "cmd": "tap",
                    "effect": dict(nothing, target_hittable=False),
                }
            ),
            "not-hittable",
        )
        # a labelled tap that went to another view stays covered, change or not
        self.assertEqual(
            DO.action_failure(
                {
                    "ok": True,
                    "cmd": "tap-label",
                    "effect": {
                        "screen_changed": True,
                        "tree_changed": True,
                        "covered": True,
                        "target_hittable": False,
                    },
                }
            ),
            "covered",
        )
        self.assertEqual(
            DO.action_failure({"ok": False, "error": "not-found"}), "not-found"
        )


if __name__ == "__main__":
    unittest.main()
