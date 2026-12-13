#!/usr/bin/env python3
"""Build canon's Darling core from public inputs (BOOTSTRAP-public.md section 2 step 4; DESIGN-bootstrap-core layer 3).

  core_public.py series [--series-at REF]                print the series order, every file pinned to its place
  core_public.py compose --out D [--fork F] [--series-at REF]
                                                         D/replay (base_replay), D/series (git), D/src/{base,canon}
  core_public.py build --out D --link-root R [--jobs N]  two CMake builds, the link-root relink, D/artifacts, D/core-public.json
  core_public.py parity --out D --core K                 D/parity.json: each artifact against the sealed core's in K/artifacts,
                                                         refused unless K's kit was sealed from the series' commit

Inputs are the fork clone (runtime/arm-bootstrap/inputs.lock.json "darling"; base_replay.py fetch --all makes one; --fork or the work folder's fork/), this tree
and the private toolchain and host packages core_build.py fetches (its toolchain and deps steps, ARM_BOOTSTRAP_PRIVATE).

The series: canon/stack/core.json's darling_tree.series names the seed in the order it was applied (MEASURED 12-12: on the
replayed base it gives darling_tree.tree, 1e0c6814). Every series file the seed does not name follows in name order, as the
release build applies its added patches (LC_ALL=C), except the ones the 4.38 train superseded (SUPERSEDED). The series and
core.json are read at one commit (--series-at; default: the sealed release's, canary/SEALED.json "main"), not from this
checkout, so the core matches the kit it goes into: main's series runs ahead of every sealed kit (MEASURED 12-12: a core with
D314, re-landed after alpha-4.38.36, refused every app on that kit: frostline-ptracer-refused reason=not-the-checked-server).
BUILD_ONLY files are laid over a series that lacks them: they change only the public CMake build, never a lab-built byte.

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
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
SERIES = HERE / 'series'
CORE_JSON = REPO / 'canon/stack/core.json'
SEALED_JSON = REPO / 'canon/valtools/release-driver/canary/SEALED.json'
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


# series files the seed does not name that the 4.38 train replaced: they stay in the folder (the 4.37.3 point release
# shipped them) but are not applied. MEASURED 12-12: without them the order above gives alpha-4.38.36's Darling tree.
SUPERSEDED = {
    '0208-D228-kqchan-copyout-takes-its-own-read-reply.patch':
        "canon 4.37.3's D228, on a tree without D224-D227 (darling_series.py); 0214-D228-...-438 is the same fix on the 4.38 "
        'train',
}


# series files the public build needs that a sealed release's series may lack. Each changes only the CMake build, which the lab's
# build_canon3.py never reads, so the lab-built core is the same with or without it. Laid over a --series-at commit that lacks it;
# a commit that has it makes the rule stale, and a stale rule is refused (it goes once every sealed release carries the file).
BUILD_ONLY = {
    '0324-D345-the-emulation-cmake-build-compiles-psynch-inproc.patch':
        "G5/G6: the emulation CMake build compiles psynch_inproc.c and process.hpp's include; ships in the next seal's tree",
}


def sealed_release(sealed_json: Path = SEALED_JSON) -> dict:
    """canary/SEALED.json: the release the canary labs are sealed on and the main commit it was built from"""
    rec = json.loads(sealed_json.read_text())
    if not re.fullmatch(r'[0-9a-f]{40}', str(rec.get('main'))) or not rec.get('release'):
        raise Refused(f'{sealed_json} names no release and full main commit')
    return rec


def series_at(ref: str, dest: Path, repo: Path = REPO, series: Path = SERIES,
              build_only: dict[str, str] = BUILD_ONLY) -> dict:
    """dest/canon/darling/series and dest/canon/stack/core.json as commit REF has them (git archive), with each BUILD_ONLY
    file REF lacks copied from this checkout's series. -> {commit, series, core_json, build_only}"""
    try:
        commit = git('rev-parse', '--verify', '--quiet', ref + '^{commit}', cwd=repo)
    except Refused:
        raise Refused(f'--series-at {ref} is not a commit in {repo}') from None
    dest.mkdir(parents=True)
    tar = subprocess.run(('git', 'archive', '--format=tar', commit, '--', 'canon/darling/series', 'canon/stack/core.json'),
                         cwd=repo, env=env(), capture_output=True)
    if tar.returncode:
        raise Refused(f'git archive {commit[:12]}: {tar.stderr.decode(errors="replace").strip()[:500]}')
    subprocess.run(('tar', '-x', '-C', str(dest)), input=tar.stdout, check=True)
    at = dest / 'canon/darling/series'
    stale = sorted(n for n in build_only if (at / n).exists())
    if stale:
        raise Refused(f'{ref} ({commit[:12]}) already has build-only series file(s) {", ".join(stale)}: drop them from BUILD_ONLY')
    for n in sorted(build_only):
        if not (series / n).is_file():
            raise Refused(f'build-only series file {n} is not in {series}')
        shutil.copy2(series / n, at / n)
    return {'commit': commit, 'series': at, 'core_json': dest / 'canon/stack/core.json', 'build_only': sorted(build_only)}


def series_order(core_json: Path = CORE_JSON, series: Path = SERIES,
                 superseded: dict[str, str] = SUPERSEDED) -> tuple[list[Path], list[Path]]:
    """(seed, added): the files core.json's darling_tree.series names, in its order, then every other file, in name order.

    A file's name is NNNN-<slug of "ID: title">, cut short by format-patch for a long title: an entry takes the file whose
    slug is its own, else the one file whose slug its own starts with. An entry with no file, or with two, is refused."""
    entries = json.loads(core_json.read_text())['darling_tree']['series']
    files = sorted(series.glob('*.patch'), key=lambda p: p.name.encode())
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


