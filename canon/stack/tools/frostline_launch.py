#!/usr/bin/python3 -IB
"""frostline_launch.py: the no-root launcher (tenancy P2). Replaces every sudo call the device runtime made
(frostline_nsguard.py, frostline_mount.py mount/tmpfs/umount, killrun.py) and the systemd-run properties that named paths
only the device's namespace can see. No sudo, no setuid, no file capabilities: an ordinary account runs it.

One namespace per account ("the holder"): a user + mount namespace that maps only the account's own uid and gid. Inside it
the box looks like the installed layout the runtime already assumes (/var/lib/frostline is the account's real state folder,
the kit and the shared store are read-only mounts, /etc/frostline is a read-only tmpfs this file writes). Nothing inside can
create another user namespace (user.max_user_namespaces is 0 there); nested mount namespaces, which a device tree needs, work.

FIXED OPERATIONS. Nothing here mounts or runs what its arguments name:
  up      --state DIR                     make sure the holder runs (a unit of the account's own systemd manager)
  hold    --state DIR                     the holder itself (the unit's command; never run by hand). It keeps CAP_SYS_ADMIN in the
                                          namespace and serves the three mount verbs of frostline_mount.py (mount --bind -o ro VIEW
                                          TARGET, tmpfs PREFIX BYTES, umount PATH) on a socket only the account can reach; each
                                          request passes the checks the root helper made (paths under the state folder, names of the
                                          launch's own folders, owner) before anything is mounted
  core    --state DIR -- ARGS             join, drop every capability, exec THE KIT'S libexec/frostline-core ARGS
  supervise [--cwd D --stdout F --stderr F] -- ARGS
                                          the device launch's supervisor: join, keep CAP_SYS_ADMIN (ambient) for ONE program,
                                          the kit's frostline_tree.py host ARGS, whose child (`tree`) needs it to make the
                                          device's mount namespace.
  tree    -- PROGRAM ARGS                 (the supervisor's child) a private mount namespace for one device tree: hide the
                                          account's home, user manager and core socket, Landlock, drop every capability, exec
  enter   [--cwd D --stdout F --stderr F] -- PROGRAM ARGS
                                          join, drop every capability, exec PROGRAM (a kit tool run by python3, or the core)
                                          for a unit's ExecStopPost and the like
  selftest                                make a throwaway namespace (maps, no nested user namespace, tmpfs, read-only /etc-like mount)
                                          and say whether this host lets the launcher do it; the installer runs it as the account
  status | down

What makes this safe to give the AppArmor `userns` permission (see install/apparmor/frostline-launch):
- the only capability anyone gets is CAP_SYS_ADMIN inside the account's own user namespace, which can mount tmpfs and bind
  mounts there and nothing else (it cannot touch another account's files: their ids are not mapped);
- the holder's namespace refuses a nested user namespace (limit 0), so hostile device code that inherits the AppArmor label
  cannot turn it into a capable namespace of its own;
- device code has no capability at all: `tree` drops them all before it execs, and a process without CAP_SYS_ADMIN inside the
  namespace cannot join it again (setns needs it);
- every program started with a capability is the kit's own code (frostline_tree.py); every other program starts without.
Trust: the holder checks BEFORE it enters that the kit and each shared-store folder is root-owned and not writable by anyone
else (every parent too), then mounts them read-only and records them in /etc/frostline/userns.json. Inside the namespace the
owner of those files is no longer visible (uid 65534), so the runtime asks `store_trust` (a path on a recorded read-only mount),
never `st_uid == 0`.
"""

import ctypes
import errno
import json
import os
import re
import signal
import socket
import stat
import struct
import sys
import time
from pathlib import Path
from types import ModuleType
from typing import NoReturn

HERE = os.path.dirname(os.path.realpath(__file__))
KIT = os.path.dirname(os.path.dirname(HERE))  # <kit>/stack/tools/frostline_launch.py

CLONE_NEWNS, CLONE_NEWUSER = os.CLONE_NEWNS, os.CLONE_NEWUSER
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
CAP_SYS_ADMIN = 21
PR_CAPBSET_DROP, PR_CAP_AMBIENT, PR_CAP_AMBIENT_RAISE, PR_CAP_AMBIENT_CLEAR_ALL = (
    24,
    47,
    2,
    4,
)
PR_SET_NO_NEW_PRIVS, PR_SET_DUMPABLE = 38, 4
LANDLOCK_SCOPES_ABI = (
    6  # the first Landlock ABI that scopes signals and abstract unix sockets
)
MOUNT_ATTR_RDONLY, AT_RECURSIVE, AT_FDCWD = 1, 1 << 15, -100
SYS_MOUNT_SETATTR = 442
LINUX_CAPABILITY_VERSION_3 = int(
    "20080522", 16
)  # _LINUX_CAPABILITY_VERSION_3 of capget(2)/capset(2)

