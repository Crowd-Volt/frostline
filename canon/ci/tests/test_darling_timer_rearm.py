"""D254 (series 0235, was 0241 on #1096): the darlingserver host timer never ends up later than the earliest queued Mach timer.

The duct-tape timer queue (timer_call.c) and the host timerfd hook (server.cpp dtape_hook_timer_arm) are modelled in a small C
harness: a queue under its own lock, the hook's exact arm rules (override, same-deadline skip, `_timerPending`) under the timer
lock, an epoll fire that clears pending, and the fired handler. Each operation runs in its own thread, one critical section per
step, and a scheduler runs EVERY interleaving of the steps. At the end the invariant must hold: queue empty, or the host timer
armed (pending) at or before the earliest queued deadline. A later armed deadline is LATE; a disarmed or consumed timer with a
queued call is LOST (the call never fires; a thread in usleep sleeps forever).

Two orderings:
  0 snapshot  D254 as first posted (#1096 43ca464ea): timer_queue_assign arms before insertion; dtape_timer_fired overrides
              with the deadline timer_queue_expire returned after it dropped the queue lock.
  1 queue     the revised 0235 (upstream darlingserver 0dec1ec8): an insertion arms after it is queued, under the queue lock,
              override false; the fired handler re-arms under the queue lock from the queue's actual head.
Ordering 0 must show the #1096 review race (so the harness can see it); ordering 1 must never be late or lost. The last test
ties the model to the series: it reads the 0235 patch and checks the shipped code has ordering 1 and the hook rules modelled.
"""
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[3]
PATCH = REPO / 'canon/darling/series/0235-D254-timer-cancel-never-rearms.patch'
CC = shutil.which('cc')

