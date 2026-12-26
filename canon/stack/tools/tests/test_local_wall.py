"""A device that asks for it has a localhost of its own (frostline_forward_lease.LocalWall, frostline_nsd.wall_localhost). Kernel runs the real rules between
real cgroups, in a private user and network namespace: two devices and the machine, each a process in a scope of this account's systemd
(local_wall_agent.py). It skips where there is none, or no nft.
Run: python3 -m unittest canon/stack/tools/tests/test_local_wall.py"""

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
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.dirname(HERE)
sys.dont_write_bytecode = True
sys.path.insert(0, TOOLS)
import frostline_forward_lease as FL  # noqa: E402
import frostline_launch as FLA  # noqa: E402
import frostline_nsd as N  # noqa: E402

UNIT = "/user.slice/user-1001.slice/user@1001.service/app.slice/app-frostline.slice/ios-linux-app-x.service"


def scope(name: str) -> list[str]:
    return [
        "systemd-run",
        "--user",
        "--scope",
        "--quiet",
        "--collect",
        f"--unit={name}",
        "--",
    ]


def can_run() -> bool:
    if not os.access(FL.NFT, os.X_OK) or not shutil.which("systemd-run"):
        return False
    try:
        p = subprocess.run(
            [
                *scope(f"frostline-test-look-{os.getpid()}"),
                "unshare",
                "-Urn",
                FL.NFT,
                "list",
                "ruleset",
            ],
            capture_output=True,
            timeout=20,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return p.returncode == 0


class Side:
    def __init__(self, name: str, scratch: str, join: int | None) -> None:
        inside = (
            ["unshare", "-Urn"]
            if join is None
            else [
                "nsenter",
                "-t",
                str(join),
                "-U",
                "-n",
                "--preserve-credentials",
            ]
        )
        self.p = subprocess.Popen(
            [
                *scope(f"frostline-test-{name}-{os.getpid()}"),
                *inside,
                sys.executable,
                "-I",
                HERE + "/local_wall_agent.py",
                TOOLS,
                scratch,
            ],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )
        self.pid, self.group = self.read()

    def read(self) -> Any:  # noqa: ANN401  (JSON of the agent)
        assert self.p.stdout
        line = self.p.stdout.readline()
        if not line:
            raise AssertionError("this side of the test has ended")
        return json.loads(line)

    def tell(self, verb: str, *args: object) -> None:
        assert self.p.stdin
        self.p.stdin.write(json.dumps([verb, args]) + "\n")
        self.p.stdin.flush()

    def __call__(self, verb: str, *args: object) -> Any:  # noqa: ANN401
        self.tell(verb, *args)
        return self.read()

    def end(self) -> None:
        self.p.communicate(timeout=20)


@unittest.skipUnless(
    can_run(), "needs a systemd user manager, unprivileged namespaces and nft"
)
class Kernel(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, scratch, True)
        self.machine = Side("machine", scratch, None)
        self.addCleanup(self.machine.end)
        self.a = Side("phone-a", scratch, self.machine.pid)
        self.addCleanup(self.a.end)
        self.b = Side("phone-b", scratch, self.machine.pid)
        self.addCleanup(self.b.end)
        m = self.machine
        m("ip", "link", "set", "lo", "up")
        m("ip", "link", "add", "d0", "type", "dummy")
        m("ip", "addr", "add", "192.0.2.9/24", "dev", "d0")
        m("ip", "link", "set", "d0", "up")

    def test_a_device_reaches_its_own_servers_and_none_of_the_machine(self) -> None:
        m, a = self.machine, self.a
        ways = [
            ("127.0.0.1", 2222, "tcp"),
            ("::1", 2222, "tcp"),
            ("127.0.0.1", 2222, "udp"),
            ("::1", 2222, "udp"),
            ("192.0.2.9", 3333, "tcp"),  # the machine by its other address
        ]
        for way in ways[:4]:
            m("serve", *way)
        m("serve", "0.0.0.0", 3333)
        self.assertEqual([a("dial", *w) for w in ways], ["connected"] * 5)
        self.assertEqual(m("received", 2222), 2 * 2)
        self.assertTrue(m("hold", a.group))
        self.assertEqual([a("dial", *w) for w in ways], ["ConnectionRefusedError"] * 5)
        self.assertEqual(m("received", 2222), 0)
        self.assertEqual(
            [m("dial", *w) for w in ways],
            ["connected"] * 5,
            "the account's own programs",
        )
        for addr in ("127.0.0.1", "::1"):
            for kind in ("tcp", "udp"):
                with self.subTest(own=(addr, kind)):
                    port = a("serve", addr, 0, kind)
                    self.assertEqual(a("dial", addr, port, kind), "connected")
                    if kind == "udp":
                        self.assertEqual(a("received", port), 2)
                    else:  # Frostline and the account's tools dial a server in the device
                        self.assertEqual(m("dial", addr, port), "connected")
        self.assertFalse(m("hold"), "a tick writes nothing while all is there")

    def test_answers_leave_a_device(self) -> None:
        port = self.a("serve", "127.0.0.1", 0, "udp")
        self.machine("hold", self.a.group)
        self.machine("count_marked_answers")
        self.machine.tell("ask", "127.0.0.1", port)
        self.assertEqual(self.machine.read(), "asked")
        self.assertEqual(self.a("answer", port), "sent")
        self.assertEqual(self.machine.read(), "y")
        self.assertEqual(
            self.machine("marked_answers"),
            0,
            "the mark of the machine's own connection stays the machine's",
        )

    def test_names_and_forwards_go_on(self) -> None:
        m, a = self.machine, self.a
        for kind in ("tcp", "udp"):  # systemd-resolved, dnsmasq
            m("serve", "127.0.0.53", 53, kind)
        high = m("forward", "127.150.2.3", 3000)
        m("serve", "127.0.0.1", 3000)
        m("hold", a.group)
        self.assertEqual(a("dial", "127.0.0.53", 53), "connected")
        a("dial", "127.0.0.53", 53, "udp")
        self.assertEqual(m("received", 53), 2)
        self.assertEqual(m("asked", a.group), [True, []], "answered, so not refused")
        self.assertEqual(a("dial", "127.150.2.3", 3000), "connected")
        self.assertEqual(a("dial", "127.0.0.1", 3000), "ConnectionRefusedError")
        # `net forward --localhost`: the device's own localhost:3000 becomes the forward
        m("attach", a.group, "127.150.2.3", 3000, high)
        self.assertEqual(a("dial", "127.0.0.1", 3000), "connected")
        self.assertEqual(self.b("dial", "127.0.0.1", 3000), "connected", "no device")

    def test_a_port_that_a_forward_opened_is_told_no_more(self) -> None:
        m, a, b = self.machine, self.a, self.b
        m("serve", "127.0.0.1", 3000)
        m("serve", "127.0.0.1", 3001)
        for side in (a, b):
            m("hold", side.group)
            for port in (3000, 3001):
                side("dial", "127.0.0.1", port)
        both = [True, [["tcp", 3000, "localhost"], ["tcp", 3001, "localhost"]]]
        self.assertEqual(m("asked", a.group), both)
        high = m("forward", "127.150.2.3", 3000)
        self.assertEqual(m("asked", a.group), both, "at its address only")
        m("attach", a.group, "127.150.2.3", 3000, high)
        self.assertEqual(a("dial", "127.0.0.1", 3000), "connected")
        self.assertEqual(m("asked", a.group), [True, [["tcp", 3001, "localhost"]]])
        self.assertEqual(m("asked", b.group), both, "another device's forward")

    def test_two_devices_do_not_meet(self) -> None:
        m, a, b = self.machine, self.a, self.b
        self.assertTrue(m("hold", a.group))
        self.assertTrue(m("hold", b.group))
        numbers = m("there")[1]
        self.assertEqual(sorted(numbers), sorted([a.group[1:], b.group[1:]]))
        self.assertEqual(len(set(numbers.values())), 2)
        port = a("serve", "127.0.0.1", 0)
        self.assertEqual(a("dial", "127.0.0.1", port), "connected")
        self.assertEqual(b("dial", "127.0.0.1", port), "ConnectionRefusedError")
        port = b("serve", "127.0.0.1", 0)
        self.assertEqual(b("dial", "127.0.0.1", port), "connected")
        self.assertEqual(a("dial", "127.0.0.1", port), "ConnectionRefusedError")

    def test_what_a_device_asked_for_is_remembered_once_a_port(self) -> None:
        m, a, b = self.machine, self.a, self.b
        m("serve", "127.0.0.1", 3000)
        m("serve", "::1", 3001)
        m("serve", "127.0.0.1", 3002, "udp")
        self.assertEqual(m("asked", a.group), [False, []], "no wall yet")
        m("hold", a.group)
        m("hold", b.group)
        self.assertEqual(m("asked", a.group), [True, []])
        for _ in range(3):
            a("dial", "127.0.0.1", 3000)
        a("dial", "::1", 3001)
        a("dial", "127.0.0.1", 3002, "udp")
        self.assertEqual(
            a("dial", "127.0.0.1", 3999),
            "ConnectionRefusedError",
            "nobody listens there: no forward would help",
        )
        m("serve", "192.0.2.9", 3003)
        a("dial", "192.0.2.9", 3003)  # what an Expo packager writes into its links
        m("serve", "192.0.2.9", 3000)
        a("dial", "192.0.2.9", 3000)  # asked for in both ways: one row, localhost's
        want = [
            True,
            [
                ["tcp", 3000, "localhost"],
                ["tcp", 3001, "localhost"],
                ["tcp", 3003, "address"],
                ["udp", 3002, "localhost"],
            ],
        ]
        self.assertEqual(m("asked", a.group), want)
        self.assertEqual(m("asked", b.group), [True, []])
        self.assertEqual(m("asked", UNIT), [False, []])
        b.end()
        self.assertTrue(m("hold"))
        self.assertEqual(m("asked", a.group), want, "another device's end")
        self.assertEqual(m("asked", b.group), [False, []])

    def test_the_first_word_about_a_device_stands(self) -> None:
        """A device tree that asks for another one cannot open its own wall by it, and nobody believes in a wall that came too late."""
        m, a, b = self.machine, self.a, self.b
        m("serve", "127.0.0.1", 3000)
        self.assertIs(m("hold", a.group), True)
        self.assertIs(m("hold", a.group, False), False)
        self.assertEqual(a("dial", "127.0.0.1", 3000), "ConnectionRefusedError")
        self.assertIs(m("hold", b.group, False), False)
        self.assertIn("started without one", m("hold", b.group))
        self.assertEqual(b("dial", "127.0.0.1", 3000), "connected")

    def test_a_device_keeps_its_wall_when_the_file_about_it_is_lost(self) -> None:
        """The kernel's table still names it: another device's start, or a tick over a file that cannot be read, learns it from there."""
        m, a, b = self.machine, self.a, self.b
        m("serve", "127.0.0.1", 3000)
        m("hold", a.group)
        number = m("there")[1]
        m("lose", "{")
        self.assertFalse(m("hold"), "the table is as it should be")
        self.assertEqual(m("asked", a.group), [True, []], "and the file is there again")
        m("lose")
        self.assertFalse(
            m("hold"), "no file, although a device is up: looked for in the table"
        )
        self.assertEqual(m("asked", a.group), [True, []], "and the file is there again")
        m("nft", "flush ruleset")
        self.assertTrue(m("hold"), "so the table may go as well")
        self.assertEqual(a("dial", "127.0.0.1", 3000), "ConnectionRefusedError")
        m("lose")
        self.assertTrue(m("hold", b.group))
        for side in (a, b):
            self.assertEqual(side("dial", "127.0.0.1", 3000), "ConnectionRefusedError")
        self.assertEqual(m("there")[1] | number, m("there")[1], "with its old number")
        self.assertEqual(len(set(m("there")[1].values())), 2)
        m("lose", "[]")
        b.end()
        self.assertTrue(m("hold"), "one that ended is not kept")
        self.assertEqual(m("there")[1], number)

    def test_an_open_start_meanwhile_does_not_forget_the_walled_one(self) -> None:
        m, a, b = self.machine, self.a, self.b
        m("serve", "127.0.0.1", 3000)
        m("hold", a.group)
        m("lose")
        self.assertFalse(m("hold", b.group, False))
        self.assertEqual(m("asked", a.group), [True, []])
        m("nft", "flush ruleset")
        self.assertTrue(m("hold"))
        self.assertEqual(a("dial", "127.0.0.1", 3000), "ConnectionRefusedError")
        self.assertEqual(b("dial", "127.0.0.1", 3000), "connected")

    def test_a_port_that_a_container_publishes(self) -> None:
        """Its address translation sends the connection off this machine: to the container's address, not to a program here."""
        m, a = self.machine, self.a
        m("container", "198.51.100.7", 80)
        m(
            "nft",
            "add table ip published",
            "add chain ip published o { type nat hook output priority -100; }",
            "add rule ip published o ip daddr 192.0.2.9 tcp dport 5432 dnat to 198.51.100.7:80",
            "add rule ip published o ip daddr 192.0.2.9 tcp dport 53 dnat to 198.51.100.7:80",
        )
        self.assertEqual(a("dial", "192.0.2.9", 5432), "connected")
        m("hold", a.group)
        self.assertEqual(a("dial", "192.0.2.9", 5432), "ConnectionRefusedError")
        self.assertEqual(m("asked", a.group), [True, [["tcp", 5432, "address"]]])
        self.assertEqual(a("dial", "192.0.2.9", 53), "connected", "its DNS server")
        self.assertEqual(m("asked", a.group), [True, [["tcp", 5432, "address"]]])
        self.assertEqual(a("dial", "198.51.100.7", 80), "connected", "another machine")
        self.assertEqual(self.b("dial", "192.0.2.9", 5432), "connected", "no device")

    def test_a_datagram_to_everybody_reaches_nobody_here(self) -> None:
        """Broadcast, multicast and a subnet's own address end at sockets of this machine without being one of its addresses."""
        m, a = self.machine, self.a
        m("ip", "route", "add", "default", "dev", "d0")
        m("ip", "addr", "add", "2001:db8:5::9/64", "dev", "d0", "nodad")
        m("forwards_ipv6")
        m("serve", "0.0.0.0", 3333, "udp")
        m("serve", "::", 4444, "udp")
        m("join", "224.0.0.251", 5353)
        ways = [
            ("127.255.255.255", 3333),
            ("192.0.2.255", 3333),
            ("255.255.255.255", 3333),
            ("224.0.0.1", 3333, "d0"),
            ("ff02::1", 4444, "d0"),
            ("2001:db8:5::", 4444),
        ]
        reached = {}
        for wall in (False, True):
            if wall:
                m("hold", a.group)
            for side in (a, self.b):
                for way in ways:
                    side("cast", *way)
                    reached[wall, side is a, way[0]] = m("received", way[1])
            a("cast", "224.0.0.251", 5353, "d0")
            self.assertEqual(m("received", 5353), 1, "how a device finds others")
        self.assertEqual(
            {k for k, n in reached.items() if n},
            {k for k in reached if k[:2] != (True, True)},
            "all of them without a wall, and none with one",
        )
        # a machine that has a route for them only by interface
        for words in (
            ("route", "add", "ff00::/8", "dev", "d0", "table", "77"),
            ("rule", "add", "pref", "5", "lookup", "local"),
            ("rule", "del", "pref", "0"),
            ("rule", "add", "pref", "0", "oif", "d0", "lookup", "77"),
            ("rule", "add", "pref", "1", "to", "ff00::/8", "unreachable"),
        ):
            m("ip", "-6", *words)
        for side, got in ((self.b, 1), (a, 0)):
            side("cast", "ff02::1", 4444, "d0")
            self.assertEqual(m("received", 4444), got)

    def test_an_address_that_the_machine_translates_to_itself(self) -> None:
        """A cluster's service address, or a proxy that takes every connection: it is no address of the machine until it is translated."""
        m, a = self.machine, self.a
        m("ip", "route", "add", "198.51.100.0/24", "dev", "d0")
        m(
            "nft",
            "add table ip cluster",
            "add chain ip cluster o { type nat hook output priority -100; }",
            "add rule ip cluster o ip daddr 198.51.100.1 tcp dport 443 dnat to 192.0.2.9:6443",
            "add rule ip cluster o ip daddr 198.51.100.1 tcp dport 80 dnat to 127.0.0.1:7777",
        )
        m("serve", "192.0.2.9", 6443)
        a("serve", "127.0.0.1", 7777)
        self.assertEqual(a("dial", "198.51.100.1", 443), "connected")
        m("hold", a.group)
        self.assertEqual(a("dial", "198.51.100.1", 443), "ConnectionRefusedError")
        self.assertEqual(m("asked", a.group), [True, [["tcp", 443, "address"]]])
        self.assertEqual(self.b("dial", "198.51.100.1", 443), "connected", "no device")
        self.assertEqual(a("dial", "198.51.100.1", 80), "connected", "its own server")

    def test_a_machine_that_does_not_follow_its_loopback_connections(self) -> None:
        """Nothing tells the other end who called: a device gets no wall that is only said, and one that has a wall keeps it."""
        m, a, b = self.machine, self.a, self.b
        m("serve", "127.0.0.1", 3000)
        m("serve", "127.0.0.1", 3000, "udp")
        m("serve", "127.0.0.53", 53)
        port = a("serve", "127.0.0.1", 0)
        m("hold", a.group)
        m(
            "nft",
            "add table inet raw",
            "add chain inet raw o { type filter hook output priority -300; }",
            "add rule inet raw o oif lo notrack",
        )
        self.assertEqual(a("dial", "127.0.0.1", 3000), "ConnectionRefusedError")
        self.assertEqual(a("dial", "127.0.0.1", 3000, "udp"), "PermissionError")
        self.assertEqual(m("received", 3000), 0)
        self.assertEqual(a("dial", "127.0.0.53", 53), "connected", "names")
        m.tell("ask", "127.0.0.1", port, "tcp")
        self.assertEqual(m.read(), "asked", "into the device")
        self.assertEqual(a("answer", port), "sent")
        self.assertEqual(m.read(), "y", "and out of it")
        self.assertIn("does not keep track", m("hold", b.group))

    def test_a_machine_that_writes_over_the_marks(self) -> None:
        """The table is whole and says nothing of it: only a look from inside does."""
        m, a, b = self.machine, self.a, self.b
        for kind in ("tcp", "udp"):
            with self.subTest(kind):
                m(
                    "nft",
                    "add table inet other",
                    "flush table inet other",
                    "add chain inet other o { type filter hook output priority 50; }",
                    f"add rule inet other o meta l4proto {kind} ct mark set 1",
                )
                self.assertIn("writes over the marks", m("hold", a.group))
        m("nft", "delete table inet other")
        self.assertIs(m("hold", b.group), True)
        self.assertEqual(m("asked", b.group), [True, []], "the look is no app's")

    def test_a_forwards_address_without_the_forwards_guard(self) -> None:
        """A server on 0.0.0.0 answers at the forwards' addresses too."""
        m, a = self.machine, self.a
        m("serve", "0.0.0.0", 3333)
        self.assertEqual(a("dial", "127.150.1.1", 3333), "connected")
        m("hold", a.group)
        self.assertEqual(a("dial", "127.150.1.1", 3333), "ConnectionRefusedError")

    def test_the_port_that_a_program_of_the_machine_just_used(self) -> None:
        """The kernel remembers its exchange for a while, and a datagram from the same port would pass as a part of it."""
        m, a, b = self.machine, self.a, self.b
        m("serve", "127.0.0.1", 5555, "udp")
        m("hold", a.group)
        for side, got in ((b, "y"), (a, "ConnectionRefusedError")):
            side.tell("from_port", 40001, "127.0.0.1", 5555)
            self.assertEqual(side.read(), "asked")
            if side is b:
                m("answer", 5555)
            self.assertEqual(side.read(), got)
        self.assertEqual(m("received", 5555), 0)
        port = b("serve", "127.0.0.1", 0, "udp")  # and its answers go on
        a("serve", "127.0.0.1", port + 1 if port < 65535 else port - 1, "udp")
        m.tell("ask", "127.0.0.1", port + 1 if port < 65535 else port - 1)
        self.assertEqual(m.read(), "asked")
        a("answer", port + 1 if port < 65535 else port - 1)
        self.assertEqual(m.read(), "y")

    def test_a_call_to_itself_leaves_no_way_in(self) -> None:
        """The kernel remembers it for a while, and a server of the machine may start at one of its two ports meanwhile."""
        m, a = self.machine, self.a
        m("hold", a.group)
        for ends, theirs, src in (("server", 4101, 41001), ("caller", 41002, 4102)):
            with self.subTest(ends=ends):
                a("call_itself", max(theirs, src), min(theirs, src), ends)
                m("serve", "127.0.0.1", theirs)
                self.assertEqual(
                    a("dial", "127.0.0.1", theirs, "tcp", src), "ConnectionRefusedError"
                )
                self.assertEqual(m("dial", "127.0.0.1", theirs), "connected")
        with self.subTest("a call of the machine's, back at its port"):
            a("serve", "127.0.0.1", 4104)
            m.tell("ask", "127.0.0.1", 4104, "tcp", 41004)
            self.assertEqual(m.read(), "asked")
            a("answer", 4104)  # and it ends the connection first
            self.assertEqual(m.read(), "y")
            a("stop", 4104)
            m("serve", "127.0.0.1", 41004)
            time.sleep(1.1)  # sooner the kernel gives the pair of ports to nobody
            self.assertEqual(
                a("dial", "127.0.0.1", 41004, "tcp", 4104), "ConnectionRefusedError"
            )
        with self.subTest("the same, and its call was never answered"):
            m(
                "nft",
                "add table inet lost",
                "add chain inet lost i { type filter hook input priority 0; }",
                "add rule inet lost i tcp dport 4105 drop",
            )
            self.assertIn("Timeout", m("dial", "127.0.0.1", 4105, "tcp", 41005))
            m("nft", "delete table inet lost")
            m("serve", "127.0.0.1", 41005)
            self.assertEqual(
                a("dial", "127.0.0.1", 41005, "tcp", 4105), "ConnectionRefusedError"
            )
        with self.subTest("an answer to its own question"):
            a("serve", "127.0.0.1", 4103, "udp")
            a.tell("from_port", 41003, "127.0.0.1", 4103)
            self.assertEqual([a.read(), a.read()], ["asked", "TimeoutError"])
            m("serve", "127.0.0.1", 41003, "udp")
            a("answer", 4103)
            self.assertEqual(m("received", 41003), 0)

    def test_one_socket_that_several_threads_send_on(self) -> None:
        """All of its datagrams share one record, and with it the device's number."""
        m, a = self.machine, self.a
        m("ip", "route", "add", "198.51.100.0/24", "dev", "d0")
        m(
            "nft",
            "add table ip cluster",
            "add chain ip cluster o { type nat hook output priority -100; }",
            "add rule ip cluster o ip daddr 198.51.100.1 udp dport 53000 dnat to 192.0.2.9:5303",
        )
        m("hold", a.group)
        for addr, port, theirs in (
            ("127.0.0.1", 5301, 5301),
            ("192.0.2.9", 5302, 5302),
            ("198.51.100.1", 53000, 5303),
        ):
            with self.subTest(addr):
                m("serve", "0.0.0.0", theirs, "udp")
                self.b("dial", addr, port, "udp")
                self.assertGreater(m("received", theirs), 0, "it can be reached")
                a("flood", addr, port, 0.7)
                self.assertEqual(m("received", theirs), 0)

    def test_the_port_of_names_is_no_way_back(self) -> None:
        """A device whose account may open port 53 calls itself there, and then calls from there."""
        m, a = self.machine, self.a
        m("hold", a.group)
        a("serve", "127.0.0.1", 53, "udp")
        a.tell("from_port", 41006, "127.0.0.1", 53)
        self.assertEqual([a.read(), a.read()], ["asked", "TimeoutError"])
        m("serve", "127.0.0.1", 41006, "udp")
        a("answer", 53)
        self.assertEqual(m("received", 41006), 0)

    def test_two_ports_that_a_device_used_with_itself(self) -> None:
        """Whoever has them next is no part of that device: the machine's programs go on, and another device stays outside."""
        m, a, b = self.machine, self.a, self.b
        m("hold", a.group)
        m("hold", b.group)
        for src, port in ((41007, 4107), (41008, 4108), (41009, 4109)):
            a("serve", "127.0.0.1", port, "udp")
            a.tell("from_port", src, "127.0.0.1", port)
            self.assertEqual([a.read(), a.read()], ["asked", "TimeoutError"])
            a("stop", port)
        for theirs, src in (
            (41007, 4107),
            (4109, 41009),
        ):  # against its way, and along it
            m("serve", "127.0.0.1", theirs, "udp")
            self.assertEqual(m("dial", "127.0.0.1", theirs, "udp", src), "connected")
            self.assertEqual(m("received", theirs), 2)
        a("serve", "127.0.0.1", 41008, "udp")
        self.assertNotEqual(b("dial", "127.0.0.1", 41008, "udp", 4108), "connected")
        self.assertEqual(a("received", 41008), 0)

    def test_a_look_from_inside_that_says_nothing_is_no_good_one(self) -> None:
        for name, ends in (("killed", signal.SIGKILL), ("stopped", signal.SIGSTOP)):
            with self.subTest(name):
                self.assertIn("look", self.machine("look_that", ends, self.a.group))

    def test_its_own_server_answers_from_a_translated_address(self) -> None:
        """The answer has another sender than the device's socket waits for when the wall sees it."""
        m, a = self.machine, self.a
        port = a("serve", "127.0.0.1", 0, "udp")
        m(
            "nft",
            "add table ip led",
            "add chain ip led o { type nat hook output priority -100; }",
            f"add rule ip led o udp dport 7777 dnat to 127.0.0.1:{port}",
        )
        m("hold", a.group)
        self.assertEqual(a("ask_own", "127.0.0.1", 7777, port), "y")

    def test_a_device_that_does_not_ask_is_open(self) -> None:
        """As in Apple's simulator, and beside one that asked."""
        m, a, b = self.machine, self.a, self.b
        m("serve", "127.0.0.1", 3000)
        self.assertFalse(m("hold", a.group, False))
        self.assertIsNone(m("there"), "nobody asked: no table")
        self.assertFalse(m("hold"))
        self.assertIsNone(m("there"))
        m("hold", b.group)
        self.assertFalse(m("hold"))
        self.assertEqual(a("dial", "127.0.0.1", 3000), "connected")
        self.assertEqual(m("asked", a.group), [False, []])
        self.assertEqual(b("dial", "127.0.0.1", 3000), "ConnectionRefusedError")

    def test_a_tick_puts_the_wall_back(self) -> None:
        m, a = self.machine, self.a
        m("serve", "127.0.0.1", 3000)
        m("hold", a.group)
        table = "inet " + FL.LOCAL_TABLE
        for name, gone in (
            ("an nftables reload", ["flush ruleset"]),
            ("its devices lost", [f"flush map {table} phones"]),
            ("its last rule lost", [f"flush chain {table} in"]),
            (
                "other rules",
                [
                    f"flush chain {table} in",
                    f'add rule {table} in counter comment "local:000000000000"',
                ],
            ),
        ):
            with self.subTest(name):
                m("nft", *gone)
                self.assertEqual(a("dial", "127.0.0.1", 3000), "connected")
                self.assertTrue(m("hold"))
                self.assertEqual(a("dial", "127.0.0.1", 3000), "ConnectionRefusedError")
                self.assertFalse(m("hold"))
        port = a("serve", "127.0.0.1", 0)
        for name in ("own", "walled"):  # an app loses its own servers with the first
            with self.subTest("nobody in a set", name=name):
                m("nft", f"flush set {table} {name}")
                self.assertTrue(m("hold"))
                self.assertEqual(a("dial", "127.0.0.1", port), "connected")
                self.assertFalse(m("hold"))

    def test_a_device_that_ended_leaves_nothing(self) -> None:
        m = self.machine
        m("hold", self.a.group)
        m("hold", self.b.group)
        self.b.end()
        self.assertTrue(m("hold"))
        self.assertEqual(list(m("there")[1]), [self.a.group[1:]])
        self.assertFalse(m("hold"))
        self.a.end()
        self.assertTrue(m("hold"))
        self.assertIsNone(m("there"), "the last one that asked: the table goes too")
        self.assertFalse(m("hold"))


class Units(unittest.TestCase):
    def test_only_the_look_from_inside_counts(self) -> None:
        """Anybody on the machine may knock at the servers that it opens for a moment."""
        for kind in (socket.SOCK_STREAM, socket.SOCK_DGRAM):
            with self.subTest(kind):
                server = FL.LocalWall._server("127.0.0.1", kind)
                assert server is not None
                self.addCleanup(server.close)
                for word in (b"", b"a stranger"):
                    with socket.socket(socket.AF_INET, kind) as c:
                        c.connect(server.getsockname())
                        c.send(word)
                self.assertFalse(FL.LocalWall._heard(server, b"ours"))
                for word in (b"a stranger", b"ours"):
                    with socket.socket(socket.AF_INET, kind) as c:
                        c.connect(server.getsockname())
                        c.send(word)
                self.assertTrue(FL.LocalWall._heard(server, b"ours"))
        self.assertIsNone(FL.LocalWall._server("192.0.2.77", socket.SOCK_STREAM))

    def test_only_a_launch_unit_is_a_device(self) -> None:
        self.assertEqual(FL.launch_unit(UNIT), UNIT[1:])
        self.assertEqual(FL.launch_unit(UNIT + "/child"), UNIT[1:])
        for other in (
            "/user.slice/user-1001.slice/session-3.scope",
            UNIT.rpartition("/")[0],
            UNIT.replace("ios-linux-app-x.service", "frostline-helper-x-run.scope"),
        ):
            self.assertIsNone(FL.launch_unit(other))
            with self.assertRaisesRegex(FL.Refused, "is no launch unit"):
                FL.LocalWall(state="/nonexistent/state").hold(other, own=True)

    def test_where_nobody_asks_a_tick_does_nothing(self) -> None:
        """No nftables, no lock: only a look at which devices there are. Without the file about them, after a boot, one look at the table."""
        with tempfile.TemporaryDirectory() as d:
            state = Path(d, "state")
            wall = FL.LocalWall(nft="/bin/true", lock=d + "/lock", state=str(state))
            with mock.patch.object(wall, "there", return_value=None) as there:
                for _ in range(3):
                    self.assertFalse(wall.hold())
            there.assert_called_once()
            wall.nft = "/nonexistent/nft"
            state.unlink()
            self.assertFalse(wall.hold(), "and none where nftables is not installed")
            self.assertEqual(state.read_text(), "{}")
            state.unlink()
            with mock.patch.object(FL.FWD, "cgroup_id", return_value=7):
                self.assertFalse(wall.hold(UNIT), "a start that does not ask")
            self.assertEqual(
                json.loads(state.read_text()),
                {"7": [UNIT[1:], FL.LOCAL_MARK | 7, True]},
            )
            os.unlink(d + "/lock")
            was = state.stat().st_mtime_ns
            self.assertFalse(wall.hold())
            self.assertEqual(os.listdir(d), ["state"])
            self.assertEqual(state.stat().st_mtime_ns, was)
            state.write_text("{")
            wall.nft = "/bin/true"
            with mock.patch.object(wall, "there", return_value=None) as there:
                self.assertFalse(wall.hold())
                self.assertFalse(wall.hold())
            there.assert_called_once()  # a file that cannot be read is mended
            self.assertEqual(state.read_text(), "{}")


class Service(unittest.TestCase):
    prove: mock.Mock

    def setUp(self) -> None:
        self.prove = mock.Mock()

    def wall(
        self,
        starting: str | None = None,
        own: bool = False,
        nft: bool = True,
        has: bool = True,
    ) -> str:
        """what frostline_nsd.wall_localhost says on stderr; what it answers is in self.walled. HAS: the device has its wall already"""
        said = io.StringIO()
        self.walled = ""
        with (
            tempfile.TemporaryDirectory() as d,
            mock.patch.object(N, "LOCAL_WHY", d + "/why"),
            mock.patch.object(N, "forwards_guarded", return_value=nft),
            mock.patch.object(FL.LocalWall, "hold", self.hold),
            mock.patch.object(FL.LocalWall, "prove", self.prove),
            mock.patch.object(
                FL.LocalWall, "walled", lambda _, unit: has and f"has {unit}" or ""
            ),
            contextlib.redirect_stderr(said),
        ):
            self.walled = N.wall_localhost(starting, own=own)
        return said.getvalue()

    def test_a_start_says_whether_it_asks_and_a_tick_holds_every_one(self) -> None:
        self.hold = mock.Mock(return_value=True)
        for starting, own in ((UNIT, False), (UNIT, True), (None, False)):
            self.assertEqual(self.wall(starting, own=own), "")
            # the wall that the device has says it, not this request: a second tree of a walled device asks for nothing
            self.assertEqual(self.walled, f"has {UNIT}" if starting else "")
        self.assertEqual(
            [c.args for c in self.hold.call_args_list],
            [(UNIT, False), (UNIT, True), ()],
        )
        self.prove.assert_called_once_with(UNIT)  # by the one that asks
        with (
            mock.patch.object(N, "guard_forwards"),
            mock.patch.object(N, "refuse_cloud"),
            mock.patch.object(N, "wall_localhost") as wall,
            mock.patch.object(N.ARB, "reconcile"),
            mock.patch.object(N.ARB, "pressure_due", return_value=False),
        ):
            N.tick_work()
        wall.assert_called_once_with()

    def test_asked_for_and_not_to_be_had_the_device_does_not_start(self) -> None:
        self.hold = mock.Mock(side_effect=FL.Refused("forward-firewall", "nft: no"))
        with self.assertRaisesRegex(N.Refused, "the app was not started.*: nft: no"):
            self.wall(UNIT, own=True)
        with self.assertRaisesRegex(N.Refused, "nft is missing .sudo apt install"):
            self.wall(UNIT, own=True, nft=False)
        self.assertIn("not noted whose localhost", self.wall(UNIT, has=False))
        self.assertEqual(self.walled, "")
        self.assertIn(
            "a device that asked for a localhost of its own can reach this machine's local services: Refused: nft: no",
            self.wall(),
        )
        self.hold = mock.Mock(return_value=False)
        self.assertEqual(self.wall(UNIT, nft=False), "", "nobody asked")
        self.prove = mock.Mock(side_effect=FL.Refused("own-localhost", "it is open"))
        with self.assertRaisesRegex(N.Refused, "the app was not started.*: it is open"):
            self.wall(UNIT, own=True)

    def test_a_second_tree_of_a_walled_device_never_starts_without_its_walls(
        self,
    ) -> None:
        """it says nothing of the wall; when the look at the table fails, the state says whose tree it is, and without a state the table"""
        walled, other = (UNIT[1:], 7), (UNIT[1:] + "x", 8)
        for state, table, starts in (
            ({"7": [*walled, False]}, None, False),
            ({"7": [*walled, True]}, None, True),
            ({"8": [*other, False]}, None, True),
            (None, ("word", dict([walled])), False),
            (None, ("word", dict([other])), True),
            (None, None, True),
        ):
            with (
                self.subTest(state=state, table=table),
                tempfile.TemporaryDirectory() as d,
                mock.patch.object(N, "forwards_guarded", return_value=True),
                mock.patch.object(FL.LocalWall, "hold", side_effect=OSError("full")),
                mock.patch.object(FL.LocalWall, "there", return_value=table),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                if state is not None:
                    Path(d, "state").write_text(json.dumps(state))
                real = FL.LocalWall(state=d + "/state")
                with mock.patch.object(FL, "LocalWall", return_value=real):
                    if starts:
                        self.assertEqual(N.wall_localhost(UNIT), "")
                    else:
                        with self.assertRaisesRegex(N.Refused, "was not started.*full"):
                            N.wall_localhost(UNIT)

    def test_a_walled_device_is_known_by_its_own_unit(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            wall = FL.LocalWall(state=d + "/state")
            state = {"7": [UNIT[1:], 7, False], "8": [UNIT[1:] + "x", 8, True]}
            Path(d, "state").write_text(json.dumps(state))
            self.assertEqual(wall.walled(UNIT + "/below"), UNIT[1:])
            self.assertEqual(wall.walled(UNIT + "x"), "", "it asked for none")
            self.assertEqual(wall.walled("/user.slice/somebody.scope"), "")

    def test_a_tree_has_its_wall_before_any_of_its_code_runs(self) -> None:
        source = Path(N.__file__).read_text()
        spawn = source[source.index("def op_spawn(") :]
        call = ' = wall_localhost(peer.cgroup, own=localhost == "own")\n'
        self.assertLess(spawn.index(call), spawn.index("pid = fork_apart() if "))

    def test_only_a_device_of_the_askers_own_is_told_of(self) -> None:
        peer = mock.Mock(uid=1001, device=False)
        unit = UNIT.rpartition("/")[2]
        with (
            mock.patch.object(N, "forwards_guarded", return_value=True),
            mock.patch.object(FL.LocalWall, "asked") as asked,
        ):
            asked.return_value = (True, [("tcp", 3000, "localhost")])
            said = N.op_localhost_asked(mock.Mock(), peer, {"unit": unit}, [])
            self.assertEqual(
                said,
                {"ok": True, "walled": True, "ports": [("tcp", 3000, "localhost")]},
            )
            self.assertEqual(asked.call_args.args, (UNIT,), "in the asker's own slice")
            asked.side_effect = FL.Refused("forward-firewall", "no table")
            said = N.op_localhost_asked(mock.Mock(), peer, {"unit": unit}, [])
            self.assertEqual(said, {"ok": True, "walled": False, "ports": []})
            for bad in (None, 3, "x.service", "../" + unit, unit + "/child", ""):
                with self.subTest(bad), self.assertRaises(N.Refused):
                    N.op_localhost_asked(mock.Mock(), peer, {"unit": bad}, [])
        allowed = N.OPS["localhost.asked"].who
        self.assertTrue(allowed(peer))
        self.assertFalse(allowed(mock.Mock(uid=1001, device=True)), "a device")
        self.assertFalse(allowed(mock.Mock(uid=0, device=False)))


class Launcher(unittest.TestCase):
    def test_the_word_reaches_the_service(self) -> None:
        with mock.patch.object(FLA, "run_through_service", return_value=0) as run:
            FLA.op_tree(["--env", "A=1", "--", "w.py", "x"])
            FLA.op_tree(["--own-localhost", "--env", "A=1", "--", "w.py", "x"])
            FLA.op_tree(["--own-localhost", "--", "w.py", "--own-localhost"])
            for bad in (["--own-localhost"], ["--", "w.py"][:1]):
                with self.assertRaises(FLA.Refused):
                    FLA.op_tree(bad)
        self.assertEqual(
            [(c.args, c.kwargs) for c in run.call_args_list],
            [
                (("tree", ["w.py", "x"]), {"tree_env": {"A": "1"}, "localhost": None}),
                (
                    ("tree", ["w.py", "x"]),
                    {"tree_env": {"A": "1"}, "localhost": "own"},
                ),
                (
                    ("tree", ["w.py", "--own-localhost"]),
                    {"tree_env": {}, "localhost": "own"},
                ),
            ],
        )


if __name__ == "__main__":
    unittest.main()
