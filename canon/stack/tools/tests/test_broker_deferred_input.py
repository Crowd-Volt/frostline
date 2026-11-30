"""Code Mode after an input the server settles in the background (W2-input review of #1810)."""

import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_run as run  # noqa: E402


def broker() -> run.Broker:
    return run.Broker(
        lambda argv, _rid: {"ok": True}, run_id="r-deferred", device="d1", journal=False
    )


class DeferredInputs(unittest.TestCase):
    def verdict_for(self, after_action: object, previous: object) -> object:
        b: Any = broker()
        b.after_action = after_action
        seen: dict[str, object] = {}

        def perceive(
            _result: object, _current: object, _last: object, **kwargs: object
        ) -> None:
            seen.update(kwargs)

        with mock.patch("frostline_lookdiff.perceive", perceive):
            b._look_reply({"ok": True, "previous_input": previous}, {})
        self.assertFalse(b.after_action, "the verdict is spent once a look has read it")
        return seen["after_action"]

    def test_the_look_after_a_deferred_input_says_the_screen_did_not_move(
        self,
    ) -> None:
        moved = {"cmd": "tap", "effect": {"screen_changed": False}}
        self.assertEqual(self.verdict_for(True, moved), "unchanged")

    def test_a_moved_screen_or_no_earlier_input_changes_nothing(self) -> None:
        self.assertIs(
            self.verdict_for(True, {"effect": {"screen_changed": True}}), True
        )
        self.assertIs(self.verdict_for(True, None), True)
        self.assertIs(
            self.verdict_for(False, {"effect": {"screen_changed": False}}), False
        )

    def test_a_deferred_action_is_not_an_unsettled_one_in_the_trace(self) -> None:
        def cli(argv: list[str], _rid: str) -> dict[str, object]:
            return {
                "ok": True,
                "cmd": "key",
                "settled": False,
                "settle_note": "settling in the background: ...",
            }

        b = run.Broker(cli, run_id="r-deferred", device="d1", journal=False)
        b.handle({"op": "key", "args": {"name": "return"}})
        self.assertIsNone(b.trace[-1]["settled"])
        self.assertTrue(b.trace[-1]["ok"])


if __name__ == "__main__":
    unittest.main()
