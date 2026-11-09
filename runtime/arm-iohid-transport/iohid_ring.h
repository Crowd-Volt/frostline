/* Shared IOHIDEventQueue ring operations, transcribed from the pinned 23F77 IOKit
 * (sha256 bb948cded449a328a0cbe913c4de0293c6a84afaa3008ff6940175f7433cada7).
 * Pure functions over caller-owned memory; no Mach, allocation or event knowledge.
 *
 * Layout (IOHIDEventQueueCreate 0x8426c): u32 capacity@0, u32 head@4, u32 tail@8,
 * ring data@12. The mapped region is round_up(capacity + 0x28, page): the 12-byte
 * header plus the 28-byte IODataQueue appendix. An entry is a u32 size then `size`
 * bytes; IOHIDEventQueueEnqueue (0x84688) always passes a 4-aligned size.
 *
 * cv_iohid_ring_enqueue is __IODataQueueEnqueue (0x9dcc) on its memcpy path: same
 * checks, the same wrap marker, data then size then a release store of the tail.
 * Its return codes and notify decision are the binary's: a data-available
 * notification follows every successful enqueue and every full-queue overrun.
 * The reader below is __IODataQueuePeek (0x9b74) / __IODataQueueDequeue (0x9c48).
 * The provider uses it only to drain on queue_stop, as the server's
 * IOHIDEventQueueStop does; host tests check the writer against it. */
#ifndef CV_IOHID_RING_H
#define CV_IOHID_RING_H
#include <stdatomic.h>
#include <stdint.h>
#include <string.h>

enum {
 CV_IOHID_RING_HEADER = 12,       /* capacity, head, tail */
 CV_IOHID_RING_APPENDIX = 28,     /* u32 version + mach_msg_header_t; 12 + 28 = 0x28 */
 CV_IOHID_RING_ENTRY_HEADER = 4,
};
/* IOKit return codes the binary produces here. */
#define CV_IOHID_RING_OK 0u
#define CV_IOHID_RING_OVERRUN 0xe00002e8u /* kIOReturnOverrun: full, or entry size overflow */
#define CV_IOHID_RING_UNDERRUN 0xe00002e7u /* kIOReturnUnderrun: head or tail beyond the queue size */

/* round_up(capacity + 0x28, page), as both IOHIDEventQueueCreate (server) and
 * IOHIDEventQueueCreateWithVM (client mapping) compute it. 0 when it overflows. */
static inline uint64_t cv_iohid_ring_region_size(uint32_t capacity, uint64_t page) {
 if(!page || (page & (page - 1)))return 0;
 uint64_t n = (uint64_t)capacity + CV_IOHID_RING_HEADER + CV_IOHID_RING_APPENDIX;
 return (n + page - 1) & ~(page - 1);
}
/* IOHIDEventQueueCreate's header stores: capacity, head 0, tail 0. */
static inline void cv_iohid_ring_init(void *memory, uint32_t capacity) {
 uint32_t *h = memory;
 h[0] = capacity;
 atomic_store_explicit((_Atomic uint32_t *)&h[1], 0, memory_order_relaxed);
 atomic_store_explicit((_Atomic uint32_t *)&h[2], 0, memory_order_release);
}
static inline uint32_t cv_iohid_ring_capacity(const void *memory) { return ((const uint32_t *)memory)[0]; }
static inline uint32_t cv_iohid_ring_head(const void *memory) {
 return atomic_load_explicit((_Atomic uint32_t *)&((uint32_t *)memory)[1], memory_order_acquire);
}
static inline uint32_t cv_iohid_ring_tail(const void *memory) {
 return atomic_load_explicit((_Atomic uint32_t *)&((uint32_t *)memory)[2], memory_order_acquire);
}
/* IOHIDEventQueueEnqueue's entry size for a serialized length n >= 1:
 * ((n - 1) & ~3) + 4. 0 for n == 0 (the binary would wrap; refused here). */
