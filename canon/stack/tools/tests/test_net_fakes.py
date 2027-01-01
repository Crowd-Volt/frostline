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
from frostline_commands import up_effects  # noqa: E402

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

    def launch(self, secrets: bool = False) -> object:
        table = self.root / "table.json"
        table.write_text('{"key": "value"}')
        given = {"secret_env": ["KEY=key"], "secrets": str(table)} if secrets else {}
        pending, kept = fl._launch_secrets(
            argparse.Namespace(
                **{"app_arg": None, "secret_env": None, "secrets": None, **given}
            ),
            "sid",
        )
        # no secret of the caller: the logs are not withheld
        self.assertEqual(kept is not None, secrets)
        return pending

    def publish(self, pending: object) -> int:
        named, count = fl._publish_launch_secrets(pending, "sid")
        self.assertIs(named, pending)
        return count

    def test_the_next_start_takes_them_once(self) -> None:
        (self.rows / "n1.json").write_text(BOOK)
        (self.rows / "n2.json").write_text("another device's")
        pending = self.launch()
        self.assertTrue(
            (self.rows / "n1.json").exists()
        )  # a launch that is refused before it starts loses nothing
        self.assertEqual(self.publish(pending), 1)
        body = json.loads(Path(str(pending)).read_text())
        self.assertEqual(body, {"net_fakes": BOOK})
        self.assertEqual(Path(str(pending)).stat().st_mode & 0o777, 0o600)
        self.assertEqual([p.name for p in self.rows.iterdir()], ["n2.json"])
        self.assertIsNone(self.launch())

    def test_a_fake_that_comes_while_the_launch_is_staged_goes_along(self) -> None:
        # the core's next book has the first fake and the new one; the app was promised both from its first call
        both = '{"fakes":[{"n":1,"status":500},{"n":2,"fail":"offline"}],"last":2}'
        row = self.rows / "n1.json"
        for secrets in (False, True):
            with self.subTest(secrets=secrets):
                row.write_text(BOOK)
                pending = self.launch(secrets=secrets)
                row.write_text(both)
                self.assertEqual(self.publish(pending), 2)
                body = json.loads(Path(str(pending)).read_text())
                self.assertEqual(body["net_fakes"], both)
                self.assertEqual(body.get("env"), {"KEY": "value"} if secrets else None)
                self.assertFalse(row.exists())
                fl._PendingSecrets.unlink(pending)

    def test_the_first_fake_goes_along_too(self) -> None:
        # nothing waited when `up` began, so the launch had no payload
        self.assertIsNone(self.launch())
        self.assertEqual(fl._publish_launch_secrets(None, "sid"), (None, 0))
        self.assertFalse((self.root / "secrets").exists())
        (self.rows / "n1.json").write_text(BOOK)
        pending, count = fl._publish_launch_secrets(None, "sid")
        self.assertEqual(count, 1)
        self.assertEqual(
            json.loads(Path(str(pending)).read_text()), {"net_fakes": BOOK}
        )
        self.assertEqual(Path(str(pending)).stat().st_mode & 0o777, 0o600)
        self.assertEqual(list(self.rows.iterdir()), [])

    def test_the_supervisor_gets_a_fake_that_came_after_the_staging(self) -> None:
        (self.rows / "n1.json").write_text(BOOK)

        class Started(Exception):
            pass

        seen: dict[str, object] = {}

        def popen(_argv: list[str], *, env: dict[str, str], **_kw: object) -> None:
            seen.update(json.loads(Path(env["FROSTLINE_LAUNCH_SECRETS"]).read_text()))
            raise Started

        host = mock.Mock(DEVICE="n1", BG_DEVICE="bg", LS_DEVICE="ls")
        host.entry_file = str(self.root / "frostline.py")
        host.APP_DATA = self.root
        host.app_data_key.return_value = "n1"
        host._publish_launch_secrets = fl._publish_launch_secrets
        host._webgl_saved.return_value = ""
        host._bg_processes.return_value = []
        host._bg_freeze.return_value = None
        host._cache_launch_warning.return_value = None
        session = {"id": "sid"}
        staged = mock.Mock(
            session=session, sid="sid", run=self.root, launch_secrets_file=None
        )
        intent = mock.Mock(overlay_source=None, overlay_expected=None, replayed={})
        lock_fd = os.open(os.devnull, os.O_RDONLY)
        self.addCleanup(os.close, lock_fd)
        reservation = mock.Mock(lock_fd=lock_fd, host_fd=None, bg_stopped=None)
        a = argparse.Namespace(no_wait=True, _pending_launch_secrets=None)
        with (
            mock.patch.object(up_effects.subprocess, "Popen", popen),
            self.assertRaises(Started),
        ):
            up_effects.start_supervisor(a, host, intent, reservation, staged)
        self.assertEqual((seen, session["net_fakes"]), ({"net_fakes": BOOK}, 1))
        # a start that fails here takes its payload away (up_effects `finally`)
        self.assertTrue(Path(str(a._pending_launch_secrets)).is_file())

    def test_a_fake_that_is_cleared_while_the_launch_is_staged_stays_out(self) -> None:
        row = self.rows / "n1.json"
        row.write_text(BOOK)
        pending = self.launch(secrets=True)
        row.unlink()
        self.assertEqual(self.publish(pending), 0)
        body = json.loads(Path(str(pending)).read_text())
        self.assertEqual((body["net_fakes"], body["env"]), (None, {"KEY": "value"}))

    def test_a_fake_that_comes_as_the_payload_gets_its_name_is_kept(self) -> None:
        # too late for this start's payload: its file stays, and the next `net` call gives it to the app (observe netcalls.go book)
        row = self.rows / "n1.json"
        row.write_text(BOOK)
        pending = self.launch()
        publish = fl._PendingSecrets.publish

        def late(payload: object) -> None:
            publish(payload)
            row.write_text("later")

        with mock.patch.object(fl._PendingSecrets, "publish", late):
            self.assertEqual(self.publish(pending), 1)
        self.assertEqual(
            json.loads(Path(str(pending)).read_text()), {"net_fakes": BOOK}
        )
        self.assertEqual(row.read_text(), "later")

    def test_the_start_knows_how_many_it_took(self) -> None:
        for text, count in (
            (None, 0),
            (BOOK, 1),
            ('{"fakes":[]}', 0),
            ("[1]", 0),
            ('{"fakes":3}', 0),
            ("{", 0),
        ):
            self.assertEqual(fl._net_fakes_count(text), count, text)
        source = (
            Path(__file__).resolve().parents[1] / "frostline_commands" / "up_effects.py"
        ).read_text()
        self.assertIn(  # the core reads it from the session's record (lifecycle sayFakes)
            '    if fakes:\n        s["net_fakes"] = fakes\n',
            source,
        )
        self.assertIn('            "net_fakes",\n        ),\n', source)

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
        pending = self.launch(secrets=True)
        self.publish(pending)
        body = json.loads(Path(str(pending)).read_text())
        self.assertEqual((body["net_fakes"], body["env"]), (BOOK, {"KEY": "value"}))
        self.assertEqual(list(self.rows.iterdir()), [])

    def test_a_ready_phone_is_not_taken(self) -> None:
        given = argparse.Namespace(no_warm=False)
        cli = mock.Mock(
            _warm_given=lambda _a, _dest: False,
            _claim_arguments_refused=lambda _a: None,
            _claim_secrets_refused=lambda _a, _s: None,
            _net_fakes_waiting=fl._net_fakes_waiting,
        )
        (self.rows / "n1.json").write_text(BOOK)
        self.assertIn("net fake", POOL._warm_mismatch(cli, given, {}) or "")


if __name__ == "__main__":
    unittest.main()
