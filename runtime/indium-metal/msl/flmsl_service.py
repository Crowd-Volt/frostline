#!/usr/bin/env python3
"""Frostline flmslc service (lab 3 v46 L3-0268, ship form of L3-0263). License: 0BSD (Frostline).

For the opt-in variant indiummetal: the layer serves -[MTLDevice newLibraryWithSource:] through a cache directory that
`flmslc.py serve` fills (README.md). flmslc runs as the launch user outside the guest's Landlock domain, and the guest runs as
the same host user, so nothing the guest can write may steer it:

  - the LLVM pass plugin loads only from the kit (KIT/prebuilt-native/flmsl-plugin-<src12>-<machine>/, built by
    kit_native_prebuilt.py at kit build time): every directory from / down is root-owned and not group/other-writable, the
    file is root-owned, and its SHA-256 matches the kit's meta.json next to it (kit_plugin);
  - the cache is $FROSTLINE_STATE/flmsl/<receipt>, outside every guest write root (run.py --allow-output: the run folder,
    tmp/, dn-*). The guest reads results there (Landlock limits writes only) and may write only its req/ folder, which
    run.py grants after checking that the cache and req/ are real directories this user owns (ensure_cache);
  - flmslc treats every request as untrusted (flmslc.py serve).

  check(msl_dir, home)           host tools and the kit plugin present? {usable, missing, receipt, hint}
  receipt(msl_dir)               12 hex of SHA-256 over the compiler's own sources (flmslc.py, prelude, stubs, plugin source,
                                 make-metallib.py): a compiler change gets a fresh cache directory
  cache_dir(state, msl_dir)      $FROSTLINE_STATE/flmsl/<receipt>
  ensure_cache(state, cache)     make cache, cache/req and cache/tmp (0700, this user, no links); refuse anything else
  kit_plugin(home, msl_dir)      the verified kit plugin path, or raise Refused
  start(msl_dir, state, home, log)  `flmslc.py serve <cache> --plugin <kit plugin>` in its own session -> (Popen, cache)
  stop(proc)                     SIGTERM its process group, SIGKILL after 5 s

CLI: flmsl_service.py check MSL_DIR HOME | serve-once MSL_DIR STATE HOME (start, compile one probe shader, stop; exit 0 = works)
"""
import hashlib, json, os, shutil, signal, stat, subprocess, sys, time
from pathlib import Path

TOOLS = ('clang-19', 'opt-19', 'llvm-link-19', 'llvm-as-19')
SOURCES = ('dialect-keywords.json', 'flmslc.py', 'metal_prelude.h', 'flmsl-plugin.cpp', 'make-metallib.py', 'stub-include/metal_stdlib', 'stub-include/simd/simd.h', 'stub-include/TargetConditionals.h')
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
FILE_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC


class Refused(Exception):
    pass


def sha256_hex(data):
    return hashlib.sha256(data).hexdigest()


def receipt(msl_dir):
    h = hashlib.sha256()
    for rel in SOURCES:
        p = Path(msl_dir) / rel
        h.update(rel.encode() + b'\0' + (p.read_bytes() if p.is_file() else b'-') + b'\0')
    return h.hexdigest()[:12]


def plugin_dir_name(msl_dir):
    """kit_native_prebuilt.py stores the plugin under this name: a plugin source change needs a new kit."""
    return 'flmsl-plugin-%s-%s' % (sha256_hex((Path(msl_dir) / 'flmsl-plugin.cpp').read_bytes())[:12], os.uname().machine)


def _trusted_dir(st, owners):
    # Root-owned and not writable by group/other; a root-owned sticky directory (/tmp) is allowed on the way down, since nobody
    # else can rename or remove the root- or owner-made entry below it.
    if not stat.S_ISDIR(st.st_mode) or st.st_uid not in owners:
        return False
    return not st.st_mode & 0o022 or (st.st_uid == 0 and st.st_mode & stat.S_ISVTX)


