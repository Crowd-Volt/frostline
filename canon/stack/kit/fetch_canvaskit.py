#!/usr/bin/env python3
"""Make CACHE/canvaskit (the CanvasKit the live canvas draws device scenes with): our own Skia build, pinned by sha256.

  fetch_canvaskit.py CACHE [--release-repo OWNER/NAME] [--build-in DIR]
                                            keep CACHE/canvaskit when it holds the pinned files, else take them from a release of
                                            OWNER/NAME (gh reads it), else (with --build-in) build them in a new folder in DIR,
                                            removed after
  fetch_canvaskit.py CACHE --from DIR       take them from DIR (a copy of a build, or of a release's assets)
  fetch_canvaskit.py CACHE --build SKIA     build them: SKIA is a Skia checkout folder, cloned there when missing

CACHE is the kit build's inputs `cache` folder; make_kit412.py puts canvaskit/ into the kit as stack/canvaskit/, beside
canvaskit-NOTICES.txt (the licences of everything canvaskit.wasm links: stack/legal/THIRD-PARTY-NOTICES names them).

The files are canvaskit.js and canvaskit.wasm as Skia's modules/canvaskit/compile.sh makes them at SKIA_COMMIT (the
canvaskit-wasm 0.42.0 release) with FLAGS: Ganesh on WebGL, paths, images (PNG, JPEG, WebP and GIF decode), gradients,
shaders and image, colour and mask filters. No text, paragraph, Skottie, path ops, SKP or effect serialization, Canvas2D
emulation, matrix helpers or image encoders: about half the npm build's bytes, which is most of a cold first visit's time
on a slow link. The build is reproducible (clean builds in two checkouts on x86_64 and one on arm64 Linux give the pinned
bytes): the wasm holds source paths relative to its build folder, so that folder is always SKIA/out/canvaskit-frostline.
It takes about 6 min
and up to 9 GB of build tree, so it runs once per pinned Skia commit, never per kit: the kit build reads CACHE/canvaskit, and
when that is missing the files come from a release of the repository --release-repo names, where the canary attached them
beside the kit (SHA256SUMS lists them; it is not signature-checked here, and needs not be: what protects the files is that
each must have its pin in FILES), and when no release has them yet (the first canary after a new pin) the canary builds them
once with --build-in. Whichever route, each file's sha256 is checked against FILES; on any difference nothing is written.

What the build runs is pinned too: Skia by commit and its git dependencies by the commits its DEPS names; gn, ninja,
emscripten and node (TOOLCHAIN) and the JRE by sha256, each fetched and checked here and put where Skia's scripts and emsdk
look first, because they check none of them; emscripten's own npm packages by the integrity hashes of the
package-lock.json in its checked archive. Skia's bin/fetch-gn and bin/fetch-ninja are replaced for the build by stubs that
fetch nothing; the build stops when the checkout's DEPS or emsdk name another ninja, emscripten or node than ours (before
emsdk install), and when emsdk's downloads/ holds anything but the two checked archives after it installs (SEC-3368 FU1,
SEC-3413 FU-1). Every download has the build's deadline as a whole, not only per read. The release route's
gh calls each have a time limit, past which their whole process group is stopped. Every step runs in a process group of its own that ends with it, on BUILD_SECONDS
and when this process dies (keep_group), so a stopped build leaves nothing running. The kit is the only place the browser's copy comes from: live.py serves it, checked against FILES
again at its start, and nothing reaches out for it while serving.
"""
import argparse
import ctypes
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

SKIA_URL = 'https://skia.googlesource.com/skia.git'
SKIA_COMMIT = '66108990f8f6edbfe9650d7023b5cf1154d71910'   # "[canvaskit] Update metadata for 0.42.0", 2026-08-19
EMSDK = '4.0.7'   # what Skia's bin/activate-emsdk installs at SKIA_COMMIT; installed here by name: that script skips arm64
# emsdk 4.0.7 has no native Closure Compiler for arm64 Linux and runs its Java one there: a pinned JRE, for the build only
# (never shipped), gives the same canvaskit.js (MEASURED on lab 12: the pinned pair, byte for byte)
JRE_URL = ('https://github.com/adoptium/temurin21-binaries/releases/download/jdk-21.0.13.1%2B2/'
           'OpenJDK21U-jre_aarch64_linux_hotspot_21.0.13.1_2.tar.gz')
