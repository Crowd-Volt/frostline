#!/usr/bin/env python3
"""lab 4 L4-0051: page working-set record and replay for launches after a page-cache drop.

Once verification stopped reading the whole runtime (L4-0047/0048), a launch after a cache drop pages its libraries in
on demand: darlingserver -> first UI 5.8 s warm, 11.8 s cold (MEASURED Bluesky). Random 16-64 KiB faults run at a
fraction of the disk's sequential rate, so the launch is replayed ahead of the app:

  record OUT PREFIX  at first UI: every file-backed mapping of the processes that map a file below PREFIX (the launch's
                  Darling processes) and their descendants, and the pages
                  of it each process has present in its page tables (/proc/PID/pagemap bit 63) = pages the launch
                  touched (plus kernel fault-around neighbours), independent of what else is in the page cache.
                  Stored as (path, dev, inode, size, mtime_ns, merged ranges) in STATE/readahead/<key>.marshal.
  replay KEY      issues posix_fadvise(WILLNEED) for the recorded ranges of KEY first, then of the other records
                  (shared system frameworks), bounded by BUDGET bytes and DEADLINE seconds, at nice 19. Files whose
                  identity changed are skipped. Started detached at the very beginning of `frostline up`.

Advisory only: replay reads files into the page cache and produces no output; no verification decision uses it.
A record never names files the user could not already read. Keys are content digests (the app input receipt), not
app identities; no per-app logic.

lab 4 L4-0081 (turn 15): first-touch order. `replay` above reads the set largest file first, so after a page-cache drop
the 3.25 GB shared cache's ranges flood the disk queue while the CLI's own synchronous reads (seal verify, git) wait
(MEASURED: CLI phase 4.8 s without replay, 7.9 s with it). Three more commands:

  trace OUT STOP [SEED...]  run during a recording launch (prewarm). Every SAMPLE ms, for every process of this user that
                  started after the tracer: newly present pages of its file mappings (pagemap bit 63) and the files it
                  has open (/proc/PID/fd); plus IN_OPEN events (inotify) in the directories of every file seen so far
                  and of the SEED records' files. Files opened for read are watched with mincore(): pages that become
                  resident get the sample time. After the STOP file appears (the supervisor creates it at first UI)
                  the tracer runs TAIL more seconds and writes STATE/readahead/<key>.order.marshal: (t_ms, path, dev,
                  inode, size, mtime_ns, ranges) in first-touch order. Files only mapped (never opened for read) keep
                  pagemap pages only, so kernel read-around that no process mapped is not recorded.
  evict SEED...   posix_fadvise(DONTNEED) for every file the SEED records name (clean, unmapped pages only; no root),
                  so the next recording launch reads them in first-touch order instead of finding them resident.
  replay-order DIR KEY V1KEY  read the order record ahead in record order, QD reader threads each with one synchronous
                  pread() outstanding (bounded queue depth; the launch's own reads are never queued behind gigabytes of
                  readahead), FADV_RANDOM on the reader's own descriptors (exactly the recorded ranges are read).
                  Without an order record it runs the v1 `replay`.
  working-set RECORD  rank the ten largest logical file working sets, after merging overlaps and hard-link aliases.
                  Byte counts describe recorded ranges, including recording-time fault-around and gap merging.

Advisory as before: nothing reads the record to decide anything but what to prefetch; identity-changed files are skipped.

lab 4 L4-0133 (turn 35): stale records. The order key names the app, the runtime base layer record and the variant, not the
simulator shared-cache generation the launch maps (STATE/protected/dyld/<key>/). After a cache-key change to a generation that
is already admitted (a kit or runtime-additions change and back, MEASURED lab 4 turn 34 and 35), the record still names the
other generation's files: they are intact, so the identity check passes, and the replay reads ~0.5-1 GB of a cache the launch
never maps while the one it does map pages in on demand (+5 s per cold launch). Two commands:

  fresh RECORD DYLD_ROOT KEY  is RECORD current for a launch that admitted generation KEY: bytes per generation it names,
                  and the share of its bytes whose file identity (dev, inode, size, mtime) still matches. Stat only (~25-40 ms).
  replay-order DIR KEY V1KEY [GEN_DIR]  with GEN_DIR (the generation the device's last launch admitted), ranges in any other
                  generation under the same root are not read.

First keyboard (lab 6, 11-24). A cold device's first keyboard paid 0.69 s of main-thread faults on the CoreGlyphs catalog and
0.12 s on the shared cache (first post-key observer reply 1.286 s). Launch records cannot carry those pages: the keyboard draws
after first UI, when every tracer has stopped. KeyboardWindow records the shared-file pages that become present in a device's
processes from just before a field takes focus until after the first key's reply, minus the pages already present before focus
(the reference launch's own). The result is a small profile (kind 'first-keyboard') keyed to the runtime receipt and the
shared-cache generation (kbd_name). boot-replay reads it first, before the launch record, for the generation the active kit
admitted (kit-generations.json): a profile of another runtime or generation is never read.
"""
import ctypes
import fcntl
import functools
import hashlib
import json
import marshal
import os
import re
import stat
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
import struct
import sys
import time

PAGE = os.sysconf('SC_PAGE_SIZE')
BUDGET = int(os.environ.get('FROSTLINE_READAHEAD_BUDGET', 1536 << 20))
DEADLINE = 60.0
# REVIEW-1415: the boot CLI's hard alarm fires this long after the soft DEADLINE, so a replay that stops at the deadline
# still prints its result line and exits 0 (an alarm armed at exactly DEADLINE always won and the line was lost)
HARD_GRACE = 5.0
MERGE_GAP = 32 * PAGE


def _children():
    kids = {}
    for p in os.listdir('/proc'):
        if p.isdigit():
            try:
                ppid = int(open('/proc/%s/stat' % p).read().rsplit(')', 1)[1].split()[1])
            except (OSError, IndexError, ValueError):
                continue
            kids.setdefault(ppid, []).append(int(p))
    return kids


def descendants(pids):
    kids, out, stack = _children(), set(), list(pids)
    while stack:
        p = stack.pop()
        if p in out:
            continue
        out.add(p)
        stack += kids.get(p, [])
    return out


def _merge(ranges, gap=MERGE_GAP):
    out = []
    for start, end in sorted(ranges):
        if out and start <= out[-1][1] + gap:
            out[-1][1] = max(out[-1][1], end)
        else:
            out.append([start, end])
    return out


def launch_processes(prefix):
    prefix = os.path.realpath(prefix) + '/'
    out = []
    for p in os.listdir('/proc'):
        if p.isdigit():
            try:
                with open('/proc/%s/maps' % p) as f:
                    if any(prefix in line for line in f):
                        out.append(int(p))
            except OSError:
                pass
    return out


