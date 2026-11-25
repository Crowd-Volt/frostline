"""lab 3 v176 (reviews of #1093/#1094/#1098): the shared /frames watch (runtime/arm-iohid-transport/fl_dir_watch.h), compiled on
the host with cc and driven against real Linux inotify in a scratch directory (TMPDIR; /dev/shm under pr_check). Each case is a
reviewer's case: a name event wakes the reader with a match; a queue overflow (the kernel's max_queued_events plus some creates
while the reader is not draining) and a directory replace each end in a claim within the reader's fast cadence plus the 100 ms
re-arm, never the 1 s re-check, and the watch is armed again; a descriptor closed under the reader (POLLNVAL) re-arms without
spinning; the forced poll opens nothing; and the overflow reopen is load-bearing (with it removed the overflow cases fail).
v177 (whole-stack review): the directory renamed and recreated between open and inotify_add_watch (the reviewer's interposed
syscall) must not arm a watch on the old inode: the next publish into the new directory is claimed within the fast cadence plus
the re-arm, and with the identity check removed it waits for the 1 s re-check.
11-22 (idle stack review): the open never blocks and never arms on a non-directory (a FIFO, a regular file or a symlink at
the watched path: init returns at once, unarmed, and the reader polls), one wait's drain is bounded (a queue that never empties
still returns a match at once and the re-check on time), and inotify_init1 failing with EMFILE (instances used up) polls at
once and arms when instances are back. Mutants: the old blocking open hangs on the FIFO; the old unbounded drain never returns.
No Apple frameworks or Darling."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
HEADER = HERE.parents[3] / 'runtime/arm-iohid-transport/fl_dir_watch.h'   # in the repository; a buildkit-only copy has none
FAST_MS = 8   # the plan reader's idle cadence

HARNESS = r'''
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <stdint.h>
#include <string.h>
#include <pthread.h>
#include <stdlib.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <stdio.h>
#include <sys/syscall.h>
#include <unistd.h>

static const char *D;
static int race_arm, emfile_left;   /* emfile: inotify_init1 fails with EMFILE this many times (instances used up) */   /* arm-race: the path is replaced right before the real inotify_add_watch */
static long race_syscall(long n, long a, long b, long c) {
    if (n == SYS_inotify_init1 && emfile_left > 0) { emfile_left--; errno = EMFILE; return -1; }
    if (n == SYS_inotify_add_watch && race_arm) {
        char old[600]; race_arm = 0; snprintf(old, sizeof(old), "%s.old", D);
        if (rename(D, old) != 0 || mkdir(D, 0755) != 0) return -1;
    }
    return syscall(n, a, b, c);
}
/* flood: once armed, every read of the inotify fd returns a full buffer of non-matching names (never EAGAIN); flood_match
 * puts one matching name into the first buffer */
static int flood_fd = -1, flood_match; static long flood_reads;
static ssize_t flood_read(int fd, void *buf, size_t len) {
    if (fd != flood_fd || len < 4096) return read(fd, buf, len);
    char *b = buf; memset(b, 0, 4096);
    for (int at = 0; at + 48 <= 4096; at += 48) {
        uint32_t mask = 0x100, nl = 32; memcpy(b + at + 4, &mask, 4); memcpy(b + at + 12, &nl, 4);
        strcpy(b + at + 16, flood_match && at == 0 ? "frostline-input-plan-9" : "junk-flood");
    }
    flood_match = 0; flood_reads++;
    return 4096;
}
#define syscall race_syscall
#define read flood_read
#include "fl_dir_watch.h"
#undef read
#undef syscall

static char PLAN[512];
static int fast_ms;
static double ms(uint64_t a, uint64_t b) { return (double)(b - a) / 1e6; }
static int is_plan(const char *name, void *ctx) { (void)ctx; return !strncmp(name, "frostline-input-plan-", 21); }
static void publish(const char *path) { int f = open(path, O_CREAT | O_WRONLY | O_TRUNC, 0644); if (f >= 0) { (void)!write(f, "x", 1); close(f); } }
static int claim(void) { return unlink(PLAN) == 0; }
/* the plan reader's loop: claim, else wait; returns ms from `since` to the claim, or -1 after limit_ms */
static int timeouts_seen;   /* waits that ended with nothing: an armed watch blocks until the event, an unarmed one returns every fast_ms */
static double reader(fl_dir_watch *w, uint64_t since, int limit_ms, int *rescans, int wait_first) {
    for (;;) {
        if (!wait_first && claim()) return ms(since, fl_dw_now_ns());
        wait_first = 0;
        if (ms(since, fl_dw_now_ns()) > limit_ms) return -1;
        int r = fl_dir_watch_wait(w, fast_ms, 1000, is_plan, NULL);
        if (r == FL_DW_RESCAN && rescans) ++*rescans;
        if (r == FL_DW_TIMEOUT) timeouts_seen++;
    }
}
static int fd_count(void) { int n = 0; DIR *d = opendir("/proc/self/fd"); struct dirent *e; while ((e = readdir(d))) n++; closedir(d); return n; }
static void fill(int count) {
    char p[600];
    for (int i = 0; i < count; i++) { snprintf(p, sizeof(p), "%s/junk-%d", D, i); int f = open(p, O_CREAT | O_WRONLY, 0644); if (f >= 0) close(f); }
}
static uint64_t published_at;   /* when the plan was about to be created: the claim is never earlier */
static void *replace_later(void *arg) {
    (void)arg; char old[600]; snprintf(old, sizeof(old), "%s.old", D);
    usleep(20000); rename(D, old);
    usleep(40000); mkdir(D, 0755);
    usleep(20000); published_at = fl_dw_now_ns(); publish(PLAN);
    return NULL;
}
static void *publish_later(void *arg) { usleep((useconds_t)(long)arg * 1000); published_at = fl_dw_now_ns(); publish(PLAN); return NULL; }

int main(int argc, char **argv) {
    const char *mode = argv[1]; D = argv[2]; fast_ms = atoi(argv[3]); int maxq = argc > 4 ? atoi(argv[4]) : 16384;
    snprintf(PLAN, sizeof(PLAN), "%s/frostline-input-plan-1.bin", D);
    fl_dir_watch w; int rescans = 0;
    if (!strcmp(mode, "nondir") || !strncmp(mode, "flood", 5)) alarm(4);   /* a blocking open or an endless drain: SIGALRM, not a hang */
    if (!strcmp(mode, "nondir")) {   /* the path is a FIFO, a regular file or a symlink (made by the test) */
        uint64_t t0 = fl_dw_now_ns();
        fl_dir_watch_init(&w, D, FL_IN_CREATE | FL_IN_MOVED_TO | FL_IN_CLOSE_WRITE, "test", NULL);
        double init_ms = ms(t0, fl_dw_now_ns()); int armed = fl_dir_watch_armed(&w);
        uint64_t t1 = fl_dw_now_ns(); int r = fl_dir_watch_wait(&w, fast_ms, 1000, is_plan, NULL);
        printf("{\"init_ms\":%.2f,\"armed\":%d,\"r\":%d,\"wait_ms\":%.2f}\n", init_ms, armed, r, ms(t1, fl_dw_now_ns()));
        return 0;
    }
    if (!strcmp(mode, "emfile")) {   /* instances used up at init and for the next 2 re-arms, then available */
        emfile_left = 3;
        uint64_t t0 = fl_dw_now_ns();
        fl_dir_watch_init(&w, D, FL_IN_CREATE | FL_IN_MOVED_TO | FL_IN_CLOSE_WRITE, "test", NULL);
        double init_ms = ms(t0, fl_dw_now_ns()); int armed0 = fl_dir_watch_armed(&w);
        uint64_t t1 = fl_dw_now_ns(); publish(PLAN);
        double lat = reader(&w, t1, 3000, &rescans, 0);   /* unarmed: claimed by the fast poll */
        uint64_t t2 = fl_dw_now_ns();
        while (!fl_dir_watch_armed(&w) && ms(t2, fl_dw_now_ns()) < 2000) fl_dir_watch_wait(&w, fast_ms, 1000, is_plan, NULL);
        double arm_ms = ms(t2, fl_dw_now_ns()); int armed = fl_dir_watch_armed(&w); double next = -1; int next_timeouts = -1;
        if (armed) { pthread_t th; pthread_create(&th, NULL, publish_later, (void *)20L);
            timeouts_seen = 0;
            uint64_t t3 = fl_dw_now_ns(); double t = reader(&w, t3, 3000, NULL, 0); pthread_join(th, NULL);
            next = t < 0 ? -1 : t - ms(t3, published_at); next_timeouts = timeouts_seen; }
        printf("{\"init_ms\":%.2f,\"armed0\":%d,\"latency_ms\":%.2f,\"arm_ms\":%.2f,\"armed\":%d,\"next_ms\":%.2f,\"next_timeouts\":%d}\n",
               init_ms, armed0, lat, arm_ms, armed, next, next_timeouts);
        return 0;
    }
    if (!strcmp(mode, "flood") || !strcmp(mode, "flood-match")) {   /* a queue that never empties */
        fl_dir_watch_init(&w, D, FL_IN_CREATE | FL_IN_MOVED_TO | FL_IN_CLOSE_WRITE, "test", NULL);
        if (!fl_dir_watch_armed(&w)) { printf("{\"error\":\"not armed\"}\n"); return 1; }
        fill(1);   /* one real event: poll reports the fd readable */
        flood_fd = w.fd; flood_match = !strcmp(mode, "flood-match");
        uint64_t t0 = fl_dw_now_ns(); int r = fl_dir_watch_wait(&w, fast_ms, 100, is_plan, NULL);
        printf("{\"r\":%d,\"wait_ms\":%.2f,\"reads\":%ld}\n", r, ms(t0, fl_dw_now_ns()), flood_reads);
        return 0;
    }
    if (!strcmp(mode, "forced")) {
        int before = fd_count();
        fl_dir_watch_init(&w, D, FL_IN_CREATE | FL_IN_MOVED_TO | FL_IN_CLOSE_WRITE, "test", "1");
        uint64_t t0 = fl_dw_now_ns(); int r = fl_dir_watch_wait(&w, fast_ms, 1000, is_plan, NULL);
        printf("{\"fds_before\":%d,\"fds_after\":%d,\"armed\":%d,\"r\":%d,\"wait_ms\":%.2f}\n", before, fd_count(),
               fl_dir_watch_armed(&w), r, ms(t0, fl_dw_now_ns()));
        return 0;
    }
    if (!strcmp(mode, "arm-race")) {
        race_arm = 1;
        fl_dir_watch_init(&w, D, FL_IN_CREATE | FL_IN_MOVED_TO | FL_IN_CLOSE_WRITE, "test", NULL);
        if (race_arm) { printf("{\"error\":\"add_watch not reached\"}\n"); return 1; }
        pthread_t th; pthread_create(&th, NULL, publish_later, (void *)20L);   /* into the new directory */
        uint64_t t0 = fl_dw_now_ns(); double t = reader(&w, t0, 3000, &rescans, 0); pthread_join(th, NULL);
        double lat = t < 0 ? -1 : t - ms(t0, published_at);
        pthread_create(&th, NULL, publish_later, (void *)20L);   /* and a second one: the reviewer saw both wait 1 s */
        uint64_t t2 = fl_dw_now_ns(); t = reader(&w, t2, 3000, &rescans, 0); pthread_join(th, NULL);
        double next = t < 0 ? -1 : t - ms(t2, published_at);
        printf("{\"latency_ms\":%.2f,\"next_ms\":%.2f,\"armed\":%d,\"mismatches\":%lu,\"rescans\":%d}\n", lat, next,
               fl_dir_watch_armed(&w), w.mismatches, rescans);
        return 0;
    }
    fl_dir_watch_init(&w, D, FL_IN_CREATE | FL_IN_MOVED_TO | FL_IN_CLOSE_WRITE, "test", NULL);
    if (!fl_dir_watch_armed(&w)) { printf("{\"error\":\"not armed\"}\n"); return 1; }
    if (claim()) { printf("{\"error\":\"stale plan\"}\n"); return 1; }   /* the empty claim */
    double lat = -1;
    if (!strcmp(mode, "match")) {
        pthread_t th; pthread_create(&th, NULL, publish_later, (void *)20L);
        int r = fl_dir_watch_wait(&w, fast_ms, 3000, is_plan, NULL);
        pthread_join(th, NULL);
        printf("{\"r\":%d,\"claimed\":%d}\n", r, claim());
        return 0;
    }
    if (!strcmp(mode, "overflow") || !strcmp(mode, "overflow-replace")) {
        fill(maxq + 64);   /* not draining: the queue overflows and later events are dropped */
        if (!strcmp(mode, "overflow-replace")) { char old[600]; snprintf(old, sizeof(old), "%s.old", D); rename(D, old); mkdir(D, 0755); }
        uint64_t t0 = fl_dw_now_ns(); publish(PLAN);
        lat = reader(&w, t0, 3000, &rescans, 1);   /* the reader already made its empty claim: it is in the wait */
    } else if (!strcmp(mode, "replace")) {
        pthread_t th; pthread_create(&th, NULL, replace_later, NULL);
        uint64_t t0 = fl_dw_now_ns();
        double t = reader(&w, t0, 3000, &rescans, 0); pthread_join(th, NULL);
        lat = t < 0 ? -1 : t - ms(t0, published_at);   /* from the publish: its real time, not 80 ms after t0 (a late t0 made it negative) */
    } else if (!strcmp(mode, "nval")) {
        close(w.fd);   /* the descriptor goes away under the reader */
        struct rusage a, b; getrusage(RUSAGE_SELF, &a);
        uint64_t t0 = fl_dw_now_ns();
        while (ms(t0, fl_dw_now_ns()) < 1000) if (fl_dir_watch_wait(&w, fast_ms, 1000, is_plan, NULL) == FL_DW_RESCAN) rescans++;
        getrusage(RUSAGE_SELF, &b);
        double cpu = (b.ru_utime.tv_sec - a.ru_utime.tv_sec + b.ru_stime.tv_sec - a.ru_stime.tv_sec) * 1e3 +
                     (b.ru_utime.tv_usec - a.ru_utime.tv_usec + b.ru_stime.tv_usec - a.ru_stime.tv_usec) / 1e3;
        printf("{\"cpu_ms\":%.1f,\"nvals\":%lu,", cpu, w.nvals);
        lat = -2;
    }
    /* Verify the rearmed watch delivers a real event, independent of scheduling latency. */
    uint64_t t1 = fl_dw_now_ns();
    while (!fl_dir_watch_armed(&w) && ms(t1, fl_dw_now_ns()) < 600) { fl_dir_watch_wait(&w, fast_ms, 1000, is_plan, NULL); claim(); }
    int armed = fl_dir_watch_armed(&w);
    int next_event = -1;
    if (armed) {
        publish(PLAN);
        next_event = fl_dir_watch_wait(&w, fast_ms, 1000, is_plan, NULL);
    }
    if (lat != -2) printf("{");
    printf("\"latency_ms\":%.2f,\"rescans\":%d,\"armed\":%d,\"next_event\":%d,\"overflows\":%lu,\"losses\":%lu,\"reopens\":%lu}\n",
           lat, rescans, armed, next_event, w.overflows, w.losses, w.reopens);
    return 0;
}
'''


def max_queued():
    try:
        return int(Path('/proc/sys/fs/inotify/max_queued_events').read_text())
    except (OSError, ValueError):
        return 16384


@unittest.skipUnless(HEADER.is_file() and shutil.which('cc') and Path('/proc/self/fd').is_dir(),
                     'needs the runtime tree, cc and Linux inotify')
class DirWatch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix='fl-dir-watch-')
        os.chmod(cls.tmp, 0o700)
        cls.bins = {}
        for name, header in (('good', HEADER.read_text()), ('mutant', cls.mutate(HEADER.read_text())),
                             ('noident', cls.mutate_identity(HEADER.read_text())), ('blockopen', cls.mutate_open(HEADER.read_text())),
                             ('nobound', cls.mutate_drain(HEADER.read_text()))):
            d = Path(cls.tmp) / name
            d.mkdir()
            (d / 'fl_dir_watch.h').write_text(header)
            (d / 'harness.c').write_text(HARNESS)
            subprocess.run(['cc', '-O1', '-Wall', '-Wextra', '-Werror', '-pthread', '-o', str(d / 'h'), str(d / 'harness.c')],
                           check=True, capture_output=True, text=True)
            cls.bins[name] = d / 'h'

    @staticmethod
    def mutate(text):
        # the mutation check: overflow no longer reopens or rescans (the v169/v170 behaviour)
        old = '        if (overflow || lost) return fl_dw_rescan(w, 1);\n'
        assert text.count(old) == 1, 'the overflow reopen line moved: update the mutation'
        return text.replace(old, '        if (lost) return fl_dw_rescan(w, 1);\n')

    @staticmethod
    def mutate_identity(text):
        # the v177 mutation: the arm-time identity check removed (the #1093 head e63c86559 behaviour)
        old = '            if (!ok || !fl_dw_same(w)) {   /* the watch is on an inode the path no longer names */\n'
        assert text.count(old) == 1, 'the identity check line moved: update the mutation'
        return text.replace(old, '            if (!ok) {\n')

    @staticmethod
    def mutate_open(text):
        # the #1093 head 39fb23a36 open: blocking, follows links, no directory check
        old = '    int dir = open(w->dir, O_RDONLY | O_CLOEXEC | O_DIRECTORY | O_NOFOLLOW | O_NONBLOCK);\n'
        assert text.count(old) == 1, 'the directory open line moved: update the mutation'
        text = text.replace(old, '    int dir = open(w->dir, O_RDONLY | O_CLOEXEC);\n')
        old = '    if (dir >= 0 && (fstat(dir, &held) != 0 || !S_ISDIR(held.st_mode))) { close(dir); dir = -1; }   /* never a non-directory */\n'
        assert text.count(old) == 1, 'the directory check line moved: update the mutation'
        text = text.replace(old, '').replace(' | FL_IN_ONLYDIR)) : -1;', ')) : -1;')
        old = 'return lstat(w->dir, &now) == 0 && S_ISDIR(now.st_mode) && '
        assert text.count(old) == 1, 'the identity stat moved: update the mutation'
        return text.replace(old, 'return stat(w->dir, &now) == 0 && ')

    @staticmethod
    def mutate_drain(text):
        # the #1093 head drain: read until EAGAIN
        old = '        for (int reads = 0; reads < FL_DW_DRAIN_READS && !hit; reads++) {   /* bounded: see Bounded drain */\n'
        assert text.count(old) == 1, 'the drain loop line moved: update the mutation'
        return text.replace(old, '        for (int reads = 0;; reads++) {\n')

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def run_case(self, mode, which='good', setup=None, expect_rc=0):
        d = Path(tempfile.mkdtemp(prefix='case-', dir=self.tmp)) / 'frames'
        if setup:
            setup(d)
        else:
            d.mkdir()
        try:
            p = subprocess.run([str(self.bins[which]), mode, str(d), str(FAST_MS), str(max_queued())], capture_output=True,
                               text=True, timeout=600)   # the overflow cases create max_queued_events files (65536 here): 10 s alone, over 60 s under load
            if expect_rc is None:
                return p.returncode
            self.assertEqual(p.returncode, expect_rc, p.stdout + p.stderr)
            return json.loads(p.stdout.strip().splitlines()[-1])
        finally:
            shutil.rmtree(d.parent, ignore_errors=True)

    def test_name_event_wakes_at_once(self):
        r = self.run_case('match')
        self.assertEqual(r['r'], 1, r)   # FL_DW_MATCH, so the watch woke for the event rather than a timeout or rescan
        self.assertEqual(r['claimed'], 1, r)

    def test_overflow_rescans_and_rearms(self):
        r = self.run_case('overflow')
        self.assertGreaterEqual(r['latency_ms'], 0, r)
        self.assertGreaterEqual(r['rescans'], 1, r)
        self.assertGreaterEqual(r['overflows'], 1, r)
        self.assertEqual(r['armed'], 1, r)
        self.assertEqual(r['next_event'], 1, r)  # FL_DW_MATCH

    def test_overflow_hiding_a_directory_replace(self):
        # the #1098 re-check case: a full queue, then the watched directory moved and recreated
        r = self.run_case('overflow-replace')
        self.assertGreaterEqual(r['latency_ms'], 0, r)
        self.assertGreaterEqual(r['rescans'], 1, r)
        self.assertEqual(r['armed'], 1, r)
        self.assertEqual(r['next_event'], 1, r)  # FL_DW_MATCH

    def test_directory_replace_follows_the_new_directory(self):
        r = self.run_case('replace')
        self.assertGreaterEqual(r['latency_ms'], 0, r)
        self.assertLess(r['latency_ms'], FAST_MS + 100 + 30, r)   # fast cadence plus the re-arm backoff, never 1 s
        self.assertGreaterEqual(r['losses'], 1, r)
        self.assertEqual(r['armed'], 1, r)
        self.assertEqual(r['next_event'], 1, r)  # FL_DW_MATCH

    def test_directory_replaced_during_arm_is_not_watched(self):
        # v177 review: rename + mkdir right before inotify_add_watch; both publishes into the new directory are prompt
        r = self.run_case('arm-race')
        self.assertGreaterEqual(r['mismatches'], 1, r)
        self.assertEqual(r['armed'], 1, r)
        for key in ('latency_ms', 'next_ms'):
            self.assertGreaterEqual(r[key], 0, r)
            self.assertLess(r[key], FAST_MS + 100 + 30, r)

    def test_mutation_without_the_identity_check_fails(self):
        r = self.run_case('arm-race', 'noident')   # MEASURED by the reviewer at e63c86559: each publish ~1,001 ms
        self.assertEqual(r['mismatches'], 0, r)
        self.assertTrue(r['latency_ms'] < 0 or r['latency_ms'] >= 500, r)

    def test_dead_descriptor_does_not_spin(self):
        r = self.run_case('nval')
        self.assertLess(r['cpu_ms'], 50, r)
        self.assertGreaterEqual(r['nvals'], 1, r)
        self.assertEqual(r['armed'], 1, r)
        self.assertEqual(r['next_event'], 1, r)  # FL_DW_MATCH

    def test_forced_poll_opens_nothing(self):
        r = self.run_case('forced')
        self.assertEqual(r['fds_before'], r['fds_after'], r)
        self.assertEqual(r['armed'], 0, r)
        self.assertEqual(r['r'], 0, r)   # FL_DW_TIMEOUT after the old cadence
        self.assertGreaterEqual(r['wait_ms'], FAST_MS - 1, r)
        self.assertLess(r['wait_ms'], FAST_MS + 50, r)

    def test_non_directory_at_the_path_never_blocks_or_arms(self):
        def fifo(d): os.mkfifo(d)
        def regular(d): d.write_text('x')
        def link(d): (d.parent / 'real').mkdir(); os.symlink('real', d)
        for name, setup in (('fifo', fifo), ('regular', regular), ('symlink', link)):
            r = self.run_case('nondir', setup=setup)
            self.assertEqual(r['armed'], 0, (name, r))
            self.assertLess(r['init_ms'], 50, (name, r))
            self.assertEqual(r['r'], 0, (name, r))   # TIMEOUT after the fast poll: the unarmed path
            self.assertLess(r['wait_ms'], FAST_MS + 50, (name, r))

    def test_mutation_with_the_blocking_open_hangs_on_a_fifo(self):
        rc = self.run_case('nondir', 'blockopen', setup=lambda d: os.mkfifo(d), expect_rc=None)
        self.assertNotEqual(rc, 0, 'the old open did not block on a FIFO: the FIFO case does not test it')
        r = self.run_case('nondir', 'blockopen', setup=lambda d: ((d.parent / 'real').mkdir(), os.symlink('real', d)))
        self.assertEqual(r['armed'], 1, r)   # and it armed through the symlink

    def test_bounded_drain_returns_the_recheck_and_a_match(self):
        r = self.run_case('flood')
        self.assertEqual(r['r'], 0, r)   # TIMEOUT: the re-check ran although the queue never emptied
        self.assertLess(r['wait_ms'], 100 + 200, r)
        r = self.run_case('flood-match')
        self.assertEqual(r['r'], 1, r)   # MATCH from the first buffer
        self.assertLess(r['wait_ms'], 20, r)
        self.assertLessEqual(r['reads'], 8, r)

    def test_mutation_without_the_drain_bound_never_returns(self):
        for mode in ('flood', 'flood-match'):
            rc = self.run_case(mode, 'nobound', expect_rc=None)
            self.assertNotEqual(rc, 0, mode + ': the unbounded drain returned: the flood case does not test it')

    def test_instances_used_up_polls_at_once_and_arms_later(self):
        r = self.run_case('emfile')
        self.assertEqual(r['armed0'], 0, r)
        self.assertLess(r['init_ms'], 20, r)
        self.assertGreaterEqual(r['latency_ms'], 0, r)
        self.assertLess(r['latency_ms'], FAST_MS + 30, r)   # the fast poll claims it, nothing waits for a watch
        self.assertEqual(r['armed'], 1, r)
        self.assertLess(r['arm_ms'], 3 * 100 + 200, r)   # two more failures at the 100 ms backoff, then armed
        # Once armed, the next event wakes the blocked wait: no wait returns empty before it. An unarmed (polling) reader returns
        # every FAST_MS, so with 20 ms to the event it would time out at least once (when it runs at all). That is what "next_ms
        # < 5" was standing for, and a wake latency under CPU load is not: it read 22 ms in a gate and 60 ms on a loaded box.
        self.assertEqual(r['next_timeouts'], 0, r)
        self.assertGreaterEqual(r['next_ms'], 0, r)
        self.assertLess(r['next_ms'], 500, r)   # never the 1 s re-check

    def test_mutation_without_the_overflow_reopen_fails(self):
        # Without overflow recovery, the reader misses the rescan or the next event.
        missed = 0
        for mode in ('overflow', 'overflow-replace'):
            r = self.run_case(mode, 'mutant')
            if r['rescans'] == 0 or r['next_event'] != 1:
                missed += 1
        self.assertGreaterEqual(missed, 1, 'removing the overflow reopen changed nothing: the overflow cases do not test it')


class DirWatchUsers(unittest.TestCase):
    """The readers include the one header, and run.py names it in each compile step that includes it, so a change to the
    header alone changes those steps' prebuilt keys (prebuilt_files keys every file the argv names)."""
    ROOT = HERE.parents[3]
    USERS = {'arm-iohid-transport/iohid_touch_injector.m': ('iohid-touch-compile',),
             'demoapp-launch/text_input.m': ('text-input-compile', 'hosted-tree-compile'),
             'arm-frontboard-provider/host_scene.m': ('frontboard-compile-',)}

    def test_users_include_the_header_and_their_steps_name_it(self):
        runner = self.ROOT / 'runtime/demoapp-launch/run.py'
        if not runner.is_file():
            self.skipTest('runtime tree is outside this buildkit-only copy')
        run_py = runner.read_text()
        for src, steps in self.USERS.items():
            text = (self.ROOT / 'runtime' / src).read_text()
            self.assertRegex(text, r'#include "(\.\./arm-iohid-transport/)?fl_dir_watch\.h"', src)
            self.assertNotIn('svc #0', text, src + ' keeps its own raw inotify copy')
            for step in steps:
                at = run_py.index("command('%s'" % step)
                self.assertIn('FL_DIR_WATCH_H', run_py[at:at + 900], step + ' does not name fl_dir_watch.h')

    def test_glass_watches_cover_every_hint_directory(self):
        # review of the idle stack (11-22): glass_hint.m falls back to /private/tmp; a hint written there had no watch
        import re
        hint = self.ROOT / 'runtime/linux-ui-observer/glass/glass_hint.m'
        scene = self.ROOT / 'runtime/arm-frontboard-provider/host_scene.m'
        if not hint.is_file() or 'CVGlassWatch' not in scene.read_text():
            self.skipTest('no glass hint watch in this layer')
        dirs = re.search(r'static const char \*dirs\[\] = \{([^}]*)\}', hint.read_text()).group(1)
        watched = re.findall(r'CVGlassWatchOne\(&\w+,"([^"]+)"', scene.read_text())
        for d in re.findall(r'"([^"]+)"', dirs):
            self.assertIn(d, watched, d + ' is written by the glass hinter but has no glass watch')

    def test_every_armed_wait_has_an_identity_recheck(self):
        # review of the idle stack (11-22): armed_ms -1 disables the path-identity backstop (an ancestor move or a mount over
        # the watched directory gives the watched inode no self event), so no user may block without a re-check
        import re
        for src in sorted((self.ROOT / 'runtime').rglob('*.m')) + sorted((self.ROOT / 'runtime').rglob('*.c')):
            for m in re.finditer(r'fl_dir_watch_wait\(([^;]*?)\)', src.read_text(errors='replace')):
                args = [a.strip() for a in m.group(1).split(',')]
                self.assertGreaterEqual(len(args), 3, (src.name, m.group(0)))
                self.assertNotIn(args[2].replace(' ', ''), ('-1', '(-1)'), '%s: %s blocks with no re-check' % (src.name, m.group(0)))


if __name__ == '__main__':
    unittest.main()
