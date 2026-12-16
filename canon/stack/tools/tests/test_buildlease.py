"""tenancy P3 round 4: frostline_buildlease.py, the box's one shared-cache build at a time and the memory it needs. The service's worker runs
here against a socketpair; the lock, the lease record and the slice are the test's own.
Run: python3 -m unittest canon/stack/tools/tests/test_buildlease.py"""

import contextlib
import fcntl
import io
import json
import os
import pwd
import socket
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
import frostline_bgbuild as BB  # noqa: E402
import frostline_buildlease as BL  # noqa: E402
import frostline_nsd as N  # noqa: E402
import frostline_nsproto as proto  # noqa: E402

ME = os.getuid()
MYNAME = pwd.getpwuid(ME).pw_name
GIB = 1 << 30


@contextlib.contextmanager
def service(
    members: dict[str, Any] | None = None,
    total: int = 32 * GIB,
    available: int = 30 * GIB,
) -> Generator[tuple[str, dict[str, Any]]]:
    """A team box on a scratch folder: its registry, lock and lease record; the memory the box has; the slice calls counted."""
    members = members or {
        MYNAME: {"uid": ME, "port": 7401, "net": 0, "slots": 6, "admin": True}
    }
    state: dict[str, Any] = {"available": available, "applied": 0, "reapplied": 0}
    with tempfile.TemporaryDirectory() as d:
        reg = os.path.join(d, "team.json")
        with open(reg, "w") as f:
            json.dump({"v": 1, "box_slots": 24, "members": members}, f)
        os.chmod(reg, 0o644)

        def meminfo(key: str, path: str = "") -> int:
            return total if key == "MemTotal" else state["available"]

        def apply_slice(*a: object, **k: object) -> None:
            with open(ARB.BUILD_LEASE) as f:
                rec = json.load(f)
            if not rec[
                "ceiling"
            ]:  # the lease waits: what it needs counts as its own, the ceilings made again
                state["waiting_applied"] = state.get("waiting_applied", 0) + 1
                return
            state["applied"] += 1
            state["ceiling"] = rec["ceiling"]

        def users_slice(team: object, floor: int = 0) -> None:
            with open(ARB.BUILD_LEASE) as f:
                state["users_ceiling"] = json.load(f)["ceiling"]

        def reapply(grace: float | None = None) -> list[Any]:
            state["reapplied"] += 1
            state["grace"] = grace
            state["lease_at_reapply"] = os.path.exists(ARB.BUILD_LEASE)
            return []

        with (
            mock.patch.object(ARB, "REGISTRY", reg),
            mock.patch.object(ARB, "OWNER", ME),
            mock.patch.object(ARB, "BUILD_LEASE", os.path.join(d, "build.json")),
            mock.patch.object(ARB, "BUILD_LOCK", os.path.join(d, "build.lock")),
            mock.patch.object(ARB, "SLICES_LOCK", os.path.join(d, "slices.lock")),
            mock.patch.object(ARB, "SLOTS_DIR", os.path.join(d, "slots")),
            mock.patch.object(BL, "meminfo", meminfo),
            mock.patch.object(BL, "TICK_S", 0.05),
            mock.patch.object(ARB, "apply_slice", apply_slice),
            mock.patch.object(ARB, "apply_users_slice", users_slice),
            mock.patch.object(ARB, "reapply_slices", reapply),
            mock.patch.object(ARB, "N", N),
            mock.patch.object(
                ARB, "unbounded", return_value=None
            ),  # the team bounds hold
        ):
            before = set(threading.enumerate())
            try:
                yield d, state
            finally:
                # A worker of this box that outlived its test would act on the next test's paths and fakes, which these patches
                # name at call time (12-09: a worker whose caller had gone unlinked the next test's lease record on a loaded check).
                # Its caller has gone, so it ends within a tick: wait for it while this box is still the one it sees.
                late = [t for t in threading.enumerate() if t not in before]
                for t in late:
                    t.join(30)
                left = sorted(t.name for t in late if t.is_alive())
                if left and sys.exc_info()[0] is None:
                    raise AssertionError(f"threads outlived their test's box: {left}")


@contextlib.contextmanager
def second_member() -> Generator[None]:
    """a second account on the team: the registry names this test's user only, so the second uid is let in under another name"""
    real = ARB.require_member

    def require(
        peer: N.Peer,
    ) -> tuple[dict[str, Any] | None, tuple[str, dict[str, Any]] | None]:
        team, found = real(peer) if peer.uid == ME else (ARB.load_team(), None)
        if peer.uid != ME and team is not None:
            return team, (
                "second",
                {"uid": peer.uid, "port": 7402, "net": 1, "slots": 6, "admin": False},
            )
        return team, found

    with mock.patch.object(ARB, "require_member", require):
        yield


