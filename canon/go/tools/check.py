#!/usr/bin/env python3
"""Run the Go gate with pinned, cached tools on Linux and macOS."""

from concurrent.futures import ThreadPoolExecutor
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from urllib.request import urlopen

sys.path.insert(0, str(Path(__file__).resolve().parent))  # canon/ci loads this file by its path

import race_piece  # noqa: E402
import typescript  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
GO = '1.25.14'
GOLANGCI = '2.6.2'
# Executions per fuzz target (about 40,000 a second on an idle core pair): a PR gate (~1 s idle), the release check (~30 s idle),
# and the nightly `check.py fuzz` (~5 min idle, where long fuzzing belongs). The resident worker's target plays up to 2,000 calls an
# execution, 0.16 CPU ms (MEASURED 2026-12-23): that makes about 4 s, 2 min and 13 min, so it starts first (fuzz_modules).
FUZZ_EXECS = {'pr': 50_000, 'release': 1_500_000, 'nightly': 10_000_000}
# FROSTLINE_KIT_RELEASE=1 is the post-merge check's way to ask for the whole gate (every lane, pins and the jail's suite) on main,
# where pr_check's diff is empty; the release driver and preflight name a release (alpha-4.38.35). Only a named release fuzzes
# at the release count: the post-merge check paid 258 s for it on the check pool (6 targets, 1.5M each, 2026-12-11).
FULL_GATE_ONLY = '1'
# The lint lane and the test lane run at once only when the memory they can reach holds both. MEASURED 2026-11-26 on
# lab-check2 (arm64, 16 CPUs), each step alone, memory the kernel cannot reclaim (anon + shmem + kernel, 0.5 s samples):
# golangci-lint 2.10 GiB, nilaway 2.28 GiB, go test -race ./... 1.67 GiB, go-pins 0.11 GiB, go vet 0.29 GiB. The lint lane
# runs its two big steps one after the other, so the lanes together need about 2.3 + 1.7 + 0.1 = 4.1 GiB.
PARALLEL_NEEDS = int(4.5 * 2**30)
# Published checksums from go.dev/dl and the golangci-lint v2.6.2 release.
CHECKSUMS = {
    'linux-amd64': (
        'a21ae5633a269bcd7e90cf767e48225633795e99d831742cbf3397064fee7712',
        '499c864b5fd9841c4fa8e80b5e2be30f73f085cf186f1b111ff81a2783b7de12',
    ),
    'linux-arm64': (
        '9bf234ea70ffec9347fdf6b22ce4add51717d3386a38a441e8c8743fceb5eaee',
        'a2f9c6fe1800d0a6ba2a94ada95debe2c498a636ffc12308ee03022f97be1f33',
    ),
    'darwin-amd64': (
        'b09087a67d5792a8b0fcbf74212d62560c94ac8a8fd750ff920d8cb5f1e20118',
        'ad9ad19db485d224441a77453d2a18c009184408eea92ab479d3ee5c975889f8',
    ),
    'darwin-arm64': (
        '5b26c0b6f308240fca2614fb02f622cfcc8c0cc3b69c78bba4845489a4590259',
        '6164de2b9a9e6b4b8deea57c5072ada5d6d41bf5cca0b2f744e7b3d6e818fe0d',
    ),
}


def mark_used(target):
    """Mark a tool folder of the cache used now (its mtime): the check runner's janitor (canon/ci/pool_janitor.py) keeps the
    folders used lately and the two most recently used of each kind, and removes the rest."""
    try:
        os.utime(target)
    except OSError:
        pass
    return target


def install(cache, name, url, digest, archive_root):
    target = cache / name
    if target.is_dir():
        return mark_used(target)
    print(f'Go gate: install {name}', flush=True)
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        download = Path(tmp) / 'download.tar.gz'
        with urlopen(url, timeout=60) as source, download.open('wb') as output:
            shutil.copyfileobj(source, output)
        with download.open('rb') as archive:
            if hashlib.file_digest(archive, 'sha256').hexdigest() != digest:
                raise ValueError(f'checksum mismatch for {name}')
        with tarfile.open(download, 'r:gz') as archive:
            archive.extractall(tmp, filter='data')
        try:
            (Path(tmp) / archive_root).rename(target)
        except OSError:
            if not target.is_dir():
                raise
    return mark_used(target)   # an archive's folder keeps the mtime it was packed with (go1.25.14: 08-18)


def typescript_compiler(cache, host):
    """The pre-run type check's pinned compiler, unpacked as a kit ships it, for the tests that run it (Linux only)."""
    target = cache / f'tsc-{typescript.VERSION}-{host}'
    if not target.is_dir():
        scratch = Path(tempfile.mkdtemp(prefix='.tsc-', dir=cache))
        try:
            typescript.unpack(typescript.fetch(host, cache), scratch / 'frostline-tsc')
            try:
                scratch.rename(target)
            except OSError:
                if not target.is_dir():
                    raise
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
    return mark_used(target) / 'frostline-tsc'


def install_nilaway(cache, host, env):
    """The nilaway binary built from tools/go.mod, kept in the cache. The folder name holds every input of that build: the
    module graph (go.mod, and go.sum with its hashes), the Go version and the host."""
    inputs = b''.join((ROOT / 'tools' / name).read_bytes() + b'\0' for name in ('go.mod', 'go.sum'))
    key = hashlib.sha256(inputs + f'{GO} {host}'.encode()).hexdigest()[:16]
    target = cache / f'nilaway-{key}'
    if (target / 'nilaway').is_file():
        return mark_used(target) / 'nilaway'
    with tempfile.TemporaryDirectory(prefix='.nilaway-', dir=cache) as tmp:
        built = Path(tmp) / 'build'
        # Go checks every module against go.sum; -mod=readonly keeps go.mod as committed.
        run('go', '-C', ROOT / 'tools', 'install', 'go.uber.org/nilaway/cmd/nilaway',
            env=dict(env, GOBIN=str(built), GOFLAGS='-mod=readonly'))
        try:
            built.rename(target)   # whole or not at all: a gate running beside this one never sees half a binary
        except OSError:
            if not (target / 'nilaway').is_file():
                raise
    return target / 'nilaway'


def host_name():
    arch = {'x86_64': 'amd64', 'aarch64': 'arm64', 'arm64': 'arm64'}[platform.machine()]
    return f'{platform.system().lower()}-{arch}'


# go-pins.sh builds each pinned binary twice, the second time from a copy at another path with a Go build cache that is not the
# host's. A release train's check (FROSTLINE_KIT_RELEASE names a release) gives it an empty one, so every package compiles again;
# every other check keeps one (CACHE/pins-gocache), in which a package the change touched still compiles in both builds and the
# rest come from builds of the same sources it compared before. MEASURED 2026-12-13 on the 16-CPU pool runner, same tree:
# 228 CPU-s with an empty cache, 11 with a kept one, the same digests (Go trims its own cache: entries unused for 5 days).
PINS_CACHE = 'FROSTLINE_GO_PINS_CACHE'


def pins_env(env, cache):
    """The environment go-pins.sh runs with: an empty second cache for a release, else the kept one."""
    release = env.get('FROSTLINE_KIT_RELEASE') or ''
    if release and release != '1':
        return {k: v for k, v in env.items() if k != PINS_CACHE}
    return dict(env, **{PINS_CACHE: str(cache / 'pins-gocache')})


def cache_dir(env):
    """Where the pinned tools are kept (this gate's, and canon/ci/test_tools.py's)."""
    cache = Path(env.get('XDG_CACHE_HOME') or Path(env.get('HOME') or Path.home()) / '.cache') / 'frostline-go-gate'
    cache.mkdir(parents=True, exist_ok=True)
    return cache


