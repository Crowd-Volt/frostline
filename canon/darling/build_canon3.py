#!/usr/bin/env python3
"""frostline-canon3 core builder.

Builds libsystem_kernel.dylib and darlingserver from the canon3 Darling tree (git, HEAD) on the
fastloop o2 build plan:
  * every o2 compile unit whose canon3 source differs from the plan's source is recompiled from the
    canon3 file with the plan's exact arguments (sources compared through real paths, so the
    libsystem_kernel/libsyscall symlink is handled);
  * a canon3 source with no plan unit (work_interval_ctl.c, added by D01) is compiled with the args of
    its sibling csrctl.c and inserted next to csrctl.c.o;
  * libsystem_kernel.dylib (system_kernel.rsp) and libdarlingserver_duct_tape.a + darlingserver are
    relinked; every other artifact (mldr, dyld, platform, pthread, firstpass) stays o2's;
  * emulation_dyld (VARIANT_DYLD) units are compiled as a compile check only: dyld and the firstpass
    library embed them, but no validated core has ever swapped those, so neither does canon3.

  build_canon3.py <owner-dir>
"""
import concurrent.futures, hashlib, json, os, shlex, shutil, subprocess, sys
# canon4.12: ld64 writes each object's mtime into the debug map (N_OSO); zero it so a relinked artifact (libsystem_pthread,
# hash-pinned by mldr since D65) is byte-identical from build to build of the same tree in the same owner directory
os.environ['ZERO_AR_DATE'] = '1'
from pathlib import Path

C = Path('/run/ios-linux-lab-1000/frostline-canon3')
T = Path(os.environ.get('CANON3_TREE', str(C / 'darling')))
H84 = Path('/run/ios-linux-lab-1000/arm-workqueue/src/darling-wq-h84')
BASE = Path('/run/ios-linux-lab-1000/fastloop-speed/o2')
O2SRC = BASE / 'source'
owner = Path(sys.argv[1]).resolve()
# lab 3 v84 (L3-0415): a core linked without FROSTLINE_SYSTEM_LINK_ROOT keeps libsystem_kernel's flat-namespace calloc and
# os_unfair_lock binds (-U); the simulator cache builder then refuses the image ("Could not find dependency libsystem_kernel"),
# the cache is never admitted and VectorKit maps get CommonLibrary 0 bytes (red maps). MEASURED lab 3 v83: core-v83a.
# Refuse such a build unless FROSTLINE_ALLOW_UNLINKED_CORE=1 asks for one (diagnostics only).
if not os.environ.get('FROSTLINE_SYSTEM_LINK_ROOT') and os.environ.get('FROSTLINE_ALLOW_UNLINKED_CORE') != '1':
    sys.exit('build_canon3: FROSTLINE_SYSTEM_LINK_ROOT is not set. A core linked without it is never admitted to the simulator '
             'dyld cache (flat-namespace calloc/os_unfair_lock binds in libsystem_kernel). Set it to the admitted simulator '
             'RuntimeRoot (<state>/cache/runtimes/ios-26.5-23F77-arm64/RuntimeRoot), or FROSTLINE_ALLOW_UNLINKED_CORE=1 for a '
             'diagnostic core.')
build, logs, art = owner / 'build', owner / 'logs', owner / 'artifacts'
for d in (build, logs, art):
    d.mkdir(parents=True, exist_ok=True)
plan = json.loads((BASE / 'plan.json').read_text())
core = json.loads((BASE / 'core.json').read_text())
B = str(BASE / 'build')

KERNEL = 'src/external/xnu/darling/src/libsystem_kernel/'
SERVER = 'src/external/darlingserver/'
LIBKQ = 'src/external/libkqueue/'
MLDR = 'src/startup/mldr/CMakeFiles/mldr.dir/'   # canon4.11 (lab 3 0197): mldr units
MLDRBIN = 'src/startup/mldr/mldr'  # canon4 D25: libkqueue objects link into libsystem_kernel.dylib (o2 rsp)
# canon4.9 D50/D51 (lab 3 0172, builder from lab 3 tools/build_canon3_l3p.py): libsystem_pthread is rebuilt and relinked
# when the series changes a libpthread source (cooperative workqueue threads)
LIBPT = 'src/external/libpthread/src/CMakeFiles/system_pthread_obj.dir/'
PTDYLIB = 'src/external/libpthread/src/libsystem_pthread.dylib'
DYLIB = KERNEL + 'libsystem_kernel.dylib'
ARCHIVE = SERVER + 'duct-tape/libdarlingserver_duct_tape.a'
SRVBIN = SERVER + 'darlingserver'


