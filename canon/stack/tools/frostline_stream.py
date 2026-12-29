#!/usr/bin/env python3
"""frostline_stream.py (devx DX-0001): Apple's encrypted runtime archive -> the runtime DMG in one streaming pass.

  network (parallel HTTP ranges) -> SHA-256 of the archive (the pin) -> AEA1 (HMAC-SHA256 per cluster and segment,
  AES-256-CTR) -> AppleArchive -> PBZX (LZMA blocks, parallel) -> AppleArchive member -> runtime.dmg

Nothing but the DMG touches the disk: no `archive.aar` (8.5 GB) and no decrypted AA01 file (8.5 GB). The old path wrote
both and read both back (MEASURED fresh VM: download 77.6 s + decrypt 55.1 s + unpack ~89 s, all disk-bound at the
StandardSSD's ~150 MB/s).

Trust: the archive SHA-256 must equal the pinned value (= Apple's _Measurement-SHA256); every AEA cluster header and
segment is HMAC-checked with keys derived from the anonymous ArchiveDecryptionKey before it is decrypted or parsed (the
same checks as ipsw's pure-Go decrypter, pkg/aea/decrypt.go). The key lives in memory only.

Resume: a checkpoint is written at PBZX block boundaries inside the DMG member (every ~20 s, and when it stops): the DMG length, the
ciphertext offset of the AEA cluster that holds the next block, the cluster MAC chain at that cluster and the SHA-256
midstates of the archive prefix and of the DMG prefix. A rerun re-requests the archive from that cluster, re-checks the
chain, skips to the block and continues; the final archive SHA-256 still covers every byte. Within one run, every HTTP
range is retried on its own (backoff; an expired URL is re-resolved).

Crypto comes from the system libcrypto (the one Python's ssl module already loads), through ctypes; ctypes calls and
hashlib release the GIL, so decryption, HMAC and LZMA run on all cores.
"""
import collections
import contextlib
import ctypes
import ctypes.util
import hashlib
import hmac
import json
import lzma
import os
import queue
import struct
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

UA = 'frostline-setup-stream/1'


class StreamError(Exception):
    pass


class Unsupported(StreamError):
    """The archive uses a feature the stream path does not implement: the caller falls back to the file path."""


# ------------------------------------------------------------------------------------------------------ libcrypto

def _libcrypto():
    for name in (ctypes.util.find_library('crypto'), 'libcrypto.so.3', 'libcrypto.so'):
        if not name:
            continue
        try:
            lib = ctypes.CDLL(name)
            lib.EVP_aes_256_ctr.restype = ctypes.c_void_p
            lib.EVP_CIPHER_CTX_new.restype = ctypes.c_void_p
            lib.EVP_CIPHER_CTX_free.argtypes = [ctypes.c_void_p]
            lib.EVP_DecryptInit_ex.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_char_p, ctypes.c_char_p]
            lib.EVP_DecryptUpdate.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int), ctypes.c_void_p, ctypes.c_int]
            lib.SHA256_Init.argtypes = [ctypes.c_void_p]
            lib.SHA256_Update.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t]
            lib.SHA256_Final.argtypes = [ctypes.c_char_p, ctypes.c_void_p]
            return lib
        except (OSError, AttributeError):
            continue
    return None


LIB = _libcrypto()
SHA256_CTX_BYTES = 112   # OpenSSL SHA256_CTX: h[8], Nl, Nh, data[16], num, md_len (all 32-bit)


def available():
    return LIB is not None


class Sha256:
    """SHA-256 whose midstate can be saved and restored (OpenSSL SHA256_CTX bytes), for resumable pins."""

    def __init__(self, midstate=None):
        self.ctx = ctypes.create_string_buffer(SHA256_CTX_BYTES + 16)
        if midstate:
            ctypes.memmove(self.ctx, bytes.fromhex(midstate), SHA256_CTX_BYTES)
        else:
            LIB.SHA256_Init(self.ctx)

    def update(self, data):
        LIB.SHA256_Update(self.ctx, bytes(data) if not isinstance(data, bytes) else data, len(data))

    def midstate(self):
        return self.ctx.raw[:SHA256_CTX_BYTES].hex()

    def hexdigest(self):
        tmp = ctypes.create_string_buffer(SHA256_CTX_BYTES + 16)
        ctypes.memmove(tmp, self.ctx, SHA256_CTX_BYTES)
        out = ctypes.create_string_buffer(32)
        LIB.SHA256_Final(out, tmp)
        return out.raw.hex()


