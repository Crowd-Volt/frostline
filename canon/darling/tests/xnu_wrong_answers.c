/* D284-D287 guest probe: four answers libsystem_kernel used to get wrong. Exits 0 when every check holds.
 *   D284 the BSD IP_MULTICAST_* options read back what was set (they were numbered one too low and landed on a neighbour)
 *   D285 a 64-bit process carries PROC_FLAG_LP64 (0x10), not PROC_FLAG_INEXIT (0x4), in proc_pidinfo's short BSD info
 *   D286 madvise(MADV_ZERO) either zeroes the range or fails with ENOTSUP; it never reports success over stale memory
 *   D287 getdirentries and getdirentries64 return every entry exactly once through small buffers */
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <unistd.h>

#define CHECK(x) do { if (!(x)) { fprintf(stderr, "FAIL %s:%d %s (errno %d)\n", __FILE__, __LINE__, #x, errno); return 1; } } while (0)

#ifndef MADV_ZERO
#define MADV_ZERO 11
#endif

/* proc_info(PROC_INFO_CALL_PIDINFO, pid, PROC_PIDT_SHORTBSDINFO, ...): <sys/proc_info.h> is not in the iOS SDK */
struct short_bsd_info {
    uint32_t pbsi_pid, pbsi_ppid, pbsi_pgid, pbsi_status;
    char pbsi_comm[16];
    uint32_t pbsi_flags;
    uint32_t pbsi_uid, pbsi_gid, pbsi_ruid, pbsi_rgid, pbsi_svuid, pbsi_svgid, pbsi_rfu;
};
#ifndef SYS_proc_info
#define SYS_proc_info 336
#endif
#define PROC_FLAG_INEXIT 0x4
#define PROC_FLAG_LP64 0x10

static int check_ip_options(void)
{
    int s = socket(AF_INET, SOCK_DGRAM, 0);
    CHECK(s >= 0);
    unsigned char v, back;
    socklen_t len;
    for (v = 0; v <= 1; v++) {
        CHECK(setsockopt(s, IPPROTO_IP, IP_MULTICAST_LOOP, &v, sizeof v) == 0);
        back = 0xee; len = sizeof back;
        CHECK(getsockopt(s, IPPROTO_IP, IP_MULTICAST_LOOP, &back, &len) == 0);
        CHECK(back == v);
    }
    v = 7;
    CHECK(setsockopt(s, IPPROTO_IP, IP_MULTICAST_TTL, &v, sizeof v) == 0);
    back = 0xee; len = sizeof back;
    CHECK(getsockopt(s, IPPROTO_IP, IP_MULTICAST_TTL, &back, &len) == 0);
    CHECK(back == 7);
    struct in_addr ifa = { htonl(INADDR_LOOPBACK) }, got = { 0 };
    CHECK(setsockopt(s, IPPROTO_IP, IP_MULTICAST_IF, &ifa, sizeof ifa) == 0);
    len = sizeof got;
    CHECK(getsockopt(s, IPPROTO_IP, IP_MULTICAST_IF, &got, &len) == 0);
    CHECK(got.s_addr == ifa.s_addr);
    close(s);
    return 0;
}

static int check_proc_flags(void)
{
    struct short_bsd_info info;
    memset(&info, 0, sizeof info);
    long n = syscall(SYS_proc_info, 2 /* PROC_INFO_CALL_PIDINFO */, (int)getpid(), 13 /* PROC_PIDT_SHORTBSDINFO */, (uint64_t)0, &info, (int)sizeof info);
    CHECK(n == (long)sizeof info);
    CHECK(info.pbsi_pid == (uint32_t)getpid());
    CHECK((info.pbsi_flags & PROC_FLAG_LP64) == PROC_FLAG_LP64);
    CHECK((info.pbsi_flags & PROC_FLAG_INEXIT) == 0);
    return 0;
}

