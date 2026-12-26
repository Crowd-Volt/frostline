"""Inside a run, `up` of the app already up answers `already` only when it runs on the runtime asked for: the
session's runtime.<key> token (none: the default) against a.runtime, the key the core admitted (none: the default).

Run: cd canon/stack/tools && python3 -m unittest tests.test_up_already_runtime"""

import argparse
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
sys.dont_write_bytecode = True
import frostline_errors as ERR  # noqa: E402
from frostline_commands import up_effects  # noqa: E402

KEY = "ios-99.0-99Z99-arm64"


class Fail(Exception):
    def __init__(self, kind: str, message: str, **extra: object) -> None:
        super().__init__(kind, message)
        self.said = ERR.settled(extra, "d1")


def reply(
    session_variant: str, runtime: str | None, instant: bool = False
) -> dict[str, object]:
    host = mock.Mock(DEVICE="d1", Fail=Fail, ERR=ERR)
    host.read_session.return_value = {
        "id": "s1",
        "state": "ready",
        "app": {"bundle_id": "com.example.demo", "display": "Demo"},
        "variant": session_variant,
    }
    host.supervisor_alive.return_value = True
    host._holder.return_value = {"app": "Demo"}
    host._resolve_caller_app.return_value = None
    host.H.norm = str.lower
    got = up_effects.running_app_reply(
        argparse.Namespace(target="Demo", runtime=runtime, instant_navigation=instant),
        host,
    )
    assert got is not None
    return dict(got)


class AlreadyComparesTheRuntime(unittest.TestCase):
    def test_the_same_runtime_is_already_up(self) -> None:
        self.assertTrue(reply("lean", None)["already"])
        self.assertTrue(reply("lean+runtime." + KEY, KEY)["already"])

    def test_another_runtime_is_refused(self) -> None:
        with self.assertRaisesRegex(
            Fail, "up on the default runtime, not the one asked for"
        ):
            reply("lean", KEY)
        with self.assertRaisesRegex(Fail, "up on " + KEY + ", not the one asked for"):
            reply("lean+runtime." + KEY, None)
        with self.assertRaisesRegex(Fail, "not the one asked for") as no:
            reply("runtime." + KEY, "ios-98.0-98Z98-arm64")
        self.assertEqual(no.exception.said["next"], "frostline --device d1 status")
        self.assertRegex(
            no.exception.said["hint"],
            "if you started it, then start the app again with --runtime ios-98.0-98Z98-arm64$",
        )

    def test_instant_navigation_is_never_assumed_and_always_named(self) -> None:
        with self.assertRaisesRegex(Fail, "up with sliding pushes") as no:
            reply("lean", None, instant=True)
        self.assertTrue(
            no.exception.said["hint"].endswith("again with --instant-navigation")
        )
        self.assertTrue(reply("lean+instantnav", None, instant=True)["already"])
        self.assertIn("instant: ", str(reply("instantnav", None)["navigation"]))
        self.assertNotIn("navigation", reply("lean", None))


if __name__ == "__main__":
    unittest.main()
