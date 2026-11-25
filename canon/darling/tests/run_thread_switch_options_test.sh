#!/usr/bin/env bash
# Adapted from darlinghq/darling-xnu@a9cd5b954b498cdcff57728dc777364cc561bc89.
set -euo pipefail
darling=$(realpath "${1:?usage: run_thread_switch_options_test.sh DARLING_TREE}")
xnu="$darling/src/external/xnu"
source="$xnu/darling/src/libsystem_kernel/emulation/src/xnu_syscall/mach/impl/mach_traps.c"
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
{
    cat <<'HOST'
#include <assert.h>
#include <errno.h>
#include <stddef.h>
#include <time.h>

typedef int kern_return_t;
typedef unsigned int mach_port_name_t;
typedef unsigned int mach_msg_timeout_t;
#define KERN_SUCCESS 0
#define KERN_INVALID_ARGUMENT 4
#define __NR_nanosleep 1
#define LINUX_SYSCALL(number, req, rem) host_nanosleep(number, req, rem)

static int yields, sleeps, scale = 1, interrupted;
static long long slept_ns;
static void __linux_sched_yield(void) { yields++; }

void __fl_ts_rel(struct timespec *timeout)
{
    long long scaled = (timeout->tv_sec * 1000000000LL + timeout->tv_nsec) * scale;
    timeout->tv_sec = scaled / 1000000000LL;
    timeout->tv_nsec = scaled % 1000000000LL;
}

int host_nanosleep(int number, struct timespec *request, struct timespec *remaining)
{
    assert(number == __NR_nanosleep);
    (void)remaining;
    sleeps++;
    slept_ns = request->tv_sec * 1000000000LL + request->tv_nsec;
    return interrupted ? -EINTR : 0;
}

/* The libc-facing helper models its cerror behavior for the unpatched control. */
int __linux_nanosleep(struct timespec *request, struct timespec *remaining)
{
    int result = host_nanosleep(__NR_nanosleep, request, remaining);
    if (result < 0)
        errno = -result;
    return result;
}
HOST
    sed -n '/^#define[[:space:]]\+SWITCH_OPTION_/p' "$xnu/osfmk/mach/thread_switch.h"
    awk '/^extern (int __linux_nanosleep|void __fl_ts_rel)\(/ { copying = 1 }
         copying { print }
         copying && /^}/ { exit }' "$source"
    cat <<'PROBE'
#define SWITCH(option, timeout) (yields = sleeps = 0, slept_ns = -1, \
    syscall_thread_switch_impl(0, (option), (timeout)))

int main(void)
{
    assert(SWITCH(0, 0) == KERN_SUCCESS && yields == 1 && sleeps == 0);
    assert(SWITCH(0, 5) == KERN_SUCCESS && yields == 1 && sleeps == 0);
    assert(SWITCH(1, 1) == KERN_SUCCESS && yields == 1 && sleeps == 0);
    assert(SWITCH(4, 1) == KERN_SUCCESS && yields == 1 && sleeps == 0);
    assert(SWITCH(2, 3) == KERN_SUCCESS && sleeps == 1 && yields == 0 && slept_ns == 3000000);
    assert(SWITCH(5, 1500) == KERN_SUCCESS && sleeps == 1 && slept_ns == 1500000000);
    assert(SWITCH(2, 0) == KERN_SUCCESS && sleeps == 0 && yields == 1);
    assert(SWITCH(3, 250) == KERN_SUCCESS && sleeps == 1 && slept_ns == 250000);
    assert(SWITCH(6, 1) == KERN_INVALID_ARGUMENT && yields == 0 && sleeps == 0);
    assert(SWITCH(-1, 1) == KERN_INVALID_ARGUMENT);

    interrupted = 1;
    errno = EBUSY;
    assert(SWITCH(5, 3) == KERN_SUCCESS && sleeps == 1 && errno == EBUSY);
    interrupted = 0;

    scale = 4;
    assert(SWITCH(2, 3) == KERN_SUCCESS && sleeps == 1 && slept_ns == 12000000);
    assert(SWITCH(5, 1500) == KERN_SUCCESS && sleeps == 1 && slept_ns == 6000000000LL);
    assert(SWITCH(3, 250) == KERN_SUCCESS && sleeps == 1 && slept_ns == 1000000);
    return 0;
}
PROBE
} > "$tmp/probe.c"
for opt in -O0 -O2; do
    "${CC:-cc}" -std=c11 -Wall -Wextra -Werror -Wno-unused-parameter "$opt" "$tmp/probe.c" -o "$tmp/probe"
    "$tmp/probe"
done
echo 'PASS thread_switch options, scaled timeouts and errno at O0/O2'
