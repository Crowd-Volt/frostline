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
# D386: a signal reaches its watches whichever thread takes it. The emulation's handler for every signal is a host handler
# here (host.c). A watched signal keeps two descriptors for good, and each watch has two of its own,
# and a third once it had to look again.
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
#undef syscall /* platform.h: the emulation's, which is __linux_syscall below */
extern long syscall(long nr, ...);
const struct filter evfilt_machport = { 0 };
const struct filter evfilt_proc = { 0 };
int darling_kqueue_arena_full(void) { return 0; }
int __close_for_kqueue(int fd) { return close(fd); }
/* D386, sigexc.c and sigaction.c: every signal has a handler that tells libkqueue; sig_handlers is the guest's */
void *sig_handlers[32];
void (*__fl_signal_note)(int signum);
int handled;
int signum_bsd_to_linux(int signum) { return signum; }
static void every_signal(int signum)
{
    __fl_signal_note(signum);
    if (sig_handlers[signum] > (void *)1)
        __atomic_add_fetch(&handled, 1, __ATOMIC_SEQ_CST);
}
void __fl_signal_watched(int signum) { signal(signum, every_signal); }
int _dup_4libkqueue(int fd) { int r = dup(fd); return r < 0 ? -errno : r; }
int timer_refused;
int __linux_syscall(int nr, long a1, long a2, long a3, long a4, long a5, long a6)
{
    if (nr == SYS_timerfd_create && timer_refused)
        return -EMFILE;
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
#include <errno.h>
#include <pthread.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <sys/event.h>
#include <sys/mman.h>
#include <sys/ptrace.h>
#include <sys/resource.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <unistd.h>

int kqueue_impl(void);
void kqueue_atfork(void);
int kevent64_impl(int kq, const struct kevent64_s *ch, int nch, struct kevent64_s *ev, int nev, unsigned int flags,
    const struct timespec *ts);

extern void *sig_handlers[32];
extern int handled, timer_refused;
static int kq, failures;
enum { KEPT = 2, WATCH = 2 }; /* descriptors: of a signal once watched, and of each watch */
static const char *current;
#define CHECK(c) do { if (!(c)) { printf("FAIL %s: %s\n", current, #c); failures++; } } while (0)

static int change(int sig, uint16_t flags, unsigned int kflags)
{
    struct kevent64_s ch = { .ident = sig, .filter = EVFILT_SIGNAL, .flags = flags, .udata = 0xfeed };
    struct kevent64_s out;
    return kevent64_impl(kq, &ch, 1, &out, kflags ? 1 : 0, kflags, NULL);
}

/* the events of one wait, up to 4: their number if all are for `sig`, else -1. The wait ends with the first event. 3 s are for one that must
 * come: on a busy machine a thread takes its time to get the signal and to tell */
static int wait_for(int sig, struct timespec ts)
{
    struct kevent64_s out[4];
    memset(out, 0, sizeof(out));
    int n = kevent64_impl(kq, NULL, 0, out, 4, 0, &ts);
    for (int i = 0; i < n; i++)
        if (out[i].ident != (uint64_t)sig || out[i].filter != EVFILT_SIGNAL)
            return -1;
    return n;
}

static int count(int sig) { return wait_for(sig, (struct timespec){ 3, 0 }); }
static int none(int sig) { return wait_for(sig, (struct timespec){ 0, 50 * 1000 * 1000 }) == 0; }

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
    CHECK(none(SIGUSR1));
    CHECK(change(SIGUSR1, EV_DELETE, 0) == 0);
    CHECK(open_fds() == fds + KEPT);
}

static void enable_after_disable(void)
{
    int fds = open_fds();
    CHECK(change(SIGUSR1, EV_ADD, 0) == 0);
    CHECK(change(SIGUSR1, EV_DISABLE, 0) == 0);
    CHECK(open_fds() == fds + KEPT);
    kill(getpid(), SIGUSR1);
    CHECK(immediate_events() == 0);
    CHECK(change(SIGUSR1, EV_ENABLE, 0) == 0);
    CHECK(count(SIGUSR1) == 1); /* what came while it was disabled (XNU counts it on the knote) */
    kill(getpid(), SIGUSR1);
    CHECK(count(SIGUSR1) == 1);
    CHECK(change(SIGUSR1, EV_DELETE, 0) == 0);
    CHECK(open_fds() == fds + KEPT);
}

