#!/usr/bin/env python3
"""Build canon's Darling core from public inputs (BOOTSTRAP-public.md section 2 step 4; DESIGN-bootstrap-core layer 3).

  core_public.py series [--series-at REF]                print the series order, every file pinned to its place
  core_public.py series-at --release R --private-commit C  write series-at.json from this checkout (export.py's step)
  core_public.py compose --out D [--fork F] [--series-at REF]
                                                         D/replay (base_replay), D/series (git), D/src/{base,canon}
  core_public.py build --out D --link-root R [--jobs N]  two CMake builds, the link-root relink, D/artifacts, D/core-public.json
  core_public.py parity --out D --core K                 D/parity.json: each artifact against the sealed core's in K/artifacts,
                                                         refused unless K's kit was sealed from this series (kit_matches)

Inputs are the fork clone (runtime/arm-bootstrap/inputs.lock.json "darling"; base_replay.py fetch --all makes one; --fork or the work folder's fork/), this tree
and the private toolchain and host packages core_build.py fetches (its toolchain and deps steps, ARM_BOOTSTRAP_PRIVATE).

The series: canon/stack/core.json's darling_tree.series names the seed in the order it was applied (MEASURED 12-12, private
tree: on the replayed base it gives darling_tree.tree, 1e0c6814; an export's scrub rewrites 40 series files, so its trees are
its own). Every series file the seed does not name follows in name order, as the release build applies its added patches
(LC_ALL=C), except the ones superseded.json names. The series must be a release's, so the core matches the kit it goes into:
main's series runs ahead of every sealed kit (MEASURED 12-12: a core with D314, re-landed after alpha-4.38.36, refused every
app on that kit: frostline-ptracer-refused reason=not-the-checked-server).

By default the series is this checkout's, used only when every pinned file (each series file, core.json, superseded.json,
core_public.py and base_replay.py) is the one series-at.json pins and is committed at HEAD. canon/ci/export.py writes the
record into an export of a release tag, after the scrub, so a one-commit export, which has no history, builds the release's
series. Records then say it matches the record in this tree at commit HEAD: the export's commit. The bytes read are compared
with HEAD's blobs (never with git status, which an index flag or a config line can silence), and the tree's top must be the
repository's. Compose reads only a copy of the bytes it hashed, and a series holds regular *.patch files only.

A private checkout has no record: --series-at REF (alpha-4.38.37, say) reads the series at commit REF (git archive). That is
also the one route to a series of your own (commit it, then --series-at HEAD); every record of such a build says
release_series false with series_release null. A missing, unreadable or unmatched record, or an uncommitted pinned file,
refuses: nothing falls back. parity compares a release series with the kit's sealed series digest, and any other with the
kit's release tag on REF's commit.

What the records are: the builder's own statement, written by honest tooling (a builder who edits compose.json or runs a
patched interpreter can write anything). What ties a core to a series for anyone else is the series digest a released kit
was sealed with (stack/core.json darling_tree.series_digest, computed by the seal from the tree it sealed), or a rebuild.

The build: canon's tree gives mldr, darlingserver, libsystem_kernel (and its firstpass), libsystem_platform and
libsystem_pthread; the replayed base gives dyld, which canon never rebuilds (its tree's dyld does not link). Every compile
gets -O2 -g -fno-omit-frame-pointer last, through a compiler launcher, as the lab's o2 plan appends them (a later -O0 in a
CMakeLists, mldr's, does not win). libsystem_kernel is then relinked the way build_canon3.py does it: without the
flat-namespace -U binds of calloc and os_unfair_lock, against libsystem_platform and the simulator runtime's libSystem.B
(--link-root: the user's own sealed RuntimeRoot from frostline setup, never a bundled Apple file).

Parity, not identity: the core is compared with the sealed one by size, exported symbols and load commands, and every
difference is reported. Nothing here installs or launches the result.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
SERIES = HERE / 'series'
CORE_JSON = REPO / 'canon/stack/core.json'
SERIES_AT = HERE / 'series-at.json'
SUPERSEDED_JSON = HERE / 'superseded.json'
WQ_INPUTS = REPO / 'runtime/arm-workqueue/inputs.json'
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(REPO / 'runtime/arm-bootstrap'))
import base_replay  # noqa: E402
import tpidrro_rows as TR  # noqa: E402

O2_FLAGS = ('-O2', '-g', '-fno-omit-frame-pointer')
# canon's tree holds these three whole; the series also writes src/startup and three libpthread files, laid over the base
CANON_SUBTREES = base_replay.GATED
KERNEL = 'src/external/xnu/darling/src/libsystem_kernel/libsystem_kernel.dylib'
PLATFORM = 'src/external/libplatform/libsystem_platform.dylib'
UNBOUND = ('-Wl,-U,_calloc', '-Wl,-U,_os_unfair_lock_lock', '-Wl,-U,_os_unfair_lock_unlock')
CANON_TARGETS = ('mldr', 'darlingserver', 'system_kernel', 'platform', 'system_pthread')
BASE_TARGETS = ('system_loader',)
# artifact (the sealed core's file name in <kit>/core/artifacts) -> (build, path in that build)
ARTIFACTS = {
    'darlingserver': ('canon', 'src/external/darlingserver/darlingserver'),
    'dyld': ('base', 'src/external/dyld/dyld'),
    'libsystem_platform.dylib': ('canon', PLATFORM),
    'libsystem_pthread.dylib': ('canon', 'src/external/libpthread/src/libsystem_pthread.dylib'),
    'libsystem_kernel.dylib': ('relinked', KERNEL),
    'libsystem_kernel_firstpass.dylib': ('canon', 'src/external/xnu/darling/src/libsystem_kernel/libsystem_kernel_firstpass.dylib'),
    'mldr': ('canon', 'src/startup/mldr/mldr'),
}


# D65's hand pin: the TPIDRRO table (compiled into libsystem_kernel and its firstpass) names libsystem_pthread by sha256 and
# LC_UUID. A pthread built here has the sealed one's code but its own bytes and UUID (build paths), so the row is rewritten
# from the pthread this build made, before libsystem_kernel compiles. Lab 6 12-12: with the sealed row mldr logged
# "tpidrro-emulation not prebound image=libsystem_pthread.dylib reason=sha256" and no app reached a first screen
# (DisplayHost: genuine-ca-startup rc=13).
TPIDRRO_TABLE = 'src/external/xnu/darling/src/libsystem_kernel/emulation/src/xnu_syscall/machdep/impl/tpidrro_emulation.c'
PTHREAD = ARTIFACTS['libsystem_pthread.dylib'][1]
PTHREAD_ROW = re.compile(r'(\{ "libsystem_pthread\.dylib", "@prefix/usr/lib/system/libsystem_pthread\.dylib",\s*)'
                         r'\{([^}]*)\},(\s*)\{([^}]*)\}')


class Refused(Exception):
    pass


def sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1 << 20), b''):
            h.update(b)
    return h.hexdigest()


def macho_uuid(data: bytes) -> bytes:
    try:
        return TR.macho_uuid(data)
    except ValueError as e:
        raise Refused(str(e)) from None


def check_rows(art: Path) -> None:
    """the kernels in ART name the pthread built here: the rest of the build must not have changed it (tpidrro_rows.py)"""
    rows = TR.check_dir(art)
    if rows:
        raise Refused('; '.join(rows))


def c_bytes(b: bytes) -> list[str]:
    return ['0x%02x' % x for x in b]


def pthread_row(text: str) -> tuple[bytes, bytes]:
    """(sha256, uuid) the TPIDRRO table pins libsystem_pthread by"""
    rows = PTHREAD_ROW.findall(text)
    if len(rows) != 1:
        raise Refused(f'the TPIDRRO table has {len(rows)} libsystem_pthread rows, not 1')
    return tuple(bytes(int(x, 16) for x in re.findall(r'0x([0-9a-fA-F]{2})', part)) for part in (rows[0][1], rows[0][3]))


def pin_pthread(table: Path, pthread: Path) -> dict:
    """rewrite the TPIDRRO table's libsystem_pthread row to PTHREAD's sha256 and LC_UUID -> {was, now}"""
    data = pthread.read_bytes()
    want = (hashlib.sha256(data).digest(), macho_uuid(data))
    text = table.read_text()
    was = pthread_row(text)

    def put(m: re.Match) -> str:
        digest = c_bytes(want[0])
        return (m.group(1) + '{ ' + ','.join(digest[:16]) + ',\n\t    ' + ','.join(digest[16:]) + ' },' + m.group(3)
                + '{ ' + ','.join(c_bytes(want[1])) + ' }')

    if was != want:
        table.write_text(PTHREAD_ROW.sub(put, text, count=1))
    if pthread_row(table.read_text()) != want:
        raise Refused(f'{table} did not take the pthread row')
    return {k: {'sha256': v[0].hex(), 'uuid': v[1].hex()} for k, v in (('was', was), ('now', want))}


def slug(title: str) -> str:
    return re.sub(r'[^a-z0-9]+', '-', title.lower()).strip('-')


RELEASE_RE = r'\d+\.\d+\.\d+(\.\d+)?'
# what series-at.json pins besides the series: the seed order (core.json), the files left out (superseded.json), the code
# that picks and applies the patches and the base replay's inputs: the gate tree, the O2 overrides and the locks
PINNED = ('canon/stack/core.json', 'canon/darling/superseded.json', 'canon/darling/core_public.py', 'canon/darling/base_replay.py',
          'canon/darling/tpidrro_rows.py', 'canon/darling/base.json', 'canon/darling/base-o2-overrides.diff',
          'runtime/arm-bootstrap/inputs.lock.json', 'runtime/arm-hello/hello.lock.json', 'runtime/arm-workqueue/inputs.json')
SERIES_REL = 'canon/darling/series'


def series_entries(series: Path) -> list[str]:
    """the names in a series folder, refused unless every entry is a regular *.patch file: a link (to /dev/stdin, say), a
    FIFO or a folder is never hashed and never applied"""
    names = []
    for e in sorted(os.scandir(series), key=lambda e: e.name.encode()):
        st = os.lstat(e.path)
        if not stat.S_ISREG(st.st_mode) or not e.name.endswith('.patch'):
            kind = 'a link' if stat.S_ISLNK(st.st_mode) else 'not a regular file' if not stat.S_ISREG(st.st_mode) else 'not a .patch'
            raise Refused(f'series entry {e.name} is {kind}: a series holds regular *.patch files only')
        names.append(e.name)
    return names


def read_regular(path: Path) -> bytes:
    """a regular file's bytes, read once through an fd that refuses a link (O_NOFOLLOW) and checked as regular on that fd"""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise Refused(f'{path} is not a regular file')
        with os.fdopen(fd, 'rb', closefd=False) as f:
            return f.read()
    finally:
        os.close(fd)


