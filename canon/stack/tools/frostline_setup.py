#!/usr/bin/env python3
"""frostline setup: fetch, decrypt, extract, verify and seal a genuine iOS simulator RuntimeRoot on Linux.

No Apple ID, no Mac, no root. Setup streams Apple's anonymous MobileAsset through libcrypto and unpacks APFS
as it downloads. The legacy file path uses the same source:

  public index2.dvtdownloadableindex -> POST gdmf.apple.com/v2/assets (Apple root CA pinned) -> asset record
  (updates.cdn-apple.com URL, _Measurement-SHA256, ArchiveDecryptionKey)
  -> resumable ranged download (.part, If-Range, SHA-256 == pinned == _Measurement)
  -> AEA decrypt (pinned ipsw `fw aea`, key in a 0600 config file that is deleted in finally; never argv, never logs)
  -> bounded-memory AppleArchive/PBZX stream to the DMG member (archive deleted unless --keep-archive)
  -> vendored 7-Zip 23.01 extracts the RuntimeRoot subtree of the APFS volume (decrypted archive deleted first)
  -> symlinks 7-Zip refuses are restored from the pinned manifest (structured metadata, containment recorded)
  -> verification: every entry against the pinned full manifest (type, size, sha256, symlink text), SystemVersion,
     Mach-O architecture census, counts
  -> sealed as a frostline-runtime-base-layer (lab 2 P77 base_layer.py format: RuntimeRoot + inventory + receipt)
  -> atomic rename into the per-user cache; intermediates removed.

  frostline setup [--build 23F77] [--arch arm64] [--cache-dir DIR] [--keep-archive] [--min-free-gb N]
  frostline setup --import-from DIR        an Xcode/Mac-exported runtime (.simruntime, RuntimeRoot, or .dmg)
  frostline setup --export FILE | --import FILE   canon4.24: move a prepared runtime between machines (- = stdio)
  frostline setup --status | --verify [--deep] | --list | --fetch-tools

Cache layout ($FROSTLINE_CACHE, else $XDG_CACHE_HOME/frostline, else ~/.cache/frostline):
  runtimes/<key>/{RuntimeRoot,inventory.jsonl.xz,receipt.json}   the sealed base layer (read-only)
  runtimes/<key>.setup.json                                         provenance (no key), receipt sha256, counts
  tools/<tool>/...                                                  fetched tools, sha256-verified before use
  work/<key>/                                                       resumable intermediates (removed on success)
"""
import argparse
import base64
import collections
import concurrent.futures
import contextlib
import errno
import fcntl
import grp
import hashlib
import http.client
import importlib.util
import json
import lzma
import os
from pathlib import Path, PurePosixPath
from types import ModuleType
import plistlib
import posixpath
import pwd
import random
import resource
import shutil
import ssl
import stat
import struct
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request

VERSION = '1.1.0'   # devx: stream path, in-flight verification, fused seal, prewarm, human output
HERE = Path(__file__).resolve().parent
SETUP_DATA = HERE.parent / 'setup'          # stack/setup: tools.json, manifests/ (canon4.19: Apple's root CA is fetched, see apple_root)
GDMF = 'https://gdmf.apple.com/v2/assets'
UA = 'frostline-setup/' + VERSION

def _runtime_descriptors() -> ModuleType:
    """canon/stack/runtimes (checkout) or stack/runtimes (kit): one descriptor per runtime build (iOS-version-as-data),
    through frostline_runtimes.py beside this file."""
    import importlib.util as _ilu
    spec = _ilu.spec_from_file_location('frostline_runtimes', HERE / 'frostline_runtimes.py')
    if spec is None or spec.loader is None:
        raise SystemExit("frostline: cannot load the runtime catalog reader")
    m = _ilu.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m.loader()


RD = _runtime_descriptors()
# Pinned builds, generated from the runtime descriptors (canon/stack/runtimes/<key>.json): a new runtime is a descriptor
# file, not a row here. Same field names and values as the hand-written rows they replace (tests/test_runtime_rows.py
# holds the B8 23F77 row and fails if the generated one differs). Rows are setup-key -> row, default runtime first.
BUILDS = RD.setup_rows()
DEFAULT_KEY = RD.default_setup_key()
# runtimes a plain `frostline setup --status` reports even when absent; a partial descriptor (anchors not scanned yet,
# e.g. 27.2 today) is set up only on request (--key/--build) and listed only once installed or in progress
OFFERED = frozenset(d['runtime']['cache_key'] for d in RD.all_descriptors() if d['status'] == 'complete')
KEY_FIELDS = ('ArchiveDecryptionKey',)


class SetupError(Exception):
    pass


def log(msg):
    print('[setup %s] %s' % (time.strftime('%H:%M:%S'), msg), file=sys.stderr, flush=True)


def select(a: argparse.Namespace) -> tuple[str, dict]:
    """(setup key, row) for --key, else --build/--arch, else the descriptor default: the one rule setup, derive and the
    APFS tools share (#1255 review R5)."""
    if getattr(a, 'key', None):
        return a.key, BUILDS[a.key]
    default = BUILDS[DEFAULT_KEY]
    build, arch = getattr(a, 'build', None), getattr(a, 'arch', None)
    if build or arch:
        return build_for(build or default['build'], arch or default['arch'])
    return DEFAULT_KEY, default


def data_only(key: str) -> bool:
    """A partial runtime (not OFFERED) is installed as data only: no derive, no prewarm, the launch generation stays as
    it is (#1255 review R4)."""
    return key not in OFFERED


def require_available(row: dict) -> None:
    """Refuse, before any download or extraction, a runtime whose pinned manifest this kit does not carry (#1255 R4)."""
    if not (SETUP_DATA / row['manifest']).is_file():
        raise SetupError(f"iOS {row['version']} ({row['build']}) is not available in this kit: its manifest {row['manifest']} is not staged")


def list_rows() -> dict:
    """`setup --list` rows with the descriptor status and whether this kit can set them up."""
    return {k: dict({x: v[x] for x in ('platform', 'version', 'build', 'arch', 'archive_bytes', 'archive_sha256', 'runtime_bytes')},
                    status='complete' if k in OFFERED else 'partial', available=(SETUP_DATA / v['manifest']).is_file())
            for k, v in BUILDS.items()}


def build_for(build, arch):
    for key, row in BUILDS.items():
        if row['build'] == build and row['arch'] == arch:
            return key, row
    raise SetupError('build %s/%s is not pinned (frostline setup --list)' % (build, arch))


_T0 = time.monotonic() if 'time' in globals() else None


def _progress(name):   # canon4.10 (fresh-VM K9): one stderr line per stage, so a 15 min setup is never silent
    import time as _t
    global _T0
    _T0 = _T0 or _t.monotonic()
    print('frostline setup: stage %s (+%.0f s)' % (name, _t.monotonic() - _T0), file=sys.stderr, flush=True)


def _derive(a):
    """canon4.10: derive this machine's launch inputs from the published layer (installed kit only)."""
    home = os.environ.get('FROSTLINE_HOME')
    if not home:
        return {'derive': 'skipped (lab tree: not an installed kit)'}
    _progress('derive')
    env = dict(os.environ, FROSTLINE_CACHE=str(cache_root(a.cache_dir)))
    argv = [sys.executable, '-B', '-I', str(Path(home) / 'stack/tools/frostline_derive.py')]
    if a.xctest_platform:
        argv += ['--xctest-platform', a.xctest_platform]
    p = subprocess.run(argv, env=env, capture_output=True, text=True)
    if p.returncode:
        raise SetupError('derive failed: ' + (p.stderr or p.stdout)[-600:])
    return json.loads(p.stdout.strip().splitlines()[-1])


def cache_root(arg):
    if arg:
        return Path(arg).expanduser().resolve()
    if os.environ.get('FROSTLINE_CACHE'):
        return Path(os.environ['FROSTLINE_CACHE']).expanduser().resolve()
    if os.environ.get('FROSTLINE_HOME'):   # canon4.10: an installed box keeps the runtime with its state (one location)
        return (Path(os.environ.get('FROSTLINE_STATE') or os.path.expanduser('~/.local/state/frostline')) / 'cache').resolve()
    base = os.environ.get('XDG_CACHE_HOME') or os.path.expanduser('~/.cache')
    return Path(base).resolve() / 'frostline'


def sha_file(path, bufsize=1 << 22):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        while b := f.read(bufsize):
            h.update(b)
    return h.hexdigest()


def sanitize(obj):
    """Drop every key-bearing field (recursively) before anything is stored or printed."""
    if isinstance(obj, dict):
        return {k: sanitize(v) for k, v in obj.items() if k not in KEY_FIELDS and 'Key' not in k}
    if isinstance(obj, list):
        return [sanitize(v) for v in obj]
    return obj


def atomic_write(path, data):
    path = Path(path)
    tmp = path.with_name('.%s.%d.tmp' % (path.name, os.getpid()))
    tmp.write_bytes(data if isinstance(data, bytes) else data.encode())
    os.replace(tmp, path)


def free_bytes(path):
    s = os.statvfs(path)
    return s.f_bavail * s.f_frsize


class DiskSampler:
    """Samples used bytes of the cache filesystem every second (peak delta vs start) + our own intermediates."""

    def __init__(self, path):
        self.path = str(path)
        s = os.statvfs(self.path)
        self.start_used = (s.f_blocks - s.f_bfree) * s.f_frsize
        self.peak_used = self.start_used
        self.min_free = free_bytes(self.path)
        self._stop = threading.Event()
        self._t = threading.Thread(target=self._run, daemon=True)
        self._t.start()

    def _run(self):
        while not self._stop.wait(1.0):
            s = os.statvfs(self.path)
            self.peak_used = max(self.peak_used, (s.f_blocks - s.f_bfree) * s.f_frsize)
            self.min_free = min(self.min_free, s.f_bavail * s.f_frsize)

    def stop(self):
        self._stop.set()
        self._t.join()
        return {'peak_used_delta_bytes': self.peak_used - self.start_used, 'min_free_bytes': self.min_free}


# ---------------------------------------------------------------------------------------------------------- tools

def load_tools_table():
    return json.loads((SETUP_DATA / 'tools.json').read_text())


def machine():
    m = os.uname().machine
    return {'aarch64': 'linux-arm64', 'arm64': 'linux-arm64', 'x86_64': 'linux-amd64'}.get(m, 'linux-' + m)


def fetch(url, dest, sha256, timeout=120):
    dest = Path(dest)
    tmp = dest.with_name(dest.name + '.part')
    req = urllib.request.Request(url, headers={'User-Agent': UA})
    with urllib.request.urlopen(req, timeout=timeout) as r, open(tmp, 'wb') as f:
        shutil.copyfileobj(r, f, 1 << 20)
    got = sha_file(tmp)
    if got != sha256:
        tmp.unlink()
        raise SetupError('%s: sha256 %s, pinned %s' % (url, got, sha256))
    os.replace(tmp, dest)


def pinned_tool(name, spec, cache, tools_dir=None, fetch_missing=True):
    plat = machine()
    row = spec.get(plat)
    if row is None:
        raise SetupError('no pinned %s build for %s' % (name, plat))
    binary = row['binary']
    version = spec['version']
    if name == 'ipsw':
        dest = cache / 'tools' / 'ipsw' / ('%s-%s' % (version, plat))
    else:
        dest = cache / 'tools' / ('%s-%s-%s' % (name, version, plat))
    candidates = []
    if tools_dir:
        candidates.append(Path(tools_dir) / name / binary)
    candidates += [SETUP_DATA / 'vendor' / name / binary, dest / binary]

    try:
        for path in candidates:
            if path.is_file() and os.access(path, os.X_OK) and sha_file(path) == row['binary_sha256']:
                return path
        if not fetch_missing:
            raise SetupError('no local executable matches the pin')
        dest.mkdir(parents=True, exist_ok=True, mode=0o700)
        log('fetching %s %s (%s)' % (name, version, row['url']))
        # A private directory on the destination filesystem keeps concurrent or failed
        # downloads from sharing temporary names. Only the verified executable is published.
        with tempfile.TemporaryDirectory(prefix='.fetch-', dir=dest) as scratch:
            arc = Path(scratch) / row['archive_name']
            tmp = Path(scratch) / binary
            fetch(row['url'], arc, row['archive_sha256'])
            with tarfile.open(arc) as t:
                member = t.getmember(row['archive_member'])
                if not member.isfile():
                    raise SetupError('%s archive member is not a regular file' % binary)
                with t.extractfile(member) as src, tmp.open('xb') as f:
                    shutil.copyfileobj(src, f)
            if sha_file(tmp) != row['binary_sha256']:
                raise SetupError('%s binary sha256 differs from pin' % name)
            tmp.chmod(0o755)
            os.replace(tmp, dest / binary)
    except (SetupError, OSError, http.client.HTTPException, tarfile.TarError, KeyError, EOFError) as e:
        raise SetupError('could not prepare pinned setup tool %s %s (%s): %s. '
                         'Offline, supply the verified executable at DIR/%s/%s with --tools-dir DIR.'
                         % (name, version, plat, e, name, binary)) from e
    return dest / binary


def tools(cache, tools_dir=None, fetch_missing=True):
    """Resolve the tools for streaming setup. Legacy AEA decryption resolves ipsw separately."""
    table = load_tools_table()['tools']
    out = {name: pinned_tool(name, spec, cache, tools_dir, fetch_missing) for name, spec in table.items()
           if name not in ('apple_root_ca', 'ipsw')}
    out['apple_root_ca'] = apple_root(table['apple_root_ca'], cache, fetch_missing)
    return out


def apple_root(root, cache, fetch_missing=True):
    """canon4.19 r1: Apple's root certificate (the trust anchor for gdmf.apple.com) is fetched from its public URL into the cache
    and checked against the sha256 pinned in tools.json. No kit, patch or repository carries the file any more (canon4.18 H10
    shipped it in stack/setup). A copy beside tools.json is still used when it matches the pin."""
    for c in (SETUP_DATA / root['file'], cache / 'tools' / 'apple-root' / root['file']):
        if c.is_file() and sha_file(c) == root['sha256']:
            return c
    if not fetch_missing:
        raise SetupError('Apple root CA not in the cache (run frostline setup --fetch-tools)')
    d = cache / 'tools' / 'apple-root'
    d.mkdir(parents=True, exist_ok=True)
    log('fetching Apple root CA (%s)' % root['url'])
    fetch(root['url'], d / root['file'], root['sha256'])
    return d / root['file']


def apple_ctx(cer_path):
    der = Path(cer_path).read_bytes()
    pem = ssl.DER_cert_to_PEM_cert(der)
    ctx = ssl.create_default_context()  # system roots for the CDN + Apple root for gdmf (self-signed chain on Linux)
    ctx.load_verify_locations(cadata=pem)
    return ctx


# ------------------------------------------------------------------------------------------------------- resolve

def resolve(row, ctx):
    """Anonymous Pallas query. Returns (sanitized asset record, url, key). The key lives only in the return value."""
    body = json.dumps({'AssetAudience': row['asset_audience'], 'AssetType': row['asset_type'], 'ClientVersion': 2,
                       'RequestedBuild': row['build']}).encode()
    req = urllib.request.Request(GDMF, data=body, headers={'Content-Type': 'application/json', 'User-Agent': UA})
    last = None
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, context=ctx, timeout=45) as r:
                raw = r.read()
            break
        except (urllib.error.URLError, OSError) as e:
            last = e
            time.sleep(2 ** attempt)
    else:
        raise SetupError('gdmf.apple.com unreachable: %s' % type(last).__name__)
    parts = raw.split(b'.')
    if len(parts) != 3:
        raise SetupError('unexpected Pallas response shape')
    data = json.loads(base64.urlsafe_b64decode(parts[1] + b'==='))
    want_arch = [row['arch']]
    match = [a for a in data.get('Assets', []) if a.get('Build') == row['build'] and a.get('Architectures') == want_arch]
    if len(match) != 1:
        raise SetupError('Pallas returned %d records for %s %s' % (len(match), row['build'], row['arch']))
    a = match[0]
    key = a.get('ArchiveDecryptionKey')
    if not key:
        raise SetupError('Pallas record carries no archive key')
    url = a['__BaseURL'] + a['__RelativePath']
    if not url.startswith('https://updates.cdn-apple.com/'):
        raise SetupError('unexpected archive host')
    meas = a.get('_Measurement-SHA256')
    meas_hex = base64.b64decode(meas).hex() if meas else None
    if a.get('_DownloadSize') != row['archive_bytes']:
        raise SetupError('Pallas size %s differs from pinned %d' % (a.get('_DownloadSize'), row['archive_bytes']))
    if meas_hex != row['archive_sha256']:
        raise SetupError('Pallas _Measurement-SHA256 differs from the pinned archive sha256')
    rec = sanitize({k: a.get(k) for k in ('Build', 'SimulatorVersion', 'Architectures', 'AssetFormat', '_DownloadSize',
                                          '_UnarchivedSize', '_Measurement-SHA256', '__RelativePath', '__BaseURL')})
    rec['measurement_sha256_hex'] = meas_hex
    return rec, url, key


# ------------------------------------------------------------------------------------------------------ download

def download(url_fn, dest, row, state, save_state, max_attempts=12):
    """Single-stream ranged download into dest.part with resume. SHA-256 is computed while streaming (the existing
    prefix is re-hashed on resume). url_fn() re-resolves an expired URL."""
    dest = Path(dest)
    part = dest.with_name(dest.name + '.part')
    total = row['archive_bytes']
    if dest.exists():
        if dest.stat().st_size == total and state.get('archive_sha256') == row['archive_sha256']:
            return {'resumed_from': total, 'seconds': 0.0, 'already_complete': True}
        dest.rename(part)
    h = hashlib.sha256()
    offset = part.stat().st_size if part.exists() else 0
    if offset > total:
        part.unlink()
        offset = 0
    if offset and state.get('validator') is None:
        log('partial archive without a stored validator: restarting')
        part.unlink()
        offset = 0
    if offset:
        log('resuming at %.2f GB: re-hashing the existing prefix' % (offset / 1e9))
        with open(part, 'rb') as f:
            left = offset
            while left:
                b = f.read(min(1 << 22, left))
                if not b:
                    raise SetupError('partial archive shrank while hashing')
                h.update(b)
                left -= len(b)
    resumed_from = offset
    t0 = time.monotonic()
    url = url_fn()
    attempts = 0
    last_report = time.monotonic()
    while offset < total:
        attempts += 1
        if attempts > max_attempts:
            raise SetupError('download failed after %d attempts' % max_attempts)
        headers = {'User-Agent': UA, 'Accept-Encoding': 'identity', 'Range': 'bytes=%d-' % offset}
        if offset and state.get('validator'):
            headers['If-Range'] = state['validator']
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=60) as r:
                cr = r.headers.get('Content-Range', '')
                validator = r.headers.get('ETag') or r.headers.get('Last-Modified')
                if r.status == 200:
                    if offset:
                        log('server ignored the range or the object changed: restarting from 0')
                    offset = 0
                    h = hashlib.sha256()
                    mode = 'wb'
                    if r.headers.get('Content-Length') and int(r.headers['Content-Length']) != total:
                        raise SetupError('content length %s differs from pinned %d' % (r.headers['Content-Length'], total))
                elif r.status == 206:
                    if not cr.startswith('bytes %d-' % offset) or not cr.endswith('/%d' % total):
                        raise SetupError('unsafe Content-Range %r for offset %d' % (cr, offset))
                    mode = 'ab'
                else:
                    raise SetupError('HTTP %d' % r.status)
                if validator and validator != state.get('validator'):
                    state['validator'] = validator
                    save_state()
                with open(part, mode) as f:
                    while True:
                        b = r.read(1 << 23)
                        if not b:
                            break
                        if offset + len(b) > total:
                            raise SetupError('server sent more than the pinned size')
                        f.write(b)
                        h.update(b)
                        offset += len(b)
                        if time.monotonic() - last_report > 15:
                            last_report = time.monotonic()
                            rate = (offset - resumed_from) / max(1e-6, last_report - t0)
                            log('download %.2f / %.2f GB (%.0f MB/s)' % (offset / 1e9, total / 1e9, rate / 1e6))
                    f.flush()
                    os.fsync(f.fileno())
        except urllib.error.HTTPError as e:
            if e.code in (403, 404, 410):
                log('HTTP %d: re-resolving the asset URL' % e.code)
                url = url_fn()
            elif e.code == 416:
                offset = part.stat().st_size
            time.sleep(min(30, 2 ** attempts))
        except (urllib.error.URLError, OSError, TimeoutError) as e:
            log('transfer interrupted at %.2f GB (%s): retrying' % (offset / 1e9, type(e).__name__))
            offset = part.stat().st_size if part.exists() else 0
            # The in-memory hash may be ahead of the file after a partial write: re-hash the prefix.
            h = hashlib.sha256()
            with open(part, 'rb') as f:
                left = offset
                while left:
                    b = f.read(min(1 << 22, left))
                    h.update(b)
                    left -= len(b)
            time.sleep(min(30, 2 ** attempts))
    if part.stat().st_size != total:
        raise SetupError('archive length mismatch')
    digest = h.hexdigest()
    if digest != row['archive_sha256']:
        part.unlink()
        raise SetupError('archive sha256 %s differs from pinned/_Measurement %s (partial removed)' % (digest, row['archive_sha256']))
    os.replace(part, dest)
    state['archive_sha256'] = digest
    save_state()
    secs = time.monotonic() - t0
    return {'resumed_from': resumed_from, 'seconds': secs, 'bytes_transferred': total - resumed_from,
            'mb_per_s': (total - resumed_from) / max(1e-6, secs) / 1e6, 'sha256': digest, 'attempts': attempts}


