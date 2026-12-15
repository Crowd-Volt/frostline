#!/usr/bin/env python3
"""Build canon's Darling core from public inputs (BOOTSTRAP-public.md section 2 step 4; DESIGN-bootstrap-core layer 3).

  core_public.py series [--series-at REF]                print the series order, every file pinned to its place
  core_public.py series-at --release R --private-commit C  write series-at.json from this checkout (export.py's step)
  core_public.py compose --out D [--fork F] [--series-at REF]
                                                         D/replay (base_replay), D/series (git), D/src/{base,canon}
  core_public.py build --out D --link-root R [--jobs N]  two CMake builds, the link-root relink, D/artifacts, D/build.json
  core_public.py record --out D --link-root R --native-build N
                                                         the gates on D/artifacts (the guest probes compile with N's clang, ld
                                                         and SDK), then D/core.json, D/fastloop-build-receipt.json,
                                                         D/core-public.json and D/SOURCE-OFFER.json (no tarball): D is
                                                         the kit inputs' `core` folder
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
core_public.py and base_replay.py) is the one series-at.json pins and is committed at HEAD. canon/ci/export.py --version X.Y.Z
writes the record, the export's release claim (the version and the commit it exported), into every export, after the scrub,
so a one-commit export, which has no history, builds the release's series. Records then say it matches the record in this tree at commit HEAD: the export's commit. The bytes read are compared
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
CMakeLists, mldr's, does not win), and with them -ffile-prefix-map and -fdebug-prefix-map from the core folder, the toolchain,
the host packages, the work folder and $HOME to fixed relative names, frostline/<root> (PREFIX_PLACEHOLDERS), so no build machine
path reaches debug info, __FILE__ or a lambda's name; every Mach-O link gets ld64's -oso_prefix with the core folder, so its
debug map names objects relative to it. libsystem_kernel is then relinked the way build_canon3.py does it: without the
flat-namespace -U binds of calloc and os_unfair_lock, against libsystem_platform and the simulator runtime's libSystem.B
(--link-root: the user's own sealed RuntimeRoot from frostline setup, never a bundled Apple file).

The record: core_record.py, the writer build_canon3.py (the lab's fastloop core) also calls, so the two routes' shared fields
come from one function. `passed` is true only because the guest probes and the darlingserver safety test ran in this record
call, on the artifacts it hashes (hashed before and after them); a gate that fails or cannot run writes no record. Before
the gates, a byte scan refuses an artifact that still names any /home/ or one of the folders build prefix-mapped. The
records are the builder's own statement: what ties a core to a series for anyone else is the sealed digest in a released
kit (seal.py computes it from the tree it seals and refuses a record that names another), or a rebuild. They name no owner,
machine or host folder: artifact paths are relative to D, the link runtime is <LINK_ROOT>. core.json's
`inputs` is this tree's runtime/arm-workqueue/inputs.json, read when the record is written: a tree seal and a launch compare
it with the kit's own.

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
# the guest probes' compiler lane: clang, ld and the SDK, each relative to the native-build folder record is given
HELLO_LOCK = REPO / 'runtime/arm-hello/hello.lock.json'
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(REPO / 'runtime/arm-bootstrap'))
import base_replay  # noqa: E402
import core_record  # noqa: E402
import tpidrro_rows as TR  # noqa: E402

O2_FLAGS = ('-O2', '-g', '-fno-omit-frame-pointer')
# The fixed names debug info, __FILE__ and lambda type names carry in place of the build machine's folders (the zero-hit kit
# scrub gate; the .39 kit's darlingserver and mldr carried the toolchain's home path): the core folder (--out, its sources and
# build trees), the toolchain, the host packages, the core build's work folder and $HOME. record refuses an artifact that still
# names one of those folders or any /home/ (LEAK_GATE). Its limit: it is a raw byte scan (leaks()), so it is blind to compressed
# debug sections (SHF_COMPRESSED, .zdebug_*) and to a build path outside /home/ and those roots (a link root under /run/, say).
PREFIX_PLACEHOLDERS = {'out': 'frostline/core', 'toolchain': 'frostline/toolchain', 'deps': 'frostline/deps',
                       'work': 'frostline/work', 'home': 'frostline/home'}
LEAK_GATE = b'/home/'
# canon's tree holds these three whole; the series also writes src/startup and three libpthread files, laid over the base
CANON_SUBTREES = base_replay.GATED
KERNEL = 'src/external/xnu/darling/src/libsystem_kernel/libsystem_kernel.dylib'
PLATFORM = 'src/external/libplatform/libsystem_platform.dylib'
# ninja deletes a response file once its command succeeds; the kernel's link line names one (CMake writes the object list
# into CMakeFiles/system_kernel.rsp when the line would pass about 128 KiB), and the relink replays that line after the build
NINJA = ('ninja', '-d', 'keeprsp')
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
    """series-at.json for RELEASE from the tree at ROOT: canon/ci/export.py runs it in the export it just wrote, with its
    --version and the commit it exported, after the scrub, so it pins the bytes the export holds. RELEASE and private_commit are
    the release claim: release.py promote tags private_commit only when the kit built from this export claims both (the
    export's own commit is what a build names, since the scrub changed some of the private commit's bytes)."""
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


def gitlinks(repo: Path) -> list[tuple[str, str]]:
    """(path, commit) of every submodule REPO's HEAD names"""
    out = []
    for line in git('ls-tree', '-r', 'HEAD', cwd=repo).splitlines():
        meta, path = line.split('\t', 1)
        if meta.split()[1] == 'commit':
            out.append((path, meta.split()[2]))
    return out


