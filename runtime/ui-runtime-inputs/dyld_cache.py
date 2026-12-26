"""lab 4 L4-0066: a locally generated iOS simulator shared cache (dyld_sim_shared_cache_arm64) as derived state.

The cache is built on this machine by the runtime's own builder (update_dyld_sim_shared_cache, verified against
the pinned runtime manifest by setup and retargeted to the simulator platform there), from exactly the image files
a launch's resource view resolves to plus this core's three host-support libraries. It is never shipped.

dyld_sim uses a locally built cache image only where the file it would otherwise load has the device, inode and
mtime the builder recorded (dyld-1378 Loader.cpp, rdar://76406035); any other image is loaded from disk while the
cached images keep their own pre-bound copies of it. That mix is what made earlier cache trials fault (two
libsystem_platform/malloc copies, one never initialized). So a cache is admitted for a launch only when EVERY image
it holds either matches its file exactly or has no file to load, and the prefix's host-support libraries are links
to the cache's own protected copies (a fresh tmpfs prefix can never match a recorded identity).

The generation is keyed by the verified runtime manifest, sealed base layer, resource-view key, and the
digests of the host-support libraries, loaders and builder tools. Outputs live in a
protected directory under the state root, are owner-read-only, and are hashed through the ordinary content
verifier (identity verdicts after the first full hash). A failure at any step leaves the launch on the
cache-free path with the reason recorded.
"""
from contextlib import contextmanager
import ctypes
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import subprocess
import time

import importlib.util as _ilu
_ts = _ilu.spec_from_file_location('store_trust', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'store_trust.py'))
store_trust = _ilu.module_from_spec(_ts)   # the shared-store trust rule (tenancy P2): one file, loaded beside this one
_ts.loader.exec_module(store_trust)
_sc = _ilu.spec_from_file_location('dyld_store_carry', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'dyld_store_carry.py'))
store_carry = _ilu.module_from_spec(_sc)   # xct-dyld-cache: a carry across the store's binds; the per-view kit record
_sc.loader.exec_module(store_carry)

VERSION = 4
# what a generation's bytes depend on in this module (input tree, identity rebinding, alias trie, names first): change it whenever
# generation output semantics change. Admission and prefix-link changes do not invalidate published generations.
GENERATOR = 'lab4-s10-input-copies+identity-rebind+alias-trie+full-identities-v4-simulator-trie-extent+names-first'
# A cache of this older generator holds the same bytes as today's but for what _names_first moves: carry() copies it and moves the
# names there, instead of a build that takes minutes and leaves every phone without a cache meanwhile.
GENERATOR_BEFORE_NAMES = GENERATOR.removesuffix('+names-first')
KEEP_GENERATIONS = 3
BASE = 'dyld_sim_shared_cache_arm64'
HOST = ('libsystem_kernel.dylib', 'libsystem_platform.dylib', 'libsystem_pthread.dylib')
HOST_REL = tuple('usr/lib/system/' + n for n in HOST)
SYSTEM_ROOT = '/Volumes/SystemRoot'
TOOLS = ('update_dyld_sim_shared_cache.sim', 'dylib-order.txt', 'dirty-data-segments-order.txt')
NAME = re.compile(re.escape(BASE) + r'(?:\.[0-9]{2})?')
MACHO = (b'\xcf\xfa\xed\xfe', b'\xca\xfe\xba\xbe')
BUILD_SECONDS = 900
LOG_CAP = 16 << 20


def generation(runtime_manifest, base_receipt, view_key, host_digests, tool_digests, mldr_digest, dyld_digest):
    """Build the cache identity from authenticated runtime and builder inputs."""
    return {'version': VERSION, 'runtime_manifest': runtime_manifest, 'base_receipt': base_receipt, 'view': view_key,
            'host': {n: host_digests[n] for n in HOST}, 'tools': tool_digests,
            'mldr': mldr_digest, 'dyld': dyld_digest, 'generator': GENERATOR}


KITS_FILE = 'kit-generations.json'   # canon 4.37.1 (lab 3 v122): {kit id: {"key", "at"}} written at admission
ROLLBACK_ENV = 'FROSTLINE_ROLLBACK_KIT_PATHS'   # ':'-separated kit homes to protect (tests); default: rollback_kit_paths()


def kit_id(home):
    """A kit's identity across renames (/opt/frostline -> /opt/frostline.prev): the sha256 of its KIT-MANIFEST.sha256,
    else its resolved path. None when home is not a kit."""
    home = Path(home)
    try:
        return 'manifest:' + hashlib.sha256((home / 'KIT-MANIFEST.sha256').read_bytes()).hexdigest()
    except OSError:
        return ('path:' + str(home.resolve())) if home.is_dir() else None


def _this_kit():
    for parent in Path(__file__).resolve().parents:
        if (parent / 'KIT-MANIFEST.sha256').is_file():
            return parent
    return Path(os.environ['FROSTLINE_HOME']) if os.environ.get('FROSTLINE_HOME') else None


def rollback_kit_paths(root):
    """The kits a rollback goes back to: the installer's `prev` link beside this kit (/opt/frostline-kits/prev, versioned kits),
    its older /opt/frostline.prev, and `frostline update`'s <state>/kits/prev (root is <state>/protected/dyld/... on an
    installed box, so the state is found above it; FROSTLINE_STATE wins)."""
    if os.environ.get(ROLLBACK_ENV) is not None:
        return [Path(p) for p in os.environ[ROLLBACK_ENV].split(':') if p]
    kit = _this_kit()
    paths = [kit.resolve().parent / 'prev'] if kit else []
    paths.append(Path('/opt/frostline.prev'))
    states = [Path(os.environ['FROSTLINE_STATE'])] if os.environ.get('FROSTLINE_STATE') else []
    states += [p.parent for p in Path(root).resolve().parents if p.name == 'protected']
    for st in states:
        paths.append(st / 'kits' / 'prev')
    return paths


def note_kit(root, gen_key, home=None, view=None):
    """Record which generation this kit admitted, so prune() keeps it while the kit is the rollback target. Never fails a
    launch: returns the kit id written, or None. view: the launch view's kind (store_carry.admitted, note_miss)."""
    return _kit_change(root, home, lambda e: store_carry.admitted(e, gen_key, view, KEEP_GENERATIONS))


def note_miss(root, view, gen_key, reason, home=None):
    """xct-dyld-cache: a launch of `view` was refused the cache for a reason its next launch meets again (no build makes it)."""
    return _kit_change(root, home, lambda e: store_carry.missed(e, view, gen_key, reason), lock=True)


def _kit_change(root, home, change, lock=False):   # lock: the exclusive namespace lock (busy: nothing is written)
    try:
        home = home or _this_kit()
        kid = kit_id(home) if home else None
        with _cache_lock(root, timeout=LAUNCH_LOCK_WAIT_S) if lock else store_carry.unlocked():
            return kid and store_carry.update_kit(Path(root) / KITS_FILE, kid, home, change)
    except Exception:
        return None


def protected_keys(root):
    """Generation keys of the rollback kits that exist now (see rollback_kit_paths), from KITS_FILE."""
    try:
        data = json.loads((Path(root) / KITS_FILE).read_text())
    except (OSError, ValueError):
        return set()
    keys = set()
    for home in rollback_kit_paths(root):
        kid = kit_id(home) if home.is_dir() else None
        if kid and (data.get(kid) or {}).get('key'):
            keys.add(data[kid]['key'])
    return keys


LAUNCH_LOCK_WAIT_S = 0.5   # a person waits for this start: without the cache it is slower, and it is there
# Nobody waits for the background build's start, and one that gives up leaves a failed build behind. The lock is held for a start's check of
# 3 GB, a publication's writes, and for as long as root moves the account's caches into the shared store.
BUILD_LOCK_WAIT_S = 300.0


class CacheBusy(ValueError):
    """A concurrent cache operation exceeded the launch's lock wait budget."""


class CacheAbsent(ValueError):
    """The generation key was absent while holding the namespace lock."""


class NoDonor(ValueError):
    """carry: no generation of the same inputs to carry from (the background build makes one)."""


