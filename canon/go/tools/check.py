#!/usr/bin/env python3
"""Run the Go gate with pinned, cached tools on Linux and macOS."""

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
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[1]
GO = '1.25.5'
GOLANGCI = '2.6.2'
# Executions per fuzz target (about 40,000 a second on an idle core pair): a PR gate (~1 s idle), the release check (~30 s idle),
# and the nightly `check.py fuzz` (~5 min idle, where long fuzzing belongs).
FUZZ_EXECS = {'pr': 50_000, 'release': 1_500_000, 'nightly': 10_000_000}
# Published checksums from go.dev/dl and the golangci-lint v2.6.2 release.
CHECKSUMS = {
    'linux-amd64': (
        '9e9b755d63b36acf30c12a9a3fc379243714c1c6d3dd72861da637f336ebb35b',
        '499c864b5fd9841c4fa8e80b5e2be30f73f085cf186f1b111ff81a2783b7de12',
    ),
    'linux-arm64': (
        'b00b694903d126c588c378e72d3545549935d3982635ba3f7a964c9fa23fe3b9',
        'a2f9c6fe1800d0a6ba2a94ada95debe2c498a636ffc12308ee03022f97be1f33',
    ),
    'darwin-amd64': (
        'b69d51bce599e5381a94ce15263ae644ec84667a5ce23d58dc2e63e2c12a9f56',
        'ad9ad19db485d224441a77453d2a18c009184408eea92ab479d3ee5c975889f8',
    ),
    'darwin-arm64': (
        'bed8ebe824e3d3b27e8471d1307f803fc6ab8e1d0eb7a4ae196979bd9b801dd3',
        '6164de2b9a9e6b4b8deea57c5072ada5d6d41bf5cca0b2f744e7b3d6e818fe0d',
    ),
}


def install(cache, name, url, digest, archive_root):
    target = cache / name
    if target.is_dir():
        return target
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
    return target


def run(*args, env, capture=False):
    print(f'Go gate: {" ".join(map(str, args))}', flush=True)
    result = subprocess.run(args, cwd=ROOT, env=env, stdout=subprocess.PIPE if capture else None, text=True)
    if result.returncode:
        if capture:
            print(result.stdout, end='', flush=True)
        raise subprocess.CalledProcessError(result.returncode, args)
    return result.stdout


def check(mode):
    arch = {'x86_64': 'amd64', 'aarch64': 'arm64', 'arm64': 'arm64'}[platform.machine()]
    system = platform.system().lower()
    host = f'{system}-{arch}'
    go_sum, lint_sum = CHECKSUMS[host]
    cache = Path(os.environ.get('XDG_CACHE_HOME') or Path.home() / '.cache') / 'frostline-go-gate'
    cache.mkdir(parents=True, exist_ok=True)
    go = install(cache, f'go{GO}-{host}', f'https://go.dev/dl/go{GO}.{system}-{arch}.tar.gz', go_sum, 'go') / 'bin'
    env = dict(os.environ, PATH=str(go) + os.pathsep + os.environ['PATH'],
               GOTOOLCHAIN='local', GOENV='off', GOWORK='off', GOFLAGS='-mod=vendor', CGO_ENABLED='1')
    for key in ('GOROOT', 'GOOS', 'GOARCH'):
        env.pop(key, None)

    if mode in ('all', 'lint'):
        release = f'golangci-lint-{GOLANGCI}-{host}'
        lint = install(cache, release,
                       f'https://github.com/golangci/golangci-lint/releases/download/v{GOLANGCI}/{release}.tar.gz',
                       lint_sum, release)
        run(lint / 'golangci-lint', 'run', './...', env=env)
        # Install atomically through Go, with the module graph locked by go.mod and go.sum.
        with tempfile.TemporaryDirectory(prefix='nilaway-') as bin_dir:
            tool_env = dict(env, GOBIN=bin_dir, GOFLAGS='-mod=readonly')
            run('go', '-C', ROOT / 'tools', 'install', 'go.uber.org/nilaway/cmd/nilaway', env=tool_env)
            # GOMEMLIMIT keeps nilaway under pr_check's 3 GB cap: MEASURED 2.50 -> 1.90 GiB on main b8a0e0616 and
            # 2.92 -> 2.02 GiB with net/http linked (PR #1489), +4 s wall (inbox/go-core/w2-serve-nilaway-peak.txt).
            run(Path(bin_dir) / 'nilaway', '-include-pkgs=frostline/', './...', env={**env, 'GOMEMLIMIT': '1800MiB'})
    if mode in ('all', 'tests'):
        run('bash', ROOT.parent / 'stack/kit/go-pins.sh', env=env)
        run('go', 'vet', './...', env=env)
        # The seed corpus of every fuzz target runs here as ordinary tests, under the race detector.
        run('go', 'test', '-race', '-shuffle=on', './...', env=env)
    if mode in ('all', 'tests', 'fuzz'):
        budget = 'nightly' if mode == 'fuzz' else 'release' if env.get('FROSTLINE_KIT_RELEASE') else 'pr'
        fuzz(env, FUZZ_EXECS[budget], override=env.get('FROSTLINE_FUZZ_EXECS', ''))


def fuzz(env, execs, override=''):
    """Fuzz every target for `execs` executions in total (`-fuzztime=Nx`), never for a span of wall time.

    A wall-time budget is what flaked: when `-fuzztime=2s` ends while a worker still has a call in flight, the Go fuzz
    coordinator can report its own `context deadline exceeded` as the test's failure (seen on a loaded check-pool runner as
    FuzzReadFrame, FuzzTransition and FuzzAdvance, 2026-11-24/25; reproduced with a CPU-saturated box). An execution count
    sets no deadline, so the verdict depends on the code under test and not on the load: a slow box fuzzes for longer, it does
    not fail. FROSTLINE_FUZZ_EXECS overrides the count (a number, optionally ending in `x`)."""
    count = override.removesuffix('x') or str(execs)
    if not count.isdigit() or int(count) < 1:
        raise ValueError(f'FROSTLINE_FUZZ_EXECS must be a positive number of executions, got {count!r}')
    output = run('go', 'test', '-json', '-list=^Fuzz', './...', env=env, capture=True)
    for line in output.splitlines():
        event = json.loads(line)
        name = event.get('Output', '').strip()
        if event['Action'] == 'output' and re.fullmatch(r'Fuzz\w+', name):
            run('go', 'test', '-run=^$', '-fuzz=^' + name + '$', f'-fuzztime={count}x', '-parallel=2', event['Package'], env=env)


if __name__ == '__main__':
    if len(sys.argv) != 2 or sys.argv[1] not in ('all', 'lint', 'tests', 'fuzz'):
        sys.exit('usage: check.py {all,lint,tests,fuzz}')
    try:
        check(sys.argv[1])
    except (OSError, ValueError, KeyError, subprocess.CalledProcessError) as exc:
        sys.exit(f'Go gate failed: {exc}')
