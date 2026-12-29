#!/usr/bin/env bash
# D471: a workloop whose events rest holds no thread, and no event is lost or told twice for it. The tree's own wl_native_pump, wl_pump and what
# they use are taken from kevent_qos.c and run with real threads, real epoll sets and real pipes; an eventfd stands for a native note, and
# only the decoding and the client's callback are stand-ins. The rest is one second here instead of ten.
#   run_workloop_rest_test.sh DARLING_TREE
set -euo pipefail
darling=$(realpath "${1:?usage: run_workloop_rest_test.sh DARLING_TREE}")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
python3 - "$darling/src/external/xnu/darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/impl/kqueue/kevent_qos.c" > "$tmp/cut.inc" <<'P'
import re, sys
s = open(sys.argv[1]).read()
def cut(a, b, start=0):
    i = s.index(a, start)
    return s[i:s.index(b, i)]
out = []
has = '#define WL_PUMP_AWAY' in s
print('#define RESTS %d' % has)
if '/* D472: Darwin' in s:   # who is done with a workloop rests a second for the next one
    out.append(cut('/* D472: Darwin', '/* Call under wl_lock. The global manager only starts').replace('#define WL_HELPER_REST_S 5', '#define WL_HELPER_REST_S 1'))
    out.append(cut('/* D472: call under wl_lock', 'struct wl_iovec {'))
if has:
    out.append(cut('#define WL_PUMP_AWAY', 'static void wl_release_if_unused(struct wl_record *w) {'))
