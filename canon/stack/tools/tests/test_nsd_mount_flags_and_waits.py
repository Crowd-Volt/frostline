"""The namespace's store mounts are read-only, nosuid and nodev, and never noexec (the runtimes and views are run from there); and the
service's walks into an account's folders end in a bounded time, whatever answers there: a walk held in a FUSE request outlives its
kill, so an account holds at most one, and the account's own connection that holds it is aborted.

The build's own steps (unshare, mount, the account's rights) are stand-ins; the mount flags are read from the syscall arguments, and
on a real kernel where unprivileged namespaces are allowed. The walks run real children, against a real FUSE file system that
never answers where the kernel allows one."""

import ast
import contextlib
import ctypes
import fcntl
import io
import json
import os
import re
import select
import socket
import struct
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_launch  # noqa: E402
import frostline_mount  # noqa: E402
import frostline_nsd as N  # noqa: E402
import frostline_nsproto  # noqa: E402
from _own_namespace import enter_own_namespace  # noqa: E402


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
            self.skipTest(got.removeprefix("skip "))
        self.assertEqual(
            got,
            "file ro,nosuid,nodev exec; folder ro,nosuid,nodev exec",
        )

    @staticmethod
    def child(t: Path) -> str:
        if no := enter_own_namespace():
            return f"skip {no}"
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


