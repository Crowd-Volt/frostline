#!/usr/bin/env bash
# D394: a workloop's wake-up pipe holds one page, not 16. The real wl_native_kick_create, wl_native_kick, wl_native_kick_filter and
# wl_native_kick_close are taken from the tree and run on the host's own pipes; the kqueue and the guard table are stand-ins.
# Checked: the size of the pipe; that far more kicks than fit never block and never fail the caller; that one look takes them all
# and the next kick wakes again; and that all of it still holds when Linux refuses the smaller size.
set -euo pipefail
darling=$(realpath "${1:?usage: run_workloop_kick_pipe_test.sh DARLING_TREE}")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
src="$darling/src/external/xnu/darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/impl/kqueue/kevent_qos.c"
{
    cat <<'STUB'
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <stdint.h>
#include <stdio.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

#define LINUX_O_NONBLOCK O_NONBLOCK
#define LINUX_O_CLOEXEC O_CLOEXEC
#define EVFILT_READ (-1)
#define EV_ADD 1
#define EV_ENABLE 4
#define KEVENT_FLAG_ERROR_EVENTS 2
#define KEVENT_FLAG_IMMEDIATE 1
struct kevent64_s { uint64_t ident; int16_t filter; uint16_t flags; int64_t data; };
struct wl_record { int native_kq, native_kick_r, native_kick_w, native_kick_pid; };
enum { guard_flag_prevent_close = 1, guard_flag_close_on_fork = 2 }; /* the second one is there since D390 */
static int guarded;
static void guard_table_add(int fd, int flags, void *data) { (void)fd; (void)flags; (void)data; guarded++; }
static void guard_table_remove(int fd) { (void)fd; guarded--; }
static long sys_kevent64(int kq, const struct kevent64_s *in, int n, struct kevent64_s *out, int m, unsigned flags, const struct timespec *t)
{
    (void)kq; (void)in; (void)n; (void)out; (void)m; (void)flags; (void)t;
    return 0;
}
static int refuse;
static long __linux_syscall(long nr, long a, long b, long c, long d, long e, long f)
{
    if (refuse && nr == __NR_fcntl)
        return -EPERM;
    long r = syscall(nr, a, b, c, d, e, f);
    return r < 0 ? -errno : r;
}
STUB
    # the macro (if the tree has it) and the four functions, as they stand
    sed -n '/^#define LINUX_F_SETPIPE_SZ/p; /^static void wl_native_kick_create(/,/^static void wl_gate_handoff(/p' "$src" | sed '$d'
    cat <<'PROBE'
#define CHECK(x) do { if (!(x)) { fprintf(stderr, "FAIL line %d (%s): %s, errno %d\n", __LINE__, refuse ? "smaller size refused" : "as made", #x, errno); return 1; } } while (0)

static int waiting(int fd) { struct pollfd p = { .fd = fd, .events = POLLIN }; return poll(&p, 1, 0) == 1; }

static int run(int size)
{
    struct wl_record w = { .native_kq = 3 };
    wl_native_kick_create(&w);
    CHECK(w.native_kick_r && w.native_kick_w && guarded == 2);
    int r = w.native_kick_r - 1, wr = w.native_kick_w - 1;
    int is = fcntl(r, F_GETPIPE_SZ);
    CHECK(size ? is == size : is > 0); /* 0: whatever Linux gives, 64 KB or, over fs.pipe-user-pages-soft, 8 */
    size = is;
    CHECK((fcntl(r, F_GETFL) & O_NONBLOCK) && (fcntl(wr, F_GETFL) & O_NONBLOCK) && fcntl(wr, F_GETFD) == FD_CLOEXEC);
    for (int turn = 0; turn < 3; turn++) {
        CHECK(!waiting(r));
        for (int i = 0; i < (turn ? 3 * size : 1); i++)
            wl_native_kick(&w);
        CHECK(waiting(r));
        /* the kick's event goes, the other one stays */
        struct kevent64_s ev[2] = { { .ident = (uint64_t)r, .filter = EVFILT_READ }, { .ident = 77, .filter = EVFILT_READ } };
        CHECK(wl_native_kick_filter(&w, ev, 2) == 1 && ev[0].ident == 77);
    }
    wl_native_kick_close(w.native_kick_r, w.native_kick_w);
    CHECK(guarded == 0 && fcntl(r, F_GETFD) == -1 && fcntl(wr, F_GETFD) == -1);
    return 0;
}

int main(void)
{
    alarm(30); /* a kick that blocks is a failure, not a hang */
    if (run((int)sysconf(_SC_PAGESIZE)))
        return 1;
    refuse = 1;
    if (run(0))
        return 1;
    puts("PASS a workloop's wake-up pipe holds one page, and works at any size");
    return 0;
}
PROBE
} > "$tmp/probe.c"
${CC:-cc} -std=gnu11 -O1 -Wall -Wextra -Werror -o "$tmp/probe" "$tmp/probe.c"
"$tmp/probe"
