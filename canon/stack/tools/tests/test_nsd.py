"""tenancy P2 round 2: frostline_nsd.py, the root namespace service, and its wire format. Everything that does not need root is a unit
test (trust rules, the wire format, who may ask for what, what a spawn request may carry); the namespace itself is made for real on a lab
(labs prove it: a root test cannot run on the check pool).
Run: python3 -m unittest canon/stack/tools/tests/test_nsd.py"""

import contextlib
import errno
import fcntl
import hashlib
import io
import json
import os
import pwd
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from collections.abc import Callable, Generator, Mapping
from pathlib import Path
from typing import Any, ClassVar, NoReturn
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(TOOLS))
import frostline_arbiter as ARB  # noqa: E402
import frostline_nsd as N  # noqa: E402
import frostline_nsproto as proto  # noqa: E402
from _own_namespace import enter_own_namespace  # noqa: E402


@contextlib.contextmanager
def scratch_dir() -> Generator[str]:
    with tempfile.TemporaryDirectory() as d:
        yield os.path.realpath(d)


def peer(
    uid: int = 1000,
    device: bool = False,
    alone: bool = False,
    cgroup: str = "/user.slice/user-1000.slice/session-1.scope",
) -> N.Peer:
    p = N.Peer(os.getpid(), uid, uid, os.pidfd_open(os.getpid()))
    p.device, p.alone, p.cgroup = device, alone, cgroup
    return p


class Trust(unittest.TestCase):
    def test_root_chain_refused_when_a_parent_is_writable_or_foreign(self) -> None:
        with scratch_dir() as d:
            sub = os.path.join(d, "a", "b")
            os.makedirs(sub)
            os.chmod(os.path.join(d, "a"), 0o777)
            me = os.getuid()
            with self.assertRaises(N.Refused):
                N.check_root_path(sub, owners=(0, me))  # a parent anyone may write
            os.chmod(os.path.join(d, "a"), 0o755)
            os.chmod(d, 0o755)
            with self.assertRaises(N.Refused):
                N.check_root_path(sub, owners=(0,))  # not root's
            self.assertEqual(N.check_root_path("/usr", owners=(0,)), "/usr")

    def test_link_and_relative_paths_refused(self) -> None:
        with scratch_dir() as d:
            os.symlink("/usr", os.path.join(d, "l"))
            with self.assertRaises(N.Refused):
                N.check_root_path(os.path.join(d, "l"), owners=(0, os.getuid()))
            with self.assertRaises(N.Refused):
                N.check_root_path("usr", owners=(0,))

    def test_state_folder_must_be_mine_and_private(self) -> None:
        with scratch_dir() as d:
            s = os.path.join(d, "state")
            self.assertEqual(N.account_state(s, os.getuid()), s)  # made, 0700
            os.chmod(s, 0o755)
            with self.assertRaises(N.Refused):
                N.account_state(s, os.getuid())
            with self.assertRaises(N.Refused):
                N.account_state("relative", os.getuid())

    def test_store_parts_take_only_fixed_names_and_hex_keys(self) -> None:
        with scratch_dir() as d:
            for rel in (
                "cache/runtimes",
                "derived",
                "protected/views/" + "a" * 64,
                "protected/views/not-a-key",
                "protected/dyld/" + "b" * 64,
                "other",
            ):
                os.makedirs(os.path.join(d, rel))
            Path(d, "machine.json").write_text("{}")
            self.assertEqual(
                sorted(rel for rel, _ in N.store_parts(d)),
                ["cache/runtimes", "derived", "machine.json"],
            )
            got = sorted(rel for rel, _ in N.store_parts(d, d))
            self.assertEqual(
                got,
                sorted(
                    [
                        "cache/runtimes",
                        "derived",
                        "machine.json",
                        "protected/views/" + "a" * 64,
                        "protected/dyld/" + "b" * 64,
                    ]
                ),
            )

    MOUNTINFO = (
        "30 1 8:1 / / rw,relatime shared:1 - ext4 /dev/root rw\n"
        "443 30 8:1 /var/lib/store /var/lib/store.d/1006 ro,relatime,idmapped shared:1 - ext4 /dev/root rw\n"
        "444 30 8:1 /var/lib/store /var/lib/store.d/1007 rw,relatime,idmapped shared:1 - ext4 /dev/root rw\n"
        "445 30 8:1 /var/lib/store /var/lib/store.d/1008 ro,relatime shared:1 - ext4 /dev/root rw\n"
        "446 30 8:1 /var/lib/other /var/lib/store.d/1009 ro,relatime,idmapped shared:1 - ext4 /dev/root rw\n"
        "447 30 8:1 /var/lib/store.a/1006 /var/lib/store.d/1006.own ro,relatime,idmapped shared:1 - ext4 /dev/root rw\n"
        "448 30 8:1 /var/lib/store.a/1007 /var/lib/store.d/1008.own ro,relatime,idmapped shared:1 - ext4 /dev/root rw\n"
    )

    def test_the_account_s_view_is_a_read_only_idmapped_bind_of_the_store_and_nothing_else(
        self,
    ) -> None:
        rows = N.mountinfo_rows(self.MOUNTINFO)
        with mock.patch.object(
            N, "check_root_path", lambda p, *a: p
        ):  # the folder above is root's on a real box
            self.assertEqual(
                N.store_view("/var/lib/store", 1006, rows), "/var/lib/store.d/1006"
            )
            self.assertEqual(
                N.store_view("/var/lib/store", 1006, rows, own=True),
                "/var/lib/store.d/1006.own",
            )
            with self.assertRaises(
                N.Refused
            ):  # another account's folder behind this account's name
                N.store_view("/var/lib/store", 1008, rows, own=True)
            for uid in (
                1007,
                1008,
                1009,
                1010,
            ):  # writable / not idmapped / another source / absent
                with self.assertRaises(N.Refused):
                    N.store_view("/var/lib/store", uid, rows)

    def test_expected_root_follows_the_mount_the_store_lives_on(self) -> None:
        rows = N.mountinfo_rows(
            "30 1 8:1 / / rw - ext4 /dev/root rw\n31 30 8:2 /data /srv rw - ext4 /dev/sdb rw\n"
        )
        self.assertEqual(N.expected_root("/var/lib/store", rows), "/var/lib/store")
        self.assertEqual(N.expected_root("/srv/store", rows), "/data/store")


class Mounts(unittest.TestCase):
    def test_a_mount_point_is_pinned_without_following_a_link(self) -> None:
        with scratch_dir() as d:
            os.makedirs(os.path.join(d, "a", "b"))
            Path(d, "a", "file").write_text("x")
            os.symlink("/usr", os.path.join(d, "a", "swapped"))
            os.symlink(os.path.join(d, "a"), os.path.join(d, "link"))
            fd = N.pin_below(d, "a/b", want_dir=True)
            self.assertTrue(
                os.path.samefile(f"/proc/self/fd/{fd}", os.path.join(d, "a", "b"))
            )
            os.close(fd)
            os.close(N.pin_below(d, "a/file", want_dir=False))
            for rel, want_dir in (
                ("a/swapped", True),
                ("link/b", True),
                ("a/file", True),
                ("a/../a", True),
                ("", True),
            ):
                with self.assertRaises(N.Refused, msg=rel):
                    N.pin_below(d, rel, want_dir)

    def test_the_kit_must_be_one_read_only_mount_with_nothing_under_it(self) -> None:
        kit = N.KIT
        good = [("/", "/", ["rw"], "ext4"), (kit, kit, ["ro", "relatime"], "ext4")]
        with mock.patch.object(N, "mountinfo_rows", lambda text=None: good):
            N.check_kit_mounts()  # what the service builds
        for rows in (
            [("/", "/", ["rw"], "ext4")],  # no kit mount at all
            [(kit, kit, ["rw"], "ext4")],  # writable
            [
                (kit, kit, ["ro"], "ext4"),
                (kit + "/stack/tools", "/x", ["ro"], "ext4"),
            ],  # something mounted over its files
        ):
            with (
                mock.patch.object(
                    N, "mountinfo_rows", lambda text=None, rows=rows: rows
                ),
                self.assertRaises(N.Refused),
            ):
                N.check_kit_mounts()

    def test_the_services_modules_are_imported_before_any_join(self) -> None:
        for name in ("frostline_mount", "frostline_nsguard", "contextlib", "io"):
            self.assertIn(name, sys.modules)


class Wire(unittest.TestCase):
    def test_a_message_and_its_descriptors_arrive(self) -> None:
        a, b = socket.socketpair()
        r, w = os.pipe()
        proto.send_frame(a, {"v": 1, "op": "spawn", "x": "ü"}, [r, w])
        obj, fds = proto.recv_frame(b, want_fds=True)
        self.assertEqual(obj["x"], "ü")
        self.assertEqual(len(fds), 2)
        for fd in (r, w, *fds):
            os.close(fd)

    def test_malformed_and_oversized_messages_are_refused(self) -> None:
        a, b = socket.socketpair()
        a.sendall(proto.HEADER.pack(proto.MAX_FRAME + 1))
        with self.assertRaises(proto.ProtocolError):
            proto.recv_frame(b)
        a, b = socket.socketpair()
        a.sendall(proto.HEADER.pack(5) + b"[1,2]")
        with self.assertRaises(proto.ProtocolError):  # a message is an object
            proto.recv_frame(b)
        a, b = socket.socketpair()
        a.sendall(proto.HEADER.pack(4) + b"{{{{")
        with self.assertRaises(proto.ProtocolError):
            proto.recv_frame(b)
        a, b = socket.socketpair()
        a.close()
        with self.assertRaises(EOFError):
            proto.recv_frame(b)

    def feed(self, obj: Mapping[str, object]) -> bytes:
        data = json.dumps(obj, separators=(",", ":")).encode()
        return proto.HEADER.pack(len(data)) + data

    def send_in_thread(self, sock: socket.socket, payload: bytes) -> threading.Thread:
        t = threading.Thread(target=sock.sendall, args=(payload,), daemon=True)
        t.start()
        return t

    def test_a_request_past_64_kib_is_refused_for_an_ordinary_verb(self) -> None:
        a, b = socket.socketpair()
        big = {"v": 1, "op": "mount", "argv": ["x" * (65 * 1024)]}
        with self.assertRaises(proto.ProtocolError):
            proto.send_frame(a, big)  # the sender refuses it
        t = self.send_in_thread(a, self.feed(big))
        with self.assertRaises(proto.ProtocolError):
            proto.recv_frame(b, want_fds=True, spawn=True)  # and so does the service
        a.close()
        t.join(5)

    def test_a_request_past_64_kib_is_refused_unless_it_is_a_spawn(self) -> None:
        a, b = socket.socketpair()
        t = self.send_in_thread(
            a, self.feed({"v": 1, "op": "mount", "pad": "x" * 65 * 1024})
        )
        with self.assertRaises(proto.ProtocolError):
            proto.recv_frame(b, spawn=True)
        a.close()
        t.join(5)
        a, b = (
            socket.socketpair()
        )  # "spawn" first, then another verb by a repeated key (the last one counts)
        text = '{"v":1,"op":"spawn","op":"mount","pad":"' + "x" * 65 * 1024 + '"}'
        t = self.send_in_thread(a, proto.HEADER.pack(len(text)) + text.encode())
        with self.assertRaises(proto.ProtocolError):
            proto.recv_frame(b, spawn=True)
        a.close()
        t.join(5)

    def test_a_large_spawn_request_arrives_and_other_readers_refuse_it(self) -> None:
        env = {f"VAR{i}": "v" * 200 for i in range(400)}  # about 85 KiB of environment
        req = {"v": 1, "op": "spawn", "kind": "core", "argv": ["a"] * 10, "env": env}
        self.assertGreater(len(json.dumps(req, separators=(",", ":"))), 64 * 1024)
        a, b = socket.socketpair()
        t = self.send_in_thread(a, self.feed(req))
        obj, _ = proto.recv_frame(b, want_fds=True, spawn=True)
        t.join(5)
        self.assertEqual(obj["env"], env)
        a, b = socket.socketpair()
        t = self.send_in_thread(a, self.feed(req))
        with self.assertRaises(proto.ProtocolError):  # a later frame of the connection
            proto.recv_frame(b)
        a.close()
        t.join(5)
        a, b = socket.socketpair()
        proto.send_frame(a, req)  # the sender allows a spawn its larger bound
        self.assertEqual(proto.recv_frame(b, spawn=True)[0]["op"], "spawn")

    def test_a_spawn_request_has_its_own_bound(self) -> None:
        a, b = socket.socketpair()
        req = {"v": 1, "op": "spawn", "pad": "x" * proto.SPAWN_FRAME}
        with self.assertRaises(proto.ProtocolError):
            proto.send_frame(a, req)
        a.sendall(proto.HEADER.pack(proto.SPAWN_FRAME + 1))
        with self.assertRaises(proto.ProtocolError):
            proto.recv_frame(b, spawn=True)

    def test_the_docstring_and_the_constant_agree(self) -> None:
        self.assertEqual(proto.MAX_FRAME, 64 * 1024)
        self.assertIn("a JSON object of at\nmost 64 KiB", proto.__doc__ or "")
        self.assertIn("up to 256 KiB", proto.__doc__ or "")
        self.assertEqual(proto.SPAWN_FRAME, 256 * 1024)


class Who(unittest.TestCase):
    """The table of who may ask for what (OPS and op_spawn)."""

    def allowed(self, op: str, p: N.Peer) -> bool:
        return bool(N.OPS[op].who(p))

    def test_an_account_may_ask_for_its_own_things(self) -> None:
        for op in (
            "hello",
            "ns.up",
            "ns.down",
            "ns.refresh",
            "store.prune",
            "ns.selftest",
            "mount",
            "spawn",
            "facts",
        ):
            self.assertTrue(self.allowed(op, peer()), op)
        self.assertFalse(self.allowed("facts", peer(device=True)))
        self.assertFalse(self.allowed("facts", peer(uid=0)))

    def test_a_device_process_may_not_make_or_end_a_namespace(self) -> None:
        for op in ("ns.up", "ns.down", "ns.refresh", "ns.selftest", "store.prune"):
            self.assertFalse(self.allowed(op, peer(device=True)), op)
        self.assertTrue(
            self.allowed("mount", peer(device=True))
        )  # a launch's own mounts: the supervisor

    def test_the_kit_befores_cache_goes_only_when_that_is_asked_for(self) -> None:
        import frostline_store

        conn, other = socket.socketpair()
        self.addCleanup(conn.close)
        self.addCleanup(other.close)
        for asked, want in (
            ({}, False),
            ({"active_only": "yes"}, False),
            ({"active_only": True}, True),
        ):
            with (
                mock.patch.object(N, "store_root", lambda: "/store"),
                mock.patch.object(
                    frostline_store, "prune_published", return_value={}
                ) as prune,
            ):
                N.op_store_prune(conn, peer(), dict(asked, dry_run=False), [])
            self.assertIs(prune.call_args.kwargs["active_only"], want, asked)

    def test_root_may_only_look_and_forget_a_namespace(self) -> None:
        root = peer(uid=0)
        self.assertTrue(self.allowed("hello", root))
        self.assertTrue(self.allowed("ns.down", root))
        self.assertTrue(self.allowed("ns.refresh", root))
        for op in ("ns.up", "ns.selftest", "mount", "spawn"):
            self.assertFalse(self.allowed(op, root), op)

    def test_the_peer_class_names_the_kernel_facts(self) -> None:
        self.assertEqual(peer().klass, "account")
        self.assertEqual(peer(device=True).klass, "device")
        self.assertEqual(peer(uid=0).klass, "root")

    def spawn(self, kind: str, p: N.Peer, **extra: object) -> dict[str, Any]:
        """op_spawn up to its checks: a request the service would refuse before it forks anything."""
        a, b = socket.socketpair()
        req = {"kind": kind, "argv": ["--"], "nfds": 0, **extra}
        try:
            N.op_spawn(a, p, req, [])
        except N.Refused as e:
            return {"refused": str(e), "code": e.code}
        except Exception as e:  # noqa: BLE001  (it passed the checks and went on to fork: not what these tests are about)
            return {"passed": type(e).__name__}
        return {"passed": True}

    def test_a_supervise_hands_the_cores_memory_figure_to_the_share_check(self) -> None:
        # SEC-2510-12 MED-1: only a whole positive number is passed on as the reserve, and only a literal true as uncached
        asked: list[dict[str, Any]] = []

        def take(peer: N.Peer, device: str | None, **kw: object) -> tuple[str, bool]:
            asked.append(kw)
            raise N.Refused("stop here", "slots")

        with (
            mock.patch.object(N, "check_kit", lambda req: None),
            mock.patch.object(
                N,
                "account_of",
                lambda p: (os.getuid(), os.getgid(), "alice", "/home/alice"),
            ),
            mock.patch.object(N, "own_state", lambda state, home: "/home/alice/state"),
            mock.patch.object(N, "ns_alive", lambda uid: True),
            mock.patch.object(N, "Spawn", lambda *a: types.SimpleNamespace()),
            mock.patch.object(N.ARB, "take_slot", take),
        ):
            for reserve, uncached in (
                (3 << 30, True),
                ("3", "yes"),
                (-5, 1),
                (1 << 41, None),
                (True, None),
            ):
                self.assertEqual(
                    self.spawn("supervise", peer(), reserve=reserve, uncached=uncached)[
                        "code"
                    ],
                    "slots",
                )
        self.assertEqual(
            [(k["reserve"], k["uncached"]) for k in asked],
            [
                (3 << 30, True),
                (None, False),
                (None, False),
                (None, False),
                (None, False),
            ],
        )

    def test_a_device_process_asks_only_for_its_tree_or_as_the_units_only_process(
        self,
    ) -> None:
        dev, alone = peer(device=True), peer(device=True, alone=True)
        for kind in ("core", "enter", "supervise"):
            self.assertEqual(
                self.spawn(kind, dev).get("code"), "permission", kind
            )  # an app in a running unit
        self.assertNotEqual(
            self.spawn("core", alone).get("code"), None
        )  # the core is never a device's
        self.assertEqual(self.spawn("core", alone).get("code"), "permission")
        self.assertNotEqual(
            self.spawn("enter", alone).get("code"), "permission"
        )  # ExecStopPost
        self.assertNotEqual(self.spawn("supervise", alone).get("code"), "permission")
        self.assertNotEqual(self.spawn("tree", dev).get("code"), "permission")

    def test_a_refused_device_spawn_says_so_in_the_journal(self) -> None:
        """root 12-10: a stop hook runs with `-`, so nsd's journal line is the only trace of its refusal."""
        dev = peer(
            device=True, cgroup="/user.slice/x/app.slice/ios-linux-app-a.service"
        )
        dev.others = ["4242", "4243"]
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(self.spawn("enter", dev).get("code"), "permission")
        lines = [
            x for x in err.getvalue().splitlines() if x.startswith("frostline-nsd:")
        ]
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("refused enter to device uid 1000", lines[0])
        self.assertIn(
            "ios-linux-app-a.service: not its unit's only live process (others: 4242 4243)",
            lines[0],
        )
        # SEC-2513-delta NIT-2: any process of a member with NoNewPrivs is a device here, and a loop of refusals outside a launch unit
        # would fill nsd's journal burst: those are refused without a line
        nnp = peer(device=True)
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertEqual(self.spawn("supervise", nnp).get("code"), "permission")
        self.assertEqual(
            [x for x in err.getvalue().splitlines() if x.startswith("frostline-nsd:")],
            [],
        )

    # sec-hardening-16 (finding 5 of the v2 headless read): the headless listener admits "the account's process in
    # frostline-core.service", which holds only while nothing in the core's cgroup is a device. A device tree starts from a
    # launch unit (the supervisor's child, `frostline_launch.py tree`); census of a team-layout canary-lite, 12-08: 30 tree
    # requests, every one from an ios-linux-app-* unit, none from the core's. So the core's cgroup may not ask for one.
    CORE = (
        "/user.slice/user-1000.slice/user@1000.service/app.slice/frostline-core.service"
    )
    LAUNCH = "/user.slice/user-1000.slice/user@1000.service/app.slice/ios-linux-app-h85-I-20261208T172120Z-ba166c.service"

    def test_the_core_may_not_ask_for_a_tree(self) -> None:
        # a thread with no_new_privs makes a process a device process: in the core's cgroup it is still the core's
        for cgroup, device in (
            (self.CORE, False),
            (self.CORE + "/child", False),
            (self.CORE + "/a/b", False),
            (self.CORE, True),
        ):
            with self.subTest(cgroup=cgroup, device=device):
                answer = self.spawn("tree", peer(device=device, cgroup=cgroup))
                self.assertEqual(answer.get("code"), "permission", answer)
                self.assertIn("tree", answer["refused"])

    def test_a_launch_unit_still_asks_for_its_tree(self) -> None:
        for p in (peer(device=True, cgroup=self.LAUNCH), peer(cgroup=self.LAUNCH)):
            with self.subTest(device=p.device):
                self.assertNotEqual(self.spawn("tree", p).get("code"), "permission")

    def test_the_core_asks_for_the_rest_as_before(self) -> None:
        for kind in ("core", "enter", "supervise"):
            with self.subTest(kind=kind):
                self.assertNotEqual(
                    self.spawn(kind, peer(cgroup=self.CORE)).get("code"), "permission"
                )

    # race-free only because the cgroup judged is the cgroup the child is put in: both are peer.cgroup, read once at connect.
    # A peer that moves to another cgroup after connecting still gets its tree where it was judged (reviews A, F2).
    def test_the_tree_is_placed_in_the_cgroup_that_was_judged(self) -> None:
        class Placed(
            BaseException
        ):  # not an Exception: nothing in run() may swallow it
            pass

        def reread(*_: object) -> NoReturn:
            raise AssertionError("the caller's cgroup was read again after the check")

        placed: list[str] = []

        def procs_of(p: N.Peer) -> NoReturn:
            placed.append(p.cgroup)
            raise Placed

        p = peer(cgroup=self.LAUNCH)  # this test process's own cgroup is another one
        fds = [
            os.open(os.devnull, os.O_RDWR) for _ in range(3)
        ]  # stdin, stdout, stderr
        for fd in fds:
            self.addCleanup(os.close, fd)
        spawn = N.Spawn("tree", {"argv": ["/w/worker.py"], "nfds": 0}, fds, p)
        self.assertIs(spawn.peer, p)
        with (
            mock.patch.object(N, "cgroup_and_nnp", reread),
            mock.patch.object(N, "classify", reread),
            mock.patch.object(N, "cgroup_procs_of", procs_of),
            self.assertRaises(Placed),
        ):
            spawn.run(1000, 1000, "nobody", "/nonexistent", -1)
        self.assertEqual(placed, [self.LAUNCH])

        # and op_spawn itself reads nothing again on the way to the fork (namespace and stand-in stubbed so it gets there)
        class Forked(BaseException):
            pass

        forked: list[str] = []

        def fork() -> NoReturn:
            forked.append(p.cgroup)
            raise Forked

        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        with (
            mock.patch.object(
                N, "account_of", lambda _p: (1000, 1000, "acct", "/nonexistent")
            ),
            mock.patch.object(N, "ns_alive", lambda _uid: True),
            mock.patch.object(N, "register_standin", lambda *_: None),
            mock.patch.object(N, "cgroup_and_nnp", reread),
            mock.patch.object(N, "classify", reread),
            mock.patch.object(N.os, "fork", fork),
            self.assertRaises(Forked),
        ):
            N.op_spawn(a, p, {"kind": "tree", "argv": ["/w/worker.py"], "nfds": 0}, fds)
        self.assertEqual(forked, [self.LAUNCH])

    def test_only_the_units_own_name_counts(
        self,
    ) -> None:  # a look-alike unit name is not the core's
        for cgroup in (
            self.CORE.replace("frostline-core.service", "frostline-core.service.d"),
            self.CORE.replace("frostline-core.service", "my-frostline-core.service"),
            self.CORE.replace("frostline-core.service", "frostline-core.scope"),
        ):
            with self.subTest(cgroup=cgroup):
                self.assertNotEqual(
                    self.spawn("tree", peer(cgroup=cgroup)).get("code"), "permission"
                )

    def test_an_unknown_kind_is_refused(self) -> None:
        self.assertIn("unknown kind", self.spawn("shell", peer()).get("refused", ""))


