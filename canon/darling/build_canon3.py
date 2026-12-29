#!/usr/bin/env python3
"""frostline-canon3 core builder: the lab route of canon's Darling core.

  build_canon3.py <owner-dir> <native-build>

Builds all seven core artifacts (core_public.ARTIFACTS) from the series, as core_public.py does, with the fastloop o2 build
plan's command lines (its compile and link argv) in place of CMake:
  * the series is composed by core_public.apply_series on the lab Darling tree's `base` commit, whose tree must be base.json's
    canon base tree (the tree core_public composes on): core_public.series_order's files (the seed in canon/stack/core.json's
    order, then the rest in name order, the files superseded.json names left out), each read once and hashed as read. The
    composed tree is <owner>/build/series; core.json's darling_tree.series_digest names those bytes.
  * two source roots mirror the h84 source tree the plan compiled (directories as directories, h84's relative links kept,
    every other file a link to h84's): 'canon' with the composed tree's xnu, darlingserver and libkqueue in place of h84's and
    its other files (src/startup, libpthread) laid over h84's; 'base' with the base tree's three subtrees and nothing else,
    for what core_public builds from the replayed base: nothing since D457, dyld is canon's too. Every h84 and o2-source path in every compile and link
    argument is rewritten into the side's mirror, so a header reached through the SDK and include farms (relative links into
    xnu) is the composed tree's, never o2's or h84's (#2240, D253, D311).
  * every compile unit of every link the seven artifacts need (their objects, the static archives they embed, the firstpass
    stubs they link against) is compiled again into <owner>/build/<side>, and every one of those links is run again there.
    No object, archive or library of o2's build directory is linked, and a unit's whole include closure is the side's own,
    so a header-only change recompiles every unit that includes it (all of them are compiled).
  * the darlingserver RPC wrappers are generated from each side's generator; o2's generated copies, its source-generated
    rpc.c, h84's generated rpc headers and o2's server overlay are never read.
  * a source a changed CMakeLists.txt adds (D01's work_interval_ctl.c, D345's psynch_inproc.c) has no plan unit: it is
    compiled with the args of a unit of the same CMake target and linked right after that unit's object.
  * libsystem_pthread is built first; the TPIDRRO table's pthread row (core_public.pin_pthread, D65) is rewritten from it
    before libsystem_kernel and its firstpass compile the table; libsystem_kernel is relinked against libsystem_platform
    built here and the simulator runtime's libSystem.B (core_public.relink_command).
Guards (each refuses the build): an argument that still names o2's source, generated or overlay folders or an h84 source
path, or links an o2 build output; a compiled unit whose dependency file names a file the series owns read from h84 or o2;
a changed C source no compiled unit compiles or includes; a series change to a MIG .defs file or to rtsig.c (their outputs are
h84's generated files); a changed CMakeLists.txt line other than an added source.

<native-build> is the lab's native-build folder: the guest probes compile with its clang, ld and SDK
(runtime/arm-hello/hello.lock.json's compiler paths, under it).
"""
from __future__ import annotations

import concurrent.futures
import difflib
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import core_public as cp  # noqa: E402
import core_record  # noqa: E402

RUN = Path('/run/ios-linux-lab-1000')
LAB_TREE = Path(os.environ.get('CANON3_TREE', str(RUN / 'frostline-canon3/darling')))
H84 = RUN / 'arm-workqueue/src/darling-wq-h84'
H84BUILD = RUN / 'arm-workqueue/build/wq-h84'
BASE = RUN / 'fastloop-speed/o2'
O2SRC = BASE / 'source'
B = BASE / 'build'
GATED = cp.CANON_SUBTREES
KERNEL = cp.KERNEL
SERVER = 'src/external/darlingserver/'
PTHREAD = cp.PTHREAD
# an artifact core_public builds in its 'base' build is built on the base side (none since D457); the rest on the canon side
SIDE_OF = {name: 'base' if which == 'base' else 'canon' for name, (which, _) in cp.ARTIFACTS.items()}
# o2's own folders and h84's generated RPC headers: rewritten to this build's, never read
RPC_GEN = 'src/external/darlingserver/scripts/generate-rpc-wrappers.py'
O2_ONLY = (BASE / 'source', BASE / 'generated', BASE / 'source-generated', BASE / 'server-overlay', BASE / 'getattr-include')
SERVER_OVERLAY = '-I' + str(BASE / 'server-overlay')
# outputs of generators this build does not run (h84's build ran them): the series may not change their inputs
GENERATOR_INPUTS = re.compile(r'(\.defs$|^src/startup/rtsig\.c$)')
# a CMakeLists.txt line the series may add: one source file name
SOURCE_LINE = re.compile(r'^\s*([\w./+-]+\.(c|cpp|S|m))\s*$')


