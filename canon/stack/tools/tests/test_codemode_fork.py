"""d.fork() in a script (DESIGN-multidev 2a, 2c): the prelude hands back a handle on the fork, and a script's forks end with the
run: the broker sends --ends run --for-run RUN and the core downs them when the run ends. The broker keeps no list of them: its
teardown stops nothing of a fork's.

The guest is node running the real prelude against a real Broker (codemode_bridge.py)."""

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import codemode_bridge as bridge  # noqa: E402
import frostline_run as RUN  # noqa: E402
from test_codemode_failures import Device  # noqa: E402


def fork_reply(*names: str, failed: tuple[str, ...] = ()) -> dict[str, Any]:
    rows = [
        {
            "device": n,
            "ok": True,
            "up_s": 4.2,
            "landed": {"on": "first-screen", "matches_parent": True},
        }
        for n in names
    ]
    rows += [
        {"device": n, "ok": False, "error": "launch-failed", "message": "no"}
        for n in failed
    ]
    one = {"device": names[0]} if len(rows) == 1 else {}
    return {
        "ok": True,
        "cmd": "fork",
        "action": "fork",
        "parent": "d1",
        "paused_ms": 60,
        "waited_ms": 4100,
        "devices": rows,
        **one,
    }


class ForkDevice(Device):
    """a fake client that answers fork with the given devices and records every argv"""

    def __init__(self, reply: dict[str, Any]) -> None:
        super().__init__(fork=dict(reply))
        self.argvs: list[list[str]] = []

    def __call__(self, argv: list[str], run_id: str, **kw: object) -> dict[str, Any]:
        self.argvs.append(argv)
        return super().__call__(argv, run_id, **kw)


def flag(argv: list[str], name: str) -> str | None:
    for i, word in enumerate(argv):
        if word == name:
            return argv[i + 1]
        if word.startswith(name + "="):
            return word.split("=", 1)[1]
    return None


@unittest.skipUnless(bridge.NODE, "node runs the guest prelude here")
class ForkInAScript(unittest.TestCase):
    def setUp(self) -> None:
        state = self.enterContext(tempfile.TemporaryDirectory(prefix="fl-fork-"))
        self.enterContext(mock.patch.dict(os.environ, {"XDG_STATE_HOME": state}))

    def broker(
        self, cli: ForkDevice, downs: list[str], *, deadline: float | None = None
    ) -> RUN.Broker:
        def cleanup(argv: list[str], run_id: str) -> dict[str, Any]:
            downs.append(flag(argv, "--device") or "")
            return {"ok": True, "cmd": "down"}

        return RUN.Broker(
            cli,
            run_id="r-fork",
            device="d1",
            journal=False,
            cleanup_cli=cleanup,
            deadline=deadline,
        )

    def test_a_fork_is_a_device_handle_that_ends_with_the_run(self) -> None:
        cli, downs = ForkDevice(fork_reply("d1-f1")), []
        broker = self.broker(cli, downs, deadline=time.monotonic() + 150)
        code, out, _ = bridge.run_guest(
            "const f = d.fork(); f.look(); return {name: f.forked.devices[0].device, paused: f.forked.paused_ms}",
            cli,
            broker=broker,
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out), {"name": "d1-f1", "paused": 60})
        fork = next(a for a in cli.argvs if a[3] == "fork")
        self.assertEqual(
            flag(fork, "--device"), "d1"
        )  # the parent is the call's device
        self.assertEqual(
            (flag(fork, "--ends"), flag(fork, "--for-run")), ("run", "r-fork")
        )
        look = next(a for a in cli.argvs if a[3] == "look")
        self.assertEqual(
            flag(look, "--device"), "d1-f1"
        )  # the handle drives the fork, not the parent
        broker.teardown()
        self.assertEqual(downs, [])  # the core downs a run's forks, not the broker

    def test_wait_and_name_pass_through_and_a_failed_fork_throws(self) -> None:
        cli, downs = ForkDevice(fork_reply("x1")), []
        broker = self.broker(cli, downs)
        code, out, _ = bridge.run_guest(
            "return d.fork({name: 'x1', wait: 0}).forked.waited_ms", cli, broker=broker
        )
        self.assertEqual((code, json.loads(out)), (0, 4100), out)
        fork = next(a for a in cli.argvs if a[3] == "fork")
        self.assertEqual((flag(fork, "--wait"), fork[-1]), ("0", "x1"))
        failed = ForkDevice(
            {"ok": False, "cmd": "fork", "error": "busy", "message": "slots"}
        )
        code, out, broker = bridge.run_guest(
            "try { d.fork() } catch (e) { return e.code }",
            failed,
            broker=self.broker(failed, downs),
        )
        self.assertEqual((code, out.strip()), (0, "busy"), out)
        broker.teardown()
        self.assertEqual(downs, [])

    def test_a_bad_option_never_reaches_the_cli(self) -> None:
        for script in (
            "d.fork({count: 2})",
            "d.fork({minutes: 5})",
            "d.fork({ends: 'forever'})",
            "d.fork({name: '../x'})",
        ):
            with self.subTest(script=script):
                cli = ForkDevice(fork_reply("x"))
                code, out, _ = bridge.run_guest(
                    script + "; return 1", cli, broker=self.broker(cli, [])
                )
                self.assertNotEqual(code, 0, out)
                self.assertFalse([a for a in cli.argvs if a[3] == "fork"])

    def test_ends_session_is_left_to_the_session(self) -> None:
        cli, downs = ForkDevice(fork_reply("keep")), []
        broker = self.broker(cli, downs, deadline=time.monotonic() + 60)
        code, out, _ = bridge.run_guest(
            "return d.fork({name: 'keep', ends: 'session'}).forked.devices.length",
            cli,
            broker=broker,
        )
        self.assertEqual((code, json.loads(out)), (0, 1), out)
        fork = next(a for a in cli.argvs if a[3] == "fork")
        self.assertEqual(flag(fork, "--ends"), "session")
        self.assertIsNone(flag(fork, "--for-run"))
        broker.teardown()
        self.assertEqual(downs, [])


if __name__ == "__main__":
    unittest.main()
