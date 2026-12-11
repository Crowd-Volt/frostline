#!/usr/bin/env bash
# D337: errno_linux_to_bsd() maps every Linux errno to a Darwin one. The Linux-only errnos (ECOMM, ENOKEY, EBADFD, ...)
# passed through unchanged, as unrelated Darwin errnos (ECOMM 70 read as ESTALE) or past ELAST (strerror failed), and
# LINUX_ENOTSUP named Darwin's EOPNOTSUPP (102, Linux's ENETRESET) instead of Linux's 95. The
# tree's errno.c and duct_errno.h are compiled on the host against Darwin's own errno values (cut from the tree's
# xnu bsd/sys/errno.h, the UNIX03 spellings).
# Adapted from darlinghq/darling-xnu darling/tests/errno-linux-to-bsd.c (410b063, GPL-3.0).
set -euo pipefail
darling=$(realpath "${1:?usage: run_errno_map_test.sh DARLING_TREE}")
xnu=$darling/src/external/xnu
emu=$xnu/darling/src/libsystem_kernel/emulation
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
mkdir -p "$work/darling" "$work/sys"
ln -s "$emu/include" "$work/darling/emulation"

# Darwin's errno numbers: every `#define Exxx <number>`; EOPNOTSUPP is 102 (its UNIX03 value), as the dylib is built
python3 - "$xnu/bsd/sys/errno.h" "$work/sys/errno.h" <<'PY'
import re, sys
seen = {}
for line in open(sys.argv[1]):
    m = re.match(r'#define\s+(E[A-Z0-9]+)\s+(\d+)\b', line)
    if m:
        seen[m.group(1)] = int(m.group(2))
assert seen.get('EOPNOTSUPP') == 102 and seen.get('ENOTSUP') == 45 and seen.get('ELAST') == 106, seen
with open(sys.argv[2], 'w') as out:
    out.write('#pragma once\n')
    for name, value in seen.items():
        out.write(f'#define {name} {value}\n')
PY

cat >"$work/probe.c" <<'C'
#include <limits.h>
#include <stdio.h>
#include <sys/errno.h>
#include <darling/emulation/conversion/duct_errno.h>

int errno_linux_to_bsd(int err);

static int failures;
static void expect(const char* name, int input, int want) {
	int got = errno_linux_to_bsd(input);
	if (got != want) {
		printf("FAIL %s (Linux %d): got %d, want %d\n", name, input, got, want);
		failures++;
	}
}

int main(void) {
	expect("zero", 0, 0);
	expect("EPERM", LINUX_EPERM, EPERM);
	expect("-EAGAIN", -LINUX_EAGAIN, -EAGAIN);
	expect("E2BIG", 7 /* Linux E2BIG: the base tree has no LINUX_E2BIG */, E2BIG);
	expect("ENETRESET (overwritten by LINUX_ENOTSUP)", LINUX_ENETRESET, ENETRESET);
	expect("-ENETRESET", -LINUX_ENETRESET, -ENETRESET);
	expect("EOPNOTSUPP", LINUX_EOPNOTSUPP, EOPNOTSUPP);
	if (LINUX_ENOTSUP != 95) {
		printf("FAIL LINUX_ENOTSUP is %d, not Linux's 95 (it named Darwin's EOPNOTSUPP)\n", LINUX_ENOTSUP);
		failures++;
	}
	expect("ECOMM", LINUX_ECOMM, EIO);
	expect("-ECOMM", -LINUX_ECOMM, -EIO);
	expect("ENONET", LINUX_ENONET, ENETDOWN);
	expect("EBADFD", LINUX_EBADFD, EBADF);
	expect("ENOKEY", LINUX_ENOKEY, EACCES);
	expect("EOWNERDEAD", LINUX_EOWNERDEAD, EOWNERDEAD);
	expect("ENOTRECOVERABLE", LINUX_ENOTRECOVERABLE, ENOTRECOVERABLE);
	expect("out of the table", 400, EIO);
	expect("INT_MIN", INT_MIN, -EIO);
	for (int i = 1; i < 512; i++) {
		int pos = errno_linux_to_bsd(i), neg = errno_linux_to_bsd(-i);
		if (pos <= 0 || pos > ELAST) {
			printf("FAIL Linux %d maps to %d, outside Darwin's 1..%d\n", i, pos, ELAST);
			failures++;
		}
		if (neg != -pos) {
			printf("FAIL Linux -%d maps to %d, not -%d\n", i, neg, pos);
			failures++;
		}
	}
	if (failures) {
		printf("FAIL: %d mapping(s)\n", failures);
		return 1;
	}
	puts("PASS: every Linux errno maps to a Darwin errno");
	return 0;
}
C
# -I "$work" comes before the system directories, so <sys/errno.h> is the Darwin shim
"${CC:-cc}" -std=gnu11 -O1 -w -I "$work" "$work/probe.c" "$emu/src/conversion/errno.c" -o "$work/probe"
rc=0
"$work/probe" >"$work/out" || rc=$?
head -40 "$work/out"
if ((rc)); then
    tail -1 "$work/out"
fi
exit "$rc"
