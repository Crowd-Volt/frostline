"""frostline_store_mode.py: whose the shared store's files are on the disk. Read by the store (frostline_store.py), the namespace service
(frostline_nsd.py) and the arbiter, written by root alone (frostline_store.py prepare).

shared       The usual machine. The store is root's, and each account sees it through an idmapped read-only bind mount, in which every
             file shows as that account's own. There is no record.
one-owner    A machine whose disk takes no idmapped mount: an unprivileged container (its file systems are idmapped by the host already,
             and the kernel does not do that twice), or a file system without them. The runtime's checks want files of the account's own
             (receipts 0600, views 0700), so here they are the account's on the disk too. Then their owner does not protect them, and two
             things do: the store lies in a folder that only root can enter (`closed`, 0700), and the account reaches it only through a
             read-only bind mount, outside that folder. That works for one account, the one the record names.

The record is /etc/frostline/store-owner. A machine never goes from one mode to the other by itself (prepare)."""

import contextlib
import dataclasses
import json
import os
import stat
import tempfile
from pathlib import Path

RECORD = Path("/etc/frostline/store-owner")
ROOT_UID = 0  # whose the record and the closed folder are; the tests, which are not root, set their own
INSIDE = "store"  # the store's name in its closed folder


class BadRecord(Exception):
    """The record is there and says nothing that can be trusted: such a machine is not taken for a shared one."""


@dataclasses.dataclass(frozen=True)
class Owner:
    uid: int
    gid: int


def one_owner() -> Owner | None:
    """The account whose store this is, or None on a shared machine."""
    try:
        fd = os.open(RECORD, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    except OSError as error:
        raise BadRecord(f"{RECORD}: {error.strerror}") from error
    with os.fdopen(fd, "rb") as handle:
        held = os.fstat(fd)
        if (
            not stat.S_ISREG(held.st_mode)
            or held.st_uid != ROOT_UID
            or held.st_mode & 0o022
        ):
            raise BadRecord(f"{RECORD} is not a file that only root can write")
        text = handle.read(4096)
    try:
        doc = json.loads(text)
        uid, gid = doc["uid"], doc["gid"]
    except (ValueError, TypeError, KeyError) as error:
        raise BadRecord(f"{RECORD} names no account") from error
    if type(uid) is not int or type(gid) is not int or uid <= 0 or gid <= 0:
        raise BadRecord(f"{RECORD} names no account")
    return Owner(uid, gid)


def write(owner: Owner) -> None:
    """The record, whole or not at all."""
    RECORD.parent.mkdir(mode=0o755, exist_ok=True)
    handle, tmp = tempfile.mkstemp(prefix=".store-owner.", dir=RECORD.parent)
    try:
        with os.fdopen(handle, "w") as out:
            os.fchmod(out.fileno(), 0o644)
            out.write(json.dumps({"uid": owner.uid, "gid": owner.gid}) + "\n")
        os.replace(tmp, RECORD)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)


def closed(store: str | os.PathLike[str]) -> str:
    """The folder that keeps every account out of a one-owner store."""
    return os.path.dirname(os.fspath(store))


def is_closed(store: str | os.PathLike[str]) -> bool:
    """Whether that folder is root's, a real folder, and lets nobody else in."""
    try:
        held = os.lstat(closed(store))
    except OSError:
        return False
    return (
        stat.S_ISDIR(held.st_mode)
        and held.st_uid == ROOT_UID
        and stat.S_IMODE(held.st_mode) == 0o700
    )


def view_path(store: str | os.PathLike[str], uid: int, own: bool = False) -> str:
    """Where the account sees the store (`own`: its own published layers). A one-owner store's views lie beside its closed folder: in it
    the account could not reach them. So /var/lib/frostline-store.d/UID is the view in both modes."""
    base = closed(store) if one_owner() else os.fspath(store)
    return f"{base}.d/{uid}" + (".own" if own else "")
