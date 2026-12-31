/* The software renderer draws a glass drop while it settles (texture function 0x55, the filter opacityPair).
 *
 * MEASURED (iOS 26.5 23F77, a tap on another tab of the system's glass tab bar) and READ (QuartzCore's code, its general GPU shader):
 *   - UIKit's _UILiquidLensView, the moving drop with the chosen icon in it, carries the filter opacityPair. Its amount leaves 0 and 1
 *     only while the drop lifts off (about 50 ms) and while it settles (from about 0.33 to 0.61 s after the tap). A menu that grows out of
 *     its button hands the button over to its words the same way.
 *   - CA::OGL::render_opacity_pair_filter draws the drop's picture with texture function 0x55 and leaves the amount in the graphics
 *     state's colour, all four floats alike. Above 0.998 it draws nothing at all.
 *   - CA::OGL::SW::scanline has no case for 0x55. It is above the case table (0x3b); of those functions only 0x4a and 0x4c have a case,
 *     all others take the no-draw case. So the drop and the icon were not there until the amount was 0 again: the chosen tab was empty.
 * Rule, as the shader has it: picture x (1 - a) / (1 - a x alpha), a the amount and alpha the picture's own, all in premultiplied
 * colour. What is opaque stays whole, what is translucent goes. The amount is read where scanline's own case for function 8 reads its.
 * scanline's first word for the functions above the table becomes a branch to an island: 0x55 goes to the case here, every other function
 * runs the word that was there and goes on behind it. Every pinned word is checked before the write; any mismatch leaves QuartzCore
 * unchanged (one log line). Off with FROSTLINE_SW_OPACITY_PAIR=0. Cost: only spans that CA draws with 0x55.
 *
 * iOS 27 (READ in 24B8117): the function is 0x63, because more came in below it, and 0x55 is another one there. The filter, its limit and the
 * shader's rule are the same. scanline keeps its frame and the span's length elsewhere (sw_vibrant.h, cvvb_frames). All numbers above are
 * iOS 26.5's. The number is read for each build (cvop_functions): an iOS that is not in the table keeps its scanline as it is.
 * MEASURED there (a tab bar whose drop settles, filmed): the chosen icon was gone for 362 to 405 ms without the row, 0 ms with it. */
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
/* quartzcore.swcontext.scanline-plain-amount-case: CA::OGL::SW::scanline +0x12f0 in QuartzCore.framework/QuartzCore */
enum { fl_anchor_cvop_amount_23F77 = 0x107224 };   /* compile-time only: the dh cache pin declaration asserts against it */
enum { fl_anchor_cvop_amount_24B8117 = 0x145664 };   /* compile-time only: the dh cache pin declaration asserts against it */
enum { fl_anchor_cvop_amount_24B91016s = 0x145664 };   /* compile-time only: the dh cache pin declaration asserts against it */
static const fl_anchor_row fl_anchor_cvop_amount[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x8b,0xe3,0x60,0xdf,0xf6,0x8a,0x37,0xc7,0x99,0xee,0xdd,0xaf,0x3d,0xa9,0xa9,0x9f}, 0x107224, 8, {0xd10123a8,0xf8500108,0xbd401900,0x52a87008,0x1e270101,0x1e2c1002,0x1f010800,0x1e390003}, 0, {0}},
    {"ios-27.2-24B8117", {0x67,0xde,0xd3,0x36,0xd4,0x10,0x3a,0xbe,0x88,0x22,0x69,0x85,0xe6,0xc5,0xd9,0xcd}, 0x145664, 8, {0xd10143a8,0xf8500108,0xbd401900,0x52a87008,0x1e270101,0x1e2c1002,0x1f010800,0x1e390003}, 0, {0}},
    {"ios-27.2-duo-24B91016s", {0x13,0xcc,0xa5,0x42,0xd6,0x2a,0x3e,0x4b,0x9b,0xab,0x2e,0xdf,0x62,0xaf,0x64,0xc7}, 0x145664, 8, {0xd10143a8,0xf8500108,0xbd401900,0x52a87008,0x1e270101,0x1e2c1002,0x1f010800,0x1e390003}, 0, {0}},
};
/* quartzcore.swcontext.scanline-late-functions: CA::OGL::SW::scanline +0xae8 in QuartzCore.framework/QuartzCore */
enum { fl_anchor_cvop_late_23F77 = 0x106a1c };   /* compile-time only: the dh cache pin declaration asserts against it */
enum { fl_anchor_cvop_late_24B8117 = 0x144e50 };   /* compile-time only: the dh cache pin declaration asserts against it */
enum { fl_anchor_cvop_late_24B91016s = 0x144e50 };   /* compile-time only: the dh cache pin declaration asserts against it */
static const fl_anchor_row fl_anchor_cvop_late[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x8b,0xe3,0x60,0xdf,0xf6,0x8a,0x37,0xc7,0x99,0xee,0xdd,0xaf,0x3d,0xa9,0xa9,0x9f}, 0x106a1c, 4, {0x7101291f,0x54008140,0x7101311f,0x54ffe8e1}, 0, {0}},
    {"ios-27.2-24B8117", {0x67,0xde,0xd3,0x36,0xd4,0x10,0x3a,0xbe,0x88,0x22,0x69,0x85,0xe6,0xc5,0xd9,0xcd}, 0x144e50, 4, {0x7101611f,0x54008320,0x7101691f,0x54ffe821}, 0, {0}},
    {"ios-27.2-duo-24B91016s", {0x13,0xcc,0xa5,0x42,0xd6,0x2a,0x3e,0x4b,0x9b,0xab,0x2e,0xdf,0x62,0xaf,0x64,0xc7}, 0x144e50, 4, {0x7101611f,0x54008320,0x7101691f,0x54ffe821}, 0, {0}},
};
/* END GENERATED runtime anchors */
#include <stdlib.h>
DH_CACHE_TEXT("sw-opacity-pair.late-functions", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvop_late_23F77, 0x106a1c, 16);
DH_CACHE_TEXT("sw-opacity-pair.amount", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvop_amount_23F77, 0x107224, 32);
DH_CACHE_ISLAND("sw-opacity-pair", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvop_late_23F77, 64, 0x106a1c);