def sha(p):
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def rel_of(src):
    for root in (H84, O2SRC):
        if src.startswith(str(root) + '/'):
            return src[len(str(root)) + 1:]
    return None


def canon_real(rel):
    """canon3 file for a tree-relative path, resolving symlinks inside the canon3 tree."""
    return Path(os.path.realpath(T / rel))


git = lambda *a: subprocess.run(['git', *a], cwd=T, check=True, text=True, capture_output=True).stdout
assert git('status', '--porcelain') == '', 'canon3 darling tree is dirty'
probes = Path(__file__).resolve().parent / 'tests/run_host_probes.sh'
subprocess.run(['bash', str(probes), str(T)], check=True)
head = git('rev-parse', 'HEAD').strip()
changed = set(git('diff', '--name-only', 'base..HEAD').split())

HEADERS = {f for f in changed if f.endswith(('.h', '.hpp', '.inc', '.def'))}
SERVER_HEADERS = {f for f in HEADERS if f.startswith(SERVER)}
# canon4.7 (D37/D38): a private libsystem_kernel header that the canon tree's own sources include by relative path
# ("../common/frostline_diag.h"). It is not on any plan -I path, so only the changed units that include it see it.
LOCAL_HEADERS = {KERNEL + 'emulation/src/common/frostline_diag.h',
                 KERNEL + 'emulation/src/xnu_syscall/bsd/impl/xattr/xattr_linux.h',   # lab 3 v32 0212 (quoted include beside the xattr units)
                 # D328 (0308): struct kqueue gains fields at its end. Only units the series changes (so rebuilt) read past the
                 # old end (kqueue.c allocates it; kqueue.c and knote.c use the new fields). Units kept from the plan use it by pointer.
                 LIBKQ + 'src/common/private.h'}


def same_as_plan(rel):
    """canon4.11: a tree file byte-identical to the plan's own source (an import of unchanged sources) is not a change"""
    t = T / rel
    if t.is_symlink():   # identical link (the imported mldr include tree holds relative links)
        return any((r / rel).is_symlink() and os.readlink(r / rel) == os.readlink(t) for r in (H84, O2SRC))
    return t.is_file() and any((r / rel).is_file() and (r / rel).read_bytes() == t.read_bytes() for r in (H84, O2SRC))


HEADERS = {f for f in HEADERS if not same_as_plan(f)}
# canon4.11 (lab 3 0195, builder after lab 3 build_canon3_l3x.py): libsystem_kernel emulation headers. Every o2 unit whose
# dependency file lists a changed emulation header is recompiled with a shadow include dir (only the changed headers) first.
EMU_INC = KERNEL + 'emulation/include/'
KERNEL_HEADERS = {f for f in HEADERS if f.startswith(EMU_INC)}
# canon4.12 (lab 4 L4-0062/0065): mldr's own headers (src/startup/mldr, quoted includes resolve in the canon tree because
# mldr units compile from it); every mldr unit whose source includes a changed one is recompiled
MLDR_HEADERS = {f for f in HEADERS if f.startswith('src/startup/mldr/')}
MLDR_INCLUDED = {'src/startup/mldr/loader.c': 'src/startup/mldr/mldr.c', 'src/startup/mldr/stack.c': 'src/startup/mldr/mldr.c',
                 'src/startup/mldr/ptracer.c': 'src/startup/mldr/mldr.c'}   # D314: the ptracer check   # lab 3 v32: L4-D01 (stack.c is #included by mldr.c)   # mldr.c #includes loader.c (no unit of its own)
MLDR_HEADERS |= {f for f in MLDR_INCLUDED if f in changed and not same_as_plan(f)}
assert HEADERS - SERVER_HEADERS - KERNEL_HEADERS - MLDR_HEADERS <= LOCAL_HEADERS, ('only darlingserver, kernel emulation and canon-local header changes are handled',
                                                                    HEADERS - SERVER_HEADERS - KERNEL_HEADERS - MLDR_HEADERS - LOCAL_HEADERS)
KH_SUFFIX = {f[len(EMU_INC):]: f for f in KERNEL_HEADERS}
SHADOW = build / 'shadow-include'
for suf, f in KH_SUFFIX.items():
    d = SHADOW / 'darling/emulation' / suf
    d.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(T / f, d)


def header_hits(out):
    dep = BASE / 'build' / (out + '.d')
    if not KH_SUFFIX or not dep.exists():
        return set()
    txt = dep.read_text(errors='replace')
    return {f for suf, f in KH_SUFFIX.items() if ('/emulation/include/' + suf) in txt or ('/darling/emulation/' + suf) in txt}


