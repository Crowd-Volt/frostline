#!/usr/bin/env bash
# D321: as in XNU (kevent_modern_internal scans only when the changelist wrote no output), a kevent64() call whose
# changelist produced an error (or EV_RECEIPT) event returns at once with it instead of waiting for other events with
# the caller's timeout. The tree's libkqueue (common/ and the Linux filters, DARLING mode) is built for the host with a
# stand-in <sys/event.h> holding Darwin's numbers; EVFILT_MACHPORT and EVFILT_PROC (darlingserver channels) are left
# unimplemented. The fds and the epoll sets are real. A call that waits is ended by alarm().
set -euo pipefail
here=$(dirname "$(realpath "$0")")
darling=$(realpath "${1:?usage: run_libkqueue_changelist_error_test.sh DARLING_TREE}")
src=$darling/src/external/libkqueue
emu=$darling/src/external/xnu/darling/src/libsystem_kernel/emulation/include
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
mkdir -p "$tmp/inc/sys" "$tmp/inc/mach" "$tmp/inc/darling"
ln -s "$emu" "$tmp/inc/darling/emulation"
cat > "$tmp/inc/pre.h" <<'STUB'
/* glibc's timer_t is a pointer; libkqueue's private.h declares its own int timer_t in DARLING mode. */
#include <sys/types.h>
#include <time.h>
#include <signal.h>
#define timer_t kq_timer_t
STUB
cat > "$tmp/inc/sys/event.h" <<'STUB'
/* Host stand-in for Darwin's <sys/event.h>: the structs and the numbers libkqueue uses. */
#pragma once
#include <stdint.h>
struct kevent { uintptr_t ident; int16_t filter; uint16_t flags; uint32_t fflags; intptr_t data; void *udata; };
struct kevent64_s { uint64_t ident; int16_t filter; uint16_t flags; uint32_t fflags; int64_t data; uint64_t udata; uint64_t ext[2]; };
#define EVFILT_READ (-1)
#define EVFILT_WRITE (-2)
#define EVFILT_AIO (-3)
#define EVFILT_VNODE (-4)
#define EVFILT_PROC (-5)
#define EVFILT_SIGNAL (-6)
#define EVFILT_TIMER (-7)
#define EVFILT_MACHPORT (-8)
#define EVFILT_FS (-9)
#define EVFILT_USER (-10)
#define EVFILT_VM (-12)
#define EVFILT_SOCK (-13)
#define EVFILT_MEMORYSTATUS (-14)
#define EVFILT_EXCEPT (-15)
#define EVFILT_SYSCOUNT 17
#define EV_ADD 0x0001
#define EV_DELETE 0x0002
#define EV_ENABLE 0x0004
#define EV_DISABLE 0x0008
#define EV_ONESHOT 0x0010
#define EV_CLEAR 0x0020
#define EV_RECEIPT 0x0040
#define EV_DISPATCH 0x0080
#define EV_UDATA_SPECIFIC 0x0100
#define EV_DISPATCH2 (EV_DISPATCH | EV_UDATA_SPECIFIC)
#define EV_VANISHED 0x0200
#define EV_ERROR 0x4000
#define EV_EOF 0x8000
#define NOTE_TRIGGER 0x01000000
#define NOTE_FFNOP 0x00000000
#define NOTE_FFAND 0x40000000
#define NOTE_FFOR 0x80000000
#define NOTE_FFCOPY 0xc0000000
#define NOTE_FFCTRLMASK 0xc0000000
#define NOTE_FFLAGSMASK 0x00ffffff
#define NOTE_DELETE 0x1
#define NOTE_WRITE 0x2
#define NOTE_EXTEND 0x4
#define NOTE_ATTRIB 0x8
#define NOTE_LINK 0x10
#define NOTE_RENAME 0x20
#define NOTE_TRUNCATE 0x1000
#define NOTE_EXIT 0x80000000
#define NOTE_FORK 0x40000000
#define NOTE_EXEC 0x20000000
#define NOTE_TRACK 0x00000001
#define NOTE_TRACKERR 0x00000002
#define NOTE_PASSINGFD 0x00000004
#define NOTE_SECONDS 0x1
#define NOTE_USECONDS 0x2
#define NOTE_NSECONDS 0x4
#define NOTE_ABSOLUTE 0x8
#define NOTE_MACH_CONTINUOUS_TIME 0x80
#define NOTE_MACHTIME 0x100
#define KEVENT_FLAG_IMMEDIATE 0x1
#define KEVENT_FLAG_ERROR_EVENTS 0x2
#define VQ_MOUNT 0x8
STUB
cat > "$tmp/inc/mach/mach_time.h" <<'STUB'
#pragma once
#include <stdint.h>
typedef struct { uint32_t numer, denom; } mach_timebase_info_data_t;
#define KERN_SUCCESS 0
static inline int mach_timebase_info(mach_timebase_info_data_t *t) { t->numer = t->denom = 1; return KERN_SUCCESS; }
uint64_t mach_absolute_time(void);
uint64_t mach_continuous_time(void);
STUB
cat > "$tmp/host.c" <<'STUB'
/* What libsystem_kernel and the darlingserver filters give libkqueue in a guest, done with host calls. */
#include "private.h"
#include <sys/syscall.h>
const struct filter evfilt_machport = { 0 };
const struct filter evfilt_proc = { 0 };
int darling_kqueue_arena_full(void) { return 0; }
int __close_for_kqueue(int fd) { return close(fd); }
int _dup_4libkqueue(int fd) { int r = dup(fd); return r < 0 ? -errno : r; }
#undef syscall /* platform.h: the emulation's, which is this one */
extern long syscall(long nr, ...);
int __linux_syscall(int nr, long a1, long a2, long a3, long a4, long a5, long a6)
{
    long r = syscall(nr, a1, a2, a3, a4, a5, a6);
    return r < 0 ? -errno : r;
}
int kevent64(int kq, const struct kevent64_s *ch, int nch, struct kevent64_s *ev, int nev, unsigned int flags,
    const struct timespec *ts)
{
    return kevent64_impl(kq, ch, nch, ev, nev, flags, ts);
}
long long __fl_ts_n = 1;
int __fl_ts_live = 0;
unsigned long long __fl_ts_rel_ns(unsigned long long ns) { return ns; }
unsigned long long __fl_ts_app_now(void) { return 0; }
unsigned long long __fl_ts_slice(unsigned long long d, int *last) { *last = 1; return d; }
uint64_t mach_absolute_time(void) { return 0; }
uint64_t mach_continuous_time(void) { return 0; }
STUB
cat > "$tmp/probe.c" <<'PROBE'
#include <errno.h>
#include <setjmp.h>
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <sys/event.h>
#include <time.h>
#include <unistd.h>

