"""Founder rule (no silent setup): every stage shows that it is alive and when it should end, on a terminal and in a pipe.

MEASURED 12-14, fresh 4-vCPU VM in a pseudo-terminal: the installer runs the account's setup through a pipe, so its
stages fell back to plain lines; "First launch (Settings)" then printed nothing for 98.6 s."""

import io
import os
import sys
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_ui as U


class Clock:
    t = 100.0

    def monotonic(self) -> float:
        return self.t


def plain_ui() -> tuple[U.UI, io.StringIO]:
    err = io.StringIO()
    with patch.dict(os.environ, {"FROSTLINE_OUTPUT": "plain"}):
        return U.UI(json_out=False, out=io.StringIO(), err=err), err


class HeartbeatTest(unittest.TestCase):
    def test_plain_stage_with_nothing_to_report_still_prints(self) -> None:
        ui, err = plain_ui()
        with patch.object(U.Stage, "HEARTBEAT_S", 0.2):
            with ui.stage("First launch (Settings)"):
                time.sleep(0.75)
        beats = [
            line for line in err.getvalue().splitlines() if "still working" in line
        ]
        self.assertGreaterEqual(len(beats), 2, err.getvalue())
        self.assertTrue(
            all(
                line.startswith("frostline: First launch (Settings)  still working, ")
                for line in beats
            )
        )

    def test_plain_heartbeat_carries_the_progress_when_there_is_some(self) -> None:
        ui, err = plain_ui()
        with patch.object(U.Stage, "HEARTBEAT_S", 0.2):
            with ui.stage("Prepare launch inputs", 10, "trees") as st:
                st.progress(4)
                time.sleep(0.5)
        self.assertIn("frostline: Prepare launch inputs  4 / 10 trees", err.getvalue())
        self.assertNotIn("still working", err.getvalue())

    def test_no_heartbeat_after_the_stage_ends(self) -> None:
        ui, err = plain_ui()
        with patch.object(U.Stage, "HEARTBEAT_S", 0.2):
            with ui.stage("Seal"):
                pass
            n = len(err.getvalue())
            time.sleep(0.5)
        self.assertEqual(len(err.getvalue()), n)

    def test_expect_gives_time_left_then_longer_than_usual(self) -> None:
        ui, _ = plain_ui()
        c = Clock()
        with patch.object(U.time, "monotonic", c.monotonic):
            st = U.Stage(ui, "First launch (Settings)", expect=110)
            c.t += 40
            self.assertEqual(st._status(), "40 s  about 1m 10s left")
            c.t += 80
            self.assertEqual(st._status(), "2m 00s  longer than usual")


if __name__ == "__main__":
    unittest.main()
