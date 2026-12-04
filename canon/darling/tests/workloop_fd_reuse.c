/* D300 guest probe: a dispatch descriptor source is cancelled, its descriptor closed from outside the source's queue, and the
 * number is taken by a new source on the same queue at once. The cancelled source's delete may reach the kernel after the new
 * registration (libdispatch hands deletes over when the drain returns). XNU keys an EV_UDATA_SPECIFIC note by its udata, so
 * such a late delete finds nothing; it must not remove the new note. Every new source must fire. Runs on serial queues (each
 * its own workloop, kept alive by a second source that stays) from several threads at once, and on a global queue, for read
 * and for write sources. Exits 0 when no source stayed silent. */
#include <dispatch/dispatch.h>
#include <errno.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

#define CHECK(x) do { if (!(x)) { int e = errno; printf("FAIL %s:%d %s (errno %d)\n", __FILE__, __LINE__, #x, e); fflush(stdout); return 1; } } while (0)

#define ROUNDS 300
#define WORKERS 4

struct source {
    dispatch_source_t source;
    int fds[2], writes;
    dispatch_semaphore_t fired, cancelled;
};

static void on_event(void *context)
{
    struct source *s = context;
    char c;
    if (!s->writes && read(s->fds[0], &c, 1) != 1)
        return;
    if (s->writes)
        dispatch_source_cancel(s->source); /* a writable pipe stays ready */
    dispatch_semaphore_signal(s->fired);
}

static void on_cancel(void *context)
{
    struct source *s = context;
    dispatch_semaphore_signal(s->cancelled);
}

static int waited(dispatch_semaphore_t sem, int ms)
{
    return dispatch_semaphore_wait(sem, dispatch_time(DISPATCH_TIME_NOW, (int64_t)ms * NSEC_PER_MSEC)) == 0;
}

/* one source on QUEUE after another, each on the number the one before it just gave up; returns how many never fired */
static int rounds_on(const char *name, dispatch_queue_t queue, int writes, int *reused)
{
    int silent = 0, last = -1;
    for (int i = 0; i < ROUNDS && silent < 3; i++) {
        struct source s = { .writes = writes };
        CHECK(pipe(s.fds) == 0);
        int fd = s.fds[writes];
        *reused += fd == last;
        last = fd;
        s.fired = dispatch_semaphore_create(0);
        s.cancelled = dispatch_semaphore_create(0);
        s.source = dispatch_source_create(writes ? DISPATCH_SOURCE_TYPE_WRITE : DISPATCH_SOURCE_TYPE_READ, (uintptr_t)fd, 0, queue);
        CHECK(s.source != NULL);
        dispatch_set_context(s.source, &s);
        dispatch_source_set_event_handler_f(s.source, on_event);
        dispatch_source_set_cancel_handler_f(s.source, on_cancel);
        dispatch_activate(s.source);
        if (!writes)
            CHECK(write(s.fds[1], "x", 1) == 1);
        if (!waited(s.fired, 1500)) {
            silent++;
            printf("fd-reuse %s round %d: the new source on descriptor %d never fired\n", name, i, fd);
        }
        dispatch_source_cancel(s.source);
        CHECK(waited(s.cancelled, 5000));
        CHECK(close(s.fds[0]) == 0 && close(s.fds[1]) == 0); /* at once: the number is free for the next round */
        dispatch_release(s.source);
        dispatch_release(s.fired);
        dispatch_release(s.cancelled);
    }
    return silent;
}

struct worker {
    const char *name;
    int writes, silent, reused;
};

/* a serial queue of its own, with a second source that stays registered for the whole run, so the workloop lives on */
static void *serial_worker(void *context)
{
    struct worker *w = context;
    struct source keep = { 0 };
    dispatch_queue_t queue = dispatch_queue_create("d300.serial", DISPATCH_QUEUE_SERIAL);
    if (pipe(keep.fds))
        return NULL;
    keep.fired = dispatch_semaphore_create(0);
    keep.cancelled = dispatch_semaphore_create(0);
    keep.source = dispatch_source_create(DISPATCH_SOURCE_TYPE_READ, (uintptr_t)keep.fds[0], 0, queue);
    dispatch_set_context(keep.source, &keep);
    dispatch_source_set_event_handler_f(keep.source, on_event);
    dispatch_source_set_cancel_handler_f(keep.source, on_cancel);
    dispatch_activate(keep.source);
    w->silent = rounds_on(w->name, queue, w->writes, &w->reused);
    int kept = write(keep.fds[1], "x", 1) == 1 && waited(keep.fired, 3000);
    dispatch_source_cancel(keep.source);
    if (!kept || !waited(keep.cancelled, 5000)) {
        printf("fd-reuse %s: the source that stayed no longer works\n", w->name);
        return NULL;
    }
    close(keep.fds[0]);
    close(keep.fds[1]);
    return w;
}

/* sources on the global queue share one kqueue; the same from several threads at once */
static void *global_worker(void *context)
{
    struct worker *w = context;
    w->silent = rounds_on(w->name, dispatch_get_global_queue(QOS_CLASS_DEFAULT, 0), w->writes, &w->reused);
    return w;
}

static int threaded_case(const char *name, void *(*body)(void *), int writes, int workers)
{
    pthread_t t[WORKERS];
    struct worker w[WORKERS];
    int silent = 0, reused = 0;
    for (int i = 0; i < workers; i++) {
        w[i] = (struct worker){ .name = name, .writes = writes };
        CHECK(pthread_create(&t[i], NULL, body, &w[i]) == 0);
    }
    for (int i = 0; i < workers; i++) {
        void *done = NULL;
        CHECK(pthread_join(t[i], &done) == 0);
        CHECK(done != NULL);
        silent += w[i].silent;
        reused += w[i].reused;
    }
    printf("fd-reuse %s workers=%d rounds=%d same-number=%d silent=%d\n", name, workers, ROUNDS * workers, reused, silent);
    if (workers == 1)
        /* else the numbers were not reused and nothing was tested. Not near ROUNDS: Darling takes descriptors of its own while
         * the workqueue starts threads, which shifts the numbers (REVIEW-2088: 221-280 of 300 on a correct core) */
        CHECK(reused >= ROUNDS / 2);
    return silent != 0;
}

int main(void)
{
    setvbuf(stdout, NULL, _IONBF, 0);
    int bad = 0;
    bad |= threaded_case("serial-read", serial_worker, 0, 1);
    bad |= threaded_case("serial-write", serial_worker, 1, 1);
    bad |= threaded_case("serial-read-threads", serial_worker, 0, WORKERS);
    bad |= threaded_case("serial-write-threads", serial_worker, 1, WORKERS);
    bad |= threaded_case("global-read", global_worker, 0, 1);
    bad |= threaded_case("global-write", global_worker, 1, 1);
    bad |= threaded_case("global-read-threads", global_worker, 0, WORKERS);
    return bad;
}