def clean_at(repo: Path, commit: str, where: str) -> int:
    """REPO is a clean checkout of COMMIT, and so is every submodule checkout below it (core_build.py source clones each
    one at its gitlink; one it did not fetch is absent). -> the number of checkouts checked"""
    if git('rev-parse', 'HEAD', cwd=repo) != commit:
        raise Refused(f'{where} is not at {commit}')
    changes = git('status', '--porcelain', '--untracked-files=all', '--ignored', '--ignore-submodules=all', cwd=repo)
    if changes:
        lines = changes.splitlines()
        raise Refused(f'{where} has changes: the source must be core_build.py source\'s unpatched checkout ({len(lines)} '
                      f'paths, first: {"; ".join(lines[:5])})')
    n = 1
    for path, sha in gitlinks(repo):
        if (repo / path / '.git').exists():
            n += clean_at(repo / path, sha, f'{where}/{path}')
    return n


def check_source(source: Path, lock: dict) -> dict:
    """--source is the pinned fork: its commit and tree are inputs.lock.json's darling, it and every submodule checkout are
    clean at their gitlinks, and the lock's required submodules are there -> what was checked"""
    if not (source / '.git').exists():
        raise Refused(f'{source} is not a git checkout: pass core_build.py source\'s tree (PRIVATE/src/darling-L)')
    tree = git('rev-parse', 'HEAD^{tree}', cwd=source)
    if tree != lock['tree']:
        raise Refused(f'{source} is tree {tree}, not the fork pin {lock["tree"]}')
    checked = clean_at(source, lock['commit'], str(source))
    missing = [p for p in lock.get('submodules_required', []) if not (source / p / '.git').exists()]
    if missing:
        raise Refused(f'{source} lacks the required submodules {", ".join(missing)}')
    return {'commit': lock['commit'], 'tree': tree, 'checkouts': checked}


# the files outside the series that decide the core: their sha256 goes into the records. A limit: compose and base_replay read
# these from the checkout again after hashing (the series files alone are read from the copy that was hashed), and the
# toolchain and deps trees are compared when build starts but read later by cmake and ninja. Only the account that runs the
# build can change them in between, and it controls every input anyway; the records state what was read, not a proof.
PINS = ('canon/darling/base.json', 'runtime/arm-bootstrap/inputs.lock.json')


def compose(out: Path, fork: Path, private_source: Path, ref: str | None) -> dict:
    """D/replay, D/series and D/src/{base,canon}, the series as commit REF has it, or as series-at.json pins it (series_for). private_source is core_build.py's
    checkout of the fork at its pin with the core build's submodules (core_build.py nested, then source --label L, unpatched)."""
    if out.exists():
        raise Refused(f'{out} exists: compose writes a new folder')
    lock = json.loads(base_replay.LOCK.read_text())['darling']
    source = check_source(private_source, lock)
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
    # the fork as replay checked it: the clone holds the lock's commit, and the gate's tree is canon's base
    rec.update(fork={k: lock[k] for k in ('url', 'commit', 'tree')}, private_source=str(private_source), source=source,
               input_pins={rel: sha(REPO / rel) for rel in PINS}, replayed_base=got,
               series_at=at['commit'], series_release=at['release'], series_source=at['source'],
               release_series=at['release_series'], series_record_sha256=at['record_sha256'],
               series_private_commit=at['private_commit'], series_files=at['files'])
    (out / 'compose.json').write_text(json.dumps(rec, indent=1) + '\n')
    return rec


