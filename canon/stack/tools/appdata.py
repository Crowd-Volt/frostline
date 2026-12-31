#!/usr/bin/env python3
"""canon4.25 goal 1: save a launch's application home as the app's data on its device (root's rule: app data persists across
`down`/`up` and reboots, as on the simulator).

    appdata.py save PREFIX STORE [--control DIR]
                                     run.sh, when the launch ends (processes stopped, before the prefix tmpfs is unmounted)
    appdata.py save PREFIX STORE --periodic --control DIR
                                     canon4.26: the supervisor, every FROSTLINE_APP_DATA_PERIOD s (default 300) while the app
                                     runs, so a session killed without its teardown keeps a recent save (a live copy: files that
                                     vanish mid-copy are skipped). Saves are serialized by store_lock(STORE).

canon4.36 (lab 2 t104): every writer of a store (these saves, `frostline state clear`, --clear-state, push-file) holds
store_lock(STORE), a lock file next to the store, so clearing (which renames the store aside) cannot race a save. The teardown
save leaves CONTROL/appdata-final (lab 3 v163: the launch's host-owned R/control/<run name>/, given with --control; the device
can write PREFIX); a periodic save that gets the lock after it (or once run.sh wrote CONTROL/teardown), or that has no
--control, does nothing, so a late periodic copy never replaces the final one. A crash between the two renames below leaves home.old and no
home; the next save (and the runner's restore) takes home.old back instead of losing it.

PREFIX/Users/runner is copied to STORE/home.new, which then replaces STORE/home (the old tree is moved aside first, so a reader
sees the old or the new tree, never half of one); STORE/meta.json records when and how much (its bytes count the app's own
caches in STORE/geo-cache too: the store's size is all the app keeps). tmp/ is not kept (CoreSimulator
clears it at boot), nor sockets, FIFOs or device nodes. Nothing is saved when PREFIX/.frostline-appdata.json is missing (the
runner never got to restore) or says the restore was skipped (the saved tree stays as it was rather than being replaced by a
fresh home). What the app closed to itself (chmod) is saved at the end of the launch, not by a periodic save; an entry that cannot be
read is left out, stays as the save before has it, and the receipt names it (left_out). What `frostline device accessibility` set is not
kept: the saved copy has the values from before it (undo_settings).
One JSON line on stdout.
"""
import contextlib
import errno
import fcntl
import json
import os
import plistlib
import shutil
import stat
import sys
import time
from collections.abc import Generator
from pathlib import Path

if __name__ == '__main__':
    from frostline_resident import protect_dumpability

    protect_dumpability()


import frostline_cow  # noqa: E402
import frostline_mount  # noqa: E402
import frostline_openat  # noqa: E402
from frostline_errors import Step  # noqa: E402


def _meta(fd: int, dst: str, st: os.stat_result) -> None:
    """mode, times and extended attributes of the source FD onto DST (what copy2/copystat kept)"""
    with contextlib.suppress(OSError):
        for name in os.listxattr(fd):
            with contextlib.suppress(OSError):
                os.setxattr(dst, name, os.getxattr(fd, name), follow_symlinks=False)
    os.chmod(dst, stat.S_IMODE(st.st_mode))
    os.utime(dst, ns=(st.st_atime_ns, st.st_mtime_ns))


class _LeftOut(Exception):
    """an entry of the home that this save cannot take, or may not: the rest is saved, and the receipt names it"""


