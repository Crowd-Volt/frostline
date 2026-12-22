"""Receipt scores keep action results and observed value differences independent."""

import json
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from paritylab.receipt_scorer import score_receipts
from paritylab.schema import SchemaError


class ReceiptScorerTests(unittest.TestCase):
    def setUp(self):
        scratch = self.enterContext(tempfile.TemporaryDirectory())
        self.root = Path(scratch)
        for name in ("as-built", "fixed", "linux"):
            (self.root / name).mkdir()

    def write(self, folder, *receipts):
        runs = []
        for number, receipt in enumerate(receipts, 1):
            runs.append({
                "run": number,
                "steps": [{"step": "measure", "ok": True, "receipt": receipt}],
            })
        (self.root / folder / "probe.json").write_text(json.dumps({"probe": "probe", "runs": runs}))

    def score(self, tolerances=None):
        return score_receipts(self.root, self.root / "linux", tolerances or {})["probes"]["probe"]

    def test_uses_fixed_oracle_and_keeps_differing_values_on_passing_steps(self):
        self.write("as-built", {"motion": 1}, {"motion": 1})
        self.write("fixed", {"motion": 10, "flag": True}, {"motion": 12, "flag": True})
        self.write("linux", {"motion": 11, "flag": 1}, {"motion": 12, "flag": True})
        score = self.score()
        fields = score["checkpoints"]["measure"]["fields"]
        self.assertEqual(fields["motion"]["status"], "within_mac_variance")
        self.assertEqual(fields["flag"]["status"], "outside_mac_variance")
        self.assertTrue(score["passing_with_value_gap"])

    def test_reports_tolerance_separately_from_measured_variance(self):
        self.write("as-built", {"position": 10}, {"position": 12})
        self.write("linux", {"position": 13}, {"position": 12})
        score = self.score({"probe": {"measure": {"position": 1}}})
        self.assertEqual(score["checkpoints"]["measure"]["fields"]["position"]["status"], "within_tolerance")
        self.assertFalse(score["passing_with_value_gap"])
        with self.assertRaises(SchemaError):
            self.score({"probe": {"measure": {"typo": 1}}})

    def test_missing_checkpoint_and_missing_receipt_are_distinct(self):
        self.write("as-built", {"value": None}, {"value": None})
        self.write("linux", {})
        score = self.score()
        self.assertEqual(score["candidate_pass"], {1: True, 2: None})
        field = score["checkpoints"]["measure"]["fields"]["value"]
        self.assertEqual(field["status"], "missing_candidate")
        self.assertEqual(field["candidate"], {})
        self.assertEqual(field["mac"], {1: None, 2: None})