class Refused(Exception):
    pass


sha = core_record.sha


# ---- the series ---------------------------------------------------------------------------------------------------------
def compose(lab_tree: Path, work: Path, series: Path = cp.SERIES, core_json: Path = cp.CORE_JSON,
            superseded: Path = cp.SUPERSEDED_JSON, base_json: Path = HERE / 'base.json') -> dict:
    """WORK/gate: the lab tree's `base` commit, which must be base.json's canon base tree; WORK/series: the series applied on
    it by core_public.apply_series (core_public.series_order: no other order is ever used) -> apply_series's record"""
    gate = work / 'gate'
    gate.mkdir(parents=True)
    tar = subprocess.run(['git', 'archive', 'base'], cwd=lab_tree, env=cp.env(), capture_output=True, check=True).stdout
    subprocess.run(['tar', '-x', '-C', str(gate)], input=tar, check=True)
    cp.git('init', '-q', cwd=gate)
    cp.git('config', 'core.autocrlf', 'false', cwd=gate)
    cp.git('add', '-A', '-f', cwd=gate)
    want = json.loads(base_json.read_text())['canon_darling_base_tree']
    got = cp.git('write-tree', cwd=gate)
    if got != want:
        raise Refused(f'the lab tree\'s base is tree {got}, not canon base {want} (base.json)')
    pinned = {f'{cp.SERIES_REL}/{n}': hashlib.sha256(cp.read_regular(series / n)).hexdigest() for n in cp.series_entries(series)}
    return cp.apply_series(gate, work / 'series', core_json, series, cp.superseded_of(superseded), pinned)


def tree_files(repo: Path) -> set[str]:
    return set(cp.git('ls-files', '-z', cwd=repo).split('\0')) - {''}


def changed_files(series: Path, base_commit: str) -> set[str]:
    """the composed tree's paths that differ from the base (gated subtrees) or from h84 (the rest, laid over h84)"""
    gated = set(cp.git('diff', '--name-only', '-z', base_commit, 'HEAD', cwd=series).split('\0')) - {''}
    have = tree_files(series)
    out = {f for f in gated if f.startswith(tuple(g + '/' for g in GATED)) and f in have}
    for f in have:
        if f.startswith(tuple(g + '/' for g in GATED)) or f == '.gitattributes':
            continue
        mine, theirs = series / f, H84 / f
        if mine.is_symlink() or theirs.is_symlink():
            if not (mine.is_symlink() and theirs.is_symlink() and os.readlink(mine) == os.readlink(theirs)):
                out.add(f)
        elif not theirs.is_file() or theirs.read_bytes() != mine.read_bytes():
            out.add(f)
    return out


def check_generators(changed: set[str]) -> None:
    bad = sorted(f for f in changed if GENERATOR_INPUTS.search(f))
    if bad:
        raise Refused('the series changes inputs of generated files this build takes from h84\'s build (MIG .defs, rtsig): '
                      + ', '.join(bad[:5]))


def added_sources(old: str, new: str, where: str) -> list[str]:
    """the source files a CMakeLists.txt change adds (paths relative to its folder); any other change is refused"""
    out = []
    for line in difflib.ndiff(old.splitlines(), new.splitlines()):
        if line[:2] not in ('+ ', '- '):
            continue
        m = SOURCE_LINE.match(line[2:])
        if line[0] == '-' and line[2:].strip() or line[0] == '+' and line[2:].strip() and not m:
            raise Refused(f'{where}: the series changes it beyond an added source ({line.strip()[:120]}): the plan cannot '
                          'follow that change')
        if m:
            out.append(m.group(1))
    return out


def new_sources(series: Path, base_commit: str, changed: set[str]) -> list[tuple[str, str]]:
    """[(CMakeLists.txt folder, tree path)] of the sources the series' CMakeLists.txt changes add"""
    out = []
    for f in sorted(changed):
        if os.path.basename(f) != 'CMakeLists.txt':
            continue
        if f.startswith(tuple(g + '/' for g in GATED)):
            r = subprocess.run(['git', 'show', f'{base_commit}:{f}'], cwd=series, env=cp.env(), capture_output=True, text=True)
            old = r.stdout if r.returncode == 0 else ''
        else:
            old = (H84 / f).read_text(errors='replace') if (H84 / f).is_file() else ''
        for s in added_sources(old, (series / f).read_text(errors='replace'), f):
            out.append((os.path.dirname(f), os.path.normpath(os.path.join(os.path.dirname(f), s))))
    return out


