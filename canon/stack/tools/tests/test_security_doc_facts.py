"""SECURITY.md states facts the code decides: the runtime manifest's counts are the pinned core.json's, and every system account
the installer creates is named. Both were wrong in 0.1's draft (727,863 entries; "there is no Frostline service user" beside
the installer's `frostline-extract`).
Run: python3 canon/ci/pr_check.py --suite canon/stack/tools --only test_security_doc_facts"""

import json
import re
import unittest
from pathlib import Path

CANON = Path(__file__).resolve().parents[3]
REPO = CANON.parent


class SecurityDocFacts(unittest.TestCase):
    def setUp(self) -> None:
        self.doc = (REPO / "SECURITY.md").read_text()

    def test_runtime_counts_are_the_pinned_manifests(self) -> None:
        def find(node: object) -> dict | None:
            if isinstance(node, dict):
                if {"entries", "files", "runtime_build"} <= node.keys():
                    return node
                return next(filter(None, (find(v) for v in node.values())), None)
            if isinstance(node, list):
                return next(filter(None, (find(v) for v in node)), None)
            return None

        pinned = find(json.loads((CANON / "stack/core.json").read_text()))
        assert pinned is not None, "core.json holds no runtime manifest record"
        self.assertIn(f"{pinned['files']:,} extracted files", self.doc)
        self.assertIn(f"({pinned['entries']:,} manifest entries)", self.doc)

    def test_every_account_the_installer_creates_is_named(self) -> None:
        installer = (CANON / "stack/kit/install.sh").read_text()
        accounts = set(
            re.findall(
                r"^\s*doit \"[^\"]*\" extract_account ([a-z][a-z0-9-]*)",
                installer,
                re.M,
            )
        )
        self.assertTrue(
            accounts, "the installer's extract_account call moved: update this test"
        )
        for name in sorted(accounts):
            with self.subTest(account=name):
                self.assertIn(f"`{name}`", self.doc)
                self.assertIn(f"`{name}`", (REPO / "docs" / "install.md").read_text())


if __name__ == "__main__":
    unittest.main()
