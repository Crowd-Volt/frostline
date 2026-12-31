/* glass-2 12-16: the software renderer draws backdrop-aware vibrancy (texture function 0x33).
 *
 * MEASURED (iOS 26.5 23F77 sim QuartzCore, static RE on lab 8):
 *   - A layer whose vibrantColorMatrix filter has inputBackdropAware = 1 (UIKit's tab bar glyphs and labels, tinted glass,
 *     bar button chevrons) is drawn by CA::OGL::render_vibrant_color_matrix +0xd3390: it captures the backdrop under the layer
 *     in place (capture_in_place_backdrop) into a surface, binds the layer's own image on texture unit 0 and that capture on
 *     unit 1, stores the 4x5 colour matrix in the context (+0xa0), and draws with texture function 0x33. The plain filter
 *     binds unit 0 only and draws with 0x34.
 *   - CA::OGL::SW::scanline samples each bound unit into its own span buffer (unit 0 at frame -0x170, unit 1 at -0x188, when
 *     bit 1 of the unit word at -0x174 is set and the unit's coordinate function is not 4) and then switches on the function
 *     through a halfword case table. 0x34's case is tex_vibrant_color_matrix: the matrix applied to the destination, mixed in
 *     by the image's alpha. 0x33 has no case: it takes the no-draw case shared with 30..51 (sw_minify.h), so every
 *     backdrop-aware vibrant layer drew nothing (the glyphs vanished; glass_ca.c phase E and glass_hint.m used to strip the
 *     filter instead, so the glyphs came out a flat grey where the Mac tints them with the backdrop: navy over blue).
 * Rule: 0x33 gets a case of its own, written here: each span pixel is the matrix applied to the unit-1 backdrop sample
 * (unpremultiplied, clamped, premultiplied again), mixed over that sample by the unit-0 image's alpha; CA's blend then
 * composites the span as for any other function. That is 0x34's operation with the captured backdrop in place of the
 * destination. scanline's indirect branch to the case (br x11) goes to an island that sends function 0x33 here and every
 * other function on to its own case; the table itself is not changed. The case returns to the address of the no-draw case,
 * which is where every case ends. Every pinned word is checked before the branch is written; any mismatch leaves
 * QuartzCore unchanged (one log line). Cost: only spans CA draws with 0x33, i.e. only when a backdrop-aware layer is
 * re-rendered (its backdrop changed); nothing per idle frame.
 *
 * glass-4 12-16: function 0x34 (tex_vibrant_color_matrix, the in-place variant: a backdrop-aware vibrant layer with no image of
 * its own, e.g. a UIVibrancyEffect's _UIVisualEffectBackgroundView) goes through the same kernel. MEASURED (static RE of the
 * pinned QuartzCore): CA's own case is tex_mix(out, dst, tex_color_matrix_4x4_bias(dst, M), image), and the 4x4 kernel
 * premultiplies the matrix output by its alpha BEFORE it clamps. A vibrancy background (M = identity + bias 1, alpha row 0.48,
 * inputClamp 1) then comes out as (1 + dst) x 0.48 at alpha 0.48, and CA's source-over adds it: dst + 0.48, every sheet
 * backdrop washed to white (MEASURED, S17-YOLO About sheet over black: 122 = 0.8 b + 0.478 with our glass off; 255 with it).
 * The Mac's result is the clamped colour mixed in: 0.52 dst + 0.48 (MEASURED fit, Mac golden: 212 + 0.16 blur(b), our glass
 * 0.678 under it gives 0.833 = 212.4). So cvvb_matrix clamps the colour first, then premultiplies, for both functions.
 * The case reads the destination span from scanline's frame (the slot the pinned 0x34 case loads into x1); a span whose
 * destination CA first converts (x27 set: a non-8888 target) keeps CA's own case.
 *
 * The island also sends function 0x0e (a shadow that is cut out under its layer) to its case, sw_cut_shadow.h: scanline has one branch to
 * its cases, so there is one island on it.
 *
 * iOS 27 (READ in 24B8117 and 24C64, the same in both): the two functions are 0x34 and 0x35, because one more came in below them, and
 * scanline keeps its frame and the span's length elsewhere (cvvb_frames). All numbers above are iOS 26.5's. */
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
/* quartzcore.swcontext.scanline-case-branch: CA::OGL::SW::scanline +0x784 in QuartzCore.framework/QuartzCore */
enum { fl_anchor_cvvb_branch_23F77 = 0x1066b8 };   /* compile-time only: the dh cache pin declaration asserts against it */
enum { fl_anchor_cvvb_branch_24B8117 = 0x144ad4 };   /* compile-time only: the dh cache pin declaration asserts against it */
enum { fl_anchor_cvvb_branch_24B91016s = 0x144ad4 };   /* compile-time only: the dh cache pin declaration asserts against it */
static const fl_anchor_row fl_anchor_cvvb_branch[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x8b,0xe3,0x60,0xdf,0xf6,0x8a,0x37,0xc7,0x99,0xee,0xdd,0xaf,0x3d,0xa9,0xa9,0x9f}, 0x1066b8, 5, {0x8b08096b,0xb0000dc8,0xb0000dc9,0xd0000dca,0xd61f0160}, 0, {0}},
    {"ios-27.2-24B8117", {0x67,0xde,0xd3,0x36,0xd4,0x10,0x3a,0xbe,0x88,0x22,0x69,0x85,0xe6,0xc5,0xd9,0xcd}, 0x144ad4, 5, {0x8b08096b,0xf0000e68,0xf0000e69,0xb0000e8a,0xd61f0160}, 0, {0}},
    {"ios-27.2-duo-24B91016s", {0x13,0xcc,0xa5,0x42,0xd6,0x2a,0x3e,0x4b,0x9b,0xab,0x2e,0xdf,0x62,0xaf,0x64,0xc7}, 0x144ad4, 5, {0x8b08096b,0xf0000e68,0xf0000e69,0xb0000e8a,0xd61f0160}, 0, {0}},
};
/* quartzcore.swcontext.scanline-unit1-buffer: CA::OGL::SW::scanline +0x5c0 in QuartzCore.framework/QuartzCore */
enum { fl_anchor_cvvb_buffer_23F77 = 0x1064f4 };   /* compile-time only: the dh cache pin declaration asserts against it */
enum { fl_anchor_cvvb_buffer_24B8117 = 0x144920 };   /* compile-time only: the dh cache pin declaration asserts against it */
enum { fl_anchor_cvvb_buffer_24B91016s = 0x144920 };   /* compile-time only: the dh cache pin declaration asserts against it */
static const fl_anchor_row fl_anchor_cvvb_buffer[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x8b,0xe3,0x60,0xdf,0xf6,0x8a,0x37,0xc7,0x99,0xee,0xdd,0xaf,0x3d,0xa9,0xa9,0x9f}, 0x1064f4, 8, {0xd10223a9,0xf8500129,0xf90007e9,0xb90007fa,0x390003e8,0xd100c3a8,0xf8500100,0xd10243a8}, 0, {0}},
    {"ios-27.2-24B8117", {0x67,0xde,0xd3,0x36,0xd4,0x10,0x3a,0xbe,0x88,0x22,0x69,0x85,0xe6,0xc5,0xd9,0xcd}, 0x144920, 8, {0xd10243a9,0xf8500129,0xf90007e9,0xb90007f3,0x390003e8,0xd10103a8,0xf8500100,0xd10263a8}, 0, {0}},
    {"ios-27.2-duo-24B91016s", {0x13,0xcc,0xa5,0x42,0xd6,0x2a,0x3e,0x4b,0x9b,0xab,0x2e,0xdf,0x62,0xaf,0x64,0xc7}, 0x144920, 8, {0xd10243a9,0xf8500129,0xf90007e9,0xb90007f3,0x390003e8,0xd10103a8,0xf8500100,0xd10263a8}, 0, {0}},
};
/* quartzcore.swcontext.scanline-plain-vibrant-case: CA::OGL::SW::scanline +0x20a0 in QuartzCore.framework/QuartzCore */
enum { fl_anchor_cvvb_case_23F77 = 0x107fd4 };   /* compile-time only: the dh cache pin declaration asserts against it */
enum { fl_anchor_cvvb_case_24B8117 = 0x146434 };   /* compile-time only: the dh cache pin declaration asserts against it */
enum { fl_anchor_cvvb_case_24B91016s = 0x146434 };   /* compile-time only: the dh cache pin declaration asserts against it */
static const fl_anchor_row fl_anchor_cvvb_case[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x8b,0xe3,0x60,0xdf,0xf6,0x8a,0x37,0xc7,0x99,0xee,0xdd,0xaf,0x3d,0xa9,0xa9,0x9f}, 0x107fd4, 8, {0xf8500115,0x910282a4,0xaa1703e0,0xd10163a8,0xf8500101,0xd101c3a8,0xf8500102,0xaa1a03e3}, 0, {0}},
    {"ios-27.2-24B8117", {0x67,0xde,0xd3,0x36,0xd4,0x10,0x3a,0xbe,0x88,0x22,0x69,0x85,0xe6,0xc5,0xd9,0xcd}, 0x146434, 8, {0xf8500115,0x9102c2a4,0xaa1703e0,0xd10183a8,0xf8500101,0xd101e3a8,0xf8500102,0xaa1303e3}, 0, {0}},
    {"ios-27.2-duo-24B91016s", {0x13,0xcc,0xa5,0x42,0xd6,0x2a,0x3e,0x4b,0x9b,0xab,0x2e,0xdf,0x62,0xaf,0x64,0xc7}, 0x146434, 8, {0xf8500115,0x9102c2a4,0xaa1703e0,0xd10183a8,0xf8500101,0xd101e3a8,0xf8500102,0xaa1303e3}, 0, {0}},
};
/* quartzcore.swcontext.scanline-function-load: CA::OGL::SW::scanline +0x75c in QuartzCore.framework/QuartzCore */
enum { fl_anchor_cvvb_load_23F77 = 0x106690 };   /* compile-time only: the dh cache pin declaration asserts against it */
enum { fl_anchor_cvvb_load_24B8117 = 0x144aac };   /* compile-time only: the dh cache pin declaration asserts against it */
enum { fl_anchor_cvvb_load_24B91016s = 0x144aac };   /* compile-time only: the dh cache pin declaration asserts against it */
static const fl_anchor_row fl_anchor_cvvb_load[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x8b,0xe3,0x60,0xdf,0xf6,0x8a,0x37,0xc7,0x99,0xee,0xdd,0xaf,0x3d,0xa9,0xa9,0x9f}, 0x106690, 4, {0xd10123a8,0xf8500108,0x39404108,0x51000509}, 0, {0}},
    {"ios-27.2-24B8117", {0x67,0xde,0xd3,0x36,0xd4,0x10,0x3a,0xbe,0x88,0x22,0x69,0x85,0xe6,0xc5,0xd9,0xcd}, 0x144aac, 4, {0xd10143a8,0xf8500108,0x39404108,0x51000509}, 0, {0}},
    {"ios-27.2-duo-24B91016s", {0x13,0xcc,0xa5,0x42,0xd6,0x2a,0x3e,0x4b,0x9b,0xab,0x2e,0xdf,0x62,0xaf,0x64,0xc7}, 0x144aac, 4, {0xd10143a8,0xf8500108,0x39404108,0x51000509}, 0, {0}},
};
/* quartzcore.swcontext.scanline-unit1-test: CA::OGL::SW::scanline +0x598 in QuartzCore.framework/QuartzCore */
enum { fl_anchor_cvvb_unit1_23F77 = 0x1064cc };   /* compile-time only: the dh cache pin declaration asserts against it */
enum { fl_anchor_cvvb_unit1_24B8117 = 0x1448f8 };   /* compile-time only: the dh cache pin declaration asserts against it */
enum { fl_anchor_cvvb_unit1_24B91016s = 0x1448f8 };   /* compile-time only: the dh cache pin declaration asserts against it */
static const fl_anchor_row fl_anchor_cvvb_unit1[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x8b,0xe3,0x60,0xdf,0xf6,0x8a,0x37,0xc7,0x99,0xee,0xdd,0xaf,0x3d,0xa9,0xa9,0x9f}, 0x1064cc, 8, {0xd101d3a8,0xb8500108,0x36080548,0x39405128,0x7100111f,0x540004e0,0x39404929,0x7100a93f}, 0, {0}},
    {"ios-27.2-24B8117", {0x67,0xde,0xd3,0x36,0xd4,0x10,0x3a,0xbe,0x88,0x22,0x69,0x85,0xe6,0xc5,0xd9,0xcd}, 0x1448f8, 8, {0xd101f3a8,0xb8500108,0x36080528,0x39405128,0x7100111f,0x540004c0,0x39404929,0x7100a93f}, 0, {0}},
    {"ios-27.2-duo-24B91016s", {0x13,0xcc,0xa5,0x42,0xd6,0x2a,0x3e,0x4b,0x9b,0xab,0x2e,0xdf,0x62,0xaf,0x64,0xc7}, 0x1448f8, 8, {0xd101f3a8,0xb8500108,0x36080528,0x39405128,0x7100111f,0x540004c0,0x39404929,0x7100a93f}, 0, {0}},
};
/* END GENERATED runtime anchors */
/* fix-1215: what this file needs from a cached image (dh_image.h DH_CACHE_*; dh_cache_pins.py requires the pin table to list exactly these) */
DH_CACHE_TEXT("sw-vibrant.unit1-test", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvvb_unit1_23F77, 0x1064cc, 32);
DH_CACHE_TEXT("sw-vibrant.unit1-buffer", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvvb_buffer_23F77, 0x1064f4, 32);
DH_CACHE_TEXT("sw-vibrant.function-load", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvvb_load_23F77, 0x106690, 16);
DH_CACHE_TEXT("sw-vibrant.case-branch", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvvb_branch_23F77, 0x1066b8, 20);
DH_CACHE_TEXT("sw-vibrant.plain-case", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvvb_case_23F77, 0x107fd4, 32);
DH_CACHE_ISLAND("sw-vibrant", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvvb_branch_23F77 + 16, 112, 0x1066c8);

