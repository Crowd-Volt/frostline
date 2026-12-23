"""what the runtime still does around a stop (L5): `_cache-kick --after-down`, the detached job the core starts after a clean stop's
answer, and the stop log a reap or an up's take-over writes."""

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


class GuardLimitTests(unittest.TestCase):
    """lab 5 r17: a step's own flag named --deadline made the guard's wall limit 0.05 s for every phase"""

    def test_the_guard_leaves_the_steps_own_timeout_alone(self) -> None:
        import argparse as ap

        import frostline_guard as guard

        self.assertIsNone(
            guard.limit_s(ap.Namespace(cmd="_runtime", timeout=240.0, finish_by=0.0))
        )


class AfterDownTests(unittest.TestCase):
    """go-port-lifecycle round 8 and L5: what follows a clean stop's answer runs in the detached job, never on the stop's path: the
    order kick, then the retention pass the session's end used to run before its supervisor exited (which `down` waits for),
    whatever the order kick did, once"""

    def setUp(self) -> None:
        import frostline_core as core

        # it reads the ended phone's record: this machine's own, if it has one (test_own_apps_after_down has the cases)
        p = mock.patch.object(core, "_own_apps_after_down", return_value=None)
        p.start()
        self.addCleanup(p.stop)

    def _run(self, kick: object) -> tuple[dict, mock.Mock, mock.Mock]:
        import frostline_core as core

        order = (
            mock.Mock(side_effect=kick)
            if isinstance(kick, BaseException)
            else mock.Mock(return_value=kick)
        )
        retention = mock.Mock(return_value={"ran": False, "skipped": "ran 12 s ago"})
        with (
            mock.patch.object(core, "_cache_reorder_kick", order),
            mock.patch.object(core, "auto_gc", retention),
        ):
            out = core.cmd_cache_kick(
                argparse.Namespace(
                    app=None,
                    after_down=True,
                    retention=False,
                    build=False,
                    order_due=False,
                )
            )
        return out, order, retention

    def test_the_job_runs_the_retention_pass_after_the_order_kick(self) -> None:
        import frostline_core as core

        calls: list[str] = []
        with (
            mock.patch.object(
                core,
                "_cache_reorder_kick",
                side_effect=lambda: calls.append("order") or {"state": "building"},
            ),
            mock.patch.object(
                core,
                "auto_gc",
                side_effect=lambda: calls.append("retention") or {"ran": True},
            ),
        ):
            out = core.cmd_cache_kick(
                argparse.Namespace(
                    app=None,
                    after_down=True,
                    retention=False,
                    build=False,
                    order_due=False,
                )
            )
        self.assertEqual(calls, ["order", "retention"])
        self.assertEqual(
            out,
            {
                "ok": True,
                "after_down": True,
                "order_records": {"state": "building"},
                "retention": {"ran": True},
            },
        )

    def test_nothing_to_kick_still_runs_the_pass(self) -> None:
        out, _, retention = self._run(None)
        self.assertEqual(
            out,
            {
                "ok": True,
                "after_down": True,
                "retention": {"ran": False, "skipped": "ran 12 s ago"},
            },
        )
        retention.assert_called_once_with()

    def test_a_failed_order_kick_still_runs_the_pass(self) -> None:
        out, _, retention = self._run(OSError("bgcache.json unreadable"))
        self.assertIn("bgcache.json unreadable", json.dumps(out))
        retention.assert_called_once_with()

    def test_it_takes_one_of_app_or_after_down(self) -> None:
        import frostline_core as core

        for app, after in ((None, False), ("/apps/Demo.app", True)):
            with (
                self.subTest(app=app, after=after),
                self.assertRaises(core.Fail) as raised,
            ):
                core.cmd_cache_kick(
                    argparse.Namespace(
                        app=app,
                        after_down=after,
                        retention=False,
                        build=False,
                        order_due=False,
                    )
                )
            self.assertEqual(raised.exception.kind, "usage")

    def test_every_caller_kicks_an_app_through_one_function(self) -> None:
        """REV-2270 must-fix: `_warm-wait` built `argparse.Namespace(app=...)` for cmd_cache_kick and crashed on the new mode check"""
        import frostline_core as core

        source = (TOOLS / "frostline_core.py").read_text()
        self.assertNotIn("cmd_cache_kick(argparse.Namespace(", source)
        self.assertIn("_cache_kick_app(str(app))", source)
        spawn = mock.Mock(return_value={"state": "building"})
        with (
            mock.patch.object(core, "INSTALLED", True),
            mock.patch.object(core, "_cache_spawn", spawn),
            mock.patch.object(core, "_bg_record", return_value={"variant": "v1"}),
            mock.patch.dict(os.environ, {"FROSTLINE_DYLD_CACHE": "on"}),
        ):
            self.assertEqual(
                core._cache_kick_app("/apps/Demo.app"),
                {"ok": True, "shared_cache": {"state": "building"}},
            )
            self.assertEqual(
                core.cmd_cache_kick(
                    argparse.Namespace(
                        app="/apps/Demo.app",
                        after_down=False,
                        retention=False,
                        build=False,
                        order_due=False,
                    )
                )["shared_cache"],
                {"state": "building"},
            )
        # the ordinary phone's, whatever the last build was made for
        self.assertEqual(spawn.call_args.args[:2], ("/apps/Demo.app", ""))

    def test_retention_alone_runs_the_pass(self) -> None:
        """go-port-lifecycle round 10: the pass the core starts after a launch (ports.JobRetention) runs alone, no order kick"""
        import frostline_core as core

        kick, retention = mock.Mock(), mock.Mock(return_value={"ran": True})
        with (
            mock.patch.object(core, "_cache_reorder_kick", kick),
            mock.patch.object(core, "auto_gc", retention),
        ):
            out = core.cmd_cache_kick(
                argparse.Namespace(
                    app=None,
                    after_down=False,
                    retention=True,
                    build=False,
                    order_due=False,
                )
            )
        self.assertEqual(out, {"ok": True, "retention": {"ran": True}})
        kick.assert_not_called()
        for a in (("/apps/Demo.app", False, True), (None, True, True)):
            with self.subTest(a=a), self.assertRaises(core.Fail):
                core.cmd_cache_kick(
                    argparse.Namespace(
                        app=a[0],
                        after_down=a[1],
                        retention=a[2],
                        build=False,
                        order_due=False,
                    )
                )
        self.assertTrue(
            core.parser().parse_args(["_cache-kick", "--retention"]).retention
        )

    def test_the_parser_takes_the_job_words(self) -> None:
        import frostline_core as core

        a = core.parser().parse_args(["_cache-kick", "--after-down"])
        self.assertEqual((a.cmd, a.after_down, a.app), ("_cache-kick", True, None))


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
