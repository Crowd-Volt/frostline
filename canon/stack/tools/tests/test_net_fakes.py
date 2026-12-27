"""`net fake` before the app is up: the core keeps the fakes in AGENT_ROOT/net-fakes/DEVICE.json, and the next `up` of that device hands
them to the runner in the launch's private payload, once. (What the runner does with them: canon/stack/runner/tests/test_net_calls.py.)"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

_kit = tempfile.TemporaryDirectory()
os.environ.setdefault("FROSTLINE_HOME", _kit.name)
os.environ.setdefault("FROSTLINE_STATE", _kit.name)
spec = importlib.util.spec_from_file_location(
    "frostline_cli_net_fakes",
    Path(__file__).resolve().parents[1] / "frostline_core.py",
)
assert spec and spec.loader
fl = importlib.util.module_from_spec(spec)
sys.dont_write_bytecode = True
spec.loader.exec_module(fl)
import frostline_warm_pool as POOL  # noqa: E402

BOOK = '{"fakes":[{"n":1,"status":500}],"last":1}'


class WaitingFakes(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(scratch_dir(self.addCleanup))
        self.rows = self.root / "net-fakes"
        self.rows.mkdir()
        for patch in (
            mock.patch.object(fl, "AGENT_ROOT", self.root),
            # the state folder of a named device is its own: the fakes do not lie there
            mock.patch.object(fl, "STATE", self.root / "devices" / "n1"),
            mock.patch.object(fl, "SECRETS_DIR", self.root / "secrets"),
            mock.patch.object(fl, "_DEV_ARG", "n1"),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def launch(self) -> object:
        pending, kept = fl._launch_secrets(
            argparse.Namespace(app_arg=None, secret_env=None, secrets=None), "sid"
        )
        self.assertIsNone(kept)  # no secret of the caller: the logs are not withheld
        return pending

    def test_the_next_start_takes_them_once(self) -> None:
        (self.rows / "n1.json").write_text(BOOK)
        (self.rows / "n2.json").write_text("another device's")
        pending = self.launch()
        self.assertTrue(
            (self.rows / "n1.json").exists()
        )  # a launch that is refused before it starts loses nothing
        fl._publish_launch_secrets(pending)
        body = json.loads(Path(str(pending)).read_text())
        self.assertEqual(body, {"net_fakes": BOOK})
        self.assertEqual(Path(str(pending)).stat().st_mode & 0o777, 0o600)
        self.assertEqual([p.name for p in self.rows.iterdir()], ["n2.json"])
        self.assertIsNone(self.launch())

    def test_the_start_knows_how_many_it_took(self) -> None:
        self.assertEqual(fl._net_fakes_count(), 0)
        for text, count in (
            (BOOK, 1),
            ('{"fakes":[]}', 0),
            ("[1]", 0),
            ('{"fakes":3}', 0),
            ("{", 0),
        ):
            (self.rows / "n1.json").write_text(text)
            self.assertEqual(fl._net_fakes_count(), count, text)
        source = (
            Path(__file__).resolve().parents[1] / "frostline_commands" / "up_effects.py"
        ).read_text()
        self.assertIn(  # the core reads it from the session's record (lifecycle sayFakes)
            'if fakes := host._net_fakes_count():\n        s["net_fakes"] = fakes\n',
            source,
        )

    def test_a_link_is_not_followed(self) -> None:
        (self.root / "else").write_text(BOOK)
        (self.rows / "n1.json").symlink_to(self.root / "else")
        self.assertIsNone(self.launch())

    def test_a_file_of_somebody_else_is_not_taken(self) -> None:
        (self.rows / "n1.json").write_text(BOOK)
        with mock.patch.object(fl.os, "getuid", return_value=os.getuid() + 1):
            self.assertIsNone(fl._net_fakes_waiting())
        self.assertIsNotNone(fl._net_fakes_waiting())

    def test_a_start_with_secrets_takes_them_too(self) -> None:
        (self.rows / "n1.json").write_text(BOOK)
        table = self.root / "table.json"
        table.write_text('{"key": "value"}')
        pending, kept = fl._launch_secrets(
            argparse.Namespace(
                app_arg=None, secret_env=["KEY=key"], secrets=str(table)
            ),
            "sid",
        )
        fl._publish_launch_secrets(pending)
        body = json.loads(Path(str(pending)).read_text())
        self.assertEqual((body["net_fakes"], body["env"]), (BOOK, {"KEY": "value"}))
        self.assertNotIn("net_fakes", kept)
        self.assertEqual(list(self.rows.iterdir()), [])

    def test_a_ready_phone_is_not_taken(self) -> None:
        given = argparse.Namespace(no_warm=False)
        cli = mock.Mock(
            _warm_given=lambda _a, _dest: False,
            _net_fakes_waiting=fl._net_fakes_waiting,
        )
        (self.rows / "n1.json").write_text(BOOK)
        self.assertIn("net fake", POOL._warm_mismatch(cli, given, {}) or "")


if __name__ == "__main__":
    unittest.main()