# ---- the source mirrors ----------------------------------------------------------------------------------------------
def mirror(src: Path, dest: Path, gated_from: Path, overlay: dict[str, Path]) -> int:
    """DEST: SRC's layout with each GATED subtree GATED_FROM's instead (its folders made, its files linked), each OVERLAY path
    (tree path -> file) its file, every relative link copied as it is (so it resolves inside DEST, never in SRC: a `..` from a
    gated folder stays in DEST too) and every other file a link to SRC's. A folder of SRC with no link, gated subtree or
    overlay file below it is one link to SRC's -> links made"""
    expand = {''}

    def up(rel: str) -> None:
        while rel and rel not in expand:
            expand.add(rel)
            rel = os.path.dirname(rel)

    for g in GATED:
        up(os.path.dirname(g))
    for rel in overlay:
        up(os.path.dirname(rel))
    for top, dirs, files in os.walk(src):
        rel = os.path.relpath(top, src)
        rel = '' if rel == '.' else rel
        if rel in GATED:
            dirs[:] = []
            continue
        if any(os.path.islink(os.path.join(top, n)) for n in dirs + files):
            up(rel)
    made = 0
    def put(f: Path, d: Path) -> None:
        os.symlink(os.readlink(f) if f.is_symlink() else f, d)

    for rel in sorted(expand):
        if (dest / rel).is_symlink():
            raise Refused(f'{src / rel} is a link, and the series has files below it')
        (dest / rel).mkdir(parents=True, exist_ok=True)
        here = src / rel
        for name in sorted(os.listdir(here)) if here.is_dir() and not here.is_symlink() else ():
            child = os.path.join(rel, name) if rel else name
            p, d = here / name, dest / child
            if name == '.git' or d.exists() or d.is_symlink():
                continue
            if child in GATED:
                made += replicate(gated_from / child, d)
                continue
            elif child in overlay:
                put(overlay[child], d)
            elif p.is_symlink():
                os.symlink(os.readlink(p), d)
            elif p.is_dir() and child in expand:
                continue
            else:
                os.symlink(p, d)
            made += 1
    for g in GATED:
        if not (dest / g).exists():
            made += replicate(gated_from / g, dest / g)
    for rel, f in overlay.items():
        if not (dest / rel).is_symlink():
            (dest / rel).parent.mkdir(parents=True, exist_ok=True)
            put(f, dest / rel)
            made += 1
    return made


def base_copies(series: Path, paths: set[str], dest: Path) -> dict[str, Path]:
    """DEST: the base side's copy of each of PATHS, the files the series owns outside the gated subtrees. The gate tree holds
    none of them, so each one's base is the bytes the series first added it with: D50 and D59 import o2's pthread.c and h84's
    mldr sources unchanged (byte for byte h84's), and a file a later patch adds is that patch's first version. dyld's units
    read these, as core_public.py's base side reads the replayed base's src/startup and libpthread -> {path: file}"""
    first: dict[str, str] = {}
    commit = ''
    for line in cp.git('-c', 'core.quotepath=off', 'log', '--reverse', '--diff-filter=A', '--name-only', '--format=@%H',
                       cwd=series).splitlines():
        if line.startswith('@'):
            commit = line[1:]
        elif line and line in paths:
            first.setdefault(line, commit)
    missing = sorted(paths - set(first))
    if missing:
        raise Refused(f'the series owns files no commit of it adds: {missing[:5]}')
    dest.mkdir(parents=True, exist_ok=True)
    by_commit: dict[str, list[str]] = {}
    for f, c in first.items():
        by_commit.setdefault(c, []).append(f)
    for c, files in sorted(by_commit.items()):
        tar = subprocess.run(['git', 'archive', c, '--'] + [':(literal)' + f for f in sorted(files)], cwd=series, env=cp.env(),
                             capture_output=True, check=True).stdout
        subprocess.run(['tar', '-x', '-C', str(dest)], input=tar, check=True)
    return {f: dest / f for f in sorted(first)}