# lab 3 v166 (D253): libsystem_kernel units include mldr's <elfcalls.h> through the plan's -I (o2's copy), so a changed mldr
# elfcalls header never reached them (MEASURED: "no member named 'ptracer_pid' in 'struct elf_calls'"). The changed copies
# go first for every kernel unit whose dependency file lists them.
MLDR_EC = {os.path.basename(f): f for f in MLDR_HEADERS if f.startswith('src/startup/mldr/elfcalls/') and f.endswith('.h')}
SHADOW_EC = build / 'shadow-elfcalls'
for name, f in MLDR_EC.items():
    SHADOW_EC.mkdir(parents=True, exist_ok=True)
    shutil.copy2(T / f, SHADOW_EC / name)


def elfcalls_hits(out):
    dep = BASE / 'build' / (out + '.d')
    if not MLDR_EC or not dep.exists():
        return set()
    txt = dep.read_text(errors='replace')
    # the plan reaches it as mldr/elfcalls/NAME or as the SDK copy usr/include/NAME (MEASURED: elfcalls_wrapper.c)
    return {f for name, f in MLDR_EC.items() if ('/mldr/elfcalls/' + name) in txt or ('/usr/include/' + name) in txt}


header_units = []
DS_PREFIXES = [(str(root / 'src/external/darlingserver'), str(T / 'src/external/darlingserver')) for root in (H84, O2SRC)]


def remap_ds(arg):
    for old, new in DS_PREFIXES:
        if old in arg:
            arg = arg.replace(old, new)
    return arg


# lane darling-identity (D264; docs-archive-2026-12:canon/darling/b5/REPORT.md gap 2): o2's lab-only server overlay
# (o2/server-overlay/darlingserver/process.hpp) is first on -I for every server unit and shadows the tree's process.hpp. It
# only added the S2C helper declarations; once the tree declares them (D264), a server unit rebuilt from the tree uses the
# tree's header, so a group that changes process.hpp is compiled with it (MEASURED lab 4: without this, "no member named
# 'linuxProcessExited'"). Trees without D264 keep the overlay, as before.
SERVER_OVERLAY = '-I' + str(BASE / 'server-overlay')
TREE_DECLARES_S2C = 'registerS2CHelperThread' in (T / SERVER / 'internal-include/darlingserver/process.hpp').read_text(errors='replace')


# canon4.9: units that #include a changed helper .c (see INCLUDED below), as canon source paths
INCLUDERS = {str(canon_real(r)) for r in ('src/external/xnu/darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/impl/xattr/getattrlistat.c',
                                         'src/external/xnu/darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/impl/xattr/fgetattrlist.c',
                                         # lab 2 C41: setattrlist_generic.c's includers
                                         'src/external/xnu/darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/impl/xattr/setattrlistat.c',
                                         'src/external/xnu/darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/impl/xattr/fsetattrlist.c')}
