"""A Code Mode run never reads another agent session's artifacts (the device custody rule, for records): the broker lists and
reads with the run's session (FROSTLINE_SESSION); its own and those no session owns are its; a person's shell sees them all."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import frostline_artifacts as art
import frostline_session as session


class ArtifactSessions(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(
            self.enterContext(tempfile.TemporaryDirectory(prefix="fl-art-sess-"))
        )
        self.work = self.root / "out" / art.WORKSPACE
        self.work.mkdir(parents=True)

    def publish(self, name: str, session: str) -> dict:
        source = self.work / name
        source.write_bytes(name.encode())
        return art.publish(
            self.root, source, "screenshot", "r-" + name, session=session
        )

    def test_a_handle_keeps_its_session_in_the_catalog_only(self) -> None:
        shot = self.publish("a.png", "sessa")
        self.assertNotIn("session", shot)
        stored = json.loads(
            (art.catalog(self.root) / shot["id"] / "handle.json").read_text()
        )
        self.assertEqual(stored["session"], "sessa")

    def test_a_session_never_reads_another_session_s(self) -> None:
        mine, theirs, loose = (
            self.publish("a.png", "sessa"),
            self.publish("b.png", "sessb"),
            self.publish("c.png", ""),
        )
        listed = {
            row["id"]
            for row in art.list_artifacts(self.root, session="sessa")["artifacts"]
        }
        self.assertEqual(listed, {mine["id"], loose["id"]})  # its own, and no session's
        self.assertEqual(
            art.read_artifact(self.root, mine["id"], session="sessa")["data_b64"],
            "YS5wbmc=",
        )
        self.assertEqual(
            art.read_artifact(self.root, loose["id"], session="sessa")["artifact"],
            loose,
        )
        for reader in ("sessa", ""):
            with self.assertRaises(art.ArtifactError) as refused:
                art.read_artifact(self.root, theirs["id"], session=reader)
            self.assertEqual(refused.exception.code, "permission")
            self.assertIn(
                "an agent reads only its own session's",
                str(refused.exception),
            )
        self.assertEqual(
            {
                row["id"]
                for row in art.list_artifacts(self.root, session="")["artifacts"]
            },
            {loose["id"]},
        )
        everyone = {row["id"] for row in art.list_artifacts(self.root)["artifacts"]}
        self.assertEqual(everyone, {mine["id"], theirs["id"], loose["id"]})
        self.assertEqual(
            art.read_artifact(self.root, theirs["id"])["artifact"]["id"], theirs["id"]
        )

    def test_a_handle_written_before_sessions_is_no_session_s(self) -> None:
        self.publish("theirs.png", "sessb")
        old = self.publish("old.png", "")
        path = art.catalog(self.root) / old["id"] / "handle.json"
        stored = json.loads(path.read_text())
        del stored["session"]
        path.write_text(json.dumps(stored))
        self.assertEqual(
            [
                row["id"]
                for row in art.list_artifacts(self.root, session="")["artifacts"]
            ],
            [old["id"]],
        )
        self.assertEqual(
            [
                row["id"]
                for row in art.list_artifacts(self.root, session="sessa")["artifacts"]
            ],
            [old["id"]],
        )

    def test_the_broker_s_session_is_the_checked_env(self) -> None:
        for value, want in (("sessa", "sessa"), ("", ""), ("../x", ""), ("a" * 15, "")):
            with mock.patch.dict(os.environ, {"FROSTLINE_SESSION": value}):
                self.assertEqual(session.run_session(), want, value)


if __name__ == "__main__":
    unittest.main()