def relink_command(line: str, out: str, link_root: str, build: str) -> list[str]:
    """The ninja link line of libsystem_kernel.dylib, rewritten: the -U binds dropped, -syslibroot, libsystem_platform and
    the runtime's libSystem.B added, the output at out, its response files inline and without CMake's build rpath. Refuses a
    line without the binds (nothing to rewrite), and one whose response file the build folder no longer holds."""
    parts = [p.strip() for p in line.split('&&')]
    links = [p for p in parts if re.search(r'(^|\s)-o\s+' + re.escape(KERNEL) + r'(\s|$)', p)]
    if len(links) != 1:
        raise Refused(f'{len(links)} link commands write {KERNEL}')
    cmd = shlex.split(links[0])
    missing = [u for u in UNBOUND if u not in cmd]
    if missing:
        raise Refused('the link command has no ' + ', '.join(missing) + ': the build is not the one this relink knows')
    cmd = [a for a in cmd if a not in UNBOUND]
    gone = [a for a in cmd if a.startswith('@') and not os.path.isfile(os.path.join(build, a[1:]))]
    if gone:
        raise Refused('the link command reads %s, which %s does not hold: the build ran ninja without -d keeprsp'
                      % (', '.join(gone), build))
    # the response file goes inline and CMake's build rpath goes, in it as on the line: it carries LINK_LIBRARIES, whose
    # -Wl,-rpath,<build folders> the link launcher cannot see there (int r5 on lab 3, 12-15: the kernel kept that LC_RPATH)
    cmd = [x for a in cmd for x in (shlex.split(Path(build, a[1:]).read_text()) if a.startswith('@') else [a])]
    cmd = [a for a in cmd if not a.startswith('-Wl,-rpath,')]
    cmd[cmd.index('-o') + 1] = out
    return cmd + ['-Wl,-syslibroot,' + link_root, os.path.join(build, PLATFORM), os.path.join(link_root, 'usr/lib/libSystem.B.dylib')]


def prefix_maps(roots: dict[str, str]) -> list[str]:
    """-ffile-prefix-map and -fdebug-prefix-map from each of ROOTS ({PREFIX_PLACEHOLDERS name: folder}, as given and resolved)
    to its placeholder. clang, as gcc, takes the last map whose prefix matches, so the folders go shortest first: a folder
    inside another (the toolchain inside the work folder, the work folder inside $HOME) keeps its own name. -ffile-prefix-map
    covers __FILE__, lambda names and debug info in C and C++; the driver hands -fdebug-prefix-map to the integrated assembler
    (.S). A folder with '=' in its path or the root itself is refused: no map could name it."""
    pairs = set()
    for name, folder in roots.items():
        for p in {os.path.abspath(folder), os.path.realpath(folder)}:
            if p == '/' or '=' in p:
                raise Refused(f'{name} folder {p} cannot be prefix-mapped: build in a folder below / without "=" in its path')
            pairs.add((p, PREFIX_PLACEHOLDERS[name]))
    out = []
    for p, to in sorted(pairs, key=lambda x: (len(x[0]), x)):
        out += [f'-ffile-prefix-map={p}={to}', f'-fdebug-prefix-map={p}={to}']
    return out


def build_roots(cb, out: Path) -> dict[str, str]:
    """the folders a compile of this build can name: the core folder, the toolchain, the host packages, the work folder, $HOME"""
    return {'out': str(out), 'toolchain': cb.toolchain_dir(), 'deps': cb.deps_root(), 'work': cb.work(),
            'home': os.environ['HOME']}


def write_launcher(path: Path, flags: list[str]) -> None:
    """the compiler launcher every C, C++ and ASM compile runs through (configure_argv): FLAGS last, after the command's own"""
    path.write_text('#!/bin/sh\n# every compile gets o2\'s flags and the prefix maps last (core_public.py)\nexec "$@" %s\n'
                    % ' '.join(shlex.quote(f) for f in flags))
    path.chmod(0o755)


def write_link_launcher(path: Path, oso_prefix: str) -> None:
    """the linker launcher configure_argv gives CMake for C and C++ links. A Mach-O link (one with an -arch argument: the
    dylibs and dyld) gets -Wl,-oso_prefix,OSO_PREFIX last: ld64 writes each object's absolute path into the debug map (N_OSO)
    and no compiler map reaches it, so the core folder's prefix is cut from those paths. It also loses every -Wl,-rpath,...:
    CMake (a Linux host's, which takes the dylibs for ELF) hands the link its build folders as one colon list, which ld64
    writes as an LC_RPATH naming the build machine (int r4 on lab 3, 12-15); the dylibs load by install name, never by it.
    An ELF link (mldr, darlingserver, the host tools) runs as it is. The relink of libsystem_kernel replays the kernel's link
    line, launcher included."""
    path.write_text('#!/bin/sh\n# Mach-O links lose the build rpath and get ld64\'s -oso_prefix last (core_public.py)\n'
                    'for a in "$@"; do\n  [ "$a" = -arch ] || continue\n'
                    '  for b in "$@"; do shift; case $b in -Wl,-rpath,*) ;; *) set -- "$@" "$b" ;; esac; done\n'
                    '  exec "$@" %s\ndone\nexec "$@"\n'
                    % shlex.quote('-Wl,-oso_prefix,' + oso_prefix))
    path.chmod(0o755)


