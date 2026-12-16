"""What a forward carries is on the agent's machine, so net forward (and rn up) are MCP tools its front runs (agent-ax r3 F2).
A script on the box cannot carry it: d.net.forward is declared, found by search, and says which tool to call.

The prelude's refusal and d.net.status are tested in Go (canon/go/codemode/run/guest_machine_linux_test.go,
TestGuestMachine*); this file keeps the check that the types declare them."""

import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent


class MachineMethods(unittest.TestCase):
    def test_the_catalog_declares_them(self) -> None:
        types = (TOOLS / "fl.d.ts").read_text()
        for declared in (
            "forward(options: { port: number; to?: string; end?: boolean })",
            "status(): FrostlineNetStatus;",
        ):
            self.assertIn(declared, types)


if __name__ == "__main__":
    unittest.main()
