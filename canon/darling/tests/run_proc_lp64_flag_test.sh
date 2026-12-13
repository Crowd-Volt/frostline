#!/usr/bin/env bash
# D285: PROC_PIDT_SHORTBSDINFO and PROC_PIDTBSDINFO report a 64-bit process with PROC_FLAG_LP64 (0x10), never with
# PROC_FLAG_INEXIT (0x4). The real _proc_pidinfo_shortbsdinfo and the real stat tokenizer are compiled from the tree against
# a canned /proc/<pid>/stat line; the Darwin constants are written out from <sys/proc_info.h>, independent of the tree.
set -euo pipefail
darling=$(realpath "${1:?usage: run_proc_lp64_flag_test.sh DARLING_TREE}")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
emu="$darling/src/external/xnu/darling/src/libsystem_kernel/emulation/src/xnu_syscall/bsd"
{
    cat <<'STUB'
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* <sys/proc_info.h> of macOS */
#define PROC_FLAG_INEXIT 0x4
#define PROC_FLAG_LP64 0x10
#define P_LP64 0x4 /* the kernel p_flag bit, <sys/proc.h> */
#define SRUN 2
#define SSLEEP 1
#define SSTOP 4
#define SZOMB 5
struct proc_bsdshortinfo {
    uint32_t pbsi_pid, pbsi_ppid, pbsi_pgid, pbsi_status;
    char pbsi_comm[16];
    uint32_t pbsi_flags;
    uint32_t pbsi_uid, pbsi_gid, pbsi_ruid, pbsi_rgid, pbsi_svuid, pbsi_svgid;
    uint32_t pbsi_rfu;
};
#define __simple_sprintf sprintf
#define __simple_atoi(s, e) atoi(s)
#define __simple_printf(...) ((void)0)
static int sys_getuid(void) { return 501; }
static int sys_getgid(void) { return 20; }
static bool task_is_64 = true;
static int dserver_rpc_task_is_64_bit(int pid, bool *is_64_bit)
{
    if (pid == 99) return -ESRCH;
    *is_64_bit = task_is_64;
    return 0;
}
static int dserver_rpc_get_executable_path(int pid, char *path, size_t n, uint64_t *full) { (void)pid; (void)path; (void)n; (void)full; return -ESRCH; }
static bool read_string(const char *path, char *out, size_t n)
{
    (void)path;
    snprintf(out, n, "42 (probe) S 1 42 42 0 -1 4194304 100 0 0 0 1 1 0 0 20 0 1 0 12345 1000000 100 18446744073709551615");
    return true;
}
/* D351: the stat read with darlingserver's fallback (run_proc_peer_stat_test.sh covers it); here the canned line */
#define read_proc_stat(path, pid, out, n) read_string(path, out, n)
STUB
    sed -n '/^const char\* next_stat_elem(/,/^}/p; /^void skip_stat_elems(/,/^}/p' "$emu/helper/misc/sysctl_proc.c"
    sed -n '/^static int _proc_comm_linux_only(/,/^}/p' "$emu/impl/misc/proc_info.c" | sed '1i extern char* getenv(const char*);'
    sed -n '/^static long _proc_pidinfo_shortbsdinfo(.*[^;]$/,/^}/p' "$emu/impl/misc/proc_info.c"
    cat <<'PROBE'

int main(void)
{
    struct proc_bsdshortinfo info;
    /* a 64-bit process: the LP64 bit set, the exiting bit clear, the size as XNU answers it */
    assert(_proc_pidinfo_shortbsdinfo(42, &info, sizeof(info)) == (long)sizeof(info));
    assert(info.pbsi_pid == 42);
    assert((info.pbsi_flags & PROC_FLAG_LP64) == PROC_FLAG_LP64);
    assert((info.pbsi_flags & PROC_FLAG_INEXIT) == 0);
    /* a 32-bit process: neither */
    task_is_64 = false;
    assert(_proc_pidinfo_shortbsdinfo(42, &info, sizeof(info)) == (long)sizeof(info));
    assert((info.pbsi_flags & (PROC_FLAG_LP64 | PROC_FLAG_INEXIT)) == 0);
    /* a process the server does not know is reported as 32-bit, as before */
    task_is_64 = true;
    assert(_proc_pidinfo_shortbsdinfo(99, &info, sizeof(info)) == (long)sizeof(info));
    assert((info.pbsi_flags & (PROC_FLAG_LP64 | PROC_FLAG_INEXIT)) == 0);
    puts("proc_lp64_flag ok");
    return 0;
}
PROBE
} > "$tmp/probe.c"
"${CC:-cc}" -std=gnu11 -Wall -Wextra -Werror -Wno-unused-parameter -Wno-unused-function -Wno-sign-compare "$tmp/probe.c" -o "$tmp/probe"
"$tmp/probe"
echo 'PASS a 64-bit process carries PROC_FLAG_LP64 and not the exiting flag'
