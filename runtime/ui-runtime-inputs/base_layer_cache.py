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
"""
import hashlib
import json
import marshal
import os
from pathlib import Path
import subprocess
import sys
import threading
import time

VERSION = 1
FINGERPRINT_VERSION = 2
CUSTODY_DEPTH = 2


def _module_id(module, module_path):
    """The module's identity in cache keys: its file hash, plus the digest of the runtime pins it reads from the runtime
    descriptors when it has one (iOS-version-as-data), so a verdict never outlives a change of either."""
    pins = getattr(module, 'PINS_DIGEST', None)
    digest = _sha(module_path)
    return digest if not pins else hashlib.sha256(('%s\n%s' % (digest, pins)).encode()).hexdigest()


def custody_modules(module, module_path):
    """The module identities a custody record stores (base_layer with its pins digest, this file); the writer and
    frostline setup's install-time refresh both use this (#1255 review R6)."""
    return (_module_id(module, module_path), _sha(__file__))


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


def _subtree(task):
    root, rel = task
    lines, stack = [], [rel]
    while stack:
        d = stack.pop()
        with os.scandir(os.path.join(root, d)) as it:
            for e in it:
                p = d + '/' + e.name
                kind, line = _entry_line(p, e.stat(follow_symlinks=False), e.path)
                lines.append(line)
                if kind == 'd':
                    stack.append(p)
    lines.sort()
    h = hashlib.sha256()
    for line in lines:
        h.update(line.encode('utf-8', 'surrogateescape'))
    return rel, h.hexdigest(), len(lines)


def walk_digest(root, processes=None, split_depth=3):
    """(sha256, entries) over root ('') and every entry below it, in canonical order; fork pool of processes."""
    import multiprocessing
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
        parts = sorted(pool.imap_unordered(_subtree, [(root, d) for d in frontier], chunksize=4))
    h = hashlib.sha256()
    top.sort()
    for line in top:
        h.update(line.encode('utf-8', 'surrogateescape'))
    n = len(top)
    for rel, digest, count in parts:
        h.update(('%s %s %d\n' % (rel, digest, count)).encode('utf-8', 'surrogateescape'))
        n += count
    return h.hexdigest(), n


def _fingerprint_local(directory, processes=None):
    d = Path(directory)
    h = hashlib.sha256()
    h.update(('v%d.%d\n' % (VERSION, FINGERPRINT_VERSION)).encode())
    h.update(('path %s\n' % d.resolve(strict=True)).encode())   # the cached record names this directory's paths
    h.update(('\n'.join(sorted(os.listdir(d))) + '\n').encode())
    for name in ('receipt.json', 'inventory.jsonl.xz'):
        h.update((name + ' ' + _sha(d / name) + '\n').encode())
    digest, n = walk_digest(d / 'RuntimeRoot', processes)
    h.update(('RuntimeRoot %s %d\n' % (digest, n)).encode())
    return h.hexdigest(), n


