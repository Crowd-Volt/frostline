"""frostline_buildlease.py: the box's one shared-cache build at a time, and the memory it needs (tenancy P3, round 4; ARBITER.md).

The shared-cache build of a new key (`frostline _cache-build`, after a kit switch, a join or a first setup) peaks above 17 GiB (MEASURED lab 3,
12-01) in the member's own manager. A member's slice ceiling is that member's share of the box (7.5 GiB each of four on a 32 GiB box), so
the kernel killed the build, and the box-wide work of making four caches was queued behind nothing at all. The ceiling bounds a member's
devices; the build is the box's one-time work, and it is asked for here:

  * one build at a time on the box (an flock the service's worker holds for as long as the lease lasts); the others wait their turn and are
    told whose build they wait behind;
  * a build starts when the box has the memory for it (MemAvailable), not before: it waits (and says so) while devices hold the memory;
  * while it runs, the building member's slice ceiling is raised to BUILD_CEILING (the other members' stay as they are), and it is put back
    when the lease ends, the holder dies (SO_PEERPIDFD), or the connection closes. The ceiling goes back only where it fits what the member
    runs (frostline_arbiter.fits), as every other change of a ceiling does.

The lease is the connection (one worker of the service holds it, as a forward lease does). A box without the service, or a service that does
not know the operation, answers the build nothing: it runs as before.
"""

import contextlib
import fcntl
import json
import os
import select
import socket
import sys
import time
from typing import Any

import frostline_arbiter as ARB
import frostline_nsproto as proto

TICK_S = 2.0  # how often a waiting or holding worker looks at its peer
MEMORY_WAIT_S = 1500  # the longest the lock's holder waits for the memory (the client's bound is longer: it also queues)
LEASE_MAX_S = 1800  # the longest a lease lasts once granted (a build's own launch is bounded at 1700 s)
CHECK_S = 15.0  # how often a holder's membership is looked at
GIB = 1 << 30


RESTARTED = "no shared-cache build for {name}: the namespace service restarted while it waited (a kit update): `frostline setup` again"


def log(text: str) -> None:
    """one line in the service's journal: every queue, wait, grant, refusal and end of a lease (root 12-10: lab 9 b1's cut had to be
    inferred from the ceilings)"""
    print(f"frostline-nsd: build lease: {text}", file=sys.stderr, flush=True)


def unbound(name: str, uid: int, cache: bool) -> str | None:
    """no lease past a share on a box whose team bounds do not hold: its 22 GiB would be memory a member can strand in shared memory
    The shared-cache build (CACHE: setup's and the background pass's, frostline_bgbuild) still gets its turn, within
    its member's own share and borrowing nothing (root 12-09): the reason is returned; any other lease is refused. Asked while it waits
    and again at the grant, under the slices lock."""
    why = ARB.unbounded(ARB.load_team() or {}, uid)
    if why and not cache:
        raise ARB.refused(
            f"no shared-cache build for {name}: this box lends no memory past a share until what an account can leave behind in"
            f" shared memory is bounded ({why}): an administrator runs install.sh --team again",
            "bounds",
        )
    return why


def own_share(team: dict[str, Any], slots: int) -> int:
    """a member's share of the box (its slice's MemoryLow), at least 1 GiB: what a build that borrows nothing has"""
    total = sum(m["slots"] for m in team["members"].values())
    return max(ARB.slice_limits(slots, total, ARB.memory_total())[1], GIB)


def meminfo(key: str, path: str = "/proc/meminfo") -> int:
    with open(path) as f:
        for line in f:
            if line.startswith(key + ":"):
                return int(line.split()[1]) * 1024
    raise OSError(f"{key} is not in {path}")


def sizes(total: int) -> tuple[int, int]:
    """(memory a build starts on, the slice ceiling it gets) on a box with TOTAL bytes: never more than the box can give."""
    return min(ARB.BUILD_NEED, int(total * 0.7)), min(
        ARB.BUILD_CEILING, int(total * 0.9)
    )