def toolchain(cache):
    """The pinned Go toolchain's bin folder, downloaded and checked against its digest the first time."""
    host = host_name()
    url = f'https://go.dev/dl/go{GO}.{host}.tar.gz'
    return install(cache, f'go{GO}-{host}', url, CHECKSUMS[host][0], 'go') / 'bin'


def go_env(go):
    """The environment every go command of the gate runs in: the pinned toolchain at bin folder `go`, this module's vendor folder, and
    none of the caller's own Go settings. -trimpath keeps the checkout's folder out of what is compiled and out of the key Go keeps it under:
    without it each worktree of a machine compiled and kept every package, the vendored ones too, for itself. -count=1 belongs to it: Go keeps
    the answer of a passed test too, and now under one key for all folders. MEASURED 2026-12-23: a test that reads `../data.txt` through
    another program was red in the second folder, and `go test` said `ok (cached)` there."""
    env = dict(os.environ, PATH=str(go) + os.pathsep + os.environ['PATH'],
               GOTOOLCHAIN='local', GOENV='off', GOWORK='off', GOFLAGS='-mod=vendor -trimpath -count=1', CGO_ENABLED='1')
    for key in ('GOROOT', 'GOOS', 'GOARCH'):
        env.pop(key, None)
    return env


# How long a lint step waits for another golangci-lint run on the box (Steps.lint_lock): a whole lint of every module took
# 41-86 s on the check pool (2026-12-13), so 20 minutes is several of them queued.
GOLANGCI_LOCK_WAIT_S = 1200
LOCK_POLL_S = 1


class Steps:
    """Runs the gate's commands. With `buffered`, several run at once: each command's output is kept in a file and printed
    in one block when it ends, so the logs of two lanes never interleave. After a failure no further step starts."""

    def __init__(self, buffered=False):
        self.buffered = buffered
        self.failed = threading.Event()
        self.lock = threading.Lock()

    def __call__(self, *args, env, capture=False, cwd=None, tee=False, events=None):
        """Run one step. `capture`: return its output and print it only on a failure. `tee`: print it as a buffered step does
        (in one block when it ends) and return it too. `events`: a `go test` step, run with -json: what it says goes to EVENTS by
        the line, and the text EVENTS returns is printed and returned."""
        if Path(str(args[0])).name == 'golangci-lint' and args[1:2] == ('run',) and not self.failed.is_set():
            with self.lint_lock(env, " ".join(map(str, args))):
                return self.step(args[0], 'run', '--allow-parallel-runners', *args[2:], env=env, capture=capture, cwd=cwd, tee=tee)
        return self.step(*args, env=env, capture=capture, cwd=cwd, tee=tee, events=events)

    @contextlib.contextmanager
    def lint_lock(self, env, line):
        """golangci-lint's own lock, $TMPDIR/golangci-lint.lock as golangci-lint takes it, held while this run lints. Alone,
        golangci-lint exits 3 at once when another run on the box holds it ("parallel golangci-lint is running", 12-13/14: lanes'
        --lint failed whenever two linted together). Wait for it, at most GOLANGCI_LOCK_WAIT_S, saying so every minute; then
        golangci-lint runs with --allow-parallel-runners, the lock being this run's."""
        path = Path(env.get('TMPDIR') or tempfile.gettempdir()) / 'golangci-lint.lock'
        with open(path, 'a') as held:
            t0, next_say = time.monotonic(), 0.0
            while True:
                try:
                    fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    pass
                waited = time.monotonic() - t0
                if waited >= GOLANGCI_LOCK_WAIT_S:
                    self.failed.set()
                    self.say(f'Go gate: FAIL {waited:.0f}s: {line}: another golangci-lint run on this box held {path} for '
                             f'{GOLANGCI_LOCK_WAIT_S} s; run the check again when it is done\n')
                    raise subprocess.CalledProcessError(3, line)
                if waited >= next_say:
                    self.say(f'Go gate: another golangci-lint run on this box holds {path}; waiting for it ({waited:.0f} s of '
                             f'at most {GOLANGCI_LOCK_WAIT_S} s)\n')
                    next_say += 60
                time.sleep(LOCK_POLL_S)
            yield

    def step(self, *args, env, capture=False, cwd=None, tee=False, events=None):
        line = " ".join(map(str, args)) + (f' (in {cwd})' if cwd else '')
        if self.failed.is_set():
            raise Skipped(line)
        self.say(f'Go gate: {line}\n')
        t0 = time.monotonic()
        keep = self.buffered or tee or events
        if events:
            args = (*args[:2], '-json', *args[2:])
        with tempfile.TemporaryFile(mode='w+', errors='replace') as log:
            out = subprocess.PIPE if capture else log if keep else None
            result = subprocess.run(args, cwd=cwd or ROOT, env=env, stdout=out,
                                    stderr=subprocess.STDOUT if keep and not capture else None, text=True,
                                    errors='replace')
            log.seek(0)
            text = events(log) if events else log.read()
        if result.returncode:
            self.failed.set()
            if capture:
                text += result.stdout
        verdict = 'FAIL' if result.returncode else 'done'
        self.say(text + (f'Go gate: {verdict} {time.monotonic() - t0:.1f}s: {line}\n'))
        if result.returncode:
            raise subprocess.CalledProcessError(result.returncode, args)
        return result.stdout if capture else text

    def say(self, text):
        with self.lock:
            sys.stdout.write(text)
            sys.stdout.flush()


class Skipped(Exception):
    """A step not started because another lane's step had already failed."""


run = Steps()


def memory_headroom():
    """Bytes this process may still take: the smaller of the host's available memory and what is left under the memory limit
    of any cgroup above it (pr_check's MemoryMax). None where the box cannot say."""
    try:
        got = re.search(r'^MemAvailable:\s+(\d+) kB', Path('/proc/meminfo').read_text(), re.M)
        room = int(got.group(1)) * 1024
        group = Path('/sys/fs/cgroup') / Path('/proc/self/cgroup').read_text().split('::', 1)[1].strip().lstrip('/')
    except (OSError, AttributeError, IndexError, ValueError):
        return None
    while group != group.parent and str(group).startswith('/sys/fs/cgroup'):
        try:
            limit = (group / 'memory.max').read_text().strip()
            if limit != 'max':
                stat = dict(l.split() for l in (group / 'memory.stat').read_text().splitlines())
                used = sum(int(stat.get(k, 0)) for k in ('anon', 'shmem', 'kernel'))
                room = min(room, int(limit) - used)
        except (OSError, ValueError):
            pass
        group = group.parent
    return room


# pr_check names the package folders a change touched (FROSTLINE_GO_RACE_DIRS, see go_race_dirs there) and why it chose (_WHY);
# unset or empty: all.
RACE_DIRS, RACE_WHY = 'FROSTLINE_GO_RACE_DIRS', 'FROSTLINE_GO_RACE_WHY'
RACE_LIST = '{{.Dir}}\t{{.ImportPath}}\t{{join .Imports " "}} {{join .TestImports " "}} {{join .XTestImports " "}}\t{{join .TestGoFiles " "}} {{join .XTestGoFiles " "}}'
# Tests that read the Go tree itself (the architecture rules, the source scans): any Go change can change what they find.
TREE_READER = re.compile(r'"go/(?:parser|ast|build|token)"|golang\.org/x/tools/go/packages')
# Tests that read files outside canon/go (kit files, the Python CLI they compare with) or start python3.
OUTSIDE_READER = re.compile(r'"\.\./\.\.|"\.\.",\s*"\.\."|"python3"|kitRoot\(')

# A fuzz target, as gofmt writes it and go counts it (its name goes on with anything but a small letter).
FUZZ_TARGET = re.compile(r'^func (Fuzz(?![a-z])\w*)\(\w+ \*\w+\.F\)', re.M)


