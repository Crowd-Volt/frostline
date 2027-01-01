#!/usr/bin/python3 -IB
"""frostline_nsd.py: the namespace service (tenancy P2 round 2). Root's, socket-activated (frostline-nsd.socket), the one place
that makes mount namespaces and starts processes inside them. It replaces the label-carrying launcher of round 1: no file an
account can run carries a privilege, there is no AppArmor allowance and no user namespace anywhere.

WHO MAY ASK. Every account connects to /run/frostline-nsd/nsd.sock (0666). The service takes the caller's identity from the
kernel (SO_PEERCRED, SO_PEERPIDFD, /proc of that pidfd's process), never from the message, and sorts it into a class:
  root     uid 0 (the installer): may drop an account's namespace
  device   a process of a device's launch unit (cgroup ios-linux-app-*, or any thread with no_new_privs)
  account  everything else of a non-root uid
A peer of either class in the core's cgroup (frostline-core.service, or a child cgroup of it) may not ask for a device tree.
FIXED OPERATIONS (frostline_nsproto.py has the table). Nothing here mounts, execs or opens a path because a message names it:
  the namespace is built from the kit this service runs from, the store pointer root wrote (/etc/frostline/store), the account's
  own views in the store, and the account's own state folder (a folder it owns, 0700); the programs are a fixed table of the
  kit's own: libexec/frostline-core, python3 + frostline_tree.py (a device's supervisor `host` and tree `tree`), and python3 + a
  tool under <kit>/stack/tools (`enter`). The account supplies arguments and an environment for them (a tree: only the worker
  script it supervises, its arguments and a typed environment), and they start as the account with no capability (a device's
  supervisor and tree: no supplementary group either). A mount request runs as the account too (CAP_SYS_ADMIN only), never as root.

WHAT A WORKER IS. The accept loop forks one worker per connection (no threads: setns needs a single-threaded caller). The worker
forks the child that becomes the account's process: it joins the account's mount namespace as root, moves itself into the
caller's cgroup (so the unit that asked owns it: limits, cgroup.kill, journal), then drops to the account. Where it must still make
mounts (a supervisor's or a tree's namespace) it drops only the user id and keeps CAP_SYS_ADMIN and CAP_SETPCAP until the last
mount is made, so every path it opens is opened with the account's own file rights; then it clears every capability, sets
no_new_privs and execs. The account's own code never runs with a capability.

The account's namespace (kept alive by an idle root-owned process that lives in it, `frostline-ns-holder`, with no capability) holds what the runtime's
installed layout assumes: /var/lib/frostline is the account's real state folder, the kit and the shared store's folders are
read-only mounts, /etc/frostline is a read-only tmpfs of root's files ending in `userns.json` (the record of what is trusted), with
one live folder in it: root's /etc/frostline/pool (the warm pool's policy, the count of devices), bound read-only, so a running core
reads a change at once.
"""

import ctypes
import errno
import fcntl
import hashlib
import json
import os
import pwd
import re
import resource
import select
import shutil
import signal
import socket
import stat
import struct
import sys
import tempfile
import time
from collections.abc import Callable, Generator
from pathlib import Path
from types import ModuleType
from typing import IO, Any, NoReturn

HERE = os.path.dirname(os.path.realpath(__file__))
KIT = os.path.dirname(os.path.dirname(HERE))  # <kit>/stack/tools/frostline_nsd.py
SERVE_PID: int | None = None  # the serving process; its workers are its children


def orphaned() -> bool:
    """True in a worker whose serving process has ended: the unit's KillMode=process keeps workers over a restart (a kit switch or a
    rollback among them), and the service that runs now may be another kit's."""
    return SERVE_PID is not None and os.getppid() != SERVE_PID


def _root_chain(path: str) -> None:
    """Before anything else is imported: this file's folder and every folder above it is root's and closed to others (python -I
    leaves the script's folder off sys.path; it is added below, so what it holds must be root's)."""
    cur = ""
    for part in [""] + [p for p in path.split("/") if p]:
        cur += part + "/" if part else "/"
        st = os.lstat(cur)
        if st.st_uid != 0 or st.st_mode & 0o022 or stat.S_ISLNK(st.st_mode):
            raise SystemExit(
                f"frostline-nsd: refused: {cur} is not root's or is writable by others"
            )


if __name__ == "__main__" and os.geteuid() == 0:
    _root_chain(HERE)
sys.path.insert(0, HERE)

# Everything a worker will import is imported NOW, from the host's file system: after a worker has joined an account's mount namespace
# a lazy import would read whatever that namespace shows at those paths. (check_kit_mounts below is the second guard.)
import contextlib  # noqa: E402
import io  # noqa: E402

import frostline_arbiter as ARB  # noqa: E402
import frostline_mount  # noqa: E402
import frostline_nsguard as ng  # noqa: E402
import frostline_nsproto as proto  # noqa: E402
import frostline_resident as RES  # noqa: E402
import frostline_seccomp  # noqa: E402
import frostline_store_mode as store_mode  # noqa: E402

CLONE_NEWNS, CLONE_NEWIPC = os.CLONE_NEWNS, os.CLONE_NEWIPC
MS_RDONLY, MS_NOSUID, MS_NODEV, MS_NOEXEC, MS_REMOUNT, MS_BIND, MS_REC = (
    1,
    2,
    4,
    8,
    32,
    4096,
    16384,
)
MS_PRIVATE, MS_SLAVE, MS_SHARED = 1 << 18, 1 << 19, 1 << 20
CAP_SETPCAP, CAP_SYS_ADMIN = 8, 21
PR_CAPBSET_DROP, PR_SET_KEEPCAPS, PR_CAP_AMBIENT, PR_CAP_AMBIENT_CLEAR_ALL = (
    24,
    8,
    47,
    4,
)
PR_SET_NO_NEW_PRIVS, PR_SET_DUMPABLE = 38, 4
SO_PEERCRED, SO_PEERPIDFD = 17, 77
LANDLOCK_SCOPES_ABI = (
    6  # the first Landlock ABI that scopes signals and abstract unix sockets
)
MOUNT_ATTR_RDONLY, AT_RECURSIVE, AT_FDCWD = 1, 1 << 15, -100
SYS_OPEN_TREE, SYS_MOVE_MOUNT, SYS_MOUNT_SETATTR = 428, 429, 442
SYS_PIVOT_ROOT = 41
OPEN_TREE_CLONE, AT_EMPTY_PATH, MOVE_F_EMPTY, MOVE_T_EMPTY = 1, 0x1000, 4, 0x40
MOVE_MOUNT_BENEATH = 0x200  # Linux 6.5: under the mount open on the target, which stays on top until it is detached
MOUNT_ATTR_NOSUID, MOUNT_ATTR_NODEV = 2, 4
LINUX_CAPABILITY_VERSION_3 = int("20080522", 16)

TREE_PROC_OPTIONS = "hidepid=invisible"  # a device tree's own procfs (#2134, D314)
STATE_TARGET = "/var/lib/frostline"  # where the account's state shows inside its namespace (cache keys and seals contain this path)
ETC = "/etc/frostline"
RECORD = ETC + "/userns.json"
STORE_POINTER = (
    ETC + "/store"
)  # root's, written by install.sh: the shared store's root, one line
# the front the runtime's own steps call to reach the core (/etc/frostline/wrapper): this kit's own, which is what /usr/local/bin/frostline runs
WRAPPER = os.path.join(KIT, "libexec", "frostline-client", "frostline-linux-arm64")
ADMIN_FILES = (
    "native-build",  # A4: the compiler lane, root's read-only /opt/frostline-toolchain that a device's pbrec runs; #3088 reads it
    "run",
    "frame-step",
    "ksm",
    "ksm-team",
    "park",
    "guest-ids",
    "readahead",  # SEC-3454 F1: a single-use machine's `off` (install.sh readahead_policy), read by frostline_core.readahead_dir
)  # root's settings, copied (when root-owned and 0644-or-tighter) into the namespace
# root's live settings folder (the warm pool's policy, Go hostfacts.WarmPoolFile, and the count of devices, load.DevicesFile): made root's 0755 when missing and bound
# read-only into the namespace, never copied, so an admin's change reaches a running core at its next down (a copy is taken only at a
# build, and a build waits for every device to end, a standby among them). Its readers judge the folder and the file by what they see,
# which is the host's own owner and mode: one that is not root's or is writable by others turns the pool off and says why.
POOL_DIR = ETC + "/pool"
HEX64 = re.compile(r"[0-9a-f]{64}")
STORE_FIXED = ("cache/runtimes", "derived")
STORE_FILES = ("machine.json",)
STORE_KEYED = ("protected/views", "protected/dyld")
# Requests open at once, one worker process each. A running device holds two for its whole life (its supervisor's and its tree's); the
# rest come and go. So this count holds an account to the devices that the machine's memory carries, whatever its core says: the core
# counts the same (canon/go/domain/load/most.go has the reasons, tests/test_nsd.py compares the numbers) and refuses first, in words.
# Where the administrator opened the count, one account may hold what the most devices of one core need, and never more than a quarter
# of all, so an account at its limit leaves room for others. Then a small machine's memory says less: a worker holds about 3 MiB of
# root's memory, which no account's own limit counts, and a device takes well over 128 MiB.
DEVICE_SHARE = 680 << 20
FEWEST_DEVICES = 47
CORE_DEVICES = 248  # the control channels a core can keep, one a device (frostline-core.service FileDescriptorStoreMax)
DEVICES_FILE = (
    POOL_DIR + "/devices"
)  # the administrator's: DEVICES_WORD opens the count
DEVICES_WORD = "memory"
WORKERS_PER_DEVICE = 2
PASSING_WORKERS = (
    16  # starts, stops, the runtime's own devices and questions beside devices that run
)
MAX_WORKERS = 2048
MAX_WORKERS_PER_UID = WORKERS_PER_DEVICE * CORE_DEVICES + PASSING_WORKERS
SIGNALS = {
    signal.SIGTERM,
    signal.SIGINT,
    signal.SIGHUP,
    signal.SIGQUIT,
    signal.SIGUSR1,
    signal.SIGUSR2,
}

MNT_DETACH = 2
_libc = ctypes.CDLL(None, use_errno=True)
_libc.mount.argtypes = [
    ctypes.c_char_p,
    ctypes.c_char_p,
    ctypes.c_char_p,
    ctypes.c_ulong,
    ctypes.c_char_p,
]
_libc.umount2.argtypes = [ctypes.c_char_p, ctypes.c_int]
_libc.syscall.restype = ctypes.c_long
_libc.prctl.argtypes = [
    ctypes.c_int,
    ctypes.c_ulong,
    ctypes.c_ulong,
    ctypes.c_ulong,
    ctypes.c_ulong,
]


class Refused(Exception):
    """A request the service will not carry out: the message is for the caller."""

    def __init__(self, why: str, code: str = "refused") -> None:
        super().__init__(why)
        self.code = code


def _err(what: str) -> Refused:
    return Refused(f"{what}: {os.strerror(ctypes.get_errno())}", "os")


def mount(
    src: str | None, dst: str, fstype: str | None, flags: int, data: str | None = None
) -> None:
    rc = _libc.mount(
        src.encode() if src else None,
        dst.encode(),
        fstype.encode() if fstype else None,
        flags,
        data.encode() if data else None,
    )
    if rc:
        raise _err(f"mount {src} -> {dst} ({fstype} {flags:#x})")


def set_ro_recursive(path: str) -> None:
    attr = (ctypes.c_uint64 * 4)(MOUNT_ATTR_RDONLY, 0, 0, 0)
    if (
        _libc.syscall(
            ctypes.c_long(SYS_MOUNT_SETATTR),
            ctypes.c_int(AT_FDCWD),
            ctypes.c_char_p(path.encode()),
            ctypes.c_uint(AT_RECURSIVE),
            ctypes.byref(attr),
            ctypes.c_size_t(32),
        )
        < 0
    ):
        raise _err("mount_setattr ro " + path)


# ---- trust, checked as root before anything is mounted ------------------------------------------------------------------------


def check_root_path(path: str, owners: tuple[int, ...] = (0,)) -> str:
    """path is canonical (no link components), and it and every parent are directories (the last one may be a file) owned by one
    of owners (root) and not writable by group or other. A sticky or setgid bit does not excuse a writable folder."""
    if not path.startswith("/") or os.path.realpath(path) != path:
        raise Refused(f"{path} is not a canonical path")
    chain, cur = ["/"], ""
    for p in path.split("/"):
        if p:
            cur += "/" + p
            chain.append(cur)
    for i, p in enumerate(chain):
        st = os.lstat(p)
        if st.st_uid not in owners or st.st_mode & 0o022:
            raise Refused(f"{p} is not owned by root or is writable by others")
        if i < len(chain) - 1 and not stat.S_ISDIR(st.st_mode):
            raise Refused(f"{p} is not a directory")
        if stat.S_ISLNK(st.st_mode):
            raise Refused(f"{p} is a link")
    return path


def account_state(state: str, uid: int) -> str:
    """The account's real state folder: canonical, a directory it owns, 0700 (made when missing, but only as a child of an
    existing folder it can write: the caller runs this with the account's own file rights)."""
    if not state.startswith("/") or "\0" in state:
        raise Refused("--state must be an absolute path")
    state = os.path.normpath(state)
    try:
        os.mkdir(state, 0o700)
    except FileExistsError:
        pass
    except OSError as e:
        raise Refused(f"state folder {state}: {e.strerror}") from e
    real = os.path.realpath(state)
    st = os.lstat(real)
    if (
        not stat.S_ISDIR(st.st_mode)
        or st.st_uid != uid
        or stat.S_IMODE(st.st_mode) & 0o077
    ):
        raise Refused(f"state folder {real} must be a directory of yours with mode 700")
    return real


def own_state(named: object, home: str) -> str:
    """The one state folder a namespace of the account is built for: its own, `<home>/.local/state/frostline` by its passwd entry
    (the core's unit, the installer and the store all mean that one). A request may name it or leave it out. Any other folder (a
    client under another HOME or FROSTLINE_STATE) is refused before anything is touched: the namespace is the account's, and what a
    caller's environment says can neither move it nor end it. -> the account's state folder, as the service names it."""
    own = os.path.join(os.path.normpath(home), ".local", "state", "frostline")
    if named is None:
        return own
    if not isinstance(named, str) or not named.startswith("/") or "\0" in named:
        raise Refused("the state folder must be an absolute path", "state")
    want = os.path.normpath(named)
    if want != own:  # text only: root walks no path a caller chose (REVIEW-2112 2)
        raise Refused(
            f"this account's Frostline state is {own}, not {want}: unset FROSTLINE_STATE",
            "state",
        )
    return own


def store_root() -> str | None:
    try:
        with open(STORE_POINTER) as f:
            root = f.read().strip()
    except OSError:
        return None
    return check_root_path(root) if root else None


def store_parts(root: str, own: str | None = None) -> list[tuple[str, str]]:
    """[(relative path, source)]: the store folders that exist (under the account's view of the store, see store_view; the keyed
    ones, views and dyld caches, from the account's own published folder). Only fixed names and 64-hex keys."""
    out = []
    for rel in STORE_FIXED:
        src = os.path.join(root, rel)
        if os.path.isdir(src):
            out.append((rel, src))
    for rel in STORE_FILES:
        src = os.path.join(root, rel)
        if os.path.isfile(src):
            out.append((rel, src))
    for rel in STORE_KEYED if own else ():
        base = os.path.join(own or root, rel)
        try:
            names = sorted(os.listdir(base))
        except OSError:
            continue
        for name in names:
            if HEX64.fullmatch(name) and os.path.isdir(os.path.join(base, name)):
                out.append((os.path.join(rel, name), os.path.join(base, name)))
    return out


def unescape(text: str) -> str:
    """mountinfo writes space, tab, newline and backslash as octal escapes."""
    return re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), text)


def mountinfo_rows(text: str | None = None) -> list[tuple[str, str, list[str], str]]:
    """[(mount point, root within its file system, options, fs type)] of this mount namespace."""
    if text is None:
        with open("/proc/self/mountinfo") as f:
            text = f.read()
    rows = []
    for line in text.splitlines():
        fields = line.split()
        try:
            dash = fields.index("-")
        except ValueError:
            continue
        rows.append(
            (
                unescape(fields[4]),
                unescape(fields[3]),
                fields[5].split(","),
                fields[dash + 1],
            )
        )
    return rows


def expected_root(path: str, rows: list[tuple[str, str, list[str], str]]) -> str:
    """The `root` field a bind mount of the folder `path` shows in mountinfo (its path inside the file system it lives on)."""
    best = None
    for point, root, _, _ in rows:
        if path == point or path.startswith(point.rstrip("/") + "/"):
            if best is None or len(point) > len(best[0]):
                best = (point, root)
    if best is None:
        raise Refused(f"{path} is on no mount")
    rel = path[len(best[0]) :].lstrip("/")
    return (best[1].rstrip("/") + "/" + rel).rstrip("/") or "/"


def store_view(
    root: str,
    uid: int,
    rows: list[tuple[str, str, list[str], str]] | None = None,
    own: bool = False,
) -> str:
    """The account's view of the store: `<root>.d/<uid>`, an idmapped read-only bind mount of the store the installer made as root
    (frostline_store.py attach). Inside it every file shows as the account's own with the mode it was built with, which is what the
    runtime's checks of the layers (owned by the user, 0600 receipts, 0700 views) were written for; nothing there can be written,
    by anyone, through it. Refused unless mountinfo says exactly that. `own` is the account's own published layers (its views and
    dyld caches, `<root>.a/<uid>`, never another account's): `<root>.d/<uid>.own`.
    On a one-owner machine (frostline_store_mode) the files are that account's own on the disk and the view is a plain read-only bind. Then
    the folder that keeps the account from the store itself must be shut, and no other account has a view. (mountinfo says `idmapped` of a
    plain bind too when the disk is, as in an unprivileged container, so the word proves nothing there.)"""
    try:
        one = store_mode.one_owner()
    except store_mode.BadRecord as error:
        raise Refused(str(error), "store") from error
    if one and one.uid != uid:
        raise Refused(
            "Frostline on this machine is for one account, and it is another one: its disk cannot show one store to several",
            "store",
        )
    if one and not store_mode.is_closed(root):
        raise Refused(
            f"{store_mode.closed(root)} must be root's with mode 0700, as the store in it is the account's own on the disk: run the installer again",
            "store",
        )
    view = store_mode.view_path(root, uid, own)
    rows = mountinfo_rows() if rows is None else rows
    want = expected_root(f"{root}.a/{uid}" if own else root, rows)
    for point, mroot, options, _ in rows:
        if (
            point == view
            and "ro" in options
            and (one is not None or "idmapped" in options)
            and mroot == want
        ):
            check_root_path(
                os.path.dirname(view)
            )  # the folder that holds the account's mount points: root's, closed to others
            return view
    raise Refused(
        f"{view} is not a read-only {'' if one else 'idmapped '}mount of {root} (installer: frostline_store.py attach --account NAME)"
    )


def admin_files() -> dict[str, str]:
    """{name: text} of root's settings files that are root-owned, 0644 or tighter, regular, small."""
    out = {}
    for name in ADMIN_FILES:
        p = os.path.join(ETC, name)
        try:
            st = os.lstat(p)
            if (
                not stat.S_ISREG(st.st_mode)
                or st.st_uid != 0
                or st.st_mode & 0o022
                or st.st_size > 4096
            ):
                continue
            check_root_path(ETC)
            with (
                open(p, encoding="utf-8", errors="replace") as f
            ):  # as the host's readers do (frostline_run.policy_status): text that is not UTF-8 is a policy error there, so it must reach the namespace, not be dropped
                text = f.read()
            if name == "native-build":
                # A4: every account's pbrec runs the tools in the folder it names, so it is passed on only when that folder is
                # root's all the way up and closed to others: one an account could write would let it plant those tools
                lane = text.strip()
                if not os.path.isdir(check_root_path(lane)):
                    continue
            out[name] = text
        except (OSError, Refused):
            continue
    return out


def open_pool_dir() -> int:
    """An O_PATH descriptor of the host's POOL_DIR (made root's 0755 when missing), under the root-checked ETC: a folder, never a link."""
    check_root_path(ETC)
    with contextlib.suppress(FileExistsError):
        os.mkdir(POOL_DIR)
        os.chmod(
            POOL_DIR, 0o755
        )  # its own folder only, whatever the umask (one already there is the admin's: left as it is)
    try:
        fd = os.open(
            POOL_DIR, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
        )
    except OSError as e:
        raise Refused(f"{POOL_DIR} is not a folder ({e.strerror})", "install") from None
    return fd


def pool_id() -> list[int] | None:
    """The host's POOL_DIR as a bind sees it (device and inode), None when it is not there: a bind follows the inode, so a
    namespace whose record names another one shows a folder the admin replaced (or none: an older service made it)."""
    try:
        st = os.lstat(POOL_DIR)
    except OSError:
        return None
    return [st.st_dev, st.st_ino]


def bind_pool_dir(fd: int) -> None:
    """The host's POOL_DIR (fd, open_pool_dir) bound at the new ETC's POOL_DIR: read-only, nosuid, nodev, noexec, private, nothing
    under it."""
    try:
        mount(f"/proc/self/fd/{fd}", POOL_DIR, None, MS_BIND)
        mount(
            None,
            POOL_DIR,
            None,
            MS_BIND | MS_REMOUNT | MS_RDONLY | MS_NOSUID | MS_NODEV | MS_NOEXEC,
        )
        # private (this mount only): the namespace's / is a slave of the host's, so the bind would otherwise take mounts made
        # under the host's folder after it was made (lab 8: shared:348 master:1)
        mount(None, POOL_DIR, None, MS_PRIVATE)
    finally:
        os.close(fd)


def make_etc(files: dict[str, str]) -> None:
    """In the new namespace, the namespace's ETC: root's files in a tmpfs made read-only for good (nothing that runs in the
    namespace holds CAP_SYS_ADMIN), and the host's POOL_DIR bound read-only in it (opened here, in this namespace: a bind's source
    must be a mount of it, and before the tmpfs hides the host's folder)."""
    pool = open_pool_dir()
    mount(
        "frostline-etc",
        ETC,
        "tmpfs",
        MS_NOSUID | MS_NODEV | MS_NOEXEC,
        "size=1m,mode=0755",
    )
    for fname, text in files.items():
        p = os.path.join(ETC, fname)
        with open(p, "w") as f:
            f.write(text)
        os.chmod(p, 0o644)
    os.mkdir(POOL_DIR, 0o755)
    mount(
        None,
        ETC,
        None,
        MS_BIND | MS_REMOUNT | MS_RDONLY | MS_NOSUID | MS_NODEV | MS_NOEXEC,
    )
    bind_pool_dir(pool)