def present(pids):
    """{path: [(start, end), ...]} pages present in the page tables of PIDS and their descendants (pagemap bit 63)"""
    files = {}
    for pid in descendants(pids):
        try:
            maps = open('/proc/%d/maps' % pid).read().splitlines()
            pm = os.open('/proc/%d/pagemap' % pid, os.O_RDONLY)
        except OSError:
            continue
        try:
            for line in maps:
                f = line.split(None, 5)
                if len(f) < 6 or not f[5].startswith('/') or f[5].endswith(' (deleted)'):
                    continue
                lo, hi = (int(x, 16) for x in f[0].split('-'))
                offset = int(f[2], 16)
                pages = (hi - lo) // PAGE
                try:
                    raw = os.pread(pm, pages * 8, (lo // PAGE) * 8)
                except OSError:
                    continue
                present = [i for i, (v,) in enumerate(struct.iter_unpack('<Q', raw)) if v >> 63]
                if not present:
                    continue
                entry = files.setdefault(f[5], [])
                entry += [(offset + i * PAGE, offset + (i + 1) * PAGE) for i in present]
        finally:
            os.close(pm)
    return files


# coldstart: a record that names st_dev replays nothing after a boot that enumerates the disks in another order (MEASURED
# a board lab: sda/sdb flipped on about half the boots; the replay read 0 bytes, skipped ~2,400 files, and the first start took
# 74-81 s against 38-46 s). What a record stores names the file system through the shared verdicts.device_token (the UUID-derived
# statfs id on ext4, btrfs and f2fs), as its 64-bit integer because the record validators take integers only; elsewhere it stays the
# device number. boot_replay compares content identity without the device (_same_file) and needs none of this.
_DEVICE_TOKEN: list[Callable[[int], "int | str"]] = []


def _load_device_token() -> "Callable[[int], int | str]":
    here = Path(__file__).resolve()
    for path in (here.parents[2] / 'frostline/runtime/ui-runtime-inputs/verdicts.py',   # the installed kit
                 here.parents[3] / 'runtime/ui-runtime-inputs/verdicts.py'):           # the repository
        if path.is_file():
            import importlib.util
            spec = importlib.util.spec_from_file_location('readahead_verdicts', path)
            assert spec is not None and spec.loader is not None
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            return module.device_token
    return lambda dev: dev   # prefetch is advisory: without the module a record is matched by the device number, as before


def _dev_id(dev: int) -> int:
    """st_dev as a record stores it"""
    if not _DEVICE_TOKEN:
        _DEVICE_TOKEN.append(_load_device_token())
    token = _DEVICE_TOKEN[0](dev)
    return int(token.rsplit(':', 1)[1], 16) if isinstance(token, str) else token


def _matches(st: os.stat_result, stored: "tuple[int, ...] | list[int]") -> bool:
    """the file st describes is the one a record's (device, inode, size, mtime_ns) names: the file system's id, or the raw device
    number of a record made before it (which then matches until the disks are renumbered, and is recorded again)"""
    if (st.st_ino, st.st_size, st.st_mtime_ns) != (stored[1], stored[2], stored[3]):
        return False
    return stored[0] == st.st_dev or stored[0] == _dev_id(st.st_dev)


def record(pids, path):
    files = present(pids)
    out = []
    for name, ranges in files.items():
        try:
            s = os.stat(name)
        except OSError:
            continue
        merged = [(a, min(b, s.st_size) - a) for a, b in _merge(ranges) if a < s.st_size]
        out.append((name, _dev_id(s.st_dev), s.st_ino, s.st_size, s.st_mtime_ns, merged))
    out.sort(key=lambda e: -sum(n for _, n in e[5]))
    tmp = Path(path).with_name('.%s.%d.tmp' % (Path(path).name, os.getpid()))
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as f:
        marshal.dump({'version': 1, 'recorded': time.time(), 'files': out}, f)
    os.replace(tmp, path)
    return {'files': len(out), 'bytes': sum(n for e in out for _, n in e[5]), 'processes': len(descendants(pids))}


def _load(path):
    try:
        with open(path, 'rb') as f:
            data = marshal.load(f)
        return data['files'] if data.get('version') == 1 else []
    except (OSError, EOFError, ValueError, TypeError, KeyError, AttributeError):
        return []


def replay(directory, key):
    t0 = time.monotonic()
    directory = Path(directory)
    first = _load(directory / (key + '.marshal'))
    # canon4.20 r8: only the v1 working-set records. pathlib's glob also matches dotfiles: the background reorder pass's seed
    # record (.gen-seed-*.marshal, 1-field entries) made this unpack fail and the whole replay die (MEASURED fresh VM r6v7:
    # .replay-last.json held "ValueError: not enough values to unpack (expected 6, got 1)"); a malformed entry is skipped.
    others = [e for p in sorted(directory.glob('*.marshal'), key=lambda p: -p.stat().st_mtime)
              if p.name != key + '.marshal' and not p.name.startswith('.') for e in _load(p)]
    done, budget, issued, skipped = set(), BUDGET, 0, 0
    for entry in first + others:
        if not isinstance(entry, (list, tuple)) or len(entry) != 6:
            skipped += 1
            continue
        name, dev, ino, size, mtime_ns, ranges = entry
        if time.monotonic() - t0 > DEADLINE or budget <= 0:
            break
        try:
            fd = os.open(name, os.O_RDONLY | os.O_CLOEXEC)
        except OSError:
            skipped += 1
            continue
        try:
            s = os.fstat(fd)
            if not _matches(s, (dev, ino, size, mtime_ns)):
                skipped += 1
                continue
            for start, length in ranges:
                if (name, start) in done or budget <= 0:
                    continue
                done.add((name, start))
                os.posix_fadvise(fd, start, length, os.POSIX_FADV_WILLNEED)
                budget -= length
                issued += length
        finally:
            os.close(fd)
    return {'issued_bytes': issued, 'skipped_files': skipped, 'seconds': round(time.monotonic() - t0, 3)}


# ---- lab 4 L4-0081: first-touch order record and ordered replay -------------------------------------------------------

SAMPLE = 0.04
TAIL = 2.0
TRACE_DEADLINE = 240.0
QD = max(1, int(os.environ.get('FROSTLINE_READAHEAD_QD', 2)))   # MEASURED: 2 x 256 KiB keeps the disk at its sequential rate; more queue depth only delays the launch's own reads
CHUNK = max(PAGE, int(os.environ.get('FROSTLINE_READAHEAD_CHUNK_KB', 256)) << 10)
META_THREADS = 4
# lab 4 L4-0136: on a warm host (the record's pages already in the page cache) the replay still opened, stat'ed and cachestat'ed
# every recorded range (~10k) and lstat'ed every entry of the recorded directories (~1.4k), next to the launch's own first-UI
# work (MEASURED: 0.44-0.91 s wall, 0.7-1.1 s CPU, the directory walk 0.35-0.6 s of it). A sample of WARM_SAMPLE ranges
# spread over the record decides first: at least WARM_SKIP of its bytes resident -> nothing
# else is done ('warm_skip').
WARM_SKIP = 0.9   # MEASURED warm samples 0.945-1.0; the rest faults on demand
WARM_SAMPLE = 96
META_LEAD_MS = 500
BUCKET_MS = 200
_SKIP = ('/proc/', '/sys/', '/dev/', '/run/user/', '/memfd:')
_libc = ctypes.CDLL(None, use_errno=True)
_libc.mmap.restype = ctypes.c_void_p
_libc.mmap.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_long)
_libc.munmap.argtypes = (ctypes.c_void_p, ctypes.c_size_t)
_libc.mincore.argtypes = (ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p)
_MAP_FAILED = ctypes.c_void_p(-1).value


class _Resident:
    """mincore() view of one file: PROT_READ shared mapping, never touched (no faults)."""
    def __init__(self, path):
        self.fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK)
        st = os.fstat(self.fd)
        if not stat.S_ISREG(st.st_mode) or st.st_size == 0:
            os.close(self.fd)
            raise OSError('not a regular non-empty file')
        self.ident = (_dev_id(st.st_dev), st.st_ino, st.st_size, st.st_mtime_ns)
        self.pages = (st.st_size + PAGE - 1) // PAGE
        self.addr = _libc.mmap(None, st.st_size, 1, 1, self.fd, 0)   # PROT_READ, MAP_SHARED
        os.close(self.fd)   # the mapping keeps the file; no descriptor per watched file
        if self.addr in (None, _MAP_FAILED):
            raise OSError('mmap failed')
        self.vec = ctypes.create_string_buffer(self.pages)
        self.prev = bytes(self.pages)

    def delta(self):
        """page indices that became resident since the previous call"""
        if _libc.mincore(self.addr, self.ident[2], self.vec) != 0:
            return []
        cur = self.vec.raw.translate(_LOWBIT)
        new = _new_bits(self.prev, cur, 1)
        self.prev = cur
        return new

    def close(self):
        _libc.munmap(self.addr, self.ident[2])


_LOWBIT = bytes(i & 1 for i in range(256))
_HIGHBIT = bytes(1 if i & 0x80 else 0 for i in range(256))


def _new_bits(prev, cur, one):
    """indices i where cur[i] is set and prev[i] is not (both 0/1 byte strings), compared in 4 KiB blocks"""
    out, n, step = [], len(cur), 4096
    for b in range(0, n, step):
        c, p = cur[b:b + step], prev[b:b + step]
        if c == p or not c.count(one):
            continue
        for i, (x, y) in enumerate(zip(c, p)):
            if x and not y:
                out.append(b + i)
    return out


class _Inotify:
    """IN_OPEN in watched directories (children only); unprivileged."""
    IN_OPEN, IN_ONLYDIR, IN_NONBLOCK = 0x20, 0x01000000, 0o4000

    def __init__(self):
        _libc.inotify_init1.argtypes = (ctypes.c_int,)
        _libc.inotify_add_watch.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32)
        self.fd = _libc.inotify_init1(self.IN_NONBLOCK | 0o2000000)
        self.wd, self.dirs, self.now = {}, {}, 0   # dir -> first-seen ms (insertion order = first-seen order)

    def watch(self, d):
        if self.fd < 0 or d in self.dirs or len(self.dirs) >= 20000:
            return
        self.dirs[d] = self.now
        w = _libc.inotify_add_watch(self.fd, d.encode(), self.IN_OPEN | self.IN_ONLYDIR)
        if w >= 0:
            self.wd[w] = d

    def opened(self):
        out = []
        while self.fd >= 0:
            try:
                buf = os.read(self.fd, 1 << 16)
            except (BlockingIOError, OSError):
                break
            i = 0
            while i + 16 <= len(buf):
                wd, mask, _, ln = struct.unpack_from('iIII', buf, i)
                name = buf[i + 16:i + 16 + ln].split(b'\0', 1)[0].decode(errors='surrogateescape')
                i += 16 + ln
                if name and wd in self.wd and not mask & 0x40000000:   # not IN_ISDIR
                    out.append(os.path.join(self.wd[wd], name))
        return out


def _start_ticks(pid):
    with open('/proc/%d/stat' % pid) as f:
        return int(f.read().rsplit(')', 1)[1].split()[19])


def _ppid(pid):
    with open('/proc/%d/stat' % pid) as f:
        return int(f.read().rsplit(')', 1)[1].split()[1])


def _launch_unit(pid):
    """lab 4 L4-0139: True when pid runs in a launch unit (ios-linux-app-*.service: the app, its runner and darlingserver, which
    systemd starts, so they do not descend from `up`)"""
    try:
        with open('/proc/%d/cgroup' % pid) as f:
            cg = f.read().strip().splitlines()[-1].rsplit(':', 1)[-1]
    except (OSError, IndexError):
        return False
    return cg.rstrip('/').rsplit('/', 1)[-1].startswith('ios-linux-app-')


