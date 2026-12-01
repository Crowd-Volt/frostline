/* D289-D292 real-server probe (0BSD). A plain Linux client talks to a standalone darlingserver (--unprivileged-prefix) over its RPC
 * socket, one scenario per server, and prints `ROW key=value`; exit 0 = the scenario held. The call layouts come from the
 * generated rpc.h of the tree under test, so the probe cannot drift from the server.
 *
 *   interrupt_exit   an interrupt exit with no matching enter (D289: frees the embedded sigexc state; D290: pops an empty stack).
 *                    The server must answer it and keep answering a fresh checkin.
 *   sigprocess       a signal with no interrupt context (D291): the call answers 0 and the server survives.
 *   retval           two BSD traps in a row on one thread (D292): the second leaves its return value alone, so it must read 0,
 *                    not what the first one wrote. INCONCLUSIVE (exit 0, said so) when the first trap writes nothing non-zero.
 *   exec_checkin     an exec whose pipe hang-up is handled AFTER the new image's main thread checked in (the server drains
 *                    queued messages first): the new image's first extra thread must still get its check-in answered. Without
 *                    the fix that thread takes the exec branch of the check-in and is marked dead, so it never gets a reply.
 * Usage: dserver_safety_probe SCENARIO PREFIX */
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/prctl.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <sys/time.h>
#include <sys/un.h>
#include <pthread.h>
#include <unistd.h>

#include <darlingserver/rpc.h>
#include <darlingserver/rpc-supplement.h>

#define NOREPLY 9999
static struct sockaddr_un srv;
static socklen_t srvlen;

static int sock_new(void)
{
    int s = socket(AF_UNIX, SOCK_DGRAM | SOCK_CLOEXEC, 0);
    sa_family_t fam = AF_UNIX;
    if (s < 0 || bind(s, (struct sockaddr*)&fam, sizeof(fam)) < 0) { perror("socket/bind"); exit(2); }
    struct timeval tv = { 5, 0 };
    setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    return s;
}

static void hdr(dserver_rpc_callhdr_t* h, dserver_callnum_t n)
{
    h->number = n;
    h->pid = getpid();
    h->tid = (pid_t)syscall(SYS_gettid);
#if defined(__aarch64__)
    h->architecture = dserver_rpc_architecture_arm64;
#else
    h->architecture = dserver_rpc_architecture_x86_64;
#endif
}

/* returns the reply code, NOREPLY when none arrived in time; `reply` gets the whole reply */
static int call(int s, void* msg, size_t len, void* reply, size_t rlen)
{
    if (sendto(s, msg, len, 0, (struct sockaddr*)&srv, srvlen) != (ssize_t)len) return -errno;
    ssize_t r = recv(s, reply, rlen, 0);
    if (r < 0) return (errno == EAGAIN || errno == EWOULDBLOCK) ? NOREPLY : -errno;
    if (r < (ssize_t)sizeof(dserver_rpc_replyhdr_t)) return -EPROTO;
    return ((dserver_rpc_replyhdr_t*)reply)->code;
}

static int checkin(int s)
{
    dserver_rpc_call_checkin_t c;
    memset(&c, 0, sizeof c);
    hdr(&c.header, dserver_callnum_checkin);
    c.body.is_fork = false;
    c.body.stack_hint = (uint64_t)(uintptr_t)&c;
    c.body.lifetime_listener_pipe = -1;
    char reply[512];
    return call(s, &c, sizeof c, reply, sizeof reply);
}


