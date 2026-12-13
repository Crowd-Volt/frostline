#import <CommonCrypto/CommonDigest.h>
#import <libkern/OSCacheControl.h>
#import <mach-o/dyld.h>
#import <mach-o/loader.h>
#import <stdatomic.h>
#import <stdint.h>
#import <stdio.h>
#import <stdlib.h>
#import <string.h>
#import <sys/mman.h>
#import <unistd.h>
#include "entry_patch.h"
#include "fl_vmc_qos_guard.h"
#ifndef FL_VMC_QOS_HELPER_ONLY   // 1 in FrostlineWebKitBridge's copy (run.py webkit-vmc-qos-guard-compile): WebKit helpers only
#define FL_VMC_QOS_HELPER_ONLY 0
#endif

/*
 * metal-batch-13: AVPlayer video that falls behind real time no longer freezes for good. On by default; FROSTLINE_VIDEO_QOS_GUARD=0 turns it off.
 *
 * Why (MEASURED, metal-batch-12, Swifty360 at 3x): Apple's software H.264 decoder runs in the app and falls behind at startup;
 * MediaToolbox's video media consumer then climbs its quality-of-service ladder to I-frames only within ~1 s, the clip has no
 * later I-frame, every frame comes back dropped, and the ladder never steps back. fl_vmc_qos_guard.h has the ladder.
 *
 * Mechanism: a 16-byte branch at the entry of MediaToolbox's static vmc2AdjustQualityOfService (iOS 26.5 23F77). The image's
 * LC_UUID and the SHA-256 of the function's first 0x60 bytes are checked first; they pin the four displaced instructions (none
 * PC-relative) and the loads of the two fields read here. Any mismatch leaves MediaToolbox untouched and logs one line. The
 * displaced instructions run from a private trampoline; no Apple bytes are shipped. A step up (+1) at the floor returns at
 * once (dir 0 counts as up), which is the function's own no-op path (it returns void); everything else runs the original.
 * It turns "video freezes" into "video plays slow"; it adds no decode headroom (DESIGN-vmc-qos-guard.md).
 */

typedef void (*AdjustFn)(void *vmc, int dir);
static AdjustFn g_real;
static int g_floor = -1;          // from the switch, read once in the constructor
static atomic_int g_state;        // 0 idle, 1 installed, 2 refused (anchor)
static atomic_ulong g_refused;

static void say(const char *s) { (void)write(STDERR_FILENO, s, strlen(s)); }

static void adjust(void *vmc, int dir) {
    int level = vmc ? *(const int *)((const char *)vmc + FL_VMC_QOS_LEVEL_OFFSET) : 0;
    if (vmc && fl_vmc_qos_refuse(g_floor, level, dir)) {
        unsigned long n = atomic_fetch_add(&g_refused, 1) + 1;
        if (fl_vmc_qos_log_at(n)) {
            char b[96];
            snprintf(b, sizeof b, "frostline-video-qos refused=%lu level=%d\n", n, level);
            say(b);
        }
        return;
    }
    g_real(vmc, dir);
}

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
/* mediatoolbox.vmc2-adjust-qos.entry: vmc2AdjustQualityOfService in MediaToolbox.framework/MediaToolbox */
static const fl_anchor_row fl_anchor_vmc_qos_entry[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0xe3,0x1d,0xc9,0xb0,0xd2,0x82,0x31,0xdb,0x82,0x89,0xa6,0x6f,0xee,0xb6,0x15,0x40}, 0x9fb28, 0, {0}, 96, {0x7e,0x08,0x6e,0x6e,0x91,0x58,0xdf,0xbf,0x45,0x5b,0x5d,0x7f,0x0e,0x25,0x2d,0x81,0xf5,0xf4,0x35,0x5e,0x34,0xf8,0x2f,0x15,0x53,0x30,0x34,0x09,0xbe,0x76,0x55,0x72}},
};
/* END GENERATED runtime anchors */