def tree_files(root: Path) -> dict[str, bytes]:
    """{repo path: bytes} of what series-at.json pins in the tree at ROOT, each read once"""
    try:
        got = {f'{SERIES_REL}/{n}': read_regular(root / SERIES_REL / n) for n in series_entries(root / SERIES_REL)}
        got.update({rel: read_regular(root / rel) for rel in PINNED})
    except OSError as e:
        raise Refused(f'cannot read a pinned file in {root}: {e}') from None
    return got


def digest(files: dict[str, bytes]) -> dict[str, str]:
    return {k: hashlib.sha256(v).hexdigest() for k, v in sorted(files.items())}


def copy_out(files: dict[str, bytes], dest: Path) -> None:
    """the bytes that were hashed, written to DEST: compose reads only this copy, never the checkout again"""
    for rel, data in files.items():
        (dest / rel).parent.mkdir(parents=True, exist_ok=True)
        (dest / rel).write_bytes(data)


def head_git(repo: Path, *args: str, data: bytes | None = None) -> subprocess.CompletedProcess:
    """git at REPO that no setting of the checkout can steer: no replace objects, no lazy fetch (a partial clone's cat-file
    never fetches), no fsmonitor, no hooks, no pager, no system or global config (env() already strips every GIT_ variable)"""
    e = dict(env(), GIT_NO_REPLACE_OBJECTS='1', GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null', GIT_PAGER='cat',
             GIT_NO_LAZY_FETCH='1')
    return subprocess.run(('git', '-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=/dev/null', '--no-pager') + args, cwd=repo,
                          env=e, input=data, capture_output=True)


