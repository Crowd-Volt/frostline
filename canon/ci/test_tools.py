"""The tools the test suites need that a bare Linux runner does not have: Go, node and the Code Mode worker.

pr_check puts them on every test process's PATH and environment, so a test never skips (or passes without running) for want of
one. Each is pinned, checked against a digest and kept in the Go gate's cache (canon/go/tools/check.py): a runner needs no
installation step and cannot drift from the build's toolchain. A tool that cannot be had stops the check (CANNOT RUN).
"""
import hashlib
import importlib.util
import os
import platform
import shutil
import subprocess
import tempfile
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
PROVIDED = 'FROSTLINE_PR_CHECK_TOOLS'   # set once provided: a check that a test starts inherits the tools and fetches nothing


class Missing(Exception):
    """A required tool cannot be had; the message names it."""


def go_gate():
    spec = importlib.util.spec_from_file_location('frostline_go_check', REPO / 'canon/go/tools/check.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def node_bin(gate, cache):
    arch = {'x86_64': 'x64', 'aarch64': 'arm64', 'arm64': 'arm64'}[platform.machine()]
    host = f'{platform.system().lower()}-{arch}'
    name = f'node-v{NODE}-{host}'
    return gate.install(cache, name, f'https://nodejs.org/dist/v{NODE}/{name}.tar.gz', NODE_SUMS[host], name) / 'bin'


def worker(cache, go, env):
    """The goru worker built from this tree, its digest pin and its probe binary -> the folder holding the three."""
    key = hashlib.sha256(f'{go}\0'.encode() + b''.join(
        p.name.encode() + b'\0' + p.read_bytes() + b'\0' for p in sorted(WORKER_SOURCE.iterdir()) if p.is_file())).hexdigest()[:16]
    target = cache / f'goru-{key}'
    if target.is_dir():
        return target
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


def provide(env):
    """-> the test environment with the tools in it. Raises Missing."""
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
        if platform.system() == 'Linux':   # the worker's jail is Linux only
            what = 'bubblewrap (bwrap)'
            if not shutil.which('bwrap'):
                raise Missing('install the bubblewrap package')
            what = 'the Code Mode worker'
            built = worker(cache, go, env)
            out.update(FROSTLINE_TEST_GORU=str(built / 'frostline-goru'), FROSTLINE_TEST_GORU_PROBE=str(built / 'goru.test'))
    except (Missing, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        raise Missing(f'required test tool {what}: {error}') from error
    return out
