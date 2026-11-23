"""runtime/arm-genuine-ca/sw_raster_pool.h: the software-raster band pool's scheduling core on the Linux host.

The pool must run every index of every job exactly once and return only after the last one, in each wait mode: block
(r2 default: helpers sleep after a job, small applies inline, the caller sleeps for stragglers), spin (the 4.37.11 pool,
FROSTLINE_SW_RASTER_WAIT=spin) and the condition-variable fallback (no Linux futex). Parked helpers (id >= active) must not
take work, and a resize must never grow the pool past the launch's budget in block mode. The header is compiled with
CVSW_HOST_TEST, which leaves out the QuartzCore hook, host_info and the stats line; the futex is the real Linux syscall.
"""
import os
import platform
import re
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[4]
CC = shutil.which('cc')
FIXTURE = r'''
#define _GNU_SOURCE
#include <errno.h>
#include <linux/futex.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>
typedef signed char BOOL;
#define YES ((BOOL)1)
#define NO ((BOOL)0)
#define CVSW_HOST_TEST 1
#define DH_CACHE_TEXT(...) _Static_assert(1, "dh")
#define DH_CACHE_ISLAND(...) _Static_assert(1, "dh")
#include "sw_raster_pool.h"

static int host_futex(int *u, int op, int v, const struct timespec *t, int *u2, int v3) {
    long r = syscall(SYS_futex, u, op, v, t, u2, v3);
    return r < 0 ? -errno : (int)r;
}
#define MAXN 4096
typedef struct { _Atomic int hits[MAXN]; int slow; } job_t;
static void body(void *c, size_t i) {
    job_t *j = c;
    atomic_fetch_add_explicit(&j->hits[i], 1, memory_order_relaxed);
    if (j->slow) { volatile unsigned x = 0; for (unsigned k = 0; k < 20000u; k++) x += k; }
}
static job_t job;
static int fails;
#define CHECK(c) do { if (!(c)) { fails++; fprintf(stderr, "FAIL %d: %s\n", __LINE__, #c); } } while (0)
/* one job of n through cvsw_run (pooled) or inline as cvsw_apply does; every index exactly once */
static void one(size_t n, int slow) {
    memset(&job, 0, sizeof job); job.slow = slow;
    uint64_t before = atomic_load(&cvsw.wakes);
    if (cvsw_inline(n) || !cvsw_run(n, body, &job)) for (size_t i = 0; i < n; i++) body(&job, i);
    size_t available = cvsw.block ? (size_t)atomic_load(&cvsw.active) : (size_t)cvsw.helpers;
    size_t limit = cvsw.wakeAll ? (size_t)cvsw.helpers : (n - 1 < available ? n - 1 : available);
    CHECK(atomic_load(&cvsw.wakes) - before <= limit);
    for (size_t i = 0; i < n; i++) if (atomic_load(&job.hits[i]) != 1) { fails++; fprintf(stderr, "FAIL n=%zu idx=%zu hits=%d\n", n, i, atomic_load(&job.hits[i])); break; }
}
/* a banded "frame": each index paints its own row from a shared read-only source, as the QuartzCore draw_polygon bands do.
   The digest of the finished canvas must not depend on the wait mode, the helper count or inline execution. */
#define ROWS 480
#define COLS 64
static uint32_t canvas[ROWS][COLS];
static void band(void *c, size_t i) {
    uint32_t seed = *(uint32_t *)c;
    for (size_t x = 0; x < COLS; x++) canvas[i][x] = (uint32_t)(i * 2654435761u) ^ (uint32_t)(x * 40503u) ^ seed ^ (seed >> (x & 15));
}
static uint64_t frames_digest(void) {
    uint64_t h = 1469598103934665603ull;
    for (uint32_t f = 0; f < 200; f++) {
        uint32_t seed = f * 7919u + 13u;
        size_t n = 2 + (size_t)(f * 37u) % (ROWS - 2);   /* mixes inline (< minN) and pooled applies */
        memset(canvas, 0, sizeof canvas);
        if (cvsw_inline(n) || !cvsw_run(n, band, &seed)) for (size_t i = 0; i < n; i++) band(&seed, i);
        for (size_t r = 0; r < ROWS; r++) for (size_t x = 0; x < COLS; x++) { h ^= canvas[r][x]; h *= 1099511628211ull; }
    }
    return h;
}
int main(int argc, char **argv) {
    const char *mode = argc > 1 ? argv[1] : "block";
    int futex = strcmp(mode, "condvar") != 0;
    if (futex) cvsw.futex = host_futex;
    if (!strcmp(mode, "spin")) setenv("FROSTLINE_SW_RASTER_WAIT", "spin", 1);
    if (!strcmp(mode, "nocallerspin")) setenv("FROSTLINE_SW_RASTER_CALLER_SPIN_US", "0", 1);
    CHECK(cvsw_config(4, futex) == 0);
    int block = futex && strcmp(mode, "spin") != 0;
    CHECK(cvsw.block == block);
    CHECK(cvsw.wakeAll == (getenv("FROSTLINE_SW_RASTER_WAKE") != NULL));
    CHECK(cvsw.helpers == 3 && cvsw.budget == 3 && atomic_load(&cvsw.active) == 3);
    /* resize targets: block mode never grows past the budget; spin mode keeps P203's avail_cpus - 1 */
    CHECK(cvsw_resize_want(8, 3, 1) == 3);
    CHECK(cvsw_resize_want(2, 3, 1) == 1);
    CHECK(cvsw_resize_want(1, 3, 1) == 0);
    CHECK(cvsw_resize_want(8, 3, 0) == 7);
    /* small applies run inline only in block mode */
    CHECK(cvsw_inline(cvsw.minN - 1) == (block ? YES : NO));
    CHECK(cvsw_inline(cvsw.minN) == NO);
    srand(7);
    for (int r = 0; r < 20000; r++) one(2 + (size_t)rand() % 300, 0);
    for (int r = 0; r < 200; r++) one(16 + (size_t)rand() % 64, 1);
    if (block) {
        /* every helper parked: the caller runs whole jobs alone, nothing is lost */
        cvsw_set_active(0);
        usleep(20000);
        atomic_store(&cvsw.helped, 0);
        for (int r = 0; r < 300; r++) one(64, r % 3 == 0);
        CHECK(atomic_load(&cvsw.helped) == 0);
        /* re-activated helpers take work again */
        cvsw_set_active(3);
        atomic_store(&cvsw.helped, 0);
        for (int r = 0; r < 300; r++) one(256, 1);
        CHECK(atomic_load(&cvsw.helped) > 0);
        CHECK(atomic_load(&cvsw.active) == 3 && cvsw.helpers == 3);
    }
    unsigned long long digest = (unsigned long long)frames_digest();
    printf("sw-raster-pool %s ok=%d digest=%016llx helped=%llu caller_sleeps=%llu\n", mode, !fails, digest,
           (unsigned long long)atomic_load(&cvsw.helped), (unsigned long long)atomic_load(&cvsw.callerSleeps));
    return fails ? 1 : 0;
}
'''


