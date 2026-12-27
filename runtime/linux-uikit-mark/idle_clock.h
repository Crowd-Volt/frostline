// How long a service has had nothing to do (job_idle_end.h). Plain C without Apple's headers, so a test on Linux builds it.
#ifndef FL_IDLE_CLOCK_H
#define FL_IDLE_CLOCK_H

struct idle_clock {
    int busy;                       // it has something to do
    unsigned long long since_ms;    // it has had nothing to do since
    unsigned long long idle_ms;     // and may end after this long
};

static void idle_clock_set(struct idle_clock *c, int busy, unsigned long long now_ms) {
    c->busy = busy != 0;
    c->since_ms = now_ms;
}

static void idle_clock_start(struct idle_clock *c, int seconds, unsigned long long now_ms) {
    c->idle_ms = (unsigned long long)seconds * 1000;
    idle_clock_set(c, 0, now_ms);
}

// Milliseconds until it may end: 0 now, -1 while it has something to do.
static long long idle_clock_left(const struct idle_clock *c, unsigned long long now_ms) {
    if (c->busy) return -1;
    unsigned long long end = c->since_ms + c->idle_ms;
    return end > now_ms ? (long long)(end - now_ms) : 0;
}
#endif
