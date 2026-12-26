"""dyld_store_carry: the shared-cache carry across the tenancy store's per-key binds, and the per-view kit record (xct-dyld-cache).

Loaded beside dyld_cache.py (as store_trust.py is). Inside the launch namespace each generation the store published
(<store>.a/<uid>/protected/dyld/<key>) is its own read-only bind over the account's state folder, so a hard link from it into
the state is EXDEV although it is one file system (MEASURED lab 3 and lab 5 on sealed 4.38.32: every carry from a published
donor was refused, and the XCUITest view, which gets a new key after any re-derive, update or overlay and which no background
build makes, ran without the shared cache while `wait --for cache-ready` passed on the plain view's key). A carry from such a
donor copies the files instead; the copies are new inodes, so the image table's host-support rows are rebound to them.

The copy and its fsync (MEASURED lab 5: 3124 MB, 29.9 s) hold no namespace lock (xct-dyld-cache-2, F1): under it every other
launch of the account, plain ones included, was refused admission as busy and ran uncached. One carry per key at a time
(key_lock); a second launch of the key waits for it and admits what it published. Only the publication takes the namespace lock.
"""
import contextlib
import errno
import fcntl
import json
import math
import os
import re
import shutil
import time
from pathlib import Path

FLOOR_ENV = 'FROSTLINE_MIN_FREE_GB'   # the room this launch asked to find free, in GB (launch.py, from frostline_config.min_free_gb)
NO_ROOM = 'no room for the shared cache'   # how a refusal for room begins (frostline_bgbuild names the way out by it)
CARRY_WAIT_S = 180.0   # how long a launch waits for another launch's carry of its key (run.py's switch FROSTLINE_DYLD_CARRY_WAIT_S;
# 0 = none); past it the launch runs uncached, as before. MEASURED copy-carries: 29.9 s alone (lab 5), 42-106 s three at once (lab 4);
# a waiter returns as soon as the key publishes, so the limit only bounds a stuck carry (root, 12-07)
PUBLISH_LOCK_WAIT_S = 30.0   # the namespace lock wait for a staged carry's publication: its copy is paid for, and an admission
# of a fresh copy hashes its ~3 GB under the shared lock
WORK = ('staging', 'carry', 'relocate')   # what work_dir makes: <key>.<one of these>-<pid>-<random>
KEY_LOCK = re.compile(r'\.([0-9a-f]{64})\.carrying')


def carry_wait_s(value):
    """The wait for a switch value (None or '': the default)."""
    try:
        wait = float(value if value not in (None, '') else CARRY_WAIT_S)
    except ValueError:
        return CARRY_WAIT_S
    return min(max(wait, 0.0), 600.0) if math.isfinite(wait) else CARRY_WAIT_S


def _held(path, fd):
    """fd (locked) is still the file at path: its holder unlinks it before it lets go, and reap_key_locks removes free ones."""
    try:
        st = os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        return False
    return st.st_ino == os.fstat(fd).st_ino   # one folder, so one file system: the inode alone names the file


@contextlib.contextmanager
def key_lock(root, gen_key, wait_s, busy, ready=lambda: False):
    """One carry of gen_key at a time: an exclusive flock on <root>/.<gen_key>.carrying, waited for up to wait_s (then busy is
    raised: the launch runs uncached), or until ready() (the key is published: the body runs without the lock). Yields the
    seconds waited. The holder unlinks the file before it lets go, so a waiter that gets the lock on an unlinked file opens the
    new one; a holder that dies leaves the file, which the kernel unlocks."""
    path = Path(root) / ('.%s.carrying' % gen_key)
    started = time.monotonic()
    fd = _acquire(path, started, wait_s, busy, ready)
    try:
        yield round(time.monotonic() - started, 2)
    finally:
        if fd is not None:
            try:
                os.unlink(path)
            except OSError:
                pass
            finally:
                os.close(fd)


