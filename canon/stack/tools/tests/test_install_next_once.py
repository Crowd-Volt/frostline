"""onboarding 12-16: install.sh prints the next steps once, at its end. The store build and `frostline setup` it runs keep their own
`Next:` lines (and a raw JSON answer) in the install log when they succeed; a step that FAILS still shows its own Next (its
specific fix) before the installer's generic one. Runs the installer's own hints_to_log and held_next with a fake step."""

import re
import subprocess
import tempfile
import unittest
from pathlib import Path

INSTALL = Path(__file__).resolve().parents[2] / "kit/install.sh"

# what a setup prints on stdout in human mode: its result, or frostline_human.failure's lines
DONE = r"""printf '%s\n' '' '✓ iOS 26.5 is ready  (2m)' '' '  Next:  frostline up settings' \
  '  Hint:  for your own simulator build give its path' '{"ok": true, "store": "/var/lib/frostline-store"}'"""
FAILED = r"""printf '%s\n' '✗ Not enough free disk for the runtime.' '  Next:  frostline setup' '  Hint:  free 9 GB under /var/lib first'; exit 3"""


def functions() -> str:
    t = INSTALL.read_text()
    m = re.search(r"^hints_to_log\(\) \{.*?^held_next\(\) \{[^\n]*\n", t, re.S | re.M)
    assert m, "hints_to_log and held_next not found"
    return m.group(0)


class NextOnce(unittest.TestCase):
    def step(self, body: str) -> tuple[str, str, int]:
        """the installer's failure-branch shape around a fake step: (terminal, log, rc)"""
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "install.log"
            log.write_text("earlier line\n")
            work = Path(d) / "work"
            work.mkdir()
            script = (
                "set -euo pipefail\n"
                f"WORK={work}; exec {{LOGFD}}>>{log}\n"
                + functions()
                + f"step() {{ {body}; }}\n"
                + "if ! step | hints_to_log; then held_next; printf '\\n  Next: fix the problem above\\n'; exit 1; fi\n"
                + "echo DONE\n"
            )
            p = subprocess.run(
                ["bash", "-c", script], capture_output=True, text=True, timeout=60
            )
            return p.stdout, log.read_text(), p.returncode

    def test_a_succeeding_step_keeps_its_next_and_json_in_the_log(self) -> None:
        out, log, rc = self.step(DONE)
        self.assertEqual(rc, 0, out)
        self.assertIn("✓ iOS 26.5 is ready", out)
        self.assertNotIn("Next:", out)
        self.assertNotIn("frostline up settings", out)
        self.assertNotIn("Hint:", out)
        self.assertNotIn('{"ok"', out)
        self.assertTrue(
            log.startswith("earlier line\n"), "the log is appended to, never truncated"
        )
        self.assertIn("  Next:  frostline up settings\n  Hint:  for your own", log)
        self.assertIn('{"ok": true, "store"', log)

    def test_a_failing_step_still_shows_its_own_next_before_the_installers(
        self,
    ) -> None:
        out, log, rc = self.step(FAILED)
        self.assertEqual(rc, 1, out)
        own = out.find("  Next:  frostline setup\n  Hint:  free 9 GB under /var/lib")
        self.assertGreaterEqual(own, 0, out)
        self.assertGreater(out.find("Next: fix the problem above"), own)
        self.assertIn("free 9 GB", log)

    def test_the_installer_prints_held_next_in_both_failure_branches(self) -> None:
        t = INSTALL.read_text()
        build = t.index("| hints_to_log; then\n      held_next; printf")
        setup = t.index("if ! setup_ok; then\n    held_next;")
        self.assertLess(build, setup)


if __name__ == "__main__":
    unittest.main()
