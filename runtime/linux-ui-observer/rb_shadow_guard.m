/*
 * lab 2 t130 (#612 class memory runaway): a SwiftUI shadow or blur under a near-zero scale no longer asks RenderBox's CPU
 * renderer for a gigabyte coverage mask.
 *
 * Without a Metal device for RenderBox, SwiftUI draws its drawing layers through _TtC7SwiftUI...CGDrawingLayer, i.e.
 * RenderBox's CoreGraphics renderer. That renderer builds a shadow's coverage mask (RB::Coverage::Primitive::make_image_mask)
 * in the shape's local space with the radius in device pixels, then warps it into place (vImage shear). A shadow under a
 * scaleEffect that a spring drives through 0 therefore asks for about (radius/scale)^2 pixels. MEASURED lab 2 t130, sealed
 * 4.37.2 r3, TapLedger AuthHeroStage (a 5.5 pt circle with a 10 pt shadow, layer 320x96 at scale 1): scale -4.9e-4 = 0.84 s
 * per draw, -7.8e-5 = one draw from 0.63 to 6+ GB in 7 s (rsswatch saw 20.3 GB and an OOM kill on 4.37.2). On a Mac the
 * simulator's RenderBox draws on the host GPU and never builds that mask.
 * Here RBDrawingStateAddShadowStyle{,2,3} and RBDrawingStateAddBlurFilter return without adding the style when the state's
 * smallest scale (smaller singular value of RBDrawingStateGetCTM) is below FROSTLINE_RB_MIN_SCALE (default 0.005, 1/200): a
 * shape drawn there is sub-pixel (a 200 pt shape is 1 pt), so the frame is the same within a level.
 * It asks the drawing's smaller scale only, never how large the shape is. So a Canvas that draws in large units of its own (scaled
 * to 1/201, a shape 40,000 units wide: 200 pt on the screen) has no shadow here although iOS shows one.
 *
 * Mechanism: SwiftUICore's symbol pointers for those four functions are rebound to trampolines that save the argument
 * registers, ask rbg_skip(state) and then return or tail-branch to RenderBox (signatures need not be known).
 * Kill-switch: FROSTLINE_RB_MIN_SCALE=0 (app child). FROSTLINE_RBGUARD_VERBOSE=1 logs every skip; otherwise 1-4 and powers
 * of two, as "frostline-rbguard skip".
 */
#include <CoreGraphics/CoreGraphics.h>
#include <mach-o/dyld.h>
#include <mach-o/loader.h>
#include "fl_image_name.h"
#include "shared_slots.h"
#include <dlfcn.h>
#include <math.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <unistd.h>
typedef CGAffineTransform (*getctm_t)(void *);
static getctm_t g_getctm; static double g_min = 0.005; static int g_verbose; static unsigned long g_skips;
__attribute__((visibility("hidden"))) void *rbg_orig[4];
__attribute__((visibility("hidden"))) int rbg_skip(void *state, int which) {
    (void)which; if (!state || !g_getctm) return 0;
    CGAffineTransform t = g_getctm(state);
    double p = t.a * t.a + t.b * t.b + t.c * t.c + t.d * t.d, det = fabs(t.a * t.d - t.b * t.c);
    double disc = p * p - 4 * det * det; double smin = sqrt(fmax(0, (p - sqrt(fmax(0, disc))) / 2));
    if (!(smin < g_min)) return 0;
    unsigned long n = __sync_add_and_fetch(&g_skips, 1);
    if (g_verbose || n <= 4 || !(n & (n - 1)))
        fprintf(stderr, "frostline-rbguard skip n=%lu fn=%d smin=%.3g ctm=[%.4g %.4g %.4g %.4g]\n", n, which, smin, t.a, t.b, t.c, t.d);
    return 1;
}
#define TRAMP(N) \
__attribute__((naked, visibility("hidden"))) void rbg_tramp##N(void) { __asm__ volatile( \
 "stp x29, x30, [sp, #-16]!\n mov x29, sp\n sub sp, sp, #144\n" \
 "stp x0, x1, [sp, #0]\n stp x2, x3, [sp, #16]\n stp x4, x5, [sp, #32]\n stp x6, x7, [sp, #48]\n str x8, [sp, #64]\n" \
 "stp d0, d1, [sp, #72]\n stp d2, d3, [sp, #88]\n stp d4, d5, [sp, #104]\n stp d6, d7, [sp, #120]\n" \
 "mov w1, #" #N "\n bl _rbg_skip\n mov x9, x0\n" \
 "ldp x0, x1, [sp, #0]\n ldp x2, x3, [sp, #16]\n ldp x4, x5, [sp, #32]\n ldp x6, x7, [sp, #48]\n ldr x8, [sp, #64]\n" \
 "ldp d0, d1, [sp, #72]\n ldp d2, d3, [sp, #88]\n ldp d4, d5, [sp, #104]\n ldp d6, d7, [sp, #120]\n" \
 "add sp, sp, #144\n ldp x29, x30, [sp], #16\n" \
 "cbnz x9, 1f\n adrp x16, _rbg_orig@PAGE\n add x16, x16, _rbg_orig@PAGEOFF\n ldr x16, [x16, #" #N "*8]\n br x16\n1: ret\n"); }
