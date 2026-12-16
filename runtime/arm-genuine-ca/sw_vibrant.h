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
 * re-rendered (its backdrop changed); nothing per idle frame. */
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
static const fl_anchor_row fl_anchor_cvvb_branch[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x8b,0xe3,0x60,0xdf,0xf6,0x8a,0x37,0xc7,0x99,0xee,0xdd,0xaf,0x3d,0xa9,0xa9,0x9f}, 0x1066b8, 5, {0x8b08096b,0xb0000dc8,0xb0000dc9,0xd0000dca,0xd61f0160}, 0, {0}},
};
/* quartzcore.swcontext.scanline-unit1-buffer: CA::OGL::SW::scanline +0x5c0 in QuartzCore.framework/QuartzCore */
enum { fl_anchor_cvvb_buffer_23F77 = 0x1064f4 };   /* compile-time only: the dh cache pin declaration asserts against it */
static const fl_anchor_row fl_anchor_cvvb_buffer[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x8b,0xe3,0x60,0xdf,0xf6,0x8a,0x37,0xc7,0x99,0xee,0xdd,0xaf,0x3d,0xa9,0xa9,0x9f}, 0x1064f4, 8, {0xd10223a9,0xf8500129,0xf90007e9,0xb90007fa,0x390003e8,0xd100c3a8,0xf8500100,0xd10243a8}, 0, {0}},
};
/* quartzcore.swcontext.scanline-plain-vibrant-case: CA::OGL::SW::scanline +0x20a0 in QuartzCore.framework/QuartzCore */
enum { fl_anchor_cvvb_case_23F77 = 0x107fd4 };   /* compile-time only: the dh cache pin declaration asserts against it */
static const fl_anchor_row fl_anchor_cvvb_case[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x8b,0xe3,0x60,0xdf,0xf6,0x8a,0x37,0xc7,0x99,0xee,0xdd,0xaf,0x3d,0xa9,0xa9,0x9f}, 0x107fd4, 8, {0xf8500115,0x910282a4,0xaa1703e0,0xd10163a8,0xf8500101,0xd101c3a8,0xf8500102,0xaa1a03e3}, 0, {0}},
};
/* quartzcore.swcontext.scanline-function-load: CA::OGL::SW::scanline +0x75c in QuartzCore.framework/QuartzCore */
enum { fl_anchor_cvvb_load_23F77 = 0x106690 };   /* compile-time only: the dh cache pin declaration asserts against it */
static const fl_anchor_row fl_anchor_cvvb_load[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x8b,0xe3,0x60,0xdf,0xf6,0x8a,0x37,0xc7,0x99,0xee,0xdd,0xaf,0x3d,0xa9,0xa9,0x9f}, 0x106690, 4, {0xd10123a8,0xf8500108,0x39404108,0x51000509}, 0, {0}},
};
/* quartzcore.swcontext.scanline-unit1-test: CA::OGL::SW::scanline +0x598 in QuartzCore.framework/QuartzCore */
enum { fl_anchor_cvvb_unit1_23F77 = 0x1064cc };   /* compile-time only: the dh cache pin declaration asserts against it */
static const fl_anchor_row fl_anchor_cvvb_unit1[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x8b,0xe3,0x60,0xdf,0xf6,0x8a,0x37,0xc7,0x99,0xee,0xdd,0xaf,0x3d,0xa9,0xa9,0x9f}, 0x1064cc, 8, {0xd101d3a8,0xb8500108,0x36080548,0x39405128,0x7100111f,0x540004e0,0x39404929,0x7100a93f}, 0, {0}},
};
/* END GENERATED runtime anchors */
/* fix-1215: what this file needs from a cached image (dh_image.h DH_CACHE_*; dh_cache_pins.py requires the pin table to list exactly these) */
DH_CACHE_TEXT("sw-vibrant.unit1-test", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvvb_unit1_23F77, 0x1064cc, 32);
DH_CACHE_TEXT("sw-vibrant.unit1-buffer", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvvb_buffer_23F77, 0x1064f4, 32);
DH_CACHE_TEXT("sw-vibrant.function-load", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvvb_load_23F77, 0x106690, 16);
DH_CACHE_TEXT("sw-vibrant.case-branch", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvvb_branch_23F77, 0x1066b8, 20);
DH_CACHE_TEXT("sw-vibrant.plain-case", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvvb_case_23F77, 0x107fd4, 32);
DH_CACHE_ISLAND("sw-vibrant", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvvb_branch_23F77 + 16, 56, 0x1066c8);

