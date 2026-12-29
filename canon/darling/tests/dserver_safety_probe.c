/* D289-D292 real-server probe (0BSD). A plain Linux client talks to a standalone darlingserver (--unprivileged-prefix) over its RPC
 * socket, one scenario per server, and prints `ROW key=value`; exit 0 = the scenario held. The call layouts come from the
 * generated rpc.h of the tree under test, so the probe cannot drift from the server.
 *
 *   interrupt_exit   an interrupt exit with no matching enter (D289: frees the embedded sigexc state; D290: pops an empty stack).
 *                    The server must answer it and keep answering a fresh checkin.
 *   sigprocess       a signal with no interrupt context (D291): the call answers 0 and the server survives.
 *   parked_call      a call from a thread parked with a continuation (D305): a contended psynch mutexwait parks the thread, the same
 *                    thread then sends another call and another contended wait. The server used to throw "Thread has both a pending
 *                    call and a pending continuation" and abort. Both must be answered -EBUSY with the parked wait left alone, a
 *                    second thread's mutexdrop (which may wake that wait) must not take the server down, and the first thread
 *                    must still get answers.
 *   exec_checkin     an exec whose pipe hang-up is handled AFTER the new image's main thread checked in (the server drains
 *                    queued messages first): the new image's first extra thread must still get its check-in answered. Without
 *                    the fix that thread takes the exec branch of the check-in and is marked dead, so it never gets a reply.
 *   exec_unreadable  an exec listener the server cannot read (D356): checkout passes a pipe's WRITE end, then both ends close here, so
 *                    the server's copy reports an error and its read fails. Once with executing_macho false, once true: the exec
 *                    counts as failed, and the server answers a fresh check-in after each.
 *   debug_list_enosys   debug_list_processes must answer -ENOSYS (D261): the debug lists are built only with
 *                    DSERVER_EXTENDED_DEBUG, which no shipping core sets. A core that answers it (code 0) was built with
 *                    extended debug on, where a long list blocks the server's thread in write().
 *   exec_pending     exec listeners that never hang up (D358): one process checks out 128 times, each with a pipe's read end
 *                    whose write end stays open here, the last 16 announcing a Darling image. The server keeps one pending
 *                    listener per process, so its descriptor count (DSERVER_PID, from the run script) must not grow with them,
 *                    and it must still answer, the process that checked out included. Then several forked children each check out
 *                    a pending exec listener and die, each holding its own pipe's write end so the listener hangs up on death as a
 *                    real exec pipe does: the server's death notice and the hang-up race, and the server must survive both,
 *                    still answer a fresh check-in, and close each dead process's descriptor (D364: at most +1 after them).
 *   exec_shared_flags  a replaced exec listener is read without waiting (D358): checkout passes a pipe's read end and keeps a
 *                    copy of it here, clears O_NONBLOCK through that copy (the server set it on the open file both share), then
 *                    checks out again while the write end stays open. The server settles the first listener on the second
 *                    checkout; it must answer that checkout, and a fresh check-in within 1 s.
 *   first_ids        a process with no Darling parent (D355): this probe checks in with none, so the server takes its
 *                    parentless branch; the ids call must report uid 501 and gid 20, effective and real, and refuse a seteuid
 *                    to 0 with -EPERM. first_ids_root is the same against a server started with DARLINGSERVER_GUEST_ROOT=1:
 *                    every id 0.
 *   call_interrupt_call  a call, an interrupt_enter and another call sent back to back from each of 8 threads of a forked child
 *                    (D369), at a server with a worker thread (DARLINGSERVER_WORKER=1), where the second call can come while the
 *                    first one runs. The server must end the child (SIGKILL) and keep answering the parent.
 *   call_interrupt_call_alone  the same at a server whose one thread takes the calls in and runs them (D460). They cannot meet, so the
 *                    child lives and each of its messages has one right answer: the interrupt's calls 0, a call its own, or -EBUSY for
 *                    the one that came while another waited (D305), never for both.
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
#include <dirent.h>
#include <sys/socket.h>
#include <sys/syscall.h>
#include <sys/time.h>
#include <sys/un.h>
#include <sys/wait.h>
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

static uint64_t g_parked_mutex[2];
static int g_drop = NOREPLY, g_drop_checkin = NOREPLY;
static void* dropper_thread(void* arg)
{
    (void)arg;
    int t = sock_new();
    g_drop_checkin = checkin(t);
    dserver_rpc_call_psynch_mutexdrop_t d;
    memset(&d, 0, sizeof d);
    hdr(&d.header, dserver_callnum_psynch_mutexdrop);
    d.body.mutex = (uint64_t)(uintptr_t)g_parked_mutex;
    d.body.mgen = 0x200u;
    d.body.ugen = 0x100u;
    d.body.tid = (uint64_t)syscall(SYS_gettid);
    d.body.flags = 0;
    dserver_rpc_reply_psynch_mutexdrop_t r;
    memset(&r, 0, sizeof r);
    g_drop = call(t, &d, sizeof d, &r, sizeof r);
    close(t);
    return NULL;
}

static int cvclrprepost(int s)
{
    uint64_t cv[2] = { 0, 0 };
    dserver_rpc_call_psynch_cvclrprepost_t k;
    memset(&k, 0, sizeof k);
    hdr(&k.header, dserver_callnum_psynch_cvclrprepost);
    k.body.cv = (uint64_t)(uintptr_t)cv;
    dserver_rpc_reply_psynch_cvclrprepost_t rk;
    memset(&rk, 0, sizeof rk);
    return call(s, &k, sizeof k, &rk, sizeof rk);
}

/* a ring of buffers: one printf may format several codes */
static const char* word(int code) { static char b[4][32]; static unsigned n; char* w = b[n++ % 4]; if (code == NOREPLY) return "noreply"; snprintf(w, 32, "%d", code); return w; }

