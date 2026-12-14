/* D366 guest probe: a Mach-port kqchan read survives the death of the client it reads for.
 * Each round forks a child. The child queues a message with a large out-of-line region on its own receive port, opens a
 * kqchan on the port, hands a copy of the kqchan socket to the probe, starts a thread that only waits (a Linux ppoll) and
 * sends a read naming that thread. The server maps the region it copies out through another thread of the child, which it
 * asks by a signal. The child's handler for that signal arms a timer that ends the child (SIGKILL) and then answers the
 * request as usual. The rounds sweep the timer from 1 us to 376 us, across the ~0.2 ms the server waits for that answer,
 * so most children die while the server waits as the named thread. The read must still be answered on the socket the
 * probe holds (it was left waiting for good: the death took the wait off its queue without a wake-up), and darlingserver
 * must answer a plain Mach call after each round. A live client's read must still deliver its message. Prints one ROW per
 * round and a VERDICT line; exits 0 when every round holds. */
#include <dlfcn.h>
#include <errno.h>
#include <mach/mach.h>
#include <pthread.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <sys/wait.h>
#include <unistd.h>

enum { MSG_NOTIFICATION = 1, MSG_READ = 3, ROUNDS = 16, REGION = 32 << 20 };
struct call_header { uint32_t number; int32_t pid; int32_t tid; };
struct read_call { struct call_header header; uint64_t default_buffer; uint64_t default_buffer_size; };
struct ool_message {
    mach_msg_header_t header;
    mach_msg_body_t body;
    mach_msg_ool_descriptor_t region;
};
typedef int (*open_fn)(uint32_t port, void *buffer, uint64_t buffer_size, uint64_t filter_flags, int *socket);

static int failures;
static int cases;
static open_fn open_channel;

static int server_alive(void)
{
    /* port rights live in darlingserver's IPC space: this round trip needs the server */
    mach_port_t port = MACH_PORT_NULL;
    if (mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_RECEIVE, &port) != KERN_SUCCESS) {
        return 0;
    }
    mach_port_type_t type = 0;
    kern_return_t kr = mach_port_type(mach_task_self(), port, &type);
    return mach_port_mod_refs(mach_task_self(), port, MACH_PORT_RIGHT_RECEIVE, -1) == KERN_SUCCESS && kr == KERN_SUCCESS;
}

static void row(const char *name, int ok, const char *detail)
{
    int alive = server_alive();
    ok = ok && alive;
    cases++;
    failures += !ok;
    printf("ROW %s %s server=%s %s\n", name, detail, alive ? "alive" : "gone", ok ? "ok" : "FAIL");
    fflush(stdout);
}

/* The next reply with this number on the channel (notifications are skipped); its code, or INT32_MIN when none came. */
static int32_t reply_code(int sock, uint32_t want)
{
    unsigned char in[256];
    for (int i = 0; i < 8; i++) {
        ssize_t n = recv(sock, in, sizeof(in), 0);
        if (n < 8) {
            return INT32_MIN;
        }
        uint32_t number;
        int32_t code;
        memcpy(&number, in, 4);
        memcpy(&code, in + 4, 4);
        if (number == want) {
            return code;
        }
    }
    return INT32_MIN;
}

/* A port holding one message with a REGION-byte out-of-line region, and a kqchan on it; 0 on success. */
static int channel_with_region(mach_port_t *port_out, int *sock_out)
{
    static char *region;
    if (!region) {
        region = mmap(NULL, REGION, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
        if (region == MAP_FAILED) {
            return -1;
        }
        memset(region, 0x5a, REGION);
    }
    mach_port_t port = MACH_PORT_NULL;
    if (mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_RECEIVE, &port) != KERN_SUCCESS) {
        return -2;
    }
    struct ool_message message;
    memset(&message, 0, sizeof(message));
    message.header.msgh_bits = MACH_MSGH_BITS(MACH_MSG_TYPE_MAKE_SEND, 0) | MACH_MSGH_BITS_COMPLEX;
    message.header.msgh_size = sizeof(message);
    message.header.msgh_remote_port = port;
    message.header.msgh_id = 0xd366;
    message.body.msgh_descriptor_count = 1;
    message.region.address = region;
    message.region.size = REGION;
    message.region.deallocate = FALSE;
    message.region.copy = MACH_MSG_VIRTUAL_COPY;
    message.region.type = MACH_MSG_OOL_DESCRIPTOR;
    if (mach_msg(&message.header, MACH_SEND_MSG, sizeof(message), 0, MACH_PORT_NULL, MACH_MSG_TIMEOUT_NONE,
                 MACH_PORT_NULL) != KERN_SUCCESS) {
        return -3;
    }
    int sock = -1;
    if (open_channel(port, NULL, 0, MACH_RCV_MSG, &sock) != 0 || sock < 0) {
        return -4;
    }
    struct timeval timeout = {5, 0};
    setsockopt(sock, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout));
    unsigned char notification[64];
    ssize_t got = recv(sock, notification, sizeof(notification), 0);
    if (got < 4 || notification[0] != MSG_NOTIFICATION) {
        return -5;
    }
    *port_out = port;
    *sock_out = sock;
    return 0;
}

