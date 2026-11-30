"""A met expectation says which timeout it had (agent-ax r3 F5: a saved check passed on a fast backend with the default 10 s and
failed on a slow one, and nothing in the file or the passing run said so).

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


def met(waited_ms: int) -> dict:
    return {
        "met": ["visible 'Home'"],
        "step": "step",
        "waited_app_ms": waited_ms,
    }


@unittest.skipUnless(bridge.NODE, "node runs the guest prelude here")
class ExpectTimeout(unittest.TestCase):
    def setUp(self) -> None:
        state = self.enterContext(tempfile.TemporaryDirectory(prefix="fl-expect-"))
        self.enterContext(mock.patch.dict(os.environ, {"XDG_STATE_HOME": state}))

    def tap(self, expect: str, waited_ms: int) -> dict:
        device = Device(
            **{
                "tap-label": {
                    "ok": True,
                    "cmd": "tap-label",
                    "expect": met(waited_ms),
                }
            }
        )
        code, out, _ = bridge.run_guest(
            f'return d.tap("Sign in", {{expect: {{visible: "Home"{expect}}}}}).expect',
            device,
        )
        self.assertEqual(code, 0, out)
        return json.loads(out)

    def test_the_default_is_named_in_the_reply(self) -> None:
        answer = self.tap("", 400)
        self.assertEqual(answer["timeout_s"], 10.0)
        self.assertTrue(answer["timeout_default"])
        self.assertNotIn("slow", answer)

    def test_a_timeout_the_script_set_is_reported_and_is_not_a_default(self) -> None:
        answer = self.tap(", timeout: 20", 400)
        self.assertEqual(answer["timeout_s"], 20.0)
        self.assertNotIn("timeout_default", answer)

    def test_a_pass_after_more_than_half_the_timeout_says_it_was_slow(self) -> None:
        self.assertEqual(
            self.tap("", 7900)["slow"], {"waited_s": 7.9, "timeout_s": 10.0}
        )
        self.assertEqual(
            self.tap(", timeout: 20", 12000)["slow"],
            {"waited_s": 12.0, "timeout_s": 20.0},
        )
        self.assertNotIn("slow", self.tap(", timeout: 20", 9000))

    def test_d_expect_says_it_too(self) -> None:
        device = Device(expect={"ok": True, "cmd": "expect", **met(6000)})
        code, out, _ = bridge.run_guest('return d.expect({visible: "Home"})', device)
        self.assertEqual(code, 0, out)
        answer = json.loads(out)
        self.assertEqual(
            (answer["timeout_s"], answer["timeout_default"], answer["slow"]),
            (10.0, True, {"waited_s": 6.0, "timeout_s": 10.0}),
        )

    def test_the_catalog_and_the_skill_state_the_default(self) -> None:
        tools = HERE.parent
        text = (tools / "verbs.json").read_text()
        self.assertIn("waits 10 s of app time by default", text)
        skill = (tools.parents[1] / "docs/agent/SKILL.md").read_text()
        self.assertRegex(skill, r"d\.expect\(\{[^}]*timeout: \d+")


if __name__ == "__main__":
    unittest.main()