def _descends(pid, roots, memo):
    """lab 4 L4-0138: pid or one of its ancestors is in roots (the trace parent and the processes already followed)"""
    chain, p = [], pid
    for _ in range(64):
        if p in memo or p in roots:
            ok = memo.get(p, True)
            break
        chain.append(p)
        try:
            p = _ppid(p)
        except (OSError, ValueError, IndexError):
            ok = False
            break
        if p <= 1:
            ok = False
            break
    else:
        ok = False
    for q in chain:
        memo[q] = ok
    return ok


def _ok_path(p):
    return p.startswith('/') and not p.startswith(_SKIP) and not p.endswith(' (deleted)')


def _seed_files(paths):
    out = []
    for p in paths:
        data = _load_any(p)
        out += [e[1] if len(e) == 7 else e[0] for e in data]
    return list(dict.fromkeys(out))


def _load_any(path):
    try:
        with open(path, 'rb') as f:
            data = marshal.load(f)
        if data.get('version') == 1:
            return data['files']
        if data.get('version') == 2:
            return data['order']
    except (OSError, EOFError, ValueError, TypeError, KeyError, AttributeError):
        pass
    return []


HEADER_WINDOW = 1 << 20


def _bind_roots():
    """lab 4 L4-0112: (mount point, source path) of bind mounts of a directory of the root filesystem's device, from
    mountinfo: a launch maps its resource view through <prefix>/runtime-resources, a per-launch path no replay can open."""
    out = []
    try:
        with open('/proc/self/mountinfo') as f:
            rows = [line.split() for line in f]
    except OSError:
        return out
    top = {r[2]: r[4] for r in rows if len(r) > 4 and r[3] == '/'}   # device -> where its filesystem root is mounted
    for r in rows:
        if len(r) > 4 and r[3] != '/' and r[2] in top:
            base = top[r[2]].rstrip('/')
            out.append((r[4].replace('\\040', ' '), base + r[3].replace('\\040', ' ')))
    out.sort(key=lambda x: -len(x[0]))
    return out


def _stable_paths(order, seen=()):
    """rewrite a recorded path under a bind mount to the same file at its source, when (dev, inode) agree"""
    # lab 4 L4-0117: plus the bind mounts seen while tracing. A launch's view mount can be gone by the time the record is
    # written (its `down` ran during the tail), and its images were then recorded at the per-launch path, which no replay
    # can open (MEASURED c415p: 954 MB under <state>/dn-*/p/runtime-resources in an Ice Cubes record).
    roots = sorted(set(_bind_roots()) | set(seen), key=lambda x: -len(x[0]))
    if not roots:
        return order
    memo, out = {}, []
    for e in order:
        path = e[1]
        if path not in memo:
            memo[path] = path
            for mp, src in roots:
                if path.startswith(mp + '/'):
                    cand = src + path[len(mp):]
                    try:
                        s = os.stat(cand)
                        if s.st_ino == e[3] and e[2] in (s.st_dev, _dev_id(s.st_dev)):
                            memo[path] = cand
                    except OSError:
                        pass
                    break
        out.append((e[0], memo[path]) + tuple(e[2:]))
    return out


