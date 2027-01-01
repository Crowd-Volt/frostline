#!/usr/bin/env python3
"""frostline_store.py: the shared store's publisher (tenancy P2). Root only, run by install.sh.

The store (STORE, default /var/lib/frostline-store; named in /etc/frostline/store) holds what every account on the box reads and
none may write: the sealed runtime (cache/runtimes), the derived launch inputs (derived), the machine's binding of kit to runtime
(machine.json). The launch views and dyld caches an account built (protected/views/<key>, protected/dyld/<key>) are published into a
folder of that account only (<store>.a/<uid>). Each account's launcher namespace mounts all of those read-only over its own state
folder, at the paths the seals and cache keys were made for.

  build      run `frostline setup` as root in a private mount namespace where /var/lib/frostline is the store: the runtime, its seal,
             the derived trees and machine.json are built IN PLACE, owned by root, with the umask the builders were written for (002).
  publish    move the views and dyld caches an account's own first launches built (inode and mode kept: a seal covers them) into
             <store>.a/<uid> and make them root's; no other account's namespace mounts them. `--account NAME` (its state: ~NAME/.local/state/frostline, or --state DIR).
             Keys whose files are hard links of each other (a shared cache carried forward) are taken together. A key a stable
             simulator root or a launch has mounted, a running device leases, or that shares a file with one that stays, is left
             in the account's state (`kept`): a mount would follow the rename and show root's files. The installer ends its own
             users first; a person's running device is never ended for this.
  attach     the account's views: <store>.d/<uid> (the store) and <store>.d/<uid>.own (its published layers), idmapped read-only bind mounts (root -> the account's ids). Inside
             it every file shows as the account's own, with the mode it was built with: the runtime's checks of its layers
             (owned by the user, receipts 0600, views 0700) hold unchanged, while nothing can be written through it by anyone. One
             systemd unit per account (frostline-store@UID.service) makes it at boot, before the account's manager starts.
             Because the account owns every file it sees there, it could take a lease on a store file (every other open of it
             then waits for the lease-break time) and open any file in it to lock it: attach turns file leases off box-wide
             (fs.leases-enable = 0) before it mounts a view, and every lock root takes around the store is outside the store and
             outside the account's published folder (lock_dir, publish_lock).
             On a one-owner machine (frostline_store_mode.py: a disk that takes no idmapped mount) the store and the account's
             published layers are the account's on the disk, in a folder only root can enter, and the views are plain read-only binds.
  prepare    which of the two a machine is, decided and written down before anything is downloaded (install.sh, before build).
  detach     the reverse (an account removed from the box).
  check      what is in the store, and whether anything under it is writable by anyone but root, closed to other accounts (every
             account reads it through its view; PRIVATE_OK are the only exceptions), or leased (leases on, or one still held).
  prune      remove the published shared caches that no installed kit admitted and no running device uses, and the published views
             no installed kit can use (install.sh, around an update; `frostline gc` asks the namespace service for the
             caller's own).

A kit update runs `build` again (derive makes what the new kit needs; what is unchanged stays) and `publish` for the account.
Nothing here is ever copied: a copy of a built layer has other inodes and its seal no longer matches (REPORT-tenancy-p0 §9.5).
"""

import argparse
import collections
import contextlib
import dataclasses
import fcntl
import hashlib
import json
import os
import pwd
import re
import secrets
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from types import ModuleType
from typing import NoReturn, cast

import frostline_store_mode as store_mode

DEFAULT_STORE = "/var/lib/frostline-store"
POINTER = Path("/etc/frostline/store")
KIT_HOME = Path(
    "/etc/frostline/home"
)  # the kit prefix (install.sh writes it, root's): the boot unit runs the tool through it
STATE_TARGET = "/var/lib/frostline"
HEX64 = re.compile(r"[0-9a-f]{64}")
KEYED = ("protected/views", "protected/dyld")
SHOWN = (
    "cache/runtimes",
    "derived",
    "machine.json",
)  # what an account's namespace mounts of the store (frostline_nsd.STORE_FIXED, STORE_FILES)
BUILD_UMASK = 0o002  # the builders were written for the service user's umask: they record the modes they intend (setup, derive)
LEASES = Path("/proc/sys/fs/leases-enable")
LOCKS = Path("/proc/locks")
SETUP_LOCK = "setup.lock"
# Store files closed to other accounts (no o+r). Every account's view shows each store file as its own, so it reads these all the
# same: the store holds nothing private, and `check` refuses any other such file. These two are the only ones: the kit's derive
# layouts pin them 0600 with their sha256 (derive-spec/{coreglyphs,extra-fonts}/layout.json) and the runtime refuses the CoreGlyphs
# one at any other mode (resource_view.verify_glyph). They list the sha256 of Apple font files every account's runtime already has.
PRIVATE_OK = frozenset(
    {"derived/coreglyphs/receipt.json", "derived/extra-fonts/receipt.json"}
)
PROBLEMS_MAX = 20


def die(msg: str, code: int = 2) -> NoReturn:
    print(f"frostline_store: {msg}", file=sys.stderr)
    sys.exit(code)


def store_dir(arg: str | None = None) -> Path:
    if arg:
        return Path(arg)
    try:
        return Path(POINTER.read_text().strip())
    except OSError:
        return Path(DEFAULT_STORE)


def kit_dir() -> Path:
    return Path(__file__).resolve().parents[2]


def require_root() -> None:
    if os.geteuid() != 0:
        die("run as root (install.sh does)")


def ensure_store(store: Path) -> None:
    """The store root and its fixed folders, root's, 0755. The pointer file the launcher reads. A one-owner store's closed folder is
    made first, and shut before anything is in it."""
    if store_mode.one_owner():
        shut = Path(store_mode.closed(store))
        shut.mkdir(mode=0o700, exist_ok=True)
        os.chown(shut, 0, 0)
        os.chmod(shut, 0o700)
    for rel in ("", "cache", "protected", "protected/views", "protected/dyld"):
        d = store / rel
        d.mkdir(mode=0o755, exist_ok=True)
        os.chmod(d, 0o755)
        os.chown(d, 0, 0)
    write_pointer(store)


def write_pointer(store: Path) -> None:
    POINTER.parent.mkdir(mode=0o755, exist_ok=True)
    # a name of this call's own: at boot every account's attach unit writes the pointer at once, and with one shared name the
    # loser's file was already renamed away, so that account came up with no view and its core refused to start
    handle, tmp = tempfile.mkstemp(prefix=".store.", dir=POINTER.parent)
    try:
        with os.fdopen(handle, "w") as out:
            os.fchmod(out.fileno(), 0o644)
            out.write(f"{store}\n")
        os.replace(tmp, POINTER)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)


def lock_dir(store: Path) -> Path:
    """Root's folder for the locks it takes around the store (`<store>.locks`, 0700). Never in the store: an account's view shows
    every store file and folder as its own, so it could open and hold any lock file there, and root's build would fail or wait on it."""
    d = Path(f"{store}.locks")
    with contextlib.suppress(FileExistsError):
        os.mkdir(d, 0o700)
    if not stat.S_ISDIR(os.lstat(d).st_mode):
        die(f"{d} is not a folder")
    os.chmod(d, 0o700)
    os.chown(d, 0, 0)
    return d


def publish_lock(store: Path) -> Path:
    """The lock publish and prune take: in `<store>.a`, beside the accounts' folders, never inside one (its view shows it as the
    account's own)."""
    return Path(f"{store}.a/.lock")


def build_env(store: Path, kit: Path) -> dict[str, str]:
    """The setup's environment. Its cache lock is in lock_dir, not in the store's cache, and it runs no views gc after a derive:
    the store holds no views or dyld caches of its own (publish moves them to <store>.a, prune removes them there), and the gc's
    lock on the store's protected/dyld is a folder any account can open and hold."""
    env = dict(
        os.environ,
        FROSTLINE_HOME=str(kit),
        FROSTLINE_STATE=STATE_TARGET,
        FROSTLINE_OUTPUT="human",
        FROSTLINE_SETUP_LOCK=str(lock_dir(store) / SETUP_LOCK),
        FROSTLINE_VIEW_GC="off",
        FROSTLINE_LIVE_NAMESPACES="refresh",  # frostline_setup.tell_phones_starts
    )
    env.pop("FROSTLINE_STORE_OWNER", None)
    if one := store_mode.one_owner():
        # frostline_setup.builder_uid: what root built before and handed over is still its own to check, replace and remove
        env["FROSTLINE_STORE_OWNER"] = str(one.uid)
    return env


def run_setup(command: list[str], env: dict[str, str]) -> int:
    """COMMAND's exit code. A Ctrl-C reaches it too, as it is on the same terminal: it says what is kept and what to type next, so this process
    waits for it and adds nothing."""
    with subprocess.Popen(command, env=env) as child:
        while True:
            with contextlib.suppress(KeyboardInterrupt):
                return child.wait()


def build(args: argparse.Namespace) -> int:
    """frostline setup as root, in place. The mount namespace is root's own (no user namespace): STATE is the store, at the path
    every account sees it at, so keys that contain the state path are the same for all of them."""
    require_root()
    store = store_dir(args.store)
    ensure_store(store)
    # setup's lock in the store's cache, before it moved to lock_dir
    with contextlib.suppress(FileNotFoundError):
        os.unlink(store / "cache/.lock")
    kit = kit_dir()
    env = build_env(store, kit)
    base = [
        "/usr/bin/python3",
        "-B",
        str(kit / "stack/tools/frostline.py"),
        "setup",
        "--cache-dir",
        STATE_TARGET + "/cache",
        "--no-prewarm",
    ]
    # `setup` says "already set up" and stops when the runtime is there, so an update's new launch inputs (the derived trees and
    # machine.json for THIS kit) are made by an explicit derive, always: the account cannot make them (the store is read-only to it)
    steps = [
        base
        + (["--min-free-gb", str(args.min_free_gb)] if args.min_free_gb else [])
        + list(args.setup_args),
        [
            "/usr/bin/python3",
            "-B",
            str(kit / "stack/tools/frostline.py"),
            "setup",
            "--derive",
        ]
        + (["--xctest-platform", args.xctest_platform] if args.xctest_platform else []),
    ]
    script = f'set -e; mount --bind "$1" {STATE_TARGET}; umask {BUILD_UMASK:03o}; cd /; "${{@:2}}"'
    rc = 0
    try:
        for cmd in steps:
            rc = run_setup(
                ["/usr/bin/unshare", "-m", "bash", "-c", script, "_", str(store)] + cmd,
                env,
            )
            if rc:
                break
    finally:  # also one that failed or was cut off: it may have replaced machine.json, and without the new one no phone starts any more
        normalize(store)
        refresh_live_namespaces(handed=True)
    # refused or stopped by hand: the setup has said why and what to type next
    if rc in (2, 130):
        return rc
    if rc:
        die(f"setup failed (rc {rc})", rc)
    print(json.dumps({"ok": True, "store": str(store)}))
    return 0


def remove_runtime(args: argparse.Namespace) -> int:
    """`install.sh --runtime VERSION --remove`: `frostline setup --key KEY --remove` as root on the store (as build), and every live namespace gets the
    machine.json without it (setup hands it on before the files go), then the accounts' views of it go. 3: a phone runs it, and nothing was removed."""
    require_root()
    store, kit = store_dir(args.store), kit_dir()
    script = f'set -e; mount --bind "$1" {STATE_TARGET}; umask {BUILD_UMASK:03o}; cd /; "${{@:2}}"'
    try:
        rc = run_setup(
            ["/usr/bin/unshare", "-m", "bash", "-c", script, "_", str(store)]
            + ["/usr/bin/python3", "-B", str(kit / "stack/tools/frostline.py"), "setup"]
            + ["--cache-dir", STATE_TARGET + "/cache", "--key", args.key, "--remove"],
            build_env(store, kit),
        )
    finally:  # as in build: its name may be out of machine.json though the removal was cut off
        normalize(store)
        refresh_live_namespaces(handed=True)
    if rc:
        return rc
    prune_published(store, prefix=args.prefix)
    return 0


def refresh_live_namespaces(handed: bool = False) -> None:
    """The derive wrote machine.json anew. Every live namespace still binds the file before it, which no device can start from, so
    each gets the new one: not only that of the account the installer runs for (MEASURED 12-23: a second account's install stopped the
    first one's phones). One of another kit is left as it is; its core starts again on this one (the arbiter's team.sync).
    On a one-owner machine the account cannot read all of what root has just built until it is handed over: that comes first (HANDED:
    the caller has done it)."""
    import frostline_nsproto

    if not handed:
        hand_over_store(store_dir())
    with contextlib.suppress(OSError):  # no service on this machine yet: no namespace
        for uid in sorted(
            int(n) for n in os.listdir(frostline_nsproto.RUN_DIR) if n.isdigit()
        ):
            refresh_namespace(uid)