HARNESS = r'''
#include <pthread.h>
#include <sched.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define NONE UINT64_MAX
#define MAXQ 16
#define MAXSTEPS 4
#define MAXP 3

static pthread_mutex_t qlock = PTHREAD_MUTEX_INITIALIZER;   /* the timer queue's lock_data */
static pthread_mutex_t tlock = PTHREAD_MUTEX_INITIALIZER;   /* server._timerLock */
static uint64_t q[MAXQ];
static int qn;
static uint64_t cur;        /* server._currentTimerDeadline (0 = disarmed) */
static bool pending;        /* server._timerPending */
static uint64_t now;
static int ordering;        /* 0 snapshot, 1 queue */
static int cancel_rearm;    /* DARLING_TIMER_CANCEL_REARM=1 */

static uint64_t q_head(void) {
    uint64_t h = NONE;
    for (int i = 0; i < qn; i++) if (q[i] < h) h = q[i];
    return h;
}
static void q_insert(uint64_t d) { if (qn < MAXQ) q[qn++] = d; }
static void q_remove(uint64_t d) {
    for (int i = 0; i < qn; i++) if (q[i] == d) { q[i] = q[--qn]; return; }
}
static uint64_t q_expire(uint64_t t) {   /* timer_queue_expire_with_options: run every call due at t, return the head */
    for (int i = 0; i < qn;) { if (q[i] <= t) q[i] = q[--qn]; else i++; }
    return q_head();
}

/* server.cpp dtape_hook_timer_arm with D254 (device-to-host time mapping is the identity here) */
static void hook_arm(uint64_t d, bool override) {
    if (d == NONE) d = 0;
    pthread_mutex_lock(&tlock);
    if (!override && cur != 0 && d >= cur) goto out;
    if (d == cur && (d == 0 || pending)) goto out;
    cur = d;
    pending = d != 0;
out:
    pthread_mutex_unlock(&tlock);
}

/* the epoll loop: an armed timerfd whose deadline has passed is read; pending is cleared and dtape_timer_fired is queued */
static bool epoll_fire(void) {
    bool fired = false;
    pthread_mutex_lock(&tlock);
    if (pending && cur <= now) { pending = false; fired = true; }
    pthread_mutex_unlock(&tlock);
    return fired;
}

enum kind { INSERT, TIMER, CANCEL };
struct proc {
    enum kind kind;
    uint64_t arg;       /* INSERT/CANCEL: the deadline; TIMER: the time the clock advances to */
    int id, nsteps;
    bool fired;
    uint64_t snapshot;  /* ordering 0: what timer_queue_expire returned */
    pthread_t th;
};

static void step(struct proc *p, int i) {
    switch (p->kind) {
    case INSERT:
        if (ordering == 0) {
            if (i == 0) hook_arm(p->arg, false);                    /* timer_queue_assign, before insertion */
            else { pthread_mutex_lock(&qlock); q_insert(p->arg); pthread_mutex_unlock(&qlock); }
        } else {                                                    /* timer_call_entry_enqueue_deadline */
            pthread_mutex_lock(&qlock); q_insert(p->arg); hook_arm(q_head(), false); pthread_mutex_unlock(&qlock);
        }
        break;
    case TIMER:
        if (i == 0) { now = p->arg; p->fired = epoll_fire(); break; }
        if (!p->fired) break;
        if (i == 1) {                                               /* dtape_timer_fired: timer_queue_expire */
            pthread_mutex_lock(&qlock); p->snapshot = q_expire(now); pthread_mutex_unlock(&qlock);
        } else if (ordering == 0) {
            hook_arm(p->snapshot, true);                            /* override with the snapshot */
        } else {                                                    /* dtape_timer_queue_rearm */
            pthread_mutex_lock(&qlock); hook_arm(q_head(), true); pthread_mutex_unlock(&qlock);
        }
        break;
    case CANCEL:                                                    /* timer_call_cancel: dequeue, then the cancel hook */
        pthread_mutex_lock(&qlock);
        if (i == 0) q_remove(p->arg);
        else if (cancel_rearm) hook_arm(q_head(), true);
        pthread_mutex_unlock(&qlock);
        break;
    }
}

/* the scheduler: one step at a time, in the order of the schedule; free = threads race without it */
static pthread_mutex_t sm = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t sc = PTHREAD_COND_INITIALIZER;
static int turn = -1;
static bool gated;

static void *run(void *a) {
    struct proc *p = a;
    for (int i = 0; i < p->nsteps; i++) {
        if (gated) {
            pthread_mutex_lock(&sm);
            while (turn != p->id) pthread_cond_wait(&sc, &sm);
            pthread_mutex_unlock(&sm);
        } else if (rand() & 1) sched_yield();
        step(p, i);
        if (gated) {
            pthread_mutex_lock(&sm);
            turn = -1;
            pthread_cond_broadcast(&sc);
            pthread_mutex_unlock(&sm);
        }
    }
    return NULL;
}

struct scenario {
    const char *name;
    uint64_t init_q[4]; int init_n;
    uint64_t init_cur; bool init_pending; uint64_t init_now;
    int np; enum kind kinds[MAXP]; uint64_t args[MAXP];
};

static const struct scenario scenarios[] = {
    /* #1096 review: a call inserted after timer_queue_expire's snapshot, earlier than the snapshot */
    { "insert-vs-expiry", {100, 500}, 2, 100, true, 99, 2, {TIMER, INSERT}, {100, 200} },
    /* upstream 0dec1ec8: a short deadline armed before its call is queued fires and is consumed without it */
    { "short-deadline-before-insert", {0}, 0, 0, false, 0, 2, {INSERT, TIMER}, {50, 50} },
    /* the expiry leaves the queue empty (the snapshot disarms) while a call is inserted */
    { "insert-vs-expiry-to-empty", {100}, 1, 100, true, 99, 2, {TIMER, INSERT}, {100, 300} },
    /* D254's cancel (no re-arm unless the switch) with an insertion and an expiry */
    { "cancel-insert-expiry", {100, 300, 500}, 3, 100, true, 99, 3, {CANCEL, INSERT, TIMER}, {100, 200, 150} },
    /* two insertions racing one expiry */
    { "two-inserts-vs-expiry", {100, 900}, 2, 100, true, 99, 3, {TIMER, INSERT, INSERT}, {100, 400, 250} },
};

static int nsteps_of(enum kind k) { return k == INSERT ? (ordering == 0 ? 2 : 1) : k == TIMER ? 3 : 2; }

static struct proc procs[MAXP];
static int late, lost, schedules;
static char first_bad[64];

static void setup(const struct scenario *s) {
    qn = 0;
    for (int i = 0; i < s->init_n; i++) q_insert(s->init_q[i]);
    cur = s->init_cur; pending = s->init_pending; now = s->init_now;
    for (int i = 0; i < s->np; i++) {
        memset(&procs[i], 0, sizeof procs[i]);
        procs[i].kind = s->kinds[i]; procs[i].arg = s->args[i]; procs[i].id = i; procs[i].nsteps = nsteps_of(s->kinds[i]);
    }
}

/* the end state, after every thread finished (no fired handler is left to run) */
static int verdict(void) {
    uint64_t h = q_head();
    if (h == NONE) return 0;
    if (!pending || cur == 0) return 2;   /* lost */
    if (cur > h) return 1;                /* late */
    return 0;
}

static void tally(const char *order) {
    int v = verdict();
    schedules++;
    if (v == 1) late++;
    if (v == 2) lost++;
    if (v && !first_bad[0]) snprintf(first_bad, sizeof first_bad, "%s", order);
}

static void run_schedule(const struct scenario *s, const int *order, int len) {
    char text[64];
    setup(s);
    gated = true;
    for (int i = 0; i < s->np; i++) pthread_create(&procs[i].th, NULL, run, &procs[i]);
    for (int k = 0; k < len; k++) {
        pthread_mutex_lock(&sm);
        turn = order[k];
        pthread_cond_broadcast(&sc);
        while (turn != -1) pthread_cond_wait(&sc, &sm);
        pthread_mutex_unlock(&sm);
        text[k] = (char)('A' + order[k]);
    }
    text[len] = 0;
    for (int i = 0; i < s->np; i++) pthread_join(procs[i].th, NULL);
    tally(text);
}

/* every interleaving: each process's steps stay in order */
static void enumerate(const struct scenario *s, int *order, int len, int total, int *left) {
    if (len == total) { run_schedule(s, order, total); return; }
    for (int p = 0; p < s->np; p++) {
        if (!left[p]) continue;
        left[p]--; order[len] = p;
        enumerate(s, order, len + 1, total, left);
        left[p]++;
    }
}

int main(int argc, char **argv) {
    if (argc < 3) { fprintf(stderr, "usage: harness enumerate|free ORDERING [CANCEL_REARM] [ITERATIONS]\n"); return 64; }
    ordering = atoi(argv[2]);
    cancel_rearm = argc > 3 ? atoi(argv[3]) : 0;
    int iterations = argc > 4 ? atoi(argv[4]) : 2000;
    srand(1096);
    for (size_t n = 0; n < sizeof scenarios / sizeof scenarios[0]; n++) {
        const struct scenario *s = &scenarios[n];
        late = lost = schedules = 0; first_bad[0] = 0;
        if (!strcmp(argv[1], "enumerate")) {
            int order[MAXP * MAXSTEPS], left[MAXP], total = 0;
            for (int i = 0; i < s->np; i++) { left[i] = nsteps_of(s->kinds[i]); total += left[i]; }
            enumerate(s, order, 0, total, left);
        } else {
            gated = false;
            for (int it = 0; it < iterations; it++) {
                setup(s);
                for (int i = 0; i < s->np; i++) pthread_create(&procs[i].th, NULL, run, &procs[i]);
                for (int i = 0; i < s->np; i++) pthread_join(procs[i].th, NULL);
                tally("free");
            }
        }
        printf("%s schedules=%d late=%d lost=%d first=%s\n", s->name, schedules, late, lost, first_bad[0] ? first_bad : "-");
    }
    return 0;
}
'''