includer_units = []
compiles, checks, used = {}, {}, set()
for out, args in plan['compiles'].items():
    if not (out.startswith(KERNEL) or out.startswith(SERVER) or out.startswith(LIBKQ) or out.startswith(LIBPT) or out.startswith(MLDR)):
        continue
    src = args[args.index('-c') + 1]
    hits = header_hits(out) if out.startswith(KERNEL) else set()
    ec_hits = elfcalls_hits(out) if out.startswith(KERNEL) else set()   # lab 3 v166 (D253)
    rel = rel_of(src)
    if rel is None and not hits and not ec_hits:
        continue
    new = canon_real(rel) if rel is not None else Path(src)   # generated sources (rpc.c) stay the plan's
    whole_server = out.startswith(SERVER) and SERVER_HEADERS
    mldr_hdr = out.startswith(MLDR) and new.exists() and any(('/' + os.path.basename(h) + '"') in new.read_text(errors='replace')
                                                         or ('"' + os.path.basename(h) + '"') in new.read_text(errors='replace') for h in MLDR_HEADERS)
    if not new.exists() or (new.read_bytes() == Path(src).read_bytes() and not whole_server and not hits and not mldr_hdr
                                                                             and not ec_hits):
        continue
    if whole_server:
        # a darlingserver header changed: every server unit is rebuilt from the canon3 tree, includes included
        args = [remap_ds(x) for x in args if not (TREE_DECLARES_S2C and x == SERVER_OVERLAY)]
    used.add(os.path.relpath(new, T))
    a = list(args)
    a[a.index('-c') + 1] = str(new)
    if out.startswith(LIBPT) or out.startswith(MLDR):   # lab 3 0172/0197: quoted includes stay in the plan's source directory
        a[a.index('-c'):a.index('-c')] = ['-iquote', str(Path(src).parent)]
    if hits:   # canon4.11 (0195): the changed emulation headers first, and any -include of their plan copies -> the tree's
        first = min(i for i, x in enumerate(a) if x.startswith('-I'))
        a.insert(first, '-I' + str(SHADOW))
        for i, x in enumerate(a):
            for suf, f in KH_SUFFIX.items():
                if x.endswith('/' + suf) and i and a[i - 1] == '-include':
                    a[i] = str(T / f)
        header_units.append(out)
        used.update(hits)
    # canon4.9 (lab 3 0179 finding): a unit that #includes a changed helper .c (INCLUDED below) must see the canon tree's
    # include directory first; the plan's -I names the o2 source tree, so the recompiled getattrlistat.c/fgetattrlist.c had
    # silently compiled the UNPATCHED getattrlist_generic.c (D48/D52 helper code absent from the core: MEASURED, its
    # "getattrlist-call count" string was not in libsystem_kernel).
    if str(new) in INCLUDERS:
        # the include is <darling/emulation/...>: the plan resolves it through -I o2/getattr-include (an older overlay);
        # a canon overlay whose darling/emulation is the canon tree emulation/include goes before every -I
        overlay = build / 'canon-include-overlay'
        if not (overlay / 'darling/emulation').exists():
            (overlay / 'darling').mkdir(parents=True, exist_ok=True)
            os.symlink(str(T / KERNEL / 'emulation/include'), overlay / 'darling/emulation')
        first = min(i for i, x in enumerate(a) if x.startswith('-I'))
        a.insert(first, '-I' + str(overlay))
        includer_units.append(out)
    if ec_hits:   # lab 3 v166 (D253): the changed mldr elfcalls headers before every -I
        first = min(i for i, x in enumerate(a) if x.startswith('-I'))
        a.insert(first, '-I' + str(SHADOW_EC))
        header_units.append(out)
        used.update(ec_hits)
    # D311 (12-07): o2's .d lists only what the plan's source included, so a tree source that newly includes a changed
    # header got o2's copy of it (MEASURED lab 9: tpidrro_emulation.c saw the pre-D311 ucontext, mcontext at 48 not 176,
    # and every guest probe died of SIGSEGV). Every kernel unit rebuilt from the tree sees the tree's changed headers.
    if out.startswith(KERNEL):
        first = min(i for i, x in enumerate(a) if x.startswith('-I'))
        for shadow, names in ((SHADOW, KH_SUFFIX), (SHADOW_EC, MLDR_EC)):
            if names and '-I' + str(shadow) not in a:
                a.insert(first, '-I' + str(shadow))
    tgt = build / out
    a[a.index('-o') + 1] = str(tgt)
    if '-MF' in a:
        a[a.index('-MF') + 1] = str(tgt) + '.d'
    (checks if '/emulation_dyld.dir/' in out else compiles)[out] = a

# lab 3 v32: lab 4 L4-0023 build_rpc_part (RPC wrappers regenerated from the tree's generator when they differ)
# lab 4: regenerate the darlingserver RPC wrappers from the tree's generator when they differ from o2's generated
# files, and rebuild every unit that includes them (or compiles rpc.c) against the regenerated copies.
GEN_O2 = BASE / 'generated'
GEN = build / 'gen-rpc'
subprocess.run(['python3', str(T / 'src/external/darlingserver/scripts/generate-rpc-wrappers.py'),
                str(GEN / 'include/darlingserver/rpc.h'), str(GEN / 'internal-include/darlingserver/rpc.internal.h'),
                str(GEN / 'src/rpc.c'), '"../include/darlingserver/rpc.h"'], check=True)
