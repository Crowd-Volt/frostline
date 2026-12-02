/* D296 guest probe: XNU's deferred delete of a delivered dispatch note. A note registered EV_DISPATCH|EV_UDATA_SPECIFIC (how
 * libdispatch registers a source) is disabled once its event is handed out; until it is re-enabled, EV_DELETE without
 * EV_ENABLE answers EINPROGRESS and keeps it, and EV_DELETE|EV_ENABLE (the delete ack) drops it. Then the libdispatch case the
 * rule exists for: sources on a global queue (the workqueue kqueue, no workloop) are cancelled while their events are being
 * delivered; without the rule libdispatch frees a source under the worker that holds its event (SIGSEGV in
 * _dispatch_kevent_merge). Exits 0 when every check holds. */
#include <dispatch/dispatch.h>
#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/event.h>
#include <sys/types.h>
#include <time.h>
#include <unistd.h>

#define CHECK(x) do { if (!(x)) { int e = errno; printf("FAIL %s:%d %s (errno %d)\n", __FILE__, __LINE__, #x, e); fflush(stdout); return 1; } } while (0)

#define DISPATCH2 (EV_DISPATCH | EV_UDATA_SPECIFIC)

/* one change; 0, or the errno it was refused with */
static int change(int kq, int fd, int16_t filter, uint16_t flags, uint32_t fflags, uint64_t udata)
{
    struct kevent64_s c;
    EV_SET64(&c, fd, filter, flags, fflags, 0, udata, 0, 0);
    return kevent64(kq, &c, 1, NULL, 0, 0, NULL) ? errno : 0;
}

/* a refused change with room for its error: XNU keeps the change's flags beside EV_ERROR (libdispatch tells a deferred delete
 * by them) */
static int deferred_error(int kq, int fd, int16_t filter, uint64_t udata)
{
    struct kevent64_s c, out;
    struct timespec zero = { 0, 0 };
    EV_SET64(&c, fd, filter, EV_DELETE | EV_UDATA_SPECIFIC, 0, 0, udata, 0, 0);
    if (kevent64(kq, &c, 1, &out, 1, 0, &zero) != 1) return 0;
    return out.data == EINPROGRESS &&
        (out.flags & (EV_ERROR | EV_DELETE | EV_UDATA_SPECIFIC)) == (EV_ERROR | EV_DELETE | EV_UDATA_SPECIFIC);
}

/* the udata of the next event within 2 s, 0 when none */
static uint64_t next(int kq)
{
    struct kevent64_s ev;
    struct timespec ts = { 2, 0 };
    return kevent64(kq, NULL, 0, &ev, 1, 0, &ts) == 1 ? ev.udata : 0;
}

static int contract(int16_t filter)
{
    int kq = kqueue(), fds[2], watched, writer;
    uint32_t fflags = 0;
    char path[] = "deferred.XXXXXX";
    CHECK(kq >= 0);
    if (filter == EVFILT_READ) {
        CHECK(pipe(fds) == 0);
        watched = fds[0];
        writer = fds[1];
    } else {
        writer = mkstemp(path);
        CHECK(writer >= 0);
        watched = open(path, O_RDONLY);
        CHECK(watched >= 0);
        fflags = NOTE_WRITE;
    }

    /* nothing delivered: a bare delete drops at once */
    CHECK(change(kq, watched, filter, EV_ADD | EV_ENABLE | DISPATCH2, fflags, 1) == 0);
    CHECK(change(kq, watched, filter, EV_DELETE | EV_UDATA_SPECIFIC, 0, 1) == 0);
    CHECK(change(kq, watched, filter, EV_DELETE | EV_UDATA_SPECIFIC, 0, 1) == ENOENT);

    /* delivered: a bare delete is deferred (twice), the delete ack drops */
    CHECK(change(kq, watched, filter, EV_ADD | EV_ENABLE | DISPATCH2, fflags, 2) == 0);
    CHECK(write(writer, "x", 1) == 1);
    CHECK(next(kq) == 2);
    CHECK(change(kq, watched, filter, EV_DELETE | EV_UDATA_SPECIFIC, 0, 2) == EINPROGRESS);
    CHECK(deferred_error(kq, watched, filter, 2));
    CHECK(change(kq, watched, filter, EV_DELETE | EV_ENABLE | EV_UDATA_SPECIFIC, 0, 2) == 0);
    CHECK(change(kq, watched, filter, EV_DELETE | EV_UDATA_SPECIFIC, 0, 2) == ENOENT);

    /* delivered and re-armed: a bare delete drops at once */
    CHECK(change(kq, watched, filter, EV_ADD | EV_ENABLE | DISPATCH2, fflags, 3) == 0);
    CHECK(write(writer, "x", 1) == 1);
    CHECK(next(kq) == 3);
    CHECK(change(kq, watched, filter, EV_ADD | EV_ENABLE | DISPATCH2, fflags, 3) == 0);
    CHECK(change(kq, watched, filter, EV_DELETE | EV_UDATA_SPECIFIC, 0, 3) == 0);

    /* superseded by a second registration on the same descriptor while its event is out: still deferred */
    CHECK(change(kq, watched, filter, EV_ADD | EV_ENABLE | DISPATCH2, fflags, 4) == 0);
    CHECK(write(writer, "x", 1) == 1);
    CHECK(next(kq) == 4);
    CHECK(change(kq, watched, filter, EV_ADD | EV_ENABLE | DISPATCH2, fflags, 5) == 0);
    CHECK(change(kq, watched, filter, EV_DELETE | EV_UDATA_SPECIFIC, 0, 4) == EINPROGRESS);
    CHECK(change(kq, watched, filter, EV_DELETE | EV_ENABLE | EV_UDATA_SPECIFIC, 0, 4) == 0);
    /* a note that is not a dispatch note is never deferred */
    CHECK(change(kq, watched, filter, EV_DELETE | EV_ENABLE | EV_UDATA_SPECIFIC, 0, 5) == 0);
    CHECK(change(kq, watched, filter, EV_ADD | EV_CLEAR, fflags, 6) == 0);
    CHECK(write(writer, "x", 1) == 1);
    CHECK(next(kq) == 6);
    CHECK(change(kq, watched, filter, EV_DELETE, 0, 6) == 0);

    close(watched);
    close(writer);
    close(kq);
    if (filter == EVFILT_VNODE) unlink(path);
    return 0;
}

