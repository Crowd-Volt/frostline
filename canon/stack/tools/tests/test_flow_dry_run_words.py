"""What a person reads after `frostline test flow FILE --dry-run`: that the file was read and nothing ran, never that it passed."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_human as H  # noqa: E402
import frostline_ui as U  # noqa: E402


class DryRun(unittest.TestCase):
    def said(self, **more: object) -> str:
        answer = {"ok": True, "file": "/a/login.yaml", "steps": 7, "dry_run": True}
        ui = U.UI(json_out=False)
        return "\n".join(H.r_flow(ui, {**answer, **more}, None))

    def test_nothing_passed(self) -> None:
        self.assertEqual(
            self.said(), "login.yaml can be read: 7 steps. Nothing was run."
        )

    def test_what_it_needs_and_what_will_go_wrong(self) -> None:
        said = self.said(
            steps=1, files=3, variables=["CITY", "WHO"], warning="step 1 fails"
        )
        self.assertIn("can be read: 1 step in 3 files. Nothing was run.", said)
        self.assertIn("CITY, WHO", said)
        self.assertIn("step 1 fails", said)

    def test_a_run_passed_as_before(self) -> None:
        said = self.said(dry_run=False, passed=7, flow_s=2.5, output="/o")
        self.assertIn("login.yaml passed: 7 steps in 2.5 s", said)
        self.assertIn("/o", said)


if __name__ == "__main__":
    unittest.main()
