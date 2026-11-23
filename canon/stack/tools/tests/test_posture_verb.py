"""lab 3 v190: `frostline posture` is one verb everywhere (CLI parser, live-device list, control lease, remote serve, MCP),
and its regions rule matches the runner's (half = one division region at the screen's centre line).
Run: python3 -m unittest canon/stack/tools/tests/test_posture_verb.py"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
_STATE = tempfile.TemporaryDirectory(prefix="fl-posture-")
unittest.addModuleCleanup(_STATE.cleanup)
os.environ.setdefault("FROSTLINE_STATE", _STATE.name)
import frostline as F  # noqa: E402
import frostline_ext as X  # noqa: E402
import frostline_mcp as M  # noqa: E402
import frostline_serve as S  # noqa: E402


class PostureVerb(unittest.TestCase):
    def test_regions_rule(self) -> None:
        self.assertEqual(
            F.POSTURE.posture_spec("half", (402, 874)), "division:201,0,0,874"
        )
        self.assertEqual(F.POSTURE.posture_spec("open", (402, 874)), "")
        self.assertEqual(F.POSTURE.posture_spec("closed", (466, 678)), "")

    def test_registered_everywhere(self) -> None:
        self.assertIn("posture", F.INPUT_COMMANDS)
        self.assertIn("posture", F.ACTS_ON_LIVE_DEVICE)
        self.assertIn("posture", X.PARSER_VERBS)
        self.assertEqual(S.VERBS["posture"][1], ["W"])
        a = F.parser().parse_args(["posture", "half"])
        self.assertEqual((a.cmd, a.state), ("posture", "half"))

    def test_mcp_argv(self) -> None:
        self.assertEqual(
            M._argv_for("posture", {"state": "half", "wait": 5}),
            ["posture", "half", "--wait=5"],
        )
        with self.assertRaises(ValueError):
            M._argv_for("posture", {"state": "flat"})


if __name__ == "__main__":
    unittest.main()