/* scanline's frame (x29) slots the case reads, all pinned by the anchors above: ScanState (function +0x10, unit-1 coordinate
 * function +0x14), the unit word, the SWContext (matrix +0xa0), and the two span buffers */
enum { CVVB_STATE = 0x148, CVVB_UNITS = 0x174, CVVB_UNIT0 = 0x170, CVVB_UNIT1 = 0x188, CVVB_DEST = 0x158, CVVB_COORD_NONE = 4 };
/* what else differs by iOS: how much further below x29 the slots above are (cvcs_slots), the SWContext's slot, the matrix in it, the
 * two function numbers, and the register that holds the span's length */
static const struct cvvb_frame { uint16_t slots, ctx, matrix; uint8_t function, plain, length; } cvvb_frames[2] = {
    {0, 0x130, 0xa0, 0x33, 0x34, 26},   /* iOS 26.5 */
    {8, 0x140, 0xb0, 0x34, 0x35, 19},   /* iOS 27 */
};
static const struct cvvb_frame *cvvb_at = &cvvb_frames[0];
static void cvvb_choose(const char *runtime) { cvvb_at = &cvvb_frames[dh_row_27(runtime)]; cvcs_slots = cvvb_at->slots; }

/* one premultiplied word w (alpha in bits 24..31) through the matrix m: 20 floats, column-major (columns: the channel in bits
 * 16..23, 8..15, 0..7, alpha, then the bias; each column holds the four outputs in that order), as CA stores it */
