#!/usr/bin/env bash
# D454: a timer with nothing left to wait fires at once: its absolute deadline is the very moment it is set, or its wait is 0. The time left
# went to timerfd_settime() as 0, which switches a timerfd off, so the timer never fired. The real timer.c is compiled from the tree with a
# minimal knote/filter environment and clocks that stand still, so that "this very moment" is met on every try; the timerfd and the epoll set
# are real. The NOTE_* / EV_* values are Darwin's <sys/event.h> numbers.
set -euo pipefail
darling=$(realpath "${1:?usage: run_libkqueue_timer_now_test.sh DARLING_TREE}")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
cp "$darling/src/external/libkqueue/src/linux/timer.c" "$tmp/"
mkdir -p "$tmp/sys" "$tmp/mach"
: > "$tmp/sys/event.h"
cat > "$tmp/mach/mach_time.h" <<'STUB'
#include <stdint.h>
typedef struct { uint32_t numer, denom; } mach_timebase_info_data_t;
#define KERN_SUCCESS 0
static inline int mach_timebase_info(mach_timebase_info_data_t *t) { t->numer = t->denom = 1; return KERN_SUCCESS; }
uint64_t mach_absolute_time(void);
uint64_t mach_continuous_time(void);
STUB
cat > "$tmp/private.h" <<'STUB'
#pragma once
#define HAVE_SYS_TIMERFD_H 1
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/epoll.h>
#include <sys/time.h>
#include <sys/timerfd.h>
#include <time.h>
#include <unistd.h>

#define dbg_puts(...) ((void)0)
#define dbg_printf(...) ((void)0)
#define EVFILT_TIMER (-7)
#define EVFILT_DROP 100
#define EV_ADD 0x1
#define EV_ONESHOT 0x10
#define EV_CLEAR 0x20
#define NOTE_SECONDS 0x1
#define NOTE_USECONDS 0x2
#define NOTE_NSECONDS 0x4
#define NOTE_ABSOLUTE 0x8
#define NOTE_MACH_CONTINUOUS_TIME 0x80
#define NOTE_MACHTIME 0x100

struct kevent_internal_s { uint64_t ident; int16_t filter; uint16_t flags; uint32_t fflags; int64_t data; uint64_t udata; uint64_t ext[2]; };
struct kevent64_s { uint64_t ident; int16_t filter; uint16_t flags; uint32_t fflags; int64_t data; uint64_t udata; uint64_t ext[2]; };
struct knote { struct kevent_internal_s kev; struct { int pfd; } data; char kn_extra_buffer[32]; };
struct filter {
    short kf_id;
    int (*kf_init)(struct filter *);
    void (*kf_destroy)(struct filter *);
    int (*kf_copyout)(struct kevent64_s *, struct knote *, void *);
    int (*kf_knote_create)(struct filter *, struct knote *);
    int (*kf_knote_modify)(struct filter *, struct knote *, const struct kevent64_s *);
    int (*kf_knote_delete)(struct filter *, struct knote *);
    int (*kf_knote_enable)(struct filter *, struct knote *);
    int (*kf_knote_disable)(struct filter *, struct knote *);
    int epfd;
};
#define filter_epfd(filt) ((filt)->epfd)
static inline void kevent_int_to_64(const struct kevent_internal_s *src, struct kevent64_s *dst) { memcpy(dst, src, sizeof(*dst)); }
static inline int __close_for_kqueue(int fd) { return close(fd); }
static inline int _own_4libkqueue(int fd) { return fd; }
static int still_clock(struct timeval *now, void *zone) { (void)zone; *now = (struct timeval){ 1800000000, 250000 }; return 0; }
#define gettimeofday still_clock
STUB
cat > "$tmp/probe.c" <<'PROBE'
#include "timer.c"

long long __fl_ts_n = 1;
int __fl_ts_live = 0;
unsigned long long __fl_ts_rel_ns(unsigned long long ns) { return ns; }
unsigned long long __fl_ts_app_now(void) { return 0; }
unsigned long long __fl_ts_slice(unsigned long long d, int *last) { *last = 1; return d; }
#define NOW 5000000000ull
uint64_t mach_absolute_time(void) { return NOW; }
uint64_t mach_continuous_time(void) { return NOW; }

static int failures;

/* fires: 1 = at once, 0 = not within 50 ms. again: the timer is there already and is set anew, as libdispatch does. */
static void check(const char *what, int again, uint32_t unit, uint16_t oneshot, int64_t data, int fires)
{
    struct filter f = evfilt_timer;
    struct knote kn = { .kev = { .filter = EVFILT_TIMER, .flags = EV_ADD | oneshot, .fflags = unit, .data = again ? 0x7fffffff : data } };
    struct epoll_event ev;
    struct kevent64_s set = { .filter = EVFILT_TIMER, .flags = EV_ADD | oneshot, .fflags = unit, .data = data }, out;

    f.epfd = epoll_create1(0);
    int ok = f.kf_knote_create(&f, &kn) == 0 && (!again || f.kf_knote_modify(&f, &kn, &set) == 0);
    int n = ok ? epoll_wait(f.epfd, &ev, 1, fires ? 2000 : 50) : -1;
    if (n == 1 && (f.kf_copyout(&out, &kn, &ev) || out.filter != EVFILT_TIMER || out.data != 1))
        n = -2;
    if (n == 1 && epoll_wait(f.epfd, &ev, 1, 50) != 0)
        n = -3;     /* a wait of 0 must not become a timer that never rests */
    if (n != fires) {
        printf("FAIL %s%s: %d\n", what, again ? ", set anew" : "", n);
        failures++;
    }
    f.kf_knote_delete(&f, &kn);
    close(f.epfd);
}

int main(void)
{
    static const struct { const char *what; uint32_t unit; int64_t now, later; } units[] = {
        { "seconds", NOTE_SECONDS, 1800000000, 1 },
        { "milliseconds", 0, 1800000000250, 1000 },
        { "microseconds", NOTE_USECONDS, 1800000000250000, 1000000 },
        { "nanoseconds", NOTE_NSECONDS, 1800000000250000000, 1000000000 },
        { "Mach time", NOTE_MACHTIME, NOW, 1000000000 },
        { "Mach continuous time", NOTE_MACHTIME | NOTE_MACH_CONTINUOUS_TIME, NOW, 1000000000 },
    };
    char what[80];

    for (unsigned i = 0; i < sizeof(units) / sizeof(units[0]); i++)
        for (int again = 0; again < 2; again++) {
#define CASE(words, flags, oneshot, data, fires) (snprintf(what, sizeof(what), "%s, %s", words, units[i].what), \
        check(what, again, units[i].unit | (flags), oneshot, data, fires))
            CASE("the deadline is now", NOTE_ABSOLUTE, EV_ONESHOT, units[i].now, 1);
            CASE("the deadline is behind", NOTE_ABSOLUTE, EV_ONESHOT, units[i].now - 1, 1);
            CASE("the deadline is a second ahead", NOTE_ABSOLUTE, EV_ONESHOT, units[i].now + units[i].later, 0);
            CASE("a wait of 0", 0, EV_ONESHOT, 0, 1);
            CASE("a wait of a second", 0, EV_ONESHOT, units[i].later, 0);
        }
    check("a wait of 0 that is to come again", 0, NOTE_NSECONDS, 0, 0, 1);

    printf(failures ? "FAILED\n" : "PASSED\n");
    return failures != 0;
}
PROBE
cc -std=gnu11 -DNDEBUG -w -I"$tmp" -o "$tmp/probe" "$tmp/probe.c"
"$tmp/probe"
