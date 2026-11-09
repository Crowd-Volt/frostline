/* Host tests for iohid_ring.h: the provider's writer (__IODataQueueEnqueue rules)
 * against the reader transcribed from the genuine consumer (__IODataQueuePeek /
 * __IODataQueueDequeue). Entry bytes are opaque counters, not events. */
#include "../iohid_ring.h"
#include <stdio.h>
#include <stdlib.h>

static int failures, checks;
#define CHECK(c) do { checks++; if(!(c)) { failures++; fprintf(stderr, "FAIL %s:%d %s\n", __FILE__, __LINE__, #c); } } while(0)

static void fill(unsigned char *b, uint32_t n, unsigned seed) { for(uint32_t i = 0; i < n; i++) b[i] = (unsigned char)(seed + i * 31u); }
static int same(const unsigned char *b, uint32_t n, unsigned seed) {
 for(uint32_t i = 0; i < n; i++) if(b[i] != (unsigned char)(seed + i * 31u)) return 0;
 return 1;
}
static uint32_t *words(void *q) { return q; }
/* Enqueue n opaque bytes with the given seed; returns the ring result and notify flag. */
static uint32_t put(void *q, uint32_t n, unsigned seed, int *notify) {
 unsigned char *b = malloc(n ? n : 1); fill(b, n, seed);
 uint32_t r = cv_iohid_ring_enqueue(q, 0, b, n, notify); free(b); return r;
}
/* Peek, verify and consume one entry; returns its size or 0 when empty/mismatched. */
static uint32_t take(void *q, unsigned seed) {
 uint32_t size = 0; const unsigned char *e = cv_iohid_ring_peek(q, 0, &size);
 if(!e) return 0;
 uint32_t stored; memcpy(&stored, e, 4);
 if(stored != size || !same(e + 4, size, seed)) return 0;
 cv_iohid_ring_consume(q, e, size); return size;
}
static void *ring(uint32_t capacity) {
 void *q = calloc(1, CV_IOHID_RING_HEADER + capacity + CV_IOHID_RING_APPENDIX);
 cv_iohid_ring_init(q, capacity); return q;
}

static void test_sizes(void) {
 CHECK(cv_iohid_ring_region_size(0x20000, 0x4000) == 0x24000);
 CHECK(cv_iohid_ring_region_size(0x20000, 0x1000) == 0x21000);
 CHECK(cv_iohid_ring_region_size(0x4000, 0x4000) == 0x8000);
 CHECK(cv_iohid_ring_region_size(0x4000, 0x1000) == 0x5000);
 CHECK(cv_iohid_ring_region_size(0x8000, 0x1000) == 0x9000);
 CHECK(cv_iohid_ring_region_size(0x4000, 0x3000) == 0);
 CHECK(cv_iohid_ring_entry_size(1) == 4 && cv_iohid_ring_entry_size(4) == 4 && cv_iohid_ring_entry_size(5) == 8);
 CHECK(cv_iohid_ring_entry_size(0) == 0);
 void *q = ring(0x4000);
 CHECK(words(q)[0] == 0x4000 && words(q)[1] == 0 && words(q)[2] == 0);
 uint32_t size; CHECK(!cv_iohid_ring_peek(q, 0, &size));
 free(q);
}

static void test_in_place(void) {
 void *q = ring(0x4000); int notify;
 CHECK(put(q, 12, 1, &notify) == 0 && notify);
 CHECK(put(q, 40, 2, &notify) == 0 && notify);
 CHECK(put(q, 4, 3, &notify) == 0 && notify);
 CHECK(words(q)[2] == 16 + 44 + 8);
 CHECK(take(q, 1) == 12 && take(q, 2) == 40 && take(q, 3) == 4);
 CHECK(words(q)[1] == words(q)[2]);
 uint32_t size; CHECK(!cv_iohid_ring_peek(q, 0, &size));
 free(q);
}

/* head == 0: four 16-byte entries fill a 64-byte queue exactly; the fifth is an
 * overrun that still notifies and writes nothing. */
static void test_full_from_empty(void) {
 void *q = ring(64); int notify;
 for(unsigned i = 0; i < 4; i++) CHECK(put(q, 12, 10 + i, &notify) == 0 && notify);
 CHECK(words(q)[2] == 64);
 unsigned char before[64]; memcpy(before, (unsigned char *)q + 12, 64);
 CHECK(put(q, 12, 99, &notify) == CV_IOHID_RING_OVERRUN && notify);
 CHECK(words(q)[2] == 64 && !memcmp(before, (unsigned char *)q + 12, 64));
 for(unsigned i = 0; i < 4; i++) CHECK(take(q, 10 + i) == 12);
 free(q);
}

