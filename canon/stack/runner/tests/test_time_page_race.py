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
struct res { _Atomic long long reads; long long back_self, back_cross, back_real, max_back_ns; };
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
/* The reader runs until told to stop, never for a span of wall time: "ready" once every thread has read, then for each
   "more K" line "ok" once every thread has read K more times. A thread that cannot make a read ends the program (exit 3). */
static struct res r[4];
static void await_reads(long long k) {
    long long from[4]; for (int i = 0; i < 4; i++) from[i] = atomic_load(&r[i].reads);
    long long end = now(CLOCK_MONOTONIC) + 120000000000LL;
    for (int i = 0; i < 4; i++) while (atomic_load(&r[i].reads) - from[i] < k) { if (now(CLOCK_MONOTONIC) > end) exit(3); usleep(200); }
}
int main(int argc, char **argv) {
    int fd = open(argv[1], O_RDONLY); pg = mmap(0, 4096, PROT_READ, MAP_SHARED, fd, 0); close(fd);
    pthread_t t[4];
    for (int i = 0; i < 4; i++) pthread_create(&t[i], NULL, run, &r[i]);
    await_reads(1); puts("ready"); fflush(stdout);
    char line[64]; long long k;
    while (fgets(line, sizeof line, stdin) && sscanf(line, "more %lld", &k) == 1) { await_reads(k); puts("ok"); fflush(stdout); }
    atomic_store(&stop, 1);
    long long reads = 0, bs = 0, bc = 0, br = 0, mb = 0;
    for (int i = 0; i < 4; i++) { pthread_join(t[i], NULL); reads += r[i].reads; bs += r[i].back_self; bc += r[i].back_cross; br += r[i].back_real; if (r[i].max_back_ns > mb) mb = r[i].max_back_ns; }
    printf("{\"reads\": %lld, \"back_self\": %lld, \"back_cross\": %lld, \"back_real\": %lld, \"max_back_ns\": %lld, \"fallbacks\": %llu}\n", reads, bs, bc, br, mb, fl_ts_page_fallback_count);
    return 0;
}
'''


def header_from_series():
    """fl_time_page.h as the core compiles it: the file the D251 patch adds, with every later series patch to it applied"""
    text = SERIES[-1].read_text()
    m = re.search(r'^\+\+\+ b/(\S*' + re.escape(HEADER_NAME) + r')\n@@ -0,0 \+1,(\d+) @@\n((?:\+.*\n)+)', text, re.M)
    assert m, 'the D251 patch does not add ' + HEADER_NAME
    name = m.group(1)
    with tempfile.TemporaryDirectory() as d:
        header = Path(d) / name
        header.parent.mkdir(parents=True)
        header.write_text(''.join(line[1:] + '\n' for line in m.group(3).splitlines()))
        for patch in sorted((REPO / 'canon/darling/series').glob('*.patch')):
            if patch.name > SERIES[-1].name and ('+++ b/' + name) in patch.read_text(errors='replace'):
                subprocess.run(['git', 'apply', '--include=' + name, str(patch)], cwd=d, check=True, capture_output=True,
                               env=dict(os.environ, GIT_CEILING_DIRECTORIES=str(Path(d).parent)))
        return header.read_text()


def time_page_class():
    m = re.search(r'^class TimePage:.*\n(?:(?:    .*|)\n)+', RUN, re.M)
    ns = {'fcntl': fcntl, 'stat': stat, 'os': os, 're': re, 'json': json, 'struct': struct, 'time': time, 'Path': Path, 'descendants': lambda pid: [],
      'threading': threading, 'ctypes': ctypes, 'platform': platform}
    exec(m.group(0), ns)
    from _time_page_host import host_made   # launch.py makes the page before the runner opens it
    return host_made(ns['TimePage'])


SLEEPER = r'''
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <fcntl.h>
#include <time.h>
#include <unistd.h>
#include <sched.h>
#define FL_TS_PAUSE(tries) do { sched_yield(); } while (0)
#if defined(__aarch64__)
#define FL_TS_CLOCK_FENCE() __asm__ __volatile__("isb" ::: "memory")
#else
#define FL_TS_CLOCK_FENCE() __asm__ __volatile__("lfence" ::: "memory")
#endif
#include "fl_time_page.h"
static long long last;
static long long now(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return (long long)t.tv_sec * 1000000000LL + t.tv_nsec; }
int main(int argc, char **argv) {
    int fd = open(argv[1], O_RDONLY); const struct fl_ts_page2 *pg = mmap(0, 4096, PROT_READ, MAP_SHARED, fd, 0); close(fd);
    struct fl_ts_seg2 s; fl_ts_page_read(pg, &s);
    if (argc < 3) { printf("%lld\n", s.slice); return 0; }   /* the slice this reader would sleep */
    long long deadline = fl_ts_page_value(&s, 0, now(), &last) + atoll(argv[2]);
    for (;;) {
        fl_ts_page_read(pg, &s);
        long long left = deadline - fl_ts_page_value(&s, 0, now(), &last);
        if (left <= 0) break;
        long long h = left * s.n;
        if (h > s.slice) h = s.slice;
        struct timespec t = { h / 1000000000LL, h % 1000000000LL };
        nanosleep(&t, 0);
    }
    printf("%lld\n", now()); return 0;
}
'''


class PausingClock:
    """`time` for one writer, whose test-only stall (a sleep of STALL inside a switch) lasts until the test has seen what it
    needs. Every other sleep of the writer is a real one."""
    STALL = 3600.0

    def __init__(self):
        self.paused, self.release = threading.Event(), threading.Event()

    def __getattr__(self, name):
        return getattr(time, name)

    def sleep(self, seconds):
        if seconds != self.STALL:
            return time.sleep(seconds)
        self.paused.set()
        if not self.release.wait(60):
            raise AssertionError('the paused writer was never released')
        self.release.clear()
        self.paused.clear()


class RecordingClock:
    """`time` for one writer: every sleep it asks for is kept, and slept for real"""
    def __init__(self):
        self.asked = []

    def __getattr__(self, name):
        return getattr(time, name)

    def sleep(self, seconds):
        self.asked.append(seconds)
        time.sleep(seconds)


class Reader:
    """the C reader on one page"""
    def __init__(self, binary, page):
        self.proc = subprocess.Popen([str(binary), str(page)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        assert self.proc.stdout.readline() == 'ready\n', self.proc.wait()

    def more(self, k):
        """Returns once every thread has made k more reads."""
        self.proc.stdin.write('more %d\n' % k)
        self.proc.stdin.flush()
        assert self.proc.stdout.readline() == 'ok\n', self.proc.wait()

    def result(self):
        out, _ = self.proc.communicate(timeout=150)
        assert self.proc.returncode == 0, self.proc.returncode
        return json.loads(out)

    def cpu_seconds(self):
        f = Path('/proc/%d/stat' % self.proc.pid).read_text().rsplit(')', 1)[1].split()
        return (int(f[11]) + int(f[12])) / os.sysconf('SC_CLK_TCK')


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

    def page_and_reader(self):
        page = self.fresh_page()
        page._arm(wait=True)   # the switches under test find step slices asked for long enough ago
        reader = Reader(self.reader, page.path)
        self.addCleanup(reader.proc.wait)
        self.addCleanup(reader.proc.kill)
        return page, reader

    def paused_switch(self, page, n, stall_at):
        """Start a switch and return with the writer held at `stall_at`: (the clock to release it with, its thread)."""
        clock = type(page)._switch.__globals__['time'] = PausingClock()   # this page's class alone (time_page_class)
        page.stall_at, page.stall_s = stall_at, clock.STALL
        writer = threading.Thread(target=page.switch, args=(n,))
        writer.start()
        self.addCleanup(clock.release.set)
        self.assertTrue(clock.paused.wait(60), 'the writer reached its pause')
        return clock, writer

    def finish(self, clock, writer):
        clock.release.set()
        writer.join(60)
        self.assertFalse(writer.is_alive())

    def test_no_backward_step_switching_every_millisecond(self):
        page, reader = self.page_and_reader()
        enough, made = threading.Event(), []
        def write():
            k, ns = 0, (1, 6, 64, 2, 1, 8)
            while k < 600 or not enough.is_set():
                page.switch(ns[k % len(ns)])
                k += 1
                time.sleep(0.001)   # the cadence under test, not a wait for anything
            made.append(k)
        writer = threading.Thread(target=write)
        writer.start()
        self.addCleanup(writer.join, 60)
        self.addCleanup(enough.set)
        reader.more(2500)   # every thread read this often while the writer was switching
        enough.set()
        writer.join(60)
        r = reader.result()
        self.assertGreaterEqual(made[0], 600)
        self.assertGreater(r['reads'], 10000)
        self.assertEqual((r['back_self'], r['back_cross'], r['back_real']), (0, 0, 0), (r, made))

    def test_a_writer_paused_after_the_cap_blocks_nobody_and_nothing_steps_back(self):
        page, reader = self.page_and_reader()
        for n in (6, 1, 8):   # paused with the cap written, before the new segment, three times
            clock, writer = self.paused_switch(page, n, 2)
            reader.more(1000)   # readers ran while the writer was paused
            self.finish(clock, writer)
        r = reader.result()
        self.assertGreater(r['reads'], 10000)
        self.assertEqual((r['back_self'], r['back_cross'], r['back_real']), (0, 0, 0), r)

    def test_a_writer_paused_before_the_cap_leaves_readers_asleep_not_spinning(self):
        page, reader = self.page_and_reader()
        clock, writer = self.paused_switch(page, 6, 1)
        reader.more(2)   # at least one read of every thread began and ended inside the pause
        c0, t0 = reader.cpu_seconds(), time.monotonic()
        time.sleep(0.5)   # the span the CPU use is measured over
        used, span = reader.cpu_seconds() - c0, time.monotonic() - t0
        self.finish(clock, writer)
        r = reader.result()
        self.assertLess(used, span, '4 readers used %.2f CPU-s in %.2f s while waiting: they spin' % (used, span))
        self.assertGreater(r['fallbacks'], 0, r)
        self.assertEqual((r['back_self'], r['back_cross'], r['back_real']), (0, 0, 0), r)

    def test_a_page_that_never_settles_returns_last_good_values(self):
        page, reader = self.page_and_reader()
        os.pwrite(page.fd, struct.pack('<2q', -1, -1), page.OFF_PEND)
        reader.more(3)   # every read after the first of these found the page unsettled and still returned
        r = reader.result()
        self.assertGreater(r['fallbacks'], 4, r)
        self.assertEqual((r['back_self'], r['back_cross'], r['back_real']), (0, 0, 0), r)

    def sleeper(self, page, wait_s):
        """a device wait of wait_s on the core's own page reader, sliced as __fl_ts_slice does -> the running process; it
        prints the host MONOTONIC ns at which it found the device deadline reached"""
        d = Path(self.d.name)
        if not (d / 'sleeper').exists():
            (d / 'sleeper.c').write_text(SLEEPER)
            subprocess.run(['cc', '-O2', '-I', str(d), '-o', str(d / 'sleeper'), str(d / 'sleeper.c')], check=True,
                           capture_output=True)
        proc = subprocess.Popen([str(d / 'sleeper'), str(page.path), str(int(wait_s * 1e9))], stdout=subprocess.PIPE, text=True)
        self.addCleanup(proc.kill)
        return proc

    def fresh_page(self):
        d = Path(tempfile.mkdtemp(dir=self.d.name))
        page = time_page_class()(d / 'page', 1, time.clock_gettime_ns(time.CLOCK_MONOTONIC), time.clock_gettime_ns(time.CLOCK_REALTIME))
        self.addCleanup(page.close)
        return page

    def test_a_wait_that_read_the_rest_slice_wakes_on_time_after_an_advance(self):
        page = self.fresh_page()
        proc = self.sleeper(page, 3.0)
        time.sleep(0.3)   # asleep on a rest slice
        clock = type(page)._arm.__globals__['time'] = RecordingClock()
        t0 = time.monotonic()
        held = page.hold(page.app(time.clock_gettime_ns(time.CLOCK_MONOTONIC)))
        # what the writer asked to wait, not how long the call took: on a loaded box the writes alone read 0.32 s (12-04)
        self.assertEqual(clock.asked, [], 'holding a live clock waits for nothing')
        page.hold(held + 5_000_000_000)   # past the sleeper's deadline
        advanced = time.monotonic_ns()
        self.assertGreaterEqual(time.monotonic() - t0, page.REST_NS / 1e9, 'the advance waited out the rest slice')
        woke = int(proc.communicate(timeout=10)[0])
        self.assertLess((woke - advanced) / 1e6, 250, 'woken within a step slice of the advance')

    def test_the_reader_sleeps_rest_slices_untouched_and_clamps_at_one_second(self):
        page = self.fresh_page()
        proc = self.sleeper(page, 2.5)
        slices = proc.communicate(timeout=10)
        self.assertEqual(proc.returncode, 0)
        for asked, got in ((0, 100_000_000), (-1, 100_000_000), (100_000_000, 100_000_000), (1_000_000_000, 1_000_000_000),
                           (60_000_000_000, 1_000_000_000)):
            os.pwrite(page.fd, struct.pack('<q', asked), page.OFF_SLICE)
            out = subprocess.run([str(Path(self.d.name) / 'sleeper'), str(page.path)], check=True, capture_output=True, text=True)
            self.assertEqual(int(out.stdout), got, asked)

    def test_header_is_the_one_the_core_compiles(self):
        text = SERIES[-1].read_text()
        for unit in ('libsystem_kernel/emulation/src/linux_premigration/ext/clock_gettime.c', 'darlingserver/duct-tape/src/rtclock_arm64.c'):
            self.assertRegex(text, re.escape(unit) + r'[\s\S]*?\+#include "[^"]*fl_time_page\.h"', unit + ' includes the shared header')


if __name__ == '__main__':
    unittest.main()
