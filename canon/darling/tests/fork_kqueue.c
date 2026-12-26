/* D390 guest probe: a forked child has nothing of its parent's kqueues, and nothing the child does reaches them.
 * XNU makes every kqueue close-on-fork and close-on-exec (bsd/kern/kern_event.c, kqueue_internal()). Here a kqueue is a Linux epoll
 * set, which parent and child share after a fork: a child that closed its copy of a watched descriptor took the parent's registration
 * out of it, and the parent was never told anything about that descriptor again. A close() in the child could also wait for ever for a
 * lock that another thread of the parent held at the fork.
 * Needs no network. Exits 0 when every check holds. With an argument it is its own helper program (see spawned()). */
#include <dispatch/dispatch.h>
#include <errno.h>
#include <fcntl.h>
#include <mach-o/dyld.h>
#include <mach/mach.h>
#include <poll.h>
#include <pthread.h>
#include <signal.h>
#include <spawn.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/event.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define FILTER_SOCK (-13) /* XNU's bsd/sys/event.h, PRIVATE */
#define TOP 1024          /* the numbers a child looks at */
extern char **environ;
static int failed;

static void row(const char *name, bool ok, const char *detail)
{
    printf("ROW %-62s %s %s\n", name, ok ? "ok" : "FAIL", detail);
    fflush(stdout);
    failed += !ok;
}

static double now(void) { return (double)clock_gettime_nsec_np(CLOCK_MONOTONIC_RAW) / 1e9; }
static void pause_ms(int ms) { usleep((useconds_t)ms * 1000); }
static bool is_open(int fd) { return fcntl(fd, F_GETFD) >= 0; }

static int open_numbers(void)
{
    int n = 0;
    for (int fd = 3; fd < TOP; fd++)
        n += is_open(fd);
    return n;
}

/* runs a child that does WHAT, for at most SECONDS -> its exit status, -1 when it hung (and is killed), -2 when it died of a signal */
static int in_child(int (*what)(void *), void *arg, double seconds)
{
    fflush(stdout);
    pid_t child = fork();
    if (!child)
        _exit(what(arg));
    int status = -1;
    double from = now();
    pid_t got;
    while ((got = waitpid(child, &status, WNOHANG)) == 0 && now() - from < seconds)
        pause_ms(2);
    if (got == child)
        return WIFEXITED(status) ? WEXITSTATUS(status) : -2;
    kill(child, SIGKILL);
    waitpid(child, &status, 0);
    return -1;
}

static int add(int kq, uintptr_t ident, int filter, int flags, unsigned notes, intptr_t data)
{
    struct kevent k;
    EV_SET(&k, ident, filter, EV_ADD | flags, notes, data, NULL);
    return kevent(kq, &k, 1, NULL, 0, NULL) ? errno : 0;
}

/* waits until KQ says something of IDENT and FILTER -> whether it did */
static bool told(int kq, uintptr_t ident, int filter, double seconds)
{
    double until = now() + seconds;
    struct kevent k;
    while (now() < until)
        if (kevent(kq, NULL, 0, &k, 1, &(struct timespec){ 0, 50000000 }) == 1 && k.ident == ident && k.filter == filter)
            return true;
    return false;
}

static int closes_one(void *arg) { return close(*(int *)arg) ? errno : 0; }
static int closes_all(void *arg)
{
    (void)arg;
    for (int fd = 3; fd < TOP; fd++)
        close(fd);
    return 0;
}

/* ---- the child closes one descriptor the parent watches, and nothing else */
static void one_descriptor(void)
{
    char detail[200];
    int p[2], s[2], kq = kqueue(), exit1, exit2;
    pipe(p), socketpair(AF_UNIX, SOCK_STREAM, 0, s);
    add(kq, (uintptr_t)p[0], EVFILT_READ, EV_CLEAR, 0, 0);
    exit1 = in_child(closes_one, &p[0], 3);
    write(p[1], "x", 1);
    bool read_told = told(kq, (uintptr_t)p[0], EVFILT_READ, 1);

    /* full, so that "can be written" is still to come */
    char block[4096] = { 0 };
    fcntl(s[0], F_SETFL, O_NONBLOCK), fcntl(s[1], F_SETFL, O_NONBLOCK);
    while (write(s[0], block, sizeof(block)) > 0);
    add(kq, (uintptr_t)s[0], EVFILT_WRITE, EV_CLEAR, 0, 0);
    bool early = told(kq, (uintptr_t)s[0], EVFILT_WRITE, 0.1);
    exit2 = in_child(closes_one, &s[0], 3);
    while (read(s[1], block, sizeof(block)) > 0);
    bool write_told = told(kq, (uintptr_t)s[0], EVFILT_WRITE, 1);
    snprintf(detail, sizeof(detail), "children %d %d, told: read %d, write %d (before %d)", exit1, exit2, read_told, write_told, early);
    row("the child closes a watched descriptor, the parent is still told", !exit1 && !exit2 && read_told && write_told && !early, detail);
    close(p[0]), close(p[1]), close(s[0]), close(s[1]), close(kq);
}