def ask(
    wait: float = 5.0,
    uid: int = ME,
    req: dict[str, Any] | None = None,
    full: bool = False,
) -> tuple[socket.socket, threading.Thread, N.Peer]:
    """The service's side of one connection on its own thread; returns the caller's end. FULL: a caller that stopped reading (its
    socket's buffer is full before the service says anything)."""
    mine, theirs = socket.socketpair()
    if full:
        theirs.setblocking(False)
        with contextlib.suppress(BlockingIOError):
            while True:
                theirs.send(b"\0" * 65536)
        theirs.setblocking(True)
    p = N.Peer(os.getpid(), uid, uid, os.pidfd_open(os.getpid()))
    p.device = False

    def run() -> None:
        try:
            BL.op_build_lease(theirs, p, req or {}, [])
        except N.Refused as e:
            proto.send_frame(theirs, {"ok": False, "err": str(e), "code": e.code})
        finally:
            theirs.close()

    t = threading.Thread(target=run, daemon=True)
    t.start()
    mine.settimeout(wait)
    return mine, t, p


def serve(conn: socket.socket, p: N.Peer) -> None:
    """what the service's `handle` does before it calls the operation: the request is read, and a refusal is an answer"""
    req, _ = proto.recv_frame(conn)
    try:
        BL.op_build_lease(conn, p, req, [])
    except (N.Refused, OSError, EOFError):
        pass
    finally:
        conn.close()


class Lease(unittest.TestCase):
    def test_a_build_gets_its_turn_and_a_ceiling_for_as_long_as_it_holds_the_connection(
        self,
    ) -> None:
        with service() as (_, state):
            sock, t, _p = ask()
            reply, _ = proto.recv_frame(sock)
            self.assertEqual(reply["state"], "granted")
            self.assertEqual(
                reply["memory_max"], 22 * GIB
            )  # a 32 GiB box: the build's ceiling, never the whole box
            self.assertEqual(reply["unit_max"], 20 * GIB)
            self.assertEqual(state["applied"], 1)
            self.assertEqual(
                state["ceiling"], 22 * GIB
            )  # the record said so when the slice was set
            self.assertEqual(
                state["users_ceiling"], 22 * GIB
            )  # and user.slice was set after it, so the lease's ceiling is not held under the members' cap
            self.assertTrue(os.path.exists(ARB.BUILD_LEASE))
            sock.close()  # the build ends: the lease goes back
            t.join(5)
            self.assertFalse(t.is_alive())
            self.assertFalse(os.path.exists(ARB.BUILD_LEASE))
            self.assertEqual(
                (state["reapplied"], state["lease_at_reapply"]), (1, False)
            )  # the share, after the record is gone

    def test_one_build_at_a_time_and_the_second_is_told_it_waits_behind_another(
        self,
    ) -> None:
        with service() as (_, state), second_member():
            first, t1, _ = ask()
            self.assertEqual(proto.recv_frame(first)[0]["state"], "granted")
            second, t2, _ = ask(uid=ME + 1)
            queued, _ = proto.recv_frame(second)
            self.assertEqual(queued["state"], "queued")
            # the second is no administrator: it is told another member's build runs, never whose
            self.assertIn(
                "another member's shared-cache build is running", queued["why"]
            )
            self.assertNotIn(MYNAME, json.dumps(queued))
            self.assertEqual(state["applied"], 1)  # the second raised nothing
            first.close()
            t1.join(5)
            # its turn. A waiter says "queued" again whenever its words change: in the moment the first build has dropped its
            # record but not yet its lock, the holder reads as "another member" (12-05: "'queued' != 'granted'")
            frame = proto.recv_frame(second)[0]
            # at most three more: a waiter whose words changed on every tick would never be granted here, and fails
            for _ in range(3):
                if frame["state"] != "queued":
                    break
                frame = proto.recv_frame(second)[0]
            self.assertEqual(frame["state"], "granted")
            self.assertEqual(state["applied"], 2)
            second.close()
            t2.join(5)
            self.assertFalse(os.path.exists(ARB.BUILD_LEASE))

    def test_a_build_waits_for_the_memory_it_needs_and_says_how_much_is_free(
        self,
    ) -> None:
        with service(available=6 * GIB) as (_, state):
            sock, t, _ = ask()
            waiting, _ = proto.recv_frame(sock)
            self.assertEqual(waiting["state"], "waiting")
            self.assertIn("needs 20 GiB free and the box has 6 GiB", waiting["why"])
            self.assertEqual(
                state["applied"], 0
            )  # no ceiling is raised for a build that cannot start
            self.assertGreaterEqual(
                state.get("waiting_applied", 0), 1
            )  # but the ceilings are made again at once: what it waits for is not lent (SEC-2425-r2 M2)
            state["available"] = 25 * GIB  # a member's device ended
            self.assertEqual(proto.recv_frame(sock)[0]["state"], "granted")
            sock.close()
            t.join(5)

    def test_a_box_too_small_for_the_numbers_asks_for_what_it_has(self) -> None:
        self.assertEqual(BL.sizes(32 * GIB), (20 * GIB, 22 * GIB))
        need, ceiling = BL.sizes(16 * GIB)
        self.assertLess(need, 16 * GIB)
        self.assertLessEqual(ceiling, int(0.9 * 16 * GIB))

    def test_a_paused_member_and_a_stranger_get_no_build(self) -> None:
        with service(
            {MYNAME: {"uid": ME, "port": 7401, "net": 0, "slots": 0, "admin": False}}
        ):
            sock, t, _ = ask()
            reply, _ = proto.recv_frame(sock)
            self.assertEqual((reply["ok"], reply["code"]), (False, "slots"))
            t.join(5)
        with service(
            {
                "someone": {
                    "uid": ME + 1,
                    "port": 7401,
                    "net": 0,
                    "slots": 6,
                    "admin": False,
                }
            }
        ):
            sock, t, _ = ask()
            self.assertEqual(proto.recv_frame(sock)[0]["code"], "not-member")
            t.join(5)

    def test_a_personal_box_has_nothing_to_share(self) -> None:
        with service() as (_, state):
            os.unlink(ARB.REGISTRY)
            sock, t, _ = ask()
            reply, _ = proto.recv_frame(sock)
            self.assertEqual((reply["state"], reply["memory_max"]), ("granted", None))
            t.join(5)
            self.assertEqual(state["applied"], 0)

    def test_a_queued_build_that_gives_up_does_not_take_the_holders_record(
        self,
    ) -> None:
        with service() as (_, state), second_member():
            first, t1, _ = ask()
            proto.recv_frame(first)
            second, t2, _ = ask(uid=ME + 1)
            proto.recv_frame(second)
            second.close()  # the second leaves the queue
            t2.join(5)
            self.assertTrue(
                os.path.exists(ARB.BUILD_LEASE)
            )  # the first one's lease stands
            self.assertEqual(state["reapplied"], 0)
            first.close()
            t1.join(5)

    def test_the_lock_dies_with_its_holder(self) -> None:
        with service():
            sock, t, _ = ask()
            proto.recv_frame(sock)
            fd = os.open(ARB.BUILD_LOCK, os.O_RDWR)
            with self.assertRaises(BlockingIOError):
                fcntl.flock(
                    fd, fcntl.LOCK_EX | fcntl.LOCK_NB
                )  # held while the lease lives
            os.close(fd)
            sock.close()
            t.join(5)
            fd = os.open(ARB.BUILD_LOCK, os.O_RDWR)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # free once it is over
            os.close(fd)


