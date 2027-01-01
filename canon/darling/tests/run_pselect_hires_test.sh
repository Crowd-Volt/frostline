#!/usr/bin/env bash
# D477: sys_pselect_nocancel takes struct bsd_timespec (nanoseconds) and passes &lmask; sys_select_nocancel converts
# timeval microseconds to timespec nanoseconds; _wait_readable_4libkqueue uses ppoll (works above FD_SETSIZE).
set -euo pipefail
darling=$(realpath "${1:?usage: run_pselect_hires_test.sh DARLING_TREE}")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
emul="$darling/src/external/xnu/darling/src/libsystem_kernel/emulation"
{
    cat <<'STUB'
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/select.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

typedef uint32_t bsd_sigset_t;
typedef uint64_t linux_sigset_t;
#define sigset_t bsd_sigset_t

struct bsd_timeval { long tv_sec; int tv_usec; };
struct bsd_timespec { long tv_sec; long tv_nsec; };

long long __fl_ts_n = 1;
unsigned long long __fl_ts_rel_ns(unsigned long long ns) { return ns; }
int __fl_ts_live = 0;
unsigned long long __fl_ts_app_now(void) { return 0; }
unsigned long long __fl_ts_slice(unsigned long long d, int* last) { *last = 1; return d; }

static long linux_call(long nr, long a, long b, long c, long d, long e, long f) {
    long r = syscall(nr, a, b, c, d, e, f);
    return r < 0 ? -errno : r;
}
#define LINUX_SYSCALL(...) LINUX_SYSCALL_(__VA_ARGS__, 0, 0, 0, 0, 0, 0)
#define LINUX_SYSCALL_(nr, a, b, c, d, e, f, ...) linux_call(nr, (long)(a), (long)(b), (long)(c), (long)(d), (long)(e), (long)(f))
static int errno_linux_to_bsd(int e) { return e; }
static void sigset_bsd_to_linux(const sigset_t* bsd, linux_sigset_t* lin) { *lin = (linux_sigset_t)*bsd; }
static linux_sigset_t tpidrro_emulation_mask_to_linux(linux_sigset_t m, const char* w) { (void)w; return m; }
#define CANCELATION_POINT() do {} while (0)
#undef __NR_select
#undef __NR__newselect
long sys_pselect_nocancel(int nfds, void* rfds, void* wfds, void* efds, const struct bsd_timespec* timeout, const sigset_t* mask);
long sys_select_nocancel(int nfds, void* rfds, void* wfds, void* efds, struct bsd_timeval* timeout);
STUB
    sed -n '/^long sys_pselect(/,$p' "$emul/src/xnu_syscall/bsd/impl/select/pselect.c"
    sed -n '/^long sys_select(/,$p' "$emul/src/xnu_syscall/bsd/impl/select/select.c"
    sed -n '/^int _wait_readable_4libkqueue(/,$p' "$emul/src/linux_premigration/ext/for-libkqueue.c"
    cat <<'PROBE'

static double mono_ms(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec * 1000.0 + ts.tv_nsec / 1e6;
}

#define CHECK(cond, msg) do { if (!(cond)) { printf("FAIL %s (line %d)\n", msg, __LINE__); exit(1); } else { printf("PASS %s\n", msg); } } while (0)

int main(void) {
    int p[2];
    if (pipe2(p, O_CLOEXEC) != 0) return 2;

    // 1. pselect 0.5 ms -> returns 0 in < 50 ms (was 500 ms before D477)
    fd_set set;
    FD_ZERO(&set); FD_SET(p[0], &set);
    struct bsd_timespec ts_half = { 0, 500000 };
    double t0 = mono_ms();
    long r = sys_pselect_nocancel(p[0] + 1, &set, NULL, NULL, &ts_half, NULL);
    double dt = mono_ms() - t0;
    CHECK(r == 0 && dt >= 0.4 && dt < 50.0, "pselect-0.5ms");

    // 2. pselect 1.5 ms -> returns 0 in < 50 ms (was -EINVAL before D477)
    FD_ZERO(&set); FD_SET(p[0], &set);
    struct bsd_timespec ts_15 = { 0, 1500000 };
    t0 = mono_ms();
    r = sys_pselect_nocancel(p[0] + 1, &set, NULL, NULL, &ts_15, NULL);
    dt = mono_ms() - t0;
    CHECK(r == 0 && dt >= 1.4 && dt < 50.0, "pselect-1.5ms");

    // 3. pselect with non-zero signal mask on ready fd -> returns 1 (was EFAULT when mask non-zero)
    if (write(p[1], "x", 1) != 1) return 2;
    FD_ZERO(&set); FD_SET(p[0], &set);
    bsd_sigset_t mask = 1u << (10 - 1); /* SIGUSR1 */
    struct bsd_timespec ts_1s = { 1, 0 };
    r = sys_pselect_nocancel(p[0] + 1, &set, NULL, NULL, &ts_1s, &mask);
    CHECK(r == 1, "pselect-with-nonzero-mask");
    char ch; if (read(p[0], &ch, 1) != 1) return 2;

    // 4. select 1.5 ms timeval -> returns 0 in < 50 ms; invalid tv_usec returns -EINVAL
    FD_ZERO(&set); FD_SET(p[0], &set);
    struct bsd_timeval tv_15 = { 0, 1500 };
    t0 = mono_ms();
    r = sys_select_nocancel(p[0] + 1, &set, NULL, NULL, &tv_15);
    dt = mono_ms() - t0;
    CHECK(r == 0 && dt >= 1.4 && dt < 50.0, "select-1.5ms");

    FD_ZERO(&set); FD_SET(p[0], &set);
    struct bsd_timeval tv_bad = { 0, 1000000 };
    r = sys_select_nocancel(p[0] + 1, &set, NULL, NULL, &tv_bad);
    CHECK(r == -EINVAL, "select-invalid-usec-einval");

    // 5. _wait_readable_4libkqueue via ppoll works for fd >= 1024 as well
    struct rlimit rl;
    int test_fd = p[0];
    int duped = -1;
    if (getrlimit(RLIMIT_NOFILE, &rl) == 0 && rl.rlim_cur > 1100) {
        duped = fcntl(p[0], F_DUPFD_CLOEXEC, 1050);
        if (duped >= 1024) test_fd = duped;
    }
    struct timespec wait_half = { 0, 500000 };
    t0 = mono_ms();
    int wr = _wait_readable_4libkqueue(test_fd, &wait_half);
    dt = mono_ms() - t0;
    CHECK(wr == 0 && dt >= 0.4 && dt < 50.0, "wait-readable-ppoll-timeout");

    if (write(p[1], "y", 1) != 1) return 2;
    wr = _wait_readable_4libkqueue(test_fd, &wait_half);
    CHECK(wr == 1, "wait-readable-ppoll-ready-high-fd");

    // 6. _wait_readable_4libkqueue 1.5 ms waits >= 1.4 ms (not truncated to 1 ms)
    if (read(p[0], &ch, 1) != 1) return 2;
    struct timespec wait_15 = { 0, 1500000 };
    t0 = mono_ms();
    wr = _wait_readable_4libkqueue(test_fd, &wait_15);
    dt = mono_ms() - t0;
    CHECK(wr == 0 && dt >= 1.4 && dt < 50.0, "wait-readable-ppoll-1.5ms");
    if (duped >= 0) close(duped);
    close(p[0]); close(p[1]);
    return 0;
}
PROBE
} > "$tmp/probe.c"
# Also confirm libkqueue's linux_kevent_wait routes fractional-ms timeouts (e.g. 1.5 ms) to linux_kevent_wait_hires.
grep -q 'ts->tv_nsec % 1000000' "$darling/src/external/libkqueue/src/linux/platform.c" || {
    echo "FAIL linux_kevent_wait missing fractional-ms hires check (b5-kevent-1.5-ms)" >&2
    exit 1
}
"${CC:-cc}" -std=gnu11 -O2 -Wall -Wextra -Werror -Wno-unused-function -Wno-unused-parameter "$tmp/probe.c" -o "$tmp/probe"
"$tmp/probe"
