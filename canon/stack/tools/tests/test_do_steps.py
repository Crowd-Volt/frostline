import json
import unittest
from unittest.mock import patch

import frostline_do as mcp


class Do(unittest.TestCase):
    def reply(self, **fields: object) -> tuple[int, str, str]:
        return 0, json.dumps(dict(ok=True, **fields)), ""

    def test_runs_steps_in_order_with_an_expectation_and_final_labels(self) -> None:
        steps = [
            {
                "tool": "tap_label",
                "arguments": {"label": "General"},
                "expect": {"visible": ["About"]},
            },
            {"tool": "wait_for", "arguments": {"label": "About"}},
        ]
        replies = [
            self.reply(settled=True),
            self.reply(),
            self.reply(),
            self.reply(still=True),
            self.reply(labels=[{"label": "About"}]),
        ]
        with patch.object(mcp, "cli", side_effect=replies) as cli:
            result = mcp.run_steps(["--device", "d2"], steps)
        self.assertEqual(
            [c.args[0][:3] for c in cli.call_args_list],
            [
                ["--device", "d2", verb]
                for verb in ("tap-label", "expect", "wait-for", "wait-stable", "look")
            ],
        )
        self.assertEqual(
            result,
            {
                "ok": True,
                "steps_done": 2,
                "labels": [{"label": "About"}],
                "settled": True,
            },
        )

    def test_expectation_failure_stops_before_the_next_action(self) -> None:
        steps = [{"tool": "back", "expect": {"gone": ["About"]}}, {"tool": "back"}]
        failure = (
            16,
            '{"ok":false,"error":"expectation","message":"About remained"}',
            "",
        )
        with patch.object(
            mcp,
            "cli",
            side_effect=[
                self.reply(),
                failure,
                self.reply(labels=[{"label": "About"}]),
            ],
        ) as cli:
            result = mcp.run_steps([], steps)
        self.assertFalse(result["ok"])
        self.assertEqual(
            [c.args[0][0] for c in cli.call_args_list], ["back", "expect", "look"]
        )
        record = result
        self.assertEqual(record["failed_step"], 1)
        self.assertEqual(record["steps_done"], 0)
        self.assertEqual(record["failed_at"], "expect")
        self.assertEqual(record["message"], "About remained")
        self.assertEqual(record["labels"], [{"label": "About"}])

    def test_prevalidates_later_steps_before_any_input(self) -> None:
        steps = [
            {"tool": "back"},
            {"tool": "tap", "arguments": {"x": 10, "device": "another"}},
        ]
        with (
            patch.object(mcp, "cli") as cli,
            self.assertRaisesRegex(ValueError, "do step 2"),
        ):
            mcp.run_steps([], steps)
        cli.assert_not_called()

    def test_wait_stable_and_single_tool_options_work_inside_do(self) -> None:
        steps = [
            {
                "tool": "tap",
                "arguments": {"x": 10, "y": 20, "device": "d2", "then": "look"},
            },
            {"tool": "wait_stable", "arguments": {"or_after": 2}},
        ]
        plan = mcp.step_plan(steps, "d2")
        self.assertEqual(plan[0][0], ["tap", 10, 20])
        self.assertIn("--or-after=2", plan[1][0])

    def test_human_lease_refuses_do_without_an_extra_tree_call(self) -> None:
        refusal = {
            "ok": False,
            "error": "human-has-control",
            "holder": "Owner",
            "since": "2026-11-19T00:00:00Z",
            "idle_remaining_s": 42,
            "next": "frostline control take",
        }
        with patch.object(
            mcp, "cli", return_value=(19, json.dumps(refusal), "")
        ) as cli:
            result = mcp.run_steps([], [{"tool": "back"}, {"tool": "back"}])
        cli.assert_called_once()
        record = result
        self.assertFalse(result["ok"])
        expected = dict(refusal, failed_step=1, steps_done=0, failed_at="action")
        self.assertEqual(record, expected)