RPC_FILES = ['include/darlingserver/rpc.h', 'internal-include/darlingserver/rpc.internal.h', 'src/rpc.c']
rpc_changed = 'src/external/darlingserver/scripts/generate-rpc-wrappers.py' in changed and any((GEN / f).read_bytes() != (GEN_O2 / f).read_bytes() for f in RPC_FILES)   # lab 3 v32: only when the tree's generator changed (L4-D03)
rpc_units = []
if rpc_changed:
    SRCGEN = str(BASE / 'source-generated/src/external/darlingserver/src/rpc.c')
    _cmd = shlex.split(plan['links'][DYLIB]); _rsp = Path(next(x for x in _cmd if x.startswith('@'))[1:])
    IN_DYLIB = {t[len(B) + 1:] if t.startswith(B + '/') else t for l in _rsp.read_text().splitlines() for t in l.strip().split(' ')}
    for out, args in plan['compiles'].items():
        if not (out.startswith(KERNEL) or out.startswith(SERVER) or out.startswith(LIBKQ) or out.startswith(LIBPT)):
            continue
        if not any(str(GEN_O2) in x or x == SRCGEN for x in args):
            continue
        prior = compiles.get(out) or checks.get(out)
        if not prior and (out.startswith(KERNEL) or out.startswith(LIBKQ)) and out not in IN_DYLIB:
            continue   # unchanged units of other kernel-directory targets (static/firstpass/dyld) are not relinked here
        a = list(prior) if prior else list(args)
        a = [x.replace(str(GEN_O2), str(GEN)) if str(GEN_O2) in x else x for x in a]
        src = a[a.index('-c') + 1]
        if src == SRCGEN:
            a[a.index('-c') + 1] = str(GEN / 'src/rpc.c')
        elif not prior:
            rel = rel_of(src)
            if rel is not None and canon_real(rel).exists():
                a[a.index('-c') + 1] = str(canon_real(rel)); used.add(os.path.relpath(canon_real(rel), T))
            if out.startswith(SERVER):
                a = [remap_ds(x) for x in a]
        tgt = build / out; a[a.index('-o') + 1] = str(tgt)
        if '-MF' in a: a[a.index('-MF') + 1] = str(tgt) + '.d'
        (checks if '/emulation_dyld.dir/' in out else compiles)[out] = a
        rpc_units.append(out)
    used.add('src/external/darlingserver/scripts/generate-rpc-wrappers.py')
print('  rpc regenerated:', rpc_changed, 'units', len(rpc_units))

# New sources (no plan unit): clone the csrctl.c unit of each emulation variant.
# lab 3 v85 L3-0416: a list (D01's work_interval_ctl.c, D194's psynch_inproc.c); each is linked right after csrctl.c.o
NEWS = ['src/external/xnu/darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/impl/misc/work_interval_ctl.c',
        'src/external/xnu/darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/impl/psynch/psynch_inproc.c']
NEWS = [n for n in NEWS if (T / n).exists()]
assert NEWS[0].endswith('work_interval_ctl.c') and NEWS[0] in changed
inserted_objs = {}
for NEW in NEWS:
    for out, args in list(plan['compiles'].items()):
        if out.endswith('/src/xnu_syscall/bsd/impl/misc/csrctl.c.o') and out.startswith(KERNEL + 'emulation/'):
            nout = out.replace('misc/csrctl.c.o', NEW.split('/bsd/impl/')[1] + '.o')
            a = list(args)
            a[a.index('-c') + 1] = str(T / NEW)
            a[a.index('-o') + 1] = str(build / nout)
            if '-MF' in a:
                a[a.index('-MF') + 1] = str(build / nout) + '.d'
            (checks if '/emulation_dyld.dir/' in out else compiles)[nout] = a
            inserted_objs.setdefault(out, []).append(nout)
    used.add(NEW)

# Every changed C source must be covered by at least one recompiled unit.
csrc = {f for f in changed if f.endswith('.c') or f.endswith('.cpp')}
used |= SERVER_HEADERS
used |= HEADERS & LOCAL_HEADERS
missing = csrc - used
# canon4.9 D48/D52 (lab 3 0168/0175): an #included helper .c is covered when every unit that includes it is recompiled
INCLUDED = {KERNEL + 'emulation/include/xnu_syscall/bsd/helper/xattr/getattrlist_generic.c':
            {KERNEL + 'emulation/src/xnu_syscall/bsd/impl/xattr/getattrlistat.c', KERNEL + 'emulation/src/xnu_syscall/bsd/impl/xattr/fgetattrlist.c'},
            KERNEL + 'emulation/include/xnu_syscall/bsd/helper/xattr/setattrlist_generic.c':   # lab 2 C41
            {KERNEL + 'emulation/src/xnu_syscall/bsd/impl/xattr/setattrlistat.c', KERNEL + 'emulation/src/xnu_syscall/bsd/impl/xattr/fsetattrlist.c'}}
missing = {f for f in missing if not (f in INCLUDED and INCLUDED[f] <= used)}
missing = {f for f in missing if not same_as_plan(f)}   # canon4.11: imported unchanged sources (mldr)
missing = {f for f in missing if not (f in MLDR_INCLUDED and MLDR_INCLUDED[f] in used)}   # canon4.12
assert not KERNEL_HEADERS or header_units, ('changed kernel emulation headers but no unit depends on them', KERNEL_HEADERS)
assert not (set(INCLUDED) & changed) or len(includer_units) >= 2, ('changed included helper but its includers did not get the canon include dir', includer_units)
assert not missing, ('changed sources with no compile unit', missing)


