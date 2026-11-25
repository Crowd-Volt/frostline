#!/usr/bin/env bash
set -euo pipefail
darling=$(realpath "${1:?usage: run_proc_pidpathinfo_test.sh DARLING_TREE}")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
emu="$darling/src/external/xnu/darling/src/libsystem_kernel/emulation"
{
    cat <<'STUB'
#include <assert.h>
#include <errno.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

struct vchroot_unexpand_args { char path[4096]; };
static char executable[4096] = "/bin/example";
static int unexpand_status;
static int dserver_rpc_get_executable_path(int32_t pid, char *path,
    size_t capacity, uint64_t *full_length)
{
    if (pid != 42)
        return ESRCH;
    size_t length = strlen(executable) + 1;
    assert(capacity >= length);
    memcpy(path, executable, length);
    *full_length = length;
    return 0;
}
static int vchroot_unexpand(struct vchroot_unexpand_args *args)
{
    assert(strcmp(args->path, executable) == 0);
    return unexpand_status;
}
#define __simple_printf(...) ((void)0)
#define __simple_abort() abort()
STUB
    sed -n '/^static long _proc_pidinfo_pathinfo(.*[^;]$/,/^}/p' "$emu/src/xnu_syscall/bsd/impl/misc/proc_info.c"
    cat <<'BRIDGE'
static long sys_proc_info(uint32_t call, int32_t pid, uint32_t flavor,
    uint64_t arg, void *path, int32_t capacity)
{
    assert(call == 2 && flavor == 11 && arg == 0);
    return _proc_pidinfo_pathinfo(pid, path, capacity);
}
static int sys_getpid(void) { return 42; }
BRIDGE
    csops="$emu/src/xnu_syscall/bsd/impl/misc/csops.c"
    sed -n '/^static long cs_executable_path(.*{$/,/^}/p' "$csops"
    # Keep the real path lookup and replace the unrelated Mach-O and plist work.
    sed -n '/^static long cs_open_slot(.*{$/,/^[[:space:]]*\/\/ the registered executable/{ /the registered executable/!p; }' "$csops"
    cat <<'SLOT'
    (void)slot; (void)magic; (void)fd_out; (void)blob_off; (void)blob_len;
    return strcmp(path, executable);
}
SLOT
    sed -n '/^static long cs_default_entitlements(.*{$/,/^[[:space:]]*long slash =/{ /long slash =/!p; }' "$csops"
    cat <<'PROBE'
    (void)out; (void)outsize;
    assert(n == (long)strlen(executable));
    return strcmp(path, executable);
}

int main(void)
{
    char path[1024] = {0};
    assert(_proc_pidinfo_pathinfo(42, path, sizeof(path)) == 0);
    assert(strcmp(path, executable) == 0);
    assert(cs_open_slot(42, 0, 0, NULL, NULL, NULL) == 0);
    assert(cs_default_entitlements(42, NULL, 0) == 0);
    assert(cs_open_slot(43, 0, 0, NULL, NULL, NULL) == -ESRCH);
    assert(cs_default_entitlements(43, NULL, 0) == -ESRCH);

    assert(_proc_pidinfo_pathinfo(43, path, sizeof(path)) == -ESRCH);
    unexpand_status = -EINVAL;
    assert(_proc_pidinfo_pathinfo(42, path, sizeof(path)) == -EINVAL);

    unexpand_status = 0;
    memset(executable, 'x', 1023);
    executable[1023] = '\0';
    assert(_proc_pidinfo_pathinfo(42, path, sizeof(path)) == 0);
    assert(path[1023] == '\0');
    assert(cs_open_slot(42, 0, 0, NULL, NULL, NULL) == 0);

    executable[1023] = 'x';
    executable[1024] = '\0';
    memset(path, 'z', sizeof(path));
    assert(_proc_pidinfo_pathinfo(42, path, sizeof(path)) == -ENOSPC);
    for (size_t i = 0; i < sizeof(path); i++)
        assert(path[i] == 'z');
    assert(_proc_pidinfo_pathinfo(42, path, 0) == -ENOSPC);
    assert(_proc_pidinfo_pathinfo(42, path, -1) == -ENOSPC);
    return 0;
}
PROBE
} > "$tmp/probe.c"
"${CC:-cc}" -std=c11 -Wall -Wextra -Werror "$tmp/probe.c" -o "$tmp/probe"
"$tmp/probe"
echo 'PASS PROC_PIDPATHINFO preserves csops callers and reports ENOSPC without a partial copy'