def aes_ctr(data, key, iv):
    ctx = LIB.EVP_CIPHER_CTX_new()
    try:
        if LIB.EVP_DecryptInit_ex(ctx, LIB.EVP_aes_256_ctr(), None, bytes(key), bytes(iv)) != 1:
            raise StreamError('AES-CTR init failed')
        out = ctypes.create_string_buffer(len(data))
        n = ctypes.c_int(0)
        if LIB.EVP_DecryptUpdate(ctx, out, ctypes.byref(n), data, len(data)) != 1 or n.value != len(data):
            raise StreamError('AES-CTR failed')
        return out.raw
    finally:
        LIB.EVP_CIPHER_CTX_free(ctx)


# ------------------------------------------------------------------------------------------------------ LZFSE
# About 7 % of Apple's AEA segments are LZFSE-compressed (MEASURED 23F77: 568 of 8,072 segments, 595 MB of plaintext).
# Python has no LZFSE decoder, so setup builds the decoder half of Apple's open-source reference implementation
# (BSD-3-Clause) with the system gcc (install.sh already requires build-essential for the DNS-SD daemon), fetched by
# pinned URL + sha256 exactly like derive fetches mDNSResponder. Kit files carry no Apple source. If gcc or the fetch is
# missing, setup falls back to the legacy ipsw file path.
LZFSE_SRC = {'url': 'https://codeload.github.com/lzfse/lzfse/tar.gz/e634ca58b4821d9f3d560cdc6df5dec02ffc93fd',
             'sha256': 'ca98aa6644d44500e3315858daa747ce15bd06d49e3edb12a5458e5525e8ebdb', 'bytes': 50694,
             'root': 'lzfse-e634ca58b4821d9f3d560cdc6df5dec02ffc93fd', 'commit': 'e634ca58b4821d9f3d560cdc6df5dec02ffc93fd'}
LZFSE_FILES = ('lzfse.h', 'lzfse_decode.c', 'lzfse_decode_base.c', 'lzfse_fse.c', 'lzfse_fse.h', 'lzfse_internal.h',
               'lzfse_tunables.h', 'lzvn_decode_base.c', 'lzvn_decode_base.h', 'lzvn_encode_base.h', 'lzfse_encode_tables.h')


class LZFSE:
    def __init__(self, path):
        self.lib = ctypes.CDLL(str(path))
        self.lib.lzfse_decode_scratch_size.restype = ctypes.c_size_t
        self.lib.lzfse_decode_buffer.restype = ctypes.c_size_t
        self.lib.lzfse_decode_buffer.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_char_p, ctypes.c_size_t, ctypes.c_void_p]
        self.scratch_size = self.lib.lzfse_decode_scratch_size()
        self.tls = threading.local()

    def decode(self, data, size):
        if not hasattr(self.tls, 'scratch'):
            self.tls.scratch = ctypes.create_string_buffer(self.scratch_size)
            self.tls.out = ctypes.create_string_buffer(size + 1)
        if len(self.tls.out) < size + 1:
            self.tls.out = ctypes.create_string_buffer(size + 1)
        n = self.lib.lzfse_decode_buffer(self.tls.out, size + 1, data, len(data), self.tls.scratch)
        if n != size:
            raise StreamError('LZFSE segment decoded to %d bytes, expected %d' % (n, size))
        return self.tls.out.raw[:size]