class Programs(unittest.TestCase):
    def test_only_the_kits_python_tools_run(self) -> None:
        tool = str(TOOLS / "frostline_tree.py")
        self.assertEqual(
            N.allowed_program(["/usr/bin/python3", "-B", tool, "cleanup"])[:2],
            ["/usr/bin/python3", "-B"],
        )
        for bad in (
            ["/bin/sh", "-c", "id"],
            ["/usr/bin/python3", "-c", "import os"],
            ["/usr/bin/python3", "-B", "/tmp/x.py"],
            ["/usr/bin/env", "true"],
            ["/usr/bin/python3"],
            [],
        ):
            with self.assertRaises(N.Refused):
                N.allowed_program(bad)

    def test_a_core_restart_carries_every_stored_channel(self) -> None:
        """the core's stand-in hands nsd the socket and every control channel systemd stored (FileDescriptorStoreMax): nsd reads
        them all in one request and spawns the core with them; any other spawn carries at most proto.MAX_FDS"""
        unit = (TOOLS.parent / "kit/systemd/frostline-core.service").read_text()
        (store,) = [
            int(line.split("=", 1)[1])
            for line in unit.splitlines()
            if line.startswith("FileDescriptorStoreMax=")
        ]
        listen = (
            TOOLS.parent.parent / "go/api/local/listen.go"
        ).read_text()  # the core's own bound on LISTEN_FDS
        self.assertIn(f"const maxPassed = 1 + {store}\n", listen)
        nfds = 1 + store  # the socket and every stored channel
        self.assertLessEqual(3 + nfds, proto.SCM_MAX_FD)
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        sent = [os.open("/dev/null", os.O_RDONLY) for _ in range(3 + nfds)]
        try:
            proto.send_frame(a, {"op": "spawn"}, sent)
        finally:
            for fd in sent:
                os.close(fd)
        _, fds = N.read_request(b)
        try:
            self.assertEqual(len(fds), 3 + nfds)
            N.Spawn("core", {"argv": ["serve"], "nfds": nfds}, fds, peer())
            for kind in ("supervise", "tree"):
                with self.assertRaises(N.Refused):
                    N.Spawn(kind, {"argv": ["a"], "nfds": nfds}, fds, peer())
        finally:
            for fd in fds:
                os.close(fd)

    def test_a_spawn_request_has_a_shape(self) -> None:
        p = peer()
        for bad in (
            {"argv": "ls"},
            {"argv": ["a", 1]},
            {"argv": ["a"], "env": {"A=B": "x"}},
            {"argv": ["a"], "env": {"A": 1}},
            {"argv": ["a"], "cwd": "relative"},
            {"argv": ["a"], "stdout": "x\0y"},
        ):
            with self.assertRaises(N.Refused):
                N.Spawn("core", {"nfds": 0, **bad}, [0, 1, 2], p)
        with self.assertRaises(
            N.Refused
        ):  # stdin, stdout, stderr and exactly nfds more
            N.Spawn("core", {"argv": [], "nfds": 1}, [0, 1, 2], p)
        spawn = N.Spawn("core", {"argv": ["serve"], "nfds": 0}, [0, 1, 2], p)
        self.assertTrue(
            spawn.argv[0].endswith("/libexec/frostline-core")
        )  # the program is the kit's, never the caller's
        self.assertEqual(
            N.Spawn("supervise", {"argv": ["a"], "nfds": 0}, [0, 1, 2], p).argv[-2:],
            ["host", "a"],
        )

    TOOL = str(TOOLS / "frostline_tree.py")

    def tree(self, argv: list[str], **extra: object) -> N.Spawn:
        return N.Spawn("tree", {"argv": argv, "nfds": 0, **extra}, [0, 1, 2], peer())

    def test_a_tree_runs_the_services_own_program_whatever_the_client_names(
        self,
    ) -> None:
        """REVIEW-tenancy-arch-1201 1b: `spawn tree` took /usr/bin/env or python3 and any argv. The program is now fixed here (the kit's
        frostline_tree.py `tree`, by python3), and the client names only a worker script and its arguments."""
        spawn = self.tree(["/var/lib/frostline/controller-runs/x/worker.py", "a", "b"])
        self.assertEqual(
            spawn.argv,
            [
                "/usr/bin/python3",
                "-B",
                "-E",
                self.TOOL,
                "tree",
                "/usr/bin/python3",
                "-B",
                "-I",
                "/var/lib/frostline/controller-runs/x/worker.py",
                "a",
                "b",
            ],
        )
        for bad in (
            ["/usr/bin/env", "true"],
            ["/usr/bin/env", "A=B", "/bin/sh"],
            ["/bin/sh", "-c", "id"],
            ["/usr/bin/python3", "-c", "import os"],
            ["/usr/bin/python3", "-B", "-I", "/tmp/x.py"],
            ["relative.py"],
            ["/tmp/not-python"],
            ["-c", "/x.py"],
            [],
        ):
            with self.assertRaises(N.Refused, msg=bad):
                self.tree(bad)

    def test_a_tree_environment_is_typed_and_bounded(self) -> None:
        worker = ["/w.py"]
        self.assertEqual(self.tree(worker).tree_env, {})
        self.assertEqual(
            self.tree(worker, tree_env={"PATH": "/usr/bin", "TMPDIR": "/t"}).tree_env,
            {"PATH": "/usr/bin", "TMPDIR": "/t"},
        )
        for bad in (
            {"LD_PRELOAD": "/x.so"},
            {"LD_LIBRARY_PATH": "/x"},
            {"FROSTLINE_NSGUARD": "0"},
            {"FROSTLINE_NSGUARD_HIDDEN": "/"},
            {"A=B": "x"},
            {"1A": "x"},
            {"": "x"},
            {"A": 1},
            {"A": "x\0y"},
            ["A=B"],
            {f"V{i}": "x" for i in range(N.MAX_TREE_ENV + 1)},
            {"BIG": "x" * (N.MAX_TREE_ENV_BYTES + 1)},
        ):
            with self.assertRaises(N.Refused, msg=bad):
                self.tree(worker, tree_env=bad)

    def test_a_tree_is_told_who_its_account_is(self) -> None:
        env = N.tree_env(
            "ana",
            "/home/ana",
            {"TMPDIR": "/t"},
            {"FROSTLINE_NSGUARD": "1", "FROSTLINE_ORIGIN_MNT_NS": "mnt:[1]"},
        )
        self.assertEqual(
            env,
            {
                "PATH": "/usr/bin:/bin",
                "LANG": "C",
                "HOME": "/home/ana",
                "USER": "ana",
                "LOGNAME": "ana",
                "TMPDIR": "/t",
                "FROSTLINE_NSGUARD": "1",
            },
        )

    def test_the_callers_loader_variables_are_dropped(self) -> None:
        env = N.clean_env(
            {
                "LD_PRELOAD": "/tmp/x.so",
                "PYTHONPATH": "/tmp",
                "PATH": "/usr/bin",
                "LD_LIBRARY_PATH": "/x",
            },
            {"A": "1"},
        )
        self.assertEqual(env, {"PATH": "/usr/bin", "A": "1"})


class MountDrop(unittest.TestCase):
    """REVIEW-tenancy-arch-1201 1b: `op_mount` ran frostline_mount.mount_verb as root with every capability after the join (the safety of
    a mount rested on open_walk's owner checks in a tree the account writes). It now becomes the account with only CAP_SYS_ADMIN
    (and CAP_SETPCAP, which the other paths keep until they exec) first, as every other path that mounts."""

    def run_mount(
        self, become_raises: bool = False
    ) -> tuple[dict[str, Any], list[list[Any]]]:
        with scratch_dir() as d:
            log = os.path.join(d, "log")
            os.makedirs(os.path.join(d, "1000"))

            def note(what: str, raises: bool = False) -> Callable[..., int]:
                def call(*args: object, **kwargs: object) -> int:
                    with open(log, "a") as handle:
                        handle.write(
                            json.dumps([what, args, kwargs], default=str) + "\n"
                        )
                    if raises:
                        raise N.Refused("no")
                    return 0

                return call

            with (
                mock.patch.object(
                    N, "account_of", lambda p: (1000, 1001, "acct", "/h")
                ),
                mock.patch.object(N, "ns_alive", lambda uid: True),
                mock.patch.object(N.proto, "RUN_DIR", d),
                mock.patch.object(N, "make_account_dir", N.account_dir),
                mock.patch.object(N, "holder_of", lambda uid: None),
                mock.patch.object(N, "join_ns", note("join")),
                mock.patch.object(N, "become", note("become", become_raises)),
                mock.patch.object(N.frostline_mount, "mount_verb", note("mount_verb")),
            ):
                reply = N.op_mount(
                    mock.Mock(),
                    peer(),
                    {"argv": ["umount", "/var/lib/frostline/dn-12345678/p"]},
                    [],
                )
            events = []
            if os.path.exists(log):
                with open(log) as handle:
                    events = [json.loads(line) for line in handle]
            assert (
                reply is not None
            )  # an umount attaches nothing: op_mount answers it with its reply
            return reply, events

    def test_the_mount_runs_as_the_account_with_only_cap_sys_admin(self) -> None:
        reply, events = self.run_mount()
        self.assertEqual(reply["rc"], 0, reply)
        self.assertEqual(
            [e[0] for e in events], ["join", "become", "mount_verb"]
        )  # joined, dropped, only then mounted
        become = events[1]
        self.assertEqual(become[1], [1000, 1001, "acct"])
        self.assertIs(become[2]["groups"], False)  # no supplementary group
        self.assertEqual(become[2]["caps"], [N.CAP_SYS_ADMIN])
        self.assertEqual(
            events[2][1][2:], [1000, 1001]
        )  # mount_verb gets the account's uid and gid

    def test_a_drop_that_fails_runs_no_mount(self) -> None:
        reply, events = self.run_mount(become_raises=True)
        self.assertEqual(reply["rc"], 2)
        self.assertIn("no", reply["err"])
        self.assertEqual([e[0] for e in events], ["join", "become"])


@unittest.skipUnless(os.geteuid() == 0, "needs root (the privileges are real)")
class MountDropAsRoot(unittest.TestCase):
    """The same property with real ids, in a mount namespace of the test's own: the drop closes folders the account cannot reach, and
    the three mount verbs still work with only CAP_SYS_ADMIN."""

    ACCOUNT = 65534

    def as_account(self, work: Callable[[], object]) -> dict[str, Any]:
        """Run `work` in a child that has its own mount namespace and has become the account the way op_mount does; -> what it
        returned (JSON) or raised, and what it wrote to stderr."""
        r, w = os.pipe()
        pid = os.fork()
        if pid == 0:
            out: dict[str, Any] = {}
            err = io.StringIO()
            try:
                os.unshare(N.CLONE_NEWNS)
                N.mount("none", "/", None, N.MS_REC | N.MS_PRIVATE)
                N.become(
                    self.ACCOUNT,
                    self.ACCOUNT,
                    "nobody",
                    groups=False,
                    caps=(N.CAP_SYS_ADMIN,),
                )
                with contextlib.redirect_stderr(err):
                    try:
                        out["value"] = work()
                    except SystemExit as stop:
                        out["exit"] = stop.code
            except BaseException as e:  # noqa: BLE001
                out["error"] = repr(e)
            finally:
                out["stderr"] = err.getvalue()
                os.write(w, json.dumps(out, default=str).encode())
                os._exit(0)
        os.close(w)
        os.waitpid(pid, 0)
        data = os.read(r, 1 << 16)
        os.close(r)
        return dict(json.loads(data))

    def state(self, d: str) -> tuple[str, str]:
        os.chmod(d, 0o755)
        private = os.path.join(d, "dn-12345678")
        prefix = os.path.join(private, "p")
        os.mkdir(private, 0o700)
        os.mkdir(prefix, 0o700)
        os.chown(prefix, self.ACCOUNT, self.ACCOUNT)  # the account's own folder
        return private, prefix

    def test_a_root_only_folder_on_the_way_is_not_reachable_as_the_account(
        self,
    ) -> None:
        import frostline_mount as fm

        with scratch_dir() as d:
            private, prefix = self.state(
                d
            )  # private: root's, closed, with the account's folder inside
            fd = fm.open_walk(
                Path(d), Path(prefix), self.ACCOUNT
            )  # root reaches it: this is what the drop closes
            os.close(fd)
            got = self.as_account(
                lambda: fm.mount_verb(
                    ["tmpfs", prefix, str(256 << 20)],
                    Path(d),
                    self.ACCOUNT,
                    self.ACCOUNT,
                )
            )
            self.assertEqual(got.get("exit"), 2, got)
            self.assertIn("Permission denied", got["stderr"])
            self.assertFalse(any(point == prefix for point, *_ in N.mountinfo_rows()))

    def test_the_verbs_still_work_as_the_account_with_only_cap_sys_admin(self) -> None:
        import frostline_mount as fm

        fm.IN_HOLDER = True
        try:
            with scratch_dir() as d:
                private, prefix = self.state(d)
                os.chmod(
                    private, 0o755
                )  # reachable: the way the account's own state is

                def mount_then_umount() -> list[object]:
                    rc1 = fm.mount_verb(
                        ["tmpfs", prefix, str(256 << 20)],
                        Path(d),
                        self.ACCOUNT,
                        self.ACCOUNT,
                    )
                    mounted = any(point == prefix for point, *_ in N.mountinfo_rows())
                    rc2 = fm.mount_verb(
                        ["umount", prefix], Path(d), self.ACCOUNT, self.ACCOUNT
                    )
                    gone = not any(point == prefix for point, *_ in N.mountinfo_rows())
                    return [rc1, mounted, rc2, gone]

                got = self.as_account(mount_then_umount)
                self.assertEqual(got.get("value"), [0, True, 0, True], got)
        finally:
            fm.IN_HOLDER = False

    def test_the_drop_keeps_exactly_the_mount_capability(self) -> None:
        got = self.as_account(
            lambda: [
                os.geteuid(),
                N.cap_sets()["CapEff"],
                N.cap_sets()["CapPrm"],
                N.cap_sets()["CapInh"],
            ]
        )
        want = 1 << N.CAP_SYS_ADMIN
        self.assertEqual(got.get("value"), [self.ACCOUNT, want, want, 0], got)


class Cgroups(unittest.TestCase):
    def test_a_process_is_placed_only_in_the_callers_own_user_cgroup(self) -> None:
        self.assertTrue(
            N.cgroup_procs_of(peer()).endswith("/session-1.scope/cgroup.procs")
        )
        for bad in (
            "/system.slice/cron.service",
            "/",
            "",
            "/user.slice/../system.slice/x",
        ):
            with self.assertRaises(N.Refused):
                N.cgroup_procs_of(peer(cgroup=bad))


def unused() -> socket.socket:
    """The connection of an operation that is refused or answered before it reads or writes one."""
    return mock.create_autospec(socket.socket, instance=True)


