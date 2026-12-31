/* sharp-1x: minified image samples are an area average, not one texel.
 *
 * MEASURED (Settings at app scale 3): the software renderer composites the apps' 3x layer contents into the
 * 1x framebuffer with one texel per pixel (nearest, or bilinear at an exact texel centre), so the presented frame equals the
 * centre pixel of each 3x3 block of a native 3x render (mean difference 0.3 levels): text, glyphs and icons alias.
 * CA::OGL::SWContext::draw_elements takes its span sampler from a table of 29 texture formats x 16 variants (affine 1,
 * clamp 2, tile 4, linear 8). For the 8-bit formats this replaces each entry: a span that steps 1.5 texels or more per pixel
 * is sampled k x k times (k = the step, 2..4) through QuartzCore's own nearest sampler of the same format, clamped, and
 * the k x k premultiplied words are averaged byte by byte; any other span runs the genuine function unchanged. At app
 * scale 3 the 9 samples are exactly the pixel's 3x3 block. Shapes, borders and shadows are already coverage anti-aliased by CA.
 * Bytes, not linear light: QuartzCore blends in the stored (gamma) values, and a byte average commutes with that blend, so
 * contents flattened before they are minified (a raster cache, an offscreen group, a snapshot: opaque text on its background)
 * come out exactly as the same layers drawn one by one. MEASURED (guest-door, ParityLab tab switch, 1x frame against the
 * native 3x render of the same screen): with a linear-light average the incoming pane's text was drawn from opaque taps (text
 * on its background) at 78 % of its ink (the 3x render's linear 3x3 mean, max 2 levels off) until the transition's last commit,
 * then from its transparent glyph layer at full ink (the 3x render's byte 3x3 mean, max 2 levels off): one late present ~350 ms
 * after the last motion. The Mac capture reduced to 1x by the scorer (PIL, byte values) is a byte average too.
 * A sampler sees only its own row's step, so the taps down a pixel assume the same scale on both axes: contents stretched
 * unevenly are filtered by their horizontal step.
 * The table is pinned entry by entry; any mismatch leaves QuartzCore unchanged (one log line).
 * Downsample functions. MEASURED (the numbers draw_elements gets on a phone; capture_backdrop stores them, +0x201c and +0x20c8):
 * the backdrop capture picks its function from the capture scale, 1 (texture) at 0.5 and up, 27 under 0.5 and 29 under 0.25 (tap
 * offsets for the GPU's few-tap box filter), without asking SWContext::function_supported, which has neither. CA::OGL::SW::scanline
 * switches on the function through a per-function case table, and 27 to 29 take the case of every function it does not draw: the
 * sampled span is dropped and the capture stays all zero (the 1/16 luma pocket, 26x10, had no coverage; a backdrop captured at 0.35
 * showed nothing at all). 28 is the six-tap one of the same family (DownsampleState::downsample6); no capture asks for it.
 * Here 27, 28 and 29 take function 1's case: the span sampler above already filters the step's footprint, which is what
 * those taps approximate. The case table is found through scanline's own adrp/add (pinned) and checked before the write:
 * 1 holds 0 (its case is the adr target) and 27 to 29 hold the no-draw case of functions 30..51.
 *
 * Bent content. Function 44 is Apple's displacementMap filter (CA::OGL::DisplacementMapFilter::texture_function returns it): a layer's
 * content on unit 0, moved about by a map on unit 1. scanline has no case for it either. MEASURED (iOS 26.5, a glass tab bar): while the
 * drop moves from tab to tab, the chosen icon and its word are a portal inside _UILiquidLensView, in a layer with this filter, and the
 * plain ones are cut away under the drop (destOut). All 29 draws of a tab change came to nothing, so the drop was empty until it rested,
 * 0.77 s after the tap. At rest the content is drawn as any other.
 * Here 44 takes function 1's case too: the content is drawn STRAIGHT. The map is not read, so it is not bent at the drop's rim, as Apple's
 * GPU renderer bends it. Apple also multiplies the content by the map's coverage (its blue); ours does not, so content could stick out where
 * nothing clips it (in the tab bar the portal does). Off with FROSTLINE_SW_BENT=0. */
#ifndef FROSTLINE_SW_MINIFY_H
#define FROSTLINE_SW_MINIFY_H
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#ifdef __ARM_NEON
#include <arm_neon.h>
#endif

#define CVMIN_CHUNK 128   /* pixels filtered per pass: CVMIN_TAPS * CVMIN_CHUNK words on the raster thread's stack */
#define CVMIN_TAPS 16

/* (sampler data, pixel count, output words, extra): the signature of CA::OGL::SW::image_sampler */
typedef void (*cvmin_fn)(void *, uint32_t, uint32_t *, uint32_t);