def lzfse_library(tools_dir, log=lambda m: None):
    """The cached decoder library, else fetch the pinned source and build it. None when neither works."""
    import shutil, subprocess, tarfile, tempfile
    d = os.path.join(str(tools_dir), 'lzfse-' + LZFSE_SRC['commit'][:12] + '-' + os.uname().machine)
    # lab 3 0223: the kit's prebuilt decoder (kit_native_prebuilt.py) first, so setup needs no C compiler
    kit = os.path.join(os.environ.get('FROSTLINE_HOME', ''), 'prebuilt-native', os.path.basename(d))
    if os.environ.get('FROSTLINE_HOME') and os.path.isfile(os.path.join(kit, 'meta.json')):
        try:
            meta = json.load(open(os.path.join(kit, 'meta.json')))
            klib = os.path.join(kit, 'liblzfse-decode.so')
            if meta.get('source', {}).get('sha256') == LZFSE_SRC['sha256'] and \
                    hashlib.sha256(open(klib, 'rb').read()).hexdigest() == meta['sha256']:
                return LZFSE(klib)
            log('kit LZFSE decoder does not match its record; building')
        except (OSError, ValueError, KeyError) as e:
            log('kit LZFSE decoder unusable (%s); building' % e)
    lib = os.path.join(d, 'liblzfse-decode.so')
    if os.path.isfile(lib):
        try:
            return LZFSE(lib)
        except OSError:
            os.unlink(lib)
    cc = shutil.which('gcc') or shutil.which('cc')
    if not cc:
        log('no C compiler: the LZFSE decoder cannot be built')
        return None
    os.makedirs(d, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix='.build-', dir=d)
    try:
        arc = os.path.join(tmp, 'src.tgz')
        req = urllib.request.Request(LZFSE_SRC['url'], headers={'User-Agent': UA})
        with urllib.request.urlopen(req, timeout=60) as r, open(arc, 'wb') as f:
            f.write(r.read(LZFSE_SRC['bytes'] + 1))
        if hashlib.sha256(open(arc, 'rb').read()).hexdigest() != LZFSE_SRC['sha256']:
            log('LZFSE source sha256 differs from the pin')
            return None
        src = os.path.join(tmp, 'src')
        os.mkdir(src)
        with tarfile.open(arc) as t:
            for name in LZFSE_FILES:
                m = t.getmember('%s/src/%s' % (LZFSE_SRC['root'], name))
                if not m.isfile():
                    raise StreamError('unexpected LZFSE source member ' + name)
                with t.extractfile(m) as i, open(os.path.join(src, name), 'wb') as o:
                    o.write(i.read())
        out = os.path.join(tmp, 'lib.so')
        p = subprocess.run([cc, '-O2', '-shared', '-fPIC', '-o', out] + [os.path.join(src, n) for n in LZFSE_FILES if n.endswith('.c')],
                           capture_output=True, text=True, timeout=120)
        if p.returncode:
            log('LZFSE build failed: ' + p.stderr[-300:])
            return None
        os.replace(out, lib)
        return LZFSE(lib)
    except (OSError, urllib.error.URLError, KeyError, StreamError) as e:
        log('LZFSE decoder unavailable (%s)' % e)
        return None
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ------------------------------------------------------------------------------------------------------ AEA keys

def hkdf_extract(salt, ikm):
    return hmac.new(salt or b'\0' * 32, ikm, 'sha256').digest()


def hkdf_expand(prk, info, n):
    out, t, i = b'', b'', 1
    while len(out) < n:
        t = hmac.new(prk, t + info + bytes([i]), 'sha256').digest()
        out += t
        i += 1
    return out[:n]


def hkdf(ikm, salt, info, n):
    return hkdf_expand(hkdf_extract(salt, ikm), info, n)


def header_key(material):   # MAC[32] Key[32] IV[16]
    return material[:32], material[32:64], material[64:80]


def aea_hmac(key, data, salt=b''):   # ipsw getHMAC: salt || data || u64le(len(salt))
    m = hmac.new(key, digestmod='sha256')
    if salt:
        m.update(salt)
    m.update(data)
    m.update(struct.pack('<Q', len(salt)))
    return m.digest()


# ------------------------------------------------------------------------------------------------------ fetcher

