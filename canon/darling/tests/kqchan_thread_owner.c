/* D353 guest probe: a Mach-port kqchan request acts only as a thread of the process that opened the channel.
 * The probe opens a kqchan on its own receive port and queues a message with a marker on it. A fork child holds a
 * zeroed page at the same address as the parent's. Then, on the channel:
 *   - a read naming the child's thread is refused (a nonzero reply code), and the child's page stays zero;
 *   - a read naming a thread id no process has gets the same answer;
 *   - a modify naming the child's thread is refused the same way;
 *   - a request shorter than its header, and one with an unknown number, are dropped, and the channel still answers;
 *   - a read sent by another process (a second fork child holding the channel's socket) naming the probe's own thread is
 *     refused, and the probe's page stays zero;
 *   - a read naming the probe's own thread delivers the marker into the probe's own buffer.
 * darlingserver must answer a plain Mach call after each. Prints one ROW per case and a VERDICT line; exits 0 when
 * every case holds. */
#include <dlfcn.h>
#include <errno.h>
#include <mach/mach.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <sys/wait.h>
#include <unistd.h>

enum { MSG_NOTIFICATION = 1, MSG_MODIFY = 2, MSG_READ = 3, MSG_UNKNOWN = 0x7e };
struct call_header { uint32_t number; int32_t pid; int32_t tid; };
struct read_call { struct call_header header; uint64_t default_buffer; uint64_t default_buffer_size; };
struct modify_call { struct call_header header; uint64_t receive_buffer; uint64_t receive_buffer_size; uint64_t saved_filter_flags; };
struct marker_message { mach_msg_header_t header; char body[64]; };
typedef int (*open_fn)(uint32_t port, void *buffer, uint64_t buffer_size, uint64_t filter_flags, int *socket);

static const char MARK[] = "kqchan-thread-owner-marker-5c1e";
static int failures;
static int cases;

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

/* The next reply with this number on the channel (others, such as notifications, are skipped); its code, or INT32_MIN when
 * none came. */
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

static int32_t send_read(int sock, int32_t tid, void *buffer)
{
    struct read_call call = {{MSG_READ, getpid(), tid}, (uint64_t)(uintptr_t)buffer, 4096};
    if (send(sock, &call, sizeof(call), 0) != (ssize_t)sizeof(call)) {
        return INT32_MIN;
    }
    return reply_code(sock, MSG_READ);
}

static int32_t send_modify(int sock, int32_t tid, void *buffer)
{
    struct modify_call call = {{MSG_MODIFY, getpid(), tid}, (uint64_t)(uintptr_t)buffer, 4096, MACH_RCV_MSG};
    if (send(sock, &call, sizeof(call), 0) != (ssize_t)sizeof(call)) {
        return INT32_MIN;
    }
    return reply_code(sock, MSG_MODIFY);
}

