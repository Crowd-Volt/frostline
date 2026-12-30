"""The one Python client of the session store (root ruling 11-26 "one state store"; design DESIGN-lifecycle-go.md section 4).

Who is up, in which state, whose, which prefix and supervisor pid lives only in frostline-core's SQLite store (the internal verb
_session, canon/go/cmd/frostline-core). Nothing in the state tree is a session authority: the run's own copy of its record
(run_session, recent_runs) and its boot record are documents of the same store, for `run show`, report and doctor. A store that
cannot answer raises SessionStoreError, never "no session". The app registry's records (who added an app, its launch recipe)
are in the store too. The supervisor alone buffers its writes while the core is down (root ruling 1: core down != devices
down)."""

import contextlib
import errno
import json
import math
import os
import select
import signal
import sys
import time
from collections.abc import Callable, Iterable, Mapping
from typing import Any

import frostline_corecall as CC

SOLO = "@solo"  # the key of the solo session (no --device)
BUFFER_MAX, BUFFER_BYTES = 256, 1 << 20
RESUME_WAIT_S = 120.0
# How long a command waits for a write that the core took. A write is never sent twice, so its wait has to cover the disk: the first commit
# after a checkpoint syncs the log (canon/go/adapters/sqlite/checkpoint.go) behind whatever else the machine still writes. MEASURED 12-29,
# 15.8 s behind 5 GB of a second account's install: `up` had ended with an internal error after 10 s, though the core went on. A core that is
# down fails at once as before. A supervisor (hold) keeps the short wait: it buffers its write and looks after its device meanwhile.
WRITE_WAIT_S = 90.0
_buffer: list = []  # the supervisor's writes the core did not take: (action, device or run, args, essential)
# in a supervisor only (hold): device -> the last record the core answered with
_held: dict[str, dict[str, Any]] | None = None


class SessionStoreError(OSError):
    """frostline-core could not be reached: a session question has no answer yet, so ask again"""

    unreachable = True  # as on frostline_corecall.CoreCallError: no answer is never "gone", "ended" or "nobody's"


class SessionRefused(OSError):
    """the core refused the call for good (invalid, too big, denied): the same call is never sent again"""


class TransitionRefused(SessionRefused):
    """the store refused a state change domain/lifecycle does not allow; nothing was written"""


def key(device: str | None) -> str:
    return device or SOLO


def runtime_of(session: Mapping[str, Any]) -> str | None:
    """the setup key of the iOS that SESSION runs (its variant token runtime.KEY, from `up --runtime`), None for the kit's default one"""
    words = str(session.get("variant") or "").split("+")
    return next((w[len("runtime.") :] for w in words if w.startswith("runtime.")), None)


def type_of(session: Mapping[str, Any]) -> str | None:
    """the id of the device type that SESSION was started as (its variant token devicetype.ID, from `up --device-type`), None when the
    start named none (frostline_devices.DEFAULT_ID)"""
    words = str(session.get("variant") or "").split("+")
    return next(
        (w[len("devicetype.") :] for w in words if w.startswith("devicetype.")), None
    )


def _call(action: str, device: str | None = None, **args: object) -> dict[str, Any]:
    wire: dict[str, Any] = {"action": action}
    if device is not None:
        wire["device"] = device
    try:
        wire.update(
            {
                k: json.dumps(v, separators=(",", ":"), allow_nan=False)
                for k, v in args.items()
                if v is not None
            }
        )
        if action in READS:
            return _again(
                "_session " + action,
                lambda: CC.core_call("_session", wire, "the session store", action),
            )
        if _held is None:
            return CC.core_call(
                "_session", wire, "the session store", action, WRITE_WAIT_S
            )
        return CC.core_call("_session", wire, "the session store", action)
    except (TypeError, ValueError) as e:  # not JSON (NaN)
        raise SessionRefused(errno.EINVAL, f"the session store: {action}: {e}") from e
    except CC.CoreCallError as e:
        kind = SessionStoreError if e.unreachable else SessionRefused
        if e.wire_code == "stale_session":
            kind = TransitionRefused
        raise kind(e.errno, str(e)) from e


# The store's reads: asking again changes nothing. One the core took but did not answer within CC.CALL_TIMEOUT_S is asked again for up to
# RESUME_WAIT_S (#3230's bound in the Go wait): MEASURED lab 3 .43 canary 12-16, `_ps` 10.3 s and `_session` 11.4 s on a box near OOM
# at a shared-cache build's end, each a failed caller although the core answered. A core that is down or refuses still fails at once.
READS = frozenset(
    {
        "get",
        "wait",
        "list",
        "live",
        "run-get",
        "boot-get",
        "run-recent",
        "app-list",
        "run-copies",
    }
)


