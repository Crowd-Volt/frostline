"""The tools the test suites need that a bare Linux runner does not have: Go, node, the Code Mode worker, for the canon/ci
suite the Go gate's nilaway and the export's pinned gitleaks and trufflehog, for the review suite headless Chrome and the
pinned CanvasKit, and, for the msl suite, the Metal shader compiler's tools built from this tree (its LLVM pass plugin, its diagnostics merger, and irtime and
mslrun on a host build of Indium with this tree's patch series).

pr_check puts them on every test process's PATH and environment, so a test never skips (or passes without running) for want of
one. Each is pinned, checked against a digest and kept in the Go gate's cache (canon/go/tools/check.py): a runner needs no
installation step and cannot drift from the build's toolchain. A tool that cannot be had stops the check (CANNOT RUN).
"""
import hashlib
import importlib.util
import os
import platform
import shutil
import stat
import subprocess
import tempfile
import urllib.request
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
WORKER_SOURCE = REPO / 'canon/stack/tools/goru-worker'
NODE = '24.22.1'
# The .tar.gz digests of https://nodejs.org/dist/v24.22.1/SHASUMS256.txt
NODE_SUMS = {
    'darwin-arm64': '89c682593d76cd44233fa53b1563264e7de9cbb189cad169135c5b4fadfbc0a7',
    'darwin-x64': 'd132557e7ee2b85af08b0c8c34338e65c6430f2238d01f727728ef42dc83b035',
    'linux-arm64': '33c37be234ba8bee041961047b19160f4d7d0f164e8e246f78bdd10feff148b3',
    'linux-x64': 'eb6728e77c576a35162c122c45ccadf224d89ff00abc8dae46cc2897c6002d7c',
}
# Chrome for Testing's headless shell, as Playwright's CDN mirrors it (the runners are linux-arm64, where Google ships no
# Chrome): the review suite's tests load the real CanvasKit under live.py's CSP in it. The .zip digests, taken at the pin.
CHROME_SHELL = '160.0.8195.19'
CHROME_SHELL_SUMS = {
    'linux-arm64': 'ed459b696ed0f854e19facbd7f231b2282f1d707fe0c48d153e8ba4e872c846b',
    'linux-amd64': '0809928b7d89fff5fbb0f135afd93b950be8d4260631eda83f9ab7bda23e5e2b',
}
CHROME_SHELL_DIRS = {'linux-arm64': 'linux-arm64', 'linux-amd64': 'linux64'}
# the CanvasKit live.py pins (review/live/live.py CANVASKIT_SHA256): canvaskit-wasm's npm tarball, whose bin/ holds the two
CANVASKIT_NPM = '0.42.0'
CANVASKIT_NPM_SUM = 'ba667f46830ac2a70c6d76ab2c1ac790b0d15a2bf6ed2c842ce97231478b1f80'
REVIEW_SUITE = 'review'
PROVIDED = 'FROSTLINE_PR_CHECK_TOOLS'   # set once provided: a check that a test starts inherits the tools and fetches nothing

METAL = REPO / 'runtime/indium-metal'
MSL_SUITE = 'runtime/indium-metal/msl'
CI_SUITE = 'canon/ci'
STACK_SUITE = 'canon/stack/tools'
INDIUM_URL = 'https://github.com/darlinghq/indium'
INDIUM_BASE = '15e3a7ba071f2ffc4df542a6e7c76783fd350441'   # runtime/indium-metal/UPSTREAM.md
LLVM = '19'
# What the msl tests run: the LLVM 19 toolchain and development files, spirv-val, and lavapipe (Mesa's CPU Vulkan driver) for
# the kernels mslrun executes. The check runners have these packages; a box without them cannot run the suite.
MSL_PACKAGES = (f'clang-{LLVM} llvm-{LLVM}-dev libclang1-{LLVM} spirv-tools cmake ninja-build libvulkan-dev '
                'mesa-vulkan-drivers')
