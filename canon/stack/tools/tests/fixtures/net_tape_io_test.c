/* lane net-replay r2: host driver for net_tape_io.c (canon/stack/tools/tests/test_net_tape_io.py builds and runs it).
 * usage: net_tape_io_test SOCKET UID PID MAX_REPLY TIMEOUT_MS < request  -> prints "rc=<name> len=<n>" then the reply. */
#include "net_tape_io.h"

#include <errno.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/socket.h>
#include <unistd.h>

_Static_assert(SOL_SOCKET == 1 && SO_PEERCRED == 17 && AF_UNIX == 1 && SOCK_STREAM == 1, "Linux socket constants");
_Static_assert(SOCK_CLOEXEC == 02000000 && MSG_NOSIGNAL == 0x4000 && POLLIN == 1 && POLLOUT == 4, "Linux flag constants");
_Static_assert(EINTR == 4 && EAGAIN == 11, "Linux errno values");

static int *errp(void) { return &errno; }
/* thin wrappers: the fl_io table's plain types, the host libc's own prototypes underneath */
static int w_connect(int fd, const void *a, unsigned l) { return connect(fd, (const struct sockaddr *)a, l); }
static int w_getsockopt(int fd, int lv, int o, void *v, unsigned *l) { return getsockopt(fd, lv, o, v, (socklen_t *)l); }
static long w_send(int fd, const void *b, unsigned long n, int f) { return send(fd, b, n, f); }
static long w_recv(int fd, void *b, unsigned long n, int f) { return recv(fd, b, n, f); }
static int w_poll(void *p, unsigned long n, int t) { return poll((struct pollfd *)p, (nfds_t)n, t); }

int main(int argc, char **argv) {
    if (argc != 6) { fprintf(stderr, "usage\n"); return 2; }
    static unsigned char req[1 << 24];
    size_t n = fread(req, 1, sizeof req, stdin);
    fl_io io = {
        .socket = socket,
        .connect = w_connect,
        .getsockopt = w_getsockopt,
        .send = w_send,
        .recv = w_recv,
        .poll = w_poll,
        .close = close,
        .err = errp,
    };
    uint8_t *reply = NULL; uint32_t len = 0;
    int rc = fl_broker_call(&io, argv[1], (uint32_t)strtoul(argv[2], NULL, 10), (int32_t)strtol(argv[3], NULL, 10), req,
                            (uint32_t)n, &reply, &len, (uint32_t)strtoul(argv[4], NULL, 10), atoi(argv[5]));
    printf("rc=%s len=%u\n", fl_err_name(rc), len);
    if (reply) fwrite(reply, 1, len, stdout);
    free(reply);
    return rc ? 1 : 0;
}