static int check_madvise_zero(void)
{
    size_t size = 4 * 16384;
    unsigned char *p = mmap(NULL, size, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
    CHECK(p != MAP_FAILED);
    memset(p, 0xaa, size);
    int r = madvise(p, size, MADV_ZERO);
    if (r == 0) {
        for (size_t i = 0; i < size; i++) CHECK(p[i] == 0);   /* success means zeroed */
    } else {
        CHECK(errno == ENOTSUP);                              /* otherwise an honest refusal, memory untouched */
        CHECK(p[0] == 0xaa && p[size - 1] == 0xaa);
    }
    munmap(p, size);
    return 0;
}

/* the legacy getdirentries (196) and getdirentries64 (344): enumerate with a small buffer and compare with the files made */
static int enumerate(const char *dir, int number, size_t bufsize, int expected)
{
    int fd = open(dir, O_RDONLY | O_DIRECTORY);
    CHECK(fd >= 0);
    char *buf = malloc(bufsize + 16);
    CHECK(buf);
    int total = 0, seen_dot = 0, seen_dotdot = 0;
    char seen[64] = { 0 };
    for (int guard = 0; guard < 1000; guard++) {
        memset(buf, 0x5a, bufsize + 16);
        long base = 0;
        long n = syscall(number, fd, buf, (unsigned)bufsize, &base);
        CHECK(n >= 0);
        for (int i = 0; i < 16; i++) CHECK((unsigned char)buf[bufsize + i] == 0x5a);   /* never written past the buffer */
        CHECK((size_t)n <= bufsize);
        if (n == 0) break;
        for (long pos = 0; pos < n; ) {
            uint16_t reclen;
            const char *name;
            if (number == 344) {
                struct { uint64_t ino, seekoff; uint16_t reclen, namlen; uint8_t type; char name[]; } *r = (void *)(buf + pos);
                reclen = r->reclen; name = r->name;
            } else {
                struct { uint32_t ino; uint16_t reclen; uint8_t type, namlen; char name[]; } *r = (void *)(buf + pos);
                reclen = r->reclen; name = r->name;
            }
            CHECK(reclen >= 8 && pos + reclen <= n);
            if (strcmp(name, ".") == 0) seen_dot++;
            else if (strcmp(name, "..") == 0) seen_dotdot++;
            else {
                int idx = atoi(name + 1);                 /* "fNN" */
                CHECK(name[0] == 'f' && idx >= 0 && idx < 64);
                seen[idx]++;
            }
            total++;
            pos += reclen;
        }
    }
    close(fd);
    free(buf);
    CHECK(seen_dot == 1 && seen_dotdot == 1);
    for (int i = 0; i < expected; i++) CHECK(seen[i] == 1);
    CHECK(total == expected + 2);
    return 0;
}

static int check_directory_reads(void)
{
    char dir[] = "dirent_probe.XXXXXX";
    CHECK(mkdtemp(dir) != NULL);
    enum { FILES = 14 };
    for (int i = 0; i < FILES; i++) {
        char path[128];
        snprintf(path, sizeof path, "%s/f%d", dir, i);   /* short names: the case that lost entries */
        int fd = open(path, O_CREAT | O_WRONLY, 0600);
        CHECK(fd >= 0);
        close(fd);
    }
    static const size_t sizes[] = { 48, 64, 100, 112, 128, 281, 1000, 4096 };
    for (size_t i = 0; i < sizeof sizes / sizeof *sizes; i++) {
        if (enumerate(dir, 344, sizes[i], FILES)) { fprintf(stderr, "  getdirentries64 buffer %zu\n", sizes[i]); return 1; }
        if (enumerate(dir, 196, sizes[i], FILES)) { fprintf(stderr, "  getdirentries buffer %zu\n", sizes[i]); return 1; }
    }
    for (int i = 0; i < FILES; i++) {
        char path[128];
        snprintf(path, sizeof path, "%s/f%d", dir, i);
        unlink(path);
    }
    rmdir(dir);
    return 0;
}

int main(void)
{
    if (check_ip_options()) return 1;
    if (check_proc_flags()) return 1;
    if (check_madvise_zero()) return 1;
    if (check_directory_reads()) return 1;
    printf("xnu_wrong_answers ok\n");
    return 0;
}
