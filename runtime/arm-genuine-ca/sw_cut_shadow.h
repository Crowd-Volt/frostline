/* The software renderer draws a shadow that is cut out under its layer (texture function 0x0e).
 *
 * MEASURED (iOS 26.5 23F77 sim QuartzCore, read from its code, and eight squares on a phone):
 *   - A layer with punchoutShadow has its shadow drawn only outside its own shape, so that a clear or translucent layer does not
 *     show the shadow through itself. UIKit asks for it on the card of the zoom transition (_UIMagicMorphView).
 *   - CA::OGL::emit_shadow_rect, emit_shadow_round_rect, emit_shadow_path and emit_shadow_corner_contents draw a plain shadow with
 *     texture function 3 (the shadow's picture on unit 0, times the colour). For a cut-out one they also bind the layer's shape on unit 1
 *     and draw with function 0x0e. CA::OGL::SW::scanline has no case for 0x0e: it takes the no-draw case (sw_minify.h), so the renderer
 *     did all the work for the shadow and then drew nothing.
 *   - Not here (READ): a layer without a shadow path whose picture is no plain rectangle. SWContext::blur_surface draws its shadow, never looks at
 *     the cut-out flag, and so draws the whole of it. Context::blur_surface draws with 0x0e too; a layer's shadow does not reach it here.
 * Rule: 0x0e is function 3's product times what the shape leaves free: shadow x colour x (256 - shape's alpha) / 256, each step in
 * QuartzCore's own arithmetic (function 3's for the colour, function 0x0c's for the inverted alpha). So outside the shape the shadow is
 * equal to the plain one to the last level. The case is reached through sw_vibrant.h's island on scanline's one branch to its cases.
 * The two are installed together: a runtime that pins the places of sw_vibrant.h has to pin this one too, or neither is there. */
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
/* quartzcore.swcontext.scanline-inverted-alpha-case: CA::OGL::SW::scanline +0x1328 in QuartzCore.framework/QuartzCore */
enum { fl_anchor_cvcs_case_23F77 = 0x10725c };   /* compile-time only: the dh cache pin declaration asserts against it */
enum { fl_anchor_cvcs_case_24B8117 = 0x14569c };   /* compile-time only: the dh cache pin declaration asserts against it */
enum { fl_anchor_cvcs_case_24B91016s = 0x14569c };   /* compile-time only: the dh cache pin declaration asserts against it */
static const fl_anchor_row fl_anchor_cvcs_case[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x8b,0xe3,0x60,0xdf,0xf6,0x8a,0x37,0xc7,0x99,0xee,0xdd,0xaf,0x3d,0xa9,0xa9,0x9f}, 0x10725c, 8, {0xd10193a8,0xb8500108,0x34005248,0xaa1703e8,0xd10203a9,0xf8500129,0xaa1a03ea,0xd101c3ab}, 0, {0}},
    {"ios-27.2-24B8117", {0x67,0xde,0xd3,0x36,0xd4,0x10,0x3a,0xbe,0x88,0x22,0x69,0x85,0xe6,0xc5,0xd9,0xcd}, 0x14569c, 8, {0xd101b3a8,0xb8500108,0x34005348,0xaa1703e8,0xd10223a9,0xf8500129,0xaa1303ea,0xd101e3ab}, 0, {0}},
    {"ios-27.2-duo-24B91016s", {0x13,0xcc,0xa5,0x42,0xd6,0x2a,0x3e,0x4b,0x9b,0xab,0x2e,0xdf,0x62,0xaf,0x64,0xc7}, 0x14569c, 8, {0xd101b3a8,0xb8500108,0x34005348,0xaa1703e8,0xd10223a9,0xf8500129,0xaa1303ea,0xd101e3ab}, 0, {0}},
};
/* END GENERATED runtime anchors */
DH_CACHE_TEXT("sw-cut-shadow.inverted-case", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvcs_case_23F77, 0x10725c, 32);

/* scanline's frame (x29) slots the case reads. The anchor above (function 0x0c's case) pins the colour's flag and span and unit 0's span;
 * sw_vibrant.h's anchors pin the others: ScanState (unit-1 coordinate function +0x14), the unit word and unit 1's span */
enum { CVCS_STATE = 0x148, CVCS_COLOURED = 0x164, CVCS_UNIT0 = 0x170, CVCS_UNITS = 0x174, CVCS_COLOUR = 0x180, CVCS_UNIT1 = 0x188 };
enum { CVCS_FUNCTION = 0x0e, CVCS_COORD_NONE = 4 };
/* how much further below x29 the running iOS keeps those slots (sw_vibrant.h sets it from its row): 0 on iOS 26.5, 8 on iOS 27 */
static unsigned cvcs_slots;

/* one span: colour holds a word for each pixel (step 1) or one for all of them (step 0) */
static void cvcs_span(uint32_t *out, const uint32_t *shadow, const uint32_t *shape, const uint32_t *colour, unsigned step, uint64_t n) {
    for (uint64_t i = 0; i < n; i++) {
        uint32_t s = shadow[i], c = colour[step * i], free = 256 - (shape[i] >> 24), v = 0;
        for (int b = 0; b < 32; b += 8) v |= ((((s >> b & 255) * ((c >> b & 255) + 1)) >> 8) * free >> 8) << b;
        out[i] = v;
    }
}

static uintptr_t cvcs_tail;   /* the no-draw case: where every case continues (scanline's blend of the span) */
/* the island's call: scanline's frame, its span buffer and span length; returns where scanline continues */
static uintptr_t cvcs_case(const unsigned char *fp, uint32_t *out, uint64_t n) {
    fp -= cvcs_slots;
    const unsigned char *state = *(const unsigned char *const *)(fp - CVCS_STATE);
    uint32_t units, coloured;
    memcpy(&units, fp - CVCS_UNITS, 4);
    memcpy(&coloured, fp - CVCS_COLOURED, 4);
    if ((units & 2) && state[0x14] != CVCS_COORD_NONE)   /* the shape was sampled for this span */
        cvcs_span(out, *(const uint32_t *const *)(fp - CVCS_UNIT0), *(const uint32_t *const *)(fp - CVCS_UNIT1),
                  *(const uint32_t *const *)(fp - CVCS_COLOUR), coloured != 0, n);
    return cvcs_tail;
}