def run(item):
    out, a = item
    Path(a[a.index('-o') + 1]).parent.mkdir(parents=True, exist_ok=True)
    with (logs / (out.replace('/', '__') + '.log')).open('w') as f:
        p = subprocess.run(a, cwd=B, stdout=f, stderr=f)
    return {'output': out, 'source': a[a.index('-c') + 1], 'exit': p.returncode}


with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
    results = list(pool.map(run, list(compiles.items()) + list(checks.items())))
(owner / 'compile-results.json').write_text(json.dumps(results, indent=2))
bad = [r for r in results if r['exit']]
assert not bad, [(r['output'].split('/')[-1], (logs / (r['output'].replace('/', '__') + '.log')).read_text()[-600:]) for r in bad[:3]]
# D311 (12-07): no recompiled kernel or libkqueue unit may have read the plan's copy of a header the tree changed. The
# compiler's own dependency file says which copy each one read; the tree's comes from the shadow dirs, the canon overlay
# or the tree.
TREE_SIDE = tuple(str(p) + '/' for p in (SHADOW, SHADOW_EC, build / 'canon-include-overlay', T))
stale = []
for out, a in list(compiles.items()) + list(checks.items()):
    if not out.startswith((KERNEL, LIBKQ)) or '-MF' not in a or not (KH_SUFFIX or MLDR_EC):
        continue
    for dep in Path(a[a.index('-MF') + 1]).read_text(errors='replace').replace('\\\n', ' ').split():
        path = os.path.normpath(os.path.join(B, dep))
        if path.startswith(TREE_SIDE):
            continue
        plan_copies = [k + suf for suf in KH_SUFFIX for k in ('/emulation/include/', '/darling/emulation/')]
        plan_copies += [k + n for n in MLDR_EC for k in ('/mldr/elfcalls/', '/usr/include/')]
        if any(path.endswith(c) for c in plan_copies):
            stale.append((out.split('/')[-1], path))
assert not stale, ('recompiled units read the plan copy of a header the tree changed', len(stale), stale[:5])

# libsystem_kernel.dylib
cmd = shlex.split(plan['links'][DYLIB])
rsp = Path(next(x for x in cmd if x.startswith('@'))[1:])
mapped, n_ins = [], 0
for line in rsp.read_text().splitlines():
    p, _, rest = line.strip().partition(' ')   # canon4.11: the last rsp line carries linker flags after its object (rpc.c.o)
    rel = p[len(B) + 1:] if p.startswith(B + '/') else p
    mapped.append((str(build / rel) if rel in compiles else p) + ((' ' + rest) if rest else ''))
    for nobj in inserted_objs.get(rel, []):
        if nobj in compiles:
            mapped.append(str(build / nobj)); n_ins += 1
assert n_ins == len(NEWS), ('new objects not inserted', n_ins, NEWS)
assert sum(1 for m in mapped if m.startswith(str(build))) == sum(1 for o in compiles if o.startswith(KERNEL) or o.startswith(LIBKQ)), 'rsp coverage'
new_rsp = build / 'system_kernel.rsp'
new_rsp.write_text('\n'.join(mapped) + '\n')
cmd = [('@' + str(new_rsp)) if x.startswith('@') else x for x in cmd]
cmd[cmd.index('-o') + 1] = str(build / DYLIB)
# L4-0064: optional simulator-cache builder input. Cache dylibs may not have flat-namespace binds.
# The caller supplies its admitted simulator RuntimeRoot, never a bundled Apple library.
system_link_root = os.environ.get('FROSTLINE_SYSTEM_LINK_ROOT')
if system_link_root:
    system_link_root = Path(system_link_root).resolve(strict=True)
    platform_link = BASE / 'build/src/external/libplatform/libsystem_platform.dylib'
    system_link = system_link_root / 'usr/lib/libSystem.B.dylib'
    assert platform_link.is_file() and system_link.is_file()
    cmd = [a for a in cmd if a not in ('-Wl,-U,_calloc', '-Wl,-U,_os_unfair_lock_lock', '-Wl,-U,_os_unfair_lock_unlock')]
    cmd += ['-Wl,-syslibroot,' + str(system_link_root), str(platform_link), str(system_link)]
    (owner / 'system-link-inputs.json').write_text(json.dumps({
        'purpose': 'explicit calloc and unfair-lock bindings for a simulator cache build',
        'runtime_root': str(system_link_root),
        'platform': {'path': str(platform_link), 'sha256': sha(platform_link)},
        'libSystem': {'path': str(system_link), 'sha256': sha(system_link)},
    }, indent=2))

(build / DYLIB).parent.mkdir(parents=True, exist_ok=True)
with (logs / 'link-libsystem_kernel.log').open('w') as f:
    assert subprocess.run(cmd, cwd=B, stdout=f, stderr=f).returncode == 0, 'kernel link'

