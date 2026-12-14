#ifndef FROSTLINE_SPRINGBOARD_SERVICES_WIRE_H
#define FROSTLINE_SPRINGBOARD_SERVICES_WIRE_H
/* Pure wire rules for DisplayHost's com.apple.springboard.backgroundappservices (springboard_services_server.h).
 *
 * MEASURED from the 23F77 SpringBoardServices client (dyld cache image, not copied code):
 *   SBSCopyDisplayIdentifiers -> -[_SBSDisplayIdentifiersCache ...] -> SBGetDisplayIdentifiers(SBSSpringBoardBackgroundServerPort(), ...)
 *   SBSSpringBoardBackgroundServerPort = bootstrap_look_up("com.apple.springboard.backgroundappservices")
 *   request:  header only, 24 bytes, msgh_id 200006, bits 0x1513 (COPY_SEND remote, MAKE_SEND_ONCE reply)
 *   reply:    msgh_id 200106; complex, 56 bytes: one OOL descriptor (type 1) whose size equals the trailing count;
 *             or the 36-byte mig_reply_error_t, whose nonzero RetCode the client returns
 *   payload:  -[NSPropertyListSerialization propertyListWithData:options:0 ...] of the OOL bytes (an array of bundle ids)
 *   change:   the cache re-reads after the Darwin notification com.apple.springboard.display-identifiers.changed
 *
 * Boundary: the port is registered only in this device's bootstrap registry, served by this device's own darlingserver;
 * no process of another device or member can reach it. The euid check below is parity and defence in depth inside the
 * device, not the boundary (every guest process of the device shares one darlingserver).
 *
 * Rules (each has a negative test in tests/test_springboard_services_wire.py, with mutation checks):
 *   1. Only a caller with a kernel audit token (trailer present, pid > 0, nonzero audit version word) whose effective
 *      uid is DisplayHost's own is answered. Anything else is dropped: the client's send-once right is destroyed and
 *      its call fails, never with data.
 *   2. Any malformed request is dropped: shorter than a header, complex (no rights or memory are accepted), no
 *      send-once reply right, or the known id with a body. `received` is the size the kernel wrote (msgh_size).
 *   3. A well-formed request with any other id is answered MIG_BAD_ID (-303), as a MIG server's demux answers an id it
 *      does not serve; nothing else on this service is implemented.
 *   4. The reply carries at most SBS_MAX_IDS ids and SBS_MAX_PLIST bytes; over either bound the answer is an error
 *      reply, never a truncated list. */
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#define SBS_SERVICE "com.apple.springboard.backgroundappservices"
#define SBS_CHANGED_NOTIFICATION "com.apple.springboard.display-identifiers.changed"
#define SBS_GET_DISPLAY_IDENTIFIERS 200006
#define SBS_REPLY_DELTA 100
#define SBS_MAX_IDS 2048
#define SBS_MAX_PLIST (512u * 1024u)
#define SBS_MIG_BAD_ID (-303)
#define SBS_KERN_FAILURE 5
#define SBS_KERN_RESOURCE_SHORTAGE 6

#define SBS_BITS_COMPLEX 0x80000000u
#define SBS_PORT_SEND_ONCE 18u          /* MACH_MSG_TYPE_PORT_SEND_ONCE: a received reply right */
#define SBS_OOL_DESCRIPTOR 1u           /* MACH_MSG_OOL_DESCRIPTOR */
#define SBS_VIRTUAL_COPY 1u             /* MACH_MSG_VIRTUAL_COPY */
#define SBS_NDR 0x0000000100000000ull   /* NDR_record: little-endian int_rep */

struct sbs_header { uint32_t bits, size, remote, local, voucher; int32_t id; };

#pragma pack(push, 4)
struct sbs_ids_reply {
    struct sbs_header head;
    uint32_t descriptors;
    uint64_t address;
    uint8_t pad1, deallocate, copy, type;
    uint32_t size;
    uint64_t ndr;
    uint32_t count;
};
struct sbs_error_reply { struct sbs_header head; uint64_t ndr; int32_t retcode; };
#pragma pack(pop)
_Static_assert(sizeof(struct sbs_header) == 24, "mach_msg_header_t");
_Static_assert(sizeof(struct sbs_ids_reply) == 56, "measured client: reply size 0x38");
_Static_assert(offsetof(struct sbs_ids_reply, type) == 39, "measured client: descriptor type at 0x27");
_Static_assert(offsetof(struct sbs_ids_reply, size) == 40, "measured client: descriptor size at 0x28");
_Static_assert(offsetof(struct sbs_ids_reply, count) == 52, "measured client: count at 0x34");
_Static_assert(sizeof(struct sbs_error_reply) == 36, "mig_reply_error_t");

