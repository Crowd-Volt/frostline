/* See iohid_scratch_serializer.h. IOKit declarations are ABI reconstructions of
 * exports present in the iPhoneSimulator 26.5 SDK IOKit.tbd; register widths
 * follow the pinned call sites (SetupAsyncSupport 0x810c4, queue_create 0x89540,
 * DequeueCopy 0x847e0, Enqueue 0x84688). */
#include "iohid_scratch_serializer.h"
#include "iohid_ring.h"
#include <CoreFoundation/CoreFoundation.h>
#include <errno.h>
#include <stdlib.h>
#include <string.h>

typedef struct __IOHIDEventQueue *CVIOHIDEventQueueRef;
typedef struct __IOHIDEvent *CVIOHIDScratchEventRef;
extern CVIOHIDEventQueueRef IOHIDEventQueueCreateWithVM(CFAllocatorRef, mach_port_t, uint64_t);
extern void IOHIDEventQueueSetNotificationPort(CVIOHIDEventQueueRef, mach_port_t);
extern void IOHIDEventQueueStart(CVIOHIDEventQueueRef);
extern uint32_t IOHIDEventQueueIsActive(CVIOHIDEventQueueRef);
extern mach_port_t IOHIDEventQueueGetMemoryHandle(CVIOHIDEventQueueRef);
extern kern_return_t IOHIDEventQueueEnqueue(CVIOHIDEventQueueRef, CVIOHIDScratchEventRef);
extern CVIOHIDScratchEventRef IOHIDEventQueueDequeueCopy(CVIOHIDEventQueueRef);
extern uint32_t IOHIDEventGetType(CVIOHIDScratchEventRef);
extern uint64_t IOHIDEventGetTimeStamp(CVIOHIDScratchEventRef);
extern kern_return_t mach_vm_allocate(vm_map_t, mach_vm_address_t *, mach_vm_size_t, int);

const char cv_iohid_scratch_provenance[] =
 "IOKit bb948cde: genuine IOHIDEventQueueEnqueue 0x84688 (DataLengthInternal+ReadBytesInternal) on a CreateWithVM scratch "
 "queue; genuine DequeueCopy 0x847e0 decode with type+timestamp equality before return";

struct cv_iohid_scratch {
 CVIOHIDEventQueueRef queue;
 mach_vm_address_t region;
 mach_port_t entry, notification;
 uint32_t capacity;
};

/* Pending scratch notifications carry nothing; keep the qlimit-1 port empty. */
static void drain_notifications(struct cv_iohid_scratch *s) {
 for(unsigned i = 0; i < 4; i++) {
  union { mach_msg_header_t h; unsigned char bytes[128]; } m;
  memset(&m, 0, sizeof(m));
  if(mach_msg(&m.h, MACH_RCV_MSG | MACH_RCV_TIMEOUT, 0, sizeof(m), s->notification, 0, MACH_PORT_NULL))return;
  mach_msg_destroy(&m.h);
 }
}

int cv_iohid_scratch_create(uint32_t capacity, struct cv_iohid_scratch **out, struct cv_iohid_scratch_setup *setup) {
 if(!out || !setup)return EINVAL;
 *out = NULL;memset(setup, 0, sizeof(*setup));
 if(capacity != 0x4000 && capacity != 0x8000 && capacity != 0x20000)return EINVAL;
 struct cv_iohid_scratch *s = calloc(1, sizeof(*s));
 if(!s)return ENOMEM;
 task_t self = mach_task_self();
 uint64_t size = cv_iohid_ring_region_size(capacity, vm_page_size);
 setup->capacity = capacity;setup->region_size = size;
 setup->allocate_kr = size ? mach_vm_allocate(self, &s->region, size, VM_FLAGS_ANYWHERE) : KERN_INVALID_ARGUMENT;
 if(setup->allocate_kr){free(s);return ENOMEM;}
 cv_iohid_ring_init((void *)s->region, capacity);
 memory_object_size_t entry_size = size;
 setup->entry_kr = mach_make_memory_entry_64(self, &entry_size, s->region, VM_PROT_READ | VM_PROT_WRITE | MAP_MEM_VM_SHARE,
                                             &s->entry, MACH_PORT_NULL);
 if(!setup->entry_kr && entry_size != size)setup->entry_kr = KERN_INVALID_VALUE;
 if(setup->entry_kr)return ENOMEM; /* region stays allocated until exit; never used */
 /* IODataQueueAllocateNotificationPort (0xa000): receive right, qlimit 1. */
 mach_port_limits_t limits = { .mpl_qlimit = 1 };
 setup->notification_kr = mach_port_allocate(self, MACH_PORT_RIGHT_RECEIVE, &s->notification);
 if(!setup->notification_kr)setup->notification_kr = mach_port_set_attributes(self, s->notification, MACH_PORT_LIMITS_INFO,
                                                                               (mach_port_info_t)&limits, MACH_PORT_LIMITS_INFO_COUNT);
 if(!setup->notification_kr)setup->notification_kr = mach_port_insert_right(self, s->notification, s->notification, MACH_MSG_TYPE_MAKE_SEND);
 if(setup->notification_kr)return EPROTO;
 s->queue = IOHIDEventQueueCreateWithVM(kCFAllocatorDefault, s->entry, capacity);
 setup->queue_created = s->queue != NULL;
 if(!s->queue)return EPROTO;
 IOHIDEventQueueSetNotificationPort(s->queue, s->notification);
 IOHIDEventQueueStart(s->queue);
 setup->active = IOHIDEventQueueIsActive(s->queue) != 0;
 setup->memory_handle_matched = IOHIDEventQueueGetMemoryHandle(s->queue) == s->entry;
 CVIOHIDScratchEventRef none = IOHIDEventQueueDequeueCopy(s->queue);
 setup->empty_dequeue_null = none == NULL;
 if(none)CFRelease(none);
 if(!setup->active || !setup->memory_handle_matched || !setup->empty_dequeue_null)return EPROTO;
 s->capacity = capacity;
 *out = s;
 return 0;
}