/* ---- the child closes every descriptor, as a daemon does. All kinds of events of the parent go on. */
static void all_descriptors(void)
{
    char detail[260], path[] = "/tmp/fork_kqueue.XXXXXX";
    int kq = kqueue(), p[2], s[2], file = mkstemp(path);
    mach_port_t port = MACH_PORT_NULL;
    unlink(path);
    pipe(p), socketpair(AF_UNIX, SOCK_STREAM, 0, s);
    mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_RECEIVE, &port);
    mach_port_insert_right(mach_task_self(), port, port, MACH_MSG_TYPE_MAKE_SEND);
    signal(SIGUSR1, SIG_IGN);
    int bad = add(kq, (uintptr_t)p[0], EVFILT_READ, EV_CLEAR, 0, 0) | add(kq, (uintptr_t)s[0], FILTER_SOCK, EV_CLEAR, 0x2, 0) |
        add(kq, (uintptr_t)file, EVFILT_VNODE, EV_CLEAR, NOTE_WRITE, 0) | add(kq, 7, EVFILT_USER, EV_CLEAR, 0, 0) |
        add(kq, 8, EVFILT_TIMER, EV_ONESHOT, 0, 700) | add(kq, SIGUSR1, EVFILT_SIGNAL, EV_CLEAR, 0, 0) |
        add(kq, port, EVFILT_MACHPORT, EV_CLEAR, 0, 0);
    int child = in_child(closes_all, NULL, 5);
    struct kevent k;
    mach_msg_header_t message = { .msgh_bits = MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND, 0), .msgh_size = sizeof(message), .msgh_remote_port = port };
    write(p[1], "x", 1), write(file, "x", 1), shutdown(s[1], SHUT_WR), kill(getpid(), SIGUSR1);
    EV_SET(&k, 7, EVFILT_USER, 0, NOTE_TRIGGER, 0, NULL);
    kevent(kq, &k, 1, NULL, 0, NULL);
    mach_msg(&message, MACH_SEND_MSG | MACH_SEND_TIMEOUT, sizeof(message), 0, MACH_PORT_NULL, 100, MACH_PORT_NULL);
    unsigned got = 0;
    for (double until = now() + 2; got != 0x7f && now() < until;) {
        if (kevent(kq, NULL, 0, &k, 1, &(struct timespec){ 0, 50000000 }) != 1)
            continue;
        got |= k.filter == EVFILT_READ ? 1 : k.filter == FILTER_SOCK ? 2 : k.filter == EVFILT_VNODE ? 4 : k.filter == EVFILT_USER ? 8 :
            k.filter == EVFILT_TIMER ? 16 : k.filter == EVFILT_SIGNAL ? 32 : k.filter == EVFILT_MACHPORT ? 64 : 0;
    }
    snprintf(detail, sizeof(detail), "child %d, added %d, told: read %d socket %d file %d user %d timer %d signal %d port %d", child, bad,
        got & 1, got >> 1 & 1, got >> 2 & 1, got >> 3 & 1, got >> 4 & 1, got >> 5 & 1, got >> 6 & 1);
    row("the child closes everything, all kinds of events go on", !child && !bad && got == 0x7f, detail);
    mach_port_mod_refs(mach_task_self(), port, MACH_PORT_RIGHT_RECEIVE, -1);
    close(p[0]), close(p[1]), close(s[0]), close(s[1]), close(file), close(kq);
}

