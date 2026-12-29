"""A walled device (`up --own-localhost`) numbers its own processes: frostline_nsd.fork_apart makes the numbering, frostline_tree.py is its first
process, and frostline_runs.process_of says out here which process one of its numbers means. The numberings are real."""

import argparse
import contextlib
import ctypes
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Callable, Generator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

from _scratch import scratch_dir

TOOLS = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-walled-"))
import frostline_core as F  # noqa: E402
import frostline_exec as FE  # noqa: E402
import frostline_nsd as N  # noqa: E402
import frostline_nsguard as NG  # noqa: E402
import frostline_resident as FR  # noqa: E402
import frostline_runs as FRU  # noqa: E402
import frostline_test as XT  # noqa: E402
import frostline_tree as FT  # noqa: E402
import frostline_unit as FUN  # noqa: E402
from _own_namespace import enter_own_namespace  # noqa: E402
from frostline_commands import app_only, host_reads, status  # noqa: E402
from test_resident_worker import worker_binary  # noqa: E402

UNIT = "ios-linux-app-h85-I-20261225T010203Z-abcdef"


def wait_for[T](what: Callable[[], T], seconds: float = 10) -> T:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if got := what():
            return got
        time.sleep(0.01)
    raise AssertionError("it did not come")


def in_a_numbering_of_this_tests(body: Callable[[], object]) -> object:
    """BODY's answer from a process that may make numberings, as the service may: the first of one, in a user namespace of its own"""
    r, w = os.pipe()
    if (pid := os.fork()) == 0:
        said: object
        try:
            if no := enter_own_namespace():
                said = {"skip": no}
            else:
                os.unshare(os.CLONE_NEWPID)
                if (first := os.fork()) != 0:
                    os._exit(os.waitstatus_to_exitcode(os.waitpid(first, 0)[1]))
                N.mount("proc", "/proc", "proc", 0)
                said = {"ok": body()}
        except BaseException as e:  # noqa: BLE001
            said = {"error": repr(e)}
        os.write(w, json.dumps(said).encode())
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


@contextlib.contextmanager
def apart(argv: list[str], stdin: int = 0) -> Generator[int]:
    """ARGV as the first process of a numbering of its own, as this side numbers it"""
    if (pid := N.fork_apart()) == 0:
        try:
            os.environ["FROSTLINE_NSGUARD"] = "1"
            os.dup2(stdin, 0)
            N.mount("none", "/", None, N.MS_REC | N.MS_PRIVATE)
            os.unshare(os.CLONE_NEWNS)
            N.mount("proc", "/proc", "proc", 0)
            os.execv(argv[0], argv)
        finally:
            os._exit(99)
    try:
        yield pid
    finally:
        with contextlib.suppress(ProcessLookupError, ChildProcessError):
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)


# the worker of a tree: it leaves an orphan behind that ends at once, says its own numbers, and waits
WORKER = """
import os, signal, sys, time
if os.fork() == 0:
    orphan = os.fork()
    if orphan == 0:
        time.sleep(0.3)
    os._exit(0)
os.wait()
def end(*_):
    open(sys.argv[1] + "/asked", "w").close()
    sys.exit(0)
signal.signal(signal.SIGTERM, end)
with open(sys.argv[1] + "/up.new", "w") as f:
    f.write(str(os.getpid()))
os.rename(sys.argv[1] + "/up.new", sys.argv[1] + "/up")
if len(sys.argv) > 2:
    os.kill(os.getpid(), int(sys.argv[2]))
time.sleep(60)
"""