class Bounds(unittest.TestCase):
    """Review (Opus, round 4): what a member cannot do with a lease."""

    def test_a_lease_is_not_held_for_ever(self) -> None:
        with service() as (_, state), mock.patch.object(BL, "LEASE_MAX_S", 0.2):
            sock, t, _p = ask()
            self.assertEqual(proto.recv_frame(sock)[0]["state"], "granted")
            t.join(5)  # the client keeps its connection open and does nothing
            self.assertFalse(t.is_alive())
            self.assertFalse(os.path.exists(ARB.BUILD_LEASE))
            self.assertEqual(state["reapplied"], 1)
            sock.close()

    def test_the_memory_wait_that_holds_the_box_lock_ends(self) -> None:
        with (
            service(available=1 * GIB) as _,
            mock.patch.object(BL, "MEMORY_WAIT_S", 0.2),
        ):
            sock, t, _p = ask()
            # waiting, then refused once the bound passes. A stall of this process past the 0.2 s can come before the first
            # "waiting" (the wait's words have their own test): what is proved here is that the wait ends.
            seen = [proto.recv_frame(sock)[0]]
            while seen[-1].get("state") == "waiting" and len(seen) < 10:
                seen.append(proto.recv_frame(sock)[0])
            self.assertEqual((seen[-1]["ok"], seen[-1].get("code")), (False, "memory"))
            t.join(5)
            self.assertFalse(os.path.exists(ARB.BUILD_LEASE))
            sock.close()

    def test_an_account_has_one_request_at_a_time(self) -> None:
        with service():
            first, t1, _ = ask()
            self.assertEqual(proto.recv_frame(first)[0]["state"], "granted")
            second, t2, _ = ask()
            reply, _ = proto.recv_frame(second)
            self.assertEqual((reply["ok"], reply["code"]), (False, "busy"))
            t2.join(5)
            second.close()
            first.close()
            t1.join(5)

    def test_a_member_paused_while_it_waited_gets_no_ceiling(self) -> None:
        with service(available=1 * GIB) as (d, state):
            sock, t, _ = ask()
            self.assertEqual(proto.recv_frame(sock)[0]["state"], "waiting")
            with open(ARB.REGISTRY) as f:
                team = json.load(f)
            team["members"][MYNAME]["slots"] = 0
            # the arbiter's own atomic replace: an open(..., "w") truncates first, and the waiting worker's poll of the
            # registry read the empty file as `team-file` under load (12-16, reliability's pr_check on check-runner2)
            ARB.save_team(team)
            state["available"] = 30 * GIB
            reply, _ = proto.recv_frame(sock)
            self.assertEqual((reply["ok"], reply["code"]), (False, "slots"))
            t.join(5)
            self.assertEqual(state["applied"], 0)
            sock.close()

    def test_a_build_whose_service_restarted_while_it_waited_gets_no_ceiling(
        self,
    ) -> None:
        """REV-2425-r7 MED-2: a waiting worker outlives a restart of the service (a rollback among them): it gives up, and raises nothing."""
        with service(available=1 * GIB) as (d, state):
            sock, t, _ = ask()
            self.assertEqual(proto.recv_frame(sock)[0]["state"], "waiting")
            with mock.patch.object(N, "orphaned", return_value=True):
                state["available"] = 30 * GIB
                reply, _ = proto.recv_frame(sock)
                t.join(5)
            self.assertEqual((reply["ok"], reply["code"]), (False, "restarted"))
            self.assertIn("frostline setup", reply["err"])
            self.assertEqual(state["applied"], 0)
            sock.close()

    def test_a_restart_between_the_wait_and_the_grant_gets_no_ceiling(
        self,
    ) -> None:
        """REV-2425-r9 (root 12-09): the grant checks again, under the slices lock, that its service still runs."""
        real = ARB.require_member
        calls = {"n": 0}

        def require(
            peer: N.Peer,
        ) -> tuple[dict[str, Any] | None, tuple[str, dict[str, Any]] | None]:
            calls["n"] += (
                1  # the second call is after the memory wait, just before the grant: the service restarts here
            )
            return real(peer)

        with (
            service(available=30 * GIB) as (d, state),
            mock.patch.object(ARB, "require_member", require),
            mock.patch.object(N, "orphaned", side_effect=lambda: calls["n"] >= 2),
        ):
            sock, t, _ = ask()
            reply, _ = proto.recv_frame(sock)
            t.join(5)
            self.assertEqual((reply["ok"], reply["code"]), (False, "restarted"))
            self.assertEqual(state["applied"], 0)
            self.assertFalse(os.path.exists(ARB.BUILD_LEASE))
            sock.close()

    def test_no_lease_on_a_box_whose_team_bounds_do_not_hold(self) -> None:
        """SEC-2425-r3 MED-1: a lease is 22 GiB a member could strand in an unbounded /dev/shm or SysV: refused while it waits, and at
        the grant if the bounds went away meanwhile."""
        why = "kernel.shm_rmid_forced is not 1"
        for at_grant in (False, True):
            with service(available=30 * GIB) as (d, state):
                calls = {"n": 0}

                def unbounded(
                    team: object,
                    viewer: int | None = None,
                    calls: dict[str, int] = calls,
                    at_grant: bool = at_grant,
                ) -> str | None:
                    # viewer None: the ceilings' own question (apply_slices), not the lease's
                    if viewer is None:
                        return None
                    calls["n"] += 1  # 1: the wait's check, 2: the grant's
                    return why if not at_grant or calls["n"] >= 2 else None

                with mock.patch.object(ARB, "unbounded", unbounded):
                    sock, t, _ = ask()
                    reply, _ = proto.recv_frame(sock)
                    t.join(5)
                self.assertEqual(
                    (reply["ok"], reply["code"]), (False, "bounds"), at_grant
                )
                self.assertIn(why, reply["err"])
                self.assertIn("install.sh --team", reply["err"])
                self.assertEqual(state["applied"], 0)
                self.assertFalse(os.path.exists(ARB.BUILD_LEASE))
                sock.close()


