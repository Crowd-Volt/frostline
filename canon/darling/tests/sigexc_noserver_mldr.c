/* D309: mldr's __darling_thread_rpc_socket() (extracted from elfcalls/threads.c into rpc_socket.inc by
 * run_sigexc_noserver_test.sh) is what the emulation asks for a thread's server socket. A thread a native library
 * created has none: the call must answer -1 (the RPC wrappers then report a broken pipe), not abort the process. */
#define _GNU_SOURCE
#include <stdlib.h>
#include <sys/syscall.h>
#include <unistd.h>

static __thread int t_server_socket = -1;
int __dserver_main_thread_socket_fd = 3;
#include "rpc_socket.inc"

/* __darling_thread_terminate() (terminate.inc): the server calls succeed, a close is only recorded, and a worker's
 * end jumps back to shim_worker_ends() */
#include <setjmp.h>
#include <signal.h>
#include <stdbool.h>
#include <stddef.h>
#include <pthread.h>
typedef void* dthread_t;
static __thread jmp_buf t_jmpbuf;
static __thread void* t_freeaddr;
static __thread size_t t_freesize;
static __thread dthread_t t_established;
static int dserver_rpc_explicit_checkout(int fd, int a, bool b) { return 0; }
static int dserver_rpc_checkout(int a, bool b) { return 0; }
static void dserver_rpc_explicit_kprintf(int fd, const char* m, size_t n) {}
static void dserver_rpc_kprintf(const char* m, size_t n) {}
static __thread int closed_fd = -1;
static void __mldr_close_rpc_socket(int fd) { closed_fd = fd; }
#include "terminate.inc"

/* a connected worker thread ends: its socket was closed, and it has no number left that a signal handler could use */
int shim_worker_ends(int fd)
{
	t_server_socket = fd;
	if (setjmp(t_jmpbuf) == 0)
		__darling_thread_terminate(NULL, 0, 0);
	return closed_fd == fd && t_server_socket == -1 && __darling_thread_rpc_socket() == -1;
}

/* the main thread ends as dispatch_main() ends it: it parks for good */
void shim_main_ends(void)
{
	__darling_thread_rpc_socket();
	__darling_thread_terminate(NULL, 0, 0);
}
int shim_main_socket(void) { return __dserver_main_thread_socket_fd; }

/* a thread that checked in: it has a socket, but its calls fail (the server is gone) */
void shim_connect_this_thread(int fd) { t_server_socket = fd; }
int __dserver_per_thread_socket(void) { return __darling_thread_rpc_socket(); }
