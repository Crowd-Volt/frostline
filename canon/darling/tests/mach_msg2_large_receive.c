/* D387 guest probe: a message that does not fit the first receive is fetched by a second one, as libdispatch does it.
 * libdispatch takes messages in with one kevent call that has a fixed room. One that does not fit is only announced
 * (MACH_RCV_TOO_LARGE with its size and its port), and libdispatch fetches it with mach_msg2: two vectors, a trailer request, a
 * voucher and, for a reply, MACH_MSG_STRICT_REPLY. That call was refused for its options, and libdispatch does not ask twice.
 * Checked: every trailer a receive can ask for has the size and the content asked for; with room for exactly the message and its
 * trailer and with one byte more it arrives, with one byte less it stays first in its queue and the fetch brings it, over mach_msg2
 * and over kevent_qos; no option bit is refused; and over one XPC connection, answers that arrive together and make far more than 32 KB, and messages of 1 to
 * 100 KB, all arrive, the messages in the order they were sent, with their bytes and the sender's audit token.
 * No service, no network. Arguments: answers (200), KB in each (7). Exits 0 when every check holds. */
#include <bsm/audit.h>
#include <dispatch/dispatch.h>
#include <dlfcn.h>
#include <errno.h>
#include <mach/mach.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/event.h>
#include <unistd.h>
#include <xpc/xpc.h>

#define VECTOR (UINT64_C(1) << 32)
#define STRICT_REPLY 0x200
/* what libdispatch passes for a reply that did not fit */
#define FETCH (VECTOR | MACH_RCV_MSG | MACH_RCV_LARGE_IDENTITY | MACH_RCV_TIMEOUT | MACH_RCV_VOUCHER | STRICT_REPLY | \
    MACH_RCV_TRAILER_ELEMENTS(MACH_RCV_TRAILER_AV))
#define TRAILER ((unsigned)sizeof(mach_msg_mac_trailer_t))

struct vector { uint64_t data, receive; uint32_t send_size, receive_size; };
struct kevent_qos { uint64_t ident; int16_t filter; uint16_t flags; int32_t qos; uint64_t udata; uint32_t fflags, xflags; int64_t data; uint64_t ext[4]; };
typedef mach_msg_return_t (*msg2_function)(void *, uint64_t, uint64_t, uint64_t, uint64_t, uint64_t, uint64_t, uint64_t);
int kevent_qos(int, const struct kevent_qos *, int, struct kevent_qos *, int, void *, size_t *, unsigned);

static msg2_function msg2;
static audit_token_t self;
static int failed;

static void row(const char *name, bool ok, const char *detail)
{
    printf("ROW %-52s %s %s\n", name, ok ? "ok" : "FAIL", detail);
    fflush(stdout);
    failed += !ok;
}

static uint8_t byte_of(int id, size_t at) { return (uint8_t)(id * 31 + at * 7 + (at >> 8)); }

static void send_plain(mach_port_t port, int id, unsigned size)
{
    mach_msg_header_t *send = calloc(1, size);
    send->msgh_bits = MACH_MSGH_BITS(MACH_MSG_TYPE_MAKE_SEND, 0);
    send->msgh_size = size;
    send->msgh_remote_port = port;
    send->msgh_id = id;
    for (size_t i = sizeof(*send); i < size; i++)
        ((uint8_t *)send)[i] = byte_of(id, i);
    if (mach_msg(send, MACH_SEND_MSG, size, 0, MACH_PORT_NULL, MACH_MSG_TIMEOUT_NONE, MACH_PORT_NULL) != MACH_MSG_SUCCESS)
        abort();
    free(send);
}

static mach_msg_return_t receive(mach_port_t port, void *buffer, uint32_t room, uint64_t options, uint32_t aux[4])
{
    struct vector vectors[2] = { { .data = (uintptr_t)buffer, .receive_size = room }, { .data = (uintptr_t)aux, .receive_size = 16 } };
    return msg2(vectors, options, 0, 0, 0, (uint64_t)port << 32, 2, 0);
}

