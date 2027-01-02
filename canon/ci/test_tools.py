"""The tools the test suites need that a bare Linux runner does not have: Go, node, for the canon/ci
suite the Go gate's nilaway and the export's pinned gitleaks and trufflehog, for the review suite headless Chrome and the
pinned CanvasKit, and, for the msl suite, the Metal shader compiler's tools built from this tree (its LLVM pass plugin, its diagnostics merger, and irtime
on a host build of Indium with this tree's patch series).

pr_check puts them on every test process's PATH and environment, so a test never skips (or passes without running) for want of
one. Each is pinned, checked against a digest and kept in the Go gate's cache (canon/go/tools/check.py): a runner needs no
installation step and cannot drift from the build's toolchain. A tool that cannot be had stops the check (CANNOT RUN).
"""
import fcntl
import hashlib
import importlib.util
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
NODE = '24.22.1'
# The .tar.gz digests of https://nodejs.org/dist/v24.22.1/SHASUMS256.txt
NODE_SUMS = {
    'darwin-arm64': '89c682593d76cd44233fa53b1563264e7de9cbb189cad169135c5b4fadfbc0a7',
    'darwin-x64': 'd132557e7ee2b85af08b0c8c34338e65c6430f2238d01f727728ef42dc83b035',
    'linux-arm64': '33c37be234ba8bee041961047b19160f4d7d0f164e8e246f78bdd10feff148b3',
    'linux-x64': 'eb6728e77c576a35162c122c45ccadf224d89ff00abc8dae46cc2897c6002d7c',
}
# The newest Go, for one test alone: apps on a phone carry libraries that it wrote, and the guard that prepares them reads its layout
# (runtime/ui-runtime-inputs/test_go_tls_guard.py). Raise it with each new Go. The .tar.gz digests of https://go.dev/dl/
NEWEST_GO = '1.27.5'
NEWEST_GO_SUMS = {
    'darwin-arm64': 'fc3e42ad253316ca380b8c79650e5949a2070035240bcba14020400eef19d2b0',
    'darwin-amd64': '830cfc7aa9cac957f03908131bee2a0e0e5d5b22f1596e2b5dcdd8740e1ee597',
    'linux-arm64': '6646f0fca41f88090aef3ebbfc2b93a80b33c329f16f8a140302809eea0ebbdb',
    'linux-amd64': '174b28eaedab04ef98bf14ee72d24122d14f66fcde618c76028b61d9f88fff91',
}
# Chrome for Testing's headless shell, as Playwright's CDN mirrors it (the runners are linux-arm64, where Google ships no
# Chrome): the review suite's tests load the real CanvasKit under live.py's CSP in it. The .zip digests, taken at the pin.
CHROME_SHELL = '160.0.8195.19'
CHROME_SHELL_SUMS = {
    'linux-arm64': 'ed459b696ed0f854e19facbd7f231b2282f1d707fe0c48d153e8ba4e872c846b',
    'linux-amd64': '0809928b7d89fff5fbb0f135afd93b950be8d4260631eda83f9ab7bda23e5e2b',
}
CHROME_SHELL_DIRS = {'linux-arm64': 'linux-arm64', 'linux-amd64': 'linux64'}
# the shell's shared libraries a bare Ubuntu may lack, and their packages by Ubuntu 24.04's names. Whole: `wanting` asks for them before the
# shell is there to ask itself (a clean machine lacked libatk, libatspi and libasound, which no message here could name, 2026-12-23)
CHROME_PACKAGES = {'libnss3.so': 'libnss3', 'libnspr4.so': 'libnspr4', 'libdbus-1.so.3': 'libdbus-1-3',
                   'libxkbcommon.so.0': 'libxkbcommon0', 'libXcomposite.so.1': 'libxcomposite1', 'libXdamage.so.1': 'libxdamage1',
                   'libXfixes.so.3': 'libxfixes3', 'libdrm.so.2': 'libdrm2', 'libXrandr.so.2': 'libxrandr2', 'libgbm.so.1': 'libgbm1',
                   'libatk-1.0.so.0': 'libatk1.0-0t64', 'libatspi.so.0': 'libatspi2.0-0t64', 'libasound.so.2': 'libasound2t64'}
