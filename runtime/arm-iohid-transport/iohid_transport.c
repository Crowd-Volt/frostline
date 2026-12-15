/* Owned com.apple.iohideventsystem transport; see iohid_transport.h.
 * Request validation follows the pinned server stubs byte for byte:
 * __Xio_hideventsystem_open 0x6e5bc, __Xio_hideventsystem_queue_create 0x6f1f0,
 * __Xio_hideventsystem_queue_start/stop 0x6f2a8/0x6f300; replies follow what the
 * client stubs accept (io_hideventsystem_open 0x6be2c, queue_create 0x6d898). */
#include "iohid_transport.h"
#include "iohid_open_policy.h"
#include "iohid_ring.h"
#include <CoreFoundation/CoreFoundation.h>
#include <mach/mach.h>
#include <mach/mig_errors.h>
#include <mach/ndr.h>
#include <mach/notify.h>
#include <errno.h>
#include <stdarg.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

/* The iOS SDK withholds <mach/mach_vm.h>; these are the libsystem_kernel exports. */
extern kern_return_t mach_vm_allocate(vm_map_t, mach_vm_address_t *, mach_vm_size_t, int);
extern kern_return_t mach_vm_map(vm_map_t, mach_vm_address_t *, mach_vm_size_t, mach_vm_offset_t, int,
    mem_entry_name_port_t, memory_object_offset_t, boolean_t, vm_prot_t, vm_prot_t, vm_inherit_t);
extern kern_return_t mach_vm_deallocate(vm_map_t, mach_vm_address_t, mach_vm_size_t);

enum {
 ID_OPEN = 70000, ID_COPY_MATCHING_SERVICES = 70001, ID_READER_PROPERTIES = 70002, ID_CLEAR_SERVICE_CACHE = 70003,
 ID_SERVICE_CONFORMS_TO = 70006, ID_COPY_PROPERTY_FOR_SERVICE = 70011,
 ID_COPY_PROPERTIES_FOR_SERVICE = 70012, ID_COPY_PROPERTY = 70014,
 ID_QUEUE_CREATE = 70015, ID_QUEUE_START = 70016, ID_QUEUE_STOP = 70017,
 ID_REGISTER_SERVICE_CHANGED = 70024, ID_FIRST = 70000, ID_END = 70029, REPLY_DELTA = 100,
 OPEN_SIZE = 104, MATCHING_SIZE = 56, CONFORMS_SIZE = 64, PROPERTY_SERVICE_SIZE = 76,
 PROPERTY_SIZE = 56, QUEUE_CREATE_SIZE = 52, SIMPLE_SIZE = 24, AUDIT_TRAILER_SIZE = 52,
 PORT_SEND = 0x11, /* MACH_MSG_TYPE_PORT_SEND as received (MOVE_SEND) */
 PORT_COPY_SEND = 0x13,
};
#define IO_RETURN_UNSUPPORTED ((kern_return_t)0xe00002c7)
#define IO_RETURN_BAD_ARGUMENT ((kern_return_t)0xe00002c2)
#define IO_RETURN_NO_MEMORY ((kern_return_t)0xe00002bd)
#define IO_RETURN_EXCLUSIVE ((kern_return_t)0xe00002c5)
#define IO_RETURN_NOT_PERMITTED ((kern_return_t)0xe00002e2)
#define IO_RETURN_NOT_OPEN 0xe00002cdu /* IOHIDEventQueueEnqueue's result while not started */

struct cv_iohid_transport {
 struct cv_iohid_transport_inputs in;
 pthread_mutex_t lock;
 mach_port_t service, set, connection, task_name, callback, notification, entry;
 mach_vm_address_t region, alias;
 uint64_t region_size, generation;
 uint64_t registry_id;      /* digitizer service */
 uint64_t keyboard_registry_id; /* keyboard service (page 7 / usage 6) */
 uint32_t capacity, client_type;
 audit_token_t audit;
 int opened, queue_created, started, retired, alias_header_matched, service_live;
 int cache_cleared, record_changed_registered;
 /* Readers (iohid_open_policy.h): other clients of the same leased app process, keyboard lookups only, no queue. */
 struct { mach_port_t connection, task_name, callback, entry, notification; uint32_t client_type, capacity;
  uint64_t generation, region_size; audit_token_t audit; mach_vm_address_t region, alias; int queue_created, started; }
  reader[CV_IOHID_READERS_MAX];   /* a reader's queue is its own and idle: publish writes the primary's ring only */
 unsigned readers;
 CFDictionaryRef service_properties, keyboard_properties;
 CFDataRef plist_records, plist_notice, plist_properties;
 CFDataRef plist_records_digitizer, plist_records_keyboard, plist_keyboard_properties;
 unsigned opens, queue_creates, starts, stops, refusals, notifications, notification_timeouts;
#ifdef ARM_IOHID_TRANSPORT_PUBLISH
 struct cv_iohid_event_serializer serializer;
 int has_serializer;
#endif
};

static uint32_t rd32(const unsigned char *b, size_t o) { uint32_t v; memcpy(&v, b + o, 4); return v; }
static uint16_t rd16(const unsigned char *b, size_t o) { uint16_t v; memcpy(&v, b + o, 2); return v; }
static uint64_t rd64(const unsigned char *b, size_t o) { uint64_t v; memcpy(&v, b + o, 8); return v; }

static _Atomic uint64_t next_registry_id = 1;

/* Caller holds the lock. Gives back a reader's idle queue memory and rights. */
static void reader_queue_release_locked(struct cv_iohid_transport *t, int i) {
 task_t self = mach_task_self();
 if(t->reader[i].region)mach_vm_deallocate(self, t->reader[i].region, t->reader[i].region_size);
 if(t->reader[i].alias)mach_vm_deallocate(self, t->reader[i].alias, t->reader[i].region_size);
 if(t->reader[i].entry)mach_port_deallocate(self, t->reader[i].entry);
 if(t->reader[i].notification)mach_port_deallocate(self, t->reader[i].notification);
 t->reader[i].region = t->reader[i].alias = 0;t->reader[i].entry = t->reader[i].notification = MACH_PORT_NULL;
 t->reader[i].queue_created = t->reader[i].started = 0;
}


static void record(struct cv_iohid_transport *t, const char *fmt, ...) __attribute__((format(printf, 2, 3)));
static void record(struct cv_iohid_transport *t, const char *fmt, ...) {
 if(!t->in.record_json)return;
 char row[1024];
 va_list ap;va_start(ap, fmt);int n = vsnprintf(row, sizeof(row), fmt, ap);va_end(ap);
 if(n > 0 && (size_t)n < sizeof(row))t->in.record_json(t->in.context, row, (size_t)n);
}
static void audit_words(char out[128], const audit_token_t *a) {
 snprintf(out, 128, "[%u,%u,%u,%u,%u,%u,%u,%u]", a->val[0], a->val[1], a->val[2], a->val[3],
          a->val[4], a->val[5], a->val[6], a->val[7]);
}

/* Generic MIG error reply: simple, size 36, NDR, nonzero RetCode, id + 100. */
static kern_return_t error_reply(mach_port_t reply, uint32_t id, kern_return_t code) {
 struct { mach_msg_header_t h; NDR_record_t ndr; kern_return_t ret; } r;
 memset(&r, 0, sizeof(r));
 r.h.msgh_bits = MACH_MSGH_BITS(MACH_MSG_TYPE_MOVE_SEND_ONCE, 0);
 r.h.msgh_size = sizeof(r);
 r.h.msgh_remote_port = reply;
 r.h.msgh_id = (mach_msg_id_t)(id + REPLY_DELTA);
 r.ndr = NDR_record;
 r.ret = code;
 kern_return_t kr = mach_msg(&r.h, MACH_SEND_MSG | MACH_SEND_TIMEOUT, sizeof(r), 0, MACH_PORT_NULL, 1000, MACH_PORT_NULL);
 /* Use the returned message/dispositions: a failed send can leave MOVE rights
  * here or pseudo-receive them back. The request was detached exactly once. */
 if(kr)mach_msg_destroy(&r.h);
 return kr;
}
/* Complex reply carrying one port: size 40, count 1, as both client stubs require. */
static kern_return_t port_reply(mach_port_t reply, uint32_t id, mach_port_t port, mach_msg_type_name_t disposition) {
 struct { mach_msg_header_t h; mach_msg_body_t body; mach_msg_port_descriptor_t port; } r;
 memset(&r, 0, sizeof(r));
 r.h.msgh_bits = MACH_MSGH_BITS_COMPLEX | MACH_MSGH_BITS(MACH_MSG_TYPE_MOVE_SEND_ONCE, 0);
 r.h.msgh_size = sizeof(r);
 r.h.msgh_remote_port = reply;
 r.h.msgh_id = (mach_msg_id_t)(id + REPLY_DELTA);
 r.body.msgh_descriptor_count = 1;
 r.port.name = port;
 r.port.disposition = disposition;
 r.port.type = MACH_MSG_PORT_DESCRIPTOR;
 kern_return_t kr = mach_msg(&r.h, MACH_SEND_MSG | MACH_SEND_TIMEOUT, sizeof(r), 0, MACH_PORT_NULL, 1000, MACH_PORT_NULL);
 /* Use the returned message/dispositions: a failed send can leave MOVE rights
  * here or pseudo-receive them back. The request was detached exactly once. */
 if(kr)mach_msg_destroy(&r.h);
 return kr;
}

/* Complex 70001 reply: two OOL blobs, NDR, and duplicated lengths. */
static kern_return_t matching_reply(mach_port_t reply, CFDataRef notice, CFDataRef records) {
 struct { mach_msg_header_t h; mach_msg_body_t body; mach_msg_ool_descriptor_t d1, d2;
          NDR_record_t ndr; uint32_t l1, l2; } r;
 _Static_assert(sizeof(r) == 76, "70001 reply ABI");
 memset(&r, 0, sizeof(r));
 r.h.msgh_bits = MACH_MSGH_BITS_COMPLEX | MACH_MSGH_BITS(MACH_MSG_TYPE_MOVE_SEND_ONCE, 0);
 r.h.msgh_size = sizeof(r);r.h.msgh_remote_port = reply;r.h.msgh_id = ID_COPY_MATCHING_SERVICES + REPLY_DELTA;
 r.body.msgh_descriptor_count = 2;
 r.d1.address = (void *)CFDataGetBytePtr(notice);r.d1.size = (mach_msg_size_t)CFDataGetLength(notice);
 r.d1.copy = MACH_MSG_VIRTUAL_COPY;r.d1.type = MACH_MSG_OOL_DESCRIPTOR;
 r.d2.address = (void *)CFDataGetBytePtr(records);r.d2.size = (mach_msg_size_t)CFDataGetLength(records);
 r.d2.copy = MACH_MSG_VIRTUAL_COPY;r.d2.type = MACH_MSG_OOL_DESCRIPTOR;
 r.ndr = NDR_record;r.l1 = r.d1.size;r.l2 = r.d2.size;
 kern_return_t kr = mach_msg(&r.h, MACH_SEND_MSG | MACH_SEND_TIMEOUT, sizeof(r), 0, MACH_PORT_NULL, 1000, MACH_PORT_NULL);
 if(kr)mach_msg_destroy(&r.h);
 return kr;
}

