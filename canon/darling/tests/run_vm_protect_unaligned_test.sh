#!/usr/bin/env bash
# D482: _kernelrpc_mach_vm_protect_trap_impl rounds unaligned ranges outward to whole pages,
# succeeds on zero-length ranges, and returns KERN_INVALID_ARGUMENT on wrapping ranges.
set -euo pipefail
darling=$(realpath "${1:?usage: run_vm_protect_unaligned_test.sh DARLING_TREE}")
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
src="$darling/src/external/xnu/darling/src/libsystem_kernel/emulation/src/xnu_syscall/mach/impl/mach_traps.c"
{
    cat <<'STUB'
#define _GNU_SOURCE
#include <errno.h>
#include <setjmp.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/mman.h>
#include <unistd.h>

typedef int kern_return_t;
typedef uint32_t mach_port_name_t;
typedef uint64_t mach_vm_address_t;
typedef uint64_t mach_vm_size_t;
typedef int boolean_t;
typedef int vm_prot_t;

#define KERN_SUCCESS 0
#define KERN_INVALID_ARGUMENT 4
#define KERN_FAILURE 5
#define KERN_PROTECTION_FAILURE 2
#define MACH_SEND_INVALID_DEST 0x10000003
#define VM_PROT_READ 1
#define VM_PROT_WRITE 2
#define VM_PROT_EXECUTE 4
#define LINUX_EACCES EACCES

static size_t vm_page_size;
static mach_port_name_t mach_task_self(void) { return 0x103; }
static int sys_mprotect(void* addr, size_t len, int prot) {
    return mprotect(addr, len, prot) == 0 ? 0 : -errno;
}
STUB
    awk '/^kern_return_t _kernelrpc_mach_vm_protect_trap_impl\(/ { on = 1 } on { print } on && /^}$/ { exit }' "$src"
    cat <<'PROBE'

static sigjmp_buf jb;
static void segv(int s) { siglongjmp(jb, s); }
static int can_write(volatile char* p) {
    if (sigsetjmp(jb, 1)) return 0;
    *p = 42;
    return 1;
}
#define CHECK(cond, msg) do { if (!(cond)) { printf("FAIL %s (line %d)\n", msg, __LINE__); exit(1); } else { printf("PASS %s\n", msg); } } while (0)

int main(void) {
    struct sigaction sa = { .sa_handler = segv };
    sigaction(SIGSEGV, &sa, NULL);
    sigaction(SIGBUS, &sa, NULL);
    vm_page_size = (size_t)getpagesize();
    size_t P = vm_page_size;

    char* base = mmap(NULL, 4 * P, PROT_READ, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
    CHECK(base != MAP_FAILED, "mmap-readonly");

    // 1. unaligned range inside page 1
    kern_return_t kr = _kernelrpc_mach_vm_protect_trap_impl(mach_task_self(), (mach_vm_address_t)(base + P + 264), 8, 0, VM_PROT_READ | VM_PROT_WRITE);
    CHECK(kr == KERN_SUCCESS && can_write(base + P + 264) && !can_write(base + P - 1) && !can_write(base + 2 * P),
          "unaligned-inside-page");

    // 2. range crossing boundary between page 2 and page 3
    kr = _kernelrpc_mach_vm_protect_trap_impl(mach_task_self(), (mach_vm_address_t)(base + 3 * P - 8), 16, 0, VM_PROT_READ | VM_PROT_WRITE);
    CHECK(kr == KERN_SUCCESS && can_write(base + 2 * P) && can_write(base + 3 * P + 7) && !can_write(base),
          "unaligned-cross-page-boundary");

    // 3. zero-length unaligned range succeeds and leaves page 0 read-only
    kr = _kernelrpc_mach_vm_protect_trap_impl(mach_task_self(), (mach_vm_address_t)(base + 17), 0, 0, VM_PROT_READ | VM_PROT_WRITE);
    CHECK(kr == KERN_SUCCESS && !can_write(base), "zero-length-noop");

    // 4. wrapping range returns KERN_INVALID_ARGUMENT
    kr = _kernelrpc_mach_vm_protect_trap_impl(mach_task_self(), (mach_vm_address_t)(base + P), (mach_vm_size_t)-P, 0, VM_PROT_READ);
    CHECK(kr == KERN_INVALID_ARGUMENT, "wrapping-range-invalid-arg");

    // 5. foreign target returns MACH_SEND_INVALID_DEST
    kr = _kernelrpc_mach_vm_protect_trap_impl(0x999, (mach_vm_address_t)base, P, 0, VM_PROT_READ);
    CHECK(kr == MACH_SEND_INVALID_DEST, "foreign-target-invalid-dest");

    munmap(base, 4 * P);
    return 0;
}
PROBE
} > "$tmp/probe.c"
"${CC:-cc}" -std=gnu11 -O1 -Wall -Wextra -Werror -Wno-unused-parameter "$tmp/probe.c" -o "$tmp/probe"
"$tmp/probe"
