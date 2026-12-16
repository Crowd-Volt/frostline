"""`frostline doctor` checks code mode's sandbox on the real worker path, as a member, and names real fixes.

The row itself comes from the Go front's `_sandbox-check` (cli/coderun SandboxCheck; its classification is tested there, in
guest_sandbox_linux_test.go). This side spawns the front, reads its one JSON row and merges it into the host check.
"""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from typing import TypedDict, Unpack
from unittest import mock

import frostline_config as FC
import frostline_hostcheck as HC

NAME = "code mode sandbox"
OK_ROW = {
    "name": NAME,
    "status": "ok",
    "saw": "the contained worker ran as member",
    "fix": None,
}


class Spawn(TypedDict, total=False):
    """how the stubbed subprocess.run answers: a finished process, or an exception it raises"""

    return_value: subprocess.CompletedProcess
    side_effect: BaseException


def answered(stdout: bytes) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(["front", "_sandbox-check"], 0, stdout, b"")


class CodemodeCheck(unittest.TestCase):
    def check(self, **spawn: Unpack[Spawn]) -> dict:
        with tempfile.TemporaryDirectory() as root:
            cfg = FC.Config(
                True, Path(root), Path(root) / "state", Path(root) / "cache"
            )
            with mock.patch.object(HC.subprocess, "run", **spawn) as started:
                row = HC.codemode_check(cfg)
        argv = started.call_args.args[0]
        self.assertEqual(argv[1:], ["_sandbox-check"])
        self.assertTrue(
            argv[0].endswith("libexec/frostline-client/frostline-linux-arm64"), argv
        )
        self.assertEqual(started.call_args.kwargs["stdin"], subprocess.DEVNULL)
        return row

    def test_the_fronts_last_line_is_the_row(self) -> None:
        row = self.check(
            return_value=answered(
                b"a warning first\n" + json.dumps(OK_ROW).encode() + b"\n"
            )
        )
        self.assertEqual(row, OK_ROW)

    def test_a_front_that_did_not_answer_is_a_failed_row(self) -> None:
        for spawn in (
            Spawn(side_effect=FileNotFoundError(2, "No such file or directory")),
            Spawn(side_effect=subprocess.TimeoutExpired(["front"], 60)),
            Spawn(return_value=answered(b"")),
            Spawn(return_value=answered(b"not json\n")),
        ):
            with self.subTest(spawn=spawn):
                row = self.check(**spawn)
                self.assertEqual((row["name"], row["status"]), (NAME, "fail"))
                self.assertIn("the sandbox self-check did not answer: ", row["saw"])
                self.assertIn("frostline report --out /tmp", row["fix"])

    def test_an_answer_that_is_not_a_row_is_a_failed_row(self) -> None:
        row = self.check(return_value=answered(b"[1, 2]\n"))
        self.assertEqual(
            (row["name"], row["status"], row["saw"]),
            (NAME, "fail", "the sandbox self-check answered no row"),
        )


class ServiceSideRow(unittest.TestCase):
    def test_merge_replaces_the_row_and_recomputes_the_verdict(self) -> None:
        r = {
            "ok": True,
            "status": "warn",
            "checks": [
                {"name": "arch", "status": "ok", "saw": "aarch64", "fix": None},
                dict(OK_ROW, status="warn"),
            ],
        }
        HC.merge_check(r, OK_ROW)
        self.assertEqual(
            (r["status"], r["ok"], [c["name"] for c in r["checks"]]),
            ("ok", True, ["arch", NAME]),
        )
        HC.merge_check(r, dict(OK_ROW, status="fail"))
        self.assertEqual((r["status"], r["ok"], len(r["checks"])), ("fail", False, 2))


if __name__ == "__main__":
    unittest.main()
