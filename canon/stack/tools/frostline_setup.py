#!/usr/bin/env python3
"""frostline setup: fetch, decrypt, extract, verify and seal a genuine iOS simulator RuntimeRoot on Linux.

No Apple ID, no Mac, no root. The default path is Apple's anonymous MobileAsset route:

  public index2.dvtdownloadableindex -> POST gdmf.apple.com/v2/assets (Apple root CA pinned) -> asset record
  (updates.cdn-apple.com URL, _Measurement-SHA256, ArchiveDecryptionKey)
  -> resumable ranged download (.part, If-Range, SHA-256 == pinned == _Measurement)
  -> AEA decrypt (vendored ipsw `fw aea`, key in a 0600 config file that is deleted in finally; never argv, never logs)
  -> bounded-memory AppleArchive/PBZX stream to the DMG member (archive deleted unless --keep-archive)
  -> vendored 7-Zip 23.01 extracts the RuntimeRoot subtree of the APFS volume (decrypted archive deleted first)
  -> symlinks 7-Zip refuses are restored from the pinned manifest (structured metadata, containment recorded)
  -> verification: every entry against the pinned full manifest (type, size, sha256, symlink text), SystemVersion,
     Mach-O architecture census, counts
  -> sealed as a frostline-runtime-base-layer (lab 2 P77 base_layer.py format: RuntimeRoot + inventory + receipt)
  -> atomic rename into the per-user cache; intermediates removed.

  frostline setup [--build 23F77] [--arch arm64] [--cache-dir DIR] [--keep-archive] [--min-free-gb N]
  frostline setup --import-from DIR        an Xcode/Mac-exported runtime (.simruntime, RuntimeRoot, or .dmg)
  frostline setup --status | --verify [--deep] | --list | --fetch-tools

Cache layout ($FROSTLINE_CACHE, else $XDG_CACHE_HOME/frostline, else ~/.cache/frostline):
  runtimes/<key>/{RuntimeRoot,inventory.jsonl.xz,receipt.json}   the sealed base layer (read-only)
  runtimes/<key>.setup.json                                         provenance (no key), receipt sha256, counts
  tools/<tool>/...                                                  vendored tools, sha256-verified before use
  work/<key>/                                                       resumable intermediates (removed on success)
"""
import argparse
import base64
import concurrent.futures
import contextlib
import fcntl
import hashlib
import importlib.util
import json
import lzma
import os
from pathlib import Path, PurePosixPath
import plistlib
import posixpath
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
INDEX2 = 'https://devimages-cdn.apple.com/downloads/xcode/simulators/index2.dvtdownloadableindex'
UA = 'frostline-setup/' + VERSION

# Pinned builds. Add a row per build/arch; every value below was MEASURED for 23F77 arm64 (setup spike + canon4.8).
BUILDS = {
    'ios-26.5-23F77-arm64': {
        'platform': 'iOS', 'version': '26.5', 'build': '23F77', 'arch': 'arm64',
        'dvt_identifier': 'com.apple.dmg.iPhoneSimulatorSDK26_5_arm64',
        'asset_type': 'com.apple.MobileAsset.iOSSimulatorRuntime',
        'asset_audience': '02d8e57e-dd1c-4090-aa50-b4ed2aef0062',
        'archive_bytes': 8522825728,
        'archive_sha256': 'a0872c9d79380c56f1b3a6397bd15a59d8a50534ac67727d979e56a94e8f840b',
        'dmg_member': 'AssetData/Restore/094-56039-099.dmg',
        'dmg_bytes': 8494282293,
        'volume_runtime_root': 'Library/Developer/CoreSimulator/Profiles/Runtimes/iOS 26.5.simruntime/Contents/Resources/RuntimeRoot',
        'manifest': 'manifests/ios-26.5-23F77-arm64.manifest.jsonl.xz',
        'manifest_sha256': '0bd90aa92eb39b568660ac9878b064740f8d26c52a7b67590e4e3a811880bcb9',  # decompressed bytes
        'manifest_prefix': 'Contents/Resources/RuntimeRoot/',
        'runtime_bytes': 16907322654,
        'mach_o_cpu': 0x0100000c,
    },
}
DEFAULT_KEY = 'ios-26.5-23F77-arm64'
KEY_FIELDS = ('ArchiveDecryptionKey',)


class SetupError(Exception):
    pass


def log(msg):
    print('[setup %s] %s' % (time.strftime('%H:%M:%S'), msg), file=sys.stderr, flush=True)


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
        return (Path(os.environ.get('FROSTLINE_STATE') or '/var/lib/frostline') / 'cache').resolve()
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


