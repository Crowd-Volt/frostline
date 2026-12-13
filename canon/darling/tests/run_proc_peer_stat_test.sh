#!/usr/bin/env bash
# D351: proc_pidinfo (PROC_PIDT_SHORTBSDINFO, PROC_PIDTBSDINFO) and sysctl KERN_PROC_PID of another process of the device. A
# device's /proc hides every other guest's /proc/<pid> (hidepid=invisible, one Landlock domain per guest), so the open fails;
# only then, and only for ENOENT, EACCES or EPERM, darlingserver is asked. Compiled from the tree: the client half is the real
# read_string_host, read_proc_stat, stat tokenizer, load_proc/_sysctl_proc (sysctl_proc.c) and _proc_pidinfo_shortbsdinfo/
# _tbsdinfo (proc_info.c), with an openat that refuses chosen /proc/<pid> paths the way a device does; the server half is the
# real peer_stat.hpp (proc_peer_stat_server.cpp) on live child processes and their pidfds. A tree without D351 fails.
set -euo pipefail
darling=$(realpath "${1:?usage: run_proc_peer_stat_test.sh DARLING_TREE}")
here=$(cd "$(dirname "$0")" && pwd)
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
emu="$darling/src/external/xnu/darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd"
ds="$darling/src/external/darlingserver"
d351=()
grep -q '^bool read_proc_stat(' "$emu/helper/misc/sysctl_proc.c" || d351=(-DFL_NO_D351)
[ -f "$ds/internal-include/darlingserver/peer_stat.hpp" ] || d351=(-DFL_NO_D351)
{
    cat <<'STUB'
#define _GNU_SOURCE
#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/resource.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define CHECK(x) do { if (!(x)) { fprintf(stderr, "FAIL %s:%d %s\n", __FILE__, __LINE__, #x); exit(1); } } while (0)

/* Darwin's kinfo_proc fields the code uses (names as in <sys/sysctl.h>) */
struct kinfo_proc {
    struct { int p_pid; int p_flag; char p_comm[17]; int p_stat; int p_priority; int p_nice; struct { long tv_sec; int tv_usec; } p_starttime; } kp_proc;
    struct { int e_ppid; int e_pgid; int e_tdev;
             struct { int p_ruid, p_svuid, p_rgid, p_svgid; } e_pcred; struct { int cr_uid; } e_ucred; } kp_eproc;
};
/* <sys/proc_info.h> of macOS: the 64-byte short info and the 136-byte bsd info (start time at offset 120) */
struct proc_bsdshortinfo {
    uint32_t pbsi_pid, pbsi_ppid, pbsi_pgid, pbsi_status;
    char pbsi_comm[16];
    uint32_t pbsi_flags;
    uint32_t pbsi_uid, pbsi_gid, pbsi_ruid, pbsi_rgid, pbsi_svuid, pbsi_svgid;
    uint32_t pbsi_rfu;
};
struct proc_bsdinfo {
    uint32_t pbi_flags, pbi_status, pbi_xstatus, pbi_pid, pbi_ppid;
    uint32_t pbi_uid, pbi_gid, pbi_ruid, pbi_rgid, pbi_svuid, pbi_svgid, rfu_1;
    char pbi_comm[16];
    char pbi_name[32];
    uint32_t pbi_nfiles, pbi_pgid, pbi_pjobc, e_tdev, e_tpgid;
    int32_t pbi_nice;
    uint64_t pbi_start_tvsec, pbi_start_tvusec;
};
_Static_assert(sizeof(struct proc_bsdshortinfo) == 64, "short info");
_Static_assert(sizeof(struct proc_bsdinfo) == 136 && __builtin_offsetof(struct proc_bsdinfo, pbi_start_tvsec) == 120, "bsd info");
#define PROC_FLAG_LP64 0x10
#define KERN_PROC_ALL 0
#define KERN_PROC_PID 1
#define KERN_PROC_PGRP 2
#define KERN_PROC_SESSION 3
#define KERN_PROC_TTY 4
#define KERN_PROC_UID 5
#define KERN_PROC_RUID 6
#define KERN_PROC_LCID 7
#define P_LP64 0x4
#define P_CONTROLT 0x2
#define SRUN 2
#define SSLEEP 1
#define SSTOP 4
#define SZOMB 5
#define DT_DIR 4
#define BSD_O_RDONLY 0
#define LINUX_O_RDONLY 00
#define LINUX_O_CLOEXEC O_CLOEXEC
#define LINUX_O_DIRECTORY O_DIRECTORY
struct linux_dirent64 { uint64_t d_ino; int64_t d_off; unsigned short d_reclen; unsigned char d_type; char d_name[]; };

/* The device's /proc: with `hidden` set, an open of /proc/<pid>/... of any pid but this process's fails with that errno.
 * Raw Linux calls answer -errno, as LINUX_SYSCALL does. */
static int hidden;
static int opens_refused;
static long fake_syscall(long nr, ...)
{
    va_list ap;
    va_start(ap, nr);
    long a = va_arg(ap, long), b = va_arg(ap, long), c = va_arg(ap, long), d = va_arg(ap, long);
    va_end(ap);
    if (nr == SYS_openat && hidden) {
        const char *path = (const char *)b;
        if (!strncmp(path, "/proc/", 6) && path[6] >= '0' && path[6] <= '9' && atoi(path + 6) != (int)getpid()) {
            opens_refused++;
            return -hidden;
        }
    }
    long r = syscall(nr, a, b, c, d);
    return r < 0 ? -errno : r;
}
#define LINUX_SYSCALL(nr, ...) fake_syscall((long)(nr), ##__VA_ARGS__)
#define __simple_sprintf sprintf
#define __simple_snprintf snprintf
#define __simple_atoi(s, e) atoi(s)
#define __simple_printf(...) ((void)0)
static int sys_getuid(void) { return (int)getuid(); }
static int sys_getgid(void) { return (int)getgid(); }
static int sys_open(const char *path, int flags, int mode) { (void)path; (void)flags; (void)mode; return -ENOENT; }
static long sys_read(int fd, char *buf, int n) { (void)fd; (void)buf; (void)n; return -EBADF; }
static void close_internal(int fd) { close(fd); }
static int errno_linux_to_bsd(int err) { return err; }
static long native_sysconf(int name) { (void)name; return sysconf(_SC_CLK_TCK); }
/* sysctl_kern.c's __fl_kern_proc_start with the time scale at 1 */
static int __fl_kern_proc_start(unsigned long long ticks, long long *sec, int *usec)
{
    struct timespec real, up;
    clock_gettime(CLOCK_REALTIME, &real);
    clock_gettime(CLOCK_BOOTTIME, &up);
    long long start_us = ((long long)real.tv_sec - up.tv_sec) * 1000000LL + (real.tv_nsec - up.tv_nsec) / 1000
        + (long long)ticks * 1000000LL / sysconf(_SC_CLK_TCK);
    *sec = start_us / 1000000LL;
    *usec = (int)(start_us % 1000000LL);
    return 0;
}
/* readline.h: one line at a time from a descriptor */
struct rdline_buffer { char data[65536]; int len, pos, loaded; };
static void _readline_init(struct rdline_buffer *buf) { buf->len = buf->pos = buf->loaded = 0; }
static const char *_readline(int fd, struct rdline_buffer *buf)
{
    if (!buf->loaded) {
        long n;
        while (buf->len < (int)sizeof(buf->data) - 1 && (n = read(fd, buf->data + buf->len, sizeof(buf->data) - 1 - buf->len)) > 0)
            buf->len += (int)n;
        buf->data[buf->len] = 0;
        buf->loaded = 1;
    }
    if (buf->pos >= buf->len) return NULL;
    char *line = buf->data + buf->pos, *end = strchr(line, '\n');
    if (end) { *end = 0; buf->pos = (int)(end - buf->data) + 1; } else buf->pos = buf->len;
    return line;
}

/* darlingserver: the registry's executable paths and bitness (the stat answers come from proc_peer_stat_server.cpp) */
extern int fl_rpc_calls;
extern void fl_register(int pid, int fd);
extern void fl_unregister(int pid);
extern int fl_server_tests(void);
static int known[16], nknown;
static const char *exe_of[16];
static int known_at(int pid) { for (int i = 0; i < nknown; i++) if (known[i] == pid) return i; return -1; }
static int dserver_rpc_task_is_64_bit(int pid, bool *is_64_bit)
{
    if (known_at(pid) < 0) return -ESRCH;
    *is_64_bit = true;
    return 0;
}
static int dserver_rpc_get_executable_path(int pid, char *path, size_t n, uint64_t *full)
{
    int i = known_at(pid);
    if (i < 0 || !exe_of[i]) return -ESRCH;
    snprintf(path, n, "%s", exe_of[i]);
    *full = strlen(exe_of[i]);
    return 0;
}
#ifdef FL_NO_D351
/* the tree before D351: the stat read is read_string */
#define read_proc_stat(path, pid, out, n) read_string(path, out, n)
#else
int dserver_rpc_proc_peer_stat(int32_t pid, uint64_t *comm_lo, uint64_t *comm_hi, uint8_t *state, int32_t *ppid, int32_t *pgid,
                               int32_t *sid, int32_t *tty_nr, int64_t *priority, int64_t *nice, uint64_t *starttime);
#endif
STUB
    # sysctl_proc.c from struct kinfo_proc_chain up to _sysctl_procargs: _sysctl_proc, read_string(_host), D351's read_proc_stat,
    # the stat tokenizer, load_proc
    sed -n '/^struct kinfo_proc_chain$/,/^int _sysctl_procargs(/{ /^int _sysctl_procargs(/!p; }' "$emu/helper/misc/sysctl_proc.c"
    echo '#undef READELEM'
    sed -n '/^static int proc_host_open(/,/^}/p' "$emu/impl/misc/proc_info.c"
    sed -n '/^static int _proc_comm_linux_only(/,/^}/p' "$emu/impl/misc/proc_info.c" | sed '1i extern char* getenv(const char*);'
    echo 'static long _proc_pidinfo_shortbsdinfo(int32_t pid, void* buffer, int32_t bufsize);'
    sed -n '/^static long _proc_pidinfo_tbsdinfo(.*[^;]$/,/^}/p' "$emu/impl/misc/proc_info.c"
    echo '#undef READELEM'
    sed -n '/^static long _proc_pidinfo_shortbsdinfo(.*[^;]$/,/^}/p' "$emu/impl/misc/proc_info.c"
    cat <<'PROBE'

/* a child that waits for its pipe to close, named `name`, at nice `nice` */
static pid_t peer(const char *name, int nice, int *release)
{
    int p[2], ready[2];
    CHECK(pipe(p) == 0 && pipe(ready) == 0);
    pid_t pid = fork();
    CHECK(pid >= 0);
    if (pid == 0) {
        for (int fd = 3; fd < 1024; fd++)   /* no copy of another peer's pipe: each peer ends when its own closes */
            if (fd != p[0] && fd != ready[1]) close(fd);
        prctl(PR_SET_NAME, name, 0, 0, 0);
        if (nice) setpriority(PRIO_PROCESS, 0, nice);
        char c = 1;
        if (write(ready[1], &c, 1) != 1) _exit(2);
        while (read(p[0], &c, 1) < 0 && errno == EINTR) {}
        _exit(0);
    }
    close(p[0]); close(ready[1]);
    char c;
    CHECK(read(ready[0], &c, 1) == 1);
    close(ready[0]);
    *release = p[1];
    return pid;
}

/* until the process is in state `want` (read straight from the file, no code under test) */
static void wait_state(int pid, char want)
{
    for (int i = 0; i < 5000; i++) {
        char path[64], line[512] = {0};
        snprintf(path, sizeof(path), "/proc/%d/stat", pid);
        FILE *f = fopen(path, "re");
        if (f) { if (!fgets(line, sizeof(line), f)) line[0] = 0; fclose(f); }
        char *close = strrchr(line, ')');
        if (close && close[1] == ' ' && close[2] == want) return;
        usleep(1000);
    }
    CHECK(!"the process never reached the state");
}

static void join(int pid, int release) { close(release); CHECK(waitpid(pid, NULL, 0) == pid); }

static void enroll(int pid, const char *exe)
{
    exe_of[nknown] = exe;
    known[nknown++] = pid;
    int fd = (int)syscall(SYS_pidfd_open, pid, 0);
    CHECK(fd >= 0);
    fl_register(pid, fd);
}

static double now_us(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return t.tv_sec * 1e6 + t.tv_nsec / 1e3;
}

static long short_of(int pid, struct proc_bsdshortinfo *info) { return _proc_pidinfo_shortbsdinfo(pid, info, sizeof(*info)); }
static long bsd_of(int pid, struct proc_bsdinfo *info) { return _proc_pidinfo_tbsdinfo(pid, info, sizeof(*info)); }

int main(void)
{
    int self = (int)getpid();
    int releaseA, releaseM, releaseR;
    /* A names itself with a ')' and a space (comm is the process's own choice); M is named like the loader (D175) */
    int a = peer("pe)er x", 5, &releaseA), m = peer("mldr", 0, &releaseM), gone = peer("gone", 0, &releaseR);
    enroll(self, "/Applications/Probe.app/Probe");
    enroll(a, "/Applications/PeerA.app/PeerA");
    enroll(m, "/Applications/Keyboard.app/PlugIns/Kbd.appex/Kbd");
    enroll(gone, "/Applications/Gone.app/Gone");
    join(gone, releaseR);   /* registered, then exited and reaped: its pidfd says so */

    struct proc_bsdshortinfo visible, viaServer;
    struct proc_bsdinfo bsdVisible, bsdViaServer;

    /* 1. /proc readable (no hidepid box): the direct read, as before, with no call to darlingserver; the bytes read_proc_stat
     *    leaves are read_string's */
    CHECK(short_of(a, &visible) == (long)sizeof(visible));
    CHECK(bsd_of(a, &bsdVisible) == (long)sizeof(bsdVisible));
    {
        char p[64], x[1024], y[1024];
        int r1, r2;
        kill(a, SIGSTOP);
        wait_state(a, 'T');
        snprintf(p, sizeof(p), "/proc/%d/stat", a);
        memset(x, 0xa5, sizeof(x)); memset(y, 0xa5, sizeof(y));
        r1 = read_proc_stat(p, a, x, sizeof(x));
        r2 = read_string(p, y, sizeof(y));
        kill(a, SIGCONT);
        wait_state(a, 'S');
        CHECK(r1 && r2 && !memcmp(x, y, sizeof(x)));
    }
    CHECK(fl_rpc_calls == 0);
    CHECK(visible.pbsi_ppid == (uint32_t)self && !strcmp(visible.pbsi_comm, "pe)er x") && bsdVisible.pbi_nice == 5);
    puts("PASS a readable /proc is read as before and darlingserver is never asked");

    /* 2. a device: another guest's /proc/<pid> is refused. ENOENT (hidepid=invisible), EACCES (Landlock), EPERM (an LSM): the
     *    same answer through darlingserver as from the file */
    static const int device_errnos[] = {ENOENT, EACCES, EPERM};
    for (int i = 0; i < 3; i++) {
        hidden = device_errnos[i];
        int calls = fl_rpc_calls, refused = opens_refused;
        long got = short_of(a, &viaServer);
        if (got != (long)sizeof(viaServer)) {
            fprintf(stderr, "FAIL short info of a registered peer with its /proc refused (errno %d): %ld (the tree before D351 "
                    "answers ESRCH here)\n", hidden, got);
            return 1;
        }
        CHECK(opens_refused > refused && fl_rpc_calls == calls + 1);
        CHECK(!memcmp(&visible, &viaServer, sizeof(visible)));
        CHECK(bsd_of(a, &bsdViaServer) == (long)sizeof(bsdViaServer));
        CHECK(!memcmp(&bsdVisible, &bsdViaServer, sizeof(bsdVisible)));   /* nice and start time from the second read too */
    }
    CHECK(viaServer.pbsi_ppid == (uint32_t)self && viaServer.pbsi_pgid == (uint32_t)getpgid(a));
    CHECK(viaServer.pbsi_status == SSLEEP && (viaServer.pbsi_flags & PROC_FLAG_LP64));
    {
        struct timespec now;
        clock_gettime(CLOCK_REALTIME, &now);
        CHECK(bsdViaServer.pbi_start_tvsec <= (uint64_t)now.tv_sec && (uint64_t)now.tv_sec - bsdViaServer.pbi_start_tvsec < 60);
    }
    /* D175 after the fallback: a process named like the loader is named by its executable */
    hidden = ENOENT;
    CHECK(short_of(m, &viaServer) == (long)sizeof(viaServer) && !strcmp(viaServer.pbsi_comm, "Kbd"));
    puts("PASS a refused /proc (ENOENT, EACCES, EPERM) gets the same short and bsd info from darlingserver, D175 naming included");

    /* 3. any other open failure is not answered: no call, ESRCH as before */
    static const int other_errnos[] = {EMFILE, ENOMEM, EIO, ESRCH};
    for (int i = 0; i < 4; i++) {
        hidden = other_errnos[i];
        int calls = fl_rpc_calls;
        CHECK(short_of(a, &viaServer) == -ESRCH && fl_rpc_calls == calls);
        CHECK(bsd_of(a, &bsdViaServer) == -ESRCH && fl_rpc_calls == calls);
    }
    puts("PASS only ENOENT, EACCES and EPERM fall back");

    /* 4. who is answered: only this server's live registered processes. A host pid (this test's parent), a pid that does not
     *    exist, a registered process that exited, one that was never registered: the same -ESRCH and the same zeroed buffer */
    hidden = ENOENT;
    int calls = fl_rpc_calls;
    int host = (int)getppid(), none = 99999999;
    struct proc_bsdshortinfo out[4];
    int asked[4] = {host, none, gone, 0};
    int releaseU;
    int unregistered = peer("stranger", 0, &releaseU);
    asked[3] = unregistered;
    for (int i = 0; i < 4; i++) {
        memset(&out[i], 0x5a, sizeof(out[i]));
        CHECK(short_of(asked[i], &out[i]) == -ESRCH);
        CHECK(!memcmp(&out[i], &out[0], sizeof(out[0])));
        struct proc_bsdinfo b;
        CHECK(bsd_of(asked[i], &b) == -ESRCH);
    }
    CHECK(fl_rpc_calls == calls + 8);
    puts("PASS a host pid, a nonexistent pid, an exited registered process and an unregistered one are all ESRCH alike");

    /* 5. sysctl KERN_PROC_PID: the peer, through darlingserver; D281's filter first (an unknown pid asks nothing) */
    struct kinfo_proc kp[64];
    unsigned long len = sizeof(kp[0]);
    memset(kp, 0, sizeof(kp));
    CHECK(_sysctl_proc(KERN_PROC_PID, a, kp, &len) == 0 && len == sizeof(kp[0]));
    CHECK(kp[0].kp_proc.p_pid == a && kp[0].kp_eproc.e_ppid == self && kp[0].kp_proc.p_nice == 5);
    CHECK(!strcmp(kp[0].kp_proc.p_comm, "pe)er x") && kp[0].kp_proc.p_stat == SSLEEP);
    {
        struct timespec now;
        clock_gettime(CLOCK_REALTIME, &now);
        CHECK(kp[0].kp_proc.p_starttime.tv_sec <= now.tv_sec && now.tv_sec - kp[0].kp_proc.p_starttime.tv_sec < 60);
    }
    calls = fl_rpc_calls;
    len = sizeof(kp[0]);
    CHECK(_sysctl_proc(KERN_PROC_PID, unregistered, kp, &len) == 0 && len == 0 && fl_rpc_calls == calls);
    /* the listing reads as it did: no call to darlingserver, the refused peers are not listed */
    len = sizeof(kp);
    CHECK(_sysctl_proc(KERN_PROC_ALL, 0, kp, &len) == 0 && fl_rpc_calls == calls);
    for (unsigned long i = 0; i < len / sizeof(kp[0]); i++)
        CHECK(kp[i].kp_proc.p_pid != a);
    puts("PASS KERN_PROC_PID of a peer falls back after D281's filter; the KERN_PROC_ALL listing never does");

    /* 6. timing, client side (raw calls, no socket): mean us per short info */
    const int n = 2000;
    double t0 = now_us();
    for (int i = 0; i < n; i++) short_of(a, &viaServer);
    double t1 = now_us();
    for (int i = 0; i < n; i++) short_of(host, &viaServer);
    double t2 = now_us();
    for (int i = 0; i < n; i++) short_of(none, &viaServer);
    double t3 = now_us();
    hidden = 0;
    for (int i = 0; i < n; i++) short_of(a, &viaServer);
    double t4 = now_us();
    printf("ROW client_short_us peer_fallback=%.2f host_pid=%.2f nonexistent=%.2f peer_direct=%.2f n=%d\n", (t1 - t0) / n,
           (t2 - t1) / n, (t3 - t2) / n, (t4 - t3) / n, n);

    join(a, releaseA); join(m, releaseM); join(unregistered, releaseU);
    if (fl_server_tests() != 0)
        return 1;
    puts("proc_peer_stat ok");
    return 0;
}
PROBE
} > "$tmp/client.c"
"${CC:-cc}" -std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter -Wno-unused-function -Wno-sign-compare "${d351[@]}" \
    -c "$tmp/client.c" -o "$tmp/client.o"
"${CXX:-c++}" -std=gnu++17 -Wall -Wextra -Werror "${d351[@]}" -I"$ds/internal-include" -c "$here/proc_peer_stat_server.cpp" \
    -o "$tmp/server.o"
"${CXX:-c++}" "$tmp/client.o" "$tmp/server.o" -o "$tmp/probe"
"$tmp/probe"
echo 'PASS proc_pidinfo and KERN_PROC_PID of a device peer fall back to darlingserver only on a refused open, for its own live processes only'