/* what is wrong with a received message: its header, its bytes, its trailer */
static const char *judge(const uint8_t *message, int id, unsigned size, unsigned elements)
{
    static const unsigned sizes[16] = { sizeof(mach_msg_trailer_t), sizeof(mach_msg_seqno_trailer_t), sizeof(mach_msg_security_trailer_t),
        sizeof(mach_msg_audit_trailer_t), sizeof(mach_msg_context_trailer_t), 0, 0, sizeof(mach_msg_mac_trailer_t), sizeof(mach_msg_mac_trailer_t) };
    const mach_msg_header_t *header = (const mach_msg_header_t *)message;
    const mach_msg_mac_trailer_t *trailer = (const mach_msg_mac_trailer_t *)(message + size);
    if (header->msgh_id != id || header->msgh_size != size)
        return "another message";
    for (size_t i = sizeof(*header); i < size; i++)
        if (message[i] != byte_of(id, i))
            return "other bytes";
    if (trailer->msgh_trailer_type != MACH_MSG_TRAILER_FORMAT_0 || trailer->msgh_trailer_size != sizes[elements])
        return "a trailer of another size";
    if (elements >= MACH_RCV_TRAILER_SENDER && trailer->msgh_sender.val[0] != getuid())
        return "another sender in the trailer";
    if (elements >= MACH_RCV_TRAILER_AUDIT && memcmp(&trailer->msgh_audit, &self, sizeof(self)))
        return "another audit token in the trailer";
    if (elements >= MACH_RCV_TRAILER_CTX && trailer->msgh_context != 0x1234567)
        return "another context in the trailer";
    return NULL;
}

static void trailers(mach_port_t port)
{
    static const struct { unsigned elements, size; const char *name; } asked[] = {
        { MACH_RCV_TRAILER_NULL, 8, "trailer: none asked" }, { MACH_RCV_TRAILER_SEQNO, 12, "trailer: sequence number" },
        { MACH_RCV_TRAILER_SENDER, 20, "trailer: sender" }, { MACH_RCV_TRAILER_AUDIT, 52, "trailer: audit token" },
        { MACH_RCV_TRAILER_CTX, 60, "trailer: context" }, { MACH_RCV_TRAILER_AV, 68, "trailer: access vector" },
        { MACH_RCV_TRAILER_LABELS, 68, "trailer: labels" } };
    uint8_t *buffer = malloc(4096);
    int id = 100;
    unsigned sequence = 0;
    for (unsigned i = 0; i < sizeof(asked) / sizeof(asked[0]); i++, id++) {
        char detail[160] = "";
        uint64_t options = (FETCH & ~(uint64_t)MACH_RCV_TRAILER_MASK) | MACH_RCV_TRAILER_ELEMENTS(asked[i].elements);
        uint32_t aux[4] = { ~0u, ~0u, ~0u, ~0u };
        send_plain(port, id, 1024);
        memset(buffer, 0xee, 4096);
        /* one byte less than the message and this trailer: it must stay, and say its size and its port */
        mach_msg_return_t under = receive(port, buffer, 1024 + asked[i].size - 1, options | MACH_RCV_LARGE, aux);
        mach_msg_header_t *header = (mach_msg_header_t *)buffer;
        bool named = header->msgh_size == 1024 && header->msgh_local_port == port;
        mach_msg_return_t exact = receive(port, buffer, 1024 + asked[i].size, options, aux);
        const char *wrong = exact ? "refused" : judge(buffer, id, 1024, asked[i].elements);
        unsigned got = ((mach_msg_seqno_trailer_t *)(buffer + 1024))->msgh_seqno;
        if (!exact && !wrong && asked[i].elements >= MACH_RCV_TRAILER_SEQNO && got != sequence)
            wrong = "another sequence number";
        for (unsigned k = 1024 + asked[i].size; !exact && !wrong && k < 4096; k++)
            if (buffer[k] != 0xee)
                wrong = "written past the trailer";
        if (!exact && !wrong && aux[0] != 0)
            wrong = "auxiliary data that was not sent";
        snprintf(detail, sizeof(detail), "one byte under 0x%x %s, exact 0x%x %s", under, named ? "named" : "NOT NAMED", exact, wrong ? wrong : "right");
        row(asked[i].name, under == MACH_RCV_TOO_LARGE && named && !wrong, detail);
        sequence++;
        if (exact)      /* leave the queue empty for the next row */
            mach_msg(header, MACH_RCV_MSG | MACH_RCV_TIMEOUT, 0, 4096, port, 0, MACH_PORT_NULL);
    }
    free(buffer);
}