/* Linux arm64 system call, made directly (number in x8, svc #0): Darling's own calls never handle it */
static long linux_call(long nr, long a0, long a1, long a2, long a3, long a4)
{
    register long x8 __asm__("x8") = nr;
    register long x0 __asm__("x0") = a0;
    register long x1 __asm__("x1") = a1;
    register long x2 __asm__("x2") = a2;
    register long x3 __asm__("x3") = a3;
    register long x4 __asm__("x4") = a4;
    __asm__ volatile("svc #0" : "+r"(x0) : "r"(x8), "r"(x1), "r"(x2), "r"(x3), "r"(x4) : "memory", "cc");
    return x0;
}
#define L_PPOLL 73

#define L_KILL 129
#define L_GETPID 172
#define L_RT_SIGACTION 134
#define L_S2C_SIGNAL 35   /* the signal the server sends to ask a thread for work (Linux SIGRTMIN + 1) */

#define L_SOCKETPAIR 199
#define L_SENDMSG 211
#define L_RECVMSG 212
#define L_RECVFROM 207
#define L_CLOSE 57

/* Linux's own msghdr and cmsghdr (LP64), not Darwin's */
struct l_iovec { void *base; unsigned long len; };
struct l_msghdr { void *name; int namelen; int pad; struct l_iovec *iov; unsigned long iovlen; void *control;
                  unsigned long controllen; int flags; int pad2; };
struct l_fdmsg { unsigned long len; int level; int type; int fd; int pad; };

/* SCM_RIGHTS over a Linux AF_UNIX datagram pair; 0 on success */
static int pass_fd(int over, int fd)
{
    char byte = 'k';
    struct l_iovec iov = {&byte, 1};
    struct l_fdmsg control = {20, 1 /* SOL_SOCKET */, 1 /* SCM_RIGHTS */, fd, 0};
    struct l_msghdr message = {NULL, 0, 0, &iov, 1, &control, sizeof(control), 0, 0};
    return linux_call(L_SENDMSG, over, (long)&message, 0, 0, 0) == 1 ? 0 : -1;
}

static int take_fd(int over)
{
    char byte = 0;
    struct l_iovec iov = {&byte, 1};
    struct l_fdmsg control = {0, 0, 0, -1, 0};
    struct l_msghdr message = {NULL, 0, 0, &iov, 1, &control, sizeof(control), 0, 0};
    if (linux_call(L_RECVMSG, over, (long)&message, 0, 0, 0) != 1 || control.level != 1 || control.type != 1) {
        return -1;
    }
    return control.fd;
}

/* the code of the next read reply on a kqchan socket within ms milliseconds (notifications are skipped), or INT32_MIN */
static int32_t read_answer_within(int sock, int ms)
{
    for (int left = ms; left > 0; left -= 10) {
        unsigned char in[256];
        long n = linux_call(L_RECVFROM, sock, (long)in, sizeof(in), 0x40 /* MSG_DONTWAIT */, 0);
        if (n >= 8) {
            uint32_t number;
            int32_t code;
            memcpy(&number, in, 4);
            memcpy(&code, in + 4, 4);
            if (number == MSG_READ) {
                return code;
            }
            left += 10;
            continue;
        }
        usleep(10000);
    }
    return INT32_MIN;
}

static void *idle(void *unused)
{
    (void)unused;
    usleep(20000);   /* checked in */
    for (;;) {
        linux_call(L_PPOLL, 0, 0, 0, 0, 8);
    }
    return NULL;
}