def race_packages(named, listing, root=None, tree_readers=True):
    """-> the import paths the race run takes for FROSTLINE_GO_RACE_DIRS=NAMED over `go list -f RACE_LIST ./...`, or None for all of
    them: each named package; every package that imports one whose non-test files changed, at any depth (the reverse of
    `go list -deps`, tests' imports included); the packages whose tests read the Go tree (TREE_READERS; any Go change takes those);
    with `outside`, those whose tests read outside canon/go or start python3. A named folder that is no package (moved, or not built
    here) means all."""
    if not named.strip():
        return None
    root = Path(root or ROOT).resolve()
    by_dir, importers, chosen = {}, {}, set()
    texts = {}
    for line in listing.splitlines():
        folder, path, imports, test_files = (line.split('\t') + ['', '', '', ''])[:4]
        where = Path(folder).resolve()
        by_dir[where.relative_to(root).as_posix() if where.is_relative_to(root) else folder] = path
        texts[path] = ''.join((where / name).read_text(errors='replace') for name in test_files.split() if (where / name).is_file())
        for imported in set(imports.split()):
            importers.setdefault(imported, set()).add(path)
    grow = []
    for word in named.split():
        if word == 'outside':
            chosen |= {path for path, text in texts.items() if OUTSIDE_READER.search(text)}
            continue
        folder, _, tests_only = word.partition(':')
        if folder not in by_dir:
            return None
        chosen.add(by_dir[folder])
        if not tests_only:
            grow.append(by_dir[folder])
    while grow:
        for importer in importers.get(grow.pop(), ()):
            if importer not in chosen:
                chosen.add(importer)
                grow.append(importer)
    if tree_readers:
        chosen |= {path for path, text in texts.items() if TREE_READER.search(text)}
    return sorted(chosen)


class RaceSeconds:
    """How long each package took in the last race runs on this box, kept beside the pinned tools (race-seconds.json), so the
    next run can start the longest packages first. go test starts packages in the order it is given them, and ./... is that
    of their names: the longest (cmd/frostline-core, 100-160 s under -race) started a third of the way in and ran past every
    other. MEASURED 2026-12-13 on the check pool, same tree, 870 CPU s each: -p=10 205 s in name order, 99 s longest first.
    A package never seen (new, or without tests) goes first; a run that fails records nothing."""

    LINE = re.compile(r'^(?:ok|FAIL)\s+(\S+)\s+([0-9.]+)s(?:\s|$)', re.M)

    def __init__(self, cache):
        self.path = Path(cache) / 'race-seconds.json'
        try:
            self.seconds = {k: float(v) for k, v in json.loads(self.path.read_text()).items()}
        except (OSError, ValueError, AttributeError, TypeError):
            self.seconds = {}
        self.known = bool(self.seconds)

    def order(self, packages):
        """-> the packages, those never seen first (by name), then the longest first."""
        return sorted(packages, key=lambda p: (p in self.seconds, -self.seconds.get(p, 0), p))

    def record(self, output, cut=()):
        """Fold one run's `ok`/`FAIL` lines in: the mean of the last value and this one (a loaded box moves them all). Of the packages CUT
        this run had only a piece."""
        seen = {m[1]: float(m[2]) for m in self.LINE.finditer(output or '') if m[1] not in cut}
        if not seen:
            return
        merged = dict(self.seconds)
        for package, took in seen.items():
            merged[package] = round((merged[package] + took) / 2 if package in merged else took, 1)
        tmp = self.path.with_name(f'{self.path.name}.{os.getpid()}.tmp')
        try:
            tmp.write_text(json.dumps(merged, indent=0, sort_keys=True))
            os.replace(tmp, self.path)   # two checks on one box: the last to finish wins, and neither reads half a file
        except OSError:
            tmp.unlink(missing_ok=True)


# A pull request's check runs the race suite as parts on machines of their own (pr_check --part go-race-K): mode `race` takes part K of N
# from FROSTLINE_GO_RACE_SHARD=K/N. No other mode reads it, so one left in the environment takes nothing out of a whole run.
RACE_SHARD = 'FROSTLINE_GO_RACE_SHARD'
RACE_RAN = 'FROSTLINE_GO_RACE_RAN'   # a file: which packages all the parts have between them, and which of them go test reported here
# A package that is longer than a part should be runs in K pieces, `PACKAGE@I/K` (race_piece.py), each in another part. So each piece has a
# machine to itself: no two tests of the package that ran one after the other before can meet over a port, a socket or a folder. MEASURED
# 2026-12-23 on GitHub: this one takes 127 to 153 s, the longest of all, and no single test of it makes up more than a fifth.
RACE_PIECES = {'frostline/cmd/frostline-core': 2}
# What each package took on a pull request's runner. The parts are dealt by this file alone, never by the box's own race-seconds.json: every
# part must deal the same hands, wherever and whenever it runs. Renew it when the parts' times drift apart (the "ok" lines of their logs; a
# package in pieces has one in each of its parts, and its seconds here are their sum).
RACE_SECONDS = Path(__file__).resolve().with_name('race-seconds.json')
RACE_NEW_S = 5.0     # a package the file does not have
RACE_BUILD_S = 2.0   # what any package costs besides its tests: compiling and linking its test binary


def in_pieces(packages, n):
    """PACKAGES as N parts deal them: one of RACE_PIECES as its pieces, never more than there are parts."""
    cut = {p: min(RACE_PIECES.get(p, 1), n) for p in packages}
    return [piece for p in packages for piece in ([p] if cut[p] < 2 else [f'{p}@{i}/{cut[p]}' for i in range(cut[p])])]


def race_cost(package, seconds):
    name, _, piece = package.partition('@')
    return seconds.get(name, RACE_NEW_S) / int(piece.partition('/')[2] or 1) + RACE_BUILD_S


def race_shards(packages, n, seconds):
    """-> N lists that hold each of PACKAGES exactly once: the longest first, each to the list with the least work so far, and two pieces of one
    package to two lists (in_pieces). A package that SECONDS does not have is dealt like any other, so a new one always runs."""
    hands, load, cost = [[] for _ in range(n)], [0.0] * n, {p: race_cost(p, seconds) for p in packages}
    for package in sorted(cost, key=lambda p: (-cost[p], p)):
        name = package.partition('@')[0] + '@'
        k = min((i for i in range(n) if not any(p.startswith(name) for p in hands[i])), key=load.__getitem__)
        hands[k].append(package)
        load[k] += cost[package]
    return hands


def piece_ran(package, piece, says, ended, left_out):
    """Raises unless the tests of PACKAGE that ENDED are those its PIECE took of the test binary's own list (race_piece.py wrote both to the folder
    SAYS), but for LEFT_OUT, which run without the race detector."""
    told = Path(says) / package.replace('/', '_')
    if not told.is_file():
        raise ValueError(f'{piece}: go test did not run it through race_piece.py, so nothing says which tests it left out')
    mine = set(json.loads(told.read_text())['mine']) - set(left_out)
    got = {name for p, name in ended if p == package and '/' not in name}
    if got != mine or not mine:
        raise ValueError(f'{piece}: it had {len(mine)} tests to run and ran {len(got)}: {", ".join(sorted(got ^ mine)[:5]) or "none"}')


def race_shard(asked):
    """'2/4' -> (2, 4); (1, 1) for ''. Anything else is an error: a part that cannot say which one it is must not pass."""
    k, n = map(int, (asked or '1/1').split('/'))
    if not 1 <= k <= n:
        raise ValueError(f'{RACE_SHARD}={asked} is no part K/N')
    return k, n


def raced(output):
    """The packages one `go test` run reported: tested, or without a test file."""
    return sorted(set(re.findall(r'^(?:ok  |FAIL|\?   )\t(\S+)\t', output or '', re.M)))