static inline uint32_t cvvb_matrix(uint32_t w, const float *m) {
    uint32_t a = w >> 24;
    if (!a) return 0;
    float in[4] = {(float)((w >> 16) & 255) / (float)a, (float)((w >> 8) & 255) / (float)a, (float)(w & 255) / (float)a, (float)a / 255.f};
    float o[4];
    for (int r = 0; r < 4; r++) o[r] = m[16 + r] + m[r] * in[0] + m[4 + r] * in[1] + m[8 + r] * in[2] + m[12 + r] * in[3];
    float oa = o[3] < 0.f ? 0.f : o[3] > 1.f ? 1.f : o[3];
    uint32_t out = (uint32_t)(oa * 255.f + .5f) << 24;
    for (int c = 0; c < 3; c++) {   /* glass-4: the colour is clamped before it is premultiplied (see cvvb_span) */
        float v = o[c] < 0.f ? 0.f : o[c] > 1.f ? 1.f : o[c];
        out |= (uint32_t)(v * oa * 255.f + .5f) << (16 - 8 * c);
    }
    return out;
}

/* the span: out[i] = backdrop[i] + (M backdrop[i] - backdrop[i]) * alpha(image[i]) / 255, byte by byte */
static void cvvb_span(uint32_t *out, const uint32_t *backdrop, const uint32_t *image, uint64_t n, const float *m) {
    uint32_t last_in = 0, last_out = 0;   /* backdrops are mostly flat along a span: one matrix per run */
    for (uint64_t i = 0; i < n; i++) {
        uint32_t b = backdrop[i], t = image[i] >> 24;
        if (!t) { out[i] = b; continue; }
        if (b != last_in || !i) { last_in = b; last_out = cvvb_matrix(b, m); }
        uint32_t c = last_out, v = 0;
        if (t == 255) { out[i] = c; continue; }
        for (int s = 0; s < 32; s += 8) {
            int x = (int)((b >> s) & 255), y = (int)((c >> s) & 255);
            v |= (uint32_t)(x + ((y - x) * (int)t + (y >= x ? 127 : -127)) / 255) << s;
        }
        out[i] = v;
    }
}

