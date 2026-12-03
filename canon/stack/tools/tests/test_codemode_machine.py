"""What a forward carries is on the agent's machine, so net forward (and rn up) are MCP tools its front runs (agent-ax r3 F2).
A script on the box cannot carry it: d.net.forward is declared, found by search, and says which tool to call.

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
        for call, tool in (
            ("d.net.forward({port: 8081})", "net"),
            ("d.rn.up({app: 'A'})", "rn"),
            ("d.rn.reload()", "rn"),
        ):
            with self.subTest(call=call):
                device = Device()
                code, out, _ = bridge.run_guest(
                    f"try {{ {call} }} catch (e) {{ return {{code: e.code, text: e.message, type: e.constructor.name}} }}",
                    device,
                )
                self.assertEqual(code, 0, out)
                said = json.loads(out)
                self.assertEqual(
                    said["code"], "usage"
                )  # a TypeError: the prelude refuses it, nothing is sent
                self.assertTrue(said["type"] == "TypeError", said)
                self.assertIn(
                    f"runs on your machine, not in a script: call the MCP tool {tool}",
                    said["text"],
                )
                self.assertEqual(device.verbs, [])  # nothing was sent to the box

    def test_d_net_status_asks_the_box(self) -> None:
        device = Device(
            net=lambda argv: {
                "ok": True,
                "cmd": "net",
                "address": "10.0.2.2",
                "forwards": [],
            }
        )
        code, out, _ = bridge.run_guest(
            "return {address: d.net.status().address}", device
        )
        self.assertEqual((code, json.loads(out)), (0, {"address": "10.0.2.2"}), out)
        self.assertEqual(device.verbs, ["net"])

    def test_the_catalog_declares_them(self) -> None:
        types = (HERE.parent / "fl.d.ts").read_text()
        for declared in (
            "forward(options: { port: number; to?: string; end?: boolean })",
            "status(): FrostlineNetStatus;",
        ):
            self.assertIn(declared, types)


if __name__ == "__main__":
    unittest.main()
