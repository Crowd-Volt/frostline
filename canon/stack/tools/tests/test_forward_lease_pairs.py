"""A forward lease admits only its own pair: new connections to a device address are received only on a live lease's exact
ADDR:HIGH, whose listener holds it, and that admission is added and removed with the lease's DNAT in one nft transaction.

KernelPairs runs the real Firewall and listener in a private user and net namespace (`unshare -Urn`, forward_pairs_kernel.py) with two
members' leases and moves the sockets member A holds (an accepted connection, the listener itself) onto member B's device address;
it skips where unprivileged namespaces or nft are missing. The other cases read the nft scripts a recording Firewall writes.
Run: python3 -m unittest canon/stack/tools/tests/test_forward_lease_pairs.py"""

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from collections.abc import Callable
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
TOOLS = os.path.join(HERE, "..")
sys.dont_write_bytecode = True
sys.path.insert(0, TOOLS)
import frostline_forward as F  # noqa: E402
import frostline_forward_lease as FL  # noqa: E402

ME, START = os.getpid(), F._pid_start(os.getpid())


class Fake(FL.Firewall):
    """the table as lists; nft is recorded, never run"""

    def __init__(
        self,
        rows: list[tuple[str, int, str]],
        alive: Callable[[tuple], bool] | None = None,
    ) -> None:
        self.dir = tempfile.mkdtemp()
        super().__init__(
            nft="/nonexistent/nft",
            lock=os.path.join(self.dir, "lock"),
            alive=alive or FL.tag_alive,
        )
        self.rows, self.scripts = list(rows), []

    def __del__(self) -> None:
        shutil.rmtree(self.dir, ignore_errors=True)

    def run(self, args: list[str], script: str | None = None) -> str:
        if script is not None:
            self.scripts.append(script)
        if args[:2] == ["-j", "list"]:
            return json.dumps(
                {"nftables": [{"table": {"family": "ip", "name": FL.TABLE}}]}
            )
        return ""

    def rules(self) -> list[tuple[str, int, str]]:
        return list(self.rows)


GUARD = [("fwd_in", 1, FL.GUARD), ("fwd_in", 2, FL.GUARD), ("fwd_in", 3, FL.GUARD)]


def tag(
    uid: int, addr: str, port: int, high: int, pid: int = ME, start: object = START
) -> str:
    return FL.make_tag(uid, addr, port, high, pid, start)


