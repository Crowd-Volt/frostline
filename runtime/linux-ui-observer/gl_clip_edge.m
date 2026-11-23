#import <CommonCrypto/CommonDigest.h>
#import <libkern/OSCacheControl.h>
#import <mach-o/dyld.h>
#import <mach-o/loader.h>
#import <math.h>
#import <fcntl.h>
#import <pthread.h>
#import <stdatomic.h>
#import <stdint.h>
#import <stdio.h>
#import <stdlib.h>
#import <string.h>
#import <sys/mman.h>
#import <unistd.h>

/*
 * lab 3 v67 (L3-0365): clipped OpenGL ES polygons are no longer dropped when the clipper's edge vertex rounds one ulp
 * past the drawable.
 *
 * Without a Metal device, GLES apps draw on the simulator's "Apple Software Renderer" (GLEngine + GLRendererFloat).
 * GLEngine's _gleClipPoly clips each polygon against the six planes; the interpolated vertex on a plane is snapped to
 * exactly +-w (gleLLVMVecInterpolateClip) and its window coordinate is then computed as clip * (1/w) * scale + offset.
 * (1/w) * w rounds above 1 for about half of all w values, so the vertex lands a few ulps OUTSIDE the drawable, e.g.
 * y = 402.00003 on a 402-pixel drawable (MEASURED lab 3 v67 hook dump). GLRendererFloat's gldLLVMVecPolyRender (native
 * and every CVMS-built variant) begins by rejecting the WHOLE triangle when any vertex lies outside the drawable rect
 * (fcmp ult/ugt against ctx field 61, then return) - it relies on the clipper to keep vertices inside. The result is a
 * missing triangle wherever geometry crosses the screen edge: SuperTuxKart's skybox (the purple clear colour), closed
 * camera-centred cubes (55/72 generated views fail), AVAE's floor.
 *
 * Fix: after the genuine _gleClipPoly, an output vertex whose clip x or y is exactly +-w (the clipper's snap) and whose
 * window coordinate is within 1/64 pixel of an integer gets that coordinate set to the integer (glViewport edges are
 * integral). Nothing else is touched: interior vertices, z, w and attributes keep Apple's values.
 *
 * Mechanism: a 16-byte branch at the entry of _gleClipPoly (iOS 26.5 23F77 GLEngine, LC_UUID and a SHA-256 of the
 * original entry bytes are checked first; any mismatch leaves GLEngine untouched and logs one line). The displaced
 * entry instructions are copied at run time into a private trampoline; no Apple bytes are shipped.
 * Kill-switch: FROSTLINE_GL_CLIP_EDGE=0. One stderr line when installed or refused.
 * Diagnostics (lab 3 v68): FROSTLINE_GL_CLIP_EDGE=hook installs the hook without snapping (cost A/B arm);
 * FROSTLINE_GL_CLIP_EDGE_STATS=1 adds counters and a stderr line every 5 s; FROSTLINE_GL_CLIP_EDGE_CTL=<file> switches
 * snap/hook-only at run time from the file (same-scene A/B). Neither runs a thread unless set.
 */

typedef void (*ClipPoly)(void *ctx, void **in, int n, unsigned mask, void **out, int *out_n, int flag);
static ClipPoly g_real;
static atomic_int g_state;            // 0 idle, 1 installed, 2 refused
// lab 3 v68 L3-0367: 1 = snap (default); 2 = hook installed, no snap (diagnostic A/B arm, FROSTLINE_GL_CLIP_EDGE=hook)
static atomic_int g_mode = 1;
static int g_stats;                   // FROSTLINE_GL_CLIP_EDGE_STATS=1: counters + one stderr line every 5 s (diagnostic)
static atomic_ulong g_calls, g_verts, g_snaps, g_polys;

static void say(const char *s) { (void)write(STDERR_FILENO, s, strlen(s)); }

