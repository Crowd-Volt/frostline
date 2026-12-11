#!/usr/bin/env bash
# D341: a Darwin AF_UNIX address whose path does not fit Linux's sun_path after the prefix is refused, never cut.
# bind, connect and sendto turn the guest's sockaddr_un into a Linux one with sockaddr_fixup_from_bsd(): the path is
# expanded below the device's prefix and copied back into Darwin's 104-byte sun_path, so an expanded path longer than
# 103 bytes was cut short silently and the call used a different path. The guest's length was not checked either: an
# address longer than 106 bytes was copied into a 106-byte buffer, and a path without a terminating NUL inside that
# length was read past its end. XNU takes AF_UNIX addresses of up to 255 bytes. The real sockaddr_fixup_size_from_bsd()
# and sockaddr_fixup_from_bsd() are cut from the tree's libsystem_kernel emulation and run on the host, with
# vchroot_expand() modelled as a device's 32-byte prefix.
set -euo pipefail
darling=$(realpath "${1:?usage: run_unix_path_length_test.sh DARLING_TREE}")
emu=$darling/src/external/xnu/darling/src/libsystem_kernel/emulation

work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT

# Everything in duct.c up to sockaddr_fixup_from_linux(): the size helper, sockaddr_fixup_from_bsd() and any helper they use.
awk '/^int sockaddr_fixup_from_linux\(/ { exit } !/^#include/ { print }' \
    "$emu/src/xnu_syscall/bsd/helper/network/duct.c" >"$work/fixup.inc"
for fn in 'unsigned long sockaddr_fixup_size_from_bsd(' 'int sockaddr_fixup_from_bsd('; do
    grep -qF "$fn" "$work/fixup.inc" || { echo "FAIL: $fn not found"; exit 2; }
done
cp "$emu/include/xnu_syscall/bsd/helper/network/duct.h" "$work/duct.h"
cp "$emu/include/linux_premigration/vchroot_expand.h" "$work/vchroot_expand.h"

cat >"$work/harness.c" <<'C'
#include <stdio.h>
#include <string.h>
/* Darwin's values: the emulation is built against Darwin's headers. */
#define PF_LOCAL 1
#define PF_INET 2
#define EINVAL 22
#define ENAMETOOLONG 63
#define LINUX_PF_LOCAL 1
#define LINUX_PF_INET 2
#include "duct.h"
#include "vchroot_expand.h"

#define PREFIX "/var/lib/frostline/dn-0123abcd/p"   /* 32 bytes, as on a device */
#define PLEN ((int) sizeof(PREFIX) - 1)
static int sfamily_bsd_to_linux(int family) { return family; }
static int errno_linux_to_bsd(int err) { return err; }
static int get_perthread_wd(void) { return -100; }
int vchroot_expand(struct vchroot_expand_args* args) {
	char in[sizeof(args->path)];
	strcpy(in, args->path);
	snprintf(args->path, sizeof(args->path), "%s%s%s", PREFIX, in[0] == '/' ? "" : "/w/", in);
	return 0;
}
#include "fixup.inc"

static int failures;
static void check(const char* what, int ok) {
	printf("%s %s\n", ok ? "ok" : "FAIL", what);
	failures += !ok;
}

/* The caller's buffer is __builtin_alloca(sockaddr_fixup_size_from_bsd()); here it is a larger buffer of garbage, so
 * a write past that size and a read of uninitialised bytes both show. */
#define ARENA 512
static unsigned char guest[ARENA];
static unsigned char arena[ARENA];

static int run(int family, const char* path, int terminate, int len, unsigned long* size) {
	memset(guest, 'Z', sizeof(guest));
	guest[0] = (unsigned char) len;
	guest[1] = (unsigned char) family;
	memcpy(guest + 2, path, strlen(path) + (terminate ? 1 : 0));
	memset(arena, 0xa5, sizeof(arena));
	arena[ARENA - 1] = 0;
	*size = sockaddr_fixup_size_from_bsd(guest, len);
	return sockaddr_fixup_from_bsd((struct sockaddr_fixup*) arena, guest, len);
}