def mirror_sides(series: Path, sides: dict, overlay: dict[str, Path], root: Path) -> None:
    """both sides' source mirrors: each takes every path the series owns from its own tree, never h84's copy. canon: the
    gated subtrees and OVERLAY (the composed tree's other files); base: the gated subtrees from the gate tree, the rest
    of OVERLAY's paths as the series first added them (base_copies)"""
    mirror(H84, sides['canon'].mirror, sides['canon'].tree, overlay)
    mirror(H84, sides['base'].mirror, sides['base'].tree, base_copies(series, set(overlay), root / 'base-owned'))


def replicate(src: Path, dest: Path) -> int:
    """DEST: SRC's folders made, its files linked, its links copied -> links made"""
    made = 0
    for top, dirs, files in os.walk(src):
        rel = os.path.relpath(top, src)
        (dest / rel).mkdir(parents=True, exist_ok=True)
        for name in dirs + files:
            p, d = Path(top) / name, dest / rel / name
            if name == '.git' and rel == '.':
                continue
            if p.is_symlink():
                os.symlink(os.readlink(p), d)
            elif p.is_dir():
                continue
            else:
                os.symlink(p, d)
            made += 1
    return made


class Side:
    """one of the two builds: its folder (outputs at the plan's relative paths), its source mirror, its generated RPC files"""

    def __init__(self, name: str, root: Path, tree: Path) -> None:
        self.name, self.dir, self.tree = name, root / name, tree
        self.mirror, self.gen, self.getattr = root / ('src-' + name), root / ('gen-' + name), root / ('getattr-' + name)
        self.swaps = [(str(BASE / 'source-generated' / SERVER / 'src/rpc.c'), str(self.gen / 'src/rpc.c')),
                      (str(BASE / 'generated'), str(self.gen)),
                      (str(H84BUILD / SERVER / 'include'), str(self.gen / 'include')),
                      (str(H84BUILD / SERVER / 'internal-include'), str(self.gen / 'internal-include')),
                      (str(H84BUILD / SERVER / 'src/rpc.c'), str(self.gen / 'src/rpc.c')),
                      (str(BASE / 'getattr-include'), str(self.getattr)),
                      (str(O2SRC), str(self.mirror)),
                      (str(H84), str(self.mirror))]

    def swap(self, arg: str) -> str:
        if str(O2SRC) + '/' in arg:
            rel = arg.split(str(O2SRC) + '/', 1)[1]
            if not rel.startswith(tuple(g + '/' for g in GATED)):
                raise Refused(f'an o2 source override outside the canon subtrees: {arg}')
        for old, new in self.swaps:
            arg = re.sub(re.escape(old) + r'(?=$|[/:,"\s])', new.replace('\\', r'\\'), arg)
        return arg

    def prepare(self) -> None:
        """the generated RPC files from this side's generator, and the getattr overlay (o2's names this side's emulation
        headers)"""
        subprocess.run([sys.executable, str(self.tree / RPC_GEN), str(self.gen / 'include/darlingserver/rpc.h'),
                        str(self.gen / 'internal-include/darlingserver/rpc.internal.h'), str(self.gen / 'src/rpc.c'),
                        '"../include/darlingserver/rpc.h"'], check=True)
        (self.getattr / 'darling').mkdir(parents=True)
        os.symlink(self.tree / KERNEL.rsplit('/', 1)[0] / 'emulation/include', self.getattr / 'darling/emulation')


def foreign(argv: list[str], link: bool = False) -> list[str]:
    """the arguments that would still read o2's or h84's sources or o2's build outputs"""
    bad = [a for a in argv if any(str(p) + '/' in a or a.endswith(str(p)) for p in O2_ONLY + (H84,))]
    bad += [a for a in argv if any(str(H84BUILD / SERVER / d) in a for d in ('include', 'internal-include', 'src/rpc.c'))]
    bad += [a for a in argv if str(B) + '/' in a or a.endswith(str(B))]
    if link:   # a library or object of h84's build is linked only as a -dylib_file stand-in, never as an input
        bad += [a for a in argv if a.startswith(str(H84BUILD) + '/') and re.search(r'\.(a|o|dylib)$', a)]
    return bad


