/* Guest probe: a receive right with a port-destroyed request comes back when it is destroyed, as XNU does and launchd needs.
 * launchd (here DisplayHost's bootstrap) keeps every MachServices receive right across a job's life: it asks for a
 * port-destroyed notification on each right before the job checks in, so when the job dies the right, with the messages queued
 * on it, comes back, the clients' send rights stay good, and the next message starts the job again (DisplayHost's demand watch).
 * If the right is destroyed instead, every client holds a dead name and never asks for the service again.
 * Cases: the holder destroys the right itself; a child started as launchd starts a job (posix_spawn) takes the right in a message
 * and exits, or is killed, holding it plain, in a port set, in a kqueue, under a dispatch source, guarded, with a thread parked
 * in a receive on it, or under a dispatch Mach channel (libxpc's listener); and the same through libxpc's check-in shape (a pipe
 * routine whose reply carries the right, xpc_dictionary_set_mach_recv). Each case must get the right back on the notify port in
 * a notification of exactly the header, body and one descriptor, under the name the owner's send right has, with the message
 * sent to it while the child held it still queued (unless the child's own receive took it). Prints one ROW per case and a
 * VERDICT line; exits 0 when every case holds. */
#include <mach/mach.h>
#include <mach/notify.h>
#include <mach-o/dyld.h>
#include <pthread.h>
#include <spawn.h>
#include <signal.h>
#include <stddef.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <dispatch/dispatch.h>
#include <sys/event.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;
extern kern_return_t task_for_pid(mach_port_t, int, mach_port_t *);

static int failures, cases;

static void row(const char *name, int ok, const char *detail)
{
    cases++;
    failures += !ok;
    printf("ROW %s %s %s\n", name, detail, ok ? "ok" : "FAIL");
    fflush(stdout);
}

struct ping { mach_msg_header_t h; int value; };
struct pd_msg { mach_port_destroyed_notification_t n; mach_msg_trailer_t pad[4]; };

static kern_return_t send_ping(mach_port_t to, int value)
{
    struct ping m;
    memset(&m, 0, sizeof(m));
    m.h.msgh_bits = MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND, 0);
    m.h.msgh_size = sizeof(m);
    m.h.msgh_remote_port = to;
    m.h.msgh_id = 0x5044;
    m.value = value;
    return mach_msg(&m.h, MACH_SEND_MSG | MACH_SEND_TIMEOUT, sizeof(m), 0, MACH_PORT_NULL, 1000, MACH_PORT_NULL);
}

/* the right back on NOTIFY within 5 s: its name in this task (0: none came) */
static mach_port_t await_return(mach_port_t notify, kern_return_t *kr)
{
    struct pd_msg m;
    memset(&m, 0, sizeof(m));
    *kr = mach_msg(&m.n.not_header, MACH_RCV_MSG | MACH_RCV_TIMEOUT, 0, sizeof(m), notify, 5000, MACH_PORT_NULL);
    if (*kr != KERN_SUCCESS) {
        return MACH_PORT_NULL;
    }
    /* the notification is the header, the body and the one descriptor: what a provider may ask of it (DisplayHost's
     * job_notify_main asked 52 bytes of this 40-byte message and destroyed every returned right) */
    if (m.n.not_header.msgh_id != MACH_NOTIFY_PORT_DESTROYED || !(m.n.not_header.msgh_bits & MACH_MSGH_BITS_COMPLEX) ||
        m.n.not_header.msgh_size != offsetof(mach_port_destroyed_notification_t, trailer)) {
        printf("ROW notification id=%d bits=0x%x size=%u expected_size=%zu\n", m.n.not_header.msgh_id, m.n.not_header.msgh_bits,
               m.n.not_header.msgh_size, offsetof(mach_port_destroyed_notification_t, trailer));
        *kr = KERN_FAILURE;
        mach_msg_destroy(&m.n.not_header);
        return MACH_PORT_NULL;
    }
    return m.n.not_port.name;
}

