"""What frostline_launch.py's stand-ins do while the process they stand for runs, held against real processes: `supervise` (a device
unit's first process) and `tree` (the supervisor's child), waiting in Python and in the kit's Go helper. The namespace service is
played here; its real side is test_nsd.py."""

import contextlib
import hashlib
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(TOOLS))
import frostline_launch as L  # noqa: E402
import frostline_nsproto as proto  # noqa: E402
import frostline_resident as FR  # noqa: E402
import frostline_tree as tree  # noqa: E402
from test_resident_worker import COMM, comm, worker_binary  # noqa: E402

START = """
import sys
sys.path.insert(0, sys.argv[1])
import frostline_nsproto as proto
proto.SOCKET = sys.argv[2]
import frostline_launch
sys.exit(frostline_launch.main(sys.argv[3:]))
"""
# the same, where a stop signal always comes to Python too late to end its wait: another thread takes it
LATE = """
import select, signal, threading
threading.Thread(target=threading.Event().wait, daemon=True).start()
wait = select.select
def late(*watched):
    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGTERM})
    print("waits", flush=True)
    return wait(*watched)
select.select = late
"""
OPS = {
    "supervise": ["supervise", "--", "host"],
    "tree": ["tree", "--env", "A=b", "--", "/worker.py"],
}


def wait_for(ready: Callable[[], bool], seconds: float = 20) -> bool:
    end = time.monotonic() + seconds
    while not ready():
        if time.monotonic() > end:
            return False
        time.sleep(0.01)
    return True


def blocked(pid: int) -> int:
    """the signals whose default action does not end PID at once: blocked, or caught"""
    masks = dict(
        line.split(":\t")
        for line in Path(f"/proc/{pid}/status").read_text().splitlines()
        if line.startswith(("SigBlk", "SigCgt"))
    )
    return int(masks["SigBlk"], 16) | int(masks["SigCgt"], 16)


def children(pid: int) -> list[int]:
    tasks = Path(f"/proc/{pid}/task")
    return [
        int(c) for t in tasks.iterdir() for c in (t / "children").read_text().split()
    ]


