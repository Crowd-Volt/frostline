"""frostline_conditions.py: the reader a recording uses, and the door of a device's conditions unit.
Run: python3 -m unittest canon/stack/tools/tests/test_conditions_tool.py"""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
import frostline_conditions as FC  # noqa: E402
import frostline_record as REC  # noqa: E402

SLOW = {
    "name": "3G",
    "what": "x",
    "network": {"delay_ms": 400, "down_kbps": 400, "up_kbps": 400},
}


class Reader(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name)
        # go/adapters/conditions Folder(state, "cond-1"), pinned on both sides
        self.folder = self.state / "conditions" / "7a0f9f86ee64"

    def keep(self, preset: dict | None) -> None:
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / "now.json").write_text(json.dumps({"preset": preset, "seed": 7}))
        (self.folder / "want.json").write_text('{"unit": "app-1.service"}')

    def read(self, device: str = "cond-1", unit: str | None = "app-1") -> object:
        return FC.device_conditions(self.state, device, unit)

    def test_what_is_in_force_is_read_and_nothing_else_is(self) -> None:
        self.assertIsNone(self.read())
        self.keep(SLOW)
        want = {"name": "3G", "network": SLOW["network"], "seed": 7}
        self.assertEqual(self.read(), want)
        self.assertIsNone(self.read("another"))
        self.keep(None)
        self.assertIsNone(self.read())
        (self.folder / "now.json").write_text("{")
        self.assertIsNone(self.read())

    def test_the_record_of_an_earlier_device_of_the_name_is_not_this_ones(
        self,
    ) -> None:
        self.keep(SLOW)
        self.assertIsNotNone(self.read())
        self.assertIsNone(self.read(unit="app-2"))
        self.assertIsNone(self.read(unit=None))

    def test_a_recording_names_every_condition_it_was_made_under(self) -> None:
        out = self.state / "take"
        out.mkdir()
        said = [None, None, {"name": "3G"}, {"name": "3G"}, {"name": "Offline"}]
        recorder = REC.Recorder(out, out, 1, conditions=lambda: said.pop(0))
        while len(said) > 1:
            recorder.see_conditions()
        recorder.w, recorder.h, recorder.scale = 1, 1, 1
        recorder.clock, recorder.err = "present", None
        recorder.started_ns, recorder.ended_ns = 0, 10**9
        recorder.counts = dict.fromkeys(
            ("missed", "torn_retries", "restarts", "first_count", "last_count"), 0
        )
        recorder.finish()
        summary = json.loads((out / "summary.json").read_text())
        self.assertEqual(
            summary["conditions"], [None, {"name": "3G"}, {"name": "Offline"}]
        )


class Door(unittest.TestCase):
    def test_it_becomes_the_kits_core_and_takes_two_words_only(self) -> None:
        with mock.patch.object(FC.os, "execv") as execv:
            self.assertEqual(FC.main(["keep"]), 2)
            self.assertEqual(FC.main(["other", "/x"]), 2)
            execv.assert_not_called()
            FC.main(["release", "/x"])
        core = str(HERE.parents[2] / "libexec" / "frostline-core")
        execv.assert_called_once()
        self.assertEqual(execv.call_args.args[1], [core, "conditions", "release", "/x"])


if __name__ == "__main__":
    unittest.main()
