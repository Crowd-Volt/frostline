"""The commands that the front hands to this CLI in the caller's own process, and a private device (`up --private`): the core never sees them, so
each asks for the key itself or stands in KEY_FREE with its reason. The list is read from the catalog, so a new command is walked the day it is in.
The core's own walk is canon/go/cmd/frostline-core/private_walk_test.go.
Run: python3 -m unittest canon/stack/tools/tests/test_private_own_process.py"""

import argparse
import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

from _scratch import scratch_dir

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-own-process-"))
sys.argv = ["frostline"]
import frostline_client_main  # noqa: E402
import frostline_core as F  # noqa: E402
import frostline_forward as FWD  # noqa: E402
import session_store_fake as SSF  # noqa: E402

KEY = "made-up-key-of-one-private-device"
RUN = "agent-20261203T090000-000000001-hush-1"
OPEN_RUN = "agent-20261203T080000-000000001-d2"


class Reached(BaseException):
    """the command got past the question for the key"""


def reached(*_a: object, **_k: object) -> None:
    raise Reached


def handed_over() -> list[str]:
    """every command that the front hands to this CLI: the catalog's, without those the core serves and those the front answers"""
    rows = json.loads((TOOLS / "verbs.json").read_text())["operations"]
    core = json.loads((TOOLS / "core-dispatch.json").read_text())["verbs"]
    return sorted(
        name
        for name, row in rows.items()
        if row["impl"] != "front"
        and name not in core
        and F.verb_path(name.split()) == name
    )