class Fetcher:
    """Ordered byte stream of url[start:total] from `conns` parallel HTTP range requests of `block` bytes.
    At most conns + 2 blocks are buffered (backpressure). read(n) returns exactly n bytes (fewer only at the end)."""

    def __init__(self, url_fn, start, total, conns=4, block=32 << 20, on_bytes=None, log=None):
        self.url_fn, self.total, self.block, self.on_bytes, self.log = url_fn, total, block, on_bytes, log or (lambda m: None)
        self.url = url_fn()
        self.url_lock = threading.Lock()
        self.next_issue = start
        self.next_take = start
        self.done = {}
        self.cv = threading.Condition()
        self.error = None
        self.stop = False
        self.window = conns + 2
        self.buf = memoryview(b'')
        self.pos = start
        self.received = 0
        self.attempts = 0
        self.threads = [threading.Thread(target=self._worker, daemon=True) for _ in range(conns)]
        for t in self.threads:
            t.start()

    def _get(self, lo, hi):
        delay = 1.0
        for attempt in range(12):
            with self.url_lock:
                url = self.url
            got = bytearray()
            try:
                req = urllib.request.Request(url, headers={'User-Agent': UA, 'Accept-Encoding': 'identity',
                                                           'Range': 'bytes=%d-%d' % (lo + len(got), hi - 1)})
                with urllib.request.urlopen(req, timeout=60) as r:
                    cr = r.headers.get('Content-Range', '')
                    if r.status != 206 or not cr.startswith('bytes %d-%d/' % (lo, hi - 1)) or not cr.endswith('/%d' % self.total):
                        raise StreamError('unexpected range answer %s %r for %d-%d' % (r.status, cr, lo, hi - 1))
                    while len(got) < hi - lo:
                        b = r.read(min(1 << 20, hi - lo - len(got)))
                        if not b:
                            raise OSError('short read')
                        got += b
                        if self.on_bytes:
                            self.on_bytes(len(b))
                        if self.stop:
                            return None
                return bytes(got)
            except urllib.error.HTTPError as e:
                self.attempts += 1
                if e.code in (403, 404, 410):
                    self.log('HTTP %d: re-resolving the archive URL' % e.code)
                    with self.url_lock:
                        self.url = self.url_fn()
                elif e.code == 416:
                    raise StreamError('server refused range %d-%d' % (lo, hi - 1))
            except (urllib.error.URLError, OSError, TimeoutError, StreamError) as e:
                self.attempts += 1
                self.log('range %.2f GB retry %d (%s)' % (lo / 1e9, attempt + 1, type(e).__name__))
            if self.stop:
                return None
            time.sleep(delay)
            delay = min(30.0, delay * 2)
        raise StreamError('download failed: the range at %.2f GB failed 12 times' % (lo / 1e9))

    def _worker(self):
        try:
            while True:
                with self.cv:
                    while not self.stop and self.next_issue < self.total and self.next_issue >= self.next_take + self.window * self.block:
                        self.cv.wait(0.5)
                    if self.stop or self.next_issue >= self.total:
                        return
                    lo = self.next_issue
                    hi = min(self.total, lo + self.block)
                    self.next_issue = hi
                data = self._get(lo, hi)
                if data is None:
                    return
                with self.cv:
                    self.done[lo] = data
                    self.cv.notify_all()
        except BaseException as e:   # surfaced to the reader
            with self.cv:
                self.error = e
                self.cv.notify_all()

    def _next_block(self):
        with self.cv:
            while self.next_take not in self.done:
                if self.error:
                    raise self.error if isinstance(self.error, StreamError) else StreamError(repr(self.error))
                if self.next_take >= self.total:
                    return None
                self.cv.wait(0.5)
            data = self.done.pop(self.next_take)
            self.next_take += len(data)
            self.cv.notify_all()
            return data

    def read(self, n):
        parts = []
        need = n
        while need:
            if not len(self.buf):
                b = self._next_block()
                if b is None:
                    break
                self.buf = memoryview(b)
            take = self.buf[:need]
            parts.append(take)
            self.buf = self.buf[len(take):]
            need -= len(take)
        out = b''.join(parts)
        self.pos += len(out)
        return out

    def close(self):
        with self.cv:
            self.stop = True
            self.cv.notify_all()


class HashingReader:
    """Reads from a Fetcher, hashes exactly what is consumed (in order), tracks the absolute offset."""

    def __init__(self, src, sha, offset):
        self.src, self.sha, self.offset = src, sha, offset

    def read(self, n):
        b = self.src.read(n)
        if len(b) != n:
            raise StreamError('archive truncated at %d' % (self.offset + len(b)))
        self.sha.update(b)
        self.offset += n
        return b


# ------------------------------------------------------------------------------------------------------ AEA stream