enum sbs_action { SBS_DROP = 0, SBS_ANSWER_IDS = 1, SBS_ANSWER_BAD_ID = 2 };

/* audit: the 8 audit token words of a mach_msg_audit_trailer_t; trailer_size: its msgh_trailer_size; need: the size of a
 * full audit trailer. Returns 1 only for a kernel-stamped caller running as self_euid. */
static inline int sbs_caller_ok(const uint32_t *audit, uint32_t trailer_size, uint32_t need, uint32_t self_euid) {
    if (!audit || !need || trailer_size < need) return 0;
    if ((int32_t)audit[5] <= 0) return 0;      /* pid */
    if (!audit[7]) return 0;                   /* audit version word */
    if (audit[1] != self_euid) return 0;       /* euid: this device's user */
    return 1;
}

static inline enum sbs_action sbs_classify(const struct sbs_header *h, size_t received, int caller_ok) {
    if (!h || received < sizeof *h) return SBS_DROP;
    if (h->bits & SBS_BITS_COMPLEX) return SBS_DROP;
    if ((h->bits & 0x1fu) != SBS_PORT_SEND_ONCE || !h->remote) return SBS_DROP;
    if (!caller_ok) return SBS_DROP;
    if (h->id == SBS_GET_DISPLAY_IDENTIFIERS) return received == sizeof *h ? SBS_ANSWER_IDS : SBS_DROP;
    return SBS_ANSWER_BAD_ID;
}

/* 0 when a list of count ids serialized to bytes may be sent, else the error code to answer instead. */
static inline int sbs_payload_error(size_t count, size_t bytes) {
    if (!bytes) return SBS_KERN_FAILURE;
    if (count > SBS_MAX_IDS || bytes > SBS_MAX_PLIST) return SBS_KERN_RESOURCE_SHORTAGE;
    return 0;
}

static inline void sbs_reply_head(struct sbs_header *r, const struct sbs_header *req, uint32_t size, int complex) {
    r->bits = (req->bits & 0x1fu) | (complex ? SBS_BITS_COMPLEX : 0u);
    r->size = size; r->remote = req->remote; r->local = 0; r->voucher = 0;
    r->id = (int32_t)((uint32_t)req->id + (uint32_t)SBS_REPLY_DELTA);   /* any 32-bit id, wrapping as MIG does */
}

static inline void sbs_ids_reply_build(struct sbs_ids_reply *r, const struct sbs_header *req, uint64_t address, uint32_t bytes) {
    memset(r, 0, sizeof *r);
    sbs_reply_head(&r->head, req, sizeof *r, 1);
    r->descriptors = 1; r->address = address; r->deallocate = 1; r->copy = SBS_VIRTUAL_COPY; r->type = SBS_OOL_DESCRIPTOR;
    r->size = bytes; r->ndr = SBS_NDR; r->count = bytes;
}

static inline void sbs_error_reply_build(struct sbs_error_reply *r, const struct sbs_header *req, int32_t retcode) {
    memset(r, 0, sizeof *r);
    sbs_reply_head(&r->head, req, sizeof *r, 0);
    r->ndr = SBS_NDR; r->retcode = retcode;
}

/* Log-once table for ids this service does not serve: 1 the first time an id is seen (while room remains). Once full,
 * later new ids are not logged (the server says so once): accepted, the table only bounds a diagnostic log. */
#define SBS_SEEN_MAX 64
struct sbs_seen { int32_t ids[SBS_SEEN_MAX]; unsigned n; };
static inline int sbs_first_seen(struct sbs_seen *s, int32_t id) {
    if (!s) return 0;
    for (unsigned i = 0; i < s->n && i < SBS_SEEN_MAX; i++) if (s->ids[i] == id) return 0;
    if (s->n >= SBS_SEEN_MAX) return 0;
    s->ids[s->n++] = id;
    return 1;
}
#endif