STATE_TARGET = "/var/lib/frostline"  # where the account's state shows inside the namespace (cache keys contain this path)
ETC = "/etc/frostline"
RECORD = ETC + "/userns.json"
STORE_POINTER = (
    ETC + "/store"
)  # root's, written by install.sh: the shared store's root, one line
WRAPPER = "/usr/local/bin/frostline"  # the front the runtime's own steps call to reach the core (/etc/frostline/wrapper)
ADMIN_FILES = (
    "run",
    "frame-step",
    "ksm",
)  # root's settings copied (when root-owned and 0644-or-tighter) into the namespace
HEX64 = re.compile(r"[0-9a-f]{64}")
STORE_FIXED = (
    "cache/runtimes",
    "derived",
)  # store folders mounted at the same path under the state root
STORE_FILES = (
    "machine.json",
)  # and the files: the machine's binding of this kit to its runtime (one per machine, rebuilt by the installer)
STORE_KEYED = (
    "protected/views",
    "protected/dyld",
)  # their children (64 hex) are mounted one by one
UNIT = "frostline-ns"
# What nothing inside the account's namespace may create: a nested user namespace (every other kind is then reachable only through
# one that has capabilities) and the kinds a device never needs. Mount namespaces stay: a device tree makes one, and the IPC one the
# tree makes for itself (CLONE_NEWIPC in op_tree, with the capability it holds only until it drops them: a device has none).
NO_NESTING = ("user", "net", "uts", "cgroup", "time", "pid")
HIDE_STATE = ("dispatch", "view", "control-socket", "core-io")


class Refused(Exception):
    pass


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


def _err(what: str) -> Refused:
    e = ctypes.get_errno()
    return Refused(f"{what}: {os.strerror(e)}")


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


# ---- trust, checked before the namespace is entered (root's files cannot be told from anyone's inside it) -------------------


def check_root_path(path: str, owners: tuple[int, ...] = (0,)) -> str:
    """path is canonical (no link components), and it and every parent are directories (the last one may be a file) owned by
    one of owners (root) and not writable by group or other. A sticky or setgid bit does not excuse a writable folder."""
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
    existing folder it owns or can write)."""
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
    by anyone, through it. Refused unless mountinfo says exactly that. `own` is the account's own published layers (its views and dyld
    caches, `<root>.a/<uid>`, never another account's): `<root>.d/<uid>.own`."""
    view = f"{root}.d/{uid}" + (".own" if own else "")
    rows = mountinfo_rows() if rows is None else rows
    want = expected_root(f"{root}.a/{uid}" if own else root, rows)
    for point, mroot, options, _ in rows:
        if point == view:
            if "ro" in options and "idmapped" in options and mroot == want:
                return check_root_parent(view)
    raise Refused(
        f"{view} is not a read-only idmapped mount of {root} (installer: frostline_store.py attach --account NAME)"
    )


def check_root_parent(view: str) -> str:
    check_root_path(
        os.path.dirname(view)
    )  # the folder that holds the account's mount points: root's, closed to everyone else
    return view


def admin_files() -> dict[str, str]:
    """{name: text} of root's settings files that are root-owned, 0644 or tighter, regular, small (host side, before entering)."""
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
            with open(p) as f:
                out[name] = f.read()
        except (OSError, Refused):
            continue
    return out


# ---- namespace plumbing ---------------------------------------------------------------------------------------------------


def runtime_dir(uid: int) -> str:
    d = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{uid}"
    return d


def pid_file(uid: int) -> str:
    return os.path.join(runtime_dir(uid), "frostline-ns", "ns.pid")


def write_maps(uid: int, gid: int) -> None:
    for name, text in (
        ("setgroups", "deny"),
        ("uid_map", f"{uid} {uid} 1\n"),
        ("gid_map", f"{gid} {gid} 1\n"),
    ):
        with open("/proc/self/" + name, "w") as f:
            f.write(text)


def make_dirs(path: str, mode: int = 0o755) -> None:
    os.makedirs(path, mode=mode, exist_ok=True)


class Layout:
    """Where things go inside the namespace (the real ones; tests use folders of their own)."""

    def __init__(self, state_target: str = STATE_TARGET, etc: str = ETC) -> None:
        self.state_target = state_target
        self.etc = etc
        self.record = os.path.join(etc, "userns.json")


