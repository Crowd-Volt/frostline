/* D376 guest probe: dispatch sources that watch a process, a signal or a file deliver on a serial queue as on a global one.
 * libdispatch registers a source whose target is a serial queue on that queue's kernel workloop, and any other source on the
 * process's shared workqueue kqueue. The workloop path refused EVFILT_PROC, EVFILT_SIGNAL and EVFILT_VNODE with ENOTSUP, which
 * libdispatch does not report: the source looked registered (its registration handler ran) and its event handler never did.
 * Also checked: two sources on one process each see its exit (XNU keys a udata-specific knote by udata too); a source's cancel
 * handler runs, before and after its event; nothing is delivered after it; a file's delete is seen through an O_EVTONLY
 * descriptor; a descriptor closed in the cancel handler and its number used again gives the new file's events only; and a
 * serial queue takes 200 processes one after the other (an ended watch leaves no record behind).
 * It uses only public API, so the same source runs on macOS. Exits 0 when every check holds. */
#include <dispatch/dispatch.h>
#include <errno.h>
#include <fcntl.h>
#include <signal.h>
#include <spawn.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/event.h>
#include <sys/wait.h>
#include <unistd.h>

extern char **environ;
static const char *self;
static int failed;

struct watch {
    _Atomic int events, registered, cancelled, after;
    _Atomic unsigned long data;
    int fd;
    dispatch_source_t source;
};

static void row(int ok, const char *what, struct watch *w)
{
    printf("ROW %s %s: registered %d, events %d, data 0x%lx, cancelled %d, after cancel %d\n", ok ? "PASS" : "FAIL", what,
        w->registered, w->events, (unsigned long)w->data, w->cancelled, w->after);
    fflush(stdout);
    failed |= !ok;
}

static void start(struct watch *w, dispatch_source_type_t type, uintptr_t handle, unsigned long mask, dispatch_queue_t queue)
{
    memset(w, 0, sizeof(*w));
    w->fd = -1;
    w->source = dispatch_source_create(type, handle, mask, queue);
    dispatch_source_set_registration_handler(w->source, ^{ w->registered = 1; });
    dispatch_source_set_event_handler(w->source, ^{
        w->data |= dispatch_source_get_data(w->source);
        w->events++;
        w->after |= w->cancelled;
    });
    dispatch_source_set_cancel_handler(w->source, ^{ if (w->fd >= 0) close(w->fd); w->cancelled = 1; });
    dispatch_resume(w->source);
}

/* wait up to 10 s for a value; a quiet machine needs a few milliseconds */
static int until(_Atomic int *value, int want)
{
    for (int i = 0; i < 1000 && *value < want; i++)
        usleep(10000);
    return *value >= want;
}

static int stop(struct watch *w)
{
    dispatch_source_cancel(w->source);
    int ok = until(&w->cancelled, 1);
    dispatch_release(w->source);
    return ok;
}

static pid_t child(const char *ms)
{
    char *argv[] = { (char *)self, (char *)"child", (char *)ms, NULL };
    pid_t pid = 0;
    int error = posix_spawn(&pid, self, NULL, NULL, argv, environ);
    if (error) {
        printf("ROW FAIL posix_spawn: %d\n", error);
        exit(1);
    }
    return pid;
}

static int file(const char *path, int flags)
{
    int fd = open(path, flags, 0644);
    if (fd < 0) {
        printf("ROW FAIL open %s: errno %d\n", path, errno);
        exit(1);
    }
    return fd;
}

