"""A member's several devices (root 11-25): d.on(NAME) in code mode, NAME in the member's own namespace, a per-member cap.
Run: python3 -m unittest canon/stack/tools/tests/test_member_devices.py"""

import argparse
import importlib.util
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any
from unittest import mock

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(HERE))

import codemode_bridge as bridge  # noqa: E402
import frostline_client_main as client  # noqa: E402
import frostline_run as RUN  # noqa: E402
import frostline_users as USERS  # noqa: E402
from owner_store_fake import owner_store  # noqa: E402

UIDS = {"bob": 1001, "alice": 1002, "root-ish": 1003}


def members(*admins: str) -> list[Any]:
    """two ordinary members, bob (1001) and alice (1002), and the given admins"""
    return [
        mock.patch.object(USERS, "user_uid", side_effect=lambda user: UIDS.get(user)),
        mock.patch.object(
            USERS, "is_admin", side_effect=lambda user: user is None or user in admins
        ),
        mock.patch.object(USERS, "members", return_value=sorted(UIDS)),
        mock.patch.object(
            USERS,
            "tool_device",
            side_effect=lambda user: f"flb-u{UIDS[user]}" if user in UIDS else None,
        ),
    ]


class Namespaces(unittest.TestCase):
    def setUp(self) -> None:
        for patch in members("root-ish"):
            patch.start()
            self.addCleanup(patch.stop)
        self.owners = self.enterContext(owner_store())
        self.devices = (
            Path(self.enterContext(tempfile.TemporaryDirectory(prefix="fl-md-")))
            / "devices"
        )
        self.devices.mkdir()

    def test_two_members_names_never_collide(self) -> None:
        self.assertEqual(USERS.member_device("bob", "a", self.devices), "u1001-a")
        self.assertEqual(USERS.member_device("alice", "a", self.devices), "u1002-a")
        # another member's own device keeps its name, so the owner check refuses it as theirs
        self.assertEqual(USERS.member_device("bob", "alice", self.devices), "alice")
        self.assertEqual(
            USERS.member_device("bob", "u1002-a", self.devices), "u1001-u1002-a"
        )

    def test_a_members_own_names_stay_and_admins_keep_plain_names(self) -> None:
        for name in (
            "bob",
            "bob-2",
            "a-1f2e3d",
            "flb-u1001",
            "u1001-a",
            "auto",
            "",
            None,
            "d15",
            "bgcache",
        ):
            self.assertEqual(USERS.member_device("bob", name, self.devices), name)
        owned = self.devices / "legacy1"
        owned.mkdir()
        self.owners.claim(owned, "bob")
        self.assertEqual(USERS.member_device("bob", "legacy1", self.devices), "legacy1")
        self.assertEqual(USERS.member_device("root-ish", "a", self.devices), "a")
        self.assertEqual(USERS.member_device(None, "a", self.devices), "a")

    def test_a_name_too_long_once_prefixed_is_refused_and_a_bad_name_is_left_to_the_usage_check(
        self,
    ) -> None:
        with self.assertRaisesRegex(
            ValueError,
            r"device abcdefghijk is too long: on a shared box your device names are at most 10",
        ):
            USERS.member_device("bob", "abcdefghijk", self.devices)
        self.assertEqual(USERS.member_device("bob", "../x", self.devices), "../x")

    def test_an_account_name_never_looks_like_a_namespace(self) -> None:
        self.assertEqual(USERS.fold("u1001"), "u-u1001")
        self.assertEqual(USERS.fold("u1001-x"), "u-u1001-x")
        self.assertEqual(USERS.fold("u10a"), "u10a")

    def test_a_member_starts_only_their_own_namespace_and_another_members_device_is_refused(
        self,
    ) -> None:
        self.assertTrue(USERS.may_start("bob", "u1001-a", self.devices / "u1001-a"))
        self.assertFalse(USERS.may_start("bob", "u1002-a", self.devices / "u1002-a"))
        theirs = self.devices / "u1002-a"
        theirs.mkdir()
        self.owners.claim(theirs, "alice")
        refused = USERS.device_check("tap", "u1002-a", theirs, "bob", True, False)
        self.assertIsNotNone(refused)
        assert refused is not None
        self.assertIn("it belongs to alice", refused[0])
        self.assertIsNone(
            USERS.device_check("tap", "u1002-a", theirs, "alice", True, False)
        )

    def test_names_are_shown_without_the_prefix_to_their_owner(self) -> None:
        self.assertEqual(USERS.shown_device("bob", "u1001-a"), "a")
        self.assertEqual(USERS.shown_device("alice", "u1001-a"), "u1001-a")
        self.assertEqual(USERS.shown_device("bob", "bob-2"), "bob-2")