static uintptr_t cvvb_tail;   /* the no-draw case: where every case continues (scanline's blend of the span) */
/* the island's call: scanline's frame, its span buffer and span length; returns where scanline continues */
static uintptr_t cvvb_case(const unsigned char *fp, uint32_t *out, uint64_t n) {
    const unsigned char *ctx = *(const unsigned char *const *)(fp - cvvb_at->ctx);
    fp -= cvvb_at->slots;
    const unsigned char *state = *(const unsigned char *const *)(fp - CVVB_STATE);
    uint32_t units;
    memcpy(&units, fp - CVVB_UNITS, 4);
    if ((units & 2) && state[0x14] != CVVB_COORD_NONE)   /* unit 1 was sampled for this span */
        cvvb_span(out, *(const uint32_t *const *)(fp - CVVB_UNIT1), *(const uint32_t *const *)(fp - CVVB_UNIT0), n,
                  (const float *)(ctx + cvvb_at->matrix));
    return cvvb_tail;
}

/* the in-place case (0x34; iOS 27: 0x35): the matrix of the destination span, mixed over it by the unit-0 image's alpha */
static uintptr_t cvvb_plain_case(const unsigned char *fp, uint32_t *out, uint64_t n) {
    const unsigned char *ctx = *(const unsigned char *const *)(fp - cvvb_at->ctx);
    fp -= cvvb_at->slots;
    cvvb_span(out, *(const uint32_t *const *)(fp - CVVB_DEST), *(const uint32_t *const *)(fp - CVVB_UNIT0), n,
              (const float *)(ctx + cvvb_at->matrix));
    return cvvb_tail;
}

