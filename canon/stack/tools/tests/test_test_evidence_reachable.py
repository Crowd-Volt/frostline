"""A failed member test publishes only its own readable evidence."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

os.environ.setdefault("FROSTLINE_HOME", str(Path(__file__).resolve().parents[2]))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="test-evidence-"))

import frostline_client_main as client  # noqa: E402
import frostline_report as report  # noqa: E402
import frostline_test as ft  # noqa: E402
import frostline_users as users  # noqa: E402


class TestEvidence(unittest.TestCase):
    def test_member_route_publishes_only_to_its_caller(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            alice = root / "alice"
            bob = root / "bob"
            source = root / "failed.test"
            retained = root / "retained"
            for directory in (alice, bob, source, retained):
                directory.mkdir(mode=0o700)

            (source / "summary.json").write_bytes(b'{"failed": 1}')
            (source / "junit.xml").write_bytes(b"<testsuites/>")
            (source / "test.log").write_bytes(b"failed SECRET")
            (source / "skip.txt").write_bytes(b"private bookkeeping")
            stage = alice / "test-out"
            stage.mkdir(mode=0o700)
            with (
                mock.patch.object(
                    users, "stage_roots", side_effect=lambda user: [root / user]
                ),
                mock.patch.object(users, "user_uid", return_value=os.geteuid()),
                mock.patch.object(report, "gather_secrets", return_value=["SECRET"]),
            ):
                out = users.Outputs("alice", root / "service", strict_acl=True)
                scratch = Path(out.dir(str(stage)))
                ft.publish_test_evidence(mock.Mock(), source, scratch)
                self.assertEqual(out.finish(), [])
                result = client.copy_test_evidence(
                    {
                        "ok": False,
                        "test_dir": str(source),
                        "summary": str(source / "summary.json"),
                        "evidence": str(source / "test.log"),
                        "junit": str(source / "junit.xml"),
                    },
                    stage,
                    retained,
                )
                for key in ("evidence", "summary", "junit"):
                    path = Path(result[key])
                    self.assertTrue(path.read_bytes())
                    self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                    with self.assertRaises(users.StageError):
                        users.stage_open("bob", stage / path.name, os.O_RDONLY)
                self.assertNotIn(b"SECRET", Path(result["evidence"]).read_bytes())
                self.assertFalse((retained / "skip.txt").exists())
                self.assertEqual(retained.stat().st_mode & 0o777, 0o700)

    def test_another_member_cannot_replace_a_test_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "kept.test"

            def fail(*args: object, **kwargs: object) -> ValueError:
                return ValueError(str(kwargs.get("why", args)))

            ft.prepare_evidence_run(out, "alice", False, fail)
            (out / "test.log").write_text("alice's test")
            with self.assertRaisesRegex(ValueError, "name-taken"):
                ft.prepare_evidence_run(out, "bob", True, fail)
            self.assertEqual((out / "test.log").read_text(), "alice's test")
