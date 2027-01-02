"""The flow that `frostline test save` makes of a run (canon/go/domain/flowsave) is one that `frostline test flow` takes."""

import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import frostline_core as F  # noqa: E402

SAVED = HERE.parents[2] / "go/domain/flowsave/testdata/saved.yaml"


class Saved(unittest.TestCase):
    def test_the_reader_takes_it(self) -> None:
        with mock.patch.object(F, "read_session", return_value=None):
            header, steps = F.flow_load(SAVED)
        self.assertEqual(header["appId"], "dev.example.ask")
        self.assertEqual(
            [step["cmd"] for step in steps[:6]],
            ["launchApp", "tapOn", "tapOn", "eraseText", "inputText", "tapOn"],
        )
        self.assertEqual(steps[4]["arg"], "Grace $5.00 (two)")
        self.assertEqual(steps[5]["arg"], {"text": "Remove", "index": 1})


if __name__ == "__main__":
    unittest.main()