/* ---- the same with a dispatch source, which is what programs use */
static void dispatch_source(void)
{
    char detail[200];
    int p[2];
    pipe(p);
    fcntl(p[0], F_SETFL, O_NONBLOCK);
    dispatch_queue_t queue = dispatch_queue_create("fork", NULL);
    dispatch_semaphore_t seen = dispatch_semaphore_create(0), gone = dispatch_semaphore_create(0);
    dispatch_source_t source = dispatch_source_create(DISPATCH_SOURCE_TYPE_READ, (uintptr_t)p[0], 0, queue);
    int from = p[0];
    dispatch_source_set_event_handler(source, ^{ char b[8]; read(from, b, sizeof(b)); dispatch_semaphore_signal(seen); });
    dispatch_source_set_cancel_handler(source, ^{ dispatch_semaphore_signal(gone); });
    dispatch_resume(source);
    write(p[1], "1", 1);
    long before = dispatch_semaphore_wait(seen, dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC));
    pause_ms(50);
    int child = in_child(closes_all, NULL, 5);
    write(p[1], "2", 1);
    long after = dispatch_semaphore_wait(seen, dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC));
    dispatch_source_cancel(source);
    long ended = dispatch_semaphore_wait(gone, dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC));
    snprintf(detail, sizeof(detail), "child %d, told before %d, after %d, ended %d", child, !before, !after, !ended);
    row("a dispatch source goes on after a child closed everything", !child && !before && !after && !ended, detail);
    close(p[0]), close(p[1]);
}

/* ---- what the child has of the parent's kqueues: nothing, and it can make its own */
struct child_view { int kq, copy, watched, base, own; };
static int looks(void *arg)
{
    struct child_view *v = arg;
    struct kevent k;
    int bad = 0;
    if (is_open(v->kq) || is_open(v->copy))
        bad |= 1;
    if (kevent(v->kq, NULL, 0, &k, 1, &(struct timespec){ 0, 0 }) != -1)
        bad |= 2;
    if (!is_open(v->watched))
        bad |= 4;
    /* its own kqueue, on the parent's descriptor and on a number the parent's kqueue had */
    int kq = kqueue(), p[2];
    if (kq < 0 || pipe(p))
        return bad | 8;
    if (add(kq, (uintptr_t)p[0], EVFILT_READ, 0, 0, 0) || write(p[1], "x", 1) != 1 || !told(kq, (uintptr_t)p[0], EVFILT_READ, 1))
        bad |= 16;
    if (add(kq, 5, EVFILT_TIMER, EV_ONESHOT, 0, 20) || !told(kq, 5, EVFILT_TIMER, 1))
        bad |= 32;
    return bad;
}
static void child_side(void)
{
    char detail[200];
    int p[2];
    pipe(p);
    struct child_view v = { .kq = kqueue(), .watched = p[0] };
    v.copy = dup(v.kq);
    add(v.kq, (uintptr_t)p[0], EVFILT_READ, EV_CLEAR, 0, 0);
    add(v.kq, 5, EVFILT_TIMER, 0, 0, 100000);
    int bad = in_child(looks, &v, 5);
    write(p[1], "x", 1);
    bool parent = told(v.kq, (uintptr_t)p[0], EVFILT_READ, 1);
    snprintf(detail, sizeof(detail), "wrong in the child 0x%x, the parent's kqueue %d", bad, parent);
    row("the child has no kqueue of the parent's, and its own one works", !bad && parent, detail);
    close(v.copy), close(v.kq), close(p[0]), close(p[1]);
}

