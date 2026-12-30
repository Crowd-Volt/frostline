"""frostline_bgbuild.py: the runtime's side of a shared-cache build (the `_cache-build` worker, tenancy P3 round 4): the box's build lease, the
kernel's memory kill of the build's launch unit, and a launch that can be ended. The service's side is frostline_buildlease.py."""

import contextlib
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import frostline_nsproto as proto
from frostline_errors import Step

WAIT_S = (
    2400  # a build waits this long for its turn on the box and for the memory it needs
)
GIB = 1 << 30


class LeaseError(Exception):
    """The service answered no: the build does not run (the message says why; code is the service's, when it gave one)."""

    def __init__(self, message: str, code: str | None = None) -> None:
        super().__init__(message)
        self.code = code


class Lease:
    """A held build lease: `acquire()` returns when the box gives the build its turn and its memory; `release()` (or the end of the process)
    gives it back. `acquire` returns None when there is no service or it does not know the operation: the build runs as it always did."""

    def __init__(self, path: str | None = None) -> None:
        self.path, self.sock = path, None

    def acquire(
        self,
        timeout: float,
        on_wait: Callable[[str], None] | None = None,
    ) -> dict[str, Any] | None:
        try:
            self.sock = proto.connect(self.path, 10)
            # the shared-cache build: on a team box whose bounds do not hold it still gets its turn, within its member's share (root 12-09)
            proto.send_request(
                self.sock,
                {"v": proto.PROTOCOL, "op": "build.lease", "purpose": "cache"},
            )
        except (proto.ProtocolError, OSError):
            self.release()
            return None
        deadline = time.monotonic() + timeout
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                self.release()
                raise LeaseError(
                    f"the shared-cache build did not get its turn and its memory within {timeout / 60:.0f} minutes"
                )
            self.sock.settimeout(min(left, 5.0))
            try:
                reply, _ = proto.recv_frame(self.sock)
            except TimeoutError:
                continue
            except (EOFError, OSError, proto.ProtocolError) as e:
                self.release()
                raise LeaseError(
                    f"the namespace service dropped the build lease: {e}"
                ) from e
            if not reply.get("ok"):
                self.release()
                if (
                    reply.get("code") == "protocol"
                ):  # an older service: no lease, as before
                    return None
                raise LeaseError(str(reply.get("err") or "refused"), reply.get("code"))
            if reply.get("state") == "granted":
                self.sock.settimeout(None)
                return reply
            if on_wait is not None:
                on_wait(str(reply.get("why") or reply.get("state")))

    def release(self) -> None:
        if self.sock is not None:
            with contextlib.suppress(OSError):
                self.sock.close()
            self.sock = None


def take(on_wait: Callable[[str], None]) -> tuple[Lease | None, str | None]:
    """The box's one build at a time and the memory it needs. Returns (lease, None), or (None, why) when the box did not give the build its
    turn. A box without the service, or a personal one, gives nothing and takes nothing: the build runs as it always did."""
    lease = Lease()
    deadline, said = time.monotonic() + WAIT_S, False
    while True:
        try:
            lease.acquire(max(1.0, deadline - time.monotonic()), on_wait)
            return lease, None
        except LeaseError as e:
            # "busy": another of this account's builds holds or waits for the account's one request (#2174: setup's first launch, just
            # before it starts this build; onboarding-3, CV arm-1 12-16: the kit update's order pass, 8 s past the old 10 s cap, left
            # the new kit's cache `failed` for 25 min). It is this build's turn too: waited out within the same WAIT_S as the box's.
            if e.code != "busy" or time.monotonic() >= deadline:
                return None, f"the shared-cache build did not start: {e}"
            if not said:
                said = True
                on_wait(
                    "another shared-cache build of this account has its turn: this one starts after it"
                )
        time.sleep(BUSY_RETRY_S)


BUSY_RETRY_S = (
    2.0  # the service looks at a peer every 2 s (frostline_buildlease.TICK_S)
)