def committed_blobs(repo: Path, commit: str, paths: list[str]) -> dict[str, bytes | None]:
    """{path: COMMIT's blob bytes, None when COMMIT has no such blob}, read by object id (cat-file --batch): no index, status,
    work tree, filter or textconv is consulted"""
    r = head_git(repo, 'cat-file', '--batch', data=''.join(f'{commit}:{p}\n' for p in paths).encode())
    if r.returncode:
        raise Refused(f'git cat-file at {commit[:12]}: {r.stderr.decode(errors="replace").strip()[:300]}')
    out, i, got = r.stdout, 0, {}
    for p in paths:
        end = out.index(b'\n', i)
        head = out[i:end].split()
        i = end + 1
        if len(head) != 3 or head[1] != b'blob':
            got[p] = None
            continue
        size = int(head[2])
        got[p], i = out[i:i + size], i + size + 1
    return got


def clean_commit(repo: Path, files: dict[str, bytes], record: Path, raw: bytes) -> str:
    """HEAD of the repository whose top level is REPO, refused unless FILES (the bytes just read, hashed and copied) and the
    record are HEAD's blobs byte for byte and the series folder holds exactly HEAD's names. git is never asked whether the
    tree is dirty: an index flag (skip-worktree, assume-unchanged), core.worktree, a replace object or a parent repository
    that ignores the tree each made `git status` say clean over an edit."""
    top = head_git(repo, 'rev-parse', '--show-toplevel')
    head = head_git(repo, 'rev-parse', '--verify', '--quiet', 'HEAD^{commit}')
    if top.returncode or head.returncode or Path(top.stdout.decode().strip()).resolve() != repo.resolve():
        raise Refused(f'{repo} is not the top of a git work tree with a commit: the default series names the commit it was '
                      'read at, so it needs one (or pass --series-at REF)')
    commit = head.stdout.decode().strip()
    try:
        record_rel = record.resolve().relative_to(repo.resolve()).as_posix()
    except ValueError:
        raise Refused(f'{record} is not in {repo}: the record is checked against the commit it sits in') from None
    listed = head_git(repo, 'ls-tree', '--name-only', '-z', commit, SERIES_REL + '/')
    names = {f'{SERIES_REL}/{n.decode().rsplit("/", 1)[-1]}' for n in listed.stdout.split(b'\0') if n}
    read = {k for k in files if k.startswith(SERIES_REL + '/')}
    want = dict(files, **{record_rel: raw})
    blobs = committed_blobs(repo, commit, sorted(want))
    bad = sorted((names ^ read) | {k for k, v in want.items() if blobs.get(k) != v})
    if listed.returncode or bad:
        raise Refused(f'uncommitted changes to the pinned files at {commit[:12]}: {" ".join(bad[:12])}: commit them (then '
                      'the build is of your commit, --series-at HEAD) or check out the release')
    return commit


def pinned_series(dest: Path, record: Path | None = None, repo: Path | None = None) -> dict:
    """the checkout's series, core.json, superseded.json and selection code copied to DEST, refused unless they are exactly the
    files series-at.json pins (none missing, none added, each sha256 equal) and committed at HEAD.
    -> {commit, release, series, core_json, superseded, source, release_series, files, record_sha256, private_commit}"""
    record, repo = record or SERIES_AT, repo or REPO
    try:
        raw = read_regular(record)
        rec = json.loads(raw)
    except (OSError, ValueError) as e:
        raise Refused(f'{record} cannot be read ({e}): pass --series-at REF') from None
    want = record_files(rec.get('files')) if isinstance(rec, dict) else None
    if (want is None or not re.fullmatch(r'[0-9a-f]{40}', str(rec.get('private_commit')))
            or not re.fullmatch(RELEASE_RE, str(rec.get('release')))):
        raise Refused(f'{record} names no release, private commit and files')
    files = tree_files(repo)
    commit = clean_commit(repo, files, record, raw)
    have = digest(files)
    wrong = sorted(k for k in want.keys() & have.keys() if want[k] != have[k])
    missing, added = sorted(want.keys() - have.keys()), sorted(have.keys() - want.keys())
    if wrong or missing or added:
        why = '; '.join(f'{label}: {", ".join(names[:5])}' + (f' (+{len(names) - 5})' if len(names) > 5 else '')
                        for label, names in (('changed', wrong), ('missing', missing), ('not pinned', added)) if names)
        raise Refused(f'this checkout\'s series is not the one {record.name} pins for {rec["release"]} ({why}): commit your '
                      f'series and pass --series-at HEAD, or check out the release')
    copy_out(files, dest)
    return {'commit': commit, 'release': rec['release'], 'series': dest / SERIES_REL, 'core_json': dest / PINNED[0],
            'superseded': dest / PINNED[1], 'files': have, 'record_sha256': hashlib.sha256(raw).hexdigest(),
            'private_commit': rec['private_commit'], 'release_series': True,
            'source': f'series-at.json: matches the record in this tree at {commit}'}


