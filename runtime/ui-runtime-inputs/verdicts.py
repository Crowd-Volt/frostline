"""lab 4 L4-0047: persistent content verdicts for authenticated launch inputs.

A launch re-authenticated every input by reading it: the composed runtime (2.6 GB, every file), the app (twice), the
four pinned loader images and every compile-cache input. After a page-cache drop that is disk-bound (MEASURED lab 4:
15 s for the runtime alone). This module keeps the result of a full check and reuses it only while the kernel says the
checked object cannot have changed.

File verdict. A full sha256 of one regular file is recorded against its identity
    (device_token(st_dev), st_ino, st_size, st_mtime_ns, st_ctime_ns)
and a later check of the same identity returns the recorded digest without reading the file. The kernel updates
st_ctime on every data write (including writes through a shared mapping), truncate, chmod/chown, xattr change, link
count change and rename of the inode; an unprivileged process cannot set it (utimensat sets atime/mtime only). A
replaced file has a new inode or a new ctime. A verdict is recorded only when
  - the file is a regular file (links followed; the identity is the opened file's) on a local filesystem with
    kernel-maintained ctime (LOCAL_FS),
  - the identity is the same before and after hashing (no concurrent change),
  - its ctime is older than RACY_S when hashed (racy-clean rule: a change within the timestamp granularity right
    after the hash would keep the same ctime),
and it expires after MAX_AGE_S (default 7 days), after which the file is hashed again.

Tree verdict. A tree verified by a full independent check (runtime-before: inputs.py verify) is recorded against the
lstat identity of every entry below its root, directories included (a created, removed or renamed entry changes its
directory's mtime/ctime; a changed entry changes its own ctime). The stored payload is the verifier's own output.

What gets past: root (can set the clock or edit the block device), a filesystem that does not maintain ctime (refused
by LOCAL_FS), bit rot that changes bytes without any metadata change (only a full re-hash notices; MAX_AGE_S bounds
how long such a verdict is trusted), and anyone who can write the verdict store itself. The store must therefore live
outside every guest-writable root: Store() refuses (enabled False, full checks) when it is inside or contains one, is
not owned by this uid, or is group/other writable.
"""
import hashlib
import marshal
import os
from pathlib import Path
import stat
import time

VERSION = 2   # v2: file verdicts keyed by (device, st_ino); coldstart: the device is device_token(st_dev), older entries just miss
LOCAL_FS = frozenset({'ext4', 'ext3', 'ext2', 'xfs', 'btrfs', 'tmpfs', 'f2fs'})
RACY_S = 2.0
MAX_AGE_S = float(os.environ.get('FROSTLINE_VERDICT_MAX_AGE_S', 7 * 24 * 3600))
# lab 4 L4-0129: file verdicts are written as small per-process deltas next to the base store, merged into it (with pruning)
# once DELTA_COMPACT deltas exist. Before, every launch that recorded even one new verdict re-read and rewrote the whole store
# (MEASURED lab 4 turn 33: 193,043 entries / 26 MB after 9 hours of scoreboard runs, rewritten twice per launch = 26 MB of
# writes and ~1.5 s between dns-sd-ready and launch-ready). Most entries name inodes that no longer exist (67 of 80 sampled):
# per-launch files that died with their launch. Compaction drops entries past MAX_AGE_S (never usable) and entries neither
# recorded nor used for UNUSED_S; a used entry's last use is logged at most once per USE_LOG_S. A pruned live file is
# simply hashed again. FROSTLINE_VERDICT_DELTAS=0 restores the old whole-store rewrite.
DELTA_COMPACT = int(os.environ.get('FROSTLINE_VERDICT_DELTAS', 32))
UNUSED_S = float(os.environ.get('FROSTLINE_VERDICT_UNUSED_S', 3 * 24 * 3600))
USE_LOG_S = 3600.0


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
# some boots (MEASURED lab-board1, 8 boots on 2026-11-25: the 256 GB OS disk was sda1 on 4 and sdb1 on 4, because a 512 GB
# data disk attaches at the same time), and device-mapper, NVMe and USB minors move the same way. A verdict, a custody record
# or a view generation that named st_dev then missed on every boot that renumbered the disk: the 135 s base-layer walk, the
# runtime-before content check (+27 s) and a view-cache revoke, all paid again for an unchanged tree. device_token() names the
# filesystem instead: the statfs f_fsid of ext2/3/4, btrfs and f2fs is derived from the filesystem UUID, so it is the same
# after a reboot and different for another filesystem. Any other filesystem (xfs derives f_fsid from the device number, tmpfs
# has none) keeps the raw device number, exactly as before.
STABLE_FSID = frozenset({'ext2', 'ext3', 'ext4', 'btrfs', 'f2fs'})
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
    if not stat.S_ISDIR(s.st_mode) or s.st_uid != os.getuid() or s.st_mode & 0o022:
        return 'not a directory of this user without group/other write: %s' % d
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


