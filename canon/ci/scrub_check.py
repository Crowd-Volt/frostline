#!/usr/bin/env python3
"""scrub_check.py: how far is the tree (and a kit) from publishable? Counts by class. REPORT ONLY: it exits 0 with hits.

  scrub_check.py [--ref REF] [--git-dir DIR] [--kit KIT.tar] [--words FILE] [--json] [--top N]
  scrub_check.py --gate --kit FILE [--words FILE] [--top N] [--redact] [--own-repo OWNER/NAME]

--gate (2026-12-14, root: the kit-output sweep is a gate) reads only the kit and refuses it (exit 1) when any word of any kind
is in an entry's header (its name, a link's target, owner names, pax values) or its bytes, text or binary alike, and in every
folder: notes and tests ship in a kit too. What a file or member is comes from its first bytes: a tar (plain, gzip,
bzip2, xz or zstd) is read member by member, a compressed stream is unpacked and a zip entry by entry, nested up to 4 deep, and
one the gate cannot open (7z, rar, lz4, a broken stream) is CANNOT RUN, never packed bytes that pass. The
strings of a compiled Python file are read each by itself (spelled_apart). An allow literal (longest
first, optionally limited to `paths`) is taken out of the header and the bytes first. release.py promote runs it on every file
it would publish (SEC pre-flip sweep row 21), the notes and the title, and a public kit build runs it on its output. A member is
cut into pieces every CPU scans at once (one 240 MB setup manifest on one worker took over 600 s, MEASURED 12-15 on the 4.38.40
kit); a worker that dies is CANNOT RUN, never a hang. The 4.38.39 kit had 143 files with a home path, 213 with the runner's
old folder name, 34 with the handle and 27 with a lab host name, most of them in lab-built products the export never held.

--redact (2026-12-21, the public pull-request check): a FAIL names each entry and the kinds and counts of what it carries, never
a word it matched, and an entry whose own path carries a word only by its place in the kit. Its output is safe in a public log.

--own-repo (2026-12-27): the address of the repository that is released is public with it, so it is no word, in whatever member it stands.
It counts only whole: the owner alone, another repository of the owner, a longer name and a path that climbs out of it are still words.

It reads the files of REF (default HEAD) straight from the object store, so a work tree is not needed and an edited or
untracked file is never counted. Step 0 of a private note: a later release makes it a gate; until then
it only measures.

What it looks for is NOT in this file. The word list (the private app's names and hosts, home and lab paths, lab host
names) and the scope (which folders the public tree will hold) are in a private file, by default
canon/valtools/common/scrub-words.json, so this tool can be public and the list cannot. Without the list it exits 2.

Classes (the design note's):
  R  runner rename   the runner's directory name and the app's name in files that ship
  P  paths and hosts home paths, lab paths, lab host names, network names, the handle, in files that ship
  T  tests           any hit in a test or fixture file (rewritten to a neutral sample app, or dropped)
  N  notes           any hit in a file that will not ship (it leaves the kit and the export unedited)
  names              files whose own path carries a word (renamed or dropped)
Files outside the scope are not read at all. Exit 0 = measured, 2 = could not run."""
import argparse
import bz2
import collections
import concurrent.futures
import ctypes
import fnmatch
import gzip
import io
import json
import lzma
import multiprocessing
import os
import re
import signal
import subprocess
import sys
import tarfile
import threading
import zipfile
import zlib
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
WORDS = REPO / 'canon/valtools/common/scrub-words.json'
R_KINDS = ('runner_path', 'app_name', 'app_host')   # every other kind is class P


class CannotRun(Exception):
    pass


def load_words(path):
    try:
        d = json.loads(Path(path).read_text())
    except (OSError, ValueError) as e:
        raise CannotRun('no usable word list at %s (%s). The list is private: canon/valtools/common/scrub-words.json' % (path, e))
    names = list(d.get('kinds') or {})
    if not names:
        raise CannotRun('%s has no kinds' % path)
    # One pass: the kinds are alternatives in the file's order, so where two could start at the same byte the earlier
    # one owns the span, and matches never overlap (a home path is not also counted as the handle inside it).
    rx = re.compile(b'|'.join(b'(?P<k%d>%s)' % (i, d['kinds'][k].encode()) for i, k in enumerate(names)), re.I)
    return d, (names, rx)


def in_any(path, globs):
    """A rule ending in / is a folder, one with * is a pattern (* crosses /), anything else is one file."""
    for g in globs:
        if g.endswith('/') or g == '':
            if path.startswith(g):
                return True
        elif '*' in g:
            if fnmatch.fnmatch(path, g):
                return True
        elif path == g:
            return True
    return False


def file_class(path, cfg):
    """None = outside the scope (not read); else 'N', 'T' or 'S' (ships)."""
    if not in_any(path, cfg['scope']) or in_any(path, cfg.get('self', [])):
        return None
    if in_any(path, cfg.get('notes', [])):
        return 'N'
    if in_any(path, cfg.get('tests', [])):
        return 'T'
    return 'S'