def write_series_at(release: str, private_commit: str, record: Path = SERIES_AT, root: Path = REPO) -> dict:
    """series-at.json for RELEASE from the tree at ROOT: canon/ci/export.py runs it in the export it just wrote from the release
    tag's commit, after the scrub, so it pins the bytes the export holds. private_commit is that tag's commit in the private
    repository: provenance only, since the scrub changed some of its bytes (the export's own commit is what a build names)."""
    if not re.fullmatch(RELEASE_RE, release):
        raise Refused(f'--release {release} is not a release number such as 4.38.37')
    if not re.fullmatch(r'[0-9a-f]{40}', private_commit):
        raise Refused(f'--private-commit {private_commit} is not a full commit id')
    files = digest(tree_files(root))
    rec = {'release': release, 'private_commit': private_commit,
           'files': [{'path': k, 'sha256': files[k]} for k in sorted(files)]}
    record.write_text(json.dumps(rec, indent=1, sort_keys=True) + '\n')
    return dict(rec, files=files)


def record_files(rows) -> dict | None:
    """series-at.json's files, [{path, sha256}] in path order, as {path: sha256}; None for any other shape. A list, not a
    {path: sha256} map: a secret scanner reads a series file's name (a patch about credentials or tokens) followed by a colon
    and a hash as a key and its value."""
    if not isinstance(rows, list) or not rows:
        return None
    out = {}
    for row in rows:
        if (not isinstance(row, dict) or set(row) != {'path', 'sha256'} or not isinstance(row['path'], str)
                or not re.fullmatch(r'[0-9a-f]{64}', str(row['sha256'])) or row['path'] in out):
            return None
        out[row['path']] = row['sha256']
    return out if list(out) == sorted(out) else None


def series_at(ref: str, dest: Path, repo: Path = REPO) -> dict:
    """dest/canon/darling/series, core.json and superseded.json as commit REF has them (git archive), each entry checked as
    regular. A REF from before superseded.json gets this checkout's, and the record says so.
    -> the same keys as pinned_series, never a release series"""
    try:
        commit = git('rev-parse', '--verify', '--quiet', ref + '^{commit}', cwd=repo)
    except Refused:
        raise Refused(f'--series-at {ref} is not a commit in {repo}') from None
    dest.mkdir(parents=True)
    has_superseded = subprocess.run(('git', 'cat-file', '-e', f'{commit}:{PINNED[1]}'), cwd=repo, env=env(),
                                    capture_output=True).returncode == 0
    paths = (SERIES_REL, PINNED[0]) + ((PINNED[1],) if has_superseded else ())
    tar = subprocess.run(('git', 'archive', '--format=tar', commit, '--', *paths), cwd=repo, env=env(), capture_output=True)
    if tar.returncode:
        raise Refused(f'git archive {commit[:12]}: {tar.stderr.decode(errors="replace").strip()[:500]}')
    subprocess.run(('tar', '-x', '-C', str(dest)), input=tar.stdout, check=True)
    if not has_superseded:
        shutil.copyfile(SUPERSEDED_JSON, dest / PINNED[1])
    files = {f'{SERIES_REL}/{n}': read_regular(dest / SERIES_REL / n) for n in series_entries(dest / SERIES_REL)}
    files.update({rel: read_regular(dest / rel) for rel in PINNED[:2]})
    files.update({rel: read_regular(REPO / rel) for rel in PINNED[2:]})   # the code and base inputs compose uses: this checkout's
    # never a release's series by this route, whatever REF is: only series-at.json's pinned files are (release_series)
    return {'commit': commit, 'release': None, 'series': dest / SERIES_REL, 'core_json': dest / PINNED[0],
            'superseded': dest / PINNED[1], 'files': digest(files), 'record_sha256': None, 'private_commit': None,
            'release_series': False, 'source': f'git {ref} (not a release series)'
            + ('' if has_superseded else '; superseded.json from this checkout')}


def series_for(ref: str | None, dest: Path) -> dict:
    """--series-at REF, or with none the checkout's series as series-at.json pins it; both copied to DEST"""
    return series_at(ref, dest) if ref else pinned_series(dest)


def superseded_of(path: Path) -> dict[str, str]:
    return json.loads(read_regular(path))['superseded']


def series_order(core_json: Path = CORE_JSON, series: Path = SERIES,
                 superseded: dict[str, str] | None = None) -> tuple[list[Path], list[Path]]:
    """(seed, added): the files core.json's darling_tree.series names, in its order, then every other file, in name order.

    A file's name is NNNN-<slug of "ID: title">, cut short by format-patch for a long title: an entry takes the file whose
    slug is its own, else the one file whose slug its own starts with. An entry with no file, or with two, is refused."""
    superseded = superseded_of(SUPERSEDED_JSON) if superseded is None else superseded
    entries = json.loads(core_json.read_text())['darling_tree']['series']
    files = [series / n for n in series_entries(series)]
    by_slug = {}
    for f in files:
        by_slug.setdefault(slug(f.name[5:-len('.patch')]), []).append(f)
    seed = []
    for e in entries:
        s = slug(e)
        hits = by_slug.get(s) or [f for k, fs in by_slug.items() if s.startswith(k) for f in fs]
        if len(hits) != 1:
            raise Refused(f'series entry {e!r} maps to {len(hits)} files ({", ".join(f.name for f in hits) or "none"})')
        seed.append(hits[0])
    if len(set(seed)) != len(seed):
        raise Refused('two series entries map to one file')
    taken = set(seed)
    names = {f.name for f in files}
    stale = sorted(n for n in superseded if n not in names or n in {f.name for f in seed})
    if stale:
        raise Refused('a superseded series file is gone or in the seed: ' + ', '.join(stale))
    return seed, [f for f in files if f not in taken and f.name not in superseded]