def normalize(store: Path) -> None:
    """The folders an account walks through to reach the store, readable; nothing below them changes (modes are sealed)."""
    for rel in (
        "",
        "cache",
        "cache/runtimes",
        "derived",
        "protected",
        "protected/views",
        "protected/dyld",
    ):
        d = store / rel
        if d.is_dir():
            os.chmod(
                d, 0o755
            )  # the top of a mounted folder: the launcher refuses a source another account could write
            if not (store_mode.one_owner() and rel in SHOWN):
                os.chown(d, 0, 0)
    for rel in ("machine.json",):
        if (store / rel).is_file():
            os.chmod(store / rel, 0o644)
    hand_over_store(store)


def hand_over_store(store: Path) -> None:
    """On a one-owner machine: what root built in the store becomes the account's on the disk, which is how an idmapped view would show
    it. The rest of the store (its own folders, the download's work, the tools) stays root's."""
    one = store_mode.one_owner()
    if one is None:
        return
    for rel in SHOWN:
        parent, _, name = str(store / rel).rpartition("/")
        try:
            dfd = os.open(parent, DIRFLAGS)
        except FileNotFoundError:
            continue
        try:
            with contextlib.suppress(FileNotFoundError):  # nothing built yet
                hand_over(dfd, name, (one.uid, one.gid), done="RuntimeRoot")
        finally:
            os.close(dfd)


def hand_over(
    dfd: int, name: str, ids: tuple[int, int], done: str | None = None
) -> int:
    """Make `name` below dfd, and everything in it, belong to IDS. Through descriptors, no link followed, and a folder only after all it
    holds, so root is through with a folder before the account has any right in it. What is theirs already is not touched: a change of
    owner moves the ctime, and the records of a layer name it. DONE: a folder of this name that is theirs already is not looked into. Its
    own turn came last, and nothing is added to it afterwards (a sealed runtime, 727,000 entries: 27 s of every update).
    -> how many entries changed."""
    held = os.lstat(name, dir_fd=dfd)
    theirs = (held.st_uid, held.st_gid) == ids
    if not stat.S_ISDIR(held.st_mode):
        if theirs:
            return 0
        os.chown(name, *ids, dir_fd=dfd, follow_symlinks=False)
        if stat.S_ISREG(held.st_mode) and held.st_mode & 0o6000:
            # the kernel takes these bits away with the owner, and the seal of a runtime has the mode it was built with
            os.chmod(name, stat.S_IMODE(held.st_mode), dir_fd=dfd)
        return 1
    if theirs and name == done:
        return 0
    fd = os.open(name, DIRFLAGS, dir_fd=dfd)
    try:
        count = sum(hand_over(fd, child, ids, done) for child in os.listdir(fd))
        if not theirs:
            os.fchown(fd, *ids)
            count += 1
        return count
    finally:
        os.close(fd)


def account_state(args: argparse.Namespace) -> tuple[Path, int]:
    """The account's state folder and its uid (the folder's owner must be that account)."""
    if args.state:
        state, owner = Path(args.state), None
    else:
        try:
            pw = pwd.getpwnam(args.account)
        except KeyError:
            die(f"no account {args.account}")
        state, owner = Path(pw.pw_dir) / ".local/state/frostline", pw.pw_uid
    return state, -1 if owner is None else owner


DIRFLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
FILEFLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC


class Unsafe(Exception):
    """Something in an account's tree that root will not take over."""


def open_chain(path: Path, uid: int) -> int:
    """A descriptor of the directory `path`, opened one component at a time without following a link, from the root: the account
    cannot make root land somewhere else by swapping a folder for a link. The last folder must be the account's (uid >= 0) or root's."""
    parts = path.parts
    fd = os.open(parts[0], DIRFLAGS)
    try:
        for part in parts[1:]:
            nfd = os.open(part, DIRFLAGS, dir_fd=fd)
            os.close(fd)
            fd = nfd
        owner = os.fstat(fd).st_uid
        if uid >= 0 and owner != uid:
            raise Unsafe(f"{path} is not owned by uid {uid}")
        return fd
    except OSError as error:
        os.close(fd)
        raise Unsafe(f"{path}: {error.strerror}") from error


def strip_xattrs(fd: int) -> None:
    for name in os.listxattr(fd):
        try:
            os.removexattr(fd, name)
        except OSError:
            pass  # a name the file system keeps for itself (system.*, security.selinux) stays


OWNER = (
    0,
    0,
)  # what root makes a tree it takes over; the tests, which cannot chown, set their own ids
MAX_DEPTH = 200  # deeper than any real view; a tree of folders thousands deep is an attack on the walker
MAX_ENTRIES = 3_000_000


def published_ids() -> tuple[int, int]:
    """Whose the published layers are on the disk: root's, or on a one-owner machine the account's (its views are plain binds)."""
    one = store_mode.one_owner()
    return (one.uid, one.gid) if one else OWNER


def lock_entry(fd: int, dev: int, is_dir: bool, names: int = 1) -> int:
    """Make the open file or folder root's. The owner goes first (an owner who watches for the mode change could otherwise widen the
    mode or add an ACL in the gap, then keep a file in the shared store that others can write), then the extended attributes
    (ACLs and file capabilities), then the mode; the result is checked on the descriptor. A folder is closed to everyone but root
    (0700) until its children are done and gets its mode then (a descriptor the account kept on it cannot open anything meanwhile).
    -> the mode the entry is to end with."""
    info = os.fstat(fd)
    if info.st_dev != dev:
        raise Unsafe("a mount or another file system inside the tree")
    os.fchown(fd, *OWNER)
    strip_xattrs(fd)
    final = stat.S_IMODE(os.fstat(fd).st_mode) & ~0o7022
    os.fchmod(fd, 0o700 if is_dir else final)
    after = os.fstat(fd)
    if (
        after.st_uid != OWNER[0]
        or after.st_gid != OWNER[1]
        or stat.S_IMODE(after.st_mode) & 0o7022
        or (not is_dir and after.st_nlink != names)
    ):
        raise Unsafe("an entry could not be made root's and closed to others")
    return final


def list_names(fd: int, room: int) -> list[str]:
    """The names in the folder open on fd, at most room + 1 of them (one more than the walk may still take: memory stays bounded)."""
    import itertools

    with os.scandir(fd) as entries:
        return [e.name for e in itertools.islice(entries, room + 1)]


LOCK_WAIT_S = 300  # prune's wait for the store's publish lock (a publish holds it while its keys move)


@dataclasses.dataclass
class Shared:
    """A file or link with several names among the keys being taken: made root's only when every one of them has been seen."""

    path: str  # one of its names, below root's staging folder
    ino: int
    names: int = 0
    keys: set[str] = dataclasses.field(default_factory=set)


@dataclasses.dataclass
class Ledger:
    """What a publish leaves until every key is closed: the files and links with several names, and the folders' modes (a folder
    opened up while such a file is still the account's would let a descriptor the account holds on it reach the file)."""

    shared: dict[tuple[int, int], Shared] = dataclasses.field(default_factory=dict)
    folders: list[tuple[str, int]] = dataclasses.field(default_factory=list)

    def saw(self, entry: os.stat_result, path: str, key: str) -> None:
        held = self.shared.setdefault(
            (entry.st_dev, entry.st_ino), Shared(path, entry.st_ino)
        )
        held.names += 1
        held.keys.add(key)


def lock_tree(
    dfd: int,
    dev: int,
    ledger: Ledger | None = None,
    key: str = "",
    path: str = "",
) -> int:
    """Make the folder open on dfd and everything below it root's, through descriptors only (no path is followed), without recursion.
    A folder is made root's and closed to others before it is listed, so its entries cannot change while root reads them, and gets its
    mode when its children are done. A device, a socket or a pipe is refused; so is a tree deeper than MAX_DEPTH or with more than
    MAX_ENTRIES. A regular file with other links is refused too, unless the caller passes a `ledger` (and `path`, the tree's name
    below its staging folder): files and links with several names are then left as they are, for lock_shared, and every folder stays
    closed until the caller gives it its mode. -> the number of entries."""
    count = 1
    stack: list[
        tuple[int, list[str], bool, int, str]
    ] = []  # fd, names left, we own the fd, mode to end with, path
    try:
        final = lock_entry(dfd, dev, True)
        stack.append((dfd, list_names(dfd, MAX_ENTRIES), False, final, path))
        while stack:
            fd, names, owned, final, here = stack[-1]
            if not names:
                stack.pop()
                if ledger is None:
                    os.fchmod(fd, final)
                else:
                    ledger.folders.append((here, final))
                if owned:
                    os.close(fd)
                continue
            name = names.pop()
            count += 1
            if count > MAX_ENTRIES:
                raise Unsafe("too many entries")
            entry = os.lstat(name, dir_fd=fd)
            if stat.S_ISDIR(entry.st_mode):
                if len(stack) >= MAX_DEPTH:
                    raise Unsafe("folders nested too deep")
                child = os.open(name, DIRFLAGS, dir_fd=fd)
                try:
                    held = os.fstat(child)
                    if (held.st_dev, held.st_ino) != (entry.st_dev, entry.st_ino):
                        raise Unsafe(f"{name}: changed while it was read")
                    mode = lock_entry(child, dev, True)
                    stack.append(
                        (
                            child,
                            list_names(child, MAX_ENTRIES - count),
                            True,
                            mode,
                            f"{here}/{name}",
                        )
                    )
                except BaseException:
                    os.close(child)
                    raise
            elif stat.S_ISLNK(entry.st_mode):
                if ledger is None or entry.st_nlink == 1:
                    os.chown(name, 0, 0, dir_fd=fd, follow_symlinks=False)
                else:
                    ledger.saw(entry, f"{here}/{name}", key)
            elif stat.S_ISREG(entry.st_mode):
                child = os.open(name, FILEFLAGS, dir_fd=fd)
                try:
                    held = os.fstat(child)
                    if (
                        (held.st_dev, held.st_ino) != (entry.st_dev, entry.st_ino)
                        or (ledger is None and held.st_nlink != 1)
                        or not stat.S_ISREG(held.st_mode)
                    ):
                        raise Unsafe(
                            f"{name}: not one plain file of this tree (links: {held.st_nlink})"
                        )
                    if ledger is None or held.st_nlink == 1:
                        lock_entry(child, dev, False)
                    else:
                        ledger.saw(held, f"{here}/{name}", key)
                finally:
                    os.close(child)
            else:
                raise Unsafe(f"{name}: not a file, folder or link")
    finally:
        for fd, _, owned, _, _ in stack:
            if owned:
                os.close(fd)
    return count


def lock_shared(held: Shared, dev: int, stagefd: int) -> None:
    """Take a file or link with several names: only when each of them was listed in a folder that is root's and closed by now (a
    name there cannot go away or be counted twice), so no name of it is left anywhere the account can reach."""

    def entry() -> os.stat_result:
        info = os.lstat(held.path, dir_fd=stagefd)
        if (info.st_dev, info.st_ino) != (dev, held.ino):
            raise Unsafe(f"{held.path}: changed while it was read")
        if info.st_nlink != held.names:
            raise Unsafe(
                f"a file with {info.st_nlink} names, {held.names} of them among the keys being published"
            )
        return info

    if stat.S_ISLNK(entry().st_mode):
        os.chown(held.path, 0, 0, dir_fd=stagefd, follow_symlinks=False)
        entry()
        return
    fd = os.open(held.path, FILEFLAGS, dir_fd=stagefd)
    try:
        if os.fstat(fd).st_ino != held.ino:
            raise Unsafe(f"{held.path}: changed while it was read")
        lock_entry(fd, dev, False, names=held.names)
    finally:
        os.close(fd)


def linked_files(
    dfd: int,
) -> tuple[collections.Counter[tuple[int, int]], dict[tuple[int, int], int]]:
    """The entries below the folder open on dfd that have several names: how many of them are in this tree, and how many there are.
    Reads only, through descriptors; it chooses what to take, and lock_shared checks again what it takes."""
    here: collections.Counter[tuple[int, int]] = collections.Counter()
    links: dict[tuple[int, int], int] = {}
    stack = [(os.dup(dfd), 0)]
    seen = 0
    try:
        while stack:
            fd, depth = stack.pop()
            try:
                for name in list_names(fd, MAX_ENTRIES - seen):
                    seen += 1
                    if seen > MAX_ENTRIES:
                        raise Unsafe("too many entries")
                    entry = os.lstat(name, dir_fd=fd)
                    if stat.S_ISDIR(entry.st_mode):
                        if depth >= MAX_DEPTH:
                            raise Unsafe("folders nested too deep")
                        stack.append((os.open(name, DIRFLAGS, dir_fd=fd), depth + 1))
                    elif entry.st_nlink > 1:
                        inode = (entry.st_dev, entry.st_ino)
                        here[inode] += 1
                        links[inode] = entry.st_nlink
            finally:
                os.close(fd)
    finally:
        for fd, _ in stack:
            os.close(fd)
    return here, links


