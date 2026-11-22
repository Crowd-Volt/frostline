"""lab 3 v174 (review of #1099, M6/7): DisplayHost's software-raster band pool (runtime/arm-genuine-ca/sw_raster_pool.h, the
part between cvsw-pool-core-begin and -end) compiled on the host with Linux futex and with the pthread condvar fallback, in
both wake modes (only the helpers a job can use, and FROSTLINE_SW_RASTER_WAKE=all), while the active helper count changes as
cvsw_resize does. Every job must run each index exactly once, and a job never requests more wakeups than it can use. No Apple
frameworks or Darling."""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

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
#define pthread_setname_np(name) pthread_setname_np(pthread_self(), (name))
static inline void cvsw_relax(void) { sched_yield(); }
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


if __name__ == '__main__':
    unittest.main()
