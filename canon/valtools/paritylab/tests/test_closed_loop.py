"""Mutations of captured evidence must turn the corresponding probe red."""

from __future__ import annotations

import copy
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

from PIL import Image

VALTOOLS = Path(__file__).resolve().parents[2]
if str(VALTOOLS) not in sys.path:
    sys.path.insert(0, str(VALTOOLS))

from paritylab.adapter import adapt_harness
from paritylab.observations import motion_evidence
from paritylab.run_frostline import score_captures, select_flow
from paritylab.schema import SchemaError, load_manifest, sha256_file

CAPTURE = Path(__file__).parent / "fixtures" / "harness-keyboards"
NAME = "keyboards-00"


def _marked(im):
    """a synthetic capture with something drawn on it: the scorer rejects a one-colour capture as blank"""
    im.paste((255, 255, 255), (30, 30, 50, 50))
    return im


def trajectory():
    return {
        "event_s": 100.0,
        "samples": [{"t": 100 + tick / 60, "x": min(20, max(0, tick - 2)), "y": 5.0, "opacity": 1.0}
                    for tick in range(-3, 63)],
    }


class ClosedLoopTests(unittest.TestCase):
    def setUp(self):
        self.manifest, _, _ = load_manifest()
        self.probe = next(p for p in self.manifest["probes"] if p["id"] == "keyboard-traits")
        self.flow = {
            "app": "parityprobe", "bundle": "dev.frostline.parity.probe",
            "steps": [{"name": NAME, "do": "launch", "probe": self.probe["id"], "expect": ["kb.name"]}],
        }
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        shutil.copytree(CAPTURE, self.root, dirs_exist_ok=True)
        self.png = self.root / f"{NAME}.png"
        _marked(Image.new("RGB", (80, 80), (194, 32, 56))).save(self.png)
        self.rows = self.root / "steps.jsonl"
        self.row = json.loads(self.rows.read_text())
        self.row["expect"] = {"kb.name": True}
        self.display = {"present_gen": 28, "frame_age_ms": 34.1, "scale": 2, "viewport": [40, 40]}
        self.row["display"] = self.display

    def adapt(self):
        self.rows.write_text(json.dumps(self.row) + "\n")
        return adapt_harness(self.root, self.flow, self.manifest, shard=None, output_root=self.root)

    def result(self, reference, candidate, health=None):
        [row] = score_captures(self.manifest, self.flow, [self.probe], reference, self.root, candidate, self.root,
                               health or {})
        return row

    def test_same_display_receipt_for_native_and_mac(self):
        native = self.adapt()
        del self.row["display"]
        mac = self.root / f"{NAME}.display.json"
        mac.write_text(json.dumps({**self.display, "png_sha256": sha256_file(self.png)}))
        oracle = self.adapt()
        self.assertEqual(oracle, native)
        self.assertEqual(self.result(oracle, native)["verdict"], "PASS")

        # An observer cannot reuse a valid receipt with another image.
        _marked(Image.new("RGB", (80, 80), (100, 150, 200))).save(self.png)
        row = self.result(self.adapt(), native)
        self.assertEqual(row["verdict"], "FAIL")
        self.assertIn("oracle:display receipt does not match checkpoint PNG", " ".join(row["reasons"]))

    def test_bad_generation_age_and_viewport_fail_closed(self):
        good = self.adapt()
        for change, expected in (
            ({"present_gen": True}, "invalid present generation"),
            ({"frame_age_ms": 2001}, "stale_frame"),
            ({"viewport": [80, 80]}, "disagrees with PNG dimensions"),
        ):
            with self.subTest(change=change):
                self.row["display"] = {**self.display, **change}
                row = self.result(good, self.adapt())
                self.assertEqual(row["verdict"], "FAIL")
                self.assertIn(expected, " ".join(row["reasons"]))

    def test_same_missing_receipt_cannot_self_pass(self):
        del self.row["expect"]
        evidence = self.adapt()
        row = self.result(evidence, evidence)
        self.assertEqual(row["verdict"], "FAIL")
        self.assertIn("candidate:keyboards-00:missing_receipt:kb.name", row["reasons"])

    def test_runner_hang_blocks_otherwise_valid_pair(self):
        evidence = self.adapt()
        row = self.result(evidence, evidence, {"candidate": {"error": "hang:test case stalled"}})
        self.assertEqual(row["verdict"], "FAIL")
        self.assertIn("candidate:hang:test case stalled", row["reasons"])

    def test_filter_leaves_setup_and_selected_probe(self):
        setup = {"name": "setup", "do": "launch"}
        flow = {**self.flow, "steps": [setup, *self.flow["steps"], {"name": "other", "probe": "tabs"}]}
        selected_flow, selected = select_flow(flow, self.manifest, self.probe["dimension"], self.probe["id"])
        self.assertEqual(selected, [self.probe])
        self.assertEqual(selected_flow["steps"], [setup, *self.flow["steps"]])

    def test_motion_observation_requires_movement_and_measured_terminal_hold(self):
        raw = trajectory()
        good = motion_evidence(raw)
        self.assertAlmostEqual(good["onset_s"], 3 / 60)
        self.assertAlmostEqual(good["settle_s"], 22 / 60)
        self.assertEqual(good["samples"][-1]["x"], 20)
        for mutate, reason in (
            (lambda s: s.__setitem__(4, s[3]), "not strictly increasing"),
            (lambda s: s.__delitem__(slice(10, 20)), "frame gap"),
            (lambda s: s.__delitem__(slice(30, None)), "does not bracket"),
            (lambda s: [sample.update(x=0) for sample in s], "never moved"),
            (lambda s: s[-1].update(x=42), "terminal hold"),
        ):
            with self.subTest(reason=reason):
                bad = copy.deepcopy(raw)
                mutate(bad["samples"])
                with self.assertRaisesRegex(SchemaError, reason):
                    motion_evidence(bad)


if __name__ == "__main__":
    unittest.main()
