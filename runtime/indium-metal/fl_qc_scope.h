/* np1 (re-land of #2242): which QuartzCore call to MTLCreateSystemDefaultDevice gets the Indium device. Pure C, no
 * Objective-C: FLIndiumMetal.mm includes it, canon/stack/runtimes/tests/test_qc_scope.py compiles it on the host.
 *
 * MEASURED (iOS 26.5 23F77 sim QuartzCore, lab 4): QuartzCore calls MTLCreateSystemDefaultDevice from two places, both through
 * one stub: -[CAMetalLayer init] +0x590 (the layer's default device; SCNView needs it) and CAMetalContextCreate +0x14 (CA's own
 * Metal render context; with a device it builds CA::OGL::MetalContext, which needs QuartzCore's metallib and aborts without one).
 * Rule: the device goes to the layer's call only, matched by its return address. The site is pinned per QuartzCore LC_UUID with
 * the call's instruction words (patch anchor quartzcore.cametallayer-init.default-device). No row for this QuartzCore, other
 * words, or no header: no site, and then no QuartzCore call gets the device (Metal's own answer, nil here: CA's CPU path). It
 * never falls back to giving the device. */
#ifndef FL_QC_SCOPE_H
#define FL_QC_SCOPE_H
#include <stdint.h>
#include <string.h>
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
/* quartzcore.cametallayer-init.default-device: -[CAMetalLayer init] +0x590: bl MTLCreateSystemDefaultDevice in QuartzCore.framework/QuartzCore */
static const fl_anchor_row fl_anchor_qc_layer_default_device[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x8b,0xe3,0x60,0xdf,0xf6,0x8a,0x37,0xc7,0x99,0xee,0xdd,0xaf,0x3d,0xa9,0xa9,0x9f}, 0x19c81c, 4, {0x9404597c,0x94045c5a,0xaa0003e1,0xaa1403e0}, 0, {0}},
    {"ios-27.2-24B8117", {0x67,0xde,0xd3,0x36,0xd4,0x10,0x3a,0xbe,0x88,0x22,0x69,0x85,0xe6,0xc5,0xd9,0xcd}, 0x1cf850, 4, {0x940647d4,0x94064ac4,0xaa0003e1,0xaa1403e0}, 0, {0}},
    {"ios-27.2-duo-24B91016s", {0x13,0xcc,0xa5,0x42,0xd6,0x2a,0x3e,0x4b,0x9b,0xab,0x2e,0xdf,0x62,0xaf,0x64,0xc7}, 0x1cf850, 4, {0x940647d4,0x94064ac4,0xaa0003e1,0xaa1403e0}, 0, {0}},
};
/* END GENERATED runtime anchors */

/* The return address of the layer's call in the QuartzCore image at mh, or 0 with *why set. */
static inline __attribute__((unused)) uintptr_t fl_qc_site(const void *mh, const char **why) {
    const fl_anchor_row *at = mh ? FL_ANCHOR(qc_layer_default_device, mh) : 0;
    const char *w = !mh ? "no QuartzCore header" : !at ? "no anchor row for this QuartzCore LC_UUID" :
        memcmp((const char *)mh + at->offset, at->words, 4 * at->nwords) ? "the call's instruction words differ" : 0;
    if (why) *why = w;
    return w ? 0 : (uintptr_t)mh + at->offset + 4;
}
/* Whether the call returning to lr gets the device: only the pinned site, and never when there is none. */
static inline __attribute__((unused)) int fl_qc_gives_device(uintptr_t lr, uintptr_t site) { return site != 0 && lr == site; }
#endif