static int cvvb_words(const char *what, const fl_anchor_row *at, const void *qcBase) {
    if (!at) { fprintf(stderr, "frostline-sw-vibrant refused: no %s anchor for this QuartzCore LC_UUID\n", what); return EPROTO; }
    if (memcmp((const void *)((uintptr_t)qcBase + at->offset), at->words, 4 * at->nwords)) {
        fprintf(stderr, "frostline-sw-vibrant refused: %s +0x%x differs\n", what, at->offset);
        return EPROTO;
    }
    return 0;
}

/* after cvmin_cases_install (same table: the no-draw case it checks is the tail) */
static int cvvb_install(const void *qcBase) {
    const fl_anchor_row *branch = FL_ANCHOR(cvvb_branch, qcBase);
    if (cvvb_words("unit-1 test", FL_ANCHOR(cvvb_unit1, qcBase), qcBase) || cvvb_words("unit-1 buffer", FL_ANCHOR(cvvb_buffer, qcBase), qcBase) ||
        cvvb_words("function load", FL_ANCHOR(cvvb_load, qcBase), qcBase) || cvvb_words("case branch", branch, qcBase) ||
        cvvb_words("plain vibrant case", FL_ANCHOR(cvvb_case, qcBase), qcBase) ||
        cvvb_words("inverted alpha case", FL_ANCHOR(cvcs_case, qcBase), qcBase))
        return EPROTO;
    cvvb_choose(branch->runtime);
    uint16_t *cases; uintptr_t base;
    if (cvmin_case_table(qcBase, &cases, &base)) return EPROTO;
    if (cases[cvvb_at->function - 1] != cases[CVMIN_NOOP_FIRST - 1] || cases[CVCS_FUNCTION - 1] != cases[CVMIN_NOOP_FIRST - 1]) {
        fprintf(stderr, "frostline-sw-vibrant refused: function 0x%x or 0x0e has a case (%u, %u)\n", cvvb_at->function, cases[cvvb_at->function - 1], cases[CVCS_FUNCTION - 1]);
        return EPROTO;
    }
    cvvb_tail = cvcs_tail = base + 4u * cases[CVMIN_NOOP_FIRST - 1];
    uint32_t *site = (uint32_t *)((uintptr_t)qcBase + branch->offset + 16);   /* br x11 */
    uint32_t code[28] = {
        0xd10123b0u,   /* sub  x16, x29, #0x48     ScanState slot */
        0xf8500210u,   /* ldur x16, [x16, #-0x100] */
        0x39404211u,   /* ldrb w17, [x16, #0x10]   its texture function */
        0x7100ce3fu,   /* cmp  w17, #0x33 */
        0x540000e0u,   /* b.eq 1f */
        0x71003a3fu,   /* cmp  w17, #0x0e */
        0x54000120u,   /* b.eq 3f */
        0x7100d23fu,   /* cmp  w17, #0x34 */
        0x54000041u,   /* b.ne 0f */
        0xb400009bu,   /* cbz  x27, 2f             0x34 on an unconverted destination */
        0xd61f0160u,   /* 0: br x11                every other function: its own case */
        0x58000170u,   /* 1: ldr x16, 4f           cvvb_case */
        0x14000004u,   /* b    9f */
        0x58000170u,   /* 2: ldr x16, 5f           cvvb_plain_case */
        0x14000002u,   /* b    9f */
        0x58000170u,   /* 3: ldr x16, 6f           cvcs_case */
        0xaa1d03e0u,   /* 9: mov x0, x29           scanline's frame */
        0xaa1703e1u,   /* mov  x1, x23             the span's colour buffer */
        0xaa1a03e2u,   /* mov  x2, x26             the span's length */
        0xd63f0200u,   /* blr  x16                 the case: returns the tail */
        0xd61f0000u,   /* br   x0 */
        0xd503201fu,   /* nop                      (the literals 8-byte aligned) */
        0, 0, 0, 0, 0, 0};   /* 4: .quad cvvb_case  5: .quad cvvb_plain_case  6: .quad cvcs_case */
    /* the four words that differ by iOS; 26.5's come out as they stand above */
    code[0] = 0xd10003b0u | (CVVB_STATE - 0x100 + cvvb_at->slots) << 10; code[3] = 0x7100023fu | (uint32_t)cvvb_at->function << 10;
    code[7] = 0x7100023fu | (uint32_t)cvvb_at->plain << 10; code[18] = 0xaa0003e2u | (uint32_t)cvvb_at->length << 16;
    uintptr_t fn[3] = {(uintptr_t)&cvvb_case, (uintptr_t)&cvvb_plain_case, (uintptr_t)&cvcs_case};
    memcpy(code + 22, fn, sizeof fn);
    char why[120];
    void *island = dh_island(qcBase, (uintptr_t)site, (uintptr_t)site, 0x3fc0000u, 16, code, sizeof(code), why, sizeof(why));
    if (!island) { fprintf(stderr, "frostline-sw-vibrant refused: %s\n", why); return ENOMEM; }
    intptr_t d = (intptr_t)island - (intptr_t)site;
    uint32_t b = 0x14000000u | ((uint32_t)(d >> 2) & 0x03ffffffu);
    int e = dh_code_write((uintptr_t)site, &b, 4);
    if (e) { fprintf(stderr, "frostline-sw-vibrant: write failed (%d)\n", e); return e; }
    fprintf(stderr, "MEASURED frostline-sw-vibrant installed (SW draws backdrop-aware vibrancy, functions 0x%x and 0x%x, and cut-out shadows, 0x0e) provider=%d\n", cvvb_at->function, cvvb_at->plain, getpid());
    return 0;
}