def left_behind(
    trees: dict[
        str,
        tuple[collections.Counter[tuple[int, int]], dict[tuple[int, int], int]],
    ],
) -> set[str]:
    """Which of the keys being taken (key -> linked_files) must stay: one with a name of a file outside the ones taken, and then
    every key that shares a file with it. A shared-cache generation carried forward holds hard links to its donor's files."""
    taken = set(trees)
    while True:
        names: collections.Counter[tuple[int, int]] = collections.Counter()
        for key in taken:
            names.update(trees[key][0])
        out = {
            key
            for key in taken
            if any(names[inode] < n for inode, n in trees[key][1].items())
        }
        if not out:
            return set(trees) - taken
        taken -= out


def lock_bounded(fd: int, seconds: int, what: str) -> None:
    """flock(LOCK_EX), woken by the kernel when the holder lets go; Unsafe after `seconds`."""

    def late(*_: object) -> None:
        raise Unsafe(f"{what} stayed locked for {seconds} s")

    before = signal.signal(signal.SIGALRM, late)
    signal.alarm(seconds)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, before)


def try_lock(name: str, dir_fd: int, flags: int) -> int | None:
    """An exclusive lock on `name` if nobody holds it now: the descriptor, or None when it is held."""
    fd = os.open(name, flags, dir_fd=dir_fd)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    return fd


def account_lock(pfd: int, name: str, account: int) -> int:
    """The account's folder `name` below pfd, flock'd LOCK_EX without waiting: its descriptor (closing it ends the lock); -1 when
    someone holds it; -2 when there is no such folder of the account's own."""
    try:
        fd = os.open(name, DIRFLAGS, dir_fd=pfd)
    except OSError:
        return -2
    if os.fstat(fd).st_uid != account:
        os.close(fd)
        return -2
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return -1
    return fd


def hold_background_lock(sfd: int) -> int | None:
    """The lock of the account's one background pass (frostline_core BG_LOCK): while root holds it, a pass started during a
    publish ends at once instead of launching a device on a key that is moving. None: no such pass ever ran, or one holds it
    (what it uses is then kept like any other device's)."""
    try:
        agent = os.open("frostline-agent", DIRFLAGS, dir_fd=sfd)
    except OSError:
        return None
    try:
        return try_lock("bgcache.lock", agent, FILEFLAGS)
    except OSError:
        return None
    finally:
        os.close(agent)


def is_empty_dir(dfd: int, name: str) -> bool:
    probe = os.open(name, DIRFLAGS, dir_fd=dfd)
    try:
        return not os.listdir(probe)
    finally:
        os.close(probe)


def remove_tree(dfd: int, name: str) -> bool:
    """Remove `name` below dfd (root's own cleanup of a tree it refused), through descriptors. -> False when it cannot be removed (a
    tree too deep, a busy mount): what is left is in a folder only root can enter, and is reported."""
    try:
        entry = os.lstat(name, dir_fd=dfd)
    except OSError:
        return True
    try:
        if stat.S_ISDIR(entry.st_mode):
            shutil.rmtree(name, dir_fd=dfd)
        else:
            os.unlink(name, dir_fd=dfd)
    except (OSError, RecursionError):
        # a tree too deep for the Python walker: rm walks it with descriptors too, and stays on this file system
        done = subprocess.run(
            ["/usr/bin/rm", "-rf", "--one-file-system", "--", name],
            cwd=f"/proc/self/fd/{dfd}",
            stderr=subprocess.DEVNULL,
        )
        return done.returncode == 0
    return True


def runtime_module(name: str) -> ModuleType:
    """A module of the kit's runtime inputs, by file (the builders' own code: the identity of a view is theirs to compute)."""
    import importlib.util

    path = kit_dir() / "frostline/runtime/ui-runtime-inputs" / (name + ".py")
    spec = importlib.util.spec_from_file_location("store_" + name, path)
    if spec is None or spec.loader is None:
        die(f"{path} cannot be loaded")
    module = importlib.util.module_from_spec(spec)
    sys.dont_write_bytecode = True
    spec.loader.exec_module(module)
    return module


def tree_identity(view: Path) -> tuple[str | None, int]:
    """(identity, entries) of the tree of a view as it is now, with the builders' own function; (None, 0): it cannot be told"""
    verdicts, view_cache = runtime_module("verdicts"), runtime_module("view_cache")
    with tempfile.TemporaryDirectory() as scratch:
        store = verdicts.Store(Path(scratch), [], read_only=True)
        identity, entries = view_cache._link_tolerant(store.tree_identity)(
            view / "runtime-resources"
        )
    return identity, entries


def view_record(vfd: int) -> tuple[dict[str, object], os.stat_result]:
    """The record of a view, one plain file (root's, or on a one-owner machine the account's: published_ids) below the view's descriptor and never a link, and what it was read from"""
    rfd = os.open(
        "record.json",
        os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
        dir_fd=vfd,
    )
    try:
        held = os.fstat(rfd)
        if (
            not stat.S_ISREG(held.st_mode)
            or held.st_uid != published_ids()[0]
            or held.st_size > 1 << 28
        ):
            raise Unsafe("record.json is not one plain file of the view")
        with os.fdopen(os.dup(rfd), "rb") as handle:
            doc = json.loads(handle.read())
    finally:
        os.close(rfd)
    if not isinstance(doc, dict):
        raise Unsafe("record.json is not a JSON object")
    return doc, held


ASIDE = re.compile(
    r"\.aside-([0-9a-f]{64})\.json"
)  # view_cache.ASIDE: an account's note that a view did not pass its check


def aside_now(notes: int, views: int, name: str) -> dict[str, object] | None:
    """The account's note about the view `name` (`notes`: a descriptor of the account's views folder, `views`: of the folder that holds the
    view), while the view is there with the record that the note names (view_cache._record_stamp); else None"""
    try:
        note = json.loads(read_bounded(notes, f".aside-{name}.json") or b"null")
        held = os.stat(f"{name}/record.json", dir_fd=views, follow_symlinks=False)
    except (OSError, ValueError, RecursionError):
        return None
    now = [held.st_ino, held.st_size, held.st_mtime_ns]
    return note if isinstance(note, dict) and note.get("record") == now else None


def view_is_wrong(view: Path) -> bool:
    """Whether the files of a published view are not those of its record, by root's own look. An account's note only asks for it. A view
    that cannot be judged is not wrong."""
    try:
        vfd = open_chain(view, published_ids()[0])
        try:
            recorded = view_record(vfd)[0].get("identity")
        finally:
            os.close(vfd)
        found, _ = tree_identity(view)
    except (Unsafe, OSError, ValueError, RecursionError, SystemExit):
        return False
    return isinstance(recorded, str) and found is not None and found != recorded


def refresh_view_identity(view: Path) -> None:
    """A view records the identity of its tree (mode, inode, size, mtime and ctime of every entry) when it is built, and a check
    20 s into every launch compares it again and revokes the view (the app stops) when it differs. Making the files root's changes
    their ctime, so the record is made again here, after the move, with the builders' own function; nothing else in the view is touched.
    Everything is opened below the view's descriptor without following a link: a `record.json` or `runtime-resources` that is a link
    (or anything but one plain root-owned entry) refuses the view."""
    ids = published_ids()
    vfd = open_chain(view, ids[0])
    try:
        resources = os.lstat("runtime-resources", dir_fd=vfd)
        if not stat.S_ISDIR(resources.st_mode) or resources.st_uid != ids[0]:
            raise Unsafe("runtime-resources is not a folder of the view")
        doc, held = view_record(vfd)
        identity, entries = tree_identity(view)
        if identity is None:
            die(
                f"{view}: the identity of the view cannot be computed (not one local file system?)"
            )
        doc["identity"], doc["entries"] = identity, entries
        tmp = f".record.{secrets.token_hex(8)}.new"  # a name nobody planted a link under, created exclusively
        fd = os.open(
            tmp,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
            dir_fd=vfd,
        )
        with os.fdopen(fd, "w") as out:
            out.write(json.dumps(doc))
            os.fchmod(out.fileno(), stat.S_IMODE(held.st_mode) & ~0o7022)
            os.fchown(out.fileno(), *ids)
        os.rename(tmp, "record.json", src_dir_fd=vfd, dst_dir_fd=vfd)
    finally:
        os.close(vfd)


def mounts_under(prefix: str) -> list[str]:
    """Mount points of this (root's) mount namespace at or below `prefix`: a FUSE or bind mount an account made inside a key."""
    with open("/proc/self/mountinfo") as handle:
        rows = [line.split()[4] for line in handle if len(line.split()) > 4]
    return [
        point.replace("\\040", " ")
        for point in rows
        if point == prefix or point.startswith(prefix.rstrip("/") + "/")
    ]


def mount_id(fd: int) -> str:
    """The mount fd is open on. A rename works within one mount only: two binds of one file system have one device and two mounts."""
    with open(f"/proc/self/fdinfo/{fd}") as info:
        return next(line.split()[1] for line in info if line.startswith("mnt_id:"))


def unmount(view: Path) -> bool:
    """Unmount whatever is mounted at `view`; False when something stays. An idmapped bind of the same file system is no mount
    point to os.path.ismount (REVIEW-2112 3: `detach` answered ok and left every view mounted), so the kernel's table is read."""
    point = os.path.realpath(view)
    while point in mounts_under(point):
        if subprocess.run(["/usr/bin/umount", point], check=False).returncode:
            return False
    return True


def namespace_mounts(uid: int) -> list[tuple[str, str, str]]:
    """[(mount point, root within its file system, major:minor)] of the account's live namespace (what its holder sees: the mounts the
    service and the launches made there are not in this one), [] when the account has none."""
    import frostline_nsd as nsd

    holder = nsd.holder_of(uid)
    if holder is None:
        return []
    try:
        with open(f"/proc/{holder}/mountinfo") as handle:
            text = handle.read()
    except OSError:  # the holder ended: its namespace is gone
        return []
    devices = {}
    for line in text.splitlines():
        fields = line.split()
        if len(fields) > 4 and fields[0].isdigit():
            devices[nsd.unescape(fields[4])] = fields[2]
    return [
        (point, root, devices.get(point, ""))
        for point, root, _, _ in nsd.mountinfo_rows(text)
    ]


def namespace_users(
    source: str,
    mounts: list[tuple[str, str, str]],
    here: list[tuple[str, str, list[str], str]],
    device: int,
) -> list[str]:
    """What shows the folder `source` (a key in this namespace) in the account's namespace: its mount points, named by what they are
    (a stable simulator root, a device's launch). `publish` renames the key into root's folder; a mount follows the rename and then
    shows root's 0700 files, so every launch on it dies on EACCES. `here` is this namespace's mountinfo (to name the folder's root);
    a mount counts only when it is on the same file system (major:minor) as the folder."""
    import frostline_nsd as nsd

    want = nsd.expected_root(source, here)
    same = f"{os.major(device)}:{os.minor(device)}"
    out = []
    for point, root, dev in mounts:
        if dev == same and (root == want or root.startswith(want + "/")):
            named = re.search(r"/(sr|dn)-[0-9a-f]{8}(?=/)", point)
            kind = {"sr": "stable simulator root", "dn": "device launch"}.get(
                named.group(1) if named else "", "mount"
            )
            out.append(
                f"{kind} {named.group(0).lstrip('/') + ' ' if named else ''}at {point}"
            )
    return out


OPEN_KEY = re.compile(
    r"/(?:protected/|\.stage/)(views|dyld)[/.]([0-9a-f]{64})(?=/|$| \(deleted\))",
    re.MULTILINE,
)


def open_keys() -> dict[str, int]:
    """{protected/<kind>/<key>: a process that has something in it open or mapped, or stands in it}, of every process but this one, for a
    key in the account's state or in root's staging folder. It is what /proc shows: a descriptor that lies in a socket on its way from
    one process to another is not there."""
    found: dict[str, int] = {}
    for pid in os.listdir("/proc"):
        if not pid.isdigit() or int(pid) == os.getpid():
            continue
        links = [f"/proc/{pid}/cwd", f"/proc/{pid}/root"]
        with contextlib.suppress(OSError):
            links += [f"/proc/{pid}/fd/{n}" for n in os.listdir(f"/proc/{pid}/fd")]
        shown = []
        for link in links:
            with contextlib.suppress(OSError):  # it ended, or closed it
                shown.append(os.readlink(link))
        with (
            contextlib.suppress(OSError),
            open(f"/proc/{pid}/maps", errors="replace") as handle,
        ):
            shown.append(handle.read())
        for kind, name in OPEN_KEY.findall("\n".join(shown)):
            found.setdefault(f"protected/{kind}/{name}", int(pid))
    return found


