"""`frostline explore` answers a bad option or choice with one JSON usage error, like every CLI verb (#1350).

B10 (canon 4.37.18) contract suite on the installed kit: explore moved into the shipped workflow extension (#1347) with a plain
argparse parser, so `explore --no-such-option-fl` and `explore APP --alerts no-such-choice-fl` printed argparse usage and no JSON.
"""

import contextlib
import importlib.util
import io
import json
import sys
import unittest
from pathlib import Path

EXTENSIONS = Path(__file__).resolve().parents[2] / "extensions"
sys.path.insert(0, str(EXTENSIONS.parent / "tools"))
_spec = importlib.util.spec_from_file_location(
    "explore_workflow", EXTENSIONS / "explore_workflow.py"
)
assert _spec is not None and _spec.loader is not None
explore_workflow = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(explore_workflow)


class ExploreUsage(unittest.TestCase):
    def answer(self, argv: list[str]) -> tuple[object, dict]:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaises(SystemExit) as stop:
                explore_workflow.main(argv, wrapper=None, json_out=True)
        return stop.exception.code, json.loads(out.getvalue().strip().splitlines()[-1])

    def test_an_unknown_option_is_one_json_usage_error(self) -> None:
        code, reply = self.answer(["--no-such-option-fl"])
        self.assertEqual(code, 2)
        self.assertEqual(
            (reply["ok"], reply["cmd"], reply["error"]), (False, "explore", "usage")
        )

    def test_a_bad_choice_is_one_json_usage_error(self) -> None:
        code, reply = self.answer(["icecubes", "--alerts", "no-such-choice-fl"])
        self.assertEqual(code, 2)
        self.assertEqual(reply["error"], "usage")
        self.assertIn("no-such-choice-fl", reply["message"])


if __name__ == "__main__":
    unittest.main()
