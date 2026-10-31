/* Pure C encoder for the experimental single-software-display reply.
 * QuartzCore SHA256 674b61f7dcdf75c4590b383ebcbf1d75a54d7f8ed726919732d44d37e8b9ec51:
 * __XGetDisplayInfo @0x2aac78; Display::update @0x11190.
 * Unknown physical/opaque metadata is unadvertised zero, not a claim that
 * UIKit accepts this payload. Nominal 60 Hz is configured, not measured.
 */
#ifndef LINUX_DISPLAY_CA_DISPLAY_INFO_H
#define LINUX_DISPLAY_CA_DISPLAY_INFO_H

#include <stddef.h>
#include <stdint.h>
#include <string.h>

#define CA_GETDISPLAYINFO_REQUEST_ID 0x9d28u
#define CA_GETDISPLAYINFO_REPLY_ID 0x9d8cu
#define CA_GETDISPLAYINFO_REQUEST_SIZE 0x24u
#define CA_DISPLAY_INFO_MAX_REPLY_SIZE 0x35cu
#define CA_DISPLAY_INFO_FIXED_SIZE 0x14cu
#define CA_DISPLAY_INFO_NOMINAL_HZ 60u

/* length includes exactly one trailing NUL; no embedded NUL or truncation.
 * The caller supplies readable storage for length bytes. */
struct ca_display_info_string {
 const char *bytes;
 size_t length;
};

struct ca_display_info_resource {
 uint32_t width, height, scale, display_id, provider_pid;
 uint64_t modes_address;
 size_t modes_allocation_bytes, page_size;
 struct ca_display_info_string uuid, container_id, product_name;
 unsigned char ndr[8];
};

/* Genuine builder @0x172ac..0x172c8: dimensions, unsigned 16.16 Hz,
 * color code 1 and encoding 1. No VRR/virtual/high-bandwidth flags.
 * Store this value little-endian as the first 8 bytes of the retained OOL
 * allocation. Returns zero for dimensions outside the packed 14-bit fields. */
static inline uint64_t ca_display_info_mode(uint32_t width, uint32_t height) {
 if(!width || width > 0x3fffu || !height || height > 0x3fffu) return 0;
 return UINT64_C(0x1080000000000000) | (uint64_t)width |
        ((uint64_t)height << 14) |
        ((uint64_t)(CA_DISPLAY_INFO_NOMINAL_HZ * 65536u) << 29);
}

static inline void ca_display_info_put32(unsigned char *p, uint32_t value) {
 for(unsigned i = 0; i < 4; ++i) p[i] = (unsigned char)(value >> (8u * i));
}
static inline void ca_display_info_put64(unsigned char *p, uint64_t value) {
 for(unsigned i = 0; i < 8; ++i) p[i] = (unsigned char)(value >> (8u * i));
}
static inline int ca_display_info_string_valid(struct ca_display_info_string s, size_t maximum) {
 return s.bytes && s.length && s.length <= maximum &&
        s.bytes[s.length - 1] == '\0' && !memchr(s.bytes, '\0', s.length - 1);
}
static inline int ca_display_info_uuid_valid(struct ca_display_info_string s) {
 if(!ca_display_info_string_valid(s, 0x40u) || s.length != 37) return 0;
 for(size_t i = 0; i < 36; ++i) {
  unsigned char c = (unsigned char)s.bytes[i];
  if(i == 8 || i == 13 || i == 18 || i == 23) { if(c != '-') return 0; }
  else if(!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f') ||
            (c >= 'A' && c <= 'F'))) return 0;
 }
 return 1;
}

/* Returns the complete reply size, or zero without modifying out on invalid
 * metadata/capacity. *fixed_offset is set to zero on failure when supplied.
 * Header bytes [0,24) remain zero for the Mach sender to fill. Input storage,
 * including fixed_offset, must not overlap out.
 *
 * Resource ownership is the caller's contract: modes_address must reference
 * the actual retained allocation, whose first 8 bytes equal mode(width,height)
 * above. A uint64_t address is deliberately not dereferenced by this encoder.
 * page_size is the actual host page size. No allocation or OS calls occur here.
 * This bounded experiment supports scale 1 only; display_id must be nonzero
 * although the reply carries no display-id field (it identifies the request).
 */
