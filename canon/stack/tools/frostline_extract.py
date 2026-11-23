#!/usr/bin/env python3
"""frostline_extract.py (devx DX-0002): the runtime DMG -> a verified, sealed-ready RuntimeRoot in one pass.

  7-Zip lists the RuntimeRoot subtree (`7z l -slt`) and streams every entry's bytes (`7z x -so`) in the same order;
  both run at once. This module creates every directory from the pinned manifest first, then writes each file
  straight from the stream with its final mode (0444/0555) and Apple's mtime, hashing it on the way in. Symlinks are
  created from the manifest's exact link text. Every entry must match the manifest (type, size, sha256, link text) as
  it is written: the separate verify pass (re-reading 17 GB) and the chmod pass (re-dirtying 727k inodes) are gone,
  and so are 7-Zip's absolute-link rewrite and its refused "dangerous" links.

MEASURED fresh VM (4 vCPU, StandardSSD): the old extract + verify + repair took 312 + 113 s and the seal's chmod and
walks most of its 184 s; `7z x -so` alone decodes the 16.9 GB subtree in 78 s, so file writing is what is left.

Writers: a small thread pool takes (path, bytes) jobs from the reader, so a writer blocked by dirty-page throttling
does not stall the 7-Zip pipe. Large files are written in pieces and their writeback is started at once
(sync_file_range), which keeps the disk busy and the page cache for the DMG.
"""
import ctypes
import hashlib
import os
import queue
import stat
import subprocess
import threading
import time

SYNC_FILE_RANGE_WRITE = 2
POSIX_FADV_DONTNEED = 4
try:
    _libc = ctypes.CDLL(None, use_errno=True)
    _sfr = _libc.sync_file_range
    _sfr.argtypes = [ctypes.c_int, ctypes.c_longlong, ctypes.c_longlong, ctypes.c_uint]
except (OSError, AttributeError):
    _sfr = None


BIG = 32 << 20          # files above this are written by the reader itself, in 8 MiB pieces
INFLIGHT_MIB = 512     # queued small-file payload bound


