"""d.wait({for}) is `frostline wait --for` (root 12-14): fl.d.ts declares the host conditions the core knows, and the prelude never
turns a for into a label wait. The guest semantics (the CLI's words, timeouts, refusals) are Go tests:
canon/go/codemode/run/guest_waitfor_linux_test.go.
Run: python3 -m unittest canon/stack/tools/tests/test_codemode_wait_for.py"""

import json
import re
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent
CANON = TOOLS.parents[1]
CONDITIONS = (
    "first-ui",
    "ready",
    "device-gone",
    "cache-ready",
    "background-idle",
    "quiet",
)


class WaitForDeclared(unittest.TestCase):
    def test_fl_d_ts_declares_the_conditions_the_core_knows(self) -> None:
        types = (TOOLS / "fl.d.ts").read_text(encoding="utf-8")
        self.assertIn(
            "type WaitCondition = " + " | ".join(f'"{c}"' for c in CONDITIONS) + ";",
            types,
        )
        self.assertIn(
            "| { for: WaitFor; hold?: number; timeout?: number }): FrostlineWait;",
            types,
        )
        core = (CANON / "go/domain/waitcond/waitcond.go").read_text(encoding="utf-8")
        listed = re.search(r"var Conditions = \[\]string\{([^}]*)\}", core)
        assert listed is not None
        self.assertEqual(
            json.loads("[" + listed.group(1) + "]"), [*CONDITIONS, "run-done", "file"]
        )
        self.assertNotIn(
            'alias(path, args, "for", "label")',
            (TOOLS / "prelude.js").read_text(encoding="utf-8"),
        )


if __name__ == "__main__":
    unittest.main()