/* 70011/70012/70014 reply: one OOL blob plus an existence boolean. */
static kern_return_t property_reply(mach_port_t reply, uint32_t id, CFDataRef data, int exists) {
 struct { mach_msg_header_t h; mach_msg_body_t body; mach_msg_ool_descriptor_t d;
          NDR_record_t ndr; uint32_t length, exists; } r;
 _Static_assert(sizeof(r) == 60, "property reply ABI");
 memset(&r, 0, sizeof(r));
 r.h.msgh_bits = MACH_MSGH_BITS_COMPLEX | MACH_MSGH_BITS(MACH_MSG_TYPE_MOVE_SEND_ONCE, 0);
 r.h.msgh_size = sizeof(r);r.h.msgh_remote_port = reply;r.h.msgh_id = id + REPLY_DELTA;
 r.body.msgh_descriptor_count = 1;
 if(data){r.d.address = (void *)CFDataGetBytePtr(data);r.d.size = (mach_msg_size_t)CFDataGetLength(data);}
 r.d.copy = MACH_MSG_VIRTUAL_COPY;r.d.type = MACH_MSG_OOL_DESCRIPTOR;
 r.ndr = NDR_record;r.length = r.d.size;r.exists = exists ? 1u : 0u;
 kern_return_t kr = mach_msg(&r.h, MACH_SEND_MSG | MACH_SEND_TIMEOUT, sizeof(r), 0, MACH_PORT_NULL, 1000, MACH_PORT_NULL);
 if(kr)mach_msg_destroy(&r.h);
 return kr;
}

static kern_return_t boolean_reply(mach_port_t reply, uint32_t id, uint32_t value) {
 struct { mach_msg_header_t h; NDR_record_t ndr; kern_return_t ret; uint32_t value; } r;
 _Static_assert(sizeof(r) == 40, "boolean reply ABI");
 memset(&r, 0, sizeof(r));
 r.h.msgh_bits = MACH_MSGH_BITS(MACH_MSG_TYPE_MOVE_SEND_ONCE, 0);
 r.h.msgh_size = sizeof(r);r.h.msgh_remote_port = reply;r.h.msgh_id = id + REPLY_DELTA;
 r.ndr = NDR_record;r.value = value;
 kern_return_t kr = mach_msg(&r.h, MACH_SEND_MSG | MACH_SEND_TIMEOUT, sizeof(r), 0, MACH_PORT_NULL, 1000, MACH_PORT_NULL);
 if(kr)mach_msg_destroy(&r.h);
 return kr;
}

static CFDataRef serialize_plist(CFPropertyListRef object) {
 if(!object)return NULL;
 return CFPropertyListCreateData(kCFAllocatorDefault, object, kCFPropertyListBinaryFormat_v1_0, 0, NULL);
}

static CFPropertyListRef parse_plist(const void *bytes, uint32_t length) {
 if(!bytes || !length)return NULL;
 CFDataRef data = CFDataCreate(kCFAllocatorDefault, bytes, length);
 if(!data)return NULL;
 CFPropertyListRef result = CFPropertyListCreateWithData(kCFAllocatorDefault, data,
   kCFPropertyListImmutable, NULL, NULL);
 CFRelease(data);
 return result;
}

static int plist_service_id(const void *bytes, uint32_t length, uint64_t *out) {
 CFPropertyListRef object = parse_plist(bytes, length);int ok = 0;int64_t value = 0;
 if(object && CFGetTypeID(object) == CFNumberGetTypeID() &&
    CFNumberGetValue((CFNumberRef)object, kCFNumberSInt64Type, &value) && value > 0) {
  *out = (uint64_t)value;ok = 1;
 }
 if(object)CFRelease(object);
 return ok;
}

static CFStringRef plist_key(const void *bytes, uint32_t length) {
 CFPropertyListRef object = parse_plist(bytes, length);
 if(!object || CFGetTypeID(object) != CFStringGetTypeID()){
  if(object)CFRelease(object);return NULL;
 }
 return (CFStringRef)object;
}

/* Selects the service set for a matching dictionary:
 * 0 = no service, 1 = digitizer only, 2 = keyboard only, 3 = both (null match). */
static int matching_selects(const void *bytes, uint32_t length, char summary[96]) {
 if(!length){snprintf(summary,96,"null");return 3;}
 CFPropertyListRef object = parse_plist(bytes, length);
 if(!object){snprintf(summary,96,"invalid");return 0;}
 int result = 3;int32_t page_value = 0, usage_value = 0;
 if(CFGetTypeID(object) == CFDictionaryGetTypeID()){
  CFDictionaryRef d = (CFDictionaryRef)object;int32_t value = 0;
  CFNumberRef page = (CFNumberRef)CFDictionaryGetValue(d, CFSTR("PrimaryUsagePage"));
  CFNumberRef usage = (CFNumberRef)CFDictionaryGetValue(d, CFSTR("PrimaryUsage"));
  if(page)CFNumberGetValue(page, kCFNumberSInt32Type, &page_value);
  if(usage)CFNumberGetValue(usage, kCFNumberSInt32Type, &usage_value);
  if(page && page_value == 13)result = (usage && usage_value != 4) ? 0 : 1;
  else if(page && page_value == 7)result = (usage && usage_value != 6) ? 0 : 2;
  else if(page)result = 0;
  else result = 3;
  (void)value;
  snprintf(summary,96,"page-%d-usage-%d-%s", page_value, usage_value, result ? "match" : "mismatch");
 } else snprintf(summary,96,"type-%lu",(unsigned long)CFGetTypeID(object));
 CFRelease(object);return result;
}

