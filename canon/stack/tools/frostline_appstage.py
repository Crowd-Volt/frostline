"""Build and stage the generic app inventory used by stock and overlay launches."""

import contextlib
import ctypes
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
from collections.abc import Callable, Generator, Mapping
from pathlib import Path
from types import ModuleType
from typing import Any, Protocol, TypedDict

from frostline_errors import Step

GENERIC_KIND = "frostline-generic-simulator-app-input"
STAGE_APP_TREE = "stage-app/1 " + GENERIC_KIND


class FileDigests(Protocol):
    def sha(self, path: Path, /) -> str: ...


class AppEntry(TypedDict, total=False):
    path: str
    mode: int
    kind: str
    target: str
    bytes: int
    sha256: str


def app_inventory(
    src: Path,
    verdicts: FileDigests | None,
    fail: Callable[..., Exception],
) -> list[AppEntry]:
    """the receipt entries of a .app tree (stage_app's inventory; files hashed through the identity-keyed verdict store)"""
    entries = []
    for p in sorted(src.rglob("*")):
        rel = str(p.relative_to(src))
        m = p.lstat()
        if p.name.startswith("._") or p.name == ".DS_Store":
            continue
        e: AppEntry = {"path": rel, "mode": stat.S_IMODE(m.st_mode)}
        if stat.S_ISLNK(m.st_mode):
            e["kind"] = "symlink"
            e["target"] = os.readlink(p)
        elif stat.S_ISDIR(m.st_mode):
            e["kind"] = "directory"
        elif stat.S_ISREG(m.st_mode):
            e["kind"] = "file"
            e["bytes"] = m.st_size
            if verdicts is not None:
                e["sha256"] = verdicts.sha(p)
            else:
                h = hashlib.sha256()
                with open(p, "rb") as f:
                    for b in iter(lambda: f.read(1 << 20), b""):
                        h.update(b)
                e["sha256"] = h.hexdigest()
        else:
            raise fail("usage", f"unsupported entry in the app: {rel}")
        entries.append(e)
    return entries


def content_signature(receipt: Mapping[str, Any]) -> str:
    """What an app is by its files alone, from the hashes its receipt already holds: the same for one build wherever it lies, and
    under any name. A script gets it from its own folder (tests/test_content_signature.py runs these words):

        cd Runner.app && find . -type f ! -name '._*' ! -name .DS_Store -print0 | LC_ALL=C sort -z | xargs -0 sha256sum | sha256sum

    A device build is converted when it is filed, so there the folder's own answer differs."""
    lines = []
    for e in receipt["entries"]:
        if e["kind"] == "file":
            name = "./" + e["path"]
            row = f"{e['sha256']}  {name}\n"
            if "\\" in name or "\n" in name:  # as sha256sum writes such a name
                name = name.replace("\\", "\\\\").replace("\n", "\\n")
                row = f"\\{e['sha256']}  {name}\n"
            lines.append((os.fsencode(e["path"]), os.fsencode(row)))
    return hashlib.sha256(b"".join(row for _, row in sorted(lines))).hexdigest()


def find_filed(path: str | Path, build: str) -> Path | None:
    """Where BUILD lies, the build the core filed at PATH in the app registry for this launch (appstore.buildOf: the folder's
    inode and change time; "" is a launch by name, which takes what is filed now). A folder name is all the registry goes by,
    and every Flutter app is a Runner.app: another `up` may have filed its own since. The core has then moved this one aside,
    still the same folder (appstore.aside). None: it is in neither place. Without the install lock it may move at any moment."""
    app = Path(path)
    if not build:
        return app
    aside = app.parent / f".removed-{build}" / app.name
    for tree in (app, aside):
        try:
            now = os.stat(tree, follow_symlinks=tree is app)
        except OSError:
            continue
        # the move aside gave the folder a new change time: there it goes by the name the core called it, and its inode
        if f"{now.st_ino:x}" == build.partition("-")[0] and (
            tree is aside or build == f"{now.st_ino:x}-{now.st_ctime_ns:x}"
        ):
            return tree
    return None


def launch_tree(path: str | Path) -> Path | None:
    """The folder of this launch's app at PATH, for what is read of it before its copy is made: under the name another build may
    lie by now. None: its own is gone, and the copy says so."""
    import frostline_human as H

    if H.OWN_COPY:
        return Path(H.OWN_COPY[0]) / "expanded" / Path(path).name
    return find_filed(path, H.FILED_BUILD)


def filed_tree(path: str | Path, build: str, fail: Callable[..., Exception]) -> Path:
    """find_filed, and a build that is gone is refused. The caller holds the install lock over this and the copy, so what is
    found is what is copied."""
    if (tree := find_filed(path, build)) is not None:
        return tree
    from frostline_human import app_info

    app = Path(path)
    other = (app_info(app) or {}).get("bundle_id") or "none"
    raise fail(
        "busy",
        f"another launch or add filed its own build as {app.stem} before this one had copied the app it was given "
        f"(there now: {other}); nothing was started",
        next=Step(
            hint="type the same command again"
        ),  # the core, which knows the caller's folder, says more (launchFailure)
        filed_now=other,
    )


