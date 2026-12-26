"""A relaunch whose app ends at its start. The runner then starts the device's services and the app once more. `relaunch` answered ok
and said nothing of the first start, and the next `look` waited 10 s for nothing: the reads of the first app had moved the command
number on, and the second app counts from 1 (MEASURED 12-23: 4 of 4 relaunches whose app was ended 2.2 to 4 s after its start). An
app replaced alone that ended was "the relaunched app exited", without a cause.
Run: python3 -m unittest canon/stack/tools/tests/test_relaunch_app_ends.py"""

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]
from _scratch import scratch_dir  # noqa: E402

os.environ.setdefault("FROSTLINE_HOME", str(HERE.parents[1]))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-relaunch-ends-"))
sys.argv = ["frostline"]
import frostline_core as F  # noqa: E402
import frostline_runs as FRU  # noqa: E402
from test_relaunch_interrupted import RelaunchCase  # noqa: E402

TRAPPED = "linux-display real-child pid=%d waited=%d status=85 mono_us=1\n"


class RelaunchAppEnds(RelaunchCase):
    def first_app_ends(self, child: subprocess.Popen[str]) -> None:
        """the first app of the new generation is up and was read twice, then it is gone"""
        self.take(child)
        (self.d / "gen").write_text("2")
        (self.d / "app-pid").write_text("5555")
        self.watched(child, 1)
        (self.d / "counter-text").write_text("3")
        self.ends(5555)

    def watched(self, child: subprocess.Popen[str], apps: int) -> None:
        seen = self.d / "watches"
        self.wait_for(
            child,
            lambda: seen.exists() and seen.stat().st_size == apps,
            f"app {apps} was not waited for",
        )

    def ends(self, pid: int) -> None:
        with (self.d / "app" / "stderr.log").open("a") as log:
            log.write(TRAPPED % (pid, pid))
        (self.d / "app-pid").write_text("0")

    def starts_again(self, child: subprocess.Popen[str]) -> None:
        (self.d / "gen").write_text("3")
        (self.d / "app-pid").write_text("6666")
        self.watched(child, 2)
        # looked at once the second app is waited for: a relaunch that saw the first one gone before `gen` was 3 clears it only then
        self.assertFalse(
            (self.d / "counter-text").exists(),
            "the second app's commands do not count from 1",
        )

    def test_the_second_start_is_said_with_how_the_first_one_ended(self) -> None:
        child = self.start()
        self.first_app_ends(child)
        self.starts_again(child)
        (self.d / "home").write_text("")
        out, err = child.communicate(timeout=30)
        self.assertEqual(child.returncode, 0, (out, err))
        rec = self.record()
        self.assertEqual((rec["state"], rec["generation"]), ("ready", 3))
        row = rec["relaunches"][-1]
        self.assertEqual((row["pid"], row["generation"]), (6666, 3))
        self.assertIn(
            "the app (pid 5555) exited at its start (SIGTRAP)", row["app_ended"]
        )
        self.assertIn("started it again", row["app_ended"])

    def test_without_a_receipt_the_second_start_is_waited_for_at_once(self) -> None:
        child = self.start()
        self.take(child)
        (self.d / "gen").write_text("2")
        (self.d / "app-pid").write_text("5555")
        self.watched(child, 1)
        (self.d / "gen").write_text("3")
        (self.d / "app-pid").write_text("6666")  # no line says how 5555 ended
        self.watched(child, 2)  # within 30 s: it did not sit out the receipt's 60
        (self.d / "home").write_text("")
        out, err = child.communicate(timeout=30)
        self.assertEqual(child.returncode, 0, (out, err))
        row = self.record()["relaunches"][-1]
        self.assertEqual(row["pid"], 6666)
        self.assertIn("the app (pid 5555) exited at its start;", row["app_ended"])

    def test_a_start_that_stays_up_says_nothing_of_the_kind(self) -> None:
        child = self.start()
        self.take(child)
        (self.d / "gen").write_text("2")
        (self.d / "app-pid").write_text("5555")
        (self.d / "home").write_text("")
        out, err = child.communicate(timeout=30)
        self.assertEqual(child.returncode, 0, (out, err))
        self.assertNotIn("app_ended", self.record()["relaunches"][-1])

    def test_an_app_that_ends_twice_fails_the_relaunch_with_its_cause(self) -> None:
        child = self.start()
        self.first_app_ends(child)
        self.starts_again(child)
        self.ends(6666)
        out, err = child.communicate(timeout=30)
        self.assertEqual(child.returncode, 3, (out, err))
        reply = json.loads(out.splitlines()[-1])
        self.assertEqual(reply["error"], "gone")
        self.assertEqual(
            reply["message"],
            "the app (pid 6666) exited at its start (SIGTRAP), and so did the start before it",
        )
        self.assertTrue(reply["next"].startswith("frostline autopsy"), reply)
        self.assertIsNone(reply["app_ended"], "it speaks of a second start that runs")

    def found_out_now(self, pid: int) -> list[dict[str, Any]]:
        """what the supervisor writes into the session's record when it finds out now that app PID has ended"""
        written: list[dict[str, Any]] = []
        with (
            mock.patch.object(F, "read_session_raw", side_effect=self.record),
            mock.patch.object(F, "app_exit_scrubber", return_value=None),
            mock.patch.object(FRU, "app_exit", side_effect=lambda s, n, *a: {"pid": n}),
        ):
            got = F._record_dead_app(
                self.record(), lambda **kw: written.append(kw), known_pid=pid
            )
        self.assertEqual(got, pid)
        return written

    def test_the_end_of_the_app_it_replaced_is_not_written_after_ready(self) -> None:
        """MEASURED 12-23, 1 of 8 relaunches: the supervisor asks how the old app ended while the relaunch runs, and is told no. Once it
        asked in the moment after ready: the next app's session then said that an app had exited, and the tap that was reading the
        screen ended with stale-session"""
        child = self.start()
        self.first_app_ends(child)
        self.assertEqual(self.found_out_now(4242), [], "while it relaunches")
        self.starts_again(child)
        (self.d / "home").write_text("")
        out, err = child.communicate(timeout=30)
        self.assertEqual(child.returncode, 0, (out, err))
        self.assertEqual(self.found_out_now(4242), [], "after it said ready")
        for ended_itself in (5555, 6666):  # its first start, and the app that runs now
            [row] = self.found_out_now(ended_itself)
            self.assertEqual(row["app_exit"]["pid"], ended_itself)


if __name__ == "__main__":
    unittest.main()