def _units(n):
    return max(1, min(n >> 20, INFLIGHT_MIB // 4))


class ExtractError(Exception):
    pass


def _listing(proc):
    """Yield one dict per `7z l -slt -ba` record (blank-line separated), streamed."""
    cur = {}
    for raw in proc.stdout:
        line = raw.decode('utf-8', 'surrogateescape').rstrip('\n')
        if not line:
            if cur:
                yield cur
                cur = {}
            continue
        k, sep, v = line.partition(' = ')
        if sep:
            cur[k] = v
    if cur:
        yield cur


class Stream:
    def __init__(self, f):
        self.f, self.buf, self.off = f, memoryview(b''), 0

    def take(self, n):
        """Exactly n bytes as a list of memoryview pieces (no joins for large files)."""
        out, need = [], n
        while need:
            if not len(self.buf):
                b = self.f.read1(8 << 20) if hasattr(self.f, 'read1') else self.f.read(8 << 20)
                if not b:
                    raise ExtractError('the stream ended %d bytes early' % need)
                self.buf = memoryview(b)
            piece = self.buf[:need]
            self.buf = self.buf[len(piece):]
            out.append(piece)
            need -= len(piece)
        self.off += n
        return out

    def at_end(self):
        if len(self.buf):
            return False
        b = self.f.read(1)
        if b:
            self.buf = memoryview(b)
            return False
        return True


def extract(sevenz, dmg, prefix, root, manifest, jobs=4, progress=None, log=lambda m: None, dirs_first=False, early_writeback=False,
            source=None, strict=False):
    """Create root (RuntimeRoot) from dmg. manifest: rel -> (kind, size, sha256, target, exec, mtime_ns).
    Returns a report like verify_tree's (counts, mismatches, census) plus timings.

    canon4.24 (setup --import): source = (records, stream) replaces 7-Zip: records yields dicts shaped like 7-Zip's
    listing ({'Path', 'Mode', 'Size'}) and stream is a Stream over the entries' bytes in the same order. The stream may
    continue after the last entry (the caller reads the rest); every check below is the same as for the DMG. strict=True stops
    at the first entry that does not match (ExtractError) instead of reporting every mismatch at the end."""
    t0 = time.monotonic()
    root = str(root)
    os.makedirs(root, exist_ok=False)
    os.chmod(root, 0o755)
    env = {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}
    if source is None:
        lst = subprocess.Popen([str(sevenz), 'l', '-slt', '-ba', str(dmg), prefix + '/*'], stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, env=env, bufsize=1 << 20)
        data = subprocess.Popen([str(sevenz), 'x', '-so', str(dmg), prefix + '/*'], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=env, bufsize=0)
        records = _listing(lst)
    else:
        lst = data = None
        records, s = source
    # Directories first (from the manifest), while 7-Zip opens the archive (~10 s).
    dirs = sorted((rel for rel, r in manifest.items() if r[0] == 'd'), key=lambda p: p.count('/'))
    made = set([''])
    pending = {}                      # dir rel -> entries still to be created inside it
    for rel in manifest:
        par = rel.rpartition('/')[0]
        pending[par] = pending.get(par, 0) + 1
    plock = threading.Lock()
    finalized = set()
    stats = {}   # rel -> (st_mode, st_size, st_mtime_ns, st_ino) of the final entry, for the seal's stat digest

    def keep(rel, st):
        stats[rel] = (st.st_mode, st.st_size, st.st_mtime_ns, st.st_ino)

    def finalize(rel):
        """rel (a directory) holds all its entries: Apple's mtime, read-only, then count it in its parent."""
        while rel:
            with plock:
                if rel in finalized:
                    return
                finalized.add(rel)
            m = manifest[rel]
            p = os.path.join(root, rel)
            os.utime(p, ns=(m[5], m[5]))
            os.chmod(p, 0o555)
            keep(rel, os.lstat(p))
            par = rel.rpartition('/')[0]
            if not par:
                return
            with plock:
                pending[par] -= 1
                left = pending[par]
            if left:
                return
            rel = par

    def done(rel):
        """a file or symlink exists completely."""
        par = rel.rpartition('/')[0]
        if not par:
            return
        with plock:
            pending[par] -= 1
            left = pending[par]
        if not left:
            finalize(par)

    def ensure_dir(rel):   # create rel and its missing parents, in stream order (keeps inodes near their parents)
        if rel in made:
            return
        ensure_dir(rel.rpartition('/')[0])
        os.mkdir(os.path.join(root, rel), 0o755)
        made.add(rel)

    if dirs_first:
        for rel in dirs:
            ensure_dir(rel)
    t_dirs = time.monotonic() - t0
    total_bytes = sum(r[1] or 0 for r in manifest.values() if r[0] == 'f')
    seen = set()
    problems = {'missing': [], 'extra': [], 'type': [], 'size': [], 'sha256': [], 'link': []}
    census = {'thin_arm64': 0, 'thin_other': 0, 'fat_with_arm64': 0, 'fat_without_arm64': 0, 'not_macho': 0}
    q = queue.Queue(maxsize=jobs * 16)
    inflight = threading.BoundedSemaphore(INFLIGHT_MIB)   # MiB of queued small-file payload
    errors = []
    written = [0]
    wlock = threading.Lock()

    def writer():
        while True:
            job = q.get()
            if job is None:
                return
            path, mode, mtime, pieces, n, rel = job
            try:
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, mode)
                try:
                    for p in pieces:
                        view = p
                        while len(view):
                            k = os.write(fd, view)
                            view = view[k:]
                    if early_writeback and n >= (1 << 20) and _sfr:
                        _sfr(fd, 0, 0, SYNC_FILE_RANGE_WRITE)
                    os.utime(fd, ns=(mtime, mtime))
                    st = os.fstat(fd)
                    if stat.S_IMODE(st.st_mode) != mode:
                        os.fchmod(fd, mode)
                        st = os.fstat(fd)
                    keep(rel, st)
                finally:
                    os.close(fd)
                with wlock:
                    written[0] += n
                done(rel)
            except OSError as e:
                errors.append('%s: %s' % (path, e))
            finally:
                for _ in range(_units(n)):
                    inflight.release()

    threads = [threading.Thread(target=writer, daemon=True) for _ in range(jobs)]
    for t in threads:
        t.start()
    if source is None:
        s = Stream(data.stdout)
    pre = prefix + '/'
    n_items = 0
    last = 0.0
    try:
        for it in records:
            path = it.get('Path', '')
            if not path.startswith(pre):
                continue
            rel = path[len(pre):]
            mode_s = it.get('Mode', '')
            kind = 'd' if mode_s.startswith('d') else 'l' if mode_s.startswith('l') else 'f' if mode_s.startswith('-') else '?'
            size = int(it.get('Size') or 0)
            n_items += 1
            m = manifest.get(rel)
            if m is None:
                problems['extra'].append(rel)
                if kind != 'd':
                    s.take(size)
                continue
            if rel in seen:
                raise ExtractError('7-Zip listed %s twice' % rel)
            seen.add(rel)
            if m[0] != kind:
                problems['type'].append(rel)
                if kind != 'd':
                    s.take(size)
                continue
            if kind == 'd':
                ensure_dir(rel)
                if not pending.get(rel):   # empty directory: complete now
                    finalize(rel)
                continue
            ensure_dir(rel.rpartition('/')[0])
            if kind == 'l':
                text = b''.join(bytes(p) for p in s.take(size)).rstrip(b'\0').decode('utf-8', 'surrogateescape')
                if text != m[3]:
                    problems['link'].append(rel)
                os.symlink(m[3], os.path.join(root, rel))   # Apple's exact link text (the manifest pins it)
                os.utime(os.path.join(root, rel), ns=(m[5], m[5]), follow_symlinks=False)
                keep(rel, os.lstat(os.path.join(root, rel)))
                done(rel)
                continue
            if size != m[1]:
                problems['size'].append(rel)
                s.take(size)
                continue
            mode = 0o555 if m[4] else 0o444
            path = os.path.join(root, rel)
            if size > BIG:   # stream big files straight to disk in pieces (never whole in memory)
                h = hashlib.sha256()
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
                head = b''
                try:
                    left = size
                    while left:
                        for p in s.take(min(left, 8 << 20)):
                            if not head:
                                head = bytes(p[:4096])
                            h.update(p)
                            view = p
                            while len(view):
                                k = os.write(fd, view)
                                view = view[k:]
                            left -= len(p)
                        if early_writeback and _sfr:
                            _sfr(fd, 0, 0, SYNC_FILE_RANGE_WRITE)
                    os.utime(fd, ns=(m[5], m[5]))
                    os.fchmod(fd, mode)
                    keep(rel, os.fstat(fd))
                finally:
                    os.close(fd)
                if h.hexdigest() != m[2]:
                    problems['sha256'].append(rel)
                    os.unlink(path)
                    continue
                census[_macho_kind(head)] += 1
                with wlock:
                    written[0] += size
                done(rel)
            else:
                pieces = s.take(size)
                h = hashlib.sha256()
                for p in pieces:
                    h.update(p)
                if h.hexdigest() != m[2]:
                    problems['sha256'].append(rel)
                    continue
                head = bytes(pieces[0][:4096]) if pieces else b''
                census[_macho_kind(head)] += 1
                for _ in range(_units(size)):
                    inflight.acquire()
                if errors:
                    raise ExtractError('write failed: ' + errors[0])
                q.put((path, mode, m[5], pieces, size, rel))
            if strict and (problems['sha256'] or problems['size'] or problems['type'] or problems['link'] or problems['extra']):
                raise ExtractError('%s does not match the pinned manifest' % rel)
            if progress and time.monotonic() - last > 0.25:
                last = time.monotonic()
                progress(written[0], total_bytes, len(seen))
        if source is None and not s.at_end():
            raise ExtractError('7-Zip stream has bytes after the last listed entry')
    finally:
        for _ in threads:
            q.put(None)
        for t in threads:
            t.join()
        for p in (lst, data):
            if p is not None and p.poll() is None:
                p.stdout.close()
                p.wait(timeout=60)
    if source is None:
        err = data.stderr.read().decode(errors='replace')[-600:]
        if lst.returncode or data.returncode:
            raise ExtractError('7-Zip exited %s/%s: %s' % (lst.returncode, data.returncode, err.strip()))
    if errors:
        raise ExtractError('write failed: ' + errors[0])
    created = []
    for rel in dirs:   # manifest directories the stream never named carry no content: create them (as the old path did)
        if rel not in seen:
            ensure_dir(rel)
            seen.add(rel)
            created.append(rel)
            if not pending.get(rel):
                finalize(rel)
    problems['missing'] = sorted(set(manifest) - seen)
    t_write = time.monotonic() - t0
    # Any directory not finalized in flight (only after a mismatch): deepest first.
    for rel in sorted(dirs, key=lambda p: -p.count('/')):
        if rel not in finalized:
            p = os.path.join(root, rel)
            os.utime(p, ns=(manifest[rel][5], manifest[rel][5]))
            os.chmod(p, 0o555)
            keep(rel, os.lstat(p))
    if progress:
        progress(written[0], total_bytes, len(seen))
    report = {
        'seconds': round(time.monotonic() - t0, 2), 'write_seconds': round(t_write, 2), 'dirs_finalized_in_flight': len(finalized),
        'entries': len(seen), 'listed': n_items, 'created_empty_dirs': len(created), 'bytes': written[0], 'manifest_entries': len(manifest),
        'missing': len(problems['missing']), 'missing_sample': problems['missing'][:20],
        'extra': len(problems['extra']), 'extra_sample': problems['extra'][:20],
        'type_mismatch': len(problems['type']), 'size_mismatch': len(problems['size']),
        'sha256_mismatch': len(problems['sha256']), 'symlink_target_mismatch': len(problems['link']),
        'mismatch_sample': (problems['type'] + problems['size'] + problems['sha256'] + problems['link'])[:20],
        'files_sha256_checked': sum(1 for r in seen if manifest[r][0] == 'f') - len(problems['sha256']) - len(problems['size']),
        'mach_o_census': census, 'verified': 'in flight: every entry against the pinned manifest as it was written',
    }
    report['stats'] = stats
    report['ok'] = not any(report[k] for k in ('missing', 'extra', 'type_mismatch', 'size_mismatch', 'sha256_mismatch',
                                               'symlink_target_mismatch')) and census['thin_other'] == 0 and census['fat_without_arm64'] == 0
    return report


GPU_AIR64 = 0x01000017   # the cputype of Apple's fat .metallib slices (MEASURED 24B8117 CoreImage.metallib: two such slices)


def _macho_kind(head, cpu=0x0100000c):
    import struct
    if len(head) < 8:
        return 'not_macho'
    magic = struct.unpack('<I', head[:4])[0]
    if magic == 0xfeedfacf:
        return 'thin_arm64' if struct.unpack('<I', head[4:8])[0] == cpu else 'thin_other'
    if head[:4] in (b'\xca\xfe\xba\xbe', b'\xca\xfe\xba\xbf'):
        n = struct.unpack('>I', head[4:8])[0]
        if 0 < n < 16:
            step = 20 if head[3] == 0xbe else 32
            cpus = [struct.unpack('>I', head[8 + i * step:12 + i * step])[0] for i in range(n) if 12 + i * step <= len(head)]
            if cpus and all(c == GPU_AIR64 for c in cpus):
                return 'not_macho'   # lab 3 v190: a fat Metal library (27.2 CoreImage.metallib), GPU code, not a CPU image
            return 'fat_with_arm64' if cpu in cpus else 'fat_without_arm64'
    return 'not_macho'
