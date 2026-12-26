"""The names that a request brings into the namespace service, which runs as root: each is refused before it is used unless it is a plain
name. An account names its cgroup folders, its units and its devices as it likes, and nft reads its rules as a script.
Run: python3 -m unittest canon/stack/tools/tests/test_nsd_names.py"""

import os
import sys
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(TOOLS))
import frostline_arbiter as ARB  # noqa: E402
import frostline_forward_lease as FL  # noqa: E402
import frostline_fwlease as FW  # noqa: E402
import frostline_nsd as N  # noqa: E402

BAD = (
    'x" accept ; add table inet other ; #',
    "x'y",
    "x\ny",
    "x\n",
    "x;y",
    "x#y",
    "x y",
    "x}y",
    "x\0y",
    "x" * 4096,
)
UNIT = "/user.slice/user-1000.slice/user@1000.service/app.slice/app-frostline.slice/ios-linux-app-a.service"


class Used(Exception):
    """the service went on with the name"""


def went_on(*_: object, **__: object) -> None:
    raise Used


def peer(cgroup: str = UNIT) -> N.Peer:
    p = N.Peer(os.getpid(), 1000, 1000, -1)
    p.cgroup = cgroup
    return p


def spawn(cgroup: str) -> None:
    with (
        mock.patch.object(N, "check_kit", went_on),
        mock.patch.object(N, "refuse_cloud", went_on),
    ):
        N.op_spawn(mock.Mock(), peer(cgroup), {"kind": "tree"}, [])


def forward(**named: object) -> None:
    FW.request({"port": 3000, "id": "a", **named})
    raise Used


def forward_unit(unit: str) -> None:
    with mock.patch.object(FW, "own_unit", went_on):
        FW.attach_localhost(
            mock.Mock(), 1000, {"device": None, "port": 1}, "tag", "a", 1, unit
        )


def slot(device: str) -> None:
    with (
        mock.patch.object(ARB, "require_member", return_value=(None, ("a", {}))),
        mock.patch.object(ARB, "locked", went_on),
    ):
        ARB.take_slot(peer(), device)


def account(name: str) -> None:
    with mock.patch.object(ARB.pwd, "getpwnam", went_on):
        ARB.account(name)


def member(name: str) -> None:
    with mock.patch.object(ARB, "locked", went_on):
        ARB.op_team_remove(None, peer(), {"name": name}, [])


def invite(value: str) -> None:
    with (
        mock.patch.object(
            ARB, "load_team", return_value={"members": {"a": {"uid": 1000}}}
        ),
        mock.patch.object(ARB.pwd, "getpwuid", went_on),
    ):
        ARB.op_team_enroll(
            None, peer(), {"name": "a", "action": "mint", "value": value}, []
        )


def wall(path: str) -> None:
    """a device in a cgroup that the state names, whose rules are written"""
    held = FL.LocalWall(lock=os.devnull)
    with (
        mock.patch.object(held, "_state", return_value={7: (path, 1, False)}),
        mock.patch.object(held, "there", return_value=None),
        mock.patch.object(FL.FWD, "cgroup_id", return_value=7),
        mock.patch.object(held, "run", went_on),
    ):
        held.hold()


def asked(unit: str) -> None:
    with mock.patch.object(N, "asked_locally", went_on):
        N.op_localhost_asked(mock.Mock(), peer(), {"unit": unit}, [])


def boost(device: str) -> None:
    with (
        mock.patch.object(ARB, "require_member"),
        mock.patch.object(ARB, "boost_switched_off", went_on),
    ):
        ARB.op_boost_lease(mock.Mock(), peer(), {"device": device}, [])


def number(value: object) -> None:
    root = peer()
    root.uid = 0
    with mock.patch.object(N, "account_lock", went_on):
        N.op_down(mock.Mock(), root, {"uid": value}, [])


def state(folder: str) -> None:
    N.own_state("/home/a/.local/state/" + folder, "/home/a")
    raise Used