# darlingserver
owned = {o for o in compiles if o.startswith(SERVER)} | {ARCHIVE, SRVBIN}


def remap(x):
    if x.startswith(B + '/'):
        rel = x[len(B) + 1:]
        return str(build / rel) if rel in owned else x
    if x in owned:
        return str(build / x)
    if x.startswith('src/') and (BASE / 'build' / x).exists():
        return str(BASE / 'build' / x)
    return x


for i, out in enumerate([ARCHIVE, SRVBIN]):
    (build / out).parent.mkdir(parents=True, exist_ok=True)
    a = shlex.split(plan['links'][out])
    c = shlex.join([remap(x) if x != '&&' else x for x in a]).replace("'&&'", '&&')
    with (logs / ('link-server-%d.log' % i)).open('w') as f:
        assert subprocess.run(['/bin/bash', '-c', c], cwd=B, stdout=f, stderr=f).returncode == 0, out

# canon4.9: libsystem_pthread.dylib relinked with the rebuilt objects (lab 3 build_canon3_l3p.py)
pt_objs = {o for o in compiles if o.startswith(LIBPT)}
if pt_objs:
    a = shlex.split(plan['links'][PTDYLIB])
    swapped = 0
    for i, x in enumerate(a):
        rel = x[len(B) + 1:] if x.startswith(B + '/') else x
        if rel in pt_objs:
            a[i] = str(build / rel); swapped += 1
        elif rel == PTDYLIB:
            a[i] = str(build / PTDYLIB)
    assert swapped == len(pt_objs), ('pthread objects not all in the link line', swapped, len(pt_objs))
    (build / PTDYLIB).parent.mkdir(parents=True, exist_ok=True)
    c = shlex.join(a).replace("'&&'", '&&')
    with (logs / 'link-libsystem_pthread.log').open('w') as f:
        assert subprocess.run(['/bin/bash', '-c', c], cwd=B, stdout=f, stderr=f).returncode == 0, 'pthread link'

# canon4.11 (lab 3 0197, after lab 3 build_canon3_l3y.py): mldr relinked from the plan's link line with the rebuilt objects
ml_objs = {o for o in compiles if o.startswith(MLDR)}
if ml_objs:
    a = shlex.split(plan['links'][MLDRBIN])
    swapped = 0
    for i, x in enumerate(a):
        rel = x[len(B) + 1:] if x.startswith(B + '/') else x
        if rel in ml_objs:
            a[i] = str(build / rel); swapped += 1
        elif rel == MLDRBIN:
            a[i] = str(build / MLDRBIN)
    assert swapped == len(ml_objs), ('mldr objects not all in the link line', swapped, len(ml_objs))
    (build / MLDRBIN).parent.mkdir(parents=True, exist_ok=True)
    c = shlex.join(a).replace("'&&'", '&&').replace("':'", ':')
    with (logs / 'link-mldr.log').open('w') as f:
        assert subprocess.run(['/bin/bash', '-c', c], cwd=B, stdout=f, stderr=f).returncode == 0, 'mldr link'

for out, name in [(DYLIB, 'libsystem_kernel.dylib'), (SRVBIN, 'darlingserver')] + ([(PTDYLIB, 'libsystem_pthread.dylib')] if pt_objs else []) + ([(MLDRBIN, 'mldr')] if ml_objs else []):
    shutil.copy2(build / out, art / name)
    core['build']['artifacts'][out] = {'path': str(art / name), 'bytes': (art / name).stat().st_size, 'sha256': sha(art / name)}

series = [l for l in git('log', '--reverse', '--format=%h %s', 'base..HEAD').splitlines()]
receipt = {
    'kind': 'fastloop-diagnostic-incremental-core', 'passed': True, 'name': 'frostline-canon3',
    'owner': str(owner),
    'base': {'path': str(BASE / 'core.json'), 'sha256': sha(BASE / 'core.json')},
    'plan_sha256': sha(BASE / 'plan.json'),
    'darling_tree': {'path': str(T), 'head': head, 'base': git('rev-parse', 'base').strip(), 'series': series},
    'recompiled': {o: {'source': a[a.index('-c') + 1], 'sha256': sha(a[a.index('-c') + 1])} for o, a in compiles.items()},
    'darlingserver_headers_changed': sorted(SERVER_HEADERS),
    'server_overlay_dropped': bool(SERVER_HEADERS) and TREE_DECLARES_S2C,   # D264
    'kernel_emulation_headers_changed': sorted(KERNEL_HEADERS), 'header_units': sorted(header_units),
    'compile_checked_not_linked': sorted(checks),
    'artifacts': core['build']['artifacts'],
    'policy': ('frostline-canon3: libsystem_kernel.dylib and darlingserver rebuilt from the canon3 Darling series; '
               '(and libsystem_pthread when the series changes it); mldr/dyld/platform/firstpass are o2 (emulation_dyld units compile-checked only); no qualification claim'),
}
(owner / 'fastloop-build-receipt.json').write_text(json.dumps(receipt, indent=2))
core['diagnostic_receipt'] = sha(owner / 'fastloop-build-receipt.json')
core['kqchan_experiment'] = receipt
# canon4.12 (lab 4 L4-0065): run.py admits a dyld shared cache only on a core whose mldr binds cached TPIDRRO sites
if 'tpidrro_set_shared_cache' in (T / 'src/startup/mldr/elfcalls/tpidrro.c').read_text(errors='replace'):
    core['capabilities'] = sorted(set(core.get('capabilities') or []) | {'tpidrro-shared-cache'})