class FirstProcess(unittest.TestCase):
    tools = TOOLS  # where the tree that these tests start lies: without the kit's helper beside it, Python waits

    def test_a_tree_counts_from_one_and_sees_nobody_else(self) -> None:
        def body() -> object:
            r, w = os.pipe()
            if (pid := N.fork_apart()) == 0:
                N.mount("proc", "/proc", "proc", 0)
                seen = sorted(int(n) for n in os.listdir("/proc") if n.isdigit())
                try:
                    os.kill(2, 0)
                    other = "reached"
                except ProcessLookupError:
                    other = "nobody"
                os.write(w, json.dumps([os.getpid(), seen, other]).encode())
                os._exit(0)
            os.waitpid(pid, 0)
            inside = json.loads(os.read(r, 4096))
            # the service's worker goes on in its own numbering
            if (beside := os.fork()) == 0:
                os._exit(0 if os.getpid() != 1 else 1)
            return [inside, pid != 1, os.waitpid(beside, 0)[1]]

        self.assertEqual(
            in_a_numbering_of_this_tests(body), [[1, [1], "nobody"], True, 0]
        )

    def test_a_machine_that_gives_no_numbering_starts_nothing(self) -> None:
        def body() -> object:
            Path("/proc/sys/user/max_pid_namespaces").write_text("0")
            before = os.listdir("/proc/self/fd")
            try:
                N.fork_apart()
            except N.Refused as e:
                return [e.code, str(e), len(os.listdir("/proc/self/fd")) - len(before)]
            return "it forked"

        got = in_a_numbering_of_this_tests(body)
        assert isinstance(got, list), got
        code, why, left = got
        self.assertEqual((code, left), ("own-localhost", 0))
        self.assertRegex(why, "not started: .* numbers of its own: No space left")

    def tree(
        self, *worker: str, do: Callable[[int, str], object] = lambda pid, d: None
    ) -> object:
        """-> [the tree's exit, what DO says of it while it runs]"""

        def body() -> object:
            with tempfile.TemporaryDirectory(dir=Path.home()) as d:
                Path(d, "worker.py").write_text(WORKER)
                first, second = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
                argv = [
                    sys.executable,
                    "-B",
                    str(self.tools / "frostline_tree.py"),
                    "tree",
                ]
                argv += [sys.executable, "-I", d + "/worker.py", d, *worker]
                with first, second, apart(argv, second.fileno()) as pid:
                    second.close()
                    with open(os.devnull, "rb") as null:
                        FT.packet(first, "view", [null.fileno()])
                    wait_for(lambda: os.path.exists(d + "/up"))
                    said = do(pid, d)
                    return [os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), said]

        return in_a_numbering_of_this_tests(body)

    def test_it_takes_in_what_loses_its_parent(self) -> None:
        def below(pid: int) -> list[str]:
            rows = []
            for n in filter(str.isdigit, os.listdir("/proc")):
                with contextlib.suppress(OSError):
                    names = FUN.numbers(int(n))
                    state = Path("/proc", n, "stat").read_text().rsplit(")", 1)[1]
                    if len(names) > 1 and names[-1] != 1:
                        rows.append(state.split()[0])
            return rows

        def do(pid: int, d: str) -> object:
            wait_for(lambda: len(below(pid)) == 2)  # the worker, and its orphan
            left = wait_for(lambda: len(rows := below(pid)) == 1 and rows)
            os.kill(pid, signal.SIGTERM)
            return [left, bool(wait_for(lambda: os.path.exists(d + "/asked")))]

        # the kernel drops a signal that the first process has no handler for: its worker is asked first, then all of it ends
        self.assertEqual(self.tree(do=do), [128 + signal.SIGTERM, [["S"], True]])

    def test_a_signal_while_it_begins_to_wait_is_not_lost(self) -> None:
        def do(after: float) -> Callable[[int, str], object]:
            def end(pid: int, d: str) -> object:
                time.sleep(after)
                os.kill(pid, signal.SIGTERM)
                return bool(wait_for(lambda: os.path.exists(d + "/asked")))

            return end

        for ms in range(0, 24, 2):
            with self.subTest(after_ms=ms):
                self.assertEqual(self.tree(do=do(ms / 1000)), [143, True])

    def test_a_worker_that_a_signal_ended_is_told_by_the_exit(self) -> None:
        for signum in (signal.SIGKILL, signal.SIGUSR1):
            self.assertEqual(self.tree(str(int(signum))), [128 + signum, None])

    def test_it_leaves_the_children_that_somebody_waits_for(self) -> None:
        # a worker whose exit somebody else took in would be told as 0
        three = ["/bin/sh", "-c", "exit 3"]
        ended = [subprocess.Popen(three) for _ in range(2)]
        for child in ended:
            os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOWAIT)
        r, w = os.pipe()
        os.set_blocking(r, False)
        os.write(w, b"xx")
        with mock.patch.object(FT, "Path") as path:
            pids = " ".join(str(child.pid) for child in ended)
            path.return_value.read_text.return_value = pids
            FT.reap_strays(r, {ended[0].pid})
        os.close(r)
        os.close(w)
        self.assertEqual(ended[0].wait(), 3)
        with self.assertRaises(ChildProcessError):  # this one was a stray
            os.waitpid(ended[1].pid, 0)
        ended[1].returncode = 0

    def test_in_any_other_tree_nothing_changes(self) -> None:
        with (
            mock.patch.object(FT.signal, "signal") as handlers,
            mock.patch.object(FT.signal, "set_wakeup_fd") as wakeup,
            FT.first_process() as children,
        ):
            self.assertEqual(children, [])
        handlers.assert_not_called()
        wakeup.assert_not_called()


