"""The runner's half of `up --secrets` on a waiting phone: the claim says that there are secrets, the file in the phone's own folder holds
them, and it is read once and deleted. The values go to the launcher in frames/.fl-child-env before the app is named to a generation; they
stand in no record, no line and no message, and the runner writes no core file from then on."""

from __future__ import annotations

import contextlib
import json
import os
import resource
import signal
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import test_launch_secrets_flag as FLAG
import test_standby_claim_before_prestart as EARLY

runner, launch = EARLY.runner, FLAG.launch
VALUE = "hunter2-app-pass"
LINE = "env\tFROSTLINE_SECRET_ENV_FILE=/frames/.fl-child-env"


def nothing() -> dict:
    return {"env": {}, "args": None, "redact": [], "secret_args": {}, "net_fakes": None}


def payload(**over: object) -> str:
    return json.dumps({"env": {"API_KEY": VALUE}, "args": None, "redact": {"pin": VALUE}, **over})


class TheValues(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.file = self.folder / "launch.json"
        self.args = SimpleNamespace(standby_secrets=self.folder, standby_claim=True)

    def put(self, text: str) -> None:   # as `up` does
        self.file.touch(0o600)
        self.file.write_text(text)

    def take(self, kept: dict, record: dict, **body: object) -> None:
        with patch.object(runner.resource, "setrlimit") as self.limit:   # a real one would hold for all tests of this process
            runner.claim_launch_secrets(self.args, {"secrets": True, **body}, kept, record)

    def test_they_go_into_the_table_that_the_record_writer_holds(self) -> None:
        self.put(payload())
        kept, record = nothing(), {}
        with tempfile.TemporaryDirectory() as run:
            save = runner.record_writer(record, SimpleNamespace(full_record=True), Path(run), kept, lambda: Path(run))[3]
            self.take(kept, record)
            record["said"] = f"the app said {VALUE}"
            save()
            texts = [p.read_text() for p in Path(run).iterdir() if p.is_file()]
        self.assertEqual(kept["env"], {"API_KEY": VALUE})
        self.assertTrue(texts and all(VALUE not in t for t in texts))
        self.assertIn("<secret:pin>", "".join(texts))
        self.assertFalse(self.file.exists())
        self.assertEqual(record["launch_secrets"], {"env": ["API_KEY"], "args": 0, "names": ["pin"], "core_limit": 0})

    def test_a_claim_that_names_none_touches_nothing(self) -> None:
        self.put(payload())
        kept, record = nothing(), {}
        for body in ({"secrets": False}, {}):
            runner.claim_launch_secrets(self.args, body, kept, record)
        self.assertEqual((kept, record, self.file.exists()), (nothing(), {}, True))

    def test_the_app_never_starts_without_them(self) -> None:
        for text in (None, "", payload()[:-9], payload(args=[VALUE]), payload(env={}), payload(env={"__mldr_x": VALUE})):
            self.file.unlink(missing_ok=True)
            if text is not None:
                self.put(text)
            kept = nothing()
            with self.assertRaises(RuntimeError) as caught:
                self.take(kept, {})
            self.assertNotIn(VALUE, str(caught.exception))
            self.assertEqual((kept, self.file.exists()), (nothing(), False))
        self.args.standby_secrets = None
        with self.assertRaisesRegex(RuntimeError, "without a folder"):
            self.take(nothing(), {})

    def test_what_a_process_of_the_phone_put_there_is_not_taken(self) -> None:
        """the phone runs already and can write in the folder: a link, a pipe, a file that others may read or write, one that is too long"""
        theirs = self.folder / "theirs"
        theirs.touch(0o600)
        theirs.write_text(payload())

        def open_to_all() -> None:
            self.put(payload())
            self.file.chmod(0o666)

        def late(*_a: object) -> None:
            raise AssertionError("the runner waits for a pipe")

        old = signal.signal(signal.SIGALRM, late)
        self.addCleanup(signal.signal, signal.SIGALRM, old)
        self.addCleanup(signal.alarm, 0)
        for plant in (lambda: self.file.symlink_to(theirs), lambda: os.mkfifo(self.file, 0o600), open_to_all, self.file.mkdir):
            self.file.unlink(missing_ok=True)
            plant()
            signal.alarm(10)
            kept = nothing()
            with self.assertRaises(RuntimeError) as caught:
                self.take(kept, {})
            signal.alarm(0)
            self.assertNotIn(VALUE, str(caught.exception))
            self.assertEqual(kept, nothing())
            self.assertEqual(theirs.read_text(), payload())
        self.file.rmdir()
        self.put(payload())
        with patch.object(runner.os, "getuid", lambda: os.geteuid() + 1), self.assertRaises(RuntimeError):   # another account's
            self.take(nothing(), {})
        for room, taken in ((0, True), (-1, False)):
            self.put(payload())
            kept = nothing()
            with patch.object(runner, "LAUNCH_SECRETS_BYTES", len(payload()) + room), contextlib.suppress(RuntimeError):
                self.take(kept, {})
            self.assertEqual(kept["env"] == {"API_KEY": VALUE}, taken)

    def test_the_runner_writes_no_core_file_with_them(self) -> None:
        self.put(payload())
        self.take(nothing(), {})
        self.limit.assert_called_once_with(resource.RLIMIT_CORE, (0, 0))

    def test_every_generation_of_a_claimed_phone_is_told_the_file(self) -> None:
        kept = dict(nothing(), env={"API_KEY": VALUE})
        self.assertEqual(runner.claimed_secret_lines(self.args, kept), [LINE])
        self.assertEqual(runner.standby_bind_lines([LINE]), ([LINE], None))
        for args, table in ((self.args, nothing()), (self.args, None), (SimpleNamespace(standby_claim=False), kept)):
            self.assertEqual(runner.claimed_secret_lines(args, table), [])


class TheClaim(EARLY.ClaimBeforePrestart):
    """the four moments at which a claim can land, each with secrets"""

    def setUp(self) -> None:
        super().setUp()
        self.folder = self.root / "secrets"
        self.folder.mkdir()
        self.table = nothing()

    def claim(self) -> None:
        (self.folder / "launch.json").touch(0o600)
        (self.folder / "launch.json").write_text(payload())
        tmp = self.control / ".frostline-claim.req.tmp"
        tmp.write_text(json.dumps({"app": "/claimed.app", "secrets": True}))
        tmp.rename(self.control / runner.STANDBY_CLAIM)

    def state(self) -> dict:
        state = super().state()
        state["args"].standby_secrets = self.folder
        state["launch_secrets"] = self.table
        return state

    def run_runner(self, *a: object, **k: object) -> dict:
        placed: list[tuple[str, int]] = []
        end = runner._runner_end

        def ended(state: dict) -> None:   # the runner's end takes the file away: what lay there as the app was asked for
            file = self.root / "frames" / ".fl-child-env"
            placed.append((file.read_text(), file.stat().st_mode & 0o777))
            end(state)
            self.assertFalse(file.exists())

        with patch.object(runner, "_runner_end", ended):
            standby = super().run_runner(*a, **k)
        self.assertEqual(placed, [(f"API_KEY\t{VALUE}\n", 0o600)])
        told = [lines for _, lines in self.generations if "standby\t1" not in lines] + self.binds
        for lines in [lines for _, lines in self.generations if "standby\t1" in lines]:
            self.assertNotIn(LINE, lines)   # a phone without an app is told of no file
        self.assertEqual([LINE in lines for lines in told], [True])
        self.assertNotIn(VALUE, json.dumps([told, standby]))
        self.assertEqual(list(self.folder.iterdir()), [])
        for lines in [lines for _, lines in self.generations] + self.binds:   # the tests below compare the other lines
            while LINE in lines:
                lines.remove(LINE)
        return standby


class TheFlag(unittest.TestCase):
    def test_only_a_waiting_phone_is_given_its_folder(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            env = {"FROSTLINE_STANDBY_SECRETS": d}
            self.assertEqual(launch.standby_secrets_flags(env, {"standby"}), ["--standby-secrets", d])
            self.assertEqual(launch.standby_secrets_flags(env, {"lean"}), [])
            self.assertEqual(launch.standby_secrets_flags({}, {"standby"}), [])
        self.assertEqual(launch.standby_secrets_flags(env, {"standby"}), [])   # it is gone: a phone that takes no secrets

    def test_its_tree_is_shown_that_one_folder(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            state = Path(d)
            for folder in ("dn-00000001", "secrets/a-1", "secrets/a-2", "control/r", "launch/r/r"):
                (state / folder).mkdir(parents=True, mode=0o700)
            argv = ["run.py", "--run-name", "r"]

            def shown(*more: str) -> list[dict]:
                old = os.umask(0o077)
                try:
                    got = launch.tree_grant(state, [*argv, *more], state / "dn-00000001" / "p", state / "control" / "r", None, None)
                finally:
                    os.umask(old)
                return [x for x in (got[0] if isinstance(got, tuple) else got) if x["path"].startswith("secrets")]

            one = {"kind": "dir", "path": "secrets/a-1"}
            self.assertEqual(shown(), [])
            self.assertEqual(shown("--standby-secrets", str(state / "secrets/a-1")), [one])
            self.assertEqual(shown("--standby-secrets", str(state / "secrets")), [])
            both = ["--launch-secrets", str(state / "secrets/a-1/launch.json"), "--standby-secrets", str(state / "secrets/a-1")]
            self.assertEqual(shown(*both), [one])


if __name__ == "__main__":
    unittest.main()
