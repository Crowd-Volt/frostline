"""An `up` that pauses the background cache job tells its own launch not to wait for the cache key that job may hold: the job
goes on only when the launch is up, so each would wait for the other until the launch's limit of 180 s.

Run: cd canon/stack/tools && python3 -m unittest tests.test_up_beside_paused_build"""

import argparse
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
sys.dont_write_bytecode = True
import frostline_core  # noqa: E402
from frostline_commands import up_effects  # noqa: E402

SWITCH = "FROSTLINE_DYLD_CARRY_WAIT_S"
ROOT = TOOLS.parents[2]


class Started(Exception):
    pass


class PausedBuild(unittest.TestCase):
    def wait(self, frozen: str | None, **caller: str) -> str | None:
        """the switch in the environment of the launch, when `_bg_freeze` answers FROZEN and the caller's shell has CALLER"""
        seen: dict[str, str | None] = {}

        def popen(argv: list[str], *, env: dict[str, str], **_kw: object) -> None:
            seen["wait"] = env.get(SWITCH)
            raise Started()

        with tempfile.TemporaryDirectory() as tmp:
            host = mock.Mock(
                DEVICE="d1",
                BG_DEVICE="bg",
                LS_DEVICE="ls",
                entry_file=str(Path(tmp) / "frostline.py"),
                APP_DATA=Path(tmp),
                ADMIT_SEEN={},
            )
            host.app_data_key.return_value = "d1"
            host._webgl_saved.return_value = ""
            host._bg_freeze.return_value = frozen
            host._cache_launch_warning.return_value = None
            host._publish_launch_secrets.return_value = (None, 0)
            staged = mock.Mock(
                session={"id": "sid1"},
                sid="sid1",
                run=Path(tmp),
                launch_secrets_file=None,
            )
            reservation = mock.Mock(
                lock_fd=os.open(os.devnull, os.O_RDONLY), host_fd=None, bg_stopped=None
            )
            self.addCleanup(os.close, reservation.lock_fd)
            shell = {k: v for k, v in os.environ.items() if k != SWITCH}
            with (
                mock.patch.dict(os.environ, dict(shell, **caller), clear=True),
                mock.patch.object(up_effects.subprocess, "Popen", popen),
                self.assertRaises(Started),
            ):
                up_effects.start_supervisor(
                    argparse.Namespace(no_wait=False, runtime=None),
                    host,
                    mock.Mock(overlay_source=None, overlay_expected=None, replayed={}),
                    reservation,
                    staged,
                )
        return seen["wait"]

    def test_only_a_launch_that_paused_the_job_does_not_wait(self) -> None:
        self.assertEqual(self.wait("frostline-bgcache.service"), "0")
        self.assertIsNone(
            self.wait(None)
        )  # another launch may be carrying: wait for it

    def test_the_callers_own_value_stays(self) -> None:
        self.assertEqual(self.wait("frostline-bgcache.service", **{SWITCH: "20"}), "20")

    def shares(self, sid: str, kits_own: bool = False, device: str = "") -> bool:
        """whether the start SID, on a device without a name, shares Bonjour's port with the program that has it"""
        seen: dict[str, str | None] = {}

        def popen(argv: list[str], *, env: dict[str, str], **_kw: object) -> None:
            seen["share"] = env.get("FROSTLINE_SHARE_5353")
            raise Started()

        with tempfile.TemporaryDirectory() as tmp:
            host = mock.Mock(
                DEVICE=device,
                BG_DEVICE="bg",
                LS_DEVICE="ls",
                OWN_FIRST_START=frostline_core.OWN_FIRST_START,
                entry_file=str(Path(tmp) / "frostline.py"),
                APP_DATA=Path(tmp),
                ADMIT_SEEN={},
            )
            host.app_data_key.return_value = "solo"
            host._webgl_saved.return_value = ""
            host._bg_processes.return_value = {1} if kits_own else set()
            host._publish_launch_secrets.return_value = (None, 0)
            staged = mock.Mock(
                session={"id": sid}, sid=sid, run=Path(tmp), launch_secrets_file=None
            )
            with open(os.devnull) as lock:
                reservation = mock.Mock(
                    lock_fd=lock.fileno(), host_fd=None, bg_stopped=None
                )
                with (
                    mock.patch.object(up_effects.subprocess, "Popen", popen),
                    self.assertRaises(Started),
                ):
                    up_effects.start_supervisor(
                        argparse.Namespace(no_wait=False, runtime=None),
                        host,
                        mock.Mock(
                            overlay_source=None, overlay_expected=None, replayed={}
                        ),
                        reservation,
                        staged,
                    )
        return seen["share"] == "1"

    def test_the_kits_own_first_start_shares_bonjours_port(self) -> None:
        # MEASURED 2027-01-01: an update ended in "its self-test failed" beside a remote desktop that has UDP/5353
        self.assertTrue(self.shares("prewarm-20270101T184356-089f53"))
        self.assertFalse(self.shares("agent-20270101T184356-089f53-solo"))
        self.assertTrue(self.shares("agent-20270101T184356-089f53-solo", kits_own=True))

    def test_the_switch_reaches_the_runner(self) -> None:
        # launch.py hands the runner a fixed environment and forwards the switches the runner's source names
        spec = importlib.util.spec_from_file_location(
            "launch_paused_build", TOOLS.parent / "runner" / "launch.py"
        )
        assert spec and spec.loader
        launch = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(launch)
        self.assertIn(SWITCH, launch.runner_switches())


if __name__ == "__main__":
    unittest.main()
