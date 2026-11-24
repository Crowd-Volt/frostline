#!/usr/bin/env bash
# Compile the Darling syscall wrapper with stand-ins for its two dispatch targets.
set -euo pipefail
darling=$(realpath "${1:?usage: run_psynch_cvsignal_test.sh DARLING_TREE}")
emu="$darling/src/external/xnu/darling/src/libsystem_kernel/emulation"
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
mkdir -p "$tmp/darling/emulation/common" "$tmp/darling/emulation/linux_premigration/linux-syscalls" "$tmp/darlingserver"
ln -s "$emu/include/xnu_syscall" "$tmp/darling/emulation/xnu_syscall"
touch "$tmp/darling/emulation/common/base.h" "$tmp/darling/emulation/linux_premigration/linux-syscalls/linux.h"
cat > "$tmp/darling/emulation/common/simple.h" <<'STUB'
#define __simple_printf(...) ((void)0)
#define __simple_abort() __builtin_trap()
STUB
cat > "$tmp/darlingserver/rpc.h" <<'STUB'
#include <stdint.h>
int dserver_rpc_psynch_cvsignal(void *, uint64_t, uint32_t, int32_t,
    void *, uint64_t, uint64_t, uint32_t, uint32_t *);
int dserver_rpc_psynch_cvbroad(void *, uint64_t, uint64_t, uint32_t,
    uint64_t, uint64_t, uint64_t, uint32_t *);
STUB
cat > "$tmp/probe.c" <<'PROBE'
#include <stdio.h>
#include <darling/emulation/xnu_syscall/bsd/impl/psynch/psynch_cvsignal.h>
#include <darling/emulation/xnu_syscall/bsd/impl/psynch/psynch_cvbroad.h>
#include <darlingserver/rpc.h>

static const uint64_t wait_generation = UINT64_C(0x1040100000800);
static const uint64_t mutex_generation = UINT64_C(0x2040100000c00);
static uint64_t observed_wait_generation;
static uint64_t observed_mutex_generation;
static uintptr_t observed_mutex;
int __psynch_inproc_on = 1;

long __psynch_inproc_cvsignal(void *cv, uint64_t cvlsgen, uint32_t cvugen,
    int32_t thread, void *mutex, uint64_t mugen, uint64_t tid, uint32_t flags)
{
    observed_wait_generation = cvlsgen;
    observed_mutex_generation = mugen;
    return 11;
}

int dserver_rpc_psynch_cvsignal(void *cv, uint64_t cvlsgen, uint32_t cvugen,
    int32_t thread, void *mutex, uint64_t mugen, uint64_t tid, uint32_t flags,
    uint32_t *result)
{
    observed_wait_generation = cvlsgen;
    observed_mutex_generation = mugen;
    *result = 22;
    return 0;
}

long __psynch_inproc_cvbroad(void *cv, uint64_t cvlsgen, uint64_t cvudgen,
    uint32_t flags, void *mutex, uint64_t mugen, uint64_t tid)
{
    observed_mutex = (uintptr_t)mutex;
    observed_mutex_generation = mugen;
    return 13;
}

int dserver_rpc_psynch_cvbroad(void *cv, uint64_t cvlsgen, uint64_t cvudgen,
    uint32_t flags, uint64_t mutex, uint64_t mugen, uint64_t tid, uint32_t *result)
{
    observed_mutex = (uintptr_t)mutex;
    observed_mutex_generation = mugen;
    *result = 23;
    return 0;
}

static int check_cvsignal(uint32_t flags, long expected)
{
    observed_wait_generation = 0;
    observed_mutex_generation = 0;
    long result = sys_psynch_cvsignal(NULL, wait_generation, 0, 0, NULL,
        mutex_generation, 0, flags);
    if (result == expected && observed_wait_generation == wait_generation &&
        observed_mutex_generation == mutex_generation) {
        return 0;
    }
    fprintf(stderr, "cvsignal flags %#x returned %ld, forwarded %#llx and %#llx\n",
        flags, result, (unsigned long long)observed_wait_generation,
        (unsigned long long)observed_mutex_generation);
    return 1;
}

static int check_cvbroad(uint32_t flags, long expected)
{
    char mutex;
    observed_mutex = 0;
    observed_mutex_generation = 0;
    long result = sys_psynch_cvbroad(NULL, wait_generation, 0, flags, &mutex,
        mutex_generation, 0);
    if (result == expected && observed_mutex == (uintptr_t)&mutex &&
        observed_mutex_generation == mutex_generation) {
        return 0;
    }
    fprintf(stderr, "cvbroad flags %#x did not forward the mutex address and its generation\n", flags);
    return 1;
}

int main(void)
{
    int private_status = check_cvsignal(0, 11);
    int shared_status = check_cvsignal(0x10, 22);
    int private_broad_status = check_cvbroad(0, 13);
    int shared_broad_status = check_cvbroad(0x10, 23);
    return private_status || shared_status || private_broad_status || shared_broad_status;
}
PROBE
"${CC:-cc}" -std=c11 -Wall -Wextra -Werror -Wno-unused-parameter -I "$tmp" \
    "$emu/src/xnu_syscall/bsd/impl/psynch/psynch_cvsignal.c" \
    "$emu/src/xnu_syscall/bsd/impl/psynch/psynch_cvbroad.c" "$tmp/probe.c" -o "$tmp/probe"
"$tmp/probe"
echo 'PASS psynch forwards cvsignal generations and the cvbroad mutex on private and shared paths'