class Client(unittest.TestCase):
    def test_the_shared_cache_build_borrows_nothing_while_the_team_bounds_do_not_hold(
        self,
    ) -> None:
        """root 12-09 (the SEC-2425-r3 MED-1 residual): while the gate is off the shared-cache build (setup's and the background pass's,
        purpose "cache") still gets its turn, at its member's own share and borrowing nothing; any other lease stays refused (`bounds`);
        with the bounds in force the lease is as before."""
        why = "/dev/shm has no bound or holds more than 1 GiB or 65,536 files"
        cache = {"op": "build.lease", "purpose": "cache"}
        two = {
            MYNAME: {"uid": ME, "port": 7401, "net": 0, "slots": 6, "admin": True},
            "other": {
                "uid": ME + 1,
                "port": 7402,
                "net": 1,
                "slots": 6,
                "admin": False,
            },
        }  # each a half of the box: a share (14.4 GiB) under the build's 22 GiB
        for gate, req in ((why, cache), (why, {}), (None, cache)):
            with (
                service(members=two, available=30 * GIB) as (d, state),
                mock.patch.object(ARB, "unbounded", return_value=gate),
                mock.patch.object(ARB, "memory_total", return_value=32 * GIB),
            ):
                share = BL.own_share(ARB.load_team() or {}, 6)
                sock, t, _ = ask(req=req)
                reply, _ = proto.recv_frame(sock)
                held = (
                    json.load(open(ARB.BUILD_LEASE))
                    if reply.get("state") == "granted"
                    else None
                )
                sock.close()
                t.join(5)
            if gate and req:
                self.assertEqual(
                    (reply["state"], reply["memory_max"], reply["borrow"]),
                    ("granted", share, 0),
                    reply,
                )
                self.assertEqual(reply["lending_off"], why)
                assert held is not None
                self.assertEqual(
                    held["ceiling"], share
                )  # the record every ceiling reads: the share, so nothing is raised later either
                self.assertLessEqual(reply["unit_max"], share)
            elif gate:
                self.assertEqual((reply["ok"], reply["code"]), (False, "bounds"), reply)
                self.assertIn(why, reply["err"])
            else:
                ceiling = BL.sizes(32 * GIB)[1]
                self.assertGreater(ceiling, share)
                self.assertEqual(
                    (reply["state"], reply["memory_max"], reply["borrow"]),
                    ("granted", ceiling, ceiling - share),
                )
                self.assertNotIn("lending_off", reply)

    def test_a_cache_lease_that_waited_lean_is_granted_lean_when_the_bounds_come_back(
        self,
    ) -> None:
        """SEC-2425-delta LOW-1: the gate off while the cache lease waits (it waits only for its share) and on at its grant (an
        administrator fixed the bounds meanwhile): it is granted its share, not the 22 GiB it never waited for."""
        why = "/dev/shm has no bound or holds more than 1 GiB or 65,536 files"
        two = {
            MYNAME: {"uid": ME, "port": 7401, "net": 0, "slots": 6, "admin": True},
            "other": {
                "uid": ME + 1,
                "port": 7402,
                "net": 1,
                "slots": 6,
                "admin": False,
            },
        }
        gate: list[str | None] = [why]
        real = BL.unbound

        def flip(name: str, uid: int, cache: bool) -> str | None:
            found = real(name, uid, cache)
            gate[0] = None  # the wait saw the gate off; from here on the bounds hold
            return found

        with (
            service(members=two, available=15 * GIB) as (
                d,
                state,
            ),  # between the share (14.4 GiB) and the 20 GiB a build waits for
            mock.patch.object(ARB, "unbounded", side_effect=lambda *a, **k: gate[0]),
            mock.patch.object(ARB, "memory_total", return_value=32 * GIB),
            mock.patch.object(BL, "unbound", side_effect=flip) as asked,
        ):
            share = BL.own_share(ARB.load_team() or {}, 6)
            sock, t, _ = ask(req={"op": "build.lease", "purpose": "cache"})
            reply, _ = proto.recv_frame(sock)
            held = (
                json.load(open(ARB.BUILD_LEASE))
                if reply.get("state") == "granted"
                else None
            )
            sock.close()
            t.join(5)
        self.assertEqual(
            [c.args[2] for c in asked.call_args_list], [True, True]
        )  # once at the wait, once at the grant
        self.assertEqual(
            (reply["state"], reply["memory_max"], reply["borrow"]),
            ("granted", share, 0),
            reply,
        )
        self.assertEqual(reply["lending_off"], why)
        assert held is not None
        self.assertEqual(held["ceiling"], share)

    def test_acquire_returns_when_granted_and_reports_the_wait(self) -> None:
        with service(available=6 * GIB) as (_, state):
            told: list[str] = []
            ends: list[threading.Thread] = []

            def connect(path: str | None = None, timeout: float = 0) -> socket.socket:
                mine, theirs = socket.socketpair()
                p = N.Peer(os.getpid(), ME, ME, os.pidfd_open(os.getpid()))
                t = threading.Thread(target=lambda: serve(theirs, p), daemon=True)
                t.start()
                ends.append(t)
                return mine

            def tell(why: str) -> None:
                # The memory comes free once the build was told it waits for it, not on a clock: a 0.5 s timer fired before a slow first
                # ask on a loaded check, the build was granted at once and never told (density-5 12-11, a RERUN-PASSED in #2608's check)
                told.append(why)
                if "needs 20 GiB free" in why:
                    state["available"] = 30 * GIB

            lease = BB.Lease()
            try:
                with (
                    mock.patch.object(proto, "connect", connect),
                    mock.patch.object(
                        proto, "send_frame", wraps=proto.send_frame
                    ) as sent,
                ):
                    got = lease.acquire(30, tell)
                    self.assertEqual(
                        sent.call_args_list[0].args[1]["op"], "build.lease"
                    )
                    self.assertEqual(sent.call_args_list[0].args[1]["purpose"], "cache")
                assert got is not None
                self.assertEqual(got["state"], "granted")
                self.assertTrue(any("needs 20 GiB free" in w for w in told))
            finally:
                # even when an assertion fails: a lease still held kept its worker past this box's teardown, and the worker then
                # unlinked the next test's lease record (the FileNotFoundError and EOF of the shared-cache test in the same check)
                lease.release()
                for t in ends:
                    t.join(5)
            self.assertFalse(os.path.exists(ARB.BUILD_LEASE))

    def test_a_build_that_never_gets_its_memory_ends_with_a_message(self) -> None:
        with service(available=1 * GIB):
            lease = BB.Lease()

            def connect(path: str | None = None, timeout: float = 0) -> socket.socket:
                mine, theirs = socket.socketpair()
                p = N.Peer(os.getpid(), ME, ME, os.pidfd_open(os.getpid()))
                threading.Thread(target=lambda: serve(theirs, p), daemon=True).start()
                return mine

            with (
                mock.patch.object(proto, "connect", connect),
                self.assertRaises(BB.LeaseError) as e,
            ):
                lease.acquire(0.3)
            self.assertIn("did not get its turn and its memory", str(e.exception))

    def test_no_service_or_an_old_one_means_the_build_runs_as_before(self) -> None:
        lease = BB.Lease("/nonexistent/nsd.sock")
        self.assertIsNone(lease.acquire(1))
        mine, theirs = socket.socketpair()

        def old_service() -> None:
            proto.recv_frame(theirs)
            proto.send_frame(
                theirs,
                {
                    "ok": False,
                    "err": "unknown operation 'build.lease'",
                    "code": "protocol",
                },
            )

        threading.Thread(target=old_service, daemon=True).start()
        with mock.patch.object(proto, "connect", return_value=mine):
            self.assertIsNone(BB.Lease().acquire(5))


