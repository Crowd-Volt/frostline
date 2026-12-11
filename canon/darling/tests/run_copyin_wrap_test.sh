#!/usr/bin/env bash
# D332: vm_map_copyin_common() checks the size before building the copy: a size that wraps its kernel buffer
# (sizeof(struct vm_map_copy) + len) or a range that wraps the address space is refused before anything is allocated, and
# before the zero-copy branch, whose KERN_NOT_SUPPORTED for such a size fell through to the malloc. The real
# vm_map_copyin_common() is cut from the tree's duct-tape/src/memory.c and compiled on the host over a model of its callees;
# the model's copyinmap() fails the test when the function wrote its header past the block it allocated, or asks for more
# bytes than the block holds.
# Adapted from darlinghq/darlingserver tests/copyin-size-overflow.sh (fbcbca3, GPL-3.0), which runs a guest instead.
set -euo pipefail
darling=$(realpath "${1:?usage: run_copyin_wrap_test.sh DARLING_TREE}")
root=$darling/src/external/darlingserver

fn_body=$(awk '
    /^kern_return_t vm_map_copyin_common\(/ { grab = 1 }
    grab { print }
    grab && /^};?$/ { exit }
' "$root/duct-tape/src/memory.c")
[[ -n $fn_body ]] || { echo "FAIL: vm_map_copyin_common not found in $root/duct-tape/src/memory.c"; exit 2; }

work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT

cat >"$work/harness.c" <<'C'
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

typedef int kern_return_t;
typedef int boolean_t;
typedef uint64_t vm_map_address_t, vm_map_size_t, vm_map_offset_t, vm_size_t, vm_object_offset_t;
#define KERN_SUCCESS 0
#define KERN_INVALID_ADDRESS 1
#define KERN_INVALID_ARGUMENT 4
#define KERN_RESOURCE_SHORTAGE 6
#define KERN_NOT_SUPPORTED 46
#define TRUE 1
#define FALSE 0
#define VM_MAP_COPY_KERNEL_BUFFER 3
#define DTAPE_OOL_ZEROCOPY_MIN (64 * 1024)

typedef struct vm_map { int kernel; } *vm_map_t;
struct vm_map_copy {
	int type;
	vm_object_offset_t offset;
	vm_map_size_t size;
	union { void* kdata; } c_u;
	char dtape_copy_data[];
};
typedef struct vm_map_copy* vm_map_copy_t;
#define cpy_kdata c_u.kdata

static int dtape_ool_zerocopy = 1;
static int vm_kernel_map_is_kernel(vm_map_t map) { return map->kernel; }

/* the real dtape_copyin_memfd refuses a range it cannot page-round (and a memfd it cannot create or size) with
 * KERN_NOT_SUPPORTED, and the caller then takes the kernel buffer path: the model always does */
static kern_return_t dtape_copyin_memfd(vm_map_t src_map, vm_map_address_t src_addr, vm_map_size_t len, vm_map_copy_t* out) {
	(void)src_map; (void)src_addr; (void)len; (void)out;
	return KERN_NOT_SUPPORTED;
}

static void* last_block;
static size_t last_size;
/* the block is padded so that writes past the requested size land in the padding; copyinmap() reports them */
static void* model_malloc(size_t size) {
	last_block = malloc(size > SIZE_MAX - 4096 ? size : size + 4096);
	last_size = size;
	return last_block;
}
#define malloc model_malloc

static int copies;
static kern_return_t copyinmap(vm_map_t map, vm_map_offset_t from, void* to, vm_size_t length) {
	(void)map; (void)from;
	copies++;
	if (last_size < sizeof(struct vm_map_copy)) {
		printf("FAIL: the %zu-byte struct vm_map_copy header was written into a %zu-byte block (len %llu)\n",
			sizeof(struct vm_map_copy), last_size, (unsigned long long)length);
		exit(1);
	}
	size_t room = (size_t)((char*)last_block + last_size - (char*)to);
	if (length > room) {
		printf("FAIL: copyinmap asked to write %llu bytes into the %zu bytes left of a %zu-byte block\n",
			(unsigned long long)length, room, last_size);
		exit(1);
	}
	return KERN_SUCCESS;
}

#define VM_MAP_PAGE_MASK(map) 16383ULL
#define vm_map_trunc_page(a, m) ((a) & ~(m))
#define vm_map_round_page(a, m) (((a) + (m)) & ~(m))
static void vm_map_remove(vm_map_t map, uint64_t start, uint64_t end, int flags) { (void)map; (void)start; (void)end; (void)flags; }

FN_BODY

static int failures;
static void check(const char* name, int kernel, vm_map_address_t addr, vm_map_size_t len, kern_return_t want) {
	struct vm_map map = { kernel };
	vm_map_copy_t copy = NULL;
	kern_return_t kr = vm_map_copyin_common(&map, addr, len, FALSE, FALSE, &copy, FALSE);
	printf("%s %s: kr=%d (want %d)\n", kr == want ? "ok" : "FAIL", name, kr, want);
	if (kr != want) {
		failures++;
	}
	if (kr == KERN_SUCCESS) {
		free(copy);
	}
}

int main(void) {
	check("small read of a task", 0, 0x10000, 100, KERN_SUCCESS);
	check("size 2^64-16 from a task (zero-copy refuses it)", 0, 0x10000, UINT64_MAX - 15, KERN_INVALID_ARGUMENT);
	check("size 2^64-16 from kernel_map", 1, 0x10000, UINT64_MAX - 15, KERN_INVALID_ARGUMENT);
	check("smallest size that wraps the block", 1, 0x10000, UINT64_MAX - sizeof(struct vm_map_copy) + 1,
		KERN_INVALID_ARGUMENT);
	check("range wrapping the address space", 0, UINT64_MAX - 0xfff, 0x2000, KERN_INVALID_ARGUMENT);
	/* at address 0 the range does not wrap, so only the size check refuses these */
	check("size 2^64-16 at address 0", 0, 0, UINT64_MAX - 15, KERN_INVALID_ARGUMENT);
	check("smallest size that wraps the block, at address 0 of kernel_map", 1, 0, UINT64_MAX - sizeof(struct vm_map_copy) + 1,
		KERN_INVALID_ARGUMENT);
	check("largest size that does not wrap the block, at address 0", 0, 0, UINT64_MAX - sizeof(struct vm_map_copy),
		KERN_RESOURCE_SHORTAGE);
	if (failures) {
		printf("FAIL: %d case(s)\n", failures);
		return 1;
	}
	puts("PASS: vm_map_copyin_common refuses wrapping sizes and ranges");
	return 0;
}
C

python3 -c '
import sys
path = sys.argv[1]
body = sys.stdin.read()
src = open(path).read().replace("FN_BODY", body)
open(path, "w").write(src)
' "$work/harness.c" <<<"$fn_body"

"${CC:-cc}" -std=gnu11 -O1 -Wall -Wno-unused-function -Werror=implicit-function-declaration "$work/harness.c" -o "$work/harness"
"$work/harness"
