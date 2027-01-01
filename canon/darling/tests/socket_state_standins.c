/* D389: what libsystem_kernel's sostate.c gives read(), write(), dup2() and libkqueue, for the host probes that build those files
 * alone. No socket has an EVFILT_SOCK knote here and none holds an error, so every answer is "nothing": what the probes check is
 * what the files do for everything else. (EVFILT_SOCK itself and the held errors: connect_in_progress.c, in the guest.) */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include <errno.h>
#include <poll.h>
#include <time.h>

struct socket_state_4libkqueue;

volatile int socket_errors_held, socket_errors_taking, socket_entries_used, socket_watchers;

long socket_error_read(int fd, long ret, int peek, int eof) { (void)fd, (void)peek, (void)eof; return ret; }
long socket_error_send(int fd, long ret) { (void)fd; return ret; }
void socket_errors_close(int fd) { (void)fd; }
unsigned long long socket_errors_cookie(int fd) { (void)fd; return 0; }
void socket_errors_forget(unsigned long long cookie) { (void)cookie; }
int _socket_state_4libkqueue(int fd, struct socket_state_4libkqueue *state) { (void)fd, (void)state; return -ENOTSOCK; }
int _socket_error_4libkqueue(int fd, int linux_error) { (void)fd, (void)linux_error; return 0; }
void _socket_watch_4libkqueue(int fd, int delta) { (void)fd, (void)delta; }

/* D390: what libkqueue opens for itself is noted for a fork child, and no host probe forks beside a kqueue (fork_kqueue.c does, in
 * the guest) */
int _own_4libkqueue(int fd) { return fd; }
int _owned_4libkqueue(int fd) { (void)fd; return 1; }
void _close_owned_4libkqueue(void) {}
/* D392: the size of its table of kqueues */
unsigned int _fd_limit_4libkqueue(void) { return 65536; }
/* D477: sub-millisecond wait via ppoll */
int _wait_readable_4libkqueue(int epfd, const struct timespec *timeout) {
    struct pollfd pfd = { .fd = epfd, .events = POLLIN };
    int r = ppoll(&pfd, 1, timeout, 0);
    return r < 0 ? -errno : r;
}
/* D386: the emulation's side of signal watches. No host probe but run_libkqueue_signal_enable_test.sh, which has its own, watches one */
__attribute__((weak)) void (*__fl_signal_note)(int linux_signum);
__attribute__((weak)) void *sig_handlers[32];
__attribute__((weak)) void __fl_signal_watched(int linux_signum) { (void)linux_signum; }
__attribute__((weak)) int signum_bsd_to_linux(int signum) { return signum; }
