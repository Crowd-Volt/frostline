"""frostline_rate_page.py: the display.rate heartbeat page, the contract between a device's supervisor (writer) and DisplayHost
(reader, runtime/arm-genuine-ca/genuine_ca_output.m, region flrate-page).

One 4 KiB file, FRAMES/display.rate, created by the supervisor (never a file the guest put there) and mapped read-only by
DisplayHost. Little endian, 48 bytes used:
    u32 magic 'FLRT', u32 version 1, u32 cap_hz (60 or 30), u32 reason, u64 seq, u64 changed_ns, u64 beat_ns, u64 check
beat_ns is the host CLOCK_MONOTONIC of the supervisor's last window. check is a hash of the first five 64-bit words.

Why a check word. The writer is Python: one mmap slice store is a memcpy, not one atomic store, and nothing orders it for a
reader on another core, so a reader can see half of one record and half of the next (MEASURED, lane active-density r3: a
one-tick 30 -> 60 -> 30 flip at idle with a fresh beat). The writer therefore stores the WHOLE record with its check in one
store and the reader accepts a record only when its check matches the words it read: a torn or interrupted record is
ignored (the reader keeps the last coherent one), never half-believed.

Expiry. A 30 Hz cap is honoured only while its publisher is alive. The reader treats it as 60 Hz when (a) the last coherent
record's beat is more than 10 s old on the host clock (or more than 1 s in its future), or (b) the beat has not advanced for 10 s
of the reader's own clock. A supervisor that dies, or is killed in the middle of a write, never leaves a device slowed down.
(10 s: 2 s was missed by supervisors on 8 saturated devices.)"""
import mmap
import os
import stat
import struct
import time
from pathlib import Path

PAGE_NAME = 'display.rate'
MAGIC = int.from_bytes(b'FLRT', 'little')
VERSION = 1
FMT = '<IIIIQQQ'          # the fields the controller reads; the record on the page is FMT + one u64 check
RECORD = '<IIIIQQQQ'
RECORD_SIZE = struct.calcsize(RECORD)   # 48
SIZE = 4096
FAST, SLOW = 60, 30
EXPIRY_NS = 10_000_000_000
FUTURE_NS = 1_000_000_000
M64 = (1 << 64) - 1


def check_of(words):
    """the page's check word over the five 64-bit words that precede it (the same function as cvrate_check in the reader)"""
    h = 0xcbf29ce484222325
    for w in words:
        h ^= w
        h = (h * 0x9e3779b97f4a7c15) & M64
        h ^= h >> 29
    return h


def encode(hz, reason, seq, changed_ns, beat_ns):
    head = struct.pack('<IIIIQQQ', MAGIC, VERSION, hz, reason, seq, changed_ns, beat_ns)
    return head + struct.pack('<Q', check_of(struct.unpack('<5Q', head[:40])))


def decode(buf):
    """one coherent record of a page's bytes as a dict, or None (short, torn, interrupted, wrong magic or version)"""
    if len(buf) < RECORD_SIZE:
        return None
    magic, version, hz, reason, seq, changed, beat, check = struct.unpack_from(RECORD, buf, 0)
    if check != check_of(struct.unpack_from('<5Q', buf, 0)) or magic != MAGIC or version != VERSION:
        return None
    return {'hz': hz, 'reason': reason, 'seq': seq, 'changed_ns': changed, 'beat_ns': beat}


class Heartbeat:
    """the reader's rule in Python (the reference the C reader is tested against): feed it each read of the page, get 30 or 60.
    A record that does not decode leaves the last coherent one in force; nothing coherent yet is 60."""

    def __init__(self):
        self.last, self.seen_ns = None, 0

    def hz(self, buf, now_ns):
        rec = decode(buf)
        if rec is not None:
            if self.last is None or rec['beat_ns'] != self.last['beat_ns']:
                self.seen_ns = now_ns
            self.last = rec
        rec = self.last
        if rec is None or rec['hz'] != SLOW or rec['beat_ns'] == 0:
            return FAST
        beat = rec['beat_ns']
        if (beat - now_ns >= FUTURE_NS) if beat > now_ns else (now_ns - beat >= EXPIRY_NS):
            return FAST
        if now_ns - self.seen_ns >= EXPIRY_NS:
            return FAST
        return SLOW


class Page:
    """the supervisor's side of FRAMES/display.rate: created here (never a file the guest put there), written only here"""

    def __init__(self, frames):
        self.path = Path(frames) / PAGE_NAME
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC, 0o644)
        try:
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_nlink != 1:
                raise OSError('display.rate is not a plain file of this account')
            os.ftruncate(fd, SIZE)
            self.m = mmap.mmap(fd, SIZE, mmap.MAP_SHARED, mmap.PROT_READ | mmap.PROT_WRITE)
        finally:
            os.close(fd)
        self.seq = 0
        self.hz, self.reason, self.changed_ns = FAST, 0, 0
        self.write(FAST, 0)

    def store(self, record):
        """one store of the whole record (a hook for the tests to interrupt it)"""
        self.m[0:RECORD_SIZE] = record

    def write(self, hz, reason, beat_only=False):
        now = time.clock_gettime_ns(time.CLOCK_MONOTONIC)
        if not beat_only:
            self.seq += 1
            self.hz, self.reason, self.changed_ns = hz, reason, now
        self.store(encode(self.hz, self.reason, self.seq, self.changed_ns, now))

    def close(self):
        try:
            self.write(FAST, 4)
            self.m.close()
        except (OSError, ValueError):
            pass
