"""The Metro front admits only this account's own processes: its launch's device and nothing in another device.

Every front listener is on loopback, where every account of the box and every device app can connect. The front asks the
kernel (sock_diag) who holds the other end of each connection and closes it before reading the request unless that socket
is this account's and its cgroup is this launch's device unit or outside every device unit. FRONT_DEVICE_HOSTS names
IPv4 loopback addresses only.

Another uid cannot be made unprivileged, so the decision (peer_refusal) and the kernel lookup (peer_socket) are seams:
the uid cases go through the seam, and the real kernel path is checked for this account, from outside any device and
from scopes named like device units (systemd-run --user, skipped where there is no user manager).

Run: python3 -m unittest tests.test_metro_front_peer  (from canon/stack/tools)
"""

import importlib.util
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import ModuleType
from unittest import mock

FRONT = Path(__file__).resolve().parents[2] / "harness" / "metro-ws-front.py"
UNIT = "ios-linux-app-h85-I-20261214T000000Z-abcdef"


def load_front(log: str) -> ModuleType:
    """the front as a module (it reads its arguments at import)"""
    spec = importlib.util.spec_from_file_location("metro_ws_front_peer", FRONT)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    with mock.patch.object(sys, "argv", ["metro-ws-front.py", "18471", "9", log]):
        spec.loader.exec_module(mod)
    return mod


def loopback_pair() -> tuple[socket.socket, socket.socket]:
    """(client, accepted) ends of one loopback TCP connection"""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    with srv:
        client = socket.create_connection(srv.getsockname(), timeout=5)
        accepted, _ = srv.accept()
    return client, accepted


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class FrontCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.log = os.path.join(self.tmp, "front.log")
        self.m = load_front(self.log)


class PeerDecision(FrontCase):
    def test_another_account_is_refused_wherever_it_runs(self) -> None:
        me = os.getuid()
        for path in (f"/user.slice/user-{me + 1}.slice/session-1.scope", "/", None):
            why = self.m.peer_refusal(me + 1, path, UNIT, me)
            self.assertIsNotNone(why, path)
            self.assertIn(f"uid {me + 1}", why)

    def test_this_account_outside_every_device_is_admitted(self) -> None:
        me = os.getuid()
        for path in (
            "/",
            f"/user.slice/user-{me}.slice/session-3.scope",
            f"/user.slice/user-{me}.slice/user@{me}.service/app.slice/frostline-helper-x-run.scope",
        ):
            self.assertIsNone(self.m.peer_refusal(me, path, UNIT, me), path)
            self.assertIsNone(self.m.peer_refusal(me, path, "", me), path)

    def test_this_launchs_device_is_admitted_and_no_other_device(self) -> None:
        me = os.getuid()
        app = f"/user.slice/user-{me}.slice/user@{me}.service/app.slice/"
        for own in (
            UNIT + ".service",
            UNIT + ".scope",
            UNIT + ".service/sub/" + "ios-linux-app-nested.service",
        ):
            self.assertIsNone(self.m.peer_refusal(me, app + own, UNIT, me), own)
        other = app + "ios-linux-app-h85-I-20261214T000000Z-123456.service"
        self.assertIn("device unit", self.m.peer_refusal(me, other, UNIT, me))
        self.assertIn(
            "device unit", self.m.peer_refusal(me, app + UNIT + ".service", "", me)
        )  # no unit named

    def test_a_conditions_keeper_which_dials_for_a_device_is_refused(self) -> None:
        me = os.getuid()
        keeper = f"/user.slice/user-{me}.slice/user@{me}.service/app.slice/app-frostline.slice/frostline-conditions-7a0f9f86ee64.service"
        self.assertIn("dials for a device", self.m.peer_refusal(me, keeper, UNIT, me))

    def test_a_peer_the_kernel_does_not_name_is_refused(self) -> None:
        me = os.getuid()
        self.assertIsNotNone(self.m.peer_refusal(None, None, UNIT, me))
        self.assertIsNotNone(self.m.peer_refusal(me, None, UNIT, me))  # no cgroup found


