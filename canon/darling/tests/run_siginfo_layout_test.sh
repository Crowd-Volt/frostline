#!/usr/bin/env bash
# D324: a Darwin SA_SIGINFO handler gets the siginfo fields of the layout the signal has. The Linux siginfo is a union
# chosen by the signal and si_code; handler_linux_to_bsd copied si_pid/si_uid/si_addr/si_value whatever the layout
# (a fault's si_pid held the address bits) and always set si_status to 0 (a SIGCHLD handler never saw the exit status).
# The tree's conversion/signal/sigaction.c is compiled against its own headers (view.c) and fed siginfos the host
# kernel really delivered (probe.c): a child that exits 3, a child killed by SIGUSR1, a SIGSEGV at a chosen address,
# kill() and sigqueue() of SIGUSR1. signum_linux_to_bsd() is a small table of the signals used.
set -euo pipefail
darling=$(realpath "${1:?usage: run_siginfo_layout_test.sh DARLING_TREE}")
emu=$darling/src/external/xnu/darling/src/libsystem_kernel/emulation
tmp=$(mktemp -d)
trap 'rm -r -- "$tmp"' EXIT
ulimit -c 0
case "$(uname -m)" in
    x86_64) arch=() ;;
    aarch64) arch=(-D__arm64__) ;;
    *) echo "siginfo probe needs a 64-bit x86 or ARM host" >&2; exit 2 ;;
esac
mkdir -p "$tmp/darling" "$tmp/sys"
ln -s "$emu/include" "$tmp/darling/emulation"
# The header's bsd_* structs use Darwin's sigset_t from <sys/signal.h>; sigaction.c names SIG_IGN.
printf 'typedef unsigned int sigset_t;\n#define SIG_IGN ((void *)1)\n' > "$tmp/sys/signal.h"
cat > "$tmp/view.c" <<'VIEW'
#include <darling/emulation/conversion/signal/sigaction.h>
#include <darling/emulation/xnu_syscall/bsd/impl/signal/sigaction.h>

void handler_linux_to_bsd(int linux_signum, struct linux_siginfo* info, void* ctxt);

bsd_sig_handler* sig_handlers[32];
int sig_flags[32];
int errno_linux_to_bsd(int err) { return err; }
void sigset_linux_to_bsd(const linux_sigset_t* linux, sigset_t* bsd) { *bsd = (sigset_t) *linux; }
unsigned long long tpidrro_emulation_mask_from_linux(unsigned long long set) { return set; }
int signum_linux_to_bsd(int signum)
{
    switch (signum) {
        case 10: return 30;   /* SIGUSR1 */
        case 11: return 11;   /* SIGSEGV */
        case 17: return 20;   /* SIGCHLD */
        case 29: return 23;   /* SIGIO */
        default: return signum;
    }
}

struct seen { int signo, code, status; unsigned int pid, uid; void *addr, *value; long band; };
static struct seen *seen;
static void capture(int sig, struct bsd_siginfo* info, void* uc)
{
    seen->signo = info->si_signo;
    seen->code = info->si_code;
    seen->status = info->si_status;
    seen->pid = info->si_pid;
    seen->uid = info->si_uid;
    seen->addr = info->si_addr;
    seen->value = info->si_val_ptr;
    seen->band = info->si_band;
}

void view(int linux_signum, void* linux_info, struct seen* out)
{
    seen = out;
    sig_handlers[linux_signum] = capture;
    handler_linux_to_bsd(linux_signum, (struct linux_siginfo*) linux_info, 0);
}
VIEW
cat > "$tmp/probe.c" <<'PROBE'
#define _GNU_SOURCE
#include <setjmp.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>

struct seen { int signo, code, status; unsigned int pid, uid; void *addr, *value; long band; };
void view(int linux_signum, void* linux_info, struct seen* out);

static siginfo_t got;
static volatile sig_atomic_t have;
static sigjmp_buf back;
static void keep(int sig, siginfo_t* info, void* uc) { got = *info; have = 1; }
static void keep_fault(int sig, siginfo_t* info, void* uc) { got = *info; have = 1; siglongjmp(back, 1); }

static void on(int sig, void (*fn)(int, siginfo_t*, void*))
{
    struct sigaction sa;
    memset(&sa, 0, sizeof(sa));
    sa.sa_sigaction = fn;
    sa.sa_flags = SA_SIGINFO;
    sigaction(sig, &sa, NULL);
}

