import argparse
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_human as H


class StatusBarTime(unittest.TestCase):
    def test_uses_24_hour_minutes_without_demo_status(self) -> None:
        for value in ("0:00", "00:00", "9:41", "09:41", "23:59"):
            self.assertEqual(H.status_bar_time(value), value)
        for value in ("24:00", "9:4", "09:60", "09:41:00", "9:41\n"):
            with (
                self.subTest(value=value),
                self.assertRaises(argparse.ArgumentTypeError),
            ):
                H.status_bar_time(value)
        self.assertEqual(
            H.status_bar_variant("glasssnapshot", "09:41"), "glasssnapshot+sbtime.09.41"
        )
        self.assertEqual(
            H.status_bar_variant("glasssnapshot", "9:41"), "glasssnapshot+sbtime.9.41"
        )

    def test_the_941_bar_with_a_fixed_time_has_a_stated_precedence(self) -> None:
        """re-read of #994 (minor): --status-bar-941 with --status-bar-time silently used the latter. It is the stated rule now:
        the 9:41 bar (full bars, battery) with the given time, said in the help and applied in launch.py in that order."""
        root = Path(__file__).resolve().parents[4]
        # the rule is stated on --status-bar-941 itself (the catalog), not on --status-bar-time, which test flow also has
        tool = (root / "canon/stack/tools/verbs.json").read_text()
        launch = (root / "canon/stack/runner/launch.py").read_text()
        self.assertIn(
            "full battery (--status-bar-time sets another time and wins over it)", tool
        )
        block = launch[launch.index("    fixed_time = '9:41' if sb941 else None") :]
        self.assertLess(
            block.index("fixed_time = '9:41' if sb941 else None"),
            block.index("fixed_time = ':'.join(parsed_time.groups())"),
        )

    def test_scoreboard_flow_shares_the_launch_variant(self) -> None:
        with (
            tempfile.TemporaryDirectory() as root,
            patch.dict(os.environ, FROSTLINE_SCOREBOARD=root),
        ):
            (Path(root) / "run.py").touch()
            (Path(root) / "flows").mkdir()
            call = [
                "test",
                "flow",
                "--status-bar-time",
                "09:41",
                "screen.json",
                "--variant=glasssnapshot",
            ]
            forwarded = H.scoreboard_flow(call, "frostline")["argv"]
            self.assertEqual(
                forwarded[-2:], ["--variant", "glasssnapshot+sbtime.09.41"]
            )
            self.assertEqual(
                H.scoreboard_flow(call + ["--live"], "frostline")["error"], "usage"
            )
            self.assertEqual(
                H.scoreboard_flow(
                    ["test", "flow", "screen.json", "--status-bar-time=24:00"],
                    "frostline",
                )["error"],
                "usage",
            )