/* libdispatch's signal source: the delivery disables the knote (and closes its signalfd), EV_ENABLE re-arms it */
static void dispatch_rearm(void)
{
    int fds = open_fds();
    CHECK(change(SIGUSR1, EV_ADD | EV_DISPATCH, 0) == 0);
    kill(getpid(), SIGUSR1);
    CHECK(count(SIGUSR1) == 1);
    CHECK(open_fds() == fds + KEPT);
    CHECK(change(SIGUSR1, EV_ENABLE, 0) == 0);
    CHECK(change(SIGUSR1, EV_ENABLE, 0) == 0);
    CHECK(open_fds() == fds + KEPT + WATCH);
    kill(getpid(), SIGUSR1);
    CHECK(count(SIGUSR1) == 1);
    CHECK(none(SIGUSR1));
    CHECK(change(SIGUSR1, EV_DELETE, 0) == 0);
    CHECK(open_fds() == fds + KEPT);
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
    CHECK(open_fds() == fds + KEPT);
    kill(getpid(), SIGUSR2);
    CHECK(immediate_events() == 0);
}

/* stdin closed: the signalfd gets fd 0. Before D330 that counted as a failure, the knote was freed and fd 0 stayed in
   the epoll set pointing at it. */
static void signalfd_on_fd_zero(void)
{
    int kept = SIGUSR1; /* watched once before: its own two exist, so that fd 0 goes to the watch (round 0), then to the signal */
    CHECK(change(kept, EV_ADD, 0) == 0);
    CHECK(change(kept, EV_DELETE, 0) == 0);
    close(0);
    for (int sig = kept, round = 0; round < 2; round++, sig = SIGUSR2) {
        int fds = open_fds() + (round ? KEPT : 0);
        CHECK(change(sig, EV_ADD | EV_ENABLE, 0) == 0);
        kill(getpid(), sig);
        CHECK(count(sig) == 1);
        CHECK(change(sig, EV_DELETE, 0) == 0);
        CHECK(open_fds() == fds);
        kill(getpid(), sig);
        CHECK(immediate_events() == 0);
    }
}

/* D386 */
static _Atomic int up;
static void *idle(void *arg)
{
    up++;
    for (;;)
        pause();
    return arg;
}

static void threads(int n)
{
    pthread_t t;
    int want = up + n;
    while (n--)
        pthread_create(&t, NULL, idle, NULL);
    while (up < want) /* a thread that is being made blocks every signal, and then the watch takes it */
        usleep(200);
}

static void signal_mask(int how, int sig)
{
    sigset_t set;
    sigemptyset(&set);
    sigaddset(&set, sig);
    pthread_sigmask(how, &set, NULL);
}

static void taken_by_another_thread(void)
{
    sig_handlers[SIGUSR1] = SIG_IGN;
    threads(4); /* before the watch, as an app has them: what the watch does to one thread's mask is not theirs */
    CHECK(change(SIGUSR1, EV_ADD, 0) == 0);
    for (int blocked = 0; blocked < 2; blocked++) { /* the waiting thread blocks the signal in the second round */
        for (int i = 0; i < 100; i++) {
            kill(getpid(), SIGUSR1);
            CHECK(count(SIGUSR1) == 1);
        }
        CHECK(immediate_events() == 0);
        signal_mask(SIG_BLOCK, SIGUSR1);
    }
}

static void two_watches(void)
{
    struct kevent64_s ch = { .ident = SIGUSR1, .filter = EVFILT_SIGNAL, .flags = EV_ADD | EV_UDATA_SPECIFIC }, out[4];
    struct timespec ts = { 0, 50 * 1000 * 1000 };
    int seen[3] = { 0 };
    for (ch.udata = 1; ch.udata <= 2; ch.udata++)
        CHECK(kevent64_impl(kq, &ch, 1, NULL, 0, 0, NULL) == 0);
    for (int i = 0; i < 3; i++)
        kill(getpid(), SIGUSR1);
    for (int i = 0; i < 4; i++) {
        int n = kevent64_impl(kq, NULL, 0, out, 4, 0, &ts);
        for (int k = 0; k < n; k++)
            seen[out[k].udata % 3] += out[k].data;
    }
    CHECK(seen[1] == 3 && seen[2] == 3); /* each: every signal, counted in data */
}

