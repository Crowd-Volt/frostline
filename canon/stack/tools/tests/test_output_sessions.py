"""REVIEW-2008 J1: every agent session has its own out/. Two sessions' brokers share one caller area, yet neither reads,
overwrites nor publishes the other's outputs, a call publishes only what it wrote, and a failure names no host path."""

import contextlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import frostline_artifacts as art
import frostline_run as run
import frostline_run_policy as run_policy
import frostline_run_verbs as verbs


class Captures:
    """a fake client: frame step writes the capture it is given (its content names the session that wrote it), a multitouch plan
    or a flow beside it reads it back and writes nothing; a missing capture fails with the host path, as the core's lstat error does"""

    def __call__(self, argv: list[str], run_id: str, **_: object) -> dict[str, Any]:
        if argv[3] == "frame":
            path = Path(
                next(w for w in argv[4:] if w.startswith("--out=")).split("=", 1)[1]
            )
            path.mkdir(parents=True, exist_ok=True)
            (path / "tree-stop.json").write_text(
                os.environ.get("FROSTLINE_SESSION", "")
            )
            return {"ok": True, "cmd": "frame", "out": str(path)}
        path = Path(next(word for word in argv[5:] if not word.startswith("-")))
        if path.suffix == ".yaml":
            path = path.parent  # a flow file in the capture's folder
        if not (path / "tree-stop.json").is_file():
            return {
                "ok": False,
                "cmd": "motion",
                "error": "not-found",
                "message": f"lstat {path}/tree-stop.json: no such file or directory",
            }
        return {
            "ok": True,
            "cmd": "motion",
            "frames": 11,
            "writer": (path / "tree-stop.json").read_text(),
        }


class OutputSessions(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(
            self.enterContext(tempfile.TemporaryDirectory(prefix="fl-out-sess-"))
        )
        self.enterContext(
            mock.patch.object(run, "artifact_root", return_value=self.root)
        )
        self.enterContext(
            mock.patch.object(
                run_policy, "room", side_effect=lambda *a, **k: contextlib.nullcontext()
            )
        )

    def call(self, session: str, path: str, **options: object) -> dict[str, Any]:
        with mock.patch.dict(os.environ, {"FROSTLINE_SESSION": session}):
            broker = run.Broker(
                Captures(), run_id="r-" + session, device="a-" + session, journal=False
            )
            return broker.handle(
                {"op": "device", "args": {"path": path, "options": options}}
            )

    def test_a_session_never_reads_or_overwrites_another_session_s_output(self) -> None:
        self.assertTrue(
            self.call("sessb", "frame.step", count=1, output="out/tap-motion")["ok"]
        )
        read = self.call(
            "sessa", "gesture", kind="multitouch", planFile="out/tap-motion"
        )
        self.assertEqual(
            read["error"], "not-found"
        )  # B's capture is not at A's out/tap-motion
        self.assertTrue(
            self.call("sessa", "frame.step", count=1, output="out/tap-motion")["ok"]
        )
        self.assertTrue(
            self.call("sessb", "gesture", kind="multitouch", planFile="out/tap-motion")[
                "ok"
            ]
        )
        for session in (
            "sessa",
            "sessb",
        ):  # each wrote its own capture; A's stop left B's as it was
            with mock.patch.dict(os.environ, {"FROSTLINE_SESSION": session}):
                mine = verbs.workspace(self.root)
            self.assertEqual(mine, self.root / "out" / art.WORKSPACE / session)
            self.assertEqual(
                (mine / "tap-motion" / "tree-stop.json").read_text(), session
            )
        with mock.patch.dict(os.environ, {"FROSTLINE_SESSION": ""}):
            self.assertEqual(
                verbs.workspace(self.root).name, "_none"
            )  # not a valid session id, so no session's

    def test_outputs_from_before_sessions_are_no_session_s(self) -> None:
        """REVIEW-2008b L6: a folder at out/.code/NAME that this code did not make for session NAME (a flat output from before 0.1,
        or one a person put there later) is not that session's out/"""
        area = self.root / "out" / art.WORKSPACE
        for planted_after in (False, True):
            if planted_after:
                self.assertTrue(
                    self.call("sessb", "frame.step", count=1, output="out/x")["ok"]
                )
            name = f"legacy{int(planted_after)}"
            (area / name / "cap8b").mkdir(parents=True)
            (area / name / "cap8b" / "tree-stop.json").write_text("sessb")
            read = self.call(name, "gesture", kind="multitouch", planFile="out/cap8b")
            self.assertEqual(read["error"], "not-found")
            (moved,) = (area / "_legacy").glob(name + ".*")
            self.assertEqual(
                (moved / "cap8b" / "tree-stop.json").read_text(), "sessb"
            )  # a person still finds it
            self.assertTrue(
                self.call(name, "frame.step", count=1, output="out/cap8b")["ok"]
            )
            self.assertEqual(
                (area / name / "cap8b" / "tree-stop.json").read_text(), name
            )
            self.assertEqual(
                len(list((area / "_legacy").glob(name + ".*"))), 1
            )  # the session's own area stays

    def test_a_call_publishes_only_what_it_wrote(self) -> None:
        saved = self.call("sessa", "frame.step", count=1, output="out/acap")
        self.assertEqual(len(saved["artifacts"]), 1)
        with mock.patch.dict(os.environ, {"FROSTLINE_SESSION": "sessa"}):
            (verbs.workspace(self.root) / "acap" / "flow.yaml").write_text(
                "appId: x\n---\n- launchApp\n"
            )
        flowed = self.call(
            "sessa", "test.flow", file="out/acap/flow.yaml", output="out/acap"
        )
        self.assertTrue(flowed["ok"])
        self.assertNotIn(
            "artifacts", flowed
        )  # the flow wrote nothing: the folder it named is not published again
        listed = art.list_artifacts(self.root, session="sessa")["artifacts"]
        self.assertEqual(len(listed), 1)

    def test_a_failure_names_the_caller_s_files_not_the_host_path(self) -> None:
        reply = self.call(
            "sessa", "gesture", kind="multitouch", planFile="out/tap-motion/nothing"
        )
        self.assertEqual(reply["error"], "not-found")
        self.assertNotIn(str(self.root), json.dumps(reply))
        self.assertIn("out/tap-motion/nothing/tree-stop.json", reply["message"])


if __name__ == "__main__":
    unittest.main()