class Rules(unittest.TestCase):
    def test_a_lease_adds_its_dnat_and_its_admission_in_one_transaction(self) -> None:
        fw = Fake(GUARD)
        t = fw.activate(1001, "127.150.7.9", 8081, 40777, ME, START)
        self.assertEqual(len(fw.scripts), 1)
        s = fw.scripts[0]
        self.assertIn(
            f'fwd_nat ip daddr 127.150.7.9 tcp dport 8081 dnat to 127.150.7.9:40777 comment "{t}"',
            s,
        )
        self.assertIn(
            f"insert rule ip {FL.TABLE} fwd_in ip daddr 127.150.7.9 tcp dport 40777 ct state new"
            f' socket mark {FL.SOCKET_MARK} accept comment "{t}"',
            s,
        )

    def test_the_guard_admits_no_socket_by_its_mark_alone(self) -> None:
        rules = Fake([])._guard_rules()
        self.assertNotIn("socket mark", rules)
        self.assertNotIn("accept", rules)
        self.assertEqual(rules.count(FL.DEV_RANGE), FL.GUARD_RULES)

    def test_a_lease_ends_with_both_rules_in_one_transaction(self) -> None:
        t = tag(1001, "127.150.7.9", 8081, 40777)
        other = tag(1002, "127.151.7.9", 8081, 40778)
        fw = Fake(
            GUARD
            + [
                ("fwd_nat", 7, t),
                ("fwd_in", 8, t),
                ("fwd_nat", 9, other),
                ("fwd_in", 10, other),
            ]
        )
        fw.deactivate(t)
        self.assertEqual(
            fw.scripts,
            [
                f"delete rule ip {FL.TABLE} fwd_nat handle 7\ndelete rule ip {FL.TABLE} fwd_in handle 8\n"
            ],
        )

    def test_a_lease_without_its_admission_is_not_present(self) -> None:
        t = tag(1001, "127.150.7.9", 8081, 40777)
        self.assertTrue(Fake(GUARD + [("fwd_nat", 7, t), ("fwd_in", 8, t)]).present(t))
        self.assertFalse(Fake(GUARD + [("fwd_nat", 7, t)]).present(t))
        self.assertFalse(Fake(GUARD + [("fwd_in", 8, t)]).present(t))

    def test_every_guard_tick_removes_a_dead_holders_rules(self) -> None:
        dead = tag(1001, "127.150.7.9", 8081, 40777, pid=ME, start="not-this-start")
        live = tag(1002, "127.151.7.9", 8081, 40778)
        fw = Fake(
            GUARD
            + [
                ("fwd_nat", 7, dead),
                ("fwd_in", 8, dead),
                ("fwd_nat", 9, live),
                ("fwd_in", 10, live),
            ]
        )
        fw.guard_up()
        self.assertEqual(
            fw.scripts,
            [
                f"delete rule ip {FL.TABLE} fwd_nat handle 7\ndelete rule ip {FL.TABLE} fwd_in handle 8\n"
            ],
        )

    def test_the_mark_only_guards_rules_go_and_a_live_lease_stays(self) -> None:
        live = tag(1001, "127.150.7.9", 8081, 40777)
        old = [
            ("fwd_nat", 4, live),
            ("fwd_in", 5, live),
            ("fwd_in", 1, FL.OLD_GUARD),
            ("fwd_in", 2, FL.OLD_GUARD),
            ("fwd_in", 3, FL.OLD_GUARD),
        ]
        fw = Fake(old)
        fw.guard_up()
        s = fw.scripts[-1]
        self.assertNotIn("delete table", s)  # the live lease's rules are not cut
        for h in (1, 2, 3):
            self.assertIn(f"delete rule ip {FL.TABLE} fwd_in handle {h}\n", s)
        self.assertNotIn("handle 4", s)
        self.assertNotIn("handle 5", s)
        self.assertEqual(s.count(f'comment "{FL.GUARD}"'), FL.GUARD_RULES)