def oom_kill(s: dict[str, Any], cgroup_dir: Path | None) -> dict[str, Any] | None:
    """The kernel ended the build's launch unit for its memory limit: {'unit', 'kills', 'limit', 'peak'} (bytes), else None. Read from the live
    unit's cgroup (CGROUP_DIR: where the user manager puts its units), or from the record the unit's stop hook wrote (a unit that is gone
    has no cgroup)."""
    import frostline_runs as FRU

    run = s.get("run")
    unit = FRU.launch_unit(s) if run else None
    if not unit:
        return None

    def num(path: Path) -> int | None:
        try:
            return int(path.read_text().split()[0])
        except (OSError, ValueError, IndexError):
            return None

    d = cgroup_dir / (unit + ".service") if cgroup_dir is not None else None
    if d is not None and d.is_dir():
        try:
            kills = int(
                dict(
                    line.split()
                    for line in (d / "memory.events").read_text().splitlines()
                ).get("oom_kill", 0)
            )
        except (OSError, ValueError):
            kills = 0
        if kills:
            return {
                "unit": unit,
                "kills": kills,
                "limit": num(d / "memory.max"),
                "peak": num(d / "memory.peak"),
            }
    mem = (FRU.controller_cgroup(s) or {}).get(
        "memory"
    ) or {}  # its own controller (SEC-2632 F1)
    if mem.get("oom_kill"):
        return {
            "unit": unit,
            "kills": mem["oom_kill"],
            "limit": mem.get("max"),
            "peak": mem.get("peak"),
        }
    return None


def oom_text(kill: dict[str, Any]) -> str:
    def gib(v: object) -> str:
        return f"{v / GIB:.1f} GiB" if isinstance(v, (int, float)) else "unknown"

    return (
        f"the shared-cache build was killed by the kernel: it ran out of memory (its launch unit was limited to {gib(kill.get('limit'))}, it reached "
        f"{gib(kill.get('peak'))}). Fix: frostline setup   (another try), or stop other devices first and free memory"
    )


ONE_FILE_SYSTEM = Step(
    "wait",
    "--for",
    "cache-ready",
    hint="first put both on the same disk (https://github.com/crowd-volt/frostline/blob/main/docs/install.md#one-file-system)",
)


NO_ROOM = (
    "no room for the shared cache"  # how dyld_store_carry.leaves_room's refusal begins
)
CACHE_BYTES = 3_300_000_000  # MEASURED 12-23, iOS 26.5: 3.28 GB; install.sh reads it, as text, for the room an update needs
# What a build has to find: it copies its input first, and the finished cache takes the place of the copies. MEASURED 12-23: 5.5 GB. While
# only CACHE_BYTES was asked for, each `up` with 13.3 to 15.5 GB free started a build that refused itself after a minute. install.sh reads
# this one first, and the finished size only from a kit that does not have it.
CACHE_BUILD_BYTES = 5_600_000_000


def no_room(protected: Path, floor_gb: float) -> str | None:
    """Why no shared cache is made here now, or None: beside a build (5.6 GB, and 3.3 of them stay) the disk would hold less than every
    launch asks to find free, and no phone would start any more. A launch without the cache is slow; a refused one is none."""
    # it may lie on another disk than the state (canon/docs/DEV-BOX.md, "A container")
    own = protected / "dyld"
    try:
        st = os.statvfs(own if own.is_dir() else protected)
    except OSError:
        return None
    free = st.f_bavail * st.f_frsize
    if free - CACHE_BUILD_BYTES >= floor_gb * 1e9:
        return None
    return (
        f"{NO_ROOM}: its build takes {CACHE_BUILD_BYTES / 1e9:.1f} GB, {free / 1e9:.1f} GB are free, and every launch asks to find "
        f"{floor_gb:g} GB free"
    )


def make_room(floor_gb: float) -> Step:
    """What a person does about no_room: the command that frees what is Frostline's, then the wait for the cache."""
    return Step(
        "gc",
        "--free-to",
        int(floor_gb + CACHE_BUILD_BYTES / 1e9 + 1),
        hint="it lists the oldest run records that can go, and how to delete them; then wait until the cache is ready",
        ways=[Step("wait", "--for", "cache-ready")],
    )


def file_system(device: int, mountinfo: str = "/proc/self/mountinfo") -> str:
    """The type of the file system with this st_dev, as the kernel names it ("ext4"); its number when no mount shows it."""
    number = f"{os.major(device)}:{os.minor(device)}"
    with contextlib.suppress(OSError), open(mountinfo) as rows:
        for row in rows:
            fields = row.split()
            if fields[2] == number:
                return fields[fields.index("-") + 1]
    return f"device {number}"


