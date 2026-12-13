/* D354 guest probe: darlingserver bounds what one process asks of it.
 *   - ids: a process whose effective uid is 0 may set another (setuid(501)); after that it may not set 0 back (EPERM), and
 *     its audit token keeps 501, as setuid(2) on Darwin;
 *   - kqchans: one process opens Mach-port kqchans until darlingserver answers -EMFILE; that answer comes by 1024 open
 *     channels, and once they are closed a new one opens again;
 *   - set_executable_path takes at most 4076 bytes (4076 accepted, 4077 and 4096 -ENAMETOOLONG), and proc_pidpath then
 *     answers a terminated path of 4076 + 19 bytes; get_executable_path answers only with a path that fits with its NUL
 *     (else ENAMETOOLONG with the full length, the buffer untouched) and ESRCH with a zero length for a pid that is gone;
 *   - groups sets at most 16 (17 is -EINVAL); kprintf with a length of UINT64_MAX is read up to its cap.
 * The kqchan call is libsystem_kernel's export for libkqueue. The other server calls are not exported, so the probe sends
 * them itself on this thread's server socket (mach_driver_get_fd) to the server address mldr gives in its elf_calls table
 * (elfcalls_get_pointer), with the message layouts of darlingserver's generate-rpc-wrappers.py; replies carry Linux error
 * numbers. darlingserver must answer a port round trip after each. Prints one ROW per case and a VERDICT line; exits 0
 * when every case holds. */
#include <dlfcn.h>
#include <errno.h>
#include <mach/mach.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <sys/uio.h>
#include <sys/wait.h>
#include <unistd.h>

typedef int (*open_fn)(uint32_t port, void *buffer, uint64_t buffer_size, uint64_t filter_flags, int *socket);
enum { LIMIT = 1024, TRIES = 1200 };
static int failures;
static int cases;

/* libproc.h is not in every simulator SDK */
int proc_pidpath(int pid, void *buffer, uint32_t buffersize);

/* Linux error numbers, as the server answers (ENAMETOOLONG differs from Darwin's 63; the others are the same) */
enum { L_ESRCH = 3, L_EINVAL = 22, L_EMFILE = 24, L_ENAMETOOLONG = 36 };
enum { PATH_LIMIT = 4076, READER_BUFFER = 4096, EXIT_PREFIX = 19 /* strlen("/Volumes/SystemRoot") */ };

/* darlingserver's call numbers and layouts (generate-rpc-wrappers.py) */
enum { CALL_KPRINTF = 4, CALL_SET_EXECUTABLE_PATH = 25, CALL_GET_EXECUTABLE_PATH = 26, CALL_GROUPS = 27,
       ARCH_ARM64 = 4 };
struct callhdr { uint32_t number; int32_t pid; int32_t tid; uint32_t architecture; };
struct replyhdr { uint32_t number; int32_t code; };
struct call_kprintf { struct callhdr h; uint64_t string, string_length; };
struct call_set_path { struct callhdr h; uint64_t buffer, buffer_size; };
struct call_get_path { struct callhdr h; int32_t pid; uint64_t buffer __attribute__((aligned(8))), buffer_size; };
struct call_groups { struct callhdr h; uint64_t new_groups, new_group_count, old_groups, old_group_space; };
struct reply { struct replyhdr h; uint64_t value; };

/* the head of mldr's struct elf_calls (src/startup/mldr/elfcalls/elfcalls.h): 24 pointers, then the server address */
struct elf_calls_head { void *before[24]; const void *(*dserver_socket_address)(void); };

struct linux_msghdr { void *name; uint32_t namelen; struct iovec *iov; uint64_t iovlen; void *control;
                      uint64_t controllen; int flags; };