@contextlib.contextmanager
def _open_to_read(dfd: int, name: str, st: os.stat_result, counts: dict) -> Generator[int, None, None]:
    """NAME of the guest folder DFD, open to read. A file or folder that the app closed to itself (chmod) is opened to it while the copy
    reads it, so that the stored one can be read too, and has its own mode again after: one such file kept every save from being made.
    The name is looked up once: the mode is changed and the entry read through that descriptor, and only when it is the plain file or folder
    that ST saw, the account's own, on the home's file system and under no second name, which could be a file outside the home.
    Only when the launch is over: a running app could see the other mode, or change it and have its change undone."""
    directory, own = stat.S_ISDIR(st.st_mode), stat.S_IMODE(st.st_mode)
    need = 0o500 if directory else 0o400
    if own & need == need:
        fd = frostline_openat.open_beneath(dfd, name, os.O_RDONLY | (os.O_DIRECTORY if directory else os.O_NONBLOCK))
        try:
            yield fd
        finally:
            os.close(fd)
        return
    if counts['live']:
        raise _LeftOut
    at = os.open(name, os.O_PATH | os.O_NOFOLLOW | os.O_CLOEXEC, dir_fd=dfd)
    try:
        now, held = os.fstat(at), f'/proc/self/fd/{at}'
        if (now.st_dev, now.st_ino, stat.S_IFMT(now.st_mode)) != (st.st_dev, st.st_ino, stat.S_IFMT(st.st_mode)):
            raise OSError(errno.ELOOP, 'swapped since it was listed', name)
        if now.st_uid != os.geteuid() or now.st_dev != counts['dev'] or (not directory and now.st_nlink != 1):
            raise _LeftOut
        try:
            try:
                os.chmod(held, own | need)
                fd = os.open(held, os.O_RDONLY | os.O_CLOEXEC | (os.O_DIRECTORY if directory else os.O_NONBLOCK))
            except PermissionError:
                raise _LeftOut from None
            try:
                yield fd
            finally:
                os.close(fd)
        finally:
            with contextlib.suppress(OSError):
                os.chmod(held, own)
    finally:
        os.close(at)


def _older_copy(home: int, new: Path, name: str) -> bool:
    """What a save left out stays as the last save has it: NAME of the saved home open on HOME, into the tree NEW, its files under a second
    name. No link in the saved home is followed, which the app made. Whether there was one."""
    try:
        fd = frostline_openat.open_beneath(home, name, os.O_RDONLY | os.O_NONBLOCK)
    except OSError:
        return False
    try:
        mode, held = os.fstat(fd).st_mode, f'/proc/self/fd/{fd}'
        if stat.S_ISDIR(mode):
            shutil.copytree(held, new / name, symlinks=True, copy_function=os.link)
        elif stat.S_ISREG(mode):
            os.link(held, new / name, src_dir_fd=fd)   # with a descriptor Python asks for the link to be followed: to the file that is open
        return stat.S_ISDIR(mode) or stat.S_ISREG(mode)
    finally:
        os.close(fd)


SAVE_MAX = 4 << 30   # data bytes a save copies: more than the prefix tmpfs (3.6 GB) holds, so more than restore takes back
SAVE_DEPTH = 128     # folder levels; a deeper tree is the guest's, not an app's
ENTRY_COST = 4096    # what each saved entry counts toward SAVE_MAX at least (a folder or link costs a block on disk)
REFUSED = (errno.ELOOP, errno.ENOTDIR, errno.EINVAL, errno.ENXIO)   # swapped since listed: link/file/folder/socket


class TooBig(Exception):
    """the home holds more than SAVE_MAX data bytes: the save stops and the stored tree stays as it was"""


def _copy(dfd: int, dst: str, counts: dict, top: bool = False, depth: int = 0) -> None:
    """the guest folder DFD (an fd: the prefix is the device's) into DST; every entry opened beneath DFD without
    following a link, so a folder swapped for a link to a host tree, before or during a live copy, is never copied"""
    if not top:
        os.mkdir(dst, 0o700)
    for name in os.listdir(dfd):
        d = os.path.join(dst, name)
        _charge(counts, ENTRY_COST)
        try:
            if top and name == 'tmp':   # CoreSimulator clears it at boot
                os.mkdir(d, 0o700)
            else:
                _entry(dfd, name, d, counts, depth)
        except FileNotFoundError:   # canon4.26: a live (periodic) copy: the entry went meanwhile
            counts['vanished'] = counts.get('vanished', 0) + 1
        except _LeftOut:
            counts.setdefault('left_out', []).append(os.path.relpath(d, counts['new']))
        except OSError as e:
            if e.errno not in REFUSED:
                raise
            counts['refused'] = counts.get('refused', 0) + 1
    if not top:   # the store's own home.new stays 0700
        with contextlib.suppress(FileNotFoundError):
            _meta(dfd, dst, os.fstat(dfd))


