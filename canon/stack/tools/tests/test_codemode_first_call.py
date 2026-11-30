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
import frostline_core as F  # noqa: E402
import frostline_users as users  # noqa: E402
from test_codemode_failures import Device  # noqa: E402

NOT_STARTED = "device a-1bbcf130 has no app running yet: start one first"


class FirstCallClass(unittest.TestCase):
    def test_a_device_nobody_started_is_no_session_not_permission(self) -> None:
        self.assertEqual(users.denial_kind(NOT_STARTED), "no-session")
        for private in (
            "Device d1 is private to its owner.",
            "a code-mode run reaches only a device its member owns",
            None,
        ):
            self.assertEqual(users.denial_kind(private), "permission")

    def test_the_refusal_the_core_prints_carries_the_class_and_its_exit(self) -> None:
        for text, kind, exit_code in (
            (NOT_STARTED, "no-session", 3),
            ("Device d1 is private to its owner.", "permission", 2),
        ):
            emitted: list[dict] = []
            with (
                self.subTest(kind=kind),
                mock.patch.object(F, "emit", side_effect=emitted.append),
                self.assertRaises(SystemExit) as stop,
            ):
                F._refuse("look", (text, "frostline up APP"))
            self.assertEqual(stop.exception.code, exit_code)
            self.assertEqual(emitted[0]["error"], kind)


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
        self.assertIn("frostline add APP.app --name MotionProbe", said["next"])

    def test_a_refused_call_the_script_did_not_catch_is_a_usage_error_not_other(
        self,
    ) -> None:
        for script in (
            "d.device.rotate()",
            "d.net.probe(7)",
            "d.motion.stop({nope: 1})",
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