def opened_meanwhile(staged: list[str], ledger: Ledger) -> dict[str, int]:
    """The staged keys that a process got into between the first look and the rename, and every key that shares a file with one."""
    out = {key: pid for key, pid in open_keys().items() if key in staged}
    while True:
        more = {
            key: next(out[k] for k in held.keys if k in out)
            for held in ledger.shared.values()
            if held.keys & out.keys()
            for key in held.keys - out.keys()
        }
        if not more:
            return out
        out |= more


def own_dir(store: Path, uid: int) -> Path:
    """Where the views and dyld caches an account built are kept once published: a folder of its own beside the store, mounted into
    that account's namespace only (never another's: what one account built is not something another account's devices may run)."""
    return Path(f"{store}.a/{uid}")


def ensure_own(store: Path, uid: int) -> None:
    """The account's published folder (0700; root's, and the idmapped view shows it as the account's own; the account's on a one-owner
    machine). It belongs to the NAME the uid
    had when it was made: a uid reused by another account after the first was removed gets a fresh folder, never the old
    account's layers (those are moved aside, to be deleted by the administrator)."""
    try:
        name = pwd.getpwuid(uid).pw_name
    except KeyError:
        name = str(uid)
    top = Path(f"{store}.a")
    top.mkdir(mode=0o755, exist_ok=True)
    os.chmod(top, 0o755)
    os.chown(top, 0, 0)
    mine, marker = top / str(uid), top / f"{uid}.name"
    if mine.exists() and (not marker.exists() or marker.read_text().strip() != name):
        for view in (view_dir(store, uid, True), view_dir(store, uid)):
            if not unmount(view):
                die(
                    f"{view} is still mounted: the folder of the uid's earlier account stays"
                )
        mine.rename(top / f".retired-{uid}-{secrets.token_hex(4)}")
    one = store_mode.one_owner()
    for rel in ("", "protected", *KEYED):
        d = mine / rel
        d.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(d, 0o700)
        os.chown(d, *((one.uid, one.gid) if one else (0, 0)))
    marker.write_text(name + "\n")
    stage = top / ".stage"
    stage.mkdir(mode=0o700, exist_ok=True)
    os.chmod(stage, 0o700)
    os.chown(stage, 0, 0)


def refresh_namespace(uid: int) -> None:
    """What was published or attached for the account is mounted into its live namespace: its core and devices, which run in it, see the new
    keys at once and nothing is replaced. Best effort: the service may not run (boot, a box without it), so a failure is a warning line."""
    try:
        import frostline_nsproto

        reply = frostline_nsproto.call("ns.refresh", {"uid": uid}, timeout=60)
        why = None if reply.get("ok") else reply.get("err")
    except Exception as e:  # noqa: BLE001
        why = str(e)
    if why:  # 12-15: a silent failure left every launch refused until the namespace was rebuilt
        print(
            f"frostline_store: warning: uid {uid}'s live namespace was not refreshed ({why}); `frostline down` makes a new one",
            file=sys.stderr,
        )


@dataclasses.dataclass
class Candidate:
    """A key of the account's state that publish may take."""

    name: str
    rel: str  # protected/<kind>
    kfd: int  # the account's folder of that kind
    dfd: int  # the published one
    stage: str  # its name in root's staging folder
    source: str  # its path in this namespace
    dev: int


def publish(args: argparse.Namespace) -> int:
    """Move the views and caches an account built into ITS OWN published folder (own_dir). Root acts on a tree the account (and any
    device code that runs as it) could write a moment ago, so each key is renamed into a folder only root can enter, made root's there
    through descriptors opened without following links (lock_tree), and given its name only after that succeeded; anything unusual
    refuses that key. Keys in use stay where they are (`kept`, no failure). Keys whose files are hard links of each other are all
    taken before any of them is given its name. A state on another file system or mount than the store keeps all of its keys (`kept`
    too: a container whose store is a tmpfs, issue #3). A descriptor an account process holds open on a file it wrote keeps its
    write access to that file (inside that account's own published layers, never another account's). On a one-owner machine the layers
    are the account's again at the end, so there any descriptor in a key would do: a key that a process has open stays (`kept`)."""
    require_root()
    with open("/proc/sys/fs/protected_hardlinks") as handle:
        if handle.read().strip() != "1":
            die(
                "fs.protected_hardlinks is not 1: an account could link a file it does not own into the tree"
            )
    store = store_dir(args.store)
    ensure_store(store)
    state, uid = account_state(args)
    if uid < 0:
        uid = os.stat(state).st_uid
    only_the_owner(uid)
    ensure_own(store, uid)
    moved: list[str] = []
    skipped: list[str] = []
    refused: dict[str, str] = {}
    kept: dict[str, str] = {}
    try:
        sfd = open_chain(state, uid)
    except Unsafe as error:
        die(str(error))
    try:
        account = os.fstat(sfd).st_uid
        pfd = os.open("protected", DIRFLAGS, dir_fd=sfd)
    except OSError as error:
        die(f"{state}/protected: {error.strerror}")
    # the account's shared-cache folder lock (no publication or removal of a generation while its keys move), tried once before
    # the store's lock and never waited on: the account decides how long it holds its own, and every other account's publish and
    # prune wait on the store's lock
    dyld = account_lock(pfd, "dyld", account)
    if dyld == -1:
        kept["protected/dyld"] = (
            "the account's shared-cache folder is locked (a build, admission or publication of its own): kept for a later publish"
        )
    lock = os.open(publish_lock(store), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX)  # two publishes must not meet
    import frostline_nsd

    background = hold_background_lock(sfd)
    stagefd = os.open(f"{store}.a/.stage", DIRFLAGS)
    for leftover in os.listdir(stagefd):
        remove_tree(stagefd, leftover)
    folders: list[int] = []
    leases: list[int] = []
    keys: dict[str, Candidate] = {}
    trees = {}
    for rel in KEYED:
        kind = rel.split("/")[1]
        if kind == "dyld" and dyld < 0:
            continue  # none of the account's own, or locked (kept)
        try:
            dfd = open_chain(own_dir(store, uid) / rel, published_ids()[0])
        except (OSError, Unsafe):
            continue
        folders.append(dfd)
        if kind == "dyld":
            kfd, dyld = dyld, -2  # closed with the folders, which ends the lock
        else:
            try:
                kfd = os.open(kind, DIRFLAGS, dir_fd=pfd)
            except OSError:
                continue
        folders.append(kfd)
        if os.fstat(kfd).st_uid != account:
            continue
        apart = (
            None
            if mount_id(kfd) == mount_id(stagefd)
            else f"on another file system or mount than {store}.a: a layer moves only by a rename (a copy is not what its seal was made for), so it stays and works in the account's state"
        )
        for name in sorted(os.listdir(kfd)):
            key = f"{rel}/{name}"
            try:
                entry = os.lstat(name, dir_fd=kfd)
                if (
                    not HEX64.fullmatch(name)
                    or not stat.S_ISDIR(entry.st_mode)
                    or entry.st_uid != account
                ):
                    continue
                if os.stat(name, dir_fd=kfd).st_dev != os.fstat(
                    kfd
                ).st_dev or is_empty_dir(kfd, name):
                    continue  # a mount point, or the empty one of a store key
                if apart:
                    kept[key] = apart
                    continue
                source = os.path.realpath(f"/proc/self/fd/{kfd}") + "/" + name
                if mounts_under(source):
                    refused[key] = "a mount inside the key"
                    continue
                if (
                    kind == "dyld"
                ):  # a device holds its generation's folder locked (dyld_cache.admit)
                    lease = try_lock(name, kfd, DIRFLAGS)
                    if lease is None:
                        kept[key] = "leased by a running device"
                        continue
                    leases.append(lease)
                try:
                    os.lstat(name, dir_fd=dfd)
                    skipped.append(key)
                    continue
                except FileNotFoundError:
                    pass
                tfd = os.open(name, DIRFLAGS, dir_fd=kfd)
                try:
                    trees[key] = linked_files(tfd)
                finally:
                    os.close(tfd)
                keys[key] = Candidate(
                    name, rel, kfd, dfd, f"{kind}.{name}", source, entry.st_dev
                )
            except (Unsafe, OSError) as error:
                refused[key] = f"{type(error).__name__}: {error}"
    # what the account's namespace has mounted, read last (the walks above take seconds), right before the renames
    live, here = namespace_mounts(uid), frostline_nsd.mountinfo_rows()
    for key, item in list(keys.items()):
        users = namespace_users(item.source, live, here, item.dev)
        if users:
            kept[key] = (
                "in use in the account's namespace by "
                + "; ".join(users)
                + ": a mount follows the rename and would then show root's files"
            )
            del keys[key], trees[key]
    if store_mode.one_owner():
        for key, pid in open_keys().items():
            if key in keys:
                kept[key] = (
                    f"process {pid} has something in it open, and could write there after the move"
                )
                del keys[key], trees[key]
    for key in left_behind(trees):
        del keys[key]
        kept[key] = "shares a file with a folder that stays in the account's state"
    if args.dry_run:
        moved, keys = list(keys), {}
    # every key is made root's before any gets its name: a file two of them share is taken once both closed its folders
    ledger = Ledger()
    staged: list[str] = []
    device = os.fstat(stagefd).st_dev
    for key, item in keys.items():
        try:
            os.rename(item.name, item.stage, src_dir_fd=item.kfd, dst_dir_fd=stagefd)
            staged.append(key)
            tfd = os.open(item.stage, DIRFLAGS, dir_fd=stagefd)
            try:
                lock_tree(tfd, device, ledger, key, item.stage)
            finally:
                os.close(tfd)
        except (Unsafe, OSError, RecursionError) as error:
            refused[key] = str(error)
    for held in ledger.shared.values():
        try:
            lock_shared(held, device, stagefd)
        except (Unsafe, OSError) as error:
            for key in held.keys:
                refused.setdefault(key, str(error))
    owner = {keys[key].stage: key for key in staged}
    for path, mode in ledger.folders:  # nothing in them is the account's any more
        try:
            fd = os.open(path, DIRFLAGS, dir_fd=stagefd)
            try:
                os.fchmod(fd, mode)
            finally:
                os.close(fd)
        except OSError as error:
            refused.setdefault(owner[path.partition("/")[0]], str(error))
    if store_mode.one_owner():
        # every folder in them is root's by now, so nothing more can be opened: who came in after the first look is seen here
        for key, pid in opened_meanwhile(staged, ledger).items():
            if key not in refused:
                staged.remove(key)
                kept[key] = (
                    f"process {pid} opened something in it while it was moved: removed, and the next launch makes it again"
                )
                remove_tree(stagefd, keys[key].stage)
        # all of them before the first record is made: a file that two keys share changes with the owner, and the record names its ctime
        for key in staged:
            try:
                if key not in refused:
                    hand_over(stagefd, keys[key].stage, published_ids())
            except OSError as error:
                refused[key] = f"{type(error).__name__}: {error}"
    for key in staged:
        item = keys[key]
        if key not in refused and item.rel == "protected/views":
            try:
                refresh_view_identity(Path(f"{store}.a/.stage") / item.stage)
            except (
                Unsafe,
                OSError,
                ValueError,
                KeyError,
                SystemExit,
                RecursionError,
            ) as error:
                refused[key] = f"identity: {error}"
        if key not in refused:
            try:
                os.rename(
                    item.stage, item.name, src_dir_fd=stagefd, dst_dir_fd=item.dfd
                )
                moved.append(key)
                try:
                    os.mkdir(
                        item.name, 0o700, dir_fd=item.kfd
                    )  # the account's mount point stays
                    os.chown(
                        item.name,
                        account,
                        os.fstat(item.kfd).st_gid,
                        dir_fd=item.kfd,
                        follow_symlinks=False,
                    )
                except FileExistsError:
                    pass  # a launch built the key again meanwhile: the published one is mounted over it
            except OSError as error:
                refused[key] = f"{type(error).__name__}: {error}"
        if key in refused and not remove_tree(stagefd, item.stage):
            refused[key] += " (left in the staging folder)"
    if dyld >= 0:
        folders.append(dyld)
    for fd in [*leases, *folders, pfd, sfd, stagefd, lock]:
        os.close(fd)
    if background is not None:
        os.close(background)
    print(
        json.dumps(
            {
                "ok": not refused,
                "published": moved,
                "already_there": skipped,
                "kept": kept,
                "refused": refused,
                "dry_run": bool(args.dry_run),
            }
        )
    )
    if moved and not args.dry_run:
        refresh_namespace(uid)
    return 1 if refused else 0


