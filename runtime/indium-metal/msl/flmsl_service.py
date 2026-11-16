#!/usr/bin/env python3
"""Frostline flmslc service (lab 3 v46 L3-0268, ship form of L3-0263). License: 0BSD (Frostline).

For the opt-in variant indiummetal: the layer serves -[MTLDevice newLibraryWithSource:] through a cache directory that
`flmslc.py serve` fills (README.md). This module is what the kit uses around it:

  check(msl_dir)                 host tools present? {usable, missing, receipt, hint}
  receipt(msl_dir)               12 hex of SHA-256 over the compiler's own sources (flmslc.py, prelude, stubs, plugin source,
                                 make-metallib.py): a compiler change gets a fresh cache directory
  cache_dir(state, msl_dir)      $FROSTLINE_STATE/tmp/flmsl-<receipt>: the app can only write under the state's tmp/
                                 (simulator sandbox + the launch's Landlock boundary, MEASURED lab 3 v45)
  ensure_plugin(msl_dir, cache)  build flmsl-plugin.so into the cache directory once (clang++-19 + llvm-config-19)
  start(msl_dir, state, log)     ensure_plugin, then `flmslc.py serve <cache>` in its own session -> (Popen, cache)
  stop(proc)                     SIGTERM its process group, SIGKILL after 5 s

CLI: flmsl_service.py check MSL_DIR | serve-once MSL_DIR STATE (start, compile one probe shader, stop; exit 0 = works)
"""
import hashlib, json, os, shutil, signal, subprocess, sys, time
from pathlib import Path

TOOLS = ('clang-19', 'opt-19', 'llvm-link-19', 'llvm-as-19')
PLUGIN_TOOLS = ('clang++-19', 'llvm-config-19')
SOURCES = ('dialect-keywords.json', 'flmslc.py', 'metal_prelude.h', 'flmsl-plugin.cpp', 'make-metallib.py', 'stub-include/metal_stdlib', 'stub-include/simd/simd.h', 'stub-include/TargetConditionals.h')


def receipt(msl_dir):
    h = hashlib.sha256()
    for rel in SOURCES:
        p = Path(msl_dir) / rel
        h.update(rel.encode() + b'\0' + (p.read_bytes() if p.is_file() else b'-') + b'\0')
    return h.hexdigest()[:12]


def check(msl_dir):
    msl_dir = Path(msl_dir)
    if not (msl_dir / 'flmslc.py').is_file():
        return {'usable': False, 'provisioned': False, 'missing': [], 'detail': 'flmslc is not in this kit'}
    missing = [t for t in TOOLS + PLUGIN_TOOLS if not shutil.which(t)]
    return {'usable': not missing, 'provisioned': True, 'missing': missing, 'receipt': receipt(msl_dir),
            'hint': None if not missing else 'MSL source compilation (newLibraryWithSource:) needs: sudo apt install clang-19 llvm-19 llvm-19-dev'}


def cache_dir(state, msl_dir):
    return Path(state) / 'tmp' / ('flmsl-' + receipt(msl_dir))


def ensure_plugin(msl_dir, cache):
    cache = Path(cache); cache.mkdir(parents=True, exist_ok=True)
    out = cache / 'flmsl-plugin.so'
    if out.is_file():
        return out
    flags = subprocess.run(['llvm-config-19', '--cxxflags'], capture_output=True, text=True, check=True, timeout=30).stdout.split()
    tmp = cache / ('.flmsl-plugin.%d.so' % os.getpid())
    r = subprocess.run(['clang++-19', '-shared', '-fPIC', '-O2', *flags, str(Path(msl_dir) / 'flmsl-plugin.cpp'), '-o', str(tmp)],
                       capture_output=True, text=True, timeout=600)
    if r.returncode:
        raise RuntimeError('flmsl plugin build failed: ' + (r.stderr or r.stdout)[-2000:])
    os.rename(tmp, out)
    return out


def start(msl_dir, state, log=None):
    msl_dir = Path(msl_dir); cache = cache_dir(state, msl_dir)
    plugin = ensure_plugin(msl_dir, cache)
    env = dict(os.environ, FLMSL_PLUGIN=str(plugin), PYTHONDONTWRITEBYTECODE='1')
    out = open(log, 'ab') if log else subprocess.DEVNULL
    proc = subprocess.Popen([sys.executable, '-B', '-I', str(msl_dir / 'flmslc.py'), 'serve', str(cache)], env=env,
                            stdout=out, stderr=out, stdin=subprocess.DEVNULL, start_new_session=True)
    return proc, cache


def stop(proc):
    if proc is None or proc.poll() is not None:
        return
    try:
        os.killpg(proc.pid, signal.SIGTERM)
        proc.wait(timeout=5)
    except (ProcessLookupError, subprocess.TimeoutExpired):
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        proc.wait(timeout=5)


PROBE = '''#include <metal_stdlib>
using namespace metal;
struct V { float4 position [[position]]; float4 color; };
vertex V vs(uint vid [[vertex_id]], constant float4 *pos [[buffer(0)]]) { V v; v.position = pos[vid]; v.color = float4(1, 0, 0, 1); return v; }
fragment float4 fs(V in [[stage_in]]) { return in.color; }
'''


def serve_once(msl_dir, state):
    """Start the service, ask for one library the way the layer does (req/<key>.json), wait for it, stop."""
    proc, cache = start(msl_dir, state, log=None)
    try:
        key = hashlib.sha256(PROBE.encode() + b'\0{}').hexdigest()
        (cache / 'req').mkdir(parents=True, exist_ok=True)
        tmp = cache / 'req' / ('.%s.tmp' % key)
        tmp.write_text(json.dumps({'source': PROBE, 'macros': {}}))
        os.rename(tmp, cache / 'req' / (key + '.json'))
        t0 = time.time()
        while time.time() - t0 < 60:
            if (cache / (key + '.metallib')).is_file():
                return {'ok': True, 'cache': str(cache), 'bytes': (cache / (key + '.metallib')).stat().st_size, 'ms': round((time.time() - t0) * 1000)}
            if (cache / (key + '.err')).is_file():
                return {'ok': False, 'cache': str(cache), 'error': (cache / (key + '.err')).read_text()[:2000]}
            time.sleep(0.05)
        return {'ok': False, 'cache': str(cache), 'error': 'timeout'}
    finally:
        stop(proc)


if __name__ == '__main__':
    a = sys.argv[1:]
    if a[:1] == ['check'] and len(a) == 2:
        print(json.dumps(check(a[1])))
    elif a[:1] == ['serve-once'] and len(a) == 3:
        r = serve_once(a[1], a[2]); print(json.dumps(r)); sys.exit(0 if r['ok'] else 1)
    else:
        sys.exit(__doc__)
