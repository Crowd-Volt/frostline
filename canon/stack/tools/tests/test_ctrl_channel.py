"""The core's control channel to a supervisor (root ruling 12-07 on #2134 rows 3-5; frostline_guard, resident-worker
ctrlserver.go, go/adapters/ctrlchan).

The core gives each process it runs a return socket; a core step that starts a supervisor makes an AF_UNIX SOCK_SEQPACKET
pair, the supervisor gets one end at spawn and the core the other, named by the supervisor's pid and pidfs inode. Every end
is close-on-exec everywhere but across the one spawn it is passed by: no other process ever holds one. These tests run real
processes: a "step" with the core's return socket, the supervisor it starts, and a grandchild the supervisor starts with
close_fds=False (the worst a careless spawn could do)."""

import argparse
import array
import contextlib
import fcntl
import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
from pathlib import Path
from unittest import mock

import frostline_guard as G
import frostline_sessions as SS
from frostline_commands import up_effects

TOOLS = Path(G.__file__).resolve().parent

# in a supervisor's place: it has started a child, which holds what it was given, and waits
WITH_A_CHILD = """import subprocess, sys, time
child = subprocess.Popen(["sleep", "60"], close_fds=False)
open(sys.argv[1], "w").close()
time.sleep(60)"""

SOCKETS = """
def sockets():
    out = {}
    for name in os.listdir('/proc/self/fd'):
        if int(name) <= 2:   # stdio: whatever the test runner's are
            continue
        try:
            target = os.readlink('/proc/self/fd/' + name)
        except OSError:
            continue
        if target.startswith('socket:'):
            out[int(name)] = target
    return out
"""

SUPERVISOR = (
    f"SOCKETS = {SOCKETS!r}\n"
    + textwrap.dedent("""
    import fcntl, json, os, subprocess, sys
    sys.path.insert(0, sys.argv[1])
    import frostline_guard as G
    G.enter_process()
""")
    + SOCKETS
    + textwrap.dedent("""
    fd = G.channel_fd()
    report = {'channel': fd, 'env': os.environ.get(G.CTRL_ENV), 'sockets': sorted(sockets()),
              'cloexec': bool(fcntl.fcntl(fd, fcntl.F_GETFD) & fcntl.FD_CLOEXEC) if fd is not None else None}
    if fd is not None:
        os.write(fd, b'U')
    listing = SOCKETS + 'print(sorted(sockets()))'
    child = subprocess.run([sys.executable, '-c', 'import os' + chr(10) + listing],
                           close_fds=False, capture_output=True, text=True, check=True)
    report['grandchild_sockets'] = json.loads(child.stdout)
    with open(sys.argv[2], 'w') as fh:
        json.dump(report, fh)
""")
)

STEP = (
    textwrap.dedent("""
    import json, os, subprocess, sys
    sys.path.insert(0, sys.argv[1])
    import frostline_guard as G
    import frostline_sessions as SS
    G.enter_process()
""")
    + SOCKETS
    + textwrap.dedent("""
    pair = G.new_channel()
    env = dict(os.environ)
    fds = G.supervisor_spawn(pair, env)
    p = subprocess.Popen([sys.executable, sys.argv[3], sys.argv[1], sys.argv[4]], pass_fds=fds, env=env)
    G.return_channel(pair, p.pid, SS.pidfs_inode(p.pid))
    p.wait()
    with open(sys.argv[2], 'w') as fh:
        json.dump({'pid': p.pid, 'sockets': sorted(sockets()), 'returned': bool(G._RETURN),
                   'env': os.environ.get(G.RETURN_ENV)}, fh)
""")
)


def receive(sock: socket.socket) -> tuple[bytes, list[int]]:
    fds = array.array("i")
    msg, anc, _flags, _addr = sock.recvmsg(256, socket.CMSG_SPACE(4 * fds.itemsize))
    for level, kind, data in anc:
        if level == socket.SOL_SOCKET and kind == socket.SCM_RIGHTS:
            fds.frombytes(data[: len(data) - (len(data) % fds.itemsize)])
    return msg, list(fds)