# the CanvasKit live.py pins (review/live/live.py CANVASKIT_SHA256): our own Skia build, made as the kit build makes it
# (canon/stack/kit/fetch_canvaskit.py --build: pinned Skia commit, emsdk and, on arm64, JRE) once per pin, and checked against
# that file's FILES, which a test holds equal to live.py's pins and the page's review/live/scene/kitpins.js
FETCH_CANVASKIT = REPO / 'canon/stack/kit/fetch_canvaskit.py'
# a release of ours that carries the two pinned files: 4 MB in a second instead of a build of minutes and 9 GB. The pins alone decide what is
# taken, so after a new pin this finds other bytes and the files are built until a release has them
CANVASKIT_RELEASE = 'https://github.com/Crowd-Volt/frostline/releases/download/v0.2.0'
CANVASKIT_BUILD_SECONDS = 3600   # fetch_canvaskit's own BUILD_SECONDS stops it first, with its whole process group
CANVASKIT_LOCK_SECONDS = CANVASKIT_BUILD_SECONDS + 600   # how long a check waits for another's build before it cannot run
CANVASKIT_LOCK_SAY = 60   # a line every this many seconds while it waits
# where its ~9 GB build tree (Skia, its dependencies, emsdk) goes: a check runner's scratch disk, the one canon/ci/runner_scratch.py
# binds /tmp over (pr_check's own budgeted TMPDIR would refuse 9 GB); a box without that disk builds beside the cache
BUILD_SCRATCH = Path('/srv/scratch/tmp')
REVIEW_SUITE = 'review'
PROVIDED = 'FROSTLINE_PR_CHECK_TOOLS'   # set once provided: a check that a test starts inherits the tools and fetches nothing

METAL = REPO / 'runtime/indium-metal'
MSL_SUITE = 'runtime/indium-metal/msl'
CI_SUITE = 'canon/ci'
STACK_SUITE = 'canon/stack/tools'
GUARD_SUITE = 'runtime/ui-runtime-inputs'
INDIUM_URL = 'https://github.com/darlinghq/indium'
INDIUM_BASE = '15e3a7ba071f2ffc4df542a6e7c76783fd350441'   # runtime/indium-metal/UPSTREAM.md
LLVM = '19'
# What the msl tests run: the LLVM 19 toolchain and development files, spirv-val, and xxd for the translator's own programs. The check
# runners have these packages; a box without them cannot run the suite.
MSL_PACKAGES = f'clang-{LLVM} llvm-{LLVM}-dev libclang1-{LLVM} spirv-tools xxd cmake ninja-build libvulkan-dev mesa-vulkan-drivers'
MSL_COMMANDS = (f'clang++-{LLVM}', f'llvm-config-{LLVM}', f'opt-{LLVM}', 'spirv-val', 'xxd', 'cmake', 'ninja', 'git')
LAVAPIPE = Path('/usr/share/vulkan/icd.d/lvp_icd.json')   # Mesa's Vulkan driver for the CPU: test_kernel_values.py runs kernels on it
# the suites given a tool of their own: a change to this file runs them whole (pr_check.py check_scope)
TOOLED_SUITES = (CI_SUITE, REVIEW_SUITE, MSL_SUITE)


class Missing(Exception):
    """A required tool cannot be had; the message names it."""


class Broken(Exception):
    """This tree's own sources for a test tool do not apply or build (a product failure: FAIL, not CANNOT RUN)."""


