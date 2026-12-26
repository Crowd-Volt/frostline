#!/usr/bin/env bash
# D327: an EVFILT_USER knote that is still triggered fires once it is enabled, as in XNU (filt_usertouch makes it
# active whether or not it is disabled): one added EV_DISABLE with NOTE_TRIGGER, one triggered while disabled, a
# level one delivered before the disable, an EV_DISPATCH one triggered after its delivery disabled it, an EV_ONESHOT
# one added disabled, and a trigger kept across NOTE_FFCOPY while disabled. An EV_CLEAR one already delivered does not
# fire again on enable, and an EV_ENABLE on an enabled knote keeps its one eventfd (one event, no leaked fd). The tree's
# libkqueue (common/ and the Linux filters, DARLING mode) is built for the host with a stand-in <sys/event.h> holding
# Darwin's numbers; EVFILT_MACHPORT and EVFILT_PROC (darlingserver channels) are left unimplemented. The fds and the
# epoll sets are real.
set -euo pipefail
here=$(dirname "$(realpath "$0")")
darling=$(realpath "${1:?usage: run_libkqueue_user_enable_test.sh DARLING_TREE}")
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
#include <dirent.h>
#include <stdio.h>
#include <string.h>
#include <time.h>
#include <sys/event.h>
#include <unistd.h>

int kqueue_impl(void);
int kevent64_impl(int kq, const struct kevent64_s *ch, int nch, struct kevent64_s *ev, int nev, unsigned int flags,
    const struct timespec *ts);

static int kq, failures;
static const char *current;
#define CHECK(c) do { if (!(c)) { printf("FAIL %s: %s\n", current, #c); failures++; } } while (0)

static int change(uint64_t ident, uint16_t flags, uint32_t fflags)
{
    struct kevent64_s ch = { .ident = ident, .filter = EVFILT_USER, .flags = flags, .fflags = fflags };
    return kevent64_impl(kq, &ch, 1, NULL, 0, 0, NULL);
}

/* events for `ident` within 50 ms */
static int fired(uint64_t ident)
{
    struct kevent64_s out;
    struct timespec ts = { 0, 50 * 1000 * 1000 };
    memset(&out, 0, sizeof(out));
    int n = kevent64_impl(kq, NULL, 0, &out, 1, 0, &ts);
    return n == 1 && out.ident == ident && out.filter == EVFILT_USER ? 1 : n == 0 ? 0 : -1;
}

/* events within 50 ms, up to 4: their number if all are for `ident`, else -1 */
static int count(uint64_t ident)
{
    struct kevent64_s out[4];
    struct timespec ts = { 0, 50 * 1000 * 1000 };
    memset(out, 0, sizeof(out));
    int n = kevent64_impl(kq, NULL, 0, out, 4, 0, &ts);
    for (int i = 0; i < n; i++)
        if (out[i].ident != ident || out[i].filter != EVFILT_USER)
            return -1;
    return n;
}

static int open_fds(void)
{
    int n = 0;
    DIR *d = opendir("/proc/self/fd");
    if (d == NULL)
        return -1;
    while (readdir(d) != NULL)
        n++;
    closedir(d);
    return n;
}