LAVAPIPE = Path('/usr/share/vulkan/icd.d/lvp_icd.json')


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


def chrome_shell(cache, host):
    """-> the pinned headless Chrome's binary, unpacked once into the cache (a .zip, so not the gate's tar install)"""
    name = f'chrome-headless-shell-{CHROME_SHELL}-{host}'
    target = cache / name
    binary = target / 'chrome-headless-shell'
    if binary.is_file():
        mark_used(target)
        return binary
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
    return binary


def canvaskit(gate, cache):
    """-> the folder holding the pinned canvaskit.js and canvaskit.wasm (the npm package's bin/)"""
    name = f'canvaskit-wasm-{CANVASKIT_NPM}'
    folder = gate.install(cache, name, f'https://registry.npmjs.org/canvaskit-wasm/-/{name}.tgz', CANVASKIT_NPM_SUM, 'package')
    # live.py takes CanvasKit only from a folder nobody else may write (the tar's folders come with this process's umask)
    for path in (folder, folder / 'bin'):
        path.chmod(0o755)
    for name in ('canvaskit.js', 'canvaskit.wasm'):
        (folder / 'bin' / name).chmod(0o644)
    return folder / 'bin'


def worker(cache, go, env):
    """The goru worker built from this tree, its digest pin and its probe binary -> the folder holding the three."""
    key = hashlib.sha256(f'{go}\0'.encode() + b''.join(
        p.name.encode() + b'\0' + p.read_bytes() + b'\0' for p in sorted(WORKER_SOURCE.iterdir()) if p.is_file())).hexdigest()[:16]
    target = cache / f'goru-{key}'
    if target.is_dir():
        return mark_used(target)
    print('PR-CHECK tools: build the Code Mode worker', flush=True)
    with tempfile.TemporaryDirectory(prefix='.goru-', dir=cache) as tmp:
        built = Path(tmp) / 'out'
        built.mkdir()
        run = subprocess.run(['bash', str(WORKER_SOURCE / 'build.sh'), str(built / 'frostline-goru')], timeout=900,
                             capture_output=True, text=True, errors='replace',
                             env=dict(env, FROSTLINE_GORU_TEST_BINARY=str(built / 'goru.test'),
                                      PATH=str(go) + os.pathsep + env.get('PATH', ''), GOTOOLCHAIN='local'))
        if run.returncode:
            raise Missing('the Code Mode worker did not build: ' + run.stderr.strip()[-600:])
        digest = hashlib.sha256((built / 'frostline-goru').read_bytes()).hexdigest()
        (built / 'frostline-goru.sha256').write_text(digest + '\n')
        try:
            built.rename(target)   # whole or not at all: a check running beside this one never sees half of it
        except OSError:
            if not target.is_dir():
                raise
    return target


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