def write_lease(rec: dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(ARB.BUILD_LEASE), mode=0o755, exist_ok=True)
    tmp = ARB.BUILD_LEASE + ".new"
    with open(tmp, "w") as f:
        json.dump(rec, f)
    os.replace(tmp, ARB.BUILD_LEASE)


def holder_name() -> str:
    try:
        with open(ARB.BUILD_LEASE) as f:
            return str(json.load(f).get("name") or "another member")
    except (OSError, ValueError, AttributeError):
        return "another member"


def gone(peer: ARB.PeerLike, conn: socket.socket, seconds: float) -> bool:
    """True when the caller has gone (its process ended, or it closed the connection: it gives the lease back that way)."""
    ready, _, _ = select.select([peer.pidfd, conn], [], [], seconds)
    if peer.pidfd in ready:
        return True
    if conn in ready:
        try:
            return conn.recv(64, socket.MSG_PEEK | socket.MSG_DONTWAIT) == b""
        except BlockingIOError:
            return False
        except OSError:
            return True
    return False


def op_build_lease(
    conn: socket.socket, peer: ARB.PeerLike, req: dict[str, Any], fds: list[int]
) -> None:
    team, found = ARB.require_member(peer)
    if team is None or found is None:  # a personal box: one account, nothing to share
        proto.send_frame(conn, {"ok": True, "state": "granted", "memory_max": None})
        return
    name, entry = found
    if entry["slots"] == 0:
        raise ARB.refused(
            f"{name} is paused (0 slots): no shared-cache build for {name} until `sudo frostline team set {name} --slots N`",
            "slots",
        )
    me = os.getpid()
    start = ARB.N.start_time(me)
    need, ceiling = sizes(meminfo("MemTotal"))
    cache = req.get("purpose") == "cache"
    queue = os.path.join(os.path.dirname(ARB.BUILD_LOCK), "build.q")
    os.makedirs(queue, mode=0o700, exist_ok=True)
    mine = os.open(
        os.path.join(queue, str(peer.uid)),
        os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC,
        0o600,
    )
    try:  # one request at a time for an account: a queue of its own connections is not a way to take the turns
        fcntl.flock(mine, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(mine)
        raise ARB.refused(
            f"{name} already has a shared-cache build waiting or running", "busy"
        ) from None
    os.makedirs(os.path.dirname(ARB.BUILD_LOCK), mode=0o755, exist_ok=True)
    lock = os.open(
        ARB.BUILD_LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600
    )
    told = ""
    held = False  # this worker wrote the lease record (it holds the build lock)
    ended = "the caller left while it waited"  # why the lease ends, for its journal line (the grant changes it)
    logged: set[str] = set()  # the states said once in the journal

    def say(frame: dict[str, Any]) -> None:
        nonlocal told
        text = json.dumps(frame, sort_keys=True)
        if text != told:
            told = text
            proto.send_frame(conn, {"ok": True, **frame})

    try:
        while True:  # one build at a time on the whole box
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if "queued" not in logged:
                    logged.add("queued")
                    log(f"{name}'s build is queued behind {holder_name()}'s")
                say(
                    {
                        "state": "queued",
                        "why": f"{holder_name()}'s shared-cache build is running: this one starts after it",
                    }
                )
            if gone(peer, conn, TICK_S):
                return
        record = {
            "uid": peer.uid,
            "name": name,
            "pid": me,
            "start": start,
            "ceiling": 0,
            "need": need,
            "since": int(time.time()),
        }
        held = True
        with ARB.locked(ARB.SLICES_LOCK):
            write_lease(record)  # the holder of the lock; no ceiling yet
            # what it waits for counts as its own already: a borrower's ceiling falls to its share now
            ARB.apply_slices(ARB.load_team())
        waited = time.monotonic()
        while (
            True
        ):  # the memory it needs must be free: devices of the members come first
            if ARB.N.orphaned():  # REV-2425-r7 MED-2: the service restarted (a kit switch, a rollback); this worker's kit may lend
                raise ARB.refused(RESTARTED.format(name=name), "restarted")
            lean = unbound(name, peer.uid, cache)
            wanted = min(need, own_share(team, entry["slots"])) if lean else need
            free = meminfo("MemAvailable")
            if free >= wanted:
                break
            if "waiting" not in logged:
                logged.add("waiting")
                log(
                    f"{name}'s build waits for {wanted / GIB:.1f} GiB free, the box has {free / GIB:.1f} GiB: a waiting build takes"
                    f" only what is free and cuts no borrower (at most {int(MEMORY_WAIT_S // 60)} minutes)"
                )
            if time.monotonic() - waited > MEMORY_WAIT_S:
                raise ARB.refused(
                    f"no shared-cache build for {name}: the box has {free // GIB} GiB free and a build needs {wanted // GIB} GiB "
                    f"({MEMORY_WAIT_S // 60} minutes of waiting): stop devices, then `frostline setup`",
                    "memory",
                )
            running = ", ".join(
                sorted(
                    {
                        f"{e.get('member')}'s {e.get('device') or 'default device'}"
                        for e in ARB._entries()
                    }
                )
            )
            say(
                {
                    "state": "waiting",
                    "why": f"a shared-cache build needs {wanted / GIB:.0f} GiB free and the box has {free // GIB} GiB"
                    + (f" (running: {running})" if running else "")
                    + ": it starts when devices end",
                }
            )
            if gone(peer, conn, TICK_S):
                return
        team, found = ARB.require_member(
            peer
        )  # it may have been paused or taken off the team while it waited
        if team is None or found is None or found[1]["slots"] == 0:
            raise ARB.refused(
                f"{name} may not build the shared cache now (paused or removed)",
                "slots",
            )
        share = own_share(team, found[1]["slots"])
        with ARB.locked(
            ARB.SLICES_LOCK
        ):  # the record and the slice change together, never beside a reapply
            if ARB.N.orphaned():  # a restart between the wait's check and here (the service's fair-shares holds this lock)
                raise ARB.refused(RESTARTED.format(name=name), "restarted")
            # a lease that waited lean is granted lean: the bounds coming back meanwhile do not give it the room it never waited for
            lean = unbound(name, peer.uid, cache) or lean  # SEC-2425-delta LOW-1
            record["ceiling"] = (
                share if lean else ceiling
            )  # borrowing nothing: the member's own share, whatever the gate does next
            write_lease(record)
            ARB.apply_slices(
                team
            )  # the holder's ceiling is the lease's now; user.slice follows
        granted = record["ceiling"]
        ended = "the build gave it back"
        log(
            f"granted {name} a ceiling of {granted / GIB:.1f} GiB, borrowing {max(0, granted - share) / GIB:.1f} GiB"
            + (f" (lending is off: {lean})" if lean else "")
            + f", after {time.monotonic() - waited:.0f} s of waiting for memory"
        )
        say(
            {
                "state": "granted",
                "memory_max": granted,
                "unit_max": min(20 * GIB, max(granted - 2 * GIB, granted // 2)),
                "borrow": max(0, granted - share),
                **({"lending_off": lean} if lean else {}),
            }
        )
        checked = began = time.monotonic()
        while not gone(peer, conn, TICK_S):
            if time.monotonic() - began > LEASE_MAX_S:
                ended = f"its {int(LEASE_MAX_S // 60)} minutes passed"
                return  # the build's own bound has passed: the allowance ends with it
            if time.monotonic() - checked >= CHECK_S:
                checked = time.monotonic()
                try:
                    ARB.require_member(
                        peer
                    )  # a member taken off the team loses the lease within a tick
                except ARB.N.Refused:
                    ended = f"{name} is no longer a member"
                    return
    except ARB.N.Refused as e:
        ended = f"refused: {e}"
        raise
    except BaseException as e:
        ended = f"the worker failed: {type(e).__name__}"
        raise
    finally:
        if held:
            with contextlib.suppress(OSError):
                os.unlink(ARB.BUILD_LEASE)
            log(f"{name}'s lease ended: {ended}")
            ARB.reapply_slices()  # back to its share and what the others leave idle
        os.close(lock)
        os.close(mine)
