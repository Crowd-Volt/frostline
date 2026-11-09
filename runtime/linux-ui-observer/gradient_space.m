/* Frostline (lab 2 turn 15, C52): gradient interpolation colour spaces for the software compositor.
 *
 * -[CAGradientLayer _copyRenderLayer:layerFlags:commitFlags:] (23F77 QuartzCore, MEASURED by disassembly) takes the gradient
 * space as `layer.colorSpace ?: CA::Context::current_colorspace()`, converts every stop into it
 * (CA::Render::Gradient::set_colors -> CA_CGColorGetRGBComponents) and stores bare components. A Metal renderer brings a
 * non-output space back to the display; DisplayHost's CA::OGL::SW path does not: it reads the components as output values
 * (MEASURED, GradProbe gp15b: a linear-sRGB gradient from (255,159,10) draws (255,87,1) at its own first stop). SwiftUI gives
 * every LinearGradient/RadialGradient/AngularGradient such a space (a calibrated RGB space for its interpolation; MEASURED,
 * ProbeApp diag t15gd), so SwiftUI gradients drew washed out (about 45 % of the Mac's chroma in the glass probe's backdrop).
 *
 * Fix: only while CA copies a gradient layer's render state, and only when its colorSpace is an RGB space that is not
 * sRGB-equivalent (derived from the space itself: test colours round-trip through extended sRGB), the layer answers CA's
 * getters with the same gradient pre-interpolated in that space: every original stop is kept at its location (hard stops stay
 * hard) and each segment gets up to 16 interior stops, interpolated in the gradient space (premultiplied when the layer is) and
 * converted to extended sRGB; colorSpace then reads nil, so CA converts to the context space as for any plain gradient. The
 * model layer is never written: the app, KVC, animations and -renderInContext: see the app's own values. Layers with a
 * colorMap or interpolations (timing functions per segment) are left as they are.
 * Opt-out: file /Users/runner/tmp/frostline-gradient-space-off or env FROSTLINE_GRADIENT_SPACE=0 (read at load).
 * Log: "frostline-gradient-space ..." (install line, one line per distinct colour space seen).
 * STOPGAP for a render-server gap: remove when DisplayHost's software gradient path colour-matches gradient spaces itself. */
#import <UIKit/UIKit.h>
#import <QuartzCore/QuartzCore.h>
#import <objc/runtime.h>
#import <objc/message.h>
#include <os/lock.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

typedef void *(*gs_copy_fn)(id, SEL, void *, unsigned int, unsigned int *);
static gs_copy_fn gs_copy_orig;
static id (*gs_colors_orig)(id, SEL), (*gs_locations_orig)(id, SEL);
static CGColorSpaceRef (*gs_space_orig)(id, SEL);

typedef struct { CALayer *layer; NSArray *colors, *locations; } gs_frame;
static __thread gs_frame *gs_cur;   /* the layer CA is copying on this thread, with its pre-interpolated stops */

static id gs_colors(id self, SEL cmd) { gs_frame *f = gs_cur; return f && f->layer == self ? f->colors : gs_colors_orig(self, cmd); }
static id gs_locations(id self, SEL cmd) { gs_frame *f = gs_cur; return f && f->layer == self ? f->locations : gs_locations_orig(self, cmd); }
static CGColorSpaceRef gs_space(id self, SEL cmd) { gs_frame *f = gs_cur; return f && f->layer == self ? NULL : gs_space_orig(self, cmd); }

static CGColorSpaceRef gs_out;      /* extended sRGB */
static os_unfair_lock gs_lock = OS_UNFAIR_LOCK_INIT;
#define GS_CACHE 32
static struct { CGColorSpaceRef cs; int convert; } gs_seen[GS_CACHE]; static int gs_nseen;