out.append(cut('static void wl_release_if_unused(struct wl_record *w) {', '    if(w->present || w->pending') + '}\n')
out.append(cut('#define LINUX_F_SETPIPE_SZ', '/* Call with wl_lock held. Reserve the registration generation'))
out.append(cut('static void *wl_pump(void *unused) {', '#endif\nstatic long measured_kevent_id'))
out.append(cut('static int wl_native_change(uint64_t id,struct kevent_qos_s *e) {', '/* One dispatcher per used async workloop'))
text = '\n'.join(out)
text = re.sub(r'#define WL_PUMP_REST_S 10\b', '#define WL_PUMP_REST_S 1', text)
print(re.sub(r'#define WL_PUMP_REST_MAX_S 160\b', '#define WL_PUMP_REST_MAX_S 4', text))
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
struct kevent_qos_s { uint64_t ident; int64_t data; unsigned flags; };
struct wl_native_note { int unused; };
struct wq_kevent_data { int unused; };
struct wl_record { /* the tree's fields that the cut code uses, and the stand-in's own at the end */
    uint64_t id; int used, present, enabled, pending, active; mach_port_t owner; struct wq_kevent_data *delivery; struct kevent_qos_s event;
    int native_kq, native_created, native_started, delivery_ready, request_ready, request_started; os_unfair_lock native_gate;
    unsigned char *native_data; struct wl_native_note **native_dir; int native_cap, native_retire, gate_waiters;
    int native_kick_r, native_kick_w, native_kick_pid, native_watched, native_rest_s, slot, hnext;
    int note, live; long got, turns; int zero_now;
};
enum { LOOPS = 40 };
static struct wl_record table[LOOPS];
#define WLR(i) (&table[i])
static int wl_hwm = LOOPS, wl_ready, wl_parked;
static os_unfair_lock wl_lock = PTHREAD_MUTEX_INITIALIZER;
static uint64_t wl_native_retire_marks, wl_native_retired, wl_native_idle_marks, wl_released, wl_dispatchers, wl_empty_wakes, wl_wait_failures;
static int bad;
#define CHECK_ABORT(what) do { printf("ROW FAIL %s\n", what); fflush(stdout); _exit(1); } while (0)
#define __simple_abort() CHECK_ABORT("the pump gave up")
#define __simple_printf printf
#define __simple_fprintf(...) ((void)0)
enum { guard_flag_prevent_close = 1, guard_flag_close_on_fork = 2 };
static int guarded;
static void guard_table_add(int fd, int flags, void *data) { (void)fd; (void)flags; (void)data; __atomic_add_fetch(&guarded, 1, __ATOMIC_RELAXED); }
static void guard_table_remove(int fd) { (void)fd; __atomic_sub_fetch(&guarded, 1, __ATOMIC_RELAXED); }
static int refuse_epoll;
static long __linux_syscall(long nr, long a, long b, long c, long d, long e, long f)
{
    if (refuse_epoll && nr == __NR_epoll_create1) return -EMFILE;
    long r = syscall(nr, a, b, c, d, e, f);
    return r < 0 ? -errno : r;
}
static void sem_up(int *s) { __atomic_add_fetch(s, 1, __ATOMIC_SEQ_CST); syscall(__NR_futex, s, 129, 1, 0, 0, 0); }
static int sem_down(int *s, int seconds)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t); t.tv_sec += seconds;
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
    for (int i = 0; i < LOOPS; i++)
        if (table[i].native_kq == kq && __atomic_load_n(&table[i].zero_now, __ATOMIC_ACQUIRE)) { usleep(2000); __atomic_add_fetch(&table[i].turns, 1, __ATOMIC_RELAXED); return 0; }
    struct epoll_event e[16];
    int got = epoll_wait(kq, e, room < 16 ? room : 16, flags & KEVENT_FLAG_IMMEDIATE ? 0 : t ? (int)(t->tv_sec * 1000 + t->tv_nsec / 1000000) : -1), k = 0;
    if (got < 0) return -errno;
    for (int i = 0; i < got; i++) {
        struct kevent64_s x = { .ident = (uint64_t)e[i].data.fd, .filter = EVFILT_READ };
        int kick = 0;
        for (int j = 0; j < LOOPS; j++) kick |= table[j].native_kick_r == e[i].data.fd + 1;
        if (!kick) { uint64_t v; if (read(e[i].data.fd, &v, 8) != 8) continue; x.data = (int64_t)v; }
        out[k++] = x;
    }
    return k;
}
static int wl_native_live_locked(struct wl_record *w) { return w->live; }
static int wl_native_idle_locked(struct wl_record *w) { return !w->live; }
static int wl_decode_events(struct wl_record *w, struct kevent64_s *raw, struct kevent_qos_s *out, uint64_t *g, int n)
{ (void)w; for (int i = 0; i < n; i++) { out[i].data = raw[i].data; g[i] = 1; } return 0; }
static void wl_deliver(struct wl_record *w, struct kevent_qos_s *e, uint64_t *g, int n, int request)
{ (void)g; (void)request; for (int i = 0; i < n; i++) __atomic_add_fetch(&w->got, e[i].data, __ATOMIC_SEQ_CST); }
static void wl_unhash_locked(struct wl_record *w) { (void)w; }
static void wl_freed_locked(struct wl_record *w) { (void)w; }
static void wl_native_dir_free(struct wl_native_note **d) { (void)d; }
static void wl_eagain_backoff(int site, unsigned attempt) { (void)site; (void)attempt; usleep(1000); }
static int wl_power_from(uint64_t n, uint64_t first) { return n >= first && !(n & (n - 1)); }
static void wl_report_manager(const char *why) { (void)why; }
static void *wl_request_pump(void *w) { return w; }
static void wl_native_kick(struct wl_record *w);
static struct wl_record *wl_find(uint64_t id) { for (int i = 0; i < LOOPS; i++) if (table[i].used && table[i].id == id) return &table[i]; return NULL; }
/* a removal that the backend answers with ENOENT: the note is gone all the same (wl_native_delete_after_enoent) */
static int wl_native_change_inner(uint64_t id, struct kevent_qos_s *e) { (void)e; struct wl_record *w = wl_find(id); close(w->note); w->live = 0; return ENOENT; }
#include "cut.inc"

