/* The software renderer draws a layer that fades as one of a pair (Apple's opacityPair filter).
 *
 * MEASURED (iOS 26.5 23F77 sim QuartzCore, read from its code; the draws of a tab change counted on a phone):
 *   - Two layers that show the same thing hand over to each other: one fades in, the other out. opacityPair, on the one that goes, takes
 *     care that both together are as strong as one alone. Its amount a is 0 at rest and 1 when the other has taken over. A glass tab bar has it on
 *     the pill under the chosen tab while the drop comes to rest.
 *   - CA::OGL::render_opacity_pair_filter puts a into the draw's constant (state +0x18) and draws with texture function 0x55. Apple's GPU shader
 *     gives texel x (1 - a) / (1 - a x the texel's alpha). CA::OGL::SW::scanline draws nothing for 0x55, as for nearly every number above its
 *     table: the pill and its icon were gone from 420 to 620 ms after the tap, and popped back when a was 0 again.
 * Rule: the filter draws with function 8, which has a case: the constant's share of the texel over the vertex colour. The colour is
 * clear and the constant 1 - a x a, so it gives texel x (1 - a x a). NOT Apple's formula: exact at a = 0 and 1. Between them, both layers
 * together (calculated): a full pixel is at worst 85 % as strong as it should be (a = 2/3), a thin one up to a quarter stronger (a = 1/2).
 * Its quads have to go through emit_filter_quads_color, because emit_filter_quads leaves whatever colour the vertices had before.
 * Seven words of one stretch of 13, all pinned with the function that is called instead; all are written or none (one log line).
 * FROSTLINE_SW_OPACITY_PAIR=0 turns it off. */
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
/* quartzcore.filter.quads-with-colour: CA::OGL::emit_filter_quads_color in QuartzCore.framework/QuartzCore */
enum { fl_anchor_cvop_colour_23F77 = 0x1ecc30 };   /* compile-time only: the dh cache pin declaration asserts against it */
static const fl_anchor_row fl_anchor_cvop_colour[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x8b,0xe3,0x60,0xdf,0xf6,0x8a,0x37,0xc7,0x99,0xee,0xdd,0xaf,0x3d,0xa9,0xa9,0x9f}, 0x1ecc30, 8, {0xd10303ff,0x6d0623e9,0xa90767fa,0xa9085ff8,0xa90957f6,0xa90a4ff4,0xa90b7bfd,0x9102c3fd}, 0, {0}},
};
/* quartzcore.opacity-pair.draw: CA::OGL::render_opacity_pair_filter +0x6c in QuartzCore.framework/QuartzCore */
enum { fl_anchor_cvop_draw_23F77 = 0xd209c };   /* compile-time only: the dh cache pin declaration asserts against it */
static const fl_anchor_row fl_anchor_cvop_draw[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x8b,0xe3,0x60,0xdf,0xf6,0x8a,0x37,0xc7,0x99,0xee,0xdd,0xaf,0x3d,0xa9,0xa9,0x9f}, 0xd209c, 8, {0x3d8003e1,0x94046ab3,0xf9400a68,0x52800aa9,0x39004109,0xf9400a68,0x3dc003e0,0x4e040400}, 0, {0}},
};
/* quartzcore.opacity-pair.quads: CA::OGL::render_opacity_pair_filter +0x8c in QuartzCore.framework/QuartzCore */
enum { fl_anchor_cvop_quads_23F77 = 0xd20bc };   /* compile-time only: the dh cache pin declaration asserts against it */
static const fl_anchor_row fl_anchor_cvop_quads[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x8b,0xe3,0x60,0xdf,0xf6,0x8a,0x37,0xc7,0x99,0xee,0xdd,0xaf,0x3d,0xa9,0xa9,0x9f}, 0xd20bc, 5, {0x3c818100,0xaa1303e0,0xaa1403e1,0x4ea81d00,0x94046b42}, 0, {0}},
};
/* END GENERATED runtime anchors */
/* fix-1215: what this file needs from a cached image (dh_image.h DH_CACHE_*; dh_cache_pins.py requires the pin table to list exactly these) */
DH_CACHE_TEXT("sw-opacity-pair.draw", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvop_draw_23F77, 0xd209c, 32);
DH_CACHE_TEXT("sw-opacity-pair.quads", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvop_quads_23F77, 0xd20bc, 20);
DH_CACHE_TEXT("sw-opacity-pair.quads-with-colour", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvop_colour_23F77, 0x1ecc30, 32);