JRE_SHA256 = '52bc58323d9266538a6361a3cf8365fc1186dd9510d7f33f623681c4aabb7e72'
JRE_MAX = 128 << 20
# compile.sh's switches; everything else is its release build (skia_canvaskit_enable_rt_shader is on in compile.sh itself)
FLAGS = ('no_skottie', 'no_font', 'no_paragraph', 'no_pathops', 'no_canvas', 'no_matrix', 'no_skp_serialization',
         'no_effects_deserialization', 'no_encode_png', 'no_encode_jpeg', 'no_encode_webp')
# the build's two files; review/live/live.py pins the same two (a test holds them equal)
FILES = {
    'canvaskit.js': 'eb852eb9fcd78bae40c78b73d0a91932abe6e1b89e486427ea99a120a60c0546',
    'canvaskit.wasm': '160f316c8d870681d66c046d939e18acba5d4cc8a5891960435c45662a3d27d3',
}
# what the build downloads and runs besides Skia's git dependencies and the JRE, by machine: Skia's bin/fetch-gn and
# bin/fetch-ninja and emsdk check none of them, so each is fetched here, checked, and put where they look first
GN = 'git_revision:b2afae122eeb6ce09c52d63f67dc53fc517dbdc8'   # bin/fetch-gn at SKIA_COMMIT
NINJA = 'version:2@1.12.1.chromium.4'   # DEPS ninja_version at SKIA_COMMIT
EMSCRIPTEN = 'ef4e9cedeac3332e4738087567552063f4f250d3'   # EMSDK's release in emsdk's emscripten-releases-tags.json
NODE = '20.18.0'   # the node emsdk's sdk for EMSDK uses (its sums are nodejs.org's own SHASUMS256)
CIPD = 'https://chrome-infra-packages.appspot.com/dl/'
BUILDS = 'https://storage.googleapis.com/webassembly/emscripten-releases-builds/'
TOOLCHAIN = {
    'x86_64': {
        'gn': (CIPD + 'gn/gn/linux-amd64/+/' + GN, '6a3bfc53d825bccac5e5b4b7bdcc10ce9396a04a689ac684ec3308ca5c7f3d9c'),
        'ninja': (CIPD + 'infra/3pp/tools/ninja/linux-amd64/+/' + NINJA,
                  '3f1f1cc0f69a1bcfdf67fb6c2bc7419b1dd812bb8d0e79afa9bfa8a3553b5082'),
        'emscripten': (BUILDS + 'linux/%s/wasm-binaries.tar.xz' % EMSCRIPTEN,
                       '60079078b1ecc4e96ab01c4189aceeff9049a1bb2544123295e9841b91a9410d'),
        'node': (BUILDS + 'deps/node-v%s-linux-x64.tar.xz' % NODE,
                 '4543670b589593f8fa5f106111fd5139081da42bb165a9239f05195e405f240a'),
    },
    'aarch64': {
        'gn': (CIPD + 'gn/gn/linux-arm64/+/' + GN, '376e1358ded109d955b8eb55ba2a7dec0e95ab1f8dfe0e18011e06eed78a011f'),
        'ninja': (CIPD + 'infra/3pp/tools/ninja/linux-arm64/+/' + NINJA,
                  '467bb097b2a0d343b13ec8bf158354b6cd54fbbd57d117967d1cb832da41e6c5'),
        'emscripten': (BUILDS + 'linux/%s/wasm-binaries-arm64.tar.xz' % EMSCRIPTEN,
                       'caa10ae2d2b01eb290957e96636f0a6861e7305c8d991c762379542208415793'),
        'node': (BUILDS + 'deps/node-v%s-linux-arm64.tar.xz' % NODE,
                 'a9ce85675ba33f00527f6234d90000946c0936fb4fca605f1891bb5f4fe6fb0a'),
    },
}
TOOL_MAX = 512 << 20   # a download larger than this is not the pinned archive (the largest is ~300 MB)
BUILD_SECONDS = 3000   # the whole build, every step together; past it the step's process group is stopped
# bin/fetch-gn and bin/fetch-ninja in the build's checkout: Skia's own download gn and ninja (ninja whenever DEPS names
# another version than bin/ninja.version) and check nothing, and compile.sh and git-sync-deps run them
FETCH_STUBS = ('bin/fetch-gn', 'bin/fetch-ninja')
FETCH_STUB = '''#!/usr/bin/env python3
# Put here by canon/stack/kit/fetch_canvaskit.py in place of Skia's own bin/fetch-%(tool)s, which downloads %(tool)s and
# checks nothing: %(paths)s hold the %(tool)s of a checked archive. Nothing is fetched; a %(tool)s that is not that one
# stops the build.
import hashlib, os, sys
os.chdir(os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir))
for path in %(paths)r:
    with open(path, 'rb') as f:
        if hashlib.sha256(f.read()).hexdigest() != %(sha)r:
            sys.exit('fetch-%(tool)s: %%s is not the checked %(tool)s' %% path)
'''
GH_SECONDS = 120   # one gh call that lists the releases or fetches a release's SHA256SUMS (SEC-3368 FU4)
GH_DOWNLOAD_SECONDS = 900   # gh fetching the pinned files of a release (~8 MB), its whole process group stopped past it
MAX_FILE = 64 << 20   # a file larger than this is not the pinned file: refused before it is read
RELEASES = 20   # the newest releases looked at for them


