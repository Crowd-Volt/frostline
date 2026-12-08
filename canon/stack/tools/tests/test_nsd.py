"""tenancy P2 round 2: frostline_nsd.py, the root namespace service, and its wire format. Everything that does not need root is a unit
test (trust rules, the wire format, who may ask for what, what a spawn request may carry); the namespace itself is made for real on a lab
(labs prove it: a root test cannot run on the check pool).
Run: python3 -m unittest canon/stack/tools/tests/test_nsd.py"""

import contextlib
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from collections.abc import Callable, Generator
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


class TreeProc(unittest.TestCase):
    """#2134: a tree gets a procfs of its own, hidepid=invisible (D314: mldr needs no /proc entry of darlingserver), before
    anything is hidden in it"""

    def test_the_tree_mounts_its_own_proc_first(self) -> None:
        order: list[str] = []
        uid, home = 1000, "/home/someone"
        required = [
            f"/run/user/{uid}",
            N.STATE_TARGET + "/view",
            N.STATE_TARGET + "/control-socket",
            N.proto.RUN_DIR,
        ]
        ng = mock.Mock()
        ng.landlock_abi.return_value = N.LANDLOCK_SCOPES_ABI
        ng.MANDATORY_STATE_HIDES = ()
        ng.hide.side_effect = lambda *a: order.append("hide") or list(required)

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
            mock.patch.object(N, "hide_group_access", return_value=[]),
            mock.patch.object(N, "mount_private_ptys"),
            mock.patch.object(N, "set_ro_recursive"),
            mock.patch.object(N, "mountinfo_rows", return_value=[(home, "", "", "")]),
            mock.patch.object(N.os, "unshare"),
            mock.patch.object(N.os.path, "isdir", return_value=False),
        ):
            N.prepare_tree(uid, home)
        self.assertEqual(order[:2], ["mount proc /proc hidepid=invisible", "hide"])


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
        """what the core's device-thread check reads of a thread hidepid hides from it: process id, state, process start, mounts"""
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
        got = N.facts_of(me, {"pid": tid[0], "ino": ino, "view": True})
        with open("/proc/self/stat") as f:
            start = f.read().rsplit(") ", 1)[1].split()[19]
        with open(f"/proc/{tid[0]}/mountinfo") as f:
            mounts = f.read()
        self.assertEqual(
            (got["tgid"], got["state"], got["start"], got["mountinfo"]),
            (os.getpid(), got["state"][:1], start, mounts),
        )
        self.assertIn(got["state"], ("R", "S"))
        self.assertNotIn("mountinfo", N.facts_of(me, {"pid": tid[0], "ino": ino}))
        with (
            mock.patch.object(N, "FACTS_VIEW_MAX", 10),
            self.assertRaises(N.Refused) as e,
        ):
            N.facts_of(me, {"pid": tid[0], "ino": ino, "view": True})
        self.assertEqual(e.exception.code, "too-large")
        with self.assertRaises(N.Refused) as e:
            N.facts_of(me, {"pid": tid[0], "ino": ino, "view": 1})
        self.assertEqual(e.exception.code, "protocol")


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


class AdminSettings(unittest.TestCase):
    def test_the_warm_pool_policy_reaches_the_account_namespace(self) -> None:
        # the runtime reads root's pool policy inside the namespace, whose /etc/frostline holds only what nsd copies
        import frostline_warm_pool as W

        self.assertEqual(W.WARM_POOL_FILE.parent, Path(N.ETC))
        self.assertIn(W.WARM_POOL_FILE.name, N.ADMIN_FILES)


if __name__ == "__main__":
    unittest.main()