class Store:
    """File and tree verdicts in DIR (content-verdicts-v1.marshal, tree-verdicts-v1.marshal). CONTENT False (lab 3 v196): tree
    verdicts only. The file verdicts are one marshal of every file the machine checked (MEASURED lab 3: 107,299 entries, 16 MB,
    0.87 s to load), which a caller that only asks whether one tree is unchanged need not read; sha() then hashes every file."""

    def __init__(self, directory, writable_roots, *, read_only=False, content=True):
        self.directory = Path(directory) if directory is not None else None
        self.reason = 'no verdict store' if directory is None else protected(directory, writable_roots)
        self.enabled = self.reason is None
        self.read_only = read_only
        self.hits = self.misses = self.recorded = 0
        self.hit_bytes = self.read_bytes = 0
        self._files, self._trees, self._dirty = {}, {}, set()
        self._used, self._new, self._touched = {}, {}, {}   # L4-0129: last use per file key; this process's new and used keys
        self.compacted = None
        self.content = content
        self._types = _mount_types()
        if self.enabled:
            for name, attr in (('content', '_files'), ('tree', '_trees')):
                if name == 'content' and not content:
                    continue
                data = _load(self.directory / ('%s-verdicts-v%d.marshal' % (name, VERSION)))
                if data:
                    setattr(self, attr, data['entries'])
                    if name == 'content':
                        self._used = data.get('used') or {}
            for path in self._deltas() if content else ():
                data = _load(path)
                if data:
                    self._files.update(data['entries'])
                    self._used.update(data.get('used') or {})

    def _deltas(self):
        try:
            return sorted(self.directory.glob('content-verdicts-v%d.delta.*.marshal' % VERSION))
        except OSError:
            return []

    def _local(self, dev):
        return self._types.get((os.major(dev), os.minor(dev))) in LOCAL_FS

    def sha(self, path):
        """sha256 of the regular file path names (links followed), from a verdict when that file's identity is unchanged.
        Verdicts are keyed by (device_token(st_dev), st_ino): the identity of the file actually read, whatever path reached it."""
        now = time.time()
        if self.enabled and self.content:
            s = os.stat(path)
            key = (device_token(s.st_dev), s.st_ino)
            hit = self._files.get(key)
            if (hit is not None and stat.S_ISREG(s.st_mode) and hit[0] == _identity(s) and now - hit[2] < MAX_AGE_S
                    and self._local(s.st_dev)):
                self.hits += 1
                self.hit_bytes += s.st_size
                if now - max(hit[2], self._used.get(key, 0.0)) > USE_LOG_S:
                    self._touched[key] = self._used[key] = now
                    self._dirty.add('content')
                return hit[1]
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
        if (self.enabled and self.content and _identity(before) == _identity(after) and self._local(before.st_dev)
                and now - before.st_ctime > RACY_S):
            key = (device_token(before.st_dev), before.st_ino)
            self._files[key] = self._new[key] = (_identity(before), digest, now)
            self._dirty.add('content')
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

    def tree_lookup(self, name, binding, root):
        """(payload, identity) when the tree under root still has the identity recorded with binding, else (None, identity)."""
        identity, n = self.tree_identity(root)
        if not self.enabled or identity is None:
            return None, (identity, n)
        hit = self._trees.get(name)
        if (hit is not None and hit[0] == binding and hit[1] == identity and time.time() - hit[3] < MAX_AGE_S):
            return hit[2], (identity, n)
        return None, (identity, n)

    def tree_record(self, name, binding, root, before, payload):
        """record payload for the tree when its identity did not change while it was verified (before = tree_lookup's)."""
        if not self.enabled or before[0] is None:
            return False
        after, _ = self.tree_identity(root)
        if after != before[0]:
            return False
        newest = 0.0
        for parent, dirs, files in os.walk(root):
            for name_ in dirs + files:
                newest = max(newest, os.lstat(os.path.join(parent, name_)).st_ctime)
        if time.time() - newest <= RACY_S:
            return False
        self._trees[name] = (binding, before[0], payload, time.time())
        self._dirty.add('tree')
        return True

    def flush(self):
        """merge this process's new verdicts into the store (atomic replace; concurrent writers keep each other's)."""
        if not self.enabled or self.read_only:
            return
        for name, attr in (('content', '_files'), ('tree', '_trees')):
            if name not in self._dirty:
                continue
            if name == 'content' and DELTA_COMPACT > 0:
                self._flush_delta()
                continue
            path = self.directory / ('%s-verdicts-v%d.marshal' % (name, VERSION))
            current = (_load(path) or {}).get('entries', {})
            current.update(getattr(self, attr))
            tmp = path.with_name('.%s.%d.tmp' % (path.name, os.getpid()))
            with open(tmp, 'wb') as f:
                marshal.dump({'version': VERSION, 'entries': current}, f)
            os.replace(tmp, path)
        self._dirty.clear()

    def _flush_delta(self):
        """L4-0129: this process's new verdicts and logged uses as one small delta file; compact when DELTA_COMPACT exist."""
        if self._new or self._touched:
            name = 'content-verdicts-v%d.delta.%d.%d.marshal' % (VERSION, time.time_ns(), os.getpid())
            tmp = self.directory / ('.' + name + '.tmp')
            with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_CLOEXEC, 0o600), 'wb') as f:   # any umask
                marshal.dump({'version': VERSION, 'entries': self._new, 'used': self._touched}, f)
            os.replace(tmp, self.directory / name)
            self._new, self._touched = {}, {}
        if len(self._deltas()) >= DELTA_COMPACT:
            self.compacted = self.compact()

    def compact(self):
        """Merge the deltas into the base store and prune it, under an exclusive lock (another compactor: skip).
        Returns {'kept', 'pruned', 'deltas'} or None when skipped."""
        import fcntl
        lock = os.open(self.directory / '.content-verdicts.lock', os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
        try:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return None
            path = self.directory / ('content-verdicts-v%d.marshal' % VERSION)
            base = _load(path) or {}
            entries, used = base.get('entries', {}), base.get('used') or {}
            deltas = self._deltas()
            for d in deltas:
                data = _load(d)
                if data:
                    entries.update(data['entries'])
                    used.update(data.get('used') or {})
            now = time.time()
            kept = {k: v for k, v in entries.items()
                    if now - v[2] < MAX_AGE_S and now - max(v[2], used.get(k, 0.0)) < UNUSED_S}
            tmp = path.with_name('.%s.%d.tmp' % (path.name, os.getpid()))
            with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_CLOEXEC, 0o600), 'wb') as f:
                marshal.dump({'version': VERSION, 'entries': kept, 'used': {k: t for k, t in used.items() if k in kept}}, f)
            os.replace(tmp, path)
            for d in deltas:
                try:
                    d.unlink()
                except OSError:
                    pass
            return {'kept': len(kept), 'pruned': len(entries) - len(kept), 'deltas': len(deltas)}
        finally:
            os.close(lock)

    def summary(self):
        return {'enabled': self.enabled, 'reason': self.reason, 'hits': self.hits, 'misses': self.misses,
                'recorded': self.recorded, 'hit_bytes': self.hit_bytes, 'read_bytes': self.read_bytes,
                'store': str(self.directory) if self.directory else None, 'max_age_s': MAX_AGE_S,
                'deltas': DELTA_COMPACT > 0, **({'compacted': self.compacted} if self.compacted else {})}