/* like call(), with one descriptor passed along (SCM_RIGHTS); the call body names it by index 0 */
static int call_fd(int s, void* msg, size_t len, void* reply, size_t rlen, int fd)
{
    struct iovec iov = { msg, len };
    char cbuf[CMSG_SPACE(sizeof(int))] = { 0 };
    struct msghdr mh = { .msg_name = &srv, .msg_namelen = srvlen, .msg_iov = &iov, .msg_iovlen = 1, .msg_control = cbuf, .msg_controllen = sizeof(cbuf) };
    struct cmsghdr* c = CMSG_FIRSTHDR(&mh);
    c->cmsg_level = SOL_SOCKET; c->cmsg_type = SCM_RIGHTS; c->cmsg_len = CMSG_LEN(sizeof(int));
    memcpy(CMSG_DATA(c), &fd, sizeof(int));
    if (sendmsg(s, &mh, 0) != (ssize_t)len) return -errno;
    ssize_t r = recv(s, reply, rlen, 0);
    if (r < 0) return (errno == EAGAIN || errno == EWOULDBLOCK) ? NOREPLY : -errno;
    if (r < (ssize_t)sizeof(dserver_rpc_replyhdr_t)) return -EPROTO;
    return ((dserver_rpc_replyhdr_t*)reply)->code;
}

static int g_second_thread_checkin = NOREPLY;
static void* second_thread(void* arg)
{
    (void)arg;
    int t = sock_new();
    g_second_thread_checkin = checkin(t);   /* hdr() reads this thread's own tid */
    return NULL;
}

static const char* word(int code) { static char b[32]; if (code == NOREPLY) return "noreply"; snprintf(b, sizeof b, "%d", code); return b; }

static int alive(void) { int s = sock_new(); int c = checkin(s); close(s); return c; }