class AEA:
    """AEA1 profile 1 (symmetric) reader: yields plaintext segments in order, decrypting and HMAC-checking them on a
    thread pool. Tracks, per cluster, what a resume needs."""
    PROLOGUE_FIXED = 12

    def __init__(self, reader, key, pool, jobs, prologue=None, resume=None, lzfse=None):
        self.r, self.pool, self.jobs, self.lzfse = reader, pool, jobs, lzfse
        if resume:
            pro = bytes.fromhex(prologue)
        else:
            head = reader.read(12)
            magic, prof, alen = struct.unpack('<4sII', head)
            if magic != b'AEA1':
                raise StreamError('not an AEA1 archive')
            pro = head + reader.read(alen + 32 + 32 + 48 + 32)
        magic, prof, alen = struct.unpack('<4sII', pro[:12])
        if prof & 0xffffff != 1:
            raise StreamError('AEA profile %d (expected 1, symmetric)' % (prof & 0xffffff))
        self.prologue = pro.hex()
        auth = pro[12:12 + alen]
        o = 12 + alen
        salt = pro[o:o + 32]
        enc_hmac, enc_data, cmac0 = pro[o + 32:o + 64], pro[o + 64:o + 112], pro[o + 112:o + 144]
        self.main_key = hkdf(key, salt, b'AEA_AMK' + struct.pack('<I', prof), len(key))
        mac_k, k, iv = header_key(hkdf(self.main_key, b'', b'AEA_RHEK', 80))
        m = hmac.new(mac_k, cmac0 + auth + enc_data + struct.pack('<Q', 32 + alen), 'sha256').digest()
        if not hmac.compare_digest(m, enc_hmac):
            raise StreamError('AEA root header HMAC differs (wrong key or damaged archive)')
        root = aes_ctr(enc_data, k, iv)
        self.file_size, self.enc_size, self.seg_size, self.spc = struct.unpack('<QQII', root[:24])
        self.compression, self.checksum = chr(root[24]), root[25]
        if self.checksum not in (0, 1, 2):
            raise StreamError('AEA checksum type %d not supported by the stream path' % self.checksum)
        self.csum_bytes = {0: 0, 1: 8, 2: 32}[self.checksum]
        if resume:
            self.cluster, self.cmac, self.plain = resume['cluster'], bytes.fromhex(resume['cmac']), resume['plain']
        else:
            self.cluster, self.cmac, self.plain = 0, cmac0, 0
        self.clusters = collections.deque(maxlen=64)   # (cluster, cipher offset, plain offset, cmac hex, sha midstate)

    def segments(self):
        entry = 8 + self.csum_bytes
        hsize = entry * self.spc
        out_q = collections.deque()
        while self.plain < self.file_size:
            self.clusters.append({'cluster': self.cluster, 'cipher': self.r.offset, 'plain': self.plain,
                                  'cmac': self.cmac.hex(), 'sha': self.r.sha.midstate()})
            ck = hkdf(self.main_key, None, b'AEA_CK' + struct.pack('<I', self.cluster), 32)
            mac_k, k, iv = header_key(hkdf(ck, None, b'AEA_CHEK', 80))
            hdr = self.r.read(hsize + 32 + 32 * self.spc)
            headers, macs = hdr[:hsize], hdr[hsize:]
            if not hmac.compare_digest(aea_hmac(mac_k, headers, macs), self.cmac):
                raise StreamError('AEA cluster %d header HMAC differs' % self.cluster)
            self.cmac = macs[:32]
            headers = aes_ctr(headers, k, iv)
            prk = hkdf_extract(None, ck)
            for i in range(self.spc):
                dsize, csize = struct.unpack_from('<II', headers, i * entry)
                expected = min(self.seg_size, self.file_size - self.plain)
                if dsize != expected:
                    raise StreamError('AEA segment %d/%d size %d, expected %d' % (self.cluster, i, dsize, expected))
                if expected == 0:
                    continue
                if not 0 < csize <= self.seg_size:
                    raise StreamError('AEA segment %d/%d compressed size %d' % (self.cluster, i, csize))
                data = self.r.read(csize)
                smac = macs[32 + 32 * i:64 + 32 * i]
                csum = headers[i * entry + 8:(i + 1) * entry]
                out_q.append(self.pool.submit(self._segment, prk, i, data, smac, dsize, csum))
                self.plain += expected
                while len(out_q) > 2 * self.jobs:
                    yield out_q.popleft().result()
            self.cluster += 1
        while out_q:
            yield out_q.popleft().result()
        # padding: whatever follows must authenticate under the padding key against the final chain value
        pad_len = self.enc_size - self.r.offset
        if pad_len < 0:
            raise StreamError('AEA archive longer than its root header says')
        had_padding = pad_len > 0
        mac_k, _, _ = header_key(hkdf(self.main_key, None, b'AEA_PAK', 80))
        m = hmac.new(mac_k, digestmod='sha256')
        while pad_len:
            b = self.r.read(min(pad_len, 1 << 20))
            m.update(b)
            pad_len -= len(b)
        if had_padding and not hmac.compare_digest(m.digest(), self.cmac):   # as ipsw verifyPadding: no padding, no check
            raise StreamError('AEA padding HMAC differs')

    def _segment(self, prk, i, data, smac, dsize, csum):
        mac_k, k, iv = header_key(hkdf_expand(prk, b'AEA_SK' + struct.pack('<I', i), 80))
        if not hmac.compare_digest(aea_hmac(mac_k, data), smac):
            raise StreamError('AEA segment %d HMAC differs' % i)
        plain = aes_ctr(data, k, iv)
        if len(plain) != dsize:
            if self.compression == 'e' and self.lzfse:
                plain = self.lzfse.decode(plain, dsize)
            elif self.compression == 'z':
                import zlib
                plain = zlib.decompress(plain)
            else:
                raise Unsupported('AEA segment %d is %r-compressed and no decoder is available' % (i, self.compression))
            if len(plain) != dsize:
                raise StreamError('AEA segment %d decompressed to %d bytes' % (i, len(plain)))
        if self.checksum == 2 and hashlib.sha256(plain).digest() != csum:
            raise StreamError('AEA segment %d SHA-256 checksum differs' % i)
        # checksum 1 (MurmurHash64) is not recomputed: the segment HMAC already authenticates these bytes
        return plain