static void row(const char *what, int ok) { printf("ROW %s %s\n", ok ? "PASS" : "FAIL", what); fflush(stdout); bad |= !ok; }
static int entries(const char *folder) { DIR *d = opendir(folder); int n = -3; if (!d) return -1; while (readdir(d)) n++; closedir(d); return n + 1; }
static int threads(void) { return entries("/proc/self/task"); }
static int within(int ms, int (*is)(void)) { for (; ms > 0; ms -= 5) { if (is()) return 1; usleep(5000); } return is(); }
static void opens(int i)
{
    struct wl_record *w = &table[i];
    pthread_mutex_lock(&wl_lock);
    w->slot = i; w->id = (uint64_t)i + 1; w->used = 1; w->live = 1; w->note = eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC); w->native_data = calloc(1, 64);
    w->native_kq = epoll_create1(EPOLL_CLOEXEC); w->native_created = 1;
    wl_native_kick_create(w);
    struct kevent64_s in = { .ident = (uint64_t)w->note, .flags = EV_ADD }; struct timespec zero = { 0, 0 };
    if (sys_kevent64(w->native_kq, &in, 1, NULL, 0, 0, &zero)) CHECK_ABORT("no note");
    w->native_started = 2; sem_up(&wl_ready);
    pthread_mutex_unlock(&wl_lock);
}
static void tells(int i, uint64_t v) { if (write(table[i].note, &v, 8) != 8) CHECK_ABORT("no event"); }
static int base;
static int all_rest(void) { return threads() <= base + 1; } /* the thread that waits for the whole set */
static int all_pumps(void) { return threads() >= base + LOOPS; }
static long want;
static int all_told(void) { for (int i = 0; i < LOOPS; i++) if (__atomic_load_n(&table[i].got, __ATOMIC_SEQ_CST) != want) return 0; return 1; }
static int first_gone(void) { return !__atomic_load_n(&table[0].used, __ATOMIC_ACQUIRE); }
static int second_gone(void) { return !__atomic_load_n(&table[4].used, __ATOMIC_ACQUIRE); }
static volatile int stop;
static long sent[LOOPS];
static void *teller(void *seed)
{
    unsigned s = (unsigned)(uintptr_t)seed; int me = (int)(uintptr_t)seed;
    while (!stop) { int i = (int)(rand_r(&s) % 5) * 8 + me; tells(i, 1); __atomic_add_fetch(&sent[i], 1, __ATOMIC_RELAXED); usleep(900000 + rand_r(&s) % 200000); }
    return NULL;
}

