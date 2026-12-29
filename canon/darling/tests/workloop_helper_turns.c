/* D472 guest probe: the thread that serves a workloop takes another one when it is done, and carries nothing of the last one with it. Serial
 * queues of two priorities come and go in turn, each with a source on a Mach port, a timer and a block of its own:
 *   - each callback runs with the priority of its own queue (qos_class_self), with its own queue's value (dispatch_get_specific) and its own source;
 *   - each source is told once for one message, and its cancel handler runs once;
 *   - a queue that is suspended while its message comes is told only when it is resumed, whatever its helper served meanwhile;
 *   - afterwards the process holds no more threads than after the first few.
 * Exits 0 when every check holds. */
#include <dispatch/dispatch.h>
#include <mach/mach.h>
#include <pthread/qos.h>
#include <stdio.h>
#include <unistd.h>

enum { TURNS = 300 };
static const void *const key = &key;

struct turn {
    dispatch_queue_t queue;
    dispatch_source_t source, timer;
    dispatch_semaphore_t done;
    mach_port_t port;
    qos_class_t wanted;
    int number, told, timed, cancelled, wrong, resumed;
};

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

static void checked(struct turn *t)
{
    if (qos_class_self() != t->wanted || dispatch_get_specific(key) != t)
        t->wrong++;
}

static void on_port(void *context)
{
    struct turn *t = context;
    struct { mach_msg_header_t header; char trailer[128]; } m;
    checked(t);
    if (!t->resumed)
        t->wrong++;
    if (mach_msg(&m.header, MACH_RCV_MSG | MACH_RCV_TIMEOUT, 0, sizeof(m), t->port, 0, MACH_PORT_NULL) != KERN_SUCCESS || m.header.msgh_id != t->number)
        t->wrong++;
    t->told++;
    dispatch_semaphore_signal(t->done);
}

static void on_timer(void *context)
{
    struct turn *t = context;
    checked(t);
    t->timed++;
    dispatch_semaphore_signal(t->done);
}

static void on_cancel(void *context)
{
    struct turn *t = context;
    checked(t);
    t->cancelled++;
    dispatch_semaphore_signal(t->done);
}

static void on_block(void *context)
{
    checked(context);
    dispatch_semaphore_signal(((struct turn *)context)->done);
}

static int waited(struct turn *t, int times)
{
    for (int i = 0; i < times; i++)
        if (dispatch_semaphore_wait(t->done, dispatch_time(DISPATCH_TIME_NOW, 5 * NSEC_PER_SEC)))
            return 0;
    return 1;
}

static int turn(struct turn *t, int number)
{
    *t = (struct turn){ .number = number, .wanted = number % 2 ? QOS_CLASS_UTILITY : QOS_CLASS_USER_INITIATED, .done = dispatch_semaphore_create(0) };
    if (mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_RECEIVE, &t->port) != KERN_SUCCESS)
        return 0;
    t->queue = dispatch_queue_create("turn", dispatch_queue_attr_make_with_qos_class(DISPATCH_QUEUE_SERIAL, t->wanted, 0));
    dispatch_queue_set_specific(t->queue, key, t, NULL);
    t->source = dispatch_source_create(DISPATCH_SOURCE_TYPE_MACH_RECV, t->port, 0, t->queue);
    t->timer = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, t->queue);
    dispatch_set_context(t->source, t);
    dispatch_set_context(t->timer, t);
    dispatch_source_set_event_handler_f(t->source, on_port);
    dispatch_source_set_cancel_handler_f(t->source, on_cancel);
    dispatch_source_set_event_handler_f(t->timer, on_timer);
    dispatch_source_set_cancel_handler_f(t->timer, on_cancel);
    dispatch_source_set_timer(t->timer, dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_MSEC), DISPATCH_TIME_FOREVER, 0);
    t->resumed = number % 5 != 0;
    dispatch_activate(t->source);
    if (!t->resumed)
        dispatch_suspend(t->source);
    dispatch_activate(t->timer);
    dispatch_async_f(t->queue, t, on_block);
    mach_msg_header_t m = { .msgh_bits = MACH_MSGH_BITS(MACH_MSG_TYPE_MAKE_SEND, 0), .msgh_size = sizeof(m), .msgh_remote_port = t->port, .msgh_id = number };
    return mach_msg(&m, MACH_SEND_MSG, sizeof(m), 0, MACH_PORT_NULL, 0, MACH_PORT_NULL) == KERN_SUCCESS;
}

int main(void)
{
    static struct turn t[2];
    int right = 0, first = 0;
    for (int i = 0; i < TURNS; i += 2) {
        if (!turn(&t[0], i) || !turn(&t[1], i + 1))
            break;
        for (int k = 0; k < 2; k++) {
            struct turn *x = &t[k];
            int ok = waited(x, x->resumed ? 3 : 2);
            if (!x->resumed) {
                ok &= x->told == 0;
                x->resumed = 1;
                dispatch_resume(x->source);
                ok &= waited(x, 1);
            }
            dispatch_source_cancel(x->source);
            dispatch_source_cancel(x->timer);
            ok &= waited(x, 2) && x->told == 1 && x->timed == 1 && x->cancelled == 2 && x->wrong == 0;
            if (!ok)
                printf("ROW turn %d FAIL told %d timed %d cancelled %d wrong %d\n", x->number, x->told, x->timed, x->cancelled, x->wrong);
            right += ok;
            dispatch_release(x->source);
            dispatch_release(x->timer);
            dispatch_release(x->queue);
            mach_port_mod_refs(mach_task_self(), x->port, MACH_PORT_RIGHT_RECEIVE, -1);
        }
        if (i == 40)
            first = threads();
    }
    int most = threads();
    printf("ROW turns %s %d of %d right\n", right == TURNS ? "PASS" : "FAIL", right, TURNS);
    int left = most;
    for (int i = 0; i < 20 && left > first; i++) {
        sleep(1);
        left = threads();
    }
    printf("ROW threads %s after forty turns %d, after all %d, after a rest %d\n", left <= first ? "PASS" : "FAIL", first, most, left);
    return right != TURNS || left > first;
}