def sha(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


def check(folder):
    """FOLDER holds exactly the pinned files, each of its pinned sha256; a SystemExit names the first that differs."""
    folder = Path(folder)
    if not folder.is_dir():
        raise SystemExit('fetch_canvaskit: no %s: run kit/fetch_canvaskit.py CACHE' % folder)
    names = sorted(p.name for p in folder.iterdir())
    if names != sorted(FILES):
        raise SystemExit('fetch_canvaskit: %s holds %s, not %s' % (folder, names, sorted(FILES)))
    for name, want in FILES.items():
        if sha(folder / name) != want:
            raise SystemExit('fetch_canvaskit: %s/%s is not the pinned file (sha256 %s)' % (folder, name, want))
    return folder


def canvaskit_dir(cache):
    """CACHE/canvaskit, checked: what make_kit412.py puts into the kit"""
    return check(Path(cache) / 'canvaskit')


def take(cache, source):
    """Copy the pinned files from SOURCE (a folder that may hold others too) to CACHE/canvaskit, each checked; a regular
    file only. On any refusal CACHE/canvaskit is left as it was."""
    source, target = Path(source), Path(cache) / 'canvaskit'
    with tempfile.TemporaryDirectory(prefix='canvaskit-', dir=str(Path(cache))) as scratch:
        made = Path(scratch) / 'canvaskit'
        made.mkdir()
        for name in FILES:
            src = source / name
            if src.is_symlink() or not src.is_file() or src.stat().st_size > MAX_FILE:
                raise SystemExit('fetch_canvaskit: %s is not a regular file of the pinned size' % src)
            shutil.copyfile(src, made / name)
            (made / name).chmod(0o644)
        check(made)
        # the checked files replace the old ones; not atomic: a crash between the two steps leaves no canvaskit/, and the
        # next run makes it again
        if target.exists():
            shutil.rmtree(target)
        made.rename(target)
    return target


def run(argv, cwd=None, env=None, deadline=None, log=None):
    """Run ARGV under a keeper (keep_group) that leads a process group of its own: the whole group is stopped past DEADLINE
    (a time.monotonic()), on any exception here, and when this process dies. A step that fails stops the build."""
    keeper = subprocess.Popen([sys.executable, '-B', str(Path(__file__).resolve()), '--keep-group', str(os.getpid()), '--',
                               *map(str, argv)], cwd=cwd, env=env, start_new_session=True, stdout=log,
                              stderr=subprocess.STDOUT if log else None)
    try:
        rc = keeper.wait(None if deadline is None else max(0.0, deadline - time.monotonic()))
    except subprocess.TimeoutExpired:
        end_group(keeper)
        raise SystemExit('fetch_canvaskit: %s ran past the build\'s deadline: stopped, with its whole process group'
                         % ' '.join(map(str, argv[:3]))) from None
    except BaseException:
        end_group(keeper)
        raise
    if rc:
        raise SystemExit('fetch_canvaskit: %s exited %d' % (' '.join(map(str, argv[:3])), rc))


def end_group(keeper):
    """Stop KEEPER's process group: its pgid is its pid (it leads a new session), and it is not reaped yet, so the pid is
    still that group's"""
    try:
        os.killpg(keeper.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    keeper.wait()


def keep_group(parent, argv):
    """--keep-group PARENT -- ARGV, as run() starts it: the leader of a new process group, it runs ARGV in that group and
    stops the whole group (its own pgid, with SIGKILL) when PARENT dies (PR_SET_PDEATHSIG) or when it is told to stop."""
    if os.getpgrp() != os.getpid():   # never signal a group it does not lead
        raise SystemExit('fetch_canvaskit: --keep-group must lead a process group of its own')

    def stop(*_):
        os.killpg(os.getpid(), signal.SIGKILL)
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, stop)
    ctypes.CDLL(None, use_errno=True).prctl(1, signal.SIGTERM)   # PR_SET_PDEATHSIG: SIGTERM when PARENT goes
    if os.getppid() != parent:   # it went before that was set
        stop()
    return subprocess.Popen(argv).wait()


def machine():
    m = platform.machine().lower()
    return {'amd64': 'x86_64', 'arm64': 'aarch64'}.get(m, m)


def fetch_checked(url, want, dest, most=TOOL_MAX, deadline=None):
    """Download URL to DEST, refused (and removed) unless it is at most MOST bytes and its sha256 is WANT -> DEST. Past
    DEADLINE (a time.monotonic(); by default 300 s a read and no end) it stops, the part removed."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    part = dest.with_name(dest.name + '.part')
    h, size = hashlib.sha256(), 0

    def left():
        if deadline is None:
            return 300
        if time.monotonic() >= deadline:
            raise SystemExit('fetch_canvaskit: %s ran past the build\'s deadline' % url)
        return max(1.0, min(300.0, deadline - time.monotonic()))
    try:
        with urllib.request.urlopen(url, timeout=left()) as r, open(part, 'wb') as f:
            for block in iter(lambda: r.read(1 << 20), b''):
                left()
                size += len(block)
                if size > most:
                    raise SystemExit('fetch_canvaskit: %s is larger than %d bytes, not the pinned one' % (url, most))
                h.update(block)
                f.write(block)
        if h.hexdigest() != want:
            raise SystemExit('fetch_canvaskit: %s is not the pinned one (sha256 %s, not %s)' % (url, h.hexdigest(), want))
    except BaseException:
        part.unlink(missing_ok=True)
        raise
    part.rename(dest)
    return dest


def unzip_one(archive, name, dest):
    """the member NAME of the zip ARCHIVE, written to DEST as an executable -> DEST"""
    with zipfile.ZipFile(archive) as z:
        try:
            data = z.read(name)
        except KeyError:
            raise SystemExit('fetch_canvaskit: %s holds no %s' % (archive, name)) from None
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.unlink(missing_ok=True)
    dest.write_bytes(data)
    dest.chmod(0o755)
    return dest


def put_gn(skia, pins, deadline=None):
    """bin/gn (and depot_tools' third_party/gn/gn) from the checked archive, and a bin/fetch-gn that fetches nothing and
    stops the build unless they are that gn"""
    archive = fetch_checked(*pins['gn'], skia / 'out' / 'toolchain' / 'gn.zip', deadline=deadline)
    gn = unzip_one(archive, 'gn', skia / 'bin' / 'gn')
    unzip_one(archive, 'gn', skia / 'third_party' / 'gn' / 'gn')
    stub(skia, 'gn', ('bin/gn', 'third_party/gn/gn'), sha(gn))


def stub(skia, tool, paths, digest):
    (skia / 'bin' / ('fetch-' + tool)).write_text(FETCH_STUB % {'tool': tool, 'paths': paths, 'sha': digest})


def emsdk_downloads(skia, pins):
    """{path in emsdk's downloads/ folder: (url, sha256)}: emscripten's and node's archives by the names emsdk gives them"""
    downloads = skia / 'third_party' / 'externals' / 'emsdk' / 'downloads'
    return {downloads / (prefix + pins[name][0].rsplit('/', 1)[1]): pins[name]
            for name, prefix in (('emscripten', EMSCRIPTEN + '-'), ('node', ''))}


def put_ninja_and_emsdk(skia, pins, deadline=None):
    """third_party/ninja/ninja from the checked archive with a bin/fetch-ninja that fetches nothing and stops the build
    unless it is that ninja, and emsdk's two archives in its downloads/ folder by the names it gives them (it reuses a file
    there when EMSDK_KEEP_DOWNLOADS is set)"""
    ninja = unzip_one(fetch_checked(*pins['ninja'], skia / 'out' / 'toolchain' / 'ninja.zip', deadline=deadline), 'ninja',
                      skia / 'third_party' / 'ninja' / 'ninja')
    stub(skia, 'ninja', ('third_party/ninja/ninja',), sha(ninja))
    for path, (url, want) in emsdk_downloads(skia, pins).items():
        fetch_checked(url, want, path, deadline=deadline)


def expect_our_pins(skia, pins):
    """SEC-3368 FU1: the checkout's DEPS must name our ninja, and its emsdk our emscripten for EMSDK and our node (by
    version and, for this machine, by file: PINS'). Our fetch stubs and downloads/ files stand in for theirs only then; on a
    pin bump that left one behind, the build stops here, before emsdk install could fetch or run anything."""
    found = re.findall(r"'ninja_version':\s*'(\S+)'", (skia / 'DEPS').read_text())   # as Skia's bin/fetch-ninja reads it
    if found != [NINJA]:
        raise SystemExit('fetch_canvaskit: DEPS at %s names ninja %s, not the pinned %s: pin what it names (NINJA, '
                         'TOOLCHAIN)' % (SKIA_COMMIT[:12], found, NINJA))
    tags = skia / 'third_party' / 'externals' / 'emsdk' / 'emscripten-releases-tags.json'
    named = json.loads(tags.read_text()).get('releases', {}).get(EMSDK)
    if named != EMSCRIPTEN:
        raise SystemExit('fetch_canvaskit: emsdk at %s names emscripten %s for %s, not the pinned %s: pin what it names '
                         '(EMSCRIPTEN, TOOLCHAIN)' % (SKIA_COMMIT[:12], named, EMSDK, EMSCRIPTEN))
    arch = {'x86_64': 'x86_64', 'aarch64': 'arm64'}.get(machine())
    try:   # the releases sdk for 64-bit Linux, and the node tool emsdk installs for this machine
        manifest = json.loads((skia / 'third_party' / 'externals' / 'emsdk' / 'emsdk_manifest.json').read_text())
        uses = [sdk['uses'] for sdk in manifest['sdks'] if sdk.get('version') == 'releases-%releases-tag%'
                and sdk.get('bitness') == 64 and sdk.get('os') == 'linux']
        files = [t.get('linux_url') for t in manifest['tools'] if t.get('id') == 'node' and t.get('version') == NODE
                 and t.get('bitness') == 64 and t.get('arch') == arch]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        raise SystemExit('fetch_canvaskit: emsdk at %s has no readable emsdk_manifest.json: %s' % (SKIA_COMMIT[:12], e)) from None
    if len(uses) != 1 or 'node-%s-64bit' % NODE not in uses[0] or files != [pins['node'][0].rsplit('/', 1)[1]]:
        raise SystemExit('fetch_canvaskit: emsdk at %s installs node %s (%s), not the pinned %s (%s): pin what it names '
                         '(NODE, TOOLCHAIN)' % (SKIA_COMMIT[:12], uses, files, NODE, pins['node'][0].rsplit('/', 1)[1]))


def expect_only_checked_downloads(skia, pins):
    """SEC-3368 FU1: after emsdk install its downloads/ folder holds the two checked archives and nothing else. Another
    file there is one emsdk fetched itself, unchecked: the build stops before activate and compile.sh run it."""
    want = {path.name: digest for path, (_, digest) in emsdk_downloads(skia, pins).items()}
    folder = next(iter(emsdk_downloads(skia, pins))).parent
    got = {p.name: (sha(p) if p.is_file() and not p.is_symlink() else 'not a file') for p in folder.iterdir()}
    if got != want:
        raise SystemExit('fetch_canvaskit: emsdk downloads/ holds %s, not only the checked %s' % (sorted(got), sorted(want)))


def build(skia, deadline=None):
    """Build the files from Skia at SKIA_COMMIT in the checkout SKIA (cloned there when it is missing) -> the folder they are
    in, SKIA/out/canvaskit-frostline. Needs git, python3 and network for Skia's pinned dependencies and TOOLCHAIN (and on
    arm64, the pinned JRE); about 6 min on x86_64 Linux, the same bytes on arm64. Every step stops at DEADLINE (by default
    BUILD_SECONDS from now)."""
    deadline = time.monotonic() + BUILD_SECONDS if deadline is None else deadline
    pins = TOOLCHAIN.get(machine())
    if pins is None:
        raise SystemExit('fetch_canvaskit: no pinned toolchain for %s (TOOLCHAIN)' % machine())
    skia = Path(skia).resolve()
    if not skia.exists():
        run(['git', 'clone', '--filter=blob:none', '--no-checkout', SKIA_URL, str(skia)], deadline=deadline)
    run(['git', '-C', str(skia), '-c', 'gc.auto=0', 'fetch', '--filter=blob:none', 'origin', SKIA_COMMIT], deadline=deadline)
    run(['git', '-C', str(skia), '-c', 'advice.detachedHead=false', 'checkout', '--detach', SKIA_COMMIT], deadline=deadline)
    try:
        put_gn(skia, pins, deadline=deadline)   # before git-sync-deps, which runs bin/fetch-gn
        run([sys.executable, 'tools/git-sync-deps'], cwd=skia, env=dict(os.environ, GIT_SYNC_DEPS_SKIP_EMSDK='1'),
            deadline=deadline)
        expect_our_pins(skia, pins)
        put_ninja_and_emsdk(skia, pins, deadline=deadline)
        emsdk = skia / 'third_party' / 'externals' / 'emsdk' / 'emsdk.py'
        for step in ('install', 'activate'):
            run([sys.executable, str(emsdk), step, '--permanent', EMSDK], cwd=skia,
                env=dict(os.environ, EMSDK_KEEP_DOWNLOADS='1'), deadline=deadline)
            if step == 'install':
                expect_only_checked_downloads(skia, pins)
        out = skia / 'out' / 'canvaskit-frostline'
        env = dict(os.environ, BUILD_DIR=str(out))
        if machine() == 'aarch64':
            env['PATH'] = '%s%s%s' % (jre(skia / 'out' / 'jre', deadline), os.pathsep, env.get('PATH', ''))
        run(['./compile.sh', *FLAGS], cwd=skia / 'modules' / 'canvaskit', env=env, deadline=deadline)
    finally:   # the checkout's own fetch scripts back, so a later checkout of another commit is not refused
        subprocess.run(['git', '-C', str(skia), 'checkout', '--', *FETCH_STUBS], capture_output=True)
    return out


def jre(folder, deadline=None):
    """-> the bin folder of the pinned JRE in FOLDER, downloaded and checked first when it is not there yet"""
    folder = Path(folder)
    if not (folder / 'bin' / 'java').is_file():
        folder.mkdir(parents=True, exist_ok=True)
        archive = fetch_checked(JRE_URL, JRE_SHA256, folder.with_suffix('.tar.gz'), JRE_MAX, deadline=deadline)
        run(['tar', '-xzf', str(archive), '-C', str(folder), '--strip-components=1', '--no-same-owner'], deadline=deadline)
        archive.unlink()
    return folder / 'bin'


def gh(argv):
    """gh ARGV in a process group of its own, stdout and stderr captured; past GH_SECONDS the whole group is stopped and
    subprocess.TimeoutExpired raised"""
    p = subprocess.Popen(['gh', *argv], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        out, err = p.communicate(timeout=GH_SECONDS)
    except BaseException:
        try:
            os.killpg(p.pid, signal.SIGKILL)   # p is not reaped yet: its group id is still its own
        except ProcessLookupError:
            pass
        p.communicate()
        raise
    return subprocess.CompletedProcess(p.args, p.returncode, out, err)


def from_release(scratch, repo, releases=RELEASES):
    """-> a folder holding the pinned files from the newest of REPO's (OWNER/NAME) last RELEASES releases whose SHA256SUMS lists both with
    their pinned sha256, or None. gh reads the repository; a release that lists other bytes is passed over."""
    try:
        listed = gh(['release', 'list', '-R', repo, '-L', str(releases), '--json', 'tagName'])
    except OSError as e:   # no gh here
        print('fetch_canvaskit: gh could not run: %s' % e)
        return None
    except subprocess.TimeoutExpired:
        print('fetch_canvaskit: gh did not list %s releases in %d s' % (repo, GH_SECONDS))
        return None
    if listed.returncode:
        print('fetch_canvaskit: gh could not list %s releases: %s' % (repo, listed.stderr.strip()[:200]))
        return None
    for tag in [row['tagName'] for row in json.loads(listed.stdout or '[]')]:
        folder = Path(scratch) / tag.replace('/', '_')
        try:
            got = gh(['release', 'download', tag, '-R', repo, '-D', str(folder), '-p', 'SHA256SUMS'])
        except subprocess.TimeoutExpired:
            print('fetch_canvaskit: gh did not fetch the SHA256SUMS of %s in %d s' % (tag, GH_SECONDS))
            return None
        if got.returncode:
            continue
        rows = {}
        for line in (folder / 'SHA256SUMS').read_text().splitlines():
            digest, _, name = line.partition('  ')
            rows[name] = digest
        if any(rows.get(name) != want for name, want in FILES.items()):
            continue
        run(['gh', 'release', 'download', tag, '-R', repo, '-D', str(folder), *[a for n in FILES for a in ('-p', n)]],
            deadline=time.monotonic() + GH_DOWNLOAD_SECONDS)
        print('fetch_canvaskit: from release %s of %s' % (tag, repo))
        return folder
    print('fetch_canvaskit: none of the last %d releases of %s carries the pinned files' % (releases, repo))
    return None


def main(argv=None):
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] == ['--keep-group']:   # run() starts this; never by hand
        if len(argv) < 4 or argv[2] != '--' or not argv[1].isdigit():
            raise SystemExit('fetch_canvaskit: --keep-group PARENT -- ARGV')
        return keep_group(int(argv[1]), argv[3:])
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('cache', type=Path, help="the inputs' cache folder to write canvaskit/ into")
    how = ap.add_mutually_exclusive_group()
    how.add_argument('--from', dest='source', type=Path, help='a folder holding the pinned files')
    how.add_argument('--build', type=Path, metavar='SKIA', help='build the files in this Skia checkout (cloned when missing)')
    how.add_argument('--build-in', type=Path, metavar='DIR', help='when neither the cache nor a release holds the pinned files, '
                     'build them in a new folder in DIR, removed after')
    ap.add_argument('--release-repo', metavar='OWNER/NAME', help='the repository whose releases may carry the files (the canary '
                    'passes the one canon/ci/release.py publishes to); without it no release is asked')
    args = ap.parse_args(argv)
    if not args.cache.is_dir():
        raise SystemExit('fetch_canvaskit: %s is not a folder' % args.cache)
    if args.source:
        target = take(args.cache, args.source)
    elif args.build:
        target = take(args.cache, build(args.build))
    else:
        try:
            target = canvaskit_dir(args.cache)
            print('fetch_canvaskit: %s already holds the pinned files' % target)
        except SystemExit:
            target = fetch(args)
    print('canvaskit', 'skia', SKIA_COMMIT[:12], target, ' '.join('%s %s' % (n, h[:12]) for n, h in FILES.items()))
    return 0


def fetch(args):
    """CACHE/canvaskit from a release, else built in a new folder in --build-in (gone after, with its tree)"""
    with tempfile.TemporaryDirectory(prefix='canvaskit-dl-', dir=str(args.cache)) as scratch:
        source = from_release(scratch, args.release_repo) if args.release_repo else None
        if source is not None:
            return take(args.cache, source)
    if args.build_in is None:
        raise SystemExit('fetch_canvaskit: no pinned CanvasKit in %s or in a release: build it once with --build SKIA, or '
                         'copy it in with --from DIR' % args.cache)
    args.build_in.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='canvaskit-skia-', dir=str(args.build_in)) as tree:
        print('fetch_canvaskit: building Skia %s in %s (about 6 min, once per pin)' % (SKIA_COMMIT[:12], tree), flush=True)
        return take(args.cache, build(Path(tree) / 'skia'))


if __name__ == '__main__':
    sys.exit(main())
