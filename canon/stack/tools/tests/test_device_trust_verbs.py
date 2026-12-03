"""SURFACE-V2: `device trust CERT` and `device untrust CERT|HEX|--all` replace `trust add-root|remove-root`, and the roots are listed by
`status` (trusted_roots), not by a verb. The roots' files are the ones `up` reads (trust_roots.device_roots).
Run: python3 -m unittest canon/stack/tools/tests/test_device_trust_verbs.py"""

from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
_STATE = tempfile.TemporaryDirectory(prefix="fl-trust-")
unittest.addModuleCleanup(_STATE.cleanup)
os.environ.setdefault("FROSTLINE_STATE", _STATE.name)
import frostline_core as F  # noqa: E402
import trust_roots as TR  # noqa: E402

CASES = HERE / "tests" / "trust_subjects" / "cases.json"


class Parsing(unittest.TestCase):
    def test_the_verbs_and_their_words(self) -> None:
        trust = F.parser().parse_args(["device", "trust", "ca.pem"])
        self.assertEqual(
            (trust.cmd, trust.action, trust.certificate), ("device", "trust", "ca.pem")
        )
        untrust = F.parser().parse_args(["device", "untrust", "8ddf7ef4"])
        self.assertEqual(
            (untrust.action, untrust.certificate, untrust.all),
            ("untrust", "8ddf7ef4", False),
        )
        self.assertTrue(F.parser().parse_args(["device", "untrust", "--all"]).all)
        for old in (
            ["trust", "add-root", "ca.pem"],
            ["trust", "list"],
            ["trust", "remove-root", "8ddf7ef4"],
        ):
            with self.assertRaises(SystemExit):
                F.parser().parse_args(old)


@unittest.skipUnless(
    CASES.exists(), "tests/trust_subjects/cases.json is not in this copy"
)
class Running(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="fl-trust-run-"))
        self.addCleanup(
            lambda: __import__("shutil").rmtree(self.tmp, ignore_errors=True)
        )
        rows = json.loads(CASES.read_text())
        self.certs = []
        for i, row in enumerate(rows[:2]):
            path = self.tmp / f"root{i}.der"
            path.write_bytes(base64.b64decode(row["der"]))
            self.certs.append(path)
        patches = [
            mock.patch.object(F, "R", self.tmp / "state"),
            mock.patch.object(F, "_DEV_ARG", "d1"),
            mock.patch.object(F, "read_session", lambda: None),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.roots = TR.device_roots(self.tmp / "state", "d1")

    def run_verb(
        self, action: str, certificate: str | None = None, all: bool = False
    ) -> dict:
        return F.cmd_trust(
            Namespace(
                cmd=f"device {action}", action=action, certificate=certificate, all=all
            )
        )

    def test_trust_files_the_root_and_untrust_removes_it_by_file_or_by_hash(
        self,
    ) -> None:
        added = self.run_verb("trust", str(self.certs[0]))
        self.assertTrue(added["ok"])
        sha = added["added"]["sha256"]
        self.assertEqual([r["sha256"] for r in TR.listing(self.roots)], [sha])
        self.assertEqual(self.run_verb("untrust", sha[:8])["removed"], sha)
        self.assertEqual(TR.listing(self.roots), [])
        self.run_verb("trust", str(self.certs[0]))
        self.assertEqual(self.run_verb("untrust", str(self.certs[0]))["removed"], sha)

    def test_untrust_all_removes_every_root_and_needs_a_choice(self) -> None:
        for cert in self.certs:
            self.run_verb("trust", str(cert))
        self.assertEqual(len(TR.listing(self.roots)), 2)
        self.assertEqual(len(self.run_verb("untrust", all=True)["removed"]), 2)
        self.assertEqual(TR.listing(self.roots), [])
        for given in ({}, {"certificate": "8ddf7ef4", "all": True}):
            with self.assertRaises(Exception) as caught:
                self.run_verb("untrust", **given)  # ty: ignore[invalid-argument-type]
            self.assertEqual(getattr(caught.exception, "kind", "usage"), "usage")


if __name__ == "__main__":
    unittest.main()
