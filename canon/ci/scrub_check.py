#!/usr/bin/env python3
"""scrub_check.py: how far is the tree (and a kit) from publishable? Counts by class. REPORT ONLY: it exits 0 with hits.

  scrub_check.py [--ref REF] [--git-dir DIR] [--kit KIT.tar] [--words FILE] [--json] [--top N]
  scrub_check.py --gate --kit FILE [--words FILE] [--top N]

--gate (2026-12-14, root: the kit-output sweep is a gate) reads only the kit and refuses it (exit 1) when any word of any kind
is in an entry's header (its name, a link's target, owner names, pax values) or its bytes, text or binary alike, and in every
folder: notes and tests ship in a kit too. What a file or member is comes from its first bytes: a tar (plain, gzip,
bzip2, xz or zstd) is read member by member, a compressed stream is unpacked and a zip entry by entry, nested up to 4 deep, and
one the gate cannot open (7z, rar, lz4, a broken stream) is CANNOT RUN, never packed bytes that pass. An allow literal (longest
first, optionally limited to `paths`) is taken out of the header and the bytes first. release.py promote runs it on every file
it would publish (SEC pre-flip sweep row 21), the notes and the title, and a public kit build runs it on its output. A member is
cut into pieces every CPU scans at once (one 240 MB setup manifest on one worker took over 600 s, MEASURED 12-15 on the 4.38.40
kit); a worker that dies is CANNOT RUN, never a hang. The 4.38.39 kit had 143 files with a home path, 213 with the runner's
old folder name, 34 with the handle and 27 with a lab host name, most of them in lab-built products the export never held.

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
STREAMS = {'xz': lzma.LZMADecompressor, 'gzip': lambda: zlib.decompressobj(31), 'bzip2': bz2.BZ2Decompressor}


class Budget:
    """What is left of UNPACK_CAP for one release file: past it, CANNOT RUN (a bomb would take the box's memory first)."""

    def __init__(self):
        self.left = UNPACK_CAP

    def take(self, n, what):
        self.left -= n
        if self.left < 0:
            raise CannotRun('%s unpacks past %d bytes (UNPACK_CAP), too much to read' % (what, UNPACK_CAP))


class Packed(bytes):
    """A release file's own packed bytes, read for words as they are: its members are read from the file itself."""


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


def inflate(kind, chunks, what, budget=None):
    """Every member of the KIND stream CHUNKS gives, laid end to end (or b'' with no BUDGET: only checked). A cut stream, bytes
    after the last end mark that are not zeros, or more than the budget: CannotRun."""
    out, d, pending = [], STREAMS[kind](), b''

    def keep(piece):
        if budget is not None:
            budget.take(len(piece), what)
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
                keep(d.decompress(pending, 1 << 24))
                pending = d.unused_data if d.eof else getattr(d, 'unconsumed_tail', b'')
                while not d.eof and not pending and not getattr(d, 'needs_input', True):   # lzma and bz2 hold output back
                    keep(d.decompress(b'', 1 << 24))
                if not d.eof and not pending:
                    break
    except (lzma.LZMAError, zlib.error, OSError, EOFError, ValueError) as e:
        raise CannotRun('%s: a %s stream that does not unpack (%s)' % (what, kind, e))
    if not d.eof:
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
    kind = None if isinstance(data, Packed) else packing(data) or ('tar' if is_tar(data) else None)
    if kind is None:
        yield path, header, data
        return
    if depth >= DEPTH:
        raise CannotRun('%s: %s nested more than %d deep' % (path, kind, DEPTH))
    if kind != 'tar':   # the packed bytes too: a gzip name or comment, a zip comment, a zstd skippable frame (SEC-3165 D)
        yield path, b'', data
    if kind in STREAMS:
        yield from expand(path, header, inflate(kind, [data], path, budget), budget, depth + 1)
    elif kind == 'zstd':
        yield from expand(path, header, _unzstd(data, path, budget), budget, depth + 1)
    elif kind == 'zip':
        yield path, header, b''
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                for i in z.infolist():
                    if '\\' in i.filename:   # SEC-3165 E: a Windows extractor reads `\` as a folder
                        raise CannotRun('%s holds an entry named %r, with a backslash' % (path, i.filename))
                    name = safe_name(i.filename, path)
                    budget.take(i.file_size, path)
                    yield from expand(path + '!' + name, name.encode(), z.read(i), budget, depth + 1)
        except (zipfile.BadZipFile, RuntimeError, zlib.error, OSError, ValueError, NotImplementedError) as e:
            raise CannotRun('%s: a zip that does not unpack (%s)' % (path, e))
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
            with open(path, 'rb') as f:   # the whole stream runs to its end mark, with nothing but zeros after it
                inflate(kind, iter(lambda: f.read(1 << 20), b''), Path(path).name)
            yield Path(path).name, b'', Packed(Path(path).read_bytes())   # a gzip name or comment (SEC-3165 D)
            yield from kit_files(path, budget)
            return
        if kind == 'zstd' or (kind is None and is_tar(head)):
            if kind == 'zstd':
                yield Path(path).name, b'', Packed(Path(path).read_bytes())   # a skippable frame's bytes (SEC-3165 C)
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


def allow_rules(cfg):
    """[(pattern bytes, path rules or None)], longest literal first: where two literals start at one byte, the longer is taken
    out. An entry's `paths` (optional, the list's own path rules) limits it to those files (fold 4); its
    `edge` (optional, a regular expression) is what must follow it, so `owner/repo` never also allows `owner/repo-private`
    """
    rules = [(a['literal'].encode(), a.get('paths'), a.get('edge')) for a in cfg.get('allow', []) if a.get('literal')]
    return [(allow_pattern(lit, edge), paths) for lit, paths, edge in sorted(rules, key=lambda r: -len(r[0]))]


IPV6 = re.compile(rb'[0-9A-Fa-f]*:[0-9A-Fa-f:.]*')


def allow_pattern(lit, edge=None):
    """The pattern for one allow literal (bytes): it matches a whole value, never the start or end of a longer one
    What may not touch it is what would make a longer value of its
    kind, as the word list's own address rules read one: an IPv4-shaped end, a digit or a dot and a digit; an IPv6 literal's
    end, a hex digit or a `:` and a hex digit; a name's end, a letter, a digit, a `-`, or (after it) a dot and a letter or
    digit. A literal that starts or ends with other text (`"10.2.3.`) sets its own edge there; `edge` (optional, a regular
    expression), where given, is what must follow it instead."""
    pat = re.escape(lit)
    if IPV6.fullmatch(lit):
        before, after = rb'(?<![0-9A-Fa-f:])', rb'(?![0-9A-Fa-f]|:[0-9A-Fa-f])'
    else:
        before = rb'(?<![0-9])(?<![0-9]\.)' if lit[:1].isdigit() else rb'(?<![0-9A-Za-z-])'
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


def pieces(entries, budget):
    """(path, header, bytes, lo, hi) per piece of every entry and of everything inside it (expand): the piece's own words start
    in [lo, hi) of bytes, which reach REACH further on both sides. The first piece also carries the header, so a word in it
    counts once."""
    for entry in entries:
        for path, header, data in expand(*entry, budget):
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


def gate(kit, cfg, kinds, top, jobs=None):
    """0 when no entry KIT holds names a word of the list in its header or bytes; 1 with the entries that do, most hits first.
    A worker that dies (killed, out of memory) breaks the pool: BrokenProcessPool, which main() reports as CANNOT RUN."""
    names, rx = kinds
    rules = allow_rules(cfg)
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
    for path, found in ranked[:top]:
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
    a = ap.parse_args(argv)
    if a.gate and not a.kit:
        ap.error('--gate needs --kit')
    try:
        cfg, kinds = load_words(a.words)
        if a.gate:
            return gate(a.kit, cfg, kinds, max(a.top, 1))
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
