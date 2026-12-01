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
import session_store_fake as SSF  # noqa: E402
from frostline_commands import lifecycle  # noqa: E402

SSF.install()  # the run's copy of its session record is the core's: a fake of its _session verb answers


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


def _projection(state: Path, sid: str, fields: dict) -> dict:
    """the copy of session SID's record the core keeps in its store under the session's run, as the core keeps it"""
    run = state / "runs" / sid
    run.mkdir(parents=True, mode=0o755, exist_ok=True)
    os.chmod(run, 0o755)
    doc = {"id": sid, "device": "d1", "run": str(run), **fields}
    SSF.put_run(run, doc)
    return doc


def _host(state: Path, session: dict | None) -> mock.MagicMock:
    host = mock.MagicMock()
    host.STATE, host.DEVICE, host.BG_DEVICE = state, "d1", "bgcache"
    host.RUNS = state / "runs"
    host.MULTI, host.GATED, host.CALLER = (
        True,
        False,
        "alice",
    )  # a member of a shared box
    host.USERS.is_admin.return_value = False
    host.read_session.return_value = session
    host.stop_requester.return_value = {"why": "test", "verb": "down"}
    host.time.time.return_value = 110.0
    host._pool_down_cancel.return_value = (session, 7)
    return host


class DownStepTests(unittest.TestCase):
    def test_begin_cancels_the_pool_and_releases_the_background_build(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            host = _host(Path(d), {"id": "s1"})
            out = lifecycle.down_step(_args("begin"), host)
        self.assertEqual(out, {"session": {"id": "s1"}, "pool_epoch": 7})
        host._bg_release_if_due.assert_called_once()
        host._bg_thaw.assert_not_called()

    def test_begin_of_the_background_device_thaws_it_first(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            host = _host(Path(d), {"id": "s1"})
            host.DEVICE = "bgcache"
            lifecycle.down_step(_args("begin"), host)
        host._bg_thaw.assert_called_once()

    def test_begin_of_an_overlay_session_touches_no_background_build(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            host = _host(Path(d), {"id": "s1", "dev_overlay": True})
            lifecycle.down_step(_args("begin"), host)
        host._bg_thaw.assert_not_called()
        host._bg_release_if_due.assert_not_called()

    def test_ask_writes_the_stop_file_and_notes_it(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            host = _host(Path(d), {"id": "s1"})
            host.stop_execs.return_value = [{"pid": 4, "released": True}]
            host.app_pid.return_value = 9
            host._keep_audio.return_value = None
            out = lifecycle.down_step(_args("ask", session="s1"), host)
            stop = json.loads((Path(d) / "stop-s1").read_text())
        self.assertEqual(stop["addressed"], {"session": "s1"})
        self.assertEqual(out["execs_stopped"], [{"pid": 4, "released": True}])
        self.assertTrue(out["alive_at_down"])
        host.stop_execs.assert_called_once_with(sid="s1")
        self.assertEqual(host.note_stop.call_args.args[1]["action"], "stop")

    def test_ask_of_a_session_that_changed_asks_nothing(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            host = _host(Path(d), {"id": "s2"})
            out = lifecycle.down_step(_args("ask"), host)
            self.assertFalse((Path(d) / "stop-s1").exists())
        self.assertEqual(out, {"changed": True, "current": "s2"})
        host.stop_execs.assert_not_called()

    def test_refuse_notes_the_refused_stop(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            host = _host(Path(d), {"id": "s2"})
            lifecycle.down_step(_args("refuse", session="s1", message="why not"), host)
        entry = host.note_stop.call_args.args[1]
        self.assertEqual(
            (entry["action"], entry["session"], entry["message"]),
            ("refused", "s2", "why not"),
        )

    def test_reap_of_an_ended_session_answers_already(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            host = _host(Path(d), {"id": "s1", "state": "ended", "run": d})
            host.reap_dead_session.return_value = ([], [], [5])
            host.shutdown_resources.return_value = {
                "cleanup_verified": True,
                "runtime_stopped": True,
            }
            out = lifecycle.down_step(_args("reap"), host)
        self.assertTrue(out["ok"] and out["already"])
        self.assertEqual((out["reaped"], out["teardown"]), ([5], "already-stopped"))

    def test_end_holds_the_background_build(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            host = _host(Path(d), None)
            self.assertEqual(lifecycle.down_step(_args("end"), host), {})
        host._bg_hold.assert_called_once()

    def test_finish_reports_what_was_left_and_skips_the_refill_when_it_is_not_ok(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as d:
            s = {"id": "s1", "state": "ended", "run": d}
            host = _host(Path(d), s)
            host.reap_leftovers.return_value = (["1 comm"], [])
            host.shutdown_resources.return_value = {
                "cleanup_verified": True,
                "runtime_stopped": False,
            }
            host._comm.return_value = None
            with mock.patch("os.listdir", return_value=[]):
                out = lifecycle.down_step(_args("finish"), host)
        self.assertFalse(out["ok"])
        self.assertEqual((out["down_s"], out["teardown"]), (10.0, "partial"))
        self.assertNotIn("superseded_by", out)  # the device still runs this session
        host._pool_request_refill.assert_not_called()

    def test_finish_releases_the_mounts_of_a_runner_that_was_killed_before_its_exit_trap(
        self,
    ) -> None:
        # an orphaned session (its supervisor died): run.sh never ran its EXIT trap, so the prefix mounts stay; with no process left
        # the down releases them, and one that still has a process leaves them to the next try
        for left, released in (([], True), (["1 comm"], False)):
            with tempfile.TemporaryDirectory() as d:
                s = {"id": "s1", "state": "ready", "run": d}
                host = _host(Path(d), s)
                host.reap_leftovers.return_value = (left, [])
                host.shutdown_resources.return_value = {"cleanup_verified": True}
                host._comm.return_value = None
                with mock.patch("os.listdir", return_value=[]):
                    lifecycle.down_step(_args("finish"), host)
            self.assertEqual(host.release_dead_mounts.called, released, left)

    def test_finish_of_a_superseded_session_acts_on_the_record_the_core_wrote(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as d:
            old = _projection(Path(d), "s1", {"state": "ended", "prefix": None})
            host = _host(
                Path(d), {"id": "s2", "state": "launching"}
            )  # the device holds the newer session now
            host.reap_leftovers.return_value = ([], [])
            host.shutdown_resources.return_value = {"cleanup_verified": True}
            host._comm.return_value = None
            with mock.patch("os.listdir", return_value=[]):
                out = lifecycle.down_step(_args("finish"), host)
        self.assertEqual((out["session"], out["superseded_by"]), ("s1", "s2"))
        host.reap_leftovers.assert_called_once_with(old)

    def test_finish_of_a_superseded_session_whose_record_is_gone_stops_nothing(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as d:
            host = _host(Path(d), {"id": "s2", "state": "launching"})
            out = lifecycle.down_step(_args("finish"), host)
        self.assertEqual(
            (out["ok"], out["session"], out["superseded_by"], out["teardown"]),
            (True, "s1", "s2", "already-stopped"),
        )
        host.killrun.assert_not_called()
        host.reap_leftovers.assert_not_called()

    def test_finish_with_no_session_on_the_device_and_no_record_is_no_session(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as d:
            host = _host(Path(d), None)
            host.Fail = _Fail
            with self.assertRaises(_Fail) as raised:
                lifecycle.down_step(_args("finish"), host)
        self.assertEqual(raised.exception.args[0], "no-session")

    def test_all_begin_withdraws_a_members_own_refills_only(self) -> None:
        host = _host(Path("/nonexistent"), None)
        host._pool_withdraw_all.return_value = ["d1"]
        out = lifecycle.down_step(_args("all-begin"), host)
        self.assertEqual(out, {"withdrawn": ["d1"]})
        host._pool_withdraw_all.assert_called_once_with(True)

    def test_all_begin_of_an_admin_or_the_service_withdraws_every_accounts(
        self,
    ) -> None:
        for admin, caller, multi in ((True, "root1", True), (False, None, False)):
            host = _host(Path("/nonexistent"), None)
            host.MULTI, host.CALLER = multi, caller
            host.USERS.is_admin.return_value = admin
            lifecycle.down_step(_args("all-begin"), host)
            host._pool_withdraw_all.assert_called_once_with(False)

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
        self.assertIn("finish_by", fields)
        self.assertNotIn("deadline", fields)

    def test_the_guard_leaves_the_steps_own_timeout_alone(self) -> None:
        import argparse as ap

        import frostline_guard as guard

        self.assertIsNone(
            guard.limit_s(ap.Namespace(cmd="_runtime", timeout=240.0, finish_by=0.0))
        )


class NoteStopTests(unittest.TestCase):
    """REVIEW-1286 F7, kept from the deleted Python verb's tests: note_stop is still the step's"""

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
