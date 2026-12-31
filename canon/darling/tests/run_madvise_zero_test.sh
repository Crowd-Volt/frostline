#!/usr/bin/env bash
# D286 and after: madvise gives memory back, never reports a zeroing that did not happen, and never brings older bytes back. The real sys_madvise is compiled from the tree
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
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <unistd.h>
#undef MADV_FREE
#undef ENOTSUP
#define ENOTSUP 45 /* <sys/errno.h> of macOS; the host's value is 95 */
static int calls, last_advice, old_linux;
static long linux_call(long nr, long a, long b, long c, long d, long e, long f)
{
    if (nr == __NR_madvise) {
        calls++;
        last_advice = c;
    }
    if (nr == __NR_ioctl && old_linux)
        return -ENOTTY;   /* before 6.11 */
    long r = syscall(nr, a, b, c, d, e, f);
    return r < 0 ? -errno : r;
}
#define LINUX_SYSCALL(...) LINUX_SYSCALL_(__VA_ARGS__, 0, 0, 0, 0, 0, 0)
#define LINUX_SYSCALL_(nr, a, b, c, d, e, f, ...) linux_call(nr, (long)(a), (long)(b), (long)(c), (long)(d), (long)(e), (long)(f))
static int errno_linux_to_bsd(int e) { return e; }
static int can_ask;   /* Linux says which mapping holds an address (6.11) */
STUB
    query="$darling/src/external/xnu/darling/src/libsystem_kernel/emulation/src/common/maps_query.h"
    grep -v '^#include' "$query" | sed 's/^static int maps_query_base/__attribute__((unused)) &/'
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
    /* What a program zeroed and gave back holds zeros, whatever the core has put under it: Apple's allocator zeroes a large block, gives
     * its pages back with FREE_REUSABLE and hands it out as zeroed (D473). OLD_LINUX: the same without the question of Linux 6.11. */
    struct maps_query q;
    int maps = open("/proc/self/maps", O_RDONLY);
    can_ask = maps >= 0 && maps_query(maps, (unsigned long)p, &q, 0, 0) == 1;
    int copy = memfd_create("darling-ool", MFD_ALLOW_SEALING), other = memfd_create("t2", 0);
    CHECK(copy >= 0 && other >= 0 && ftruncate(copy, 4 * P) == 0 && ftruncate(other, 4 * P) == 0);
    char *w = mmap(NULL, 4 * P, PROT_READ | PROT_WRITE, MAP_SHARED, copy, 0);
    CHECK(w != MAP_FAILED);
    memset(w, 'o', 4 * P);
    CHECK(munmap(w, 4 * P) == 0 && fcntl(copy, F_ADD_SEALS, F_SEAL_WRITE | F_SEAL_SHRINK | F_SEAL_GROW) == 0);
    for (int round = 0; round < 4; round++) {
        int advice = round & 1 ? 7 : 5;
        old_linux = round > 1;
        /* one of the core's copies over the middle of a buffer, as a large vm_copy leaves it: written since (copied pages), and untouched */
        char *b = some(12, anon, -1);
        CHECK(mmap(b + 4 * P, 4 * P, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_FIXED, copy, 0) == b + 4 * P && all(b + 4 * P, 4 * P, 'o'));
        memset(b, 0, 12 * P);
        CHECK(sys_madvise(b, 12 * P, advice) == 0 && all(b, 12 * P, 0));
        memset(b, 'k', 12 * P);   /* it can be used again at once */
        CHECK(all(b, 12 * P, 'k'));
        CHECK(sys_madvise(b + 5 * P, 6 * P, advice) == 0 && all(b, 5 * P, 'k') && all(b + 11 * P, P, 'k'));
        if (can_ask && !old_linux) {   /* and the memory went back: neither the pages nor the copy is held */
            CHECK(held(b, 12) == 6 && all(b + 5 * P, 6 * P, 0));
            CHECK(maps_query(maps, (unsigned long)b + 5 * P, &q, 0, 0) == 1 && q.inode == 0 && (q.rights & 15) == 3);
        }
        CHECK(munmap(b, 12 * P) == 0);
        /* pages of the copy that nobody wrote to since are given back too: they may read as before or as zeros, nothing else */
        char *u = mmap(NULL, 4 * P, PROT_READ | PROT_WRITE, MAP_PRIVATE, copy, 0);
        CHECK(u != MAP_FAILED && sys_madvise(u, 4 * P, advice) == 0 && all(u, 4 * P, can_ask && !old_linux ? 0 : 'o'));
        CHECK(munmap(u, 4 * P) == 0);
        /* a file that the program itself mapped, and shared memory that somebody else reads: every byte stays */
        char *f1 = mmap(NULL, 4 * P, PROT_READ | PROT_WRITE, MAP_PRIVATE, other, 0);
        CHECK(f1 != MAP_FAILED);
        memset(f1, 'y', 4 * P);
        CHECK(sys_madvise(f1, 4 * P, advice) == 0 && all(f1, 4 * P, 'y') && munmap(f1, 4 * P) == 0);
        int shared = memfd_create("darling-memory-entry", 0);
        CHECK(shared >= 0 && ftruncate(shared, 4 * P) == 0);
        char *mine = some(4, MAP_SHARED, shared), *theirs = mmap(NULL, 4 * P, PROT_READ | PROT_WRITE, MAP_SHARED, shared, 0);
        CHECK(theirs != MAP_FAILED && sys_madvise(mine, 4 * P, advice) == 0 && all(theirs, 4 * P, 'x') && all(mine, 4 * P, 'x'));
        theirs[P] = 'n';
        CHECK(mine[P] == 'n');   /* still one memory */
        CHECK(munmap(mine, 4 * P) == 0 && munmap(theirs, 4 * P) == 0 && close(shared) == 0);
    }
    old_linux = 0;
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
