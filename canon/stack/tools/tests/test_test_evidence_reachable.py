"""A failed member test publishes only its own readable evidence."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

os.environ.setdefault("FROSTLINE_HOME", str(Path(__file__).resolve().parents[2]))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="test-evidence-"))

import frostline_scrub as report  # noqa: E402
import frostline_test as ft  # noqa: E402
import frostline_users as users  # noqa: E402
from owner_store_fake import owner_store  # noqa: E402


class TestEvidence(unittest.TestCase):
    def test_published_evidence_is_scrubbed_and_allowlisted(self) -> None:
        # the core's private evidence folder gets only the allowlisted files, scrubbed, owner-only (the copy-back to the
        # caller is the Go verb's)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "failed.test"
            dest = root / "evidence"
            for directory in (source, dest):
                directory.mkdir(mode=0o700)

            (source / "summary.json").write_bytes(b'{"failed": 1}')
            (source / "junit.xml").write_bytes(b"<testsuites/>")
            (source / "test.log").write_bytes(b"failed SECRET")
            (source / "skip.txt").write_bytes(b"private bookkeeping")
            with mock.patch.object(report, "gather_secrets", return_value=["SECRET"]):
                ft.publish_test_evidence(mock.Mock(), source, dest)
            self.assertEqual(
                sorted(p.name for p in dest.iterdir()),
                ["junit.xml", "summary.json", "test.log"],
            )
            for path in dest.iterdir():
                self.assertTrue(path.read_bytes())
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertNotIn(b"SECRET", (dest / "test.log").read_bytes())

    def test_another_member_cannot_replace_a_test_run(self) -> None:
        # The claim goes to the ownership store, which only records a run under a runs/ folder: without one nothing is
        # recorded and every caller is refused, the owner included.
        with tempfile.TemporaryDirectory() as tmp, owner_store():
            out = Path(tmp) / "runs" / "kept.test"
            out.parent.mkdir()

            def fail(*args: object, **kwargs: object) -> ValueError:
                return ValueError(str(kwargs.get("why", args)))

            ft.prepare_evidence_run(out, "alice", False, fail)
            self.assertEqual(users.read_owner(out), "alice")
            (out / "test.log").write_text("alice's test")
            with self.assertRaisesRegex(ValueError, "name-taken"):
                ft.prepare_evidence_run(out, "bob", True, fail)
            self.assertEqual((out / "test.log").read_text(), "alice's test")
            ft.prepare_evidence_run(out, "alice", True, fail)
            self.assertFalse((out / "test.log").exists())
            self.assertEqual(users.read_owner(out), "alice")