def env() -> dict:
    e = base_replay.env()
    e.update(GIT_AUTHOR_NAME='The Frostline authors', GIT_AUTHOR_EMAIL='authors@frostline.invalid',
             GIT_COMMITTER_NAME='The Frostline authors', GIT_COMMITTER_EMAIL='authors@frostline.invalid')
    return e


def git(*args: str, cwd: Path, data: bytes | None = None) -> str:
    r = subprocess.run(('git',) + args, cwd=cwd, env=env(), input=data, capture_output=True)
    if r.returncode:
        raise Refused(f'git {" ".join(args[:3])} in {cwd}: {r.stderr.decode(errors="replace").strip()[:1500]}')
    return r.stdout.decode().strip()


def apply_series(gate: Path, repo: Path, core_json: Path, series: Path, superseded: dict[str, str],
                 pinned: dict[str, str]) -> dict:
    """repo: a copy of the replayed base's gate, committed, with the series applied (git am, one commit per file). PINNED is
    {repo path: sha256} as series_for hashed it: the series names must be exactly its series names, and each file's bytes
    are checked against it as they are read for git am."""
    if repo.exists():
        raise Refused(f'{repo} exists: compose writes a new folder')
    seed, added = series_order(core_json, series, superseded)
    names = {f'{SERIES_REL}/{f.name}' for f in seed + added} | {f'{SERIES_REL}/{n}' for n in superseded}
    if names != {k for k in pinned if k.startswith(SERIES_REL + '/')}:
        raise Refused('the series to apply is not the set that was hashed')
    shutil.copytree(gate, repo, symlinks=True)
    git('commit', '-q', '-m', 'base', cwd=repo)
    base = git('rev-parse', 'HEAD^{tree}', cwd=repo)
    seed_tree = None
    for n, f in enumerate(seed + added, 1):
        # a series file's header may carry a preamble before its From line (the release build drops it the same way)
        text = read_regular(f)
        if hashlib.sha256(text).hexdigest() != pinned[f'{SERIES_REL}/{f.name}']:
            raise Refused(f'series file {f.name} changed after it was hashed')
        at = re.search(rb'^From [0-9a-f]{40} Mon Sep 17', text, re.M)
        try:
            git('am', '-q', '--keep-cr', '--committer-date-is-author-date', cwd=repo, data=text[at.start():] if at else text)
        except Refused as e:
            subprocess.run(('git', 'am', '--abort'), cwd=repo, env=env(), capture_output=True)
            raise Refused(f'series file {n}/{len(seed) + len(added)} {f.name} does not apply: {e}') from None
        if n == len(seed):
            seed_tree = git('rev-parse', 'HEAD^{tree}', cwd=repo)
    return {'base_tree': base, 'seed': len(seed), 'seed_tree': seed_tree, 'added': [f.name for f in added],
            'head_tree': git('rev-parse', 'HEAD^{tree}', cwd=repo),
            'series_digest': {'order': [f.name for f in seed + added],
                              'files': {f.name: pinned[f'{SERIES_REL}/{f.name}'] for f in seed + added}}}


def overlay(src: Path, dest: Path, delete: bool) -> None:
    """Lay src over dest (rsync semantics, .git kept out); delete removes what src does not have."""
    dest.mkdir(parents=True, exist_ok=True)
    cmd = ['rsync', '-a', '--exclude=.git'] + (['--delete'] if delete else []) + [str(src) + '/', str(dest) + '/']
    subprocess.run(cmd, check=True)


def compose(out: Path, fork: Path, private_source: Path, ref: str | None) -> dict:
    """D/replay, D/series and D/src/{base,canon}, the series as commit REF has it, or as series-at.json pins it (series_for). private_source is core_build.py's
    checkout of the fork at its pin with the core build's submodules (core_build.py nested, then source --label L, unpatched)."""
    if out.exists():
        raise Refused(f'{out} exists: compose writes a new folder')
    if not (private_source / 'src/external/xnu').is_dir():
        raise Refused(f'{private_source} is not a core_build.py source tree (core_build.py nested; source --label L)')
    out.mkdir(parents=True)
    at = series_for(ref, out / 'series-at')
    tree = base_replay.replay(fork, out / 'replay')
    got = base_replay.gate(out / 'replay')
    want = json.loads(base_replay.BASE.read_text())['canon_darling_base_tree']
    if got != want:
        raise Refused(f'the replayed base is tree {got}, not canon base {want}')
    rec = apply_series(out / 'replay' / 'gate', out / 'series', at['core_json'], at['series'], superseded_of(at['superseded']),
                       at['files'])
    base_src, canon_src = out / 'src' / 'base', out / 'src' / 'canon'
    shutil.copytree(private_source, base_src, symlinks=True, ignore=shutil.ignore_patterns('.git'))
    overlay(tree / 'src/startup', base_src / 'src/startup', delete=True)
    for s in base_replay.SUBMODULES:
        overlay(tree / 'src/external' / s, base_src / 'src/external' / s, delete=True)
    shutil.copytree(base_src, canon_src, symlinks=True)
    for sub in CANON_SUBTREES:
        overlay(out / 'series' / sub, canon_src / sub, delete=True)
    overlay(out / 'series' / 'src', canon_src / 'src', delete=False)
    rec.update(fork=str(fork), private_source=str(private_source), replayed_base=got, series_at=at['commit'],
               series_release=at['release'], series_source=at['source'], release_series=at['release_series'],
               series_record_sha256=at['record_sha256'], series_private_commit=at['private_commit'], series_files=at['files'])
    (out / 'compose.json').write_text(json.dumps(rec, indent=1) + '\n')
    return rec


