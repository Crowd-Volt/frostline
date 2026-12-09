#!/usr/bin/env bash
# D323: getentropy() reports a failed getrandom() instead of returning 0 with the buffer unfilled. The tree's
# getentropy.c is compiled against its own headers on the host. linux_syscall() makes the real system call (a bad
# buffer gives a real EFAULT) unless a case scripts its result (EINTR, a short read). errno_linux_to_bsd() is the
# identity except ENOSYS (Linux 38, Darwin 78), so a dropped conversion shows.
set -euo pipefail
darling=$(realpath "${1:?usage: run_getentropy_errors_test.sh DARLING_TREE}")
emu=$darling/src/external/xnu/darling/src/libsystem_kernel/emulation
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
mkdir -p "$tmp/darling"
# The tree's linux.h picks its syscall table by __arm64__ (Apple's spelling); GCC on aarch64 defines only __aarch64__.
arch=()
case "$(uname -m)" in
    x86_64) ;;
    aarch64) arch=(-D__arm64__) ;;
    *) echo "getentropy probe needs a 64-bit x86 or ARM host" >&2; exit 2 ;;
esac
ln -s "$emu/include" "$tmp/darling/emulation"
cat > "$tmp/probe.c" <<'PROBE'
#include <errno.h>
#include <stdio.h>
#include <string.h>
#include <sys/syscall.h>
#include <unistd.h>

long sys_getentropy(void *buf, unsigned long size);

static int scripted;
static long scripted_ret;
long linux_syscall(long a1, long a2, long a3, long a4, long a5, long a6, int nr)
{
    if (scripted)
        return scripted_ret;
    long r = syscall(nr, a1, a2, a3, a4, a5, a6);
    return r < 0 ? -errno : r;
}
int errno_linux_to_bsd(int err) { return err == -38 ? -78 : err; }

static int failures;
static void expect(const char *what, long got, long want)
{
    if (got != want) {
        printf("FAIL %s: returned %ld, want %ld\n", what, got, want);
        failures++;
    }
}
static long script(long ret, unsigned long size)
{
    char buf[1];
    scripted = 1;
    scripted_ret = ret;
    long got = sys_getentropy(buf, size);
    scripted = 0;
    return got;
}

int main(void)
{
    unsigned char buf[256], poison[256];
    memset(poison, 0xa5, sizeof(poison));
    memcpy(buf, poison, sizeof(buf));
    expect("a 256-byte read succeeds", sys_getentropy(buf, sizeof(buf)), 0);
    expect("a 256-byte read fills the buffer", memcmp(buf, poison, sizeof(buf)) != 0, 1);
    expect("a bad buffer fails with EFAULT", sys_getentropy((void *)1, 16), -EFAULT);
    expect("EINTR is returned", script(-EINTR, 32), -EINTR);
    expect("a Linux errno is converted", script(-38, 32), -78);
    expect("an error with a size above LONG_MAX is returned", script(-EFAULT, ~0UL), -EFAULT);
    expect("a short read fails with EIO", script(31, 32), -EIO);
    expect("an empty request succeeds", script(0, 0), 0);
    printf(failures ? "FAILED\n" : "PASS getentropy returns getrandom's error\n");
    return failures != 0;
}
PROBE
${CC:-cc} -std=gnu11 -O1 -Wall -Wextra -Werror -Wno-error=sign-compare -Wno-unused-parameter "${arch[@]}" -I"$tmp" -o "$tmp/probe" "$tmp/probe.c" \
    "$emu/src/xnu_syscall/bsd/impl/misc/getentropy.c"
"$tmp/probe"