/* a service right with its send right kept here and a port-destroyed request to NOTIFY; each step's result in DETAIL */
static int service(mach_port_t notify, mach_port_t *port, char *detail, size_t n)
{
    kern_return_t a = mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_RECEIVE, port);
    kern_return_t s = a ? a : mach_port_insert_right(mach_task_self(), *port, *port, MACH_MSG_TYPE_MAKE_SEND);
    mach_port_t previous = MACH_PORT_NULL;
    kern_return_t r = s ? s : mach_port_request_notification(mach_task_self(), *port, MACH_NOTIFY_PORT_DESTROYED, 0, notify,
                                                              MACH_MSG_TYPE_MAKE_SEND_ONCE, &previous);
    snprintf(detail, n, "alloc_kr=0x%x send_kr=0x%x arm_kr=0x%x", a, s, r);
    return a == KERN_SUCCESS && s == KERN_SUCCESS;   /* arm_kr is reported, the return is what decides */
}

/* the right came back under NAME with the one queued ping */
static int returned_with_ping(mach_port_t back, mach_port_t name, char *detail, size_t n, kern_return_t kr)
{
    struct ping m;
    memset(&m, 0, sizeof(m));
    kern_return_t got = back ? mach_msg(&m.h, MACH_RCV_MSG | MACH_RCV_TIMEOUT, 0, sizeof(m) + 64, name, 0, MACH_PORT_NULL) : -1;
    snprintf(detail, n, "notify_kr=0x%x back=%s queued=%s", kr, back == name ? "same-name" : back ? "other-name" : "none",
             got == KERN_SUCCESS && m.value == 7 ? "kept" : "lost");
    return back == name && got == KERN_SUCCESS && m.value == 7;
}

struct carry { mach_msg_header_t h; mach_msg_body_t body; mach_msg_port_descriptor_t port; };
struct carry_rcv { struct carry c; mach_msg_trailer_t trailer; };

/* As launchd's check-in: the right goes to a child in a message (MOVE_RECEIVE in a port descriptor), the owner queues a
 * ping on it, then the child exits or is killed */
enum hold { HOLD_PLAIN, HOLD_PSET, HOLD_KQUEUE, HOLD_DISPATCH, HOLD_GUARD, HOLD_RECEIVING, HOLD_CHANNEL };
/* the ones whose holder takes messages off the right itself: no ping is left queued to check */
#define HOLD_TAKES(how) ((how) == HOLD_RECEIVING || (how) == HOLD_CHANNEL)

/* libdispatch's Mach channel (libxpc's listener underneath): SPI, declared as libdispatch exports it */
typedef void *dispatch_mach_t;
typedef void (^dispatch_mach_handler_t)(unsigned long reason, void *message, mach_error_t error);
extern dispatch_mach_t dispatch_mach_create(const char *label, dispatch_queue_t queue, dispatch_mach_handler_t handler);
extern void dispatch_mach_connect(dispatch_mach_t channel, mach_port_t receive, mach_port_t send, void *checkin);

/* libxpc's pipe, as launchd's check-in reply carries the right (xpc_dictionary_set_mach_recv): SPI, declared as exported */
#define VIA_XPC 0x10
typedef void *xobj;
extern xobj xpc_dictionary_create(const char *const *keys, const xobj *values, size_t count);
extern xobj xpc_dictionary_create_reply(xobj original);
extern void xpc_dictionary_set_uint64(xobj dictionary, const char *key, uint64_t value);
extern void xpc_dictionary_set_mach_recv(xobj dictionary, const char *key, mach_port_t port);
extern mach_port_t xpc_dictionary_extract_mach_recv(xobj dictionary, const char *key);
extern void xpc_release(xobj object);
extern xobj xpc_pipe_create_from_port(mach_port_t port, uint64_t flags);
extern int xpc_pipe_routine(xobj pipe, xobj request, xobj *reply);
extern int xpc_pipe_receive(mach_port_t port, xobj *message);
extern int xpc_pipe_routine_reply(xobj reply);

static void *receive_forever(void *arg)
{
    mach_port_t port = (mach_port_t)(uintptr_t)arg;
    for (;;) {
        union { mach_msg_header_t h; char b[512]; } m;
        mach_msg(&m.h, MACH_RCV_MSG, 0, sizeof(m), port, 0, MACH_PORT_NULL);
    }
    return NULL;
}

