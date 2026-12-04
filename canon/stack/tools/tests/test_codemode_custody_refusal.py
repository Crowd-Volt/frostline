"""The core's custody refusal (a device another agent session owns) reaches the script as said, for the lifecycle ops whose other
failures the broker words itself (PRIVATE_FAILURE_OPS)."""

import sys
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import frostline_run as RUN  # noqa: E402

REFUSAL = {
    "ok": False,
    "error": "permission",
    "refused_by": "custody",
    "message": "device a-sessb belongs to agent session sessb and this run is agent session sessa's: a Code Mode run acts only on its own session's devices",
    "next": 'use d for your own device, or d.on("NAME") with a device no other agent session owns',
}


class Client:
    """a fake frostline client that answers every verb with one reply"""

    def __init__(self, reply: dict[str, Any]) -> None:
        self.reply = reply

    def __call__(self, argv: list[str], run_id: str, **_: object) -> dict[str, Any]:
        return {**self.reply, "cmd": argv[3]}


class CustodyRefusalIsShownAsSaid(unittest.TestCase):
    def call(self, reply: dict[str, Any], path: str) -> dict[str, Any]:
        broker = RUN.Broker(
            Client(reply), run_id="r-custody", device="a-sessa", journal=False
        )
        return broker.handle(
            {"op": "device", "args": {"path": path, "options": {}, "device": "a-sessb"}}
        )

    def test_status_and_down_show_the_core_s_words(self) -> None:
        for path in ("status", "down"):
            with self.subTest(path=path):
                got = self.call(REFUSAL, path)
                self.assertEqual(
                    (got["ok"], got["error"], got["refused_by"]),
                    (False, "permission", "custody"),
                    got,
                )
                self.assertEqual(got["message"], REFUSAL["message"])
                self.assertIn("d.on", got.get("next", ""))

    def test_any_other_permission_failure_keeps_the_broker_s_words(self) -> None:
        other = {
            "ok": False,
            "error": "permission",
            "message": "/var/lib/frostline/x: permission denied",
        }
        got = self.call(other, "status")
        self.assertNotIn("/var/lib", got["message"])
        self.assertNotIn("refused_by", got)

    def test_an_unprintable_or_long_custody_message_is_not_shown(self) -> None:
        for message in ("a\x1b[31mb", "x" * 401):
            got = self.call({**REFUSAL, "message": message}, "status")
            self.assertNotEqual(got["message"], message)


if __name__ == "__main__":
    unittest.main()