static void blocked_everywhere(void)
{
    signal_mask(SIG_BLOCK, SIGUSR1);
    threads(2);
    kill(getpid(), SIGUSR1);
    CHECK(change(SIGUSR1, EV_ADD, 0) == 0);
    CHECK(immediate_events() == 0); /* it came before the watch */
    for (int i = 0; i < 20; i++) {
        kill(getpid(), SIGUSR1);
        CHECK(count(SIGUSR1) == 1);
    }
}

static double processor_time(void)
{
    struct timespec t;
    clock_gettime(CLOCK_THREAD_CPUTIME_ID, &t);
    return t.tv_sec + t.tv_nsec / 1e9;
}

/* takes what is pending for this thread, which blocks it: how many there were */
static int own_signals(int sig)
{
    struct timespec none = { 0, 0 };
    sigset_t set;
    int n = 0;
    sigemptyset(&set);
    sigaddset(&set, sig);
    while (sigtimedwait(&set, NULL, &none) == sig)
        n++;
    return n;
}

/* a signal to the waiting thread alone, which blocks it; another thread takes it, so it is not the watch's to read. The wait rests. */
static void waits_at_rest(void)
{
    struct kevent64_s out[4];
    struct timespec half = { 0, 500 * 1000 * 1000 };
    threads(1);
    signal_mask(SIG_BLOCK, SIGUSR1);
    CHECK(change(SIGUSR1, EV_ADD, 0) == 0);
    int rest_fds = open_fds();
    pthread_kill(pthread_self(), SIGUSR1);
    double before = processor_time();
    CHECK(kevent64_impl(kq, NULL, 0, out, 4, 0, &half) == 0);
    double used = processor_time() - before;
    CHECK(open_fds() == rest_fds); /* it did not have to look again: no timer */
    if (used > 0.1)
        printf("  %.2f s of processor time in a wait of 0.5 s\n", used);
    CHECK(used <= 0.1);
    kill(getpid(), SIGUSR1); /* and one for the process still arrives, through the other thread */
    CHECK(count(SIGUSR1) == 1);
    CHECK(own_signals(SIGUSR1) == 1);
}

/* every thread blocks it: one sent to the waiting thread hides one sent to the process, which is told all the same */
static void one_behind_another(void)
{
    signal_mask(SIG_BLOCK, SIGUSR1);
    threads(1);
    CHECK(change(SIGUSR1, EV_ADD, 0) == 0);
    pthread_kill(pthread_self(), SIGUSR1);
    kill(getpid(), SIGUSR1);
    CHECK(count(SIGUSR1) == 1);
    CHECK(none(SIGUSR1));
    CHECK(own_signals(SIGUSR1) == 1); /* the thread's own is still the thread's */
}

/* A signal comes while a thread is about to take it, and that thread blocks it instead. Nobody tells the watch then, and Linux does not
 * wake it for the next signal of that number either. To have it at will, a second process holds the thread and changes its mask. */