def build_namespace(
    state: str,
    kit: str,
    uid: int,
    gid: int,
    name: str,
    layout: Layout | None = None,
    store: str | None = None,
    admin: dict[str, str] | None = None,
    parts: list[tuple[str, str]] | None = None,
    nested: bool = True,
    wrapper: str = WRAPPER,
) -> dict[str, object]:
    """Run in the holder process: create the namespaces and everything inside them. Returns the record written."""
    lay = layout or Layout()
    state_real = state
    try:
        os.unshare(CLONE_NEWUSER | CLONE_NEWNS)
    except OSError as e:
        raise Refused(
            f"cannot create the namespace: {e.strerror} (is the launcher's AppArmor profile installed?)"
        ) from e
    write_maps(uid, gid)
    if nested:  # no nested user namespace from inside (the holder has the full set right now; nothing later does)
        for kind in NO_NESTING:
            try:
                with open(f"/proc/sys/user/max_{kind}_namespaces", "w") as f:
                    f.write("0")
            except (
                FileNotFoundError
            ):  # a kernel without that kind (time namespaces: 5.6)
                continue
    mount("none", "/", None, MS_REC | MS_SLAVE)
    mount("none", "/", None, MS_REC | MS_SHARED)
    trusted = []
    if not os.path.isdir(lay.state_target):
        raise Refused(
            f"{lay.state_target} does not exist: the installer makes it (it is only a mount point)"
        )
    mount(state_real, lay.state_target, None, MS_BIND | MS_REC)
    for rel, src in parts or []:
        dst = os.path.join(lay.state_target, rel)
        if os.path.isfile(
            src
        ):  # a single file: its stub is made in the account's own state folder first (below, real path)
            mount(src, dst, None, MS_BIND)
            mount(
                None, dst, None, MS_BIND | MS_REMOUNT | MS_RDONLY | MS_NOSUID | MS_NODEV
            )
            trusted.append(dst)
            continue
        os.makedirs(dst, mode=0o700, exist_ok=True)
        mount(src, dst, None, MS_BIND | MS_REC)
        set_ro_recursive(dst)
        trusted.append(dst)
    mount(kit, kit, None, MS_BIND | MS_REC)
    set_ro_recursive(kit)
    trusted.append(kit)
    if not os.path.isdir(lay.etc):
        raise Refused(f"{lay.etc} does not exist: the installer makes it")
    mount(
        "frostline-etc",
        lay.etc,
        "tmpfs",
        MS_NOSUID | MS_NODEV | MS_NOEXEC,
        "size=1m,mode=0755",
    )
    trusted.append(lay.etc)
    files = {
        "state": lay.state_target + "\n",
        "home": kit + "\n",
        "user": name + "\n",
        "wrapper": wrapper + "\n",
    }
    files.update(admin or {})
    record = {
        "version": 1,
        "uid": uid,
        "gid": gid,
        "state": lay.state_target,
        "real_state": state_real,
        "kit": kit,
        "trusted": sorted(trusted),
        "store": store,
        "pid": os.getpid(),
    }
    files["userns.json"] = json.dumps(record, sort_keys=True) + "\n"
    for fname, text in files.items():
        p = os.path.join(lay.etc, fname)
        with open(p, "w") as f:
            f.write(text)
        os.chmod(p, 0o644)
    mount(
        lay.etc,
        lay.etc,
        None,
        MS_BIND | MS_REMOUNT | MS_RDONLY | MS_NOSUID | MS_NODEV | MS_NOEXEC,
    )
    return record


# ---- joining --------------------------------------------------------------------------------------------------------------


def holder_pid(uid: int) -> int | None:
    try:
        with open(pid_file(uid)) as f:
            pid = int(f.read().split()[0])
        if os.readlink(f"/proc/{pid}/ns/user") == os.readlink("/proc/self/ns/user"):
            return None  # we are in it already
        st = os.stat(f"/proc/{pid}")
        if st.st_uid != uid:
            return None
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            words = f.read().split(b"\0")
        if b"hold" not in words or not any(
            w.endswith(b"frostline_launch.py") for w in words
        ):
            return None  # a reused pid
        return pid
    except (OSError, ValueError):
        return None


def holder_kit(uid: int) -> str | None:
    """The kit the holder was made for (its pid file: `PID KIT`)."""
    try:
        with open(pid_file(uid)) as f:
            return f.read().split(maxsplit=1)[1].strip()
    except (OSError, IndexError):
        return None


def inside_namespace(record: str = RECORD) -> bool:
    """True inside a holder's namespace: its read-only /etc/frostline holds the record the holder wrote (a folder only root can
    write on the host, so no account can fake it outside)."""
    try:
        with open(record) as f:
            return json.load(f).get("uid") == os.getuid()
    except (OSError, ValueError, AttributeError):
        return False


def join(uid: int) -> None:
    """setns into the holder (user, then mount). Needs the holder; being in it already is fine."""
    if inside_namespace():
        return
    pid = holder_pid(uid)
    if pid is None:
        raise Refused("no namespace holder is running (frostline_launch.py up)")
    ufd = os.open(f"/proc/{pid}/ns/user", os.O_RDONLY)
    mfd = os.open(f"/proc/{pid}/ns/mnt", os.O_RDONLY)
    try:
        cwd = os.getcwd()
    except OSError:
        cwd = "/"
    try:
        os.setns(ufd, CLONE_NEWUSER)
        os.setns(mfd, CLONE_NEWNS)
    except OSError as e:
        raise Refused(f"cannot join the namespace: {e.strerror}") from e
    finally:
        os.close(ufd)
        os.close(mfd)
    try:
        with open(RECORD) as f:
            same = json.load(f).get("pid") == pid
    except (OSError, ValueError, AttributeError):
        same = False
    if (
        not same
    ):  # the pid file named a process that is not the holder of this namespace
        raise Refused("the namespace joined is not the holder's")
    try:
        os.chdir(cwd)
    except OSError:
        os.chdir("/")