def _charge(counts: dict, n: int) -> None:
    counts['bytes'] += n
    if counts['bytes'] > SAVE_MAX:
        raise TooBig


def _data(src: int, out: int, size: int, counts: dict) -> None:
    """the data extents of SRC (SEEK_DATA/SEEK_HOLE) into OUT, holes left holes: a sparse file costs the store only its
    data, and every data byte counts toward SAVE_MAX"""
    pos = 0
    while pos < size:
        try:
            start = os.lseek(src, pos, os.SEEK_DATA)
        except OSError as e:
            if e.errno == errno.ENXIO:   # only a hole is left
                break
            raise
        end = min(os.lseek(src, start, os.SEEK_HOLE), size)
        _charge(counts, max(0, end - start))
        while start < end:
            chunk = os.pread(src, min(1 << 20, end - start), start)
            if not chunk:
                break
            os.pwrite(out, chunk, start)
            start += len(chunk)
        pos = end
    os.ftruncate(out, size)


def _held(store: Path) -> dict[tuple[int, int], str | None]:
    """(st_dev, st_ino) of the app's cache folders in STORE that a phone may be using in its home (frostline_mount `hold`) -> the name in it
    that stays the phone's own"""
    out = {}
    for kept, _, own in frostline_mount.HELD_CACHES.values():
        with contextlib.suppress(OSError):
            st = os.lstat(geo_cache(store) / kept)
            out[st.st_dev, st.st_ino] = own
    return out


