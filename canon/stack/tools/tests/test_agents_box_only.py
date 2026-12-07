"""The shipped AGENTS.md names the same box-only commands as the Go front's own laptop help (frontdocs/help.go): an agent
on a laptop login reads one of them and the other must not leave a command out (0.1's AGENTS.md left out device trust|untrust).
Run: python3 canon/ci/pr_check.py --suite canon/stack/tools --only test_agents_box_only"""

import re
import unittest
from pathlib import Path

CANON = Path(__file__).resolve().parents[3]


def commands(sentence: str) -> set[str]:
    """`run`, `gc` ... and `x` / run, gc ... and x -> {'run', 'gc', ..., 'x'}"""
    words = re.split(r",\s*|\s+and\s+", sentence.replace("`", "").strip())
    return {w.strip() for w in words if w.strip()}


class AgentsBoxOnly(unittest.TestCase):
    def test_agents_md_box_only_list_is_the_fronts(self) -> None:
        front = re.search(
            r"^\s+- (.+?) are box-only:",
            (CANON / "go/cli/frontdocs/help.go").read_text(),
            re.M,
        )
        agents = re.search(
            r"On a laptop login, (.+?) are box-only",
            (CANON / "docs/agent/AGENTS.md").read_text(),
        )
        assert front is not None, "help.go's box-only line moved: update this test"
        assert agents is not None, "AGENTS.md's box-only line moved: update this test"
        self.assertEqual(commands(agents.group(1)), commands(front.group(1)))


if __name__ == "__main__":
    unittest.main()
