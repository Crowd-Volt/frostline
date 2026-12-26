/* scene tap (DESIGN-scene-stream phase A): DisplayHost's side of the FLS1 scene stream (docs/scene/FLS1.md).
 *
 * Pure C with no QuartzCore in it, so the host compiles and tests exactly this file (canon/stack/runner/tests/test_scene_tap.py).
 * The QuartzCore reader (scene_tap_qc.h) walks the render tree and describes each layer to the core here; the core keeps a
 * mirror per node, keyed by (context id, layer identity), and turns differences into FLS1 ops:
 *   - st_node_begin / st_group / st_kids / st_anim / st_node_end per layer, inside st_commit_begin .. st_commit_end;
 *   - a node whose cheap signature (st_node_begin's sig) is unchanged keeps every group without being re-encoded;
 *   - a node is dropped when no parent lists it any more at the end of a commit (not by a full sweep), so a commit costs
 *     the layers walked, never the whole stream.
 * Output goes to a ring file in FRAMES (scene.fls1) that only DisplayHost writes; the host reads it through
 * canon/go/adapters/scenetap. Everything the host reads is untrusted there: this file keeps the stream canonical and under
 * the caps of FLS1 section 9 so an honest tap is never refused, and nothing here trusts the host page beyond "run or idle" and
 * "this far read" (below): the second can only hold pictures back.
 * Who can start it: the demand page must be a 0644-style file of this account (st_demand_ok), which keeps other accounts out.
 * The host and the guest run as the same account and FRAMES is guest-writable, so the app itself can still write a demand
 * page and read the ring: the lease is not a host-only switch. What the app gets is its own device's visible scene: a hidden
 * or transparent layer (without animations) ships no pixels and nothing below it is walked, host links are followed only
 * through visible layer-hosts, and the stream never names a host path. A refused commit or a failed ring write rests
 * ST_BACKOFF_NS and the third turns the tap off, so no page can make it walk a tree it already refused on every tick. When
 * the lease ends, everything is freed and the ring goes back to its header.
 * Strikes are not the bound on a page the app writes: moving `want` every tick gets a full SNAPSHOT walk every tick with no
 * strike, and ending and restarting the lease frees the tap and its strikes. The bound is the per-commit caps (ST_IMAGE_BUDGET
 * of pixels, ST_VISIT_BUDGET layers), and the cost lands only on the app's own device. Any animation on a hidden or
 * transparent parent (even opacity 0 to 0) walks its subtree, as the animation may show it. A demand page that is there but
 * refused (owner, mode, links) is logged once per reason (st_demand_refusal), so a wrong host writer is not a silent off.
 * A false reader's place on that page wins the app nothing either: it is only compared with the ring's own numbers, never used
 * as an address or a length, and all it can do is keep pictures of the app's own screen out of the app's own stream (their
 * layers stay tiled): beside a true reader for half a second, or down to 8 to 16 MB a second for as long as it is written anew;
 * where nobody else reads, for good. Messages other than pictures never wait for a reader.
 *
 * Ring file (little endian): a 4096-byte header {u32 magic 'FLSR', u32 version 1, u64 epoch, u64 head, u64 capacity,
 * u64 check, u64 reach (st_ring_reach)}, then capacity bytes of records. head counts every byte ever written; a record at absolute position p lives at
 * 4096 + p % capacity and is {u32 length, length bytes = one FLS1 frame (u32 BE length, u8 tag, payload)}; a record never
 * straddles the end: a u32 0 there means "continue at the start". The header is rewritten after each record is complete
 * (reach before its first byte), and a pwrite of head to scene.tick wakes inotify readers. A reader whose position fell more than capacity behind head
 * lost data and asks for a SNAPSHOT.
 *
 * Demand page (scene.demand, written by the host): {u32 magic 'FLSD', u32 version 1, u64 want, u64 beat, u64 check}. The tap
 * runs while the beat moved within ST_LEASE_NS; every change of want asks for a SNAPSHOT. No page, a torn page or an old
 * beat: the tap does nothing at all.
 * From byte 64 on it holds ST_PLACES readers' places of 64 bytes, each {u64 reader, u64 epoch, u64 position, u64 beat, u64 check}:
 * the reader (0: the place is free) has copied everything before position out of the ring of that epoch. A picture is written
 * only while the slowest of them has little left to read (st_ring_room): pictures never run over the ones before them, and the
 * words behind them come soon. A reader whose next bytes have lain there for ST_PLACE_NS holds up nobody else, and may then
 * fall behind the ring, as without places (st_demand_slowest). A host that writes no places leaves zeros there: nothing waits.
 * The beat is for the readers among themselves (whose place is free again). A sixth word says that the reader knows form 2 of the
 * feed (st_demand_form): st_words_check over {reader, 2}, so what an older host left there never says it for the next one. */
#ifndef FL_SCENE_TAP_H
#define FL_SCENE_TAP_H
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <sys/types.h>

/* ---------- limits (FLS1 section 9, with margin) ---------- */
enum {
    ST_MAX_MSG = 15 << 20,          /* one message, below the 16 MiB cap */
    ST_MAX_OPS = 200000,            /* ops per SNAPSHOT/COMMIT, below 262,144 */
    ST_MAX_NODES = 60000,           /* live nodes, below 65,536 */
    ST_MAX_KIDS = 16000,            /* children in one KIDS, below 16,384 */
    ST_MAX_CTX = 240,               /* contexts, below 256 */
    ST_MAX_STR = 4000,              /* string bytes, below 4,096 */
    ST_MAX_IMAGE_SIDE = 16384,
    ST_GROUPS = 33,                 /* property groups 0..28 (FLS1 5.2), and form 2's 29..32 */
    ST_MAX_ANIMS = 64,              /* animations kept per node */
    ST_MAX_STOPS = 64,              /* gradient stops (FLS1 9) */
    ST_MAX_ID = 1 << 20,            /* node ids restart at every SNAPSHOT; past this a SNAPSHOT is forced */
    ST_VISIT_BUDGET = 2 * 60000,    /* layers one commit may visit (a malformed tree is refused, not walked forever) */
    ST_PATH_BUDGET = 4 << 20,       /* PATH bytes one commit may define (more: the shape is tiled) */
    ST_ANIM_BUDGET = 2 << 20,       /* animation bytes one commit may carry (more: the node is tiled, retried next commit) */
    ST_GRADIENT_BUDGET = 1 << 20,   /* gradient bytes one commit may carry (more: the node is tiled, retried next commit) */
    ST_FILTER_BUDGET = 1 << 20,     /* filter bytes one commit may carry (more: the node is tiled, retried next commit) */
    ST_IMAGE_BUDGET = 20 << 20,     /* RAWIMAGE bytes one commit may queue (more: the node is tiled now, retried next commit) */
    ST_SURFACE_BUDGET = 16 << 20,   /* IOSurface pixel bytes one commit may read (a 3x full screen fits; more: tiled, next commit) */
    ST_SURFACE_LOCKS = 256,         /* IOSurface locks one commit may take (each two round trips to the surface server: SEC-3280 F4) */
    ST_BACKOFF_NS = 30000000000ull, /* after a refused commit the tap rests this long; the third refusal turns it off */
};

/* FLS1 tags and opcodes */
enum { ST_HELLO = 0x10, ST_SNAPSHOT = 0x11, ST_COMMIT = 0x12, ST_CLOCK = 0x13, ST_BYE = 0x16, ST_RAWIMAGE = 0x1f };
enum { ST_OP_CTX = 1, ST_OP_CTXDROP = 2, ST_OP_NODE = 3, ST_OP_DROP = 4, ST_OP_KIDS = 5, ST_OP_PROPS = 6, ST_OP_PATH = 7,
       ST_OP_ANIM = 8, ST_OP_UNANIM = 9 };
/* node kinds (FLS1 5.1) */
enum { ST_K_LAYER = 0, ST_K_HOST = 1, ST_K_SHAPE = 2, ST_K_GRADIENT = 3, ST_K_T3D = 4, ST_K_REPLICATOR = 5, ST_K_BACKDROP = 6,
       ST_K_PORTAL = 7, ST_K_SDF = 8, ST_K_SDF_ELEMENT = 9, ST_K_SURFACE = 10, ST_K_TILE = 11, ST_K_EMITTER = 12 };
/* property group bits (FLS1 5.2) */
enum { ST_G_BOUNDS = 0, ST_G_POSITION, ST_G_ANCHOR, ST_G_Z, ST_G_TRANSFORM, ST_G_SUBLAYER_TRANSFORM, ST_G_OPACITY, ST_G_FLAGS,
       ST_G_CORNERS, ST_G_BACKGROUND, ST_G_BORDER, ST_G_SHADOW, ST_G_MASK, ST_G_CONTENTS, ST_G_TINT, ST_G_FILTERS,
       ST_G_BACKGROUND_FILTERS, ST_G_COMPOSITING_FILTER, ST_G_SHAPE, ST_G_GRADIENT, ST_G_TIMING, ST_G_NAME, ST_G_HOST_CTX,
       ST_G_TILE, ST_G_UNSUPPORTED, ST_G_REPLICATOR, ST_G_BACKDROP, ST_G_PORTAL, ST_G_SDF,
       ST_G_WAITS, ST_G_MESH, ST_G_FILTERS2,   /* form 2 alone, and */
       ST_G_CONTENTS_TRANSFORM };   /* 6 f32 a b c d tx ty: moves the contents inside the layer, in its own coordinates */