def settings_digest(admin: dict[str, str]) -> str:
    """What a namespace's copies of root's settings were: a live one whose digest differs is built again at the next core start."""
    return hashlib.sha256(json.dumps(admin, sort_keys=True).encode()).hexdigest()


def ns_record(
    uid: int,
    gid: int,
    state: str,
    kit: str,
    trusted: list[str],
    parts: list[str],
    root: str | None,
    admin: dict[str, str],
) -> dict[str, Any]:
    """The namespace's record (its /etc/frostline/userns.json, and nsd's own copy with the holder added)."""
    return {
        "version": 1,
        "uid": uid,
        "gid": gid,
        "state": STATE_TARGET,
        "real_state": state,
        "kit": kit,
        "trusted": trusted,
        "parts": parts,
        "store": root,
        "net": ARB.net_of(
            uid
        ),  # the account's forward address range (team.json; 0 on a box of one account)
        "settings": settings_digest(
            admin
        ),  # of the root settings files copied in (the ones this namespace was built with)
        "team": ARB.is_team_box(),  # the namespace hides /etc/frostline/team.json: this is how the runtime inside it tells a team box
        "pool": pool_id(),  # the folder bound (make_etc): another one on the host is taken at the next core start
        "pid": 0,
    }


# ---- privileges ---------------------------------------------------------------------------------------------------------------


class CapHdr(ctypes.Structure):
    _fields_ = [("version", ctypes.c_uint32), ("pid", ctypes.c_int)]


class CapData(ctypes.Structure):
    _fields_ = [
        ("effective", ctypes.c_uint32),
        ("permitted", ctypes.c_uint32),
        ("inheritable", ctypes.c_uint32),
    ]


def _capset(effective: tuple[int, ...], permitted: tuple[int, ...]) -> None:
    hdr, data = CapHdr(LINUX_CAPABILITY_VERSION_3, 0), (CapData * 2)()
    for cap in effective:
        data[cap // 32].effective |= 1 << (cap % 32)
    for cap in permitted:
        data[cap // 32].permitted |= 1 << (cap % 32)
    if _libc.capset(ctypes.byref(hdr), data):
        raise _err("capset")


def drop_bounding() -> None:
    for cap in range(64):
        if (
            _libc.prctl(PR_CAPBSET_DROP, cap, 0, 0, 0) != 0
            and ctypes.get_errno() != errno.EINVAL
        ):
            raise _err(f"PR_CAPBSET_DROP {cap}")


def drop_all_caps(bounding: bool = True) -> None:
    """Every capability set empty (the bounding set too, which needs CAP_SETPCAP: the sandwich keeps it until here)."""
    _libc.prctl(PR_CAP_AMBIENT, PR_CAP_AMBIENT_CLEAR_ALL, 0, 0, 0)
    if bounding:
        drop_bounding()
    _capset((), ())


def become(
    uid: int, gid: int, name: str, groups: bool | list[int], caps: tuple[int, ...] = ()
) -> None:
    """Root to the account. `groups`: its supplementary groups from the group database; otherwise none at all. `caps`: capabilities
    kept (effective and permitted, nothing inheritable or ambient) while the process works as the account (file access checks use
    the account's ids); everything else is cleared by the change of user id."""
    if isinstance(
        groups, list
    ):  # looked up before the namespace was joined: no NSS lookup runs inside an account's namespace
        os.setgroups(groups)
    elif groups:
        os.initgroups(name, gid)
    else:
        os.setgroups([])
    if caps:
        _libc.prctl(PR_SET_KEEPCAPS, 1, 0, 0, 0)
    os.setresgid(gid, gid, gid)
    os.setresuid(uid, uid, uid)
    if caps:
        _capset(caps, caps)
        _libc.prctl(PR_SET_KEEPCAPS, 0, 0, 0, 0)
    _libc.prctl(
        PR_SET_DUMPABLE, 0, 0, 0, 0
    )  # the account's other processes may not trace a process that still holds a capability
    if os.getresuid() != (uid, uid, uid) or os.getresgid() != (gid, gid, gid):
        raise Refused("the switch to the account did not hold")
    if not caps:
        try:
            os.setuid(0)
        except PermissionError:
            pass
        else:
            raise Refused("setuid(0) still works after the switch")


def cap_sets() -> dict[str, int]:
    out = {}
    with open("/proc/self/status") as f:
        for line in f:
            if line.startswith("Cap"):
                k, v = line.split(":")
                out[k] = int(v, 16)
    return out


# ---- the account's namespace ----------------------------------------------------------------------------------------------------


def account_dir(uid: int) -> str:
    return os.path.join(proto.RUN_DIR, str(uid))


def record_file(uid: int) -> str:
    return os.path.join(account_dir(uid), "record.json")


def make_account_dir(uid: int) -> str:
    os.makedirs(proto.RUN_DIR, mode=0o755, exist_ok=True)
    d = account_dir(uid)
    os.makedirs(d, mode=0o700, exist_ok=True)
    st = os.lstat(d)
    if (
        st.st_uid != 0
        or stat.S_IMODE(st.st_mode) != 0o700
        or not stat.S_ISDIR(st.st_mode)
    ):
        raise Refused(f"{d} is not root's private folder")
    return d


def start_time(pid: int) -> int | None:
    """Field 22 of /proc/PID/stat: with the pid it names one process for good (a pid is reused, this is not)."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            return int(f.read().rsplit(") ", 1)[1].split()[19])
    except (OSError, ValueError, IndexError):
        return None


def read_record(uid: int) -> dict[str, Any] | None:
    try:
        with open(record_file(uid)) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else None
    except (OSError, ValueError):
        return None


def holder_of(uid: int, rec: dict[str, Any] | None = None) -> int | None:
    """The pid of the process that keeps the account's namespace alive (an idle process that lives in it, root's with no capability,
    so the account cannot trace it), when it is that process still: same start time, root's, named as the service named it. (The kernel does not let a mount namespace file be
    bound from another namespace of a newer age, so a file cannot hold it; a process can.)"""
    rec = rec if rec is not None else read_record(uid)
    if rec is None:
        return None
    try:
        pid, start = int(rec["holder"]), int(rec["holder_start"])
        if start_time(pid) != start or os.stat(f"/proc/{pid}").st_uid != 0:
            return None
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            if not f.read().startswith(b"frostline-ns-holder\0"):
                return None
        return pid
    except (TypeError, KeyError, ValueError, OSError):
        return None


STANDIN_DIR = os.path.join(proto.RUN_DIR, "standin")


def parent_pid(pid: int) -> int | None:
    try:
        with open(f"/proc/{pid}/stat") as f:
            return int(f.read().rsplit(") ", 1)[1].split()[1])
    except (OSError, ValueError, IndexError):
        return None


def supervisor_file(uid: int, pid: int) -> str:
    return os.path.join(account_dir(uid), "supervisors", str(pid))


def supervisor_record(uid: int, pid: int) -> dict[str, Any] | None:
    """The record of `pid`, a supervisor this service started for the account (same start time): the one parent a tree's stand-in
    may have. {"start": N, "grant": [...]}, or None."""
    try:
        with open(supervisor_file(uid, pid)) as f:
            rec = json.loads(f.read())
    except (OSError, ValueError):
        return None
    if (
        type(rec) is not dict
        or type(rec.get("start")) is not int
        or rec["start"] != start_time(pid)
    ):
        return None
    return rec


def is_supervisor(uid: int, pid: int) -> bool:
    return supervisor_record(uid, pid) is not None


PROTECTED_PER_DEVICE = (
    ("protected", "time-pages"),
    ("protected", "device-identifiers", "devices"),
)
# A device tree's state folder (STATE_TARGET) shows only these, its supervisor's grant (launch.py: the device's own entries) and
# the core's mask: shared content every device reads the same way (frostline_nsguard.confine_state). An absent one stays absent.
SHARED_STATE = (
    ("dir", ("cache", "runtimes")),
    ("dir", ("derived",)),
    ("file", ("machine.json",)),
    ("dir", ("core",)),
    ("dir", ("flmsl",)),
    # whole, so renames and links between its caches stay on one mount; its per-run and per-device folders are covered, the
    # device's own entries bound into the covers from the grant
    ("dir", ("protected",)),
    ("cover", PROTECTED_PER_DEVICE[0]),
    ("cover", PROTECTED_PER_DEVICE[1]),
)
# never granted: the core's and the account's private folders (hidden from every tree)
UNGRANTED_STATE = frozenset(
    (
        "core-io",
        "view",
        "control-socket",
        "dispatch",
        "secrets",
        "appdata",
        "controller-runs",
        "control",
        "launch",
        "frostline-apps",
        "device-io",
        "protected",
        "frostline-agent",
        "arm-dnssd",
    )
)
# the runner's state folder's name on 4.38.39 and older (sha256 of it: the exported source does not spell it): a folder of that name
# that survived the update's move (install.sh MOVE_RUNNER_SH) holds run records and is never granted whole either
OLD_RUNNER_DIR_SHA256 = (
    "d7170e5cc7c10cbfe4727b3748abdb2a3ea3ddab25404720b0e3654872fb18c2"
)


def ungranted_state(name: str) -> bool:
    return (
        name in UNGRANTED_STATE
        or hashlib.sha256(name.encode()).hexdigest() == OLD_RUNNER_DIR_SHA256
    )


GRANT_MAX = 32
# never part of a grant at any depth: the core's private folders
NEVER_GRANTED = frozenset(("core-io", "view", "control-socket", "dispatch"))
DEVICE_FOLDER = re.compile(r"dn-[0-9a-f]{8}")


def grant_parts(path: object) -> tuple[str, ...]:
    parts = tuple(path.split("/")) if isinstance(path, str) else ()
    if not 0 < len(parts) <= 6 or any(
        not p or p in (".", "..") or "\0" in p or len(p) > 128 for p in parts
    ):
        raise Refused(f"bad grant path {path!r}")
    return parts


def parse_grant(raw: object) -> list[tuple]:
    """A supervise request's `grant` (JSON text: [{"kind": "dir"|"file", "path": "a/b"[, "from": "c/d"]} or {"kind": "link",
    "path": "a", "to": "c/d"}]): the device's own entries under the state, each a relative path of plain names, shown at `path`
    from `from` (the device's own folder) or as a link to the state's `to`. A container that holds other devices' entries is never
    granted whole from itself."""
    if raw is None:
        return []
    try:
        items = json.loads(raw) if isinstance(raw, str) else None
    except ValueError:
        items = None
    if not isinstance(items, list) or len(items) > GRANT_MAX:
        raise Refused(f"a grant is a list of at most {GRANT_MAX} entries")
    out: list[tuple] = []
    # the device's own folder: the one plain entry named dn-<8 hex>; whatever is shown from elsewhere comes from it alone
    own = [
        item.get("path")
        for item in items
        if isinstance(item, dict)
        and item.get("kind") == "dir"
        and "from" not in item
        and isinstance(item.get("path"), str)
        and DEVICE_FOLDER.fullmatch(item["path"])
    ]
    if len(own) > 1:
        raise Refused("a grant names one device folder")
    for item in items:
        if not isinstance(item, dict) or item.get("kind") not in (
            "dir",
            "file",
            "link",
        ):
            raise Refused(f"bad grant entry {item!r}")
        kind, parts = item["kind"], grant_parts(item.get("path"))
        # of device-io only a test call's staged folder (launch.py staged_call), shown as itself: device-io/<call>
        if any(
            grant_parts(item[key])[0] == "device-io"
            for key in ("path", "from", "to")
            if key in item
        ) and (kind != "dir" or len(parts) != 2 or "from" in item):
            raise Refused(f"bad grant entry {item!r}")
        for key in ("path", "from", "to"):
            if key in item and NEVER_GRANTED & set(grant_parts(item[key])):
                raise Refused(f"bad grant entry {item!r}")
        # the device's own build folder, shown at a fresh namespace name: the one entry that names another dn-*
        spare = (
            kind == "dir"
            and len(parts) == 1
            and bool(own)
            and item.get("from") == f"protected/views/.ns-{own[0][3:]}"
        )
        for key in ("path", "to"):
            first = grant_parts(item[key])[0] if key in item else ""
            if (
                DEVICE_FOLDER.fullmatch(first)
                and first != (own[0] if own else None)
                and not (key == "path" and spare)
            ):
                raise Refused(f"a grant names only the device's own folder: {item!r}")
        if kind == "link":
            out.append(
                (
                    kind,
                    parts,
                    STATE_TARGET + "/" + "/".join(grant_parts(item.get("to"))),
                )
            )
        elif "from" in item:
            source = grant_parts(item["from"])
            if not spare and (not own or source[0] != own[0]):
                raise Refused(
                    f"a grant shows only the device's own folder elsewhere: {item!r}"
                )
            out.append((kind, parts, source))
        elif len(parts) == 1 and ungranted_state(parts[0]):
            raise Refused(f"bad grant entry {item!r}")
        else:
            out.append((kind, parts))
    return out


def tree_state_entries(grant: list[tuple] | None) -> list[tuple]:
    """What a tree's state folder shows (frostline_nsguard.confine_state): the shared content (where present) and the grant (each
    required: a launch whose own entry is missing does not start)."""
    out: list[tuple] = [
        (kind, parts, False) if kind != "cover" else (kind, parts)
        for kind, parts in SHARED_STATE
    ]
    for kind, parts, *more in grant or ():
        out.append(
            (kind, parts, *more) if kind == "link" else (kind, parts, True, *more)
        )
    return out


def register_standin(uid: int, pid: int, start: int | None) -> str | None:
    """Say, where the account's core can read it, that `pid` is the stand-in of a process the service started (the client of a unit's
    `supervise`, `tree` or `enter`): it sits in the unit's cgroup and the host's mount namespace by construction, while the process it
    stands for is masked inside the account's namespace. The file holds the stand-in's start time, so a reused pid is not vouched for.
    -> the file, for the request that wrote it to take away; None when another request of the same process already vouches for it (a
    waiting `supervise` writes its place in line through an `enter` of its own): that one takes it away."""
    if start is None:
        return None
    try:
        # #2136: 0711, not 0755: the account's core reads its stand-ins by pid and never lists them; another account listed them
        folder = os.path.join(STANDIN_DIR, str(uid))
        os.makedirs(folder, mode=0o711, exist_ok=True)
        os.chmod(
            folder, 0o711
        )  # one made before (the folder outlives a restart of the service)
        path = os.path.join(folder, str(pid))
        with contextlib.suppress(FileNotFoundError), open(path) as f:
            if f.read() == f"{start}\n":
                return None
        with open(path, "w") as f:
            f.write(f"{start}\n")
        os.chmod(path, 0o644)
        return path
    except OSError:
        return None


def ns_alive(uid: int) -> bool:
    return holder_of(uid) is not None


def down_ns(uid: int) -> None:
    """Forget the account's namespace. Processes inside keep it until they exit."""
    pid = holder_of(uid)
    try:
        os.unlink(record_file(uid))
    except OSError:
        pass
    if pid is not None:
        end_holder(pid)