/* one pixel from its n taps (tap k at taps[k * CVMIN_CHUNK + x]): each byte of the premultiplied word is the taps' mean */
static inline uint32_t cvmin_pixel(const uint32_t *taps, unsigned n, unsigned x) {
    uint32_t first = taps[x], differ = 0;
    for (unsigned k = 1; k < n; k++) differ |= taps[k * CVMIN_CHUNK + x] ^ first;
    if (!differ) return first;   /* flat: keep the exact bytes */
    uint32_t out = 0;
    for (int c = 0; c < 32; c += 8) {
        uint32_t sum = n / 2;
        for (unsigned k = 0; k < n; k++) sum += (taps[k * CVMIN_CHUNK + x] >> c) & 255;
        out |= (sum / n) << c;
    }
    return out;
}

static inline void cvmin_average(const uint32_t *taps, unsigned n, uint32_t count, uint32_t *out) {
    uint32_t x = 0;
#ifdef __ARM_NEON
    for (; x + 4 <= count; x += 4) {   /* four flat pixels at once: most of a text layer's box */
        uint32x4_t first = vld1q_u32(taps + x), differ = vdupq_n_u32(0);
        for (unsigned k = 1; k < n; k++) differ = vorrq_u32(differ, veorq_u32(vld1q_u32(taps + k * CVMIN_CHUNK + x), first));
        if (!vmaxvq_u32(differ)) vst1q_u32(out + x, first);
        else for (unsigned i = x; i < x + 4; i++) out[i] = cvmin_pixel(taps, n, i);
    }
#endif
    for (; x < count; x++) out[x] = cvmin_pixel(taps, n, x);
}

/* CA::OGL::SW::SamplerData: the unit's coordinate function (a byte), then s, ds, t, dt in 16.16 texels */
enum { CVMIN_COORD = 0x30, CVMIN_S = 0x34, CVMIN_DS = 0x38, CVMIN_T = 0x3c, CVMIN_DT = 0x40 };
/* Radial and conic gradients. Their colours lie in a strip one texel high, and (s, t) is no place in it: it is the pixel's place in the
 * gradient's own space (the centre is 0, 0), from which the sampler takes the texel by the length (coordinate function 1) or the angle (2)
 * (READ, iOS 26.5: image_sampler<..., true, true, true, true>). s counts in the strip's hundreds of texels and t in its single one, so a
 * step along the span always looks minified, and taps down the pixel, laid out by ds, landed one or two radii above and below it: a radial
 * gradient of any view was two faint blobs at its upper and lower edge, an angular one two flat halves (LOOKED AT; CoreGraphics' own drawing
 * beside it is right). Such a span is the genuine function's: one sample at the pixel's centre, as Apple's shader takes it.
 * An axial gradient (0) and the wrapped and clamped pictures (3, 5) have real texel coordinates and stay filtered. */
enum { CVMIN_COORD_RADIAL = 1, CVMIN_COORD_CONIC = 2 };
static inline int cvmin_computed(const unsigned char *d) { return d[CVMIN_COORD] == CVMIN_COORD_RADIAL || d[CVMIN_COORD] == CVMIN_COORD_CONIC; }

/* taps per axis for a span that steps (ds, dt) texels per pixel: the step's length rounded, at most 4; under 2 (below
 * 1.5 texels) the genuine sampler runs */
static inline unsigned cvmin_taps(int32_t ds, int32_t dt) {
    double k = sqrt((double)ds * ds + (double)dt * dt) / 65536 + 0.5;
    return k > 4 ? 4 : (unsigned)k;
}

