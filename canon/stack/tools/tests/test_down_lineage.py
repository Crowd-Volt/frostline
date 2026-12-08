"""a launch that took another's place (a relaunch's restart, open-url's switch to Safari) answers to that one's id: the warm
pool's cancel judges `down --session OLD` as the Go verb does (domain/lifecycle.DownMismatch, BUG-open-url-session-name)."""

import argparse
import os
import sys
import unittest
from pathlib import Path

from _scratch import scratch_dir

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["FROSTLINE_HOME"] = str(Path(__file__).resolve().parents[2])
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="down-lineage-"))
sys.argv = ["frostline"]
import frostline_core as F  # noqa: E402 (after the env it reads at import)


class DownLineage(unittest.TestCase):
    def test_a_stop_for_a_launch_means_the_one_that_took_its_place(self) -> None:
        safari = {
            "id": "agent-2",
            "t_up": 2000.0,
            "continues_sessions": ["fc-check", "s0"],
        }
        for named in ("agent-2", "fc-check", "s0"):
            self.assertIsNone(
                F.down_mismatch(argparse.Namespace(session=named), safari), named
            )
        miss = F.down_mismatch(argparse.Namespace(session="other"), safari)
        self.assertIsNotNone(miss)
        self.assertIn("it runs session agent-2", miss)
        self.assertIsNotNone(
            F.down_mismatch(
                argparse.Namespace(session="fc-check"),
                {"id": "agent-2", "t_up": 2000.0},
            )
        )
        self.assertIsNotNone(
            F.down_mismatch(
                argparse.Namespace(session="fc"),
                {"id": "agent-2", "continues_sessions": "fc-check"},
            ),
            "a value that is not a list names nothing (no substring match)",
        )


if __name__ == "__main__":
    unittest.main()
