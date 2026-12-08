/* D309: a signal on a thread without a darlingserver connection. The tree's handle_signal_without_server() (extracted
 * into noserver.inc by run_sigexc_noserver_test.sh) runs as the handler of every thread but the "connected" one, which
 * counts what it takes; mldr's __darling_thread_rpc_socket() (rpc_socket.inc) tells it whether this thread ever had a
 * connection. Checks:
 *  - a thread a native library created asks for its server socket and gets -1, not an abort;
 *  - kill(), tgkill() and sigqueue() aimed at a serverless thread reach the connected thread (sigqueue with its value),
 *    and the serverless thread keeps the signal blocked afterwards;
 *  - a fault of a serverless thread ends the process with that fault (not SIGABRT) and never reaches another thread;
 *  - a signal on the main thread with no connection gets its default action;
 *  - a resend the kernel refuses leaves the thread's mask as it was (here: SIGWINCH, whose default is to ignore it);
 *  - once the server is gone (a thread that has a socket fails to enter), a signal no thread can take gets its default
 *    action instead of being passed on and left pending for good;
 *  - a worker that ends forgets its socket number (a signal on it while it exits is passed on);
 *  - a main thread that ends (dispatch_main) parks with every signal blocked and forgets the main socket number, so a
 *    signal sent to the process goes to a thread that can still take it. */
#define _GNU_SOURCE
#include <errno.h>
#include <pthread.h>
#include <signal.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <ucontext.h>
#include <unistd.h>

struct linux_siginfo;
struct linux_ucontext;
void shim_handle_signal_without_server(int linux_signum, struct linux_siginfo* info, struct linux_ucontext* ctxt, int status);
void shim_connect_this_thread(int fd);
int __dserver_per_thread_socket(void);
extern int shim_passon_fd, shim_refuse_passon;
int shim_worker_ends(int fd);
void shim_main_ends(void);
int shim_main_socket(void);

static int failures;
#define CHECK(c, ...) do { if (!(c)) { printf("FAIL line %d: %s: ", __LINE__, #c); printf(__VA_ARGS__); printf("\n"); failures++; } } while (0)

static volatile pid_t connected_tid;
static volatile int taken, taken_value;
static int report_fd = -1;   /* in a child: the connected thread writes each signal it takes here */

static void handler(int sig, siginfo_t* info, void* ctx)
{
	if (syscall(SYS_gettid) == connected_tid) {
		taken++;
		taken_value = info->si_code == SI_QUEUE ? info->si_value.sival_int : 0;
		if (report_fd >= 0) {
			char c = sig;
			ssize_t w = write(report_fd, &c, 1);
			(void) w;
		}
		return;
	}
	shim_handle_signal_without_server(sig, (struct linux_siginfo*) info, (struct linux_ucontext*) ctx, -EPIPE);
}

static void install(int sig)
{
	struct sigaction sa;
	memset(&sa, 0, sizeof(sa));
	sa.sa_sigaction = handler;
	sa.sa_flags = SA_SIGINFO;
	sigaction(sig, &sa, NULL);
}

enum how { KILL, TGKILL, SIGQUEUE };

static volatile pid_t worker_tid;
static volatile int worker_blocked, worker_done;
static volatile enum how worker_how;

static void* worker(void* arg)
{
	sigset_t usr1;
	sigemptyset(&usr1);
	sigaddset(&usr1, SIGUSR1);
	pthread_sigmask(SIG_UNBLOCK, &usr1, NULL);   // the main thread's mask, inherited, blocks it
	worker_tid = syscall(SYS_gettid);
	while (!worker_done)
		usleep(1000);
	sigset_t now;
	pthread_sigmask(SIG_BLOCK, NULL, &now);
	worker_blocked = sigismember(&now, SIGUSR1);
	return NULL;
}

/* SIGUSR1 is blocked on the connected (main) thread, so the kernel hands it to the worker; once the worker has passed
 * it on, the main thread unblocks it and must take it. */