static struct { _Atomic int thread, held, sent, changed, done, second_us; } *held_thread;
static void *takes_it(void *arg)
{
    signal_mask(SIG_UNBLOCK, SIGUSR1);
    held_thread->thread = syscall(SYS_gettid);
    for (;;)
        pause();
    return arg;
}
enum { HOLDS = 5 };
static void hold(pid_t thread, unsigned long none)
{
    int status;
    CHECK(ptrace(PTRACE_INTERRUPT, thread, 0, 0) == 0);
    CHECK(waitpid(thread, &status, __WALL) == thread);
    CHECK(ptrace(PTRACE_SETSIGMASK, thread, 8, &none) == 0);
}
static double told_after_ms; /* the last signal: from the moment it was sent */
static void held_and_blocked(const int *hold_ms, int rounds, void (*before)(void), void (*after)(int round))
{
    int status = 0;
    unsigned long blocked = 1ul << (SIGUSR1 - 1);
    held_thread = mmap(NULL, 4096, PROT_READ | PROT_WRITE, MAP_SHARED | MAP_ANONYMOUS, -1, 0);
    pid_t pid = fork();
    if (pid == 0) {
        pthread_t t;
        kqueue_atfork();
        kq = kqueue_impl();
        signal_mask(SIG_BLOCK, SIGUSR1);
        int fds = open_fds();
        CHECK(change(SIGUSR1, EV_ADD, 0) == 0);
        pthread_create(&t, NULL, takes_it, NULL);
        for (int i = 1; i <= rounds; i++) {
            while (held_thread->held < i)
                usleep(100);
            if (before && i == 1)
                before(); /* not earlier: the naps above are sleeps of this thread too, and more of them on a busy machine */
            struct timespec sent, told;
            clock_gettime(CLOCK_MONOTONIC, &sent);
            kill(getpid(), SIGUSR1);
            held_thread->sent = i;
            CHECK(count(SIGUSR1) == 1);
            clock_gettime(CLOCK_MONOTONIC, &told);
            told_after_ms = (told.tv_sec - sent.tv_sec) * 1e3 + (told.tv_nsec - sent.tv_nsec) / 1e6;
            if (after)
                after(i);
            while (held_thread->changed < i) /* the second process has not finished with the thread */
                usleep(100);
            held_thread->done = i;
        }
        CHECK(change(SIGUSR1, EV_DELETE, 0) == 0);
        CHECK(before || open_fds() == fds + KEPT);
        _exit(failures != 0);
    }
    while (held_thread->thread == 0)
        usleep(100);
    CHECK(ptrace(PTRACE_SEIZE, held_thread->thread, 0, 0) == 0);
    for (int i = 1; i <= rounds && failures == 0; i++) {
        hold(held_thread->thread, 0);
        held_thread->held = i;
        while (held_thread->sent < i)
            usleep(20);
        usleep(hold_ms[i - 1] * 1000); /* longer than any one look: the thread may be stopped as long as the machine likes */
        CHECK(ptrace(PTRACE_SETSIGMASK, held_thread->thread, 8, &blocked) == 0);
        CHECK(ptrace(PTRACE_CONT, held_thread->thread, 0, 0) == 0);
        held_thread->changed = i;
        while (held_thread->done < i)
            usleep(100);
        if (i == rounds)
            break;
        hold(held_thread->thread, 0); /* it takes what is left */
        CHECK(ptrace(PTRACE_CONT, held_thread->thread, 0, 0) == 0);
        usleep(1000);
    }
    if (failures)
        kill(pid, SIGKILL);
    CHECK(waitpid(held_thread->thread, &status, __WALL) == held_thread->thread); /* the held thread first, or the process does not end */
    CHECK(waitpid(pid, &status, 0) == pid && WIFEXITED(status) && WEXITSTATUS(status) == 0);
}

static void blocked_a_moment_later(void)
{
    held_and_blocked((const int[HOLDS]) { 10, 20, 30, 40, 50 }, HOLDS, NULL, NULL);
}

/* the same with no descriptor left: the watch cannot look at the threads then, so it takes the signal itself, at once */
static void no_descriptor_left(void)
{
    struct rlimit r;
    while (dup(0) >= 0 || errno == EINTR)
        ;
    getrlimit(RLIMIT_NOFILE, &r);
    CHECK(errno == EMFILE);
}
static void blocked_without_a_descriptor(void)
{
    struct rlimit r = { 128, 128 };
    CHECK(setrlimit(RLIMIT_NOFILE, &r) == 0);
    held_and_blocked((const int[HOLDS]) { 10, 20, 30, 40, 50 }, HOLDS, no_descriptor_left, NULL);
}

/* a descriptor to look at the threads, and none for the timer: the watch takes the signal then too, at once */
static double latest;
static void no_timer(void) { timer_refused = 1; }
static void at_once(int round)
{
    if (told_after_ms > latest)
        latest = told_after_ms;
    if (latest >= 250)
        printf("  round %d: told after %.0f ms\n", round, latest);
    CHECK(latest < 250);
}
static void blocked_without_a_timer(void)
{
    held_and_blocked((const int[2]) { 300, 300 }, 2, no_timer, at_once);
}

