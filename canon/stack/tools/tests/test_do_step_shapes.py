"""Eval run 1, S3 (7 runs): `do` with {"tap_label": "Username"}, {"tap": {"x": 201, "y": 186}} or "tap-label X" was rejected with the Maestro
command list and no sign of the valid form. The shapes agents write are accepted; what is still wrong shows the valid form.
Run: python3 -m unittest canon/stack/tools/tests/test_mcp_do_step_shapes.py"""

import importlib.util
import os
import unittest
from pathlib import Path
from types import ModuleType
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parents[1]


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "frostline_mcp_do", HERE / "frostline_do.py"
    )
    assert spec is not None and spec.loader is not None
    mcp = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mcp)
    return mcp


class Shapes(unittest.TestCase):
    def setUp(self) -> None:
        patcher = mock.patch.dict(
            os.environ,
            {
                "FROSTLINE_HOME": str(HERE.parent),
                "FROSTLINE_STATE": scratch_dir(self.addCleanup, prefix="fl-do-"),
            },
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.mcp = load()

    def test_the_shapes_from_the_eval_runs_become_tool_steps(self) -> None:
        N = self.mcp.normalize_do_step
        self.assertEqual(
            N({"tap_label": "Username"}),
            {"tool": "tap_label", "arguments": {"label": "Username"}},
        )
        self.assertEqual(
            N({"tap": {"x": 201, "y": 186}}),
            {"tool": "tap", "arguments": {"x": 201, "y": 186}},
        )
        self.assertEqual(
            N({"tap-label": "Sign in", "expect": {"visible": ["Home"]}}),
            {
                "tool": "tap_label",
                "arguments": {"label": "Sign in"},
                "expect": {"visible": ["Home"]},
            },
        )
        self.assertEqual(
            N({"type": "hello"}), {"tool": "type", "arguments": {"text": "hello"}}
        )
        self.assertEqual(
            N({"wait_for": {"label": "Done", "timeout": 5}}),
            {"tool": "wait_for", "arguments": {"label": "Done", "timeout": 5}},
        )
        self.assertEqual(N({"back": True}), {"tool": "back", "arguments": {}})
        self.assertEqual(
            N('tap-label "Tapped 0×"'),
            {"tool": "tap_label", "arguments": {"label": "Tapped 0×"}},
        )
        self.assertEqual(
            N("tap 200 400"), {"tool": "tap", "arguments": {"x": 200.0, "y": 400.0}}
        )
        self.assertEqual(N("back"), {"tool": "back", "arguments": {}})

    def test_what_is_not_a_tool_step_is_left_alone(self) -> None:
        N = self.mcp.normalize_do_step
        for step in (
            {"tool": "tap_label", "arguments": {"label": "x"}},
            {"tapOn": "General"},
            {"inputText": "a"},
            {"launchApp": {}},
            {"tap_label": ["a"]},
            "tapOn: General",
            "launchApp",
            5,
            {"tap_label": "a", "type": "b"},
        ):
            with self.subTest(step=step):
                self.assertEqual(N(step), step)

    def test_a_sequence_of_agent_shapes_runs_as_tool_steps_and_maestro_stays_maestro(
        self,
    ) -> None:
        steps = [{"tap_label": "Username"}, {"type": "ann"}, 'tap-label "Sign in"']
        self.assertFalse(self.mcp.uses_flow_steps(steps))
        self.assertTrue(
            all(isinstance(s, dict) and s["tool"] for s in steps)
        )  # normalized in place: run_steps sees the tool steps
        maestro = [{"tapOn": "General"}, {"assertVisible": "About"}]
        self.assertTrue(self.mcp.uses_flow_steps(maestro))
        self.assertEqual(maestro, [{"tapOn": "General"}, {"assertVisible": "About"}])

    def test_mixing_says_what_a_tool_step_is(self) -> None:
        with self.assertRaises(ValueError) as e:
            self.mcp.uses_flow_steps(
                [{"tool": "tap_label", "arguments": {"label": "a"}}, {"tapOn": "b"}]
            )
        self.assertIn(
            '{"tool": "tap_label", "arguments": {"label": "General"}', str(e.exception)
        )


if __name__ == "__main__":
    unittest.main()
