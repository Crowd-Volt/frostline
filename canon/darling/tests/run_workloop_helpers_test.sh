#!/usr/bin/env bash
# D472: a thread that is done with one workloop serves the next, no request or event is lost or told twice for it, and at rest none is left. The
# tree's own manager, pumps, dispatchers and what they use are taken from kevent_qos.c and run with real threads, epoll sets and pipes; the
# records' table, the backend's kqueue and the client's callback are stand-ins. "Seconds" of a rest are 20 ms here.
#   run_workloop_helpers_test.sh DARLING_TREE
set -euo pipefail
darling=$(realpath "${1:?usage: run_workloop_helpers_test.sh DARLING_TREE}")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
python3 - "$darling/src/external/xnu/darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/impl/kqueue/kevent_qos.c" > "$tmp/cut.inc" <<'P'
import sys
s = open(sys.argv[1]).read()
def cut(a, b):
    i = s.index(a)
    return s[i:s.index(b, i)]
print('#define HELPERS %d' % ('#define WL_HELPERS_REST ' in s))
first = '/* D472: Darwin' if '/* D472: Darwin' in s else '/* Call under wl_lock. The global manager only starts bounded per-workloop'
print('static void *wl_native_pump(void *); static void *wl_request_pump(void *);')
print(cut(first, 'struct wl_iovec {'))
print(cut('#define WL_PUMP_AWAY', 'static void wl_release_id_if_unused(uint64_t id) {'))
print(cut('#define LINUX_F_SETPIPE_SZ', '/* Call with wl_lock held. Reserve the registration generation'))
print(cut('#define WL_DISPATCHER_IDLE_SECONDS', '/* Diagnostic only, called under wl_lock: at 2^10'))
print(cut('static void *wl_pump(void *unused) {', '#endif\nstatic long measured_kevent_id'))
P
cat > "$tmp/t.c" <<'C'
#define _GNU_SOURCE
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/epoll.h>
#include <sys/eventfd.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