static int untouched_past(unsigned long size) {
	for (unsigned long i = size; i < ARENA - 1; i++)
		if (arena[i] != 0xa5)
			return 0;
	return 1;
}

static void accepted(const char* what, const char* path, int terminate, int len, const char* want) {
	unsigned long size;
	int ret = run(PF_LOCAL, path, terminate, len, &size);
	char line[256];
	const char* got = (const char*) arena + 2;
	int ok = ret == (int) (2 + strlen(want)) && arena[0] == LINUX_PF_LOCAL && arena[1] == 0 &&
		strnlen(got, size - 2) < size - 2 && strcmp(got, want) == 0 && untouched_past(size);
	snprintf(line, sizeof(line), "%s: ret %d, path %zu bytes (want %zu)", what, ret, strnlen(got, ARENA - 3), strlen(want));
	check(line, ok);
}

static void refused(const char* what, const char* path, int terminate, int len, int want) {
	unsigned long size;
	int ret = run(PF_LOCAL, path, terminate, len, &size);
	char line[256];
	int clean = untouched_past(size);
	snprintf(line, sizeof(line), "%s: ret %d (want %d), %s past the %lu-byte buffer", what, ret, want,
		clean ? "nothing written" : "WRITTEN", size);
	check(line, ret == want && clean);
}

static char* path_of(char* buf, int n) {   /* an absolute path of exactly n bytes */
	memset(buf, 'a', n);
	buf[0] = '/';
	buf[n] = 0;
	return buf;
}