# ---- the plan ----------------------------------------------------------------------------------------------------------
class Plan:
    """o2's plan: {compile output: argv} and {link output: shell line}, outputs relative to its build folder B"""

    def __init__(self, plan: dict, b: Path = B, h84build: Path = H84BUILD) -> None:
        self.compiles, self.links, self.b, self.h84build = plan['compiles'], plan['links'], str(b), str(h84build)

    def ref(self, tok: str) -> str | None:
        """the plan output TOK names (relative to the build folder, absolute in it, or h84's build of the same output)"""
        for root in (self.b, self.h84build):
            if tok.startswith(root + '/'):
                tok = tok[len(root) + 1:]
                break
        return tok if tok in self.compiles or tok in self.links else None

    def rsp(self, tok: str) -> Path:
        p = tok[1:]
        return Path(p if p.startswith('/') else os.path.join(self.b, p))

    def words(self, target: str) -> list[str]:
        out = []
        for tok in shlex.split(self.links[target]):
            out += self.rsp(tok).read_text().split() if tok.startswith('@') else [tok]
        return out

    def closure(self, roots: list[str]) -> tuple[set[str], dict[str, list[str]]]:
        """(units, {link: the links it takes as inputs}) of every link ROOTS need: objects, archives and libraries named as
        inputs (a -dylib_file stand-in is not an input)"""
        units, deps, todo = set(), {}, list(roots)
        while todo:
            t = todo.pop()
            if t in deps:
                continue
            deps[t] = []
            for tok in self.words(t):
                if tok.startswith('-'):
                    continue
                r = self.ref(tok)
                if r in self.compiles:
                    units.add(r)
                elif r is not None and r != t:
                    deps[t].append(r)
                    todo.append(r)
        return units, deps


def order(deps: dict[str, list[str]]) -> list[str]:
    """the links, each after the links it takes as inputs"""
    out, state = [], {}

    def visit(t: str, path: tuple) -> None:
        if state.get(t) == 'done':
            return
        if state.get(t) == 'open':
            raise Refused('the plan\'s links take each other as inputs: ' + ' -> '.join(path + (t,)))
        state[t] = 'open'
        for d in sorted(set(deps[t])):
            visit(d, path + (t,))
        state[t] = 'done'
        out.append(t)

    for t in sorted(deps):
        visit(t, ())
    return out


def unit_argv(plan: Plan, out: str, side: Side) -> list[str]:
    """OUT's compile argv for SIDE: every path into the side's own folders, the output (and its dependency file) at the
    plan's relative path in the side's folder (the compile runs there); o2's server overlay dropped"""
    a = [x for x in plan.compiles[out] if x != SERVER_OVERLAY]
    a = [side.swap(x) for x in a]
    a[a.index('-o') + 1] = out
    if '-MF' in a:
        a[a.index('-MF') + 1] = out + '.d'
    if '-MT' in a:
        a[a.index('-MT') + 1] = out
    bad = foreign(a)
    if bad:
        raise Refused(f'{out} still reads {bad[:3]}')
    return a


def template_units(plan: Plan, units: set[str], side: Side, cmake_dir: str, new: str) -> list[tuple[str, str]]:
    """[(template unit, new unit output)]: for each CMake target among UNITS that compiles a source of CMAKE_DIR (its object
    folder: the unit's output less its source's path below CMAKE_DIR), the unit whose source is nearest NEW, and NEW's output
    in that folder"""
    by_dir: dict[str, list[tuple[str, str]]] = {}
    for out in sorted(units):
        a = plan.compiles[out]
        rel = os.path.relpath(side.swap(a[a.index('-c') + 1]), side.mirror)
        if not rel.startswith(cmake_dir + '/'):
            continue
        tail = os.path.relpath(rel, cmake_dir) + '.o'
        if out.endswith('/' + tail):
            by_dir.setdefault(out[:-len(tail)], []).append((out, rel))
    picks = []
    for objdir, members in sorted(by_dir.items()):
        near = min(members, key=lambda m: (os.path.dirname(m[1]) != os.path.dirname(new), m[1]))
        picks.append((near[0], objdir + os.path.relpath(new, cmake_dir) + '.o'))
    return picks


