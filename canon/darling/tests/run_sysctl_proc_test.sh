#!/usr/bin/env bash
# D281: kern.proc.* answers without a /proc in the prefix. The real _sysctl_proc, load_proc and read_string are compiled from the tree
# against the host's own /proc and Linux syscalls; the vchroot (no /proc inside it) and darlingserver's registry are stand-ins.
set -euo pipefail
darling=$(realpath "${1:?usage: run_sysctl_proc_test.sh DARLING_TREE}")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
src="$darling/src/external/xnu/darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd/helper/misc/sysctl_proc.c"
{
    cat <<'STUB'
#define _GNU_SOURCE
#include <assert.h>
#include <ctype.h>
#include <errno.h>
#include <fcntl.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/prctl.h>
#include <sys/syscall.h>
#include <time.h>
#include <unistd.h>

/* Darwin's kinfo_proc and the constants the code uses (field names as in <sys/sysctl.h>; the layout need not match for the logic) */
struct kinfo_proc {
    struct { int p_pid; int p_flag; char p_comm[17]; int p_stat; int p_priority; int p_nice; struct { long tv_sec; int tv_usec; } p_starttime; } kp_proc;
    struct { int e_ppid; int e_pgid; int e_tdev;
             struct { int p_ruid, p_svuid, p_rgid, p_svgid; } e_pcred; struct { int cr_uid; } e_ucred; } kp_eproc;
};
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
#define P_TRACED 0x800
#define SRUN 2
#define SSLEEP 1
#define SSTOP 4
#define SZOMB 5
#define DT_DIR 4
#define BSD_O_RDONLY 0
#define BSD_O_DIRECTORY 0x100000
#define LINUX_O_RDONLY 00
#define LINUX_O_CLOEXEC O_CLOEXEC
#define LINUX_O_DIRECTORY O_DIRECTORY
#define LINUX_SYSCALL(nr, ...) syscall(nr, ##__VA_ARGS__)
struct bsd_dirent { uint64_t d_ino; uint64_t d_seekoff; uint16_t d_reclen; uint16_t d_namlen; uint8_t d_type; char d_name[1024]; };   /* the old code listed with this */
struct linux_dirent64 { uint64_t d_ino; int64_t d_off; unsigned short d_reclen; unsigned char d_type; char d_name[]; };
#define __simple_sprintf sprintf
#define __simple_snprintf snprintf
#define __simple_atoi(s, e) atoi(s)
#define __simple_printf(...) ((void)0)
static int sys_getuid(void) { return (int)getuid(); }
static int sys_getgid(void) { return (int)getgid(); }
/* the tasks this prefix's darlingserver knows: only these are reported */
static int known[8], nknown;
static int dserver_rpc_task_is_64_bit(int pid, bool *is_64_bit)
{
    for (int i = 0; i < nknown; i++)
        if (known[i] == pid) { *is_64_bit = true; return 0; }
    return -ESRCH;
}
/* D351: darlingserver's stat fallback answers nothing here (run_proc_peer_stat_test.sh covers it) */
static int dserver_rpc_proc_peer_stat(int pid, uint64_t *lo, uint64_t *hi, uint8_t *state, int32_t *ppid, int32_t *pgid, int32_t *sid,
                                      int32_t *tty, int64_t *prio, int64_t *nice, uint64_t *start)
{ (void)pid; (void)lo; (void)hi; (void)state; (void)ppid; (void)pgid; (void)sid; (void)tty; (void)prio; (void)nice; (void)start; return -ESRCH; }
/* a Frostline prefix has no /proc: the calls the old code made through the vchroot fail */
static int sys_open_nocancel(const char *path, int flags, int mode) { (void)path; (void)flags; (void)mode; return -ENOENT; }
static int sys_open(const char *path, int flags, int mode) { (void)path; (void)flags; (void)mode; return -ENOENT; }
static long sys_getdirentries(int fd, char *buf, int n, long *base) { (void)fd; (void)buf; (void)n; (void)base; return -EBADF; }
static long sys_read(int fd, char *buf, int n) { (void)fd; (void)buf; (void)n; return -EBADF; }
static void close_internal(int fd) { (void)fd; }
static int errno_linux_to_bsd(int err) { return err; }   /* the real one keeps the sign and maps the number; the test only needs the name */
#define KERN_PROCSLOP_STUB 5
/* sysctl_kern.c's __fl_kern_proc_start with the time scale at 1: kern.boottime (realtime minus boottime) plus the time since boot at the start */
static int __fl_kern_proc_start(unsigned long long ticks, long long *sec, int *usec)
{
    struct timespec real, up;
    clock_gettime(CLOCK_REALTIME, &real);
    clock_gettime(CLOCK_BOOTTIME, &up);
    long long boot_us = ((long long)real.tv_sec - up.tv_sec) * 1000000LL + (real.tv_nsec - up.tv_nsec) / 1000;
    long long start_us = boot_us + (long long)ticks * 10000LL;   /* CLK_TCK 100 */
    *sec = start_us / 1000000LL;
    *usec = (int)(start_us % 1000000LL);
    return 0;
}
STUB
    # struct kinfo_proc_chain ... up to (not including) _sysctl_procargs: _sysctl_proc, read_string(_host), the stat parser, load_proc
    sed -n '/^struct kinfo_proc_chain$/,/^int _sysctl_procargs(/{ /^int _sysctl_procargs(/!p; }' "$src"
    cat <<'PROBE'

static int pids_of(const struct kinfo_proc *list, unsigned long bytes, int *out, int max)
{
    int n = (int)(bytes / sizeof(struct kinfo_proc));
    for (int i = 0; i < n && i < max; i++) out[i] = list[i].kp_proc.p_pid;
    return n;
}

/* the fields the stat parser reads, against the same file read independently (field numbers as in proc(5)): a wrong skip count
 * gave p_priority = tpgid and p_nice = flags, and a start time that is not this process's */
static void check_stat_fields(const struct kinfo_proc *p)
{
    char line[1024];
    FILE *f = fopen("/proc/self/stat", "r");
    assert(f && fgets(line, sizeof(line), f));
    fclose(f);
    char *rest = strrchr(line, ')');
    assert(rest);
    char state;
    int ppid, pgrp, session, tty, tpgid;
    unsigned flags;
    unsigned long minflt, cminflt, majflt, cmajflt, utime, stime;
    long cutime, cstime, priority, nice, nthreads, itreal;
    unsigned long long starttime;
    assert(sscanf(rest + 1, " %c %d %d %d %d %d %u %lu %lu %lu %lu %lu %lu %ld %ld %ld %ld %ld %ld %llu", &state, &ppid, &pgrp, &session,
                  &tty, &tpgid, &flags, &minflt, &cminflt, &majflt, &cmajflt, &utime, &stime, &cutime, &cstime, &priority, &nice,
                  &nthreads, &itreal, &starttime) == 20);
    assert(p->kp_proc.p_priority == (int)priority);
    assert(p->kp_proc.p_nice == (int)nice);
    assert(p->kp_proc.p_priority != tpgid || (long)tpgid == priority);   /* normal processes: priority 20, tpgid is a pid or -1 */
    long long sec; int usec;
    assert(__fl_kern_proc_start(starttime, &sec, &usec) == 0);
    /* The boot time is the difference of two clock reads, so two computations of one start differ by microseconds; a wrong
     * field would be off by a clock tick (10 ms) at the least. */
    long long apart = (p->kp_proc.p_starttime.tv_sec - sec) * 1000000LL + (p->kp_proc.p_starttime.tv_usec - usec);
    assert(apart > -5000 && apart < 5000);
    /* a launch timed with it is sane: started in the past, and not before the box booted */
    struct timespec now; clock_gettime(CLOCK_REALTIME, &now);
    assert(p->kp_proc.p_starttime.tv_sec <= now.tv_sec);
    assert(now.tv_sec - p->kp_proc.p_starttime.tv_sec < 3600);
    assert(p->kp_proc.p_starttime.tv_sec > 1000000000);
}

int main(void)
{
    int self = (int)getpid(), parent = (int)getppid();
    known[nknown++] = self;
    known[nknown++] = parent;
    struct kinfo_proc buf[32];
    unsigned long len;

    /* the debugger check: KERN_PROC_PID of the caller itself */
    memset(buf, 0, sizeof(buf));
    len = sizeof(buf[0]);
    assert(_sysctl_proc(KERN_PROC_PID, self, buf, &len) == 0);
    assert(len == sizeof(struct kinfo_proc));
    assert(buf[0].kp_proc.p_pid == self);
    assert((buf[0].kp_proc.p_flag & P_LP64) != 0);
    assert((buf[0].kp_proc.p_flag & P_TRACED) == 0);
    assert(buf[0].kp_eproc.e_ppid == parent);
    check_stat_fields(&buf[0]);

    /* a process that names itself so that the first ')' of its stat line is not the end of comm (D282 N4): its own entry is still
     * right (parent, group, state) because comm ends at the last ')' */
    {
        char saved[17] = {0};
        prctl(PR_GET_NAME, saved);
        assert(prctl(PR_SET_NAME, "a) S 9 9 9 9") == 0);
        memset(buf, 0, sizeof(buf));
        len = sizeof(buf[0]);
        assert(_sysctl_proc(KERN_PROC_PID, self, buf, &len) == 0 && len == sizeof(struct kinfo_proc));
        assert(strncmp(buf[0].kp_proc.p_comm, "a) S 9 9 9 9", 12) == 0);
        assert(buf[0].kp_eproc.e_ppid == parent);
        assert(buf[0].kp_eproc.e_pgid == (int)getpgrp());
        check_stat_fields(&buf[0]);
        prctl(PR_SET_NAME, saved);
    }

    /* the size-only query (oldp NULL): the incoming length is not read, and the answer carries XNU's KERN_PROCSLOP, five entries */
    len = sizeof(buf[0]);
    assert(_sysctl_proc(KERN_PROC_PID, self, NULL, &len) == 0);
    assert(len == (1 + KERN_PROCSLOP_STUB) * sizeof(struct kinfo_proc));
    len = 0;
    assert(_sysctl_proc(KERN_PROC_PID, self, NULL, &len) == 0);
    assert(len >= sizeof(struct kinfo_proc));
    len = 12345;
    assert(_sysctl_proc(KERN_PROC_PID, 99999999, NULL, &len) == 0 && len == KERN_PROCSLOP_STUB * sizeof(struct kinfo_proc));

    /* a pid this prefix does not know (init exists on the host) and one that does not exist: success, no data */
    len = sizeof(buf);
    assert(_sysctl_proc(KERN_PROC_PID, 1, buf, &len) == 0 && len == 0);
    len = sizeof(buf);
    assert(_sysctl_proc(KERN_PROC_PID, 99999999, buf, &len) == 0 && len == 0);

    /* a buffer that is too small: ENOMEM (so the size, allocate, fetch, retry-on-ENOMEM loop works) and the bytes copied: none fit */
    len = 0;
    assert(_sysctl_proc(KERN_PROC_PID, self, buf, &len) == -ENOMEM);
    assert(len == 0);
    len = sizeof(struct kinfo_proc) - 1;
    assert(_sysctl_proc(KERN_PROC_PID, self, buf, &len) == -ENOMEM);
    assert(len == 0);

    /* listing: the host's /proc is read, only the known tasks come back, and the size-only count says the same */
    int pids[32];
    len = sizeof(buf);
    assert(_sysctl_proc(KERN_PROC_ALL, 0, buf, &len) == 0);
    int n = pids_of(buf, len, pids, 32);
    assert(n == 2);
    for (int i = 0; i < n; i++) assert(pids[i] == self || pids[i] == parent);
    len = 0;
    assert(_sysctl_proc(KERN_PROC_ALL, 0, NULL, &len) == 0 && len == (2 + KERN_PROCSLOP_STUB) * sizeof(struct kinfo_proc));
    len = 99;
    assert(_sysctl_proc(KERN_PROC_ALL, 0, NULL, &len) == 0 && len == (2 + KERN_PROCSLOP_STUB) * sizeof(struct kinfo_proc));
    /* a listing buffer that fits one entry of two: that entry and ENOMEM; the retry with the size from the size-only query succeeds */
    len = sizeof(struct kinfo_proc) + 10;
    assert(_sysctl_proc(KERN_PROC_ALL, 0, buf, &len) == -ENOMEM);
    assert(len == sizeof(struct kinfo_proc) && (buf[0].kp_proc.p_pid == self || buf[0].kp_proc.p_pid == parent));
    unsigned long need = 0;
    assert(_sysctl_proc(KERN_PROC_ALL, 0, NULL, &need) == 0);
    len = need;
    assert(_sysctl_proc(KERN_PROC_ALL, 0, buf, &len) == 0 && len == 2 * sizeof(struct kinfo_proc));
    len = sizeof(buf);
    assert(_sysctl_proc(KERN_PROC_UID, (int)getuid(), buf, &len) == 0);
    assert(pids_of(buf, len, pids, 32) == 2);
    len = sizeof(buf);
    assert(_sysctl_proc(KERN_PROC_UID, (int)getuid() + 12345, buf, &len) == 0 && len == 0);
    nknown = 0;   /* nothing known: nothing reported */
    len = sizeof(buf);
    assert(_sysctl_proc(KERN_PROC_ALL, 0, buf, &len) == 0 && len == 0);
    len = sizeof(buf);
    assert(_sysctl_proc(KERN_PROC_PID, self, buf, &len) == 0 && len == 0);
    return 0;
}
PROBE
} > "$tmp/probe.c"
"${CC:-cc}" -std=gnu11 -Wall -Wextra -Wno-unused-function -Wno-unused-parameter -Werror "$tmp/probe.c" -o "$tmp/probe"
"$tmp/probe"
echo 'PASS kern.proc.* reads the host /proc, KERN_PROC_PID needs no listing, size-only answers carry the slop, a short buffer gets ENOMEM and the entries that fit, priority, nice and start time come from the right stat fields, comm ends at the last paren, other prefixes tasks stay hidden'