class ControlChannel(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def run_step(self, core_marker: bool = True) -> tuple[dict, dict, socket.socket]:
        """the core: a return socket; the step: its other end at a fixed number, named by RETURN_ENV"""
        core, step = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(core.close)
        (self.root / "step.py").write_text(STEP)
        (self.root / "sup.py").write_text(SUPERVISOR)
        env = {
            k: v
            for k, v in os.environ.items()
            if k not in (G.CORE_NONDUMPABLE, G.RETURN_ENV, G.CTRL_ENV)
        }
        if core_marker:
            env[G.CORE_NONDUMPABLE] = "1"
        env[G.RETURN_ENV] = str(step.fileno())
        subprocess.run(
            [
                sys.executable,
                str(self.root / "step.py"),
                str(TOOLS),
                str(self.root / "step.json"),
                str(self.root / "sup.py"),
                str(self.root / "sup.json"),
            ],
            pass_fds=(step.fileno(),),
            env=env,
            check=True,
            timeout=60,
        )
        step.close()
        return (
            json.loads((self.root / "step.json").read_text()),
            json.loads((self.root / "sup.json").read_text()),
            core,
        )

    def test_the_supervisor_holds_only_its_end_and_the_core_gets_the_other(
        self,
    ) -> None:
        step, sup, core = self.run_step()
        # the step: took its return socket (env gone), and holds no channel end after the spawn
        self.assertTrue(step["returned"])
        self.assertIsNone(step["env"])
        self.assertEqual(len(step["sockets"]), 1, step)  # its return socket only
        # the supervisor: exactly one socket, its channel, close-on-exec, its env name gone
        self.assertIsNotNone(sup["channel"])
        self.assertEqual(sup["sockets"], [sup["channel"]])
        self.assertTrue(sup["cloexec"])
        self.assertIsNone(sup["env"])
        # what the supervisor starts, even with close_fds=False, holds no socket of ours
        self.assertEqual(sup["grandchild_sockets"], [])
        # the core: one record naming the supervisor, with the other end of its channel
        body, fds = receive(core)
        self.assertEqual(len(fds), 1)
        record = json.loads(body)
        self.assertEqual(record["pid"], step["pid"])
        self.assertGreater(record["ino"], 0)
        with socket.socket(fileno=fds[0]) as end:
            self.assertEqual(
                (end.family, end.type), (socket.AF_UNIX, socket.SOCK_SEQPACKET)
            )
            end.settimeout(5)
            self.assertEqual(end.recv(8), b"U")  # what the supervisor wrote on its end

    def test_a_process_without_the_core_marker_takes_no_return_socket(self) -> None:
        step, sup, core = self.run_step(core_marker=False)
        self.assertFalse(step["returned"])
        self.assertIsNone(
            step["env"]
        )  # popped all the same: a caller's value names nothing of ours
        self.assertIsNone(
            sup["channel"]
        )  # no return socket: no channel, no control server
        core.setblocking(False)
        self.assertEqual(core.recv(8), b"")  # the step ended having returned nothing

    def test_a_park_without_a_control_record_still_hands_on_the_channel(self) -> None:
        """the channel rides every park as the record's top-level ctrl_fd, served or not (no frames, no kit: no 'ctrl'), so
        the Go worker makes it close-on-exec at once and hands it back; it is inheritable only across the park's exec"""
        from types import SimpleNamespace

        import frostline_resident as FR
        from test_wait import F

        core, mine = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(core.close)
        self.addCleanup(mine.close)
        self.addCleanup(G._CTRL.clear)
        G._CTRL[:] = [mine.fileno()]
        seen: dict = {}

        def park(kind: str, rec: dict, argv: list) -> str:
            seen.update(rec=rec, inheritable=os.get_inheritable(mine.fileno()))
            return "test: no exec"

        psave = SimpleNamespace(on=False, proc=None, next=0, argv=list, control=None)
        with (
            tempfile.TemporaryDirectory() as t,
            mock.patch.object(FR, "park", park),
            mock.patch.object(SS, "drain", return_value=True),
        ):
            why = F._park_supervisor(
                {"id": "s1"},
                SimpleNamespace(pid=os.getpid()),
                Path(t) / "stop",
                t,
                psave,
                [],
            )
        self.assertEqual(why, "test: no exec")
        self.assertIsNone(seen["rec"]["ctrl"])
        self.assertEqual(seen["rec"]["ctrl_fd"], mine.fileno())
        self.assertTrue(seen["inheritable"])
        self.assertFalse(os.get_inheritable(mine.fileno()))

    def test_adopt_takes_only_a_seqpacket_socket(self) -> None:
        a, b = socket.socketpair(socket.AF_UNIX, socket.SOCK_STREAM)
        r, w = os.pipe()
        self.addCleanup(lambda: [x.close() for x in (a, b)] and None)
        self.addCleanup(lambda: [os.close(x) for x in (r, w)] and None)
        self.addCleanup(lambda: G._CTRL.clear())
        for value in (None, "", "x", "2", str(a.fileno()), str(r), " 7", True, 3.5):
            self.assertIsNone(G.adopt_channel(value), value)
            self.assertIsNone(G.channel_fd())
        c, d = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(c.close)
        self.addCleanup(d.close)
        os.set_inheritable(c.fileno(), True)
        self.assertEqual(G.adopt_channel(str(c.fileno())), c.fileno())
        self.assertFalse(os.get_inheritable(c.fileno()))

    def launch(self, lock_fd: int) -> tuple[mock.Mock, mock.Mock, mock.Mock, mock.Mock]:
        """host, intent, reservation and staged launch of an up on d1 that holds lock_fd"""
        run = self.root / "run"
        run.mkdir()
        host = mock.Mock(
            DEVICE="d1",
            BG_DEVICE="bg",
            LS_DEVICE="ls",
            entry_file=str(self.root / "frostline.py"),
        )
        host.APP_DATA = self.root
        host.app_data_device.return_value = "d1"
        host._webgl_saved.return_value = ""
        host._bg_processes.return_value = []
        host._bg_freeze.return_value = None
        host._cache_launch_warning.return_value = None
        host._publish_launch_secrets.return_value = (None, 0)
        staged = mock.Mock(
            session={"id": "sid1"}, sid="sid1", run=run, launch_secrets_file=None
        )
        intent = mock.Mock(overlay_source=None, overlay_expected=None, replayed={})
        reservation = mock.Mock(lock_fd=lock_fd, host_fd=None, bg_stopped=None)
        return host, intent, reservation, staged

    def test_a_supervisor_no_core_can_reach_is_ended_and_frees_the_device(self) -> None:
        """the core stopped while its refill was starting a phone (a down, then the core started again at once): the refill failed
        with a broken pipe and left the phone running, which no record named and which held the device's LAUNCH.lock"""
        core, step = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(step.close)
        self.addCleanup(lambda: G._RETURN.clear())
        G._RETURN[:] = [step]
        core.close()  # the core is gone
        lock = self.root / "LAUNCH.lock"
        held = os.open(lock, os.O_RDWR | os.O_CREAT, 0o644)
        fcntl.flock(held, fcntl.LOCK_EX)
        started: list[subprocess.Popen] = []
        spawn = subprocess.Popen

        def popen(
            argv: list[str],
            *,
            env: dict[str, str],
            pass_fds: tuple[int, ...],
            start_new_session: bool,
            **_kw: object,
        ) -> subprocess.Popen:
            started.append(
                spawn(
                    [sys.executable, "-c", WITH_A_CHILD, str(self.root / "child")],
                    env=env,
                    pass_fds=pass_fds,
                    start_new_session=start_new_session,
                )
            )
            deadline = time.monotonic() + 30
            while not (self.root / "child").exists() and time.monotonic() < deadline:
                time.sleep(0.01)
            return started[-1]

        host, intent, reservation, staged = self.launch(held)
        a = argparse.Namespace(no_wait=True, _locks=[], _trace_stop_unrecorded="STOP")
        a._pending_launch_secrets = "SECRETS"
        try:
            with (
                mock.patch.object(up_effects.subprocess, "Popen", popen),
                self.assertRaises(BrokenPipeError),
            ):
                up_effects.start_supervisor(a, host, intent, reservation, staged)
            self.assertEqual(started[0].poll(), -signal.SIGKILL)
            # what the supervisor had started goes with it: that child holds the lock too
            deadline = time.monotonic() + 10
            while True:
                with open(lock) as again:  # the device is free for the next up
                    try:
                        fcntl.flock(again, fcntl.LOCK_EX | fcntl.LOCK_NB)
                        break
                    except BlockingIOError:
                        self.assertLess(time.monotonic(), deadline, "still held")
                time.sleep(0.01)
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(started[0].pid, signal.SIGKILL)
            started[0].wait()
        host.write_session.assert_not_called()
        # nobody else will: the refused up's own clean-up (begin) ends the tracer it started
        self.assertEqual(a._trace_stop_unrecorded, "STOP")
        # and deletes the secrets file, which nobody reads now
        self.assertEqual(a._pending_launch_secrets, "SECRETS")

    def test_the_up_spawn_site_passes_the_channel_and_returns_its_end(self) -> None:
        core, step = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
        self.addCleanup(core.close)
        self.addCleanup(lambda: G._RETURN.clear())
        G._RETURN[:] = [step]
        seen: dict = {}

        class Proc:
            pid = os.getpid()  # a live task with a pidfs inode

        def popen(
            argv: list[str],
            *,
            env: dict[str, str],
            pass_fds: tuple[int, ...],
            **_kw: object,
        ) -> Proc:
            seen["env"], seen["pass_fds"] = env.get(G.CTRL_ENV), pass_fds
            seen["held"] = os.dup(int(env[G.CTRL_ENV]))  # the supervisor's copy
            return Proc()

        host, intent, reservation, staged = self.launch(
            os.open(os.devnull, os.O_RDONLY)
        )
        with mock.patch.object(up_effects.subprocess, "Popen", popen):
            up_effects.start_supervisor(
                argparse.Namespace(no_wait=True, _locks=[]),
                host,
                intent,
                reservation,
                staged,
            )
        self.assertIn(int(seen["env"]), seen["pass_fds"])
        body, fds = receive(core)
        self.assertEqual(
            json.loads(body), {"pid": os.getpid(), "ino": SS.pidfs_inode(os.getpid())}
        )
        self.assertEqual(len(fds), 1)
        os.write(seen["held"], b"U")
        with socket.socket(fileno=fds[0]) as end:
            end.settimeout(5)
            self.assertEqual(end.recv(8), b"U")
        os.close(seen["held"])


if __name__ == "__main__":
    unittest.main()