class Cap(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        state = tempfile.mkdtemp(prefix="fl-md-state-")
        cls.addClassCleanup(shutil.rmtree, state, True)
        os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
        os.environ.setdefault("FROSTLINE_STATE", state)
        spec = importlib.util.spec_from_file_location(
            "fl_member_cap", TOOLS / "frostline_core.py"
        )
        assert spec is not None and spec.loader is not None
        cls.core = importlib.util.module_from_spec(spec)
        argv, sys.argv = sys.argv, ["frostline"]
        try:
            spec.loader.exec_module(cls.core)
        finally:
            sys.argv = argv

    def setUp(self) -> None:
        self.owners = self.enterContext(owner_store())

    def box(self, held: list[str], cap: int = 3) -> list[tuple[str, dict[str, Any]]]:
        """patch the core into a member's shared box with HELD up for bob and one
        device of alice's; returns the live session list the count reads"""
        core = self.core
        tmp = Path(tempfile.mkdtemp(prefix="fl-md-box-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        sessions: list[tuple[str, dict[str, Any]]] = []
        for device, owner in [*((d, "bob") for d in held), ("u1002-x", "alice")]:
            sessions.append(self.row(tmp, device, owner))
        for patch in [
            mock.patch.object(core, "MULTI", True),
            mock.patch.object(core, "GATED", False),
            mock.patch.object(core, "CALLER", "bob"),
            mock.patch.object(core, "AGENT_ROOT", tmp),
            mock.patch.object(
                core, "_sessions_reserving", side_effect=lambda: list(sessions)
            ),
            mock.patch.object(core.USERS, "member_device_cap", return_value=cap),
            mock.patch.object(core.USERS, "is_admin", return_value=False),
            mock.patch.object(
                core.USERS, "user_uid", side_effect=lambda user: UIDS.get(user)
            ),
        ]:
            patch.start()
            self.addCleanup(patch.stop)
        return sessions

    def row(
        self, root: Path, device: str, owner: str, **session: object
    ) -> tuple[str, dict[str, Any]]:
        directory = root / "devices" / device
        directory.mkdir(parents=True, exist_ok=True)
        self.owners.claim(directory, owner)
        return device, {"device": device, **session}

    def refusal(self, call: Callable[[], object]) -> tuple[int | None, dict[str, Any]]:
        out = io.StringIO()
        with redirect_stdout(out):
            try:
                call()
            except SystemExit as stop:
                return stop.code if isinstance(stop.code, int) else 1, json.loads(
                    out.getvalue().strip().splitlines()[-1]
                )
        return None, {}

    def gate(
        self, held: list[str], device: str, cap: int = 3
    ) -> tuple[int | None, dict[str, Any]]:
        self.box(held, cap)
        return self.refusal(lambda: self.core._member_cap_gate("up", device))

    def test_the_cap_refuses_a_further_device_and_names_the_members_devices(
        self,
    ) -> None:
        code, reply = self.gate(["u1001-a", "u1001-b", "bob"], "u1001-c")
        self.assertEqual(code, self.core.EXIT["full"])
        self.assertEqual(reply["error"], "full")
        self.assertTrue(
            reply["message"].startswith(
                "device cap reached (3): your devices a, b, bob are up"
            ),
            reply["message"],
        )
        self.assertEqual(
            (reply["next"], reply["devices"], reply["cap"]),
            ("frostline devices", ["a", "b", "bob"], 3),
        )

    def test_the_cap_counts_only_the_members_own_devices_and_lets_a_running_one_attach(
        self,
    ) -> None:
        self.assertEqual(
            self.gate(["u1001-a", "u1001-b"], "u1001-c"), (None, {})
        )  # alice's device is not bob's
        self.assertEqual(
            self.gate(["u1001-a", "u1001-b", "u1001-c"], "u1001-c"), (None, {})
        )  # attach to a running one

    def test_the_up_owner_gate_applies_the_cap(self) -> None:
        self.box(["u1001-a", "u1001-b", "bob"])
        core = self.core
        with (
            mock.patch.object(core, "_DEV_ARG", "u1001-c"),
            mock.patch.object(core, "SOLO", False),
            mock.patch.object(core, "read_session", return_value=None),
            mock.patch.object(core.USERS, "device_check", return_value=None),
        ):
            code, reply = self.refusal(lambda: core._owner_gate("up", False))
        self.assertEqual((code, reply.get("error")), (core.EXIT["full"], "full"))

    def test_only_the_pools_free_standbys_are_left_out_of_the_count(self) -> None:
        sessions = self.box(["u1001-a"], cap=2)
        root = self.core.AGENT_ROOT
        sessions.append(self.row(root, "u1001-p", "bob", standby={"pool": "refill"}))
        self.core._member_cap_check("u1001-c")  # the host's until claimed
        sessions[-1][1]["standby"]["claimed_at"] = 1.0
        with self.assertRaises(self.core.Fail):
            self.core._member_cap_check("u1001-c")
        sessions[-1] = self.row(root, "u1001-p", "bob", standby={})  # up --standby
        with self.assertRaises(self.core.Fail):
            self.core._member_cap_check("u1001-c")

    def reserve(self, overlay: str | None) -> list[str]:
        """reserve_launch for `up --device auto`: the devices the cap was asked about"""
        from frostline_commands import up_effects

        asked: list[str] = []
        host = mock.MagicMock()
        host.Fail = self.core.Fail
        host.DEVICE, host._DEV_ARG, host.MULTI = "d1", "auto", False
        host._auto_names.return_value = ["d1"]
        host._lock_device.side_effect = lambda _name: os.open(os.devnull, os.O_RDONLY)
        host.read_session.return_value = None
        host._ls_prep_wait.return_value = None
        host._bg_stop_recording.return_value = None
        host.readahead_start.return_value = None

        def check(device: str) -> None:
            asked.append(device)
            raise self.core.Fail("full", "device cap reached")

        host._member_cap_check.side_effect = check
        intent = mock.Mock(overlay_expected=overlay, deadline=float("inf"))
        locks: list[int] = []  # launch()'s list: it closes them on every refusal
        args = argparse.Namespace(
            no_wait=False, standby=False, _pool=None, _locks=locks
        )
        with self.assertRaisesRegex(self.core.Fail, "device cap reached"):
            up_effects.reserve_launch(args, host, intent)
        for fd in locks:
            os.close(fd)
        return asked

    def test_up_device_auto_meets_the_cap_once_its_device_is_chosen(self) -> None:
        self.assertEqual(self.reserve(None), ["d1"])

    def test_a_dev_overlay_up_meets_the_cap_too(self) -> None:
        self.assertEqual(self.reserve("digest"), ["d1"])

    def race(
        self, publish: Callable[[str, Callable[[], None]], None]
    ) -> tuple[list[str], list[str]]:
        """two ups of different devices at once with room for one: (published, refused)"""
        sessions = self.box(["u1001-a"], cap=2)
        root = self.core.AGENT_ROOT
        published: list[str] = []
        refused: list[str] = []

        def one(device: str) -> None:
            def write() -> None:
                time.sleep(0.2)  # between the count and the write: the old window
                sessions.append(self.row(root, device, "bob"))
                published.append(device)

            try:
                publish(device, write)
            except self.core.Fail as error:
                refused.append(error.kind)

        threads = [
            threading.Thread(target=one, args=(d,)) for d in ("u1001-b", "u1001-c")
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        return published, refused

    def test_two_launches_at_once_cannot_both_take_the_last_place(self) -> None:
        from frostline_commands import up_effects

        def publish(device: str, write: Callable[[], None]) -> None:
            host = mock.MagicMock()
            host.AGENT_ROOT, host.DEVICE = self.core.AGENT_ROOT, device
            host._member_cap_check.side_effect = self.core._member_cap_check
            host.allocate_cpus.return_value = (None, {})
            host.write_session.side_effect = lambda _s: write()
            args = argparse.Namespace(standby=False, _pool=None, _warm=None, label=None)
            up_effects.publish_session(args, host, {}, "auto", 0, None)

        published, refused = self.race(publish)
        self.assertEqual((len(published), refused), (1, ["full"]))

    def test_two_standby_claims_at_once_cannot_both_take_the_last_place(self) -> None:
        def publish(device: str, write: Callable[[], None]) -> None:
            with self.core._member_cap_held(device):
                write()

        published, refused = self.race(publish)
        self.assertEqual((len(published), refused), (1, ["full"]))

    def test_from_names_the_members_own_namespace_and_never_anothers_data(
        self,
    ) -> None:
        self.box([])
        core = self.core
        data = core.AGENT_ROOT / "app-data"
        mine = data / "@bob@u1001-b" / "x.demo"
        theirs = data / "@alice@u1002-q" / "x.demo"
        for store in (mine, theirs):
            (store / "home").mkdir(parents=True)
        with (
            mock.patch.object(core, "APP_DATA", data),
            mock.patch.object(core, "DEVICE", "bob"),
            mock.patch.object(core, "_snapshot_source", return_value=(None, None)),
            mock.patch.object(core, "_saved_app_data_in_use", return_value=False),
            mock.patch.object(
                core.USERS, "default_device", side_effect=lambda u, *_: u
            ),
            mock.patch.object(core, "_clone_app_data", return_value={}) as clone,
        ):
            target = data / "@bob" / "x.demo"
            core.app_data_fork("b", target, "x.demo")
            self.assertEqual(clone.call_args.args[0], mine)
            for name in ("q", "u1002-q", "alice"):
                with self.assertRaises(core.Fail) as caught:
                    core.app_data_fork(name, target, "x.demo")
                self.assertEqual(caught.exception.kind, "not-found", name)
            clone.assert_called_once()

    def test_the_cap_file_is_bounded(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "cap"
            with mock.patch.object(USERS, "MEMBER_DEVICE_CAP_FILE", path):
                self.assertEqual(USERS.member_device_cap(), USERS.MEMBER_DEVICE_CAP)
                for text, want in (("5\n", 5), ("0", 3), ("999", 3), ("x", 3)):
                    path.write_text(text)
                    self.assertEqual(USERS.member_device_cap(), want)


class Device:
    """a fake frostline client recording (device, verb) per call"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    def __call__(self, argv: list[str], run_id: str, **_: object) -> dict[str, Any]:
        device = argv[argv.index("--device") + 1] if "--device" in argv else ""
        verb = argv[argv.index(device) + 1] if device else argv[1]
        self.calls.append((device, verb))
        return {"ok": True, "cmd": verb, "device": device, "state": "ready", "rows": []}


@unittest.skipUnless(bridge.NODE, "node runs the guest prelude here")
class TwoDevicesInOneScript(unittest.TestCase):
    def run_guest(self, script: str, device: Device) -> tuple[int, str, RUN.Broker]:
        broker = RUN.Broker(device, run_id="r-md", device="bob", journal=False)
        return bridge.run_guest(script, device, broker=broker)

    def test_d_is_the_runs_device_and_d_on_name_is_another(self) -> None:
        device = Device()
        with mock.patch.object(USERS, "multi_user", return_value=False):
            code, out, broker = self.run_guest(
                'd.up("Demo"); const b = d.on("b"); b.up("Demo"); b.tap("Go"); d.tap("Go"); d.on({name: "b"}).down();\n'
                "return [d.status().device, b.status().device]",
                device,
            )
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out), ["bob", "b"])
        self.assertEqual(
            [call for call in device.calls if call[1] not in ("ui-tree", "look")],
            [
                ("bob", "up"),
                ("b", "up"),
                ("b", "tap-label"),
                ("bob", "tap-label"),
                ("b", "down"),
                ("bob", "status"),
                ("b", "status"),
            ],
        )
        self.assertIsNone(broker.first_failure)

    def test_on_a_shared_box_the_broker_leaves_the_mapping_to_the_core(self) -> None:
        device = Device()
        patches = [
            mock.patch.object(USERS, "multi_user", return_value=True),
            *members(),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        with mock.patch("pwd.getpwuid", return_value=mock.Mock(pw_name="bob")):
            code, out, _ = self.run_guest(
                'd.on("b").tap("Go"); return d.on("b").status().device', device
            )
        self.assertEqual(code, 0, out)
        self.assertEqual(out.strip(), "b")  # a returned string prints as itself
        self.assertIn(("b", "tap-label"), device.calls)  # as --device b would

    def test_a_token_pinned_to_the_members_devices_accepts_d_on_their_short_name(
        self,
    ) -> None:
        for patch in [
            mock.patch.object(USERS, "multi_user", return_value=True),
            *members(),
        ]:
            patch.start()
            self.addCleanup(patch.stop)
        policy = {
            "uid": 1001,
            "scopes": ["drive", "observe"],
            "devices": ["bob", "u1001-b"],
            "name": "ci",
            "hash": "c" * 64,
        }
        device = Device()
        with mock.patch("pwd.getpwuid", return_value=mock.Mock(pw_name="bob")):
            broker = RUN.Broker(
                device,
                run_id="r-md",
                device="bob",
                journal=False,
                token_policy=policy,
                devices=lambda: [{"device": "bob", "owner": "bob"}],
            )
            code, out, _ = bridge.run_guest(
                'd.on("b").tap("Go"); try { d.on("c").tap("Go"); return "c allowed" } catch (e) { return e.code }',
                device,
                broker=broker,
            )
        self.assertEqual(code, 0, out)
        self.assertEqual(out.strip(), "scope")  # c is u1001-c: not on the token
        self.assertIn(
            ("u1001-b", "tap-label"), device.calls
        )  # the core gets the name the pin was checked against, never the spelling the script used
        self.assertNotIn(("b", "tap-label"), device.calls)
        self.assertNotIn(("u1001-c", "tap-label"), device.calls)
        self.assertNotIn(("c", "tap-label"), device.calls)

    def test_another_devices_time_scale_is_not_the_runs(self) -> None:
        broker = RUN.Broker(Device(), run_id="r-md", device="bob", journal=False)
        broker._learn_scale(["up"], {"cmd": "up", "ok": True, "time_scale": 4})
        broker._call_device = "b"
        for reply in ({"time_scale": 8}, {}):
            broker._learn_scale(["up"], {"cmd": "up", "ok": True, **reply})
            self.assertEqual(broker.time_scale, 4)

    def test_a_bad_name_and_a_watch_on_another_device_are_refused_with_the_alternative(
        self,
    ) -> None:
        with mock.patch.object(USERS, "multi_user", return_value=False):
            code, out, _ = self.run_guest(
                "const seen = [];\n"
                "for (const f of [() => d.on('no such name'), () => d.on('b').watch({target: 'X', during: () => 0})]) {\n"
                "  try { f() } catch (e) { seen.push(e.message) } }\n"
                "return seen",
                Device(),
            )
        self.assertEqual(code, 0, out)
        bad, watch = json.loads(out)
        self.assertIn(
            "d.on takes one device name: letters, digits and hyphens, at most 16 characters",
            bad,
        )
        self.assertIn(
            'd.watch runs on the run\'s own device: use d.watch, or run execute with device "b"',
            watch,
        )


class RunDevice(unittest.TestCase):
    def setUp(self) -> None:
        for patch in members():
            patch.start()
            self.addCleanup(patch.stop)
        self.enterContext(
            mock.patch("pwd.getpwuid", return_value=mock.Mock(pw_name="bob"))
        )
        self.enterContext(
            mock.patch.object(client, "read_default_device", return_value="a-1f2e3d")
        )

    def test_a_new_name_is_the_members_own_device_to_start(self) -> None:
        self.assertEqual(
            client.run_device("b", lambda: {"ok": True, "devices": []}), "u1001-b"
        )
        inventory = {
            "ok": True,
            "devices": [{"device": "u1001-b", "owner": "bob", "state": "ready"}],
        }
        self.assertEqual(client.run_device("b", lambda: inventory), "u1001-b")

    def test_another_members_session_device_is_refused(self) -> None:
        inventory = {
            "ok": True,
            "devices": [{"device": "a-0ther1", "owner": "alice", "state": "ready"}],
        }
        with self.assertRaises(ValueError) as refused:
            client.run_device("a-0ther1", lambda: inventory)
        self.assertIn(
            "a-0ther1 is someone else's. Leave the device out to use your session's device (a-1f2e3d), "
            'or name a device of your own: d.on("NAME").up(APP) starts it',
            str(refused.exception),
        )

    def test_a_device_with_no_owner_record_is_the_accounts_own_on_a_one_person_box(
        self,
    ) -> None:
        # tenancy P1: no owner rows any more; `devices` lists none, and every device is the account's (canary r15, check 5: every
        # `mcp execute` row answered permission for the check's own device)
        inventory = {
            "ok": True,
            "devices": [{"device": "a-fc7841", "owner": None, "state": "ready"}],
        }
        self.assertEqual(client.run_device("a-fc7841", lambda: inventory), "a-fc7841")


if __name__ == "__main__":
    unittest.main()