def relink_command(line: str, out: str, link_root: str, build: str) -> list[str]:
    """The ninja link line of libsystem_kernel.dylib, rewritten: the -U binds dropped, -syslibroot, libsystem_platform and
    the runtime's libSystem.B added, the output at out. Refuses a line without the binds (nothing to rewrite)."""
    parts = [p.strip() for p in line.split('&&')]
    links = [p for p in parts if re.search(r'(^|\s)-o\s+' + re.escape(KERNEL) + r'(\s|$)', p)]
    if len(links) != 1:
        raise Refused(f'{len(links)} link commands write {KERNEL}')
    cmd = shlex.split(links[0])
    missing = [u for u in UNBOUND if u not in cmd]
    if missing:
        raise Refused('the link command has no ' + ', '.join(missing) + ': the build is not the one this relink knows')
    cmd = [a for a in cmd if a not in UNBOUND]
    cmd[cmd.index('-o') + 1] = out
    return cmd + ['-Wl,-syslibroot,' + link_root, os.path.join(build, PLATFORM), os.path.join(link_root, 'usr/lib/libSystem.B.dylib')]


def configure_argv(cb, src: Path, build: Path, launcher: Path) -> list[str]:
    tc = os.path.join(cb.toolchain_dir(), 'usr', 'bin')
    deps = cb.deps_root()
    return (['cmake', '-G', 'Ninja', '-S', str(src), '-B', str(build), '-DCMAKE_C_COMPILER=' + os.path.join(tc, 'clang'),
             '-DCMAKE_CXX_COMPILER=' + os.path.join(tc, 'clang++')] + cb.LOCK['cmake_profile'] +
            # core_build.py configure --with-deps, as the measured core builds ran
            ['-DCMAKE_PREFIX_PATH=%s/usr' % deps, '-DBoost_DIR=%s' % os.path.join(deps, cb.LOCK['deps']['boost_dir']),
             '-DBoost_NO_SYSTEM_PATHS=ON'] +
            ['-DCMAKE_%s_COMPILER_LAUNCHER=%s' % (lang, launcher) for lang in ('C', 'CXX', 'ASM')])


def build(out: Path, link_root: Path, jobs: int) -> dict:
    import core_build as cb
    link_root = link_root.resolve(strict=True)
    libsystem = link_root / 'usr/lib/libSystem.B.dylib'
    if not libsystem.is_file():
        raise Refused(f'{link_root} has no usr/lib/libSystem.B.dylib: pass the RuntimeRoot frostline setup made')
    if not (out / 'compose.json').is_file():
        raise Refused(f'{out} has no compose.json: run compose first')
    if (out / 'build').exists():
        raise Refused(f'{out / "build"} exists: build writes a new folder')
    if not os.path.exists(os.path.join(cb.deps_root(), '.lab-receipt.json')):
        raise Refused('the host packages are not extracted: runtime/arm-bootstrap/core_build.py toolchain; deps')
    lacking = [t for t in cb.HOST_TOOLS if not shutil.which(t, path=cb.build_env()['PATH'])]
    if lacking:
        raise Refused('host tools missing: %s (Ubuntu: apt install %s)' % (' '.join(lacking), ' '.join(cb.HOST_TOOLS[t] for t in lacking)))
    (out / 'build').mkdir()
    launcher = out / 'build' / 'o2-launch'
    launcher.write_text('#!/bin/sh\n# every compile gets o2\'s flags last (core_public.py)\nexec "$@" %s\n' % ' '.join(O2_FLAGS))
    launcher.chmod(0o755)
    e, logs, rec = cb.build_env(), out / 'build' / 'logs', {'jobs': jobs, 'flags': list(O2_FLAGS), 'steps': []}
    logs.mkdir()

    def step(name: str, argv: list[str], cwd: Path | None = None) -> None:
        with open(logs / (name + '.log'), 'wb') as f:
            r = subprocess.run(argv, cwd=cwd, env=e, stdout=f, stderr=subprocess.STDOUT)
        rec['steps'].append({'name': name, 'exit': r.returncode, 'log': str(logs / (name + '.log'))})
        if r.returncode:
            raise Refused(f'{name} exited {r.returncode}: see {logs / (name + ".log")}')

    canon = out / 'build' / 'canon'
    for which, targets in (('canon', CANON_TARGETS), ('base', BASE_TARGETS)):
        b = out / 'build' / which
        step('configure-' + which, configure_argv(cb, out / 'src' / which, b, launcher))
        if which == 'canon':  # libsystem_pthread first: the TPIDRRO table pins its bytes (PTHREAD_ROW)
            step('build-canon-pthread', ['ninja', '-C', str(b), '-j%d' % jobs, 'system_pthread'])
            rec['pins'] = {'libsystem_pthread.dylib': pin_pthread(out / 'src' / 'canon' / TPIDRRO_TABLE, b / PTHREAD)}
        step('build-' + which, ['ninja', '-C', str(b), '-j%d' % jobs] + list(targets))
    line = subprocess.run(['ninja', '-C', str(canon), '-t', 'commands', KERNEL], env=e, check=True, capture_output=True,
                          text=True).stdout.splitlines()[-1]
    relinked = out / 'build' / 'relinked' / KERNEL
    relinked.parent.mkdir(parents=True)
    step('relink-libsystem_kernel', relink_command(line, str(relinked), str(link_root), str(canon)), cwd=canon)
    art = out / 'artifacts'
    art.mkdir()
    built = {}
    for name, (which, rel) in ARTIFACTS.items():
        shutil.copy2(out / 'build' / which / rel, art / name)
        built[name] = {'from': which + '/' + rel, 'sha256': sha(art / name), 'size': (art / name).stat().st_size}
    check_rows(art)
    compose_rec = json.loads((out / 'compose.json').read_text())
    rec.update(kind='frostline-core-public', artifacts=built, series_head_tree=compose_rec['head_tree'],
               replayed_base=compose_rec['replayed_base'], series_at=compose_rec['series_at'],
               series_release=compose_rec['series_release'], series_source=compose_rec['series_source'],
               release_series=compose_rec['release_series'] is True, series_digest=compose_rec['series_digest'],
               series_record_sha256=compose_rec['series_record_sha256'],
               series_private_commit=compose_rec['series_private_commit'], series_files=compose_rec['series_files'],
               link_root={'path': str(link_root), 'libSystem_sha256': sha(libsystem)},
               # a tree-mode kit compares its arm-workqueue/inputs.json with a core record's inputs: this
               # core was built from this tree, so it records this tree's
               inputs=json.loads(WQ_INPUTS.read_text()))
    (out / 'core-public.json').write_text(json.dumps(rec, indent=1, sort_keys=True) + '\n')
    return rec


