"""tenancy P3: frostline_fwlease.py, the forward lease of the namespace service. The nft table and SO_MARK need root, so they are replaced
here (a recording Firewall, a plain listener); what is proved is the protocol (the framed reply carries the listener, then `R` and
unit lines), who may be given what (the address is the service's own computation, a unit must be this member's), and that the rules are
gone before the listener when the agent ends.
Run: python3 -m unittest canon/stack/tools/tests/test_fwlease.py"""

import json
import os
import signal
import socket
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(TOOLS))
import frostline_arbiter as ARB  # noqa: E402
import frostline_forward as FWD  # noqa: E402
import frostline_fwlease as LEASE  # noqa: E402
import frostline_nsd as N  # noqa: E402
import frostline_nsproto as proto  # noqa: E402

ME = os.getuid()


class FakeFirewall:
    def __init__(self) -> None:
        self.log: list[tuple[Any, ...]] = []
        self.refuse: Exception | None = None

    def activate(
        self, uid: int, addr: str, port: int, high: int, pid: int, start: object
    ) -> str:
        if self.refuse:
            raise self.refuse
        self.log.append(("activate", uid, addr, port, high))
        return f"fwd:{uid}:{addr}:{port}:{high}:{pid}:{start}"

    def deactivate(self, tag: str) -> None:
        self.log.append(("deactivate", tag))

    def guard_up(self) -> None:
        self.log.append(("guard",))

    def present(self, tag: str, localhost: str | None = None) -> bool:
        return True

    def attach_localhost(
        self, tag: str, rel: str, group: int, addr: str, port: int, high: int
    ) -> str:
        self.log.append(("localhost", rel, port))
        return "fwd-local:1:80"


