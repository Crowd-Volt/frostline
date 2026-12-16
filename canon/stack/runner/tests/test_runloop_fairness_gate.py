"""Host tests (ASan/UBSan, with mutation checks) for the run-loop fairness gate (bsky-sheet, 12-16):
runtime/linux-ui-observer/fl_runloop_fairness_gate.h (the decision) and how runloop_fairness.m uses it.

1. Decision: a polling turn forces BeforeWaiting only once no BeforeWaiting ran for the threshold, and then only while the main
   dispatch queue holds no work. A due turn that finds work waits; the queue is read again at most once per recheck; after the
   cap the turn runs anyway. A natural BeforeWaiting restarts the clock and ends a wait.
2. The Bluesky date-sheet order: the sheet's first presented height is queued for React Native's event beat while the rest of
   the burst is still on the main queue. The beat (a BeforeWaiting observer) must not run until that work has drained.
   Without the gate it ran in the middle of the burst (MEASURED lab 4: the sheet stuck in 8 of 20 runs; 0 of 20 with the gate).
3. Mutation: removing each part of the gate in a copy of the header makes the test program fail.
4. runloop_fairness.m: frl_poll_due and frl_idle_turn go through the header, and the queue test reads the main queue's
   wake-up port (_dispatch_get_main_queue_port_4CF) with MACH_PORT_RECEIVE_STATUS.
On a lab only: Bluesky's date sheet presents in full (bsky-sheet report)."""
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
OBS = REPO / 'runtime' / 'linux-ui-observer'
HEADER = OBS / 'fl_runloop_fairness_gate.h'
APP = OBS / 'runloop_fairness.m'

DECISION = r'''
#include <stdio.h>
#include "fl_runloop_fairness_gate.h"
static int failed, queue, reads;
#define EXPECT(got, want) do { long g_ = (long)(got); if (g_ != (long)(want)) { printf("line %d: %ld, want %ld\n", __LINE__, g_, (long)(want)); failed = 1; } } while (0)
static int waiting(void *ctx) { (void)ctx; reads++; return queue; }
enum { T = 16, R = 1, C = 100 };   /* threshold, recheck, cap (ms) */
static int poll_at(fl_frl_gate *g, uint64_t now) { return fl_frl_poll(g, now, T, R, C, waiting, 0); }
int main(void) {
    fl_frl_gate g = {0};
    fl_frl_natural(&g, 1000);
    queue = 0; reads = 0;
    EXPECT(poll_at(&g, 1010), 0);            /* not due: no queue read */
    EXPECT(reads, 0);
    EXPECT(poll_at(&g, 1016), 1);            /* due, queue empty: forced */
    EXPECT(reads, 1);
    EXPECT(g.forced, 1);
    EXPECT(poll_at(&g, 1020), 0);            /* the clock restarted at the forced turn */
    queue = 1; reads = 0;
    EXPECT(poll_at(&g, 1032), 0);            /* due, queue holds work: wait */
    EXPECT(reads, 1);
    EXPECT(g.deferred, 1);
    EXPECT(poll_at(&g, 1032), 0);            /* same instant: no second read before the recheck */
    EXPECT(reads, 1);
    EXPECT(poll_at(&g, 1033), 0);            /* recheck: still work */
    EXPECT(reads, 2);
    queue = 0;
    EXPECT(poll_at(&g, 1034), 1);            /* drained: the next polling turn runs the observers */
    EXPECT(g.max_wait, 2);
    EXPECT(g.wait_since, 0);
    /* a queue that never drains: runs at the cap, not later, and the next wait starts fresh */
    queue = 1;
    EXPECT(poll_at(&g, 1050), 0);
    for (uint64_t t = 1051; t < 1150; t++) EXPECT(poll_at(&g, t), 0);
    EXPECT(poll_at(&g, 1150), 1);
    EXPECT(g.capped, 1);
    EXPECT(g.max_wait, 100);
    /* a natural BeforeWaiting ends a wait and restarts the clock */
    EXPECT(poll_at(&g, 1170), 0);
    EXPECT(g.wait_since, 1170);
    fl_frl_natural(&g, 1175);
    EXPECT(g.wait_since, 0);
    queue = 0;
    EXPECT(poll_at(&g, 1180), 0);
    EXPECT(poll_at(&g, 1191), 1);
    /* the Bluesky order: the beat must not run while the burst's blocks are queued, and runs once they drained */
    fl_frl_gate b = {0}; int beat_ran_with_work_queued = 0, beat_after_drain = 0;
    fl_frl_natural(&b, 0);
    for (uint64_t t = 1; t <= 60; t++) {   /* a 60 ms burst; its main-queue blocks drain at 40 ms */
        queue = t < 40;
        if (poll_at(&b, t)) { if (queue) beat_ran_with_work_queued = 1; else if (!beat_after_drain) beat_after_drain = (int)t; }
    }
    EXPECT(beat_ran_with_work_queued, 0);
    EXPECT(beat_after_drain, 40);
    if (!failed) printf("decision ok\n");
    return failed;
}
'''