def _read_trusted(dir_fd, name, owners, limit):
    fd = os.open(name, FILE_FLAGS, dir_fd=dir_fd)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode) or st.st_uid not in owners or st.st_mode & 0o022 or st.st_size > limit:
            raise Refused('untrusted kit file %s (owner %d, mode %o)' % (name, st.st_uid, st.st_mode))
        chunks, left = [], st.st_size + 1
        while left > 0:
            b = os.read(fd, min(left, 1 << 20))
            if not b:
                break
            chunks.append(b); left -= len(b)
        data = b''.join(chunks)
        if len(data) != st.st_size:
            raise Refused('kit file %s changed while read' % name)
        return data
    finally:
        os.close(fd)


def _owners_in_launcher_namespace(owners, path):
    """Inside the account's launcher namespace root's files show as the overflow uid (65534): the kit is on a read-only mount the
    launcher checked before it entered (ui-runtime-inputs/store_trust.py), so for a path there that uid stands for root."""
    import importlib.util
    spec = importlib.util.spec_from_file_location('flmsl_store_trust', Path(__file__).resolve().parents[2] / 'ui-runtime-inputs/store_trust.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return tuple(owners) + (module.OVERFLOW_UID,) if module.shared(path) else owners


def kit_plugin(home, msl_dir, owners=(0,)):
    """The kit's prebuilt plugin: an absolute link-free path whose every directory and the file itself are trusted (root),
    and whose bytes match the kit's meta.json digest for this plugin source. Raise Refused otherwise; never build one."""
    path = Path(os.path.realpath(Path(home) / 'prebuilt-native' / plugin_dir_name(msl_dir)))
    owners = _owners_in_launcher_namespace(owners, path)
    fds = []
    try:
        fd = os.open('/', DIR_FLAGS); fds.append(fd)
        if not _trusted_dir(os.fstat(fd), owners):
            raise Refused('untrusted directory /')
        for part in path.parts[1:]:
            try:
                fd = os.open(part, DIR_FLAGS, dir_fd=fd); fds.append(fd)
            except OSError as e:
                raise Refused('the kit has no MSL compiler plugin at %s (%s)' % (path, e.strerror))
            if not _trusted_dir(os.fstat(fd), owners):
                raise Refused('untrusted directory %s on the way to the MSL compiler plugin' % part)
        try:
            meta = json.loads(_read_trusted(fd, 'meta.json', owners, 1 << 20))
            data = _read_trusted(fd, 'flmsl-plugin.so', owners, 256 << 20)
        except OSError as e:
            raise Refused('the kit has no MSL compiler plugin at %s (%s)' % (path, e.strerror))
        src = sha256_hex((Path(msl_dir) / 'flmsl-plugin.cpp').read_bytes())
        if not isinstance(meta, dict) or meta.get('step') != 'flmsl-plugin' or meta.get('source_sha256') != src:
            raise Refused('the kit plugin record does not name this plugin source')
        if sha256_hex(data) != meta.get('sha256'):
            raise Refused('the kit MSL compiler plugin does not match its recorded digest')
        return str(path / 'flmsl-plugin.so')
    finally:
        for f in fds:
            os.close(f)


def check(msl_dir, home):
    msl_dir = Path(msl_dir)
    if not (msl_dir / 'flmslc.py').is_file():
        return {'usable': False, 'provisioned': False, 'missing': [], 'detail': 'flmslc is not in this kit'}
    missing = [t for t in TOOLS if not shutil.which(t)]
    try:
        kit_plugin(home, msl_dir)
        plugin = None
    except (Refused, OSError) as e:
        plugin = str(e)
    return {'usable': not missing and plugin is None, 'provisioned': True, 'missing': missing, 'receipt': receipt(msl_dir),
            'plugin': plugin or 'kit',
            'hint': ('MSL source compilation (newLibraryWithSource:) needs: sudo apt install clang-19 llvm-19' if missing
                     else 'MSL source compilation is off: ' + plugin if plugin else None)}


def cache_dir(state, msl_dir):
    return Path(state) / 'flmsl' / receipt(msl_dir)


def _own_dir(name, dir_fd, uid):
    try:
        os.mkdir(name, 0o700, dir_fd=dir_fd)
    except FileExistsError:
        pass
    fd = os.open(name, DIR_FLAGS, dir_fd=dir_fd)
    st = os.fstat(fd)
    if st.st_uid != uid or st.st_mode & 0o077:
        os.close(fd)
        raise Refused('%s is not a private directory of uid %d (owner %d, mode %o)' % (name, uid, st.st_uid, st.st_mode & 0o7777))
    return fd


def ensure_cache(state, cache):
    """Create (or check) STATE/flmsl/<receipt>/{req,tmp}: real directories (never followed links), owned by this user, mode
    0700. STATE itself must be this user's. Raise Refused on anything else."""
    state, cache = Path(state), Path(cache)
    if cache.parent != state / 'flmsl' or len(cache.name) != 12 or any(c not in '0123456789abcdef' for c in cache.name):
        raise Refused('the MSL cache must be STATE/flmsl/<receipt>: %s' % cache)
    uid = os.geteuid()
    fds = [os.open(state, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)]
    try:
        st = os.fstat(fds[0])
        if st.st_uid != uid or st.st_mode & 0o022:
            raise Refused('the state %s is not owned by uid %d' % (state, uid))
        fds.append(_own_dir('flmsl', fds[-1], uid))
        fds.append(_own_dir(cache.name, fds[-1], uid))
        for sub in ('req', 'tmp'):
            os.close(_own_dir(sub, fds[-1], uid))
    finally:
        for f in fds:
            os.close(f)
    return cache


def start(msl_dir, state, home, log=None):
    msl_dir = Path(msl_dir)
    plugin = kit_plugin(home, msl_dir)
    cache = ensure_cache(state, cache_dir(state, msl_dir))
    # FLMSL_* overrides are for the developer CLI (flmslc.py compile), never for the service
    env = {k: v for k, v in os.environ.items() if not k.startswith('FLMSL_')}
    env.update(PYTHONDONTWRITEBYTECODE='1', TMPDIR=str(cache / 'tmp'))
    out = open(log, 'ab') if log else subprocess.DEVNULL
    proc = subprocess.Popen([sys.executable, '-B', '-I', str(msl_dir / 'flmslc.py'), 'serve', str(cache), '--plugin', plugin],
                            env=env, stdout=out, stderr=out, stdin=subprocess.DEVNULL, start_new_session=True)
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


def request_key(source, macros):
    """The layer's key (FLIndiumMetal.mm fl_msl_key): SHA-256 of the UTF-8 source, then "\\n<name>=<value>" per macro, sorted."""
    return sha256_hex(source.encode('utf-8') + b''.join(('\n%s=%s' % (k, macros[k])).encode('utf-8') for k in sorted(macros)))


def serve_once(msl_dir, state, home):
    """Start the service, ask for one library the way the layer does (req/<key>.json), wait for it, stop."""
    proc, cache = start(msl_dir, state, home, log=None)
    try:
        key = request_key(PROBE, {})
        tmp = cache / 'req' / ('%s.json.%s.tmp' % (key, os.urandom(6).hex()))   # SEC-H2: req/ is a guest write root: never through
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644), 'w') as f:   # a link
            f.write(json.dumps({'source': PROBE, 'macros': {}}))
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
    if a[:1] == ['check'] and len(a) == 3:
        print(json.dumps(check(a[1], a[2])))
    elif a[:1] == ['serve-once'] and len(a) == 4:
        r = serve_once(a[1], a[2], a[3]); print(json.dumps(r)); sys.exit(0 if r['ok'] else 1)
    else:
        sys.exit(__doc__)
