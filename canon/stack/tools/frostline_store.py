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
             A key a stable simulator root or a launch still has mounted in the account's namespace is refused (the mount would
             follow the rename and show root's files): the installer ends those first.
  attach     the account's views: <store>.d/<uid> (the store) and <store>.d/<uid>.own (its published layers), idmapped read-only bind mounts (root -> the account's ids). Inside
             it every file shows as the account's own, with the mode it was built with: the runtime's checks of its layers
             (owned by the user, receipts 0600, views 0700) hold unchanged, while nothing can be written through it by anyone. One
             systemd unit per account (frostline-store@UID.service) makes it at boot, before the account's manager starts.
  detach     the reverse (an account removed from the box).
  check      what is in the store, and whether anything under it is writable by anyone but root.

A kit update runs `build` again (derive makes what the new kit needs; what is unchanged stays) and `publish` for the account.
Nothing here is ever copied: a copy of a built layer has other inodes and its seal no longer matches (REPORT-tenancy-p0 §9.5).
"""

import argparse
import json
import os
import pwd
import re
import secrets
import shutil
import stat
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import NoReturn

DEFAULT_STORE = "/var/lib/frostline-store"
POINTER = Path("/etc/frostline/store")
STATE_TARGET = "/var/lib/frostline"
HEX64 = re.compile(r"[0-9a-f]{64}")
KEYED = ("protected/views", "protected/dyld")
BUILD_UMASK = 0o002  # the builders were written for the service user's umask: they record the modes they intend (setup, derive)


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
    """The store root and its fixed folders, root's, 0755. The pointer file the launcher reads."""
    for rel in ("", "cache", "protected", "protected/views", "protected/dyld"):
        d = store / rel
        d.mkdir(mode=0o755, exist_ok=True)
        os.chmod(d, 0o755)
        os.chown(d, 0, 0)
    POINTER.parent.mkdir(mode=0o755, exist_ok=True)
    tmp = POINTER.with_name(".store.tmp")
    tmp.write_text(f"{store}\n")
    os.chmod(tmp, 0o644)
    os.replace(tmp, POINTER)


def build(args: argparse.Namespace) -> int:
    """frostline setup as root, in place. The mount namespace is root's own (no user namespace): STATE is the store, at the path
    every account sees it at, so keys that contain the state path are the same for all of them."""
    require_root()
    store = store_dir(args.store)
    ensure_store(store)
    kit = kit_dir()
    env = dict(
        os.environ,
        FROSTLINE_HOME=str(kit),
        FROSTLINE_STATE=STATE_TARGET,
        FROSTLINE_OUTPUT="human",
    )
    for name in ("SUDO_USER", "SUDO_UID", "SUDO_GID", "SUDO_COMMAND"):
        env.pop(name, None)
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
        ],
    ]
    script = f'set -e; mount --bind "$1" {STATE_TARGET}; umask {BUILD_UMASK:03o}; cd /; "${{@:2}}"'
    rc = 0
    for cmd in steps:
        rc = subprocess.run(
            ["/usr/bin/unshare", "-m", "bash", "-c", script, "_", str(store)] + cmd,
            env=env,
        ).returncode
        if rc:
            break
    if rc:
        die(f"setup failed (rc {rc})", rc)
    normalize(store)
    print(json.dumps({"ok": True, "store": str(store)}))
    return 0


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
            os.chown(d, 0, 0)
    for rel in ("machine.json",):
        if (store / rel).is_file():
            os.chmod(store / rel, 0o644)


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
)  # what a published tree belongs to; the tests, which cannot chown, set their own ids
MAX_DEPTH = 200  # deeper than any real view; a tree of folders thousands deep is an attack on the walker
MAX_ENTRIES = 3_000_000


def lock_entry(fd: int, dev: int, is_dir: bool) -> int:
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
        or (not is_dir and after.st_nlink != 1)
    ):
        raise Unsafe("an entry could not be made root's and closed to others")
    return final


def list_names(fd: int, room: int) -> list[str]:
    """The names in the folder open on fd, at most room + 1 of them (one more than the walk may still take: memory stays bounded)."""
    import itertools

    with os.scandir(fd) as entries:
        return [e.name for e in itertools.islice(entries, room + 1)]


