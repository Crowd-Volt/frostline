#!/usr/bin/env bash
# D286: madvise(MADV_ZERO) never reports success without zeroing. The real sys_madvise is compiled from the tree with the
# Linux syscall and the errno conversion stubbed; the Darwin numbers are written out from <sys/mman.h> and <sys/errno.h>.
set -euo pipefail
darling=$(realpath "${1:?usage: run_madvise_zero_test.sh DARLING_TREE}")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
src="$darling/src/external/xnu/darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/impl/mman/madvise.c"
{
    cat <<'STUB'
#include <assert.h>
#include <stdio.h>
#define ENOTSUP 45 /* <sys/errno.h> of macOS; the host's value is 95 */
#define __NR_madvise 233
static int calls, last_advice;
static long fake_linux_madvise(long nr, void *addr, unsigned long len, int advice)
{
    (void)nr; (void)addr; (void)len;
    calls++;
    last_advice = advice;
    return 0;
}
#define LINUX_SYSCALL(nr, ...) fake_linux_madvise(nr, __VA_ARGS__)
static int errno_linux_to_bsd(int e) { return e; }
STUB
    sed -n '/^#define MADV_FREE 5/,$p' "$src"
    cat <<'PROBE'

int main(void)
{
    char page[4096];
    /* MADV_ZERO (11): not a silent success, and nothing is handed to Linux */
    assert(sys_madvise(page, sizeof page, 11) == -ENOTSUP);
    assert(calls == 0);
    /* the neighbouring hints keep their answers: reusable/reuse/free are accepted without a syscall, WILLNEED goes to Linux */
    assert(sys_madvise(page, sizeof page, 5) == 0 && calls == 0);
    assert(sys_madvise(page, sizeof page, 7) == 0 && calls == 0);
    assert(sys_madvise(page, sizeof page, 8) == 0 && calls == 0);
    assert(sys_madvise(page, sizeof page, 3) == 0 && calls == 1 && last_advice == 3);
    puts("madvise_zero ok");
    return 0;
}
PROBE
} > "$tmp/probe.c"
"${CC:-cc}" -std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter "$tmp/probe.c" -o "$tmp/probe"
"$tmp/probe"
echo 'PASS madvise(MADV_ZERO) fails with ENOTSUP instead of succeeding without zeroing'