static inline size_t ca_display_info_encode(unsigned char *out, size_t capacity,
 const struct ca_display_info_resource *r, size_t *fixed_offset) {
 if(fixed_offset) *fixed_offset = 0;
 if(!out || !r || !ca_display_info_mode(r->width, r->height) || r->scale != 1 ||
    !r->display_id || !r->provider_pid || r->provider_pid > INT32_MAX ||
    r->page_size < 4096 || r->page_size > UINT32_MAX ||
    (r->page_size & (r->page_size - 1)) || !r->modes_address ||
    (r->modes_address & (r->page_size - 1)) ||
    r->modes_allocation_bytes < r->page_size ||
    r->modes_allocation_bytes > UINT32_MAX ||
    r->modes_allocation_bytes % r->page_size ||
    r->modes_address > UINT64_MAX - r->modes_allocation_bytes ||
    !ca_display_info_uuid_valid(r->uuid) ||
    !ca_display_info_string_valid(r->container_id, 0x40u) ||
    !ca_display_info_string_valid(r->product_name, 0x100u)) return 0;

 size_t a1 = (r->uuid.length + 3u) & ~(size_t)3u;
 size_t a2 = (r->container_id.length + 3u) & ~(size_t)3u;
 size_t a3 = (r->product_name.length + 3u) & ~(size_t)3u;
 size_t fixed = 0x90u + a1 + a2 + a3;
 size_t length = fixed + CA_DISPLAY_INFO_FIXED_SIZE;
 if(length > CA_DISPLAY_INFO_MAX_REPLY_SIZE || capacity < length) return 0;

 memset(out, 0, length);
 ca_display_info_put32(out + 0x18, 5);
 /* OOL descriptors @0x2aad84..0x2aad98: deallocate=0, virtual-copy=1,
  * pad=0, type=1. The caller retains the immutable mode page for re-send;
  * unlike the pinned server, the send must not deallocate that allocation.
  * OOL2/3/4 are absent in the actual server paths. */
 for(size_t d = 0x1c; d <= 0x4c; d += 0x10)
  ca_display_info_put32(out + d + 8, 0x01000100u);
 ca_display_info_put64(out + 0x1c, r->modes_address);
 ca_display_info_put32(out + 0x28, (uint32_t)r->modes_allocation_bytes);
 /* Optional null Shmem: server @0x2ab0a8..0x2ab0d0; client bypasses
  * new_shmem @0x12168. Send COPY_SEND=19; receive validation sees 17. */
 out[0x66] = 0x13;
 memcpy(out + 0x68, r->ndr, 8);
 /* Initial seeds are 1 for this resource snapshot. Prefix words are two
  * integers, not a double (@0x12ac8..0x12ad4, @0x12034..0x1203c). */
 ca_display_info_put32(out + 0x70, 1);
 ca_display_info_put32(out + 0x74, 1);
 ca_display_info_put32(out + 0x7c, (uint32_t)r->uuid.length);
 memcpy(out + 0x80, r->uuid.bytes, r->uuid.length);
 ca_display_info_put32(out + 0x84 + a1, (uint32_t)r->container_id.length);
 memcpy(out + 0x88 + a1, r->container_id.bytes, r->container_id.length);
 ca_display_info_put32(out + 0x8c + a1 + a2, (uint32_t)r->product_name.length);
 memcpy(out + 0x90 + a1 + a2, r->product_name.bytes, r->product_name.length);

 unsigned char *f = out + fixed;
 uint64_t mode = ca_display_info_mode(r->width, r->height);
 ca_display_info_put32(f + 0x00, (uint32_t)r->modes_allocation_bytes);
 ca_display_info_put32(f + 0x0c, 1);
 ca_display_info_put64(f + 0x14, mode);
 ca_display_info_put64(f + 0x1c, mode);
 /* Bounds/frame and native size @0x12b5c..0x12bb4, @0x12270..0x12294. */
 ca_display_info_put32(f + 0x38, r->width);
 ca_display_info_put32(f + 0x3c, r->height);
 ca_display_info_put32(f + 0x48, r->width);
 ca_display_info_put32(f + 0x4c, r->height);
 /* Main-like tag 1: FrontBoardServices FBSDisplayTagToFBSDisplayType
  * @0x4fdc8..0x4fddc. Raw CA displayType remains unadvertised zero. */
 ca_display_info_put32(f + 0x54, 1);
 ca_display_info_put32(f + 0x58, r->provider_pid);
 /* F+0x50 capabilities stay false: no overscan/cloning/extended color.
  * Unit overscan factors leave safe bounds intact; getters @0xf508..0xf568. */
 ca_display_info_put32(f + 0x5c, 0x3f800000u);
 ca_display_info_put32(f + 0x60, 0x3f800000u);
 /* Logical/min/max scales are IEEE binary32; point/preferred UI are u32
  * (@0xfb38..0xfbe8; create_mode @0x16954). */
 for(size_t s = 0x68; s <= 0x74; s += 4)
  ca_display_info_put32(f + s, 0x3f800000u);
 ca_display_info_put32(f + 0x78, 1);
 ca_display_info_put32(f + 0x84, r->width);
 ca_display_info_put32(f + 0x88, r->height);
 /* IEEE binary64 1/60 seconds, configured nominal periods only. These
  * are not Hz: getters @0xf754..0xf824 invert/round/invert the periods. */
 for(size_t p = 0x9c; p <= 0xac; p += 8)
  ca_display_info_put64(f + p, UINT64_C(0x3f91111111111111));
 ca_display_info_put32(f + 0xb4, 1); /* minimum interval in nominal frames */
 /* Display::update loads wire F+0x100 @0x12c94 and stores it in the
  * display's preferred UI scale @0x12138; create_mode copies that value
  * into CADisplayMode @0x16954. Leaving it zero invokes a device heuristic
  * (which selects 2 for this provider name), rather than resource scale 1. */
 ca_display_info_put32(f + 0x100, r->scale);
 /* Empty PerModeInfo vector is supported @0x2aaf98..0x2ab014; missing
  * info initializes to zero @0xba354..0xba35c with @0x168b0/@0x168d4.
  * F+0xcc is zero with the null Shmem. Physical size, orientations and
  * remaining opaque fields stay explicitly experimental zero defaults. */
 if(fixed_offset) *fixed_offset = fixed;
 return length;
}

#endif
