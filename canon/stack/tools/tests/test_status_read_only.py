"""Status reports host state without repairing it."""

import fcntl
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import frostline_forward  # noqa: E402
import frostline_runs  # noqa: E402
from _scratch import scratch_dir  # noqa: E402
from frostline_commands import status  # noqa: E402
from test_flow_maestro import F  # noqa: E402


class StatusReadOnly(unittest.TestCase):
    def test_status_reports_forwardings_without_repair(self) -> None:
        run = Path(scratch_dir())
        forward_dir = run / "forwards"
        forward_dir.mkdir()
        forward = forward_dir / "dead.json"
        forward.write_text(
            json.dumps(
                {"id": "dead", "reach": "127.0.0.1", "pid": -1, "pid_start": "old"}
            )
        )

        host = mock.Mock()
        host.DEVICE = "fixture"
        host.SESSION = run / "session.json"
        host.RECIPE = run / "missing"
        host.STATE = run
        host._forward_dir.return_value = forward_dir
        host._forward_rows.side_effect = lambda directory, rows: rows
        host._background_state.return_value = {}
        host._shared_cache_state.return_value = {}
        host.require_read.return_value = {
            "id": "fixture",
            "run": str(run),
            "prefix": "/guest/prefix",
            "state": "ready",
        }
        host.session_device_type.return_value = {"points": [100, 100], "scale": 1}
        host.native_raw_orphans.return_value = {"count": 0}
        with (
            mock.patch.object(frostline_forward, "_pid_start", return_value=None),
            mock.patch.object(frostline_forward, "repair_names") as repair,
            mock.patch.object(frostline_runs, "app_gone", return_value=None),
            mock.patch.object(frostline_runs, "run_limits", return_value=[]) as limits,
        ):
            result = status.run(status.StatusArgs(), host)
        self.assertTrue(forward.exists())
        self.assertEqual(result["forwards"], [])
        ended = result.get("forwards_ended")
        self.assertIsInstance(ended, list)
        assert isinstance(ended, list)
        self.assertEqual(ended[0]["id"], "dead")
        repair.assert_not_called()
        # Limits keep main's status-owned cache: the parked supervisor has no tick that could own it (REVIEW-1568-r2 F3).
        self.assertEqual(
            limits.call_args.kwargs, {"cache": str(run / "limit-hits.json")}
        )
        self.assertNotIn("forwards_note", result)

    def test_status_does_not_create_a_transcript_or_background_lock(self) -> None:
        run = Path(scratch_dir())
        session = run / "session.json"
        session.write_text(json.dumps({"run": str(run)}))
        lock = run / "bgcache.lock"
        with (
            mock.patch.object(F, "SESSION", session),
            mock.patch.object(F, "BG_LOCK", lock),
        ):
            F.transcript({"cmd": "status", "ok": True})
            self.assertFalse(F._bg_busy())
        self.assertFalse((run / "agent-calls.jsonl").exists())
        self.assertFalse(lock.exists())

    def test_supervisor_startup_sweeps_dead_forward_without_named_socket(self) -> None:
        run = Path(scratch_dir())
        forward_dir = run / "forwards"
        forward_dir.mkdir()
        dead = forward_dir / "dead.json"
        dead.write_text(
            json.dumps(
                {"id": "dead", "reach": "api.test", "pid": -1, "pid_start": "old"}
            )
        )
        session = {"id": "fixture", "prefix": str(run / "prefix")}
        self.assertEqual(frostline_forward.failure_indicators(forward_dir), [])
        self.assertTrue(dead.exists())

        class StartupReached(Exception):
            pass

        with (
            mock.patch.object(F, "_forward_dir", return_value=forward_dir),
            mock.patch.object(F, "own_app_run", side_effect=StartupReached),
            self.assertRaises(StartupReached),
        ):
            F.supervise_tail(session, None, run / "stop", mock.Mock(), run, None)
        self.assertFalse(dead.exists())

    def test_supervisor_end_sweeps_dead_forward(self) -> None:
        run = Path(scratch_dir())
        dead = run / "dead.json"
        dead.write_text(json.dumps({"id": "dead", "reach": "api.test", "pid": -1}))
        with (
            mock.patch.object(F, "_forward_dir", return_value=run),
            mock.patch.object(F, "reap_leftovers", return_value=([], [])),
            mock.patch.object(F, "_frame_logs_finish", return_value={}),
        ):
            self.assertEqual(
                F._supervise_end({}, mock.Mock(), run / "stop", mock.Mock()), 0
            )
        self.assertFalse(dead.exists())

    def test_held_background_lock_is_busy(self) -> None:
        lock = Path(scratch_dir()) / "bgcache.lock"
        with mock.patch.object(F, "BG_LOCK", lock), lock.open("wb") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertTrue(F._bg_busy())
            fcntl.flock(held, fcntl.LOCK_UN)
            self.assertFalse(F._bg_busy())
