"""frostline_arbiter.op_boost_lease: the box's launch-boost tokens for `--cpus share` devices (DESIGN-share-launch-boost.md). The service's
worker runs here against a socketpair; the token locks are the test's own.
Run: python3 -m unittest canon/stack/tools/tests/test_boost_lease.py"""

import contextlib
import io
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Generator
from pathlib import Path
from typing import Any
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.dont_write_bytecode = True
sys.path.insert(0, str(TOOLS))
import frostline_arbiter as ARB  # noqa: E402
import frostline_nsd as N  # noqa: E402
import frostline_nsproto as proto  # noqa: E402

ME = os.getuid()


@contextlib.contextmanager
def box(tokens: int = 1, ttl: float = 5.0) -> Generator[str]:
    """a personal box (no registry) with TOKENS launch boosts that last TTL seconds; the locks in a scratch folder"""
    with (
        tempfile.TemporaryDirectory() as d,
        mock.patch.object(ARB, "REGISTRY", os.path.join(d, "team.json")),
        mock.patch.object(ARB, "BOOST_DIR", os.path.join(d, "boost")),
        mock.patch.object(ARB, "BOOST_TTL_S", ttl),
        mock.patch.object(ARB, "BOOST_TICK_S", 0.02),
        mock.patch.object(ARB, "BOOST_SWITCH", os.path.join(d, "share-boost")),
        mock.patch.object(ARB, "BOOST_SWITCH_OWNER", ME),
        mock.patch.object(ARB, "boost_tokens", return_value=tokens),
    ):
        yield d


def ask(
    uid: int = ME, device: object = "d1", pidfd: int | None = None
) -> tuple[socket.socket, threading.Thread]:
    """the service's side of one connection on its own thread; returns the caller's end"""
    mine, theirs = socket.socketpair()
    p = N.Peer(
        os.getpid(), uid, uid, os.pidfd_open(os.getpid()) if pidfd is None else pidfd
    )
    p.device = False

    def run() -> None:
        try:
            ARB.op_boost_lease(theirs, p, {"device": device}, [])
        except N.Refused as e:
            proto.send_frame(theirs, {"ok": False, "err": str(e), "code": e.code})
        finally:
            theirs.close()
            os.close(p.pidfd)

    t = threading.Thread(target=run, daemon=True)
    t.start()
    mine.settimeout(5)
    return mine, t


def put(path: str, text: str, mode: int = 0o644) -> None:
    """the admin's switch file holding TEXT, with MODE whatever the umask"""
    Path(path).write_text(text)
    os.chmod(path, mode)


def reply(sock: socket.socket) -> dict[str, Any]:
    r, _ = proto.recv_frame(sock)
    return r