/* ---------- growable byte buffer ---------- */
typedef struct { uint8_t *p; size_t n, cap; int bad; } st_buf;
static inline int st_reserve(st_buf *b, size_t more) {
    if (b->bad) return 0;
    if (more > ST_MAX_MSG || b->n + more > (size_t)ST_MAX_MSG + 64) { b->bad = 1; return 0; }
    if (b->n + more <= b->cap) return 1;
    size_t c = b->cap ? b->cap : 256;
    while (c < b->n + more) c *= 2;
    uint8_t *q = (uint8_t *)realloc(b->p, c);
    if (!q) { b->bad = 1; return 0; }
    b->p = q; b->cap = c; return 1;
}
static inline void st_raw(st_buf *b, const void *v, size_t n) { if (n && st_reserve(b, n)) { memcpy(b->p + b->n, v, n); b->n += n; } }
static inline void st_u8(st_buf *b, unsigned v) { uint8_t x = (uint8_t)v; st_raw(b, &x, 1); }
static inline void st_u16(st_buf *b, unsigned v) { uint8_t x[2] = {(uint8_t)v, (uint8_t)(v >> 8)}; st_raw(b, x, 2); }
static inline void st_u32(st_buf *b, uint32_t v) { uint8_t x[4]; for (int i = 0; i < 4; i++) x[i] = (uint8_t)(v >> 8 * i); st_raw(b, x, 4); }
static inline void st_u64(st_buf *b, uint64_t v) { uint8_t x[8]; for (int i = 0; i < 8; i++) x[i] = (uint8_t)(v >> 8 * i); st_raw(b, x, 8); }
/* floats: NaN and infinities are refused by the codecs, so they become 0 here */
static inline float st_finite32(double v) { return (v == v && v < 3.0e38 && v > -3.0e38) ? (float)v : 0.0f; }
static inline void st_f32(st_buf *b, double v) { float f = st_finite32(v); uint32_t u; memcpy(&u, &f, 4); st_u32(b, u); }
static inline void st_f64(st_buf *b, double v) { if (!(v == v && v < 1.0e300 && v > -1.0e300)) v = 0; uint64_t u; memcpy(&u, &v, 8); st_u64(b, u); }
static inline void st_vu(st_buf *b, uint64_t v) {   /* minimal LEB128 */
    uint8_t x[10]; int n = 0;
    do { uint8_t c = v & 0x7f; v >>= 7; x[n++] = (uint8_t)(c | (v ? 0x80 : 0)); } while (v && n < 10);
    st_raw(b, x, (size_t)n);
}
/* strings: valid UTF-8 only (invalid bytes become '?'), at most ST_MAX_STR bytes, cut on a character boundary */
static inline void st_str(st_buf *b, const char *s, size_t n) {
    if (!s) n = 0;
    if (n > ST_MAX_STR) n = ST_MAX_STR;
    uint8_t tmp[ST_MAX_STR]; size_t o = 0;
    for (size_t i = 0; i < n;) {
        uint8_t c = (uint8_t)s[i]; size_t len = c < 0x80 ? 1 : (c >> 5) == 6 ? 2 : (c >> 4) == 14 ? 3 : (c >> 3) == 30 ? 4 : 0;
        int ok = len && i + len <= n;
        for (size_t k = 1; ok && k < len; k++) ok = ((uint8_t)s[i + k] >> 6) == 2;
        if (ok && len == 2 && c < 0xc2) ok = 0;                                          /* overlong */
        if (ok && len == 3) { uint32_t cp = ((c & 15u) << 12) | (((uint8_t)s[i+1] & 63u) << 6) | ((uint8_t)s[i+2] & 63u);
                              if (cp < 0x800 || (cp >= 0xd800 && cp <= 0xdfff)) ok = 0; }
        if (ok && len == 4) { uint32_t cp = ((c & 7u) << 18) | (((uint8_t)s[i+1] & 63u) << 12) | (((uint8_t)s[i+2] & 63u) << 6) | ((uint8_t)s[i+3] & 63u);
                              if (cp < 0x10000 || cp > 0x10ffff) ok = 0; }
        if (!ok) { tmp[o++] = '?'; i++; continue; }
        memcpy(tmp + o, s + i, len); o += len; i += len;
    }
    st_vu(b, o); st_raw(b, tmp, o);
}
static inline void st_color(st_buf *b, unsigned space, double r, double g, double bl, double a) {
    st_u8(b, space); st_f32(b, r); st_f32(b, g); st_f32(b, bl); st_f32(b, a);
}
static inline void st_rect(st_buf *b, double x, double y, double w, double h) { st_f32(b, x); st_f32(b, y); st_f32(b, w); st_f32(b, h); }
/* a CATransform3D (row vectors, m11..m44) as FLS1's mat: 6 floats when it is affine, else 16 */
static inline void st_mat(st_buf *b, const double m[16]) {
    int affine = m[2] == 0 && m[3] == 0 && m[6] == 0 && m[7] == 0 && m[8] == 0 && m[9] == 0 && m[10] == 1 && m[11] == 0 &&
                 m[14] == 0 && m[15] == 1;
    if (affine) { st_u8(b, 6); st_f32(b, m[0]); st_f32(b, m[1]); st_f32(b, m[4]); st_f32(b, m[5]); st_f32(b, m[12]); st_f32(b, m[13]); }
    else { st_u8(b, 16); for (int i = 0; i < 16; i++) st_f32(b, m[i]); }
}
static inline int st_mat_identity(const double m[16]) {
    for (int i = 0; i < 16; i++) if (m[i] != ((i % 5) == 0 ? 1.0 : 0.0)) return 0;
    return 1;
}

/* ---------- hashing ---------- */
/* FNV-1a 64 for mirror comparisons (never on the wire) */
static inline uint64_t st_fnv(uint64_t h, const void *p, size_t n) {
    const uint8_t *s = (const uint8_t *)p;
    for (size_t i = 0; i < n; i++) { h ^= s[i]; h *= 0x100000001b3ull; }
    return h;
}
#define ST_FNV0 0xcbf29ce484222325ull
/* SHA-256 (FIPS 180-4), our own implementation for the wire hashes (images: FLS1 section 6; paths). Where the target has the
 * ARMv8 SHA-256 instructions (__ARM_FEATURE_SHA2: DisplayHost's arm64 simulator target has them) whole blocks go through
 * st_sha_blocks_arm, one inline asm that keeps state, schedule and constants in registers (MEASURED, lab 5 Neoverse-N2,
 * clang -O2 as DisplayHost is built: 0.48 ms a MiB against 3.68 for st_sha_block; the same rounds as intrinsics 0.79, and
 * at -O0 the asm holds 0.48 where intrinsics fall to 8.4).
 * Elsewhere, or with ST_SHA_SOFT, st_sha_block alone; both give the same digest (test_scene_tap_sha). The host CPU must have
 * the sha2 instructions too: frostline_hostcheck.CPU_REQUIRED and the installer's CPU check refuse one without them. */
typedef struct { uint32_t h[8]; uint64_t len; uint8_t buf[64]; size_t fill; } st_sha;
static const uint32_t st_sha_k[64] = {
    0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,
    0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,
    0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,
    0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
    0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,
    0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2};
#define ST_ROR(x, n) (((x) >> (n)) | ((x) << (32 - (n))))
static inline void st_sha_block(st_sha *s, const uint8_t *p) {
    uint32_t w[64], a, b, c, d, e, f, g, h;
    for (int i = 0; i < 16; i++) w[i] = (uint32_t)p[4*i] << 24 | (uint32_t)p[4*i+1] << 16 | (uint32_t)p[4*i+2] << 8 | p[4*i+3];
    for (int i = 16; i < 64; i++) {
        uint32_t s0 = ST_ROR(w[i-15], 7) ^ ST_ROR(w[i-15], 18) ^ (w[i-15] >> 3), s1 = ST_ROR(w[i-2], 17) ^ ST_ROR(w[i-2], 19) ^ (w[i-2] >> 10);
        w[i] = w[i-16] + s0 + w[i-7] + s1;
    }
    a = s->h[0]; b = s->h[1]; c = s->h[2]; d = s->h[3]; e = s->h[4]; f = s->h[5]; g = s->h[6]; h = s->h[7];
    for (int i = 0; i < 64; i++) {
        uint32_t t1 = h + (ST_ROR(e, 6) ^ ST_ROR(e, 11) ^ ST_ROR(e, 25)) + ((e & f) ^ (~e & g)) + st_sha_k[i] + w[i];
        uint32_t t2 = (ST_ROR(a, 2) ^ ST_ROR(a, 13) ^ ST_ROR(a, 22)) + ((a & b) ^ (a & c) ^ (b & c));
        h = g; g = f; f = e; e = d + t1; d = c; c = b; b = a; a = t1 + t2;
    }
    s->h[0] += a; s->h[1] += b; s->h[2] += c; s->h[3] += d; s->h[4] += e; s->h[5] += f; s->h[6] += g; s->h[7] += h;
}
#if defined(__aarch64__) && defined(__ARM_FEATURE_SHA2) && !defined(ST_SHA_SOFT)
#define ST_SHA_ARM 1
/* one quad-round: W + K for 4 rounds into v16, the next schedule word a (from a b c d), then 4 rounds of h0 = v0 abcd, h1 = v1 efgh */
#define ST_SHA_QR(a, b, c, d) \
    "ld1 {v16.4s}, [x9], #16\n\t" "add v16.4s, v16.4s, " a ".4s\n\t" "sha256su0 " a ".4s, " b ".4s\n\t" \
    "mov v17.16b, v0.16b\n\t" "sha256h q0, q1, v16.4s\n\t" "sha256h2 q1, q17, v16.4s\n\t" "sha256su1 " a ".4s, " c ".4s, " d ".4s\n\t"