class OwnProcess(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name).resolve()
        self.book = self.state / "private"
        for folder in ("devices", "runs"):
            (self.book / folder).mkdir(parents=True)
        word = {"id": "w1", "sum": hashlib.sha256(KEY.encode()).hexdigest()}
        (self.book / "devices" / "hush-1.json").write_text(json.dumps(word))
        (self.book / "runs" / RUN).write_text(
            json.dumps({"device": "hush-1", "id": "w1"})
        )
        self.key = self.state / "key"
        self.key.write_text(KEY + "\n")
        self.key.chmod(0o600)
        for run in (RUN, OPEN_RUN):
            (self.state / "runs" / run).mkdir(parents=True)
            (self.state / "runs" / run / "app.log").write_text("signed in as whisper\n")
            SSF.put_run(run, {"id": run, "run": str(self.state / "runs" / run)})
        for name, value in {
            "R": self.state,
            "RUNS": self.state / "runs",
            "AGENT_ROOT": self.state / "frostline-agent",
            "STATE": self.state / "frostline-agent",
            "LAUNCH_LOCK": self.state / "LAUNCH.lock",
            "DEVICE": None,
            "GATED": False,
            "CORE_STEP": False,
        }.items():
            self.enterContext(mock.patch.object(F, name, value))
        self.enterContext(mock.patch.dict(os.environ))
        os.environ.pop("FROSTLINE_DEVICE_KEY", None)
        os.environ.pop("FROSTLINE_CORE_STEP", None)

    def cli(self, device: str | None, *words: str, key: str = "", **env: str) -> str:
        """what `frostline --device DEVICE WORDS` says up to the point where it starts to work, "reached" when it gets there"""
        said = io.BytesIO()
        out = io.TextIOWrapper(said, errors="replace", write_through=True)
        stop = (
            mock.patch.object(F, "_parse_dispatch", reached),
            mock.patch.object(os, "execv", reached),
            mock.patch.object(frostline_client_main, "artifacts_as_caller", reached),
            mock.patch.object(F.H, "overview", reached),
            mock.patch.object(F.G, "detach_stdin", lambda *_: None),
            mock.patch.object(F, "HUMAN", not words),
            mock.patch.object(F, "ARGV", list(words)),
            mock.patch.object(F, "_DEV_ARG", device),
            mock.patch.object(F, "DEVICE", device),
            mock.patch.dict(os.environ, {"FROSTLINE_DEVICE_KEY": key, **env}),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(out),
        )
        with contextlib.ExitStack() as stack:
            for one in stop:
                stack.enter_context(one)
            try:
                F.main()
            except Reached:
                return "reached"
            except SystemExit as over:
                self.code = over.code
        return said.getvalue().decode(errors="surrogateescape")

    def test_every_command_asks_for_the_key_or_says_why_not(self) -> None:
        handed = handed_over()
        self.assertGreater(len(handed), 30, "the catalog or this test changed")
        for verb in ["", *handed]:
            words = verb.split()
            with self.subTest(verb or "a bare frostline"):
                said = self.cli("hush-1", *words)
                if verb in F.KEY_FREE:
                    self.assertNotIn("is private:", said)
                    self.assertTrue(F.KEY_FREE[verb], "nobody says why")
                else:
                    self.assertIn("evice hush-1 is private: only a call", said)
                    if verb != "_forward-agent" and words:
                        self.assertEqual(json.loads(said)["error"], "permission")
                for device, key in (("hush-1", str(self.key)), ("d2", ""), (None, "")):
                    self.assertNotIn("is private:", self.cli(device, *words, key=key))
        self.assertEqual(set(F.KEY_FREE) - set(handed), set(), "no such command")

    def test_the_end_of_a_forward_is_refused_in_a_frame(self) -> None:
        """whoever started it reads frames alone: a line of JSON was a broken channel to `net forward`, and it named an old kit as the reason"""
        words = ("_forward-agent", "--id", "8091", "--port", "8091")
        said = self.cli("hush-1", *words).encode(errors="surrogateescape")
        kind, _, no = FWD.Mux(io.BytesIO(said), None).recv() or (None, 0, b"{}")
        answer = json.loads(no)
        self.assertEqual((kind, self.code), (FWD.BYE, 2))
        self.assertEqual((answer["ok"], answer["error"]), (False, "permission"))
        self.assertIn("device hush-1 is private: only a call", answer["message"])
        self.assertIn("FROSTLINE_DEVICE_KEY=FILE", answer["hint"])
        self.assertNotIn("next", answer)  # no command to run: one erases for good

    def test_who_was_let_through_is_not_asked_again(self) -> None:
        """a step the core runs, a child of a command that runs, and a command that the core serves (the key may be on another machine)"""
        self.assertEqual(self.cli("hush-1", "_ocr", FROSTLINE_CORE_STEP="1"), "reached")
        with mock.patch.object(F, "GATED", True):
            self.assertEqual(self.cli("hush-1", "_ocr"), "reached")
        self.assertEqual(self.cli("hush-1", "test", "flow", "a.yaml"), "reached")

    def test_a_wrong_key_and_a_word_nobody_can_read_open_nothing(self) -> None:
        other = self.state / "other"
        other.write_text("o" * 43)
        other.chmod(0o600)
        for key in (str(other), str(self.state / "none"), "~/none"):
            self.assertIn("is private", self.cli("hush-1", "_ocr", key=key))
        with mock.patch.dict(os.environ, {"HOME": str(self.state)}):
            self.assertEqual(self.cli("hush-1", "_ocr", key="~/key"), "reached")
        (self.book / "devices" / "hush-1.json").write_text("{")
        self.assertIn("is private", self.cli("hush-1", "_ocr", key=str(self.key)))

    def scrub(self, *paths: Path, key: str = "") -> dict[str, Any]:
        asked = json.dumps({"paths": [str(p) for p in paths], "values": ["whisper"]})
        with (
            mock.patch.object(sys, "stdin", io.StringIO(asked)),
            mock.patch.dict(os.environ, {"FROSTLINE_DEVICE_KEY": key}),
        ):
            return F.cmd_scrub(argparse.Namespace())

    def test_scrub_leaves_what_is_private_alone(self) -> None:
        """named from no device: neither its text nor whether a value is in it"""
        log, runs = self.state / "runs" / RUN / "app.log", self.state / "runs"
        saved = self.state / "appdata" / "hush-1" / "login.txt"
        saved.parent.mkdir(parents=True)
        saved.write_text("whisper")
        got = self.scrub(log, saved)
        self.assertEqual(
            (got["refused"], got["files_checked"]), ([str(log), str(saved)], 0)
        )
        self.assertEqual(
            self.scrub(runs)["files_checked"], 1
        )  # the folder of all: the open one alone
        self.assertIn("whisper", log.read_text() + saved.read_text())
        self.assertNotIn("whisper", (runs / OPEN_RUN / "app.log").read_text())
        self.assertEqual(self.scrub(log, key=str(self.key))["files_redacted"], 1)

    def test_run_show_and_run_list_ask_by_themselves(self) -> None:
        """also when the device is named: no core has let this command through to it"""
        from frostline_commands import flows

        host = F.CommandHost(vars(F), entry_file=F.CLI_FILE)
        listing = argparse.Namespace(action="list", limit=20, all=False)
        show = argparse.Namespace(action="show", name=RUN)
        for device in (None, "d2", "hush-1"):
            with mock.patch.object(F, "DEVICE", device):
                rows: Any = flows.run(listing, host)["runs"]
                self.assertEqual([r["run"] for r in rows], [OPEN_RUN], device)
                with self.assertRaises(F.Fail) as e:
                    flows.run(show, host)
                self.assertEqual(e.exception.kind, "permission")
                with mock.patch.dict(os.environ, FROSTLINE_DEVICE_KEY=str(self.key)):
                    self.assertEqual(flows.run(listing, host)["count"], 2)
                    self.assertEqual(flows.run(show, host)["run"], RUN)

    def test_a_run_named_from_no_device_asks_too(self) -> None:
        from frostline_commands import flows

        host = F.CommandHost(vars(F), entry_file=F.CLI_FILE)
        read = flows.ReadRunArgs(run=RUN, session=RUN)
        with self.assertRaises(F.Fail) as e:
            flows.read_run(read, host)
        self.assertEqual(e.exception.kind, "permission")
        os.environ["FROSTLINE_DEVICE_KEY"] = str(self.key)
        self.assertEqual(flows.read_run(read, host), {"ok": True})
        del os.environ["FROSTLINE_DEVICE_KEY"]
        self.assertEqual(
            flows.read_run(flows.ReadRunArgs(run=OPEN_RUN, session=OPEN_RUN), host),
            {"ok": True},
        )


if __name__ == "__main__":
    unittest.main()
