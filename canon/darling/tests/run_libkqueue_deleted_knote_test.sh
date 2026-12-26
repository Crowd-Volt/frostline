#!/usr/bin/env bash
# D328: a knote deleted while another thread holds it from epoll_wait() (kevent_wait runs without the kqueue lock)
# stays allocated until every thread that was waiting when it was deleted has left, and copyout skips it. Before, a
# third thread's kqueue_cleanup() freed it and the waiter's copyout read freed memory. Waiter threads block in kevent64
# on one kqueue while the main thread sends changelists that add a ready registration (a readable pipe; an EVFILT_USER
# knote and its trigger) and delete it in the same call, then waits with KEVENT_FLAG_IMMEDIATE (which runs
# kqueue_cleanup). Built with AddressSanitizer, which reports the use after free. A thread blocked on a quiet kqueue,
# which keeps every later deleted knote, must be reported.
# The harness counts knotes: knote.c is built with its calloc() and kqueue.c with its free() routed through host.c,
# which records each knote allocation and matches each free against it. With no thread waiting, nothing can hold a
# deleted knote, so every one must be freed by the end of the call that deleted it; that is checked after each
# changelist. Changelists sent with KEVENT_FLAG_ERROR_EVENTS (no wait, as libdispatch registers) are checked this way.
# With waiters, a knote waits for their generation to end, which depends on scheduling, so those runs only report the
# peak count and keep a loose RSS bound as a backstop. A single thread re-enabling an enabled EVFILT_USER knote, then
# deleting it, must not leave a freed knote in the epoll set (that route is closed by D327, which this patch lands
# after).
# The tree's libkqueue (common/ and the Linux filters, DARLING mode) is built for the host with a
# stand-in <sys/event.h> holding Darwin's numbers; EVFILT_MACHPORT and EVFILT_PROC (darlingserver channels) are left
# unimplemented. The fds and the epoll sets are real.
set -euo pipefail
here=$(dirname "$(realpath "$0")")
darling=$(realpath "${1:?usage: run_libkqueue_deleted_knote_test.sh DARLING_TREE}")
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
#include <pthread.h>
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

/* Knote count: knote.c's calloc() (knote_new, its only one) is fl_knote_calloc and kqueue.c's free() is
   fl_kqueue_free, so a free is counted only for a pointer knote_new returned; kqueue.c's other frees pass through. */
#define FL_SLOTS (1u << 20)
static void *fl_slot[FL_SLOTS];
static pthread_mutex_t fl_mu = PTHREAD_MUTEX_INITIALIZER;
static long fl_live, fl_peak, fl_freed;
#define FL_TOMB ((void *)1)
static unsigned fl_hash(void *p) { return (unsigned)((uintptr_t)p >> 4) * 2654435761u & (FL_SLOTS - 1); }
void *fl_knote_calloc(size_t n, size_t size)
{
    void *p = calloc(n, size);
    if (p == NULL)
        return NULL;
    pthread_mutex_lock(&fl_mu);
    unsigned i = fl_hash(p);
    while (fl_slot[i] != NULL && fl_slot[i] != FL_TOMB)
        i = (i + 1) & (FL_SLOTS - 1);
    fl_slot[i] = p;
    if (++fl_live > fl_peak)
        fl_peak = fl_live;
    pthread_mutex_unlock(&fl_mu);
    return p;
}
void fl_kqueue_free(void *p)
{
    if (p != NULL) {
        pthread_mutex_lock(&fl_mu);
        for (unsigned i = fl_hash(p); fl_slot[i] != NULL; i = (i + 1) & (FL_SLOTS - 1))
            if (fl_slot[i] == p) {
                fl_slot[i] = FL_TOMB;
                fl_live--;
                fl_freed++;
                break;
            }
        pthread_mutex_unlock(&fl_mu);
    }
    free(p);
}
void fl_knotes(long *live, long *peak, long *freed)
{
    pthread_mutex_lock(&fl_mu);
    *live = fl_live;
    *peak = fl_peak;
    *freed = fl_freed;
    pthread_mutex_unlock(&fl_mu);
}
STUB
cat > "$tmp/probe.c" <<'PROBE'
#include <pthread.h>
#include <sys/resource.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/event.h>
#include <time.h>
#include <unistd.h>