class Explain(unittest.TestCase):
    def test_a_killed_builder_names_its_limit_and_how_the_cache_comes_back(
        self,
    ) -> None:
        said = BB.explain(
            "ValueError('builder exited -9 (log /x/dyld-cache-builder.log)')"
        )
        self.assertIn("900 s", said)
        self.assertIn("frostline limits", said)
        self.assertIn("frostline setup", said)

    def test_other_reasons_are_left_alone(self) -> None:
        self.assertEqual(BB.explain("builder exited 1"), "builder exited 1")


class Journal(unittest.TestCase):
    """Root 12-10: every queue, wait, grant, refusal and end of a lease is one line in the service's journal, said once (lab 9 b1's cut
    had to be inferred from the ceilings)."""

    def test_a_wait_a_grant_and_the_end_are_said_once_each(self) -> None:
        lines: list[str] = []
        with (
            service(available=6 * GIB) as (_, state),
            mock.patch.object(BL, "log", side_effect=lines.append),
        ):
            sock, t, _ = ask()
            self.assertEqual(proto.recv_frame(sock)[0]["state"], "waiting")
            state["available"] = 7 * GIB  # its words change, its journal line does not
            self.assertEqual(proto.recv_frame(sock)[0]["state"], "waiting")
            state["available"] = 25 * GIB
            self.assertEqual(proto.recv_frame(sock)[0]["state"], "granted")
            sock.close()
            t.join(5)
        self.assertEqual(len(lines), 3, lines)
        self.assertIn(
            f"{MYNAME}'s build waits for 20.0 GiB free, the box has 6.0 GiB", lines[0]
        )
        self.assertIn("takes only what is free and cuts no borrower", lines[0])
        self.assertRegex(
            lines[1],
            rf"^granted {MYNAME} a ceiling of 22.0 GiB, borrowing [0-9.]+ GiB, after [0-9]+ s of waiting",
        )
        self.assertEqual(lines[2], f"{MYNAME}'s lease ended: the build gave it back")

    def test_a_queued_build_names_the_holder_and_a_refusal_says_why_the_lease_ended(
        self,
    ) -> None:
        lines: list[str] = []
        with (
            service() as _,
            second_member(),
            mock.patch.object(BL, "log", side_effect=lines.append),
        ):
            first, t1, _ = ask()
            self.assertEqual(proto.recv_frame(first)[0]["state"], "granted")
            with mock.patch.object(BL, "TICK_S", 0.02):
                second, t2, _ = ask(uid=ME + 1)
                self.assertEqual(proto.recv_frame(second)[0]["state"], "queued")
                time.sleep(0.3)  # many ticks in the queue: said once
                second.close()
                t2.join(5)
            first.close()
            t1.join(5)
        self.assertEqual(
            [line for line in lines if "queued" in line],
            [f"second's build is queued behind {MYNAME}'s"],
        )
        lines.clear()
        with (
            service(available=1 * GIB) as _,
            mock.patch.object(BL, "MEMORY_WAIT_S", 0.2),
            mock.patch.object(BL, "log", side_effect=lines.append),
        ):
            sock, t, _ = ask()
            frame = proto.recv_frame(sock)[0]
            while frame.get("state") == "waiting":
                frame = proto.recv_frame(sock)[0]
            t.join(5)
            sock.close()
        self.assertRegex(
            lines[-1],
            rf"^{MYNAME}'s lease ended: refused: no shared-cache build for {MYNAME}: the box has 1 GiB free",
        )

    def test_a_caller_that_leaves_while_it_waits_is_said_so(self) -> None:
        lines: list[str] = []
        with (
            service(available=1 * GIB) as _,
            mock.patch.object(BL, "log", side_effect=lines.append),
        ):
            sock, t, _ = ask()
            self.assertEqual(proto.recv_frame(sock)[0]["state"], "waiting")
            sock.close()
            t.join(5)
        self.assertEqual(
            lines[-1], f"{MYNAME}'s lease ended: the caller left while it waited"
        )

    def test_a_lease_past_its_bound_says_so(self) -> None:
        lines: list[str] = []
        with (
            service() as _,
            mock.patch.object(BL, "LEASE_MAX_S", 0.2),
            mock.patch.object(BL, "log", side_effect=lines.append),
        ):
            sock, t, _ = ask()
            self.assertEqual(proto.recv_frame(sock)[0]["state"], "granted")
            t.join(5)
            sock.close()
        self.assertEqual(lines[-1], f"{MYNAME}'s lease ended: its 0 minutes passed")

    def test_the_line_goes_to_the_journal(self) -> None:
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            BL.log("x")
        self.assertEqual(err.getvalue(), "frostline-nsd: build lease: x\n")


