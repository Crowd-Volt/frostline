#!/usr/bin/env bash
# D343: posix_spawn honours POSIX_SPAWN_SETSID and POSIX_SPAWN_SETSIGDEF, closes the descriptor an OPEN action moved into
# place, and fails on a file action it does not know.
# The child side of sys_posix_spawn() ignored both attributes (a daemon spawned with SETSID stayed in the caller's session;
# a signal the caller ignores stayed ignored where SETSIGDEF asked for SIG_DFL), kept the descriptor open() returned when
# an OPEN action moved it to another number (one leaked descriptor per action), and skipped an unknown action. The real
# sys_posix_spawn() is cut from the tree's libsystem_kernel emulation and run on the host with its calls recorded:
# fork returns 0, so the child side runs in the harness, and execve and exit end the run.
# Adapted from darlinghq/darling-xnu 9f7ccf2e (GPL-3.0).
set -euo pipefail
darling=$(realpath "${1:?usage: run_posix_spawn_attrs_test.sh DARLING_TREE}")
emu=$darling/src/external/xnu/darling/src/libsystem_kernel/emulation

work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT

awk '/^long sys_posix_spawn\(/ { grab = 1 } grab { print } grab && /^}/ { exit }' \
    "$emu/src/xnu_syscall/bsd/impl/process/posix_spawn.c" >"$work/spawn.inc"
grep -q '^long sys_posix_spawn(' "$work/spawn.inc" || { echo "FAIL: sys_posix_spawn not found"; exit 2; }
# The structures, without their Darwin includes.
awk '/^typedef enum/ { grab = 1 } grab && !/^#endif/ { print }' "$emu/include/conversion/process/posix_spawn.h" >"$work/structs.inc"
awk '/^struct _posix_spawn_args_desc/ { grab = 1 } grab { print } grab && /^};/ { exit }' \
    "$emu/include/xnu_syscall/bsd/impl/process/posix_spawn.h" >>"$work/structs.inc"
grep -q 'struct xnu__psfa_action' "$work/structs.inc" || { echo "FAIL: posix_spawn structures not found"; exit 2; }

cat >"$work/harness.c" <<'C'
#include <limits.h>
#include <setjmp.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>
#include <sys/types.h>
typedef unsigned int mach_port_name_t;
#include "structs.inc"

/* Darwin's values: the emulation is built against Darwin's headers. */
#define EINVAL 22
#define EPERM 1
#define SIGINT 2
#define SIGKILL 9
#define SIGTERM 15
#define SIGSTOP 17
#define SIGCHLD 20
#define POSIX_SPAWN_RESETIDS 0x0001
#define POSIX_SPAWN_SETPGROUP 0x0002
#define POSIX_SPAWN_SETSIGDEF 0x0004
#define POSIX_SPAWN_SETSIGMASK 0x0008
#define POSIX_SPAWN_SETEXEC 0x0040
#define POSIX_SPAWN_START_SUSPENDED 0x0080
#define _POSIX_SPAWN_DISABLE_ASLR 0x0100
#define POSIX_SPAWN_SETSID 0x0400
#define POSIX_SPAWN_CLOEXEC_DEFAULT 0x4000
#define LINUX_ADDR_NO_RANDOMIZE 0x40000
#define LINUX_O_CLOEXEC 02000000
#define BSD_O_RDONLY 0
#define F_GETFD 1
#define F_SETFD 2
#define FD_CLOEXEC 1
#define __NR_pipe2 59
#define __NR_personality 92
#define __NR_getdents64 61
typedef void bsd_sig_handler(int);
#define XNU_SIG_DFL ((bsd_sig_handler*) 0)
struct bsd___sigaction { bsd_sig_handler* sa_sigaction; void* sa_tramp; unsigned int sa_mask; int sa_flags; };
struct bsd_sigaction;
struct linux_dirent64 { unsigned long long d_ino, d_off; unsigned short d_reclen; unsigned char d_type; char d_name[]; };

/* Every call the child makes, in order. */
static char trace[4096];
static void note(const char* fmt, ...) {
	char one[128];
	va_list ap;
	va_start(ap, fmt);
	vsnprintf(one, sizeof(one), fmt, ap);
	va_end(ap);
	strncat(trace, one, sizeof(trace) - strlen(trace) - 2);
	strcat(trace, " ");
}
static jmp_buf done;
static int next_fd, setsid_result;

static long fake_syscall(long nr, ...) {
	if (nr == __NR_pipe2) {
		va_list ap;
		va_start(ap, nr);
		int* p = va_arg(ap, int*);
		va_end(ap);
		p[0] = 3;
		p[1] = 4;
	}
	return 0;
}
#define LINUX_SYSCALL(nr, ...) fake_syscall(nr, ##__VA_ARGS__)
static struct { unsigned long version; void (*posix_spawn_prepare)(void); void (*posix_spawn_child)(void);
	void (*posix_spawn_parent)(void); }* _libkernel_functions;