def added_side(patch_text, path):
    """The new side (context and added lines) of every hunk of one file in a patch, joined; each hunk starts `@@ <function>`."""
    out, on, in_hunk = [], False, False
    for line in patch_text.splitlines():
        if line.startswith('diff --git '):
            on, in_hunk = line.endswith(' b/' + path), False
            continue
        if not on:
            continue
        if line.startswith('@@'):
            in_hunk = True
            out.append('@@ ' + line.split('@@')[-1].strip())   # the function git names for the hunk
            continue
        if in_hunk and line[:1] in (' ', '+') and not line.startswith('+++'):
            out.append(line[1:])
    return '\n'.join(out)


def body(text, signature):
    """The body of the C function whose definition starts with SIGNATURE, up to its closing brace at column 0."""
    d = re.compile('^' + re.escape(signature), re.M).search(text)   # a definition line, not a `@@ <function>` hunk line
    if not d:
        return None
    m = re.compile(r'^}', re.M).search(text, d.start())
    return text[d.start():m.end()] if m else None


@unittest.skipUnless(CC, 'requires a C compiler')
class TimerRearmOrdering(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        work = tempfile.TemporaryDirectory()
        cls.addClassCleanup(work.cleanup)
        src = Path(work.name) / 'timer_rearm.c'
        src.write_text(HARNESS)
        cls.exe = Path(work.name) / 'timer_rearm'
        subprocess.run([CC, '-O1', '-Wall', '-Werror', '-pthread', str(src), '-o', str(cls.exe)],
                       check=True, capture_output=True, timeout=60)

    def harness(self, *argv):
        r = subprocess.run([str(self.exe), *map(str, argv)], text=True, capture_output=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        got = {}
        for line in r.stdout.splitlines():
            name, *fields = line.split()
            got[name] = dict(f.split('=', 1) for f in fields)
        self.assertEqual(len(got), 5, r.stdout)
        return got

    def test_queue_lock_ordering_is_never_late_or_lost_in_any_interleaving(self):
        for cancel_rearm in (0, 1):
            for name, f in self.harness('enumerate', 1, cancel_rearm).items():
                with self.subTest(scenario=name, cancel_rearm=cancel_rearm):
                    self.assertGreater(int(f['schedules']), 1)
                    self.assertEqual((f['late'], f['lost']), ('0', '0'), 'first bad schedule %s' % f['first'])

    def test_snapshot_ordering_shows_the_review_race(self):
        # the harness must be able to see the race: D254 as first posted loses or delays the inserted call
        got = self.harness('enumerate', 0, 0)
        self.assertGreater(int(got['insert-vs-expiry']['late']), 0, got)
        self.assertGreater(int(got['short-deadline-before-insert']['lost']), 0, got)
        self.assertGreater(int(got['insert-vs-expiry-to-empty']['lost']), 0, got)

    def test_queue_lock_ordering_with_free_running_threads(self):
        for name, f in self.harness('free', 1, 0, 500).items():
            with self.subTest(scenario=name):
                self.assertEqual((f['late'], f['lost']), ('0', '0'))

    @unittest.skipUnless(PATCH.is_file(), 'the Darling series is not in this tree')
    def test_series_patch_has_the_queue_lock_ordering(self):
        text = PATCH.read_text()
        timer = added_side(text, 'src/external/darlingserver/duct-tape/src/timer.c')
        call = added_side(text, 'src/external/darlingserver/duct-tape/xnu/osfmk/kern/timer_call.c')
        server = added_side(text, 'src/external/darlingserver/src/server.cpp')

        assign = body(timer, 'mpqueue_head_t* timer_queue_assign(uint64_t deadline) {')
        self.assertIsNotNone(assign, 'the patch must change timer_queue_assign (base darlingserver arms there, before insertion)')
        self.assertNotIn('timer_arm', assign)                     # no arm before insertion
        fired = body(timer, 'void dtape_timer_fired(void) {')
        self.assertIsNotNone(fired)
        self.assertNotRegex(fired, r'timer_arm\(\s*next_deadline')  # no override from the snapshot
        self.assertRegex(fired, r'dtape_timer_queue_rearm\(&timer_queue\);\s*\n}')

        # timer_call_entry_enqueue_deadline: after the head (thead) is taken from the queue with the call in it
        self.assertRegex(call, r'@@ timer_call_entry_enqueue_deadline\(\n[^@]*'
                               r'new_mpqueue->earliest_soft_deadline = thead->[^\n]*\n\n#ifdef __DARLING__\n[^@]*?'
                               r'\tdtape_timer_arm_locked\(thead->tc_pqlink\.deadline, false\);\n#endif\n\n\tif \(old_mpqueue\) \{')
        rearm = body(call, 'dtape_timer_queue_rearm(')
        self.assertIsNotNone(rearm)
        self.assertRegex(rearm, r'timer_queue_lock_spin\(queue\);[\s\S]*priority_queue_min[\s\S]*'
                                r'dtape_timer_arm_locked\([^;]*, true\);\s*timer_queue_unlock\(queue\);')

        # the arm rules the harness models, as D254 ships them in the hook (the override rule above them is base darlingserver)
        self.assertIn('if (deadline_ns == server._currentTimerDeadline && (deadline_ns == 0 || server._timerPending)) {', server)
        self.assertIn('server._timerPending = deadline_ns != 0;', server)


if __name__ == '__main__':
    unittest.main()