/* scanline's frame (x29) slots the case reads: ScanState (function 8's case above: its colour is at +0x18) and unit 0's span
 * (sw_cut_shadow.h's anchor); on iOS 27 both lie cvcs_slots further below x29 */
enum { CVOP_STATE = 0x148, CVOP_COLOUR = 0x18, CVOP_UNIT0 = 0x170 };
/* what render_opacity_pair_filter asks for in that build (READ in both); no other code of QuartzCore asks for it */
static const struct { const char *runtime; uint8_t function; } cvop_functions[] = {{"ios-26.5-23F77", 0x55}, {"ios-27.2-24B8117", 0x63}, {"ios-27.2-duo-24B91016s", 0x63}};
static unsigned cvop_function(const char *runtime) {
    for (unsigned k = 0; k < sizeof cvop_functions / sizeof cvop_functions[0]; k++) if (!strcmp(cvop_functions[k].runtime, runtime)) return cvop_functions[k].function;
    return 0;
}
#define CVOP_MOST 0.998039186f   /* render_opacity_pair_filter's own limit; under it 1 - a x alpha is never less than 0.0019 */

static void cvop_span(uint32_t *out, const uint32_t *picture, float amount, uint64_t n) {
    float a = amount > 0.f ? amount < CVOP_MOST ? amount : CVOP_MOST : 0.f;   /* no number: 0 */
    uint32_t alpha = 256, share = 0;   /* the share in 1/65536, kept while the alpha stays the same */
    for (uint64_t i = 0; i < n; i++) {
        uint32_t w = picture[i], v = 0;
        if (w >> 24 == 255 || !w) { out[i] = w; continue; }
        if (w >> 24 != alpha) { alpha = w >> 24; share = (uint32_t)((1.f - a) / (1.f - a * (float)alpha / 255.f) * 65536.f + .5f); }
        for (int b = 0; b < 32; b += 8) v |= ((w >> b & 255) * share + 32768 >> 16) << b;
        out[i] = v;
    }
}

static uintptr_t cvop_tail;   /* the no-draw case: where every case continues (scanline's blend of the span) */
/* the island's call: scanline's frame, its span buffer and span length; returns where scanline continues */
static uintptr_t cvop_case(const unsigned char *fp, uint32_t *out, uint64_t n) {
    fp -= cvcs_slots;
    const unsigned char *state = *(const unsigned char *const *)(fp - CVOP_STATE);
    float amount;
    memcpy(&amount, state + CVOP_COLOUR, 4);
    cvop_span(out, *(const uint32_t *const *)(fp - CVOP_UNIT0), amount, n);
    return cvop_tail;
}