/* one span through row[idx], the genuine functions of one format indexed by variant */
static inline void cvmin_span(const cvmin_fn *row, unsigned idx, void *data, uint32_t n, uint32_t *out, uint32_t extra) {
    unsigned char *d = data;
    int32_t ds, dt = 0;
    memcpy(&ds, d + CVMIN_DS, 4);
    if (idx & 5) memcpy(&dt, d + CVMIN_DT, 4);   /* affine or tiled: t steps along the span */
    unsigned k = cvmin_computed(d) ? 1 : cvmin_taps(ds, dt);
    if (k < 2) { row[idx](data, n, out, extra); return; }
    cvmin_fn nearest = row[(idx & 7u) | 2u];   /* not linear, clamped: a tap past the edge repeats the edge texel */
    uint32_t s0, t0, taps[CVMIN_TAPS * CVMIN_CHUNK];
    memcpy(&s0, d + CVMIN_S, 4);
    memcpy(&t0, d + CVMIN_T, 4);
    for (uint32_t done = 0; done < n; done += CVMIN_CHUNK) {
        uint32_t c = n - done < CVMIN_CHUNK ? n - done : CVMIN_CHUNK;
        for (unsigned j = 0; j < k; j++)
            for (unsigned i = 0; i < k; i++) {
                /* the tap's offset inside the pixel's footprint: (ds, dt) along the span, (-dt, ds) down it */
                int64_t u = 2 * (int64_t)i + 1 - k, v = 2 * (int64_t)j + 1 - k;
                uint32_t s = s0 + done * (uint32_t)ds + (uint32_t)((u * ds - v * dt) / (int64_t)(2 * k));
                uint32_t t = t0 + done * (uint32_t)dt + (uint32_t)((u * dt + v * ds) / (int64_t)(2 * k));
                memcpy(d + CVMIN_S, &s, 4);
                memcpy(d + CVMIN_T, &t, 4);
                nearest(data, c, taps + (j * k + i) * CVMIN_CHUNK, extra);
            }
        cvmin_average(taps, k * k, c, out + done);
    }
    memcpy(d + CVMIN_S, &s0, 4);
    memcpy(d + CVMIN_T, &t0, 4);
}
/* The sampler table (CA::OGL::SWContext::draw_elements, 29 formats x 16 variants) per QuartzCore LC_UUID:
 * canon/stack/runtimes/<runtime>.json patch anchor quartzcore.swcontext.sampler-table. */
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
/* quartzcore.swcontext.scanline-function-cases: CA::OGL::SW::scanline +0x774 in QuartzCore.framework/QuartzCore */
enum { fl_anchor_cvmin_cases_23F77 = 0x1066a8 };   /* compile-time only: the dh cache pin declaration asserts against it */
enum { fl_anchor_cvmin_cases_24B8117 = 0x144ac4 };   /* compile-time only: the dh cache pin declaration asserts against it */
enum { fl_anchor_cvmin_cases_24B91016s = 0x144ac4 };   /* compile-time only: the dh cache pin declaration asserts against it */
static const fl_anchor_row fl_anchor_cvmin_cases[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x8b,0xe3,0x60,0xdf,0xf6,0x8a,0x37,0xc7,0x99,0xee,0xdd,0xaf,0x3d,0xa9,0xa9,0x9f}, 0x1066a8, 4, {0xf0000dca,0x9108994a,0x100000eb,0x78697948}, 0, {0}},
    {"ios-27.2-24B8117", {0x67,0xde,0xd3,0x36,0xd4,0x10,0x3a,0xbe,0x88,0x22,0x69,0x85,0xe6,0xc5,0xd9,0xcd}, 0x144ac4, 4, {0xb0000e8a,0x9123a94a,0x100000eb,0x78697948}, 0, {0}},
    {"ios-27.2-duo-24B91016s", {0x13,0xcc,0xa5,0x42,0xd6,0x2a,0x3e,0x4b,0x9b,0xab,0x2e,0xdf,0x62,0xaf,0x64,0xc7}, 0x144ac4, 4, {0xb0000e8a,0x9123a94a,0x100000eb,0x78697948}, 0, {0}},
};
/* quartzcore.swcontext.sampler-table: SWContext span sampler table (29 formats x 16 variants) in QuartzCore.framework/QuartzCore */
enum { fl_anchor_cvmin_table_23F77 = 0x336170 };   /* compile-time only: the dh cache pin declaration asserts against it */
enum { fl_anchor_cvmin_table_24B8117 = 0x5ed0d7f0 };   /* compile-time only: the dh cache pin declaration asserts against it */
enum { fl_anchor_cvmin_table_24B91016s = 0x5e62b730 };   /* compile-time only: the dh cache pin declaration asserts against it */
static const fl_anchor_row fl_anchor_cvmin_table[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x8b,0xe3,0x60,0xdf,0xf6,0x8a,0x37,0xc7,0x99,0xee,0xdd,0xaf,0x3d,0xa9,0xa9,0x9f}, 0x336170, 0, {0}, 0, {0}},
    {"ios-27.2-24B8117", {0x67,0xde,0xd3,0x36,0xd4,0x10,0x3a,0xbe,0x88,0x22,0x69,0x85,0xe6,0xc5,0xd9,0xcd}, 0x5ed0d7f0, 0, {0}, 0, {0}},
    {"ios-27.2-duo-24B91016s", {0x13,0xcc,0xa5,0x42,0xd6,0x2a,0x3e,0x4b,0x9b,0xab,0x2e,0xdf,0x62,0xaf,0x64,0xc7}, 0x5e62b730, 0, {0}, 0, {0}},
};
/* END GENERATED runtime anchors */
/* fix-1215: what this file needs from a cached image (dh_image.h DH_CACHE_*), one row of 16 samplers per 8-bit format */
DH_CACHE_POINTERS("sw-minify.argb8-host", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvmin_table_23F77 + 1*128, 0x3361f0, "0=0x10ff74,1=0x10ffb0,2=0x10fff4,3=0x110050,4=0x1100b0,5=0x1100b0,6=0x1100b0,7=0x1100b0,8=0x110300,9=0x1103ac,10=0x11045c,11=0x11055c,12=0x110670,13=0x110670,14=0x110670,15=0x110670");
DH_CACHE_POINTERS("sw-minify.xrgb8-host", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvmin_table_23F77 + 3*128, 0x3362f0, "0=0x111084,1=0x1110c4,2=0x11110c,3=0x11116c,4=0x1111d0,5=0x1111d0,6=0x1111d0,7=0x1111d0,8=0x111424,9=0x1114d8,10=0x111590,11=0x111698,12=0x1117b4,13=0x1117b4,14=0x1117b4,15=0x1117b4");
DH_CACHE_POINTERS("sw-minify.a8", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvmin_table_23F77 + 9*128, 0x3365f0, "0=0x114d58,1=0x114d98,2=0x114de0,3=0x114e40,4=0x114ea4,5=0x114ea4,6=0x114ea4,7=0x114ea4,8=0x1150f8,9=0x1151c8,10=0x11529c,11=0x1153bc,12=0x1154f0,13=0x1154f0,14=0x1154f0,15=0x1154f0");
DH_CACHE_POINTERS("sw-minify.l8", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvmin_table_23F77 + 10*128, 0x336670, "0=0x115828,1=0x115870,2=0x1158c0,3=0x115928,4=0x115994,5=0x115994,6=0x115994,7=0x115994,8=0x115bf8,9=0x115ccc,10=0x115da4,11=0x115ec8,12=0x116000,13=0x116000,14=0x116000,15=0x116000");
DH_CACHE_POINTERS("sw-minify.rgba8", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvmin_table_23F77 + 11*128, 0x3366f0, "0=0x116344,1=0x116388,2=0x1163d4,3=0x116438,4=0x1164a0,5=0x1164a0,6=0x1164a0,7=0x1164a0,8=0x1166f8,9=0x1167cc,10=0x1168a4,11=0x1169cc,12=0x116b08,13=0x116b08,14=0x116b08,15=0x116b08");
DH_CACHE_POINTERS("sw-minify.rgbx8", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvmin_table_23F77 + 12*128, 0x336770, "0=0x116e40,1=0x116e88,2=0x116ed8,3=0x116f40,4=0x116fac,5=0x116fac,6=0x116fac,7=0x116fac,8=0x117208,9=0x1172cc,10=0x117394,11=0x1174ac,12=0x1175d8,13=0x1175d8,14=0x1175d8,15=0x1175d8");
DH_CACHE_POINTERS("sw-minify.abgr8", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvmin_table_23F77 + 15*128, 0x3368f0, "0=0x118a78,1=0x118ab8,2=0x118b00,3=0x118b60,4=0x118bc4,5=0x118bc4,6=0x118bc4,7=0x118bc4,8=0x118e18,9=0x118edc,10=0x118fa4,11=0x1190bc,12=0x1191e8,13=0x1191e8,14=0x1191e8,15=0x1191e8");
DH_CACHE_POINTERS("sw-minify.xbgr8", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvmin_table_23F77 + 16*128, 0x336970, "0=0x119510,1=0x119554,2=0x1195a0,3=0x119604,4=0x11966c,5=0x11966c,6=0x11966c,7=0x11966c,8=0x1198c4,9=0x119980,10=0x119a40,11=0x119b50,12=0x119c74,13=0x119c74,14=0x119c74,15=0x119c74");
DH_CACHE_POINTERS("sw-minify.la8", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvmin_table_23F77 + 18*128, 0x336a70, "0=0x11a850,1=0x11a850,2=0x11a850,3=0x11a850,4=0x11a8c8,5=0x11a8c8,6=0x11a8c8,7=0x11a8c8,8=0x11ab30,9=0x11ab30,10=0x11ab30,11=0x11ab30,12=0x11acc8,13=0x11acc8,14=0x11acc8,15=0x11acc8");
DH_CACHE_POINTERS("sw-minify.lx8", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvmin_table_23F77 + 19*128, 0x336af0, "0=0x11b074,1=0x11b074,2=0x11b074,3=0x11b074,4=0x11b0e4,5=0x11b0e4,6=0x11b0e4,7=0x11b0e4,8=0x11b34c,9=0x11b34c,10=0x11b34c,11=0x11b34c,12=0x11b490,13=0x11b490,14=0x11b490,15=0x11b490");
DH_CACHE_TEXT("sw-minify.scanline-function-cases", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", fl_anchor_cvmin_cases_23F77, 0x1066a8, 16);
enum { CVMIN_ROWS = 10, CVMIN_FORMATS = 29 };
static const uint8_t cvmin_format[CVMIN_ROWS] = {1,3,9,10,11,12,15,16,18,19};   /* ARGB8_Host XRGB8_Host A8 L8 RGBA8 RGBX8 ABGR8 XBGR8 LA8 LX8 */
/* each build's image offsets, checked before the swap; the functions have the same names in every build */
static const struct { const char *runtime; uint32_t at[CVMIN_ROWS][16]; } cvmin_targets[] = {
    {"ios-26.5-23F77", {
     {0x10ff74,0x10ffb0,0x10fff4,0x110050,0x1100b0,0x1100b0,0x1100b0,0x1100b0,0x110300,0x1103ac,0x11045c,0x11055c,0x110670,0x110670,0x110670,0x110670},
     {0x111084,0x1110c4,0x11110c,0x11116c,0x1111d0,0x1111d0,0x1111d0,0x1111d0,0x111424,0x1114d8,0x111590,0x111698,0x1117b4,0x1117b4,0x1117b4,0x1117b4},
     {0x114d58,0x114d98,0x114de0,0x114e40,0x114ea4,0x114ea4,0x114ea4,0x114ea4,0x1150f8,0x1151c8,0x11529c,0x1153bc,0x1154f0,0x1154f0,0x1154f0,0x1154f0},
     {0x115828,0x115870,0x1158c0,0x115928,0x115994,0x115994,0x115994,0x115994,0x115bf8,0x115ccc,0x115da4,0x115ec8,0x116000,0x116000,0x116000,0x116000},
     {0x116344,0x116388,0x1163d4,0x116438,0x1164a0,0x1164a0,0x1164a0,0x1164a0,0x1166f8,0x1167cc,0x1168a4,0x1169cc,0x116b08,0x116b08,0x116b08,0x116b08},
     {0x116e40,0x116e88,0x116ed8,0x116f40,0x116fac,0x116fac,0x116fac,0x116fac,0x117208,0x1172cc,0x117394,0x1174ac,0x1175d8,0x1175d8,0x1175d8,0x1175d8},
     {0x118a78,0x118ab8,0x118b00,0x118b60,0x118bc4,0x118bc4,0x118bc4,0x118bc4,0x118e18,0x118edc,0x118fa4,0x1190bc,0x1191e8,0x1191e8,0x1191e8,0x1191e8},
     {0x119510,0x119554,0x1195a0,0x119604,0x11966c,0x11966c,0x11966c,0x11966c,0x1198c4,0x119980,0x119a40,0x119b50,0x119c74,0x119c74,0x119c74,0x119c74},
     {0x11a850,0x11a850,0x11a850,0x11a850,0x11a8c8,0x11a8c8,0x11a8c8,0x11a8c8,0x11ab30,0x11ab30,0x11ab30,0x11ab30,0x11acc8,0x11acc8,0x11acc8,0x11acc8},
     {0x11b074,0x11b074,0x11b074,0x11b074,0x11b0e4,0x11b0e4,0x11b0e4,0x11b0e4,0x11b34c,0x11b34c,0x11b34c,0x11b34c,0x11b490,0x11b490,0x11b490,0x11b490},
    }},
    {"ios-27.2-24B8117", {
     {0x12bdac,0x12bde8,0x12be2c,0x12be88,0x12bee8,0x12bee8,0x12bee8,0x12bee8,0x12c134,0x12c1e0,0x12c290,0x12c390,0x12c4a4,0x12c4a4,0x12c4a4,0x12c4a4},
     {0x12ceac,0x12ceec,0x12cf34,0x12cf94,0x12cff8,0x12cff8,0x12cff8,0x12cff8,0x12d248,0x12d2fc,0x12d3b4,0x12d4bc,0x12d5d8,0x12d5d8,0x12d5d8,0x12d5d8},
     {0x130b48,0x130b88,0x130bd0,0x130c30,0x130c94,0x130c94,0x130c94,0x130c94,0x130ee4,0x130fb4,0x131088,0x1311a8,0x1312dc,0x1312dc,0x1312dc,0x1312dc},
     {0x131610,0x131658,0x1316a8,0x131710,0x13177c,0x13177c,0x13177c,0x13177c,0x1319dc,0x131ab0,0x131b88,0x131cac,0x131de4,0x131de4,0x131de4,0x131de4},
     {0x132124,0x132168,0x1321b4,0x132218,0x132280,0x132280,0x132280,0x132280,0x1324d4,0x1325a8,0x132680,0x1327a8,0x1328e4,0x1328e4,0x1328e4,0x1328e4},
     {0x132c18,0x132c60,0x132cb0,0x132d18,0x132d84,0x132d84,0x132d84,0x132d84,0x132fdc,0x1330a0,0x133168,0x133280,0x1333ac,0x1333ac,0x1333ac,0x1333ac},
     {0x134830,0x134870,0x1348b8,0x134918,0x13497c,0x13497c,0x13497c,0x13497c,0x134bcc,0x134c90,0x134d58,0x134e70,0x134f9c,0x134f9c,0x134f9c,0x134f9c},
     {0x1352c0,0x135304,0x135350,0x1353b4,0x13541c,0x13541c,0x13541c,0x13541c,0x135670,0x13572c,0x1357ec,0x1358fc,0x135a20,0x135a20,0x135a20,0x135a20},
     {0x1365ec,0x1365ec,0x1365ec,0x1365ec,0x136664,0x136664,0x136664,0x136664,0x1368c8,0x1368c8,0x1368c8,0x1368c8,0x136a3c,0x136a3c,0x136a3c,0x136a3c},
     {0x136db8,0x136db8,0x136db8,0x136db8,0x136e28,0x136e28,0x136e28,0x136e28,0x13708c,0x13708c,0x13708c,0x13708c,0x1371d0,0x1371d0,0x1371d0,0x1371d0},
    }},
    {"ios-27.2-duo-24B91016s", {
     {0x12bdac,0x12bde8,0x12be2c,0x12be88,0x12bee8,0x12bee8,0x12bee8,0x12bee8,0x12c134,0x12c1e0,0x12c290,0x12c390,0x12c4a4,0x12c4a4,0x12c4a4,0x12c4a4},
     {0x12ceac,0x12ceec,0x12cf34,0x12cf94,0x12cff8,0x12cff8,0x12cff8,0x12cff8,0x12d248,0x12d2fc,0x12d3b4,0x12d4bc,0x12d5d8,0x12d5d8,0x12d5d8,0x12d5d8},
     {0x130b48,0x130b88,0x130bd0,0x130c30,0x130c94,0x130c94,0x130c94,0x130c94,0x130ee4,0x130fb4,0x131088,0x1311a8,0x1312dc,0x1312dc,0x1312dc,0x1312dc},
     {0x131610,0x131658,0x1316a8,0x131710,0x13177c,0x13177c,0x13177c,0x13177c,0x1319dc,0x131ab0,0x131b88,0x131cac,0x131de4,0x131de4,0x131de4,0x131de4},
     {0x132124,0x132168,0x1321b4,0x132218,0x132280,0x132280,0x132280,0x132280,0x1324d4,0x1325a8,0x132680,0x1327a8,0x1328e4,0x1328e4,0x1328e4,0x1328e4},
     {0x132c18,0x132c60,0x132cb0,0x132d18,0x132d84,0x132d84,0x132d84,0x132d84,0x132fdc,0x1330a0,0x133168,0x133280,0x1333ac,0x1333ac,0x1333ac,0x1333ac},
     {0x134830,0x134870,0x1348b8,0x134918,0x13497c,0x13497c,0x13497c,0x13497c,0x134bcc,0x134c90,0x134d58,0x134e70,0x134f9c,0x134f9c,0x134f9c,0x134f9c},
     {0x1352c0,0x135304,0x135350,0x1353b4,0x13541c,0x13541c,0x13541c,0x13541c,0x135670,0x13572c,0x1357ec,0x1358fc,0x135a20,0x135a20,0x135a20,0x135a20},
     {0x1365ec,0x1365ec,0x1365ec,0x1365ec,0x136664,0x136664,0x136664,0x136664,0x1368c8,0x1368c8,0x1368c8,0x1368c8,0x136a3c,0x136a3c,0x136a3c,0x136a3c},
     {0x136db8,0x136db8,0x136db8,0x136db8,0x136e28,0x136e28,0x136e28,0x136e28,0x13708c,0x13708c,0x13708c,0x13708c,0x1371d0,0x1371d0,0x1371d0,0x1371d0},
    }},
};
static cvmin_fn cvmin_orig[CVMIN_ROWS][16];
#define CVMIN_F(r, i) static void cvmin_##r##_##i(void *d, uint32_t n, uint32_t *o, uint32_t x) { cvmin_span(cvmin_orig[r], i, d, n, o, x); }
#define CVMIN_ROW(r) CVMIN_F(r, 0) CVMIN_F(r, 1) CVMIN_F(r, 2) CVMIN_F(r, 3) CVMIN_F(r, 4) CVMIN_F(r, 5) CVMIN_F(r, 6) CVMIN_F(r, 7) CVMIN_F(r, 8) CVMIN_F(r, 9) CVMIN_F(r, 10) CVMIN_F(r, 11) CVMIN_F(r, 12) CVMIN_F(r, 13) CVMIN_F(r, 14) CVMIN_F(r, 15)
#define CVMIN_PTRS(r) {cvmin_##r##_0, cvmin_##r##_1, cvmin_##r##_2, cvmin_##r##_3, cvmin_##r##_4, cvmin_##r##_5, cvmin_##r##_6, cvmin_##r##_7, cvmin_##r##_8, cvmin_##r##_9, cvmin_##r##_10, cvmin_##r##_11, cvmin_##r##_12, cvmin_##r##_13, cvmin_##r##_14, cvmin_##r##_15}
CVMIN_ROW(0) CVMIN_ROW(1) CVMIN_ROW(2) CVMIN_ROW(3) CVMIN_ROW(4) CVMIN_ROW(5) CVMIN_ROW(6) CVMIN_ROW(7) CVMIN_ROW(8) CVMIN_ROW(9)
static const cvmin_fn cvmin_wrap[CVMIN_ROWS][16] = {CVMIN_PTRS(0), CVMIN_PTRS(1), CVMIN_PTRS(2), CVMIN_PTRS(3), CVMIN_PTRS(4), CVMIN_PTRS(5), CVMIN_PTRS(6), CVMIN_PTRS(7), CVMIN_PTRS(8), CVMIN_PTRS(9)};
enum { CVMIN_SHRINK_FIRST = 27, CVMIN_SHRINK_LAST = 29 };   /* the downsample functions, which take function 1's case */
enum { CVMIN_NOOP_FIRST = 30, CVMIN_NOOP_LAST = 51 };   /* functions whose case draws nothing (their spans are dropped) */
static int cvmin_noop_last(const char *runtime) { return dh_row_27(runtime) ? CVMIN_NOOP_LAST + 1 : CVMIN_NOOP_LAST; }   /* iOS 27 has one function more */
/* displacementMap, one of these: drawn straight by cvmin_bent_install. The number is what DisplacementMapFilter::texture_function returns in
 * that build (READ in both); a build that is not here (0) keeps its function as it is */
static const struct { const char *runtime; int function; } cvmin_bent[] = {{"ios-26.5-23F77", 44}, {"ios-27.2-24B8117", 44}, {"ios-27.2-duo-24B91016s", 44}};
static int cvmin_bent_function(const char *runtime) {
    for (unsigned k = 0; k < sizeof cvmin_bent / sizeof cvmin_bent[0]; k++) if (!strcmp(cvmin_bent[k].runtime, runtime)) return cvmin_bent[k].function;
    return 0;
}
/* scanline's case table (halfword word offsets) and the address they count from (the adr), through the pinned adrp/add/adr;
 * checked: 1 holds 0 (its case is the adr target), 30..51 share one non-zero no-draw case and 27 to 29 hold it too; 27 to 29 and
 * displacementMap's may hold 1's instead, once cvmin_cases_install has run (sw_vibrant.h reads the table after it). 51 (0x33; iOS 27: 52)
 * keeps the no-draw entry: sw_vibrant.h sends it to its own case before the table is read. */
static int cvmin_case_table(const void *qcBase, uint16_t **cases_out, uintptr_t *base_out) {
    const fl_anchor_row *at = FL_ANCHOR(cvmin_cases, qcBase);
    if (!at) { fprintf(stderr, "frostline-sw-minify cases refused: no scanline anchor for this QuartzCore LC_UUID\n"); return EPROTO; }
    const uint32_t *w = (const uint32_t *)((uintptr_t)qcBase + at->offset);
    for (uint32_t i = 0; i < at->nwords; i++)
        if (w[i] != at->words[i]) { fprintf(stderr, "frostline-sw-minify cases refused: scanline +0x%x differs\n", at->offset); return EPROTO; }
    /* adrp x10 (page of the table) + add x10, x10, #lo12; adr x11 (the cases' origin) */
    int64_t page = (int64_t)((uint64_t)((((w[0] >> 5) & 0x7ffff) << 2) | ((w[0] >> 29) & 3)) << 43) >> 31;
    uint16_t *cases = (uint16_t *)((((uintptr_t)w) & ~(uintptr_t)0xfff) + page + ((w[1] >> 10) & 0xfff));
    int64_t adr = (int64_t)((uint64_t)((((w[2] >> 5) & 0x7ffff) << 2) | ((w[2] >> 29) & 3)) << 43) >> 43;
    uint16_t noop = cases[CVMIN_NOOP_FIRST - 1];
    int ok = cases[0] == 0 && noop != 0;
    for (int f = CVMIN_SHRINK_FIRST; ok && f <= CVMIN_SHRINK_LAST; f++) ok = cases[f - 1] == noop || cases[f - 1] == cases[0];
    int bent = cvmin_bent_function(at->runtime);
    for (int f = CVMIN_NOOP_FIRST; ok && f <= cvmin_noop_last(at->runtime); f++) ok = cases[f - 1] == noop || (f == bent && cases[f - 1] == cases[0]);
    if (!ok) {
        fprintf(stderr, "frostline-sw-minify cases refused: case table differs (1=%u 27=%u 28=%u 29=%u)\n", cases[0], cases[26], cases[27], cases[28]);
        return EPROTO;
    }
    *cases_out = cases;
    *base_out = (uintptr_t)&w[2] + (uintptr_t)adr;
    return 0;
}
/* displacementMap runs function 1's case: its content straight instead of nothing. cases: the table cvmin_case_table has checked, of
 * RUNTIME; the function must still hold the no-draw case, or nothing is written. Its own answer: 27 to 29 stay installed without it. */
static int cvmin_bent_install(uint16_t *cases, const char *runtime) {
    const char *off = getenv("FROSTLINE_SW_BENT");   /* the runner forwards it (run.py ROLLBACK_SWITCHES) */
    if (off && !strcmp(off, "0")) { fprintf(stderr, "frostline-sw-bent off (FROSTLINE_SW_BENT=0)\n"); return 0; }
    int bent = cvmin_bent_function(runtime);
    if (!bent) { fprintf(stderr, "frostline-sw-bent refused: displacementMap's function is not known for %s\n", runtime); return EPROTO; }
    if (cases[0] != 0 || cases[bent - 1] != cases[CVMIN_NOOP_FIRST - 1]) {
        fprintf(stderr, "frostline-sw-bent refused: function %d has a case (1=%u %d=%u)\n", bent, cases[0], bent, cases[bent - 1]);
        return EPROTO;
    }
    int e = dh_code_write((uintptr_t)&cases[bent - 1], &cases[0], sizeof cases[0]);
    if (e) { fprintf(stderr, "frostline-sw-bent: write failed (%d)\n", e); return e; }
    fprintf(stderr, "MEASURED frostline-sw-bent installed (SW draws displacementMap's content, function %d, unbent)\n", bent);
    return 0;
}
/* scanline's function cases: 27 to 29 (downsample) run function 1's (texture) instead of drawing nothing, and 44 as said above
 * (genuine_ca_output.m installs it beside the table swap). The table is data, one halfword a function: no write needs word alignment. */
static int cvmin_cases_install(const void *qcBase) {
    uint16_t *cases; uintptr_t base;
    if (cvmin_case_table(qcBase, &cases, &base)) return EPROTO;
    const uint16_t texture[] = {cases[0], cases[0], cases[0]};
    _Static_assert(sizeof texture / sizeof *texture == CVMIN_SHRINK_LAST - CVMIN_SHRINK_FIRST + 1, "one entry for each downsample function");
    int e = dh_code_write((uintptr_t)&cases[CVMIN_SHRINK_FIRST - 1], texture, sizeof texture);
    if (e) { fprintf(stderr, "frostline-sw-minify cases: write failed (%d)\n", e); return e; }
    fprintf(stderr, "MEASURED frostline-sw-minify cases installed (SW draws downsample functions 27 to 29 as texture)\n");
    return cvmin_bent_install(cases, FL_ANCHOR(cvmin_cases, qcBase)->runtime);
}
static int cvmin_install(const void *qcBase) {
    const fl_anchor_row *at = FL_ANCHOR(cvmin_table, qcBase);
    if (!at) { fprintf(stderr, "frostline-sw-minify refused: no sampler table anchor for this QuartzCore LC_UUID\n"); return EPROTO; }
    const uint32_t (*target)[16] = 0;
    for (unsigned k = 0; k < sizeof cvmin_targets / sizeof cvmin_targets[0]; k++)
        if (!strcmp(cvmin_targets[k].runtime, at->runtime)) target = cvmin_targets[k].at;
    if (!target) { fprintf(stderr, "frostline-sw-minify refused: no samplers for %s\n", at->runtime); return EPROTO; }
    struct dh_img qc;
    if (dh_img_row(&qc, qcBase, at->runtime)) { fprintf(stderr, "frostline-sw-minify refused: %s\n", qc.why); return EPROTO; }
    uintptr_t b = (uintptr_t)qcBase, *t = (uintptr_t *)dh_img_addr(&qc, at->offset, CVMIN_FORMATS * 16 * sizeof(uintptr_t));
    if (!t) { fprintf(stderr, "frostline-sw-minify refused: table +0x%x not in a loaded segment\n", at->offset); return EPROTO; }
    for (int r = 0; r < CVMIN_ROWS; r++)
        for (int i = 0; i < 16; i++) {
            uintptr_t got = t[cvmin_format[r] * 16 + i];
            if (got != b + target[r][i]) {
                fprintf(stderr, "frostline-sw-minify refused: format %u variant %d holds %lx\n", cvmin_format[r], i, (unsigned long)(got - b));
                return EPROTO;
            }
        }
    size_t page = getpagesize();
    uintptr_t lo = (uintptr_t)t & ~(uintptr_t)(page - 1), hi = ((uintptr_t)(t + CVMIN_FORMATS * 16) + page - 1) & ~(uintptr_t)(page - 1);
    if (mprotect((void *)lo, hi - lo, PROT_READ | PROT_WRITE)) return errno;
    for (int r = 0; r < CVMIN_ROWS; r++)
        for (int i = 0; i < 16; i++) {
            cvmin_orig[r][i] = (cvmin_fn)t[cvmin_format[r] * 16 + i];
            t[cvmin_format[r] * 16 + i] = (uintptr_t)cvmin_wrap[r][i];
        }
    if (mprotect((void *)lo, hi - lo, PROT_READ)) return errno;
    fprintf(stderr, "MEASURED frostline-sw-minify installed (minified 8-bit samples are area averages of their premultiplied bytes) provider=%d\n", getpid());
    return 0;
}
#endif