class StalledCaller(unittest.TestCase):
    """A caller that keeps its connection open and stops reading: no frame to it may hold the worker, nor the box's build lock."""

    def test_a_queued_caller_that_stopped_reading_leaves_the_line(self) -> None:
        with (
            service() as (_, state),
            second_member(),
            mock.patch.object(N, "QUEUE_SEND_S", 0.2),
        ):
            first, t1, _ = ask()
            self.assertEqual(proto.recv_frame(first)[0]["state"], "granted")
            second, t2, _ = ask(uid=ME + 1, full=True)
            t2.join(5)
            alive = t2.is_alive()
            second.close()  # lets a worker stuck in its send go, so the box is left clean
            self.assertFalse(
                alive,
                "the queued worker is stuck sending to a caller that does not read",
            )
            self.assertTrue(
                os.path.exists(ARB.BUILD_LEASE)
            )  # the holder's lease stands
            self.assertEqual(state["reapplied"], 0)
            first.close()
            t1.join(5)

    def test_a_memory_wait_whose_caller_stopped_reading_gives_the_lock_back(
        self,
    ) -> None:
        lines: list[str] = []
        with (
            service(available=1 * GIB) as (_, state),
            second_member(),
            mock.patch.object(N, "QUEUE_SEND_S", 0.2),
            mock.patch.object(BL, "log", side_effect=lines.append),
        ):
            stalled, t1, _ = ask(full=True)  # takes the lock, then waits for memory
            t1.join(5)
            alive = t1.is_alive()
            stalled.close()
            self.assertFalse(
                alive, "the worker holding the build lock is stuck sending"
            )
            self.assertFalse(os.path.exists(ARB.BUILD_LEASE))
            self.assertEqual(state["reapplied"], 1)
            self.assertIn(
                f"{MYNAME}'s lease ended: the caller left while it waited", lines
            )
            state["available"] = 30 * GIB
            nxt, t2, _ = ask(uid=ME + 1)  # the lock is free for the next member at once
            self.assertEqual(proto.recv_frame(nxt)[0]["state"], "granted")
            nxt.close()
            t2.join(5)

    def test_a_grant_that_cannot_be_sent_ends_the_lease(self) -> None:
        lines: list[str] = []
        with (
            service() as (_, state),
            mock.patch.object(N, "QUEUE_SEND_S", 0.2),
            mock.patch.object(BL, "log", side_effect=lines.append),
        ):
            stalled, t, _ = ask(full=True)
            t.join(5)
            alive = t.is_alive()
            stalled.close()
            self.assertFalse(alive, "the granted worker is stuck sending its grant")
            self.assertFalse(os.path.exists(ARB.BUILD_LEASE))
            self.assertEqual(state["reapplied"], 1)
            self.assertEqual(
                lines[-1], f"{MYNAME}'s lease ended: the caller stopped reading"
            )
            fd = os.open(ARB.BUILD_LOCK, os.O_RDWR)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # the lock is free
            os.close(fd)


