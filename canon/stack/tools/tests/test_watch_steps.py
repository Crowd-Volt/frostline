"""`watch TARGET --during "STEP; STEP"`: the steps are screen commands, parsed as typed calls (SURFACE-V2: watch replaces take)."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import frostline_run_verbs as verbs  # noqa: E402


class WatchSteps(unittest.TestCase):
    def test_steps_split_on_semicolons_outside_quotes(self) -> None:
        steps = verbs.watch_steps('tap "Sign; in"; wait Done --timeout 5 ; key return')
        self.assertEqual([step["name"] for step in steps], ["tap", "wait", "key"])
        self.assertEqual(steps[0]["args"]["pos"], ["Sign; in"])
        self.assertEqual(steps[1]["args"], {"pos": ["Done"], "flags": {"timeout": 5}})

    def test_steps_compile_to_typed_calls(self) -> None:
        calls = [
            verbs.watch_action(step)
            for step in verbs.watch_steps(
                "tap Save; wait Done --gone; wait --still --ms 300; swipe 1 2 3 4"
            )
        ]
        self.assertEqual(calls[0], 'd.tap({"label": "Save"},{})')
        self.assertEqual(calls[1], 'd.wait("Done",{"gone": true})')
        self.assertIn('d.wait({"still": true, "ms": 300})', calls[2])
        self.assertEqual(calls[3], "d.swipe(1.0, 2.0, 3.0, 4.0)")

    def test_a_step_that_would_change_the_session_is_refused(self) -> None:
        for text in (
            "up Notes",
            "down",
            "relaunch",
            "record out",
            "take out",
            "tap Save; down",
        ):
            with self.assertRaises(ValueError, msg=text):
                verbs.watch_steps(text)

    def test_the_step_count_and_options_are_bounded(self) -> None:
        with self.assertRaises(ValueError):
            verbs.watch_steps("; ".join(["key return"] * 13))
        with self.assertRaises(ValueError):
            verbs.watch_steps("")
        with self.assertRaises(ValueError):
            verbs.watch_steps("tap Save --device other")


if __name__ == "__main__":
    unittest.main()
