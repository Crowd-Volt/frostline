/* ca_display_wire.h — pinned wire constants, a pure binary-plist encoder and
 * a matching structural verifier for the measured com.apple.CARenderServer
 * display-enum producer. Static byte clips only; no Apple code is executed,
 * linked or rewritten here. Pinned source: QuartzCore SHA256
 * 674b61f7dcdf75c4590b383ebcbf1d75a54d7f8ed726919732d44d37e8b9ec51.
 *   __CASGetDisplays client @0x2a7c10: 36-byte request (header 24 + NDR 8 +
 *     uint32 scalar arg 4, always zero from this client), id 40231 (0x9d27),
 *     mach_msg(send|rcv, 36, 64, reply port). It accepts a reply only as id
 *     40331 (0x9d8b, request id + 100), complex, size 56, descriptor_count 1,
 *     an OOL descriptor whose type byte (reply offset 39) is 1, descriptor
 *     size (offset 40) equal to the count field (offset 52), and a null
 *     received remote port; a simple 36-byte reply is a mig_reply_error_t
 *     whose RetCode (offset 32) it returns verbatim.
 *   __XGetDisplays server @0x2aaaa4: rejects a complex request and any size
 *     other than 36 (MIG_BAD_ARGUMENTS -304), a trailer whose type is not
 *     format 0 or whose size is <= 0x1f (MIG_ARRAY_TOO_LARGE -307), and a
 *     nonzero scalar arg (RetCode 5); success replies with one OOL descriptor
 *     over a page-aligned vm_allocate page holding a CFPropertyListCreateData
 *     (format 0xc8) encoding of a CFArray ("bplist00").
 *   query_displays @0x17ce0 / CARenderServerCopyDictionaries @0x13f84c: the
 *     client copies the OOL bytes into a CFData, vm_deallocates the received
 *     region and parses it with CFPropertyListCreateWithData; each array
 *     element dictionary needs two CFString entries and one int entry and is
 *     constructed as CA::Display::Display(name, deviceName, displayId).
 *   _CARenderServerGetServerPort @0x13db5c: bootstrap_look_up of the exact
 *     service name through the process bootstrap port (routine 207 framing).
 * The encoder below is the pure-C replacement for the CF serialization step;
 * the verifier re-walks its own output so a corrupted encoding is refused
 * before any bytes are sent. Define CA_DISPLAY_WIRE_MACH before including
 * to also get the reply layout with pinned compile-time offsets.
 */
#ifndef LINUX_DISPLAY_CA_DISPLAY_WIRE_H
#define LINUX_DISPLAY_CA_DISPLAY_WIRE_H
#include <stdint.h>
#include <stddef.h>
#include <string.h>

#define CA_RENDER_SERVER_NAME "com.apple.CARenderServer"
#define CA_GETDISPLAYS_REQUEST_ID 40231u /* 0x9d27 */
#define CA_GETDISPLAYS_REPLY_ID 40331u   /* 0x9d8b, the request id + 100 */
#define CA_GETDISPLAYS_REQUEST_SIZE 36u
#define CA_GETDISPLAYS_REPLY_SIZE 56u
/* Dictionary keys read through CFString constants at QuartzCore
 * 0x355570/0x355590/0x3555b0. Their byte-verified NUL-terminated strings are
 * at 0x2ec0f9/0x2ec108/0x2ec11d in the pinned image above. */
#define CA_DISPLAY_KEY_NAME "kCADisplayName"
#define CA_DISPLAY_KEY_DEVICE_NAME "kCADisplayDeviceName"
#define CA_DISPLAY_KEY_ID "kCADisplayId"
/* Metadata of this provider's actual single software display: one allocated
 * framebuffer (screen_geometry.h). Stable provider-owned id; no hardware, parity or UI
 * qualification is implied. */
#define CA_DISPLAY_NAME "LCD"
#define CA_DISPLAY_DEVICE_NAME "primary"
#define CA_DISPLAY_ID 1u
#define CA_BPLIST_MAX 256u