class Line(unittest.TestCase):
    """The box's builds go first come, first served: a request tries the lock only when no live request came before it."""

    def ticket(self, uid: int, t: int, pid: int, start: int | None) -> str:
        queue = os.path.join(os.path.dirname(ARB.BUILD_LOCK), "build.q")
        os.makedirs(queue, mode=0o700, exist_ok=True)
        path = os.path.join(queue, str(uid))
        with open(path, "w") as f:
            json.dump({"t": t, "uid": uid, "pid": pid, "start": start}, f)
        return path

    def test_a_request_waits_behind_one_that_came_first_while_the_lock_is_free(
        self,
    ) -> None:
        with service() as (_, state):
            me = os.getpid()
            first = self.ticket(
                ME + 7, 0, me, N.start_time(me)
            )  # a live request that came first, not yet at the lock
            sock, t, _ = ask()
            queued, _ = proto.recv_frame(sock)
            self.assertEqual((queued["state"], queued["ahead"]), ("queued", 1))
            self.assertEqual(
                state["applied"], 0
            )  # the lock was free, and it was not taken
            os.truncate(first, 0)  # the first one ends
            self.assertEqual(proto.recv_frame(sock)[0]["state"], "granted")
            sock.close()
            t.join(5)

    def test_a_dead_request_holds_no_place_in_line(self) -> None:
        with service():
            self.ticket(
                ME + 7, 0, os.getpid(), -1
            )  # its worker is gone (another start time: the pid was reused)
            self.ticket(ME + 8, 0, 0, 0)
            sock, t, _ = ask()
            self.assertEqual(proto.recv_frame(sock)[0]["state"], "granted")
            sock.close()
            t.join(5)

    def test_a_request_leaves_the_line_when_it_ends(self) -> None:
        with service():
            sock, t, _ = ask()
            self.assertEqual(proto.recv_frame(sock)[0]["state"], "granted")
            sock.close()
            t.join(5)
            queue = os.path.join(os.path.dirname(ARB.BUILD_LOCK), "build.q")
            self.assertEqual(os.path.getsize(os.path.join(queue, str(ME))), 0)