class OneNamespaceAnAccount(unittest.TestCase):
    """The namespace is the account's: no caller's environment moves it or ends it. 4.38.18: a call under another HOME removed the
    account's namespace (or replaced it with one for the other folder), and every later launch hung until the core was restarted."""

    HOME = "/home/someone"
    OWN = "/home/someone/.local/state/frostline"
    FOREIGN = (
        "/tmp/other-home/.local/state/frostline",
        "/home/someone",
        "/var/lib/frostline",
        "relative/state",
        7,
    )

    def account(self) -> contextlib.AbstractContextManager[object]:
        return mock.patch.object(
            N, "account_of", return_value=(1000, 1000, "someone", self.HOME)
        )

    def test_the_state_folder_is_the_accounts_own(self) -> None:
        for named in (
            None,
            self.OWN,
            self.OWN + "/",
            "/home//someone/./.local/state/frostline",
        ):
            self.assertEqual(N.own_state(named, self.HOME), self.OWN, named)
        with (
            scratch_dir() as d
        ):  # a path the caller chose is never walked: another name of the folder is refused (REVIEW-2112 2)
            os.makedirs(os.path.join(d, "disk/.local/state/frostline"))
            os.symlink(os.path.join(d, "disk"), os.path.join(d, "home"))
            with (
                mock.patch.object(N.os.path, "realpath") as walked,
                self.assertRaises(N.Refused),
            ):
                N.own_state(
                    os.path.join(d, "disk/.local/state/frostline"),
                    os.path.join(d, "home"),
                )
            walked.assert_not_called()
        for named in self.FOREIGN:
            with self.assertRaises(N.Refused) as no:
                N.own_state(named, self.HOME)
            self.assertEqual(no.exception.code, "state", named)

    def test_a_request_that_names_another_folder_touches_nothing(self) -> None:
        for named in self.FOREIGN:
            with (
                self.account(),
                mock.patch.object(N, "ensure_ns") as ensure,
                mock.patch.object(N, "down_ns") as down,
                mock.patch.object(N, "ns_alive", return_value=True),
                mock.patch.object(N, "Spawn") as spawn,
            ):
                with self.assertRaises(N.Refused):
                    N.op_up(unused(), peer(), {"state": named}, [])
                for kind in ("core", "enter"):
                    with self.assertRaises(N.Refused):
                        N.op_spawn(unused(), peer(), {"kind": kind, "state": named}, [])
                ensure.assert_not_called()
                down.assert_not_called()
                spawn.assert_not_called()

    def test_a_device_supervisor_gets_the_oom_score_of_its_members_share(self) -> None:
        """DESIGN-mem-borrow: when memory runs out the kernel ends a device before a core or a box service, and a device that runs past
        its member's share (borrowed) before one inside it. The supervisor's score is what its trees copy."""
        for borrowed, over, want in (
            (False, False, ARB.OOM_DEVICE),
            (True, False, ARB.OOM_BORROWED),
            (False, True, ARB.OOM_BORROWED),
        ):
            with (
                self.account(),
                mock.patch.object(N, "check_kit"),
                mock.patch.object(N, "ns_alive", return_value=True),
                mock.patch.object(N, "Spawn") as spawn,
                mock.patch.object(N, "register_standin", return_value=None),
                mock.patch.object(ARB, "take_slot", return_value=("/x", borrowed)),
                mock.patch.object(ARB, "release_slot"),
                mock.patch.object(ARB, "over_share", return_value=over),
                mock.patch.object(
                    N.os, "pipe2", side_effect=RuntimeError("no fork in a test")
                ),
            ):
                with self.assertRaises(RuntimeError):
                    N.op_spawn(
                        unused(), peer(), {"kind": "supervise", "device": "d1"}, []
                    )
                self.assertEqual(spawn.return_value.oom, str(want))

    def test_up_builds_for_the_accounts_own_folder_named_or_not(self) -> None:
        for req in ({}, {"state": self.OWN}):
            with (
                self.account(),
                mock.patch.object(N, "ensure_ns", return_value={}) as ensure,
            ):
                self.assertTrue(N.op_up(unused(), peer(), req, [])["ok"])
            ensure.assert_called_once_with(1000, 1000, "someone", self.OWN)

    @contextlib.contextmanager
    def other_kits_namespace(
        self, build: BaseException | Callable[..., dict[str, object]]
    ) -> Generator[tuple[mock.MagicMock, Path]]:
        """ensure_ns finds a live namespace of another kit (holder 4242); `build` is its builder. -> (end_holder, the record)."""
        with scratch_dir() as d:
            record = Path(d, "record.json")
            record.write_text(json.dumps({"kit": "/old/kit"}))
            with (
                mock.patch.object(N, "account_dir", return_value=d),
                mock.patch.object(N, "make_account_dir"),
                mock.patch.object(N, "holder_of", return_value=4242),
                mock.patch.object(N, "_build_and_bind", side_effect=build),
                mock.patch.object(N, "end_holder") as end,
            ):
                yield end, record

    def test_a_build_that_fails_leaves_the_account_the_namespace_it_had(self) -> None:
        with self.other_kits_namespace(N.Refused("no state folder")) as (end, record):
            with self.assertRaises(N.Refused):
                N.ensure_ns(1000, 1000, "someone", self.OWN)
            end.assert_not_called()
            self.assertTrue(record.exists())

    def test_a_running_core_keeps_its_namespace_until_it_starts_again(self) -> None:
        built: list[str] = []

        def build(*_: object) -> dict[str, object]:
            built.append("new")
            return {"holder": 5}

        with self.other_kits_namespace(build) as (end, record):
            running = record.with_name("core")
            running.write_text(f"{os.getpid()} {N.start_time(os.getpid())}")
            # a plain `up` (REVIEW-2112 1: a team or account change) leaves the core where it is
            self.assertEqual(
                N.ensure_ns(1000, 1000, "someone", self.OWN), {"kit": "/old/kit"}
            )
            self.assertEqual((built, end.call_count), ([], 0))
            # the core's own start replaces it
            N.ensure_ns(1000, 1000, "someone", self.OWN, for_core=True)
            self.assertEqual((built, end.call_count), (["new"], 1))
            # and with no core running, so does a plain `up`
            running.write_text(f"{os.getpid()} 1")
            N.ensure_ns(1000, 1000, "someone", self.OWN)
            self.assertEqual(built, ["new", "new"])

    def test_a_new_account_with_a_deleted_ones_number_gets_a_namespace_of_its_own(
        self,
    ) -> None:
        """`userdel` alone leaves the namespace. The next account with that number, name and path was given it: its state folder is the deleted
        one, no view could be mounted there, and the core of the new account never started."""
        same = {"kit": N.KIT, "state_arg": self.OWN, "name": "someone"}
        real = open
        for suffix, new in (("//deleted", 1), ("", 0)):
            built: list[object] = []
            row = f"9 1 8:1 {self.OWN}{suffix} {N.STATE_TARGET} rw - ext4 /dev/x rw\n"

            def table(path: Any, *a: Any, row: str = row, **k: Any) -> Any:  # noqa: ANN401
                return (
                    io.StringIO(row)
                    if path == "/proc/4242/mountinfo"
                    else real(path, *a, **k)
                )

            def build(*a: object, built: list[object] = built) -> dict[str, object]:
                built.append(a)
                return {"holder": 5}

            with (
                self.other_kits_namespace(build) as (end, record),
                mock.patch.object(N, "open", table, create=True),
                mock.patch.object(N, "refresh_ns", return_value=0),
                mock.patch.object(N, "pool_id", return_value=None),
                mock.patch.object(ARB, "holds_any", return_value=True),
            ):
                record.write_text(json.dumps(same))
                N.ensure_ns(1000, 1000, "someone", self.OWN, for_core=True)
                self.assertEqual((len(built), end.call_count), (new, new), suffix)

    def test_roots_settings_reach_the_namespace_at_the_next_core_start(self) -> None:
        """root's settings files are copied into the namespace when it is built; a live namespace with older copies is built again
        at the next start of the core, never under devices that run (MEASURED 12-07 lab 8: a policy written, nsd and core
        restarted, the namespace's /etc/frostline unchanged until a reboot)."""
        built: list[dict[str, str]] = []
        settings = {"frame-step": "16\n"}

        def build(*_: object) -> dict[str, object]:
            built.append(dict(settings))
            return dict(current, settings=N.settings_digest(settings))

        with scratch_dir() as d:
            current = {
                "kit": N.KIT,
                "pool": N.pool_id(),
                "name": "someone",
                "state_arg": self.OWN,
                "net": 0,
                "team": False,
                "settings": N.settings_digest(settings),
            }
            Path(d, "record.json").write_text(json.dumps(current))
            with (
                mock.patch.object(N, "account_dir", return_value=d),
                mock.patch.object(N, "make_account_dir"),
                mock.patch.object(N, "ns_alive", return_value=True),
                mock.patch.object(N, "holder_of", return_value=4242),
                mock.patch.object(N, "refresh_ns"),
                mock.patch.object(N, "core_runs", return_value=False),
                mock.patch.object(N, "admin_files", side_effect=lambda: dict(settings)),
                mock.patch.object(N.ARB, "net_of", return_value=0),
                mock.patch.object(N.ARB, "is_team_box", return_value=False),
                mock.patch.object(N.ARB, "holds_any", return_value=False) as holds,
                mock.patch.object(N, "_build_and_bind", side_effect=build),
                mock.patch.object(N, "end_holder") as end,
            ):
                N.ensure_ns(1000, 1000, "someone", self.OWN, for_core=True)
                self.assertEqual(
                    (built, end.call_count), ([], 0)
                )  # same settings: the live one stays
                settings["warm-pool"] = "1\n"
                holds.return_value = True  # a device runs: taken after it ends
                N.ensure_ns(1000, 1000, "someone", self.OWN, for_core=True)
                self.assertEqual(built, [])
                holds.return_value = False
                N.ensure_ns(1000, 1000, "someone", self.OWN, for_core=True)
                self.assertEqual(built, [{"frame-step": "16\n", "warm-pool": "1\n"}])
                end.assert_called_once_with(4242)
        self.assertNotEqual(
            N.settings_digest({"run": "a"}), N.settings_digest({"ksm": "a"})
        )  # a file's name counts, not only its text
        self.assertEqual(N.settings_digest({}), N.settings_digest({}))
        with (
            mock.patch.object(N.ARB, "net_of", return_value=0),
            mock.patch.object(N.ARB, "is_team_box", return_value=False),
        ):  # the record a build writes carries the digest of the files it copied (without it every core start builds again)
            made = N.ns_record(1000, 1000, "/s", N.KIT, [], [], None, {"run": "off\n"})
        self.assertEqual(made["settings"], N.settings_digest({"run": "off\n"}))

    def test_an_update_or_a_replaced_pool_folder_makes_a_new_namespace_at_the_next_core_start(
        self,
    ) -> None:
        """root 12-13 F1/F2: a bind follows the inode. `frostline update` restarts nsd on the new kit (userns-setup.sh) and then the
        core (install.sh install_user_units); the core's start finds a namespace of another kit path, made by the old service with
        no pool folder, and makes a new one. A pool folder the admin replaced on the host is not the one bound: the next start of
        the core makes a new one too. Both even while devices run; a call that is not the core's start leaves the running core's."""
        with scratch_dir() as d:
            pool = os.path.join(d, "pool")
            os.mkdir(pool)
            old = {
                "kit": "/old/kit",  # an older kit: its service bound no pool folder, so its record has no `pool`
                "name": "someone",
                "state_arg": self.OWN,
                "net": 0,
                "team": False,
                "settings": N.settings_digest({}),
            }
            record = Path(d, "record.json")
            record.write_text(json.dumps(old))
            with (
                mock.patch.object(N, "POOL_DIR", pool),
                mock.patch.object(N, "account_dir", return_value=d),
                mock.patch.object(N, "make_account_dir"),
                mock.patch.object(N, "ns_alive", return_value=True),
                mock.patch.object(N, "holder_of", return_value=4242),
                mock.patch.object(N, "refresh_ns"),
                mock.patch.object(N, "core_runs", return_value=True),
                mock.patch.object(N, "admin_files", return_value={}),
                mock.patch.object(N.ARB, "net_of", return_value=0),
                mock.patch.object(N.ARB, "is_team_box", return_value=False),
                mock.patch.object(
                    N.ARB, "holds_any", return_value=True
                ),  # a standby runs in it
                mock.patch.object(N, "_build_and_bind", return_value={}) as build,
                mock.patch.object(N, "end_holder") as end,
            ):
                N.ensure_ns(1000, 1000, "someone", self.OWN)
                self.assertEqual(
                    (build.call_count, end.call_count), (0, 0)
                )  # not the core's start: its core stays in it
                N.ensure_ns(1000, 1000, "someone", self.OWN, for_core=True)
                self.assertEqual((build.call_count, end.call_count), (1, 1))
                made = dict(old, kit=N.KIT, pool=N.pool_id())
                record.write_text(json.dumps(made))
                N.ensure_ns(1000, 1000, "someone", self.OWN, for_core=True)
                self.assertEqual(
                    build.call_count, 1
                )  # the folder bound is the host's: it stays
                bound = os.open(
                    pool, os.O_RDONLY | os.O_DIRECTORY
                )  # as the bind holds it
                self.addCleanup(os.close, bound)
                os.rmdir(pool)
                os.mkdir(pool)  # the admin's rm -r and mkdir
                N.ensure_ns(1000, 1000, "someone", self.OWN, for_core=True)
                self.assertEqual((build.call_count, end.call_count), (2, 2))
            with (
                mock.patch.object(N, "POOL_DIR", pool),
                mock.patch.object(N.ARB, "net_of", return_value=0),
                mock.patch.object(N.ARB, "is_team_box", return_value=False),
            ):
                self.assertEqual(
                    N.ns_record(1000, 1000, "/s", N.KIT, [], [], None, {})["pool"],
                    N.pool_id(),
                )
                self.assertIsNotNone(N.pool_id())

    def test_a_settings_file_that_is_not_text_reaches_the_namespace(self) -> None:
        """a root file that is not UTF-8 must not stop every core start (it raised ValueError), nor be dropped: a `run` file the
        host reads as a policy error would turn Code Mode on inside the namespace if it were left out."""
        with scratch_dir() as d:
            Path(d, "run").write_bytes(b"\xff\xfe")
            Path(d, "ksm").write_text("1\n")
            real = os.lstat

            def as_root(p: str) -> os.stat_result:
                st = real(p)
                return os.stat_result((st.st_mode & ~0o022, *st[1:4], 0, *st[5:]))

            with (
                mock.patch.object(N, "ETC", d),
                mock.patch.object(N, "check_root_path"),
                mock.patch.object(N.os, "lstat", side_effect=as_root),
            ):
                self.assertEqual(N.admin_files(), {"run": "\ufffd\ufffd", "ksm": "1\n"})

    def test_a_single_use_machines_records_off_reaches_the_namespace_only_as_roots(
        self,
    ) -> None:
        """SEC-3454 F1: the core reads /etc/frostline/readahead in the account's namespace, whose /etc/frostline is a copy of root's
        settings: the file is one of them, and one that is not root's is left out."""
        self.assertIn("readahead", N.ADMIN_FILES)
        with scratch_dir() as d:
            Path(d, "readahead").write_text("off\n")
            real = os.lstat
            for uid, want in ((0, {"readahead": "off\n"}), (1000, {})):

                def owned(p: str, uid: int = uid) -> os.stat_result:
                    st = real(p)
                    return os.stat_result((st.st_mode & ~0o022, *st[1:4], uid, *st[5:]))

                with (
                    self.subTest(uid=uid),
                    mock.patch.object(N, "ETC", d),
                    mock.patch.object(N, "check_root_path"),
                    mock.patch.object(N.os, "lstat", side_effect=owned),
                ):
                    self.assertEqual(N.admin_files(), want)

    def test_the_compiler_lane_setting_reaches_the_namespace_only_as_roots(
        self,
    ) -> None:
        """A4: a device's pbrec finds the lane by /etc/frostline/native-build; the namespace's /etc/frostline is a copy of root's
        settings, so the file is one of them, and one that is not root's (or is writable by others) is left out. The folder it
        names is judged too: one an account could write, a file or a path with a link or .. in it is left out."""
        real_check, real_lstat = N.check_root_path, os.lstat
        with scratch_dir() as d, scratch_dir() as lane:

            def owner(uid: int, mode_off: int) -> Callable[[str], os.stat_result]:
                def lstat(p: str) -> os.stat_result:
                    st = real_lstat(p)
                    if not str(p).startswith(d + "/"):
                        return st
                    return os.stat_result(
                        ((st.st_mode & ~0o022) | mode_off, *st[1:4], uid, *st[5:])
                    )

                return lstat

            def check(p: str, owners: tuple[int, ...] = (0,)) -> str:
                # ETC is a scratch folder here; every other path is judged for real
                return p if p == d else real_check(p, owners)

            for uid, mode_off, named, want in (
                (0, 0, "/usr/bin", True),
                (1000, 0, "/usr/bin", False),
                (0, 0o002, "/usr/bin", False),
                (
                    0,
                    0,
                    lane,
                    False,
                ),  # a folder an account can write: below the scratch root, which others can write
                (0, 0, "/usr/bin/env", False),  # a file
                (0, 0, "/usr/../usr/bin", False),
                (0, 0, "/no/such/lane", False),
            ):
                Path(d, "native-build").write_text(named + "\n")
                with (
                    self.subTest(uid=uid, mode=oct(mode_off), named=named),
                    mock.patch.object(N, "ETC", d),
                    mock.patch.object(N, "check_root_path", side_effect=check),
                    mock.patch.object(N.os, "lstat", side_effect=owner(uid, mode_off)),
                ):
                    self.assertEqual(
                        N.admin_files(), {"native-build": named + "\n"} if want else {}
                    )

    def test_the_old_namespace_ends_only_after_the_new_one_stands(self) -> None:
        ended_before: list[int] = []

        def build(*_: object) -> dict[str, object]:
            ended_before.append(end.call_count)
            return {"holder": 5}

        with self.other_kits_namespace(build) as (end, _record):
            self.assertEqual(
                N.ensure_ns(1000, 1000, "someone", self.OWN), {"holder": 5}
            )
            end.assert_called_once_with(4242)
        self.assertEqual(ended_before, [0])


class Server(unittest.TestCase):
    """handle(): one connection, in a thread here (the real service forks a worker)."""

    def talk(self, req: dict[str, Any], root_socket: bool = False) -> dict[str, Any]:
        a, b = socket.socketpair()
        t = threading.Thread(target=N.handle, args=(b, root_socket), daemon=True)
        t.start()
        a.settimeout(10)  # a service that says nothing is a failure, not a wait
        proto.send_frame(a, req)
        reply, _ = proto.recv_frame(a)
        t.join(5)
        return reply

    def test_hello_names_the_caller_and_the_kit(self) -> None:
        reply = self.talk({"v": 1, "op": "hello"})
        self.assertTrue(reply["ok"])
        self.assertEqual(reply["uid"], os.getuid())
        self.assertEqual(reply["kit"], N.KIT)
        self.assertEqual(reply["class"], "account" if os.getuid() else "root")

    def test_a_version_or_operation_the_service_does_not_know_is_refused(self) -> None:
        self.assertEqual(self.talk({"v": 2, "op": "hello"})["code"], "protocol")
        self.assertEqual(self.talk({"v": 1, "op": "shell"})["code"], "protocol")

    def test_descriptors_on_an_operation_that_takes_none_are_refused(self) -> None:
        a, b = socket.socketpair()
        t = threading.Thread(target=N.handle, args=(b,), daemon=True)
        t.start()
        r, w = os.pipe()
        proto.send_frame(a, {"v": 1, "op": "hello"}, [r])
        reply, _ = proto.recv_frame(a)
        t.join(5)
        os.close(r)
        os.close(w)
        self.assertFalse(reply["ok"])

    def failing(
        self, error: Exception, before: Callable[[], object] = str
    ) -> contextlib.AbstractContextManager[object]:
        """hello fails with ERROR, once BEFORE has run"""

        def handler(*_: object) -> NoReturn:
            before()
            raise error

        hello = types.SimpleNamespace(handler=handler, who=lambda _: True, fds=False)
        return mock.patch.dict(N.OPS, {"hello": hello})

    def test_a_system_error_of_the_operation_is_said_to_the_caller_and_the_journal(
        self,
    ) -> None:
        for error in (
            FileNotFoundError(errno.ENOENT, "gone", "/run/slot.new"),
            BlockingIOError(errno.EAGAIN, "no process"),
            BrokenPipeError(errno.EPIPE, "a pipe of its own"),
            KeyError(),
        ):
            with (
                self.failing(error),
                contextlib.redirect_stderr(io.StringIO()) as journal,
            ):
                reply = self.talk({"v": 1, "op": "hello"})
            self.assertEqual(
                reply,
                {
                    "ok": False,
                    "code": "internal",
                    "err": "internal error (journalctl -u frostline-nsd)",
                },
            )  # and no path: it may be another member's
            self.assertIn(
                f"worker error in hello: {type(error).__name__}: {error}",
                journal.getvalue(),
            )

    def test_a_connection_that_ended_is_no_error_of_the_service(self) -> None:
        for error in (
            BrokenPipeError(errno.EPIPE, "closed"),
            FileNotFoundError(errno.ENOENT, "gone", "/proc/1/ns/mnt"),
        ):
            a, b = socket.socketpair()
            self.addCleanup(b.close)
            proto.send_frame(a, {"v": 1, "op": "hello"})
            with (
                self.failing(error, a.close),
                contextlib.redirect_stderr(io.StringIO()) as journal,
            ):
                N.handle(b)
            self.assertEqual(journal.getvalue(), "", error)

    @unittest.skipIf(os.getuid() == 0, "the caller here must not be root")
    def test_root_operations_are_refused_on_the_shared_socket_and_to_non_root(
        self,
    ) -> None:
        for op in sorted(N.ARB.ROOT_OPS):
            shared = self.talk({"v": 1, "op": op})
            self.assertFalse(shared["ok"], op)
            self.assertEqual(shared["code"], "permission", op)
            root_socket = self.talk({"v": 1, "op": op}, root_socket=True)
            self.assertFalse(root_socket["ok"], op)
            self.assertEqual(root_socket["code"], "permission", op)

    @unittest.skipIf(os.getuid() == 0, "the caller here must not be root")
    def test_an_account_may_not_use_the_root_socket_at_all(self) -> None:
        reply = self.talk({"v": 1, "op": "hello"}, root_socket=True)
        self.assertEqual(reply["code"], "permission")

    def test_the_root_operations_are_known_to_the_service_and_the_launcher(
        self,
    ) -> None:
        import frostline_launch as L

        self.assertTrue(N.ARB.ROOT_OPS <= set(N.OPS))
        self.assertEqual(set(L.ARB_ROOT_OPS), set(N.ARB.ROOT_OPS))


class OpenRequests(unittest.TestCase):
    """How many requests may be open at once: a running device holds two of its account's for its whole life."""

    GIB = 1 << 30

    def test_the_count_is_the_cores_own(self) -> None:
        """the core refuses first, in words: both count alike"""
        go = (TOOLS.parents[1] / "go/domain/load/most.go").read_text()
        for line in (
            f"DeviceShare = {N.DEVICE_SHARE >> 20} << 20",
            f"FewestDevices = {N.FEWEST_DEVICES}",
            f"CoreDevices = {N.CORE_DEVICES}",
            f'DevicesFile = "{N.DEVICES_FILE}"',
            f'DevicesWord = "{N.DEVICES_WORD}"',
        ):
            self.assertIn(line, " ".join(go.split()))
        unit = (TOOLS.parent / "kit/systemd/frostline-core.service").read_text()
        self.assertIn(f"FileDescriptorStoreMax={N.CORE_DEVICES}\n", unit)

    def test_an_account_gets_the_devices_that_the_memory_carries(self) -> None:
        for mib, devices in (
            (7885, 47),
            (32012, 47),
            (64 << 10, 96),
            (128 << 10, 192),
            (1 << 20, 248),
        ):
            limit = N.workers_per_uid(mib << 20, False)
            self.assertEqual(
                limit, N.WORKERS_PER_DEVICE * devices + N.PASSING_WORKERS, mib
            )
            held = {pid: 1000 for pid in range(2 * devices)}
            self.assertIsNone(N.too_many(held, 1000, False, limit), mib)

    def test_the_administrator_opens_it_until_the_memory_refuses(self) -> None:
        self.assertEqual(
            N.workers_per_uid(32012 << 20, True), 2 * 248 + N.PASSING_WORKERS
        )
        self.assertEqual(
            N.workers_per_uid(1024 * self.GIB, True), N.MAX_WORKERS_PER_UID
        )

    def test_only_roots_own_file_opens_it(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "devices")
            self.assertFalse(N.devices_opened(path), "no file")

            def says(text: str, mode: int = 0o644) -> bool:
                with open(path, "w") as f:
                    f.write(text)
                os.chmod(path, mode)
                return N.devices_opened(path)

            self.assertTrue(says("memory\n"))
            for text in ("", "on", "200", "memory 200"):
                self.assertFalse(says(text), text)
            self.assertFalse(says("memory", 0o664), "its group may write it")
            self.assertTrue(says("memory"))
            with mock.patch.object(N.os, "geteuid", return_value=os.geteuid() + 1):
                self.assertFalse(N.devices_opened(path), "another account's")
            link = os.path.join(d, "link")
            os.symlink(path, link)
            self.assertFalse(N.devices_opened(link), "a link")

    def test_the_core_may_hold_the_helper_of_every_device_it_can_keep(self) -> None:
        """a device's helper is a process with 5 to 6 threads in the core's own cgroup"""
        unit = (TOOLS.parent / "kit/systemd/frostline-core.service").read_text()
        (tasks,) = [
            int(line.split("=", 1)[1])
            for line in unit.splitlines()
            if line.startswith("TasksMax=")
        ]
        self.assertGreaterEqual(tasks, 512 + 6 * N.CORE_DEVICES)
        self.assertLessEqual(tasks, 4096)  # still a limit: no more than one device's

    def test_an_account_at_its_limit_leaves_room_for_others(self) -> None:
        limit = N.workers_per_uid(1024 * self.GIB, True)
        self.assertLessEqual(limit, N.MAX_WORKERS // 4)
        held = {pid: 1000 for pid in range(limit)}
        why = N.too_many(held, 1000, False, limit)
        assert why is not None
        self.assertIn(f"this account has {limit} open", why)
        self.assertIn("frostline down --device NAME", why)
        self.assertIsNone(N.too_many(held, 1001, False, limit))
        del held[0]  # one that ended makes room again
        self.assertIsNone(N.too_many(held, 1000, False, limit))

    def test_a_machine_that_is_full_serves_root_alone(self) -> None:
        held = {pid: 1000 + pid % 8 for pid in range(N.MAX_WORKERS)}
        why = N.too_many(held, 2000, False, 512)
        assert why is not None
        self.assertIn("all accounts of this machine together", why)
        self.assertIsNone(N.too_many(held, 0, True, 512))

    def test_the_workers_take_little_of_roots_memory(self) -> None:
        for gib in (8, 16, 32, 64, 512):  # about 3 MiB a worker, a sixteenth at most
            for opened in (False, True):
                taken = N.workers_per_uid(gib * self.GIB, opened) * 3 << 20
                self.assertLess(taken, gib * self.GIB / 16, (gib, opened))

    def test_the_service_asks_the_rule_and_says_why(self) -> None:
        """One turn of the accept loop: the connection over the limit is told why and gets no worker."""
        ours, theirs = socket.socketpair()
        self.addCleanup(ours.close)
        listener = mock.Mock()
        listener.accept.side_effect = [(theirs, None), SystemExit]
        with (
            mock.patch.object(N, "check_root_path"),
            mock.patch.object(N.os, "geteuid", return_value=0),
            mock.patch.object(N, "SERVE_PID", None),
            mock.patch.object(N, "SERVER_PID", None),
            mock.patch.object(N, "listening_sockets", return_value=[(listener, False)]),
            mock.patch.object(N, "guard_forwards"),
            mock.patch.object(N, "tick"),
            mock.patch.object(N, "short_due", return_value=False),
            mock.patch.object(N, "notify"),
            mock.patch.object(N.signal, "signal"),
            mock.patch.object(N.select, "select", return_value=([listener], [], [])),
            mock.patch.object(N, "workers_per_uid", return_value=0),
            mock.patch.object(
                N.os, "fork", side_effect=AssertionError("a worker was made")
            ),
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaises(SystemExit),
        ):
            N.serve()
        ours.settimeout(10)
        reply, _ = proto.recv_frame(ours)
        self.assertEqual((reply["ok"], reply["code"]), (False, "busy"))
        self.assertIn("this account has 0 open", reply["err"])


class StandInFolder(unittest.TestCase):
    """#2136: another account must not list an account's stand-ins (launcher pids); the account's core reads one by pid."""

    def test_the_folder_is_not_listable_by_others_and_a_stand_in_is_readable_by_pid(
        self,
    ) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(N, "STANDIN_DIR", tmp),
        ):
            os.makedirs(
                os.path.join(tmp, "1000"), mode=0o755
            )  # left by an older service
            os.chmod(os.path.join(tmp, "1000"), 0o755)
            path = N.register_standin(1000, 4242, 777)
            assert path is not None
            self.assertEqual(path, os.path.join(tmp, "1000", "4242"))
            self.assertEqual(os.stat(os.path.join(tmp, "1000")).st_mode & 0o777, 0o711)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o644)
            self.assertEqual(Path(path).read_text(), "777\n")
            N.register_standin(1001, 1, 2)
            self.assertEqual(os.stat(os.path.join(tmp, "1001")).st_mode & 0o777, 0o711)


