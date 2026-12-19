"""The namespace's store mounts are read-only, nosuid and nodev, and never noexec (the runtimes and views are run from there); and the
service's walks into an account's folders end in a bounded time, whatever answers there: a walk held in a FUSE request outlives its
kill, so an account holds at most one, and the account's own connection that holds it is aborted.

The build's own steps (unshare, mount, the account's rights) are stand-ins; the mount flags are read from the syscall arguments, and
on a real kernel where unprivileged namespaces are allowed. The walks run real children, against a real FUSE file system that
never answers where the kernel allows one."""

import contextlib
import ctypes
import fcntl
import os
import select
import socket
import struct
import sys
import tempfile
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_nsd as N  # noqa: E402


class TheFirstBuildsMounts(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        t = Path(tmp.name)
        self.store, self.target, self.etc, self.state = (
            t / "store",
            t / "target",
            t / "etc",
            t / "state",
        )
        for d in ("cache/runtimes", "derived"):
            (self.store / d).mkdir(parents=True)
        (self.store / "machine.json").write_text("{}")
        for d in (self.target, self.etc, self.state):
            d.mkdir()
        self.state.chmod(0o700)
        self.attached: list[str] = []
        self.ready: list[dict[str, Any]] = []

    def build(self) -> None:
        def attach(src: str, tfd: int, beneath: bool = False) -> None:
            self.attached.append(os.path.relpath(src, self.store))

        with contextlib.ExitStack() as p:
            for name, value in (
                ("check_root_path", lambda path, *a, **k: path),
                ("store_root", lambda: str(self.store)),
                ("mountinfo_rows", lambda *a: []),
                ("store_view", lambda root, uid, rows=None, own=False: str(self.store)),
                ("admin_files", lambda: {}),
                ("prepare_as_account", lambda *a: str(self.state)),
                ("mount", lambda *a, **k: None),
                ("ns_record", lambda *a: {}),
                ("make_etc", lambda files: None),
                ("become", lambda *a, **k: None),
                ("set_ro_recursive", lambda path: None),
                ("attach_clone", attach),
                (
                    "pin_below",
                    lambda *a, **k: os.open(os.devnull, os.O_RDONLY | os.O_CLOEXEC),
                ),
            ):
                p.enter_context(mock.patch.object(N, name, side_effect=value))
            p.enter_context(mock.patch.object(N, "STATE_TARGET", str(self.target)))
            p.enter_context(mock.patch.object(N, "ETC", str(self.etc)))
            p.enter_context(mock.patch.object(N.os, "unshare"))
            N.build_namespace(
                os.getuid(), os.getgid(), "user", "", "/w", self.ready.append
            )

    def test_every_store_part_is_attached(self) -> None:
        self.build()
        self.assertEqual(
            sorted(self.attached), ["cache/runtimes", "derived", "machine.json"]
        )
        self.assertEqual(len(self.ready), 1)


class Libc:
    """attach_clone's three syscalls, recorded: the flags mount_setattr is given are the ones the mount gets."""

    def __init__(self) -> None:
        self.attr: list[int] = []
        self.moves: list[int] = []

    def syscall(self, nr: ctypes.c_long, *args: object) -> int:
        if nr.value == N.SYS_OPEN_TREE:
            return os.open(os.devnull, os.O_RDONLY | os.O_CLOEXEC)
        if nr.value == N.SYS_MOUNT_SETATTR:
            ref: Any = args[3]  # byref(the c_uint64 * 4)
            attr = ref._obj
            self.attr.append(attr[0])
            return 0
        if nr.value == N.SYS_MOVE_MOUNT:
            flags: Any = args[4]
            self.moves.append(flags.value)
            return 0
        raise AssertionError(f"unexpected syscall {nr.value}")


class TheCloneFlags(unittest.TestCase):
    def test_a_store_mount_is_read_only_nosuid_nodev_and_never_noexec(self) -> None:
        libc = Libc()
        with mock.patch.object(N, "_libc", libc):
            N.attach_clone("/nowhere", 0)
        self.assertEqual(
            libc.attr, [N.MOUNT_ATTR_RDONLY | N.MOUNT_ATTR_NOSUID | N.MOUNT_ATTR_NODEV]
        )
        self.assertEqual(len(libc.moves), 1)


class TheCloneFlagsOnARealKernel(unittest.TestCase):
    """attach_clone of a file and of a folder in a user and mount namespace of the test's own; mountinfo says what each got."""

    def test_mountinfo_shows_the_flags(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            r, w = os.pipe()
            pid = os.fork()
            if pid == 0:
                os.close(r)
                out = "error"
                try:
                    out = self.child(t)
                except BaseException as e:  # noqa: BLE001
                    out = f"error {type(e).__name__}: {e}"
                finally:
                    os.write(w, out.encode()[:4000])
                    os._exit(0)
            os.close(w)
            with os.fdopen(r, "rb") as f:
                got = f.read().decode()
            os.waitpid(pid, 0)
        if got.startswith("skip"):
            self.skipTest(got)
        self.assertEqual(
            got,
            "file ro,nosuid,nodev exec; folder ro,nosuid,nodev exec",
        )

    @staticmethod
    def child(t: Path) -> str:
        uid, gid = os.getuid(), os.getgid()
        try:
            os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNS)
        except OSError as e:
            return f"skip {e.strerror}"
        Path("/proc/self/setgroups").write_text("deny")
        Path("/proc/self/uid_map").write_text(f"0 {uid} 1")
        Path("/proc/self/gid_map").write_text(f"0 {gid} 1")
        N.mount(None, "/", None, 0x40000 | 0x4000, None)  # MS_PRIVATE | MS_REC
        (t / "store" / "derived").mkdir(parents=True)
        (t / "store" / "machine.json").write_text("{}")
        (t / "state" / "derived").mkdir(parents=True)
        (t / "state" / "machine.json").write_text("")
        for rel, is_file in (("machine.json", True), ("derived", False)):
            tfd = N.pin_below(str(t / "state"), rel, want_dir=not is_file)
            try:
                N.attach_clone(str(t / "store" / rel), tfd)
            finally:
                os.close(tfd)
        options = {
            row[0]: set(row[2])
            for row in N.mountinfo_rows()
            if row[0].startswith(str(t / "state"))
        }

        def say(path: Path) -> str:
            o = options.get(str(path), set())
            return (
                ",".join(x for x in ("ro", "nosuid", "nodev") if x in o)
                + (" suid" if "nosuid" not in o else "")
                + (" dev" if "nodev" not in o else "")
                + (" noexec" if "noexec" in o else " exec")
            )

        return f"file {say(t / 'state' / 'machine.json')}; folder {say(t / 'state' / 'derived')}"


UID = os.getuid()


def still_open(*fds: int) -> list[int]:
    out = []
    for fd in fds:
        try:
            os.fstat(fd)
        except OSError:
            continue
        out.append(fd)
    return out


def walk_held(uid: int) -> bool:
    """The account's walk lock is held: a walk, or something it forked, still lives."""
    try:
        fd = os.open(N.walk_file(uid), os.O_RDONLY)
    except FileNotFoundError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


RACE_N = 12  # race()'s callers
RACE_WALK_S = 2  # the bound each of their walks has
# WALK_WAIT_S in Walks: the last of race()'s walks waits for every walk ahead of it, not for one. 5 s was 0.42 s a walk, and on a
# loaded check runner 12 walks of 0.05 s took longer (FLAKES 12-19: "busy" for the last callers)
QUEUE_WAIT_S = RACE_N * RACE_WALK_S + 5


def race(call: Callable[[], object], n: int = RACE_N) -> list[str]:
    """n processes make `call` at the same moment; -> what each got: "held" (its walk ran, and was ended at the bound), a refusal's
    code, "ok", or an error's name."""
    gate_r, gate_w = os.pipe()
    out_r, out_w = os.pipe()
    callers = []
    for _ in range(n):
        pid = os.fork()
        if pid == 0:
            got = "?"
            try:
                os.close(gate_w)
                os.close(out_r)
                os.read(gate_r, 1)  # until the gate opens: all at once
                call()
                got = "ok"
            except N.Held:
                got = "held"
            except N.Refused as e:
                got = e.code
            except BaseException as e:  # noqa: BLE001
                got = type(e).__name__
            finally:
                os.write(out_w, (got + "\n").encode())
                os._exit(0)
        callers.append(pid)
    os.close(gate_r)
    os.close(out_w)
    time.sleep(0.3)  # every caller waits at the gate
    os.close(gate_w)
    with os.fdopen(out_r) as f:
        got = f.read().split()
    for pid in callers:
        end_child(pid)
    return sorted(got)


def end_child(pid: int) -> None:
    """A child this test forked: killed by its pid, reaped (bounded: one held in FUSE ends with its connection)."""
    with contextlib.suppress(ProcessLookupError):
        os.kill(pid, 9)
    try:
        watch = os.pidfd_open(pid)
    except ProcessLookupError:
        return
    try:
        if select.select([watch], [], [], 10)[0]:
            os.waitpid(pid, 0)
    finally:
        os.close(watch)


class Walks(unittest.TestCase):
    """The service's side of each walk into an account's folders, with real children."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.t = Path(tmp.name)
        os.makedirs(self.t / "run" / str(UID))
        for target, name, value in (
            (N.proto, "RUN_DIR", str(self.t / "run")),
            (N, "ACCOUNT_FS_S", 0.3),
            (N, "BUILD_S", 0.6),
            (N, "LOCK_WAIT_S", 0.3),
            (N, "WALK_WAIT_S", QUEUE_WAIT_S),
            (N, "STATE_TARGET", str(self.t / "ns")),
        ):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.store, self.state = self.t / "store", self.t / "state"
        self.store.mkdir()
        self.state.mkdir(mode=0o700)
        (self.t / "ns").mkdir()
        (self.store / "machine.json").write_text("{}")
        (self.t / "ns" / "machine.json").write_text(
            "{}"
        )  # not the store's file: "replaced"

    def sentinels(self) -> tuple[int, int]:
        """Two descriptors of the service's a walk must not hold: one below anything the call opens, and the account's lock above it."""
        low = os.open(os.devnull, os.O_RDONLY)
        lock = os.open(self.t / "lock", os.O_RDWR | os.O_CREAT, 0o600)
        fcntl.flock(lock, fcntl.LOCK_EX)
        high = os.dup2(lock, 900)
        os.close(lock)
        self.addCleanup(os.close, low)
        self.addCleanup(os.close, high)
        return low, high

    def walk(self, then: Callable[[], object]) -> int:
        pid = N.walk_fork(UID)
        if pid == 0:
            try:
                then()
            finally:
                os._exit(3)
        self.addCleanup(end_child, pid)
        return pid

    def refresh(self) -> int:
        rec = {
            "kit": N.KIT,
            "parts": ["machine.json"],
            "real_state": str(self.state),
        }
        with contextlib.ExitStack() as p:
            for name, kw in (
                ("read_record", {"return_value": rec}),
                ("store_root", {"return_value": str(self.store)}),
                ("holder_of", {"return_value": os.getpid()}),
                ("mountinfo_rows", {"return_value": []}),
                ("store_view", {"return_value": str(self.store)}),
                (
                    "store_parts",
                    {
                        "return_value": [
                            ("machine.json", str(self.store / "machine.json"))
                        ]
                    },
                ),
                ("become", {}),
                (
                    "pin_below",
                    {"side_effect": lambda *a, **k: os.open(os.devnull, os.O_RDONLY)},
                ),
                ("attach_clone", {}),
                ("detach_pinned", {"side_effect": os.close}),
                ("mount_root", {"return_value": True}),
                ("write_record", {}),
            ):
                stub: dict[str, Any] = dict(kw)
                p.enter_context(mock.patch.object(N, name, **stub))
            return N.refresh_ns(UID, os.getgid(), "user")

    def assertQuick(self, t0: float) -> None:
        self.assertLess(time.monotonic() - t0, 5)

    def test_a_walk_that_ends_gives_its_status(self) -> None:
        pid = self.walk(lambda: None)
        self.assertEqual(N.wait_bounded(pid, 5, "x", UID), 3 << 8)

    def test_a_walk_that_never_answers_is_killed_and_refused(self) -> None:
        pid = self.walk(lambda: time.sleep(60))
        t0 = time.monotonic()
        with self.assertRaises(N.Refused) as e:
            N.wait_bounded(pid, 0.2, "reading x", UID)
        self.assertQuick(t0)
        self.assertIn("reading x did not finish in 0.2 s", str(e.exception))
        self.assertEqual(e.exception.code, "busy")
        with self.assertRaises(ChildProcessError):  # killed and reaped
            os.waitpid(pid, 0)
        self.assertFalse(walk_held(UID))

    def test_a_walk_that_outlives_its_kill_refuses_the_next_at_once(self) -> None:
        pid = self.walk(lambda: time.sleep(60))
        with (  # as a FUSE request no kill ends
            mock.patch.object(N.os, "kill"),
            mock.patch.object(N.os, "killpg"),
            self.assertRaises(N.Refused),
        ):
            N.wait_bounded(pid, 0.1, "reading x", UID)
        self.assertTrue(walk_held(UID))
        self.assertEqual(N.held_walk(UID), pid)
        with mock.patch.object(N.os, "fork") as fork:
            t0 = time.monotonic()
            with self.assertRaises(N.Refused) as e:
                N.walk_fork(UID)
            self.assertLess(time.monotonic() - t0, 0.5)
        fork.assert_not_called()
        self.assertEqual(e.exception.code, "busy")
        self.assertIn(f"(pid {pid}) is still held past its kill", str(e.exception))
        end_child(pid)
        self.assertFalse(walk_held(UID))  # gone: the account's walks go on
        self.assertIsNone(N.held_walk(UID))
        self.walk(lambda: None)
        self.assertFalse(
            os.path.exists(N.held_file(UID))
        )  # the next walk clears the record

    def test_a_walk_asked_for_while_another_runs_waits_for_it(self) -> None:
        """lab 2 and lab 3 12-15: a launch's mount request and a spawn's refresh walk at the same moment; the second was refused
        ("an earlier walk ... is still held") and the launch failed. It waits for the first, which ends within its bound."""
        first = self.walk(lambda: time.sleep(0.4))
        t0 = time.monotonic()
        pid = self.walk(lambda: None)
        waited = time.monotonic() - t0
        self.assertGreater(waited, 0.2)
        self.assertLess(waited, 3)
        self.assertEqual(N.wait_bounded(first, 5, "x", UID), 3 << 8)
        self.assertEqual(N.wait_bounded(pid, 5, "x", UID), 3 << 8)

    def test_a_wait_past_its_bound_is_refused(self) -> None:
        self.walk(
            lambda: time.sleep(60)
        )  # never ended by its own request: here no bound kills it
        with (
            mock.patch.object(N, "WALK_WAIT_S", 0.3),
            mock.patch.object(N.os, "fork") as fork,
        ):
            t0 = time.monotonic()
            with self.assertRaises(N.Refused) as e:
                N.walk_fork(UID)
        self.assertGreater(time.monotonic() - t0, 0.25)
        fork.assert_not_called()
        self.assertEqual(e.exception.code, "busy")
        self.assertIn("did not end in 0.3 s", str(e.exception))

    def test_a_held_record_of_an_ended_walk_is_ignored(self) -> None:
        pid = self.walk(lambda: None)
        start = N.start_time(pid)
        end_child(pid)
        Path(N.held_file(UID)).write_text(
            f"{pid} {start}\n"
        )  # recorded, then it ended (and was reaped)
        self.assertIsNone(N.held_walk(UID))
        Path(N.held_file(UID)).write_text(
            f"{os.getpid()} 1\n"
        )  # a live pid, another start time: reused
        self.assertIsNone(N.held_walk(UID))
        self.walk(lambda: None)

    def test_a_held_record_of_a_walk_that_ended_unreaped_is_ignored(self) -> None:
        """A zombie keeps its pid and start time until it is reaped, but holds nothing: its record is not a held walk."""
        pid = os.fork()
        if pid == 0:
            os._exit(0)
        self.addCleanup(end_child, pid)
        for _ in range(500):
            if (got := N._stat_state(pid)) is not None and got[0] == "Z":
                break
            time.sleep(0.01)
        state = N._stat_state(pid)
        assert state is not None
        self.assertEqual(state[0], "Z")
        Path(N.held_file(UID)).write_text(f"{pid} {state[1]}\n")
        self.assertIsNone(N.held_walk(UID))

    def walks_log(self) -> Path:
        return self.t / "walks.log"

    def track(self, work: float) -> None:
        """In a walk: note its start and end in walks.log (appends of one line are whole)."""
        with open(self.walks_log(), "a") as f:
            f.write(f"+{os.getpid()}\n")
            f.flush()
            time.sleep(work)
            f.write(f"-{os.getpid()}\n")

    def most_at_once(self) -> tuple[int, int]:
        """(the most walks that ran at one time, how many ran) by walks.log."""
        now = most = ran = 0
        for line in self.walks_log().read_text().split():
            now += 1 if line[0] == "+" else -1
            ran += line[0] == "+"
            most = max(most, now)
        return most, ran

    def test_walks_asked_for_at_once_run_one_at_a_time(self) -> None:
        def ask() -> None:
            pid = N.walk_fork(UID)
            if pid == 0:
                N.drop_inherited()  # as every walk does: the walk lock stays
                self.track(0.05)
                os._exit(0)
            N.wait_bounded(pid, RACE_WALK_S, "x", UID)

        self.assertEqual(race(ask), ["ok"] * RACE_N)
        self.assertEqual(self.most_at_once(), (1, RACE_N))
        self.assertFalse(walk_held(UID))

    def test_a_race_waits_as_long_as_its_walks_may_take(self) -> None:
        """Every walk of race() ends within RACE_WALK_S, one after another: the last caller's wait is bounded by all of them. A
        shorter WALK_WAIT_S refuses a caller whose walks ahead ran in their bounds, and the race tests fail on a loaded box."""
        self.assertGreaterEqual(N.WALK_WAIT_S, RACE_N * RACE_WALK_S)

    def test_mount_requests_asked_for_at_once_run_one_at_a_time(self) -> None:
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)

        def joined(uid: int) -> None:
            self.track(0.05)
            raise N.Refused("stand-in: the mount step")

        with (
            mock.patch.object(
                N, "account_of", return_value=(UID, os.getgid(), "user", "/h")
            ),
            mock.patch.object(N, "ns_alive", return_value=True),
            mock.patch.object(N, "holder_of", return_value=None),
            mock.patch.object(N, "make_account_dir", side_effect=N.account_dir),
            mock.patch.object(N, "join_ns", side_effect=joined),
            mock.patch.object(N, "ACCOUNT_FS_S", RACE_WALK_S),
        ):
            got = race(lambda: N.op_mount(a, mock.Mock(), {"argv": ["show"]}, []))
        self.assertEqual(got, ["ok"] * RACE_N)
        self.assertEqual(self.most_at_once(), (1, RACE_N))

    def test_a_held_walk_refuses_waiters_at_once(self) -> None:
        """Requests already waiting when the walk ahead of them is found held past its kill are refused then, not at WALK_WAIT_S."""
        pid = self.walk(lambda: time.sleep(60))
        r, w = os.pipe()
        waiter = os.fork()
        if waiter == 0:
            os.close(r)
            got = b"?"
            try:
                N.walk_fork(UID)
                got = b"forked"
            except N.Refused as e:
                got = e.code.encode()
            finally:
                os.write(w, got)
                os._exit(0)
        os.close(w)
        self.addCleanup(end_child, waiter)
        time.sleep(0.2)  # it waits
        t0 = time.monotonic()
        with (
            mock.patch.object(N.os, "kill"),
            mock.patch.object(N.os, "killpg"),
            self.assertRaises(N.Refused),
        ):
            N.wait_bounded(pid, 0.1, "reading x", UID)
        with os.fdopen(r, "rb") as f:
            self.assertEqual(f.read(), b"busy")
        self.assertLess(time.monotonic() - t0, 3)

    def test_a_failure_after_the_fork_ends_the_walk(self) -> None:
        pid = self.walk(lambda: time.sleep(60))
        with (
            self.assertRaises(RuntimeError),
            N.walk_parent(pid, UID, []),
        ):
            raise RuntimeError("the service's side failed")
        with self.assertRaises(ChildProcessError):  # ended and reaped
            os.waitpid(pid, 0)
        self.assertFalse(walk_held(UID))

    def test_a_wait_that_cannot_watch_its_walk_ends_it(self) -> None:
        pid = self.walk(lambda: time.sleep(60))
        with (
            mock.patch.object(
                N.os, "pidfd_open", side_effect=OSError(24, "Too many open files")
            ),
            self.assertRaises(OSError),
        ):
            N.wait_bounded(pid, 5, "x", UID)
        _, status = os.waitpid(pid, 0)  # killed, never left to run on
        self.assertTrue(os.WIFSIGNALED(status))

    def views_ended_with(self) -> tuple[list[N.Views], Any]:
        ended: list[N.Views] = []
        real = N.end_walk

        def end(pid: int, uid: int, views: N.Views | None = None) -> None:
            ended.append(list(views or []))
            real(pid, uid, views)

        return ended, mock.patch.object(N, "end_walk", side_effect=end)

    def test_a_held_mount_request_names_the_paths_it_walks(self) -> None:
        ended, patch = self.views_ended_with()
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        target = str(self.t / "ns")
        with (
            patch,
            mock.patch.object(
                N, "account_of", return_value=(UID, os.getgid(), "user", "/h")
            ),
            mock.patch.object(N, "ns_alive", return_value=True),
            mock.patch.object(N, "holder_of", return_value=4242),
            mock.patch.object(N, "make_account_dir", side_effect=N.account_dir),
            mock.patch.object(N, "join_ns", side_effect=lambda uid: time.sleep(60)),
            self.assertRaises(N.Held),
        ):
            N.op_mount(a, mock.Mock(), {"argv": ["umount", f"{target}/dn-1/p"]}, [])
        self.assertEqual(
            ended[-1],
            [("/proc/4242/mountinfo", target, [target, f"{target}/dn-1/p"])],
        )

    def test_a_held_first_build_names_the_real_state_folder(self) -> None:
        ended, patch = self.views_ended_with()
        real = self.t / "real-state"

        def build(*a: object) -> None:
            told = a[6]
            assert callable(told)
            told(str(real))
            time.sleep(60)

        with (
            patch,
            mock.patch.object(N, "build_namespace", side_effect=build),
            self.assertRaises(N.Held),
        ):
            N._build_and_bind(UID, os.getgid(), "user", str(self.state), "/w")
        self.assertIn(str(real), [folder for _, folder, _ in ended[-1]])

    def test_the_stat_walk_holds_nothing_of_the_service(self) -> None:
        low, high = self.sentinels()
        a = str(self.store / "machine.json")
        with mock.patch.object(
            N, "same_file", side_effect=lambda *_: not still_open(low, high)
        ):
            self.assertTrue(N.same_file_bounded(a, a, UID))

    def test_the_stat_walk_is_bounded(self) -> None:
        a = str(self.store / "machine.json")
        with mock.patch.object(N, "same_file", side_effect=lambda *_: time.sleep(60)):
            t0 = time.monotonic()
            with self.assertRaises(N.Refused):
                N.same_file_bounded(a, a, UID)
            self.assertQuick(t0)

    def test_a_prepare_answers_through_the_one_pipe_it_keeps(self) -> None:
        low, high = self.sentinels()

        def become(*_a: object, **_k: object) -> None:
            if still_open(low, high):
                raise RuntimeError(f"inherited {still_open(low, high)}")

        with (
            mock.patch.object(N, "become", side_effect=become),
            mock.patch.object(N, "account_state", return_value=str(self.state)),
        ):
            got = N.prepare_as_account(UID, os.getgid(), "user", str(self.state), [])
        self.assertEqual(got, str(self.state))

    def test_a_stalled_prepare_is_refused(self) -> None:
        with mock.patch.object(N, "become", side_effect=lambda *a, **k: time.sleep(60)):
            t0 = time.monotonic()
            with self.assertRaises(N.Refused) as e:
                N.prepare_as_account(UID, os.getgid(), "user", str(self.state), [])
            self.assertQuick(t0)
        self.assertIn("did not finish", str(e.exception))

    def test_a_refresh_whose_stat_stalls_is_refused(self) -> None:
        with mock.patch.object(N, "same_file", side_effect=lambda *_: time.sleep(60)):
            t0 = time.monotonic()
            with self.assertRaises(N.Refused) as e:
                self.refresh()
            self.assertQuick(t0)
        self.assertIn("reading", str(e.exception))

    def test_a_refresh_whose_mount_step_stalls_is_refused(self) -> None:
        with mock.patch.object(N, "join_ns", side_effect=lambda uid: time.sleep(60)):
            t0 = time.monotonic()
            with self.assertRaises(N.Refused) as e:
                self.refresh()
            self.assertQuick(t0)
        self.assertIn("mounting the account's new views", str(e.exception))

    def test_the_mount_step_holds_nothing_of_the_service(self) -> None:
        low, high = self.sentinels()

        def join(uid: int) -> None:
            if still_open(low, high):
                raise RuntimeError("inherited")

        with mock.patch.object(N, "join_ns", side_effect=join):
            self.assertEqual(self.refresh(), 1)

    def test_a_first_build_that_stalls_is_refused_and_holds_nothing(self) -> None:
        low, high = self.sentinels()

        def build(*_a: object) -> None:
            if still_open(low, high):
                raise RuntimeError("the builder kept the service's descriptors")
            time.sleep(60)

        with mock.patch.object(N, "build_namespace", side_effect=build):
            t0 = time.monotonic()
            with self.assertRaises(N.Refused) as e:
                N._build_and_bind(UID, os.getgid(), "user", str(self.state), "/w")
            self.assertQuick(t0)
        self.assertIn("first build did not finish in 0.6 s", str(e.exception))
        self.assertFalse(walk_held(UID))

    def test_a_mount_request_that_stalls_is_refused(self) -> None:
        a, b = socket.socketpair()
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        with (
            mock.patch.object(
                N, "account_of", return_value=(UID, os.getgid(), "user", "/h")
            ),
            mock.patch.object(N, "ns_alive", return_value=True),
            mock.patch.object(N, "holder_of", return_value=None),
            mock.patch.object(N, "make_account_dir", side_effect=N.account_dir),
            mock.patch.object(N, "join_ns", side_effect=lambda uid: time.sleep(60)),
        ):
            t0 = time.monotonic()
            with self.assertRaises(N.Refused) as e:
                N.op_mount(a, mock.Mock(), {"argv": ["show"]}, [])
            self.assertQuick(t0)
        self.assertIn("the mount request did not finish", str(e.exception))


class TheAccountsLock(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.run_dir = Path(tmp.name)
        os.makedirs(self.run_dir / str(UID))
        p = mock.patch.object(N.proto, "RUN_DIR", str(self.run_dir))
        p.start()
        self.addCleanup(p.stop)
        p = mock.patch.object(N, "make_account_dir", side_effect=N.account_dir)
        p.start()
        self.addCleanup(p.stop)
        self.held = os.open(
            self.run_dir / str(UID) / "lock", os.O_RDWR | os.O_CREAT, 0o600
        )
        self.addCleanup(os.close, self.held)
        fcntl.flock(self.held, fcntl.LOCK_EX)  # a holder that never lets go

    def test_a_waiter_is_refused_after_the_bound(self) -> None:
        t0 = time.monotonic()
        with (
            mock.patch.object(N, "LOCK_WAIT_S", 0.3),
            self.assertRaises(N.Refused) as e,
        ):
            with N.account_lock(UID):
                pass
        self.assertLess(time.monotonic() - t0, 5)
        self.assertEqual(e.exception.code, "busy")

    def test_root_waits_for_one_account_in_a_few_places_only(self) -> None:
        waiters = []
        for _ in range(N.ROOT_WAITERS):
            pid = os.fork()
            if pid == 0:
                try:
                    with N.account_lock(UID, for_root=True):
                        pass
                finally:
                    os._exit(0)
            waiters.append(pid)
            self.addCleanup(end_child, pid)
        places = [
            self.run_dir / str(UID) / f"root-wait.{i}" for i in range(N.ROOT_WAITERS)
        ]
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            taken = 0
            for place in places:
                try:
                    fd = os.open(place, os.O_RDONLY)
                except FileNotFoundError:
                    continue
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    taken += 1
                finally:
                    os.close(fd)
            if taken == N.ROOT_WAITERS:
                break
            time.sleep(0.05)
        t0 = time.monotonic()
        with self.assertRaises(N.Refused) as e:
            with N.account_lock(UID, for_root=True):
                pass
        self.assertLess(
            time.monotonic() - t0, 0.5
        )  # at once, not after the lock's bound
        self.assertEqual(e.exception.code, "busy")
        self.assertIn("requests for this account already", str(e.exception))


class TheFuseConnectionsAborted(unittest.TestCase):
    """Only the connection of a FUSE mount inside the account's folder, over a path the walk took, that the account owns."""

    def test_only_the_accounts_own_covering_connection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            ctl = Path(tmp)
            for dev in ("57", "58", "59", "60", str((1 << 20) | 3)):
                (ctl / dev).mkdir()
                (ctl / dev / "abort").write_text("")
            info = ctl / "mountinfo"
            info.write_text(
                "36 35 0:57 / /s/state rw - fuse.a a rw\n"  # over the folder: covers the walk
                "37 35 0:58 / /s rw - fuse.b b rw\n"  # above the folder: not the account's to lose
                "38 35 0:59 / /s/state/other rw - fuse c rw\n"  # in the folder, not on the walk
                "39 35 0:60 / /s/state/machine.json rw - ext4 d rw\n"  # not FUSE
                "40 35 1:3 / /s/state/machine.json rw - fuse e rw\n"  # on the walk, another major
            )
            views = [(str(info), "/s/state", ["/s/state/machine.json"])]
            with mock.patch.object(N, "FUSECTL", str(ctl)):
                self.assertEqual(
                    N.abort_account_fuse(UID + 1, views), 0
                )  # not its owner's
                self.assertEqual(N.abort_account_fuse(UID, views), 2)
            aborted = sorted(
                d.name
                for d in ctl.iterdir()
                if d.is_dir() and (d / "abort").read_text() == "1"
            )
            self.assertEqual(aborted, sorted(["57", str((1 << 20) | 3)]))


def never_answering_fuse(point: Path) -> int | str:
    """A FUSE file system on point whose daemon (a child: -> its pid) answers INIT and nothing after it. Run in a user namespace."""
    try:
        dev = os.open("/dev/fuse", os.O_RDWR)
    except OSError as e:
        return f"skip /dev/fuse: {e.strerror}"
    try:
        N.mount(
            "fl-test",
            str(point),
            "fuse",
            0,
            f"fd={dev},rootmode=40000,user_id=0,group_id=0",
        )
    except N.Refused as e:
        os.close(dev)
        return f"skip fuse mount: {e}"
    pid = os.fork()
    if pid == 0:
        try:
            while True:
                buf = os.read(dev, 1 << 20)
                _, op, unique = struct.unpack_from("<IIQ", buf)
                if op == 26:  # FUSE_INIT: 7.31, the rest held
                    out = struct.pack(
                        "<IIIIHHIIHHII", 7, 31, 0, 0, 0, 0, 1 << 17, 0, 0, 0, 0, 0
                    ) + bytes(24)
                    os.write(dev, struct.pack("<IiQ", 16 + len(out), 0, unique) + out)
        finally:
            os._exit(0)
    os.close(dev)
    return pid


class AHeldFuseWalkOnARealKernel(unittest.TestCase):
    """Refreshes against a FUSE file system over the account's state folder that never answers: the walks are refused, the service
    is left with at most one process held in it, and none once the account's own connection is aborted."""

    def test_refreshes_leave_at_most_one_held_walk(self) -> None:
        tmp = tempfile.TemporaryDirectory()  # the child's namespace and its mounts end with it; the folders are the test's
        self.addCleanup(tmp.cleanup)
        r, w = os.pipe()
        pid = os.fork()
        if pid == 0:
            os.close(r)
            out = "error"
            try:
                out = self.child(tmp.name)
            except BaseException as e:  # noqa: BLE001
                out = f"error {type(e).__name__}: {e}"
            finally:
                os.write(w, out.encode()[:4000])
                os._exit(0)
        os.close(w)
        with os.fdopen(r, "rb") as f:
            got = f.read().decode()
        end_child(pid)
        if got.startswith("skip"):
            self.skipTest(got)
        self.assertEqual(got, "kept: refused 4, held 1; aborted: refused 4, held 0")

    def child(self, tmp: str) -> str:
        uid, gid = os.getuid(), os.getgid()
        try:
            os.unshare(os.CLONE_NEWUSER | os.CLONE_NEWNS)
        except OSError as e:
            return f"skip {e.strerror}"
        Path("/proc/self/setgroups").write_text("deny")
        Path("/proc/self/uid_map").write_text(f"0 {uid} 1")
        Path("/proc/self/gid_map").write_text(f"0 {gid} 1")
        N.mount(None, "/", None, 0x40000 | 0x4000, None)  # MS_PRIVATE | MS_REC
        out = []
        for phase, ctl in (("kept", "/nonexistent"), ("aborted", N.FUSECTL)):
            t = Path(tmp) / phase
            state, store, run = t / "state", t / "store", t / "run"
            for d in (state, store, run / "0"):
                d.mkdir(parents=True)
            (store / "machine.json").write_text("{}")
            daemon = never_answering_fuse(state)
            if isinstance(daemon, str):
                return daemon
            rec = {"kit": N.KIT, "parts": ["machine.json"], "real_state": str(state)}
            refused = 0
            with contextlib.ExitStack() as p:
                for name, kw in (
                    ("read_record", {"return_value": rec}),
                    ("store_root", {"return_value": str(store)}),
                    ("holder_of", {"return_value": os.getpid()}),
                    ("mountinfo_rows", {"return_value": []}),
                    ("store_view", {"return_value": str(store)}),
                    (
                        "store_parts",
                        {
                            "return_value": [
                                ("machine.json", str(store / "machine.json"))
                            ]
                        },
                    ),
                    ("join_ns", {}),
                    ("become", {}),
                    ("write_record", {}),
                ):
                    stub: dict[str, Any] = dict(kw)
                    p.enter_context(mock.patch.object(N, name, **stub))
                for target, name, value in (
                    (N.proto, "RUN_DIR", str(run)),
                    (N, "ACCOUNT_FS_S", 0.3),
                    (N, "WALK_WAIT_S", 3),
                    (N, "STATE_TARGET", str(state)),
                    (N, "FUSECTL", ctl),
                ):
                    p.enter_context(mock.patch.object(target, name, value))
                late = []  # the refusals after the first walk: at once while it is held (a lost record would wait WALK_WAIT_S)
                for i in range(4):
                    t0 = time.monotonic()
                    try:
                        N.refresh_ns(0, 0, "user")
                    except N.Refused:
                        refused += 1
                    if i and phase == "kept" and time.monotonic() - t0 > 1:
                        late.append(round(time.monotonic() - t0, 1))
            held = [
                c
                for c in Path(f"/proc/{os.getpid()}/task/{os.getpid()}/children")
                .read_text()
                .split()
                if int(c) != daemon
            ]
            out.append(
                f"{phase}: refused {refused}, held {len(held)}"
                + (f", late {late}" if late else "")
            )
            end_child(
                daemon
            )  # its descriptor closes, the connection ends, and with it what was held
            for c in held:
                end_child(int(c))
        return "; ".join(out)