TRAMP(0) TRAMP(1) TRAMP(2) TRAMP(3)
static const char *names[4] = {"RBDrawingStateAddShadowStyle", "RBDrawingStateAddShadowStyle2", "RBDrawingStateAddShadowStyle3", "RBDrawingStateAddBlurFilter"};
static void (*tramps[4])(void) = {rbg_tramp0, rbg_tramp1, rbg_tramp2, rbg_tramp3};
static int patch_image(const struct mach_header_64 *mh, void *targets[4]) {
    int n = 0; const struct load_command *lc = (const void *)(mh + 1); intptr_t slide = 0;
    for (uint32_t i = 0; i < mh->ncmds; i++, lc = (const void *)((const char *)lc + lc->cmdsize))
        if (lc->cmd == LC_SEGMENT_64 && !strcmp(((const struct segment_command_64 *)lc)->segname, "__TEXT")) slide = (intptr_t)mh - (intptr_t)((const struct segment_command_64 *)lc)->vmaddr;
    lc = (const void *)(mh + 1); long pg = sysconf(_SC_PAGESIZE);
    for (uint32_t i = 0; i < mh->ncmds; i++, lc = (const void *)((const char *)lc + lc->cmdsize)) {
        if (lc->cmd != LC_SEGMENT_64) continue;
        const struct segment_command_64 *sg = (const void *)lc; const struct section_64 *s = (const void *)(sg + 1);
        if (strncmp(sg->segname, "__DATA", 6) && strncmp(sg->segname, "__AUTH", 6)) continue;
        for (uint32_t j = 0; j < sg->nsects; j++, s++) {
            if (strcmp(s->sectname, "__got") && strcmp(s->sectname, "__auth_got") && strcmp(s->sectname, "__la_symbol_ptr")) continue;
            void **p = (void **)(s->addr + slide); size_t cnt = s->size / 8;
            for (size_t k = 0; k < cnt; k++) for (int f = 0; f < 4; f++) if (targets[f] && p[k] == targets[f]) {
                uintptr_t a = (uintptr_t)&p[k] & ~(uintptr_t)(pg - 1);
                if (mprotect((void *)a, pg, PROT_READ | PROT_WRITE)) { fprintf(stderr, "frostline-rbguard mprotect failed\n"); continue; }
                p[k] = (void *)tramps[f]; n++;
            }
        }
    }
    return n;
}
static void *g_targets[4];
static void rbg_add_image(const struct mach_header *mh, intptr_t slide) {
    const char *name = fl_image_install_name(mh);
    int stubs = 0;
    size_t l = name ? strlen(name) : 0;
    if (l < 12 || strcmp(name + l - 12, "/SwiftUICore")) return;
    int n = patch_image((const struct mach_header_64 *)mh, g_targets);
    for (int f = 0; !n && f < 4; f++) stubs += fl_stubs_rebind(mh, slide, g_targets[f], (void *)tramps[f]);   /* iOS 27: no table of its own */
    fprintf(stderr, "frostline-rbguard on min_scale=%g slots=%d\n", g_min, n + stubs);
}
__attribute__((constructor)) static void rbg_init(void) {
    const char *e = getenv("FROSTLINE_RB_MIN_SCALE"); if (e) g_min = atof(e); if (g_min <= 0) return;
    g_verbose = getenv("FROSTLINE_RBGUARD_VERBOSE") != NULL;
    void *rb = dlopen("/System/Library/PrivateFrameworks/RenderBox.framework/RenderBox", RTLD_NOLOAD | RTLD_LAZY);
    void *h = rb ? rb : RTLD_DEFAULT; void *t[4]; int have = 0;
    g_getctm = (getctm_t)dlsym(h, "RBDrawingStateGetCTM");
    for (int f = 0; f < 4; f++) { t[f] = dlsym(h, names[f]); rbg_orig[f] = t[f]; have += t[f] != NULL; }
    if (!g_getctm || !have) { fprintf(stderr, "frostline-rbguard off (RenderBox symbols missing)\n"); return; }
    memcpy(g_targets, t, sizeof g_targets);
    _dyld_register_func_for_add_image(rbg_add_image);   /* also runs for the images already loaded */
}