HERE = Path(__file__).resolve().parent
POOL = HERE.parents[3] / 'runtime/arm-genuine-ca/sw_raster_pool.h'   # in the repository; a buildkit-only copy has none

HARNESS = r'''
#define _GNU_SOURCE
#include <assert.h>
#include <linux/futex.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>
typedef signed char BOOL;
#define YES ((BOOL)1)
#define NO ((BOOL)0)
#define CVSW_HOST_TEST 1
/* fix-1215: the pool core states its cached-image pins with the DH_CACHE_* macros of dh_image.h; the host harness has no image, so each is a no-op declaration */
#define DH_CACHE_TEXT(...) _Static_assert(1, "dh")
#define DH_CACHE_ISLAND(...) _Static_assert(1, "dh")
@@CORE@@
static int linux_futex(int *u, int op, int v, const struct timespec *t, int *u2, int v3) {
    return (int)syscall(SYS_futex, u, op, v, t, u2, v3);
}
#define MAXN 64
static _Atomic int hits[MAXN];
static void job(void *ctx, size_t i) { (void)ctx; atomic_fetch_add(&hits[i], 1); if (i % 7 == 3) sched_yield(); }

int main(int argc, char **argv) {
    assert(argc == 4);
    int use_futex = !strcmp(argv[1], "futex"), wake_all = !strcmp(argv[2], "all"), jobs = atoi(argv[3]);
    cvsw.mode = 2; cvsw.helpers = 7; cvsw.spinIters = 40; cvsw.wakeAll = wake_all;
    cvsw.futex = use_futex ? linux_futex : NULL;
    atomic_store(&cvsw.active, 7);
    for (int i = 0; i < cvsw.helpers; i++) { pthread_t th; assert(!pthread_create(&th, NULL, cvsw_helper, NULL)); pthread_detach(th); }
    unsigned seed = 12345; uint64_t over = 0, requested = 0;
    for (int j = 0; j < jobs; j++) {
        seed = seed * 1103515245u + 12345u;
        size_t n = 2 + (seed >> 8) % (MAXN - 1);
        if (j % 500 == 250) atomic_store(&cvsw.active, (int)((seed >> 4) % 8));   /* cvsw_resize: parked helpers claim nothing */
        if (j % 50 == 0) usleep(2000);                                             /* let the helpers fall asleep */
        for (size_t i = 0; i < MAXN; i++) atomic_store(&hits[i], 0);
        uint64_t w0 = atomic_load(&cvsw.wakes);
        assert(cvsw_run(n, job, NULL));
        uint64_t w = atomic_load(&cvsw.wakes) - w0;
        size_t can = n - 1 < (size_t)cvsw.helpers ? n - 1 : (size_t)cvsw.helpers;
        if (wake_all ? w > (uint64_t)cvsw.helpers : w > can) over++;
        requested += w;
        for (size_t i = 0; i < MAXN; i++) {
            int h = atomic_load(&hits[i]);
            if (h != (i < n ? 1 : 0)) { printf("job %d n=%zu index %zu ran %d times\n", j, n, i, h); return 1; }
        }
    }
    printf("ok jobs=%d over=%llu requested=%llu pooled=%llu\n", jobs, (unsigned long long)over, (unsigned long long)requested,
           (unsigned long long)atomic_load(&cvsw.pooled));
    return over ? 2 : 0;
}
'''


class SwRasterPoolTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which('cc'), 'no host cc')
    @unittest.skipUnless(POOL.is_file(), 'runtime sources are outside this copy')
    def test_every_index_once_in_every_wake_mode(self):
        m = re.search(r'/\* cvsw-pool-core-begin \*/\n(.*)/\* cvsw-pool-core-end \*/', POOL.read_text(), re.S)
        self.assertIsNotNone(m, 'the core markers are missing from sw_raster_pool.h')
        with tempfile.TemporaryDirectory() as d:
            src = Path(d) / 't.c'; exe = Path(d) / 't'
            src.write_text(HARNESS.replace('@@CORE@@', m.group(1)))
            build = subprocess.run(['cc', '-std=gnu11', '-O1', '-Wall', '-Werror', '-Wno-unused-function', '-pthread', '-g',
                                    str(src), '-o', str(exe)], capture_output=True, text=True)
            self.assertEqual(build.returncode, 0, build.stderr)
            for wait in ('futex', 'condvar'):
                for wake in ('needed', 'all'):
                    with self.subTest(wait=wait, wake=wake):
                        run = subprocess.run([str(exe), wait, wake, '3000'], capture_output=True, text=True, timeout=120)
                        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)
                        self.assertRegex(run.stdout, r'^ok jobs=3000 over=0 ')


@unittest.skipUnless(platform.system() == 'Linux' and CC, 'requires Linux and a C compiler')
class SwRasterPoolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = tempfile.TemporaryDirectory()
        cls.addClassCleanup(work.cleanup)
        cls.root = Path(work.name)
        src = cls.root / 'sw_raster_pool_test.c'
        src.write_text(FIXTURE)
        cls.exe = cls.root / 'sw_raster_pool_test'
        subprocess.run([CC, '-std=gnu11', '-O1', '-Wall', '-Werror', '-Wno-unused-function', '-Wno-misleading-indentation', '-pthread',
                        '-I', str(ROOT / 'runtime/arm-genuine-ca'), str(src), '-o', str(cls.exe)],
                       check=True, capture_output=True, timeout=120)

    def run_mode(self, mode, wake_all=False):
        env = {k: v for k, v in os.environ.items() if not k.startswith('FROSTLINE_SW_RASTER')}
        if wake_all:
            env['FROSTLINE_SW_RASTER_WAKE'] = 'all'
        p = subprocess.run([str(self.exe), mode], capture_output=True, text=True, timeout=120, env=env)
        self.assertEqual(p.returncode, 0, p.stderr[-2000:])
        self.assertIn('ok=1', p.stdout)
        return p.stdout.split('digest=')[1].split()[0]

    def test_block_mode_runs_every_index_once(self):
        self.run_mode('block')

    def test_block_mode_with_a_sleeping_caller(self):
        self.run_mode('nocallerspin')

    def test_spin_mode_is_the_previous_pool(self):
        self.run_mode('spin')

    def test_condvar_fallback(self):
        self.run_mode('condvar')

    def test_every_wait_mode_paints_the_same_frames(self):
        """active density r2 review (#1177): the same banded frames must come out byte for byte whatever the wait mode,
        including the inline path small applies now take. (The real QuartzCore frames are compared on a device.)"""
        digests = {
            (mode, wake_all): self.run_mode(mode, wake_all)
            for mode in ('block', 'nocallerspin', 'spin', 'condvar')
            for wake_all in (False, True)
        }
        self.assertEqual(len(set(digests.values())), 1, digests)


if __name__ == '__main__':
    unittest.main()
