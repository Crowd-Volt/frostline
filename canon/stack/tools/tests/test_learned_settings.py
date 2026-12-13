"""The learned-services rule never turns the services on for Settings (com.apple.Preferences): on the services route genuine tccd
grants Settings the media library by its own entitlement, and with no media library daemon General > About aborts. Any other app
still gets its learned services.
Run: python3 -m unittest canon/stack/tools/tests/test_learned_settings.py"""

import argparse
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from _scratch import scratch_dir  # noqa: E402
from frostline_commands import up_effects  # noqa: E402


class Started(Exception):
    pass


class LearnedSettings(unittest.TestCase):
    def launch_env(self, bid: str, state: str) -> dict[str, str]:
        d = Path(scratch_dir(self.addCleanup))
        run = d / "run"
        run.mkdir()
        seen: dict[str, dict[str, str]] = {}

        def popen(argv: list[str], *, env: dict[str, str], **_kw: object) -> None:
            seen["env"] = dict(env)
            raise Started()

        host = mock.Mock(
            DEVICE="d1",
            BG_DEVICE="bg",
            LS_DEVICE="ls",
            entry_file=str(d / "frostline.py"),
        )
        host.APP_DATA = d
        host.app_data_device.return_value = "d1"
        host._learned_all.return_value = {
            bid: {
                "state": state,
                "why": "the app exited without the services (session s0)",
            }
        }
        host._webgl_saved.return_value = ""
        host._bg_processes.return_value = []
        host._bg_freeze.return_value = None
        host._cache_launch_warning.return_value = None
        staged = mock.Mock(
            session={"id": "sid1", "app": {"bundle_id": bid}},
            sid="sid1",
            run=run,
            launch_secrets_file=None,
        )
        intent = mock.Mock(overlay_source=None, overlay_expected=None, replayed={})
        reservation = mock.Mock(
            lock_fd=os.open(os.devnull, os.O_RDONLY), host_fd=None, bg_stopped=None
        )
        self.addCleanup(os.close, reservation.lock_fd)
        # a caller's environment must not decide the answer
        with (
            mock.patch.dict(os.environ, {"FROSTLINE_SERVICES_LEARNED": "on (caller)"}),
            mock.patch.object(up_effects.subprocess, "Popen", popen),
            self.assertRaises(Started),
        ):
            up_effects.start_supervisor(
                argparse.Namespace(no_wait=True, _locks=[]),
                host,
                intent,
                reservation,
                staged,
            )
        self.staged = staged
        return seen["env"]

    def test_settings_never_gets_learned_services(self) -> None:
        for state in ("pending", "on"):
            with self.subTest(state=state):
                env = self.launch_env("com.apple.Preferences", state)
                self.assertNotIn("FROSTLINE_SERVICES_LEARNED", env)
                self.assertNotIn("services_learned", self.staged.session)

    def test_other_apps_keep_learned_services(self) -> None:
        for state in ("pending", "on"):
            with self.subTest(state=state):
                env = self.launch_env("com.example.app", state)
                self.assertTrue(
                    env["FROSTLINE_SERVICES_LEARNED"].startswith(state + " (")
                )
                self.assertEqual(self.staged.session["services_learned"], state)

    def test_off_rows_teach_nothing(self) -> None:
        env = self.launch_env("com.example.app", "off")
        self.assertNotIn("FROSTLINE_SERVICES_LEARNED", env)


if __name__ == "__main__":
    unittest.main()
