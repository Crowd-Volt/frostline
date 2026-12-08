/* D311: the tree's own struct linux_ucontext (conversion/signal/sigaction.h) read from a real kernel signal frame.
 * run_linux_ucontext_test.sh builds this unit against the tree's include directory, with a Darwin sigset_t standing in
 * for its <sys/signal.h>; linux_ucontext_probe.c compares what it reads with glibc's ucontext_t. */
#include <darling/emulation/conversion/signal/sigaction.h>

struct frame_view
{
	const void* sigmask_addr;
	const void* mcontext_addr;
	unsigned long long sigmask, pc, sp, fault_address, x[31];
};

void tree_frame_view(const void* ctx, struct frame_view* v)
{
	const struct linux_ucontext* lc = ctx;
	v->sigmask_addr = &lc->uc_sigmask;
	v->mcontext_addr = &lc->uc_mcontext;
	v->sigmask = lc->uc_sigmask;
#if defined(__aarch64__) || defined(__arm64__)
	v->pc = lc->uc_mcontext.gregs.pc;
	v->sp = lc->uc_mcontext.gregs.sp;
	v->fault_address = lc->uc_mcontext.gregs.fault_address;
	for (int i = 0; i < 31; i++)
		v->x[i] = lc->uc_mcontext.gregs.regs[i];
#elif defined(__x86_64__)
	v->pc = lc->uc_mcontext.gregs.rip;
	v->sp = lc->uc_mcontext.gregs.rsp;
#endif
}