/* XNU clears the option bits it does not know, so a send and a receive work with any of them. (What XNU does refuse, and our core
 * does not, is a mach_msg2 send that names no kind of destination or more than one: ipc_preflight_msg_option64,
 * osfmk/ipc/ipc_policy.c:241, xnu-12377.121.6. The sends below name none.) MACH_RCV_SYNC_WAIT
 * asks for more: the port must be the thread's special reply port, and this one is not (MACH_RCV_INVALID_NOTIFY). */
static void option_bits(mach_port_t port)
{
    char detail[200] = "";
    int sends = 0, receives = 0;
    for (int bit = 2; bit < 64; bit++) {
        uint64_t option = VECTOR | UINT64_C(1) << bit, expected = option & 0x4000 ? 0x10004007 : MACH_MSG_SUCCESS;
        mach_msg_header_t send = { .msgh_bits = MACH_MSGH_BITS(MACH_MSG_TYPE_MAKE_SEND, 0), .msgh_size = sizeof(send),
            .msgh_remote_port = port, .msgh_id = 300 + bit };
        struct vector vector = { .data = (uintptr_t)&send, .send_size = sizeof(send) };
        struct { mach_msg_header_t header; mach_msg_max_trailer_t trailer; } got = { 0 };
        uint32_t aux[4];
        mach_msg_return_t kr = msg2(&vector, option | MACH_SEND_MSG, UINT64_C(1) << 32 | send.msgh_bits, port, (uint64_t)send.msgh_id << 32, 0, 0, 0);
        if (kr)
            send_plain(port, 300 + bit, sizeof(send));
        sends += !kr;
        mach_msg_return_t rc = receive(port, &got, sizeof(got), option | MACH_RCV_MSG | MACH_RCV_TIMEOUT, aux);
        receives += rc == expected && (rc || got.header.msgh_id == 300 + bit);
        if ((kr || rc != expected) && strlen(detail) < 150)
            snprintf(detail + strlen(detail), sizeof(detail) - strlen(detail), " bit %d: send 0x%x receive 0x%x;", bit, kr, rc);
        if (rc)
            receive(port, &got, sizeof(got), VECTOR | MACH_RCV_MSG | MACH_RCV_TIMEOUT, aux);
    }
    char line[260];
    snprintf(line, sizeof(line), "%d of 62 sends, %d of 62 receives;%s", sends, receives, detail);
    row("options: every single bit", sends == 62 && receives == 62, line);
}

/* what is still refused leaves a line in the log: auxiliary data over 128 bytes (XNU takes 1024) */
static void refusal(mach_port_t port)
{
    static uint32_t aux[34] = { sizeof(aux) };
    char detail[80];
    mach_msg_header_t send = { .msgh_bits = MACH_MSGH_BITS(MACH_MSG_TYPE_MAKE_SEND, 0), .msgh_size = sizeof(send), .msgh_remote_port = port };
    struct vector vectors[2] = { { .data = (uintptr_t)&send, .send_size = sizeof(send) }, { .data = (uintptr_t)aux, .send_size = sizeof(aux) } };
    mach_msg_return_t kr = 0;
    for (int i = 0; i < 3; i++)
        kr = msg2(vectors, VECTOR | MACH_SEND_MSG, UINT64_C(2) << 32 | send.msgh_bits, port, 0, 0, 0, 0);
    snprintf(detail, sizeof(detail), "0x%x three times; the runner looks for one line", kr);
    row("refused: auxiliary data over 128 bytes", kr != 0, detail);
}