def _again[T](what: str, call: Callable[[], T]) -> T:
    start = 0.0  # the clock is read only after a timeout, so the first call's wait counts as CALL_TIMEOUT_S
    asked = 0
    while True:
        try:
            got = call()
        except CC.CoreCallError as e:
            if not isinstance(e.__cause__, TimeoutError):
                raise
            asked += 1
            now = time.monotonic()
            start = start if asked > 1 else now - CC.CALL_TIMEOUT_S
            if now >= start + RESUME_WAIT_S:
                raise
            continue
        if asked:  # a retry never hides a stall
            print(
                f"store slow: {what} answered after {time.monotonic() - start:.0f} s",
                file=sys.stderr,
                flush=True,
            )
        return got


def retry[T](call: Callable[[], T], wait_s: float = RESUME_WAIT_S) -> T:
    """CALL's answer, waiting up to WAIT_S while a store cannot be reached"""
    end = time.monotonic() + wait_s
    while True:
        try:
            return call()
        except OSError as e:
            if not getattr(e, "unreachable", False) or time.monotonic() >= end:
                raise
            time.sleep(0.5)


def hold(
    wait_for: str | None = None,
    seed: Mapping[str, Any] | None = None,
    wait_s: float = RESUME_WAIT_S,
) -> None:
    """supervisor mode (ruling 1): while the core is down, read answers the last record it got plus the buffered writes and
    boot records are buffered; others fail closed. WAIT_FOR: wait, bounded, until it can be read. SEED: the parked
    worker's last-read record, so a re-exec while the core is down goes on with it at once."""
    global _held
    _held = {} if _held is None else _held
    if wait_for is not None:
        if seed:
            _held[wait_for] = dict(seed)
        retry(lambda: read(wait_for), wait_s)


def drain(wait_s: float = RESUME_WAIT_S) -> bool:
    """send the buffered writes before this process ends, waiting for the core; False: it did not come back in time"""
    try:
        retry(_flush, wait_s)
    except SessionStoreError:
        return False
    return True


# A process's pidfs inode names that one task until the next boot (Linux 6.9+, where a pidfd lives on pidfs; an execve keeps it).
# The session record names its supervisor by pid AND inode (supervisor_ino), so liveness needs no /proc: the supervisor is not
# dumpable, and a team box's /proc is hidepid=invisible, which hides it even from its own account (#2134). Go: internal/events.
PIDFS_MAGIC = 0x50494446


def pidfs_inode(pid: int) -> int | None:
    """the pidfs inode of process pid, or None when it is not there or this kernel's pidfds are anonymous inodes (one for every
    task: nothing to tell two apart by)"""
    try:
        fd = os.pidfd_open(pid)
    except (OSError, TypeError, ValueError, OverflowError):
        return None
    try:
        return fd_inode(fd)
    finally:
        os.close(fd)


def fd_inode(fd: int) -> int | None:
    """the pidfs inode of pidfd fd (None on a kernel whose pidfds are anonymous inodes)"""
    import ctypes  # only here: the CLI's start does not pay for it

    buf = ctypes.create_string_buffer(
        256
    )  # struct statfs; f_type (a long) is its first field
    if ctypes.CDLL(None, use_errno=True).fstatfs(fd, buf) != 0:
        return None
    if (
        int.from_bytes(buf.raw[: ctypes.sizeof(ctypes.c_long)], sys.byteorder)
        != PIDFS_MAGIC
    ):
        return None
    return os.fstat(fd).st_ino


def runs(pid: object, ino: object) -> bool:
    """process pid is the task whose pidfs inode is ino and has not exited (a zombie's pidfd polls readable); a record written
    before the inode was (no ino) never runs"""
    if (
        not isinstance(pid, int)
        or isinstance(pid, bool)
        or pid <= 0
        or not isinstance(ino, int)
        or ino <= 0
    ):
        return False
    try:
        fd = os.pidfd_open(pid)
    except (OSError, OverflowError):
        return False
    try:
        if fd_inode(fd) != ino:
            return False
        poll = select.poll()
        poll.register(fd, select.POLLIN)
        return not poll.poll(0)
    finally:
        os.close(fd)


IDENTITY_FILE = "monitor.id"  # a run's frame monitor names itself here: {"pid": N, "ino": M} (monitor.py)


def write_identity(folder: str | os.PathLike[str]) -> None:
    """this process names itself (pid and pidfs inode) in FOLDER/IDENTITY_FILE, so a stop signals it by pidfd: under
    hidepid=invisible no /proc listing shows a non-dumpable process, even to its own account"""
    pid = os.getpid()
    ino = pidfs_inode(pid)
    if ino is None:
        return
    path = os.path.join(folder, IDENTITY_FILE)
    tmp = f"{path}.{pid}"
    with open(tmp, "w") as f:
        json.dump({"pid": pid, "ino": ino}, f)
    os.replace(tmp, path)