def leaks(art: Path, roots: dict[str, str]) -> list[str]:
    """what ART's bytes still name: /home/ or one of ROOTS' folders (as recorded and resolved), a strings-style byte scan"""
    data = art.read_bytes()
    found = ['/home/'] if LEAK_GATE in data else []
    for name, folder in sorted(roots.items()):
        if any(os.fsencode(p) in data for p in {os.path.abspath(folder), os.path.realpath(folder)} if p != '/'):
            found.append(f'the {name} folder')
    return found


def configure_argv(cb, src: Path, build: Path, launcher: Path, link_launcher: Path, maps: list[str]) -> list[str]:
    """CMake's command line. C and C++ compiles run through LAUNCHER (o2's flags and MAPS last); CMake (3.28) gives an ASM
    compile no launcher, so the prefix maps reach the .S units as CMAKE_ASM_FLAGS, which Darling's CMakeLists only append to
    (int r4 on lab 3, 12-15: dyldStartup.S, built with -gfull, named its source folder in dyld's N_SO). They go in
    CMAKE_C_FLAGS as well, because compiler-rt sets its ASM flags from the C flags (a C compile then carries them twice)"""
    tc = os.path.join(cb.toolchain_dir(), 'usr', 'bin')
    deps = cb.deps_root()
    return (['cmake', '-G', 'Ninja', '-S', str(src), '-B', str(build), '-DCMAKE_C_COMPILER=' + os.path.join(tc, 'clang'),
             '-DCMAKE_CXX_COMPILER=' + os.path.join(tc, 'clang++')] + cb.LOCK['cmake_profile'] +
            # core_build.py configure --with-deps, as the measured core builds ran
            ['-DCMAKE_PREFIX_PATH=%s/usr' % deps, '-DBoost_DIR=%s' % os.path.join(deps, cb.LOCK['deps']['boost_dir']),
             '-DBoost_NO_SYSTEM_PATHS=ON'] +
            ['-DCMAKE_%s_COMPILER_LAUNCHER=%s' % (lang, launcher) for lang in ('C', 'CXX')] +
            ['-DCMAKE_%s_FLAGS=%s' % (lang, ' '.join(maps)) for lang in ('C', 'ASM')] +
            ['-DCMAKE_%s_LINKER_LAUNCHER=%s' % (lang, link_launcher) for lang in ('C', 'CXX')])


def _member_rel(name: str, prefix: str | None) -> str | None:
    """an archive entry's path inside PREFIX/ (None when it is elsewhere; '' for PREFIX itself)"""
    name = name.removeprefix('./').rstrip('/')
    if prefix is None:
        return name
    if name != prefix and not name.startswith(prefix + '/'):
        return None
    return name[len(prefix) + 1:]


def _inside(rel: str) -> bool:
    """REL stays inside the folder it is joined to: relative, with no .. part"""
    from pathlib import PurePosixPath
    return bool(rel) and not PurePosixPath(rel).is_absolute() and '..' not in PurePosixPath(rel).parts