@unittest.skipIf(shutil.which("go") is None, "no Go here")
class FirstProcessBesideTheHelper(FirstProcess):
    """the same with the kit's helper beside the tree, as in a kit: a first process does not hand its wait over"""

    def setUp(self) -> None:
        self.tools = Path(tempfile.mkdtemp(prefix="fl-first-", dir=Path.home()))
        self.addCleanup(shutil.rmtree, self.tools, True)
        for name in ("tree", "resident"):
            shutil.copy2(TOOLS / f"frostline_{name}.py", self.tools)
        for name in (FR.NAME, FR.NAME + ".sha256"):
            shutil.copy2(worker_binary().with_name(name), self.tools)


class WhoseNumber(unittest.TestCase):
    """a session record keeps the device's own numbers; process_of says which process of the launch unit one of them means"""

    def session(self, folder: str, variant: str = "ownlocalhost") -> dict[str, Any]:
        os.makedirs(folder + "/frames")
        return {"unit": UNIT, "run": folder, "frames": folder + "/frames"} | {
            "variant": variant
        }

    @contextlib.contextmanager
    def unit_of(self, d: str, pids: list[int]) -> Generator[None]:
        me = os.getuid()
        app = f"{d}/user.slice/user-{me}.slice/user@{me}.service/app.slice"
        group = Path(app, "app-frostline.slice", UNIT + ".service")
        group.mkdir(parents=True, exist_ok=True)
        (group / "cgroup.procs").write_text("".join(f"{p}\n" for p in pids))
        with mock.patch.object(FRU, "CGROUP_FS", d):
            yield

    def test_the_last_name_of_a_process_is_the_devices(self) -> None:
        def body() -> object:
            with tempfile.TemporaryDirectory(dir=Path.home()) as d:
                s, out = self.session(d), {}
                with apart(["/bin/sleep", "60"]) as pid:
                    wait_for(lambda: len(FUN.numbers(pid)) == 2)
                    out["names"] = FUN.numbers(pid) == [pid, 1]
                    with self.unit_of(d, [os.getpid(), pid]):
                        # this process is called 1 too, as the unit's supervisor could be: the device's own comes first
                        out["it"] = FRU.process_of(s, 1) == pid
                        out["below"] = FRU.below_session(s, 1)
                        out["nobody"] = FRU.process_of(s, 7)
                        out["reaped"] = FRU.pid_reaped(1, s)
                    with self.unit_of(d, [pid]):
                        os.kill(pid, signal.SIGKILL)
                        stat = Path(f"/proc/{pid}/stat")
                        wait_for(lambda: stat.read_text().rsplit(")", 1)[1][1] == "Z")
                    with self.unit_of(d, [os.getpid()]):  # no cgroup lists a zombie
                        # called something else, so not the answer
                        me = [os.getpid(), 9]
                        real = FUN.numbers
                        with mock.patch.object(
                            FUN, "numbers", lambda p: me if p == me[0] else real(p)
                        ):
                            out["zombie runs"] = FRU.process_of(s, 1)
                            out["zombie"] = FRU.process_of(s, 1, ended=True) == pid
                            out["zombie reaped"] = FRU.pid_reaped(1, s)
                            os.waitpid(pid, 0)
                            out["then"] = FRU.pid_reaped(1, s)
                return out

        want = {"names": True, "it": True, "below": True, "nobody": None}
        want |= {"reaped": False, "zombie runs": None, "zombie": True}
        want |= {"zombie reaped": False, "then": True}
        self.assertEqual(in_a_numbering_of_this_tests(body), want)

    def test_a_process_may_be_called_anything(self) -> None:
        """the kernel cuts a name after 15 bytes, inside a letter too, and a device's process gives itself any"""
        for name in ("Aメモ帳アプリ".encode()[:15], b"\xff\xfe", b"a\rNSpid:\t1 7"):
            r, w = os.pipe()
            if (pid := os.fork()) == 0:
                ctypes.CDLL(None).prctl(15, name, 0, 0, 0)  # PR_SET_NAME
                os.write(w, b"x")
                time.sleep(60)
                os._exit(0)
            try:
                os.read(r, 1)
                self.assertEqual(FUN.numbers(pid), [pid], name)
            finally:
                os.kill(pid, signal.SIGKILL)
                os.waitpid(pid, 0)

    def test_the_devices_own_process_comes_before_one_of_this_machine(self) -> None:
        """both are called 7, and the machine's is later on the unit's list"""
        names = {5: [5, 7], 7: [7]}
        with (
            mock.patch.object(FUN, "pids", return_value=[5, 7]),
            mock.patch.object(FUN, "numbers", names.get),
        ):
            self.assertEqual(FUN.named(Path("/unit"), 7), 5)

    def test_a_session_without_a_launch_has_no_process(self) -> None:
        walled = {"variant": "ownlocalhost"}
        with mock.patch.object(FUN, "named", return_value=os.getpid()):
            self.assertIsNone(FRU.process_of(walled, 1))
            self.assertEqual(FRU.numbered_here(walled, 1), 0)

    def test_a_unit_outside_the_device_slice_is_found(self) -> None:
        """where an older kit had it"""
        with tempfile.TemporaryDirectory() as d:
            s, me = self.session(d), os.getuid()
            place = f"user.slice/user-{me}.slice/user@{me}.service/app.slice"
            group = Path(d, place, UNIT + ".service")
            group.mkdir(parents=True)
            (group / "cgroup.procs").write_text(f"{os.getpid()}\n")
            with mock.patch.object(FRU, "CGROUP_FS", d):
                self.assertEqual(FRU.process_of(s, os.getpid()), os.getpid())

    def test_the_word_is_one_of_the_variants_words(self) -> None:
        for variant, want in (
            ("webkit+ownlocalhost", True),
            ("ownlocalhost", True),
            ("webkit+ownlocalhostx", False),
            ("machinelocalhost", False),
            ("", False),
            (None, False),
        ):
            self.assertIs(FRU.walled({"variant": variant}), want, variant)
        self.assertIs(FRU.walled({}), False)

    def test_a_device_of_an_older_kit_keeps_the_machines_numbers(self) -> None:
        """one that was walled before its processes were numbered apart, and is up over the update"""
        with tempfile.TemporaryDirectory() as d:
            s, me = self.session(d), os.getpid()
            with self.unit_of(d, [me]):
                self.assertEqual(FRU.process_of(s, me), me)
                self.assertIsNone(FRU.process_of(s, 1))

    def test_an_ordinary_device_is_judged_as_before(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            s = self.session(d, "webkit+machinelocalhost")
            with (
                mock.patch.object(FUN, "named", side_effect=AssertionError),
                mock.patch.object(FRU, "below_session", side_effect=[True, False]) as b,
            ):
                self.assertEqual(FRU.process_of(s, 4321), 4321)
                self.assertIsNone(FRU.process_of(s, 4321))
            self.assertEqual([c.args for c in b.call_args_list], [(s, 4321)] * 2)
            self.assertFalse(FRU.pid_reaped(os.getpid(), s))

    def test_a_dead_app_is_one_that_nobody_is_called(self) -> None:
        with tempfile.TemporaryDirectory() as top:
            s = self.session(d := top + "/launch/r/a")
            Path(d, "frames/client-pid.txt").write_text(f"{os.getpid()}\n")
            with mock.patch.object(FRU, "process_of", return_value=None):
                # a process of this machine that has the number is another one: it says nothing
                self.assertIsNone(FRU.dead_app_pid(s))
                s["app_exit"] = {"pid": os.getpid(), "verified": True}
                self.assertEqual(FRU.dead_app_pid(s), os.getpid())
            me = os.getpid()
            with mock.patch.object(FRU, "process_of", return_value=me) as asked:
                self.assertIsNone(FRU.dead_app_pid(s), "it runs")
                # one that has ended is on no cgroup's list until its parent took it in
                asked.assert_called_with(s, me, ended=True)

    def test_the_runner_is_asked_to_end_by_its_own_number(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            Path(d, "runner.pid").write_text("7")
            with (
                mock.patch.object(FUN, "cgroup", return_value=Path(d)) as asked,
                mock.patch.object(FUN, "named", return_value=None) as named,
                mock.patch.object(FUN.signal, "pidfd_send_signal") as sent,
            ):
                self.assertFalse(FUN.end_runner(UNIT, d, "down"))
                named.assert_called_once_with(Path(d), 7)
                sent.assert_not_called()
                Path(d, "ended").touch()
                # somebody else has the number by the time it is held
                named.side_effect = [os.getpid(), None]
                self.assertFalse(FUN.end_runner(UNIT, d, "down"))
                sent.assert_not_called()
                named.side_effect, named.return_value = None, os.getpid()
                asked.reset_mock()
                self.assertTrue(FUN.end_runner(UNIT, d, "down"))
                self.assertEqual(sent.call_args.args[1], signal.SIGTERM)
                # systemd is asked once, as before a device could number its own
                asked.assert_called_once_with(UNIT)
            self.assertEqual(Path(d, "ending").read_text(), "down")


class ReadersOutside(unittest.TestCase):
    """what the device wrote down is asked for by numbered_here before /proc is"""

    WALLED = {"variant": "ownlocalhost"}  # noqa: RUF012

    def test_an_ordinary_devices_number_is_the_machines(self) -> None:
        with mock.patch.object(FRU, "process_of", side_effect=AssertionError):
            self.assertEqual(FRU.numbered_here({"variant": "webkit"}, 7), 7)
        for found, here in ((4321, 4321), (None, 0)):
            with mock.patch.object(FRU, "process_of", return_value=found):
                self.assertEqual(FRU.numbered_here(self.WALLED, 7), here)

    def test_a_test_process_is_followed_by_its_devices_number(self) -> None:
        """the log says pid=2, which is another process of this machine; the test runs until the device has none of that name"""
        log = "linux-display launched actual-child pid=2\nTest Case '-[A testB]' started.\n"
        for session, asked in ((self.WALLED, [4321] * 4), (None, [2])):
            seen: list[int] = []

            def start(pid: int, seen: list[int] = seen) -> str | None:
                seen.append(pid)
                return "77" if pid == 4321 and len(seen) < 4 else None

            clock = iter(range(1000, 9000))
            with (
                self.subTest(session=session),
                tempfile.TemporaryDirectory() as d,
                mock.patch.object(XT, "logs", return_value=log),
                mock.patch.object(XT, "_proc_start", start),
                mock.patch.object(XT, "time") as time_,
                mock.patch.object(FRU, "process_of", return_value=4321),
            ):
                time_.time.side_effect = lambda clock=clock: float(next(clock))
                stop = XT.watch(d, lambda: True, 9000, 0, 0, session=session)
            self.assertEqual(stop, "exit")
            self.assertEqual(seen[: len(asked)], asked)
            self.assertEqual(set(seen), set(asked))

    def test_the_display_service_is_asked_by_its_devices_number(self) -> None:
        with tempfile.TemporaryDirectory() as top:
            fr = Path(top, "launch/r/a/frames")
            fr.mkdir(parents=True)
            (fr / "app-only.ready").write_text(json.dumps({"provider_pid": 7}))
            host = mock.Mock()
            with (
                mock.patch.object(FRU, "process_of", return_value=os.getpid()) as asked,
                mock.patch.object(app_only.os, "listdir", return_value=[""] * 10**7),
            ):
                why = app_only.why_not(host, self.WALLED, argparse.Namespace(), fr, 5)
            asked.assert_called_once_with(self.WALLED, 7)
            self.assertRegex(why or "", r"the display service holds 10000000 of its")


class NumbersThatPeopleSee(unittest.TestCase):
    def test_a_walled_app_is_named_in_both_numberings(self) -> None:
        for variant, more in (
            ("ownlocalhost", {"app_pid_on_this_machine": 4321}),
            ("webkit", {}),
        ):
            host = mock.MagicMock()
            up = {"frames": "/f", "ready_at": 1, "state": "ready"}
            host.read_session.return_value = up | {"variant": variant}
            host.app_pid.return_value = 7
            host.app_process.return_value = 4321
            host.RECIPE.read_text.return_value = "{}"
            host._record_clock.return_value = ("unknown", None)
            got = status.extras(host)
            pids = {k: v for k, v in got.items() if k.startswith("app_pid")}
            self.assertEqual(pids, {"app_pid": 7} | more)

    def test_a_wait_holds_the_process_of_this_machine(self) -> None:
        """`wait --for device-gone` takes a pidfd of the number it is told"""
        host = mock.MagicMock()
        host.read_session.return_value = {"frames": "/f", "variant": "ownlocalhost"}
        host.app_pid.return_value, host.app_process.return_value = 7, 4321
        got = host_reads.state("state.app-pid", {}, host)
        self.assertEqual(got, {"app_pid": 4321})
        host.supervisor_alive.return_value = False
        got = host_reads.state("state.app-pid", {}, host)
        self.assertEqual(got, {"app_pid": None})


class ReadersInTheCore(unittest.TestCase):
    """each place of the core that opens /proc for the app, or asks whether it is gone, means the device's process"""

    NOBODY = 5_000_000  # above every process number of Linux

    def session(self, d: str, number: int, variant: str = "ownlocalhost") -> dict:
        frames = Path(d, "launch/r/a/frames")
        frames.mkdir(parents=True, exist_ok=True)
        (frames / "client-pid.txt").write_text(f"{number}\n")
        return {"id": "a", "frames": str(frames), "variant": variant}

    def test_the_app_is_there_when_its_device_has_it(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            s = self.session(d, self.NOBODY)
            with mock.patch.object(FRU, "process_of", return_value=4321):
                self.assertEqual((F.app_pid(s), F.app_process(s)), (self.NOBODY, 4321))
            with mock.patch.object(FRU, "process_of", return_value=None):
                self.assertEqual((F.app_pid(s), F.app_process(s)), (None, None))
            s = self.session(d, os.getpid(), "webkit")
            with (
                mock.patch.object(FRU, "below_session", return_value=True),
                mock.patch.object(FRU, "process_of", side_effect=AssertionError),
            ):
                self.assertEqual({F.app_pid(s), F.app_process(s)}, {os.getpid()})

    def test_its_waits_for_a_cpu_are_read_from_that_process(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            s = self.session(d, self.NOBODY)
            ports = F._AckPorts(s, [], mock.Mock(), sensitive=False)
            with (
                mock.patch.object(FRU, "process_of", return_value=os.getpid()),
                mock.patch.object(F, "_main_thread_wait", return_value=None) as wait,
            ):
                self.assertIsNone(ports.starved())
                wait.assert_called_once_with(os.getpid())
            with (
                mock.patch.object(F, "app_process", return_value=None) as asked,
                mock.patch.object(F, "app_pid", side_effect=AssertionError),
            ):
                self.assertIsNone(F._app_cpu_wait(s))
            asked.assert_called_once_with(s)

    def test_how_it_ended_is_asked_of_its_device(self) -> None:
        s = {"variant": "ownlocalhost"}
        for of, reaped in ((None, True), (4321, False)):
            with (
                mock.patch.object(FRU, "process_of", return_value=of) as asked,
                mock.patch.object(FRU, "app_exit", return_value={}) as read,
            ):
                F._how_app_ended(s, os.getpid(), None)
            asked.assert_called_once_with(s, os.getpid(), ended=True)
            self.assertIs(read.call_args.kwargs["reaped_before"], reaped)

    def test_every_look_at_its_end_names_the_device(self) -> None:
        """pid_reaped without the session asks this machine about the number, which is another program's there"""
        for file in ("frostline_core.py", "frostline_commands/lifecycle.py"):
            for call in re.findall(
                r"FRU\.pid_reaped\((?:[^()]|\([^()]*\))*\)",
                Path(TOOLS, file).read_text(),
            ):
                self.assertRegex(call, r", (s|current)\)$", file)

    def test_the_parked_supervisor_is_told_whose_numbers_they_are(self) -> None:
        park = Path(TOOLS, "frostline_core.py").read_text()
        park = park[park.index("def _park_supervisor(") :]
        self.assertIn("'own_numbers': FRU.walled(s)", park[:9000])

    def test_an_app_that_was_bound_is_asked_for_twice(self) -> None:
        """the number can be somebody else's between the look and the pidfd"""
        core = Path(TOOLS, "frostline_core.py").read_text()
        bind = core[core.index("    def _bind_app_pfd(") :][:1600]
        self.assertIn("here = FRU.process_of(s, pid) if pid > 1", bind)
        opened = bind.index("fd = os.pidfd_open(here)")
        self.assertIn("FRU.process_of(s, pid) != here", bind[opened:])


class ToolInTheTree(unittest.TestCase):
    def test_a_handed_record_counts_in_a_walled_tree_only(self) -> None:
        up = {"state": "ready", "variant": "ownlocalhost"}
        for alive, variant, inside, good in (
            (False, "ownlocalhost", True, True),
            (False, "ownlocalhost", False, False),  # out here its supervisor is asked
            (False, "", True, False),
            (True, "", False, True),
        ):
            fl = SimpleNamespace(supervisor_alive=lambda s, a=alive: a, DEVICE="d")
            s = dict(up, variant=variant)
            with (
                self.subTest(alive=alive, variant=variant, inside=inside),
                mock.patch.object(NG, "inside", return_value=inside),
            ):
                if good:
                    self.assertIs(FE.ready_session(s, fl), s)
                else:
                    with self.assertRaisesRegex(FE.ExecError, "no device is up"):
                        FE.ready_session(s, fl)
        with (
            mock.patch.object(NG, "inside", return_value=True),
            self.assertRaisesRegex(FE.ExecError, "not ready"),
        ):
            fl = SimpleNamespace(supervisor_alive=lambda s: False, DEVICE="d")
            FE.ready_session(dict(up, state="relaunching"), fl)


class RunnersOwnUnit(unittest.TestCase):
    def test_processes_outside_the_device_are_no_members(self) -> None:
        """The kernel lists a process that the reader's numbering does not have as 0: the unit's supervisor, for a walled device's runner"""
        script = (
            "import io, os, runpy, sys\n"
            "R = runpy.run_path(sys.argv[1], run_name='read')\n"
            "try:\n"
            "    print(sorted(R['relaunch_unit_members'](io.StringIO(sys.argv[2] % os.getpid()))) == [7, os.getpid()])\n"
            "except ValueError:\n"
            "    print('refused')\n"
        )
        runner = TOOLS.parents[2] / "runtime/app-runner/run.py"
        for listed, guard, want in (
            ("0\n0\n7\n%d\n", "1", "True"),
            ("7\n%d\n", "1", "True"),
            (
                "0\n7\n%d\n",
                "",
                "refused",
            ),  # no device's tree: the list is not this unit's
            ("0\n-1\n7\n%d\n", "1", "refused"),
            ("0\n7\n1%d\n", "1", "refused"),
        ):
            p = subprocess.run(
                [sys.executable, "-B", "-c", script, str(runner), listed],
                capture_output=True,
                text=True,
                env=dict(os.environ, FROSTLINE_NSGUARD=guard),
            )
            self.assertEqual(p.stdout.strip(), want, (listed, guard, p.stderr[-500:]))


if __name__ == "__main__":
    unittest.main()