int main(int argc, char **argv)
{
    alarm(100);
    for (int i = 0; i < LOOPS; i++) pthread_mutex_init(&table[i].native_gate, NULL);
    pthread_t manager; pthread_create(&manager, NULL, wl_pump, NULL);
    usleep(20000); base = threads();
    if (argc > 1 && !strcmp(argv[1], "stays")) { /* told to, or without a descriptor for the set: every pump stays, and works */
        refuse_epoll = argc > 2;
        for (int i = 0; i < LOOPS; i++) opens(i);
        within(2000, all_pumps); usleep(2600000);
        row(refuse_epoll ? "no descriptor for the set: every pump stays" : "switched off: every pump stays", all_pumps());
        for (int i = 0; i < LOOPS; i++) tells(i, 3);
        want = 3; row("and events come", within(1000, all_told));
        return bad;
    }
    int fds = entries("/proc/self/fd");
    for (int i = 0; i < LOOPS; i++) opens(i);
    row("each workloop with a note gets its pump", within(3000, all_pumps));
    row("after the rest no workloop holds a thread: one waits for all of them", within(4000, all_rest));
    for (int i = 0; i < LOOPS; i++) tells(i, 7);
    want = 7; row("an event for each: told once to each, at once", within(500, all_told));
    row("and they rest again", within(5000, all_rest));
#if RESTS
    /* a caller of kevent_id: nobody holds the gate, and its look brings no pump */
    pthread_mutex_lock(&wl_lock);
    int away = table[1].native_started == WL_PUMP_AWAY, free_gate = !pthread_mutex_trylock(&table[1].native_gate);
    if (free_gate) pthread_mutex_unlock(&table[1].native_gate);
    pthread_mutex_unlock(&wl_lock);
    row("the gate of a workloop that rests is free", away && free_gate);
    /* a note's number is closed: the kick reaches the workloop */
    pthread_mutex_lock(&wl_lock); wl_native_kick(&table[2]); pthread_mutex_unlock(&wl_lock);
    int was = threads(); usleep(200000);
    row("a kick brings its pump back", threads() == was + 1);
    within(6000, all_rest);
    row("which rests twice as long, as it came for nothing", table[2].native_rest_s == 2 * WL_PUMP_REST_S && table[3].native_rest_s == WL_PUMP_REST_S);
#endif
    /* its last note goes: the record is given back, with its descriptors */
    pthread_mutex_lock(&wl_lock); close(table[0].note); table[0].live = 0; wl_release_if_unused(&table[0]); pthread_mutex_unlock(&wl_lock);
    row("a workloop that rests and loses its last note is given back", within(3000, first_gone));
    usleep(100000);
    int held = entries("/proc/self/fd") - fds, per = 4; /* the set, the note, two ends of the pipe */
    row("with all its descriptors", held <= (LOOPS - 1) * per + RESTS && guarded == (LOOPS - 1) * 2 + RESTS);
    opens(0);
    /* the same when the backend no longer had the note: the caller is told so, and the record is given back */
    within(5000, all_rest);
    pthread_mutex_lock(&wl_lock);
#if RESTS
    if (table[4].native_started != WL_PUMP_AWAY) /* as measured_kevent_id kicks */
#endif
        wl_native_kick(&table[4]);
    int answer = wl_native_change(table[4].id, &(struct kevent_qos_s){ .flags = EV_DELETE });
    pthread_mutex_unlock(&wl_lock);
    row("one that rests and loses it by a removal that finds nothing is given back too", answer == ENOENT && within(3000, second_gone));
    usleep(100000);
    opens(4);
    /* events that come just when the pumps go, for a while */
    for (int i = 0; i < LOOPS; i++) __atomic_store_n(&table[i].got, 0, __ATOMIC_SEQ_CST);
    pthread_t t[8]; for (uintptr_t i = 0; i < 8; i++) pthread_create(&t[i], NULL, teller, (void *)i);
    sleep(argc > 1 ? (unsigned)atoi(argv[1]) : 12); stop = 1; for (int i = 0; i < 8; i++) pthread_join(t[i], NULL);
    usleep(300000);
    long lost = 0, all = 0; for (int i = 0; i < LOOPS; i++) { lost += sent[i] - table[i].got; all += sent[i]; }
    printf("%ld events about the moment in which a pump goes\n", all); row("none lost, none twice", lost == 0 && all > 50);
#if RESTS
    row("pumps went and came back meanwhile", wl_pumps_back > (uint64_t)LOOPS + 5);
    row("and all rest again, the one that was opened anew too", within(15000, all_rest));
    /* a backend that comes back at once with nothing is not at rest */
    __atomic_store_n(&table[3].zero_now, 1, __ATOMIC_RELEASE);
    pthread_mutex_lock(&wl_lock); wl_native_kick(&table[3]); pthread_mutex_unlock(&wl_lock);
    uint64_t went = wl_pumps_away; clock_t used = clock(); usleep(1700000); used = clock() - used;
    row("a wait that ends early with nothing sends no pump away", wl_pumps_away == went && table[3].turns > 100);
    row("and the one that waits for all hears of it once, not without a pause", used < CLOCKS_PER_SEC * 8 / 10);
#endif
    return bad;
}
C
"${CC:-cc}" -std=gnu11 -O1 -g -Wall -Wno-unused-function -Wno-unused-variable -fsanitize="${SAN:-address,undefined}" -pthread -I"$tmp" -o "$tmp/t" "$tmp/t.c"
r=0; "$tmp/t" "${SECONDS_OF_EVENTS:-12}" || r=1
if grep -q 'RESTS 1' "$tmp/cut.inc"; then
    FROSTLINE_WL_PUMP_REST=0 "$tmp/t" stays || r=1
    "$tmp/t" stays nofd || r=1
fi
exit $r