static long linux_call(long number, long a, long b, long c, long d)
{
#if defined(__aarch64__)
    register long x8 __asm__("x8") = number;
    register long x0 __asm__("x0") = a;
    register long x1 __asm__("x1") = b;
    register long x2 __asm__("x2") = c;
    register long x3 __asm__("x3") = d;
    __asm__ volatile("svc #0" : "+r"(x0) : "r"(x8), "r"(x1), "r"(x2), "r"(x3) : "memory", "cc");
    return x0;
#else
    (void)number; (void)a; (void)b; (void)c; (void)d;
    return -38;
#endif
}
enum { NR_RT_SIGPROCMASK = 135, NR_GETPID = 172, NR_GETTID = 178, NR_SENDMSG = 211, NR_RECVMSG = 212, NR_EINTR = -4 };

static int server_socket = -1;
static const void *server_address;

static int rpc_setup(void)
{
    int (*get_fd)(void) = (int (*)(void))dlsym(RTLD_DEFAULT, "mach_driver_get_fd");
    void *(*get_elfcalls)(void) = (void *(*)(void))dlsym(RTLD_DEFAULT, "elfcalls_get_pointer");
    if (!get_fd || !get_elfcalls) {
        return 0;
    }
    struct elf_calls_head *calls = get_elfcalls();
    server_socket = get_fd();
    server_address = calls && calls->dserver_socket_address ? calls->dserver_socket_address() : NULL;
    return server_socket >= 0 && server_address != NULL;
}

/* one call on this thread's socket, signals 1..31 but SIGSEGV blocked as libsystem_kernel's own calls do; returns the
 * reply's code, or INT32_MIN when no reply came */
static int rpc(void *call, size_t size, uint32_t number, uint64_t *value)
{
    struct callhdr *h = call;
    h->number = number;
    h->pid = (int32_t)linux_call(NR_GETPID, 0, 0, 0, 0);
    h->tid = (int32_t)linux_call(NR_GETTID, 0, 0, 0, 0);
    h->architecture = ARCH_ARM64;
    struct iovec out = { call, size };
    /* 110 = sizeof(struct sockaddr_un) on Linux */
    struct linux_msghdr sent = { (void *)server_address, 110, &out, 1, NULL, 0, 0 };
    union { struct reply r; char raw[512]; } answer;
    memset(&answer, 0, sizeof(answer));
    struct iovec in = { &answer, sizeof(answer) };
    char control[64];
    struct linux_msghdr got = { NULL, 0, &in, 1, control, sizeof(control), 0 };
    uint64_t block = 0x7fffffffull & ~(1ull << (11 - 1)), saved = 0;
    linux_call(NR_RT_SIGPROCMASK, 0, (long)&block, (long)&saved, 8);
    long sent_bytes, got_bytes;
    do {
        sent_bytes = linux_call(NR_SENDMSG, server_socket, (long)&sent, 0, 0);
    } while (sent_bytes == NR_EINTR);
    do {
        got_bytes = sent_bytes == (long)size ? linux_call(NR_RECVMSG, server_socket, (long)&got, 0, 0) : -1;
    } while (got_bytes == NR_EINTR);
    linux_call(NR_RT_SIGPROCMASK, 2, (long)&saved, 0, 8);
    if (got_bytes < (long)sizeof(struct replyhdr) || answer.r.h.number != number) {
        return INT32_MIN;
    }
    if (value) {
        *value = answer.r.value;
    }
    return answer.r.h.code;
}

static int set_path(const char *path, uint64_t length)
{
    struct call_set_path call = { .buffer = (uint64_t)(uintptr_t)path, .buffer_size = length };
    return rpc(&call, sizeof(call), CALL_SET_EXECUTABLE_PATH, NULL);
}

static int get_path(int pid, char *buffer, uint64_t size, uint64_t *length)
{
    struct call_get_path call = { .pid = pid, .buffer = (uint64_t)(uintptr_t)buffer, .buffer_size = size };
    return rpc(&call, sizeof(call), CALL_GET_EXECUTABLE_PATH, length);
}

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

static unsigned token_euid(void)
{
    audit_token_t token;
    mach_msg_type_number_t count = TASK_AUDIT_TOKEN_COUNT;
    if (task_info(mach_task_self(), TASK_AUDIT_TOKEN, (task_info_t)&token, &count) != KERN_SUCCESS) {
        return ~0u;
    }
    return token.val[1];
}