class Serve(FrontCase):
    def serve(
        self, peer: tuple[int, int] | None, path: str | None
    ) -> tuple[list[socket.socket], bytes]:
        """serve() one connection whose peer the kernel seam names as peer, in cgroup path; (handled, what the client read)"""
        client, accepted = loopback_pair()
        self.addCleanup(client.close)
        client.sendall(b"GET /__frostline/reload HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
        handled: list[socket.socket] = []
        with (
            mock.patch.object(self.m, "peer_socket", return_value=peer),
            mock.patch.object(self.m, "cgroup_path", return_value=path),
            mock.patch.object(self.m, "handle", side_effect=handled.append),
        ):
            self.m.serve(accepted)
        if handled:
            accepted.close()
        client.settimeout(5)
        try:
            got = client.recv(4096)
        except ConnectionResetError:  # closed with the request unread
            got = b""
        return handled, got

    def test_another_account_never_reaches_handle(self) -> None:
        handled, got = self.serve((os.getuid() + 1, 7), "/user.slice")
        self.assertEqual(handled, [])
        self.assertEqual(got, b"")
        self.assertEqual(self.m.STATS["peer_refused"], 1)
        self.assertIn(
            f"refused the peer socket belongs to uid {os.getuid() + 1}",
            Path(self.log).read_text(),
        )

    def test_another_device_and_an_unnamed_peer_never_reach_handle(self) -> None:
        self.enterContext(mock.patch.object(self.m, "DEVICE_UNIT", UNIT))
        other = "/app.slice/ios-linux-app-h85-I-20261214T000000Z-123456.service"
        for peer, path in (((os.getuid(), 7), other), (None, None)):
            handled, got = self.serve(peer, path)
            self.assertEqual((handled, got), ([], b""), path)
        self.assertEqual(self.m.STATS["peer_refused"], 2)

    def test_this_account_reaches_handle(self) -> None:
        self.enterContext(mock.patch.object(self.m, "DEVICE_UNIT", UNIT))
        for path in (
            "/user.slice/user-1.slice/session-1.scope",
            f"/app.slice/{UNIT}.service",
        ):
            handled, _ = self.serve((os.getuid(), 7), path)
            self.assertEqual(len(handled), 1, path)
        self.assertEqual(self.m.STATS["peer_refused"], 0)

    def test_a_device_facing_listener_admits_through_the_same_check(self) -> None:
        # the device's own route is a 127.0.0.2-9 listener served by accept_loop, not the main port
        lst = socket.socket()
        lst.bind(("127.0.0.2", 0))
        lst.listen(4)
        handled: list[socket.socket] = []
        with (
            mock.patch.object(self.m, "peer_socket", return_value=(os.getuid() + 1, 7)),
            mock.patch.object(self.m, "cgroup_path", return_value="/user.slice"),
            mock.patch.object(self.m, "handle", side_effect=handled.append),
        ):
            loop = threading.Thread(target=self.m.accept_loop, args=(lst,), daemon=True)
            loop.start()
            client = socket.create_connection(lst.getsockname(), timeout=5)
            self.addCleanup(client.close)
            client.sendall(b"GET / HTTP/1.1\r\nHost: 127.0.0.2\r\n\r\n")
            client.settimeout(5)
            try:
                got = client.recv(4096)
            except ConnectionResetError:
                got = b""
            except TimeoutError:  # held open: something took the connection
                got = b"held"
            lst.close()
            loop.join(5)
        self.assertEqual((handled, got), ([], b""))
        self.assertEqual(self.m.STATS["peer_refused"], 1)


class Kernel(FrontCase):
    def test_parse_diag_reads_uid_and_cgroup(self) -> None:
        body = bytes(64) + struct.pack("=II", 4242, 99)
        attr = struct.pack("=HHQ", 12, self.m.INET_DIAG_CGROUP_ID, 0x1234)
        msg = (
            struct.pack(
                "=IHHII",
                16 + len(body) + len(attr),
                self.m.SOCK_DIAG_BY_FAMILY,
                0,
                1,
                0,
            )
            + body
            + attr
        )
        self.assertEqual(self.m.parse_diag(msg), (4242, 0x1234))
        self.assertEqual(self.m.parse_diag(msg[: 16 + 72]), (4242, None))
        self.assertIsNone(
            self.m.parse_diag(struct.pack("=IHHII", 40, 2, 0, 1, 0) + bytes(80))
        )  # NLMSG_ERROR
        self.assertIsNone(self.m.parse_diag(msg[:40]))

    @unittest.skipUnless(sys.platform == "linux", "sock_diag is Linux")
    def test_the_kernel_names_this_account_and_its_cgroup(self) -> None:
        client, accepted = loopback_pair()
        self.addCleanup(client.close)
        self.addCleanup(accepted.close)
        peer = self.m.peer_socket(accepted)
        self.assertIsNotNone(peer)
        uid, cgid = peer
        self.assertEqual(uid, os.getuid())
        self.assertIsNotNone(cgid)
        own = [
            line[3:]
            for line in Path("/proc/self/cgroup").read_text().splitlines()
            if line.startswith("0::")
        ]
        self.assertEqual(self.m.cgroup_path(cgid), own[0])
        self.assertIsNone(self.m.admission(accepted))


@unittest.skipUnless(sys.platform == "linux", "the front runs on Linux")
class Process(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.log = os.path.join(self.tmp, "front.log")
        self.port_file = os.path.join(self.tmp, "port")

    def start(self, **env: str) -> subprocess.Popen[bytes]:
        upstream = (
            free_port()
        )  # nothing listens there: the front answers 502, which is an answer
        full = dict(
            os.environ,
            FRONT_PORT_FILE=self.port_file,
            FRONT_READY_FILE=os.path.join(self.tmp, "ready.json"),
        )
        full.pop("FROSTLINE_LAUNCH_UNIT", None)
        full.update(env)
        p = subprocess.Popen(
            [
                sys.executable,
                "-B",
                str(FRONT),
                str(free_port()),
                f"127.0.0.1:{upstream}",
                self.log,
                "60",
            ],
            env=full,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        self.addCleanup(lambda: (p.kill(), p.wait()))
        return p

    def test_a_device_host_that_is_not_loopback_stops_the_front_before_any_bind(
        self,
    ) -> None:
        for host in (
            "0.0.0.0",
            "10.255.255.1",
            "localhost",
            "::1",
            "127.0.0.2 192.0.2.4",
        ):
            p = self.start(FRONT_DEVICE_HOSTS=host)
            self.assertEqual(p.wait(timeout=10), 8, host)
            self.assertFalse(os.path.exists(self.port_file), host)
            self.assertIn("only IPv4 loopback", Path(self.log).read_text(), host)

    def test_a_launch_unit_that_is_not_one_stops_the_front(self) -> None:
        p = self.start(FROSTLINE_LAUNCH_UNIT="../app.slice")
        self.assertEqual(p.wait(timeout=10), 8)
        self.assertIn("not a launch unit name", Path(self.log).read_text())

    def wait_port(self, p: subprocess.Popen[bytes]) -> int:
        for _ in range(100):
            if os.path.exists(self.port_file):
                return int(Path(self.port_file).read_text())
            self.assertIsNone(p.poll(), "the front exited")
            time.sleep(0.05)
        self.fail("the front wrote no port")

    def ask(self, port: int, prefix: list[str]) -> bytes:
        """the answer to GET /__frostline/upstream, asked by a client started under prefix"""
        code = (
            f'import socket,sys;s=socket.create_connection(("127.0.0.1",{port}),timeout=10);'
            's.sendall(b"GET /__frostline/upstream HTTP/1.1\\r\\nHost: x\\r\\nConnection: close\\r\\n\\r\\n");d=b""\n'
            "try:\n while True:\n  c=s.recv(65536)\n  if not c: break\n  d+=c\nexcept OSError: pass\n"
            "sys.stdout.buffer.write(d)"
        )
        return subprocess.run(
            [*prefix, sys.executable, "-c", code],
            capture_output=True,
            timeout=30,
            check=False,
        ).stdout

    def test_only_this_launchs_device_scope_is_served(self) -> None:
        if not shutil.which("systemd-run"):
            self.skipTest("no systemd-run")
        own = f"ios-linux-app-peer-{os.getpid()}-own"
        other = f"ios-linux-app-peer-{os.getpid()}-other"
        probe = subprocess.run(
            [
                "systemd-run",
                "--user",
                "--scope",
                "--quiet",
                "--collect",
                f"--unit={own}-probe",
                "true",
            ],
            capture_output=True,
            timeout=30,
            check=False,
        )
        if probe.returncode:
            self.skipTest("no user manager for scopes")
        p = self.start(FROSTLINE_LAUNCH_UNIT=own)
        port = self.wait_port(p)
        scope = ["systemd-run", "--user", "--scope", "--quiet", "--collect"]
        self.assertTrue(
            self.ask(port, []).startswith(b"HTTP/1.1 200")
        )  # this account, outside every device
        self.assertTrue(
            self.ask(port, [*scope, "--unit=" + own]).startswith(b"HTTP/1.1 200")
        )
        self.assertEqual(self.ask(port, [*scope, "--unit=" + other]), b"")
        self.assertIn(
            f"refused the peer socket is in device unit {other}.scope",
            Path(self.log).read_text(),
        )


if __name__ == "__main__":
    unittest.main()