/* one message over kevent_qos into the registration's own buffer with this much room, and the second receive when it does not fit; a second message waits behind it */
static void over_kevent(mach_port_t port, int extra, const char *name)
{
    enum { SIZE = 7312 };
    static int id = 200;
    char detail[200];
    uint8_t *buffer = calloc(1, 65536), *fetched = calloc(1, 65536);
    int queue = kqueue();
    const char *wrong = NULL;
    struct kevent_qos change = { .ident = port, .filter = EVFILT_MACHPORT, .flags = EV_ADD | EV_ENABLE | EV_DISPATCH, .fflags = (uint32_t)(MACH_RCV_MSG |
        MACH_RCV_LARGE | MACH_RCV_LARGE_IDENTITY | MACH_RCV_TRAILER_ELEMENTS(MACH_RCV_TRAILER_AV)),
        .ext = { (uintptr_t)buffer, SIZE + TRAILER + extra } }, event = { 0 };
    send_plain(port, id, SIZE);
    send_plain(port, id + 1, 64);
    errno = 0;
    int n = kevent_qos(queue, &change, 1, NULL, 0, NULL, NULL, 0), error;
    for (int i = 0; n == 0 && i < 500; i++) {       /* 5 s: our backend tells of a message a little after it was sent */
        usleep(10000);
        if ((n = kevent_qos(queue, NULL, 0, &event, 1, NULL, NULL, 1 /* KEVENT_FLAG_IMMEDIATE */)) != 0)
            break;
    }
    error = errno;
    if (n != 1)
        wrong = "no event";
    else if (event.fflags == MACH_MSG_SUCCESS)
        wrong = extra < 0 ? "it fit where there was no room" : judge(buffer, id, SIZE, MACH_RCV_TRAILER_AV);
    else if (event.fflags != MACH_RCV_TOO_LARGE || (uint32_t)event.ext[1] != SIZE || (mach_port_t)event.data != port)
        wrong = "an event without the size or the port";
    else if (extra >= 0)
        wrong = "it did not fit where there was room";
    else {
        uint32_t aux[4] = { 0 };
        mach_msg_return_t kr = receive(port, fetched, SIZE + TRAILER, FETCH, aux);
        wrong = kr ? "the second receive was refused" : judge(fetched, id, SIZE, MACH_RCV_TRAILER_AV);
        if (kr)
            mach_msg((mach_msg_header_t *)fetched, MACH_RCV_MSG | MACH_RCV_TIMEOUT, 0, 65536, port, 0, MACH_PORT_NULL);
    }
    uint32_t aux[4];
    if (receive(port, fetched, 64 + TRAILER, FETCH & ~(uint64_t)(STRICT_REPLY | MACH_RCV_TRAILER_MASK), aux) || ((mach_msg_header_t *)fetched)->msgh_id != id + 1)
        wrong = wrong ? wrong : "the message behind it is not the next one";
    snprintf(detail, sizeof(detail), "%d event 0x%x size %u errno %d: %s", n, event.fflags, (uint32_t)event.ext[1], error, wrong ? wrong : "right");
    row(name, !wrong, detail);
    id += 2;
    close(queue);
    free(buffer);
    free(fetched);
}