/* ---- pure binary plist writer (plistlib-compatible, no CoreFoundation) ---- */

struct ca_plist_out { unsigned char *buf; size_t cap, len; int bad; };
static void ca_plist_write(struct ca_plist_out *o, const void *p, size_t n) {
 if(o->bad || o->len > o->cap || n > o->cap - o->len) { o->bad = 1; return; }
 memcpy(o->buf + o->len, p, n);
 o->len += n;
}
static void ca_plist_put_be64(unsigned char *p, uint64_t v) {
 for(unsigned i = 0; i < 8; i++) p[i] = (unsigned char)(v >> (56 - 8 * i));
}
/* ASCII string: marker 0x5n, or 0x5f followed by an int object for lengths
 * of 15 and above; binary plist lengths are big-endian. */
static void ca_plist_ascii(struct ca_plist_out *o, const char *s) {
 size_t n = strlen(s);
 if(n < 15) { unsigned char m = (unsigned char)(0x50u | (unsigned)n); ca_plist_write(o, &m, 1); }
 else if(n <= 255) { const unsigned char m[3] = { 0x5f, 0x10, (unsigned char)n }; ca_plist_write(o, m, 3); }
 else { o->bad = 1; return; }
 ca_plist_write(o, s, n);
}
/* Small unsigned int: marker 0x1n where n is log2 of the byte width. */
static void ca_plist_uint(struct ca_plist_out *o, uint32_t v) {
 if(v <= 255) { const unsigned char m[2] = { 0x10, (unsigned char)v }; ca_plist_write(o, m, 2); }
 else if(v <= 65535) {
  const unsigned char m[3] = { 0x11, (unsigned char)(v >> 8), (unsigned char)v };
  ca_plist_write(o, m, 3);
 } else {
  const unsigned char m[5] = { 0x12, (unsigned char)(v >> 24), (unsigned char)(v >> 16), (unsigned char)(v >> 8), (unsigned char)v };
  ca_plist_write(o, m, 5);
 }
}
/* Fixed emission shape: object 0 is the top array, object 1 the single
 * dictionary, objects 2..7 its three CF-sorted key/value leaves. */
static inline size_t ca_display_bplist_encode(unsigned char *out, size_t cap, uint32_t display_id, const char *name, const char *device_name) {
 struct ca_plist_out o = { out, cap, 0, 0 };
 size_t offsets[8], table;
 ca_plist_write(&o, "bplist00", 8);
 offsets[0] = o.len;
 ca_plist_write(&o, "\xa1\x01", 2);
 offsets[1] = o.len;
 { const unsigned char dict[7] = { 0xd3, 2, 4, 6, 3, 5, 7 }; ca_plist_write(&o, dict, 7); }
 offsets[2] = o.len; ca_plist_ascii(&o, CA_DISPLAY_KEY_DEVICE_NAME);
 offsets[3] = o.len; ca_plist_ascii(&o, device_name);
 offsets[4] = o.len; ca_plist_ascii(&o, CA_DISPLAY_KEY_ID);
 offsets[5] = o.len; ca_plist_uint(&o, display_id);
 offsets[6] = o.len; ca_plist_ascii(&o, CA_DISPLAY_KEY_NAME);
 offsets[7] = o.len; ca_plist_ascii(&o, name);
 table = o.len;
 if(o.bad || table > 255 || table + 40 > cap) return 0;
 for(unsigned i = 0; i < 8; i++) { unsigned char b = (unsigned char)offsets[i]; ca_plist_write(&o, &b, 1); }
 {
  unsigned char trailer[32] = { 0 };
  trailer[6] = 1; /* offset size */
  trailer[7] = 1; /* object ref size */
  ca_plist_put_be64(trailer + 8, 8);  /* object count */
  ca_plist_put_be64(trailer + 16, 0); /* top object: the array */
  ca_plist_put_be64(trailer + 24, table);
  ca_plist_write(&o, trailer, 32);
 }
 return o.bad || o.len != table + 40 ? 0 : o.len;
}

/* ---- pure structural verifier for the encoder's own output ---- */