// GLEngine vertex record (23F77): +64 window x, y, z, 1/w (float); +80 clip x, y, z, w (float).
// Fast path: two float compares per axis; nothing is written unless the vertex sits exactly on a +-w plane AND its
// window coordinate is a few ulps off an integer. No lock, no allocation, no atomic in the default path.
static inline int snap_vertex(unsigned char *v) {
    float *win = (float *)(v + 64);
    const float *clip = (const float *)(v + 80);
    float aw = fabsf(clip[3]);
    int n = 0;
    for (int a = 0; a < 2; a++) {
        if (__builtin_expect(fabsf(clip[a]) != aw, 1)) continue;
        float r = rintf(win[a]);
        if (win[a] != r && fabsf(win[a] - r) <= 1.0f / 64) { win[a] = r; n++; }
    }
    return n;
}

static inline int snap_all(void **out, int m) {
    int n = 0;
    for (int i = 0; i < m; i++) if (out[i]) n += snap_vertex(out[i]);
    return n;
}

static void clip_poly(void *ctx, void **in, int n, unsigned mask, void **out, int *out_n, int flag) {
    if (__builtin_expect(!g_stats, 1)) {
        g_real(ctx, in, n, mask, out, out_n, flag);
        if (atomic_load_explicit(&g_mode, memory_order_relaxed) == 1 && out && out_n && *out_n > 0) snap_all(out, *out_n);
        return;
    }
    g_real(ctx, in, n, mask, out, out_n, flag);
    int m = (out && out_n) ? *out_n : 0, s = 0;
    if (atomic_load_explicit(&g_mode, memory_order_relaxed) == 1 && m > 0) s = snap_all(out, m);
    atomic_fetch_add_explicit(&g_calls, 1, memory_order_relaxed);
    atomic_fetch_add_explicit(&g_verts, (unsigned long)(m > 0 ? m : 0), memory_order_relaxed);
    if (s) { atomic_fetch_add_explicit(&g_snaps, (unsigned long)s, memory_order_relaxed); atomic_fetch_add_explicit(&g_polys, 1, memory_order_relaxed); }
}

// Diagnostic thread (only with _STATS=1 or _CTL=path): counters every 5 s; with FROSTLINE_GL_CLIP_EDGE_CTL=<file> the
// file's first byte ('1' snap, '2' hook only) is polled every 200 ms so one session can A/B the same scene.
static const char *g_ctl;
static void *diag_loop(void *arg) {
    (void)arg;
    for (unsigned tick = 1;; tick++) {
        usleep(200000);
        if (g_ctl) {
            int fd = open(g_ctl, O_RDONLY);
            char c = 0;
            if (fd >= 0) { if (read(fd, &c, 1) != 1) c = 0; close(fd); }
            int want = c == '1' ? 1 : c == '2' ? 2 : 0;
            if (want && want != atomic_load(&g_mode)) {
                atomic_store(&g_mode, want);
                char m[96]; snprintf(m, sizeof m, "frostline-gl-clip-edge-ctl mode=%d\n", want); say(m);
            }
        }
        if (g_stats && tick % 25 == 0) {
            char msg[256];
            snprintf(msg, sizeof msg, "frostline-gl-clip-edge-stats t=%u mode=%d calls=%lu verts=%lu snaps=%lu polys_snapped=%lu\n",
                     tick / 5, atomic_load(&g_mode), atomic_load(&g_calls), atomic_load(&g_verts), atomic_load(&g_snaps),
                     atomic_load(&g_polys));
            say(msg);
        }
    }
    return NULL;
}

static int image_uuid(const struct mach_header_64 *h, char out[33]) {
    const struct load_command *cmd = (const void *)(h + 1);
    for (uint32_t i = 0; i < h->ncmds; i++) {
        if (cmd->cmd == LC_UUID) {
            const uint8_t *u = ((const struct uuid_command *)cmd)->uuid;
            for (int k = 0; k < 16; k++) snprintf(out + 2 * k, 3, "%02x", u[k]);
            return 1;
        }
        cmd = (const void *)((const char *)cmd + cmd->cmdsize);
    }
    return 0;
}