class Service(unittest.TestCase):
    """the namespace service asserts the guard itself, with or without a live lease (frostline_nsd.guard_forwards)"""

    @classmethod
    def setUpClass(cls) -> None:
        import frostline_nsd

        cls.N = frostline_nsd

    def setUp(self) -> None:  # a tick reads nothing of this machine's own service
        copy = mock.patch.object(self.N, "RESOLVER_COPY", "/nonexistent/conf")
        copy.start()
        self.addCleanup(copy.stop)

    def test_the_service_asserts_the_guard_before_it_serves_anyone(self) -> None:
        order: list[str] = []
        N = self.N
        with (
            mock.patch.object(N, "check_root_path"),
            mock.patch.object(N.os, "geteuid", return_value=0),
            mock.patch.object(N, "SERVE_PID", None),
            mock.patch.object(N, "SERVER_PID", None),
            mock.patch.object(
                N,
                "listening_sockets",
                side_effect=lambda *a: order.append("listen") or [],
            ),
            mock.patch.object(
                N, "guard_forwards", side_effect=lambda: order.append("guard")
            ),
            mock.patch.object(
                N.signal, "signal", side_effect=RuntimeError("stop here")
            ),
            self.assertRaises(RuntimeError),
        ):
            N.serve()
        self.assertEqual(
            order, ["listen", "guard"]
        )  # before reap() is installed and before the first request

    def test_the_boot_verb_asserts_the_guard_and_says_when_it_cannot(self) -> None:
        N = self.N
        with (
            mock.patch.object(N.os, "geteuid", return_value=0),
            mock.patch.object(FL.Firewall, "guard_up") as up,
        ):
            self.assertEqual(N.main(["forward-guard"]), 0)
        up.assert_called_once_with()
        with (
            mock.patch.object(N.os, "geteuid", return_value=0),
            mock.patch.object(FL.Firewall, "guard_up", side_effect=OSError("no nft")),
            mock.patch("sys.stderr", new_callable=io.StringIO) as err,
        ):
            self.assertEqual(
                N.main(["forward-guard"]), 2
            )  # the boot unit's journal says it
        self.assertIn("forward guard: no nft", err.getvalue())

    def test_a_team_box_starts_nothing_while_the_guard_is_not_confirmed(self) -> None:
        N = self.N
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        nft = os.path.join(d, "nft")
        with open(nft, "w") as f:
            f.write(
                "#!/bin/sh\necho 'Error: Could not process rule: No such file or directory' >&2\nexit 1\n"
            )
        os.chmod(nft, 0o755)
        real = FL.Firewall
        failing = mock.patch.object(
            FL, "Firewall", lambda: real(nft=nft, lock=os.path.join(d, "lock"))
        )  # a real Firewall on an nft that fails every call
        with (
            mock.patch.object(N, "FORWARD_NFT", nft),
            mock.patch.object(N.ARB, "is_team_box", return_value=True),
            mock.patch.object(N, "GUARD_FAILED", ""),
            mock.patch.object(
                N, "make_account_dir", side_effect=AssertionError("built")
            ),
            mock.patch("sys.stderr", new_callable=io.StringIO),
        ):
            with failing:
                N.guard_forwards()  # the start's or a tick's assertion failed
                with self.assertRaises(N.Refused) as refused:
                    N.ensure_ns(
                        1003, 1003, "a", ""
                    )  # ns.up and the core's start both come here
            self.assertEqual(refused.exception.code, "forward-guard")
            self.assertIn("not in place", str(refused.exception))
            with (
                mock.patch.object(FL.Firewall, "guard_up"),
                self.assertRaisesRegex(AssertionError, "built"),
            ):
                N.ensure_ns(
                    1003, 1003, "a", ""
                )  # asserted again on the next start: the namespace is made
            self.assertEqual(N.GUARD_FAILED, "")
            with (
                mock.patch.object(N, "FORWARD_NFT", os.path.join(d, "missing")),
                self.assertRaises(N.Refused) as gone,
            ):
                N.ensure_ns(
                    1003, 1003, "a", ""
                )  # no nft at all: refused the same way, and said
            self.assertEqual(gone.exception.code, "forward-guard")
            self.assertIn("nftables", str(gone.exception))
        with (
            mock.patch.object(N.ARB, "is_team_box", return_value=False),
            mock.patch.object(N, "GUARD_FAILED", "nft gone"),
            mock.patch.object(N, "FORWARD_NFT", "/nonexistent/nft"),
        ):
            N.require_forward_guard()  # one account: no other member to reach its devices

    def test_every_tick_asserts_the_guard_without_a_lease(self) -> None:
        N = self.N
        with (
            mock.patch.object(N, "forwards_guarded", return_value=True),
            mock.patch.object(N.ARB, "limits_due", return_value=False),
            mock.patch.object(N.ARB, "BUILD_LEASE", "/nonexistent/build.json"),
            mock.patch.object(N.ARB, "pressure_due", return_value=False),
        ):
            self.assertTrue(
                N.tick_due()
            )  # nothing else waits on time: the guard still does
        with (
            mock.patch.object(N, "guard_forwards") as guard,
            mock.patch.object(N, "keep_table"),
            mock.patch.object(N.ARB, "reconcile"),
            mock.patch.object(N.ARB, "pressure_due", return_value=False),
        ):
            N.tick_work()
        guard.assert_called_once_with()

    def test_a_guard_that_cannot_be_asserted_is_said_and_the_service_goes_on(
        self,
    ) -> None:
        class Broken(FL.Firewall):
            def guard_up(self) -> None:
                raise FL.Refused("forward-firewall", "nft: Operation not permitted")

        N = self.N
        with (
            mock.patch.object(N, "forwards_guarded", return_value=True),
            mock.patch.object(FL, "Firewall", Broken),
            mock.patch("sys.stderr") as err,
        ):
            N.guard_forwards()
        self.assertIn(
            "forward guard: nft: Operation not permitted",
            "".join(c.args[0] for c in err.write.call_args_list),
        )
        with (
            mock.patch.object(N, "forwards_guarded", return_value=False),
            mock.patch.object(FL, "Firewall") as fw,
        ):
            N.guard_forwards()  # no nftables: nothing to assert (a lease is refused as unsupported)
        fw.assert_not_called()
        self.assertEqual(N.FORWARD_NFT, FL.NFT)