int kqueue_impl(void);
int kevent64_impl(int kq, const struct kevent64_s *ch, int nch, struct kevent64_s *ev, int nev, unsigned int flags,
    const struct timespec *ts);
void fl_knotes(long *live, long *peak, long *freed);

static int kq;
/* With no thread waiting, the call that deleted a knote must also have freed it. */
static void check_freed(const char *mode, long i)
{
    long live, peak, freed;
    fl_knotes(&live, &peak, &freed);
    if (live != 0) {
        printf("FAIL %s: %ld deleted knotes not freed after changelist %ld with no thread waiting (%ld freed so far)\n",
            mode, live, i + 1, freed);
        fflush(stdout);
        _exit(1);
    }
}
static void *waiter(void *arg)
{
    struct kevent64_s out;
    for (;;)
        kevent64_impl(kq, NULL, 0, &out, 1, 0, NULL);
    return NULL;
}

int main(int argc, char **argv)
{
    const char *mode = argv[1];
    long iters = atol(argv[2]);
    int nw = atoi(argv[3]);
    long max_mb = argc > 4 ? atol(argv[4]) : 0;
    int quiet = strcmp(mode, "quiet") == 0;
    kq = kqueue_impl();
    int p[2];
    /* quiet: the pipe stays empty, so the waiters never wake and the registrations never fire */
    if (kq < 0 || pipe(p) || (!quiet && write(p[1], "x", 1) != 1))
        return 2;
    pthread_t t;
    for (int i = 0; i < nw; i++)
        pthread_create(&t, NULL, waiter, NULL);
    usleep(100000);
    struct kevent64_s ch[4], out;
    int errev = strcmp(mode, "errev") == 0;
    for (long i = 0; i < iters; i++) {
        memset(ch, 0, sizeof(ch));
        int n;
        if (strcmp(mode, "reenable") == 0) {
            /* EV_ENABLE on an enabled knote, then EV_DELETE: before D327 the first eventfd stayed in epoll, raised */
            ch[0] = (struct kevent64_s){ .ident = 7, .filter = EVFILT_USER, .flags = EV_ADD | EV_CLEAR };
            ch[1] = (struct kevent64_s){ .ident = 7, .filter = EVFILT_USER, .fflags = NOTE_TRIGGER };
            ch[2] = (struct kevent64_s){ .ident = 7, .filter = EVFILT_USER, .flags = EV_ENABLE };
            ch[3] = (struct kevent64_s){ .ident = 7, .filter = EVFILT_USER, .flags = EV_DELETE };
            kevent64_impl(kq, ch, 4, &out, 1, KEVENT_FLAG_IMMEDIATE, NULL);
            if (nw == 0)
                check_freed(mode, i);
            kevent64_impl(kq, NULL, 0, &out, 1, KEVENT_FLAG_IMMEDIATE, NULL);
            kevent64_impl(kq, NULL, 0, &out, 1, KEVENT_FLAG_IMMEDIATE, NULL);
            continue;
        }
        if (strcmp(mode, "read") == 0 || quiet || errev) {
            ch[0] = (struct kevent64_s){ .ident = (uint64_t)p[0], .filter = EVFILT_READ, .flags = EV_ADD };
            ch[1] = (struct kevent64_s){ .ident = (uint64_t)p[0], .filter = EVFILT_READ, .flags = EV_DELETE };
            n = 2;
        } else {
            ch[0] = (struct kevent64_s){ .ident = 7, .filter = EVFILT_USER, .flags = EV_ADD | EV_CLEAR };
            ch[1] = (struct kevent64_s){ .ident = 7, .filter = EVFILT_USER, .fflags = NOTE_TRIGGER };
            ch[2] = (struct kevent64_s){ .ident = 7, .filter = EVFILT_USER, .flags = EV_DELETE };
            n = 3;
        }
        kevent64_impl(kq, ch, n, &out, 1, errev ? KEVENT_FLAG_ERROR_EVENTS : KEVENT_FLAG_IMMEDIATE, NULL);
        if (nw == 0)
            check_freed(mode, i);
    }
    long live, peak, freed;
    fl_knotes(&live, &peak, &freed);
    if (nw == 0 && freed < iters) { /* the count must see every knote, or the check above proves nothing */
        printf("FAIL %s: the knote count saw %ld frees for %ld changelists\n", mode, freed, iters);
        fflush(stdout);
        _exit(1);
    }
    struct rusage ru;
    getrusage(RUSAGE_SELF, &ru);
    long peak_mb = ru.ru_maxrss / 1024;
    if (max_mb > 0 && peak_mb > max_mb) {
        printf("FAIL %s: peak RSS %ld MB after %ld add-then-delete changelists with %d waiters, bound %ld MB\n", mode,
            peak_mb, iters, nw, max_mb);
        fflush(stdout);
        _exit(1);
    }
    printf("PASS %s: %ld add-then-delete changelists with %d waiters, no use of a freed knote, %ld knotes freed, "
        "peak %ld allocated, peak RSS %ld MB\n", mode, iters, nw, freed, peak, peak_mb);
    fflush(stdout);
    _exit(0);
}
PROBE
build() { # build NAME EXTRA_CFLAGS...
    local name=$1 objs=() f o hook
    shift
    local flags=(-std=gnu11 -O1 -g "$@" -w -include "$tmp/inc/pre.h" -DDARLING=1 -D_GNU_SOURCE -DNDEBUG
        -DHAVE_SYS_EVENTFD_H=1 -DHAVE_SYS_TIMERFD_H=1 -DHAVE_SYS_SIGNALFD_H=1
        -I"$tmp/inc" -I"$src/include" -I"$src/src/common")
    for f in common/filter.c common/knote.c common/map.c common/kevent.c common/kqueue.c linux/platform.c linux/read.c \
            linux/write.c linux/sock.c linux/user.c linux/timer.c linux/signal.c linux/vnode.c linux/fs.c darling/listenregistry.c; do
        o=$tmp/$name-$(echo "$f" | tr / _).o
        case $f in # the knote count (host.c)
            common/knote.c) hook=(-Dcalloc=fl_knote_calloc) ;;
            common/kqueue.c) hook=(-Dfree=fl_kqueue_free) ;;
            *) hook=() ;;
        esac
        ${CC:-cc} "${flags[@]}" "${hook[@]}" -c -o "$o" "$src/src/$f"
        objs+=("$o")
    done
    ${CC:-cc} "${flags[@]}" -c -o "$tmp/$name-host.o" "$tmp/host.c"
    ${CC:-cc} -std=gnu11 -O1 -c -o "$tmp/$name-sockets.o" "$here/socket_state_standins.c"
    objs+=("$tmp/$name-sockets.o")
    ${CC:-cc} -std=gnu11 -O1 -g "$@" -w -I"$tmp/inc" -o "$tmp/$name" "$tmp/probe.c" "$tmp/$name-host.o" "${objs[@]}" -lpthread
}
build asan -fsanitize=address -fno-omit-frame-pointer
build plain
for mode in read user; do
    ASAN_OPTIONS=detect_leaks=0 timeout 120 "$tmp/asan" "$mode" 100000 4