// _gleClipPoly's entry per GLEngine LC_UUID, with the SHA-256 of its 16 entry bytes (stack frame setup only; no PC-relative
// instructions): canon/stack/runtimes/<runtime>.json patch anchor glengine.gle-clip-poly.entry.
/* BEGIN GENERATED runtime anchors (canon/stack/runtimes/runtime_anchor_scan.py emit-c): do not edit, rescan. */
#ifndef FL_ANCHOR_ROW_DEFINED
#define FL_ANCHOR_ROW_DEFINED 1
#include <stdint.h>
#include <string.h>
/* One runtime's site of a patch anchor: the image's LC_UUID, the site's offset from the image header, and what the
 * code must find at the site before it touches it (nwords instruction words, or the SHA-256 of sha_bytes bytes). */
typedef struct fl_anchor_row {
    const char *runtime;
    uint8_t uuid[16];
    uint32_t offset, nwords, words[8], sha_bytes;
    uint8_t sha256[32];
} fl_anchor_row;
/* The LC_UUID of a loaded 64-bit Mach-O image (file or shared cache), or NULL. */
static inline __attribute__((unused)) const uint8_t *fl_anchor_image_uuid(const void *header) {
    uint32_t h[6];
    if (!header) return 0;
    memcpy(h, header, sizeof h);
    if (h[0] != 0xfeedfacfu) return 0;
    const uint8_t *lc = (const uint8_t *)header + 32, *end = lc + h[5];
    for (uint32_t i = 0; i < h[4] && lc + 8 <= end; i++) {
        uint32_t c[2];
        memcpy(c, lc, sizeof c);
        if (c[1] < 8 || lc + c[1] > end) return 0;
        if (c[0] == 0x1b && c[1] >= 24) return lc + 8;
        lc += c[1];
    }
    return 0;
}
/* The row for the image at header (matched by its LC_UUID), or NULL: no row means this runtime has no measured site. */
static inline __attribute__((unused)) const fl_anchor_row *fl_anchor_find(const fl_anchor_row *rows, unsigned n, const void *header) {
    const uint8_t *u = fl_anchor_image_uuid(header);
    for (unsigned i = 0; u && i < n; i++)
        if (!memcmp(rows[i].uuid, u, 16)) return &rows[i];
    return 0;
}
#define FL_ANCHOR(name, header) fl_anchor_find(fl_anchor_##name, (unsigned)(sizeof(fl_anchor_##name) / sizeof(fl_anchor_##name[0])), (header))
#endif
/* glengine.gle-clip-poly.entry: _gleClipPoly in GLEngine */
static const fl_anchor_row fl_anchor_gl_clip_entry[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x6c,0x96,0xaf,0x09,0x6c,0x81,0x3c,0xf8,0x9d,0xe7,0x97,0xc1,0x4e,0xd3,0x10,0xdf}, 0x12e40, 0, {0}, 16, {0x29,0xaf,0x22,0x4c,0xe4,0xf2,0xbf,0x74,0x5e,0x2c,0xb1,0x5f,0xe9,0x16,0x6e,0x31,0x08,0x78,0xd2,0x0a,0x4b,0x73,0x76,0x23,0x3c,0x0d,0xb8,0x0a,0xdc,0xc5,0x02,0xdb}},
};
/* END GENERATED runtime anchors */

