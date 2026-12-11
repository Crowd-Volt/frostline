#!/usr/bin/env bash
# D342: sendmsg converts msg_name the way sendto does.
# sendmsg copied msg_name into a stack buffer of msg_namelen bytes and only swapped the family, so an AF_UNIX path was
# never expanded below the device's prefix (sendto expands it), msg_namelen was not bounded, and a NULL msg_name with a
# non-zero msg_namelen left the Linux msg_name unset. The real sys_sendmsg_nocancel() and the real
# sockaddr_fixup_size_from_bsd() and sockaddr_fixup_from_bsd() are cut from the tree's libsystem_kernel emulation and run
# on the host, with the Linux sendmsg call captured and vchroot_expand() modelled as a device's 32-byte prefix.
set -euo pipefail
darling=$(realpath "${1:?usage: run_sendmsg_name_test.sh DARLING_TREE}")
emu=$darling/src/external/xnu/darling/src/libsystem_kernel/emulation

work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT

awk '/^int sockaddr_fixup_from_linux\(/ { exit } !/^#include/ { print }' \
    "$emu/src/xnu_syscall/bsd/helper/network/duct.c" >"$work/fixup.inc"
grep -qF 'int sockaddr_fixup_from_bsd(' "$work/fixup.inc" || { echo "FAIL: sockaddr_fixup_from_bsd not found"; exit 2; }
awk '/^long sys_sendmsg_nocancel\(/ { grab = 1 } grab { print } grab && /^}/ { exit }' \
    "$emu/src/xnu_syscall/bsd/impl/network/sendmsg.c" >"$work/sendmsg.inc"
grep -q '^long sys_sendmsg_nocancel(' "$work/sendmsg.inc" || { echo "FAIL: sys_sendmsg_nocancel not found"; exit 2; }
cp "$emu/include/xnu_syscall/bsd/helper/network/duct.h" "$work/duct.h"
cp "$emu/include/linux_premigration/vchroot_expand.h" "$work/vchroot_expand.h"
cp "$emu/include/conversion/network/recvmsg.h" "$work/recvmsg.h"

cat >"$work/harness.c" <<'C'
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <sys/wait.h>
/* Darwin's values: the emulation is built against Darwin's headers. */
#define PF_LOCAL 1
#define PF_INET 2
#define EINVAL 22
#define ENAMETOOLONG 63
#define LINUX_PF_LOCAL 1
#define LINUX_PF_INET 2
#include "duct.h"
#include "vchroot_expand.h"
#include "recvmsg.h"

#define PREFIX "/var/lib/frostline/dn-0123abcd/p"   /* 32 bytes, as on a device */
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

static long darling_route_socket_reject_other_io(int fd) { (void) fd; return 0; }
static int darling_nosigpipe_get(int fd) { (void) fd; return 0; }
static int msgflags_bsd_to_linux(int flags) { return flags; }
int socket_level_bsd_to_linux(int level) { return level; }
static int cmsg_type_bsd_to_linux(int level, int type) { (void) level; return type; }

/* The Linux call: record what the kernel would get. */
static int calls;
static unsigned char seen_name[512];
static int seen_name_null;
static unsigned int seen_namelen;
#define __NR_sendmsg 46
#define LINUX_MSG_NOSIGNAL 0x4000
#define DARLING_BSD_MSG_NOSIGNAL 0x80000
static int caller_name_null;
static long fake_sendmsg(long nr, int fd, const struct linux_msghdr* m, int flags) {
	(void) nr; (void) fd; (void) flags;
	calls++;
	seen_name_null = m->msg_name == NULL;
	seen_namelen = m->msg_namelen;
	if (m->msg_name != NULL && !caller_name_null)   /* with a NULL msg_name the old code left this pointer unset */
		memcpy(seen_name, m->msg_name, m->msg_namelen < sizeof(seen_name) ? m->msg_namelen : sizeof(seen_name));
	return 5;
}
#define LINUX_SYSCALL(nr, ...) fake_sendmsg(nr, __VA_ARGS__)
#include "sendmsg.inc"

static int failures;
static void check(const char* what, int ok) {
	printf("%s %s\n", ok ? "ok" : "FAIL", what);
	failures += !ok;
}

static unsigned char guest[512];
static long send_with(void* name, unsigned int namelen) {
	struct bsd_msghdr m;
	memset(&m, 0, sizeof(m));
	m.msg_name = name;
	m.msg_namelen = namelen;
	caller_name_null = name == NULL;
	calls = 0;
	seen_name_null = -1;
	seen_namelen = 0xdead;
	memset(seen_name, 0, sizeof(seen_name));
	return sys_sendmsg_nocancel(3, &m, 0);
}