#define LINUX_O_NONBLOCK O_NONBLOCK
#define LINUX_O_CLOEXEC O_CLOEXEC
#define EVFILT_READ (-1)
#define EV_ADD 1
#define EV_DELETE 2
#define EV_ENABLE 4
#define KEVENT_FLAG_ERROR_EVENTS 2
#define KEVENT_FLAG_IMMEDIATE 1
#define DARLING_WQ_KEVENT_MAX 16
#define WL_NATIVE_DATA_BYTES 64
typedef unsigned mach_port_t;
typedef pthread_mutex_t os_unfair_lock;
#define os_unfair_lock_lock pthread_mutex_lock
#define os_unfair_lock_unlock pthread_mutex_unlock
struct kevent64_s { uint64_t ident; int16_t filter; uint16_t flags; int64_t data; };
struct kevent_qos_s { uint64_t ident; int64_t data; };
struct wl_native_note { int unused; };
struct wq_kevent_data { int unused; };
struct wl_record { /* the tree's fields that the cut code uses, and the stand-in's own at the end */
    uint64_t id; int used, present, enabled, pending, active; mach_port_t owner; struct wq_kevent_data *delivery; struct kevent_qos_s event;
    int native_kq, native_created, native_started, delivery_ready, request_ready, request_started; os_unfair_lock native_gate;
    unsigned char *native_data; struct wl_native_note **native_dir; int native_cap, native_retire, gate_waiters;
    int native_kick_r, native_kick_w, native_kick_pid, native_watched, native_rest_s, slot, hnext;
    int note, live;
};
enum { LOOPS = 1500, IDS = 20000, WL_SYNC_LIMIT = 1, WL_SYNC_IPC_LIMIT = 1 };
static struct wl_record table[LOOPS];
static struct { int used; uint64_t id; } wl_sync_notes[1], wl_sync_ipc_notes[1];
#define WLR(i) (&table[i])
static int wl_hwm, wl_ready;
static os_unfair_lock wl_lock = PTHREAD_MUTEX_INITIALIZER;
static uint64_t wl_native_retire_marks, wl_native_retired, wl_native_idle_marks, wl_released, wl_dispatchers, wl_empty_wakes, wl_wait_failures, wl_retired;
static uint64_t wl_signal_sites[3], wl_ready_ups;
static int bad;
#define CHECK_ABORT(what) do { printf("ROW FAIL %s\n", what); fflush(stdout); _exit(1); } while (0)
#define __simple_abort() CHECK_ABORT("the workloops gave up")
#define __simple_printf printf
#define __simple_fprintf(...) ((void)0)
enum { guard_flag_prevent_close = 1, guard_flag_close_on_fork = 2 };
static void guard_table_add(int fd, int flags, void *data) { (void)fd; (void)flags; (void)data; }
static void guard_table_remove(int fd) { (void)fd; }
static long __linux_syscall(long nr, long a, long b, long c, long d, long e, long f)
{
    long r = syscall(nr, a, b, c, d, e, f);
    return r < 0 ? -errno : r;
}
static void sem_up(int *s) { __atomic_add_fetch(s, 1, __ATOMIC_SEQ_CST); syscall(__NR_futex, s, 129, 1, 0, 0, 0); }
static _Atomic long long second = 20000000; /* ns; longer while the threads are counted, so that a busy machine ends no helper's rest */
static int sem_down(int *s, int seconds)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    long long end = t.tv_sec * 1000000000LL + t.tv_nsec + seconds * second;
    t.tv_sec = end / 1000000000; t.tv_nsec = end % 1000000000;
    for (;;) {
        int v = __atomic_load_n(s, __ATOMIC_SEQ_CST);
        if (v > 0) { if (__atomic_compare_exchange_n(s, &v, v - 1, 0, __ATOMIC_SEQ_CST, __ATOMIC_SEQ_CST)) return 1; continue; }
        if (syscall(__NR_futex, s, 137, 0, seconds < 0 ? NULL : &t, NULL, -1) && errno == ETIMEDOUT) return 0;
    }
}
static int darling_kqueue_data_begin(void *d, unsigned long n) { (void)d; (void)n; return 0; }
static unsigned long darling_kqueue_data_end(void) { return 0; }
static void sys_close(int fd) { close(fd); }
/* the backend: an epoll set, as libkqueue's. A note is an eventfd that it empties as it reports it. */
static long sys_kevent64(int kq, const struct kevent64_s *in, int n, struct kevent64_s *out, int room, unsigned flags, const struct timespec *t)
{
    if (n) {
        struct epoll_event e = { .events = EPOLLIN, .data.fd = (int)in->ident };
        return epoll_ctl(kq, in->flags & EV_DELETE ? EPOLL_CTL_DEL : EPOLL_CTL_ADD, (int)in->ident, &e) ? -errno : 0;
    }
    struct epoll_event e[16];
    int got = epoll_wait(kq, e, room < 16 ? room : 16, flags & KEVENT_FLAG_IMMEDIATE ? 0 : t ? (int)((t->tv_sec * 1000 + t->tv_nsec / 1000000) / 50) : -1), k = 0;
    if (got < 0) return -errno;
    for (int i = 0; i < got; i++) {
        struct kevent64_s x = { .ident = (uint64_t)e[i].data.fd, .filter = EVFILT_READ };
        uint64_t v; struct pollfd p = { .fd = e[i].data.fd, .events = POLLOUT };
        if (poll(&p, 1, 0) == 1) { if (read(e[i].data.fd, &v, 8) != 8) continue; x.data = (int64_t)v; } /* the reading end of a pipe is never ready to write */
        out[k++] = x;
    }
    return k;
}
static int wl_native_live_locked(struct wl_record *w) { return w->live; }
static int wl_native_idle_locked(struct wl_record *w) { return !w->live && !w->present && !w->pending && !w->active && !w->request_started; }
static int wl_decode_events(struct wl_record *w, struct kevent64_s *raw, struct kevent_qos_s *out, uint64_t *g, int n)
{ (void)w; for (int i = 0; i < n; i++) { out[i].data = raw[i].data; g[i] = 1; } return 0; }
static void wl_unhash_locked(struct wl_record *w) { (void)w; }
static void wl_freed_locked(struct wl_record *w) { (void)w; }
static void wl_native_dir_free(struct wl_native_note **d) { (void)d; }
static void wl_eagain_backoff(int site, unsigned attempt) { (void)site; (void)attempt; usleep(1000); }
static void wl_report_manager(const char *why) { (void)why; }
static int wl_power_from(uint64_t n, uint64_t first) { return n >= first && !(n & (n - 1)); }
static void wl_native_kick(struct wl_record *w);
static int wl_native_idle_locked(struct wl_record *w);
static long made;
static int counted_create(pthread_t *t, const pthread_attr_t *a, void *(*f)(void *), void *x) { __atomic_add_fetch(&made, 1, __ATOMIC_RELAXED); return pthread_create(t, a, f, x); }
static void wl_deliver(struct wl_record *w, struct kevent_qos_s *e, uint64_t *g, int n, int claimed);
#define pthread_create counted_create
#include "cut.inc"
#undef pthread_create

