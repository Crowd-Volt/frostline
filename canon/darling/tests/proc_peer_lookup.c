/* D351 guest probe: proc_pidinfo (PROC_PIDT_SHORTBSDINFO, PROC_PIDTBSDINFO) and sysctl KERN_PROC_PID of another Darwin process
 * of the same darlingserver when this process cannot read that process's /proc/<pid>, as on a device (hidepid=invisible
 * and one Landlock domain per guest: the open fails). Exits 0 when every check holds.
 * The probe forks its peers first, then confines itself with a Landlock ruleset (raw Linux calls, no privilege) that handles
 * READ_FILE and allows it beneath every top-level folder but /proc, every non-numeric /proc entry and its own /proc/<pid>.
 * Every other /proc/<pid> file then fails to open, the peer's included: EACCES, or ENOENT where the machine's own /proc is mounted
 * with hidepid=invisible (a team machine). Before D351 the peer's lookups answer ESRCH. */
#include <errno.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/sysctl.h>
#include <sys/time.h>
#include <sys/types.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

extern int fl_proc_pidinfo(int, int, uint64_t, void *, int) __asm("_proc_pidinfo");

#define FL_PROC_PIDTBSDINFO 3
#define FL_PROC_PIDT_SHORTBSDINFO 13
struct fl_shortinfo {   /* struct proc_bsdshortinfo */
    uint32_t pid, ppid, pgid, status;
    char comm[16];
    uint32_t flags, uid, gid, ruid, rgid, svuid, svgid, rfu;
};
struct fl_bsdinfo {     /* struct proc_bsdinfo */
    uint32_t flags, status, xstatus, pid, ppid, uid, gid, ruid, rgid, svuid, svgid, rfu1;
    char comm[16], name[32];
    uint32_t nfiles, pgid, pjobc, tdev, tpgid;
    int32_t nice;
    uint64_t start_tvsec, start_tvusec;
};
_Static_assert(sizeof(struct fl_shortinfo) == 64, "proc_bsdshortinfo is 64 bytes");
_Static_assert(sizeof(struct fl_bsdinfo) == 136 && __builtin_offsetof(struct fl_bsdinfo, start_tvsec) == 120, "proc_bsdinfo");

