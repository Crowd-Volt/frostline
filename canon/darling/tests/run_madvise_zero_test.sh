#!/usr/bin/env bash
# D286 and after: madvise gives memory back and never reports a zeroing that did not happen. The real sys_madvise is compiled from the tree
# and runs against this machine's Linux; the Darwin numbers are written out from <sys/mman.h> and <sys/errno.h>.
set -euo pipefail
darling=$(realpath "${1:?usage: run_madvise_zero_test.sh DARLING_TREE}")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
src="$darling/src/external/xnu/darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/impl/mman/madvise.c"
{
    cat <<'STUB'
#define _GNU_SOURCE
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <unistd.h>
#undef MADV_FREE
#undef ENOTSUP
#define ENOTSUP 45 /* <sys/errno.h> of macOS; the host's value is 95 */
static int calls, last_advice;
static long linux_madvise(long nr, unsigned long addr, unsigned long len, int advice)
{
    calls++;
    last_advice = advice;
    long r = syscall(nr, addr, len, advice);
    return r < 0 ? -errno : r;
}
#define LINUX_SYSCALL(nr, addr, len, advice) linux_madvise(nr, (unsigned long)(addr), len, advice)
static int errno_linux_to_bsd(int e) { return e; }
STUB
    sed -n '/^#define MADV_FREE 5/,$p' "$src"
    cat <<'PROBE'

#define P 4096ul
#define CHECK(x) do { if (!(x)) { printf("line %d: not true: %s\n", __LINE__, #x); exit(1); } } while (0)
static unsigned long held(void *p, int pages)   /* pages of the range that this process has */
{
    unsigned char v[64]; unsigned long n = 0;
    CHECK(mincore(p, pages * P, v) == 0);
    for (int i = 0; i < pages; i++) n += v[i] & 1;
    return n;
}
static char *some(int pages, int flags, int fd)
{
    char *p = mmap(NULL, pages * P, PROT_READ | PROT_WRITE, flags, fd, 0);
    CHECK(p != MAP_FAILED);
    memset(p, 'x', pages * P);
    return p;
}
static int all(const char *p, unsigned long n, char c) { while (n--) if (*p++ != c) return 0; return 1; }

int main(void)
{
    const int anon = MAP_PRIVATE | MAP_ANONYMOUS;
    /* 11, ZERO: private anonymous memory reads as zeros and is no longer held */
    char *p = some(8, anon, -1);
    CHECK(sys_madvise(p + P, 6 * P, 11) == 0);
    CHECK(held(p, 8) == 2);
    CHECK(all(p + P, 6 * P, 0) && all(p, P, 'x') && all(p + 7 * P, P, 'x'));
    /* a range that is not whole pages, and an empty one, are refused and keep their bytes */
    memset(p, 'x', 8 * P);
    CHECK(sys_madvise(p + 100, P, 11) == -ENOTSUP && sys_madvise(p, 100, 11) == -ENOTSUP && sys_madvise(p, 0, 11) == -ENOTSUP);
    CHECK(all(p, 8 * P, 'x'));
    /* a file's private pages, and shared memory: refused, because giving them back would not zero them */
    int fd = memfd_create("t", 0);
    CHECK(fd >= 0 && ftruncate(fd, 4 * P) == 0);
    char *s = some(4, MAP_SHARED, fd);
    CHECK(sys_madvise(s, 4 * P, 11) == -ENOTSUP && all(s, 4 * P, 'x'));
    char *f = mmap(NULL, 4 * P, PROT_READ | PROT_WRITE, MAP_PRIVATE, fd, 0);
    CHECK(f != MAP_FAILED);
    memset(f, 'y', 4 * P);
    CHECK(sys_madvise(f, 4 * P, 11) == -ENOTSUP && all(f, 4 * P, 'y') && all(s, 4 * P, 'x'));
    /* half anonymous, half a file: refused as a whole */
    char *m = some(4, anon, -1);
    CHECK(mmap(m + 2 * P, 2 * P, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_FIXED, fd, 0) != MAP_FAILED);
    memset(m + 2 * P, 'z', 2 * P);
    CHECK(sys_madvise(m, 4 * P, 11) == -ENOTSUP && all(m + 2 * P, 2 * P, 'z'));
    /* a hole in the range: refused */
    char *h = some(3, anon, -1);
    CHECK(munmap(h + P, P) == 0 && sys_madvise(h, 3 * P, 11) == -ENOTSUP);
    /* 7 and 5, FREE_REUSABLE and FREE: whole pages inside the range go, the rest of the first and last page stays */
    for (int advice = 5; advice <= 7; advice += 2) {
        memset(p, 'x', 8 * P);
        CHECK(sys_madvise(p + 100, 6 * P, advice) == 0);
        CHECK(held(p, 8) == 3 && all(p, P, 'x') && all(p + 6 * P, 2 * P, 'x'));
        p[2 * P] = 'n';   /* and can be used again at once */
        CHECK(p[2 * P] == 'n' && p[2 * P + 1] == 0);
        /* shared memory keeps its bytes for everybody; nothing smaller than a page, no range that wraps */
        CHECK(sys_madvise(s, 4 * P, advice) == 0 && all(s, 4 * P, 'x'));
        calls = 0;
        CHECK(sys_madvise(p + 1, P, advice) == 0 && sys_madvise(p, 0, advice) == 0 && sys_madvise(p + 1, -2ul, advice) == 0 && calls == 0);
    }
    /* 8, FREE_REUSE: the pages are wanted again, nothing to do; the hints that both systems share go to Linux */
    calls = 0;
    CHECK(sys_madvise(p, 8 * P, 8) == 0 && sys_madvise(p, 8 * P, 9) == 0 && calls == 0);
    CHECK(sys_madvise(p, 8 * P, 3) == 0 && calls == 1 && last_advice == 3);
    puts("madvise ok");
    return 0;
}
PROBE
} > "$tmp/probe.c"
"${CC:-cc}" -std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter "$tmp/probe.c" -o "$tmp/probe"
"$tmp/probe"
echo 'PASS madvise gives pages back, and MADV_ZERO zeroes or says that it cannot'