def tools(cache, tools_dir=None, fetch_missing=True):
    """name -> verified executable path. Looks in --tools-dir (a kit's vendored copy) then the cache; fetches pinned
    release archives when missing. Every archive and binary is checked against tools.json before use."""
    table = load_tools_table()
    plat = machine()
    out = {}
    for name, spec in table['tools'].items():
        if name == 'apple_root_ca':
            continue
        row = spec.get(plat)
        if row is None:
            raise SetupError('no pinned %s build for %s' % (name, plat))
        candidates = []
        if tools_dir:
            candidates.append(Path(tools_dir) / name / row['binary'])
        candidates.append(SETUP_DATA / 'vendor' / name / row['binary'])   # the kit's vendored copy (stack/setup/vendor)
        candidates.append(cache / 'tools' / ('%s-%s-%s' % (name, spec['version'], plat)) / row['binary'])
        found = None
        for c in candidates:
            if c.is_file() and sha_file(c) == row['binary_sha256']:
                found = c
                break
        if found is None:
            if not fetch_missing:
                raise SetupError('%s %s not vendored (run frostline setup --fetch-tools)' % (name, spec['version']))
            d = cache / 'tools' / ('%s-%s-%s' % (name, spec['version'], plat))
            d.mkdir(parents=True, exist_ok=True)
            arc = d / row['archive_name']
            log('fetching %s %s (%s)' % (name, spec['version'], row['url']))
            fetch(row['url'], arc, row['archive_sha256'])
            with tarfile.open(arc) as t:
                member = t.getmember(row['archive_member'])
                assert member.isfile()
                src = t.extractfile(member)
                tmp = d / (row['binary'] + '.tmp')
                with open(tmp, 'wb') as f:
                    shutil.copyfileobj(src, f)
            if sha_file(tmp) != row['binary_sha256']:
                tmp.unlink()
                raise SetupError('%s binary sha256 differs from pin' % name)
            os.chmod(tmp, 0o755)
            os.replace(tmp, d / row['binary'])
            arc.unlink()
            found = d / row['binary']
        out[name] = found
    out['apple_root_ca'] = apple_root(table['tools']['apple_root_ca'], cache, fetch_missing)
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

def run_capped(argv, logpath, env, cap=1 << 20, secret=None):
    """Run argv with stdout+stderr to a capped log. If the secret appears in the output it is redacted (and
    reported as such); it is never in argv or env."""
    t0 = time.monotonic()
    before = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    with tempfile.TemporaryFile() as out:
        p = subprocess.run(argv, stdout=out, stderr=subprocess.STDOUT, env=env, stdin=subprocess.DEVNULL)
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