#define ST_SHA_QL(a) \
    "ld1 {v16.4s}, [x9], #16\n\t" "add v16.4s, v16.4s, " a ".4s\n\t" \
    "mov v17.16b, v0.16b\n\t" "sha256h q0, q1, v16.4s\n\t" "sha256h2 q1, q17, v16.4s\n\t"
/* nb whole blocks at p into h[8]. Reads exactly nb * 64 bytes at p and the 256 bytes of st_sha_k; writes only h. nb 0 reads
 * and writes nothing (the cbz: without it the subs would wrap and read on past p). Uses v0-v7, v16, v17 and x9 (none
 * callee-saved) */
static inline void st_sha_blocks_arm(uint32_t h[8], const uint8_t *p, size_t nb) {
    __asm__ volatile(
        "cbz %[nb], 2f\n\t"
        "ld1 {v0.4s, v1.4s}, [%[h]]\n\t"
        "1:\n\t"
        "ld1 {v4.16b, v5.16b, v6.16b, v7.16b}, [%[p]], #64\n\t"
        "rev32 v4.16b, v4.16b\n\t" "rev32 v5.16b, v5.16b\n\t" "rev32 v6.16b, v6.16b\n\t" "rev32 v7.16b, v7.16b\n\t"
        "mov v2.16b, v0.16b\n\t" "mov v3.16b, v1.16b\n\t" "mov x9, %[k]\n\t"
        ST_SHA_QR("v4", "v5", "v6", "v7") ST_SHA_QR("v5", "v6", "v7", "v4") ST_SHA_QR("v6", "v7", "v4", "v5") ST_SHA_QR("v7", "v4", "v5", "v6")
        ST_SHA_QR("v4", "v5", "v6", "v7") ST_SHA_QR("v5", "v6", "v7", "v4") ST_SHA_QR("v6", "v7", "v4", "v5") ST_SHA_QR("v7", "v4", "v5", "v6")
        ST_SHA_QR("v4", "v5", "v6", "v7") ST_SHA_QR("v5", "v6", "v7", "v4") ST_SHA_QR("v6", "v7", "v4", "v5") ST_SHA_QR("v7", "v4", "v5", "v6")
        ST_SHA_QL("v4") ST_SHA_QL("v5") ST_SHA_QL("v6") ST_SHA_QL("v7")
        "add v0.4s, v0.4s, v2.4s\n\t" "add v1.4s, v1.4s, v3.4s\n\t"
        "subs %[nb], %[nb], #1\n\t" "b.ne 1b\n\t"
        "st1 {v0.4s, v1.4s}, [%[h]]\n\t"
        "2:\n\t"
        : [p] "+r"(p), [nb] "+r"(nb) : [h] "r"(h), [k] "r"(st_sha_k)
        : "x9", "v0", "v1", "v2", "v3", "v4", "v5", "v6", "v7", "v16", "v17", "memory", "cc");
}
#undef ST_SHA_QR
#undef ST_SHA_QL
#endif
/* nb whole blocks at p */
static inline void st_sha_blocks(st_sha *s, const uint8_t *p, size_t nb) {
#ifdef ST_SHA_ARM
    st_sha_blocks_arm(s->h, p, nb);
#else
    for (; nb; nb--, p += 64) st_sha_block(s, p);
#endif
}
static inline void st_sha_init(st_sha *s) {
    static const uint32_t iv[8] = {0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19};
    memcpy(s->h, iv, sizeof iv); s->len = 0; s->fill = 0;
}
static inline void st_sha_add(st_sha *s, const void *v, size_t n) {
    const uint8_t *p = (const uint8_t *)v; s->len += n;
    if (s->fill) { size_t k = 64 - s->fill; if (k > n) k = n; memcpy(s->buf + s->fill, p, k); s->fill += k; p += k; n -= k;
                   if (s->fill == 64) { st_sha_blocks(s, s->buf, 1); s->fill = 0; } }
    st_sha_blocks(s, p, n / 64); p += n / 64 * 64; n %= 64;
    if (n) { memcpy(s->buf, p, n); s->fill = n; }
}
static inline void st_sha_end(st_sha *s, uint8_t out[32]) {
    uint64_t bits = s->len * 8; uint8_t pad = 0x80, z = 0;
    st_sha_add(s, &pad, 1);
    while (s->fill != 56) st_sha_add(s, &z, 1);
    uint8_t L[8]; for (int i = 0; i < 8; i++) L[i] = (uint8_t)(bits >> (56 - 8 * i));
    st_sha_add(s, L, 8);
    for (int i = 0; i < 8; i++) { out[4*i] = (uint8_t)(s->h[i] >> 24); out[4*i+1] = (uint8_t)(s->h[i] >> 16); out[4*i+2] = (uint8_t)(s->h[i] >> 8); out[4*i+3] = (uint8_t)s->h[i]; }
}
/* FLS1 image hash: first 16 bytes of SHA-256("FLI1" + u8 format + u32 LE w + u32 LE h + pixels) */
static inline void st_image_hash(unsigned format, uint32_t w, uint32_t h, const uint8_t *px, size_t n, uint8_t out[16]) {
    st_sha s; st_sha_init(&s);
    uint8_t head[13] = {'F', 'L', 'I', '1', (uint8_t)format};
    for (int i = 0; i < 4; i++) { head[5 + i] = (uint8_t)(w >> 8 * i); head[9 + i] = (uint8_t)(h >> 8 * i); }
    st_sha_add(&s, head, 13); st_sha_add(&s, px, n);
    uint8_t d[32]; st_sha_end(&s, d); memcpy(out, d, 16);
}
/* bytes per pixel of the canonical formats: 0 RGBA8 premultiplied, 1 A8, 2 RGBA16F */
static inline unsigned st_format_bpp(unsigned f) { return f == 0 ? 4 : f == 1 ? 1 : f == 2 ? 8 : 0; }

/* ---------- the mirror ---------- */
typedef struct {
    uint64_t ident;                 /* the reader's layer identity within the context (0: free slot) */
    uint32_t ctx, id;               /* context id, FLS1 node id */
    uint32_t parent;                /* node id of the node whose KIDS (or mask) holds this one, 0 = none */
    uint8_t kind, pending_drop, has_kids;
    uint32_t seen, kmark;           /* commit generation of the last visit; st_kids' stamp */
    uint64_t sig;                   /* the reader's cheap signature of everything shipped; 0 = always re-encode */
    uint64_t group[ST_GROUPS];      /* FNV of each group's encoded bytes; 0 = default (never sent) */
    uint64_t kids_hash; uint32_t nkids; uint32_t *kids;
    uint32_t mask;                  /* node id of this node's mask layer (held by this node), 0 = none */
    uint8_t nanim; struct st_animrec *anims;   /* attached animations: key hash, body hash, key text */
    uint16_t iwait; uint32_t iwgen; uint32_t iwn;   /* the reader's image wait for this node (commits in a row, last, bytes) */
    uint32_t src;                   /* a portal's source node as the reader last resolved it (0: none); never sent by itself */
    uint8_t mod_odd;                /* the reader said of it that a modifier moves something it does not follow (stq_place.odd) */
    uint8_t glass;                  /* it has a filter this phone draws with its own code (scene_glass.h says what it drew) */
    uint8_t shadow_path[16];        /* the path its shadow group names: a modifier may move the rest of the shadow with no walk */
} st_node;
struct st_animrec { uint64_t key, val; char txt[96]; uint8_t len; uint32_t src; };   /* src: a match animation's source node, as the
                                                                                      * reader last resolved it */
typedef struct { uint32_t ctx, root; uint32_t gen; } st_ctxrec;
#define ST_ROOT 0x80000000u   /* parent of a context's root node */
typedef struct st_tap {
    st_node *nodes; uint32_t cap, count;     /* open addressing on (ctx, ident) */
    uint32_t *byid; uint32_t byid_cap;       /* node id -> slot + 1 */
    uint32_t next_id;
    st_ctxrec ctxs[ST_MAX_CTX]; unsigned nctx;
    /* current commit */
    st_buf ops; uint32_t nops; int snapshot, open; uint32_t gen;
    int snap_cur;                            /* this commit is a SNAPSHOT (latched at st_commit_begin; snapshot then asks for the next) */
    uint32_t *drops; uint32_t ndrops, drops_cap;
    st_buf pre;                              /* PATH ops and other definitions that must precede their users */
    /* per-node encoding in progress */
    st_buf gbuf[ST_GROUPS]; uint64_t gset;   /* groups described by the reader this node */
    st_buf dflt[ST_GROUPS]; uint64_t dflt_ok; /* each group's default bytes, made once */
    uint32_t cur;                            /* slot + 1 of the node being described */
    int cur_new, cur_skip;
    st_buf abuf; uint64_t akey[ST_MAX_ANIMS], aval[ST_MAX_ANIMS]; uint32_t aoff[ST_MAX_ANIMS], alen[ST_MAX_ANIMS], asrc[ST_MAX_ANIMS]; uint8_t nak;
    char akeys[ST_MAX_ANIMS][96]; uint8_t akeylen[ST_MAX_ANIMS];
    uint32_t seq; double media;
    uint32_t kstamp;                         /* st_kids: one stamp per call, so a list diff is O(n) */
    uint64_t hold_until; unsigned strikes;   /* back-off after refused commits (st_refused) */
    /* stats */
    uint64_t commits, emitted_ops, bytes, refused;
} st_tap;

