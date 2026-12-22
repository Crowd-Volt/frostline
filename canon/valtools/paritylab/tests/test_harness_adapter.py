"""Adapter contract tested against an excerpt of an iPhone 17 XCUITest capture."""

from __future__ import annotations

import io
import json
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from PIL import Image

VALTOOLS = Path(__file__).resolve().parents[2]
if str(VALTOOLS) not in sys.path:
    sys.path.insert(0, str(VALTOOLS))

from paritylab.adapter import adapt_harness
from paritylab.cli import main
from paritylab.schema import SchemaError, load_manifest, sha256_file
from paritylab.scorer import oracle_index_sha256, score_run

CAPTURE = Path(__file__).parent / "fixtures" / "harness-keyboards"
FLOW = {
    "app": "parityprobe",
    "bundle": "dev.frostline.parity.probe",
    "steps": [{"name": "keyboards-00", "do": "launch", "probe": "keyboard-traits"}],
}


def _marked(im):
    """a synthetic capture with something drawn on it: the scorer rejects a one-colour capture as blank"""
    im.paste((255, 255, 255), (30, 30, 50, 50))
    return im


class HarnessAdapterTests(unittest.TestCase):
    def test_recorded_step_and_ax_snapshot_join_to_scorer_input(self):
        manifest, _, _ = load_manifest()
        doc = adapt_harness(CAPTURE, FLOW, manifest, shard="phone-a", output_root=CAPTURE)
        checkpoint = doc["probes"]["keyboard-traits"]["checkpoints"][0]
        self.assertEqual(checkpoint["id"], "keyboards-00")
        self.assertIs(checkpoint["action_ok"], True)
        field = next(n for n in checkpoint["ax_nodes"] if n["id"] == "kb.name")
        self.assertIs(field["hittable"], True)
        self.assertEqual(field["p"], 13)
        self.assertEqual(checkpoint["ax_nodes"][0]["type"], "application")
        self.assertNotIn("png", checkpoint)
        self.assertNotIn("present_generation", checkpoint)
        receipt = score_run(manifest, doc, doc, probe_filter="keyboard-traits")
        self.assertEqual(receipt["exit_code"], 2)
        self.assertEqual(receipt["probes"][0]["failed_channels"], ["geometry_pixels"])
        with self.assertRaisesRegex(SchemaError, "outside shard"):
            adapt_harness(CAPTURE, FLOW, manifest, shard="ipad", output_root=CAPTURE)

    def test_cli_joins_observer_sample_and_indexes_png(self):
        with tempfile.TemporaryDirectory() as tmp:
            real_root = Path(tmp).resolve() / "real"
            real_root.mkdir()
            root = real_root.with_name("alias")
            root.symlink_to(real_root, target_is_directory=True)
            capture = root / "capture"
            shutil.copytree(CAPTURE, capture)
            # Synthetic PNG and observer metadata supplement the recorded step and tree.
            png = capture / "keyboards-00.png"
            _marked(Image.new("RGB", (80, 80), (194, 32, 56))).save(png)
            flow, obs, out = root / "flow.json", root / "obs.json", root / "out.json"
            flow.write_text(json.dumps(FLOW), encoding="utf-8")
            obs.write_text(json.dumps({
                "keyboards-00": {"scale": 2, "viewport": [40, 40], "present_generation": 28, "frame_age_ms": 34}
            }), encoding="utf-8")
            with redirect_stdout(io.StringIO()):
                self.assertEqual(main(["adapt-harness", "--capture", str(capture), "--steps", str(flow),
                                       "--observations", str(obs), "--oracle", "--out", str(out)]), 0)
            doc = json.loads(out.read_text(encoding="utf-8"))
            checkpoint = doc["probes"]["keyboard-traits"]["checkpoints"][0]
            self.assertEqual(checkpoint["png"], "capture/keyboards-00.png")
            self.assertEqual(checkpoint["png_sha256"], sha256_file(png))
            self.assertEqual(checkpoint["present_generation"], 28)
            self.assertEqual(doc["index_sha256"], oracle_index_sha256(doc))
            self.assertEqual(doc["shards"], {})
            manifest, _, _ = load_manifest()
            receipt = score_run(manifest, doc, doc, oracle_root=root, candidate_root=root,
                                probe_filter="keyboard-traits")
            self.assertEqual(receipt["exit_code"], 0, receipt["probes"][0]["reason"])
