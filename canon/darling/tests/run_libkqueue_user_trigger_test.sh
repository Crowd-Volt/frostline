#!/usr/bin/env bash
# D319: an EVFILT_USER knote added with NOTE_TRIGGER (EV_ADD creating the knote and triggering it in one call, as mio's
# kqueue waker does) is active at once, as XNU's filt_userattach makes it. Before, the knote's eventfd started at 0 and the
# trigger was lost, so the waiter never woke for it. Also: a knote added without NOTE_TRIGGER, or added disabled, stays
# quiet; a trigger on an existing knote still fires; a dispatched trigger does not fire again on re-enable. The real user.c is compiled from the tree with a minimal knote/filter environment (the
# same one as run_libkqueue_copyout_test.sh); the eventfd and the epoll set are real. The NOTE_* / EV_* values are
# Darwin's <sys/event.h> numbers.
set -euo pipefail
darling=$(realpath "${1:?usage: run_libkqueue_user_trigger_test.sh DARLING_TREE}")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
src=$darling/src/external/libkqueue/src/linux
cp "$src/user.c" "$tmp/"
mkdir -p "$tmp/sys"
: > "$tmp/sys/event.h"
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

static int failures;
#define CHECK(c, what) do { if (!(c)) { printf("FAIL %s: %s\n", what, #c); failures++; } } while (0)

static int readable(int epfd, int ms)
{
    struct epoll_event ev;
    return epoll_wait(epfd, &ev, 1, ms);
}

int main(void)
{
    struct filter user;
    memcpy(&user, &evfilt_user, sizeof(user));
    user.epfd = epoll_create1(0);
    char what[96];

    /* EV_ADD that creates the knote with NOTE_TRIGGER: delivered once, for every delivery mode */
    for (int m = 0; m < 4; m++) {
        uint16_t mode = m == 0 ? EV_ONESHOT : m == 1 ? EV_CLEAR : m == 2 ? EV_DISPATCH : 0;
        struct knote kn;
        memset(&kn, 0, sizeof(kn));
        kn.kev.filter = EVFILT_USER;
        kn.kev.flags = EV_ADD | mode;
        kn.kev.fflags = NOTE_TRIGGER;
        snprintf(what, sizeof(what), "added with NOTE_TRIGGER (flags 0x%x)", kn.kev.flags);
        CHECK(user.kf_knote_create(&user, &kn) == 0, what);
        CHECK(readable(user.epfd, 1000) == 1, what);
        struct kevent64_s out;
        struct epoll_event ev = { .events = EPOLLIN };
        CHECK(user.kf_copyout(&out, &kn, &ev) == 0 && out.filter == EVFILT_USER && !(out.fflags & NOTE_TRIGGER), what);
        if (mode)   /* a cleared, dispatched or one-shot event is not delivered again */
            CHECK(readable(user.epfd, 50) == 0, what);
        else        /* a plain user event stays active (level), as in XNU */
            CHECK(readable(user.epfd, 50) == 1, what);
        if (mode == EV_DISPATCH) {   /* the dispatch disable, then a re-enable: the delivered trigger does not fire again */
            CHECK(user.kf_knote_disable(&user, &kn) == 0, "dispatch disable");
            CHECK(user.kf_knote_enable(&user, &kn) == 0, "dispatch re-enable");
            CHECK(readable(user.epfd, 50) == 0, "dispatch re-enable does not fire again");
        }
        user.kf_knote_delete(&user, &kn);
    }

    /* EV_ADD | EV_DISABLE with NOTE_TRIGGER: kevent_copyin_one creates, then disables; the eventfd is never readable */
    for (int m = 0; m < 2; m++) {
        struct knote kn;
        memset(&kn, 0, sizeof(kn));
        kn.kev.filter = EVFILT_USER;
        kn.kev.flags = EV_ADD | EV_DISABLE | (m ? EV_CLEAR : 0);
        kn.kev.fflags = NOTE_TRIGGER;
        snprintf(what, sizeof(what), "added disabled with NOTE_TRIGGER (flags 0x%x)", kn.kev.flags);
        CHECK(user.kf_knote_create(&user, &kn) == 0, what);
        CHECK(readable(user.epfd, 50) == 0, what);   /* a waiter between create and disable sees nothing */
        CHECK(user.kf_knote_disable(&user, &kn) == 0, what);
        CHECK(readable(user.epfd, 50) == 0, what);
    }

    /* EV_ADD without NOTE_TRIGGER: quiet until a later trigger on the existing knote */
    {
        struct knote kn;
        memset(&kn, 0, sizeof(kn));
        kn.kev.filter = EVFILT_USER;
        kn.kev.flags = EV_ADD | EV_CLEAR;
        CHECK(user.kf_knote_create(&user, &kn) == 0, "added without NOTE_TRIGGER");
        CHECK(readable(user.epfd, 50) == 0, "added without NOTE_TRIGGER stays quiet");
        struct kevent64_s trigger = { .filter = EVFILT_USER, .fflags = NOTE_TRIGGER };
        CHECK(user.kf_knote_modify(&user, &kn, &trigger) == 0, "trigger on the existing knote");
        CHECK(readable(user.epfd, 1000) == 1, "trigger on the existing knote fires");
        user.kf_knote_delete(&user, &kn);
    }

    printf(failures ? "FAILED\n" : "PASSED\n");
    return failures != 0;
}
PROBE
cc -std=gnu11 -DNDEBUG -w -I"$tmp" -o "$tmp/probe" "$tmp/probe.c"
"$tmp/probe"