int main(void)
{
    setvbuf(stdout, NULL, _IONBF, 0);
    open_fn open_channel = (open_fn)dlsym(RTLD_DEFAULT, "_dserver_rpc_kqchan_mach_port_open_4libkqueue");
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

    /* The child: waits, then reports whether its copy of the page changed. */
    char *page = mmap(NULL, 4096, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    memset(page, 0, 4096);
    int go[2], report[2];
    if (page == MAP_FAILED || pipe(go) || pipe(report)) {
        printf("VERDICT FAIL setup errno=%d\n", errno);
        return 1;
    }
    pid_t child = fork();
    if (child == 0) {
        char byte;
        read(go[0], &byte, 1);
        char changed = 0;
        for (int i = 0; i < 4096; i++) {
            changed |= page[i];
        }
        write(report[1], &changed, 1);
        _exit(0);
    }

    mach_port_t port = MACH_PORT_NULL;
    kern_return_t kr = mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_RECEIVE, &port);
    struct marker_message message;
    memset(&message, 0, sizeof(message));
    message.header.msgh_bits = MACH_MSGH_BITS(MACH_MSG_TYPE_MAKE_SEND, 0);
    message.header.msgh_size = sizeof(message);
    message.header.msgh_remote_port = port;
    message.header.msgh_id = 0x5c1e;
    memcpy(message.body, MARK, sizeof(MARK));
    if (kr == KERN_SUCCESS) {
        kr = mach_msg(&message.header, MACH_SEND_MSG, sizeof(message), 0, MACH_PORT_NULL, MACH_MSG_TIMEOUT_NONE,
                      MACH_PORT_NULL);
    }
    int sock = -1;
    int opened = kr == KERN_SUCCESS ? open_channel(port, NULL, 0, MACH_RCV_MSG, &sock) : -1;
    if (kr != KERN_SUCCESS || opened != 0 || sock < 0) {
        printf("VERDICT FAIL channel kr=0x%x open=%d socket=%d\n", kr, opened, sock);
        return 1;
    }
    struct timeval timeout = {5, 0};
    setsockopt(sock, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout));
    unsigned char notification[64];
    ssize_t got = recv(sock, notification, sizeof(notification), 0);
    char detail[160];
    snprintf(detail, sizeof(detail), "bytes=%zd", got);
    row("notification", got >= 4 && notification[0] == MSG_NOTIFICATION, detail);

    int32_t code = send_read(sock, child, page);
    snprintf(detail, sizeof(detail), "tid=%d code=%d", child, code);
    row("read.child_thread", code != 0 && code != INT32_MIN, detail);

    code = send_read(sock, 0x3ffffff0, page);
    snprintf(detail, sizeof(detail), "tid=%d code=%d", 0x3ffffff0, code);
    row("read.no_thread", code != 0 && code != INT32_MIN, detail);

    int status_unused = 0;
    uint32_t short_call = MSG_READ;
    ssize_t sent = send(sock, &short_call, sizeof(short_call), 0);
    snprintf(detail, sizeof(detail), "sent=%zd", sent);
    row("short_request", sent == (ssize_t)sizeof(short_call), detail);

    code = send_modify(sock, child, page);
    snprintf(detail, sizeof(detail), "tid=%d code=%d", child, code);
    row("modify.child_thread", code != 0 && code != INT32_MIN, detail);

    struct read_call unknown = {{MSG_UNKNOWN, getpid(), 0}, 0, 0};
    sent = send(sock, &unknown, sizeof(unknown), 0);
    snprintf(detail, sizeof(detail), "number=%d sent=%zd", MSG_UNKNOWN, sent);
    row("unknown_number", sent == (ssize_t)sizeof(unknown), detail);

    char *own = mmap(NULL, 4096, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    memset(own, 0, 4096);
    uint64_t self = 0;
    pthread_threadid_np(NULL, &self);

    /* another process holding the channel's socket names the probe's own thread; the marker is still queued */
    int answer[2];
    int32_t foreign = INT32_MIN;
    pid_t sender = pipe(answer) ? -1 : fork();
    if (sender == 0) {
        int32_t c = send_read(sock, (int32_t)self, own);
        write(answer[1], &c, sizeof(c));
        _exit(0);
    }
    if (sender > 0) {
        read(answer[0], &foreign, sizeof(foreign));
        waitpid(sender, &status_unused, 0);
    }
    int landed = memmem(own, 4096, MARK, sizeof(MARK) - 1) != NULL;
    snprintf(detail, sizeof(detail), "sender=%d tid=%llu code=%d landed=%d", (int)sender, (unsigned long long)self, foreign, landed);
    row("read.other_sender", sender > 0 && foreign != 0 && foreign != INT32_MIN && !landed, detail);
    code = send_read(sock, (int32_t)self, own);
    int delivered = memmem(own, 4096, MARK, sizeof(MARK) - 1) != NULL;
    snprintf(detail, sizeof(detail), "tid=%llu code=%d delivered=%d", (unsigned long long)self, code, delivered);
    row("read.own_thread", code == 0 && delivered, detail);

    char changed = 1;
    write(go[1], "g", 1);
    read(report[0], &changed, 1);
    int status = 0;
    waitpid(child, &status, 0);
    snprintf(detail, sizeof(detail), "changed=%d", changed);
    row("child_page", changed == 0, detail);

    printf("VERDICT %s cases=%d failures=%d\n", failures ? "FAIL" : "PASS", cases, failures);
    return failures != 0;
}
