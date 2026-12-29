/* D299 guest probe: a native workloop pump whose record has a live note waits without a timeout. Sources on serial queues (each
 * queue has its own workloop) must still be served by such a pump after it has slept: its own events (descriptor, Mach port,
 * timer), a registration that parks on its gate while it sleeps, the cancel that deletes its last note, and a close() of the
 * descriptor its only note watches, with and without a cancel afterwards. Then the leak check: after many workloops have come and gone the process holds no more
 * threads and no more descriptors than after the first ones. A lost wake-up is a delivery that times out; a pump that is
 * never woken after its last note went is a thread and a descriptor that stay. Exits 0 when every check holds. */
#include <dispatch/dispatch.h>
#include <errno.h>
#include <fcntl.h>
#include <mach/mach.h>
#include <mach/mach_time.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

#define CHECK(x) do { if (!(x)) { int e = errno; printf("ROW FAIL %s:%d %s (errno %d)\n", __FILE__, __LINE__, #x, e); fflush(stdout); return 1; } } while (0)

/* longer than the pump's one-second wait and the dispatcher's start, so the next step finds the pump asleep */
#define REST_US 2200000

static uint64_t now_ms(void)
{
    static mach_timebase_info_data_t tb;
    if (!tb.denom)
        mach_timebase_info(&tb);
    return mach_absolute_time() * tb.numer / tb.denom / 1000000;
}

/* a ROW line (the build log keeps them, also on a timeout): how far the probe got and when, in ms since main began */
static uint64_t began_ms;
static void mark(const char *phase)
{
    printf("ROW pump-wait t=%llu %s\n", (unsigned long long)(now_ms() - began_ms), phase);
}

static int open_fds(void)
{
    int n = 0;
    for (int fd = 0; fd < 4096; fd++)
        if (fcntl(fd, F_GETFD) != -1)
            n++;
    return n;
}

static int threads(void)
{
    thread_act_array_t list;
    mach_msg_type_number_t count = 0;
    if (task_threads(mach_task_self(), &list, &count) != KERN_SUCCESS)
        return -1;
    for (mach_msg_type_number_t i = 0; i < count; i++)
        mach_port_deallocate(mach_task_self(), list[i]);
    vm_deallocate(mach_task_self(), (vm_address_t)list, count * sizeof(*list));
    return (int)count;
}

struct source {
    dispatch_source_t source;
    int fds[2];
    mach_port_t port;
    dispatch_semaphore_t fired, cancelled;
};

static void on_read(void *context)
{
    struct source *s = context;
    char c;
    if (read(s->fds[0], &c, 1) == 1)
        dispatch_semaphore_signal(s->fired);
}

static void on_port(void *context)
{
    struct source *s = context;
    struct { mach_msg_header_t header; char trailer[128]; } m;
    if (mach_msg(&m.header, MACH_RCV_MSG | MACH_RCV_TIMEOUT, 0, sizeof(m), s->port, 0, MACH_PORT_NULL) == KERN_SUCCESS)
        dispatch_semaphore_signal(s->fired);
}

static void on_timer(void *context)
{
    struct source *s = context;
    dispatch_semaphore_signal(s->fired);
}

static void on_cancel(void *context)
{
    struct source *s = context;
    dispatch_semaphore_signal(s->cancelled);
}

static void start(struct source *s, dispatch_source_type_t type, uintptr_t handle, dispatch_queue_t queue, dispatch_function_t handler)
{
    s->fired = dispatch_semaphore_create(0);
    s->cancelled = dispatch_semaphore_create(0);
    s->source = dispatch_source_create(type, handle, 0, queue);
    dispatch_set_context(s->source, s);
    dispatch_source_set_event_handler_f(s->source, handler);
    dispatch_source_set_cancel_handler_f(s->source, on_cancel);
}

static int waited(dispatch_semaphore_t sem, int ms)
{
    return dispatch_semaphore_wait(sem, dispatch_time(DISPATCH_TIME_NOW, (int64_t)ms * NSEC_PER_MSEC)) == 0;
}

static int reader(struct source *s, dispatch_queue_t queue)
{
    CHECK(pipe(s->fds) == 0);
    start(s, DISPATCH_SOURCE_TYPE_READ, (uintptr_t)s->fds[0], queue, on_read);
    CHECK(s->source != NULL);
    dispatch_activate(s->source);
    return 0;
}