class Lease(unittest.TestCase):
    def setUp(self) -> None:
        self.agent = subprocess.Popen(
            ["sleep", "30"]
        )  # the agent: its pidfd is the lease's lifetime
        self.addCleanup(self.agent.kill)
        self.client, server = socket.socketpair()
        self.addCleanup(self.client.close)
        self.fw = FakeFirewall()
        self.listener: socket.socket | None = None
        self.peer = N.Peer(self.agent.pid, ME, ME, os.pidfd_open(self.agent.pid))
        self.error: list[BaseException] = []
        patches = [
            mock.patch.object(LEASE.FL, "Firewall", return_value=self.fw),
            mock.patch.object(LEASE, "bind_marked", side_effect=self.bind),
            mock.patch.object(LEASE.os, "access", return_value=True),
            mock.patch.object(ARB, "require_member", return_value=(None, None)),
            mock.patch.object(N, "ns_alive", return_value=True),
            mock.patch.object(LEASE.FL, "CHECK_S", 0.2),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

        def run(req: dict[str, Any]) -> None:
            try:
                LEASE.op_forward_lease(server, self.peer, req, [])
            except BaseException as e:  # noqa: BLE001
                self.error.append(e)
            finally:
                server.close()

        self.run_op = run

    def bound_listener(self) -> socket.socket:
        assert self.listener is not None
        return self.listener

    def bind(self, addr: str) -> socket.socket:
        self.listener = socket.socket()
        self.listener.bind(
            ("127.0.0.1", 0)
        )  # the real one binds the device address with SO_MARK, as root
        self.listener.listen(4)
        self.bound = addr
        return self.listener

    def start(self, **over: object) -> threading.Thread:
        req: dict[str, Any] = {"device": "lap1", "id": "f1", "port": 8081, **over}
        t = threading.Thread(target=self.run_op, args=(req,), daemon=True)
        t.start()
        return t

    def test_the_reply_carries_the_listener_and_the_address_is_the_services_own(
        self,
    ) -> None:
        t = self.start()
        reply, fds = proto.recv_frame(self.client, want_fds=True)
        self.assertTrue(reply["ok"])
        self.assertEqual(len(fds), 1)
        self.assertEqual(reply["addr"], FWD.device_address(ARB.net_of(ME), ME, "lap1"))
        self.assertEqual(self.bound, FWD.device_address(ARB.net_of(ME), ME, "lap1"))
        self.assertEqual(reply["high"], self.bound_listener().getsockname()[1])
        got = socket.socket(fileno=fds[0])
        self.assertEqual(got.getsockname(), self.bound_listener().getsockname())
        got.close()
        self.agent.kill()
        t.join(5)

    def test_activate_then_the_rules_go_before_the_listener_when_the_agent_ends(
        self,
    ) -> None:
        t = self.start()
        reply, fds = proto.recv_frame(self.client, want_fds=True)
        for fd in fds:
            os.close(fd)
        self.client.sendall(b"R")
        self.assertEqual(json.loads(self.client.makefile("r").readline()), {})
        self.assertEqual(
            self.fw.log[0][:3],
            ("activate", ME, FWD.device_address(ARB.net_of(ME), ME, "lap1")),
        )
        self.assertEqual(self.fw.log[0][3], 8081)
        self.agent.send_signal(signal.SIGKILL)
        t.join(5)
        self.assertFalse(t.is_alive())
        self.assertEqual(self.fw.log[-1][0], "deactivate")
        self.assertEqual(self.bound_listener().fileno(), -1)  # closed, after the rules
        self.assertEqual(self.error, [])

    def test_a_refused_activation_is_told_and_nothing_is_left(self) -> None:
        self.fw.refuse = LEASE.FL.Refused(
            "exists", "this device already forwards port 8081"
        )
        t = self.start()
        _, fds = proto.recv_frame(self.client, want_fds=True)
        for fd in fds:
            os.close(fd)
        self.client.sendall(b"R")
        answer = json.loads(self.client.makefile("r").readline())
        self.assertEqual(
            (answer["kind"], answer["message"]),
            ("exists", "this device already forwards port 8081"),
        )
        t.join(5)
        self.assertFalse(t.is_alive())
        self.assertEqual(
            [r for r in self.fw.log if r[0] == "deactivate"], []
        )  # there was no rule
        self.assertEqual(self.bound_listener().fileno(), -1)

    def test_localhost_is_for_a_unit_this_account_runs(self) -> None:
        t = self.start(localhost=True)
        _, fds = proto.recv_frame(self.client, want_fds=True)
        for fd in fds:
            os.close(fd)
        self.client.sendall(b"R")
        f = self.client.makefile("r")
        self.assertEqual(json.loads(f.readline()), {})
        self.client.sendall(b"ios-linux-app-h85-I-x\n")
        answer = json.loads(f.readline())
        self.assertEqual(
            answer["kind"], "forward-cgroup-pending"
        )  # no such unit in the slot table
        self.client.sendall(b"../../etc\n")
        self.assertEqual(json.loads(f.readline())["kind"], "usage")
        self.agent.kill()
        t.join(5)

    def test_a_localhost_unit_of_another_member_is_not_attached(self) -> None:
        entries = [
            {"uid": ME + 1, "unit": "ios-linux-app-h85-I-x.service", "device": "lap1"}
        ]
        with mock.patch.object(ARB, "_entries", return_value=entries):
            self.assertFalse(
                LEASE.own_unit(ME, "lap1", "ios-linux-app-h85-I-x.service")
            )
            self.assertTrue(
                LEASE.own_unit(ME + 1, "lap1", "ios-linux-app-h85-I-x.service")
            )
            self.assertFalse(
                LEASE.own_unit(ME + 1, "other", "ios-linux-app-h85-I-x.service")
            )


class Range(unittest.TestCase):
    def test_two_members_never_share_an_address_whatever_names_they_pick(self) -> None:
        a = {FWD.device_address(1, 1001, f"d{i}") for i in range(300)}
        b = {FWD.device_address(2, 1002, f"d{i}") for i in range(300)}
        self.assertFalse(a & b)
        self.assertTrue(
            all(x.startswith("127.101.") for x in a)
            and all(x.startswith("127.102.") for x in b)
        )

    def test_the_lease_uses_the_range_of_the_peers_own_net(self) -> None:
        with (
            mock.patch.object(ARB, "net_of", return_value=5),
            mock.patch.object(ARB, "require_member", return_value=(None, None)),
            mock.patch.object(N, "ns_alive", return_value=True),
        ):
            seen: list[str] = []
            with mock.patch.object(
                LEASE,
                "bind_marked",
                side_effect=lambda addr: (
                    seen.append(addr) or (_ for _ in ()).throw(N.Refused("stop"))
                ),
            ):
                with (
                    mock.patch.object(LEASE.os, "access", return_value=True),
                    mock.patch.object(LEASE.FL, "Firewall"),
                ):
                    peer = N.Peer(os.getpid(), ME, ME, os.pidfd_open(os.getpid()))
                    a, b = socket.socketpair()
                    with self.assertRaises(N.Refused):
                        LEASE.op_forward_lease(
                            a, peer, {"device": "x", "id": "f", "port": 80}, []
                        )
                    a.close()
                    b.close()
            self.assertEqual(seen, [FWD.device_address(5, ME, "x")])
            self.assertTrue(seen[0].startswith("127.105."))

    def test_an_account_without_a_namespace_is_given_no_lease(self) -> None:
        with (
            mock.patch.object(ARB, "require_member", return_value=(None, None)),
            mock.patch.object(N, "ns_alive", return_value=False),
        ):
            peer = N.Peer(os.getpid(), ME, ME, os.pidfd_open(os.getpid()))
            a, b = socket.socketpair()
            with self.assertRaises(N.Refused):
                LEASE.op_forward_lease(
                    a, peer, {"device": "x", "id": "f", "port": 80}, []
                )
            a.close()
            b.close()


class Request(unittest.TestCase):
    def test_what_a_forward_may_name(self) -> None:
        ok = LEASE.request(
            {"port": 80, "id": "a-1", "device": "lap1", "name": "api.example.com"}
        )
        self.assertEqual((ok["port"], ok["localhost"]), (80, False))
        for bad in (
            {"port": 0, "id": "a"},
            {"port": 70000, "id": "a"},
            {"port": "80", "id": "a"},
            {"port": 80, "id": "A"},
            {"port": 80, "id": "a", "device": "../x"},
            {"port": 80, "id": "a", "name": "bad name"},
        ):
            with self.assertRaises(N.Refused, msg=str(bad)):
                LEASE.request(bad)


if __name__ == "__main__":
    unittest.main()
