"""REVIEW-goru-jail probes for finding 2 (d.on(NAME) and the pin).

P1: a token pinned to a member's namespaced device (u1000-lap1) runs d.on("lap1").*. The core's authz.MemberDevice keeps a plain
NAME when the owner store has an owner for it, so when the member also owns a plain "lap1" the core would act on a device the
token is not pinned to. The broker must check the pin against, and send, the name the core acts on.
P2: every scoped call sends the CLI a device the token holds.
"""

import contextlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(
    os.environ.get("FROSTLINE_TOOLS") or Path(__file__).resolve().parent.parent
)
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))

import frostline_run as RUN  # noqa: E402
import frostline_run_policy as AUTH  # noqa: E402
import frostline_users as USERS  # noqa: E402

MEMBER, UID = "sam", 1000
PINNED = (
    "u1000-lap1"  # the device the token holds (mapped name, as the front stores it)
)


def core_mapping(name: str) -> str:
    """what the core does with --device NAME for MEMBER (authz.MemberDevice): the owner store says MEMBER owns a plain
    device called lap1 (a pre-namespace device, or one an admin assigned)"""
    owned_plain = {"lap1": MEMBER}
    with mock.patch.object(
        USERS, "read_owner", side_effect=lambda d: owned_plain.get(Path(d).name)
    ):
        return (
            USERS.member_device(MEMBER, name, Path("/var/lib/frostline/devices"))
            or name
        )


class PinnedDOn(unittest.TestCase):
    def setUp(self) -> None:
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        stack.enter_context(
            mock.patch.dict(
                os.environ,
                {
                    "XDG_STATE_HOME": td.name,
                    "FROSTLINE_SERVE_SPOOL": td.name + "/spool",
                    "FROSTLINE_SERVE_HOME": td.name + "/conf",
                },
            )
        )
        stack.enter_context(mock.patch.object(USERS, "multi_user", return_value=True))
        stack.enter_context(mock.patch.object(USERS, "is_admin", return_value=False))
        stack.enter_context(
            mock.patch.object(
                USERS,
                "own_devices",
                return_value=[MEMBER] + [f"{MEMBER}-{k}" for k in range(2, 17)],
            )
        )
        stack.enter_context(mock.patch.object(USERS, "tool_device", return_value=None))
        stack.enter_context(mock.patch.object(USERS, "reserved_by", return_value=[]))
        stack.enter_context(mock.patch.object(USERS, "user_uid", return_value=UID))
        stack.enter_context(
            mock.patch("pwd.getpwuid", return_value=mock.Mock(pw_name=MEMBER))
        )
        stack.enter_context(
            mock.patch.object(
                AUTH, "room", side_effect=lambda *a, **k: contextlib.nullcontext()
            )
        )
        self.sent: list[list[str]] = []

        def cli(argv: list[str], _run_id: str, **_kw: object) -> dict:
            self.sent.append(list(argv))
            return {
                "ok": True,
                "cmd": argv[3] if len(argv) > 3 else "x",
                "source": "js",
                "cursor": "0:0:0",
                "lines": [],
                "truncated": False,
            }

        self.broker = RUN.Broker(
            cli,
            run_id="rvgoru",
            device=PINNED,
            journal=False,
            token_policy={
                "scopes": ["drive"],
                "devices": [PINNED],
                "name": "ci",
                "hash": "f" * 64,
            },
        )

    def devices_sent(self) -> list[str]:
        out = []
        for argv in self.sent:
            if "--device" in argv:
                out.append(argv[argv.index("--device") + 1])
        return out

    def test_p1_d_on_reaches_only_the_pinned_device(self) -> None:
        self.broker.handle(
            {
                "op": "device",
                "args": {"path": "logs", "options": {"tail": 5}, "device": "lap1"},
            }
        )
        reached = [core_mapping(name) for name in self.devices_sent()]
        self.assertTrue(
            all(device == PINNED for device in reached),
            f"a pinned token reached {reached} (CLI got {self.devices_sent()}); pinned to {PINNED}",
        )

    def test_p2_run_device_calls_name_the_pinned_device(self) -> None:
        self.broker.handle(
            {"op": "device", "args": {"path": "logs", "options": {"tail": 5}}}
        )
        self.assertEqual([core_mapping(name) for name in self.devices_sent()], [PINNED])


if __name__ == "__main__":
    unittest.main()