def lock_tree(dfd: int, dev: int) -> int:
    """Make the folder open on dfd and everything below it root's, through descriptors only (no path is followed), without recursion.
    A folder is made root's and closed to others before it is listed, so its entries cannot change while root reads them, and gets its
    mode when its children are done. A regular file with other links, a device, a socket or a pipe is refused; so is a tree deeper than
    MAX_DEPTH or with more than MAX_ENTRIES. -> the number of entries."""
    count = 1
    stack: list[
        tuple[int, list[str], bool, int]
    ] = []  # fd, names left, we own the fd, mode to end with
    try:
        final = lock_entry(dfd, dev, True)
        stack.append((dfd, list_names(dfd, MAX_ENTRIES), False, final))
        while stack:
            fd, names, owned, final = stack[-1]
            if not names:
                stack.pop()
                os.fchmod(fd, final)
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
                        (child, list_names(child, MAX_ENTRIES - count), True, mode)
                    )
                except BaseException:
                    os.close(child)
                    raise
            elif stat.S_ISLNK(entry.st_mode):
                os.chown(name, 0, 0, dir_fd=fd, follow_symlinks=False)
            elif stat.S_ISREG(entry.st_mode):
                child = os.open(name, FILEFLAGS, dir_fd=fd)
                try:
                    held = os.fstat(child)
                    if (
                        (held.st_dev, held.st_ino) != (entry.st_dev, entry.st_ino)
                        or held.st_nlink != 1
                        or not stat.S_ISREG(held.st_mode)
                    ):
                        raise Unsafe(
                            f"{name}: not one plain file of this tree (links: {held.st_nlink})"
                        )
                    lock_entry(child, dev, False)
                finally:
                    os.close(child)
            else:
                raise Unsafe(f"{name}: not a file, folder or link")
    finally:
        for fd, _, owned, _ in stack:
            if owned:
                os.close(fd)
    return count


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


def refresh_view_identity(view: Path) -> None:
    """A view records the identity of its tree (mode, inode, size, mtime and ctime of every entry) when it is built, and a check
    20 s into every launch compares it again and revokes the view (the app stops) when it differs. Making the files root's changes
    their ctime, so the record is made again here, after the move, with the builders' own function; nothing else in the view is touched.
    Everything is opened below the view's descriptor without following a link: a `record.json` or `runtime-resources` that is a link
    (or anything but one plain root-owned entry) refuses the view."""
    verdicts, view_cache = runtime_module("verdicts"), runtime_module("view_cache")
    import tempfile

    vfd = open_chain(view, 0)
    try:
        resources = os.lstat("runtime-resources", dir_fd=vfd)
        if not stat.S_ISDIR(resources.st_mode) or resources.st_uid != 0:
            raise Unsafe("runtime-resources is not a folder of the view")
        rfd = os.open(
            "record.json",
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
            dir_fd=vfd,
        )
        try:
            held = os.fstat(rfd)
            if (
                not stat.S_ISREG(held.st_mode)
                or held.st_uid != 0
                or held.st_size > 1 << 28
            ):
                raise Unsafe("record.json is not one plain file of the view")
            with os.fdopen(os.dup(rfd), "rb") as handle:
                doc = json.loads(handle.read())
        finally:
            os.close(rfd)
        if not isinstance(doc, dict):
            raise Unsafe("record.json is not a JSON object")
        with tempfile.TemporaryDirectory() as scratch:
            store = verdicts.Store(Path(scratch), [], read_only=True)
            identity, entries = view_cache._link_tolerant(store.tree_identity)(
                view / "runtime-resources"
            )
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
            os.fchown(out.fileno(), 0, 0)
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


def own_dir(store: Path, uid: int) -> Path:
    """Where the views and dyld caches an account built are kept once published: a folder of its own beside the store, mounted into
    that account's namespace only (never another's: what one account built is not something another account's devices may run)."""
    return Path(f"{store}.a/{uid}")