HEADER_MUTATIONS = [
    ('else if (!queue_waiting(ctx)) run = 1;', 'else run = 1;'),                                          # no queue gate
    ('if (now - g->last_bw < threshold) return 0;', ''),                                                  # no threshold
    ('if (g->wait_since && now - g->wait_since >= cap) { run = 1; g->capped++; }', 'if (0) { }'),         # no cap
    ('else if (g->wait_since && now < g->next_check) return 0;', ''),                                     # no recheck floor
    ('g->last_bw = now; g->wait_since = 0; g->next_check = 0;\n}', 'g->last_bw = now; g->next_check = 0;\n}'),   # natural keeps a wait
    ('g->next_check = now + recheck; g->deferred++;', 'g->deferred++;'),                                  # recheck never set
]


def cc():
    return shutil.which('cc') or shutil.which('gcc') or shutil.which('clang')


def build_and_run(test, header_dir, program):
    c = cc()
    if not c:
        test.skipTest('no host C compiler')
    with tempfile.TemporaryDirectory() as d:
        src, exe = Path(d) / 't.c', Path(d) / 't'
        src.write_text(program)
        b = subprocess.run([c, '-std=gnu11', '-Wall', '-Wextra', '-Werror', '-Wno-unused-parameter', '-g', '-fsanitize=address,undefined',
                            '-fno-sanitize-recover=all', '-I', str(header_dir), str(src), '-o', str(exe)],
                           capture_output=True, text=True)
        test.assertEqual(b.returncode, 0, b.stderr)
        return subprocess.run([str(exe)], capture_output=True, text=True, timeout=60, env={'PATH': '/usr/bin:/bin'})


class Decision(unittest.TestCase):
    def test_header(self):
        r = build_and_run(self, OBS, DECISION)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('decision ok', r.stdout)

    def test_header_mutations_fail(self):
        src = HEADER.read_text()
        for old, new in HEADER_MUTATIONS:
            with self.subTest(mutation=new or old):
                self.assertEqual(src.count(old), 1, old)
                with tempfile.TemporaryDirectory() as d:
                    (Path(d) / HEADER.name).write_text(src.replace(old, new))
                    r = build_and_run(self, d, DECISION)
                    self.assertNotEqual(r.returncode, 0, 'mutation survived: ' + (new or old))


class Source(unittest.TestCase):
    def setUp(self):
        self.src = APP.read_text()

    def body(self, head):
        start = self.src.index(head)
        return self.src[start:self.src.index('\n}\n', start) + 3]

    def test_turns_go_through_the_gate(self):
        self.assertIn('#include "fl_runloop_fairness_gate.h"', self.src)
        self.assertIn('fl_frl_poll(&frl_gate, now, frl_threshold, frl_recheck, frl_cap, frl_queue_waiting, NULL)',
                      self.body('int frl_poll_due(void *rl) {'))
        self.assertIn('fl_frl_natural(&frl_gate, ', self.body('void frl_idle_turn(void *rl) {'))
        self.assertNotIn('frl_last_bw', self.src)   # one clock: the gate's

    def test_queue_read_is_the_main_queue_port(self):
        body = self.body('static int frl_queue_waiting(void *unused) {')
        self.assertIn('MACH_PORT_RECEIVE_STATUS', body)
        self.assertIn('st.mps_msgcount > 0', body)
        self.assertIn('dlsym(RTLD_DEFAULT, "_dispatch_get_main_queue_port_4CF")', self.src)


if __name__ == '__main__':
    unittest.main()