def link_line(plan: Plan, target: str, side: Side, built: set[str], after: dict[str, list[str]]) -> str:
    """TARGET's link line for SIDE, run in the side's folder: every plan output named relatively (built here, or a -dylib_file
    stand-in that stays inert unless loaded), new objects after their templates, response files rewritten beside it"""
    def tok(t: str) -> list[str]:
        if t.startswith('@'):
            lines = []
            for line in plan.rsp(t).read_text().splitlines():
                lines.append(' '.join(w for x in line.split() for w in tok(x)))
            rel = os.path.relpath(plan.rsp(t), plan.b) if str(plan.rsp(t)).startswith(plan.b + '/') else 'rsp/' + plan.rsp(t).name
            (side.dir / rel).parent.mkdir(parents=True, exist_ok=True)
            (side.dir / rel).write_text('\n'.join(lines) + '\n')
            return ['@' + rel]
        m = re.match(r'(-Wl,-dylib_file,[^:]+:)(.*)$', t)
        if m:
            r = plan.ref(m.group(2))
            return [m.group(1) + (r if r is not None else side.swap(m.group(2)))]
        r = plan.ref(t)
        if r is not None:
            if r not in built:
                raise Refused(f'{target} takes {r}, which this build did not make')
            return [r] + after.get(r, [])
        return [side.swap(t)]

    words = [w for t in shlex.split(plan.links[target]) for w in tok(t)]
    bad = foreign(words, link=True)
    if bad:
        raise Refused(f'{target} still links {bad[:3]}')
    return shlex.join(words).replace("'&&'", '&&').replace("':'", ':')


# ---- the build ---------------------------------------------------------------------------------------------------------
def compile_all(items: list[tuple[str, list[str]]], side: Side, logs: Path) -> None:
    def run(item: tuple[str, list[str]]) -> tuple[str, int]:
        out, a = item
        (side.dir / out).parent.mkdir(parents=True, exist_ok=True)
        with (logs / (side.name + '__' + out.replace('/', '__') + '.log')).open('w') as f:
            return out, subprocess.run(a, cwd=side.dir, stdout=f, stderr=f).returncode

    with concurrent.futures.ThreadPoolExecutor(max_workers=os.cpu_count() or 8) as pool:
        bad = [o for o, rc in pool.map(run, items) if rc]
    if bad:
        raise Refused(f'{len(bad)} {side.name} units failed, first {bad[:3]}: see {logs}')


def link(target: str, line: str, side: Side, logs: Path) -> None:
    (side.dir / target).parent.mkdir(parents=True, exist_ok=True)
    with (logs / ('link-' + side.name + '__' + target.replace('/', '__') + '.log')).open('w') as f:
        if subprocess.run(['/bin/bash', '-c', line], cwd=side.dir, stdout=f, stderr=f).returncode:
            raise Refused(f'link {side.name} {target} failed: see {f.name}')


def deps_of(side: Side, out: str) -> list[str]:
    d = side.dir / (out + '.d')
    words = d.read_text(errors='replace').replace('\\\n', ' ').split()[1:] if d.exists() else []
    return [os.path.realpath(os.path.join(side.dir, w)) for w in words]


def stale_reads(deps: list[str], owned: set[str]) -> list[str]:
    """the dependencies read from h84's or o2's copy of a file the series owns, or from o2's own folders"""
    out = []
    for p in deps:
        if any(p == str(r) or p.startswith(str(r) + '/') for r in O2_ONLY):
            out.append(p)
            continue
        if p.startswith(str(H84) + '/'):
            rel = p[len(str(H84)) + 1:]
            if rel.startswith(tuple(g + '/' for g in GATED)) or rel in owned:
                out.append(p)
    return out