/* ---- numbers: the child has the descriptors the program opened, and no other */
struct watched { int kq, p[2], s[2], file; };
static struct watched watch_much(bool cloexec)
{
    char path[] = "/tmp/fork_kqueue.XXXXXX";
    struct watched w;
    w.file = mkstemp(path), unlink(path);
    pipe(w.p), socketpair(AF_UNIX, SOCK_STREAM, 0, w.s);
    if (cloexec)
        for (int i = 0; i < 5; i++)
            fcntl((int[]){ w.p[0], w.p[1], w.s[0], w.s[1], w.file }[i], F_SETFD, FD_CLOEXEC);
    w.kq = kqueue();
    add(w.kq, (uintptr_t)w.p[0], EVFILT_READ, EV_CLEAR, 0, 0), add(w.kq, (uintptr_t)w.p[1], EVFILT_WRITE, EV_CLEAR, 0, 0);
    add(w.kq, (uintptr_t)w.s[0], FILTER_SOCK, EV_CLEAR, 0x2, 0), add(w.kq, (uintptr_t)w.file, EVFILT_VNODE, EV_CLEAR, NOTE_WRITE, 0);
    add(w.kq, (uintptr_t)w.file, EVFILT_READ, EV_CLEAR, 0, 0);
    add(w.kq, 7, EVFILT_USER, EV_CLEAR, 0, 0), add(w.kq, 8, EVFILT_TIMER, 0, 0, 100000), add(w.kq, (uintptr_t)getppid(), EVFILT_PROC, 0, NOTE_EXIT, 0);
    return w;
}
static void unwatch(struct watched w) { close(w.kq), close(w.p[0]), close(w.p[1]), close(w.s[0]), close(w.s[1]), close(w.file); }
static int counts(void *arg) { (void)arg; return open_numbers(); }
static int spawned(const char *what)
{
    char self[1024];
    uint32_t size = sizeof(self);
    pid_t child;
    int status = -1;
    _NSGetExecutablePath(self, &size);
    if (posix_spawn(&child, self, NULL, NULL, (char *[]){ self, (char *)what, NULL }, environ))
        return -1;
    double from = now();
    while (waitpid(child, &status, WNOHANG) == 0 && now() - from < 20)
        pause_ms(5);
    return WIFEXITED(status) ? WEXITSTATUS(status) : -2;
}
static void numbers(void)
{
    char detail[200];
    int forked = in_child(counts, NULL, 5), started = spawned("count"), replaced = spawned("replace");
    struct watched w = watch_much(false);
    int forked_now = in_child(counts, NULL, 5);
    unwatch(w);
    w = watch_much(true);
    int started_now = spawned("count");
    unwatch(w);
    snprintf(detail, sizeof(detail), "without a kqueue %d; with one, and 5 files of the program's: %d", forked, forked_now);
    row("a forked child has the program's descriptors and no other", forked >= 0 && forked_now == forked + 5, detail);
    snprintf(detail, sizeof(detail), "without a kqueue %d, with one %d, after an exec without a fork %d", started, started_now, replaced);
    row("a started program gets none of them", started >= 0 && started_now == started && replaced == started, detail);
}

/* ---- both programs have closed a pipe's writing end: its reader sees the end, though the child lives on */
static int closes_and_stays(void *arg)
{
    int *v = arg;
    close(v[0]), close(v[1]);
    write(v[2], "c", 1);
    pause_ms(4000);
    return 0;
}
static void child_lives_on(void)
{
    char detail[200], b;
    int p[2], s[2], ready[2], kq = kqueue();
    pipe(p), socketpair(AF_UNIX, SOCK_STREAM, 0, s), pipe(ready);
    add(kq, (uintptr_t)p[1], EVFILT_WRITE, EV_CLEAR, 0, 0), add(kq, (uintptr_t)s[1], EVFILT_READ, EV_CLEAR, 0, 0);
    fflush(stdout);
    pid_t child = fork();
    if (!child)
        _exit(closes_and_stays((int[]){ p[1], s[1], ready[1] }));
    struct pollfd wait = { .fd = ready[0], .events = POLLIN }, ends[2] = { { .fd = p[0], .events = POLLIN }, { .fd = s[0], .events = POLLIN } };
    int closed = poll(&wait, 1, 3000);
    close(p[1]), close(s[1]);
    poll(&ends[0], 1, 1000), poll(&ends[1], 1, 1000);
    bool pipe_end = ends[0].revents & POLLHUP, socket_end = (ends[1].revents & (POLLIN | POLLHUP)) && read(s[0], &b, 1) == 0;
    int lives = waitpid(child, NULL, WNOHANG) == 0;
    kill(child, SIGKILL), waitpid(child, NULL, 0);
    snprintf(detail, sizeof(detail), "child closed them %d and lives %d; end of the pipe %d, of the socket %d", closed, lives, pipe_end, socket_end);
    row("closed in both, the other side sees the end while the child lives", closed == 1 && lives && pipe_end && socket_end, detail);
    close(p[0]), close(s[0]), close(ready[0]), close(ready[1]), close(kq);
}

