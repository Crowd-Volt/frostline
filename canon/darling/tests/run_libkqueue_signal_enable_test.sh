#!/usr/bin/env bash
# D330: an EV_ENABLE on an enabled EVFILT_SIGNAL knote (also EV_ADD|EV_ENABLE on an existing one) keeps its one
# signalfd. Before, enable created a second signalfd and left the first in the epoll set pointing at the knote:
# EV_DELETE removed only the second, and with the signal pending (libkqueue keeps it blocked) the next wait returned
# the freed knote, a heap-use-after-free in copyout. Without a delete the first signalfd leaked and delivered the
# signal twice. Also: a signalfd that got fd 0 (stdin closed) was taken as a failure and left in the epoll set
# pointing at the freed knote; and libdispatch's EV_DISPATCH re-arm. Each case runs in its own process, so each fails on
# its own. Built with AddressSanitizer. The tree's libkqueue (common/ and the Linux filters, DARLING mode) is
# built for the host with a stand-in <sys/event.h> holding Darwin's numbers; EVFILT_MACHPORT and EVFILT_PROC
# (darlingserver channels) are left unimplemented. The fds, the signals and the epoll sets are real.
set -euo pipefail
here=$(dirname "$(realpath "$0")")
darling=$(realpath "${1:?usage: run_libkqueue_signal_enable_test.sh DARLING_TREE}")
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
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <sys/event.h>
#include <sys/wait.h>
#include <unistd.h>

int kqueue_impl(void);
int kevent64_impl(int kq, const struct kevent64_s *ch, int nch, struct kevent64_s *ev, int nev, unsigned int flags,
    const struct timespec *ts);

static int kq, failures;
static const char *current;
#define CHECK(c) do { if (!(c)) { printf("FAIL %s: %s\n", current, #c); failures++; } } while (0)

static int change(int sig, uint16_t flags, unsigned int kflags)
{
    struct kevent64_s ch = { .ident = sig, .filter = EVFILT_SIGNAL, .flags = flags, .udata = 0xfeed };
    struct kevent64_s out;
    return kevent64_impl(kq, &ch, 1, &out, kflags ? 1 : 0, kflags, NULL);
}

/* events within 50 ms, up to 4: their number if all are for `sig`, else -1 */
static int count(int sig)
{
    struct kevent64_s out[4];
    struct timespec ts = { 0, 50 * 1000 * 1000 };
    memset(out, 0, sizeof(out));
    int n = kevent64_impl(kq, NULL, 0, out, 4, 0, &ts);
    for (int i = 0; i < n; i++)
        if (out[i].ident != (uint64_t)sig || out[i].filter != EVFILT_SIGNAL)
            return -1;
    return n;
}