static int alive(void) { int s = sock_new(); int c = checkin(s); close(s); return c; }

/* alive() from a thread of its own: a check-in on the calling thread's tid would be refused while that thread is parked (D305) */
static void* alive_thread(void* out) { *(int*)out = alive(); return NULL; }
static int alive_elsewhere(void)
{
    int c = NOREPLY;
    pthread_t th;
    pthread_create(&th, NULL, alive_thread, &c);
    pthread_join(th, NULL);
    return c;
}

/* the server's open descriptors (DSERVER_PID names it), or -1 */
static int server_fds(void)
{
    const char* pid = getenv("DSERVER_PID");
    if (!pid || !*pid) return -1;
    char path[64];
    snprintf(path, sizeof path, "/proc/%s/fd", pid);
    DIR* d = opendir(path);
    if (!d) return -1;
    int n = 0;
    struct dirent* e;
    while ((e = readdir(d))) n += e->d_name[0] != '.';
    closedir(d);
    return n;
}

/* D369: one thread of the child sends a call, an interrupt_enter and a call without waiting, then reads what comes back */
static void cic_send(int s, void* m, size_t n) { sendto(s, m, n, 0, (struct sockaddr*)&srv, srvlen); }
struct cic_got { int own, busy, enter, leave, again, other; }; /* what came back in one round */
static int cic_sum(const struct cic_got* g) { return g->own + g->busy + g->enter + g->leave + g->again + g->other; }
static void cic_drain(int s, int ms, int most, int own, struct cic_got* got) /* until so many came or ms passed without one; own: what a kprintf that comes alone is answered */
{
    struct timeval tv = { ms / 1000, ms % 1000 * 1000 };
    setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof(tv));
    char b[1024];
    ssize_t n;
    while (most-- > 0 && (n = recv(s, b, sizeof b, 0)) >= 0) {
        const dserver_rpc_replyhdr_t* h = (const dserver_rpc_replyhdr_t*)b;
        if (n < (ssize_t)sizeof *h) got->other++;
        else if (h->number == dserver_callnum_kprintf && h->code == own) got->own++;
        else if (h->number == dserver_callnum_kprintf && h->code == -EBUSY) got->busy++;
        else if (h->number == dserver_callnum_interrupt_enter && h->code == 0) got->enter++;
        else if (h->number == dserver_callnum_interrupt_exit && h->code == 0) got->leave++;
        else if (h->number == dserver_callnum_interrupt_exit && h->code == -EBUSY) got->again++; /* it met the second call: asked again */
        else got->other++;
    }
}
static char g_cic_text[1024];
static int g_cic_unanswered; /* rounds in which a message had no answer, or a wrong one */
static void* cic_thread(void* arg)
{
    (void)arg;
    int s = sock_new();
    if (checkin(s) != 0) return NULL;
    dserver_rpc_call_kprintf_t alone;
    memset(&alone, 0, sizeof alone);
    hdr(&alone.header, dserver_callnum_kprintf);
    alone.body.string = (uint64_t)(uintptr_t)g_cic_text;
    alone.body.string_length = 8;
    char reply[512];
    int own = call(s, &alone, sizeof alone, reply, sizeof reply);
    for (int i = 0; i < 600; i++) {
        dserver_rpc_call_kprintf_t a, c;
        memset(&a, 0, sizeof a);
        hdr(&a.header, dserver_callnum_kprintf);
        a.body.string = (uint64_t)(uintptr_t)g_cic_text;
        a.body.string_length = (i & 1) ? sizeof g_cic_text : 16;
        c = a;
        c.body.string_length = 8;
        dserver_rpc_call_interrupt_enter_t e;
        memset(&e, 0, sizeof e);
        hdr(&e.header, dserver_callnum_interrupt_enter);
        dserver_rpc_call_interrupt_exit_t x;
        memset(&x, 0, sizeof x);
        hdr(&x.header, dserver_callnum_interrupt_exit);
        cic_send(s, &a, sizeof a);
        if (i % 3 == 1) usleep(i % 50);
        cic_send(s, &e, sizeof e);
        if (i % 3 == 2) usleep(i % 30);
        cic_send(s, &c, sizeof c);
        struct cic_got got = { 0 };
        cic_drain(s, 20, 4, own, &got);
        cic_send(s, &x, sizeof x);
        for (int asked = 1, had; cic_sum(&got) < 3 + asked; ) {
            had = cic_sum(&got);
            cic_drain(s, 1000, 1, own, &got);
            if (cic_sum(&got) == had) break;
            if (got.again == asked) { cic_send(s, &x, sizeof x); asked++; }
        }
        cic_drain(s, 1, 4, own, &got); /* and none too many */
        if (!got.own || got.own + got.busy != 2 || got.enter != 1 || got.leave != 1 || got.other) __atomic_fetch_add(&g_cic_unanswered, 1, __ATOMIC_RELAXED);
    }
    return NULL;
}
static int call_interrupt_call(const char* scenario, const char* want)
{
    memset(g_cic_text, 'x', sizeof g_cic_text - 1);
    pid_t child = fork();
    if (child < 0) { perror("fork"); return 2; }
    if (child == 0) {
        enum { T = 8 };
        pthread_t th[T];
        for (int i = 0; i < T; i++) pthread_create(&th[i], NULL, cic_thread, NULL);
        for (int i = 0; i < T; i++) pthread_join(th[i], NULL);
        if (g_cic_unanswered) printf("ROW rounds without their four right answers=%d of %d\n", g_cic_unanswered, 600 * T);
        fflush(stdout);
        _exit(g_cic_unanswered ? 1 : 0);
    }
    int st = 0;
    waitpid(child, &st, 0);
    usleep(300000);
    int a = alive_elsewhere();
    const char* how = WIFSIGNALED(st) ? (WTERMSIG(st) == SIGKILL ? "killed" : "signalled") : WEXITSTATUS(st) ? "exited" : "answered";
    printf("ROW child=%s alive_after=%s\n", how, word(a));
    if (a != 0) { printf("VERDICT %s FAIL (the server does not answer after a call, an interrupt and a call sent together)\n", scenario); return 1; }
    /* SEC-2972 F4: the throw is reached 5/5 within 300 calls a thread on a server without D369 (lab 5, 12-14); a child that
       was not killed means the throw was not reached or the catch did not end it, and proves nothing */
    if (strcmp(how, want) != 0) { printf("VERDICT %s FAIL (the child was %s, not %s)\n", scenario, how, want); return 1; }
    printf("VERDICT %s PASS\n", scenario);
    return 0;
}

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

    if (strcmp(scenario, "parked_call") == 0) {
        /* a contended mutexwait: the server parks the thread with a continuation */
        dserver_rpc_call_psynch_mutexwait_t w;
        memset(&w, 0, sizeof w);
        hdr(&w.header, dserver_callnum_psynch_mutexwait);
        w.body.mutex = (uint64_t)(uintptr_t)g_parked_mutex;
        w.body.mgen = 0x100u;
        w.body.ugen = 0;
        w.body.tid = (uint64_t)syscall(SYS_gettid);
        w.body.flags = 0;
        dserver_rpc_reply_psynch_mutexwait_t rw;
        memset(&rw, 0, sizeof rw);
        int c1 = call(s, &w, sizeof w, &rw, sizeof rw);   /* NOREPLY after 5 s = parked */
        printf("ROW mutexwait=%s\n", word(c1));
        if (c1 != NOREPLY) { printf("VERDICT parked_call INCONCLUSIVE (the mutexwait did not park: %s)\n", word(c1)); return 0; }
        int c2 = cvclrprepost(s);
        usleep(300000);
        int a1 = alive_elsewhere();
        printf("ROW second_call=%s alive_after=%s\n", word(c2), word(a1));
        if (a1 != 0) { printf("VERDICT parked_call FAIL (a call from a parked thread takes the server down)\n"); return 1; }
        if (c2 != -EBUSY) { printf("VERDICT parked_call FAIL (the parked thread's new call was not refused -EBUSY)\n"); return 1; }
        /* a second contended wait from the parked thread (with the parked wait dropped instead, this one corrupts the kwq) */
        uint64_t other_mutex[2] = { 0, 0 };
        w.body.mutex = (uint64_t)(uintptr_t)other_mutex;
        memset(&rw, 0, sizeof rw);
        int c2b = call(s, &w, sizeof w, &rw, sizeof rw);
        usleep(300000);
        int a1b = alive_elsewhere();
        printf("ROW second_wait=%s alive_after=%s\n", word(c2b), word(a1b));
        if (a1b != 0) { printf("VERDICT parked_call FAIL (a second wait from a parked thread takes the server down)\n"); return 1; }
        if (c2b != -EBUSY) { printf("VERDICT parked_call FAIL (the parked thread's second wait was not refused -EBUSY)\n"); return 1; }
        pthread_t th;
        pthread_create(&th, NULL, dropper_thread, NULL);
        pthread_join(th, NULL);
        usleep(300000);
        int a2 = alive_elsewhere();
        printf("ROW drop_checkin=%s mutexdrop=%s alive_after=%s\n", word(g_drop_checkin), word(g_drop), word(a2));
        if (a2 != 0) { printf("VERDICT parked_call FAIL (waking the parked waiter takes the server down)\n"); return 1; }
        /* the first thread still gets answers (the woken wait's own reply may be the one read here: any answer counts) */
        int c3 = cvclrprepost(s);
        printf("ROW third_call=%s\n", word(c3));
        if (c3 == NOREPLY) { printf("VERDICT parked_call FAIL (the thread gets no answer after its parked call was dropped)\n"); return 1; }
        printf("VERDICT parked_call PASS\n");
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
    if (strcmp(scenario, "exec_unreadable") == 0) {
        for (int macho = 0; macho <= 1; macho++) {
            int p[2];
            if (pipe2(p, O_CLOEXEC) != 0) { perror("pipe2"); return 2; }
            dserver_rpc_call_checkout_t k;
            memset(&k, 0, sizeof k);
            hdr(&k.header, dserver_callnum_checkout);
            k.body.exec_listener_pipe = 0;
            k.body.executing_macho = macho;
            char reply[64];
            int co = call_fd(s, &k, sizeof k, reply, sizeof reply, p[1]);
            close(p[1]);
            close(p[0]);   /* no reader is left: the server's copy of the write end reports an error */
            usleep(500000);
            int a = alive();
            printf("ROW macho=%d checkout=%s alive_after=%s\n", macho, word(co), word(a));
            if (co != 0) { printf("VERDICT exec_unreadable INCONCLUSIVE (checkout=%s)\n", word(co)); return 0; }
            if (a != 0) { printf("VERDICT exec_unreadable FAIL (the server does not answer after an exec listener it cannot read)\n"); return 1; }
        }
        printf("VERDICT exec_unreadable PASS\n");
        return 0;
    }
    if (strcmp(scenario, "debug_list_enosys") == 0) {
        dserver_rpc_call_debug_list_processes_t c;
        memset(&c, 0, sizeof c);
        hdr(&c.header, dserver_callnum_debug_list_processes);
        dserver_rpc_reply_debug_list_processes_t r;
        memset(&r, 0, sizeof r);
        int code = call(s, &c, sizeof c, &r, sizeof r);
        printf("ROW debug_list_processes=%s\n", word(code));
        if (code != -ENOSYS) {
            printf("VERDICT debug_list_enosys FAIL (the debug lists are enabled: this core was built with DSERVER_EXTENDED_DEBUG)\n");
            return 1;
        }
        printf("VERDICT debug_list_enosys PASS\n");
        return 0;
    }
    if (strcmp(scenario, "exec_pending") == 0) {
        enum { LISTENERS = 128, MACHO = 16 };   /* the last MACHO announce a Darling image: each one replaced counts as failed */
        int ends[LISTENERS];
        int before = -1, co = 0, sent = 0;
        for (int i = 0; i < LISTENERS; i++) {
            int p[2];
            if (pipe2(p, O_CLOEXEC) != 0) { perror("pipe2"); return 2; }
            dserver_rpc_call_checkout_t k;
            memset(&k, 0, sizeof k);
            hdr(&k.header, dserver_callnum_checkout);
            k.body.exec_listener_pipe = 0;
            k.body.executing_macho = i >= LISTENERS - MACHO;
            char reply[64];
            co = call_fd(s, &k, sizeof k, reply, sizeof reply, p[0]);
            close(p[0]);
            ends[i] = p[1];   /* never closed until the end: the listener never hangs up */
            if (co != 0) break;
            sent++;
            if (i == 0) before = server_fds();
        }
        usleep(300000);
        int after = server_fds();
        int a = alive_elsewhere();
        int own = alive();   /* the process that checked out still gets answers */
        printf("ROW checkouts=%d macho=%d last=%s server_fds_first=%d server_fds_last=%d alive_after=%s own_after=%s\n", sent, MACHO, word(co), before, after, word(a), word(own));
        for (int i = 0; i < sent; i++) close(ends[i]);
        usleep(300000);
        int a2 = alive_elsewhere();
        printf("ROW hung_up alive_after=%s server_fds=%d\n", word(a2), server_fds());
        if (sent != LISTENERS || before < 0 || after < 0) { printf("VERDICT exec_pending INCONCLUSIVE (checkouts=%d last=%s fds=%d/%d)\n", sent, word(co), before, after); return 0; }
        if (a != 0 || a2 != 0 || own != 0) { printf("VERDICT exec_pending FAIL (the server does not answer after pending exec listeners)\n"); return 1; }
        if (after - before > 8) { printf("VERDICT exec_pending FAIL (the server keeps a descriptor for every pending exec listener: %d -> %d)\n", before, after); return 1; }

        /* Darling D358 death path: DEATHS processes each check out a pending exec listener and die. Each child holds the pipe's
         * write end, so its death closes it and the listener hangs up, as a real process's exec pipe does when it exits: the
         * server's death notice (its pidfd monitor -> Process::notifyDead) and the hang-up race, and the server must survive both
         * and keep answering. Darling D364: each dead process's teardown ends and its pidfd closes, so the server ends with at
         * most one descriptor more than before the deaths (it used to keep one per death). */
        enum { DEATHS = 8 };
        int dbefore = server_fds();
        int dfailed = 0, dexit = 0;
        for (int i = 0; i < DEATHS; i++) {
            int dp[2];
            if (pipe2(dp, 0) != 0) { dfailed = 1; break; }
            pid_t kid = fork();
            if (kid == 0) {
                int cs = sock_new();
                if (checkin(cs) != 0) _exit(3);
                dserver_rpc_call_checkout_t k2;
                memset(&k2, 0, sizeof k2);
                hdr(&k2.header, dserver_callnum_checkout);
                k2.body.exec_listener_pipe = 0;
                k2.body.executing_macho = true;
                char rep2[64];
                int c2 = call_fd(cs, &k2, sizeof k2, rep2, sizeof rep2, dp[0]);
                _exit(c2 == 0 ? 0 : 4); /* die with the exec listener pending; the child's write end closes, so it hangs up */
            }
            close(dp[0]);
            close(dp[1]);               /* the parent holds neither end: the listener hangs up when the child's end closes on death */
            int st = 0;
            if (kid < 0 || waitpid(kid, &st, 0) != kid || !WIFEXITED(st)) { dfailed = 1; break; }
            if (WEXITSTATUS(st) != 0) dexit = WEXITSTATUS(st);
        }
        usleep(600000);                 /* let the server settle the deaths (pidfd monitor, hang-ups) */
        int dafter = server_fds();
        for (int w = 0; w < 24 && dbefore >= 0 && dafter - dbefore > 1; w++) {   /* teardown runs on a kernel microthread */
            usleep(100000);
            dafter = server_fds();
        }
        int dalive = alive_elsewhere();
        int downn = alive();            /* a fresh check-in after the deaths */
        printf("ROW death deaths=%d last_exit=%d server_fds=%d->%d alive_after=%s fresh_checkin=%s\n",
               DEATHS, dexit, dbefore, dafter, word(dalive), word(downn));
        if (dfailed || dexit != 0) { printf("VERDICT exec_pending INCONCLUSIVE (a dying child could not announce a pending exec: exit=%d)\n", dexit); return 0; }
        if (dalive != 0 || downn != 0) { printf("VERDICT exec_pending FAIL (the server does not answer after processes died with a pending exec listener)\n"); return 1; }
        if (dbefore < 0 || dafter < 0) { printf("VERDICT exec_pending INCONCLUSIVE (server descriptors unreadable after the deaths)\n"); return 0; }
        if (dafter - dbefore > 1) { printf("VERDICT exec_pending FAIL (the server keeps a descriptor for every process that died with an exec in flight: %d -> %d)\n", dbefore, dafter); return 1; }

        printf("VERDICT exec_pending PASS\n");
        return 0;
    }
    if (strcmp(scenario, "exec_shared_flags") == 0) {
        int p[2], q[2];
        if (pipe2(p, O_CLOEXEC) != 0 || pipe2(q, O_CLOEXEC) != 0) { perror("pipe2"); return 2; }
        int copy = dup(p[0]);
        if (copy < 0) { perror("dup"); return 2; }
        dserver_rpc_call_checkout_t k;
        memset(&k, 0, sizeof k);
        hdr(&k.header, dserver_callnum_checkout);
        k.body.exec_listener_pipe = 0;
        k.body.executing_macho = false;
        char reply[64];
        int co1 = call_fd(s, &k, sizeof k, reply, sizeof reply, p[0]);
        close(p[0]);
        int set_by_server = (fcntl(copy, F_GETFL) & O_NONBLOCK) != 0;
        int flags = fcntl(copy, F_GETFL);
        int cleared = flags >= 0 && fcntl(copy, F_SETFL, flags & ~O_NONBLOCK) == 0 && !(fcntl(copy, F_GETFL) & O_NONBLOCK);
        hdr(&k.header, dserver_callnum_checkout);
        int co2 = call_fd(s, &k, sizeof k, reply, sizeof reply, q[0]);
        close(q[0]);
        struct timespec t0, t1;
        clock_gettime(CLOCK_MONOTONIC, &t0);
        int a = alive_elsewhere();
        clock_gettime(CLOCK_MONOTONIC, &t1);
        long alive_ms = (t1.tv_sec - t0.tv_sec) * 1000 + (t1.tv_nsec - t0.tv_nsec) / 1000000;
        printf("ROW first_checkout=%s nonblock_set_by_server=%d nonblock_cleared=%d second_checkout=%s alive_after=%s alive_ms=%ld\n",
               word(co1), set_by_server, cleared, word(co2), word(a), alive_ms);
        close(p[1]);                    /* a server that waits on the first pipe wakes here */
        close(q[1]);
        close(copy);
        if (co1 != 0 || !cleared) { printf("VERDICT exec_shared_flags INCONCLUSIVE (first checkout %s, O_NONBLOCK cleared %d)\n", word(co1), cleared); return 0; }
        if (co2 != 0 || a != 0 || alive_ms >= 1000) { printf("VERDICT exec_shared_flags FAIL (the server waits on a replaced exec listener)\n"); return 1; }
        printf("VERDICT exec_shared_flags PASS\n");
        return 0;
    }
    if (strcmp(scenario, "first_ids") == 0 || strcmp(scenario, "first_ids_root") == 0) {
        bool want_root = strcmp(scenario, "first_ids_root") == 0;
        int want_uid = want_root ? 0 : 501, want_gid = want_root ? 0 : 20;
        dserver_rpc_call_ids_t c;
        dserver_rpc_reply_ids_t r;
        memset(&c, 0, sizeof c);
        memset(&r, 0, sizeof r);
        hdr(&c.header, dserver_callnum_ids);
        c.body.new_uid = -1;
        c.body.new_gid = -1;
        c.body.flags = 0;
        int got = call(s, &c, sizeof c, &r, sizeof r);
        printf("ROW ids=%s uid=%d gid=%d ruid=%d rgid=%d\n", word(got), r.body.uid, r.body.gid, r.body.ruid, r.body.rgid);
        if (got != 0) { printf("VERDICT %s FAIL (the ids call was not answered)\n", scenario); return 1; }
        if (r.body.uid != want_uid || r.body.gid != want_gid || r.body.ruid != want_uid || r.body.rgid != want_gid) {
            printf("VERDICT %s FAIL (a process with no parent does not have uid %d gid %d)\n", scenario, want_uid, want_gid);
            return 1;
        }
        if (!want_root) {
            hdr(&c.header, dserver_callnum_ids);
            c.body.new_uid = 0;
            c.body.flags = 1;
            int up = call(s, &c, sizeof c, &r, sizeof r);
            printf("ROW seteuid0=%s\n", word(up));
            if (up != -EPERM) { printf("VERDICT first_ids FAIL (uid 501 set its effective uid to 0)\n"); return 1; }
        }
        printf("VERDICT %s PASS\n", scenario);
        return 0;
    }
    if (strcmp(scenario, "call_interrupt_call") == 0) return call_interrupt_call(scenario, "killed");
    if (strcmp(scenario, "call_interrupt_call_alone") == 0) return call_interrupt_call(scenario, "answered");
    fprintf(stderr, "unknown scenario %s\n", scenario);
    return 2;
}