class VouchedWhileInLine(unittest.TestCase):
    """A `supervise` that waits in line for a slot stands in its unit as one that runs does, so the service vouches for it from the
    start of its wait: unvouched, it had every other device of the account refused its private files for as long as it waited."""

    ME = os.getpid()

    @contextlib.contextmanager
    def service(
        self, take_slot: Callable[..., tuple[str, bool]]
    ) -> Generator[tuple[Path, N.Peer]]:
        """op_spawn up to its fork, with `take_slot` in place of the wait in line. -> (the caller's vouch, the caller)."""
        caller = peer()
        caller.pid = self.ME
        caller.start = N.start_time(self.ME)
        with (
            scratch_dir() as d,
            mock.patch.object(N, "STANDIN_DIR", d),
            mock.patch.object(N, "check_kit"),
            mock.patch.object(
                N, "account_of", return_value=(1000, 1000, "acct", "/nonexistent")
            ),
            mock.patch.object(N, "own_state", return_value="/nonexistent"),
            mock.patch.object(N, "ns_alive", return_value=True),
            mock.patch.object(N, "Spawn"),
            mock.patch.object(N.os, "getgrouplist", return_value=[1000]),
            mock.patch.object(caller, "alive", return_value=True),
            mock.patch.object(ARB, "take_slot", side_effect=take_slot),
            mock.patch.object(N.os, "fork", side_effect=N.Refused("no fork in a test")),
        ):
            yield Path(d, "1000", str(self.ME)), caller

    def ask(self, caller: N.Peer, kind: str) -> None:
        with self.assertRaises(N.Refused):
            N.op_spawn(unused(), caller, {"kind": kind}, [])

    def test_it_is_vouched_for_while_it_waits_and_not_after_a_refusal(self) -> None:
        seen: list[str] = []

        def wait(*_: object, **__: object) -> tuple[str, bool]:
            seen.append(vouch.read_text())
            raise N.Refused("the box is short of memory")

        with self.service(wait) as (vouch, caller):
            self.ask(caller, "supervise")
            self.assertEqual(seen, [f"{caller.start}\n"])
            self.assertFalse(vouch.exists())

    def test_what_it_runs_beside_the_wait_does_not_end_its_vouch(self) -> None:
        # it writes its place in line through an `enter` of its own, asked for by the same process
        seen: list[bool] = []

        def wait(*_: object, **__: object) -> tuple[str, bool]:
            self.ask(caller, "enter")
            seen.append(vouch.exists())
            return "/x", False

        with self.service(wait) as (vouch, caller):
            self.ask(caller, "supervise")
            self.assertEqual(seen, [True])
            self.assertFalse(vouch.exists())
            self.ask(caller, "enter")  # alone, an enter takes its own away
            self.assertFalse(vouch.exists())

    def test_a_vouch_left_for_another_process_of_that_number_is_replaced(self) -> None:
        with (
            scratch_dir() as d,
            mock.patch.object(N, "STANDIN_DIR", d),
        ):
            self.assertIsNotNone(N.register_standin(1000, 4242, 777))
            self.assertIsNone(N.register_standin(1000, 4242, 777))
            path = N.register_standin(1000, 4242, 778)
            assert path is not None
            self.assertEqual(Path(path).read_text(), "778\n")


class AloneInItsUnit(unittest.TestCase):
    """root 12-10: after a unit's memory kill, cgroup.procs still lists the killed processes when systemd
    starts ExecStopPost. Those that run no more code do not make the stop hook not alone; one that still runs does."""

    ME = 100

    def proc(self, d: str, pid: int, *tasks: tuple[str, int, int, int]) -> None:
        """a fake /proc/PID: per thread (state, flags, SigPnd, ShdPnd)"""
        for i, (state, flags, sigpnd, shdpnd) in enumerate(tasks):
            t = os.path.join(d, str(pid), "task", str(pid + i))
            os.makedirs(t)
            Path(t, "stat").write_text(
                f"{pid + i} (mldr app) {state} 1 1 1 0 -1 {flags} 0 0 0\n"
            )
            Path(t, "status").write_text(
                f"Name:\tmldr\nState:\t{state}\nSigPnd:\t{sigpnd:016x}\nShdPnd:\t{shdpnd:016x}\n"
            )

    def alone(
        self, setup: Callable[[str], None], procs: list[str]
    ) -> tuple[bool, list[str]]:
        # a pid with no fake /proc folder is gone (the real kernel is not asked about the fake's pids)
        with (
            scratch_dir() as d,
            mock.patch.object(N, "PROC", d),
            mock.patch.object(N, "_pid_gone", return_value=True),
        ):
            setup(d)
            return N.alone_in(procs, self.ME)

    def test_a_zombie_does_not_count(self) -> None:
        self.assertEqual(
            self.alone(lambda d: self.proc(d, 200, ("Z", 0, 0, 0)), ["100", "200"]),
            (True, []),
        )

    def test_a_process_already_gone_does_not_count(self) -> None:
        self.assertEqual(self.alone(lambda d: None, ["100", "200"]), (True, []))
        self.assertEqual(  # every thread gone: the task list is empty
            self.alone(
                lambda d: os.makedirs(os.path.join(d, "200", "task")), ["100", "200"]
            ),
            (True, []),
        )
        self.assertEqual(  # a thread that ends while it is read
            self.alone(
                lambda d: os.makedirs(os.path.join(d, "200", "task", "200")),
                ["100", "200"],
            ),
            (True, []),
        )

    def test_a_process_with_sigkill_pending_or_exiting_does_not_count(self) -> None:
        kill = 1 << 8
        for task in (("R", 0, kill, 0), ("D", 0, 0, kill), ("D", N.PF_EXITING, 0, 0)):
            self.assertEqual(
                self.alone(lambda d, t=task: self.proc(d, 200, t), ["100", "200"]),
                (True, []),
                task,
            )

    def test_a_live_process_still_refuses(self) -> None:
        self.assertEqual(
            self.alone(lambda d: self.proc(d, 200, ("S", 0, 0, 0)), ["100", "200"]),
            (False, ["200"]),
        )
        # another signal pending (SIGTERM) is not the end of it
        self.assertEqual(
            self.alone(
                lambda d: self.proc(d, 200, ("S", 0, 1 << 14, 0)), ["100", "200"]
            ),
            (False, ["200"]),
        )
        # a group leader whose own thread ended reads Z while another of its threads runs
        self.assertEqual(
            self.alone(
                lambda d: self.proc(d, 200, ("Z", 0, 0, 0), ("S", 0, 0, 0)),
                ["100", "200"],
            ),
            (False, ["200"]),
        )

        # a process that cannot be read counts as live
        def unreadable(d: str) -> None:
            self.proc(d, 200, ("S", 0, 0, 0))
            Path(d, "200", "task", "200", "stat").write_text("garbage")

        self.assertEqual(self.alone(unreadable, ["100", "200"]), (False, ["200"]))

        def unparsable(d: str) -> None:
            self.proc(d, 200, ("S", 0, 0, 0))
            Path(d, "200", "task", "200", "stat").write_text(
                "200 (mldr) S 1 1 1 0 -1 flags\n"
            )

        self.assertEqual(self.alone(unparsable, ["100", "200"]), (False, ["200"]))
        # the caller must be in its unit at all
        self.assertEqual(self.alone(lambda d: None, ["200"]), (False, []))

    def test_a_thread_started_while_its_process_is_judged_makes_it_live(self) -> None:
        """SEC-2513-delta LOW-1, thread relay: the leader reads Z and each thread starts its successor, then returns. A single read of
        the thread list judged the successor's process dead while it ran (24k of 39k reads on the reviewer's relay)."""
        real = N._task_ending

        def relay(
            task: str,
        ) -> bool:  # the judged thread starts its successor, then ends, while it is being judged
            successor = os.path.join(os.path.dirname(task), "201")
            if not os.path.exists(successor):
                os.makedirs(successor)
                Path(successor, "stat").write_text("201 (mldr) S 1 1 1 0 -1 0 0 0 0\n")
                Path(successor, "status").write_text("SigPnd:\t0\nShdPnd:\t0\n")
            return real(task)

        with mock.patch.object(N, "_task_ending", side_effect=relay):
            self.assertEqual(
                self.alone(lambda d: self.proc(d, 200, ("Z", 0, 0, 0)), ["100", "200"]),
                (False, ["200"]),
            )
        # the successor ended too by the second read: nothing new, and the process is judged ending
        self.assertEqual(
            self.alone(lambda d: self.proc(d, 200, ("Z", 0, 0, 0)), ["100", "200"]),
            (True, []),
        )

    def test_a_thread_the_list_skipped_makes_its_process_live(self) -> None:
        """a task list read while threads start and end can skip one: the kernel's thread count, read before the second list, is more
        than it holds (host repro 12-11: 31 of 67k reads judged the relay dead without it). A count that settles on a second judgement
        (a thread released between) is a process ending; one that never settles is live."""
        zombie = lambda d: self.proc(d, 200, ("Z", 0, 0, 0))  # noqa: E731
        with mock.patch.object(N, "_threads", return_value=2) as count:
            self.assertEqual(self.alone(zombie, ["100", "200"]), (False, ["200"]))
            self.assertEqual(count.call_count, N.ENDING_READS)
        with mock.patch.object(N, "_threads", side_effect=[2, 1]):
            self.assertEqual(self.alone(zombie, ["100", "200"]), (True, []))
        with scratch_dir() as d, mock.patch.object(N, "PROC", d):
            os.makedirs(os.path.join(d, "200"))
            Path(d, "200", "status").write_text("Name:\tmldr\nThreads:\t5\n")
            self.assertEqual(N._threads("200"), 5)
            Path(d, "200", "status").write_text("Name:\tmldr\n")
            self.assertGreater(N._threads("200"), 1 << 20)  # unread: more than any list
            self.assertEqual(N._threads("201"), 0)  # gone

    def test_a_process_forked_between_the_reads_makes_the_unit_not_alone(self) -> None:
        """SEC-2513-delta LOW-1, fork-and-exit chain: each process forks its successor and exits. One read of cgroup.procs judged the
        caller alone while a successor ran (13.9k of 26.5k checks on the reviewer's chain)."""
        with scratch_dir() as d, mock.patch.object(N, "PROC", os.path.join(d, "proc")):
            unit = os.path.join(d, "app.slice", "ios-linux-app-a.service")
            os.makedirs(unit)
            procs = Path(unit, "cgroup.procs")
            procs.write_text("100\n200\n")
            self.proc(os.path.join(d, "proc"), 200, ("Z", 0, 0, 0))
            real = N.alone_in

            def chain(listed: list[str], pid: int) -> tuple[bool, list[str]]:
                procs.write_text(
                    "100\n200\n300\n"
                )  # 200 forked 300 after the read, then exited
                return real(listed, pid)

            with (
                mock.patch.object(N, "cgroup_dir", return_value=unit),
                mock.patch.object(N, "alone_in", side_effect=chain),
            ):
                self.assertEqual(
                    N.unit_alone("/app.slice/ios-linux-app-a.service", self.ME),
                    (False, ["300"]),
                )

    def test_gone_is_the_kernels_word_not_procs(self) -> None:
        """SEC-2513-delta NIT-1: /proc answers ENOENT for a process it hides (hidepid) too; only a pidfd's ESRCH is gone. A task outside
        this pid namespace is listed as 0."""
        with scratch_dir() as d, mock.patch.object(N, "PROC", d):
            self.assertFalse(
                N._ending(str(os.getpid()))
            )  # not in the fake /proc, but the kernel has it: live
            self.assertFalse(N._ending("0"))
            self.assertFalse(N._ending("x1"))
            child = os.fork()
            if child == 0:
                os._exit(0)
            os.waitpid(child, 0)
            self.assertTrue(
                N._ending(str(child))
            )  # reaped: the kernel has no such process
        self.assertFalse(N._pid_gone(str(os.getpid())))
        with mock.patch.object(N.os, "pidfd_open", side_effect=PermissionError):
            self.assertFalse(N._pid_gone("4242"))

    def test_the_unit_is_read_from_its_cgroup(self) -> None:
        with scratch_dir() as d, mock.patch.object(N, "PROC", os.path.join(d, "proc")):
            unit = os.path.join(d, "app.slice", "ios-linux-app-a.service")
            os.makedirs(unit)
            Path(unit, "cgroup.procs").write_text("100\n200\n")
            self.proc(os.path.join(d, "proc"), 200, ("Z", 0, 0, 0))
            with mock.patch.object(N, "cgroup_dir", return_value=unit):
                self.assertEqual(
                    N.unit_alone("/app.slice/ios-linux-app-a.service", self.ME),
                    (True, []),
                )
                Path(unit, "cgroup.procs").write_text("100\n200\n300\n")
                self.proc(os.path.join(d, "proc"), 300, ("S", 0, 0, 0))
                self.assertEqual(
                    N.unit_alone("/app.slice/ios-linux-app-a.service", self.ME),
                    (False, ["300"]),
                )

    def test_a_real_zombie_reads_as_one(self) -> None:
        """the kernel's own /proc format, not only the fake's"""
        pid = os.fork()
        if pid == 0:
            os._exit(0)
        try:
            deadline = time.time() + 5
            while time.time() < deadline and not N._ending(str(pid)):
                time.sleep(0.01)
            self.assertTrue(N._ending(str(pid)))
            self.assertFalse(N._ending(str(os.getpid())))
        finally:
            os.waitpid(pid, 0)


class QueueProgress(unittest.TestCase):
    """`up --queue`: the waiting worker's view of its caller (ARBITER.md "The queue")"""

    def test_a_caller_that_stops_reading_is_gone_within_the_send_bound(self) -> None:
        # REV-2646 #1: a launcher that never reads its frames must not hold the root worker, and its ticket, past the bound
        import threading

        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        pidfd = os.pidfd_open(os.getpid())
        self.addCleanup(os.close, pidfd)
        peer = N.Peer(os.getpid(), os.getuid(), os.getgid(), pidfd)
        result: list[int] = []

        def flood() -> None:
            waiting = N.queue_progress(a, peer)
            for i in range(
                1, 1_000_000
            ):  # every frame a change: the place moves on each turn
                frame = {
                    "position": i % 7 + 1,
                    "waiting": i,
                    "box_held": 2,
                    "box_slots": 2,
                    "held": 0,
                    "slots": 4,
                }
                if not waiting(frame):
                    result.append(i)
                    return

        with (
            mock.patch.object(N, "QUEUE_SEND_S", 0.3),
            mock.patch.object(N.ARB, "QUEUE_TICK_S", 0.0005),
        ):
            worker = threading.Thread(target=flood, daemon=True)
            worker.start()
            worker.join(60)
        self.assertFalse(
            worker.is_alive(),
            "the worker is stuck sending to a caller that does not read",
        )
        self.assertTrue(
            result and result[0] > 10, result
        )  # it sent until the caller's buffer was full

    def test_a_caller_whose_process_ended_is_gone_with_its_connection_open(
        self,
    ) -> None:
        import subprocess

        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        child = subprocess.Popen(["/bin/sleep", "60"])
        pidfd = os.pidfd_open(child.pid)
        self.addCleanup(os.close, pidfd)
        peer = N.Peer(child.pid, os.getuid(), os.getgid(), pidfd)
        frame = {
            "position": 1,
            "waiting": 1,
            "box_held": 2,
            "box_slots": 2,
            "held": 0,
            "slots": 4,
        }
        with mock.patch.object(N.ARB, "QUEUE_TICK_S", 0.01):
            waiting = N.queue_progress(a, peer)
            self.assertTrue(waiting(frame))
            child.kill()  # this test's own child, by its Popen handle
            child.wait()
            self.assertFalse(
                waiting(frame)
            )  # b, the connection, is still open: the pidfd said it

    def test_the_wait_a_caller_asks_for_is_clamped(self) -> None:
        cases: list[tuple[object, float | None]] = [
            (600, 600.0),
            (1, 1.0),
            (2.5, 2.5),
            (99999, ARB.QUEUE_MAX_S),
            (float("inf"), ARB.QUEUE_MAX_S),
        ]
        cases += [
            (0, None),
            (-5, None),
            (float("nan"), None),
            (True, None),
            (False, None),
            ("600", None),
            (None, None),
            ([600], None),
        ]
        self.assertEqual(
            [N.queue_seconds(q) for q, _ in cases], [want for _, want in cases]
        )

    def test_a_caller_that_reads_keeps_its_place(self) -> None:
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        pidfd = os.pidfd_open(os.getpid())
        self.addCleanup(os.close, pidfd)
        peer = N.Peer(os.getpid(), os.getuid(), os.getgid(), pidfd)
        with mock.patch.object(N.ARB, "QUEUE_TICK_S", 0.001):
            waiting = N.queue_progress(a, peer)
            for i in range(1, 5):
                self.assertTrue(
                    waiting(
                        {
                            "position": i,
                            "waiting": 4,
                            "box_held": 2,
                            "box_slots": 2,
                            "held": 0,
                            "slots": 4,
                        }
                    )
                )
                frame, _ = N.proto.recv_frame(b)
                self.assertEqual(frame["queued"]["position"], i)
            self.assertIsNone(a.gettimeout())  # the connection's own timeout is back
            b.close()
            self.assertFalse(
                waiting(
                    {
                        "position": 9,
                        "waiting": 4,
                        "box_held": 2,
                        "box_slots": 2,
                        "held": 0,
                        "slots": 4,
                    }
                )
            )


class TreeProc(unittest.TestCase):
    """#2134: a tree gets a procfs of its own, hidepid=invisible (D314: mldr needs no /proc entry of darlingserver), before
    anything is hidden in it"""

    def test_the_tree_mounts_its_own_proc_first(self) -> None:
        order: list[str] = []
        uid, home = 1000, "/home/someone"
        ng = mock.Mock()
        ng.landlock_abi.return_value = N.LANDLOCK_SCOPES_ABI
        ng.MANDATORY_STATE_HIDES = ()
        ng.hide.side_effect = lambda *a: order.append("hide") or []

        def shown(of: int) -> list[str]:
            order.append(f"shown {of}")
            return ["/run", "/dev"]

        def mount(
            src: str,
            target: str,
            fstype: str | None,
            flags: int,
            data: str | None = None,
        ) -> None:
            order.append(f"mount {fstype} {target} {data}")

        with (
            mock.patch.object(N, "ng", ng),
            mock.patch.object(N, "mount", mount),
            mock.patch.object(N, "show_tree_places", shown),
            mock.patch.object(N, "hide_dirs", return_value=["/var/lib/incus"]),
            mock.patch.object(
                N, "mount_private_ptys", lambda: order.append("terminals")
            ),
            mock.patch.object(N, "set_ro_recursive"),
            mock.patch.object(N, "mountinfo_rows", return_value=[(home, "", "", "")]),
            mock.patch.object(N.os, "unshare"),
            mock.patch.object(N.os, "makedirs") as made,
            mock.patch.object(N.os.path, "isdir", return_value=False),
        ):
            hidden = N.prepare_tree(uid, home, [("dir", ("dn-abcdefgh",))])
        self.assertEqual(hidden, [N.STATE_TARGET, "/run", "/dev", "/var/lib/incus"])
        # in the tree's own mount namespace (hide makes it), before the tree's own terminals are mounted on the covered /dev
        self.assertEqual(order[2:], [f"shown {uid}", "terminals"])
        self.assertEqual(
            [c.args[0] for c in made.call_args_list],
            [os.path.join(N.STATE_TARGET, *p) for p in N.PROTECTED_PER_DEVICE],
        )
        self.assertEqual(order[:2], ["mount proc /proc hidepid=invisible", "hide"])
        # the state folder is confined after the hides, to the shared content and the supervisor's grant, with the core's mask
        self.assertEqual(ng.hide.call_args.args[3], "")
        lc, state, owner, entries = ng.confine_state.call_args.args
        self.assertEqual(
            (state, owner, ng.confine_state.call_args.kwargs),
            (N.STATE_TARGET, uid, {"masks": ("core-io",)}),
        )
        self.assertEqual(entries, N.tree_state_entries([("dir", ("dn-abcdefgh",))]))
        self.assertEqual(entries[-1], ("dir", ("dn-abcdefgh",), True))
        self.assertIn(("cover", ("protected", "time-pages")), entries)

    def test_a_tree_in_a_container_has_the_containers_boot_id(self) -> None:
        """A container's own boot id is a file bound over the kernel's, and a new procfs shows the kernel's again: `device spawn` said
        "no device is up" of every device in one. The mounts are real; a tmpfs stands in for the new procfs."""
        real = N.mount

        def seen(ours: str, kernels: str) -> dict[str, object]:
            def body() -> dict[str, object]:
                with tempfile.TemporaryDirectory() as proc:
                    boot = Path(proc, "sys/kernel/random/boot_id")
                    binds: list[str] = []

                    def mount(
                        src: str,
                        target: str,
                        fstype: str | None,
                        flags: int,
                        data: str | None = None,
                    ) -> None:
                        if fstype != "proc":
                            binds.append(target)
                            return real(src, target, fstype, flags, data)
                        real("new", target, "tmpfs", 0)
                        boot.parent.mkdir(parents=True)
                        boot.write_text(kernels)
                        Path(target, "new").touch()

                    boot.parent.mkdir(parents=True)
                    boot.write_text(ours)
                    with mock.patch.object(N, "mount", mount):
                        N.mount_tree_proc(proc)
                    try:
                        return {
                            "boot": boot.read_text(),
                            "new": Path(proc, "new").exists(),
                            "binds": len(binds),
                        }
                    finally:
                        for path in [*binds, proc]:
                            N._libc.umount2(path.encode(), N.MNT_DETACH)

            got = _in_own_namespace(body)
            assert isinstance(got, dict)
            return got

        self.assertEqual(
            seen("container", "kernel"), {"boot": "container", "new": True, "binds": 1}
        )
        # a plain machine: its procfs is left as the kernel made it
        self.assertEqual(
            seen("kernel", "kernel"), {"boot": "kernel", "new": True, "binds": 0}
        )

    def test_a_kernel_below_landlock_abi_6_refuses_every_tree(self) -> None:
        # SEC-3442 F2: the gate that protects devices. ABI 6 (Linux 6.12) is the first that scopes signals and abstract sockets
        self.assertEqual(N.LANDLOCK_SCOPES_ABI, 6)
        for abi in (0, 4, 5):
            ng = mock.Mock()
            ng.landlock_abi.return_value = abi
            with (
                self.subTest(abi=abi),
                mock.patch.object(N, "ng", ng),
                mock.patch.object(N.os, "unshare") as unshare,
            ):
                with self.assertRaises(N.Refused) as refused:
                    N.prepare_tree(1000, "/home/someone", [])
                self.assertIn(
                    f"Landlock ABI {abi} cannot scope signals and abstract sockets",
                    str(refused.exception),
                )
                self.assertIn("Linux 6.12", str(refused.exception))
                ng.isolate.assert_not_called()
                unshare.assert_not_called()


def _names(top: str) -> list[str]:
    """every name below `top`: a folder ends in /, a link shows its target"""
    out = []
    for here, dirs, files in os.walk(top):
        for name in dirs + files:
            path = os.path.join(here, name)
            shown = os.path.relpath(path, top)
            if os.path.islink(path):
                shown += " -> " + os.readlink(path)
            out.append(shown + ("/" if name in dirs and " -> " not in shown else ""))
    return sorted(out)