class StandIns(unittest.TestCase):
    def kit(self) -> None:
        """what the launcher finds beside itself"""

    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp(prefix="fl-standin-"))
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.tools = self.dir / "stack/tools"
        self.tools.mkdir(parents=True)
        for name in ("launch", "nsproto", "unit", "resident"):
            shutil.copy2(TOOLS / f"frostline_{name}.py", self.tools)
        self.kit()
        self.listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.addCleanup(self.listener.close)
        self.listener.settimeout(30)
        self.listener.bind(str(self.dir / "nsd.sock"))
        self.listener.listen(4)

    def command(self, start: str) -> list[str]:
        """the stand-in's program and what comes before its own arguments"""
        return [
            sys.executable,
            "-c",
            start,
            str(self.tools),
            str(self.dir / "nsd.sock"),
        ]

    def ask(
        self, op: str, start: str = START
    ) -> tuple[subprocess.Popen[bytes], socket.socket]:
        """a stand-in of its own process that has sent its request, and the service's end of the connection"""
        p = subprocess.Popen(
            self.command(start) + OPS[op],
            cwd=self.dir,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.addCleanup(p.communicate)
        self.addCleanup(p.kill)
        conn, _ = self.listener.accept()
        self.addCleanup(conn.close)
        conn.settimeout(20)
        request, fds = proto.recv_frame(conn, want_fds=True, spawn=True)
        for fd in fds:
            os.close(fd)
        self.assertEqual((request["kind"], len(fds)), (op, 3))
        return p, conn

    def started(self, op: str) -> tuple[subprocess.Popen[bytes], socket.socket]:
        """the same, once its process runs and it listens for signals"""
        p, conn = self.ask(op)
        proto.send_frame(conn, {"ok": True, "pid": 1})
        mask = sum(1 << (sig - 1) for sig in L.FORWARD)
        self.assertTrue(wait_for(lambda: blocked(p.pid) & mask == mask))
        self.assertTrue(wait_for(lambda: self.waits(p.pid)))
        return p, conn

    def waits(self, pid: int) -> bool:
        return comm(pid) != COMM

    def end(self, p: subprocess.Popen[bytes]) -> tuple[int, str]:
        _, err = p.communicate(timeout=20)
        return p.returncode, err.decode()

    def test_it_hides_itself_only_once_systemd_has_taken_it(self) -> None:
        """a user manager that finds its main process hidden (/proc with hidepid) takes it for dead and kills the unit"""
        manager = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.addCleanup(manager.close)
        manager.settimeout(20)
        manager.bind(str(self.dir / "notify"))
        p = subprocess.Popen(
            self.command(START) + OPS["supervise"],
            cwd=self.dir,
            env={**os.environ, "NOTIFY_SOCKET": str(self.dir / "notify")},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)

        def shown() -> (
            bool
        ):  # what hidepid goes by: a hidden process's files are root's
            return os.stat(f"/proc/{p.pid}/environ").st_uid == os.getuid()

        self.assertEqual(manager.recv(64), b"READY=1")
        message, fds, _, _ = socket.recv_fds(manager, 64, 4)
        self.assertEqual((message, len(fds)), (b"BARRIER=1", 1))
        self.listener.settimeout(0.3)
        with self.assertRaises(TimeoutError):  # it has asked the service for nothing
            self.listener.accept()
        self.assertTrue(shown())
        os.close(fds[0])
        self.listener.settimeout(20)
        conn, _ = self.listener.accept()
        self.addCleanup(conn.close)
        conn.settimeout(20)
        request, fds = proto.recv_frame(conn, want_fds=True, spawn=True)
        for fd in fds:
            os.close(fd)
        self.assertFalse(shown())
        self.assertNotIn("NOTIFY_SOCKET", request["env"])

    def test_every_stop_signal_goes_on_and_ends_nothing_here(self) -> None:
        for op in OPS:
            p, conn = self.started(op)
            for sig in L.FORWARD:
                with self.subTest(op=op, sig=sig):
                    p.send_signal(sig)
                    self.assertEqual(proto.recv_frame(conn)[0], {"signal": int(sig)})
            self.assertIsNone(p.poll())
            proto.send_frame(conn, {"exit": 0})
            self.assertEqual(self.end(p), (0, ""))

    def test_it_ends_as_the_process_did(self) -> None:
        ends: list[tuple[dict[str, Any], int]] = [
            ({"exit": 0}, 0),
            ({"exit": 7}, 7),
            ({"exit": 125}, 125),
            *(
                ({"signal": int(sig)}, -sig)
                for sig in (
                    signal.SIGTERM,
                    signal.SIGKILL,
                    signal.SIGINT,
                    signal.SIGHUP,
                    signal.SIGSEGV,
                    signal.SIGABRT,
                    signal.SIGXCPU,
                )
            ),
            ({}, 2),
            ({"exit": "no number"}, 2),
        ]
        for op in OPS:
            for message, status in ends:
                with self.subTest(op=op, message=message):
                    p, conn = self.started(op)
                    proto.send_frame(conn, message)
                    self.assertEqual(self.end(p), (status, ""))

    def test_a_service_that_goes_away_is_said(self) -> None:
        for op in OPS:
            for last in (b"", b"\0\0", b"\0\0\0\2[]", b"\xff\xff\xff\xff"):
                with self.subTest(op=op, last=last):
                    p, conn = self.started(op)
                    conn.sendall(last)
                    conn.close()
                    self.assertEqual(
                        self.end(p),
                        (
                            2,
                            "frostline-launch: refused: the namespace service closed the connection\n",
                        ),
                    )

    def test_a_message_of_a_size_that_cannot_be_is_not_waited_for(self) -> None:
        for op in OPS:
            with self.subTest(op=op):
                p, conn = self.started(op)
                conn.sendall(b"\x7f\xff\xff\xff{")  # and the connection stays open
                self.assertEqual(self.end(p)[0], 2)

    def test_a_signal_while_the_answer_is_on_its_way_is_not_lost(self) -> None:
        """it goes on, or this process ends by it: the service then ends the process it stands for"""
        for op in OPS:
            for i in range(20):
                p, conn = self.ask(op)
                proto.send_frame(conn, {"ok": True, "pid": 1})
                time.sleep(i / 1000)
                p.send_signal(signal.SIGTERM)
                with self.subTest(op=op, after_ms=i):
                    try:
                        self.assertEqual(
                            proto.recv_frame(conn)[0], {"signal": int(signal.SIGTERM)}
                        )
                        proto.send_frame(conn, {"signal": int(signal.SIGTERM)})
                    except (EOFError, ConnectionResetError):
                        pass
                    self.assertEqual(self.end(p), (-signal.SIGTERM, ""))

    def test_its_end_closes_the_connection(self) -> None:
        """the connection is the handle: closed, the service ends the process"""
        for op in OPS:
            p, conn = self.started(op)
            p.kill()
            with self.assertRaises(EOFError):
                proto.recv_frame(conn)

    def test_no_other_process_of_the_account_reads_it(self) -> None:
        """it is in the device's group but not in its namespaces"""
        if os.geteuid() == 0:
            self.skipTest("root reads every process")
        for op in OPS:
            p, _ = self.started(op)
            with self.subTest(op=op), self.assertRaises(PermissionError):
                os.readlink(f"/proc/{p.pid}/root")

    def test_it_waits_without_waking(self) -> None:
        for op in OPS:
            p, _ = self.started(op)

            def switches(pid: int = p.pid) -> int:
                return sum(
                    int(line.split()[1])
                    for task in Path(f"/proc/{pid}/task").iterdir()
                    for line in (task / "status").read_text().splitlines()
                    if line.startswith("voluntary_ctxt")
                )

            time.sleep(0.5)
            before = switches()
            time.sleep(1)
            with self.subTest(op=op):
                self.assertLess(switches() - before, 3)


class InPython(StandIns):
    """a kit without the helper"""

    def test_another_helper_than_the_kits_or_one_this_box_does_not_run(self) -> None:
        helper = self.tools / FR.NAME
        helper.write_bytes(b"\x7fELF" + bytes(60))
        helper.chmod(0o755)
        for pin in ("0" * 64, hashlib.sha256(helper.read_bytes()).hexdigest()):
            helper.with_name(FR.NAME + ".sha256").write_text(pin + "\n")
            p, conn = self.started("supervise")
            p.terminate()
            self.assertEqual(proto.recv_frame(conn)[0], {"signal": int(signal.SIGTERM)})
            proto.send_frame(conn, {"exit": 3})
            self.assertEqual(self.end(p), (3, ""))

    def test_a_signal_just_before_the_wait_is_not_lost(self) -> None:
        for op in OPS:
            p, conn = self.ask(op, LATE + START)
            with p.stdout or contextlib.nullcontext() as out, self.subTest(op=op):
                proto.send_frame(conn, {"ok": True, "pid": 1})
                self.assertEqual(out.readline() if out else b"", b"waits\n")
                time.sleep(0.2)  # from its word into the wait
                conn.settimeout(5)
                p.send_signal(signal.SIGTERM)
                self.assertEqual(
                    proto.recv_frame(conn)[0], {"signal": int(signal.SIGTERM)}
                )


@unittest.skipIf(shutil.which("go") is None, "no Go here")
class InTheHelper(StandIns):
    def kit(self) -> None:
        for name in (FR.NAME, FR.NAME + ".sha256"):
            shutil.copy2(worker_binary().with_name(name), self.tools)

    def waits(self, pid: int) -> bool:
        return comm(pid) == COMM


# what a kit's Python program is here: it says that it was started, and with what
PYTHON = """#!/usr/bin/python3 -IB
import json, os, sys
print(json.dumps([os.path.basename(sys.argv[0]), *sys.argv[1:]]))
sys.exit(9)
"""


@unittest.skipIf(shutil.which("go") is None, "no Go here")
class WithoutAPython(StandIns):
    """the helper asks for the process itself (resident-worker/serviceclient.go)"""

    def kit(self) -> None:
        # names without a folder: each test's own, in which its programs run
        binary = worker_binary(nsdSocket="nsd.sock", accountRecord="userns.json")
        assert binary is not None  # there is a Go here (the class's own condition)
        shutil.copy2(binary, self.tools)
        (self.dir / "userns.json").write_text(json.dumps({"uid": os.getuid()}))
        for name in ("frostline_launch.py", "frostline_mount.py"):
            (self.tools / name).write_text(PYTHON)
            (self.tools / name).chmod(0o755)

    def command(self, start: str) -> list[str]:
        return [str(self.tools / FR.NAME), "launch"]

    def waits(self, pid: int) -> bool:
        status = Path(f"/proc/{pid}/status").read_text()
        # at rest: one thread, before the Go runtime, which has five and more
        return comm(pid) == COMM and "\nThreads:\t1\n" in status

    def run_it(
        self, *args: str | bytes, env: dict[bytes, bytes] | None = None
    ) -> subprocess.Popen[bytes]:
        p = subprocess.Popen(
            [str(self.tools / FR.NAME), *args],
            cwd=self.dir,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.addCleanup(p.communicate)
        self.addCleanup(p.kill)
        return p

    def asked(self) -> tuple[socket.socket, dict[str, Any]]:
        conn, _ = self.listener.accept()
        self.addCleanup(conn.close)
        conn.settimeout(20)
        request, fds = proto.recv_frame(conn, want_fds=True, spawn=True)
        for fd in fds:
            os.close(fd)
        return conn, request

    def python_ran(self, p: subprocess.Popen[bytes], *argv: str) -> None:
        out, err = p.communicate(timeout=20)
        self.assertEqual((p.returncode, err), (9, b""))
        self.assertEqual(json.loads(out), list(argv))

    def nobody_asked(self) -> None:
        self.listener.settimeout(0)
        with self.assertRaises(BlockingIOError):
            self.listener.accept()

    def test_it_asks_for_what_the_python_asks_for(self) -> None:
        for args in (
            OPS["supervise"],
            [
                "supervise",
                *("--cwd", "/c", "--stdout", "/o", "--stderr", "/e"),
                *("--device", "one", "--reserve", "123:uncached"),
                *("--grant", '[["a",["b"]]]', "--", "/s", "/p", "-", "x<&>y", "tree"),
            ],
            ["supervise", "--reserve", "5", "--", "a"],
            OPS["tree"],
            [
                *("tree", "--own-localhost", "--env", "A=b=c", "--env", "B="),
                *("--", "/worker.py", "--env", "C=d", "\u00fc \U0001f600"),
            ],
        ):
            said = []
            for run in (
                self.command(""),
                [
                    sys.executable,
                    "-c",
                    START,
                    str(TOOLS),
                    str(self.dir / "nsd.sock"),
                ],
            ):
                p = subprocess.Popen(
                    run + args,
                    cwd=self.dir,
                    env={
                        "PATH": os.environ["PATH"],
                        "NAME": "\u00fc=1",
                        "LANG": "C.UTF-8",
                    },
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.PIPE,
                )
                self.addCleanup(p.communicate)
                self.addCleanup(p.kill)
                conn, request = self.asked()
                self.assertIn(
                    request.pop("kit"), (str(self.dir), str(TOOLS.parents[1]))
                )
                request["env"].pop("LC_CTYPE", None)  # a Python's own
                said.append(request)
                p.kill()  # before the connection ends, which it would have something to say to
                p.wait()
                conn.close()
            with self.subTest(args=args):
                self.assertEqual(said[0], said[1])

    def test_a_refusal_is_the_pythons_to_say(self) -> None:
        for op, args in OPS.items():
            for answer in (
                {"ok": False, "err": "no slot", "code": "slots"},
                {"ok": True, "queued": {"position": 1}},
                None,
            ):
                with self.subTest(op=op, answer=answer):
                    p = self.run_it("launch", *args)
                    conn, _ = self.asked()
                    if answer is not None:
                        proto.send_frame(conn, answer)
                    conn.close()
                    self.python_ran(p, "frostline_launch.py", *args)

    def test_what_is_not_a_plain_start_is_the_pythons(self) -> None:
        for args in (
            ["supervise", "--queue", "60", "--", "host"],
            ["supervise", "--cwd", "relative", "--", "host"],
            ["supervise", "--reserve", "-5", "--", "host"],
            ["supervise", "--what", "x", "--", "host"],
            ["supervise", "host"],
            ["supervise"],
            ["tree", "--env", "=b", "--", "/worker.py"],
            ["tree", "--env", "A", "--", "/worker.py"],
            ["tree", "--"],
        ):
            with self.subTest(args=args):
                self.python_ran(
                    self.run_it("launch", *args), "frostline_launch.py", *args
                )
        self.nobody_asked()

    def test_another_operation_starts_nothing(self) -> None:
        """the supervisor of a device starts this for its tree: no argument makes it another program of the kit"""
        for args in (
            ["enter", "--", "/bin/true"],
            ["core", "--state", "/s", "--", "serve"],
            ["down"],
            ["_refusal", "/c", "", ""],
            ["--", "tree"],
            ["../tree"],
            [],
        ):
            with self.subTest(args=args):
                p = self.run_it("launch", *args)
                out, err = p.communicate(timeout=20)
                self.assertEqual((p.returncode, out), (2, b""))
                self.assertIn(b"usage: ", err)
        self.nobody_asked()

    def test_it_falls_back_to_the_launcher_beside_itself(self) -> None:
        """under another name, from another folder and with another launcher where it is called: the kernel says which program this is"""
        elsewhere = self.dir / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "frostline-resident").symlink_to(self.tools / FR.NAME)
        other = elsewhere / "frostline_launch.py"
        other.write_text("#!/bin/sh\necho another\n")
        other.chmod(0o755)
        p = subprocess.Popen(
            ["./frostline-resident", "launch", "tree", "--"],
            cwd=elsewhere,
            env={"PATH": str(elsewhere)},
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.addCleanup(p.communicate)
        self.addCleanup(p.kill)
        self.python_ran(p, "frostline_launch.py", "tree", "--")

    def test_bytes_that_are_no_utf_8_go_through_python(self) -> None:
        env = {b"PATH": os.fsencode(os.environ["PATH"]), b"NAME": b"\xff"}
        self.python_ran(
            self.run_it("launch", *OPS["tree"], env=env),
            "frostline_launch.py",
            *OPS["tree"],
        )
        self.nobody_asked()

    def test_a_service_that_is_not_there(self) -> None:
        self.listener.close()
        (self.dir / "nsd.sock").unlink()
        self.python_ran(
            self.run_it("launch", *OPS["tree"]), "frostline_launch.py", *OPS["tree"]
        )
        self.python_ran(
            self.run_it("mount", "umount", "/x"), "frostline_mount.py", "umount", "/x"
        )

    def test_a_long_request_and_one_that_is_too_long(self) -> None:
        env = {b"A%d" % i: b"x" * 1000 for i in range(200)}
        p = self.run_it("launch", *OPS["tree"], env=env)
        conn, request = self.asked()
        self.assertEqual(len(request["env"]), 200)
        proto.send_frame(conn, {"ok": True, "pid": 1})
        proto.send_frame(conn, {"exit": 4})
        self.assertEqual(p.wait(timeout=20), 4)
        env = {b"A%d" % i: b"x" * 1000 for i in range(300)}
        self.python_ran(
            self.run_it("launch", *OPS["tree"], env=env),
            "frostline_launch.py",
            *OPS["tree"],
        )
        self.nobody_asked()

    def test_a_mount(self) -> None:
        for answer, code, said in (
            ({"ok": True, "rc": 0, "err": ""}, 0, b""),
            ({"ok": True, "rc": 32, "err": "no room"}, 32, b"no room\n"),
            ({"ok": True, "rc": 2, "err": "refused\n"}, 2, b"refused\n"),
        ):
            with self.subTest(answer=answer):
                p = self.run_it("mount", "tmpfs", "/p", "123")
                conn, request = self.asked()
                self.assertEqual(
                    request,
                    {
                        "v": 1,
                        "op": "mount",
                        "argv": ["tmpfs", "/p", "123"],
                        "kit": str(self.dir),
                    },
                )
                proto.send_frame(conn, answer)
                _, err = p.communicate(timeout=20)
                self.assertEqual((p.returncode, err), (code, said))

    def test_a_mount_that_is_refused_or_asked_for_outside(self) -> None:
        p = self.run_it("mount", "umount", "/x")
        conn, _ = self.asked()
        proto.send_frame(conn, {"ok": False, "err": "no"})
        self.python_ran(p, "frostline_mount.py", "umount", "/x")
        for record in (json.dumps({"uid": os.getuid() + 1}), "{}", "[", ""):
            (self.dir / "userns.json").write_text(record)
            self.python_ran(
                self.run_it("mount", "umount", "/x"),
                "frostline_mount.py",
                "umount",
                "/x",
            )
        self.nobody_asked()

    def test_a_view(self) -> None:
        python = [sys.executable, str(TOOLS / "frostline_tree.py")]
        ask = ["view", "mount", "--bind", "-o", "ro", "/a", "/b"]
        for answer in (
            b'[0, ""]',
            b'[32, "no room"]',
            b"{",
            b"[1]",
            b"",
        ):
            said = []
            for run in ([str(self.tools / FR.NAME)], python):
                ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
                with ours:
                    with theirs:
                        p = subprocess.Popen(
                            run + ask,
                            stdin=theirs.fileno(),
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,
                        )
                    ours.settimeout(20)
                    self.assertEqual(json.loads(ours.recv(4096)), ask[1:])
                    if answer:
                        ours.sendall(answer)
                out, err = p.communicate(timeout=20)
                said.append(
                    (
                        p.returncode,
                        out,
                        err
                        if answer[-1:] == b"]" and b"," in answer or not answer
                        else bool(err),
                    )
                )
            with self.subTest(answer=answer):
                if answer == b"[1]":  # Python ends with its traceback's 1 here
                    self.assertEqual(said[0][0], 125)
                else:
                    self.assertEqual(said[0], said[1])


# it writes past Python's buffer: the stop can come before the write of 'up' has returned, and a print inside a print is an error
WORKER = """
import os, signal, sys, time
def stop(*_):
    os.write(1, b'told\\n')
    if sys.argv[1] == 'ends':
        sys.exit(0)
signal.signal(signal.SIGTERM, stop)
os.write(1, b'up\\n')
while True:
    time.sleep(60)
"""


class Tree(unittest.TestCase):
    """frostline_tree.py tree, the process inside the device's namespaces, waiting for its worker and for test requests"""

    def kit(self) -> None:
        """what the tree finds beside itself"""

    def waits(self, pid: int) -> bool:
        return comm(pid) != COMM

    def setUp(self) -> None:
        self.tools = Path(tempfile.mkdtemp(prefix="fl-tree-"))
        self.addCleanup(shutil.rmtree, self.tools, True)
        for name in ("tree", "resident"):
            shutil.copy2(TOOLS / f"frostline_{name}.py", self.tools)
        self.kit()

    def start(self, how: str) -> tuple[subprocess.Popen[str], socket.socket]:
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(ours.close)
        script = [sys.executable, "-B", str(self.tools / "frostline_tree.py"), "tree"]
        p = subprocess.Popen(
            [*script, sys.executable, "-c", WORKER, how],
            stdin=theirs.fileno(),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=dict(os.environ, FROSTLINE_NSGUARD="1"),
            start_new_session=True,
        )
        self.addCleanup(p.communicate)
        self.addCleanup(self.kill_all, p.pid)
        with theirs, open(os.devnull, "rb") as view:
            self.channel = os.fstat(theirs.fileno()).st_ino
            tree.packet(ours, "view", [view.fileno()])
        assert p.stdout is not None
        self.assertEqual(p.stdout.readline(), "up\n")
        self.assertTrue(wait_for(lambda: self.waits(p.pid)))
        return p, ours

    @staticmethod
    def kill_all(group: int) -> None:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(group, signal.SIGKILL)

    def test_without_its_supervisor_it_tells_the_worker_and_waits_for_it(self) -> None:
        p, channel = self.start("ends")
        channel.close()
        self.assertEqual(
            (*p.communicate(timeout=20), p.returncode),
            ("told\n", "frostline launch: launch channel closed\n", 125),
        )

    def test_a_worker_that_does_not_end_is_left_to_the_service(self) -> None:
        p, channel = self.start("stays")
        channel.close()
        begun = time.monotonic()
        self.assertEqual(p.wait(20), 1)
        self.assertGreater(time.monotonic() - begun, 4.5)

    def test_many_requests_leave_nothing_behind(self) -> None:
        p, channel = self.start("ends")
        for _ in range(30):
            ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
            with ours, theirs:
                ours.settimeout(20)
                tree.packet(channel, "test", [theirs.fileno()])
                ours.send(b"[]")
                self.assertEqual(json.loads(ours.recv(4096))[0], 125)
        self.assertTrue(wait_for(lambda: len(children(p.pid)) == 1))
        self.assertIsNone(p.poll())

    def test_a_request_never_holds_the_channel(self) -> None:
        """one that did would keep the tree alive for the supervisor after the tree itself is gone"""
        p, channel = self.start("ends")
        ours, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        with ours, theirs:
            tree.packet(channel, "test", [theirs.fileno()])

            def handler() -> int | None:
                """the request's own process, once it is Python's and waits for what the caller wants"""
                for pid in children(p.pid):
                    with contextlib.suppress(OSError):
                        if b"handle-test" in Path(f"/proc/{pid}/cmdline").read_bytes():
                            return pid
                return None

            self.assertTrue(wait_for(lambda: handler() is not None))
            pid = handler()
            held = set()
            for fd in os.listdir(f"/proc/{pid}/fd"):
                # Python may read a module just now, whose file is closed again
                with contextlib.suppress(FileNotFoundError):
                    held.add(os.stat(f"/proc/{pid}/fd/{fd}").st_ino)
            self.assertIn(os.fstat(theirs.fileno()).st_ino, held)
            self.assertNotIn(self.channel, held)

    def test_another_operation_ends_it(self) -> None:
        p, channel = self.start("ends")
        with open(os.devnull, "rb") as null:
            tree.packet(channel, "other", [null.fileno()])
        self.assertEqual(
            (*p.communicate(timeout=20), p.returncode),
            ("told\n", "frostline launch: invalid tree operation\n", 125),
        )

    def test_a_stop_ends_it_at_once(self) -> None:
        for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGUSR1, signal.SIGQUIT):
            with self.subTest(sig=sig):
                p, _ = self.start("stays")
                p.send_signal(sig)
                self.assertEqual(p.wait(20), -sig)


@unittest.skipIf(shutil.which("go") is None, "no Go here")
class TreeInTheHelper(Tree):
    def kit(self) -> None:
        for name in (FR.NAME, FR.NAME + ".sha256"):
            shutil.copy2(worker_binary().with_name(name), self.tools)

    def waits(self, pid: int) -> bool:
        return comm(pid) == COMM and not blocked(pid) & 1 << signal.SIGUSR1 - 1


HOST = """
import os, sys, unittest.mock as mock
from pathlib import Path
sys.path.insert(0, os.environ['TOOLS'])
import frostline_tree as tree
if sys.argv[1] == 'admit':
    os.path.exists('broken') and sys.exit(1)
    sys.exit(tree.main(['admit']))
tree.__file__ = __file__
state = Path(sys.argv[1])
with mock.patch.object(tree, 'only_the_tree_operation', list):
    views = tree.ViewMounts(state, state / 'dn-12345678/p', None)
    code = tree.host(state, state, views, [sys.executable, '-c', sys.argv[2]])
tree.exit_with_status(code)
"""
CHILD = """
import os, socket, time
with socket.socket(fileno=0) as channel:
    os.close(socket.recv_fds(channel, 99, 1)[1][0])   # the runner has made its mounts
    print('up', flush=True)
    while not os.path.exists('end'):
        time.sleep(.02)
os._exit(9)
"""


class Host(unittest.TestCase):
    """frostline_tree.py host, the device's supervisor, once the runner has closed the view channel"""

    def kit(self) -> None:
        """what the supervisor finds beside itself"""

    def waits(self, pid: int) -> bool:
        return comm(pid) != COMM

    def setUp(self) -> None:
        self.state = Path(tempfile.mkdtemp(prefix="fl-host-"))
        self.addCleanup(shutil.rmtree, self.state, True)
        self.tools = self.state / "tools"
        self.tools.mkdir()
        for name in ("tree", "resident"):
            shutil.copy2(TOOLS / f"frostline_{name}.py", self.tools)
        self.kit()
        (self.state / "host.py").write_text(HOST)
        self.p = subprocess.Popen(
            [sys.executable, "-B", "host.py", str(self.state), CHILD],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=self.state,
            env=dict(os.environ, TOOLS=str(self.tools)),
            start_new_session=True,
        )
        self.addCleanup(self.p.communicate)
        self.addCleanup(Tree.kill_all, self.p.pid)
        assert self.p.stdout is not None
        self.assertEqual(self.p.stdout.readline(), "up\n")
        self.assertTrue(wait_for(lambda: self.waits(self.p.pid)))

    def call(self, again: int = 4) -> str:
        """what a caller that is no core hears. It is refused by who it is, so the answer can come before its request is sent (then the
        send breaks), and a request that comes between the last look for one and the close takes the answer with it (then it asks again)"""
        try:
            with tree.endpoint(self.state, self.state) as conn:
                conn.settimeout(20)
                with contextlib.suppress(BrokenPipeError):
                    conn.send(b"{}")
                return conn.recv(4096).decode()
        except ConnectionResetError:
            if not again:
                raise
        return self.call(again - 1)

    def test_a_caller_that_is_not_the_core_is_told_why(self) -> None:
        for _ in range(3):
            code, why = json.loads(self.call())
            self.assertEqual(code, 125)
            self.assertRegex(why, "^headless refused: the account's core cannot be")
        self.assertTrue(wait_for(lambda: len(children(self.p.pid)) == 1))

    def test_it_ends_as_its_child_and_takes_its_door_away(self) -> None:
        door = self.state / "control-socket"
        self.assertEqual(len(list(door.iterdir())), 1)
        (self.state / "end").touch()
        self.assertEqual(
            (*self.p.communicate(timeout=20), self.p.returncode), ("", "", 9)
        )
        self.assertEqual(list(door.iterdir()), [])

    def test_an_interrupt_takes_the_door_away_too(self) -> None:
        os.kill(self.p.pid, signal.SIGINT)
        self.assertEqual(self.p.wait(20), -signal.SIGINT)
        self.assertEqual(list((self.state / "control-socket").iterdir()), [])


@unittest.skipIf(shutil.which("go") is None, "no Go here")
class HostInTheHelper(Host):
    def kit(self) -> None:
        for name in (FR.NAME, FR.NAME + ".sha256"):
            shutil.copy2(worker_binary().with_name(name), self.tools)

    def waits(self, pid: int) -> bool:
        return comm(pid) == COMM

    def test_a_caller_nobody_could_judge_is_let_go(self) -> None:
        (self.state / "broken").touch()
        with self.assertRaises(ConnectionResetError):
            self.call()
        (self.state / "broken").unlink()
        self.assertIn("headless refused", self.call())


del StandIns  # its tests run in the two below it


if __name__ == "__main__":
    unittest.main()