# ---- parity --------------------------------------------------------------------------------------------------------
def tool(name: str) -> str:
    import core_build as cb
    return os.path.join(cb.toolchain_dir(), 'usr', 'bin', name)


def run(*a: str) -> str:
    return subprocess.run(a, capture_output=True, text=True, errors='replace').stdout


def exports(p: Path) -> list[str]:
    return sorted({l.split()[-1] for l in run(tool('llvm-nm'), '--extern-only', '--defined-only', str(p)).splitlines()
                   if l.strip()})


MACHO_KEYS = {'LC_LOAD_DYLIB': ('name',), 'LC_ID_DYLIB': ('name',), 'LC_LOAD_WEAK_DYLIB': ('name',),
              'LC_REEXPORT_DYLIB': ('name',), 'LC_RPATH': ('path',), 'LC_LOAD_DYLINKER': ('name',),
              'LC_SEGMENT_64': ('segname',), 'LC_BUILD_VERSION': ('platform', 'minos', 'sdk'),
              'LC_VERSION_MIN_MACOSX': ('version', 'sdk')}
ELF_PHDRS = ('PHDR', 'INTERP', 'LOAD', 'DYNAMIC', 'NOTE', 'TLS', 'RELRO', 'STACK', 'EH_FRAME', 'PROPERTY')


def load_commands(headers: str) -> list[str]:
    """One line per Mach-O load command (its kind and identifying fields) or ELF program header and dynamic entry, from
    llvm-objdump --private-headers output."""
    out, cur = [], None
    if 'Load command' in headers:
        for l in headers.splitlines():
            l = l.strip()
            m = re.match(r'cmd (LC_\w+)$', l)
            if m:
                cur = m.group(1)
                out.append(cur)
            elif cur in MACHO_KEYS and l.split()[:1] and l.split()[0] in MACHO_KEYS[cur]:
                out[-1] += ' ' + ' '.join(l.split()[:2])
        return out
    for l in headers.splitlines():
        w = l.split()
        if w[:1] and w[0] in ELF_PHDRS:
            out.append(w[0])
        elif w[:1] and w[0] in ('NEEDED', 'SONAME', 'RUNPATH', 'RPATH', 'FLAGS'):
            out.append(' '.join(w))
    return out


def compare(ours: Path, sealed: Path) -> dict:
    a, b = exports(ours), exports(sealed)
    la = load_commands(run(tool('llvm-objdump'), '--macho', '--private-headers', str(ours)) or
                       run(tool('llvm-objdump'), '--private-headers', str(ours)))
    lb = load_commands(run(tool('llvm-objdump'), '--macho', '--private-headers', str(sealed)) or
                       run(tool('llvm-objdump'), '--private-headers', str(sealed)))
    return diff_report(ours.stat().st_size, sealed.stat().st_size, a, b, la, lb)


def diff_report(size_a: int, size_b: int, exp_a: list[str], exp_b: list[str], lc_a: list[str], lc_b: list[str]) -> dict:
    return {'size': [size_a, size_b], 'size_delta_pct': round(100.0 * (size_a - size_b) / size_b, 1) if size_b else None,
            'exports': [len(exp_a), len(exp_b)],
            'exports_only_public': sorted(set(exp_a) - set(exp_b)), 'exports_only_sealed': sorted(set(exp_b) - set(exp_a)),
            'load_commands': [len(lc_a), len(lc_b)], 'load_commands_equal': lc_a == lc_b,
            'load_commands_only_public': [x for x in lc_a if x not in lc_b],
            'load_commands_only_sealed': [x for x in lc_b if x not in lc_a]}


