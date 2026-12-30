"""tenancy P2 round 2: frostline_launch.py, the account's client of the namespace service. It holds no privilege: these tests run it against
a fake service (a thread speaking frostline_nsproto) and check what it sends, what it exits with and what it relays.
Run: python3 -m unittest canon/stack/tools/tests/test_launch.py"""

import array
import contextlib
import io
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(TOOLS))
import frostline_launch as L  # noqa: E402
import frostline_nsproto as proto  # noqa: E402

Script = Callable[["FakeService", socket.socket, dict[str, Any]], None]


class FakeService:
    """Listens where the client looks; for each connection it records the request (and descriptor count) and answers with `script`."""

    def __init__(self, script: Script) -> None:
        self.dir = tempfile.mkdtemp(prefix="nsd-test-")
        self.path = os.path.join(self.dir, "nsd.sock")
        self.requests: list[tuple[dict[str, Any], int]] = []
        self.signals: list[int] = []
        self.script = script
        self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.sock.bind(self.path)
        self.sock.listen(4)
        self.thread = threading.Thread(target=self.serve, daemon=True)
        self.thread.start()
        self.patch = mock.patch.object(proto, "SOCKET", self.path)
        self.patch.start()

    def serve(self) -> None:
        while True:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                req, fds = proto.recv_frame(conn, want_fds=True)
                self.requests.append((req, len(fds)))
                for fd in fds:
                    os.close(fd)
                self.script(self, conn, req)

    def close(self) -> None:
        self.sock.close()
        self.patch.stop()
        shutil.rmtree(self.dir, ignore_errors=True)


class Client(unittest.TestCase):
    def test_options_are_a_closed_list(self) -> None:
        self.assertEqual(
            L.parse_opts(["--cwd", "/x", "--", "a", "b"], ("cwd",)),
            ({"cwd": "/x"}, ["a", "b"]),
        )
        for bad in (["--mount", "/x", "--", "a"], ["--cwd"], ["a"], ["--cwd", "/x"]):
            with self.assertRaises(L.Refused):
                L.parse_opts(bad, ("cwd",))

    def test_relative_redirect_refused(self) -> None:
        with self.assertRaises(L.Refused):
            L.abs_opt({"cwd": "rel"}, "cwd")

    def test_unknown_operation_refused(self) -> None:
        self.assertEqual(L.main(["shell"]), 2)
        self.assertEqual(L.main([]), 2)

    def test_the_client_has_no_way_to_name_a_program_for_the_core(self) -> None:
        self.assertEqual(L.main(["core", "--", "serve"]), 2)  # --state is required
        self.assertEqual(L.main(["tree"]), 2)

    def test_a_missing_service_is_one_clear_line(self) -> None:
        with mock.patch.object(proto, "SOCKET", "/nonexistent/nsd.sock"):
            self.assertEqual(L.main(["selftest"]), 2)

    def test_sync_says_when_proc_could_not_be_hidden(self) -> None:
        for processes, code in (
            ("hidden", 0),
            ("failed: could not remount /proc: busy", 1),
        ):
            svc = FakeService(
                lambda s, c, r, p=processes: proto.send_frame(
                    c, {"ok": True, "restarted": [], "skipped": [], "processes": p}
                )
            )
            err = io.StringIO()
            try:
                with (
                    mock.patch.object(proto, "ROOT_SOCKET", svc.path),
                    contextlib.redirect_stderr(err),
                    contextlib.redirect_stdout(io.StringIO()),
                ):
                    self.assertEqual(L.main(["sync"]), code, processes)
            finally:
                svc.close()
            self.assertEqual("could not remount" in err.getvalue(), bool(code))

    def test_the_accounts_an_installer_names_reach_the_service(self) -> None:
        for named in (["ana", "DOM cy"], []):
            svc = FakeService(
                lambda s, c, r: proto.send_frame(c, {"ok": True, "restarted": []})
            )
            try:
                with (
                    mock.patch.object(proto, "ROOT_SOCKET", svc.path),
                    contextlib.redirect_stdout(io.StringIO()),
                ):
                    self.assertEqual(L.main(["sync", *named]), 0)
                ((req, _),) = svc.requests
                self.assertEqual(req["op"], "team.sync")
                self.assertEqual(req.get("accounts"), named or None)
            finally:
                svc.close()

    def test_up_asks_for_the_state_and_names_the_kit(self) -> None:
        svc = FakeService(
            lambda s, c, r: proto.send_frame(c, {"ok": True, "real_state": "/x"})
        )
        try:
            self.assertEqual(
                L.main(["up", "--state", "/home/a/.local/state/frostline"]), 0
            )
            ((req, nfds),) = svc.requests
            self.assertEqual(
                (req["op"], req["state"], req["v"], nfds),
                ("ns.up", "/home/a/.local/state/frostline", 1, 0),
            )
            self.assertEqual(
                os.path.realpath(req["kit"]),
                os.path.dirname(os.path.dirname(str(TOOLS))),
            )
        finally:
            svc.close()

    def test_a_refusal_comes_back_as_exit_2(self) -> None:
        svc = FakeService(
            lambda s, c, r: proto.send_frame(
                c, {"ok": False, "err": "no", "code": "permission"}
            )
        )
        try:
            self.assertEqual(L.main(["selftest"]), 2)
        finally:
            svc.close()

    def test_a_mount_verb_returns_the_services_answer(self) -> None:
        svc = FakeService(
            lambda s, c, r: proto.send_frame(
                c, {"ok": True, "rc": 32, "err": "refused: x\n"}
            )
        )
        try:
            self.assertEqual(L.mount_request(["umount", "/p"]), (32, "refused: x\n"))
            self.assertEqual(
                L.mount_client(["bind", "/", "/mnt"]), 2
            )  # never sent: only the three verbs
            self.assertEqual(len(svc.requests), 1)
        finally:
            svc.close()