/* three waits that do not block: the events they return in all */
static int immediate_events(void)
{
    struct kevent64_s out[4];
    int total = 0;
    for (int i = 0; i < 3; i++) {
        int n = kevent64_impl(kq, NULL, 0, out, 4, KEVENT_FLAG_IMMEDIATE, NULL);
        total += n < 0 ? 100 : n;
    }
    return total;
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

static void repeated_enable(void)
{
    int fds = open_fds();
    CHECK(change(SIGUSR1, EV_ADD, 0) == 0);
    int one = open_fds();
    CHECK(change(SIGUSR1, EV_ENABLE, 0) == 0);
    CHECK(change(SIGUSR1, EV_ADD | EV_ENABLE, 0) == 0);
    CHECK(open_fds() == one);
    kill(getpid(), SIGUSR1);
    CHECK(count(SIGUSR1) == 1);
    CHECK(count(SIGUSR1) == 0);
    CHECK(change(SIGUSR1, EV_DELETE, 0) == 0);
    CHECK(open_fds() == fds);
}

static void enable_after_disable(void)
{
    int fds = open_fds();
    CHECK(change(SIGUSR1, EV_ADD, 0) == 0);
    CHECK(change(SIGUSR1, EV_DISABLE, 0) == 0);
    CHECK(open_fds() == fds);
    CHECK(change(SIGUSR1, EV_ENABLE, 0) == 0);
    kill(getpid(), SIGUSR1);
    CHECK(count(SIGUSR1) == 1);
    CHECK(change(SIGUSR1, EV_DELETE, 0) == 0);
    CHECK(open_fds() == fds);
}

/* libdispatch's signal source: the delivery disables the knote (and closes its signalfd), EV_ENABLE re-arms it */
static void dispatch_rearm(void)
{
    int fds = open_fds();
    CHECK(change(SIGUSR1, EV_ADD | EV_DISPATCH, 0) == 0);
    kill(getpid(), SIGUSR1);
    CHECK(count(SIGUSR1) == 1);
    CHECK(open_fds() == fds);
    CHECK(change(SIGUSR1, EV_ENABLE, 0) == 0);
    CHECK(change(SIGUSR1, EV_ENABLE, 0) == 0);
    CHECK(open_fds() == fds + 1);
    kill(getpid(), SIGUSR1);
    CHECK(count(SIGUSR1) == 1);
    CHECK(count(SIGUSR1) == 0);
    CHECK(change(SIGUSR1, EV_DELETE, 0) == 0);
    CHECK(open_fds() == fds);
    kill(getpid(), SIGUSR1);
    CHECK(immediate_events() == 0);
}

/* The SEC-2462-r2 N1 sequences. Before D330 each is a heap-use-after-free on the first wait after the signal. */
static void one_changelist(unsigned int kflags)
{
    struct kevent64_s ch[3] = {
        { .ident = SIGUSR2, .filter = EVFILT_SIGNAL, .flags = EV_ADD, .udata = 0xfeed },
        { .ident = SIGUSR2, .filter = EVFILT_SIGNAL, .flags = EV_ENABLE, .udata = 0xfeed },
        { .ident = SIGUSR2, .filter = EVFILT_SIGNAL, .flags = EV_DELETE },
    }, out;
    CHECK(kevent64_impl(kq, ch, 3, &out, 1, kflags, NULL) == 0);
    kill(getpid(), SIGUSR2);
    CHECK(immediate_events() == 0);
}
static void one_changelist_immediate(void) { one_changelist(KEVENT_FLAG_IMMEDIATE); }
static void one_changelist_error_events(void) { one_changelist(KEVENT_FLAG_ERROR_EVENTS); }

static void add_enable_twice(void)
{
    int fds = open_fds();
    CHECK(change(SIGUSR2, EV_ADD | EV_ENABLE, KEVENT_FLAG_ERROR_EVENTS) == 0);
    CHECK(change(SIGUSR2, EV_ADD | EV_ENABLE, KEVENT_FLAG_ERROR_EVENTS) == 0);
    CHECK(change(SIGUSR2, EV_DELETE, KEVENT_FLAG_ERROR_EVENTS) == 0);
    CHECK(open_fds() == fds);
    kill(getpid(), SIGUSR2);
    CHECK(immediate_events() == 0);
}

/* stdin closed: the signalfd gets fd 0. Before D330 that counted as a failure, the knote was freed and fd 0 stayed in
   the epoll set pointing at it. */
static void signalfd_on_fd_zero(void)
{
    close(0);
    int fds = open_fds();
    CHECK(change(SIGUSR2, EV_ADD | EV_ENABLE, 0) == 0);
    kill(getpid(), SIGUSR2);
    CHECK(count(SIGUSR2) == 1);
    CHECK(change(SIGUSR2, EV_DELETE, 0) == 0);
    CHECK(open_fds() == fds);
    kill(getpid(), SIGUSR2);
    CHECK(immediate_events() == 0);
}

static const struct { const char *name; void (*run)(void); } cases[] = {
    { "an EV_ENABLE on an enabled knote keeps its one signalfd", repeated_enable },
    { "a disabled knote gets its signalfd back on enable", enable_after_disable },
    { "an EV_DISPATCH knote re-armed by EV_ENABLE twice delivers once", dispatch_rearm },
    { "add, enable and delete in one changelist (IMMEDIATE), then the signal", one_changelist_immediate },
    { "add, enable and delete in one changelist (ERROR_EVENTS), then the signal", one_changelist_error_events },
    { "EV_ADD|EV_ENABLE twice, then EV_DELETE, then the signal", add_enable_twice },
    { "a signalfd on fd 0 is the knote's", signalfd_on_fd_zero },
};

int main(void)
{
    int failed = 0;
    setvbuf(stdout, NULL, _IONBF, 0); /* a FAIL line must show before an AddressSanitizer abort */
    /* Each case runs in its own process (its own kqueue, signal mask and pending signals), so each fails on its own. */
    for (size_t i = 0; i < sizeof(cases) / sizeof(cases[0]); i++) {
        pid_t pid = fork();
        if (pid == 0) {
            alarm(20);
            current = cases[i].name;
            kq = kqueue_impl();
            if (kq < 0)
                _exit(2);
            cases[i].run();
            _exit(failures != 0);
        }
        int status = 0;
        if (pid < 0 || waitpid(pid, &status, 0) != pid || !WIFEXITED(status) || WEXITSTATUS(status) != 0) {
            printf("FAIL %s (%s %d)\n", cases[i].name, WIFSIGNALED(status) ? "signal" : "exit",
                WIFSIGNALED(status) ? WTERMSIG(status) : WEXITSTATUS(status));
            failed++;
        }
    }
    printf(failed ? "FAILED %d\n" : "PASS an EV_ENABLE on an enabled EVFILT_SIGNAL knote keeps its one signalfd\n", failed);
    return failed != 0;
}
PROBE
flags=(-std=gnu11 -O1 -g -fsanitize=address -fno-omit-frame-pointer -w -include "$tmp/inc/pre.h" -DDARLING=1 -D_GNU_SOURCE
    -DNDEBUG -DHAVE_SYS_EVENTFD_H=1 -DHAVE_SYS_TIMERFD_H=1 -DHAVE_SYS_SIGNALFD_H=1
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
${CC:-cc} -std=gnu11 -O1 -g -fsanitize=address -fno-omit-frame-pointer -Wall -Wextra -Werror -I"$tmp/inc" \
    -o "$tmp/probe" "$tmp/probe.c" "$tmp/host.o" "${objs[@]}" -lpthread
ASAN_OPTIONS=detect_leaks=0 timeout 120 "$tmp/probe"