def _acquire(path, started, wait_s, busy, ready):
    """key_lock's fd, locked and still the file at path; None once ready() while another launch holds it."""
    while True:
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if ready():
                        os.close(fd)
                        return None
                    left = started + wait_s - time.monotonic()
                    if left <= 0:
                        raise busy('another launch has carried this generation for over %.0f s' % wait_s) from None
                    time.sleep(min(left, 0.1))
            held = _held(path, fd)
        except BaseException:
            os.close(fd)
            raise
        if held:
            return fd
        os.close(fd)
        if time.monotonic() - started > wait_s:
            raise busy('the carry lock of this generation kept changing for %.0f s' % wait_s)


def settle(lock, root, busy):
    """A launch that saw its key published while the carrier still holds the namespace lock (its prune) waits for a shared hold,
    up to PUBLISH_LOCK_WAIT_S, so its admission (0.5 s) is not refused as busy; past it the admission decides."""
    try:
        with lock(root, fcntl.LOCK_SH, timeout=PUBLISH_LOCK_WAIT_S):
            pass
    except busy:
        pass


def lease_donor(path, generation_lock, instance):
    """(lease fd, instance) of a donor generation: a shared lease (prune, withdraw and the store leave a leased generation in
    place) on the folder that is still at path when its instance is read."""
    fd = generation_lock(path, fcntl.LOCK_SH)
    try:
        now = instance(path)
        if now is None or os.fstat(fd).st_ino != now[1]:
            raise ValueError('cache donor moved while it was leased')
    except BaseException:
        os.close(fd)
        raise
    return fd, now


def work_dir(root, name):
    """(ROOT/NAME-<pid>-<random>, [its lock]): the working directory of one build, carry or relocation. The lock on it says that somebody works in it, and goes
    with the process. The number alone does not say it: a device that numbers its own processes (up --own-localhost) has the same number again in its next
    start, and outside it that number is another process or none. The random part keeps a directory that a stopped build left behind out of the way.
    It gets this name with the lock on it, so whoever finds the name without a lock may remove it."""
    path = Path(root) / ('%s-%d-%d' % (name, os.getpid(), int.from_bytes(os.urandom(6), 'big')))
    new = path.with_name('.new-' + path.name)
    new.mkdir(mode=0o700)
    held = [os.open(new, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)]
    fcntl.flock(held[0], fcntl.LOCK_EX | fcntl.LOCK_NB)
    os.rename(new, path)
    return path, held


