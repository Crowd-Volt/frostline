"""the host effects of `down`, one phase per request, asked by the Go verb through `_runtime down` (lifecycle.down_step)."""

import argparse
import json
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
    }
    return argparse.Namespace(**{**base, **kw})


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


class KickTests(unittest.TestCase):
    """go-port-lifecycle round 8: the retention pass the session's end ran before its supervisor exited (which `down` waits for)
    runs in the kick, after the answer: whatever the order kick did, and once"""

    def _host(self, kick: object) -> mock.Mock:
        host = mock.Mock()
        if isinstance(kick, BaseException):
            host._cache_reorder_kick.side_effect = kick
        else:
            host._cache_reorder_kick.return_value = kick
        host.auto_gc.return_value = {"ran": False, "skipped": "ran 12 s ago"}
        return host

    def test_the_kick_runs_the_retention_pass_after_the_order_kick(self) -> None:
        order: list[str] = []
        host = self._host({"state": "building"})
        host._cache_reorder_kick.side_effect = lambda: (
            order.append("order") or {"state": "building"}
        )
        host.auto_gc.side_effect = lambda: order.append("retention") or {"ran": True}
        out = lifecycle.down_step(_args("kick"), host)
        self.assertEqual(order, ["order", "retention"])
        self.assertEqual(
            out, {"order_records": {"state": "building"}, "retention": {"ran": True}}
        )
        host.auto_gc.assert_called_once_with()

    def test_nothing_to_kick_still_runs_the_pass(self) -> None:
        host = self._host(None)
        out = lifecycle.down_step(_args("kick"), host)
        self.assertEqual(out, {"retention": {"ran": False, "skipped": "ran 12 s ago"}})

    def test_a_failed_order_kick_still_runs_the_pass(self) -> None:
        host = self._host(OSError("bgcache.json unreadable"))
        out = lifecycle.down_step(_args("kick"), host)
        self.assertIn("bgcache.json unreadable", json.dumps(out))
        host.auto_gc.assert_called_once_with()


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
