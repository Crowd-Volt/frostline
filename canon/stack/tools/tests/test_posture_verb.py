"""A foldable's posture: `frostline up --posture` at launch, `frostline device posture open|half|closed` live (ios27-duo D1,
root ruling on DESIGN-ios27-duo.md section 0). SURFACE-V2's bare runtime `posture` verb stays removed; `device posture` is
served by the Go core (canon/go/service/verbs/observe/deviceposture.go), and the Python parser takes its grammar from verbs.json.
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
import frostline_core as F  # noqa: E402
import frostline_ext as X  # noqa: E402
import frostline_run_policy as S  # noqa: E402


class Posture(unittest.TestCase):
    def test_up_takes_it_and_no_verb_does(self) -> None:
        a = F.parser().parse_args(["up", "App", "--posture", "half"])
        self.assertEqual((a.cmd, a.posture), ("up", "half"))
        self.assertNotIn("posture", F.INPUT_COMMANDS)
        self.assertNotIn("posture", X.PARSER_VERBS)
        self.assertIn("posture", X.REMOVED_VERBS)
        self.assertNotIn("posture", S.VERBS)
        with self.assertRaises(SystemExit):
            F.parser().parse_args(["posture", "half"])

    def test_device_posture_parses_from_the_catalog(self) -> None:
        a = F.parser().parse_args(["device", "posture", "half"])
        self.assertEqual((a.cmd, a.action, a.state), ("device", "posture", "half"))
        self.assertEqual(S.VERBS["device posture"], "drive")
        with self.assertRaises(SystemExit):
            F.parser().parse_args(["device", "posture", "flat"])


if __name__ == "__main__":
    unittest.main()