static void install(const struct mach_header *header) {
    const struct mach_header_64 *h = (const void *)header;
    char uuid[33] = {0}, msg[256];
    const fl_anchor_row *entry = h->magic == MH_MAGIC_64 && image_uuid(h, uuid) ? FL_ANCHOR(gl_clip_entry, h) : NULL;
    if (!entry || entry->sha_bytes != 16) {
        snprintf(msg, sizeof msg, "frostline-gl-clip-edge refused uuid=%s\n", uuid); say(msg); atomic_store(&g_state, 2); return;
    }
    uint32_t *site = (uint32_t *)((const char *)header + entry->offset);
    unsigned char d[CC_SHA256_DIGEST_LENGTH]; char hex[65];
    CC_SHA256(site, 16, d);
    for (int i = 0; i < CC_SHA256_DIGEST_LENGTH; i++) snprintf(hex + 2 * i, 3, "%02x", d[i]);
    if (memcmp(d, entry->sha256, sizeof d)) {
        snprintf(msg, sizeof msg, "frostline-gl-clip-edge refused entry-sha256=%s\n", hex); say(msg); atomic_store(&g_state, 2); return;
    }
    uint32_t *tramp = mmap(NULL, 4096, PROT_READ | PROT_WRITE | PROT_EXEC, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (tramp == MAP_FAILED) { say("frostline-gl-clip-edge refused mmap\n"); atomic_store(&g_state, 2); return; }
    // trampoline: the four displaced instructions, then ldr x16, #8; br x16; .quad site+16
    memcpy(tramp, site, 16);
    tramp[4] = 0x58000050; tramp[5] = 0xd61f0200;
    uint64_t back = (uint64_t)(site + 4); memcpy(tramp + 6, &back, 8);
    sys_icache_invalidate(tramp, 32);
    if (mprotect(tramp, 4096, PROT_READ | PROT_EXEC)) { say("frostline-gl-clip-edge refused tramp-protect\n"); atomic_store(&g_state, 2); return; }
    g_real = (ClipPoly)tramp;
    size_t pg = (size_t)getpagesize();
    uintptr_t lo = (uintptr_t)site & ~(pg - 1), hi = ((uintptr_t)site + 16 + pg - 1) & ~(pg - 1);
    if (mprotect((void *)lo, hi - lo, PROT_READ | PROT_WRITE | PROT_EXEC)) { say("frostline-gl-clip-edge refused protect\n"); atomic_store(&g_state, 2); return; }
    uint32_t patch[4] = {0x58000050, 0xd61f0200, 0, 0};   // ldr x16, #8; br x16; .quad clip_poly
    uint64_t to = (uint64_t)clip_poly; memcpy(patch + 2, &to, 8);
    // write the literal first, then the branch pair, so a concurrent caller never sees a half-written entry
    memcpy(site + 2, patch + 2, 8);
    __atomic_store_n((uint64_t *)site, ((uint64_t)patch[1] << 32) | patch[0], __ATOMIC_RELEASE);
    sys_icache_invalidate(site, 16);
    mprotect((void *)lo, hi - lo, PROT_READ | PROT_EXEC);
    atomic_store(&g_state, 1);
    say(atomic_load(&g_mode) == 1 ? "frostline-gl-clip-edge on version=23F77 site=gleClipPoly\n"
                    : "frostline-gl-clip-edge hook-only version=23F77 site=gleClipPoly (diagnostic, no snap)\n");
}

static void added(const struct mach_header *header, intptr_t slide) {
    (void)slide;
    if (atomic_load(&g_state)) return;
    const char *name = NULL;
    for (uint32_t i = 0; i < _dyld_image_count(); i++) if (_dyld_get_image_header(i) == header) { name = _dyld_get_image_name(i); break; }
    if (!name || !strstr(name, "/OpenGLES.framework/GLEngine.bundle/GLEngine")) return;
    install(header);
}

unsigned long frostline_gl_clip_edge_snaps(void) { return atomic_load(&g_snaps); }   // counted only with _STATS=1

__attribute__((constructor))
static void frostline_gl_clip_edge_init(void) {
    const char *v = getenv("FROSTLINE_GL_CLIP_EDGE");
    if (v && !strcmp(v, "0")) return;
    if (v && !strcmp(v, "hook")) g_mode = 2;
    const char *st = getenv("FROSTLINE_GL_CLIP_EDGE_STATS");
    g_stats = st && !strcmp(st, "1");
    g_ctl = getenv("FROSTLINE_GL_CLIP_EDGE_CTL");
    if (g_stats || (g_ctl && *g_ctl)) {
        pthread_t t;
        if (!pthread_create(&t, NULL, diag_loop, NULL)) pthread_detach(t);
    }
    _dyld_register_func_for_add_image(added);
}
