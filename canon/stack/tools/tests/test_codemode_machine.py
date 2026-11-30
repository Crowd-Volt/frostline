"""What a forward carries is on the agent's machine, so forward (and rn up) are MCP tools its front runs (agent-ax r3 F2).
A script on the box cannot carry it: d.forward.start is declared, found by search, and says which tool to call.

The guest is node running the real prelude against a real Broker (codemode_bridge.py)."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import codemode_bridge as bridge  # noqa: E402
from test_codemode_failures import Device  # noqa: E402


@unittest.skipUnless(bridge.NODE, "node runs the guest prelude here")
class MachineMethods(unittest.TestCase):
    def setUp(self) -> None:
        state = self.enterContext(tempfile.TemporaryDirectory(prefix="fl-machine-"))
        self.enterContext(mock.patch.dict(os.environ, {"XDG_STATE_HOME": state}))

    def test_a_script_is_told_which_tool_runs_on_the_machine(self) -> None:
        for call, tool in (("d.forward.start({port: 8081})", "forward"),):
            with self.subTest(call=call):
                device = Device()
                code, out, _ = bridge.run_guest(
                    f"try {{ {call} }} catch (e) {{ return {{code: e.code, text: e.message}} }}",
                    device,
                )
                self.assertEqual(code, 0, out)
                said = json.loads(out)
                self.assertEqual(said["code"], "unsupported")
                self.assertIn(
                    f"runs on your machine, not in a script: call the MCP tool {tool}",
                    said["text"],
                )
                self.assertEqual(device.verbs, [])  # nothing was sent to the box

    def test_d_forward_address_asks_the_box(self) -> None:
        device = Device(
            forward=lambda argv: {"ok": True, "cmd": "forward", "address": "10.0.2.2"}
        )
        code, out, _ = bridge.run_guest(
            "return {address: d.forward.address().address}", device
        )
        self.assertEqual((code, json.loads(out)), (0, {"address": "10.0.2.2"}), out)
        self.assertEqual(device.verbs, ["forward"])

    def test_the_catalog_declares_them(self) -> None:
        types = (HERE.parent / "fl.d.ts").read_text()
        for declared in (
            "start(options: { port: number; to?: string })",
            "address(): FrostlineResult;",
        ):
            self.assertIn(declared, types)


if __name__ == "__main__":
    unittest.main()