def end_holder(pid: int) -> None:
    try:
        os.kill(pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def pin_below(base: str, rel: str, want_dir: bool) -> int:
    """An O_PATH descriptor of base/rel, opened one component at a time without following a link (the account owns the folders
    below its state: a path string would be resolved again by the mount and could by then lead anywhere)."""
    fd = os.open(base, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        parts = rel.split("/")
        for i, part in enumerate(parts):
            if part in ("", ".", ".."):
                raise Refused(f"bad mount point {rel}")
            flags = (
                os.O_PATH
                | os.O_NOFOLLOW
                | os.O_CLOEXEC
                | (os.O_DIRECTORY if want_dir or i < len(parts) - 1 else 0)
            )
            nfd = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = nfd
        return fd
    except OSError as e:
        os.close(fd)
        raise Refused(
            f"mount point {os.path.join(base, rel)}: {e.strerror} (a link, or not what the service made)"
        ) from e


def attach_clone(src: str, tfd: int, beneath: bool = False) -> None:
    """The tree at src (every mount below it too), read-only, nosuid and nodev before it is attached, onto the directory or file pinned by tfd: open_tree
    makes a detached copy, mount_setattr sets the flags on it, move_mount puts it there. No path of the account's is resolved again."""
    tree = _libc.syscall(
        ctypes.c_long(SYS_OPEN_TREE),
        ctypes.c_int(AT_FDCWD),
        ctypes.c_char_p(src.encode()),
        ctypes.c_uint(OPEN_TREE_CLONE | AT_RECURSIVE | os.O_CLOEXEC),
    )
    if tree < 0:
        raise _err(f"open_tree {src}")
    try:
        attr = (ctypes.c_uint64 * 4)(
            MOUNT_ATTR_RDONLY
            | MOUNT_ATTR_NOSUID
            | MOUNT_ATTR_NODEV,  # never noexec: the runtimes, views and dyld caches are run from there
            0,
            0,
            0,
        )
        if (
            _libc.syscall(
                ctypes.c_long(SYS_MOUNT_SETATTR),
                ctypes.c_int(tree),
                ctypes.c_char_p(b""),
                ctypes.c_uint(AT_EMPTY_PATH | AT_RECURSIVE),
                ctypes.byref(attr),
                ctypes.c_size_t(32),
            )
            < 0
        ):
            raise _err(f"mount_setattr {src}")
        if (
            _libc.syscall(
                ctypes.c_long(SYS_MOVE_MOUNT),
                ctypes.c_int(tree),
                ctypes.c_char_p(b""),
                ctypes.c_int(tfd),
                ctypes.c_char_p(b""),
                ctypes.c_uint(
                    MOVE_F_EMPTY | MOVE_T_EMPTY | (MOVE_MOUNT_BENEATH if beneath else 0)
                ),
            )
            < 0
        ):
            raise _err(f"move_mount {src}")
    finally:
        os.close(tree)


def own_folders(state: str, rel: str) -> None:
    """STATE/REL and each folder on the way, made 0700 where missing. (os.makedirs gives its mode to the last one only: protected/views
    became 0755, which the launcher refuses, so no device of the account started.)"""
    at = state
    for part in rel.split("/"):
        at = os.path.join(at, part)
        try:
            os.mkdir(at, 0o700)
        except FileExistsError:
            if not os.path.isdir(at):
                raise


def prepare_as_account(
    uid: int, gid: int, name: str, state_arg: str, parts: list[tuple[str, str]]
) -> str:
    """The account's state folder and the mount points the store goes on, made by a child that has dropped to the account (no
    capability): every path is the account's own business. -> the state's real path."""
    views = state_views(uid, state_arg, [rel for rel, _ in parts])
    r, w = os.pipe()
    try:
        pid = walk_fork(uid)
    except BaseException:
        os.close(r)
        os.close(w)
        raise
    if pid == 0:
        status = 1
        try:
            os.close(r)
            drop_inherited(w)
            become(uid, gid, name, groups=True)
            state = account_state(state_arg, uid)
            for (
                rel,
                src,
            ) in parts:  # the mount points inside the account's own state: a folder, or an empty file for a file
                dst = os.path.join(state, rel)
                if os.path.realpath(dst) != dst:
                    raise Refused(f"{dst} is a link or has a link in its path")
                if os.path.isfile(src):
                    if os.path.lexists(dst) and not os.path.isfile(dst):
                        raise Refused(f"{dst} is in the way of the store file")
                    open(dst, "a").close()
                else:
                    own_folders(state, rel)
            os.write(w, b"R" + state.encode())
            status = 0
        except BaseException as e:  # noqa: BLE001
            os.write(w, b"E" + str(e).encode()[:500])
        finally:
            os._exit(status)
    try:  # its answer is a few hundred bytes, written whole before it ends: the pipe holds it until it is read
        with walk_parent(pid, uid, views):
            os.close(w)
            wait_bounded(
                pid, ACCOUNT_FS_S, "preparing the account's state folder", uid, views
            )
        data = b""
        while chunk := os.read(r, 65536):
            data += chunk
    finally:
        os.close(r)
    if data[:1] != b"R":
        raise Refused(
            data[1:].decode(errors="replace")
            or "the state folder could not be prepared"
        )
    return data[1:].decode()


def build_namespace(
    uid: int,
    gid: int,
    name: str,
    state_arg: str,
    wrapper: str,
    ready: Callable[[dict[str, Any]], None],
    told: Callable[[str], None] | None = None,
) -> None:
    """Run in the builder (a child of the worker, root): everything the namespace holds. `ready(record)` is called when it is
    complete; the builder then becomes the namespace's holder (an idle process that lives in it) and does not return."""
    kit = check_root_path(KIT)
    root = store_root()
    parts = []
    if root:
        rows = mountinfo_rows()
        parts = store_parts(
            store_view(root, uid, rows), store_view(root, uid, rows, own=True)
        )
    admin = admin_files()
    if not os.path.isdir(STATE_TARGET) or not os.path.isdir(ETC):
        raise Refused(
            f"{STATE_TARGET} and {ETC} must exist: the installer makes them (only mount points)",
            "install",
        )
    state = prepare_as_account(uid, gid, name, state_arg, parts)
    if told is not None:
        told(state)  # the real state folder, where the walks below go
    os.unshare(CLONE_NEWNS)
    mount(
        "none", "/", None, MS_REC | MS_SLAVE
    )  # host mounts come in, nothing made here goes out
    mount(
        "none", "/", None, MS_REC | MS_SHARED
    )  # a peer group of its own: the mounts of a launch reach the trees made from this
    trusted = sorted(
        [os.path.join(STATE_TARGET, rel) for rel, _ in parts]
        + [
            os.path.join(STATE_TARGET, rel) for rel in STORE_KEYED
        ]  # keys published later are mounted below these
        + [kit, ETC]
    )
    record = ns_record(
        uid, gid, state, kit, trusted, [rel for rel, _ in parts], root, admin
    )
    files = {
        "state": STATE_TARGET + "\n",
        "home": kit + "\n",
        "user": name + "\n",
        "wrapper": wrapper + "\n",
    }
    files.update(admin)
    files["userns.json"] = json.dumps(record, sort_keys=True) + "\n"
    make_etc(files)
    # the binds, with the account's own file rights (a path it cannot reach is not mounted for it) and the one capability they need
    become(uid, gid, name, groups=True, caps=(CAP_SYS_ADMIN, CAP_SETPCAP))
    sfd = os.open(state, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    sst = os.fstat(sfd)
    if (
        sst.st_uid != uid or stat.S_IMODE(sst.st_mode) & 0o077
    ):  # the folder the descriptor holds, not the name it was found by
        raise Refused(
            f"state folder {state} must be a directory of yours with mode 700"
        )
    mount(f"/proc/self/fd/{sfd}", STATE_TARGET, None, MS_BIND | MS_REC)
    os.close(sfd)
    for rel, src in parts:
        tfd = pin_below(STATE_TARGET, rel, want_dir=not os.path.isfile(src))
        try:
            attach_clone(src, tfd)
        finally:
            os.close(tfd)
    mount(kit, kit, None, MS_BIND | MS_REC)
    set_ro_recursive(kit)
    ready(record)


def refresh_ns(uid: int, gid: int, name: str) -> int:
    """Mount into the account's live namespace what was published into its store folder since it was built (a view, a dyld cache), and
    a store file the store replaced since (machine.json), in place of the old one. The core and every later launch see them at once (the
    namespace is a shared peer group); a running device keeps the copy its tree bound. -> how many."""
    rec = read_record(uid)
    root = store_root()
    holder = holder_of(uid, rec)
    if rec is None or holder is None or not root or rec.get("kit") != KIT:
        return 0
    rows = mountinfo_rows()
    parts = store_parts(
        store_view(root, uid, rows), store_view(root, uid, rows, own=True)
    )
    had = set(rec.get("parts") or [])
    present = {rel for rel, _ in parts}
    # a published key that was pruned is gone with its mount: the same key published again is mounted again
    known = {rel for rel in had if rel in present or not rel.startswith(STORE_KEYED)}
    new = [(rel, src) for rel, src in parts if rel not in known]
    # a store file replaced since the build (the installer's derive writes a new machine.json): the namespace's bind still holds the
    # old, unlinked file, and no device tree can bind that (ENOENT), so every launch was refused. That bind goes, and the new file takes its place.
    replaced = [
        (rel, src)
        for rel, src in parts
        if rel in STORE_FILES
        and rel in known
        and not same_file_bounded(
            src,
            f"/proc/{holder}/root{STATE_TARGET}/{rel}",
            uid,
            ns_views(uid, holder, str(rec["real_state"]), [rel]),
        )
    ]
    if not new and not replaced:
        if known != had:
            write_record(uid, dict(rec, parts=sorted(known)))
        return 0
    if new:
        prepare_as_account(
            uid, gid, name, str(rec["real_state"]), new
        )  # the mount points, in the account's own state folder
    views = ns_views(
        uid, holder, str(rec["real_state"]), [rel for rel, _ in new + replaced]
    )
    pid = walk_fork(uid)
    if pid == 0:
        status = 1
        try:
            drop_inherited()
            join_ns(uid)
            become(uid, gid, name, groups=True, caps=(CAP_SYS_ADMIN, CAP_SETPCAP))
            for rel, src in new:
                tfd = pin_below(STATE_TARGET, rel, want_dir=not os.path.isfile(src))
                try:
                    attach_clone(src, tfd)
                finally:
                    os.close(tfd)
            # no mount goes on an unlinked file (move_mount: ENOENT, lab 5 12-15): the new file goes beneath the stale bind, then
            # exactly that bind is detached. An attach that fails leaves the stale bind, which refuses launches as before. With
            # nothing mounted there (the account's bare mount point) it is a plain attach.
            for rel, src in replaced:
                tfd = pin_below(STATE_TARGET, rel, want_dir=False)
                try:
                    stacked = mount_root(
                        tfd, os.path.join(STATE_TARGET, os.path.dirname(rel))
                    )
                    attach_clone(src, tfd, beneath=stacked)
                except BaseException:
                    os.close(tfd)
                    raise
                if stacked:
                    detach_pinned(tfd)
                else:
                    os.close(tfd)
            status = 0
        except BaseException as e:  # noqa: BLE001
            print(
                f"frostline-nsd: refresh of uid {uid}: {e}", file=sys.stderr, flush=True
            )
        finally:
            os._exit(status)
    st = wait_bounded(pid, ACCOUNT_FS_S, "mounting the account's new views", uid, views)
    if st != 0:
        raise Refused(
            "the service could not mount the account's new views (journalctl -u frostline-nsd)",
            "build",
        )
    write_record(uid, dict(rec, parts=sorted(known | {rel for rel, _ in new})))
    return len(new) + len(replaced)


def mount_root(fd: int, parent: str) -> bool:
    """True when what is open on fd is the root of a mount of its own (its mount is not its folder's; parent is root's path)."""

    def mnt(f: int) -> int | None:
        with open(f"/proc/self/fdinfo/{f}") as info:
            return next(
                (int(line.split()[1]) for line in info if line.startswith("mnt_id:")),
                None,
            )

    pfd = os.open(parent, os.O_PATH | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        return mnt(fd) != mnt(pfd)
    finally:
        os.close(pfd)


def detach_pinned(fd: int) -> None:
    """Lazily unmount exactly the mount whose root is open on fd (through /proc/self/fd, no path of the account's resolved again);
    a device tree that bound it keeps its own copy. Closes fd."""
    try:
        if _libc.umount2(f"/proc/self/fd/{fd}".encode(), MNT_DETACH) != 0:
            raise _err("umount the replaced store file")
    finally:
        os.close(fd)


def same_file(a: str, b: str) -> bool:
    """A and B are one file (device and inode); False when either cannot be read. B is in a folder its account writes: a link
    planted there is read as the link, never followed."""
    try:
        sa, sb = os.stat(a), os.stat(b, follow_symlinks=False)
    except OSError:
        return False
    return (sa.st_dev, sa.st_ino) == (sb.st_dev, sb.st_ino)


ACCOUNT_FS_S = 10.0  # the longest the service waits on a walk into an account's folders: a member's FUSE file system there answers the
# account's own lookups (and root's, with user_allow_other) when its daemon likes, so past this the walk is killed and the request refused
BUILD_S = 30.0  # the longest a first build may take: its walks (bounded each) and the mounts after them
LOCK_WAIT_S = 60.0  # the longest a request waits for the account's lock: every holder's walks are bounded, so this is never reached in use
WALK_WAIT_S = (
    BUILD_S + ACCOUNT_FS_S + 5
)  # the longest one walk may hold the account's walk lock while a request waits for it: every walk ends within its own bound (a first
# build's is the longest, then the wait for its end), so a walk past this is stuck (a FUSE request its kill does not end is refused at
# once, held_walk). A request whose asker waits for its answer waits for each walk ahead in turn, WALK_WAIT_S each, for as long as the
# asker waits: the asker's own timeout bounds the queue, and the wait ends ("gone") when it hangs up. A request with no asker waits
# WALK_WAIT_S in all. An asker's timeout is more than WALK_WAIT_S + ACCOUNT_FS_S, so one stuck walk ahead is answered "busy" before
# the asker gives up (test_nsd_mount_flags_and_waits pins it)
ROOT_WAITERS = 4  # root's requests (refresh, down) one account may have waiting on its lock: one account never makes root's socket busy
FUSECTL = "/sys/fs/fuse/connections"
_IN_WALK = False  # True in a walk's child: walks it forks are counted with it (they are in its process group)
_WALK_FD = -1  # in a walk's child: the account's walk lock, which it and everything it forks keep until they end. A walk never
# execs: the lock's descriptor is close-on-exec, so an exec would free the account's walks while the walk still runs


def walk_file(uid: int) -> str:
    return os.path.join(account_dir(uid), "walk")


def walking_file(uid: int) -> str:
    """the walk that holds the account's walk lock, as the service recorded it at its fork: "PID START" (root's private folder; a
    walk, which drops to the account, cannot write it). A waiter's wait for the walk ahead starts again when it names another walk"""
    return os.path.join(account_dir(uid), "walk.now")


ASKER: "tuple[Peer, socket.socket] | None" = None  # in a worker: the asker of the request it serves (handle), whose hang-up ends a
# walk's wait for the account's walk lock and keeps a walk from starting


def asker_gone(seconds: float = 0) -> bool:
    """the asker of this worker's request has gone (ARB.gone: its process ended or it closed the connection), waiting at most
    seconds for that; False with no asker"""
    return ASKER is not None and ARB.gone(ASKER[0], ASKER[1], seconds)


def held_file(uid: int) -> str:
    return os.path.join(account_dir(uid), "walk.held")


def account_files(uid: int) -> list[str]:
    """every plain file the service keeps in the account's folder, but for its namespace's record (a stop of the namespace deletes
    that one): what a removed member no longer needs. A new file in that folder gets its name here, or `team remove` leaves it"""
    d = account_dir(uid)
    return [
        os.path.join(d, "lock"),
        core_file(uid),
        walk_file(uid),
        walking_file(uid),
        walking_file(uid) + ".new",
        held_file(uid),
        *(os.path.join(d, f"root-wait.{i}") for i in range(ROOT_WAITERS)),
    ]


def _stat_state(pid: int) -> tuple[str, int] | None:
    """(state letter, start time) of /proc/PID/stat, or None when no such process."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            fields = f.read().rsplit(") ", 1)[1].split()
        return fields[0], int(fields[19])
    except (OSError, ValueError, IndexError):
        return None


def note_held(pid: int, uid: int) -> None:
    """end_walk could not end walk pid (a FUSE request its kill cannot end): later walks into the account's folders are refused at once
    while it lives (held_walk), not after WALK_WAIT_S each."""
    got = _stat_state(pid)
    if got is None:
        return
    with contextlib.suppress(OSError), open(held_file(uid), "w") as f:
        f.write(f"{pid} {got[1]}\n")


def held_walk(uid: int) -> int | None:
    """The walk end_walk could not end (note_held), while it still lives: -> its pid. A walk that ended since, or a pid reused since
    (another start time), is not held."""
    try:
        with open(held_file(uid)) as f:
            pid, start = (int(word) for word in f.read().split())
    except (OSError, ValueError):
        return None
    got = _stat_state(pid)
    return (
        pid
        if got is not None and got[0] not in ("Z", "X") and got[1] == start
        else None
    )


def walking(uid: int) -> str:
    """what walking_file names now ("" when it cannot be read)"""
    try:
        with open(walking_file(uid)) as f:
            return f.read(64)
    except OSError:
        return ""


def note_walking(pid: int, uid: int) -> None:
    """record walk pid as the walk that holds the account's walk lock (written whole: a waiter reads the old record or the new)"""
    got = _stat_state(pid)
    tmp = walking_file(uid) + ".new"
    with contextlib.suppress(OSError):
        with open(tmp, "w") as f:
            f.write(f"{pid} {got[1] if got else 0}\n")
        os.replace(tmp, walking_file(uid))


def walk_fork(
    uid: int,
    for_asker: bool = True,
    keep: list[int] | None = None,
    held: int | None = None,
) -> int:
    """os.fork() for a walk into the account's folders. The walk takes the account's walk lock (flock) before the fork and keeps it,
    with everything it forks, until all of them end: the account holds at most one process of the service's that a FUSE file system
    could keep past every kill, however many requests arrive at once. A walk asked for while another runs waits for it (every walk
    ends within its bound: a launch's mount request and a spawn's refresh walk at the same moment, lab 2 and lab 3 12-15); it is
    refused at once while a walk its kill could not end holds the lock (held_walk), when one walk has held it WALK_WAIT_S (with no
    asker: after WALK_WAIT_S in all), and ("gone") when the request's asker hangs up: a walk never starts for an asker that left.
    for_asker=False: a walk the service owes whatever the asker does (undoing what a gone asker's walk did). keep: the lock stays
    held here after the walk ends too, its descriptor appended to keep for the caller to close; held: that descriptor, the lock
    already taken, for the next walk of the same request (op_mount: no other walk runs between a mount and its undo)."""
    global _IN_WALK, _WALK_FD
    if _IN_WALK:
        return os.fork()
    fd = (
        held
        if held is not None
        else os.open(walk_file(uid), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    )
    asked = for_asker and ASKER is not None
    deadline, ahead = time.monotonic() + WALK_WAIT_S, walking(uid)
    pause = 0.01  # doubled to 0.25 s: a wait for a live walk is short, and many waiters cost little
    try:
        while held is None:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if (stuck := held_walk(uid)) is not None:
                    raise Refused(
                        f"an earlier walk into the account's folders (pid {stuck}) is still held past its kill: a FUSE file system "
                        "there does not answer; its walks go on once that file system answers or is unmounted",
                        "busy",
                    ) from None
                if (
                    asked and (now := walking(uid)) != ahead
                ):  # the walk ahead ended and another took the lock: wait for that one
                    deadline, ahead = time.monotonic() + WALK_WAIT_S, now
                if time.monotonic() >= deadline:
                    raise Refused(
                        f"another walk into the account's folders did not end in {WALK_WAIT_S:g} s (a FUSE file system there "
                        "does not answer?)",
                        "busy",
                    ) from None
                start = time.monotonic()
                if asked and asker_gone(pause):
                    raise Refused(
                        "the asker hung up while it waited for the account's walk",
                        "gone",
                    ) from None
                time.sleep(max(0.0, pause - (time.monotonic() - start)))
                pause = min(pause * 2, 0.25)
        if asked and asker_gone():
            raise Refused("the asker hung up before its walk started", "gone")
        if held is None:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(
                    held_file(uid)
                )  # whatever it named has ended: the lock is free
        pid = os.fork()
    except BaseException:
        if held is None:
            os.close(fd)
        raise
    if pid == 0:
        _IN_WALK, _WALK_FD = True, fd
        os.setpgid(0, 0)
        return 0
    note_walking(
        pid, uid
    )  # before the lock's copy here goes: a waiter that gets in next sees a new walk
    if keep is not None:
        keep.append(fd)  # held here past the walk: the caller closes it
    elif held is None:
        os.close(fd)  # the walk's copy holds the lock
    with contextlib.suppress(OSError):
        os.setpgid(pid, pid)  # either side may run first
    return pid


def drop_inherited(*keep: int) -> None:
    """In a fresh child: close every descriptor it inherited but stdio, `keep` and the walk lock, so a child held in an account's file
    system holds nothing of its parent's (the account's lock, the caller's connection) while it waits."""
    low = 3
    for fd in sorted({k for k in (*keep, _WALK_FD) if k >= 3}):
        os.closerange(low, fd)
        low = fd + 1
    os.closerange(low, 2**31 - 1)


Views = list[
    tuple[str, str, list[str]]
]  # (mountinfo file, the account's folder as it shows there, the paths the walk took there)


def fuse_mounts(text: str) -> list[tuple[str, int]]:
    """[(mount point, its connection's number in FUSECTL)] of the FUSE mounts in a mountinfo (the number is the mount's st_dev)."""
    out = []
    for line in text.splitlines():
        fields = line.split()
        try:
            dash = fields.index("-")
            major, minor = (int(x) for x in fields[2].split(":"))
        except ValueError:
            continue
        kind = fields[dash + 1] if dash + 1 < len(fields) else ""
        if kind == "fuse" or kind.startswith("fuse."):
            out.append((unescape(fields[4]), (major << 20) | minor))
    return out


def abort_account_fuse(uid: int, views: Views) -> int:
    """Abort the FUSE connections that hold a walk: only a mount inside the account's own folder that covers a path the walk took, whose
    connection the account owns. Every request on it fails and its waiters end (a member's own file system, over the service's state
    folder). Any other: left alone, the walk is only refused. -> how many."""
    done = 0
    for info, folder, paths in views:
        try:
            with open(info) as f:
                mounts = fuse_mounts(f.read())
        except OSError:
            continue
        inside = folder.rstrip("/") + "/"
        for point, dev in mounts:
            if not (point == folder or point.startswith(inside)):
                continue
            if not any(
                p == point or p.startswith(point.rstrip("/") + "/") for p in paths
            ):
                continue
            try:
                ctl = os.open(
                    os.path.join(FUSECTL, str(dev)),
                    os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                )
            except OSError:
                continue
            try:  # the folder that was checked is the one written through
                if os.fstat(ctl).st_uid != uid:
                    continue
                fd = os.open(
                    "abort", os.O_WRONLY | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=ctl
                )
                try:
                    os.write(fd, b"1")
                finally:
                    os.close(fd)
                done += 1
            except OSError:
                continue
            finally:
                os.close(ctl)
    return done


def end_walk(pid: int, uid: int, views: Views | None = None) -> None:
    """Kill a walk (its process group with it, for an outer walk) and reap it if it ends. A walk in a FUSE request its daemon has read
    cannot die until the reply comes or the connection ends: the account's own connection that holds it is aborted (abort_account_fuse),
    else it is left to end at that reply (its kill ends it then, before any later step) and keeps the account's walk lock till then."""
    with contextlib.suppress(ProcessLookupError):
        os.kill(
            pid, signal.SIGKILL
        )  # the service's own child, not yet reaped: its pid names nothing else
    if not _IN_WALK:
        with contextlib.suppress(OSError):
            os.killpg(pid, signal.SIGKILL)
    try:
        watch = os.pidfd_open(pid)
    except OSError:
        return
    try:
        if not select.select([watch], [], [], 1)[0] and abort_account_fuse(
            uid, views or []
        ):
            select.select([watch], [], [], 1)
        if select.select([watch], [], [], 0)[0]:
            os.waitpid(pid, 0)
        elif not _IN_WALK:
            note_held(pid, uid)
    finally:
        os.close(watch)


class Held(Refused):
    """A walk that did not finish in time, already ended (end_walk)."""

    def __init__(self, what: str, seconds: float) -> None:
        super().__init__(
            f"{what} did not finish in {seconds:g} s: something in the account's folders does not answer (a FUSE file system there?)",
            "busy",
        )


@contextlib.contextmanager
def walk_parent(pid: int, uid: int, views: Views) -> Generator[None]:
    """The service's side of a walk, from its fork to its end: anything that fails here ends the walk first, so no walk goes on after
    its request has failed."""
    try:
        yield
    except Held:
        raise
    except BaseException:
        end_walk(pid, uid, views)
        raise


def wait_bounded(
    pid: int, seconds: float, what: str, uid: int, views: Views | None = None
) -> int:
    """The exit status of child pid, waited for at most `seconds`; past that it is ended (end_walk) and the request Refused (Held)."""
    with walk_parent(pid, uid, views or []):
        watch = os.pidfd_open(pid)
        try:
            if select.select([watch], [], [], seconds)[0]:
                return os.waitpid(pid, 0)[1]
        finally:
            os.close(watch)
        end_walk(pid, uid, views)
        raise Held(what, seconds)


def lock_within(lock: IO[str], seconds: float) -> None:
    """flock LOCK_EX on lock, waited for at most `seconds` (a worker is one thread: the alarm is its own)."""

    def late(*_signal_args: object) -> NoReturn:
        raise TimeoutError

    old = signal.signal(signal.SIGALRM, late)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
    except TimeoutError:
        raise Refused(
            f"the account's lock was not free in {seconds:g} s", "busy"
        ) from None
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, old)


@contextlib.contextmanager
def account_lock(uid: int, for_root: bool = False) -> Generator[None]:
    """The account's lock, waited for at most LOCK_WAIT_S. A request of root's for the account also takes one of ROOT_WAITERS places of
    the account's: with none free it is refused at once (busy), so one account's requests never fill root's workers."""
    make_account_dir(uid)
    place = None
    if for_root:
        for i in range(ROOT_WAITERS):
            f = open(os.path.join(account_dir(uid), f"root-wait.{i}"), "a")  # noqa: SIM115  (held past this loop)
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                f.close()
                continue
            place = f
            break
        if place is None:
            raise Refused(
                f"root has {ROOT_WAITERS} requests for this account already", "busy"
            )
    try:
        with open(os.path.join(account_dir(uid), "lock"), "a") as lock:
            lock_within(lock, LOCK_WAIT_S)
            yield
    finally:
        if place is not None:
            place.close()


def ns_views(uid: int, holder: int | None, real_state: str, rels: list[str]) -> Views:
    """Where a walk into the account's state goes: its real folder as the service sees it, and the namespace's state target."""
    views: Views = [
        (
            "/proc/self/mountinfo",
            os.path.normpath(real_state),
            [os.path.normpath(real_state)]
            + [os.path.join(os.path.normpath(real_state), r) for r in rels],
        )
    ]
    if holder is not None:
        views.append(
            (
                f"/proc/{holder}/mountinfo",
                STATE_TARGET,
                [STATE_TARGET] + [os.path.join(STATE_TARGET, r) for r in rels],
            )
        )
    return views


def state_views(uid: int, state_arg: str, rels: list[str]) -> Views:
    """Where a walk into the account's state goes before its real path is known: the folder as asked, and the real one its namespace
    record has (the account's home may be a link)."""
    views = ns_views(uid, None, state_arg, rels)
    rec = read_record(uid)
    real = rec.get("real_state") if rec else None
    if isinstance(real, str) and os.path.normpath(real) != os.path.normpath(state_arg):
        views += ns_views(uid, None, real, rels)
    return views


def same_file_bounded(a: str, b: str, uid: int, views: Views | None = None) -> bool:
    """same_file, read by a walk that is waited for at most ACCOUNT_FS_S: B is in the account's folders (see wait_bounded)."""
    pid = walk_fork(uid)
    if pid == 0:
        status = 2
        try:
            drop_inherited()
            status = 0 if same_file(a, b) else 1
        finally:
            os._exit(status)
    return wait_bounded(pid, ACCOUNT_FS_S, f"reading {b}", uid, views) == 0


def write_record(uid: int, rec: dict[str, Any]) -> None:
    tmp = record_file(uid) + ".new"
    with open(tmp, "w") as f:
        json.dump(rec, f)
    os.replace(tmp, record_file(uid))


def core_file(uid: int) -> str:
    return os.path.join(account_dir(uid), "core")


def core_runs(uid: int) -> bool:
    """The core this service last started for the account still runs (same pid, same start time)."""
    try:
        with open(core_file(uid)) as f:
            pid, start = (int(word) for word in f.read().split())
    except (OSError, ValueError):
        return False
    return start_time(pid) == start


def state_is_gone(holder: int) -> bool:
    """The state folder that the holder's namespace shows was deleted: its account went without an uninstall, and an account made since may have
    its number, its name and its path. Read from the kernel's own table: nothing of the account's file system is asked."""
    try:
        with open(f"/proc/{holder}/mountinfo") as f:
            rows = mountinfo_rows(f.read())
    except OSError:  # the holder ended
        return False
    return any(
        point == STATE_TARGET and root.endswith("//deleted")
        for point, root, _, _ in rows
    )


def ensure_ns(
    uid: int,
    gid: int,
    name: str,
    state_arg: str,
    wrapper: str = WRAPPER,
    for_core: bool = False,
) -> dict[str, Any]:
    """The account's namespace: the one that exists for this kit and state, else a new one. -> the record. The one it replaces (another
    kit, a changed team) ends only after the new one stands: a build that fails leaves the account what it had. While the account's core
    runs, only a start of the core replaces a live one: a core stays in the namespace it started in, and every launch after a build under
    it waits for a first frame that never comes (REVIEW-2112 1: a plain `up` after a team or account change)."""
    require_forward_guard()
    with account_lock(uid):  # two callers must not both build one
        rec = read_record(uid)
        want = os.path.normpath(state_arg)
        same_state = rec is not None and (
            rec.get("state_arg") == want
            or rec.get("real_state") == os.path.realpath(want)
        )
        holder = holder_of(uid, rec)
        live = rec is not None and holder is not None and not state_is_gone(holder)
        current = (
            live
            and rec.get("kit") == KIT
            and rec.get("pool") == pool_id()
            and rec.get("name") == name
            and same_state
            and (
                (
                    rec.get("net") == ARB.net_of(uid)
                    and rec.get("team") == ARB.is_team_box()
                    and rec.get("settings") == settings_digest(admin_files())
                )
                or ARB.holds_any(uid)
            )  # a range or a team changed by `team`, or root's settings, are taken at the next build: not under devices that run
        )
        if live and (current or not for_core and core_runs(uid)):
            if not current:
                print(
                    f"frostline-nsd: uid {uid}: its namespace is out of date and its core runs in it; "
                    "the next start of the core builds a new one",
                    file=sys.stderr,
                    flush=True,
                )
            if rec.get("kit") == KIT:
                refresh_ns(uid, gid, name)  # views published since it was built
            return read_record(uid) or rec
        old = holder_of(uid, rec)
        new = _build_and_bind(uid, gid, name, want, wrapper)
        if old is not None:
            end_holder(old)
        return new


def read_by(fd: int, deadline: float) -> bytes | None:
    """os.read of what fd has, waited for until `deadline` (time.monotonic): None past it."""
    left = deadline - time.monotonic()
    if left <= 0 or not select.select([fd], [], [], left)[0]:
        return None
    return os.read(fd, 65536)


def _build_and_bind(
    uid: int, gid: int, name: str, state_arg: str, wrapper: str
) -> dict[str, Any]:
    views = state_views(uid, state_arg, [])
    # builder -> worker: "S", its real state folder and a NUL; then "R" and the record, or "E" and the reason
    ready_r, ready_w = os.pipe()
    ack_r, ack_w = (
        os.pipe()
    )  # worker -> builder: the namespace has its holder; the builder ends
    try:
        pid = walk_fork(uid)
    except BaseException:
        for fd in (ready_r, ready_w, ack_r, ack_w):
            os.close(fd)
        raise
    if pid == 0:
        status = 1
        try:
            os.close(ready_r)
            os.close(ack_w)
            drop_inherited(ready_w, ack_r)

            def told(real: str) -> None:
                os.write(ready_w, b"S" + real.encode() + b"\0")

            def ready(record: dict[str, Any]) -> None:
                os.write(ready_w, b"R" + json.dumps(record).encode())
                os.read(ack_r, 1)

            build_namespace(uid, gid, name, state_arg, wrapper, ready, told)
            status = 0
        except BaseException as e:  # noqa: BLE001  (a builder reports everything)
            try:
                os.write(ready_w, b"E" + str(e).encode()[:500])
            except OSError:
                pass
        finally:
            os._exit(status)
    deadline = time.monotonic() + BUILD_S
    try:
        with walk_parent(pid, uid, views):
            os.close(ready_w)
            os.close(ack_r)
            data = b""
            while chunk := read_by(ready_r, deadline):
                data += chunk
                if data[:1] == b"S" and b"\0" in data:  # where its walks go from here
                    real, data = data.split(b"\0", 1)
                    views += ns_views(uid, None, real[1:].decode(errors="replace"), [])
                if data[:1] == b"R" and data.endswith(b"}"):
                    break
            if (
                chunk is None
            ):  # held: ended and refused; the account's lock is the worker's to free (the builder dropped its copy)
                end_walk(pid, uid, views)
                raise Held("the account's first build", BUILD_S)
            if data[:1] != b"R":
                raise Refused(
                    (data[1:].decode(errors="replace") or "the namespace builder died"),
                    "build",
                )
            record = json.loads(data[1:].decode())
            holder = start_holder(pid)
            record.update(
                name=name,
                state_arg=state_arg,
                created=int(time.time()),
                holder=holder,
                holder_start=start_time(holder),
            )
            write_record(uid, record)
            os.write(ack_w, b"K")
    finally:
        os.close(ready_r)
        os.close(ack_w)
    with contextlib.suppress(Refused):  # it ends at the "K"
        wait_bounded(pid, ACCOUNT_FS_S, "the account's first build", uid, views)
    return record


# The kit's static Go worker, in its ns-hold personality (resident-worker/nshold.go). Not coreutils sleep: Ubuntu 26.04's multicall
# coreutils refuses to run from a descriptor ("Requested utility `3` does not match executable name"), so no namespace started there.
HOLDER_BIN = os.path.join(KIT, "stack", "tools", "frostline-resident")


def open_holder() -> int:
    """An O_CLOEXEC descriptor of HOLDER_BIN that root may exec: every folder from / to it and the file itself root's and
    closed to group/other writes with no link (check_root_path), then the file opened O_NOFOLLOW, checked again on the descriptor and its
    bytes matched to the kit's pin (frostline_resident.verified_fd). A failed check refuses: there is no other holder to fall back to."""
    try:
        check_root_path(HOLDER_BIN)
        return RES.verified_fd(HOLDER_BIN, root_owned=True)
    except (OSError, Refused) as e:
        raise Refused(
            f"the namespace holder {HOLDER_BIN} failed its check: {e}", "build"
        ) from None


def start_holder(builder: int) -> int:
    """A process of root's, in the builder's mount namespace, with no capability, that does nothing: the namespace lives as long as it
    does. Root's, so no account can trace it or change what it has mounted (a holder that was the account's own could be made to unshare
    into a namespace of the account's making, which root would then join). -> its pid."""
    sleeper = open_holder()  # opened here, executed there: the path is not looked up in the namespace, and the binary is static
    pid = os.fork()
    if pid == 0:
        try:
            ns = os.open(f"/proc/{builder}/ns/mnt", os.O_RDONLY | os.O_CLOEXEC)
            os.setns(ns, CLONE_NEWNS)
            os.chdir("/")
            null = os.open("/dev/null", os.O_RDWR)
            for fd in (0, 1, 2):
                os.dup2(null, fd)
            drop_all_caps()
            _libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0)
            close_other_fds({0, 1, 2, sleeper})
            os.execve(sleeper, ["frostline-ns-holder", "ns-hold"], {})
        except BaseException as e:  # noqa: BLE001
            print(
                f"frostline-nsd: the namespace holder did not start: {e}",
                file=sys.stderr,
                flush=True,
            )
        finally:
            os._exit(1)
    os.close(sleeper)
    for _ in range(300):
        if holder_name(pid) == "frostline-ns-holder":
            return pid
        time.sleep(0.01)
    os.kill(pid, signal.SIGKILL)
    raise Refused("the namespace holder did not start", "build")


def holder_name(pid: int) -> str:
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return f.read().split(b"\0")[0].decode(errors="replace")
    except OSError:
        return ""


def check_kit_mounts() -> None:
    """After a join, before anything of the kit is read as root: the kit is exactly the one read-only bind the service made, with no
    mount under it (a path an account could steer a mount onto would put its own files where root reads the kit's code)."""
    rows = [
        r
        for r in mountinfo_rows()
        if r[0] == KIT or r[0].startswith(KIT.rstrip("/") + "/")
    ]
    if len(rows) != 1 or rows[0][0] != KIT or "ro" not in rows[0][2]:
        raise Refused(
            "the kit is not the one read-only mount the service made in this namespace",
            "namespace",
        )


def join_ns(uid: int) -> None:
    """setns into the account's mount namespace (root, before it becomes the account)."""
    pid = holder_of(uid)
    if pid is None:
        raise Refused(
            "the account's namespace is not up (frostline_launch.py up)",
            "no-namespace",
        )
    start = start_time(pid)
    try:
        fd = os.open(f"/proc/{pid}/ns/mnt", os.O_RDONLY | os.O_CLOEXEC)
    except OSError as e:
        raise Refused(
            "the account's namespace is not up (frostline_launch.py up)",
            "no-namespace",
        ) from e
    try:
        if (
            start_time(pid) != start
        ):  # the holder ended while the file was opened: not its namespace
            raise Refused("the account's namespace went away", "no-namespace")
        os.setns(fd, CLONE_NEWNS)
    finally:
        os.close(fd)
    os.chdir("/")
    check_kit_mounts()


# ---- the callers --------------------------------------------------------------------------------------------------------------


CORE_UNIT = "frostline-core.service"  # the account's core: no device tree is started from its cgroup (op_spawn)


class Peer:
    """Who is on the other end of a connection, as the kernel says."""

    def __init__(self, pid: int, uid: int, gid: int, pidfd: int) -> None:
        self.pid, self.uid, self.gid, self.pidfd = pid, uid, gid, pidfd
        self.cgroup = ""
        self.start: int | None = None
        self.nnp = False
        self.device = False
        self.alone = False
        self.others: list[
            str
        ] = []  # the other live processes of its unit, when not alone

    @property
    def klass(self) -> str:
        return "root" if self.uid == 0 else "device" if self.device else "account"

    def alive(self) -> bool:
        return not select.select([self.pidfd], [], [], 0)[
            0
        ]  # a pidfd becomes readable when its process has exited

    def describe(self) -> str:
        return f"{self.klass} uid {self.uid} pid {self.pid}"


def peer_of(conn: socket.socket) -> Peer:
    pid, uid, gid = struct.unpack(
        "3i", conn.getsockopt(socket.SOL_SOCKET, SO_PEERCRED, struct.calcsize("3i"))
    )
    try:
        pidfd = struct.unpack("i", conn.getsockopt(socket.SOL_SOCKET, SO_PEERPIDFD, 4))[
            0
        ]
    except OSError as e:
        raise Refused(
            f"the kernel gives no pidfd for the peer ({e.strerror}); Linux 6.5 or newer is needed",
            "kernel",
        ) from e
    peer = Peer(pid, uid, gid, pidfd)
    peer.start = start_time(pid)  # read while the pidfd can still say it is the caller
    if uid == 0:
        return peer
    classify(peer)
    return peer


def classify(peer: Peer) -> None:
    """Read the peer's class facts afresh: its cgroup, NoNewPrivs on any thread, whether it is a device process and alone in its
    cgroup. Raises Refused when it has exited (its pid may have named another process during the reads)."""
    # fail closed: a process is a device process until every fact that says otherwise has been read
    peer.device, peer.alone, peer.others = True, False, []
    try:
        peer.cgroup, peer.nnp = cgroup_and_nnp(peer.pid)
        peer.device = peer.nnp or any(
            c.startswith("ios-linux-app-") for c in peer.cgroup.split("/")
        )
        if peer.device and peer.cgroup:
            peer.alone, peer.others = unit_alone(peer.cgroup, peer.pid)
    except OSError:
        peer.alone = False  # whatever could not be read: a device process, not alone
        peer.device = True
    if not peer.alive():
        raise Refused("the caller has already exited")


def cgroup_and_nnp(pid: int) -> tuple[str, bool]:
    """process pid's cgroup (its 0:: line) and whether any of its threads has NoNewPrivs. Raises OSError when it cannot be read."""
    cgroup, nnp = "", False
    with open(f"/proc/{pid}/cgroup") as f:
        for line in f.read().splitlines():
            if line.startswith("0::"):
                cgroup = line[3:]
    for tid in sorted(os.listdir(f"/proc/{pid}/task")):
        try:
            with open(f"/proc/{pid}/task/{tid}/status") as f:
                for line in f:
                    if line.startswith("NoNewPrivs:") and line.split()[1] == "1":
                        nnp = True
        except FileNotFoundError:
            continue  # a thread that ended while the list was read
    return cgroup, nnp


PROC = "/proc"
PF_EXITING = 0x4  # include/linux/sched.h: the task is in do_exit
SIGKILL_BIT = 1 << (signal.SIGKILL - 1)


def unit_alone(cgroup: str, pid: int) -> tuple[bool, list[str]]:
    """alone_in for the unit's cgroup.procs, read again after it: a process forked after the first read, whose
    parent then exited, was never looked at. An ending process never runs again, so a process that lives at the second read is either
    one already judged ending (impossible) or new, and anything newer needs a creator that lived at the second read."""
    path = cgroup_dir(cgroup) + "/cgroup.procs"
    with open(path) as f:
        procs = f.read().split()
    alone, live = alone_in(procs, pid)
    if alone:
        with open(path) as f:
            new = [p for p in f.read().split() if p not in procs]
        if new:
            return False, new
    return alone, live


def alone_in(procs: list[str], pid: int) -> tuple[bool, list[str]]:
    """PID is its unit's only live process, and the unit's other processes that still live. cgroup.procs lists a process until it
    is reaped, so after a memory kill of the unit (OOMPolicy=kill ends some 40 at once) systemd starts ExecStopPost while the killed
    ones are still listed: zombies, processes already gone, ones with SIGKILL pending or already exiting. They run no more code, and
    counting them refused the stop hook's `enter` (lab, 12-10)."""
    others = [p for p in procs if p != str(pid)]
    live = [p for p in others if not _ending(p)]
    return str(pid) in procs and not live, live


def _ending(pid: str) -> bool:
    """a process that runs no more code of its own: every one of its threads gone, a zombie (Z, X), exiting, or with SIGKILL pending
    (it can neither catch nor block it). Thread by thread: a group leader whose own thread ended reads Z while its other threads run.
    The thread list is read again after the threads are judged: a thread started after the first read, whose
    creator then ended, was never looked at; one that is new at the second read means the process runs. Gone only when the kernel says
    so (a pidfd), not from /proc alone, which answers ENOENT too for a process it hides (hidepid); "0" (a task outside this pid
    namespace) and anything not a pid count as live."""
    if not pid.isdigit() or pid == "0":
        return False
    task = f"{PROC}/{pid}/task"
    try:
        for _ in range(ENDING_READS):
            tids = set(os.listdir(task))
            if not all(_task_ending(f"{task}/{tid}") for tid in tids):
                return False
            # a task list read while threads start and end can skip one (its walk resumes by position): the kernel's count of the
            # threads, read before the second list, is never more than that list holds unless a thread was skipped or released between
            # (an ended thread's release: judged again). A thread new in the second list ran: live at once.
            count = _threads(pid)
            again = set(os.listdir(task))
            if not again <= tids:
                return False
            if len(again) >= count:
                return True
        return False  # never one consistent reading: a live process
    except FileNotFoundError:
        return _pid_gone(pid)
    except OSError:
        return False  # whatever could not be read: a live process


ENDING_READS = 3  # judgements of one process before a thread list that keeps changing under them counts it as live


def _threads(pid: str) -> int:
    """the process's thread count as the kernel keeps it (status Threads:, every thread not yet released); 0 when it is gone"""
    try:
        with open(f"{PROC}/{pid}/status") as f:
            for line in f:
                if line.startswith("Threads:"):
                    return int(line.split()[1])
    except FileNotFoundError:
        return 0
    except (OSError, ValueError, IndexError):
        pass
    return 1 << 30  # unread: more than any list


def _pid_gone(pid: str) -> bool:
    """the kernel has no process PID (a zombie still opens: it is not gone, but _task_ending reads it as Z)"""
    try:
        os.close(os.pidfd_open(int(pid)))
    except ProcessLookupError:
        return True
    except OSError:
        return False
    return False


def _task_ending(task: str) -> bool:
    try:
        with open(task + "/stat") as f:
            fields = f.read().rsplit(")", 1)[1].split()
        with open(task + "/status") as f:
            status = f.read()
    except FileNotFoundError:
        return True
    except (OSError, IndexError):
        return False
    try:
        if fields[0] in ("Z", "X") or int(fields[6]) & PF_EXITING:
            return True
        pending = 0
        for line in status.splitlines():
            key, _, value = line.partition(":")
            if key in ("SigPnd", "ShdPnd"):
                pending |= int(value.strip(), 16)
    except (IndexError, ValueError):
        return False
    return bool(pending & SIGKILL_BIT)


CGROUP_USERS = "/sys/fs/cgroup/user.slice"


def close_account_cgroups(uid: int, gid: int, root: str = CGROUP_USERS) -> None:
    """#2124: no other account may read this account's cgroups: its slice's counters (CPU, memory, pressure) and the names and
    counters of its units and sessions. The slice becomes root:<the account's group> 0750 and its manager 0700 (systemd already made
    the manager the account's own). Done each time the account's core starts, before it runs: systemd makes a slice afresh, 0755,
    once the account's last process has ended. A slice or manager that is not there holds nothing to close. Refused if it fails:
    the core does not start."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        try:
            slice_fd = os.open(os.path.join(root, f"user-{uid}.slice"), flags)
        except FileNotFoundError:
            return
        try:
            st = os.fstat(slice_fd)
            if (st.st_uid, st.st_gid) != (0, gid):
                os.fchown(slice_fd, 0, gid)
            os.fchmod(slice_fd, 0o750)
            try:
                manager_fd = os.open(f"user@{uid}.service", flags, dir_fd=slice_fd)
            except FileNotFoundError:
                return
            try:
                os.fchmod(manager_fd, 0o700)
            finally:
                os.close(manager_fd)
        finally:
            os.close(slice_fd)
    except OSError as e:
        raise Refused(
            f"closing the account's cgroups to other accounts failed: {e}", "cgroup"
        ) from None


def cgroup_dir(path: str) -> str:
    p = os.path.normpath("/sys/fs/cgroup/" + path.lstrip("/"))
    if p != "/sys/fs/cgroup" and not p.startswith("/sys/fs/cgroup/"):
        raise Refused("bad cgroup path")
    return p


def cgroup_procs_of(peer: Peer) -> str:
    """The file that puts a process in the caller's own cgroup: only below /user.slice, the caller's cgroup, never another one."""
    path = peer.cgroup
    if not path.startswith("/user.slice/") or ".." in path.split("/"):
        raise Refused(
            f"your processes are in {path or 'no cgroup'}, not a user session (log in through systemd)",
            "cgroup",
        )
    return cgroup_dir(path) + "/cgroup.procs"


# ---- what a process of each kind gets -------------------------------------------------------------------------------------------


def kit_tool(path: str) -> str:
    """The kit's own file (a resolved path under <kit>/stack/tools) or refused."""
    real = os.path.realpath(path)
    tools = os.path.join(KIT, "stack", "tools") + "/"
    if not real.startswith(tools) or not real.endswith(".py"):
        raise Refused(f"{path} is not a kit tool")
    return real


def allowed_program(prog: list[str]) -> list[str]:
    """-> argv. python3 [-B] [-I] <kit tool> ARGS."""
    if prog and prog[0] == "/usr/bin/python3":
        i = 1
        while i < len(prog) and prog[i] in ("-B", "-I", "-S"):
            i += 1
        if i >= len(prog):
            raise Refused("no script after python3")
        return ["/usr/bin/python3"] + prog[1:i] + [kit_tool(prog[i])] + prog[i + 1 :]
    raise Refused("program not allowed: %s" % (prog[0] if prog else ""))


MAX_TREE_ENV, MAX_TREE_ENV_BYTES = 256, 1 << 17
TREE_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def tree_argv(worker: list[str]) -> list[str]:
    """-> argv of a device tree. The program is the service's own (the kit's frostline_tree.py in its `tree` mode, run by the host's
    python3); the caller names only the worker it supervises: its script (an absolute .py path, resolved by the tree in the
    account's namespace, where this service cannot) and the arguments. python3 and its flags are fixed here: nothing a client
    sends is ever the program the service executes."""
    if not worker or not worker[0].startswith("/") or not worker[0].endswith(".py"):
        raise Refused(
            "a tree runs a worker script (an absolute .py path) and its arguments"
        )
    return [
        "/usr/bin/python3",
        "-B",
        "-E",  # the caller's environment (tree_env) is for the worker: no PYTHON* variable changes what the service's program loads
        kit_tool(os.path.join(HERE, "frostline_tree.py")),
        "tree",
        "/usr/bin/python3",
        "-B",
        "-I",
        *worker,
    ]


def tree_environment(raw: object) -> dict[str, str]:
    """The environment the caller asks for its worker (over the service's defaults, tree_env; its own `FROSTLINE_NSGUARD*`
    markers always win): names only, no loader variable and nothing that names a sudo caller, a bounded number and size."""
    if raw is None:
        return {}
    if not isinstance(raw, dict) or len(raw) > MAX_TREE_ENV:
        raise Refused(f"tree_env must be a map of at most {MAX_TREE_ENV} strings")
    size = 0
    for k, v in raw.items():
        if (
            not isinstance(k, str)
            or not isinstance(v, str)
            or not TREE_ENV_NAME.fullmatch(k)
            or "\0" in v
        ):
            raise Refused("tree_env must map names to strings")
        if k.startswith(("LD_", "FROSTLINE_NSGUARD")):
            raise Refused(f"tree_env may not set {k}")
        size += len(k) + len(v) + 2
    if size > MAX_TREE_ENV_BYTES:
        raise Refused("tree_env is too large")
    return dict(raw)


def tree_env(
    name: str, home: str, asked: dict[str, str], extra: dict[str, str]
) -> dict[str, str]:
    """The worker's environment. It names the account: a tree cannot ask who it is where the answer comes over a socket in /run
    (systemd-homed, LDAP, Active Directory)."""
    return {
        "PATH": "/usr/bin:/bin",
        "LANG": "C",
        "HOME": home,
        "USER": name,
        "LOGNAME": name,
        **asked,
        **{k: v for k, v in extra.items() if k.startswith("FROSTLINE_NSGUARD")},
    }


def mask(path: str, flags: int = MS_RDONLY) -> None:
    """An empty tmpfs named frostline-nsguard over `path` (the name and flags the core looks for in a device process's mounts)."""
    os.makedirs(path, mode=0o700, exist_ok=True)
    mount(
        "frostline-nsguard",
        path,
        "tmpfs",
        flags | MS_NOSUID | MS_NODEV | MS_NOEXEC,
        "size=4k,nr_inodes=2,mode=0700",
    )


def hide_state_and_home(home: str, real_state: str, tree: bool = False) -> None:
    """The core's private staging is masked at both paths of the state, and the home folder is hidden. When the state lives under the
    home folder its second path is made INSIDE the hidden home (a tmpfs the masks are mounted on), so every mount covering it is
    part of the mask's own chain; the core's check of a device process reads exactly that. A tree (`tree`): its state folder gets
    its mask in prepare_tree, on the folder's own cover, and the second path shows nothing but the mask."""
    if not tree:
        mask(os.path.join(STATE_TARGET, "core-io"))
    if not (real_state + "/").startswith(home.rstrip("/") + "/"):
        if tree:
            ng.confine_state(ng.libc(), real_state, os.getuid(), [], masks=("core-io",))
        else:
            for name in ("core-io", "dispatch", "view", "control-socket"):
                mask(os.path.join(real_state, name))
    if home and home != "/" and os.path.isdir(home):
        mount(
            "frostline-nsguard",
            home,
            "tmpfs",
            MS_NOSUID | MS_NODEV | MS_NOEXEC,
            "size=64k,mode=0700",
        )
        if (real_state + "/").startswith(home.rstrip("/") + "/"):
            mask(os.path.join(real_state, "core-io"))
        set_ro_recursive(home)


# What a device tree sees of the machine's /run and /dev: the entries below and nothing else (show_only). A daemon's socket is for every
# process of the machine that may open it, and a device is one: a list of what is hidden missed each one nobody had thought of, and
# each one made after the device started. An entry is here only with the reason a device needs it.
RESOLVER = "/etc/resolv.conf"  # the device's DNS daemon and its network state read the machine's DNS servers; often a link into /run
TREE_DEV_NODES = {
    "null": "every program",
    "zero": "the runner links these four into the device's own /dev (run.py prefix_dev): an app opens them by name",
    "random": "as zero",
    "urandom": "as zero",
}
TREE_DEV_LINKS = {
    "fd": "/proc/self/fd",  # a process's own descriptors by name (bash <(...), ffmpeg's input in a take)
    "stdin": "/proc/self/fd/0",
    "stdout": "/proc/self/fd/1",
    "stderr": "/proc/self/fd/2",
    "ptmx": "pts/ptmx",  # the tree's own terminals
}
TREE_DEV_DIRS = ("mqueue", "pts", "shm")  # empty: the tree mounts its own on them
Shown = tuple[
    str, str, str
]  # (kind, name in the place, source): file | node | folder | link (source: its target) | dir (empty)


def run_entries(path: str, run: str = "/run") -> list[Shown]:
    """What `path`, a file of /etc, needs of `run`: each link on its way there and the file at its end; nothing when it does not lead
    there. A way that ends nowhere is said in the service's journal: the device starts without DNS servers."""
    out: list[Shown] = []
    here = path
    for _ in range(8):
        here = os.path.join(
            os.path.realpath(os.path.dirname(here)), os.path.basename(here)
        )
        below = os.path.relpath(here, run) if here.startswith(run + "/") else None
        if os.path.islink(here):
            target = os.readlink(here)
            if below:
                out.append(("link", below, target))
            here = os.path.join(os.path.dirname(here), target)
        elif not os.path.isfile(here):
            break
        elif below:
            return [*out, ("file", below, here)]
        else:
            return out
    print(
        f"frostline-nsd: {path} leads to {here}, which is no file: this device has no DNS servers",
        file=sys.stderr,
        flush=True,
    )
    return []


def show_only(place: str, entries: list[Shown]) -> None:
    """Cover the folder `place` with an empty read-only one that holds `entries` and nothing else. A name made in the folder below after
    this, or a mount made there, is under the cover and never seen. Each source is opened before the cover is there and must be what
    its kind says, no link followed: a socket is never put back."""
    kinds = {"file": stat.S_ISREG, "node": stat.S_ISCHR, "folder": stat.S_ISDIR}
    held: dict[str, int] = {}
    try:
        for kind, name, source in entries:
            if kind in kinds:
                fd = os.open(source, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC)
                held[name] = fd
                if not kinds[kind](os.fstat(fd).st_mode):
                    raise Refused(f"{source} is not a {kind}: no device sees it")
        mount(
            "frostline-shown",
            place,
            "tmpfs",
            MS_NOSUID | MS_NODEV | MS_NOEXEC,
            "size=64k,nr_inodes=64,mode=0755",
        )
        for kind, name, source in entries:
            target = os.path.join(place, name)
            os.makedirs(
                target if kind in ("dir", "folder") else os.path.dirname(target),
                exist_ok=True,
            )
            if kind == "link":
                os.symlink(source, target)
            elif kind in kinds:
                if kind != "folder":
                    os.close(
                        os.open(target, os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o644)
                    )
                mount(f"/proc/self/fd/{held[name]}", target, None, MS_BIND)
        set_ro_recursive(place)
    finally:
        for fd in held.values():
            os.close(fd)


# The machine replaces its resolver file when its DNS servers change (a VPN, another network). A mount of the file would stay the old one, so a
# device sees a folder of the service's with a copy in it, and the service replaces the copy: before each device starts and on every tick.
RESOLVER_COPY = os.path.join(proto.RUN_DIR, "resolver", "resolv.conf")
RESOLVER_PLACE = "frostline-resolver"  # that folder in a device's /run
RESOLVER_SETTLES = 0.05  # seconds between the two reads that must say the same


def resolver_text(path: str) -> bytes | None:
    try:
        with open(path, "rb") as f:
            return f.read(1 << 16)
    except OSError:
        return None


def resolver_moved() -> bool:
    """Whether the copy that a start has made is behind the machine's file."""
    copy, now = resolver_text(RESOLVER_COPY), resolver_text(RESOLVER)
    return copy is not None and now is not None and now != copy


def follow_resolver(starting: bool = False) -> None:
    """The copy says what the machine's file says. A device's start makes the first one. A file that is gone for a moment, or that a program is
    writing anew in its place (two reads differ), leaves the copy as it is until the next tick."""
    if not starting and not resolver_moved():
        return
    now = None
    for _ in range(5 if starting else 1):
        now = resolver_text(RESOLVER)
        if now is None or now == resolver_text(RESOLVER_COPY):
            return
        time.sleep(RESOLVER_SETTLES)
        if now == resolver_text(RESOLVER):
            break
    else:
        return
    os.makedirs(os.path.dirname(RESOLVER_COPY), mode=0o755, exist_ok=True)
    new = f"{RESOLVER_COPY}.{os.getpid()}"
    try:
        with open(new, "wb") as f:
            os.fchmod(f.fileno(), 0o644)
            f.write(now)
        os.replace(new, RESOLVER_COPY)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(new)
        raise


def through_copy(entries: list[Shown]) -> list[Shown]:
    """The resolver file of `entries` as a link into the service's folder."""
    out: list[Shown] = []
    for kind, name, source in entries:
        if kind == "file" and os.path.isfile(RESOLVER_COPY):
            folder, copy = os.path.split(RESOLVER_COPY)
            up = os.path.relpath(RESOLVER_PLACE, os.path.dirname(name) or ".")
            out += [
                ("folder", RESOLVER_PLACE, folder),
                ("link", name, os.path.join(up, copy)),
            ]
        else:
            out.append((kind, name, source))
    return out


def show_tree_places(uid: int, walled: bool = False) -> list[str]:
    """/run and /dev of a device tree -> the covered places. The empty /run/user/UID is how a kit tool in the tree tells that it is in one
    (frostline_nsguard.inside). WALLED: its root folder has a resolver file of its own, which leads to the service's copy (root_entries)."""
    copies = os.path.dirname(RESOLVER_COPY)
    if not walled:
        resolver = through_copy(run_entries(RESOLVER))
    else:
        resolver = [("folder", RESOLVER_PLACE, copies)] if os.path.isdir(copies) else []
    show_only("/run", [("dir", f"user/{uid}", ""), *resolver])
    show_only(
        "/dev",
        [
            *(("node", name, f"/dev/{name}") for name in TREE_DEV_NODES),
            *(("link", name, target) for name, target in TREE_DEV_LINKS.items()),
            *(("dir", d, "") for d in TREE_DEV_DIRS if os.path.isdir(f"/dev/{d}")),
        ],
    )
    return ["/run", "/dev"]


# A walled device (`up --own-localhost`) has a root folder of its own. It holds these places of the machine, read-only,
# what root_entries adds (the kit, the state folder, the home folder's cover, /run, /dev, /proc, /tmp), and nothing else: the machine's other
# folders are not there. An entry is here only with the reason a device needs it.
WALLED_PLACES = {
    "/usr": "the machine's Python and libraries: the runner runs on them and the kit's programs load them",
    "/bin": "a link into /usr, where a script's first line looks",
    "/lib": "a link into /usr: every program names its loader in it",
    "/lib64": "as /lib, on a machine that has one",
    "/sbin": "a link into /usr",
    "/etc/alternatives": "where some names in /usr lead to",
    "/etc/ld.so.cache": "where the loader finds the libraries in /usr",
    "/etc/localtime": "the machine's time zone",
    "/etc/ssl/openssl.cnf": "Python's hashes and ssl read it",
    "/sys/devices/system/cpu": "the processors: how many there are, and which one can do what",
    "/sys/kernel/mm/transparent_hugepage": "whether memory comes in large pages: a program's allocator asks",
}
# What it gets in place of the machine's own file, which names the machine and its neighbours or asks daemons that a device does not see
WALLED_FILES = {
    "/etc/hosts": "127.0.0.1 localhost\n::1 localhost\n",
    "/etc/nsswitch.conf": "passwd: files\ngroup: files\nhosts: files dns\n",
}
WALLED_NAME = "iphone"  # the machine's name, as a walled device sees it
# The empty root folders, one for each list of entries, next to the store. On a disk: with a root folder in a tmpfs an app came up 0.2 s later
# (MEASURED 12-25). They are never changed and never removed by the service: a device that runs stands on its folder, and a name taken out of
# it takes away what is mounted there.
WALLED_ROOTS = "/var/lib/frostline-store.roots"


def root_entries(home: str, real_state: str) -> list[Shown]:
    """What a walled device's root folder holds, sorted by path: (link, path, where it leads) | (made, path, its text) | (file | folder, path, "")
    for a place of the machine's or of the tree's that is mounted there | (theirs, path, "") for the account's own two folders. A place that this
    machine does not have is left out. Of the account's two only that is asked: they are folders (account_state, the home folder's cover), root
    may not be let into them, and what lies at their names is the account's to change."""
    kits = os.path.dirname(KIT)
    own = [ETC, KIT, STATE_TARGET, "/proc", "/dev", "/run", "/tmp", "/var/tmp"]
    own += ["/sys/fs/cgroup", home, real_state]
    if kits.endswith("-kits"):
        own.append(kits.removesuffix("-kits"))  # the active kit's name, a link
    with contextlib.suppress(OSError), open(os.path.join(ETC, "native-build")) as f:
        own.append(os.path.normpath(f.read().strip()))  # admin_files checked it
    out: list[Shown] = [("made", path, text) for path, text in WALLED_FILES.items()]
    out.append(
        ("link", RESOLVER, f"/run/{RESOLVER_PLACE}/{os.path.basename(RESOLVER)}")
    )
    folders: list[str] = []
    for path in sorted({p for p in (*WALLED_PLACES, *own) if p != "/"}):
        if any(path.startswith(top + "/") for top in folders):
            continue  # it comes with the folder it lies in
        if path in (home, real_state):
            try:
                os.lstat(path)
            except FileNotFoundError:
                continue  # an account may have no home folder
            except OSError:
                pass  # it is there, and root is not let in (a FUSE mount, a network folder)
            folders.append(path)
            out.append(("theirs", path, ""))
            continue
        try:
            mode = os.lstat(path).st_mode
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(mode):
            out.append(("link", path, os.readlink(path)))
        elif stat.S_ISDIR(mode):
            folders.append(path)
            out.append(("folder", path, ""))
        elif stat.S_ISREG(mode):
            out.append(("file", path, ""))
        else:
            raise Refused(f"{path} is no file and no folder: no device sees it")
    return sorted(out, key=lambda entry: entry[1])


HALF_MADE_S = 60  # a folder that nobody holds and that was last changed so long ago was left by a start that ended


def sweep_half_made(roots: str) -> None:
    """Take away the root folders that a start had begun when it was ended: it works in the account's cgroup, which the account ends as it likes.
    Whoever makes one holds a lock on it."""
    for name in os.listdir(roots):
        if not name.startswith(".new-"):
            continue
        at = os.path.join(roots, name)
        with contextlib.suppress(OSError):
            fd = os.open(at, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                if time.time() - os.fstat(fd).st_mtime > HALF_MADE_S:
                    shutil.rmtree(at)
            finally:
                os.close(fd)


def root_folder(entries: list[Shown], roots: str = WALLED_ROOTS) -> str:
    """The empty root folder for ENTRIES, made (as root) when this machine has none: a folder or an empty file wherever something is mounted."""
    links = [path for kind, path, _ in entries if kind == "link"]
    # what is made here is made here, never where a link leads
    for _, path, _ in entries:
        if any(path.startswith(link + "/") for link in links):
            raise Refused(f"{path} lies below a link: no device sees it")
    place = os.path.join(
        roots, hashlib.sha256(json.dumps(entries).encode()).hexdigest()[:16]
    )
    umask = os.umask(0o022)
    held = -1
    try:
        os.makedirs(roots, exist_ok=True)
        check_root_path(roots, owners=(0, os.getuid()))
        if not os.path.isdir(place):
            # not to be listed: the names in there say where each account has its folders
            os.chmod(roots, 0o711)
            sweep_half_made(roots)
            new = tempfile.mkdtemp(prefix=".new-", dir=roots)
            held = os.open(new, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
            fcntl.flock(held, fcntl.LOCK_EX)
            os.chmod(new, 0o755)
            for kind, path, text in entries:
                at, folder = new + path, kind in ("folder", "theirs")
                os.makedirs(at if folder else os.path.dirname(at), exist_ok=True)
                if kind == "link":
                    os.symlink(text, at)
                elif not folder:
                    with open(at, "x") as f:
                        f.write(text)
                        f.flush()
                        os.fsync(f.fileno())  # a power cut would leave it empty
            try:
                os.rename(new, place)
            except OSError:  # another start was first
                shutil.rmtree(new)
                if not os.path.isdir(place):
                    raise
    finally:
        os.umask(umask)
        if held >= 0:
            os.close(held)
    return place


def enter_root(folder: str, entries: list[Shown]) -> None:
    """ENTRIES at their places in FOLDER (root_folder), and FOLDER is this namespace's / from here, read-only; the machine's root folder is gone
    from it. Each place comes with what is mounted below it, and keeps on taking what the launch mounts there later."""
    mount(folder, folder, None, MS_BIND)
    for kind, path, _ in entries:
        # held before it is mounted: its name could lead elsewhere by then
        if kind == "theirs":
            fd = pin_below("/", path.strip("/"), want_dir=True)
            try:
                mount(f"/proc/self/fd/{fd}", folder + path, None, MS_BIND | MS_REC)
            finally:
                os.close(fd)
        elif kind in ("file", "folder"):
            mount(path, folder + path, None, MS_BIND | MS_REC)
            if path in WALLED_PLACES:
                set_ro_recursive(folder + path)
    os.chdir(folder)
    if _libc.syscall(ctypes.c_long(SYS_PIVOT_ROOT), b".", b".") != 0:
        raise _err("pivot_root")
    if _libc.umount2(b".", MNT_DETACH) != 0:  # the machine's, under the new one
        raise _err("detach the machine's root folder")
    os.chdir("/")
    mount(None, "/", None, MS_REMOUNT | MS_BIND | MS_RDONLY | MS_NOSUID | MS_NODEV)
    if (there := set(os.listdir("/"))) != {p.split("/")[1] for _, p, _ in entries}:
        raise Refused(f"a walled device's root folder holds {sorted(there)}")


# Outside /run and /dev a daemon's folder is still hidden by its name: /var holds too much that a device needs to be shown by a list.
HIDDEN_DIRS = (
    ("/var/snap/lxd/common", ("lxd",)),
    ("/var/lib", ("lxd",)),
    ("/var/lib", ("incus",)),
)


def hide_dirs(ng: ModuleType) -> list[str]:
    covered = []
    for base, parts in HIDDEN_DIRS:
        fd = ng.open_target(base, parts, None, True)
        if fd is None:
            continue
        try:
            mount(
                "frostline-nsguard",
                f"/proc/self/fd/{fd}",
                "tmpfs",
                MS_RDONLY | MS_NOSUID | MS_NODEV | MS_NOEXEC,
                "size=4k,nr_inodes=2,mode=0555",
            )
            covered.append(os.path.join(base, *parts))
        finally:
            os.close(fd)
    return covered


def mount_private_ptys() -> None:
    """The device gets a devpts and a mqueue of its own: the account's terminals and its POSIX message queues are not in it."""
    if os.path.isdir("/dev/mqueue"):
        mount("mqueue", "/dev/mqueue", "mqueue", MS_NOSUID | MS_NODEV | MS_NOEXEC)
    mount(
        "devpts",
        "/dev/pts",
        "devpts",
        MS_NOSUID | MS_NOEXEC,
        "newinstance,ptmxmode=0666,mode=0620",
    )


def mount_tree_proc(proc: str) -> None:
    """A device tree's own procfs on proc, with this machine's boot id. An LXC or Incus container has a boot id of its own, new at each
    start of the container, bound over the kernel's; a new procfs shows the kernel's. Every record of a session holds the machine's, so a
    kit tool in the tree (`device spawn`) took each live session for one of an earlier boot."""
    path = os.path.join(proc, "sys", "kernel", "random", "boot_id")
    with open(path) as f:
        ours = f.read()
    kept = os.open(path, os.O_PATH | os.O_CLOEXEC)
    try:
        mount("proc", proc, "proc", MS_NOSUID | MS_NODEV | MS_NOEXEC, TREE_PROC_OPTIONS)
        with open(path) as f:
            same = f.read() == ours
        if not same:
            mount(f"/proc/self/fd/{kept}", path, None, MS_BIND)
    finally:
        os.close(kept)


class Walls:
    """What a walled device's tree gets beside the hides of every tree: a root folder of its own, its unit's cgroup alone, a name of its own"""

    def __init__(self, unit: str, home: str, real_state: str) -> None:
        """As root, in the tree's namespaces (mounts, and the machine's name)."""
        self.unit = unit.strip("/")
        self.entries = root_entries(home, real_state)
        self.root = root_folder(self.entries)
        socket.sethostname(WALLED_NAME)


def prepare_tree(
    uid: int,
    home: str,
    grant: list[tuple[str, tuple[str, ...]]] | None = None,
    walls: Walls | None = None,
) -> list[str]:
    """In the tree's own mount namespace, as the account with CAP_SYS_ADMIN: hide what a device must not see, show the state folder
    as only the shared content and the device's own entries (`grant`, its supervisor's), scope the domain. WALLS: a walled device's.
    -> the hidden paths (the tree's environment names them). The caller clears the capabilities and sets no_new_privs after."""
    lc = ng.libc()
    abi = ng.landlock_abi(lc)
    if abi < LANDLOCK_SCOPES_ABI:
        raise Refused(
            f"Landlock ABI {abi} cannot scope signals and abstract sockets: a device needs Linux 6.12 or newer",
            "kernel",
        )
    for parts in (
        PROTECTED_PER_DEVICE
    ):  # covered in every tree: made now, so one made later is never shown whole
        os.makedirs(os.path.join(STATE_TARGET, *parts), mode=0o700, exist_ok=True)
    for (
        name
    ) in ng.MANDATORY_STATE_HIDES:  # made now so a tree never starts without them
        try:
            os.mkdir(os.path.join(STATE_TARGET, name), 0o700)
        except FileExistsError:
            pass
    os.unshare(
        CLONE_NEWIPC
    )  # the account session's SysV shared memory and queues (X, a browser) are not the device's
    # #2134: a procfs of the tree's own, hidepid=invisible on every box: device code sees only the processes it may ptrace
    # (its own Landlock domain's and the ones nested in it), never another account's, the host's or a sibling device's. mldr
    # finds darlingserver, which runs outside the guard's domain, by a pidfd (D314), not by /proc. Not the host's mount: on a
    # team box that one carries the core's group (gid=frostline-proc), which nothing in a device holds. Before the hides below.
    mount_tree_proc("/proc")
    ng.hide(
        lc, uid, home, ""
    )  # a mount namespace of its own; the state folder is confined below, nothing of it is hidden one by one
    ng.confine_state(
        lc, STATE_TARGET, uid, tree_state_entries(grant), masks=("core-io",)
    )
    if walls is None:
        hidden = [STATE_TARGET, *show_tree_places(uid), *hide_dirs(ng)]
    else:  # the folders that hide_dirs covers are not in its root folder
        hidden = [STATE_TARGET, *show_tree_places(uid, walled=True)]
    mount_private_ptys()
    for private in (
        "/tmp",
        "/var/tmp",
        "/dev/shm",
    ):  # the account's own sockets and scratch files live here
        if os.path.isdir(private):
            mount(
                "frostline-private",
                private,
                "tmpfs",
                MS_NOSUID | MS_NODEV,
                "size=64m,mode=1777",
            )
    if home != "/" and not any(point == home for point, _, _, _ in mountinfo_rows()):
        raise Refused(f"the tree's hides are incomplete: {home} is not covered")
    # no cgroup file is writable in a device tree: it could not move itself out of its unit's cgroup (where the core's admission
    # and the device-process checks look for it) or make cgroups of its own. This does not stop clone3 with CLONE_INTO_CGROUP, which
    # starts a child in another cgroup without writing a file: the system-call filter refuses clone3 (frostline_seccomp.py)
    if walls is None:
        set_ro_recursive("/sys/fs/cgroup")
    else:
        # its own unit's folder at its own path, and no other: the machine's services and the processes of other devices are not listed. No
        # cgroup namespace: the runner knows its unit by that path (its processes, their time, their memory)
        show_only("/sys/fs/cgroup", [("folder", walls.unit, cgroup_dir(walls.unit))])
        enter_root(walls.root, walls.entries)
    ng.isolate(lc, abi, abstract_sockets=True)
    return hidden


def read_limits(pid: int) -> dict[int, tuple[int, int]]:
    """The rlimits of the caller's process (its unit's, set by the account's own manager)."""
    out = {}
    for name in dir(resource):
        if name.startswith("RLIMIT_"):
            res = getattr(resource, name)
            try:
                out[res] = resource.prlimit(pid, res)
            except (OSError, ValueError, ProcessLookupError):
                pass
    return out


def read_oom_adjust(pid: int) -> str | None:
    """The caller's oom_score_adj (this service's own is not the account's to inherit)."""
    try:
        with open(f"/proc/{pid}/oom_score_adj") as f:
            return f.read().strip()
    except OSError:
        return None


def peer_umask(pid: int) -> int:
    try:
        with open(f"/proc/{pid}/status") as f:
            for line in f:
                if line.startswith("Umask:"):
                    return int(line.split()[1], 8)
    except (OSError, ValueError):
        pass
    return 0o022


def apply_redirects(cwd: str | None, stdout: str | None, stderr: str | None) -> None:
    if cwd:
        os.chdir(cwd)
    for path, fd in ((stdout, 1), (stderr, 2)):
        if path:
            f = os.open(
                path, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_CLOEXEC, 0o644
            )
            os.dup2(f, fd)
            os.close(f)


def clean_env(env: dict[str, str], extra: dict[str, str]) -> dict[str, str]:
    """The caller's environment minus what changes how the next program loads code (LD_*: the dynamic loader; PYTHON*), plus
    ours."""
    out = {k: v for k, v in env.items() if not k.startswith(("LD_", "PYTHON"))}
    out.update(extra)
    return out


def close_other_fds(keep: set[int]) -> None:
    for name in os.listdir("/proc/self/fd"):
        fd = int(name)
        if fd not in keep:
            try:
                os.close(fd)
            except OSError:
                pass


def place_fds(fds: list[int], errfd: int) -> None:
    """The caller's descriptors to 0, 1, 2, 3...: first out of the way (above every target), then into place; the rest closed."""
    hi = [fcntl.fcntl(fd, fcntl.F_DUPFD, 100) for fd in fds]
    for target, fd in enumerate(hi):
        os.dup2(fd, target)
        os.set_inheritable(target, True)
    close_other_fds(set(range(len(hi))) | {errfd})


class Spawn:
    """One validated `spawn` request, the process it will start and what that process gets."""

    walled_unit = ""  # a tree whose device is walled (`up --own-localhost`): its launch unit's path (op_spawn)
    grant: list[
        tuple
    ] = []  # a supervisor's own state entries (parse_grant), a tree's from its supervisor

    def __init__(
        self, kind: str, req: dict[str, Any], fds: list[int], peer: Peer
    ) -> None:
        self.kind, self.peer, self.fds = kind, peer, fds
        self.grouplist: list[int] = []
        self.tree_env: dict[str, str] = {}
        self.grant = parse_grant(req.get("grant")) if kind == "supervise" else []
        argv, env = req.get("argv"), req.get("env") or {}
        if not isinstance(argv, list) or not all(
            isinstance(a, str) and "\0" not in a for a in argv
        ):
            raise Refused("argv must be a list of strings")
        if not isinstance(env, dict) or not all(
            isinstance(k, str)
            and isinstance(v, str)
            and k
            and "=" not in k
            and "\0" not in k + v
            for k, v in env.items()
        ):
            raise Refused("env must be a map of strings")
        nfds = req.get("nfds", 0)
        if len(fds) > (proto.SCM_MAX_FD if kind == "core" else proto.MAX_FDS):
            raise Refused(f"a {kind} spawn carries too many descriptors")
        if not isinstance(nfds, int) or nfds < 0 or len(fds) != 3 + nfds:
            raise Refused(
                "a spawn carries stdin, stdout, stderr and nfds more descriptors"
            )
        self.nfds, self.env = nfds, env
        # what the caller's process looks like now, read once and while the pidfd says it is still the caller: a pid read later could be
        # another process's (these values would then be a stranger's, and root writes oom_score_adj)
        self.limits, self.oom, self.umask = (
            read_limits(peer.pid),
            read_oom_adjust(peer.pid),
            peer_umask(peer.pid),
        )
        try:
            self.origin = os.readlink(f"/proc/{peer.pid}/ns/mnt")
        except OSError:
            self.origin = ""
        if not peer.alive():
            raise Refused("the caller has already exited")
        hint = req.get("cwd_hint")
        self.cwd_hint = (
            hint
            if isinstance(hint, str) and hint.startswith("/") and "\0" not in hint
            else None
        )
        paths: dict[str, str | None] = {}
        for key in ("cwd", "stdout", "stderr"):
            v = req.get(key)
            if v is not None and (
                not isinstance(v, str) or not v.startswith("/") or "\0" in v
            ):
                raise Refused(f"{key} must be an absolute path")
            paths[key] = v
        self.cwd: str | None = paths["cwd"]
        self.stdout: str | None = paths["stdout"]
        self.stderr: str | None = paths["stderr"]
        if kind == "core":
            self.argv = [os.path.join(KIT, "libexec", "frostline-core")] + argv
        elif kind == "enter":
            self.argv = allowed_program(argv)
        elif kind == "supervise":
            self.argv = [
                "/usr/bin/python3",
                "-B",
                kit_tool(os.path.join(HERE, "frostline_tree.py")),
                "host",
            ] + argv
        elif kind == "tree":
            self.argv = tree_argv(argv)
            self.tree_env = tree_environment(req.get("tree_env"))
        else:
            raise Refused(f"unknown kind {kind!r}")

    def run(self, uid: int, gid: int, name: str, home: str, errfd: int) -> NoReturn:
        """In the child, as root, before anything of the account's runs: join, become the account, exec."""
        peer = self.peer
        procs = cgroup_procs_of(peer)
        with open(procs, "w") as f:
            f.write(
                str(os.getpid())
            )  # the caller's unit owns this process from here: its limits, its cgroup.kill, its journal
        for res, lim in self.limits.items():
            try:
                resource.setrlimit(res, lim)
            except (OSError, ValueError):
                pass
        if self.oom is not None:
            try:
                with open("/proc/self/oom_score_adj", "w") as f:
                    f.write(self.oom)
            except OSError:
                pass
        umask, origin = self.umask, self.origin
        join_ns(uid)
        rec = read_record(uid) or {}
        extra = {"FROSTLINE_ORIGIN_MNT_NS": origin}
        if self.kind in ("supervise", "tree"):
            os.unshare(CLONE_NEWNS)
            mount(
                "none", "/", None, MS_REC | MS_SLAVE
            )  # the launch's mounts reach this namespace; nothing made here goes back
            real_state, walls = str(rec["real_state"]), None
            if self.walled_unit:
                os.unshare(os.CLONE_NEWUTS)
                walls = Walls(self.walled_unit, os.path.realpath(home), real_state)
            become(uid, gid, name, groups=False, caps=(CAP_SYS_ADMIN, CAP_SETPCAP))
            hide_state_and_home(
                os.path.realpath(home), real_state, tree=self.kind == "tree"
            )
            if self.kind == "tree":
                hidden = prepare_tree(uid, os.path.realpath(home), self.grant, walls)
                extra.update(
                    FROSTLINE_NSGUARD="1", FROSTLINE_NSGUARD_HIDDEN=":".join(hidden)
                )
            else:
                extra["FROSTLINE_LAUNCH_SUPERVISOR"] = "1"
            drop_all_caps(bounding=True)
            _libc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0)
            if any(
                cap_sets()[k]
                for k in ("CapInh", "CapPrm", "CapEff", "CapAmb", "CapBnd")
            ):
                raise Refused("capabilities left after the drop")
        else:
            become(uid, gid, name, groups=self.grouplist)
            if self.kind == "core":
                extra.update(FROSTLINE_HOME=KIT, FROSTLINE_STATE=STATE_TARGET)
        os.umask(umask)
        place_fds(self.fds, errfd)
        env = clean_env(self.env, extra)
        if self.kind == "tree":
            env = tree_env(name, home, self.tree_env, extra)
        for var in ("LISTEN_PID", "WATCHDOG_PID"):
            if var in env:
                env[var] = str(
                    os.getpid()
                )  # named for the process systemd started (the proxy); the program is this one
        apply_redirects(self.cwd, self.stdout, self.stderr)
        if (
            self.cwd is None
        ):  # where the caller was, when that folder exists for the account in its namespace
            try:
                os.chdir(self.cwd_hint or "/")
            except OSError:
                os.chdir("/")
        if (
            self.kind == "tree"
        ):  # the last step: the device's system-call filter (frostline_seccomp.py), or no device
            frostline_seccomp.install(_libc)
        os.execve(self.argv[0], self.argv, env)


# ---- the operations -------------------------------------------------------------------------------------------------------------

Reply = dict[str, Any]


def fork_apart() -> int:
    """os.fork for a walled device's tree: the child is the first process of a numbering of its own (a pid namespace). It and what it starts see
    no process outside and can name none, and when it ends the kernel ends them all. The number answered here, its pidfd, its cgroup and the
    machine's /proc are the machine's, as for any child. What such a device writes down as a process's number is its own: whoever reads that
    out here asks frostline_runs.process_of."""
    here = os.open("/proc/self/ns/pid", os.O_RDONLY | os.O_CLOEXEC)
    try:
        try:
            os.unshare(os.CLONE_NEWPID)
            pid = os.fork()
        except OSError as e:  # user.max_pid_namespaces, or no process to spare
            raise Refused(
                f"the app was not started: this machine cannot give its device process numbers of its own: {e.strerror}",
                "own-localhost",
            ) from e
        if pid:
            os.setns(here, os.CLONE_NEWPID)
        return pid
    finally:
        os.close(here)


def account_of(peer: Peer) -> tuple[int, int, str, str]:
    try:
        pw = pwd.getpwuid(peer.uid)
    except KeyError as e:
        raise Refused(f"uid {peer.uid} has no passwd entry") from e
    return (
        peer.uid,
        pw.pw_gid,
        pw.pw_name,
        pw.pw_dir,
    )  # the account's own group, never the one a setgid caller connected with


def check_kit(req: dict[str, Any]) -> None:
    kit = req.get("kit")
    if kit is not None and os.path.realpath(str(kit)) != KIT:
        raise Refused(
            f"this service runs the kit {KIT}, not {kit}: the installer restarts frostline-nsd.service when it switches kits",
            "kit",
        )


def op_hello(
    conn: socket.socket, peer: Peer, req: dict[str, Any], fds: list[int]
) -> Reply:
    return {
        "ok": True,
        "v": proto.PROTOCOL,
        "kit": KIT,
        "uid": peer.uid,
        "class": peer.klass,
        "up": peer.uid != 0 and ns_alive(peer.uid),
    }


def op_up(
    conn: socket.socket, peer: Peer, req: dict[str, Any], fds: list[int]
) -> Reply:
    check_kit(req)
    uid, gid, name, home = account_of(peer)
    rec = ensure_ns(uid, gid, name, own_state(req.get("state"), home))
    return {"ok": True, "real_state": rec.get("real_state")}


def op_down(
    conn: socket.socket, peer: Peer, req: dict[str, Any], fds: list[int]
) -> Reply:
    uid = peer.uid
    if peer.uid == 0:
        uid = req.get("uid")
        if not isinstance(uid, int) or uid <= 0:
            raise Refused("root names the account: {uid: N}")
    with account_lock(uid, for_root=peer.uid == 0):
        down_ns(uid)
    return {"ok": True}


def op_refresh(
    conn: socket.socket, peer: Peer, req: dict[str, Any], fds: list[int]
) -> Reply:
    """Mount what was published for the account since its namespace was built (the installer's `publish`, as root, names the uid)."""
    uid = peer.uid
    if peer.uid == 0:
        uid = req.get("uid")
        if not isinstance(uid, int) or uid <= 0:
            raise Refused("root names the account: {uid: N}")
    try:
        pw = pwd.getpwuid(uid)
    except KeyError as e:
        raise Refused(f"uid {uid} has no passwd entry") from e
    with account_lock(uid, for_root=peer.uid == 0):
        return {"ok": True, "mounted": refresh_ns(uid, pw.pw_gid, pw.pw_name)}


def op_store_prune(
    conn: socket.socket, peer: Peer, req: dict[str, Any], fds: list[int]
) -> Reply:
    """The account's published shared caches and views that nothing uses (frostline_store.prune_published):
    listed, and removed only with `dry_run: false`. Root's files, so the account asks; root names the uid. `active_only: true`
    (`gc --free-to`): also the caches only the kit before the active one uses."""
    uid = peer.uid
    if peer.uid == 0:
        uid = req.get("uid")
        if not isinstance(uid, int) or uid <= 0:
            raise Refused("root names the account: {uid: N}")
    root = store_root()
    if not root:
        return {"ok": True, "accounts": []}
    import frostline_store

    try:
        return frostline_store.prune_published(
            Path(root),
            uid,
            prefix=None,
            dry_run=req.get("dry_run") is not False,
            active_only=req.get("active_only") is True,
        )
    except frostline_store.Unsafe as error:
        raise Refused(str(error), "store") from error


def op_selftest(
    conn: socket.socket, peer: Peer, req: dict[str, Any], fds: list[int]
) -> Reply:
    """What the installer asks: can the service make a namespace for this account, mount in it, and drop to the account?"""
    uid, gid, name, _ = account_of(peer)
    make_account_dir(uid)
    probe = os.path.join(
        proto.RUN_DIR, "selftest.d"
    )  # root's, 0755: the account can reach it, nothing is ever written there
    os.makedirs(probe, mode=0o755, exist_ok=True)
    pid = os.fork()
    if pid == 0:
        status = 1
        try:
            os.unshare(CLONE_NEWNS)
            mount("none", "/", None, MS_REC | MS_SLAVE)
            become(uid, gid, name, groups=False, caps=(CAP_SYS_ADMIN, CAP_SETPCAP))
            os.chdir("/")
            mount(
                "frostline-selftest", probe, "tmpfs", MS_NOSUID | MS_NODEV, "size=64k"
            )
            open(os.path.join(probe, "x"), "w").close()
            drop_all_caps()
            if any(
                cap_sets()[k]
                for k in ("CapInh", "CapPrm", "CapEff", "CapAmb", "CapBnd")
            ):
                raise Refused("capabilities left")
            status = 0
        except BaseException as e:  # noqa: BLE001
            print(
                f"frostline-nsd: selftest for uid {uid}: {e}",
                file=sys.stderr,
                flush=True,
            )
        finally:
            os._exit(status)
    _, st = os.waitpid(pid, 0)
    if st != 0:
        raise Refused(
            "the service could not make a namespace and mount in it for you here (journalctl -u frostline-nsd)",
            "host",
        )
    return {"ok": True, "uid": uid}


def op_mount(
    conn: socket.socket, peer: Peer, req: dict[str, Any], fds: list[int]
) -> Reply | None:
    argv = req.get("argv")
    if (
        not isinstance(argv, list)
        or not argv
        or argv[0] not in ("mount", "tmpfs", "umount", "show", "hold")
        or len(argv) > 8
        or not all(isinstance(a, str) and "\0" not in a for a in argv)
    ):
        raise Refused("unsupported mount request")
    uid, gid, name, _ = account_of(peer)
    if not ns_alive(uid):
        raise Refused("the account's namespace is not up", "no-namespace")
    make_account_dir(uid)
    holder = holder_of(uid)
    walked = [
        os.path.normpath(os.path.join(STATE_TARGET, a)) for a in argv[1:]
    ]  # an absolute one stays itself
    views: Views = (
        [
            (
                f"/proc/{holder}/mountinfo",
                STATE_TARGET,
                [STATE_TARGET]
                + [p for p in walked if p.startswith(STATE_TARGET + "/")],
            )
        ]
        if holder is not None
        else []
    )
    lock: list[
        int
    ] = []  # the account's walk lock, held from the mount until the asker has its answer or the mount is undone
    try:
        out = mount_walk(uid, gid, name, argv, views, keep=lock)
        reply = {"ok": True, "rc": out["rc"], "err": out["err"]}
        made = out["made"] if undoable(argv) else []
        if not made:
            return reply
        try:  # a mount it made is the asker's only once the asker has its answer: an asker that left has it undone, never left behind
            if asker_gone():
                raise BrokenPipeError
            proto.send_frame(conn, reply)
        except OSError:
            for point in (
                made
            ):  # each on its own: one that cannot be undone leaves the others to be
                why = ""
                try:
                    undone = mount_walk(
                        uid,
                        gid,
                        name,
                        ["umount", point],
                        views,
                        for_asker=False,
                        held=lock[0],
                    )
                    why = undone["err"] if undone["rc"] else ""
                except Refused as e:
                    why = str(e)
                if why:
                    print(
                        f"frostline-nsd: the mount at {point} for an asker that left could not be undone: {why}",
                        file=sys.stderr,
                        flush=True,
                    )
            raise Refused(
                "the asker hung up: the mount it asked for was undone", "gone"
            ) from None
        return None
    finally:
        for fd in lock:
            os.close(fd)


def undoable(argv: list[str]) -> bool:
    """whether what a mount verb attached is its request's own, to undo for an asker that left: a launch's own runtime view and its
    prefix's tmpfs are, and a cache held in its home. The shared stable view (sr-*) and a shown folder are not: a later walk takes either
    as already in place and is answered ok, and an undo would pull it from under that launch. mount_verb refuses a target that is not
    canonical, so a verb that attached anything was given its real path"""
    if argv[0] in ("tmpfs", "hold"):
        return True
    return argv[0] == "mount" and not frostline_mount.SR8.fullmatch(
        Path(argv[-1]).parent.parent.name
    )


def mount_walk(
    uid: int,
    gid: int,
    name: str,
    argv: list[str],
    views: Views,
    for_asker: bool = True,
    keep: list[int] | None = None,
    held: int | None = None,
) -> dict[str, Any]:
    """one mount verb run by a walk in the account's namespace, as the account with CAP_SYS_ADMIN: -> {"rc", "err", "made": the mount
    points it attached}. keep, held: walk_fork's"""
    r, w = os.pipe()
    try:
        pid = walk_fork(uid, for_asker, keep, held)
    except BaseException:
        os.close(r)
        os.close(w)
        raise
    if pid == 0:
        code, text = 2, ""
        try:
            os.close(r)
            drop_inherited(w)
            join_ns(uid)
            # as every other path that mounts for an account: its ids and no supplementary group (every path is opened with its own file
            # rights, so a folder it cannot reach is not reachable here) and CAP_SYS_ADMIN, the one capability a mount needs; never root.
            # Nothing is executed after this, so CAP_SETPCAP (which the paths that exec keep to clear the bounding set) is not kept
            become(uid, gid, name, groups=False, caps=(CAP_SYS_ADMIN,))
            frostline_mount.IN_HOLDER = True  # mount(2) itself: the helper's mount(8) child would need the capability too
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                try:
                    code = int(
                        frostline_mount.mount_verb(argv, Path(STATE_TARGET), uid, gid)
                        or 0
                    )
                except SystemExit as stop:
                    code = stop.code if isinstance(stop.code, int) else 2
            text = err.getvalue()[-2000:]
        except BaseException as e:  # noqa: BLE001
            text = f"frostline-nsd: {e}"
        finally:
            made = list(
                frostline_mount.MADE
            )  # on every path: a mount attached before a failure is still named
            try:
                os.write(
                    w, json.dumps({"rc": code, "err": text, "made": made}).encode()
                )
            finally:
                os._exit(0)
    try:  # its answer (at most a few KB) is written whole before it ends: the pipe holds it until it is read
        with walk_parent(pid, uid, views):
            os.close(w)
            wait_bounded(pid, ACCOUNT_FS_S, "the mount request", uid, views)
        data = b""
        while chunk := os.read(r, 65536):
            data += chunk
    finally:
        os.close(r)
    out = json.loads(data.decode() or '{"rc":2,"err":"the mount worker died"}')
    return {"rc": out["rc"], "err": out["err"], "made": out.get("made") or []}


def vouch_for(uid: int, peer: Peer) -> str | None:
    """register_standin for a caller that lives. One that ended while the file was written is not vouched for: its pid may be another
    process's by now."""
    vouched = register_standin(uid, peer.pid, peer.start) if peer.alive() else None
    if vouched and not peer.alive():
        os.unlink(vouched)
        return None
    return vouched


def op_spawn(
    conn: socket.socket, peer: Peer, req: dict[str, Any], fds: list[int]
) -> Reply | None:
    kind = req.get("kind")
    if kind in ("core", "enter", "supervise", "tree"):
        pass
    else:
        raise Refused(f"unknown kind {kind!r}")
    localhost = req.get("localhost")
    if localhost not in (None, "own"):
        raise Refused("localhost is own, or absent", "protocol")
    if kind == "tree" and CORE_UNIT in peer.cgroup.split("/"):
        # the headless listener (frostline_tree.py) admits the account's processes in the core's cgroup, so no device tree is
        # started there (its real asker is the supervisor's child in a launch unit). peer.cgroup, read once at connect, is the
        # cgroup Spawn.run puts the child in, so a peer that moves after this check still gets its tree where it was judged
        raise Refused(
            "the core may not ask for a device tree: no tree is started in the core's cgroup",
            "permission",
        )
    if kind == "tree":
        import frostline_forward_lease as FL

        if not FL.plain_cgroup(
            peer.cgroup
        ):  # no rule could name it, so none would hold
            raise Refused(
                "a device starts in a unit of your systemd, not in a cgroup with a name of its own",
                "cgroup",
            )
    if peer.device:  # a process of a device unit
        if kind == "tree":
            pass  # a supervisor's own child, or an app asking for a sandbox of its own: no more than it has
        elif not (kind in ("enter", "supervise") and peer.alone):
            # the unit's first and only process (or its ExecStopPost, which systemd runs with `-`: the journal is its only trace)
            why = (
                f"not its unit's only live process (others: {' '.join(peer.others[:8]) or 'unread'})"
                if kind in ("enter", "supervise")
                else "a device never runs one"
            )
            # only a launch unit's (its stop hook's case): any process of a member with NoNewPrivs is a device here, and one that loops
            # would fill nsd's journal burst with these
            if any(c.startswith("ios-linux-app-") for c in peer.cgroup.split("/")):
                print(
                    f"frostline-nsd: refused {kind} to {peer.describe()} in {peer.cgroup}: {why}",
                    file=sys.stderr,
                    flush=True,
                )
            raise Refused(f"a device process may not ask for {kind}", "permission")
    check_kit(req)
    uid, gid, name, home = account_of(peer)
    state = own_state(
        req.get("state"), home
    )  # a spawn that names another folder runs nothing
    if kind == "core":
        close_account_cgroups(uid, gid)
        ensure_ns(uid, gid, name, state, for_core=True)
    elif not ns_alive(uid):
        raise Refused(
            "the account's namespace is not up (frostline_launch.py up)",
            "no-namespace",
        )
    spawn = Spawn(kind, req, fds, peer)
    spawn.grouplist = os.getgrouplist(name, gid)
    device = req.get("device")
    # a team box: the supervisor of a device is a slot, counted for the member and the box under one lock before the fork (ARBITER.md)
    slot = None
    # the core may be told this stand-in is ours, so it does not look for masks in it: a unit's first process (supervise), an
    # ExecStopPost (enter), and the child of a supervisor this service started (tree). Not an app that asks for a sandbox.
    vouched = None
    if kind == "supervise":
        # before the slot: it may wait in line for one for minutes, in its unit and outside the account's namespace all the while,
        # and the core refuses the private files of every call of the account while a device process is neither masked nor vouched for
        vouched = vouch_for(uid, peer)
        reserve = req.get(
            "reserve"
        )  # the core's memory figure for the device (frostline_launch supervise --reserve)
        queue = queue_seconds(req.get("queue"))
        try:
            slot, borrowed = ARB.take_slot(
                peer,
                device if isinstance(device, str) else None,
                reserve=reserve
                if type(reserve) is int and 0 < reserve < 1 << 40
                else None,
                uncached=req.get("uncached") is True,
                queue=queue,
                waiting=queue_progress(conn, peer) if queue else None,
            )
        except BaseException:
            # refused, or its caller left the line: nobody stands in for anything
            if vouched:
                with contextlib.suppress(OSError):
                    os.unlink(vouched)
            raise
        # the device's processes are ended before a core, a user manager or a box service when memory runs out, and a borrower's first
        # (ARB.OOM_*): its trees copy the supervisor's score
        spawn.oom = str(ARB.device_oom_score(peer.uid, borrowed))
    ppid = parent_pid(peer.pid)
    parent = (
        supervisor_record(uid, ppid) if kind == "tree" and ppid is not None else None
    )
    if (
        parent is not None
    ):  # the tree's own entries are its supervisor's, never the tree request's
        spawn.grant = [
            (k, tuple(p), *(tuple(m) if isinstance(m, list) else m for m in more))
            for k, p, *more in parent.get("grant") or ()
        ]
    if kind == "tree":  # before any code of the device runs
        refuse_cloud(peer.cgroup)
        try:
            follow_resolver(starting=True)
        except OSError as e:  # it starts with the older copy, which a tick renews, or without one with the machine's own file
            print(
                f"frostline-nsd: the machine's DNS servers were not copied for a device: {e}",
                file=sys.stderr,
                flush=True,
            )
        spawn.walled_unit = wall_localhost(peer.cgroup, own=localhost == "own")
    if kind == "enter" or parent is not None:
        vouched = vouch_for(uid, peer)
    errr, errw = os.pipe2(os.O_CLOEXEC)
    try:
        pid = fork_apart() if spawn.walled_unit else os.fork()
    except Refused:  # a walled device's: nothing started, so nobody stands in for it
        if vouched:
            os.unlink(vouched)
        raise
    if pid == 0:
        status = 127
        try:
            os.close(errr)
            conn.close()
            spawn.run(uid, gid, name, home, errw)
        except BaseException as e:  # noqa: BLE001
            try:
                os.write(errw, f"{type(e).__name__}: {e}".encode()[:500])
            except OSError:
                pass
        finally:
            os._exit(status)
    os.close(errw)
    ARB.slot_child(slot, pid)
    if kind == "core":
        with open(core_file(uid), "w") as f:
            f.write(f"{pid} {start_time(pid)}")
    for fd in fds:
        os.close(fd)
    fds.clear()
    sup = None
    if kind == "supervise":
        os.makedirs(
            os.path.dirname(supervisor_file(uid, pid)), mode=0o700, exist_ok=True
        )
        sup = supervisor_file(uid, pid)
        with open(sup, "w") as f:
            f.write(json.dumps({"start": start_time(pid), "grant": spawn.grant}))
    why = os.read(errr, 1024)  # EOF when the child execs
    os.close(errr)
    try:
        if why:
            os.waitpid(pid, 0)
            raise Refused(why.decode(errors="replace"), "spawn")
        watch = os.pidfd_open(pid)
        proto.send_frame(conn, {"ok": True, "pid": pid})
        status = relay(conn, pid, watch)
        proto.send_frame(conn, status)
    finally:
        ARB.release_slot(slot)
        for gone in (vouched, sup):
            if gone:
                try:
                    os.unlink(gone)
                except OSError:
                    pass
    return None


QUEUE_SEND_S = 5.0  # a queued spawn's or a build lease's frame that cannot be sent in this long: its caller stopped reading


def queue_seconds(queue: object) -> float | None:
    """`up --queue`: the seconds a launch may wait in line for a slot (ARBITER.md "The queue"), at most QUEUE_MAX_S; None: no queue
    (absent, 0, negative, NaN, a bool or not a number)"""
    if isinstance(queue, (int, float)) and not isinstance(queue, bool) and queue > 0:
        return float(min(queue, ARB.QUEUE_MAX_S))
    return None


def queue_progress(conn: socket.socket, peer: Peer) -> Callable[[dict[str, Any]], bool]:
    """A waiting `supervise`'s view of its caller: each turn of the wait sends the ticket's progress when it changed (and every 10 s,
    which also keeps the launcher's read alive), then waits a tick for the caller to go (its process ends or it closes the
    connection). False: the caller is gone, and the ticket with it."""
    last: dict[str, Any] = {"key": None, "t": 0.0}

    def waiting(progress: dict[str, Any]) -> bool:
        key = tuple(
            progress.get(k)
            for k in ("position", "waiting", "box_held", "box_slots", "held", "slots")
        )
        now = time.monotonic()
        if key != last["key"] or now - last["t"] >= 10:
            # REV-2646 #1: a caller that stops reading must not hold this worker, and its ticket, past the bound: a frame
            # that cannot go out in QUEUE_SEND_S means the caller is gone (a launcher reads every frame at once)
            if not proto.send_within(conn, {"queued": progress}, QUEUE_SEND_S):
                return False
            last.update(key=key, t=now)
        if ARB.gone(peer, conn, ARB.QUEUE_TICK_S):
            return False
        rest = ARB.QUEUE_TICK_S - (time.monotonic() - now)
        if (
            rest > 0
        ):  # a caller that sent bytes makes the select return at once: the tick stays a tick
            time.sleep(rest)
        return True

    return waiting


def relay(conn: socket.socket, pid: int, watch: int) -> dict[str, Any]:
    """The connection is the process's handle: signals in, the exit status out; a closed connection kills it."""
    conn.setblocking(True)
    while True:
        ready, _, _ = select.select([conn, watch], [], [])
        if watch in ready:
            _, st = os.waitpid(pid, 0)
            return (
                {"signal": os.WTERMSIG(st)}
                if os.WIFSIGNALED(st)
                else {"exit": os.WEXITSTATUS(st)}
            )
        try:
            msg, _ = proto.recv_frame(conn)
        except (EOFError, OSError, proto.ProtocolError):
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
            return {"signal": int(signal.SIGKILL)}
        sig = msg.get("signal")
        if isinstance(sig, int) and sig in SIGNALS:
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                pass


FACTS_IDLE_S = 300  # a facts connection unused this long ends; the core dials again at its next question
SERVER_PID = 0  # the accept loop's pid (serve): a worker whose parent is no longer it serves no further facts request


def op_facts(
    conn: socket.socket, peer: Peer, req: dict[str, Any], fds: list[int]
) -> None:
    """What the core's admission reads of a caller in /proc, for a caller hidepid=invisible hides from its own account (a non-dumpable
    process: a core step, a supervisor). Root ruling 12-07 (#2134 B'): asked only of the asker's own processes.

    The connection is the core's facts connection (root ruling 12-07, option a): this worker answers the first request and then every
    further `facts` request on it, each one read afresh (no answer is kept, so a caller that sandboxed itself since an earlier answer
    is seen with NoNewPrivs on the next), with no fork per request. Before each further answer the asker is classified again as
    peer_of did (alive, an account process, a member on a team box); a request that is not `facts`, an asker that changed class,
    FACTS_IDLE_S without a request, a service that was stopped or restarted since (the worker outlives it) or a closed connection
    ends it. A target that is not the asker's (not-found) is one refusal and
    the connection stays. A request with `tasks` asks about several at once (facts_of_tasks)."""
    while True:
        try:
            reply: Reply = (facts_of_tasks if "tasks" in req else facts_of)(peer, req)
        except Refused as e:
            if e.code != "not-found":
                raise  # handle() sends it; the connection ends
            reply = {"ok": False, "err": str(e), "code": e.code}
        proto.send_frame(conn, reply)
        next_req = next_facts_request(conn, peer)
        if next_req is None:
            return None
        req = next_req


def next_facts_request(conn: socket.socket, peer: Peer) -> dict[str, Any] | None:
    """The next request on a facts connection, with its asker checked again; None when the connection ends quietly (closed, idle
    FACTS_IDLE_S, the asker gone, the service stopped or restarted since). Anything but a `facts` request of this protocol is refused, which ends the connection."""
    if not select.select([conn], [], [], FACTS_IDLE_S)[0]:
        return None
    signal.alarm(10)  # a request is sent at once, as the first one was
    try:
        req, _ = proto.recv_frame(conn)
    except EOFError:
        return None
    finally:
        signal.alarm(0)
    if os.getppid() != SERVER_PID:
        # the service was stopped or restarted (KillMode=process keeps its workers): the request is read and not answered, so the
        # core sees the connection end and dials the running service, or fails
        return None
    if req.get("v") != proto.PROTOCOL or req.get("op") != "facts":
        raise Refused("a facts connection takes only facts requests", "protocol")
    if not peer.alive():
        return None
    classify(peer)
    if not OPS["facts"].who(peer):
        raise Refused(f"a {peer.klass} process may not ask for facts", "permission")
    ARB.admit(peer, "facts")
    return req


FACTS_VIEW_MAX = (
    48 * 1024
)  # a mount table larger than this is refused (the reply must fit one frame): the asker refuses too
PIDFD_THREAD = (
    os.O_EXCL
)  # linux/pidfd.h: pidfd_open of any task, a thread too (Linux 6.9)


def facts_of(peer: Peer, req: dict[str, Any]) -> Reply:
    """One answer: the target task (a process or one of its threads) is pinned by its pidfs inode (pid + ino, as the asker's
    SO_PEERPIDFD or its own pidfd_open names it), read as root, and answered only when its real, effective, saved and filesystem
    uids and gids are all the asker's, and it was still that task after the reads; anything else is the same refusal, so it says
    nothing of another account's processes. With view: true the answer also has what the core's check of device threads reads of a
    thread hidepid hides from it (workspace.CheckNamespaces): its process id (tgid), its state letter, its process's start time
    (stat field 22, as the stand-in vouches name it) and its mount table."""
    import frostline_sessions as SS  # the one pidfs inode rule (supervisor liveness uses it too)

    pid, ino, view = req.get("pid"), req.get("ino"), req.get("view", False)
    gone = Refused("no such process of yours", "not-found")
    if (
        type(pid) is not int
        or type(ino) is not int
        or pid <= 0
        or ino <= 0
        or type(view) is not bool
    ):
        raise Refused("facts takes pid and ino (its pidfs inode), and view", "protocol")
    try:
        pidfd = os.pidfd_open(pid, PIDFD_THREAD)
    except OSError:
        raise gone from None
    try:
        if SS.fd_inode(pidfd) != ino:
            raise gone
        try:
            with open(f"/proc/{pid}/status") as f:
                status = dict(
                    line.rstrip("\n").split(":\t", 1) for line in f if ":\t" in line
                )
            uids = [int(x) for x in status["Uid"].split()]
            gids = [int(x) for x in status["Gid"].split()]
            cgroup, nnp = cgroup_and_nnp(pid)
            extra: Reply = {}
            if view:
                tgid = int(status["Tgid"])
                with open(f"/proc/{tgid}/stat") as f:
                    start = f.read().rsplit(") ", 1)[1].split()[19]
                with open(f"/proc/{pid}/mountinfo") as f:
                    mounts = f.read(FACTS_VIEW_MAX + 1)
                extra = {
                    "tgid": tgid,
                    "state": status["State"][:1],
                    "start": start,
                    "mountinfo": mounts,
                }
        except (OSError, KeyError, ValueError, IndexError):
            if select.select([pidfd], [], [], 0)[0]:
                raise gone from None
            raise Refused(  # alive but unreadable: not an ended task (pidfd_open already tells anyone that it lives)
                "that process could not be read", "unreadable"
            ) from None
        if uids != [peer.uid] * 4 or gids != [peer.gid] * 4:
            raise gone
        if select.select([pidfd], [], [], 0)[
            0
        ]:  # it exited during the reads: pid may have named another task
            raise gone
    finally:
        os.close(pidfd)
    if len(extra.get("mountinfo", "")) > FACTS_VIEW_MAX:
        raise Refused("the mount table is too large to answer", "too-large")
    return {
        "ok": True,
        "uids": uids,
        "gids": gids,
        "nnp": nnp,
        "cgroup": cgroup,
    } | extra


FACTS_TASKS_MAX = 64  # the tasks one request may name
FACTS_OVER_MAX = 2  # the folders it may name
FACTS_TABLE_MAX = (
    8 * 1024 * 1024
)  # the most of a mount table that is read to find the rows asked for; a longer one is refused
FACTS_TABLE_READS = 20  # how often a table that changes while it is read is read again
ODD_SPACE = re.compile(
    r"[^\S \n]|[\x1c-\x1f]"
)  # what a reader that splits at any white space may take for the end of a field: the kernel writes it as it is


def facts_of_tasks(peer: Peer, req: dict[str, Any]) -> Reply:
    """One answer about several tasks, for the core's check of the device threads hidepid hides from it: {tasks: [[PID, INO], ...],
    over: [PATH, ...]}. A device's mount table has rows for every device of the account that is up, and the check needs the few that
    lie over the folders it names, so the answer has only those (rows_over), and `over` again as the mark that they are not the whole.
    `tasks` has one answer for each task asked about, in that order: {pid, ino, gone: true} for one that is not the asker's or ended (the
    same words for both), else {pid, ino, tgid, state, start, cgroup, table}, the table as its number in `tables`. Tasks of one mount
    namespace and root share a table within this request; nothing is kept for the next. What cannot be read, and an answer too large
    for one message, refuses the whole request."""
    pairs, over = req.get("tasks"), req.get("over")
    if (
        not isinstance(pairs, list)
        or not 0 < len(pairs) <= FACTS_TASKS_MAX
        or not all(
            isinstance(p, list)
            and len(p) == 2
            and all(type(n) is int and 0 < n < 1 << 63 for n in p)
            for p in pairs
        )
    ):
        raise Refused(
            f"tasks takes 1 to {FACTS_TASKS_MAX} pairs of pid and ino", "protocol"
        )
    points = points_over(over)
    tables = Tables(points)
    try:
        seen = [task_seen(peer, pid, ino, tables) for pid, ino in pairs]
    finally:
        tables.close()
    reply: Reply = {"ok": True, "over": over, "tasks": seen, "tables": tables.rows}
    if len(json.dumps(reply, separators=(",", ":"))) > proto.MAX_FRAME:
        raise Refused("the answer is too large for one message", "too-large")
    return reply


def points_over(over: object) -> set[str]:
    """The mount points that lie over the folders a request names: each folder itself and every folder above it. They are compared with
    the rows of a mount table, never opened."""
    if (
        not isinstance(over, list)
        or not 0 < len(over) <= FACTS_OVER_MAX
        or not all(
            isinstance(p, str)
            and p.startswith("/")
            and not p.startswith("//")
            and "\0" not in p
            and len(p) <= 4096
            and os.path.normpath(p) == p
            for p in over
        )
    ):
        raise Refused(
            f"over takes 1 to {FACTS_OVER_MAX} absolute paths without . or ..",
            "protocol",
        )
    points = {"/"}
    for path in over:
        while path != "/":
            points.add(path)
            path = os.path.dirname(path)
    return points


def rows_over(table: str, points: set[str]) -> str:
    """The rows of a mount table whose mount point is one of POINTS, in the table's order. Which rows these are is the core's rule
    (workspace.relativeMountPath): a row it might read another way than the kernel wrote it (an odd space in a name, too few fields)
    stays in, so what is left out is never one it would have judged by."""
    odd = not table.isascii() or any(c in table for c in "\t\v\f\r\x1c\x1d\x1e\x1f")
    kept = []
    for row in table.split("\n"):
        fields = row.split(" ", 5)
        if len(fields) == 6 and not (odd and ODD_SPACE.search(row)):
            point = fields[4]
            if "\\" in point:
                point = re.sub(
                    r"\\(134|040|011|012)", lambda m: chr(int(m[1], 8)), point
                )
            if (point.removesuffix("/") or "/") not in points:
                continue
        elif not row:
            continue
        kept.append(row + "\n")
    return "".join(kept)


def whole_table(pid: int) -> str:
    """The mount table of task PID, all of it from one moment: the kernel hands it out in pieces and says (poll) whether a mount came or
    went since the last look, and then it is read again from its start. One that does not stand still, is longer than
    FACTS_TABLE_MAX or ends within a row is refused."""
    with open(f"/proc/{pid}/mountinfo", "rb", buffering=0) as f:
        change = select.poll()
        change.register(f, select.POLLPRI)  # and POLLERR, which is always told
        for _ in range(FACTS_TABLE_READS):
            f.seek(0)
            pieces, left = [], FACTS_TABLE_MAX + 1
            while left > 0 and (piece := f.read(min(left, 1 << 20))):
                pieces.append(piece)
                left -= len(piece)
            if left <= 0:
                raise Refused("the mount table is too large to read", "too-large")
            if not change.poll(0):
                table = b"".join(pieces).decode()
                if table and not table.endswith("\n"):
                    raise Refused("the mount table ends within a row", "unreadable")
                return table
    raise Refused("the mount table changes while it is read", "unreadable")


class Tables:
    """The mount tables of one request: each distinct one read once. A table is what the kernel makes of a mount namespace and a root,
    so both are held open while the request lasts (neither number can name another meanwhile), and a task that has moved to another by
    the time its table was read shares it with nobody."""

    def __init__(self, points: set[str]) -> None:
        self.points = points
        self.rows: list[str] = []
        self.known: dict[tuple[int, ...], int] = {}
        self.held: list[int] = []

    def close(self) -> None:
        for fd in self.held:
            os.close(fd)
        self.held = []

    def key(self, pid: int) -> tuple[int, ...]:
        ns = os.open(f"/proc/{pid}/ns/mnt", os.O_RDONLY | os.O_CLOEXEC)
        self.held.append(ns)
        root = os.open(f"/proc/{pid}/root", os.O_PATH | os.O_CLOEXEC)
        self.held.append(root)
        with open(
            f"/proc/self/fdinfo/{root}"
        ) as f:  # no stat: the root's file system may be one the account answers for
            info = dict(line.split(":", 1) for line in f if ":" in line)
        st = os.fstat(ns)
        return st.st_dev, st.st_ino, int(info["mnt_id"]), int(info["ino"])

    def of(self, pid: int) -> tuple[tuple[int, ...] | None, str | None]:
        """(what the table of task PID is known by, its rows): no rows when it is a known one, no key when it is this task's alone"""
        key = self.key(pid)
        if key in self.known:
            return key, None
        rows = rows_over(whole_table(pid), self.points)
        return (key if self.key(pid) == key else None), rows

    def number(self, key: tuple[int, ...] | None, rows: str | None) -> int:
        """the place in the answer of what `of` said, once its task is known to be the asker's"""
        if rows is None and key is not None:
            return self.known[key]
        self.rows.append(rows or "")
        if key is not None:
            self.known[key] = len(self.rows) - 1
        return len(self.rows) - 1


def task_seen(peer: Peer, pid: int, ino: int, tables: Tables) -> dict[str, Any]:
    """One task of a facts request with `tasks`, held to facts_of's rule: pinned by its pidfs inode, the asker's by all of its ids, and
    still that task after the reads. Its table enters the answer only then."""
    import frostline_sessions as SS  # the one pidfs inode rule

    gone = {"pid": pid, "ino": ino, "gone": True}
    try:
        pidfd = os.pidfd_open(pid, PIDFD_THREAD)
    except (OSError, OverflowError):
        return gone
    try:
        if SS.fd_inode(pidfd) != ino:
            return gone
        try:
            with open(f"/proc/{pid}/status") as f:
                status = dict(
                    line.rstrip("\n").split(":\t", 1) for line in f if ":\t" in line
                )
            if [int(x) for x in status["Uid"].split()] != [peer.uid] * 4 or [
                int(x) for x in status["Gid"].split()
            ] != [peer.gid] * 4:
                return gone
            tgid = int(status["Tgid"])
            with open(f"/proc/{tgid}/stat") as f:
                start = f.read().rsplit(") ", 1)[1].split()[19]
            with open(f"/proc/{pid}/cgroup") as f:
                cgroup = next(line[3:-1] for line in f if line.startswith("0::"))
            state = status["State"][:1]
            zombie = state == "Z"  # it holds no mount namespace any more
            key, rows = (None, "") if zombie else tables.of(pid)
        except (OSError, KeyError, ValueError, IndexError, StopIteration):
            if select.select([pidfd], [], [], 0)[0]:
                return gone
            raise Refused("that process could not be read", "unreadable") from None
        if select.select([pidfd], [], [], 0)[0]:
            return gone  # it exited during the reads: pid may have named another task
        return {
            "pid": pid,
            "ino": ino,
            "tgid": tgid,
            "state": state,
            "start": start,
            "cgroup": cgroup,
            "table": tables.number(key, rows),
        }
    finally:
        os.close(pidfd)


class Op:
    def __init__(
        self,
        handler: Callable[..., Reply | None],
        who: Callable[[Peer], bool],
        fds: bool = False,
    ) -> None:
        self.handler, self.who, self.fds = handler, who, fds


def _not_root(p: Peer) -> bool:
    return p.uid != 0


def op_localhost_asked(
    conn: socket.socket, peer: Peer, req: dict[str, Any], fds: list[int]
) -> Reply:
    """The ports of this machine that a device of the asker's was refused, though a program listens there: `frostline logs` names them."""
    unit = req.get("unit")
    if not isinstance(unit, str) or not re.fullmatch(
        r"ios-linux-app-[A-Za-z0-9_.@-]{1,200}\.service", unit
    ):
        raise Refused("localhost.asked takes unit, a launch unit's name", "protocol")
    walled, ports = asked_locally(peer.uid, unit)
    return {"ok": True, "walled": walled, "ports": ports}


def asked_locally(uid: int, unit: str) -> tuple[bool, list[tuple[str, int, str]]]:
    if not forwards_guarded():
        return False, []
    import frostline_forward_lease as FL
    import frostline_fwlease as FW

    try:
        return FL.LocalWall().asked(
            FW.unit_cgroup_dir(uid, unit).removeprefix(FL.CG_ROOT)
        )
    except FL.Refused:  # the table is gone until the next tick: nothing to tell
        return False, []


OPS: dict[str, Op] = {
    "hello": Op(op_hello, lambda p: True),
    "facts": Op(op_facts, lambda p: _not_root(p) and not p.device),
    "ns.up": Op(op_up, lambda p: _not_root(p) and not p.device),
    "ns.down": Op(op_down, lambda p: p.uid == 0 or not p.device),
    "ns.refresh": Op(op_refresh, lambda p: p.uid == 0 or not p.device),
    "ns.selftest": Op(op_selftest, lambda p: _not_root(p) and not p.device),
    "store.prune": Op(op_store_prune, lambda p: p.uid == 0 or not p.device),
    "mount": Op(op_mount, _not_root),
    "spawn": Op(op_spawn, _not_root, fds=True),  # the kind-specific rule is in op_spawn
    "localhost.asked": Op(op_localhost_asked, lambda p: _not_root(p) and not p.device),
}
OPS.update(
    ARB.rows(Op, lambda p: not p.device, lambda p: p.uid == 0)
)  # the arbiter's operations (team mode, slots, forward leases)
ARB.bind(sys.modules[__name__])


# ---- the server -----------------------------------------------------------------------------------------------------------------


def read_request(conn: socket.socket) -> tuple[dict[str, Any], list[int]]:
    """one request and its descriptors: as many as one message may carry, since a core restart hands on its socket and every
    stored control channel (frostline-core.service FileDescriptorStoreMax); Spawn bounds every other kind to proto.MAX_FDS"""
    return proto.recv_frame(conn, want_fds=True, max_fds=proto.SCM_MAX_FD, spawn=True)


def handle(conn: socket.socket, root_socket: bool = False) -> None:
    """One connection, in its own worker process. ROOT_SOCKET: it came in on the root socket (0600): root's operations are asked here
    and nowhere else, and nothing but root may use it."""
    fds: list[int] = []
    peer: Peer | None = None
    asked = "a request"
    try:
        try:
            peer = peer_of(conn)
            conn.settimeout(10)
            signal.alarm(
                10
            )  # a request is sent at once: ten seconds in all, however slowly it comes (the default action ends this worker)
            req, fds = read_request(conn)
            signal.alarm(0)
            conn.settimeout(None)
            if req.get("v") != proto.PROTOCOL:
                raise Refused(
                    f"protocol {req.get('v')!r} is not served (this is {proto.PROTOCOL})",
                    "protocol",
                )
            op = OPS.get(str(req.get("op")))
            if op is None:
                raise Refused(f"unknown operation {req.get('op')!r}", "protocol")
            asked = str(req["op"])
            if root_socket and peer.uid != 0:
                raise Refused("the root socket is for root", "permission")
            if req["op"] in ARB.ROOT_OPS and not root_socket:
                raise Refused(
                    f"{req['op']} is asked of the root socket ({proto.ROOT_SOCKET}), by root: sudo frostline team ...",
                    "permission",
                )
            if not op.who(peer):
                raise Refused(
                    f"a {peer.klass} process may not ask for {req['op']}", "permission"
                )
            ARB.admit(
                peer, str(req["op"])
            )  # a team box: only its members (hello and team.show excepted); root always
            if fds and not op.fds:
                raise Refused("this operation takes no descriptors")
            global ASKER
            # a walk's wait ends when this asker hangs up (walk_fork), for this request only
            ASKER = (peer, conn)
            try:
                reply = op.handler(conn, peer, req, fds)
            finally:
                ASKER = None
            if reply is not None:
                proto.send_frame(conn, reply)
        except Refused as e:
            if (
                e.code != "gone"
            ):  # a queued caller that went (or stopped reading) is sent nothing: nothing would read it
                # bounded like a place in line: after a wait, a caller's buffer may be full
                conn.settimeout(QUEUE_SEND_S)
                with contextlib.suppress(OSError):
                    proto.send_frame(
                        conn,
                        {"ok": False, "err": str(e), "code": e.code}
                        | ({"kind": e.kind} if hasattr(e, "kind") else {}),
                    )
        except (EOFError, proto.ProtocolError, TimeoutError):
            pass  # the connection: it ended, or nothing came over it
        except Exception as e:  # noqa: BLE001  (a bug in a worker never reaches the service or another caller)
            if isinstance(e, OSError) and peer and ARB.gone(peer, conn, 0):
                return  # the caller left meanwhile, and what the operation read of it with it
            # any other system error is the operation's own (a missing file, no room): taken for a lost connection, it ended a start
            # without a word to the caller or here. What failed, and on which path, is said here alone: the path may be another member's
            print(
                f"frostline-nsd: worker error in {asked}: {type(e).__name__}: {e}",
                file=sys.stderr,
                flush=True,
            )
            try:
                conn.settimeout(QUEUE_SEND_S)
                proto.send_frame(
                    conn,
                    {
                        "ok": False,
                        "err": "internal error (journalctl -u frostline-nsd)",
                        "code": "internal",
                    },
                )
            except OSError:
                pass
    finally:
        for fd in fds:
            try:
                os.close(fd)
            except OSError:
                pass


def listening_sockets(
    path: str | None, root_path: str | None
) -> list[tuple[socket.socket, bool]]:
    """(socket, is the root socket): the two sockets the unit hands over (LISTEN_FDNAMES says which is which), else two made at PATH and
    ROOT_PATH for a service started by hand."""
    if (
        os.environ.get("LISTEN_PID") == str(os.getpid())
        and os.environ.get("LISTEN_FDS", "0") != "0"
    ):
        count = int(os.environ["LISTEN_FDS"])
        names = os.environ.get("LISTEN_FDNAMES", "").split(":")
        out = [
            (
                socket.socket(fileno=3 + i),
                names[i] == "root" if i < len(names) else False,
            )
            for i in range(count)
        ]
        for var in ("LISTEN_PID", "LISTEN_FDS", "LISTEN_FDNAMES"):
            os.environ.pop(var, None)
        return out
    if path is None:
        raise Refused("not started by its socket unit and no --socket given")
    out = []
    for where, mode, is_root_socket in (
        (path, 0o666, False),
        (root_path or os.path.join(os.path.dirname(path), "root.sock"), 0o600, True),
    ):
        os.makedirs(os.path.dirname(where), mode=0o755, exist_ok=True)
        try:
            os.unlink(where)
        except OSError:
            pass
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.bind(where)
        os.chmod(where, mode)
        sock.listen(64)
        out.append((sock, is_root_socket))
    return out


TICK_S = 30  # how often the service looks after what waits on time: the forward guard, the members' ceilings (ARB.reconcile)
FORWARD_NFT = "/usr/sbin/nft"  # frostline_forward_lease.NFT
FAST_S = 2  # how often a team box checks that no member is about to reach a ceiling the box could raise (ARB.ceiling_short)


def forwards_guarded() -> bool:
    """whether this box can hold the forward guard (nftables is installed): then every tick asserts it"""
    return os.access(FORWARD_NFT, os.X_OK)


GUARD_FAILED = ""  # why the last assertion of the forward guard failed ("" while it holds); a worker reads its parent's at fork


def guard_forwards() -> None:
    """the forward guard over the device range, made or repaired whether or not a lease is live: at the service's start, before it
    answers anyone (a boot, a kit switch), and on every tick (a flush or an nftables restart), which also deletes the rules of a lease
    worker that died. When it cannot be asserted no forward is granted either: a lease asserts it under the same lock first."""
    global GUARD_FAILED
    if not forwards_guarded():
        return
    import frostline_forward_lease as FL

    try:
        FL.Firewall().guard_up()
        GUARD_FAILED = ""
    except (FL.Refused, OSError, ValueError) as e:
        GUARD_FAILED = str(e) or type(e).__name__
        print(f"frostline-nsd: forward guard: {e}", file=sys.stderr, flush=True)


CLOUD_WHY = os.path.join(
    proto.RUN_DIR, "cloud-guard.why"
)  # why the last call could not: each start and each tick is a process of its own


def refuse_cloud(starting: str | None = None) -> None:
    """No device reaches a cloud's metadata addresses (frostline_forward_lease.CloudGuard)"""
    keep_table(
        lambda FL: FL.CloudGuard().hold(starting),
        CLOUD_WHY,
        "devices are not refused the cloud's metadata addresses",
        starting,
    )


LOCAL_WHY = os.path.join(proto.RUN_DIR, "local-wall.why")


def wall_localhost(starting: str | None = None, own: bool = False) -> str:
    """A device whose launch asks for it (OWN: `up --own-localhost`) has a localhost of its own (frostline_forward_lease.LocalWall): before its
    tree starts in the cgroup `starting`, and on every tick. Asked for and not to be had, the device does not start: whoever asked does not
    trust its app. -> the launch unit of a device that is walled, "" for any other: the first word about a device stands for all its trees."""
    if starting is None:
        keep_table(
            lambda FL: FL.LocalWall().hold(),
            LOCAL_WHY,
            "a device that asked for a localhost of its own can reach this machine's local services",
            None,
        )
        return ""
    import frostline_forward_lease as FL

    try:
        if own and not forwards_guarded():
            raise FL.Refused(
                "own-localhost",
                f"{FORWARD_NFT} is missing (sudo apt install nftables)",
            )
        wall = FL.LocalWall()
        wall.hold(starting, own)
        if own:
            wall.prove(starting)
        return wall.walled(starting)
    except Exception as e:  # noqa: BLE001  (whatever it is, nobody is told that a wall is there which is not)
        has = ""
        # nobody can say: as for a device that has none
        with contextlib.suppress(Exception):
            has = FL.LocalWall().walled(starting)
        # a second tree of a walled device says nothing of it, and never starts without its walls
        if own or has:
            raise Refused(
                f"the app was not started: it was to have a localhost of its own, and this machine cannot give it one: {e}",
                "own-localhost",
            ) from e
        print(
            f"frostline-nsd: not noted whose localhost a device has: {type(e).__name__}: {e}",
            file=sys.stderr,
            flush=True,
        )
        return ""


def keep_table(
    hold: Callable[[Any], bool], why_file: str, said: str, starting: str | None
) -> None:
    """HOLD (it takes frostline_forward_lease) makes sure of an nftables table before a device's tree starts in the cgroup `starting`, and on
    every tick. When it cannot, the journal says so and why, and the device starts: a machine without nftables runs devices too.
    A start says it each time, a tick once for each reason."""
    why = last = ""
    if not forwards_guarded():
        why = (
            f"{FORWARD_NFT} is missing (sudo apt install nftables)" if starting else ""
        )
    else:
        try:
            import frostline_forward_lease as FL

            hold(FL)
        except Exception as e:  # noqa: BLE001  (whatever it is, it stops no device)
            why = f"{type(e).__name__}: {e}"
    with contextlib.suppress(OSError), open(why_file) as f:
        last = f.read()
    if why != last:
        with contextlib.suppress(OSError), open(why_file, "w") as f:
            os.fchmod(f.fileno(), 0o644)  # `frostline doctor` reads it, as the account
            f.write(why)
    if why and (starting or why != last):
        print(f"frostline-nsd: {said}: {why}", file=sys.stderr, flush=True)


def require_forward_guard() -> None:
    """a team box makes no namespace (no core, no device) while the device-range guard is not confirmed: one more try, then a
    refusal that says why, so a failed assertion at boot or on a tick, or no nft at all, leaves no member's device reachable by another
    member. A box of one account is not checked: there is no other member."""
    if not ARB.is_team_box():
        return
    if not forwards_guarded():
        raise Refused(
            f"the device-range forward guard needs nftables ({FORWARD_NFT}), which is missing: nothing starts on this team box"
            " until it is installed (sudo apt install nftables)",
            "forward-guard",
        )
    if not GUARD_FAILED:
        return
    guard_forwards()
    if GUARD_FAILED:
        raise Refused(
            f"the device-range forward guard is not in place ({GUARD_FAILED}): nothing starts on this team box until it is"
            " (journalctl -u frostline-nsd)",
            "forward-guard",
        )


def tick_due(force: bool = False, now: Callable[[], float] = time.time) -> bool:
    """whether this tick has work: a fresh start, a box that holds the forward guard, a team box (its ceilings follow what the members
    hold), a build lease, pressure samples, or a member whose team sync waits for its own jobs"""
    return (
        force
        or forwards_guarded()
        or ARB.limits_due()
        or os.path.exists(ARB.BUILD_LEASE)
        or ARB.pressure_due(now())
        or os.path.exists(ARB.TEAM_SYNC_DUE)
        or resolver_moved()
    )


def tick_work(force: bool = False, now: Callable[[], float] = time.time) -> None:
    """The tick worker's body. Reconcile and the pressure pass fail apart: a reconcile that raises on every tick must not stop the
    sampling (whose stamp would then never be touched, so every tick would fork)."""
    for name, step in (
        ("forward guard", guard_forwards),
        ("metadata addresses", refuse_cloud),
        ("resolver file", follow_resolver),
        ("devices' localhost", wall_localhost),
        ("reconcile", lambda: ARB.reconcile(force)),
        ("pressure", lambda: ARB.pressure_due(now()) and ARB.pressure_sweep(now())),
        ("team sync", lambda: ARB.team_sync_waiting(now())),
    ):
        try:
            step()
        except Exception as e:  # noqa: BLE001  (a failed tick is tried again at the next)
            print(
                f"frostline-nsd: tick: {name}: {type(e).__name__}: {e}",
                file=sys.stderr,
                flush=True,
            )


WATCHDOG_S = 10  # how often the main loop tells systemd it is alive (the unit's WatchdogSec ends a loop that stalls)


def notify(state: bytes) -> None:
    """sd_notify: a datagram to $NOTIFY_SOCKET (nothing when systemd did not give one)."""
    addr = os.environ.get("NOTIFY_SOCKET", "")
    if not addr.startswith(("/", "@")):
        return
    with (
        contextlib.suppress(OSError),
        socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_CLOEXEC) as s,
    ):
        s.sendto(state, "\0" + addr[1:] if addr[0] == "@" else addr)


def short_due() -> bool:
    """A member close to a ceiling that could be higher: the tick runs now (its worker makes every ceiling again). Reads only; a check
    that fails waits for the next tick."""
    try:
        return ARB.limits_due() and ARB.ceiling_short()
    except Exception:  # noqa: BLE001  (the tick makes them all again in at most TICK_S)
        return False


def tick(workers: dict[int, int], force: bool = False) -> None:
    """The arbiter's periodic work, in a worker of its own like every request (root's subprocess calls must not meet reap()). FORCE: the
    service has just started, so every ceiling is made again (a team box's boot unit already put them back to the shares)."""
    if not tick_due(force):
        return
    signal.pthread_sigmask(signal.SIG_BLOCK, {signal.SIGCHLD})
    try:
        try:
            pid = os.fork()
        except OSError:  # no process to spare: the next tick tries again
            return
        if pid == 0:
            signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGCHLD})
            signal.signal(signal.SIGCHLD, signal.SIG_DFL)
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
            try:
                tick_work(force)
            finally:
                os._exit(0)
        workers[pid] = 0
    finally:
        signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGCHLD})