enum { CVOP_FUNCTION = 8, CVOP_WORDS = 13 };

/* Apple's 13 words w (draw's 8, then quads' 5) become ours. to_colour: from the last word to emit_filter_quads_color, in bytes */
static void cvop_words(uint32_t *w, int64_t to_colour) {
    w[0] = 0x1e204029u;    /* fmov  s9, s1              was str q1, [sp]: the amount a (the function saves and restores d9) */
    w[3] = 0x52800009u | CVOP_FUNCTION << 5;   /* mov w9, #8      was #0x55 */
    w[5] = 0x1e2e1000u;    /* fmov  s0, #1.0            was ldr x8, [x19, #16]: x8 still holds the state */
    w[6] = 0x1f098120u;    /* fmsub s0, s9, s9, s0      was ldr q0, [sp] */
    w[7] = 0xbd001900u;    /* str   s0, [x8, #24]       was dup v0.4s, v0.s[0]: function 8 reads one float */
    w[8] = 0xd2800002u;    /* mov   x2, #0              was stur q0, [x8, #24]: a clear colour */
    w[12] = 0x94000000u | ((uint32_t)(to_colour >> 2) & 0x03ffffffu);   /* bl emit_filter_quads_color   was emit_filter_quads */
}

/* after cvmin_cases_install (the same case table: function 8 has a case in it) */
static int cvop_install(const void *qcBase) {
    const char *off = getenv("FROSTLINE_SW_OPACITY_PAIR");   /* the runner forwards it (run.py ROLLBACK_SWITCHES) */
    if (off && !strcmp(off, "0")) { fprintf(stderr, "frostline-sw-opacity-pair off (FROSTLINE_SW_OPACITY_PAIR=0)\n"); return 0; }
    const fl_anchor_row *draw = FL_ANCHOR(cvop_draw, qcBase), *quads = FL_ANCHOR(cvop_quads, qcBase), *colour = FL_ANCHOR(cvop_colour, qcBase);
    if (!draw || !quads || !colour) {
        fprintf(stderr, "frostline-sw-opacity-pair refused: no anchor for this QuartzCore LC_UUID\n");
        return EPROTO;
    }
    const unsigned char *base = qcBase;
    if (draw->nwords + quads->nwords != CVOP_WORDS || quads->offset != draw->offset + 4 * draw->nwords ||
        memcmp(base + draw->offset, draw->words, 4 * draw->nwords) || memcmp(base + quads->offset, quads->words, 4 * quads->nwords) ||
        memcmp(base + colour->offset, colour->words, 4 * colour->nwords)) {
        fprintf(stderr, "frostline-sw-opacity-pair refused: the filter's draw differs\n");
        return EPROTO;
    }
    uint16_t *cases; uintptr_t at;
    if (cvmin_case_table(qcBase, &cases, &at)) return EPROTO;
    if (cases[CVOP_FUNCTION - 1] == cases[CVMIN_NOOP_FIRST - 1]) {
        fprintf(stderr, "frostline-sw-opacity-pair refused: function 8 has no case\n");
        return EPROTO;
    }
    uint32_t w[CVOP_WORDS];
    memcpy(w, base + draw->offset, sizeof w);
    cvop_words(w, (int64_t)colour->offset - (int64_t)(draw->offset + 4 * (CVOP_WORDS - 1)));
    int e = dh_code_write((uintptr_t)base + draw->offset, w, sizeof w);
    if (e) { fprintf(stderr, "frostline-sw-opacity-pair: write failed (%d)\n", e); return e; }
    fprintf(stderr, "MEASURED frostline-sw-opacity-pair installed (SW draws the opacityPair filter with function 8)\n");
    return 0;
}
