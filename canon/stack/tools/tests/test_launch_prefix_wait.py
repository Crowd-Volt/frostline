"""A late prefix remains visible until the launch group is cleaned up."""

import os
import signal
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-launch-prefix-"))
import frostline_core as core  # noqa: E402
import frostline_shutdown as shutdown  # noqa: E402


class LatePrefix(unittest.TestCase):
    def test_launcher_stays_alive_until_down_then_the_group_is_stopped(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            stop = Path(directory) / "stop"
            proc = mock.Mock(pid=42)
            proc.poll.return_value = None
            escalate = mock.Mock()
            with mock.patch.object(shutdown.os, "killpg") as kill:

                def wait(timeout: float) -> None:
                    if timeout == 0.25:
                        kill.assert_not_called()
                        stop.touch()
                        raise shutdown.subprocess.TimeoutExpired("fixture", timeout)

                proc.wait.side_effect = wait
                self.assertTrue(shutdown.wait_for_launch_stop(proc, stop, escalate))
            self.assertEqual(
                kill.call_args_list,
                [
                    mock.call(42, signal.SIGTERM),
                    mock.call(42, signal.SIGKILL),
                ],
            )
            escalate.assert_not_called()

    def test_denied_group_signal_and_final_wait_timeout_escalate(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            stop = Path(directory) / "stop"
            stop.touch()
            proc = mock.Mock(pid=42)
            proc.poll.return_value = None
            proc.wait.side_effect = shutdown.subprocess.TimeoutExpired("fixture", 5)
            escalate = mock.Mock()
            with mock.patch.object(
                shutdown.os, "killpg", side_effect=[PermissionError, None]
            ):
                self.assertTrue(shutdown.wait_for_launch_stop(proc, stop, escalate))
            self.assertEqual(
                escalate.call_args_list, [mock.call("TERM"), mock.call("KILL")]
            )

    def test_naturally_exited_launcher_cleans_remaining_group_members(self) -> None:
        proc = mock.Mock(pid=42)
        proc.poll.return_value = 0
        with mock.patch.object(shutdown.os, "killpg") as kill:
            self.assertFalse(
                shutdown.wait_for_launch_stop(proc, Path("stop"), mock.Mock())
            )
        kill.assert_called_once_with(42, signal.SIGKILL)

    def test_pending_launch_is_live_and_natural_exit_reaps_leftovers(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            (run / "run-sh.log").write_text("prefix=/device/prefix\n")
            session: dict[str, object] = {"id": "trial", "state": "booting"}
            proc = mock.Mock(pid=42)
            proc.poll.side_effect = [None, 0]

            def update(**values: object) -> None:
                session.update(values)

            def wait(*args: object) -> bool:
                pairs = core.live_sessions()
                self.assertEqual(pairs[0][1]["state"], "launch-pending")
                self.assertEqual(
                    pairs[0][1]["failure_next"], "frostline report --run trial --out ."
                )
                self.assertNotIn("failure_or", pairs[0][1])  # nothing ends the device
                self.assertIn(
                    "take the device down if you started it",
                    pairs[0][1]["failure_hint"],
                )
                self.assertEqual(
                    core.up_poll_verdict(pairs[0][1], "trial", True), "stop"
                )
                return False

            with (
                mock.patch.object(
                    core,
                    "stored_sessions",
                    side_effect=lambda *_: {"@solo": dict(session)},
                ),
                mock.patch.object(core, "supervisor_alive", return_value=True),
                mock.patch.object(shutdown, "wait_for_launch_stop", side_effect=wait),
                mock.patch.object(
                    core, "reap_leftovers", return_value=([], [])
                ) as reap,
            ):
                self.assertEqual(
                    core._finish_unready_launch(
                        session, "trial", run, proc, run / "stop", 0, update
                    ),
                    8,
                )
            reap.assert_called_once_with(session)
            self.assertEqual(session["state"], "failed")
            self.assertEqual(session["prefix"], "/device/prefix")

    def test_early_down_is_reported_as_a_stop(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            (run / "run-sh.log").touch()
            stop = run / "stop"
            stop.touch()
            session: dict[str, object] = {"id": "trial", "state": "booting"}
            proc = mock.Mock(pid=42)
            proc.poll.return_value = None
            with (
                mock.patch.object(shutdown, "wait_for_launch_stop", return_value=True),
                mock.patch.object(core, "reap_leftovers", return_value=([], [])),
            ):
                self.assertEqual(
                    core._finish_unready_launch(
                        session, "trial", run, proc, stop, 0, session.update
                    ),
                    0,
                )
            self.assertEqual(
                (session["state"], session["failure_kind"]),
                ("ended", "stopped-by-down"),
            )
            self.assertFalse(stop.exists())

    def test_term_escalation_failure_still_reaches_kill_and_reap(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            stop = run / "stop"
            stop.touch()
            proc = mock.Mock(pid=42)
            proc.poll.return_value = None
            session: dict[str, object] = {"id": "trial"}
            with (
                mock.patch.object(shutdown.os, "killpg", side_effect=PermissionError),
                mock.patch.object(
                    core,
                    "reap_leftovers",
                    side_effect=[
                        core.Fail("cleanup-failed", "TERM survivors"),
                        ([], []),
                        ([], []),
                    ],
                ) as reap,
            ):
                self.assertEqual(
                    core._finish_unready_launch(
                        session, "trial", run, proc, stop, 0, session.update
                    ),
                    0,
                )
            self.assertEqual(reap.call_count, 3)  # each escalation, then the end
            self.assertEqual(session["state"], "ended")
            self.assertEqual(
                session["launcher_cleanup_errors"], ["TERM: TERM survivors"]
            )
            self.assertFalse(stop.exists())

    def test_kill_escalation_failure_still_reaps_and_records_failed_cleanup(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            run = Path(directory)
            stop = run / "stop"
            stop.touch()
            proc = mock.Mock(pid=42)
            proc.poll.return_value = None
            session: dict[str, object] = {"id": "trial"}
            with (
                mock.patch.object(
                    shutdown.os, "killpg", side_effect=[None, PermissionError]
                ),
                mock.patch.object(
                    core,
                    "reap_leftovers",
                    side_effect=[
                        core.Fail("cleanup-failed", "KILL survivors"),
                        core.Fail("cleanup-failed", "still live"),
                    ],
                ) as reap,
            ):
                self.assertEqual(
                    core._finish_unready_launch(
                        session, "trial", run, proc, stop, 0, session.update
                    ),
                    8,
                )
            self.assertEqual(reap.call_count, 2)
            self.assertEqual(
                (session["state"], session["failure_kind"]),
                ("failed", "failed-cleanup"),
            )
            self.assertEqual(
                session["launcher_cleanup_errors"],
                ["KILL: KILL survivors", "teardown: still live"],
            )
            self.assertFalse(stop.exists())