def apply_series(gate: Path, repo: Path, core_json: Path = CORE_JSON, series: Path = SERIES,
                 superseded: dict[str, str] = SUPERSEDED) -> dict:
    """repo: a copy of the replayed base's gate, committed, with the series applied (git am, one commit per file)."""
    if repo.exists():
        raise Refused(f'{repo} exists: compose writes a new folder')
    seed, added = series_order(core_json, series, superseded)
    shutil.copytree(gate, repo, symlinks=True)
    git('commit', '-q', '-m', 'base', cwd=repo)
    base = git('rev-parse', 'HEAD^{tree}', cwd=repo)
    seed_tree = None
    for n, f in enumerate(seed + added, 1):
        # a series file's header may carry a preamble before its From line (the release build drops it the same way)
        text = f.read_bytes()
        at = re.search(rb'^From [0-9a-f]{40} Mon Sep 17', text, re.M)
        try:
            git('am', '-q', '--keep-cr', '--committer-date-is-author-date', cwd=repo, data=text[at.start():] if at else text)
        except Refused as e:
            subprocess.run(('git', 'am', '--abort'), cwd=repo, env=env(), capture_output=True)
            raise Refused(f'series file {n}/{len(seed) + len(added)} {f.name} does not apply: {e}') from None
        if n == len(seed):
            seed_tree = git('rev-parse', 'HEAD^{tree}', cwd=repo)
    return {'base_tree': base, 'seed': len(seed), 'seed_tree': seed_tree, 'added': [f.name for f in added],
            'head_tree': git('rev-parse', 'HEAD^{tree}', cwd=repo)}


def overlay(src: Path, dest: Path, delete: bool) -> None:
    """Lay src over dest (rsync semantics, .git kept out); delete removes what src does not have."""
    dest.mkdir(parents=True, exist_ok=True)
    cmd = ['rsync', '-a', '--exclude=.git'] + (['--delete'] if delete else []) + [str(src) + '/', str(dest) + '/']
    subprocess.run(cmd, check=True)


def compose(out: Path, fork: Path, private_source: Path, ref: str) -> dict:
    """D/replay, D/series and D/src/{base,canon}, the series as commit REF has it (series_at). private_source is core_build.py's
    checkout of the fork at its pin with the core build's submodules (core_build.py nested, then source --label L, unpatched)."""
    if out.exists():
        raise Refused(f'{out} exists: compose writes a new folder')
    if not (private_source / 'src/external/xnu').is_dir():
        raise Refused(f'{private_source} is not a core_build.py source tree (core_build.py nested; source --label L)')
    out.mkdir(parents=True)
    at = series_at(ref, out / 'series-at')
    tree = base_replay.replay(fork, out / 'replay')
    got = base_replay.gate(out / 'replay')
    want = json.loads(base_replay.BASE.read_text())['canon_darling_base_tree']
    if got != want:
        raise Refused(f'the replayed base is tree {got}, not canon base {want}')
    rec = apply_series(out / 'replay' / 'gate', out / 'series', at['core_json'], at['series'])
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
               build_only=at['build_only'])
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
               build_only=compose_rec['build_only'],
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


def kit_matches(out: Path, core: Path, sealed_json: Path = SEALED_JSON) -> str:
    """refused unless the kit whose core folder is CORE was sealed from the commit this core's series was read at (compose.json
    series_at): the kit names only its release (stack/KIT-VERSION.json), and canary/SEALED.json maps that release to its main
    commit. -> the kit's release"""
    try:
        release = json.loads((core.parent / 'stack/KIT-VERSION.json').read_text())['release']
    except (OSError, ValueError, KeyError) as e:
        raise Refused(f'{core.parent} has no stack/KIT-VERSION.json release ({e}): --core is an installed kit\'s core folder') from None
    at = json.loads((out / 'compose.json').read_text()).get('series_at')
    sealed = sealed_release(sealed_json)
    if release != 'canon' + sealed['release']:
        raise Refused(f'the kit at {core.parent} is {release}; {sealed_json.name} names {sealed["release"]} ({sealed["main"][:12]}), '
                      f'so the commit {release} was sealed from is unknown; this core\'s series is at {str(at)[:12]}')
    if at != sealed['main']:
        raise Refused(f'the kit at {core.parent} is {release}, sealed from {sealed["main"][:12]}; this core\'s series is at '
                      f'{str(at)[:12]}: compose again with --series-at {sealed["main"][:12]}')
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
    p.add_argument('--series-at', help='the commit whose series and core.json to read (default: SEALED.json main)')
    p = sub.add_parser('compose')
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--fork', type=Path, help="the fork clone (default: the core build's work folder's fork/)")
    p.add_argument('--source', type=Path, required=True, help="core_build.py's source tree (PRIVATE/src/darling-L)")
    p.add_argument('--series-at', help='the commit whose series and core.json to read (default: SEALED.json main)')
    p = sub.add_parser('build')
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--link-root', type=Path, required=True)
    p.add_argument('--jobs', type=int, default=os.cpu_count() or 2)
    p = sub.add_parser('parity')
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--core', type=Path, required=True)
    a = ap.parse_args(argv)
    try:
        ref = (a.series_at or sealed_release()['main']) if a.cmd in ('series', 'compose') else None
        if a.cmd == 'series':
            with tempfile.TemporaryDirectory(prefix='core-public-series-') as d:
                at = series_at(ref, Path(d) / 'at')
                seed, added = series_order(at['core_json'], at['series'])
            print('series at', at['commit'], 'build-only', ' '.join(at['build_only']) or '-')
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
