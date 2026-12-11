#!/usr/bin/env bash
# D344: getattrlist's volume sizes count in the block unit, and ATTR_VOL_IOBLOCKSIZE is the transfer size.
# Linux counts f_blocks, f_bfree and f_bavail in f_frsize units and gives the preferred transfer size as f_bsize; XNU's
# getvolattrlist() multiplies the counts by the block size and gives f_iosize as IOBLOCKSIZE. getattrlist multiplied the
# counts by Linux's f_bsize, so where the two differ (NFS and FUSE mounts with a large transfer size) ATTR_VOL_SIZE,
# SPACEFREE and SPACEAVAIL came out too large. The real volume-attribute cases of getattrlist_generic.c (from the block
# size through IOBLOCKSIZE) and struct linux_statfs64 are cut from the tree's libsystem_kernel emulation and run on the host.
set -euo pipefail
darling=$(realpath "${1:?usage: run_getattrlist_vol_sizes_test.sh DARLING_TREE}")
emu=$darling/src/external/xnu/darling/src/libsystem_kernel/emulation

work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT

awk '/^struct linux_statfs64$/ { grab = 1 } grab { print } grab && /^};/ { exit }' \
    "$emu/include/conversion/stat/common.h" >"$work/structs.inc"
grep -q '^struct linux_statfs64$' "$work/structs.inc" || { echo "FAIL: struct linux_statfs64 not found"; exit 2; }
awk '/const uint64_t bs = / { grab = 1 } grab { print } grab && /IOBLOCKSIZE \*\// { exit }' \
    "$emu/include/xnu_syscall/bsd/helper/xattr/getattrlist_generic.c" >"$work/cases.inc"
grep -q 'IOBLOCKSIZE' "$work/cases.inc" || { echo "FAIL: volume attribute cases not found"; exit 2; }
grep -E 'case 0x800000: .*SPACEUSED' "$emu/include/xnu_syscall/bsd/helper/xattr/getattrlist_generic.c" >"$work/used.inc" ||
    { echo "FAIL: SPACEUSED case not found"; exit 2; }

cat >"$work/harness.c" <<'C'
#include <stdint.h>
#include <stdio.h>
#include <string.h>
typedef long __kernel_long_t;
#include "structs.inc"
#define PUT32(v) do { uint32_t _v = (uint32_t)(v); memcpy(next, &_v, 4); } while (0)
#define PUT64(v) do { uint64_t _v = (uint64_t)(v); memcpy(next, &_v, 8); } while (0)

static uint64_t attr(const struct linux_statfs64* in, uint32_t bit) {
	struct linux_statfs64 vsf = *in;
	uint32_t ret_vol = bit;
	unsigned char buf[8] = { 0 };
	unsigned char* next = buf;
	{
#include "cases.inc"
#include "used.inc"
	default: break;
	}
	}
	uint64_t v = 0;
	memcpy(&v, buf, bit == 0x80 ? 4 : 8);   /* IOBLOCKSIZE is 32 bits, the others 64 */
	return v;
}

static int failures;
static void check(const char* what, unsigned long long got, unsigned long long want) {
	printf("%s %s: %llu (want %llu)\n", got == want ? "ok" : "FAIL", what, got, want);
	failures += got != want;
}

/* unit: the block unit the counts are in; io: the transfer size. */
static void volume(long bsize, long frsize, unsigned long long unit, unsigned long long io) {
	struct linux_statfs64 s;
	memset(&s, 0, sizeof(s));
	s.f_bsize = bsize;
	s.f_frsize = frsize;
	s.f_blocks = 1000;
	s.f_bfree = 600;
	s.f_bavail = 500;
	char what[96];
#define CHECK(name, bit, want) snprintf(what, sizeof(what), "bsize %ld frsize %ld: %s", bsize, frsize, name); check(what, attr(&s, bit), want)
	CHECK("SIZE", 0x4, 1000 * unit);
	CHECK("SPACEFREE", 0x8, 600 * unit);
	CHECK("SPACEAVAIL", 0x10, 500 * unit);
	CHECK("MINALLOCATION", 0x20, unit);
	CHECK("ALLOCATIONCLUMP", 0x40, unit);
	CHECK("IOBLOCKSIZE", 0x80, io);
	CHECK("SPACEUSED", 0x800000, 400 * unit);
}

int main(void) {
	volume(4096, 4096, 4096, 4096);           /* ext4, tmpfs */
	volume(131072, 131072, 131072, 131072);   /* ZFS */
	volume(1048576, 4096, 4096, 1048576);     /* an NFS or FUSE mount whose transfer size is larger than its block */
	volume(1024, 0, 1024, 1024);              /* f_frsize left 0 (Linux fills it since 2.6; defensive) */
	volume(0, 0, 4096, 4096);                 /* nothing reported */
	if (failures) {
		printf("FAIL: %d check(s)\n", failures);
		return 1;
	}
	puts("PASS: getattrlist's volume sizes count in the block unit and IOBLOCKSIZE is the transfer size");
	return 0;
}
C
"${CC:-cc}" -std=gnu11 -O1 -Wall -Wno-unused-function -Wno-unused-variable -I "$work" "$work/harness.c" -o "$work/harness"
"$work/harness"
