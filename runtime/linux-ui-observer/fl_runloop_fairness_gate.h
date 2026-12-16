/* fl_runloop_fairness_gate.h: when runloop_fairness.m forces the main run loop's BeforeWaiting observers on a polling turn.
 * Plain C, so a host test drives it (canon/stack/runner/tests/test_runloop_fairness_gate.py).
 *
 * A forced turn is due once no BeforeWaiting ran for the threshold (16 ms, one 60 Hz frame). It then also waits while the main
 * dispatch queue holds work: a device's loop reaches BeforeWaiting only on its way to sleep, after the main-queue blocks queued
 * in the same burst have run, and frameworks deliver on that. React Native's event beat (a BeforeWaiting observer) flushes
 * queued native events to JS; forced while the queue still held the rest of a burst, it handed JS a sheet's first,
 * intermediate height, and Bluesky's date sheet stuck half presented (MEASURED lab 4, 8 of 20 runs; 0 of 20 with the gate).
 * While it waits, the queue is read again at most once per recheck, so a busy queue does not turn every polling turn into
 * a port query. After the cap it runs anyway: an app that keeps the queue full never starves UIKit's BeforeWaiting jobs,
 * which is what the fairness patch is for. The cap is 500 ms: Bluesky's date-picker bursts held the queue up to 183 ms,
 * and with a 100 ms cap that fired there 1 of 8 full flows still stuck (MEASURED lab 4). */
#ifndef FL_RUNLOOP_FAIRNESS_GATE_H
#define FL_RUNLOOP_FAIRNESS_GATE_H
#include <stdint.h>

typedef struct {
    uint64_t last_bw;      /* the last BeforeWaiting, natural or forced */
    uint64_t wait_since;   /* when this due turn first found the queue holding work; 0 = not waiting */
    uint64_t next_check;   /* no queue read before this */
    uint64_t deferred, forced, capped, max_wait;
} fl_frl_gate;

/* A natural BeforeWaiting (the loop is about to sleep): the clock restarts and any wait ends. */
static inline void fl_frl_natural(fl_frl_gate *g, uint64_t now) {
    g->last_bw = now; g->wait_since = 0; g->next_check = 0;
}

/* A polling turn. queue_waiting(ctx) is called only when the turn is due and a read is allowed; 1 = it holds work.
 * Returns 1 when the BeforeWaiting observers run on this turn. */
static inline int fl_frl_poll(fl_frl_gate *g, uint64_t now, uint64_t threshold, uint64_t recheck, uint64_t cap,
                              int (*queue_waiting)(void *), void *ctx) {
    if (now - g->last_bw < threshold) return 0;
    int run = 0;
    if (g->wait_since && now - g->wait_since >= cap) { run = 1; g->capped++; }
    else if (g->wait_since && now < g->next_check) return 0;
    else if (!queue_waiting(ctx)) run = 1;
    if (!run) {
        if (!g->wait_since) g->wait_since = now;
        g->next_check = now + recheck; g->deferred++;
        return 0;
    }
    if (g->wait_since && now - g->wait_since > g->max_wait) g->max_wait = now - g->wait_since;
    g->last_bw = now; g->wait_since = 0; g->next_check = 0; g->forced++;
    return 1;
}
#endif