int main(void) {
	char p[256], want[512];

	accepted("short path", "/tmp/s.sock", 1, 2 + 12, PREFIX "/tmp/s.sock");
	accepted("relative path", "s.sock", 1, 2 + 7, PREFIX "/w/s.sock");
	accepted("length counts the path without its NUL", "/tmp/abcde", 0, 2 + 10, PREFIX "/tmp/abcde");

	/* Darwin's sun_path holds 103 bytes and a NUL, Linux's 107 and a NUL. */
	path_of(p, 103 - PLEN);
	snprintf(want, sizeof(want), "%s%s", PREFIX, p);
	accepted("path of 103 bytes expanded", p, 1, 2 + 103 - PLEN + 1, want);
	path_of(p, 104 - PLEN);
	snprintf(want, sizeof(want), "%s%s", PREFIX, p);
	accepted("path of 104 bytes expanded", p, 1, 2 + 104 - PLEN + 1, want);
	path_of(p, 107 - PLEN);
	snprintf(want, sizeof(want), "%s%s", PREFIX, p);
	accepted("path of 107 bytes expanded (Linux's longest)", p, 1, 2 + 107 - PLEN + 1, want);

	path_of(p, 108 - PLEN);
	refused("path of 108 bytes expanded", p, 1, 2 + 108 - PLEN + 1, -ENAMETOOLONG);
	path_of(p, 80);
	refused("80-byte path", p, 1, 2 + 81, -ENAMETOOLONG);
	path_of(p, 104);
	refused("104-byte path filling sun_path without a NUL", p, 0, 106, -ENAMETOOLONG);

	/* XNU takes an AF_UNIX address of up to SOCK_MAXADDRLEN (255) bytes, longer than sockaddr_un (106). */
	accepted("128-byte address (sizeof(sockaddr_storage)) with a short path", "/tmp/s.sock", 1, 128, PREFIX "/tmp/s.sock");
	accepted("255-byte address with a short path", "/tmp/s.sock", 1, 255, PREFIX "/tmp/s.sock");
	path_of(p, 150);
	refused("200-byte address with a 150-byte path", p, 1, 200, -ENAMETOOLONG);
	path_of(p, 20);
	refused("256-byte address", p, 1, 256, -ENAMETOOLONG);
	refused("1-byte address", p, 1, 1, -EINVAL);
	refused("address with no path", p, 1, 2, -EINVAL);

	/* The buffer fits whatever family the guest's address holds by the time it is converted. */
	{
		unsigned long size;
		memset(guest, 'Z', sizeof(guest));
		guest[0] = 20;
		guest[1] = PF_INET;
		size = sockaddr_fixup_size_from_bsd(guest, 20);
		guest[1] = PF_LOCAL;
		memcpy(guest + 2, "/tmp/s.sock", 12);
		memset(arena, 0xa5, sizeof(arena));
		arena[ARENA - 1] = 0;
		int ret = sockaddr_fixup_from_bsd((struct sockaddr_fixup*) arena, guest, 20);
		char line[160];
		snprintf(line, sizeof(line), "family changed to AF_UNIX after sizing: ret %d, %s past the %lu-byte buffer", ret,
			untouched_past(size) ? "nothing written" : "WRITTEN", size);
		check(line, untouched_past(size));
	}

	/* Other families pass through with only the family converted. */
	{
		unsigned long size;
		unsigned char sin[16] = { 16, PF_INET, 0x1f, 0x90, 127, 0, 0, 1 };
		memcpy(guest, sin, sizeof(sin));
		memset(arena, 0xa5, sizeof(arena));
		size = sockaddr_fixup_size_from_bsd(guest, 16);
		int ret = sockaddr_fixup_from_bsd((struct sockaddr_fixup*) arena, guest, 16);
		check("AF_INET passes through", ret == 16 && arena[0] == LINUX_PF_INET && arena[1] == 0 &&
			memcmp(arena + 2, sin + 2, 14) == 0 && untouched_past(size));
	}

	{
		unsigned long size;
		guest[0] = 1;
		guest[1] = PF_INET;
		memset(arena, 0xa5, sizeof(arena));
		size = sockaddr_fixup_size_from_bsd(guest, 1);
		int ret = sockaddr_fixup_from_bsd((struct sockaddr_fixup*) arena, guest, 1);
		char line[128];
		snprintf(line, sizeof(line), "1-byte AF_INET address: ret %d (want %d)", ret, -EINVAL);
		check(line, ret == -EINVAL && untouched_past(size));
	}

	{
		unsigned long size;
		guest[0] = 0;
		guest[1] = PF_INET;
		memset(arena, 0xa5, sizeof(arena));
		size = sockaddr_fixup_size_from_bsd(guest, 256);
		int ret = sockaddr_fixup_from_bsd((struct sockaddr_fixup*) arena, guest, 256);
		char line[128];
		snprintf(line, sizeof(line), "256-byte AF_INET address: ret %d (want %d)", ret, -ENAMETOOLONG);
		check(line, ret == -ENAMETOOLONG && untouched_past(size));
	}

	{
		unsigned long size;
		unsigned char sin[16] = { 0, PF_INET, 0x1f, 0x90, 127, 0, 0, 1 };
		memset(guest, 0, sizeof(guest));
		memcpy(guest, sin, sizeof(sin));
		memset(arena, 0xa5, sizeof(arena));
		size = sockaddr_fixup_size_from_bsd(guest, 128);
		int ret = sockaddr_fixup_from_bsd((struct sockaddr_fixup*) arena, guest, 128);
		check("128-byte AF_INET address (sizeof(sockaddr_storage)) passes through within its buffer",
			ret == 128 && arena[0] == LINUX_PF_INET && memcmp(arena + 2, sin + 2, 14) == 0 && untouched_past(size));
	}
	{
		unsigned long big = sockaddr_fixup_size_from_bsd(guest, 0x7fffffff), neg = sockaddr_fixup_size_from_bsd(guest, -1);
		char line[128];
		snprintf(line, sizeof(line), "buffer size for lengths 0x7fffffff and -1: %lu and %lu bytes", big, neg);
		check(line, big <= 255 && neg <= 255);
	}

	if (failures) {
		printf("FAIL: %d check(s)\n", failures);
		return 1;
	}
	puts("PASS: an AF_UNIX path that does not fit after the prefix is refused, never cut");
	return 0;
}
C
"${CC:-cc}" -std=gnu11 -O1 -Wall -Wno-unused-function -Wno-format-truncation -I "$work" "$work/harness.c" -o "$work/harness"
"$work/harness"
