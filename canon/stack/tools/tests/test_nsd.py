"""tenancy P2 round 2: frostline_nsd.py, the root namespace service, and its wire format. Everything that does not need root is a unit
test (trust rules, the wire format, who may ask for what, what a spawn request may carry); the namespace itself is made for real on a lab
(labs prove it: a root test cannot run on the check pool).
Run: python3 -m unittest canon/stack/tools/tests/test_nsd.py"""

import contextlib
import os
import socket
import sys
import tempfile
import threading
import unittest
from collections.abc import Generator
from pathlib import Path
from typing import Any
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(TOOLS))
import frostline_nsd as N  # noqa: E402
import frostline_nsproto as proto  # noqa: E402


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


class StaleViews(unittest.TestCase):
    """lab 5, 12-01: the installer's prewarm leaves a stable simulator root mounted from the view the account built; `publish` then
    moves that view into the root-owned store folder, and the mount (not idmapped) shows root's 0700 files: every later launch died
    on EACCES ("CoreEmoji framework bundle could not be found", `up` exit 8, `look` timeout)."""

    OWN = "/var/lib/frostline-store.a/1000"
    KEY = OWN + "/protected/views/" + "a" * 64

    def line(self, mid: int, root: str, point: str, options: str) -> str:
        return f"{mid} 590 8:1 {root} {point} {options} master:295 - ext4 /dev/root rw"

    def text(self) -> str:
        return "\n".join(
            [
                # the stable root a launch made before publish: same folder, no idmap; and its peer at the state's real path
                self.line(
                    550,
                    self.KEY + "/runtime-resources",
                    "/var/lib/frostline/sr-5386547c/p/runtime-resources",
                    "ro,nosuid,nodev,relatime",
                ),
                self.line(
                    551,
                    self.KEY + "/runtime-resources",
                    "/home/u/.local/state/frostline/sr-5386547c/p/runtime-resources",
                    "ro,nosuid,nodev,relatime",
                ),
                # a device's own view, made from the account's idmapped view: fine
                self.line(
                    556,
                    self.KEY + "/runtime-resources",
                    "/var/lib/frostline/dn-22cde608/p/runtime-resources",
                    "ro,nosuid,nodev,relatime,idmapped",
                ),
                # the idmapped store folders themselves, and another account's keys
                self.line(
                    627,
                    self.KEY,
                    "/var/lib/frostline/protected/views/" + "a" * 64,
                    "ro,relatime,idmapped",
                ),
                self.line(
                    628,
                    "/var/lib/frostline-store.a/1001/protected/views/" + "b" * 64,
                    "/var/lib/frostline/sr-11111111/p/runtime-resources",
                    "ro",
                ),
                self.line(
                    629, "/home/u/.local/state/frostline", "/var/lib/frostline", "rw"
                ),
                "garbage",
            ]
        )

    def test_only_the_mounts_of_the_accounts_published_keys_without_the_idmap_are_stale(
        self,
    ) -> None:
        got = N.stale_published_mounts(self.text(), self.OWN, "/var/lib/frostline")
        self.assertEqual(got, [("sr-5386547c/p/runtime-resources", 550)])

    def test_a_mount_outside_the_state_folder_is_left_alone(self) -> None:
        text = self.line(7, self.KEY + "/runtime-resources", "/mnt/x", "ro")
        self.assertEqual(
            N.stale_published_mounts(text, self.OWN, "/var/lib/frostline"), []
        )

    def test_the_deepest_mount_goes_first_and_a_stack_lists_each_layer(self) -> None:
        text = "\n".join(
            [
                self.line(1, self.KEY, "/var/lib/frostline/a", "ro"),
                self.line(2, self.KEY + "/x", "/var/lib/frostline/a/b/c", "ro"),
                self.line(3, self.KEY, "/var/lib/frostline/a", "ro"),
            ]
        )
        got = N.stale_published_mounts(text, self.OWN, "/var/lib/frostline")
        self.assertEqual([rel for rel, _ in got], ["a/b/c", "a", "a"])
        self.assertEqual({mid for _, mid in got}, {1, 2, 3})

    def test_a_descriptors_mount_id_is_read_from_its_fdinfo(self) -> None:
        with scratch_dir() as d:
            fd = os.open(d, os.O_PATH | os.O_DIRECTORY)
            try:
                mid = N.mount_id_of(fd)
                rows = open("/proc/self/mountinfo").read().splitlines()
                self.assertIn(str(mid), [r.split()[0] for r in rows])
            finally:
                os.close(fd)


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
            "ns.selftest",
            "mount",
            "spawn",
        ):
            self.assertTrue(self.allowed(op, peer()), op)

    def test_a_device_process_may_not_make_or_end_a_namespace(self) -> None:
        for op in ("ns.up", "ns.down", "ns.refresh", "ns.selftest"):
            self.assertFalse(self.allowed(op, peer(device=True)), op)
        self.assertTrue(
            self.allowed("mount", peer(device=True))
        )  # a launch's own mounts: the supervisor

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
        with self.assertRaises(N.Refused):  # a tree runs python3 or env, nothing else
            N.Spawn("tree", {"argv": ["/bin/sh"], "nfds": 0}, [0, 1, 2], p)
        spawn = N.Spawn("core", {"argv": ["serve"], "nfds": 0}, [0, 1, 2], p)
        self.assertTrue(
            spawn.argv[0].endswith("/libexec/frostline-core")
        )  # the program is the kit's, never the caller's
        self.assertEqual(
            N.Spawn("supervise", {"argv": ["a"], "nfds": 0}, [0, 1, 2], p).argv[-2:],
            ["host", "a"],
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

    def test_a_sudo_callers_identity_is_dropped(self) -> None:
        # `sudo -u rowan frostline setup` (the installer) made SUDO_UID=0 the "caller" of killrun.py inside the account's namespace
        env = N.clean_env(
            {
                "SUDO_UID": "0",
                "SUDO_USER": "root",
                "SUDO_GID": "0",
                "SUDO_COMMAND": "x",
                "HOME": "/h",
            },
            {},
        )
        self.assertEqual(env, {"HOME": "/h"})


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


class Server(unittest.TestCase):
    """handle(): one connection, in a thread here (the real service forks a worker)."""

    def talk(self, req: dict[str, Any]) -> dict[str, Any]:
        a, b = socket.socketpair()
        t = threading.Thread(target=N.handle, args=(b,), daemon=True)
        t.start()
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


if __name__ == "__main__":
    unittest.main()