static void check_requeue(enum how how, const char* what)
{
	sigset_t usr1;
	sigemptyset(&usr1);
	sigaddset(&usr1, SIGUSR1);
	pthread_sigmask(SIG_BLOCK, &usr1, NULL);
	taken = taken_value = 0;
	worker_tid = 0;
	worker_done = worker_blocked = 0;
	pthread_t t;
	pthread_create(&t, NULL, worker, NULL);
	while (!worker_tid)
		usleep(1000);
	if (how == KILL)
		kill(getpid(), SIGUSR1);
	else if (how == TGKILL)
		syscall(SYS_tgkill, getpid(), worker_tid, SIGUSR1);
	else
		sigqueue(getpid(), SIGUSR1, (union sigval){ .sival_int = 42 });
	usleep(200000);   // the worker takes it and sends it on; it stays pending for the process
	sigset_t pending;
	sigpending(&pending);
	CHECK(sigismember(&pending, SIGUSR1), "%s: pending for the process after the worker passed it on", what);
	pthread_sigmask(SIG_UNBLOCK, &usr1, NULL);
	CHECK(taken == 1, "%s: the connected thread took it %d times", what, taken);
	if (how == SIGQUEUE)
		CHECK(taken_value == 42, "%s: value %d", what, taken_value);
	worker_done = 1;
	pthread_join(t, NULL);
	CHECK(worker_blocked, "%s: the worker keeps the signal blocked", what);
}

static void* faulting_worker(void* arg)
{
	*(volatile int*) arg = 1;   // NULL
	return NULL;
}

/* runs `body` in a child and returns the signal that ended it (0 if it exited); `reported` counts the signals the
 * child's connected thread took plus those the code under test passed on (kill, rt_sigqueueinfo) */
static int child_signal(void (*body)(void), int* reported)
{
	int fds[2];
	if (pipe(fds) != 0)
		return perror("pipe"), -1;
	pid_t pid = fork();
	if (pid == 0) {
		close(fds[0]);
		report_fd = shim_passon_fd = fds[1];
		alarm(10);
		body();
		_exit(0);
	}
	close(fds[1]);
	int status;
	waitpid(pid, &status, 0);
	char buf[64];
	ssize_t n = read(fds[0], buf, sizeof(buf));
	close(fds[0]);
	if (reported)
		*reported = n > 0 ? (int) n : 0;
	return WIFSIGNALED(status) ? WTERMSIG(status) : 0;
}

static volatile int host_socket = 99;

static void* host_thread(void* arg)
{
	host_socket = __dserver_per_thread_socket();
	return NULL;
}

static void rpc_socket_on_host_thread(void)
{
	pthread_t t;
	pthread_create(&t, NULL, host_thread, NULL);
	pthread_join(t, NULL);
	_exit(host_socket == -1 ? 0 : 1);
}

/* the main thread counts as connected: a worker's fault must not be passed on (to it or to anyone) */
static void fault_on_worker(void)
{
	connected_tid = syscall(SYS_gettid);
	install(SIGSEGV);
	pthread_t t;
	pthread_create(&t, NULL, faulting_worker, NULL);
	pthread_join(t, NULL);
}

static void term_on_main(void)
{
	connected_tid = 0;
	install(SIGTERM);
	kill(getpid(), SIGTERM);
	sleep(5);
}

static void* gone_worker(void* arg)
{
	shim_connect_this_thread(5);   /* it checked in; its enter now fails */
	sigset_t term;
	sigemptyset(&term);
	sigaddset(&term, SIGTERM);
	pthread_sigmask(SIG_UNBLOCK, &term, NULL);
	worker_tid = syscall(SYS_gettid);
	for (;;)
		pause();
	return NULL;
}

static void* winch_worker(void* arg)
{
	sigset_t winch;
	sigemptyset(&winch);
	sigaddset(&winch, SIGWINCH);
	pthread_sigmask(SIG_UNBLOCK, &winch, NULL);
	worker_tid = syscall(SYS_gettid);
	while (!worker_done)
		usleep(1000);
	sigset_t now;
	pthread_sigmask(SIG_BLOCK, NULL, &now);
	worker_blocked = sigismember(&now, SIGWINCH);
	return NULL;
}

static void refused_resend(void)
{
	connected_tid = 0;
	shim_refuse_passon = 1;
	install(SIGWINCH);
	sigset_t winch;
	sigemptyset(&winch);
	sigaddset(&winch, SIGWINCH);
	pthread_sigmask(SIG_BLOCK, &winch, NULL);
	worker_tid = 0;
	worker_done = worker_blocked = 0;
	pthread_t t;
	pthread_create(&t, NULL, winch_worker, NULL);
	while (!worker_tid)
		usleep(1000);
	syscall(SYS_tgkill, getpid(), worker_tid, SIGWINCH);
	usleep(200000);
	worker_done = 1;
	pthread_join(t, NULL);
	_exit(worker_blocked ? 1 : 0);
}

/* the server is gone; the main thread blocks SIGTERM (as one parked in dispatch_main would), so only the worker can be
 * handed it */