static int initialize_service(struct cv_iohid_transport *t) {
 /* Two services on the same HID root: the digitizer the app already uses and a
  * keyboard (page 7 / usage 6) so UIKit can see a hardware keyboard attached.
  * The keyboard also lists the Generic Desktop / Keyboard pair (1 / 6) that a
  * real keyboard's top collection carries: GameController builds GCKeyboard
  * only for a service whose DeviceUsagePairs hold it.
  * Both are transport-owned records with distinct registry ids; events of both
  * kinds travel through the same client queue. */
 int64_t rid = (int64_t)(0x46524f5300000000ull | atomic_fetch_add(&next_registry_id, 1));
 int64_t krid = (int64_t)(0x46524b5900000000ull | atomic_fetch_add(&next_registry_id, 1));
 int32_t page = 13, usage = 4, kpage = 7, kusage = 6, gdpage = 1, interval = 8000;
 CFNumberRef ridn = CFNumberCreate(kCFAllocatorDefault, kCFNumberSInt64Type, &rid);
 CFNumberRef kridn = CFNumberCreate(kCFAllocatorDefault, kCFNumberSInt64Type, &krid);
 CFNumberRef pagen = CFNumberCreate(kCFAllocatorDefault, kCFNumberSInt32Type, &page);
 CFNumberRef usagen = CFNumberCreate(kCFAllocatorDefault, kCFNumberSInt32Type, &usage);
 CFNumberRef kpagen = CFNumberCreate(kCFAllocatorDefault, kCFNumberSInt32Type, &kpage);
 CFNumberRef kusagen = CFNumberCreate(kCFAllocatorDefault, kCFNumberSInt32Type, &kusage);
 CFNumberRef gdpagen = CFNumberCreate(kCFAllocatorDefault, kCFNumberSInt32Type, &gdpage);
 CFNumberRef intervaln = CFNumberCreate(kCFAllocatorDefault, kCFNumberSInt32Type, &interval);
 if(!ridn || !kridn || !pagen || !usagen || !kpagen || !kusagen || !gdpagen || !intervaln)goto fail;
 const void *pair_keys[] = {CFSTR("DeviceUsagePage"), CFSTR("DeviceUsage")};
 const void *pair_values[] = {pagen, usagen};
 CFDictionaryRef pair = CFDictionaryCreate(kCFAllocatorDefault, pair_keys, pair_values, 2,
   &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
 const void *pairs_values[] = {pair};
 CFArrayRef pairs = pair ? CFArrayCreate(kCFAllocatorDefault, pairs_values, 1, &kCFTypeArrayCallBacks) : NULL;
 const void *kpair_values[] = {kpagen, kusagen};
 CFDictionaryRef kpair = CFDictionaryCreate(kCFAllocatorDefault, pair_keys, kpair_values, 2,
   &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
 const void *gdpair_values[] = {gdpagen, kusagen};
 CFDictionaryRef gdpair = CFDictionaryCreate(kCFAllocatorDefault, pair_keys, gdpair_values, 2,
   &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
 const void *kpairs_values[] = {gdpair, kpair};
 CFArrayRef kpairs = (gdpair && kpair) ? CFArrayCreate(kCFAllocatorDefault, kpairs_values, 2, &kCFTypeArrayCallBacks) : NULL;
 const void *property_keys[] = {CFSTR("PrimaryUsagePage"), CFSTR("PrimaryUsage"), CFSTR("Transport"),
   CFSTR("DisplayIntegrated"), CFSTR("Built-In"), CFSTR("ReportInterval"), CFSTR("SampleInterval"),
   CFSTR("DeviceUsagePairs"), CFSTR("Product")};
 const void *property_values[] = {pagen, usagen, CFSTR("Virtual"), kCFBooleanTrue, kCFBooleanFalse,
   intervaln, intervaln, pairs, CFSTR("Frostline Digitizer")};
 t->service_properties = pairs ? CFDictionaryCreate(kCFAllocatorDefault, property_keys, property_values, 9,
   &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks) : NULL;
 const void *keyboard_property_values[] = {kpagen, kusagen, CFSTR("Virtual"), kCFBooleanFalse, kCFBooleanTrue,
   intervaln, intervaln, kpairs, CFSTR("Frostline Keyboard")};
 t->keyboard_properties = kpairs ? CFDictionaryCreate(kCFAllocatorDefault, property_keys, keyboard_property_values, 9,
   &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks) : NULL;
 const void *record_keys[] = {CFSTR("ServiceID"), CFSTR("Properties")};
 const void *record_values[] = {ridn, t->service_properties};
 CFDictionaryRef record = t->service_properties ? CFDictionaryCreate(kCFAllocatorDefault, record_keys, record_values, 2,
   &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks) : NULL;
 const void *keyboard_record_values[] = {kridn, t->keyboard_properties};
 CFDictionaryRef keyboard_record = t->keyboard_properties ? CFDictionaryCreate(kCFAllocatorDefault, record_keys, keyboard_record_values, 2,
   &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks) : NULL;
 const void *record_values_array[] = {record};
 CFArrayRef records = record ? CFArrayCreate(kCFAllocatorDefault, record_values_array, 1, &kCFTypeArrayCallBacks) : NULL;
 const void *keyboard_record_values_array[] = {keyboard_record};
 CFArrayRef keyboard_records = keyboard_record ? CFArrayCreate(kCFAllocatorDefault, keyboard_record_values_array, 1, &kCFTypeArrayCallBacks) : NULL;
 const void *all_record_values[] = {record, keyboard_record};
 CFArrayRef all_records = (record && keyboard_record) ? CFArrayCreate(kCFAllocatorDefault, all_record_values, 2, &kCFTypeArrayCallBacks) : NULL;
 CFDictionaryRef notice = CFDictionaryCreate(kCFAllocatorDefault, NULL, NULL, 0,
   &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
 t->plist_records = serialize_plist(all_records);t->plist_notice = serialize_plist(notice);
 t->plist_properties = serialize_plist(t->service_properties);
 t->plist_records_digitizer = serialize_plist(records);
 t->plist_records_keyboard = serialize_plist(keyboard_records);
 t->plist_keyboard_properties = serialize_plist(t->keyboard_properties);
 if(pair)CFRelease(pair);if(pairs)CFRelease(pairs);if(gdpair)CFRelease(gdpair);if(kpair)CFRelease(kpair);if(kpairs)CFRelease(kpairs);
 if(record)CFRelease(record);if(keyboard_record)CFRelease(keyboard_record);
 if(records)CFRelease(records);if(keyboard_records)CFRelease(keyboard_records);if(all_records)CFRelease(all_records);
 if(notice)CFRelease(notice);
 CFRelease(ridn);CFRelease(kridn);CFRelease(pagen);CFRelease(usagen);CFRelease(kpagen);CFRelease(kusagen);CFRelease(gdpagen);CFRelease(intervaln);
 if(!t->plist_records || !t->plist_notice || !t->plist_properties || !t->plist_records_digitizer ||
    !t->plist_records_keyboard || !t->plist_keyboard_properties)return EPROTO;
 t->registry_id = (uint64_t)rid;t->keyboard_registry_id = (uint64_t)krid;t->service_live = 1;return 0;
fail:
 if(ridn)CFRelease(ridn);if(kridn)CFRelease(kridn);if(pagen)CFRelease(pagen);if(usagen)CFRelease(usagen);
 if(kpagen)CFRelease(kpagen);if(kusagen)CFRelease(kusagen);if(gdpagen)CFRelease(gdpagen);if(intervaln)CFRelease(intervaln);
 return ENOMEM;
}

/* Caller holds the lock. 0 when the bound connection is still the lease's
 * exact audit and generation and, if given, the message's audit is that audit. */
static int live_locked(struct cv_iohid_transport *t, const audit_token_t *message) {
 if(t->retired)return ECANCELED;
 if(!t->opened)return ENOTCONN;
 audit_token_t lease;uint64_t generation = 0;
 int e = t->in.read_live_lease(t->in.context, &lease, &generation);
 if(e)return e;
 if(!generation || generation != t->generation || memcmp(&lease, &t->audit, sizeof(lease)))return ESTALE;
 if(message && memcmp(message, &t->audit, sizeof(*message)))return EACCES;
 return 0;
}

static int retire_locked(struct cv_iohid_transport *t, const char *reason);
static int live_message(struct cv_iohid_transport *t, const audit_token_t *audit) {
 pthread_mutex_lock(&t->lock);
 int e = live_locked(t, audit);int admission = e == ESTALE ? retire_locked(t, "lease-changed") : 0;
 pthread_mutex_unlock(&t->lock);
 if(admission && t->in.retire_admission)t->in.retire_admission(t->in.context);
 return e;
}

/* Caller holds the lock. Returns whether retire_admission must run (once). */
static int retire_locked(struct cv_iohid_transport *t, const char *reason) {
 if(t->retired)return 0;
 t->retired = 1;t->started = 0;t->service_live = 0;
 task_t self = mach_task_self();
 if(t->connection)mach_port_mod_refs(self, t->connection, MACH_PORT_RIGHT_RECEIVE, -1);
 if(t->service){
  mach_port_mod_refs(self, t->service, MACH_PORT_RIGHT_RECEIVE, -1);
  mach_port_deallocate(self, t->service); /* our send right is now a dead name */
 }
 if(t->notification)mach_port_deallocate(self, t->notification);
 if(t->task_name)mach_port_deallocate(self, t->task_name);
 if(t->callback)mach_port_deallocate(self, t->callback);
 if(t->entry)mach_port_deallocate(self, t->entry);
 t->connection = t->service = t->notification = t->task_name = t->callback = t->entry = MACH_PORT_NULL;
 for(unsigned i = 0; i < CV_IOHID_READERS_MAX; i++) {
  reader_queue_release_locked(t, (int)i);
  if(t->reader[i].connection)mach_port_mod_refs(self, t->reader[i].connection, MACH_PORT_RIGHT_RECEIVE, -1);
  if(t->reader[i].task_name)mach_port_deallocate(self, t->reader[i].task_name);
  if(t->reader[i].callback)mach_port_deallocate(self, t->reader[i].callback);
 }
 memset(t->reader, 0, sizeof(t->reader));t->readers = 0;
 record(t, "{\"event\":\"iohid-transport-retired\",\"reason\":\"%s\",\"generation\":%llu,\"opens\":%u,\"starts\":%u,"
        "\"notifications\":%u,\"refusals\":%u,\"actual_input\":false,\"ui_passed\":false}",
        reason ? reason : "unspecified", (unsigned long long)t->generation, t->opens, t->starts, t->notifications, t->refusals);
 return 1;
}
static void retire(struct cv_iohid_transport *t, const char *reason) {
 pthread_mutex_lock(&t->lock);
 int admission = retire_locked(t, reason);
 pthread_mutex_unlock(&t->lock);
 if(admission && t->in.retire_admission)t->in.retire_admission(t->in.context);
}

/* Refuse one received message: a MIG error reply when it carries a send-once
 * reply right, otherwise nothing; then release whatever it carried. */
static int refuse(struct cv_iohid_transport *t, mach_msg_header_t *h, kern_return_t code, const char *why) {
 kern_return_t kr = KERN_SUCCESS;int replied = 0;
 if(MACH_MSGH_BITS_REMOTE(h->msgh_bits) == MACH_MSG_TYPE_MOVE_SEND_ONCE && MACH_PORT_VALID(h->msgh_remote_port)) {
  kr = error_reply(h->msgh_remote_port, (uint32_t)h->msgh_id, code);replied = 1;
  h->msgh_remote_port = MACH_PORT_NULL; /* consumed by the reply, or by its failed send */
 }
 pthread_mutex_lock(&t->lock);t->refusals++;pthread_mutex_unlock(&t->lock);
 record(t, "{\"event\":\"iohid-request-refused\",\"id\":%d,\"size\":%u,\"reason\":\"%s\",\"code\":%d,\"replied\":%s,"
        "\"reply_kr\":%d,\"actual_input\":false}", h->msgh_id, h->msgh_size, why, code, replied ? "true" : "false", kr);
 mach_msg_destroy(h);
 return 0;
}

/* Caller holds the lock. Closes one reader connection (its death, or a failed open reply); the primary is untouched. */
static void close_reader_locked(struct cv_iohid_transport *t, int i, const char *reason) {
 task_t self = mach_task_self();
 if(!t->reader[i].connection)return;
 reader_queue_release_locked(t, i);
 mach_port_mod_refs(self, t->reader[i].connection, MACH_PORT_RIGHT_RECEIVE, -1);
 if(t->reader[i].task_name)mach_port_deallocate(self, t->reader[i].task_name);
 if(t->reader[i].callback)mach_port_deallocate(self, t->reader[i].callback);
 record(t, "{\"event\":\"iohid-reader-closed\",\"reader_slot\":%d,\"client_type\":%u,\"reason\":\"%s\"}", i,
        t->reader[i].client_type, reason);
 memset(&t->reader[i], 0, sizeof(t->reader[i]));t->readers--;
}

/* A connection's liveness: the primary's (live_message), or a reader's, which holds while the lease is the same leased app
 * process and generation it opened under, and the message comes from that process. */
static int live_for(struct cv_iohid_transport *t, int reader, const audit_token_t *message) {
 if(cv_iohid_is_primary(reader))return live_message(t, message);
 pthread_mutex_lock(&t->lock);
 audit_token_t lease;uint64_t generation = 0;memset(&lease, 0, sizeof(lease));
 int open = !t->retired && t->reader[reader].connection;
 int lease_error = open ? t->in.read_live_lease(t->in.context, &lease, &generation) : 0;
 int e = cv_iohid_reader_live(t->retired, open, lease_error, generation, lease.val, t->reader[reader].generation,
                              t->reader[reader].audit.val, message->val);
 int admission = e == ESTALE ? retire_locked(t, "lease-changed") : 0;
 pthread_mutex_unlock(&t->lock);
 if(admission && t->in.retire_admission)t->in.retire_admission(t->in.context);
 return e;
}

static int handle_open(struct cv_iohid_transport *t, mach_msg_header_t *h, const audit_token_t *audit) {
 unsigned char *b = (unsigned char *)h;
 /* __Xio_hideventsystem_open: complex, 4 descriptors, size 104 (else -304). */
 if(!(h->msgh_bits & MACH_MSGH_BITS_COMPLEX) || rd32(b, 0x18) != 4 || h->msgh_size != OPEN_SIZE)
  return refuse(t, h, MIG_BAD_ARGUMENTS, "open-shape");
 /* Received SEND task-name and callback ports, two OOL descriptors whose sizes
  * equal the trailing lengths (else -300). */
 if(rd16(b, 0x26) != PORT_SEND || b[0x33] != MACH_MSG_OOL_DESCRIPTOR || b[0x43] != MACH_MSG_OOL_DESCRIPTOR ||
    rd16(b, 0x52) != PORT_SEND || rd32(b, 0x34) != rd32(b, 0x60) || rd32(b, 0x44) != rd32(b, 0x64))
  return refuse(t, h, MIG_TYPE_ERROR, "open-descriptors");
 if(MACH_MSGH_BITS_REMOTE(h->msgh_bits) != MACH_MSG_TYPE_MOVE_SEND_ONCE || !MACH_PORT_VALID(h->msgh_remote_port))
  return refuse(t, h, MIG_BAD_ARGUMENTS, "open-no-reply-right");
 mach_port_t task_name = rd32(b, 0x1c), callback = rd32(b, 0x48);
 uint32_t type = rd32(b, 0x5c), info_length = rd32(b, 0x60), attributes_length = rd32(b, 0x64);
 if(!MACH_PORT_VALID(task_name) || !MACH_PORT_VALID(callback))return refuse(t, h, IO_RETURN_BAD_ARGUMENT, "open-null-right");
 char words[128];audit_words(words, audit);
 pthread_mutex_lock(&t->lock);
 audit_token_t lease;uint64_t generation = 0;memset(&lease, 0, sizeof(lease));
 int lease_live = !t->retired && !t->in.read_live_lease(t->in.context, &lease, &generation) && generation;
 struct cv_iohid_open_facts facts = {t->retired, lease_live, lease.val, audit->val, t->opened, type, t->readers};
 const char *why = NULL;int exclusive = 0;
 enum cv_iohid_open_role role = cv_iohid_open_decide(&facts, &why, &exclusive);
 if(role == CV_IOHID_OPEN_REFUSE){
  pthread_mutex_unlock(&t->lock);
  record(t, "{\"event\":\"iohid-open-refused\",\"client_type\":%u,\"reason\":\"%s\",\"audit_words\":%s}", type, why, words);
  return refuse(t, h, exclusive ? IO_RETURN_EXCLUSIVE : !strcmp(why, "open-client-type") ? IO_RETURN_UNSUPPORTED :
                IO_RETURN_NOT_PERMITTED, why);
 }
 int slot = -1;
 if(role == CV_IOHID_OPEN_READER) {
  for(unsigned i = 0; i < CV_IOHID_READERS_MAX && slot < 0; i++)if(!t->reader[i].connection)slot = (int)i;
  if(slot < 0){pthread_mutex_unlock(&t->lock);return refuse(t, h, IO_RETURN_EXCLUSIVE, "readers-full");}
 }
 task_t self = mach_task_self();mach_port_t connection = MACH_PORT_NULL, previous = MACH_PORT_NULL;
 kern_return_t kr = mach_port_allocate(self, MACH_PORT_RIGHT_RECEIVE, &connection);
 if(!kr)kr = mach_port_insert_right(self, connection, connection, MACH_MSG_TYPE_MAKE_SEND);
 if(!kr)kr = mach_port_move_member(self, connection, t->set);
 if(kr){
  if(connection)mach_port_mod_refs(self, connection, MACH_PORT_RIGHT_RECEIVE, -1);
  pthread_mutex_unlock(&t->lock);return refuse(t, h, IO_RETURN_NO_MEMORY, "open-connection-right");
 }
 /* Client death is also observed directly; the lease stays authoritative. */
 kern_return_t no_senders = mach_port_request_notification(self, connection, MACH_NOTIFY_NO_SENDERS, 1, connection,
                                                           MACH_MSG_TYPE_MAKE_SEND_ONCE, &previous);
 if(role == CV_IOHID_OPEN_READER) {
  t->reader[slot].connection = connection;t->reader[slot].task_name = task_name;t->reader[slot].callback = callback;
  t->reader[slot].client_type = type;t->reader[slot].generation = generation;t->reader[slot].audit = *audit;t->readers++;
 } else {
  t->connection = connection;t->task_name = task_name;t->callback = callback;
  t->audit = *audit;t->generation = generation;t->client_type = type;t->opened = 1;
 }
 t->opens++;
 mach_port_t reply = h->msgh_remote_port;
 /* Adopted: keep them out of mach_msg_destroy below. */
 memset(b + 0x1c, 0, 4);memset(b + 0x48, 0, 4);
 h->msgh_remote_port = MACH_PORT_NULL;
 kr = port_reply(reply, ID_OPEN, connection, MACH_MSG_TYPE_MOVE_SEND); /* pinned server: MOVE_SEND */
 record(t, "{\"event\":\"iohid-open\",\"request_id\":70000,\"reply_id\":70100,\"reply_kr\":%d,\"client_type\":%u,"
        "\"caller_info_length\":%u,\"attributes_length\":%u,\"audit_words\":%s,\"generation\":%llu,"
        "\"no_senders_request_kr\":%d,\"role\":\"%s\",\"reader_slot\":%d,\"actual_input\":false,\"ui_passed\":false}",
        kr, type, info_length, attributes_length, words, (unsigned long long)generation, no_senders,
        role == CV_IOHID_OPEN_READER ? "reader" : "primary", slot);
 int admission = 0;
 if(kr && slot >= 0)close_reader_locked(t, slot, "open-reply-failed");
 else if(kr)admission = retire_locked(t, "open-reply-failed");
 pthread_mutex_unlock(&t->lock);
 if(admission && t->in.retire_admission)t->in.retire_admission(t->in.context);
 mach_msg_destroy(h); /* deallocates the two OOL dictionaries; callerInfo/attributes are not authority */
 return 0;
}

static int handle_copy_matching_services(struct cv_iohid_transport *t, int reader, mach_msg_header_t *h,
                                         const audit_token_t *audit) {
 unsigned char *b = (unsigned char *)h;
 if(!(h->msgh_bits & MACH_MSGH_BITS_COMPLEX) || rd32(b, 0x18) != 1 || h->msgh_size != MATCHING_SIZE)
  return refuse(t, h, MIG_BAD_ARGUMENTS, "matching-shape");
 if(b[0x27] != MACH_MSG_OOL_DESCRIPTOR || rd32(b, 0x28) != rd32(b, 0x34))
  return refuse(t, h, MIG_TYPE_ERROR, "matching-descriptor");
 if(MACH_MSGH_BITS_REMOTE(h->msgh_bits) != MACH_MSG_TYPE_MOVE_SEND_ONCE || !MACH_PORT_VALID(h->msgh_remote_port))
  return refuse(t, h, MIG_BAD_ARGUMENTS, "matching-no-reply-right");
 int e = live_for(t, reader, audit);
 if(e)return refuse(t, h, IO_RETURN_NOT_PERMITTED, "matching-not-live");
 uint32_t matching_length = rd32(b, 0x28);char summary[96] = {0};
 int mask = matching_selects((const void *)(uintptr_t)rd64(b, 0x1c), matching_length, summary);
 mask = cv_iohid_matching_for(reader, mask);   /* a reader sees the keyboard service only */
 int matches = mask != 0;
 CFDataRef records = mask == 1 ? t->plist_records_digitizer : mask == 2 ? t->plist_records_keyboard :
   mask == 3 ? t->plist_records : NULL;
 CFArrayRef empty = NULL;CFDataRef empty_data = NULL;
 if(!matches){empty = CFArrayCreate(kCFAllocatorDefault, NULL, 0, &kCFTypeArrayCallBacks);empty_data = serialize_plist(empty);records = empty_data;}
 mach_port_t reply = h->msgh_remote_port;h->msgh_remote_port = MACH_PORT_NULL;
 kern_return_t kr = records ? matching_reply(reply, t->plist_notice, records) : KERN_RESOURCE_SHORTAGE;
 if(!records){error_reply(reply, ID_COPY_MATCHING_SERVICES, IO_RETURN_NO_MEMORY);}
 record(t, "{\"event\":\"iohid-copy-matching-services\",\"reply_id\":70101,\"records\":%d,"
        "\"registry_id\":%llu,\"matching\":\"%s\",\"matching_length\":%u,\"reader_slot\":%d,\"reply_kr\":%d}",
        mask == 3 ? 2 : matches ? 1 : 0, (unsigned long long)t->registry_id, summary, matching_length, reader, kr);
 if(empty_data)CFRelease(empty_data);if(empty)CFRelease(empty);
 mach_msg_destroy(h);return 0;
}

static int handle_clear_service_cache(struct cv_iohid_transport *t, int reader, mach_msg_header_t *h,
                                      const audit_token_t *audit) {
 if((h->msgh_bits & MACH_MSGH_BITS_COMPLEX) || h->msgh_size != SIMPLE_SIZE || MACH_PORT_VALID(h->msgh_remote_port))
  return refuse(t, h, MIG_BAD_ARGUMENTS, "clear-cache-shape");
 int e = live_for(t, reader, audit);
 if(e)return refuse(t, h, IO_RETURN_NOT_PERMITTED, "clear-cache-not-live");
 if(cv_iohid_is_primary(reader)){pthread_mutex_lock(&t->lock);t->cache_cleared = 1;pthread_mutex_unlock(&t->lock);}
 record(t, "{\"event\":\"iohid-clear-service-cache\",\"cleared\":true,\"reply\":\"none (send-only)\"}");
 mach_msg_destroy(h);return 0;
}

static int handle_service_conforms_to(struct cv_iohid_transport *t, int reader, mach_msg_header_t *h,
                                      const audit_token_t *audit) {
 unsigned char *b = (unsigned char *)h;
 if(!(h->msgh_bits & MACH_MSGH_BITS_COMPLEX) || rd32(b, 0x18) != 1 || h->msgh_size != CONFORMS_SIZE)
  return refuse(t, h, MIG_BAD_ARGUMENTS, "conforms-shape");
 if(b[0x27] != MACH_MSG_OOL_DESCRIPTOR || rd32(b, 0x28) != rd32(b, 0x34))
  return refuse(t, h, MIG_TYPE_ERROR, "conforms-descriptor");
 if(MACH_MSGH_BITS_REMOTE(h->msgh_bits) != MACH_MSG_TYPE_MOVE_SEND_ONCE || !MACH_PORT_VALID(h->msgh_remote_port))
  return refuse(t, h, MIG_BAD_ARGUMENTS, "conforms-no-reply-right");
 int e = live_for(t, reader, audit);if(e)return refuse(t, h, IO_RETURN_NOT_PERMITTED, "conforms-not-live");
 uint64_t service_id = 0;
 if(!plist_service_id((const void *)(uintptr_t)rd64(b, 0x1c), rd32(b, 0x28), &service_id))
  return refuse(t, h, IO_RETURN_BAD_ARGUMENT, "conforms-service-id");
 uint32_t page = rd32(b, 0x38), usage = rd32(b, 0x3c);
 uint32_t conforms = t->service_live && cv_iohid_service_visible(reader,
   service_id == t->keyboard_registry_id && page == 7 && usage == 6, service_id == t->registry_id && page == 13 && usage == 4);
 mach_port_t reply = h->msgh_remote_port;h->msgh_remote_port = MACH_PORT_NULL;
 kern_return_t kr = boolean_reply(reply, ID_SERVICE_CONFORMS_TO, conforms);
 record(t, "{\"event\":\"iohid-service-conforms-to\",\"service_id\":%llu,\"usage_page\":%u,"
        "\"usage\":%u,\"conforms\":%s,\"reply_kr\":%d}", (unsigned long long)service_id,
        page, usage, conforms ? "true" : "false", kr);
 mach_msg_destroy(h);return 0;
}

static int handle_service_property(struct cv_iohid_transport *t, int reader, mach_msg_header_t *h,
                                   const audit_token_t *audit, int all) {
 unsigned char *b = (unsigned char *)h;uint32_t id = (uint32_t)h->msgh_id;
 if(!(h->msgh_bits & MACH_MSGH_BITS_COMPLEX) || rd32(b, 0x18) != 2 || h->msgh_size != PROPERTY_SERVICE_SIZE)
  return refuse(t, h, MIG_BAD_ARGUMENTS, all ? "properties-shape" : "property-service-shape");
 if(b[0x27] != MACH_MSG_OOL_DESCRIPTOR || b[0x37] != MACH_MSG_OOL_DESCRIPTOR ||
    rd32(b, 0x28) != rd32(b, 0x44) || rd32(b, 0x38) != rd32(b, 0x48))
  return refuse(t, h, MIG_TYPE_ERROR, all ? "properties-descriptors" : "property-service-descriptors");
 if(MACH_MSGH_BITS_REMOTE(h->msgh_bits) != MACH_MSG_TYPE_MOVE_SEND_ONCE || !MACH_PORT_VALID(h->msgh_remote_port))
  return refuse(t, h, MIG_BAD_ARGUMENTS, "property-service-no-reply-right");
 int e = live_for(t, reader, audit);if(e)return refuse(t, h, IO_RETURN_NOT_PERMITTED, "property-service-not-live");
 uint64_t service_id = 0;
 if(!plist_service_id((const void *)(uintptr_t)rd64(b, 0x1c), rd32(b, 0x28), &service_id))
  return refuse(t, h, IO_RETURN_BAD_ARGUMENT, "property-service-id");
 int is_keyboard = t->service_live && service_id == t->keyboard_registry_id;
 int valid_service = t->service_live && cv_iohid_service_visible(reader, is_keyboard, service_id == t->registry_id);
 CFDictionaryRef properties = is_keyboard ? t->keyboard_properties : t->service_properties;
 CFDataRef data = NULL;int exists = 0;char key_text[160] = "<all>";
 if(all){data = valid_service ? (is_keyboard ? t->plist_keyboard_properties : t->plist_properties) : NULL;exists = data != NULL;}
 else {
  CFStringRef key = plist_key((const void *)(uintptr_t)rd64(b, 0x2c), rd32(b, 0x38));
  if(key){CFStringGetCString(key, key_text, sizeof(key_text), kCFStringEncodingUTF8);
   CFTypeRef value = valid_service ? CFDictionaryGetValue(properties, key) : NULL;
   if(value){data = serialize_plist(value);exists = data != NULL;}CFRelease(key);
  } else snprintf(key_text, sizeof(key_text), "<invalid>");
 }
 mach_port_t reply = h->msgh_remote_port;h->msgh_remote_port = MACH_PORT_NULL;
 kern_return_t kr = property_reply(reply, id, data, exists);
 record(t, "{\"event\":\"iohid-%s\",\"service_id\":%llu,\"key\":\"%s\",\"exists\":%s,"
        "\"bytes\":%ld,\"reply_kr\":%d}", all ? "copy-properties-for-service" : "copy-property-for-service",
        (unsigned long long)service_id, key_text, exists ? "true" : "false", data ? CFDataGetLength(data) : 0L, kr);
 if(data && !all)CFRelease(data);
 mach_msg_destroy(h);return 0;
}

static int handle_system_property(struct cv_iohid_transport *t, int reader, mach_msg_header_t *h,
                                  const audit_token_t *audit) {
 unsigned char *b = (unsigned char *)h;
 if(!(h->msgh_bits & MACH_MSGH_BITS_COMPLEX) || rd32(b, 0x18) != 1 || h->msgh_size != PROPERTY_SIZE)
  return refuse(t, h, MIG_BAD_ARGUMENTS, "system-property-shape");
 if(b[0x27] != MACH_MSG_OOL_DESCRIPTOR || rd32(b, 0x28) != rd32(b, 0x34))
  return refuse(t, h, MIG_TYPE_ERROR, "system-property-descriptor");
 if(MACH_MSGH_BITS_REMOTE(h->msgh_bits) != MACH_MSG_TYPE_MOVE_SEND_ONCE || !MACH_PORT_VALID(h->msgh_remote_port))
  return refuse(t, h, MIG_BAD_ARGUMENTS, "system-property-no-reply-right");
 int e = live_for(t, reader, audit);if(e)return refuse(t, h, IO_RETURN_NOT_PERMITTED, "system-property-not-live");
 char key_text[160] = "<invalid>";
 CFStringRef key = plist_key((const void *)(uintptr_t)rd64(b, 0x1c), rd32(b, 0x28));
 if(key){CFStringGetCString(key, key_text, sizeof(key_text), kCFStringEncodingUTF8);CFRelease(key);}
 mach_port_t reply = h->msgh_remote_port;h->msgh_remote_port = MACH_PORT_NULL;
 kern_return_t kr = property_reply(reply, ID_COPY_PROPERTY, NULL, 0);
 record(t, "{\"event\":\"iohid-copy-property\",\"key\":\"%s\",\"exists\":false,\"bytes\":0,"
        "\"reply_kr\":%d}", key_text, kr);
 mach_msg_destroy(h);return 0;
}

static int handle_register_service_changed(struct cv_iohid_transport *t, int reader, mach_msg_header_t *h,
                                           const audit_token_t *audit) {
 if((h->msgh_bits & MACH_MSGH_BITS_COMPLEX) || h->msgh_size != SIMPLE_SIZE || MACH_PORT_VALID(h->msgh_remote_port))
  return refuse(t, h, MIG_BAD_ARGUMENTS, "register-service-changed-shape");
 int e = live_for(t, reader, audit);if(e)return refuse(t, h, IO_RETURN_NOT_PERMITTED, "register-service-changed-not-live");
 if(cv_iohid_is_primary(reader)){pthread_mutex_lock(&t->lock);t->record_changed_registered = 1;pthread_mutex_unlock(&t->lock);}
 record(t, "{\"event\":\"iohid-register-service-changed\",\"registered\":true,"
        "\"wire\":\"simple connection message; callback retained from open\"}");
 mach_msg_destroy(h);return 0;
}

/* The queue memory for one client: header first, single-threaded (the share-mode entry copies present pages), then the
 * client's exact IOHIDEventQueueCreateWithVM mapping call replayed here. Returns whether the alias reads the fresh header. */
static int ring_alloc(uint32_t capacity, mach_vm_address_t *region, mach_vm_address_t *alias, uint64_t *size,
                      mach_port_t *entry, memory_object_size_t *entry_size, kern_return_t kr[3]) {
 task_t self = mach_task_self();
 *size = cv_iohid_ring_region_size(capacity, vm_page_size);*region = *alias = 0;*entry = MACH_PORT_NULL;*entry_size = *size;
 kr[0] = *size ? mach_vm_allocate(self, region, *size, VM_FLAGS_ANYWHERE) : KERN_INVALID_ARGUMENT;
 if(!kr[0])cv_iohid_ring_init((void *)*region, capacity);
 kr[1] = kr[0] ? kr[0] :
  mach_make_memory_entry_64(self, entry_size, *region, VM_PROT_READ | VM_PROT_WRITE | MAP_MEM_VM_SHARE, entry, MACH_PORT_NULL);
 kr[2] = kr[1] ? kr[1] : *entry_size != *size ? KERN_INVALID_VALUE :
  mach_vm_map(self, alias, *size, vm_page_mask, VM_FLAGS_ANYWHERE, *entry, 0, FALSE,
              VM_PROT_READ | VM_PROT_WRITE, VM_PROT_READ | VM_PROT_WRITE, VM_INHERIT_NONE);
 return !kr[2] && *alias != *region && !memcmp((const void *)*alias, (const void *)*region, CV_IOHID_RING_HEADER) &&
  cv_iohid_ring_capacity((const void *)*region) == capacity && !cv_iohid_ring_head((const void *)*region) &&
  !cv_iohid_ring_tail((const void *)*region);
}

static int handle_queue_create(struct cv_iohid_transport *t, int reader, mach_msg_header_t *h, const audit_token_t *audit) {
 unsigned char *b = (unsigned char *)h;
 if(!(h->msgh_bits & MACH_MSGH_BITS_COMPLEX) || rd32(b, 0x18) != 1 || h->msgh_size != QUEUE_CREATE_SIZE)
  return refuse(t, h, MIG_BAD_ARGUMENTS, "queue-create-shape");
 if(rd16(b, 0x26) != PORT_SEND)return refuse(t, h, MIG_TYPE_ERROR, "queue-create-descriptor");
 if(MACH_MSGH_BITS_REMOTE(h->msgh_bits) != MACH_MSG_TYPE_MOVE_SEND_ONCE || !MACH_PORT_VALID(h->msgh_remote_port))
  return refuse(t, h, MIG_BAD_ARGUMENTS, "queue-create-no-reply-right");
 mach_port_t notification = rd32(b, 0x1c);uint32_t capacity = rd32(b, 0x30);
 int primary = cv_iohid_is_primary(reader);
 if(!primary && live_for(t, reader, audit))return refuse(t, h, IO_RETURN_NOT_PERMITTED, "not-live");
 pthread_mutex_lock(&t->lock);
 int e = 0;
 if(primary) {
  e = live_locked(t, audit);
  if(e == ESTALE){int admission = retire_locked(t, "lease-changed");pthread_mutex_unlock(&t->lock);
   if(admission && t->in.retire_admission)t->in.retire_admission(t->in.context);
   return refuse(t, h, IO_RETURN_NOT_PERMITTED, "lease-changed");}
 } else if(!t->reader[reader].connection)e = ENOTCONN;   /* closed between the check and the lock */
 int exists = primary ? t->queue_created : t->reader[reader].queue_created;
 const char *why = e ? "not-live" : exists ? "queue-exists" :
  (capacity != 0x4000 && capacity != 0x8000 && capacity != 0x20000) ? "capacity" :
  !MACH_PORT_VALID(notification) ? "null-notification" : NULL;
 kern_return_t code = e ? IO_RETURN_NOT_PERMITTED : exists ? IO_RETURN_EXCLUSIVE : IO_RETURN_BAD_ARGUMENT;
 if(why){pthread_mutex_unlock(&t->lock);return refuse(t, h, code, why);}
 mach_vm_address_t region, alias;uint64_t size;mach_port_t entry;memory_object_size_t entry_size;kern_return_t krs[3];
 int matched = ring_alloc(capacity, &region, &alias, &size, &entry, &entry_size, krs);
 record(t, "{\"event\":\"iohid-queue-memory\",\"capacity\":%u,\"region_size\":%llu,\"page_size\":%llu,\"allocate_kr\":%d,"
        "\"entry_kr\":%d,\"entry_size\":%llu,\"alias_map_kr\":%d,\"alias_distinct\":%s,\"alias_header_matched\":%s,"
        "\"entry_flags\":\"VM_PROT_READ|VM_PROT_WRITE|MAP_MEM_VM_SHARE\",\"genuine_server_flags\":\"0x60003 (not implemented by the core)\","
        "\"reader_slot\":%d}",
        capacity, (unsigned long long)size, (unsigned long long)vm_page_size, krs[0], krs[1],
        (unsigned long long)entry_size, krs[2], (!krs[2] && alias != region) ? "true" : "false", matched ? "true" : "false", reader);
 if(!matched){   /* never published: its memory and entry go back at once, so a retry cannot pile them up */
  task_t self = mach_task_self();
  if(entry)mach_port_deallocate(self, entry);
  if(alias && alias != region)mach_vm_deallocate(self, alias, size);
  if(region)mach_vm_deallocate(self, region, size);
  pthread_mutex_unlock(&t->lock);return refuse(t, h, IO_RETURN_NO_MEMORY, "queue-memory");
 }
 if(primary) {
  t->region = region;t->alias = alias;t->region_size = size;t->capacity = capacity;t->entry = entry;
  t->notification = notification;t->alias_header_matched = 1;t->queue_created = 1;
 } else {
  t->reader[reader].region = region;t->reader[reader].alias = alias;t->reader[reader].region_size = size;
  t->reader[reader].capacity = capacity;t->reader[reader].entry = entry;t->reader[reader].notification = notification;
  t->reader[reader].queue_created = 1;
 }
 t->queue_creates++;
 mach_port_t reply = h->msgh_remote_port;
 memset(b + 0x1c, 0, 4);h->msgh_remote_port = MACH_PORT_NULL;
 kern_return_t kr = port_reply(reply, ID_QUEUE_CREATE, entry, MACH_MSG_TYPE_COPY_SEND); /* pinned server: COPY_SEND */
 record(t, "{\"event\":\"iohid-queue-create\",\"request_id\":70015,\"reply_id\":70115,\"reply_kr\":%d,\"capacity\":%u,"
        "\"notification_right_retained\":true,\"reader_slot\":%d,\"actual_input\":false}", kr, capacity, reader);
 int admission = 0;
 if(kr && !primary)close_reader_locked(t, reader, "queue-create-reply-failed");
 else if(kr)admission = retire_locked(t, "queue-create-reply-failed");
 pthread_mutex_unlock(&t->lock);
 if(admission && t->in.retire_admission)t->in.retire_admission(t->in.context);
 mach_msg_destroy(h);
 return 0;
}

/* queue_start/stop: simple 24-byte send-only messages; no reply exists. */
/* queue_start/stop: simple 24-byte send-only messages; no reply exists. A reader's queue is idle: only its flag changes. */
static int handle_start_stop(struct cv_iohid_transport *t, int reader, mach_msg_header_t *h, const audit_token_t *audit,
                             int start) {
 if((h->msgh_bits & MACH_MSGH_BITS_COMPLEX) || h->msgh_size != SIMPLE_SIZE || MACH_PORT_VALID(h->msgh_remote_port))
  return refuse(t, h, MIG_BAD_ARGUMENTS, start ? "queue-start-shape" : "queue-stop-shape");
 int primary = cv_iohid_is_primary(reader);
 if(!primary && live_for(t, reader, audit))return refuse(t, h, IO_RETURN_NOT_PERMITTED, "not-live");
 pthread_mutex_lock(&t->lock);
 int e = 0;
 if(primary) {
  e = live_locked(t, audit);
  if(e == ESTALE){int admission = retire_locked(t, "lease-changed");pthread_mutex_unlock(&t->lock);
   if(admission && t->in.retire_admission)t->in.retire_admission(t->in.context);
   return refuse(t, h, IO_RETURN_NOT_PERMITTED, "lease-changed");}
 } else if(!t->reader[reader].connection)e = ENOTCONN;
 int created = primary ? t->queue_created : t->reader[reader].queue_created;
 if(e || !created){pthread_mutex_unlock(&t->lock);return refuse(t, h, IO_RETURN_NOT_PERMITTED, e ? "not-live" : "no-queue");}
 mach_vm_address_t region = primary ? t->region : t->reader[reader].region;
 uint32_t capacity = primary ? t->capacity : t->reader[reader].capacity;
 /* The client can write this shared header. Allocation extent is owned by
  * the provider; never accept a larger capacity or out-of-range indices. */
 uint32_t head = cv_iohid_ring_head((const void *)region);
 uint32_t tail = cv_iohid_ring_tail((const void *)region);
 if(cv_iohid_ring_capacity((const void *)region) != capacity ||
    head > capacity || tail > capacity || (head & 3) || (tail & 3)) {
  if(primary)t->started = 0;else t->reader[reader].started = 0;
  pthread_mutex_unlock(&t->lock);
  return refuse(t, h, IO_RETURN_BAD_ARGUMENT, "queue-shared-bounds");
 }
 if(primary)t->started = start;else t->reader[reader].started = start;
 unsigned drained = 0;
 if(start)t->starts++;
 else {
  /* IOHIDEventQueueStop: inactive, then __IODataQueueDequeue until it fails. */
  t->stops++;
  uint32_t size;const unsigned char *entry;
  while(drained <= capacity / 4 && (entry = cv_iohid_ring_peek((void *)region, capacity, &size)) != NULL) {
   cv_iohid_ring_consume((void *)region, entry, size);drained++;
  }
 }
 record(t, "{\"event\":\"iohid-queue-%s\",\"request_id\":%d,\"reply\":\"none (send-only)\",\"drained\":%u,\"head\":%u,"
        "\"tail\":%u,\"reader_slot\":%d,\"actual_input\":false}", start ? "start" : "stop", h->msgh_id, drained,
        cv_iohid_ring_head((const void *)region), cv_iohid_ring_tail((const void *)region), reader);
 pthread_mutex_unlock(&t->lock);
 mach_msg_destroy(h);
 return 0;
}

/* 70002 from a reader: a send-only message with one plist (GameController's monitor client sends it after its lookups).
 * Bounded shape check, recorded, nothing kept: a reader changes no transport state. */
static int handle_reader_properties(struct cv_iohid_transport *t, int reader, mach_msg_header_t *h, const audit_token_t *audit) {
 unsigned char *b = (unsigned char *)h;
 if(!cv_iohid_reader_properties_shape(!!(h->msgh_bits & MACH_MSGH_BITS_COMPLEX), rd32(b, 0x18), h->msgh_size,
    MACH_PORT_VALID(h->msgh_remote_port), b[0x27], rd32(b, 0x28), rd32(b, 0x34), MACH_MSG_OOL_DESCRIPTOR))
  return refuse(t, h, MIG_BAD_ARGUMENTS, "reader-properties-shape");
 if(live_for(t, reader, audit))return refuse(t, h, IO_RETURN_NOT_PERMITTED, "reader-properties-not-live");
 record(t, "{\"event\":\"iohid-reader-properties\",\"request_id\":70002,\"reader_slot\":%d,\"bytes\":%u,"
        "\"kept\":false,\"reply\":\"none (send-only)\"}", reader, rd32(b, 0x28));
 mach_msg_destroy(h);return 0;
}

static int handle(struct cv_iohid_transport *t, mach_msg_header_t *h, size_t capacity) {
 size_t offset = ((size_t)h->msgh_size + 3) & ~(size_t)3;
 mach_msg_audit_trailer_t trailer;
 if(offset + sizeof(trailer) > capacity)return refuse(t, h, MIG_TRAILER_ERROR, "no-trailer-room");
 memcpy(&trailer, (const unsigned char *)h + offset, sizeof(trailer));
 if(trailer.msgh_trailer_type != MACH_MSG_TRAILER_FORMAT_0 || trailer.msgh_trailer_size < AUDIT_TRAILER_SIZE)
  return refuse(t, h, MIG_TRAILER_ERROR, "audit-trailer");
 uint32_t id = (uint32_t)h->msgh_id;
 pthread_mutex_lock(&t->lock);
 mach_port_t service = t->service, connection = t->connection;int reader = -1;
 for(unsigned i = 0; i < CV_IOHID_READERS_MAX && h->msgh_local_port; i++)
  if(t->reader[i].connection == h->msgh_local_port)reader = (int)i;
 pthread_mutex_unlock(&t->lock);
 if(service && h->msgh_local_port == service) {
  if(id == ID_OPEN)return handle_open(t, h, &trailer.msgh_audit);
  return refuse(t, h, (id > ID_FIRST && id < ID_END) ? IO_RETURN_UNSUPPORTED : MIG_BAD_ID, "service-routine");
 }
 if(cv_iohid_is_primary(reader) && (!connection || h->msgh_local_port != connection))
  return refuse(t, h, MIG_BAD_ID, "stale-destination");
 /* Kernel-originated no-senders: header + NDR + mscount, no reply right, pid 0 audit. A reader's closes that reader only. */
 if(id == MACH_NOTIFY_NO_SENDERS && !(h->msgh_bits & MACH_MSGH_BITS_COMPLEX) && h->msgh_size == 36 &&
    !MACH_PORT_VALID(h->msgh_remote_port) && trailer.msgh_audit.val[5] == 0) {
  mach_msg_destroy(h);
  if(!cv_iohid_is_primary(reader)){pthread_mutex_lock(&t->lock);close_reader_locked(t, reader, "client-connection-no-senders");
   pthread_mutex_unlock(&t->lock);}
  else retire(t, "client-connection-no-senders");
  return 0;
 }
 enum cv_iohid_route route = cv_iohid_route_for(reader, id);
 if(route == CV_IOHID_ROUTE_READER_PROPERTIES)return handle_reader_properties(t, reader, h, &trailer.msgh_audit);
 if(route == CV_IOHID_ROUTE_REFUSE)
  return refuse(t, h, (id > ID_FIRST && id < ID_END) ? IO_RETURN_NOT_PERMITTED : MIG_BAD_ID, "reader-routine");
 switch(id) {
 case ID_COPY_MATCHING_SERVICES: return handle_copy_matching_services(t, reader, h, &trailer.msgh_audit);
 case ID_CLEAR_SERVICE_CACHE: return handle_clear_service_cache(t, reader, h, &trailer.msgh_audit);
 case ID_SERVICE_CONFORMS_TO: return handle_service_conforms_to(t, reader, h, &trailer.msgh_audit);
 case ID_COPY_PROPERTY_FOR_SERVICE: return handle_service_property(t, reader, h, &trailer.msgh_audit, 0);
 case ID_COPY_PROPERTIES_FOR_SERVICE: return handle_service_property(t, reader, h, &trailer.msgh_audit, 1);
 case ID_COPY_PROPERTY: return handle_system_property(t, reader, h, &trailer.msgh_audit);
 case ID_QUEUE_CREATE: return handle_queue_create(t, reader, h, &trailer.msgh_audit);
 case ID_QUEUE_START: return handle_start_stop(t, reader, h, &trailer.msgh_audit, 1);
 case ID_QUEUE_STOP: return handle_start_stop(t, reader, h, &trailer.msgh_audit, 0);
 case ID_REGISTER_SERVICE_CHANGED: return handle_register_service_changed(t, reader, h, &trailer.msgh_audit);
 default: return refuse(t, h, (id > ID_FIRST && id < ID_END) ? IO_RETURN_UNSUPPORTED : MIG_BAD_ID, "connection-routine");
 }
}

static void *responder(void *argument) {
 struct cv_iohid_transport *t = argument;
 for(;;) {
  union { mach_msg_header_t h; unsigned char bytes[4096]; } m;
  memset(&m, 0, sizeof(m));
  kern_return_t kr = mach_msg(&m.h, MACH_RCV_MSG | MACH_RCV_TRAILER_TYPE(MACH_MSG_TRAILER_FORMAT_0) |
                              MACH_RCV_TRAILER_ELEMENTS(MACH_RCV_TRAILER_AUDIT), 0, sizeof(m), t->set,
                              MACH_MSG_TIMEOUT_NONE, MACH_PORT_NULL);
  if(kr == MACH_RCV_INTERRUPTED)continue;
  if(kr == MACH_RCV_TOO_LARGE){ /* the kernel destroyed it; any synchronous caller sees a dead reply */
   pthread_mutex_lock(&t->lock);t->refusals++;pthread_mutex_unlock(&t->lock);
   record(t, "{\"event\":\"iohid-request-refused\",\"reason\":\"too-large\",\"kr\":%d}", kr);continue;
  }
  if(kr){record(t, "{\"event\":\"iohid-responder-stopped\",\"kr\":%d}", kr);retire(t, "responder-receive");return NULL;}
  handle(t, &m.h, sizeof(m));
 }
}

int cv_iohid_transport_create(const struct cv_iohid_transport_inputs *inputs, struct cv_iohid_transport **out) {
 if(!inputs || !out || !inputs->read_live_lease || !inputs->retire_admission)return EINVAL;
 *out = NULL;
 struct cv_iohid_transport *t = calloc(1, sizeof(*t));
 if(!t)return ENOMEM;
 t->in = *inputs;
 pthread_mutex_init(&t->lock, NULL);
 int service_error = initialize_service(t);
 if(service_error){free(t);return service_error;}
 task_t self = mach_task_self();
 kern_return_t kr = mach_port_allocate(self, MACH_PORT_RIGHT_PORT_SET, &t->set);
 if(!kr)kr = mach_port_allocate(self, MACH_PORT_RIGHT_RECEIVE, &t->service);
 if(!kr)kr = mach_port_insert_right(self, t->service, t->service, MACH_MSG_TYPE_MAKE_SEND);
 if(!kr)kr = mach_port_move_member(self, t->service, t->set);
 pthread_t thread;
 int e = kr ? EPROTO : pthread_create(&thread, NULL, responder, t);
 if(!e)e = pthread_detach(thread);
 record(t, "{\"event\":\"iohid-transport-created\",\"service_port\":%u,\"registry_id\":%llu,"
        "\"service_record_bytes\":%ld,\"kr\":%d,\"thread\":%d,"
        "\"name\":\"com.apple.iohideventsystem\",\"actual_input\":false}", t->service,
        (unsigned long long)t->registry_id, CFDataGetLength(t->plist_records), kr, e);
 if(e)return e; /* rights and storage stay until process exit; never admitted */
 *out = t;
 return 0;
}
mach_port_t cv_iohid_transport_service_port(struct cv_iohid_transport *t) {
 if(!t)return MACH_PORT_NULL;
 pthread_mutex_lock(&t->lock);mach_port_t port = t->retired ? MACH_PORT_NULL : t->service;pthread_mutex_unlock(&t->lock);
 return port;
}
uint64_t cv_iohid_transport_registry_id(struct cv_iohid_transport *t) {
 if(!t)return 0;
 pthread_mutex_lock(&t->lock);uint64_t value = t->retired || !t->service_live ? 0 : t->registry_id;
 pthread_mutex_unlock(&t->lock);return value;
}
uint64_t cv_iohid_transport_keyboard_registry_id(struct cv_iohid_transport *t) {
 pthread_mutex_lock(&t->lock);uint64_t value = t->retired || !t->service_live ? 0 : t->keyboard_registry_id;
 pthread_mutex_unlock(&t->lock);return value;
}

void cv_iohid_transport_retire(struct cv_iohid_transport *t, const char *reason) { if(t)retire(t, reason); }
/* lab 4 L4-0141 (app-only): the provider's next app child gets this same transport (the touch injector keeps its pointer). The
 * old child's connection, queue region and rights are retired (as at its death), then a fresh service port joins the responder's
 * port set and the transport is open for one new client: the next open binds that child's audit and lease generation exactly as
 * the first one did. The caller admits the new service port. */
int cv_iohid_transport_rearm(struct cv_iohid_transport *t) {
 if(!t)return EINVAL;
 pthread_mutex_lock(&t->lock);
 (void)retire_locked(t, "app-only-rearm");   /* no-op when the old child's death already retired it */
 task_t self = mach_task_self();
 if(t->region){mach_vm_deallocate(self, t->region, t->region_size);}
 if(t->alias){mach_vm_deallocate(self, t->alias, t->region_size);}
 t->region = t->alias = 0;t->region_size = 0;t->capacity = 0;
 mach_port_t service = MACH_PORT_NULL;
 kern_return_t kr = mach_port_allocate(self, MACH_PORT_RIGHT_RECEIVE, &service);
 if(!kr)kr = mach_port_insert_right(self, service, service, MACH_MSG_TYPE_MAKE_SEND);
 if(!kr)kr = mach_port_move_member(self, service, t->set);
 if(kr){if(service)mach_port_mod_refs(self, service, MACH_PORT_RIGHT_RECEIVE, -1);pthread_mutex_unlock(&t->lock);return EPROTO;}
 t->service = service;t->retired = 0;t->opened = 0;t->queue_created = 0;t->started = 0;t->alias_header_matched = 0;
 t->cache_cleared = 0;t->record_changed_registered = 0;t->generation = 0;memset(&t->audit, 0, sizeof(t->audit));
 t->service_live = t->registry_id != 0;
 record(t, "{\"event\":\"iohid-transport-rearmed\",\"service_port\":%u,\"opens\":%u,\"actual_input\":false}", service, t->opens);
 pthread_mutex_unlock(&t->lock);
 return 0;
}

int cv_iohid_transport_copy_state(struct cv_iohid_transport *t, struct cv_iohid_transport_state *out) {
 if(!t || !out)return EINVAL;
 memset(out, 0, sizeof(*out));
 pthread_mutex_lock(&t->lock);
 out->opened = t->opened;out->queue_created = t->queue_created;out->started = t->started;out->retired = t->retired;
 out->client_type = t->client_type;out->capacity = t->capacity;out->region_size = t->region_size;
 out->generation = t->generation;out->audit = t->audit;out->alias_header_matched = t->alias_header_matched;
 if(t->region){out->head = cv_iohid_ring_head((const void *)t->region);out->tail = cv_iohid_ring_tail((const void *)t->region);}
 out->opens = t->opens;out->queue_creates = t->queue_creates;out->starts = t->starts;out->stops = t->stops;
 out->refusals = t->refusals;out->notifications = t->notifications;out->notification_timeouts = t->notification_timeouts;
 pthread_mutex_unlock(&t->lock);
 return 0;
}

/* Caller holds the lock: the 24-byte template IODataQueueSetNotificationPort
 * writes (bits COPY_SEND, size 24, remote = client's right, local 0, id 0),
 * sent like __IODataQueueSendDataAvailableNotification: send, timeout 0. */
static kern_return_t notify_locked(struct cv_iohid_transport *t) {
 mach_msg_header_t m;
 memset(&m, 0, sizeof(m));
 m.msgh_bits = MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND, 0);
 m.msgh_size = sizeof(m);
 m.msgh_remote_port = t->notification;
 kern_return_t kr = mach_msg(&m, MACH_SEND_MSG | MACH_SEND_TIMEOUT, sizeof(m), 0, MACH_PORT_NULL, 0, MACH_PORT_NULL);
 t->notifications++;
 if(kr == MACH_SEND_TIMED_OUT)t->notification_timeouts++;
 return kr;
}
int cv_iohid_transport_notify(struct cv_iohid_transport *t, kern_return_t *send_result) {
 if(!t || !send_result)return EINVAL;
 pthread_mutex_lock(&t->lock);
 int e = live_locked(t, NULL);
 if(!e && !(t->queue_created && t->started && t->notification))e = ENOTCONN;
 if(e){pthread_mutex_unlock(&t->lock);return e;}
 *send_result = notify_locked(t);
 uint32_t head = cv_iohid_ring_head((const void *)t->region), tail = cv_iohid_ring_tail((const void *)t->region);
 pthread_mutex_unlock(&t->lock);
 record(t, "{\"event\":\"iohid-data-available-notification\",\"kr\":%d,\"head\":%u,\"tail\":%u,\"payload\":\"none\","
        "\"actual_input\":false}", *send_result, head, tail);
 return 0;
}

int cv_iohid_transport_set_serializer(struct cv_iohid_transport *t, const struct cv_iohid_event_serializer *s) {
#ifndef ARM_IOHID_TRANSPORT_PUBLISH
 (void)t;(void)s;
 return ENOTSUP;
#else
 if(!t || !s || !s->serialize || !s->provenance || !*s->provenance)return EINVAL;
 if(!t->in.with_live_lease)return ENOTSUP;
 pthread_mutex_lock(&t->lock);
 int e = t->has_serializer ? EALREADY : 0;
 if(!e){t->serializer = *s;t->has_serializer = 1;}
 pthread_mutex_unlock(&t->lock);
 if(!e)record(t, "{\"event\":\"iohid-serializer-registered\",\"provenance_length\":%zu}", strlen(s->provenance));
 return e;
#endif
}

#ifdef ARM_IOHID_TRANSPORT_PUBLISH
struct cv_iohid_commit {
 struct cv_iohid_transport *transport;
 const void *bytes;
 uint32_t size;
 struct cv_iohid_publish_result *out;
 int called, notify;
};
/* Both transport and external owner lease locks are held. No callbacks, Mach,
 * allocation, recording or serialization inside this finite ring write. */
static int commit_entry(void *context) {
 struct cv_iohid_commit *c = context;
 if(c->called++)return EALREADY;
 c->out->entry_size = c->size;
 c->out->ring_result = cv_iohid_ring_enqueue((void *)c->transport->region,
   c->transport->capacity, c->bytes, c->size, &c->notify);
 c->out->head = cv_iohid_ring_head((const void *)c->transport->region);
 c->out->tail = cv_iohid_ring_tail((const void *)c->transport->region);
 return 0;
}
#endif

int cv_iohid_transport_publish(struct cv_iohid_transport *t, const void *event, const audit_token_t *expected_audit,
                               uint64_t expected_generation, struct cv_iohid_publish_result *out) {
 if(!t || !event || !expected_audit || !out)return EINVAL;
 memset(out, 0, sizeof(*out));
#ifndef ARM_IOHID_TRANSPORT_PUBLISH
 (void)expected_generation;
 record(t, "{\"event\":\"iohid-publish-refused\",\"reason\":\"no-grounded-serializer-in-this-build\",\"actual_input\":false}");
 return ENOTSUP;
#else
 pthread_mutex_lock(&t->lock);
 int e = !t->has_serializer ? ENOTSUP : live_locked(t, NULL);
 if(!e && (expected_generation != t->generation || memcmp(expected_audit, &t->audit, sizeof(*expected_audit))))e = ESTALE;
 if(!e && !t->queue_created)e = ENOTCONN;
 if(!e && !t->started){out->ring_result = IO_RETURN_NOT_OPEN;e = ENOTCONN;}
 uint32_t size = 0, room = e ? 0 : t->capacity - CV_IOHID_RING_ENTRY_HEADER;
 void *staging = e ? NULL : calloc(1, room);
 if(!e && !staging)e = ENOMEM;
 if(!e && t->serializer.serialize(t->serializer.context, event, staging, room, &size))e = EIO;
 if(!e && (!size || (size & 3) || size > room))e = EINVAL;
 if(!e && !t->in.with_live_lease)e = ENOTSUP;
 if(!e) {
  struct cv_iohid_commit c = {.transport=t, .bytes=staging, .size=size, .out=out};
  e = t->in.with_live_lease(t->in.context, expected_audit, expected_generation, commit_entry, &c);
  if(!e && c.called != 1)e = EPROTO;
  /* Owner gate is released before Mach notification. A committed tail stays
   * committed even if notification fails or owner retirement follows it. */
  if(!e && c.notify){out->notified = 1;out->notify_result = notify_locked(t);}
 }
 free(staging);
 pthread_mutex_unlock(&t->lock);
 record(t, "{\"event\":\"iohid-publish\",\"errno\":%d,\"ring_result\":%u,\"entry_size\":%u,\"notified\":%s,\"notify_kr\":%d,"
        "\"head\":%u,\"tail\":%u,\"actual_input\":false,\"ui_passed\":false}", e, out->ring_result, out->entry_size,
        out->notified ? "true" : "false", out->notify_result, out->head, out->tail);
 return e ? e : out->ring_result ? EAGAIN : 0;
#endif
}

/* ---- lab 2 C106: event-injector clients (see iohid_transport.h) ---- */
typedef struct __IOHIDEvent *CVInjectorEventRef;
/* C139: the event-system client serializes current-format data with a header per event and double coordinates.
 * The public CreateWithData decodes the legacy fixed-point format instead, losing children and misreading coordinates. */
extern CVInjectorEventRef IOHIDEventCreateWithDataInternal(CFAllocatorRef, CFDataRef);
enum { INJ_DISPATCH_EVENT = 70005, INJ_CREATE_VS = 70026, INJ_REMOVE_VS = 70027, INJ_DISPATCH_VS = 70028,
       INJ_MAX_CONNECTIONS = 16 };
/* lab 2 t59 C161: IOKit's own sender for the client callback subsystem (iohideventsystem_client, request 75007), as the
 * event system uses it to set a property on a client's virtual service: one binary plist {Key, Value}, the service id,
 * and the client's Boolean answer. */
extern kern_return_t iohideventsystem_client_dispatch_virtual_service_set_property(mach_port_t client, uint64_t service,
    vm_offset_t property, mach_msg_type_number_t property_length, int32_t *result, mach_msg_timeout_t timeout);
struct cv_iohid_injector {
 cv_iohid_injector_sink sink; void *sink_context;
 void (*record_json)(void *, const char *, size_t); void *record_context;
 mach_port_t service, set;
 mach_port_t connections[INJ_MAX_CONNECTIONS]; int pids[INJ_MAX_CONNECTIONS];
 mach_port_t callbacks[INJ_MAX_CONNECTIONS];   /* C161: each client's callback port (open descriptor 2), a send right */
 uint64_t next_service;
 unsigned opens, creates, dispatched, decoded, unsupported;
};
static void inj_record(struct cv_iohid_injector *j, const char *fmt, ...) __attribute__((format(printf, 2, 3)));
static void inj_record(struct cv_iohid_injector *j, const char *fmt, ...) {
 char row[512];va_list ap;va_start(ap, fmt);int n = vsnprintf(row, sizeof(row), fmt, ap);va_end(ap);
 if(n <= 0 || (size_t)n >= sizeof(row))return;
 if(j->record_json)j->record_json(j->record_context, row, (size_t)n);
 fprintf(stderr, "linux-display iohid-injector %s\n", row);
}
static int inj_has_reply(mach_msg_header_t *h) {
 return MACH_MSGH_BITS_REMOTE(h->msgh_bits) == MACH_MSG_TYPE_MOVE_SEND_ONCE && MACH_PORT_VALID(h->msgh_remote_port);
}
static void inj_reply_code(mach_msg_header_t *h, kern_return_t code) {
 if(!inj_has_reply(h))return;
 error_reply(h->msgh_remote_port, (uint32_t)h->msgh_id, code);h->msgh_remote_port = MACH_PORT_NULL;
}
static void inj_dispatch(struct cv_iohid_injector *j, mach_msg_header_t *h, int pid, uint32_t data_at, uint32_t length_at,
                         uint32_t want_size, int has_service) {
 unsigned char *b = (unsigned char *)h;kern_return_t code = KERN_SUCCESS;
 if(!(h->msgh_bits & MACH_MSGH_BITS_COMPLEX) || rd32(b, 0x18) != 1 || h->msgh_size != want_size ||
    b[0x27] != MACH_MSG_OOL_DESCRIPTOR || rd32(b, 0x28) != rd32(b, length_at)) {
  inj_record(j, "{\"event\":\"iohid-injector-dispatch-shape\",\"id\":%d,\"size\":%u}", h->msgh_id, h->msgh_size);
  inj_reply_code(h, MIG_BAD_ARGUMENTS);mach_msg_destroy(h);return;
 }
 uint64_t service = has_service ? rd64(b, 0x34) : 0;
 const void *bytes = (const void *)(uintptr_t)rd64(b, data_at);uint32_t length = rd32(b, 0x28);
 j->dispatched++;
 CFPropertyListRef plist = parse_plist(bytes, length);
 CVInjectorEventRef event = (plist && CFGetTypeID(plist) == CFDataGetTypeID()) ?
   IOHIDEventCreateWithDataInternal(kCFAllocatorDefault, (CFDataRef)plist) : NULL;
 if(event){j->decoded++;if(j->sink)j->sink(j->sink_context, event, service, pid);CFRelease(event);}
 else {code = IO_RETURN_BAD_ARGUMENT;
  inj_record(j, "{\"event\":\"iohid-injector-undecoded\",\"id\":%d,\"length\":%u,\"plist\":%d}", h->msgh_id, length, plist != NULL);}
 if(plist)CFRelease(plist);
 inj_reply_code(h, code);mach_msg_destroy(h);
}
/* lab 2 t59 C161: the event system opens every service it matches and sets DeviceOpenedByEventSystem on it; for a client's
 * virtual service that arrives as a property set on the client's callback port. Recap (testmanagerd's XCTest event
 * player) waits for it after creating each virtual service: -[RCPVirtualHIDService initWithIdentifier:properties:]
 * dispatch_group_waits up to 10 s, left only by -setProperty:forKey:forService: with that key. Without it every
 * synthesized gesture (each XCUIElement tap) started 10.0 s late (MEASURED t59). The set is sent from a short-lived thread,
 * retried while the client has not yet registered the new service id; LINUX_DISPLAY_IOHID_VS_OPENED=0 = off. */
struct inj_vs_open { struct cv_iohid_injector *j; mach_port_t callback; uint64_t service; int pid; };
static void *inj_vs_open_thread(void *argument) {
 struct inj_vs_open *o = argument;struct cv_iohid_injector *j = o->j;task_t self = mach_task_self();
 const void *keys[2] = {CFSTR("Key"), CFSTR("Value")}, *values[2] = {CFSTR("DeviceOpenedByEventSystem"), kCFBooleanTrue};
 CFDictionaryRef d = CFDictionaryCreate(kCFAllocatorDefault, keys, values, 2, &kCFTypeDictionaryKeyCallBacks, &kCFTypeDictionaryValueCallBacks);
 CFDataRef data = d ? serialize_plist(d) : NULL;
 kern_return_t kr = KERN_RESOURCE_SHORTAGE;int32_t result = 0;int attempt = 0;
 for(; data && attempt < 50; attempt++) {
  if(attempt)usleep(20000);
  mach_vm_address_t region = 0;mach_vm_size_t size = (mach_vm_size_t)CFDataGetLength(data);
  if(mach_vm_allocate(self, &region, size, VM_FLAGS_ANYWHERE)){kr = KERN_RESOURCE_SHORTAGE;break;}
  memcpy((void *)(uintptr_t)region, CFDataGetBytePtr(data), (size_t)size);result = 0;
  kr = iohideventsystem_client_dispatch_virtual_service_set_property(o->callback, o->service, (vm_offset_t)region,
                                                                       (mach_msg_type_number_t)size, &result, 1000);
  mach_vm_deallocate(self, region, size);
  if(kr == MACH_SEND_INVALID_DEST || kr == MACH_SEND_INVALID_RIGHT)break;
  if(!kr && result)break;
 }
 inj_record(j, "{\"event\":\"iohid-injector-virtual-service-opened\",\"pid\":%d,\"service\":%llu,\"kr\":%d,\"result\":%d,\"attempts\":%d}",
            o->pid, (unsigned long long)o->service, kr, (int)result, attempt + (attempt < 50 ? 1 : 0));
 if(data)CFRelease(data);
 if(d)CFRelease(d);
 mach_port_deallocate(self, o->callback);free(o);
 return NULL;
}
static void inj_vs_opened(struct cv_iohid_injector *j, mach_port_t callback, uint64_t service, int pid) {
 const char *sw = getenv("LINUX_DISPLAY_IOHID_VS_OPENED");
 if((sw && !strcmp(sw, "0")) || !MACH_PORT_VALID(callback))return;
 struct inj_vs_open *o = calloc(1, sizeof(*o));pthread_t thread;
 if(!o)return;
 if(mach_port_mod_refs(mach_task_self(), callback, MACH_PORT_RIGHT_SEND, 1)){free(o);return;}   /* the thread's own reference */
 o->j = j;o->callback = callback;o->service = service;o->pid = pid;
 if(pthread_create(&thread, NULL, inj_vs_open_thread, o)){mach_port_deallocate(mach_task_self(), callback);free(o);return;}
 pthread_detach(thread);
}
static void inj_handle(struct cv_iohid_injector *j, mach_msg_header_t *h, size_t capacity) {
 size_t offset = ((size_t)h->msgh_size + 3) & ~(size_t)3;mach_msg_audit_trailer_t trailer;
 int pid = 0;
 if(offset + sizeof(trailer) <= capacity){memcpy(&trailer, (const unsigned char *)h + offset, sizeof(trailer));
  if(trailer.msgh_trailer_type == MACH_MSG_TRAILER_FORMAT_0 && trailer.msgh_trailer_size >= AUDIT_TRAILER_SIZE)pid = (int)trailer.msgh_audit.val[5];}
 task_t self = mach_task_self();unsigned char *b = (unsigned char *)h;
 if(h->msgh_local_port == j->service) {
  if(h->msgh_id != ID_OPEN || !(h->msgh_bits & MACH_MSGH_BITS_COMPLEX) || h->msgh_size != OPEN_SIZE || !inj_has_reply(h)) {
   inj_record(j, "{\"event\":\"iohid-injector-service-refused\",\"id\":%d,\"size\":%u,\"pid\":%d}", h->msgh_id, h->msgh_size, pid);
   inj_reply_code(h, MIG_BAD_ID);mach_msg_destroy(h);return;
  }
  int slot = -1;for(int i = 0; i < INJ_MAX_CONNECTIONS; i++)if(!j->connections[i]){slot = i;break;}
  mach_port_t connection = MACH_PORT_NULL, previous = MACH_PORT_NULL;
  kern_return_t kr = slot < 0 ? KERN_RESOURCE_SHORTAGE : mach_port_allocate(self, MACH_PORT_RIGHT_RECEIVE, &connection);
  if(!kr)kr = mach_port_insert_right(self, connection, connection, MACH_MSG_TYPE_MAKE_SEND);
  if(!kr)kr = mach_port_move_member(self, connection, j->set);
  if(kr){if(connection)mach_port_mod_refs(self, connection, MACH_PORT_RIGHT_RECEIVE, -1);
   inj_reply_code(h, IO_RETURN_NO_MEMORY);mach_msg_destroy(h);return;}
  mach_port_request_notification(self, connection, MACH_NOTIFY_NO_SENDERS, 1, connection, MACH_MSG_TYPE_MAKE_SEND_ONCE, &previous);
  j->connections[slot] = connection;j->pids[slot] = pid;j->opens++;
  /* C161: keep the client's callback port (descriptor 2, a received send right) for virtual-service callbacks */
  j->callbacks[slot] = MACH_PORT_NULL;
  if(rd32(b, 0x18) == 4 && rd16(b, 0x52) == PORT_SEND && MACH_PORT_VALID(rd32(b, 0x48))){j->callbacks[slot] = rd32(b, 0x48);memset(b + 0x48, 0, 4);}
  uint32_t type = rd32(b, 0x5c);mach_port_t reply = h->msgh_remote_port;h->msgh_remote_port = MACH_PORT_NULL;
  kr = port_reply(reply, ID_OPEN, connection, MACH_MSG_TYPE_MOVE_SEND);
  inj_record(j, "{\"event\":\"iohid-injector-open\",\"pid\":%d,\"client_type\":%u,\"reply_kr\":%d,\"slot\":%d}", pid, type, kr, slot);
  mach_msg_destroy(h);return;
 }
 int slot = -1;for(int i = 0; i < INJ_MAX_CONNECTIONS; i++)if(j->connections[i] && j->connections[i] == h->msgh_local_port){slot = i;break;}
 if(slot < 0){inj_reply_code(h, MIG_BAD_ID);mach_msg_destroy(h);return;}
 if(h->msgh_id == MACH_NOTIFY_NO_SENDERS && !(h->msgh_bits & MACH_MSGH_BITS_COMPLEX)) {
  mach_msg_destroy(h);mach_port_mod_refs(self, j->connections[slot], MACH_PORT_RIGHT_RECEIVE, -1);
  inj_record(j, "{\"event\":\"iohid-injector-closed\",\"pid\":%d,\"dispatched\":%u,\"decoded\":%u}", j->pids[slot], j->dispatched, j->decoded);
  if(j->callbacks[slot])mach_port_deallocate(self, j->callbacks[slot]);
  j->connections[slot] = MACH_PORT_NULL;j->pids[slot] = 0;j->callbacks[slot] = MACH_PORT_NULL;return;
 }
 switch(h->msgh_id) {
 case INJ_CREATE_VS: {
  if(!(h->msgh_bits & MACH_MSGH_BITS_COMPLEX) || rd32(b, 0x18) != 1 || h->msgh_size != 0x38 || !inj_has_reply(h)) {
   inj_reply_code(h, MIG_BAD_ARGUMENTS);mach_msg_destroy(h);return;}
  uint64_t id = ++j->next_service + 0x46000000ull;j->creates++;
  struct { mach_msg_header_t h; NDR_record_t ndr; kern_return_t ret; uint32_t id_lo, id_hi; } r;
  memset(&r, 0, sizeof(r));
  r.h.msgh_bits = MACH_MSGH_BITS(MACH_MSG_TYPE_MOVE_SEND_ONCE, 0);r.h.msgh_size = 44;
  r.h.msgh_remote_port = h->msgh_remote_port;r.h.msgh_id = INJ_CREATE_VS + REPLY_DELTA;r.ndr = NDR_record;r.ret = 0;
  r.id_lo = (uint32_t)id;r.id_hi = (uint32_t)(id >> 32);h->msgh_remote_port = MACH_PORT_NULL;
  kern_return_t kr = mach_msg(&r.h, MACH_SEND_MSG | MACH_SEND_TIMEOUT, 44, 0, MACH_PORT_NULL, 1000, MACH_PORT_NULL);
  if(kr)mach_msg_destroy(&r.h);
  inj_record(j, "{\"event\":\"iohid-injector-virtual-service\",\"pid\":%d,\"service\":%llu,\"reply_kr\":%d}", pid, (unsigned long long)id, kr);
  if(!kr)inj_vs_opened(j, j->callbacks[slot], id, pid);
  mach_msg_destroy(h);return; }
 case INJ_REMOVE_VS:
  inj_record(j, "{\"event\":\"iohid-injector-virtual-service-removed\",\"pid\":%d}", pid);
  inj_reply_code(h, KERN_SUCCESS);mach_msg_destroy(h);return;
 case INJ_DISPATCH_VS: inj_dispatch(j, h, pid, 0x1c, 0x3c, 0x40, 1);return;
 case INJ_DISPATCH_EVENT: inj_dispatch(j, h, pid, 0x1c, 0x34, 0x38, 0);return;
 default:
  j->unsupported++;
  if(j->unsupported <= 64)inj_record(j, "{\"event\":\"iohid-injector-unsupported\",\"id\":%d,\"size\":%u,\"pid\":%d,\"reply\":%d}",
                                      h->msgh_id, h->msgh_size, pid, inj_has_reply(h));
  inj_reply_code(h, IO_RETURN_UNSUPPORTED);mach_msg_destroy(h);return;
 }
}
static void *inj_responder(void *argument) {
 struct cv_iohid_injector *j = argument;
 for(;;) {
  union { mach_msg_header_t h; unsigned char bytes[4096]; } m;
  memset(&m, 0, sizeof(m));
  kern_return_t kr = mach_msg(&m.h, MACH_RCV_MSG | MACH_RCV_TRAILER_TYPE(MACH_MSG_TRAILER_FORMAT_0) |
                              MACH_RCV_TRAILER_ELEMENTS(MACH_RCV_TRAILER_AUDIT), 0, sizeof(m), j->set,
                              MACH_MSG_TIMEOUT_NONE, MACH_PORT_NULL);
  if(kr == MACH_RCV_INTERRUPTED || kr == MACH_RCV_TOO_LARGE)continue;
  if(kr){inj_record(j, "{\"event\":\"iohid-injector-stopped\",\"kr\":%d}", kr);return NULL;}
  inj_handle(j, &m.h, sizeof(m));
 }
}
int cv_iohid_injector_start(cv_iohid_injector_sink sink, void *sink_context,
                            void (*record_json)(void *, const char *, size_t), void *record_context,
                            mach_port_t *service_send) {
 if(!service_send)return EINVAL;
 *service_send = MACH_PORT_NULL;
 struct cv_iohid_injector *j = calloc(1, sizeof(*j));
 if(!j)return ENOMEM;
 j->sink = sink;j->sink_context = sink_context;j->record_json = record_json;j->record_context = record_context;
 task_t self = mach_task_self();
 kern_return_t kr = mach_port_allocate(self, MACH_PORT_RIGHT_PORT_SET, &j->set);
 if(!kr)kr = mach_port_allocate(self, MACH_PORT_RIGHT_RECEIVE, &j->service);
 if(!kr)kr = mach_port_insert_right(self, j->service, j->service, MACH_MSG_TYPE_MAKE_SEND);
 if(!kr)kr = mach_port_move_member(self, j->service, j->set);
 if(kr){free(j);return ENOMEM;}
 pthread_t thread;
 if(pthread_create(&thread, NULL, inj_responder, j)){free(j);return EAGAIN;}
 pthread_detach(thread);
 *service_send = j->service;
 return 0;
}