def apart(machine: Path, protected: Path) -> str | None:
    """Why a shared cache built here would never be used, or None. dyld_sim takes a cached image only when the image's own file is on
    the file system dyld_sim is on; a view holds dyld_sim itself and links the rest from the runtime. So with the runtime on one file
    system and the views on another every build ends in `generated cache does not match the view`, after a whole launch, and the next
    one does too (issue #3). None as well when it cannot be told: the build then says what it finds."""
    try:
        base = json.loads(machine.read_text())["runtime_base"]["path"]
        runtime = os.stat(base).st_dev
        views = os.stat(
            protected / "views" if (protected / "views").is_dir() else protected
        ).st_dev
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if runtime == views:
        return None
    return (
        f"iOS is on one disk ({as_a_person_sees(base)}, {file_system(runtime)}) and your phones' files on another"
        f" ({as_a_person_sees(protected / 'views')}, {file_system(views)}); the shared cache works only when both are on the same one"
    )


def as_a_person_sees(path: str | Path) -> str:
    """PATH in the person's own shell. The account's namespace shows its state at /var/lib/frostline (frostline_nsd.STATE_TARGET), and in it
    the runtime, which lies in the shared store."""
    top, inside = "/var/lib/frostline/", str(path)
    if not inside.startswith(top):
        return inside
    return (
        "/var/lib/frostline-store"
        if inside.startswith(top + "cache/")
        else "~/.local/state/frostline"
    )


def was_busy(dyld_cache: dict[str, Any]) -> bool:
    """The build's start never had the shared cache to itself (dyld_cache.CacheBusy, as the start recorded it): another start or a move into
    the shared store held it for longer than the build waits. That says nothing about the cache, and nothing was built."""
    said = [dyld_cache.get("reason")]
    if dyld_cache.get("state") == "not-admitted":
        said.append((dyld_cache.get("carry") or {}).get("reason"))
    return any("CacheBusy" in str(reason) for reason in said)


def chore_first(message: str) -> bool:
    """A launch of the runtime's own that was refused only because the account's other background job runs (frostline_arbiter.take_slot)."""
    return proto.CHORE_RUNS in message


def explain(reason: str) -> str:
    """The builder's exit in words. -9 is how the builder ends when its own 900 s limit passes (dyld_cache.BUILD_SECONDS): the CI
    proof's 12-05 build ran 912 s on a box short of memory and said only `builder exited -9`."""
    if "CacheBusy" in reason:
        return f"{reason}: another start or an update had the shared cache in hand for longer than a build waits"
    if "builder exited -9" not in reason:
        return reason
    return (
        f"{reason}: the builder was killed, as it is when it does not finish in 900 s; a box or an account short of memory builds"
        " that slowly (frostline limits). The next `frostline up` builds again, or: frostline setup"
    )


def run(
    argv: list[str],
    env: dict[str, str],
    timeout: float,
    stdin: str | None = None,
    cancel: threading.Event | None = None,
) -> tuple[str, str, int | None, str | None]:
    """One command of the build's. CANCEL: a threading.Event; set, the command is ended (a killed build must not wait for its own timeout)."""
    try:
        p = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE if stdin is not None else None,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            errors="replace",
            env=env,
        )
    except OSError as e:
        return "", "", None, str(e)
    end = time.monotonic() + timeout
    while True:
        try:
            out, err = p.communicate(
                input=stdin, timeout=max(0.1, min(2.0, end - time.monotonic()))
            )
            return out, err, p.returncode, None
        except subprocess.TimeoutExpired:
            stdin = None  # the first call delivered it
            if cancel is not None and cancel.is_set():
                error = "the launch was ended: its build was killed"
            elif time.monotonic() >= end:
                error = f"launch command timed out after {timeout:.0f} s"
            else:
                continue
            p.kill()
            out, err = p.communicate()
            return out or "", err or "", 124, error


STALE_PUBLISHED = "a published generation cannot be relocated in place"  # dyld_cache._relocate's refusal


def heal_stale(
    rec: dict[str, Any], kit: str, key: str | None, reason: str | None
) -> dict[str, Any] | None:
    """#3120 (lab 10 12-14): a build refused as STALE_PUBLISHED (a published generation whose view was built again under its key: it can
    never be admitted, and this build cannot replace it) asks the namespace service for the account's store prune
    (frostline_store.prune_published, whose stale check drops it) once per kit and key, so a rollback heals without `frostline gc`.
    rec["stale_heal"] marks the try; a prune that did not judge the key (no answer, an account error, the folder locked) is asked
    again by the next failed build. Returns what was dropped, or None."""
    if STALE_PUBLISHED not in (reason or ""):
        return None
    tried, mark = rec.setdefault("stale_heal", {}), key or "unknown key"
    if tried.get(kit) == mark:
        return None
    tried[kit] = mark
    import frostline_store

    reply = frostline_store.ask_to_prune(False) or {}
    raw = reply.get("accounts")
    accounts = (
        [acct for acct in raw if isinstance(acct, dict)]
        if isinstance(raw, list)
        else []
    )
    dropped = sorted(
        {
            k
            for acct in accounts
            for k in set(acct.get("stale") or ()) & set(acct.get("removed") or ())
        }
    )
    locked = any(
        acct.get("error")
        or "locked" in str((acct.get("kept") or {}).get(key or "", ""))
        for acct in accounts
    )
    if reply.get("error") or locked:
        tried.pop(kit, None)
    if not dropped or (key and key not in dropped):
        why = str(reply.get("error") or "kept")[:200]
        print(
            f"frostline: shared cache {mark[:12]}: the store prune dropped no stale generation of it ({why}); frostline gc --json says why",
            file=sys.stderr,
            flush=True,
        )
        return None
    names = " ".join(k[:12] for k in dropped)
    print(
        f"frostline: shared cache: dropped the published generation {names}, whose view was built again; building it again",
        file=sys.stderr,
        flush=True,
    )
    return {"dropped": dropped, "at": time.time()}