int kqueue_impl(void);
int kevent64_impl(int kq, const struct kevent64_s *ch, int nch, struct kevent64_s *ev, int nev, unsigned int flags,
    const struct timespec *ts);

static int failures;
static const char *current;
#define CHECK(c) do { if (!(c)) { printf("FAIL %s: %s\n", current, #c); failures++; } } while (0)

static sigjmp_buf back;
static void on_alarm(int sig) { (void)sig; siglongjmp(back, 1); }

/* a call that should return at once; one that waits is cut off by alarm() and counts as a failure */
static int call(int kq, struct kevent64_s *ch, int nch, struct kevent64_s *out, int nout, unsigned int flags,
    const struct timespec *ts)
{
    if (sigsetjmp(back, 1)) {
        printf("FAIL %s: kevent64 waited instead of returning the changelist output\n", current);
        failures++;
        return -2;
    }
    alarm(3);
    int n = kevent64_impl(kq, ch, nch, out, nout, flags, ts);
    alarm(0);
    return n;
}

static double now(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec + t.tv_nsec / 1e9;
}

int main(void)
{
    signal(SIGALRM, on_alarm);
    int kq = kqueue_impl();
    struct kevent64_s ch[2], out[2];
    struct timespec zero = { 0, 0 };
    int p[2], q[2], n;
    if (kq < 0 || pipe(p) || pipe(q))
        return 2;

    /* The error fills a one-slot eventlist, so that call never waited; with room for more it waited forever. */
    for (int nout = 1; nout <= 2; nout++) {
        current = nout == 1 ? "EV_DELETE of an unregistered ident, 1 slot, NULL timeout"
                            : "EV_DELETE of an unregistered ident, 2 slots, NULL timeout";
        memset(ch, 0, sizeof(ch));
        memset(out, 0, sizeof(out));
        ch[0] = (struct kevent64_s){ .ident = 9999, .filter = EVFILT_READ, .flags = EV_DELETE, .udata = 7 };
        n = call(kq, ch, 1, out, nout, 0, NULL);
        CHECK(n == 1);
        CHECK(out[0].ident == 9999 && out[0].filter == EVFILT_READ && out[0].udata == 7);
        CHECK((out[0].flags & EV_ERROR) && out[0].data == ENOENT);
    }

    /* A ready event is not scanned once the changelist wrote an error: XNU returns the error alone. */
    current = "an error next to a ready registration";
    CHECK(write(p[1], "x", 1) == 1);
    memset(ch, 0, sizeof(ch));
    memset(out, 0, sizeof(out));
    ch[0] = (struct kevent64_s){ .ident = (uint64_t)p[0], .filter = EVFILT_READ, .flags = EV_ADD };
    ch[1] = (struct kevent64_s){ .ident = 9998, .filter = EVFILT_WRITE, .flags = EV_DELETE };
    n = call(kq, ch, 2, out, 2, 0, NULL);
    CHECK(n == 1);
    CHECK(out[0].ident == 9998 && (out[0].flags & EV_ERROR) && out[0].data == ENOENT);

    current = "the ready registration is reported by the next call";
    memset(out, 0, sizeof(out));
    n = call(kq, NULL, 0, out, 2, 0, NULL);
    CHECK(n == 1);
    CHECK(out[0].ident == (uint64_t)p[0] && out[0].filter == EVFILT_READ && out[0].data == 1);

    current = "an error with KEVENT_FLAG_IMMEDIATE next to a ready registration";
    memset(ch, 0, sizeof(ch));
    memset(out, 0, sizeof(out));
    ch[0] = (struct kevent64_s){ .ident = 9997, .filter = EVFILT_READ, .flags = EV_DELETE };
    n = call(kq, ch, 1, out, 2, KEVENT_FLAG_IMMEDIATE, NULL);
    CHECK(n == 1);
    CHECK(out[0].ident == 9997 && (out[0].flags & EV_ERROR) && out[0].data == ENOENT);

    current = "an error with KEVENT_FLAG_ERROR_EVENTS (never scanned)";
    memset(out, 0, sizeof(out));
    n = call(kq, ch, 1, out, 2, KEVENT_FLAG_ERROR_EVENTS, NULL);
    CHECK(n == 1);
    CHECK(out[0].ident == 9997 && (out[0].flags & EV_ERROR) && out[0].data == ENOENT);

    current = "an EV_RECEIPT change returns its receipt at once";
    memset(ch, 0, sizeof(ch));
    memset(out, 0, sizeof(out));
    ch[0] = (struct kevent64_s){ .ident = (uint64_t)p[1], .filter = EVFILT_WRITE, .flags = EV_ADD | EV_RECEIPT };
    n = call(kq, ch, 1, out, 2, 0, NULL);
    CHECK(n == 1);
    CHECK(out[0].ident == (uint64_t)p[1] && (out[0].flags & EV_ERROR) && out[0].data == 0);

    current = "a changelist without output goes on to collect events";
    memset(ch, 0, sizeof(ch));
    memset(out, 0, sizeof(out));
    ch[0] = (struct kevent64_s){ .ident = (uint64_t)p[1], .filter = EVFILT_WRITE, .flags = EV_DELETE };
    n = call(kq, ch, 1, out, 2, 0, &zero);
    CHECK(n == 1);
    CHECK(out[0].ident == (uint64_t)p[0] && out[0].filter == EVFILT_READ);

    current = "a changelist without output waits out the timeout";
    CHECK(read(p[0], &(char){ 0 }, 1) == 1);
    memset(ch, 0, sizeof(ch));
    ch[0] = (struct kevent64_s){ .ident = (uint64_t)q[0], .filter = EVFILT_READ, .flags = EV_ADD };
    struct timespec wait = { 0, 200 * 1000 * 1000 };
    double t0 = now();
    n = call(kq, ch, 1, out, 2, 0, &wait);
    CHECK(n == 0);
    CHECK(now() - t0 >= 0.15);

    printf(failures ? "FAILED\n" : "PASS libkqueue returns a changelist error at once\n");
    return failures != 0;
}
PROBE
flags=(-std=gnu11 -O1 -w -include "$tmp/inc/pre.h" -DDARLING=1 -D_GNU_SOURCE -DNDEBUG
    -DHAVE_SYS_EVENTFD_H=1 -DHAVE_SYS_TIMERFD_H=1 -DHAVE_SYS_SIGNALFD_H=1
    -I"$tmp/inc" -I"$src/include" -I"$src/src/common")
objs=()
for f in common/filter.c common/knote.c common/map.c common/kevent.c common/kqueue.c linux/platform.c linux/read.c \
        linux/write.c linux/sock.c linux/user.c linux/timer.c linux/signal.c linux/vnode.c linux/fs.c darling/listenregistry.c; do
    o=$tmp/$(echo "$f" | tr / _).o
    ${CC:-cc} "${flags[@]}" -c -o "$o" "$src/src/$f"
    objs+=("$o")
done
${CC:-cc} "${flags[@]}" -c -o "$tmp/host.o" "$tmp/host.c"
${CC:-cc} -std=gnu11 -O1 -c -o "$tmp/sockets.o" "$here/socket_state_standins.c"
objs+=("$tmp/sockets.o")
${CC:-cc} -std=gnu11 -O1 -w -I"$tmp/inc" -o "$tmp/probe" "$tmp/probe.c" "$tmp/host.o" "${objs[@]}" -lpthread
"$tmp/probe"
