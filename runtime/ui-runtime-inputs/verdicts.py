"""lab 4 L4-0047: persistent content verdicts for authenticated launch inputs.

A launch re-authenticated every input by reading it: the composed runtime (2.6 GB, every file), the app (twice), the
four pinned loader images and every compile-cache input. After a page-cache drop that is disk-bound (MEASURED lab 4:
15 s for the runtime alone). This module keeps the result of a full check and reuses it only while the kernel says the
checked object cannot have changed.

File verdict. A full sha256 of one regular file is recorded against its identity
    (device_token(st_dev), st_ino, st_size, st_mtime_ns, st_ctime_ns)
and a later check of the same identity returns the recorded digest without reading the file. The kernel updates
st_ctime on every write(2), truncate, chmod/chown, xattr change, link count change and rename of the inode; an
unprivileged process cannot set it (utimensat sets atime/mtime only). A store through a shared mapping that is
open already need not change it (see "What gets past"). A replaced file has a new inode or a new ctime. A verdict is recorded only when
  - the file is a regular file (links followed; the identity is the opened file's) on a local filesystem with
    kernel-maintained ctime (LOCAL_FS),
  - the identity is the same before and after hashing (no concurrent change),
  - its ctime is older than RACY_S when hashed (racy-clean rule: a change within the timestamp granularity right
    after the hash would keep the same ctime),
and it expires after MAX_AGE_S (default 7 days), after which the file is hashed again.

Answer. What a check said that reads nothing but inputs named by content and a few small trees: kept with the lstat identities
of those trees, under the rules of a tree verdict.

Tree verdict. A tree verified by a full independent check (runtime-before: inputs.py verify) is recorded against the
lstat identity of every entry below its root, directories included (a created, removed or renamed entry changes its
directory's mtime/ctime; a changed entry changes its own ctime). The stored payload is the verifier's own output.

What gets past: root (can set the clock or edit the block device), the account that owns a file and stores into it
through a shared mapping whose page it has written before (MEASURED on tmpfs and ZFS: st_ctime stayed), a filesystem
that does not maintain ctime (refused by LOCAL_FS), bit rot that changes bytes without any metadata change (only a full re-hash notices; MAX_AGE_S bounds
how long such a verdict is trusted), and anyone who can write the verdict store itself. The store must therefore live
outside every guest-writable root: Store() refuses (enabled False, full checks) when it is inside or contains one, is
not owned by this uid, or is group/other writable.
"""
import contextlib
import hashlib
import marshal
import os
from pathlib import Path
import re
import select
import sqlite3
import stat
import subprocess
import threading
import time
import urllib.parse

import importlib.util as _ilu
_ts = _ilu.spec_from_file_location('store_trust', os.path.join(os.path.dirname(os.path.abspath(__file__)), 'store_trust.py'))
store_trust = _ilu.module_from_spec(_ts)   # the shared-store trust rule (tenancy P2): one file, loaded beside this one
_ts.loader.exec_module(store_trust)

VERSION = 2   # v2: tree verdicts; coldstart: the device is device_token(st_dev), older entries just miss
CONTENT_DB = 'content-verdicts-v3.sqlite'   # file verdicts, one row per (device, inode), read one row at a time
# zfs (public issue #3, wall 4): OpenZFS keeps st_ino and moves st_ctime on every write (a shared mapping's too), truncate,
# chmod, xattr, link and rename; test_verdicts_zfs.py checks each on a real dataset (MEASURED 2026-12-21, OpenZFS 2.4.1).
LOCAL_FS = frozenset({'ext4', 'ext3', 'ext2', 'xfs', 'btrfs', 'tmpfs', 'f2fs', 'zfs'})
RACY_S = 2.0
MAX_AGE_S = 7 * 24 * 3600.0
# launch CPU: file verdicts are an indexed table, so a launch reads only the rows it asks for. The earlier store was one marshal
# of every file the machine had checked, loaded whole by every launch: MEASURED lab 6, 2026-11-26, 120,561 entries (18 MB),
# 1.0 CPU-s to load, of which one launch asked for 655. A flush is one transaction (concurrent writers keep each other's rows).
# Once per PRUNE_EVERY_S a flush deletes rows past MAX_AGE_S (never usable) and rows neither recorded nor used for UNUSED_S;
# a used row's last use is written at most once per USE_LOG_S. A pruned live file is simply hashed again.
UNUSED_S = 3 * 24 * 3600.0
USE_LOG_S = 3600.0
PRUNE_EVERY_S = 3600.0
# A lock held by someone else (another launch's flush, or any process that can open the file read-only) must cost a launch
# little: wait at most BUSY_S, then treat it as a miss (the file is hashed) and try the database again on the next call.
BUSY_S = 0.25
SCHEMA = ('CREATE TABLE IF NOT EXISTS file (dev TEXT, ino INTEGER, size INTEGER, mtime_ns INTEGER, ctime_ns INTEGER,'
          ' digest TEXT, recorded REAL, used REAL, PRIMARY KEY (dev, ino)) WITHOUT ROWID',
          'CREATE TABLE IF NOT EXISTS meta (name TEXT PRIMARY KEY, value REAL) WITHOUT ROWID')