static void start_idle_thread(void)
{
    pthread_t t;
    pthread_create(&t, NULL, idle, NULL);
    usleep(60000);   /* it has checked in (and blocked) */
}

#define L_TIMER_CREATE 107
#define L_TIMER_SETTIME 110

/* the Linux action for the server's request signal: handler, flags, restorer, mask */
static unsigned long server_action[4];
static int end_timer;
static long end_after_ns;

static void answer_then_end(int signum, void *info, void *context)
{
    /* the timer ends the process while the server waits for this answer, or soon after it */
    long spec[4] = {0, 0, 0, end_after_ns};
    linux_call(L_TIMER_SETTIME, end_timer, 0, (long)spec, 0, 0);
    ((void (*)(int, void *, void *))server_action[0])(signum, info, context);
    linux_call(L_KILL, linux_call(L_GETPID, 0, 0, 0, 0, 0), SIGKILL, 0, 0, 0);
}

/* from now on this process ends delay_ns (> 0) after the server asks it for work, or once it has answered; 0 on success */
static int end_after_next_answer(long delay_ns)
{
    struct { long value; int signo; int notify; int pad[12]; } event = {0, SIGKILL, 0 /* SIGEV_SIGNAL */, {0}};
    if (linux_call(L_TIMER_CREATE, 1 /* CLOCK_MONOTONIC */, (long)&event, (long)&end_timer, 0, 0) != 0) {
        return -1;
    }
    end_after_ns = delay_ns;
    if (linux_call(L_RT_SIGACTION, L_S2C_SIGNAL, 0, (long)server_action, 8, 0) != 0 || !server_action[0]) {
        return -1;
    }
    unsigned long action[4] = {(unsigned long)(uintptr_t)answer_then_end, server_action[1], server_action[2], server_action[3]};
    return linux_call(L_RT_SIGACTION, L_S2C_SIGNAL, (long)action, 0, 8, 0) == 0 ? 0 : -1;
}

/* a thread that only waits (a Linux ppoll, no server call); the read acts for it */
static void *parked(void *unused)
{
    (void)unused;
    usleep(20000);
    for (;;) {
        linux_call(L_PPOLL, 0, 0, 0, 0, 8);
    }
    return NULL;
}

static int send_read_for(int sock, void *buffer, uint64_t tid)
{
    struct read_call call = {{MSG_READ, getpid(), (int32_t)tid}, (uint64_t)(uintptr_t)buffer, 4096};
    return send(sock, &call, sizeof(call), 0) == (ssize_t)sizeof(call) ? 0 : -1;
}

static int send_read(int sock, void *buffer)
{
    uint64_t self = 0;
    pthread_threadid_np(NULL, &self);
    struct read_call call = {{MSG_READ, getpid(), (int32_t)self}, (uint64_t)(uintptr_t)buffer, 4096};
    return send(sock, &call, sizeof(call), 0) == (ssize_t)sizeof(call) ? 0 : -1;
}

