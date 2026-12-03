"""The board's `tap_label`, `expect` and `until` steps keep what the removed `tap-label --drawn` and `find` did (#1952):
an exact match, else a substring; typed text counts; a tap waits until its target is drawn."""

import importlib.util
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

STACK = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location(
    "sb_run_label", STACK / "scoreboard" / "run.py"
)
assert spec is not None
SB = importlib.util.module_from_spec(spec)
assert spec.loader is not None
sys.modules["sb_run_label"] = SB
spec.loader.exec_module(SB)


def node(label: str, ident: str | None = None) -> dict[str, Any]:
    return {
        "label": label,
        "id": ident,
        "vis": True,
        "c": [10, 20],
        "f": [0, 0, 20, 40],
    }


class LabelSteps(unittest.TestCase):
    def step(
        self, step: dict[str, Any], labels: list[str], ink: list[object] | None = None
    ) -> tuple[dict[str, Any], list[list[object]]]:
        calls: list[list[object]] = []
        looks = iter(ink or [])
        patches = {
            "tree": lambda *a, **k: {
                "ok": True,
                "nodes": [node(*x.split("#")) for x in labels],
            },
            "fl": lambda dev, args, timeout: calls.append(args) or {"ok": True},
            "shot_drawn": lambda dev, adir, nodes: [next(looks, True)] * len(nodes),
            "ocr_has": lambda dev, label: False,
        }
        for name, fake in patches.items():
            patcher = mock.patch.object(SB, name, fake)
            patcher.start()
            self.addCleanup(patcher.stop)
        with mock.patch.object(SB.time, "sleep"):
            result = SB._run_step("d1", step, Path("/nonexistent"), 60)
        return result, calls

    def test_a_label_that_is_only_part_of_a_node_is_found_when_none_is_exact(
        self,
    ) -> None:
        result, calls = self.step({"expect": "Receive"}, ["Receive\nTab 1 of 3"])
        self.assertTrue(result["ok"], result)
        self.assertEqual(calls, [])
        self.assertFalse(self.step({"expect": "OK"}, ["OKAY"])[0]["ok"])

    def test_an_identifier_names_a_node_as_it_does_for_the_cli(self) -> None:
        # NetNewsWire's toolbar button reads "add"; the flow names its SF Symbol identifier
        result, calls = self.step({"tap_label": "plus"}, ["add#plus"])
        self.assertTrue(result["ok"], result)
        self.assertEqual(calls, [["tap", "plus"]])

    def test_a_tap_waits_until_its_target_is_drawn(self) -> None:
        result, calls = self.step(
            {"tap_label": "plus", "wait": 5}, ["plus"], ink=[False, False, True]
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(calls, [["tap", "plus"]])
        result, calls = self.step({"tap_label": "plus"}, ["plus"], ink=[False])
        self.assertFalse(result["ok"])
        self.assertIn("not drawn", result["error"])
        self.assertEqual(calls, [])

    def test_a_count_needs_that_many_matches(self) -> None:
        self.assertTrue(
            self.step({"expect": "a@b", "count": 2}, ["a@b", "a@b"])[0]["ok"]
        )
        self.assertFalse(self.step({"expect": "a@b", "count": 2}, ["a@b"])[0]["ok"])


if __name__ == "__main__":
    unittest.main()