# canon4.12 r5 (lab 4 L4-0079 = D72): app CPUs are capped at 4 only for cores without the workloop gate handoff
if 'wl_gate_handoff' in (T / 'src/external/xnu/darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/impl/kqueue/kevent_qos.c').read_text(errors='replace'):
    core['capabilities'] = sorted(set(core.get('capabilities') or []) | {'workloop-gate-handoff'})
# canon 4.38 (lab 3 D224): a process whose darlingserver is gone exits (libkqueue kqchan EOF), so the runner may turn
# in-process psynch (D218) on by default again
if all('darling_kqchan_server_gone' in (T / LIBKQ / 'src/linux' / f).read_text(errors='replace') for f in ('machport.c', 'proc.c')):
    core['capabilities'] = sorted(set(core.get('capabilities') or []) | {'kqchan-eof-exit'})
# canon 4.38 (D251): the libsystem_kernel time page reader. `up --variant framestep` (frame-step tools, #1224) refuses up front
# on a core without it, instead of starting a device whose clocks ignore the page
if '__fl_ts_live' in (T / 'src/external/xnu/darling/src/libsystem_kernel/emulation/src/linux_premigration/ext/clock_gettime.c').read_text(errors='replace'):
    core['capabilities'] = sorted(set(core.get('capabilities') or []) | {'live-time-page'})
# Darling D260 (lane darling-identity): darlingserver answers task_identity_for_pidfd and libsystem_kernel exports
# __frostline_task_identity_for_pidfd; DisplayHost's launcher reads a child's audit token only through it and fails closed
# on a core without this capability
if 'TaskIdentityForPidfd::processCall' in (T / 'src/external/darlingserver/src/call.cpp').read_text(errors='replace') and \
        '__frostline_task_identity_for_pidfd' in (T / KERNEL / 'emulation/src/xnu_syscall/bsd/impl/misc/proc_info.c').read_text(errors='replace'):
    core['capabilities'] = sorted(set(core.get('capabilities') or []) | {'task-identity-for-pidfd'})
if (owner / 'system-link-inputs.json').is_file():
    core['system_link_inputs'] = json.loads((owner / 'system-link-inputs.json').read_text())
# Darling D271-D276 guest probes: five Mach-O fixtures run on this core against the link runtime before core.json exists,
# so a core that fails one is never published.
if system_link_root:
    probe_receipt = owner / 'guest-probe-core.json'
    probe_receipt.write_text(json.dumps(core, indent=2))
    try:
        subprocess.run([sys.executable, '-B', str(Path(__file__).resolve().parent / 'tests/run_guest_probes.py'),
                        str(probe_receipt), system_link_root, str(owner / 'guest-probes')], check=True)
    finally:
        probe_receipt.unlink()
else:
    print('  guest probes skipped: FROSTLINE_ALLOW_UNLINKED_CORE core without a runtime')
# Darling D289-D291, D295: raw RPC calls this core's darlingserver must survive (an unmatched interrupt exit, a signal with no
# interrupt context, an exec checked in before its hang-up), a fresh server per scenario; a server that dies or answers wrongly stops the build.
subprocess.run(['bash', str(Path(__file__).resolve().parent / 'tests/run_dserver_safety_test.sh'), str(T), str(art / 'darlingserver')], check=True)
(owner / 'core.json').write_text(json.dumps(core, indent=2))
print('BUILT', owner / 'core.json', sha(owner / 'core.json'))
print('  libsystem_kernel', sha(art / 'libsystem_kernel.dylib'), 'darlingserver', sha(art / 'darlingserver'))
print('  recompiled', len(compiles), 'compile-checked', len(checks))