# ---- prune: published shared caches nothing uses ----------------------------------------------------------------------------
# A kit change publishes a new ~3 GB dyld shared cache; the old one stayed for good (lab 3: 55 -> 15 GB free in one round): the
# account cannot touch it (root's, mounted read-only) and its own prune never sees it. A published cache goes when no kit on this
# machine admitted it (kit-generations.json, which dyld_cache.note_kit keeps in the account's state) and no process leases or
# maps it. The account writes that record, and it only ever decides about the account's own published caches.
KITS_FILE = "kit-generations.json"
MANIFEST_MAX = 16 << 20  # a KIT-MANIFEST.sha256 is far smaller
MAPPED_KEY = re.compile(r"/protected/dyld/([0-9a-f]{64})/")


def kit_layout(prefix: str | None, kits: str | None) -> tuple[Path, Path]:
    """(PREFIX, the folder of versioned kits) of the install this tool belongs to (install.sh: KITS="$PREFIX-kits")."""
    parent = kit_dir().parent
    if prefix is None:
        prefix = (
            str(parent).removesuffix("-kits")
            if parent.name.endswith("-kits")
            else installed_prefix() or "/opt/frostline"
        )
    return Path(prefix), Path(kits or f"{prefix}-kits")


def manifest_bytes(home: Path) -> bytes | None:
    """The KIT-MANIFEST.sha256 of `home`, or None. Root reads it under the store's lock, so only a regular file of a bounded size
    counts: a link is not followed, and a pipe or a device cannot block or fill memory."""
    try:
        fd = os.open(home / "KIT-MANIFEST.sha256", FILEFLAGS)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        with os.fdopen(fd, "rb", closefd=False) as handle:
            data = handle.read(MANIFEST_MAX + 1)
    except OSError:
        return None
    finally:
        os.close(fd)
    return data if len(data) <= MANIFEST_MAX else None


def kit_homes(prefix: Path, kits: Path, active_only: bool = False) -> list[Path]:
    """Every kit on this machine that can still launch: the active one, its rollback targets, and every folder of KITS (a retired
    kit stays there while a process uses it). None of these is a folder an account writes. active_only: the active one alone, the
    kit `prefix` leads to (never this tool's own: a rollback runs the tool of the kit it leaves)."""
    if active_only:
        return [prefix]
    homes = [kit_dir(), prefix, Path(f"{prefix}.prev")]
    try:
        homes += list(kits.iterdir())
    except OSError:
        pass  # an unversioned install
    return homes


def installed_kits(prefix: Path, kits: Path, active_only: bool = False) -> set[str]:
    """The ids (dyld_cache.kit_id) of every kit in kit_homes."""
    ids = set()
    for home in kit_homes(prefix, kits, active_only):
        manifest = manifest_bytes(home)
        if manifest is not None:
            ids.add("manifest:" + hashlib.sha256(manifest).hexdigest())
    return ids


def admissions(kfd: int) -> dict[str, object] | None:
    """The account's {kit id: {key, keys}} record, read through its folder without following links; {} when it was never written,
    None when it cannot be trusted to mean anything."""
    try:
        fd = os.open(KITS_FILE, FILEFLAGS, dir_fd=kfd)
    except FileNotFoundError:
        return {}
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        with os.fdopen(os.dup(fd), "rb") as handle:
            data = json.loads(handle.read(1 << 20))
    except (OSError, ValueError, RecursionError):
        return None
    finally:
        os.close(fd)
    return data if isinstance(data, dict) else None


def admitted_keys(records: dict[str, object], kits: set[str]) -> set[str]:
    keys: set[str] = set()
    for kit in kits:
        entry = records.get(kit)
        if isinstance(entry, dict):
            more = entry.get("keys")
            for key in [entry.get("key"), *(more if isinstance(more, list) else [])]:
                if isinstance(key, str):
                    keys.add(key)
    return keys


def mapped() -> tuple[set[str], set[tuple[int, int, int]]]:
    """(cache keys some process maps by name, (major, minor, inode) of every mapped file) of the whole machine."""
    keys: set[str] = set()
    files: set[tuple[int, int, int]] = set()
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/maps", errors="replace") as handle:
                text = handle.read()
        except OSError:
            continue  # it ended
        keys.update(MAPPED_KEY.findall(text))
        for line in text.splitlines():
            fields = line.split(None, 5)
            if len(fields) > 4 and fields[4] != "0":
                major, _, minor = fields[3].partition(":")
                files.add((int(major, 16), int(minor, 16), int(fields[4])))
    return keys, files


def tree_files(dfd: int, name: str) -> list[os.stat_result]:
    out = []
    for _, _, names, fd in os.fwalk(name, dir_fd=dfd):
        out += [os.stat(n, dir_fd=fd, follow_symlinks=False) for n in names]
    return out


def freed_bytes(trees: list[list[os.stat_result]]) -> int:
    """What removing these trees gives back: a file counts once, and only when all its names go (carried caches share files)."""
    names: collections.Counter[tuple[int, int]] = collections.Counter()
    info = {}
    for files in trees:
        for st in files:
            names[st.st_dev, st.st_ino] += 1
            info[st.st_dev, st.st_ino] = st
    return sum(
        st.st_blocks * 512 for key, st in info.items() if names[key] >= st.st_nlink
    )


def prune_account(
    store: Path,
    uid: int,
    state: Path,
    kits: set[str],
    stagefd: int,
    dry_run: bool,
    donor: bool = True,
) -> dict[str, object] | None:
    """One account's published dyld caches; the caller holds the store's lock. None: it has none. donor=False: the newest one goes
    too when no kit of `kits` has admitted any (a machine that needs the room: its next launch runs without a cache)."""
    try:
        dfd = open_chain(own_dir(store, uid) / "protected/dyld", published_ids()[0])
    except Unsafe:
        return None
    kfd = -1
    removed: list[str] = []
    kept: dict[str, str] = {}
    trees: list[list[os.stat_result]] = []
    try:
        names = sorted(
            n
            for n in os.listdir(dfd)
            if HEX64.fullmatch(n)
            and stat.S_ISDIR(os.stat(n, dir_fd=dfd, follow_symlinks=False).st_mode)
        )
        if not names:
            return None
        report: dict[str, object] = {"uid": uid, "removed": removed, "kept": kept}
        try:
            kfd = open_chain(state / "protected/dyld", uid)
        except Unsafe as error:
            kept.update(dict.fromkeys(names, f"the account's state: {error}"))
            return dict(report, bytes=0)
        try:
            # the account's own namespace lock: no admission or publication of a generation while one is judged and removed. Tried
            # once, never waited on: the caller holds the store's lock, and the account decides how long it holds its own
            fcntl.flock(kfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            kept.update(
                dict.fromkeys(
                    names,
                    "the account's shared-cache folder is locked (a build, admission or publication of its own): kept for a later prune",
                )
            )
            return dict(report, bytes=0)
        records = admissions(kfd)
        if records is None or not kits:
            why = "no installed kit was found" if records is not None else None
            kept.update(
                dict.fromkeys(names, why or f"the account's {KITS_FILE} is unreadable")
            )
            return dict(report, bytes=0)
        stale = stale_generations(store, uid, state, dfd, names)
        if stale:
            report["stale"] = sorted(stale)
        admitted = admitted_keys(records, kits)
        wanted = (admitted & set(names)) - stale
        for name in wanted:
            kept[name] = "an installed kit uses it"
        fresh = [n for n in names if n not in stale]
        # a kit's first cache lies in the account's own folder until the next install publishes it (MEASURED 12-24): from then on no
        # launch starts from the one of the kit that is gone. The keys are the account's to write: only a name of ours is opened
        own = any(generation_view(kfd, k) for k in admitted if HEX64.fullmatch(k))
        if donor and not wanted and not own and fresh:
            newest = max(fresh, key=lambda n: os.stat(n, dir_fd=dfd).st_mtime_ns)
            kept[newest] = (
                "the newest: no installed kit has admitted one yet, and the next launch carries it forward"
            )
        by_name, by_inode = mapped()
        for name in names:
            if name in kept:
                continue
            lease = try_lock(name, dfd, DIRFLAGS)
            if lease is None:
                kept[name] = "leased by a running device"
                continue
            try:
                files = tree_files(dfd, name)
                # a file with other names is a carried one: removing this name takes nothing from who maps another
                if name in by_name or any(
                    (os.major(st.st_dev), os.minor(st.st_dev), st.st_ino) in by_inode
                    for st in files
                    if st.st_nlink == 1
                ):
                    kept[name] = "mapped by a running process"
                    continue
                if not dry_run:
                    stage = f"prune.{uid}.{name}"
                    os.rename(name, stage, src_dir_fd=dfd, dst_dir_fd=stagefd)
                    try:
                        # the account's empty mount point: removing it from here also detaches the mount in its namespaces
                        os.rmdir(name, dir_fd=kfd)
                    except OSError:
                        pass  # none, or the account has its own copy in it
                    if not remove_tree(stagefd, stage):
                        kept[name] = (
                            "could not be removed (left in the store's staging folder)"
                        )
                        continue
                removed.append(name)
                trees.append(files)
            except OSError as error:
                kept[name] = f"{type(error).__name__}: {error}"
            finally:
                os.close(lease)
        return dict(report, bytes=freed_bytes(trees))
    finally:
        for fd in (kfd, dfd):
            if fd >= 0:
                os.close(fd)


RECEIPT_MAX = (
    16 << 20
)  # a generation's receipt.json (MEASURED 0.56 MB for 1,701 tracked images, lab 10 12-14)


def generation_view(dfd: int, name: str) -> tuple[str, int] | None:
    """(the view key the generation `name` below dfd was built against, the mtime in ns of its receipt.json), or None when its
    receipt is not one plain readable file naming a key. A build, a carry and a relocation each write a new receipt; publishing
    renames it (mtime kept)."""
    try:
        gfd = os.open(name, DIRFLAGS, dir_fd=dfd)
    except OSError:
        return None
    try:
        fd = os.open("receipt.json", FILEFLAGS, dir_fd=gfd)
    except OSError:
        os.close(gfd)
        return None
    try:
        held = os.fstat(fd)
        if not stat.S_ISREG(held.st_mode) or held.st_size > RECEIPT_MAX:
            return None
        with os.fdopen(os.dup(fd), "rb") as handle:
            view = json.loads(handle.read(RECEIPT_MAX + 1))["generation"]["view"]
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return None
    finally:
        os.close(fd)
        os.close(gfd)
    if not isinstance(view, str) or not HEX64.fullmatch(view):
        return None
    return view, held.st_mtime_ns


def view_built(dirs: list[int], key: str) -> float | None:
    """When the view `key` was built (its donor.json "built"), from the first of `dirs` that holds it (the store's published
    views, then the account's own), its folder opened without following a link. None: no such view, or nothing readable."""
    for vfd in dirs:
        try:
            kfd = os.open(key, DIRFLAGS, dir_fd=vfd)
        except OSError:
            continue
        try:
            built = json.loads(read_bounded(kfd, "donor.json") or b"null")["built"]
        except (
            ValueError,
            TypeError,
            KeyError,
            RecursionError,
        ):  # the account writes its own donor.json
            continue
        finally:
            os.close(kfd)
        if isinstance(built, (int, float)) and not isinstance(built, bool):
            return float(built)
    return None


def view_dirs(store: Path, uid: int, state: Path) -> list[int]:
    """Descriptors of the account's published views folder (root's) and of its state's own (the account's); the caller closes them."""
    out = []
    for path, owner in (
        (own_dir(store, uid) / "protected/views", published_ids()[0]),
        (state / "protected/views", uid),
    ):
        with contextlib.suppress(Unsafe):
            out.append(open_chain(path, owner))
    return out


def stale_generations(
    store: Path, uid: int, state: Path, dfd: int, names: list[str]
) -> set[str]:
    """The published generations (below dfd) whose view was built again after them (#3069 relocation follow-up, lab 10 12-14).
    A generation records the identities of its view's files; a view rebuilt under the same key has new inodes, so the
    generation's admission must relocate it in place, which a published one (a read-only bind) never can: every launch of the
    kit ran uncached (cache-failed) for good. Such a generation is no use to anyone; the next launch builds the key again."""
    dirs = view_dirs(store, uid, state)
    try:
        out = set()
        for name in names:
            made = generation_view(dfd, name)
            if made is None:
                continue
            built = view_built(dirs, made[0])
            if built is not None and built * 1e9 > made[1]:
                out.add(name)
        return out
    finally:
        for fd in dirs:
            os.close(fd)


def generation_views(store: Path, uid: int, skip: set[str]) -> set[str]:
    """The view keys the account's published generations (all but `skip`) were built against. prune_views keeps those views:
    removing one while its generation stays (the generation kept as the newest carry donor, the view's kit gone) let a return to
    that kit build the view again under the same key, and the generation could never be admitted again (MEASURED lab 7 12-14)."""
    try:
        dfd = open_chain(own_dir(store, uid) / "protected/dyld", published_ids()[0])
    except Unsafe:
        return set()
    try:
        out = set()
        for name in os.listdir(dfd):
            if HEX64.fullmatch(name) and name not in skip:
                made = generation_view(dfd, name)
                if made is not None:
                    out.add(made[0])
        return out
    finally:
        os.close(dfd)


USE_MOUNT = re.compile(r"/views/([0-9a-f]{64})/runtime-resources(?:/|$)")
VIEW_SOURCE = "frostline/runtime/ui-runtime-inputs/resource_view.py"  # a kit's launches key their views by its digest


def read_bounded(dfd: int, name: str, limit: int = 1 << 20) -> bytes | None:
    """A regular file below dfd (no link followed at its name), or None: a pipe or a device cannot block or fill memory."""
    try:
        fd = os.open(name, FILEFLAGS, dir_fd=dfd)
    except OSError:
        return None
    try:
        with os.fdopen(fd, "rb", closefd=False) as handle:
            data = handle.read(limit + 1) if stat.S_ISREG(os.fstat(fd).st_mode) else b""
    except OSError:
        data = b""
    finally:
        os.close(fd)
    return data if 0 < len(data) <= limit else None


# the lists that pin the additions of a kit's launches (Frostline's own files in a view): the default iOS's, and each other one's
ADDITION_LISTS = (
    "derive/additions*/layout.json",
    "derive/runtimes/*/additions*/layout.json",
)
LIST_MAX = 16 << 20  # MEASURED 0.25 MB for the longest


def listed_additions(home: Path, hfd: int) -> set[str] | None:
    """The receipts of the additions the kit's lists name. None: it has no list, or one that cannot be read."""
    out: set[str] = set()
    for pattern in ADDITION_LISTS:
        for path in home.glob(pattern):
            data = read_bounded(hfd, str(path.relative_to(home)), LIST_MAX)
            try:
                receipt = json.loads(data or b"null")["receipt_sha256"]
            except (ValueError, TypeError, KeyError, RecursionError):
                return None
            if not isinstance(receipt, str):
                return None
            out.add(receipt)
    return out or None


def unlisted_additions(home: Path, hfd: int) -> set[str] | None:
    """The receipts of the additions that no file of the kit lists: of another iOS, whose lists are made from its descriptor and the
    default's (frostline_runtimes.own_lists). None: they cannot be told, or that kit makes them by other rules than this tool."""
    out: set[str] = set()
    for path in home.glob("stack/runtimes/ios-*.json"):
        try:
            d = json.loads(read_bounded(hfd, str(path.relative_to(home))) or b"null")
            if (
                d.get("default")
                or d.get("status") == "partial"
                or not (d.get("pins") or {}).get("font")
            ):
                continue  # its trees have lists of their own, or it is not set up at all
            import frostline_runtimes

            rules = Path(frostline_runtimes.__file__).read_bytes()
            if read_bounded(hfd, "stack/tools/frostline_runtimes.py") != rules:
                return None
            made = frostline_runtimes.own_lists(d, home)
            out |= {
                made[t]["receipt_sha256"] for t in made if t.startswith("additions")
            }
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            StopIteration,
            RecursionError,
        ):
            return None
    return out