class LocalhostSweep(unittest.TestCase):
    def test_only_app_unit_folders_are_read_and_a_vanished_one_is_gone(self) -> None:
        root = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, root, True)
        unit = os.path.join(
            root,
            "user.slice/user-1001.slice/user@1001.service/app.slice/ios-linux-app-x.service",
        )
        deep = os.path.join(unit, "member-made")
        os.makedirs(deep)
        live, below = os.stat(unit).st_ino, os.stat(deep).st_ino
        guards = [
            ("ip", 1, f"fwd-local:{live}:8081"),
            ("ip", 2, f"fwd-local:{below}:8082"),
            ("ip", 3, "fwd-local:99999999:8083"),
        ]
        with (
            mock.patch.object(
                FL,
                "APP_UNITS",
                root + "/user.slice/user-*.slice/user@*.service/app.slice/*.service",
            ),
            mock.patch.object(
                FL.os,
                "walk",
                side_effect=AssertionError("no walk of the whole cgroup tree"),
            ),
        ):
            out = FL.Firewall.stale_localhost_rules(guards, current=0)
        self.assertEqual(
            out,
            [
                f"delete rule ip {FL.TABLE} fwd_out handle 2\n",
                f"delete rule ip {FL.TABLE} fwd_out handle 3\n",
            ],
        )


def namespaces_with_nft() -> bool:
    if not shutil.which("unshare") or not os.access(FL.NFT, os.X_OK):
        return False
    try:
        return (
            subprocess.run(
                ["unshare", "-Urn", FL.NFT, "list", "ruleset"],
                capture_output=True,
                timeout=20,
            ).returncode
            == 0
        )
    except (OSError, subprocess.TimeoutExpired):
        return False


@unittest.skipUnless(
    namespaces_with_nft(), "needs unprivileged user and net namespaces and nft"
)
class KernelPairs(unittest.TestCase):
    def test_a_member_receives_nothing_on_another_members_device_address(self) -> None:
        scratch = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, scratch, True)
        p = subprocess.run(
            [
                "unshare",
                "-Urn",
                sys.executable,
                "-I",
                os.path.join(HERE, "forward_pairs_kernel.py"),
                TOOLS,
                scratch,
            ],
            capture_output=True,
            text=True,
            timeout=120,
        )
        self.assertEqual(p.returncode, 0, p.stderr)
        got = json.loads(p.stdout.strip().splitlines()[-1])
        self.assertEqual(
            got,
            {
                "b_own_forward": "received",  # a lease's own path works
                "a_child_moved": "moved",  # an accepted connection can be rebound: the kernel allows it
                "b_unrouted_port_to_a_child": "refused",  # ... and receives nothing on B's address
                "a_listener_moved": "bind-refused",  # the listener is bound explicitly: it cannot leave its pair
                "b_unrouted_port_to_a_listener": "bind-refused",
                "a_child_on_b_admitted_pair": "bind-refused",  # B's admitted pair is held by B's listener
                "b_ended_forward_to_a_child": "refused",  # B's forward ended: its port admits nothing
                "a_kept_listener_after_end": "refused",  # A's lease ended: the listener A keeps admits nothing
                "rules_left": "0",
                "boot_before_guard": "received",  # no table: any socket on B's address gets B's device's connection
                "boot_after_guard": "refused",  # what the service asserts at its start
                "flush_before_guard": "received",
                "flush_after_guard": "refused",  # ... and on every tick
                "kit_switch_before_guard": "received",  # the earlier guard admits a marked socket anywhere
                "kit_switch_after_guard": "refused",
                "kit_switch_old_guard_left": "0",
                "lease_kept_through_old_guard_repair": "present",  # an old worker's guard rules go, a live lease stays
                "lease_reached_after_repair": "received",
                "dead_worker_pair_before_tick": "received",  # a killed worker's admission still admits a marked socket
                "dead_worker_pair_after_tick": "refused",  # the service's tick removes what no live worker holds
                "dead_worker_rules_left": "0",
                "last_free_port_found": "40003",  # one free port of the range is enough
            },
        )


if __name__ == "__main__":
    unittest.main()
