"""lab 3 v187: frostline.context_id falls back to the host scene's scene-layer-set row when no snapshot row names the app's
level-0 CA context (the host refused the first frame), and keeps preferring the snapshot row when both exist."""

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["FROSTLINE_HOME"] = str(Path(__file__).resolve().parents[2])
from _scratch import scratch_dir  # noqa: E402

os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="ctx-id-"))
import frostline_core as F  # noqa: E402
from _scratch import run_folder_tmp  # noqa: E402

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it

SNAP = {
    "event": "owned-portrait-frame-refused",
    "frame": {
        "snapshot": {
            "layers": [{"is_ca_context": True, "level": 0, "context_id": 1108973113}]
        }
    },
}
SLS = {
    "event": "scene-layer-set",
    "first_frame_pending": True,
    "layers": [{"context": 3988013572, "level": 0, "ordinal": 0}],
}


class ContextId(unittest.TestCase):
    def write(self, fr: Path, n: int, value: dict, age: int) -> None:
        p = fr / f"uis-initialization-{n}.json"
        p.write_text(json.dumps(value))
        t = time.time() - age
        os.utime(p, (t, t))

    def test_snapshot_row_wins(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            fr = Path(t)
            self.write(fr, 1, SLS, 5)
            self.write(fr, 2, SNAP, 10)
            self.assertEqual(F.context_id(fr), 1108973113)

    def test_scene_layer_set_when_first_frame_was_refused(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            fr = Path(t)
            self.write(fr, 1, {"event": "first-frame-refused", "errno": 96}, 3)
            self.write(fr, 2, SLS, 5)
            self.assertEqual(F.context_id(fr), 3988013572)

    def test_no_level_zero_context_is_none(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            fr = Path(t)
            self.write(fr, 1, dict(SLS, layers=[{"context": 77, "level": 1}]), 3)
            self.write(fr, 2, dict(SLS, layers=[{"context": 0, "level": 0}]), 4)
            (fr / "uis-initialization-3.json").write_text("{")
            self.assertIsNone(F.context_id(fr))

    def test_bounded_lookup_reads_scene_layer_set_and_keeps_snapshot_precedence(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as t:
            fr = Path(t)
            self.write(fr, 1, SLS, 5)
            self.assertEqual(F.context_id(fr, bounded=True), 3988013572)
            self.write(fr, 2, SNAP, 10)
            self.assertEqual(F.context_id(fr, bounded=True), 1108973113)

    def test_bounded_lookup_skips_non_receipts_and_oversize_rows(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            fr = Path(t)
            outside = fr / "other.json"
            outside.write_text(json.dumps(SLS))
            (fr / "uis-initialization-1.json").symlink_to(outside)
            self.write(fr, 2, dict(SLS, padding="x" * (256 * 1024)), 1)
            self.write(
                fr, 3, dict(SLS, layers=[{"context": {"invalid": True}, "level": 0}]), 2
            )
            self.assertIsNone(F.context_id(fr, bounded=True))


if __name__ == "__main__":
    unittest.main()
