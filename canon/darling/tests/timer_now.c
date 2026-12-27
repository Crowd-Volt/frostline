/* D454 guest probe: a timer whose moment is now fires. Exits 0 when every check holds.
 *   - an EVFILT_TIMER with a wait of 0 fires at once, as one whose deadline lies behind does
 *   - none of 300,000 timers is lost whose absolute deadline lies 0 to 20 microseconds ahead when it is set: one that came to be this very
 *     moment was handed to the kernel as "off" (MEASURED: 15 of 400,000)
 *   - a wait that is longer is still waited for */
#include <errno.h>
#include <mach/mach_time.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/event.h>
#include <sys/time.h>

#ifndef NOTE_MACHTIME
#define NOTE_MACHTIME 0x00000100
#endif
#define CHECK(x) do { if (!(x)) { fprintf(stderr, "FAIL %s:%d %s (errno %d)\n", __FILE__, __LINE__, #x, errno); return 1; } } while (0)
enum { TRIES = 300000, NEAR_NS = 20000, PATIENCE_MS = 500 };

static int queue;

/* The timer goes off once: `when` in nanoseconds of the clock that `how` names. */
static int set(unsigned how, int64_t when)
{
    struct kevent64_s timer;
    const struct timespec none = {0, 0};
    EV_SET64(&timer, 77, EVFILT_TIMER, EV_ADD | EV_ENABLE | EV_ONESHOT, how, when, 0, 0, 0);
    return kevent64(queue, &timer, 1, NULL, 0, KEVENT_FLAG_IMMEDIATE, &none);
}

/* How long the timer took in milliseconds, -1 when it did not come. */
static double came(void)
{
    struct kevent64_s event;
    const struct timespec patience = {PATIENCE_MS / 1000, (PATIENCE_MS % 1000) * 1000000};
    uint64_t began = mach_absolute_time();
    int n;
    do n = kevent64(queue, NULL, 0, &event, 1, 0, &patience); while (n < 0 && errno == EINTR);
    return n == 1 && event.ident == 77 && event.filter == EVFILT_TIMER ? (mach_absolute_time() - began) / 1e6 : -1;
}

int main(void)
{
    mach_timebase_info_data_t base;
    CHECK(!mach_timebase_info(&base) && base.numer == base.denom);      /* the clock counts nanoseconds here */
    CHECK((queue = kqueue()) >= 0);

    CHECK(!set(NOTE_NSECONDS, 0) && came() >= 0);
    CHECK(!set(NOTE_ABSOLUTE | NOTE_MACHTIME, (int64_t)mach_absolute_time() - 1000) && came() >= 0);
    CHECK(!set(NOTE_NSECONDS, 30000000));
    CHECK(came() >= 25);

    unsigned seed = 454, lost = 0;
    for (int i = 0; i < TRIES; i++) {
        CHECK(!set(NOTE_ABSOLUTE | NOTE_MACHTIME, (int64_t)mach_absolute_time() + rand_r(&seed) % (NEAR_NS + 1)));
        if (came() < 0) lost++;
    }
    if (lost) fprintf(stderr, "%u of %d timers whose moment was near did not come\n", lost, TRIES);
    CHECK(!lost);
    return 0;
}