static void queue_kind(const char *kind, dispatch_queue_t (^queue)(void))
{
    char what[96], path[96], other[96];
    static struct watch w[3];
    int status;

    pid_t pid = child("300");
    start(&w[0], DISPATCH_SOURCE_TYPE_PROC, (uintptr_t)pid, DISPATCH_PROC_EXIT, queue());
    int ok = until(&w[0].events, 1) && w[0].data == DISPATCH_PROC_EXIT && waitpid(pid, &status, 0) == pid && WEXITSTATUS(status) == 7;
    ok &= stop(&w[0]) && w[0].events == 1 && !w[0].after;
    snprintf(what, sizeof(what), "process exit, %s queue", kind);
    row(ok, what, &w[0]);

    dispatch_queue_t one = queue();
    pid = child("300");
    start(&w[0], DISPATCH_SOURCE_TYPE_PROC, (uintptr_t)pid, DISPATCH_PROC_EXIT | DISPATCH_PROC_EXEC | DISPATCH_PROC_FORK, one);
    start(&w[1], DISPATCH_SOURCE_TYPE_PROC, (uintptr_t)pid, DISPATCH_PROC_EXIT, one);
    ok = until(&w[1].events, 1);
    for (int i = 0; i < 1000 && !(w[0].data & DISPATCH_PROC_EXIT); i++)
        usleep(10000);
    ok &= (w[0].data & DISPATCH_PROC_EXIT) != 0 && waitpid(pid, &status, 0) == pid;
    ok &= stop(&w[0]) & stop(&w[1]);
    snprintf(what, sizeof(what), "one process, two sources, first, %s queue", kind);
    row(ok, what, &w[0]);
    snprintf(what, sizeof(what), "one process, two sources, second, %s queue", kind);
    row(ok, what, &w[1]);

    signal(SIGUSR1, SIG_IGN);
    start(&w[0], DISPATCH_SOURCE_TYPE_SIGNAL, SIGUSR1, 0, queue());
    ok = until(&w[0].registered, 1);
    int before;
    for (int i = 1; i <= 2; i++) {
        kill(getpid(), SIGUSR1);
        ok &= until(&w[0].events, i);
    }
    ok &= stop(&w[0]);
    before = w[0].events;
    kill(getpid(), SIGUSR1);
    usleep(200000);
    ok &= w[0].events == before && !w[0].after;
    snprintf(what, sizeof(what), "signal, %s queue", kind);
    row(ok, what, &w[0]);

    snprintf(path, sizeof(path), "dispatch_serial_watch.%d", getpid());
    snprintf(other, sizeof(other), "%s.other", path);
    int out = file(path, O_RDWR | O_CREAT | O_TRUNC);
    start(&w[0], DISPATCH_SOURCE_TYPE_VNODE, (uintptr_t)file(path, O_EVTONLY), DISPATCH_VNODE_WRITE | DISPATCH_VNODE_DELETE, queue());
    w[0].fd = (int)dispatch_source_get_handle(w[0].source);
    ok = until(&w[0].registered, 1);
    ok &= write(out, "x", 1) == 1 && until(&w[0].events, 1) && (w[0].data & DISPATCH_VNODE_WRITE);
    ok &= unlink(path) == 0;
    for (int i = 0; i < 1000 && !(w[0].data & DISPATCH_VNODE_DELETE); i++)
        usleep(10000);
    ok &= (w[0].data & DISPATCH_VNODE_DELETE) != 0;
    int number = w[0].fd;
    ok &= stop(&w[0]) && !w[0].after;
    snprintf(what, sizeof(what), "file write and delete, %s queue", kind);
    row(ok, what, &w[0]);

    /* the cancel handler closed the descriptor: the same number again, on another file */
    int fd = file(other, O_EVTONLY | O_CREAT), out2 = file(other, O_RDWR);
    if (fd != number)
        printf("ROW note descriptor %d after %d: the number was not used again\n", fd, number);
    start(&w[1], DISPATCH_SOURCE_TYPE_VNODE, (uintptr_t)fd, DISPATCH_VNODE_WRITE, queue());
    w[1].fd = fd;
    ok = until(&w[1].registered, 1);
    before = w[0].events;
    ok &= write(out2, "x", 1) == 1 && until(&w[1].events, 1);
    ok &= write(out, "y", 1) == 1;
    usleep(100000);
    ok &= w[0].events == before && stop(&w[1]);
    snprintf(what, sizeof(what), "file on a number used again, %s queue", kind);
    row(ok, what, &w[1]);
    close(out);
    close(out2);
    unlink(other);
}

int main(int argc, char **argv)
{
    self = argv[0];
    if (argc > 2 && !strcmp(argv[1], "child")) {
        usleep((useconds_t)atoi(argv[2]) * 1000);
        return 7;
    }
    __block int n = 0;
    queue_kind("serial", ^{
        char label[32];
        snprintf(label, sizeof(label), "watch.%d", n++);
        return dispatch_queue_create(label, DISPATCH_QUEUE_SERIAL);
    });
    queue_kind("global", ^{ return (dispatch_queue_t)dispatch_get_global_queue(QOS_CLASS_DEFAULT, 0); });

    /* without dispatch: a watch that is added a second time is the same watch */
    struct kevent twice, got = { 0 };
    int kq = kqueue(), added = 0;
    pid_t late = child("300");
    EV_SET(&twice, late, EVFILT_PROC, EV_ADD, NOTE_EXIT, 0, NULL);
    for (int i = 0; i < 2; i++)
        added += kevent(kq, &twice, 1, NULL, 0, NULL) == 0;
    int told = kevent(kq, NULL, 0, &got, 1, &(struct timespec){ 5, 0 });
    int same = added == 2 && told == 1 && got.ident == (uintptr_t)late && (got.fflags & NOTE_EXIT);
    printf("ROW %s a process watched twice on one kqueue: added %d, events %d, fflags 0x%x\n", same ? "PASS" : "FAIL", added, told, got.fflags);
    fflush(stdout);
    failed |= !same;
    waitpid(late, NULL, 0);
    close(kq);

    dispatch_queue_t one = dispatch_queue_create("watch.many", DISPATCH_QUEUE_SERIAL);
    static struct watch w;
    int seen = 0, rounds = 200;
    for (int i = 0; i < rounds; i++) {
        pid_t pid = fork();     /* ends before or after the source is there: both must be seen */
        if (pid == 0)
            _exit(7);
        start(&w, DISPATCH_SOURCE_TYPE_PROC, (uintptr_t)pid, DISPATCH_PROC_EXIT, one);
        int status = -1, ok = pid > 0 && until(&w.events, 1);
        pid_t ended = waitpid(pid, &status, ok ? 0 : WNOHANG);
        seen += ok && ended == pid && stop(&w);
        if (!ok || ended != pid) {
            printf("ROW note process %d of %d: registered %d, events %d, waitpid %d, status 0x%x\n", i + 1, rounds, w.registered, w.events, ended, status);
            break;
        }
    }
    printf("ROW %s %d of %d processes in turn seen to end on one serial queue\n", seen == rounds ? "PASS" : "FAIL", seen, rounds);
    failed |= seen != rounds;
    printf("VERDICT %s\n", failed ? "FAIL" : "PASS");
    return failed;
}