class TreePlaces(unittest.TestCase):
    """A device tree sees a short list of the machine's /run and /dev, never the places themselves. The mounts are real."""

    # The whole list, written out: an entry taken out of frostline_nsd's tables, or one more let in, fails here. Whoever changes it
    # says in the table why a device needs the entry.
    DEV: ClassVar[list[str]] = [
        "fd -> /proc/self/fd",
        "mqueue/",
        "null",
        "ptmx -> pts/ptmx",
        "pts/",
        "random",
        "shm/",
        "stderr -> /proc/self/fd/2",
        "stdin -> /proc/self/fd/0",
        "stdout -> /proc/self/fd/1",
        "urandom",
        "zero",
    ]

    def test_the_machines_run_and_dev_are_the_short_list_and_no_more(self) -> None:
        has = [d + "/" for d in ("mqueue", "pts", "shm") if os.path.isdir("/dev/" + d)]

        def body() -> dict[str, object]:
            covered = N.show_tree_places(1234)
            errors = []
            for place in ("/run", "/dev"):
                try:
                    Path(place, "made").touch()
                except OSError as e:
                    errors.append(e.errno)
            with open("/dev/null", "w") as null, open("/dev/urandom", "rb") as random:
                null.write("x")
                got = len(random.read(16))
            inside = N.ng.inside(1234)
            return {
                "covered": covered,
                "run": _names("/run"),
                "dev": _names("/dev"),
                "errors": errors,
                "random": got,
                "inside": inside,
            }

        with (
            mock.patch.object(N, "RESOLVER", "/etc/passwd"),
            mock.patch.dict(os.environ, {N.ng.MARK: "1"}),
        ):
            got = _in_own_namespace(body)
        self.assertEqual(
            got,
            {
                "covered": ["/run", "/dev"],
                "run": ["user/", "user/1234/"],
                "dev": [e for e in self.DEV if not e.endswith("/") or e in has],
                "errors": [errno.EROFS, errno.EROFS],
                "random": 16,
                "inside": True,
            },
        )

    def test_what_is_made_after_the_device_started_is_not_seen(self) -> None:
        """The place is shared with the machine, as /run is; a socket and a mount are made in it after the cover."""

        def body() -> dict[str, object]:
            with tempfile.TemporaryDirectory() as place:
                N.mount("machine", place, "tmpfs", 0)
                N.mount("none", place, None, N.MS_SHARED)
                before, later = (socket.socket(socket.AF_UNIX) for _ in range(2))
                before.bind(place + "/before.sock")
                before.listen()
                Path(place, "servers").write_text("one")
                ready, made = os.pipe(), os.pipe()
                r, w = os.pipe()
                pid = os.fork()
                if pid == 0:
                    try:
                        os.unshare(os.CLONE_NEWNS)
                        N.mount("none", "/", None, N.MS_REC | N.MS_SLAVE)
                        N.show_only(place, [("file", "servers", place + "/servers")])
                        os.write(ready[1], b"x")
                        os.read(made[0], 1)
                        with socket.socket(socket.AF_UNIX) as asks:
                            tried = [
                                asks.connect_ex(f"{place}/{n}.sock")
                                for n in ("before", "later")
                            ]
                        os.write(
                            w,
                            json.dumps(
                                {"sees": _names(place), "tried": tried}
                            ).encode(),
                        )
                    finally:
                        os._exit(0)
                os.close(w)
                os.close(ready[1])
                os.read(ready[0], 1)
                later.bind(place + "/later.sock")
                later.listen()
                os.mkdir(place + "/mounted")
                N.mount("later", place + "/mounted", "tmpfs", 0)
                os.write(made[1], b"x")
                with os.fdopen(r) as f:
                    device = json.loads(f.read() or "null")
                os.waitpid(pid, 0)
                machine = _names(place)
                before.close()
                later.close()
                for m in (place + "/mounted", place):
                    N._libc.umount2(m.encode(), N.MNT_DETACH)
                return {"device": device, "machine": machine}

        self.assertEqual(
            _in_own_namespace(body),
            {
                "device": {
                    "sees": ["servers"],
                    "tried": [errno.ENOENT, errno.ENOENT],
                },
                "machine": ["before.sock", "later.sock", "mounted/", "servers"],
            },
        )

    def test_an_entry_that_is_no_file_or_node_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            sock = os.path.join(d, "s")
            with socket.socket(socket.AF_UNIX) as s:
                s.bind(sock)
            os.symlink("/etc/passwd", os.path.join(d, "link"))
            with mock.patch.object(N, "mount") as mounted:
                for kind, source in (
                    ("file", sock),
                    ("node", sock),
                    ("file", os.path.join(d, "link")),
                    ("node", "/etc/passwd"),
                    ("file", "/dev/null"),
                ):
                    with self.subTest(kind=kind, source=source):
                        with self.assertRaises(N.Refused) as refused:
                            N.show_only(d, [(kind, "x", source)])
                        self.assertIn(source, str(refused.exception))
                with self.assertRaises(FileNotFoundError):
                    N.show_only(d, [("node", "x", os.path.join(d, "none"))])
                mounted.assert_not_called()  # nothing is covered before every source is known to be good

    def test_the_resolver_file_is_shown_where_the_machine_keeps_it(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            run, etc = os.path.join(d, "run"), os.path.join(d, "etc")
            for folder in (run + "/systemd/resolve", run + "/other", etc):
                os.makedirs(folder)
            os.symlink(run, d + "/varrun")
            stub = run + "/systemd/resolve/stub-resolv.conf"
            Path(stub).write_text("nameserver 192.0.2.1")
            shown = ("file", "systemd/resolve/stub-resolv.conf", stub)
            cases: dict[str, tuple[str | None, list[tuple[str, str, str]], str]] = {
                "a link into /run": (stub, [shown], ""),
                "a relative link": (
                    "../run/systemd/resolve/stub-resolv.conf",
                    [shown],
                    "",
                ),
                "by /var/run": (
                    d + "/varrun/systemd/resolve/stub-resolv.conf",
                    [shown],
                    "",
                ),
                "a link to a link": (
                    run + "/other/resolv.conf",
                    [
                        (
                            "link",
                            "other/resolv.conf",
                            "../systemd/resolve/stub-resolv.conf",
                        ),
                        shown,
                    ],
                    "",
                ),
                "an ordinary file": (None, [], ""),
                "a file elsewhere": ("/etc/passwd", [], ""),
                "no such file": (run + "/none", [], run + "/none, which is no file"),
                "a socket": (run + "/s", [], run + "/s, which is no file"),
                "in a circle": ("resolv.conf", [], "which is no file"),
            }
            os.symlink(
                "../systemd/resolve/stub-resolv.conf", run + "/other/resolv.conf"
            )
            with socket.socket(socket.AF_UNIX) as s:
                s.bind(run + "/s")
            for name, (target, want, said) in cases.items():
                path = etc + "/resolv.conf"
                Path(path).unlink(missing_ok=True)
                if target is None:
                    Path(path).write_text("nameserver 192.0.2.1")
                else:
                    os.symlink(target, path)
                with (
                    self.subTest(name),
                    contextlib.redirect_stderr(io.StringIO()) as err,
                ):
                    self.assertEqual(N.run_entries(path, run), want)
                    self.assertIn(said, err.getvalue())
                    self.assertEqual(bool(said), bool(err.getvalue()))

    def test_a_machine_without_systemds_run_folder_starts_a_tree(self) -> None:
        """A plain container: nothing in /run, /etc/resolv.conf an ordinary file. Nothing of /run is needed to cover it."""

        def body() -> list[str]:
            N.mount("bare", "/run", "tmpfs", 0)
            N.show_tree_places(1234)
            return _names("/run")

        with mock.patch.object(N, "RESOLVER", "/etc/passwd"):
            self.assertEqual(_in_own_namespace(body), ["user/", "user/1234/"])

    def test_a_device_reads_the_resolver_file_and_nothing_beside_it(self) -> None:
        def body() -> dict[str, object]:
            N.mount("machine", "/run", "tmpfs", 0)
            os.makedirs("/run/systemd/resolve")
            stub = Path("/run/systemd/resolve/stub-resolv.conf")
            stub.write_text("nameserver 192.0.2.1")
            with (
                socket.socket(socket.AF_UNIX) as s,
                tempfile.TemporaryDirectory() as etc,
            ):
                s.bind("/run/systemd/resolve/io.systemd.Resolve")
                link = os.path.join(etc, "resolv.conf")
                os.symlink("/run/systemd/resolve/stub-resolv.conf", link)
                with mock.patch.object(N, "RESOLVER", link):
                    N.show_tree_places(1234)
                try:
                    stub.write_text("x")
                    wrote: object = True
                except OSError as e:
                    wrote = e.errno
                return {
                    "run": _names("/run"),
                    "reads": Path(link).read_text(),
                    "wrote": wrote,
                }

        self.assertEqual(
            _in_own_namespace(body),
            {
                "run": [
                    "systemd/",
                    "systemd/resolve/",
                    "systemd/resolve/stub-resolv.conf",
                    "user/",
                    "user/1234/",
                ],
                "reads": "nameserver 192.0.2.1",
                "wrote": errno.EROFS,
            },
        )

    def test_new_dns_servers_of_the_machine_reach_a_device_that_is_up(self) -> None:
        """The machine puts a new file in place of the old one; the device, in a mount namespace of its own, reads the new one by the same
        name, sees nothing else and cannot write it."""

        def body() -> dict[str, object]:
            N.mount("machine", "/run", "tmpfs", 0)
            N.mount("none", "/run", None, N.MS_SHARED)
            os.makedirs("/run/systemd/resolve")
            stub = Path("/run/systemd/resolve/stub-resolv.conf")
            stub.write_text("one")
            with tempfile.TemporaryDirectory() as etc:
                link = os.path.join(etc, "resolv.conf")
                os.symlink("/run/systemd/resolve/stub-resolv.conf", link)
                with mock.patch.object(N, "RESOLVER", link):
                    N.follow_resolver()  # a tick before the first device: nothing to follow
                    due = [os.path.exists(N.RESOLVER_COPY), N.resolver_moved()]
                    N.follow_resolver(starting=True)
                    (r, w), (asked, ask) = os.pipe(), os.pipe()
                    pid = os.fork()
                    if pid == 0:
                        try:
                            os.unshare(os.CLONE_NEWNS)
                            N.mount("none", "/", None, N.MS_REC | N.MS_SLAVE)
                            N.show_tree_places(1234)
                            reads = [Path(link).read_text()]
                            os.write(w, b".")
                            os.read(asked, 1)
                            reads.append(Path(link).read_text())
                            try:
                                Path(link).write_text("x")
                                wrote: object = True
                            except OSError as e:
                                wrote = e.errno
                            seen = {
                                "run": _names("/run"),
                                "reads": reads,
                                "wrote": wrote,
                            }
                            os.write(w, json.dumps(seen).encode())
                        finally:
                            os._exit(0)
                    os.close(w)
                    os.read(r, 1)
                    due.append(N.resolver_moved())
                    new = Path("/run/systemd/resolve/new")
                    new.write_text("two")
                    new.replace(stub)
                    due.append(N.resolver_moved())
                    N.follow_resolver()
                    due.append(N.resolver_moved())
                    os.write(ask, b".")
                    with os.fdopen(r) as f:
                        device = json.loads(f.read() or "null")
                    os.waitpid(pid, 0)
                    kept = os.stat(N.RESOLVER_COPY).st_ino
                    N.follow_resolver()  # nothing new
                    stub.unlink()  # gone for a moment
                    N.follow_resolver()
                    copy = os.stat(N.RESOLVER_COPY)
                    return {
                        "device": device,
                        "due": due,
                        "kept": copy.st_ino == kept,
                        "mode": copy.st_mode & 0o777,
                        "folder": os.listdir(os.path.dirname(N.RESOLVER_COPY)),
                    }

        self.assertEqual(
            _in_own_namespace(body),
            {
                "device": {
                    "run": [
                        "frostline-resolver/",
                        "frostline-resolver/resolv.conf",
                        "systemd/",
                        "systemd/resolve/",
                        "systemd/resolve/stub-resolv.conf -> ../../frostline-resolver/resolv.conf",
                        "user/",
                        "user/1234/",
                    ],
                    "reads": ["one", "two"],
                    "wrote": errno.EROFS,
                },
                "due": [False, False, False, True, False],
                "kept": True,
                "mode": 0o644,
                "folder": ["resolv.conf"],
            },
        )

    def resolver(self, text: str) -> Path:
        """the machine's resolver file and the copy, in a folder of the test's"""
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        for name, path in (("RESOLVER", "machine"), ("RESOLVER_COPY", "copy/conf")):
            patch = mock.patch.object(N, name, os.path.join(d, path))
            patch.start()
            self.addCleanup(patch.stop)
        Path(N.RESOLVER).write_text(text)
        return Path(N.RESOLVER_COPY)

    def test_a_resolver_file_that_is_being_written_is_not_taken(self) -> None:
        copy = self.resolver("nameserver 192.0.2.1\n")
        N.follow_resolver(starting=True)
        for half in ("", "nameserver 198.51.100.7"):
            with self.subTest(half):
                Path(N.RESOLVER).write_text(half)

                def go_on(seconds: float) -> None:
                    Path(N.RESOLVER).write_text("nameserver 198.51.100.77\n")

                with mock.patch.object(N.time, "sleep", side_effect=go_on):
                    N.follow_resolver()
                    self.assertEqual(copy.read_text(), "nameserver 192.0.2.1\n")
                    self.assertTrue(N.resolver_moved(), "the next tick takes it")
        Path(N.RESOLVER).write_text("")
        with mock.patch.object(N.time, "sleep", side_effect=go_on):
            N.follow_resolver(starting=True)  # a start looks again
        self.assertEqual(copy.read_text(), "nameserver 198.51.100.77\n")
        Path(N.RESOLVER).write_text("# no servers\n")  # a machine that went offline
        N.follow_resolver()
        self.assertEqual(copy.read_text(), "# no servers\n")

    def test_a_tick_is_due_for_the_resolver_file_alone(self) -> None:
        """A machine without nftables, with nothing else to look after: new DNS servers reach its devices too."""
        with (
            tempfile.TemporaryDirectory() as d,
            mock.patch.object(N, "forwards_guarded", return_value=False),
            mock.patch.object(N.ARB, "limits_due", return_value=False),
            mock.patch.object(N.ARB, "pressure_due", return_value=False),
            mock.patch.object(N.ARB, "BUILD_LEASE", os.path.join(d, "lease")),
            mock.patch.object(N.ARB, "TEAM_SYNC_DUE", os.path.join(d, "sync")),
        ):
            self.resolver("nameserver 192.0.2.1\n")
            N.follow_resolver(starting=True)
            self.assertFalse(N.tick_due())
            Path(N.RESOLVER).write_text("nameserver 192.0.2.2\n")
            self.assertTrue(N.tick_due())

    def test_a_copy_that_cannot_be_renewed_stays_and_leaves_nothing(self) -> None:
        copy = self.resolver("one")
        N.follow_resolver(starting=True)
        Path(N.RESOLVER).write_text("two")
        for name in ("replace", "fchmod"):
            with (
                mock.patch.object(N.os, name, side_effect=OSError(errno.ENOSPC, "x")),
                self.assertRaises(OSError),
            ):
                N.follow_resolver()
            self.assertEqual(copy.read_text(), "one")
            self.assertEqual(os.listdir(copy.parent), ["conf"])

    def test_the_resolver_file_is_followed_at_each_start_and_on_every_tick(
        self,
    ) -> None:
        source = Path(N.__file__).read_text()
        spawn = source[source.index("def op_spawn(") :]
        self.assertLess(
            spawn.index("            follow_resolver(starting=True)"),
            spawn.index("pid = fork_apart() if "),
        )
        with (
            mock.patch.object(N, "guard_forwards"),
            mock.patch.object(N, "follow_resolver") as follow,
            mock.patch.object(N.ARB, "reconcile"),
            mock.patch.object(N.ARB, "pressure_due", return_value=False),
        ):
            N.tick_work()
        follow.assert_called_once_with()

    def test_a_daemons_folder_under_var_is_hidden_by_its_name(self) -> None:
        self.assertEqual(
            [os.path.join(base, *parts) for base, parts in N.HIDDEN_DIRS],
            ["/var/snap/lxd/common/lxd", "/var/lib/lxd", "/var/lib/incus"],
        )

        def body() -> dict[str, object]:
            with tempfile.TemporaryDirectory() as d:
                for name in ("incus", "other"):
                    os.mkdir(os.path.join(d, name))
                    Path(d, name, "unix.socket").touch()
                hidden = ((d, ("incus",)), (d, ("absent",)))
                with mock.patch.object(N, "HIDDEN_DIRS", hidden):
                    covered = N.hide_dirs(N.ng)
                sees = _names(d)
                N._libc.umount2(os.path.join(d, "incus").encode(), N.MNT_DETACH)
                return {
                    "covered": [os.path.relpath(c, d) for c in covered],
                    "sees": sees,
                }

        self.assertEqual(
            _in_own_namespace(body),
            {"covered": ["incus"], "sees": ["incus/", "other/", "other/unix.socket"]},
        )

    def test_a_tree_whose_home_folder_is_not_covered_is_refused(self) -> None:
        ng = mock.Mock()
        ng.landlock_abi.return_value = N.LANDLOCK_SCOPES_ABI
        ng.MANDATORY_STATE_HIDES = ()
        with (
            mock.patch.object(N, "ng", ng),
            mock.patch.object(N, "mount"),
            mock.patch.object(N, "mount_tree_proc"),
            mock.patch.object(N, "show_tree_places", return_value=[]),
            mock.patch.object(N, "hide_dirs", return_value=[]),
            mock.patch.object(N, "mount_private_ptys"),
            mock.patch.object(N, "set_ro_recursive"),
            mock.patch.object(N, "mountinfo_rows", return_value=[("/", "", "", "")]),
            mock.patch.object(N.os, "unshare"),
            mock.patch.object(N.os, "makedirs"),
        ):
            with self.assertRaises(N.Refused) as refused:
                N.prepare_tree(1000, "/home/someone", [])
            self.assertIn("/home/someone is not covered", str(refused.exception))
            ng.isolate.assert_not_called()

    def test_every_way_to_a_device_goes_through_the_one_cover(self) -> None:
        """An ordinary start, a spare, a test's runner, the light and the shared-cache start are launch units of one launcher, and
        `device spawn` and a headless test join the tree of one. Whoever adds another way to run device code adds it here."""
        service = (TOOLS / "frostline_nsd.py").read_text()
        # the kinds of process the service starts, and the one that is a device
        self.assertEqual(
            re.findall(r"if kind in \((.+)\):\n        pass", service),
            ['"core", "enter", "supervise", "tree"'],
        )
        self.assertEqual(service.count("os.execve(self.argv[0]"), 1)
        self.assertEqual(service.count("hidden = prepare_tree("), 1)
        self.assertIn(
            '            if self.kind == "tree":\n                hidden = prepare_tree(',
            service,
        )
        self.assertEqual(service.count(" *show_tree_places(uid)"), 1)
        self.assertEqual(service.count(" *show_tree_places(uid, walled=True)"), 1)
        # who asks for a tree: the launcher's `tree` verb, in Python and in the kit's helper (launch.py service_client), and one caller of it
        asks, calls = [], []
        for folder in (TOOLS, TOOLS.parent / "runner"):
            for f in sorted(folder.glob("*.py")):
                text = f.read_text()
                asks += [f.name] * len(
                    re.findall(r"through_service\(\s*\"tree\"", text)
                )
                calls += [f.name] * len(re.findall(r"\*launcher, 'tree'", text))
        for f in sorted((TOOLS / "resident-worker").glob("*.go")):
            if not f.name.endswith("_test.go"):
                asks += [f.name] * f.read_text().count('"spawn"')
        self.assertEqual(
            (asks, calls),
            (["frostline_launch.py", "serviceclient.go"], ["launch.py"]),
        )


class WalledRoot(unittest.TestCase):
    """The root folder of a walled device (`up --own-localhost`): a short list of the machine's places and nothing else. The mounts are real."""

    # the account's own home folder: the check gives each test a $HOME in /tmp (asked for here, for in a test's namespace the account is root)
    HOME = pwd.getpwuid(os.getuid()).pw_dir
    # The whole list, written out, as TreePlaces has its own: whoever changes it says in the table why a device needs the entry
    PLACES: ClassVar[list[str]] = [
        "/bin",
        "/etc/alternatives",
        "/etc/ld.so.cache",
        "/etc/localtime",
        "/etc/ssl/openssl.cnf",
        "/lib",
        "/lib64",
        "/sbin",
        "/sys/devices/system/cpu",
        "/sys/kernel/mm/transparent_hugepage",
        "/usr",
    ]

    def test_the_list_is_this_one_and_each_entry_has_its_reason(self) -> None:
        self.assertEqual(sorted(N.WALLED_PLACES), self.PLACES)
        self.assertEqual(sorted(N.WALLED_FILES), ["/etc/hosts", "/etc/nsswitch.conf"])
        for place, reason in N.WALLED_PLACES.items():
            self.assertGreater(len(reason.split()), 3, place)
        for text in N.WALLED_FILES.values():  # nothing of this machine
            self.assertNotIn(socket.gethostname(), text)

    @contextlib.contextmanager
    def places(self) -> Generator[tuple[str, dict[str, str]]]:
        """stand-ins for the kit, the state folder, the home folder and the machine's settings"""
        # not in /tmp, which is a place of its own
        with tempfile.TemporaryDirectory(dir=os.path.realpath(self.HOME)) as d:
            at = {n: f"{d}/{n}" for n in ("fl-kits", "etc", "state", "home", "roots")}
            for path in at.values():
                os.makedirs(path)
            os.makedirs(at["fl-kits"] + "/one")
            os.symlink(at["fl-kits"] + "/one", d + "/fl")
            with (
                mock.patch.object(N, "KIT", at["fl-kits"] + "/one"),
                mock.patch.object(N, "ETC", at["etc"]),
                mock.patch.object(N, "STATE_TARGET", at["state"]),
                mock.patch.object(N, "check_root_path", lambda path, owners: path),
            ):
                yield d, at

    def test_a_place_is_a_link_a_folder_or_a_file_and_comes_once(self) -> None:
        with self.places() as (d, at):
            lane = d + "/lane"
            os.mkdir(lane)
            Path(at["etc"], "native-build").write_text(lane + "\n")
            real_state = at["home"] + "/.local/state/frostline"
            os.makedirs(real_state)
            got = {
                p: (kind, t) for kind, p, t in N.root_entries(at["home"], real_state)
            }
        self.assertEqual(got[d + "/fl"], ("link", at["fl-kits"] + "/one"))
        for folder in (at["fl-kits"] + "/one", at["state"], lane, "/usr"):
            self.assertEqual(got[folder], ("folder", ""), folder)
        self.assertEqual(got[at["home"]], ("theirs", ""))
        self.assertNotIn(real_state, got)  # it comes with the home folder's cover
        self.assertNotIn(at["fl-kits"], got)  # other kits are not shown
        # its resolver file is the copy that the service keeps new, whatever this machine's is
        self.assertEqual(
            got["/etc/resolv.conf"], ("link", "/run/frostline-resolver/resolv.conf")
        )
        self.assertEqual(got["/etc/hosts"], ("made", N.WALLED_FILES["/etc/hosts"]))
        for never in (
            "/",
            "/etc",
            "/home",
            "/var",
            "/var/log",
            "/srv",
            "/sys",
            "/root",
        ):
            self.assertNotIn(never, got)
        self.assertNotIn("/etc/passwd", got)

    def test_a_state_folder_outside_the_home_folder_is_shown_too(self) -> None:
        """the core looks for its mask at both paths of the state, in the mounts of each process of a device"""
        with self.places() as (d, at):
            os.mkdir(d + "/elsewhere")
            got = N.root_entries(at["home"], d + "/elsewhere")
        self.assertIn(("theirs", d + "/elsewhere", ""), got)

    def test_root_does_not_look_at_the_accounts_own_folders(self) -> None:
        """it may not be let in (a FUSE mount, a network folder), and what lies there is the account's to change"""
        real = os.lstat
        with self.places() as (_, at):
            real_state = at["home"] + "-elsewhere"

            def lstat(path: str, **more: int) -> os.stat_result:
                if str(path).startswith(at["home"]):
                    raise PermissionError(errno.EACCES, "no", path)
                return real(path, **more)

            with mock.patch.object(N.os, "lstat", lstat):
                got = N.root_entries(at["home"], real_state)
        self.assertEqual(
            [p for kind, p, _ in got if kind == "theirs"], [at["home"], real_state]
        )

    def test_an_account_may_have_no_home_folder(self) -> None:
        with self.places() as (d, at):
            os.mkdir(d + "/state-of-it")
            got = N.root_entries(d + "/nonexistent", d + "/state-of-it")
        self.assertEqual(
            [p for kind, p, _ in got if kind == "theirs"], [d + "/state-of-it"]
        )

    def test_a_place_that_is_neither_file_nor_folder_is_refused(self) -> None:
        with self.places() as (d, at):
            os.mkfifo(d + "/pipe")
            Path(at["etc"], "native-build").write_text(d + "/pipe\n")
            with self.assertRaisesRegex(N.Refused, "is no file and no folder"):
                N.root_entries(at["home"], at["home"])

    def test_the_machines_whole_root_folder_is_never_a_place(self) -> None:
        with self.places() as (_, at):
            Path(at["etc"], "native-build").write_text("/\n")
            got = N.root_entries("/", "/")
        self.assertNotIn("/", [path for _, path, _ in got])
        self.assertIn(("folder", "/usr", ""), got)

    def test_root_makes_them_only_where_nobody_else_writes(self) -> None:
        check = N.check_root_path
        with self.places() as (_, at):
            os.chmod(at["roots"], 0o777)
            real = lambda path, owners: check(path, owners)  # noqa: E731
            with mock.patch.object(N, "check_root_path", real):
                with self.assertRaisesRegex(N.Refused, "writable by others"):
                    N.root_folder([("folder", "/usr", "")], at["roots"])
            self.assertEqual(os.listdir(at["roots"]), [])

    def test_one_that_is_being_made_is_held(self) -> None:
        """so the next start leaves it alone, however long this one takes"""
        rename, held = os.rename, []

        def look(new: str, place: str) -> None:
            fd = os.open(new, os.O_RDONLY)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                held.append(False)
            except BlockingIOError:
                held.append(True)
            os.close(fd)
            rename(new, place)

        with self.places() as (_, at), mock.patch.object(N.os, "rename", look):
            N.root_folder([("folder", "/usr", "")], at["roots"])
        self.assertEqual(held, [True])

    def test_a_root_folder_that_cannot_take_its_name_is_no_root_folder(self) -> None:
        with self.places() as (_, at):
            full = OSError(errno.ENOSPC, "no room")
            with mock.patch.object(N.os, "rename", side_effect=full):
                with self.assertRaises(OSError) as e:
                    N.root_folder([("folder", "/usr", "")], at["roots"])
            self.assertEqual(e.exception.errno, errno.ENOSPC)
            self.assertEqual(os.listdir(at["roots"]), [])

    def entered(
        self, calls: list[int], top: list[str]
    ) -> tuple[list[tuple[Any, ...]], str]:
        """enter_root's mounts and what it says when pivot_root and umount2 answer CALLS and / holds TOP afterwards"""
        libc = mock.Mock()
        libc.syscall.return_value, libc.umount2.return_value = calls
        with (
            mock.patch.object(N, "_libc", libc),
            mock.patch.object(N, "mount") as mount,
            mock.patch.object(N, "set_ro_recursive"),
            mock.patch.object(N.os, "chdir"),
            mock.patch.object(N.os, "listdir", return_value=top),
        ):
            try:
                N.enter_root("/roots/one", [("folder", "/usr", "")])
                said = ""
            except (N.Refused, OSError) as e:
                said = str(e) or repr(e)
        return [c.args for c in mount.call_args_list], said

    def test_a_step_into_the_root_folder_that_fails_starts_nothing(self) -> None:
        mounts, said = self.entered([0, 0], ["usr"])
        self.assertEqual(said, "")
        locked = N.MS_REMOUNT | N.MS_BIND | N.MS_RDONLY | N.MS_NOSUID | N.MS_NODEV
        self.assertEqual(mounts[-1], (None, "/", None, locked))
        self.assertIn("pivot_root", self.entered([-1, 0], ["usr"])[1])
        self.assertIn("detach the machine's root", self.entered([0, -1], ["usr"])[1])
        # the last look: what is at / is what was asked for
        self.assertIn("holds", self.entered([0, 0], ["home", "usr"])[1])
        self.assertIn("holds", self.entered([0, 0], [])[1])

    def test_nothing_is_made_below_a_link(self) -> None:
        with self.places() as (d, at):
            os.mkdir(d + "/elsewhere")
            entries: list[N.Shown] = [
                ("link", d + "/a", d + "/elsewhere"),
                ("folder", d + "/a/b", ""),
            ]
            with self.assertRaisesRegex(N.Refused, "lies below a link"):
                N.root_folder(entries, at["roots"])
            self.assertEqual(os.listdir(d + "/elsewhere"), [])
            self.assertEqual(os.listdir(at["roots"]), [])

    def test_a_folder_that_became_a_link_is_not_entered(self) -> None:
        def body() -> str:
            with self.places() as (d, at):
                os.mkdir(d + "/elsewhere")
                entries: list[N.Shown] = [("theirs", at["home"], "")]
                folder = N.root_folder(entries, at["roots"])
                os.rmdir(at["home"])
                os.symlink(d + "/elsewhere", at["home"])
                try:
                    N.enter_root(folder, entries)
                except N.Refused as e:
                    return str(e)
                finally:
                    N._libc.umount2(folder.encode(), N.MNT_DETACH)
                return "entered"

        self.assertRegex(str(_in_own_namespace(body)), "a link, or not what")

    def test_what_an_ended_start_left_goes_with_the_next_one(self) -> None:
        """the start works in the account's cgroup, and the account ends it when it likes"""
        entries: list[N.Shown] = [("made", "/etc/hosts", "x"), ("folder", "/usr", "")]
        with self.places() as (_, at):
            roots = at["roots"]

            def half_made() -> list[str]:
                return sorted(n for n in os.listdir(roots) if n.startswith(".new-"))

            for _ in range(2):
                if (pid := os.fork()) == 0:
                    kill = lambda *_: os.kill(os.getpid(), signal.SIGKILL)  # noqa: E731
                    with mock.patch.object(N.os, "rename", kill):
                        N.root_folder(entries, roots)
                os.waitpid(pid, 0)
            old, new = half_made()
            os.utime(f"{roots}/{old}", (1, 1))
            os.mkdir(roots + "/.new-held")
            os.utime(roots + "/.new-held", (1, 1))
            held = os.open(roots + "/.new-held", os.O_RDONLY)
            fcntl.flock(held, fcntl.LOCK_EX)  # somebody works on it, however slowly
            N.root_folder(entries, roots)
            os.close(held)
            self.assertEqual(half_made(), sorted([new, ".new-held"]))
            self.assertEqual(os.stat(roots).st_mode & 0o777, 0o711)

    def test_an_empty_root_folder_is_made_once_and_never_changed(self) -> None:
        with self.places() as (_, at):
            entries: list[N.Shown] = [
                ("made", "/etc/hosts", "text"),
                ("link", "/bin", "usr/bin"),
                ("file", "/etc/ld.so.cache", ""),
                ("folder", "/usr", ""),
            ]
            umask = os.umask(0o077)
            try:
                place = N.root_folder(entries, at["roots"])
                self.assertEqual(os.umask(0o077), 0o077)
            finally:
                os.umask(umask)
            names = ["bin -> usr/bin", "etc/", "etc/hosts", "etc/ld.so.cache", "usr/"]
            self.assertEqual(_names(place), names)
            self.assertEqual(Path(place, "etc/hosts").read_text(), "text")
            self.assertEqual(Path(place, "etc/ld.so.cache").read_text(), "")
            for path in (place, place + "/usr", place + "/etc"):
                self.assertEqual(os.stat(path).st_mode & 0o777, 0o755)
            ino = os.stat(place + "/usr").st_ino
            self.assertEqual(N.root_folder(entries, at["roots"]), place)
            self.assertEqual(os.stat(place + "/usr").st_ino, ino)
            self.assertNotEqual(N.root_folder(entries[1:], at["roots"]), place)
            # two starts at once: the second finds the folder of the first in its way
            real, unseen = os.path.isdir, [place]

            def isdir(path: str) -> bool:
                return False if path in unseen and unseen.pop() else real(path)

            with mock.patch.object(N.os.path, "isdir", isdir):
                self.assertEqual(N.root_folder(entries, at["roots"]), place)
            self.assertEqual(unseen, [])
            left = [n for n in os.listdir(at["roots"]) if n.startswith(".new-")]
            self.assertEqual(left, [])

    def test_a_walled_device_sees_its_places_and_nothing_else(self) -> None:
        """and what the launch mounts in its state folder later arrives there, as before"""

        def body() -> dict[str, object]:
            with self.places() as (d, at):
                N.mount("scratch", at["state"], "tmpfs", 0)
                N.mount("none", at["state"], None, N.MS_SHARED)
                os.mkdir(at["state"] + "/view")
                ready, made, (r, w) = os.pipe(), os.pipe(), os.pipe()
                if (pid := os.fork()) == 0:
                    try:
                        os.unshare(os.CLONE_NEWNS)
                        N.mount("none", "/", None, N.MS_REC | N.MS_SLAVE)
                        entries = N.root_entries(at["home"], at["state"])
                        N.enter_root(N.root_folder(entries, at["roots"]), entries)
                        os.write(ready[1], b"x")
                        os.read(made[0], 1)
                        errors = []
                        for path in ("/made", "/usr/made", "/etc/made"):
                            try:
                                Path(path).touch()
                            except OSError as e:
                                errors.append(e.errno)
                        with open("/proc/self/mountinfo") as f:
                            points = [row.split()[4] for row in f]
                        says = {
                            "top": sorted(os.listdir("/")),
                            "etc": sorted(os.listdir("/etc")),
                            "sys": sorted(os.listdir("/sys")),
                            "later": os.listdir(at["state"] + "/view"),
                            "errors": errors,
                            "roots": points.count("/"),
                            "python": subprocess.run(
                                [sys.executable, "-I", "-c", "import json, hashlib"]
                            ).returncode,
                        }
                        os.write(w, json.dumps(says).encode())
                    except BaseException as e:  # noqa: BLE001
                        os.write(w, json.dumps({"error": repr(e)}).encode())
                    finally:
                        os._exit(0)
                os.close(w)
                os.close(ready[1])
                os.read(ready[0], 1)
                N.mount("launch", at["state"] + "/view", "tmpfs", 0)
                Path(at["state"], "view", "arrives").touch()
                os.write(made[1], b"x")
                with os.fdopen(r) as f:
                    got = dict(json.loads(f.read()))
                os.waitpid(pid, 0)
                N._libc.umount2((at["state"] + "/view").encode(), N.MNT_DETACH)
                N._libc.umount2(at["state"].encode(), N.MNT_DETACH)
                return got

        got = _in_own_namespace(body)
        assert isinstance(got, dict)
        self.assertNotIn("error", got)
        self.assertLessEqual(
            set(got["top"]),
            set("bin dev etc lib lib64 proc run sbin sys tmp usr var".split())
            | {os.path.realpath(self.HOME).split("/")[1]},
        )
        self.assertLessEqual(
            set(got["etc"]),
            set(
                "alternatives hosts ld.so.cache localtime nsswitch.conf resolv.conf ssl".split()
            ),
        )
        self.assertLessEqual(set(got["sys"]), {"devices", "fs", "kernel"})
        self.assertEqual(got["later"], ["arrives"])
        self.assertEqual(got["errors"], [errno.EROFS] * 3)
        self.assertEqual(got["roots"], 1, "the machine's root folder is still there")
        self.assertEqual(got["python"], 0)

    def test_it_sees_its_own_unit_among_the_cgroups(self) -> None:
        with open("/proc/self/cgroup") as f:
            mine = f.read().strip().rpartition("::")[2]
        if mine == "/":
            self.skipTest("this test runs in the first cgroup")

        def body() -> dict[str, object]:
            entry = ("folder", mine.strip("/"), N.cgroup_dir(mine))
            N.show_only("/sys/fs/cgroup", [entry])
            at, beside = "/sys/fs/cgroup", []
            for part in mine.strip("/").split("/"):
                beside.append(os.listdir(at) == [part])
                at += "/" + part
            return {
                "beside": beside,
                "stat": "usage_usec" in Path(at, "cpu.stat").read_text(),
                "me": str(os.getpid()) in Path(at, "cgroup.procs").read_text().split(),
            }

        got = _in_own_namespace(body)
        self.assertEqual(
            got,
            {"beside": [True] * mine.strip("/").count("/") + [True], "stat": True}
            | {"me": True},
        )

    def test_only_a_walled_device_gets_them(self) -> None:
        """the namespaces and the root folder of a tree, with the walls and without; no other kind of process has walls"""
        for kind, unit, want in (
            ("tree", "", [os.CLONE_NEWNS]),
            (
                "tree",
                "a.slice/ios-linux-app-x.service",
                [os.CLONE_NEWNS, os.CLONE_NEWUTS],
            ),
            ("supervise", "", [os.CLONE_NEWNS]),
        ):
            spawn = object.__new__(N.Spawn)
            spawn.kind, spawn.peer, spawn.fds = kind, mock.Mock(), [0, 1, 2]
            spawn.limits, spawn.oom, spawn.umask, spawn.origin = {}, None, 0o022, ""
            spawn.env, spawn.tree_env, spawn.grouplist = {}, {}, []
            spawn.cwd = spawn.stdout = spawn.stderr = spawn.cwd_hint = None
            spawn.argv = ["/usr/bin/python3"]
            if unit:
                spawn.walled_unit = unit
            none = {k: 0 for k in ("CapInh", "CapPrm", "CapEff", "CapAmb", "CapBnd")}
            with contextlib.ExitStack() as stack:
                for name in (
                    "join_ns",
                    "mount",
                    "become",
                    "hide_state_and_home",
                    "drop_all_caps",
                    "place_fds",
                    "apply_redirects",
                    "_libc",
                ):
                    stack.enter_context(mock.patch.object(N, name))
                for name, answer in (
                    ("cgroup_procs_of", os.devnull),
                    ("read_record", {"real_state": "/home/someone/state"}),
                    ("cap_sets", none),
                    ("prepare_tree", []),
                ):
                    stack.enter_context(
                        mock.patch.object(N, name, mock.Mock(return_value=answer))
                    )
                walls = stack.enter_context(mock.patch.object(N, "Walls"))
                stack.enter_context(mock.patch.object(N.frostline_seccomp, "install"))
                unshare = stack.enter_context(mock.patch.object(N.os, "unshare"))
                for name in ("umask", "chdir", "execve"):
                    stack.enter_context(mock.patch.object(N.os, name))
                spawn.run(1000, 1000, "someone", "/home/someone", 2)
                asked = [c.args[0] for c in unshare.call_args_list]
                given = N.prepare_tree.call_args
            self.assertEqual(asked, want, (kind, unit))
            if unit:
                walls.assert_called_once_with(
                    unit, "/home/someone", "/home/someone/state"
                )
                self.assertIs(given.args[3], walls.return_value)
            else:
                walls.assert_not_called()
                self.assertTrue(given is None or given.args[3] is None)

    def test_a_walled_tree_has_its_cgroup_and_its_root_folder(self) -> None:
        """the last mounts before the kernel's rules for it; an ordinary tree has neither"""
        unit, entries = "a.slice/ios-linux-app-x.service", [("folder", "/usr", "")]
        cgroups = ("/sys/fs/cgroup", [("folder", unit, "/sys/fs/cgroup/" + unit)])
        for walls, want in (
            (
                mock.Mock(unit=unit, root="/roots/one", entries=entries),
                [("places", True), ("only", *cgroups), ("root", "/roots/one", entries)],
            ),
            (None, [("places", False), ("read-only", "/sys/fs/cgroup")]),
        ):
            order: list[object] = []
            ng = mock.Mock(MANDATORY_STATE_HIDES=())
            ng.landlock_abi.return_value = N.LANDLOCK_SCOPES_ABI
            ng.isolate.side_effect = lambda *a, o=order, **k: o.append("rules")

            def places(_: int, walled: bool = False, o: list = order) -> list[str]:
                o.append(("places", walled))
                return []

            def noted(what: str, o: list = order) -> Callable[..., None]:
                return lambda *a: o.append((what, *a))

            with (
                mock.patch.object(N, "ng", ng),
                mock.patch.object(N, "mount"),
                mock.patch.object(N, "mount_tree_proc"),
                mock.patch.object(N, "mount_private_ptys"),
                mock.patch.object(N, "hide_dirs", return_value=["/var/lib/incus"]),
                mock.patch.object(
                    N, "mountinfo_rows", return_value=[("/h", "", "", "")]
                ),
                mock.patch.object(N, "show_tree_places", places),
                mock.patch.object(N, "show_only", noted("only")),
                mock.patch.object(N, "set_ro_recursive", noted("read-only")),
                mock.patch.object(N, "enter_root", noted("root")),
                mock.patch.object(N.os, "unshare"),
                mock.patch.object(N.os, "makedirs"),
            ):
                N.prepare_tree(1000, "/h", [], walls)
            self.assertEqual(order, [*want, "rules"])

    def test_the_machine_keeps_its_name(self) -> None:
        """The device's name is set where the name is its own, and its root folder is made while the service is root still"""
        source = Path(N.__file__).read_text()
        run = source[source.index("    def run(self, uid: int") :]
        own, walls = "os.unshare(os.CLONE_NEWUTS)", "walls = Walls("
        self.assertLess(run.index(own), run.index(walls))
        self.assertLess(run.index(walls), run.index("become(uid, gid"))
        self.assertEqual(source.count(own), 1)
        self.assertEqual(source.count("sethostname("), 1)
        with (
            mock.patch.object(N, "root_entries", return_value=[]) as entries,
            mock.patch.object(N, "root_folder", return_value="/roots/one"),
            mock.patch.object(N.socket, "sethostname") as named,
        ):
            got = N.Walls("/a.slice/b.service", "/h", "/s")
        named.assert_called_once_with("iphone")
        entries.assert_called_once_with("/h", "/s")
        self.assertEqual((got.unit, got.root), ("a.slice/b.service", "/roots/one"))


class TreeState(unittest.TestCase):
    """A tree's state folder shows the shared content and its own entries only: the grant its supervisor's supervise carried"""

    def test_a_grant_names_own_entries_never_a_whole_container(self) -> None:
        ok = json.dumps(
            [
                {"kind": "dir", "path": "dn-abcdefgh"},
                {"kind": "dir", "path": "appdata/d1"},
                {"kind": "file", "path": "secrets/s1.json"},
                {"kind": "file", "path": ".sr-lock-k"},
            ]
        )
        self.assertEqual(N.parse_grant(ok)[1], ("dir", ("appdata", "d1")))
        self.assertEqual(N.parse_grant(None), [])
        shown = json.dumps(
            [
                {"kind": "dir", "path": "dn-abcdef01"},
                {"kind": "dir", "path": "appdata", "from": "dn-abcdef01/v/appdata"},
                {
                    "kind": "dir",
                    "path": "dn-01234567",
                    "from": "protected/views/.ns-abcdef01",
                },
                {"kind": "link", "path": "lnk", "to": "protected/views/.ns-abcdef01"},
            ]
        )
        self.assertEqual(
            N.parse_grant(shown),
            [
                ("dir", ("dn-abcdef01",)),
                ("dir", ("appdata",), ("dn-abcdef01", "v", "appdata")),
                ("dir", ("dn-01234567",), ("protected", "views", ".ns-abcdef01")),
                (
                    "link",
                    ("lnk",),
                    N.STATE_TARGET + "/protected/views/.ns-abcdef01",
                ),
            ],
        )
        for bad in (
            {"kind": "dir", "path": "appdata", "from": "appdata"},
            {"kind": "dir", "path": "appdata", "from": "dn-x/v"},
            {"kind": "link", "path": "dn-01234567", "to": "../etc"},
            {"kind": "link", "path": "x"},
        ):
            with self.subTest(bad=bad), self.assertRaises(N.Refused):
                N.parse_grant(json.dumps([bad]))
        # each entry is the device's own: shown only from its own folder, one device folder per grant, and the core's private
        # folders at no depth
        own = {"kind": "dir", "path": "dn-abcdef01"}
        for bad in (
            [own, {"kind": "dir", "path": "appdata", "from": "dn-12345678/v/appdata"}],
            [{"kind": "dir", "path": "appdata", "from": "dn-abcdef01/v/appdata"}],
            [own, {"kind": "dir", "path": "dn-12345678"}],
            [own, {"kind": "dir", "path": "a/core-io"}],
            [own, {"kind": "file", "path": "protected/view/x"}],
            [own, {"kind": "dir", "path": "x", "from": "dn-abcdef01/dispatch"}],
            [own, {"kind": "link", "path": "dn-01234567", "to": "control-socket/x"}],
            # nothing below another device's folder, and the one spare is the device's own build folder
            [own, {"kind": "dir", "path": "dn-12345678/p"}],
            [own, {"kind": "file", "path": "dn-12345678/p/.darlingserver.sock"}],
            [own, {"kind": "link", "path": "lnk", "to": "dn-12345678/p"}],
            [own, {"kind": "link", "path": "dn-12345678", "to": "protected/x"}],
            [
                own,
                {
                    "kind": "dir",
                    "path": "dn-12345678",
                    "from": "protected/views/.ns-12345678",
                },
            ],
            [
                own,
                {
                    "kind": "dir",
                    "path": "dn-1234/x",
                    "from": "protected/views/.ns-abcdef01",
                },
            ],
            [
                {
                    "kind": "dir",
                    "path": "dn-12345678",
                    "from": "protected/views/.ns-abcdef01",
                }
            ],
        ):
            with self.subTest(bad=bad), self.assertRaises(N.Refused):
                N.parse_grant(json.dumps(bad))
        for bad in (
            "appdata",
            "control",
            "launch",
            "controller-runs",
            "secrets",
            "core-io",
            "view",
            "dispatch",
            "control-socket",
            "device-io",
            "frostline-apps",
            "protected",
            "frostline-agent",
            "arm-dnssd",
            "a/../b",
            "/abs",
            "a//b",
            "",
            "a/./b",
        ):
            with self.subTest(bad=bad), self.assertRaises(N.Refused):
                N.parse_grant(json.dumps([{"kind": "dir", "path": bad}]))
        # the old runner folder's name (by its sha256: the source does not spell it) is refused whole like "launch"
        sample = hashlib.sha256(b"old-runner").hexdigest()
        with (
            mock.patch.object(N, "OLD_RUNNER_DIR_SHA256", sample),
            self.assertRaises(N.Refused),
        ):
            N.parse_grant(json.dumps([{"kind": "dir", "path": "old-runner"}]))
        for raw in (
            "{}",
            "[1]",
            "nope",
            json.dumps([{"kind": "link", "path": "dn-a"}]),
            json.dumps(
                [{"kind": "dir", "path": f"dn-{i}"} for i in range(N.GRANT_MAX + 1)]
            ),
        ):
            with self.subTest(raw=raw), self.assertRaises(N.Refused):
                N.parse_grant(raw)

    def test_a_grant_shows_one_staged_call_folder_of_device_io_and_nothing_else_of_it(
        self,
    ) -> None:
        """frostline test stages a run's products and --same-path copies in device-io/<call> before the run's launches exist; a
        launch's tree is shown that one folder (launch.py tree_grant), never device-io whole, below it, as a file or from elsewhere"""
        own = {"kind": "dir", "path": "dn-abcdef01"}
        self.assertIn(
            ("dir", ("device-io", "test-1279065776")),
            N.parse_grant(
                json.dumps([own, {"kind": "dir", "path": "device-io/test-1279065776"}])
            ),
        )
        for bad in (
            {"kind": "dir", "path": "device-io"},
            {"kind": "dir", "path": "device-io/test-1/products"},
            {"kind": "file", "path": "device-io/test-1"},
            {"kind": "link", "path": "device-io/test-1", "to": "runs/x"},
            {"kind": "dir", "path": "device-io/test-1", "from": "dn-abcdef01/io"},
            {"kind": "link", "path": "x", "to": "device-io/test-1"},
        ):
            with self.subTest(bad=bad), self.assertRaises(N.Refused):
                N.parse_grant(json.dumps([own, bad]))

    def test_only_a_supervise_takes_a_grant_from_its_request(self) -> None:
        req = {
            "argv": [],
            "nfds": 0,
            "grant": json.dumps([{"kind": "dir", "path": "dn-abcdefgh"}]),
        }
        me = N.Peer(os.getpid(), os.getuid(), os.getgid(), os.pidfd_open(os.getpid()))
        self.addCleanup(os.close, me.pidfd)
        with (
            mock.patch.object(N, "tree_argv", return_value=["w"]),
            mock.patch.object(N, "tree_environment", return_value={}),
        ):
            self.assertEqual(N.Spawn("tree", req, [0, 1, 2], me).grant, [])
            self.assertEqual(
                N.Spawn("supervise", req, [0, 1, 2], me).grant,
                [("dir", ("dn-abcdefgh",))],
            )

    def test_the_supervisor_record_is_read_only_for_the_live_supervisor(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(N, "account_dir", return_value=tmp),
        ):
            os.mkdir(os.path.join(tmp, "supervisors"))
            path = N.supervisor_file(1000, os.getpid())
            start = N.start_time(os.getpid())
            assert start is not None
            for body, want in (
                (json.dumps({"start": start, "grant": [["dir", ["dn-a"]]]}), True),
                (json.dumps({"start": start + 1, "grant": []}), False),
                (str(start), False),
                ("[]", False),
            ):
                with self.subTest(body=body):
                    Path(path).write_text(body)
                    rec = N.supervisor_record(1000, os.getpid())
                    self.assertEqual(rec is not None, want)
                    self.assertEqual(N.is_supervisor(1000, os.getpid()), want)
            os.unlink(path)
            self.assertIsNone(N.supervisor_record(1000, os.getpid()))

    def test_a_tree_masks_its_state_on_the_cover_and_shows_nothing_at_the_second_path(
        self,
    ) -> None:
        masks: list[str] = []
        ng = mock.Mock()
        with (
            mock.patch.object(N, "mask", masks.append),
            mock.patch.object(N, "ng", ng),
            mock.patch.object(N.os.path, "isdir", return_value=False),
        ):
            N.hide_state_and_home("/home/someone", "/srv/state", tree=True)
            self.assertEqual(masks, [])
            self.assertEqual(
                ng.confine_state.call_args.args[1:], ("/srv/state", os.getuid(), [])
            )
            self.assertEqual(ng.confine_state.call_args.kwargs, {"masks": ("core-io",)})
            N.hide_state_and_home("/home/someone", "/srv/state")
            self.assertEqual(masks[0], N.STATE_TARGET + "/core-io")


class Facts(unittest.TestCase):
    """op facts: what /proc says of the asker's own process that hidepid hides from it, pinned by its pidfs inode (#2134 B')"""

    def ask(self, pid: object, ino: object, uid: int | None = None) -> N.Reply:
        me = N.Peer(
            os.getpid(),
            os.getuid() if uid is None else uid,
            os.getgid(),
            os.pidfd_open(os.getpid()),
        )
        self.addCleanup(os.close, me.pidfd)
        return N.facts_of(me, {"pid": pid, "ino": ino})

    def test_own_process_by_its_inode(self) -> None:
        import frostline_sessions as SS

        ino = SS.pidfs_inode(os.getpid())
        assert ino is not None
        got = self.ask(os.getpid(), ino)
        self.assertEqual(got["uids"], [os.getuid()] * 4)
        self.assertEqual(got["gids"], [os.getgid()] * 4)
        self.assertFalse(got["nnp"])
        with open("/proc/self/cgroup") as f:
            self.assertIn(f"0::{got['cgroup']}", f.read().splitlines())

    def test_another_task_another_account_or_an_ended_one_is_the_same_refusal(
        self,
    ) -> None:
        import frostline_sessions as SS

        ino = SS.pidfs_inode(os.getpid())
        assert ino is not None
        child = subprocess.Popen(["true"])
        child_ino = SS.pidfs_inode(child.pid)
        child.wait()
        cases = {
            "another task": (os.getpid(), ino + 1, None),
            "another account": (os.getpid(), ino, os.getuid() + 1),
            "pid 1 under its own inode": (1, SS.pidfs_inode(1) or 1, None),
            "ended": (child.pid, child_ino or 1, None),
        }
        for name, (pid, i, uid) in cases.items():
            with self.subTest(name), self.assertRaises(N.Refused) as e:
                self.ask(pid, i, uid)
            self.assertEqual(
                (str(e.exception), e.exception.code),
                ("no such process of yours", "not-found"),
            )
        for bad in (
            {"pid": "1", "ino": 2},
            {"pid": 1, "ino": True},
            {"pid": 0, "ino": 2},
        ):
            with self.subTest(bad=bad), self.assertRaises(N.Refused) as e:
                self.ask(bad["pid"], bad["ino"])
            self.assertEqual(e.exception.code, "protocol")

    def test_a_live_task_that_cannot_be_read_is_not_an_ended_one(self) -> None:
        """a read that fails on a task still alive is its own answer (the core's thread check refuses on it), never "not-found",
        which the check takes as a thread that ended"""
        import builtins

        import frostline_sessions as SS

        ino = SS.pidfs_inode(os.getpid())
        real = builtins.open

        def failing(path: Any, *a: Any, **k: Any) -> Any:  # noqa: ANN401
            if str(path).endswith("/status"):
                raise PermissionError("nsproxy gone")
            return real(path, *a, **k)

        with mock.patch("builtins.open", failing), self.assertRaises(N.Refused) as e:
            self.ask(os.getpid(), ino)
        self.assertEqual(e.exception.code, "unreadable")

    def test_view_of_a_thread_by_its_own_inode(self) -> None:
        """what the core's device-thread check reads of a thread hidepid hides from it: process id, state, process start, mounts.
        The mount table is a fixture: the host's own (49 KB on the shared dev box, 12-19) is not the test's to size"""
        ready, done = threading.Event(), threading.Event()
        tid: list[int] = []

        def run() -> None:
            tid.append(threading.get_native_id())
            ready.set()
            done.wait(10)

        t = threading.Thread(target=run)
        t.start()
        self.addCleanup(t.join)
        self.addCleanup(done.set)
        ready.wait(10)
        fd = os.pidfd_open(tid[0], N.PIDFD_THREAD)
        ino = os.fstat(fd).st_ino
        os.close(fd)
        me = N.Peer(os.getpid(), os.getuid(), os.getgid(), os.pidfd_open(os.getpid()))
        self.addCleanup(os.close, me.pidfd)
        real_open, read, served = open, [], []

        class Table(io.StringIO):
            def close(self) -> None:
                self.read_to = self.tell()  # how far the service read
                super().close()

        def view(size: int) -> tuple[N.Reply, str]:
            """facts_of with the thread's mount table `size` bytes long (each file served goes in `served`): -> the answer, the table"""
            row = "36 25 0:32 / /run/frostline rw,nosuid - tmpfs tmpfs rw\n"
            table, f = (row * (size // len(row) + 1))[:size], Table()

            def fixture(path: Any, *args: Any, **kwargs: Any) -> Any:  # noqa: ANN401
                if str(path).endswith("/mountinfo"):
                    read.append(str(path))
                    served.append(f)
                    f.write(table)
                    f.seek(0)
                    return f
                return real_open(path, *args, **kwargs)

            with mock.patch("builtins.open", fixture):
                return N.facts_of(me, {"pid": tid[0], "ino": ino, "view": True}), table

        got, table = view(N.FACTS_VIEW_MAX)  # the largest table answered
        # the thread's own table, not its process's or the service's
        self.assertEqual(read, [f"/proc/{tid[0]}/mountinfo"])
        with open("/proc/self/stat") as f:
            start = f.read().rsplit(") ", 1)[1].split()[19]
        self.assertEqual(
            (got["tgid"], got["state"], got["start"], got["mountinfo"]),
            (os.getpid(), got["state"][:1], start, table),
        )
        self.assertIn(got["state"], ("R", "S"))
        self.assertNotIn("mountinfo", N.facts_of(me, {"pid": tid[0], "ino": ino}))
        # one byte over, and far over: refused, and read no further
        for size in (N.FACTS_VIEW_MAX + 1, 10 * N.FACTS_VIEW_MAX):
            with self.assertRaises(N.Refused) as e:
                view(size)
            self.assertEqual(e.exception.code, "too-large")
            self.assertEqual(
                e.exception.args[0], "the mount table is too large to answer"
            )
            self.assertEqual(served[-1].read_to, N.FACTS_VIEW_MAX + 1)
        with self.assertRaises(N.Refused) as e:
            N.facts_of(me, {"pid": tid[0], "ino": ino, "view": 1})
        self.assertEqual(e.exception.code, "protocol")


class FactsOfTasks(unittest.TestCase):
    """op facts with `tasks`: several of the asker's tasks in one answer, of each mount table only the rows over the folders named. A
    device's table has rows for every device of the account that is up: with several the whole one no longer fitted an answer, and
    every command that needs the core's private folder was refused"""

    OVER = ("/var/lib/frostline/core-io", "/home/u/state/core-io")
    ROWS = (
        "24 1 0:19 / / rw - overlay overlay rw\n",
        "25 24 8:1 /home/u/state /var/lib/frostline rw - ext4 /dev/root rw\n",
        "30 25 0:20 / /var/lib/frostline/core-io ro,nosuid,nodev,noexec - tmpfs frostline-nsguard ro\n",
        "31 24 0:21 / /home/u/state/core-io ro,nosuid,nodev,noexec - tmpfs frostline-nsguard ro\n",
    )

    def setUp(self) -> None:
        import frostline_sessions as SS

        self.SS = SS

    def peer(self, uid: int | None = None) -> N.Peer:
        me = N.Peer(
            os.getpid(),
            os.getuid() if uid is None else uid,
            os.getgid(),
            os.pidfd_open(os.getpid()),
        )
        self.addCleanup(os.close, me.pidfd)
        return me

    def pair(self, pid: int) -> list[int]:
        return [pid, self.SS.pidfs_inode(pid) or 1]

    def child(self) -> int:
        p = subprocess.Popen(["sleep", "60"])
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        return p.pid

    def ask(
        self,
        tasks: object,
        over: object = OVER,
        uid: int | None = None,
    ) -> N.Reply:
        named = list(over) if isinstance(over, tuple) else over
        return N.facts_of_tasks(self.peer(uid), {"tasks": tasks, "over": named})

    def phones(self, n: int) -> str:
        """the rows N devices of the account leave in a mount table, about 8 KB each"""
        row = "%d 25 8:1 /home/u/state/dn-%08x/p/%d /var/lib/frostline/dn-%08x/p/%d rw,nosuid,nodev master:%d - ext4 /dev/root rw\n"
        return "".join(
            row % (100 + 64 * k + i, k, i, k, i, i) for k in range(n) for i in range(64)
        )

    def test_the_answer_is_the_rows_over_the_folders_however_many_devices_are_up(
        self,
    ) -> None:
        me = self.pair(os.getpid())
        for n in (0, 1, 8, 40, 248):
            table = self.ROWS[0] + self.phones(n) + "".join(self.ROWS[1:])
            with (
                self.subTest(devices=n, table=len(table)),
                mock.patch.object(N, "whole_table", return_value=table),
            ):
                got = self.ask([me] * N.FACTS_TASKS_MAX)
                self.assertEqual(got["tables"], ["".join(self.ROWS)])
                self.assertEqual(got["over"], list(self.OVER))
                self.assertEqual({t["table"] for t in got["tasks"]}, {0})
                self.assertEqual(len(got["tasks"]), N.FACTS_TASKS_MAX)

    def test_every_row_at_or_above_a_folder_stays_and_no_other(self) -> None:
        """a row left out could be the mount that uncovers the folder, so one that might be read as such stays too"""
        stay = [
            "40 24 0:30 / /var rw - tmpfs t rw\n",
            "41 24 0:31 / /var/lib rw shared:1 master:2 - tmpfs t rw\n",
            "42 30 0:32 / /var/lib/frostline/core-io rw - tmpfs t rw\n",
            "43 24 0:33 / / rw - tmpfs t rw\n",
            "44 24 0:34 / /home/u rw - fuse x rw\n",
            "45 24 0:35 / /home/u/ rw - fuse x rw\n",
            "not a row\n",
            "46 24 0:36 / /mnt/a\u00a0b rw - tmpfs t rw\n",
            "47 24 0:37 / /mnt/a\rb rw - tmpfs t rw\n",
            "48 24  0:38 / /mnt rw - tmpfs t rw\n",
        ]
        go = [
            "50 24 0:40 / /var/lib/frostline/core-io/below rw - tmpfs t rw\n",
            "51 24 0:41 / /var/lib/frostline/core rw - tmpfs t rw\n",
            "52 24 0:42 / /var/lib/frostline/core-io2 rw - tmpfs t rw\n",
            "53 24 0:43 /var/lib /mnt rw - tmpfs t rw\n",
            "54 24 0:44 / /var/lib/frostline/core-io//deleted rw - tmpfs t rw\n",
            "55 24 0:45 / /mnt/\u00e9 rw - tmpfs t rw\n",
        ]
        points = N.points_over(list(self.OVER))
        table = "".join(r for i, s in enumerate(stay) for r in (s, go[i % len(go)]))
        self.assertEqual(N.rows_over(table, points), "".join(stay))
        for space in "\t\v\f\r\x1c\x1d\x1e\x1f\x85\u00a0\u2003\u3000":
            row = f"61 24 0:51 / /mnt/a{space}b rw - tmpfs t rw\n"
            with self.subTest(space=hex(ord(space))):
                self.assertEqual(N.rows_over(row, points), row)
        for name, raw in (
            ("a b", "a\\040b"),
            ("a\\b", "a\\134b"),
            ("a\\040b", "a\\134040b"),
            ("a\tb\nc", "a\\011b\\012c"),
            ("\u00e9", "\u00e9"),
        ):
            row = f"60 24 0:50 / /home/{raw} rw - tmpfs t rw\n"
            with self.subTest(name):
                self.assertEqual(
                    N.rows_over(row, N.points_over([f"/home/{name}/core-io"])), row
                )
                self.assertEqual(N.rows_over(row, points), "")

    def test_each_task_has_its_answer_in_the_order_asked(self) -> None:
        """another account's, an ended one and one under another inode are the same answer, whatever their tables are"""
        ended = subprocess.Popen(["true"])
        ended_pair = self.pair(ended.pid)
        ended.wait()
        child = self.child()
        me = self.pair(os.getpid())
        tasks = [self.pair(child), self.pair(1), me, ended_pair, [me[0], me[1] + 1]]
        got = self.ask(tasks)
        self.assertEqual([[t["pid"], t["ino"]] for t in got["tasks"]], tasks)
        self.assertEqual(
            [t.get("gone") for t in got["tasks"]], [None, True, None, True, True]
        )
        for t in (got["tasks"][1], got["tasks"][3], got["tasks"][4]):
            self.assertEqual(set(t), {"pid", "ino", "gone"})
        for t in (got["tasks"][0], got["tasks"][2]):
            with open(f"/proc/{t['pid']}/stat") as f:
                self.assertEqual(t["start"], f.read().rsplit(") ", 1)[1].split()[19])
            with open(f"/proc/{t['pid']}/cgroup") as f:
                self.assertIn(f"0::{t['cgroup']}\n", f.readlines())
            self.assertEqual(t["tgid"], t["pid"])
            self.assertIn(t["state"], ("R", "S", "D"))
        # both are in this namespace: one table, and it is what the kernel says now
        self.assertEqual((got["tasks"][0]["table"], got["tasks"][2]["table"]), (0, 0))
        with open("/proc/self/mountinfo") as f:
            self.assertEqual(
                got["tables"], [N.rows_over(f.read(), N.points_over(list(self.OVER)))]
            )

    def test_a_table_of_another_account_is_neither_read_nor_answered(self) -> None:
        with mock.patch.object(N, "whole_table") as read:
            got = self.ask([self.pair(os.getpid())], uid=os.getuid() + 1)
        self.assertEqual(got["tasks"][0]["gone"], True)
        self.assertEqual(got["tables"], [])
        read.assert_not_called()

    def test_a_task_that_ends_while_it_is_read_leaves_no_table(self) -> None:
        """its number may name another account's task by then"""
        p = subprocess.Popen(["sleep", "60"])
        pair = self.pair(p.pid)

        def ends(pid: int) -> str:
            p.kill()
            p.wait()
            return "".join(self.ROWS)

        def ends_after(tables: N.Tables, pid: int) -> tuple[Any, Any]:
            said = of(tables, pid)
            q.kill()
            q.wait()
            return said

        of, q = N.Tables.of, subprocess.Popen(["sleep", "60"])
        other = self.pair(q.pid)
        for ended, patch in (
            (pair, mock.patch.object(N, "whole_table", ends)),
            (other, mock.patch.object(N.Tables, "of", ends_after)),
        ):
            with patch:
                got = self.ask([ended])
            self.assertEqual(
                got["tasks"], [{"pid": ended[0], "ino": ended[1], "gone": True}]
            )
            self.assertEqual(got["tables"], [])

    def test_a_live_task_that_cannot_be_read_refuses_the_whole_request(self) -> None:
        with (
            mock.patch.object(N, "whole_table", side_effect=PermissionError),
            self.assertRaises(N.Refused) as e,
        ):
            self.ask([self.pair(os.getpid())])
        self.assertEqual(e.exception.code, "unreadable")

    def test_tasks_of_two_namespaces_share_no_table(self) -> None:
        keys = iter([(1,), (1,), (2,), (2,), (1,)])
        tables = iter([self.ROWS[0], "".join(self.ROWS)])
        me = self.pair(os.getpid())
        with (
            mock.patch.object(N.Tables, "key", lambda *_: next(keys)),
            mock.patch.object(N, "whole_table", lambda _: next(tables)),
        ):
            got = self.ask([me, me, me])
        self.assertEqual([t["table"] for t in got["tasks"]], [0, 1, 0])
        self.assertEqual(got["tables"], [self.ROWS[0], "".join(self.ROWS)])
        # one that moved to another namespace while its table was read: nobody shares what was read
        keys = iter([(1,), (2,), (1,), (1,)])
        tables = iter([self.ROWS[0], "".join(self.ROWS)])
        with (
            mock.patch.object(N.Tables, "key", lambda *_: next(keys)),
            mock.patch.object(N, "whole_table", lambda _: next(tables)),
        ):
            self.assertEqual([t["table"] for t in self.ask([me, me])["tasks"]], [0, 1])

    def test_an_answer_too_large_for_one_message_is_refused(self) -> None:
        keys = iter((i // 2,) for i in range(2 * N.FACTS_TASKS_MAX))
        big = "".join(self.ROWS) + self.ROWS[2] * 20
        me = self.pair(os.getpid())
        with (
            mock.patch.object(N.Tables, "key", lambda *_: next(keys)),
            mock.patch.object(N, "whole_table", return_value=big),
            self.assertRaises(N.Refused) as e,
        ):
            self.ask([me] * N.FACTS_TASKS_MAX)
        self.assertEqual(e.exception.code, "too-large")

    def test_a_request_names_few_tasks_and_one_or_two_clean_folders(self) -> None:
        me = self.pair(os.getpid())
        for bad in (
            [],
            "/var",
            ["var"],
            [""],
            ["/var/"],
            ["/var/../etc"],
            ["/var/./x"],
            ["//var"],
            ["/a\0b"],
            [1],
            [None],
            {"/a": 1},
            None,
            ["/" + "x" * 4096],
            ["/a", "/b", "/c"],
        ):
            with self.subTest(over=bad), self.assertRaises(N.Refused) as e:
                self.ask([me], bad)
            self.assertEqual(e.exception.code, "protocol")
        for bad in (
            [],
            None,
            me,
            [me[:1]],
            [[str(me[0]), me[1]]],
            [[True, 1]],
            [[0, 1]],
            [[-1, 1]],
            [[1, 1 << 64]],
            [me] * (N.FACTS_TASKS_MAX + 1),
        ):
            with self.subTest(tasks=bad), self.assertRaises(N.Refused) as e:
                self.ask(bad)
            self.assertEqual(e.exception.code, "protocol")


class WholeTable(unittest.TestCase):
    """the service reads a mount table whole and from one moment, or not at all"""

    class Kernel(io.BytesIO):
        """a mountinfo the kernel hands out in small pieces; `then` runs once after the first piece"""

        def __init__(self, text: bytes, then: Any = None) -> None:  # noqa: ANN401
            super().__init__(text)
            self.then, self.most = then, 0

        def read(self, n: int | None = -1, /) -> bytes:
            got = super().read(min(n or 0, 4096))
            self.most = max(self.most, self.tell())
            then, self.then = self.then, None
            if then:
                then(self)
            return got

        def fileno(self) -> int:
            return 0

    def table(self, kernel: Kernel, changes: list[bool]) -> str:
        """whole_table of KERNEL, whose poll tells CHANGES one after another, then no more"""
        told = iter(changes)
        poll = mock.Mock()
        poll.return_value.poll = lambda _ms: [(0, 8)] if next(told, False) else []
        with (
            mock.patch("builtins.open", lambda *a, **k: kernel),
            mock.patch.object(N.select, "poll", poll),
        ):
            return N.whole_table(1)

    def test_a_table_that_changes_while_it_is_read_is_read_again_from_its_start(
        self,
    ) -> None:
        old, new = (
            b"1 0 0:1 / /old rw - t t rw\n" * 400,
            b"2 0 0:1 / /new rw - t t rw\n" * 400,
        )

        def change(kernel: io.BytesIO) -> None:
            at = kernel.tell()
            kernel.seek(0)
            kernel.write(new)
            kernel.seek(at)

        self.assertEqual(self.table(self.Kernel(old, change), [True]), new.decode())
        with self.assertRaises(N.Refused) as e:
            self.table(self.Kernel(old), [True] * 1000)
        self.assertEqual(e.exception.code, "unreadable")

    def test_a_long_or_cut_table_is_refused_and_read_no_further(self) -> None:
        row = b"1 0 0:1 / /x rw - t t rw\n"
        fits = row * (N.FACTS_TABLE_MAX // len(row))
        self.assertEqual(self.table(self.Kernel(fits), []), fits.decode())
        long = self.Kernel(fits + row * 4000)
        with self.assertRaises(N.Refused) as e:
            self.table(long, [])
        self.assertEqual(e.exception.code, "too-large")
        self.assertEqual(long.most, N.FACTS_TABLE_MAX + 1)
        with self.assertRaises(N.Refused) as e:
            self.table(self.Kernel(row + row[:-4]), [])
        self.assertEqual(e.exception.code, "unreadable")

    def test_the_kernels_own(self) -> None:
        with open("/proc/self/mountinfo") as f:
            self.assertEqual(N.whole_table(os.getpid()), f.read())


class FactsConnection(unittest.TestCase):
    """the core's facts connection (root ruling 12-07, option a): one worker serves every facts request on it, each read afresh,
    the asker classified again before each; another operation, an asker turned device, idleness or a close end it"""

    def setUp(self) -> None:
        import frostline_sessions as SS

        self.SS = SS

    def serve(self, **patches: object) -> tuple[socket.socket, int]:
        """the service's worker for one connection (N.handle, in a forked child as the accept loop runs it); the test is the asker"""
        mine, theirs = socket.socketpair()
        worker = os.fork()
        if worker == 0:  # pragma: no cover - the child
            mine.close()
            code = 0
            try:
                with contextlib.ExitStack() as stack:
                    stack.enter_context(mock.patch.object(N.ARB, "admit"))
                    stack.enter_context(
                        mock.patch.object(N, "SERVER_PID", os.getppid())
                    )  # the test is the accept loop
                    for name, value in patches.items():
                        stack.enter_context(mock.patch.object(N, name, value))
                    N.handle(theirs)
            except BaseException:  # noqa: BLE001
                code = 1
            finally:
                os._exit(code)
        theirs.close()
        self.addCleanup(mine.close)
        return mine, worker

    def ask(self, conn: socket.socket, pid: int, op: str = "facts") -> dict[str, Any]:
        ino = self.SS.pidfs_inode(pid) or 1
        proto.send_frame(conn, {"v": proto.PROTOCOL, "op": op, "pid": pid, "ino": ino})
        return proto.recv_frame(conn)[0]

    def ended(self, conn: socket.socket, worker: int) -> int:
        """the connection is closed by the worker, which exits; its exit code"""
        conn.settimeout(10)
        with self.assertRaises(EOFError):
            proto.recv_frame(conn)
        return os.waitstatus_to_exitcode(os.waitpid(worker, 0)[1])

    def target(self) -> subprocess.Popen[str]:
        """a process of the asker's account that sets NoNewPrivs on itself when told (as goru-worker sandboxes itself)"""
        code = "import ctypes,sys\nsys.stdin.readline()\nctypes.CDLL(None).prctl(38,1,0,0,0)\nprint('set',flush=True)\nsys.stdin.readline()\n"
        p = subprocess.Popen(
            [sys.executable, "-c", code],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        assert p.stdin is not None and p.stdout is not None
        self.addCleanup(p.wait)
        self.addCleanup(p.stdout.close)
        self.addCleanup(p.stdin.close)
        return p

    def test_a_target_that_set_no_new_privs_since_is_seen_with_it_on_the_same_connection(
        self,
    ) -> None:
        t = self.target()
        stdin, stdout = t.stdin, t.stdout
        assert stdin is not None and stdout is not None
        conn, worker = self.serve()
        first = self.ask(conn, t.pid)
        self.assertEqual((first["ok"], first["nnp"]), (True, False))
        stdin.write("\n")
        stdin.flush()
        self.assertEqual(stdout.readline().strip(), "set")
        second = self.ask(conn, t.pid)
        self.assertEqual((second["ok"], second["nnp"]), (True, True))
        self.assertEqual(
            os.waitpid(worker, os.WNOHANG), (0, 0)
        )  # the one worker answered both: no fork per request
        conn.shutdown(socket.SHUT_WR)
        self.assertEqual(self.ended(conn, worker), 0)

    def test_a_process_that_is_not_yours_is_one_refusal_and_the_connection_stays(
        self,
    ) -> None:
        conn, worker = self.serve()
        self.assertEqual(self.ask(conn, 1)["code"], "not-found")
        self.assertTrue(self.ask(conn, os.getpid())["ok"])
        conn.shutdown(socket.SHUT_WR)
        self.assertEqual(self.ended(conn, worker), 0)

    def test_questions_about_one_task_and_about_several_share_the_connection(
        self,
    ) -> None:
        conn, worker = self.serve()
        me = [os.getpid(), self.SS.pidfs_inode(os.getpid())]
        several = {"v": proto.PROTOCOL, "op": "facts", "tasks": [me], "over": ["/x"]}
        for _ in range(2):
            proto.send_frame(conn, several)
            got = proto.recv_frame(conn)[0]
            self.assertEqual((got["ok"], got["over"]), (True, ["/x"]))
            self.assertEqual(got["tasks"][0]["tgid"], os.getpid())
            self.assertTrue(self.ask(conn, os.getpid())["ok"])
        proto.send_frame(conn, several | {"over": ["x"]})
        self.assertEqual(proto.recv_frame(conn)[0]["code"], "protocol")
        self.assertEqual(self.ended(conn, worker), 0)

    def test_another_operation_ends_the_connection(self) -> None:
        conn, worker = self.serve()
        self.assertTrue(self.ask(conn, os.getpid())["ok"])
        self.assertEqual(self.ask(conn, os.getpid(), op="hello")["code"], "protocol")
        self.assertEqual(self.ended(conn, worker), 0)

    def test_an_asker_that_became_a_device_process_is_refused_and_the_connection_ends(
        self,
    ) -> None:
        asker, real, seen = os.getpid(), N.cgroup_and_nnp, []

        def nnp_from_the_second_reading(pid: int) -> tuple[str, bool]:
            cgroup, nnp = real(pid)
            if pid == asker:
                seen.append(pid)
                return cgroup, len(seen) > 1
            return cgroup, nnp

        conn, worker = self.serve(cgroup_and_nnp=nnp_from_the_second_reading)
        self.assertTrue(self.ask(conn, os.getpid())["ok"])
        self.assertEqual(self.ask(conn, os.getpid())["code"], "permission")
        self.assertEqual(self.ended(conn, worker), 0)

    def test_a_worker_whose_service_ended_serves_no_further_request(self) -> None:
        conn, worker = self.serve(SERVER_PID=1)  # its accept loop is gone
        self.assertTrue(
            self.ask(conn, os.getpid())["ok"]
        )  # the first request was taken while the service ran
        proto.send_frame(
            conn, {"v": proto.PROTOCOL, "op": "facts", "pid": os.getpid(), "ino": 1}
        )
        self.assertEqual(self.ended(conn, worker), 0)

    def test_an_idle_connection_ends(self) -> None:
        conn, worker = self.serve(FACTS_IDLE_S=0.2)
        self.assertTrue(self.ask(conn, os.getpid())["ok"])
        self.assertEqual(self.ended(conn, worker), 0)


def _in_own_namespace(body: Callable[[], object]) -> object:
    """body's answer, run in a forked child that holds a user and mount namespace of its own (its uid is 0 there), or SkipTest
    when this kernel gives none to an unprivileged process."""
    r, w = os.pipe()
    pid = os.fork()
    if pid == 0:
        os.close(r)
        out: object
        if no := enter_own_namespace():
            out = {"skip": no}
        else:
            try:
                out = {"ok": body()}
            except BaseException as e:  # noqa: BLE001
                out = {"error": repr(e)}
        os.write(w, json.dumps(out).encode())
        os._exit(0)
    os.close(w)
    with os.fdopen(r) as f:
        got = json.loads(f.read() or '{"error": "no answer"}')
    os.waitpid(pid, 0)
    if "skip" in got:
        raise unittest.SkipTest(got["skip"])
    if "error" in got:
        raise AssertionError(got["error"])
    return got["ok"]


class PoolPolicyFolder(unittest.TestCase):
    """root 12-13: the warm pool's policy reaches the core's namespace live. nsd binds root's one policy folder read-only into the
    namespace's /etc/frostline (never a copy, which a build takes only once every device has ended, a standby among them), so a
    file written, replaced or removed after the core started is what the core reads at its next down."""

    def test_the_policy_folder_is_the_one_the_core_reads(self) -> None:
        go = (TOOLS.parents[1] / "go/adapters/hostfacts/stoptail_linux.go").read_text()
        self.assertIn(f'WarmPoolFile = "{N.POOL_DIR}/warm-pool"', " ".join(go.split()))
        self.assertNotIn("warm-pool", N.ADMIN_FILES)  # one way: bound, not copied

    def view(self, host_has: str | None) -> dict[str, object]:
        """make_etc in a namespace of its own, on a scratch ETC: what the view shows before and after the host's file changes"""
        with scratch_dir() as d:
            etc = os.path.join(d, "etc")
            os.mkdir(etc)
            if host_has is not None:
                os.mkdir(os.path.join(etc, "pool"), 0o755)
                Path(etc, "pool", "warm-pool").write_text(host_has)

            def body() -> dict[str, object]:
                host = os.open(
                    etc, os.O_RDONLY | os.O_DIRECTORY
                )  # the host's folder, kept before the tmpfs hides it
                N.make_etc({"state": "/var/lib/frostline\n"})
                pool = os.path.join(etc, "pool")
                seen: dict[str, object] = {
                    "etc": sorted(os.listdir(etc)),
                    "pool": sorted(os.listdir(pool)),
                    "text": Path(pool, "warm-pool").read_text()
                    if os.listdir(pool)
                    else None,
                }
                hostpool = os.open("pool", os.O_RDONLY | os.O_DIRECTORY, dir_fd=host)
                tmp = os.open(
                    "warm-pool.new", os.O_WRONLY | os.O_CREAT, 0o644, dir_fd=hostpool
                )
                os.write(tmp, b"2 5\n")
                os.close(tmp)
                os.rename(
                    "warm-pool.new",
                    "warm-pool",
                    src_dir_fd=hostpool,
                    dst_dir_fd=hostpool,
                )  # an editor's replace
                seen["after"] = Path(pool, "warm-pool").read_text()
                os.unlink("warm-pool", dir_fd=hostpool)
                seen["removed"] = sorted(os.listdir(pool))
                try:
                    Path(pool, "x").write_text("0")
                    seen["writable"] = True
                except OSError as e:
                    seen["writable"] = e.errno
                return seen

            with (
                mock.patch.object(N, "ETC", etc),
                mock.patch.object(N, "POOL_DIR", os.path.join(etc, "pool")),
                mock.patch.object(N, "check_root_path"),
            ):
                got = _in_own_namespace(body)
            self.assertTrue(
                os.path.isdir(os.path.join(etc, "pool"))
            )  # made on the host when missing
        assert isinstance(got, dict)
        return got

    def test_the_view_holds_the_hosts_policy_and_follows_its_changes(self) -> None:
        got = self.view("0\n")
        self.assertEqual(
            (got["etc"], got["pool"], got["text"]),
            (["pool", "state"], ["warm-pool"], "0\n"),
        )
        self.assertEqual((got["after"], got["removed"]), ("2 5\n", []))
        self.assertEqual(got["writable"], errno.EROFS)

    def test_a_host_with_no_policy_shows_none_and_a_later_one_appears(self) -> None:
        got = self.view(None)
        self.assertEqual((got["pool"], got["text"]), ([], None))
        self.assertEqual(got["after"], "2 5\n")  # written after the namespace was built
        self.assertEqual(got["writable"], errno.EROFS)

    def scratch_etc(self, d: str) -> contextlib.ExitStack:
        stack = contextlib.ExitStack()
        etc = os.path.join(d, "etc")
        os.makedirs(etc, exist_ok=True)
        stack.enter_context(mock.patch.object(N, "ETC", etc))
        stack.enter_context(mock.patch.object(N, "POOL_DIR", os.path.join(etc, "pool")))
        stack.enter_context(mock.patch.object(N, "check_root_path"))
        return stack

    def test_a_link_at_the_folder_is_refused(self) -> None:
        # O_NOFOLLOW: a link at /etc/frostline/pool is never followed into the folder it names
        with scratch_dir() as d, self.scratch_etc(d):
            os.mkdir(os.path.join(d, "elsewhere"))
            Path(d, "elsewhere", "warm-pool").write_text("9\n")
            os.symlink(os.path.join(d, "elsewhere"), N.POOL_DIR)

            def body() -> str:
                try:
                    N.make_etc({})
                except N.Refused as e:
                    return "refused: " + str(e)
                return "made: " + ",".join(os.listdir(N.POOL_DIR))

            got = _in_own_namespace(body)
        self.assertTrue(
            str(got).startswith("refused: ") and "not a folder" in str(got), got
        )

    def test_a_mount_under_the_hosts_folder_is_not_carried(self) -> None:
        # the bind is of the folder alone (no MS_REC): a mount someone made under the host's folder is not in the view
        with scratch_dir() as d, self.scratch_etc(d):
            os.makedirs(os.path.join(N.POOL_DIR, "sub"))

            def body() -> object:
                N.mount("none", os.path.join(N.POOL_DIR, "sub"), "tmpfs", 0, "size=16k")
                Path(N.POOL_DIR, "sub", "warm-pool").write_text("16\n")
                N.make_etc({})
                return sorted(os.listdir(os.path.join(N.POOL_DIR, "sub")))

            self.assertEqual(_in_own_namespace(body), [])

    def test_the_bind_is_private_under_a_shared_parent(self) -> None:
        # the bind takes no propagation from the namespace's / (a slave of the host's): a later mount under the host's folder
        # never reaches the view
        with scratch_dir() as d, self.scratch_etc(d):

            def body() -> object:
                N.mount(d, d, None, N.MS_BIND)
                N.mount(None, d, None, N.MS_SHARED)
                N.make_etc({})
                for line in Path("/proc/self/mountinfo").read_text().splitlines():
                    f = line.split(" ")
                    if f[4] == N.POOL_DIR:
                        return f[6 : f.index("-")]
                return "no bind"

            self.assertEqual(_in_own_namespace(body), [])

    def test_its_own_folder_is_0755_whatever_the_umask_and_one_already_there_is_kept(
        self,
    ) -> None:
        old = os.umask(0o077)
        self.addCleanup(os.umask, old)
        with scratch_dir() as d, self.scratch_etc(d):
            os.close(N.open_pool_dir())
            self.assertEqual(os.stat(N.POOL_DIR).st_mode & 0o7777, 0o755)
            os.chmod(N.POOL_DIR, 0o700)  # the admin's choice
            os.close(N.open_pool_dir())
            self.assertEqual(os.stat(N.POOL_DIR).st_mode & 0o7777, 0o700)


class AccountCgroups(unittest.TestCase):
    """#2124: another account must not read an account's cgroup counters or unit names; the account itself still reads them."""

    def make(self, tmp: str, uid: int) -> tuple[str, str]:
        slice_ = os.path.join(tmp, f"user-{uid}.slice")
        manager = os.path.join(slice_, f"user@{uid}.service")
        os.makedirs(os.path.join(manager, "app.slice"), mode=0o755)
        os.chmod(slice_, 0o755)
        os.chmod(manager, 0o755)
        return slice_, manager

    def test_the_slice_is_the_accounts_group_only_and_the_manager_the_accounts_only(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            slice_, manager = self.make(tmp, 1000)
            owners: list[tuple[int, int]] = []
            with mock.patch.object(
                N.os, "fchown", lambda _fd, u, g: owners.append((u, g))
            ):
                N.close_account_cgroups(1000, 1234, root=tmp)
            self.assertEqual(owners, [(0, 1234)])
            self.assertEqual(os.stat(slice_).st_mode & 0o777, 0o750)
            self.assertEqual(os.stat(manager).st_mode & 0o777, 0o700)
            # a slice systemd has not made, or one without a manager: nothing to close, nothing refused
            N.close_account_cgroups(1001, 1234, root=tmp)
            os.makedirs(os.path.join(tmp, "user-1002.slice"))
            with mock.patch.object(N.os, "fchown", lambda *_a: None):
                N.close_account_cgroups(1002, 1234, root=tmp)
            self.assertEqual(
                os.stat(os.path.join(tmp, "user-1002.slice")).st_mode & 0o777, 0o750
            )

    def test_a_link_in_place_of_the_slice_or_a_failure_refuses(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "elsewhere"), mode=0o755)
            os.chmod(os.path.join(tmp, "elsewhere"), 0o755)
            os.symlink(
                os.path.join(tmp, "elsewhere"), os.path.join(tmp, "user-1000.slice")
            )
            # fchown and fchmod do nothing here, so only O_NOFOLLOW stands between the link and its target
            with (
                mock.patch.object(N.os, "fchown", lambda *_a: None),
                self.assertRaises(N.Refused) as refused,
            ):
                N.close_account_cgroups(1000, 1234, root=tmp)
            self.assertEqual(refused.exception.code, "cgroup")
            self.assertEqual(
                os.stat(os.path.join(tmp, "elsewhere")).st_mode & 0o777, 0o755
            )
            self.make(tmp, 1001)

            def fail(*_a: object) -> None:
                raise PermissionError(1, "Operation not permitted")

            with (
                mock.patch.object(N.os, "fchown", fail),
                self.assertRaises(N.Refused),
            ):
                N.close_account_cgroups(1001, 1234, root=tmp)

    def test_the_core_does_not_start_before_its_cgroups_are_closed(self) -> None:
        order: list[str] = []
        peer = mock.Mock(device=False, alone=True, pid=4242, start=1)
        with (
            mock.patch.object(N, "check_kit", lambda _r: None),
            mock.patch.object(N, "account_of", lambda _p: (1000, 1234, "u", "/home/u")),
            mock.patch.object(
                N, "own_state", lambda *_a: "/home/u/.local/state/frostline"
            ),
            mock.patch.object(
                N, "close_account_cgroups", lambda *_a: order.append("close")
            ),
            mock.patch.object(N, "ensure_ns", lambda *_a, **_k: order.append("ns")),
            mock.patch.object(N, "Spawn", mock.Mock(side_effect=RuntimeError("stop"))),
            self.assertRaises(RuntimeError),
        ):
            N.op_spawn(mock.Mock(), peer, {"kind": "core"}, [])
        self.assertEqual(order, ["close", "ns"])
        order.clear()
        with (
            mock.patch.object(N, "check_kit", lambda _r: None),
            mock.patch.object(N, "account_of", lambda _p: (1000, 1234, "u", "/home/u")),
            mock.patch.object(
                N, "own_state", lambda *_a: "/home/u/.local/state/frostline"
            ),
            mock.patch.object(
                N,
                "close_account_cgroups",
                mock.Mock(side_effect=N.Refused("no", "cgroup")),
            ),
            mock.patch.object(N, "ensure_ns", lambda *_a, **_k: order.append("ns")),
            self.assertRaises(N.Refused),
        ):
            N.op_spawn(mock.Mock(), peer, {"kind": "core"}, [])
        self.assertEqual(order, [])


class HolderExec(unittest.TestCase):
    """SEC-3441 FU-2: root execs the holder from the descriptor open_holder checked, with no environment and the argv holder_of and
    holder_name recognise; and a holder that fails its check is a refusal, never another program."""

    class Exec(BaseException):
        pass

    class Exit(BaseException):
        pass

    def child_exec(self) -> list[tuple[object, list[str], dict[str, str]]]:
        """start_holder's child branch with every system call stubbed: what it passed to execve"""
        calls: list[tuple[object, list[str], dict[str, str]]] = []

        def execve(path: object, argv: list[str], env: dict[str, str]) -> NoReturn:
            calls.append((path, list(argv), dict(env)))
            raise self.Exec

        def exit_(code: int) -> NoReturn:
            raise self.Exit

        with contextlib.ExitStack() as stack:
            for name, value in (
                ("fork", lambda: 0),
                ("open", lambda *a, **k: 98),
                ("setns", lambda *a: None),
                ("chdir", lambda *a: None),
                ("dup2", lambda *a: None),
                ("execve", execve),
                ("_exit", exit_),
            ):
                stack.enter_context(mock.patch.object(N.os, name, value))
            stack.enter_context(mock.patch.object(N, "open_holder", return_value=97))
            stack.enter_context(mock.patch.object(N, "drop_all_caps"))
            stack.enter_context(mock.patch.object(N, "close_other_fds"))
            stack.enter_context(mock.patch.object(N, "_libc"))
            stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            with self.assertRaises(self.Exit):
                N.start_holder(12345)
        return calls

    def test_the_holder_is_execed_from_its_checked_descriptor_with_no_environment(
        self,
    ) -> None:
        self.assertEqual(
            self.child_exec(), [(97, ["frostline-ns-holder", "ns-hold"], {})]
        )

    def test_the_holder_is_opened_by_the_root_owned_check(self) -> None:
        """SEC-3441 delta FU-A: verified_fd's root_owned=True checks the owner and mode of the very inode exec'd and of its pin"""
        with (
            mock.patch.object(N, "check_root_path", return_value=N.HOLDER_BIN) as path,
            mock.patch.object(N.RES, "verified_fd", return_value=97) as verified,
        ):
            self.assertEqual(N.open_holder(), 97)
        path.assert_called_once_with(N.HOLDER_BIN)
        verified.assert_called_once_with(N.HOLDER_BIN, root_owned=True)

    def test_a_holder_that_fails_its_check_is_refused(self) -> None:
        for where, error in (
            (
                "check_root_path",
                N.Refused(
                    "/opt/k/stack/tools is not owned by root or is writable by others"
                ),
            ),
            (
                "verified_fd",
                OSError("frostline-resident digest does not match its pin"),
            ),
        ):
            target = N if where == "check_root_path" else N.RES
            with (
                mock.patch.object(N, "check_root_path", return_value=N.HOLDER_BIN),
                mock.patch.object(target, where, side_effect=error),
                mock.patch.object(N.os, "fork") as fork,
            ):
                with self.assertRaises(N.Refused) as refused:
                    N.start_holder(12345)
            self.assertIn("the namespace holder", str(refused.exception))
            self.assertIn(str(error), str(refused.exception))
            fork.assert_not_called()


if __name__ == "__main__":
    unittest.main()