static long told[IDS]; /* by id: how much of requests or events reached it */
static _Atomic int inside, together; /* callbacks that run now; a callback waits until so many do */
static pthread_mutex_t meet = PTHREAD_MUTEX_INITIALIZER;
static pthread_cond_t met = PTHREAD_COND_INITIALIZER;
static void wl_deliver(struct wl_record *w, struct kevent_qos_s *e, uint64_t *g, int n, int claimed)
{
    (void)g;
    for (int i = 0; i < n; i++) __atomic_add_fetch(&told[w->id], claimed ? 1 : e[i].data, __ATOMIC_SEQ_CST);
    if (together) {
        pthread_mutex_lock(&meet);
        if (++inside >= together) pthread_cond_broadcast(&met);
        while (inside < together) pthread_cond_wait(&met, &meet);
        pthread_mutex_unlock(&meet);
    }
    if (!claimed) return;
    pthread_mutex_lock(&wl_lock);
    w->active = 0;
    if (w->pending) wl_request_signal(w, 2);
    pthread_mutex_unlock(&wl_lock);
}
static void row(const char *what, int ok) { printf("ROW %s %s\n", ok ? "PASS" : "FAIL", what); fflush(stdout); bad |= !ok; }
static int entries(const char *folder) { DIR *d = opendir(folder); int n = -3; if (!d) return -1; while (readdir(d)) n++; closedir(d); return n + 1; }
static int threads(void) { return entries("/proc/self/task"); }
static struct wl_record *takes(uint64_t id) /* the record of ID, a new one when there is none; wl_lock is held */
{
    int free = -1;
    for (int i = 0; i < wl_hwm; i++) if (table[i].used && table[i].id == id) return &table[i]; else if (!table[i].used && free < 0) free = i;
    if (free < 0) free = wl_hwm < LOOPS ? __atomic_fetch_add(&wl_hwm, 1, __ATOMIC_ACQ_REL) : -1;
    if (free < 0) CHECK_ABORT("the table is full");
    table[free].slot = free; table[free].id = id; table[free].used = 1;
    return &table[free];
}
static int asks(uint64_t id) /* the workloop has something to run: 1 = it was not asked for already */
{
    pthread_mutex_lock(&wl_lock);
    struct wl_record *w = takes(id);
    int fresh = !w->pending;
    w->present = w->enabled = 1;
    uint64_t manager_told = wl_ready_ups;
    if (fresh) { w->pending = 1; wl_request_signal(w, 1); }
    if (wl_ready_ups == manager_told && !w->request_started) CHECK_ABORT("a request that nobody serves, or whose record looks free while it is served");
    pthread_mutex_unlock(&wl_lock);
    return fresh;
}
static void ends(uint64_t id)
{
    pthread_mutex_lock(&wl_lock);
    struct wl_record *w = takes(id);
    w->present = w->enabled = 0;
    wl_release_if_unused(w);
    pthread_mutex_unlock(&wl_lock);
}
static struct wl_record *opens(uint64_t id) /* a workloop with a note */
{
    pthread_mutex_lock(&wl_lock);
    struct wl_record *w = takes(id);
    w->live = 1; w->note = eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC); w->native_data = calloc(1, 64);
    w->native_kq = epoll_create1(EPOLL_CLOEXEC); w->native_created = 1;
    wl_native_kick_create(w);
    struct kevent64_s in = { .ident = (uint64_t)w->note, .flags = EV_ADD }; struct timespec zero = { 0, 0 };
    if (sys_kevent64(w->native_kq, &in, 1, NULL, 0, 0, &zero)) CHECK_ABORT("no note");
#if HELPERS
    wl_pump_wanted(w);
#else
    w->native_started = 2; sem_up(&wl_ready);
