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
import time
from typing import Any

import frostline_arbiter as ARB
import frostline_nsproto as proto

TICK_S = 2.0  # how often a waiting or holding worker looks at its peer
MEMORY_WAIT_S = 1500  # the longest the lock's holder waits for the memory (the client's bound is longer: it also queues)
LEASE_MAX_S = 1800  # the longest a lease lasts once granted (a build's own launch is bounded at 1700 s)
CHECK_S = 15.0  # how often a holder's membership is looked at
GIB = 1 << 30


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
            "since": int(time.time()),
        }
        held = True
        write_lease(record)  # the holder of the lock; no ceiling yet
        waited = time.monotonic()
        while (
            True
        ):  # the memory it needs must be free: devices of the members come first
            free = meminfo("MemAvailable")
            if free >= need:
                break
            if time.monotonic() - waited > MEMORY_WAIT_S:
                raise ARB.refused(
                    f"no shared-cache build for {name}: the box has {free // GIB} GiB free and a build needs {need // GIB} GiB "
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
                    "why": f"a shared-cache build needs {need / GIB:.0f} GiB free and the box has {free // GIB} GiB"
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
        entry = found[1]
        record["ceiling"] = ceiling
        total = sum(m["slots"] for m in team["members"].values())
        with ARB.locked(
            ARB.SLICES_LOCK
        ):  # the record and the slice change together, never beside a reapply
            write_lease(record)
            ARB.apply_slice(peer.uid, name, entry["slots"], total, only_if_fits=False)
        say(
            {
                "state": "granted",
                "memory_max": ceiling,
                "unit_max": min(20 * GIB, ceiling - 2 * GIB),
            }
        )
        checked = began = time.monotonic()
        while not gone(peer, conn, TICK_S):
            if time.monotonic() - began > LEASE_MAX_S:
                return  # the build's own bound has passed: the allowance ends with it
            if time.monotonic() - checked >= CHECK_S:
                checked = time.monotonic()
                try:
                    ARB.require_member(
                        peer
                    )  # a member taken off the team loses the lease within a tick
                except ARB.N.Refused:
                    return
    finally:
        if held:
            with contextlib.suppress(OSError):
                os.unlink(ARB.BUILD_LEASE)
            ARB.reapply_slices(
                grace=ARB.LEASE_GRACE_S
            )  # back to the share where it fits; else the tick, and after the grace whatever runs
        os.close(lock)
        os.close(mine)