def own_copy(
    staging: Path, copy: tuple[str, str], fail: Callable[..., Exception]
) -> tuple[Path, dict[str, Any]]:
    """The copy another launch made of its app, for a launch that starts that very build (a fork, a device that starts again).
    COPY is the folder and the receipt's sha256, as the session's record names them. Answers the folder and its receipt, and
    refuses when it is gone, or is a device's live slot that was given another build since."""
    d, digest = Path(copy[0]), copy[1]
    try:  # read once: a live slot can be swapped at any moment
        body = b"" if d.is_symlink() else (d / "receipt.json").read_bytes()
    except OSError:
        body = b""
    if d.parent != staging or hashlib.sha256(body).hexdigest() != digest:
        raise fail(
            "not-found",
            "the build that device was started with is not on this machine any more; nothing was started",
            next=Step(
                "app",
                "list",
                hint="up with a name of it starts the build that is filed under that name now",
            ),
        )
    return d, json.loads(body)


def stage_app(
    path: str | Path,
    staging: Path,
    verdict_helper: ModuleType | None,
    remove: Callable[[Path], None],
    fail: Callable[..., Exception],
    tree: Path | None = None,
    still: Callable[[], bool] | None = None,
) -> tuple[Path, str, dict[str, object]]:
    """lab 2 wave 1 (H11): stage a simulator .app as a generic app input for the runner (P75): APPS/<bundle id>-<digest>/
    receipt.json + expanded/<Name>.app (a copy; the source is only read). The receipt lists every entry (path, kind, mode,
    bytes, sha256, symlink target) the way the lab fixture's receipt does; bundle id and executable come from
    Info.plist. An existing staging dir with the same inventory is reused. TREE is where the app filed at PATH lies
    (filed_tree) when that is not PATH: the copy is the one PATH would have given. STILL says, once all is copied, that TREE was
    not swapped meanwhile."""
    aside = tree is not None and Path(tree) != Path(path)
    src = Path(path).resolve(strict=not aside)
    tree = Path(tree) if tree is not None and aside else src
    if not tree.is_dir() or src.suffix != ".app":
        raise fail("usage", f"--app must name a .app directory: {src}")
    from frostline_human import read_app_plist

    info = read_app_plist(tree) or {}
    bid, exe = info.get("CFBundleIdentifier"), info.get("CFBundleExecutable")
    if not bid or not exe or not (tree / exe).is_file():
        raise fail(
            "usage",
            "Info.plist lacks CFBundleIdentifier/CFBundleExecutable or the executable is missing",
            bundle_id=bid,
            executable=exe,
        )
    # Check the source tree before opening the full on-disk digest store.
    # It goes by the path, where another build lies by now when this one is aside.
    trees = verdict_helper.trees() if verdict_helper and not aside else None
    tree_name = f"stage-app:{src}"
    before = None
    if trees is not None:
        hit, before = trees.tree_lookup(tree_name, STAGE_APP_TREE, src)
        if isinstance(hit, dict):
            name, cached_digest = hit.get("dir"), hit.get("digest")
            if (
                isinstance(name, str)
                and name not in ("", ".", "..")
                and "/" not in name
            ):
                d = staging / name
                try:
                    cached = (d / "receipt.json").read_bytes()
                except OSError:
                    pass
                else:
                    if hashlib.sha256(cached).hexdigest() == cached_digest:
                        return d, cached_digest, json.loads(cached)

    def remember(d: Path, digest: str) -> None:
        if (
            trees is not None
            and before is not None
            and trees.tree_record(
                tree_name,
                STAGE_APP_TREE,
                src,
                before,
                {"digest": digest, "dir": d.name},
            )
        ):
            trees.flush()

    verdicts = verdict_helper.store() if verdict_helper else None
    entries = app_inventory(tree, verdicts, fail)
    receipt = {
        "kind": GENERIC_KIND,
        "app": str(src),
        "app_name": src.name,
        "bundle_id": bid,
        "executable": exe,
        "version": info.get("CFBundleShortVersionString"),
        "minimum_os": info.get("MinimumOSVersion"),
        "platforms": info.get("CFBundleSupportedPlatforms"),
        "entries": entries,
        "embedded_js_bundle": any(e["path"] == "main.jsbundle" for e in entries),
        "note": "staged by frostline up --app (lab 2 wave 1 H11); app bytes unchanged",
    }
    if verdict_helper:
        verdict_helper.flush()
    body = (json.dumps(receipt, indent=1, sort_keys=True) + "\n").encode()
    digest = hashlib.sha256(body).hexdigest()
    safe_bundle = re.sub(r"[^0-9A-Za-z.-]", "_", bid)
    d = staging / f"{safe_bundle}-{digest[:12]}"
    if holds(d, digest):  # read once: a cleanup may take it between a look and a read
        remember(d, digest)
        return d, digest, receipt
    import frostline_sessions as SS

    # named by pid and pidfs inode, by which a kit before the lock judges a stager live (a pidfd, never /proc: #2134 B')
    tmp = staging / f".stage-{os.getpid()}-{SS.pidfs_inode(os.getpid()) or 0}"
    making = lock_folder(tmp, remove)
    try:
        (tmp / "expanded").mkdir()
        shutil.copytree(
            tree,
            tmp / "expanded" / src.name,
            symlinks=True,
            copy_function=shutil.copy2,
            ignore=shutil.ignore_patterns("._*", ".DS_Store"),
        )  # canon4.10: as in the receipt
        for e in entries:  # copytree keeps modes; re-check the inventory against the receipt before it is used
            q = tmp / "expanded" / src.name / e["path"]
            assert stat.S_IMODE(q.lstat().st_mode) == e["mode"], e["path"]
        if still is not None and not still():
            raise fail(
                "busy",
                "that device was given another build while its app was copied; nothing was started",
                next=Step(hint="type the same command again"),
            )
        (tmp / "receipt.json").write_bytes(body)
        over = put_copy(tmp, d, digest)
    except BaseException:
        with contextlib.suppress(OSError):  # a full disk gets its room back
            remove(tmp)
        raise
    finally:
        # before the slow part: the lock went with the folder to D, where the launches that share the copy want to hold it
        fcntl.flock(making, fcntl.LOCK_UN)
        os.close(making)
    if over.exists():
        with contextlib.suppress(FileNotFoundError):  # a sweep was first
            remove(over)
    remember(d, digest)
    return d, digest, receipt