static inline uint32_t cv_iohid_ring_entry_size(uint32_t n) { return n ? ((n - 1) & ~3u) + 4 : 0; }

/* queue_size 0 reads the header's capacity, as the binary does for a 0 argument.
 * *notify is set exactly when the binary would send a data-available notification. */
static inline uint32_t cv_iohid_ring_enqueue(void *memory, uint32_t queue_size, const void *data,
                                             uint32_t size, int *notify) {
 unsigned char *q = memory, *base = q + CV_IOHID_RING_HEADER;
 uint32_t *h = memory;
 *notify = 0;
 if(!queue_size)queue_size = h[0];
 uint32_t tail = h[2];
 uint32_t head = atomic_load_explicit((_Atomic uint32_t *)&h[1], memory_order_acquire);
 if(size > 0xfffffffbu)return CV_IOHID_RING_OVERRUN;              /* cmn w21,#5; b.hi */
 if(!(queue_size >= tail && queue_size >= head))return CV_IOHID_RING_UNDERRUN;
 uint32_t entry = size + CV_IOHID_RING_ENTRY_HEADER, new_tail;
 if(head > tail) {
  if(head - tail <= entry){*notify = 1;return CV_IOHID_RING_OVERRUN;}
  memcpy(base + tail + 4, data, size);
  memcpy(base + tail, &size, 4);
  new_tail = tail + entry;
 } else if((uint64_t)tail + entry <= 0xffffffffu && tail + entry <= queue_size) {
  memcpy(base + tail + 4, data, size);
  memcpy(base + tail, &size, 4);
  new_tail = tail + entry;
 } else {
  if(head <= entry){*notify = 1;return CV_IOHID_RING_OVERRUN;}
  memcpy(base + 4, data, size);
  memcpy(base, &size, 4);
  /* Wrap marker: the old tail's size field tells the consumer to restart at 0. */
  if(queue_size - tail >= 4)memcpy(base + tail, &size, 4);
  new_tail = entry;
 }
 atomic_store_explicit((_Atomic uint32_t *)&h[2], new_tail, memory_order_release);
 *notify = 1;
 return CV_IOHID_RING_OK;
}

/* ---- Genuine consumer rules: stop drain and host tests. ---- */
/* __IODataQueuePeek: the next entry (or NULL) and its size. */
static inline const unsigned char *cv_iohid_ring_peek(const void *memory, uint32_t queue_size, uint32_t *size) {
 const unsigned char *base = (const unsigned char *)memory + CV_IOHID_RING_HEADER;
 const uint32_t *h = memory;
 uint32_t head = h[1];
 uint32_t tail = atomic_load_explicit((_Atomic uint32_t *)&((uint32_t *)memory)[2], memory_order_acquire);
 if(head == tail)return NULL;
 if(!queue_size)queue_size = h[0];
 if(head > queue_size)return NULL;
 if(head < 0xfffffffcu) {
  uint32_t esz;memcpy(&esz, base + head, 4);
  uint64_t after = (uint64_t)head + 4;
  if(after <= queue_size && after <= (uint64_t)(uint32_t)~esz && (uint64_t)(uint32_t)(esz + head) + 4 <= queue_size) {
   *size = esz;return base + head;
  }
 }
 uint32_t esz;memcpy(&esz, base, 4);
 if(esz > 0xfffffffbu || (uint64_t)esz + 4 > queue_size)return NULL; /* cmn w9,#5; b.hi */
 *size = esz;return base;
}
/* __IODataQueueDequeue's head advance after a successful peek of `entry`:
 * head + size + 4 in place, size + 4 when the entry was read at offset 0 by wrap. */
static inline void cv_iohid_ring_consume(void *memory, const unsigned char *entry, uint32_t size) {
 uint32_t *h = memory;
 const unsigned char *base = (const unsigned char *)memory + CV_IOHID_RING_HEADER;
 uint32_t head = (uint32_t)(entry - base) + size + 4;
 atomic_store_explicit((_Atomic uint32_t *)&h[1], head, memory_order_release);
}
#endif