static inline void st_tap_reset(st_tap *t) {   /* forget the stream (a new viewer epoch): the next commit is a SNAPSHOT */
    for (uint32_t i = 0; i < t->cap; i++) { free(t->nodes[i].kids); free(t->nodes[i].anims); }
    if (t->nodes) memset(t->nodes, 0, sizeof(st_node) * t->cap);
    /* a SNAPSHOT re-declares every id: ids restart at 1 and the id table goes back to its first size */
    if (t->byid_cap > 8192) { uint32_t *q = (uint32_t *)realloc(t->byid, 8192 * sizeof(uint32_t)); if (q) { t->byid = q; t->byid_cap = 8192; } }
    if (t->byid) memset(t->byid, 0, sizeof(uint32_t) * t->byid_cap);
    t->count = 0; t->nctx = 0; t->snapshot = 1; t->next_id = 1;
}
/* everything the tap holds, back to nothing (the lease ended); st_tap_init starts it again */
static inline void st_tap_free(st_tap *t) {
    if (t->nodes) for (uint32_t i = 0; i < t->cap; i++) { free(t->nodes[i].kids); free(t->nodes[i].anims); }
    free(t->nodes); free(t->byid); free(t->drops); free(t->ops.p); free(t->pre.p); free(t->abuf.p);
    for (unsigned b = 0; b < ST_GROUPS; b++) { free(t->gbuf[b].p); free(t->dflt[b].p); }
    memset(t, 0, sizeof *t);
}
/* a refused commit: rest ST_BACKOFF_NS (no walk), then try a SNAPSHOT again; the third refusal turns the tap off.
 * Returns 1 when the tap is off for good. */
static inline int st_refused(st_tap *t, uint64_t now) {
    t->strikes++; t->hold_until = now + ST_BACKOFF_NS; t->snapshot = 1;
    return t->strikes >= 3;
}
static inline int st_held(const st_tap *t, uint64_t now) { return now < t->hold_until; }
static inline int st_tap_init(st_tap *t) {
    memset(t, 0, sizeof *t);
    t->cap = 4096; t->nodes = (st_node *)calloc(t->cap, sizeof(st_node));
    t->byid_cap = 8192; t->byid = (uint32_t *)calloc(t->byid_cap, sizeof(uint32_t));
    t->next_id = 1; t->snapshot = 1;
    return t->nodes && t->byid ? 0 : -1;
}
static inline uint64_t st_mix(uint32_t ctx, uint64_t ident) {
    uint64_t h = ident ^ ((uint64_t)ctx * 0x9e3779b97f4a7c15ull);
    h ^= h >> 31; h *= 0xbf58476d1ce4e5b9ull; h ^= h >> 29; return h;
}
static inline st_node *st_slot(st_tap *t, uint32_t i) { return &t->nodes[i]; }
static inline uint32_t st_find(const st_tap *t, uint32_t ctx, uint64_t ident) {   /* slot + 1, or 0 */
    uint32_t m = t->cap - 1, i = (uint32_t)st_mix(ctx, ident) & m;
    for (uint32_t k = 0; k < t->cap; k++, i = (i + 1) & m) {
        const st_node *n = &t->nodes[i];
        if (!n->ident) return 0;
        if (n->ident == ident && n->ctx == ctx && n->id) return i + 1;
    }
    return 0;
}
static inline st_node *st_byid(st_tap *t, uint32_t id) {
    if (!id || id >= t->byid_cap || !t->byid[id]) return NULL;
    return &t->nodes[t->byid[id] - 1];
}
static int st_grow(st_tap *t);
/* removes a node from the table (backward-shift deletion keeps probe chains intact) */
static inline void st_remove_slot(st_tap *t, uint32_t i) {
    uint32_t m = t->cap - 1;
    st_node *n = &t->nodes[i];
    if (n->id < t->byid_cap) t->byid[n->id] = 0;
    free(n->kids); free(n->anims); memset(n, 0, sizeof *n); t->count--;
    for (uint32_t j = (i + 1) & m; t->nodes[j].ident; j = (j + 1) & m) {
        st_node *q = &t->nodes[j];
        uint32_t home = (uint32_t)st_mix(q->ctx, q->ident) & m;
        int move = (j > i) ? (home <= i || home > j) : (home <= i && home > j);
        if (move) {
            t->nodes[i] = *q; if (q->id < t->byid_cap) t->byid[q->id] = i + 1;
            memset(q, 0, sizeof *q); i = j;
        }
    }
}
static inline uint32_t st_insert(st_tap *t, uint32_t ctx, uint64_t ident) {   /* slot + 1, or 0 when full */
    if ((t->count + 1) * 4 > t->cap * 3 && st_grow(t)) return 0;
    if (t->count >= ST_MAX_NODES) return 0;
    uint32_t m = t->cap - 1, i = (uint32_t)st_mix(ctx, ident) & m;
    while (t->nodes[i].ident) i = (i + 1) & m;
    st_node *n = &t->nodes[i];
    memset(n, 0, sizeof *n);
    if (t->next_id > ST_MAX_ID) { memset(n, 0, sizeof *n); return 0; }   /* the commit is refused; the next one is a SNAPSHOT */
    n->ident = ident; n->ctx = ctx; n->id = t->next_id++;
    if (n->id >= t->byid_cap) {
        uint64_t nc = t->byid_cap; while (nc <= n->id) nc *= 2;
        if (nc > (uint64_t)ST_MAX_ID + 1) nc = (uint64_t)ST_MAX_ID + 1;
        uint32_t *q = (uint32_t *)realloc(t->byid, nc * sizeof(uint32_t));
        if (!q) { memset(n, 0, sizeof *n); return 0; }
        memset(q + t->byid_cap, 0, (nc - t->byid_cap) * sizeof(uint32_t)); t->byid = q; t->byid_cap = nc;
    }
    t->byid[n->id] = i + 1; t->count++;
    return i + 1;
}
static int st_grow(st_tap *t) {
    uint32_t oc = t->cap, nc = oc * 2;
    st_node *old = t->nodes, *nw = (st_node *)calloc(nc, sizeof(st_node));
    if (!nw) return -1;
    t->nodes = nw; t->cap = nc;
    for (uint32_t i = 0; i < oc; i++) if (old[i].ident) {
        uint32_t m = nc - 1, j = (uint32_t)st_mix(old[i].ctx, old[i].ident) & m;
        while (nw[j].ident) j = (j + 1) & m;
        nw[j] = old[i]; t->byid[old[i].id] = j + 1;
    }
    free(old); return 0;
}

/* ---------- ops ---------- */
static inline void st_op_begin(st_tap *t, unsigned op) { st_u8(&t->ops, op); t->nops++; }
static inline st_ctxrec *st_ctx_find(st_tap *t, uint32_t ctx) {
    for (unsigned i = 0; i < t->nctx; i++) if (t->ctxs[i].ctx == ctx) return &t->ctxs[i];
    return NULL;
}
static inline void st_commit_begin(st_tap *t, double media) {
    t->ops.n = 0; t->ops.bad = 0; t->nops = 0; t->pre.n = 0; t->pre.bad = 0; t->ndrops = 0; t->open = 1; t->media = media; t->gen++;
    if (t->next_id > ST_MAX_ID / 2) t->snapshot = 1;   /* long churn between snapshots: restart the ids */
    if (t->snapshot) {   /* a SNAPSHOT re-declares everything: every node and context is new to the viewer */
        st_tap_reset(t);
    }
    /* latched: a flag raised during the walk (a ring write failed) asks for the next commit, never relabels this one */
    t->snap_cur = t->snapshot; t->snapshot = 0;
}
/* a node that may be an orphan at the end of the commit */
static inline void st_queue_drop(st_tap *t, uint32_t id) {
    if (t->ndrops == t->drops_cap) { uint32_t nc = t->drops_cap ? t->drops_cap * 2 : 256;
        uint32_t *q = (uint32_t *)realloc(t->drops, nc * sizeof(uint32_t)); if (!q) return; t->drops = q; t->drops_cap = nc; }
    t->drops[t->ndrops++] = id;
}
/* `holder` lets go of node `id` (a child, or its mask): an orphan unless something else holds it by the end of the commit */
static inline void st_let_go(st_tap *t, uint32_t id, uint32_t holder) {
    st_node *c = st_byid(t, id);
    if (c && c->parent == holder) { c->parent = 0; c->pending_drop = 1; st_queue_drop(t, id); }
}
/* the reader's description of one layer. sig: a cheap signature of everything the reader would ship for it (0: unknown,
 * always re-encode). Returns 1 when the reader must describe the node's groups (new, changed), 0 when it may skip straight
 * to st_kids/st_node_end because nothing it ships changed. *id gets the node id. */