int main(void)
{
    setvbuf(stdout, NULL, _IONBF, 0);
    char detail[160];

    unsigned before = token_euid();
    if (before == 0) {
        int dropped = setuid(501);
        snprintf(detail, sizeof(detail), "ret=%d token_euid=%u", dropped, token_euid());
        row("ids.root_sets_501", dropped == 0 && token_euid() == 501, detail);
    } else {
        printf("ROW ids.root_sets_501 skipped: token euid is %u\n", before);
    }
    errno = 0;
    int raised = setuid(0);
    int error = errno;
    snprintf(detail, sizeof(detail), "ret=%d errno=%d token_euid=%u", raised, error, token_euid());
    row("ids.user_sets_0", raised == -1 && error == EPERM && token_euid() != 0, detail);

    open_fn open_channel = (open_fn)dlsym(RTLD_DEFAULT, "_dserver_rpc_kqchan_mach_port_open_4libkqueue");
    if (!open_channel) {
        open_channel = (open_fn)dlsym(RTLD_DEFAULT, "dserver_rpc_kqchan_mach_port_open_4libkqueue");
    }
    if (!open_channel) {
        printf("VERDICT FAIL no kqchan open call found\n");
        return 1;
    }
    struct rlimit files;
    getrlimit(RLIMIT_NOFILE, &files);
    if (files.rlim_cur < TRIES + 64) {
        files.rlim_cur = files.rlim_max < TRIES + 64 ? files.rlim_max : TRIES + 64;
        setrlimit(RLIMIT_NOFILE, &files);
    }
    mach_port_t port = MACH_PORT_NULL;
    mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_RECEIVE, &port);
    static int sockets[TRIES];
    int opened = 0, refused = 0;
    while (opened < TRIES) {
        int sock = -1;
        refused = open_channel(port, NULL, 0, MACH_RCV_MSG, &sock);
        if (refused || sock < 0) {
            break;
        }
        sockets[opened++] = sock;
    }
    getrlimit(RLIMIT_NOFILE, &files);
    snprintf(detail, sizeof(detail), "opened=%d refused=%d limit=%d nofile=%llu", opened, refused, LIMIT,
             (unsigned long long)files.rlim_cur);
    if (files.rlim_cur < TRIES) {
        /* the process's own file limit may have stopped it first: no answer about the server's */
        strncat(detail, " inconclusive", sizeof(detail) - strlen(detail) - 1);
        row("kqchan.limit", 0, detail);
    } else {
        row("kqchan.limit", refused == -L_EMFILE && opened <= LIMIT && opened > LIMIT / 2, detail);
    }
    for (int i = 0; i < opened; i++) {
        close(sockets[i]);
    }
    usleep(200000);   /* the server drops a channel when it sees the hangup */
    int sock = -1;
    int again = open_channel(port, NULL, 0, MACH_RCV_MSG, &sock);
    snprintf(detail, sizeof(detail), "ret=%d socket=%d", again, sock);
    row("kqchan.after_close", again == 0 && sock >= 0, detail);
    if (sock >= 0) {
        close(sock);
    }

    if (!rpc_setup()) {
        printf("VERDICT FAIL no server socket or address found\n");
        return 1;
    }

    /* set_executable_path: the probe's own stored path is kept and put back */
    static char saved[READER_BUFFER], path[READER_BUFFER + 1], read_back[READER_BUFFER];
    uint64_t saved_length = 0;
    int got = get_path(getpid(), saved, sizeof(saved), &saved_length);
    snprintf(detail, sizeof(detail), "ret=%d length=%llu", got, (unsigned long long)saved_length);
    row("setpath.save", got == 0 && saved_length < sizeof(saved) && strnlen(saved, sizeof(saved)) == saved_length, detail);
    path[0] = '/';
    memset(path + 1, 'a', sizeof(path) - 2);
    int set = set_path(path, PATH_LIMIT);
    snprintf(detail, sizeof(detail), "ret=%d", set);
    row("setpath.4076", set == 0, detail);
    set = set_path(path, PATH_LIMIT + 1);
    snprintf(detail, sizeof(detail), "ret=%d", set);
    row("setpath.4077", set == -L_ENAMETOOLONG, detail);
    set = set_path(path, READER_BUFFER);
    snprintf(detail, sizeof(detail), "ret=%d", set);
    row("setpath.4096", set == -L_ENAMETOOLONG, detail);

    memset(read_back, 'Z', sizeof(read_back));
    int answered = proc_pidpath(getpid(), read_back, sizeof(read_back));
    size_t terminated = strnlen(read_back, sizeof(read_back));
    snprintf(detail, sizeof(detail), "ret=%d strnlen=%zu want=%d", answered, terminated, PATH_LIMIT + EXIT_PREFIX);
    row("setpath.read_back", terminated < sizeof(read_back) && terminated == PATH_LIMIT + EXIT_PREFIX &&
        strncmp(read_back + EXIT_PREFIX, path, PATH_LIMIT) == 0, detail);

    /* a buffer one byte short of the path and its NUL: ENAMETOOLONG, the full length, nothing written */
    memset(read_back, 'Z', sizeof(read_back));
    uint64_t length = 0;
    got = get_path(getpid(), read_back, PATH_LIMIT, &length);
    int untouched = 1;
    for (size_t i = 0; i < sizeof(read_back); i++) {
        untouched &= read_back[i] == 'Z';
    }
    snprintf(detail, sizeof(detail), "ret=%d length=%llu untouched=%d", got, (unsigned long long)length, untouched);
    row("getpath.short_buffer", got == L_ENAMETOOLONG && length == PATH_LIMIT && untouched, detail);

    set = saved_length ? set_path(saved, saved_length) : -1;
    memset(read_back, 0, sizeof(read_back));
    length = 0;
    got = get_path(getpid(), read_back, sizeof(read_back), &length);
    snprintf(detail, sizeof(detail), "ret=%d get=%d length=%llu", set, got, (unsigned long long)length);
    row("setpath.restore", set == 0 && got == 0 && length == saved_length && strcmp(read_back, saved) == 0, detail);

    /* get_executable_path for a pid that is gone: positive ESRCH, the length set to 0 */
    pid_t child = fork();
    if (child == 0) {
        _exit(0);
    }
    int status = 0;
    pid_t reaped = child > 0 ? waitpid(child, &status, 0) : -1;
    length = 0x5a5a5a5a;
    got = reaped == child && child > 0 ? get_path(child, read_back, sizeof(read_back), &length) : INT32_MIN;
    snprintf(detail, sizeof(detail), "pid=%d ret=%d length=%llu", (int)child, got, (unsigned long long)length);
    row("getpath.free_pid", got == L_ESRCH && length == 0, detail);

    /* groups: 17 is one over Darwin's NGROUPS_MAX */
    uint32_t groups[17] = { 0 };
    struct call_groups groups_call = { .new_groups = (uint64_t)(uintptr_t)groups, .new_group_count = 17 };
    got = rpc(&groups_call, sizeof(groups_call), CALL_GROUPS, NULL);
    snprintf(detail, sizeof(detail), "ret=%d", got);
    row("groups.17", got == -L_EINVAL, detail);

    /* kprintf with the largest length is read up to the server's cap */
    static char message[20000] = "server_call_bounds kprintf.huge\n";
    struct call_kprintf kprintf_call = { .string = (uint64_t)(uintptr_t)message, .string_length = UINT64_MAX };
    got = rpc(&kprintf_call, sizeof(kprintf_call), CALL_KPRINTF, NULL);
    snprintf(detail, sizeof(detail), "ret=%d", got);
    row("kprintf.huge", got == 0, detail);

    printf("VERDICT %s cases=%d failures=%d\n", failures ? "FAIL" : "PASS", cases, failures);
    return failures != 0;
}
