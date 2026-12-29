"""canon4.8 (P80): launch-time cache for the sealed runtime base layer (lab 2 P77 base_layer.py + resource_view.py).

Every launch with --runtime-base-layer paid ~33 s before darlingserver started (MEASURED canon4.8 offline: base_layer.verify
23.4 s = inventory decode + lstat walk + stat digest of 727,770 entries; resource_view._layer_plan 9.6 s), lab 2 saw ~37 s.

The cache keeps lab 2's checks and makes repeats cheap:
  fingerprint = sha256 over `find RuntimeRoot -printf '%P\\0%y\\0%m\\0%s\\0%T@\\0%i\\0%l\\n'` (path, type, mode, size,
                mtime with ns, inode, link text of every entry; the same fields as base_layer's stat digest) + the sha256
                of receipt.json and inventory.jsonl.xz + the directory's own listing
  verify key    = sha256(receipt pin, base_layer.py sha256, fingerprint)
  plan key      = sha256(verify key, resource_view.py sha256, composed runtime root path + its lstat walk digest)
canon4.10 (P97): launches key the cache on a fast key and check the rest incrementally (see below).
A miss runs the real base_layer.verify (and _layer_plan) and stores the result (marshal: data only, no code) under
DIR/<key>.verify / <key>.plan, written atomically. A hit returns the stored result, marked cache='hit', with the
fingerprint seconds. Any change to any layer entry's metadata changes the fingerprint and forces the full verify.

lab 4 L4-0048: after a page-cache drop the fingerprint was the launch (MEASURED: find 72.8 s cold, 2.7 s warm; first UI
114 s). Two changes:
  1. fingerprint v2 walks the layer with parallel processes (MEASURED 16.8 s cold, 1.2 s warm) over the same fields
     (path, type, permission bits, size, mtime_ns, inode, link text) in canonical sorted order; the key changes once.
  2. custody: when the layer directory, this cache and the verdict store are all outside every guest-writable root,
     a launch may reuse the last full fingerprint without walking (custody_verify). The custody record binds the
     receipt pin, both module digests, the fingerprint and the kernel identity (mode, dev, inode, size, mtime_ns,
     ctime_ns) of the layer directory, receipt, inventory, RuntimeRoot and every directory down to CUSTODY_DEPTH.
     The full fingerprint then runs in the background at low priority; a difference revokes the custody record,
     writes a revocation file and calls the launch's revoke callback (the runner stops the app). A custody record
     older than verdicts.MAX_AGE_S is ignored. Lab 4 MEASURED that guests could reach the old layer location (it sat
     inside the guest-writable tmp root), so custody is refused there and the full fingerprint runs.
What custody lets past until the background walk finishes (seconds warm, about a minute cold): a change by a non-guest
process of this user, or by root, to an entry below CUSTODY_DEPTH that leaves those directories' identities alone (an
in-place chmod/utime or data write of an existing layer file). Guests cannot write the layer (Landlock) once it is
outside their roots. Bit rot is outside every stat check here (base_layer verify --deep).

coldstart (first start after a boot): what is verified, and when. Nothing below is weaker than before, except as stated.
  custody hit (no walk)   the record is younger than min(MAX_AGE_S, CUSTODY_SYNC_MAX_AGE_S = 6 h), names this receipt and these two
                          modules, and the kernel identity of the layer directory, receipt, inventory and every RuntimeRoot
                          directory down to depth 2 equals the recorded one. The device in that identity is the file system's
                          verdicts.device_token (the UUID-derived statfs id on ext4/btrfs/f2fs), not st_dev: a reboot that
                          enumerates the disks in another order renumbers st_dev and used to refuse a valid record, so the first
                          start after such a boot walked all 727,771 entries (135 s on a 500 IOPS disk). A full walk still
                          runs in the background after CUSTODY_CHECK_DELAY_S, at most once per CUSTODY_RECHECK_S.
  stale record (older than 6 h, otherwise valid: same receipt, modules, kernel identities and file system; younger than 7 days)
                          renewed from the seal (see STALE_* below): the fast key and one rotating slice (1/32 of the entries,
                          threaded, inode order; a 1/8 sample of it) must equal the seal's, then the launch is admitted and the full walk runs in the
                          background after 20 s; a disagreement revokes the record and stops the app. This is the one place the
                          change admits something the synchronous walk did not (a change of an entry outside the slice, until the
                          walk completes, at most 10 minutes after the launch: see STALE_WINDOW_S).
                          FROSTLINE_CUSTODY_STALE=sync restores the synchronous walk.
  miss (no record, older than 7 days, another receipt/module/identity, another file system, no matching seal, a seal check that
        disagrees, or force_full)
                          the full walk runs BEFORE the launch is admitted, as before, now with the fork pool in 12-14 s warm
                          (107 s on a 500 IOPS disk after a deallocate) instead of a serial find (127 s).
                          Its fingerprint (one value: the seal's, custody's and the background check's)
                          names the stored base_layer.verify result: unchanged entries = the result recorded for exactly these
                          metadata, any changed entry = another key = base_layer.verify runs and may refuse.
                          FROSTLINE_CUSTODY_REVERIFY=1 runs base_layer.verify on every miss, as before.
  not recorded            the custody record is written only if the kernel identities read before the walk equal those read after it.
  unchanged               the 6 h bound, the hourly background walk, revocation, the fast seal + 1/32 slice path (taken only when
                          custody is refused, e.g. a guest-writable layer directory), no content hashing.
"""
import hashlib
import json
import marshal
import os
from pathlib import Path
import queue
import stat
import subprocess
import sys
import threading
import time

VERSION = 1
FINGERPRINT_VERSION = 2
CUSTODY_DEPTH = 2


def _module_id(module, module_path, directory):
    """The module's identity in cache keys for the layer in DIRECTORY: its file hash, plus the digest of the pins of that layer's own runtime
    (the receipt names it, and the receipt's digest is in every key), so a verdict never outlives a change of either."""
    digest = _sha(module_path)
    if not hasattr(module, 'pins_digest'):
        return digest
    build = json.loads((Path(directory) / 'receipt.json').read_text()).get('runtime_build')
    return hashlib.sha256(('%s\n%s' % (digest, module.pins_digest(build))).encode()).hexdigest()


def custody_modules(module, module_path, directory):
    """The module identities a custody record stores (base_layer with its pins digest, this file); the writer and
    frostline setup's install-time refresh both use this (#1255 review R6)."""
    return (_module_id(module, module_path, directory), _sha(__file__))