class _Compare:
    """an extracted folder ROOT against its archive's entries, one entry at a time: a folder is a folder; a symlink is a
    symlink with the entry's target; a file is a regular file with the entry's bytes; a hard link is a regular file with the
    bytes of the file it names, which must be an earlier entry of the same archive (so never outside ROOT); every entry but a
    symlink gives no permission bit the archive does not (setuid, setgid, sticky and write bits included: extraction under a
    umask only takes bits away). Owners are not compared. An entry named outside ROOT is refused."""

    def __init__(self, root: Path, differs: str, extra: str) -> None:
        self.root, self.differs, self.extra_said = root, differs, extra
        self.what = ''
        self.seen: set[str] = set()
        self.digests: dict[str, str] = {}
        self.files = self.size = 0

    def entry(self, m, rel: str, data: bytes | None, link: str | None) -> None:
        if not _inside(rel):
            raise Refused(f'{self.what} names an entry outside its folder: {m.name}')
        if m.islnk() and (link is None or link not in self.digests):
            raise Refused(f'{self.what} holds a hard link {m.name} to {m.linkname}, no earlier file of its own')
        p = self.root / rel
        self.seen.add(rel)
        want = hashlib.sha256(data).hexdigest() if data is not None else self.digests.get(link) if m.islnk() else None
        if not self.same(m, p, want):
            raise Refused(self.differs.format(p=p, what=self.what))
        if m.isfile() or m.islnk():
            self.digests[rel] = want
            self.files += 1
            self.size += p.stat().st_size

    @staticmethod
    def same(m, p: Path, want: str | None) -> bool:
        try:
            st = os.lstat(p)
        except OSError:
            return False
        if m.issym():
            return stat.S_ISLNK(st.st_mode) and os.readlink(p) == m.linkname
        if st.st_mode & 0o7777 & ~(m.mode & 0o7777):
            return False
        if m.isdir():
            return stat.S_ISDIR(st.st_mode)
        if m.isfile() or m.islnk():
            return stat.S_ISREG(st.st_mode) and (not m.isfile() or st.st_size == m.size) and sha(p) == want
        return False

    def extra(self, skip: tuple[str, ...]) -> None:
        """nothing in ROOT the archive does not hold, but SKIP's paths at its top"""
        extra = sorted(rel for r, ds, fs in os.walk(self.root) for n in ds + fs
                       if (rel := str(Path(r, n).relative_to(self.root))) not in self.seen and rel not in skip)
        if extra:
            raise Refused(f'{self.root} holds files its {self.extra_said}: {", ".join(extra[:5])}')


def verify_tree(archive: Path, prefix: str, dest: Path, skip: tuple[str, ...] = ('.lab-receipt.json',)) -> int:
    """DEST holds exactly what ARCHIVE's PREFIX/ holds (a .tar.gz), compared as _Compare says, and nothing else (SKIP's
    top-level paths aside). -> the number of entries compared"""
    import tarfile
    cmp = _Compare(dest, '{p} is not the file {what} holds: extract the toolchain again', 'archive does not')
    cmp.what = archive.name
    with tarfile.open(archive, 'r:gz') as tar:
        for m in tar:
            rel = _member_rel(m.name, prefix)
            if not rel:
                continue
            data = tar.extractfile(m).read() if m.isfile() else None
            cmp.entry(m, rel, data, _member_rel(m.linkname, prefix) if m.islnk() else None)
    cmp.extra(skip)
    return len(cmp.seen)


def verify_packages(debs: list[tuple[Path, str]], root: Path, skip: tuple[str, ...] = ('.lab-receipt.json',)) -> dict:
    """ROOT holds exactly what the pinned .debs DEBS ((file, sha256), dpkg-deb -x order) extract to: each .deb read once,
    its bytes hashed against the pin and those same bytes read by dpkg-deb, then its data tree compared as _Compare says,
    and nothing else (SKIP's top-level paths aside) -> counts"""
    import io
    import tarfile
    cmp = _Compare(root, '{p} is not what {what} holds: extract the host packages again', 'packages do not')
    for deb, want in debs:
        try:
            raw = deb.read_bytes() if deb.is_file() else None
        except OSError:
            raw = None
        if raw is None or hashlib.sha256(raw).hexdigest() != want:
            raise Refused(f'{deb} is missing or not the pinned package (sha256): fetch the host packages again')
        tree = subprocess.run(['dpkg-deb', '--fsys-tarfile', '/dev/stdin'], input=raw, capture_output=True)
        if tree.returncode:
            raise Refused(f'dpkg-deb cannot read {deb}: {tree.stderr.decode(errors="replace").strip()[:200]}')
        cmp.what = deb.name
        with tarfile.open(fileobj=io.BytesIO(tree.stdout), mode='r:') as tar:
            for m in tar:
                rel = _member_rel(m.name, None)
                if not rel:
                    continue
                cmp.entry(m, rel, tar.extractfile(m).read() if m.isfile() else None,
                          _member_rel(m.linkname, None) if m.islnk() else None)
    cmp.extra(skip)
    return {'packages': len(debs), 'files': cmp.files, 'bytes': cmp.size}