def made_additions(machine: Path) -> set[str] | None:
    """The receipts of the additions made on this machine (machine.json). One of them no kit's list names: the XCTest files out of a
    person's own Xcode, a tree that stays from kit to kit. None: the file is there and cannot be read."""
    out: set[str] = set()
    if not machine.exists():
        return out
    try:
        dfd = os.open(machine.parent, DIRFLAGS)
    except OSError:
        return None
    try:
        doc = json.loads(read_bounded(dfd, machine.name, LIST_MAX) or b"null")
        for made in (doc, *doc.get("runtimes", {}).values()):
            for name, tree in made["derived"].items():
                if name.startswith("additions"):
                    out.add(str(tree["receipt_sha256"]))
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
        return None
    finally:
        os.close(dfd)
    return out


def kit_view_sources(
    prefix: Path, kits: Path, machine: Path
) -> dict[str, set[str] | None]:
    """What the views (runtime view_cache.key) of every kit on this machine that can still launch are made of: the view_source digest of
    each kit, with the receipts of the additions its launches put into a view. None for the receipts: they cannot be told."""
    out: dict[str, set[str] | None] = {}
    made = made_additions(machine)
    for home in kit_homes(prefix, kits):
        try:
            hfd = os.open(home, DIRFLAGS)
        except OSError:
            continue
        try:
            data = read_bounded(hfd, VIEW_SOURCE)
            listed = listed_additions(home, hfd)
            unlisted = unlisted_additions(home, hfd)
        finally:
            os.close(hfd)
        if data is None:
            continue
        source = hashlib.sha256(data).hexdigest()
        before = out.get(source, set())
        if before is None or listed is None or unlisted is None or made is None:
            out[source] = None
        else:
            out[source] = before | listed | unlisted | made
    return out


def runtime_is_gone(key: object, store: Path | None = None) -> bool:
    """Whether the iOS that a view shows was taken off this machine (setup --runtime VERSION --remove): its folder in cache/runtimes is not there.
    STORE: for root, who sees the shared store at its own place and not where the accounts have it."""
    root = key.get("runtime_root") if isinstance(key, dict) else None
    if not isinstance(root, str) or "/cache/runtimes/" not in root:
        return False
    if store is not None and root.startswith(STATE_TARGET + "/"):
        root = f"{store}/{root[len(STATE_TARGET) + 1 :]}"
    runtimes = root[: root.index("/cache/runtimes/") + len("/cache/runtimes")]
    return os.path.isdir(runtimes) and not os.path.exists(root)


def usable_view(
    key: object, sources: Mapping[str, set[str] | None], store: Path | None = None
) -> bool:
    """Whether a launch of an installed kit (`sources`: kit_view_sources) can come to this view key again. Two kits often have the same
    resource_view.py and other additions (MEASURED 12-24, 4.38.48 and the kit after it): by that file alone the views of a kit that is
    gone, 2.1 GB each, stayed for good. A key that does not name its additions counts as usable."""
    source = key.get("view_source") if isinstance(key, dict) else None
    if not isinstance(source, str) or source not in sources:
        return False
    if runtime_is_gone(key, store):
        return False
    receipts = sources[source]
    receipt = cast("dict[str, object]", key).get("additions_receipt")
    return receipts is None or not isinstance(receipt, str) or receipt in receipts


def prune_views(
    store: Path,
    uid: int,
    state: Path,
    sources: Mapping[str, set[str] | None],
    stagefd: int,
    dry_run: bool,
    pinned: frozenset[str] | set[str] = frozenset(),
) -> dict[str, object] | None:
    """One account's published resource views that no installed kit can use (usable_view: `sources`, against the key in the view's
    donor.json: its record.json is tens of MB), no launch mounts and no published generation that stays was built against
    (`pinned`: generation_views); a view that did not pass its check, says the account, and that root finds wrong too; and one that stood in
    for such a view, when that one is right again.
    They are root's, mounted read-only into the account's namespace, so its own views gc (frostline_views.plan, the same
    rule) cannot remove them. The caller holds the store's lock. None: it has none."""
    try:
        dfd = open_chain(own_dir(store, uid) / "protected/views", published_ids()[0])
    except Unsafe:
        return None
    kfd = -1
    removed: list[str] = []
    kept: dict[str, str] = {}
    trees: list[list[os.stat_result]] = []
    try:
        names = sorted(n for n in os.listdir(dfd) if HEX64.fullmatch(n))
        if not names:
            return None
        report: dict[str, object] = {"uid": uid, "removed": removed, "kept": kept}
        try:
            kfd = open_chain(
                state / "protected/views", uid
            )  # the account's mount points: removing one detaches the mount
        except Unsafe as error:
            kept.update(dict.fromkeys(names, f"the account's state: {error}"))
            return dict(report, bytes=0)
        # a launch's own mount of a view (a device, a stable simulator root); the publish mount of the key itself is no use
        used = {
            m.group(1)
            for _, root, _ in namespace_mounts(uid)
            if (m := USE_MOUNT.search(root))
        }
        for name in names:
            try:
                key = json.loads(read_bounded(dfd, f"{name}/donor.json") or b"null")[
                    "key"
                ]
                source = key["view_source"]
            except (ValueError, TypeError, KeyError, RecursionError):
                key = source = None
            first = key.get("instead_of") if isinstance(key, dict) else None
            spare = (
                isinstance(first, str)
                and first in names
                and not aside_now(kfd, dfd, first)
            )
            wrong = (
                name not in used
                and aside_now(kfd, dfd, name) is not None
                and view_is_wrong(own_dir(store, uid) / "protected/views" / name)
            )
            if not sources or source is None:
                kept[name] = (
                    "no installed kit was found"
                    if not sources
                    else "its donor.json is unreadable"
                )
            elif usable_view(key, sources, store) and not (spare or wrong):
                kept[name] = "an installed kit uses it"
            elif name in pinned and not wrong:
                kept[name] = "a published shared cache was built against it"
            elif name in used:
                kept[name] = "mounted by a launch"
            if name in kept:
                continue
            stage = f"prune.{uid}.view.{name}"
            try:
                files = tree_files(dfd, name)
                if not dry_run:
                    os.rename(name, stage, src_dir_fd=dfd, dst_dir_fd=stagefd)
                    with contextlib.suppress(OSError):
                        os.rmdir(name, dir_fd=kfd)
                    if not remove_tree(stagefd, stage):
                        kept[name] = (
                            "could not be removed (left in the store's staging folder)"
                        )
                        continue
                removed.append(name)
                trees.append(files)
            except OSError as error:
                kept[name] = f"{type(error).__name__}: {error}"
        return dict(report, bytes=freed_bytes(trees))
    finally:
        for fd in (kfd, dfd):
            if fd >= 0:
                os.close(fd)


def account_home_state(uid: int) -> Path | None:
    """Where the account's state is: what its namespace was made for, else the default place under its home."""
    import frostline_nsd

    record = frostline_nsd.read_record(uid)
    if record and record.get("real_state"):
        return Path(str(record["real_state"]))
    try:
        return Path(pwd.getpwuid(uid).pw_dir) / ".local/state/frostline"
    except KeyError:
        return None


def prune_one(
    store: Path,
    uid: int,
    state: Path,
    layout: tuple[Path, Path],
    stagefd: int,
    dry_run: bool,
    accounts: list[dict[str, object]],
    active_only: bool = False,
) -> None:
    """One account's part of prune_published: its caches, then its views; its report joins `accounts`."""
    report = prune_account(
        store,
        uid,
        state,
        installed_kits(*layout, active_only),
        stagefd,
        dry_run,
        donor=not active_only,
    )
    gone = set(cast("list[str]", (report or {}).get("removed", [])))
    views = prune_views(
        store,
        uid,
        state,
        kit_view_sources(*layout, store / "machine.json"),
        stagefd,
        dry_run,
        generation_views(store, uid, gone),
    )
    if views:
        report = dict(
            report or {"uid": uid, "removed": [], "kept": {}, "bytes": 0},
            views=views,
        )
    if report:
        accounts.append(report)
        if (report["removed"] or (views or {}).get("removed")) and not dry_run:
            refresh_namespace(uid)


def prune_published(
    store: Path,
    only: int | None = None,
    states: dict[int, Path] | None = None,
    prefix: str | None = None,
    kits: str | None = None,
    dry_run: bool = False,
    active_only: bool = False,
) -> dict[str, object]:
    """Every account's published dyld caches (or `only` one's) that no installed kit and no running device uses, and its published
    views that no installed kit can use and no launch mounts (`views` in its report; count and gb are both together).
    active_only, for a machine short of room: also the caches only the kit before uses. Its views stay, so a rollback to it still
    works; its first phone then starts without a cache, or makes it again."""
    top = Path(f"{store}.a")
    accounts: list[dict[str, object]] = []
    broken: list[list[os.stat_result]] = []
    if top.is_dir():
        layout = kit_layout(prefix, kits)
        lock = os.open(
            publish_lock(store), os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600
        )
        try:
            lock_bounded(lock, LOCK_WAIT_S, "the store")  # never beside a publish
            (top / ".stage").mkdir(mode=0o700, exist_ok=True)
            stagefd = os.open(top / ".stage", DIRFLAGS)
            try:
                # what a removal or a publish left that broke off (MEASURED 12-23: a whole cache after a power cut). It counts, or a
                # full machine is told that nothing can go
                for leftover in os.listdir(stagefd):
                    files: list[os.stat_result] = []
                    with contextlib.suppress(OSError):
                        files = tree_files(stagefd, leftover)
                    if dry_run or remove_tree(stagefd, leftover):
                        broken.append(files)
                found = (
                    [only]
                    if only is not None
                    else sorted(int(n) for n in os.listdir(top) if n.isdigit())
                )
                for uid in found:
                    state = (states or {}).get(uid) or account_home_state(uid)
                    if state is None:
                        continue  # an account that is gone: its folder is the administrator's to delete
                    try:
                        prune_one(
                            store,
                            uid,
                            state,
                            layout,
                            stagefd,
                            dry_run,
                            accounts,
                            active_only,
                        )
                    except Exception as error:  # noqa: BLE001 - one account's tree never stops the others' prune (SEC-3120 F1)
                        accounts.append(
                            {
                                "uid": uid,
                                "removed": [],
                                "kept": {},
                                "bytes": 0,
                                "error": f"{type(error).__name__}: {str(error)[:200]}",
                            }
                        )
                        if not dry_run:
                            refresh_namespace(
                                uid
                            )  # what it removed before the error leaves its namespace too
            finally:
                os.close(stagefd)
        finally:
            os.close(lock)
    parts = [
        *accounts,
        *(cast("dict[str, object]", a["views"]) for a in accounts if "views" in a),
    ]
    return {
        "ok": True,
        "dry_run": dry_run,
        "count": len(broken) + sum(len(cast("list[str]", b["removed"])) for b in parts),
        "gb": round(
            (freed_bytes(broken) + sum(int(str(b["bytes"])) for b in parts)) / 1e9, 2
        ),
        "accounts": accounts,
    }