class Plain:
    """read(n) over AEA plaintext segments; tracks the absolute plaintext offset."""

    def __init__(self, segs, offset):
        self.it, self.buf, self.offset = segs, memoryview(b''), offset

    def read(self, n):
        parts, need = [], n
        while need:
            if not len(self.buf):
                try:
                    self.buf = memoryview(next(self.it))
                except StopIteration:
                    break
            take = self.buf[:need]
            parts.append(take)
            self.buf = self.buf[len(take):]
            need -= len(take)
        out = b''.join(parts)
        self.offset += len(out)
        return out

    def exact(self, n):
        b = self.read(n)
        if len(b) != n:
            raise StreamError('AppleArchive truncated')
        return b

    def skip_to(self, off):
        while self.offset < off:
            self.exact(min(off - self.offset, 1 << 22))

    def drain(self):
        for _ in self.it:
            pass


# ------------------------------------------------------------------------------------------------------ AppleArchive

AA_SIZES = {'1': 1, '2': 2, '4': 4, '8': 8, 'A': 2, 'B': 4, 'C': 8, 'S': 8, 'T': 12, 'F': 4}


def aa_fields(h):
    out, i = {}, 0
    while i < len(h):
        key, typ = h[i:i + 3].decode('ascii'), chr(h[i + 3])
        i += 4
        if typ == 'P':
            n = int.from_bytes(h[i:i + 2], 'little')
            i += 2
        else:
            n = AA_SIZES.get(typ)
        if n is None or i + n > len(h):
            raise StreamError('unsupported or truncated AppleArchive field %r' % key)
        val = h[i:i + n]
        i += n
        out[key] = val.decode() if typ == 'P' else int.from_bytes(val, 'little')
    return out


def aa_header(read):
    b = read(6)
    if not b:
        return None
    if len(b) != 6 or b[:4] != b'AA01':
        raise StreamError('expected an AA01 header')
    rest = read(int.from_bytes(b[4:], 'little') - 6)
    return aa_fields(rest)


class Inner:
    """read(n) over decompressed PBZX blocks (in order) + the plaintext offset where the next block header begins."""

    def __init__(self, blocks):
        self.it, self.buf = blocks, memoryview(b'')
        self.block_end = None     # (next block header plaintext offset) once the current buffer is the last of a block

    def read(self, n):
        parts, need = [], n
        while need:
            if not len(self.buf):
                try:
                    data, self.block_end = next(self.it)
                except StopIteration:
                    break
                self.buf = memoryview(data)
            take = self.buf[:need]
            parts.append(take)
            self.buf = self.buf[len(take):]
            need -= len(take)
        return b''.join(parts)

    def read_some(self, n):
        """Up to n bytes, never past the end of the current block (so writers can checkpoint at block ends)."""
        if not len(self.buf):
            try:
                data, self.block_end = next(self.it)
            except StopIteration:
                return b''
            self.buf = memoryview(data)
        take = self.buf[:n]
        self.buf = self.buf[len(take):]
        return take

    def at_block_boundary(self):
        return not len(self.buf)


def pbzx_blocks(src, end, pool, jobs):
    """(decompressed block, plaintext offset of the next block header) in order; <= 2*jobs blocks in flight."""
    pending = collections.deque()

    def dec(size, packed, data):
        out = data if size == packed else lzma.decompress(data)
        if len(out) != size:
            raise StreamError('invalid PBZX block size')
        return out

    while src.offset < end or pending:
        while src.offset < end and len(pending) < 2 * jobs:
            size, packed = struct.unpack('>QQ', src.exact(16))
            if max(size, packed) > 64 << 20:
                raise StreamError('oversize PBZX block')
            data = src.exact(packed)
            pending.append((pool.submit(dec, size, packed, data), src.offset))
        f, nxt = pending.popleft()
        yield f.result(), nxt
    if src.offset != end:
        raise StreamError('invalid PBZX framing')