def leave(*_signal_args: object) -> NoReturn:
    """The service is stopped or restarted, perhaps for another kit or none: one last look, so that a table no device needs any more does
    not outlive the kit that knows it. With a device up it stays."""
    signal.signal(
        signal.SIGTERM, signal.SIG_IGN
    )  # a second one would wait for the lock that this look holds
    signal.signal(signal.SIGCHLD, signal.SIG_DFL)  # nft runs as a child of this process
    refuse_cloud()
    wall_localhost()
    sys.exit(0)


def devices_opened(path: str = DEVICES_FILE) -> bool:
    """Whether the administrator lets the memory alone refuse: root's own file, writable by nobody else, that holds DEVICES_WORD."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError:
        return False
    try:
        st = os.fstat(fd)
        return (
            stat.S_ISREG(st.st_mode)
            and st.st_uid == os.geteuid()
            and not st.st_mode & 0o022
            and os.read(fd, 64).decode("ascii", "replace").strip() == DEVICES_WORD
        )
    except OSError:
        return False
    finally:
        os.close(fd)


def workers_per_uid(mem_total: int | None = None, opened: bool | None = None) -> int:
    """How many requests one account may have open on a machine of MEM_TOTAL bytes whose administrator OPENED the count (None: this one)."""
    if mem_total is None:
        mem_total = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    devices = min(CORE_DEVICES, max(FEWEST_DEVICES, mem_total // DEVICE_SHARE))
    if devices_opened() if opened is None else opened:
        devices = max(devices, min(CORE_DEVICES, mem_total // (128 << 20)))
    return WORKERS_PER_DEVICE * devices + PASSING_WORKERS


def too_many(
    workers: dict[int, int], uid: int, on_root_socket: bool, per_uid: int
) -> str | None:
    """Why one more request of UID is refused beside WORKERS (worker pid -> uid); None: it is served."""
    mine = sum(1 for u in workers.values() if u == uid)
    if mine >= per_uid:
        return (
            f"too many open requests: this account has {mine} open, the most on this machine "
            f"(a running device holds {WORKERS_PER_DEVICE}); try again in a moment, or stop a device (frostline down --device NAME)"
        )
    if len(workers) >= MAX_WORKERS and not on_root_socket:
        return "too many open requests: all accounts of this machine together have the most it serves; try again when a device has ended"
    return None


def serve(path: str | None = None, root_path: str | None = None) -> int:
    check_root_path(
        KIT
    )  # the kit this service runs from is root's, and so is every folder above it (the imports above were its)
    if os.geteuid() != 0:
        raise Refused("the namespace service runs as root")
    global SERVE_PID
    SERVE_PID = os.getpid()
    listeners = listening_sockets(path, root_path)
    workers: dict[int, int] = {}  # worker pid -> uid
    global SERVER_PID
    SERVER_PID = os.getpid()

    def reap(*_signal_args: object) -> None:
        while True:
            try:
                pid, _status = os.waitpid(-1, os.WNOHANG)
            except ChildProcessError:
                return
            if pid == 0:
                return
            workers.pop(pid, None)

    guard_forwards()  # before the first request and before reap(): nft runs as a child of this process here
    signal.signal(signal.SIGCHLD, reap)
    signal.signal(signal.SIGTERM, leave)
    print(f"frostline-nsd: serving kit {KIT}", flush=True)
    next_tick = time.monotonic()  # the first tick is at once
    next_short = next_tick + FAST_S
    next_alive = 0.0
    short_runs = 0  # checks in a row that ran the tick: a raise that keeps failing is tried less often, up to every TICK_S
    first = True
    while True:
        if (
            time.monotonic() >= next_alive
        ):  # the loop wakes at least every TICK_S (30 s), well inside WatchdogSec
            next_alive = time.monotonic() + WATCHDOG_S
            notify(b"WATCHDOG=1")
        try:
            ready = select.select(
                [s for s, _ in listeners],
                [],
                [],
                max(0.0, min(next_tick, next_short) - time.monotonic()),
            )[0]
        except InterruptedError:
            continue
        except OSError:
            time.sleep(0.1)  # a listener that is no longer one: not a busy loop
            continue
        if (
            time.monotonic() >= next_tick
        ):  # a busy service keeps its tick: it is by the clock, not by silence
            next_tick = time.monotonic() + TICK_S
            tick(workers, first)
            first = False
        elif time.monotonic() >= next_short:
            if short_due():
                tick(workers)
                short_runs += 1
            else:
                short_runs = 0
            next_short = time.monotonic() + min(
                TICK_S, FAST_S << max(0, short_runs - 1)
            )
        if not ready:
            continue
        # root's socket first: a member who keeps the shared one busy cannot keep root's operations from being served
        listener, on_root_socket = next(
            item
            for item in sorted(listeners, key=lambda it: not it[1])
            if item[0] in ready
        )
        try:
            conn, _ = listener.accept()
        except InterruptedError:
            continue
        uid = -1
        try:
            uid = struct.unpack(
                "3i",
                conn.getsockopt(socket.SOL_SOCKET, SO_PEERCRED, struct.calcsize("3i")),
            )[1]
        except OSError:
            conn.close()
            continue
        signal.pthread_sigmask(
            signal.SIG_BLOCK, {signal.SIGCHLD}
        )  # reap() changes `workers`: not while it is counted
        try:
            busy = too_many(workers, uid, on_root_socket, workers_per_uid())
        finally:
            signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGCHLD})
        if busy:
            try:
                proto.send_frame(conn, {"ok": False, "err": busy, "code": "busy"})
            except OSError:
                pass
            conn.close()
            continue
        signal.pthread_sigmask(
            signal.SIG_BLOCK, {signal.SIGCHLD}
        )  # a worker that ends at once is recorded before it is reaped
        try:
            pid = os.fork()
            if pid == 0:
                signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGCHLD})
                signal.signal(signal.SIGCHLD, signal.SIG_DFL)
                signal.signal(signal.SIGTERM, signal.SIG_DFL)
                for held, _ in listeners:
                    held.close()
                try:
                    handle(conn, on_root_socket)
                finally:
                    os._exit(0)
            workers[pid] = uid
        finally:
            signal.pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGCHLD})
        conn.close()


def main(argv: list[str]) -> int:
    try:
        if argv[:1] == ["serve"]:
            path = argv[2] if argv[1:2] == ["--socket"] and len(argv) > 2 else None
            root_path = (
                argv[4] if argv[3:4] == ["--root-socket"] and len(argv) > 4 else None
            )
            return serve(path, root_path)
        if (
            argv == ["fair-shares"]
        ):  # the installer before a kit without borrowing; the unit when the service failed
            if os.geteuid() != 0:
                raise Refused("fair-shares runs as root")
            ARB.fair_shares()
            return 0
        if argv == ["team-off"]:  # docs/install.md, Uninstall: the last member has left
            if os.geteuid() != 0:
                raise Refused("team-off runs as root")
            for left in (problems := ARB.team_off()):
                print(f"frostline-nsd: team-off: left: {left}", file=sys.stderr)
            return 1 if problems else 0
        if (
            argv == ["forward-guard"]
        ):  # the team box's boot unit: the device range refuses before any account starts
            if os.geteuid() != 0:
                raise Refused("forward-guard runs as root")
            import frostline_forward_lease as FL

            try:
                FL.Firewall().guard_up()
            except (FL.Refused, OSError, ValueError) as e:
                raise Refused(f"forward guard: {e}") from e
            return 0
        print(
            "usage: frostline_nsd.py serve [--socket PATH [--root-socket PATH]] | fair-shares | forward-guard | team-off",
            file=sys.stderr,
        )
        return 2
    except Refused as e:
        print(f"frostline-nsd: refused: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