class RefusedBeforeItWasRead(unittest.TestCase):
    """The service refuses a call past its bound without reading it, and closes. The caller said "Broken pipe" and never the reason."""

    def closed(
        self, *said: dict[str, Any]
    ) -> contextlib.AbstractContextManager[object]:
        """connect() to a service that has said SAID and closed already"""

        def connect(*_: object, **__: object) -> socket.socket:
            mine, services = socket.socketpair()
            with services:
                for one in said:
                    proto.send_frame(services, one)
            return mine

        return mock.patch.object(proto, "connect", connect)

    def test_the_reason_reaches_the_caller(self) -> None:
        with self.closed({"ok": False, "err": "too many", "code": "busy"}):
            self.assertEqual(proto.call("hello")["code"], "busy")
            self.assertEqual(L.mount_request(["show"]), (2, "frostline-nsd: too many"))
            with self.assertRaisesRegex(L.Refused, "^too many$"):
                L.ask("hello")

    def test_no_reason_is_said_as_that(self) -> None:
        with self.closed(), self.assertRaisesRegex(L.Refused, "connection closed"):
            L.ask("hello")


class Proxy(unittest.TestCase):
    """The stand-in for a process the service started: exit status, signals, descriptors."""

    def run_proxy(self, script: Script, args: list[str]) -> tuple[int, FakeService]:
        svc = FakeService(script)
        # a caller in a user session, as on a box: one outside it (a CI runner's job, 0::/system.slice/hosted-compute-agent.service)
        # makes `enter` run itself again as a user unit (from_a_user_session), and that process dials the real socket, not svc's
        try:
            with mock.patch.object(
                L,
                "own_cgroup",
                return_value="/user.slice/user-1000.slice/session-1.scope",
            ):
                return L.main(args), svc
        finally:
            svc.close()

    def test_the_exit_status_of_the_process_is_ours(self) -> None:
        def script(s: FakeService, c: socket.socket, r: dict[str, Any]) -> None:
            proto.send_frame(c, {"ok": True, "pid": 4242})
            proto.send_frame(c, {"exit": 7})

        code, svc = self.run_proxy(
            script, ["enter", "--cwd", "/work", "--", "/usr/bin/python3", "-B", "x.py"]
        )
        self.assertEqual(code, 7)
        ((req, nfds),) = svc.requests
        self.assertEqual(
            (req["op"], req["kind"], req["argv"], req["cwd"]),
            ("spawn", "enter", ["/usr/bin/python3", "-B", "x.py"], "/work"),
        )
        self.assertEqual(nfds, 3)  # stdin, stdout, stderr
        self.assertTrue(all(isinstance(v, str) for v in req["env"].values()))

    def test_a_refused_spawn_is_exit_2_and_runs_nothing(self) -> None:
        code, _ = self.run_proxy(
            lambda s, c, r: proto.send_frame(
                c,
                {
                    "ok": False,
                    "err": "a device process may not ask",
                    "code": "permission",
                },
            ),
            ["supervise", "--", "x"],
        )
        self.assertEqual(code, 2)

    def test_a_refused_supervise_leaves_the_refusal_in_the_controller(self) -> None:
        # lab 7, 12-07: the arbiter refused 4 of 8 concurrent launches here and the words reached only the unit's journal, so each
        # `up` waited 300 s. The launcher writes them into the controller (through `enter`: the controller is a path of the
        # account's namespace), where the core's supervisor fails the launch at once.
        ctl = (
            Path(self.enterContext(tempfile.TemporaryDirectory()))
            / "controller-runs"
            / "app-h85-I-x"
        )
        ctl.mkdir(parents=True, mode=0o700)
        ctl.parent.chmod(0o700)  # as launch.py makes them (SEC-2703 N-3)
        said = "this box already runs 4 devices, its limit (`frostline team ls --devices` shows who holds them)"

        def script(s: FakeService, c: socket.socket, r: dict[str, Any]) -> None:
            if r["kind"] == "supervise":
                proto.send_frame(c, {"ok": False, "err": said, "code": "slots"})
                return
            proto.send_frame(c, {"ok": True, "pid": 4243})
            proto.send_frame(
                c, {"exit": L.main(r["argv"][4:])}
            )  # the kit tool, as the service would run it in the namespace

        code, svc = self.run_proxy(
            script, ["supervise", "--cwd", str(ctl), "--stdout", "/o", "--", "x"]
        )
        self.assertEqual(code, 2)
        (sup, _), (enter, _) = svc.requests
        self.assertEqual(sup["kind"], "supervise")
        self.assertEqual(
            (enter["kind"], enter["argv"]),
            (
                "enter",
                [
                    "/usr/bin/python3",
                    "-B",
                    "-I",
                    os.path.realpath(L.__file__),
                    "_refusal",
                    str(ctl),
                    "slots",
                    said,
                ],
            ),
        )
        doc = json.loads((ctl / L.REFUSAL_FILE).read_text())
        self.assertEqual((doc["code"], doc["message"]), ("slots", said))
        self.assertEqual(sorted(os.listdir(ctl)), [L.REFUSAL_FILE])  # no temporary left

    def test_a_refusal_that_cannot_be_recorded_is_still_exit_2(self) -> None:
        def script(s: FakeService, c: socket.socket, r: dict[str, Any]) -> None:
            proto.send_frame(
                c,
                {
                    "ok": False,
                    "err": "no",
                    "code": "slots" if r["kind"] == "supervise" else "permission",
                },
            )

        code, svc = self.run_proxy(script, ["supervise", "--cwd", "/ctl", "--", "x"])
        self.assertEqual(code, 2)
        self.assertEqual([r["kind"] for r, _ in svc.requests], ["supervise", "enter"])

    def test_the_refusal_record_is_never_written_through_a_link(self) -> None:
        d = Path(self.enterContext(tempfile.TemporaryDirectory())) / "controller-runs"
        d.mkdir(mode=0o700)
        d.chmod(0o700)  # as launch.py makes it
        real = d / "app-h85-I-real"
        real.mkdir(mode=0o700)
        (d / "app-h85-I-link").symlink_to(real)
        self.assertEqual(
            L.main(["_refusal", str(d / "app-h85-I-link"), "slots", "x"]), 2
        )
        self.assertEqual(L.main(["_refusal", "rel", "slots", "x"]), 2)
        self.assertEqual(
            L.main(["_refusal", str(d.parent), "slots", "x"]), 2
        )  # not a controller
        self.assertEqual(list(real.iterdir()), [])
        self.assertEqual(L.main(["_refusal", str(real), "", "y" * 5000]), 0)
        doc = json.loads((real / L.REFUSAL_FILE).read_text())
        self.assertEqual((doc["code"], len(doc["message"])), (None, L.REFUSAL_MAX))

    def test_the_stand_in_hands_on_descriptors_only_from_the_core(self) -> None:
        """any process of the account may write to the stand-in's socket: its text goes on, but a descriptor for the unit's fd
        store only from the core the stand-in started (an impostor's sv-PID-INO channel would be adopted at the next start)"""
        with tempfile.TemporaryDirectory() as d:
            unit = os.path.join(d, "systemd-notify")
            real = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            self.addCleanup(real.close)
            real.bind(unit)
            real.settimeout(5)
            with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": d}):
                notify = L.Notify(unit)
            self.addCleanup(notify.close)
            for core_pid, kept in ((os.getpid() + 1, 0), (os.getpid(), 1)):
                notify.core_pid = core_pid
                mine, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
                self.addCleanup(mine.close)
                with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as tell:
                    tell.sendmsg(
                        [b"FDSTORE=1\nFDNAME=sv-1-2\n"],
                        [
                            (
                                socket.SOL_SOCKET,
                                socket.SCM_RIGHTS,
                                array.array("i", [theirs.fileno()]),
                            )
                        ],
                        0,
                        notify.path,
                    )
                theirs.close()
                notify.forward()
                data, anc, _f, _a = real.recvmsg(64, socket.CMSG_SPACE(4))
                fds = [fd for _l, _k, c in anc for fd in array.array("i", c)]
                for fd in fds:
                    os.close(fd)
                self.assertEqual(
                    (data, len(fds)), (b"FDSTORE=1\nFDNAME=sv-1-2\n", kept)
                )

    def test_core_passes_the_socket_activation_descriptors_and_relays_notifications(
        self,
    ) -> None:
        seen: dict[str, Any] = {}

        def script(s: FakeService, c: socket.socket, r: dict[str, Any]) -> None:
            seen["notify"] = r["env"].get("NOTIFY_SOCKET")
            proto.send_frame(
                c, {"ok": True, "pid": os.getpid()}
            )  # the "core" that notifies below is this process
            if seen["notify"]:
                tell = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
                tell.sendto(b"READY=1", seen["notify"])
                # a control channel for the unit's fd store: the descriptor rides on (go/adapters/ctrlchan)
                mine, theirs = socket.socketpair(socket.AF_UNIX, socket.SOCK_SEQPACKET)
                seen["channel"] = mine
                tell.sendmsg(
                    [b"FDSTORE=1\nFDNAME=sv-1-2\n"],
                    [
                        (
                            socket.SOL_SOCKET,
                            socket.SCM_RIGHTS,
                            array.array("i", [theirs.fileno()]),
                        )
                    ],
                    0,
                    seen["notify"],
                )
                theirs.close()
                tell.close()
            for _ in range(100):  # the client relays it to the unit's own socket
                if seen.get("relayed"):
                    break
                threading.Event().wait(0.02)
            proto.send_frame(c, {"exit": 0})

        listen = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        keep3 = os.dup(3) if os.path.exists("/proc/self/fd/3") else None
        os.dup2(
            listen.fileno(), 3
        )  # fd 3: what the unit would hand over (before the sockets below take the next free numbers)
        with tempfile.TemporaryDirectory() as d:
            unit = os.path.join(d, "systemd-notify")
            real = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
            real.bind(unit)
            real.settimeout(5)
            env = {
                "LISTEN_PID": str(os.getpid()),
                "LISTEN_FDS": "1",
                "NOTIFY_SOCKET": unit,
                "XDG_RUNTIME_DIR": d,
            }
            keep = {k: os.environ.get(k) for k in env}
            os.environ.update(env)
            try:
                got: list[bytes] = []
                stored: list[int] = []

                def read() -> None:
                    got.append(real.recv(64))
                    data, anc, _f, _a = real.recvmsg(64, socket.CMSG_SPACE(4))
                    got.append(data)
                    for _level, _kind, cdata in anc:
                        stored.extend(array.array("i", cdata))
                    seen["relayed"] = True

                t = threading.Thread(target=read, daemon=True)
                t.start()
                code, svc = self.run_proxy(
                    script, ["core", "--state", "/s", "--", "serve"]
                )
                t.join(5)
            finally:
                for k, v in keep.items():
                    if v is None:
                        os.environ.pop(k, None)
                    else:
                        os.environ[k] = v
                real.close()
                if keep3 is not None:
                    os.dup2(keep3, 3)
                    os.close(keep3)
                listen.close()
        self.assertEqual(code, 0)
        self.assertEqual(got, [b"READY=1", b"FDSTORE=1\nFDNAME=sv-1-2\n"])
        self.assertEqual(
            len(stored), 1
        )  # the stand-in passed the channel on, and kept no copy of it
        with socket.socket(fileno=stored[0]) as relayed:
            relayed.send(b"U")
            seen["channel"].settimeout(5)
            self.assertEqual(seen["channel"].recv(8), b"U")
        seen["channel"].close()
        ((req, nfds),) = svc.requests
        self.assertEqual(
            (req["kind"], req["state"], req["nfds"], nfds), ("core", "/s", 1, 4)
        )
        self.assertNotEqual(
            seen["notify"], unit
        )  # the core talks to the stand-in, which speaks for the unit

    def test_a_signal_is_forwarded_and_a_killed_process_kills_the_proxy_the_same_way(
        self,
    ) -> None:
        sent: list[int] = []

        def script(s: FakeService, c: socket.socket, r: dict[str, Any]) -> None:
            proto.send_frame(c, {"ok": True, "pid": 1})
            threading.Event().wait(
                0.3
            )  # the client installs its handlers after the reply
            os.kill(
                os.getpid(), signal.SIGUSR1
            )  # the test process is the client: it relays this one
            msg, _ = proto.recv_frame(c)
            sent.append(msg["signal"])
            proto.send_frame(c, {"exit": 0})

        before = signal.signal(
            signal.SIGUSR1, lambda *_: None
        )  # never fatal to the test run, whatever the order
        try:
            code, _ = self.run_proxy(
                script, ["enter", "--", "/usr/bin/python3", "x.py"]
            )
        finally:
            signal.signal(signal.SIGUSR1, before)
        self.assertEqual((code, sent), (0, [int(signal.SIGUSR1)]))
        code = f"import sys; sys.path.insert(0, {str(TOOLS)!r}); import frostline_launch as L; L.finish({{'signal': 15}})"
        out = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True)
        self.assertEqual(out.returncode, -signal.SIGTERM)


if __name__ == "__main__":
    unittest.main()