# ------------------------------------------------------------------------------------------------------ driver

def stream_to_dmg(url_fn, key_fn, row, dmg_path, state, save_state, jobs, conns=4, progress=None, log=None, lzfse=None,
                  sink=None):
    """Stream the pinned archive into dmg_path. `state` (a dict persisted by save_state) carries the resume checkpoint.
    Returns stats. progress(done_bytes, total_bytes) is called as archive bytes arrive.

    canon4.26 goal 4: with `sink` (frostline_apfs.ApfsSink) the DMG member's bytes go to sink.feed instead of a file:
    no DMG on disk, no resume checkpoint (a rerun starts over). After the archive SHA-256 matches its pin, sink.finish()
    completes the tree; its report is stats['apfs']. Sink errors (frostline_apfs.LayoutError) propagate unchanged."""
    log = log or (lambda m: None)
    total = row['archive_bytes']
    member = row['dmg_member']
    ck = None if sink is not None else state.get('stream')
    resume = ck if ck and ck.get('archive_sha256_pin') == row['archive_sha256'] and os.path.exists(dmg_path + '.part') \
        and os.path.getsize(dmg_path + '.part') >= ck['dmg_offset'] and 'after' in ck else None   # 'after': since 12-29, see write_member
    t0 = time.monotonic()
    received = [0]
    lock = threading.Lock()

    def on_bytes(n):
        with lock:
            received[0] += n
        if progress:
            progress((resume['cipher'] if resume else 0) + received[0], total)

    start = resume['cipher'] if resume else 0
    sha = Sha256(resume['sha'] if resume else None)
    dsha = Sha256(resume['dmg_sha'] if resume else None)
    key = key_fn()   # also resolves a fresh URL (anonymous gdmf query); the key stays in memory
    fetch = Fetcher(url_fn, start, total, conns=conns, on_bytes=on_bytes, log=log)
    pool = ThreadPoolExecutor(jobs)
    fd = os.open(dmg_path + '.part', os.O_WRONLY | os.O_CREAT, 0o600) if sink is None else None
    stats = {'resumed_from': start, 'conns': conns, 'jobs': jobs, 'dmg_on_disk': sink is None}
    finished, here = False, None   # HERE: where a rerun can go on, as of the last whole block

    def checkpoint() -> None:
        if here:
            os.fsync(fd)
            state['stream'] = here
            save_state()

    try:
        if resume:
            os.ftruncate(fd, resume['dmg_offset'])
            log('resuming at %.2f GB of the archive (%.2f GB of the DMG on disk)' % (start / 1e9, resume['dmg_offset'] / 1e9))
        if fd is not None:
            os.lseek(fd, resume['dmg_offset'] if resume else 0, os.SEEK_SET)
        reader = HashingReader(fetch, sha, start)
        aea = AEA(reader, key, pool, jobs, lzfse=lzfse, prologue=resume and resume['prologue'],
                  resume=resume and {'cluster': resume['cluster'], 'cmac': resume['cmac'], 'plain': resume['plain']})
        del key
        plain = Plain(aea.segments(), resume['plain'] if resume else 0)
        found = bool(resume)
        dmg_written = resume['dmg_offset'] if resume else 0
        last_ck = time.monotonic()

        def mark(next_block: int, pbzx_end: int, remaining: int, after: int) -> None:
            # The cluster that holds next_block (plaintext offset): resume re-reads from its header.
            nonlocal here
            c = None
            for x in aea.clusters:
                if x['plain'] <= next_block:
                    c = x
            if c is not None:
                here = dict(c, archive_sha256_pin=row['archive_sha256'], prologue=aea.prologue, next_block=next_block,
                            pbzx_end=pbzx_end, remaining=remaining, after=after, dmg_offset=dmg_written, dmg_sha=dsha.midstate())

        def write_member(inner, remaining, pbzx_end, after):
            # AFTER: the bytes of error correction that follow the member (17 MB in Apple's archives). A checkpoint keeps the number: a resume that
            # did not step over them read them as the next entry ("expected an AA01 header"), at the very end and each time again
            nonlocal dmg_written, last_ck
            while remaining:
                b = inner.read_some(min(remaining, 8 << 20))
                if not len(b):
                    raise StreamError('AppleArchive member truncated')
                if sink is not None:
                    sink.feed(b)
                else:
                    os.write(fd, b)
                dsha.update(b)
                dmg_written += len(b)
                remaining -= len(b)
                if sink is None and inner.at_block_boundary() and inner.block_end is not None and remaining:
                    mark(inner.block_end, pbzx_end, remaining, after)
                    if time.monotonic() - last_ck > 20:
                        checkpoint()
                        last_ck = time.monotonic()
            inner.read(after)

        def outer_loop(first=None):
            nonlocal found
            while True:
                h = first if first is not None else aa_header(plain.read)
                first = None
                if h is None:
                    return
                if h.get('YOP') != ord('E'):
                    plain.skip_to(plain.offset + h.get('DAT', 0))
                    continue
                end = plain.offset + h['DAT']
                if plain.exact(4) != b'pbzx':
                    raise StreamError('expected a PBZX stream')
                plain.exact(8)
                inner_entries(Inner(pbzx_blocks(plain, end, pool, jobs)), end)

        def inner_entries(inner, end, in_member=None):
            nonlocal found
            if resume and in_member is not None:
                write_member(inner, in_member, end, resume['after'])
            while True:
                e = aa_header(inner.read)
                if e is None:
                    break
                if e.get('TYP') != ord('F'):
                    raise StreamError('unexpected non-file AppleArchive entry')
                p = e['PAT']
                if p.startswith('/') or '..' in p.split('/'):
                    raise StreamError('unsafe AppleArchive path')
                n = e.get('DAT', 0)
                if p == member:
                    found = True
                    write_member(inner, n, end, e.get('YEC', 0))
                else:
                    while n:
                        n -= len(inner.read(min(n, 4 << 20)))
                    inner.read(e.get('YEC', 0))
            while inner.read(1 << 22):
                pass

        if resume:
            plain.skip_to(resume['next_block'])
            inner = Inner(pbzx_blocks(plain, resume['pbzx_end'], pool, jobs))
            inner_entries(inner, resume['pbzx_end'], in_member=resume['remaining'])
            outer_loop()
        else:
            outer_loop()
        plain.drain()
        if reader.offset != total:
            raise StreamError('archive length %d, pinned %d' % (reader.offset, total))
        digest = sha.hexdigest()
        if digest != row['archive_sha256']:   # nothing of it is kept: a resume would only meet the same bytes again
            if sink is None:
                os.unlink(dmg_path + '.part')
            state.pop('stream', None)
            save_state()
            raise StreamError('archive sha256 %s differs from the pin %s (partial removed)' % (digest, row['archive_sha256']))
        if not found:
            raise StreamError('DMG member %s not in the archive' % member)
        if dmg_written != row['dmg_bytes']:
            raise StreamError('DMG is %d bytes, pinned %d' % (dmg_written, row['dmg_bytes']))
        if sink is not None:
            t_fin = time.monotonic()
            stats['apfs'] = sink.finish(dmg_sha256=dsha.hexdigest())
            stats['apfs_finish_seconds'] = round(time.monotonic() - t_fin, 2)
            finished = True
        else:
            os.fsync(fd)
    except BaseException as e:
        if not isinstance(e, StreamError) or str(e).startswith('download failed'):   # the network, or a stop by hand: all that came is kept
            with contextlib.suppress(OSError):
                checkpoint()
        elif resume and state.pop('stream', None):   # what is on the disk does not go on: a rerun would only end here again
            save_state()
            raise StreamError(f'{e}; what was kept of the download does not go on from there, so the next one begins anew') from e
        raise
    finally:
        fetch.close()
        if fd is not None:
            os.close(fd)
        if sink is not None and not finished:
            sink.abort()
        pool.shutdown(wait=False, cancel_futures=True)
    if sink is None:
        os.replace(dmg_path + '.part', dmg_path)
    state.pop('stream', None)
    state['archive_sha256'] = digest
    state['dmg_sha256'] = dsha.hexdigest()
    save_state()
    secs = time.monotonic() - t0
    stats.update(seconds=round(secs, 2), bytes_transferred=total - start, mb_per_s=round((total - start) / max(secs, 1e-6) / 1e6, 1),
                 archive_sha256=digest, dmg_sha256=state['dmg_sha256'], http_retries=fetch.attempts)
    return stats
