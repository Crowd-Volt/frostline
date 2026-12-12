"""the host effects of `down`, one phase per request, asked by the Go verb through `_runtime down` (lifecycle.down_step)."""

import argparse
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
from frostline_commands import lifecycle  # noqa: E402


def _args(phase: str, **kw: object) -> argparse.Namespace:
    base: dict[str, object] = {
        "phase": phase,
        "sid": "s1",
        "session": None,
        "started_before": None,
        "unclaimed": False,
        "timeout": 240.0,
        "no_refill": False,
        "wait": False,
        "why": "test",
        "message": None,
        "execs": None,
        "audio": None,
        "alive_at_down": False,
        "pool_epoch": None,
        "started": 100.0,
        "finish_by": 0.0,
        "prefixes": "[]",
        "meant": "[]",
    }
    return argparse.Namespace(**{**base, **kw})


class _Fail(Exception):
    pass


def _host(state: Path, session: dict | None) -> mock.MagicMock:
    host = mock.MagicMock()
    host.STATE, host.DEVICE, host.BG_DEVICE = state, "d1", "bgcache"
    host.RUNS = state / "runs"
    host.MULTI, host.GATED, host.CALLER = (
        True,
        False,
        "alice",
    )  # a member of a shared box
    host.read_session.return_value = session
    host.time.time.return_value = 110.0
    return host


class DownStepTests(unittest.TestCase):
    def test_all_begin_withdraws_the_pending_refills(self) -> None:
        host = _host(Path("/nonexistent"), None)
        host._pool_withdraw_all.return_value = ["d1"]
        out = lifecycle.down_step(_args("all-begin"), host)
        self.assertEqual(out, {"withdrawn": ["d1"]})
        host._pool_withdraw_all.assert_called_once_with()

    def test_all_end_reports_what_is_left_of_the_devices_the_verb_meant(self) -> None:
        sessions = mock.MagicMock()
        sessions.live.return_value = [
            {"device": "d1", "session": "s1"},
            {"device": "d2", "session": "s9"},
        ]
        sessions.scan.return_value = [
            {"pid": 7, "comm": "mldr", "prefix": "/p1", "age_s": 3.0},
            {"pid": 8, "comm": "x", "prefix": "/other"},
        ]
        sessions.ps.return_value = {"leftover": [{"prefix": "/other"}]}
        host = _host(Path("/nonexistent"), None)
        host._release_stale_stable_roots.return_value = ["v1"]
        args = _args(
            "all-end",
            prefixes='["/p1"]',
            meant='[["d1", "s1"], ["", "so"]]',
        )
        host.MULTI, host.CALLER = (
            False,
            None,
        )  # the service: it is told what every account left over
        with mock.patch.dict(sys.modules, {"frostline_sessions": sessions}):
            out = lifecycle.down_step(args, host)
        self.assertEqual(
            out,
            {
                "settled": False,
                "waited": 0.0,
                "left": [{"pid": 7, "comm": "mldr", "prefix": "/p1", "age_s": 3.0}],
                "live": ["d1"],
                "others": [{"prefix": "/other"}],
                "freed": ["v1"],
            },
        )


class GuardLimitTests(unittest.TestCase):
    """lab 5 r17: the step's own flag named --deadline made the guard's wall limit 0.05 s for every phase"""

    def test_no_phase_flag_is_the_guards_deadline(self) -> None:
        fields = lifecycle._STOP_FIELDS.split()
        self.assertIn("timeout", fields)
        self.assertNotIn("deadline", fields)

    def test_the_guard_leaves_the_steps_own_timeout_alone(self) -> None:
        import argparse as ap

        import frostline_guard as guard

        self.assertIsNone(
            guard.limit_s(ap.Namespace(cmd="_runtime", timeout=240.0, finish_by=0.0))
        )


class NoteStopTests(unittest.TestCase):
    """REVIEW-1286 F7, kept from the deleted Python verb's tests: note_stop is still the runtime's (a reap, an up's take-over)"""

    def test_the_stop_log_is_private_never_followed_and_capped(self) -> None:
        import frostline_core as core

        with tempfile.TemporaryDirectory() as tmp:
            run = Path(tmp)
            old = os.umask(0o002)
            try:
                core.note_stop({"run": str(run)}, {"action": "refused"})
            finally:
                os.umask(old)
            log = run / core.STOP_REQUESTS
            self.assertEqual(log.stat().st_mode & 0o777, 0o600)
            target = run / "elsewhere"
            log.unlink()
            log.symlink_to(target)
            core.note_stop({"run": str(run)}, {"action": "refused"})
            self.assertFalse(target.exists(), "note_stop wrote through a symlink")
            log.unlink()
            for _ in range(5000):
                core.note_stop(
                    {"run": str(run)}, {"action": "refused", "message": "x" * 200}
                )
            self.assertLessEqual(log.stat().st_size, core.STOP_REQUESTS_MAX_BYTES)


if __name__ == "__main__":
    unittest.main()