def worked_in(path):
    """Does somebody still work in this work_dir: is its lock held."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return True
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)


def release(fds, keep=0):
    """Close and drop fds[keep:] (generation leases)."""
    for fd in fds[keep:]:
        os.close(fd)
    del fds[keep:]


def reap_key_locks(root):
    """Remove the carry lock files nobody holds (a holder that was killed leaves its file). Called under the namespace lock."""
    for name in os.listdir(root):
        if not KEY_LOCK.fullmatch(name):
            continue
        path = Path(root) / name
        try:
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        except OSError:
            continue
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if _held(path, fd):
                os.unlink(path)
        except OSError:
            pass
        finally:
            os.close(fd)


def sync_tree(path, sync):
    """fsync every file and folder of a tree, deepest first (_publish; a carry calls it before it takes the namespace lock, so
    _publish's own pass finds them clean)."""
    for folder, _, names in os.walk(path, topdown=False):
        for name in names:
            sync(Path(folder) / name)
        sync(folder)


def links_across(src_dir, dst_dir):
    """True when dst_dir cannot take hard links of src_dir's files: src_dir is another mount (EXDEV), or the kernel's hard-link
    protection refuses them (EPERM). The probe is the operation itself (src_dir/receipt.json linked into dst_dir, then removed)."""
    probe = Path(dst_dir) / '.link-probe'
    try:
        os.link(Path(src_dir) / 'receipt.json', probe)
    except OSError as error:
        if error.errno in (errno.EXDEV, errno.EPERM):
            return True
        raise
    probe.unlink()
    return False


def floor_bytes():
    """The room every launch asks to find free, in bytes. A cache made here must leave it: one that does not is the last thing this
    machine does, since every later launch is refused (MEASURED 12-23: an update with 13 GB free copied a cache of 3 GB, kept 4 GB
    free as this module's own rule asked, and no phone started any more). It has no number of its own: a runner started by hand,
    without the launch's, keeps none."""
    try:
        return max(0, int(float(os.environ.get(FLOOR_ENV) or 0) * 1e9))
    except (ValueError, OverflowError):
        return 0


def leaves_room(folder, need):
    """ValueError when `need` more bytes in `folder` would leave its file system under the floor (the launch then runs uncached).
    need=0: asked once more with the finished cache on the disk, before it is published: two accounts that start to copy at the same
    moment both saw room for one."""
    vfs, floor = os.statvfs(folder), floor_bytes()
    free = vfs.f_bavail * vfs.f_frsize
    if free - need < floor:
        raise ValueError('%s: it takes %.1f GB, %.1f GB are free, and every launch asks to find %g GB free'
                         % (NO_ROOM, need / 1e9, free / 1e9, floor / 1e9))


def copy_room(src_dir, dst_dir, host_names):
    """The bytes a copy of src_dir needs; ValueError when there is no room for it (leaves_room)."""
    src_dir = Path(src_dir)
    need = sum(f.stat().st_size for f in src_dir.iterdir() if f.is_file()) + sum((src_dir / 'host' / n).stat().st_size for n in host_names)
    leaves_room(dst_dir, need)
    return need


def place(src, dst, copy):
    """dst gets src: a hard link (the generations share the inode), or with copy a read-only copy of its bytes."""
    if copy:
        shutil.copyfile(src, dst)
        os.chmod(dst, 0o444)
    else:
        os.link(src, dst)


def host_rebind(rows, host_dir, host_rel, identity):
    """{image name: identity} for the host-support rows of an image table (rows), named after the copies in host_dir: dyld_sim
    checks these copies against the cache."""
    return {name: identity(Path(host_dir) / Path(name.lstrip('/')).name) for name, _, _ in rows if name.lstrip('/') in host_rel}


def admitted(entry, gen_key, view, keep):
    """A kit's record after an admission of gen_key by a launch of `view`. Its key joins `keys` (prune and the store keep them);
    only a plain launch view ('app', or None from an older caller) sets `key`, which status, `wait --for cache-ready` and the
    boot readahead read: an XCUITest admission must not make them name the XCUITest view's generation. Clears that view's miss."""
    keys = [gen_key] + [k for k in entry.get('keys') or [entry.get('key')] if k and k != gen_key]   # newest first
    entry['keys'] = keys[:keep]
    if view != 'xct':
        entry['key'] = gen_key
    misses = {k: v for k, v in (entry.pop('misses', None) or {}).items() if k != view}
    return dict(entry, misses=misses) if misses else entry


def missed(entry, view, gen_key, reason):
    """A kit's record after a launch of `view` was refused the cache for a reason its next launch meets again. `plain` is the plain
    view's key then: a reader drops the miss once that key changes (or the box was re-derived since `at`)."""
    miss = {'key': gen_key, 'reason': str(reason)[:600], 'at': time.time(), 'plain': entry.get('key')}
    entry['misses'] = dict(entry.get('misses') or {}, **{view: miss})
    return entry


def update_kit(path, kid, home, change):
    """Apply change(entry) to kit kid's entry of the record at path ({} when new); write it only when it changed."""
    path = Path(path)
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        data = {}
    old = data.get(kid) or {}
    entry = change(dict(old))
    if entry != old:
        data[kid] = dict(entry, at=time.time(), home=str(home))
        tmp = path.with_name(path.name + '.%d.tmp' % os.getpid())
        tmp.write_text(json.dumps(data, indent=1, sort_keys=True))
        os.replace(tmp, path)
    return kid


def unlocked():
    """The no-op lock (note_kit runs inside admit's own lock)."""
    return contextlib.nullcontext()