# ------------------------------------------------------------------------------------------------------- decrypt

def run_capped(argv, logpath, env, cap=1 << 20, secret=None, pass_fds: tuple[int, ...] = ()):
    """Run argv with stdout+stderr to a capped log. If the secret appears in the output it is redacted (and
    reported as such); it is never in argv or env."""
    t0 = time.monotonic()
    before = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    with tempfile.TemporaryFile() as out:
        p = subprocess.run(argv, stdout=out, stderr=subprocess.STDOUT, env=env, stdin=subprocess.DEVNULL, pass_fds=pass_fds)
        out.seek(0)
        data = out.read(cap + 1)
    redacted = False
    if secret and secret.encode() in data:
        data = data.replace(secret.encode(), b'[REDACTED]')
        redacted = True
    if len(data) > cap:
        data = data[:cap] + b'\n[log capped]\n'
    Path(logpath).write_bytes(data)
    after = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    return p.returncode, {'seconds': time.monotonic() - t0, 'exit': p.returncode,
                          'child_maxrss_kb': max(after, before), 'secret_redacted_from_log': redacted}


def decrypt(ipsw, archive, outdir, key, work, logpath, jobs):
    outdir = Path(outdir)
    if outdir.exists():
        shutil.rmtree(outdir)
    outdir.mkdir()
    priv = Path(tempfile.mkdtemp(prefix='.k-', dir=work))
    os.chmod(priv, 0o700)
    fd, cfg = tempfile.mkstemp(prefix='ipsw-', suffix='.json', dir=priv)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, 'w') as f:
            json.dump({'fw': {'aea': {'key-val': key}}}, f)
        home = Path(work) / 'home'
        tmpd = Path(work) / 'tmp'
        home.mkdir(exist_ok=True)
        tmpd.mkdir(exist_ok=True)
        env = {'PATH': '/usr/bin:/bin', 'HOME': str(home), 'TMPDIR': str(tmpd), 'GOMAXPROCS': str(jobs),
               'GOMEMLIMIT': '1GiB', 'LANG': 'C'}
        code, meta = run_capped([str(ipsw), '--no-color', '--config', cfg, 'fw', 'aea', str(archive), '--output', str(outdir)],
                                logpath, env, secret=key)
    finally:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(cfg)
        shutil.rmtree(priv, ignore_errors=True)
    meta['key_file_removed'] = not os.path.exists(cfg)
    if code != 0:
        raise SetupError('AEA decryption failed (exit %d; log %s)' % (code, logpath))
    outs = [p for p in outdir.iterdir() if p.is_file()]
    if len(outs) != 1:
        raise SetupError('AEA decryption produced %d files' % len(outs))
    with open(outs[0], 'rb') as f:
        if f.read(4) != b'AA01':
            raise SetupError('decrypted payload is not AA01')
    meta['bytes'] = outs[0].stat().st_size
    return outs[0], meta


# -------------------------------------------------------------------------------- AppleArchive / PBZX streaming

AA_SIZES = {'1': 1, '2': 2, '4': 4, '8': 8, 'A': 2, 'B': 4, 'C': 8, 'S': 8, 'T': 12, 'F': 4}


def aa_fields(h):
    out = {}
    i = 0
    while i < len(h):
        key = h[i:i + 3].decode('ascii')
        typ = chr(h[i + 3])
        i += 4
        if typ == 'P':
            n = int.from_bytes(h[i:i + 2], 'little')
            i += 2
        else:
            n = AA_SIZES.get(typ)
        if n is None or i + n > len(h):
            raise SetupError('unsupported or truncated AppleArchive field %r' % key)
        val = h[i:i + n]
        i += n
        out[key] = val.decode() if typ == 'P' else int.from_bytes(val, 'little')
    return out


def read_exact(r, n):
    b = r.read(n)
    if len(b) != n:
        raise SetupError('truncated AppleArchive')
    return b


def aa_header(r):
    b = r.read(6)
    if not b:
        return None
    if len(b) != 6 or b[:4] != b'AA01':
        raise SetupError('expected AA01 header')
    return aa_fields(read_exact(r, int.from_bytes(b[4:], 'little') - 6))


def pbzx_blocks(f, n, jobs):
    """Yield decompressed PBZX blocks in order; at most 2*jobs blocks (<= 64 MiB each) in flight."""
    start = f.tell()
    if read_exact(f, 4) != b'pbzx':
        raise SetupError('expected pbzx stream')
    read_exact(f, 8)

    def dec(item):
        size, packed, data = item
        out = data if size == packed else lzma.decompress(data)
        if len(out) != size:
            raise SetupError('invalid pbzx block size')
        return out

    with concurrent.futures.ThreadPoolExecutor(jobs) as pool:
        pending = []
        while f.tell() < start + n or pending:
            while f.tell() < start + n and len(pending) < 2 * jobs:
                size, packed = struct.unpack('>QQ', read_exact(f, 16))
                if max(size, packed) > 64 * 1024 * 1024:
                    raise SetupError('oversize pbzx block')
                pending.append(pool.submit(dec, (size, packed, read_exact(f, packed))))
            yield pending.pop(0).result()
    if f.tell() != start + n:
        raise SetupError('invalid pbzx framing')


class ChunkReader:
    def __init__(self, it):
        self.it = iter(it)
        self.buf = memoryview(b'')

    def read(self, n):
        out = bytearray()
        while len(out) < n:
            if not len(self.buf):
                try:
                    self.buf = memoryview(next(self.it))
                except StopIteration:
                    break
            take = min(n - len(out), len(self.buf))
            out += self.buf[:take]
            self.buf = self.buf[take:]
        return bytes(out)

    def drain(self):
        for _ in self.it:
            pass


def unpack_dmg(aa_path, member, dest, jobs):
    """Stream the AA01 archive and write only the pinned DMG member (other members are read and discarded)."""
    t0 = time.monotonic()
    rows = []
    found = False
    with open(aa_path, 'rb') as f:
        while (h := aa_header(f)) is not None:
            if h.get('YOP') != ord('E'):
                f.seek(h.get('DAT', 0), 1)
                continue
            r = ChunkReader(pbzx_blocks(f, h['DAT'], jobs))
            while (e := aa_header(r)) is not None:
                if e.get('TYP') != ord('F'):
                    raise SetupError('unexpected non-file AppleArchive entry')
                p = PurePosixPath(e['PAT'])
                if p.is_absolute() or '..' in p.parts:
                    raise SetupError('unsafe AppleArchive path')
                remaining = e.get('DAT', 0)
                rows.append({'path': str(p), 'bytes': remaining})
                if str(p) == member:
                    found = True
                    tmp = Path(str(dest) + '.part')
                    with open(tmp, 'wb') as out:
                        while remaining:
                            b = read_exact(r, min(1 << 22, remaining))
                            out.write(b)
                            remaining -= len(b)
                        out.flush()
                        os.fsync(out.fileno())
                    os.replace(tmp, dest)
                else:
                    while remaining:
                        remaining -= len(read_exact(r, min(1 << 22, remaining)))
                if e.get('YEC'):
                    read_exact(r, e['YEC'])
            r.drain()
    if not found:
        raise SetupError('DMG member %s not in the archive' % member)
    return {'seconds': time.monotonic() - t0, 'members': rows, 'self_maxrss_kb': resource.getrusage(resource.RUSAGE_SELF).ru_maxrss}


# ------------------------------------------------------------------------------------------------------ extract

# the installer's nologin account: nothing but 7-Zip on a .dmg the caller named ever runs as it
EXTRACT_ACCOUNT = 'frostline-extract'
# how deep the extractor's tree may go: Apple's runtime is under 30
EXTRACT_DEPTH = 128


def extractor_account() -> pwd.struct_passwd:
    try:
        pw = pwd.getpwnam(EXTRACT_ACCOUNT)
    except KeyError:
        raise SetupError(f'no account {EXTRACT_ACCOUNT} to unpack a .dmg as: run the installer of this kit, which creates it') from None
    if pw.pw_uid == 0 or pw.pw_gid == 0 or not pw.pw_shell.endswith(('/nologin', '/false')):
        raise SetupError(f'the account {EXTRACT_ACCOUNT} must be a system account that cannot log in: remove it and run the installer again')
    try:
        group = grp.getgrgid(pw.pw_gid)
    except KeyError:
        group = None
    if (pw.pw_uid >= 1000 or group is None or group.gr_name != EXTRACT_ACCOUNT or set(group.gr_mem) - {EXTRACT_ACCOUNT}
            or set(os.getgrouplist(EXTRACT_ACCOUNT, pw.pw_gid)) != {pw.pw_gid}):
        raise SetupError(f'the account {EXTRACT_ACCOUNT} must be a system account in a group of its own and no other: '
                         'remove it and run the installer again')
    return pw


def inside(base: Path | str, rel: str) -> Path:
    """BASE/REL, refused when a link on the way leads anywhere else: the names below BASE came out of an archive."""
    path = Path(base) / rel
    if os.path.realpath(path) != os.path.normpath(os.path.join(os.path.realpath(base), rel)):
        raise SetupError(f'{rel or "."} leads through a link out of its place in {base}')
    return path


def copy_bytes(src: int, dst: int) -> None:
    try:
        while os.copy_file_range(src, dst, 1 << 30):
            pass
    except OSError as error:
        if error.errno not in (errno.EXDEV, errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP):
            raise
        while block := os.read(src, 1 << 22):   # both offsets are where the kernel's copy stopped
            view = memoryview(block)
            while view:
                view = view[os.write(dst, view):]


def take_tree(source: Path, out: Path, uid: int) -> dict[str, float]:
    """What the extractor (UID, which has exited) left at SOURCE, as new files of the caller's at OUT. None of the extractor's own
    inodes is kept: a descriptor or a socket may have carried one to another account, which could write it after any chown. Every
    entry must be the extractor's own folder, link or singly-linked file; each source file goes as soon as it is copied, so the
    disk holds the tree about once. The caller chooses every mode: folders are 0755, and a file is 0755 when any of its execute
    bits is set and 0644 otherwise. Nothing else of the extractor's mode is kept, so no copy is writable by another account or
    set-id; the seal then takes the final modes from the pinned manifest."""
    started = time.monotonic()
    done = {'files': 0, 'bytes': 0}
    folder = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW

    def refuse(rel: str, what: str) -> None:
        raise SetupError(f'the extractor left {what}: {rel or "its output folder"}')

    def owned(rel: str, s: os.stat_result) -> os.stat_result:
        if s.st_uid != uid:
            refuse(rel, f'something of uid {s.st_uid}')
        return s

    def times(s: os.stat_result) -> tuple[int, int]:
        return s.st_atime_ns, s.st_mtime_ns

    def file(src: int, dst: int, name: str, rel: str) -> None:
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=src)
        try:
            s = owned(rel, os.fstat(fd))
            if not stat.S_ISREG(s.st_mode):
                refuse(rel, 'something that is no file')
            if s.st_nlink > 1:
                refuse(rel, 'a file with another hard link')
            new = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600, dir_fd=dst)
            try:
                copy_bytes(fd, new)
                os.fchmod(new, 0o755 if s.st_mode & 0o111 else 0o644)
                os.utime(new, ns=times(s))
            finally:
                os.close(new)
            done['files'] += 1
            done['bytes'] += s.st_size
        finally:
            os.close(fd)

    def tree(src: int, dst: int, rel: str, depth: int) -> None:
        s = owned(rel, os.fstat(src))
        for name in os.listdir(src):
            at = posixpath.join(rel, name)
            entry = owned(at, os.stat(name, dir_fd=src, follow_symlinks=False))
            if stat.S_ISDIR(entry.st_mode):
                if depth >= EXTRACT_DEPTH:
                    refuse(at, 'folders nested too deeply')
                os.mkdir(name, 0o700, dir_fd=dst)
                below = os.open(name, folder, dir_fd=src)
                try:
                    new = os.open(name, folder, dir_fd=dst)
                    try:
                        tree(below, new, at, depth + 1)
                    finally:
                        os.close(new)
                finally:
                    os.close(below)
                with contextlib.suppress(OSError):
                    os.rmdir(name, dir_fd=src)
                continue
            if stat.S_ISLNK(entry.st_mode):
                os.symlink(os.readlink(name, dir_fd=src), name, dir_fd=dst)
                os.utime(name, ns=times(entry), dir_fd=dst, follow_symlinks=False)
            elif stat.S_ISREG(entry.st_mode):
                file(src, dst, name, at)
            else:
                refuse(at, 'a special file')
            with contextlib.suppress(OSError):
                os.unlink(name, dir_fd=src)
        os.fchmod(dst, 0o755)
        os.utime(dst, ns=times(s))

    out.mkdir(exist_ok=True)
    src = os.open(source, folder)
    try:
        dst = os.open(out, folder)
        try:
            tree(src, dst, '', 0)
        finally:
            os.close(dst)
    finally:
        os.close(src)
    return {**done, 'seconds': time.monotonic() - started}


def seven_zip(sevenz: Path | str, dmg: Path | str, out: Path | str, patterns: list[str], logpath: Path | str,
              apart: Path | None = None) -> tuple[int, dict[str, object]]:
    """7-Zip's `x` of the patterns from the .dmg into out (absent or empty). APART is for a .dmg the caller names
    (--import-from, --runtime-tools-dmg): those bytes are anyone's, so root never parses them, and trusts nothing the program
    that did leaves behind. 7-Zip runs as the account EXTRACT_ACCOUNT with no group or capability, in PID and network namespaces
    of its own, into a folder below APART that only that account has; the program and the .dmg are descriptors root opened. What
    it wrote is copied into files of root's own after it has exited (take_tree)."""
    def argv(exe: Path | str, src: Path | str, dst: Path | str) -> list[str]:
        return [str(exe), 'x', str(src), '-o' + str(dst), '-y', '-bso0', '-bsp0', '-bse1', *patterns]
    env = {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'}
    if apart is None or os.geteuid() != 0:
        return run_capped(argv(sevenz, dmg, out), logpath, env)
    pw = extractor_account()
    fds, box = [], None
    try:
        fds = [os.open(sevenz, os.O_RDONLY), os.open(dmg, os.O_RDONLY)]
        if not os.fstat(fds[1]).st_mode & stat.S_IROTH:
            raise SetupError(f'{dmg} is unpacked without root and must be readable by every account: chmod a+r it')
        box = Path(tempfile.mkdtemp(prefix='.extract-', dir=str(apart)))
        os.symlink(f'/proc/self/fd/{fds[1]}', box / 'in.dmg')   # 7-Zip knows a .dmg by its name
        os.chown(box, pw.pw_uid, pw.pw_gid)
        code, meta = run_capped(['/usr/bin/unshare', '--pid', '--net', '--fork', '--kill-child', '--', '/usr/bin/setpriv',
                                 f'--reuid={pw.pw_uid}', f'--regid={pw.pw_gid}', '--clear-groups', '--inh-caps=-all',
                                 '--no-new-privs', '--', *argv(f'/proc/self/fd/{fds[0]}', box / 'in.dmg', box / 'out')],
                                logpath, env, pass_fds=tuple(fds))
        meta['extractor_uid'] = pw.pw_uid
        if code in (0, 2):   # 2: finished, with links it refused; any other end publishes nothing
            try:
                made = os.lstat(box / 'out')
            except FileNotFoundError:
                made = None
            if made is not None:
                if not stat.S_ISDIR(made.st_mode):
                    raise SetupError('the extractor left something other than a folder as its output')
                meta['copy'] = take_tree(box / 'out', Path(out), pw.pw_uid)
                fix_7z_absolute_links(out, box / 'out', str(out) + '/')   # as if 7-Zip had written into out itself
        return code, meta
    finally:
        for fd in fds:
            os.close(fd)
        if box:
            # The box was the extractor's, and a descriptor to it may be another account's by now: take it back, then remove it
            # without a chmod by path (shutil.rmtree walks by descriptor and follows no link).
            os.chown(box, 0, 0)
            os.chmod(box, 0o700)
            shutil.rmtree(box)


def extract_root(sevenz, dmg, volume_dir, prefix, logpath, apart: Path | None = None):
    """The runtime root from the .dmg, at volume_dir/prefix. A failure leaves no volume_dir."""
    if Path(volume_dir).exists():
        force_rmtree(volume_dir)
    Path(volume_dir).mkdir(parents=True)
    try:
        code, meta = seven_zip(sevenz, dmg, volume_dir, [prefix + '/*'], logpath, apart)
        refused = []
        other = []
        for line in Path(logpath).read_text(errors='replace').splitlines():
            if not line.strip():
                continue
            m = 'ERROR: Dangerous symbolic link path was ignored : '
            if line.startswith(m):
                refused.append(line[len(m):].split(' : ', 1)[0])
            elif line.startswith(('ERROR', 'Error', 'Can not', 'Sub items Errors', 'Archives with Errors', 'Errors:')):
                if not line.startswith(('Sub items Errors', 'Archives with Errors', 'Errors:')):
                    other.append(line)
        if code not in (0, 2) or other or (code == 2 and not refused):
            raise SetupError('7-Zip extraction failed (exit %d; %d unexpected errors; log %s)' % (code, len(other), logpath))
        meta['refused_symlinks'] = len(refused)
        root = inside(volume_dir, prefix)
        if not (root / 'System/Library/CoreServices/SystemVersion.plist').is_file():
            raise SetupError('extracted volume has no RuntimeRoot')
    except BaseException:
        force_rmtree(volume_dir)   # a failed or hostile image must not keep the store's disk
        raise
    return root, meta


def force_rmtree(path):
    path = Path(path)
    if not path.exists() and not path.is_symlink():
        return
    for parent, dirs, _ in os.walk(path):
        for d in dirs:
            p = os.path.join(parent, d)
            if not os.path.islink(p):
                with contextlib.suppress(OSError):
                    os.chmod(p, 0o700)
    with contextlib.suppress(OSError):
        os.chmod(path, 0o700)
    shutil.rmtree(path)


# --------------------------------------------------------------------------------------------------- manifest

def load_manifest(row):
    path = SETUP_DATA / row['manifest']
    digest = hashlib.sha256()
    rows = {}
    pre = row['manifest_prefix']
    with lzma.open(path, 'rb') as f:
        for line in f:
            digest.update(line)
            try:
                r = json.loads(line)
            except ValueError:
                continue
            p = r.get('path', '')
            if p.startswith(pre):
                kind = {'file': 'f', 'hardlink': 'f', 'dir': 'd', 'symlink': 'l'}.get(r.get('type'), '?')
                rows[p[len(pre):]] = (kind, r.get('size'), r.get('sha256'), r.get('target'), bool(r.get('mode', 0) & 0o111))
    if digest.hexdigest() != row['manifest_sha256']:
        raise SetupError('vendored manifest differs from its pin')
    return rows


def fix_7z_absolute_links(root, volume_dir, to: str = '/'):
    """7-Zip (Linux) extracts an absolute symlink '/X' as '<output dir>/X'. Strip that prefix so the link text is
    Apple's again (MEASURED 23F77: 178 of 317 links). Only links whose text starts with the output dir are touched."""
    pre = str(Path(volume_dir).resolve()) + '/'
    pre2 = str(volume_dir) + '/'
    fixed = 0
    for parent, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            p = os.path.join(parent, name)
            if os.path.islink(p):
                t = os.readlink(p)
                for x in (pre, pre2):
                    if t.startswith(x):
                        os.unlink(p)
                        os.symlink(to + t[len(x):], p)
                        fixed += 1
                        break
    return fixed


def restore_links(root, manifest):
    """Create manifest symlinks that are absent on disk (7-Zip refuses links it deems dangerous)."""
    out = []
    for rel, r in sorted(manifest.items()):
        if r[0] != 'l':
            continue
        p = inside(root, posixpath.dirname(rel)) / posixpath.basename(rel)
        if p.is_symlink() or p.exists():
            continue
        if not p.parent.is_dir():
            raise SetupError('cannot restore link (parent missing): ' + rel)
        target = r[3]
        dest = posixpath.normpath(posixpath.join(posixpath.dirname(rel), target))
        contained = not posixpath.isabs(target) and dest != '..' and not dest.startswith('../')
        os.symlink(target, p)
        out.append({'path': rel, 'target': target, 'contained': contained})
    return out


def verify_tree(root, manifest, row, jobs):
    """Every entry against the pinned manifest; SystemVersion; Mach-O census. Returns (report, sha cache)."""
    t0 = time.monotonic()
    walked = {}
    for parent, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            path = os.path.join(parent, name)
            walked[os.path.relpath(path, root)] = os.lstat(path)
    missing = sorted(set(manifest) - set(walked))
    extra = sorted(set(walked) - set(manifest))
    type_diff, size_diff, link_diff, exec_diff = [], [], [], []
    files = []
    counts = {'f': 0, 'd': 0, 'l': 0, 'other': 0}
    for rel, s in walked.items():
        k = 'd' if stat.S_ISDIR(s.st_mode) else 'l' if stat.S_ISLNK(s.st_mode) else 'f' if stat.S_ISREG(s.st_mode) else 'other'
        counts[k] += 1
        r = manifest.get(rel)
        if r is None:
            continue
        if r[0] != k:
            type_diff.append(rel)
        elif k == 'l':
            if os.readlink(os.path.join(root, rel)) != r[3]:
                link_diff.append(rel)
        elif k == 'f':
            if s.st_size != r[1]:
                size_diff.append(rel)
            else:
                files.append(rel)
            if bool(s.st_mode & 0o100) != r[4]:
                exec_diff.append(rel)

    census = {'thin_arm64': 0, 'thin_other': 0, 'fat_with_arm64': 0, 'fat_without_arm64': 0, 'not_macho': 0}
    lock = threading.Lock()

    def one(rel):
        h = hashlib.sha256()
        with os.fdopen(os.open(os.path.join(root, rel), os.O_RDONLY | os.O_NOFOLLOW), 'rb') as f:
            head = f.read(1 << 20)
            h.update(head)
            while b := f.read(1 << 22):
                h.update(b)
        kind = 'not_macho'
        if len(head) >= 8:
            magic = struct.unpack('<I', head[:4])[0]
            if magic == 0xfeedfacf:
                kind = 'thin_arm64' if struct.unpack('<I', head[4:8])[0] == row['mach_o_cpu'] else 'thin_other'
            elif head[:4] in (b'\xca\xfe\xba\xbe', b'\xca\xfe\xba\xbf'):
                n = struct.unpack('>I', head[4:8])[0]
                if 0 < n < 16:
                    step = 20 if head[3] == 0xbe else 32
                    cpus = [struct.unpack('>I', head[8 + i * step:12 + i * step])[0] for i in range(n)]
                    if cpus and all(c == 0x01000017 for c in cpus):
                        kind = 'not_macho'   # lab 3 v190: a fat Metal library (GPU AIR slices only), as frostline_extract
                    else:
                        kind = 'fat_with_arm64' if row['mach_o_cpu'] in cpus else 'fat_without_arm64'
        with lock:
            census[kind] += 1
        return rel, h.hexdigest()

    shas = {}
    sha_diff = []
    with concurrent.futures.ThreadPoolExecutor(jobs) as pool:
        for rel, digest in pool.map(one, files, chunksize=64):
            shas[rel] = digest
            if digest != manifest[rel][2]:
                sha_diff.append(rel)
    sv = plistlib.loads((Path(root) / 'System/Library/CoreServices/SystemVersion.plist').read_bytes())
    key_bins = {}
    for rel in ('System/Library/Frameworks/Foundation.framework/Foundation',
                'System/Library/PrivateFrameworks/UIKitCore.framework/UIKitCore',
                'usr/lib/libSystem.B.dylib', 'usr/lib/dyld_sim'):
        p = Path(root) / rel
        if p.is_file():
            with open(p, 'rb') as f:
                head = f.read(8)
            key_bins[rel] = {'magic': '%08x' % struct.unpack('<I', head[:4])[0], 'cputype': '%08x' % struct.unpack('<I', head[4:8])[0]}
        else:
            key_bins[rel] = None
    report = {
        'seconds': time.monotonic() - t0,
        'entries': len(walked), 'files': counts['f'], 'directories': counts['d'], 'symlinks': counts['l'],
        'other_types': counts['other'], 'bytes': sum(walked[r].st_size for r in files),
        'manifest_entries': len(manifest),
        'missing': len(missing), 'missing_sample': missing[:20],
        'extra': len(extra), 'extra_sample': extra[:20],
        'type_mismatch': len(type_diff), 'size_mismatch': len(size_diff), 'sha256_mismatch': len(sha_diff),
        'symlink_target_mismatch': len(link_diff), 'exec_bit_mismatch': len(exec_diff),
        'mismatch_sample': (type_diff + size_diff + sha_diff + link_diff)[:20],
        'files_sha256_checked': len(shas),
        'system_version': {k: sv.get(k) for k in ('ProductName', 'ProductVersion', 'ProductBuildVersion')},
        'mach_o_census': census, 'key_binaries': key_bins,
    }
    ok = (report['missing'] == 0 and report['extra'] == 0 and report['type_mismatch'] == 0 and
          report['size_mismatch'] == 0 and report['sha256_mismatch'] == 0 and report['symlink_target_mismatch'] == 0 and
          counts['other'] == 0 and sv.get('ProductBuildVersion') == row['build'] and sv.get('ProductVersion') == row['version']
          and census['thin_other'] == 0 and census['fat_without_arm64'] == 0
          and all(v and v['magic'] == 'feedfacf' and int(v['cputype'], 16) == row['mach_o_cpu'] for v in key_bins.values()))
    report['ok'] = ok
    return report, shas


# ------------------------------------------------------------------------------------------------------- seal

def base_layer_module(path=None):
    candidates = [Path(path)] if path else []
    candidates += [HERE.parents[1] / 'frostline/runtime/ui-runtime-inputs/base_layer.py',
                   HERE.parent / 'setup/base_layer.py']
    for c in candidates:
        if c.is_file():
            spec = importlib.util.spec_from_file_location('frostline_base_layer', c)
            m = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(m)
            return m, c
    raise SetupError('base_layer.py (lab 2 P77 format) not found')


def layer_manifest_pin(m, build):
    """The full-manifest pin a base_layer.py module holds for a runtime build (older modules: 23F77 only)."""
    pins = getattr(m, 'MANIFESTS', None)
    if pins is not None:
        return pins.get(build, (None, None))[1]
    # a legacy module pins one manifest: it belongs to the build whose row has that manifest (#1255 review R5)
    return m.FULL_MANIFEST if any(r['build'] == build and r['manifest_sha256'] == m.FULL_MANIFEST for r in BUILDS.values()) else None


def seal(staging, row, shas, jobs, module_path=None):
    """Seal staging/{RuntimeRoot} as a base layer. The file hashes from verify_tree() are reused (same process,
    same untouched tree) so the runtime is read once; anything not in the cache is hashed normally."""
    m, src = base_layer_module(module_path)
    if layer_manifest_pin(m, row['build']) != row['manifest_sha256']:
        raise SetupError('base_layer.py pins a different manifest')
    real_sha = m.sha
    root = Path(staging).resolve() / m.ROOT
    cache = {str(root / rel): d for rel, d in shas.items()}

    def sha(path):
        d = cache.pop(str(path), None)
        return d if d is not None else real_sha(path)

    m.sha = sha
    try:
        manifest = SETUP_DATA / row['manifest']
        digest, record = m.make(staging, manifest, label='frostline setup %s (%s %s %s)' % (VERSION, row['platform'], row['version'], row['build']), jobs=jobs)
    finally:
        m.sha = real_sha
    m.verify(staging, digest)
    return digest, record, str(src), sha_file(src)


# ---------------------------------------------------------------------------------------------------- driver

class Work:
    def __init__(self, cache, key):
        self.dir = cache / 'work' / key
        self.dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)
        self.state_path = self.dir / 'state.json'
        self.state = json.loads(self.state_path.read_text()) if self.state_path.exists() else {}

    def save(self):
        atomic_write(self.state_path, json.dumps(self.state, indent=1, sort_keys=True))


