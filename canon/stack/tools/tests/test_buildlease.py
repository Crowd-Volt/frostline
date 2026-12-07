"""tenancy P3 round 4: frostline_buildlease.py, the box's one shared-cache build at a time and the memory it needs. The service's worker runs
here against a socketpair; the lock, the lease record and the slice are the test's own.
Run: python3 -m unittest canon/stack/tools/tests/test_buildlease.py"""

import contextlib
import fcntl
import json
import os
import pwd
import socket
import sys
import tempfile
import threading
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
            state["applied"] += 1
            with open(ARB.BUILD_LEASE) as f:
                state["ceiling"] = json.load(f)["ceiling"]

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
            mock.patch.object(ARB, "reapply_slices", reapply),
            mock.patch.object(ARB, "N", N),
        ):
            yield d, state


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
) -> tuple[socket.socket, threading.Thread, N.Peer]:
    """The service's side of one connection on its own thread; returns the caller's end."""
    mine, theirs = socket.socketpair()
    p = N.Peer(os.getpid(), uid, uid, os.pidfd_open(os.getpid()))
    p.device = False

    def run() -> None:
        try:
            BL.op_build_lease(theirs, p, {}, [])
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
    proto.recv_frame(conn)
    try:
        BL.op_build_lease(conn, p, {}, [])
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
            self.assertTrue(os.path.exists(ARB.BUILD_LEASE))
            sock.close()  # the build ends: the lease goes back
            t.join(5)
            self.assertFalse(t.is_alive())
            self.assertFalse(os.path.exists(ARB.BUILD_LEASE))
            self.assertEqual(
                (state["reapplied"], state["lease_at_reapply"]), (1, False)
            )  # the share, after the record is gone

    def test_one_build_at_a_time_and_the_second_is_told_whose_it_waits_behind(
        self,
    ) -> None:
        with service() as (_, state), second_member():
            first, t1, _ = ask()
            self.assertEqual(proto.recv_frame(first)[0]["state"], "granted")
            second, t2, _ = ask(uid=ME + 1)
            queued, _ = proto.recv_frame(second)
            self.assertEqual(queued["state"], "queued")
            self.assertIn(f"{MYNAME}'s shared-cache build is running", queued["why"])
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
            seen = [proto.recv_frame(sock)[0] for _ in range(2)]
            self.assertEqual(seen[0]["state"], "waiting")
            self.assertEqual((seen[1]["ok"], seen[1]["code"]), (False, "memory"))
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
            with open(ARB.REGISTRY, "w") as f:
                json.dump(team, f)
            state["available"] = 30 * GIB
            reply, _ = proto.recv_frame(sock)
            self.assertEqual((reply["ok"], reply["code"]), (False, "slots"))
            t.join(5)
            self.assertEqual(state["applied"], 0)
            sock.close()


class Client(unittest.TestCase):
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

            def free_memory() -> None:
                state["available"] = 30 * GIB

            timer = threading.Timer(0.5, free_memory)
            timer.start()
            lease = BB.Lease()
            with (
                mock.patch.object(proto, "connect", connect),
                mock.patch.object(proto, "send_frame", wraps=proto.send_frame) as sent,
            ):
                got = lease.acquire(30, told.append)
                self.assertEqual(sent.call_args_list[0].args[1]["op"], "build.lease")
            assert got is not None
            self.assertEqual(got["state"], "granted")
            self.assertTrue(any("needs 20 GiB free" in w for w in told))
            lease.release()
            ends[0].join(5)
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


if __name__ == "__main__":
    unittest.main()
