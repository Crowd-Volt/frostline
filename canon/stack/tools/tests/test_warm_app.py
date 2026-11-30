"""`_warm-app`: what `add` leaves to the launch machinery once the Go core filed an app (lifecycle.warm_app)."""

import argparse
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
from frostline_commands import lifecycle  # noqa: E402


def _host(
    root: Path, runs: list, *, live: bool = False, needs: str | None = None
) -> mock.MagicMock:
    host = mock.MagicMock()
    host.INSTALLED, host.MULTI, host.CALLER, host.DEVICE = True, True, "alice", None
    host.entry_file = str(root / "frostline_core.py")
    host.KIT_FRONT = "/opt/frostline/bin/frostline"
    host.time.time.side_effect = iter(range(100, 200))
    host.read_session.return_value = {"state": "ready"} if live else None
    host.supervisor_alive.return_value = live
    host.live_sessions.return_value = []
    host._app_needs_services.return_value = needs
    host._ls_any_kept.return_value = False
    host._ls_kept.return_value = None
    host._bg_ls_queue.return_value = {"state": "queued"}
    host._order_over_budget.return_value = None
    host._prewarm_order.return_value = {"ok": True, "seconds": 3, "order": "recorded"}
    host.warm_shots_dir.return_value = root / "shots"
    host.own_launch_session.return_value = "sid1"
    host.down_own.side_effect = lambda me, sid, why: [
        *me,
        "down",
        "--session",
        sid,
    ]  # the CLI list it was given, then the stop

    def run(argv: list[str], **kw: str | bool | dict[str, str]) -> SimpleNamespace:
        runs.append((argv, cast("dict[str, Any]", kw)))
        if "screenshot" in argv:
            Path(argv[-1]).write_bytes(b"png")
        out = (
            json.dumps(
                {
                    "ok": True,
                    "boot": {"first_frame": 5.5},
                    "run": "/r",
                    "session": "sid1",
                }
            )
            if "_runtime" in argv
            else ""
        )
        return SimpleNamespace(stdout=out, stderr="", returncode=0)

    host.subprocess.run.side_effect = run
    return host


class WarmApp(unittest.TestCase):
    def test_no_warm_asks_only_for_the_services_prep(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            runs: list[tuple[list[str], dict[str, Any]]] = []
            host = _host(Path(d), runs, needs="learned")
            got = lifecycle.warm_app(
                argparse.Namespace(
                    app="/s/apps/alice/X.app",
                    name="alice/X",
                    bundle_id="b.x",
                    no_warm=True,
                ),
                host,
            )
        self.assertEqual(got, {"ls_prep": {"state": "queued", "why": "learned"}})
        self.assertEqual(runs, [])

    def test_warm_launches_the_registry_app_as_its_caller_then_ends_its_own_session(
        self,
    ) -> None:
        with (
            tempfile.TemporaryDirectory() as d,
            mock.patch.dict(
                os.environ,
                {"FROSTLINE_CORE_NONDUMPABLE": "1", "FROSTLINE_GATED": "alice"},
            ),
        ):
            runs: list[tuple[list[str], dict[str, Any]]] = []
            host = _host(Path(d), runs)
            got = lifecycle.warm_app(
                argparse.Namespace(
                    app="/s/apps/alice/X.app",
                    name="alice/X",
                    bundle_id="b.x",
                    no_warm=False,
                ),
                host,
            )
        warm = cast("dict[str, Any]", got["warm"])
        self.assertTrue(warm["ok"])
        self.assertEqual(warm["first_frame_s"], 5.5)
        self.assertEqual(Path(warm["screenshot"]).name, "alice-X-first.png")
        argvs = [argv for argv, _ in runs]
        self.assertEqual(
            argvs[0][3:], ["_runtime", "up"]
        )  # the runtime's own launch: `boot.run` of `up`
        request = json.loads(runs[0][1]["input"])
        self.assertEqual(request["method"], "boot.run")
        self.assertEqual(request["spec"]["words"][:2], ["--app", "/s/apps/alice/X.app"])
        self.assertIn("screenshot", argvs[1])
        self.assertEqual(argvs[2][3:], ["down", "--session", "sid1"])
        for _, kw in runs:
            self.assertNotIn(
                "FROSTLINE_CORE_NONDUMPABLE", kw["env"]
            )  # a launch of its own, not a core call
            self.assertEqual(kw["env"]["FROSTLINE_OUTPUT"], "json")
            self.assertEqual(kw["env"]["FROSTLINE_GATED"], "alice")
        self.assertEqual(runs[0][1]["env"]["FROSTLINE_READAHEAD_TRACE"], "1")

    def test_a_live_session_skips_the_warm_up_and_a_cold_services_host_warms_without_them(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as d:
            runs: list[tuple[list[str], dict[str, Any]]] = []
            host = _host(Path(d), runs, live=True)
            got = lifecycle.warm_app(
                argparse.Namespace(
                    app="/a.app", name="a", bundle_id=None, no_warm=False
                ),
                host,
            )
            self.assertEqual(
                got["warm"],
                {"skipped": "another app is running; it warms up on its first launch"},
            )
            self.assertEqual(runs, [])
            host = _host(Path(d), runs, needs="learned")
            got = lifecycle.warm_app(
                argparse.Namespace(
                    app="/a.app", name="a", bundle_id="b", no_warm=False
                ),
                host,
            )
        self.assertIn(
            "noautoservices", json.loads(runs[0][1]["input"])["spec"]["words"]
        )
        warm = cast("dict[str, Any]", got["warm"])
        self.assertIn("services", warm)
        self.assertNotIn("order", warm)
        host._prewarm_order.assert_not_called()

    def test_a_members_app_the_core_just_filed_needs_no_read_check_of_hers(
        self,
    ) -> None:
        """lab 5 r19: the member's `add` answered warm ok false; the prep refused the path she cannot read (it is the registry's)"""
        with tempfile.TemporaryDirectory() as d:
            runs: list[tuple[list[str], dict[str, Any]]] = []
            host = _host(Path(d), runs, needs="learned")
            host.USERS.is_admin.return_value = False
            host.USERS.member_may_read.side_effect = AssertionError("read as a file")
            got = lifecycle.warm_app(
                argparse.Namespace(
                    app="/s/apps/alice/X.app",
                    name="alice/X",
                    bundle_id="b.x",
                    no_warm=True,
                ),
                host,
            )
        self.assertEqual(got, {"ls_prep": {"state": "queued", "why": "learned"}})


if __name__ == "__main__":
    unittest.main()