struct ca_plist_in { const unsigned char *buf; size_t len; int bad; };
static uint32_t ca_plist_be32(struct ca_plist_in *r, size_t off, size_t n) {
 uint32_t v = 0;
 if(r->bad || off > r->len || n > 4 || n > r->len - off) { r->bad = 1; return 0; }
 for(size_t i = 0; i < n; i++) v = (v << 8) | r->buf[off + i];
 return v;
}
static uint64_t ca_plist_get_be64(const unsigned char *p) {
 uint64_t v = 0;
 for(unsigned i = 0; i < 8; i++) v = (v << 8) | p[i];
 return v;
}
/* Unsigned int object at off; on success *end is the offset after it. */
static uint32_t ca_in_int(struct ca_plist_in *r, size_t off, size_t *end) {
 if(r->bad || off < 8 || off >= r->len - 32) { r->bad = 1; return 0; }
 unsigned char m = r->buf[off];
 if((m >> 4) != 1) { r->bad = 1; return 0; }
 size_t n = (size_t)1 << (m & 0x0f);
 if(n > 4 || off + 1 + n > r->len - 32) { r->bad = 1; return 0; }
 *end = off + 1 + n;
 return ca_plist_be32(r, off + 1, n);
}
/* ASCII string object equal to s; a plain mismatch returns 0 without bad. */
static int ca_in_string(struct ca_plist_in *r, size_t off, const char *s, size_t *end) {
 if(r->bad || off < 8 || off >= r->len - 32) { r->bad = 1; return 0; }
 unsigned char m = r->buf[off];
 size_t n = m & 0x0f;
 if((m >> 4) != 5) return 0;
 if(n == 0x0f) {
  size_t e;
  uint32_t ext = ca_in_int(r, off + 1, &e);
  if(r->bad || ext > 255) return 0;
  n = ext;
  *end = e;
 } else *end = off + 1;
 if(*end > r->len - 32 || n > r->len - 32 - *end) { r->bad = 1; return 0; }
 if(strlen(s) != n || memcmp(r->buf + *end, s, n) != 0) return 0;
 *end += n;
 return 1;
}
/* Array (0xa) or dict (0xd) marker; count 0x0f reads an int object. */
static int ca_in_marker(struct ca_plist_in *r, size_t off, unsigned char kind, size_t *count, size_t *end) {
 if(r->bad || off < 8 || off >= r->len - 32) { r->bad = 1; return 0; }
 unsigned char m = r->buf[off];
 size_t n = m & 0x0f;
 *end = off + 1;
 if((m >> 4) != kind) return 0;
 if(n == 0x0f) {
  size_t e;
  uint32_t ext = ca_in_int(r, off + 1, &e);
  if(r->bad) return 0;
  n = ext;
  *end = e;
 }
 if(n > 255) { r->bad = 1; return 0; }
 *count = n;
 return 1;
}
static uint32_t ca_in_ref(struct ca_plist_in *r, size_t *pos, size_t ref_size) {
 uint32_t v = ca_plist_be32(r, *pos, ref_size);
 *pos += ref_size;
 return v;
}
/* Verifies the exact pinned shape: one array holding one dictionary whose
 * three entries are precisely the name/device-name/display-id metadata. */
