"""The first call on a fresh device, an app that is not added, and a refused call the script did not catch (agent-ax r3 F4 and the
`other` error class): each answers a class an agent can act on, not `permission` or a generic script error.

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
class InTheScript(unittest.TestCase):
    def setUp(self) -> None:
        state = self.enterContext(tempfile.TemporaryDirectory(prefix="fl-first-"))
        self.enterContext(mock.patch.dict(os.environ, {"XDG_STATE_HOME": state}))

    def test_up_of_an_app_that_is_not_added_names_the_app_and_what_is(self) -> None:
        missing = {
            "ok": False,
            "cmd": "up",
            "error": "not-found",
            "message": "no app called 'MotionProbe'",
            "apps": ["TaskBoard", "alice/Bark", "bob/Pantry", "evil/../x/y"],
        }
        code, out, _ = bridge.run_guest(
            "try { d.up({app: 'MotionProbe'}) } catch (e) { return {code: e.code, text: e.message, next: e.next} }",
            Device(up=missing),
        )
        self.assertEqual(code, 0, out)
        said = json.loads(out)
        self.assertEqual(said["code"], "not-found")
        self.assertIn(
            "no app called 'MotionProbe' is added. Added: TaskBoard, alice/Bark, bob/Pantry",
            said["text"],
        )
        self.assertIn("frostline app add APP.app --name MotionProbe", said["next"])

    def test_a_refused_call_the_script_did_not_catch_is_a_usage_error_not_other(
        self,
    ) -> None:
        for script in (
            "d.device.rotate()",
            "d.net.probe(7)",
            "d.record({nope: 1, during: () => {}})",
        ):
            with self.subTest(script=script):
                code, out, broker = bridge.run_guest(script, Device())
                self.assertNotEqual(code, 0, out)
                self.assertEqual((broker.uncaught or {})["kind"], "usage")

    def test_a_script_bug_stays_a_script_error(self) -> None:
        code, out, broker = bridge.run_guest("return nothingHere.length", Device())
        self.assertNotEqual(code, 0, out)
        self.assertEqual((broker.uncaught or {})["kind"], "other")


if __name__ == "__main__":
    unittest.main()