def fingerprint(directory, processes=None, nice=0, ionice_idle=False):
    """the v2 fingerprint from a fresh single-threaded interpreter (its fork pool never forks the caller's threads)."""
    argv = [os.sys.executable, '-B', '-I', str(Path(__file__).resolve()), 'fingerprint', str(Path(directory))]
    if processes:
        argv += ['--processes', str(processes)]
    if nice:
        argv = ['nice', '-n', str(nice)] + argv
    if ionice_idle and os.access('/usr/bin/ionice', os.X_OK):
        argv = ['/usr/bin/ionice', '-c', '3'] + argv
    out = subprocess.run(argv, capture_output=True, text=True, timeout=1800, env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'}, cwd='/')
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
FAST_VERSION = 2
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


def _find_time(ns):
    return '%d.%09d0' % (ns // 1000000000, ns % 1000000000)   # GNU find %T@ (10 fractional digits)


_TYPES = {0o040000: 'd', 0o100000: 'f', 0o120000: 'l', 0o010000: 'p', 0o140000: 's', 0o020000: 'c', 0o060000: 'b'}


def _line_now(root, rel):
    p = os.path.join(root, rel) if rel else root
    s = os.lstat(p)
    kind = _TYPES.get(s.st_mode & 0o170000, '?')
    link = os.readlink(p) if kind == 'l' else ''
    return '%s\0%s\0%o\0%d\0%s\0%d\0%s' % (rel, kind, s.st_mode & 0o7777, s.st_size, _find_time(s.st_mtime_ns), s.st_ino, link)


def fingerprint_lines(directory):
    """fingerprint() and the find output lines (bytes), for sealing."""
    d = Path(directory)
    h = hashlib.sha256()
    h.update(('v%d\n' % VERSION).encode())
    h.update(('\n'.join(sorted(os.listdir(d))) + '\n').encode())
    for name in ('receipt.json', 'inventory.jsonl.xz'):
        h.update((name + ' ' + _sha(d / name) + '\n').encode())
    p = subprocess.run(['find', str(d / 'RuntimeRoot'), '-printf', '%P\\0%y\\0%m\\0%s\\0%T@\\0%i\\0%l\\n'],
                       stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'}, cwd='/')
    assert p.returncode == 0, 'find over the base layer failed'
    h.update(p.stdout)
    lines = p.stdout.split(b'\n')
    if lines and lines[-1] == b'':
        lines.pop()
    return (h.hexdigest(), len(lines)), lines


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


def _check_slice(directory, cache_dir, fk):
    """Compares the next rotating slice with the sealed find output. Returns (k, checked, first difference or None)."""
    cache_dir = Path(cache_dir)
    nxt = cache_dir / (fk + '.next')
    try:
        k = int(nxt.read_text()) % SLICES
    except (OSError, ValueError):
        k = 0
    root = str(Path(directory) / 'RuntimeRoot')
    lines = _load(cache_dir / ('%s.slice-%02d' % (fk, k)))
    # lab 4 L4-0112: the same comparison of every slice entry, made by SLICE_THREADS threads in inode order. The slice is every
    # 32nd entry of find order, so a serial walk after a page-cache drop paid one random metadata read per entry at queue
    # depth 1 (MEASURED c414p: 22,743 entries, 7.8-9.0 s cold, 0.13 s warm). Inode order puts entries that share an inode
    # table block (and ext4's inode-table readahead) next to each other; os.lstat releases the GIL, so the reads overlap.
    # The first difference in slice order is still the one reported.
    def ino(raw):
        try:
            return int(raw.split(b'\0')[5])
        except (IndexError, ValueError):
            return 0

    def check(i):
        want = lines[i].decode('utf-8', 'surrogateescape')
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


def verify(module, module_path, directory, digest, cache_dir, force_full=False, *, read_only=False):
    """base_layer.verify(directory, digest) through the cache (canon4.10 fast path, then P80/P84).
    force_full=True bypasses and invalidates any fast seal so a known mismatch never reuses a rotating slice."""
    t0 = time.monotonic()
    cache_dir = Path(cache_dir)
    if not read_only:
        cache_dir.mkdir(parents=True, exist_ok=True)
    (fk, nd), early_s = _fast(directory)
    module_sha = _module_id(module, module_path)
    info = {'fast_key': fk, 'fast_dirs': nd, 'fast_s': round(time.monotonic() - t0, 2), 'fast_prefetched_s': early_s}
    seal_path = cache_dir / (fk + '.seal')
    if not read_only and force_full and seal_path.is_file():
        try:
            os.replace(seal_path, cache_dir / (fk + '.bad'))
        except OSError:
            pass
    if not read_only and not force_full and seal_path.is_file():
        seal = _load(seal_path)
        key = hashlib.sha256(('%s\n%s\n%s\n' % (digest, module_sha, seal['fingerprint'])).encode()).hexdigest()
        path = cache_dir / (key + '.verify')
        entries_path = path.with_suffix('.entries')
        if seal.get('fast_version') == FAST_VERSION and key == seal['verify_key'] and path.is_file() and entries_path.is_file():
            t1 = time.monotonic()
            k, checked, diff = _check_slice(directory, cache_dir, fk)
            info.update(slice=k, slice_entries=checked, slice_s=round(time.monotonic() - t1, 2))
            rec = _load(path)
            if diff is None and rec.get('receipt_sha256') == digest and rec.get('cache_version') == VERSION:
                rec.pop('cache_version', None)
                rec.pop('entries_split', None)
                info.update(fingerprint=seal['fingerprint'], fingerprint_entries=seal['entries'], key=key, cache='hit',
                            mode='fast', entries='lazy', seconds=round(time.monotonic() - t0, 2),
                            background=_background(directory, cache_dir, fk))
                return _LazyEntries({k2: v for k2, v in rec.items() if k2 != 'entries'}, entries_path), info
            info['slice_difference'] = diff
            os.replace(seal_path, cache_dir / (fk + '.bad'))
    # full path: the P80 fingerprint (now with its lines, for the seal), then the P80/P84 verify cache
    t1 = time.monotonic()
    (fp, n), lines = fingerprint_lines(directory)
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
    key = hashlib.sha256(('%s\n%s\n%s\n' % (record['receipt_sha256'], _module_id(module, module_path), fp)).encode()).hexdigest()
    if (cache_dir / (key + '.verify')).is_file():
        again = _load(cache_dir / (key + '.verify'))
        assert again['stat_digest'] == record['stat_digest'], 'base layer changed during the launch'
        return dict({k2: v for k2, v in record.items() if k2 != 'entries'}, unchanged_after=True,
                    after_cache='hit', after_mode='full', after_s=round(time.monotonic() - t0, 2))
    return dict(module.after(record), after_cache='miss', after_s=round(time.monotonic() - t0, 2))




def cached_plan(real_plan, view_module_path, cache_dir, verify_key, info):
    """Wraps resource_view._layer_plan(base, layer): same result, stored per (layer, view source, composed runtime)."""
    def plan(base, layer, branches=(), ls_bundles=False):   # lab 2 L2-LS-0019: ls_bundles keys its own plan
        t0 = time.monotonic()
        h = hashlib.sha256()
        h.update(('%s\n%s\n%s\n' % (verify_key, _sha(view_module_path), Path(base))).encode())
        base_dirs = {''}
        for parent, dirs, files in os.walk(base, followlinks=False):
            rel = os.path.relpath(parent, base)
            base_dirs.add('' if rel == '.' else rel)
            dirs.sort()
            for name in sorted(dirs + files):
                p = os.path.join(parent, name)
                s = os.lstat(p)
                h.update(('%s\0%o\0%d\0%d\0%d\n' % (os.path.relpath(p, base), s.st_mode, s.st_size, s.st_mtime_ns, s.st_ino)).encode())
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
        p = real_plan(base, layer, branches, ls_bundles) if ls_bundles else real_plan(base, layer, branches)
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

def _identity(path):
    s = os.lstat(path)
    return (str(path), s.st_mode, s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def _custody_identities(directory):
    d = Path(directory).resolve(strict=True)
    out = [_identity(d)] + [_identity(d / n) for n in ('receipt.json', 'inventory.jsonl.xz')]
    frontier = [d / 'RuntimeRoot']
    for _ in range(CUSTODY_DEPTH + 1):
        nxt = []
        for p in frontier:
            out.append(_identity(p))
            with os.scandir(p) as it:
                nxt += sorted(Path(e.path) for e in it if e.is_dir(follow_symlinks=False))
        frontier = nxt
    return out


def _custody_path(verdict_dir, digest):
    return Path(verdict_dir) / ('base-custody-%s-v%d.marshal' % (digest, FINGERPRINT_VERSION))


def _verdicts_module():
    import importlib.util
    spec = importlib.util.spec_from_file_location('runtime_verdicts_custody', Path(__file__).with_name('verdicts.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def custody_verify(module, module_path, directory, digest, cache_dir, verdict_dir, guest_roots, revoke=None, force_full=False, *, read_only=False):
    """verify() without the walk while a protected custody record still names the layer; otherwise verify() and
    (when protected) record custody. Returns (record, info) as verify(). revoke(reason) runs if the background
    fingerprint disagrees with the record. force_full=True bypasses custody and fast seals for a full re-verify."""
    verdicts = _verdicts_module()
    t0 = time.monotonic()
    refused = [r for r in (verdicts.protected(p, guest_roots) for p in (directory, cache_dir, verdict_dir)) if r]
    module_digests = custody_modules(module, module_path)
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
        valid = (isinstance(record, dict) and record.get('receipt') == digest
                 and tuple(record.get('modules', ())) == module_digests
                 and 0 <= age_s < min(verdicts.MAX_AGE_S, sync_max_age)
                 and record.get('identities') == _custody_identities(directory))
        verify_path = Path(cache_dir) / (str(record.get('key', '')) + '.verify') if valid else None
        if valid and verify_path.is_file() and verify_path.with_suffix('.entries').is_file():
            rec = _load(verify_path)
            if rec.get('receipt_sha256') == digest and rec.get('cache_version') == VERSION:
                rec.pop('cache_version', None)
                rec.pop('entries_split', None)
                recheck_s = float(os.environ.get('FROSTLINE_CUSTODY_RECHECK_S', CUSTODY_RECHECK_S))
                base_delay = float(os.environ.get('FROSTLINE_CUSTODY_CHECK_DELAY_S', CUSTODY_CHECK_DELAY_S))
                if recheck_s > 0 and 0 <= age_s < recheck_s and not record.get('inconclusive'):
                    # Fresh within the cooldown: do not run during startup/first-minute idle, but still schedule
                    # a check when the cooldown expires so a launch that stays up past the hour gets rechecked.
                    defer_s = max(base_delay, recheck_s - age_s)
                    bg = _background_check(directory, record, path, revoke, delay_override=defer_s, recheck_s=recheck_s, read_only=read_only)
                    bg['fresh_age_s'] = round(age_s, 1)
                else:
                    # Overdue past 2 * recheck_s (e.g. short launches kept missing T+120s): shorten delay back to 20 s
                    delay = min(base_delay, 20.0) if (recheck_s > 0 and age_s >= 2 * recheck_s) else base_delay
                    bg = _background_check(directory, record, path, revoke, delay_override=delay, recheck_s=0.0, read_only=read_only)
                info = {'fingerprint': record['fingerprint'], 'fingerprint_entries': record['entries'], 'key': record['key'],
                        'cache': 'custody', 'custody_established': record['established'],
                        'seconds': round(time.monotonic() - t0, 3), 'entries': 'lazy',
                        'background': bg}
                return _LazyEntries({k: v for k, v in rec.items() if k != 'entries'}, verify_path.with_suffix('.entries')), info
    # When recording a new custody record (miss or forced re-verify), never trust an old fast seal / rotating slice:
    # force_full=True runs the full fingerprint + base_layer.verify so a changed layer is never recorded under an old key.
    rec, info = verify(module, module_path, directory, digest, cache_dir, force_full=force_full or (not refused), read_only=read_only)
    info['custody'] = ('refused: ' + '; '.join(refused)) if refused else 'recorded'
    if read_only:
        info['custody'] = 'read-only'
    if not refused and not read_only:
        # canon4.11 fix: the custody record holds the FULL v2 fingerprint, the value the background walk recomputes.
        info['custody_fingerprint_s'] = time.monotonic()
        full_fp, full_n = fingerprint(directory)
        info['custody_fingerprint_s'] = round(time.monotonic() - info['custody_fingerprint_s'], 2)
        _store(path, {'receipt': digest, 'modules': module_digests, 'fingerprint': full_fp,
                      'entries': full_n, 'key': info['key'], 'established': time.time(),
                      'identities': _custody_identities(directory)})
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
            _store(custody_path, dict(current, inconclusive=count))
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

    def run():
        me = threading.get_ident()
        wait = delay_s
        while wait > 0:
            entry = {'directory': directory, 'record': record, 'custody_path': custody_path, 'revoke': revoke,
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
        for attempt in range(1, CUSTODY_RETRIES + 1):
            status.update(state='running', attempt=attempt)
            t0 = time.monotonic()
            try:
                fp, n = walk()
            except BaseException as error:   # could not complete: inconclusive, never a difference
                status.update(state='inconclusive', seconds=round(time.monotonic() - t0, 2), error=repr(error)[:300])
                say({'inconclusive': True, 'attempt': attempt, 'seconds': status['seconds'], 'error': repr(error)[:200]})
                fp = None
                if attempt < CUSTODY_RETRIES:
                    time.sleep(retry_s)
                continue
            status.update(seconds=round(time.monotonic() - t0, 2), entries=n)
            break
        if fp is None:
            if not read_only:
                _note_inconclusive(custody_path, record, status)
            status['done'] = True
            return
        say({'confirmed': fp == record['fingerprint'], 'seconds': status['seconds'], 'entries': n})
        if fp == record['fingerprint']:
            status['state'] = 'confirmed'
            if not read_only:
                try:
                    _store(custody_path, dict({k: v for k, v in record.items() if k != 'inconclusive'}, established=time.time()))
                except OSError:
                    pass
            status['done'] = True
            return
        status.update(state='revoked', fingerprint=fp)   # a completed scan found a real difference
        if not read_only:
            try:
                os.unlink(custody_path)
            except OSError:
                pass
            try:
                _store(custody_path.with_suffix('.revoked'), {'at': time.time(), 'expected': record['fingerprint'], 'found': fp})
            except OSError:
                pass
        status['done'] = True
        if revoke is not None:
            revoke('base layer fingerprint differs from its custody record')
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
                          delay_override=max(e['wake_monotonic'] - now, 0.001), recheck_s=e['recheck_s'], status=e['status'])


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
        a = ap.parse_args()
        fp, n = _fingerprint_local(a.directory, a.processes)
        print(fp, n)