int cv_iohid_scratch_serialize(struct cv_iohid_scratch *s, const void *event, void *destination, uint32_t capacity,
                               uint32_t *size, struct cv_iohid_scratch_result *r) {
 if(!s || !event || !destination || !size || !r)return EINVAL;
 memset(r, 0, sizeof(*r));*size = 0;
 void *ring = (void *)s->region;
 if(cv_iohid_ring_head(ring) != cv_iohid_ring_tail(ring))return EBUSY;
 CVIOHIDScratchEventRef in = (CVIOHIDScratchEventRef)(uintptr_t)event;
 r->event_type = IOHIDEventGetType(in);r->timestamp = IOHIDEventGetTimeStamp(in);
 r->enqueue_result = (uint32_t)IOHIDEventQueueEnqueue(s->queue, in);
 drain_notifications(s);
 if(r->enqueue_result)return EIO;
 uint32_t entry_size = 0;
 const unsigned char *entry = cv_iohid_ring_peek(ring, 0, &entry_size);
 if(!entry)return EPROTO;
 r->size = entry_size;
 int e = (!entry_size || (entry_size & 3)) ? EPROTO : entry_size > capacity ? ENOSPC : 0;
 if(!e)memcpy(destination, entry + CV_IOHID_RING_ENTRY_HEADER, entry_size);
 /* Genuine decode; DequeueCopy also consumes the entry even when decode fails. */
 CVIOHIDScratchEventRef decoded = IOHIDEventQueueDequeueCopy(s->queue);
 r->decoded = decoded != NULL;
 if(decoded) {
  r->decoded_type = IOHIDEventGetType(decoded);r->decoded_timestamp = IOHIDEventGetTimeStamp(decoded);
  r->reencode_result_ok = IOHIDEventQueueEnqueue(s->queue, decoded) == 0;
  drain_notifications(s);
  uint32_t again_size = 0;
  /* Peek even after a nonzero result: the enqueue may have written before failing. */
  const unsigned char *again = cv_iohid_ring_peek(ring, 0, &again_size);
  r->reencoded_bytes_equal = !e && r->reencode_result_ok && again && again_size == entry_size &&
   !memcmp(again + CV_IOHID_RING_ENTRY_HEADER, destination, entry_size);
  if(again){CVIOHIDScratchEventRef second = IOHIDEventQueueDequeueCopy(s->queue);if(second)CFRelease(second);}
  CFRelease(decoded);
 }
 if(cv_iohid_ring_head(ring) != cv_iohid_ring_tail(ring))e = e ? e : EPROTO;
 if(!e && (!r->decoded || r->decoded_type != r->event_type || r->decoded_timestamp != r->timestamp))e = EPROTO;
 if(e){memset(destination, 0, entry_size <= capacity ? entry_size : capacity);return e;}
 *size = entry_size;
 return 0;
}

int cv_iohid_scratch_serialize_entry(void *context, const void *event, void *destination, uint32_t capacity, uint32_t *size) {
 struct cv_iohid_scratch_result r;
 return cv_iohid_scratch_serialize(context, event, destination, capacity, size, &r);
}
