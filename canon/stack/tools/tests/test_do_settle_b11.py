"""dj-field B11 (DJ field report 2026-11-23): `do` answered with rows read before its last step settled ("Screen may be
stale"), so DJ's next tap, meant to drop the keyboard, landed on a link that had scrolled under the old rows.

Run: python3 -m unittest canon/stack/tools/tests/test_do_settle_b11.py
"""

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True
import frostline_do as DO  # noqa: E402


def run(action: dict, stills: list) -> tuple[dict, list]:
    calls = []
    stills = list(stills)

    def fake(argv: list, timeout: int = 0) -> tuple[int, str, str]:
        calls.append(argv[0])
        if argv[0] == "wait-stable":
            return 0, json.dumps({"ok": True, "still": stills.pop(0)}), ""
        return 0, json.dumps({"ok": True, "labels": ["Feed"]}), ""

    with mock.patch.object(DO, "cli", fake):
        out = DO.then_look([], json.dumps(action))
    return out, calls


class SettleBeforeAnswering(unittest.TestCase):
    def test_a_settled_action_with_a_clean_effect_is_not_waited_for_again(self) -> None:
        out, calls = run(
            {
                "ok": True,
                "settled": True,
                "effect": {"screen_changed": True, "tree_changed": True},
            },
            [],
        )
        self.assertEqual(calls, ["look"])
        self.assertTrue(out["settled"])

    def test_stale_pixels_or_an_animating_target_settle_first(self) -> None:
        for effect in (
            {
                "screen_changed": False,
                "tree_changed": True,
                "screen_may_be_stale": True,
            },
            {"screen_changed": True, "tree_changed": True, "target_animating": True},
        ):
            with self.subTest(effect=effect):
                out, calls = run(
                    {"ok": True, "settled": True, "effect": effect}, [True]
                )
                self.assertEqual(calls, ["wait-stable", "look"])
                self.assertTrue(out["settled"])

    def test_a_screen_still_moving_gets_a_second_settle_and_says_so(self) -> None:
        out, calls = run(
            {"ok": True, "settled": False, "effect": {"screen_changed": True}},
            [False, True],
        )
        self.assertEqual(calls, ["wait-stable", "wait-stable", "look"])
        self.assertTrue(out["settled"])
        out, calls = run(
            {"ok": True, "settled": False, "effect": {"screen_changed": True}},
            [False, False],
        )
        self.assertEqual(calls, ["wait-stable", "wait-stable", "look"])
        self.assertFalse(
            out["settled"]
        )  # honest: the rows were read while it still moved


if __name__ == "__main__":
    unittest.main()