done
ASAN_OPTIONS=detect_leaks=0 timeout 120 "$tmp/asan" reenable 100 0
# Without ASan, so the RSS is the knotes'. With 4 waiters a deleted knote waits for their generation to end, so the peak
# depends on scheduling: 26-87 MB on a quiet host, 327-573 MB at load ~356 (MEASURED). 1 GB is only a backstop.
timeout 120 "$tmp/plain" user 300000 4 1024
# No waiter at all and no wait: each changelist's deleted knote must be freed by the end of that call (counted).
timeout 120 "$tmp/plain" errev 20000 0 1024
# One waiter blocked on a quiet kqueue holds every knote deleted after it entered; 10,000 of them must be reported.
timeout 120 "$tmp/plain" quiet 10000 1 2> "$tmp/quiet.err"
if ! grep -q '^darling: d328-kqueue-pending knotes=' "$tmp/quiet.err"; then
    echo "FAIL quiet: no d328-kqueue-pending report for knotes held by a blocked waiter"
    cat "$tmp/quiet.err"
    exit 1
fi
lines=$(grep -c '^darling: d328-kqueue-pending' "$tmp/quiet.err")
if [ "$lines" -gt 8 ]; then
    echo "FAIL quiet: $lines d328-kqueue-pending reports, want at most 8"
    exit 1
fi
echo "PASS quiet: knotes held by a blocked waiter are reported ($lines lines)"