def extract_root(sevenz, dmg, volume_dir, prefix, logpath):
    if Path(volume_dir).exists():
        force_rmtree(volume_dir)
    Path(volume_dir).mkdir(parents=True)
    code, meta = run_capped([str(sevenz), 'x', str(dmg), '-o' + str(volume_dir), '-y', '-bso0', '-bsp0', '-bse1',
                             prefix + '/*'], logpath, {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'})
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
    root = Path(volume_dir) / prefix
    if not (root / 'System/Library/CoreServices/SystemVersion.plist').is_file():
        raise SetupError('extracted volume has no RuntimeRoot')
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


def fix_7z_absolute_links(root, volume_dir):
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
                        os.symlink('/' + t[len(x):], p)
                        fixed += 1
                        break
    return fixed


def restore_links(root, manifest):
    """Create manifest symlinks that are absent on disk (7-Zip refuses links it deems dangerous)."""
    out = []
    for rel, r in sorted(manifest.items()):
        if r[0] != 'l':
            continue
        p = root / rel
        if p.is_symlink() or p.exists():
            continue
        if not p.parent.is_dir() or p.parent.is_symlink():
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


def seal(staging, row, shas, jobs, module_path=None):
    """Seal staging/{RuntimeRoot} as a base layer. The file hashes from verify_tree() are reused (same process,
    same untouched tree) so the runtime is read once; anything not in the cache is hashed normally."""
    m, src = base_layer_module(module_path)
    if m.FULL_MANIFEST != row['manifest_sha256']:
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
            changes.append({'offset': off + 8, 'old_platform': struct.unpack_from('<I', b, off + 8)[0], 'new_platform': 7})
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


def extract_runtime_tools(row, sevenz, dmg, work):
    out = Path(work) / 'tools-extract'
    if out.exists():
        force_rmtree(out)
    out.mkdir(parents=True)
    prefix = row['volume_runtime_root'].rsplit('/', 1)[0]
    code, meta = run_capped([str(sevenz), 'x', str(dmg), '-o' + str(out), '-y', '-bso0', '-bsp0', '-bse1',
                             *[prefix + '/' + n for n in RUNTIME_TOOLS]], Path(work) / 'tools-extract.log',
                            {'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8'})
    if code != 0:
        raise SetupError('runtime tools extraction failed (exit %d)' % code)
    return out / prefix, meta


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
        for n in RUNTIME_TOOLS:
            src = Path(extracted) / n
            if src.stat().st_size != pins[n]['size'] or sha_file(src) != pins[n]['sha256']:
                raise SetupError('runtime tool %s differs from the pinned manifest' % n)
            sources[n] = {'sha256': pins[n]['sha256'], 'bytes': pins[n]['size']}
        builder, changes = retarget_builder((Path(extracted) / RUNTIME_TOOLS[0]).read_bytes())
        (staging / 'update_dyld_sim_shared_cache.sim').write_bytes(builder)
        for n in RUNTIME_TOOLS[1:]:
            shutil.copyfile(Path(extracted) / n, staging / n)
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


def run_setup(a):
    """The file-based path (canon4.8..4.11): archive, decrypted AA and DMG on disk, ipsw + 7-Zip, separate verify."""
    key, row = (a.key, BUILDS[a.key]) if a.key else build_for(a.build, a.arch)
    cache = cache_root(a.cache_dir)
    min_free = int(a.min_free_gb * 1e9)
    jobs = a.jobs or max(1, min(6, os.cpu_count() or 1))
    rt = cache / 'runtimes'
    rt.mkdir(parents=True, exist_ok=True)
    with cache_lock(cache):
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
                staging.mkdir()
                need(cache, row['runtime_bytes'] * 1.1, min_free, 'import copy')
                t = time.monotonic()
                if src.suffix == '.dmg':
                    tl = tools(cache, a.tools_dir)
                    vol, meta = extract_root(tl['7zip'], src, work.dir / 'volume', row['volume_runtime_root'], work.dir / 'extract.log')
                    os.rename(vol, staging / 'RuntimeRoot')
                    force_rmtree(work.dir / 'volume')
                    timings['extract'] = meta
                else:
                    p = subprocess.run(['cp', '-a', '--reflink=auto', str(src), str(staging / 'RuntimeRoot')],
                                       stderr=subprocess.PIPE, text=True)
                    if p.returncode:
                        raise SetupError('copy failed: ' + p.stderr[-400:])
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
                    aa, meta = decrypt(tl['ipsw'], archive, aa_dir, key_box.pop('k'), work.dir, work.dir / 'decrypt.log', min(4, jobs))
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
                    staging.mkdir()
                    vol, meta = extract_root(tl['7zip'], dmg, work.dir / 'volume', row['volume_runtime_root'], work.dir / 'extract.log')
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
            # Normalise ownership-independent permissions so every entry is readable for hashing.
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
                (root / rel).mkdir(parents=True, exist_ok=True)
            prov['created_empty_dirs'] = len(empty)
            report, shas = verify_tree(root, manifest, row, jobs)
            timings['verify'] = {'seconds': report['seconds']}
            del manifest
            prov['verification'] = report
            if not report['ok']:
                atomic_write(work.dir / 'verification-failed.json', json.dumps(report, indent=1))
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
# (run_setup_legacy) is kept and used when the stream path cannot run here (no libcrypto, no LZFSE decoder, an AEA
# feature it does not implement) or with --legacy.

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
    if m.FULL_MANIFEST != row['manifest_sha256']:
        raise SetupError('base_layer.py pins a different manifest')
    staging = Path(staging).resolve()
    root = staging / m.ROOT
    os.chmod(root, 0o555)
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
        'source_full_manifest_sha256': m.FULL_MANIFEST,
        'manifest_runtime_entries': len(manifest),
        'entries': len(manifest), 'files': counts['f'], 'directories': counts['d'], 'symlinks': counts['l'],
        'bytes': total, 'complete': True,
        'inventory_sha256': hashlib.sha256(payload).hexdigest(),
        'inventory_xz_sha256': hashlib.sha256(box['xz']).hexdigest(),
        'root_mode': root.lstat().st_mode,
        'stat_digest': stat_digest,
        'checks': 'every entry is in the pinned 23F77 manifest with the same type; files match its size and sha256; '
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

    def _check():
        t0 = time.monotonic()
        try:
            chk['n'] = warm_metadata(LAB2_VERIFY['root'])
            chk['warm_s'] = round(time.monotonic() - t0, 1)
            LAB2_VERIFY['run']()   # lab 2's base_layer.verify, unchanged: receipt pin, inventory, stat digest
        except Exception as e:   # noqa: BLE001 - reported below
            chk['error'] = repr(e)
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


def run_setup_stream(a, ui):
    """frostline setup: download -> verified tree -> sealed layer -> launch inputs, with progress on `ui`."""
    key, row = (a.key, BUILDS[a.key]) if a.key else build_for(a.build, a.arch)
    cache = cache_root(a.cache_dir)
    min_free = int(a.min_free_gb * 1e9)
    jobs = a.jobs or max(2, min(8, len(os.sched_getaffinity(0)) if hasattr(os, 'sched_getaffinity') else (os.cpu_count() or 2)))
    rt = cache / 'runtimes'
    rt.mkdir(parents=True, exist_ok=True)
    with cache_lock(cache):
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
        FS, lz = (None, None) if a.legacy else stream_available(cache, a.tools_dir, ui)
        if FS is None:
            raise Fallback('stream path unavailable here')
        t_start = time.monotonic()
        sampler = DiskSampler(cache)
        work = Work(cache, key)
        st_ = work.state
        st_.setdefault('key', key)
        if st_.get('stage') not in (None, 'stream', 'extract', 'seal'):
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
        try:
            tl = tools(cache, a.tools_dir)
            prov['tools'] = {n: {'path': str(p), 'sha256': sha_file(p)} for n, p in tl.items()}
            prov['tools']['lzfse_decoder'] = {'source': FS.LZFSE_SRC['url'], 'source_sha256': FS.LZFSE_SRC['sha256']}
            mbox = {}
            mthread = threading.Thread(target=lambda: mbox.update(m=load_manifest_mtimes(row)), daemon=True)
            mthread.start()   # 5 s of xz + JSON, overlapped with the download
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
    marker = Path(os.environ.get('FROSTLINE_STATE') or '/var/lib/frostline') / 'prewarm-core.json'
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
    shots = Path(os.environ.get('FROSTLINE_STATE') or '/var/lib/frostline') / 'shots'
    shots.mkdir(parents=True, exist_ok=True)
    shot = shots / 'setup-first-launch.png'
    with ui.stage('First launch (Settings)') as stg:
        held = ((LAB2_VERIFY.get('box') or {}).get('cache') or {}).get('custody') == 'recorded'   # canon4.23
        stg.note('one-time work for this machine: %sresource view, DNS-SD build' % ('' if held else 'runtime fingerprint and custody, '))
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
        argv = cli + ['prewarm', '--shot', str(shot), '--cache', 'later', '--order', order] + sum((['--app', x] for x in apps), [])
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
            if core:   # canon4.12 r5: the shared-cache generation and the view now match this core
                try:
                    marker.write_text(json.dumps({'core_sha256': core, 'at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}) + '\n')
                except OSError:
                    pass
        elif r.get('error') == 'busy':
            stg.warn('skipped: another session is running')
        else:
            stg.warn('no first screen (%s); your apps may still work: frostline doctor' % (out['up']['message'] or 'launch failed')[:120])
    return out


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


def status(a):
    cache = cache_root(a.cache_dir)
    out = {'cache': str(cache), 'runtimes': {}}
    for key in BUILDS:
        p = cache / 'runtimes' / (key + '.setup.json')
        w = cache / 'work' / key / 'state.json'
        e = {'installed': p.exists() and (cache / 'runtimes' / key).exists()}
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
        out['runtimes'][key] = e
    return out


ERRORS = (   # SetupError text -> (what, why, next command). COPY.md has the voice; every error names the next command.
    # lab 3 0231: before 'needs ' (disk); a wrong Xcode is not a disk problem
    ('XCTest files this kit pins', "Those aren't the XCTest files of Xcode 26.6 (17F113).",
     None, 'frostline setup --derive --xctest-platform PATH/TO/Xcode.app   (Xcode 26.6, copied from a Mac)'),
    ('gdmf.apple.com unreachable', "Couldn't reach Apple's asset server.",
     'Setup needs outbound HTTPS to gdmf.apple.com and updates.cdn-apple.com.', 'curl -sI https://gdmf.apple.com && frostline setup'),
    ('download failed', "The download from Apple kept failing.",
     'The connection to updates.cdn-apple.com dropped too often. Progress is kept.', 'frostline setup'),
    ('needs ', 'Not enough free disk space.', None, 'df -h {cache}   (free some space, or: frostline setup --cache-dir /bigger/disk)'),
    ('sha256', "The download didn't match Apple's published checksum.",
     'Nothing was installed. This is usually a damaged transfer.', 'frostline setup --force'),
    ('another frostline setup holds', 'Another frostline setup is already running.', None,
     'wait for it to finish (frostline setup --status)'),
    ('verification failed', "Some unpacked files didn't match Apple's manifest.",
     'Nothing was installed. The details are in the log.', 'frostline setup --force'),
    ('derive failed', "Preparing this machine's launch inputs failed.", None, 'frostline setup --derive -v'),
    ('not pinned', 'That iOS build is not one this kit knows.', None, 'frostline setup --list'),
)


def explain(msg, cache):
    for needle, what, why, nxt in ERRORS:
        if needle in msg:
            return what, why or msg, nxt.format(cache=cache)
    return 'Setup stopped: ' + msg, None, 'frostline setup -v   (then: frostline doctor)'


def state_dir():
    return Path(os.environ.get('FROSTLINE_STATE') or '/var/lib/frostline')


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


def main(argv=None):
    ap = argparse.ArgumentParser(
        prog='frostline setup', formatter_class=argparse.RawDescriptionHelpFormatter,
        description='Get the iOS 26.5 simulator runtime from Apple, check every file, and prepare this machine to run apps.',
        epilog='examples:\n'
               '  frostline setup                 download, check and prepare (about 12 min on a 4-CPU VM)\n'
               '  frostline setup --status        what is installed\n'
               '  frostline setup --verify --deep re-check every file of the installed runtime\n'
               '  frostline setup --json          one JSON object on stdout, plain progress on stderr (CI, agents)\n'
               '  frostline setup --import-from ~/Downloads/iOS_26.5.dmg   use a runtime you already have\n')
    ap.add_argument('--build', default='23F77', help=argparse.SUPPRESS)
    ap.add_argument('--arch', default='arm64', help=argparse.SUPPRESS)
    ap.add_argument('--key', choices=sorted(BUILDS), help=argparse.SUPPRESS)
    ap.add_argument('--cache-dir', help='where the runtime lives (default $FROSTLINE_STATE/cache on an installed box)')
    ap.add_argument('--tools-dir', help=argparse.SUPPRESS)
    ap.add_argument('--import-from', help='an existing runtime: .simruntime, RuntimeRoot or an Xcode .dmg (no download)')
    ap.add_argument('--keep-archive', action='store_true', help=argparse.SUPPRESS)
    ap.add_argument('--keep-work', action='store_true', help=argparse.SUPPRESS)
    ap.add_argument('--force', action='store_true', help='set the runtime up again even if one is installed')
    ap.add_argument('--min-free-gb', type=float, default=10.0, help='never leave less than this free (default 10)')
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
    ap.add_argument('--legacy', action='store_true', help=argparse.SUPPRESS)
    ap.add_argument('--log', help='write the full log here (default $FROSTLINE_STATE/logs/setup-TIME.log)')
    ap.add_argument('--derive', action='store_true', help='only (re)build the launch inputs from the installed runtime')
    ap.add_argument('--xctest-platform', help='Xcode 26.6 iPhoneSimulator.platform/Developer copy, for frostline test')
    a = ap.parse_args(argv)
    sys.path.insert(0, str(HERE))
    import frostline_ui as U
    cache = cache_root(a.cache_dir)
    logs = state_dir() / 'logs' if os.environ.get('FROSTLINE_HOME') else cache / 'logs'
    log_path = a.log or str(logs / ('setup-%s.log' % time.strftime('%Y%m%d-%H%M%S')))
    plain_cmd = a.list or a.status or a.verify or a.deep or a.fetch_tools
    try:
        ui = U.UI(json_out=True if a.json else None, verbose=a.verbose, quiet=a.quiet, log_path=None if plain_cmd else log_path)
    except OSError:
        ui = U.UI(json_out=True if a.json else None, verbose=a.verbose, quiet=a.quiet)
    try:
        if a.list:
            res = {k: {x: v[x] for x in ('platform', 'version', 'build', 'arch', 'archive_bytes', 'archive_sha256', 'runtime_bytes')}
                   for k, v in BUILDS.items()}
            ui.result(res, ['%s  iOS %s (%s) %s · %s download' % (k, v['version'], v['build'], v['arch'], _hb(v['archive_bytes']))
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
            ui.result(res, lines)
            return 0
        if a.runtime_tools:   # lab 4 L4-0066 (canon4.12 port)
            key, row = (a.key, BUILDS[a.key]) if a.key else build_for(a.build, a.arch)
            layer = Path(a.runtime_layer) if a.runtime_layer else cache / 'runtimes' / key
            if not a.runtime_tools_dmg:
                raise SetupError('--runtime-tools needs --runtime-tools-dmg (a fresh setup keeps the tools itself)')
            receipt_sha = sha_file(layer / 'receipt.json')
            work = Path(tempfile.mkdtemp(prefix='.frostline-tools-', dir=str(layer.parent)))
            try:
                extracted, meta = extract_runtime_tools(row, tools(cache, a.tools_dir)['7zip'], a.runtime_tools_dmg, work)
                res = runtime_tools(row, extracted, meta, layer, receipt_sha)
            finally:
                force_rmtree(work)
            ui.result(res, '%s Runtime tools ready: %s' % (ui.mark('ok'), res.get('path')))
            return 0
        if a.fetch_tools:
            res = {n: str(p) for n, p in tools(cache, a.tools_dir).items()}
            ui.result(res, ['%s  %s' % (n, p) for n, p in res.items()])
            return 0
        if a.derive:
            res = derive_with_progress(a, ui)
            ui.result(res, '%s Launch inputs ready.' % ui.mark('ok'))
            return 0
        key, row = (a.key, BUILDS[a.key]) if a.key else build_for(a.build, a.arch)
        installed = (cache / 'runtimes' / key).exists() and (cache / 'runtimes' / (key + '.setup.json')).exists()
        if not installed and not a.import_from:
            ui.intro('Frostline needs Apple\'s iOS %s simulator runtime (%s). It comes straight from Apple, anonymously:\n'
                     'no Apple ID, nothing uploaded. Every file is checked against a pinned manifest.' % (row['version'], _hb(row['archive_bytes'])))
        if a.import_from or a.legacy:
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
        res['derive'] = derive_with_progress(a, ui) if (not prov.get('already') or a.force or derive_stale()) \
            else {'skipped': 'already derived'}
        if LAB2_VERIFY.get('run'):
            with ui.stage('Check the sealed runtime') as stg:
                t = LAB2_VERIFY['t0']
                LAB2_VERIFY['thread'].join()
                if chk.get('error'):
                    raise SetupError('the sealed-layer check failed: %s' % chk['error'])
                n = chk.get('n', 0)
                res['metadata_warm'] = {'entries': n, 'seconds': chk.get('warm_s')}
                b = LAB2_VERIFY['box']
                if b.get('error'):
                    raise SetupError('base_layer.verify refused the sealed layer: %s' % b['error'])
                res['lab2_verify'] = {'seconds': round(b['seconds'], 1), 'launch_cache': b.get('cache')}   # canon4.23
                stg.ok('{:,} entries in {}'.format(n, _ht(time.monotonic() - t)))
        # canon4.12 r5: an already set-up runtime is prewarmed again when the kit's core changed since the last prewarm (the
        # shared cache holds the core's own libraries: lab 4 turn 12 measured a cache refusal on the first launch of a new core)
        _, core_now, core_last = _prewarm_core()
        res['prewarm'] = prewarm(a, ui, prov.get('path') or str(cache / 'runtimes' / key)) if not prov.get('already') or a.force or \
            (core_now and core_now != core_last) else {'skipped': 'already set up'}
        res['seconds'] = round(ui.elapsed(), 1)
        res['log'] = ui.log_path
        shot = (res['prewarm'] or {}).get('screenshot')
        if prov.get('already'):
            human = ['%s iOS %s is already set up. Nothing to do.' % (ui.mark('ok'), row['version']),
                     '  Next: frostline add MyApp.app     (no app handy? frostline up settings)']
        else:
            human = ['', '%s iOS %s is ready  %s' % (ui.mark('ok'), row['version'], ui.c('2', '(%s)' % U.human_time(res['seconds']))),
                     '  {:,} files from Apple, every one checked.'.format(prov.get('files') or 0)]
            if shot:
                human.append('  First screen: %s' % shot)
            human += ['', '  Next:  frostline add MyApp.app      %s' % ui.c('2', 'install your simulator build'),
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
