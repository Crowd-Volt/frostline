"""ios27 R1c: `up --runtime K` reaches launch.py twice, by two routes: staged_variant adds the variant token
runtime.<K>, which launch.py binds, and start_supervisor puts K in FROSTLINE_RUNTIME_ASKED, which launch.py compares with the
token it bound and refuses on any difference. A launch the core admitted on runtime K never runs on another one.

Run: cd canon/stack/tools && python3 -m unittest tests.test_up_runtime_token"""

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
sys.dont_write_bytecode = True
from frostline_commands import up_effects  # noqa: E402

KEY = "ios-99.0-99Z99-arm64"


class Started(Exception):
    pass


class RuntimeReachesTheLaunch(unittest.TestCase):
    def variant(self, **kw: object) -> str:
        a = argparse.Namespace(variant="lean", **kw)
        host = mock.Mock(DEVICE_SETTING_FLAGS=())
        up_effects.staged_variant(a, host, [])
        return a.variant

    def test_the_runtime_is_a_variant_token(self) -> None:
        self.assertEqual(self.variant(runtime=KEY), "lean+runtime." + KEY)
        self.assertEqual(self.variant(runtime=None), "lean")
        self.assertEqual(self.variant(), "lean")

    def asked(self, runtime: str | None) -> str:
        seen: dict[str, str] = {}

        def popen(argv: list[str], *, env: dict[str, str], **_kw: object) -> None:
            seen["asked"] = env["FROSTLINE_RUNTIME_ASKED"]
            raise Started()

        with tempfile.TemporaryDirectory() as tmp:
            host = mock.Mock(
                DEVICE="d1",
                BG_DEVICE="bg",
                LS_DEVICE="ls",
                entry_file=str(Path(tmp) / "frostline.py"),
            )
            host.APP_DATA = Path(tmp)
            host.app_data_device.return_value = "d1"
            host._webgl_saved.return_value = ""
            host._bg_processes.return_value = []
            host._bg_freeze.return_value = None
            host._cache_launch_warning.return_value = None
            host._publish_launch_secrets.return_value = (None, 0)
            staged = mock.Mock(
                session={"id": "sid1"},
                sid="sid1",
                run=Path(tmp),
                launch_secrets_file=None,
            )
            intent = mock.Mock(overlay_source=None, overlay_expected=None, replayed={})
            reservation = mock.Mock(
                lock_fd=os.open(os.devnull, os.O_RDONLY), host_fd=None, bg_stopped=None
            )
            self.addCleanup(os.close, reservation.lock_fd)
            with (
                mock.patch.object(up_effects.subprocess, "Popen", popen),
                self.assertRaises(Started),
            ):
                up_effects.start_supervisor(
                    argparse.Namespace(no_wait=True, runtime=runtime),
                    host,
                    intent,
                    reservation,
                    staged,
                )
        return seen["asked"]

    def test_the_supervisor_carries_the_runtime_asked_for(self) -> None:
        self.assertEqual(self.asked(KEY), KEY)
        self.assertEqual(
            self.asked(None), ""
        )  # the default runtime: launch.py refuses any runtime. token


if __name__ == "__main__":
    unittest.main()
