/* D287 host probe: the real sys_getdirentries and sys_getdirentries64 (compiled from the tree, with the Linux syscalls going to the
 * host kernel) read real directories through buffers of every size. Every entry must come back exactly once, no record may end
 * beyond the buffer the caller gave, and a buffer too small for the next record must fail instead of dropping it. */
#include <assert.h>
#include <dirent.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <sys/types.h>
#include <unistd.h>

long sys_getdirentries(int fd, char *buf, unsigned int len, long *basep);
long sys_getdirentries64(int fd, char *buf, size_t len, long *basep);

struct rec { char name[260]; };
static struct rec expected[512];
static int nexpected;

static int is_expected(const char *name)
{
    for (int i = 0; i < nexpected; i++)
        if (strcmp(expected[i].name, name) == 0)
            return i;
    return -1;
}

static void make_dir(const char *dir, const unsigned *lengths, int n)
{
    nexpected = 0;
    for (int i = 0; i < n; i++) {
        char name[300];
        unsigned len = lengths[i];
        assert(len >= 2 && len <= 255);
        /* unique by construction: two letters of the index first, filler after */
        name[0] = 'a' + i / 26 % 26;
        name[1] = 'a' + i % 26;
        for (unsigned j = 2; j < len; j++) name[j] = 'a' + (i + j) % 26;
        name[len] = '\0';
        char path[600];
        snprintf(path, sizeof path, "%s/%s", dir, name);
        int fd = open(path, O_CREAT | O_WRONLY, 0600);
        assert(fd >= 0);
        close(fd);
        strcpy(expected[nexpected++].name, name);
    }
    strcpy(expected[nexpected++].name, ".");
    strcpy(expected[nexpected++].name, "..");
}

/* one enumeration; kind 0 = getdirentries, 1 = getdirentries64. returns number of entries, or -errno of a refusal */
static int enumerate(const char *dir, int kind, size_t len, int *seen)
{
    int fd = open(dir, O_RDONLY | O_DIRECTORY);
    assert(fd >= 0);
    size_t guard = 64;
    char *buf = malloc(len + guard);
    int total = 0;
    for (int guard_calls = 0; guard_calls < 10000; guard_calls++) {
        memset(buf, 0xA5, len + guard);
        long base = 0;
        long n = kind == 0 ? sys_getdirentries(fd, buf, (unsigned)len, &base) : sys_getdirentries64(fd, buf, len, &base);
        if (n < 0) { close(fd); free(buf); return (int)n; }
        for (size_t i = 0; i < guard; i++) assert((unsigned char)buf[len + i] == 0xA5); /* nothing written past the buffer */
        assert((size_t)n <= len);                                                        /* nor reported past it */
        if (n == 0) break;
        size_t pos = 0;
        while (pos < (size_t)n) {
            unsigned short reclen;
            const char *name;
            int namlen;
            if (kind == 0) {
                struct { unsigned int d_ino; unsigned short d_reclen; unsigned char d_type, d_namlen; char d_name[]; } *r = (void *)(buf + pos);
                reclen = r->d_reclen; name = r->d_name; namlen = r->d_namlen;
            } else {
                struct { unsigned long long d_ino, d_seekoff; unsigned short d_reclen, d_namlen; unsigned char d_type; char d_name[]; } *r = (void *)(buf + pos);
                reclen = r->d_reclen; name = r->d_name; namlen = r->d_namlen;
            }
            assert(reclen % 4 == 0 && pos + reclen <= (size_t)n);
            assert((int)strlen(name) == namlen);
            int idx = is_expected(name);
            assert(idx >= 0);
            seen[idx]++;
            total++;
            pos += reclen;
        }
    }
    close(fd);
    free(buf);
    return total;
}

static void expect_complete(const char *dir, size_t len, const char *what)
{
    for (int kind = 0; kind < 2; kind++) {
        int seen[512] = {0};
        int got = enumerate(dir, kind, len, seen);
        if (got != nexpected) { fprintf(stderr, "FAIL %s kind=%d len=%zu: %d of %d entries (%d)\n", what, kind, len, got, nexpected, got); exit(1); }
        for (int i = 0; i < nexpected; i++)
            if (seen[i] != 1) { fprintf(stderr, "FAIL %s kind=%d len=%zu: %s seen %d times\n", what, kind, len, expected[i].name, seen[i]); exit(1); }
    }
}

int main(int argc, char **argv)
{
    assert(argc == 2);
    char dir[512];
    snprintf(dir, sizeof dir, "%s/short", argv[1]);
    assert(mkdir(dir, 0700) == 0);
    /* short names: the bug case. 112 bytes held four short names read, three returned */
    unsigned shorts[40];
    for (int i = 0; i < 40; i++) shorts[i] = 2 + i % 4;
    make_dir(dir, shorts, 40);
    static const size_t lens[] = {32, 33, 40, 63, 64, 100, 111, 112, 113, 127, 128, 200, 255, 279, 280, 281, 300, 511, 512, 513, 1000, 2047, 2048, 2049, 4096, 32768};
    for (size_t i = 0; i < sizeof lens / sizeof *lens; i++)
        expect_complete(dir, lens[i], "short names");

    /* mixed lengths up to the longest name (255) with a buffer that fits it */
    snprintf(dir, sizeof dir, "%s/mixed", argv[1]);
    assert(mkdir(dir, 0700) == 0);
    unsigned mixed[60];
    for (int i = 0; i < 60; i++) mixed[i] = i % 3 == 0 ? 255 : (i * 13) % 200 + 6;
    make_dir(dir, mixed, 60);
    static const size_t mlens[] = {280, 281, 300, 400, 560, 561, 1000, 2048, 4096};
    for (size_t i = 0; i < sizeof mlens / sizeof *mlens; i++)
        expect_complete(dir, mlens[i], "mixed names");

    /* a buffer that cannot hold the next record refuses; it never drops it */
    snprintf(dir, sizeof dir, "%s/long", argv[1]);
    assert(mkdir(dir, 0700) == 0);
    unsigned longs[1] = {255};
    make_dir(dir, longs, 1);
    for (int kind = 0; kind < 2; kind++) {
        int seen[512] = {0};
        int got = enumerate(dir, kind, 100, seen);
        assert(got < 0 || got == nexpected);
        if (got >= 0) { for (int i = 0; i < nexpected; i++) assert(seen[i] == 1); }
        /* a buffer big enough then reads the same directory completely */
        got = enumerate(dir, kind, 280, seen);
        assert(got == nexpected);
    }
    puts("getdirentries ok");
    return 0;
}