static inline int st_node_begin(st_tap *t, uint32_t ctx, uint64_t ident, unsigned kind, uint64_t sig, uint32_t *id) {
    uint32_t s = st_find(t, ctx, ident);
    int fresh = 0;
    if (s && t->nodes[s - 1].kind != kind) {   /* a kind change is a new node: drop the old one */
        st_node *o = &t->nodes[s - 1];
        /* what it held stays only where this commit lists it: the address may be another layer's by now */
        for (uint32_t i = 0; i < o->nkids; i++) st_let_go(t, o->kids[i], o->id);
        st_let_go(t, o->mask, o->id);
        st_op_begin(t, ST_OP_DROP); st_vu(&t->ops, o->id);
        st_remove_slot(t, s - 1); s = 0;
    }
    if (!s) {
        s = st_insert(t, ctx, ident);
        if (!s) { t->refused++; t->cur = 0; *id = 0; return 0; }
        st_node *n = &t->nodes[s - 1]; n->kind = (uint8_t)kind;
        st_op_begin(t, ST_OP_NODE); st_vu(&t->ops, n->id); st_u8(&t->ops, kind); st_vu(&t->ops, ctx);
        fresh = 1;
    }
    st_node *n = &t->nodes[s - 1];
    n->seen = t->gen; n->pending_drop = 0;
    t->cur = s; t->cur_new = fresh; t->gset = 0; t->nak = 0; t->abuf.n = 0; t->abuf.bad = 0;
    t->cur_skip = !fresh && sig && n->sig == sig;
    n->sig = sig;
    *id = n->id;
    return !t->cur_skip;
}
/* the scratch buffer for group `bit` of the current node; the reader fills it with the group's exact bytes */
static inline st_buf *st_group(st_tap *t, unsigned bit) {
    if (bit >= ST_GROUPS) bit = ST_G_UNSUPPORTED;
    t->gset |= 1ull << bit; t->gbuf[bit].n = 0; t->gbuf[bit].bad = 0;
    return &t->gbuf[bit];
}
/* the full child list of the current node (node ids from st_node_begin, back to front) */
static inline void st_kids(st_tap *t, const uint32_t *ids, uint32_t n) {
    if (!t->cur) return;
    if (n > ST_MAX_KIDS) n = ST_MAX_KIDS;
    st_node *me = &t->nodes[t->cur - 1];
    uint64_t h = st_fnv(ST_FNV0, ids, n * sizeof(uint32_t));
    if (me->has_kids && h == me->kids_hash && n == me->nkids && (!n || !memcmp(ids, me->kids, n * sizeof(uint32_t)))) return;
    /* children no longer listed may be orphans: decided at the end of the commit (a stamp per call keeps this O(n)) */
    uint32_t stamp = ++t->kstamp;
    for (uint32_t k = 0; k < n; k++) { st_node *c = st_byid(t, ids[k]); if (c) c->kmark = stamp; }
    for (uint32_t i = 0; i < me->nkids; i++) {
        st_node *c = st_byid(t, me->kids[i]);
        if (c && c->kmark != stamp && c->id != me->mask) st_let_go(t, c->id, me->id);   /* a child may have become the mask */
    }
    uint32_t *k = n ? (uint32_t *)realloc(me->kids, n * sizeof(uint32_t)) : NULL;
    if (n && !k) return;
    if (!n) { free(me->kids); }
    me->kids = k; me->nkids = n; me->kids_hash = h; me->has_kids = 1;
    for (uint32_t i = 0; i < n; i++) { st_node *c = st_byid(t, ids[i]); if (c) { c->parent = me->id; c->pending_drop = 0; } memcpy(&k[i], &ids[i], 4); }
    st_op_begin(t, ST_OP_KIDS); st_vu(&t->ops, me->id); st_vu(&t->ops, n);
    for (uint32_t i = 0; i < n; i++) st_vu(&t->ops, ids[i]);
}
/* marks a node as held by `holder` (a mask, or a portal's source): it is not dropped while held */
static inline void st_hold(st_tap *t, uint32_t id, uint32_t holder) {
    st_node *c = st_byid(t, id); if (c && !c->parent) { c->parent = holder; c->pending_drop = 0; }
}
/* one animation of the current node: key (CA's animation key), body = FLS1's `anim` bytes */
static inline st_buf *st_anim(st_tap *t, const char *key, size_t keylen) {
    if (t->nak >= ST_MAX_ANIMS) return NULL;
    if (keylen > 95) keylen = 95;
    unsigned i = t->nak++;
    memcpy(t->akeys[i], key, keylen); t->akeylen[i] = (uint8_t)keylen; t->asrc[i] = 0;
    t->akey[i] = st_fnv(ST_FNV0, key, keylen) | 1;
    t->aoff[i] = (uint32_t)t->abuf.n;
    return &t->abuf;
}
static inline void st_anim_done(st_tap *t) {   /* closes the animation st_anim opened */
    if (!t->nak) return;
    unsigned i = t->nak - 1;
    t->alen[i] = (uint32_t)(t->abuf.n - t->aoff[i]);
    t->aval[i] = st_fnv(ST_FNV0, t->abuf.p + t->aoff[i], t->alen[i]) | 1;
}
/* the default bytes of a group (FLS1 5.2); 0 for kind payloads that have no default (shape, gradient, tile, replicator,
 * backdrop, portal, sdf): those are described on every walk of a node of that kind */
static inline int st_default_group(unsigned bit, st_buf *b) {
    static const double ident[16] = {1,0,0,0, 0,1,0,0, 0,0,1,0, 0,0,0,1};
    b->n = 0; b->bad = 0;
    switch (bit) {
    case ST_G_BOUNDS: st_rect(b, 0, 0, 0, 0); return 1;
    case ST_G_POSITION: st_f32(b, 0); st_f32(b, 0); return 1;
    case ST_G_ANCHOR: st_f32(b, 0.5); st_f32(b, 0.5); return 1;
    case ST_G_Z: st_f32(b, 0); return 1;
    case ST_G_TRANSFORM: case ST_G_SUBLAYER_TRANSFORM: st_mat(b, ident); return 1;
    case ST_G_OPACITY: st_f32(b, 1); return 1;
    case ST_G_FLAGS: st_vu(b, 4 + 16); return 1;
    case ST_G_CORNERS: st_u8(b, 0); st_f32(b, 0); st_u8(b, 15); st_u8(b, 0); return 1;
    case ST_G_BACKGROUND: st_color(b, 0, 0, 0, 0, 0); return 1;
    case ST_G_BORDER: st_f32(b, 0); st_color(b, 0, 0, 0, 0, 1); return 1;
    case ST_G_SHADOW: { uint8_t z[16] = {0}; st_color(b, 0, 0, 0, 0, 1); st_f32(b, 0); st_f32(b, 3); st_f32(b, 0); st_f32(b, -3); st_raw(b, z, 16); return 1; }
    case ST_G_MASK: case ST_G_HOST_CTX: st_vu(b, 0); return 1;
    case ST_G_CONTENTS: case ST_G_TINT: case ST_G_FILTERS: case ST_G_BACKGROUND_FILTERS: case ST_G_COMPOSITING_FILTER:
    case ST_G_UNSUPPORTED: case ST_G_WAITS: case ST_G_MESH: case ST_G_FILTERS2: st_u8(b, 0); return 1;
    case ST_G_TIMING: st_f64(b, 0); st_f32(b, 1); st_f64(b, 0); return 1;
    case ST_G_CONTENTS_TRANSFORM: for (int i = 0; i < 6; i++) st_f32(b, i == 0 || i == 3); return 1;
    case ST_G_NAME: st_vu(b, 0); return 1;
    default: return 0;
    }
}
/* the mask layer of the current node (0: none). The mask node is held by this node and dropped with it.
 * Called before st_kids, which takes a mask that became a child. */
static inline void st_mask(st_tap *t, uint32_t mask) {
    if (!t->cur) return;
    st_node *me = &t->nodes[t->cur - 1];
    if (me->mask != mask) st_let_go(t, me->mask, me->id);
    me->mask = mask;
    st_node *m = st_byid(t, mask); if (m) { m->parent = me->id; m->pending_drop = 0; }
}
/* the hash a group's bytes are remembered by (st_node.group) */
static inline uint64_t st_group_hash(unsigned bit, const void *p, size_t n) { return st_fnv(ST_FNV0 ^ bit, p, n) | 1; }
/* PROPS for those groups of t->gset whose bytes changed. A group described with its default bytes counts as the default
 * (hash 0): sent only when it was not before. Also for a node whose turn in the walk is over (t->cur 0): the message takes
 * operations until st_commit_end, and the last word about a group counts */
static inline void st_send_groups(st_tap *t, st_node *n) {
    uint64_t mask = 0, h[ST_GROUPS];
    for (unsigned b = 0; b < ST_GROUPS; b++) {
        h[b] = 0;
        if (!(t->gset >> b & 1)) continue;
        if (!(t->dflt_ok >> b & 1)) { st_default_group(b, &t->dflt[b]); t->dflt_ok |= 1ull << b; }
        int dflt = t->dflt[b].n && t->dflt[b].n == t->gbuf[b].n && !memcmp(t->dflt[b].p, t->gbuf[b].p, t->gbuf[b].n);
        h[b] = dflt ? 0 : st_group_hash(b, t->gbuf[b].p, t->gbuf[b].n);
        if (h[b] != n->group[b]) mask |= 1ull << b;
    }
    if (mask) {
        st_op_begin(t, ST_OP_PROPS); st_vu(&t->ops, n->id); st_vu(&t->ops, mask);
        for (unsigned b = 0; b < ST_GROUPS; b++) if (mask >> b & 1) st_raw(&t->ops, t->gbuf[b].p, t->gbuf[b].n);
    }
    for (unsigned b = 0; b < ST_GROUPS; b++) if (t->gset >> b & 1) n->group[b] = h[b];
}
/* ends the current node: PROPS for every group whose bytes changed (a group described as its default value is sent only
 * when it was sent before), ANIM/UNANIM for changed animations. described_anims: the reader described the node's animations
 * (0 keeps them as they were, for a skipped node). */