def signal_identity(folder: str | os.PathLike[str], sig: int) -> bool:
    """send SIG to the process FOLDER/IDENTITY_FILE names, through a pidfd whose inode is the one it wrote (a reused pid is
    another task and is left alone); True when it was sent"""
    try:
        with open(os.path.join(folder, IDENTITY_FILE)) as f:
            doc = json.load(f)
    except (OSError, ValueError):
        return False
    pid, ino = (
        (doc.get("pid"), doc.get("ino")) if isinstance(doc, dict) else (None, None)
    )
    if (
        not isinstance(pid, int)
        or isinstance(pid, bool)
        or pid <= 0
        or not isinstance(ino, int)
        or ino <= 0
    ):
        return False
    try:
        fd = os.pidfd_open(pid)
    except OSError:
        return False
    try:
        if fd_inode(fd) != ino:
            return False
        signal.pidfd_send_signal(fd, sig)
        return True
    except OSError:
        return False
    finally:
        os.close(fd)


def read(device: str) -> dict[str, Any] | None:
    """the stored record of a device ('@solo' = the solo session), as written, or None"""
    held = _held if _held is not None else {}
    try:
        _flush()
        doc = _call("get", device).get("doc")
    except SessionStoreError:
        if device not in held:
            raise
        return dict(held[device])
    if not isinstance(doc, dict):
        return held.pop(device, None) and None
    held[device] = dict(doc)
    return doc


def wait(device: str, rev: int, wait_s: float) -> tuple[dict[str, Any] | None, int]:
    """the stored record of a device and its revision, as soon as that is no longer REV (what the last call answered; 0: none yet),
    or as it stands after WAIT_S (one call waits 5 s at most). The core hears of each write itself, so nothing is looked at on a
    timer."""
    got = _call(
        "wait", device, doc={"rev": rev, "ms": max(0, math.ceil(wait_s * 1000))}
    )
    doc = got.get("doc")
    return (doc if isinstance(doc, dict) else None), int(got.get("rev") or 0)


def write(device: str, doc: Mapping[str, Any]) -> None:
    _call("put", device, doc=doc)


def merge(
    device: str,
    doc: Mapping[str, Any],
    fields: Iterable[str],
    expect: Mapping[str, Any] | None = None,
) -> bool:
    """change only FIELDS of the stored record, while it is still doc's session (id) and holds every EXPECT value: one
    compare-and-set in the store. True when it wrote."""
    _flush()
    names = list(fields)
    sent = {k: doc[k] for k in ("id", *names) if k in doc}  # a call frame holds 64 KiB
    got = _call("merge", device, doc=sent, fields=names, expect=expect)
    return bool(got.get("wrote"))


def list_all(live: bool = False) -> dict[str, dict[str, Any]]:
    for _ in range(3):  # reply-sized pages of one snapshot; the core may let it go
        out: dict[str, dict[str, Any]] = {}
        got = _call("live" if live else "list")  # live: no ended or failed one
        while not got.get("expired"):
            out.update(got.get("sessions") or {})
            if "next" not in got:
                return out
            got = _call("list", got["next"])
    raise SessionStoreError(errno.EAGAIN, "the session list changed under every read")


# The run's own copy of its session record, its boot record and the app registry's records are advisory (run show, doctor, an app's
# adder and recipe): a store that cannot answer is no record, which every reader treats as nobody's and nothing known (fail closed).


def run_doc(action: str, run_id: str) -> dict[str, Any] | None:
    """the run's own copy of its session record ('run-get') or its boot record ('boot-get'), None when there is none"""
    try:
        doc = _call(action, run_id).get("doc")
    except OSError:
        return None
    return doc if isinstance(doc, dict) else None


def run_session(run_id: str) -> dict[str, Any] | None:
    return run_doc("run-get", run_id)


def recent_runs(limit: int = 60) -> list[tuple[str, dict[str, Any]]]:
    """the copies of the session records of the LIMIT runs written last, newest first: (run id, record)"""
    try:
        got = _call("run-recent", str(limit)).get("runs") or []
    except OSError:
        return []
    return [(r["run"], r["doc"]) for r in got if isinstance(r.get("doc"), dict)]


def app_records() -> dict[str, dict[str, Any]]:
    """the app registry's records by entry ('NAME' or 'OWNER/NAME'): {'by': who added a shared app, 'launch': its stored recipe}"""
    try:
        return _call("app-list").get("apps") or {}
    except OSError:
        return {}


