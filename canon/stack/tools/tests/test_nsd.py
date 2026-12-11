"""tenancy P2 round 2: frostline_nsd.py, the root namespace service, and its wire format. Everything that does not need root is a unit
test (trust rules, the wire format, who may ask for what, what a spawn request may carry); the namespace itself is made for real on a lab
(labs prove it: a root test cannot run on the check pool).
Run: python3 -m unittest canon/stack/tools/tests/test_nsd.py"""

import contextlib
import io
import json
import os
import socket
import sys
import tempfile
import threading
import time
import types
import unittest
from collections.abc import Callable, Generator
from pathlib import Path
from typing import Any
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(TOOLS))
import frostline_arbiter as ARB  # noqa: E402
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
        ):
            self.assertTrue(self.allowed(op, peer()), op)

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


if __name__ == "__main__":
    unittest.main()