def prune(args: argparse.Namespace) -> int:
    require_root()
    states = {}
    if args.state:
        try:
            states[pwd.getpwnam(args.account).pw_uid] = Path(args.state)
        except (KeyError, TypeError):
            die("--state names the state of --account NAME")

    def run(dry_run: bool) -> dict[str, object]:
        return prune_published(
            store_dir(args.store),
            args.uid,
            states,
            args.prefix,
            args.kits,
            dry_run,
            args.active_only,
        )

    try:
        if args.want_free is not None:
            # nothing goes that does not bring the disk there
            free = free_bytes(Path(args.state or args.store or "/"))
            first = run(True)
            gone = free + float(str(first["gb"])) * 1e9
            if free >= args.want_free or gone < args.want_free:
                print(json.dumps(dict(first, count=0, gb=0.0, accounts=[])))
                return 0
        out = run(args.dry_run)
    except Unsafe as error:
        die(str(error))
    print(json.dumps(out))
    return 0


def free_bytes(path: Path) -> int:
    """What the file system of `path`, or of the nearest folder above it that exists, has free for an account."""
    while not path.exists() and path != path.parent:
        path = path.parent
    vfs = os.statvfs(path)
    return vfs.f_bavail * vfs.f_frsize


def ask_to_prune(dry_run: bool, active_only: bool = False) -> dict[str, object] | None:
    """`frostline gc`'s half, in the account's namespace: its published caches are root's, so the namespace service is asked. None:
    nothing to say (no namespace on this machine, or the account has published nothing). active_only: see prune_published."""
    if not os.path.exists("/etc/frostline/userns.json"):
        return None
    import frostline_nsproto

    try:
        asked: dict[str, object] = {"dry_run": dry_run}
        if active_only:
            asked["active_only"] = True
        reply = frostline_nsproto.call("store.prune", asked, timeout=600)
    except (OSError, EOFError, ValueError, frostline_nsproto.ProtocolError) as error:
        return {"error": f"the namespace service did not answer: {error}"}
    if not reply.get("ok"):
        return {"error": str(reply.get("err"))}
    return reply if reply.get("accounts") else None


UNIT = "frostline-store@%d.service"
UNIT_TEXT = """# Frostline: the account's read-only view of the shared store (frostline_store.py attach). Written by install.sh.
[Unit]
Description=Frostline store view for uid %(uid)d
After=local-fs.target
Before=user@%(uid)d.service

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/bin/python3 -B %(tool)s attach --uid %(uid)d --no-unit
ExecStop=/usr/bin/python3 -B %(tool)s detach --uid %(uid)d

[Install]
WantedBy=multi-user.target
"""


def installed_prefix() -> str | None:
    """The installed kit prefix KIT_HOME names (root's, written by install.sh), or None when there is none or it is malformed."""
    try:
        prefix = KIT_HOME.read_text().strip()
    except OSError:
        return None
    if (
        not re.fullmatch(r"/[A-Za-z0-9._/-]+", prefix)
        or "//" in prefix
        or prefix.endswith("/")
        or {".", ".."} & set(prefix.split("/"))
    ):
        return None
    return prefix


def unit_text(uid: int) -> str:
    """The boot unit runs the tool of the installed kit prefix (KIT_HOME): never a fixed path, which on a box installed elsewhere
    would name a file nobody installed, under a folder the installer never checked."""
    prefix = installed_prefix()
    if prefix is None:
        die(f"no usable kit prefix in {KIT_HOME}: run install.sh")
    return UNIT_TEXT % {"uid": uid, "tool": f"{prefix}/stack/tools/frostline_store.py"}


