"""lab 3 v153 (review of #916, findings 1, 2 and 11): the device's own clock reader against the real writer, racing.

The core's fl_time_page.h (taken unchanged from the D251 series patch, the one header libsystem_kernel and darlingserver
compile) is built into a small C reader. 4 threads read the host clock, then the page, then map, exactly as clock_gettime.c
does, while run.py's TimePage switches the scale every millisecond. Asserted, for MONOTONIC: no thread ever reads a value
below its previous one, and no reading is below the highest value any thread had published before that reading began. A
second phase pauses the writer inside a switch, at each of its two points: readers neither spin nor step back (after the
cap they keep running; before it they sleep). REALTIME is checked for backward steps too (no wall step is requested).
Host-only; needs a C compiler. Run: python3 -m unittest canon/stack/runner/tests/test_time_page_race.py"""
import ctypes
import json
import platform
import os
import stat
import fcntl
import re
import shutil
import struct
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
RUN = (REPO / 'runtime/demoapp-launch/run.py').read_text()
SERIES = sorted((REPO / 'canon/darling/series').glob('*-D251-*.patch'))
HEADER_NAME = 'emulation/include/linux_premigration/ext/fl_time_page.h'

READER = r'''
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <fcntl.h>
#include <time.h>
#include <unistd.h>
#include <sched.h>
#define FL_TS_PAUSE(tries) do { if ((tries) < 64) sched_yield(); else { long ns = 10000L << ((tries) - 64 < 10 ? (tries) - 64 : 10); struct timespec fl_ps = { 0, ns }; nanosleep(&fl_ps, 0); } } while (0)
#if defined(__aarch64__)
#define FL_TS_CLOCK_FENCE() __asm__ __volatile__("isb" ::: "memory")
#else
#define FL_TS_CLOCK_FENCE() __asm__ __volatile__("lfence" ::: "memory")
#endif
#include "fl_time_page.h"
static const struct fl_ts_page2 *pg;
static long long last_mono, last_real;
static _Atomic long long g_max;
static _Atomic int stop;
struct res { long long reads, back_self, back_cross, back_real, max_back_ns; };
static long long now(int clk) { struct timespec t; clock_gettime(clk, &t); return (long long)t.tv_sec * 1000000000LL + t.tv_nsec; }
static void *run(void *arg) {
    struct res *r = arg; long long prev = 0, prev_real = 0;
    while (!atomic_load(&stop)) {
        long long g = atomic_load(&g_max);
        long long tm = now(CLOCK_MONOTONIC), tr = now(CLOCK_REALTIME);
        struct fl_ts_seg2 s; fl_ts_page_read(pg, &s);
        long long v = fl_ts_page_value(&s, 0, tm, &last_mono);
        long long vr = fl_ts_page_value(&s, 1, tr, &last_real);
        r->reads++;
        if (prev && v < prev) { r->back_self++; if (prev - v > r->max_back_ns) r->max_back_ns = prev - v; }
        if (v < g) { r->back_cross++; if (g - v > r->max_back_ns) r->max_back_ns = g - v; }
        if (prev_real && vr < prev_real) r->back_real++;
        prev = v; prev_real = vr;
        long long cur = atomic_load(&g_max); while (v > cur && !atomic_compare_exchange_weak(&g_max, &cur, v)) {}
    }
    return NULL;
}
int main(int argc, char **argv) {
    int fd = open(argv[1], O_RDONLY); pg = mmap(0, 4096, PROT_READ, MAP_SHARED, fd, 0); close(fd);
    double secs = atof(argv[2]); struct res r[4] = {0}; pthread_t t[4];
    for (int i = 0; i < 4; i++) pthread_create(&t[i], NULL, run, &r[i]);
    usleep((useconds_t)(secs * 1e6)); atomic_store(&stop, 1);
    long long reads = 0, bs = 0, bc = 0, br = 0, mb = 0;
    for (int i = 0; i < 4; i++) { pthread_join(t[i], NULL); reads += r[i].reads; bs += r[i].back_self; bc += r[i].back_cross; br += r[i].back_real; if (r[i].max_back_ns > mb) mb = r[i].max_back_ns; }
    printf("{\"reads\": %lld, \"back_self\": %lld, \"back_cross\": %lld, \"back_real\": %lld, \"max_back_ns\": %lld, \"fallbacks\": %llu}\n", reads, bs, bc, br, mb, fl_ts_page_fallback_count);
    return 0;
}
'''


def header_from_series():
    """the new file fl_time_page.h as the D251 patch adds it"""
    text = SERIES[-1].read_text()
    m = re.search(r'^\+\+\+ b/\S*' + re.escape(HEADER_NAME) + r'\n@@ -0,0 \+1,(\d+) @@\n((?:\+.*\n)+)', text, re.M)
    assert m, 'the D251 patch does not add ' + HEADER_NAME
    return ''.join(line[1:] + '\n' for line in m.group(2).splitlines())


