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
