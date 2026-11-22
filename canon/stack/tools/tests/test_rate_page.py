"""The display.rate heartbeat page: one coherent record, never half of two, and a 30 Hz cap that expires with its publisher.

The reader's C (region flrate-page of runtime/arm-genuine-ca/genuine_ca_output.m) is compiled by the host's C compiler and fed
the bytes of pages the Python writer produced, next to the Python reference of the same rule (frostline_rate_page.Heartbeat)."""
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_rate_page as PAGE   # noqa: E402

REPO = Path(__file__).resolve().parents[4]
SOURCE = REPO / 'runtime/arm-genuine-ca/genuine_ca_output.m'
CC = shutil.which('cc') or shutil.which('gcc') or shutil.which('clang')
S = 1_000_000_000

HARNESS = r'''
#include <stdint.h>
#include <stdio.h>
#include <string.h>
%s
int main(void) {
    struct cvratebeat st; memset(&st, 0, sizeof st);
    char line[512]; static uint64_t page[512];
    while (fgets(line, sizeof line, stdin)) {
        unsigned long long now; char hex[200];
        if (sscanf(line, "%%llu %%199s", &now, hex) != 2) return 2;
        memset(page, 0, sizeof page);
        for (size_t i = 0; hex[2*i] && hex[2*i+1]; i++) { unsigned v; sscanf(hex + 2*i, "%%2x", &v); ((unsigned char *)page)[i] = (unsigned char)v; }
        printf("%%u\n", cvrate_decide(&st, (const struct cvrate *)page, now));
    }
    return 0;
}
'''


def region():
    text = SOURCE.read_text()
    begin = text.index('/* flrate-page-begin')
    end = text.index('/* flrate-page-end */')
    return text[begin:end]


class Reader:
    """the compiled C reader: one process, its memory kept across steps"""

    @classmethod
    def build(cls, tmp):
        src = Path(tmp) / 'reader.c'
        src.write_text(HARNESS % region())
        exe = Path(tmp) / 'reader'
        subprocess.run([CC, '-O1', '-Wall', '-Werror', '-o', str(exe), str(src)], check=True)
        return exe

    def __init__(self, exe):
        self.exe = exe
        self.steps = []

    def run(self, steps):
        text = ''.join('%d %s\n' % (now, buf.hex()) for now, buf in steps)
        out = subprocess.run([str(self.exe)], input=text, capture_output=True, text=True, check=True).stdout.split()
        return [int(x) for x in out]


def record(hz, beat, seq=1, reason=1, changed=0):
    return PAGE.encode(hz, reason, seq, changed or beat, beat)


@unittest.skipUnless(CC, 'no C compiler')
class HeartbeatPage(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        cls.exe = Reader.build(cls.tmp)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def both(self, steps):
        """C reader and Python reference must agree on every step"""
        c = Reader(self.exe).run(steps)
        ref, py = PAGE.Heartbeat(), []
        for now, buf in steps:
            py.append(ref.hz(buf, now))
        self.assertEqual(c, py)
        return c

    def test_a_fresh_coherent_cap_is_honoured(self):
        t = 100 * S
        self.assertEqual(self.both([(t, record(30, t - S)), (t + S, record(30, t)), (t + 2 * S, record(60, t + S))]), [30, 30, 60])

    def test_the_writers_own_pages_are_coherent(self):
        with tempfile.TemporaryDirectory() as d:
            page = PAGE.Page(d)
            seen = []
            for hz, reason, beat_only in ((30, 1, False), (30, 0, True), (60, 2, False)):
                page.write(hz, reason, beat_only=beat_only)
                seen.append(PAGE.decode((Path(d) / PAGE.PAGE_NAME).read_bytes()))
            page.close()
        self.assertEqual([r['hz'] for r in seen], [30, 30, 60])
        self.assertEqual([r['seq'] for r in seen], [2, 2, 3])
        t = time_ns = max(r['beat_ns'] for r in seen)
        self.assertEqual(self.both([(t, PAGE.encode(30, 1, 2, t, t))]), [30])

    def test_an_interrupted_write_is_never_half_believed(self):
        # the writer is interrupted after N bytes of the next record: whatever the reader sees, it is the old record or nothing new
        t = 100 * S
        old, new = record(30, t, seq=2), record(60, t + S, seq=3, reason=2)
        for cut in range(1, len(new)):
            torn = new[:cut] + old[cut:]
            if torn in (old, new):   # the bytes after the cut happen to be equal: not a torn record
                continue
            steps = [(t, old), (t + S // 10, torn), (t + S // 5, torn)]
            self.assertEqual(self.both(steps), [30, 30, 30], 'cut at byte %d' % cut)
        # the other way: 60 on the page, a 30 write interrupted; a device never gets slowed by half a record
        old, new = record(60, t, seq=2), record(30, t + S, seq=3)
        for cut in range(1, len(new)):
            torn = new[:cut] + old[cut:]
            if torn in (old, new):
                continue
            self.assertEqual(self.both([(t, old), (t + S // 10, torn)]), [60, 60], 'cut at byte %d' % cut)

    def test_a_torn_first_sight_is_sixty_and_the_next_record_takes_over(self):
        t = 100 * S
        torn = record(30, t)[:24] + bytes(24)
        self.assertEqual(self.both([(t, torn), (t, torn), (t + S // 10, record(30, t + S // 10))]), [60, 60, 30])

    def test_a_publisher_that_stopped_publishing_expires(self):
        t = 100 * S
        frozen = record(30, t)
        steps = [(t + i * S, frozen) for i in range(0, 12)]
        # beat is 10 s old at t+10 s, and has not advanced for 10 s of the reader's clock
        self.assertEqual(self.both(steps), [30] * 10 + [60, 60])

    def test_a_beat_that_looks_fresh_but_does_not_advance_expires_on_the_readers_clock(self):
        # a publisher frozen with a beat just ahead of the reader's now (a clock that restarted, a page copied forward): by the
        # host clock alone it would still look fresh at t+10 s
        t = 100 * S
        frozen = record(30, t + S * 9 // 10)
        steps = [(t + i * S, frozen) for i in range(0, 12)]
        self.assertEqual(self.both(steps), [30] * 10 + [60, 60])

    def test_a_beat_far_in_the_future_is_not_a_live_publisher(self):
        t = 100 * S
        self.assertEqual(self.both([(t, record(30, t + 5 * S)), (t, record(30, t + S - 1))]), [60, 30])

    def test_a_dead_supervisor_stale_page_is_sixty_at_first_sight(self):
        t = 100 * S
        self.assertEqual(self.both([(t, record(30, t - 11 * S))]), [60])

    def test_wrong_magic_version_or_a_short_read_is_sixty(self):
        t = 100 * S
        good = record(30, t)
        bad_magic = bytes(4) + good[4:]
        bad_version = good[:4] + struct.pack('<I', 2) + good[8:]
        self.assertEqual(self.both([(t, bad_magic), (t, bad_version), (t, bytes(48)), (t, good[:20])]), [60, 60, 60, 60])


if __name__ == '__main__':
    unittest.main()
