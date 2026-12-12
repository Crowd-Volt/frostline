// Run in a Darling guest against the candidate native core.
// Darling D346: a receive into a buffer shorter than the header plus the requested trailer, without MACH_RCV_LARGE, ends in
// MACH_RCV_TOO_LARGE and the kernel copies out a minimal header and trailer. Modern XNU trims that copyout to the receive
// size (radar 81193887) and refuses a buffer too small for the header; Darling's legacy path copied header + trailer whole,
// so the trailer landed in whatever followed the buffer (the next heap block). Every case here checks the 64 guard bytes
// after the buffer, then that a receive with room for the whole trailer still gets it.
#include <mach/mach.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define GUARD 64
#define FILL 0xA5

static mach_port_t port;
static int failures, cases;

static void send_one(int id)
{
    struct { mach_msg_header_t header; unsigned char body[64]; } message;
    memset(&message, 0, sizeof(message));
    message.header.msgh_bits = MACH_MSGH_BITS(MACH_MSG_TYPE_MAKE_SEND, 0);
    message.header.msgh_size = sizeof(message);
    message.header.msgh_remote_port = port;
    message.header.msgh_id = id;
    memset(message.body, 0x5c, sizeof(message.body));
    kern_return_t kr = mach_msg(&message.header, MACH_SEND_MSG | MACH_SEND_TIMEOUT, sizeof(message), 0, MACH_PORT_NULL, 1000,
        MACH_PORT_NULL);
    if (kr != KERN_SUCCESS) {
        printf("ROW send id=%d kr=%#x FAIL\n", id, kr);
        failures++;
    }
}

static int guard_intact(const unsigned char *buffer, uint32_t size)
{
    for (uint32_t i = size; i < size + GUARD; i++)
        if (buffer[i] != FILL)
            return 0;
    return 1;
}

int main(void)
{
    if (mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_RECEIVE, &port) != KERN_SUCCESS) {
        printf("VERDICT FAIL port\n");
        return 1;
    }
    /* trailer elements and the trailer size each one requests */
    static const struct { int elements; uint32_t trailer; } trailers[] = {
        { MACH_RCV_TRAILER_NULL, 8 }, { MACH_RCV_TRAILER_SEQNO, 12 }, { MACH_RCV_TRAILER_SENDER, 20 },
        { MACH_RCV_TRAILER_AUDIT, 52 }, { MACH_RCV_TRAILER_CTX, 60 }, { MACH_RCV_TRAILER_AV, 68 },
    };
    static const uint32_t sizes[] = { 8, 16, 20, 24, 28, 32, 36, 44, 48, 56, 64, 72, 76, 80, 84, 88 };
    static unsigned char buffer[512];
    int id = 100;
    for (size_t t = 0; t < sizeof(trailers) / sizeof(trailers[0]); t++) {
        mach_msg_option_t options = MACH_RCV_MSG | MACH_RCV_TIMEOUT | MACH_RCV_TRAILER_TYPE(MACH_MSG_TRAILER_FORMAT_0) |
            MACH_RCV_TRAILER_ELEMENTS(trailers[t].elements);
        for (size_t s = 0; s < sizeof(sizes) / sizeof(sizes[0]); s++) {
            uint32_t size = sizes[s];
            if (size >= sizeof(mach_msg_header_t) + trailers[t].trailer)
                continue;
            memset(buffer, FILL, sizeof(buffer));
            send_one(++id);
            kern_return_t kr = mach_msg((mach_msg_header_t *)buffer, options, 0, size, port, 1000, MACH_PORT_NULL);
            const mach_msg_header_t *header = (const mach_msg_header_t *)buffer;
            int ok = guard_intact(buffer, size);
            if (size >= sizeof(mach_msg_header_t))
                ok = ok && kr == MACH_RCV_TOO_LARGE && header->msgh_id == id && header->msgh_size == sizeof(mach_msg_header_t);
            else
                ok = ok && (kr == MACH_RCV_TOO_LARGE || kr == MACH_RCV_INVALID_DATA) && buffer[0] == FILL;
            cases++;
            if (!ok) {
                failures++;
                uint64_t past;
                memcpy(&past, buffer + size, sizeof(past));
                printf("ROW short elements=%d trailer=%u size=%u kr=%#x guard=%s past=%#llx FAIL\n", trailers[t].elements,
                    trailers[t].trailer, size, kr, guard_intact(buffer, size) ? "intact" : "written", (unsigned long long)past);
            }
        }
        /* room for the message and the whole trailer: delivered, trailer complete, nothing past it */
        uint32_t full = sizeof(mach_msg_header_t) + 64 + trailers[t].trailer;
        memset(buffer, FILL, sizeof(buffer));
        send_one(++id);
        kern_return_t kr = mach_msg((mach_msg_header_t *)buffer, options, 0, full, port, 1000, MACH_PORT_NULL);
        const mach_msg_header_t *header = (const mach_msg_header_t *)buffer;
        const mach_msg_trailer_t *trailer = (const mach_msg_trailer_t *)(buffer + header->msgh_size);
        cases++;
        if (kr != MACH_MSG_SUCCESS || header->msgh_id != id || header->msgh_size != sizeof(mach_msg_header_t) + 64 ||
            trailer->msgh_trailer_size != trailers[t].trailer || !guard_intact(buffer, full)) {
            failures++;
            printf("ROW full elements=%d size=%u kr=%#x id=%d trailer_size=%u guard=%s FAIL\n", trailers[t].elements, full, kr,
                header->msgh_id, trailer->msgh_trailer_size, guard_intact(buffer, full) ? "intact" : "written");
        }
    }
    mach_port_destroy(mach_task_self(), port);
    printf("VERDICT %s cases=%d failures=%d\n", failures ? "FAIL" : "PASS", cases, failures);
    return failures ? 1 : 0;
}