static int lab3_spawn_hooks(void) { return 0; }
static int sys_fork(void) { return 0; }
static int close_internal(int fd) { note("close(%d)", fd); return 0; }
static int sys_getgid(void) { return 0; }
static int sys_getuid(void) { return 0; }
static int sys_setgid(int g) { (void) g; return 0; }
static int sys_setuid(int u) { (void) u; return 0; }
static int sys_setpgid(int a, int b) { note("setpgid(%d,%d)", a, b); return 0; }
static int sys_sigprocmask(int how, const unsigned int* set, unsigned int* old) { (void) how; (void) set; (void) old; return 0; }
static int dserver_rpc_stop_after_exec(void) { return 0; }
static void __simple_printf(const char* f, ...) { (void) f; }
static void __simple_kprintf(const char* f, ...) { (void) f; }
static void __simple_abort(void) { longjmp(done, 2); }
static int __simple_atoi(const char* s, const char** end) { (void) end; return 0; (void) s; }
static int __simple_sprintf(char* buf, const char* f, ...) { buf[0] = 0; (void) f; return 0; }
static int sys_open(const char* path, int flags, int mode) { (void) flags; (void) mode; note("open(%s)=%d", path, next_fd); return next_fd; }
static int sys_fcntl(int fd, int cmd, long arg) { (void) fd; (void) cmd; (void) arg; return 0; }
static int sys_dup(int fd) { note("dup(%d)", fd); return 40; }
static int dup2_result;
static int dup2_internal(int from, int to) { note("dup2(%d,%d)", from, to); return dup2_result ? dup2_result : to; }
static int sys_chdir(const char* p) { (void) p; return 0; }
static int sys_fchdir(int fd) { (void) fd; return 0; }
static int sys_setsid(void) { note("setsid"); return setsid_result; }
static long sys_sigaction(int sig, const struct bsd___sigaction* nsa, struct bsd_sigaction* osa) {
	(void) osa;
	note("sigaction(%d,%s)", sig, nsa->sa_sigaction == XNU_SIG_DFL ? "DFL" : "other");
	return 0;
}
static int sys_execve(char* path, char** argv, char** envp) { (void) argv; (void) envp; note("execve(%s)", path); return -2; }
static int errno_linux_to_bsd(int e) { return e; }
static int written;
static long sys_write(int fd, const void* buf, unsigned long len) { (void) fd; (void) len; memcpy(&written, buf, sizeof(int)); return len; }
static void sys_exit(int code) { (void) code; longjmp(done, 1); }
static long sys_read(int fd, void* buf, unsigned long len) { (void) fd; (void) buf; (void) len; return 0; }
static int sys_getpid(void) { return 100; }
static int sys_kill(int pid, int sig, int posix) { (void) pid; (void) sig; (void) posix; return 0; }
static int sys_dup2(int a, int b) { return dup2_internal(a, b); }

#include "spawn.inc"

static int failures;
static void check(const char* what, int ok) {
	printf("%s %s\n   trace: %s\n", ok ? "ok" : "FAIL", what, trace);
	failures += !ok;
}

static struct xnu__posix_spawnattr attr;
static union { struct xnu__posix_spawn_file_actions f; char bytes[sizeof(struct xnu__posix_spawn_file_actions) + 4 * sizeof(struct xnu__psfa_action)]; } acts;

/* Runs the child side; returns the value it reports to the parent (written to the exec pipe). */
static long returned;
static int spawn(short flags, unsigned int sigdefault, int nacts) {
	struct _posix_spawn_args_desc desc = { sizeof(attr), &attr, sizeof(acts), nacts ? &acts.f : NULL, 0, NULL };
	char* argv[] = { "/bin/true", NULL };
	char* envp[] = { NULL };
	int pid = 0;
	attr.psa_flags = flags;
	attr.psa_sigdefault = sigdefault;
	acts.f.psfa_act_count = nacts;
	trace[0] = 0;
	written = 12345;
	returned = 12345;
	if (setjmp(done) == 0)
		returned = sys_posix_spawn(&pid, "/bin/true", &desc, argv, envp);
	return written;
}

static void open_action(int i, int target) {
	memset(&acts.f.psfa_act_acts[i], 0, sizeof(acts.f.psfa_act_acts[i]));
	acts.f.psfa_act_acts[i].psfaa_type = XNU_PSFA_OPEN;
	acts.f.psfa_act_acts[i].psfaa_filedes = target;
	strcpy(acts.f.psfa_act_acts[i].psfaa_openargs.psfao_path, "/dev/null");
}

static int before(const char* a, const char* b) {   /* a appears in the trace, and before b */
	const char* pa = strstr(trace, a);
	const char* pb = strstr(trace, b);
	return pa && pb && pa < pb;
}