@contextmanager
def _cache_lock(root, mode=fcntl.LOCK_EX, *, timeout=None):
    """One namespace lock for generation admission, publication and retirement."""
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        if timeout is None:
            fcntl.flock(fd, mode)
        else:
            deadline = time.monotonic() + timeout
            while True:
                try:
                    fcntl.flock(fd, mode | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        raise CacheBusy('dyld cache namespace is busy') from None
                    time.sleep(min(left, 0.02))
        yield
    finally:
        os.close(fd)


# coldstart: a receipt or admission verdict that names st_dev is refused on every boot that enumerates the disks in another order
# (MEASURED the board VM: sda1/sdb1 on half the boots), which re-verifies or relocates a cache whose inodes did not move. What is
# stored names the file system (verdicts.device_token: the UUID-derived statfs id on ext4, btrfs and f2fs; the device number
# elsewhere); what is compared in the same call (dyld_sim's own device/inode/mtime test, the live rebinding) stays the live
# device number, because that is what dyld_sim sees. The cache bytes hold only inode and mtime, never a device.
# The limit #1619 accepted applies here too: two file systems with the same UUID (a cloud snapshot of the disk attached and
# mounted beside it) share a token, where st_dev told them apart. Only root can mount one.
_VERDICTS = []


def _token(dev):
    if not _VERDICTS:
        import importlib.util
        spec = importlib.util.spec_from_file_location('runtime_verdicts_dyld', Path(__file__).with_name('verdicts.py'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _VERDICTS.append(module)
    return _VERDICTS[0].device_token(dev)


def _persist(ident):
    """an image identity [st_dev, st_ino, ...] as a receipt stores it: the device named by its file system"""
    return [_token(ident[0])] + list(ident[1:])


def _device_is(stored, dev):
    """a stored device (a token, or the raw number of a receipt made before) is the live device st_dev"""
    return stored == _token(dev) or stored == dev


def _instance(path):
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    return (st.st_dev, st.st_ino, st.st_ctime_ns) if stat.S_ISDIR(st.st_mode) else None


def _generation_lock(path, mode):
    # The inode is the lease. Every path-changing operation takes the root lock first.
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(fd, mode | fcntl.LOCK_NB)
    except BaseException:
        os.close(fd)
        raise
    return fd


@contextmanager
def _unleased(path):
    try:
        fd = _generation_lock(path, fcntl.LOCK_EX)
    except BlockingIOError:
        yield False
    else:
        try:
            yield True
        finally:
            os.close(fd)


def _remove_tree(path):
    # Fix directory modes before descending, including for unlink failures in 0555 host/.
    for folder, _, _ in os.walk(path, followlinks=False):
        folder = Path(folder)
        mode = folder.lstat().st_mode
        if not mode & stat.S_IWUSR:
            folder.chmod(mode | stat.S_IWUSR)
    shutil.rmtree(path)


def _sync(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _exchange(a, b):
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renameat2(-100, os.fsencode(a), -100, os.fsencode(b), 2) != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), b)


def _publish(staged, final, replace=None):
    """Called with the root lock held. Retain the old tree until both names are durable."""
    if replace is None and os.path.lexists(final):
        return False
    store_carry.sync_tree(staged, _sync)
    parents = tuple(dict.fromkeys((staged.parent, final.parent)))
    for parent in parents:
        _sync(parent)
    if replace is not None and _instance(final) != replace:
        raise OSError('cache generation changed before publication')
    if replace is None:
        try:
            os.rename(staged, final)
        except OSError as error:
            if error.errno in (errno.EEXIST, errno.ENOTEMPTY) and os.path.lexists(final):
                return False
            raise
    else:
        with _unleased(final) as available:
            if not available:
                raise CacheBusy('dyld cache generation is in use')
            _exchange(staged, final)
    try:
        for parent in parents:
            _sync(parent)
    except OSError:
        if replace is None:
            os.rename(final, staged)
        else:
            _exchange(staged, final)
        for parent in parents:
            _sync(parent)
        raise
    return True


def _retire(path, instance):
    if instance is None or _instance(path) != instance:
        return None
    with _unleased(path) as available:   # held through the rename: a carry leases its donor without the namespace lock
        if not available:
            return None
        aside = path.with_name(f'{path.name}.retired-{os.getpid()}-{time.monotonic_ns()}')
        os.rename(path, aside)
    try:
        _sync(path.parent)
    except OSError:
        os.rename(aside, path)
        raise
    try:
        _remove_tree(aside)
    except OSError as error:
        return repr(error)
    return ''


def prune(root, keep_key):
    root = Path(root)
    with _cache_lock(root):
        return _prune(root, keep_key)


def _prune(root, keep_key):
    """Derived state: keep this launch's generation (keep_key) and the generation of the kit a rollback goes back to
    (canon 4.37.1, lab 3 v122: a box that installed more than KEEP_GENERATIONS differently-keyed kits lost the previous
    release's cache, so a rollback rebuilt it: 217 s on the main lab), then the newest by directory time up to
    KEEP_GENERATIONS in all; remove the rest. FROSTLINE_DYLD_PRUNE_KEEP_ROLLBACK=0 = newest only (as before)."""
    root = Path(root)
    gens = sorted((p for p in root.iterdir() if re.fullmatch(r'[0-9a-f]{64}', p.name) and not p.is_symlink() and p.is_dir()),
                  key=lambda p: p.stat().st_mtime, reverse=True)
    pinned = {keep_key}
    if os.environ.get('FROSTLINE_DYLD_PRUNE_KEEP_ROLLBACK', '1') != '0':
        pinned |= protected_keys(root)
    keep = [p.name for p in gens if p.name in pinned]
    for p in gens:
        if len(keep) >= KEEP_GENERATIONS:
            break
        if p.name not in keep:
            keep.append(p.name)
    removed = []
    for p in gens:
        if p.name not in keep:
            if _retire(p, _instance(p)) is not None:
                removed.append(p.name)
    return removed


def remove_dead_partials(root):
    root = Path(root)
    if not root.is_dir():
        return []
    with _cache_lock(root):
        return _remove_dead_partials(root)


def _pid_alive(pid):
    """Liveness by kill(pid, 0), never /proc: a device's own procfs (D314, hidepid=invisible) hides a sibling device's live
    builder (MEASURED lab 6: an `up` beside a cache build removed its staging). EPERM (another Landlock domain or user) is alive."""
    try:
        return pid > 0 and os.kill(pid, 0) is None
    except (ProcessLookupError, OverflowError):
        return False
    except PermissionError:
        return True


def _remove_dead_partials(root):
    """lab 3 v82 (L3-0405): an interrupted build leaves its working directory. `frostline down` (or a timeout) kills the
    builder's process group, and the `except` in generate() never runs: each <key>.staging-<pid> kept the 3-6 GB copy of its
    inputs and output (MEASURED lab 3: 5 of them, 26.5 GB, after five launches on new kits; 37 GB on lab 3 earlier). On
    start, every <64 hex>.staging-<pid> and .carry-<pid> or .relocate-<pid> whose process is gone is removed; a live pid (a build running in
    another launch, or a reused pid) is left alone; liveness is _pid_alive's, never a /proc lookup. A directory of store_carry.work_dir (a second number in its
    name) is told by its lock instead: a walled device's process number says nothing outside it. Nothing is chmod-ed: unlinking needs only the 0700 directories.
    Returns [(name, bytes)] of what was removed."""
    removed = []
    root = Path(root)
    try:
        entries = list(root.iterdir())
    except OSError:
        return removed
    for p in entries:
        m = re.fullmatch(r'(?:\.gc-)?[0-9a-f]{64}\.(staging|carry|relocate|refused|retired)-(\d+)(-\d+)?', p.name)
        if not m or p.is_symlink() or not p.is_dir():
            continue
        if store_carry.worked_in(p) if m[3] and m[1] in store_carry.WORK else _pid_alive(int(m[2])):
            continue
        size = 0
        for dirpath, _, names in os.walk(p):
            for n in names:
                try:
                    size += os.lstat(os.path.join(dirpath, n)).st_size
                except OSError:
                    pass
        try:
            _remove_tree(p)
        except OSError:
            continue
        if not p.exists():
            removed.append((p.name, size))
    return removed


def key(gen):
    return hashlib.sha256(json.dumps(gen, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def tools(directory, sha, runtime_receipt):
    """The setup-verified builder and order files (frostline setup --runtime-tools): their receipt binds them to
    the sealed base layer's receipt and the pinned manifest digests. Returns the verified tool digests."""
    d = Path(directory).resolve(strict=True)
    s = d.lstat()
    if not store_trust.protected_dir(s, d):
        raise ValueError('runtime tools directory is not protected')
    receipt = json.loads((d / 'receipt.json').read_text())
    if receipt.get('kind') != 'frostline-runtime-tools' or receipt.get('runtime_receipt_sha256') != runtime_receipt:
        raise ValueError('runtime tools belong to another runtime')
    for name in TOOLS:
        row = receipt['files'][name]
        p = d / name
        st = p.lstat()
        if not stat.S_ISREG(st.st_mode) or not store_trust.mine_or_shared(st, p) or st.st_mode & 0o222 or st.st_size != row['bytes']:
            raise ValueError('runtime tool is not an owned read-only file: ' + name)
        if sha(p) != row['sha256']:
            raise ValueError('runtime tool digest differs: ' + name)
    return {name: receipt['files'][name]['sha256'] for name in TOOLS}


def image_table(path):
    """[(install path, mtime, inode)] from the cache's image table, and the header fields admission checks."""
    with open(path, 'rb') as f:
        header = f.read(0x400)
        if len(header) < 0x1c8 or header[:16] != b'dyld_v1   arm64\x00':
            raise ValueError('not an arm64 dyld cache')
        platform, flags = struct.unpack_from('<II', header, 0xd8)
        if platform != 7 or not flags & 0x200 or not flags & 0x100:
            raise ValueError('not a locally built iOS simulator cache (platform %d flags 0x%x)' % (platform, flags))
        offset, count = struct.unpack_from('<II', header, 0x1c0)
        if not 0 < count < 100000:
            raise ValueError('invalid image count')
        f.seek(offset)
        table = f.read(32 * count)
        rows = []
        for i in range(count):
            _, mtime, inode, path_offset, _ = struct.unpack_from('<QQQII', table, 32 * i)
            f.seek(path_offset)
            name = f.read(1024).split(b'\0', 1)[0].decode()
            rows.append((name, mtime, inode))
    return rows


def identity_problems(rows, view_root, host_dir, limit=8):
    """Images whose file a launch would load instead of the cached copy (dyld_sim's device/inode/mtime test)."""
    view_root, host_dir = Path(view_root), Path(host_dir)
    dev = os.stat(view_root / 'usr/lib/dyld_sim').st_dev
    problems, matched, absent = [], 0, 0
    for name, mtime, inode in rows:
        rel = name.lstrip('/')
        p = host_dir / Path(rel).name if rel in HOST_REL else view_root / rel
        try:
            s = os.stat(p)
        except FileNotFoundError:
            if rel in HOST_REL:
                problems.append((name, 'host copy missing'))
            absent += 1   # dyld_sim finds no file to load at this path
            continue
        if (s.st_dev, s.st_ino, int(s.st_mtime)) == (dev, inode, mtime):
            matched += 1
        else:
            problems.append((name, 'identity (%d,%d,%d) != recorded (%d,%d,%d)' % (s.st_dev, s.st_ino, int(s.st_mtime), dev, inode, mtime)))
        if len(problems) >= limit:
            break
    return problems, matched, absent


# images every view links from the runtime; the last one is often a real file of the view's own
FILE_SYSTEM_PROBES = ('usr/lib/libobjc.A.dylib', 'usr/lib/libSystem.B.dylib', 'System/Library/Frameworks/Foundation.framework/Foundation')


def file_systems_apart(view_root, root):
    """Why no cache built for this view could be used, or None: dyld_sim takes a cached image only from the file system it is on
    itself (identity_problems), so an image of the view, or the generation's host-support copies (below root), on another one refuses
    every generation (issue #3: a runtime on a tmpfs, views on the disk). Asked before a build, which takes minutes to say it.
    A view without dyld_sim cannot be judged: None, and the build says what it finds."""
    view_root = Path(view_root)
    try:
        dev = os.stat(view_root / 'usr/lib/dyld_sim').st_dev
    except FileNotFoundError:
        return None
    for rel in FILE_SYSTEM_PROBES:
        try:
            if os.stat(view_root / rel).st_dev != dev:
                return 'the iOS runtime and the launch view are on two file systems (%s is not on the one of usr/lib/dyld_sim): put both on one' % rel
        except FileNotFoundError:
            continue
    if os.stat(root).st_dev != dev:
        return 'the shared-cache folder %s and the launch view are on two file systems: put both on one' % root
    return None


def _identity(p):
    s = os.stat(p)
    return (s.st_dev, s.st_ino, int(s.st_mtime))


def _owned_read_only(p):
    s = p.lstat()
    return stat.S_ISREG(s.st_mode) and store_trust.mine_or_shared(s, p) and not s.st_mode & 0o222


HEAL_ENV = 'FROSTLINE_DYLD_HEAL'   # lab 3 v75 (L3-0385): '0' = refuse a cache file whose mode alone changed (as before)
CTIME_STRICT_ENV = 'FROSTLINE_DYLD_CTIME_STRICT'   # lab 3 v75 (L3-0386): '1' = an image's ctime must match too (as before)
WITHDRAW_ENV = 'FROSTLINE_DYLD_WITHDRAW'   # lab 3 v75 (L3-0385): '0' = keep a refused generation in place (as before)


def _read_only_or_healed(p, healed, *, read_only=False):
    """lab 3 v75 (L3-0385): _owned_read_only, except that a regular file of this user whose only problem is a write bit is
    made read-only again (and named in healed). Generations share cache files and host copies by hard link (carry, L3-0376),
    and a mode is the inode's: a kit whose prune() chmod-ed every file of a generation it removed (canon <= 4.33) made the
    surviving generation's copy 0600 with its bytes intact (MEASURED lab 3 v74/v75: d1a1523f's .01 and host copies, ctime =
    476ce765's publication, digests equal to the receipt), and admission refused it as 'cache output differs' for good. The
    caller's digest check follows, after the mode is restored, so a changed content is still refused.

    lab 3 v81 (review 4.35 F5): the heal re-materializes the file instead of chmod-ing it. A chmod keeps the inode, and a
    write descriptor opened while the file was writable stays valid: its holder could rewrite the bytes after the digest
    check, and dyld would map them. The bytes are copied (a reflink where the file system has one) into a new 0444 file in the
    same directory, fsync-ed, and renamed over the name, so the caller's digest check reads an inode no earlier descriptor can
    write. The old inode is left to its other hard links (another generation heals its own copy when it is admitted)."""
    s = p.lstat()
    if not stat.S_ISREG(s.st_mode) or not store_trust.mine_or_shared(s, p):
        return False
    if not s.st_mode & 0o222:
        return True
    if s.st_uid != os.getuid() or read_only or store_trust.shared(p) or os.environ.get(HEAL_ENV, '1') == '0':   # the shared store is never healed
        return False
    src = os.open(p, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    tmp = p.parent / ('.%s.heal-%d' % (p.name, os.getpid()))
    dst = -1
    try:
        if os.fstat(src).st_ino != s.st_ino:
            raise OSError('cache file changed during healing')
        dst = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            import fcntl
            fcntl.ioctl(dst, 0x40049409, src)   # FICLONE: a reflink shares no writable state with the old inode
        except OSError:
            os.lseek(src, 0, os.SEEK_SET)
            while True:
                chunk = os.read(src, 1 << 20)
                if not chunk:
                    break
                view = memoryview(chunk)
                while view:
                    view = view[os.write(dst, view):]
        os.fsync(dst)
        os.fchmod(dst, 0o444)
        os.close(dst)
        dst = -1
        os.rename(tmp, p)
    except OSError:
        if dst >= 0:
            os.close(dst)
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    finally:
        os.close(src)
    healed.append(str(p.name if p.parent.name != 'host' else 'host/' + p.name))
    return True


class RebuildRequired(ValueError):
    """A permanent refusal bound to the generation instance that was inspected."""

    instance = None


def withdraw(root, gen_key, reason):
    if (os.environ.get(WITHDRAW_ENV, '1') == '0' or not isinstance(reason, RebuildRequired)
            or reason.instance is None or not re.fullmatch(r'[0-9a-f]{64}', gen_key)):
        return None
    root = Path(root)
    with _cache_lock(root):
        cleanup = _retire(root / gen_key, reason.instance)
    if cleanup is None:
        return None
    out = {'withdrawn': gen_key, 'reason': str(reason)[:200]}
    if cleanup:
        out['cleanup_error'] = cleanup
    return out


ADMISSION_VERDICT_VERSION = 1


def _receipt_identity(p):
    s = os.lstat(p)
    return [_token(s.st_dev), s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns]


def _verdict_path(verdict_dir, gen_key):
    return Path(verdict_dir) / ('dyld-admission-%s.json' % gen_key)


def admit(root, gen, sha, protection, writable_roots, view_root, view_binding=None, verdict_dir=None, *, read_only=False,
          lease_fds=None, view=None, lock_wait_s=None):
    """Admit a generation. When requested, transfer a lease fd to the launch under the namespace lock. lock_wait_s: how long it waits for
    that lock before it is CacheBusy (None: a start that somebody waits for)."""
    root = Path(root).resolve(strict=True)
    def attempt(relocate=False):
        instance = _instance(root / key(gen))
        try:
            out = _admit(root, gen, sha, protection, writable_roots, view_root, view_binding=view_binding,
                         verdict_dir=verdict_dir, read_only=read_only, relocate=relocate, heal=relocate)
        except RebuildRequired as refusal:
            if not read_only:
                refusal.instance = instance
            raise
        if not read_only:
            out['kit'] = note_kit(root, out['key'], view=view)
        if lease_fds is not None:
            lease_fds.append(_generation_lock(out['directory'], fcntl.LOCK_SH))
        return out

    wait_s = LAUNCH_LOCK_WAIT_S if lock_wait_s is None else lock_wait_s
    try:
        with _cache_lock(root, fcntl.LOCK_SH, timeout=wait_s):
            return attempt()
    except (MovedCache, HealRequired):
        if read_only:
            raise
    with _cache_lock(root, timeout=wait_s):
        return attempt(relocate=True)


class MovedCache(ValueError):
    pass


class HealRequired(ValueError):
    pass


def _verify_cache_files(directory, receipt, sha, protection, writable_roots, read_only, heal=False):
    def file_ok(path):
        if not (read_only or heal) and not _owned_read_only(path):
            st = path.lstat()
            if stat.S_ISREG(st.st_mode) and st.st_uid == os.getuid() and os.environ.get(HEAL_ENV, '1') != '0':
                raise HealRequired(str(path))
        return _read_only_or_healed(path, healed, read_only=read_only or not heal)

    names = [r['name'] for r in receipt['files']]
    if BASE not in names or len(set(names)) != len(names) or not all(NAME.fullmatch(n) for n in names):
        raise RebuildRequired('invalid cache file list')
    present = sorted(p.name for p in directory.iterdir() if NAME.fullmatch(p.name))
    if present != sorted(names):
        raise RebuildRequired('cache directory holds other cache files')
    healed = []
    for row in receipt['files']:
        p = directory / row['name']
        if not file_ok(p) or p.stat().st_size != row['bytes'] or sha(p) != row['sha256']:
            raise RebuildRequired('cache output differs: ' + row['name'])
    host = directory / 'host'
    t_prot = time.monotonic()
    problem = protection(host, writable_roots)
    protection_s = time.monotonic() - t_prot
    if problem:
        raise ValueError(problem)
    for n in HOST:
        p = host / n
        if not file_ok(p) or sha(p) != receipt['generation']['host'][n]:
            raise RebuildRequired('host-support copy differs: ' + n)
    return healed, protection_s


def _admit(root, gen, sha, protection, writable_roots, view_root, view_binding=None, verdict_dir=None, *,
           read_only=False, relocate=False, heal=False):
    """The admitted generation for this launch, or ValueError with the reason. view_root is the Linux path of the
    DYLD_ROOT_PATH this launch gives the app (its resource view).

    lab 4 L4-0090 (opt-in, run.py --dyld-admission-verdict): view_binding = the resource view generation this launch mounted
    read-only ({'key', 'identity'}: its view-cache key and the full lstat tree identity recorded when it was built, which the
    view cache re-checks in the background and revokes the launch on any difference) and verdict_dir = the protected verdict
    store. After a full admission against that view, the result is recorded (owner-only, outside every guest root) with the
    receipt's identity and the identities of the cache files and host copies. A later admission of the same generation against
    the same view generation takes the image table, image identities and aliases from that record instead of reading the cache
    and stat-ing every image of the view (MEASURED after a cache drop: 1,664 image stats of inode tables and directories, the
    largest part of the admission stage). Everything else is checked as before: protection of every directory, the receipt (its
    identity must equal the recorded one), the cache file list and digests, the host-support copies. What the record trusts is
    exactly what the view's own reuse already trusts: the stored view is unchanged until its background tree check. Without a
    binding (the default, and every direct caller) the full checks run unchanged."""
    timing = {}
    t_start = time.monotonic()
    root = Path(root).resolve(strict=True)
    t_prot = time.monotonic()   # lab 4 L4-0093: the protection checks are timed (MEASURED 0.17 s against 2,027 roots)
    directory = root / key(gen)
    problem = protection(root, writable_roots)
    if problem:
        raise ValueError(problem)
    try:
        directory.lstat()
    except FileNotFoundError:
        raise CacheAbsent(str(directory)) from None
    problem = protection(directory, writable_roots)
    if problem:
        raise ValueError(problem)
    timing['protection_s'] = round(time.monotonic() - t_prot, 4)
    receipt_path = directory / 'receipt.json'
    if receipt_path.is_symlink() or not _owned_read_only(receipt_path) or receipt_path.stat().st_size > 1 << 20:
        raise ValueError('unprotected cache receipt')
    before = receipt_path.stat()
    receipt = json.loads(receipt_path.read_text())
    if receipt.get('kind') != 'frostline-derived-dyld-cache' or receipt.get('generation') != gen:
        raise ValueError('cache generation differs')
    healed, host_protection_s = _verify_cache_files(directory, receipt, sha, protection, writable_roots, read_only, heal=heal)
    timing['protection_s'] = round(timing['protection_s'] + host_protection_s, 4)
    if healed:
        timing['healed'] = healed
    host = directory / 'host'
    timing['receipt_files_s'] = round(time.monotonic() - t_start, 4)
    bound = None
    if view_binding is not None and verdict_dir is not None and view_binding.get('key') and view_binding.get('identity'):
        bound = {'version': ADMISSION_VERDICT_VERSION, 'key': key(gen), 'receipt': _receipt_identity(receipt_path),
                 'files': {r['name']: _receipt_identity(directory / r['name']) for r in receipt['files']},
                 'host': {n: _receipt_identity(host / n) for n in HOST}, 'view_key': view_binding['key'],
                 'view_identity': view_binding['identity'], 'view_root_dev': _token(os.stat(Path(view_root) / 'usr/lib/dyld_sim').st_dev)}
        vp = _verdict_path(verdict_dir, bound['key'])
        try:
            vs = vp.lstat()
            recorded = json.loads(vp.read_text()) if stat.S_ISREG(vs.st_mode) and vs.st_uid == os.getuid() and not vs.st_mode & 0o077 else None
        except (OSError, ValueError):
            recorded = None
        if recorded and {k: recorded.get(k) for k in bound} == bound:
            after = receipt_path.stat()
            if (before.st_ino, before.st_mtime_ns, before.st_ctime_ns) != (after.st_ino, after.st_mtime_ns, after.st_ctime_ns):
                raise ValueError('cache receipt changed during admission')
            timing['total_s'] = round(time.monotonic() - t_start, 4)
            return {'key': key(gen), 'directory': str(directory), 'images': recorded['images'], 'matched': recorded['matched'],
                    'absent': recorded['absent'], 'receipt_sha256': sha(receipt_path), 'files': receipt['files'], 'generation': gen,
                    'verdict': 'recorded admission of this view generation', 'timing': timing}
    rows = image_table(directory / BASE)
    timing['image_table_s'] = round(time.monotonic() - t_start, 4)
    if len(rows) != receipt['images']:
        raise RebuildRequired('image count differs from the receipt')
    problems, matched, absent = identity_problems(rows, view_root, host)
    timing['image_identities_s'] = round(time.monotonic() - t_start, 4)
    dev = os.stat(Path(view_root) / 'usr/lib/dyld_sim').st_dev
    identities = receipt.get('identities', {})
    if (problems or any(not _device_is(ident[0], dev) for ident in identities.values())) and identities:
        if not relocate:
            raise MovedCache('cache image identities require verification')
        relocation = _relocate(directory, receipt, view_root, sha, protection, writable_roots)
        return dict(_admit(root, gen, sha, protection, writable_roots, view_root, view_binding=view_binding,
                      verdict_dir=verdict_dir), relocation=relocation)
    if problems:
        raise RebuildRequired('image identity differs: %s: %s' % problems[0])
    # lab 3 v75 (L3-0386): a difference in ctime alone is accepted (the carry's rule, _carry_check): another kit's view build
    # hard-links the same runtime inodes, which bumps their ctime only, and the kit rolled back to was refused for good
    # (MEASURED lab 3 v75 R2 step 3: 'image file changed since generation: .../RawCamera' after kit B's view build). Device,
    # inode, size and mtime_ns must still match, and dyld_sim's own identity test above still runs. Kill switch
    # FROSTLINE_DYLD_CTIME_STRICT=1.
    strict = os.environ.get(CTIME_STRICT_ENV, '0') == '1'
    ctime_only = 0
    for name, ident in receipt.get('identities', {}).items():
        try:
            s = os.stat(Path(view_root) / name.lstrip('/'))
        except FileNotFoundError:
            if not relocate:
                raise MovedCache('tracked cache image missing from view: ' + name) from None
            relocation = _relocate(directory, receipt, view_root, sha, protection, writable_roots)
            return dict(_admit(root, gen, sha, protection, writable_roots, view_root, view_binding=view_binding,
                              verdict_dir=verdict_dir), relocation=relocation)
        if not (_device_is(ident[0], s.st_dev) and [s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns] == list(ident[1:5])):
            if strict or not (_device_is(ident[0], s.st_dev) and [s.st_ino, s.st_size, s.st_mtime_ns] == list(ident[1:4])):
                raise RebuildRequired('image file changed since generation: ' + name)
            ctime_only += 1
    if ctime_only:
        timing['ctime_only'] = ctime_only
    if 'identities' not in receipt:
        raise ValueError('generation has no full image identities')
    recorded = {name: (mtime, inode) for name, mtime, inode in rows}
    dev = os.stat(Path(view_root) / 'usr/lib/dyld_sim').st_dev
    for alias, name in receipt.get('aliases', []):   # an alias that no longer resolves to its image's file would split it
        try:
            s = os.stat(Path(view_root) / alias.lstrip('/'))
        except FileNotFoundError:
            continue
        if name not in recorded or (s.st_dev, s.st_ino, int(s.st_mtime)) != (dev, recorded[name][1], recorded[name][0]):
            raise RebuildRequired('alias identity differs: ' + alias)
    after = receipt_path.stat()
    if (before.st_ino, before.st_mtime_ns, before.st_ctime_ns) != (after.st_ino, after.st_mtime_ns, after.st_ctime_ns):
        raise ValueError('cache receipt changed during admission')
    timing['total_s'] = round(time.monotonic() - t_start, 4)
    if bound is not None and not read_only:   # L4-0090: record this full admission for the same view generation
        try:
            vp = _verdict_path(verdict_dir, bound['key'])
            tmp = vp.with_name(vp.name + '.%d.tmp' % os.getpid())
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w') as f:
                json.dump(dict(bound, images=len(rows), matched=matched, absent=absent, recorded=time.time()), f)
            os.replace(tmp, vp)
            timing['verdict'] = 'recorded'
        except OSError as error:
            timing['verdict'] = 'not recorded: %r' % (error,)
    return {'key': key(gen), 'directory': str(directory), 'images': len(rows), 'matched': matched, 'absent': absent,
            'receipt_sha256': sha(receipt_path), 'files': receipt['files'], 'generation': gen, 'timing': timing}


ROOT_LINKS = ('System', 'Developer')


def link_roots(prefix, view_root):
    """Images served from the cache report their install name (/System/Library/...) as their path (dyld PrebuiltLoader
    path()), where images loaded from disk report a rooted or real path. NSBundle bundleForClass:, CFBundle and dladdr
    users then open /System/... in the prefix, which has no such directory: SwiftUI's systemAssetManager force-unwrap
    trapped (MEASURED Ice Cubes). As a simulator on a Mac sees those paths, the prefix's missing top-level System and
    Developer become links to the launch's runtime view, written as Darling host paths (/Volumes/SystemRoot/<view>):
    the view's own escaping relative links (the CoreGlyphs bundle) then resolve exactly as they do for an image loaded
    from the view; through a prefix-relative link Darling clamps them at the prefix root and SFSCoreGlyphsBundle +public
    returned nil (MEASURED). Names the prefix has are never replaced."""
    out = []
    prefix, view_root = Path(prefix), Path(view_root)
    for name in ROOT_LINKS:
        p = prefix / name
        if os.path.lexists(p) or not (view_root / name).is_dir():
            continue
        target = SYSTEM_ROOT + str(view_root / name)
        os.symlink(target, p)
        out.append({'path': str(p), 'target': target})
    return out


def link_host(prefix, directory):
    """Point the prefix's host-support libraries at the generation's protected copies, written as Darling resolves
    an absolute link (/Volumes/SystemRoot/<host path>). Returns the replaced paths."""
    out = []
    for rel in HOST_REL:
        p = Path(prefix) / rel
        target = SYSTEM_ROOT + str(Path(directory) / 'host' / p.name)
        tmp = p.with_name(p.name + '.dyld-cache-link')
        if tmp.is_symlink() or tmp.exists():
            tmp.unlink()
        os.symlink(target, tmp)
        os.replace(tmp, p)
        out.append({'path': str(p), 'target': target})
    return out


def _install_name(path):
    """LC_ID_DYLIB of a thin 64-bit Mach-O dylib, else None."""
    with open(path, 'rb') as f:
        head = f.read(32)
        if len(head) < 32 or head[:4] != MACHO[0] or struct.unpack_from('<I', head, 12)[0] != 6:
            return None
        ncmds, size = struct.unpack_from('<II', head, 16)
        cmds = f.read(size)
    off = 0
    for _ in range(ncmds):
        if off + 8 > len(cmds):
            return None
        cmd, cmdsize = struct.unpack_from('<II', cmds, off)
        if cmd == 0xd and cmdsize >= 12:   # LC_ID_DYLIB
            name_off = struct.unpack_from('<I', cmds, off + 8)[0]
            return cmds[off + name_off:off + cmdsize].split(b'\0', 1)[0].decode()
        off += cmdsize
    return None


def _input_tree(view_root, input_dir, room=None):
    """The builder's -root: a copy of every Mach-O image the launch's view resolves to, each at its install name, with
    every other view path to it a symlink to that name, as in the runtime. Sources are never linked or modified (a hard
    link changes their link count and ctime, which the view and base-layer integrity checks rightly treat as tampering).
    Each copy is taken from one open descriptor whose identity (device, inode, size, mtime, ctime) is the same before
    and after the copy; that identity is what dyld_sim will find at the path, and is returned for rebinding. Copies are
    0555: the builder only considers executable framework binaries. The view is walked where the launch mounts it (its
    relative links resolve only there). `room` is told the bytes of all copies before the first one, and may refuse.
    Returns ({install name: (st_dev, st_ino, int mtime)}, [(view path, install name)],
    {install name: (st_dev, st_ino, st_size, st_mtime_ns, st_ctime_ns)})."""
    view_root = Path(view_root)
    input_dir = Path(input_dir)
    input_dir.mkdir(mode=0o700, exist_ok=True)
    images, aliases = {}, []

    def walk(d, ancestors):
        try:
            entries = sorted(os.scandir(d), key=lambda e: e.name)
        except (FileNotFoundError, NotADirectoryError, PermissionError):
            return
        for e in entries:
            p = Path(e.path)
            try:
                if e.is_dir(follow_symlinks=True):
                    real = os.path.realpath(p)
                    if real not in ancestors:   # cycle protection only: aliases of one directory are all walked
                        walk(p, ancestors | {real})
                    continue
                s = p.stat()
                if not stat.S_ISREG(s.st_mode) or s.st_size < 4096:
                    continue
                with p.open('rb') as f:
                    if f.read(4) not in MACHO:
                        continue
                rel = '/' + str(p.relative_to(view_root))
                name = _install_name(p) or rel
                if name not in images:
                    if name != rel and not (view_root / name.lstrip('/')).exists():
                        name = rel   # an install name with no file in the view: keep the image where it is
                    images.setdefault(name, None)
                if rel != name:
                    aliases.append((rel, name))
            except (FileNotFoundError, NotADirectoryError):
                continue

    for top in ('usr/lib', 'System/Library'):
        walk(view_root / top, {os.path.realpath(view_root / top)})
    if room is not None:
        room(sum((view_root / name.lstrip('/')).stat().st_size for name in images))
    identities, full = {}, {}
    for name in images:
        out = input_dir / name.lstrip('/')
        out.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(view_root / name.lstrip('/'), os.O_RDONLY | os.O_CLOEXEC)
        try:
            before = os.fstat(fd)
            with os.fdopen(os.dup(fd), 'rb') as f, open(out, 'xb') as w:
                shutil.copyfileobj(f, w, 1 << 20)
            after = os.fstat(fd)
        finally:
            os.close(fd)
        ident = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
        if ident(before) != ident(after) or out.stat().st_size != before.st_size:
            raise ValueError('view image changed while it was copied: ' + name)
        out.chmod(0o555)
        identities[name] = (before.st_dev, before.st_ino, int(before.st_mtime))
        full[name] = ident(before)
    for rel, name in aliases:
        out = input_dir / rel.lstrip('/')
        if out.exists() or out.is_symlink():
            continue
        out.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.symlink(os.path.relpath(input_dir / name.lstrip('/'), out.parent), out)
    return identities, aliases, full


def _file_sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


LINEAGE_ENV = 'FROSTLINE_DYLD_CARRY_LINEAGE'   # lab 3 v73 (L3-0382): '0' = always walk the view for aliases
CARRY_ENV = 'FROSTLINE_DYLD_CARRY'   # lab 3 v72 (L3-0376): '0' = never carry a generation forward (always build)


def _view_links(view_root, targets):
    """Every view path under usr/lib and System/Library (the tree _input_tree walks: directory links followed, cycles cut)
    whose file has one of the (st_dev, st_ino, int mtime) identities in targets: a path with the identity of an image's file
    is a path to that very file, which is what _input_tree's alias filter keeps. Cycles are cut by directory identity (the
    same directory as its realpath); a regular file is ruled out by its directory-entry inode without a stat, a link is
    stat()ed once; the top-level subtrees are walked on threads (stat releases the GIL)."""
    from concurrent.futures import ThreadPoolExecutor
    view_root = Path(view_root)
    found = []
    inodes = {ino for _, ino, _ in targets}

    def entries(d):
        try:
            return sorted(os.scandir(d), key=lambda e: e.name)
        except (FileNotFoundError, NotADirectoryError, PermissionError):
            return []

    def step(e, dev, ancestors, jobs):
        """one directory entry: a directory to descend into goes to jobs as (path, dev, ancestors); a file is checked."""
        try:
            if e.is_symlink():
                s = os.stat(e.path)
                if stat.S_ISDIR(s.st_mode):
                    key = (s.st_dev, s.st_ino)
                    if key not in ancestors:
                        jobs.append((e.path, s.st_dev, ancestors | {key}))
                    return
            elif e.is_dir(follow_symlinks=False):
                key = (dev, e.inode())
                if key not in ancestors:
                    jobs.append((e.path, dev, ancestors | {key}))
                return
            elif e.inode() not in inodes:
                return
            else:
                s = os.stat(e.path)
        except (FileNotFoundError, NotADirectoryError):
            return
        if stat.S_ISREG(s.st_mode) and (s.st_dev, s.st_ino, int(s.st_mtime)) in targets:
            found.append(('/' + os.path.relpath(e.path, view_root), targets[(s.st_dev, s.st_ino, int(s.st_mtime))]))

    def walk(d, dev, ancestors):
        jobs = []
        for e in entries(d):
            step(e, dev, ancestors, jobs)
        for job in jobs:
            walk(*job)

    tops = []
    for top in ('usr/lib', 'System/Library'):
        root = view_root / top
        try:
            s = os.stat(root)
        except FileNotFoundError:
            continue
        for e in entries(root):
            step(e, s.st_dev, {(s.st_dev, s.st_ino)}, tops)
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(lambda j: walk(*j), tops))
    return found


def _trie_names(directory):
    """The install names and alias paths in a generation's dylib path trie."""
    import mmap
    path = Path(directory) / BASE
    with open(path, 'rb') as f:
        mm = mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ)
        try:
            trie_addr, trie_size = struct.unpack_from('<QQ', mm, 0x108)
        finally:
            mm.close()
    for p in [path] + sorted(Path(directory).glob(BASE + '.[0-9][0-9]')):
        with open(p, 'rb') as g:
            sub = mmap.mmap(g.fileno(), 0, access=mmap.ACCESS_READ)
            try:
                so, sc = struct.unpack_from('<II', sub, 16)
                for i in range(sc):
                    a, size, off, _, _ = struct.unpack_from('<QQQII', sub, so + 32 * i)
                    if a <= trie_addr < a + size:
                        return set(_trie_parse(bytes(sub[off + trie_addr - a:off + trie_addr - a + trie_size])))
            finally:
                sub.close()
    raise ValueError('cache path trie not found')


def _carry_check(directory, receipt, view_root, protection, writable_roots, lineage=None, *, relocating=False):
    """None when the generation in directory is exactly what a build for view_root would produce, else the reason.
    A build's bytes depend on the view only through the images it caches (copied by content, identity rebound to the view
    file) and the alias paths it adds to the trie. So: every cached image's view file is the same file (device, inode,
    size, mtime_ns; only ctime may differ: a new view's hard links bump the shared inode's ctime), dyld_sim's own identity
    test passes for every image, and the view's alias paths to cached images are exactly the trie's aliases."""
    for d in (directory, directory / 'host'):
        problem = protection(d, writable_roots)
        if problem:
            return problem
    if not _owned_read_only(directory / 'receipt.json'):
        return 'unprotected receipt'
    view_root = Path(view_root)
    ids = receipt.get('identities') or {}
    digests = receipt.get('digests') or {}
    device = (view_root / 'usr/lib/dyld_sim').stat().st_dev if relocating else None
    if relocating and any((directory / 'host' / name).stat().st_dev != device for name in HOST):
        return 'cached images, host copies and dyld_sim must share a filesystem'
    full, rebind, missing = {}, {}, {}
    timing, t0 = {}, time.monotonic()
    view_instance = _instance(view_root) if relocating else None
    for name, ident in ids.items():
        path = view_root / name.lstrip('/')
        try:
            s = path.stat()
        except FileNotFoundError:
            if not relocating:
                return 'cached image left the view: ' + name
            missing[path] = _instance(path.parent)
            continue
        if relocating and s.st_dev != device:
            return 'cached images, host copies and dyld_sim must share a filesystem'
        if relocating or not (_device_is(ident[0], s.st_dev) and [s.st_ino, s.st_size, s.st_mtime_ns] == list(ident[1:4])):
            # another file: acceptable only as a copy of the very bytes the generation cached (then its identity is rebound)
            if s.st_size != ident[2] or name not in digests:
                raise RebuildRequired('cached image file differs: ' + name)
            digest = _file_sha256(view_root / name.lstrip('/'))
            if relocating:
                current = (view_root / name.lstrip('/')).stat()
                if (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns, current.st_ctime_ns) != (
                        s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns):
                    return 'cached image changed during verification: ' + name
            if digest != digests[name]:
                raise RebuildRequired('cached image content differs: ' + name)
            rebind[name] = (s.st_dev, s.st_ino, int(s.st_mtime))
        full[name] = [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns]
    if missing:
        problem = protection(view_root, writable_roots)
        if problem:
            return problem
        if view_instance is None or _instance(view_root) != view_instance:
            return 'view changed during verification'
        for path, parent_instance in missing.items():
            try:
                path.stat()
            except FileNotFoundError:
                if _instance(path.parent) == parent_instance:
                    continue
            return 'view changed during verification: ' + str(path)
        raise RebuildRequired('cached image left the view: ' + str(next(iter(missing))))
    timing['images_s'] = round(time.monotonic() - t0, 2)
    rows = image_table(directory / BASE)
    if len(rows) != receipt.get('images'):
        return 'image count differs from the receipt'
    if relocating:
        dev = (view_root / 'usr/lib/dyld_sim').stat().st_dev
        for name, _, _ in rows:
            rel = name.lstrip('/')
            if rel in HOST_REL:
                rebind[name] = _identity(directory / 'host' / Path(rel).name)
            elif name not in full and (view_root / rel).exists():
                return 'unverified cached image: ' + name
        if any(ident[0] != dev for ident in rebind.values()):
            return 'cached images, host copies and dyld_sim must share a filesystem'
    problems, _, _ = identity_problems([r for r in rows if r[0] not in rebind], view_root, directory / 'host')
    timing['table_s'] = round(time.monotonic() - t0 - timing['images_s'], 2)
    if problems:
        return 'image identity differs: %s: %s' % problems[0]
    cached = {name: (full[name][0], full[name][1], int(full[name][3] // 1000000000)) for name in full}
    targets = {v: k for k, v in cached.items()}
    entries = _trie_names(directory)
    old = sorted([a, n] for a, n in receipt.get('aliases', []))
    native = entries - {a for a, _ in old}
    # lab 3 v73 (L3-0382): the view was built from the very view this generation was made for (built, or carried and checked),
    # and its recorded delta from it holds no directory or link change, no file shared with the runtime and no copy at a cached
    # image's path: then this walk would find exactly that view's aliases, which are the generation's. Kill switch
    # FROSTLINE_DYLD_CARRY_LINEAGE=0.
    lin = lineage or {}
    if lin and os.environ.get(LINEAGE_ENV, '1') != '0' and lin.get('donor') == (receipt.get('generation') or {}).get('view') \
            and lin.get('same_runtime') and lin.get('structure') == 0 and lin.get('hard') == 0 \
            and lin.get('files_n') == len(lin.get('files') or []) \
            and not {f.lstrip('/') for f in lin.get('files') or []} & {n.lstrip('/') for n in ids}:
        timing.update(links_s=0.0, aliases='lineage:' + lin['donor'][:12])
        return None, full, rebind, timing
    t_links = time.monotonic()
    found = _view_links(view_root, targets)
    timing['links_s'] = round(time.monotonic() - t_links, 2)
    new = sorted([a, n] for a, n in set(found) if a != n and a not in native and n in entries)
    if new != old:
        extra = [x for x in new if x not in old][:1] or [x for x in old if x not in new][:1]
        raise RebuildRequired('alias paths differ: %s' % (extra,))
    return None, full, rebind, timing


def _relocate(directory, receipt, view_root, sha, protection, writable_roots, generation=None):
    """Rebind verified cache bytes to the identities on the new filesystem."""
    instance = _instance(directory)
    checked = _carry_check(directory, receipt, view_root, protection, writable_roots, relocating=True)
    if isinstance(checked, str):
        raise ValueError(checked)
    _, identities, rebind, timing = checked
    gen = receipt['generation'] if generation is None else generation
    final = directory.parent / key(gen)
    _remove_dead_partials(directory.parent)
    work, held_work = store_carry.work_dir(directory.parent, directory.name + '.relocate')
    try:
        staged = work / final.name
        staged.mkdir(mode=0o700)
        copy = store_carry.links_across(directory, staged)   # a published generation: copied, never relocated in place
        if copy and final == directory:
            raise ValueError('a published generation cannot be relocated in place')
        timing['copied_mb'] = store_carry.copy_room(directory, staged, HOST) >> 20 if copy else 0
        (staged / 'host').mkdir(mode=0o700)
        for name in HOST:
            store_carry.place(directory / 'host' / name, staged / 'host' / name, copy)
        rebind.update(store_carry.host_rebind(image_table(directory / BASE), staged / 'host', HOST_REL, _identity) if copy else {})
        files = []
        for row in receipt['files']:
            name = row['name']
            dest = staged / name
            if name == BASE:
                shutil.copyfile(directory / name, dest)
                if _rebind(dest, rebind) != len(rebind):
                    raise ValueError('incomplete cache relocation')
                dest.chmod(0o444)
                row = dict(row, sha256=sha(dest))
            else:
                store_carry.place(directory / name, dest, copy)
            files.append(row)
        if (directory / 'cache.map').is_file():
            store_carry.place(directory / 'cache.map', staged / 'cache.map', copy)
        problems, matched, absent = identity_problems(image_table(staged / BASE), view_root, staged / 'host')
        if problems:
            raise ValueError('rebound image identity differs: %s: %s' % problems[0])
        out = staged / 'receipt.json'
        out.write_text(json.dumps(dict(receipt, generation=gen, identities={n: _persist(v) for n, v in identities.items()}, files=files, matched=matched, absent=absent),
                                  indent=1, sort_keys=True))
        out.chmod(0o444)
        _admit(work, gen, sha, protection, writable_roots, view_root, read_only=True)
        if instance is None or _instance(directory) != instance:
            raise OSError('cache donor changed before publication')
        if copy:
            store_carry.leaves_room(staged, 0)
        published = _publish(staged, final, replace=instance if final == directory else None)
        result = {'state': 'relocated' if published else 'already-published', 'from': directory.name,
                  'rebound': len(rebind), 'copied': copy, 'timing': timing, 'images': receipt['images'],
                  'aliases': len(receipt.get('aliases', []))}
    except BaseException:
        store_carry.release(held_work)
        try:
            _remove_tree(work)
        except OSError:
            pass
        raise
    store_carry.release(held_work)
    try:
        _remove_tree(work)
        result['pruned'] = _prune(directory.parent, final.name)
    except OSError as error:
        result['cleanup_error'] = repr(error)
    return result


def carry(root, gen, sha, protection, writable_roots, view_root, log=None, lineage=None, wait_s=None, lock_wait_s=None):
    """Publish gen by carrying forward an existing generation with the same runtime and builder inputs
    that is exactly what a build for this launch's view would produce
    (_carry_check). Its cache files are hard-linked (same bytes, same digests), the host copies are copied and re-hashed, and
    the receipt names gen with the view's current full identities. A kit update that changes only runtime additions (the
    usual fix) gives a new view key and so a new generation key, but caches none of the changed files: before this, the first
    launch after it ran without the cache (MEASURED lab 3 v71: MapTiles56 117 s, Toga failed) and a 2.5-4 min build followed.
    Returns the record; raises ValueError (the caller keeps today's path: launch uncached, build in the background).
    xct-dyld-cache-2 (F1): the check and copy hold no namespace lock, only the publication does (store_carry.key_lock)."""
    root = Path(root).resolve(strict=True)
    final, leases = root / key(gen), []
    with store_carry.key_lock(root, final.name, store_carry.carry_wait_s(wait_s), CacheBusy, lambda: os.path.lexists(final)) as waited:
        if os.path.lexists(final):   # the launch this one waited for published it (a key is renamed into place whole)
            store_carry.settle(_cache_lock, root, CacheBusy)
            return {'state': 'already-published', 'waited_s': waited}
        try:
            with _cache_lock(root, timeout=0):
                _remove_dead_partials(root)   # a carry or build killed mid-way (its process gone) leaves its working directory
                store_carry.reap_key_locks(root)
        except CacheBusy:
            pass   # an admission holds the lock (it hashes a new copy under it): the next carry reaps them
        try:
            return dict(_carry(root, gen, sha, protection, writable_roots, view_root, lineage, leases, lock_wait_s), waited_s=waited)
        finally:
            store_carry.release(leases)


def _carry(root, gen, sha, protection, writable_roots, view_root, lineage, leases, lock_wait_s=None):
    started = time.monotonic()
    if os.environ.get(CARRY_ENV, '1') == '0':
        raise ValueError('carry-forward off (%s=0)' % CARRY_ENV)
    root = Path(root).resolve(strict=True)
    problem = protection(root, writable_roots)
    if problem:
        raise ValueError(problem)
    final = root / key(gen)
    # A locally sealed receipt changes after import. Candidate selection uses verified runtime/tool
    # content, and a changed receipt requires full verification of every image and alias below.
    local_keys = {'view', 'base_receipt'}
    same = {k: v for k, v in gen.items() if k not in local_keys}
    older = dict(same, generator=GENERATOR_BEFORE_NAMES) if same.get('generator') == GENERATOR else same
    cands = []
    for p in root.iterdir():
        if not (re.fullmatch(r'[0-9a-f]{64}', p.name) and p.is_dir()):
            continue
        try:
            receipt_path = p / 'receipt.json'
            if not _owned_read_only(receipt_path) or receipt_path.stat().st_size > 1 << 20:
                continue
            r, mtime = json.loads(receipt_path.read_text()), p.stat().st_mtime   # unlocked: a generation can go meanwhile
        except (OSError, ValueError):
            continue
        g = {k: v for k, v in (r.get('generation') or {}).items() if k not in local_keys}
        if r.get('kind') == 'frostline-derived-dyld-cache' and 'identities' in r and g in (same, older):
            cands.append((g == same, mtime, p, r))
    if not cands:
        raise NoDonor('no generation of the same runtime, host libraries, tools and generator')
    reasons = []
    for current, _, p, r in sorted(cands, key=lambda c: c[:2], reverse=True)[:KEEP_GENERATIONS]:
        held = len(leases)
        try:
            lease, instance = store_carry.lease_donor(p, _generation_lock, _instance)   # not retired or moved while copied
            leases.append(lease)
            for path in (p, p / 'host'):
                problem = protection(path, writable_roots)
                if problem:
                    raise ValueError(problem)
            if instance is None or not _owned_read_only(p / 'receipt.json') or key(r['generation']) != p.name:
                raise ValueError('invalid donor receipt')
            _verify_cache_files(p, r, sha, protection, writable_roots, read_only=True)
            dev = (Path(view_root) / 'usr/lib/dyld_sim').stat().st_dev
            if r['generation'].get('base_receipt') != gen.get('base_receipt') or any(
                    not _device_is(ident[0], dev) for ident in r['identities'].values()):
                if not current:
                    raise ValueError('a cache of the older generator is not relocated')
                with _cache_lock(root, timeout=lock_wait_s or LAUNCH_LOCK_WAIT_S):   # a relocation runs under the namespace lock, as before
                    out = _relocate(p, r, view_root, sha, protection, writable_roots, generation=gen)
                out['seconds'] = round(time.monotonic() - started, 2)
                return out
            checked = _carry_check(p, r, view_root, protection, writable_roots, lineage)
        except (OSError, ValueError, struct.error) as error:
            checked = repr(error)
        if not isinstance(checked, tuple):
            store_carry.release(leases, held)   # a refused donor stays free to withdraw or prune
            reasons.append('%s: %s' % (p.name[:12], checked))
            continue
        full, rebind, timing = checked[1], checked[2], checked[3]
        t_check = time.monotonic() - started
        staging, held_work = store_carry.work_dir(root, key(gen) + '.carry')
        try:
            copy = store_carry.links_across(p, staging)   # a published donor is another mount: copies, host rows rebound
            timing['copied_mb'] = store_carry.copy_room(p, staging, HOST) >> 20 if copy or not current else 0
            (staging / 'host').mkdir(mode=0o700)
            for n in HOST:   # hard links keep the identities the cache recorded (dyld_sim checks them)
                store_carry.place(p / 'host' / n, staging / 'host' / n, copy)
                if sha(staging / 'host' / n) != gen['host'][n]:
                    raise RebuildRequired('host-support copy differs: ' + n)
            rebind = dict(rebind, **store_carry.host_rebind(image_table(p / BASE), staging / 'host', HOST_REL, _identity)) if copy else rebind
            names = sorted(f.name for f in p.iterdir() if NAME.fullmatch(f.name))
            if sorted(x['name'] for x in r['files']) != names:
                raise RebuildRequired('cache directory holds other cache files')
            files, written = {x['name']: x for x in r['files']}, []
            for n in names:
                if rebind and n == BASE:   # the image table lives in the main file: a private copy, rebound
                    t_copy = time.monotonic()
                    shutil.copyfile(p / n, staging / n)
                    timing['copy_s'] = round(time.monotonic() - t_copy, 2)
                    rebound = _rebind(staging / n, rebind, sync=False)
                    if rebound != len(rebind):
                        raise ValueError('rebound %d of %d images' % (rebound, len(rebind)))
                    written = [n]
                else:
                    store_carry.place(p / n, staging / n, copy or not current)
            if not current:
                t_names, written = time.monotonic(), names
                for n in names:
                    (staging / n).chmod(0o600)
                r = dict(r, names_first=_names_first(staging, sync=False))
                timing['names_s'] = round(time.monotonic() - t_names, 2)
            for n in written:
                (staging / n).chmod(0o444)
                files[n] = {'name': n, 'bytes': (staging / n).stat().st_size, 'sha256': sha(staging / n)}
            if (p / 'cache.map').is_file():
                store_carry.place(p / 'cache.map', staging / 'cache.map', copy)
            problems = copy and identity_problems(image_table(staging / BASE), view_root, staging / 'host')[0]
            if problems:
                raise ValueError('copied cache identity differs: %s: %s' % problems[0])
            receipt = dict(r, generation=gen, identities={n: _persist(v) for n, v in full.items()}, created=time.time(), files=[files[n] for n in sorted(files)],
                           carried={'from': p.name, 'from_view': (r.get('generation') or {}).get('view'), 'check_s': round(t_check, 2),
                                    'rebound': sorted(rebind), 'copied': copy or not current, 'renewed': not current,
                                    'rule': 'same runtime, host libraries, tools, %s; cached images (same file, or a copy '
                                            'of the same bytes, rebound) and aliases unchanged'
                                            % ('generator' if current else 'the generator before this one, its names moved here')})
            (staging / 'receipt.json').write_text(json.dumps(receipt, indent=1, sort_keys=True))
            (staging / 'receipt.json').chmod(0o444)
            store_carry.sync_tree(staging, _sync)   # most of a copy's 30 s, before the namespace lock
            if copy or not current:
                store_carry.leaves_room(staging, 0)
            with _cache_lock(root, timeout=max(lock_wait_s or 0, store_carry.PUBLISH_LOCK_WAIT_S)):
                if instance is None or _instance(p) != instance:
                    raise OSError('cache donor changed before publication')
                store_carry.release(held_work)   # under the namespace lock: published, its lock is the generation's lease
                if not _publish(staging, final):
                    _remove_tree(staging)
                    return {'state': 'already-published'}
                out = {'state': 'carried', 'from': p.name, 'from_view': receipt['carried']['from_view'], 'check_s': round(t_check, 2),
                       'rebound': len(rebind), 'copied': copy or not current, 'renewed': not current, 'timing': timing,
                       'seconds': round(time.monotonic() - started, 2), 'images': r.get('images'), 'aliases': len(r.get('aliases', [])),
                       'refused': reasons}
                store_carry.release(leases)   # the donor may go now
                try:
                    out['pruned'] = _prune(root, final.name)
                except OSError as error:
                    out['cleanup_error'] = repr(error)
            return out
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            store_carry.release(held_work)
            raise
    raise ValueError('; '.join(reasons)[:600])


def _uleb(value):
    out = bytearray()
    while True:
        byte = value & 0x7f
        value >>= 7
        out.append(byte | (0x80 if value else 0))
        if not value:
            return bytes(out)


def _read_uleb(b, i):
    result = shift = 0
    while True:
        byte = b[i]
        i += 1
        result |= (byte & 0x7f) << shift
        shift += 7
        if byte < 0x80:
            return result, i


def _trie_parse(t):
    """{path: image index} from a dyld cache path trie (the Mach-O export-trie layout dyld's trieWalk reads)."""
    out, stack = {}, [(0, '')]
    while stack:
        off, prefix = stack.pop()
        size, i = _read_uleb(t, off)
        if size:
            out[prefix] = _read_uleb(t, i)[0]
        i += size
        count = t[i]
        i += 1
        for _ in range(count):
            end = t.index(0, i)
            edge = t[i:end].decode()
            child, i = _read_uleb(t, end + 1)
            stack.append((child, prefix + edge))
    return out


def _trie_build(entries):
    """The trie dyld's trieWalk reads for {path: index}: compressed edges, ULEB terminal payload, offsets fixed point."""
    class Node:
        __slots__ = ('children', 'value', 'offset')

        def __init__(self):
            self.children, self.value, self.offset = [], None, 0
    root = Node()
    for path, value in sorted(entries.items()):
        node, rest = root, path
        while True:
            if not rest:
                node.value = value
                break
            for i, (edge, child) in enumerate(node.children):
                k = len(os.path.commonprefix([edge, rest]))
                if not k:
                    continue
                if k < len(edge):   # split the edge
                    mid = Node()
                    mid.children = [[edge[k:], child]]
                    node.children[i] = [edge[:k], mid]
                    child = mid
                node, rest = child, rest[k:]
                break
            else:
                leaf = Node()
                node.children.append([rest, leaf])
                node, rest = leaf, ''
    order, queue = [], [root]
    while queue:
        node = queue.pop(0)
        order.append(node)
        if len(node.children) > 255:
            raise ValueError('trie node has more than 255 children')
        queue.extend(child for _, child in node.children)

    def encode(node):
        payload = _uleb(node.value) if node.value is not None else b''
        body = bytearray(_uleb(len(payload)) + payload + bytes([len(node.children)]))
        for edge, child in node.children:
            body += edge.encode() + b'\0' + _uleb(child.offset)
        return bytes(body)
    for _ in range(64):
        offset, changed = 0, False
        for node in order:
            if node.offset != offset:
                node.offset, changed = offset, True
            offset += len(encode(node))
        if not changed:
            break
    else:
        raise ValueError('trie offsets did not converge')
    data = b''.join(encode(node) for node in order)
    if _trie_parse(data) != entries:
        raise ValueError('rebuilt trie does not round-trip')
    return data


def _refresh_code_directory(mm, pages4k):
    """Renew the cache file's CodeDirectory page hashes over the given 4 KiB pages."""
    cs, cs_size = struct.unpack_from('<QQ', mm, 40)
    if not cs or not cs_size:
        return
    magic, _, blobs = struct.unpack_from('>III', mm, cs)
    if magic != 0xfade0cc0:
        raise ValueError('cache code signature is not a superblob')
    for b in range(blobs):
        cd = cs + struct.unpack_from('>II', mm, cs + 12 + 8 * b)[1]
        if struct.unpack_from('>I', mm, cd)[0] != 0xfade0c02:
            continue
        hash_offset = struct.unpack_from('>I', mm, cd + 16)[0]
        code_limit = struct.unpack_from('>I', mm, cd + 32)[0]
        hash_size, hash_type, _, page_shift = struct.unpack_from('4B', mm, cd + 36)
        algorithm = {1: hashlib.sha1, 2: hashlib.sha256, 3: hashlib.sha256, 4: hashlib.sha384}[hash_type]
        page = 1 << page_shift
        limit = code_limit or cs
        for p in sorted({(c << 12) // page for c in pages4k}):
            data = mm[p * page:min(limit, (p + 1) * page)]
            slot = cd + hash_offset + p * hash_size
            mm[slot:slot + hash_size] = algorithm(data).digest()[:hash_size]


def _cache_metadata(mm, maps, *, include_dynamic=True):
    """Conservative occupied VM ranges for the locally built cache header.

    Image segments come from the builder map separately. Header references with
    no extent reserve the rest of their mapping, rather than trusting zeroes.
    """
    ranges = []
    header_size = struct.unpack_from('<I', mm, 16)[0]
    if header_size > 0x228 and any(mm[0x228:header_size]):
        raise ValueError('unsupported cache metadata header extension')
    def file_range(off, size):
        for a, n, f, _, _ in maps:
            if off < f + n and off + size > f:
                ranges.append((a + max(off, f) - f, a + min(off + size, f + n) - f))
    header = struct.unpack_from('<I', mm, 16)[0]
    file_range(0, header)
    file_range(header, len(maps) * 32)
    for pos in (0x28, 0x38, 0x48):
        file_range(*struct.unpack_from('<QQ', mm, pos))
    for pos, stride, wide in ((0x18, 32, False), (0x80, 32, True),
                              (0x138, 56, False), (0x188, 56 if header >= 0x1d0 else 24, False),
                              (0x1c0, 32, False), (0x70, 8, False), (0x200, 16, False)):
        if pos + (16 if wide else 8) <= header:
            off, count = struct.unpack_from('<QQ' if wide else '<II', mm, pos)
            file_range(off, count * stride)
    for pos in (0x90, 0xa0, 0xb0, 0xc0, 0xf8, 0x108, 0x118, 0x128,
                0x150, 0x178, 0x1a0, 0x1b0, 0x1d0, 0x1e0, 0x1f0, 0x208):
        if pos == 0x1f0 and not include_dynamic:
            continue
        if pos + 16 <= header:
            a, n = struct.unpack_from('<QQ', mm, pos)
            if pos in (0x178, 0x1d0, 0x1e0, 0x1f0):
                a += maps[0][0]  # VM offsets from this file's header
            if n:
                ranges.append((a, a + n))
    if header >= 0x228:
        file_range(*struct.unpack_from('<QQ', mm, 0x218))
    if header >= 0x140:
        so, sc = struct.unpack_from('<II', mm, 0x138)
        for i in range(sc):
            file_range(*struct.unpack_from('<QQ', mm, so + 56 * i + 24))
    # PrebuiltLoaderSet and program trie have no uint64 size partner.
    for pos in (0x148, 0x160):
        if pos + 8 <= header:
            a = struct.unpack_from('<Q', mm, pos)[0]
            for base, size, _, _, _ in maps:
                if base <= a < base + size:
                    ranges.append((a, base + size))
    return ranges


def _expanded_signature(mm, new_limit):
    """Resize an ad-hoc SuperBlob's CodeDirectories, preserving old page hashes.

    Only flat, ordinary CodeDirectories are supported. Preserve the builder's
    empty requirements/CMS containers; refuse authenticated CMS, scatter and
    newer layouts instead of silently invalidating an authenticated signature.
    """
    cs, size = struct.unpack_from('<QQ', mm, 40)
    if not cs and not size:
        return b''
    if cs + size != len(mm) or new_limit >= 1 << 32:
        raise ValueError('unsupported cache signature geometry')
    magic, length, count = struct.unpack_from('>III', mm, cs)
    if magic != 0xfade0cc0 or not 12 + count * 8 <= length <= size:
        raise ValueError('invalid cache signature')
    blobs = []
    directories = 0
    for i in range(count):
        kind, off = struct.unpack_from('>II', mm, cs + 12 + i * 8)
        if not 12 + count * 8 <= off <= length - 8:
            raise ValueError('invalid cache signature blob offset')
        magic, n = struct.unpack_from('>II', mm, cs + off)
        if not 8 <= n <= length - off:
            raise ValueError('invalid cache signature blob size')
        # dyld_sim's local builder emits these even for ad-hoc caches. They
        # contain no authenticated content and must survive relocation intact.
        if ((kind == 2 and magic == 0xfade0c01 and n == 12
                and struct.unpack_from('>I', mm, cs + off + 8)[0] == 0)
                or (kind == 0x10000 and magic == 0xfade0b01 and n == 8)):
            blobs.append((kind, bytes(mm[cs + off:cs + off + n])))
            continue
        if magic != 0xfade0c02 or not off + n <= length or n < 44:
            raise ValueError('only ad-hoc cache CodeDirectories can grow')
        directories += 1
        cd = bytearray(mm[cs + off:cs + off + n])
        version, flags, hashes, ident, special, slots, limit = struct.unpack_from('>7I', cd, 8)
        width, algorithm, _, shift = struct.unpack_from('4B', cd, 36)
        if (version > 0x20400 or not flags & 2 or algorithm not in (1, 2, 3, 4)
                or width != {1: 20, 2: 32, 3: 20, 4: 48}[algorithm]
                or shift not in (12, 14) or limit != cs or cs % (1 << shift)
                or slots != cs >> shift or hashes < 44 + special * width
                or hashes + slots * width > n or any(cd[hashes + slots * width:])
                or (version >= 0x20100 and struct.unpack_from('>I', cd, 44)[0])):
            raise ValueError('unsupported cache CodeDirectory layout')
        new_slots = (new_limit + (1 << shift) - 1) >> shift
        cd = cd[:hashes + slots * width] + bytes((new_slots - slots) * width)
        struct.pack_into('>I', cd, 4, len(cd))
        struct.pack_into('>II', cd, 28, new_slots, new_limit)
        if version >= 0x20300:
            struct.pack_into('>Q', cd, 56, new_limit)
        blobs.append((kind, cd))
    if not directories:
        raise ValueError('cache has no CodeDirectory')
    result = bytearray(12 + 8 * len(blobs))
    for i, (kind, cd) in enumerate(blobs):
        struct.pack_into('>II', result, 12 + 8 * i, kind, len(result))
        result += cd
    struct.pack_into('>III', result, 0, 0xfade0cc0, len(result), len(blobs))
    return bytes(result) + bytes((-len(result)) % 16384)


def _grow_alias_trie(directory, main, data, segments):
    """Allocate after the final mapped byte, before a relocated ad-hoc signature.

    No existing mapped data moves. UUIDs/subcache offsets stay unchanged. Both
    mapping tables grow together. Simulator extent growth is separately bounded
    by the architecture allocation ceiling; other layouts retain their extent.
    The caller publishes the entire generation only after receipt hashing.
    """
    import mmap

    def write_field(mm, dirty, offset, fmt, *values):
        struct.pack_into(fmt, mm, offset, *values)
        length = struct.calcsize(fmt)
        dirty.update(range(offset >> 12, ((offset + length - 1) >> 12) + 1))

    paths = [Path(directory) / BASE] + sorted(Path(directory).glob(BASE + '.[0-9][0-9]'))
    inventory, metadata = [], []
    for path in paths:
        with path.open('rb') as f:
            with mmap.mmap(f.fileno(), 0, access=mmap.ACCESS_READ) as mm:
                off, count = struct.unpack_from('<II', mm, 16)
                rows = [struct.unpack_from('<QQQII', mm, off + 32 * i) for i in range(count)]
                metadata.extend(_cache_metadata(mm, rows, include_dynamic=(path != paths[0])))
                for i in range(count):
                    row = struct.unpack_from('<QQQII', mm, off + 32 * i)
                    inventory.append((row[0] + row[1], path, i, row))
    end, path, index, (address, size, offset, maximum, initial) = max(inventory, key=lambda x: x[0])
    reserve, capacity, slide = struct.unpack_from('<QQQ', main, 0xe0)
    growth = (len(data) + 16383) & -16384
    # sharedRegionSize is the builder's totalVMSize, not the architecture's
    # allocation ceiling (SubCache::addMainCacheHeaderInfo). For arm64
    # simulators BuilderConfig reserves 4 GiB minus 512 MiB. Keep that more
    # conservative ceiling, including on newer hosts with larger regions.
    dynamic_offset, dynamic_size = struct.unpack_from('<QQ', main, 0x1f0)
    dynamic_start = reserve + dynamic_offset
    new_capacity, new_dynamic_offset = capacity, dynamic_offset
    relocate_dynamic = dynamic_size and dynamic_start < end + growth
    if end + growth > reserve + capacity or relocate_dynamic:
        platform, flags = struct.unpack_from('<II', main, 0xd8)
        if (bytes(main[:16]) != b'dyld_v1   arm64\0' or platform != 7
                or not flags & (1 << 9) or slide != 0 or reserve != 0x180000000
                or end + dynamic_size != reserve + capacity or end % 16384
                or dynamic_size not in (0, 16384)
                or (dynamic_size and dynamic_start != end)
                or capacity + growth > 0xe0000000):
            raise ValueError('unsafe final read-only mapping growth')
        new_capacity = capacity + growth
        if dynamic_size:
            new_dynamic_offset += growth
    if dynamic_size:
        # This is anonymous runtime-created data, not bytes in any cache file.
        # Validate both its old and new locations against every other owner.
        new_dynamic_start = reserve + new_dynamic_offset
        for start in (dynamic_start, new_dynamic_start):
            if (start < reserve or start + dynamic_size > reserve + new_capacity
                    or any(a < start + dynamic_size and b > start for a, b in metadata + segments)
                    or any(row[0] < start + dynamic_size and e > start for e, _, _, row in inventory)):
                raise ValueError('unsafe cache dynamic data reservation')
        metadata.append((new_dynamic_start, new_dynamic_start + dynamic_size))
    # Validate the whole mapping inventory, not just the selected terminal row.
    previous_end = reserve
    for mapping_end, mapping_path, _, row in sorted(inventory, key=lambda x: x[3][0]):
        a, n, file_offset, _, _ = row
        if (not n or a < previous_end or mapping_end > reserve + capacity
                or file_offset + n > mapping_path.stat().st_size):
            raise ValueError('unsafe cache mapping bounds or overlap')
        previous_end = mapping_end
    if (initial != 1 or maximum != 1 or (offset + size) % 16384
            or end + growth > reserve + new_capacity
            or any(a < end + growth and b > end for a, b in segments)):
        raise ValueError('unsafe final read-only mapping growth')
    new_slide = min(slide, (reserve + new_capacity - end - growth) & -16384)
    with path.open('r+b') as f:
        st = os.fstat(f.fileno())
        if st.st_nlink != 1 or st.st_uid != os.geteuid() or path.is_symlink():
            raise ValueError('refusing to grow a shared or unowned cache file')
        with mmap.mmap(f.fileno(), 0) as mm:
            cs, cs_size = struct.unpack_from('<QQ', mm, 40)
            old_limit = offset + size
            if (cs and cs != old_limit) or (not cs and len(mm) != old_limit):
                raise ValueError('unmapped metadata follows final cache mapping')
            # Validate everything before changing either file.
            if any(a < end + growth and b > end for a, b in metadata):
                raise ValueError('cache metadata overlaps mapping growth')
            signature = _expanded_signature(mm, old_limit + growth)
            so, sc = struct.unpack_from('<II', mm, 0x138)
            matches = [so + 56 * i for i in range(sc)
                       if struct.unpack_from('<QQQ', mm, so + 56 * i) == (address, size, offset)]
            if sc and len(matches) != 1:
                raise ValueError('cache mapping tables disagree')
            if matches:
                slide_off, slide_size, flags, mp, ip = struct.unpack_from('<QQQII', mm, matches[0] + 24)
                if slide_off or slide_size or flags & ~32 or (mp, ip) != (maximum, initial):
                    raise ValueError('final read-only mapping has slide info or unsupported flags')
            mo = struct.unpack_from('<I', mm, 16)[0] + index * 32
            dirty = set(range(old_limit >> 12, (old_limit + growth) >> 12))
            mm.resize(old_limit + growth + len(signature))
            mm[old_limit:old_limit + growth] = data + bytes(growth - len(data))
            if signature:
                mm[old_limit + growth:] = signature
                write_field(mm, dirty, 40, '<QQ', old_limit + growth, len(signature))
            write_field(mm, dirty, mo + 8, '<Q', size + growth)
            if matches:
                write_field(mm, dirty, matches[0] + 8, '<Q', size + growth)
            if path == paths[0]:
                write_field(mm, dirty, 0xe8, '<QQ', new_capacity, new_slide)
                write_field(mm, dirty, 0x1f0, '<Q', new_dynamic_offset)
                write_field(mm, dirty, 0x108, '<QQ', end, len(data))
            _refresh_code_directory(mm, dirty)
            mm.flush()
    if path != paths[0]:
        dirty = set()
        write_field(main, dirty, 0xe8, '<QQ', new_capacity, new_slide)
        write_field(main, dirty, 0x1f0, '<Q', new_dynamic_offset)
        write_field(main, dirty, 0x108, '<QQ', end, len(data))
        _refresh_code_directory(main, dirty)
        main.flush()


def _add_aliases(directory, aliases, map_path):
    """Add genuine runtime alias paths (symlinks to a cached image's install name, e.g. /usr/lib/swift/libswiftNetwork.dylib
    -> Network.framework/Network) to the cache's dylib path trie. A locally built simulator cache has none: on a Mac dyld
    resolves such a symlink with realpath() inside the runtime root (Loader.cpp "symlink redirecting to dylib in cache"),
    but the resource view is a link farm whose realpaths leave the root, so dyld loaded a second, on-disk Network beside the
    cached one and Swift conformance lookups failed (MEASURED). dyld still checks the alias path's own device, inode and
    mtime against the image's. The rebuilt trie goes to zero padding at the end of a read-only mapping that no image
    segment or cache metadata covers; if none fits, extend the final read-only mapping
    within the supported VM allocation bounds, moving the simulator dynamic-data
    reservation when necessary, with new signature storage. The header names the final trie. Returns the [alias, install name] pairs added."""
    import mmap
    path = Path(directory) / BASE
    segments = []
    if map_path and Path(map_path).is_file():
        for line in Path(map_path).read_text().splitlines():
            parts = line.split()
            if len(parts) >= 4 and parts[0].startswith('__') and parts[2] == '->':
                segments.append((int(parts[1], 16), int(parts[3], 16)))
    with open(path, 'r+b') as f:
        if (os.fstat(f.fileno()).st_nlink != 1 or os.fstat(f.fileno()).st_uid != os.geteuid()
                or path.is_symlink()):
            raise ValueError('refusing to write a shared or unowned cache file: ' + str(path))
        mm = mmap.mmap(f.fileno(), 0)
        try:
            trie_addr, trie_size = struct.unpack_from('<QQ', mm, 0x108)
            mapping_offset, mapping_count = struct.unpack_from('<II', mm, 16)
            maps = [struct.unpack_from('<QQQII', mm, mapping_offset + 32 * i) for i in range(mapping_count)]
            # the trie may live in a sub-cache file
            trie = None
            metadata = []
            for p in [path] + sorted(Path(directory).glob(BASE + '.[0-9][0-9]')):
                with open(p, 'rb') as g:
                    sub = mmap.mmap(g.fileno(), 0, access=mmap.ACCESS_READ)
                    so, sc = struct.unpack_from('<II', sub, 16)
                    submaps = [struct.unpack_from('<QQQII', sub, so + 32 * i) for i in range(sc)]
                    metadata.extend(_cache_metadata(sub, submaps))
                    for i in range(sc):
                        a, size, off, _, _ = struct.unpack_from('<QQQII', sub, so + 32 * i)
                        if a <= trie_addr < a + size:
                            trie = bytes(sub[off + trie_addr - a:off + trie_addr - a + trie_size])
                    sub.close()
            if trie is None:
                raise ValueError('cache path trie not found')
            entries = _trie_parse(trie)
            added = []
            for alias, name in aliases:
                if alias not in entries and name in entries:
                    entries[alias] = entries[name]
                    added.append([alias, name])
            if not added:
                return added
            data = _trie_build(entries)
            cs = struct.unpack_from('<Q', mm, 40)[0]
            _expanded_signature(mm, cs)  # preflight main signature before any subcache write
            occupied = segments + metadata
            if not segments:
                raise ValueError('builder image map required for alias placement')
            for address, size, offset, max_prot, init_prot in maps:
                if init_prot != 1:   # read-only data mappings only
                    continue
                zero = 0
                while zero < size and mm[offset + size - zero - 4096:offset + size - zero] == bytes(4096):
                    zero += 4096
                start = address + size - zero + 4096   # keep a page of distance from the last used byte
                if start + len(data) > address + size:
                    continue
                if any(a < address + size and b > start for a, b in occupied):
                    continue
                foff = offset + (start - address)
                mm[foff:foff + len(data)] = data
                struct.pack_into('<QQ', mm, 0x108, start, len(data))
                pages = {0x108 >> 12} | set(range(foff >> 12, ((foff + len(data) - 1) >> 12) + 1))
                _refresh_code_directory(mm, pages)
                mm.flush()
                return added
            _grow_alias_trie(directory, mm, data, segments)
            return added
        finally:
            mm.close()


def _rebind(cache_path, identities, sync=True):
    """Record, for every image copied from the view, the identity of the view file it is a copy of (the builder
    recorded the copy's), and renew the cache's CodeDirectory page hashes over the changed pages. Returns the count."""
    import mmap
    changed, n = set(), 0
    with open(cache_path, 'r+b') as f:
        if os.fstat(f.fileno()).st_nlink != 1:   # lab 3 v75 (L3-0385): never write a file another generation shares
            raise ValueError('refusing to write a shared cache file in place: ' + str(cache_path))
        mm = mmap.mmap(f.fileno(), 0)
        try:
            offset, count = struct.unpack_from('<II', mm, 0x1c0)
            for i in range(count):
                e = offset + 32 * i
                path_offset = struct.unpack_from('<I', mm, e + 24)[0]
                name = mm[path_offset:mm.find(b'\0', path_offset)].decode()
                if name in identities:
                    _, inode, mtime = identities[name]
                    struct.pack_into('<QQ', mm, e + 8, mtime, inode)
                    changed.update(range((e + 8) >> 12, ((e + 23) >> 12) + 1))
                    n += 1
            _refresh_code_directory(mm, changed)
            if sync:   # lab 3 v72: a carry skips the msync (2.8 GB of fresh copy written back first: MEASURED ~20 s); its
                mm.flush()   # receipt digest, checked at every admission, refuses a file a crash left torn
        finally:
            mm.close()
    return n


# mldr finds the tpidrro reads of these two in the mapped cache (darling series 0067, 0213, 0343). It takes load commands in any
# order, so nothing known forbids moving these names. They are left out because no phone has run with them moved the way a cache
# is published, and two names of 1704 are no gain.
NAME_STAYS = ('/usr/lib/system/libdyld.dylib', '/usr/lib/system/libsystem_pthread.dylib')
LC_ID_DYLIB = 0xd


def _commands_name_first(commands, count):
    """The load commands with LC_ID_DYLIB first and the rest in their order; None when the image names itself not once."""
    parts, at = [], 0
    for _ in range(count):
        if at + 8 > len(commands):
            raise ValueError('cache image has malformed load commands')
        cmd, size = struct.unpack_from('<II', commands, at)
        if size < 8 or at + size > len(commands):
            raise ValueError('cache image has malformed load commands')
        parts.append((cmd, commands[at:at + size]))
        at += size
    if at != len(commands):
        raise ValueError('cache image has malformed load commands')
    names = [c for cmd, c in parts if cmd == LC_ID_DYLIB]
    return b''.join(names + [c for cmd, c in parts if cmd != LC_ID_DYLIB]) if len(names) == 1 else None


def _names_first(directory, sync=True):
    """Make each image's own name its first load command. For every link between two libraries dyld_sim walks its list of
    loaded libraries and reads the name of each from its load commands (JustInTimeLoader::matchesPath: under a simulator root
    the path never equals the name). The builder leaves the name behind the segments, fifth on average, so an app with 871
    libraries read 10.5 million load commands before its first line ran; now 2.1 million. Nothing refers to a load command by
    its place. Renews the page hashes and returns the number of images changed."""
    import mmap
    files, changed = [], 0
    try:
        for p in sorted(Path(directory).iterdir()):
            if not NAME.fullmatch(p.name):
                continue
            with open(p, 'r+b') as f:
                if os.fstat(f.fileno()).st_nlink != 1:
                    raise ValueError('refusing to write a shared cache file in place: ' + str(p))
                mm = mmap.mmap(f.fileno(), 0)
            offset, count = struct.unpack_from('<II', mm, 16)
            files.append((mm, [struct.unpack_from('<QQQ', mm, offset + 32 * i) for i in range(count)], set()))
        main = files[0][0]   # BASE sorts before its sub-caches
        offset, count = struct.unpack_from('<II', main, 0x1c0)
        for i in range(count):
            address, _, _, path_offset = struct.unpack_from('<QQQI', main, offset + 32 * i)
            name = main[path_offset:main.find(b'\0', path_offset)].decode()
            if name in NAME_STAYS:
                continue
            found = [(mm, start + address - a, dirty) for mm, maps, dirty in files for a, size, start in maps if a <= address < a + size]
            if len(found) != 1 or struct.unpack_from('<I', found[0][0], found[0][1])[0] != 0xfeedfacf:
                raise ValueError('cache image has no 64-bit header: ' + name)
            mm, at, dirty = found[0]
            n, size = struct.unpack_from('<II', mm, at + 16)
            old = mm[at + 32:at + 32 + size]
            new = _commands_name_first(old, n)
            if new and new != old:
                mm[at + 32:at + 32 + size] = new
                dirty.update(range((at + 32) >> 12, ((at + 31 + size) >> 12) + 1))
                changed += 1
        for mm, _, dirty in files:
            _refresh_code_directory(mm, dirty)
            if sync:   # a carry syncs its files later, as after _rebind
                mm.flush()
    finally:
        for mm, _, _ in files:
            mm.close()
    return changed


def _capped(cmd, env, out_path, timeout, limits=None):
    count = 0
    with open(out_path, 'wb') as out:
        proc = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True,
                                stdin=subprocess.DEVNULL, preexec_fn=limits)
        deadline = last = time.monotonic()
        deadline += timeout
        os.set_blocking(proc.stdout.fileno(), False)
        while True:   # onboarding-3: TIMEOUT is the builder's running time: a gap past 1 s is its unit frozen (a device's up)
            now = time.monotonic()
            deadline, last = deadline + max(0.0, now - last - 1.0), now
            try:
                chunk = proc.stdout.read(1 << 16)
            except BlockingIOError:
                chunk = None
            if chunk:
                keep = max(0, LOG_CAP - count)
                out.write(chunk[:keep])
                count += len(chunk)
                continue
            if chunk == b'' or proc.poll() is not None:
                rest = proc.stdout.read() or b''
                out.write(rest[:max(0, LOG_CAP - count)])
                count += len(rest)
                break
            if now > deadline:
                os.killpg(proc.pid, 15)
                try:
                    proc.wait(10)
                except subprocess.TimeoutExpired:
                    os.killpg(proc.pid, 9)
                break
            time.sleep(0.05)
        rc = proc.wait()
        if count > LOG_CAP:
            out.write(b'\nLOG_TRUNCATED\n')
    return rc, count


def _restore_host(prefix, source):
    for rel in HOST_REL:
        path = Path(prefix) / rel
        if path.is_symlink():
            tmp = path.with_name(path.name + '.restore')
            shutil.copyfile(source / 'host' / path.name, tmp)
            os.replace(tmp, path)


def generate(root, gen, sha, protection, writable_roots, prefix, view_root, tools_dir, mldr, env, log, *, lease_fds=None):
    """Builds the generation in the live prefix (darlingserver running), verifies and publishes it atomically.
    Returns the record; raises on failure (the caller launches without a cache). The prefix's host-support
    libraries are left linked to the published copies, which are byte-identical to the prefix's own."""
    started = time.monotonic()
    root = Path(root)
    root.mkdir(mode=0o700, exist_ok=True)
    problem = protection(root, writable_roots) or file_systems_apart(view_root, root)
    if problem:
        raise ValueError(problem)
    final = root / key(gen)
    with _cache_lock(root):
        if os.path.lexists(final):
            return {'state': 'already-published', 'directory': str(final), 'key': key(gen)}
    remove_dead_partials(root)   # lab 3 v82 (L3-0405)
    staging, held_work = store_carry.work_dir(root, key(gen) + '.staging')
    try:
        host = staging / 'host'
        host.mkdir(mode=0o700)
        for rel in HOST_REL:
            src = Path(prefix) / rel
            if src.is_symlink():
                raise ValueError('prefix host-support library is already a link')
            shutil.copyfile(src, host / src.name)
            (host / src.name).chmod(0o444)
            if sha(host / src.name) != gen['host'][src.name]:
                raise ValueError('host-support copy differs from the core: ' + src.name)
        # the finished cache takes the place of the copies it is made from (MEASURED: 3.5 GB in, 3.1 GB out, 1,701 images), so a build that
        # leaves the floor beside the copies leaves it for good; for the last minute both are there
        identities, view_aliases, full = _input_tree(view_root, staging / 'input', lambda need: store_carry.leaves_room(staging, need))
        link_host(prefix, staging)
        out = staging / 'out'
        out.mkdir(mode=0o700)
        tools_dir = Path(tools_dir)
        cmd = [str(mldr), str(tools_dir / TOOLS[0]), '-root', SYSTEM_ROOT + str(staging / 'input'),
               '-cache_dir', SYSTEM_ROOT + str(out), '-dylib_order_file', SYSTEM_ROOT + str(tools_dir / TOOLS[1]),
               '-dirty_data_order_file', SYSTEM_ROOT + str(tools_dir / TOOLS[2]), '-arch', 'arm64', '-force']
        benv = {k: v for k, v in env.items() if not k.startswith(('DYLD_INSERT', 'LINUX_', 'FROSTLINE_', 'DARLING_TRACE'))}
        benv.pop('XPC_SERVICE_NAME', None)
        benv.update(OS_ACTIVITY_MODE='disable', DYLD_SHARED_REGION='avoid')

        def limits():   # the builder alone; darlingserver's limit is unchanged
            import resource
            resource.setrlimit(resource.RLIMIT_NOFILE, (8192, 8192))
        rc, logged = _capped(cmd, benv, log, BUILD_SECONDS, limits)
        built = time.monotonic()
        if rc != 0:
            raise ValueError('builder exited %s (log %s)' % (rc, log))
        for p in out.iterdir():
            if NAME.fullmatch(p.name):
                os.rename(p, staging / p.name)
        if not (staging / BASE).is_file():
            raise ValueError('builder produced no cache')
        named = _names_first(staging)
        rebound = _rebind(staging / BASE, identities)
        # aliases dyld_sim can take from the cache: the alias path resolves to the very file the image was copied from
        aliases = sorted((alias, name) for alias, name in set(view_aliases)
                         if name in identities and _identity(Path(view_root) / alias.lstrip('/')) == identities[name])
        added = _add_aliases(staging, aliases, out / (BASE + '.map'))
        rows = image_table(staging / BASE)
        problems, matched, absent = identity_problems(rows, view_root, host)
        if problems:
            raise ValueError('generated cache does not match the view: %s: %s' % problems[0])
        # lab 3 v72 (L3-0376): each cached image's content digest (its input copy), so a later carry can accept a view whose
        # file for it is another copy of the same bytes (the view copies some images per build: UIKitCore, CoreUI, ...)
        digests = {name: _file_sha256(staging / 'input' / name.lstrip('/')) for name, _, _ in rows
                   if name in full and (staging / 'input' / name.lstrip('/')).is_file()}
        files = []
        for p in sorted(staging.iterdir()):
            if NAME.fullmatch(p.name):
                p.chmod(0o444)
                files.append({'name': p.name, 'bytes': p.stat().st_size, 'sha256': sha(p)})
        receipt = {'kind': 'frostline-derived-dyld-cache', 'generation': gen, 'files': files, 'images': len(rows),
                   'matched': matched, 'absent': absent, 'inputs': len(identities), 'rebound': rebound,
                   'names_first': named,
                   'aliases': added,
                   # admission checks more than dyld_sim does (inode and mtime seconds): a replacement that reuses the inode
                   # within the same second still changes size, mtime_ns or ctime_ns
                   'identities': {name: _persist(full[name]) for name, _, _ in rows if name in full},
                   'digests': digests,
                   'identity_source': 'builder input copies rebound to the view files they were copied from', 'builder_rc': rc, 'log_bytes': logged,
                   'build_s': round(built - started, 1), 'created': time.time()}
        (staging / 'receipt.json').write_text(json.dumps(receipt, indent=1, sort_keys=True))
        (staging / 'receipt.json').chmod(0o444)
        shutil.rmtree(staging / 'input')
        if (out / (BASE + '.map')).is_file():   # the builder's image map: kept as evidence, not a cache file
            os.rename(out / (BASE + '.map'), staging / 'cache.map')
            (staging / 'cache.map').chmod(0o444)
        shutil.rmtree(out)
        store_carry.leaves_room(staging, 0)
        with _cache_lock(root):
            store_carry.release(held_work)   # under the namespace lock: published, its lock is the generation's lease
            published = _publish(staging, final)
            if not published:
                _restore_host(prefix, staging)
                result = {'state': 'already-published', 'directory': str(final), 'key': key(gen)}
                try:
                    _remove_tree(staging)
                except OSError as error:
                    result['cleanup_error'] = repr(error)
                return result
            if lease_fds is not None:
                lease_fds.append(_generation_lock(final, fcntl.LOCK_SH))
            link_host(prefix, final)
            try:
                receipt['pruned'] = _prune(root, final.name)
            except OSError as error:
                receipt['cleanup_error'] = repr(error)
        return dict(receipt, key=key(gen), directory=str(final), total_s=round(time.monotonic() - started, 1))
    except BaseException:
        # Never leave the prefix linked to a directory that is about to disappear.
        _restore_host(prefix, staging if staging.exists() else final)
        shutil.rmtree(staging, ignore_errors=True)
        store_carry.release(held_work)
        raise