def run_copies() -> set[tuple[str, str]]:
    """the launches' copies that kept flow runs name, (folder, its receipt's sha256): `up --state` can start them. A store that cannot answer
    is an error here: `gc` would take them for copies that nobody needs"""
    got = _call("run-copies").get("copies") or []
    return {(c["dir"], c["receipt_sha256"]) for c in got}


def app_launch_write(entry: str, launch: Mapping[str, Any] | None) -> None:
    _call("app-launch-put", entry, **({} if launch is None else {"doc": launch}))


def boot_write(run_id: str, doc: Mapping[str, Any]) -> None:
    args = {"doc": json.loads(json.dumps(doc))}
    if _held is None:
        _flush()
        _call("boot-put", run_id, **args)
        return
    _buffer[:] = [e for e in _buffer if e[:2] != ("boot-put", run_id)]
    _keep(("boot-put", run_id, args, False))
    with contextlib.suppress(
        SessionStoreError
    ):  # it stays queued until the core is back
        _flush()


def _report(e: SessionRefused, dropped: list) -> None:
    print(
        f"frostline: {e}; not written: {', '.join(dropped)}",
        file=sys.stderr,
        flush=True,
    )


def _flush() -> None:  # in order; each write keeps its own id fence
    while _buffer:
        action, name, args, _ = _buffer[0]
        if action == "merge":
            _supervisor_send(name, args)
        else:
            try:
                _call(action, name, **args)
            except SessionRefused as e:
                _report(e, ["the boot record"])
        _buffer.pop(0)


def _supervisor_send(device: str, args: dict[str, Any]) -> list:
    """one supervisor merge; the fields the store took. What it refuses for good is reported and never sent again as it
    was: after a refused state change (the record moved on) the rest goes in; after any other refusal each field goes by
    itself, the state first, so one bad field never holds back a session's end. An unreachable core raises."""
    fields = args["fields"]
    try:
        return fields if _call("merge", device, **args).get("wrote") else []
    except SessionRefused as e:
        _report(e, fields)
        if isinstance(e, TransitionRefused):
            parts = [[f for f in fields if f != "state"]]
        else:
            parts = [[f] for f in sorted(fields, key=lambda f: f != "state")]
        doc = args["doc"]
        return [
            f
            for part in parts
            if 0 < len(part) < len(fields)
            for f in _supervisor_send(
                device,
                dict(
                    args,
                    doc={k: doc[k] for k in ("id", *part) if k in doc},
                    fields=part,
                ),
            )
        ]


def _keep(entry: tuple[str, str, dict[str, Any], bool]) -> None:
    """bounded by count and bytes: progress is dropped first, state changes stay"""
    _buffer.append(entry)
    while (
        len(_buffer) > BUFFER_MAX
        or sum(len(json.dumps(e[2])) for e in _buffer) > BUFFER_BYTES
    ):
        _buffer.pop(next((i for i, e in enumerate(_buffer) if not e[3]), 0))


def supervisor_merge(
    device: str,
    sid: str,
    changes: Mapping[str, Any],
    expect: Mapping[str, Any] | None = None,
) -> bool:
    """merge CHANGES while the record is still session SID and holds every EXPECT value (checked by the store, at a replay too);
    buffered while the core cannot be reached. True: all of it written or buffered; False: not written, or not all of it"""
    doc = json.loads(json.dumps(dict(changes, id=sid)))
    args = {"doc": doc, "fields": list(changes), "expect": expect}
    try:
        _flush()
        took = _supervisor_send(device, args)
    except SessionStoreError:
        _keep(("merge", device, args, "state" in changes))
        took = args["fields"]
    held = (_held or {}).get(device, {})
    if held.get("id") == sid:
        held.update({k: doc[k] for k in took if k in doc})
    return len(took) == len(changes)


def ps() -> dict[str, Any]:
    """the core's `ps` answer for the caller: the live devices (with their pids and prefix) and the device processes of no
    live session. A caller sees what `ps` shows them."""
    try:
        return _again("_ps", lambda: CC.core_call("_ps", {}, "the process query", "ps"))
    except CC.CoreCallError as e:
        kind = SessionStoreError if e.unreachable else SessionRefused
        raise kind(e.errno, str(e)) from e


def live(include_internal: bool = True) -> list[dict[str, Any]]:
    """the live devices as ps rows (device, owner, session, prefix, internal, ...)"""
    return [d for d in ps()["devices"] if include_internal or not d.get("internal")]


def scan() -> list[dict[str, Any]]:
    """every device process ps shows, a live device's or a leftover's: [{pid, prefix}]"""
    out = ps()
    return [
        {"pid": pid, "prefix": row.get("prefix")}
        for row in (*out["devices"], *out["leftover"])
        for pid in row.get("pids", [])
    ]
