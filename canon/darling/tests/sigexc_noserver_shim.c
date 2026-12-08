/* D309: the environment sigexc.c's handle_signal_without_server() needs, without <signal.h> (whose sa_sigaction macro
 * would rename the Linux struct's member). Layouts are the Linux kernel's. */
#define _GNU_SOURCE
#include <stdbool.h>
#include <stddef.h>
#include <sys/syscall.h>
#include <unistd.h>

struct linux_siginfo { int si_signo; int si_errno; int si_code; int pad[29]; };
typedef unsigned long long linux_sigset_t;
#if defined(__aarch64__)
/* the Linux arm64 frame (D311): uc_sigmask right after uc_stack, then the rest of the 128-byte sigset, then the
 * 16-aligned mcontext */
struct linux_ucontext { unsigned long uc_flags; void* uc_link; struct { void* sp; int flags; unsigned long size; } uc_stack;
	linux_sigset_t uc_sigmask; unsigned char __unused[128 - sizeof(linux_sigset_t)];
	unsigned char uc_mcontext[4384] __attribute__((aligned(16))); };
_Static_assert(offsetof(struct linux_ucontext, uc_sigmask) == 40, "Linux arm64 ucontext layout");
_Static_assert(offsetof(struct linux_ucontext, uc_mcontext) == 176, "Linux arm64 ucontext layout");
#else
struct linux_ucontext { unsigned long uc_flags; void* uc_link; struct { void* sp; int flags; unsigned long size; } uc_stack;
	unsigned char uc_mcontext[256]; linux_sigset_t uc_sigmask; };   /* x86_64 */
_Static_assert(offsetof(struct linux_ucontext, uc_sigmask) == 296, "Linux x86_64 ucontext layout");
#endif
typedef void linux_sig_handler(int, void*, void*);
struct linux_sigaction { linux_sig_handler* sa_sigaction; unsigned long sa_flags; void (*sa_restorer)(void); linux_sigset_t sa_mask; };
#define LINUX_SA_RESTORER 0x04000000
#define LINUX_SA_SIGINFO 0x00000004
#define LINUX_SIGILL 4
#define LINUX_SIGTRAP 5
#define LINUX_SIGBUS 7
#define LINUX_SIGFPE 8
#define LINUX_SIGSEGV 11
#define LINUX_SIGSYS 31
#include <stdarg.h>
/* the probe sets this in a child: every kill()/rt_sigqueueinfo() the code under test makes writes its signal here */
int shim_passon_fd = -1;
int shim_refuse_passon;   /* the kernel refuses the resend (EPERM), as it may for a stopped or exiting group */
static long shim_syscall(long n, ...)
{
	long a[6];
	va_list ap;
	va_start(ap, n);
	for (int i = 0; i < 6; i++)
		a[i] = va_arg(ap, long);   /* as syscall(2) itself reads them */
	va_end(ap);
	if ((n == SYS_kill || n == SYS_rt_sigqueueinfo) && shim_passon_fd >= 0) {
		char c = (char) a[1];
		ssize_t w = write(shim_passon_fd, &c, 1);
		(void) w;
	}
	if ((n == SYS_kill || n == SYS_rt_sigqueueinfo) && shim_refuse_passon)
		return -1;
	return syscall(n, a[0], a[1], a[2], a[3], a[4], a[5]);
}
#define LINUX_SYSCALL(n, ...) shim_syscall(n, __VA_ARGS__)
#define LINUX_SYSCALL0(n) syscall(n)
static void sig_restorer(void) {}
int __dserver_per_thread_socket(void);   /* sigexc_noserver_mldr.c: mldr's own __darling_thread_rpc_socket() */
#define __simple_fprintf(fd, ...) dprintf(fd, __VA_ARGS__)
#include <stdio.h>

#include "noserver.inc"

/* the probe's entry point; the shipped function stays static, so its own statics (the log counter) keep static storage */
void shim_handle_signal_without_server(int linux_signum, struct linux_siginfo* info, struct linux_ucontext* ctxt, int status)
{
	handle_signal_without_server(linux_signum, info, ctxt, status);
}