def scan(files, cfg, kinds):
    """files: iterable of (path, bytes). Returns the report dict."""
    cls = {c: {'files': 0, 'hits': 0, 'kinds': collections.Counter(), 'folders': collections.Counter()} for c in 'RPTN'}
    names, seen, per_file = [], 0, {}
    kind_names, rx = kinds
    for path, data in files:
        fc = file_class(path, cfg)
        if fc is None:
            continue
        seen += 1
        if rx.search(path.encode()):
            names.append(path)
        found = collections.Counter(kind_names[int(m.lastgroup[1:])] for m in rx.finditer(data))
        if not found:
            continue
        folder = '/'.join(path.split('/')[:3 if path.startswith(('canon/', 'runtime/')) else 2])
        split = {'N': {'N': found}, 'T': {'T': found}}.get(fc) or {
            'R': collections.Counter({k: n for k, n in found.items() if k in R_KINDS}),
            'P': collections.Counter({k: n for k, n in found.items() if k not in R_KINDS})}
        for c, cnt in split.items():
            if cnt:
                cls[c]['files'] += 1
                cls[c]['hits'] += sum(cnt.values())
                cls[c]['kinds'].update(cnt)
                cls[c]['folders'][folder] += sum(cnt.values())
        per_file[path] = dict(found)
    return {'files_in_scope': seen, 'classes': cls, 'names': sorted(names), 'per_file': per_file}