#define SOURCES 48
#define ROUNDS 1500

struct watch { dispatch_source_t source; int fd; dispatch_semaphore_t cancelled; };

static void on_event(void *context)
{
    struct watch *w = context;
    (void)w;
}

static void on_cancel(void *context)
{
    struct watch *w = context;
    dispatch_semaphore_signal(w->cancelled);
}

/* SOURCES sources made ready at once, then cancelled while their events are on the way to the workers */
static int race(int round, dispatch_semaphore_t cancelled)
{
    static struct watch watches[SOURCES];
    int writers[SOURCES];
    dispatch_queue_t queue = dispatch_get_global_queue(QOS_CLASS_DEFAULT, 0);
    for (int i = 0; i < SOURCES; i++) {
        int fds[2];
        CHECK(pipe(fds) == 0);
        writers[i] = fds[1];
        struct watch *w = &watches[i];
        w->fd = fds[0];
        w->cancelled = cancelled;
        w->source = dispatch_source_create(DISPATCH_SOURCE_TYPE_READ, (uintptr_t)w->fd, 0, queue);
        CHECK(w->source != NULL);
        dispatch_set_context(w->source, w);
        dispatch_source_set_event_handler_f(w->source, on_event);
        dispatch_source_set_cancel_handler_f(w->source, on_cancel);
        dispatch_activate(w->source);
    }
    for (int i = 0; i < SOURCES; i++) CHECK(write(writers[i], "x", 1) == 1);
    struct timespec spread = { 0, (round % 40) * 5000L };
    nanosleep(&spread, NULL);
    for (int i = 0; i < SOURCES; i++) {
        dispatch_source_cancel(watches[i].source);
        dispatch_release(watches[i].source);
    }
    for (int i = 0; i < SOURCES; i++)
        CHECK(dispatch_semaphore_wait(cancelled, dispatch_time(DISPATCH_TIME_NOW, 10 * NSEC_PER_SEC)) == 0);
    for (int i = 0; i < SOURCES; i++) {
        close(watches[i].fd);
        close(writers[i]);
    }
    return 0;
}

int main(void)
{
    setvbuf(stdout, NULL, _IONBF, 0);
    CHECK(contract(EVFILT_READ) == 0);
    CHECK(contract(EVFILT_VNODE) == 0);
    puts("deferred-delete contract ok");
    dispatch_semaphore_t cancelled = dispatch_semaphore_create(0);
    time_t end = time(NULL) + 20;   /* the harness allows a probe 45 s */
    int round = 0;
    for (; round < ROUNDS && time(NULL) < end; round++) CHECK(race(round, cancelled) == 0);
    printf("deferred-delete race ok rounds=%d sources=%d\n", round, SOURCES);
    return 0;
}