/* held for a second: the watch does not look 200 times. How often the waiting thread went to sleep tells. */
static long slept(void)
{
    struct rusage u;
    CHECK(getrusage(1 /* RUSAGE_THREAD */, &u) == 0);
    return u.ru_nvcsw;
}
static long slept_before;
static void remember_sleeps(void) { slept_before = slept(); }
static void few_looks(int round)
{
    long times = slept() - slept_before, most = 10 + (long)told_after_ms / 50; /* 30 for a second; it looks 14 times then, 10 times in each further one */
    if (times > most)
        printf("  round %d: the waiting thread woke %ld times in %.0f ms\n", round, times, told_after_ms);
    CHECK(times <= most);
}
static void held_for_long(void)
{
    held_and_blocked((const int[1]) { 1000 }, 1, remember_sleeps, few_looks);
}

/* after a long hold the next signal is looked for soon again, not after 100 ms. The quickest of four counts: the machine may be busy. */
static double quickest = 1e9;
static void soon_again(int round)
{
    if (round > 1 && told_after_ms < quickest)
        quickest = told_after_ms;
    if (round == 5 && quickest >= 60)
        printf("  told after %.0f ms at the soonest\n", quickest);
    CHECK(round < 5 || quickest < 60);
}
static void held_long_then_short(void)
{
    held_and_blocked((const int[5]) { 400, 2, 2, 2, 2 }, 5, NULL, soon_again);
}

/* A debugger holds the thread, first before it takes a signal and then with that signal in hand. A second one comes now: it is a new one,
 * and is looked for after 5 ms, however long the first was waited for. The thread blocks it, so that only a look can tell. */
static int now_us(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (int)(t.tv_sec % 1000 * 1000000 + t.tv_nsec / 1000);
}
static void second_signal(void)
{
    enum { ROUNDS = 4 };
    int status = 0, soonest = 1 << 30;
    unsigned long blocked = 1ul << (SIGUSR1 - 1);
    held_thread = mmap(NULL, 4096, PROT_READ | PROT_WRITE, MAP_SHARED | MAP_ANONYMOUS, -1, 0);
    pid_t pid = fork();
    if (pid == 0) {
        pthread_t t;
        kqueue_atfork();
        kq = kqueue_impl();
        signal_mask(SIG_BLOCK, SIGUSR1);
        CHECK(change(SIGUSR1, EV_ADD, 0) == 0);
        pthread_create(&t, NULL, takes_it, NULL);
        for (int i = 1; i <= ROUNDS; i++) {
            while (held_thread->held < i)
                usleep(100);
            kill(getpid(), SIGUSR1);
            held_thread->sent = i;
            CHECK(count(SIGUSR1) == 1);
            int after = now_us() - held_thread->second_us;
            if (after < soonest)
                soonest = after;
            while (held_thread->changed < i)
                usleep(100);
            held_thread->done = i;
        }
        if (soonest >= 60000)
            printf("  told %d ms after it was sent at the soonest\n", soonest / 1000);
        CHECK(soonest >= 0 && soonest < 60000);
        _exit(failures != 0);
    }
    while (held_thread->thread == 0)
        usleep(100);
    pid_t thread = held_thread->thread;
    CHECK(ptrace(PTRACE_SEIZE, thread, 0, 0) == 0);
    for (int i = 1; i <= ROUNDS && failures == 0; i++) {
        hold(thread, 0);
        held_thread->held = i;
        while (held_thread->sent < i)
            usleep(20);
        usleep(400 * 1000);
        CHECK(ptrace(PTRACE_CONT, thread, 0, 0) == 0);
        CHECK(waitpid(thread, &status, __WALL) == thread && WIFSTOPPED(status) && WSTOPSIG(status) == SIGUSR1); /* it has the first in hand */
        held_thread->second_us = now_us();
        kill(pid, SIGUSR1);
        usleep(2000);
        CHECK(ptrace(PTRACE_SETSIGMASK, thread, 8, &blocked) == 0);
        CHECK(ptrace(PTRACE_CONT, thread, 0, 0) == 0); /* the debugger keeps the first */
        held_thread->changed = i;
        while (held_thread->done < i)
            usleep(100);
    }
    if (failures)
        kill(pid, SIGKILL);
    CHECK(waitpid(thread, &status, __WALL) == thread);
    CHECK(waitpid(pid, &status, 0) == pid && WIFEXITED(status) && WEXITSTATUS(status) == 0);
}

