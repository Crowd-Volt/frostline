#!/usr/bin/env python3
"""scrub_check.py: how far is the tree (and a kit) from publishable? Counts by class. REPORT ONLY: it exits 0 with hits.

  scrub_check.py [--ref REF] [--git-dir DIR] [--kit KIT.tar] [--words FILE] [--json] [--top N]
  scrub_check.py --gate --kit FILE [--words FILE] [--top N]

--gate (2026-12-14, root: the kit-output sweep is a gate) reads only the kit and refuses it (exit 1) when any word of any kind
is in a file's name or its bytes, text or binary alike, with .xz and .gz members unpacked first, and in every folder: notes and
tests ship in a kit too. The list's allow literals are taken out first. release.py promote runs it on every file it would
publish (SEC pre-flip sweep row 21: the source offer, the installer, SHA256SUMS and the notes too), and a public kit build runs it
on its output. A FILE named like a tar archive (.tar, .tar.xz, .tar.gz, .tar.zst) is read member by member; any other file is
one file. A member is cut into pieces every CPU scans at once: one 240 MB setup manifest on one worker made the gate take over
600 s (MEASURED 12-15 on the 4.38.40 kit). The 4.38.39 kit had 143 files with a home path, 213 with the runner's old folder
name, 34 with the handle and 27 with a lab host name, most of them in lab-built products the export never held.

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
import collections
import fnmatch
import gzip
import json
import lzma
import multiprocessing
import os
import re
import subprocess
import sys
import tarfile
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


ARCHIVE = re.compile(r'.+\.tar(\.xz|\.gz|\.zst)?')


def release_files(path):
    """(name, bytes) of every file a release file holds: a tar archive's members, or the file itself."""
    if ARCHIVE.fullmatch(Path(path).name):
        yield from kit_files(path)
        return
    try:
        yield Path(path).name, Path(path).read_bytes()
    except OSError as e:
        raise CannotRun('cannot read %s: %s' % (path, e))


def kit_files(kit):
    """(name, bytes) of every file in KIT: a tar, or a .tar.zst read through zstd (a release ships either)"""
    zst = str(kit).endswith('.zst')
    unzst = None
    try:
        if zst:
            unzst = subprocess.Popen(['zstd', '-dcq', '--', str(kit)], stdout=subprocess.PIPE)
            t = tarfile.open(fileobj=unzst.stdout, mode='r|')
        else:
            t = tarfile.open(kit)
    except (OSError, tarfile.TarError) as e:
        raise CannotRun('cannot read the kit %s: %s' % (kit, e))
    try:
        with t:
            for m in t:
                if m.isfile():
                    yield m.name[2:] if m.name.startswith('./') else m.name, t.extractfile(m).read()
    except tarfile.TarError as e:
        raise CannotRun('cannot read the kit %s: %s' % (kit, e))
    finally:
        if unzst:
            unzst.stdout.close()
            if unzst.wait():
                raise CannotRun('zstd could not unpack the kit %s (rc %d)' % (kit, unzst.returncode))


def unpacked(path, data):
    """A member's bytes as an installer sees them: an .xz or .gz member unpacked (as it is, when it does not unpack)."""
    try:
        if path.endswith('.xz'):
            return lzma.decompress(data)
        if path.endswith('.gz'):
            return gzip.decompress(data)
    except (lzma.LZMAError, OSError, EOFError):
        pass
    return data


_GATE = {}
PIECE = 4 << 20   # a member is scanned in pieces of this many bytes, each on its own worker
REACH = 4096      # each piece also reads this far on both sides: a word (or an allow literal) longer than this could be cut


def _gate_start(names, rx, allow):
    _GATE.update(names=names, rx=rx, allow=allow)


def pieces(files):
    """(path, bytes, lo, hi) per piece of every file, its .xz or .gz unpacked: the piece's own words start in [lo, hi) of
    bytes, which reach REACH further on both sides. The first piece also carries the path, so a word in a name counts once."""
    for path, data in files:
        data = unpacked(path, data)
        for start in range(0, max(len(data), 1), PIECE):
            left = max(0, start - REACH)
            yield path, data[left:start + PIECE + REACH], start - left, min(start + PIECE, len(data)) - left


def _gate_piece(item):
    """(path, bytes, lo, hi) -> (path, {kind: {word: n}}) for one piece: the words that start in [lo, hi) (and in its path,
    for the first piece), allow literals taken out first."""
    path, data, lo, hi = item
    names, rx, allow = _GATE['names'], _GATE['rx'], _GATE['allow']
    found = {}

    def count(m):
        words = found.setdefault(names[int(m.lastgroup[1:])], collections.Counter())
        words[m.group(0)[:60].decode('utf-8', 'replace')] += 1
    def allowed(b):   # the same length, so a word's place stays where it was
        return allow.sub(lambda m: b'\0' * len(m.group(0)), b) if allow else b
    if lo == 0:   # a name too: the list allows the kit's infra/ios-linux-lab folder (the 4.38.40 kit failed on 6 names in it)
        for m in rx.finditer(allowed(path.encode())):
            count(m)
    data = allowed(data)
    for m in rx.finditer(data):   # from the piece's left reach, so a word that began before lo still owns its span
        if m.start() >= hi:
            break
        if m.start() >= lo:
            count(m)
    return path, found


def gate(kit, cfg, kinds, top, jobs=None):
    """0 when no file KIT holds names a word of the list in its name or bytes; 1 with the files that do, most hits first."""
    names, rx = kinds
    literals = [a['literal'].encode() for a in cfg.get('allow', []) if a.get('literal')]
    allow = re.compile(b'|'.join(re.escape(x) for x in literals), re.I) if literals else None
    hits, seen = {}, set()
    with multiprocessing.get_context('fork').Pool(jobs or os.cpu_count() or 1, _gate_start, (names, rx, allow)) as pool:
        for path, found in pool.imap_unordered(_gate_piece, pieces(release_files(kit))):
            seen.add(path)
            for kind, words in found.items():
                hits.setdefault(path, {}).setdefault(kind, collections.Counter()).update(words)
    files = len(seen)
    label = Path(kit).name
    if not hits:
        print('SCRUB-GATE PASS %s: %d files, no word of the list in a name, text or binary' % (label, files))
        return 0
    kinds_total = collections.Counter()
    for found in hits.values():
        for kind, words in found.items():
            kinds_total[kind] += sum(words.values())
    print('SCRUB-GATE FAIL %s: %d of %d files carry a word of the list (%s)' % (
        label, len(hits), files, ', '.join('%s %d' % kv for kv in kinds_total.most_common())))
    ranked = sorted(hits.items(), key=lambda kv: (-sum(sum(w.values()) for w in kv[1].values()), kv[0]))
    for path, found in ranked[:top]:
        print('  %s: %s' % (path, '; '.join('%s %s' % (kind, ', '.join('%s x%d' % wn for wn in words.most_common(3)))
                                            for kind, words in sorted(found.items()))))
    if len(ranked) > top:
        print('  ... and %d more files (--top N lists more)' % (len(ranked) - top))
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
    ap.add_argument('--gate', action='store_true', help='refuse the --kit (exit 1, any release file) when any word is in it; the tree is not read')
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
            out['kit'] = scan(kit_files(a.kit), kcfg, kinds)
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
