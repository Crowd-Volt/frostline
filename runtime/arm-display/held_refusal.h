/* A name that nobody serves for now is refused at once, and some of iOS's services ask again at once: healthd without sleepd looked it up
 * 100,000 times in 35 s and ScreenTimeAgent without dmd as often (0.8 of a processor each, MEASURED iOS 26.5). On iOS the partner's name is
 * always there, so nobody there ever wrote a pause. Here a job that crashed too often is gone for a while, or for the rest of the launch
 * (display.c linux_display_job_fail). The first refusals of a second are answered at once, so an app that asks now and then waits for
 * nothing; from then on each answer comes a second later, and the asker, which waits for it, is asleep meanwhile.
 * A service that asks often and works in between is no such asker: the widgets' service looks Biome's name up about 15 times for each widget
 * extension it reads, more than 200 times for iOS's own, and with 16 at once the widgets of an app took more than a minute to be known
 * (MEASURED). Without a pause 512 are asked in a fifth of a second. That is what such an asker costs, once.
 * Plain C, no Mach: tests/test_held_refusal.py builds it with the host's compiler. */
#ifndef FL_HELD_REFUSAL_H
#define FL_HELD_REFUSAL_H

#define REFUSALS_AT_ONCE 512     /* in one second, for one name */
#define REFUSAL_HELD_MS 1000

struct refusals { unsigned long long since_ms; unsigned n; };

/* One more refusal of this name at now_ms: how long its answer waits. A second without one, and the count begins anew. */
static unsigned refusal_wait_ms(struct refusals *r, unsigned long long now_ms) {
    if (!r->since_ms || now_ms - r->since_ms > REFUSAL_HELD_MS + REFUSAL_HELD_MS / 2) { r->since_ms = now_ms ? now_ms : 1; r->n = 0; }
    if (++r->n <= REFUSALS_AT_ONCE) return 0;
    r->since_ms = now_ms;   /* it still asks: the next one waits as well */
    return REFUSAL_HELD_MS;
}

/* The answers that wait, oldest first (each waits equally long). */
#define HELD_REFUSALS 256
struct held_refusals { struct { unsigned port; unsigned long long due_ms; } q[HELD_REFUSALS]; unsigned first, n; };
/* 1 kept, 0: full, answer at once */
static int held_refusal_add(struct held_refusals *h, unsigned port, unsigned long long due_ms) {
    if (h->n == HELD_REFUSALS) return 0;
    unsigned at = (h->first + h->n++) % HELD_REFUSALS;
    h->q[at].port = port;
    h->q[at].due_ms = due_ms;
    return 1;
}
/* The port whose answer is due, or 0 with *wait_ms until the next one (0: none waits). */
static unsigned held_refusal_due(struct held_refusals *h, unsigned long long now_ms, unsigned long long *wait_ms) {
    *wait_ms = 0;
    if (!h->n) return 0;
    if (h->q[h->first].due_ms > now_ms) { *wait_ms = h->q[h->first].due_ms - now_ms; return 0; }
    unsigned port = h->q[h->first].port;
    h->first = (h->first + 1) % HELD_REFUSALS;
    h->n--;
    return port;
}
#endif