/* scanline's frame (x29) slots the case reads, all pinned by the anchors above: ScanState (function +0x10, unit-1 coordinate
 * function +0x14), the unit word, the SWContext (matrix +0xa0), and the two span buffers */
enum { CVVB_STATE = 0x148, CVVB_UNITS = 0x174, CVVB_CTX = 0x130, CVVB_UNIT0 = 0x170, CVVB_UNIT1 = 0x188, CVVB_MATRIX = 0xa0 };
enum { CVVB_FUNCTION = 0x33, CVVB_COORD_NONE = 4 };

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
    for (int c = 0; c < 3; c++) {
        float v = o[c] * oa;
        v = v < 0.f ? 0.f : v > 1.f ? 1.f : v;
        out |= (uint32_t)(v * 255.f + .5f) << (16 - 8 * c);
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
    const unsigned char *state = *(const unsigned char *const *)(fp - CVVB_STATE);
    uint32_t units;
    memcpy(&units, fp - CVVB_UNITS, 4);
    if ((units & 2) && state[0x14] != CVVB_COORD_NONE) {   /* unit 1 was sampled for this span */
        const unsigned char *ctx = *(const unsigned char *const *)(fp - CVVB_CTX);
        cvvb_span(out, *(const uint32_t *const *)(fp - CVVB_UNIT1), *(const uint32_t *const *)(fp - CVVB_UNIT0), n,
                  (const float *)(ctx + CVVB_MATRIX));
    }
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
        cvvb_words("plain vibrant case", FL_ANCHOR(cvvb_case, qcBase), qcBase))
        return EPROTO;
    uint16_t *cases; uintptr_t base;
    if (cvmin_case_table(qcBase, &cases, &base)) return EPROTO;
    if (cases[CVVB_FUNCTION - 1] != cases[CVMIN_NOOP_FIRST - 1]) {
        fprintf(stderr, "frostline-sw-vibrant refused: function 0x33 has a case (%u)\n", cases[CVVB_FUNCTION - 1]);
        return EPROTO;
    }
    cvvb_tail = base + 4u * cases[CVMIN_NOOP_FIRST - 1];
    uint32_t *site = (uint32_t *)((uintptr_t)qcBase + branch->offset + 16);   /* br x11 */
    uint32_t code[14] = {
        0xd10123b0u,   /* sub  x16, x29, #0x48     ScanState slot */
        0xf8500210u,   /* ldur x16, [x16, #-0x100] */
        0x39404211u,   /* ldrb w17, [x16, #0x10]   its texture function */
        0x7100ce3fu,   /* cmp  w17, #0x33 */
        0x54000040u,   /* b.eq 1f */
        0xd61f0160u,   /* br   x11                 every other function: its own case */
        0xaa1d03e0u,   /* 1: mov x0, x29           scanline's frame */
        0xaa1703e1u,   /* mov  x1, x23             the span's colour buffer */
        0xaa1a03e2u,   /* mov  x2, x26             the span's length */
        0x58000070u,   /* ldr  x16, 2f */
        0xd63f0200u,   /* blr  x16                 cvvb_case: returns the tail */
        0xd61f0000u,   /* br   x0 */
        0, 0};         /* 2: .quad cvvb_case */
    uintptr_t fn = (uintptr_t)&cvvb_case;
    memcpy(code + 12, &fn, 8);
    char why[120];
    void *island = dh_island(qcBase, (uintptr_t)site, (uintptr_t)site, 0x3fc0000u, 16, code, sizeof(code), why, sizeof(why));
    if (!island) { fprintf(stderr, "frostline-sw-vibrant refused: %s\n", why); return ENOMEM; }
    intptr_t d = (intptr_t)island - (intptr_t)site;
    uint32_t b = 0x14000000u | ((uint32_t)(d >> 2) & 0x03ffffffu);
    int e = dh_code_write((uintptr_t)site, &b, 4);
    if (e) { fprintf(stderr, "frostline-sw-vibrant: write failed (%d)\n", e); return e; }
    fprintf(stderr, "MEASURED frostline-sw-vibrant installed (SW draws backdrop-aware vibrancy, function 0x33) provider=%d\n", getpid());
    return 0;
}