class BoostLease(unittest.TestCase):
    def test_a_boot_gets_a_token_until_it_closes_the_connection(self) -> None:
        with box():
            a, ta = ask()
            r = reply(a)
            self.assertEqual((r["ok"], r["granted"]), (True, True))
            self.assertEqual(r["ttl_s"], ARB.BOOST_TTL_S)
            b, tb = ask(
                device="d2"
            )  # the same account's next boot waits for none: it boots without the boost
            r = reply(b)
            self.assertFalse(r["granted"])
            self.assertIn("your devices", r["why"])
            tb.join(2)
            b.close()
            a.close()  # the first boot ends: its token goes back
            ta.join(2)
            self.assertFalse(ta.is_alive())
            c, tc = ask(device="d3")
            self.assertTrue(reply(c)["granted"])
            c.close()
            tc.join(2)

    def test_the_box_lends_no_more_tokens_than_it_has(self) -> None:
        with box(tokens=1):
            a, ta = ask(uid=ME)
            self.assertTrue(reply(a)["granted"])
            b, tb = ask(
                uid=ME + 1
            )  # another account: its own lock is free, the box's one token is not
            r = reply(b)
            self.assertFalse(r["granted"])
            self.assertIn("every launch boost", r["why"])
            tb.join(2)
            b.close()
            a.close()
            ta.join(2)

    def test_two_tokens_go_to_two_accounts(self) -> None:
        with box(tokens=2):
            a, ta = ask(uid=ME)
            b, tb = ask(uid=ME + 1)
            self.assertTrue(reply(a)["granted"])
            self.assertTrue(reply(b)["granted"])
            for s, t in ((a, ta), (b, tb)):
                s.close()
                t.join(2)

    def test_a_lease_ends_by_itself_at_the_cap(self) -> None:
        with box(ttl=0.2):
            a, ta = ask()
            self.assertTrue(reply(a)["granted"])
            t0 = time.monotonic()
            ta.join(3)
            self.assertFalse(ta.is_alive())
            self.assertLess(time.monotonic() - t0, 2)
            self.assertEqual(a.recv(16), b"")  # the service closed its end
            a.close()
            b, tb = ask()
            self.assertTrue(reply(b)["granted"])  # and the token is free again
            b.close()
            tb.join(2)

    def test_a_lease_ends_when_the_caller_process_ends(self) -> None:
        with box():
            child = subprocess.Popen(["sleep", "30"])
            a, ta = ask(pidfd=os.pidfd_open(child.pid))
            self.assertTrue(reply(a)["granted"])
            child.kill()
            child.wait()
            ta.join(2)
            self.assertFalse(ta.is_alive())
            a.close()

    def test_a_request_names_a_device(self) -> None:
        with box():
            for bad in (None, "", "../x", "a" * 65, 7):
                a, ta = ask(device=bad)
                r = reply(a)
                self.assertEqual((r["ok"], r["code"]), (False, "usage"), bad)
                ta.join(2)
                a.close()

    def test_a_team_box_refuses_a_stranger(self) -> None:
        with box(), mock.patch.object(ARB, "load_team", return_value={"members": {}}):
            a, ta = ask()
            r = reply(a)
            self.assertEqual((r["ok"], r["code"]), (False, "not-member"))
            ta.join(2)
            a.close()

    def test_the_admin_switch_turns_every_token_off(self) -> None:
        """SEC-2500 LOW-2: the root-owned file holding 0 is the box's answer, whatever the caller's core was told"""
        with box() as d:
            switch = os.path.join(d, "share-boost")
            put(switch, "0\n")
            a, ta = ask()
            r = reply(a)
            self.assertEqual(
                (r["ok"], r["granted"], r["why"]), (True, False, "switch off")
            )
            ta.join(2)
            a.close()
            put(switch, "1\n")  # anything but 0 leaves it on
            b, tb = ask()
            self.assertTrue(reply(b)["granted"])
            b.close()
            tb.join(2)
            for word in ("off", "OFF", "False", "no\n"):  # REV-2500 N5
                put(switch, word)
                self.assertTrue(ARB.boost_switched_off(), word)
            put(switch, "garbage")  # anything else leaves it on (fails open)
            self.assertFalse(ARB.boost_switched_off())
            put(switch, "0\n")
            with mock.patch.object(
                ARB, "BOOST_SWITCH_OWNER", ME + 1
            ):  # not root's: no switch (fails open)
                self.assertFalse(ARB.boost_switched_off())
            for mode in (
                0o664,
                0o646,
            ):  # SEC-REV-2500 (d): a switch its group or others may write is off, whatever it says
                put(switch, "1\n", mode)
                self.assertTrue(ARB.boost_switched_off(), oct(mode))
            os.unlink(switch)
            os.symlink(os.path.join(d, "elsewhere"), switch)  # a link is not followed
            Path(os.path.join(d, "elsewhere")).write_text("0\n")
            self.assertFalse(ARB.boost_switched_off())

    def test_an_account_that_just_held_a_token_waits_behind_a_refused_one(self) -> None:
        """SEC-2500 LOW-1: FIFO across accounts. A re-asking at once (the reviewer's repro gave B 0/36) yields to B, then the
        two take turns; A's own refusal stamps A as waiting too"""
        with box(tokens=1):
            a, ta = ask(uid=ME)
            self.assertTrue(reply(a)["granted"])
            b, tb = ask(uid=ME + 1)
            self.assertFalse(reply(b)["granted"])  # B is refused while A holds: B waits
            tb.join(2)
            b.close()
            a.close()
            ta.join(2)
            a2, ta2 = ask(uid=ME)  # A just released and B waits: A is not served first
            r = reply(a2)
            self.assertFalse(r["granted"])
            self.assertIn("another account is waiting", r["why"])
            ta2.join(2)
            a2.close()
            b2, tb2 = ask(uid=ME + 1)
            self.assertTrue(reply(b2)["granted"])  # B is served
            b2.close()
            tb2.join(2)
            a3, ta3 = ask(uid=ME)  # A waited behind B, B just held: A is next
            self.assertTrue(reply(a3)["granted"])
            a3.close()
            ta3.join(2)

    def turn(self, uid: int, granted: bool) -> str:
        """one ask by UID that ends at once; asserts whether it was granted and returns the reason when not"""
        c, t = ask(uid=uid)
        r = reply(c)
        self.assertEqual(r["granted"], granted, (uid, r))
        c.close()
        t.join(2)
        return str(r.get("why", ""))

    def test_two_accounts_that_both_just_held_never_refuse_each_other(self) -> None:
        """SEC-REV-2500 NEW-1, the reviewer's repro: with one token, A and B each held and yielded once; the old rule then refused
        8 asks in a row while the token sat free. The account refused first is served"""
        with box(tokens=1):
            a, ta = ask(uid=ME)
            self.assertTrue(reply(a)["granted"])
            self.turn(ME + 1, False)  # B is refused while A holds: B waits from now
            a.close()
            ta.join(2)
            self.assertIn(
                "another account is waiting", self.turn(ME, False)
            )  # A just held, B waits: A yields and waits
            self.turn(ME + 1, True)  # B is served
            self.assertIn(
                "another account is waiting", self.turn(ME + 1, False)
            )  # B just held, A waits: B yields
            self.turn(
                ME, True
            )  # A was refused before B: A is served, nobody holds the token
            for _ in range(
                4
            ):  # and the two keep taking turns, never both refused while the token is free
                self.turn(ME + 1, True)
                self.turn(ME, True)

    def test_a_refusal_keeps_the_first_refusals_time(self) -> None:
        with box(tokens=1):
            a, ta = ask(uid=ME)
            self.assertTrue(reply(a)["granted"])
            self.turn(ME + 1, False)
            first = os.stat(os.path.join(ARB.BOOST_DIR, f"wait-{ME + 1}")).st_mtime_ns
            time.sleep(0.05)
            self.turn(ME + 1, False)
            self.assertEqual(
                os.stat(os.path.join(ARB.BOOST_DIR, f"wait-{ME + 1}")).st_mtime_ns,
                first,
            )
            a.close()
            ta.join(2)

    def test_a_wait_counts_only_for_a_while(self) -> None:
        with box(tokens=1), mock.patch.object(ARB, "BOOST_FAIR_S", 0.2):
            a, ta = ask(uid=ME)
            self.assertTrue(reply(a)["granted"])
            b, tb = ask(uid=ME + 1)
            self.assertFalse(reply(b)["granted"])
            tb.join(2)
            b.close()
            a.close()
            ta.join(2)
            time.sleep(0.3)  # B never came back: its wait has lapsed
            a2, ta2 = ask(uid=ME)
            self.assertTrue(reply(a2)["granted"])
            a2.close()
            ta2.join(2)

    def test_grants_and_ends_are_logged_with_the_account(self) -> None:
        err = io.StringIO()
        with box(), contextlib.redirect_stderr(err):
            a, ta = ask(device="d9")
            self.assertTrue(reply(a)["granted"])
            a.close()
            ta.join(2)
        lines = err.getvalue().splitlines()
        self.assertTrue(any("launch boost to" in x and "d9" in x for x in lines), lines)
        self.assertTrue(
            any("launch boost of" in x and "ended after" in x for x in lines), lines
        )

    def test_the_op_is_a_member_operation(self) -> None:
        self.assertIn("boost.lease", N.OPS)

    def test_the_box_has_one_token_per_eight_cpus(self) -> None:
        with mock.patch.object(
            ARB.os, "sched_getaffinity", return_value=set(range(16))
        ):
            self.assertEqual(ARB.boost_tokens(), 2)
        with mock.patch.object(ARB.os, "sched_getaffinity", return_value=set(range(4))):
            self.assertEqual(ARB.boost_tokens(), 1)


class Row(unittest.TestCase):
    """boost.lease is a member's operation: an account asks it, a device process and root do not."""

    def test_member_op(self) -> None:
        def peer(uid: int, device: bool) -> N.Peer:
            p = N.Peer(os.getpid(), uid, uid, os.pidfd_open(os.getpid()))
            p.device = device
            return p

        op = N.OPS["boost.lease"]
        self.assertTrue(op.who(peer(ME or 1000, False)))
        self.assertFalse(op.who(peer(ME or 1000, True)))
        self.assertFalse(op.who(peer(0, False)))
        self.assertNotIn("boost.lease", ARB.ROOT_OPS)


if __name__ == "__main__":
    unittest.main()