def ensure_own(store: Path, uid: int) -> None:
    """The account's published folder (root's, 0700; the idmapped view shows it as the account's own). It belongs to the NAME the uid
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
            if os.path.ismount(view):
                subprocess.run(["/usr/bin/umount", str(view)], check=False)
        mine.rename(top / f".retired-{uid}-{secrets.token_hex(4)}")
    for rel in ("", "protected", *KEYED):
        d = mine / rel
        d.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(d, 0o700)
        os.chown(d, 0, 0)
    marker.write_text(name + "\n")
    stage = top / ".stage"
    stage.mkdir(mode=0o700, exist_ok=True)
    os.chmod(stage, 0o700)
    os.chown(stage, 0, 0)


def refresh_namespace(uid: int) -> None:
    """What was published or attached for the account is mounted into its live namespace: its core and devices, which run in it, see the new
    keys at once and nothing is replaced. Best effort: the service may not run (boot, a box without it)."""
    try:
        import frostline_nsproto

        frostline_nsproto.call("ns.refresh", {"uid": uid}, timeout=60)
    except Exception:  # noqa: BLE001
        pass


def publish(args: argparse.Namespace) -> int:
    """Move the views and caches an account built into ITS OWN published folder (own_dir). Root acts on a tree the account (and any
    device code that runs as it) could write a moment ago, so each key is renamed into a folder only root can enter, made root's there
    through descriptors opened without following links (lock_tree), and given its name only after that succeeded; anything unusual
    refuses that key. Run it with the account's devices down: a descriptor an account process holds open on a file it wrote keeps its
    write access to that file (inside that account's own published layers, never another account's)."""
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
    ensure_own(store, uid)
    moved, skipped, refused = [], [], {}
    try:
        sfd = open_chain(state, uid)
    except Unsafe as error:
        die(str(error))
    import fcntl

    lock = os.open(f"{store}.a/.lock", os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
    fcntl.flock(lock, fcntl.LOCK_EX)  # two publishes must not meet
    import frostline_nsd

    live, here = namespace_mounts(uid), frostline_nsd.mountinfo_rows()
    stagefd = os.open(f"{store}.a/.stage", DIRFLAGS)
    for leftover in os.listdir(stagefd):
        remove_tree(stagefd, leftover)
    try:
        account = os.fstat(sfd).st_uid
        pfd = os.open("protected", DIRFLAGS, dir_fd=sfd)
    except OSError as error:
        die(f"{state}/protected: {error.strerror}")
    for rel in KEYED:
        kind = rel.split("/")[1]
        try:
            kfd = os.open(kind, DIRFLAGS, dir_fd=pfd)
            dfd = open_chain(own_dir(store, uid) / rel, 0)
        except (OSError, Unsafe):
            continue
        try:
            if os.fstat(kfd).st_uid != account:
                continue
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
                    if os.fstat(dfd).st_dev != entry.st_dev:
                        die(
                            f"{state} and the store {store} are on different file systems: a layer cannot move (a copy is not what its seal was made for)"
                        )
                    source = os.path.realpath(f"/proc/self/fd/{kfd}") + "/" + name
                    if mounts_under(source):
                        refused[key] = "a mount inside the key"
                        continue
                    users = namespace_users(source, live, here, os.stat(source).st_dev)
                    if users:
                        refused[key] = (
                            "in use in the account's namespace by "
                            + "; ".join(users)
                            + ": a mount follows the rename and would then "
                            "show root's files. End what uses it (frostline down --all, as the account) and publish again"
                        )
                        continue
                    try:
                        os.lstat(name, dir_fd=dfd)
                        skipped.append(key)
                        continue
                    except FileNotFoundError:
                        pass
                    if args.dry_run:
                        moved.append(key)
                        continue
                    os.rename(name, name, src_dir_fd=kfd, dst_dir_fd=stagefd)
                    try:
                        tfd = os.open(name, DIRFLAGS, dir_fd=stagefd)
                        try:
                            lock_tree(tfd, os.fstat(stagefd).st_dev)
                        finally:
                            os.close(tfd)
                    except (Unsafe, OSError, RecursionError) as error:
                        refused[key] = str(error)
                        if not remove_tree(stagefd, name):
                            refused[key] += " (left in the staging folder)"
                        continue
                    if rel == "protected/views":
                        try:
                            refresh_view_identity(Path(f"{store}.a/.stage") / name)
                        except (
                            OSError,
                            ValueError,
                            KeyError,
                            Unsafe,
                            SystemExit,
                            RecursionError,
                        ) as error:
                            refused[key] = f"identity: {error}"
                            if not remove_tree(stagefd, name):
                                refused[key] += " (left in the staging folder)"
                            continue
                    os.rename(name, name, src_dir_fd=stagefd, dst_dir_fd=dfd)
                    os.mkdir(name, 0o700, dir_fd=kfd)  # the account's mount point stays
                    os.chown(
                        name,
                        account,
                        os.fstat(kfd).st_gid,
                        dir_fd=kfd,
                        follow_symlinks=False,
                    )
                    moved.append(key)
                except (OSError, RecursionError) as error:
                    refused[key] = f"{type(error).__name__}: {error}"
        finally:
            os.close(kfd)
            os.close(dfd)
    os.close(pfd)
    os.close(sfd)
    os.close(stagefd)
    os.close(lock)
    print(
        json.dumps(
            {
                "ok": not refused,
                "published": moved,
                "already_there": skipped,
                "refused": refused,
                "dry_run": bool(args.dry_run),
            }
        )
    )
    if moved and not args.dry_run:
        refresh_namespace(uid)
    return 1 if refused else 0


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


def view_dir(store: Path, uid: int, own: bool = False) -> Path:
    return Path(f"{store}.d/{uid}" + (".own" if own else ""))


def is_view(view: Path, source: Path) -> bool:
    """True when `view` is already the read-only idmapped bind of exactly `source` (not of an older folder of that name)."""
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
        "idmapped" in options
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


def attach(args: argparse.Namespace) -> int:
    require_root()
    uid, gid = resolve_uid(args)
    if uid == 0:
        die("root needs no view")
    store = store_dir(args.store)
    ensure_store(store)
    ensure_own(store, uid)
    views = []
    for own in (False, True):
        source = own_dir(store, uid) if own else store
        view = view_dir(store, uid, own)
        view.parent.mkdir(mode=0o755, exist_ok=True)
        os.chmod(view.parent, 0o755)
        view.mkdir(mode=0o755, exist_ok=True)
        if not is_view(view, source):
            if os.path.ismount(view):
                subprocess.run(["/usr/bin/umount", str(view)], check=False)
            rc = subprocess.run(
                [
                    "/usr/bin/mount",
                    "--bind",
                    "-o",
                    f"ro,X-mount.idmap=u:0:{uid}:1 g:0:{gid}:1",
                    str(source),
                    str(view),
                ]
            ).returncode
            if rc:
                die(
                    f"could not make {view} (mount rc {rc}): idmapped mounts need Linux 5.12 and util-linux 2.39",
                    rc,
                )
            subprocess.run(
                ["/usr/bin/mount", "--make-private", str(view)], check=False
            )  # a mount made inside a key must not travel into the store's views
        views.append(str(view))
    if not args.no_unit:
        unit = Path("/etc/systemd/system") / (UNIT % uid)
        text = UNIT_TEXT % {
            "uid": uid,
            "tool": "/opt/frostline/stack/tools/frostline_store.py",
        }
        if not unit.exists() or unit.read_text() != text:
            unit.write_text(text)
            subprocess.run(["/usr/bin/systemctl", "daemon-reload"], check=False)
        subprocess.run(
            ["/usr/bin/systemctl", "enable", UNIT % uid],
            check=False,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    if args.no_unit is False:  # the installer's call, not the boot unit's
        refresh_namespace(uid)
    print(json.dumps({"ok": True, "views": views}))
    return 0


def detach(args: argparse.Namespace) -> int:
    require_root()
    uid, _ = resolve_uid(args)
    store = store_dir(args.store)
    for own in (True, False):
        view = view_dir(store, uid, own)
        if os.path.ismount(view):
            subprocess.run(["/usr/bin/umount", str(view)], check=False)
    print(json.dumps({"ok": True, "view": str(view_dir(store, uid))}))
    return 0


def check(args: argparse.Namespace) -> int:
    store = store_dir(args.store)
    bad = []
    count = 0
    for root in (store, Path(f"{store}.a")):
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            for name in dirnames + filenames:
                p = os.path.join(dirpath, name)
                st = os.lstat(p)
                count += 1
                if st.st_uid != 0 and not stat.S_ISLNK(st.st_mode):
                    bad.append(f"{p}: owner {st.st_uid}")
                elif st.st_mode & 0o002 and not stat.S_ISLNK(st.st_mode):
                    bad.append(f"{p}: writable by everyone")
                if len(bad) >= 20:
                    break
    print(json.dumps({"store": str(store), "entries": count, "problems": bad[:20]}))
    return 1 if bad else 0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--store")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--min-free-gb", type=int, default=0)
    b.add_argument("setup_args", nargs="*")
    p = sub.add_parser("publish")
    p.add_argument("--account", required=True)
    p.add_argument("--state")
    p.add_argument("--dry-run", action="store_true")
    a = sub.add_parser("attach")
    a.add_argument("--account")
    a.add_argument("--uid", type=int)
    a.add_argument("--no-unit", action="store_true")
    d = sub.add_parser("detach")
    d.add_argument("--account")
    d.add_argument("--uid", type=int)
    sub.add_parser("check")
    args = ap.parse_args(argv)
    return {
        "build": build,
        "publish": publish,
        "attach": attach,
        "detach": detach,
        "check": check,
    }[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