def rule(use: Callable[[str], object]) -> Callable[[str], None]:
    def write(path: str) -> None:
        use(path)
        raise Used

    return write


def redirect(path: str) -> None:
    wall = FL.Firewall(lock=os.devnull)
    with (
        mock.patch.object(wall, "rules", return_value=[("fwd_nat", 1, "tag")]),
        mock.patch.object(wall, "ipv6_localhost_guards", return_value=[]),
        mock.patch.object(wall, "run", went_on),
    ):
        wall.attach_localhost("tag", path, 7, "127.100.0.1", 3000, 40000)


def owned_cgroup(path: str) -> None:
    with mock.patch.object(FL.os, "open", went_on):
        FL.check_cgroup(path, 1000)


NAMES: dict[str, tuple[str, Callable[[Any], Any]]] = {
    "the cgroup of the process that asks for a device": ("/user.slice/%s", spawn),
    "a unit's cgroup, for a forward": ("/user.slice/%s", owned_cgroup),
    "a cgroup in the metadata rules": (
        "user.slice/%s",
        rule(lambda path: FL.CloudGuard.table({7: path})),
    ),
    "a cgroup in a forward's rules": ("user.slice/%s", redirect),
    "a cgroup in the rules of a localhost of its own": ("user.slice/%s", wall),
    "a device unit, for what it was refused": ("ios-linux-app-%s.service", asked),
    "a device unit, for a forward": ("ios-linux-app-%s.service", forward_unit),
    "a forward's device": ("%s", lambda name: forward(device=name)),
    "a forward's host name": ("%s", lambda name: forward(name=name)),
    "a forward's id": ("%s", lambda name: forward(id=name)),
    "a device's slot": ("%s", slot),
    "an account that joins": ("%s", account),
    "an account that leaves": ("%s", member),
    "an invite": ("%s", invite),
    "a device that starts faster": ("%s", boost),
    "an account's number": ("%s", number),
    "the state folder": ("%s", state),
}


class Names(unittest.TestCase):
    def test_only_a_plain_name_is_used(self) -> None:
        for what, (shape, use) in NAMES.items():
            for bad in BAD:
                with self.subTest(what, name=bad[:40]):
                    with self.assertRaises((N.Refused, FL.Refused)):
                        use(shape % bad)

    def test_a_plain_name_is_used(self) -> None:
        good = {"an account's number": 1000, "the state folder": "frostline"}
        for what, (shape, use) in NAMES.items():
            with self.subTest(what), self.assertRaises(Used):
                name = good.get(what, "a")
                use(name if isinstance(name, int) else shape % name)

    def test_what_systemd_names_a_cgroup_is_plain(self) -> None:
        for path in (
            UNIT,
            "/user.slice/user-1000.slice/session-3.scope",
            "/user.slice/user-1000.slice/user@1000.service/app.slice/app-org.gnome.Terminal\\x2d1@auto:7.service",
        ):
            self.assertTrue(FL.plain_cgroup(path), path)
            self.assertEqual(FL.nft_cgroup(path[1:]), f'"{path[1:]}"')
        for path in (
            "",
            "/",
            "user.slice",
            "/a//b",
            "/a/../b",
            "/a/.",
            "/a" * 33,
            ("/" + "a" * 200) * 6,
            7,
        ):
            self.assertFalse(FL.plain_cgroup(path), path)


class NobodyStandsIn(unittest.TestCase):
    def test_a_walled_tree_that_could_not_be_forked_leaves_no_stand_in(self) -> None:
        """the file that says who stands for the tree is written before the fork"""
        source = Path(N.__file__).read_text()
        spawn = source[source.index("def op_spawn(") :]
        fork = spawn.index("        pid = fork_apart() if ")
        after = spawn[fork : fork + 400]
        self.assertIn("    except Refused:", after)
        self.assertIn("            os.unlink(vouched)\n        raise\n", after)


if __name__ == "__main__":
    unittest.main()