def write_unit(uid: int, units: Path = Path("/etc/systemd/system")) -> None:
    """write (when it changed) and enable the account's boot unit"""
    unit = units / (UNIT % uid)
    text = unit_text(uid)
    if not unit.exists() or unit.read_text() != text:
        unit.write_text(text)
        subprocess.run(["/usr/bin/systemctl", "daemon-reload"], check=False)
    subprocess.run(
        ["/usr/bin/systemctl", "enable", UNIT % uid],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def view_dir(store: Path, uid: int, own: bool = False) -> Path:
    return Path(store_mode.view_path(store, uid, own))


def is_view(view: Path, source: Path) -> bool:
    """True when `view` is already the read-only bind of exactly `source` (not of an older folder of that name): an idmapped one, but on
    a one-owner machine."""
    try:
        out = subprocess.run(
            [
                "/usr/bin/findmnt",
                "-n",
                "-o",
                "OPTIONS,SOURCE",
                "--mountpoint",
                str(view),
            ],
            capture_output=True,
            text=True,
        ).stdout
    except OSError:
        return False
    if "[" not in out or "]" not in out:
        return False
    options, _, rest = out.partition(" ")
    root = rest.partition("[")[2].rpartition("]")[0]
    return (
        ("idmapped" in options or store_mode.one_owner() is not None)
        and "ro" in options.split(",")
        and "(deleted)" not in out
        and "//deleted" not in out
        and str(source).endswith(root)
        and root.endswith(os.path.basename(str(source)))
    )


def resolve_uid(args: argparse.Namespace) -> tuple[int, int]:
    if args.uid is not None:
        return args.uid, pwd.getpwuid(args.uid).pw_gid
    try:
        pw = pwd.getpwnam(args.account)
    except KeyError:
        die(f"no account {args.account}")
    return pw.pw_uid, pw.pw_gid


def leases_on() -> bool:
    try:
        return LEASES.read_text().strip() != "0"
    except OSError:
        return True


def leases_off() -> None:
    """File leases off, box-wide. Through its view an account owns every store file, and the owner of a file may lease it: every
    other open of that file (another account's launch, root's build) then waits for the lease-break time, again and again. No view
    is mounted while they are on."""
    if leases_on():
        with contextlib.suppress(OSError):
            LEASES.write_text("0\n")
    if leases_on():
        die(
            f"{LEASES} is not 0 and could not be set: an account could lease the store's files through its view, so none is made. In a"
            " container, run this on the machine that runs it: sudo sysctl -w fs.leases-enable=0"
        )


def store_devices(store: Path) -> set[tuple[int, int]]:
    """(major, minor) of the file systems the store and the published folders are on."""
    out = set()
    for root in (store, Path(f"{store}.a")):
        with contextlib.suppress(OSError):
            dev = os.stat(root).st_dev
            out.add((os.major(dev), os.minor(dev)))
    return out


def held_leases(devices: set[tuple[int, int]], locks: Path | None = None) -> list[str]:
    """The leases (and NFS delegations) the kernel holds on files of these file systems, from /proc/locks. Turning leases off
    refuses new ones only: one taken before (a box updated from a release that had views, or a holder that started before the
    first attach of this boot) stays until it is broken or its holder ends. OSError when the list cannot be read."""
    out = []
    for line in (locks or LOCKS).read_text().splitlines():
        parts = [p for p in line.split() if p != "->"]
        if len(parts) < 6 or parts[1] not in ("LEASE", "DELEG"):
            continue
        where = next(
            (
                p.split(":")
                for p in parts[2:]
                if re.fullmatch(r"[0-9a-f]+:[0-9a-f]+:[0-9]+", p)
            ),
            None,
        )
        if where is None or (int(where[0], 16), int(where[1], 16)) not in devices:
            continue
        pid = parts[parts.index(":".join(where)) - 1]
        out.append(
            f"pid {pid} holds a {parts[1].lower()} ({parts[2].lower()}) on inode {where[2]} of the store's file system"
        )
    return out


def account_name(uid: int) -> str:
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return f"uid {uid}"


def only_the_owner(uid: int) -> None:
    """On a one-owner machine nobody else gets a view, nor a published layer."""
    one = store_mode.one_owner()
    if one and one.uid != uid:
        die(
            f"Frostline on this machine is for one account, {account_name(one.uid)}: its disk cannot show one store to several"
            f" ({store_mode.RECORD}). {account_name(uid)} needs a machine of its own"
        )


def bind_idmapped(source: Path, view: Path, uid: int, gid: int) -> str | None:
    """SOURCE at VIEW, read-only, root's files shown as the account's. None, or what mount said when it was refused. The bind that a refusal
    leaves goes again: mount(8) makes it first, WRITABLE, and maps it after (MEASURED, util-linux 2.39.3)."""
    done = subprocess.run(
        [
            "/usr/bin/mount",
            "--bind",
            "-o",
            f"ro,X-mount.idmap=u:0:{uid}:1 g:0:{gid}:1",
            str(source),
            str(view),
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        env=dict(os.environ, LC_ALL="C"),
    )
    if done.returncode == 0:
        return None
    if not unmount(view):
        die(f"{view}: a mount that was refused halfway cannot be unmounted")
    said = (done.stdout or "").strip().splitlines()
    return said[-1] if said else f"mount rc {done.returncode}"


def bind_read_only(source: Path, view: Path) -> None:
    """SOURCE at VIEW on a one-owner machine, whose files are the account's own on the disk: the mount is read-only before it is attached.
    (`mount --bind -o ro` may attach it first and close it after, and a file opened for writing between the two stays open.)"""
    import frostline_nsd

    fd = os.open(view, os.O_PATH | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        frostline_nsd.attach_clone(str(source), fd)
    except frostline_nsd.Refused as error:
        die(f"could not make {view}: {error}")
    finally:
        os.close(fd)


UID_MAP = Path("/proc/self/uid_map")


def disk_of(path: Path) -> tuple[str, list[str]]:
    """(type, mount options) of the file system that `path` is on, from the kernel's table."""
    import frostline_nsd

    best: tuple[str, str, list[str]] = ("", "?", [])
    for point, _, options, kind in frostline_nsd.mountinfo_rows():
        if (
            str(path) == point or str(path).startswith(point.rstrip("/") + "/")
        ) and len(point) >= len(best[0]):
            best = (point, kind, options)
    return best[1], best[2]


def why_no_idmap(store: Path, said: str) -> str:
    """The cause of a refused idmapped mount, in words, from what this machine is. An old kernel or util-linux is named only when it is one."""

    def older(text: str, least: tuple[int, int]) -> str | None:
        found = re.search(r"(\d+)\.(\d+)", text)
        if found is None or (int(found[1]), int(found[2])) >= least:
            return None
        return found[0]

    if old := older(os.uname().release, (5, 12)):
        return f"the kernel is Linux {old}, and idmapped mounts need 5.12"
    with contextlib.suppress(OSError):
        version = subprocess.run(
            ["/usr/bin/mount", "--version"], capture_output=True, text=True
        ).stdout
        if old := older(version, (2, 39)):
            return f"mount is of util-linux {old}, and idmapped mounts need 2.39"
    kind, options = disk_of(store)
    if "idmapped" in options:
        return f"the disk ({kind}) is idmapped by the host already, as in an unprivileged container (Incus, LXD), and the kernel does not do that twice"
    try:
        contained = UID_MAP.read_text().split() != ["0", "0", "4294967295"]
    except OSError:
        contained = False
    if contained:
        return f"this is an unprivileged container, and its disk ({kind}) belongs to the host, so root here may not idmap it"
    return f"the file system ({kind}) takes none ({said})"


def try_idmap(store: Path, uid: int, gid: int) -> str | None:
    """Whether the disk of the store, and of the published layers, takes an idmapped mount: None, or why not. Tried with an empty folder
    there, and nothing of it stays."""
    for place in (store, Path(f"{store}.a")):
        parent = place if place.is_dir() else place.parent
        source = Path(tempfile.mkdtemp(prefix=".idmap-", dir=parent))
        view = Path(tempfile.mkdtemp(prefix=".frostline-idmap-", dir=store.parent))
        try:
            said = bind_idmapped(source, view, uid, gid)
            if said is not None:
                return why_no_idmap(parent, said)
            if not unmount(view):
                die(f"{view} cannot be unmounted")
        finally:
            view.rmdir()
            source.rmdir()
    return None


def one_account_command() -> str:
    return f"sudo bash {installed_prefix() or kit_dir()}/install/install.sh --yes --one-account"


NO_SHARED = (
    "Frostline's store cannot be shown to an account here by an idmapped mount: %s"
)
DEV_BOX = 'canon/docs/DEV-BOX.md, "A container"'


def prepare(args: argparse.Namespace) -> int:
    """Shared or one-owner (frostline_store_mode), before anything is built. Shared wherever an idmapped mount works. One-owner by itself
    only on a machine that has no Frostline yet, that refused the mount, and where nobody else has Frostline (--others: whom the installer
    found); on one that has, only by --one-account. A one-owner machine stays one."""
    require_root()
    uid, gid = resolve_uid(args)
    if uid == 0:
        die("root needs no view")
    store = store_dir(args.store)

    def answer(mode: str, why: str | None = None) -> int:
        print(json.dumps({"ok": True, "mode": mode, "why": why}))
        return 0

    if store_mode.one_owner():
        only_the_owner(uid)
        if (
            store.name != store_mode.INSIDE
        ):  # cut off between the record and the pointer
            write_pointer(store / store_mode.INSIDE)
        return answer("one-owner")
    several = [name for name in args.others.split(",") if name]
    if args.team or Path("/etc/frostline/team.json").exists():
        several.append("a team")
    why = None
    if not args.one_account:
        if is_view(view_dir(store, uid), store):
            return answer("shared")
        why = try_idmap(store, uid, gid)
        if why is None:
            return answer("shared")
        if several:
            die(
                f"{NO_SHARED % why}. It can be kept for one account here, and this machine has more ({', '.join(several)})."
                f" Next: give each account a machine of its own, or put the store on a file system that this machine mounts itself: {DEV_BOX}"
            )
        if POINTER.exists():
            die(
                f"{NO_SHARED % why}. It can be kept for one account, {account_name(uid)}, on the disk. Frostline was set up here before, so that"
                f" is not changed without your word. Next: {one_account_command()}"
            )
    elif several:
        die(
            f"--one-account is for a machine that one account uses, and this one has more ({', '.join(several)})"
        )
    if gid == 0:
        die(
            f"{account_name(uid)}'s group is root's, and a one-owner store belongs to an account with a group of its own"
        )
    make_one_owner(store, store_mode.Owner(uid, gid))
    return answer("one-owner", why)


def make_one_owner(store: Path, owner: store_mode.Owner) -> None:
    """The store's own path becomes the closed folder, with the store, the published layers and the locks in it. A runtime that is there
    already (an install that came as far as the refused mount) goes along by a rename. One that phones have used does not: its layers were
    sealed with other owners. A call that was cut off is finished by the next one."""
    apart = [p for p in (str(store), f"{store}.a") if os.path.ismount(p)]
    if apart:
        die(
            f"{apart[0]} is a file system of its own (a tmpfs?), and a one-owner store lies on the disk. Next: keep the runtime"
            f" (frostline setup --export FILE), unmount it, and install with --one-account --import FILE: {DEV_BOX}"
        )
    used = [
        str(folder)
        for kind in KEYED
        for folder in Path(f"{store}.a").glob(f"*/{kind}/*")
        if HEX64.fullmatch(folder.name)
    ]
    if used or is_view(view_dir(store, owner.uid), store):
        die(
            "phones have run from this machine's shared store, and it is not changed in place. Next: keep the runtime (frostline setup --export"
            ' FILE), uninstall with the shared parts (docs/install.md, "Uninstall"), and install with --one-account --import FILE'
        )
    for own in (False, True):  # what a refused mount left there
        view = view_dir(store, owner.uid, own)
        if not unmount(view):
            die(f"{view} cannot be unmounted")
    shut = Path(f"{store}.one")
    if shut.exists() or not (store / store_mode.INSIDE).is_dir():
        shut.mkdir(mode=0o700, exist_ok=True)
        os.chown(shut, 0, 0)
        os.chmod(shut, 0o700)
        for tail in ("", ".a", ".locks"):
            was, now = Path(f"{store}{tail}"), shut / f"{store_mode.INSIDE}{tail}"
            if not was.exists():
                continue
            if now.exists():
                die(
                    f"{was} and {now} are both there: remove the one you do not need, then run this again"
                )
            was.rename(now)
        shut.rename(store)
    store_mode.write(owner)
    write_pointer(store / store_mode.INSIDE)


def attach(args: argparse.Namespace) -> int:
    require_root()
    uid, gid = resolve_uid(args)
    if uid == 0:
        die("root needs no view")
    only_the_owner(uid)
    store = store_dir(args.store)
    ensure_store(store)
    ensure_own(store, uid)
    leases_off()
    try:
        held = held_leases(store_devices(store))
    except OSError as error:
        held = [f"{LOCKS} could not be read: {error.strerror}"]
    for line in held:  # said, not refused: a lease left from before costs one wait per lease, never a view
        print(
            f"frostline_store: {line}: it stays until broken or its holder ends (end that process, or reboot)",
            file=sys.stderr,
        )
    views = []
    for own in (False, True):
        source = own_dir(store, uid) if own else store
        view = view_dir(store, uid, own)
        view.parent.mkdir(mode=0o755, exist_ok=True)
        os.chmod(view.parent, 0o755)
        view.mkdir(mode=0o755, exist_ok=True)
        if not is_view(view, source):
            if not unmount(view):
                die(f"{view} shows something else and cannot be unmounted")
            if store_mode.one_owner():
                bind_read_only(source, view)
            elif said := bind_idmapped(source, view, uid, gid):
                die(
                    f"{NO_SHARED % why_no_idmap(source, said)}. For one account it can be kept on the disk: {one_account_command()}"
                    f" (or on a file system that this machine mounts itself: {DEV_BOX})"
                )
            subprocess.run(
                ["/usr/bin/mount", "--make-private", str(view)], check=False
            )  # a mount made inside a key must not travel into the store's views
        views.append(str(view))
    if not args.no_unit:
        write_unit(uid)
    if args.no_unit is False:  # the installer's call, not the boot unit's
        refresh_namespace(uid)
    print(json.dumps({"ok": True, "views": views, "leases_held": held}))
    return 0


def detach(args: argparse.Namespace) -> int:
    require_root()
    # a number is enough: the account may have been deleted, and its views are still to go
    uid = args.uid if args.uid is not None else resolve_uid(args)[0]
    store = store_dir(args.store)
    left = [
        str(view)
        for view in (view_dir(store, uid, True), view_dir(store, uid))
        if not unmount(view)
    ]
    if left:
        die("still mounted: " + ", ".join(left))
    if args.for_good:
        # `install.sh --runtime` gives a view to each folder here. Only an empty one goes. Not at a stop of the boot unit: this also
        # takes the view out of every namespace that shows it, and phones may run
        for own in (True, False):
            with contextlib.suppress(FileNotFoundError):
                view_dir(store, uid, own).rmdir()
    print(json.dumps({"ok": True, "view": str(view_dir(store, uid))}))
    return 0


def check(args: argparse.Namespace) -> int:
    """What is in the store and what is wrong with it: a file not root's, one anybody can write, a store file closed to other
    accounts (outside PRIVATE_OK), another file system mounted inside, leases on or still held. On a one-owner machine what the account
    sees is the account's, the rest root's, and the closed folder is closed. The walk stays on each root's file system and stops at
    PROBLEMS_MAX problems."""
    store = store_dir(args.store)
    bad = []
    one = store_mode.one_owner()
    if one and not store_mode.is_closed(store):
        bad.append(
            f"{store_mode.closed(store)}: not root's alone (0700), and the store in it is the account's: it could write there"
        )
    tops = (
        (*(str(store / rel) for rel in SHOWN), str(own_dir(store, one.uid)))
        if one
        else ()
    )

    def should_be(path: str) -> int:
        if one and any(path == top or path.startswith(top + "/") for top in tops):
            return one.uid
        return OWNER[0]

    if leases_on():
        bad.append(
            f"{LEASES} is not 0: an account can lease the store's files through its view (attach turns leases off)"
        )
    try:
        bad += [
            f"{line}: taken before leases were turned off, it stays until broken or its holder ends (end that process, or reboot)"
            for line in held_leases(store_devices(store))
        ]
    except OSError as error:
        bad.append(f"{LOCKS} could not be read: {error.strerror}")
    count = 0
    for root in (store, Path(f"{store}.a")):
        try:
            device = os.lstat(root).st_dev
        except OSError:
            continue
        # every account's view shows the store; <store>.a/<uid> only to that account, whose own launches built it
        # (nobody else reads a one-owner store, so there no mode shuts anybody out)
        shared = root == store and one is None
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            if len(bad) >= PROBLEMS_MAX:
                break
            for name in [*dirnames, *filenames]:
                p = os.path.join(dirpath, name)
                try:
                    st = os.lstat(p)
                except FileNotFoundError:
                    continue
                count += 1
                if stat.S_ISLNK(st.st_mode):
                    continue
                if st.st_dev != device:
                    bad.append(f"{p}: another file system mounted in the store")
                    with contextlib.suppress(ValueError):
                        dirnames.remove(name)
                elif st.st_uid != should_be(p):
                    bad.append(f"{p}: owner {st.st_uid}")
                elif st.st_mode & 0o002:
                    bad.append(f"{p}: writable by everyone")
                elif (
                    shared
                    and stat.S_ISREG(st.st_mode)
                    and not st.st_mode & 0o004
                    and not (
                        os.path.relpath(p, root) in PRIVATE_OK
                        and stat.S_IMODE(st.st_mode) == 0o600
                    )
                ):
                    bad.append(
                        f"{p}: closed to other accounts (mode {stat.S_IMODE(st.st_mode):o}), but every account reads it through its view"
                    )
                if len(bad) >= PROBLEMS_MAX:
                    break
    print(
        json.dumps(
            {
                "store": str(store),
                "entries": count,
                "problems": bad[:PROBLEMS_MAX],
                "stopped_early": len(bad) >= PROBLEMS_MAX,
            }
        )
    )
    return 1 if bad else 0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--store")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--min-free-gb", type=int, default=0)
    b.add_argument("--xctest-platform")
    b.add_argument("setup_args", nargs="*")
    w = sub.add_parser("remove")
    w.add_argument("--key", required=True)
    w.add_argument("--prefix")
    p = sub.add_parser("publish")
    p.add_argument("--account", required=True)
    p.add_argument("--state")
    p.add_argument("--dry-run", action="store_true")
    m = sub.add_parser("prepare")
    m.add_argument("--account")
    m.add_argument("--uid", type=int)
    m.add_argument(
        "--one-account",
        action="store_true",
        help="keep the store on the disk for this account alone, without idmapped mounts",
    )
    m.add_argument("--others", default="", help="who else has Frostline here: A,B")
    m.add_argument("--team", action="store_true", help="the machine becomes a team's")
    a = sub.add_parser("attach")
    a.add_argument("--account")
    a.add_argument("--uid", type=int)
    a.add_argument("--no-unit", action="store_true")
    d = sub.add_parser("detach")
    d.add_argument("--account")
    d.add_argument("--uid", type=int)
    d.add_argument(
        "--for-good",
        action="store_true",
        help="the account leaves: the folders of its views go too",
    )
    sub.add_parser("check")
    r = sub.add_parser("prune")
    r.add_argument("--uid", type=int, help="only this account's published caches")
    r.add_argument("--account", help="whose state --state names")
    r.add_argument("--state")
    r.add_argument("--prefix")
    r.add_argument("--kits")
    r.add_argument("--dry-run", action="store_true")
    r.add_argument(
        "--active-only",
        action="store_true",
        help="also the caches only the kit before the active one uses",
    )
    r.add_argument(
        "--want-free",
        type=int,
        metavar="BYTES",
        help="remove only when the disk holds less than this and what goes brings it there",
    )
    args = ap.parse_args(argv)
    try:
        store_mode.one_owner()
    except store_mode.BadRecord as error:
        die(
            f"{error}: whether this machine's store is shared cannot be told, so nothing was done"
        )
    return {
        "build": build,
        "remove": remove_runtime,
        "publish": publish,
        "prepare": prepare,
        "attach": attach,
        "detach": detach,
        "check": check,
        "prune": prune,
    }[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