int main(void)
{
    alarm(20);
    kq = kqueue_impl();
    if (kq < 0)
        return 2;

    current = "added disabled with NOTE_TRIGGER, then enabled";
    CHECK(change(1, EV_ADD | EV_CLEAR | EV_DISABLE, NOTE_TRIGGER) == 0);
    CHECK(fired(1) == 0);
    CHECK(change(1, EV_ENABLE, 0) == 0);
    CHECK(fired(1) == 1);
    CHECK(fired(1) == 0);
    CHECK(change(1, EV_DELETE, 0) == 0);

    current = "triggered while disabled, then enabled";
    CHECK(change(2, EV_ADD | EV_CLEAR, 0) == 0);
    CHECK(change(2, EV_DISABLE, 0) == 0);
    CHECK(change(2, 0, NOTE_TRIGGER) == 0);
    CHECK(fired(2) == 0);
    CHECK(change(2, EV_ENABLE, 0) == 0);
    CHECK(fired(2) == 1);
    CHECK(fired(2) == 0);
    CHECK(change(2, EV_DELETE, 0) == 0);

    current = "a level event delivered, disabled, then enabled";
    CHECK(change(3, EV_ADD, 0) == 0);
    CHECK(change(3, 0, NOTE_TRIGGER) == 0);
    CHECK(fired(3) == 1);
    CHECK(change(3, EV_DISABLE, 0) == 0);
    CHECK(fired(3) == 0);
    CHECK(change(3, EV_ENABLE, 0) == 0);
    CHECK(fired(3) == 1);
    CHECK(change(3, EV_DELETE, 0) == 0);

    current = "an EV_DISPATCH event triggered after its delivery disabled it";
    CHECK(change(4, EV_ADD | EV_CLEAR | EV_DISPATCH, 0) == 0);
    CHECK(change(4, 0, NOTE_TRIGGER) == 0);
    CHECK(fired(4) == 1);
    CHECK(change(4, 0, NOTE_TRIGGER) == 0);
    CHECK(fired(4) == 0);
    CHECK(change(4, EV_ENABLE, 0) == 0);
    CHECK(fired(4) == 1);
    CHECK(change(4, EV_DELETE, 0) == 0);

    current = "an EV_CLEAR event delivered before the disable does not fire again";
    CHECK(change(5, EV_ADD | EV_CLEAR, 0) == 0);
    CHECK(change(5, 0, NOTE_TRIGGER) == 0);
    CHECK(fired(5) == 1);
    CHECK(change(5, EV_DISABLE, 0) == 0);
    CHECK(change(5, EV_ENABLE, 0) == 0);
    CHECK(fired(5) == 0);
    CHECK(change(5, EV_DELETE, 0) == 0);

    current = "an EV_ONESHOT event added disabled with NOTE_TRIGGER fires once on enable";
    CHECK(change(6, EV_ADD | EV_ONESHOT | EV_DISABLE, NOTE_TRIGGER) == 0);
    CHECK(fired(6) == 0);
    CHECK(change(6, EV_ENABLE, 0) == 0);
    CHECK(fired(6) == 1);
    CHECK(fired(6) == 0);
    CHECK(change(6, EV_DELETE, 0) != 0);

    current = "a trigger kept while disabled survives NOTE_FFCOPY";
    CHECK(change(7, EV_ADD | EV_CLEAR, 0) == 0);
    CHECK(change(7, EV_DISABLE, 0) == 0);
    CHECK(change(7, 0, NOTE_TRIGGER) == 0);
    CHECK(change(7, 0, NOTE_FFCOPY | 0x5) == 0);
    CHECK(change(7, EV_ENABLE, 0) == 0);
    CHECK(fired(7) == 1);
    CHECK(change(7, EV_DELETE, 0) == 0);

    current = "an EV_ENABLE on an enabled knote keeps its one eventfd";
    int fds = open_fds();
    CHECK(change(8, EV_ADD, 0) == 0);
    CHECK(change(8, 0, NOTE_TRIGGER) == 0);
    CHECK(change(8, EV_ENABLE, 0) == 0);
    CHECK(change(8, EV_ADD | EV_ENABLE, 0) == 0);
    CHECK(count(8) == 1);
    CHECK(change(8, EV_DELETE, 0) == 0);
    CHECK(open_fds() == fds);
    CHECK(count(8) == 0);

    printf(failures ? "FAILED\n" : "PASS an EVFILT_USER knote still triggered fires once enabled\n");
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
# The probe itself builds with warnings as errors; the library sources keep -w (upstream code, not ours to warn on).
${CC:-cc} -std=gnu11 -O1 -Wall -Wextra -Werror -I"$tmp/inc" -o "$tmp/probe" "$tmp/probe.c" "$tmp/host.o" "${objs[@]}" -lpthread
"$tmp/probe"