@contextlib.contextmanager
def cache_lock(cache):
    cache.mkdir(parents=True, exist_ok=True)
    f = open(cache / '.lock', 'w')
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SetupError('another frostline setup holds %s/.lock' % cache)
    try:
        yield
    finally:
        f.close()


def need(path, nbytes, min_free, what):
    free = free_bytes(path)
    if free - nbytes < min_free:
        raise SetupError('%s needs %.1f GB with %.1f GB kept free; %.1f GB free' % (what, nbytes / 1e9, min_free / 1e9, free / 1e9))


def layer_root_private(d):
    """lab 4 L4-0118: the layer directory without group/other write. It is created under the caller's umask, and with
    Ubuntu's default for user-private groups (0002) it was 0775: base-layer custody (verdicts.protected) is then refused on
    every launch, which runs the rotating slice check instead (MEASURED lab 4: 3.9-4.0 s cold, Ice Cubes cold first UI
    13.8-13.9 s vs 11.2-11.4 s with custody). Only this one directory's mode changes; its entries are untouched."""
    try:
        m = os.lstat(d).st_mode
        if stat.S_ISDIR(m) and m & 0o022 and os.lstat(d).st_uid == os.getuid():
            os.chmod(d, stat.S_IMODE(m) & ~0o022)
            return True
    except OSError:
        pass
    return False


def publish(cache, key, staging, provenance):
    rt = cache / 'runtimes'
    final = rt / key
    trash = None
    if final.exists():
        trash = rt / ('.old-%s-%d' % (key, os.getpid()))
        os.rename(final, trash)
    os.chmod(staging, 0o755)   # private while it was written and checked
    os.rename(staging, final)
    layer_root_private(final)
    provenance['path'] = str(final)
    atomic_write(rt / (key + '.setup.json'), json.dumps(provenance, indent=1, sort_keys=True) + '\n')
    if trash:
        force_rmtree(trash)
    return final


RUNTIME_TOOLS = ('update_dyld_sim_shared_cache', 'dylib-order.txt', 'dirty-data-segments-order.txt')


def retarget_builder(data):
    """lab 4 L4-0066: the runtime ships its shared-cache builder as a macOS (platform 1) arm64 tool linked against the
    versioned macOS Foundation/CoreFoundation paths. Under Darling it runs as a simulator process: a derived copy with
    LC_BUILD_VERSION platform 7 and the simulator framework paths. Load commands only; no instruction byte changes."""
    b = bytearray(data)
    if struct.unpack_from('<I', b)[0] != 0xfeedfacf:
        raise SetupError('cache builder is not a thin 64-bit Mach-O')
    n, off, changes = struct.unpack_from('<I', b, 16)[0], 32, []
    for _ in range(n):
        cmd, size = struct.unpack_from('<II', b, off)
        if cmd == 0x32:   # LC_BUILD_VERSION
            plat, minos, sdk = struct.unpack_from('<III', b, off + 8)
            # canon4.24: minos and sdk too, so `setup --export` can rebuild the pinned original from the derived copy
            changes.append({'offset': off + 8, 'old_platform': plat, 'new_platform': 7, 'old_minos': minos, 'old_sdk': sdk})
            struct.pack_into('<III', b, off + 8, 7, 0x1a0500, 0x1a0500)
        if cmd in (0xc, 0x18, 0x80000018, 0x8000001f, 0x80000023):   # dylib load commands
            so = off + struct.unpack_from('<I', b, off + 8)[0]
            end = b.index(0, so)
            old = bytes(b[so:end])
            new = old.replace(b'/Versions/C/', b'/').replace(b'/Versions/A/', b'/')
            if old != new:
                b[so:end] = new + b'\0' * (len(old) - len(new))
                changes.append({'old': old.decode(), 'new': new.decode()})
        off += size
    if not any('new_platform' in c for c in changes):
        raise SetupError('cache builder has no LC_BUILD_VERSION')
    return bytes(b), changes


def extract_runtime_tools(row, sevenz, dmg, work, apart: Path | None = None):
    out = Path(work) / 'tools-extract'
    if out.exists():
        force_rmtree(out)
    out.mkdir(parents=True)
    prefix = row['volume_runtime_root'].rsplit('/', 1)[0]
    try:
        code, meta = seven_zip(sevenz, dmg, out, [prefix + '/' + n for n in RUNTIME_TOOLS], Path(work) / 'tools-extract.log', apart)
        if code != 0:
            raise SetupError('runtime tools extraction failed (exit %d)' % code)
        return inside(out, prefix), meta
    except BaseException:
        force_rmtree(out)
        raise


def runtime_tools(row, extracted, meta, layer, receipt_sha):
    """lab 4 L4-0066: keep the runtime's shared-cache builder and order files (outside RuntimeRoot, which setup used
    to discard), verified against the pinned full manifest, plus the derived simulator builder, next to the layer at
    <layer>.tools with a receipt bound to the runtime receipt. frostline prewarm builds the cache from them; nothing
    is shipped."""
    pins = {}
    with lzma.open(SETUP_DATA / row['manifest'], 'rt') as f:
        for line in f:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get('path') in ['Contents/Resources/' + n for n in RUNTIME_TOOLS]:
                pins[r['path'].rsplit('/', 1)[1]] = r
    if sorted(pins) != sorted(RUNTIME_TOOLS):
        raise SetupError('the pinned manifest lacks the runtime tools')
    final = Path(str(layer) + '.tools')
    staging = Path(str(layer) + '.tools.staging-%d' % os.getpid())
    staging.mkdir(mode=0o700)
    files, sources = {}, {}
    try:
        for n in RUNTIME_TOOLS:   # copied first, then checked: what is kept is what was hashed
            src = Path(extracted) / n
            if not stat.S_ISREG(os.lstat(src).st_mode):
                raise SetupError(f'runtime tool {n} is no plain file')
            shutil.copyfile(src, staging / n, follow_symlinks=False)
            if (staging / n).stat().st_size != pins[n]['size'] or sha_file(staging / n) != pins[n]['sha256']:
                raise SetupError('runtime tool %s differs from the pinned manifest' % n)
            sources[n] = {'sha256': pins[n]['sha256'], 'bytes': pins[n]['size']}
        builder, changes = retarget_builder((staging / RUNTIME_TOOLS[0]).read_bytes())
        (staging / RUNTIME_TOOLS[0]).unlink()
        (staging / 'update_dyld_sim_shared_cache.sim').write_bytes(builder)
        for n in ('update_dyld_sim_shared_cache.sim',) + RUNTIME_TOOLS[1:]:
            (staging / n).chmod(0o555 if n.endswith('.sim') else 0o444)
            files[n] = {'sha256': sha_file(staging / n), 'bytes': (staging / n).stat().st_size}
        receipt = {'kind': 'frostline-runtime-tools', 'key': row.get('build'), 'runtime_receipt_sha256': receipt_sha,
                   'manifest_sha256': row['manifest_sha256'], 'archive_sha256': row['archive_sha256'], 'sources': sources,
                   'files': files, 'builder_retarget': changes, 'extract': meta}
        (staging / 'receipt.json').write_text(json.dumps(receipt, indent=1, sort_keys=True) + '\n')
        (staging / 'receipt.json').chmod(0o444)
        if final.exists():
            trash = Path(str(final) + '.old-%d' % os.getpid())
            os.rename(final, trash)
            force_rmtree(trash)
        os.rename(staging, final)
    finally:
        if staging.exists():
            force_rmtree(staging)
    return {'path': str(final), 'files': files}


def discard_unpack(log_to: Path, staging: Path, work: 'Work', error: Exception) -> SetupError:
    """After an unpack that failed: the partial tree goes and the log is kept beside the runtimes. The work folder goes too
    unless it holds a download to resume, which is Apple's pinned bytes. Returns the error to raise."""
    force_rmtree(staging)
    force_rmtree(work.dir / 'volume')
    log_from = work.dir / 'extract.log'
    said = str(error)
    if log_from.is_file():
        os.replace(log_from, log_to)
        said = said.replace(str(log_from), str(log_to))
    if work.state.get('stage') is None:
        force_rmtree(work.dir)
        with contextlib.suppress(OSError):
            work.dir.parent.rmdir()
    return SetupError(said)