static int poke(struct source *s)
{
    CHECK(write(s->fds[1], "x", 1) == 1);
    CHECK(waited(s->fired, 3000));
    return 0;
}

static int send_to(mach_port_t port)
{
    mach_msg_header_t m = { .msgh_bits = MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND, 0), .msgh_size = sizeof(m),
                            .msgh_remote_port = port, .msgh_id = 1 };
    return mach_msg(&m, MACH_SEND_MSG, sizeof(m), 0, MACH_PORT_NULL, 0, MACH_PORT_NULL) != KERN_SUCCESS;
}

static void end(struct source *s)
{
    dispatch_source_cancel(s->source);
}

static int ended(struct source *s)
{
    CHECK(waited(s->cancelled, 5000));
    dispatch_release(s->source);
    dispatch_release(s->fired);
    dispatch_release(s->cancelled);
    return 0;
}

/* one workloop through every way its sleeping pump must wake */
static int after_rest(void)
{
    dispatch_queue_t queue = dispatch_queue_create("d299.rest", DISPATCH_QUEUE_SERIAL);
    struct source r = { 0 }, second = { 0 }, port = { 0 }, timer = { 0 };
    CHECK(reader(&r, queue) == 0);
    CHECK(poke(&r) == 0);
    mark("rest: first event");
    usleep(REST_US);
    uint64_t t = now_ms();
    CHECK(poke(&r) == 0);                    /* its own event ends the untimed wait */
    CHECK(now_ms() - t < 1000);
    usleep(REST_US);
    t = now_ms();
    CHECK(reader(&second, queue) == 0);      /* a registration parks on the sleeping pump's gate and kicks it */
    CHECK(poke(&second) == 0);
    CHECK(now_ms() - t < 1000);
    mark("rest: own event, registration");

    CHECK(mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_RECEIVE, &port.port) == KERN_SUCCESS);
    CHECK(mach_port_insert_right(mach_task_self(), port.port, port.port, MACH_MSG_TYPE_MAKE_SEND) == KERN_SUCCESS);
    start(&port, DISPATCH_SOURCE_TYPE_MACH_RECV, port.port, queue, on_port);
    CHECK(port.source != NULL);
    dispatch_activate(port.source);
    start(&timer, DISPATCH_SOURCE_TYPE_TIMER, 0, queue, on_timer);
    CHECK(timer.source != NULL);
    dispatch_source_set_timer(timer.source, dispatch_time(DISPATCH_TIME_NOW, 3 * NSEC_PER_SEC), DISPATCH_TIME_FOREVER, 0);
    t = now_ms();
    dispatch_activate(timer.source);
    usleep(REST_US);
    CHECK(send_to(port.port) == 0);
    CHECK(waited(port.fired, 3000));
    CHECK(waited(timer.fired, 3000));        /* a timer ends the untimed wait */
    CHECK(now_ms() - t >= 2900 && now_ms() - t < 4000);
    mark("rest: port, timer");
    usleep(REST_US);
    end(&r); end(&second); end(&port); end(&timer); /* the last notes are deleted while the pump sleeps */
    CHECK(ended(&r) == 0);
    CHECK(ended(&second) == 0);
    CHECK(ended(&port) == 0);
    CHECK(ended(&timer) == 0);
    for (int i = 0; i < 2; i++) { close(r.fds[i]); close(second.fds[i]); }
    mach_port_mod_refs(mach_task_self(), port.port, MACH_PORT_RIGHT_RECEIVE, -1);
    mach_port_deallocate(mach_task_self(), port.port);
    dispatch_release(queue);
    return 0;
}

/* a queue's only note loses its descriptor to close() while the pump sleeps; the source is cancelled afterwards */
static int closed_under_note(void)
{
    dispatch_queue_t queue = dispatch_queue_create("d299.close", DISPATCH_QUEUE_SERIAL);
    struct source r = { 0 };
    CHECK(reader(&r, queue) == 0);
    CHECK(poke(&r) == 0);
    usleep(REST_US);
    CHECK(close(r.fds[0]) == 0);
    usleep(REST_US);
    end(&r);
    CHECK(ended(&r) == 0);
    close(r.fds[1]);
    dispatch_release(queue);
    return 0;
}

#define CLOSED_QUEUES 8
/* longer than the dispatcher's own 5 s retirement, so the thread count below moves only with the pumps */
#define SETTLE_S 7
/* and longer than a workloop's thread stays after its last use: its last look at the idle record, then five seconds of rest (D472) */
#define GONE_S 12