/* what the child does with the right it took, as a daemon's libdispatch and libxpc would */
static char hold(mach_port_t held, enum hold how)
{
    if (how == HOLD_PSET) {
        mach_port_t set = MACH_PORT_NULL;
        if (mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_PORT_SET, &set) || mach_port_move_member(mach_task_self(), held, set)) {
            return 's';
        }
    } else if (how == HOLD_KQUEUE) {
        int kq = kqueue();
        struct kevent64_s ev;
        EV_SET64(&ev, held, EVFILT_MACHPORT, EV_ADD | EV_ENABLE, 0, 0, 0, 0, 0);
        if (kq < 0 || kevent64(kq, &ev, 1, NULL, 0, 0, NULL) < 0) {
            return 'k';
        }
    } else if (how == HOLD_DISPATCH) {
        dispatch_source_t source = dispatch_source_create(DISPATCH_SOURCE_TYPE_MACH_RECV, held, 0, dispatch_get_global_queue(0, 0));
        if (!source) {
            return 'd';
        }
        dispatch_source_set_event_handler(source, ^{ });
        dispatch_resume(source);
    } else if (how == HOLD_RECEIVING) {
        pthread_t thread;
        if (pthread_create(&thread, NULL, receive_forever, (void *)(uintptr_t)held)) {
            return 't';
        }
        usleep(100000);   /* parked in its receive */
    } else if (how == HOLD_CHANNEL) {
        dispatch_mach_t channel = dispatch_mach_create("port_destroyed_return", dispatch_get_global_queue(0, 0),
                                                       ^(unsigned long reason, void *message, mach_error_t error) {
                                                           (void)reason; (void)message; (void)error;
                                                       });
        if (!channel) {
            return 'c';
        }
        dispatch_mach_connect(channel, held, MACH_PORT_NULL, NULL);
        usleep(100000);
    } else if (how == HOLD_GUARD) {
        if (mach_port_guard(mach_task_self(), held, 0x5044, 0)) {
            return 'g';
        }
    }
    return 'r';
}

/* the child, started as launchd starts a job (posix_spawn of this program): takes the right from its inbox, holds it as
 * HOW says, tells the owner, waits for the go, then exits or waits to be killed */
static int child_main(int up, int go, int kill_it, int how)
{
    mach_port_t inbox = MACH_PORT_NULL;
    mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_RECEIVE, &inbox);
    (void)!write(up, &inbox, sizeof(inbox));
    struct carry_rcv m;
    memset(&m, 0, sizeof(m));
    kern_return_t kr = mach_msg(&m.c.h, MACH_RCV_MSG | MACH_RCV_TIMEOUT, 0, sizeof(m), inbox, 10000, MACH_PORT_NULL);
    mach_port_t held = MACH_PORT_NULL;
    mach_port_type_t type = 0;
    int ok = kr == KERN_SUCCESS && (m.c.h.msgh_bits & MACH_MSGH_BITS_COMPLEX);
    if (ok && (how & VIA_XPC) && m.c.port.disposition == MACH_MSG_TYPE_PORT_SEND) {
        /* check in: a routine on the owner's pipe, the right comes back in the reply dictionary */
        xobj pipe = xpc_pipe_create_from_port(m.c.port.name, 0), request = xpc_dictionary_create(NULL, NULL, 0), reply = NULL;
        xpc_dictionary_set_uint64(request, "routine", 805);
        if (pipe && !xpc_pipe_routine(pipe, request, &reply) && reply) {
            held = xpc_dictionary_extract_mach_recv(reply, "port");
        }
    } else if (ok && m.c.port.disposition == MACH_MSG_TYPE_PORT_RECEIVE) {
        held = m.c.port.name;
    }
    if (held) {
        mach_port_type(mach_task_self(), held, &type);
    }
    char c = held && (type & MACH_PORT_TYPE_RECEIVE) ? hold(held, (enum hold)(how & ~VIA_XPC)) : kr ? 'e' : 'x';
    (void)!write(up, &c, 1);
    (void)!read(go, &c, 1);   /* the owner has queued its ping */
    if (kill_it) {
        for (;;) {
            pause();
        }
    }
    return 0;
}

static char self_path[1024];

