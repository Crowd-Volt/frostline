"""A met expectation says which timeout it had (agent-ax r3 F5: a saved check passed on a fast backend with the default 10 s and
failed on a slow one, and nothing in the file or the passing run said so).

The broker and prelude behaviour is tested in Go (canon/go/codemode/run/guest_expect_timeout_linux_test.go,
TestGuestExpectTimeout*); this file keeps the check that the catalog and the skill state the default."""

import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent


class ExpectTimeout(unittest.TestCase):
    def test_the_catalog_and_the_skill_state_the_default(self) -> None:
        text = (TOOLS / "verbs.json").read_text()
        self.assertIn("waits 10 s of app time by default", text)
        skill = (TOOLS.parents[1] / "docs/agent/SKILL.md").read_text()
        self.assertRegex(skill, r"d\.expect\(\{[^}]*timeout: \d+")


if __name__ == "__main__":
    unittest.main()
