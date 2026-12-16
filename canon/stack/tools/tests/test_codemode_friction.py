"""Code Mode friction pass (root 11-25, from the DJ agent on 4.37.19): the docs say d.wait is the one way to wait.
The guest-side friction items run in Go: canon/go/codemode/run/guest_friction_linux_test.go.
Run: python3 -m unittest canon/stack/tools/tests/test_codemode_friction.py"""

import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import frostline_code_mode as CODE  # noqa: E402

TOOLS = HERE.parent
CANON = TOOLS.parents[1]


class Friction2ClockAndTimers(unittest.TestCase):
    """root 11-25 (correction): d.wait is the one way to wait (label, still, predicate, {ms}); timers throw with the d.wait to use"""

    def test_friction_2_the_docs_say_d_wait_is_the_one_way_to_wait(self) -> None:
        surface = CODE.surface()
        self.assertNotIn("sleep", surface["methods"])
        self.assertNotIn("until", surface["methods"])
        wait = surface["methods"]["wait"]["description"]
        self.assertTrue(wait.startswith("To wait for anything, use d.wait."))
        self.assertIn("d.wait(() => cond, {timeout, every})", wait)
        self.assertIn(
            "d.wait({ms: N}), last resort; prefer a label or a predicate", wait
        )
        time_rule = next(
            rule for rule in surface["conventions"] if rule.startswith("Time.")
        )
        self.assertIn("advance by themselves", time_rule)
        self.assertIn(
            "There are no timers: each d.* call blocks until the device answers, so a script runs top to bottom",
            time_rule,
        )
        types = (TOOLS / "fl.d.ts").read_text()
        self.assertIn(
            "  wait(predicate: () => unknown, options?: { timeout?: number; every?: number }): FrostlineWait;",
            types,
        )
        self.assertIn(
            "| { ms: number } | { for: WaitFor; hold?: number; timeout?: number }): FrostlineWait;",
            types,
        )
        skill = (CANON / "docs/agent/SKILL.md").read_text()
        self.assertIn(
            "To wait for anything, use d.wait. There are no timers: each d.* call blocks until the device answers, "
            "so a script runs top to bottom.",
            skill,
        )
        for form in (
            '`d.wait("Home")`',
            "`d.wait({still: true})`",
            "`d.wait(() => cond, {timeout, every})`",
            "`d.wait({ms: 500})`",
        ):
            self.assertIn(form, skill)


if __name__ == "__main__":
    unittest.main()
