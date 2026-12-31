/* Frostline: Liquid Glass in DisplayHost's genuine QuartzCore software renderer (glass-parity phase B).
 *
 * UIKit (Solarium enabled) emits CABackdropLayer + glassBackground and the app's VariableBlurView emits a
 * CABackdropLayer + variableBlur. In the software context (CA::OGL::SWContext) neither renders: the glass
 * fragment functions (0x44/0x46) are outside SWContext::function_supported, and the original glass render path
 * ends with DisplayHost stage two dying; variableBlur draws streak noise. This module replaces both filters'
 * render() in their vtables with the CPU implementation in glass_cpu.c:
 *
 *   glassBackground: parameters from the filter's KeyValueArray (h = inputInnerRefractionHeight / 0.25,
 *     saturation, bleed); geometry from the app's hint file (exact CASDFElementLayer shapes, tint), matched by
 *     the coarse capture box CA hands us (surfaces[0] at the backdrop scale, grown by the bleed). The glass is
 *     drawn into the filter destination (phase D, below). The icons/text above (portal and content layers) are still drawn by CA afterwards.
 *   variableBlur: the progressive blur, drawn into the filter destination the same way (phase D).
 *
 * Pins (MEASURED on the iOS 26.5 23F77 sim QuartzCore); any mismatch -> no hook, one log line:
 *   CARenderServerStart +0x1431e0; GlassBackgroundFilter::render +0xccc24 (vtable +0x335268);
 *   VariableBlurFilter::render +0xcb22c (vtable +0x334db0); KeyValueArray::get_float_key +0x5251c.
 * SWContext fields (MEASURED, disassembly of set_destination/set_surface): top-level destination pointer +0x9e0,
 * row stride +0x9f0, origin +0xa08/+0xa0c, size +0xa10/+0xa14; Surface: size +0x28, origin +0x30, stride +0x98,
 * pixels +0xa0. Device space = window points, y down, 1 px per point at Frostline's 1x; pixels RGBA premultiplied.
 * Log lines: "frostline-glass-ca ...".
 *
 * Phase C (live frames, lab 2):
 *   - hints: glass_hint.m now writes view-level groups (UIGlassEffect views, the tab bar platters) and the
 *     selected-tab lens ("L x y w h r"); without a tab bar hint, a coarse tab bar box (h 62, sat 1.3) is split into
 *     the platter + 8 pt gap + 62 pt search platter (INFERRED from the reference proportions).
 *   - selected-tab lens (spec §4 item 8): after the tab bar glass, fg_lens() blurs (sigma 2) and lifts (sat 1.08,
 *     +0.135) the area inside the lens capsule. Phase D: opt-in again (FROSTLINE_GLASS_LENS=1): the pill is _UITabSelectionView's
 *     own CABackdropLayer (gaussianBlur 2 + colorMatrix), which CA renders, so the lens would apply twice.
 *
 * Phase D (lab 2): the result now goes where CA composites it. CA pushes the filter's output surface before
 * emit_filter -> render() and pops/caches/composites it after (Context::push_surface stores it at ctx+0x2b0; RE in
 * glass-parity/re/glass-composite-re.md, confirmed live with a solid-colour marker, g46). Phases B/C drew into
 * ctx+0x9e0 (top-level record) or ctx+0x58 (the tracked-allocation list head) and cleared surfaces[0], so nothing
 * reached the frame. The output is filled in its own pixel space (= the inputs' backdrop scale), seeded from
 * surfaces[0] when it is a fresh intermediate; inputs are never written. glass_hint.m lifts the glass backdrops'
 * scale from 0.25/0.5 to 1, so the glass is shaded at device resolution; at k = 1/scale > 1 it is rendered into a
 * k-times upsampled copy and box-downsampled. variableBlur writes fg_vblur into its output the same way and no longer
 * calls the original (FROSTLINE_GLASS_VBLUR_ORIGINAL=1 restores it for comparison).
 *
 * Phase E (lab 2) is gone: it made QuartzCore ignore inputBackdropAware (five get_int_key(331) calls patched to 0) because the
 * SW renderer had no case for texture function 0x33. arm-genuine-ca/sw_vibrant.h now draws 0x33, so backdrop-aware vibrant
 * layers (tab glyphs and labels, tinted glass) take CA's own path.
 */
#include "glass_cpu.h"
#include "hint_cache.h"   /* lab 3 v174: when the hint files are re-read */
#include "sdf_grid_cache.h"    /* np1 2a: contents-mode SDF shapes */
#include "native_space.h"   /* glass-artifact: a native render's output space */
#include "glass_said.h"     /* what was drawn of each glass, for the scene feed */
#include "../screen_geometry.h"
#include "../../arm-genuine-ca/dh_image.h"   /* lab 2 t176: QuartzCore __DATA_CONST pins with a cached QuartzCore */
#include <dlfcn.h>
#include <mach-o/dyld.h>
#include <mach-o/loader.h>
#include <math.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>
#include <mach/mach_time.h>
#include <dirent.h>
#include <fcntl.h>
#include <errno.h>
#include <ctype.h>
#include <signal.h>