def msl(cache, env):
    """The msl suite's tools built from this tree -> the folder holding flmsl-plugin.so, merge-diagnostics, irtime and mslrun.
    Keyed by everything they are built from, so a change to the patch series, the plugin or the test programs rebuilds them."""
    missing = [t for t in (f'clang++-{LLVM}', f'llvm-config-{LLVM}', f'opt-{LLVM}', 'spirv-val', 'cmake', 'ninja', 'git')
               if not shutil.which(t)]
    if missing or not LAVAPIPE.is_file():
        raise Missing(f'{", ".join(missing + ([] if LAVAPIPE.is_file() else ["lavapipe"]))} '
                      f'(get it: sudo apt-get install -y {MSL_PACKAGES})')
    config = f'llvm-config-{LLVM}'
    msl_dir, tests = METAL / 'msl', METAL / 'msl/tests'
    patches = sorted((METAL / 'indium-patches').glob('*.patch'))
    astc = METAL / 'third_party/astcenc'
    inputs = [*patches, *sorted(astc.iterdir()), msl_dir / 'flmsl-plugin.cpp', msl_dir / 'merge-diagnostics.cpp',
              tests / 'irtime.cpp', tests / 'mslrun.cpp']
    version = _run([config, '--version'], env=env).strip()
    key = hashlib.sha256(f'{INDIUM_BASE}\0{version}\0'.encode() + Path(__file__).read_bytes() + b'\0' + b''.join(
        str(p.relative_to(METAL)).encode() + b'\0' + p.read_bytes() + b'\0' for p in inputs if p.is_file())).hexdigest()[:16]
    target = cache / f'msl-{key}'
    if target.is_dir():
        return mark_used(target)
    print('PR-CHECK tools: build the msl tools (Indium with the patch series, irtime, mslrun, the plugin)', flush=True)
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
        include = ['-I', str(src / 'include'), '-I', str(src / 'private-include')]
        rpath = [f'-Wl,-rpath,{target}']   # where the libraries end up; libindium finds libiridium there by its own rpath
        for lib in ('libindium.so', 'libiridium.so'):
            shutil.copy2(build / lib, built / lib)
        _run([cxx, '-std=c++20', '-O2', *include, str(tests / 'irtime.cpp'), '-L', str(built), *rpath, '-liridium',
              '-o', str(built / 'irtime')], env=env, what='irtime', tree=True)
        _run([cxx, '-std=c++20', '-O2', *include, str(tests / 'mslrun.cpp'), '-L', str(built), *rpath, '-lindium', '-lpthread',
              '-o', str(built / 'mslrun')], env=env, what='mslrun', tree=True)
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


def provide(env, suites=()):
    """-> the test environment with the tools in it (the msl tools when SUITES has the msl suite). Raises Missing, or Broken when
    this tree's own tool sources do not apply or build."""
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
        if CI_SUITE in suites:   # the Go gate's own binary, for the test that plants a nil dereference in each module it checks
            what = 'nilaway'
            out['FROSTLINE_TEST_NILAWAY'] = str(gate.install_nilaway(cache, gate.host_name(), dict(
                env, PATH=str(go) + os.pathsep + env.get('PATH', os.defpath), GOTOOLCHAIN='local', GOENV='off', GOWORK='off')))
        if CI_SUITE in suites:   # the export's pinned gitleaks: test_secret_scan_workflow runs it on each named file's allowlist
            what = 'the pinned export scanners'
            out['FROSTLINE_EXPORT_SCANNERS'] = export_scanners()
        if platform.system() == 'Linux':   # the worker's jail is Linux only
            what = 'bubblewrap (bwrap)'
            if not shutil.which('bwrap'):
                raise Missing('install the bubblewrap package')
            what = 'the Code Mode worker'
            built = worker(cache, go, env)
            out.update(FROSTLINE_TEST_GORU=str(built / 'frostline-goru'), FROSTLINE_TEST_GORU_PROBE=str(built / 'goru.test'))
            if REVIEW_SUITE in suites:   # review/tests/test_live.py loads the real CanvasKit under live.py's CSP in Chrome
                what = 'headless Chrome'
                out['FROSTLINE_CHROME'] = str(chrome_shell(cache, gate.host_name()))
                what = 'the pinned CanvasKit'
                out['FROSTLINE_TEST_CANVASKIT'] = str(canvaskit(gate, cache))
            if MSL_SUITE in suites:
                what = 'the msl tools'
                tools = msl(cache, env)
                out.update(FLMSL_PLUGIN=str(tools / 'flmsl-plugin.so'), FLMSL_DIAG_MERGER=str(tools / 'merge-diagnostics'),
                           FL_METAL_IRTIME=str(tools / 'irtime'), FL_METAL_MSLRUN=str(tools / 'mslrun'),
                           VK_ICD_FILENAMES=str(LAVAPIPE))
    except (Missing, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        raise Missing(f'required test tool {what}: {error}') from error
    return out
