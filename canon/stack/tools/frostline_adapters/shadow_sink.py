"""Bounded service-owned storage for tap shadow diagnostics."""

import fcntl
import json
import os
import stat
import time
from collections.abc import Mapping
from pathlib import Path

MAX_BYTES = 128 * 1024
MAX_RECORD_BYTES = 1024
MIN_RECORD_INTERVAL_NS = 50_000_000


def _private_fd(path: Path) -> int:
    fd = os.open(
        path, os.O_RDWR | os.O_CREAT | os.O_APPEND | os.O_CLOEXEC | os.O_NOFOLLOW, 0o600
    )
    info = os.fstat(fd)
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_uid != os.geteuid()
        or info.st_nlink != 1
    ):
        os.close(fd)
        raise OSError("invalid shadow journal")
    if stat.S_IMODE(info.st_mode) != 0o600:
        os.fchmod(fd, 0o600)
    return fd


def _recover_tail(fd: int, size: int) -> tuple[int, int | None]:
    limit = min(size, MAX_BYTES)
    start = size - limit
    data = os.pread(fd, limit, start)
    end = data.rfind(b"\n")
    while end >= 0:
        previous = data.rfind(b"\n", 0, end)
        line = data[previous + 1 : end]
        try:
            entry = json.loads(line)
            at = entry.get("at_ns") if isinstance(entry, dict) else None
            if isinstance(at, int):
                total = start + end + 1
                os.ftruncate(fd, total)
                return total, at
        except ValueError:
            pass
        end = previous
    os.ftruncate(fd, 0)
    return 0, None


def _append(path: Path, now: int, record: bytes) -> None:
    fd = _private_fd(path)
    try:
        size = os.fstat(fd).st_size
        if size:
            tail = os.pread(fd, MAX_RECORD_BYTES, max(0, size - MAX_RECORD_BYTES))
            try:
                if not tail.endswith(b"\n"):
                    raise ValueError("incomplete shadow record")
                line = tail.splitlines()[-1]
                previous = json.loads(line)
                at = previous.get("at_ns") if isinstance(previous, dict) else None
                if not isinstance(at, int):
                    raise ValueError("missing shadow timestamp")
            except (ValueError, IndexError):
                size, at = _recover_tail(fd, size)
            if isinstance(at, int) and 0 <= now - at < MIN_RECORD_INTERVAL_NS:
                return
        if size + len(record) <= MAX_BYTES:
            os.write(fd, record)
            return
    finally:
        os.close(fd)

    os.replace(path, path.with_suffix(".jsonl.1"))
    fd = _private_fd(path)
    try:
        os.write(fd, record)
    finally:
        os.close(fd)


def record(state: Path, fields: Mapping[str, object]) -> None:
    """Log a bounded record without delaying taps when another writer holds the lock."""
    try:
        now = time.monotonic_ns()
        entry = (
            json.dumps({**fields, "at_ns": now}, separators=(",", ":")).encode() + b"\n"
        )
        if len(entry) > MAX_RECORD_BYTES:
            return
        path = state / "tap-shadow.jsonl"
        lock = _private_fd(state / "tap-shadow.lock")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            _append(path, now, entry)
        finally:
            os.close(lock)
    except (OSError, ValueError, TypeError, IndexError):
        return