class CapHdr(ctypes.Structure):
    _fields_ = [("version", ctypes.c_uint32), ("pid", ctypes.c_int)]


class CapData(ctypes.Structure):
    _fields_ = [
        ("effective", ctypes.c_uint32),
        ("permitted", ctypes.c_uint32),
        ("inheritable", ctypes.c_uint32),
    ]


def _capset(
    effective: tuple[int, ...], permitted: tuple[int, ...], inheritable: tuple[int, ...]
) -> None:
    hdr, data = CapHdr(LINUX_CAPABILITY_VERSION_3, 0), (CapData * 2)()
    for cap in effective:
        data[cap // 32].effective |= 1 << (cap % 32)
    for cap in permitted:
        data[cap // 32].permitted |= 1 << (cap % 32)
    for cap in inheritable:
        data[cap // 32].inheritable |= 1 << (cap % 32)
    if _libc.capset(ctypes.byref(hdr), data):
        raise _err("capset")


def drop_all_caps(bounding: bool = True) -> None:
    """Clear ambient, effective, permitted and inheritable; with `bounding`, the bounding set too (it needs CAP_SETPCAP, which the
    supervisor's child does not hold: there no_new_privs, set right after, keeps a file capability from adding any back)."""
    _libc.prctl(PR_CAP_AMBIENT, PR_CAP_AMBIENT_CLEAR_ALL, 0, 0, 0)
    if bounding:
        for cap in range(64):
            if (
                _libc.prctl(PR_CAPBSET_DROP, cap, 0, 0, 0) != 0
                and ctypes.get_errno() != errno.EINVAL
            ):
                raise _err(f"PR_CAPBSET_DROP {cap}")
    _capset((), (), ())


def keep_sys_admin_ambient() -> None:
    """Only CAP_SYS_ADMIN, only ambient (it survives exec of a non-root uid), no other capability in any set."""
    for cap in range(64):
        if (
            cap != CAP_SYS_ADMIN
            and _libc.prctl(PR_CAPBSET_DROP, cap, 0, 0, 0) != 0
            and ctypes.get_errno() != errno.EINVAL
        ):
            raise _err(f"PR_CAPBSET_DROP {cap}")
    _capset((CAP_SYS_ADMIN,), (CAP_SYS_ADMIN,), (CAP_SYS_ADMIN,))
    if _libc.prctl(PR_CAP_AMBIENT, PR_CAP_AMBIENT_RAISE, CAP_SYS_ADMIN, 0, 0):
        raise _err("PR_CAP_AMBIENT_RAISE")


def cap_sets() -> dict[str, int]:
    out = {}
    with open("/proc/self/status") as f:
        for line in f:
            if line.startswith("Cap"):
                k, v = line.split(":")
                out[k] = int(v, 16)
    return out


# ---- the holder -----------------------------------------------------------------------------------------------------------


def me() -> tuple[int, int, str]:
    import pwd

    uid, gid = os.getuid(), os.getgid()
    if uid == 0:
        raise Refused("run as the account that owns the devices, not as root")
    try:
        name = pwd.getpwuid(uid).pw_name
    except KeyError:
        name = str(uid)
    return uid, gid, name


def hold(
    state_arg: str, owners: tuple[int, ...] = (0,), wrapper: str = WRAPPER
) -> None:
    uid, gid, name = me()
    state = account_state(state_arg, uid)
    kit = check_root_path(KIT, owners)
    root = store_root()
    parts = (
        store_parts(store_view(root, uid), store_view(root, uid, own=True))
        if root
        else []
    )
    # the mount points inside the account's own state: a folder, or an empty file for a file
    for rel, src in parts:
        dst = os.path.join(state, rel)
        if (
            os.path.realpath(dst) != dst
        ):  # a link planted in the state: the store would be mounted where it points
            raise Refused(f"{dst} is a link or has a link in its path")
        if os.path.isfile(src):
            if os.path.lexists(dst) and not os.path.isfile(dst):
                raise Refused(f"{dst} is in the way of the store file")
            open(dst, "a").close()
        else:
            os.makedirs(dst, mode=0o700, exist_ok=True)
    admin = admin_files()
    pid_dir = os.path.dirname(pid_file(uid))
    os.makedirs(pid_dir, mode=0o700, exist_ok=True)
    record = build_namespace(
        state,
        kit,
        uid,
        gid,
        name,
        store=root,
        admin=admin,
        parts=parts,
        wrapper=wrapper,
    )
    tmp = f"{pid_file(uid)}.{os.getpid()}"
    with open(tmp, "w") as f:
        f.write(f"{os.getpid()} {KIT}\n")
    os.rename(tmp, pid_file(uid))
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    signal.signal(signal.SIGHUP, lambda *_: sys.exit(0))
    print(
        f"frostline-ns: holding, pid {os.getpid()}, state {record['real_state']}, {len(parts)} store folders",
        flush=True,
    )
    serve_mounts(uid, gid, str(record["state"]))


def up(state_arg: str, wait: float = 15.0, wrapper: str = WRAPPER) -> int:
    uid, _, _ = me()
    if inside_namespace():
        return 0
    import fcntl

    os.makedirs(os.path.dirname(pid_file(uid)), mode=0o700, exist_ok=True)
    with open(os.path.join(os.path.dirname(pid_file(uid)), "up.lock"), "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)  # two callers must not both start a holder
        return _up_locked(uid, state_arg, wait, wrapper)


def _up_locked(uid: int, state_arg: str, wait: float, wrapper: str) -> int:
    if holder_pid(uid) is not None:
        if holder_kit(uid) == KIT:
            return 0
        down()  # a holder made for another kit: this kit's files are not mounted there as trusted
    import subprocess

    account_state(state_arg, uid)
    subprocess.run(
        ["/usr/bin/loginctl", "enable-linger", str(uid)],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    try:
        os.unlink(pid_file(uid))
    except OSError:
        pass
    q = subprocess.run(
        [
            "/usr/bin/systemd-run",
            "--user",
            "--quiet",
            "--collect",
            "--unit=" + UNIT,
            "--service-type=exec",
            "--expand-environment=no",
            "--property=TasksMax=16",
            os.path.join(HERE, "frostline_launch.py"),
            "hold",
            "--state",
            state_arg,
        ]
        + (["--wrapper", wrapper] if wrapper != WRAPPER else []),
        capture_output=True,
        text=True,
        timeout=30,
    )
    if q.returncode:
        raise Refused(
            f"could not start the namespace unit: {(q.stderr or q.stdout).strip()[-300:]}"
        )
    end = time.time() + wait
    while time.time() < end:
        if holder_pid(uid) is not None:
            return 0
        time.sleep(0.05)
    raise Refused(f"the namespace did not come up (systemctl --user status {UNIT})")


def down() -> int:
    uid, _, _ = me()
    import subprocess

    subprocess.run(
        ["/usr/bin/systemctl", "--user", "stop", UNIT + ".service"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
        timeout=30,
    )
    try:
        os.unlink(pid_file(uid))
    except OSError:
        pass
    return 0


# ---- the mount verbs (the only thing the holder does after it is set up) ----------------------------------------------------

BROKER_VERBS = ("mount", "tmpfs", "umount")
BROKER_LIMIT = 1 << 14


def broker_path(uid: int) -> str:
    return os.path.join(runtime_dir(uid), "frostline-ns", "mount.sock")


def serve_mounts(uid: int, gid: int, state: str, once: bool = False) -> None:
    """Serve frostline_mount.mount_verb to this account's processes. The holder has the namespace's full capability set; nobody
    else in it keeps one. Device trees cannot reach the socket (their mount namespace hides the runtime folder)."""
    sys.path.insert(0, HERE)
    import frostline_mount

    frostline_mount.IN_HOLDER = True
    path = broker_path(uid)
    try:
        os.unlink(path)
    except OSError:
        pass
    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    old = os.umask(0o177)
    try:
        srv.bind(path)
    finally:
        os.umask(old)
    srv.listen(16)
    while True:
        conn, _ = srv.accept()
        with conn:
            conn.settimeout(10)
            try:
                reply = answer(conn, uid, gid, state, frostline_mount)
            except (OSError, ValueError) as e:
                reply = {"rc": 2, "err": f"frostline-ns: {e}"}
            try:
                conn.sendall(json.dumps(reply).encode())
            except OSError:
                pass
        if once:
            return


def answer(
    conn: socket.socket, uid: int, gid: int, state: str, frostline_mount: ModuleType
) -> dict[str, object]:
    import contextlib
    import io

    cred = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    _, peer_uid, _ = struct.unpack("3i", cred)
    if peer_uid != uid:
        return {"rc": 2, "err": "frostline-ns: not your namespace"}
    data = conn.recv(BROKER_LIMIT)
    req = json.loads(data.decode())
    argv = req.get("argv") if isinstance(req, dict) else None
    if (
        not isinstance(argv, list)
        or not argv
        or argv[0] not in BROKER_VERBS
        or len(argv) > 8
        or not all(isinstance(a, str) and "\0" not in a for a in argv)
    ):
        return {"rc": 2, "err": "frostline-ns: unsupported request"}
    err = io.StringIO()
    with contextlib.redirect_stderr(err):
        try:
            rc = frostline_mount.mount_verb(argv, Path(state), uid, gid)
        except SystemExit as stop:
            rc = stop.code if isinstance(stop.code, int) else 2
    return {"rc": int(rc or 0), "err": err.getvalue()[-2000:]}


def mount_request(
    argv: list[str], uid: int | None = None, timeout: float = 20
) -> tuple[int, str]:
    """The client: ask the account's holder for one mount verb. -> (rc, stderr text). A plain function: it needs no capability,
    so any process of the account inside or outside the namespace may call it."""
    uid = os.getuid() if uid is None else uid
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as c:
        c.settimeout(timeout)
        try:
            c.connect(broker_path(uid))
            c.sendall(json.dumps({"argv": list(argv)}).encode())
            c.shutdown(socket.SHUT_WR)
            data = b""
            while True:
                chunk = c.recv(65536)
                if not chunk:
                    break
                data += chunk
        except OSError as e:
            return 2, f"frostline-ns: no namespace holder to ask ({e})"
    reply = json.loads(data.decode())
    return int(reply["rc"]), str(reply.get("err", ""))


def mount_client(argv: list[str]) -> int:
    """frostline_mount.py's entry inside a launcher namespace (no sudo there): the same three verbs, asked of the holder."""
    if argv[:1] not in (["mount"], ["tmpfs"], ["umount"]):
        print(
            f"frostline_mount: refused: unsupported arguments {argv!r}", file=sys.stderr
        )
        return 2
    code, err = mount_request(argv)
    if err:
        sys.stderr.write(err if err.endswith("\n") else err + "\n")
    return code


# ---- redirects ------------------------------------------------------------------------------------------------------------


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


def parse_opts(
    args: list[str], allowed: tuple[str, ...]
) -> tuple[dict[str, str], list[str]]:
    """--name VALUE pairs up to `--`; returns (opts, rest). Refuses anything not named in allowed."""
    opts, i = {}, 0
    while i < len(args) and args[i] != "--":
        a = args[i]
        if not a.startswith("--") or a[2:] not in allowed or i + 1 >= len(args):
            raise Refused(f"usage: unexpected option {a}")
        opts[a[2:]] = args[i + 1]
        i += 2
    if i >= len(args) or args[i] != "--":
        raise Refused("usage: expected -- PROGRAM after the options")
    return opts, args[i + 1 :]


def abs_opt(opts: dict[str, str], name: str) -> str | None:
    v = opts.get(name)
    if v is not None and (not v.startswith("/") or "\0" in v):
        raise Refused(f"--{name} must be an absolute path")
    return v


# ---- programs that may run (all of them are the kit's own, or the system python running a kit file) --------------------------


def kit_tool(path: str) -> str:
    """The kit's own file (a resolved path under <kit>/stack/tools) or refused."""
    real = os.path.realpath(path)
    tools = os.path.join(KIT, "stack", "tools") + "/"
    if not real.startswith(tools) or not real.endswith(".py"):
        raise Refused(f"{path} is not a kit tool")
    return real


def allowed_program(prog: list[str]) -> list[str]:
    """-> argv. python3 [-B] [-I] <kit tool> ARGS, or the kit's libexec/frostline-core."""
    if prog and prog[0] == "/usr/bin/python3":
        i = 1
        while i < len(prog) and prog[i] in ("-B", "-I", "-S"):
            i += 1
        if i >= len(prog):
            raise Refused("no script after python3")
        return ["/usr/bin/python3"] + prog[1:i] + [kit_tool(prog[i])] + prog[i + 1 :]
    raise Refused("program not allowed: %s" % (prog[0] if prog else ""))


def exec_with(argv: list[str], env: dict[str, str] | None = None) -> NoReturn:
    """Exec argv with the given environment (default: ours) minus what changes how the next program loads code: LD_* (the dynamic
    loader) and PYTHON* (the interpreter; the shebang's -I covers the script itself, not the programs it execs)."""
    source = os.environ if env is None else env
    clean = {k: v for k, v in source.items() if not k.startswith(("LD_", "PYTHON"))}
    os.execve(argv[0], argv, clean)


# ---- the operations --------------------------------------------------------------------------------------------------------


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


def hide_state_and_home(home: str, real_state: str) -> None:
    """Run by the supervisor, in a namespace of its own, before the device tree's namespace is made from it: the core's private
    staging is masked at both paths of the state, and the home folder is hidden. When the state lives under the home folder its
    second path is made INSIDE the hidden home (a tmpfs the masks are mounted on), so every mount covering it is part of the
    mask's own chain; the core's check of a device process reads exactly that."""
    mask(os.path.join(STATE_TARGET, "core-io"))
    if not (real_state + "/").startswith(home.rstrip("/") + "/"):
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


def op_core(args: list[str]) -> NoReturn:
    """The user's core (frostline-core.service): exec in place (the socket-activation pid and fds survive), inside the namespace,
    with no capability and NOT no_new_privs (the core refuses callers that have it, and its Python steps call it back)."""
    uid, _, _ = me()
    opts, rest = parse_opts(args, ("state",))
    if "state" not in opts:
        raise Refused("core needs --state DIR")
    origin = os.readlink(
        "/proc/self/ns/mnt"
    )  # the host mount namespace, for the core's admission of clients outside the holder
    up(opts["state"])
    join(uid)
    drop_all_caps()
    env = dict(os.environ)
    env.update(
        FROSTLINE_ORIGIN_MNT_NS=origin, FROSTLINE_HOME=KIT, FROSTLINE_STATE=STATE_TARGET
    )
    exec_with([os.path.join(KIT, "libexec", "frostline-core")] + rest, env)


def op_supervise(args: list[str]) -> NoReturn:
    uid, _, _ = me()
    opts, rest = parse_opts(args, ("cwd", "stdout", "stderr"))
    join(uid)
    apply_redirects(
        abs_opt(opts, "cwd"), abs_opt(opts, "stdout"), abs_opt(opts, "stderr")
    )
    tree = kit_tool(os.path.join(HERE, "frostline_tree.py"))
    env = dict(os.environ)
    env["FROSTLINE_LAUNCH_SUPERVISOR"] = "1"
    # The supervisor lives in the device's cgroup, so it gets a mount namespace of its own that hides the core's private staging
    # and the home folder (the core refuses private caller I/O while any process of a device unit could read the staging).
    os.unshare(CLONE_NEWNS)
    mount("none", "/", None, MS_REC | MS_SLAVE)
    with open(RECORD) as f:
        real_state = json.load(f)["real_state"]
    import pwd

    hide_state_and_home(os.path.realpath(pwd.getpwuid(uid).pw_dir), real_state)
    keep_sys_admin_ambient()
    exec_with(["/usr/bin/python3", "-B", tree, "host"] + rest, env)


def op_enter(args: list[str]) -> NoReturn:
    uid, _, _ = me()
    opts, rest = parse_opts(args, ("cwd", "stdout", "stderr"))
    argv = allowed_program(rest)
    join(uid)
    apply_redirects(
        abs_opt(opts, "cwd"), abs_opt(opts, "stdout"), abs_opt(opts, "stderr")
    )
    drop_all_caps()
    exec_with(argv)


# The device keeps the account's supplementary groups (a user namespace cannot drop them), so the sockets and device folders those
# groups open are covered: an account in `docker` or `input` does not hand them to an app.
GROUP_SOCKETS = (("/run", ("docker.sock",)),)
GROUP_DIRS = (
    ("/dev", ("input",)),
    (
        "/run",
        ("containerd",),
    ),  # a daemon that restarts makes its socket again: where the folder is the daemon's own, cover the folder
    ("/run", ("libvirt",)),
    ("/run", ("podman",)),
    ("/var/snap/lxd/common", ("lxd",)),
    ("/var/lib", ("lxd",)),
    ("/var/lib", ("incus",)),
)
INACCESSIBLE_SOCK = "/run/systemd/inaccessible/sock"


def hide_group_access(ng: ModuleType) -> list[str]:
    """Cover the group-opened sockets and folders that exist (a missing one is nothing to cover). -> what was covered."""
    covered = []
    for kind, targets in (("sock", GROUP_SOCKETS), ("dir", GROUP_DIRS)):
        for base, parts in targets:
            fd = ng.open_target(base, parts, None, kind == "dir")
            if fd is None:
                continue
            try:
                target = f"/proc/self/fd/{fd}"
                if kind == "dir":
                    mount(
                        "frostline-nsguard",
                        target,
                        "tmpfs",
                        MS_RDONLY | MS_NOSUID | MS_NODEV | MS_NOEXEC,
                        "size=4k,nr_inodes=2,mode=0555",
                    )
                else:
                    mount(INACCESSIBLE_SOCK, target, None, MS_BIND)
                covered.append(os.path.join(base, *parts))
            finally:
                os.close(fd)
    return covered


def mount_private_ptys() -> None:
    """The device gets a devpts and a mqueue of its own: the account's terminals (its shell's pty slaves, 0620 and its own) and its
    POSIX message queues (the old IPC namespace's `/dev/mqueue`) are not in it."""
    if os.path.isdir("/dev/mqueue"):
        mount("mqueue", "/dev/mqueue", "mqueue", MS_NOSUID | MS_NODEV | MS_NOEXEC)
    mount(
        "devpts",
        "/dev/pts",
        "devpts",
        MS_NOSUID | MS_NOEXEC,
        "newinstance,ptmxmode=0666,mode=0620",
    )
    if os.path.exists("/dev/ptmx") and not os.path.islink("/dev/ptmx"):
        mount("/dev/pts/ptmx", "/dev/ptmx", None, MS_BIND)


def op_tree(args: list[str]) -> NoReturn:
    """Runs in the supervisor's child, with CAP_SYS_ADMIN as an ambient capability and inside the namespace."""
    if args[:1] != ["--"] or len(args) < 2:
        raise Refused("usage: tree -- PROGRAM ARGS")
    prog = args[1:]
    if prog[0] not in ("/usr/bin/python3", "/usr/bin/env"):
        raise Refused(f"program not allowed: {prog[0]}")
    if not inside_namespace() or not cap_sets().get("CapEff", 0) >> CAP_SYS_ADMIN & 1:
        raise Refused(
            "tree runs only below the supervisor, inside the namespace with CAP_SYS_ADMIN"
        )
    sys.path.insert(0, HERE)
    import pwd

    import frostline_nsguard as ng  # the same hiding, Landlock and drop the sudo helper did

    uid, gid, _ = me()
    home = os.path.realpath(pwd.getpwuid(uid).pw_dir)
    lc = ng.libc()
    abi = ng.landlock_abi(lc)
    if abi < LANDLOCK_SCOPES_ABI:
        # An account's device must not be able to signal its other processes or reach its abstract unix sockets (the desktop
        # session's X server, the browser, an agent): Landlock scopes both from ABI 6 (Linux 6.12).
        raise Refused(
            f"Landlock ABI {abi} cannot scope signals and abstract sockets: a device needs Linux 6.12 or newer"
        )
    cwd = os.getcwd()
    for (
        name
    ) in ng.MANDATORY_STATE_HIDES:  # made now so a tree never starts without them
        try:
            os.mkdir(os.path.join(STATE_TARGET, name), 0o700)
        except FileExistsError:
            pass
    os.unshare(
        os.CLONE_NEWIPC
    )  # SysV shared memory and queues of the account's session (X, a browser) are not the device's
    hidden = ng.hide(lc, uid, home, STATE_TARGET, personal=True)
    hide_group_access(ng)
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
    # a refusal when a hide that must be there is not (the supervisor made the home and core-io ones before this namespace existed)
    homed = home == "/" or any(point == home for point, _, _, _ in mountinfo_rows())
    required = {
        f"/run/user/{uid}",
        STATE_TARGET + "/view",
        STATE_TARGET + "/control-socket",
    }
    if required - set(hidden) or not homed:
        raise Refused(
            f"the tree's hides are incomplete: {sorted(required - set(hidden))} home hidden: {homed}"
        )
    # no cgroup file is writable in a device tree: it could not move itself out of its unit's cgroup (where the core's admission and the
    # device-process checks look for it) or make cgroups of its own
    set_ro_recursive("/sys/fs/cgroup")
    ng.isolate(lc, abi, abstract_sockets=True)
    drop_all_caps(bounding=False)
    ng.check_errno(lc.prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0), "no_new_privs")
    if any(cap_sets()[k] for k in ("CapInh", "CapPrm", "CapEff", "CapAmb")):
        raise Refused("capabilities left after the drop")
    try:
        os.chdir(cwd)
    except OSError:
        os.chdir("/")
    env = {
        "PATH": "/usr/bin:/bin",
        "LANG": "C",
        "FROSTLINE_NSGUARD": "1",
        "FROSTLINE_NSGUARD_HIDDEN": ":".join(hidden),
    }
    exec_with(prog, env)


def op_selftest() -> int:
    """Can this account make its namespace here? Everything happens in a private namespace of this process; nothing is left."""
    import tempfile

    uid, gid, _ = me()
    with tempfile.TemporaryDirectory(
        prefix="frostline-selftest-",
        dir=runtime_dir(uid) if os.path.isdir(runtime_dir(uid)) else None,
    ) as d:
        os.unshare(CLONE_NEWUSER | CLONE_NEWNS)
        write_maps(uid, gid)
        with open("/proc/sys/user/max_user_namespaces", "w") as f:
            f.write("0")
        mount("none", "/", None, MS_REC | MS_SLAVE)
        mount("frostline-selftest", d, "tmpfs", MS_NOSUID | MS_NODEV, "size=64k")
        try:
            os.unshare(CLONE_NEWUSER)
        except OSError as e:
            if e.errno != errno.ENOSPC:
                raise Refused(
                    f"nested user namespace gave {e.strerror}, not ENOSPC"
                ) from e
        else:
            raise Refused("a nested user namespace is still allowed")
        _libc.umount2(d.encode(), 2)  # MNT_DETACH: the directory can go
    print(json.dumps({"ok": True, "uid": uid}))
    return 0


def op_status() -> int:
    uid, _, _ = me()
    pid = holder_pid(uid)
    print(json.dumps({"holder_pid": pid, "inside": inside_namespace()}))
    return 0 if pid or inside_namespace() else 1


def main(argv: list[str]) -> int:
    try:
        if not argv:
            print(__doc__.split("\n\n")[0], file=sys.stderr)
            return 2
        op, args = argv[0], argv[1:]
        if op == "hold":
            opts, _ = parse_opts(args + ["--"], ("state", "wrapper"))
            hold(opts["state"], wrapper=abs_opt(opts, "wrapper") or WRAPPER)
        elif op == "up":
            opts, _ = parse_opts(args + ["--"], ("state", "wrapper"))
            return up(opts["state"], wrapper=abs_opt(opts, "wrapper") or WRAPPER)
        elif op == "down":
            return down()
        elif op == "status":
            return op_status()
        elif op == "selftest":
            return op_selftest()
        elif op == "core":
            op_core(args)
        elif op == "supervise":
            op_supervise(args)
        elif op == "enter":
            op_enter(args)
        elif op == "tree":
            op_tree(args)
        else:
            raise Refused(f"unknown operation {op}")
    except Refused as e:
        print(f"frostline-launch: refused: {e}", file=sys.stderr)
        return 2
    except OSError as e:
        print(f"frostline-launch: {e}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