/* queues whose only note loses its descriptor to close() while their pumps sleep, and nothing cancels the source: each pump
 * must be woken to see that its record is retired, or its backend's descriptors stay. Its thread rests for five seconds more, for
 * another workloop (D472), and goes. */
static int closed_without_cancel(void)
{
    dispatch_queue_t queue[CLOSED_QUEUES];
    struct source r[CLOSED_QUEUES] = { 0 };
    for (int i = 0; i < CLOSED_QUEUES; i++) {
        queue[i] = dispatch_queue_create("d299.abandon", DISPATCH_QUEUE_SERIAL);
        CHECK(reader(&r[i], queue[i]) == 0);
        CHECK(poke(&r[i]) == 0);
    }
    sleep(SETTLE_S);
    int before = threads(), fds_before = open_fds();
    for (int i = 0; i < CLOSED_QUEUES; i++)
        CHECK(close(r[i].fds[0]) == 0);
    sleep(3);
    int fds_after = open_fds();
    sleep(4);
    int after = threads();
    printf("ROW pump-wait closed-without-cancel threads %d -> %d fds %d -> %d\n", before, after, fds_before, fds_after);
    CHECK(after <= before - CLOSED_QUEUES);
    CHECK(fds_after <= fds_before - 3 * CLOSED_QUEUES);   /* the one closed here, the backend's queue, its pipe */
    for (int i = 0; i < CLOSED_QUEUES; i++) {
        end(&r[i]);
        CHECK(ended(&r[i]) == 0);
        close(r[i].fds[1]);
        dispatch_release(queue[i]);
    }
    return 0;
}

/* short-lived workloops, several at once, with sources added and removed while their pumps sleep or are about to */
static void *churn(void *context)
{
    uint64_t until = now_ms() + (uint64_t)(uintptr_t)context;
    unsigned seed = (unsigned)(uintptr_t)pthread_self();
    long bad = 0, rounds = 0;
    while (!bad && now_ms() < until) {
        dispatch_queue_t queue = dispatch_queue_create("d299.churn", DISPATCH_QUEUE_SERIAL);
        struct source keep = { 0 }, brief = { 0 };
        bad |= reader(&keep, queue);
        for (int i = 0; !bad && i < 8; i++) {
            bad |= reader(&brief, queue);
            bad |= poke(&brief);
            usleep(rand_r(&seed) % 3000);
            bad |= poke(&keep);
            end(&brief);
            bad |= ended(&brief);
            close(brief.fds[0]); close(brief.fds[1]);
        }
        if (!bad) {
            end(&keep);
            bad |= ended(&keep);
            close(keep.fds[0]); close(keep.fds[1]);
        }
        dispatch_release(queue);
        rounds++;
    }
    return bad ? NULL : (void *)rounds;
}

static int churned(int workers, int ms, long *rounds)
{
    pthread_t t[8];
    for (int i = 0; i < workers; i++)
        CHECK(pthread_create(&t[i], NULL, churn, (void *)(uintptr_t)ms) == 0);
    for (int i = 0; i < workers; i++) {
        void *done = NULL;
        CHECK(pthread_join(t[i], &done) == 0);
        CHECK(done != NULL);
        *rounds += (long)done;
    }
    return 0;
}

int main(void)
{
    setvbuf(stdout, NULL, _IONBF, 0);
    began_ms = now_ms();
    mark("main");
    long rounds = 0;
    CHECK(churned(4, 500, &rounds) == 0);
    mark("first-churn");
    sleep(GONE_S);
    int base_threads = threads(), base_fds = open_fds();
    printf("ROW pump-wait baseline threads=%d fds=%d\n", base_threads, base_fds);
    CHECK(after_rest() == 0);
    mark("after-rest");
    CHECK(closed_under_note() == 0);
    mark("closed-descriptor");
    CHECK(closed_without_cancel() == 0);
    mark("closed-without-cancel");
    CHECK(churned(4, 4000, &rounds) == 0);
    mark("churn");
    sleep(GONE_S);
    mark("settled");
    int end_threads = threads(), end_fds = open_fds();
    printf("ROW pump-wait churn rounds=%ld threads=%d fds=%d\n", rounds, end_threads, end_fds);
    CHECK(rounds >= 40);
    /* one pump that stays is a thread and about four descriptors; the dispatcher's own late thread is one and one */
    CHECK(end_threads <= base_threads + 2);
    CHECK(end_fds <= base_fds + 2);
    return 0;
}