def asking(mine: socket.socket | None = None) -> socket.socket | None:
    """this process as the asker of the request it serves (N.ASKER), on a new connection: -> the asker's end, which hangs up when
    closed. mine: the service's end of a connection made already (the asker's end is the caller's to close)"""
    theirs = None
    if mine is None:
        mine, theirs = socket.socketpair()
    N.ASKER = (N.Peer(os.getpid(), UID, os.getgid(), os.pidfd_open(os.getpid())), mine)
    return theirs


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
            (N, "ASKER", None),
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

    def test_a_refusal_for_a_held_walk_keeps_no_fd(self) -> None:
        """each refused walk opened the walk file and closed it again: a request worker refused many times holds no more fds"""
        pid = self.walk(lambda: time.sleep(60))
        self.addCleanup(end_child, pid)
        with (
            mock.patch.object(N.os, "kill"),
            mock.patch.object(N.os, "killpg"),
            self.assertRaises(N.Refused),
        ):
            N.wait_bounded(pid, 0.1, "reading x", UID)
        before = len(os.listdir("/proc/self/fd"))
        for _ in range(5):
            with (
                mock.patch.object(N.os, "fork") as fork,
                self.assertRaises(N.Refused) as e,
            ):
                N.walk_fork(UID)
            fork.assert_not_called()
            self.assertIn("still held past its kill", str(e.exception))
        self.assertEqual(len(os.listdir("/proc/self/fd")) - before, 0)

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

    def test_a_queue_of_walks_each_within_its_bound_is_never_refused_while_their_askers_wait(
        self,
    ) -> None:
        """The wait is for the walk ahead, not for the whole queue: nine walks asked for at once, each ending within its own bound
        (ACCOUNT_FS_S), all run while their askers wait, though together they take longer than WALK_WAIT_S. Production at a tenth:
        10 s walks, a 45 s wait. Before, the last two were refused "busy" (5 of 5 runs, 12-19)"""

        def ask() -> None:
            asker = asking()  # held open: this asker waits for its answer
            pid = N.walk_fork(UID)
            if pid == 0:
                N.drop_inherited()
                self.track(0.6)
                os._exit(0)
            N.wait_bounded(pid, N.ACCOUNT_FS_S, "x", UID)
            assert asker is not None
            asker.close()  # its answer came

        with (  # a walk's own bound well past its 0.6 s: a loaded box must not turn one into "held"
            mock.patch.object(N, "ACCOUNT_FS_S", 2.0),
            mock.patch.object(N, "WALK_WAIT_S", 4.5),
        ):
            got = race(ask, 9)
        self.assertEqual(got, ["ok"] * 9)
        self.assertEqual(self.most_at_once(), (1, 9))

    def test_without_an_asker_the_wait_is_for_the_whole_queue(self) -> None:
        """A walk no asker waits for (none hangs up to end its wait) keeps one bound for the whole queue: WALK_WAIT_S in all"""

        def ask() -> None:
            pid = N.walk_fork(UID)
            if pid == 0:
                N.drop_inherited()
                self.track(0.6)
                os._exit(0)
            N.wait_bounded(pid, N.ACCOUNT_FS_S, "x", UID)

        with (
            mock.patch.object(N, "ACCOUNT_FS_S", 1.0),
            mock.patch.object(N, "WALK_WAIT_S", 1.5),
        ):
            got = race(ask, 9)
        self.assertIn("busy", got)

    def waiter(self, hang_up_after: float | None) -> tuple[str, float]:
        """a request whose asker hangs up hang_up_after s after it asked (None: before it asked), waiting for the account's walk lock in a
        child: -> (what it got: "ran" when its walk started, else the refusal's code, its seconds)"""
        mine, theirs = socket.socketpair()
        if hang_up_after is None:
            theirs.close()
        r, w = os.pipe()
        child = os.fork()
        if child == 0:  # pragma: no cover - the child
            got, t0 = "?", time.monotonic()
            try:
                theirs.close()
                os.close(r)
                asking(mine)
                pid = N.walk_fork(UID)
                if pid == 0:
                    self.track(0)
                    os._exit(0)
                got = "ran"
                N.wait_bounded(pid, 2, "x", UID)
            except N.Refused as e:
                got = e.code
            finally:
                os.write(w, f"{got} {time.monotonic() - t0:.3f}".encode())
                os._exit(0)
        mine.close()
        os.close(w)
        self.addCleanup(end_child, child)
        if hang_up_after is not None:
            time.sleep(hang_up_after)
            theirs.close()
        with os.fdopen(r) as f:
            got, took = f.read().split()
        return got, float(took)

    def test_a_request_whose_asker_hangs_up_stops_waiting_and_its_walk_never_runs(
        self,
    ) -> None:
        self.walk(lambda: time.sleep(3))  # the walk ahead: the lock is held 3 s
        got, took = self.waiter(0.3)
        self.assertEqual(got, "gone")
        self.assertLess(took, 2)  # at the hang-up, not when the lock came free
        self.assertFalse(self.walks_log().exists())  # its walk never ran

    def test_no_walk_starts_for_an_asker_that_has_gone(self) -> None:
        got, _ = self.waiter(None)  # the lock is free: nothing to wait for
        self.assertEqual(got, "gone")
        self.assertFalse(self.walks_log().exists())

    def test_one_walk_held_past_its_bound_is_refused_with_the_asker_waiting(
        self,
    ) -> None:
        """the wait for one walk is still bounded: a walk that holds the lock past WALK_WAIT_S is stuck, whoever waits"""
        self.walk(lambda: time.sleep(60))
        self.asker_here()
        t0 = time.monotonic()
        with (
            mock.patch.object(N, "WALK_WAIT_S", 0.5),
            mock.patch.object(N.os, "fork") as fork,
            self.assertRaises(N.Refused) as e,
        ):
            N.walk_fork(UID)
        self.assertEqual(e.exception.code, "busy")
        self.assertLess(time.monotonic() - t0, 3)
        fork.assert_not_called()

    def asker_here(self) -> socket.socket:
        """this test's process as a request's asker (asking), its connection and pidfd closed after the test: -> the asker's end"""
        theirs = asking()
        assert theirs is not None and N.ASKER is not None
        peer, mine = N.ASKER
        self.addCleanup(os.close, peer.pidfd)
        self.addCleanup(mine.close)
        self.addCleanup(theirs.close)
        return theirs

    def mount_as(
        self,
        *,
        hang_up: bool,
        argv: list[str] | None = None,
        gap: Callable[[], None] | None = None,
        undo_refused: bool = False,
    ) -> tuple[Any, list[list[str]], dict[str, Any]]:
        """op_mount asked for a mount (by default a launch's own runtime view) that the walk attaches, its asker hanging up while the
        walk mounts when hang_up is set (else it stays). gap runs once the mount walk has ended, before op_mount answers or undoes;
        undo_refused: every undo walk is refused "busy". -> (what op_mount gave: its reply, None when it sent it, or the refusal's
        code), the verbs the walks ran, what the asker read"""
        verbs, hung = self.t / "verbs.jsonl", self.t / "hung-up"
        argv = argv or [
            "mount",
            "--bind",
            "-o",
            "ro",
            "/v",
            "/state/dn-00000001/p/runtime-resources",
        ]

        def verb(argv: list[str], *_: object) -> int:
            with open(verbs, "a") as f:
                f.write(json.dumps(argv) + "\n")
            if argv[0] != "umount":
                end = time.monotonic() + 30
                while hang_up and not hung.exists() and time.monotonic() < end:
                    time.sleep(
                        0.01
                    )  # the walk ends only once its asker has hung up: no clock to outrun
                frostline_mount.MADE.extend(
                    [argv[-1]] if argv[0] == "mount" else ["/state/x", "/state/y"]
                )
            return 0

        theirs = self.asker_here()

        def hang_up_once_mounting() -> None:
            end = time.monotonic() + 30
            while time.monotonic() < end and not (verbs.exists() and verbs.read_text()):
                time.sleep(0.01)
            theirs.close()
            hung.touch()

        if hang_up:
            hanger = threading.Thread(target=hang_up_once_mounting)
            hanger.start()
            self.addCleanup(hanger.join)
        gone, me = N.asker_gone, os.getpid()

        def asker_gone(seconds: float = 0) -> bool:
            nonlocal gap
            if gap is not None and os.getpid() == me and verbs.exists():
                run, gap = gap, None
                run()  # the mount walk has ended: op_mount is about to answer
            return gone(seconds)

        real_walk = N.mount_walk

        def mount_walk(*a: Any, **k: Any) -> dict[str, Any]:  # noqa: ANN401
            if undo_refused and k.get("for_asker") is False:
                raise N.Refused("a walk into the account's folders did not end", "busy")
            return real_walk(*a, **k)

        with (
            mock.patch.object(
                N, "account_of", return_value=(UID, os.getgid(), "user", "/h")
            ),
            mock.patch.object(N, "ns_alive", return_value=True),
            mock.patch.object(N, "holder_of", return_value=None),
            mock.patch.object(N, "make_account_dir", side_effect=N.account_dir),
            mock.patch.object(N, "join_ns"),
            mock.patch.object(N, "become"),
            mock.patch.object(frostline_mount, "mount_verb", side_effect=verb),
            mock.patch.object(frostline_mount, "MADE", []),
            mock.patch.object(N, "ACCOUNT_FS_S", 10),
            mock.patch.object(N, "asker_gone", side_effect=asker_gone),
            mock.patch.object(N, "mount_walk", side_effect=mount_walk),
        ):
            asker = N.ASKER
            assert asker is not None
            try:
                got: Any = N.op_mount(asker[1], asker[0], {"argv": argv}, [])
            except N.Refused as e:
                got = e.code
        read: dict[str, Any] = {}
        if not hang_up:
            theirs.settimeout(5)
            read = frostline_nsproto.recv_frame(theirs)[0]
        ran = (
            [json.loads(line) for line in verbs.read_text().splitlines()]
            if verbs.exists()
            else []
        )
        return got, ran, read

    def test_a_mount_made_for_an_asker_that_hung_up_is_undone(self) -> None:
        got, ran, _ = self.mount_as(hang_up=True)
        self.assertEqual(got, "gone")
        self.assertEqual(
            ran[1:], [["umount", "/state/dn-00000001/p/runtime-resources"]]
        )

    def test_a_held_cache_made_for_an_asker_that_hung_up_is_undone(self) -> None:
        """It is one launch's own: left behind, the phone's folder could not be taken down"""
        got, ran, _ = self.mount_as(
            hang_up=True, argv=["hold", "trustd", "dev1/com.a", "dn-00000001"]
        )
        self.assertEqual(got, "gone")
        self.assertEqual(ran[1:], [["umount", "/state/x"], ["umount", "/state/y"]])

    def test_a_mount_whose_asker_waits_is_answered_and_kept(self) -> None:
        got, ran, read = self.mount_as(hang_up=False)
        self.assertIsNone(got)  # op_mount sent the reply itself
        self.assertEqual([argv[0] for argv in ran], ["mount"])
        self.assertEqual(read, {"ok": True, "rc": 0, "err": ""})

    def test_a_shared_mount_is_never_undone(self) -> None:
        """The shared stable view (sr-*) and a shown folder are in place for every launch that asks after them, each answered ok
        though its walk attached nothing: one launch's gone asker must not pull them from under the others"""
        stable = [
            "mount",
            "--bind",
            "-o",
            "ro",
            "/v",
            "/state/sr-0123abcd/p/runtime-resources",
        ]
        for argv in (stable, ["show", "apps", "Some.app", "dn-00000001"]):
            with self.subTest(verb=argv[0]):
                (self.t / "verbs.jsonl").unlink(missing_ok=True)
                (self.t / "hung-up").unlink(missing_ok=True)
                got, ran, _ = self.mount_as(hang_up=True, argv=argv)
                self.assertEqual(
                    got, {"ok": True, "rc": 0, "err": ""}
                )  # answered as any request: its asker is gone
                self.assertEqual([a[0] for a in ran], [argv[0]])  # no umount

    def test_two_launches_never_meet_between_a_mount_and_its_undo(self) -> None:
        """The account's walk lock is held from a launch's mount until its asker has the answer or the mount is undone: a second
        launch that waits for the lock in that gap runs after the undo, so it never relies on a mount about to go"""
        second: list[int] = []

        def gap() -> None:
            probe = os.open(N.walk_file(UID), os.O_RDWR)
            try:
                fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
                held = False
            except BlockingIOError:
                held = True
            finally:
                os.close(probe)
            (self.t / "lock").write_text("held" if held else "free")
            launch = os.fork()
            if launch == 0:  # pragma: no cover - the second launch
                code = 1
                try:
                    N.drop_inherited()  # a request of its own: none of this one's descriptors (its lock among them)
                    stays = asking()  # its asker stays, held open here
                    assert stays is not None
                    pid = N.walk_fork(UID)
                    if pid == 0:
                        with open(self.t / "verbs.jsonl", "a") as f:
                            f.write(json.dumps(["second launch"]) + "\n")
                        os._exit(0)
                    N.wait_bounded(pid, 10, "x", UID)
                    code = 0
                except BaseException as e:  # noqa: BLE001
                    (self.t / "second.err").write_text(repr(e))
                finally:
                    os._exit(code)
            second.append(launch)
            time.sleep(0.5)  # its window: it polls the lock every 0.01-0.25 s

        got, ran, _ = self.mount_as(hang_up=True, gap=gap)
        self.assertEqual(len(second), 1)
        self.addCleanup(end_child, second[0])
        _, status = os.waitpid(second[0], 0)
        err = self.t / "second.err"
        self.assertEqual(
            os.waitstatus_to_exitcode(status), 0, err.exists() and err.read_text()
        )
        ran = [
            json.loads(line)
            for line in (self.t / "verbs.jsonl").read_text().splitlines()
        ]
        self.assertEqual(got, "gone")
        self.assertEqual((self.t / "lock").read_text(), "held")
        self.assertEqual(
            [a[0] for a in ran], ["mount", "umount", "second launch"]
        )  # never mount, second launch, umount

    def test_an_undo_refused_for_one_mount_point_goes_on_with_the_others(self) -> None:
        """A refused undo walk ("busy", "held") is logged for its mount point, and the others are still undone"""
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            got, ran, _ = self.mount_as(
                hang_up=True,
                argv=["tmpfs", "/state/dn-00000001/p", "268435456"],
                undo_refused=True,
            )
        self.assertEqual(got, "gone")
        self.assertEqual([a[0] for a in ran], ["tmpfs"])
        self.assertEqual(
            [line.split(" for ")[0] for line in err.getvalue().splitlines()],
            [
                "frostline-nsd: the mount at /state/x",
                "frostline-nsd: the mount at /state/y",
            ],
        )

    def test_the_worker_knows_the_asker_of_the_request_it_serves(self) -> None:
        """handle() names the request's asker (its peer, its connection) before the operation runs: a walk's wait ends on its hang-up"""

        def probe(conn: socket.socket, peer: N.Peer, *_: object) -> dict[str, Any]:
            return {
                "ok": True,
                "asker": N.ASKER is not None
                and N.ASKER[0] is peer
                and N.ASKER[1] is conn,
            }

        mine, theirs = socket.socketpair()
        r, w = os.pipe()
        worker = os.fork()
        if worker == 0:  # pragma: no cover - the child
            mine.close()
            os.close(r)
            with (
                mock.patch.object(N.ARB, "admit"),
                mock.patch.dict(N.OPS, {"probe": N.Op(probe, lambda _: True)}),
            ):
                N.handle(theirs)
            # the asker is this request's only: the next one must not inherit it
            os.write(w, b"cleared" if N.ASKER is None else b"kept")
            os._exit(0)
        os.close(w)
        theirs.close()
        self.addCleanup(end_child, worker)
        with mine:
            frostline_nsproto.send_frame(
                mine, {"v": frostline_nsproto.PROTOCOL, "op": "probe"}
            )
            mine.settimeout(10)
            self.assertEqual(
                frostline_nsproto.recv_frame(mine)[0], {"ok": True, "asker": True}
            )
        with os.fdopen(r, "rb") as after:
            self.assertEqual(after.read(), b"cleared")

    def test_the_real_verbs_note_what_they_attached_and_nothing_else(self) -> None:
        """bind_fd, bind_ro_fd and both tmpfs routes (mount(2) in the holder, mount(8) for root's helper) name their target in MADE
        when the kernel attached it, and nothing when it refused: what op_mount undoes for a gone asker"""
        target = self.t / "target"
        target.mkdir()
        tfd = os.open(target, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, tfd)

        def tree(
            *_: object,
        ) -> int:  # open_tree's detached copy: a descriptor bind_ro_fd closes
            return os.open(self.t, os.O_RDONLY | os.O_DIRECTORY)

        ok, refused = 0, -1
        routes: dict[str, Callable[[mock.Mock, int], int | None]] = {
            "bind_fd": lambda kernel, rc: (
                setattr(kernel.mount, "return_value", rc)
                or frostline_mount.bind_fd(tfd, tfd)
            ),
            "bind_ro_fd": lambda kernel, rc: (
                setattr(kernel.syscall, "side_effect", [tree(), 0, rc])
                or frostline_mount.bind_ro_fd(tfd, tfd)
            ),
            "tmpfs, mount(2)": lambda kernel, rc: (
                setattr(kernel.mount, "return_value", rc)
                or frostline_mount.mount_tmpfs_fd(tfd, 1 << 28, UID, UID)
            ),
        }
        # the kernel's own values, not the module's names for them: MS_NOSUID 2, MS_NODEV 4, MS_BIND 4096, MOUNT_ATTR_RDONLY 1,
        # MOUNT_ATTR_NOSUID 2, MOUNT_ATTR_NODEV 4
        at = f"/proc/self/fd/{tfd}".encode()
        options = f"size={1 << 28},mode=0700,uid={UID},gid={UID}"

        def mount_setattr(kernel: mock.Mock) -> tuple[int, int]:
            """the flags set and cleared on the detached copy, as mount_setattr got them"""
            attr = kernel.syscall.call_args_list[1].args[4]._obj
            return attr.attr_set, attr.attr_clr

        called: dict[str, Callable[[mock.Mock], object]] = {
            "bind_fd": lambda kernel: kernel.mount.call_args.args,
            "bind_ro_fd": mount_setattr,
            "tmpfs, mount(2)": lambda kernel: kernel.mount.call_args.args,
        }
        flags: dict[str, object] = {
            "bind_fd": (at, at, None, 4096, None),
            "bind_ro_fd": (1 | 2 | 4, 0),
            "tmpfs, mount(2)": (b"tmpfs", at, b"tmpfs", 2 | 4, options.encode()),
        }
        for name, route in routes.items():
            for rc, noted in ((ok, [str(target)]), (refused, [])):
                with (
                    self.subTest(route=name, kernel=rc),
                    mock.patch.object(frostline_mount, "libc") as libc,
                    mock.patch.object(frostline_mount, "MADE", []),
                    mock.patch.object(frostline_mount, "IN_HOLDER", True),
                    contextlib.redirect_stderr(io.StringIO()),
                ):
                    self.assertEqual(route(libc.return_value, rc), 0 if noted else 32)
                    self.assertEqual(frostline_mount.MADE, noted)
                    self.assertEqual(called[name](libc.return_value), flags[name])
        for rc, noted in ((0, [str(target)]), (32, [])):
            with (
                self.subTest(route="tmpfs, mount(8)", rc=rc),
                mock.patch.object(frostline_mount, "MADE", []),
                mock.patch.object(frostline_mount, "IN_HOLDER", False),
                mock.patch.object(
                    frostline_mount.subprocess,
                    "run",
                    return_value=mock.Mock(returncode=rc),
                ) as run,
            ):
                self.assertEqual(
                    frostline_mount.mount_tmpfs_fd(tfd, 1 << 28, UID, UID), rc
                )
                self.assertEqual(frostline_mount.MADE, noted)
                argv = run.call_args.args[0]
                self.assertEqual(argv[argv.index("-o") + 1], options + ",nosuid,nodev")
                self.assertEqual(argv[-1], at.decode())

    def test_a_mount_attached_is_noted_by_its_mount_point(self) -> None:
        """what op_mount undoes for an asker that left: the mount points the verb attached, as the walk names them"""
        fd = os.open(self.t, os.O_RDONLY | os.O_DIRECTORY)
        self.addCleanup(os.close, fd)
        with mock.patch.object(frostline_mount, "MADE", []):
            self.assertEqual(frostline_mount.attached(fd), 0)
            self.assertEqual(frostline_mount.MADE, [str(self.t)])

    def test_an_asker_waits_longer_than_one_walk_ahead_and_its_own(self) -> None:
        """Every asker of a walk waits longer than one walk ahead may hold the lock and its own walk may take, so a refusal ("busy")
        reaches it: the shortest asker timeout, read from the code"""
        tools = Path(N.__file__).parent
        timeouts: dict[str, float] = {
            "frostline_nsproto.call": (frostline_nsproto.call.__kwdefaults__ or {})[
                "timeout"
            ]
        }
        self.assertNotIn(
            "timeout", frostline_launch.mount_request.__code__.co_varnames
        )  # the mount asks with call's own
        for name in (
            "frostline_launch.py",
            "frostline_store.py",
        ):  # every literal timeout of a request to the service there
            for node in ast.walk(ast.parse((tools / name).read_text())):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr in ("call", "connect")
                ):
                    for kw in node.keywords:
                        if kw.arg == "timeout" and isinstance(kw.value, ast.Constant):
                            assert isinstance(kw.value.value, (int, float)), node.lineno
                            timeouts[f"{name}:{node.lineno}"] = kw.value.value
        go = (
            tools.parents[2] / "canon" / "go" / "cli" / "arbiter" / "conn.go"
        ).read_text()
        found = re.search(r"callTimeout\s*=\s*(\d+)\s*\*\s*time\.Second", go)
        assert found is not None
        timeouts["the core's nsd call (Go callTimeout)"] = int(found[1])
        self.assertGreater(len(timeouts), 3)
        for where, seconds in timeouts.items():
            self.assertGreater(seconds, N.WALK_WAIT_S + N.ACCOUNT_FS_S, where)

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

    def test_each_folder_on_the_way_to_a_mount_point_is_the_accounts_alone(
        self,
    ) -> None:
        """A state folder that is gone while the store still has the account's shared caches: the launcher refuses a views folder that others
        can enter (launch.py private_dir), so no device would start."""
        key = "ab" * 32
        rels = ["cache", f"protected/views/{key}", f"protected/dyld/{key}"]
        for rel in rels:
            (self.store / rel).mkdir(parents=True, exist_ok=True)
        parts = [(rel, str(self.store / rel)) for rel in rels]
        state = self.state / "frostline"
        old = os.umask(0o022)
        self.addCleanup(os.umask, old)
        with mock.patch.object(N, "become"):
            for again in (False, True):
                got = N.prepare_as_account(UID, os.getgid(), "user", str(state), parts)
                self.assertEqual(got, str(state))
                modes = {
                    str(p.relative_to(state)): oct(p.stat().st_mode & 0o7777)
                    for p in sorted(state.rglob("*"))
                }
                self.assertEqual(
                    modes,
                    dict.fromkeys(
                        ["protected", "protected/views", "protected/dyld", *rels],
                        "0o700",
                    ),
                    again,
                )
        (state / "cache").rmdir()
        (state / "cache").write_text("a file in the way")
        with (
            mock.patch.object(N, "become"),
            self.assertRaisesRegex(N.Refused, "cache"),
        ):
            N.prepare_as_account(UID, os.getgid(), "user", str(state), parts)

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
            self.skipTest(got.removeprefix("skip "))
        self.assertEqual(got, "kept: refused 4, held 1; aborted: refused 4, held 0")

    def child(self, tmp: str) -> str:
        if no := enter_own_namespace():
            return f"skip {no}"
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
                    (N, "WALK_WAIT_S", 30),
                    (N, "STATE_TARGET", str(state)),
                    (N, "FUSECTL", ctl),
                ):
                    p.enter_context(mock.patch.object(target, name, value))
                # the refusals after the first walk: at once while it is held; a lost record would wait WALK_WAIT_S (30 s here).
                # A busy box takes over a second for "at once" (1.3 s at load 110-160): late is a third of WALK_WAIT_S
                late = []
                for i in range(4):
                    t0 = time.monotonic()
                    try:
                        N.refresh_ns(0, 0, "user")
                    except N.Refused:
                        refused += 1
                    if i and phase == "kept" and time.monotonic() - t0 > 10:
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