#define QC_START 0x1431e0
#define QC_GB_RENDER 0x0ccc24
#define QC_GB_VTABLE 0x335268
#define QC_VB_RENDER 0x0cb22c
#define QC_VB_VTABLE 0x334db0
#define QC_GAUSS_RENDER 0x0ca6c8       /* lab 4 L4-0089: GaussianBlurFilter::render (same arguments as VariableBlurFilter::render) */
#define QC_KVA_GET_FLOAT 0x05251c
DH_CACHE_SCAN("glass.glass-background-filter-vtable", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", QC_GB_VTABLE, 0x335268, 0x3353a8, 0x0ccc24, 1);
DH_CACHE_SCAN("glass.variable-blur-filter-vtable", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", QC_VB_VTABLE, 0x334db0, 0x334ef0, 0x0cb22c, 1);
DH_CACHE_SCAN("glass.gaussian-blur-filter-vtables", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", QC_VB_VTABLE & ~0xffff, 0x330000, 0x340000, 0x0ca6c8, 1);
_Static_assert(QC_GB_RENDER == 0x0ccc24 && QC_VB_RENDER == 0x0cb22c && QC_GAUSS_RENDER == 0x0ca6c8, "dh cache scan targets");
/* What of QuartzCore this file relies on, one row per build (by LC_UUID); a build with no row is refused, and `frostline doctor` says so.
 * The first row holds the numbers named above. A later build exists only in Apple's shared cache, so its offsets are the cache's own (cache_only).
 * READ for 24B8117, in that build's own code: functions and vtables by symbol; the fields from SWContext::set_destination,
 * SWContext::set_surface and Context::push_surface, which write them (dst_shift once stood here as 0x98, taken from the second buffer);
 * the key numbers by the names of the keys. They move with every build: 400 is the blur radius in the first row and another key in the next.
 * A row goes in when somebody has read that build. No row is taken over from a neighbour: a wrong number draws, or keeps from drawing, without
 * a word, and no row is refused aloud. */
struct fg_build {
    const char *build; unsigned char uuid[16]; int cache_only;
    uint32_t start, gb_render, gb_vtable, vb_render, vb_vtable, gauss_render, gauss_from /* its vtable slots: 64 KB from here */, kva_get_float;
    uint32_t ctx_output;       /* Context: the pushed output surface */
    uint32_t dst_shift;        /* Context: the top-level destination record, from +0x9e0. The picture is its first pointer; the one 8 bytes on is
                                * a second buffer, whose record would read the width and height as the place */
    uint32_t surface_shift;    /* Surface: every field from +0x28 on */
    unsigned key_bleed, key_face_saturation, key_inner_refraction_height, key_radius;
    float neutral_chan;        /* fg_tuning pm_chan_n: how the face between the dark and the light range takes its levels */
};
static const struct fg_build fg_builds[] = {
    {"23F77", {0x8b, 0xe3, 0x60, 0xdf, 0xf6, 0x8a, 0x37, 0xc7, 0x99, 0xee, 0xdd, 0xaf, 0x3d, 0xa9, 0xa9, 0x9f}, 0,
     QC_START, QC_GB_RENDER, QC_GB_VTABLE, QC_VB_RENDER, QC_VB_VTABLE, QC_GAUSS_RENDER, QC_VB_VTABLE & ~0xffff, QC_KVA_GET_FLOAT, 0x2b0, 0, 0, 333, 376, 387, 400, 1.f},
    {"24B8117", {0x67, 0xde, 0xd3, 0x36, 0xd4, 0x10, 0x3a, 0xbe, 0x88, 0x22, 0x69, 0x85, 0xe6, 0xc5, 0xd9, 0xcd}, 1,
     0x16d8ec, 0xf2a74, 0x5ed0c898, 0xef980, 0x5ed0c3a8, 0xef174, 0x5ed0c2e8, 0x59528, 0x2d0, 0x90, 8, 346, 395, 406, 426, -1.f},
    {"24B91016s", {0x13, 0xcc, 0xa5, 0x42, 0xd6, 0x2a, 0x3e, 0x4b, 0x9b, 0xab, 0x2e, 0xdf, 0x62, 0xaf, 0x64, 0xc7}, 1,   /* the folding iPhone's 27.2: the same code and the same tables (every word READ against 24B8117), the tables elsewhere in the cache */
     0x16d8ec, 0xf2a74, 0x5e62a7d8, 0xef980, 0x5e62a2e8, 0xef174, 0x5e62a228, 0x59528, 0x2d0, 0x90, 8, 346, 395, 406, 426, -1.f},
};
static const struct fg_build *fg_build_of(const unsigned char uuid[16]) {   /* NULL: nobody has read that build */
    for (size_t i = 0; i < sizeof(fg_builds) / sizeof(*fg_builds); i++) if (!memcmp(uuid, fg_builds[i].uuid, 16)) return &fg_builds[i];
    return NULL;
}
static const struct fg_build *fg_q = &fg_builds[0];
#define SF(o) ((o) + fg_q->surface_shift)
#define DST(o) ((o) + fg_q->dst_shift)

#define A_BLEED_AMOUNT (fg_q->key_bleed)
#define A_FACE_SATURATION (fg_q->key_face_saturation)
#define A_INNER_REFRACTION_HEIGHT (fg_q->key_inner_refraction_height)
#define A_RADIUS (fg_q->key_radius)
#define HINTS "/Users/runner/tmp/frostline-glass-hints.txt"   /* phase C: the app TMPDIR (the prefix has no private/tmp) */
#define HINTS_OLD "/private/tmp/frostline-glass-hints.txt"
/* lab 2 t66 (C177): DisplayHost's own diagnostic switches no longer come from files in the guest tmp (/private/tmp and
 * /Users/runner/tmp, which every app of the device can write); they are DisplayHost's environment, set by the runner only:
 *   FROSTLINE_GLASS_LENS=1             CA draws the selected-tab pill itself (phase D; was the file frostline-glass-lens-on)
 *   FROSTLINE_GLASS_VBLUR_ORIGINAL=1   run the original variableBlur (was frostline-glass-vblur-original)
 *   FROSTLINE_GLASS_GAUSS_ORIGINAL=1   let CA draw its gaussianBlur filter (lab 2 t138: drawn here by default)
 *   FROSTLINE_GLASS_NATIVE=1x | 0      native shots: t118's 1x view upsampled / no glass; unset = shaded at N px per point (t129)
 *   FROSTLINE_GLASS_DIAG=1             per-geometry call-path + surface diagnostics (phase L; was frostline-glass-diag)
 *   FROSTLINE_GLASS_DIAG_DIR=<dir>     calibration only: an absolute directory the runner owns. Then, and only then, DisplayHost
 *                                      re-reads <dir>/frostline-glass-tuning.txt on change, dumps while <dir>/frostline-glass-dump-on
 *                                      exists (into <dir>/fgdump) and x-rays once per arming of <dir>/frostline-glass-xray-on (into
 *                                      <dir>/fgxray). Inputs are opened without following a symlink; outputs are created with
 *                                      O_NOFOLLOW. Unset (the default): no tuning, dump or x-ray file is ever looked at.
 *                                      The path is DisplayHost's own, inside the device prefix (e.g. /Users/runner/tmp/fgd): a
 *                                      Linux path is not visible there. From the host the dir is
 *                                      /proc/<DisplayHost pid>/root<prefix>/Users/runner/tmp/fgd (glass-3, MEASURED lab 8). The
 *                                      dump and the x-ray also cover the native (N px per point) pass; their headers say pxpt=N.
 * Read once, at the first hint load. The app's own hint file (HINTS) stays where it is: it is the app's channel, not a switch. */
static int fg_env_on(const char *name) { const char *v = getenv(name); return v && !strcmp(v, "1"); }
static char fg_diag_dir[200];   /* FROSTLINE_GLASS_DIAG_DIR, "" = calibration files off */
static int fg_switches_read;
static void fg_read_switches(void) {
    if (fg_switches_read) return;
    fg_switches_read = 1;
    const char *d = getenv("FROSTLINE_GLASS_DIAG_DIR");
    if (d && d[0] == '/' && strlen(d) < sizeof(fg_diag_dir) - 40 && !strstr(d, "..")) snprintf(fg_diag_dir, sizeof(fg_diag_dir), "%s", d);
    if (fg_env_on("FROSTLINE_GLASS_LENS") || fg_env_on("FROSTLINE_GLASS_VBLUR_ORIGINAL") || fg_env_on("FROSTLINE_GLASS_DIAG") || fg_diag_dir[0])
        fprintf(stderr, "frostline-glass-ca switches lens=%d vblur_original=%d diag=%d diag_dir=%s\n", fg_env_on("FROSTLINE_GLASS_LENS"),
                fg_env_on("FROSTLINE_GLASS_VBLUR_ORIGINAL"), fg_env_on("FROSTLINE_GLASS_DIAG"), fg_diag_dir[0] ? "set" : "unset");
}
static int fg_diag_path(char *out, size_t n, const char *name) {   /* 0 = calibration files off */
    if (!fg_diag_dir[0]) return 0;
    return snprintf(out, n, "%s/%s", fg_diag_dir, name) < (int)n;
}
static int fg_diag_exists(const char *name) {
    char p[256]; struct stat st;
    return fg_diag_path(p, sizeof(p), name) && !lstat(p, &st) && S_ISREG(st.st_mode);
}
static FILE *fg_diag_create(const char *sub, const char *file) {   /* <dir>/<sub>/<file>, never through a symlink */
    char dir[256], p[320];
    if (!fg_diag_path(dir, sizeof(dir), sub)) return NULL;
    mkdir(dir, 0700);
    struct stat st;
    if (lstat(dir, &st) || !S_ISDIR(st.st_mode)) return NULL;
    snprintf(p, sizeof(p), "%s/%s", dir, file);
    int fd = open(p, O_WRONLY | O_CREAT | O_TRUNC | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (fd < 0) return NULL;
    FILE *f = fdopen(fd, "wb");
    if (!f) close(fd);
    return f;
}

typedef void (*gb_render_fn)(const void *, const void *, const void *, void *, float, void **, float *, const void *, const void *);
typedef void (*vb_render_fn)(const void *, const void *, const void *, void *, float, void **, float *, const void *, int,
                             const void *, const void *, const void *, float *, void **);
typedef double (*kva_get_float_fn)(const void *kva, unsigned atom, double dflt);

static gb_render_fn fg_gb_orig;
static vb_render_fn fg_vb_orig;
static vb_render_fn fg_gauss_orig;   /* L4-0089 */
static kva_get_float_fn fg_get_float;
static int fg_installed;
static uintptr_t fg_qc_base;
static int fg_diag_on, fg_diag_lines, fg_morph_log;

#define RD(T, p, off) (*(T *)((char *)(p) + (off)))

static uint64_t fg_now(void) {
    struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec;
}

/* ---- hints from the app (glass_hint.m) ---- */
/* lab 2 glass phase M: P line (glass_hint.m gh_material): the group's glassBackground inputs, read from the app's filter.
 * have = 1 when a P line followed the group's G line. */
/* fg-empty-begin (compiled by canon/stack/runner/tests/test_glass_empty.py) */
typedef struct { int have, swiftui, off;   /* off: every value of the P line is one without effect (fg_off_told) */
                 float blur, black, white, sat, fill[4], tone, clampv, face_op, in_amt, in_h, out_amt, out_h, refr_op, bleed, shadow_op, sdr_shadow, shadow_r;
                 float fill_blur, fill_light, fill_dark, fill_norm, max_luma;   /* iOS 27: BlurFill..., FaceColorMatrixMaxLumaSDR (glass_cpu.h pm_fill_*) */
                 float ring_op, ring_blur, ring_width, ring_off, ring_mask;   /* iOS 27: RingShadow... (pm_ring_*) */
                 float bo0, bo1, bd0, bd1, bscale; } fg_mat;   /* the blur's ramp, BlurOpacity0/1 at BlurDistance0/1, and the scale the app gave its backdrop */
typedef struct { float x, y, w, h; int n; float sx[FG_MAX_SHAPES], sy[FG_MAX_SHAPES], sw[FG_MAX_SHAPES], sh[FG_MAX_SHAPES]; int tinted; float sr[FG_MAX_SHAPES][4]; int scont[FG_MAX_SHAPES]; uint64_t sgrid[FG_MAX_SHAPES]; int sdfm; float M[20]; fg_mat mat; int tintm; float tint_op, Mt[20]; int ntr; float tr[FG_MAX_SHAPES][4]; float smooth; int ktint; float Mk[20]; int highlight; float highlight_curvature; fg_highlight lights[2]; } fg_hint;
/* A glass with every effect off shows its backdrop as it is. Apple's zoom transition (UIKit preferredTransition .zoom, SwiftUI
 * .navigationTransition(.zoom)) keeps one the size of the growing page over the whole movement. We shaded it like any other: 11 to 13 ms a pass
 * over the full screen and 28 to 30 when its shape had changed, twice a picture, and it got a shadow, since a shadow of 0 reads as "not
 * known" further down (MEASURED, full speed, iOS 26.5).
 * The table is that glass as the render tree carries it, one and the same set in every picture of both zooms, opening and closing. Only
 * this set is off, and the same with BleedDarkenBlend 0, which is what the glass carries in dark appearance (FG_OFF_DARKEN). An input that is not in the table, one that is missing, one that is there twice, or any other value, however small: the
 * glass is drawn as before. key: the input's atom (scene_tap_qc.h stq_fp_glass), n: how many numbers it holds (0: a name, not compared).
 * The numbers are those of iOS 26.5 (23F77) alone. In another build the same number is another input, and nobody has read its zoom: there no
 * glass is taken for an empty one, and each is drawn (docs/compatibility.md, iOS 27.2). */
typedef struct { unsigned key; const char *name; unsigned n; double v[2]; } fg_off_input;
enum { FG_OFF_DARKEN = 0x153, FG_OFF_LIMIT = 0x187, FG_OFF_FACE_FILL = 0x177, FG_OFF_SHADOW_FILL = 0x1a6 };
static const fg_off_input fg_off[] = {
    {0x14d, "BleedAmount", 1, {0}}, {0x14e, "BleedBlurRadius", 1, {0}}, {0x14f, "BleedColorMatrixBlack", 1, {0}}, {0x151, "BleedColorMatrixSaturation", 1, {1}},
    {0x152, "BleedColorMatrixWhite", 1, {1}}, {FG_OFF_DARKEN, "BleedDarkenBlend", 1, {1}}, {0x154, "BleedDistance0", 1, {0}}, {0x155, "BleedDistance1", 1, {0}},
    {0x156, "BleedHeight", 1, {0}}, {0x157, "BleedOpacity", 1, {0}}, {0x15a, "BlurDistance0", 1, {0}}, {0x15b, "BlurDistance1", 1, {0}},
    {0x15c, "BlurDistance2", 1, {0}}, {0x15d, "BlurDistance3", 1, {0}}, {0x15e, "BlurDistance4", 1, {0}}, {0x15f, "BlurOpacity0", 1, {0}},
    {0x160, "BlurOpacity1", 1, {0}}, {0x161, "BlurOpacity2", 1, {0}}, {0x162, "BlurOpacity3", 1, {0}}, {0x163, "BlurOpacity4", 1, {0}},
    {0x164, "BlurRadius", 1, {0}}, {0x166, "Clamp", 1, {1}}, {0x167, "ClampPreserveHue", 1, {0}}, {0x176, "FaceColorMatrixBlack", 1, {0}},
    {FG_OFF_FACE_FILL, "FaceColorMatrixFillColor", 5, {0}}, {0x178, "FaceColorMatrixSaturation", 1, {1}}, {0x179, "FaceColorMatrixWhite", 1, {1}},
    {0x17a, "FaceOpacity", 1, {0}}, {0x182, "InnerRefractionAmount", 1, {0}}, {0x183, "InnerRefractionHeight", 1, {0}},
    {FG_OFF_LIMIT, "MaxHeadroom", 1, {1}}, {0x18b, "OuterRefractionAmount", 1, {0}}, {0x18c, "OuterRefractionHeight", 1, {0}},
    {0x195, "RefractionDistance0", 1, {0}}, {0x196, "RefractionDistance1", 1, {0}}, {0x199, "RefractionOpacity", 1, {0}},
    {0x19b, "SDRGradientDistance0", 1, {0}}, {0x19c, "SDRGradientDistance1", 1, {0}}, {0x19d, "SDRHoldingToneEnabled", 1, {0}},
    {0x19e, "SDRHoldingToneWhite", 1, {1}}, {0x19f, "SDRShadowOpacity", 1, {0}}, {0x1a1, "ShadowAmount", 1, {0}}, {0x1a2, "ShadowBlurRadius", 1, {0}},
    {0x1a5, "ShadowColorMatrixBlack", 1, {0}}, {FG_OFF_SHADOW_FILL, "ShadowColorMatrixFillColor", 5, {0}}, {0x1a7, "ShadowColorMatrixSaturation", 1, {1}},
    {0x1a8, "ShadowColorMatrixWhite", 1, {1}}, {0x1a9, "ShadowDistanceOffset", 1, {0}}, {0x1aa, "ShadowHeight", 1, {0}}, {0x1ab, "ShadowOffset", 2, {0, 8}},
    {0x1ac, "ShadowOpacity", 1, {0}}, {0x1ad, "ShadowRadius", 1, {0}}, {0x1ae, "ShadowVibrancyContribution", 1, {0}}, {0x1af, "SourceSublayerName", 0, {0}}};
enum { FG_OFF_N = sizeof(fg_off) / sizeof(fg_off[0]) };
_Static_assert(FG_OFF_N < 64, "one bit an input");
static int fg_off_same(const fg_off_input *t, const double *v) {
    if (t->n == 5) return v[3] == 0;                 /* a colour: clear, whatever its red, green and blue */
    if (t->key == FG_OFF_DARKEN) return v[0] == 1 || v[0] == 0;   /* light and dark: how the edge glow blends, of which there is none (opacity, amount and height 0) */
    if (t->key == FG_OFF_LIMIT) return v[0] >= 1;    /* a limit for what is brighter than white; below 1 it would darken */
    return v[0] == t->v[0] && (t->n < 2 || v[1] == t->v[1]);
}
/* the inputs as the render tree has them for this very picture, animations included: a KeyValueArray (count +0x10, items +0x18) of KeyValue
 * objects (key +0x10, value +0x18), each value a Vector (count +0x10, f64 +0x18) */
static int fg_off_now(const char *kva) {
    uint32_t n = kva ? RD(uint32_t, kva, 0x10) : 0; uint64_t seen = 0;
    if (fg_q != &fg_builds[0] || !n || n > FG_OFF_N) return 0;
    for (uint32_t i = 0; i < n; i++) {
        const char *it = RD(char *, kva, 0x18 + 8 * (size_t)i), *v = it ? RD(char *, it, 0x18) : NULL; unsigned k = 0;
        while (it && k < FG_OFF_N && fg_off[k].key != RD(uint32_t, it, 0x10)) k++;
        if (!v || k == FG_OFF_N || (seen >> k & 1)) return 0;
        seen |= 1ull << k;
        if (fg_off[k].n && (RD(uint32_t, v, 0x10) != fg_off[k].n || !fg_off_same(&fg_off[k], &RD(double, v, 0x18)))) return 0;
    }
    for (unsigned k = 0; k < FG_OFF_N; k++) if (!(seen >> k & 1) && fg_off[k].key != FG_OFF_SHADOW_FILL) return 0;   /* that one the zoom's glass does not carry */
    return 1;
}
/* one word of the app's P line: the value the input has, or is on its way to */
static int fg_off_told(const char *name, const char *text) {
    for (unsigned k = 0; k < FG_OFF_N; k++) {
        double v[5] = {0}; unsigned n = 0; char *end;
        if (strcmp(fg_off[k].name, name)) continue;
        for (; n < 5; text = end + 1) { v[n++] = strtod(text, &end); if (end == text) return 0; if (*end != ',') break; }
        return (n == fg_off[k].n || (fg_off[k].n == 5 && n == 4)) && fg_off_same(&fg_off[k], v);
    }
    return !strcmp(name, "src");   /* who made it; not an input */
}
static int fg_empty_glass(const fg_hint *g, const char *kva) {
    if (!g->mat.have || !g->mat.off || g->tinted || g->tintm || g->ktint) return 0;
    if (!g->highlight || g->lights[0].color[3] != 0 || g->lights[1].color[3] != 0) return 0;   /* no H line: its highlight is not known */
    return fg_off_now(kva);
}
/* fg-empty-end */
static int fg_style;   /* lab 2 glass phase K: hint "A" line, the app's userInterfaceStyle (1 light, 2 dark, 0 unknown) */
typedef struct { float x, y, w, h, radius; } fg_vhint;
static fg_hint fg_hints[24]; static int fg_nhints;
static fg_vhint fg_vhints[8]; static int fg_nvhints;
static fg_vhint fg_lenses[4]; static int fg_nlenses; static int fg_lens_off, fg_vb_original, fg_gauss_original;
static uint64_t fg_hint_checked; static long fg_hint_mtime_ns; static long fg_hint_size;
/* lab 2 C174: view services (the document picker) write their own hints, frostline-glass-hints-vs-<pid>.txt (glass_hint.m built
 * into FrostlineHostedTree.dylib); their windows are full screen at 0,0, so the shapes are in the same screen points. Files of
 * exited services are skipped.
 * lab 2 t65 (security review 4.35 F11): the directory is the guest tmp the app can write, so a file is merged only when
 *  - its first line is "W <token>", the token this DisplayHost's launcher gave its view-service jobs only (launcher.c
 *    cv_glass_vs_token; an app never receives it);
 *  - its pid is a live process other than pid 1 and DisplayHost itself;
 *  - it is a regular file with one link, at most 64 KB, opened without following a symlink (and read from that descriptor).
 * Services get their own slots (8 groups, 2 variable blurs, 2 lenses, parsed first), so the app's file cannot crowd them out.
 * The opt-out is DisplayHost's environment, FROSTLINE_GLASS_VS_HINTS=0 (the runner's), no longer a file in the guest tmp;
 * FROSTLINE_HOSTED_GLASS=0 still leaves the services without the hinter. */
#define VS_HINTS_DIR "/Users/runner/tmp"
#define VS_HINTS_PREFIX "frostline-glass-hints-vs-"
#define FG_VS_MAX 4
extern const char *cv_glass_vs_token(void);   /* launcher.c (same DisplayHost image) */
static int fg_hint_nvs;
/* lab 3 v177 (whole-stack review of #1104): view-service hint files merged by the last parse. Their liveness is checked here, not
 * announced by a file event, so DisplayHost's rest beat stays at 1 s while any is merged (genuine_ca_output.m cvRestInputsQuiet). */
__attribute__((visibility("default"))) int cv_glass_hint_services(void);
int cv_glass_hint_services(void) { return __atomic_load_n(&fg_hint_nvs, __ATOMIC_RELAXED); }
static FILE *fg_open_nofollow(const char *path) {   /* t65: the app's hint file too, never through a symlink */
    int fd = open(path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK);
    if (fd < 0) return NULL;
    struct stat st;
    FILE *f = fstat(fd, &st) || !S_ISREG(st.st_mode) || st.st_size > 262144 ? NULL : fdopen(fd, "r");
    if (!f) close(fd);
    return f;
}
/* np1 2a: the distance grids the hints name (sdf_grid_cache.h), loaded when a hint is parsed and looked up when a shape is drawn */
static fg_grid_cache fg_gcache;
static const fg_grid *fg_grid_find(uint64_t id) { return fg_grid_cache_find(&fg_gcache, id); }
static void fg_grid_load(uint64_t id) {
    static const char *const dirs[] = {"/Users/runner/tmp", "/private/tmp"};
    int why = fg_grid_cache_load(&fg_gcache, id, dirs, 2);
    static int nlog; if (why < 0 && nlog++ < 16) fprintf(stderr, "frostline-glass sdf grid %016llx refused (%d): the shape stays a capsule\n", (unsigned long long)id, why);
}
static void fg_vs_reject(const char *name, const char *why) {   /* t65: evidence, the first 16 only */
    static int n;
    if (n++ < 16) fprintf(stderr, "frostline-glass vs-hints refused file=%.80s why=%s\n", name, why);
}
static int fg_vs_files(FILE *out[], fg_hint_sig *sig) {
    const char *off = getenv("FROSTLINE_GLASS_VS_HINTS");
    if (off && !strcmp(off, "0")) return 0;
    const char *tok = cv_glass_vs_token();
    if (!tok || strlen(tok) < 16) return 0;
    char want[96]; snprintf(want, sizeof(want), "W %s\n", tok);
    DIR *d = opendir(VS_HINTS_DIR);
    if (!d) return 0;
    struct dirent *e; int k = 0; size_t pl = strlen(VS_HINTS_PREFIX);
    while ((e = readdir(d)) && k < FG_VS_MAX) {
        if (strncmp(e->d_name, VS_HINTS_PREFIX, pl)) continue;
        int pid = atoi(e->d_name + pl);
        if (pid <= 1 || pid == (int)getpid()) { fg_vs_reject(e->d_name, "pid"); continue; }
        if (kill(pid, 0) != 0 && errno == ESRCH) continue;   /* an exited service's last file: normal */
        char path[160]; snprintf(path, sizeof(path), VS_HINTS_DIR "/%s", e->d_name);
        int fd = open(path, O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK);
        if (fd < 0) { fg_vs_reject(e->d_name, errno == ELOOP ? "symlink" : "open"); continue; }
        struct stat st;
        if (fstat(fd, &st) || !S_ISREG(st.st_mode) || st.st_nlink != 1 || st.st_size > 65536) { fg_vs_reject(e->d_name, "not-a-plain-file"); close(fd); continue; }
        FILE *f = fdopen(fd, "r");
        if (!f) { close(fd); continue; }
        char first[96];
        if (!fgets(first, sizeof(first), f) || strcmp(first, want)) { fg_vs_reject(e->d_name, "no-token"); fclose(f); continue; }
        fg_hint_sig_add(sig, (unsigned long)st.st_mtimespec.tv_sec * 1000000000ul + (unsigned long)st.st_mtimespec.tv_nsec + (unsigned long)pid,
                        (long)st.st_size, (unsigned long)st.st_dev, (unsigned long)st.st_ino);   /* lab 3 v174: identity too */
        out[k++] = f;
    }
    closedir(d);
    return k;
}

static fg_tuning fg_tune;
static int fg_tune_ready;
static void fg_tune_start(void) { fg_default_tuning(&fg_tune); fg_tune.pm_chan_n = fg_q->neutral_chan; fg_tune_ready = 1; }
static long fg_tune_mtime_ns;
static int fg_dump_on;
static int fg_xray_on, fg_xray_seq; static unsigned fg_xray_done;

/* lab 4 L4-0086: what DisplayHost's (opt-in) damage path must know about the glass drawn here. Glass and variable-blur output
 * depends on pixels outside the layer's own damage and the glass face eases its luma over 250 ms with no commit. Every element
 * drawn is recorded with its device rect and whether its face is still easing; frostline_glass_rects() hands the recent ones
 * (seen within 10 s) to the damage path. */
/* lab 4 L4-0089: each element is recorded with its SAMPLE area (the backdrop CA captured for it and every pixel the CPU path reads),
 * not its shape; entries are dropped when a render whose region contained them did not draw them (frostline_glass_render_begin). */
typedef struct { float x, y, w, h; uint64_t seen; uint32_t gen; int anim; } fg_grect;
#define FG_NGRECTS 64
static fg_grect fg_grects[FG_NGRECTS];
static uint32_t fg_rgen;                 /* render serial (frostline_glass_render_begin) */
/* lab 2 t139 (MEASURED, Wikipedia article search field and Settings nav bar, presented containers): CA can run the same glassBackground
 * twice in one render into the same output, and the glass's own content (field icon, text, clear button: the _UIMultiLayer sibling at
 * z 0) is drawn between the two passes (100 of 100 repeats changed the pixels in between). The second pass then shaded that content:
 * blurred, lifted text over the glass. A repeat of the same glass (same render, output, shape rect and h) over pixels drawn since the
 * first pass is not drawn. Tuning key "repeat 1" (calibration dir only) draws repeats again, for A/B. */
typedef struct { uint32_t gen; uintptr_t o; uint8_t *px; long st; int x0, y0, rx, ry, rw, rh; float H; uint32_t after; int on; } fg_once_t;
static fg_once_t fg_once_last; static float fg_repeat_draw;
static uint32_t fg_rect_sum(const uint8_t *px, long st, int x0, int y0, int rx, int ry, int rw, int rh) {
    uint32_t h = 2166136261u;
    for (int y = ry; y < ry + rh; y++) {
        const uint32_t *r = (const uint32_t *)(px + (long)(y - y0) * st + (long)(rx - x0) * 4);
        for (int x = 0; x < rw; x++) h = (h ^ r[x]) * 16777619u;
    }
    return h;
}
static void fg_once_fin(fg_once_t *x) { if (x->on) { x->after = fg_rect_sum(x->px, x->st, x->x0, x->y0, x->rx, x->ry, x->rw, x->rh); fg_once_last = *x; } }
static int32_t fg_rregion[4];            /* that render's region, device pixels; w = 0: none announced yet */
static void fg_note(float x, float y, float w, float h, int anim, uint64_t now) {
    if (w <= 0 || h <= 0) return;
    int best = -1, oldest = 0;
    for (int i = 0; i < FG_NGRECTS; i++) {
        fg_grect *g = &fg_grects[i];
        if (g->seen && fabsf(g->x - x) < 4 && fabsf(g->y - y) < 4 && fabsf(g->w - w) < 4 && fabsf(g->h - h) < 4) { best = i; break; }
        if (fg_grects[oldest].seen && (!g->seen || g->seen < fg_grects[oldest].seen)) oldest = i;
    }
    if (best < 0)
        for (int i = 0; i < FG_NGRECTS; i++) {
            fg_grect *g = &fg_grects[i];
            if (g->seen && x >= g->x - 0.5f && y >= g->y - 0.5f && x + w <= g->x + g->w + 0.5f && y + h <= g->y + g->h + 0.5f) {
                g->anim = g->gen == fg_rgen ? (g->anim | anim) : anim; g->seen = now; g->gen = fg_rgen; return;
            }
        }
    if (best < 0) best = oldest;
    fg_grects[best] = (fg_grect){x, y, w, h, now, fg_rgen, anim};
}
__attribute__((visibility("default"))) int frostline_glass_rects(int32_t *out, int max) {
    uint64_t now = fg_now(); int n = 0;
    for (int i = 0; i < FG_NGRECTS && n < max; i++) {
        fg_grect *g = &fg_grects[i];
        if (!g->seen || g->w <= 0 || g->h <= 0 || (!fg_rgen && now - g->seen > 10000000000ull)) continue;
        out[n * 5] = (int32_t)floorf(g->x); out[n * 5 + 1] = (int32_t)floorf(g->y);
        out[n * 5 + 2] = (int32_t)ceilf(g->x + g->w) - out[n * 5]; out[n * 5 + 3] = (int32_t)ceilf(g->y + g->h) - out[n * 5 + 1];
        out[n * 5 + 4] = g->anim; n++;
    }
    return n;
}
__attribute__((visibility("default"))) void frostline_glass_render_begin(const int32_t *region, int32_t tw, int32_t th) {
    if (fg_rregion[2] > 0 && fg_rregion[3] > 0)
        for (int i = 0; i < FG_NGRECTS; i++) {
            fg_grect *g = &fg_grects[i];
            if (!g->seen || g->gen == fg_rgen) continue;
            float x0 = fmaxf(g->x, 0), y0 = fmaxf(g->y, 0), x1 = fminf(g->x + g->w, (float)tw), y1 = fminf(g->y + g->h, (float)th);
            if (x1 <= x0 || y1 <= y0 || (x0 >= fg_rregion[0] && y0 >= fg_rregion[1] && x1 <= fg_rregion[0] + fg_rregion[2] && y1 <= fg_rregion[1] + fg_rregion[3]))
                memset(g, 0, sizeof(*g));
        }
    fg_rgen++;
    if (region) memcpy(fg_rregion, region, sizeof(fg_rregion)); else memset(fg_rregion, 0, sizeof(fg_rregion));
}
/* what the last render drew of each glass, layer by layer (glass_said.h). A pass notes itself on every return; one that says nothing left the
 * glass as the plain backdrop */
static fg_said_table fg_said_all; static int fg_said_on;
static void fg_said_fin(fg_said *s) { if (fg_said_on) fg_said_note(&fg_said_all, s); }
static void fg_said_fill(fg_said *s, const fg_shape *sh, const fg_shape *ts, const float *tint_m, float tint_op, float luma, float luma_to) {
    s->drawn = 1; s->n = sh->n; s->flat = sh->flat; s->hh = sh->hh; s->smooth = sh->smooth; s->odd = (sh->sdfm ? 4 : 0) | (sh->highlight ? 8 : 0);
    for (int q = 0; q < sh->n && q < FG_SAID_SHAPES; q++) {
        const float v[9] = {sh->x[q], sh->y[q], sh->w[q], sh->h[q], sh->cr[q][0], sh->cr[q][1], sh->cr[q][2], sh->cr[q][3], sh->ccont[q]};
        memcpy(s->shape[q], v, sizeof v); if (sh->grid[q]) s->odd |= 1;
        for (int i = 0; ts && i < ts->n; i++) if (ts->x[i] == sh->x[q] && ts->y[i] == sh->y[q] && ts->w[i] == sh->w[q] && ts->h[i] == sh->h[q]) s->tinted |= 1u << q;
    }
    if ((s->has_cap = sh->cap)) { const float c[4] = {sh->capx, sh->capy, sh->capw, sh->caph}; memcpy(s->cap, c, sizeof c); }
    const float f[FG_SAID_FACE] = {sh->pm_black, sh->pm_white, sh->pm_sat, sh->pm_fill[0], sh->pm_fill[1], sh->pm_fill[2], sh->pm_fill[3], sh->pm_blur,
                                   sh->pm_refr, sh->pm_in_amt, sh->pm_in_h, sh->pm_shadow, sh->pm_shadow_r, sh->pm_tone};
    memcpy(s->face, f, sizeof f); s->clamp = sh->pm_clamp;
    if (!sh->pm) {   /* no material known (a sheet that goes): the regular glass of the scene's appearance, as fg_material and fg_render take it */
        const int light = sh->style == 1; const float c = light ? 1 : 0;
        const float d[FG_SAID_FACE] = {light ? 0.85f : 0.10f, light ? 1.03f : 0.45f, sh->saturation, c, c, c, sh->fill_alpha > 0 ? 0.25f : 0, 0.027f * sh->hh, 0.3f,
                                       sh->pm_in_amt, sh->pm_in_h, sh->pm_shadow, sh->pm_shadow_r, 0};
        memcpy(s->face, d, sizeof d); s->clamp = 0; }
    if ((s->has_tint = ts != NULL)) { memcpy(s->tint, tint_m, 20 * sizeof(float)); s->tint[20] = tint_op; }
    s->luma = luma; s->luma_to = luma_to;
}
/* the table, for a reader built with the same layout of it; NULL: this phone does not know whose glass it draws */
__attribute__((visibility("default"))) const fg_said_table *frostline_glass_said(unsigned size) { return fg_said_on && size == sizeof(fg_said) ? &fg_said_all : NULL; }
/* sample-area accumulator (device pixels); canon: a cleanup-scoped one (fg_area_scope) notes itself on every return */
typedef struct { float x0, y0, x1, y1; int anim; uint64_t now; } fg_area;
static void fg_area_add(fg_area *a, float x, float y, float w, float h) {
    if (w <= 0 || h <= 0) return;
    if (a->x1 <= a->x0) { a->x0 = x; a->y0 = y; a->x1 = x + w; a->y1 = y + h; return; }
    a->x0 = fminf(a->x0, x); a->y0 = fminf(a->y0, y); a->x1 = fmaxf(a->x1, x + w); a->y1 = fmaxf(a->y1, y + h);
}
static void fg_area_capture(fg_area *a, const void *s0, float scale) {
    fg_area_add(a, RD(int, s0, SF(0x30)) / scale, RD(int, s0, SF(0x34)) / scale, RD(int, s0, SF(0x28)) / scale, RD(int, s0, SF(0x2c)) / scale);
}
static void fg_area_note(const fg_area *a, int anim, uint64_t now) {
    if (a->x1 > a->x0 && a->y1 > a->y0) fg_note(a->x0, a->y0, a->x1 - a->x0, a->y1 - a->y0, anim, now);
}
static void fg_area_fin(fg_area *a) { fg_area_note(a, a->anim, a->now); }
#define fg_area_scope fg_area __attribute__((cleanup(fg_area_fin)))

typedef struct { uint8_t *px; long st; int x0, y0, w, h; } fg_dst;
/* Phase D (RE glass-composite-re.md, MEASURED: Context::push_surface 0x9b20c stores the pushed target at ctx+0x2b0):
 * the filter output is *(Surface **)(ctx+0x2b0) (null -> the top-level destination record at ctx+0x9e0). Surface:
 * origin +0x30, logical size +0x38, row bytes +0x98, pixels +0xa0; same pixel space as the inputs (backdrop scale).
 * When it holds nothing under the glass (fresh intermediate) it is seeded from surfaces[0]; inputs are never written.
 * cap_r: the input's px per output px (1: one space; scale / N for a native render-space pass, which is seeded only from the
 * push stack: its capture is in another pixel space, so it is never copied in). */
static int fg_out_dest(void *ctx, void *s0, fg_dst *d, int *seeded, int gx, int gy, int always_seed, float cap_r) {
    uintptr_t o = RD(uintptr_t, ctx, fg_q->ctx_output);
    *seeded = 0;
    if (o) {
        d->px = RD(uint8_t *, o, SF(0xa0)); d->st = RD(long, o, SF(0x98));
        d->x0 = RD(int, o, SF(0x30)); d->y0 = RD(int, o, SF(0x34)); d->w = RD(int, o, SF(0x38)); d->h = RD(int, o, SF(0x3c));
    } else {
        d->px = RD(uint8_t *, ctx, DST(0x9e0)); d->st = RD(long, ctx, DST(0x9f0));
        d->x0 = RD(int, ctx, DST(0xa08)); d->y0 = RD(int, ctx, DST(0xa0c)); d->w = RD(int, ctx, DST(0xa10)); d->h = RD(int, ctx, DST(0xa14));
    }
    if (!d->px || d->w <= 0 || d->h <= 0 || d->w > 8192 || d->h > 8192 || d->st < (long)d->w * 4) return 0;
    uint8_t *sp = RD(uint8_t *, s0, SF(0xa0));
    if (sp == d->px || gx < 0) return o ? 1 : 2;   /* gx < 0: the output only, no seeding (phase L: seeded after the match) */
    int sx = RD(int, s0, SF(0x30)), sy = RD(int, s0, SF(0x34)), sw = RD(int, s0, SF(0x28)), sh = RD(int, s0, SF(0x2c));
    int cx = sx + sw / 2 - d->x0, cy = sy + sh / 2 - d->y0;
    if (gx > 0 || gy > 0) { cx = gx - d->x0; cy = gy - d->y0; }   /* phase L: test at the matched glass centre */
    /* lab 4 L4-0086: a pooled intermediate can hold an earlier frame's pixels, so "non-clear centre" is not "already holds
     * the backdrop": the variable blur, whose output depends only on its input, always seeds (always_seed) */
    if (!always_seed && cx >= 0 && cy >= 0 && cx < d->w && cy < d->h && d->px[(long)cy * d->st + (long)cx * 4 + 3] != 0) return o ? 1 : 2;
    long sst = RD(long, s0, SF(0x98));
    /* lab 2 glass phase L (MEASURED, frostline-glass-diag): a glass whose layer sits in an offscreen layer image (the
     * action sheet's _UIPopoverShapeLayerChromeView has a mask, so CA renders its subtree into an intermediate pushed on
     * top of the frame) gets a capture taken from that intermediate: render_layers +0x1bc calls capture_backdrop on the
     * current (empty) target. The content beneath it is in the surfaces below on CA's push stack (Context::push_surface
     * links the previous ctx+0x2b0 at surface+0x8). When neither the output nor the capture holds anything at the glass,
     * the output is composited over the nearest such surface that does (d = d + P (1 - d.a)), which is what CA samples. */
    if (o && fg_capture_clear_at(sp, sst, sx, sy, sw, sh, cx + d->x0, cy + d->y0, cap_r)) {
        uintptr_t p = RD(uintptr_t, o, 0x8);
        /* lab 2 t149 (#750's black pill, MEASURED Yattee 02-tab-2, frostline-glass-ca gself diag): with always_seed the output is a
         * pooled intermediate that still holds this filter's previous output (call n's output pixels = call n-1's result, opaque), so
         * compositing the surface below UNDER it let nothing through and the gaussian + the pill's colour matrix (1.185 gain, -0.2
         * bias) ran on its own last result each frame: 230 -> 208 -> 183 -> 155 -> ... -> 0,0,0,255. The output depends only on the
         * input: clear it first, then the surface below is what it is seeded with. */
        if (always_seed)
            for (int y = 0; y < d->h; y++) memset(d->px + (long)y * d->st, 0, (size_t)d->w * 4);
        for (int depth = 1; depth <= 8; depth++) {
            uint8_t *pp; long pst; int px0, py0, pw, ph;
            if (p) { pp = RD(uint8_t *, p, SF(0xa0)); pst = RD(long, p, SF(0x98)); px0 = RD(int, p, SF(0x30)); py0 = RD(int, p, SF(0x34)); pw = RD(int, p, SF(0x38)); ph = RD(int, p, SF(0x3c)); }
            else { pp = RD(uint8_t *, ctx, DST(0x9e0)); pst = RD(long, ctx, DST(0x9f0)); px0 = RD(int, ctx, DST(0xa08)); py0 = RD(int, ctx, DST(0xa0c)); pw = RD(int, ctx, DST(0xa10)); ph = RD(int, ctx, DST(0xa14)); }
            int qx = cx + d->x0 - px0, qy = cy + d->y0 - py0;
            if (pp && pp != d->px && pw > 0 && ph > 0 && pw <= 8192 && ph <= 8192 && pst >= (long)pw * 4 && qx >= 0 && qy >= 0 && qx < pw && qy < ph &&
                pp[(long)qy * pst + (long)qx * 4 + 3] != 0) {
                fg_composite_over(d->px, d->st, d->x0, d->y0, d->w, d->h, pp, pst, px0, py0, pw, ph);
                *seeded = 2 + depth;
                return 1;
            }
            if (!p) break;
            p = RD(uintptr_t, p, 0x8);
        }
    }
    if (fabsf(cap_r - 1.f) > 0.01f) return o ? 1 : 2;   /* 2b: a capture in another pixel space is never copied in */
    for (int y = sy; y < sy + sh; y++) {
        if (y < d->y0 || y >= d->y0 + d->h) continue;
        for (int x = sx; x < sx + sw; x++) {
            if (x < d->x0 || x >= d->x0 + d->w) continue;
            memcpy(d->px + (long)(y - d->y0) * d->st + (long)(x - d->x0) * 4, sp + (long)(y - sy) * sst + (long)(x - sx) * 4, 4);
        }
    }
    *seeded = 1;
    return o ? 1 : 2;
}

/* One axis of the pixel asked "does the output already hold the page?": the centre of the glass a..b (points, s px each), or of the part
 * of it on the output's pixels o..o+n-1 when an edge cuts it. 0: no part of the glass is there (a pixel is always >= 1). */
static int fg_seed_axis(float a, float b, float s, int o, int n) {
    float lo = a * s, hi = b * s, first = (float)(o > 1 ? o : 1), end = (float)(o + n);
    if (end <= first || hi <= first || lo >= end) return 0;
    int c = (int)lrintf(lo >= o && hi <= end ? (a + b) / 2 * s : (fmaxf(lo, first) + fminf(hi, end)) / 2);
    return c < (int)first ? (int)first : c >= o + n ? o + n - 1 : c;
}
/* The output of a glass at u = x0, y0, x1, y1 (points), seeded when it holds nothing under that glass. A sheet or keyboard sliding off the
 * screen has its centre past the frame's edge: asked there, the frame counted as an empty intermediate and the capture was copied over
 * it, clear pixels included (a full-width black block behind the glass). A glass with no part on the output seeds nothing. */
static int fg_glass_dest(void *ctx, void *s0, fg_dst *d, int *seeded, const float u[4], float scale) {
    int dk = fg_out_dest(ctx, s0, d, seeded, -1, -1, 0, 1.f);
    if (!dk) return 0;
    int gx = fg_seed_axis(u[0], u[2], scale, d->x0, d->w), gy = fg_seed_axis(u[1], u[3], scale, d->y0, d->h);
    return gx && gy ? fg_out_dest(ctx, s0, d, seeded, gx, gy, 0, 1.f) : dk;
}

/* backdrop scale k < 1 (fallback when the app-side scale lift did not apply): nearest-upsample the destination to
 * device pixels, render there, box-downsample back. Correct placement, low resolution. */
static uint8_t *fg_up; static size_t fg_up_cap;
static int fg_upsample(const fg_dst *d, int k, uint8_t **out, long *ost) {
    int W = d->w * k, H = d->h * k; size_t need = (size_t)W * H * 4;
    if (need > fg_up_cap) { free(fg_up); fg_up = malloc(need); fg_up_cap = fg_up ? need : 0; }
    if (!fg_up || fg_up_cap < need) return 0;
    for (int y = 0; y < H; y++) {
        const uint32_t *s = (const uint32_t *)(d->px + (long)(y / k) * d->st); uint32_t *o = (uint32_t *)(fg_up + (size_t)y * W * 4);
        for (int x = 0; x < W; x++) o[x] = s[x / k];
    }
    *out = fg_up; *ost = (long)W * 4;
    return 1;
}
static void fg_downsample(const fg_dst *d, int k) {
    int W = d->w * k; int n = k * k;
    for (int y = 0; y < d->h; y++) for (int x = 0; x < d->w; x++) {
        unsigned a[4] = {0, 0, 0, 0};
        for (int j = 0; j < k; j++) { const uint8_t *s = fg_up + ((size_t)(y * k + j) * W + (size_t)x * k) * 4; for (int i = 0; i < k; i++) for (int c = 0; c < 4; c++) a[c] += s[i * 4 + c]; }
        uint8_t *o = d->px + (long)y * d->st + (long)x * 4;
        for (int c = 0; c < 4; c++) o[c] = (uint8_t)((a[c] + n / 2) / n);
    }
}
static int fg_dest_log, fg_space_log;
/* lab 2 t118: backdrop scale N > 1. `frostline screenshot --native` (lab 3 v126) renders the root at N = 2 or 3, so the glass filter
 * is handed N px per point, and every glass pass here works in points (1 px = 1 pt, as each presented 1x frame): it returned
 * untouched and native shots had no glass shading. The destination under the capture box is box-downsampled to that 1x view, the
 * passes run there unchanged, and the result is written back at N: inside the glass shapes (coverage from the shapes' SDF at N, so
 * the edges stay sharp) the bilinear-upsampled shaded pixels; outside them only the upsampled change (shadow, outer refraction), so
 * the page around stays native. The 1x frames never take this path. Off: FROSTLINE_GLASS_NATIVE=0 (the old untouched output). */
/* The native render's own scale: CA hands the filter backdrop scale 1 there with the surfaces in N px (MEASURED t118 sc: coarse
 * 73,2383 1060x166 for the 1206x2622 output), so the points/pixels factor is offsets[0] x N. genuine_ca_output.m sets N around
 * renderNativeShot's render and back to 1 after; every presented frame renders at 1. */
static int fg_render_n = 1;
__attribute__((visibility("default"))) void frostline_glass_render_scale(int n) { fg_render_n = n >= 1 && n <= 3 ? n : 1; }
static uint8_t *fg_nx1, *fg_nxo; static size_t fg_nx_cap; static int fg_nx_log;
static int fg_nx_off(void) { const char *v = getenv("FROSTLINE_GLASS_NATIVE"); return v && !strcmp(v, "0"); }
/* lab 2 t129: the native render shades the glass at its own N px per point (fg_pxpt), straight into the output: rims, the specular
 * highlight and the AA edge are one device pixel wide, as on the device. FROSTLINE_GLASS_NATIVE=1x restores t118's 1x view
 * upsampled into the shapes (soft rims at 3x), for comparison. */
static int fg_nx_legacy(void) { const char *v = getenv("FROSTLINE_GLASS_NATIVE"); return v && !strcmp(v, "1x"); }
/* the native render's own state: the slot's luma (held, as the presented frames measured it) without touching the slot's tile cache */
static fg_state fg_nx_st;
/* d (n px per point; n in (1, 3], 1.5 for a 0.5 backdrop at 3x) -> fg_nx1 at 1x covering d; *x0,*y0,*w,*h: its rect in 1x px.
 * Each 1x pixel is the mean of the device pixels whose centres fall in it (the nearest one when none does). fg_nxo keeps the
 * unshaded copy. */
static int fg_nx_down(const fg_dst *d, float n, int *x0, int *y0, int *w, int *h) {
    int ax = (int)floorf(d->x0 / n), ay = (int)floorf(d->y0 / n);
    int bx = (int)ceilf((d->x0 + d->w) / n), by = (int)ceilf((d->y0 + d->h) / n);
    int W = bx - ax, H = by - ay; size_t need = (size_t)W * H * 4;
    if (W <= 0 || H <= 0) return 0;
    if (need > fg_nx_cap) { free(fg_nx1); free(fg_nxo); fg_nx1 = malloc(need); fg_nxo = malloc(need); fg_nx_cap = fg_nx1 && fg_nxo ? need : 0; }
    if (!fg_nx_cap) return 0;
    for (int Y = 0; Y < H; Y++) for (int X = 0; X < W; X++) {
        unsigned a[4] = {0, 0, 0, 0}, c = 0;
        int ya = (int)ceilf((ay + Y) * n - 0.5f), yb = (int)ceilf((ay + Y + 1) * n - 0.5f), xa = (int)ceilf((ax + X) * n - 0.5f), xb = (int)ceilf((ax + X + 1) * n - 0.5f);
        if (yb <= ya) { ya = (int)floorf((ay + Y + 0.5f) * n); yb = ya + 1; }
        if (xb <= xa) { xa = (int)floorf((ax + X + 0.5f) * n); xb = xa + 1; }
        for (int yy = ya; yy < yb; yy++) { int y = yy - d->y0; if (y < 0 || y >= d->h) continue;
            for (int xx = xa; xx < xb; xx++) { int x = xx - d->x0; if (x < 0 || x >= d->w) continue;
                const uint8_t *q = d->px + (long)y * d->st + (long)x * 4; a[0] += q[0]; a[1] += q[1]; a[2] += q[2]; a[3] += q[3]; c++; } }
        uint8_t *o = fg_nx1 + ((size_t)Y * W + X) * 4;
        for (int k = 0; k < 4; k++) o[k] = c ? (uint8_t)((a[k] + c / 2) / c) : 0;
    }
    memcpy(fg_nxo, fg_nx1, need);
    *x0 = ax; *y0 = ay; *w = W; *h = H;
    return 1;
}
static void fg_nx_up(const fg_dst *d, float n, int x0, int y0, int W, int H, const fg_shape *sh) {
    /* the 1x pixels the passes changed bound the work */
    int cx0 = W, cy0 = H, cx1 = -1, cy1 = -1;
    for (int Y = 0; Y < H; Y++) { const uint32_t *r = (const uint32_t *)(fg_nx1 + (size_t)Y * W * 4), *o = (const uint32_t *)(fg_nxo + (size_t)Y * W * 4);
        for (int X = 0; X < W; X++) if (r[X] != o[X]) { if (X < cx0) cx0 = X; if (X > cx1) cx1 = X; if (Y < cy0) cy0 = Y; if (Y > cy1) cy1 = Y; } }
    if (cx1 < 0) return;
    int px0 = (int)floorf((x0 + cx0 - 1) * n) - d->x0, py0 = (int)floorf((y0 + cy0 - 1) * n) - d->y0;
    int px1 = (int)ceilf((x0 + cx1 + 2) * n) - d->x0, py1 = (int)ceilf((y0 + cy1 + 2) * n) - d->y0;
    if (px0 < 0) px0 = 0; if (py0 < 0) py0 = 0; if (px1 > d->w) px1 = d->w; if (py1 > d->h) py1 = d->h;
    for (int y = py0; y < py1; y++) {
        float fy = (y + d->y0 + 0.5f) / n - 0.5f - y0; int Y0 = (int)floorf(fy); float wy = fy - Y0; int Y1 = Y0 + 1;
        if (Y0 < 0) Y0 = 0; if (Y1 < 0) Y1 = 0; if (Y0 >= H) Y0 = H - 1; if (Y1 >= H) Y1 = H - 1;
        uint8_t *row = d->px + (long)y * d->st;
        for (int x = px0; x < px1; x++) {
            float fx = (x + d->x0 + 0.5f) / n - 0.5f - x0; int X0 = (int)floorf(fx); float wx = fx - X0; int X1 = X0 + 1;
            if (X0 < 0) X0 = 0; if (X1 < 0) X1 = 0; if (X0 >= W) X0 = W - 1; if (X1 >= W) X1 = W - 1;
            const uint8_t *r00 = fg_nx1 + ((size_t)Y0 * W + X0) * 4, *r01 = fg_nx1 + ((size_t)Y0 * W + X1) * 4, *r10 = fg_nx1 + ((size_t)Y1 * W + X0) * 4, *r11 = fg_nx1 + ((size_t)Y1 * W + X1) * 4;
            const uint8_t *o00 = fg_nxo + ((size_t)Y0 * W + X0) * 4, *o01 = fg_nxo + ((size_t)Y0 * W + X1) * 4, *o10 = fg_nxo + ((size_t)Y1 * W + X0) * 4, *o11 = fg_nxo + ((size_t)Y1 * W + X1) * 4;
            if (!memcmp(r00, o00, 4) && !memcmp(r01, o01, 4) && !memcmp(r10, o10, 4) && !memcmp(r11, o11, 4)) continue;
            float nx, ny, sd = fg_union_sdf(sh, (x + d->x0 + 0.5f) / n, (y + d->y0 + 0.5f) / n, &nx, &ny);
            float cov = 0.5f - sd * n; cov = cov < 0 ? 0 : cov > 1 ? 1 : cov;
            uint8_t *q = row + (long)x * 4;
            for (int k = 0; k < 4; k++) {
                float R = (r00[k] * (1 - wx) + r01[k] * wx) * (1 - wy) + (r10[k] * (1 - wx) + r11[k] * wx) * wy;
                float O = (o00[k] * (1 - wx) + o01[k] * wx) * (1 - wy) + (o10[k] * (1 - wx) + o11[k] * wx) * wy;
                float v = cov * R + (1 - cov) * (q[k] + R - O);
                q[k] = (uint8_t)(v < 0 ? 0 : v > 255 ? 255 : v + 0.5f);
            }
        }
    }
}

static void fg_load_tuning(void) {
    struct stat st; char tp[256];
    if (!fg_diag_path(tp, sizeof(tp), "frostline-glass-tuning.txt") || lstat(tp, &st) || !S_ISREG(st.st_mode)) return;
    long m = (long)st.st_mtimespec.tv_sec * 1000000000L + st.st_mtimespec.tv_nsec;
    if (m == fg_tune_mtime_ns) return;
    int tfd = open(tp, O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK);
    FILE *f = tfd < 0 ? NULL : fdopen(tfd, "r");
    if (!f) { if (tfd >= 0) close(tfd); return; }
    fg_tune_mtime_ns = m;
    char k[64]; float v;
    while (fscanf(f, "%63s %f", k, &v) == 2) {
#define K(name, field) if (!strcmp(k, name)) fg_tune.field = v;
        K("nativehighlight", native_highlight) K("nativeface", native_face) K("bgra", bgra) K("halfres", half_res) K("halfband", half_band_pt) K("inner", inner_scale) K("outer", outer_scale) K("rim", rim_intensity)
        K("rimband", rim_band_pt) K("rimcolor", rim_color_mix) K("shadow", shadow_opacity)
        K("shmodel", shadow_model) K("shgain", shadow_gain) K("shsigk", shadow_sigk) K("shoff", shadow_off_pt) K("shpow", shadow_pow)
        K("gaussself", gauss_self) K("gaussk", gauss_k)
        K("tinton", tint_on) K("smoothon", smooth_on) K("smoothscale", smooth_scale) K("morphmatch", morph_match) K("devout", devout_on) K("smoothlattice", smooth_lattice)
        K("blurk", blur_k) K("chan", pm_chan) K("chanl", pm_chan_l) K("mk", pm_mk) K("mkl", pm_mk_l)
        K("adlmax", ad_lmax) K("adlwmin", ad_lwmin) K("tonemode", tone_mode) K("adlbmin", ad_lbmin) K("adlmaxl", ad_lmax_l) K("chann", pm_chan_n) K("adrel", ad_rel) K("adrell", ad_rel_l) K("adw0", ad_w0) K("adw", ad_w) K("adspan", ad_span) K("adf0", ad_f0) K("adf", ad_f) K("adlb0", ad_lb0) K("adbl", ad_bl) K("adlf0", ad_lf0) K("adfl", ad_fl) K("chcap", ch_cap)
        if (!strcmp(k, "repeat")) fg_repeat_draw = v;
#undef K
    }
    fclose(f);
    fprintf(stderr, "frostline-glass-ca tuning inner=%.2f outer=%.2f rim=%.2f rimband=%.2f rimcolor=%.2f shadow=%.3f\n",
            fg_tune.inner_scale, fg_tune.outer_scale, fg_tune.rim_intensity, fg_tune.rim_band_pt, fg_tune.rim_color_mix,
            fg_tune.shadow_opacity);
    fprintf(stderr, "frostline-glass-ca tuning material blurk=%.2f chan=%.2f/%.2f mk=%.2f/%.2f dark w0=%.3f w=%.3f span=%.3f f0=%.3f f=%.3f lmax=%.2f light b0=%.3f b=%.3f f0=%.3f f=%.3f lmax=%.2f\n",
            fg_tune.blur_k, fg_tune.pm_chan, fg_tune.pm_chan_l, fg_tune.pm_mk, fg_tune.pm_mk_l, fg_tune.ad_w0, fg_tune.ad_w,
            fg_tune.ad_span, fg_tune.ad_f0, fg_tune.ad_f, fg_tune.ad_lmax, fg_tune.ad_lb0, fg_tune.ad_bl, fg_tune.ad_lf0, fg_tune.ad_fl, fg_tune.ad_lmax_l);
}

/* Review of the idle stack (11-22): cv_glass_hint_refresh (DisplayHost's pacing gate, after a glass hint file event) asks for one
 * read with neither the 100 ms throttle nor the directory shortcut, so the app tmp's mtime cannot hide a change in the writer's
 * /private/tmp fallback. fg_hint_gen moves whenever the drawn hints change (parsed or cleared). */
static int fg_hint_force; static unsigned long fg_hint_gen;
/* lab 3 v184: in a take the app's hinter (glass_hint.m) writes on a
 * device-time grid, 6 vsyncs (GH_GRID_NS) at a quarter frame after the vsync. A check throttled to 100 ms of this process's clock
 * had a phase set by launch history, so in a frame-step take the capsule showed 1-4 steps late in 4 of 9 takes (MEASURED). One
 * check per grid bucket of mach_absolute_time, bucket edge half a frame after the grid vsync (after the tick), reads a tick's file
 * at the same step in every take. Review of #1136 (P2 5): only while a take runs (genuine_ca_output.m cv_gca_frame_step_grid:
 * the runner's control page says take 1 and its grid flag is not off); live mode is the 100 ms throttle, as before.
 * FROSTLINE_GLASS_HINT_GRID=0 (this process's environment, or the control page's flag) = the throttle in takes too. */
#define FG_HINT_VSYNC_NS 16666667ull
#define FG_HINT_GRID_NS (6ull * FG_HINT_VSYNC_NS)
static uint64_t fg_hint_bucket = UINT64_MAX;
static int fg_hint_grid = -1;
static mach_timebase_info_data_t fg_hint_tb;
static int (*fg_take_grid_fn)(void);
static void fg_hint_grid_init(void) {
    if (fg_hint_grid < 0) {
        const char *e = getenv("FROSTLINE_GLASS_HINT_GRID");
        fg_take_grid_fn = (int (*)(void))dlsym(RTLD_DEFAULT, "cv_gca_frame_step_grid");   /* DisplayHost's frame step (absent: live only) */
        fg_hint_grid = fg_take_grid_fn && !(e && !strcmp(e, "0")) && mach_timebase_info(&fg_hint_tb) == KERN_SUCCESS && fg_hint_tb.numer && fg_hint_tb.denom;
        /* review of #1224: a frame-step device whose lookup missed would take without the grid and say nothing; say it once */
        const char *step = getenv("FROSTLINE_FRAME_STEP");
        if (step && step[0] == '/')
            fprintf(stderr, "frostline-glass-ca frame-step grid=%s\n", !fg_take_grid_fn ? "unavailable (cv_gca_frame_step_grid not found)" :
                    fg_hint_grid ? "takes" : "off");
    }
}
static int fg_take_grid(void) {   /* 1 while a take runs with the grid on */
    fg_hint_grid_init();
    return fg_hint_grid && fg_take_grid_fn();
}
static int fg_hint_on_grid;
static int fg_hint_due(uint64_t now) {
    if (!fg_take_grid()) {   /* live mode: the 100 ms throttle */
        fg_hint_on_grid = 0;
        if (now - fg_hint_checked < 100000000ull) return 0;
        fg_hint_checked = now;
        return 1;
    }
    if (!fg_hint_on_grid) { fg_hint_on_grid = 1; fg_hint_bucket = UINT64_MAX; }   /* a take's first render checks */
    uint64_t dev = (uint64_t)((__uint128_t)mach_absolute_time() * fg_hint_tb.numer / fg_hint_tb.denom);
    uint64_t bucket = (dev + FG_HINT_GRID_NS - FG_HINT_VSYNC_NS / 2) / FG_HINT_GRID_NS;
    if (bucket == fg_hint_bucket) return 0;
    fg_hint_bucket = bucket;
    return 1;
}
/* lab 3 v185: in a take, the luma adaptation's bucket (glass_cpu.c fg_luma_due) on the same device clock, 15 vsyncs (250 ms) with its
 * edge half a frame after a vsync whose index is a multiple of 15; the runner puts B_0 on a vsync whose index is a multiple of 30 (both
 * grids). -1 (the 250 ms-after-the-last rule) in live mode (review of #1136, P2 5) and under FROSTLINE_GLASS_HINT_GRID=0. */
#define FG_LUMA_GRID_VSYNCS 15ull
#define FG_LUMA_GRID_NS (FG_LUMA_GRID_VSYNCS * FG_HINT_VSYNC_NS)
static void fg_luma_bucket_set(void) {
    fg_cpu_luma_log = fg_diag_on;
    if (!fg_take_grid()) { fg_cpu_luma_bucket = -1; fg_cpu_luma_dev_ns = 0; return; }
    uint64_t dev = (uint64_t)((__uint128_t)mach_absolute_time() * fg_hint_tb.numer / fg_hint_tb.denom);
    fg_cpu_luma_dev_ns = dev;
    fg_cpu_luma_bucket = (int64_t)((dev + FG_LUMA_GRID_NS - FG_HINT_VSYNC_NS / 2) / FG_LUMA_GRID_NS);
}
static void fg_load_hints(uint64_t now) {
    int force = fg_hint_force; fg_hint_force = 0;
    int retry = fg_gcache.deferred;   /* SEC-2740 F1: grids the last parse left for later are read even though no file changed */
    if (force) fg_hint_checked = now;   /* idle stack: a hint file event reads now (no throttle, no take-grid wait) */
    else if (!fg_hint_due(now)) return;   /* live: the 100 ms throttle; in a take: the grid bucket (#1224) */
    struct stat st;
    if (!fg_tune_ready) fg_tune_start();
    fg_read_switches();   /* t66 C177: the runner's environment, not guest-tmp files */
    fg_load_tuning();
    fg_dump_on = fg_diag_exists("frostline-glass-dump-on");
    { int xo = fg_diag_exists("frostline-glass-xray-on"); if (xo && !fg_xray_on) { fg_xray_done = 0; fg_xray_seq++; } fg_xray_on = xo; }
    fg_lens_off = !fg_env_on("FROSTLINE_GLASS_LENS");
    fg_vb_original = fg_env_on("FROSTLINE_GLASS_VBLUR_ORIGINAL");
    fg_gauss_original = fg_env_on("FROSTLINE_GLASS_GAUSS_ORIGINAL");
    fg_diag_on = fg_env_on("FROSTLINE_GLASS_DIAG");
    /* lab 3 v173/v174: whether to look up and re-read the hint files at all (hint_cache.h). MEASURED (v172, still Settings): the
     * lookups ran on every CA render, about 40 Linux syscalls per call under Darling; the directory shortcut skips them while
     * /Users/runner/tmp is unchanged. FROSTLINE_GLASS_HINT_DIR_CACHE=0 (the runner forwards it) checks every time. */
    static fg_hint_cache hc; static int hc_ready;
    if (!hc_ready) { const char *e = getenv("FROSTLINE_GLASS_HINT_DIR_CACHE"); fg_hint_cache_init(&hc, !(e && !strcmp(e, "0"))); hc_ready = 1; }
    if (hc.dir_cache && !force && !retry) {
        struct stat ds;
        long dm = stat(VS_HINTS_DIR, &ds) ? -2 : (long)ds.st_mtimespec.tv_sec * 1000000000L + ds.st_mtimespec.tv_nsec;
        if (fg_hint_dir_unchanged(&hc, dm, now)) return;
    }
    const char *hp = HINTS; int primary = 1;   /* a flag, not a pointer comparison with the literal */
    if (stat(hp, &st)) { hp = HINTS_OLD; primary = 0; if (stat(hp, &st)) hp = NULL; }
    fg_hint_sig sig; memset(&sig, 0, sizeof(sig));
    if (hp) fg_hint_sig_add(&sig, (unsigned long)st.st_mtimespec.tv_sec * 1000000000ul + (unsigned long)st.st_mtimespec.tv_nsec, (long)st.st_size,
                            (unsigned long)st.st_dev, (unsigned long)st.st_ino);
    FILE *vsf[FG_VS_MAX]; int nvs = fg_vs_files(vsf, &sig);   /* lab 2 C174, t65: verified, open */
    sig.nvs = nvs;
    int plan = fg_hint_decide(&hc, now, hp != NULL, primary, &sig);
    if (plan == FG_HINT_CLEAR) {   /* lab 3 v174 (review M5): the last source is gone; its shapes are no longer drawn */
        fg_nhints = fg_nvhints = fg_nlenses = 0; fg_style = 0; fg_hint_mtime_ns = 0; fg_hint_size = 0; fg_hint_nvs = 0; fg_hint_gen++;
        static unsigned cleared; if (cleared++ < 16) fprintf(stderr, "frostline-glass-ca hints cleared: no hint file left\n");
        return;
    }
    if (plan == FG_HINT_KEEP && retry && (hp || nvs)) plan = FG_HINT_PARSE;
    if (plan == FG_HINT_KEEP) { for (int i = 0; i < nvs; i++) fclose(vsf[i]); return; }
    fg_grid_cache_pass(&fg_gcache);
    char line[4096];   /* the longest line of iOS 27's inputs has about half of that; what lies behind 4,095 letters would be read as a line of its own */
    int n = 0, nv = 0, nl = 0, files = 0; fg_hint *cur = NULL;
    for (int fi = 0; fi <= nvs; fi++) {   /* lab 2 t65: each verified view service's file first (own slots), then the app's */
    int app = fi == nvs;
    int gcap = app ? 24 : 8, vcap = app ? 8 : 2, lcap = app ? 4 : 2;   /* t65: services cannot be crowded out by the app file */
    FILE *f = app ? (hp ? fg_open_nofollow(hp) : NULL) : vsf[fi];
    if (!f) continue;
    files++; cur = NULL;
    while (fgets(line, sizeof(line), f)) {
        if (line[0] == 'G' && n < gcap) {
            cur = &fg_hints[n++]; memset(cur, 0, sizeof(*cur));
            float scale = 0; int ns, tf = 0, off = 0;
            sscanf(line + 1, "%f %f %f %f %f %d %d%n", &cur->x, &cur->y, &cur->w, &cur->h, &scale, &ns, &tf, &off);
            /* lab 2 glass phase K: flag 2 = the SDF layer's plain vibrantColorMatrix (UIKit's per-appearance material), its
             * 20 floats follow; flag 1 = the backdrop-aware tint (tintColor set) */
            cur->tinted = tf == 1; cur->mat.bscale = scale > 0 && scale <= 1 ? scale : 0;
            if ((tf == 2 || tf == 1) && off > 0) {   /* lab 2 glass phase N: flag 1 carries the backdrop-aware tint matrix itself */
                const char *q = line + 1 + off; int k = 0, used = 0; float *dm = tf == 2 ? cur->M : cur->Mk;
                while (k < 20 && sscanf(q, "%f%n", &dm[k], &used) == 1) { q += used; k++; }
                if (tf == 2) cur->sdfm = k == 20; else cur->ktint = k == 20;
            }
        } else if (line[0] == 'S' && cur && cur->n < FG_MAX_SHAPES) {
            /* phase I: "S x y w h r [tl tr bl br cont src]": the corner radii read from the shape's own layers
             * (glass_hint.m gh_corner_find: CA cornerRadii, else cornerRadius x maskedCorners; -1 unknown -> capsule)
             * in screen order top-left, top-right, bottom-left, bottom-right; cont = continuous curve */
            float r, *cr = cur->sr[cur->n]; int ct = 0;
            int got = sscanf(line + 1, "%f %f %f %f %f %f %f %f %f %d", &cur->sx[cur->n], &cur->sy[cur->n], &cur->sw[cur->n], &cur->sh[cur->n], &r,
                             &cr[0], &cr[1], &cr[2], &cr[3], &ct);
            int any = 0;
            for (int c = 0; c < 4; c++) { if (got < 10 || !(cr[c] < 10000)) cr[c] = -1; if (cr[c] > 0) any = 1; }
            if (!any) { cr[0] = cr[1] = cr[2] = cr[3] = -1; ct = 0; }
            cur->scont[cur->n] = ct != 0;
            /* np1 2a: " sdf=<16 hex>": a contents-mode SDF element's own shape (sdf_grid.h) */
            cur->sgrid[cur->n] = 0;
            const char *gs = strstr(line, " sdf=");
            if (gs) {
                char hex[17] = {0}; unsigned long long id = 0; int k = 0;
                for (; k < 16 && isxdigit((unsigned char)gs[5 + k]); k++) hex[k] = gs[5 + k];
                if (k == 16 && !isxdigit((unsigned char)gs[21]) && sscanf(hex, "%16llx", &id) == 1 && id) { fg_grid_load(id); cur->sgrid[cur->n] = id; }
            }
            cur->n++;
        } else if (line[0] == 'P' && cur) {
            /* lab 2 glass phase M: "P key=value ..." material inputs of the group above */
            fg_mat *m = &cur->mat; m->have = 1; m->sat = 1; m->face_op = 1; m->tone = 0; m->clampv = 0; m->max_luma = 1; m->ring_mask = 1; m->off = 1;
            for (char *tok = strtok(line + 1, " \n"); tok; tok = strtok(NULL, " \n")) {
                char *eq = strchr(tok, '='); if (!eq) continue; *eq = 0; const char *v = eq + 1;
                if (!fg_off_told(tok, v)) m->off = 0;
#define PF(name, field) if (!strcmp(tok, name)) { m->field = strtof(v, NULL); continue; }
                PF("BlurRadius", blur) PF("FaceColorMatrixBlack", black) PF("FaceColorMatrixWhite", white) PF("FaceColorMatrixSaturation", sat)
                PF("FaceOpacity", face_op) PF("InnerRefractionAmount", in_amt) PF("InnerRefractionHeight", in_h) PF("OuterRefractionAmount", out_amt)
                PF("OuterRefractionHeight", out_h) PF("RefractionOpacity", refr_op) PF("BleedAmount", bleed) PF("ShadowOpacity", shadow_op)
                PF("SDRShadowOpacity", sdr_shadow) PF("ShadowRadius", shadow_r)
                PF("SDRHoldingToneWhite", tone) PF("Clamp", clampv)   /* lab 2 t137 */
                PF("BlurFillBlurRadius", fill_blur) PF("BlurFillLightenOpacity", fill_light) PF("BlurFillDarkenOpacity", fill_dark)
                PF("BlurFillNormalOpacity", fill_norm) PF("FaceColorMatrixMaxLumaSDR", max_luma)
                PF("RingShadowOpacity", ring_op) PF("RingShadowBlurRadius", ring_blur) PF("RingShadowStrokeWidth", ring_width)
                PF("RingShadowOffset", ring_off) PF("RingShadowMask", ring_mask)
                PF("BlurOpacity0", bo0) PF("BlurOpacity1", bo1) PF("BlurDistance0", bd0) PF("BlurDistance1", bd1)
#undef PF
                if (!strcmp(tok, "FaceColorMatrixFillColor")) sscanf(v, "%f,%f,%f,%f", &m->fill[0], &m->fill[1], &m->fill[2], &m->fill[3]);
                if (!strcmp(tok, "src")) m->swiftui = !strncmp(v, "swiftui", 7);
            }
        } else if (line[0] == 'H' && cur) {
            const char *q = line + 1; int valid = 1;
            for (int j = 0; j < 2; j++) {
                fg_highlight *h = &cur->lights[j]; int used = 0;
                int n = sscanf(q, " %f,%f,%f,%f %f %f %f %f %f %f %f %f%n", &h->color[0], &h->color[1], &h->color[2], &h->color[3],
                    &h->height, &h->angle, &h->spread, &h->amount, &h->height_scale, &h->height_offset, &h->spread_scale, &h->spread_offset, &used);
                if (n != 12) { valid = 0; break; } q += used;
            }
            cur->highlight = valid && sscanf(q, "%f", &cur->highlight_curvature) == 1;
        } else if (line[0] == 'T' && cur) {
            /* lab 2 glass phase M: "T opacity m0..m19": the SwiftUI tint (backdrop-aware vibrantColorMatrix) of the group above */
            const char *q = line + 1; int k = -1, used = 0; float v;
            while (k < 20 && sscanf(q, "%f%n", &v, &used) == 1) { q += used; if (k < 0) cur->tint_op = v; else cur->Mt[k] = v; k++; }
            cur->tintm = k == 20;
            /* lab 2 t140: " @ x y w h" per tinted element (glass_hint.m gh_tint_elements); none = the whole group, as before */
            cur->ntr = 0;
            while (cur->tintm && cur->ntr < FG_MAX_SHAPES) {
                float *r = cur->tr[cur->ntr];
                if (sscanf(q, " @ %f %f %f %f%n", &r[0], &r[1], &r[2], &r[3], &used) != 4) break;
                q += used; cur->ntr++;
            }
        } else if (line[0] == 'K' && cur) {
            sscanf(line + 1, "%f", &cur->smooth);   /* lab 2 glass phase M: the union CASDFLayer's smoothness */
        } else if (line[0] == 'V' && nv < vcap) {
            fg_vhint *v = &fg_vhints[nv++];
            sscanf(line + 1, "%f %f %f %f %f", &v->x, &v->y, &v->w, &v->h, &v->radius);
        } else if (line[0] == 'A' && app) {   /* lab 2 C174: the app's appearance only */
            sscanf(line + 1, "%d", &fg_style);
        } else if (line[0] == 'L' && nl < lcap) {
            fg_vhint *v = &fg_lenses[nl++];
            sscanf(line + 1, "%f %f %f %f %f", &v->x, &v->y, &v->w, &v->h, &v->radius);
        }
    }
    fclose(f);
    }
    if (!files) return;
    fg_hint_mtime_ns = (long)sig.mtime; fg_hint_size = sig.size; fg_hint_nvs = nvs; fg_hint_parsed(&hc, &sig);
    fg_nhints = n; fg_nvhints = nv; fg_nlenses = nl; fg_hint_gen++;
}
/* 1 when the forced read changed the hints DisplayHost draws (the gate then asks for a full render), 0 when they are current. */
__attribute__((visibility("default"))) int cv_glass_hint_refresh(void);
int cv_glass_hint_refresh(void) {
    unsigned long before = fg_hint_gen;
    fg_hint_force = 1; fg_load_hints(fg_now());
    return fg_hint_gen != before;
}

/* ---- per-instance state, keyed by the matched shape position ---- */
/* lab 3 0185: also keyed by the pass's backdrop upsample factor k. CA renders a glass group in more than one pass per frame
 * (MEASURED an RN app home: pill at backdrop scale 0.25 and 1.0 alternately; the tab bar over two different backdrop
 * compositions), and one shared luma state made the face follow whichever pass was measured last. */
typedef struct { float cx, cy, w, h; int k; fg_state st; uint64_t last; } fg_slot;
static fg_slot fg_slots[24];

static fg_state *fg_slot_for(float cx, float cy, float w, float h, int k, uint64_t now) {
    int best = -1; float bd = 1e9f; int oldest = 0;
    for (int i = 0; i < 24; i++) {
        fg_slot *s = &fg_slots[i];
        if (s->last && s->k == k && fabsf(s->w - w) < 3 && fabsf(s->h - h) < 3) {
            float d = fabsf(s->cx - cx) + fabsf(s->cy - cy);
            if (d < bd && d < 40) { bd = d; best = i; }
        }
        if (s->last < fg_slots[oldest].last) oldest = i;
    }
    if (best < 0) {
        best = oldest; free(fg_slots[best].st.cache); free(fg_slots[best].st.ring);
        memset(&fg_slots[best], 0, sizeof(fg_slots[best]));
    }
    fg_slot *s = &fg_slots[best];
    s->cx = cx; s->cy = cy; s->w = w; s->h = h; s->k = k; s->last = now;
    return &s->st;
}

/* ---- timing ---- */
static struct { long calls, reused, vcalls, lcalls; double capture, blur, shade, vblur, lens, total; long px; } fg_t;

static void fg_report(void) {
    if (!fg_t.calls) return;
    fprintf(stderr, "frostline-glass-ca timing calls=%ld reused=%ld avg_ms capture=%.3f blur=%.3f shade=%.3f total=%.3f avg_px=%ld vblur_calls=%ld vblur_avg_ms=%.3f lens_calls=%ld lens_avg_ms=%.3f\n",
            fg_t.calls, fg_t.reused, fg_t.capture / fg_t.calls, fg_t.blur / fg_t.calls, fg_t.shade / fg_t.calls,
            fg_t.total / fg_t.calls, fg_t.px / fg_t.calls, fg_t.vcalls, fg_t.vcalls ? fg_t.vblur / fg_t.vcalls : 0,
            fg_t.lcalls, fg_t.lcalls ? fg_t.lens / fg_t.lcalls : 0);
}


/* SHOWCASE-1 x-ray writer: "FGX1 key=value ..." text header (one line, padded to 1024 bytes), then the float32 RGBA planes named
 * in its "planes=" list, each region-sized except "blur" (gw x gh). Region coordinates are destination pixels of the device-pixel
 * destination (tx0, ty0 = its origin; dest_x0/dest_y0 = the surface's own origin; k = its upsampling factor). */
static void fg_xray_write(const fg_xray *x, const float *post, int slot, uint64_t now, int k, int tx0, int ty0, int tw, int th,
                          const fg_dst *d, float scale, float pxpt, const fg_shape *s, int tinted_drawn, int lens_drawn, long frame) {
    char path[64]; snprintf(path, sizeof(path), "x%02d-s%02d.bin", fg_xray_seq, slot);
    FILE *f = fg_diag_create("fgxray", path);   /* t66 C177 */
    if (!f) return;
    char hdr[1024]; memset(hdr, ' ', sizeof(hdr));
    int n = snprintf(hdr, sizeof(hdr), "FGX1 seq=%d slot=%d frame=%ld now_ns=%llu k=%d top=%d,%d,%d,%d dest=%d,%d,%d,%d scale=%.4f region=%d,%d,%d,%d grid=%d,%d,%.3f fast=%d "
                     "sigma=%.4f L=%.5f black=%.5f white=%.5f fill=%.5f,%.5f,%.5f,%.5f sat=%.5f refr=%.4f outer=%.4f hh=%.3f pxpt=%.3f bgra=%d tint=%d lens=%d n=%d shapes=",
                     fg_xray_seq, slot, frame, (unsigned long long)now, k, tx0, ty0, tw, th, d->x0, d->y0, d->w, d->h, scale, x->rx, x->ry, x->rw, x->rh,
                     x->gw, x->gh, x->gs, x->fast, x->sigma, x->L, x->black, x->white, x->fill[0], x->fill[1], x->fill[2], x->fill[3], x->sat, x->refr_op,
                     x->outer_px, s->hh, pxpt, s->bgra, tinted_drawn, lens_drawn, s->n);
    for (int i = 0; i < s->n && n < 900; i++) n += snprintf(hdr + n, sizeof(hdr) - n, "%s%.2f,%.2f,%.2f,%.2f", i ? ";" : "", s->x[i], s->y[i], s->w[i], s->h[i]);
    n += snprintf(hdr + n, sizeof(hdr) - n, " planes=backdrop,blur,refr,face,hl,rim,edge,out%s\n", post ? ",post" : "");
    hdr[n] = ' '; hdr[1023] = '\n';
    fwrite(hdr, 1, sizeof(hdr), f);
    size_t rn = (size_t)x->rw * x->rh * 4, gn = (size_t)x->gw * x->gh * 4;
    fwrite(x->backdrop, sizeof(float), rn, f); fwrite(x->blur, sizeof(float), gn, f);
    fwrite(x->refr, sizeof(float), rn, f); fwrite(x->face, sizeof(float), rn, f); fwrite(x->hl, sizeof(float), rn, f);
    fwrite(x->rim, sizeof(float), rn, f); fwrite(x->edge, sizeof(float), rn, f); fwrite(x->out, sizeof(float), rn, f);
    if (post) fwrite(post, sizeof(float), rn, f);
    fclose(f);
    fprintf(stderr, "frostline-glass-xray wrote %s region=%d,%d,%dx%d frame=%ld\n", path, x->rx, x->ry, x->rw, x->rh, frame);
}

/* calibration dump: the destination region the glass will read (B = everything below this glass), with the shape
 * and face state. File: 512-byte text header "FGD1 rx ry rw rh hh sat fill tinted L n x y w h ... realtime_ns", then
 * rw*rh RGBA (premultiplied) rows. At most one dump per slot per 1.5 s and 400 per process. */
static int fg_dump_n;
static void fg_dump(const uint8_t *top, long tst, int tx0, int ty0, int tw, int th, const fg_shape *s, const fg_state *st, int slot, float u) {
    static uint64_t last[24];
    uint64_t now = fg_now();
    if (fg_dump_n >= 400 || slot < 0 || slot >= 24 || now - last[slot] < 1500000000ull) return;
    last[slot] = now;
    float bx0 = 1e9f, by0 = 1e9f, bx1 = -1e9f, by1 = -1e9f;
    for (int i = 0; i < s->n; i++) {
        bx0 = fminf(bx0, s->x[i]); by0 = fminf(by0, s->y[i]);
        bx1 = fmaxf(bx1, s->x[i] + s->w[i]); by1 = fmaxf(by1, s->y[i] + s->h[i]);
    }
    float m = 0.2f * s->hh + 12;   /* extra 12 pt so offline tuning can also grow the margin / see the shadow */
    /* u: destination px per point (glass-3: the native pass shades at N px per point; shapes stay in points) */
    int rx = (int)floorf((bx0 - m) * u), ry = (int)floorf((by0 - m) * u), rx1 = (int)ceilf((bx1 + m) * u), ry1 = (int)ceilf((by1 + m) * u);
    if (rx < tx0) rx = tx0; if (ry < ty0) ry = ty0; if (rx1 > tx0 + tw) rx1 = tx0 + tw; if (ry1 > ty0 + th) ry1 = ty0 + th;
    int rw = rx1 - rx, rh = ry1 - ry;
    if (rw < 2 || rh < 2) return;
    char path[64]; snprintf(path, sizeof(path), "d%04d-s%02d.bin", fg_dump_n, slot);
    FILE *f = fg_diag_create("fgdump", path);   /* t66 C177 */
    if (!f) return;
    fg_dump_n++;
    char hdr[512]; memset(hdr, ' ', sizeof(hdr));
    struct timespec rt; clock_gettime(CLOCK_REALTIME, &rt);
    int k = snprintf(hdr, sizeof(hdr), "FGD1 %d %d %d %d %.3f %.3f %.0f %d %.4f %d", rx, ry, rw, rh, s->hh, s->saturation, s->fill_alpha, s->tinted, st->L_cur, s->n);
    if (u != 1.f) k += snprintf(hdr + k, sizeof(hdr) - k, " pxpt=%.3f", u);
    for (int i = 0; i < s->n && k < 400; i++) k += snprintf(hdr + k, sizeof(hdr) - k, " %.2f %.2f %.2f %.2f", s->x[i], s->y[i], s->w[i], s->h[i]);
    k += snprintf(hdr + k, sizeof(hdr) - k, " %lld\n", (long long)rt.tv_sec * 1000000000LL + rt.tv_nsec);
    hdr[k] = ' '; hdr[511] = '\n';
    fwrite(hdr, 1, sizeof(hdr), f);
    for (int y = 0; y < rh; y++) fwrite(top + (long)(ry - ty0 + y) * tst + (long)(rx - tx0) * 4, 1, (size_t)rw * 4, f);
    fclose(f);
}

/* phase I: corner memory for panels (one shape with a layer-read corner radius), keyed by the coarse box size */
typedef struct { float cw, ch, ox, oy, w, h, cr[4]; unsigned char ct; uint64_t used; } fg_panel;
static fg_panel fg_panels[4]; static uint64_t fg_panel_clock; static int fg_panel_log;
static int fg_rounded(const fg_shape *s, int i) { return s->cr[i][0] > 0 || s->cr[i][1] > 0 || s->cr[i][2] > 0 || s->cr[i][3] > 0; }
/* phase I: log every glass call whose (h, coarse box / 4 pt, hint found) was not seen before (at most 64 kinds, 300 lines) */
static uint32_t fg_geo_seen[64]; static int fg_geo_nseen, fg_geo_lines;
static int fg_new_geometry(float H, float x, float y, float w, float h, int best) {
    uint32_t k = ((uint32_t)lrintf(H) * 2654435761u) ^ ((uint32_t)lrintf(x / 4) * 40503u) ^ ((uint32_t)lrintf(y / 4) * 9973u) ^
                 ((uint32_t)lrintf(w / 4) * 769u) ^ ((uint32_t)lrintf(h / 4) * 31u) ^ (uint32_t)(best >= 0);
    for (int i = 0; i < fg_geo_nseen; i++) if (fg_geo_seen[i] == k) return 0;
    if (fg_geo_lines >= 300) return 0;
    fg_geo_seen[fg_geo_nseen++ % 64] = k; if (fg_geo_nseen > 64) fg_geo_nseen = 64;
    fg_geo_lines++;
    return 1;
}
static void fg_panel_remember(float cx0, float cy0, float cw, float ch, const fg_shape *sh) {
    int k = 0;
    for (int i = 0; i < 4; i++) {
        if (fabsf(fg_panels[i].cw - cw) < 1 && fabsf(fg_panels[i].ch - ch) < 1) { k = i; break; }
        if (fg_panels[i].used < fg_panels[k].used) k = i;
    }
    fg_panel *p = &fg_panels[k];
    p->cw = cw; p->ch = ch; p->ox = sh->x[0] - cx0; p->oy = sh->y[0] - cy0; p->w = sh->w[0]; p->h = sh->h[0];
    memcpy(p->cr, sh->cr[0], sizeof(p->cr)); p->ct = sh->ccont[0]; p->used = ++fg_panel_clock;
}
static int fg_panel_recall(float cx0, float cy0, float cw, float ch, float H, fg_shape *sh) {
    if (fminf(cw, ch) <= H + 4) return 0;   /* only panel-sized glass (short side above h) */
    fg_panel *any = NULL;
    for (int i = 0; i < 4; i++) {
        fg_panel *p = &fg_panels[i];
        if (!p->used) continue;
        /* the same panel sliding (a sheet: the coarse box is clipped by the screen edge) keeps its coarse width */
        if (fabsf(p->cw - cw) <= 1 && (!any || p->used > any->used)) any = p;
        if (fabsf(p->cw - cw) > 1 || fabsf(p->ch - ch) > 1) continue;
        sh->n = 1; sh->x[0] = cx0 + p->ox; sh->y[0] = cy0 + p->oy; sh->w[0] = p->w; sh->h[0] = p->h;
        memcpy(sh->cr[0], p->cr, sizeof(p->cr)); sh->ccont[0] = p->ct; p->used = ++fg_panel_clock;
        return 1;
    }
    if (!any) return -1;   /* a panel never seen with a hint: leave the backdrop untouched for these frames */
    /* the same width, another coarse height (sliding in or out, or a taller panel of the same width): the panel's corners and
     * top-left inset, its own height or the coarse height less the remembered growth, whichever is larger */
    sh->n = 1; sh->x[0] = cx0 + any->ox; sh->y[0] = cy0 + any->oy; sh->w[0] = any->w; sh->h[0] = fmaxf(any->h, ch - (any->ch - any->h));
    memcpy(sh->cr[0], any->cr, sizeof(any->cr)); sh->ccont[0] = any->ct;
    return sh->w[0] > 1 && sh->h[0] > 1 ? 1 : -1;
}

/* lab 2 glass phase L diagnostics: alpha coverage and mean premultiplied colour of a surface over a rect (step 3) */
/* lab 2 t140: two hint groups over the same backdrop rect (within 1 pt) whose shape lists differ: two stacked bars, not the
 * backdrop-scan and view duplicates of one glass (same shapes) */
static int fg_same_rect_other_shapes(const fg_hint *a, const fg_hint *b) {
    if (a->w <= 0 || b->w <= 0 || fabsf(a->x - b->x) >= 1 || fabsf(a->y - b->y) >= 1 || fabsf(a->w - b->w) >= 1 || fabsf(a->h - b->h) >= 1) return 0;
    if (a->n != b->n) return 1;
    for (int q = 0; q < a->n; q++)
        if (fabsf(a->sx[q] - b->sx[q]) >= 2 || fabsf(a->sy[q] - b->sy[q]) >= 2 || fabsf(a->sw[q] - b->sw[q]) >= 2 || fabsf(a->sh[q] - b->sh[q]) >= 2) return 1;
    return 0;
}
static void fg_diag_stats(const uint8_t *px, long st, int x0, int y0, int w, int h, int rx, int ry, int rw, int rh, char *out, size_t n) {
    long cnt = 0, nz = 0; double r = 0, g = 0, b = 0, a = 0;
    if (px) for (int y = ry; y < ry + rh; y += 3) {
        if (y < y0 || y >= y0 + h) continue;
        for (int x = rx; x < rx + rw; x += 3) {
            if (x < x0 || x >= x0 + w) continue;
            const uint8_t *p = px + (long)(y - y0) * st + (long)(x - x0) * 4;
            cnt++; if (p[3]) nz++; r += p[0]; g += p[1]; b += p[2]; a += p[3];
        }
    }
    if (!cnt) { snprintf(out, n, "none"); return; }
    snprintf(out, n, "n=%ld a>0=%.2f mean=%.0f,%.0f,%.0f,%.0f", cnt, (double)nz / cnt, r / cnt, g / cnt, b / cnt, a / cnt);
}
/* lab 2 t140: keep only the shapes the group's tint layer holds (hint "T ... @ x y w h"; shape q = hint shape q, window points) */
static void fg_tint_keep(fg_shape *ts, const fg_hint *g) {
    int o = 0;
    for (int q = 0; q < ts->n && q < g->n; q++) {
        int keep = 0;
        for (int i = 0; i < g->ntr && !keep; i++)
            keep = fabsf(g->tr[i][0] - g->sx[q]) < 2 && fabsf(g->tr[i][1] - g->sy[q]) < 2 && fabsf(g->tr[i][2] - g->sw[q]) < 2 && fabsf(g->tr[i][3] - g->sh[q]) < 2;
        if (!keep) continue;
        ts->x[o] = ts->x[q]; ts->y[o] = ts->y[q]; ts->w[o] = ts->w[q]; ts->h[o] = ts->h[q];
        memcpy(ts->cr[o], ts->cr[q], sizeof(ts->cr[o])); ts->ccont[o] = ts->ccont[q]; ts->grid[o] = ts->grid[q]; o++;
    }
    ts->n = o;
}
static void fg_diag(void *ctx, void *s0, float H, float scale, float cx0, float cy0, float cw, float ch) {
    if (!fg_diag_on || fg_diag_lines >= 80) return;
    static uint32_t seen[32]; static int nseen;
    uint32_t key = ((uint32_t)lrintf(cx0) * 73856093u) ^ ((uint32_t)lrintf(cy0) * 19349663u) ^ ((uint32_t)lrintf(cw) * 83492791u) ^ ((uint32_t)lrintf(ch) * 2654435761u) ^ (uint32_t)lrintf(scale * 100);
    for (int i = 0; i < nseen; i++) if (seen[i] == key) return;
    if (nseen < 32) seen[nseen++] = key;
    fg_diag_lines++;
    char bt[512]; int k = 0; void **fp = (void **)__builtin_frame_address(0);
    for (int i = 0; i < 18 && fp && k < 480; i++) {
        uintptr_t ra = (uintptr_t)fp[1];
        if (ra >= fg_qc_base && ra < fg_qc_base + 0x400000) k += snprintf(bt + k, sizeof(bt) - k, " %lx", (unsigned long)(ra - fg_qc_base));
        else k += snprintf(bt + k, sizeof(bt) - k, " ?%lx", (unsigned long)ra);
        void **nfp = (void **)fp[0];
        if (nfp <= fp || (uintptr_t)nfp - (uintptr_t)fp > 0x100000) break;
        fp = nfp;
    }
    bt[k] = 0;
    int sx = RD(int, s0, SF(0x30)), sy = RD(int, s0, SF(0x34)), sw = RD(int, s0, SF(0x28)), sh = RD(int, s0, SF(0x2c));
    char a0[128], a1[128], a2[128];
    fg_diag_stats(RD(uint8_t *, s0, SF(0xa0)), RD(long, s0, SF(0x98)), sx, sy, sw, sh, sx, sy, sw, sh, a0, sizeof(a0));
    uintptr_t o = RD(uintptr_t, ctx, fg_q->ctx_output);
    int ox = 0, oy = 0, ow = 0, oh = 0; uint8_t *opx = NULL;
    if (o) { opx = RD(uint8_t *, o, SF(0xa0)); ox = RD(int, o, SF(0x30)); oy = RD(int, o, SF(0x34)); ow = RD(int, o, SF(0x38)); oh = RD(int, o, SF(0x3c));
             fg_diag_stats(opx, RD(long, o, SF(0x98)), ox, oy, ow, oh, sx, sy, sw, sh, a1, sizeof(a1)); }
    else snprintf(a1, sizeof(a1), "-");
    uint8_t *tpx = RD(uint8_t *, ctx, DST(0x9e0)); int tx = RD(int, ctx, DST(0xa08)), ty = RD(int, ctx, DST(0xa0c)), tw = RD(int, ctx, DST(0xa10)), th = RD(int, ctx, DST(0xa14));
    int ux = (int)(cx0 * scale), uy = (int)(cy0 * scale), uw = (int)(cw * scale), uh = (int)(ch * scale);
    fg_diag_stats(tpx, RD(long, ctx, DST(0x9f0)), tx, ty, tw, th, ux, uy, uw, uh, a2, sizeof(a2));
    char ch2[600]; int kk = 0; ch2[0] = 0;
    for (uintptr_t p = o ? RD(uintptr_t, o, 0x8) : 0; p && kk < 520; p = RD(uintptr_t, p, 0x8)) {
        char a3[128]; int px0 = RD(int, p, SF(0x30)), py0 = RD(int, p, SF(0x34)), pw = RD(int, p, SF(0x38)), ph = RD(int, p, SF(0x3c));
        fg_diag_stats(RD(uint8_t *, p, SF(0xa0)), RD(long, p, SF(0x98)), px0, py0, pw, ph, ux, uy, uw, uh, a3, sizeof(a3));
        kk += snprintf(ch2 + kk, sizeof(ch2) - kk, " [%d,%d %dx%d {%s}]", px0, py0, pw, ph, a3);
    }
    fprintf(stderr, "frostline-glass-diag chain%s\n", ch2);
    fprintf(stderr, "frostline-glass-diag h=%.0f scale=%.2f coarse=%.0f,%.0f,%.0fx%.0f s0=%d,%d %dx%d px=%p {%s} out=%s%d,%d %dx%d px=%p {%s} top=%d,%d %dx%d px=%p {%s} bt=%s\n",
            H, scale, cx0, cy0, cw, ch, sx, sy, sw, sh, (void *)RD(uint8_t *, s0, SF(0xa0)), a0, o ? "" : "none ", ox, oy, ow, oh, (void *)opx, a1, tx, ty, tw, th, (void *)tpx, a2, bt);
}

static void fg_gb_render(const void *self, const void *filter, const void *layer, void *ctx, float f,
                         void **surfaces, float *offsets, const void *src_layer, const void *color_matrix) {
    (void)self; (void)f; (void)src_layer; (void)color_matrix;
    if (!fg_tune_ready) fg_tune_start();
    if (!surfaces || !surfaces[0] || !filter || !ctx) return;
    void *s0 = surfaces[0];
    uint64_t now = fg_now();
    __attribute__((cleanup(fg_said_fin))) fg_said said; memset(&said, 0, sizeof(said));
    if (fg_said_on) { said.layer = fg_said_layer(layer); said.gen = fg_rgen; }
    fg_load_hints(now);
    const void *kva = RD(void *, filter, 0x28);
    float H = kva ? (float)fg_get_float(kva, A_INNER_REFRACTION_HEIGHT, 0) * 4.f : 0;
    float sat = kva ? (float)fg_get_float(kva, A_FACE_SATURATION, 1) : 1;
    float bleed = kva ? (float)fg_get_float(kva, A_BLEED_AMOUNT, 0.35 * H) : 0.35f * H;
    float scale = (offsets && offsets[0] > 0 ? offsets[0] : 0.25f) * fg_render_n;
    float cx0 = RD(int, s0, SF(0x30)) / scale + bleed, cy0 = RD(int, s0, SF(0x34)) / scale + bleed;
    float cw = RD(int, s0, SF(0x28)) / scale - 2 * bleed, ch = RD(int, s0, SF(0x2c)) / scale - 2 * bleed;
    fg_diag(ctx, s0, H, scale, cx0, cy0, cw, ch);
    fg_area_scope area = {0, 0, 0, 0, 0, now}; fg_area_capture(&area, s0, scale);   /* lab 4 L4-0089: the sample area, recorded on every return */
    __attribute__((cleanup(fg_once_fin))) fg_once_t once; memset(&once, 0, sizeof(once));   /* lab 2 t139: this pass, for the repeat check */
    fg_dst d; int seeded = 0;
    int dk = fg_out_dest(ctx, s0, &d, &seeded, -1, -1, 0, 1.f);
    if (!dk) return;
    if (cw <= 0 || ch <= 0) return;   /* untouched copy of the backdrop */
    /* glass-4 (MEASURED, S17-YOLO's About sheet, native 3x, against its Mac golden): flat glass (InnerRefractionHeight 0: the sheet's tinted
     * "Done" disc, P BlurRadius 4, RefractionOpacity 0) returned here untouched, so neither its glass nor its tint was drawn (the Mac draws
     * the disc blue, (0,126,239) = the T matrix over the sheet). Flat glass is drawn when a hint group fits the capture (see the match
     * rules); it has no lens, and its geometry height is the matched shapes' short side. */
    const int flat = H < 4;
    int k = scale > 0.99f ? 1 : (int)lroundf(1.f / scale);
    float up = scale > 1.01f ? scale : 1;   /* lab 2 t118: N px per point (screenshot --native) */
    if (up > 1 && (up > 3.02f || fg_nx_off())) {
        if (fg_nx_log++ < 8) fprintf(stderr, "frostline-glass-ca native: scale %.3f not drawn (off=%d)\n", scale, fg_nx_off());
        return;
    }
    /* lab 2 t129: a native render of a glass whose backdrop scale was not lifted (0.25 at 3x = 0.75 px per point: Wikipedia's context
     * menu) returned untouched here, so native shots had no menu platter. fg_render now shades at any px per point: drawn directly. */
    const int nx_sub = fg_render_n > 1 && scale < 0.99f && scale >= 0.2f && !fg_nx_off() && !fg_nx_legacy();
    if (nx_sub) { k = 1; up = scale; }
    if (up == 1 && !nx_sub && (k < 1 || k > 8 || fabsf(k * scale - 1.f) > 0.02f)) return;
    /* phase I (MEASURED l2i-c3): a glass layer whose backdrop scale is not lifted yet (0.25/0.5: app start, layers UIKit creates
     * while a sheet is presented) can be handed a device-sized output (409x876 at origin -1,-1) instead of one in its
     * 1/k pixel space; drawn there, the glass landed at 1/k of its position (stray 22 px discs at half the 44 pt discs'
     * coordinates while a sheet was up). Such an output is left untouched; the lifted (scale 1) pass draws the glass. */
    int devout = 0, kpass = k;   /* kpass: this pass's backdrop factor (lab 3 0185 slot key), before devout draws it at k = 1 */
    /* lab 2 t134 (MEASURED, Wikipedia "more" menu, screenshot --native at 3): a morphing GlassEffectContainer group keeps its backdrop
     * at 0.5, so the filter sees N = 1.5 px per point while its output is the root's own 3x surface (1206x2622). That output is in
     * the render's space, not the input's: draw there at the render's factor (the native twin of phase M's devout). Before this the
     * group returned untouched ("not in its space") and native shots lost the menu platter that the 1x frames draw. */
    /* glass-artifact (native_space.h): the same holds for a 0.5 backdrop at N = 2, whose input is 1 px per point; it was drawn as a
     * 1x pass into the 2x root, at half its position and size (stray capsules and discs next to the clock and over the page while
     * a sheet was up, in `look --native --scale 2` only) */
    int nspace = fg_native_space(scale, fg_render_n, fg_nx_off(), d.w, d.h, FL_SCREEN_PX_W, FL_SCREEN_PX_H);
    /* a phone with two screens: the root's own surface has the framebuffer's size, a layer's the lit screen's */
    if (nspace != FG_SPACE_RENDER && FL_FRAMEBUFFER_W != FL_SCREEN_PX_W &&
        fg_native_space(scale, fg_render_n, fg_nx_off(), d.w, d.h, FL_FRAMEBUFFER_W, FL_FRAMEBUFFER_H) == FG_SPACE_RENDER) nspace = FG_SPACE_RENDER;
    if (nspace == FG_SPACE_SKIP) {
        if (fg_nx_log++ < 8) fprintf(stderr, "frostline-glass-ca native: scale %.2f output %dx%d is not in its space, left plain\n", scale, d.w, d.h);
        return;
    }
    const int nxdev = nspace == FG_SPACE_RENDER;
    const int nx_pass = up > 1 || nx_sub || nxdev;   /* a native pass shaded at its own px per point */
    if (k > 1 && d.w > FL_SCREEN_PX_W * scale * 1.5f + 16 && fg_tune.devout_on >= 0.5f && d.x0 <= 0 && d.y0 <= 0 &&
        ((d.w >= FL_SCREEN_PX_W - 2 && d.w <= FL_SCREEN_PX_W + 16) || (d.w >= FL_FRAMEBUFFER_W - 2 && d.w <= FL_FRAMEBUFFER_W + 16))) {
        /* lab 2 glass phase M (MEASURED, GlassEffectContainer morph): SwiftUI rebuilds the morphing group's backdrop at scale 0.25 and
         * keeps it there (the app-side lift does not hold), with a device-sized output. The output is in device pixels, so the glass
         * is drawn there at its device position (k = 1), never seeded from the 1/k capture; drawn only when the output already holds
         * the page under the glass (checked after the match). */
        devout = 1; k = 1;
        if (fg_space_log++ < 16) fprintf(stderr, "frostline-glass-ca devout: output %dx%d at %d,%d drawn in device space (input 1/%d, h=%.0f coarse=%.0f,%.0f,%.0fx%.0f)\n",
                                         d.w, d.h, d.x0, d.y0, (int)lroundf(1.f / scale), H, cx0, cy0, cw, ch);
    } else if (k > 1 && d.w > FL_SCREEN_PX_W * scale * 1.5f + 16) {
        if (fg_space_log++ < 16) fprintf(stderr, "frostline-glass-ca skip: output %dx%d at %d,%d is not in the input's 1/%d space (h=%.0f coarse=%.0f,%.0f,%.0fx%.0f)\n",
                                         d.w, d.h, d.x0, d.y0, k, H, cx0, cy0, cw, ch);
        return;
    }
    if (fg_dest_log < 16) {
        fg_dest_log++;
        fprintf(stderr, "frostline-glass-ca dest h=%.0f scale=%.3f k=%d src=%s cur=%d,%d %dx%d s0=%d,%d %dx%d coarse=%.0f,%.0f,%.0fx%.0f\n", H, scale, k,
                dk == 1 ? (seeded ? "ctx+0x2b0(seeded)" : "ctx+0x2b0") : "ctx+0x9e0", d.x0, d.y0, d.w, d.h, RD(int, s0, SF(0x30)), RD(int, s0, SF(0x34)),
                RD(int, s0, SF(0x28)), RD(int, s0, SF(0x2c)), cx0, cy0, cw, ch);
    }
    /* match the app's hint group whose union is centred in the coarse box and whose short side is h */
    fg_shape sh; memset(&sh, 0, sizeof(sh));
    const float *tint_m = NULL, *ktint_m = NULL; float tint_op = 0; const fg_mat *g_mat = NULL; const fg_hint *tint_g = NULL;
    float ccx = cx0 + cw / 2, ccy = cy0 + ch / 2;
    int best = -1, prc = 0; float bd = 1e9f;
    for (int i = 0; i < fg_nhints; i++) {
        fg_hint *g = &fg_hints[i];
        if (g->n <= 0) continue;
        float ux0 = 1e9f, uy0 = 1e9f, ux1 = -1e9f, uy1 = -1e9f, mn = 1e9f;
        for (int q = 0; q < g->n; q++) {
            ux0 = fminf(ux0, g->sx[q]); uy0 = fminf(uy0, g->sy[q]);
            ux1 = fmaxf(ux1, g->sx[q] + g->sw[q]); uy1 = fmaxf(uy1, g->sy[q] + g->sh[q]);
            mn = fminf(mn, fminf(g->sw[q], g->sh[q]));
        }
        float dd = fabsf((ux0 + ux1) / 2 - ccx) + fabsf((uy0 + uy1) / 2 - ccy);
        /* lab 2 glass phase M (MEASURED, SwiftUI .clear: h is 80 on every shape, so the h rule below matched a 177x61 capsule's
         * capture to the 80 pt circle under it, and a 152x62 capsule to nothing): a group whose union is the coarse box itself
         * (each edge within 8 pt, sum within 40) matches first, whatever h is */
        float fit = fabsf(ux0 - cx0) + fabsf(uy0 - cy0) + fabsf(ux1 - (cx0 + cw)) + fabsf(uy1 - (cy0 + ch));
        if (flat) {
            /* glass-4 (MEASURED, YOLO's sheet bar: G 8,430 386x52, coarse -16,416 432x80): flat glass has no h, and CA captures the
             * group's backdrop rect (the G line, else the shapes' union) grown by the blur's reach, centred on it. That rect, inside
             * the capture and centred within 16 pt (MEASURED 10.7 pt at the native 1.5 px per point capture -21,405 427x107), matches. */
            float gx0 = g->w > 0 && g->h > 0 ? g->x : ux0, gy0 = g->w > 0 && g->h > 0 ? g->y : uy0;
            float gx1 = g->w > 0 && g->h > 0 ? g->x + g->w : ux1, gy1 = g->w > 0 && g->h > 0 ? g->y + g->h : uy1;
            float cd = fabsf((gx0 + gx1) / 2 - ccx) + fabsf((gy0 + gy1) / 2 - ccy);
            if (!(cd < 16 && gx0 >= cx0 - 4 && gy0 >= cy0 - 4 && gx1 <= cx0 + cw + 4 && gy1 <= cy0 + ch + 4)) continue;
            dd = cd - 500;
        } else if (fit < 40 && fabsf(ux0 - cx0) < 8 && fabsf(uy0 - cy0) < 8 && fabsf(ux1 - (cx0 + cw)) < 14 && fabsf(uy1 - (cy0 + ch)) < 14) {
            dd = 0.5f * fit - 500;
        } else if (fabsf(mn - H) <= 4) {
            /* lab 2 C90 (MEASURED VLC onboarding sheet): CA captures a UIKit bar's glass over the group's whole backdrop rect (coarse
             * 11,83 377x45 for the sheet's bar at 0,78 402x54), whatever its shapes. With one shape at the bar's end (the sheet's
             * prominent "Done" at 312,78 74x44), the shapes' union centre is far from the capture's, and the presenting screen's
             * bar under the sheet (0,62 402x54: a circle at each end, union centred) won: the sheet's glass was drawn with that
             * bar's two circles and without its own tint. The group's own backdrop rect (the G line), when it holds the capture's
             * centre, is the better distance. */
            if (g->w > 0 && g->h > 0 && ccx >= g->x && ccx <= g->x + g->w && ccy >= g->y && ccy <= g->y + g->h)
                dd = fminf(dd, fabsf(g->x + g->w / 2 - ccx) + fabsf(g->y + g->h / 2 - ccy));
            if (dd >= 0.5f * fmaxf(cw, ch) + 12) continue;
        } else {
            /* phase I panel rule: a shape whose short side is above h (sheets: MEASURED Choose-city h 80, 386x350 in a coarse
             * 432x384; UIMenu: MEASURED l2i-c3 h 80, 250x132 in a coarse 676x548) matches when it lies inside the coarse box
             * and its centre is within h/2 of the coarse box's centre */
            float uw = ux1 - ux0, uh = uy1 - uy0;
            if (!(mn > H + 4 && uw <= cw + 4 && uh <= ch + 4 && ux0 >= cx0 - 4 && uy0 >= cy0 - 4 && ux1 <= cx0 + cw + 4 && uy1 <= cy0 + ch + 4 &&
                  dd < 0.5f * H)) continue;
            dd += 1000;   /* a group with the h-sized short side wins */
        }
        /* lab 2 glass phase N: between near-equal candidates (within 2 pt), the group with more shapes wins: a multi-element backdrop
         * group (MEASURED an RN app Map tab: back + search pill + filter in one capture) over a view-level hint of one of its shapes */
        /* lab 2 t140 (MEASURED Wikipedia Explore -> account -> Settings, NavProbe): two bars with the same backdrop rect (0,62 402x54),
         * the presenting screen's (a circle + a capsule) covered by the presented one's (only a tinted Done). CA renders only the
         * visible one (one capture per frame), and "more shapes wins" gave it the covered bar's shapes: empty white pills, no tint.
         * Hints are in layer-tree order, so a later (topmost) candidate over the same rect with other shapes wins, whatever its
         * distance (the covered bar's union fits the capture box, the Done alone does not). */
        if (best >= 0 && fg_same_rect_other_shapes(g, &fg_hints[best])) { bd = dd; best = i; continue; }
        if (best < 0 || dd < bd - 2.f || (fabsf(dd - bd) <= 2.f && g->n > fg_hints[best].n)) { if (best < 0 || dd < bd) bd = dd; best = i; }
    }
    if (flat) {   /* glass-4: no h-based rule applies to flat glass; unmatched, it stays the untouched backdrop */
        static int flat_log, flat_nlog;
        if (scale > 1.01f ? flat_nlog++ < 8 : flat_log++ < 16) fprintf(stderr, "frostline-glass-ca flat: coarse=%.0f,%.0f,%.0fx%.0f scale=%.3f hint=%d\n", cx0, cy0, cw, ch, scale, best);
        if (best < 0) return;
        if (fg_empty_glass(&fg_hints[best], kva)) {
            static int empty_log;
            if (empty_log++ < 8) fprintf(stderr, "frostline-glass-ca empty: coarse=%.0f,%.0f,%.0fx%.0f every effect is off, the backdrop stays as it is\n", cx0, cy0, cw, ch);
            return;
        }
        float mn = 1e9f;
        for (int q = 0; q < fg_hints[best].n; q++) mn = fminf(mn, fminf(fg_hints[best].sw[q], fg_hints[best].sh[q]));
        H = mn;   /* the geometry height (margins, rim bands) */
    }
    if (best < 0) {
        /* lab 2 glass phase L (MEASURED, pull-down menu): glass in a UIKit glass group (_GlassGroup-*) shares one capture over
         * the group's whole rect (coarse -205,-205,794x1178 for a 250x146 menu at 76,401), so the panel's centre is far from the
         * coarse centre. A panel-sized group that lies inside the coarse box matches when it is the only one there. */
        int cand = -1, ncand = 0;
        for (int i = 0; i < fg_nhints; i++) {
            fg_hint *g = &fg_hints[i];
            if (g->n != 1 || !(fminf(g->sw[0], g->sh[0]) > H + 4)) continue;
            if (!(g->sr[0][0] > 0 || g->sr[0][1] > 0 || g->sr[0][2] > 0 || g->sr[0][3] > 0)) continue;
            if (g->sx[0] < cx0 - 4 || g->sy[0] < cy0 - 4 || g->sx[0] + g->sw[0] > cx0 + cw + 4 || g->sy[0] + g->sh[0] > cy0 + ch + 4) continue;
            int dup = 0;   /* the same group listed twice (backdrop scan and view) counts once */
            if (cand >= 0) { fg_hint *c = &fg_hints[cand]; dup = fabsf(c->sx[0] - g->sx[0]) < 2 && fabsf(c->sy[0] - g->sy[0]) < 2 && fabsf(c->sw[0] - g->sw[0]) < 2 && fabsf(c->sh[0] - g->sh[0]) < 2; }
            if (!dup) ncand++;
            if (cand < 0) cand = i;
        }
        if (ncand == 1) best = cand;
    }
    int moved = 0; float mvx = 0, mvy = 0;
    if (best < 0 && fg_tune.morph_match >= 0.5f) {
        /* lab 2 glass phase M (MEASURED, sheet-medium presentation): a panel moving fast (the sheet slides ~1500 pt/s) is ahead of its
         * hint (written every 100 ms from the presentation layer, read every 100 ms), so no rule matched and the sheet's glass was left
         * plain until it settled. When exactly one rounded panel hint has the coarse box's size (within the bleed), it is drawn centred
         * in the coarse box (the render server's position this frame). */
        int cand = -1, nc = 0;
        for (int i = 0; i < fg_nhints; i++) {
            fg_hint *g = &fg_hints[i];
            if (g->n != 1 || !(fminf(g->sw[0], g->sh[0]) > H + 4)) continue;
            if (!(g->sr[0][0] > 0 || g->sr[0][1] > 0 || g->sr[0][2] > 0 || g->sr[0][3] > 0)) continue;
            if (g->sw[0] > cw + 4 || g->sh[0] > ch + 4 || g->sw[0] < cw - 2 * H - 8 || g->sh[0] < ch - 2 * H - 8) continue;
            int dup = cand >= 0 && fabsf(fg_hints[cand].sw[0] - g->sw[0]) < 2 && fabsf(fg_hints[cand].sh[0] - g->sh[0]) < 2;
            if (!dup) nc++;
            if (cand < 0) cand = i;
        }
        if (nc == 1) {
            fg_hint *g = &fg_hints[cand];
            mvx = cx0 + cw / 2 - (g->sx[0] + g->sw[0] / 2); mvy = cy0 + ch / 2 - (g->sy[0] + g->sh[0] / 2);
            if (fabsf(mvx) > 2 || fabsf(mvy) > 2) { best = cand; moved = 1;
                if (fg_morph_log++ < 24) fprintf(stderr, "frostline-glass-ca moving panel hint=%d shift=%.0f,%.0f coarse=%.0f,%.0f,%.0fx%.0f\n", cand, mvx, mvy, cx0, cy0, cw, ch); }
        }
    }
    if (best < 0 && fg_tune.morph_match >= 0.5f) {
        /* lab 2 glass phase M (MEASURED, GlassEffectContainer .glassEffectID transition): while a group materialises, CA animates its
         * h (13 -> 60 over the 0.6 s) and captures over the container's whole rect (-105,279 594x466), so neither rule above matches
         * and the glass was left plain for ~0.3 s. Fallback: of the groups lying inside the coarse box, the one whose short side is
         * closest to h, when it is closer than every other by 4 pt. */
        int b1 = -1; float d1 = 1e9f, d2 = 1e9f;
        for (int i = 0; i < fg_nhints; i++) {
            fg_hint *g = &fg_hints[i];
            if (g->n <= 0) continue;
            float ux0 = 1e9f, uy0 = 1e9f, ux1 = -1e9f, uy1 = -1e9f, mn = 1e9f;
            for (int q = 0; q < g->n; q++) {
                ux0 = fminf(ux0, g->sx[q]); uy0 = fminf(uy0, g->sy[q]); ux1 = fmaxf(ux1, g->sx[q] + g->sw[q]); uy1 = fmaxf(uy1, g->sy[q] + g->sh[q]);
                mn = fminf(mn, fminf(g->sw[q], g->sh[q]));
            }
            if (ux0 < cx0 - 4 || uy0 < cy0 - 4 || ux1 > cx0 + cw + 4 || uy1 > cy0 + ch + 4) continue;
            float dh = fabsf(mn - H);
            if (dh < d1) { d2 = d1; d1 = dh; b1 = i; } else if (dh < d2) d2 = dh;
        }
        if (b1 >= 0 && d1 + 4 < d2) { best = b1; if (fg_morph_log++ < 12) fprintf(stderr, "frostline-glass-ca morph match h=%.0f hint=%d coarse=%.0f,%.0f,%.0fx%.0f\n", H, b1, cx0, cy0, cw, ch); }
    }
    if (best >= 0) {
        fg_hint *g = &fg_hints[best];
        sh.n = g->n; sh.tinted = g->tinted;
        sh.highlight_curvature = g->highlight_curvature; sh.highlight = g->highlight; memcpy(sh.lights, g->lights, sizeof(sh.lights));
        /* lab 2 glass phase K: the SDF material matrix of this group, or of a same-centre group (backdrop and view duplicates) */
        for (int i = -1; i < fg_nhints && !sh.sdfm; i++) {
            fg_hint *o = i < 0 ? g : &fg_hints[i];
            if (!o->sdfm || o->n <= 0) continue;
            float ox = o->sx[0] + o->sw[0] / 2, oy = o->sy[0] + o->sh[0] / 2, gx = g->sx[0] + g->sw[0] / 2, gy = g->sy[0] + g->sh[0] / 2;
            if (o == g || (fabsf(ox - gx) < 2 && fabsf(oy - gy) < 2 && fabsf(o->sw[0] - g->sw[0]) < 2)) { sh.sdfm = 1; memcpy(sh.M, o->M, sizeof(sh.M)); }
        }
        /* phase D (MEASURED g46): a glass group appears twice in the hints, once from the backdrop scan (tint read
         * from the SDF layer, 0 for the event discs) and once from its UIGlassEffect view (tintColor set); the first
         * won the tie, so live event discs were shaded untinted. Any same-centre group that is tinted sets the tint. */
        for (int i = 0; i < fg_nhints && !sh.tinted; i++) {
            fg_hint *o = &fg_hints[i];
            if (i == best || o->n <= 0 || !o->tinted) continue;
            float ox = o->sx[0] + o->sw[0] / 2, oy = o->sy[0] + o->sh[0] / 2, gx = g->sx[0] + g->sw[0] / 2, gy = g->sy[0] + g->sh[0] / 2;
            if (fabsf(ox - gx) < 2 && fabsf(oy - gy) < 2 && fabsf(o->sw[0] - g->sw[0]) < 2) { sh.tinted = 1; if (o->ktint) ktint_m = o->Mk; }
        }
        /* lab 2 glass phase N: the tint is the group's own matrix: SwiftUI's "T" (at the layers' opacity) or UIKit's backdrop-aware
         * vibrantColorMatrix (G flag 1); either at the matrix's own alpha gain (row a, column a: 0.3 for UIKit's tint, 1 for SwiftUI's).
         * Replaces the fixed single-app tint matrix (rgba(82,82,82,0.3)) of phases B-M. */
        if (g->ktint) ktint_m = g->Mk;
        if (g->tintm) { tint_m = g->Mt; tint_op = g->tint_op * g->Mt[18]; tint_g = g; }
        else if (ktint_m) { tint_m = ktint_m; tint_op = ktint_m[18]; }
        if (!g->mat.have) {   /* the material of a same-centre duplicate of the group (backdrop scan vs view) */
            for (int i = 0; i < fg_nhints && !g_mat; i++) {
                fg_hint *o = &fg_hints[i];
                if (o->n <= 0 || !o->mat.have) continue;
                float ox = o->sx[0] + o->sw[0] / 2, oy = o->sy[0] + o->sh[0] / 2, gx = g->sx[0] + g->sw[0] / 2, gy = g->sy[0] + g->sh[0] / 2;
                if (fabsf(ox - gx) < 2 && fabsf(oy - gy) < 2 && fabsf(o->sw[0] - g->sw[0]) < 2) g_mat = &o->mat;
            }
        } else g_mat = &g->mat;
        if (fg_tune.smooth_on >= 0.5f && g->n > 1) sh.smooth = g->smooth * fg_tune.smooth_scale;
        for (int q = 0; q < g->n; q++) {
            sh.x[q] = g->sx[q] + mvx; sh.y[q] = g->sy[q] + mvy; sh.w[q] = g->sw[q]; sh.h[q] = g->sh[q];
            memcpy(sh.cr[q], g->sr[q], sizeof(sh.cr[q])); sh.ccont[q] = (unsigned char)g->scont[q];
            sh.grid[q] = fg_grid_find(g->sgrid[q]);   /* np1 2a: NULL (not loaded) = the capsule, as before */
        }
        /* r15: the group's backdrop rect (fg_shape.cap) for small glass: bars, capsules, discs, platters. Not for panel-sized glass (sheets,
         * menus, the keyboard: fg_panel_recall fills its shape on frames whose hint lags, which carry no rect, and the fast path reads
         * its capture whole), so the rule never differs between two frames of one glass. */
        sh.cap = g->w > 0 && g->h > 0 && !(g->n == 1 && fminf(g->sw[0], g->sh[0]) > H + 4);
        if (sh.cap) { sh.capx = g->x + mvx; sh.capy = g->y + mvy; sh.capw = g->w; sh.caph = g->h; }
        if (!moved && sh.n == 1 && fg_rounded(&sh, 0) && fminf(sh.w[0], sh.h[0]) > H + 4) fg_panel_remember(cx0, cy0, cw, ch, &sh);
    } else if ((prc = fg_panel_recall(cx0, cy0, cw, ch, H, &sh)) != 0) {
        /* phase I: a panel whose hint lags (sheet presentation: the hint file is written every 100 ms) keeps the
         * corner geometry and the coarse-to-shape inset it had when last matched at this coarse size; a panel never
         * matched yet is left as the plain backdrop (was: a capsule over the coarse box, l2h-s1) */
        if (prc < 0) {
            if (fg_panel_log++ < 24) fprintf(stderr, "frostline-glass-ca panel unhinted, left plain coarse=%.0f,%.0f,%.0fx%.0f h=%.0f\n", cx0, cy0, cw, ch, H);
            return;
        }
    } else {
        sh.n = 1; sh.x[0] = cx0; sh.y[0] = cy0; sh.w[0] = cw; sh.h[0] = ch;
    }
    /* phase L: seed an empty output now that the glass position is known (from the capture, else from CA's push stack) */
    {
        float ux0 = 1e9f, uy0 = 1e9f, ux1 = -1e9f, uy1 = -1e9f;
        for (int q = 0; q < sh.n; q++) { ux0 = fminf(ux0, sh.x[q]); uy0 = fminf(uy0, sh.y[q]); ux1 = fmaxf(ux1, sh.x[q] + sh.w[q]); uy1 = fmaxf(uy1, sh.y[q] + sh.h[q]); }
        if (devout || nxdev) {   /* phase M: device-space output, no seeding from the 1/k capture */
            float gs = devout ? 1.f : (float)fg_render_n;
            int gx = (int)lrintf((ux0 + ux1) / 2 * gs), gy = (int)lrintf((uy0 + uy1) / 2 * gs);
            /* 2b (MEASURED lab 4, S17-YOLO's model popover at `look --native --scale 3`): a native pass has no later pass, and a
             * glass in a masked offscreen intermediate (the popover chrome, phase L) gets a fresh, empty output: it returned below
             * untouched, so native shots had no popover card while 1x frames, seeded from the push stack, drew it. A render-space
             * output is seeded from the push stack too (never from the capture, which is in the input's px). */
            dk = nxdev ? fg_out_dest(ctx, s0, &d, &seeded, gx > 0 ? gx : 1, gy > 0 ? gy : 1, 0, scale / (float)fg_render_n)
                       : fg_out_dest(ctx, s0, &d, &seeded, -1, -1, 0, 1.f);
            /* Was SwiftUI groups only, UIKit's phase I case waiting for a later lifted pass; native renders drew UIKit groups too (t134:
             * the UIKit context-menu platter, material swiftui=0). */
            /* glass-4 (MEASURED, lab 6): UIKit glass whose backdrop stays at 0.5 gets no lifted pass either: YOLO's flat sheet "Done" (16 of
             * 16 passes) and Moonlight's landscape bar (h 44, 15 of 15). Left untouched here, their glass was never drawn (Moonlight's
             * capsules showed on main only through the additive plain-vibrant bug). Every group draws here. */
            if (!dk || best < 0 || !g_mat) return;
            int lx = gx - d.x0, ly = gy - d.y0;
            if (lx < 0 || ly < 0 || lx >= d.w || ly >= d.h || d.px[(long)ly * d.st + (long)lx * 4 + 3] == 0) return;
        } else
        dk = fg_glass_dest(ctx, s0, &d, &seeded, (float[4]){ux0, uy0, ux1, uy1}, scale);
        if (!dk) return;
        if (k == 1 && fg_repeat_draw < 0.5f) {   /* lab 2 t139: a repeat of this glass in this render over content drawn since (see fg_once_t) */
            const float rs = nxdev ? (float)fg_render_n : scale;   /* glass-artifact: a render-space output is in the render's px */
            int rx = (int)lrintf(sh.x[0] * rs), ry = (int)lrintf(sh.y[0] * rs), rw = (int)lrintf(sh.w[0] * rs), rh = (int)lrintf(sh.h[0] * rs);
            if (rx < d.x0) { rw -= d.x0 - rx; rx = d.x0; }
            if (ry < d.y0) { rh -= d.y0 - ry; ry = d.y0; }
            if (rx + rw > d.x0 + d.w) rw = d.x0 + d.w - rx;
            if (ry + rh > d.y0 + d.h) rh = d.y0 + d.h - ry;
            if (rw > 0 && rh > 0) {
                uintptr_t o = RD(uintptr_t, ctx, fg_q->ctx_output);
                const fg_once_t *l = &fg_once_last;
                if (l->on && l->gen == fg_rgen && l->o == o && l->px == d.px && l->rx == rx && l->ry == ry && l->rw == rw && l->rh == rh && l->H == H &&
                    fg_rect_sum(d.px, d.st, d.x0, d.y0, rx, ry, rw, rh) != l->after) {
                    static int rep_log;
                    if (rep_log++ < 8) fprintf(stderr, "frostline-glass-ca repeat: h=%.0f at %d,%d %dx%d drawn once (content drawn over it since the first pass)\n", H, rx, ry, rw, rh);
                    return;
                }
                once = (fg_once_t){fg_rgen, o, d.px, d.st, d.x0, d.y0, rx, ry, rw, rh, H, 0, 1};
            }
        }
        static int seed_log;
        if (seeded >= 3 && seed_log++ < 12)
            fprintf(stderr, "frostline-glass-ca seed: output %dx%d at %d,%d was empty under the glass, composited over push-stack surface %d (h=%.0f first=%.0f,%.0f,%.0fx%.0f)\n",
                    d.w, d.h, d.x0, d.y0, seeded - 2, H, sh.x[0], sh.y[0], sh.w[0], sh.h[0]);
    }
    sh.hh = H; sh.flat = flat; sh.y_up = 0; sh.saturation = sat; sh.fill_alpha = sat > 1.15f ? 0.f : 1.f; sh.bgra = fg_tune.bgra >= 0.5f; sh.style = fg_style;   /* phase L: DisplayHost SW surfaces are BGRA (MEASURED) */
    /* lab 2 glass phase N: every glass takes its material from its own glassBackground inputs (glass_hint.m "P"); one global model
     * (glass_cpu.c fg_material). Without a P line (no hint matched) the default material of the scene's appearance is used. */
    if (g_mat) {
        sh.pm = 1; sh.pm_black = g_mat->black; sh.pm_white = g_mat->white; sh.pm_sat = g_mat->sat > 0 ? g_mat->sat : 1.f;
        memcpy(sh.pm_fill, g_mat->fill, sizeof(sh.pm_fill)); sh.pm_blur = g_mat->blur; sh.pm_refr = g_mat->refr_op; sh.pm_tone = g_mat->tone; sh.pm_clamp = g_mat->clampv;
        if (!(sh.pm_white > sh.pm_black)) sh.pm = 0;
        sh.pm_shadow = g_mat->sdr_shadow > 0 && g_mat->sdr_shadow < 1 ? g_mat->sdr_shadow : 0;   /* lab 2 t128: the group's own shadow */
        sh.pm_shadow_r = g_mat->shadow_r > 0 && g_mat->shadow_r < 200 ? g_mat->shadow_r : 0;
        if (g_mat->in_h > 0 && g_mat->in_h < 200 && fabsf(g_mat->in_amt) < 400) { sh.pm_in_amt = g_mat->in_amt; sh.pm_in_h = g_mat->in_h; }   /* glass-3 */
        sh.pm_fill_blur = g_mat->fill_blur; sh.pm_fill_light = g_mat->fill_light; sh.pm_fill_dark = g_mat->fill_dark; sh.pm_fill_norm = g_mat->fill_norm;
        sh.pm_max_luma = g_mat->max_luma;
        sh.pm_ring_op = g_mat->ring_op; sh.pm_ring_blur = g_mat->ring_blur; sh.pm_ring_width = g_mat->ring_width;
        sh.pm_ring_off = g_mat->ring_off; sh.pm_ring_mask = g_mat->ring_mask;
        sh.pm_bo0 = g_mat->bo0; sh.pm_bo1 = g_mat->bo1; sh.pm_bd0 = g_mat->bd0; sh.pm_bd1 = g_mat->bd1;
        sh.pm_cell = g_mat->bscale * (fl_screen_is_pad() ? 2.f : 3.f);   /* the capture on the real screen, whatever we draw at */
    }
    fg_state *st = fg_slot_for(sh.x[0] + sh.w[0] / 2, sh.y[0] + sh.h[0] / 2, sh.w[0], sh.h[0], kpass, now);
    double t0 = (double)fg_now();
    /* the device-pixel destination: the filter destination itself (k = 1) or its upsampled copy */
    uint8_t *top = d.px; long tst = d.st; int tx0 = d.x0, ty0 = d.y0, tw = d.w, th = d.h;
    const int nx_legacy = up > 1 && fg_nx_legacy(), nx_direct = nx_pass && !nx_legacy;   /* lab 2 t129 */
    if (k > 1) {
        /* phase D (MEASURED g49: up to ~20 ms/call when the whole 327x642 output was resampled at k = 4): resample only
         * the input's rect within the output */
        int sx = RD(int, s0, SF(0x30)), sy = RD(int, s0, SF(0x34)), sx1 = sx + RD(int, s0, SF(0x28)), sy1 = sy + RD(int, s0, SF(0x2c));
        if (sx < d.x0) sx = d.x0; if (sy < d.y0) sy = d.y0; if (sx1 > d.x0 + d.w) sx1 = d.x0 + d.w; if (sy1 > d.y0 + d.h) sy1 = d.y0 + d.h;
        if (sx1 <= sx || sy1 <= sy) return;
        d.px += (long)(sy - d.y0) * d.st + (long)(sx - d.x0) * 4; d.x0 = sx; d.y0 = sy; d.w = sx1 - sx; d.h = sy1 - sy;
        if (!fg_upsample(&d, k, &top, &tst)) return;
        tx0 = d.x0 * k; ty0 = d.y0 * k; tw = d.w * k; th = d.h * k;
    }
    if (nx_pass) {   /* lab 2 t118: the 1x view of the capture box (in the output, N px); t129: or its own scale */
        int sx = RD(int, s0, SF(0x30)), sy = RD(int, s0, SF(0x34)), sx1 = sx + RD(int, s0, SF(0x28)), sy1 = sy + RD(int, s0, SF(0x2c));
        if (nxdev) {   /* t134: the capture box from the input's N px to the output's (the render's); shaded at the render's N */
            float r = fg_render_n / up;
            sx = (int)floorf(sx * r); sy = (int)floorf(sy * r); sx1 = (int)ceilf(sx1 * r); sy1 = (int)ceilf(sy1 * r);
            up = (float)fg_render_n;
        }
        {   /* lab 2 t128: and the shadow's box (points x N), so the native shot draws the shadow as far as the 1x frame does */
            float bx0, by0, bx1, by1; fg_shadow_box(&sh, &fg_tune, &bx0, &by0, &bx1, &by1);
            int qx0 = (int)floorf(bx0 * up), qy0 = (int)floorf(by0 * up), qx1 = (int)ceilf(bx1 * up), qy1 = (int)ceilf(by1 * up);
            if (qx0 < sx) sx = qx0; if (qy0 < sy) sy = qy0; if (qx1 > sx1) sx1 = qx1; if (qy1 > sy1) sy1 = qy1;
        }
        if (sx < d.x0) sx = d.x0; if (sy < d.y0) sy = d.y0; if (sx1 > d.x0 + d.w) sx1 = d.x0 + d.w; if (sy1 > d.y0 + d.h) sy1 = d.y0 + d.h;
        if (sx1 <= sx || sy1 <= sy) return;
        /* an output wider or taller than the screen at this factor is in another pixel space (phase I's device-sized output for an
         * unlifted backdrop): left untouched, as the 1x path leaves it */
        if (d.w > FL_FRAMEBUFFER_W * up + 16 || d.h > FL_FRAMEBUFFER_H * up + 16) {
            if (fg_nx_log++ < 8) fprintf(stderr, "frostline-glass-ca native: scale %.2f output %dx%d is not in its space, left plain\n", up, d.w, d.h);
            return;
        }
        d.px += (long)(sy - d.y0) * d.st + (long)(sx - d.x0) * 4; d.x0 = sx; d.y0 = sy; d.w = sx1 - sx; d.h = sy1 - sy;
        if (!nx_legacy) { top = d.px; tst = d.st; tx0 = d.x0; ty0 = d.y0; tw = d.w; th = d.h; }   /* lab 2 t129: shaded at N */
        else {
        if (!fg_nx_down(&d, up, &tx0, &ty0, &tw, &th)) return;
        top = fg_nx1; tst = (long)tw * 4;
        }
        if (fg_nx_log++ < 8) fprintf(stderr, "frostline-glass-ca native: scale %.2f out=%d,%d %dx%d view=%d,%d %dx%d first=%.1f,%.1f,%.1fx%.1f\n",
                                     up, d.x0, d.y0, d.w, d.h, tx0, ty0, tw, th, sh.x[0], sh.y[0], sh.w[0], sh.h[0]);
    }
    if (fg_dump_on) fg_dump(top, tst, tx0, ty0, tw, th, &sh, st, (int)(((fg_slot *)((char *)st - offsetof(fg_slot, st))) - fg_slots), nx_direct ? up : 1.f);
    fg_stats stats;
    /* SHOWCASE-1 x-ray: off unless FROSTLINE_GLASS_DIAG_DIR is set and its frostline-glass-xray-on exists; then one recorded (cache-bypassing, byte-identical) render per slot per arming */
    fg_xray xrb; float *xplanes = NULL; int xslot = (int)(((fg_slot *)((char *)st - offsetof(fg_slot, st))) - fg_slots);
    if (fg_xray_on && xslot >= 0 && xslot < 24 && !(fg_xray_done & (1u << xslot)) && tw > 0 && th > 0) {
        size_t pn = (size_t)tw * th * 4;
        xplanes = calloc(pn * 9, sizeof(float));
        if (xplanes) {
            memset(&xrb, 0, sizeof(xrb)); xrb.rw = tw; xrb.rh = th;
            xrb.backdrop = xplanes; xrb.blur = xplanes + pn; xrb.refr = xplanes + 2 * pn; xrb.face = xplanes + 3 * pn; xrb.hl = xplanes + 4 * pn;
            xrb.rim = xplanes + 5 * pn; xrb.edge = xplanes + 6 * pn; xrb.out = xplanes + 7 * pn;
            fg_xray_req = &xrb;
        }
    }
    fg_shadow_soft_clip = k > 1 || nx_pass;   /* lab 2 t128: those destinations are windows into the output */
    fg_luma_bucket_set();   /* lab 3 v185 */
    fg_screen_w = FL_SCREEN_PX_W * (k > 1 ? k : 1); fg_screen_h = FL_SCREEN_PX_H * (k > 1 ? k : 1);
    if (nx_direct) {   /* lab 2 t129: N px per point; the slot's luma, held */
        fg_screen_w = (int)lrintf(FL_SCREEN_PX_W * up); fg_screen_h = (int)lrintf(FL_SCREEN_PX_H * up);
        fg_nx_st.used = st->used; fg_nx_st.L_cur = st->L_cur; fg_nx_st.L_target = st->L_target; fg_nx_st.L_pending = st->L_pending;
        fg_nx_st.last_luma_ns = st->last_luma_ns; fg_nx_st.last_ease_ns = st->last_ease_ns; fg_nx_st.luma_bucket = st->luma_bucket;
        int fz = fg_cpu_freeze; fg_cpu_freeze = 1; fg_pxpt = up;
        fg_render(top, tst, tx0, ty0, tw, th, &sh, &fg_tune, &fg_nx_st, now, &stats);
        fg_pxpt = 1.f; fg_cpu_freeze = fz;
    } else
    fg_render(top, tst, tx0, ty0, tw, th, &sh, &fg_tune, st, now, &stats);
    fg_shadow_soft_clip = 0;
    {   /* lab 4 L4-0089: fg_render reads and writes the shapes' union grown by m = 0.2 h; the face's easing marks it animated */
        float m = 0.2f * sh.hh;
        for (int q = 0; q < sh.n; q++) fg_area_add(&area, sh.x[q] - m, sh.y[q] - m, sh.w[q] + 2 * m, sh.h[q] + 2 * m);
        float bx0, by0, bx1, by1; fg_shadow_box(&sh, &fg_tune, &bx0, &by0, &bx1, &by1);   /* lab 2 t128: and the shadow beyond it */
        fg_area_add(&area, bx0, by0, bx1 - bx0, by1 - by0);
        area.anim = st->L_cur != st->L_target;
    }
    fg_xray_req = NULL;
    int x_tint = 0, x_lens = 0;
    const float luma_is = nx_direct ? fg_nx_st.L_cur : st->L_cur, luma_to = nx_direct ? fg_nx_st.L_cur : st->L_target;
    if (!(tint_m && fg_tune.tint_on >= 0.5f)) fg_said_fill(&said, &sh, NULL, NULL, 0, luma_is, luma_to);
    if (tint_m && fg_tune.tint_on >= 0.5f) {   /* lab 2 glass phase M: SwiftUI tint over the glass (glass_hint.m "T") */
        fg_shape ts = sh;
        if (tint_g && tint_g->ntr > 0) fg_tint_keep(&ts, tint_g);   /* lab 2 t140: only the tinted elements */
        fg_said_fill(&said, &sh, &ts, tint_m, tint_op, luma_is, luma_to);
        if (k > 1) for (int q = 0; q < ts.n; q++) { ts.x[q] *= k; ts.y[q] *= k; ts.w[q] *= k; ts.h[q] *= k; }
        if (nx_direct) for (int q = 0; q < ts.n; q++) {   /* lab 2 t129 */
            ts.x[q] *= up; ts.y[q] *= up; ts.w[q] *= up; ts.h[q] *= up; for (int c = 0; c < 4; c++) if (ts.cr[q][c] > 0) ts.cr[q][c] *= up;
        }
        fg_tint_over(top, tst, tx0, ty0, tw, th, &ts, tint_m, tint_op, &stats);
        x_tint = 1;
    }
    /* the selected-tab lens is the app's own CABackdropLayer (gaussianBlur + colorMatrix), drawn by CA; FROSTLINE_GLASS_LENS=1 (diagnostic) draws it
     * here as well, with the spec's MEASURED lens inputs (blur 2, saturation 1.08, +0.135) */
    if (!fg_lens_off && best >= 0) {
        float ux0 = 1e9f, uy0 = 1e9f, ux1 = -1e9f, uy1 = -1e9f;
        for (int q = 0; q < sh.n; q++) {
            ux0 = fminf(ux0, sh.x[q]); uy0 = fminf(uy0, sh.y[q]); ux1 = fmaxf(ux1, sh.x[q] + sh.w[q]); uy1 = fmaxf(uy1, sh.y[q] + sh.h[q]);
        }
        for (int i = 0; i < fg_nlenses; i++) {
            fg_vhint *l = &fg_lenses[i];
            float lx = l->x + l->w / 2, ly = l->y + l->h / 2;
            if (lx < ux0 || lx > ux1 || ly < uy0 || ly > uy1) continue;
            fg_stats ls;
            { float lm = 3 * 2.f + 1; fg_area_add(&area, l->x - lm, l->y - lm, l->w + 2 * lm, l->h + 2 * lm); }   /* L4-0089 */
            { float u = nx_direct ? up : 1.f; fg_lens(top, tst, tx0, ty0, tw, th, l->x * u, l->y * u, l->w * u, l->h * u, 2.f * u, 1.08f, 0.135f, &ls); }
            x_lens = 1;
            fg_t.lcalls++; fg_t.lens += ls.blur_ms;
        }
    }
    if (xplanes) {
        if (xrb.rw > 0 && xrb.rh > 0 && xrb.rw * xrb.rh <= tw * th && xrb.rx >= tx0 && xrb.ry >= ty0) {
            float *post = NULL;
            if (x_tint || x_lens) {   /* the region after glass_ca.c's own passes over fg_render's output */
                post = xplanes + 8 * (size_t)tw * th * 4;
                const int ri = sh.bgra ? 2 : 0, bi = sh.bgra ? 0 : 2;
                for (int y = 0; y < xrb.rh; y++) {
                    const uint8_t *row = top + (long)(xrb.ry - ty0 + y) * tst + (long)(xrb.rx - tx0) * 4;
                    for (int x = 0; x < xrb.rw; x++) {
                        float *q = post + ((size_t)y * xrb.rw + x) * 4;
                        q[0] = row[x * 4 + ri] / 255.f; q[1] = row[x * 4 + 1] / 255.f; q[2] = row[x * 4 + bi] / 255.f; q[3] = row[x * 4 + 3] / 255.f;
                    }
                }
            }
            fg_xray_write(&xrb, post, xslot, now, k, tx0, ty0, tw, th, &d, scale, nx_direct ? up : 1.f, &sh, x_tint, x_lens, fg_t.calls + 1);
            fg_xray_done |= 1u << xslot;
        }
        free(xplanes);
    }
    if (k > 1) fg_downsample(&d, k);
    if (nx_legacy) fg_nx_up(&d, up, tx0, ty0, tw, th, &sh);   /* lab 2 t118 (t129: FROSTLINE_GLASS_NATIVE=1x only) */
    fg_t.calls++; fg_t.reused += stats.reused; fg_t.capture += stats.capture_ms; fg_t.blur += stats.blur_ms;
    fg_t.shade += stats.shade_ms; fg_t.total += ((double)fg_now() - t0) / 1e6; fg_t.px += stats.region_px;
    if (fg_t.calls <= 12 || fg_t.calls % 50 == 0 || fg_new_geometry(H, cx0, cy0, cw, ch, best))
        fprintf(stderr, "frostline-glass-ca glass n=%ld h=%.1f sat=%.2f scale=%.2f coarse=%.0f,%.0f,%.0fx%.0f hint=%d shapes=%d tinted=%d sdfm=%d style=%d first=%.1f,%.1f,%.1fx%.1f cr=%.1f,%.1f,%.1f,%.1f/%u L=%.3f reused=%d tint=%d smooth=%.1f pm=%d b=%.3f w=%.3f f=%.2f br=%.2f ms=%.3f\n",
                fg_t.calls, H, sat, scale, cx0, cy0, cw, ch, best, sh.n, sh.tinted, sh.sdfm, sh.style, sh.x[0], sh.y[0], sh.w[0], sh.h[0], sh.cr[0][0], sh.cr[0][1], sh.cr[0][2], sh.cr[0][3], sh.ccont[0], st->L_cur,
                stats.reused, tint_m != NULL, sh.smooth, sh.pm, sh.pm_black, sh.pm_white, sh.pm_fill[3], sh.pm_blur, ((double)fg_now() - t0) / 1e6);
    if (fg_t.calls % 50 == 0) fg_report();
}

/* variableBlur: the progressive blur is written into the filter output (see fg_out_dest) in backdrop pixels
 * (rect and radius scaled by the backdrop scale); the original (SW streak noise, phase A) is not called, so no
 * ghost source remains (phase C ghosting = the original's output over a cleared input). */
static void fg_vb_render(const void *self, const void *filter, const void *layer, void *ctx, float f, void **surfaces,
                         float *offsets, const void *src_layer, int flag, const void *cm, const void *shape1,
                         const void *shape2, float *fl, void **out) {
    uint64_t now = fg_now();
    fg_load_hints(now);
    if (!surfaces || !surfaces[0] || !filter || !ctx || fg_vb_original) {
        if (surfaces && surfaces[0]) {   /* L4-0089: the original samples the captured backdrop as well */
            float sc = (offsets && offsets[0] > 0 ? offsets[0] : 1.f) * fg_render_n; fg_area a = {0, 0, 0, 0}; fg_area_capture(&a, surfaces[0], sc); fg_area_note(&a, 0, now);
        }
        fg_vb_orig(self, filter, layer, ctx, f, surfaces, offsets, src_layer, flag, cm, shape1, shape2, fl, out);
        return;
    }
    void *s0 = surfaces[0];
    __attribute__((cleanup(fg_said_fin))) fg_said said; memset(&said, 0, sizeof(said));
    if (fg_said_on) { said.layer = fg_said_layer(layer); said.gen = fg_rgen; }
    const void *kva = RD(void *, filter, 0x28);
    float radius = kva ? (float)fg_get_float(kva, A_RADIUS, 0) : 0;
    float scale = (offsets && offsets[0] > 0 ? offsets[0] : 1.f) * fg_render_n;
    uint64_t vnow = fg_now(); fg_area_scope area = {0, 0, 0, 0, 0, vnow}; fg_area_capture(&area, s0, scale);   /* L4-0089: the captured backdrop */
    fg_dst d; int seeded = 0;
    int dk = fg_out_dest(ctx, s0, &d, &seeded, 0, 0, 1, 1.f);
    if (!dk) return;
    float cx0 = RD(int, s0, SF(0x30)) / scale, cy0 = RD(int, s0, SF(0x34)) / scale;
    float cw = RD(int, s0, SF(0x28)) / scale, ch = RD(int, s0, SF(0x2c)) / scale;
    int best = -1; float bd = 1e9f;
    for (int i = 0; i < fg_nvhints; i++) {
        fg_vhint *v = &fg_vhints[i];
        float dd = fabsf(v->x + v->w / 2 - (cx0 + cw / 2)) + fabsf(v->y + v->h / 2 - (cy0 + ch / 2));
        if (dd < bd && dd < 60) { bd = dd; best = i; }
    }
    float x = cx0, y = cy0, w = cw, h = ch;
    if (best >= 0) { x = fg_vhints[best].x; y = fg_vhints[best].y; w = fg_vhints[best].w; h = fg_vhints[best].h; }
    if (radius <= 0 || w <= 0 || h <= 0) return;
    fg_stats stats;
    fg_vblur(d.px, d.st, d.x0, d.y0, d.w, d.h, x * scale, y * scale, w * scale, h * scale, radius * scale, 0.f, &stats);
    said.drawn = 2; said.soft[0] = x; said.soft[1] = y; said.soft[2] = w; said.soft[3] = h; said.soft[4] = radius;
    fg_area_add(&area, x, y, w, h);   /* L4-0086, L4-0089: fg_vblur reads its rect (noted on return) */
    fg_t.vcalls++; fg_t.vblur += stats.blur_ms;
    if (fg_t.vcalls <= 6)
        fprintf(stderr, "frostline-glass-ca vblur n=%ld radius=%.2f scale=%.3f src=%s cur=%d,%d %dx%d hint=%d rect=%.0f,%.0f,%.0fx%.0f out=%p ms=%.3f\n",
                fg_t.vcalls, radius, scale, dk == 1 ? (seeded ? "ctx+0x2b0(seeded)" : "ctx+0x2b0") : "ctx+0x9e0", d.x0, d.y0, d.w, d.h, best,
                x, y, w, h, (void *)out, stats.blur_ms);
}

/* lab 4 L4-0089: QuartzCore's own gaussian blur (a CABackdropLayer's gaussianBlur filter, e.g. a sheet grabber's vibrancy blur,
 * or a blurred layer) is recorded as a sample area exactly like the glass capture, so DisplayHost's damage path grows a clip that
 * touches it to all of it; the blur itself is CA's, called unchanged. The area is its input surface (surfaces[0] at the filter
 * scale offsets[0]) grown by FG_GAUSS_REACH x inputRadius. MEASURED (probe sheet-large grabber: colorMatrix + gaussianBlur 30,
 * scale 0.25, input 48x28 px): a clip covering the input plus 8 or 12 px still rendered the grabber wrong in every clipped frame,
 * 16-24 px verified with transient (late) differences, and the input grown by 2 x 30 px verified with none. INFERRED: the
 * backdrop capture behind it reaches about the blur radius beyond its input (CA's edge-replication source rect,
 * desired_src_edge_replication +0x262efc); 2 x inputRadius is the measured margin, not a derivation from that code. */
static int fg_gauss_log;
#ifndef FG_GAUSS_REACH
#define FG_GAUSS_REACH 2.f
#endif
/* parityfix-B r4: a gaussianBlur with no colour matrix (a backdrop's: UIKit and SwiftUI card and button backgrounds) in a
 * native render (`screenshot --native`, XCTest's screenshots at app scale, `record --native`). CA is handed the backdrop
 * scale without the render's N while its surfaces are N times larger, and its software blur left such an output darker than
 * the captured page with dark bands inside the edges (MEASURED SwiftRadio cards at 3x: capture mean 27 alpha 119, output
 * mean 22, edge 15; the Mac's card 38-46). Scaling CA's two scale inputs by N fixed those cards and broke other blurs, so
 * CA's inputs stay as they are and the blur is drawn here from the capture, sigma = inputRadius x backdrop scale x N.
 * Presented 1x frames and blurs with a colour matrix stay CA's. Off with FROSTLINE_GLASS_NATIVE=0. */
static int fg_ngb_log;
static int fg_native_gauss(const void *filter, void *ctx, void *s0, float backdrop) {
    fg_load_hints(fg_now());
    const void *kva = RD(void *, filter, 0x28);
    const float r = kva && fg_get_float ? (float)fg_get_float(kva, A_RADIUS, 0) : 0;
    const uint8_t *sp = RD(uint8_t *, s0, SF(0xa0)); const long sst = RD(long, s0, SF(0x98));
    const int sx = RD(int, s0, SF(0x30)), sy = RD(int, s0, SF(0x34)), sw = RD(int, s0, SF(0x28)), sh = RD(int, s0, SF(0x2c));
    fg_dst d; int seeded = 0;
    if (!(r > 0 && r < 512) || !sp || sw > 8192 || sh > 8192 || sst < (long)sw * 4 || !fg_out_dest(ctx, s0, &d, &seeded, -1, -1, 0, 1.f) ||
        d.px == sp || !fg_own_blur_output(sx, sy, sw, sh, d.x0, d.y0, d.w, d.h)) return 0;
    /* a layer filter's output is the surface its layer is drawn into, with the page already in it (MEASURED r14, Damus 06-eula: a
     * SwiftUI .blur(radius: 70), capture 1208x2625 at -1,-1, output 1206x2622 at 0,0; redrawing it from the capture left a black
     * page): leave to CA an output that is most of the screen, or that holds opaque pixels where the capture does not */
    static int left_log;
    if (fg_output_is_page(d.w, d.h, RD(int, ctx, DST(0xa10)), RD(int, ctx, DST(0xa14))) ||
        fg_dest_holds_page(d.px, d.st, d.x0, d.y0, d.w, d.h, sp, sst, sx, sy, sw, sh)) {
        if (left_log++ < 8) fprintf(stderr, "frostline-glass-ca native gauss left to CA: its output is or holds the page, radius=%.2f capture %dx%d at %d,%d out %dx%d at %d,%d\n",
                                    r, sw, sh, sx, sy, d.w, d.h, d.x0, d.y0);
        return 0;
    }
    /* the output's rect of the capture, blurred with clamped edges. The ring outside it stays out: blurred with the rest
     * (sigma 88 px on a 110 px capture) it left BackyardBirds' button backgrounds faint (MEASURED r4, mean alpha 245) */
    for (int y = 0; y < d.h; y++)
        memcpy(d.px + (long)y * d.st, sp + (long)(d.y0 - sy + y) * sst + (long)(d.x0 - sx) * 4, (size_t)d.w * 4);
    const float sigma = r * fg_tune.gauss_k * backdrop * fg_render_n;
    fg_gauss_rect(d.px, d.st, d.x0, d.y0, d.w, d.h, d.x0, d.y0, d.w, d.h, sigma, NULL);
    if (fg_ngb_log++ < 8) fprintf(stderr, "frostline-glass-ca native gauss: radius=%.2f backdrop=%.3f n=%d sigma=%.1f px %dx%d\n",
                                  r, backdrop, fg_render_n, sigma, sw, sh);
    return 1;
}
static void fg_gauss_render(const void *self, const void *filter, const void *layer, void *ctx, float f, void **surfaces,
                            float *offsets, const void *src_layer, int flag, const void *cm, const void *shape1,
                            const void *shape2, float *fl, void **out) {
    if (surfaces && surfaces[0]) {
        float sc = (offsets && offsets[0] > 0 ? offsets[0] : 1.f) * fg_render_n; fg_area a = {0, 0, 0, 0}; fg_area_capture(&a, surfaces[0], sc);
        /* the blur's own reach: inputRadius (points = device pixels at 1x), twice over (FG_GAUSS_REACH) */
        const void *kva = filter ? RD(void *, filter, 0x28) : NULL;
        float r = kva && fg_get_float ? (float)fg_get_float(kva, A_RADIUS, 0) : 0;
        if (r > 0 && r < 512 && a.x1 > a.x0) { float m = FG_GAUSS_REACH * r; a.x0 -= m; a.y0 -= m; a.x1 += m; a.y1 += m; }
        fg_area_note(&a, 0, fg_now());
        if (fg_gauss_log < 24) {
            fg_gauss_log++;
            fprintf(stderr, "frostline-glass-ca gauss n=%d radius=%.2f s0=%d,%d %dx%d scale=%.3f area=%.0f,%.0f,%.0fx%.0f top=%d,%d %dx%d\n", fg_gauss_log, r,
                    RD(int, surfaces[0], SF(0x30)), RD(int, surfaces[0], SF(0x34)), RD(int, surfaces[0], SF(0x28)), RD(int, surfaces[0], SF(0x2c)),
                    sc, a.x0, a.y0, a.x1 - a.x0, a.y1 - a.y0, RD(int, ctx, DST(0xa08)), RD(int, ctx, DST(0xa0c)), RD(int, ctx, DST(0xa10)), RD(int, ctx, DST(0xa14)));
        }
    }
    if (fg_render_n > 1 && !cm && !fg_nx_off() && surfaces && surfaces[0] && filter && ctx &&
        fg_native_gauss(filter, ctx, surfaces[0], offsets && offsets[0] > 0 ? offsets[0] : 1.f)) return;
    /* lab 2 t138: the blur and the filter's colour matrix (cm, CA::ColorMatrix 4x5) drawn here, into the filter output seeded from
     * the capture as variableBlur does, sigma = inputRadius in the backdrop's pixels. CA's software gaussian spread the selected tab
     * pill's colour ~20 pt past the poster edge under it as a flat cast (MEASURED an RN app home, 3x native, content-matched with the
     * iOS 26.5 sim: pill right half (61,55,55) -> (62,59,60), sim (61,59,60); R-G 30 pt right of the edge 6 -> 2, sim 1). */
    if (surfaces && surfaces[0] && filter && ctx) {
        fg_load_hints(fg_now());
        void *s0 = surfaces[0];
        /* lab 2 t149 (MEASURED Damus 06-eula, gself diag): a layer filter (SwiftUI .blur, radius 70, no colour matrix) renders onto the
         * surface the layer is drawn into (402x874, already holding the white page), not into an output of its own; seeding that
         * surface from the layer's content replaced the page with the layer's transparent pixels (dark page, 4 of 4 runs). The blur
         * here is only for a filter output of its own (output rect = capture rect, e.g. the selected-tab pill); the rest stays CA's. */
        fg_dst dq; int sq = 0;
        int own = fg_out_dest(ctx, s0, &dq, &sq, -1, -1, 0, 1.f) && dq.x0 == RD(int, s0, SF(0x30)) && dq.y0 == RD(int, s0, SF(0x34)) &&
                  dq.w == RD(int, s0, SF(0x28)) && dq.h == RD(int, s0, SF(0x2c));
        if (own && !fg_gauss_original && fg_tune.gauss_self >= 0.5f) {
            const void *kva = RD(void *, filter, 0x28);
            float r = kva && fg_get_float ? (float)fg_get_float(kva, A_RADIUS, 0) : 0;
            fg_dst d; int seeded = 0;
            if (r >= 0 && r < 512 && fg_out_dest(ctx, s0, &d, &seeded, 0, 0, 1, 1.f)) {
                float sg = r * fg_tune.gauss_k * (offsets && offsets[0] > 0 ? offsets[0] : 1.f) * fg_render_n;
                fg_gauss_rect(d.px, d.st, d.x0, d.y0, d.w, d.h, RD(int, s0, SF(0x30)), RD(int, s0, SF(0x34)), RD(int, s0, SF(0x28)), RD(int, s0, SF(0x2c)),
                              sg, (const float *)cm);
                return;
            }
        }
    }
    fg_gauss_orig(self, filter, layer, ctx, f, surfaces, offsets, src_layer, flag, cm, shape1, shape2, fl, out);
}
/* every vtable slot in QuartzCore's constant data [lo, hi) that holds base + fn becomes replacement (the classes sharing that
 * render); returns the number patched, 0 none found */
static int fg_patch_all(const struct dh_img *qc, uintptr_t lo, uintptr_t hi, uintptr_t fn, void *replacement, void **orig) {
    long page = sysconf(_SC_PAGESIZE); int n = 0; uintptr_t base = qc->base;
    /* clamp [lo, hi) to the segment that holds lo (on-disk offsets relative to the __TEXT vmaddr, as every pin here); lab 2
     * t176: then the loaded address of that range, which a cached QuartzCore moves (dh_img_addr; identity uncached) */
    uint64_t s1 = dh_img_seg_end(qc, lo);
    if (!s1) return -1;
    if (hi > s1) hi = s1;
    uintptr_t at = dh_img_addr(qc, lo, hi - lo);
    if (!at) return -1;
    for (uintptr_t a = at; a < at + (hi - lo); a += 8) {
        if (*(uintptr_t *)a != base + fn) continue;
        uintptr_t pg = a & ~(uintptr_t)(page - 1);
        if (mprotect((void *)pg, (size_t)page, PROT_READ | PROT_WRITE)) continue;
        *orig = (void *)(base + fn); *(uintptr_t *)a = (uintptr_t)replacement; n++;
        mprotect((void *)pg, (size_t)page, PROT_READ);
    }
    return n;
}

static int fg_patch_slot(const struct dh_img *qc, uintptr_t vtable, uintptr_t fn, void *replacement, void **orig) {
    uintptr_t base = qc->base, *vt = (uintptr_t *)dh_img_addr(qc, vtable, 40 * sizeof(uintptr_t));   /* lab 2 t176 */
    if (!vt) return -3;
    int slot = -1;
    for (int i = 0; i < 40; i++) if (vt[i] == base + fn) { slot = i; break; }
    if (slot < 0) return -1;
    long page = sysconf(_SC_PAGESIZE);
    uintptr_t pg = ((uintptr_t)&vt[slot]) & ~(uintptr_t)(page - 1);
    if (mprotect((void *)pg, (size_t)page, PROT_READ | PROT_WRITE)) return -2;
    *orig = (void *)vt[slot];
    vt[slot] = (uintptr_t)replacement;
    mprotect((void *)pg, (size_t)page, PROT_READ);
    return slot;
}

/* the LC_UUID of a loaded image; 1 found */
static int fg_image_uuid(const struct mach_header *mh, unsigned char uuid[16]) {
    const struct mach_header_64 *h = (const struct mach_header_64 *)mh; const unsigned char *c = (const unsigned char *)(h + 1);
    for (uint32_t i = 0; i < h->ncmds; i++, c += ((const struct load_command *)c)->cmdsize)
        if (((const struct load_command *)c)->cmd == LC_UUID) { memcpy(uuid, c + 8, 16); return 1; }
    return 0;
}

static void fg_image_added(const struct mach_header *mh, intptr_t slide) {
    (void)slide;
    Dl_info info;
    if (fg_installed || !dladdr(mh, &info) || !info.dli_fname || !strstr(info.dli_fname, "QuartzCore.framework/QuartzCore")) return;
    uintptr_t base = (uintptr_t)mh;
    void *h = dlopen(info.dli_fname, RTLD_NOLOAD | RTLD_LAZY);
    void *start = h ? dlsym(h, "CARenderServerStart") : NULL;
    unsigned char uuid[16] = {0}; const struct fg_build *row = fg_image_uuid(mh, uuid) ? fg_build_of(uuid) : NULL;
    if (!row) { fprintf(stderr, "frostline-glass-ca refuse: no row for this QuartzCore\n"); return; }
    if ((uintptr_t)start != base + row->start) {
        fprintf(stderr, "frostline-glass-ca refuse: CARenderServerStart at +0x%lx, pinned +0x%x\n", (unsigned long)((uintptr_t)start - base), row->start);
        return;
    }
    struct dh_img qc;   /* lab 2 t176: the vtables are in __DATA_CONST, which a cached QuartzCore moves */
    if (row->cache_only ? dh_img_cache_only(&qc, mh) : dh_img_open(&qc, mh, info.dli_fname)) {
        fprintf(stderr, "frostline-glass-ca refuse: %s\n", qc.why);
        return;
    }
    fg_q = row;
    fg_tune_start();
    fg_get_float = (kva_get_float_fn)(base + row->kva_get_float);
    fg_qc_base = base;
    int a = fg_patch_slot(&qc, row->gb_vtable, row->gb_render, (void *)&fg_gb_render, (void **)&fg_gb_orig);
    int b = fg_patch_slot(&qc, row->vb_vtable, row->vb_render, (void *)&fg_vb_render, (void **)&fg_vb_orig);
    /* L4-0089: the vtables sit in [QC_VB_VTABLE & ~0xffff, +0x10000) with the two above (MEASURED 23F77) */
    int g = fg_patch_all(&qc, row->gauss_from, (uintptr_t)row->gauss_from + 0x10000, row->gauss_render,
                         (void *)&fg_gauss_render, (void **)&fg_gauss_orig);
    fg_said_on = fg_said_known((const void *)(base + FG_SAID_AT_NODE), (const void *)(base + FG_SAID_AT_HANDLE));
    fg_installed = 1;
    fprintf(stderr, "frostline-glass-ca installed base=%p glass_slot=%d vblur_slot=%d gauss_slots=%d cached=%d said=%d pid=%d\n", (void *)base, a, b, g, qc.cached, fg_said_on, getpid());
}

__attribute__((constructor)) static void frostline_glass_ca_install(void) {
    _dyld_register_func_for_add_image(fg_image_added);
}
