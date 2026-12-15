/* Owned com.apple.iohideventsystem transport for ONE audited app generation.
 *
 * This is the Mach/shared-memory queue transport the genuine IOHIDEventSystemClient
 * (type 2, the BKS/UIKit eventfetch client) consumes. It is NOT the BoardServices
 * HID policy domain (arm-hid-delivery) and shares no rights with it, UIS or CA.
 * Wire facts come from the pinned 23F77 IOKit (bb948cde...) server stubs; see
 * the operational handoff for every offset.
 *
 * Supported, real operations only:
 *  - io_hideventsystem_open 70000 -> 70100: kernel audit trailer must equal the
 *    lease's frozen eight-word child audit. Type 2 is the primary: one connection per
 *    generation, the only one events reach. Other types (0..4) from that same audit
 *    are readers (iohid_open_policy.h; GameController's GCKeyboard client is type 1):
 *    at most 4, the keyboard service only, each with its own idle queue that no event
 *    or notification ever reaches, and 70002 (a send-only plist) recorded, not kept.
 *    Reply carries a real per-client connection send right (MOVE_SEND).
 *  - io_hideventsystem_copy_matching_services 70001 -> 70101 publishes one
 *    transport-owned digitizer service record. The same nonzero ServiceID is
 *    the sender ID used by the owned touch builder.
 *  - cache clear 70003, service classification/property calls 70006/70011/
 *    70012/70014, and record-change registration 70024 use their pinned MIG
 *    request/reply shapes.
 *  - io_hideventsystem_queue_create 70015 -> 70115 on that connection: capacity
 *    0x4000/0x8000/0x20000 (the pinned client values); the provider allocates
 *    round_up(capacity + 0x28, page), writes the IOHIDEventQueueCreate header and
 *    returns a MAP_MEM_VM_SHARE memory entry (COPY_SEND). The client's received
 *    notification right is retained.
 *  - io_hideventsystem_queue_start/stop 70016/70017: send-only. Stop also drains
 *    the ring, as the server's IOHIDEventQueueStop (0x462c4) dequeues every entry.
 *  - A data-available notification (bits 0x13, size 24, id 0), as
 *    IOHIDEventQueueNotify / __IODataQueueSendDataAvailableNotification send it.
 * Every other routine with a reply right gets a generic MIG error reply
 * (kIOReturnUnsupported for 70001..70028, MIG_BAD_ID otherwise); unsupported
 * send-only messages are destroyed and recorded. No 75000-series callback is
 * needed for the service that exists before the client's initial refresh.
 *
 * Event publication: the transport writes the shared ring exactly as
 * __IODataQueueEnqueue does (iohid_ring.h). It never builds, interprets or
 * guesses event bytes. Bytes come only from a registered serializer (below),
 * which is compiled out unless ARM_IOHID_TRANSPORT_PUBLISH is defined; without
 * it every publish is refused with ENOTSUP.
 *
 * Lifetime: create allocates the service receive right and starts one responder
 * thread. Retire is terminal and idempotent: it destroys the service and
 * connection receive rights (clients see server death), releases received rights
 * and the memory entry, and calls retire_admission. The ring mapping stays until
 * process exit so a concurrent reader never touches unmapped memory. */
#ifndef CV_IOHID_TRANSPORT_H
#define CV_IOHID_TRANSPORT_H
#include <mach/mach.h>
#include <stddef.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

struct cv_iohid_transport;

struct cv_iohid_transport_inputs {
 /* The frozen full eight-word kernel audit of the one owned app child and its
  * live provider generation (nonzero). Returns nonzero once that child or
  * generation is gone. Called on the responder thread and from publish/notify
  * with the transport lock held: must not block or call back into the transport. */
 int (*read_live_lease)(void *context, audit_token_t *audit, uint64_t *generation);
 /* Publication-only owner gate. Required before registering a serializer.
  * Called with the transport mutex held, AFTER private serialization. Under
  * the owner's lease mutex, revalidate the expected full audit and generation
  * and invoke commit exactly once only if live. All external owner lease
  * invalidations MUST hold that same mutex. Lock order is transport -> owner;
  * never enter transport APIs or run serialization from this callback.
  * commit is a bounded pure ring write (no Mach/Apple calls). Return its result
  * unchanged; return nonzero WITHOUT invoking it if the lease is invalid. */
 int (*with_live_lease)(void *context, const audit_token_t *expected_audit,
                        uint64_t expected_generation, int (*commit)(void *), void *commit_context);
 /* Called once, after retirement, without the transport lock: withdraw the
  * exact-name bootstrap admission of the service right. */
 void (*retire_admission)(void *context);
 /* One bounded JSON object (no newline). Optional. */
 void (*record_json)(void *context, const char *bytes, size_t length);
 void *context;
};

/* Allocates the service receive right, a port set and the responder thread.
 * The caller admits cv_iohid_transport_service_port() at the exact name
 * com.apple.iohideventsystem only after this returns 0. */
int cv_iohid_transport_create(const struct cv_iohid_transport_inputs *inputs, struct cv_iohid_transport **out);
/* The service right (receive + one send) the bootstrap lookup copies. 0 once retired. */
mach_port_t cv_iohid_transport_service_port(struct cv_iohid_transport *transport);
/* Nonzero only while the transport-owned digitizer service is live. This exact
 * value is serialized as ServiceID in 70001 and used as IOHIDEvent.senderID. */