def clear_replaced() -> dict[str, Any] | None:
    """A new shared cache is admitted: what it replaced goes. The clean-up of an update has to keep the newest cache of the kit that it
    retired, since the first build of the new kit starts from it, and the view that cache was made with; nobody asked again before the
    next update or a clean-up by hand (MEASURED 12-24: 3.3 and 2.1 GB). The rules are the store's (frostline_store.prune_published):
    what an installed kit uses stays, the way back's with it, and what a device has mounted. Returns what went, or None."""
    import frostline_gc
    import frostline_store

    reply = frostline_store.ask_to_prune(False) or {}
    if not reply.get("count"):
        return None
    what = frostline_gc.unused_words(reply)
    print(f"frostline: removed {what}, {reply['gb']} GB", file=sys.stderr, flush=True)
    return {"what": what, "gb": reply["gb"], "at": time.time()}


# root 12-16 (onboarding-3): a user's up that fits only while the box's background work stops growing (the core's `_admit` answers
# preempt) pauses the shared-cache build for its device's life, and the build resumes after. The pause is bounded: the build's own
# clocks run on while it is frozen (its session's 23 min bound, its launch's ui timeout), so past PREEMPT_MAX_S of frozen time
# the build stops (a stopped build is no try) and is queued for the down of the last device that holds it.
PREEMPT_MAX_S = 600


def preempt_hold(rec: dict[str, Any], sid: str, device: str) -> dict[str, Any]:
    """the up of session SID (on DEVICE, '' for solo) holds the paused build until its device goes down"""
    rec.setdefault("preempt", {})[sid] = device
    return rec


def preempt_live(
    rec: dict[str, Any] | None, alive: Callable[[str, str], bool]
) -> dict[str, str]:
    """the holders of REC (a bgcache.frozen record or a bgcache.want) whose session still runs: alive(sid, device)"""
    return {
        sid: dev
        for sid, dev in ((rec or {}).get("preempt") or {}).items()
        if alive(sid, dev)
    }


def preempt_over(
    rec: dict[str, Any], frozen_s: float, now: float | None = None
) -> bool:
    """the build has been frozen PREEMPT_MAX_S in all: FROZEN_S of earlier pauses (bgcache.json) and this one since rec['since']"""
    return (
        frozen_s + max(0.0, (now or time.time()) - float(rec.get("since") or 0))
        >= PREEMPT_MAX_S
    )


# A shared-cache build, MEASURED on 8 CPUs: 255 s alone, 329 and 358 s beside a few launches, 362 s on a quarter of the CPUs.
BUILD_USUAL = "4 to 6 minutes"


def not_finished(
    rec: dict[str, Any] | None, paused_since: float | None, now: float | None = None
) -> str:
    """What a launch without the shared cache says while the build has not finished: REC is the running build's record, None before
    it runs; PAUSED_SINCE is when its present pause began. The builder reports no progress, so this names the time it has run
    (without its pauses) beside the usual one and promises no end."""
    if rec is None or not rec.get("started"):
        ran = f"it is about to start and usually takes {BUILD_USUAL}"
    else:
        now = now or time.time()
        paused = float(rec.get("frozen_s") or 0) + max(0.0, now - (paused_since or now))
        s = max(0, round(now - float(rec["started"]) - paused))
        spent = f"{s // 60} min {s % 60} s" if s >= 60 else f"{s} s"
        ran = f"it has run {spent}, usually {BUILD_USUAL}"
    return f"the shared-cache build has not finished: {ran}; this start is slow, those after the build are not"