#define CHECK(x) do { if (!(x)) { printf("VERDICT FAIL %s:%d %s (errno %d)\n", __FILE__, __LINE__, #x, errno); \
    fprintf(stderr, "FAIL %s:%d %s (errno %d)\n", __FILE__, __LINE__, #x, errno); exit(1); } } while (0)

/* Linux arm64 system calls, made directly (number in x8, svc #0): Darling's own calls never handle these */
static long linux_call(long nr, long a0, long a1, long a2, long a3, long a4)
{
    register long x8 __asm__("x8") = nr;
    register long x0 __asm__("x0") = a0;
    register long x1 __asm__("x1") = a1;
    register long x2 __asm__("x2") = a2;
    register long x3 __asm__("x3") = a3;
    register long x4 __asm__("x4") = a4;
    __asm__ volatile("svc #0" : "+r"(x0) : "r"(x8), "r"(x1), "r"(x2), "r"(x3), "r"(x4) : "memory", "cc");
    return x0;
}
#define L_OPENAT 56
#define L_CLOSE 57
#define L_GETDENTS64 61
#define L_PRCTL 167
#define L_GETPID 172
#define L_LANDLOCK_CREATE 444
#define L_LANDLOCK_ADD 445
#define L_LANDLOCK_RESTRICT 446
#define L_AT_FDCWD -100
#define L_O_RDONLY 0
#define L_O_DIRECTORY 040000
#define L_O_CLOEXEC 02000000
#define L_O_PATH 010000000
#define L_PR_SET_NO_NEW_PRIVS 38
#define L_ENOENT 2
#define L_EACCES 13
#define LANDLOCK_READ_FILE (1ULL << 2)
#define LANDLOCK_RULE_PATH_BENEATH 1
#define LANDLOCK_CREATE_RULESET_VERSION 1

struct ll_path_beneath { uint64_t allowed; int32_t parent_fd; } __attribute__((packed));

static void allow(long ruleset, const char *path)
{
    long fd = linux_call(L_OPENAT, L_AT_FDCWD, (long)path, L_O_PATH | L_O_CLOEXEC, 0, 0);
    if (fd < 0)
        return;   /* a dangling top-level link: nothing to read there */
    struct ll_path_beneath rule = { LANDLOCK_READ_FILE, (int32_t)fd };
    CHECK(linux_call(L_LANDLOCK_ADD, ruleset, LANDLOCK_RULE_PATH_BENEATH, (long)&rule, 0, 0) == 0);
    linux_call(L_CLOSE, fd, 0, 0, 0, 0);
}

/* every entry of `dir` but those `skip` refuses */
static void allow_entries(long ruleset, const char *dir, int (*skip)(const char *name))
{
    char buf[4096], path[512];
    long fd = linux_call(L_OPENAT, L_AT_FDCWD, (long)dir, L_O_RDONLY | L_O_DIRECTORY | L_O_CLOEXEC, 0, 0);
    CHECK(fd >= 0);
    long n;
    while ((n = linux_call(L_GETDENTS64, fd, (long)buf, sizeof(buf), 0, 0)) > 0) {
        for (long pos = 0; pos < n;) {
            unsigned short reclen = *(unsigned short *)(buf + pos + 16);
            const char *name = buf + pos + 19;
            pos += reclen;
            if (!strcmp(name, ".") || !strcmp(name, "..") || skip(name))
                continue;
            snprintf(path, sizeof(path), "%s%s", dir, name);
            allow(ruleset, path);
        }
    }
    CHECK(n == 0);
    linux_call(L_CLOSE, fd, 0, 0, 0, 0);
}

static int is_proc(const char *name) { return !strcmp(name, "proc"); }
static int is_pid(const char *name) { return name[0] >= '0' && name[0] <= '9'; }

static void confine(void)
{
    long abi = linux_call(L_LANDLOCK_CREATE, 0, 0, LANDLOCK_CREATE_RULESET_VERSION, 0, 0);
    if (abi < 1) {
        printf("VERDICT FAIL this kernel has no Landlock (%ld): the probe cannot hide a peer's /proc\n", abi);
        exit(1);
    }
    uint64_t handled = LANDLOCK_READ_FILE;
    long ruleset = linux_call(L_LANDLOCK_CREATE, (long)&handled, sizeof(handled), 0, 0, 0);
    CHECK(ruleset >= 0);
    allow_entries(ruleset, "/", is_proc);
    allow_entries(ruleset, "/proc/", is_pid);   /* self and thread-self resolve to this process's own folder */
    char own[64];
    snprintf(own, sizeof(own), "/proc/%ld", linux_call(L_GETPID, 0, 0, 0, 0, 0));
    allow(ruleset, own);
    CHECK(linux_call(L_PRCTL, L_PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) == 0);
    CHECK(linux_call(L_LANDLOCK_RESTRICT, ruleset, 0, 0, 0, 0) == 0);
    linux_call(L_CLOSE, ruleset, 0, 0, 0, 0);
}

static long open_stat(int pid)
{
    char path[64];
    snprintf(path, sizeof(path), "/proc/%d/stat", pid);
    long fd = linux_call(L_OPENAT, L_AT_FDCWD, (long)path, L_O_RDONLY | L_O_CLOEXEC, 0, 0);
    if (fd >= 0)
        linux_call(L_CLOSE, fd, 0, 0, 0, 0);
    return fd;
}

static double now_us(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1e6 + t.tv_nsec / 1e3;
}

/* the three lookups of one pid; 1 = all answered, 0 = all refused alike (ESRCH, no data), anything else fails the probe */
struct answer { struct fl_shortinfo s; struct fl_bsdinfo b; struct kinfo_proc k; int s_r, s_e, b_r, b_e; size_t k_len; };

static int look(int pid, struct answer *a)
{
    memset(a, 0, sizeof(*a));
    errno = 0;
    a->s_r = fl_proc_pidinfo(pid, FL_PROC_PIDT_SHORTBSDINFO, 0, &a->s, sizeof(a->s));
    a->s_e = errno;
    errno = 0;
    a->b_r = fl_proc_pidinfo(pid, FL_PROC_PIDTBSDINFO, 0, &a->b, sizeof(a->b));
    a->b_e = errno;
    int mib[4] = {CTL_KERN, KERN_PROC, KERN_PROC_PID, pid};
    a->k_len = sizeof(a->k);
    CHECK(sysctl(mib, 4, &a->k, &a->k_len, NULL, 0) == 0);
    if (a->s_r == (int)sizeof(a->s) && a->b_r == (int)sizeof(a->b) && a->k_len == sizeof(a->k))
        return 1;
    if (a->s_r <= 0 && a->s_e == ESRCH && a->b_r <= 0 && a->b_e == ESRCH && a->k_len == 0)
        return 0;
    printf("ROW mixed pid=%d short=%d/%d bsd=%d/%d kern_proc_len=%zu\n", pid, a->s_r, a->s_e, a->b_r, a->b_e, a->k_len);
    return -1;
}

static double mean_us(int pid, int n)
{
    struct fl_shortinfo s;
    double t0 = now_us();
    for (int i = 0; i < n; i++)
        fl_proc_pidinfo(pid, FL_PROC_PIDT_SHORTBSDINFO, 0, &s, sizeof(s));
    return (now_us() - t0) / n;
}

int main(void)
{
    int self = getpid(), host = getppid(), none = 99999999;
    int ready[2], hold[2];
    CHECK(pipe(ready) == 0 && pipe(hold) == 0);

    /* the peer: a Darwin child of this server, checked in by the time it writes (fork checks in before it returns) */
    pid_t peer = fork();
    CHECK(peer >= 0);
    if (peer == 0) {
        char c = 1;
        close(ready[0]); close(hold[1]);
        if (write(ready[1], &c, 1) != 1) _exit(2);
        while (read(hold[0], &c, 1) < 0 && errno == EINTR) {}
        _exit(0);
    }
    close(ready[1]); close(hold[0]);
    char c;
    CHECK(read(ready[0], &c, 1) == 1);
    /* a child that exited and was reaped: its pid names nothing now */
    pid_t gone = fork();
    CHECK(gone >= 0);
    if (gone == 0) _exit(0);
    CHECK(waitpid(gone, NULL, 0) == gone);

    confine();
    /* the device's condition: the peer's /proc cannot be opened, this process's own can */
    long peer_open = open_stat(peer), own_open = open_stat(self);
    printf("ROW confined peer_stat_open=%ld own_stat_open=%s\n", peer_open, own_open >= 0 ? "ok" : "refused");
    CHECK((peer_open == -L_EACCES || peer_open == -L_ENOENT) && own_open >= 0);

    struct timeval now;
    struct answer a;
    /* this process: the direct read */
    CHECK(look(self, &a) == 1);
    CHECK(a.s.pid == (uint32_t)self && a.b.pid == (uint32_t)self && a.k.kp_proc.p_pid == self);

    /* the peer, through darlingserver: its parent is this process and it started a moment ago */
    int got = look(peer, &a);
    if (got != 1) {
        printf("VERDICT FAIL the peer's lookups are refused (short %d errno %d, bsd %d errno %d, kern.proc %zu bytes): the "
               "pre-D351 answer\n", a.s_r, a.s_e, a.b_r, a.b_e, a.k_len);
        return 1;
    }
    gettimeofday(&now, NULL);
    CHECK(a.s.pid == (uint32_t)peer && a.s.ppid == (uint32_t)self && a.s.pgid == (uint32_t)getpgid(0));
    CHECK(a.b.pid == (uint32_t)peer && a.b.ppid == (uint32_t)self);
    CHECK(a.b.start_tvsec <= (uint64_t)now.tv_sec && (uint64_t)now.tv_sec - a.b.start_tvsec < 300);
    CHECK(a.k.kp_proc.p_pid == peer && a.k.kp_eproc.e_ppid == self);
    CHECK(a.k.kp_proc.p_starttime.tv_sec <= now.tv_sec && now.tv_sec - a.k.kp_proc.p_starttime.tv_sec < 300);
    printf("ROW peer pid=%d ppid=%u comm=%.16s start_age_s=%lld nice=%d\n", peer, a.s.ppid, a.s.comm,
           (long long)now.tv_sec - (long long)a.b.start_tvsec, a.b.nice);

    /* a host process (the harness's python), a pid that does not exist and the reaped child: refused alike */
    struct answer h, n, g;
    CHECK(look(host, &h) == 0 && look(none, &n) == 0 && look(gone, &g) == 0);
    CHECK(h.s_r == n.s_r && h.s_e == n.s_e && g.s_r == n.s_r && g.s_e == n.s_e);
    CHECK(!memcmp(&h.s, &n.s, sizeof(n.s)) && !memcmp(&g.s, &n.s, sizeof(n.s)));
    CHECK(!memcmp(&h.b, &n.b, sizeof(n.b)) && !memcmp(&g.b, &n.b, sizeof(n.b)));
    printf("ROW refused host=%d none=%d gone=%d short=%d errno=%d\n", host, none, gone, n.s_r, n.s_e);

    const int count = 300;
    printf("ROW lookup_us peer=%.1f self=%.1f host=%.1f none=%.1f gone=%.1f n=%d\n", mean_us(peer, count), mean_us(self, count),
           mean_us(host, count), mean_us(none, count), mean_us(gone, count), count);

    close(hold[1]);
    CHECK(waitpid(peer, NULL, 0) == peer);
    printf("VERDICT PASS a confined guest looks up its peer through darlingserver; host, missing and reaped pids are ESRCH\n");
    return 0;
}
