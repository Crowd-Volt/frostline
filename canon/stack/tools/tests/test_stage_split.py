"""W2-tap (lab 4 11-25): FROSTLINE_STAGES=1 adds the arm / verb / settle split (stages_ms) to an input verb's reply."""

import os
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from _scratch import scratch_dir

sys.dont_write_bytecode = True
TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-stages-"))
sys.argv = ["frostline"]
import frostline_core as FL  # noqa: E402


class StagesTest(unittest.TestCase):
    def settle(self) -> "FL.Settle":
        st = FL.Settle.__new__(FL.Settle)
        st.burst = None
        st.s = {"id": "s-stage"}
        st.t_arm = time.monotonic() - 0.30
        st.t_armed = time.monotonic() - 0.20
        return st

    def test_split_only_when_asked(self) -> None:
        st = self.settle()
        with (
            patch.object(FL.Settle, "_finish", lambda self, out, **k: dict(out)),
            patch.dict(os.environ, {"FROSTLINE_STAGES": ""}),
        ):
            self.assertNotIn("stages_ms", st.finish({"ok": True}))

    def test_split_names_arm_verb_and_settle(self) -> None:
        st = self.settle()
        with (
            patch.object(FL.Settle, "_finish", lambda self, out, **k: dict(out)),
            patch.dict(os.environ, {"FROSTLINE_STAGES": "1"}),
        ):
            out = st.finish({"ok": True})
        self.assertEqual(sorted(out["stages_ms"]), ["arm", "settle", "verb"])
        self.assertGreaterEqual(out["stages_ms"]["arm"], 90)
        self.assertGreaterEqual(out["stages_ms"]["verb"], 190)

    def test_split_is_added_to_a_failed_verb_too(self) -> None:
        st = self.settle()
        with (
            patch.object(FL.Settle, "_finish", lambda self, out, **k: out),
            patch.dict(os.environ, {"FROSTLINE_STAGES": "1"}),
        ):
            out = st.finish({"ok": False})
        self.assertIn("stages_ms", out)  # the split is about time, not outcome

    def test_only_the_value_one_turns_the_split_on(self) -> None:
        for value in ("0", "true", "yes"):
            st = self.settle()
            with (
                patch.object(FL.Settle, "_finish", lambda self, out, **k: dict(out)),
                patch.dict(os.environ, {"FROSTLINE_STAGES": value}),
            ):
                self.assertNotIn("stages_ms", st.finish({"ok": True}), value)

    def test_the_real_finish_output_is_unchanged_when_the_split_is_off(self) -> None:
        reply = {"ok": False, "error": "x", "n": [1, 2]}
        for value in ("", "0"):
            with patch.dict(os.environ, {"FROSTLINE_STAGES": value}):
                self.assertEqual(self.settle().finish(dict(reply)), reply, value)

    def test_the_real_finish_only_adds_stages_ms_when_the_split_is_on(self) -> None:
        reply = {"ok": False, "error": "x"}
        with patch.dict(os.environ, {"FROSTLINE_STAGES": "1"}):
            out = self.settle().finish(dict(reply))
        self.assertEqual({k: v for k, v in out.items() if k != "stages_ms"}, reply)
        self.assertEqual(sorted(out["stages_ms"]), ["arm", "settle", "verb"])


if __name__ == "__main__":
    unittest.main()