class Privacy(unittest.TestCase):
    """What a waiting build is told about the others: an administrator whose builds and devices hold the box, a member counts only.
    The lease record, which names the builder, is the service's alone."""

    def slot(self, uid: int, member: str, device: str | None) -> None:
        d = os.path.join(ARB.SLOTS_DIR, str(uid))
        os.makedirs(d, exist_ok=True)
        me = os.getpid()
        with open(os.path.join(d, member + (device or "default")), "w") as f:
            json.dump(
                {
                    "uid": uid,
                    "member": member,
                    "device": device,
                    "pid": me,
                    "start": N.start_time(me),
                },
                f,
            )

    def waiting_words(self, uid: int) -> str:
        sock, t, _ = ask(uid=uid)
        frame, _ = proto.recv_frame(sock)
        sock.close()
        t.join(5)
        self.assertEqual(frame["state"], "waiting")
        return str(frame["why"])

    def test_a_member_is_told_how_many_devices_run_and_not_whose(self) -> None:
        with service(available=6 * GIB), second_member():
            self.slot(ME, MYNAME, "iphone")
            self.slot(ME + 1, "second", None)
            self.slot(ME + 1, "second", "ipad")
            words = self.waiting_words(ME + 1)
            self.assertIn("(3 devices running)", words)
            for name in (MYNAME, "second", "iphone", "ipad", "default device"):
                self.assertNotIn(name, words)

    def test_an_administrator_is_told_whose_devices_run(self) -> None:
        with service(available=6 * GIB):
            self.slot(ME, MYNAME, "iphone")
            self.slot(ME + 1, "second", None)
            words = self.waiting_words(
                ME
            )  # this box's registry makes the test's user an administrator
            self.assertIn(
                f"(running: {MYNAME}'s iphone, second's default device)", words
            )

    def test_an_administrator_is_told_whose_build_it_waits_behind(self) -> None:
        with service() as _, second_member():
            first, t1, _ = ask(uid=ME + 1)
            self.assertEqual(proto.recv_frame(first)[0]["state"], "granted")
            sock, t2, _ = ask()
            queued, _ = proto.recv_frame(sock)
            self.assertIn("second's shared-cache build is running", queued["why"])
            sock.close()
            t2.join(5)
            first.close()
            t1.join(5)

    def test_the_lease_record_is_the_services_alone_from_its_first_write(self) -> None:
        with service(available=6 * GIB):
            Path(ARB.BUILD_LEASE + ".new").write_text("{}")
            os.chmod(ARB.BUILD_LEASE + ".new", 0o644)  # left by an earlier kit
            sock, t, _ = ask()
            self.assertEqual(
                proto.recv_frame(sock)[0]["state"], "waiting"
            )  # the record's first write: the memory wait
            self.assertEqual(os.stat(ARB.BUILD_LEASE).st_mode & 0o777, 0o600)
            sock.close()
            t.join(5)

    def test_the_lease_record_is_the_services_alone(self) -> None:
        with service():
            Path(ARB.BUILD_LEASE + ".new").write_text("{}")
            os.chmod(
                ARB.BUILD_LEASE + ".new", 0o644
            )  # a file left from before keeps no mode of its own
            sock, t, _ = ask()
            self.assertEqual(proto.recv_frame(sock)[0]["state"], "granted")
            self.assertEqual(os.stat(ARB.BUILD_LEASE).st_mode & 0o777, 0o600)
            with open(ARB.BUILD_LEASE) as f:
                self.assertEqual(
                    json.load(f)["name"], MYNAME
                )  # the service's readers read it as before
            sock.close()
            t.join(5)


if __name__ == "__main__":
    unittest.main()
