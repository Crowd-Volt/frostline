// Run in a Darling guest against the candidate native core.
#include <assert.h>
#include <dlfcn.h>
#include <mach/mach.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdbool.h>
#include <stdint.h>
#include <time.h>

#define MSG2_VECTOR (UINT64_C(1) << 32)
#define RCVD_INVALID_ARGUMENTS ((mach_msg_return_t)0x10004013)

struct message_vector {
    uint64_t data;
    uint64_t receive;
    uint32_t send_size;
    uint32_t receive_size;
};

struct receive_buffer {
    mach_msg_header_t header;
    mach_msg_max_trailer_t trailer;
};

typedef mach_msg_return_t (*msg2_function)(void *, uint64_t, uint64_t, uint64_t,
    uint64_t, uint64_t, uint64_t, uint64_t);

static const uint32_t marker = 0xdecafbad;
static const uint32_t payload = 0x327642db;

static mach_msg_return_t receive_aux(msg2_function msg2, mach_port_t port,
    struct message_vector *vectors, uint32_t count, uint32_t timeout, uint64_t flags)
{
    return msg2(vectors, MSG2_VECTOR | MACH_RCV_MSG | MACH_RCV_TIMEOUT | flags,
        0, 0, 0, (uint64_t)port << 32, count, timeout);
}

static void send_aux(msg2_function msg2, mach_port_t port, int id)
{
    mach_msg_header_t send = {
        .msgh_bits = MACH_MSGH_BITS(MACH_MSG_TYPE_MAKE_SEND, 0),
        .msgh_size = sizeof(send),
        .msgh_remote_port = port,
        .msgh_id = id,
    };
    const uint32_t aux[] = { marker, marker, payload, ~payload };
    struct message_vector vectors[] = {
        { .data = (uintptr_t)&send, .send_size = sizeof(send) },
        { .data = (uintptr_t)aux, .send_size = sizeof(aux) },
    };
    assert(msg2(vectors, MSG2_VECTOR | MACH_SEND_MSG, (UINT64_C(2) << 32) | send.msgh_bits,
        port, (uint64_t)id << 32, 0, 0, 0) == MACH_MSG_SUCCESS);
}

struct waiting_receive {
    msg2_function msg2;
    mach_port_t port;
    atomic_bool ready;
};

static void *wait_for_payload(void *argument)
{
    struct waiting_receive *context = argument;
    struct receive_buffer receive = {0};
    uint32_t aux[] = { marker, marker, marker, marker };
    struct message_vector vectors[] = {
        { .receive = (uintptr_t)&receive, .receive_size = sizeof(receive) },
        { .data = (uintptr_t)aux, .receive_size = sizeof(aux) },
    };
    atomic_store(&context->ready, true);
    assert(receive_aux(context->msg2, context->port, vectors, 2, 5000, 0) == MACH_MSG_SUCCESS);
    assert(receive.header.msgh_id == 89);
    assert(aux[0] == sizeof(aux) && aux[1] == 0 && aux[2] == payload && aux[3] == ~payload);
    return NULL;
}

int main(void)
{
    msg2_function msg2 = (msg2_function)dlsym(RTLD_DEFAULT, "mach_msg2_internal");
    assert(msg2);
    mach_port_t port;
    assert(mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_RECEIVE, &port) == KERN_SUCCESS);
    mach_msg_header_t send = {
        .msgh_bits = MACH_MSGH_BITS(MACH_MSG_TYPE_MAKE_SEND, 0),
        .msgh_size = sizeof(send),
        .msgh_remote_port = port,
        .msgh_id = 87,
    };
    assert(mach_msg(&send, MACH_SEND_MSG, sizeof(send), 0, MACH_PORT_NULL,
        MACH_MSG_TIMEOUT_NONE, MACH_PORT_NULL) == MACH_MSG_SUCCESS);

    struct receive_buffer receive = {0};
    uint32_t aux[] = { marker, marker, marker, marker };
    struct message_vector vectors[] = {
        { .receive = (uintptr_t)&receive, .receive_size = sizeof(receive) },
        { .receive_size = sizeof(aux) },
    };
    assert(receive_aux(msg2, port, vectors, 2, 100, 0) == RCVD_INVALID_ARGUMENTS);
    assert(receive_aux(msg2, port, vectors, 0, 100, 0) == RCVD_INVALID_ARGUMENTS);
    vectors[1].receive = (uintptr_t)aux;
    for (unsigned i = 0; i < 8; ++i) {
        vectors[1].receive_size = i;
        assert(receive_aux(msg2, port, vectors, 2, 100, 0) == RCVD_INVALID_ARGUMENTS);
    }
    assert(aux[0] == marker && receive.header.msgh_id == 0);

    vectors[1].receive_size = sizeof(aux);
    assert(receive_aux(msg2, port, vectors, 2, 100, 0) == MACH_MSG_SUCCESS);
    assert(receive.header.msgh_id == 87);
    assert(aux[0] == 0 && aux[1] == 0 && aux[2] == marker && aux[3] == marker);

    aux[0] = aux[1] = marker;
    assert(receive_aux(msg2, port, vectors, 2, 1, 0) == MACH_RCV_TIMED_OUT);
    assert(aux[0] == marker && aux[1] == marker);

    send_aux(msg2, port, 88);
    vectors[1].receive_size = 8;
    assert(receive_aux(msg2, port, vectors, 2, 100, MACH_RCV_LARGE) == MACH_RCV_TOO_LARGE);
    assert(aux[0] == sizeof(aux) && aux[1] == marker);
    assert(receive_aux(msg2, port, vectors, 1, 100, MACH_RCV_LARGE) == MACH_RCV_TOO_LARGE);
    vectors[1].receive_size = sizeof(aux);
    assert(receive_aux(msg2, port, vectors, 2, 100, 0) == MACH_MSG_SUCCESS);
    assert(receive.header.msgh_id == 88);
    assert(aux[0] == sizeof(aux) && aux[1] == 0 && aux[2] == payload && aux[3] == ~payload);

    struct waiting_receive context = { .msg2 = msg2, .port = port };
    pthread_t receiver;
    assert(pthread_create(&receiver, NULL, wait_for_payload, &context) == 0);
    const struct timespec pause = { .tv_nsec = 20000000 };
    while (!atomic_load(&context.ready))
        nanosleep(&pause, NULL);
    nanosleep(&pause, NULL);
    send_aux(msg2, port, 89);
    assert(pthread_join(receiver, NULL) == 0);

    assert(mach_port_destroy(mach_task_self(), port) == KERN_SUCCESS);
    return 0;
}
