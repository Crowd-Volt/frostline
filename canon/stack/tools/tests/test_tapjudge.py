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
import frostline_tapjudge as TJ  # noqa: E402


class Manifest(unittest.TestCase):
    def test_settling_verbs_ship_the_rejudge_module(self) -> None:
        manifest = json.loads((HERE / "verbs.json").read_text())
        for name in ("tap", "swipe", "type"):
            with self.subTest(name=name):
                self.assertIn(
                    "frostline_tapjudge.py", manifest["operations"][name]["kit"]
                )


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


if __name__ == "__main__":
    unittest.main()