def time_page_class():
    m = re.search(r'^class TimePage:.*\n(?:(?:    .*|)\n)+', RUN, re.M)
    ns = {'fcntl': fcntl, 'stat': stat, 'os': os, 're': re, 'json': json, 'struct': struct, 'time': time, 'Path': Path, 'descendants': lambda pid: [],
      'threading': threading, 'ctypes': ctypes, 'platform': platform}
    exec(m.group(0), ns)
    return ns['TimePage']


@unittest.skipUnless(shutil.which('cc') and SERIES, 'needs a C compiler and the D251 series patch')
class DeviceReaderRace(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.d = tempfile.TemporaryDirectory()
        d = Path(cls.d.name)
        (d / 'fl_time_page.h').write_text(header_from_series())
        (d / 'reader.c').write_text(READER)
        subprocess.run(['cc', '-O2', '-pthread', '-I', str(d), '-o', str(d / 'reader'), str(d / 'reader.c')], check=True, capture_output=True)
        cls.reader = d / 'reader'

    @classmethod
    def tearDownClass(cls):
        cls.d.cleanup()

    def race(self, secs, writer):
        d = Path(tempfile.mkdtemp(dir=self.d.name))
        page = time_page_class()(d / 'page', 1, time.clock_gettime_ns(time.CLOCK_MONOTONIC), time.clock_gettime_ns(time.CLOCK_REALTIME))
        self.addCleanup(page.close)
        proc = subprocess.Popen([str(self.reader), str(d / 'page'), str(secs)], stdout=subprocess.PIPE, text=True)
        time.sleep(0.05)
        switches = writer(page, secs - 0.1)
        out, _ = proc.communicate(timeout=secs + 30)
        return json.loads(out), switches

    def test_no_backward_step_switching_every_millisecond(self):
        def writer(page, secs):
            t_end, k, ns = time.monotonic() + secs, 0, (1, 6, 64, 2, 1, 8)
            while time.monotonic() < t_end:
                page.switch(ns[k % len(ns)])
                k += 1
                time.sleep(0.001)
            return k
        r, k = self.race(3.0, writer)
        self.assertGreater(k, 300)
        self.assertGreater(r['reads'], 10000)
        self.assertEqual((r['back_self'], r['back_cross'], r['back_real']), (0, 0, 0), (r, k))

    def test_a_writer_paused_after_the_cap_blocks_nobody_and_nothing_steps_back(self):
        def writer(page, secs):
            page.stall_s, page.stall_at = 0.3, 2   # paused with the cap written, before the new segment, three times
            for n in (6, 1, 8):
                page.switch(n)
            page.stall_s = 0
            return 3
        r, k = self.race(1.5, writer)
        self.assertGreater(r['reads'], 10000, 'readers ran while the writer was paused')
        self.assertEqual((r['back_self'], r['back_cross'], r['back_real']), (0, 0, 0), r)

    def test_a_writer_paused_before_the_cap_leaves_readers_asleep_not_spinning(self):
        d = Path(tempfile.mkdtemp(dir=self.d.name))
        page = time_page_class()(d / 'page', 1, time.clock_gettime_ns(time.CLOCK_MONOTONIC), time.clock_gettime_ns(time.CLOCK_REALTIME))
        self.addCleanup(page.close)
        proc = subprocess.Popen([str(self.reader), str(d / 'page'), '1.5'], stdout=subprocess.PIPE, text=True)
        time.sleep(0.4)
        def cpu():
            f = Path('/proc/%d/stat' % proc.pid).read_text().rsplit(')', 1)[1].split()
            return (int(f[11]) + int(f[12])) / os.sysconf('SC_CLK_TCK')
        th = threading.Thread(target=lambda: (page.__setattr__('stall_at', 1), page.__setattr__('stall_s', 0.6), page.switch(6)))
        c0 = cpu(); th.start(); time.sleep(0.5); c1 = cpu(); th.join()
        r = json.loads(proc.communicate(timeout=30)[0])
        self.assertLess(c1 - c0, 0.5, '4 readers used %.2f CPU-s in 0.5 s while waiting: they spin' % (c1 - c0))
        self.assertGreater(r['fallbacks'], 0, r)
        self.assertEqual((r['back_self'], r['back_cross'], r['back_real']), (0, 0, 0), r)

    def test_a_page_that_never_settles_returns_last_good_values(self):
        def writer(page, secs):
            os.pwrite(page.fd, struct.pack('<2q', -1, -1), page.OFF_PEND)
            return 0
        r, _ = self.race(0.65, writer)
        self.assertGreater(r['fallbacks'], 4, r)
        self.assertEqual((r['back_self'], r['back_cross'], r['back_real']), (0, 0, 0), r)

    def test_header_is_the_one_the_core_compiles(self):
        text = SERIES[-1].read_text()
        for unit in ('libsystem_kernel/emulation/src/linux_premigration/ext/clock_gettime.c', 'darlingserver/duct-tape/src/rtclock_arm64.c'):
            self.assertRegex(text, re.escape(unit) + r'[\s\S]*?\+#include "[^"]*fl_time_page\.h"', unit + ' includes the shared header')


if __name__ == '__main__':
    unittest.main()
