"""`run` verifies the device is the caller's from the `devices --all` list: a reading that fails says why and is tried twice
(bench 11-24, finding 9: one 'could not verify device ownership for run', gone on retry)."""

import json
import subprocess
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import frostline_client_main as client  # noqa: E402


def answer(code: int, out: dict[str, Any] | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        returncode=code, stdout=(json.dumps(out) + "\n").encode() if out else b""
    )


class Inventory(unittest.TestCase):
    def read(
        self, *attempts: SimpleNamespace | Exception
    ) -> tuple[dict[str, Any], list[int]]:
        calls: list[int] = []

        def run(argv: list[str], **kwargs: int) -> SimpleNamespace:
            calls.append(kwargs["timeout"])
            item = attempts[len(calls) - 1]
            if isinstance(item, Exception):
                raise item
            return item

        return client.read_device_inventory(["devices"], {}, run=run), calls

    def test_a_slow_first_reading_is_tried_again(self) -> None:
        ok = {"ok": True, "devices": [{"device": "d1"}]}
        got, calls = self.read(subprocess.TimeoutExpired("devices", 10), answer(0, ok))
        self.assertEqual((got, calls), (ok, [10, 20]))

    def test_a_reading_that_keeps_failing_says_why(self) -> None:
        for attempts, why in (
            (
                (
                    subprocess.TimeoutExpired("d", 10),
                    subprocess.TimeoutExpired("d", 20),
                ),
                "devices did not answer within 20 s",
            ),
            ((answer(3), answer(3)), "devices exited 3"),
            ((answer(0), answer(0)), "devices returned no readable JSON"),
        ):
            with self.subTest(why=why):
                got, calls = self.read(*attempts)
                self.assertEqual((got, len(calls)), ({"ok": False, "why": why}, 2))

    def test_valid_json_that_is_not_an_object_is_refused_with_a_reason(self) -> None:
        """`[]` or `null` came back as the inventory and run_device died with an AttributeError (review of #1488)"""
        for text in ("[]", "null", '"x"', "3"):
            with self.subTest(text=text):
                got, calls = self.read(
                    SimpleNamespace(returncode=0, stdout=text.encode() + b"\n"),
                    SimpleNamespace(returncode=0, stdout=text.encode() + b"\n"),
                )
                self.assertEqual(
                    (got, len(calls)),
                    (
                        {
                            "ok": False,
                            "why": "devices returned JSON that is not an object",
                        },
                        2,
                    ),
                )

    def test_a_real_ownership_refusal_is_kept_and_not_retried(self) -> None:
        reads: list[int] = []

        def inventory() -> dict[str, Any]:
            reads.append(1)
            return {
                "ok": True,
                "devices": [{"device": "d-other", "owner": "someone-else"}],
            }

        with self.assertRaisesRegex(ValueError, r"run needs a device owned by"):
            client.run_device("d-other", inventory)
        self.assertEqual(len(reads), 1)

    def test_the_refusal_says_how_to_get_a_device(self) -> None:
        """friction C: a fresh member over MCP read "Use NAME" as an owner, not a device, and had no shell to start one"""
        inventory = lambda: {"ok": True, "devices": []}  # noqa: E731
        with mock.patch.object(
            client, "read_default_device", return_value="a-582c9c2a"
        ):
            with self.assertRaises(ValueError) as refused:
                client.run_device("w2c", inventory)
        message = str(refused.exception)
        self.assertIn(
            "w2c is not one. Leave the device out to use your session's device (a-582c9c2a)",
            message,
        )
        self.assertIn("frostline --device w2c up APP", message)

    def test_the_refusal_carries_the_reason(self) -> None:
        with self.assertRaisesRegex(
            ValueError,
            r"could not verify device ownership for run \(devices exited 3\)",
        ):
            client.run_device("d1", lambda: {"ok": False, "why": "devices exited 3"})


if __name__ == "__main__":
    unittest.main()