static pid_t spawn_child(int up, int go, int kill_it, int how, int close_a, int close_b)
{
    char a_up[16], a_go[16], a_kill[4], a_how[8];
    snprintf(a_up, sizeof(a_up), "%d", up);
    snprintf(a_go, sizeof(a_go), "%d", go);
    snprintf(a_kill, sizeof(a_kill), "%d", kill_it);
    snprintf(a_how, sizeof(a_how), "%d", how);
    char *argv[] = {self_path, "child", a_up, a_go, a_kill, a_how, NULL};
    posix_spawn_file_actions_t actions;
    posix_spawn_file_actions_init(&actions);
    posix_spawn_file_actions_addclose(&actions, close_a);
    posix_spawn_file_actions_addclose(&actions, close_b);
    pid_t pid = -1;
    if (posix_spawn(&pid, self_path, &actions, NULL, argv, environ)) {
        pid = -1;
    }
    posix_spawn_file_actions_destroy(&actions);
    return pid;
}

static void child_case(const char *name, mach_port_t notify, int kill_it, int via_how)
{
    enum hold how = (enum hold)(via_how & ~VIA_XPC);
    mach_port_t port;
    char setup[120], detail[200];
    if (!service(notify, &port, setup, sizeof(setup))) {
        row(name, 0, setup);
        return;
    }
    int up[2], go[2];
    if (pipe(up) || pipe(go)) {
        row(name, 0, "pipe");
        return;
    }
    pid_t child = spawn_child(up[1], go[0], kill_it, via_how, up[0], go[1]);
    close(up[1]);
    close(go[0]);
    if (child < 0) {
        row(name, 0, "spawn failed");
        close(up[0]);
        close(go[1]);
        return;
    }
    mach_port_t inbox = MACH_PORT_NULL, to_child = MACH_PORT_NULL, task = MACH_PORT_NULL;
    mach_msg_type_name_t got_type = 0;
    kern_return_t tk = KERN_FAILURE, xk = KERN_FAILURE, mv = KERN_FAILURE, ping = KERN_FAILURE;
    char held = '?';
    if (read(up[0], &inbox, sizeof(inbox)) == sizeof(inbox)) {
        tk = task_for_pid(mach_task_self(), child, &task);
        xk = tk ? tk : mach_port_extract_right(task, inbox, MACH_MSG_TYPE_MAKE_SEND, &to_child, &got_type);
        mach_port_t checkin = MACH_PORT_NULL;
        if (xk == KERN_SUCCESS && (via_how & VIA_XPC)) {
            /* the child gets a send right to this side's check-in port; the right goes in the routine's reply */
            mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_RECEIVE, &checkin);
            struct carry m;
            memset(&m, 0, sizeof(m));
            m.h.msgh_bits = MACH_MSGH_BITS(MACH_MSG_TYPE_MOVE_SEND, 0) | MACH_MSGH_BITS_COMPLEX;
            m.h.msgh_size = sizeof(m);
            m.h.msgh_remote_port = to_child;
            m.h.msgh_id = 0x5046;
            m.body.msgh_descriptor_count = 1;
            m.port.name = checkin;
            m.port.disposition = MACH_MSG_TYPE_MAKE_SEND;
            m.port.type = MACH_MSG_PORT_DESCRIPTOR;
            mv = mach_msg(&m.h, MACH_SEND_MSG | MACH_SEND_TIMEOUT, sizeof(m), 0, MACH_PORT_NULL, 2000, MACH_PORT_NULL);
            xobj request = NULL;
            if (mv == KERN_SUCCESS) {
                mv = xpc_pipe_receive(checkin, &request);
            }
            xobj reply = mv == KERN_SUCCESS && request ? xpc_dictionary_create_reply(request) : NULL;
            if (reply) {
                xpc_dictionary_set_mach_recv(reply, "port", port);
                mv = xpc_pipe_routine_reply(reply);
                xpc_release(reply);
            } else if (mv == KERN_SUCCESS) {
                mv = KERN_FAILURE;
            }
        } else if (xk == KERN_SUCCESS) {
            struct carry m;
            memset(&m, 0, sizeof(m));
            m.h.msgh_bits = MACH_MSGH_BITS(MACH_MSG_TYPE_MOVE_SEND, 0) | MACH_MSGH_BITS_COMPLEX;
            m.h.msgh_size = sizeof(m);
            m.h.msgh_remote_port = to_child;
            m.h.msgh_id = 0x5045;
            m.body.msgh_descriptor_count = 1;
            m.port.name = port;
            m.port.disposition = MACH_MSG_TYPE_MOVE_RECEIVE;
            m.port.type = MACH_MSG_PORT_DESCRIPTOR;
            mv = mach_msg(&m.h, MACH_SEND_MSG | MACH_SEND_TIMEOUT, sizeof(m), 0, MACH_PORT_NULL, 2000, MACH_PORT_NULL);
        }
        (void)!read(up[0], &held, 1);
        ping = HOLD_TAKES(how) ? KERN_SUCCESS : send_ping(port, 7);
    }
    char c = 'g';
    (void)!write(go[1], &c, 1);
    if (kill_it) {
        kill(child, SIGKILL);
    }
    int status = 0;
    waitpid(child, &status, 0);
    kern_return_t nk;
    mach_port_t back = await_return(notify, &nk);
    int ok = returned_with_ping(back, port, detail, sizeof(detail), nk) || (HOLD_TAKES(how) && back == port);
    char full[400];
    snprintf(full, sizeof(full), "%s task_kr=0x%x extract_kr=0x%x move_kr=0x%x child_held=%c ping_kr=0x%x %s", setup, tk, xk, mv,
             held, ping, detail);
    row(name, ok && mv == KERN_SUCCESS && held == 'r' && ping == KERN_SUCCESS, full);
    if (task) {
        mach_port_deallocate(mach_task_self(), task);
    }
    close(up[0]);
    close(go[1]);
}