def check_toolchain(cb) -> dict:
    """the extracted toolchain is the pinned archive's bytes, and the extracted host packages are the pinned .debs' bytes (each
    .deb re-hashed against inputs.lock.json, every file compared with its data tree: MEASURED 12-13, the boost set of 21
    packages, 15770 files and 208 MB, in about 2 s) -> what was checked"""
    pin, dest = cb.LOCK['swift'], Path(cb.toolchain_dir())
    archive = Path(cb.work()) / 'cache' / (pin['sha256'] + '.tar.gz')
    if not archive.is_file() or sha(archive) != pin['sha256']:
        raise Refused(f'the toolchain archive {archive} is missing or not the pin: core_build.py toolchain')
    entries = verify_tree(archive, pin['directory'], dest)
    try:
        got = json.loads((Path(cb.deps_root()) / '.lab-receipt.json').read_text())['packages']
    except (OSError, ValueError, KeyError):
        raise Refused('the host packages are not extracted: runtime/arm-bootstrap/core_build.py toolchain; deps') from None
    want = [{k: p[k] for k in ('name', 'version', 'sha256')} for p in cb.LOCK['deps']['packages']]
    if got != want:
        raise Refused(f'{cb.deps_root()} was extracted from other packages than inputs.lock.json pins: extract them again')
    debdir = Path(cb.work()) / 'deps' / 'debs'   # core_build.py deps keeps the .debs it extracted, by these names
    debs = [(debdir / ('%s_%s_arm64.deb' % (p['name'], p['version'].replace(':', '%3a'))), p['sha256']) for p in want]
    deps = verify_packages(debs, Path(cb.deps_root()))
    return {'archive_sha256': pin['sha256'], 'entries': entries, 'deps': cb.LOCK['deps']['name'],
            'deps_contents': dict(deps, check='each .deb read once and its bytes hashed against the lock, those bytes '
                                  'unpacked; every extracted file and hard link compared by bytes, every symlink by target, '
                                  'every mode no wider than the .deb gives; owners not compared')}


def tool_versions(cb, e: dict) -> dict:
    """the first line each host tool prints for --version, from the build's PATH"""
    out = {}
    for t in sorted(cb.HOST_TOOLS):
        r = subprocess.run([t, '--version'], env=e, capture_output=True, text=True)
        out[t] = (r.stdout or r.stderr).strip().splitlines()[0] if r.returncode == 0 and (r.stdout or r.stderr).strip() else None
    return out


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
    toolchain = check_toolchain(cb)
    lacking = [t for t in cb.HOST_TOOLS if not shutil.which(t, path=cb.build_env()['PATH'])]
    if lacking:
        raise Refused('host tools missing: %s (Ubuntu: apt install %s)' % (' '.join(lacking), ' '.join(cb.HOST_TOOLS[t] for t in lacking)))
    roots = build_roots(cb, out)
    maps = prefix_maps(roots)
    (out / 'build').mkdir()
    launcher = out / 'build' / 'o2-launch'
    write_launcher(launcher, list(O2_FLAGS) + maps)
    link_launcher = out / 'build' / 'link-launch'
    write_link_launcher(link_launcher, os.path.realpath(out) + '/')
    e = cb.build_env()
    # prefix_roots: the folders the maps name, for record's scan; build.json stays on this machine (no record copies it)
    logs, rec = out / 'build' / 'logs', {'jobs': jobs, 'flags': list(O2_FLAGS), 'steps': [], 'toolchain': toolchain,
                                         'host_tools': tool_versions(cb, e), 'prefix_roots': roots,
                                         'prefix_map': sorted(set(PREFIX_PLACEHOLDERS.values()))}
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
        step('configure-' + which, configure_argv(cb, out / 'src' / which, b, launcher, link_launcher, maps))
        if which == 'canon':  # libsystem_pthread first: the TPIDRRO table pins its bytes (PTHREAD_ROW)
            step('build-canon-pthread', [*NINJA, '-C', str(b), '-j%d' % jobs, 'system_pthread'])
            rec['pins'] = {'libsystem_pthread.dylib': pin_pthread(out / 'src' / 'canon' / TPIDRRO_TABLE, b / PTHREAD)}
        step('build-' + which, [*NINJA, '-C', str(b), '-j%d' % jobs] + list(targets))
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
    rec.update(artifacts=built, link_root={'libSystem_sha256': sha(libsystem)})
    (out / 'build.json').write_text(json.dumps(rec, indent=1, sort_keys=True) + '\n')
    return rec


# ---- record ---------------------------------------------------------------------------------------------------------
# the source offer the kit carries (make_kit412 reads it from the core folder as stack/SOURCE-OFFER.json): the committed offer's
# fixed text with this core's Darling head and series. A build from this tree packs no source tarball (the tree is its
# source), so the offer names none; the release train's canary core.sh writes the seal core's own, with the tarball it packs.
OFFER = 'SOURCE-OFFER.json'
LEGAL_OFFER = REPO / 'canon/stack/legal/SOURCE-OFFER.json'
TARBALL_FIELDS = ('tarball', 'sha256', 'bytes')
RECORDS = ('core.json', core_record.RECEIPT, 'core-public.json', OFFER)
# what a public kit's launch needs from its core (run.py: the shared cache, framestep's time page)
REQUIRED_CAPABILITIES = ('tpidrro-shared-cache', 'live-time-page')
# compose.json's account of where the series was read (the commit, whether it is the release's pinned files, how it was
# chosen, what was applied) and of the other inputs it checked, copied into core.json's darling_tree by name; seal.py's
# recipe shows the series fields. core-public.json carries the whole of compose.json but the source folder's path.
SERIES_FIELDS = ('series_at', 'release_series', 'series_release', 'series_source', 'series_digest', 'series_record_sha256',
                 'series_private_commit', 'series_files', 'export_commit')