def _sha(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for b in iter(lambda: f.read(1 << 22), b''):
            h.update(b)
    return h.hexdigest()


def _entry_line(rel, st, full):
    import stat as st_
    m = st.st_mode
    kind = 'd' if st_.S_ISDIR(m) else 'l' if st_.S_ISLNK(m) else 'f' if st_.S_ISREG(m) else '?'
    link = os.readlink(full) if kind == 'l' else ''
    return kind, '%s\0%s\0%o\0%d\0%d\0%d\0%s\n' % (rel, kind, m & 0o7777, st.st_size, st.st_mtime_ns, st.st_ino, link)


class _Pacer:
    """A token bucket shared by the walk's forked workers, in entries: it paces the walk to finish `seconds` from now. The rate is
    what is left over the time that is left, so a walk the disk holds back speeds up by itself, and one that is behind or past the
    target is not slowed at all. Every launch's own reads get the disk the walk leaves."""
    BURST_S = 0.5
    BATCH = 256   # entries a worker walks before it accounts for them: a folder holds about ten, and a sleep for each of them was most of the
    #               walk's processor time (MEASURED iOS 27.2, 819,849 entries over 420 s: 12.7 s, in batches 6.3 s)

    def __init__(self, entries, seconds, clock=time.monotonic, sleep=time.sleep):
        import multiprocessing
        context = multiprocessing.get_context('fork')
        self.entries, self.clock, self.sleep = entries, clock, sleep
        self.deadline = clock() + seconds
        self.done, self.next = context.Value('q', 0, lock=False), context.Value('d', 0.0, lock=False)
        self.lock = context.Lock()
        self.held = 0   # this worker's own entries, not yet accounted for (each worker is a fork)

    def walked(self, count):
        """`count` more entries walked by this worker; a batch of them is taken from the bucket at once"""
        self.held += count
        if self.held < self.BATCH:
            return 0.0
        held, self.held = self.held, 0
        return self.take(held)

    def take(self, count):
        """account for `count` entries just walked; sleeps while the walk is ahead of its schedule. Returns the seconds slept."""
        with self.lock:
            now = self.clock()
            left, remaining = self.deadline - now, self.entries - self.done.value
            self.done.value += count
            if left <= 0 or remaining <= 0:
                return 0.0
            start = max(self.next.value, now - self.BURST_S)
            self.next.value = start + count * left / remaining
        wait = start - now
        if wait <= 0:
            return 0.0
        self.sleep(wait)
        return wait


WALK_ALONE_S, WALK_HANDS = 2.0, 32   # how long one reader goes on alone, and how many share what is left then: names that are in memory are read by then
_PACER = None   # set before the walk's pool forks; its workers inherit it


def _subtree(task):
    """One task of the walk: the folders of a subtree REL that this worker reads. A whole subtree (FOLDERS None) comes back as its digest. One
    that is not over after WALK_ALONE_S comes back as its lines and the folders that are left, which the parent gives to all workers: iOS
    27.2 has most of its entries in one subtree, and one reader took minutes for it on a cloud machine's network disk while the others stood."""
    root, rel, collect, folders = task
    lines, stack, began = [], [rel] if folders is None else list(folders), time.monotonic()
    while stack:
        d = stack.pop()
        walked = len(lines)
        with os.scandir(os.path.join(root, d)) as it:
            for e in it:
                p = d + '/' + e.name
                kind, line = _entry_line(p, e.stat(follow_symlinks=False), e.path)
                lines.append(line)
                if kind == 'd':
                    stack.append(p)
        if _PACER is not None:
            _PACER.walked(len(lines) - walked)
        elif time.monotonic() - began > WALK_ALONE_S:
            break
    if stack or folders is not None:
        return rel, None, len(lines), lines, stack
    return rel, _digest_of(lines), len(lines), (lines if collect else None), stack


def _digest_of(lines):
    """the digest of one subtree's lines, which come in any order"""
    lines.sort()
    h = hashlib.sha256()
    for line in lines:
        h.update(line.encode('utf-8', 'surrogateescape'))
    return h.hexdigest()


def _shared_walk(pool, root, tasks, collect, processes):
    """[(subtree, digest, entries, its lines or None)] of all TASKS: a subtree that one worker cannot read in time goes on in pieces"""
    parts, begun, waiting, answers = [], {}, 0, queue.SimpleQueue()

    def take(part):
        rel, digest, count, lines, left = part
        if digest is not None:
            parts.append((rel, digest, count, lines))
            return 0
        begun.setdefault(rel, []).extend(lines)
        size = max(1, len(left) // processes)
        pieces = [left[i:i + size] for i in range(0, len(left), size)]
        for piece in pieces:
            pool.apply_async(_subtree, ((root, rel, collect, piece),), callback=answers.put, error_callback=answers.put)
        return len(pieces)

    for part in pool.imap_unordered(_subtree, tasks, chunksize=4):
        waiting += take(part)
    while waiting:
        part = answers.get()
        if isinstance(part, BaseException):
            raise part
        waiting += take(part) - 1
    parts += [(rel, _digest_of(lines), len(lines), lines if collect else None) for rel, lines in begun.items()]
    return sorted(parts, key=lambda part: part[0])


def walk_digest(root, processes=None, split_depth=3, collect=False, pace=None):
    """(sha256, entries) over root ('') and every entry below it, in canonical order; fork pool of processes.
    collect=True returns (sha256, entries, lines): every entry's line, in no particular order, for sealing (coldstart: the
    seal's lines used to come from a second, serial `find` that took 132 s of the first start after a boot).
    pace=(entries, seconds): walk about `entries` entries no faster than needed to finish in `seconds` (_Pacer)."""
    global _PACER
    import multiprocessing
    _PACER = _Pacer(*pace) if pace else None
    root = str(root)
    # IO concurrency, not CPU: the walk is metadata-read bound when cold (MEASURED lab 4: 8 processes 39 s,
    # 16 -> 19.4 s, 48 -> 16.8 s cold; warm 1.2-2.1 s for 8-16)
    processes = processes or min(48, max(16, 4 * len(os.sched_getaffinity(0))))
    top, frontier = [_entry_line('', os.lstat(root), root)[1]], ['']
    for _ in range(split_depth):
        nxt = []
        for d in frontier:
            with os.scandir(os.path.join(root, d) if d else root) as it:
                for e in it:
                    p = d + '/' + e.name if d else e.name
                    kind, line = _entry_line(p, e.stat(follow_symlinks=False), e.path)
                    top.append(line)
                    if kind == 'd':
                        nxt.append(p)
        frontier = nxt
    with multiprocessing.get_context('fork').Pool(processes) as pool:
        parts = _shared_walk(pool, root, [(root, d, collect, None) for d in frontier], collect, processes)
    h = hashlib.sha256()
    top.sort()
    for line in top:
        h.update(line.encode('utf-8', 'surrogateescape'))
    n = len(top)
    for rel, digest, count, _ in parts:
        h.update(('%s %s %d\n' % (rel, digest, count)).encode('utf-8', 'surrogateescape'))
        n += count
    if collect:
        lines = [line[:-1] for line in top]
        for part in parts:
            lines.extend(line[:-1] for line in part[3])
        return h.hexdigest(), n, lines
    return h.hexdigest(), n


def _fingerprint_local(directory, processes=None, lines_path=None, pace=None):
    d = Path(directory)
    h = hashlib.sha256()
    h.update(('v%d.%d\n' % (VERSION, FINGERPRINT_VERSION)).encode())
    h.update(('path %s\n' % d.resolve(strict=True)).encode())   # the cached record names this directory's paths
    h.update(('\n'.join(sorted(os.listdir(d))) + '\n').encode())
    for name in ('receipt.json', 'inventory.jsonl.xz'):
        h.update((name + ' ' + _sha(d / name) + '\n').encode())
    if lines_path:
        digest, n, lines = walk_digest(d / 'RuntimeRoot', processes, collect=True)
        _store(Path(lines_path), lines)
    else:
        digest, n = walk_digest(d / 'RuntimeRoot', processes, pace=pace)
    h.update(('RuntimeRoot %s %d\n' % (digest, n)).encode())
    return h.hexdigest(), n


def fingerprint(directory, processes=None, nice=0, ionice_idle=False, lines_path=None, pace=None, timeout=1800):
    """the v2 fingerprint from a fresh single-threaded interpreter (its fork pool never forks the caller's threads);
    lines_path: the walker also stores every entry's line there (marshal), for sealing."""
    argv = [os.sys.executable, '-B', '-I', str(Path(__file__).resolve()), 'fingerprint', str(Path(directory))]
    if processes:
        argv += ['--processes', str(processes)]
    if lines_path:
        argv += ['--lines', str(lines_path)]
    if pace:
        argv += ['--pace-entries', str(int(pace[0])), '--pace-seconds', '%.1f' % pace[1]]
    if nice:
        argv = ['nice', '-n', str(nice)] + argv
    if ionice_idle and os.access('/usr/bin/ionice', os.X_OK):
        argv = ['/usr/bin/ionice', '-c', '3'] + argv
    out = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'}, cwd='/')
    assert out.returncode == 0, 'fingerprint over the base layer failed: ' + out.stderr[-400:]
    fp, n = out.stdout.split()
    return fp, int(n)


def _store(path, obj):
    tmp = path.with_name('.%s.%d.tmp' % (path.name, os.getpid()))
    with open(tmp, 'wb') as f:
        marshal.dump(obj, f)
    os.replace(tmp, path)


def _load(path):
    with open(path, 'rb') as f:
        return marshal.load(f)


# canon4.9 P84: a cache hit used to unmarshal the whole verified layer record (81 MB, ~1.5-2 s), although with a plan
# hit nothing reads its 727,770 'entries'. The record is now stored without them (<key>.verify) and the entries beside it
# (<key>.entries); they are loaded on first access (a plan miss). A canon4.8 .verify (entries inline) is split once.
class _LazyEntries(dict):
    def __init__(self, record, entries_path):
        super().__init__(record)
        self._entries_path = str(entries_path)

    def __missing__(self, key):
        if key != 'entries':
            raise KeyError(key)
        value = _load(Path(self._entries_path))
        self['entries'] = value
        return value


def _store_split(path, rec):
    entries_path = path.with_suffix('.entries')
    _store(entries_path, rec['entries'])
    _store(path, dict({k: v for k, v in rec.items() if k != 'entries'}, cache_version=VERSION, entries_split=True))
    return entries_path


# canon4.9 P84: the fingerprint (a find over the whole layer, ~3 s) can start when the runner starts, in a thread, so it
# overlaps the runner's earlier steps. verify() takes the prefetched result for the same directory; nothing else changes
# (base_layer_cache.after() fingerprints again at the end of the launch).
_PREFETCH = {}


# ---------------------------------------------------------------------------------------------------------------------
# canon4.10 (P97): cold start. The P80 fingerprint is a find over all 727,770 layer entries: ~3 s warm but ~50 s from a
# cold page cache (MEASURED canon4.9: --app cold 72-80 s to first frame). The layer is sealed and read-only (dirs 555,
# files 444), so the launch now keys the cache on a fast key and checks the rest incrementally:
#   fast key   = sha256(receipt.json, inventory.jsonl.xz, the layer directory listing, and mode/mtime/ctime/inode of every
#                RuntimeRoot directory down to depth 3 (12,138 of 203,402 directories; adding, removing or renaming any
#                entry at depth <= 4 changes one of them))
#   seal       = DIR/<fast>.seal: the full fingerprint and verify key last proven for this fast key, and the full find
#                output split into 32 slices (<fast>.slice-NN)
#   per launch = the fast key plus one rotating slice (1/32 of all entries, ~23k lstat) compared field by field with the
#                sealed find output; any difference drops the seal and runs the full fingerprint (P80 path) at once
#   background = a detached, nice 19 / idle-I/O full fingerprint DELAY s after the launch; a difference marks the seal bad
#                (<fast>.bad), so the next launch takes the full path; result in <fast>.bg.json
# What a hit no longer proves before launch (INFERRED risk): a metadata change below depth 3 that leaves every checked
# directory alone (a file rewritten in place after a chmod) is caught by its slice within 32 launches or by the
# background check of the same launch, and then by the next launch's full path. P80 never hashed contents either.
SLICES = 32
FAST_VERSION = 3   # 3: the sealed lines are the walk's (mtime_ns), not find's, and the fingerprint is the walk's
BG_DELAY_S = 90
SLICE_THREADS = 32
SLICE_PROBE = 512
SLICE_PROBE_S = 0.02


def fast_key(directory):
    d = Path(directory)
    h = hashlib.sha256()
    h.update(('fast v%d\n' % FAST_VERSION).encode())
    h.update(('\n'.join(sorted(os.listdir(d))) + '\n').encode())
    for name in ('receipt.json', 'inventory.jsonl.xz'):
        h.update((name + ' ' + _sha(d / name) + '\n').encode())
    # canon4.26: cwd='/' below: find exits 1 ("Failed to restore initial working directory") when the caller's working
    # directory is one the service user cannot read (an admin's 0750 home), and the setup custody record was skipped
    p = subprocess.run(['find', str(d / 'RuntimeRoot'), '-maxdepth', '3', '-type', 'd', '-printf', '%P\\0%m\\0%T@\\0%C@\\0%i\\n'],
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'}, cwd='/')
    assert p.returncode == 0, 'find over the base layer directories failed'
    h.update(p.stdout)
    return h.hexdigest(), p.stdout.count(b'\n')


def _line_now(root, rel):
    """one entry's line as the walk (walk_digest) writes it, without the newline; the sealed lines and this one must agree"""
    p = os.path.join(root, rel) if rel else root
    return _entry_line(rel, os.lstat(p), p)[1][:-1]


def _sweep_scratch(scratch, older_than_s=3600.0):
    """remove .blc-lines-* directories a killed runner left behind (each holds up to 80 MB of a walker's lines)"""
    import shutil
    try:
        for entry in os.scandir(scratch):
            if entry.name.startswith('.blc-lines-') and entry.is_dir(follow_symlinks=False) and time.time() - entry.stat(follow_symlinks=False).st_mtime > older_than_s:
                shutil.rmtree(entry.path, ignore_errors=True)
    except OSError:
        pass


def fingerprint_lines(directory, processes=None, scratch=None):
    """fingerprint() and every entry's line (str), for sealing: one parallel walk (it was a serial `find` after the fast key,
    132 s of the 150 s the first start after a boot spent authenticating the base layer on a 500 IOPS disk, MEASURED
    the board VM; the same layer walks in 12.5 s with the fork pool). The fingerprint is the one custody and the background
    check compute (it used to be a second one, so the background check could never agree with the seal).
    scratch: a directory only this user writes (the cache directory), where the walker hands the lines back."""
    import tempfile
    if scratch is not None:
        _sweep_scratch(scratch)
    with tempfile.TemporaryDirectory(prefix='.blc-lines-', dir=scratch) as tmp:
        path = Path(tmp) / 'lines'
        fp, n = fingerprint(directory, processes=processes, lines_path=path)
        lines = _load(path)
    assert len(lines) == n, 'the walk returned %d lines for %d entries' % (len(lines), n)
    return (fp, n), lines


def _seal(cache_dir, fk, fp, n, verify_key, lines):
    cache_dir = Path(cache_dir)
    for k in range(SLICES):
        _store(cache_dir / ('%s.slice-%02d' % (fk, k)), lines[k::SLICES])
    _store(cache_dir / (fk + '.seal'), {'fast_version': FAST_VERSION, 'fingerprint': fp, 'entries': n,
                                         'verify_key': verify_key, 'slices': SLICES, 'sealed_unix': int(time.time())})
    try:
        os.unlink(cache_dir / (fk + '.bad'))
    except FileNotFoundError:
        pass


def _sealed_already(cache_dir, fk, fp, key):
    """True when the seal on disk is for exactly this fingerprint and verify key and all its slices exist"""
    try:
        old = _load(Path(cache_dir) / (fk + '.seal'))
        return (old.get('fingerprint') == fp and old.get('verify_key') == key and old.get('fast_version') == FAST_VERSION
                and old.get('slices') == SLICES
                and all((Path(cache_dir) / ('%s.slice-%02d' % (fk, k))).is_file() for k in range(SLICES)))
    except (OSError, EOFError, ValueError, TypeError, AttributeError):
        return False


def _check_slice(directory, cache_dir, fk, stride=1):
    """Compares the next rotating slice with the sealed lines. Returns (k, checked, first difference or None).
    stride > 1 checks every stride-th line of that slice (offset k % stride), so a launch that cannot afford the whole slice
    (a stale record's renewal, below) still rotates through every entry over SLICES * stride launches."""
    cache_dir = Path(cache_dir)
    nxt = cache_dir / (fk + '.next')
    try:
        k = int(nxt.read_text()) % SLICES
    except (OSError, ValueError):
        k = 0
    root = str(Path(directory) / 'RuntimeRoot')
    lines = _load(cache_dir / ('%s.slice-%02d' % (fk, k)))
    if stride > 1:
        lines = lines[k % stride::stride]
    # lab 4 L4-0112: the same comparison of every slice entry, made by SLICE_THREADS threads in inode order. The slice is every
    # 32nd entry of find order, so a serial walk after a page-cache drop paid one random metadata read per entry at queue
    # depth 1 (MEASURED c414p: 22,743 entries, 7.8-9.0 s cold, 0.13 s warm). Inode order puts entries that share an inode
    # table block (and ext4's inode-table readahead) next to each other; os.lstat releases the GIL, so the reads overlap.
    # The first difference in slice order is still the one reported.
    def ino(raw):
        try:
            return int(raw.split('\0')[5])
        except (IndexError, ValueError):
            return 0

    def check(i):
        want = lines[i]
        rel = want.split('\0', 1)[0]
        try:
            now = _line_now(root, rel)
        except OSError as error:
            return '%s: %s' % (rel, error.strerror)
        return rel if now != want else None
    order = sorted(range(len(lines)), key=lambda i: ino(lines[i]))
    # serial while the entries come from the cache (threads only add GIL contention: MEASURED warm 0.13 s serial, 0.50 s on
    # 32 threads); the rest on the pool as soon as a probe of SLICE_PROBE entries runs slower than SLICE_PROBE_S
    diffs, head = {}, order[:SLICE_PROBE]
    t_probe = time.monotonic()
    for i in head:
        diffs[i] = check(i)
    rest = order[SLICE_PROBE:]
    if time.monotonic() - t_probe < SLICE_PROBE_S:
        for i in rest:
            diffs[i] = check(i)
    else:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=SLICE_THREADS) as pool:
            diffs.update(zip(rest, pool.map(check, rest, chunksize=64)))
    for i in range(len(lines)):
        if diffs[i] is not None:
            return k, len(lines), diffs[i]
    tmp = nxt.with_name('.%s.%d.tmp' % (nxt.name, os.getpid()))
    tmp.write_text(str((k + 1) % SLICES))
    os.replace(tmp, nxt)
    return k, len(lines), None


def _background(directory, cache_dir, fk, delay=BG_DELAY_S):
    """Detached idle-priority full fingerprint of the layer, compared with the seal (see the comment above)."""
    argv = ['/usr/bin/nice', '-n', '19', '/usr/bin/ionice', '-c', '3', os.sys.executable, '-B', '-I', os.path.abspath(__file__),
            'bgcheck', str(directory), str(cache_dir), fk, str(delay)]
    try:
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True, close_fds=True)
        return True
    except OSError:
        return False


def _bgcheck(directory, cache_dir, fk, delay):
    time.sleep(float(delay))
    cache_dir = Path(cache_dir)
    seal = _load(cache_dir / (fk + '.seal'))
    t0 = time.monotonic()
    fp, n = fingerprint(directory)
    ok = fp == seal['fingerprint']
    out = {'fast_key': fk, 'ok': ok, 'fingerprint': fp, 'entries': n, 'seconds': round(time.monotonic() - t0, 2),
           'finished_unix': int(time.time())}
    if not ok:
        os.replace(cache_dir / (fk + '.seal'), cache_dir / (fk + '.bad'))
    tmp = cache_dir / ('.%s.bg.json.%d.tmp' % (fk, os.getpid()))
    import json
    tmp.write_text(json.dumps(out))
    os.replace(tmp, cache_dir / (fk + '.bg.json'))


def prefetch(directory):   # canon4.10: the prefetch computes the fast key (the full fingerprint runs only on the full path)
    import threading
    d = str(Path(directory))
    box = {}

    def run():
        try:
            box['result'] = fast_key(d)
        except BaseException as error:
            box['error'] = error
    t = threading.Thread(target=run, name='base-layer-fast-key', daemon=True)
    t.start()
    _PREFETCH[d] = (t, box, time.monotonic())


def _fast(directory):
    early = _PREFETCH.pop(str(Path(directory)), None)
    if early is None:
        return fast_key(directory), None
    t, box, started = early
    t.join()
    if 'error' in box:
        raise box['error']
    return box['result'], round(time.monotonic() - started, 2)


def verify(module, module_path, directory, digest, cache_dir, force_full=False, *, read_only=False, skip_seal=False, fast_only=False, slice_stride=1):
    """base_layer.verify(directory, digest) through the cache (canon4.10 fast path, then P80/P84).
    force_full=True bypasses and invalidates any fast seal so a known mismatch never reuses a rotating slice, and runs
    base_layer.verify again whatever is stored. skip_seal=True takes the full walk without the fast path (and leaves the seal
    alone): the walk's fresh fingerprint names the stored verify record, so a layer that changed in any entry misses it.
    fast_only=True takes the fast seal path or nothing: (None, info) when it is not taken, never the full walk, and no detached
    background walk (the caller owns the background check). slice_stride: see _check_slice."""
    t0 = time.monotonic()
    cache_dir = Path(cache_dir)
    if not read_only:
        cache_dir.mkdir(parents=True, exist_ok=True)
    (fk, nd), early_s = _fast(directory)
    module_sha = _module_id(module, module_path, directory)
    info = {'fast_key': fk, 'fast_dirs': nd, 'fast_s': round(time.monotonic() - t0, 2), 'fast_prefetched_s': early_s}
    seal_path = cache_dir / (fk + '.seal')
    if not read_only and force_full and seal_path.is_file():
        try:
            os.replace(seal_path, cache_dir / (fk + '.bad'))
        except OSError:
            pass
    if not read_only and not force_full and not skip_seal and seal_path.is_file():
        seal = _load(seal_path)
        key = hashlib.sha256(('%s\n%s\n%s\n' % (digest, module_sha, seal['fingerprint'])).encode()).hexdigest()
        path = cache_dir / (key + '.verify')
        entries_path = path.with_suffix('.entries')
        if seal.get('fast_version') == FAST_VERSION and key == seal['verify_key'] and path.is_file() and entries_path.is_file():
            t1 = time.monotonic()
            k, checked, diff = _check_slice(directory, cache_dir, fk, slice_stride)
            info.update(slice=k, slice_entries=checked, slice_s=round(time.monotonic() - t1, 2))
            rec = _load(path)
            if diff is None and rec.get('receipt_sha256') == digest and rec.get('cache_version') == VERSION:
                rec.pop('cache_version', None)
                rec.pop('entries_split', None)
                info.update(fingerprint=seal['fingerprint'], fingerprint_entries=seal['entries'], key=key, cache='hit',
                            mode='fast', entries='lazy', seconds=round(time.monotonic() - t0, 2),
                            background=None if fast_only else _background(directory, cache_dir, fk))
                return _LazyEntries({k2: v for k2, v in rec.items() if k2 != 'entries'}, entries_path), info
            info['slice_difference'] = diff
            os.replace(seal_path, cache_dir / (fk + '.bad'))
    if fast_only:
        return None, info
    # full path: the P80 fingerprint (now with its lines, for the seal), then the P80/P84 verify cache
    t1 = time.monotonic()
    (fp, n), lines = fingerprint_lines(directory, scratch=None if read_only else cache_dir)
    key = hashlib.sha256(('%s\n%s\n%s\n' % (digest, module_sha, fp)).encode()).hexdigest()
    info.update(fingerprint=fp, fingerprint_entries=n, fingerprint_s=round(time.monotonic() - t1, 2), key=key, mode='full')
    path = cache_dir / (key + '.verify')
    rec = None
    if not force_full and path.is_file():
        old = _load(path)
        if old.get('receipt_sha256') == digest and old.get('cache_version') == VERSION:
            if 'entries' in old and not read_only:
                _store_split(path, old)
            entries_path = path.with_suffix('.entries')
            if entries_path.is_file():
                old.pop('cache_version', None)
                old.pop('entries_split', None)
                rec = _LazyEntries({k2: v for k2, v in old.items() if k2 != 'entries'}, entries_path)
                info.update(cache='hit', entries='lazy')
    if rec is None:
        rec = module.verify(directory, digest)
        assert len(rec['entries']) + 1 == n, 'fingerprint entry count differs from the verified layer'
        if not read_only:
            _store_split(path, rec)
        info['cache'] = 'miss'
    if not read_only and fast_key(directory)[0] == fk:   # nothing moved under the full path: seal it for the fast key
        if not _sealed_already(cache_dir, fk, fp, key):   # else leave the seal's 32 slices (80 MB) alone
            _seal(cache_dir, fk, fp, n, key, lines)
        info['sealed'] = True
    info['seconds'] = round(time.monotonic() - t0, 2)
    return rec, info


def after(module, module_path, record, cache_dir):
    """base_layer.after(record) through the cache: the fast key and one more slice, else P80's full check."""
    t0 = time.monotonic()
    cache_dir = Path(cache_dir)
    fk, _ = fast_key(record['directory'])
    seal_path = cache_dir / (fk + '.seal')
    if seal_path.is_file():
        seal = _load(seal_path)
        again_path = cache_dir / (seal['verify_key'] + '.verify')
        if again_path.is_file():
            again = _load(again_path)
            k, checked, diff = _check_slice(record['directory'], cache_dir, fk)
            if diff is None and again['stat_digest'] == record['stat_digest']:
                bg = cache_dir / (fk + '.bg.json')
                return dict({k2: v for k2, v in record.items() if k2 != 'entries'}, unchanged_after=True, after_cache='hit',
                            after_mode='fast', after_slice=k, after_s=round(time.monotonic() - t0, 2),
                            background_check=(__import__('json').loads(bg.read_text()) if bg.is_file() else None))
    fp, _ = fingerprint(record['directory'])
    key = hashlib.sha256(('%s\n%s\n%s\n' % (record['receipt_sha256'], _module_id(module, module_path, record['directory']), fp)).encode()).hexdigest()
    if (cache_dir / (key + '.verify')).is_file():
        again = _load(cache_dir / (key + '.verify'))
        assert again['stat_digest'] == record['stat_digest'], 'base layer changed during the launch'
        return dict({k2: v for k2, v in record.items() if k2 != 'entries'}, unchanged_after=True,
                    after_cache='hit', after_mode='full', after_s=round(time.monotonic() - t0, 2))
    return dict(module.after(record), after_cache='miss', after_s=round(time.monotonic() - t0, 2))






def walk_modes(base):
    """(digest, {name below BASE: mode}, the folders that could be read) of BASE and everything below it. No link is followed, and a folder
    that cannot be read counts as empty, as os.walk has it. The digest covers name, mode, size, time and inode of every entry.

    One reader has 820,000 names that are in memory in two seconds. From a cloud machine's network disk each read takes some milliseconds
    and the same walk took five minutes, longer than a start may (MEASURED 2026-12-27, iOS 27.2, 500 reads a second: `up` ended with "home
    not ready within 300 s"). So after WALK_ALONE_S the folders that are left go to WALK_HANDS threads: the calls release the GIL."""
    top = str(base)
    cut = len(os.path.join(top, ''))
    digests, modes, opened, todo = {}, {'': os.lstat(top).st_mode}, set(), [top]

    def read(folder):
        lines, found, below = [], {}, []
        try:
            it = os.scandir(folder)
        except OSError:
            return folder[cut:], None, found, below
        with it:
            for e in it:
                s = e.stat(follow_symlinks=False)
                name = e.path[cut:]
                found[name] = s.st_mode
                lines.append('%s\0%o\0%d\0%d\0%d\n' % (name, s.st_mode, s.st_size, s.st_mtime_ns, s.st_ino))
                if stat.S_ISDIR(s.st_mode):
                    below.append(e.path)
        lines.sort()
        return folder[cut:], hashlib.sha256(''.join(lines).encode('utf-8', 'surrogateescape')).digest(), found, below

    def keep(folder, digest, found):
        modes.update(found)
        if digest is not None:
            digests[folder] = digest
            opened.add(folder)

    began = time.monotonic()
    while todo and time.monotonic() - began < WALK_ALONE_S:
        folder, digest, found, below = read(todo.pop())
        keep(folder, digest, found)
        todo += below
    if todo:
        waiting, lock, left, failed = queue.SimpleQueue(), threading.Lock(), [len(todo)], []

        def hand():
            while (path := waiting.get()) is not None:
                try:
                    folder, digest, found, below = read(path)
                except BaseException as e:   # an entry that went away meanwhile: the walk fails as it does with one reader
                    failed.append(e)
                    folder, digest, found, below = path, None, {}, []
                with lock:
                    keep(folder, digest, found)
                    left[0] += len(below) - 1
                    over = left[0] == 0
                for path in below:
                    waiting.put(path)
                if over:
                    for _ in range(WALK_HANDS):
                        waiting.put(None)

        for path in todo:
            waiting.put(path)
        hands = [threading.Thread(target=hand, daemon=True) for _ in range(WALK_HANDS)]
        for t in hands:
            t.start()
        for t in hands:
            t.join()
        if failed:
            raise failed[0]
    h = hashlib.sha256()
    for folder in sorted(digests):
        h.update(folder.encode('utf-8', 'surrogateescape') + b'\0' + digests[folder])
    return h.hexdigest(), modes, opened


def cached_plan(real_plan, view_module_path, cache_dir, verify_key, info, switched_off=()):
    """Wraps resource_view._layer_plan(base, layer): same result, stored per (layer, view source, composed runtime, thrown kill switches)."""
    def plan(base, layer, branches=(), ls_bundles=False):   # lab 2 L2-LS-0019: ls_bundles keys its own plan
        t0 = time.monotonic()
        h = hashlib.sha256()
        h.update(('%s\n%s\n%s\n' % (verify_key, _sha(view_module_path), Path(base))).encode())
        h.update(''.join('off %s\n' % name for name in switched_off).encode())   # none as a rule: the name is then what it was
        digest, modes, base_dirs = walk_modes(base)
        base_dirs = base_dirs | {''}
        h.update(digest.encode())
        path = Path(cache_dir) / (h.hexdigest() + ('.lsb.plan' if ls_bundles else '.plan'))
        branch_key = hashlib.sha256(repr(sorted(branches)).encode()).hexdigest()[:16]
        compact_path = path.with_suffix('.compact-v2-' + branch_key + '.plan')
        if compact_path.is_file():
            p = _load(compact_path)
            p['root'] = Path(p['root'])
            info.update(plan_cache='compact-hit', plan_s=round(time.monotonic() - t0, 2))
            return p
        if path.is_file():
            p = compact_plan(_load(path), base_dirs | set(branches))
            _store(compact_path, dict(p, root=str(p['root'])))
            p['root'] = Path(p['root'])
            info.update(plan_cache='hit', plan_s=round(time.monotonic() - t0, 2))
            return p
        p = real_plan(base, layer, branches, ls_bundles, modes=modes)   # the names as they were read for the key
        p = compact_plan(p, base_dirs | set(branches))
        _store(compact_path, dict(p, root=str(p['root'])))
        info.update(plan_cache='miss', plan_s=round(time.monotonic() - t0, 2))
        return p
    return plan


def compact_plan(plan, base_dirs):
    """Retain every node the installer can visit; linked subtrees need no decoded descendants.

    branch() descends through composed directories or layer merge directories.
    layer_node() descends only through expanded directories. Keep every direct
    child of these directories, including bundle executables and symlinks.
    Full runtime fingerprint and receipt verification remain unchanged.
    """
    parents = set(base_dirs) | set(plan['merge']) | set(plan['expand']) | {''}
    children = {k: v for k, v in plan['children'].items() if k in parents}
    needed = {parent + '/' + name if parent else name
              for parent, names in children.items() for name in names}
    return dict(plan, entries={k: v for k, v in plan['entries'].items() if k in needed}, children=children)


# ---------------------------------------------------------------------------------------------- lab 4 L4-0048 custody

def _identity(path, token):
    s = os.lstat(path)
    return (str(path), s.st_mode, token(s.st_dev), s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def _custody_identities(directory, token=None):
    """the kernel identity of the layer directory, receipt, inventory and every directory down to CUSTODY_DEPTH. The device is
    named by verdicts.device_token (the file system's UUID-derived id on ext4), never by st_dev: a reboot that enumerates the
    disks in another order renumbers st_dev, and a record naming it was refused on every such boot (coldstart, MEASURED
    the board VM: 4 of 8 boots), which cost the whole 135 s walk on the first start."""
    token = token or _device_token
    d = Path(directory).resolve(strict=True)
    out = [_identity(d, token)] + [_identity(d / n, token) for n in ('receipt.json', 'inventory.jsonl.xz')]
    frontier = [str(d / 'RuntimeRoot')]   # texts, not Paths: two thousand folders, read at each boot of a phone
    for _ in range(CUSTODY_DEPTH + 1):
        nxt = []
        for p in frontier:
            out.append(_identity(p, token))
            with os.scandir(p) as it:
                nxt += sorted(e.path for e in it if e.is_dir(follow_symlinks=False))
        frontier = nxt
    return out


def _custody_path(verdict_dir, digest):
    return Path(verdict_dir) / ('base-custody-%s-v%d.marshal' % (digest, FINGERPRINT_VERSION))


_TOKEN_MODULE = []


def _device_token(dev):
    """verdicts.device_token, loaded once and apart from _verdicts_module() (a record must hold plain data, whatever the
    verdict store is replaced with)."""
    if not _TOKEN_MODULE:
        _TOKEN_MODULE.append(_load_verdicts())
    return _TOKEN_MODULE[0].device_token(dev)


def _load_verdicts():
    import importlib.util
    spec = importlib.util.spec_from_file_location('runtime_verdicts_custody', Path(__file__).with_name('verdicts.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _verdicts_module():
    return _load_verdicts()


def custody_verify(module, module_path, directory, digest, cache_dir, verdict_dir, guest_roots, revoke=None, force_full=False, *, read_only=False):
    """verify() without the walk while a protected custody record still names the layer; otherwise verify() and
    (when protected) record custody. Returns (record, info) as verify(). revoke(reason) runs if the background
    fingerprint disagrees with the record. force_full=True bypasses custody and fast seals for a full re-verify."""
    verdicts = _verdicts_module()
    t0 = time.monotonic()
    refused = [r for r in (verdicts.protected(p, guest_roots) for p in (directory, cache_dir, verdict_dir)) if r]
    module_digests = custody_modules(module, module_path, directory)
    path = _custody_path(verdict_dir, digest)
    record = None
    if not refused and not force_full:
        try:
            with open(path, 'rb') as f:
                record = marshal.load(f)
        except (OSError, EOFError, ValueError, TypeError):
            record = None
    if record is not None:
        age_s = time.time() - record.get('established', 0)
        sync_max_age = float(os.environ.get('FROSTLINE_CUSTODY_SYNC_MAX_AGE_S', CUSTODY_SYNC_MAX_AGE_S))
        same_layer = (isinstance(record, dict) and record.get('receipt') == digest
                      and tuple(record.get('modules', ())) == module_digests
                      and record.get('identities') == _custody_identities(directory))
        valid = same_layer and 0 <= age_s < min(verdicts.MAX_AGE_S, sync_max_age)
        verify_path = Path(cache_dir) / (str(record.get('key', '')) + '.verify') if valid else None
        if valid and verify_path.is_file() and verify_path.with_suffix('.entries').is_file():
            rec = _load(verify_path)
            if rec.get('receipt_sha256') == digest and rec.get('cache_version') == VERSION:
                rec.pop('cache_version', None)
                rec.pop('entries_split', None)
                recheck_s = float(os.environ.get('FROSTLINE_CUSTODY_RECHECK_S', CUSTODY_RECHECK_S))
                base_delay = float(os.environ.get('FROSTLINE_CUSTODY_CHECK_DELAY_S', CUSTODY_CHECK_DELAY_S))
                walk = None if read_only else _RecheckWalk(directory, path, record)   # one walk per box; read-only launches walk alone
                if recheck_s > 0 and 0 <= age_s < recheck_s and not record.get('inconclusive'):
                    # Fresh within the cooldown: do not run during startup/first-minute idle, but still schedule
                    # a check when the cooldown expires so a launch that stays up past the hour gets rechecked.
                    defer_s = max(base_delay, recheck_s - age_s)
                    bg = _background_check(directory, record, path, revoke, fingerprint_fn=walk, delay_override=defer_s, recheck_s=recheck_s, read_only=read_only)
                    bg['fresh_age_s'] = round(age_s, 1)
                else:
                    # Overdue past 2 * recheck_s (e.g. short launches kept missing T+120s): shorten delay back to 20 s
                    delay = min(base_delay, 20.0) if (recheck_s > 0 and age_s >= 2 * recheck_s) else base_delay
                    bg = _background_check(directory, record, path, revoke, fingerprint_fn=walk, delay_override=delay, recheck_s=0.0, read_only=read_only)
                info = {'fingerprint': record['fingerprint'], 'fingerprint_entries': record['entries'], 'key': record['key'],
                        'cache': 'custody', 'custody_established': record['established'],
                        'seconds': round(time.monotonic() - t0, 3), 'entries': 'lazy',
                        'background': bg}
                return _LazyEntries({k: v for k, v in rec.items() if k != 'entries'}, verify_path.with_suffix('.entries')), info
        # coldstart: a record that names this very layer (receipt, modules, kernel identities, file system) but is older than the
        # synchronous bound is renewed from the seal instead of walking the layer before the launch (see STALE_* below)
        if (same_layer and not valid and not read_only and 0 <= age_s < verdicts.MAX_AGE_S
                and os.environ.get('FROSTLINE_CUSTODY_STALE', 'fast') != 'sync'):
            renewed = _renew_stale(module, module_path, directory, digest, cache_dir, record, path, revoke, age_s, t0)
            if renewed is not None:
                return renewed
    # When recording a new custody record (miss or forced re-verify), never trust an old fast seal / rotating slice:
    # force_full=True runs the full fingerprint + base_layer.verify so a changed layer is never recorded under an old key.
    # The kernel identities are read BEFORE the walk and again after it: a record is written only if nothing at those levels moved.
    identities = _custody_identities(directory) if not refused and not read_only else None
    # skip_seal: the fast seal and its rotating slice never stand in for a full verification of a record about to be written. The
    # full walk's own fingerprint still names the stored verify record, so an unchanged layer (the same fingerprint, so the same
    # base_layer.verify result) does not run base_layer.verify again (coldstart: it was forced on every miss, +15-25 s);
    # force_full alone runs it again whatever is stored.
    reverify = os.environ.get('FROSTLINE_CUSTODY_REVERIFY') == '1'   # the behaviour before coldstart: base_layer.verify on every miss
    rec, info = verify(module, module_path, directory, digest, cache_dir, force_full=force_full or (reverify and not refused),
                       read_only=read_only, skip_seal=not refused)
    info['custody'] = ('refused: ' + '; '.join(refused)) if refused else 'recorded'
    if read_only:
        info['custody'] = 'read-only'
    if not refused and not read_only:
        # canon4.11 fix: the custody record holds the FULL fingerprint, the value the background walk recomputes. verify() just
        # computed it (coldstart: one walk, not two); only a verdict that did not walk (it cannot here) would need another.
        if info.get('mode') == 'full' and 'fingerprint' in info:
            full_fp, full_n = info['fingerprint'], info['fingerprint_entries']
            info['custody_fingerprint_s'] = 0.0
        else:
            info['custody_fingerprint_s'] = time.monotonic()
            full_fp, full_n = fingerprint(directory)
            info['custody_fingerprint_s'] = round(time.monotonic() - info['custody_fingerprint_s'], 2)
        if _custody_identities(directory) != identities:
            info['custody'] = 'not recorded: the layer directories changed while it was verified'
        else:
            _store(path, {'receipt': digest, 'modules': module_digests, 'fingerprint': full_fp,
                          'entries': full_n, 'key': info['key'], 'established': time.time(),
                          'identities': identities})
    return rec, info



# coldstart: a stale record. CUSTODY_SYNC_MAX_AGE_S (6 h) makes a launch with no completed full verification in the last 6 hours
# walk the layer BEFORE it is admitted. A board that was idle, stopped or deallocated overnight meets that on its first start and
# pays the whole walk: 107 s on a 500 IOPS disk with the fork pool, 127 s with the serial find (MEASURED the board VM, cold after a
# deallocate). The seal made by the last full verification names the same layer, so a record that is stale but otherwise valid is
# renewed from it:
#   before the launch  receipt, both module digests and the kernel identities of the layer directory, receipt, inventory and every
#                      RuntimeRoot directory down to CUSTODY_DEPTH equal the record's (the same test as a fresh record); the fast
#                      key (mode, mtime, ctime, inode of the 12,138 directories down to depth 3, receipt and inventory hashes) and
#                      one rotating slice sample (1/256 of the entries: every 8th of the next 1/32 slice, lstat by threads in inode order) equal the seal's; the seal's
#                      verify key and fingerprint are the record's own. Any difference: the synchronous full walk, as before.
#   after admission    the full fingerprint runs in the background (nice 19, idle I/O, STALE_CHECK_DELAY_S after the launch); a
#                      completed walk that agrees renews the record (established = now), one that disagrees revokes it and stops
#                      the app (the revoke callback), exactly as for a fresh record's background check.
# What that admits that the synchronous walk did not: until the background walk completes (at most STALE_WINDOW_S after the
# admission: it is paced, see below), an
# in-place metadata change of one of the other 31/32 entries below depth 3 that leaves every directory identity alone, made by the
# service user or root during the idle gap (guests cannot write the layer: Landlock, and custody is refused when the layer is inside
# a guest-writable root). The 6 h bound, the hourly background walk, and the 7-day bound for any record are unchanged. One process
# walks per record on the box (flock), however many launches were admitted on it.
# FROSTLINE_CUSTODY_STALE=sync restores the synchronous walk for every stale record.
STALE_CHECK_DELAY_S = 20.0
# MEASURED the board VM cold after a deallocate (500 IOPS): the whole 1/32 slice (22.7k entries spread over ~20k directories) took 37 s,
# the walk it stands in for 107 s; a launch checks 1/8 of that slice (2.8k entries), and the walk after the launch is the real check.
STALE_SLICE_STRIDE = 8
STALE_WALK_PROCESSES = 4
# The renewal walk yields to launches (MEASURED the board VM, cold, 500 IOPS: an unpaced walk starting 20 s after admission cost a
# stale record's first start about 25 s over a valid one's; idle I/O class alone did not keep it out of the way). It is paced by a
# token bucket (_Pacer) to finish at STALE_WALK_PACE_SHARE of the window (about 1,700 entries/s for 727,771 entries, a fraction of
# what the disk walks unpaced), runs unpaced as soon as it is behind, and is stopped at STALE_WINDOW_S after the admission. So the
# detection window of a stale record's renewal is at most STALE_WINDOW_S (10 minutes), also on a fast disk where the unpaced walk
# took seconds. A walk that cannot finish in the window is inconclusive: the record is dropped, so the next launch walks before it
# starts; the running launch is not stopped (nothing was found). FROSTLINE_CUSTODY_STALE_PACE=off walks unpaced (same window).
STALE_WINDOW_S = 600.0
STALE_WALK_PACE_SHARE = 0.7


class _RevokeFanout:
    """The revoke callback of one renewal walk, shared by every launch of this process admitted on that walk: a revoke stops all of
    them, once, and a launch that joins after the walk has revoked is stopped at once. Picklable (a parked runner hands it over)."""

    def __init__(self, first=None):
        self.callbacks = [first] if first is not None else []
        self.fired = None   # the reason, once the walk has revoked
        self._lock = threading.Lock()

    def __getstate__(self):
        return {'callbacks': self.callbacks, 'fired': self.fired}

    def __setstate__(self, state):
        self.callbacks, self.fired, self._lock = state['callbacks'], state['fired'], threading.Lock()

    def add(self, callback):
        with self._lock:
            if self.fired is None:
                if callback is not None:
                    self.callbacks.append(callback)
                return
            reason = self.fired
        if callback is not None:
            callback(reason)

    def __call__(self, reason):
        with self._lock:
            self.fired = reason
            callbacks = list(self.callbacks)
        failure = None
        for callback in callbacks:   # one failing callback never keeps the others from stopping their launch
            try:
                callback(reason)
            except BaseException as error:
                failure = failure or error
        if failure is not None:
            raise failure


# One walker per stale record, on the box: _RenewalWalk (below) takes <custody>.walk.lock and walks; every other launch waits for the
# outcome and is stopped by its own revoke callback if the walk finds a difference. Launches of one process that arrive while the
# first one is still in its delay share its check and fan-out (_RevokeFanout: every callback fires once). The record carries no
# marker for another process to trust: a walker that was stopped, or a process id reused after a reboot, can suppress nothing (the
# lock goes with the process).
_RENEWALS = {}   # str(custody path) -> {'fingerprint', 'fanout', 'status'}
_RENEWALS_LOCK = threading.Lock()


WALK_POLL_S = 3.0           # how often a launch that is not the walker looks at the outcome


class _RenewalWalk:
    """The walk of a stale record's renewal, as a fingerprint_fn for _background_check: ONE process walks per record. The holder of
    <custody>.walk.lock (flock, close-on-exec, so nothing the runner starts inherits it; released when the holder ends, however it
    ends) runs the full fingerprint, and keeps the lock until its check has the outcome on disk (settled()). A launch that does not
    get the lock polls every WALK_POLL_S for the outcome:
      a newer `established` on a record with the same fingerprint   -> confirmed (it returns the fingerprint it expects)
      `.revoked` naming that fingerprint, written since the record was established -> revoked (it returns what was found, so its
                                                                         own _background_check fires its own revoke callback)
      the lock free and neither present                              -> the walker died; take the lock and walk.
    Picklable (a parked runner hands it over with the check)."""

    attempts = 1   # no retries: a retry would run past the window (see STALE_WINDOW_S); the next launch renews or walks
    lock_fd = None   # from a finished walk until settled(); None whenever a check is parked (a check that walks is not a sleeper)
    joined = False   # the last call returned another launch's outcome: this check walked nothing, so it writes no confirmation
    window = None    # how long after `admitted` a launch that does not walk waits for the walker (None: STALE_WINDOW_S)

    def __init__(self, directory, custody_path, record):
        self.directory, self.custody_path = str(directory), str(custody_path)
        self.fingerprint, self.entries, self.established = record['fingerprint'], record['entries'], record.get('established', 0)
        self.admitted = time.time()   # the window runs from the launch's admission (wall clock: a parked runner keeps it)

    def _walk(self):
        """the paced full walk, stopped at the end of the window"""
        left = self.admitted + STALE_WINDOW_S - time.time()
        if left <= 0:
            raise TimeoutError('the window of %d s after the launch has passed' % STALE_WINDOW_S)
        pace = None
        if os.environ.get('FROSTLINE_CUSTODY_STALE_PACE') != 'off':
            seconds = self.admitted + STALE_WINDOW_S * STALE_WALK_PACE_SHARE - time.time()
            pace = (self.entries, seconds) if seconds > 0 else None
        try:
            return fingerprint(self.directory, processes=STALE_WALK_PROCESSES, nice=19, ionice_idle=True, pace=pace, timeout=left)
        except subprocess.TimeoutExpired:
            self._drop()
            raise TimeoutError('the renewal walk did not finish within %d s of the launch: custody dropped, the next launch walks '
                               'before it starts' % STALE_WINDOW_S) from None

    def _drop(self):
        path = Path(self.custody_path)
        try:
            current = _load(path)
            if isinstance(current, dict) and current.get('fingerprint') == self.fingerprint:
                os.unlink(path)
        except (OSError, EOFError, ValueError, TypeError):
            pass

    def outcome(self):
        """(fingerprint, entries) another launch's walk settled, or None"""
        path = Path(self.custody_path)
        try:
            cur = _load(path)
            if isinstance(cur, dict) and cur.get('fingerprint') == self.fingerprint and cur.get('established', 0) > self.established:
                return self.fingerprint, self.entries
        except (OSError, EOFError, ValueError, TypeError):
            pass
        try:
            gone = _load(path.with_suffix('.revoked'))
            if isinstance(gone, dict) and gone.get('expected') == self.fingerprint and gone.get('at', 0) >= self.established:
                return str(gone.get('found') or 'revoked'), self.entries
        except (OSError, EOFError, ValueError, TypeError):
            pass
        return None

    def __call__(self):
        import fcntl
        self.settled()
        lock = Path(self.custody_path).with_suffix('.walk.lock')
        while True:
            fd = os.open(lock, os.O_RDWR | os.O_CREAT | os.O_CLOEXEC, 0o600)
            try:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    held = False
                else:
                    held = True
                done = self.outcome()   # the walker may have finished just before the lock came free
                self.joined = done is not None
                if done is not None:
                    return done
                if held:
                    result = self._walk()
                    self.lock_fd, fd = fd, None
                    return result
            finally:
                if fd is not None:
                    os.close(fd)   # the lock goes with the descriptor; a walk that raised leaves nothing to wait for
            if time.time() > self.admitted + (self.window or STALE_WINDOW_S):
                raise TimeoutError('the walk of another launch did not finish within this launch\'s window of %d s' % (self.window or STALE_WINDOW_S))
            time.sleep(WALK_POLL_S)

    def settled(self):
        """let the walk's lock go: its outcome is on disk, or never will be. A lock let go when the walk returned, before the record
        or .revoked was written, let a launch that looked in between walk the layer again."""
        fd, self.lock_fd = self.lock_fd, None
        if fd is not None:
            os.close(fd)


class _RecheckWalk(_RenewalWalk):
    """The due re-check's walk, one walker per record on the box like a renewal (density-2x r8, lab 10: 16 devices walked the shared
    layer at once). Unlike a renewal: the re-check's retries, a window per attempt and as long as the walk may run, and only a
    confirmation stamped since the attempt began counts (an older stamp is the check this one repeats: REV-custody-one-walk)."""
    attempts = property(lambda self: CUSTODY_RETRIES)
    window = 1860.0   # fingerprint()'s 1800 s timeout and a margin

    def __call__(self):
        self.admitted = time.time()
        return super().__call__()

    def outcome(self):
        try:   # one read: this record, confirmed since this attempt began
            cur = _load(Path(self.custody_path))
            if isinstance(cur, dict) and cur.get('fingerprint') == self.fingerprint and cur.get('established', 0) >= self.admitted:
                return self.fingerprint, self.entries
        except (OSError, EOFError, ValueError, TypeError):
            pass
        got = super().outcome()
        return got if got is not None and got[0] != self.fingerprint else None   # a revocation since the record was established

    def _walk(self):
        return fingerprint(self.directory, processes=1, nice=19, ionice_idle=True)


def _renew_stale(module, module_path, directory, digest, cache_dir, record, custody_path, revoke, age_s, t0):
    """(record, info) for a launch admitted on a stale-but-valid custody record, or None when the seal does not vouch for it"""
    try:
        rec, info = verify(module, module_path, directory, digest, cache_dir, fast_only=True, slice_stride=STALE_SLICE_STRIDE)
    except (OSError, EOFError, ValueError, TypeError, KeyError, AssertionError):
        return None
    if rec is None or info.get('mode') != 'fast' or info.get('key') != record.get('key') \
            or info.get('fingerprint') != record.get('fingerprint'):
        return None
    key = str(custody_path)
    with _RENEWALS_LOCK:
        shared = _RENEWALS.get(key)
        # join the walk of an earlier launch of this process only while it is still waiting out its delay: after that it may
        # have a result in hand, and a launch that arrives then waits on the lock like any other process (outcome() knows what
        # was settled since this record was established)
        if shared is not None and shared['fingerprint'] == record['fingerprint'] and shared['status'].get('state') == 'scheduled':
            shared['fanout'].add(revoke)
            bg = shared['status']
        else:
            fanout = _RevokeFanout(revoke)
            bg = _background_check(directory, record, custody_path, fanout, fingerprint_fn=_RenewalWalk(directory, custody_path, record),
                                   delay_override=min(float(os.environ.get('FROSTLINE_CUSTODY_CHECK_DELAY_S', CUSTODY_CHECK_DELAY_S)), STALE_CHECK_DELAY_S),
                                   recheck_s=0.0)
            _RENEWALS[key] = {'fingerprint': record['fingerprint'], 'fanout': fanout, 'status': bg}
    info = {k: v for k, v in info.items() if k not in ('background', 'cache')}
    info.update(cache='custody', custody_renewal=True, custody_age_s=round(age_s, 1), custody_established=record['established'],
                fingerprint=record['fingerprint'], fingerprint_entries=record['entries'], key=record['key'], entries='lazy',
                seconds=round(time.monotonic() - t0, 3), background=bg)
    return rec, info

# lab 3 v151: a background check that could not complete (the scan was killed when its launch ended, timed out, or its
# walker exited with an error) is INCONCLUSIVE, not a difference. Before, it revoked custody like a real mismatch, so the next
# launch walked all 727,771 layer entries again (MEASURED lab 3 11-19: the record read "fingerprint over the base layer failed: "
# with no stderr, at the second a background launch was stopped; the next launch paid a 39.6 s walk; 18 of the last 400 lab 3
# launches paid a 2-40 s walk). Now only a COMPLETED scan that finds a different fingerprint revokes. An inconclusive check keeps
# the verified state and retries; a record whose checks stay inconclusive in CUSTODY_INCONCLUSIVE_MAX launches in a row is
# dropped WITHOUT a revoke (no app stop), so the next launch verifies the layer in full instead of trusting custody forever
# (a walker that can never finish, e.g. an unreadable directory deep in the layer, cannot keep custody alive).
CUSTODY_RETRIES = 3              # attempts per launch
CUSTODY_RETRY_S = 60.0           # between attempts (FROSTLINE_CUSTODY_RETRY_S)
CUSTODY_INCONCLUSIVE_MAX = 3     # launches in a row with no completed check before custody is dropped
# tooling r32: avoid running two 0.085-core fingerprint workers on every launch at T+20 s (lab 3 v173 measured 0.17 core for
# ~60 s right inside the first-minute idle window after every kit install). Skip the background re-walk while custody was
# established/confirmed within CUSTODY_RECHECK_S (and had no inconclusive attempt); when due, defer past startup/first-minute
# idle windows (CUSTODY_CHECK_DELAY_S) and run 1 worker at nice 19 + ionice -c 3.
CUSTODY_RECHECK_S = 3600.0       # minimum interval between background full walks (FROSTLINE_CUSTODY_RECHECK_S; 0 = every launch)
CUSTODY_CHECK_DELAY_S = 120.0    # delay before starting a due background walk (FROSTLINE_CUSTODY_CHECK_DELAY_S)
# Launch-length-independent bound: if no full verification has completed within CUSTODY_SYNC_MAX_AGE_S (6 h),
# custody_verify refuses the fast path at launch start and runs a synchronous full verification before admitting it.
CUSTODY_SYNC_MAX_AGE_S = 6 * 3600.0


def _note_inconclusive(custody_path, record, status):
    """count one launch whose checks were all inconclusive on the record that still names this fingerprint; drop it at the max"""
    try:
        current = _load(custody_path)
    except (OSError, EOFError, ValueError, TypeError):
        status['record'] = 'gone'
        return
    if not isinstance(current, dict) or current.get('fingerprint') != record.get('fingerprint'):
        status['record'] = 'replaced'
        return
    count = int(current.get('inconclusive', 0)) + 1
    status['inconclusive_launches'] = count
    try:
        if count >= CUSTODY_INCONCLUSIVE_MAX:
            os.unlink(custody_path)   # not a revoke: no .revoked file, no app stop; the next launch verifies in full
            status['record'] = 'dropped'
        else:
            _store(custody_path, dict({k: v for k, v in current.items() if k != 'renewing'}, inconclusive=count))
            status['record'] = 'kept'
    except OSError:
        status['record'] = 'unwritable'


def _background_check(directory, record, custody_path, revoke, fingerprint_fn=None, delay_override=None, recheck_s=0.0, status=None, *, read_only=False):
    """full fingerprint after a delay, nice 19 + ionice idle with one process; returns the status dict the thread updates.
    fingerprint_fn (tests) replaces the walk; it returns (fingerprint, entries) or raises when the scan cannot complete.
    When recheck_s > 0, the thread wakes when the cooldown expires, checks whether another process already refreshed
    custody more recently, and runs the full fingerprint if the cooldown has elapsed."""
    import threading
    # Priority choice, not a correctness bound: let the app's own first page-ins and first-minute idle windows go first.
    delay_s = float(os.environ.get('FROSTLINE_CUSTODY_CHECK_DELAY_S', CUSTODY_CHECK_DELAY_S)) if delay_override is None else float(delay_override)
    retry_s = float(os.environ.get('FROSTLINE_CUSTODY_RETRY_S', CUSTODY_RETRY_S))
    if status is None:
        status = {'state': 'deferred' if recheck_s > 0 else 'scheduled', 'delay_s': round(delay_s, 3)}
    else:   # go-device-worker r3: re-armed after a parked runner came back; the record keeps the same status dict
        status['rearmed'] = int(status.get('rearmed', 0)) + 1
    walk = fingerprint_fn or (lambda: fingerprint(directory, processes=1, nice=19, ionice_idle=True))

    def say(fields):
        print('frostline-integrity base-layer-custody ' + json.dumps(fields), file=sys.stderr, flush=True)

    def keep(fp, n):
        """put a completed walk's outcome on disk; True when it confirms the record"""
        say({'confirmed': fp == record['fingerprint'], 'seconds': status['seconds'], 'entries': n})
        if fp == record['fingerprint']:
            status['state'] = 'confirmed'
            if not read_only and not getattr(fingerprint_fn, 'joined', False):   # only a walk confirms on disk (REV-custody-one-walk 2)
                # the record on disk, not this launch's copy: another process may have renewed it already (keep its fields) or
                # revoked and dropped it (never write it back)
                try:
                    cur = _load(custody_path)
                    if isinstance(cur, dict) and cur.get('fingerprint') == record['fingerprint']:
                        _store(custody_path, dict({k: v for k, v in cur.items() if k not in ('inconclusive', 'renewing')}, established=time.time()))
                except (OSError, EOFError, ValueError, TypeError):
                    pass
            return True
        status.update(state='revoked', fingerprint=fp)   # a completed scan found a real difference
        if not read_only:
            try:   # only the record this scan was about: a newer record from another process stays
                cur = _load(custody_path)
                if isinstance(cur, dict) and cur.get('fingerprint') == record['fingerprint']:
                    os.unlink(custody_path)
            except (OSError, EOFError, ValueError, TypeError):
                pass
            try:
                _store(custody_path.with_suffix('.revoked'), {'at': time.time(), 'expected': record['fingerprint'], 'found': fp})
            except OSError:
                pass
        return False

    def run():
        me = threading.get_ident()
        wait = delay_s
        while wait > 0:
            entry = {'directory': directory, 'record': record, 'custody_path': custody_path, 'revoke': revoke, 'walk': fingerprint_fn,
                     'recheck_s': recheck_s, 'status': status, 'wake_monotonic': time.monotonic() + wait}
            with _SLEEP_LOCK:
                SLEEPING[me] = entry
            time.sleep(wait)
            with _SLEEP_LOCK:   # held by a runner that is parking: this check wakes only if the park fails
                SLEEPING.pop(me, None)
            if recheck_s <= 0:
                break
            try:
                cur = _load(custody_path)
            except (OSError, EOFError, ValueError, TypeError):
                break
            if not isinstance(cur, dict) or cur.get('fingerprint') != record.get('fingerprint') or cur.get('inconclusive'):
                break
            rem = recheck_s - (time.time() - cur.get('established', 0))
            if rem <= 0:
                break
            wait = rem
        fp = None
        attempts = getattr(fingerprint_fn, 'attempts', CUSTODY_RETRIES)
        for attempt in range(1, attempts + 1):
            status.update(state='running', attempt=attempt)
            t0 = time.monotonic()
            try:
                fp, n = walk()
            except BaseException as error:   # could not complete: inconclusive, never a difference
                status.update(state='inconclusive', seconds=round(time.monotonic() - t0, 2), error=repr(error)[:300])
                say({'inconclusive': True, 'attempt': attempt, 'seconds': status['seconds'], 'error': repr(error)[:200]})
                fp = None
                if attempt < attempts:
                    time.sleep(retry_s)
                continue
            status.update(seconds=round(time.monotonic() - t0, 2), entries=n)
            break
        if fp is None:
            if not read_only:
                _note_inconclusive(custody_path, record, status)
            status['done'] = True
            return
        try:
            confirmed = keep(fp, n)
        finally:   # only now are the record or .revoked on disk for the launches that wait on this walk
            getattr(fingerprint_fn, 'settled', lambda: None)()
        if confirmed:
            status['done'] = True
            return
        try:
            if revoke is not None:
                revoke('base layer fingerprint differs from its custody record')
        finally:
            status['done'] = True   # done means every launch on this walk has been stopped
    threading.Thread(target=run, name='base-layer-custody-check', daemon=True).start()
    return status


# go-device-worker r3 (DESIGN-go-device-worker.md 9.1a): an installed runner parks into the Go worker while idle, and
# exec ends every thread. A check that is only SLEEPING until its delay or cooldown ends (the custody re-check sleeps up
# to an hour) holds nothing but its arguments, so it does not keep the runner in Python: park_sleepers() freezes the
# sleepers (none can start walking while the park holds _SLEEP_LOCK) and hands their arguments over; the worker wakes the
# runner at the earliest wake_monotonic and rearm() starts each check again in the resumed runner with the same status
# dict, so the walk, its retries and its verdict happen in Python exactly as before. A check that is walking or between
# attempts is not a sleeper: the runner stays in Python until it ends.
_SLEEP_LOCK = threading.Lock()
SLEEPING = {}   # thread ident -> the check's arguments and when it wakes


def park_sleepers(names):
    """hold the sleeping checks and return their handover entries; None (nothing held) when a thread named in names is
    a check that is not sleeping. release_sleepers() undoes it when the park does not happen."""
    _SLEEP_LOCK.acquire()
    live = {t.ident for t in threading.enumerate() if t.name in names}
    if not live <= set(SLEEPING):
        _SLEEP_LOCK.release()
        return None
    return [SLEEPING[i] for i in sorted(live)]


def release_sleepers():
    _SLEEP_LOCK.release()


def sleeping_idents():
    with _SLEEP_LOCK:
        return set(SLEEPING)


def rearm(entries):
    """start the handed-over checks again; each sleeps what is left of its wait (at least 1 ms, so the cooldown check
    after the sleep runs as it would have)"""
    now = time.monotonic()
    for e in entries:
        _background_check(e['directory'], e['record'], Path(e['custody_path']), e['revoke'],
                          fingerprint_fn=e.get('walk'), delay_override=max(e['wake_monotonic'] - now, 0.001), recheck_s=e['recheck_s'],
                          status=e['status'])


if __name__ == '__main__':   # canon4.11: one entry point (canon P97 bgcheck + lab 4 L4-0048 fingerprint workers)
    import sys
    if len(sys.argv) == 6 and sys.argv[1] == 'bgcheck':
        _bgcheck(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5])
    else:
        import argparse
        ap = argparse.ArgumentParser()
        sub = ap.add_subparsers(dest='cmd', required=True)
        f = sub.add_parser('fingerprint')
        f.add_argument('directory')
        f.add_argument('--processes', type=int)
        f.add_argument('--lines')
        f.add_argument('--pace-entries', type=int)
        f.add_argument('--pace-seconds', type=float)
        a = ap.parse_args()
        pace = (a.pace_entries, a.pace_seconds) if a.pace_entries and a.pace_seconds else None
        fp, n = _fingerprint_local(a.directory, a.processes, a.lines, pace)
        print(fp, n)