def trace(out, stop, seeds):
    """first-touch recorder (see module doc). FROSTLINE_READAHEAD_TRACE_PID (the `up` process that started the tracer) is
    tracked too: its own reads (app staging, verdicts) are part of the launch."""
    t0 = time.monotonic()
    me, uid = os.getpid(), os.getuid()
    with open('/proc/self/stat') as f:
        t0_ticks = int(f.read().rsplit(')', 1)[1].split()[19])
    mapped_first = {}     # path -> {page: t_ms} from page tables
    resident_first = {}   # path -> {page: t_ms} from mincore (files opened for read, and seeds)
    t_mapped = {}         # path -> first sample that saw the file mapped
    ident = {}            # path -> (dev, ino, size, mtime_ns)
    watched = {}          # path -> _Resident or None
    vma_prev = {}         # (pid, lo, hi, offset, path) -> bytes of 0/1
    tracked, dead = set(), set()
    try:
        parent = int(os.environ.get('FROSTLINE_READAHEAD_TRACE_PID', '0'))
        if parent > 0 and os.stat('/proc/%d' % parent).st_uid == uid:
            tracked.add(parent)
    except (OSError, ValueError):
        pass
    ino = _Inotify()
    seed_files = _seed_files(seeds)
    stats = {'samples': 0, 'max_sample_ms': 0.0}
    # lab 4 L4-0138 (canon4.20 item b): every new process of this user was followed, so work the user ran meanwhile went into the
    # record: a `frostline app add` (no session, so the background pass saw a quiet host) copying other apps while the post-build
    # pass recorded one. MEASURED lab 4 turn 39: Bluesky's background recording with five adds alongside, 1.56 GB and 2,815
    # watched files; 1.16-1.25 GB and 1,912-2,062 without. The launch's own processes are its service unit
    # (ios-linux-app-*.service) and the `up` process's descendants (supervisor, monitor, run.sh); a process in a systemd scope
    # that does not descend from them is someone else's and is not followed. Without a trace parent, as before.
    roots = set(tracked)
    lineage = {}

    def note(table, path, pages, t):
        d = table.setdefault(path, {})
        for pg in pages:
            d.setdefault(pg, t)

    def watch_read(path, t, baseline=False):
        if path in watched or not _ok_path(path) or len(watched) >= 20000:
            return
        try:
            r = _Resident(path)
        except OSError:
            watched[path] = None
            return
        watched[path] = r
        ident.setdefault(path, r.ident)
        new = r.delta()   # a seed's pages resident before the launch are the baseline; a newly opened file's are its reads
        if not baseline:
            note(resident_first, path, new, t)
        ino.watch(os.path.dirname(path))

    for p in seed_files:
        watch_read(p, 0, baseline=True)
    stop_seen = None
    binds, binds_at = set(), -1.0
    while True:
        ts = time.monotonic()
        t = int((ts - t0) * 1000)
        ino.now = t
        if ts - binds_at >= 0.5:   # lab 4 L4-0117: the launch's bind mounts, while they exist
            binds.update(_bind_roots())
            binds_at = ts
        if stop_seen is None and os.path.exists(stop):
            stop_seen = ts
        if os.path.exists(stop + '.abort'):   # also after STOP: the background pass gave way to a phone somebody started
            # lab 4 L4-0143: a launch that never reached its first UI, said by its supervisor (frostline_core._trace_abort) or by `down` (the
            # core's stop: hostfacts traceAbort). No record (it would
            # replace the app's with a partial one) and no more polling: the tracer ran on to TRACE_DEADLINE (240 s), and every
            # later `add` waited for it (MEASURED lab 4 turn 44: three failed warm launches left three tracers polling 4 min)
            for x in (stop, stop + '.abort'):
                try:
                    os.unlink(x)
                except OSError:
                    pass
            stats.update(aborted='the launch ended before its first UI' if stop_seen is None else 'the recording gave way', stop_ms=t)
            return stats
        if (stop_seen is not None and ts - stop_seen >= TAIL) or ts - t0 > TRACE_DEADLINE:
            if stop_seen is None and os.path.exists(out):   # no first UI in all this time: a record there is of a launch that had one
                stats.update(aborted='no first UI before the deadline: the record that is there stays', stop_ms=t)
                return stats
            break
        for name in os.listdir('/proc'):
            if not name.isdigit():
                continue
            pid = int(name)
            if pid == me or pid in tracked or pid in dead:
                continue
            try:
                if os.stat('/proc/%d' % pid).st_uid != uid or _start_ticks(pid) < t0_ticks:
                    dead.add(pid)
                    continue
            except (OSError, ValueError, IndexError):
                continue
            # L4-0138 skipped only processes in a systemd scope; a same-user job in a service unit (a CI runner, a user service,
            # cron) was still followed: the build VM's add recorded 63-67 processes and ~2,500 files beside a niced compile
            # (11.8 s -> 182-255 s). L4-0139: with a trace parent, follow only the launch unit and what descends from `up`.
            if roots and not _launch_unit(pid) and not _descends(pid, roots | tracked, lineage):
                dead.add(pid)
                stats['foreign'] = stats.get('foreign', 0) + 1
                continue
            tracked.add(pid)
            stats['processes'] = stats.get('processes', 0) + 1
        for pid in list(tracked):
            try:
                with open('/proc/%d/maps' % pid) as f:
                    maps = f.read().splitlines()
                pm = os.open('/proc/%d/pagemap' % pid, os.O_RDONLY)
            except OSError:
                tracked.discard(pid)
                dead.add(pid)
                continue
            try:
                for line in maps:
                    f = line.split(None, 5)
                    if len(f) < 6 or f[4] == '0' or not _ok_path(f[5]):
                        continue
                    path = f[5]
                    lo, hi = (int(x, 16) for x in f[0].split('-'))
                    off = int(f[2], 16)
                    if path not in ident:
                        try:
                            st = os.stat(path)
                        except OSError:
                            continue
                        if st.st_ino != int(f[4]):
                            continue
                        ident[path] = (_dev_id(st.st_dev), st.st_ino, st.st_size, st.st_mtime_ns)
                        ino.watch(os.path.dirname(path))
                    t_mapped.setdefault(path, t)
                    try:
                        raw = os.pread(pm, (hi - lo) // PAGE * 8, (lo // PAGE) * 8)
                    except OSError:
                        continue
                    cur = raw[7::8].translate(_HIGHBIT)
                    key = (pid, lo, hi, off, path)
                    prev = vma_prev.get(key) or bytes(len(cur))
                    new = _new_bits(prev, cur, 1)
                    vma_prev[key] = cur
                    if new:
                        base = off // PAGE
                        note(mapped_first, path, [base + i for i in new], t)
            finally:
                os.close(pm)
            try:
                for fd in os.listdir('/proc/%d/fd' % pid):
                    try:
                        target = os.readlink('/proc/%d/fd/%s' % (pid, fd))
                    except OSError:
                        continue
                    if target.startswith('/') and target not in watched:
                        watch_read(target, t)
            except OSError:
                pass
        for path in ino.opened():
            watch_read(path, t)
        for path, r in watched.items():
            if r is not None:
                new = r.delta()
                if new:
                    note(resident_first, path, new, t)
        stats['samples'] += 1
        el = (time.monotonic() - ts) * 1000
        stats['max_sample_ms'] = max(stats['max_sample_ms'], round(el, 1))
        time.sleep(max(0.0, SAMPLE - el / 1000))
    t_stop = int(((stop_seen or time.monotonic()) - t0) * 1000) + int(TAIL * 1000)
    order = []
    # lab 4 L4-0112: when a file is first mapped is a property of the file, not of the path: DisplayHost maps a view image
    # through the launch's <prefix>/runtime-resources while its open() is seen at the view's own path. Keyed by path, the
    # second name had no mapping time and every resident page (kernel read-around included) was recorded: MEASURED c414p
    # Wikipedia, 818 view images recorded in full.
    tm_ino = {}
    for p, tt in t_mapped.items():
        if p in ident:
            k = ident[p][:2]
            tm_ino[k] = min(tt, tm_ino.get(k, tt))
    for path in set(mapped_first) | set(resident_first):
        if path not in ident:
            continue
        dev, inode, size, mtime_ns = ident[path]
        pages = dict(mapped_first.get(path, {}))
        tm = tm_ino.get((dev, inode))
        for pg, tt in resident_first.get(path, {}).items():
            # a mapped file: only pages read before it was mapped (headers); later residency is kernel read-around
            # lab 4 L4-0112: and only within HEADER_WINDOW. A one-time full read before the first mapping (a cache admission
            # hashing the new shared cache) otherwise recorded the whole file: MEASURED c414p, 2.81 GB of the 3.25 GB cache
            # in the Ice Cubes order record after a prewarm that built the cache, ahead of every page the app maps.
            if tm is None or (tt < tm and pg * PAGE < HEADER_WINDOW):
                pages[pg] = min(tt, pages.get(pg, tt))
        runs = {}
        for pg, tt in pages.items():
            if tt <= t_stop and pg * PAGE < size:
                runs.setdefault(tt, []).append(pg)
        for tt, pgs in runs.items():
            ranges = _merge([(pg * PAGE, (pg + 1) * PAGE) for pg in pgs])
            order.append((tt, path, dev, inode, size, mtime_ns, [(a, min(b, size) - a) for a, b in ranges]))
    order = _stable_paths(order, binds)
    order.sort(key=lambda e: (e[0], e[1]))
    for r in watched.values():
        if r is not None:
            r.close()
    stats.update(processes=stats.get('processes', 0), inotify_dirs=len(ino.dirs), watched=len(watched),
                 files=len({e[1] for e in order}), bytes=sum(n for e in order for _, n in e[6]),
                 mapped_files=len(t_mapped), stop_ms=t_stop, seeds=len(seed_files))
    tmp = Path(out).with_name('.%s.%d.tmp' % (Path(out).name, os.getpid()))
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as f:
        marshal.dump({'version': 2, 'recorded': time.time(), 'stats': stats, 'order': order, 'dirs': list(ino.dirs.items())}, f)
    os.replace(tmp, out)
    try:
        os.unlink(stop)
    except OSError:
        pass
    return stats


def coverage(record, seeds):
    """lab 4 L4-0117: how much of an order record lies in files the SEED records did not name (so the recording launch found
    them as some earlier process left them in the page cache, not as a cold launch reads them)."""
    known = {(os.path.realpath(p)) for p in _seed_files(seeds)}
    total = unc = 0
    for e in _load_any(record):
        if len(e) != 7:
            continue
        n = sum(length for _, length in e[6])
        total += n
        if os.path.realpath(e[1]) not in known:
            unc += n
    return {'bytes': total, 'uncovered_bytes': unc, 'uncovered_frac': round(unc / total, 3) if total else 1.0}


def working_set(record: str | Path, limit: int = 10) -> dict[str, object]:
    """Rank unique recorded file ranges, kept distinct from physical disk reads."""
    files = {}
    for row in _load_any(record):
        if len(row) == 7:
            row = row[1:]
        if len(row) != 6:
            continue
        path, dev, inode, size, mtime_ns, ranges = row
        # Hard links to the same inode use the same page cache. Keep the
        # shortest name as a label and do not sum overlapping time buckets.
        names, spans = files.setdefault((dev, inode, size, mtime_ns), (set(), []))
        names.add(path)
        spans.extend((start, min(start + length, size))
                     for start, length in ranges if 0 <= start < size and length > 0)
    ranked = []
    for (_, _, size, _), (names, spans) in files.items():
        covered = sum(end - start for start, end in _merge(spans, gap=0))
        if covered:
            ranked.append({'path': min(names, key=lambda name: (len(name), name)),
                           'recorded_bytes': covered, 'file_bytes': size})
    ranked.sort(key=lambda item: (-item['recorded_bytes'], item['path']))
    return {'files': len(ranked), 'recorded_bytes': sum(item['recorded_bytes'] for item in ranked),
            'largest': ranked[:limit]}


FRESH_IDENT_MIN = 0.75   # L4-0133: share of a record's bytes


CACHE_BASE = 'dyld_sim_shared_cache_arm64'
UNCACHED_CACHE_SHARE_MAX = 0.10   # L4-0140: an uncached launch may replay a record with at most this share of cache bytes


def cache_identity(dyld_root, key):
    """lab 4 L4-0140: the identity (path, dev, inode, size, mtime_ns) of the shared cache a launch mapped: generation KEY's main
    file under DYLD_ROOT. None = unknown; 'none' = the launch ran without a cache (KEY 'none')."""
    if key == 'none':
        return 'none'
    if not key:
        return None
    path = os.path.join(os.path.realpath(dyld_root), key, CACHE_BASE)
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (path, _dev_id(st.st_dev), st.st_ino, st.st_size, st.st_mtime_ns)


def _inside(path: str, root: str, known: dict[str, bool]) -> str | None:
    """the part of PATH below the folder ROOT ('KEY/file'), None when PATH is not in it. The account's state folder has two names in a
    launch's namespace, /var/lib/frostline and its own place in the home folder, and a recorder writes either of them (_stable_paths
    prefers the second): a folder of ROOT's name counts when it is ROOT itself. KNOWN keeps the answer for each folder."""
    if path.startswith(root + '/'):
        return path[len(root) + 1:]
    name = '/' + os.path.basename(root) + '/'
    at = path.find(name)
    while at >= 0:   # the home folder itself may lie below a folder of that name
        folder, rest = path[:at + len(name)], path[at + len(name):]
        if folder not in known:
            try:
                known[folder] = os.path.samefile(folder, root)
            except OSError:
                known[folder] = False
        if known[folder]:
            return rest
        at = path.find(name, at + len(name) - 1)
    return None


def freshness(record, dyld_root, key):
    """lab 4 L4-0133: (see the module notes) stale = 'generation' when the record names shared-cache files of other generations
    and none of KEY's; 'files' when less than FRESH_IDENT_MIN of its bytes are in files whose identity still matches (an app or
    kit update in place, a rebuilt generation under the same key); None = current. A fresh record keeps ~0.95 (lab 4 t35: the
    per-launch files it names are gone after `down`)."""
    t0 = time.monotonic()
    root = os.path.realpath(dyld_root).rstrip('/')
    total = ok = cache_bytes = 0
    moved = False
    gens, ident, caches, known = {}, {}, set(), {}
    for e in _load_any(record):
        if len(e) != 7:
            continue
        n = sum(length for _, length in e[6])
        total += n
        if (inside := _inside(e[1], root, known)) is not None:
            g = inside.split('/', 1)[0]
            gens[g] = gens.get(g, 0) + n
            cache_bytes += n
        cur = ident.get(e[1], ident)   # one stat per file (a record has ~3 entries per file, one per time bucket)
        if cur is ident:
            try:
                cur = ident[e[1]] = os.stat(e[1])
            except OSError:
                cur = ident[e[1]] = None
        if cur is not None and _matches(cur, e[2:6]):
            ok += n
        if inside is not None and os.path.basename(e[1]) == CACHE_BASE:   # L4-0140: the cache file it was recorded against, with its identity
            caches.add((os.path.join(root, inside),) + tuple(e[2:6]))
            moved |= cur is None   # the installer moved the cache into the machine's store: no replay opens it by the name the record has
    ident = round(ok / total, 3) if total else 0.0
    # lab 4 L4-0140 (root note 2026-11-10): the generation test above needs KEY, and a launch that ran without the cache (lab 3
    # v48: the cache refused after a core swap) has none, so a record of the OLD cache stayed "current" while that cache's files
    # existed (MEASURED lab 3: every record, cold Wikipedia 14-15 s -> 17-18.6 s). Freshness now follows the cache the launch
    # actually mapped: its main file's identity must be the one the record names; an uncached launch must not replay cache bytes.
    cur = cache_identity(dyld_root, key)
    why_cache = None
    if cur == 'none':
        if total and cache_bytes / total > UNCACHED_CACHE_SHARE_MAX:
            why_cache = 'the launch ran without a shared cache; the record names %d MB of one' % (cache_bytes // 1000000)
    elif cur is not None:
        if not caches:
            why_cache = 'the record names no shared cache; the launch mapped %s' % key[:12]
        elif moved:
            why_cache = f'the record names the shared cache by a path that is gone; the launch mapped {key[:12]}'
        elif not any(c[0] == cur[0] and _matches(os.stat(cur[0]), c[1:]) for c in caches):
            why_cache = 'the record names another shared cache file (%s) than the one the launch mapped (%s)' % (
                ', '.join(sorted(os.path.relpath(c[0], root).split('/', 1)[0][:12] + ('' if os.path.exists(c[0]) else ' (gone)') for c in caches)), key[:12])
    try:   # L4-0140: a provisional record (add over its budget kept the warm launch's) is stale until recorded again
        with open(record, 'rb') as f:
            prov = (marshal.load(f) or {}).get('provisional')
    except (OSError, EOFError, ValueError, TypeError, AttributeError):
        prov = None
    stale = None
    if not total:
        stale = 'missing'
    elif prov:
        stale = 'provisional'
    elif key and key != 'none' and gens and not gens.get(key):
        stale = 'generation'
    elif why_cache:
        stale = 'cache'
    elif ident < FRESH_IDENT_MIN:
        stale = 'files'
    return {'stale': stale, 'bytes': total, 'ident_ok': ident, 'generations': {g[:12]: n for g, n in gens.items()},
            'key': (key or '')[:12], 'cache': why_cache, 'cache_bytes': cache_bytes,
            'ms': round((time.monotonic() - t0) * 1000, 1)}


def _covered(a, b):
    """bytes of merged ranges A (start, end) inside merged ranges B (start, end); both sorted"""
    n = j = 0
    for lo, hi in a:
        while j < len(b) and b[j][1] <= lo:
            j += 1
        k = j
        while k < len(b) and b[k][0] < hi:
            n += min(hi, b[k][1]) - max(lo, b[k][0])
            k += 1
    return n


def compare(record, prefix):
    """lab 4 L4-0134: does a launch map the set an order record names? PREFIX is the live launch's prefix: the pages its
    processes have present now (record()'s pagemap walk) against the record's ranges, per file, both without per-launch
    files (the launch's own PREFIX tree, record files that are gone).
      miss: launch bytes the record does not name (a replay of it leaves them to on-demand faults),
      unmapped: record bytes in files the launch does not map at all (a replay of it reads them for nothing).
    Fractions of the launch's and the record's bytes. A launch of the record's own configuration measures the noise floor
    (lab 4 turn 36: the thresholds in frostline.py come from it)."""
    t0 = time.monotonic()
    root = os.path.realpath(prefix).rstrip('/') + '/'

    @functools.cache
    def file(name: str) -> tuple[int, int] | None:
        """the file itself: the launch's processes and the record can have two names for it (see _inside)"""
        try:
            st = os.stat(name)
        except OSError:
            return None
        return st.st_dev, st.st_ino
    have = {}
    for name, ranges in present(launch_processes(prefix)).items():
        if not name.startswith(root):
            have.setdefault(file(name) or name, []).extend(ranges)
    have = {k: _merge(v, 0) for k, v in have.items()}   # exact pages (the record's ranges keep their replay gaps)
    rec = {}
    for e in _load_any(record):
        if len(e) == 7 and (at := file(e[1])):
            rec.setdefault(at, []).extend((s, s + n) for s, n in e[6])
    rec = {k: _merge(v, 0) for k, v in rec.items()}
    lb = miss = 0
    for name, rr in have.items():
        n = sum(b - a for a, b in rr)
        lb += n
        miss += n - _covered(rr, rec.get(name, ()))
    rb = unm = 0
    for name, rr in rec.items():
        n = sum(b - a for a, b in rr)
        rb += n
        if name not in have:
            unm += n
    return {'launch_bytes': lb, 'miss_bytes': miss, 'miss_frac': round(miss / lb, 3) if lb else 0.0,
            'record_bytes': rb, 'unmapped_bytes': unm, 'unmapped_frac': round(unm / rb, 3) if rb else 0.0,
            'files': len(have), 'ms': round((time.monotonic() - t0) * 1000, 1)}


def evict(seeds):
    n = b = 0
    for path in _seed_files(seeds):
        try:
            fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC | os.O_NONBLOCK)
        except OSError:
            continue
        try:
            st = os.fstat(fd)
            if stat.S_ISREG(st.st_mode):
                try:
                    os.fdatasync(fd)   # DONTNEED keeps dirty pages
                except OSError:
                    pass
                os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
                n += 1
                b += st.st_size
        finally:
            os.close(fd)
    return {'evicted_files': n, 'file_bytes': b}


_IOPRIO_SET = {'aarch64': 30, 'arm64': 30, 'x86_64': 251}


def _io_idle():
    """IOPRIO_CLASS_IDLE for this process (no privilege needed): the block layer dispatches the launch's own reads first"""
    nr = _IOPRIO_SET.get(os.uname().machine)
    if nr is None:
        return False
    return _libc.syscall(nr, 1, 0, 3 << 13) == 0   # IOPRIO_WHO_PROCESS, self, IOPRIO_CLASS_IDLE


class _CacheStat:
    """cachestat(2) (Linux 6.5+, syscall 451 on every architecture): whether a range is already in the page cache, without
    reading it. On a warm machine the replay then copies nothing; ENOSYS falls back to reading.
    lab 4 L4-0136: EPERM is per file (the kernel answers cachestat, like mincore, only for files the caller may write;
    MEASURED lab 4 kernel 7.0.0-azure: EPERM on a read-only file). Before, the first EPERM turned cachestat off for every file,
    so each warm launch copied its whole record (1.2-1.4 GB) out of the page cache. Now only that file is read as before.
    mincore is no substitute: for such files it reports every page resident."""
    def __init__(self):
        self.ok = True
        self.denied = set()
        self.rng = (ctypes.c_uint64 * 2)()
        self.out = (ctypes.c_uint64 * 5)()

    def resident(self, fd, start, n):
        if not self.ok or fd in self.denied:
            return False
        self.rng[0], self.rng[1] = start, n
        if _libc.syscall(451, fd, ctypes.byref(self.rng), ctypes.byref(self.out), 0) != 0:
            e = ctypes.get_errno()
            if e == 1:   # EPERM: this file only
                self.denied.add(fd)
            elif e in (38, 22):   # ENOSYS, EINVAL: unsupported here
                self.ok = False
            return False
        return self.out[0] >= (n + PAGE - 1) // PAGE

    def forget(self, fd):
        self.denied.discard(fd)

    def close(self):
        self.denied.clear()


def _name_thread(name):
    try:
        _libc.prctl(15, name.encode()[:15], 0, 0, 0)   # PR_SET_NAME: readahead I/O is attributable in traces
    except (AttributeError, OSError):
        pass


def _warm_sample(jobs):
    """lab 4 L4-0136: the resident share of WARM_SAMPLE ranges spread evenly over the record's jobs, by bytes. Each range is
    probed at its first and last page with preadv2(RWF_NOWAIT), which reads only what is already in the page cache (EAGAIN
    otherwise) and, unlike cachestat and mincore, answers for files the caller cannot write. Files whose identity changed or that
    are gone are left out, as the replay skips them. None when RWF_NOWAIT is missing."""
    limit = WARM_SKIP
    flag = getattr(os, 'RWF_NOWAIT', None)
    if not jobs or flag is None:
        return None
    tot, res, fds, buf = 0, 0, {}, bytearray(PAGE)
    step = max(1, len(jobs) // WARM_SAMPLE)
    sample = jobs[::step][:WARM_SAMPLE]
    try:
        for path, ident, start, n, _ in sample:
            if path not in fds:
                try:
                    fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
                    st = os.fstat(fd)
                    if not _matches(st, ident):
                        os.close(fd)
                        fd = None
                except OSError:
                    fd = None
                fds[path] = fd
            fd = fds[path]
            if fd is None:
                continue
            tot += n
            hit = True
            for off in sorted({start // PAGE * PAGE, (start + n - 1) // PAGE * PAGE}):
                try:
                    if os.preadv(fd, [buf], off, flag) <= 0:
                        hit = False
                except BlockingIOError:
                    hit = False
                except OSError:
                    return None   # RWF_NOWAIT not supported for this file system: no decision
                if not hit:
                    break
            if hit:
                res += n
    finally:
        for fd in fds.values():
            if fd is not None:
                os.close(fd)
    return {'resident_frac': round(res / tot, 3) if tot else 0.0, 'ranges': len(sample), 'limit': limit, 'sampled_bytes': tot}


# ---- first keyboard (lab 6, 11-24): the shared pages a first keyboard maps, recorded once per runtime and generation ------

KBD_KIND = 'first-keyboard'
# MEASURED lab 3 (11-25): profiles of 36.8-61.9 MB (the window ending at the key's echo); 115-150 MB when Settings' search work was
# in the window. A window larger than this recorded something besides a keyboard, and is not kept (REVIEW-1547 5a: 64 MiB left
# little headroom over 61.9 MB).
KBD_LIMIT = 96 << 20
KBD_GAP = 16 * PAGE   # fault-around maps 64 KiB; a smaller gap would only split reads the disk serves in one
KBD_SAMPLE_S = 0.25
KBD_KEEP = 4
KBD_NAME = re.compile(r'k[a-f0-9]{31}\.kbd\.marshal')
KITS_FILE = 'kit-generations.json'   # runtime/ui-runtime-inputs/dyld_cache.py: {kit id: {"key", "at"}} written at admission


def kbd_name(runtime: str, generation: str) -> str:
    """The profile file of one runtime receipt and one shared-cache generation."""
    return 'k' + hashlib.sha256(f'{runtime}:{generation}'.encode()).hexdigest()[:31] + '.kbd.marshal'


def kbd_rows(record: object, runtime: str, generation: str) -> tuple[list, str | None]:
    """(rows, None) when RECORD is a first-keyboard profile of RUNTIME and GENERATION within KBD_LIMIT, else ([], reason)."""
    if type(record) is not dict or record.get('version') != 2 or record.get('kind') != KBD_KIND:
        return [], 'not a first-keyboard profile'
    if record.get('runtime') != runtime:
        return [], 'another runtime'
    if record.get('generation') != generation:
        return [], 'another shared-cache generation'
    rows = record.get('order')
    if not isinstance(rows, (list, tuple)) or not rows:
        return [], 'empty'
    total = 0
    for row in rows:
        if not isinstance(row, (list, tuple)) or len(row) != 7 or type(row[6]) not in (list, tuple):
            return [], 'malformed'
        for span in row[6]:
            if type(span) not in (list, tuple) or len(span) != 2 or type(span[1]) is not int:
                return [], 'malformed'
            total += max(0, span[1])
    if total > KBD_LIMIT:
        return [], f'over the size bound ({total} > {KBD_LIMIT} bytes)'
    return list(rows), None


def kbd_current(path: str | Path, runtime: str, generation: str) -> str | None:
    """None when PATH is a usable profile of RUNTIME and GENERATION whose files still have their recorded identity, else why
    not (the capture pass records again)."""
    try:
        with open(path, 'rb') as f:
            record = marshal.load(f)
    except FileNotFoundError:
        return 'missing'
    except (OSError, EOFError, ValueError, TypeError):
        return 'unreadable'
    rows, why = kbd_rows(record, runtime, generation)
    if why:
        return why
    total = ok = 0
    for _, name, dev, ino, size, mtime, ranges in rows:
        n = sum(length for _, length in ranges)
        total += n
        try:
            st = os.stat(name)
        except OSError:
            continue
        if _same_file((st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns), (dev, ino, size, mtime)):
            ok += n
    return None if total and ok / total >= FRESH_IDENT_MIN else 'files changed'


class KeyboardWindow:
    """Pages of shared files that become present in a device's processes between start() and finish(): the processes that map
    a file below PREFIX and their descendants (record()'s set), sampled every KBD_SAMPLE_S so a mapping that comes and goes in
    the window is seen. Pages present anywhere at start() are the reference launch's own and are left out; any app's launch
    maps its own. Only files under ROOTS (the boot replay's roots) are kept: no app bundle, no per-device state."""

    def __init__(self, prefix: str | Path, roots: list[str | Path]) -> None:
        self.prefix = str(prefix)
        self.roots = [os.path.realpath(r).rstrip('/') + '/' for r in roots]
        self.ident: dict[str, tuple[int, int, int, int] | None] = {}
        self.base: dict[tuple[int, int], set[int]] = {}
        self.seen: dict[tuple[int, int], set[int]] = {}
        self.names: dict[tuple[int, int], str] = {}
        self.binds: set[tuple[str, str]] = set()
        self.samples = 0
        self.max_sample_ms = 0.0
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None
        self.t0 = 0.0

    def _snap(self) -> dict[tuple[int, int], set[int]]:
        t = time.monotonic()
        out: dict[tuple[int, int], set[int]] = {}
        self.binds.update(_bind_roots())
        for name, ranges in present(launch_processes(self.prefix)).items():
            if name not in self.ident:
                try:
                    st = os.stat(name)
                    self.ident[name] = (_dev_id(st.st_dev), st.st_ino, st.st_size, st.st_mtime_ns) if stat.S_ISREG(st.st_mode) else None
                except OSError:
                    self.ident[name] = None
            ident = self.ident[name]
            if ident is None:
                continue
            key = ident[:2]
            self.names.setdefault(key, name)
            out.setdefault(key, set()).update(start // PAGE for start, _ in ranges)
        self.samples += 1
        self.max_sample_ms = max(self.max_sample_ms, round((time.monotonic() - t) * 1000, 1))
        return out

    def _add(self, snap: dict[tuple[int, int], set[int]]) -> None:
        for key, pages in snap.items():
            self.seen.setdefault(key, set()).update(pages)

    def _run(self) -> None:
        _name_thread('fl-kbd-window')
        while not self.stop.wait(KBD_SAMPLE_S):
            self._add(self._snap())

    def start(self) -> dict[str, object]:
        self.t0 = time.monotonic()
        self.base = self._snap()
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()
        return {'processes': len(launch_processes(self.prefix)), 'files': len(self.base), 'ms': self.max_sample_ms}

    def rows(self) -> list[tuple]:
        """the window's new pages as order rows (t 0), at stable paths, inside ROOTS only"""
        rows = []
        for key, pages in self.seen.items():
            new = sorted(pages - self.base.get(key, set()))
            if not new:
                continue
            name = self.names[key]
            ident = self.ident[name]
            if ident is None:
                continue
            dev, ino, size, mtime = ident
            ranges = [(a, min(b, size) - a) for a, b in _merge([(p * PAGE, (p + 1) * PAGE) for p in new], KBD_GAP) if a < size]
            if ranges:
                rows.append((0, name, dev, ino, size, mtime, ranges))
        rows = _stable_paths(rows, self.binds)
        rows = [r for r in rows if any(os.path.realpath(r[1]).startswith(root) for root in self.roots)]
        rows.sort(key=lambda r: r[1])
        return rows

    def finish(self, out: str | Path | None, runtime: str, generation: str) -> dict[str, object]:
        """Stop sampling, take the last sample and write the profile to OUT when it is within KBD_LIMIT; else (or OUT None: the
        caller saw no keyboard) write nothing."""
        self.stop.set()
        if self.thread is not None:
            self.thread.join()
        self._add(self._snap())
        rows = self.rows()
        total = sum(n for r in rows for _, n in r[6])
        stats = {'files': len(rows), 'bytes': total, 'samples': self.samples, 'max_sample_ms': self.max_sample_ms,
                 'window_s': round(time.monotonic() - self.t0, 2),
                 'largest': [{'path': r[1], 'bytes': sum(n for _, n in r[6])}
                             for r in sorted(rows, key=lambda r: -sum(n for _, n in r[6]))[:5]]}
        if not rows:
            return dict(stats, refused='the window mapped no new shared page')
        if total > KBD_LIMIT:
            return dict(stats, refused=f'over the size bound ({total} > {KBD_LIMIT} bytes)')
        if out is None:
            return stats
        kbd_write(out, rows, runtime, generation, stats)
        return dict(stats, written=str(out))


def kbd_write(out: str | Path, rows: list, runtime: str, generation: str, stats: dict[str, object]) -> None:
    out = Path(out)
    record = {'version': 2, 'kind': KBD_KIND, 'runtime': runtime, 'generation': generation, 'recorded': time.time(),
              'stats': stats, 'order': rows}
    if kbd_rows(record, runtime, generation)[1]:
        raise ValueError('refusing to write an invalid first-keyboard profile')
    tmp = out.with_name(f'.{out.name}.{os.getpid()}.tmp')
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as f:
        marshal.dump(record, f)
    os.replace(tmp, out)
    # profiles of generations no longer admitted: keep the newest few (a rollback finds its own)
    old = sorted((p for p in out.parent.iterdir() if KBD_NAME.fullmatch(p.name) and p.name != out.name),
                 key=lambda p: p.stat().st_mtime, reverse=True)
    for p in old[KBD_KEEP - 1:]:
        try:
            p.unlink()
        except OSError:
            pass


BOOT_METADATA = 4096  # conservatively charge one page per metadata operation
BOOT_PROFILE_LIMIT = 8 << 20
BOOT_SCAN_LIMIT = 256
BOOT_INDEX_LIMIT = 1 << 20
BootIdentity = tuple[int, int, int, int]


def _same_file(a: tuple[int, ...], b: tuple[int, ...]) -> bool:
    """(dev, inode, size, mtime_ns) identities name the same file content: inode, size and mtime agree. Not the device number:
    it is the block device's enumeration, which a reboot can change (MEASURED lab 3, 11-25, Azure deallocate/start: the root
    filesystem was st_dev 2049 on one boot and 2065 on the next). With it compared, every recorded file looked changed on about
    every other boot and the boot replay read nothing. Paths are confined beneath fixed roots, so the device adds no safety."""
    return tuple(a[1:4]) == tuple(b[1:4])
BOOT_CACHE_DIRS = ('cache/runtimes', 'derived', 'protected/views')


class _OpenHow(ctypes.Structure):
    _fields_ = [('flags', ctypes.c_uint64), ('mode', ctypes.c_uint64), ('resolve', ctypes.c_uint64)]


def _beneath(fd: int, path: str, flags: int) -> int:
    # Linux ARM64 and x86_64 use syscall 437. Fail closed on a kernel without openat2.
    if os.uname().machine not in ('aarch64', 'x86_64'):
        raise OSError('openat2 unavailable on this architecture')
    how = _OpenHow(flags | os.O_NOFOLLOW | os.O_CLOEXEC, 0, 0x08 | 0x04)  # BENEATH | NO_SYMLINKS
    libc = ctypes.CDLL(None, use_errno=True)
    result = libc.syscall(437, fd, ctypes.c_char_p(os.fsencode(path)), ctypes.byref(how), ctypes.sizeof(how))
    if result < 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), path)
    return result


def _boot_file(anchor: int, path: Path) -> int:
    fd = _beneath(anchor, str(path).lstrip('/'), os.O_PATH)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid not in (0, os.getuid()):
            raise ValueError('boot replay requires an owned regular file')
        # Reopen the pinned regular inode. The original path is never resolved again.
        return os.open(f'/proc/self/fd/{fd}', os.O_RDONLY | os.O_CLOEXEC)
    finally:
        os.close(fd)


def _boot_entry(row: object, roots: list[Path]) -> tuple[Path, BootIdentity, list | tuple] | None:
    if not isinstance(row, (list, tuple)) or len(row) != 7:
        return None
    _, path, dev, ino, size, mtime, ranges = row
    if (type(path) is not str or len(path) > 4096 or not path.startswith('/')
            or '\0' in path or any(part in ('', '.', '..') for part in path[1:].split('/'))
            or not all(type(n) is int and 0 <= n < 2**64 for n in (dev, ino, size, mtime))
            or type(ranges) not in (list, tuple)):
        return None
    path = Path(path)
    if any(path != root and path.is_relative_to(root) for root in roots):
        return path, (dev, ino, size, mtime), ranges
    return None


def boot_replay(state: Path, kit: Path | None = None) -> dict[str, object]:
    """Replay the first-keyboard profile, then the newest current launch record, for the shared-cache generation the active kit
    admitted, against securely opened runtime files."""
    from concurrent.futures import ThreadPoolExecutor

    started = time.monotonic()
    end = started + DEADLINE
    left = BUDGET
    guard = threading.Lock()
    directory = state / 'protected/readahead'
    anchor = os.open('/', os.O_PATH | os.O_DIRECTORY)

    def charge(size: int) -> bool:
        nonlocal left
        with guard:
            if time.monotonic() >= end or size > left:
                return False
            left -= size
            return True

    def metadata(path: Path, cap: int) -> bytes:
        if not charge(BOOT_METADATA * len(path.parts)):
            raise ValueError('metadata budget exhausted')
        with os.fdopen(_boot_file(anchor, path), 'rb') as stream:
            size = os.fstat(stream.fileno()).st_size
            if size > cap or not charge(size):
                raise ValueError('profile exceeds budget')
            return stream.read(size)

    def identity(fd: int) -> BootIdentity:
        st = os.fstat(fd)
        return st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns

    try:
        try:
            # lab 6 (11-24): the generation the ACTIVE kit admitted (the native runner's admission index, keyed by the kit's
            # manifest digest), not the set of values in .gen-last.json: that maps every variant ever launched (MEASURED lab 6:
            # 34 entries, nine generations), so a one-value test skipped every boot.
            if kit is None:
                raise ValueError('no kit')
            kit_id = 'manifest:' + hashlib.sha256(metadata(kit / 'KIT-MANIFEST.sha256', BOOT_PROFILE_LIMIT)).hexdigest()
            generation = json.loads(metadata(state / 'protected/dyld' / KITS_FILE, BOOT_INDEX_LIMIT))[kit_id]['key']
            if not isinstance(generation, str) or not re.fullmatch(r'[a-f0-9]{64}', generation):
                raise ValueError('invalid generation')
            runtime = json.loads(metadata(state / 'machine.json', BOOT_INDEX_LIMIT))['runtime_base']['receipt_sha256']
            if not isinstance(runtime, str) or not re.fullmatch(r'[a-f0-9]{64}', runtime):
                raise ValueError('invalid runtime receipt')
            cache = state / 'protected/dyld' / generation
            main = cache / CACHE_BASE
            if not charge(BOOT_METADATA * len(main.parts)):
                return {'skipped': 'budget exhausted'}
            fd = _boot_file(anchor, main)
            try:
                cache_ident = identity(fd)
            finally:
                os.close(fd)
            lock_path = state / 'LAUNCH.lock'
            if not charge(BOOT_METADATA * len(lock_path.parts)):
                return {'skipped': 'budget exhausted'}
            lock = _boot_file(anchor, lock_path)
        except (OSError, ValueError, TypeError, AttributeError, KeyError, IndexError):
            return {'skipped': 'no admitted shared cache'}

        def idle() -> bool:
            with guard:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return False
                fcntl.flock(lock, fcntl.LOCK_UN)
                return True

        def jobs(rows: list) -> Iterator[tuple[Path, BootIdentity, int, int]]:
            for row in rows:
                if not charge(BOOT_METADATA):
                    return
                item = _boot_entry(row, roots)
                if item is None:
                    continue
                path, expected, ranges = item
                for span in ranges:
                    if not charge(BOOT_METADATA):
                        return
                    if (type(span) not in (list, tuple) or len(span) != 2
                            or any(type(n) is not int for n in span)):
                        continue
                    offset, length = span
                    if offset < 0 or length <= 0 or offset + length > expected[2]:
                        continue
                    while length:
                        n = min(length, CHUNK)
                        if not charge(n + BOOT_METADATA * len(path.parts)):
                            return
                        yield path, expected, offset, n
                        offset += n
                        length -= n

        def run(rows: list) -> int:
            pending = jobs(rows)
            dispatch = threading.Lock()

            def worker() -> int:
                read = 0
                while True:
                    with dispatch:
                        job = next(pending, None)
                    if job is None or time.monotonic() >= end:
                        return read
                    path, expected, offset, n = job
                    try:
                        fd = _boot_file(anchor, path)
                        try:
                            if not _same_file(identity(fd), expected):
                                continue
                            if time.monotonic() >= end or not idle():
                                return read
                            read += len(os.pread(fd, n, offset))
                        finally:
                            os.close(fd)
                    except (OSError, ValueError):
                        continue

            with ThreadPoolExecutor(max_workers=min(QD, 8)) as pool:
                return sum(pool.map(lambda _: worker(), range(min(QD, 8))))

        try:
            if not idle():
                return {'skipped': 'foreground launch'}
            roots = [cache] + [state / path for path in BOOT_CACHE_DIRS]
            if kit is not None:
                roots.append(kit)

            # lab 6: the first keyboard's shared pages first. They are small and the first key needs them; the launch record
            # below can be a gigabyte and finishes a minute after boot (MEASURED lab 6: 1.35-1.41 GB, 47-80 s).
            keyboard: dict[str, object]
            try:
                name = kbd_name(runtime, generation)
                kbd, why = kbd_rows(marshal.loads(metadata(directory / name, BOOT_PROFILE_LIMIT)), runtime, generation)
            except FileNotFoundError:
                kbd, why = [], 'missing'
            except (OSError, ValueError, EOFError, TypeError, RecursionError):
                kbd, why = [], 'unreadable'
            if why:
                keyboard = {'skipped': why}
            else:
                got = run(kbd)
                keyboard = {'read_bytes': got, 'profile_bytes': sum(n for r in kbd for _, n in r[6]),
                            'finished_s': round(time.monotonic() - started, 3), 'uptime_s': _uptime()}

            for _, name in sorted(_order_candidates(anchor, directory, charge), reverse=True)[:4]:
                try:
                    record = marshal.loads(metadata(directory / name, BOOT_PROFILE_LIMIT))
                    if type(record) is not dict or record.get('version') != 2 or record.get('provisional'):
                        continue
                    rows = record.get('order')
                    if type(rows) not in (list, tuple):
                        continue
                    for row in rows:
                        if not charge(BOOT_METADATA):
                            return {'mode': 'boot', 'keyboard': keyboard, 'launch': {'skipped': 'budget exhausted'},
                                    'read_bytes': keyboard.get('read_bytes', 0), 'charged_bytes': BUDGET - left}
                        item = _boot_entry(row, roots)
                        if item is not None and item[0] == main and _same_file(item[1], cache_ident):
                            break
                    else:
                        continue
                except (OSError, ValueError, EOFError, TypeError, RecursionError):
                    continue
                launch = {'read_bytes': run(rows), 'finished_s': round(time.monotonic() - started, 3)}
                break
            else:
                launch = {'skipped': 'no current order record'}
            return {'mode': 'boot', 'keyboard': keyboard, 'launch': launch,
                    'read_bytes': sum(int(str(part.get('read_bytes', 0))) for part in (keyboard, launch)),
                    'charged_bytes': BUDGET - left}
        finally:
            os.close(lock)
    except (OSError, ValueError):
        return {'skipped': 'unavailable boot replay inputs'}
    finally:
        os.close(anchor)


def _order_candidates(anchor: int, directory: Path, charge: Callable[[int], bool]) -> list[tuple[int, str]]:
    candidates = []
    dfd = _beneath(anchor, str(directory).lstrip('/'), os.O_RDONLY | os.O_DIRECTORY)
    try:
        with os.scandir(dfd) as entries:
            for i, candidate in enumerate(entries):
                if i >= BOOT_SCAN_LIMIT or not charge(BOOT_METADATA):
                    break
                if re.fullmatch(r'o[a-f0-9]{31}\.order\.marshal', candidate.name):
                    try:
                        candidates.append((candidate.stat(follow_symlinks=False).st_mtime_ns, candidate.name))
                    except OSError:
                        continue
    finally:
        os.close(dfd)
    return candidates


def _uptime() -> float | None:
    try:
        with open('/proc/uptime') as f:
            return round(float(f.read().split()[0]), 2)
    except (OSError, ValueError, IndexError):
        return None


def replay_order(directory, key, v1key, gen_dir=None):
    t0 = time.monotonic()
    other_gen = 0
    idle = _io_idle()
    order = _load_any(Path(directory) / (key + '.order.marshal'))
    if not order:
        return dict(replay(directory, v1key), mode='v1')
    # time buckets keep first-touch order; inside a bucket, file and offset order (fewer seeks)
    order = sorted(order, key=lambda e: (e[0] // BUCKET_MS, e[1], e[6][0][0] if e[6] else 0))
    jobs = []
    gen_root, gen = os.path.split(gen_dir.rstrip('/')) if gen_dir else (None, None)
    known = {}
    for tt, path, dev, inode, size, mtime_ns, ranges in order:
        inside = _inside(path, gen_root, known) if gen_root else None
        if inside is not None and inside.split('/', 1)[0] != gen:   # L4-0133: another generation's cache
            other_gen += sum(length for _, length in ranges)
            continue
        for start, length in ranges:
            while length > 0:
                n = min(length, CHUNK)
                jobs.append((path, (dev, inode, size, mtime_ns), start, n, tt))
                start += n
                length -= n
    warm = _warm_sample(jobs)
    if warm and warm['sampled_bytes'] and warm['resident_frac'] >= warm['limit']:
        return {'mode': 'order', 'warm_skip': True, 'jobs': len(jobs), 'sample': warm, 'other_generation_bytes': other_gen,
                'seconds': round(time.monotonic() - t0, 3)}
    lock = threading.Lock()
    state = {'next': 0, 'bytes': 0, 'skipped': set(), 'fds': {}, 'budget': BUDGET, 'uncached': 0, 'resident': 0}
    import resource
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    try:   # this helper's own limit (one descriptor per recorded file); never another process's
        want = hard if hard != resource.RLIM_INFINITY else 65536
        if soft != resource.RLIM_INFINITY and soft < want:
            resource.setrlimit(resource.RLIMIT_NOFILE, (min(want, 65536), hard))
            soft = min(want, 65536)
    except (ValueError, OSError):
        pass
    cap = max(16, (soft if soft != resource.RLIM_INFINITY else 65536) - 64)

    def fd_for(path, ident):
        """(fd, cached); an uncached fd is closed by the caller after its one read"""
        with lock:
            if path in state['skipped']:
                return None, False
            fd = state['fds'].get(path)
            if fd is not None:
                return fd, True
            try:
                fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
                s = os.fstat(fd)
                if not _matches(s, ident):
                    os.close(fd)
                    state['skipped'].add(path)
                    return None, False
                os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_RANDOM)   # read exactly the recorded ranges
            except OSError:
                state['skipped'].add(path)
                return None, False
            if len(state['fds']) < cap:
                state['fds'][path] = fd
                return fd, True
            state['uncached'] += 1
            return fd, False

    def worker():
        cs = _CacheStat()
        try:
            _worker(cs)
        finally:
            cs.close()

    def _worker(cs):
        _name_thread('fl-readahead')
        buf = bytearray(CHUNK)
        while True:
            with lock:
                i = state['next']
                if i >= len(jobs) or state['budget'] <= 0 or time.monotonic() - t0 > DEADLINE:
                    return
                state['next'] = i + 1
            path, ident, start, n, _ = jobs[i]
            fd, cached = fd_for(path, ident)
            if fd is None:
                continue
            try:
                if cs.resident(fd, start, n):
                    with lock:
                        state['resident'] += n
                    got = 0
                else:
                    got = os.preadv(fd, [memoryview(buf)[:n]], start)
            except OSError:
                got = 0
            if not cached:
                cs.forget(fd)
                os.close(fd)
            with lock:
                state['bytes'] += got
                state['budget'] -= got

    # lab 4 L4-0081: filesystem metadata. After a drop the launch's own stat()/readdir() walks (verdicts, view and cache
    # admission, git) read inode tables and directory blocks one 4 KiB block at a time (MEASURED: ~130 MB of block-device
    # cache in run.py's preparation). A few threads lstat every entry of the directories the recording launch touched, in
    # first-seen order, so those blocks arrive at queue depth > 1. Metadata only: no file content is read here.
    try:
        with open(Path(directory) / (key + '.order.marshal'), 'rb') as f:
            dirs = marshal.load(f).get('dirs') or []
    except (OSError, EOFError, ValueError, TypeError, AttributeError):
        dirs = []
    dirs = sorted(((d, 0) if isinstance(d, str) else (d[0], d[1] or 0) for d in dirs), key=lambda x: x[1])
    meta = {'next': 0, 'entries': 0}
    # a directory is walked once the data replay has reached its first-seen time (MEASURED: walking them all at once
    # competes with the CLI phase's own reads)
    job_t = [j[4] for j in jobs]

    def meta_worker():
        _name_thread('fl-readahead-md')
        while True:
            with lock:
                i = meta['next']
                if i >= len(dirs) or time.monotonic() - t0 > DEADLINE:
                    return
                done = state['next'] >= len(jobs)
                reached = job_t[min(state['next'], len(jobs) - 1)] if jobs else 1 << 62
                if not done and dirs[i][1] > reached + META_LEAD_MS:
                    wait = True
                else:
                    wait = False
                    meta['next'] = i + 1
            if wait:
                time.sleep(0.01)
                continue
            n = 0
            try:
                with os.scandir(dirs[i][0]) as it:
                    for e in it:
                        try:
                            e.stat(follow_symlinks=False)
                            n += 1
                        except OSError:
                            pass
            except OSError:
                pass
            with lock:
                meta['entries'] += n

    threads = [threading.Thread(target=meta_worker, daemon=True) for _ in range(META_THREADS)]
    threads += [threading.Thread(target=worker, daemon=True) for _ in range(QD)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    for fd in state['fds'].values():
        os.close(fd)
    return {'mode': 'order', 'read_bytes': state['bytes'], 'jobs': len(jobs), 'skipped_files': len(state['skipped']),
            'qd': QD, 'chunk': CHUNK, 'io_idle': idle, 'uncached_opens': state['uncached'], 'already_resident_bytes': state['resident'], 'warm_sample': warm, 'meta_dirs': len(dirs), 'meta_entries': meta['entries'], 'other_generation_bytes': other_gen, 'seconds': round(time.monotonic() - t0, 3)}


def main():
    cmd = sys.argv[1]
    if cmd == 'record':
        os.nice(19)
        print(json.dumps(record(launch_processes(sys.argv[3]), sys.argv[2])))
    elif cmd == 'replay':
        os.nice(19)
        print(json.dumps(replay(sys.argv[2], sys.argv[3])), flush=True)
    elif cmd == 'replay-order':   # L4-0081
        os.nice(10)
        print(json.dumps(replay_order(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5] if len(sys.argv) > 5 else None)), flush=True)
    elif cmd == 'trace':   # L4-0081
        # L4-0139: nice 10 (the launch's own priority), not 19: a nice 19 host job starved the tracer's samples and its stop
        # (an add's recording waits for the tracer).
        os.nice(10)
        print(json.dumps(trace(sys.argv[2], sys.argv[3], sys.argv[4:])), flush=True)
    elif cmd == 'coverage':   # L4-0117
        print(json.dumps(coverage(sys.argv[2], sys.argv[3:])), flush=True)
    elif cmd == 'boot-replay':
        import signal
        signal.signal(signal.SIGALRM, signal.SIG_DFL)
        signal.setitimer(signal.ITIMER_REAL, DEADLINE + HARD_GRACE)
        # the active kit is a symlink to its versioned directory; the beneath-lookups refuse symlinks, so resolve it once here
        print(json.dumps(boot_replay(Path(sys.argv[2]), Path(os.path.realpath(sys.argv[3])))), flush=True)
    elif cmd == 'working-set':
        print(json.dumps(working_set(sys.argv[2])), flush=True)
    elif cmd == 'fresh':   # L4-0133
        print(json.dumps(freshness(sys.argv[2], sys.argv[3], sys.argv[4] if len(sys.argv) > 4 else None)), flush=True)
    elif cmd == 'compare':   # L4-0134
        print(json.dumps(compare(sys.argv[2], sys.argv[3])), flush=True)
    elif cmd == 'evict':   # L4-0081
        print(json.dumps(evict(sys.argv[2:])), flush=True)
    else:
        raise SystemExit(__doc__)


if __name__ == '__main__':
    main()