/* 1 = the space needs conversion (RGB, not sRGB-equivalent), 0 = leave CA alone */
static int gs_needs_convert(CGColorSpaceRef cs) {
    os_unfair_lock_lock(&gs_lock);
    for (int i = 0; i < gs_nseen; i++) if (gs_seen[i].cs == cs) { int r = gs_seen[i].convert; os_unfair_lock_unlock(&gs_lock); return r; }
    os_unfair_lock_unlock(&gs_lock);
    int convert = 0;
    if (CGColorSpaceGetModel(cs) == kCGColorSpaceModelRGB && CGColorSpaceGetNumberOfComponents(cs) == 3) {
        static const CGFloat t[5][4] = {{0.2, 0.5, 0.8, 1}, {1, 0, 0, 1}, {0, 1, 0, 1}, {0, 0, 1, 1}, {0.5, 0.5, 0.5, 1}};
        for (int i = 0; i < 5 && !convert; i++) {
            CGColorRef c = CGColorCreate(cs, t[i]); CGColorRef o = c ? CGColorCreateCopyByMatchingToColorSpace(gs_out, kCGRenderingIntentDefault, c, NULL) : NULL;
            if (!o || CGColorGetNumberOfComponents(o) != 4) convert = 0, i = 5;
            else { const CGFloat *v = CGColorGetComponents(o); for (int k = 0; k < 3; k++) if (fabs(v[k] - t[i][k]) > 2e-3) convert = 1; }
            if (c) CGColorRelease(c);
            if (o) CGColorRelease(o);
        }
    }
    os_unfair_lock_lock(&gs_lock);
    int fresh = 1; for (int i = 0; i < gs_nseen; i++) if (gs_seen[i].cs == cs) fresh = 0;
    if (fresh && gs_nseen < GS_CACHE) { gs_seen[gs_nseen].cs = CGColorSpaceRetain(cs); gs_seen[gs_nseen].convert = convert; gs_nseen++; }
    os_unfair_lock_unlock(&gs_lock);
    if (fresh) fprintf(stderr, "frostline-gradient-space space=%s convert=%d\n", [CFBridgingRelease(CFCopyDescription(cs)) UTF8String], convert);
    return convert;
}

/* the same gradient, interpolated in cs, as extended-sRGB stops; NO when it can't be expressed */
static BOOL gs_densify(CALayer *layer, CGColorSpaceRef cs, NSArray **outc, NSArray **outl) {
    NSArray *cols = gs_colors_orig(layer, @selector(colors)); NSArray *locs = gs_locations_orig(layer, @selector(locations));
    NSUInteger n = cols.count; if (n < 2) return NO;
    if (locs && locs.count != n) return NO;
    BOOL pm = ((BOOL (*)(id, SEL))objc_msgSend)(layer, @selector(premultiplied));
    CGFloat (*v)[4] = calloc(n, sizeof(*v)); double *loc = calloc(n, sizeof(double));
    BOOL ok = YES;
    for (NSUInteger i = 0; i < n && ok; i++) {
        id c = cols[i];
        if (CFGetTypeID((__bridge CFTypeRef)c) != CGColorGetTypeID()) { ok = NO; break; }
        CGColorRef m = CGColorCreateCopyByMatchingToColorSpace(cs, kCGRenderingIntentDefault, (__bridge CGColorRef)c, NULL);
        if (!m || CGColorGetNumberOfComponents(m) != 4) ok = NO;
        else memcpy(v[i], CGColorGetComponents(m), sizeof(v[i]));
        if (m) CGColorRelease(m);
        loc[i] = locs ? [locs[i] doubleValue] : (double)i / (double)(n - 1);
    }
    if (ok) {
        int K = (int)MAX(2, MIN(16, 255 / (n - 1)));
        NSMutableArray *dc = [NSMutableArray arrayWithCapacity:(n - 1) * K + 1], *dl = [NSMutableArray arrayWithCapacity:(n - 1) * K + 1];
        for (NSUInteger i = 0; i < n && ok; i++) {
            [dc addObject:cols[i]]; [dl addObject:@(loc[i])];
            if (i + 1 == n || !(loc[i + 1] - loc[i] > 1e-6)) continue;
            for (int k = 1; k < K; k++) {
                double f = (double)k / K; CGFloat c[4];
                CGFloat a0 = v[i][3], a1 = v[i + 1][3], a = a0 + (a1 - a0) * f;
                for (int j = 0; j < 3; j++) {
                    double p0 = pm ? v[i][j] * a0 : v[i][j], p1 = pm ? v[i + 1][j] * a1 : v[i + 1][j], p = p0 + (p1 - p0) * f;
                    c[j] = pm ? (a > 1e-6 ? p / a : 0) : p;
                }
                c[3] = a;
                CGColorRef g = CGColorCreate(cs, c); CGColorRef o = g ? CGColorCreateCopyByMatchingToColorSpace(gs_out, kCGRenderingIntentDefault, g, NULL) : NULL;
                if (o) { [dc addObject:(__bridge id)o]; [dl addObject:@(loc[i] + (loc[i + 1] - loc[i]) * f)]; } else ok = NO;
                if (g) CGColorRelease(g);
                if (o) CGColorRelease(o);
            }
        }
        if (ok) { *outc = dc; *outl = dl; }
    }
    free(v); free(loc);
    return ok;
}

