/* Grounded queue-entry serializer: the genuine server write path on a scratch queue.
 *
 * The pinned server writes an app's ring with IOHIDEventQueueEnqueue (0x84688):
 * IOHIDEventGetDataLengthInternal + IOHIDEventReadBytesInternal, mode 0. This
 * module calls that same exported function, on a provider-private queue built
 * by the genuine IOHIDEventQueueCreateWithVM over a provider-owned
 * MAP_MEM_VM_SHARE entry (IOHIDEventQueueCreate's 0x60003 named/purgeable
 * entry is not implemented by the core), then:
 *  - copies the entry it wrote (size + bytes) out of the scratch ring;
 *  - decodes it with the genuine IOHIDEventQueueDequeueCopy
 *    (IOHIDEventCreateWithBytesInternal) and requires a decoded event of the
 *    same IOHIDEventGetType and IOHIDEventGetTimeStamp, else nothing is returned;
 *  - re-encodes the decoded event and reports byte equality (evidence only).
 * No event is built, edited or inspected beyond those two getters. The scratch
 * queue never reaches any client; its notification right is provider-owned
 * with qlimit 1, as IODataQueueAllocateNotificationPort makes it.
 * Single-threaded per scratch object (the transport calls it under its lock).
 * Objects live until process exit. */
#ifndef CV_IOHID_SCRATCH_SERIALIZER_H
#define CV_IOHID_SCRATCH_SERIALIZER_H
#include <mach/mach.h>
#include <stdint.h>
#ifdef __cplusplus
extern "C" {
#endif

struct cv_iohid_scratch;
struct cv_iohid_scratch_setup {
 uint32_t capacity;
 uint64_t region_size;
 kern_return_t allocate_kr, entry_kr, notification_kr;
 int queue_created, active, memory_handle_matched, empty_dequeue_null;
};
/* capacity: one of the client values (0x4000, 0x8000, 0x20000); use the app
 * connection's capacity so every entry that fits there fits here. */
int cv_iohid_scratch_create(uint32_t capacity, struct cv_iohid_scratch **out, struct cv_iohid_scratch_setup *setup);

struct cv_iohid_scratch_result {
 uint32_t enqueue_result;        /* IOHIDEventQueueEnqueue's IOReturn */
 uint32_t size;                  /* entry size the genuine enqueue wrote */
 uint32_t event_type, decoded_type;
 uint64_t timestamp, decoded_timestamp;
 int decoded, reencode_result_ok, reencoded_bytes_equal;
};
/* event: a caller-owned IOHIDEventRef, borrowed for the call. Writes the exact
 * entry bytes to destination (capacity bytes) and *size on success. */
int cv_iohid_scratch_serialize(struct cv_iohid_scratch *scratch, const void *event, void *destination,
                               uint32_t capacity, uint32_t *size, struct cv_iohid_scratch_result *result);
/* cv_iohid_event_serializer.serialize with context = struct cv_iohid_scratch *. */
int cv_iohid_scratch_serialize_entry(void *context, const void *event, void *destination, uint32_t capacity, uint32_t *size);
extern const char cv_iohid_scratch_provenance[];

#ifdef __cplusplus
}
#endif
#endif