int main(void)
{
    setvbuf(stdout, NULL, _IONBF, 0);
    open_channel = (open_fn)dlsym(RTLD_DEFAULT, "_dserver_rpc_kqchan_mach_port_open_4libkqueue");
    if (!open_channel) {
        open_channel = (open_fn)dlsym(RTLD_DEFAULT, "dserver_rpc_kqchan_mach_port_open_4libkqueue");
    }
    if (!open_channel) {
        void *library = dlopen("libkqueue.dylib", RTLD_NOW | RTLD_GLOBAL);
        if (library) {
            open_channel = (open_fn)dlsym(library, "_dserver_rpc_kqchan_mach_port_open_4libkqueue");
        }
    }
    if (!open_channel) {
        printf("VERDICT FAIL no kqchan open call found\n");
        return 1;
    }

    char detail[160];
    for (int round = 0; round < ROUNDS; round++) {
        int ready[2];
        int pair[2];
        if (pipe(ready) || linux_call(L_SOCKETPAIR, 1 /* AF_UNIX */, 2 /* SOCK_DGRAM */, 0, (long)pair, 0) != 0) {
            printf("VERDICT FAIL pipe errno=%d\n", errno);
            return 1;
        }
        pid_t child = fork();
        if (child == 0) {
            close(ready[0]);
            start_idle_thread();
            mach_port_t port;
            int sock;
            int rc = channel_with_region(&port, &sock);
            char *buffer = mmap(NULL, 4096, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
            if (rc == 0 && buffer == MAP_FAILED) {
                rc = -6;
            }
            if (rc == 0 && pass_fd(pair[1], sock) != 0) {
                rc = -9;   /* the probe keeps the channel open past this process's death */
            }
            pthread_t reader;
            uint64_t reader_tid = 0;
            if (rc == 0 && (pthread_create(&reader, NULL, parked, NULL) || pthread_threadid_np(reader, &reader_tid))) {
                rc = -7;
            }
            usleep(60000);   /* it has checked in */
            if (rc == 0 && end_after_next_answer(1000L + round * 25000L) != 0) {
                rc = -8;
            }
            (void)write(ready[1], &rc, sizeof(rc));
            if (rc == 0 && send_read_for(sock, buffer, reader_tid) == 0) {
                for (;;) {
                    linux_call(L_PPOLL, 0, 0, 0, 0, 8);
                }
            }
            _exit(2);
        }
        close(ready[1]);
        linux_call(L_CLOSE, pair[1], 0, 0, 0, 0);
        int rc = -100;
        ssize_t n = child > 0 ? read(ready[0], &rc, sizeof(rc)) : -1;
        close(ready[0]);
        int channel = rc == 0 ? take_fd(pair[0]) : -1;
        linux_call(L_CLOSE, pair[0], 0, 0, 0, 0);
        /* the child ends itself once it has answered the server; the probe ends it after 3 s otherwise */
        int status = 0;
        int ended = 0;
        int by_itself = 0;
        for (int waited = 0; child > 0 && waited < 300 && !ended; waited++) {
            ended = waitpid(child, &status, WNOHANG) == child;
            if (!ended) {
                usleep(10000);
            }
        }
        by_itself = ended;
        if (child > 0 && !ended) {
            kill(child, SIGKILL);
            ended = waitpid(child, &status, 0) == child;
        }
        int killed = ended && WIFSIGNALED(status) && WTERMSIG(status) == SIGKILL;
        /* the read is answered once the server has handled the death (whatever the answer: the client is gone) */
        int32_t answer = channel >= 0 ? read_answer_within(channel, 2000) : INT32_MIN;
        if (channel >= 0) {
            linux_call(L_CLOSE, channel, 0, 0, 0, 0);
        }
        usleep(100000);   /* the channel's hang-up is handled */
        snprintf(detail, sizeof(detail), "end_us=%d child=%d setup=%d read=%zd killed=%d by_itself=%d answered=%d",
                 1 + round * 25, (int)child, rc, n, killed, by_itself, answer != INT32_MIN);
        char name[32];
        snprintf(name, sizeof(name), "round.%d", round);
        row(name, child > 0 && n == (ssize_t)sizeof(rc) && rc == 0 && killed && by_itself && answer != INT32_MIN, detail);
    }

    /* a live client still reads its message: the region arrives */
    start_idle_thread();
    mach_port_t port;
    int sock;
    int rc = channel_with_region(&port, &sock);
    static unsigned char buffer[4096];
    int32_t code = INT32_MIN;
    if (rc == 0 && send_read(sock, buffer) == 0) {
        code = reply_code(sock, MSG_READ);
    }
    /* the message sits in the buffer after the channel's own header: find it by its id */
    struct ool_message *got = NULL;
    for (size_t at = 0; at + sizeof(struct ool_message) <= sizeof(buffer); at += 4) {
        struct ool_message *m = (struct ool_message *)(buffer + at);
        if (m->header.msgh_id == 0xd366 && m->body.msgh_descriptor_count == 1) {
            got = m;
            break;
        }
    }
    int delivered = code == 0 && got && got->region.size == REGION && got->region.address &&
                    ((unsigned char *)got->region.address)[REGION - 1] == 0x5a;
    snprintf(detail, sizeof(detail), "setup=%d code=%d found=%d size=%u address=%p", rc, code, got != NULL,
             got ? (unsigned)got->region.size : 0, got ? got->region.address : NULL);
    row("read.live_client", delivered, detail);

    printf("VERDICT %s cases=%d failures=%d\n", failures ? "FAIL" : "PASS", cases, failures);
    return failures != 0;
}
