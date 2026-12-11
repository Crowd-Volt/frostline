#!/usr/bin/env bash
# D338: lseek() with Darwin's SEEK_HOLE (3) and SEEK_DATA (4) does what they say. Linux numbers them the other way round
# and sys_lseek() passed whence through, so on a file without holes SEEK_HOLE from 0 answered 0 (data) instead of the
# file's size. The tree's lseek.c is compiled on the host against its own headers, with linux_syscall() making the real
# system call on a real file.
# Adapted from darlinghq/darling-xnu darling/tests/lseek-seek-hole-data.c (fbaa20f9, GPL-3.0).
set -euo pipefail
darling=$(realpath "${1:?usage: run_lseek_hole_data_test.sh DARLING_TREE}")
emu=$darling/src/external/xnu/darling/src/libsystem_kernel/emulation
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
mkdir -p "$work/darling"
ln -s "$emu/include" "$work/darling/emulation"
arch=()
case "$(uname -m)" in
    x86_64) ;;
    aarch64) arch=(-D__arm64__) ;;
    *) echo "lseek probe needs a 64-bit x86 or ARM host" >&2; exit 2 ;;
esac

cat >"$work/probe.c" <<'C'
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/syscall.h>
#include <unistd.h>

long long sys_lseek(int fd, long long offset, int whence);
long linux_syscall(long a1, long a2, long a3, long a4, long a5, long a6, int nr) {
	long r = syscall(nr, a1, a2, a3, a4, a5, a6);
	return r < 0 ? -errno : r;
}
int errno_linux_to_bsd(int err) { return err; }

int main(void) {
	char path[] = "/tmp/lseek-hole-data.XXXXXX";
	int fd = mkstemp(path);
	if (fd < 0) {
		perror("mkstemp");
		return 2;
	}
	unlink(path);
	char data[8192];
	memset(data, 'x', sizeof(data));
	if (write(fd, data, sizeof(data)) != (ssize_t)sizeof(data)) {
		perror("write");
		return 2;
	}
	int failures = 0;
	long long hole = sys_lseek(fd, 0, 3 /* Darwin SEEK_HOLE */);
	long long dat = sys_lseek(fd, 0, 4 /* Darwin SEEK_DATA */);
	long long cur = sys_lseek(fd, 100, 0 /* SEEK_SET */);
	printf("SEEK_HOLE from 0: %lld (want %zu); SEEK_DATA from 0: %lld (want 0); SEEK_SET 100: %lld\n", hole, sizeof(data), dat, cur);
	failures += hole != (long long)sizeof(data);
	failures += dat != 0;
	failures += cur != 100;
	if (failures) {
		puts("FAIL: lseek's SEEK_HOLE/SEEK_DATA");
		return 1;
	}
	puts("PASS: lseek with Darwin's SEEK_HOLE and SEEK_DATA");
	return 0;
}
C
"${CC:-cc}" -std=gnu11 -O1 -w "${arch[@]}" -I "$work" "$work/probe.c" "$emu/src/xnu_syscall/bsd/impl/unistd/lseek.c" -o "$work/probe"
"$work/probe"