static inline void st_node_end(st_tap *t, int described_anims) {
    if (!t->cur) return;
    st_node *n = &t->nodes[t->cur - 1];
    if (!t->cur_skip) {
        /* a group not described is at its default: when it was sent before, its default bytes are sent now */
        for (unsigned b = 0; b < ST_GROUPS; b++)
            if (!(t->gset >> b & 1) && n->group[b] && st_default_group(b, &t->gbuf[b])) t->gset |= 1ull << b;
        st_send_groups(t, n);
    }
    if (described_anims) {
        for (unsigned i = 0; i < n->nanim; i++) {   /* removed keys */
            int still = 0; for (unsigned k = 0; k < t->nak && !still; k++) still = t->akey[k] == n->anims[i].key;
            if (!still) { st_op_begin(t, ST_OP_UNANIM); st_vu(&t->ops, n->id); st_str(&t->ops, n->anims[i].txt, n->anims[i].len); }
        }
        for (unsigned k = 0; k < t->nak; k++) {
            int same = 0; for (unsigned i = 0; i < n->nanim && !same; i++) same = n->anims[i].key == t->akey[k] && n->anims[i].val == t->aval[k];
            if (!same) { st_op_begin(t, ST_OP_ANIM); st_vu(&t->ops, n->id); st_str(&t->ops, t->akeys[k], t->akeylen[k]);
                         st_raw(&t->ops, t->abuf.p + t->aoff[k], t->alen[k]); }
        }
        if (t->nak && !n->anims) n->anims = (struct st_animrec *)calloc(ST_MAX_ANIMS, sizeof(struct st_animrec));
        n->nanim = n->anims ? t->nak : 0;
        for (unsigned k = 0; k < n->nanim; k++) { n->anims[k].key = t->akey[k]; n->anims[k].val = t->aval[k]; n->anims[k].src = t->asrc[k];
            memcpy(n->anims[k].txt, t->akeys[k], t->akeylen[k]); n->anims[k].len = t->akeylen[k]; }
    }
    t->cur = 0;
}
/* a context and its root node (0: the context has no root now) */
static inline void st_ctx_root(st_tap *t, uint32_t ctx, uint32_t root) {
    st_ctxrec *c = st_ctx_find(t, ctx);
    if (!c) {
        if (t->nctx >= ST_MAX_CTX) return;
        c = &t->ctxs[t->nctx++]; c->ctx = ctx; c->root = (uint32_t)-1;
    }
    c->gen = t->gen;
    if (c->root != root) {
        st_node *old = st_byid(t, c->root == (uint32_t)-1 ? 0 : c->root);
        if (old && old->parent == ST_ROOT) { old->parent = 0; old->pending_drop = 1; st_queue_drop(t, old->id); }
        c->root = root;
        st_node *r = st_byid(t, root); if (r) { r->parent = ST_ROOT; r->pending_drop = 0; }
        st_op_begin(t, ST_OP_CTX); st_vu(&t->ops, ctx); st_vu(&t->ops, root);
    }
}
/* drops a node and every node under it that nothing else holds */
static inline void st_drop_tree(st_tap *t, uint32_t id, unsigned depth) {
    st_node *n = st_byid(t, id);
    if (!n || depth > 4096) return;
    uint32_t nk = n->nkids, *kids = n->kids, mask = n->mask; n->kids = NULL; n->nkids = 0;
    uint32_t me = n->id;
    st_op_begin(t, ST_OP_DROP); st_vu(&t->ops, me);
    st_remove_slot(t, t->byid[me] - 1);
    for (uint32_t i = 0; i < nk; i++) { st_node *c = st_byid(t, kids[i]); if (c && c->parent == me) st_drop_tree(t, c->id, depth + 1); }
    free(kids);
    st_node *m = st_byid(t, mask); if (m && m->parent == me) st_drop_tree(t, mask, depth + 1);
}
/* a context gone from the scene: its nodes and the context itself */
static inline void st_ctx_drop(st_tap *t, uint32_t ctx) {
    for (unsigned i = 0; i < t->nctx; i++) if (t->ctxs[i].ctx == ctx) {
        for (uint32_t s = 0; s < t->cap; s++) if (t->nodes[s].ident && t->nodes[s].ctx == ctx) {
            st_node *n = &t->nodes[s]; free(n->kids); free(n->anims); n->kids = NULL; n->anims = NULL; n->nkids = 0;
            if (n->id < t->byid_cap) t->byid[n->id] = 0;
        }
        /* rebuild the table without the context's nodes */
        uint32_t oc = t->cap; st_node *old = t->nodes; st_node *nw = (st_node *)calloc(oc, sizeof(st_node));
        if (!nw) return;
        t->nodes = nw; t->count = 0;
        for (uint32_t s = 0; s < oc; s++) if (old[s].ident && old[s].ctx != ctx) {
            uint32_t m = oc - 1, j = (uint32_t)st_mix(old[s].ctx, old[s].ident) & m;
            while (nw[j].ident) j = (j + 1) & m;
            nw[j] = old[s]; t->byid[old[s].id] = j + 1; t->count++;
        }
        free(old);
        st_op_begin(t, ST_OP_CTXDROP); st_vu(&t->ops, ctx);
        t->ctxs[i] = t->ctxs[--t->nctx];
        return;
    }
}
/* ends the commit: drops orphans; *out gets the SNAPSHOT/COMMIT message (framed) when there is anything to send.
 * Returns 1 with a message, 0 with nothing to send, -1 when the commit broke a cap (the caller then forces a SNAPSHOT). */
static inline int st_commit_end(st_tap *t, uint32_t display_ctx, st_buf *out) {
    for (uint32_t i = 0; i < t->ndrops; i++) {
        st_node *n = st_byid(t, t->drops[i]);
        if (n && n->pending_drop && !n->parent) st_drop_tree(t, n->id, 0);
    }
    t->ndrops = 0; t->open = 0;
    if (t->ops.bad || t->pre.bad || t->nops > ST_MAX_OPS) { t->refused++; t->snapshot = 1; return -1; }
    int snap = t->snap_cur;
    if (!snap && !t->nops) return 0;
    out->n = 0; out->bad = 0;
    st_buf body = {0};
    st_u32(&body, ++t->seq); st_f64(&body, t->media);
    if (snap) st_vu(&body, display_ctx);
    st_vu(&body, t->nops); st_raw(&body, t->pre.p, t->pre.n); st_raw(&body, t->ops.p, t->ops.n);
    int ok = !body.bad && body.n + 1 <= ST_MAX_MSG;
    if (ok) {
        uint32_t len = (uint32_t)body.n + 1;
        uint8_t be[4] = {(uint8_t)(len >> 24), (uint8_t)(len >> 16), (uint8_t)(len >> 8), (uint8_t)len};
        st_raw(out, be, 4); st_u8(out, snap ? ST_SNAPSHOT : ST_COMMIT); st_raw(out, body.p, body.n);
    }
    free(body.p);
    if (!ok || out->bad) { t->refused++; t->snapshot = 1; return -1; }
    t->snap_cur = 0; t->commits++; t->emitted_ops += t->nops; t->bytes += out->n;
    return 1;
}
/* the end of one tick: a refused commit (rc < 0) or a ring write that failed during it (a full /frames) is a strike, so
 * the walk rests ST_BACKOFF_NS instead of re-walking and re-hashing every tick. Returns 0 fine, 1 resting, -1 off for good. */
static inline int st_tick_end(st_tap *t, int rc, int write_failed, uint64_t now) {
    if (rc >= 0 && !write_failed) {   /* strikes fade after ten clean back-off spans */
        if (t->strikes && now >= t->hold_until + 10 * (uint64_t)ST_BACKOFF_NS) t->strikes = 0;
        return 0;
    }
    return st_refused(t, now) ? -1 : 1;
}
/* frames one message: out = u32 BE length + tag + payload */
static inline void st_frame(st_buf *out, unsigned tag, const st_buf *payload) {
    out->n = 0; out->bad = 0;
    uint32_t len = (uint32_t)payload->n + 1;
    uint8_t be[4] = {(uint8_t)(len >> 24), (uint8_t)(len >> 16), (uint8_t)(len >> 8), (uint8_t)len};
    st_raw(out, be, 4); st_u8(out, tag); st_raw(out, payload->p, payload->n);
}

/* ---------- ring writer ---------- */
#define ST_RING_MAGIC 0x52534c46u   /* 'FLSR' */
#define ST_RING_HEAD 4096u
typedef struct { int fd, tick; uint64_t epoch, head, cap; } st_ring;
static inline uint64_t st_ring_check(uint64_t epoch, uint64_t head, uint64_t cap) {
    uint64_t h = 0xcbf29ce484222325ull, w[4] = {ST_RING_MAGIC | (1ull << 32), epoch, head, cap};
    for (int i = 0; i < 4; i++) { h ^= w[i]; h *= 0x9e3779b97f4a7c15ull; h ^= h >> 29; }
    return h;
}
static inline int st_ring_header(st_ring *r) {
    uint64_t w[5] = {ST_RING_MAGIC | (1ull << 32), r->epoch, r->head, r->cap, st_ring_check(r->epoch, r->head, r->cap)};
    uint8_t b[40]; for (int i = 0; i < 5; i++) for (int k = 0; k < 8; k++) b[8 * i + k] = (uint8_t)(w[i] >> 8 * k);
    return pwrite(r->fd, b, sizeof b, 0) == (ssize_t)sizeof b ? 0 : -1;
}
/* the word after the header: how far the tap writes now, in 48 bits, under a mark of the ring (st_ring_mark). It moves before the
 * bytes of a record do, the head after them. So a reader that has copied a record and then finds this more than the ring ahead of
 * it knows that its bytes may be of two records. A word without this ring's mark is not this ring's: the tap that made the ring
 * is one that knows neither this word nor its readers' places. */