CHECKED_FIELDS = ('source', 'input_pins')


def portable(path: Path, out: Path, link_root: Path) -> str:
    """PATH as a record names it: relative to the core folder OUT, or below <LINK_ROOT>; any other path is refused"""
    for root, token in ((out, ''), (link_root, '<LINK_ROOT>')):
        if path == root or root in path.parents:
            rel = path.relative_to(root).as_posix()
            return '/'.join(p for p in (token, '' if rel == '.' else rel) if p) or '.'
    raise Refused(f'{path} is neither in {out} nor in the link runtime')


def source_offer(out: Path, darling: dict, base: Path = LEGAL_OFFER) -> dict:
    """OUT/SOURCE-OFFER.json: BASE's fields but the tarball's (TARBALL_FIELDS), with DARLING's head and the count of its
    series commits. -> the offer"""
    offer = {k: v for k, v in json.loads(base.read_text()).items() if k not in TARBALL_FIELDS}
    offer.update(darling_head=darling['head'], series=f'{len(darling["series"])} patches in {SERIES_REL}')
    (out / OFFER).write_text(json.dumps(offer, indent=1) + '\n')
    return offer


def record(out: Path, link_root: Path, native_build: Path, inputs: Path = WQ_INPUTS) -> dict:
    """OUT/core.json, OUT/fastloop-build-receipt.json and OUT/core-public.json for the core compose and build made in OUT,
    written by core_record.write after its gates pass on OUT/artifacts, then OUT/SOURCE-OFFER.json (source_offer).
    NATIVE_BUILD: the native-build folder the guest probes compile with. -> core.json's record"""
    have = [n for n in RECORDS if (out / n).exists()]
    if have:
        raise Refused(f'{out} already has {", ".join(have)}: a record is written once, by the gates of its own run')
    try:
        composed = json.loads((out / 'compose.json').read_text())
        built = json.loads((out / 'build.json').read_text())
    except OSError as e:
        raise Refused(f'{out} has no compose.json and build.json ({e.strerror}): run compose and build first') from None
    link_root = link_root.resolve(strict=True)
    lane = json.loads(HELLO_LOCK.read_text())['compiler']
    missing = [lane[k] for k in ('clang', 'ld', 'sdk') if not (native_build / lane[k]).exists()]
    if missing:
        raise Refused(f'{native_build} is not a native-build folder: it has no {", ".join(missing)} (the guest probes compile '
                      'with them)')
    libsystem = link_root / 'usr/lib/libSystem.B.dylib'
    if not libsystem.is_file() or sha(libsystem) != built['link_root']['libSystem_sha256']:
        raise Refused(f'{link_root} is not the runtime the build linked against (its libSystem.B.dylib differs)')
    series = out / 'series'
    if git('rev-parse', 'HEAD^{tree}', cwd=series) != composed['head_tree']:
        raise Refused(f'{series} is not at the composed series head {composed["head_tree"]}')
    tree = out / 'src' / 'canon'
    caps = core_record.capabilities(tree)
    lacking = [c for c in REQUIRED_CAPABILITIES if c not in caps]
    if lacking:
        raise Refused(f'the composed tree gives no {", ".join(lacking)}: a kit with this core would not launch')
    art = out / 'artifacts'
    arts = {}
    for name, (_, rel) in ARTIFACTS.items():
        if not (art / name).is_file() or sha(art / name) != built['artifacts'][name]['sha256']:
            raise Refused(f'{art / name} is missing or not the file build made')
        arts[rel] = core_record.artifact(art / name, portable(art / name, out, link_root))
    # the leak gate: no shipped artifact names a build machine's folder (the prefix maps build wrote into every compile)
    roots = built.get('prefix_roots')
    if not isinstance(roots, dict) or set(roots) != set(PREFIX_PLACEHOLDERS):
        raise Refused(f'{out / "build.json"} names no prefix-mapped folders: build again with this core_public.py')
    leaked = [f'{name} names {", ".join(what)}' for name in ARTIFACTS if (what := leaks(art / name, roots))]
    if leaked:
        raise Refused('a build path survives in the artifacts (the prefix maps missed it): ' + '; '.join(leaked))
    check_rows(art)
    darling = {'fork': composed['fork'], 'base_tree': composed['base_tree'], 'replayed_base': composed['replayed_base'],
               'series_head_tree': composed['head_tree'],
               # where the series was read, by name as compose recorded it
               **{k: composed[k] for k in SERIES_FIELDS + CHECKED_FIELDS if k in composed},
               **core_record.darling_tree(series, git('rev-list', '--max-parents=0', 'HEAD', cwd=series))}
    core = {'name': 'frostline-canon3', 'build': {'route': 'public', 'label': 'core-public', 'artifacts': arts},
            # a tree seal and a launch compare this with the kit's arm-workqueue/inputs.json: this tree's, read now
            'inputs': json.loads(inputs.read_text()), 'darling_tree': darling}
    receipt = {'name': 'frostline-canon3', 'route': 'public', 'darling_tree': darling, 'pins': built.get('pins', {}),
               'flags': built['flags'], 'prefix_map': built['prefix_map'], 'toolchain': built['toolchain'],
               'host_tools': built['host_tools'],
               'policy': 'core_public.py: every artifact built from the composed series (dyld from the replayed base)'}
    public = {'kind': 'frostline-core-public', **{k: darling[k] for k in (
                  'fork', 'base_tree', 'replayed_base', 'series_head_tree', *SERIES_FIELDS) if k in darling},
              'pins': built.get('pins', {}), 'flags': built['flags'], 'prefix_map': built['prefix_map'], 'jobs': built['jobs'],
              'toolchain': built['toolchain'], 'host_tools': built['host_tools'],
              'compose': {k: v for k, v in composed.items() if k != 'private_source'},
              'artifacts': {n: {'from': a['from'], 'sha256': a['sha256'], 'size': a['size']}
                            for n, a in built['artifacts'].items()}}
    system_link = core_record.system_link_inputs(out / 'build' / 'canon' / PLATFORM, libsystem,
                                                 lambda p: portable(Path(p), out, link_root))
    try:
        written = core_record.write(out, core, receipt, tree, link_root, out / 'gates', native_build=native_build,
                                    system_link=system_link, bind={'core-public.json': public})
    except core_record.GateFailed as e:
        raise Refused(f'{e}: no record written') from None
    source_offer(out, darling)
    return written