/* the main thread has ended and never blocked the signal: it takes nothing any more, so the signal is the watch's */
static void *after_main(void *arg)
{
    usleep(20000);
    signal_mask(SIG_BLOCK, SIGUSR1);
    CHECK(change(SIGUSR1, EV_ADD, 0) == 0);
    kill(getpid(), SIGUSR1);
    CHECK(count(SIGUSR1) == 1);
    _exit(failures != 0);
    return arg;
}
static void main_thread_ended(void)
{
    pthread_t t;
    signal_mask(SIG_BLOCK, SIGUSR1);
    pthread_create(&t, NULL, after_main, NULL);
    signal_mask(SIG_UNBLOCK, SIGUSR1);
    syscall(SYS_exit, 0); /* not pthread_exit(), which blocks every signal first */
}

static void handler_runs_too(void)
{
    threads(4);
    CHECK(change(SIGUSR1, EV_ADD, 0) == 0);
    signal_mask(SIG_BLOCK, SIGUSR1); /* this thread; the others take it */
    sig_handlers[SIGUSR1] = (void *)2;
    for (int i = 1; i <= 100; i++) {
        kill(getpid(), SIGUSR1);
        CHECK(count(SIGUSR1) == 1);
        for (int ms = 0; ms < 1000 && __atomic_load_n(&handled, __ATOMIC_SEQ_CST) < i; ms++)
            usleep(1000);
        CHECK(__atomic_load_n(&handled, __ATOMIC_SEQ_CST) == i);
    }
}

static void fork_child(void)
{
    int status = 0;
    CHECK(change(SIGUSR1, EV_ADD, 0) == 0);
    pid_t pid = fork();
    if (pid == 0) {
        kill(getpid(), SIGUSR1); /* its own, before the child is set up: the parent must not be told */
        kqueue_atfork();         /* D390: what sys_fork does first */
        kill(getpid(), SIGUSR1); /* it has no watch */
        kq = kqueue_impl();
        CHECK(change(SIGUSR1, EV_ADD, 0) == 0);
        CHECK(immediate_events() == 0);
        kill(getpid(), SIGUSR1);
        CHECK(count(SIGUSR1) == 1);
        _exit(failures != 0);
    }
    CHECK(waitpid(pid, &status, 0) == pid && WIFEXITED(status) && WEXITSTATUS(status) == 0);
    CHECK(none(SIGUSR1));
    kill(getpid(), SIGUSR1);
    CHECK(count(SIGUSR1) == 1);
}

static const struct { const char *name; void (*run)(void); } cases[] = {
    { "an EV_ENABLE on an enabled knote keeps its descriptors", repeated_enable },
    { "a disabled knote gets its descriptors back on enable", enable_after_disable },
    { "an EV_DISPATCH knote re-armed by EV_ENABLE twice delivers once", dispatch_rearm },
    { "add, enable and delete in one changelist (IMMEDIATE), then the signal", one_changelist_immediate },
    { "add, enable and delete in one changelist (ERROR_EVENTS), then the signal", one_changelist_error_events },
    { "EV_ADD|EV_ENABLE twice, then EV_DELETE, then the signal", add_enable_twice },
    { "a descriptor on fd 0 is the knote's, and the signal's", signalfd_on_fd_zero },
    { "a signal that another thread takes reaches the watch", taken_by_another_thread },
    { "two watches on one signal both get every signal", two_watches },
    { "a signal that every thread blocks reaches the watch", blocked_everywhere },
    { "a signal for the waiting thread alone does not keep it busy", waits_at_rest },
    { "a signal for the process behind one for the thread arrives", one_behind_another },
    { "a signal that a thread blocks before it takes it arrives", blocked_a_moment_later },
    { "the same with no descriptor left arrives too", blocked_without_a_descriptor },
    { "the same with no descriptor for the timer is told at once", blocked_without_a_timer },
    { "a thread held for a second does not keep the wait busy", held_for_long },
    { "after a long hold the watch looks soon again", held_long_then_short },
    { "a second signal is looked for soon, however long the first is waited for", second_signal },
    { "a main thread that has ended does not hide a signal", main_thread_ended },
    { "the guest's handler runs as well as the watch", handler_runs_too },
    { "a fork child has watches of its own", fork_child },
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
    printf(failed ? "FAILED %d\n" : "PASS EVFILT_SIGNAL: one set of descriptors a knote, and every signal reaches every watch\n", failed);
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