def kit_matches(out: Path, core: Path, repo: Path = REPO) -> str:
    """refused unless the kit whose core folder is CORE carries the series this core was composed from (compose.json). One of
    two ways, never a string of this tree checked against itself:
    - a release series (series-at.json): the kit's sealed stack/core.json darling_tree.series_digest equals this compose's
      (the apply order and each file's sha256), and its release is the record's;
    - any other (--series-at REF, a private checkout): REF's commit carries the kit's release tag alpha-X.Y.Z in REPO.
    -> the kit's release"""
    try:
        release = json.loads((core.parent / 'stack/KIT-VERSION.json').read_text())['release']
    except (OSError, ValueError, KeyError) as e:
        raise Refused(f'{core.parent} has no stack/KIT-VERSION.json release ({e}): --core is an installed kit\'s core folder') from None
    comp = json.loads((out / 'compose.json').read_text())
    if comp.get('release_series') is True:
        try:
            sealed = json.loads((core.parent / 'stack/core.json').read_text())['darling_tree'].get('series_digest')
        except (OSError, ValueError, KeyError) as e:
            raise Refused(f'{core.parent} has no stack/core.json darling_tree ({e})') from None
        if release != 'canon' + str(comp.get('series_release')):
            raise Refused(f'the kit at {core.parent} is {release}; this core\'s series is {comp.get("series_release")}\'s record')
        if not sealed:
            raise Refused(f'the kit at {core.parent} ({release}) records no series digest (a kit sealed before it did): '
                          'compare in a private checkout with --series-at alpha-X.Y.Z')
        if sealed != comp.get('series_digest'):
            diff = sorted(n for n in set(sealed.get('files', {})) | set(comp['series_digest']['files'])
                          if sealed.get('files', {}).get(n) != comp['series_digest']['files'].get(n))
            raise Refused(f'the kit at {core.parent} ({release}) was sealed from another series than this core\'s: '
                          + (', '.join(diff[:5]) if diff else 'the same files in another order'))
        return release
    at = str(comp.get('series_at'))
    tags = git('tag', '--points-at', at, cwd=repo).split() if re.fullmatch(r'[0-9a-f]{40}', at) else []
    if 'alpha-' + release.removeprefix('canon') not in tags:
        raise Refused(f'the kit at {core.parent} is {release}; this core\'s series is at {at[:12]}, which does not carry the '
                      f'tag alpha-{release.removeprefix("canon")}: compose again with --series-at alpha-{release.removeprefix("canon")}')
    return release


def parity(out: Path, core: Path) -> dict:
    rep = {'kit_release': kit_matches(out, core)}
    for name in ARTIFACTS:
        sealed = core / 'artifacts' / name
        if not sealed.is_file():
            raise Refused(f'{sealed} is missing: --core is the installed kit\'s core folder')
        rep[name] = compare(out / 'artifacts' / name, sealed)
    # the pin rows: the built kernel's names our pthread, the sealed kernel's names the sealed pthread (never the same bytes)
    ours = out / 'artifacts' / 'libsystem_pthread.dylib'
    pins = json.loads((out / 'core-public.json').read_text()).get('pins', {})
    now = pins.get('libsystem_pthread.dylib', {}).get('now', {})
    rep['tpidrro_pins'] = {'libsystem_pthread.dylib': {
        'row': now, 'matches_artifact': now == {'sha256': sha(ours), 'uuid': macho_uuid(ours.read_bytes()).hex()},
        'sealed_pthread': {'sha256': sha(core / 'artifacts' / 'libsystem_pthread.dylib'),
                           'uuid': macho_uuid((core / 'artifacts' / 'libsystem_pthread.dylib').read_bytes()).hex()}}}
    (out / 'parity.json').write_text(json.dumps(rep, indent=1) + '\n')
    return rep


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('series')
    p.add_argument('--series-at', help='the commit whose series and core.json to read (default: the checkout, as series-at.json pins it)')
    p = sub.add_parser('series-at')
    p.add_argument('--release', required=True, help='the release the export is of, such as 4.38.37')
    p.add_argument('--private-commit', required=True, help="the release tag's commit in the private repository")
    p = sub.add_parser('compose')
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--fork', type=Path, help="the fork clone (default: the core build's work folder's fork/)")
    p.add_argument('--source', type=Path, required=True, help="core_build.py's source tree (PRIVATE/src/darling-L)")
    p.add_argument('--series-at', help='the commit whose series and core.json to read (default: the checkout, as series-at.json pins it)')
    p = sub.add_parser('build')
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--link-root', type=Path, required=True)
    p.add_argument('--jobs', type=int, default=os.cpu_count() or 2)
    p = sub.add_parser('parity')
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--core', type=Path, required=True)
    a = ap.parse_args(argv)
    try:
        if a.cmd == 'series-at':
            rec = write_series_at(a.release, a.private_commit)
            print(SERIES_AT, rec['release'], rec['private_commit'], len(rec['files']), 'files')
            return 0
        ref = a.series_at if a.cmd in ('series', 'compose') else None
        if a.cmd == 'series':
            with tempfile.TemporaryDirectory(prefix='core-public-series-') as d:
                at = series_for(ref, Path(d) / 'at')
                seed, added = series_order(at['core_json'], at['series'], superseded_of(at['superseded']))
            print('series at', at['commit'], at['release'] or '-', 'from', at['source'],
                  'release series' if at['release_series'] else 'NOT a release series')
            for n, f in enumerate(seed + added, 1):
                print(n, 'seed' if n <= len(seed) else 'added', f.name)
            return 0
        if a.cmd == 'compose':
            r = compose(a.out.resolve(), base_replay.fork_of(a.fork), a.source.resolve(), ref)
            print(json.dumps({k: r[k] for k in ('replayed_base', 'series_at', 'seed', 'seed_tree', 'head_tree')}))
            return 0
        if a.cmd == 'build':
            r = build(a.out.resolve(), a.link_root, a.jobs)
            print(json.dumps({k: v['sha256'][:12] for k, v in r['artifacts'].items()}))
            return 0
        rep = parity(a.out.resolve(), a.core.resolve())
        print('kit', rep.pop('kit_release'), 'matches the series commit')
        for k, v in rep.items():
            print('%-34s size %9d vs %9d (%+.1f%%)  exports %5d vs %5d (+%d -%d)  load commands %s' % (
                k, v['size'][0], v['size'][1], v['size_delta_pct'], v['exports'][0], v['exports'][1],
                len(v['exports_only_public']), len(v['exports_only_sealed']),
                'equal' if v['load_commands_equal'] else 'differ (+%d -%d)' % (
                    len(v['load_commands_only_public']), len(v['load_commands_only_sealed']))))
        return 0
    except (Refused, base_replay.Refused) as e:
        print(f'core_public.py: {e}', file=sys.stderr)
        return 2


if __name__ == '__main__':
    sys.exit(main())
