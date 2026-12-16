"""The generic human line of a reply with no renderer of its own names only the values a reply has (dogfood 12-14)."""

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_human as H  # noqa: E402


class GenericLine(unittest.TestCase):
    def test_a_value_the_reply_does_not_have_is_left_out(self) -> None:
        ui = mock.Mock(mark=lambda k: "ok", c=lambda code, t: t)
        reply = {
            "ok": True,
            "file": "/home/u/parity.yaml",
            "name": None,
            "appId": "dev.example.app",
            "app_id_alias": None,
            "steps": [{"step": "1"}],
            "passed": 10,
        }
        line = H.render(ui, "example", reply)[0]
        self.assertEqual(
            line,
            "ok example · file /home/u/parity.yaml, appId dev.example.app, passed 10",
        )
        self.assertNotIn("None", line)


class FlowLines(unittest.TestCase):
    """onboarding-3: under FROSTLINE_OUTPUT=human, `test flow` printed a JSON line per step and a
    generic result line ("flow · file ..., appId ..."); a person reads each step and the result in words."""

    ui = mock.Mock(
        mark=lambda k: {"ok": "+", "fail": "x"}.get(k, k), c=lambda code, t: t
    )

    def test_a_step_says_what_it_did(self) -> None:
        step = {"cmd": "tapOn", "arg": {"text": "General"}}
        line = H.flow_step(self.ui, "3", step, {"status": "passed", "ms": 412})
        self.assertEqual(line, '  + 3 tapOn "General"  412 ms')
        line = H.flow_step(
            self.ui,
            "4",
            {"cmd": "assertVisible", "arg": "About"},
            {"status": "failed", "ms": 5000},
        )
        self.assertEqual(line, '  x 4 assertVisible "About"  5000 ms')
        self.assertNotIn(
            "{",
            H.flow_step(
                self.ui,
                "1",
                {"cmd": "launchApp", "arg": None},
                {"status": "passed", "ms": 9},
            ),
        )

    def test_the_result_is_one_line_and_where_its_output_is(self) -> None:
        reply = {
            "ok": True,
            "cmd": "flow",
            "file": "/home/u/parity.yaml",
            "name": None,
            "passed": 9,
            "warned": 1,
            "flow_s": 6.3,
            "output": "/home/u/out",
            "steps": [{"n": "1"}],
            "next": "frostline down",
        }
        self.assertEqual(
            H.render(self.ui, "flow", reply),
            [
                "+ parity.yaml passed: 10 steps in 6.3 s, 1 warned",
                "  Output  /home/u/out",
                "  Next  frostline down",
            ],
        )


if __name__ == "__main__":
    unittest.main()
