"""Review of #1136: an aborted take must not leave DisplayHost's pacing link parked.

genuine_ca_output.m's park/release pair (the region between FL_STEP_PARK_BEGIN and FL_STEP_PARK_END, taken unchanged) is built
into a small C program with cvstep_link = void *. A scene thread parks a link while the take flag is 1 and stops at the hook
right after it read the flag. Meanwhile the step thread does what an abort does: take = 0, then drain the parked link. A link
that is parked after that drain would never run again (live pacing stops). The hook is placed after the flag read, so the
program forces the bad interleaving whenever the read happens outside the lock. Asserted: in every round the link either was
refused (scheduled as usual) or was drained. Host-only; needs a C compiler.
Run: python3 -m unittest canon/stack/runner/tests/test_frame_step_park.py"""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
GCA = (REPO / 'runtime/arm-genuine-ca/genuine_ca_output.m').read_text()

PRELUDE = r'''
#define _DEFAULT_SOURCE
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <unistd.h>
typedef void *cvstep_link;
static _Atomic uint32_t take_flag;
static _Atomic int at_hook, release_done;
/* the race window: stop after the flag was read until the release has drained (or 20 ms: a lock held here blocks it) */
#define FL_STEP_PARK_HOOK() do { atomic_store(&at_hook, 1); for (int i = 0; i < 20 && !atomic_load(&release_done); i++) usleep(1000); } while (0)
'''

MAIN = r'''
static int link_obj;
static int parked_result;
static void *scene(void *u) { (void)u; parked_result = cvstep_park_put(&take_flag, &link_obj, 0); return 0; }
int main(void) {
    int stranded = 0, refused = 0, drained = 0;
    for (int round = 0; round < 40; round++) {
        atomic_store(&take_flag, 1); atomic_store(&at_hook, 0); atomic_store(&release_done, 0);
        pthread_t t; pthread_create(&t, 0, scene, 0);
        while (!atomic_load(&at_hook)) usleep(50);       /* the scene thread read the flag (take was 1) */
        atomic_store(&take_flag, 0);                      /* the runner ends the take: take = 0, one more request */
        cvstep_link back = cvstep_park_take();            /* the step thread's release drain */
        atomic_store(&release_done, 1);
        pthread_join(t, 0);
        cvstep_link left = cvstep_park_take();            /* what live pacing would find parked now: nothing, or a stranded link */
        if (back) drained++;
        else if (!parked_result) refused++;
        if (left) stranded++;
    }
    printf("stranded=%d refused=%d drained=%d\n", stranded, refused, drained);
    return stranded != 0;
}
'''


def region():
    m = re.search(r'/\* FL_STEP_PARK_BEGIN.*?\*/\n(.*?)/\* FL_STEP_PARK_END \*/', GCA, re.S)
    assert m, 'genuine_ca_output.m has no FL_STEP_PARK region'
    return m.group(1)


@unittest.skipUnless(shutil.which('cc'), 'needs a C compiler')
class ParkRaceTests(unittest.TestCase):
    def build_run(self, src):
        with tempfile.TemporaryDirectory() as d:
            c, exe = Path(d) / 'park.c', Path(d) / 'park'
            c.write_text(src)
            subprocess.run(['cc', '-std=c11', '-O1', '-pthread', '-Wall', '-Werror', '-o', exe, c], check=True,
                           capture_output=True, text=True)
            return subprocess.run([exe], capture_output=True, text=True, timeout=60)

    def test_an_abort_never_strands_the_parked_link(self):
        r = self.build_run(PRELUDE + region() + MAIN)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r'stranded=0 ')

    def test_the_old_order_strands_it(self):
        """the harness detects the bug: the v185 order (flag read before the lock) strands links here"""
        old = region().replace(
            '    pthread_mutex_lock(&cvStepLock);\n    int on=atomic_load_explicit(take,memory_order_acquire)!=0;\n    FL_STEP_PARK_HOOK();\n',
            '    int on=atomic_load_explicit(take,memory_order_acquire)!=0;\n    FL_STEP_PARK_HOOK();\n    pthread_mutex_lock(&cvStepLock);\n')
        self.assertNotEqual(old, region())
        r = self.build_run(PRELUDE + old + MAIN)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_release_and_park_use_the_pair(self):
        thread = GCA[GCA.index('static void *cvstep_thread'):GCA.index('static const struct cvstepctl *cvstep_map_control')]
        self.assertIn('cvstep_link back=cvstep_park_take();', thread)
        self.assertNotIn('cvStepParked', thread)   # no other path touches the parked link
        park = GCA[GCA.index('int cv_gca_frame_step_park(void (^link)(void)) {'):]
        self.assertIn('cvstep_park_put(&cvStepCtl->take,link,&parks)', park[:400])   # no copy before the take flag is read
        self.assertNotIn('copy]', park[:400])
        put = region()[region().index('static int cvstep_park_put'):]
        put = put[:put.index('\n}\n')]
        # the block is copied only inside the lock and only when the take is on (live paced ticks copy nothing)
        self.assertIn('if(on){cvStepParked=FL_STEP_LINK_COPY(link);', put)
        self.assertLess(put.index('pthread_mutex_lock(&cvStepLock);'), put.index('FL_STEP_LINK_COPY(link)'))
        self.assertLess(put.index('FL_STEP_LINK_COPY(link)'), put.index('pthread_mutex_unlock(&cvStepLock);'))
        self.assertIn('#define FL_STEP_LINK_COPY(l) [(l) copy]\n/* FL_STEP_PARK_BEGIN', GCA)

    def test_live_ticks_copy_nothing_and_the_park_count_is_read_under_the_lock(self):
        """review of #1224 (blocking 2 and the non-blocking parks read): with take 0 a paced link is never copied (no per-tick
        allocation in live mode) and the caller gets the park count the lock saw, never a read after the unlock"""
        counting = r'''
#define _DEFAULT_SOURCE
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
typedef void *cvstep_link;
static int copies;
#define FL_STEP_LINK_COPY(l) (copies++, (l))
static _Atomic uint32_t take_flag;
''' + region() + r'''
int main(void) {
    static int link_obj; uint32_t parks = 99;
    for (int i = 0; i < 1000; i++) if (cvstep_park_put(&take_flag, &link_obj, &parks)) return 2;   /* live: never parked */
    printf("live copies=%d parks=%u\n", copies, parks);
    atomic_store(&take_flag, 1);
    int on = cvstep_park_put(&take_flag, &link_obj, &parks);
    printf("take on=%d copies=%d parks=%u parked=%d\n", on, copies, parks, cvstep_park_take() == &link_obj);
    return 0;
}
'''
        r = self.build_run(counting)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('live copies=0 parks=0', r.stdout)
        self.assertIn('take on=1 copies=1 parks=1 parked=1', r.stdout)
        put = region()[region().index('static int cvstep_park_put'):]
        put = put[:put.index('\n}\n')]
        self.assertLess(put.index('*parks=cvStepParks'), put.index('pthread_mutex_unlock(&cvStepLock);'))
        park = GCA[GCA.index('int cv_gca_frame_step_park(void (^link)(void)) {'):]
        park = park[:park.index('\n}\n')]
        self.assertNotIn('cvStepParks', park)   # nothing reads the counter outside cvStepLock


if __name__ == '__main__':
    unittest.main()