/* Waits for a SIGCHLD from a child that exits with `status`, or is killed by `kill_sig` when it is non-zero. */
static void child_siginfo(int status, int kill_sig)
{
    sigset_t block, old;
    sigemptyset(&block);
    sigaddset(&block, SIGCHLD);
    sigaddset(&block, SIGUSR1);
    sigprocmask(SIG_BLOCK, &block, &old);
    have = 0;
    pid_t pid = fork();
    if (pid == 0) {
        alarm(10);   /* never outlives the test */
        if (kill_sig) {
            /* the parent's kill may already be pending: it acts once the default action is back and it is unblocked */
            signal(kill_sig, SIG_DFL);
            sigprocmask(SIG_SETMASK, &old, NULL);
            for (;;)
                pause();
        }
        _exit(status);
    }
    if (kill_sig)
        kill(pid, kill_sig);
    while (!have)
        sigsuspend(&old);
    sigprocmask(SIG_SETMASK, &old, NULL);
    waitpid(pid, NULL, 0);
}

static int failures;
static const char *current;
#define CHECK(c) do { if (!(c)) { printf("FAIL %s: %s\n", current, #c); failures++; } } while (0)

int main(void)
{
    struct seen s;
    sigset_t used;
    alarm(10);
    /* a caller may hand down a blocked SIGCHLD or SIGUSR1 */
    sigemptyset(&used);
    sigaddset(&used, SIGCHLD);
    sigaddset(&used, SIGUSR1);
    sigprocmask(SIG_UNBLOCK, &used, NULL);
    on(SIGCHLD, keep);
    on(SIGUSR1, keep);
    on(SIGSEGV, keep_fault);

    current = "SIGCHLD, CLD_EXITED status 3";
    child_siginfo(3, 0);
    CHECK(got.si_code == CLD_EXITED && got.si_status == 3);
    memset(&s, 0x55, sizeof(s));
    view(SIGCHLD, &got, &s);
    CHECK(s.signo == 20 && s.code == CLD_EXITED);
    CHECK(s.status == 3);
    CHECK(s.pid == (unsigned int) got.si_pid && s.uid == (unsigned int) getuid());
    CHECK(s.addr == NULL && s.value == NULL);

    current = "SIGCHLD, CLD_KILLED by SIGUSR1";
    child_siginfo(0, SIGUSR1);
    CHECK(got.si_code == CLD_KILLED && got.si_status == SIGUSR1);
    view(SIGCHLD, &got, &s);
    CHECK(s.status == 30);   /* Darwin's SIGUSR1 */

    current = "SIGSEGV at 0x5eed0000";
    have = 0;
    if (sigsetjmp(back, 1) == 0)
        *(volatile int *) (uintptr_t) 0x5eed0000 = 1;
    CHECK(have && got.si_signo == SIGSEGV && got.si_code > 0);
    memset(&s, 0x55, sizeof(s));
    view(SIGSEGV, &got, &s);
    CHECK(s.addr == (void *) (uintptr_t) 0x5eed0000);
    CHECK(s.pid == 0 && s.uid == 0);
    CHECK(s.status == 0 && s.value == NULL);

    current = "kill() of SIGUSR1";
    have = 0;
    kill(getpid(), SIGUSR1);
    CHECK(have && got.si_code == SI_USER);
    view(SIGUSR1, &got, &s);
    CHECK(s.pid == (unsigned int) getpid() && s.uid == (unsigned int) getuid());
    CHECK(s.status == 30 && s.value == NULL);

    current = "sigqueue() of SIGUSR1";
    have = 0;
    sigqueue(getpid(), SIGUSR1, (union sigval) { .sival_ptr = (void *) 0x1234 });
    CHECK(have && got.si_code == SI_QUEUE);
    view(SIGUSR1, &got, &s);
    CHECK(s.pid == (unsigned int) getpid() && s.value == (void *) 0x1234);

    printf(failures ? "FAILED\n" : "PASS a Darwin handler gets the siginfo fields of each signal's layout\n");
    return failures != 0;
}
PROBE
${CC:-cc} -std=gnu11 -Ulinux -O1 -Wall -Wno-unused-parameter "${arch[@]}" -I"$tmp" -c -o "$tmp/view.o" "$tmp/view.c"
${CC:-cc} -std=gnu11 -Ulinux -O1 -Wall -Wextra -Werror -Wno-unused-parameter "${arch[@]}" -I"$tmp" -c -o "$tmp/sigaction.o" "$emu/src/conversion/signal/sigaction.c"
${CC:-cc} -std=gnu11 -O1 -Wall -Wextra -Werror -Wno-unused-parameter -o "$tmp/probe" "$tmp/probe.c" "$tmp/view.o" "$tmp/sigaction.o"
"$tmp/probe"