int main(int argc, char **argv)
{
    if (argc == 6 && !strcmp(argv[1], "child")) {
        return child_main(atoi(argv[2]), atoi(argv[3]), atoi(argv[4]), atoi(argv[5]));
    }
    uint32_t size = sizeof(self_path);
    if (_NSGetExecutablePath(self_path, &size)) {
        printf("VERDICT FAIL no executable path\n");
        return 1;
    }
    signal(SIGPIPE, SIG_IGN);
    mach_port_t notify = MACH_PORT_NULL;
    if (mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_RECEIVE, &notify) != KERN_SUCCESS) {
        printf("VERDICT FAIL no notify port\n");
        return 1;
    }

    /* the holder destroys the right itself: XNU sends it to the requester instead */
    {
        mach_port_t port;
        char setup[120], detail[200];
        int made = service(notify, &port, setup, sizeof(setup));
        kern_return_t ping = made ? send_ping(port, 7) : KERN_FAILURE;
        kern_return_t destroy = made ? mach_port_mod_refs(mach_task_self(), port, MACH_PORT_RIGHT_RECEIVE, -1) : KERN_FAILURE;
        kern_return_t nk;
        mach_port_t back = await_return(notify, &nk);
        int ok = returned_with_ping(back, port, detail, sizeof(detail), nk);
        char full[300];
        snprintf(full, sizeof(full), "%s ping_kr=0x%x destroy_kr=0x%x %s", setup, ping, destroy, detail);
        row("holder-destroys", ok && made && destroy == KERN_SUCCESS, full);
    }

    child_case("child-exits", notify, 0, HOLD_PLAIN);
    child_case("child-killed", notify, 1, HOLD_PLAIN);
    child_case("child-killed-port-set", notify, 1, HOLD_PSET);
    child_case("child-killed-kqueue", notify, 1, HOLD_KQUEUE);
    child_case("child-killed-dispatch", notify, 1, HOLD_DISPATCH);
    child_case("child-killed-guarded", notify, 1, HOLD_GUARD);
    child_case("child-killed-receiving", notify, 1, HOLD_RECEIVING);
    child_case("child-killed-mach-channel", notify, 1, HOLD_CHANNEL);
    child_case("xpc-checkin-exits", notify, 0, VIA_XPC | HOLD_PLAIN);
    child_case("xpc-checkin-killed", notify, 1, VIA_XPC | HOLD_PLAIN);
    child_case("xpc-checkin-killed-mach-channel", notify, 1, VIA_XPC | HOLD_CHANNEL);

    printf("VERDICT %s cases=%d failures=%d\n", failures ? "FAIL" : "PASS", cases, failures);
    return failures ? 1 : 0;
}