int main(void) {
	int ret;

	next_fd = 10;
	setsid_result = 0;
	open_action(0, 1);
	ret = spawn(POSIX_SPAWN_SETSID, 0, 1);
	check("SETSID: setsid() after the file actions, before execve", before("open(/dev/null)", "setsid") &&
		before("setsid", "execve(/bin/true)"));
	check("OPEN to another number: open's descriptor is closed after the dup2", before("dup2(10,1)", "close(10)") &&
		before("close(10)", "execve(/bin/true)"));

	next_fd = 1;
	open_action(0, 1);
	ret = spawn(0, 0, 1);
	check("OPEN that lands on its number: nothing closed", strstr(trace, "close(1)") == NULL && strstr(trace, "dup2(") == NULL &&
		strstr(trace, "execve(/bin/true)") != NULL);

	ret = spawn(POSIX_SPAWN_SETSIGDEF, 1u << (SIGINT - 1) | 1u << (SIGKILL - 1) | 1u << (SIGTERM - 1) | 1u << (SIGSTOP - 1) |
		1u << (SIGCHLD - 1), 0);
	check("SETSIGDEF: SIGINT, SIGTERM and SIGCHLD back to SIG_DFL, SIGKILL and SIGSTOP left alone",
		before("sigaction(2,DFL) sigaction(15,DFL) sigaction(20,DFL)", "execve(/bin/true)") &&
		strstr(trace, "sigaction(9,") == NULL && strstr(trace, "sigaction(17,") == NULL);

	ret = spawn(0, 1u << (SIGINT - 1), 0);
	check("no SETSIGDEF: the default set is not applied", strstr(trace, "sigaction(") == NULL && strstr(trace, "setsid") == NULL);

	setsid_result = -EPERM;
	ret = spawn(POSIX_SPAWN_SETSID, 0, 0);
	char line[160];
	snprintf(line, sizeof(line), "SETSID that fails: the spawn reports %d (want %d) and does not exec", ret, -EPERM);
	check(line, ret == -EPERM && strstr(trace, "execve(") == NULL);
	setsid_result = 0;

	/* POSIX_SPAWN_SETEXEC: no fork, the error comes back as the return value. */
	setsid_result = -EPERM;
	written = 12345;
	spawn(POSIX_SPAWN_SETEXEC | POSIX_SPAWN_SETSID, 0, 0);
	snprintf(line, sizeof(line), "SETEXEC with a SETSID that fails: returns %ld (want %d), nothing written, no exec", returned, -EPERM);
	check(line, returned == -EPERM && written == 12345 && strstr(trace, "execve(") == NULL);
	setsid_result = 0;

	attr.psa_pgroup = 0;
	spawn(POSIX_SPAWN_SETPGROUP | POSIX_SPAWN_SETSID, 0, 0);
	check("SETPGROUP and SETSID: setpgid first, as XNU orders them", before("setpgid(0,0)", "setsid"));

	next_fd = 10;
	dup2_result = -9;
	open_action(0, 1);
	ret = spawn(0, 0, 1);
	snprintf(line, sizeof(line), "OPEN whose dup2 fails: open's descriptor closed, the spawn reports %d (want -9), no exec", ret);
	check(line, before("dup2(10,1)", "close(10)") && ret == -9 && strstr(trace, "execve(") == NULL);
	dup2_result = 0;

	memset(&acts.f.psfa_act_acts[0], 0, sizeof(acts.f.psfa_act_acts[0]));
	acts.f.psfa_act_acts[0].psfaa_type = (xnu_psfa_t) 99;
	ret = spawn(0, 0, 1);
	snprintf(line, sizeof(line), "unknown file action: the spawn reports %d (want %d) and does not exec", ret, -EINVAL);
	check(line, ret == -EINVAL && strstr(trace, "execve(") == NULL);

	memset(&acts.f.psfa_act_acts[0], 0, sizeof(acts.f.psfa_act_acts[0]));
	acts.f.psfa_act_acts[0].psfaa_type = XNU_PSFA_FILEPORT_DUP2;
	acts.f.psfa_act_acts[0].psfaa_dup2args.psfad_newfiledes = 5;
	ret = spawn(0, 0, 1);
	check("FILEPORT_DUP2: skipped as before, the spawn still execs", strstr(trace, "execve(/bin/true)") != NULL);

	if (failures) {
		printf("FAIL: %d check(s)\n", failures);
		return 1;
	}
	puts("PASS: posix_spawn honours SETSID and SETSIGDEF, closes an OPEN action's descriptor and refuses an unknown action");
	return 0;
}
C
"${CC:-cc}" -std=gnu11 -O1 -Wall -Wno-unused-function -Wno-unused-variable -Wno-unused-but-set-variable -I "$work" \
    "$work/harness.c" -o "$work/harness"
"$work/harness"
