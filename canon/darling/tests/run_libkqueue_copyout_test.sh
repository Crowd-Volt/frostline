#!/usr/bin/env bash
# D306: two threads waiting on one kqueue both wake for the same timer expiration or EVFILT_USER trigger (the timerfd and
# eventfd are level-triggered in the kqueue's epoll set). The first one's copyout consumes it; the second one's copyout,
# under the same kqueue lock, must drop the event instead of blocking on the drained fd (a one-shot timer never expires
# again, and triggering a user event again needs that lock, so the kqueue deadlocked). The real user.c and timer.c are
# compiled from the tree with a minimal knote/filter environment; the fds and the epoll set are real. A copyout that
# blocks is killed by alarm(). The NOTE_* / EV_* values are Darwin's <sys/event.h> numbers.
set -euo pipefail
darling=$(realpath "${1:?usage: run_libkqueue_copyout_test.sh DARLING_TREE}")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
src=$darling/src/external/libkqueue/src/linux
cp "$src/user.c" "$src/timer.c" "$tmp/"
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
#define HAVE_SYS_EVENTFD_H 1
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/epoll.h>
#include <sys/eventfd.h>
#include <sys/timerfd.h>
#include <time.h>
#include <unistd.h>

#define UNUSED __attribute__((unused))
#define dbg_puts(...) ((void)0)
#define dbg_printf(...) ((void)0)
#define dbg_perror(...) ((void)0)
#define EVFILT_TIMER (-7)
#define EVFILT_USER (-10)
#define EVFILT_DROP 100
#define EV_ADD 0x1
#define EV_DISABLE 0x8
#define EV_ONESHOT 0x10
#define EV_CLEAR 0x20
#define EV_DISPATCH 0x80
#define NOTE_FFNOP 0x00000000
#define NOTE_FFAND 0x40000000
#define NOTE_FFOR 0x80000000
#define NOTE_FFCOPY 0xc0000000
#define NOTE_FFCTRLMASK 0xc0000000
#define NOTE_FFLAGSMASK 0x00ffffff
#define NOTE_TRIGGER 0x01000000
#define NOTE_SECONDS 0x1
#define NOTE_USECONDS 0x2
#define NOTE_NSECONDS 0x4
#define NOTE_ABSOLUTE 0x8
#define NOTE_MACH_CONTINUOUS_TIME 0x80
#define NOTE_MACHTIME 0x100

struct kevent_internal_s { uint64_t ident; int16_t filter; uint16_t flags; uint32_t fflags; int64_t data; uint64_t udata; uint64_t ext[2]; };
struct kevent64_s { uint64_t ident; int16_t filter; uint16_t flags; uint32_t fflags; int64_t data; uint64_t udata; uint64_t ext[2]; };
struct knote {
    struct kevent_internal_s kev;
    int kn_flags;
    struct { int pfd; } data;
    struct { int kn_eventfd; } kdata;
    char kn_extra_buffer[32];
};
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
static inline void kevent_int_to_64(const struct kevent_internal_s *src, struct kevent64_s *dst)
{
    memcpy(dst, src, sizeof(*dst));
}
static inline int __close_for_kqueue(int fd) { return close(fd); }
static inline int _own_4libkqueue(int fd) { return fd; }
static inline int _owned_4libkqueue(int fd) { (void)fd; return 1; }
#define O_CLOEXEC_LINUX 02000000
STUB
cat > "$tmp/probe.c" <<'PROBE'
#include "user.c"
#include "timer.c"

long long __fl_ts_n = 1;
int __fl_ts_live = 0;
unsigned long long __fl_ts_rel_ns(unsigned long long ns) { return ns; }
unsigned long long __fl_ts_app_now(void) { return 0; }
unsigned long long __fl_ts_slice(unsigned long long d, int *last) { *last = 1; return d; }
uint64_t mach_absolute_time(void) { return 0; }
uint64_t mach_continuous_time(void) { return 0; }

static int failures;
#define CHECK(c, what) do { if (!(c)) { printf("FAIL %s: %s\n", what, #c); failures++; } } while (0)

/* both waiters see the fd readable before either copies it out */
static void wait_readable(int epfd, const char *what)
{
    struct epoll_event ev;
    CHECK(epoll_wait(epfd, &ev, 1, 2000) == 1, what);
}

static void two_waiters(struct filter *f, struct knote *kn, int16_t filter, const char *what)
{
    struct epoll_event ev = { .events = EPOLLIN };
    struct kevent64_s first, second;
    char name[96];

    alarm(5);   /* a copyout that blocks on the drained fd ends the test here */
    snprintf(name, sizeof(name), "%s: first copyout", what);
    CHECK(f->kf_copyout(&first, kn, &ev) == 0 && first.filter == filter, name);
    snprintf(name, sizeof(name), "%s: second copyout drops the event", what);
    CHECK(f->kf_copyout(&second, kn, &ev) == 0 && second.filter == EVFILT_DROP, name);
    alarm(0);
}

int main(void)
{
    struct filter user, timer;
    memcpy(&user, &evfilt_user, sizeof(user));
    memcpy(&timer, &evfilt_timer, sizeof(timer));
    user.epfd = timer.epfd = epoll_create1(0);

    for (int flags = 0; flags < 3; flags++) {
        uint16_t mode = flags == 0 ? EV_CLEAR : flags == 1 ? EV_DISPATCH : EV_ONESHOT;
        struct knote kn;
        memset(&kn, 0, sizeof(kn));
        kn.kev.filter = EVFILT_USER;
        kn.kev.flags = EV_ADD | mode;
        CHECK(user.kf_knote_create(&user, &kn) == 0, "user knote_create");
        struct kevent64_s trigger = { .filter = EVFILT_USER, .fflags = NOTE_TRIGGER };
        CHECK(user.kf_knote_modify(&user, &kn, &trigger) == 0, "user trigger");
        wait_readable(user.epfd, "user event readable");
        char what[32];
        snprintf(what, sizeof(what), "EVFILT_USER mode 0x%x", mode);
        two_waiters(&user, &kn, EVFILT_USER, what);
        user.kf_knote_delete(&user, &kn);
    }

    for (int oneshot = 0; oneshot < 2; oneshot++) {
        struct knote kn;
        memset(&kn, 0, sizeof(kn));
        kn.kev.filter = EVFILT_TIMER;
        kn.kev.flags = EV_ADD | (oneshot ? EV_ONESHOT : 0);
        kn.kev.fflags = NOTE_NSECONDS;
        kn.kev.data = oneshot ? 10000000 : 500000000;   /* 10 ms once; every 500 ms */
        CHECK(timer.kf_knote_create(&timer, &kn) == 0, "timer knote_create");
        wait_readable(timer.epfd, "timer expired");
        two_waiters(&timer, &kn, EVFILT_TIMER, oneshot ? "one-shot EVFILT_TIMER" : "periodic EVFILT_TIMER");
        timer.kf_knote_delete(&timer, &kn);
    }

    printf(failures ? "FAILED\n" : "PASSED\n");
    return failures != 0;
}
PROBE
cc -std=gnu11 -DNDEBUG -w -I"$tmp" -o "$tmp/probe" "$tmp/probe.c"
"$tmp/probe"