/* Wrap with a marker: the old tail's size field redirects the reader to offset 0. */
static void test_wrap_marker(void) {
 void *q = ring(64); int notify;
 for(unsigned i = 0; i < 3; i++) CHECK(put(q, 12, 20 + i, &notify) == 0);
 CHECK(take(q, 20) == 12 && take(q, 21) == 12);          /* head 32, tail 48 */
 CHECK(put(q, 20, 30, &notify) == 0 && notify);         /* 48 + 24 > 64: wraps */
 CHECK(words(q)[2] == 24);
 uint32_t marker; memcpy(&marker, (unsigned char *)q + 12 + 48, 4); CHECK(marker == 20);
 /* head 32 > tail 24: free space must be strictly greater than the entry. */
 CHECK(put(q, 4, 31, &notify) == CV_IOHID_RING_OVERRUN && notify && words(q)[2] == 24);
 CHECK(take(q, 22) == 12);                              /* head 48 */
 CHECK(put(q, 4, 32, &notify) == 0 && words(q)[2] == 32); /* 48 - 24 > 8 */
 CHECK(take(q, 30) == 20 && words(q)[1] == 24);         /* read at 0 via the marker */
 CHECK(take(q, 32) == 4 && words(q)[1] == words(q)[2]);
 free(q);
}

/* Wrap when fewer than 4 bytes remain after the tail: no marker, the reader
 * still restarts at 0 because head + 4 exceeds the queue size. */
static void test_wrap_no_marker(void) {
 void *q = ring(66); int notify;
 for(unsigned i = 0; i < 4; i++) CHECK(put(q, 12, 40 + i, &notify) == 0);
 CHECK(words(q)[2] == 64);
 CHECK(take(q, 40) == 12 && take(q, 41) == 12);         /* head 32 */
 unsigned char tail_bytes[2]; memcpy(tail_bytes, (unsigned char *)q + 12 + 64, 2);
 CHECK(put(q, 8, 50, &notify) == 0 && words(q)[2] == 12);
 CHECK(!memcmp(tail_bytes, (unsigned char *)q + 12 + 64, 2));
 CHECK(take(q, 42) == 12 && take(q, 43) == 12 && words(q)[1] == 64);
 CHECK(take(q, 50) == 8 && words(q)[1] == 12 && words(q)[2] == 12);
 free(q);
}

/* Wrap refused when head <= entry; the queue is unchanged. */
static void test_wrap_full(void) {
 void *q = ring(64); int notify;
 for(unsigned i = 0; i < 3; i++) CHECK(put(q, 12, 60 + i, &notify) == 0);
 CHECK(take(q, 60) == 12);                              /* head 16, tail 48 */
 CHECK(put(q, 20, 70, &notify) == CV_IOHID_RING_OVERRUN && notify && words(q)[2] == 48);
 CHECK(put(q, 8, 71, &notify) == 0 && words(q)[2] == 60); /* fits in place: 48 + 12 <= 64 */
 free(q);
}

static void test_bad_indices_and_overflow(void) {
 void *q = ring(64); int notify = 7;
 words(q)[2] = 68;
 CHECK(put(q, 4, 1, &notify) == CV_IOHID_RING_UNDERRUN && !notify && words(q)[2] == 68);
 words(q)[2] = 0; words(q)[1] = 65; notify = 7;
 CHECK(put(q, 4, 1, &notify) == CV_IOHID_RING_UNDERRUN && !notify);
 words(q)[1] = 0; notify = 7;
 unsigned char byte = 0;
 CHECK(cv_iohid_ring_enqueue(q, 0, &byte, 0xfffffffcu, &notify) == CV_IOHID_RING_OVERRUN && !notify);
 /* One below the overflow guard reaches the space check: full, so it notifies. */
 CHECK(cv_iohid_ring_enqueue(q, 0, &byte, 0xfffffffbu, &notify) == CV_IOHID_RING_OVERRUN && notify);
 CHECK(words(q)[2] == 0);
 free(q);
}

/* The app's HighFrequency capacity: fill to overrun, drain byte-exactly, then
 * run many wraps with interleaved production and consumption. */
static uint32_t size_for(unsigned sequence) { return 4 * (1 + sequence % 61); }
static void test_client_capacity(void) {
 const uint32_t capacity = 0x20000; void *q = ring(capacity); int notify; unsigned produced = 0, consumed = 0; uint64_t used = 0;
 for(;;) {
  uint32_t r = put(q, size_for(produced), 100 + produced, &notify);
  if(r) { CHECK(r == CV_IOHID_RING_OVERRUN && notify); break; }
  used += size_for(produced) + 4; produced++;
 }
 CHECK(produced > 0 && used <= capacity && capacity - used < size_for(produced) + 4);
 while(consumed < produced) { CHECK(take(q, 100 + consumed) == size_for(consumed)); consumed++; }
 CHECK(words(q)[1] == words(q)[2]);
 unsigned wraps = 0;
 for(unsigned round = 0; round < 200000; round++) {
  uint32_t tail = words(q)[2];
  if(put(q, size_for(produced), 100 + produced, &notify) == 0) { produced++; wraps += words(q)[2] < tail; }
  if(round % 3 != 0 && consumed < produced) { CHECK(take(q, 100 + consumed) == size_for(consumed)); consumed++; }
 }
 while(consumed < produced) { CHECK(take(q, 100 + consumed) == size_for(consumed)); consumed++; }
 CHECK(wraps > 10 && words(q)[1] == words(q)[2]);
 free(q);
}

int main(void) {
 test_sizes(); test_in_place(); test_full_from_empty(); test_wrap_marker(); test_wrap_no_marker();
 test_wrap_full(); test_bad_indices_and_overflow(); test_client_capacity();
 printf("{\"suite\":\"iohid_ring\",\"checks\":%d,\"failures\":%d}\n", checks, failures);
 return failures ? 1 : 0;
}