#endif
    pthread_mutex_unlock(&wl_lock);
    return w;
}
static void closes(struct wl_record *w)
{
    pthread_mutex_lock(&wl_lock);
    close(w->note); w->live = 0; wl_release_if_unused(w);
    pthread_mutex_unlock(&wl_lock);
}
static int waits(uint64_t id, long for_) { for (int i = 0; i < 20000; i++) { if (__atomic_load_n(&told[id], __ATOMIC_SEQ_CST) >= for_) return 1; usleep(100); } return 0; }
static int gone(void) { int n = 0; pthread_mutex_lock(&wl_lock); for (int i = 0; i < wl_hwm; i++) n += table[i].used; pthread_mutex_unlock(&wl_lock); return n == 0; }
static long asked[IDS];
static void *asker(void *seed)
{
    unsigned s = (unsigned)(uintptr_t)seed;
    for (int i = 0; i < 400; i++) { /* pauses about as long as a helper rests: it is given work in the moment in which it ends */
        uint64_t id = 10000 + (uintptr_t)seed * 1000 + rand_r(&s) % 400;
        if (rand_r(&s) & 1) { asked[id] += asks(id); }
        else {
            struct wl_record *w = opens(id + 400); uint64_t v = 1;
            asked[id + 400]++;
            if (write(w->note, &v, 8) != 8 || !waits(id + 400, asked[id + 400])) CHECK_ABORT("an event was lost");
            closes(w);
            for (;;) { pthread_mutex_lock(&wl_lock); int still = w->used && w->id == id + 400; pthread_mutex_unlock(&wl_lock); if (!still) break; usleep(200); }
        }
        usleep(rand_r(&s) % 4 ? 200 : 95000 + rand_r(&s) % 10000);
    }
    return NULL;
}

int main(void)
{
    alarm(150);
    const int off = getenv("FROSTLINE_WL_HELPERS") != NULL, many = 400;
    pthread_t manager; pthread_create(&manager, NULL, wl_pump, NULL);
    usleep(20000);
    int base = threads(), ok = 1;
    second *= 20;
    for (int id = 1; id <= many; id++) { asks(id); ok &= waits(id, 1); ends(id); }
    printf("%ld threads for %d workloops with one request each, one after the other\n", made, many);
    row(off ? "switched off: each workloop is served, by a thread of its own" : "each is served, and a thread that is done serves the next", ok && (off ? made > 300 : made <= 60));
    if (off) return bad;
    made = 0;
    for (int id = 1001; id <= 1000 + many; id++) { struct wl_record *w = opens(id); uint64_t v = 5; if (write(w->note, &v, 8) != 8) return 1; ok &= waits(id, 5); closes(w); }
    printf("%ld threads for %d workloops with a note each, one after the other\n", made, many);
    row("the same for workloops with notes", ok && made <= 60);
    usleep(20000); second /= 20;
    together = 100;
    for (int id = 2001; id <= 2100; id++) asks(id);
    for (int id = 2001; id <= 2100; id++) ok &= waits(id, 1);
    for (int i = 0; i < 2000 && inside < 100; i++) usleep(1000);
    row("a hundred at once, each waiting for all others, are all served at once", ok && inside == 100);
    for (int id = 2001; id <= 2100; id++) ends(id);
    together = 0;
    int most = 0;
    for (int i = 0; i < 4300 && (i < 300 || !gone() || i % 300); i++) {
#if HELPERS
        pthread_mutex_lock(&wl_lock); if (wl_helpers_resting > most) most = wl_helpers_resting; pthread_mutex_unlock(&wl_lock);
#endif
        usleep(1000);
    }
    usleep(300000);
#if HELPERS
    printf("at most %d helpers rested\n", most);
    row("of a hundred that are done at once no more than the bound rest", most > 1 && most <= WL_HELPERS_REST);
#endif
    row("at rest every record is given back and no helper is left", gone() && threads() == base);
#if HELPERS
    row("nor counted as one that rests", !wl_helpers && !wl_helpers_resting);
#endif
    pthread_t t[6]; for (uintptr_t i = 0; i < 6; i++) pthread_create(&t[i], NULL, asker, (void *)i);
    for (int i = 0; i < 6; i++) pthread_join(t[i], NULL);
    usleep(300000);
    long all = 0, wrong = 0; for (int i = 10000; i < IDS; i++) { all += asked[i]; wrong += asked[i] != told[i]; }
    printf("%ld requests and events about the moment in which a helper ends\n", all);
    row("each told once", wrong == 0 && all > 2000);
    int one = 0;
#if HELPERS
    one = __atomic_load_n(&wl_watch_fd, __ATOMIC_RELAXED) >= 0; /* the thread that waits for the whole set */
#endif
    for (int i = 0; i < 1000 && threads() > base + one; i++) usleep(1000);
    row("and at rest again none is left", threads() <= base + one);
    return bad;
}
C
"${CC:-cc}" -std=gnu11 -O1 -g -Wall -Wno-unused-function -Wno-unused-variable -fsanitize="${SAN:-address,undefined}" -pthread -I"$tmp" -o "$tmp/t" "$tmp/t.c"
r=0
"$tmp/t" || r=1
FROSTLINE_WL_HELPERS=0 "$tmp/t" || r=1
exit $r