def tree_files(ref, git_dir):
    git = ['git'] + (['--git-dir', str(git_dir)] if git_dir else ['-C', str(REPO)])
    ls = subprocess.run(git + ['ls-tree', '-r', '-z', ref], capture_output=True)
    if ls.returncode:
        raise CannotRun('cannot read %s: %s' % (ref, ls.stderr.decode()[:200].strip()))
    rows = [r.split(b'\t', 1) for r in ls.stdout.split(b'\0') if r]
    rows = [(meta.split()[2], name.decode('utf-8', 'surrogateescape')) for meta, name in rows if meta.split()[1] == b'blob']

    def gen():
        p = subprocess.Popen(git + ['cat-file', '--batch'], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        try:
            for sha, name in wanted:
                p.stdin.write(sha + b'\n')
                p.stdin.flush()
                size = int(p.stdout.readline().split()[2])
                data = p.stdout.read(size)
                p.stdout.read(1)
                yield name, data
        finally:
            p.stdin.close()
            p.wait()
    wanted = rows
    return rows, gen


# SEC-3163 fold 3: what a stream is comes from its first bytes, never its name. A compressed stream the gate cannot open is
# CANNOT RUN (exit 2): its words would be read as packed bytes, which never match, and pass.
MAGIC = ((b'\xfd7zXZ\x00', 'xz'), (b'\x1f\x8b\x08', 'gzip'), (b'\x28\xb5\x2f\xfd', 'zstd'), (b'PK\x03\x04', 'zip'),
         (b'PK\x05\x06', 'zip'), (b'7z\xbc\xaf\x27\x1c', '7z'), (b'Rar!\x1a\x07', 'rar'), (b'\x04\x22\x4d\x18', 'lz4'))
DEPTH = 4             # a stream or archive inside another (a .tar.gz member that is itself gzip) is opened this many times deep
UNPACK_CAP = 4 << 30  # bytes one release file may unpack to, all members and layers (the 4.38.40 kit: about 0.5 GB; SEC-3165)
FIELD_MAX = 1 << 20   # bytes a gzip FNAME or FCOMMENT may run before its zero (SEC-3363 F4: one with none was held whole)
STREAMS = {'xz': lzma.LZMADecompressor, 'gzip': lambda: zlib.decompressobj(31), 'bzip2': bz2.BZ2Decompressor}


class Budget:
    """What is left of UNPACK_CAP for one release file: past it, CANNOT RUN (a bomb would take the box's memory first)."""

    def __init__(self):
        self.left = UNPACK_CAP

    def take(self, n, what):
        self.left -= n
        if self.left < 0:
            raise CannotRun('%s unpacks past %d bytes (UNPACK_CAP), too much to read' % (what, UNPACK_CAP))


class Fields(bytes):
    """What a container holds besides its compressed bodies (gzip's header fields, zstd's skippable frames, all of a zip
    but its entries' bodies), read for words as it is and never unpacked. A compressed body is noise: any short word turns
    up in it by chance (a vault-like four bytes at byte 1,585,623 of a 15 MB .tar.xz failed a canary build, 12-17), and
    what it unpacks to is read entry by entry anyway."""


def _gzip_header(data, what):
    """A gzip member's header at the start of DATA -> (its FEXTRA, FNAME and FCOMMENT: the bytes zlib drops, SEC-3165 D), or
    None while DATA may still be cut short of its end. Bytes that are no gzip member: CannotRun."""
    if data[:3] != b'\x1f\x8b\x08'[:len(data[:3])]:
        raise CannotRun('%s: bytes after a gzip member that are not one' % what)
    if len(data) < 10:
        return None
    flags, at, out = data[3], 10, []
    if flags & 4:   # FEXTRA
        size = int.from_bytes(data[at:at + 2], 'little')
        if len(data) < at + 2 + size:
            return None
        out.append(data[at + 2:at + 2 + size])
        at += 2 + size
    for bit in (8, 16):   # FNAME, FCOMMENT: zero-terminated
        if flags & bit:
            end = data.find(b'\0', at, at + FIELD_MAX + 1)
            if end < 0:
                if len(data) > at + FIELD_MAX:
                    raise CannotRun('%s: a gzip name or comment longer than %d bytes (FIELD_MAX)' % (what, FIELD_MAX))
                return None
            out.append(data[at:end])
            at = end + 1
    return out


def _zstd_fields(data, what):
    """The payload of every skippable frame; a data
    frame is walked block by block only to find its end (RFC 8878)."""
    try:
        return _zstd_walk(data, what)
    except IndexError:
        raise CannotRun('%s: a zstd frame cut short' % what) from None


def _zstd_walk(data, what):
    out, at = [], 0
    while at < len(data):
        magic = int.from_bytes(data[at:at + 4], 'little')
        if 0x184D2A50 <= magic <= 0x184D2A5F:
            size = int.from_bytes(data[at + 4:at + 8], 'little')
            if at + 8 + size > len(data):
                raise CannotRun('%s: a zstd skippable frame cut short' % what)
            out.append(data[at + 8:at + 8 + size])
            at += 8 + size
        elif magic == 0xFD2FB528:
            fhd = data[at + 4]
            single = fhd >> 5 & 1
            at += 5 + (0 if single else 1) + (0, 1, 2, 4)[fhd & 3] + ((1 if single else 0), 2, 4, 8)[fhd >> 6]
            while True:
                if at + 3 > len(data):
                    raise CannotRun('%s: a zstd frame cut short' % what)
                head = int.from_bytes(data[at:at + 3], 'little')
                at += 3 + (1 if head >> 1 & 3 == 1 else head >> 3)   # an RLE block holds one byte
                if head & 1:
                    break
            at += 4 if fhd & 4 else 0   # the content checksum
            if at > len(data):
                raise CannotRun('%s: a zstd frame cut short' % what)
        elif not data[at:].strip(b'\0'):
            break
        else:
            raise CannotRun('%s: bytes in a zstd stream that are no frame' % what)
    return b'\n'.join(out)


def _zip_entries(data, what):
    """(info, start, end) of every entry of the zip DATA, END being where its compressed body ends, in file order. A zip
    zipfile cannot list, an entry with no local header where the directory says, a local name that is not the directory's,
    or a body that runs past the end, into the next entry or into the directory: CannotRun. (zipfile refuses overlapping
    entries itself only from Python 3.12, and only as it reads one; the gate reads the bodies itself, so it checks.)"""
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            infos, directory = z.infolist(), z.start_dir
    except (zipfile.BadZipFile, OSError, ValueError) as e:
        raise CannotRun('%s: a zip that does not unpack (%s)' % (what, e))
    out = []
    for i in infos:
        at = i.header_offset
        local = data[at:at + 30]
        if len(local) < 30 or local[:4] != b'PK\x03\x04':
            raise CannotRun('%s: zip entry %r has no local header where the directory says' % (what, i.filename))
        size = int.from_bytes(local[26:28], 'little')
        name = data[at + 30:at + 30 + size].decode('utf-8' if i.flag_bits & 0x800 else 'cp437', 'replace')
        if name != i.orig_filename:
            raise CannotRun('%s: zip entry %r is named %r in its local header' % (what, i.filename, name))
        start = at + 30 + size + int.from_bytes(local[28:30], 'little')
        if start + i.compress_size > len(data):
            raise CannotRun('%s: zip entry %r runs past the end of the file' % (what, i.filename))
        out.append((i, start, start + i.compress_size))
    out.sort(key=lambda e: e[0].header_offset)
    for (i, _, end), nxt in zip(out, [e[0].header_offset for e in out[1:]] + [directory]):
        if end > nxt:
            raise CannotRun('%s: zip entry %r runs into the next entry or the directory' % (what, i.filename))
    return out


def _zip_fields(data, what):
    """Every byte of the zip DATA but its entries' compressed bodies: the local headers (names and extra fields), any bytes
    before, between and after the entries, the central directory (names, comments, extra fields) and the end record with
    its comment (zipfile drops all but the names; SEC-3165 D). zip_body() holds each body to exactly its stored size."""
    out, at = [], 0
    for _, start, end in _zip_entries(data, what):
        out.append(data[at:start])
        at = end
    out.append(data[at:])
    return b'\n'.join(out)


def zip_body(info, body, what):
    """What the zip entry INFO unpacks to from BODY, its compress_size bytes. The stream must end exactly at the end of
    BODY (SEC-3363 F1: bytes after a deflate or bzip2 end mark are skipped by zipfile, and _zip_fields does not read them
    either) and unpack to its file_size and CRC-32. Encrypted, or another method: CannotRun."""
    name = '%s!%s' % (what, info.filename)
    if info.flag_bits & 1:
        raise CannotRun('%s is encrypted, which the gate cannot read' % name)
    if info.compress_type == zipfile.ZIP_STORED:
        out, whole = body, True
    elif info.compress_type in (zipfile.ZIP_DEFLATED, zipfile.ZIP_BZIP2):
        d = zlib.decompressobj(-15) if info.compress_type == zipfile.ZIP_DEFLATED else bz2.BZ2Decompressor()
        try:
            out = d.decompress(body, info.file_size + 1)
        except (zlib.error, OSError, EOFError, ValueError) as e:
            raise CannotRun('%s: a zip entry that does not unpack (%s)' % (name, e))
        whole = d.eof and not d.unused_data and not getattr(d, 'unconsumed_tail', b'')
    else:
        raise CannotRun('%s: zip method %d, which the gate cannot read' % (name, info.compress_type))
    if not whole:
        raise CannotRun('%s: its stream does not end exactly at its stored size (bytes after its end mark, or cut)' % name)
    if len(out) != info.file_size or zlib.crc32(out) != info.CRC:
        raise CannotRun('%s does not unpack to its stored size and CRC' % name)
    return out


def container_fields(kind, data, what):
    """What a zstd or zip container carries besides its compressed bodies: zstd's skippable frames, and all of a zip but
    its entries' bodies. gzip's own fields are read as inflate() unpacks it; xz and bzip2 carry none (their headers are
    flags, sizes and checks)."""
    if kind == 'zstd':
        return Fields(_zstd_fields(data, what))
    if kind == 'zip':
        return Fields(_zip_fields(data, what))
    return Fields(b'')


def packing(data):
    """The compression or archive format DATA starts with, or None."""
    for magic, name in MAGIC:
        if data.startswith(magic):
            return name
    if data[:3] == b'BZh' and data[3:4] in b'123456789' and data[4:10] == b'1AY&SY':
        return 'bzip2'
    if data[1:4] == b'\x2a\x4d\x18' and 0x50 <= data[0] <= 0x5f:   # a zstd skippable frame (SEC-3165 C): zstd reads past it
        return 'zstd'
    return None


def is_tar(data):
    """DATA starts with a tar header: ustar magic, or an old (v7) header whose checksum holds (SEC-3165 B: read as raw bytes,
    a v7 tar's gzip member was never opened)."""
    if len(data) < 512:
        return False
    if data[257:262] == b'ustar':
        return True
    try:
        tarfile.TarInfo.frombuf(data[:512], 'utf-8', 'surrogateescape')
    except tarfile.HeaderError:
        return False
    return True


def safe_name(name, what):
    """NAME as an entry of WHAT, refused when it climbs (a `..` part) or is absolute: a folder's allow would hold for it."""
    if name.startswith('/') or '..' in name.split('/'):
        raise CannotRun('%s holds an entry named %r, which leaves its folder' % (what, name))
    return name[2:] if name.startswith('./') else name


def inflate(kind, chunks, what, budget, fields=None, keep_out=True):
    """Every member of the KIND stream CHUNKS gives, laid end to end (b'' when not KEEP_OUT: only checked, still counted
    against BUDGET, SEC-3363 F4). A cut stream, bytes after the last end mark that are not zeros (SEC-3165: lzma and bz2
    dropped them), or more than the budget: CannotRun.
    FIELDS, a list, gets each gzip member's header fields, read in the same pass (_gzip_header)."""
    out, d, pending = [], STREAMS[kind](), b''
    header = kind == 'gzip' and fields is not None   # a member's header is still to be read

    def keep(piece):
        budget.take(len(piece), what)
        if keep_out:
            out.append(piece)
    try:
        for chunk in chunks:
            pending += chunk
            while pending:
                if d.eof:
                    pending = pending.lstrip(b'\0')
                    if not pending:
                        break
                    d = STREAMS[kind]()   # another member (gzip, xz and bzip2 may hold several)
                    header = kind == 'gzip' and fields is not None
                if header:
                    got = _gzip_header(pending, what)
                    if got is None:   # the header goes on in the next chunk
                        break
                    fields.extend(got)
                    header = False
                keep(d.decompress(pending, 1 << 24))
                pending = d.unused_data if d.eof else getattr(d, 'unconsumed_tail', b'')
                while not d.eof and not pending and not getattr(d, 'needs_input', True):   # lzma and bz2 hold output back
                    keep(d.decompress(b'', 1 << 24))
                if not d.eof and not pending:
                    break
    except (lzma.LZMAError, zlib.error, OSError, EOFError, ValueError) as e:
        raise CannotRun('%s: a %s stream that does not unpack (%s)' % (what, kind, e))
    if not d.eof:   # a member's header cut short leaves a new decompressor that never ended
        raise CannotRun('%s: the %s stream ends before its end mark (a cut file)' % (what, kind))
    return b''.join(out)


def _unzstd(data, what, budget):
    p = subprocess.Popen(['zstd', '-dcq'], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    out = []
    try:
        feed = threading.Thread(target=lambda: (p.stdin.write(data), p.stdin.close()), daemon=True)
        feed.start()
        while chunk := p.stdout.read(1 << 20):
            budget.take(len(chunk), what)
            out.append(chunk)
    except (CannotRun, OSError):
        p.kill()
        raise
    finally:
        p.stdout.close()
        rc = p.wait()
    if rc:
        raise CannotRun('zstd could not unpack %s (rc %d)' % (what, rc))
    return b''.join(out)


def rest_is_zero(f, what):
    """The bytes after a tar's end: only zeros (the end blocks and their padding). A second archive after them is unread."""
    while chunk := f.read(1 << 20):
        if chunk.strip(b'\0'):
            raise CannotRun('%s has bytes after its end-of-archive blocks' % what)


def expand(path, header, data, budget, depth=0):
    """(path, header, bytes) for an entry and everything inside it: a compressed stream unpacked, a tar's or a zip's entries
    named PATH!NAME (each with its own header). Too deep, a format the gate cannot read, or a stream that will not unpack:
    CannotRun."""
    kind = None if isinstance(data, Fields) else packing(data) or ('tar' if is_tar(data) else None)
    if kind is None:
        yield path, header, data
        return
    if depth >= DEPTH:
        raise CannotRun('%s: %s nested more than %d deep' % (path, kind, DEPTH))
    if kind in STREAMS:   # gzip's own fields too: its name, comment and extra field (SEC-3165 D)
        fields = []
        inner = inflate(kind, [data], path, budget, fields)
        yield path, b'', Fields(b'\n'.join(fields))
        yield from expand(path, header, inner, budget, depth + 1)
        return
    if kind != 'tar':   # the container's own fields: a zip's all but its bodies, a zstd skippable frame (SEC-3165 C, D)
        yield path, b'', container_fields(kind, data, path)
    if kind == 'zstd':
        yield from expand(path, header, _unzstd(data, path, budget), budget, depth + 1)
    elif kind == 'zip':
        yield path, header, b''
        for i, start, end in _zip_entries(data, path):
            if '\\' in i.filename:   # SEC-3165 E: a Windows extractor reads `\` as a folder
                raise CannotRun('%s holds an entry named %r, with a backslash' % (path, i.filename))
            name = safe_name(i.filename, path)
            budget.take(i.file_size, path)
            yield from expand(path + '!' + name, name.encode(), zip_body(i, data[start:end], path), budget, depth + 1)
    elif kind == 'tar':
        yield path, header, b''
        for name, h, d in tar_entries(io.BytesIO(data), path, budget):
            yield from expand(path + '!' + name, h, d, budget, depth + 1)
    else:
        raise CannotRun('%s: a %s stream, which the gate cannot read' % (path, kind))


def _header(m):
    parts = [m.name, m.linkname, m.uname, m.gname] + ['%s=%s' % kv for kv in sorted(m.pax_headers.items())]
    return '\n'.join(p for p in parts if p).encode('utf-8', 'surrogateescape')


def tar_entries(fileobj, what, budget, stream=False):
    """(name, header, bytes) of every member of the tar FILEOBJ (every type: a directory or link has no bytes), then the check
    that nothing but zeros follows its end."""
    try:
        if not stream:
            fileobj.seek(0)
        t = tarfile.open(fileobj=fileobj, mode='r|' if stream else 'r:')
        with t:
            for m in t:
                name = safe_name(m.name, what)
                if m.isfile():
                    budget.take(m.size, what)
                yield name, _header(m), t.extractfile(m).read() if m.isfile() else b''
            if not stream:
                t.fileobj.seek(t.offset)
            rest_is_zero(t.fileobj, what)
    except (tarfile.TarError, EOFError, lzma.LZMAError, zlib.error, OSError) as e:
        raise CannotRun('cannot read %s: %s' % (what, e))


def release_files(path, budget=None):
    """(name, header, bytes) of every entry a release file holds: a tar's members (plain, or a gzip, bzip2, xz or zstd stream
    that runs to its end), or the file itself, whose bytes expand() reads further."""
    budget = budget or Budget()
    try:
        with open(path, 'rb') as f:
            head = f.read(512)
        kind = packing(head)
        if kind in STREAMS and tarfile.is_tarfile(path):
            fields = []   # a gzip name or comment (SEC-3165 D)
            # the whole stream runs to its end mark, with nothing but zeros after it; this pass gets its own UNPACK_CAP, as
            # kit_files' read of the same bytes counts against BUDGET
            with open(path, 'rb') as f:
                inflate(kind, iter(lambda: f.read(1 << 20), b''), Path(path).name, Budget(), fields, keep_out=False)
            yield Path(path).name, b'', Fields(b'\n'.join(fields))
            yield from kit_files(path, budget)
            return
        if kind == 'zstd' or (kind is None and is_tar(head)):
            if kind == 'zstd':
                yield Path(path).name, b'', container_fields(kind, Path(path).read_bytes(), Path(path).name)   # SEC-3165 C
            yield from kit_files(path, budget, kind == 'zstd')
            return
        data = Path(path).read_bytes()
    except OSError as e:
        raise CannotRun('cannot read %s: %s' % (path, e))
    name = Path(path).name
    yield name, name.encode(), data


def kit_files(kit, budget=None, zst=False):
    """(name, header, bytes) of every member of KIT: a tar (plain, gzip, bzip2 or xz), or one read through zstd"""
    budget = budget or Budget()
    what = Path(kit).name
    if not zst:
        try:
            t = tarfile.open(kit)
        except (tarfile.TarError, OSError, EOFError) as e:
            raise CannotRun('cannot read the kit %s: %s' % (kit, e))
        with t:   # the transparent decompression tarfile chose, read as a seekable file
            yield from tar_entries(t.fileobj, what, budget)
        return
    unzst = subprocess.Popen(['zstd', '-dcq', '--', str(kit)], stdout=subprocess.PIPE)
    try:
        yield from tar_entries(unzst.stdout, what, budget, stream=True)
    finally:
        unzst.stdout.close()
        if unzst.wait():
            raise CannotRun('zstd could not unpack the kit %s (rc %d)' % (kit, unzst.returncode))


_GATE = {}
PIECE = 4 << 20   # a member is scanned in pieces of this many bytes, each on its own worker
REACH = 4096      # each piece also reads this far on both sides: a word (or an allow literal) longer than this could be cut
WINDOW = 4        # pieces in flight per worker: the parent holds no more than this many of a big member at once


# What may follow our own address (allow_pattern's `edge`), as the word list has it: its end, a quote or a space, a version, or a path inside the
# repository. `owner/name-private` is another repository, and `owner/name/../other` leaves this one.
NO_WAY_OUT = r"""(?![^\s'"`]*(?:\.\.|%2[eE]|%25|\\))"""
OWN_EDGE = r"""(?:\.git)?(?:\Z|[\s'"`]|[)#]""" + NO_WAY_OUT + r'|@(?:v|alpha-)\d' + NO_WAY_OUT + '|/' + NO_WAY_OUT + r'[^./\s])'


def allow_rules(cfg, kit=False, own_repo=None):
    """[(pattern bytes, path rules or None)], longest literal first: where two literals start at one byte, the longer is taken
    out. An entry's `paths` (optional, the list's own path rules) limits it to those files (fold 4); its
    `edge` (optional, a regular expression) is what must follow it, so `owner/repo` never also allows `owner/repo-private`
    KIT (the gate on a release file): an entry's `kit_paths` also hold, each one exact member name, for a
    file the kit ships under another name than its source's (the kit's LICENSE is canon/stack/legal/LICENSE). The tree and
    the export read `paths` only, so the repository's own file of that name stays refused.
    OWN_REPO (the gate, --own-repo): the address OWNER/NAME of the repository that is released holds in every member."""
    rules = [(own_repo.encode(), None, OWN_EDGE)] if own_repo else []
    for a in cfg.get('allow', []):
        if not a.get('literal'):
            continue
        paths, extra = a.get('paths'), a.get('kit_paths') or []
        bad = [m for m in extra if not isinstance(m, str) or not m or m.endswith('/') or m.startswith('/') or '*' in m
               or '..' in m.split('/')]
        if bad or (extra and paths is None):
            raise CannotRun('allow %r: kit_paths %r must be exact member names, beside paths' % (a['literal'][:40], bad or extra))
        rules.append((a['literal'].encode(), paths + extra if kit and paths is not None else paths, a.get('edge')))
    return [(allow_pattern(lit, edge), paths) for lit, paths, edge in sorted(rules, key=lambda r: -len(r[0]))]


IPV6 = re.compile(rb'[0-9A-Fa-f]*:[0-9A-Fa-f:.]*')


def allow_pattern(lit, edge=None):
    """The pattern for one allow literal (bytes): it matches a whole value, never the start or end of a longer one
    What may not touch it is what would make a longer value of its
    kind, as the word list's own address rules read one: an IPv4-shaped end, a digit or a dot and a digit; an IPv6 literal's
    end, a hex digit or a `:` and a hex digit; a name's end, a letter, a digit, a `-`, or (after it) a dot and a letter or
    digit; before a name, a letter, a `-` or a digit that follows one of those (a lone digit may: binaries put length
    bytes there). A literal that starts or ends with other text (`"10.2.3.`) sets its own edge there; `edge` (optional, a
    regular expression), where given, is what must follow it instead.
    The gate compiles these with re.I; export.Spec compiles them without it on purpose, so the export masks only the
    literal's own case and is the stricter side. Do not add re.I there."""
    pat = re.escape(lit)
    if IPV6.fullmatch(lit):
        before, after = rb'(?<![0-9A-Fa-f:])', rb'(?![0-9A-Fa-f]|:[0-9A-Fa-f])'
    else:
        # a name's literal may follow one lone digit (one not after a letter, digit or `-`): a Go symbol table stores
        # `github.com/owner/mod` after a length byte that is often an ASCII digit (12-17: the 4.38.46 kit's goru binary,
        # `\x000github.com/...`, read as the handle). Two digits, or a digit after a name's own letters, still make a longer
        # name. An address literal (one that starts with a digit) refuses any digit.
        before = rb'(?<![0-9])(?<![0-9]\.)' if lit[:1].isdigit() else rb'(?<![A-Za-z-])(?<![A-Za-z0-9-][0-9])'
        after = rb'(?![0-9])(?!\.[0-9])' if lit[-1:].isdigit() else rb'(?![0-9A-Za-z-]|\.[0-9A-Za-z])'
    if lit[:1].isalnum():
        pat = before + pat
    if lit[-1:].isalnum() and not edge:
        pat += after
    return pat + (b'(?=%s)' % edge.encode() if edge else b'')


def allow_for(rules, path, cache):
    """The allow pattern for PATH: the literals with no path rule and those whose rules cover PATH."""
    use = tuple(i for i, (_, paths) in enumerate(rules) if paths is None or in_any(path, paths))
    if use not in cache:
        cache[use] = re.compile(b'|'.join(rules[i][0] for i in use), re.I) if use else None
    return cache[use]


def _gate_start(names, rx, rules, parent):
    """A worker: it dies with the gate."""
    if ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGKILL, 0, 0, 0):   # PR_SET_PDEATHSIG
        raise OSError(ctypes.get_errno(), 'prctl(PR_SET_PDEATHSIG)')
    if os.getppid() != parent:   # the gate died before the line above
        os._exit(1)
    _GATE.update(names=names, rx=rx, rules=rules, cache={})


# marshal's objects in format 2, which a kit's compiled Python files have (canon/stack/kit/kit_pyc.py): the bytes that follow the
# one-letter mark of a plain one, and those whose mark is followed by a length or a count
PYC_PLAIN = {b'N': 0, b'T': 0, b'F': 0, b'.': 0, b'S': 0, b'i': 4, b'g': 8, b'y': 16}
PYC_TEXT, PYC_GROUP = (b's', b't', b'u'), (b'(', b'<', b'>')


def spelled_apart(data):
    """The compiled Python file DATA with the one-letter mark in front of each of its objects made a quote, every other byte as it
    was. A string's text ends where the next object's mark stands, so a name was read as one letter longer than it is: a word at
    a string's end was missed where the list asks for a word's end, and an allowed name was not known. A quote closes the string,
    as in its source. The stream is walked to its last byte; one that is not exactly what this reads comes back as it was, and is
    searched so."""
    if data[2:4] != b'\r\n':
        return data
    out, at, todo = bytearray(data), 16, [None]   # None: an object; a number: that many bytes

    def number():
        if at + 4 > len(data):
            raise ValueError
        return int.from_bytes(data[at:at + 4], 'little', signed=True)
    try:
        while todo:
            step = todo.pop()
            if step is not None:
                at += step
                continue
            mark, out[at], at = data[at:at + 1], ord("'"), at + 1
            if mark in PYC_PLAIN:
                at += PYC_PLAIN[mark]
            elif mark == b'c':   # five numbers, eight objects, the first line's number, two objects (Python 3.11 and later)
                todo += [None, None, 4] + [None] * 8 + [20]
            elif mark == b'l':
                at += 4 + 2 * abs(number())
            elif mark in PYC_TEXT + PYC_GROUP:
                size = number()
                at += 4
                if not 0 <= size <= len(data) - at - len(todo):   # what is still to come has a byte at least, each
                    return data
                at += size if mark in PYC_TEXT else 0
                todo += [None] * (size if mark in PYC_GROUP else 0)
            else:
                return data
    except (IndexError, ValueError):
        return data
    return bytes(out) if at == len(data) else data


def pieces(entries, budget):
    """(path, header, bytes, lo, hi) per piece of every entry and of everything inside it (expand): the piece's own words start
    in [lo, hi) of bytes, which reach REACH further on both sides. The first piece also carries the header, so a word in it
    counts once."""
    for entry in entries:
        for path, header, data in expand(*entry, budget):
            if path.endswith('.pyc'):
                data = spelled_apart(data)
            for start in range(0, max(len(data), 1), PIECE):
                left = max(0, start - REACH)
                yield (path, header if start == 0 else b'', data[left:start + PIECE + REACH], start - left,
                       min(start + PIECE, len(data)) - left)


def _gate_piece(item):
    """(path, header, bytes, lo, hi) -> (path, {kind: {word: n}}) for one piece: the words in its header and those that start in
    [lo, hi), the path's allow literals taken out first."""
    path, header, data, lo, hi = item
    names, rx = _GATE['names'], _GATE['rx']
    allow = allow_for(_GATE['rules'], path, _GATE['cache'])
    found = {}

    def count(m):
        words = found.setdefault(names[int(m.lastgroup[1:])], collections.Counter())
        words[m.group(0)[:60].decode('utf-8', 'replace')] += 1

    def allowed(b):   # the same length, so a word's place stays where it was
        return allow.sub(lambda m: b'\0' * len(m.group(0)), b) if allow else b
    for m in rx.finditer(allowed(header)):   # the 4.38.40 kit failed on 6 names in infra/ios-linux-lab, which the list allows
        count(m)
    for m in rx.finditer(allowed(data)):   # from the piece's left reach, so a word that began before lo still owns its span
        if m.start() >= hi:
            break
        if m.start() >= lo:
            count(m)
    return path, found


def gate(kit, cfg, kinds, top, jobs=None, redact=False, own_repo=None):
    """0 when no entry KIT holds names a word of the list in its header or bytes; 1 with the entries that do, most hits first.
    A worker that dies (killed, out of memory) breaks the pool: BrokenProcessPool, which main() reports as CANNOT RUN."""
    names, rx = kinds
    rules = allow_rules(cfg, kit=True, own_repo=own_repo)
    jobs = jobs or os.cpu_count() or 1
    hits, seen = {}, set()

    def take(fut):
        path, found = fut.result()
        seen.add(path)
        for kind, words in found.items():
            hits.setdefault(path, {}).setdefault(kind, collections.Counter()).update(words)
    with concurrent.futures.ProcessPoolExecutor(jobs, multiprocessing.get_context('fork'), _gate_start,
                                                    (names, rx, rules, os.getpid())) as ex:
        running = set()
        budget = Budget()
        for item in pieces(release_files(kit, budget), budget):
            seen.add(item[0])
            running.add(ex.submit(_gate_piece, item))
            if len(running) >= jobs * WINDOW:
                done, running = concurrent.futures.wait(running, return_when=concurrent.futures.FIRST_COMPLETED)
                for fut in done:
                    take(fut)
        for fut in concurrent.futures.as_completed(running):
            take(fut)
    files = len(seen)
    label = Path(kit).name
    if not hits:
        print('SCRUB-GATE PASS %s: %d entries, no word of the list in a name, link, text or binary' % (label, files))
        return 0
    kinds_total = collections.Counter()
    for found in hits.values():
        for kind, words in found.items():
            kinds_total[kind] += sum(words.values())
    print('SCRUB-GATE FAIL %s: %d of %d entries carry a word of the list (%s)' % (
        label, len(hits), files, ', '.join('%s %d' % kv for kv in kinds_total.most_common())))
    ranked = sorted(hits.items(), key=lambda kv: (-sum(sum(w.values()) for w in kv[1].values()), kv[0]))
    for n, (path, found) in enumerate(ranked[:top], 1):
        if redact:   # no matched word, and no path that carries one: the line goes to a public log
            shown = '(entry %d: its own path carries a word)' % n if rx.search(os.fsencode(path)) else path
            print('  %s: %s' % (shown, '; '.join('%s %d' % (kind, sum(words.values())) for kind, words in sorted(found.items()))))
            continue
        print('  %s: %s' % (path, '; '.join('%s %s' % (kind, ', '.join('%s x%d' % wn for wn in words.most_common(3)))
                                            for kind, words in sorted(found.items()))))
    if len(ranked) > top:
        print('  ... and %d more entries (--top N lists more)' % (len(ranked) - top))
    return 1


def summary(label, rep):
    c = rep['classes']
    return 'SCRUB-DISTANCE %s: files=%d | %s | names=%d' % (label, rep['files_in_scope'], ' | '.join(
        '%s files=%d hits=%d' % (k, c[k]['files'], c[k]['hits']) for k in 'RPTN'), len(rep['names']))


def show(label, rep, top):
    print(summary(label, rep))
    for k, title in (('R', 'runner rename and the app\'s name, in files that ship'), ('P', 'paths and hosts, in files that ship'),
                     ('T', 'tests and fixtures'), ('N', 'notes that will not ship')):
        c = rep['classes'][k]
        if not c['hits']:
            continue
        print('  %s  %s: %d files, %d hits' % (k, title, c['files'], c['hits']))
        print('     by kind:   ' + ', '.join('%s %d' % kv for kv in c['kinds'].most_common()))
        print('     by folder: ' + ', '.join('%s %d' % kv for kv in c['folders'].most_common(top)))
    if rep['names']:
        print('  names: %d files carry a word in their own path, e.g. %s' % (len(rep['names']), ', '.join(rep['names'][:3])))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    ap.add_argument('--ref', default='HEAD')
    ap.add_argument('--git-dir', help='a repository to read REF from (default: the one this file is in)')
    ap.add_argument('--kit', help='also scan this kit tar (every file in it is in scope)')
    ap.add_argument('--words', default=str(WORDS))
    ap.add_argument('--json', action='store_true')
    ap.add_argument('--top', type=int, default=6, help='folders to list per class (files, with --gate)')
    ap.add_argument('--gate', action='store_true',
                    help='refuse the --kit (exit 1, any release file) when any word is in it; the tree is not read')
    ap.add_argument('--redact', action='store_true', help='with --gate: never print a matched word or a path that carries one')
    ap.add_argument('--own-repo', metavar='OWNER/NAME', help='with --gate: the repository that is released; its whole address is no word')
    a = ap.parse_args(argv)
    if a.gate and not a.kit:
        ap.error('--gate needs --kit')
    if a.own_repo is not None and not (a.gate and re.fullmatch(r'[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]*[A-Za-z0-9]', a.own_repo)):
        ap.error('--own-repo OWNER/NAME goes with --gate')
    try:
        cfg, kinds = load_words(a.words)
        if a.gate:
            return gate(a.kit, cfg, kinds, max(a.top, 1), redact=a.redact, own_repo=a.own_repo)
        out = {}
        rows, gen = tree_files(a.ref, a.git_dir)
        scoped = [r for r in rows if file_class(r[1], cfg) is not None]
        rows[:] = scoped   # only files in the scope are read from the object store
        out['tree'] = scan(gen(), cfg, kinds)
        if a.kit:
            kcfg = dict(cfg, scope=[''], notes=cfg.get('kit_notes', []), tests=cfg.get('kit_tests', []), self=[])
            out['kit'] = scan(((n, d) for n, _, d in release_files(a.kit)), kcfg, kinds)
    except CannotRun as e:
        print('SCRUB-CHECK CANNOT RUN: %s' % e, file=sys.stderr)
        return 2
    except Exception as e:  # noqa: BLE001 - a scan that broke is no finding: --gate's exit 1 means a word only (SEC-3145 delta)
        print('SCRUB-CHECK CANNOT RUN: %s: %s' % (type(e).__name__, e), file=sys.stderr)
        return 2
    if a.json:
        for rep in out.values():
            for c in rep['classes'].values():
                c['kinds'], c['folders'] = dict(c['kinds']), dict(c['folders'].most_common(a.top))
        print(json.dumps({'ref': a.ref, 'kit': a.kit, **out}, sort_keys=True))
    else:
        show('tree %s' % a.ref, out['tree'], a.top)
        if 'kit' in out:
            show('kit %s' % Path(a.kit).name, out['kit'], a.top)
        print('report only: exit 0 whatever the counts (it becomes a gate with the release that takes the rename)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