def main(argv: list[str]) -> int:
    os.environ['ZERO_AR_DATE'] = '1'   # canon4.12: ld64 writes object mtimes into the debug map (N_OSO); zero them
    owner = Path(argv[1]).resolve()
    native_build = Path(argv[2]).resolve(strict=True)
    # lab 3 v84 (L3-0415): a core linked without FROSTLINE_SYSTEM_LINK_ROOT keeps libsystem_kernel's flat-namespace calloc and
    # os_unfair_lock binds (-U); the simulator cache builder then refuses the image and VectorKit maps get CommonLibrary 0 bytes
    link_root = os.environ.get('FROSTLINE_SYSTEM_LINK_ROOT')
    if not link_root and os.environ.get('FROSTLINE_ALLOW_UNLINKED_CORE') != '1':
        sys.exit('build_canon3: FROSTLINE_SYSTEM_LINK_ROOT is not set. A core linked without it is never admitted to the simulator '
                 'dyld cache (flat-namespace calloc/os_unfair_lock binds in libsystem_kernel). Set it to the admitted simulator '
                 'RuntimeRoot (<state>/cache/runtimes/ios-26.5-23F77-arm64/RuntimeRoot), or FROSTLINE_ALLOW_UNLINKED_CORE=1 for a '
                 'diagnostic core.')
    root, logs, art = owner / 'build', owner / 'logs', owner / 'artifacts'
    for d in (root, logs, art):
        if d.exists():
            shutil.rmtree(d)
        d.mkdir(parents=True)
    composed = compose(LAB_TREE, root)
    series = root / 'series'
    base_commit = cp.git('rev-list', '--max-parents=0', 'HEAD', cwd=series)
    subprocess.run(['bash', str(HERE / 'tests/run_host_probes.sh'), str(series)], check=True)
    changed = changed_files(series, base_commit)
    check_generators(changed)
    news = new_sources(series, base_commit, changed)
    # the canon source: the composed tree's files (core_public's src/canon), so the pthread pin never touches the series
    canon_src = root / 'canon-tree'
    canon_src.mkdir()
    subprocess.run(['tar', '-x', '-C', str(canon_src)], check=True,
                   input=subprocess.run(['git', 'archive', 'HEAD'], cwd=series, env=cp.env(), capture_output=True, check=True).stdout)
    overlay = {f: canon_src / f for f in tree_files(series)
               if not f.startswith(tuple(g + '/' for g in GATED)) and f != '.gitattributes'}
    sides = {'canon': Side('canon', root, canon_src), 'base': Side('base', root, root / 'gate')}
    mirror_sides(series, sides, overlay, root)
    if 'registerS2CHelperThread' not in (canon_src / SERVER / 'internal-include/darlingserver/process.hpp').read_text(errors='replace'):
        raise Refused('the series does not declare the S2C helpers in process.hpp (D264): o2\'s server overlay is never read')
    plan = Plan(json.loads((BASE / 'plan.json').read_text()))
    build = {}
    for name, side in sides.items():
        side.dir.mkdir()
        side.prepare()
        roots = [rel for n, (_, rel) in cp.ARTIFACTS.items() if SIDE_OF[n] == name]
        units, deps = plan.closure(roots)
        argv = {u: unit_argv(plan, u, side) for u in sorted(units)}
        after: dict[str, list[str]] = {}
        for cmake_dir, new in news if name == 'canon' else []:
            picks = template_units(plan, units, side, cmake_dir, new)
            if not picks:
                raise Refused(f'{new}: no unit of its CMake target is in the seven artifacts\' links')
            for tmpl, nout in picks:
                a = list(argv[tmpl])
                a[a.index('-c') + 1] = str(side.mirror / new)
                a[a.index('-o') + 1] = nout
                if '-MF' in a:
                    a[a.index('-MF') + 1] = nout + '.d'
                if '-MT' in a:
                    a[a.index('-MT') + 1] = nout
                argv[nout] = a
                after.setdefault(tmpl, []).append(nout)
        build[name] = (side, argv, deps, after)
    canon, cargv, cdeps, cafter = build['canon']
    # libsystem_pthread first: the TPIDRRO table pins its bytes (core_public.build does the same)
    pt_units, pt_deps = plan.closure([PTHREAD])
    pt_units |= {n for t, ns in cafter.items() if t in pt_units for n in ns}
    compile_all([(u, cargv[u]) for u in sorted(pt_units)], canon, logs)
    for t in order(pt_deps):
        link(t, link_line(plan, t, canon, pt_units | set(pt_deps), cafter), canon, logs)
    pins = {'libsystem_pthread.dylib': cp.pin_pthread(canon_src / cp.TPIDRRO_TABLE, canon.dir / PTHREAD)}
    # then everything else; the units that compiled the table before the pin compile again, every link but pthread's runs
    # (again); check_rows below proves the kernels name the pthread this build made
    table = os.path.realpath(canon_src / cp.TPIDRRO_TABLE)
    again = {u for u in pt_units if table in deps_of(canon, u)}
    for name, (side, argv, deps, after) in build.items():
        todo = sorted(set(argv) - pt_units | again) if name == 'canon' else sorted(argv)
        compile_all([(u, argv[u]) for u in todo], side, logs)
        for t in order(deps):
            if not (name == 'canon' and t == PTHREAD):
                link(t, link_line(plan, t, side, set(argv) | set(deps), after), side, logs)
    # (A) no compiled unit read a file the series owns from h84 or o2, or anything of o2's own folders
    owned = {f for f in overlay}
    stale = [(side.name, u, s) for side, argv, _, _ in build.values() for u in argv for s in stale_reads(deps_of(side, u), owned)]
    if stale:
        (logs / 'stale-reads.json').write_text(json.dumps([{'side': n, 'unit': u, 'read': r} for n, u, r in stale], indent=1) + '\n')
        sides_n = {n: sum(1 for x in stale if x[0] == n) for n in sides}
        raise Refused(f'{len({(n, u) for n, u, _ in stale})} units read a file the series owns from h84 or o2 ({len(stale)} reads, '
                      f'by side {sides_n}); every one is in '
                      f'{logs / "stale-reads.json"}: ' + '; '.join(f'{n} {u} <- {r}' for n, u, r in stale))
    # every changed C source is compiled or included by a canon unit
    seen = {os.path.realpath(p) for u in cargv for p in deps_of(canon, u)}
    seen |= {os.path.realpath(a[a.index('-c') + 1] if a[a.index('-c') + 1].startswith('/') else canon.dir / a[a.index('-c') + 1])
             for a in cargv.values()}
    missing = sorted(f for f in changed if f.endswith(('.c', '.cpp', '.S', '.m'))
                     and os.path.realpath(canon.mirror / f) not in seen)
    if missing:
        raise Refused(f'changed sources no unit compiles or includes: {missing[:5]}')
    # libsystem_kernel relinked against libsystem_platform built here and the runtime's libSystem.B (L4-0064)
    kline = link_line(plan, KERNEL, canon, set(cargv) | set(cdeps), cafter)
    relinked = root / 'relinked' / KERNEL
    relinked.parent.mkdir(parents=True)
    if link_root:
        link_root_p = Path(link_root).resolve(strict=True)
        cmd = cp.relink_command(kline, str(relinked), str(link_root_p), str(canon.dir))
        system_link = core_record.system_link_inputs(canon.dir / cp.PLATFORM, link_root_p / 'usr/lib/libSystem.B.dylib', str)
    else:
        link_root_p, system_link = None, None
        cmd = shlex.split(next(p for p in kline.split('&&') if re.search(r'(^|\s)-o\s+' + re.escape(KERNEL) + r'(\s|$)', p)))
        cmd[cmd.index('-o') + 1] = str(relinked)
    with (logs / 'relink-libsystem_kernel.log').open('w') as f:
        if subprocess.run(cmd, cwd=canon.dir, stdout=f, stderr=f).returncode:
            raise Refused(f'the libsystem_kernel relink failed: see {f.name}')
    core = json.loads((BASE / 'core.json').read_text())
    core.pop('kqchan_experiment', None)   # core_record binds the receipt by its digest; no copy of it rides along
    core['build']['artifacts'] = {}
    for name, (which, rel) in cp.ARTIFACTS.items():
        src = relinked if which == 'relinked' else sides[SIDE_OF[name]].dir / rel
        shutil.copy2(src, art / name)
        core['build']['artifacts'][rel] = core_record.artifact(art / name, str(art / name))
    cp.check_rows(art)
    darling = {**core_record.darling_tree(series, base_commit), 'base_tree': composed['base_tree'],
               'series_head_tree': composed['head_tree'], 'series_digest': composed['series_digest']}
    core['darling_tree'] = darling
    receipt = {
        'name': 'frostline-canon3', 'owner': str(owner),
        'base': {'path': str(BASE / 'core.json'), 'sha256': sha(BASE / 'core.json')},
        'plan_sha256': sha(BASE / 'plan.json'), 'darling_tree': darling, 'pins': pins,
        'units': {name: len(b[1]) for name, b in build.items()}, 'new_sources': news,
        'policy': ('frostline-canon3 lab route: all seven artifacts built from the composed series on o2\'s command lines '
                   '(as core_public.py); no o2 object, archive or library linked; no qualification claim'),
    }
    # the gates (guest probes against the link runtime, the darlingserver safety test) run on the artifacts before either record
    # exists, so a core that fails one is never published (core_record.py, the writer core_public.py record shares)
    core_record.write(owner, core, receipt, canon_src, link_root_p, owner, native_build=native_build, system_link=system_link)
    print('BUILT', owner / 'core.json', sha(owner / 'core.json'))
    print('  units', {name: len(b[1]) for name, b in build.items()}, 'new sources', news)
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main(sys.argv))
    except (Refused, cp.Refused) as e:
        sys.exit(f'build_canon3: {e}')
