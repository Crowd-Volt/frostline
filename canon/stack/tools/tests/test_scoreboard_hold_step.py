"""#1657: scoreboard holds run `tap`, `swipe` and `key` with `--hold-ms`, which takes whole ms of app time."""

import importlib.util
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

STACK = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "sb_run_hold", STACK / "scoreboard" / "run.py"
)
assert spec is not None
assert spec.loader is not None
SB = importlib.util.module_from_spec(spec)
sys.modules["sb_run_hold"] = SB
spec.loader.exec_module(SB)


class HoldStep(unittest.TestCase):
    def run_step(self, ms: object) -> tuple[dict[str, Any], list[list[object]]]:
        calls: list[list[object]] = []
        with mock.patch.object(
            SB,
            "fl",
            side_effect=lambda dev, args, timeout: calls.append(args) or {"ok": True},
        ):
            result = SB._run_step("d1", {"hold": [10, 20], "ms": ms}, None, 60)
        return result, calls

    def test_app_time_forms_become_whole_ms(self) -> None:
        for ms, want in (
            (600, "600"),
            ("800ms", "800"),
            ("20s", "20000"),
            ("app:20s", "20000"),
        ):
            with self.subTest(ms=ms):
                self.assertEqual(
                    self.run_step(ms)[1], [["tap", 10, 20, "--hold-ms", want]]
                )

    def steps(self, step: dict[str, Any]) -> tuple[dict[str, Any], list[list[object]]]:
        calls: list[list[object]] = []
        with mock.patch.object(
            SB,
            "fl",
            side_effect=lambda dev, args, timeout: calls.append(args) or {"ok": True},
        ):
            result = SB._run_step("d1", step, None, 60)
        return result, calls

    def test_a_dragged_hold_and_a_held_key_use_hold_ms(self) -> None:
        drag = {"hold": [10, 20], "ms": "2s", "to": [30, 40], "after_ms": "1s"}
        self.assertEqual(
            self.steps(drag)[1],
            [
                [
                    "swipe",
                    10,
                    20,
                    30,
                    40,
                    "300",
                    "--hold-ms",
                    "2000",
                    "--after",
                    "1s",
                ]
            ],
        )
        self.assertEqual(
            self.steps({"key": "ctrl+left", "hold": "800ms", "count": 2})[1],
            [["key", "ctrl+left", "--count", 2, "--hold-ms", "800"]],
        )

    def test_a_key_gap_has_no_command_and_sends_nothing(self) -> None:
        result, calls = self.steps({"key": "delete", "count": 3, "gap": "100ms"})
        self.assertFalse(result["ok"])
        self.assertEqual(calls, [])

    def test_a_form_it_cannot_read_fails_the_step_and_sends_nothing(self) -> None:
        for ms in ("wall:20s", "soon", 0):
            with self.subTest(ms=ms):
                result, calls = self.run_step(ms)
                self.assertFalse(result["ok"])
                self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