class FileVerdicts:
    """the content table in one store directory. Advisory: any database error means a miss (the file is hashed); a file that
    is not a database is removed by a writer, so the next launch starts a new one."""

    def __init__(self, directory, read_only):
        self.path = Path(directory) / CONTENT_DB
        self.read_only = read_only
        self.error = None
        self.pruned = None
        self._db = None
        self._lock = threading.Lock()

    def __getstate__(self):   # PARK-PICKLE: a parked runner hands this over as data (the connection's descriptor is O_CLOEXEC)
        return {k: v for k, v in vars(self).items() if k not in ('_db', '_lock')}

    def __setstate__(self, state):   # the resumed runner reopens the table on its first lookup
        vars(self).update(state, _db=None, _lock=threading.Lock())

    def _connect(self):
        if self._db is not None or self.error is not None:
            return self._db
        try:
            if not self.read_only:   # 0600 under any umask, before sqlite would create it with the umask's mode
                os.close(os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600))
            s = os.lstat(self.path)
            if not stat.S_ISREG(s.st_mode) or s.st_uid != os.getuid() or s.st_mode & 0o022:
                self.error = 'not a file of this user without group/other write: %s' % self.path
                return None
            uri = 'file:%s?mode=%s' % (urllib.parse.quote(str(self.path)), 'ro' if self.read_only else 'rw')
            db = sqlite3.connect(uri, uri=True, timeout=BUSY_S, check_same_thread=False)
            if not self.read_only:
                db.execute('PRAGMA synchronous=NORMAL')
                with db:
                    for statement in SCHEMA:
                        db.execute(statement)
            self._db = db
        except (OSError, sqlite3.Error) as error:
            self._failed(error)
        return self._db

    def _failed(self, error):
        if type(error) is sqlite3.OperationalError and ('locked' in str(error) or 'busy' in str(error)):
            self.busy = getattr(self, 'busy', 0) + 1   # transient: a miss now, the connection stays usable
            return
        self.error = repr(error)[:200]
        corrupt = type(error) is sqlite3.DatabaseError   # "not a database" / "malformed"; a busy lock is an OperationalError
        if self._db is not None:
            self._db.close()
            self._db = None
        if corrupt and not self.read_only:
            try:
                self.path.unlink()
            except OSError:
                pass

    def get(self, key):
        """(size, mtime_ns, ctime_ns, digest, recorded, used) or None"""
        with self._lock:
            db = self._connect()
            if db is None:
                return None
            try:
                return db.execute('SELECT size, mtime_ns, ctime_ns, digest, recorded, used FROM file WHERE dev = ? AND ino = ?',
                                  (str(key[0]), key[1])).fetchone()
            except (sqlite3.Error, OverflowError) as error:
                self._failed(error)
                return None

    def write(self, new, touched):
        """new: {key: (size, mtime_ns, ctime_ns, digest, recorded)}; touched: {key: last use}. -> True when committed"""
        with self._lock:
            db = self._connect()
            if db is None or self.read_only:
                return False
            try:
                with db:
                    db.executemany('INSERT OR REPLACE INTO file VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                                   [(str(k[0]), k[1], *v, v[4]) for k, v in new.items()])
                    db.executemany('UPDATE file SET used = ? WHERE dev = ? AND ino = ?',
                                   [(when, str(k[0]), k[1]) for k, when in touched.items()])
                    self._prune(db, time.time())
            except (sqlite3.Error, OverflowError) as error:
                self._failed(error)
                return False
            return True

    def _prune(self, db, now):
        last = db.execute("SELECT value FROM meta WHERE name = 'pruned'").fetchone()
        if last is not None and 0 <= now - last[0] < PRUNE_EVERY_S:
            return
        self.pruned = db.execute('DELETE FROM file WHERE recorded <= ? OR used <= ?', (now - MAX_AGE_S, now - UNUSED_S)).rowcount
        db.execute("INSERT OR REPLACE INTO meta VALUES ('pruned', ?)", (now,))


def _mount_types():
    out = {}
    try:
        with open('/proc/self/mountinfo') as f:
            for line in f:
                left, _, right = line.partition(' - ')
                fields = left.split()
                major, minor = fields[2].split(':')
                out[(int(major), int(minor))] = right.split()[0]
    except (OSError, IndexError, ValueError):
        pass
    return out


# coldstart: the device number is not a persistent name. A VM with two or more disks enumerates them in a different order on
# some boots (MEASURED the board VM, 8 boots on 2026-11-25: the 256 GB OS disk was sda1 on 4 and sdb1 on 4, because a 512 GB
# data disk attaches at the same time), and device-mapper, NVMe and USB minors move the same way. A verdict, a custody record
# or a view generation that named st_dev then missed on every boot that renumbered the disk: the 135 s base-layer walk, the
# runtime-before content check (+27 s) and a view-cache revoke, all paid again for an unchanged tree. device_token() names the
# filesystem instead: the statfs f_fsid of ext2/3/4, btrfs and f2fs is derived from the filesystem UUID, so it is the same
# after a reboot and different for another filesystem. ZFS gives a dataset an id of its own when it is made (a clone and a received
# copy get another one), keeps it on the disk and never gives 0, while its device number is a new one at each mount: every restart
# lost the verdicts, the view, the base layer's record and the shared cache (MEASURED: the first `up` ended by its own check, the
# second 109 s, the third 33 s). Any other filesystem (xfs derives f_fsid from the device number, tmpfs has none) keeps the raw
# device number, exactly as before.
STABLE_FSID = frozenset({'ext2', 'ext3', 'ext4', 'btrfs', 'f2fs', 'zfs'})
TOKEN_TTL_S = 30.0
_TOKENS = {}   # st_dev -> (token, monotonic time resolved)


def _mount_points():
    """(major, minor) -> (mount point, file system type) from /proc/self/mountinfo (the first mount of each device)."""
    import re
    out = {}
    try:
        with open('/proc/self/mountinfo') as f:
            for line in f:
                left, _, right = line.partition(' - ')
                fields = left.split()
                major, minor = fields[2].split(':')
                point = re.sub(r'\\([0-7]{3})', lambda m: chr(int(m.group(1), 8)), fields[4])   # mountinfo octal-escapes space, tab, newline, backslash
                out.setdefault((int(major), int(minor)), (point, right.split()[0]))
    except (OSError, IndexError, ValueError):
        pass
    return out


def device_token(dev):
    """A name for the file system holding st_dev that survives a reboot (see above); the raw device number when none exists.
    Re-resolved every TOKEN_TTL_S, so a device number reused by another file system inside one long process is noticed."""
    hit = _TOKENS.get(dev)
    now = time.monotonic()
    if hit is not None and now - hit[1] < TOKEN_TTL_S:
        return hit[0]
    token = dev
    where = _mount_points().get((os.major(dev), os.minor(dev)))
    if where is not None and where[1] in STABLE_FSID:
        try:
            if os.stat(where[0]).st_dev == dev:   # the mount point still shows this device (not covered by another mount)
                fsid = os.statvfs(where[0]).f_fsid
                if fsid:
                    token = f'{where[1]}:{fsid:x}'
        except OSError:
            pass
    _TOKENS[dev] = (token, now)
    return token


def _within(path, root):
    return path == root or root in path.parents


# lab 4 L4-0093: the guest-writable roots of a launch are mostly the launch namespaces (dn-xxxxxxxx) directly in the output
# root (MEASURED lab 4: 2,027 of them). MEASURED: the dyld-cache admission's three protection checks took 0.17 s of its
# 0.17 s, after a page-cache drop and warm alike: CPU, not disk. Each check resolved every root (Path.resolve: an lstat per
# component) and compared the directory with each root through Path.parents (about 12,000 Path comparisons per launch).
# Now each check (nothing is cached between checks: a root can change between them) resolves the roots that share a parent
# through one read of that parent: a child whose directory entry says it is a directory and not a symlink (scandir d_type,
# no inode read) resolves to resolved-parent/name, which is what Path.resolve returns for it. Any other root (a symlink, an
# unknown entry type, a missing entry, fewer than 8 siblings) is resolved exactly as before. Resolved paths are normalized,
# so containment is a string test (d == r or d starts with r + '/'). FROSTLINE_PROTECTED_ROOT_FAST=off restores the
# per-root resolution and Path comparison.
ROOT_STATS = {'calls': 0, 'by_parent': 0, 'resolve_s': 0.0}


def _resolve_roots(roots):
    by_parent = {}
    for root in roots:   # absolute, normalized names only (what Path would print unchanged); anything else: the slow path
        if root.startswith('/') and os.path.normpath(root) == root and root != '/':
            parent, name = root.rsplit('/', 1)
            by_parent.setdefault(parent or '/', set()).add(name)
    fast = {}
    for parent, want in by_parent.items():
        if len(want) < 8:
            continue
        try:
            rparent = str(Path(parent).resolve(strict=True))
            with os.scandir(parent) as it:
                for e in it:
                    if e.name in want and e.is_dir(follow_symlinks=False) and not e.is_symlink():
                        fast[(parent if parent != '/' else '') + '/' + e.name] = (rparent if rparent != '/' else '') + '/' + e.name
        except OSError:
            continue
    out = []
    for root in roots:
        r = fast.get(root)
        if r is not None:
            ROOT_STATS['by_parent'] += 1
            out.append((root, r))
            continue
        try:
            out.append((root, Path(root).resolve(strict=False)))
        except OSError:
            out.append((root, None))
    return out


def protected(directory, writable_roots):
    """None when directory can hold verdicts, else the reason it cannot."""
    try:
        d = Path(directory).resolve(strict=True)
        s = d.lstat()
    except OSError as error:
        return 'protected directory unavailable: %r' % (error,)
    if not store_trust.protected_dir(s, d):
        return 'not a directory of this user (or the shared store) without group/other write: %s' % d
    if os.environ.get('FROSTLINE_PROTECTED_ROOT_FAST') == 'off':
        for root in writable_roots:
            try:
                r = Path(root).resolve(strict=False)
            except OSError:
                return 'writable root cannot be resolved: %s' % root
            if _within(d, r) or _within(r, d):
                return '%s overlaps a guest-writable root: %s' % (d, r)
        return None
    t0 = time.monotonic()
    ds = str(d)
    dp = ds if ds.endswith('/') else ds + '/'
    roots = _resolve_roots([str(r) for r in writable_roots])
    ROOT_STATS['calls'] += 1
    ROOT_STATS['resolve_s'] += time.monotonic() - t0
    for root, r in roots:
        if r is None:
            return 'writable root cannot be resolved: %s' % root
        rs = r if isinstance(r, str) else str(r)
        if ds == rs or ds.startswith(rs if rs.endswith('/') else rs + '/') or rs.startswith(dp):
            return '%s overlaps a guest-writable root: %s' % (d, r)
    return None


def _identity(s):
    return (device_token(s.st_dev), s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def _load(path):
    try:
        with open(path, 'rb') as f:
            data = marshal.load(f)
        return data if isinstance(data, dict) and data.get('version') == VERSION else None
    except (OSError, EOFError, ValueError, TypeError):
        return None


class Walk:
    """Store.tree_identity of ROOT worked out by HELPER (frostline-resident) while its caller goes on. result() waits for it; without an
    answer of the one form there is, the store walks the tree itself."""

    def __init__(self, store, root, helper):
        self.store, self.root, self.proc, self.answer = store, os.path.realpath(root), None, None
        dev = os.lstat(self.root).st_dev
        if store._local(dev):
            with contextlib.suppress(OSError):
                self.proc = subprocess.Popen([str(helper), 'tree-identity', self.root, repr(device_token(dev))], stdin=subprocess.DEVNULL,
                                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def ended(self, seconds):
        """whether the helper has ended, at the latest SECONDS from now (any thread may ask; it is not reaped here)"""
        try:
            fd = os.pidfd_open(self.proc.pid) if self.proc is not None and self.proc.returncode is None else None
        except OSError:
            fd = None
        if fd is None:
            return True
        try:
            look = select.poll()
            look.register(fd, select.POLLIN)
            return bool(look.poll(seconds * 1000))
        finally:
            os.close(fd)

    def result(self):
        if self.answer is None:
            said = None
            if self.proc is not None:
                out = self.proc.communicate()[0]
                said = re.fullmatch(rb'([0-9a-f]{64}) ([0-9]+)\n', out) if self.proc.returncode == 0 else None
            self.answer = (said[1].decode(), int(said[2])) if said else self.store.tree_identity(self.root)
        return self.answer


class Store:
    """File and tree verdicts in DIR (CONTENT_DB, tree-verdicts-v2.marshal). CONTENT False (lab 3 v196): tree verdicts only;
    sha() then hashes every file."""

    def __init__(self, directory, writable_roots, *, read_only=False, content=True):
        self.directory = Path(directory) if directory is not None else None
        self.reason = 'no verdict store' if directory is None else protected(directory, writable_roots)
        self.enabled = self.reason is None
        self.read_only = read_only
        self.hits = self.misses = self.recorded = 0
        self.hit_bytes = self.read_bytes = 0
        self._trees, self._trees_dirty = {}, False
        self._new, self._touched = {}, {}   # this process's unflushed file verdicts and logged uses
        self.content = content
        self._files = FileVerdicts(self.directory, read_only) if self.enabled and content else None
        self._types = _mount_types()
        if self.enabled:
            data = _load(self.directory / ('tree-verdicts-v%d.marshal' % VERSION))
            if data:
                self._trees = data['entries']

    def _local(self, dev):
        return self._types.get((os.major(dev), os.minor(dev))) in LOCAL_FS

    def sha(self, path):
        """sha256 of the regular file path names (links followed), from a verdict when that file's identity is unchanged.
        Verdicts are keyed by (device_token(st_dev), st_ino): the identity of the file actually read, whatever path reached it."""
        now = time.time()
        if self.enabled and self._files is not None:
            s = os.stat(path)
            key = (device_token(s.st_dev), s.st_ino)
            row = self._new.get(key)
            hit = (*row, row[4]) if row is not None else self._files.get(key)
            if (hit is not None and stat.S_ISREG(s.st_mode) and tuple(hit[:3]) == _identity(s)[2:] and now - hit[4] < MAX_AGE_S
                    and self._local(s.st_dev)):
                self.hits += 1
                self.hit_bytes += s.st_size
                if now - max(hit[4], self._touched.get(key, hit[5])) > USE_LOG_S:
                    self._touched[key] = now
                return hit[3]
        fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
        try:
            before = os.fstat(fd)
            assert stat.S_ISREG(before.st_mode), 'hash input is not a regular file: %s' % path
            h = hashlib.sha256()
            with os.fdopen(os.dup(fd), 'rb') as f:
                for b in iter(lambda: f.read(1 << 20), b''):
                    h.update(b)
            digest = h.hexdigest()
            after = os.fstat(fd)
        finally:
            os.close(fd)
        self.misses += 1
        self.read_bytes += before.st_size
        if (self.enabled and self._files is not None and _identity(before) == _identity(after) and self._local(before.st_dev)
                and now - before.st_ctime > RACY_S):
            self._new[(device_token(before.st_dev), before.st_ino)] = (*_identity(before)[2:], digest, now)
            self.recorded += 1
        return digest

    def tree_identity(self, root):
        """sha256 over the lstat identity of root and every entry below it (no link following), and the entry count."""
        root = os.path.realpath(root)
        h = hashlib.sha256()
        s = os.lstat(root)
        if not self._local(s.st_dev):
            return None, 0
        h.update(('.\0%o\0%r\n' % (s.st_mode, _identity(s))).encode())
        n = 0
        stack = ['']
        while stack:
            rel = stack.pop()
            with os.scandir(os.path.join(root, rel) if rel else root) as it:
                items = sorted((e.name, e) for e in it)
            for name, e in items:
                p = rel + '/' + name if rel else name
                st = e.stat(follow_symlinks=False)
                if st.st_dev != s.st_dev:
                    return None, 0   # a mount inside the tree: not covered by one filesystem's ctime
                h.update(('%s\0%o\0%r\n' % (p, st.st_mode, _identity(st))).encode('utf-8', 'surrogateescape'))
                n += 1
                if stat.S_ISDIR(st.st_mode):
                    stack.append(p)
        return h.hexdigest(), n

    def tree_kept(self, name, binding):
        """(payload, identity) as recorded with binding, whatever the tree is now: for a caller that compares the identity before it uses
        what it got; else None"""
        hit = self._trees.get(name) if self.enabled else None
        return (hit[2], hit[1]) if hit is not None and hit[0] == binding and time.time() - hit[3] < MAX_AGE_S else None

    def tree_lookup(self, name, binding, root, seen=None):
        """(payload, identity) when the tree under root still has the identity recorded with binding, else (None, identity). SEEN: its
        identity when that is known already (Walk)."""
        identity, n = seen or self.tree_identity(root)
        if not self.enabled or identity is None:
            return None, (identity, n)
        hit = self._trees.get(name)
        if (hit is not None and hit[0] == binding and hit[1] == identity and time.time() - hit[3] < MAX_AGE_S):
            return hit[2], (identity, n)
        return None, (identity, n)

    @staticmethod
    def _racy(root):
        newest = os.lstat(root).st_ctime
        for parent, dirs, files in os.walk(root):
            for name_ in dirs + files:
                newest = max(newest, os.lstat(os.path.join(parent, name_)).st_ctime)
        return time.time() - newest <= RACY_S

    def answer(self, name, binding, roots):
        """(payload, before): what answer_record kept under NAME for this BINDING, while every tree of ROOTS is as it was then; else None.
        For a check that reads only what BINDING names by content and what lies below ROOTS."""
        if not self.enabled:
            return None, None
        before = [binding, [self.tree_identity(r)[0] for r in roots]]
        hit = self._trees.get(name)
        if hit is not None and [hit[0], hit[1]] == before and None not in before[1] and time.time() - hit[3] < MAX_AGE_S:
            return hit[2], before
        return None, before

    def answer_record(self, name, before, roots, payload):
        """keep the check's PAYLOAD when no tree of ROOTS changed while it ran (BEFORE = answer's)"""
        if (not self.enabled or before is None or None in before[1] or [self.tree_identity(r)[0] for r in roots] != before[1]
                or any(self._racy(r) for r in roots)):
            return False
        self._trees[name] = (*before, payload, time.time())
        self._trees_dirty = True
        return True

    def tree_record(self, name, binding, root, before, payload):
        """record payload for the tree when its identity did not change while it was verified (before = tree_lookup's)."""
        if not self.enabled or before[0] is None:
            return False
        after, _ = self.tree_identity(root)
        if after != before[0]:
            return False
        if self._racy(root):
            return False
        self._trees[name] = (binding, before[0], payload, time.time())
        self._trees_dirty = True
        return True

    def flush(self):
        """merge this process's new verdicts into the store (concurrent writers keep each other's)."""
        if not self.enabled or self.read_only:
            return
        if self._trees_dirty:
            path = self.directory / ('tree-verdicts-v%d.marshal' % VERSION)
            current = (_load(path) or {}).get('entries', {})
            current.update(self._trees)
            current = {k: v for k, v in current.items() if time.time() - v[3] < MAX_AGE_S}   # the others answer nobody any more
            tmp = path.with_name('.%s.%d.tmp' % (path.name, os.getpid()))
            with open(tmp, 'wb') as f:
                marshal.dump({'version': VERSION, 'entries': current}, f)
            os.replace(tmp, path)
            self._trees_dirty = False
        if (self._new or self._touched) and self._files.write(self._new, self._touched):
            self._new, self._touched = {}, {}

    def summary(self):
        return {'enabled': self.enabled, 'reason': self.reason, 'hits': self.hits, 'misses': self.misses,
                'recorded': self.recorded, 'hit_bytes': self.hit_bytes, 'read_bytes': self.read_bytes,
                'store': str(self.directory) if self.directory else None, 'max_age_s': MAX_AGE_S,
                **({'pruned': self._files.pruned} if self._files is not None and self._files.pruned else {}),
                **({'content_error': self._files.error} if self._files is not None and self._files.error else {})}