/* a dictionary whose text travels inside the message: as many strings of 1000 characters as asked, told apart by number */
static void fill(xpc_object_t message, int number, int strings)
{
    char text[1001] = "";
    xpc_object_t array = xpc_array_create(NULL, 0);
    for (int i = 0; i < strings; i++) {
        for (int k = 0; k < 1000; k++)
            text[k] = 'a' + byte_of(number + i, k) % 26;
        xpc_array_set_string(array, XPC_ARRAY_APPEND, text);
    }
    xpc_dictionary_set_int64(message, "number", number);
    xpc_dictionary_set_value(message, "text", array);
}

static bool filled(xpc_object_t message, int number, int strings)
{
    xpc_object_t array = xpc_dictionary_get_value(message, "text");
    if (xpc_get_type(message) != XPC_TYPE_DICTIONARY || !array || xpc_array_get_count(array) != (size_t)strings || xpc_dictionary_get_int64(message, "number") != number)
        return false;
    for (int i = 0; i < strings; i++) {
        const char *text = xpc_array_get_string(array, i);
        for (int k = 0; k < 1000; k++)
            if (!text || text[k] != 'a' + byte_of(number + i, k) % 26)
                return false;
    }
    return true;
}

static bool from_self(xpc_object_t message)
{
    static void (*token)(xpc_object_t, audit_token_t *);
    audit_token_t got = { 0 };
    if (!token)
        token = (void (*)(xpc_object_t, audit_token_t *))dlsym(RTLD_DEFAULT, "xpc_dictionary_get_audit_token");
    if (token)
        token(message, &got);
    return token && !memcmp(&got, &self, sizeof(self));
}

enum { MOST = 512, STREAM = 10 };
static int ANSWERS = 200, ANSWER = 7;
static const int stream[STREAM] = { 1, 40, 2, 33, 31, 100, 3, 32, 60, 1 };      /* strings, about KB each */

/* answers wanted on a serial queue come through that queue's workloop, on a global queue through the kqueue all worker threads share:
 * only there does one kevent call take in messages of several ports */