def lock_folder(tmp: Path, remove: Callable[[Path], None]) -> int:
    """Make TMP and lock it for as long as a copy is made in it: what ended launches left behind is swept by others
    (frostline_core._sweep_unfinished), and a lock tells the two apart on every kernel. Answers the lock's descriptor."""
    while True:
        if tmp.exists():
            remove(tmp)
        tmp.mkdir(parents=True)
        fd = os.open(tmp, os.O_RDONLY | os.O_DIRECTORY)
        fcntl.flock(fd, fcntl.LOCK_EX)
        with contextlib.suppress(FileNotFoundError):  # a sweep came between the two
            if os.path.samestat(os.fstat(fd), os.stat(tmp)):
                return fd
        os.close(fd)


def holds(d: Path, digest: str) -> bool:
    """whether the copy at D is there and is the one whose receipt has this sha256"""
    try:
        body = (d / "receipt.json").read_bytes()
    except OSError:
        return False
    return hashlib.sha256(body).hexdigest() == digest


def put_copy(tmp: Path, d: Path, digest: str) -> Path:
    """Move the finished copy TMP to its place D. Launches of one build finish theirs together: the first stays and the others use it.
    A copy that holds is never touched, as another launch's device starts from it. One that does not (its receipt was lost) is moved
    out of the way whole, never emptied in its place. Answers what is left to remove: TMP, or where the broken copy is now."""
    gone = tmp.with_name(tmp.name + "-old")
    with one_at_a_time(d.parent):
        if holds(d, digest):
            return tmp
        if d.exists():
            os.rename(d, gone)
        os.rename(tmp, d)
        return gone


@contextlib.contextmanager
def one_at_a_time(staging: Path) -> Generator[None]:
    """Whoever puts a copy in another's place in STAGING does it in here, for as long as two renames take"""
    place = os.open(staging, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(place, fcntl.LOCK_EX)
        yield
    finally:
        # not by the close alone: a process that was forked meanwhile has the descriptor too
        fcntl.flock(place, fcntl.LOCK_UN)
        os.close(place)


def exchange(a: Path, b: Path) -> bool:
    """Swap what the names A and B stand for, in one step (renameat2, RENAME_EXCHANGE). False when nothing was swapped: one of them is not
    there, or the C library, the kernel or the file system has no such step"""
    try:
        call = ctypes.CDLL(None).renameat2
    except AttributeError:
        return False
    return bool(call(-100, os.fsencode(a), -100, os.fsencode(b), 2) == 0)  # AT_FDCWD


def swap_slot(nxt: Path, slot: Path) -> None:
    """Put the finished copy NXT in the place of the one in SLOT, which a phone may run from. In one step, and NXT is then the name of the
    former copy: a process that is killed at any moment leaves a slot. Where there is no such step it takes two renames and the former
    copy is .SLOT.old-PID. One that is killed between them leaves no slot, and frostline_core._sweep_unfinished puts the former one back."""
    gone = slot.with_name(f".{slot.name}.old-{os.getpid()}")
    with one_at_a_time(slot.parent):
        if exchange(nxt, slot):
            return
        moved = False
        with contextlib.suppress(FileNotFoundError):  # none yet, or `gc` took it
            os.rename(slot, gone)
            moved = True
        try:
            os.rename(nxt, slot)
        except BaseException:
            if moved:
                os.rename(gone, slot)
            raise