def run_setup(a):
    """The file-based path (canon4.8..4.11): archive, decrypted AA and DMG on disk, ipsw + 7-Zip, separate verify."""
    key, row = select(a)
    cache = cache_root(a.cache_dir)
    min_free = int(a.min_free_gb * 1e9)
    jobs = a.jobs or max(1, min(6, os.cpu_count() or 1))
    rt = cache / 'runtimes'
    rt.mkdir(parents=True, exist_ok=True)
    with cache_lock(cache):
        layer_root_private(rt)
        prov_path = rt / (key + '.setup.json')
        if (rt / key).exists() and prov_path.exists() and not a.force:
            prov = json.loads(prov_path.read_text())
            m, _ = base_layer_module(a.base_layer_module)
            m.verify(rt / key, prov['receipt_sha256'])
            log('%s already set up (receipt %s); --force to redo' % (key, prov['receipt_sha256'][:12]))
            return prov
        t_start = time.monotonic()
        sampler = DiskSampler(cache)
        work = Work(cache, key)
        st = work.state
        st.setdefault('key', key)
        timings = {}
        prov = {'kind': 'frostline-setup', 'setup_version': VERSION, 'key': key, 'build': row['build'],
                'version': row['version'], 'arch': row['arch'], 'platform': row['platform'],
                'started_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'host': os.uname().machine}
        staging = rt / ('.staging-' + key)
        try:
            manifest = load_manifest(row)
            if a.import_from:
                prov['source'] = 'import'
                src = locate_import(Path(a.import_from).expanduser().resolve(), row)
                prov['import_from'] = str(src)
                if staging.exists():
                    force_rmtree(staging)
                staging.mkdir(mode=0o700)   # only root reaches the tree until publish: nothing writes it between verify and seal
                need(cache, row['runtime_bytes'] * 1.1, min_free, 'import copy')
                t = time.monotonic()
                try:
                    if src.suffix == '.dmg':   # the kit's own 7-Zip: an import asks the network for nothing
                        sevenz = pinned_tool('7zip', load_tools_table()['tools']['7zip'], cache, a.tools_dir)
                        vol, meta = extract_root(sevenz, src, work.dir / 'volume', row['volume_runtime_root'], work.dir / 'extract.log', cache)
                        os.rename(vol, staging / 'RuntimeRoot')
                        force_rmtree(work.dir / 'volume')
                        timings['extract'] = meta
                        try:   # the shared-cache builder, as a download keeps it: without it every launch runs uncached
                            extracted, st['tools_meta'] = extract_runtime_tools(row, sevenz, src, work.dir, cache)
                            st['tools_extracted'] = str(extracted)
                        except (SetupError, OSError) as error:
                            st['tools_error'] = str(error)
                    else:
                        p = subprocess.run(['cp', '-a', '--reflink=auto', str(src), str(staging / 'RuntimeRoot')],
                                           stderr=subprocess.PIPE, text=True)
                        if p.returncode:
                            raise SetupError('copy failed: ' + p.stderr[-400:])
                except (SetupError, OSError) as error:
                    raise discard_unpack(rt / (key + '.extract-failed.log'), staging, work, error) from error
                timings['import_copy'] = {'seconds': time.monotonic() - t}
            else:
                prov['source'] = 'apple-mobileasset-anonymous'
                tl = tools(cache, a.tools_dir)
                prov['tools'] = {n: {'path': str(p), 'sha256': sha_file(p)} for n, p in tl.items()}
                ctx = apple_ctx(tl['apple_root_ca'])
                archive = work.dir / 'archive.aar'
                aa_dir = work.dir / 'decrypted'
                dmg = work.dir / 'runtime.dmg'
                key_box = {}

                def url_fn():
                    rec, url, k = resolve(row, ctx)
                    key_box['k'] = k
                    prov['asset'] = rec
                    return url

                if st.get('stage') in (None, 'download', 'decrypt'):
                    ipsw = pinned_tool('ipsw', load_tools_table()['tools']['ipsw'], cache, a.tools_dir)
                    prov['tools']['ipsw'] = {'path': str(ipsw), 'sha256': sha_file(ipsw)}
                if st.get('stage') in (None, 'download'):
                    st['stage'] = 'download'; _progress('download')
                    work.save()
                    have = (archive.stat().st_size if archive.exists() else 0) + \
                        ((work.dir / 'archive.aar.part').stat().st_size if (work.dir / 'archive.aar.part').exists() else 0)
                    need(cache, row['archive_bytes'] - have, min_free, 'download')
                    timings['download'] = download(url_fn, archive, row, st, work.save)
                    st['stage'] = 'decrypt'; _progress('decrypt')
                    work.save()
                if st['stage'] == 'decrypt':
                    if 'k' not in key_box:
                        url_fn()
                    need(cache, row['archive_bytes'], min_free, 'decrypt')
                    aa, meta = decrypt(ipsw, archive, aa_dir, key_box.pop('k'), work.dir, work.dir / 'decrypt.log', min(4, jobs))
                    timings['decrypt'] = meta
                    st['aa'] = str(aa)
                    st['stage'] = 'unpack'; _progress('unpack')
                    work.save()
                    if not a.keep_archive:
                        archive.unlink()
                key_box.clear()
                if st['stage'] == 'unpack':
                    need(cache, row['dmg_bytes'], min_free, 'unpack')
                    meta = unpack_dmg(st['aa'], row['dmg_member'], dmg, jobs)
                    if dmg.stat().st_size != row['dmg_bytes']:
                        raise SetupError('DMG size %d differs from pinned %d' % (dmg.stat().st_size, row['dmg_bytes']))
                    timings['unpack'] = meta
                    shutil.rmtree(aa_dir)
                    st['stage'] = 'extract'; _progress('extract')
                    work.save()
                if st['stage'] == 'extract':
                    need(cache, row['runtime_bytes'] * 1.1, min_free, 'extract')
                    if staging.exists():
                        force_rmtree(staging)
                    staging.mkdir(mode=0o700)
                    try:
                        vol, meta = extract_root(tl['7zip'], dmg, work.dir / 'volume', row['volume_runtime_root'], work.dir / 'extract.log')
                    except (SetupError, OSError) as error:
                        raise discard_unpack(rt / (key + '.extract-failed.log'), staging, work, error) from error
                    os.rename(vol, staging / 'RuntimeRoot')
                    force_rmtree(work.dir / 'volume')
                    timings['extract'] = meta
                    try:   # lab 4 L4-0066: the runtime tools, taken from the DMG before it goes (published after the seal)
                        extracted, tools_meta = extract_runtime_tools(row, tl['7zip'], dmg, work.dir)
                        st['tools_extracted'], st['tools_meta'] = str(extracted), tools_meta
                    except (SetupError, OSError) as error:
                        st['tools_error'] = str(error)
                    if not a.keep_archive:
                        dmg.unlink()
                    st['stage'] = 'verify'; _progress('verify')
                    work.save()
            root = staging / 'RuntimeRoot'
            # Normalise ownership-independent permissions so every entry is readable for hashing. Never for an import: its names
            # and modes came from elsewhere, root reads every one, and a chmod by path can be led through a swapped link.
            if prov['source'] != 'import':
                for parent, dirs, files in os.walk(root):
                    for d in dirs:
                        p = os.path.join(parent, d)
                        if not os.path.islink(p):
                            os.chmod(p, os.lstat(p).st_mode | 0o700)
                    for fn in files:
                        p = os.path.join(parent, fn)
                        s = os.lstat(p)
                        if stat.S_ISREG(s.st_mode) and not s.st_mode & 0o400:
                            os.chmod(p, s.st_mode | 0o600)
            if prov['source'] != 'import' or str(prov.get('import_from', '')).endswith('.dmg'):
                prov['absolute_symlinks_unprefixed'] = fix_7z_absolute_links(root, work.dir / 'volume')
            prov['restored_symlinks'] = restore_links(root, manifest)
            # Empty manifest directories absent from the tree (a Mac delta copy omits them) carry no content: create them.
            empty = sorted(rel for rel, r in manifest.items() if r[0] == 'd' and not os.path.lexists(root / rel))
            for rel in empty:
                inside(root, rel).mkdir(parents=True, exist_ok=True)
            prov['created_empty_dirs'] = len(empty)
            report, shas = verify_tree(root, manifest, row, jobs)
            timings['verify'] = {'seconds': report['seconds']}
            del manifest
            prov['verification'] = report
            if not report['ok']:
                atomic_write(work.dir / 'verification-failed.json', json.dumps(report, indent=1))
                if prov['source'] == 'import':   # every import copies afresh: nothing in this tree is used again
                    force_rmtree(staging)
                raise SetupError('verification failed: %s' % json.dumps({k: report[k] for k in (
                    'missing', 'extra', 'type_mismatch', 'size_mismatch', 'sha256_mismatch', 'symlink_target_mismatch')}))
            t = time.monotonic()
            digest, record, bl_src, bl_sha = seal(staging, row, shas, jobs, a.base_layer_module)
            timings['seal'] = {'seconds': time.monotonic() - t}
            prov.update({'receipt_sha256': digest, 'base_layer_module': bl_src, 'base_layer_module_sha256': bl_sha,
                         'complete': record['complete'], 'entries': record['entries'], 'files': record['files'],
                         'symlinks': record['symlinks'], 'directories': record['directories'], 'bytes': record['bytes'],
                         'inventory_sha256': record['inventory_sha256'], 'stat_digest': record['stat_digest']})
            prov['disk'] = sampler.stop()
            sampler = None
            prov['timings'] = timings
            prov['total_seconds'] = time.monotonic() - t_start
            prov['finished_utc'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
            final = publish(cache, key, staging, prov)
            if st.get('tools_extracted') or st.get('tools_error'):   # lab 4 L4-0066
                try:
                    if st.get('tools_error'):
                        raise SetupError(st['tools_error'])
                    prov['runtime_tools'] = runtime_tools(row, st['tools_extracted'], st.get('tools_meta'), final, digest)
                except (SetupError, OSError) as error:
                    prov['runtime_tools'] = {'error': str(error)}   # setup still succeeds; launches run without a cache
                atomic_write(rt / (key + '.setup.json'), json.dumps(prov, indent=1, sort_keys=True) + '\n')
            logs = rt / (key + '.setup-logs')
            if logs.exists():
                shutil.rmtree(logs)
            logs.mkdir()
            for n in ('decrypt.log', 'extract.log'):
                if (work.dir / n).exists():
                    shutil.copy2(work.dir / n, logs / n)
            if not a.keep_work:
                force_rmtree(work.dir)
                with contextlib.suppress(OSError):
                    (cache / 'work').rmdir()
            log('published %s (receipt %s, %d entries, %.1f s)' % (final, digest[:12], record['entries'], prov['total_seconds']))
            return prov
        finally:
            if sampler is not None:
                sampler.stop()


# ------------------------------------------------------------------------------------------------- devx stream path
# DX-0001/0002 (a private note): one streaming pass from Apple to a verified tree, then a fused seal. The legacy path
# (run_setup) is kept and used when the stream path cannot run here (no libcrypto, no LZFSE decoder, an AEA
# feature it does not implement).

def load_manifest_mtimes(row):
    """rel -> (kind, size, sha256, target, exec, mtime_ns) plus the raw rows the inventory needs (one decompression)."""
    path = SETUP_DATA / row['manifest']
    digest = hashlib.sha256()
    rows = {}
    pre = row['manifest_prefix']
    with lzma.open(path, 'rb') as f:
        for line in f:
            digest.update(line)
            try:
                r = json.loads(line)
            except ValueError:
                continue
            p = r.get('path', '')
            if p.startswith(pre):
                kind = {'file': 'f', 'hardlink': 'f', 'dir': 'd', 'symlink': 'l'}.get(r.get('type'), '?')
                rows[p[len(pre):]] = (kind, r.get('size'), r.get('sha256'), r.get('target'), bool(r.get('mode', 0) & 0o111),
                                      r.get('mtime_ns') or 0)
    if digest.hexdigest() != row['manifest_sha256']:
        raise SetupError('vendored manifest differs from its pin')
    return rows


def stat_digest_from(stats, manifest):
    """base_layer._stat_digest over the entries' final stats recorded while they were created (same bytes)."""
    h = hashlib.sha256()
    for rel in sorted(stats):
        mode, size, mtime, ino = stats[rel]
        target = manifest[rel][3] if stat.S_ISLNK(mode) else ''
        h.update(('%s\0%o\0%d\0%d\0%d\0%s\n' % (rel, mode, size if not stat.S_ISDIR(mode) else 0, mtime, ino, target)).encode())
    return h.hexdigest()


def seal_fast(staging, row, manifest, module_path=None, stats=None):
    """Seal staging/RuntimeRoot exactly as base_layer.make() would (same inventory bytes, same receipt fields), from
    what the in-flight verification already proved: no re-hash, no chmod pass (entries were created with their final
    modes), one stat walk for the digest. base_layer.verify() (lab 2's own check, unchanged) then accepts or refuses it."""
    m, src = base_layer_module(module_path)
    if layer_manifest_pin(m, row['build']) != row['manifest_sha256']:
        raise SetupError('base_layer.py pins a different manifest')
    staging = Path(staging).resolve()
    root = staging / m.ROOT
    try:
        os.chmod(root, 0o555)
    except OSError as error:   # canon4.26: a read-only image (squashfs, root-owned) is already 0555 and cannot be chmod'ed
        if error.errno not in (errno.EROFS, errno.EPERM) or stat.S_IMODE(root.lstat().st_mode) != 0o555:
            raise
    inventory = []
    counts = {'f': 0, 'd': 0, 'l': 0}
    total = 0
    for rel in sorted(manifest):
        k, size, digest, target, ex, _ = manifest[rel]
        counts[k] += 1
        if k == 'd':
            inventory.append({'p': rel, 't': 'd', 'm': 0o40555})
        elif k == 'l':
            inventory.append({'p': rel, 't': 'l', 'm': 0o120755, 'l': target})
        else:
            inventory.append({'p': rel, 't': 'f', 'm': 0o100555 if ex else 0o100444, 's': size, 'h': digest})
            total += size
    payload = ''.join(json.dumps(item, sort_keys=True, separators=(',', ':')) + '\n' for item in inventory).encode()
    del inventory
    box = {}
    t = threading.Thread(target=lambda: box.update(xz=lzma.compress(payload, preset=1)))   # overlaps the stat walk
    t.start()
    if stats is not None and len(stats) == len(manifest):
        stat_digest = stat_digest_from(stats, manifest)   # no 727k-entry walk; lab 2's verify re-walks independently
    else:
        walked = m._walk(root)
        if len(walked) != len(manifest):
            raise SetupError('sealed tree has %d entries, the manifest %d' % (len(walked), len(manifest)))
        stat_digest = m._stat_digest(root, walked)
    t.join()
    (staging / m.INVENTORY).write_bytes(box['xz'])
    record = {
        'kind': m.KIND, 'version': 1, 'runtime_version': row['version'], 'runtime_build': row['build'],
        'label': 'frostline setup %s (%s %s %s)' % (VERSION, row['platform'], row['version'], row['build']), 'root': m.ROOT,
        'source_full_manifest_sha256': row['manifest_sha256'],
        'manifest_runtime_entries': len(manifest),
        'entries': len(manifest), 'files': counts['f'], 'directories': counts['d'], 'symlinks': counts['l'],
        'bytes': total, 'complete': True,
        'inventory_sha256': hashlib.sha256(payload).hexdigest(),
        'inventory_xz_sha256': hashlib.sha256(box['xz']).hexdigest(),
        'root_mode': root.lstat().st_mode,
        'stat_digest': stat_digest,
        'checks': m.checks_text(row['build']) if hasattr(m, 'checks_text') else
                  'every entry is in the pinned 23F77 manifest with the same type; files match its size and sha256; '
                  'symlinks match its target text; parents present; tree made read-only before the stat digest',
    }
    (staging / 'receipt.json').write_text(json.dumps(record, indent=1, sort_keys=True) + '\n')
    os.chmod(staging / 'receipt.json', 0o444)
    os.chmod(staging / m.INVENTORY, 0o444)
    return sha_file(staging / 'receipt.json'), record, m, str(src), sha_file(src)


class Quiet:
    """Stand-in for the UI when setup runs as a library (lab callers)."""
    json = True
    verbose = quiet = live = False
    log_path = None

    def stage(self, name, total=None, unit=None):
        return _NullStage()

    def say(self, *a):
        pass

    detail = intro = say

    def log(self, msg):
        log(msg)


class _NullStage:
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def progress(self, *a, **k):
        pass

    note = ok = warn = failed = progress


class Fallback(Exception):
    """The stream path cannot run here: the caller runs the legacy file path (outside the cache lock)."""


LAB2_VERIFY = {}


def launch_layer_cache(module_path):
    """canon4.23: (base_layer_cache module, layer cache dir, verdict dir, guest roots) exactly as an installed launch has them
    (stack/runner/launch.py: FC.protected_dir 'layercache' and 'verdicts'; demoapp-launch/run.py: the guest roots under
    ARM_RUNTIME_OUTPUT_ROOT = FROSTLINE_STATE), or a string saying why not. Only for an installed kit whose base_layer.py is
    the one launches load: any other module digest would make a record no launch accepts."""
    if not os.environ.get('FROSTLINE_HOME'):
        return 'not an installed kit'
    launch_module = HERE.parents[1] / 'frostline/runtime/ui-runtime-inputs/base_layer.py'
    if not launch_module.is_file() or Path(module_path).resolve() != launch_module.resolve():
        return 'base_layer.py is not the launch module'
    import re
    sys.path.insert(0, str(HERE))
    import frostline_config as FC
    cfg = FC.resolve(export=False)
    spec = importlib.util.spec_from_file_location('runtime_base_layer_cache', launch_module.with_name('base_layer_cache.py'))
    blc = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(blc)
    out = Path(cfg.state)
    guest_roots = [out / 'tmp', out / 'demoapp-launch', out / 'arm-dnssd'] + \
        [p for p in (out.iterdir() if out.is_dir() else []) if re.fullmatch(r'dn-[0-9a-f]{8}', p.name)]
    return blc, FC.protected_dir(cfg, 'layercache'), FC.protected_dir(cfg, 'verdicts'), guest_roots


def start_lab2_check():
    """canon4.15/4.23: the metadata walk + lab 2's verify in a thread, once; main() joins it at 'Check the sealed runtime'."""
    if not LAB2_VERIFY.get('run') or LAB2_VERIFY.get('thread'):
        return
    chk = LAB2_VERIFY.setdefault('chk', {})

    def _warm():
        t0 = time.monotonic()
        try:
            # canon4.34 (install <= 600 s): one parallel walk in processes first (warm_processes), so the verify's own walks
            # (the custody find and base_layer.verify's stat digest) run on warm inodes; threads only if that is unavailable
            n = warm_processes(LAB2_VERIFY['root']) if os.environ.get('FROSTLINE_SETUP_WARM') != 'threads' else None
            chk['warm_mode'] = 'processes' if n is not None else 'threads'
            chk['n'] = n if n is not None else warm_metadata(LAB2_VERIFY['root'])
        except Exception as e:   # noqa: BLE001 - only a cache warmer
            chk['warm_error'] = repr(e)
        chk['warm_s'] = round(time.monotonic() - t0, 1)

    def _check():
        # canon4.24 goal 4: the metadata walk only warms the kernel's inode cache for the verify and the first launch; the
        # verify no longer waits for it. Both run at once (the verify's own walk shares the warmed inodes), and setup's
        # first launch starts when the verify has recorded custody, while the walk may still be running (MEASURED canon4.23
        # VM d: walk 58.5 s then verify ~18 s, serial). FROSTLINE_SETUP_CHECK=serial: as before (the A/B).
        # canon4.34: serial is the default again. The 4.33 VMs ran the 16-thread walk (59.9 s) beside the verify's cold single-threaded
        # find (51 s): the stage took 74 s from the publish, 23.7 s past the tools + derive it hides behind. The process walk
        # (lab 4 PERF.md: 48 processes 16.8 s cold) then a warm verify is shorter than either. FROSTLINE_SETUP_CHECK=concurrent: 4.33.
        serial = os.environ.get('FROSTLINE_SETUP_CHECK', 'serial') != 'concurrent'
        if serial:
            _warm()
        else:
            LAB2_VERIFY['warm_thread'] = threading.Thread(target=_warm, daemon=True)
            LAB2_VERIFY['warm_thread'].start()
        try:
            LAB2_VERIFY['run']()   # lab 2's base_layer.verify, unchanged: receipt pin, inventory, stat digest
        except Exception as e:   # noqa: BLE001 - reported below
            chk['error'] = repr(e)
        chk['verify_done_s'] = round(time.monotonic() - LAB2_VERIFY['t0'], 1)
    LAB2_VERIFY['t0'] = time.monotonic()
    LAB2_VERIFY['thread'] = threading.Thread(target=_check, daemon=True)
    LAB2_VERIFY['thread'].start()


def stream_available(cache, tools_dir, ui):
    sys.path.insert(0, str(HERE))
    import frostline_stream as FS
    if not FS.available():
        ui.detail('stream path off: no usable libcrypto (AES-CTR, SHA-256) through ctypes')
        return None, None
    lz = FS.lzfse_library(cache / 'tools', log=ui.detail)
    if lz is None:
        return None, None
    return FS, lz


def lab2_verifier(m, bl_src, final, digest, box2):
    """canon4.24: lab 2's check of a just-published layer (the stream path's closure, shared with --import)."""
    def lab2_verify():
        t = time.monotonic()
        # canon4.23: through the launch's own base-layer cache when it can be (installed kit, the launch's
        # base_layer.py): base_layer_cache.custody_verify runs the unchanged base_layer.verify on its miss and writes
        # the records the first launch would write after its own verify (verify cache, fast-key seal, custody bound
        # to receipt, both module digests, full fingerprint and directory identities). The first launch then takes
        # the custody path instead of walking and verifying the layer again (MEASURED: 18.4 s verify + 2.1 s custody
        # fingerprint in setup's first launch, main lab fresh setup 11-10). Anything but a fresh miss, and any cache
        # error, falls back to the plain base_layer.verify below: setup's own check always runs in full.
        why = None
        try:
            lc = launch_layer_cache(bl_src)
        except Exception as e:   # noqa: BLE001 - recorded; the plain verify below decides
            lc, why = None, 'unavailable: %r' % (e,)
        if isinstance(lc, str):
            lc, why = None, lc
        if lc is not None:
            blc, cache_dir, verdict_dir, guest_roots = lc
            try:
                rec, info = blc.custody_verify(m, bl_src, final, digest, cache_dir, verdict_dir, guest_roots)
                del rec
                box2['cache'] = {k: info.get(k) for k in ('cache', 'custody', 'key', 'fingerprint_s', 'custody_fingerprint_s',
                                                          'sealed', 'seconds')}
                if info.get('cache') == 'miss':   # base_layer.verify ran in full inside custody_verify
                    box2['seconds'] = time.monotonic() - t
                    return
                why = 'cache %s: setup verifies in full' % info.get('cache')
            except Exception as e:   # noqa: BLE001 - a refused layer is refused again below
                why = 'launch cache: %r' % (e,)
        box2.setdefault('cache', {})['skipped'] = why
        try:
            m.verify(final, digest)
            box2['seconds'] = time.monotonic() - t
        except Exception as e:   # noqa: BLE001 - reported below
            box2['error'] = repr(e)
    return lab2_verify


def apfs_layout(row):
    """Read the pinned stream-APFS layout or return the reason to use a DMG."""
    rel = row.get('apfs_layout')
    if not rel:
        return None, 'no layout for this build'
    path = SETUP_DATA / rel
    try:
        blob = path.read_bytes()
    except OSError:
        return None, 'layout file missing (%s)' % path.name
    pinned = row.get('apfs_layout_sha256')
    if hashlib.sha256(blob).hexdigest() != pinned:
        return None, 'layout file differs from its pin'
    sys.path.insert(0, str(HERE))
    try:
        import frostline_apfs as FA
        L = FA.Layout(blob)
        L.check_row(row)
        L.blob_bytes = len(blob)
    except Exception as e:   # noqa: BLE001 - any trouble: the DMG path
        return None, 'layout unusable (%s)' % e
    return (FA, L), None


def run_setup_stream(a, ui):
    """frostline setup: download -> verified tree -> sealed layer -> launch inputs, with progress on `ui`."""
    key, row = select(a)
    cache = cache_root(a.cache_dir)
    min_free = int(a.min_free_gb * 1e9)
    jobs = a.jobs or max(2, min(8, len(os.sched_getaffinity(0)) if hasattr(os, 'sched_getaffinity') else (os.cpu_count() or 2)))
    rt = cache / 'runtimes'
    rt.mkdir(parents=True, exist_ok=True)
    with cache_lock(cache):
        layer_root_private(rt)
        prov_path = rt / (key + '.setup.json')
        if (rt / key).exists() and prov_path.exists() and not a.force:
            prov = json.loads(prov_path.read_text())
            with ui.stage('Check the installed runtime') as st:
                # devx: a re-run checks the pins (receipt, inventory, root) in under a second; the full metadata walk
                # (727k entries, ~60 s cold) is `frostline setup --verify`, and every launch re-checks the layer anyway.
                d = rt / key
                if sha_file(d / 'receipt.json') != prov['receipt_sha256']:
                    raise SetupError('the installed runtime\'s receipt changed since setup (frostline setup --force)')
                rec = json.loads((d / 'receipt.json').read_text())
                if sha_file(d / 'inventory.jsonl.xz') != rec.get('inventory_xz_sha256') or not (d / 'RuntimeRoot').is_dir():
                    raise SetupError('the installed runtime is incomplete (frostline setup --force)')
                if layer_root_private(d):   # lab 4 L4-0118: a layer set up before this fix
                    prov['layer_root_mode_fixed'] = True
                st.ok('iOS %s (%s), receipt %s' % (row['version'], row['build'], prov['receipt_sha256'][:12]))
            prov['already'] = True
            return prov
        FS, lz = stream_available(cache, a.tools_dir, ui)
        if FS is None:
            raise Fallback('stream path unavailable here')
        t_start = time.monotonic()
        sampler = DiskSampler(cache)
        work = Work(cache, key)
        st_ = work.state
        st_.setdefault('key', key)
        if st_.get('stage') not in (None, 'stream', 'stream-apfs', 'extract', 'seal'):
            st_.clear()   # a legacy run's state: the stream path starts over (the legacy intermediates are removed)
            for n in ('archive.aar', 'archive.aar.part', 'decrypted', 'runtime.dmg'):
                p = work.dir / n
                if p.is_dir():
                    force_rmtree(p)
                elif p.exists():
                    p.unlink()
        st_.setdefault('stage', 'stream')
        timings = {}
        prov = {'kind': 'frostline-setup', 'setup_version': VERSION, 'pipeline': 'stream', 'key': key, 'build': row['build'],
                'version': row['version'], 'arch': row['arch'], 'platform': row['platform'], 'source': 'apple-mobileasset-anonymous',
                'started_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'host': os.uname().machine, 'jobs': jobs}
        staging = rt / ('.staging-' + key)
        dmg = work.dir / 'runtime.dmg'
        entry_stats = None
        tools_apfs = work.dir / 'tools-apfs'
        if st_.get('stage') == 'stream-apfs':   # an interrupted stream-APFS run has no checkpoint: start over
            st_['stage'] = 'stream'
            st_.pop('stream', None)
        apfs, apfs_why = (None, 'resuming a DMG download') if st_.get('stream') else apfs_layout(row)
        prov['stream_apfs'] = {'used': False, 'why_not': apfs_why}
        # canon4.37.8: the record says which unpack mode was asked for, by whom, and which one ran (4.37.7's install
        # gate could not tell the two kinds of install apart from the record)
        prov['unpack_mode'] = {'asked': 'stream-apfs', 'asked_by': 'default', 'ran': 'dmg', 'why_dmg': apfs_why}
        try:
            tl = tools(cache, a.tools_dir)
            prov['tools'] = {n: {'path': str(p), 'sha256': sha_file(p)} for n, p in tl.items()}
            prov['tools']['lzfse_decoder'] = {'source': FS.LZFSE_SRC['url'], 'source_sha256': FS.LZFSE_SRC['sha256']}
            mbox = {}
            mthread = threading.Thread(target=lambda: mbox.update(m=load_manifest_mtimes(row)), daemon=True)
            mthread.start()   # 5 s of xz + JSON, overlapped with the download
            # ---- 1a. canon4.26 goal 4: Apple -> verified RuntimeRoot in one pass (no DMG on disk); any layout
            # disagreement discards the tree and falls through to the DMG path below (a second download)
            if st_['stage'] == 'stream' and apfs is not None:
                FA, layout = apfs
                if staging.exists():
                    with ui.stage('Clean up an interrupted unpack'):
                        force_rmtree(staging)
                if tools_apfs.exists():
                    force_rmtree(tools_apfs)
                need(cache, row['runtime_bytes'] * 1.05, min_free, 'setup')
                staging.mkdir()
                (staging / 'RuntimeRoot').mkdir(0o755)
                os.chmod(staging / 'RuntimeRoot', 0o755)
                st_['stage'] = 'stream-apfs'
                work.save()
                ctx = apple_ctx(tl['apple_root_ca'])
                abox = {}

                def a_url_fn():
                    rec, url, k = resolve(row, ctx)
                    abox['k'] = k
                    prov['asset'] = rec
                    return url

                def a_key_fn():
                    if 'k' not in abox:
                        a_url_fn()
                    return base64.b64decode(abox.pop('k'))

                def manifest_fn():
                    mthread.join()
                    if 'm' not in mbox:
                        raise SetupError('vendored manifest differs from its pin')
                    return mbox['m']

                fell_back = None
                with ui.stage('Download and unpack from Apple', row['archive_bytes'], 'bytes') as stg:
                    sink = FA.ApfsSink(layout, staging / 'RuntimeRoot', tools_apfs, manifest_fn, lzfse=lz, jobs=jobs,
                                       writers=min(4, jobs), log=stg.note)
                    try:
                        r = FS.stream_to_dmg(a_url_fn, a_key_fn, row, str(dmg), st_, work.save, jobs=jobs, conns=a.connections,
                                             progress=lambda d, t: stg.progress(d, t), log=stg.note, lzfse=lz, sink=sink)
                    except FA.LayoutError as e:
                        fell_back = str(e)
                        stg.warn('the pinned layout does not match this download (%s); taking the DMG path' % fell_back[:160])
                    except FS.Unsupported as e:
                        fell_back = str(e)
                        stg.warn('switching to the DMG path: %s' % e)
                    except FS.StreamError as e:
                        raise SetupError(str(e))
                    finally:
                        abox.clear()
                    if fell_back is None:
                        rep = r.pop('apfs')
                        entry_stats = rep.pop('stats', None)
                        timings['stream'] = r
                        timings['extract'] = {'seconds': r.get('apfs_finish_seconds', 0), 'overlapped_with_download': True}
                        prov['verification'] = rep
                        prov['stream_apfs'] = {'used': True, 'layout_sha256': row['apfs_layout_sha256'],
                                               'layout_bytes': getattr(layout, 'blob_bytes', None), 'finish_seconds': r.get('apfs_finish_seconds')}
                        prov['unpack_mode'].update(ran='stream-apfs', why_dmg=None)
                        stg.ok('%s in %s (%s/s) · {:,} files, all match Apple\'s manifest'.format(rep['files_sha256_checked'])
                               % (_hb(row['archive_bytes']), _ht(r['seconds']), _hb(r['bytes_transferred'] / max(r['seconds'], 1e-6))))
                if fell_back is not None:
                    prov['stream_apfs'] = {'used': False, 'fell_back': fell_back[:500]}
                    prov['unpack_mode'].update(ran='dmg', why_dmg='fell back: ' + fell_back[:300])
                    with ui.stage('Clean up the stream unpack'):
                        force_rmtree(staging)
                        if tools_apfs.exists():
                            force_rmtree(tools_apfs)
                    st_.clear()
                    st_.update(key=key, stage='stream')
                    work.save()
                else:
                    st_['stage'] = 'seal'
                    st_['tools_apfs'] = str(tools_apfs)
                    work.save()
            # ---- 1. Apple -> DMG (one pass: download, AEA decrypt, AppleArchive/PBZX unpack)
            if st_['stage'] == 'stream':
                have = dmg.with_name(dmg.name + '.part').stat().st_size if dmg.with_name(dmg.name + '.part').exists() else 0
                need(cache, row['dmg_bytes'] - have + row['runtime_bytes'] * 1.05, min_free, 'setup')
                ctx = apple_ctx(tl['apple_root_ca'])
                box = {}

                def url_fn():
                    rec, url, k = resolve(row, ctx)
                    box['k'] = k
                    prov['asset'] = rec
                    return url

                def key_fn():
                    if 'k' not in box:
                        url_fn()
                    return base64.b64decode(box.pop('k'))

                resumed = st_.get('stream', {}).get('cipher', 0)
                with ui.stage('Download from Apple', row['archive_bytes'], 'bytes') as stg:
                    stg.note('iOS %s, %s from Apple; the next step (unpack) is usually the longest' % (row['version'], _hb(row['archive_bytes'])))
                    if resumed:
                        stg.note('resuming at %.2f GB' % (resumed / 1e9))
                    try:
                        r = FS.stream_to_dmg(url_fn, key_fn, row, str(dmg), st_, work.save, jobs=jobs, conns=a.connections,
                                             progress=lambda d, t: stg.progress(d, t), log=stg.note, lzfse=lz)
                    except FS.Unsupported as e:
                        stg.warn('switching to the file path: %s' % e)
                        box.clear()
                        work.state.clear()
                        work.save()
                        raise Fallback(str(e))
                    except FS.StreamError as e:
                        raise SetupError(str(e))
                    box.clear()
                    timings['stream'] = r
                    stg.ok('%s in %s (%s/s)%s' % (_hb(row['archive_bytes']), _ht(r['seconds']),
                                                  _hb(r['bytes_transferred'] / max(r['seconds'], 1e-6)),
                                                  ', resumed' if r['resumed_from'] else ''))
                st_['stage'] = 'extract'
                work.save()
            mthread.join()
            if 'm' not in mbox:
                raise SetupError('vendored manifest differs from its pin')
            manifest = mbox.pop('m')
            # ---- 2. DMG -> verified RuntimeRoot (in-flight verification against the manifest)
            if st_['stage'] == 'extract':
                sys.path.insert(0, str(HERE))
                import frostline_extract as FX
                if staging.exists():
                    with ui.stage('Clean up an interrupted unpack'):
                        force_rmtree(staging)
                staging.mkdir()
                need(cache, row['runtime_bytes'] * 1.02, min_free, 'unpack')
                with ui.stage('Unpack and check', row['runtime_bytes'], 'bytes') as stg:
                    stg.note('writing {:,} files and checking each against Apple\'s manifest: on most disks the slowest step'.format(
                        sum(1 for v in manifest.values() if v[0] == 'f')))
                    rep = FX.extract(tl['7zip'], dmg, row['volume_runtime_root'], staging / 'RuntimeRoot', manifest,
                                     jobs=min(4, jobs), progress=lambda d, t, n: stg.progress(d, t, '{:,} files'.format(n)), log=stg.note)
                    entry_stats = rep.pop('stats', None)
                    prov['verification'] = rep
                    timings['extract'] = {'seconds': rep['seconds']}
                    if not rep['ok']:
                        atomic_write(work.dir / 'verification-failed.json', json.dumps(rep, indent=1))
                        raise SetupError('verification failed: %s' % json.dumps({k: rep[k] for k in (
                            'missing', 'extra', 'type_mismatch', 'size_mismatch', 'sha256_mismatch', 'symlink_target_mismatch')}))
                    stg.ok('{:,} files in {} · all match Apple\'s manifest'.format(rep['files_sha256_checked'], _ht(rep['seconds'])))
                prov['created_empty_dirs'] = rep.get('created_empty_dirs', 0)
                st_['stage'] = 'seal'
                work.save()
            # ---- 3. seal + publish; lab 2's verify runs beside derive
            with ui.stage('Seal') as stg:
                t = time.monotonic()
                digest, record, m, bl_src, bl_sha = seal_fast(staging, row, manifest, a.base_layer_module,
                                                               stats=entry_stats)
                del manifest
                timings['seal'] = {'seconds': time.monotonic() - t}
                prov.update({'receipt_sha256': digest, 'base_layer_module': bl_src, 'base_layer_module_sha256': bl_sha,
                             'complete': record['complete'], 'entries': record['entries'], 'files': record['files'],
                             'symlinks': record['symlinks'], 'directories': record['directories'], 'bytes': record['bytes'],
                             'inventory_sha256': record['inventory_sha256'], 'stat_digest': record['stat_digest']})
                stg.ok('receipt %s' % digest[:12])
            prov['disk'] = sampler.stop()
            sampler = None
            prov['timings'] = timings
            prov['total_seconds'] = time.monotonic() - t_start
            prov['finished_utc'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
            final = publish(cache, key, staging, prov)
            box2 = {}
            lab2_verify = lab2_verifier(m, bl_src, final, digest, box2)

            # lab 2's own check of the sealed layer, beside the runtime tools and the derive (canon4.15: before the prewarm;
            # MEASURED fresh VM, the two cold metadata walks side by side cost 62.6 s instead of 17.5 s). canon4.23: it now
            # leaves the launch's records behind, so the prewarm launch does not repeat it.
            LAB2_VERIFY.update(run=lab2_verify, box=box2, root=str(final / 'RuntimeRoot'))
            # canon4.23: start it now, not after the runtime tools stage: it reads only the published layer; the tools stage
            # writes <layer>.tools beside it (not inside it: the custody identities and fast key stay as recorded)
            start_lab2_check()
            # canon4.12 (lab 4 L4-0066/0067): the runtime's shared-cache builder and order files, from the DMG before it goes,
            # verified against the pinned manifest and published next to the sealed layer (<layer>.tools, receipt bound to the
            # layer receipt). A failure is recorded and setup still succeeds: launches then run without a cache.
            with ui.stage('Runtime tools') as stg:
                try:
                    if st_.get('tools_apfs') and not dmg.exists():   # canon4.26: written by the stream-APFS install
                        extracted, tools_meta = Path(st_['tools_apfs']), {'pipeline': 'stream-apfs'}
                    else:
                        extracted, tools_meta = extract_runtime_tools(row, tl['7zip'], dmg, work.dir)
                    prov['runtime_tools'] = runtime_tools(row, extracted, tools_meta, final, digest)
                    stg.ok('shared-cache builder and order files checked')
                except (SetupError, OSError, KeyError) as error:
                    prov['runtime_tools'] = {'error': str(error)}
                    stg.warn('not available (%s); apps launch without the shared cache' % str(error)[:100])
                atomic_write(cache / 'runtimes' / (key + '.setup.json'), json.dumps(prov, indent=1, sort_keys=True) + '\n')
            if dmg.exists() and not a.keep_archive:
                dmg.unlink()
            if not a.keep_work:
                force_rmtree(work.dir)
                with contextlib.suppress(OSError):
                    (cache / 'work').rmdir()
            return prov
        finally:
            if sampler is not None:
                sampler.stop()


def warm_processes(root, processes=48):
    """canon4.34: lstat (and readlink) every entry under root with the launch's own parallel walker (base_layer_cache.py
    walk_digest: a fork pool of `processes`, in a fresh single-threaded interpreter, so this threaded caller never forks).
    Returns the entry count, or None when the launch module is not beside this kit (then warm_metadata's threads)."""
    module = HERE.parents[1] / 'frostline/runtime/ui-runtime-inputs/base_layer_cache.py'
    if not module.is_file():
        return None
    code = ('import importlib.util,sys;s=importlib.util.spec_from_file_location("blc",sys.argv[1]);m=importlib.util.module_from_spec(s);sys.modules["blc"]=m;'
            's.loader.exec_module(m);print(m.walk_digest(sys.argv[2],int(sys.argv[3]))[1])')
    out = subprocess.run([sys.executable, '-B', '-I', '-c', code, str(module), str(root), str(processes)], capture_output=True,
                         text=True, timeout=1800, env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'}, cwd='/')
    if out.returncode != 0:
        raise RuntimeError('parallel walk failed: ' + out.stderr[-300:])
    return int(out.stdout.split()[-1])


def warm_metadata(root, threads=16):
    """lstat every entry under root from `threads` threads (the kernel overlaps the inode reads; one walker waits on
    each). After the 17 GB unpack the layer's dentries and inodes are mostly evicted; the first launch's fingerprint
    and lab 2's verify both walk all 727,770 entries one stat at a time. MEASURED fresh VM: without this the probe
    launch reached darlingserver after 103.7 s (baseline 42.6 s). lab 4 PERF.md: a parallel walk is 16.8 s cold vs
    72.8 s single-threaded."""
    import queue as _q
    work = _q.Queue()
    work.put(str(root))
    count = [0]
    lock = threading.Lock()

    def run():
        while True:
            try:
                d = work.get(timeout=0.5)
            except _q.Empty:
                return
            n = 0
            try:
                with os.scandir(d) as it:
                    for e in it:
                        e.stat(follow_symlinks=False)
                        n += 1
                        if e.is_dir(follow_symlinks=False):
                            work.put(e.path)
            except OSError:
                pass
            with lock:
                count[0] += n
            work.task_done()

    ts = [threading.Thread(target=run, daemon=True) for _ in range(threads)]
    for t in ts:
        t.start()
    work.join()
    for t in ts:
        t.join()
    return count[0]


def _hb(n):
    return '%.1f GB' % (n / 1e9) if n >= 1e9 else '%.0f MB' % (n / 1e6)


def _ht(s):
    s = int(round(s))
    return '%d s' % s if s < 60 else '%dm %02ds' % divmod(s, 60)


def gc_views_after_derive(res):
    """canon4.34 (alpha gate 2): after a derive (a new kit's launch inputs), drop the cached resource views of kits older than
    the active one and the last FROSTLINE_VIEW_KEEP (default 2). Pinned, mounted and recently used views stay (frostline_views.py).
    FROSTLINE_VIEW_GC=off keeps every view. Never fails setup."""
    if os.environ.get('FROSTLINE_VIEW_GC', 'on') == 'off' or not (res or {}).get('done'):
        return None
    try:
        sys.path.insert(0, str(HERE))
        import frostline_config as FC
        import frostline_views as FV
        out = FV.gc_for(FC.resolve(export=False))
        return {k: (len(v) if isinstance(v, list) and k in ('kept', 'removed') else v) for k, v in out.items() if k != 'views_dir'}
    except Exception as e:   # noqa: BLE001 - housekeeping only
        return {'error': repr(e)[:200]}


def derive_with_progress(a, ui):
    home = os.environ.get('FROSTLINE_HOME')
    if not home:
        return {'derive': 'skipped (lab tree: not an installed kit)'}
    env = dict(os.environ, FROSTLINE_CACHE=str(cache_root(a.cache_dir)))
    argv = [sys.executable, '-B', '-I', str(Path(home) / 'stack/tools/frostline_derive.py')]
    if a.xctest_platform:
        argv += ['--xctest-platform', a.xctest_platform]
    trees = 10
    last = {}
    with ui.stage('Prepare launch inputs', trees, 'trees') as stg:
        p = subprocess.Popen(argv, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        n = 0
        for line in p.stdout:
            try:
                last = json.loads(line)
            except ValueError:
                continue
            if last.get('tree'):
                n += 1
                stg.progress(n, trees, last['tree'])
                stg.note('derived %s (%s files)' % (last['tree'], last.get('files', '-')))
        err = p.stderr.read()
        if p.wait():
            raise SetupError('derive failed: ' + (err or '')[-600:])
        stg.ok('%d trees in %s' % (len(last.get('trees', [])), _ht(last.get('seconds', 0))))
    return last


PROBES = ('Preferences.app',)   # Apple's own Settings app from the user's runtime: a probe that ships no file of ours


def _prewarm_core():
    """canon4.12 r5: (marker path, the recipe core's sha256, the core of the last successful prewarm)."""
    marker = Path(os.environ.get('FROSTLINE_STATE') or os.path.expanduser('~/.local/state/frostline')) / 'prewarm-core.json'
    try:
        rc = json.loads((Path(os.environ.get('FROSTLINE_HOME', '')) / 'stack/core.json').read_text())['core']
        # the lab recipe pins the core record; an installed recipe has sha256 None and the core's artifact digests
        core = rc.get('sha256') or (hashlib.sha256(json.dumps(rc['artifacts'], sort_keys=True).encode()).hexdigest()
                                    if rc.get('artifacts') else None)
    except (OSError, KeyError, TypeError, ValueError):
        core = None
    try:
        last = json.loads(marker.read_text()).get('core_sha256')
    except (OSError, ValueError, AttributeError):
        last = None
    return marker, core, last


PREWARM_KITS_KEPT = 8


def _prewarm_kits():
    """canon4.34 r8: (this kit's content id, the kit content ids already prewarmed on this box). A kit that changes the runtime
    receipt without changing the core (MEASURED: canon4.34 r5 -> r7 on a fresh VM) gets a new LaunchServices store key; its first
    launches each start lsd's 3-minute scan and quit before run.py can save the store (16 s stable), so every launch re-seeded:
    first app 100.6 s, the next four 65-72 s until the shared cache settled ~13 min later. The prewarm launch holds Settings open
    until the store is saved (frostline prewarm), so setup prewarms once per kit, not only once per core. A kit already prewarmed
    here (a rollback, an update back to it) is not prewarmed again. FROSTLINE_SETUP_PREWARM_PER_KIT=0 = the canon4.12 r5 rule."""
    if os.environ.get('FROSTLINE_SETUP_PREWARM_PER_KIT', '1') == '0':
        return None, []
    try:
        kit = json.loads((Path(os.environ.get('FROSTLINE_HOME', '')) / 'stack/KIT-FILES.json').read_text()).get('content_sha256')
    except (OSError, ValueError, AttributeError):
        kit = None
    marker = _prewarm_core()[0]
    try:
        done = json.loads(marker.read_text()).get('kits') or []
    except (OSError, ValueError, AttributeError):
        done = []
    return kit, [k for k in done if isinstance(k, str)]


def prewarm(a, ui, layer):
    """First-on-state work (base-layer fingerprint and verify, resource view, DNS-SD build, compile cache) through the
    real launcher, by launching the runtime's Settings app once. The user's first `frostline up` then costs what a
    normal cold launch costs. Also proves the box end to end (a real first frame, saved as a screenshot)."""
    home = os.environ.get('FROSTLINE_HOME')
    if not home or a.no_prewarm:
        return {'skipped': True}
    cli = [sys.executable, '-B', str(Path(home) / 'stack/tools/frostline.py')]
    app = next((Path(layer) / 'RuntimeRoot/Applications' / p for p in PROBES
                if (Path(layer) / 'RuntimeRoot/Applications' / p / 'Info.plist').is_file()), None)
    if app is None:
        return {'skipped': 'no probe app in this runtime'}
    env = dict(os.environ, FROSTLINE_OUTPUT='json')
    apps = [str(app)] + [str(Path(x).resolve()) for x in (getattr(a, 'prewarm_app', None) or [])]
    out = {'app': str(app), 'apps': apps}
    shots = Path(os.environ.get('FROSTLINE_STATE') or os.path.expanduser('~/.local/state/frostline')) / 'shots'
    shots.mkdir(parents=True, exist_ok=True)
    shot = shots / 'setup-first-launch.png'
    with ui.stage('First launch (Settings)') as stg:
        held = ((LAB2_VERIFY.get('box') or {}).get('cache') or {}).get('custody') == 'recorded'   # canon4.23
        stg.note('one-time work for this machine: %sresource view (about a minute), then Settings starts before the shared cache '
                 'exists (about a minute more)' % ('' if held else 'runtime fingerprint and custody, '))
        t = time.monotonic()
        # canon4.12 (B16, lab 4 L4-0060): `frostline prewarm` launches each app to its first screen and reads canon's run
        # record, so setup knows the base-layer custody and the generation view are in place for the user's first `up`
        # canon4.15: the simulator shared cache (a one-time 2.5-4 min build) is built in the background after this launch
        # canon4.21 goal 3: install.sh installs binutils (readelf/nm for this launch) in the background meanwhile; wait for it
        pend = Path('/run/frostline-install-packages.pending')
        t_pk = time.monotonic()
        while pend.exists() and time.monotonic() - t_pk < 600:
            time.sleep(1)
        out['packages_wait_s'] = round(time.monotonic() - t_pk, 1)
        # canon4.21 goal 3: the first-touch order record of this app is taken by the background job after the shared cache
        # is built (a record taken now predates the cache: the post-build pass would record it again), not here: MEASURED
        # canon4.21 r1 VMs, prewarm 174-179 s of which ~40 s was that second launch. FROSTLINE_SETUP_ORDER=now: as before.
        order = os.environ.get('FROSTLINE_SETUP_ORDER', 'later')
        # lab 4 t95: FROSTLINE_SETUP_CACHE=now builds the shared cache in this launch, so setup returns with it in place
        cache = 'now' if os.environ.get('FROSTLINE_SETUP_CACHE', 'later') == 'now' else 'later'
        argv = cli + ['_prewarm', '--shot', str(shot), '--cache', cache, '--order', order] + sum((['--app', x] for x in apps), [])
        argv += ['--variant', a.prewarm_variant] if getattr(a, 'prewarm_variant', '') else []
        p = subprocess.run(argv, capture_output=True, text=True, env=env)
        try:
            r = json.loads(p.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            r = {'ok': False, 'message': (p.stderr or p.stdout)[-300:]}
        rows = r.get('apps') or []
        first = rows[0] if rows else {}
        out['up'] = {'ok': bool(first.get('ok')), 'error': r.get('error'), 'message': first.get('message') or r.get('message')}
        out['launches'] = rows
        out['first_frame_s'] = first.get('first_frame_s')
        out['custody'] = first.get('custody')
        out['view'] = first.get('view')
        out['screenshot'] = first.get('screenshot')
        out['seconds'] = round(time.monotonic() - t, 1)
        out['shared_cache'] = r.get('shared_cache')
        if first.get('ok'):
            stg.ok('Settings reached its first screen in %s' % _ht(out['first_frame_s'] or out['seconds']))
            if (out.get('shared_cache') or {}).get('state') == 'building':
                ui.detail('the shared cache builds in the background (about 3 min); apps launch meanwhile, a little slower')
            marker, core, _ = _prewarm_core()
            kit, kits = _prewarm_kits()   # canon4.34 r8: and this kit's view and LaunchServices store
            kits = ([kit] if kit else []) + [k for k in kits if k != kit]
            if core or kit:   # canon4.12 r5: the shared-cache generation and the view now match this core
                try:
                    marker.write_text(json.dumps({'core_sha256': core, 'kits': kits[:PREWARM_KITS_KEPT],
                                                  'at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}) + '\n')
                except OSError:
                    pass
        elif r.get('error') == 'busy':
            stg.warn('skipped: another session is running')
        else:
            stg.warn('no first screen (%s); your apps may still work: frostline doctor' % (out['up']['message'] or 'launch failed')[:120])
    return out


# ------------------------------------------------------------------------------------------- export / import (canon4.24)
#
# `frostline setup --export FILE` writes this machine's prepared runtime state to one zstd-compressed file; `frostline
# setup --import FILE` (or `-` for stdin) restores it on another machine without the 8.5 GB download. The file carries
# BYTES ONLY: which entries exist, their types, sizes, modes, mtimes, link texts and sha256 all come from the importer's
# own pinned manifest (the same one a download is checked against). The import streams every RuntimeRoot file through
# the setup unpacker (frostline_extract.extract, in-flight sha256 against the pin), seals the tree on this machine (its
# inodes, so a new receipt), and rebuilds the runtime tools from the pinned original builder; everything keyed by this
# host's identities (base-layer custody and verify cache, verdicts, the resource view, the shared cache, order records,
# machine.json and the derived trees) is made again here by the steps a fresh setup runs after its unpack (derive, lab 2's
# verify, the first launch). A tampered, truncated or foreign file is refused before anything is published.
#
# Layout (inside one zstd stream): MAGIC, u64 big-endian length + header JSON, then for every RuntimeRoot entry of the
# pinned manifest in sorted path order its bytes (file contents; symlink text; nothing for a directory), then the three
# runtime tools (the ORIGINAL pinned builder, rebuilt from the derived copy, and the two order files) in RUNTIME_TOOLS
# order at their pinned sizes, then END_MAGIC. Nothing in the header is trusted beyond picking the pin it must match.

EXPORT_MAGIC = b'FROSTLINE-STATE\x001\n'
EXPORT_END = b'FROSTLINE-STATE-END\n'
EXPORT_FORMAT = 1


def _zstd():
    z = shutil.which('zstd', path='/usr/bin:/bin:/usr/local/bin')
    if not z:
        raise SetupError('zstd is missing: export and import use it (sudo apt-get install zstd)')
    return z


def unretarget_builder(sim, changes):
    """The original builder bytes from the simulator copy retarget_builder() made and its recorded changes. Older setups
    did not record minos/sdk: those are searched over plausible macOS versions; the caller checks the result against the
    pinned sha256 either way, so a wrong guess is a refusal, never a different file."""
    b = bytearray(sim)
    n, off = struct.unpack_from('<I', b, 16)[0], 32
    bv = None
    swaps = {c['new']: c['old'] for c in changes if 'new' in c and 'old' in c}
    plat = next((c for c in changes if 'new_platform' in c), None)
    if plat is None:
        raise SetupError('runtime tools receipt has no LC_BUILD_VERSION change')
    for _ in range(n):
        cmd, size = struct.unpack_from('<II', b, off)
        if cmd == 0x32:
            bv = off + 8
        if cmd in (0xc, 0x18, 0x80000018, 0x8000001f, 0x80000023):
            so = off + struct.unpack_from('<I', b, off + 8)[0]
            end = b.index(0, so)
            cur = bytes(b[so:end]).decode()
            if cur in swaps:
                old = swaps[cur].encode()
                if so + len(old) > off + size or any(b[end:so + len(old)]):
                    raise SetupError('runtime tools: the builder load command does not leave room for its original path')
                b[so:so + len(old)] = old
        off += size
    if bv is None:
        raise SetupError('runtime tools builder has no LC_BUILD_VERSION')
    struct.pack_into('<I', b, bv, plat['old_platform'])
    if 'old_minos' in plat and 'old_sdk' in plat:
        struct.pack_into('<II', b, bv + 4, plat['old_minos'], plat['old_sdk'])
        return bytes(b), [(plat['old_minos'], plat['old_sdk'])]
    return bytes(b), None   # caller searches minos/sdk


def original_builder(tools_dir, pin):
    """(bytes, (minos, sdk)) of the pinned original builder rebuilt from <layer>.tools, checked against pin."""
    rec = json.loads((Path(tools_dir) / 'receipt.json').read_text())
    sim = (Path(tools_dir) / 'update_dyld_sim_shared_cache.sim').read_bytes()
    b, known = unretarget_builder(sim, rec.get('builder_retarget') or [])
    if known:
        if len(b) != pin['size'] or hashlib.sha256(b).hexdigest() != pin['sha256']:
            raise SetupError('runtime tools: the rebuilt builder differs from the pinned manifest')
        return b, known[0]
    bv = next(c['offset'] for c in rec['builder_retarget'] if 'new_platform' in c)
    head = hashlib.sha256(b[:bv + 4])
    tail = b[bv + 12:]
    vers = [(major << 16) | (minor << 8) for major in range(10, 30) for minor in range(0, 8)]
    for minos in vers:
        for sdk in vers:
            if sdk < minos:
                continue
            h = head.copy()
            h.update(struct.pack('<II', minos, sdk))
            h.update(tail)
            if h.hexdigest() == pin['sha256']:
                bb = bytearray(b)
                struct.pack_into('<II', bb, bv + 4, minos, sdk)
                return bytes(bb), (minos, sdk)
    raise SetupError('runtime tools: no rebuild of the builder matches the pinned manifest')


def _tool_pins(row):
    pins = {}
    with lzma.open(SETUP_DATA / row['manifest'], 'rt') as f:
        for line in f:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if r.get('path') in ['Contents/Resources/' + n for n in RUNTIME_TOOLS]:
                pins[r['path'].rsplit('/', 1)[1]] = r
    if sorted(pins) != sorted(RUNTIME_TOOLS):
        raise SetupError('the pinned manifest lacks the runtime tools')
    return pins


def _kit_version():
    try:
        return json.loads((Path(os.environ.get('FROSTLINE_HOME', '')) / 'stack/core.json').read_text()).get('version')
    except (OSError, ValueError):
        return None


def export_state(a, ui):
    key, row = select(a)
    cache = cache_root(a.cache_dir)
    rt = cache / 'runtimes'
    layer = rt / key
    out = a.export_state
    zstd = _zstd()
    level = int(os.environ.get('FROSTLINE_EXPORT_LEVEL', '3'))
    t0 = time.monotonic()
    with cache_lock(cache):
        prov_path = rt / (key + '.setup.json')
        if not (layer / 'receipt.json').is_file() or not prov_path.is_file():
            raise SetupError('nothing to export: iOS %s is not set up here (frostline setup)' % row['version'])
        prov = json.loads(prov_path.read_text())
        receipt_sha = sha_file(layer / 'receipt.json')
        if receipt_sha != prov.get('receipt_sha256'):
            raise SetupError('the installed runtime\'s receipt changed since setup (frostline setup --force)')
        rec = json.loads((layer / 'receipt.json').read_text())
        with ui.stage('Check what to export') as stg:
            manifest = load_manifest_mtimes(row)   # the pin: entry order and sizes (the importer uses its own copy)
            if rec.get('entries') != len(manifest) or rec.get('complete') is not True:
                raise SetupError('the installed runtime is incomplete (frostline setup --force)')
            pins = _tool_pins(row)
            tools_dir = Path(str(layer) + '.tools')
            if not (tools_dir / 'receipt.json').is_file():
                raise SetupError('the runtime tools are missing (%s): frostline setup --force' % tools_dir)
            builder, (minos, sdk) = original_builder(tools_dir, pins[RUNTIME_TOOLS[0]])
            tool_bytes = [builder]
            for n in RUNTIME_TOOLS[1:]:
                data = (tools_dir / n).read_bytes()
                if len(data) != pins[n]['size'] or hashlib.sha256(data).hexdigest() != pins[n]['sha256']:
                    raise SetupError('runtime tool %s differs from the pinned manifest' % n)
                tool_bytes.append(data)
            stg.ok('{:,} entries, {} of files, runtime tools'.format(len(manifest), _hb(rec['bytes'])))
        header = {'kind': 'frostline-state-export', 'format': EXPORT_FORMAT, 'key': key, 'build': row['build'],
                  'version': row['version'], 'arch': row['arch'], 'manifest_sha256': row['manifest_sha256'],
                  'inventory_sha256': rec.get('inventory_sha256'), 'entries': len(manifest), 'bytes': rec.get('bytes'),
                  'source_receipt_sha256': receipt_sha, 'setup_version': VERSION, 'kit_version': _kit_version(),
                  'created_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'sections': ['runtime-root', 'runtime-tools'],
                  'builder_build_version': {'minos': minos, 'sdk': sdk}, 'compression': 'zstd -%d' % level,
                  'not_included': 'host-bound state (custody, verify cache, verdicts, resource views, shared cache, order '
                                  'records, derived trees, machine.json): the import makes them again'}
        hb = json.dumps(header, sort_keys=True).encode()
        dest = None
        if out == '-':
            zout = sys.stdout.buffer
        else:
            dest = Path(out).expanduser().resolve()
            tmpd = dest.with_name('.%s.%d.part' % (dest.name, os.getpid()))
            zout = open(tmpd, 'wb')
        z = subprocess.Popen([zstd, '-q', '-T0', '-%d' % level, '-c'], stdin=subprocess.PIPE, stdout=zout, bufsize=0)
        root = layer / 'RuntimeRoot'
        rels = sorted(manifest)
        sent = [0]
        total = rec['bytes']

        def read(rel):
            fd = os.open(root / rel, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
            try:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode) or st.st_size != manifest[rel][1]:
                    raise SetupError('the installed runtime changed: %s (frostline setup --verify)' % rel)
                with contextlib.suppress(OSError):
                    os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_SEQUENTIAL)
                chunks, left = [], st.st_size
                while left:
                    c = os.read(fd, min(left, 8 << 20))
                    if not c:
                        raise SetupError('the installed runtime changed while exporting: %s' % rel)
                    chunks.append(c)
                    left -= len(c)
                return chunks
            finally:
                os.close(fd)

        try:
            with ui.stage('Export', total, 'bytes') as stg:
                w = z.stdin.write
                w(EXPORT_MAGIC + struct.pack('>Q', len(hb)) + hb)
                # readers run ahead of the writer (ordered), bounded to ~256 MiB in flight; big files are read inline
                with concurrent.futures.ThreadPoolExecutor(max(2, min(8, (a.jobs or 4) * 2))) as pool:
                    window, it = 0, iter(rels)
                    pending = collections.deque()
                    last = 0.0

                    def fill():
                        nonlocal window
                        while window < (256 << 20) and len(pending) < 4096:
                            rel = next(it, None)
                            if rel is None:
                                return
                            k = manifest[rel]
                            if k[0] == 'f' and k[1] <= (32 << 20):
                                pending.append((rel, pool.submit(read, rel)))
                                window += k[1]
                            else:
                                pending.append((rel, None))
                    fill()
                    while pending:
                        rel, fut = pending.popleft()
                        k = manifest[rel]
                        if k[0] == 'd':
                            pass
                        elif k[0] == 'l':
                            text = os.readlink(root / rel)
                            if text != k[3]:
                                raise SetupError('the installed runtime changed: %s (frostline setup --verify)' % rel)
                            w(text.encode('utf-8', 'surrogateescape'))
                        else:
                            chunks = fut.result() if fut is not None else read(rel)
                            for c in chunks:
                                w(c)
                            sent[0] += k[1]
                            if fut is not None:
                                window -= k[1]
                        fill()
                        if time.monotonic() - last > 0.25:
                            last = time.monotonic()
                            stg.progress(sent[0], total)
                for data in tool_bytes:
                    w(data)
                w(EXPORT_END)
                z.stdin.close()
                if z.wait():
                    raise SetupError('zstd failed (exit %d)' % z.returncode)
                stg.progress(total, total)
                stg.ok('%s in %s' % (_hb(total), _ht(time.monotonic() - t0)))
        except BaseException:
            with contextlib.suppress(Exception):
                z.kill()
            if dest is not None:
                with contextlib.suppress(OSError):
                    tmpd.unlink()
            raise
        finally:
            if dest is not None:
                zout.close()
        res = {'export': str(dest) if dest else '-', 'header': header, 'seconds': round(time.monotonic() - t0, 1)}
        if dest is not None:
            os.replace(tmpd, dest)
            res['bytes'] = dest.stat().st_size
            res['sha256'] = sha_file(dest) if a.verbose else None
        return res


def _records(manifest, prefix):
    """7-Zip-shaped listing records for frostline_extract, from the pinned manifest (sorted path order)."""
    for rel in sorted(manifest):
        k = manifest[rel]
        if k[0] == 'd':
            yield {'Path': prefix + '/' + rel, 'Mode': 'drwxr-xr-x', 'Size': '0'}
        elif k[0] == 'l':
            yield {'Path': prefix + '/' + rel, 'Mode': 'lrwxrwxrwx', 'Size': str(len(k[3].encode('utf-8', 'surrogateescape')))}
        else:
            yield {'Path': prefix + '/' + rel, 'Mode': '-r--r--r--', 'Size': str(k[1])}


def run_import(a, ui):
    """frostline setup --import FILE: a prepared state from another machine -> this machine's sealed layer + runtime tools
    (then derive, lab 2's verify and the first launch, as after a download)."""
    key, row = select(a)
    cache = cache_root(a.cache_dir)
    min_free = int(a.min_free_gb * 1e9)
    jobs = a.jobs or max(2, min(8, len(os.sched_getaffinity(0)) if hasattr(os, 'sched_getaffinity') else (os.cpu_count() or 2)))
    rt = cache / 'runtimes'
    rt.mkdir(parents=True, exist_ok=True)
    zstd = _zstd()
    sys.path.insert(0, str(HERE))
    import frostline_extract as FX
    src = a.import_state
    with cache_lock(cache):
        layer_root_private(rt)
        if (rt / key).exists() and not a.force:
            raise SetupError('iOS %s is already set up here; to replace it from the file: frostline setup --import %s --force'
                             % (row['version'], src))
        t_start = time.monotonic()
        sampler = DiskSampler(cache)
        timings = {}
        prov = {'kind': 'frostline-setup', 'setup_version': VERSION, 'pipeline': 'import', 'key': key, 'build': row['build'],
                'version': row['version'], 'arch': row['arch'], 'platform': row['platform'], 'source': 'frostline-export',
                'started_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'host': os.uname().machine, 'jobs': jobs}
        staging = rt / ('.staging-' + key)
        work = cache / 'work' / ('import-' + key)
        z = None
        try:
            mbox = {}
            mthread = threading.Thread(target=lambda: mbox.update(m=load_manifest_mtimes(row)), daemon=True)
            mthread.start()
            if src == '-':
                z = subprocess.Popen([zstd, '-q', '-d', '-c'], stdin=sys.stdin.buffer, stdout=subprocess.PIPE, bufsize=0)
            else:
                p = Path(src).expanduser()
                if not p.is_file():
                    raise SetupError('no export file at %s' % p)
                z = subprocess.Popen([zstd, '-q', '-d', '-c', str(p)], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, bufsize=0)
            s = FX.Stream(z.stdout)
            try:
                magic = b''.join(bytes(x) for x in s.take(len(EXPORT_MAGIC)))
            except FX.ExtractError:
                magic = b''
            if magic != EXPORT_MAGIC:
                raise SetupError('%s is not a frostline setup --export file' % src)
            hlen = struct.unpack('>Q', b''.join(bytes(x) for x in s.take(8)))[0]
            if hlen > 1 << 20:
                raise SetupError('the export header is too large: refused')
            header = json.loads(b''.join(bytes(x) for x in s.take(hlen)))
            if header.get('kind') != 'frostline-state-export' or header.get('format') != EXPORT_FORMAT:
                raise SetupError('the export file format %r is not supported by this kit' % header.get('format'))
            if header.get('key') != key or header.get('manifest_sha256') != row['manifest_sha256']:
                raise SetupError('the export is for %s (manifest %s), not this kit\'s pin %s'
                                 % (header.get('key'), str(header.get('manifest_sha256'))[:12], row['manifest_sha256'][:12]))
            prov['imported'] = {k: header.get(k) for k in ('source_receipt_sha256', 'created_utc', 'kit_version', 'setup_version',
                                                           'compression')}
            mthread.join()
            if 'm' not in mbox:
                raise SetupError('vendored manifest differs from its pin')
            manifest = mbox.pop('m')
            if staging.exists():
                with ui.stage('Clean up an interrupted unpack'):
                    force_rmtree(staging)
            staging.mkdir()
            need(cache, row['runtime_bytes'] * 1.02, min_free, 'import')
            with ui.stage('Unpack and check', row['runtime_bytes'], 'bytes') as stg:
                rep = FX.extract(None, None, 'R', staging / 'RuntimeRoot', manifest, jobs=min(4, jobs),
                                 progress=lambda d, t, n: stg.progress(d, t, '{:,} files'.format(n)), log=stg.note,
                                 source=(_records(manifest, 'R'), s), strict=True)
                entry_stats = rep.pop('stats', None)
                prov['verification'] = rep
                timings['extract'] = {'seconds': rep['seconds']}
                if not rep['ok']:
                    raise SetupError('the export does not match the pinned manifest, refused (nothing was installed): %s' % json.dumps(
                        {k: rep[k] for k in ('missing', 'extra', 'type_mismatch', 'size_mismatch', 'sha256_mismatch',
                                             'symlink_target_mismatch', 'mismatch_sample')}))
                stg.ok('{:,} files in {} · all match Apple\'s manifest'.format(rep['files_sha256_checked'], _ht(rep['seconds'])))
            # the runtime tools at their pinned sizes; runtime_tools() checks their sha256 and derives the builder again
            pins = _tool_pins(row)
            if work.exists():
                force_rmtree(work)
            tdir = work / 'tools'
            tdir.mkdir(parents=True, mode=0o700)
            for n in RUNTIME_TOOLS:
                with open(tdir / n, 'xb') as f:
                    for piece in s.take(pins[n]['size']):
                        f.write(piece)
            if b''.join(bytes(x) for x in s.take(len(EXPORT_END))) != EXPORT_END or not s.at_end():
                raise SetupError('the export file has unexpected bytes after its last entry: refused')
            if z.wait():
                raise SetupError('zstd could not decompress the export (exit %d): damaged or truncated' % z.returncode)
            prov['created_empty_dirs'] = rep.get('created_empty_dirs', 0)
            with ui.stage('Seal') as stg:
                t = time.monotonic()
                digest, record, m, bl_src, bl_sha = seal_fast(staging, row, manifest, a.base_layer_module, stats=entry_stats)
                del manifest
                timings['seal'] = {'seconds': time.monotonic() - t}
                prov.update({'receipt_sha256': digest, 'base_layer_module': bl_src, 'base_layer_module_sha256': bl_sha,
                             'complete': record['complete'], 'entries': record['entries'], 'files': record['files'],
                             'symlinks': record['symlinks'], 'directories': record['directories'], 'bytes': record['bytes'],
                             'inventory_sha256': record['inventory_sha256'], 'stat_digest': record['stat_digest']})
                stg.ok('receipt %s (this machine\'s)' % digest[:12])
            prov['disk'] = sampler.stop()
            sampler = None
            prov['timings'] = timings
            prov['total_seconds'] = time.monotonic() - t_start
            prov['finished_utc'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
            final = publish(cache, key, staging, prov)
            box2 = {}
            LAB2_VERIFY.update(run=lab2_verifier(m, bl_src, final, digest, box2), box=box2, root=str(final / 'RuntimeRoot'))
            start_lab2_check()
            with ui.stage('Runtime tools') as stg:
                try:
                    prov['runtime_tools'] = runtime_tools(row, tdir, {'source': 'frostline-export'}, final, digest)
                    stg.ok('shared-cache builder and order files checked')
                except (SetupError, OSError, KeyError) as error:
                    prov['runtime_tools'] = {'error': str(error)}
                    stg.warn('not available (%s); apps launch without the shared cache' % str(error)[:100])
                atomic_write(rt / (key + '.setup.json'), json.dumps(prov, indent=1, sort_keys=True) + '\n')
            force_rmtree(work)
            with contextlib.suppress(OSError):
                (cache / 'work').rmdir()
            return prov
        except BaseException as error:
            if staging.exists():
                force_rmtree(staging)
            if work.exists():
                force_rmtree(work)
            if isinstance(error, FX.ExtractError) and 'does not match the pinned manifest' in str(error):
                raise SetupError('the export does not match the pinned manifest, refused (nothing was installed): %s' % error) from None
            if isinstance(error, FX.ExtractError):   # the stream ended early, or a write failed
                raise SetupError('the export file is truncated or damaged, refused (nothing was installed): %s' % error) from None
            raise
        finally:
            if z is not None:
                if z.poll() is None:
                    z.kill()
                    z.wait()
                z.stdout.close()
            if sampler is not None:
                sampler.stop()


# canon4.26 (SLIM-PROFILE §1): the sealed RuntimeRoot as one reproducible, read-only squashfs image. `--export-image FILE`
# builds it from this machine's sealed layer with pinned mksquashfs flags (the same bytes on every host: MEASURED canon4.24,
# two VMs, one sha256); `--import-image FILE|-` hands its bytes to the kit's root mount helper, which hashes them while it
# writes STATE/images/KEY.sqsh (root-owned) and keeps the file only when it is the kit pin (stack/setup/images.json); the
# helper then mounts it (loop, ro) at cache/runtimes/KEY/RuntimeRoot. Setup seals the mounted tree here (one stat walk; the
# image's inode numbers come from the image, so the stat digest is the same on every host), and lab 2's verify, derive and
# the first launch follow as after a download. Nothing is unpacked: 8.65 GB on disk instead of 19.4 GB, and no 17 GB hash
# (the pinned image digest stands for it). Host-bound records (custody, views, verdicts, the shared cache) are made here.
# The image carries no runtime tools: launches run without the dyld shared cache (SLIM-PROFILE §2).
IMAGE_PINS = SETUP_DATA / 'images.json'


def image_pin(key):
    try:
        pin = json.loads(IMAGE_PINS.read_text()).get('images', {}).get(key)
    except (OSError, ValueError):
        pin = None
    if not pin:
        raise SetupError('this kit pins no runtime image for %s (not pinned)' % key)
    return pin


def mount_helper(*args, stdin=None):
    home = os.environ.get('FROSTLINE_HOME')
    if not home:
        raise SetupError('runtime images need an installed kit (its root mount helper)')
    # the resolved kit (REVIEW-1430 F2): the sudo rules name kit directories, never the PREFIX link
    return subprocess.Popen(['sudo', '-n', '/usr/bin/python3', '-B', str(Path(os.path.realpath(home)) / 'stack/tools/frostline_mount.py')] + list(args),
                            stdin=stdin, stdout=subprocess.PIPE, stderr=subprocess.PIPE)


def run_helper(*args):
    p = mount_helper(*args, stdin=subprocess.DEVNULL)
    out, err = p.communicate()
    if p.returncode:
        raise SetupError('the mount helper refused %s: %s' % (args[0], (err or out).decode(errors='replace').strip()[-300:]))
    return out.decode(errors='replace')


def is_mountpoint(path):
    with open('/proc/self/mountinfo') as f:
        return any(line.split()[4] == str(path) for line in f)


def image_layer(cache, key):
    """the layer directory whose RuntimeRoot is a mounted runtime image, mounting it again if needed (after a reboot
    without frostline-image.service), or None for an unpacked layer"""
    p = cache / 'runtimes' / (key + '.setup.json')
    try:
        prov = json.loads(p.read_text())
    except (OSError, ValueError):
        return None
    if prov.get('pipeline') != 'image':
        return None
    root = cache / 'runtimes' / key / 'RuntimeRoot'
    if not is_mountpoint(root):
        run_helper('image-mount', key)
    return root


def export_image(a, ui):
    key, row = select(a)
    cache = cache_root(a.cache_dir)
    layer = cache / 'runtimes' / key
    pin = image_pin(key)
    mk = shutil.which('mksquashfs')
    if not mk:
        raise SetupError('mksquashfs is missing (sudo apt-get install squashfs-tools)')
    t0 = time.monotonic()
    with cache_lock(cache):
        prov = json.loads((cache / 'runtimes' / (key + '.setup.json')).read_text()) if (cache / 'runtimes' / (key + '.setup.json')).is_file() else None
        if prov is None or not (layer / 'receipt.json').is_file() or sha_file(layer / 'receipt.json') != prov.get('receipt_sha256'):
            raise SetupError('nothing to export: iOS %s is not set up here (frostline setup)' % row['version'])
        dest = Path(a.export_image).expanduser().resolve()
        tmp = dest.with_name('.%s.%d.part' % (dest.name, os.getpid()))
        jobs = a.jobs or max(1, len(os.sched_getaffinity(0)))
        ver = subprocess.run([mk, '-version'], capture_output=True, text=True).stdout.split('\n')[0].strip()
        with ui.stage('Build the runtime image') as stg:
            argv = [mk, str(layer / 'RuntimeRoot'), str(tmp), '-noappend', '-quiet', '-no-progress', '-processors', str(jobs)] + pin['mksquashfs_flags']
            p = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True)
            if p.returncode:
                with contextlib.suppress(OSError):
                    tmp.unlink()
                raise SetupError('mksquashfs failed: ' + (p.stderr or p.stdout)[-400:])
            build_s = time.monotonic() - t0
            digest, n = sha_file(tmp), tmp.stat().st_size
            os.replace(tmp, dest)
            pinned = digest == pin['sha256'] and n == pin['bytes']
            (stg.ok if pinned else stg.warn)('%s, sha256 %s%s' % (_hb(n), digest[:12], ' = the kit pin' if pinned else
                                             ' differs from the kit pin (mksquashfs %s; pinned %s)' % (ver, pin.get('mksquashfs'))))
    return {'image': str(dest), 'bytes': n, 'sha256': digest, 'pinned': pinned, 'mksquashfs': ver,
            'build_seconds': round(build_s, 1), 'seconds': round(time.monotonic() - t0, 1)}


def run_import_image(a, ui):
    """frostline setup --import-image FILE|-: a kit-pinned runtime image -> this machine's sealed, mounted layer."""
    key, row = select(a)
    cache = cache_root(a.cache_dir)
    min_free = int(a.min_free_gb * 1e9)
    pin = image_pin(key)
    rt = cache / 'runtimes'
    rt.mkdir(parents=True, exist_ok=True)
    final = rt / key
    if cache.resolve() != (state_dir() / 'cache').resolve():
        raise SetupError('a runtime image is mounted only under $FROSTLINE_STATE/cache, not %s' % cache)
    src = a.import_image
    with cache_lock(cache):
        layer_root_private(rt)
        if final.exists() and not a.force:
            raise SetupError('iOS %s is already set up here; to replace it from the image: frostline setup --import-image %s --force'
                             % (row['version'], src))
        t_start = time.monotonic()
        sampler = DiskSampler(cache)
        timings = {}
        prov = {'kind': 'frostline-setup', 'setup_version': VERSION, 'pipeline': 'image', 'key': key, 'build': row['build'],
                'version': row['version'], 'arch': row['arch'], 'platform': row['platform'], 'source': 'frostline-image',
                'started_utc': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()), 'host': os.uname().machine}
        mbox = {}
        mthread = threading.Thread(target=lambda: mbox.update(m=load_manifest_mtimes(row)), daemon=True)
        mthread.start()
        if final.exists() or (rt / (key + '.setup.json')).exists():
            with ui.stage('Remove the runtime that is set up here'):
                if (final / 'RuntimeRoot').is_dir() and is_mountpoint(final / 'RuntimeRoot'):
                    run_helper('image-umount', key)
                with contextlib.suppress(OSError):
                    (rt / (key + '.setup.json')).unlink()
                if final.exists():
                    force_rmtree(final)
        run_helper('image-remove', key)
        # the image, its derived trees (composed runtime 2.77 GB + 0.36 GB, MEASURED) and a first resource view (~0.5 GB)
        need(cache, pin['bytes'] + 3.7e9, min_free, 'the runtime image')
        published = False
        try:
            with ui.stage('Copy and check the image', pin['bytes'], 'bytes') as stg:
                t = time.monotonic()
                inp = sys.stdin.buffer if src == '-' else open(Path(src).expanduser(), 'rb')
                h = mount_helper('image-install', key, stdin=subprocess.PIPE)
                n = 0
                try:
                    while True:
                        b = inp.read(1 << 22)
                        if not b:
                            break
                        n += len(b)
                        h.stdin.write(b)
                        stg.progress(n, pin['bytes'], '')
                        if n > pin['bytes']:
                            break
                except BrokenPipeError:
                    pass
                finally:
                    with contextlib.suppress(OSError):
                        h.stdin.close()
                    if inp is not sys.stdin.buffer:
                        inp.close()
                out, err = h.stdout.read(), h.stderr.read()
                h.wait()
                if h.returncode:
                    raise SetupError('the image is not the one this kit pins, refused (nothing was installed): %s'
                                     % (err or out).decode(errors='replace').strip()[-300:])
                res = json.loads(out.decode().strip().splitlines()[-1])
                timings['copy'] = {'seconds': time.monotonic() - t, 'bytes': n}
                prov['image'] = {'path': res['path'], 'sha256': res['sha256'], 'bytes': res['bytes'], 'pinned': True}
                stg.ok('%s · sha256 = the kit pin (%s)' % (_hb(n), _ht(time.monotonic() - t)))
            with ui.stage('Mount the image') as stg:
                t = time.monotonic()
                final.mkdir(mode=0o755)
                (final / 'RuntimeRoot').mkdir(mode=0o755)
                run_helper('image-mount', key)
                if not is_mountpoint(final / 'RuntimeRoot'):
                    raise SetupError('the runtime image did not mount at %s' % (final / 'RuntimeRoot'))
                timings['mount'] = {'seconds': time.monotonic() - t}
                stg.ok('read-only at %s' % (final / 'RuntimeRoot'))
            mthread.join()
            if 'm' not in mbox:
                raise SetupError('vendored manifest differs from its pin')
            manifest = mbox.pop('m')
            with ui.stage('Seal') as stg:
                t = time.monotonic()
                digest, record, m, bl_src, bl_sha = seal_fast(final, row, manifest, a.base_layer_module)
                del manifest
                timings['seal'] = {'seconds': time.monotonic() - t}
                prov.update({'receipt_sha256': digest, 'base_layer_module': bl_src, 'base_layer_module_sha256': bl_sha,
                             'complete': record['complete'], 'entries': record['entries'], 'files': record['files'],
                             'symlinks': record['symlinks'], 'directories': record['directories'], 'bytes': record['bytes'],
                             'inventory_sha256': record['inventory_sha256'], 'stat_digest': record['stat_digest']})
                stg.ok('receipt %s (this machine\'s)' % digest[:12])
            layer_root_private(final)
            prov['runtime_tools'] = {'skipped': 'a runtime image carries no runtime tools: apps launch without the shared cache'}
            prov['disk'] = sampler.stop()
            sampler = None
            prov['timings'] = timings
            prov['total_seconds'] = time.monotonic() - t_start
            prov['finished_utc'] = time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())
            prov['path'] = str(final)
            atomic_write(rt / (key + '.setup.json'), json.dumps(prov, indent=1, sort_keys=True) + '\n')
            published = True
            box2 = {}
            LAB2_VERIFY.update(run=lab2_verifier(m, bl_src, final, digest, box2), box=box2, root=str(final / 'RuntimeRoot'))
            start_lab2_check()
            return prov
        finally:
            if not published:
                with contextlib.suppress(Exception):
                    if (final / 'RuntimeRoot').is_dir() and is_mountpoint(final / 'RuntimeRoot'):
                        run_helper('image-umount', key)
                    if final.exists():
                        force_rmtree(final)
                    run_helper('image-remove', key)
            if sampler is not None:
                sampler.stop()


def kick_shared_cache(layer):
    """canon4.24 (lab 3 v52 item 5): setup on an already set-up state (a kit upgrade that kept the core) starts the background
    shared-cache build for the kit's generation key (a build that finds its generation admits at once); without this the new key
    could stay unbuilt and every launch ran uncached."""
    home = os.environ.get('FROSTLINE_HOME')
    app = next((Path(layer) / 'RuntimeRoot/Applications' / p for p in PROBES
                if (Path(layer) / 'RuntimeRoot/Applications' / p / 'Info.plist').is_file()), None)
    if not home or app is None:
        return {'skipped': 'no kit home or probe app'}
    try:
        p = subprocess.run([sys.executable, '-B', str(Path(home) / 'stack/tools/frostline.py'), '_cache-kick', '--app', str(app)],
                           capture_output=True, text=True, env=dict(os.environ, FROSTLINE_OUTPUT='json'), timeout=60)
        return json.loads(p.stdout.strip().splitlines()[-1]).get('shared_cache')
    except (OSError, ValueError, IndexError, subprocess.SubprocessError) as e:
        return {'error': repr(e)[:200]}


def locate_import(src, row):
    if src.is_file() and src.suffix == '.dmg':
        return src
    cands = [src, src / 'Contents/Resources/RuntimeRoot', src / 'RuntimeRoot']
    for parent, dirs, _ in os.walk(src):
        if parent.count(os.sep) - str(src).count(os.sep) > 5:
            dirs[:] = []
            continue
        for d in dirs:
            if d.endswith('.simruntime'):
                cands.append(Path(parent) / d / 'Contents/Resources/RuntimeRoot')
    for c in cands:
        sv = c / 'System/Library/CoreServices/SystemVersion.plist'
        if sv.is_file():
            v = plistlib.loads(sv.read_bytes())
            if v.get('ProductBuildVersion') != row['build']:
                raise SetupError('%s is build %s, not %s' % (c, v.get('ProductBuildVersion'), row['build']))
            return c
    raise SetupError('no %s RuntimeRoot, .simruntime or .dmg under %s' % (row['build'], src))


def ui_test_capability():
    """C148: implementation capability plus local prerequisites, without starting a session."""
    out = {'supported': True, 'version': 1, 'experimental': True, 'runner_assembly': True}
    missing = []
    try:
        machine = json.loads((state_dir() / 'machine.json').read_text())
        entry = machine.get('derived', {}).get('additions-xct', {})
        resources = Path(entry['path']) / 'resources/Developer'
        for rel in ('Library/Xcode/Agents/XCTRunner.app/XCTRunner',
                    'Library/Frameworks/XCTest.framework/XCTest',
                    'Library/Frameworks/XCUIAutomation.framework/XCUIAutomation',
                    'Library/PrivateFrameworks/XCTAutomationSupport.framework/XCTAutomationSupport'):
            if not (resources / rel).is_file():
                missing.append(rel)
    except (OSError, ValueError, KeyError):
        missing.append('derived XCTest platform')
    try:
        index = json.loads((Path(os.environ.get('FROSTLINE_HOME', '')) / 'prebuilt/index.json').read_text())
        for step in ('ax-systemwide-compile', 'ax-systemwide-link'):
            if not any(key.startswith(step + ' ') and value for key, value in index.items()):
                missing.append('prebuilt:' + step)
    except (OSError, ValueError):
        missing.append('native prebuilt index')
    out.update(ready=not missing, missing=missing)
    return out


def status(a):
    cache = cache_root(a.cache_dir)
    out = {'cache': str(cache), 'runtimes': {}, 'ui_tests': ui_test_capability()}
    for key in BUILDS:
        p = cache / 'runtimes' / (key + '.setup.json')
        w = cache / 'work' / key / 'state.json'
        e = {'installed': p.exists() and (cache / 'runtimes' / key).exists(),
             'descriptor_status': 'complete' if key in OFFERED else 'partial'}
        if p.exists():
            prov = json.loads(p.read_text())
            e.update({k: prov.get(k) for k in ('receipt_sha256', 'entries', 'files', 'symlinks', 'complete', 'source',
                                               'finished_utc', 'path')})
            if a.verify or a.deep:
                m, _ = base_layer_module(a.base_layer_module)
                r = m.verify(cache / 'runtimes' / key, prov['receipt_sha256'], deep=a.deep)
                e['verified'] = {'ok': True, 'deep': r['deep_checked'], 'entries': r['entries_count']}
        if w.exists():
            e['in_progress_stage'] = json.loads(w.read_text()).get('stage')
        if key not in OFFERED and not p.exists() and not w.exists():
            continue    # a partial runtime nobody set up: not part of this machine's status
        out['runtimes'][key] = e
    # lab 3 v62 (L3-0342): the Xcode whose XCTest files `setup --derive` put in this state (machine.json is readable only by the
    # service user; tools such as the build stream's flb compare it with the Xcode their products were built with)
    try:
        m = json.loads((state_dir() / 'machine.json').read_text())
        x = ((m.get('derived') or {}).get('additions-xct') or {})
        out['xctest'] = dict({k: (x.get('xctest') or {}).get(k) for k in ('version', 'build', 'form', 'files')}, derived=True) \
            if x else {'derived': False}
    except FileNotFoundError:
        out['xctest'] = {'derived': False}
    except (OSError, ValueError) as e:
        out['xctest'] = {'derived': None, 'error': repr(e)[:200]}
    return out


ERRORS = (   # SetupError text -> (what, why, next command). COPY.md has the voice; every error names the next command.
    # canon4.24: --import refusals (before 'sha256' and 'needs ': the export's own words)
    ('the export', "That export file can't be used here.", None, 'frostline setup   (download from Apple instead)'),
    ('export file', "That export file can't be used here.", None, 'frostline setup   (download from Apple instead)'),
    ('zstd is missing', 'zstd is not installed.', None, 'sudo apt-get install zstd'),
    # canon4.26: runtime images
    ('mksquashfs is missing', 'squashfs-tools is not installed.', None, 'sudo apt-get install squashfs-tools'),
    ('not the one this kit pins', "That runtime image can't be used here.", None,
     'frostline setup --export-image FILE on a set-up machine with this kit, or: frostline setup'),
    ('pins no runtime image', 'This kit has no runtime image pin.', None, 'frostline setup   (download from Apple instead)'),
    ('mount helper refused', 'The runtime image could not be mounted.', None, 'frostline doctor'),
    ('nothing to export', 'There is no runtime to export on this machine.', None, 'frostline setup'),
    # lab 4 L4-0189: a path with no simulator platform inside (before 'needs ')
    ('holds no iPhoneSimulator platform', "That folder isn't an Xcode with the iOS simulator platform.", None,
     'sudo bash /opt/frostline/install/install.sh --yes --xctest-platform /path/to/Xcode.app   (Xcode 26.6 or later, copied from a Mac)'),
    # lab 3 0231: before 'needs ' (disk); a wrong Xcode is not a disk problem
    ('XCTest files this kit pins', "Those aren't the XCTest files of Xcode 26.6 (17F113).",
     None, 'sudo bash /opt/frostline/install/install.sh --yes --xctest-platform PATH/TO/Xcode.app   (Xcode 26.6, copied from a Mac)'),
    ('gdmf.apple.com unreachable', "Couldn't reach Apple's asset server.",
     'Setup needs outbound HTTPS to gdmf.apple.com and updates.cdn-apple.com.', 'curl -sI https://gdmf.apple.com && frostline setup'),
    ('could not prepare pinned setup tool', "A pinned setup tool couldn't be prepared.", None,
     'frostline setup --tools-dir DIR   (for offline setup, see the tool path above)'),
    ('download failed', "The download from Apple kept failing.",
     'The connection to updates.cdn-apple.com dropped too often. Progress is kept.', 'frostline setup'),
    ('needs ', 'Not enough free disk space.', None, 'df -h {cache}   (free some space, or: frostline setup --cache-dir /bigger/disk)'),
    ('sha256', "The download didn't match Apple's published checksum.",
     'Nothing was installed. This is usually a damaged transfer.', 'frostline setup --force'),
    ('another frostline setup holds', 'Another frostline setup is already running.', None,
     'wait for it to finish (frostline setup --status)'),
    ('verification failed', "Some unpacked files didn't match Apple's manifest.",
     'Nothing was installed. The details are in the log.', 'frostline setup --force'),
    ('derive failed', "Preparing this machine's launch inputs failed.", None, 'sudo bash /opt/frostline/install/install.sh --yes   (plus --xctest-platform DIR for XCTest)'),
    ('not pinned', 'That iOS build is not one this kit knows.', None, 'frostline setup --list'),
)


def explain(msg, cache):
    for needle, what, why, nxt in ERRORS:
        if needle in msg:
            return what, why or msg, nxt.format(cache=cache)
    return 'Setup stopped: ' + msg, None, 'frostline setup -v   (then: frostline doctor)'


def state_dir():
    return Path(os.environ.get('FROSTLINE_STATE') or os.path.expanduser('~/.local/state/frostline'))


def derive_stale():
    """machine.json missing, or derived for another kit (after a kit update): derive again."""
    home = os.environ.get('FROSTLINE_HOME')
    if not home:
        return False
    try:
        m = json.loads((state_dir() / 'machine.json').read_text())
        kf = json.loads((Path(home) / 'stack/KIT-FILES.json').read_text())
        return m.get('kit_recipe_sha256') != kf.get('content_sha256')
    except (OSError, ValueError):
        return True


def refresh_base_layer_custody():
    """tooling r32: refresh the installed kit's base-layer custody record at install/derive time so the first launch after a
    kit upgrade gets a fresh custody hit instead of running base_layer_cache.py fingerprint during the launch. Safe no-op
    when not an installed kit, no runtime is recorded in machine.json, or custody is already valid and fresh."""
    home = os.environ.get('FROSTLINE_HOME')
    if not home:
        return {'skipped': 'not an installed kit'}
    launch_module = HERE.parents[1] / 'frostline/runtime/ui-runtime-inputs/base_layer.py'
    if not launch_module.is_file():
        return {'skipped': 'launch base_layer.py not found'}
    try:
        m = json.loads((state_dir() / 'machine.json').read_text())
        rb = m.get('runtime_base') or {}
        rb_path, rb_receipt = rb.get('path'), rb.get('receipt_sha256')
    except (OSError, ValueError):
        return {'skipped': 'no machine.json'}
    if not rb_path or not rb_receipt or not Path(rb_path).is_dir():
        return {'skipped': 'no sealed runtime base layer'}
    lc = launch_layer_cache(launch_module)
    if isinstance(lc, str):
        return {'skipped': lc}
    blc, cache_dir, verdict_dir, guest_roots = lc
    # If custody is already valid (matching receipt, current kit's module digests, directory identities) and fresh, do nothing.
    force_full = False
    verdicts = blc._verdicts_module()
    refused = [r for r in (verdicts.protected(p, guest_roots) for p in (rb_path, cache_dir, verdict_dir)) if r]
    if refused:
        return {'skipped': 'refused: ' + '; '.join(refused)}
    cpath = blc._custody_path(verdict_dir, rb_receipt)
    spec = importlib.util.spec_from_file_location('runtime_base_layer_refresh', launch_module)
    bl_mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(bl_mod)
    mods = blc.custody_modules(bl_mod, launch_module)   # #1255 review R6: the identity the custody writer stores
    try:
        rec = blc._load(cpath) if cpath.is_file() else None
    except (OSError, EOFError, ValueError, TypeError):
        rec = None
    if (isinstance(rec, dict) and rec.get('receipt') == rb_receipt and tuple(rec.get('modules', ())) == mods
            and rec.get('identities') == blc._custody_identities(rb_path)):
        age_s = time.time() - rec.get('established', 0)
        recheck_s = float(os.environ.get('FROSTLINE_CUSTODY_RECHECK_S', blc.CUSTODY_RECHECK_S))
        vpath = Path(cache_dir) / (str(rec.get('key', '')) + '.verify')
        if vpath.is_file() and vpath.with_suffix('.entries').is_file():
            if recheck_s > 0 and 0 <= age_s < recheck_s and not rec.get('inconclusive'):
                return {'state': 'fresh', 'age_s': round(age_s, 1)}
            # Stale or inconclusive: confirm synchronously at low priority here at install time (no detached thread).
            t0 = time.monotonic()
            fp, n = blc.fingerprint(rb_path, processes=1, nice=19, ionice_idle=True)
            if fp == rec['fingerprint']:
                blc._store(cpath, dict({k: v for k, v in rec.items() if k != 'inconclusive'}, established=time.time()))
                return {'state': 'confirmed', 'seconds': round(time.monotonic() - t0, 2), 'entries': n}
            # Full fingerprint disagreed: drop custody, record revocation, and force a full base_layer.verify below
            # (never reusing any fast seal or rotating slice, and propagating any verification failure).
            try:
                os.unlink(cpath)
            except OSError:
                pass
            try:
                blc._store(cpath.with_suffix('.revoked'), {'at': time.time(), 'expected': rec['fingerprint'], 'found': fp})
            except OSError:
                pass
            force_full = True
    _, info = blc.custody_verify(bl_mod, launch_module, rb_path, rb_receipt, cache_dir, verdict_dir, guest_roots,
                                 force_full=force_full)
    return {k: info.get(k) for k in ('cache', 'custody', 'seconds', 'custody_fingerprint_s')}


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog='frostline setup', formatter_class=argparse.RawDescriptionHelpFormatter,
        description='Get the iOS 26.5 simulator runtime from Apple, check every file, and prepare this machine to run apps.',
        epilog='examples:\n'
               '  frostline setup                 download, check and prepare (about 12 min on a 4-CPU VM)\n'
               '  frostline setup --status        what is installed\n'
               '  frostline setup --verify --deep re-check every file of the installed runtime\n'
               '  frostline setup --json          one JSON object on stdout, plain progress on stderr (CI, agents)\n'
               '  frostline setup --import-from ~/Downloads/iOS_26.5.dmg   use a runtime you already have\n'
               '  frostline setup --export /data/fl-state.zst   one file with this machine\'s prepared runtime\n'
               '  ssh a cat /data/fl-state.zst | frostline setup --import -   set up from it (no download)\n')
    ap.add_argument('--build', help=argparse.SUPPRESS)   # omitted: the descriptor default (#1255 review R5)
    ap.add_argument('--arch', help=argparse.SUPPRESS)
    ap.add_argument('--key', choices=sorted(BUILDS), help=argparse.SUPPRESS)
    ap.add_argument('--cache-dir', help='where the runtime lives (default $FROSTLINE_STATE/cache on an installed box)')
    ap.add_argument('--tools-dir', help=argparse.SUPPRESS)
    ap.add_argument('--import-from', help='an existing runtime: .simruntime, RuntimeRoot or an Xcode .dmg (no download)')
    ap.add_argument('--export', dest='export_state', metavar='FILE', help='canon4.24: write this machine\'s prepared runtime '
                    'to FILE (zstd; - for stdout) for --import on another machine')
    ap.add_argument('--import', dest='import_state', metavar='FILE', help='canon4.24: set up from a --export FILE (- for '
                    'stdin) instead of downloading; every file is checked against the pinned manifest again')
    ap.add_argument('--keep-archive', action='store_true', help=argparse.SUPPRESS)
    ap.add_argument('--keep-work', action='store_true', help=argparse.SUPPRESS)
    ap.add_argument('--force', action='store_true', help='set the runtime up again even if one is installed')
    ap.add_argument('--export-image', metavar='FILE', help='canon4.26: write this machine\'s sealed runtime as the kit-pinned '
                    'read-only squashfs image (needs squashfs-tools) for --import-image on CI hosts')
    ap.add_argument('--import-image', metavar='FILE', help='canon4.26: set up from a runtime image (- for stdin): no unpack, '
                    '8.65 GB on disk; mounted read-only; launches run without the shared cache')
    ap.add_argument('--min-free-gb', type=float, default=None, help='never leave less than this free (default 10; 1 with --import-image)')
    ap.add_argument('--jobs', type=int, help=argparse.SUPPRESS)
    ap.add_argument('--connections', type=int, default=4, help=argparse.SUPPRESS)
    ap.add_argument('--base-layer-module', help=argparse.SUPPRESS)
    ap.add_argument('--list', action='store_true', help='iOS builds this kit can set up')
    ap.add_argument('--status', action='store_true', help='what is installed or in progress')
    ap.add_argument('--verify', action='store_true', help='re-check the installed runtime (file metadata)')
    ap.add_argument('--deep', action='store_true', help='with --verify: re-hash every file (slow)')
    ap.add_argument('--fetch-tools', action='store_true', help=argparse.SUPPRESS)
    ap.add_argument('--json', action='store_true', help='print one JSON object on stdout (default when stdout is not a terminal)')
    ap.add_argument('-v', '--verbose', action='store_true', help='show every step')
    ap.add_argument('-q', '--quiet', action='store_true', help='print only the result and errors')
    ap.add_argument('-y', '--yes', action='store_true', help='never ask (setup asks nothing today; accepted for scripts)')
    ap.add_argument('--runtime-tools', action='store_true', help='lab 4 L4-0066: extract and verify the runtime\'s shared-cache '
                    'builder and order files for an existing layer (from --runtime-tools-dmg, the runtime DMG)')
    ap.add_argument('--runtime-tools-dmg', help='with --runtime-tools: the runtime DMG (its files are verified against the pinned manifest)')
    ap.add_argument('--runtime-layer', help='with --runtime-tools: the published layer (default <cache>/runtimes/<key>)')
    ap.add_argument('--no-prewarm', action='store_true', help="skip the first launch that does this machine's one-time work")
    ap.add_argument('--prewarm-app', action='append', default=[], help='canon4.12 (lab 4 L4-0060): also launch this simulator .app '
                    'once at the end of setup (its own verdicts and readahead record); repeatable')
    ap.add_argument('--prewarm-variant', default='', help='variant for the prewarm launches (the one later launches use)')
    ap.add_argument('--log', help='write the full log here (default $FROSTLINE_STATE/logs/setup-TIME.log)')
    ap.add_argument('--derive', action='store_true', help='only (re)build the launch inputs from the installed runtime')
    ap.add_argument('--refresh-custody', action='store_true', help=argparse.SUPPRESS)
    ap.add_argument('--xctest-platform', help='your Xcode (26.6 or later), copied from a Mac: Xcode.app, or its iPhoneSimulator.platform '
                    '(or that platform\'s Developer folder); only frostline test needs it')
    a = ap.parse_args(argv)
    if a.min_free_gb is None:   # canon4.26: an image import fits a 14 GB CI disk (SLIM-PROFILE)
        a.min_free_gb = 1.0 if a.import_image else 10.0
    sys.path.insert(0, str(HERE))
    import frostline_ui as U
    cache = cache_root(a.cache_dir)
    logs = state_dir() / 'logs' if os.environ.get('FROSTLINE_HOME') else cache / 'logs'
    log_path = a.log or str(logs / ('setup-%s.log' % time.strftime('%Y%m%d-%H%M%S')))
    plain_cmd = a.list or a.status or a.verify or a.deep or a.fetch_tools or a.export_state or a.export_image
    out = sys.stderr if a.export_state == '-' else None   # canon4.24: stdout carries the export itself
    try:
        ui = U.UI(json_out=True if a.json else None, verbose=a.verbose, quiet=a.quiet, log_path=None if plain_cmd else log_path, out=out)
    except OSError:
        ui = U.UI(json_out=True if a.json else None, verbose=a.verbose, quiet=a.quiet, out=out)
    try:
        if a.list:
            res = list_rows()
            ui.result(res, ['%s  iOS %s (%s) %s · %s download%s%s' % (k, v['version'], v['build'], v['arch'], _hb(v['archive_bytes']),
                                                                     '' if v['status'] == 'complete' else ' · partial: --key %s' % k,
                                                                     '' if v['available'] else ' · not in this kit')
                            for k, v in res.items()])
            return 0
        if a.status or a.verify or a.deep:
            res = status(a)
            lines = []
            for k, e in res['runtimes'].items():
                if e.get('installed'):
                    lines.append('%s iOS %s is installed  (%s files, receipt %s)' % (
                        ui.mark('ok'), BUILDS[k]['version'], '{:,}'.format(e.get('files') or 0), (e.get('receipt_sha256') or '')[:12]))
                    if e.get('verified'):
                        lines.append('  checked %s entries%s' % ('{:,}'.format(e['verified']['entries']), ', every file re-hashed' if e['verified']['deep'] else ''))
                elif e.get('in_progress_stage'):
                    lines.append('%s iOS %s: setup stopped during "%s". Run frostline setup to continue.' % (ui.mark('warn'), BUILDS[k]['version'], e['in_progress_stage']))
                else:
                    lines.append('%s iOS %s is not installed. Run: frostline setup' % (ui.mark('dot'), BUILDS[k]['version']))
            x = res.get('xctest') or {}
            if x.get('derived'):   # lab 3 v62 (L3-0342)
                lines.append('%s XCTest files of Xcode %s (%s), %s' % (ui.mark('ok'), x.get('version'), x.get('build'), x.get('form')))
            elif x.get('derived') is False:
                lines.append('%s no XCTest files (frostline test needs: sudo bash /opt/frostline/install/install.sh --yes --xctest-platform DIR)' % ui.mark('dot'))
            ui.result(res, lines)
            return 0
        if a.runtime_tools:   # lab 4 L4-0066 (canon4.12 port)
            key, row = select(a)
            layer = Path(a.runtime_layer) if a.runtime_layer else cache / 'runtimes' / key
            if not a.runtime_tools_dmg:
                raise SetupError('--runtime-tools needs --runtime-tools-dmg (a fresh setup keeps the tools itself)')
            receipt_sha = sha_file(layer / 'receipt.json')
            work = Path(tempfile.mkdtemp(prefix='.frostline-tools-', dir=str(layer.parent)))
            try:
                extracted, meta = extract_runtime_tools(row, tools(cache, a.tools_dir)['7zip'], a.runtime_tools_dmg, work, layer.parent)
                res = runtime_tools(row, extracted, meta, layer, receipt_sha)
            finally:
                force_rmtree(work)
            ui.result(res, '%s Runtime tools ready: %s' % (ui.mark('ok'), res.get('path')))
            return 0
        if a.fetch_tools:
            res = {n: str(p) for n, p in tools(cache, a.tools_dir).items()}
            ui.result(res, ['%s  %s' % (n, p) for n, p in res.items()])
            return 0
        if a.export_state:   # canon4.24
            res = export_state(a, ui)
            ui.result(res, '%s Exported to %s (%s) in %s. On the other machine: frostline setup --import FILE' % (
                ui.mark('ok'), res['export'], _hb(res.get('bytes') or 0), _ht(res['seconds'])))
            return 0
        if a.export_image:   # canon4.26
            res = export_image(a, ui)
            ui.result(res, '%s Runtime image %s (%s, sha256 %s%s) in %s. On a CI host: frostline setup --import-image FILE' % (
                ui.mark('ok' if res['pinned'] else 'warn'), res['image'], _hb(res['bytes']), res['sha256'][:12],
                '' if res['pinned'] else ', NOT the kit pin: --import-image refuses it', _ht(res['seconds'])))
            return 0
        if a.refresh_custody:
            res = refresh_base_layer_custody()
            ui.result(res, '%s Base-layer custody: %s.' % (ui.mark('ok'), res.get('state') or res.get('custody') or res.get('skipped')))
            return 0
        if a.derive:
            if select(a)[0] != DEFAULT_KEY:
                raise SetupError('the kit can derive launch inputs only for its default runtime')
            res = derive_with_progress(a, ui)
            res['views_gc'] = gc_views_after_derive(res)   # canon4.34
            res['base_layer_custody'] = refresh_base_layer_custody()
            ui.result(res, '%s Launch inputs ready.' % ui.mark('ok'))
            return 0
        key, row = select(a)
        installed = (cache / 'runtimes' / key).exists() and (cache / 'runtimes' / (key + '.setup.json')).exists()
        if not installed or a.force or a.import_state:
            require_available(row)
        if installed:
            image_layer(cache, key)   # canon4.26: an image-backed layer is mounted again (no frostline-image.service)
        if not installed and not a.import_from and not a.import_state and not a.import_image:
            ui.intro('Frostline needs Apple\'s iOS %s simulator runtime (%s). It comes straight from Apple, anonymously:\n'
                     'no Apple ID, nothing uploaded. Every file is checked against a pinned manifest.' % (row['version'], _hb(row['archive_bytes'])))
        if a.import_image:   # canon4.26: a kit-pinned runtime image (SLIM-PROFILE §1)
            prov = run_import_image(a, ui)
        elif a.import_state:   # canon4.24: a --export file from another machine
            prov = run_import(a, ui)
        elif a.import_from:
            with ui.stage('Set up the runtime (file path)'):
                prov = run_setup(a)
        else:
            try:
                prov = run_setup_stream(a, ui)
            except Fallback as e:
                ui.detail('file path: %s' % e)
                with ui.stage('Set up the runtime (file path)'):
                    prov = run_setup(a)
        res = {k: prov.get(k) for k in ('key', 'path', 'receipt_sha256', 'entries', 'files', 'symlinks', 'complete', 'total_seconds',
                                        'disk', 'source', 'pipeline', 'timings', 'already')}
        # canon4.15: lab 2's sealed-layer check (metadata walk + base_layer.verify, read-only) runs beside the derive (also
        # read-only on the layer); its stage reports when both are done
        start_lab2_check()   # canon4.23: normally already running since the publish (run_setup_stream)
        chk = LAB2_VERIFY.get('chk', {})
        partial = data_only(key)
        res['descriptor_status'] = 'partial' if partial else 'complete'
        if partial:   # #1255 review R4: the layer is data; derive, views and prewarm stay on the launch runtime
            res['derive'] = res['views_gc'] = {'skipped': 'partial runtime: data only, the launch generation is unchanged'}
        else:
            res['derive'] = derive_with_progress(a, ui) if (not prov.get('already') or a.force or derive_stale()) \
                else {'skipped': 'already derived'}
            res['views_gc'] = gc_views_after_derive(res['derive'])   # canon4.34
        if LAB2_VERIFY.get('run'):
            with ui.stage('Check the sealed runtime') as stg:
                t = LAB2_VERIFY['t0']
                LAB2_VERIFY['thread'].join()
                if chk.get('error'):
                    raise SetupError('the sealed-layer check failed: %s' % chk['error'])
                n = chk.get('n') or 0
                res['metadata_warm'] = {'entries': n, 'seconds': chk.get('warm_s'), 'verify_done_s': chk.get('verify_done_s'),
                                        'running': 'n' not in chk and not chk.get('warm_error')}
                b = LAB2_VERIFY['box']
                if b.get('error'):
                    raise SetupError('base_layer.verify refused the sealed layer: %s' % b['error'])
                res['lab2_verify'] = {'seconds': round(b['seconds'], 1), 'launch_cache': b.get('cache')}   # canon4.23
                stg.ok(('{:,} entries in {}'.format(n, _ht(time.monotonic() - t))) if n else
                       ('base layer verified in {}'.format(_ht(time.monotonic() - t))))
        else:
            res['base_layer_custody'] = refresh_base_layer_custody()
        # canon4.12 r5: an already set-up runtime is prewarmed again when the kit's core changed since the last prewarm (the
        # shared cache holds the core's own libraries: lab 4 turn 12 measured a cache refusal on the first launch of a new core)
        # canon4.34 r8: and when this kit has not been prewarmed on this box (_prewarm_kits: a new runtime receipt, a new store key)
        _, core_now, core_last = _prewarm_core()
        kit_now, kits_done = _prewarm_kits()
        res['prewarm'] = {'skipped': 'partial runtime: data only'} if partial else \
            prewarm(a, ui, prov.get('path') or str(cache / 'runtimes' / key)) if not prov.get('already') or a.force or \
            (core_now and core_now != core_last) or (kit_now and kit_now not in kits_done) else {'skipped': 'already set up'}
        if (res['prewarm'] or {}).get('skipped') == 'already set up':
            res['shared_cache'] = kick_shared_cache(prov.get('path') or str(cache / 'runtimes' / key))   # canon4.24 (lab 3 v52)
        res['seconds'] = round(ui.elapsed(), 1)
        res['log'] = ui.log_path
        shot = (res['prewarm'] or {}).get('screenshot')
        if prov.get('already'):
            human = ['%s iOS %s is set up%s' % (ui.mark('ok'), row['version'], '. Nothing to do.' if (res['prewarm'] or {'skipped': 1}).get('skipped') else ': first launch checked'),
                     '  Next: frostline app add MyApp.app     (no app handy? frostline up settings)']
        else:
            human = ['', '%s iOS %s is ready  %s' % (ui.mark('ok'), row['version'], ui.c('2', '(%s)' % U.human_time(res['seconds']))),
                     '  {:,} files from Apple, every one checked.'.format(prov.get('files') or 0)]
            if shot:
                human.append('  First screen: %s' % shot)
            human += ['', '  Next:  frostline app add MyApp.app      %s' % ui.c('2', 'install your simulator build'),
                      '         frostline up settings        %s' % ui.c('2', 'no app handy? open iOS Settings')]
        ui.result(res, human)
        return 0
    except SetupError as e:
        what, why, nxt = explain(str(e), cache)
        ui.fail(what, why, nxt)
        return 2
    except KeyboardInterrupt:
        ui.fail('Setup stopped (Ctrl-C).', 'Progress is kept.', 'frostline setup', log=False)
        return 130


if __name__ == '__main__':
    sys.exit(main())
