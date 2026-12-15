"""A take of a still screen is a recording, not an error, unless the caller asks for motion. aws-graviton3 (.39, first hour on
a fresh box): `record --seconds 3` on a still screen exited 17, "1 frame kept", and needed --min-frames 1, which the G4 run on
.37 did not.

Run: cd canon/stack/tools/tests && python3 -m unittest test_record_still_default"""

import json
import os
import sys
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402


class StillTakeDefault(unittest.TestCase):
    def default(self) -> int:
        args = F.parser().parse_args(["record", "/tmp/take", "--seconds", "3"])
        return args.min_frames

    def test_the_default_keeps_a_still_take(self) -> None:
        self.assertEqual(self.default(), 1)

    def test_the_catalog_says_the_same_default(self) -> None:
        verbs = json.loads((TOOLS / "verbs.json").read_text())["operations"]
        (arg,) = [x for x in verbs["record"]["args"] if x["name"] == "min_frames"]
        self.assertEqual(arg["default"], self.default())


if __name__ == "__main__":
    unittest.main()