/* ---- a close() in the child never waits for a thread that only the parent has */
struct churn { int kq, fd; volatile bool stop; };
static void *changes(void *arg)
{
    struct churn *c = arg;
    while (!c->stop) {
        struct kevent k;
        add(c->kq, (uintptr_t)c->fd, EVFILT_READ, 0, 0, 0);
        EV_SET(&k, c->fd, EVFILT_READ, EV_DELETE, 0, 0, NULL);
        kevent(c->kq, &k, 1, NULL, 0, NULL);
        int s = socket(AF_INET, SOCK_STREAM, 0);
        setsockopt(s, SOL_SOCKET, SO_NOSIGPIPE, &(int){ 1 }, sizeof(int));
        close(s);
    }
    return NULL;
}
static int closes_and_makes(void *arg)
{
    int s = socket(AF_INET, SOCK_STREAM, 0);
    setsockopt(s, SOL_SOCKET, SO_NOSIGPIPE, &(int){ 1 }, sizeof(int));
    if (close(s) || close(*(int *)arg))
        return 1;
    int kq = kqueue();
    return kq < 0 || close(kq);
}
static int keeps_the_file(void *arg)
{
    const int *kq = arg;
    struct stat file;
    return kq[0] < 0 || fstat(kq[0], &file) || !S_ISCHR(file.st_mode) ? 1 : fcntl(kq[1], F_GETFD) != -1 ? 2 : fcntl(kq[2], F_GETFD) != -1 ? 3 :
        fstat(kq[3], &file) || !S_ISCHR(file.st_mode) ? 4 : 0;
}
/* a program puts a file on a kqueue's number, as one does with 0 to 2, and copies that: the child has both. It has neither a kqueue nor a
 * dup() of one */
static void other_file(void)
{
    char detail[120];
    /* the folder that a core's build runs its probes in has no /dev of its own, only the machine's */
    int file = open(access("/dev/null", F_OK) ? "/Volumes/SystemRoot/dev/null" : "/dev/null", O_RDWR);
    if (file < 0) {
        snprintf(detail, sizeof(detail), "not tried, no null device to open: %s", strerror(errno));
        row("a file dup2() put on a kqueue's number, and its copy, in the child", false, detail);
        return;
    }
    int kq[4] = { kqueue(), kqueue(), -1, -1 };
    kq[2] = dup(kq[1]);
    dup2(file, kq[0]);
    kq[3] = dup(kq[0]);
    int e = in_child(keeps_the_file, kq, 5);
    snprintf(detail, sizeof(detail), "%s", e == 0 ? "the file and its copy are there, the copied kqueue is not" : e == 1 ? "the file is gone" : e == 2 ? "the kqueue is still open" : e == 3 ? "its copy is still open" : e == 4 ? "the copy of the file is gone" : "the child did not end");
    row("a file dup2() put on a kqueue's number, and its copy, in the child", e == 0, detail);
    close(file);
    for (int i = 0; i < 4; i++)
        close(kq[i]);
}

static void busy_parent(void)
{
    enum { FORKS = 150, THREADS = 3 };
    char detail[200];
    int p[2], hung = 0, wrong = 0, last = 0, i;
    struct churn c[THREADS];
    pthread_t thread[THREADS];
    pipe(p);
    for (int t = 0; t < THREADS; t++) {
        c[t] = (struct churn){ kqueue(), p[0], false };
        pthread_create(&thread[t], NULL, changes, &c[t]);
    }
    for (i = 0; i < FORKS && hung < 3; i++) {
        int e = in_child(closes_and_makes, &p[0], 2);
        hung += e == -1;
        if (e && e != -1)
            wrong++, last = e;
    }
    for (int t = 0; t < THREADS; t++)
        c[t].stop = true, pthread_join(thread[t], NULL), close(c[t].kq);
    snprintf(detail, sizeof(detail), "%d children: %d never ended, %d failed (last %d)", i, hung, wrong, last);
    row("150 forks beside threads that change registrations", !hung && !wrong, detail);
    close(p[0]), close(p[1]);
}

int main(int argc, char **argv)
{
    if (argc > 1 && !strcmp(argv[1], "replace")) { /* an exec without a fork: XNU's kqueues are close-on-exec too */
        watch_much(true);
        execve(argv[0], (char *[]){ argv[0], "count", NULL }, environ);
        return 250;
    }
    if (argc > 1)
        return open_numbers();
    signal(SIGPIPE, SIG_IGN);
    numbers();
    one_descriptor();
    all_descriptors();
    dispatch_source();
    child_side();
    child_lives_on();
    other_file();
    busy_parent();
    printf("%s fork_kqueue: %d failed\n", failed ? "FAIL" : "PASS", failed);
    return failed ? 1 : 0;
}