#define ST_RING_REACH 40
static inline uint64_t st_ring_mark(uint64_t epoch) {
    uint64_t h = 0xcbf29ce484222325ull ^ epoch; h *= 0x9e3779b97f4a7c15ull; h ^= h >> 29; return h >> 48 | 1;
}
static inline int st_ring_reach(const st_ring *r, uint64_t to) {
    uint64_t v = st_ring_mark(r->epoch) << 48 | (to & 0xffffffffffffull);
    uint8_t b[8]; for (int k = 0; k < 8; k++) b[k] = (uint8_t)(v >> 8 * k);
    ssize_t w = pwrite(r->fd, b, sizeof b, ST_RING_REACH);
    __atomic_thread_fence(__ATOMIC_SEQ_CST);   /* nobody sees the record's bytes before this */
    return w == (ssize_t)sizeof b ? 0 : -1;
}
/* opens (creates) the ring file: regular file only, never a link or FIFO, never mapped (a guest truncate cannot fault us) */
/* a file of ours to write: regular, one link, our uid (a planted hard link or another user's file is refused) */
static inline int st_open_own(const char *path, int flags) {
    int fd = open(path, flags | O_CREAT | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK | O_NOCTTY, 0644);
    if (fd < 0) return -1;
    struct stat st;
    if (fstat(fd, &st) || !S_ISREG(st.st_mode) || st.st_nlink != 1 || st.st_uid != geteuid()) { close(fd); return -1; }
    return fd;
}
static inline void st_ring_close(st_ring *r) {
    if (r->fd >= 0) close(r->fd);
    if (r->tick >= 0) close(r->tick);
    r->fd = r->tick = -1;
}
static inline int st_ring_open(st_ring *r, const char *path, const char *tick, uint64_t cap, uint64_t epoch) {
    r->fd = st_open_own(path, O_RDWR);
    r->tick = -1;
    if (r->fd < 0 || ftruncate(r->fd, (off_t)(ST_RING_HEAD + cap))) { st_ring_close(r); return -1; }
    r->cap = cap; r->head = 0; r->epoch = epoch;
    if (tick && (r->tick = st_open_own(tick, O_WRONLY)) < 0) { st_ring_close(r); return -1; }
    if (st_ring_reach(r, 0) || st_ring_header(r)) { st_ring_close(r); return -1; }
    return 0;
}
/* the lease ended: the ring goes back to its header (its pages leave the device's tmpfs) and the fds close */
static inline void st_ring_end(st_ring *r) {
    if (r->fd >= 0) { r->head = 0; r->cap = 0; if (ftruncate(r->fd, ST_RING_HEAD)) { /* best effort */ } st_ring_header(r); }
    st_ring_close(r);
}
/* what a record of n bytes takes from the ring now: the end that it does not fit into, its length and itself */
static inline uint64_t st_ring_cost(const st_ring *r, size_t n) {
    uint64_t off = r->head % r->cap;
    return (off + 4 + n > r->cap ? r->cap - off : 0) + 4 + n;
}
/* appends one framed message as a record; publishes the new head */
static inline int st_ring_put(st_ring *r, const uint8_t *msg, size_t n) {
    if (r->fd < 0 || n + 8 > r->cap) return -1;
    if (st_ring_reach(r, r->head + st_ring_cost(r, n))) return -1;
    uint64_t off = r->head % r->cap;
    if (off + 4 + n > r->cap) {   /* wrap marker, then start over at 0 */
        uint8_t z[4] = {0};
        if (off + 4 <= r->cap && pwrite(r->fd, z, 4, (off_t)(ST_RING_HEAD + off)) != 4) return -1;
        r->head += r->cap - off; off = 0;
    }
    uint8_t len[4] = {(uint8_t)n, (uint8_t)(n >> 8), (uint8_t)(n >> 16), (uint8_t)(n >> 24)};
    if (pwrite(r->fd, len, 4, (off_t)(ST_RING_HEAD + off)) != 4) return -1;
    size_t done = 0;
    while (done < n) { ssize_t w = pwrite(r->fd, msg + done, n - done, (off_t)(ST_RING_HEAD + off + 4 + done)); if (w <= 0) return -1; done += (size_t)w; }
    r->head += 4 + n;
    if (st_ring_header(r)) return -1;
    if (r->tick >= 0 && pwrite(r->tick, &r->head, sizeof r->head, 0) < 0) { /* only a wake hint */ }
    return 0;
}

/* whether a picture of n bytes may go into the ring while its slowest reader has `unread` bytes to go: this one and the older
 * pictures that still wait (keep) make no more than an eighth of the ring unread, 4 of 32 MiB. A reader that keeps up takes less
 * in a tick, so it never runs dry, and what a commit says never waits behind more than that. A larger picture never fits so: it
 * goes alone, when nothing older waits and that reader has at most 1/32 left. As every younger one then leaves it that room (keep),
 * its turn comes. A picture is at most 15/32 of the ring (ST_MAX_MSG of 32 MiB) and takes at most twice itself (the end it leaves
 * unused when it does not fit there), so neither way overruns the reader. */
static inline int st_ring_room(const st_ring *r, uint64_t unread, size_t n, size_t keep) {
    return unread + n + keep <= r->cap / 8 || (!keep && unread <= r->cap / 32);
}

/* ---------- demand page ---------- */
#define ST_DEMAND_MAGIC 0x44534c46u   /* 'FLSD' */
#define ST_LEASE_NS 2000000000ull
#define ST_RECHECK_NS 250000000ull
enum { ST_PLACES = 8, ST_PLACE_AT = 64, ST_PLACE_SIZE = 64, ST_DEMAND_READ = ST_PLACE_AT + ST_PLACES * ST_PLACE_SIZE };
#define ST_PLACE_NS 250000000ull
#define ST_STOOD 120
typedef struct { uint64_t reader, epoch, pos; unsigned stood; int form; uint64_t beat, said; } st_place;   /* stood: marks since pos moved with something left to read; said: when its beat last moved */
typedef struct { int fd; dev_t dev; ino_t ino; uint64_t next_check, want, beat, beat_ns; int have, active, why, why_told;
                 st_place place[ST_PLACES]; int behind; uint64_t slowest;   /* behind: a reader counts, at slowest (st_demand_slowest) */
                 uint64_t ring, old, mark, aged, tick_ns; } st_demand;   /* the ring's head ST_PLACE_NS ago or longer (old), and `aged` ns ago (mark) */
static inline uint64_t st_words_check(const uint64_t *w, int n) {
    uint64_t h = 0xcbf29ce484222325ull;
    for (int i = 0; i < n; i++) { h ^= w[i]; h *= 0x9e3779b97f4a7c15ull; h ^= h >> 29; }
    return h;
}
static inline uint64_t st_demand_check(uint64_t w0, uint64_t want, uint64_t beat) {
    uint64_t w[3] = {w0, want, beat}; return st_words_check(w, 3);
}
/* the readers' places as the page has them now. One that is being written (its check does not hold) keeps what it said before */
static inline void st_demand_places(st_demand *d, const uint8_t *b, size_t n, uint64_t now) {
    for (int i = 0; i < ST_PLACES; i++) {
        st_place *p = &d->place[i]; uint64_t w[6] = {0};
        size_t at = ST_PLACE_AT + (size_t)i * ST_PLACE_SIZE;
        if (at + sizeof w <= n) for (int j = 0; j < 6; j++) for (int k = 0; k < 8; k++) w[j] |= (uint64_t)b[at + 8 * j + k] << 8 * k;
        if (!w[0]) { memset(p, 0, sizeof *p); continue; }
        if (w[4] != st_words_check(w, 4)) continue;
        uint64_t f[2] = {w[0], 2};
        if (p->reader != w[0] || p->epoch != w[1] || p->pos != w[2]) *p = (st_place){w[0], w[1], w[2], 0, 1, p->beat, p->reader == w[0] ? p->said : 0};
        p->form = w[5] == st_words_check(f, 2) ? 2 : 1;
        if (!p->said || p->beat != w[3]) { p->beat = w[3]; p->said = now; }
    }
}
/* the form of the feed every reader knows: 2 when each place says so, else 1 (no reader names a place, or one is of a host from
 * before form 2). A place whose beat stood still for a lease is of a reader that was killed: it says nothing. What form 2 says more is in FLS1 5.2: words that begin with a plus, and the groups 29 to 31 */
static inline int st_demand_form(const st_demand *d, uint64_t now) {
    int n = 0;
    for (int i = 0; i < ST_PLACES; i++) if (d->place[i].reader && now - d->place[i].said < ST_LEASE_NS) { n++; if (d->place[i].form != 2) return 1; }
    return n ? 2 : 1;
}
/* finds the reader of ring r that pictures wait for (d->behind, d->slowest), once per tick before anything is written. A place
 * counts when it is of this ring and not further back than the ring holds or ahead of its head (nobody read what is not
 * written). It is late when what it reads next was written ST_PLACE_NS ago or longer: a slow one, or one that hangs; not one
 * that has read everything, however long the screen stood still, and not one that has a lot to read at once. Pictures wait for
 * the slowest that is not late, so a slow reader never sets a quick one's pace. When all are late they wait for the one furthest
 * ahead: a slow reader alone gets everything at its own pace. One that has not moved for ST_STOOD marks (30 s, more than a slow
 * line needs for a full-screen picture) hangs, and holds up nothing: it is late long before, so a quick one never waits for it. The head is noted (d->mark) once per ST_PLACE_NS, so a reader is late after one to two:
 * at under 8 to 16 MB a second. The relay's reads 150 of flat pictures and about 50 of photographs (it makes a PNG of each).
 * One tick ages the mark by a quarter of that at most: after a moment in which the whole machine stood still, nobody is late. */