static void *gs_copy(id self, SEL cmd, void *tr, unsigned int lf, unsigned int *cf) {
    CGColorSpaceRef cs = gs_space_orig(self, @selector(colorSpace));
    if (cs && gs_needs_convert(cs) && !((id (*)(id, SEL))objc_msgSend)(self, @selector(colorMap)) &&
        !((id (*)(id, SEL))objc_msgSend)(self, @selector(interpolations))) {
        NSArray *dc = nil, *dl = nil;
        if (gs_densify(self, cs, &dc, &dl)) {
            gs_frame f = {self, dc, dl};
            gs_frame *prev = gs_cur; gs_cur = &f;
            void *r = gs_copy_orig(self, cmd, tr, lf, cf);
            gs_cur = prev;
            return r;
        }
    }
    return gs_copy_orig(self, cmd, tr, lf, cf);
}

static IMP gs_swap(Class c, SEL s, IMP n) { Method m = class_getInstanceMethod(c, s); return m ? method_setImplementation(m, n) : NULL; }

__attribute__((constructor)) static void frostline_gradient_space_install(void) {
    const char *e = getenv("FROSTLINE_GRADIENT_SPACE");
    if ((e && strcmp(e, "0") == 0) || access("/Users/runner/tmp/frostline-gradient-space-off", F_OK) == 0) {
        fprintf(stderr, "frostline-gradient-space off\n"); return; }
    Class c = objc_getClass("CAGradientLayer");
    SEL sc = NSSelectorFromString(@"_copyRenderLayer:layerFlags:commitFlags:");
    if (!c || !class_getInstanceMethod(c, sc) || !class_getInstanceMethod(c, @selector(colors)) || !class_getInstanceMethod(c, @selector(locations)) ||
        !class_getInstanceMethod(c, @selector(colorSpace)) || !class_getInstanceMethod(c, NSSelectorFromString(@"colorMap")) ||
        !class_getInstanceMethod(c, @selector(interpolations)) || !class_getInstanceMethod(c, @selector(premultiplied))) {
        fprintf(stderr, "frostline-gradient-space not installed (CAGradientLayer methods missing)\n"); return; }
    gs_out = CGColorSpaceCreateWithName(kCGColorSpaceExtendedSRGB);
    gs_colors_orig = (id (*)(id, SEL))gs_swap(c, @selector(colors), (IMP)gs_colors);
    gs_locations_orig = (id (*)(id, SEL))gs_swap(c, @selector(locations), (IMP)gs_locations);
    gs_space_orig = (CGColorSpaceRef (*)(id, SEL))gs_swap(c, @selector(colorSpace), (IMP)gs_space);
    gs_copy_orig = (gs_copy_fn)gs_swap(c, sc, (IMP)gs_copy);
    fprintf(stderr, "frostline-gradient-space installed\n");
}