static void over_xpc(bool serial)
{
    dispatch_queue_t serving = dispatch_queue_create("probe.server", NULL), asking = dispatch_queue_create("probe.client", NULL), counting = dispatch_queue_create("probe.count", NULL);
    dispatch_semaphore_t sent = dispatch_semaphore_create(0), done = dispatch_semaphore_create(0), last = dispatch_semaphore_create(0);
    static xpc_object_t waiting[MOST]; /* of this connection */
    __block int held = 0, answered = 0, right = 0, signedby = 0, came = 0, inorder = 0, tokens = 0;
    char detail[200];

    xpc_connection_t listener = xpc_connection_create(NULL, serving);
    xpc_connection_set_event_handler(listener, ^(xpc_object_t peer) {
        if (xpc_get_type(peer) != XPC_TYPE_CONNECTION)
            return;
        xpc_connection_set_target_queue(peer, serving);
        xpc_connection_set_event_handler(peer, ^(xpc_object_t request) {
            if (xpc_get_type(request) != XPC_TYPE_DICTIONARY)
                return;
            if (xpc_dictionary_get_bool(request, "stream")) {
                for (int i = 0; i < STREAM; i++) {
                    xpc_object_t message = xpc_dictionary_create(NULL, NULL, 0);
                    fill(message, 500 + i, stream[i]);
                    xpc_connection_send_message(peer, message);
                }
                return;
            }
            waiting[held++] = xpc_retain(request);
            if (held < ANSWERS)
                return;
            for (int i = 0; i < ANSWERS; i++) {        /* all at once, so that they wait for the client together */
                xpc_object_t answer = xpc_dictionary_create_reply(waiting[i]);
                fill(answer, (int)xpc_dictionary_get_int64(waiting[i], "number"), ANSWER);
                xpc_connection_send_message(peer, answer);
            }
            xpc_connection_send_barrier(peer, ^{ dispatch_semaphore_signal(sent); });
        });
        xpc_connection_resume(peer);
    });
    xpc_connection_resume(listener);

    xpc_connection_t client = xpc_connection_create_from_endpoint(xpc_endpoint_create(listener));
    if (serial)
        xpc_connection_set_target_queue(client, asking);
    xpc_connection_set_event_handler(client, ^(xpc_object_t message) {
        if (xpc_get_type(message) != XPC_TYPE_DICTIONARY)
            return;
        int number = (int)xpc_dictionary_get_int64(message, "number") - 500;
        inorder += number == came && number < STREAM && filled(message, 500 + number, stream[number]);
        tokens += from_self(message);
        if (++came == STREAM)
            dispatch_semaphore_signal(last);
    });
    xpc_connection_resume(client);
    for (int i = 0; i < ANSWERS; i++) {
        xpc_object_t request = xpc_dictionary_create(NULL, NULL, 0);
        xpc_dictionary_set_int64(request, "number", i);
        xpc_connection_send_message_with_reply(client, request, serial ? asking : dispatch_get_global_queue(QOS_CLASS_DEFAULT, 0), ^(xpc_object_t answer) {
            bool whole = xpc_get_type(answer) == XPC_TYPE_DICTIONARY && filled(answer, i, ANSWER), token = whole && from_self(answer);
            dispatch_async(counting, ^{
                right += whole;
                signedby += token;
                if (++answered == ANSWERS)
                    dispatch_semaphore_signal(done);
            });
        });
    }
    if (serial)
        dispatch_async(asking, ^{ dispatch_semaphore_wait(sent, dispatch_time(DISPATCH_TIME_NOW, 5 * NSEC_PER_SEC)); });
    dispatch_semaphore_wait(done, dispatch_time(DISPATCH_TIME_NOW, 8 * NSEC_PER_SEC));
    __block int a, r, s;
    dispatch_sync(counting, ^{ a = answered; r = right; s = signedby; });
    snprintf(detail, sizeof(detail), "%d of %d answers, %d with their bytes, %d with the sender's token", a, ANSWERS, r, s);
    row(serial ? "xpc, serial queue: answers that arrive together" : "xpc, global queue: answers that arrive together", a == ANSWERS && r == ANSWERS && s == ANSWERS, detail);

    xpc_object_t start = xpc_dictionary_create(NULL, NULL, 0);
    xpc_dictionary_set_bool(start, "stream", true);
    xpc_connection_send_message(client, start);
    dispatch_semaphore_wait(last, dispatch_time(DISPATCH_TIME_NOW, 8 * NSEC_PER_SEC));
    dispatch_sync(asking, ^{ a = came; r = inorder; s = tokens; });
    snprintf(detail, sizeof(detail), "%d of %d messages, %d in order with their bytes, %d with the sender's token", a, STREAM, r, s);
    row(serial ? "xpc, serial queue: messages of 1 to 100 KB, in order" : "xpc, default queue: messages of 1 to 100 KB, in order", a == STREAM && r == STREAM && s == STREAM, detail);
}

int main(int argc, char **argv)
{
    if (argc > 1)
        ANSWERS = atoi(argv[1]);
    if (argc > 2)
        ANSWER = atoi(argv[2]);
    mach_port_t port;
    mach_msg_type_number_t count = TASK_AUDIT_TOKEN_COUNT;
    msg2 = (msg2_function)dlsym(RTLD_DEFAULT, "mach_msg2_internal");
    if (!msg2 || task_info(mach_task_self(), TASK_AUDIT_TOKEN, (task_info_t)&self, &count) ||
        mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_RECEIVE, &port) || mach_port_set_context(mach_task_self(), port, 0x1234567))
        return 2;
    trailers(port);
    option_bits(port);
    refusal(port);
    over_kevent(port, 0, "kevent: room for exactly the message");
    over_kevent(port, 1, "kevent: one byte more");
    over_kevent(port, -1, "kevent: one byte less, then the second receive");
    over_xpc(true);
    over_xpc(false);
    printf("VERDICT %s\n", failed ? "FAIL" : "PASS");
    return failed != 0;
}