static void term_after_server_gone(void)
{
	connected_tid = 0;
	install(SIGTERM);
	sigset_t term;
	sigemptyset(&term);
	sigaddset(&term, SIGTERM);
	pthread_sigmask(SIG_BLOCK, &term, NULL);
	worker_tid = 0;
	pthread_t t;
	pthread_create(&t, NULL, gone_worker, NULL);
	while (!worker_tid)
		usleep(1000);
	kill(getpid(), SIGTERM);
	sleep(3);
}

static volatile int worker_end_ok;

static void* ending_worker(void* arg)
{
	worker_end_ok = shim_worker_ends(41);
	return NULL;
}

static volatile pid_t usr2_tid;
static volatile int main_created;   /* pthread_create blocks every signal for a moment: poll the mask only after it */

static void usr2(int sig)
{
	usr2_tid = syscall(SYS_gettid);
}

static unsigned long long blocked_of(pid_t tid)
{
	char path[64], line[256];
	unsigned long long blk = 0;
	snprintf(path, sizeof(path), "/proc/self/task/%d/status", (int) tid);
	FILE* f = fopen(path, "r");
	while (f && fgets(line, sizeof(line), f))
		if (sscanf(line, "SigBlk: %llx", &blk) == 1)
			break;
	if (f)
		fclose(f);
	return blk;
}

/* exit code bits: 1 the parked main thread does not block SIGTERM, 2 the main socket number is kept,
 * 4 a SIGUSR2 sent to the process did not reach this thread */
static void* park_watcher(void* arg)
{
	unsigned long long blk = 0;
	while (!main_created)
		usleep(1000);
	for (int i = 0; i < 200 && !((blk = blocked_of(getpid())) & (1ULL << (SIGUSR2 - 1))); i++)
		usleep(10000);
	int code = 0;
	if (!(blk & (1ULL << (SIGTERM - 1))))
		code |= 1;
	if (shim_main_socket() != -1)
		code |= 2;
	kill(getpid(), SIGUSR2);
	for (int i = 0; i < 200 && !usr2_tid; i++)
		usleep(10000);
	if (usr2_tid != syscall(SYS_gettid))
		code |= 4;
	_exit(code);
}

static void main_parks(void)
{
	alarm(10);
	signal(SIGUSR2, usr2);
	pthread_t t;
	pthread_create(&t, NULL, park_watcher, NULL);
	main_created = 1;
	shim_main_ends();
	_exit(99);
}

int main(void)
{
	int sig = child_signal(rpc_socket_on_host_thread, NULL);
	CHECK(sig == 0, "a native thread asking for its server socket ended the process with signal %d", sig);
	if (sig != 0) {
		printf("FAILED\n");
		return 1;
	}

	connected_tid = syscall(SYS_gettid);
	install(SIGUSR1);
	check_requeue(KILL, "kill");
	check_requeue(TGKILL, "tgkill to the worker");
	check_requeue(SIGQUEUE, "sigqueue");

	int reported = 0;
	sig = child_signal(fault_on_worker, &reported);
	CHECK(sig == SIGSEGV, "a worker's fault ended the process with signal %d", sig);
	CHECK(reported == 0, "a worker's fault was passed on or reached the connected thread %d times", reported);
	sig = child_signal(term_on_main, NULL);
	CHECK(sig == SIGTERM, "SIGTERM on the main thread ended the process with signal %d", sig);
	int code = 0;
	{
		pid_t pid = fork();
		if (pid == 0)
			refused_resend();
		int status;
		waitpid(pid, &status, 0);
		code = WIFEXITED(status) ? WEXITSTATUS(status) : 100 + WTERMSIG(status);
	}
	CHECK(code == 0, "after a refused resend the worker's SIGWINCH mask (1 = still blocked, 100+ = killed): %d", code);
	sig = child_signal(term_after_server_gone, NULL);
	CHECK(sig == SIGTERM, "SIGTERM after the server is gone ended the process with signal %d", sig);

	pthread_t ender;
	pthread_create(&ender, NULL, ending_worker, NULL);
	pthread_join(ender, NULL);
	CHECK(worker_end_ok, "a worker that ended kept its socket number or did not close it");
	{
		pid_t pid = fork();
		if (pid == 0)
			main_parks();
		int status;
		waitpid(pid, &status, 0);
		code = WIFEXITED(status) ? WEXITSTATUS(status) : 100 + WTERMSIG(status);
	}
	CHECK(code == 0, "the parked main thread (1 = SIGTERM not blocked, 2 = socket number kept, 4 = signal not passed on, 100+ = killed): %d", code);

	printf(failures ? "FAILED\n" : "PASSED\n");
	return failures != 0;
}
