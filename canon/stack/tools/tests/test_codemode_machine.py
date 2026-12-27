"""What a forward carries is on the agent's machine, so net forward (and rn up) are MCP tools its front runs (agent-ax r3 F2).
A script on the box cannot carry it: d.net.forward is omitted from fl.d.ts so agents never think it is callable in a script,
while the prelude still refuses it with the MCP tool name if guessed blindly.

The prelude's refusal and d.net.status are tested in Go (canon/go/codemode/run/guest_machine_linux_test.go,
TestGuestMachine*); this file keeps the check that fl.d.ts omits d.net.forward and declares d.net.status."""

import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent


class MachineMethods(unittest.TestCase):
    def test_the_catalog_omits_machine_only_forward_from_script_types(self) -> None:
        types = (TOOLS / "fl.d.ts").read_text()
        self.assertNotIn("forward(", types)
        self.assertIn("status(): FrostlineNetStatus;", types)


if __name__ == "__main__":
    unittest.main()
