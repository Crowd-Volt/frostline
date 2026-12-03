"""lab 3 v190, SURFACE-V2: a foldable's posture is set at launch (`frostline up --posture`) and there is no verb for it afterwards:
the runtime `posture` verb and `d.device.posture` are gone, `up --posture` stays.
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


class PostureIsSetAtLaunch(unittest.TestCase):
    def test_up_takes_it_and_no_verb_does(self) -> None:
        a = F.parser().parse_args(["up", "App", "--posture", "half"])
        self.assertEqual((a.cmd, a.posture), ("up", "half"))
        self.assertNotIn("posture", F.INPUT_COMMANDS)
        self.assertNotIn("posture", X.PARSER_VERBS)
        self.assertIn("posture", X.REMOVED_VERBS)
        self.assertNotIn("posture", S.VERBS)
        with self.assertRaises(SystemExit):
            F.parser().parse_args(["posture", "half"])


if __name__ == "__main__":
    unittest.main()