uint64_t cv_iohid_transport_registry_id(struct cv_iohid_transport *transport);
/* Nonzero only while the transport-owned keyboard service (page 7 / usage 6) is live. */
uint64_t cv_iohid_transport_keyboard_registry_id(struct cv_iohid_transport *transport);
/* Terminal. Reason is a short static string recorded in evidence. */
void cv_iohid_transport_retire(struct cv_iohid_transport *transport, const char *reason);

struct cv_iohid_transport_state {
 int opened, queue_created, started, retired;
 uint32_t client_type, capacity, head, tail;
 uint64_t region_size, generation;
 audit_token_t audit;
 /* Provider-side replica of the client's mach_vm_map(entry) call: 1 when it
  * mapped at a distinct address and read back the written header. */
 int alias_header_matched;
 unsigned opens, queue_creates, starts, stops, refusals, notifications, notification_timeouts;
};
int cv_iohid_transport_copy_state(struct cv_iohid_transport *transport, struct cv_iohid_transport_state *out);

/* IOHIDEventQueueNotify-equivalent: only while opened, created, started and
 * live. Returns 0 when a send was attempted; *send_result is mach_msg's result
 * (MACH_SEND_TIMED_OUT means one notification is already pending: the client's
 * IODataQueueAllocateNotificationPort sets qlimit 1). Carries no payload. */
int cv_iohid_transport_notify(struct cv_iohid_transport *transport, kern_return_t *send_result);

/* ---- Publication boundary (joined with a grounded serializer) ----
 *
 * Mirrors IOHIDEventQueueEnqueue(queue, event): the entry size is
 * ((IOHIDEventGetDataLengthInternal(event) - 1) & ~3) + 4 and the entry bytes
 * are IOHIDEventReadBytesInternal(event, entry + 4, size). The genuine app
 * consumer decodes them with IOHIDEventCreateWithBytesInternal.
 * iohid_scratch_serializer.h provides the grounded implementation: genuine
 * IOHIDEventQueueEnqueue into a provider-private scratch queue, then genuine
 * IOHIDEventQueueDequeueCopy decode before anything reaches the app's ring.
 *
 * Obligations of the serializer (not checked by this transport):
 *  - writes the genuine queue entry of a complete, valid event; public
 *    IOHIDEventCreateData output is NOT established as equal;
 *  - event semantics (type, flags, sender id, timestamps, digitizer tree,
 *    BKS attributes, destination context) are entirely the builder's;
 *  - `event` (a CVIOHIDEventRef / IOHIDEventRef) is caller-owned and borrowed
 *    only for the duration of one publish call; neither side retains it;
 *  - `destination` is transport-owned private staging of `capacity` bytes,
 *    valid only during the call, never the shared ring;
 *  - provenance is a static string naming the grounding evidence.
 * Obligations of this transport: refuse unless the connection, queue and start
 * are live for the same audit+generation the caller expects; copy the staged
 * entry into the ring with the binary's rules (all-or-nothing: the tail release
 * is the single publication point, so no publication is ever ambiguous);
 * notify exactly when the binary would; report ring and notification results
 * separately. Enqueue, notification or head movement is never an input/UI claim. */
struct cv_iohid_event_serializer {
 int (*serialize)(void *context, const void *event, void *destination, uint32_t capacity, uint32_t *size);
 void *context;
 const char *provenance;
};
/* ENOTSUP unless built with ARM_IOHID_TRANSPORT_PUBLISH. Set once. */
int cv_iohid_transport_set_serializer(struct cv_iohid_transport *transport, const struct cv_iohid_event_serializer *serializer);

struct cv_iohid_publish_result {
 uint32_t ring_result;         /* 0, kIOReturnOverrun, kIOReturnUnderrun, or kIOReturnNotOpen when not started */
 uint32_t entry_size, head, tail;
 int notified;                 /* a data-available send was attempted */
 kern_return_t notify_result;
};
int cv_iohid_transport_publish(struct cv_iohid_transport *transport, const void *event,
                               const audit_token_t *expected_audit, uint64_t expected_generation,
                               struct cv_iohid_publish_result *out);

/* lab 2 C106: event-injector clients. On a device, XCTest's testmanagerd synthesizes Home presses, touches and keys as an
 * IOHIDEventSystemClient that creates a virtual service and dispatches events through it into backboardd's event system.
 * This is that server role for such clients, separate from the app's lease-bound transport above: any process the
 * bootstrap hands this right to may open (any client type), create/remove virtual services and dispatch events; every
 * dispatched event is decoded with the genuine IOHIDEventCreateWithDataInternal (matching the client wire format) and handed to `sink` (borrowed for the call, on
 * the responder thread). Routines it does not serve are answered kIOReturnUnsupported. MIG ids from the 23F77 IOKit
 * server table (iohideventsystem 70000..70028): dispatch_event 70005, create_virtual_service 70026,
 * remove_virtual_service 70027, dispatch_event_for_virtual_service 70028. */
typedef void (*cv_iohid_injector_sink)(void *context, const void *event, uint64_t service_id, int sender_pid);
int cv_iohid_injector_start(cv_iohid_injector_sink sink, void *sink_context,
                            void (*record_json)(void *, const char *, size_t), void *record_context,
                            mach_port_t *service_send);

#ifdef __cplusplus
}
#endif
#endif
