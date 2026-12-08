/* D311: reads a real signal frame through the tree's struct linux_ucontext (linux_ucontext_view.c) and through glibc's
 * ucontext_t, and checks they agree: the mask a handler returns to, the mcontext's address, pc, sp and, on arm64, x0-x30
 * and fault_address. Before D311 the tree's struct kept the x86 member order on arm64 (uc_mcontext before uc_sigmask,
 * fault_address last), so on arm64 every one of these reads the wrong bytes. */
#define _GNU_SOURCE
#include <setjmp.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <ucontext.h>

struct frame_view
{
	const void* sigmask_addr;
	const void* mcontext_addr;
	unsigned long long sigmask, pc, sp, fault_address, x[31];
};
void tree_frame_view(const void* ctx, struct frame_view* v);

static struct frame_view tree, libc;
static volatile sig_atomic_t seen;
static sigjmp_buf back;
static int failures;

static void glibc_view(const ucontext_t* uc, struct frame_view* v)
{
	memset(v, 0, sizeof(*v));
	v->sigmask_addr = &uc->uc_sigmask;
	v->mcontext_addr = &uc->uc_mcontext;
	memcpy(&v->sigmask, &uc->uc_sigmask, sizeof(v->sigmask));
#if defined(__aarch64__)
	v->pc = uc->uc_mcontext.pc;
	v->sp = uc->uc_mcontext.sp;
	v->fault_address = uc->uc_mcontext.fault_address;
	for (int i = 0; i < 31; i++)
		v->x[i] = uc->uc_mcontext.regs[i];
#elif defined(__x86_64__)
	v->pc = uc->uc_mcontext.gregs[REG_RIP];
	v->sp = uc->uc_mcontext.gregs[REG_RSP];
#endif
}

static void handler(int sig, siginfo_t* info, void* ctx)
{
	memset(&tree, 0, sizeof(tree));
	tree_frame_view(ctx, &tree);
	glibc_view(ctx, &libc);
	seen = sig;
	if (sig == SIGSEGV)
	{
		libc.fault_address = (uintptr_t) info->si_addr;
		siglongjmp(back, 1);
	}
}

static void same(const char* what, unsigned long long got, unsigned long long want)
{
	if (got != want)
	{
		printf("FAIL %s: tree struct reads 0x%llx, the kernel frame holds 0x%llx\n", what, got, want);
		failures++;
	}
}

static void compare(const char* when)
{
	char what[64];
	snprintf(what, sizeof(what), "%s uc_sigmask address", when);
	same(what, (uintptr_t) tree.sigmask_addr, (uintptr_t) libc.sigmask_addr);
	snprintf(what, sizeof(what), "%s uc_mcontext address", when);
	same(what, (uintptr_t) tree.mcontext_addr, (uintptr_t) libc.mcontext_addr);
	snprintf(what, sizeof(what), "%s uc_sigmask", when);
	same(what, tree.sigmask, libc.sigmask);
	snprintf(what, sizeof(what), "%s pc", when);
	same(what, tree.pc, libc.pc);
	snprintf(what, sizeof(what), "%s sp", when);
	same(what, tree.sp, libc.sp);
#if defined(__aarch64__)
	for (int i = 0; i < 31; i++)
	{
		snprintf(what, sizeof(what), "%s x%d", when, i);
		same(what, tree.x[i], libc.x[i]);
	}
#endif
}

int main(void)
{
	struct sigaction sa;
	memset(&sa, 0, sizeof(sa));
	sa.sa_sigaction = handler;
	sa.sa_flags = SA_SIGINFO;
	sigemptyset(&sa.sa_mask);
	if (sigaction(SIGUSR1, &sa, NULL) != 0 || sigaction(SIGSEGV, &sa, NULL) != 0)
		return perror("sigaction"), 2;

	/* the mask the handler returns to: what this thread blocked before the signal */
	sigset_t blocked;
	sigemptyset(&blocked);
	sigaddset(&blocked, SIGUSR2);
	sigaddset(&blocked, SIGWINCH);
	sigaddset(&blocked, SIGRTMIN + 3);
	pthread_sigmask(SIG_SETMASK, &blocked, NULL);
	unsigned long long want_mask = (1ull << (SIGUSR2 - 1)) | (1ull << (SIGWINCH - 1)) | (1ull << (SIGRTMIN + 3 - 1));

	raise(SIGUSR1);
	if (seen != SIGUSR1)
		return puts("FAIL: SIGUSR1 handler did not run"), 1;
	compare("SIGUSR1");
	same("SIGUSR1 uc_sigmask is the blocked set", tree.sigmask, want_mask);

	volatile int* bad = (volatile int*) (uintptr_t) 0x1230;
	if (sigsetjmp(back, 1) == 0)
		*bad = 1;
	if (seen != SIGSEGV)
		return puts("FAIL: SIGSEGV handler did not run"), 1;
	compare("SIGSEGV");
#if defined(__aarch64__)
	same("SIGSEGV fault_address", tree.fault_address, libc.fault_address);
#endif

	if (failures)
		return printf("FAIL linux_ucontext: %d field(s) disagree with the kernel frame\n", failures), 1;
#if defined(__aarch64__)
	puts("PASS linux_ucontext aarch64: mask, mcontext, pc, sp, x0-x30, fault_address");
#else
	puts("PASS linux_ucontext x86_64: mask, mcontext, pc, sp");
#endif
	return 0;
}