/* In the dyld add-image callback: the anchor check and the patch only (no dlopen, dlsym, allocation or connection here). */
static void install(const struct mach_header *header) {
    const fl_anchor_row *entry = FL_ANCHOR(vmc_qos_entry, header);
    uint32_t *site = entry ? (uint32_t *)((const char *)header + entry->offset) : NULL;
    unsigned char d[CC_SHA256_DIGEST_LENGTH];
    if (site && entry->sha_bytes == 0x60) CC_SHA256(site, 0x60, d);
    if (!site || entry->sha_bytes != 0x60 || memcmp(d, entry->sha256, sizeof d)) {
        say("frostline-video-qos: anchor mismatch, guard off\n");
        atomic_store(&g_state, 2); return;
    }
    uint32_t *tramp = mmap(NULL, 4096, PROT_READ | PROT_WRITE, MAP_ANON | MAP_PRIVATE, -1, 0);
    if (tramp == MAP_FAILED) { say("frostline-video-qos: no trampoline, guard off\n"); atomic_store(&g_state, 2); return; }
    // trampoline: the four displaced instructions, then ldr x16, #8; br x16; .quad site+16
    memcpy(tramp, site, 16);
    tramp[4] = FL_ENTRY_LDR_X16_8; tramp[5] = FL_ENTRY_BR_X16;
    uint64_t back = (uint64_t)(site + 4); memcpy(tramp + 6, &back, 8);
    sys_icache_invalidate(tramp, 32);
    if (mprotect(tramp, 4096, PROT_READ | PROT_EXEC)) { munmap(tramp, 4096); say("frostline-video-qos: no trampoline, guard off\n"); atomic_store(&g_state, 2); return; }
    size_t pg = (size_t)getpagesize();
    uintptr_t lo = (uintptr_t)site & ~(pg - 1), hi = ((uintptr_t)site + 16 + pg - 1) & ~(pg - 1);
    if (mprotect((void *)lo, hi - lo, PROT_READ | PROT_WRITE | PROT_EXEC)) {
        munmap(tramp, 4096); say("frostline-video-qos: page not writable, guard off\n"); atomic_store(&g_state, 2); return;
    }
    g_real = (AdjustFn)tramp;
    fl_entry_write(site, (uint64_t)adjust);   // 8 mod 16 here; entry_patch.h handles either alignment
    if (mprotect((void *)lo, hi - lo, PROT_READ | PROT_EXEC)) say("frostline-video-qos: code page left writable\n");
    atomic_store(&g_state, 1);
    char msg[128];
    snprintf(msg, sizeof msg, "frostline-video-qos on runtime=%s site=vmc2AdjustQualityOfService floor=%d\n", entry->runtime, g_floor);
    say(msg);
}

static void added(const struct mach_header *header, intptr_t slide) {
    (void)slide;
    if (atomic_load(&g_state)) return;
    const char *name = NULL;
    for (uint32_t i = 0; i < _dyld_image_count(); i++) if (_dyld_get_image_header(i) == header) { name = _dyld_get_image_name(i); break; }
    // the simulator's images carry the runtime root in front (DYLD_ROOT_PATH): match the framework's own path at the end
    static const char tail[] = "/System/Library/Frameworks/MediaToolbox.framework/MediaToolbox";
    size_t n = name ? strlen(name) : 0;
    if (n < sizeof tail - 1 || strcmp(name + n - (sizeof tail - 1), tail)) return;
    install(header);
}

__attribute__((constructor))
static void frostline_vmc_qos_guard_init(void) {
    g_floor = fl_vmc_qos_floor(getenv("FROSTLINE_VIDEO_QOS_GUARD"));   // on unless =0 (root 12-11, with #2242)
    if (g_floor < 0 || !fl_vmc_qos_role_ok(FL_VMC_QOS_HELPER_ONLY, getenv("FROSTLINE_WK_SERVICE"))) return;
    _dyld_register_func_for_add_image(added);
}