static unsigned int un(const char* path) {   /* a Darwin sockaddr_un in guest[], returning its length */
	unsigned int len = 2 + strlen(path) + 1;
	memset(guest, 'Z', sizeof(guest));
	guest[0] = (unsigned char) len;
	guest[1] = PF_LOCAL;
	memcpy(guest + 2, path, strlen(path) + 1);
	return len;
}

static void huge_namelen(void) {   /* a child: base allocates msg_namelen bytes on the stack */
	fflush(stdout);
	pid_t pid = fork();
	if (pid == 0) {
		un("/tmp/x");
		long ret = send_with(guest, 0x7fffffffu);
		if (ret != -ENAMETOOLONG || calls != 0)
			_exit(1);
		ret = send_with(guest, 0xffffffffu);
		_exit(ret == -ENAMETOOLONG && calls == 0 ? 0 : 2);
	}
	int status = 0;
	waitpid(pid, &status, 0);
	char line[160];
	snprintf(line, sizeof(line), "msg_namelen 0x7fffffff and 0xffffffff: ENAMETOOLONG without a call (child %s %d)",
		WIFSIGNALED(status) ? "signal" : "exit", WIFSIGNALED(status) ? WTERMSIG(status) : WEXITSTATUS(status));
	check(line, WIFEXITED(status) && WEXITSTATUS(status) == 0);
}

int main(void) {
	char line[256];
	long ret;

	ret = send_with(guest, un("/tmp/log.sock"));
	snprintf(line, sizeof(line), "AF_UNIX name is expanded below the prefix: ret %ld, path \"%s\"", ret, (char*) seen_name + 2);
	check(line, ret == 5 && calls == 1 && seen_name_null == 0 && seen_name[0] == LINUX_PF_LOCAL && seen_name[1] == 0 &&
		strcmp((char*) seen_name + 2, PREFIX "/tmp/log.sock") == 0 && seen_namelen == 2 + strlen(PREFIX "/tmp/log.sock"));

	char p[128];
	memset(p, 'a', 100);
	p[0] = '/';
	p[100] = 0;
	ret = send_with(guest, un(p));
	snprintf(line, sizeof(line), "AF_UNIX name too long after the prefix: ret %ld (want %d), %d call(s)", ret, -ENAMETOOLONG, calls);
	check(line, ret == -ENAMETOOLONG && calls == 0);

	ret = send_with(NULL, 16);
	snprintf(line, sizeof(line), "NULL msg_name with msg_namelen 16: ret %ld, Linux name %s, namelen %u", ret,
		seen_name_null == 1 ? "NULL" : "set", seen_namelen);
	check(line, ret == 5 && calls == 1 && seen_name_null == 1 && seen_namelen == 0);

	un("/tmp/log.sock");
	ret = send_with(guest, 2);
	snprintf(line, sizeof(line), "AF_UNIX name with no path: ret %ld (want %d), %d call(s)", ret, -EINVAL, calls);
	check(line, ret == -EINVAL && calls == 0);
	ret = send_with(guest, 1);
	snprintf(line, sizeof(line), "1-byte name: ret %ld (want %d), %d call(s)", ret, -EINVAL, calls);
	check(line, ret == -EINVAL && calls == 0);

	/* Kept as before (XNU answers EINVAL): callers may leave a buffer in msg_name on a connected socket. */
	ret = send_with(guest, 0);
	snprintf(line, sizeof(line), "msg_name with msg_namelen 0: ret %ld, Linux name %s, namelen %u", ret,
		seen_name_null == 1 ? "NULL" : "set", seen_namelen);
	check(line, ret == 5 && calls == 1 && seen_name_null == 1 && seen_namelen == 0);

	{
		unsigned char sin[16] = { 16, PF_INET, 0x1f, 0x90, 127, 0, 0, 1 };
		memcpy(guest, sin, sizeof(sin));
		ret = send_with(guest, 16);
		check("AF_INET name passes through with its family converted", ret == 5 && calls == 1 && seen_namelen == 16 &&
			seen_name[0] == LINUX_PF_INET && seen_name[1] == 0 && memcmp(seen_name + 2, sin + 2, 14) == 0);
	}

	huge_namelen();

	if (failures) {
		printf("FAIL: %d check(s)\n", failures);
		return 1;
	}
	puts("PASS: sendmsg converts msg_name the way sendto does");
	return 0;
}
C
"${CC:-cc}" -std=gnu11 -O1 -Wall -Wno-unused-function -Wno-format-truncation -Wno-unused-variable -I "$work" "$work/harness.c" -o "$work/harness"
"$work/harness"