static inline int ca_display_bplist_verify(const unsigned char *buf, size_t len, uint32_t display_id, const char *name, const char *device_name) {
 if(len < 48 || len > CA_BPLIST_MAX || memcmp(buf, "bplist00", 8) != 0) return 0;
 struct ca_plist_in r = { buf, len, 0 };
 const unsigned char *t = buf + len - 32;
 size_t offset_size = t[6], ref_size = t[7], table, count, end;
 uint64_t num_objects = ca_plist_get_be64(t + 8), top = ca_plist_get_be64(t + 16);
 table = (size_t)ca_plist_get_be64(t + 24);
 if(!offset_size || offset_size > 4 || !ref_size || ref_size > 4) return 0;
 if(num_objects != 8 || top >= num_objects) return 0;
 if(table < 8 || table >= len - 32 || table + 8 * offset_size != len - 32) return 0;
 size_t top_off = ca_plist_be32(&r, table + (size_t)top * offset_size, offset_size);
 if(r.bad || top_off < 8 || top_off >= len - 32) return 0;
 if(!ca_in_marker(&r, top_off, 0xa, &count, &end) || count != 1) return 0;
 uint32_t dict_ref = ca_in_ref(&r, &end, ref_size);
 if(r.bad || dict_ref >= num_objects) return 0;
 size_t dict_off = ca_plist_be32(&r, table + (size_t)dict_ref * offset_size, offset_size);
 if(r.bad || dict_off < 8 || dict_off >= len - 32) return 0;
 if(!ca_in_marker(&r, dict_off, 0xd, &count, &end) || count != 3) return 0;
 uint32_t key_refs[3], value_refs[3];
 for(unsigned i = 0; i < 3; i++) key_refs[i] = ca_in_ref(&r, &end, ref_size);
 for(unsigned i = 0; i < 3; i++) value_refs[i] = ca_in_ref(&r, &end, ref_size);
 if(r.bad) return 0;
 int seen_name = 0, seen_device = 0, seen_id = 0;
 for(unsigned i = 0; i < 3; i++) {
  size_t key_off = ca_plist_be32(&r, table + (size_t)key_refs[i] * offset_size, offset_size);
  size_t value_off = ca_plist_be32(&r, table + (size_t)value_refs[i] * offset_size, offset_size);
  size_t e = 0;
  if(r.bad || key_off < 8 || key_off >= len - 32 || value_off < 8 || value_off >= len - 32) return 0;
  int is_name = ca_in_string(&r, key_off, CA_DISPLAY_KEY_NAME, &e);
  int is_device = ca_in_string(&r, key_off, CA_DISPLAY_KEY_DEVICE_NAME, &e);
  int is_id = ca_in_string(&r, key_off, CA_DISPLAY_KEY_ID, &e);
  if(r.bad || (is_name ? 1 : 0) + (is_device ? 1 : 0) + (is_id ? 1 : 0) != 1) return 0;
  if(is_name) {
   if(seen_name || !ca_in_string(&r, value_off, name, &e)) return 0;
   seen_name = 1;
  } else if(is_device) {
   if(seen_device || !ca_in_string(&r, value_off, device_name, &e)) return 0;
   seen_device = 1;
  } else {
   size_t ve;
   uint32_t v = ca_in_int(&r, value_off, &ve);
   if(r.bad || v != display_id) return 0;
   seen_id = 1;
  }
 }
 return seen_name && seen_device && seen_id && !r.bad;
}

/* ---- Mach reply layout (compile-time pinned offsets) ---- */
#ifdef CA_DISPLAY_WIRE_MACH
#include <mach/mach.h>
#include <mach/ndr.h>
#include <mach/mig_errors.h>
/* SDK mach_msg_ool_descriptor_t as checked by the pinned client: descriptor
 * address at reply offset 28, the deallocate/copy/pad/type byte word at 36
 * (the type byte is offset 39), size at 40; the byte count repeats at 52. */
struct ca_getdisplays_reply {
 mach_msg_header_t head;
 mach_msg_body_t body;
 mach_msg_ool_descriptor_t displays;
 NDR_record_t ndr;
 uint32_t count;
};
_Static_assert(sizeof(struct ca_getdisplays_reply) == 56, "pinned __XGetDisplays reply size");
_Static_assert(offsetof(struct ca_getdisplays_reply, body) == 24, "pinned descriptor count offset");
_Static_assert(offsetof(struct ca_getdisplays_reply, displays) == 28, "pinned OOL descriptor offset");
_Static_assert(offsetof(struct ca_getdisplays_reply, ndr) == 44, "pinned reply NDR offset");
_Static_assert(offsetof(struct ca_getdisplays_reply, count) == 52, "pinned reply byte-count offset");
_Static_assert(sizeof(mig_reply_error_t) == 36, "pinned MIG error reply size");
#endif

#endif