static int cvop_words(const char *what, const fl_anchor_row *at, const void *qcBase) {
    if (at && !memcmp((const void *)((uintptr_t)qcBase + at->offset), at->words, 4 * at->nwords)) return 0;
    fprintf(stderr, "frostline-sw-opacity-pair refused: %s\n", at ? what : "no anchor for this QuartzCore LC_UUID");
    return EPROTO;
}

/* after cvvb_install; needs nothing of it but its and sw_cut_shadow.h's pins of the frame slots */
static int cvop_install(const void *qcBase) {
    const char *off = getenv("FROSTLINE_SW_OPACITY_PAIR");   /* the runner forwards it (run.py ROLLBACK_SWITCHES) */
    if (off && !strcmp(off, "0")) { fprintf(stderr, "frostline-sw-opacity-pair off (FROSTLINE_SW_OPACITY_PAIR=0)\n"); return 0; }
    const fl_anchor_row *late = FL_ANCHOR(cvop_late, qcBase);
    if (cvop_words("the way for late functions differs", late, qcBase) || cvop_words("function 8's case differs", FL_ANCHOR(cvop_amount, qcBase), qcBase) ||
        cvop_words("the function's load differs", FL_ANCHOR(cvvb_load, qcBase), qcBase) || cvop_words("unit 0's slot differs", FL_ANCHOR(cvcs_case, qcBase), qcBase))
        return EPROTO;
    const unsigned function = cvop_function(late->runtime);
    if (!function) { fprintf(stderr, "frostline-sw-opacity-pair refused: opacityPair's function is not known for %s\n", late->runtime); return EPROTO; }
    uint16_t *cases; uintptr_t base;
    if (cvmin_case_table(qcBase, &cases, &base)) return EPROTO;
    cvvb_choose(late->runtime);   /* the frame of this build, as cvvb_install sets it: the case needs it also where that one refused */
    uint32_t *site = (uint32_t *)((uintptr_t)qcBase + late->offset);
    /* the last word (b.ne) goes to the no-draw case: the same place by the table and by the branch */
    cvop_tail = (uintptr_t)&site[3] + (uintptr_t)(((int64_t)((uint64_t)(late->words[3] >> 5 & 0x7ffff) << 45) >> 45) * 4);
    if (cvop_tail != base + 4u * cases[CVMIN_NOOP_FIRST - 1]) { fprintf(stderr, "frostline-sw-opacity-pair refused: two no-draw cases\n"); return EPROTO; }
    uint32_t code[16] = {
        0x7101551fu,      /* cmp  w8, #0x55 */
        0x54000080u,      /* b.eq 1f */
        late->words[0],   /* the original first word (cmp w8, #0x4a on 23F77, #0x58 on 24B8117; not PC-relative); the next word reads its flags */
        0x58000130u,      /* ldr  x16, 2f                 behind it */
        0xd61f0200u,      /* br   x16 */
        0x58000130u,      /* 1: ldr x16, 3f               cvop_case */
        0xaa1d03e0u,      /* mov  x0, x29                 scanline's frame */
        0xaa1703e1u,      /* mov  x1, x23                 the span's colour buffer */
        0xaa1a03e2u,      /* mov  x2, x26                 the span's length */
        0xd63f0200u,      /* blr  x16                     the case: returns the tail */
        0xd61f0000u,      /* br   x0 */
        0xd503201fu,      /* nop                          (the literals 8-byte aligned) */
        0, 0, 0, 0};      /* 2: .quad the site's second word  3: .quad cvop_case */
    /* the two words that differ by iOS; 26.5's come out as they stand above */
    code[0] = 0x7100011fu | function << 10; code[8] = 0xaa0003e2u | (uint32_t)cvvb_at->length << 16;
    uintptr_t to[2] = {(uintptr_t)&site[1], (uintptr_t)&cvop_case};
    memcpy(code + 12, to, sizeof to);
    char why[120];
    void *island = dh_island(qcBase, (uintptr_t)site, (uintptr_t)site, 0x3fc0000u, 16, code, sizeof(code), why, sizeof(why));
    if (!island) { fprintf(stderr, "frostline-sw-opacity-pair refused: %s\n", why); return ENOMEM; }
    uint32_t b = 0x14000000u | ((uint32_t)(((intptr_t)island - (intptr_t)site) >> 2) & 0x03ffffffu);
    int e = dh_code_write((uintptr_t)site, &b, 4);
    if (e) { fprintf(stderr, "frostline-sw-opacity-pair: write failed (%d)\n", e); return e; }
    fprintf(stderr, "MEASURED frostline-sw-opacity-pair installed (SW draws opacityPair, function 0x%x: a glass drop that settles)\n", function);
    return 0;
}