def _entry(dfd: int, name: str, d: str, counts: dict, depth: int) -> None:
    st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
    if stat.S_ISLNK(st.st_mode):
        os.symlink(os.readlink(name, dir_fd=dfd), d)   # the app's own link, kept as a link
        return
    if not (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)):
        counts['skipped_special'] += 1
        return
    directory = stat.S_ISDIR(st.st_mode)
    if directory and depth >= SAVE_DEPTH:
        counts['refused'] = counts.get('refused', 0) + 1
        return
    with _open_to_read(dfd, name, st, counts) as fd:
        fst = os.fstat(fd)
        if directory:
            here = (fst.st_dev, fst.st_ino)
            if here not in counts['held']:
                _copy(fd, d, counts, depth=depth + 1)
                return
            os.mkdir(d, 0o700)   # it lies in the store already: only the phone's own folder in it belongs to the home
            if (own := counts['held'][here]) is not None:
                with contextlib.suppress(FileNotFoundError):
                    _entry(fd, own, os.path.join(d, own), counts, depth + 1)
            return
        if not stat.S_ISREG(fst.st_mode):
            counts['skipped_special'] += 1
            return
        out = os.open(d, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            _data(fd, out, fst.st_size, counts)
        finally:
            os.close(out)
        _meta(fd, d, fst)
        counts['files'] += 1


@contextlib.contextmanager
def store_lock(store, *, shared=False):
    """Lock saved data using a file that outlives the store being renamed or removed."""
    store = Path(store)
    store.parent.mkdir(parents=True, exist_ok=True)
    with open(store.parent / ('.%s.lock' % store.name), 'a') as lk:
        fcntl.flock(lk, fcntl.LOCK_SH if shared else fcntl.LOCK_EX)
        yield


DEVICE_CACHES = ('.frostline-indium', '.frostline-indium-daemon')   # the device's own caches beside its stores (frostline_mount): its Indium shader caches (apps', Metal daemons')
GEO_CACHE = 'geo-cache'   # the app's own map and trust caches inside its store (the runner's --geo-cache-dir; run.py APP_GEO_CACHE)


def geo_cache(store: str | os.PathLike) -> Path:
    """the folder that keeps one app's geod, GeoServices and trustd caches on one device: inside the app's own store, so it is shown
    to the app's tree with the store, counted in the store's size, and goes with the store when its data is cleared"""
    return Path(store) / GEO_CACHE


OLD_DEVICE_CACHE = '.frostline-geo'   # the device-wide map and trust cache before each app kept its own: read by nothing


def retire_device_cache(device: str | os.PathLike) -> bool:
    """remove the device's old shared map and trust cache, the exact path DEVICE/OLD_DEVICE_CACHE, which no launch reads (each
    app's own cache starts empty and never takes from it). Only a real directory of this account goes (lstat: a link, a file or
    another owner's folder at the name is left as it is); rmtree removes by descriptor and follows no link inside. Called from
    the device's down and gc retention pass (frostline_gc.retire_old_device_caches). True when it was removed."""
    old = Path(device) / OLD_DEVICE_CACHE
    try:
        st = old.lstat()
    except OSError:
        return False
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        return False
    shutil.rmtree(old, ignore_errors=True)
    return not os.path.lexists(old)


def cache_bytes(store: str | os.PathLike) -> int:
    """what the store's GEO_CACHE holds, counted as a save counts the home: each entry ENTRY_COST and each file's size. Walked
    without following a link (a link at the folder's own name counts nothing)."""
    total = 0
    with contextlib.suppress(FileNotFoundError):   # an app that kept no cache
        for _, dirs, files, dfd in os.fwalk(geo_cache(store), follow_symlinks=False):
            total += ENTRY_COST * (len(dirs) + len(files))
            for name in files:
                with contextlib.suppress(OSError):
                    st = os.stat(name, dir_fd=dfd, follow_symlinks=False)
                    total += st.st_size if stat.S_ISREG(st.st_mode) else 0
    return total


def store_shown(store: str | os.PathLike) -> list[str]:
    """the names under appdata/ a device's tree is shown for the store appdata/DEVICE/BUNDLE: the store and its store_lock file,
    in that order (frostline_mount shows a lock only beside its shown store); never the device folder"""
    store = Path(store)
    return [f'{store.parent.name}/{store.name}', f'{store.parent.name}/.{store.name}.lock']


def prepare_shown(root: str | os.PathLike, name: str) -> None:
    """make ROOT/NAME (DEVICE/ENTRY: from store_shown, or a DEVICE_CACHES folder) on the host before it is shown to a device: the
    device folder, a store and a cache as folders of this user (0700 when made here), a lock file as store_lock makes it. Raises
    OSError or ValueError for a link or anything else."""
    device, entry = name.split('/')
    uid, path = os.getuid(), Path(root) / device
    lock = entry.startswith('.') and entry.endswith('.lock')

    def check(p: Path, kind: int) -> None:
        st = os.lstat(p)
        if stat.S_IFMT(st.st_mode) != kind or st.st_uid != uid:
            raise ValueError(f'{p} is not a {"file" if kind == stat.S_IFREG else "directory"} of this user')

    for p in (path, path / entry) if not lock else (path,):
        with contextlib.suppress(FileExistsError):
            os.mkdir(p, 0o700)
        check(p, stat.S_IFDIR)
    if lock:
        flags = os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
        os.close(os.open(path / entry, flags, 0o666))   # open(..., 'a'), never through a link or into a FIFO
        check(path / entry, stat.S_IFREG)


TAKEN = Step('state', 'clear', '--help', hint="state clear erases the app's saved data on that device, and state save first keeps a copy; then repeat the call")


class ForkError(Exception):
    def __init__(self, kind, message, **extra):
        super().__init__(message)
        self.kind, self.message, self.extra = kind, message, extra


def _remove_fork_stage(stage):
    # A completed directory may have inherited a read-only mode before failure; a store's own may be closed or very deep.
    frostline_openat.remove_folder(stage)


def remove_store(path):
    """Remove one published store or snapshot (a real directory, never through a link) under its exclusive lock. It is renamed
    to a hidden name first, so a reader sees all of it or none, and a crash leaves only a `.NAME.rm` that gc collects."""
    path = Path(path)
    with store_lock(path):
        if path.is_symlink() or not path.is_dir():
            raise ForkError('not-found', 'nothing saved there')
        gone = path.with_name('.%s.rm' % path.name)
        if gone.exists():
            _remove_fork_stage(gone)
        os.rename(path, gone)
        _remove_fork_stage(gone)


COPIES = '.copies'   # STATE/appdata/.copies/BUNDLE,DEVICE: a copy into that store is being made (Go: saveddata/copies_linux.go)


@contextlib.contextmanager
def _noted(dst: Path, stage: Path) -> Generator[None, None, None]:
    """Write down that a copy into the store DST begins, whose lock the caller holds, before its half-made STAGE is there; struck
    out once no STAGE is left. A core that starts reads these notes to remove what a copy that was killed left. The notes lie beside
    the stores, on one file system, whose journal keeps their order through a power cut. A snapshot needs none: gc looks for its halves."""
    note = dst.parent.parent / COPIES / f'{dst.name},{dst.parent.name}'
    if note.parent.parent.name != 'appdata':
        yield
        return
    with contextlib.suppress(FileExistsError):
        note.parent.mkdir(0o700)
    try:
        os.close(os.open(note, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, 0o600))
    except OSError as error:
        if error.errno != errno.ENAMETOOLONG:   # no reason to refuse the copy: the core's look through every folder finds its half
            raise
    try:
        yield
    finally:
        if not os.path.lexists(stage):
            with contextlib.suppress(OSError):
                note.unlink()


def _carry_caches(src: Path, stage: Path, limit: int | None, out: dict) -> None:
    """The app's map and trust caches go with a copy of its data, so its first launch need not fetch them (Go: saveddata/caches_linux.go,
    the same rule). A home saved before phones used them in the store (frostline_mount `hold`) has them itself: they move to their place
    in the store. Else they are cloned from the store SRC, a snapshot, which no phone uses. What goes wrong here, or would pass LIMIT,
    leaves that cache out."""
    for kept, rel, own in frostline_mount.HELD_CACHES.values():
        old, new = stage / 'home' / rel, geo_cache(stage) / kept
        try:
            new.parent.mkdir(parents=True, exist_ok=True)
            try:
                fd = frostline_openat.dir_beneath(stage, old.parent)
            except OSError:   # no such folder in this home, or a link on the way
                fd = -1
            if fd >= 0:
                try:
                    if _moved(fd, old.name, new, own):
                        continue
                finally:
                    os.close(fd)
            source = geo_cache(src) / kept
            os.close(frostline_openat.dir_beneath(src, source))
            got = frostline_cow.clone_tree(source, new, None if limit is None else limit - out['bytes'])
        except (OSError, frostline_cow.CloneError):
            if new.is_dir():
                _remove_fork_stage(new)
            continue
        for key in ('files', 'bytes', 'ms'):
            out[key] += got[key]


def _moved(above: int, name: str, new: Path, own: str | None) -> bool:
    """move the folder NAME of ABOVE to NEW, but for OWN in it, when it holds anything else"""
    try:
        fd = frostline_openat.open_beneath(above, name, os.O_RDONLY | os.O_DIRECTORY)
    except OSError:
        return False
    try:
        if not set(os.listdir(fd)) - {own}:
            return False
        os.rename(name, new, src_dir_fd=above)
        if own is not None:
            os.mkdir(name, 0o755, dir_fd=above)
            again = frostline_openat.open_beneath(above, name, os.O_RDONLY | os.O_DIRECTORY)
            try:
                with contextlib.suppress(FileNotFoundError):
                    os.rename(own, own, src_dir_fd=fd, dst_dir_fd=again)
            finally:
                os.close(again)
        return True
    finally:
        os.close(fd)


def fork(src, dst, limit=None, *, snapshot_bundle=None, replace=False):
    """Clone a saved home and publish its receipt with it. Source readers can run together. REPLACE (snapshots only, `--force`)
    swaps an existing DST for the clone under DST's exclusive lock: a failure leaves the old one as it was."""
    src, dst = Path(src), Path(dst)
    if src == dst:
        raise ForkError('exists', 'the source and target are the same store')
    with contextlib.ExitStack() as locks:
        for store in sorted((src, dst), key=str):
            locks.enter_context(store_lock(store, shared=(store == src)))
        home = next((src / name for name in ('home', 'home.old') if (src / name).is_dir()), None)
        if home is None:
            raise ForkError('not-found', 'no saved data to copy', next=Step(hint='the app has saved nothing on that device yet: start it there, use it, end the device, then save again'))   # as saveddata_linux.go
        if dst.is_symlink() or (dst.exists() and not dst.is_dir()):
            raise ForkError('exists', 'the target already has saved data', next=TAKEN)
        # Only a saved home counts as saved data: a stray file in an otherwise empty store (a leftover meta.json) does not.
        occupied = dst.is_dir() and any((dst / name).exists() or (dst / name).is_symlink() for name in ('home', 'home.old'))
        if occupied and not replace:
            raise ForkError('exists', 'the target already has saved data', next=TAKEN)
        stage = dst.with_name('.%s.fork-new' % dst.name)
        previous = dst.with_name('.%s.fork-old' % dst.name)
        try:
            locks.enter_context(_noted(dst, stage))
            if stage.exists():
                _remove_fork_stage(stage)
            stage.mkdir(0o700)
            out = frostline_cow.clone_tree(home, stage / 'home', limit)
            _carry_caches(src, stage, limit, out)
            try:
                meta = json.loads((src / 'meta.json').read_text())
            except (OSError, ValueError):
                meta = {}
            meta = meta if isinstance(meta, dict) else {}
            meta.pop('snapshot_bundle', None)
            if snapshot_bundle is not None:
                meta['snapshot_bundle'] = snapshot_bundle
            # The coarse method and seconds fields, as the snapshot restore reply has them.
            out['method'] = 'reflink' if out['clone_mode'] == 'reflink' else 'copy'
            out['seconds'] = round(out['ms'] / 1000, 3)
            meta.update(out, forked_from=src.parent.name, forked_at=time.time())
            (stage / 'meta.json').write_text(json.dumps(meta) + '\n')
            if dst.is_dir() and any(dst.iterdir()):   # replaced data, or strays: moved aside, never merged into
                if previous.exists():
                    _remove_fork_stage(previous)
                os.rename(dst, previous)
                try:
                    os.rename(stage, dst)
                except OSError:
                    os.rename(previous, dst)   # the old one stays as it was
                    raise
                with contextlib.suppress(OSError):
                    _remove_fork_stage(previous)
            else:
                os.rename(stage, dst)
        except frostline_cow.CloneLimit as error:
            raise ForkError('too-big', str(error), bytes=error.size, limit=error.limit) from error
        except (OSError, frostline_cow.CloneError) as error:
            raise ForkError('copy-failed', str(error)) from error
        finally:
            if stage.exists():
                with contextlib.suppress(OSError):
                    _remove_fork_stage(stage)
    return out


# `frostline device accessibility` changes settings of the phone that is up, not of the next one. Before its first change of a KEY it
# writes SETTING_BEFORE + KEY into the same preference domain: what `defaults read` printed for KEY, or '' when the domain had no KEY
# (Go: service/verbs/lifecycle/accessibility.go). The mark is in the file it is about, so a save of a running phone, all that is left
# of one that is killed, has either both or neither.
SETTING_BEFORE = 'FrostlineBefore.'
SETTING_DOMAINS = ('com.apple.UIKit', 'com.apple.Accessibility')
SETTING_MAX = 16 << 20   # bytes read of one preference file (run.py SEED_PLIST_MAX)


def undo_settings(home: Path) -> dict[str, list[str]]:
    """In the saved copy HOME: every marked setting has its value from before again and the marks are gone. `settings_undone` names the
    keys. The files are the device's own: no name is followed, one that is no property list stays, and one that cannot be written again
    (a value plistlib reads and does not write, no room) stays with its marks: `settings_kept` names its domain, the next phone has the
    setting, and its save tries again. Nothing here ends the save of the rest."""
    undone: list[str] = []
    kept: list[str] = []
    for domain in SETTING_DOMAINS:
        path = home / 'Library/Preferences' / (domain + '.plist')
        try:
            prefs = plistlib.loads(frostline_openat.read_beneath(home, path, SETTING_MAX))
        except Exception:   # noqa: BLE001 - missing, a link, or not a property list (a larger file is cut, and so is none)
            continue
        if not isinstance(prefs, dict):
            continue
        marks = {k[len(SETTING_BEFORE):]: v for k, v in prefs.items()
                 if isinstance(k, str) and k.startswith(SETTING_BEFORE) and k != SETTING_BEFORE and isinstance(v, str)}   # the command writes no other
        if not marks:
            continue
        for key, before in marks.items():
            del prefs[SETTING_BEFORE + key]
            prefs.pop(key, None)
            if before != '':
                prefs[key] = before == '1' if before in ('0', '1') else before   # `defaults read` prints a boolean as 0 or 1
        try:
            mode = stat.S_IMODE(os.stat(path, follow_symlinks=False).st_mode)
            frostline_openat.write_beneath(home, path, plistlib.dumps(prefs, fmt=plistlib.FMT_BINARY), chmod=mode)
        except Exception:   # noqa: BLE001 - see above
            kept.append(domain)
            continue
        undone += marks
    return {k: v for k, v in (('settings_undone', undone), ('settings_kept', kept)) if v}


KEPT_SCENE = 'org.ios-linux-lab.host.scene'   # kept_scene.h: the name of an app's scene, which UIKit keeps its state by


def begins_a_test(a: object) -> bool:
    """whether this start of an app is the first one of a test run, which gets nothing back of the app's scene from before it: a flow's own
    word (a.forget_scene), else what a suite or the CI action says in the environment of its calls"""
    own = getattr(a, 'forget_scene', None)
    return os.environ.get('FROSTLINE_KEPT_SCENE') == '0' if own is None else bool(own)


def forget_scene(store: str | os.PathLike, bundle: str) -> bool:
    """The saved app data STORE without what the app BUNDLE kept in its scene (@SceneStorage, a scene's restoration activity); its settings,
    files and logins stay. True when there was something. No link of the saved home is followed."""
    gone = False
    with store_lock(store):
        for home in (Path(store) / 'home', Path(store) / 'home.old'):
            for name in ('KnownSceneSessions', KEPT_SCENE):
                try:
                    d = frostline_openat.dir_beneath(home, home / 'Library/Saved Application State' / (bundle + '.savedState'))
                except OSError:   # nothing kept, or no folder of an app's
                    continue
                try:
                    shutil.rmtree(name, dir_fd=d)
                    gone = True
                except (FileNotFoundError, NotADirectoryError):
                    continue
                finally:
                    os.close(d)
    return gone


def save(prefix, store, periodic=False, control=None):
    """lab 3 v163: the teardown and final-save markers live in the launch's host-owned control folder CONTROL
    (R/control/<run name>/: `teardown` from run.sh, `appdata-final` from the teardown save), given by the caller from the
    session, never found from PREFIX, which the device can write (a device-made marker there stopped every periodic save).
    A periodic save without CONTROL does nothing: it could not tell that the final save has already run."""
    final = Path(control) / 'appdata-final' if control else None
    with store_lock(store):   # canon4.26: a periodic save and the teardown save never interleave
        if periodic and final is None:
            return {'saved': False, 'periodic': True, 'why': 'no control folder for this launch (needed to order periodic saves)'}
        if periodic and (final.exists() or (Path(control) / 'teardown').exists()):
            return {'saved': False, 'periodic': True, 'why': 'the launch is ending; the teardown save is the last one'}
        try:
            out = _save(prefix, store, periodic)
        finally:
            if not periodic and final is not None:
                try:
                    final.touch()
                except OSError:
                    pass
    return dict(out, periodic=True) if periodic else out


def _save(prefix, store, periodic):
    t0 = time.monotonic()
    prefix, store = Path(prefix), Path(store)
    import frostline_runs as FRU  # the prefix is the device's: no link, no FIFO, bounded
    status = FRU.read_guest_json(prefix / '.frostline-appdata.json', 1 << 20)
    if status is None:
        return {'saved': False, 'why': 'the runner never restored this launch\'s data (no .frostline-appdata.json)'}
    if status.get('restore') == 'skipped':
        return {'saved': False, 'why': 'the restore was skipped (%s); the saved data is kept as it was' % status.get('why')}
    home = FRU.open_guest_dir(prefix / 'Users/runner')
    if home is None:
        return {'saved': False, 'why': 'no application home in the prefix'}
    try:
        return _save_home(home, store, t0, periodic)
    finally:
        os.close(home)


def _save_home(home: int, store: Path, t0: float, periodic: bool = False) -> dict:
    store.mkdir(parents=True, exist_ok=True, mode=0o700)
    new, old = store / 'home.new', store / 'home.old'
    if not (store / 'home').exists() and old.is_dir():
        os.rename(old, store / 'home')   # a save that crashed between its two renames: the last good tree comes back
    for p in (new, old):
        if p.exists():
            frostline_openat.remove_folder(p)   # a folder that an app closed to writing goes too
    counts = {'files': 0, 'bytes': 0, 'skipped_special': 0, 'held': _held(store),
              'new': str(new), 'dev': os.fstat(home).st_dev, 'live': periodic}
    os.mkdir(new, 0o700)
    try:
        _copy(home, str(new), counts, top=True)
    except TooBig:
        with contextlib.suppress(OSError):
            frostline_openat.remove_folder(new)
        return {'saved': False,
                'why': f'the application home holds more than {SAVE_MAX >> 30} GiB of data; the saved data is kept as it was'}
    for key in ('held', 'new', 'dev', 'live'):   # the rest is the receipt
        del counts[key]
    if 'left_out' in counts:
        names, last = counts['left_out'], None
        with contextlib.suppress(FileNotFoundError):
            last = os.open(store / 'home', os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            rows = [{'name': name[:200], 'older': last is not None and _older_copy(last, new, name)} for name in names]
        finally:
            if last is not None:
                os.close(last)
        counts.update(left_out=rows[:20], left_out_count=len(rows))
    settings = undo_settings(new)
    if (store / 'home').exists():
        os.rename(store / 'home', old)
    os.rename(new, store / 'home')
    if old.exists():
        with contextlib.suppress(OSError):
            frostline_openat.remove_folder(old)
    # the store's size is the app's: its saved home and its own caches (geo_cache), which the runner kept up to date until now
    counts['bytes'] += cache_bytes(store)
    meta = dict(counts, saved_at=time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), seconds=round(time.monotonic() - t0, 3))
    tmp = store / '.meta.json.tmp'
    tmp.write_text(json.dumps(meta) + '\n')
    os.rename(tmp, store / 'meta.json')
    return dict(meta, saved=True, store=str(store), **settings)


def main(argv):
    args, periodic, control = list(argv[1:]), False, None
    if '--periodic' in args:
        args.remove('--periodic')
        periodic = True
    if '--control' in args:
        k = args.index('--control')
        control = args[k + 1] if k + 1 < len(args) else None
        del args[k:k + 2]
    if len(args) != 3 or args[0] != 'save' or ('--control' in argv and not control):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        out = save(args[1], args[2], periodic=periodic, control=control)
    except Exception as error:   # noqa: BLE001 - reported, never fails the teardown
        out = {'saved': False, 'error': repr(error)[:400]}
    print(json.dumps(out))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv))