# ---- parity --------------------------------------------------------------------------------------------------------
def tool(name: str) -> str:
    import core_build as cb
    return os.path.join(cb.toolchain_dir(), 'usr', 'bin', name)


def run(*a: str) -> str:
    return subprocess.run(a, capture_output=True, text=True, errors='replace').stdout


def exports(p: Path, nm: str | None = None) -> list[str]:
    """P's defined external symbols (NM: an llvm-nm, by default the toolchain's)"""
    return sorted({l.split()[-1] for l in run(nm or tool('llvm-nm'), '--extern-only', '--defined-only', str(p)).splitlines()
                   if l.strip()})


def imports(p: Path, nm: str | None = None) -> list[str]:
    """P's undefined symbols: what it binds from other images (route_drift.py)"""
    return sorted({l.split()[-1] for l in run(nm or tool('llvm-nm'), '--undefined-only', str(p)).splitlines() if l.strip()})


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
    pins = json.loads((out / 'build.json').read_text()).get('pins', {})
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
    p.add_argument('--release', required=True, help='the release the export is cut for (export.py --version), such as 4.38.37')
    p.add_argument('--private-commit', required=True, help='the commit the export was cut from, in the private repository')
    p = sub.add_parser('compose')
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--fork', type=Path, help="the fork clone (default: the core build's work folder's fork/)")
    p.add_argument('--source', type=Path, required=True, help="core_build.py's source tree (PRIVATE/src/darling-L)")
    p.add_argument('--series-at', help='the commit whose series and core.json to read (default: the checkout, as series-at.json pins it)')
    p = sub.add_parser('build')
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--link-root', type=Path, required=True)
    p.add_argument('--jobs', type=int, default=os.cpu_count() or 2)
    p = sub.add_parser('record')
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--link-root', type=Path, required=True, help='the RuntimeRoot build linked against (the guest probes run on it)')
    p.add_argument('--native-build', type=Path, required=True,
                   help="the native-build folder: the Swift 6.3.3 clang, cctools ld and iPhoneSimulator SDK the guest probes "
                        "compile with (runtime/arm-hello/hello.lock.json's compiler paths, under it)")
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
        if a.cmd == 'record':
            r = record(a.out.resolve(), a.link_root, a.native_build.resolve())
            print(json.dumps({'passed': r['passed'], 'capabilities': r['capabilities'],
                              'diagnostic_receipt': r['diagnostic_receipt'], 'core_public': r['core_public']}))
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