static inline void st_demand_slowest(st_demand *d, const st_ring *r, uint64_t now) {
    uint64_t since = now - d->tick_ns; d->tick_ns = now; d->aged += since < ST_PLACE_NS / 4 ? since : ST_PLACE_NS / 4;
    if (d->ring != r->epoch) { d->ring = r->epoch; d->old = 0; d->mark = r->head; d->aged = 0; }
    if (d->aged >= ST_PLACE_NS) {
        d->old = d->mark; d->mark = r->head; d->aged = 0;
        for (int i = 0; i < ST_PLACES; i++) d->place[i].stood = d->place[i].pos < r->head ? d->place[i].stood + 1 : 0;
    }
    int late = 0; d->behind = 0;
    for (int i = 0; i < ST_PLACES; i++) {
        const st_place *p = &d->place[i];
        if (!p->reader || p->epoch != r->epoch || p->pos > r->head || r->head - p->pos > r->cap) continue;
        if (p->stood >= ST_STOOD) continue;
        int l = p->pos < d->old;
        if (!d->behind || (l == late ? (l ? p->pos > d->slowest : p->pos < d->slowest) : late)) { d->behind = 1; d->slowest = p->pos; late = l; }
    }
}
/* whether a picture may be written now (st_ring_room); always when no reader says how far it is */
static inline int st_demand_room(const st_demand *d, const st_ring *r, size_t n, size_t keep) {
    return !d->behind || st_ring_room(r, r->head - d->slowest, n, keep);
}
/* the page as the host makes it (scenetap's EditPage: 0644, one link): a regular file of ours that only its owner can write.
 * Host and guest run as the same account, so this keeps out other accounts, not the guest: see the header comment. */
/* why a page is refused, 0 when it is fine: 1 not a regular file, 2 under 32 bytes, 4 more than one link, 8 another owner,
 * 16 group- or other-writable */
static inline int st_demand_why(const struct stat *s) {
    return (S_ISREG(s->st_mode) ? 0 : 1) | (s->st_size >= 32 ? 0 : 2) | (s->st_nlink == 1 ? 0 : 4) |
           (s->st_uid == geteuid() ? 0 : 8) | (s->st_mode & 022 ? 16 : 0);
}
static inline int st_demand_ok(const struct stat *s) { return !st_demand_why(s); }
/* a refusal reason the host has not logged yet (0: none new). A page that is there but refused (another owner, group write)
 * would otherwise keep the tap off without a word. Once per distinct reason; a page that is fine again re-arms it. */
static inline int st_demand_refusal(st_demand *d) {
    if (d->why == d->why_told) return 0;
    d->why_told = d->why; return d->why;
}
/* polls the page (opened and re-checked like display.demand: regular file, no links, no FIFOs, pread only). Returns
 * 0 idle, 1 active, 2 active and a SNAPSHOT is wanted (the lease just started or want moved). */
static inline int st_demand_poll(st_demand *d, const char *path, uint64_t now) {
    if (now >= d->next_check) {
        d->next_check = now + ST_RECHECK_NS;
        struct stat ls; int there = !lstat(path, &ls), have = there && st_demand_ok(&ls);
        d->why = there ? st_demand_why(&ls) : 0;
        if (d->fd >= 0 && !(have && ls.st_dev == d->dev && ls.st_ino == d->ino)) { close(d->fd); d->fd = -1; }
        if (d->fd < 0 && have) {
            int fd = open(path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK | O_NOCTTY);
            struct stat st;
            int fs = fd >= 0 && !fstat(fd, &st);
            if (fs && st_demand_ok(&st)) { d->fd = fd; d->dev = st.st_dev; d->ino = st.st_ino; }
            else { if (fs) d->why = st_demand_why(&st); if (fd >= 0) close(fd); }
        }
    }
    int was = d->active;
    uint8_t b[ST_DEMAND_READ]; ssize_t got = d->fd >= 0 ? pread(d->fd, b, sizeof b, 0) : -1;
    st_demand_places(d, b, got > 0 ? (size_t)got : 0, now);
    if (got >= 32) {
        uint64_t w[4]; for (int i = 0; i < 4; i++) { w[i] = 0; for (int k = 0; k < 8; k++) w[i] |= (uint64_t)b[8 * i + k] << 8 * k; }
        if ((uint32_t)w[0] == ST_DEMAND_MAGIC && (uint32_t)(w[0] >> 32) == 1 && w[3] == st_demand_check(w[0], w[1], w[2])) {
            int snap = !d->have || w[1] != d->want;
            if (!d->have || w[2] != d->beat) { d->beat = w[2]; d->beat_ns = w[2] ? now : 0; }
            d->want = w[1]; d->have = 1;
            d->active = d->beat_ns && now - d->beat_ns < ST_LEASE_NS;
            return d->active ? ((snap || !was) ? 2 : 1) : 0;
        }
    }
    d->active = d->beat_ns && now - d->beat_ns < ST_LEASE_NS && d->have;
    if (d->fd < 0) d->active = 0;
    return d->active ? (was ? 1 : 2) : 0;
}

/* ---------- fixed messages ---------- */
static inline void st_msg_hello(st_buf *out, double w, double h, double scale, double media, uint64_t mono_ns, uint64_t features,
                                const char *device) {
    st_buf p = {0};
    st_u16(&p, 1); st_u16(&p, 1); st_f32(&p, w); st_f32(&p, h); st_f32(&p, scale); st_f64(&p, media); st_u64(&p, mono_ns);
    st_vu(&p, features); st_str(&p, device, device ? strlen(device) : 0);
    st_frame(out, ST_HELLO, &p); free(p.p);
}
/* CLOCK: rate is how fast media time runs against the host's clock (1 live, 1/N under --time-scale N, 0 while the clocks are held).
 * (1.1: appended vu orientation, 0 portrait left out; sent at once when it changes) */
static inline void st_msg_clock(st_buf *out, double media, uint64_t mono_ns, double rate, unsigned orientation) {
    st_buf p = {0}; st_f64(&p, media); st_u64(&p, mono_ns); st_f32(&p, rate);
    if (orientation) st_vu(&p, orientation & 3);
    st_frame(out, ST_CLOCK, &p); free(p.p);
}
/* The rate a CLOCK says. page: the device's time page (app-runner run.py TimePage, layout 2, little endian 64-bit words: seq, magic,
 * pend[2], slice, then two slots of five that begin with N; slot[seq & 1] is in force), NULL when the launch has none: then N is
 * launch_n (FROSTLINE_TIME_SCALE). held: a frame step's take runs, so media stands between its steps. */
static inline double st_clock_rate(const volatile void *page, double launch_n, int held) {
    if (held) return 0;
    double n = launch_n;
    if (page) {
        const volatile uint64_t *w = (const volatile uint64_t *)page;
        for (int i = 0; i < 4; i++) {   /* a switch writes the other slot, then seq: the same seq after the read is a whole slot */
            uint64_t seq = __atomic_load_n(&w[0], __ATOMIC_ACQUIRE), v = __atomic_load_n(&w[5 + 5 * (seq & 1)], __ATOMIC_ACQUIRE);
            if (__atomic_load_n(&w[0], __ATOMIC_ACQUIRE) == seq) { n = (double)v; break; }
        }
    }
    return n >= 1 && n <= 1000 ? 1 / n : 1;
}
/* A CLOCK is due: a second after the last, at once when the rate is another one, and in a held clock with every step that moved media
 * (an animation the app started moves with media alone: no commit says so). */
static inline int st_clock_due(double rate, double sent, double media, double sent_media, uint64_t now, uint64_t sent_ns) {
    return !sent_ns || rate != sent || (rate == 0 && media != sent_media) || now - sent_ns >= 1000000000ull;
}
static inline void st_msg_bye(st_buf *out, const char *why) {
    st_buf p = {0}; st_str(&p, why, strlen(why)); st_frame(out, ST_BYE, &p); free(p.p);
}
/* RAWIMAGE: hash, u8 format, vu w, vu h, w*h*bpp canonical pixels */
static inline int st_msg_rawimage(st_buf *out, const uint8_t hash[16], unsigned format, uint32_t w, uint32_t h, const uint8_t *px) {
    size_t n = (size_t)w * h * st_format_bpp(format);
    if (!n || w > ST_MAX_IMAGE_SIDE || h > ST_MAX_IMAGE_SIDE || n + 64 > ST_MAX_MSG) return -1;
    out->n = 0; out->bad = 0;
    st_buf hd = {0}; st_raw(&hd, hash, 16); st_u8(&hd, format); st_vu(&hd, w); st_vu(&hd, h);
    uint32_t len = (uint32_t)(hd.n + n + 1);
    uint8_t be[4] = {(uint8_t)(len >> 24), (uint8_t)(len >> 16), (uint8_t)(len >> 8), (uint8_t)len};
    st_raw(out, be, 4); st_u8(out, ST_RAWIMAGE); st_raw(out, hd.p, hd.n); st_raw(out, px, n);
    free(hd.p);
    return out->bad ? -1 : 0;
}
#endif