def go_gate():
    spec = importlib.util.spec_from_file_location('frostline_go_check', REPO / 'canon/go/tools/check.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def mark_used(target):
    """Mark a tool folder of the Go gate's cache used now (canon/go/tools/check.py mark_used: the runner's janitor keeps what is
    used)."""
    try:
        os.utime(target)
    except OSError:
        pass
    return target


def node_bin(gate, cache):
    arch = {'x86_64': 'x64', 'aarch64': 'arm64', 'arm64': 'arm64'}[platform.machine()]
    host = f'{platform.system().lower()}-{arch}'
    name = f'node-v{NODE}-{host}'
    return gate.install(cache, name, f'https://nodejs.org/dist/v{NODE}/{name}.tar.gz', NODE_SUMS[host], name) / 'bin'


def chrome_libs(binary):
    """the shared libraries BINARY needs that this box does not have (ldd's "not found" lines); Missing names their packages"""
    run = subprocess.run(['ldd', str(binary)], capture_output=True, text=True, errors='replace', timeout=60)
    lost = sorted({line.split()[0] for line in run.stdout.splitlines() if '=> not found' in line})
    if lost:
        packages = ' '.join(sorted({CHROME_PACKAGES.get(lib, '') for lib in lost} - {''}))
        raise Missing(f'headless Chrome needs {", ".join(lost)}' + (f' (get them: sudo apt-get install -y --no-install-recommends {packages})' if packages else ''))
    return binary


def chrome_shell(cache, host):
    """-> the pinned headless Chrome's binary, unpacked once into the cache (a .zip, so not the gate's tar install), once its
    shared libraries are all on this box: a test that cannot start it would fail, never skip"""
    name = f'chrome-headless-shell-{CHROME_SHELL}-{host}'
    target = cache / name
    binary = target / 'chrome-headless-shell'
    if binary.is_file():
        mark_used(target)
        return chrome_libs(binary)
    print(f'PR-CHECK tools: fetch {name}', flush=True)
    url = (f'https://cdn.playwright.dev/builds/cft/{CHROME_SHELL}/{CHROME_SHELL_DIRS[host]}/'
           f'chrome-headless-shell-{CHROME_SHELL_DIRS[host]}.zip')
    with tempfile.TemporaryDirectory(prefix='.chrome-', dir=cache) as tmp:
        download = Path(tmp) / 'download.zip'
        with urllib.request.urlopen(url, timeout=60) as source, download.open('wb') as output:
            shutil.copyfileobj(source, output)
        with download.open('rb') as archive:
            if hashlib.file_digest(archive, 'sha256').hexdigest() != CHROME_SHELL_SUMS[host]:
                raise ValueError(f'checksum mismatch for {name}')
        out = Path(tmp) / 'out'
        with zipfile.ZipFile(download) as archive:
            for entry in archive.infolist():
                mode = entry.external_attr >> 16
                if stat.S_ISLNK(mode):
                    raise ValueError(f'{name}: a link in the archive ({entry.filename})')
                path = Path(archive.extract(entry, out))   # extract() keeps every entry inside out
                if not entry.is_dir():
                    path.chmod(0o755 if mode & 0o111 else 0o644)
        root = out / f'chrome-headless-shell-{CHROME_SHELL_DIRS[host]}'
        try:
            root.rename(target)   # whole or not at all: a check running beside this one never sees half of it
        except OSError:
            if not binary.is_file():
                raise
    mark_used(target)
    return chrome_libs(binary)


def fetch_canvaskit():
    spec = importlib.util.spec_from_file_location('frostline_fetch_canvaskit', FETCH_CANVASKIT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def build_parent(cache):
    return BUILD_SCRATCH if BUILD_SCRATCH.is_dir() and os.access(BUILD_SCRATCH, os.W_OK | os.X_OK) else cache


def released_canvaskit(kit, folder):
    """-> FOLDER with the pinned files of CANVASKIT_RELEASE in it, each checked against its pin; None, and why, when it has other bytes or
    cannot be read"""
    try:
        for name, digest in kit.FILES.items():
            kit.fetch_checked(f'{CANVASKIT_RELEASE}/{name}', digest, folder / name, most=kit.MAX_FILE, deadline=time.monotonic() + 120)
    except (OSError, SystemExit) as error:
        print(f'PR-CHECK tools: no pinned CanvasKit at {CANVASKIT_RELEASE}: {error}', flush=True)
        return None
    return folder


def canvaskit(cache, env):
    """-> the folder holding the pinned canvaskit.js and canvaskit.wasm, from our release, else built, once per pin. One build at a time on a box (a lock
    in the cache, waited for CANVASKIT_LOCK_SECONDS at most): a check that waits for it finds the files made. The build tree
    goes with its temporary folder on the scratch disk (build_parent); only the two checked files are copied into the cache.
    The build runs in a process group of its own (fetch_canvaskit.run), stopped whole on its deadline, on an error here and
    when this process dies, so a stopped check leaves no build running beside the next one."""
    kit = fetch_canvaskit()
    target = cache / ('canvaskit-' + '-'.join(kit.FILES[name][:12] for name in sorted(kit.FILES)))
    fd = os.open(cache / '.canvaskit.lock', os.O_RDWR | os.O_CREAT, 0o600)
    try:
        hold(fd, cache / '.canvaskit.lock')
        if target.is_dir():
            kit.check(target)   # a cached folder holding other bytes is refused, never served
            return mark_used(target)
        with tempfile.TemporaryDirectory(prefix='.canvaskit-', dir=cache) as stage, \
                tempfile.TemporaryDirectory(prefix='.canvaskit-', dir=cache) as release:
            if released_canvaskit(kit, Path(release)):
                return keep_canvaskit(kit, stage, release, target)
        print(f'PR-CHECK tools: build CanvasKit at Skia {kit.SKIA_COMMIT[:12]} (once per pin)', flush=True)
        left_behind(build_parent(cache))
        with tempfile.TemporaryDirectory(prefix=f'frostline-canvaskit-{os.getpid()}-', dir=build_parent(cache)) as tmp, \
                tempfile.TemporaryDirectory(prefix='.canvaskit-', dir=cache) as stage:
            tmp = Path(tmp)
            with (tmp / 'build.log').open('w+b') as log:
                try:
                    kit.run([sys.executable, '-B', str(FETCH_CANVASKIT), str(tmp), '--build', str(tmp / 'skia')], env=env,
                            log=log, deadline=time.monotonic() + CANVASKIT_BUILD_SECONDS)
                except SystemExit as e:
                    log.seek(max(0, log.seek(0, os.SEEK_END) - 600))
                    raise Missing(f'the CanvasKit build failed ({e}): ' + log.read().decode(errors='replace').strip()) from None
            return keep_canvaskit(kit, stage, tmp / 'canvaskit', target)
    finally:
        os.close(fd)


def keep_canvaskit(kit, stage, source, target):
    """SOURCE's files, copied and checked again in STAGE (on the cache's disk), as TARGET"""
    kept = kit.take(stage, source)
    kept.chmod(0o755)   # live.py takes CanvasKit only from a folder nobody else may write
    kept.rename(target)
    return target


def left_behind(parent):
    """Remove the build trees in PARENT that a killed check of this user left: each is named for the pid that made it, and
    that process is gone (its build went with it: fetch_canvaskit.run)"""
    for tree in parent.glob('frostline-canvaskit-*-*'):
        pid = tree.name.split('-')[2]
        if not pid.isdigit() or tree.is_symlink() or not tree.is_dir() or tree.stat().st_uid != os.getuid():
            continue
        try:
            os.kill(int(pid), 0)
            continue   # its maker still runs
        except ProcessLookupError:
            pass
        except PermissionError:
            continue
        print(f'PR-CHECK tools: remove {tree}, a CanvasKit build tree whose check (pid {pid}) is gone', flush=True)
        shutil.rmtree(tree, ignore_errors=True)


def hold(fd, lock):
    """Take the lock FD (the file LOCK) and write who holds it there; while another check holds it, say so every
    CANVASKIT_LOCK_SAY seconds, and past CANVASKIT_LOCK_SECONDS that check cannot run."""
    start, said = time.monotonic(), None
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            break
        except BlockingIOError:
            pass
        waited = time.monotonic() - start
        holder = os.pread(fd, 200, 0).decode(errors='replace').strip() or 'another check'
        if waited >= CANVASKIT_LOCK_SECONDS:
            raise Missing(f'{lock}: {holder} has held the CanvasKit build for {waited:.0f} s, past {CANVASKIT_LOCK_SECONDS} s')
        if said is None or time.monotonic() - said >= CANVASKIT_LOCK_SAY:
            print(f'PR-CHECK tools: waiting for the CanvasKit build that {holder} holds ({waited:.0f} s)', flush=True)
            said = time.monotonic()
        time.sleep(min(1.0, CANVASKIT_LOCK_SAY, CANVASKIT_LOCK_SECONDS))
    os.ftruncate(fd, 0)
    os.pwrite(fd, f'pid {os.getpid()} (since {time.strftime("%H:%M:%S")})'.encode(), 0)


def _run(argv, cwd=None, env=None, what=None, tree=False):
    """TREE: the step applies or builds this tree's own sources, so its failure is Broken (the tree), not Missing (the box)"""
    run = subprocess.run(argv, cwd=cwd, env=env, capture_output=True, text=True, errors='replace', timeout=1800)
    if run.returncode:
        raise (Broken if tree else Missing)(f'{what or argv[0]} failed: ' + (run.stderr or run.stdout).strip()[-600:])
    return run.stdout


def indium_source(cache, env):
    """-> a bare clone of upstream Indium holding INDIUM_BASE, fetched once into the cache"""
    bare = cache / f'indium-{INDIUM_BASE[:12]}.git'
    if bare.is_dir():
        return mark_used(bare)
    print('PR-CHECK tools: fetch Indium ' + INDIUM_BASE[:12], flush=True)
    with tempfile.TemporaryDirectory(prefix='.indium-', dir=cache) as tmp:
        repo = Path(tmp) / 'indium.git'
        _run(['git', 'init', '-q', '--bare', str(repo)], env=env)
        _run(['git', '-C', str(repo), 'fetch', '-q', '--depth', '1', INDIUM_URL, f'{INDIUM_BASE}:refs/heads/base'], env=env, what='git fetch of Indium')
        try:
            repo.rename(bare)
        except OSError:
            if not bare.is_dir():
                raise
    return bare


def msl_lacks():
    return [t for t in MSL_COMMANDS if not shutil.which(t)] + ([] if LAVAPIPE.is_file() else [str(LAVAPIPE)])


def msl(cache, env):
    """The msl suite's tools built from this tree -> the folder holding flmsl-plugin.so, merge-diagnostics, irtime and runkernel, and
    indium/, the patched sources with the translator's own test programs (test_translator_programs.py builds three of them).
    Keyed by everything they are built from, so a change to the patch series, the plugin or the test programs rebuilds them."""
    if missing := msl_lacks():
        raise Missing(f'{", ".join(missing)} (get it: sudo apt-get install -y --no-install-recommends {MSL_PACKAGES})')
    config = f'llvm-config-{LLVM}'
    msl_dir, tests = METAL / 'msl', METAL / 'msl/tests'
    patches = sorted((METAL / 'indium-patches').glob('*.patch'))
    astc = METAL / 'third_party/astcenc'
    inputs = [*patches, *sorted(astc.iterdir()), msl_dir / 'flmsl-plugin.cpp', msl_dir / 'merge-diagnostics.cpp',
              tests / 'irtime.cpp', tests / 'runkernel.cpp']
    version = _run([config, '--version'], env=env).strip()
    key = hashlib.sha256(f'{INDIUM_BASE}\0{version}\0'.encode() + Path(__file__).read_bytes() + b'\0' + b''.join(
        str(p.relative_to(METAL)).encode() + b'\0' + p.read_bytes() + b'\0' for p in inputs if p.is_file())).hexdigest()[:16]
    target = cache / f'msl-{key}'
    if target.is_dir():
        return mark_used(target)
    print('PR-CHECK tools: build the msl tools (Indium with the patch series, irtime, runkernel, the plugin)', flush=True)
    jobs = str(max(1, (os.cpu_count() or 2) // 2))
    with tempfile.TemporaryDirectory(prefix='.msl-', dir=cache) as tmp:
        tmp = Path(tmp)
        built, src, build = tmp / 'out', tmp / 'indium', tmp / 'build'
        built.mkdir()
        _run(['git', 'clone', '-q', '--no-checkout', str(indium_source(cache, env)), str(src)], env=env)
        _run(['git', '-C', str(src), 'checkout', '-q', INDIUM_BASE], env=env)
        for patch in patches:   # git apply, not git am: 0024 has a stray line before its mail header, which git am refuses
            _run(['git', '-C', str(src), 'apply', '--whitespace=nowarn', str(patch)], env=env, what=f'git apply of {patch.name}', tree=True)
        cxx, cc = shutil.which(f'clang++-{LLVM}'), shutil.which(f'clang-{LLVM}')
        llvm_bin = _run([config, '--bindir'], env=env).strip()
        build_env = dict(env, PATH=llvm_bin + os.pathsep + env.get('PATH', os.defpath))   # CMakeLists reads llvm-config off PATH
        _run(['cmake', '-S', str(src), '-B', str(build), '-G', 'Ninja', '-DCMAKE_BUILD_TYPE=Release',
              f'-DCMAKE_CXX_COMPILER={cxx}', f'-DCMAKE_C_COMPILER={cc}',
              '-DLLVM_DIR=' + _run([config, '--cmakedir'], env=env).strip(), f'-DINDIUM_ASTCENC_DIR={astc}',
              f'-DCMAKE_SHARED_LINKER_FLAGS=-Wl,-rpath,{target}'],
             env=build_env, what='cmake of Indium')
        _run(['ninja', '-C', str(build), '-j', jobs, 'indium', 'iridium'], env=build_env, what='the Indium build', tree=True)
        for folder in ('include', 'private-include', 'src', 'test'):
            shutil.copytree(src / folder, built / 'indium' / folder)
        include = ['-I', str(src / 'include'), '-I', str(src / 'private-include')]
        rpath = [f'-Wl,-rpath,{target}']   # where the libraries end up; libindium finds libiridium there by its own rpath
        for lib in ('libindium.so', 'libiridium.so'):
            shutil.copy2(build / lib, built / lib)
        _run([cxx, '-std=c++20', '-O2', *include, str(tests / 'irtime.cpp'), '-L', str(built), *rpath, '-liridium',
              '-o', str(built / 'irtime')], env=env, what='irtime', tree=True)
        _run([cxx, '-std=c++20', '-O2', *include, str(tests / 'runkernel.cpp'), '-L', str(built), *rpath, '-lindium', '-lpthread',
              '-o', str(built / 'runkernel')], env=env, what='runkernel', tree=True)
        flags = _run([config, '--cxxflags'], env=env).split()
        _run([cxx, '-shared', '-fPIC', '-O2', *flags, str(msl_dir / 'flmsl-plugin.cpp'), '-o', str(built / 'flmsl-plugin.so')],
             env=env, what='the flmsl plugin', tree=True)
        _run([cxx, *flags, '-fexceptions', str(msl_dir / 'merge-diagnostics.cpp'),
              *_run([config, '--ldflags', '--libs', 'support', '--system-libs'], env=env).split(),
              '-o', str(built / 'merge-diagnostics')], env=env, what='the diagnostics merger', tree=True)
        try:
            built.rename(target)
        except OSError:
            if not target.is_dir():
                raise
    return target


def export_scanners():
    """the folder of the export's pinned gitleaks and trufflehog (export_changed_scan.py's cache, filled on first use)"""
    spec = importlib.util.spec_from_file_location('export_changed_scan_for_tools', REPO / 'canon/ci/export_changed_scan.py')
    scan = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(scan)
    where = scan.scanners_dir(scan.export_module())
    if not where:
        raise Missing('python3 canon/ci/export_changed_scan.py --install-scanners')
    return where


def system_libraries():
    """the names of the shared libraries this machine's loader knows, or None where it keeps no list of them"""
    try:
        listed = subprocess.run([shutil.which('ldconfig') or '/sbin/ldconfig', '-p'], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return {line.split()[0] for line in listed.stdout.splitlines() if ' => ' in line} or None


def wanting(suites=()):
    """[(what, its apt package)]: everything the tools of SUITES need of this machine and do not find. Nothing is fetched or built for
    the answer, so a check names all of it in one line before its first download; `provide` still refuses each by itself."""
    if platform.system() != 'Linux':
        return []
    lost = [] if shutil.which('bwrap') else [('bwrap', 'bubblewrap')]
    if REVIEW_SUITE in suites and (here := system_libraries()) is not None:
        lost += [(lib, package) for lib, package in CHROME_PACKAGES.items() if lib not in here]
    if MSL_SUITE in suites and (missing := msl_lacks()):   # they come and go together: all of the packages, whichever is missing
        lost += [(', '.join(missing), MSL_PACKAGES)]
    return lost


def asked(tool, suite, suites, files):
    """whether a test of this run reads variable TOOL: SUITE runs whole, or one of its files that run does. FILES is {suite: [name]}, a list of
    names or None, as pr_check's `tests` takes it. A test that asks in other words is given nothing, and its skip is no allowed one."""
    names = files.get(suite) if isinstance(files, dict) else files
    if suite not in suites or names is None:
        return suite in suites
    asks = re.compile(r"""environ(\.get\(|\[)['"]%s['"]""" % tool)
    folder = REPO / suite / 'tests'
    return any(path.stem in names and asks.search(path.read_text(errors='replace'))
               for path in (folder if folder.is_dir() else REPO / suite).glob('test_*.py'))   # a flat suite has its tests beside the code


def provide(env, suites=(), files=None):
    """-> the test environment with the tools in it (the msl tools when SUITES has the msl suite). FILES: the test files of them that run, when
    not all do (`asked`). Raises Missing, or Broken when this tree's own tool sources do not apply or build."""
    if env.get(PROVIDED):
        return env
    what = 'Go'
    try:
        gate = go_gate()
        cache = gate.cache_dir(env)
        go = gate.toolchain(cache)
        what = 'node'
        node = node_bin(gate, cache)
        out = dict(env, PATH=os.pathsep.join([str(go), str(node), env.get('PATH', os.defpath)]), GOTOOLCHAIN='local')
        out[PROVIDED] = '1'
        if STACK_SUITE in suites:   # canon/stack/kit/ours_sources.py's check applies the patch series to upstream Indium
            what = 'upstream Indium'
            out['FROSTLINE_TEST_INDIUM_GIT'] = str(indium_source(cache, env))
        if asked('FROSTLINE_TEST_NEWEST_GO', GUARD_SUITE, suites, files):   # 64 MB once
            what, host = 'the newest Go', gate.host_name()
            out['FROSTLINE_TEST_NEWEST_GO'] = str(gate.install(
                cache, f'go{NEWEST_GO}-{host}', f'https://go.dev/dl/go{NEWEST_GO}.{host}.tar.gz', NEWEST_GO_SUMS[host], 'go') / 'bin')
        # the Go gate's own binary, for the test that plants a nil dereference in each module it checks: 10 s, so not in every Python part
        if asked('FROSTLINE_TEST_NILAWAY', CI_SUITE, suites, files):
            what = 'nilaway'
            out['FROSTLINE_TEST_NILAWAY'] = str(gate.install_nilaway(cache, gate.host_name(), dict(
                env, PATH=str(go) + os.pathsep + env.get('PATH', os.defpath), GOTOOLCHAIN='local', GOENV='off', GOWORK='off')))
        if CI_SUITE in suites:   # the export's pinned gitleaks: test_secret_scan_workflow runs it on each named file's allowlist
            what = 'the pinned export scanners'
            out['FROSTLINE_EXPORT_SCANNERS'] = export_scanners()
        if platform.system() == 'Linux':
            what = 'bubblewrap (bwrap)'
            if not shutil.which('bwrap'):
                raise Missing('install the bubblewrap package')
            if REVIEW_SUITE in suites:   # review/tests/test_live.py loads the real CanvasKit under live.py's CSP in Chrome
                what = 'headless Chrome'
                out['FROSTLINE_CHROME'] = str(chrome_shell(cache, gate.host_name()))
                what = 'the pinned CanvasKit'
                out['FROSTLINE_TEST_CANVASKIT'] = str(canvaskit(cache, env))
            if MSL_SUITE in suites:
                what = 'the msl tools'
                tools = msl(cache, env)
                out.update(FLMSL_PLUGIN=str(tools / 'flmsl-plugin.so'), FLMSL_DIAG_MERGER=str(tools / 'merge-diagnostics'),
                           FL_METAL_IRTIME=str(tools / 'irtime'), FL_METAL_RUNKERNEL=str(tools / 'runkernel'),
                           VK_DRIVER_FILES=str(LAVAPIPE))
    except (Missing, OSError, ValueError, KeyError, subprocess.SubprocessError, SystemExit) as error:
        raise Missing(f'required test tool {what}: {error}') from error
    return out
