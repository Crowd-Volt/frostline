"""#1657: a scoreboard `hold` step with no `to` runs `tap --hold MS`, which takes whole ms of app time."""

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
                    self.run_step(ms)[1], [["tap", 10, 20, "--hold", want]]
                )

    def test_a_form_it_cannot_read_fails_the_step_and_sends_nothing(self) -> None:
        for ms in ("wall:20s", "soon", 0):
            with self.subTest(ms=ms):
                result, calls = self.run_step(ms)
                self.assertFalse(result["ok"])
                self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