int main(int argc, char** argv)
{
    if (argc < 3) return 2;
    const char* scenario = argv[1];
    srv.sun_family = AF_UNIX;
    snprintf(srv.sun_path, sizeof srv.sun_path, "%s/.darlingserver.sock", argv[2]);
    srvlen = sizeof srv;
    prctl(PR_SET_PTRACER, PR_SET_PTRACER_ANY);   /* the server reads this process's memory for the state pointers */
    int s = sock_new();
    int e = checkin(s);
    printf("ROW checkin=%s\n", word(e));
    if (e != 0) return 3;

    if (strcmp(scenario, "interrupt_exit") == 0) {
        for (int i = 1; i <= 2; i++) {
            dserver_rpc_call_interrupt_exit_t c;
            memset(&c, 0, sizeof c);
            hdr(&c.header, dserver_callnum_interrupt_exit);
            char reply[64];
            int code = call(s, &c, sizeof c, reply, sizeof reply);
            usleep(300000);   /* a fault after the reply takes the server down a moment later */
            int a = alive();
            printf("ROW exit%d=%s alive_after=%s\n", i, word(code), word(a));
            if (code != 0 || a != 0) { printf("VERDICT interrupt_exit FAIL (the server does not survive an unmatched interrupt exit)\n"); return 1; }
        }
        printf("VERDICT interrupt_exit PASS\n");
        return 0;
    }

    if (strcmp(scenario, "sigprocess") == 0) {
        void* st = mmap(NULL, 8192, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS, -1, 0);
        void* fs = (char*)st + 4096;
        dserver_rpc_call_sigprocess_t c;
        memset(&c, 0, sizeof c);
        hdr(&c.header, dserver_callnum_sigprocess);
        c.body.bsd_signal_number = 15;
        c.body.linux_signal_number = 15;
        c.body.sender_pid = getpid();
        c.body.code = 0;   /* SI_USER */
        c.body.signal_address = 0;
        c.body.thread_state = (uint64_t)(uintptr_t)st;
        c.body.float_state = (uint64_t)(uintptr_t)fs;
        dserver_rpc_reply_sigprocess_t r;
        memset(&r, 0, sizeof r);
        int code = call(s, &c, sizeof c, &r, sizeof r);
        usleep(300000);
        int a = alive();
        printf("ROW sigprocess=%s alive_after=%s\n", word(code), word(a));
        if (code != 0 || a != 0) { printf("VERDICT sigprocess FAIL (a signal with no interrupt context is refused or kills the server)\n"); return 1; }
        printf("VERDICT sigprocess PASS\n");
        return 0;
    }

    if (strcmp(scenario, "retval") == 0) {
        /* trap 1 writes a return value: an uncontended mutexwait answers the sequence word */
        uint64_t mutex_word[2] = { 0, 0 };
        dserver_rpc_call_psynch_mutexwait_t w;
        memset(&w, 0, sizeof w);
        hdr(&w.header, dserver_callnum_psynch_mutexwait);
        w.body.mutex = (uint64_t)(uintptr_t)mutex_word;
        w.body.mgen = 0x100u;
        w.body.ugen = 0;
        w.body.tid = (uint64_t)syscall(SYS_gettid);
        w.body.flags = 0;
        dserver_rpc_reply_psynch_mutexwait_t rw;
        memset(&rw, 0, sizeof rw);
        int c1 = call(s, &w, sizeof w, &rw, sizeof rw);
        printf("ROW mutexwait=%s retval=%u\n", word(c1), c1 == 0 ? rw.body.retval : 0u);
        /* trap 2 writes none */
        uint64_t cv[2] = { 0, 0 };
        dserver_rpc_call_psynch_cvclrprepost_t k;
        memset(&k, 0, sizeof k);
        hdr(&k.header, dserver_callnum_psynch_cvclrprepost);
        k.body.cv = (uint64_t)(uintptr_t)cv;
        dserver_rpc_reply_psynch_cvclrprepost_t rk;
        memset(&rk, 0, sizeof rk);
        rk.body.retval = 0xdeadbeef;
        int c2 = call(s, &k, sizeof k, &rk, sizeof rk);
        printf("ROW cvclrprepost=%s retval=%u\n", word(c2), c2 == 0 ? rk.body.retval : 0u);
        if (c1 != 0 || c2 != 0) { printf("VERDICT retval INCONCLUSIVE (a trap was refused)\n"); return 0; }
        if (rw.body.retval == 0) { printf("VERDICT retval INCONCLUSIVE (the first trap wrote no non-zero value)\n"); return 0; }
        if (rk.body.retval != 0) { printf("VERDICT retval FAIL (the second trap answered the first one's value)\n"); return 1; }
        printf("VERDICT retval PASS\n");
        return 0;
    }

    if (strcmp(scenario, "exec_checkin") == 0) {
        /* the old image announces an exec: checkout with the exec pipe (server end read, our end closed on success) */
        int p[2];
        if (pipe2(p, O_CLOEXEC) != 0) { perror("pipe2"); return 2; }
        dserver_rpc_call_checkout_t k;
        memset(&k, 0, sizeof k);
        hdr(&k.header, dserver_callnum_checkout);
        k.body.exec_listener_pipe = 0;
        k.body.executing_macho = true;
        char reply[64];
        int co = call_fd(s, &k, sizeof k, reply, sizeof reply, p[0]);
        close(p[0]);
        printf("ROW checkout=%s\n", word(co));
        /* the new image's main thread checks in BEFORE the server handles the pipe's hang-up (our end is still open) */
        int s2 = sock_new();
        int main_checkin = checkin(s2);
        printf("ROW main_checkin=%s\n", word(main_checkin));
        /* the hang-up arrives now: the exec is complete */
        close(p[1]);
        usleep(500000);
        /* the new image's first extra thread checks in */
        pthread_t th;
        pthread_create(&th, NULL, second_thread, NULL);
        pthread_join(th, NULL);
        printf("ROW second_thread_checkin=%s\n", word(g_second_thread_checkin));
        int a = alive();
        printf("ROW alive_after=%s\n", word(a));
        if (co != 0 || main_checkin != 0) { printf("VERDICT exec_checkin INCONCLUSIVE (the exec could not be staged: checkout=%s main_checkin=%s)\n", word(co), word(main_checkin)); return 0; }
        if (g_second_thread_checkin != 0) { printf("VERDICT exec_checkin FAIL (the new image's second thread got no answer to its check-in)\n"); return 1; }
        printf("VERDICT exec_checkin PASS\n");
        return 0;
    }
    fprintf(stderr, "unknown scenario %s\n", scenario);
    return 2;
}