def cpus():
    try:
        return len(os.sched_getaffinity(0))
    except AttributeError:
        return os.cpu_count() or 1


# The most tests one check's go test runs at once (packages times parallel tests in each). MEASURED 2026-12-14, the pool's ledger at
# two checks a runner: the 8-CPU runner (-p=4 -parallel=4, 16) passed 9 of 11 checks; the 16-CPU one (-p=8 -parallel=8, 64) passed
# 4 of 13, at load 44-47 on 16 CPUs, with packages that race in ~140 s alone past their 10 min.
TESTS_AT_ONCE = 16


def test_processes(env):
    """-> go test flags that hold the race run to N packages, and to TESTS_AT_ONCE tests in all (at least 2 and at most N in each):
    FROSTLINE_GO_TEST_P=N (pr_check sets it from the checks sharing the box, or FROSTLINE_PR_CHECK_WORKERS), else half the CPUs, at
    least 2. Never go's default, one of each per CPU under -race, which starves the gate's own timing tests (pr_check GO_TEST_P_MIN)."""
    n = env.get('FROSTLINE_GO_TEST_P', '')
    n = int(n) if n.isdigit() and int(n) > 0 else max(2, cpus() // 2)
    return [f'-p={n}', f'-parallel={max(2, min(n, TESTS_AT_ONCE // n))}']


def lanes_at_once(env):
    """True: lint and tests run at the same time. FROSTLINE_GO_GATE_PARALLEL=0 or 1 decides; else the memory and the CPUs (when not at once, go-pins still runs beside the other lanes)."""
    asked = env.get('FROSTLINE_GO_GATE_PARALLEL', '')
    if asked in ('0', '1'):
        return asked == '1'
    room = memory_headroom()
    return cpus() >= 4 and room is not None and room >= PARALLEL_NEEDS


def run_lanes(lanes, parallel, beside=None):
    """Run each lane's steps in order; the lanes at once when `parallel`, else one after the other with `beside` (a lane) running
    the whole time. The first failure is raised after every lane has stopped."""
    run.buffered = (parallel and len(lanes) > 1) or (beside is not None and bool(lanes))
    if not run.buffered:
        for lane in lanes + ([beside] if beside else []):
            lane()
        return

    def in_turn():
        for lane in lanes:
            lane()
    with ThreadPoolExecutor(len(lanes) if parallel else 2) as pool:
        futures = [pool.submit(lane) for lane in lanes] if parallel else [pool.submit(in_turn)]
        futures += [pool.submit(beside)] if beside else []
    errors = [e for e in (f.exception() for f in futures) if e is not None]
    run.buffered = False
    for error in errors:
        if not isinstance(error, Skipped):
            raise error
    if errors:
        raise ValueError(f'a step was skipped with no failure: {errors[0]}')


# The Go modules of their own beside this one, linted with this module's .golangci.yml (its rules scoped to them say why each
# differs) and checked by nilaway after it, each over its own module path (module_path). Their tests run elsewhere: goru-worker's
# in this gate's goru lane, the others' in canon/ci/unrun_tests.json's runners.
SUITES_FILE = ROOT.parent / 'ci/suites.json'


def listed_lint_modules(path=SUITES_FILE):
    """The go_lint_modules of canon/ci/suites.json: its public section's, then its private section's when the file has one (the
    export writes the public section alone, so a public tree lints what it ships). Each listed folder must hold a go.mod: a
    module that is listed and missing fails the gate here, before any step runs."""
    doc = json.loads(Path(path).read_text())
    ops = Path(path).with_name('suites.ops.json')   # an overlay checkout: the ops repository carries the private section (pr_check.py)
    private = json.loads(ops.read_text()).get('private', {}) if ops.is_file() else doc.get('private', {})
    modules = tuple(doc['public']['go_lint_modules']) + tuple(private.get('go_lint_modules', ()))
    missing = [m for m in modules if not (ROOT.parent / m / 'go.mod').is_file()]
    if missing:
        raise SystemExit(f'Go gate: {path} lists {", ".join(missing)} in go_lint_modules, but there is no go.mod there')
    return modules


LINT_MODULES = listed_lint_modules()
GORU = ROOT.parent / 'stack/tools/goru-worker'


GORU_SOURCES_KEPT = 2   # the newest one and the one before it, which a check of another branch may still be linting with


def goru_source(cache, env):
    """goru with its QuickJS binary, as goru-worker/build.sh builds the worker against it, kept in the cache. The folder name holds
    every input: the worker's module graph, its build script, the Go version. Making a new one removes all but the
    GORU_SOURCES_KEPT most recently used."""
    inputs = b''.join((GORU / name).read_bytes() + b'\0' for name in ('go.mod', 'go.sum', 'build.sh'))
    target = cache / f'goru-source-{hashlib.sha256(inputs + GO.encode()).hexdigest()[:16]}'
    if (target / 'go.mod').is_file():
        os.utime(target)
        return target
    with tempfile.TemporaryDirectory(prefix='.goru-source-', dir=cache) as tmp:
        built = Path(tmp) / 'goru'
        run('bash', GORU / 'build.sh', built, env=dict(env, GOFLAGS='-mod=mod', FROSTLINE_GORU_SOURCE=str(built)))
        try:
            built.rename(target)
        except OSError:
            if not (target / 'go.mod').is_file():
                raise
    os.utime(target)
    older = sorted(cache.glob('goru-source-*'), key=lambda path: path.stat().st_mtime, reverse=True)[GORU_SOURCES_KEPT:]
    for path in older:
        shutil.rmtree(path, ignore_errors=True)
    return target


def module_path(folder):
    """The module path FOLDER's go.mod declares, exactly. nilaway's -include-pkgs is a prefix of package paths: with a slash after
    it (`frostline/valtools/abtool/`) a module whose only package is its root matches nothing, and a planted nil dereference
    passed the gate (2026-12-08)."""
    for line in (folder / 'go.mod').read_text().splitlines():
        words = line.split('//', 1)[0].split()
        if len(words) == 2 and words[0] == 'module':
            return words[1].strip('"`')
    raise ValueError(f'{folder}/go.mod declares no module')


def nilaway_args(nilaway, folder):
    """nilaway over every package of FOLDER's module. It reports what it could not analyse (a function of more than 500 blocks)
    at the FIRST file it parsed, whichever that is: with its default, this folder, the gate failed when that file happened to be
    one of ours and else passed with the whole package unchecked (12-04, domain/locator). Every file's findings are reported, so
    such a run always fails."""
    return [nilaway, f'-include-pkgs={module_path(folder)}', '-include-errors-in-files=/', './...']


def nilaway_step(nilaway, folder, env):
    # GOMEMLIMIT keeps nilaway under pr_check's 3 GB cap: MEASURED 2.50 -> 1.90 GiB on main b8a0e0616 and
    # 2.92 -> 2.02 GiB with net/http linked (PR #1489), +4 s wall (inbox/go-core/w2-serve-nilaway-peak.txt).
    # MEASURED 2026-12-23: 5.3 GB over this tree with it, so go-rest, which runs it, has a cap of its own (pr_check REST_MEM_MAX).
    run(*nilaway_args(nilaway, folder), cwd=folder, env={**env, 'GOMEMLIMIT': '1800MiB'})


def lint_modules(lint, cache, host, env):
    """golangci-lint over each of LINT_MODULES in its own folder, or over those FROSTLINE_GO_LINT_MODULES names when it is set
    (pr_check sets it from the diff), each followed by nilaway. The goru worker resolves goru through a go.mod of this run's
    (go -modfile) that replaces it with goru_source; the others need no module but their own."""
    config = ROOT / '.golangci.yml'
    named = env.get('FROSTLINE_GO_LINT_MODULES')
    chosen = LINT_MODULES if named is None else named.split()
    unknown = sorted(set(chosen) - set(LINT_MODULES))
    if unknown:
        raise ValueError(f'FROSTLINE_GO_LINT_MODULES names {", ".join(unknown)}, not one of {", ".join(LINT_MODULES)}')
    skipped = [module for module in LINT_MODULES if module not in chosen]
    if skipped:
        run.say(f'Go gate: {", ".join(skipped)} not linted: nothing it is linted from changed (pr_check decides; a release lints all)\n')
    for module in (module for module in LINT_MODULES if module in chosen):
        folder = ROOT.parent / module
        if folder != GORU:
            run(lint, 'run', '-c', config, './...', env=env, cwd=folder)
            nilaway_step(install_nilaway(cache, host, env), folder, env)
            continue
        source = goru_source(cache, env)
        with tempfile.TemporaryDirectory(prefix='goru-lint-') as tmp:
            modfile = Path(tmp) / 'go.mod'
            shutil.copy(folder / 'go.mod', modfile)
            shutil.copy(folder / 'go.sum', Path(tmp) / 'go.sum')
            run('go', 'mod', 'edit', f'-replace=github.com/caffeineduck/goru={source}', modfile, env=env)
            goru_env = dict(env, GOFLAGS=f'-mod=mod -modfile={modfile} -trimpath')
            run(lint, 'run', '-c', config, '--modules-download-mode=mod', './...', cwd=folder, env=goru_env)
            nilaway_step(install_nilaway(cache, host, env), folder, goru_env)


# A Go test that starts the real Code Mode worker finds it by this variable (and its probe binary by ..._PROBE), and skips where nothing
# sets it. Until 2026-12-23 no part of the check did, so 20 tests ran nowhere, and no line said so: the jail lane sets it now.
WORKER = 'FROSTLINE_TEST_GORU'
TEST_MARK = re.compile(r'=== (?:RUN|PAUSE|CONT|NAME) |\s*--- (?:PASS|SKIP): |PASS$')
WORKER_MISSING = re.compile(r'requires (?:a built|a pinned) frostline-goru worker|requires the goru-worker test binary')


def worker_tests(root=None):
    """-> {package: its tests that start the real worker}: those that read WORKER, by themselves or through a function of their package's tests"""
    root, folders, found = Path(root or ROOT), {}, {}
    for path in sorted(root.rglob('*_test.go')):
        if 'vendor' not in path.relative_to(root).parts:
            folders.setdefault(path.parent, []).append(path.read_text(errors='replace'))
    for folder, texts in folders.items():
        if not any(f'"{WORKER}' in text for text in texts):
            continue
        bodies = {m[1]: part for text in texts for part in re.split(r'^(?=func )', text, flags=re.M)
                  if (m := re.match(r'func (?:\([^)]*\) )?(\w+)', part))}
        reach = {name for name, body in bodies.items() if f'"{WORKER}' in body}
        while more := {name for name, body in bodies.items() if name not in reach and not reach.isdisjoint(re.findall(r'\b\w+(?=\()', body))}:
            reach |= more
        found['frostline/' + folder.relative_to(root).as_posix()] = sorted(name for name in reach if re.match(r'Test(?![a-z])', name))
    return found


def read_events(lines):
    """`go test -json` -> (what `go test` alone prints of it, {(package, test): the words it skipped with}, the (package, test)s that ended).
    A package that failed, or never ended, shows all it said but the marks of the tests: Go books a race report to whichever test it heard
    last, one that passed too."""
    shown, heard, last, skipped, ended = [], {}, {}, {}, set()
    for line in lines:
        try:
            event = json.loads(line)
            action, package, test = event['Action'], event.get('Package', ''), event.get('Test')
        except (ValueError, KeyError, TypeError, AttributeError):
            shown.append(line)   # go's own words
            continue
        if action == 'build-output':
            shown.append(event['Output'])
        elif action == 'output':
            heard.setdefault(package, []).append(event['Output'])
            if told := re.match(r'\s+\S+\.go:\d+: (.*)', event['Output']):
                last[package, test] = told[1].strip()
        elif action in ('pass', 'fail', 'skip') and test is None:
            said = heard.pop(package, [])
            shown += [w for w in said if not TEST_MARK.match(w)] if action == 'fail' else [w for w in said if re.match(r'(?:ok  |\?   )\t', w)]
        elif action in ('pass', 'fail', 'skip'):
            ended.add((package, test))
            if action == 'skip':
                skipped[package, test] = last.get((package, test), 'no words')
    for said in heard.values():   # a test binary that died or ran out of time
        shown += [w for w in said if not TEST_MARK.match(w)]
    return ''.join(shown), skipped, ended


def go_test(*args, env, what):
    """`go test ARGS` as run() prints it, then how many tests of WHAT skipped and why, as pr_check says it of the Python parts
    -> (its text, {(package, test): the words it skipped with}, the (package, test)s that ended)"""
    skipped, ended = {}, set()

    def events(lines):
        text, skips, ends = read_events(lines)
        skipped.update(skips)
        ended.update(ends)
        counts = {}
        for why in skips.values():
            why = re.sub(r'/[^\s,;:]+|\d+', '…', why)[:140]   # (a path or a number is no reason of its own)
            counts[why] = counts.get(why, 0) + 1
        whys = '; '.join(f'{n} x {why}' for why, n in sorted(counts.items(), key=lambda x: (-x[1], x[0])))
        return f'{text}Go gate: skips: {len(skips)} of {len(ends)} tests of {what} did not run{": " * bool(whys)}{whys}\n'
    return run('go', 'test', *args, env=env, tee=True, events=events), skipped, ended


# Tests that skip on purpose: each runs only as the child of another test, which carries the assertion.
GORU_CHILD_TESTS = {'TestCloseInheritedHelper', 'TestContainHelper', 'TestPtracePeerHelper'}


def short_tmpdir():
    """A folder whose path leaves room for a Unix socket name (108 bytes in all) under the jail's tests."""
    for candidate in (os.environ.get('TMPDIR', ''), '/dev/shm', '/tmp'):
        if candidate and len(candidate) <= 40 and os.access(candidate, os.W_OK | os.X_OK):
            return candidate
    raise ValueError('no writable folder with a short path for the goru suite (TMPDIR, /dev/shm, /tmp)')


def golangci(cache, host):
    """The pinned golangci-lint, downloaded and checked against its digest the first time."""
    release = f'golangci-lint-{GOLANGCI}-{host}'
    return install(cache, release, f'https://github.com/golangci/golangci-lint/releases/download/v{GOLANGCI}/{release}.tar.gz',
                   CHECKSUMS[host][1], release) / 'golangci-lint'


def lint_packages(paths, lint, cache, host, env):
    """golangci-lint over what the Go files `paths` (repo-relative) belong to, test files included: each of this module's packages
    alone, a module of LINT_MODULES whole (lint_modules). pr_check --fast runs it: a tests-only Go change merges on the fast gate,
    and #2687 put a global the linter refuses on main that way (2026-12-11)."""
    paths = [p for p in paths if p.endswith('.go') and '/testdata/' not in p and '/vendor/' not in p]
    packages = sorted({'./' + Path(p).parent.relative_to('canon/go').as_posix() for p in paths if p.startswith('canon/go/')})
    if packages:
        run(lint, 'run', *packages, env=env)
    modules = sorted({m for p in paths for m in LINT_MODULES if p.startswith(os.path.normpath(f'canon/{m}') + '/')})
    if modules:
        lint_modules(lint, cache, host, dict(env, FROSTLINE_GO_LINT_MODULES=' '.join(modules)))


def ruling_packages():
    """The packages (./dir) that hold a test file tagged `rootruling`, found by their `//go:build` line so a new ruling file is
    picked up. Those tests fail on purpose until the code is changed (canon/ci/unrun_tests.json), so they are only compiled."""
    found = set()
    for path in ROOT.rglob('*_test.go'):
        if 'vendor' in path.relative_to(ROOT).parts:
            continue
        for line in path.read_text(errors='replace').splitlines():
            if line.startswith('package '):
                break
            if line.startswith('//go:build') and 'rootruling' in line:
                found.add('./' + path.parent.relative_to(ROOT).as_posix())
                break
    return sorted(found)


def check(mode, paths=()):
    host = host_name()
    cache = cache_dir(os.environ)
    go = toolchain(cache)
    env = go_env(go)
    if mode == 'packages':
        lint_packages(paths, golangci(cache, host), cache, host, env)
        return

    def lint_lane():
        lint = golangci(cache, host)
        if mode != 'modules':
            run(lint, 'run', './...', env=env)
        lint_modules(lint, cache, host, env)
        if mode not in ('modules', 'golangci'):
            nilaway()

    def nilaway():
        nilaway_step(install_nilaway(cache, host, env), ROOT, env)

    norace = norace_tests(env)
    # The no-race tests run beside lint only where the memory holds both (lint's 2.3 GiB steps and a `go test -p=N` build): in less,
    # in the test lane before the race run. MEASURED 2026-12-15 on lab-check2: 2 of 2 checks under a 3.0 GB MemoryMax were
    # OOM-killed with nilaway and the no-race `go test -p=8` running at once.
    room = memory_headroom()
    tests_beside = room is None or room >= PARALLEL_NEEDS

    def norace_run():
        if norace:
            run('go', 'test', '-shuffle=on', *test_processes(env), '-run', norace_pattern(norace),
                *sorted({'./' + package for package, _why in norace.values()}), env=env)

    def pins():
        # pr_check says 0 when the diff changes nothing a pinned binary is built from; anything else builds them.
        if env.get('FROSTLINE_GO_PINS') == '0':
            run.say('Go gate: go-pins not run: no input of a pinned binary changed (pr_check decides; a release always runs it)\n')
        else:
            run('bash', ROOT.parent / 'stack/kit/go-pins.sh', env=pins_env(env, cache))

    def side_lane():
        pins()
        # NORACE_TESTS start no goroutine and take one CPU each: beside the race run, not after it (the parity one is 29 s).
        if tests_beside:
            norace_run()

    def goru_lane():
        # The Code Mode jail's own suite (seccomp table, Landlock and privilege layers, hostile-script corpus) built and run by the
        # worker's build.sh on this runner's architecture. It fails when it cannot run: a missing tool, a kernel without Landlock
        # and a skipped test are failures here, never a pass.
        # Then the tests of WORKER, with the worker just built: when the suite runs, and whenever a change reaches a package of theirs (not
        # when the race run takes one only because another test of it reads the Go tree: cmd/frostline has one, so that was every change).
        suite, wanted = env.get('FROSTLINE_GORU_TESTS') != '0', worker_tests()
        if not suite:
            run.say('Go gate: goru suite not run: no input of the Code Mode jail changed (pr_check decides; a release always runs it)\n')
            if env.get(RACE_DIRS, '').strip():
                chosen = race_packages(env[RACE_DIRS], run('go', 'list', '-f', RACE_LIST, './...', env=env, capture=True), tree_readers=False)
                wanted = wanted if chosen is None else {package: names for package, names in wanted.items() if package in chosen}
            if not wanted:
                run.say("Go gate: the real worker's tests not run: the change reaches no package of theirs\n")
                return
        # as worker_linux.go starts the worker, with its default for a bare cron job or service (userBus); without a manager every one of these
        # tests is red for a reason that does not name it
        where = env.get('XDG_RUNTIME_DIR', f'/run/user/{os.getuid()}')
        try:
            run('systemd-run', '--user', '--scope', '--quiet', 'true', env={**env, 'XDG_RUNTIME_DIR': where}, capture=True)
        except (OSError, subprocess.CalledProcessError):
            raise ValueError("the real worker's tests need a systemd user manager, and `systemd-run --user --scope true` fails here with "
                             f'XDG_RUNTIME_DIR={where}: log in as this user, or run `sudo loginctl enable-linger USER`') from None
        scratch = Path(tempfile.mkdtemp(prefix='flg-', dir=short_tmpdir()))
        try:
            built, probe = scratch / 'frostline-goru', scratch / 'goru.test'
            text = run('bash', ROOT.parent / 'stack/tools/goru-worker/build.sh', built,
                       env={**env, 'TMPDIR': str(scratch), 'GOFLAGS': '-v', 'FROSTLINE_GORU_TEST': '1' if suite else '0',
                            'FROSTLINE_GORU_TEST_BINARY': str(probe)},
                       capture=True)
            if suite:
                jail_proved(text)
            Path(f'{built}.sha256').write_text(hashlib.sha256(built.read_bytes()).hexdigest() + '\n')
            names = sorted({name for tests in wanted.values() for name in tests})
            _, skipped, ended = go_test('-run', f'^({"|".join(names)})$', '-race', *test_processes(env), *('./' + p.removeprefix('frostline/') for p in wanted),
                                        env=dict(env, **{WORKER: str(built), f'{WORKER}_PROBE': str(probe)}), what='the real worker')
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
        lost = {(package, name): 'it did not run' for package, tests in wanted.items() for name in tests if (package, name) not in ended}
        lost |= {test: why for test, why in skipped.items() if '/' not in test[1] or WORKER_MISSING.search(why)}
        if lost:
            raise ValueError("the real worker's tests must all run here: " + '; '.join(f'{p}.{name}: {why}' for (p, name), why in sorted(lost.items())))

    def jail_proved(text):
        skipped = sorted({m[1] for m in re.finditer(r'^\s*--- SKIP: (\w+)', text, re.M)} - GORU_CHILD_TESTS)
        if skipped:
            raise ValueError(f'goru suite skipped {", ".join(skipped)}: the jail was not proved on this runner')
        if '--- PASS: TestRVGORU' not in text:
            raise ValueError('goru suite did not run its hostile-script corpus')

    def vet():
        run('go', 'vet', './...', env=env)
        # A ruling file (build tag rootruling) is no part of ./... and is never run here, so a rename or a changed signature would
        # break it unseen: compile it with vet.
        rulings = ruling_packages()
        if rulings:
            run('go', 'vet', '-tags', 'rootruling', *rulings, env=env)

    def race():
        tests = dict(env)
        if host.startswith('linux'):
            tests['FROSTLINE_TEST_TSC'] = str(typescript_compiler(cache, host))
        # The seed corpus of every fuzz target runs here as ordinary tests, under the race detector. A check of a change runs
        # NORACE_TESTS without it, in the side lane; a release and the post-merge check (FROSTLINE_KIT_RELEASE) run them there and
        # every test under it as well.
        skip = ['-skip', norace_pattern(norace)] if norace and not env.get('FROSTLINE_KIT_RELEASE') else []
        seconds = RaceSeconds(cache)
        listing = run('go', 'list', '-f', RACE_LIST, './...', env=tests, capture=True)
        chosen = race_packages(env.get(RACE_DIRS, ''), listing)
        total = len(listing.splitlines())
        if chosen is None:
            why = env.get(RACE_WHY) or ('a named folder is no package' if env.get(RACE_DIRS, '').strip() else 'no selection')
            run.say(f'Go gate: race: full, {total} packages ({why})\n')
        else:
            run.say(f'Go gate: race: {len(chosen)}/{total} packages ({env.get(RACE_WHY) or "changed+importers"}: '
                    f'{env[RACE_DIRS]}): {" ".join(chosen)}\n')
        everything = [line.split('\t')[1] for line in listing.splitlines() if '\t' in line]
        packages = seconds.order(everything if chosen is None else chosen) if seconds.known or chosen is not None else []
        cut = {}   # package -> the piece of it that this part runs
        if mode == 'race':
            k, n = race_shard(env.get(RACE_SHARD))
            whole = in_pieces(everything if chosen is None else chosen, n)
            packages = race_shards(whole, n, json.loads(RACE_SECONDS.read_text()))[k - 1]
            cut = {p.partition('@')[0]: p for p in packages if '@' in p}
            run.say(f'Go gate: race: part {k} of {n}: {len(packages)} of {len(whole)} packages\n')
        ran = ''
        if packages or mode != 'race':   # a part of a small change can be empty, and `go test` with no package named tests this folder
            with tempfile.TemporaryDirectory(prefix='race-pieces-') as says:
                through = []
                if cut:
                    through = ['-exec', f"'{sys.executable}' -I '{Path(__file__).resolve().with_name('race_piece.py')}'"]
                    tests.update({race_piece.PIECES: json.dumps({p: piece.partition('@')[2] for p, piece in cut.items()}), race_piece.SAYS: says})
                ran, skipped, ended = go_test('-race', '-shuffle=on', *test_processes(tests), *through, *skip,
                                              *([p.partition('@')[0] for p in packages] or ['./...']), env=tests, what='the race run')
                for package, piece in cut.items():
                    piece_ran(package, piece, says, ended, norace if skip else ())
            theirs = worker_tests()
            lost = sorted(f'{p}.{name}' for (p, name), why in skipped.items() if WORKER_MISSING.search(why) and name.split('/')[0] not in theirs.get(p, ()))
            if lost:
                raise ValueError(f'{", ".join(lost)} skipped for want of the Code Mode worker, and the jail lane does not know it as a test of the '
                                 f'worker: it must read {WORKER} by itself or through a function of its package (worker_tests)')
            # go names every fuzz target here (it runs their seeds as tests), so none that fuzz_targets does not see goes unfuzzed unnoticed
            unseen = sorted(f'{p}.{name}' for p, name in {(p, name) for p, name in ended if re.fullmatch(r'Fuzz\w*', name)} - set(fuzz_targets(listing)))
            if unseen:
                raise ValueError(f'{", ".join(unseen)}: a fuzz target that the fuzz step does not see, so it would never be fuzzed: write it as '
                                 '`func FuzzName(f *testing.F) {` at the start of a line (fuzz_targets)')
        seconds.record(ran, cut)
        if mode == 'race' and env.get(RACE_RAN):
            Path(env[RACE_RAN]).write_text(json.dumps({'all': whole, 'ran': sorted(cut.get(p, p) for p in raced(ran))}))

    def test_lane():
        if not tests_beside:
            norace_run()
        vet()
        race()
        # After the race run, not beside it: the jail's probes read the box's open sockets and keep their own deadlines, so a
        # loaded lane is the one way they flake (seen 2026-11-27 on the first check that ran them beside `go test -race`)
        goru_lane()

    def rest():
        norace_run()
        vet()
        nilaway()

    parallel = lanes_at_once(env)
    lanes = []
    if mode in ('all', 'lint', 'golangci', 'modules'):
        lanes.append(lint_lane)
    if mode in ('all', 'tests'):
        lanes += [side_lane, test_lane]
    # `all` in five, each for a machine of its own: every step of the lanes above is in exactly one (test_pr_check_parts.py). nilaway is in
    # `rest`, not in `golangci`: MEASURED 2026-12-23, lint with it was the longest part, 189 to 201 s, and it takes 28 to 35 s of that
    lanes += {'pins': [pins], 'race': [race], 'rest': [rest], 'jail': [goru_lane]}.get(mode, [])
    if parallel or test_lane not in lanes:
        run.say(f'Go gate: lanes {"at the same time" if parallel and len(lanes) > 1 else "one after the other"}\n')
        run_lanes(lanes, parallel)
    else:
        # The two big steps (lint, the race run) one after the other (memory above); go-pins (0.1 GiB) beside both, so the race run
        # starts when lint ends, not when the pins do. MEASURED 2026-12-13 on the check pool: lint and nilaway 41-86 s, go-pins
        # 91-140 s; waiting for the pins put 50-55 s more on the Go gate's critical path.
        side = 'go-pins and the no-race tests' if tests_beside else f'go-pins ({room / 2**30:.1f} GiB of memory holds no tests beside lint)'
        run.say('Go gate: ' + (f'{side} beside lint, then beside the race run\n' if side_lane in lanes else 'lint, then the tests\n'))
        run_lanes([lane for lane in lanes if lane is not side_lane], False, beside=side_lane if side_lane in lanes else None)
    if mode in ('all', 'tests', 'fuzz', 'rest'):
        fuzz(env, FUZZ_EXECS[fuzz_budget(env, mode)], override=env.get('FROSTLINE_FUZZ_EXECS', ''), at_once=fuzz_at_once(env))


# Tests a check of a change runs without the race detector: each starts no goroutine, directly or through the code it tests,
# so the detector has nothing to find in it, and each pays it ten to twenty times over in regular-expression work. Each calls
# domaintest.NoneStarted(t) first and is not parallel (norace_tests refuses the set otherwise); one that fails that check goes
# back to the race run. A release and the post-merge check run them without it too, and under it as well (NoneStarted misses a
# goroutine that ends before the test does), where a test may do less (domaintest.RaceDetector). Name -> (package, why).
# MEASURED 2026-12-11 on dev-box, alone without -race, then in the post-merge race run.
NORACE_TESTS = {
    'TestReviewTheLiveLineCutLeavesNoPartOfASecret': ('domain/logs', 'scrubs 1 MiB lines: 3.4 s, 70 s under -race'),
    'TestAnEarlierLaunchThatAbortedIsTheVerdictWhenTheLastEndsCleanly': ('adapters/autopsy', 'reads a 3 MB log twice: 1.2 s, 65 s'),
    'TestReportCarriesEveryRecordedAutopsyAsItWas': ('service/verbs/observe', 'scrubs 300 recorded autopsies: 2.8 s, 49 s'),
    'TestRedactHidesAtLeastWhatPythonHidesOnMixedLines': ('parity', 'scrubs 100,000 mixed lines: 19 CPU s, 94 s and 233 CPU s under -race (12-13)'),
    # MEASURED 2026-12-13 on dev-box, each test binary alone (wall s / CPU s, under -race then without):
    'TestReviewConsoleTextIsScrubbedBeforeItIsCut': ('domain/logs', 'scrubs console text: 21.8/12.3 under -race, 0.7/0.6'),
    'TestCorpus': ('adapters/autopsy', 'reads the recorded autopsy corpus: 23.3/54.5 under -race, 2.2/3.9'),
    'TestAnEndedRunReadsTheAppLogTheCorePinned': ('adapters/autopsy', 'reads a pinned app log: 13.8/13.8 under -race, 0.5/0.5'),
    'TestRunDocsAreBounded': ('adapters/sqlite', 'writes past the run-doc bound: 7.4/6.1 under -race, 0.2/0.2'),
    'TestTransitionsAreLoggedAndRetained': ('adapters/sqlite', 'logs transitions past retention: 6.2/4.7 under -race, 0.5/0.2'),
    'TestLogsEqualsPython': ('service/verbs/observe', 'compares logs output with Python: 11.0/9.6 under -race, 1.2/1.2'),
    'TestAnArchiveThatWritesThroughItsOwnLinkIsRefused': ('adapters/appstore', 'extracts escape archives: 8.8/5.8 under -race, 1.8/0.4'),
    'TestATarBombIsRefusedAtTheEntryThatCrossesTheLine': ('adapters/appstore', 'extracts a tar bomb: 7.4/4.6 under -race, 0.5/0.2'),
    'TestMoreEscapeShapesAreRefusedOrHarmless': ('adapters/appstore', 'extracts escape shapes: 6.6/3.0 under -race, 2.2/0.2'),
    'TestAZipOfMillionsOfFoldersIsRefusedEarly': ('adapters/appstore', 'reads a 50,000-name zip: 2.8/1.5 under -race, 0.6/0.3'),
    # MEASURED 2026-12-23 on a loaded 8-CPU arm64 box held to two CPUs (wall s, under -race then without): each was over half of its package,
    # and each package was the longest of its race part.
    'TestEveryDeviceCompares': ('cli/lookcompare', 'compares 1x and native pictures of every device: 184 under -race, 15'),
    'TestNativeMaskHidesOnlyThePixelsItNames': ('cli/lookcompare', 'compares native pictures pixel by pixel: 38 under -race, 3'),
    'TestAnAnswerWithNoWindowIsTheWindowsAnswer': ('service/verbs/lifecycle', 'asks 600 made-up boxes twice each: 238 under -race, 31'),
    'TestFlowRunsKeepTheirFoldersUnderAByteBound': ('adapters/sqlite', 'writes flow runs past their byte bound: 175 under -race, 21'),
}


def norace_tests(env, root=None):
    """NORACE_TESTS. Raises unless each test's body starts with domaintest.NoneStarted(t) and never calls t.Parallel()."""
    root = root or ROOT
    # the race run skips these names in every package (-skip ^(...)$), and the no-race run runs them in their own: a name defined
    # in a second package would run in neither
    defined = {}
    for f in root.rglob('*_test.go'):
        if 'vendor' not in f.relative_to(root).parts:
            for name in re.findall(r'^func (Test\w+)\(', f.read_text(), re.M):
                defined.setdefault(name, set()).add(f.parent)
    for name in NORACE_TESTS:
        if len(defined.get(name, ())) > 1:
            raise ValueError(f'NORACE_TESTS: {name} is a test of more than one package, and the race run would skip it in all of them')
    for name, (package, _why) in NORACE_TESTS.items():
        bodies = [m.group(1) for f in sorted((root / package).glob('*_test.go'))
                  for m in [re.search(r'^func ' + name + r'\(t \*testing\.T\) \{\n(.*?)^\}', f.read_text(), re.M | re.S)] if m]
        if len(bodies) != 1:
            raise ValueError(f'NORACE_TESTS: {name} is not one test of {package}')
        if not bodies[0].startswith('\tdomaintest.NoneStarted(t)\n') or 't.Parallel()' in bodies[0]:
            raise ValueError(f'NORACE_TESTS: {name} must call domaintest.NoneStarted(t) first and not be parallel')
    return NORACE_TESTS


def norace_pattern(norace):
    return '^(' + '|'.join(sorted(norace)) + ')$'


def fuzz_budget(env, mode):
    """'nightly' for `check.py fuzz`, 'release' for a named release (FROSTLINE_KIT_RELEASE other than FULL_GATE_ONLY), else 'pr'."""
    release = env.get('FROSTLINE_KIT_RELEASE', '')
    return 'nightly' if mode == 'fuzz' else 'release' if release and release != FULL_GATE_ONLY else 'pr'


def fuzz_at_once(env):
    """How many targets fuzz at the same time once the lanes are done: the race run's processes (test_processes, the CPUs this
    check may use), two workers a target (-parallel=2). The lanes run one after the other under pr_check, but the fuzz comes after
    all of them, so it may use what the race run used; one at a time left most of it idle (258 s at the release count)."""
    return max(1, int(test_processes(env)[0].removeprefix('-p=')) // 2)


def fuzz_targets(listing):
    """-> [(package, name)] of every fuzz target in the test files LISTING (`go list -f RACE_LIST`) names, in its order. Read from the source:
    `go test -list` links the test binary of every package to print the same names (MEASURED 2026-12-23 on GitHub: 32 to 34 s, 139 packages,
    11 names). The race run holds this list against the names go itself reports."""
    found = []
    for line in listing.splitlines():
        folder, package, _, files = (line.split('\t') + ['', '', ''])[:4]
        for name in files.split():
            found += [(package, target) for target in FUZZ_TARGET.findall((Path(folder) / name).read_text(errors='replace'))]
    return found


def fuzz_modules():
    """The Go modules whose targets the fuzz step runs, as folders: each one beside canon/go that has a target, then canon/go (alone on
    a Mac: the resident worker compiles on Linux only). LINT_MODULES holds every module of the tree (test_every_go_module_in_the_tree_is_linted),
    so a new one's targets are fuzzed without a word here; one that needs modules it has no vendor/ for turns the step red until somebody
    says how it runs. A module without a target is not asked."""
    beside = [ROOT.parent / module for module in LINT_MODULES] if host_name().startswith('linux') else []
    return [folder for folder in beside if any(FUZZ_TARGET.search(f.read_text(errors='replace')) for f in folder.rglob('*_test.go'))] + [ROOT]


def fuzz(env, execs, override='', at_once=1):
    """Fuzz every target of every module (fuzz_modules) for `execs` executions in total (`-fuzztime=Nx`), never for a span of wall time.

    A wall-time budget is what flaked: when `-fuzztime=2s` ends while a worker still has a call in flight, the Go fuzz
    coordinator can report its own `context deadline exceeded` as the test's failure (seen on a loaded check-pool runner as
    FuzzReadFrame, FuzzTransition and FuzzAdvance, 2026-11-24/25; reproduced with a CPU-saturated box). An execution count
    sets no deadline, so the verdict depends on the code under test and not on the load: a slow box fuzzes for longer, it does
    not fail. For the same reason `at_once` targets may share the box. FROSTLINE_FUZZ_EXECS overrides the count (a number,
    optionally ending in `x`)."""
    count = override.removesuffix('x') or str(execs)
    if not count.isdigit() or int(count) < 1:
        raise ValueError(f'FROSTLINE_FUZZ_EXECS must be a positive number of executions, got {count!r}')
    targets = []
    for folder in fuzz_modules():
        cwd = None if folder == ROOT else folder
        found = fuzz_targets(run('go', 'list', '-f', RACE_LIST, './...', env=env, capture=True, cwd=cwd))
        if not found:
            raise ValueError(f'no fuzz target found in {folder}: fuzz_targets reads it wrongly, or go leaves the file out of its package')
        targets += [(cwd, package, name) for package, name in found]

    def one(target):
        cwd, package, name = target
        return lambda: run('go', 'test', '-run=^$', '-fuzz=^' + name + '$', f'-fuzztime={count}x', '-parallel=2', package, env=env, cwd=cwd)

    if at_once <= 1:
        run_lanes([one(t) for t in targets], False)
        return
    pending = list(targets)
    lock = threading.Lock()

    def worker():
        while True:
            with lock:
                if not pending:
                    return
                target = pending.pop(0)
            one(target)()

    run_lanes([worker] * min(at_once, len(targets)), True)


if __name__ == '__main__':
    if not (len(sys.argv) == 2 and sys.argv[1] in ('all', 'lint', 'golangci', 'modules', 'tests', 'pins', 'race', 'rest', 'jail', 'fuzz') or len(sys.argv) > 2 and sys.argv[1] == 'packages'):
        sys.exit('usage: check.py {all,lint,golangci,modules,tests,pins,race,rest,jail,fuzz} | check.py packages FILE.go...   (modules: lint only '
                 'the Go modules beside canon/go; golangci: lint without nilaway over canon/go; pins, race, rest and jail: tests in four, rest '
                 'with that nilaway; packages: lint what the named files, repo-relative, belong to)')
    try:
        check(sys.argv[1], sys.argv[2:])
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        sys.exit(f'Go gate failed: {exc}')
