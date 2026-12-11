#!/usr/bin/env bash
# D340: statfs, fstatfs and getfsstat report f_bsize in the unit of the block counts and f_iosize as the transfer size.
# Linux counts f_blocks, f_bfree and f_bavail in f_frsize units and gives the preferred transfer size as f_bsize; macOS
# counts in f_bsize and gives the transfer size as f_iosize. The conversion copied Linux's f_bsize to f_bsize and never
# set f_iosize, so on a filesystem where the two sizes differ the volume size and free space came out wrong, and statfs
# and getfsstat left whatever the caller's buffer held in f_iosize. The real statfs_linux_to_bsd() and
# statfs_linux_to_bsd64() and the structures they convert are cut from the tree's libsystem_kernel emulation and run on
# the host.
# Adapted from darlinghq/darling-xnu darling/tests/statfs-fragment-size.c (8d93222a, GPL-3.0).
set -euo pipefail
darling=$(realpath "${1:?usage: run_statfs_frsize_test.sh DARLING_TREE}")
emu=$darling/src/external/xnu/darling/src/libsystem_kernel/emulation

work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT

for name in bsd_statfs bsd_statfs64 linux_statfs64; do
    awk -v start="^struct $name\$" '$0 ~ start { grab = 1 } grab { print } grab && /^};/ { exit }' \
        "$emu/include/conversion/stat/common.h" >>"$work/structs.inc"
    grep -q "^struct $name\$" "$work/structs.inc" || { echo "FAIL: struct $name not found"; exit 2; }
done
for fn in statfs_linux_to_bsd statfs_linux_to_bsd64; do
    awk -v start="^void $fn\\\\(" '$0 ~ start { grab = 1 } grab { print } grab && /^}/ { grab = 0; print "" }' \
        "$emu/src/conversion/stat/common.c" >>"$work/convert.inc"
    grep -q "^void $fn(" "$work/convert.inc" || { echo "FAIL: $fn not found"; exit 2; }
done

cat >"$work/harness.c" <<'C'
#include <stdio.h>
#include <string.h>
typedef long __kernel_long_t;
#include "structs.inc"
static unsigned int statfs_flags_linux_to_bsd(long flags, long type) { (void)flags; (void)type; return 0; }
#include "convert.inc"

static int failures;
static void check(const char* what, long long got, long long want) {
	printf("%s %s: %lld (want %lld)\n", got == want ? "ok" : "FAIL", what, got, want);
	failures += got != want;
}

static void convert(long bsize, long frsize) {
	struct linux_statfs64 l;
	memset(&l, 0, sizeof(l));
	l.f_bsize = bsize;
	l.f_frsize = frsize;
	l.f_blocks = 1000;
	l.f_bfree = 600;
	l.f_bavail = 500;
	struct bsd_statfs64 out;
	memset(&out, 0x7f, sizeof(out));   /* the caller's buffer holds whatever it held */
	strcpy(out.f_mntfromname, "pool/home");   /* getfsstat fills these before it converts */
	strcpy(out.f_fstypename, "zfs");
	statfs_linux_to_bsd64(&l, &out);
	struct bsd_statfs out32;
	memset(&out32, 0x7f, sizeof(out32));
	statfs_linux_to_bsd(&l, &out32);
	long want_bsize = frsize ? frsize : bsize;
	char what[96];
	snprintf(what, sizeof(what), "bsize %ld frsize %ld: f_bsize", bsize, frsize);
	check(what, out.f_bsize, want_bsize);
	snprintf(what, sizeof(what), "bsize %ld frsize %ld: f_iosize", bsize, frsize);
	check(what, out.f_iosize, bsize);
	snprintf(what, sizeof(what), "bsize %ld frsize %ld: volume bytes", bsize, frsize);
	check(what, (long long)out.f_blocks * out.f_bsize, 1000LL * want_bsize);
	snprintf(what, sizeof(what), "bsize %ld frsize %ld: free bytes", bsize, frsize);
	check(what, (long long)out.f_bfree * out.f_bsize, 600LL * want_bsize);
	snprintf(what, sizeof(what), "bsize %ld frsize %ld: available bytes", bsize, frsize);
	check(what, (long long)out.f_bavail * out.f_bsize, 500LL * want_bsize);
	snprintf(what, sizeof(what), "bsize %ld frsize %ld: names filled before the conversion kept", bsize, frsize);
	check(what, strcmp(out.f_mntfromname, "pool/home") == 0 && strcmp(out.f_fstypename, "zfs") == 0, 1);
	snprintf(what, sizeof(what), "bsize %ld frsize %ld: legacy f_bsize/f_iosize", bsize, frsize);
	check(what, out32.f_bsize * 1000000LL + out32.f_iosize, want_bsize * 1000000LL + bsize);
}

int main(void) {
	convert(4096, 4096);     /* ext4, tmpfs */
	convert(131072, 131072); /* ZFS */
	convert(1048576, 4096);  /* an NFS or FUSE mount whose transfer size is larger than its block */
	convert(512, 4096);      /* a block larger than the transfer size */
	convert(4096, 0);        /* a kernel that predates f_frsize */
	if (failures) {
		printf("FAIL: %d check(s)\n", failures);
		return 1;
	}
	puts("PASS: statfs reports f_bsize in the unit of the block counts and f_iosize as the transfer size");
	return 0;
}
C
"${CC:-cc}" -std=gnu11 -O1 -Wall -Wno-unused-function -I "$work" "$work/harness.c" -o "$work/harness"
"$work/harness"
