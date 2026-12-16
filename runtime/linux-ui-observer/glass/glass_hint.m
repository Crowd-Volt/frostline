/* glass-parity phase B (lab 2): Liquid Glass geometry hints, embedded in LinuxUIObserver.dylib (app process).
 *
 * DisplayHost's CPU glass (glass_ca.c) runs inside the genuine render server, where the glassBackground filter sees
 * only a coarse capture box (rounded to the 0.25/0.5 backdrop scale and grown by the bleed). The exact shapes are
 * in the app's own layer tree: every glass group is a CABackdropLayer (filters = [glassBackground]) whose "@0"
 * CASDFLayer holds one CASDFElementLayer per shape (the tab bar: platter + search platter, a union), and whose
 * sibling "SDF" CASDFLayer carries the backdrop-aware vibrantColorMatrix (tint) when the glass is tinted.
 *
 * Every 100 ms on the main queue while the app is active (full layer-tree rescan every 1 s; at rest a 1 s check that writes
 * nothing, see gh_tick), this writes, only when it changes,
 * /Users/runner/tmp/frostline-glass-hints.txt, else /private/tmp/... (atomic rename):
 *   G <bx> <by> <bw> <bh> <scale> <nshapes> <tinted> <m00..m34 x20 or 0>     (window points; 1x: points = px)
 *   S <x> <y> <w> <h> <r>
 *   V <x> <y> <w> <h> <radius>                                             (variableBlur header backdrop)
 *   L <x> <y> <w> <h> <r>                                                  (tab bar selected lens, _UILiquidLensView)
 * Points are the portrait panel's: in a rotated scene G, S, L and T's boxes, the corner order and H's angles are turned
 * (scene_rotate.h). V stays in scene points (its gradient runs down the panel in DisplayHost, which has no orientation).
 * Read-only on the app except two properties: phase D lifts glass backdrop layers' scale to 1 (gh_lift_scale); phase E
 * replaces the vibrantColorMatrix of the tab glyphs in the lens platter's two content views, and of any backdrop-aware glyph
 * that a mask cuts off from the glass under it (gh_drop_vibrant).
 *
 * Phase C (live, MEASURED g37/g38): the file was never written because the Darling prefix has no private/tmp; it
 * now goes to the app TMPDIR. The backdrop scan above then works (event discs, Search bar). Added view-level
 * source, mainly for the tab bar and the lens: every UIVisualEffectView whose effect is UIGlassEffect is one group with
 * one capsule (window rect, r = cornerRadius or min/2, tinted = effect.tintColor set); the floating tab bar's
 * _UITabBarPlatterView containers form one union group; the visible _UILiquidLensView is the L line. Views are
 * collected by a full walk once per second (weak refs) and re-measured from their presentation layers every tick.
 */
#import <UIKit/UIKit.h>
#import <QuartzCore/QuartzCore.h>
#import <objc/runtime.h>
#import <objc/message.h>
#include <math.h>
#include <time.h>
#include <stdio.h>
#include <sys/stat.h>
#include <unistd.h>
#include <string.h>
#include <fcntl.h>
#include <errno.h>
#include <stdlib.h>
#include <mach/mach_time.h>
#include "anim_live.h"   /* lab 3 v175: the rest guard's animation-ended test, in layer-local time */
#include "scene_rotate.h"   /* the hints of a rotated scene are written in panel points */
#include "tab_glyph.h"   /* gh_drop_vibrant: which tab glyphs, and their replacement colour */
#include "../../arm-display/glass/sdf_grid.h"   /* np1 2a: the grid file DisplayHost reads */

/* lab 2 t65 (security review 4.35 F3): every trigger and opt-out file of this hinter lives in the guest TMPDIR
 * (/Users/runner/tmp), which the app can write. In the app's own process that is the app acting on itself. Built into a view
 * service (FROSTLINE_GLASS_HINT_HOSTED, FrostlineHostedTree.dylib), the same files would let the app switch on diagnostics
 * inside a system service (the layer/label probe wrote the service's label text where the app can read it). In that build
 * no file is consulted: every flag reads as absent, and the probe, the image/gradient diagnostics and the gesture trace are
 * compiled out. */
static int gh_tmpflag(const char *path) {
#ifdef FROSTLINE_GLASS_HINT_HOSTED
    (void)path; return 0;
#else
    return access(path, F_OK) == 0;
#endif
}

/* lab 3 v173: on a rest tick (see gh_tick) every read is of the model layer. MEASURED (lab 3 v173, still Settings, one kit, env
 * arms): reading a presentation layer opens an implicit CA transaction, and the app then commits it at the end of the run loop
 * pass (main thread 81 -> 11 switches/s when the same tick reads model layers only). */
static int gh_model_only;
/* lab 3 v174 (review of #1099, M4): during a rest check no layer is written; a repair that is due is only noted, and the active
 * tick that follows makes it (a layer write is a CA transaction whose commit wakes the run loop). */
static int gh_no_writes, gh_repair_wanted;
#define GH_PL(x) (gh_model_only ? (CALayer *)nil : (x).presentationLayer)
static NSPointerArray *gh_backdrops;   /* weak CABackdropLayer references from the last rescan */
static NSPointerArray *gh_vblurs;      /* weak CABackdropLayers whose filter is variableBlur (app header) */
static NSString *gh_last;
static unsigned gh_ticks;
static NSPointerArray *gh_glassviews;  /* weak UIVisualEffectView (UIGlassEffect) */
static NSPointerArray *gh_platters;    /* weak _UITabBarPlatterView */
static NSPointerArray *gh_lenses;      /* weak _UILiquidLensView */
static NSPointerArray *gh_tabbars;     /* phase I: weak UIKit._UITabBarPlatterView (Swift name), for the glyph watcher only */

static void gh_walk(UIView *v, int depth, int *budget) {
    if (!v || depth > 80 || --*budget < 0 || v.hidden) return;
    NSString *cn = NSStringFromClass([v class]);
    if ([v isKindOfClass:[UIVisualEffectView class]]) {
        id effect = ((UIVisualEffectView *)v).effect;
        if (effect && [NSStringFromClass([effect class]) isEqualToString:@"UIGlassEffect"]) { [gh_glassviews addPointer:(__bridge void *)v]; return; }
    }
    if ([cn isEqualToString:@"_UITabBarPlatterView"]) [gh_platters addPointer:(__bridge void *)v];
    /* phase I (MEASURED l2i-c2): the class is Swift's UIKit._UITabBarPlatterView, so the exact match above never fires and
     * no view-level platter group is written (unchanged here: the tab bar uses the backdrop-scan group) */
    if ([cn hasSuffix:@"._UITabBarPlatterView"] && gh_tabbars.count < 8) [gh_tabbars addPointer:(__bridge void *)v];
    if ([cn isEqualToString:@"_UILiquidLensView"]) { [gh_lenses addPointer:(__bridge void *)v]; return; }
    for (UIView *s in v.subviews) gh_walk(s, depth + 1, budget);
}

static BOOL gh_visible(UIView *v) {
    for (UIView *u = v; u; u = u.superview) if (u.hidden || u.alpha < 0.01) return NO;
    /* phase C (MEASURED g38): the floating tab bar can be hidden by layer opacity with view alpha 1 */
    for (CALayer *l = v.layer; l; l = l.superlayer) { CALayer *p = GH_PL(l) ?: l; if (l.hidden || p.opacity < 0.01f) return NO; }
    return v.window != nil;
}

static CGRect gh_rect(UIView *v, CALayer *root) {
    CALayer *p = GH_PL(v.layer) ?: v.layer;
    return [p convertRect:p.bounds toLayer:(GH_PL(root) ?: root)];
}

static double gh_radius(UIView *v, CGRect r) {
    double m = fmin(r.size.width, r.size.height) / 2, c = v.layer.cornerRadius;
    for (UIView *s in v.subviews) c = fmax(c, s.layer.cornerRadius);
    return c > 0.5 ? fmin(c, m) : m;
}

static BOOL gh_is_glass_backdrop(CALayer *l) {
    if (![NSStringFromClass([l class]) isEqualToString:@"CABackdropLayer"]) return NO;
    for (id f in l.filters) {
        @try { if ([[f valueForKey:@"type"] isEqual:@"glassBackground"]) return YES; } @catch (NSException *x) { (void)x; }
    }
    return NO;
}

static double gh_vblur_radius(CALayer *l) {
    if (![NSStringFromClass([l class]) containsString:@"Backdrop"]) return -1;
    for (id f in l.filters) {
        @try { if ([[f valueForKey:@"type"] isEqual:@"variableBlur"]) return [[f valueForKey:@"inputRadius"] doubleValue]; } @catch (NSException *x) { (void)x; }
    }
    return -1;
}


/* Phase E (lab 2): tab glyphs. In the floating tab bar the main platter holds a ContentView (all buttons, unselected look),
 * under the _UILiquidLensView a lens-shaped sibling with compositingFilter destOut, and a SelectedContentView (all buttons,
 * selected look) that is shown through the lens's portal. Each glyph is a _UIMultiLayer with a backdrop-aware
 * vibrantColorMatrix. In CA's software renderer those filtered glyphs vanish: the unselected ones while the destOut sibling
 * is present (MEASURED g62: hiding the destOut layer, or removing the glyph filters, makes them appear; the DisplayHost key
 * patch alone does not, g63), the selected ones in the portal's pass at 1x and 2x (tab_glyph.h). So the filter is removed
 * from the glyph layers inside both. The unselected matrix maps a white glyph to white (rows sum to 0.999-1.0 with bias
 * 0.95; MEASURED probe). File /Users/runner/tmp/frostline-glass-keep-vibrant opts out. */
static int gh_vdrop_n;
/* a glass backdrop in l's subtree whose rect holds p (in space's coordinates) */
static BOOL gh_glass_in(CALayer *l, CALayer *space, CGPoint p, int depth, int *budget) {
    if (l.hidden || depth > 12 || --*budget < 0) return NO;
    if (gh_is_glass_backdrop(l)) return CGRectContainsPoint([l convertRect:l.bounds toLayer:space], p);
    for (CALayer *s in l.sublayers) if (gh_glass_in(s, space, p, depth + 1, budget)) return YES;
    return NO;
}
/* parityfix r7: l is over a glass element and a mask cuts it off from that glass (tab_glyph.h gh_cut_off_from_glass) */
static BOOL gh_glyph_cut_off(CALayer *l) {
    enum { LEVELS = 24 };
    unsigned char masked[LEVELS] = {0}, glass[LEVELS] = {0};
    CGPoint mid = CGPointMake(CGRectGetMidX(l.bounds), CGRectGetMidY(l.bounds));
    int n = 0, budget = 600;
    for (CALayer *u = l; u.superlayer && n < LEVELS; u = u.superlayer, n++) {
        CALayer *parent = u.superlayer;
        masked[n] = u.mask != nil;
        CGPoint p = [l convertPoint:mid toLayer:parent];
        for (CALayer *sib in parent.sublayers) {
            if (sib == u) break;
            if (gh_glass_in(sib, parent, p, 0, &budget)) { glass[n] = 1; break; }
        }
        if (glass[n]) { n++; break; }
    }
    return gh_cut_off_from_glass(masked, glass, n);
}
static BOOL gh_backdrop_vibrant(CALayer *l) {
    for (id f in l.filters) {
        @try { if ([[f valueForKey:@"type"] isEqual:@"vibrantColorMatrix"] && [[f valueForKey:@"inputBackdropAware"] boolValue]) return YES; }
        @catch (NSException *x) { (void)x; }
    }
    return NO;
}
static int gh_tab_kind_of(CALayer *l) {
    if (![NSStringFromClass([l class]) isEqualToString:@"_UIMultiLayer"]) return GH_TAB_GLYPH_NONE;
    CALayer *button = l.superlayer, *content = button.superlayer, *platter = content.superlayer;
    NSString *cc = content.delegate ? NSStringFromClass([content.delegate class]) : @"";
    NSString *pc = platter.delegate ? NSStringFromClass([platter.delegate class]) : @"";
    int kind = gh_tab_glyph_kind(pc.UTF8String, cc.UTF8String);
    if (kind == GH_TAB_GLYPH_NONE) return kind;
    for (CALayer *sib in platter.sublayers) if ([NSStringFromClass([sib.delegate class]) isEqualToString:@"_UILiquidLensView"]) return kind;
    return GH_TAB_GLYPH_NONE;
}
static void gh_drop_vibrant(CALayer *l) {
    static int keep = -1;
    if (keep < 0) keep = gh_tmpflag("/Users/runner/tmp/frostline-glass-keep-vibrant");
    if (keep || !l.filters.count) return;
    int kind = gh_tab_kind_of(l);
    /* parityfix r7: outside the tab bar, only a backdrop-aware glyph that a mask cuts off from the glass under it */
    BOOL cut = kind == GH_TAB_GLYPH_NONE && l.contents && gh_backdrop_vibrant(l) && gh_glyph_cut_off(l);
    if (kind == GH_TAB_GLYPH_NONE && !cut) return;
    NSMutableArray *keepf = [NSMutableArray array]; BOOL dropped = NO; float m[20] = {0}; BOOL hasm = NO;
    for (id f in l.filters) {
        NSString *t = nil; @try { t = [f valueForKey:@"type"]; } @catch (NSException *x) { (void)x; }
        if ([t isEqual:@"vibrantColorMatrix"]) {
            dropped = YES;
            @try { NSValue *v = [f valueForKey:@"inputColorMatrix"]; if ([v isKindOfClass:NSValue.class]) { [v getValue:m size:sizeof(m)]; hasm = YES; } } @catch (NSException *x) { (void)x; }
        } else [keepf addObject:f];
    }
    if (!dropped) return;
    if (gh_no_writes) { gh_repair_wanted = 1; return; }   /* lab 3 v174: a rest check notes it */
    /* lab 2 glass phase K: the glyph keeps the colour its vibrant matrix gives over the platter, as a contents multiply (no filter,
     * so the destOut lens sibling no longer erases it): c = clamp(M [g g g 1]), g = the grey under the glyph for its content
     * view and the appearance (tab_glyph.h). Unselected, light: M offset 0 -> ~0.09 (the sim's dark glyphs; phase E's filter
     * removal left them white); dark: offset 0.95 -> ~0.96 (white, as before). Selected: the accent colour. */
    long style = 0;   /* the layer's own view, else the nearest one above it (a SwiftUI drawing layer has no view) */
    for (CALayer *u = l; u && !style; u = u.superlayer)
        if ([(id)u.delegate isKindOfClass:UIView.class]) style = (long)((UIView *)u.delegate).traitCollection.userInterfaceStyle;
    if (cut && !(hasm && style)) return;   /* no colour to put in its place: keep the filter */
    CGColorRef mul = NULL;
    if (hasm && style) {
        double under = gh_tab_glyph_under(kind == GH_TAB_GLYPH_NONE ? GH_TAB_GLYPH_PLAIN : kind, style == UIUserInterfaceStyleLight);
        double rgb[3]; gh_tab_glyph_tint(m, under, rgb);
        CGFloat c[4] = {rgb[0], rgb[1], rgb[2], cut ? gh_vibrant_alpha(m, under) : 1};
        CGColorSpaceRef cs = CGColorSpaceCreateDeviceRGB(); mul = CGColorCreate(cs, c); CGColorSpaceRelease(cs);
    }
    [CATransaction begin]; [CATransaction setDisableActions:YES];
    l.filters = keepf.count ? keepf : nil;
    if (mul) {
        @try { [l setValue:(__bridge id)mul forKey:@"contentsMultiplyColor"];
               for (CALayer *s in l.sublayers) if (s.contents) [s setValue:(__bridge id)mul forKey:@"contentsMultiplyColor"]; } @catch (NSException *x) { (void)x; }
    }
    [CATransaction commit];
    if (gh_vdrop_n++ < 8) { const CGFloat *c = mul ? CGColorGetComponents(mul) : NULL;
        fprintf(stderr, "frostline-glass-hint vibrant dropped on %p kind=%d cut=%d style=%ld multiply=%.3f,%.3f,%.3f,%.3f m=%.3f,%.3f,%.3f/%.3f,%.3f,%.3f\n", (__bridge void *)l, kind, cut, style, c ? c[0] : -1, c ? c[1] : -1, c ? c[2] : -1, c ? c[3] : -1, m[0], m[6], m[12], m[4], m[9], m[14]); }
    if (mul) CGColorRelease(mul);
}
static void gh_lift_scale(CALayer *b, double scale);
/* lab 2 C90: a HIDDEN layer's destIn/destOut compositing filter is held off while it stays hidden.
 * MEASURED lab 2 t38 (NetNewsWire's back button, dmgoff, live layer edits): UIKit keeps a hidden BackButtonMaskView with
 * compositingFilter destIn as the first sublayer of the bar button. On a device a hidden layer draws nothing; in DisplayHost's
 * software CA renderer it empties its parent's blend group: the chevron is not drawn wherever the mask sits (moved after the
 * chevron: still empty), multiplyBlendMode in its place draws it, and allowsGroupBlending NO on the parent draws it with
 * destIn kept. UIKit sets the filter by a path no setter sees (lab 2 t37 cftrace), and each new bar button gets it again, so
 * the scan (every visible window, 1 s, 100 ms while hot) clears it on hidden layers and gives it back when the layer is shown.
 * A hidden layer's filter has no visible effect on a device, so nothing drawn changes there.
 * lab 2 C93: SUPERSEDED. DisplayHost's render server now leaves nodes it does not draw out of their parent's blend group
 * (arm-genuine-ca/sw_hidden_skip.h), so this hold is OFF by default and kept for one release: FROSTLINE_HIDDEN_CF_HOLD=1 turns it on. */
static NSMapTable *gh_cf_held;
static unsigned gh_cf_logs;
static void gh_hidden_cf(CALayer *l) {
    static int on = -1;
    if (on < 0) { const char *e = getenv("FROSTLINE_HIDDEN_CF_HOLD"); on = e && !strcmp(e, "1"); }
    if (!on) return;
    id cf = l.compositingFilter;
    if (!l.hidden) {
        if (cf || !gh_cf_held) return;
        id held = [gh_cf_held objectForKey:l];
        if (!held) return;
        if (gh_no_writes) { gh_repair_wanted = 1; return; }   /* lab 3 v174 */
        [CATransaction begin]; [CATransaction setDisableActions:YES]; l.compositingFilter = held; [CATransaction commit];
        [gh_cf_held removeObjectForKey:l];
        if (gh_cf_logs++ < 24) fprintf(stderr, "frostline-hidden-cf restored %s <%s>\n", object_getClassName(l), l.delegate ? object_getClassName(l.delegate) : "-");
        return;
    }
    if (!cf) return;
    NSString *name = nil;
    @try { name = [cf isKindOfClass:[NSString class]] ? cf : [[cf valueForKey:@"type"] description]; } @catch (NSException *x) { (void)x; }
    if (![name isEqualToString:@"destIn"] && ![name isEqualToString:@"destOut"]) return;
    if (gh_no_writes) { gh_repair_wanted = 1; return; }   /* lab 3 v174 */
    if (!gh_cf_held) gh_cf_held = [NSMapTable weakToStrongObjectsMapTable];
    [gh_cf_held setObject:cf forKey:l];
    [CATransaction begin]; [CATransaction setDisableActions:YES]; l.compositingFilter = nil; [CATransaction commit];
    if (gh_cf_logs++ < 24) fprintf(stderr, "frostline-hidden-cf held %s on %s <%s>\n", name.UTF8String, object_getClassName(l), l.delegate ? object_getClassName(l.delegate) : "-");
}
static void gh_scan(CALayer *l, int depth, int *budget) {
    if (!l || depth > 60 || --*budget < 0) return;
    gh_hidden_cf(l);   /* lab 2 C90 */
    /* phase D (MEASURED g48 vs g50): the selected-tab pill is _UITabSelectionView's own CABackdropLayer (gaussianBlur 2
     * + colorMatrix, groupName "<UITabSelectionView: ...>"); at its default scale CA's SW blur upsamples it into a
     * blocky smear, at scale 1 it is a clean pill. Lift it like the glass. */
    if ([NSStringFromClass([l class]) isEqualToString:@"CABackdropLayer"]) {
        NSString *gn = nil; @try { gn = [[l valueForKey:@"groupName"] description]; } @catch (NSException *x) { (void)x; }
        if (gn && [gn containsString:@"UITabSelectionView"]) {
            double sc = 0; @try { sc = [[l valueForKey:@"scale"] doubleValue]; } @catch (NSException *x) { (void)x; }
            gh_lift_scale(l, sc);
        }
    }
    /* lab 2 glass phase K: the same for every blurred backdrop whose capture surface would be under 16 px on its short side
     * (MEASURED, parity probe: the sheet grabber is a 34.6x14.4 pt UICABackdropLayer [colorMatrix, gaussianBlur 30] at scale
     * 0.25, a 9x4 px surface that CA's SW path draws opaque black in light and dark; the sim draws grey 149/118). */
    if ([l isKindOfClass:NSClassFromString(@"CABackdropLayer")] && !gh_is_glass_backdrop(l)) {
        double sc = 0; @try { sc = [[l valueForKey:@"scale"] doubleValue]; } @catch (NSException *x) { (void)x; }
        CGFloat shortSide = MIN(l.bounds.size.width, l.bounds.size.height);
        if (sc > 0 && sc < 0.999 && shortSide > 0 && shortSide * sc < 16) {
            BOOL blur = NO;
            for (id f in l.filters) { @try { if ([[f valueForKey:@"type"] isEqual:@"gaussianBlur"]) blur = YES; } @catch (NSException *x) { (void)x; } }
            if (blur) gh_lift_scale(l, sc);
        }
    }
    gh_drop_vibrant(l);
    if (gh_is_glass_backdrop(l)) { [gh_backdrops addPointer:(__bridge void *)l]; return; }
    if (gh_vblur_radius(l) >= 0) { [gh_vblurs addPointer:(__bridge void *)l]; return; }
    for (CALayer *s in l.sublayers) gh_scan(s, depth + 1, budget);
}

/* ---- lab 2 phase I: the shape's own corner geometry, read from its layers ----
 * Each S line ends with "tl tr bl br cont src": the corner radii in window order top-left, top-right, bottom-left,
 * bottom-right (-1: none found), cont = 1 for cornerCurve continuous, src = where they were read: s = the element's
 * match-bounds source layer, e = the element, a = a match animation's source layer, p = an ancestor of the source or
 * of the backdrop with the same window rect, m = such a layer's mask, v = the UIGlassEffect view or platter, -.
 * A layer's radii are its CA cornerRadii when any is non-zero (MEASURED l2i-c2: iOS 26 sheets set per-corner radii there,
 * cornerRadius stays 0, and the SDF element copies them with match-corner-radii), else cornerRadius on the
 * maskedCorners. CACornerRadii is {minXMaxY, maxXMaxY, maxXMinY, minXMinY} (CGSize each; UIKit layers are y down, so
 * minY is the top). */
typedef struct { double r[4]; int cont; char src; double raw[4]; } gh_corner;
static BOOL gh_corner_any(gh_corner c) { return c.r[0] > 0 || c.r[1] > 0 || c.r[2] > 0 || c.r[3] > 0; }
static gh_corner gh_corner_of(CALayer *l, char src) {
    gh_corner c = {{-1, -1, -1, -1}, 0, '-', {0, 0, 0, 0}};
    if (!l) return c;
    CALayer *p = GH_PL(l) ?: l;
    CGSize cs[4] = {{0, 0}, {0, 0}, {0, 0}, {0, 0}};
    id v = nil; @try { v = [p valueForKey:@"cornerRadii"]; } @catch (NSException *x) { (void)x; }
    BOOL got = NO;
    if ([v isKindOfClass:[NSData class]] && [(NSData *)v length] == sizeof(cs)) { memcpy(cs, [(NSData *)v bytes], sizeof(cs)); got = YES; }
    else if ([v isKindOfClass:[NSValue class]]) { @try { [(NSValue *)v getValue:cs size:sizeof(cs)]; got = YES; } @catch (NSException *x) { (void)x; } }
    if (got) {
        /* minXMaxY = bottom-left, maxXMaxY = bottom-right, maxXMinY = top-right, minXMinY = top-left */
        double w[4] = {cs[3].width, cs[2].width, cs[0].width, cs[1].width};
        for (int i = 0; i < 4; i++) c.raw[i] = cs[i].width;
        if (w[0] > 0.25 || w[1] > 0.25 || w[2] > 0.25 || w[3] > 0.25) {
            for (int i = 0; i < 4; i++) c.r[i] = isfinite(w[i]) && w[i] > 0.25 ? w[i] : 0;
            c.src = src;
        }
    }
    if (c.src == '-') {
        double r = p.cornerRadius;
        if (!(isfinite(r) && r > 0.25)) return c;
        unsigned mc = (unsigned)l.maskedCorners & 15u;
        if (!mc) mc = 15;
        /* kCALayerMinXMinYCorner 1 (top-left), MaxXMinY 2 (top-right), MinXMaxY 4 (bottom-left), MaxXMaxY 8 (bottom-right) */
        c.r[0] = mc & 1 ? r : 0; c.r[1] = mc & 2 ? r : 0; c.r[2] = mc & 4 ? r : 0; c.r[3] = mc & 8 ? r : 0;
        c.src = src;
    }
    @try { c.cont = [l.cornerCurve isEqualToString:kCACornerCurveContinuous]; } @catch (NSException *x) { (void)x; }
    return c;
}
static CGRect gh_lrect(CALayer *l, CALayer *root) {
    CALayer *p = GH_PL(l) ?: l;
    return [p convertRect:p.bounds toLayer:(GH_PL(root) ?: root)];
}
static BOOL gh_same(CGRect a, CGRect b) {
    return fabs(a.origin.x - b.origin.x) < 1.5 && fabs(a.origin.y - b.origin.y) < 1.5 && fabs(a.size.width - b.size.width) < 1.5 &&
           fabs(a.size.height - b.size.height) < 1.5;
}
static gh_corner gh_corner_find(CALayer *element, CALayer *source, CALayer *backdrop, CALayer *root, CGRect r) {
    gh_corner c = gh_corner_of(source, 's');
    if (gh_corner_any(c)) return c;
    c = gh_corner_of(element, 'e');
    if (gh_corner_any(c)) return c;
    for (NSString *k in element.animationKeys) {
        CAAnimation *a = [element animationForKey:k];
        CALayer *src = nil;
        @try { src = [a valueForKey:@"sourceLayer"]; } @catch (NSException *x) { (void)x; }
        if (![src isKindOfClass:[CALayer class]] || src == source) continue;
        c = gh_corner_of(src, 'a'); if (gh_corner_any(c)) return c;
    }
    CALayer *starts[2] = {source, backdrop};
    for (int s = 0; s < 2; s++) {
        int hops = 0;
        for (CALayer *u = starts[s]; u && u != root && hops < 24; u = u.superlayer, hops++) {
            if (!gh_same(gh_lrect(u, root), r)) continue;
            c = gh_corner_of(u, 'p'); if (gh_corner_any(c)) return c;
            if (u.mask && gh_same(gh_lrect(u.mask, root), r)) { c = gh_corner_of(u.mask, 'm'); if (gh_corner_any(c)) return c; }
        }
    }
    return (gh_corner){{-1, -1, -1, -1}, 0, '-', {0, 0, 0, 0}};
}
/* a UIGlassEffect view or tab bar platter: its own layer, else a subview's layer with the same window rect */
static gh_corner gh_view_corner(UIView *v, CALayer *root, CGRect r) {
    gh_corner c = gh_corner_of(v.layer, 'v');
    if (gh_corner_any(c)) return c;
    for (UIView *s in v.subviews) {
        if (!gh_same(gh_lrect(s.layer, root), r)) continue;
        c = gh_corner_of(s.layer, 'v'); if (gh_corner_any(c)) return c;
    }
    return c;
}
/* the pass's scene turn and size in points (gh_tick_work sets both; every other use of a rect stays in scene points) */
static int gh_turn = 1;         /* the turn for the group being written: gh_scene_turn, or 1 in a window hosted on the unrotated panel */
static int gh_scene_turn = 1;   /* the key window's scene turn for this pass */
static CGSize gh_scene;
/* Every hint of a window is written in the space DisplayHost draws that window in: the turned scene, or (the keyboard's window, see
 * gh_window_panel_hosted) the panel itself. gh_note_windows (once per pass) records which window layers are hosted on the panel;
 * gh_use_root (before the first gh_panel/gh_corner_fmt/gh_highlight of a group) picks the turn of the group's window. */
static NSMutableSet *gh_panel_roots;
static CALayer *gh_root_of(CALayer *l);   /* defined below, where the hint pass uses it too */
static void gh_note_windows(NSArray<UIWindow *> *wins) {
    gh_panel_roots = [NSMutableSet set];
    NSMutableString *sig = [NSMutableString string];
    for (UIWindow *w in wins) {
        if (!gh_window_panel_hosted(w.windowLevel)) continue;
        CALayer *top = gh_root_of(w.layer);   /* a window's layers hang under a window layer of the scene: that top is every group's root */
        [gh_panel_roots addObject:[NSValue valueWithNonretainedObject:top]];
        [sig appendFormat:@" %s level=%.17g", object_getClassName(w), w.windowLevel];
    }
    static NSString *last; if (![sig isEqualToString:last ?: @""]) { last = [sig copy]; fprintf(stderr, "frostline-glass-hint panel-hosted windows (hints take no scene turn):%s\n", sig.length ? sig.UTF8String : " none"); }
}
static void gh_use_root(CALayer *root) { gh_turn = [gh_panel_roots containsObject:[NSValue valueWithNonretainedObject:root]] ? 1 : gh_scene_turn; }
static CGRect gh_panel(CGRect r) {
    double x = r.origin.x, y = r.origin.y, w = r.size.width, h = r.size.height;
    gh_panel_rect(gh_turn, gh_scene.width, gh_scene.height, &x, &y, &w, &h);
    return CGRectMake(x, y, w, h);
}
/* The corner radii take the scene's turn even in a panel-hosted window (gh_turn 1): its rects are already panel points, but the
 * radii are read in the layer's own axes, which UIKit turns with the scene inside the keyboard window. native-parity-1 12-14
 * (MEASURED lab 4, Moonlight landscape, 3x native look vs the Mac golden): the keyboard's top-right and bottom-left corners had
 * swapped radii (54.25 at the top right, 27 at the bottom left). */
static void gh_corner_fmt(NSMutableString *out, gh_corner c) {
    if (!gh_corner_any(c)) { [out appendString:@" -1 -1 -1 -1 0 -\n"]; return; }
    gh_panel_corners(gh_scene_turn, c.r);
    [out appendFormat:@" %.2f %.2f %.2f %.2f %d %c\n", c.r[0], c.r[1], c.r[2], c.r[3], c.cont, c.src];
}

/* np1 2a (sdf_grid.h): a contents-mode CASDFElementLayer's own shape. Its contents is the SDF image SwiftUI drew (the popover
 * background with its arrow); the rect and corner radii of the S line cannot carry it, and DisplayHost drew a capsule over the
 * padded box. The distances are sampled onto a grid about 2 pt apart and written once per image (content-addressed file);
 * the S line names it with " sdf=<id>". ew, eh: the element's size in the hint's points. nil = no grid (the capsule, as before):
 * another mode, no CGImage, a pixel format not read here, or a write that failed. */
static BOOL gh_write_file(const char *dir, const char *dst, NSData *bytes);
typedef struct { CGImageRef img; double z, o; float ew, eh; uint64_t id; } gh_grid_entry;
#define GH_GRIDS 8   /* a group's shape slots (FG_MAX_SHAPES): the grids one hint names fit, so none is evicted while named */
static gh_grid_entry gh_grids[GH_GRIDS]; static int gh_grid_next;
static NSString *gh_sdf_grid(CALayer *l, float ew, float eh) {
    @try {
        id mode = [l valueForKey:@"mode"];
        if (![[mode description] isEqualToString:@"contents"]) return nil;
    } @catch (NSException *x) { (void)x; return nil; }
    id c = l.contents;
    if (!c || CFGetTypeID((__bridge CFTypeRef)c) != CGImageGetTypeID() || !(ew > 0.5f) || !(eh > 0.5f)) return nil;
    CGImageRef img = (__bridge CGImageRef)c;
    double z = 0, o = 0;
    @try { z = [[l valueForKey:@"contentsZeroValueDistance"] doubleValue]; o = [[l valueForKey:@"contentsOneValueDistance"] doubleValue]; }
    @catch (NSException *x) { (void)x; return nil; }
    if (!(fabs(o - z) > 1e-3)) return nil;
    float qw = roundf(ew * 4) / 4, qh = roundf(eh * 4) / 4;
    for (int i = 0; i < GH_GRIDS; i++)
        if (gh_grids[i].img == img && gh_grids[i].z == z && gh_grids[i].o == o && gh_grids[i].ew == qw && gh_grids[i].eh == qh)
            return [NSString stringWithFormat:@"%016llx", (unsigned long long)gh_grids[i].id];
    size_t W = CGImageGetWidth(img), H = CGImageGetHeight(img), bpc = CGImageGetBitsPerComponent(img), bpp = CGImageGetBitsPerPixel(img);
    size_t bpr = CGImageGetBytesPerRow(img);
    CGBitmapInfo info = CGImageGetBitmapInfo(img); CGImageAlphaInfo ai = CGImageGetAlphaInfo(img);
    int isfloat = (info & kCGBitmapFloatComponents) != 0, first = ai == kCGImageAlphaFirst || ai == kCGImageAlphaPremultipliedFirst || ai == kCGImageAlphaNoneSkipFirst;
    uint32_t order = info & kCGBitmapByteOrderMask;
    int ch;   /* the first colour channel's component index in memory */
    if (isfloat && bpc == 16 && bpp == 64 && (order == kCGBitmapByteOrder16Little || order == kCGBitmapByteOrderDefault)) ch = first;
    else if (isfloat && bpc == 32 && bpp == 128 && (order == kCGBitmapByteOrder32Little || order == kCGBitmapByteOrderDefault)) ch = first;
    else if (!isfloat && bpc == 8 && bpp == 32) ch = order == kCGBitmapByteOrder32Little ? 3 - first : first;
    else return nil;
    if (W < 2 || H < 2 || W > 8192 || H > 8192) return nil;
    CFDataRef data = CGDataProviderCopyData(CGImageGetDataProvider(img));
    if (!data) return nil;
    const uint8_t *px = CFDataGetBytePtr(data); size_t plen = (size_t)CFDataGetLength(data);
    if (plen < bpr * (H - 1) + W * (bpp / 8)) { CFRelease(data); return nil; }
    int gw = (int)ceilf(ew / 2.f) + 1, gh = (int)ceilf(eh / 2.f) + 1;
    while ((long)gw * gh > FG_GRID_MAX_POINTS || gw > FG_GRID_MAX_DIM || gh > FG_GRID_MAX_DIM) { gw = gw / 2 + 1; gh = gh / 2 + 1; }
    NSMutableData *file = [NSMutableData dataWithLength:FG_GRID_HEADER + 2 * (size_t)gw * gh];
    uint8_t *b = file.mutableBytes;
    memcpy(b, "FGSD", 4); b[4] = 1;
    uint32_t u32[2] = {(uint32_t)gw, (uint32_t)gh}; float f32[2] = {ew, eh};
    memcpy(b + 8, u32, 8); memcpy(b + 16, f32, 8);   /* arm64: little-endian, as the format */
    size_t step = bpp / 8, comp = bpc / 8;
    for (int j = 0; j < gh; j++) {
        /* grid point (i, j) at (i ew / (gw - 1), j eh / (gh - 1)) points; pixel centres at (k + 0.5) W / ew per point */
        float fy = fminf(fmaxf((float)j / (gh - 1) * H - 0.5f, 0.f), (float)(H - 1));
        size_t y0 = (size_t)fy, y1 = y0 + 1 < H ? y0 + 1 : y0; float ty = fy - (float)y0;
        for (int i = 0; i < gw; i++) {
            float fx = fminf(fmaxf((float)i / (gw - 1) * W - 0.5f, 0.f), (float)(W - 1));
            size_t x0 = (size_t)fx, x1 = x0 + 1 < W ? x0 + 1 : x0; float tx = fx - (float)x0;
            float v[4];
            size_t xs[2] = {x0, x1}, ys[2] = {y0, y1};
            for (int k = 0; k < 4; k++) {
                const uint8_t *p = px + ys[k >> 1] * bpr + xs[k & 1] * step + (size_t)ch * comp;
                if (bpc == 16) { _Float16 h; memcpy(&h, p, 2); v[k] = (float)h; }
                else if (bpc == 32) memcpy(&v[k], p, 4);
                else v[k] = p[0] / 255.f;
            }
            float a = v[0] + (v[1] - v[0]) * tx, cc = v[2] + (v[3] - v[2]) * tx, val = a + (cc - a) * ty;
            double d = z + (o - z) * val;
            long q = lround(d * FG_GRID_UNIT); if (q > 32767) q = 32767; if (q < -32768) q = -32768;
            int16_t s16 = (int16_t)q; memcpy(b + FG_GRID_HEADER + 2 * ((size_t)j * gw + i), &s16, 2);
        }
    }
    CFRelease(data);
    uint64_t id = fg_grid_hash(b, file.length);
    char name[64]; snprintf(name, sizeof(name), "frostline-glass-sdf-%016llx.bin", (unsigned long long)id);
    static const char *dirs[] = {"/Users/runner/tmp", "/private/tmp"};
    BOOL ok = NO;
    for (int k = 0; k < 2 && !ok; k++) {
        char dst[256]; snprintf(dst, sizeof(dst), "%s/%s", dirs[k], name);
        /* SEC-2740 F5: an existing file is kept only if its bytes are these (another process of this device wrote the same grid);
         * a different file under the name is replaced, never trusted by its size */
        struct stat st; NSData *have = nil;
        if (!lstat(dst, &st) && S_ISREG(st.st_mode) && st.st_size == (off_t)file.length)
            have = [NSData dataWithContentsOfFile:@(dst) options:NSDataReadingUncached error:NULL];
        ok = [have isEqualToData:file] || gh_write_file(dirs[k], dst, file);
    }
    if (!ok) return nil;
    gh_grid_entry *e = &gh_grids[gh_grid_next++ % GH_GRIDS];
    if (e->img) {
        CGImageRelease(e->img);   /* held so its address is never another image's while cached */
        /* an evicted grid's file goes too, unless a cached entry (or this one) still names it: a shape whose SDF image changes
         * (a resizing glass) leaves at most GH_GRIDS files, and DisplayHost keeps the grids it already read */
        BOOL named = e->id == id;
        for (int i = 0; i < GH_GRIDS; i++) if (&gh_grids[i] != e && gh_grids[i].id == e->id) named = YES;
        for (int k = 0; !named && k < 2; k++) {
            char old[256]; snprintf(old, sizeof(old), "%s/frostline-glass-sdf-%016llx.bin", dirs[k], (unsigned long long)e->id);
            unlink(old);
        }
    }
    e->img = CGImageRetain(img); e->z = z; e->o = o; e->ew = qw; e->eh = qh; e->id = id;
    return [NSString stringWithFormat:@"%016llx", (unsigned long long)id];
}

static void gh_elements(CALayer *l, CALayer *root, CALayer *backdrop, NSMutableString *out, int *n, int depth) {
    if (!l || depth > 8 || *n >= 8) return;   /* lab 2 glass phase N: up to 8 shapes per group (FG_MAX_SHAPES) */
    if ([NSStringFromClass([l class]) isEqualToString:@"CASDFElementLayer"] && !l.hidden) {
        /* the element's geometry is copied by render-server match animations from a host layer (the GlassView /
         * tab bar platter): read that source layer, not the element's own (zero) model geometry */
        CALayer *source = nil;
        @try { source = [[l animationForKey:@"match-bounds"] valueForKey:@"sourceLayer"]; } @catch (NSException *x) { (void)x; }
        if (source && source.hidden) return;
        CALayer *p = source ? (GH_PL(source) ?: source) : (GH_PL(l) ?: l);
        CGRect r = [p convertRect:p.bounds toLayer:(GH_PL(root) ?: root)];
        /* lab 2 glass phase N: an element parked off-screen (MEASURED an RN app Map tab: a 5-element group with two elements at
         * x -4080 / -4028) is not drawn and must not take one of the group's shape slots (the on-screen back plate was dropped) */
        CGRect scr = CGRectInset((GH_PL(root) ?: root).bounds, -64, -64);
        if (r.size.width > 0.5 && r.size.height > 0.5 && CGRectIntersectsRect(r, scr)) {
            CGRect q = gh_panel(r);
            [out appendFormat:@"S %.2f %.2f %.2f %.2f %.2f", q.origin.x, q.origin.y, q.size.width, q.size.height, p.cornerRadius];
            gh_corner_fmt(out, gh_corner_find(l, source, backdrop, root, r));
            /* np1 2a: a contents-mode element's own shape (turn 1 = none: the grid is in the element's unturned points) */
            NSString *grid = gh_turn == 1 ? gh_sdf_grid(l, (float)r.size.width, (float)r.size.height) : nil;
            if (grid && [out hasSuffix:@"\n"]) { [out deleteCharactersInRange:NSMakeRange(out.length - 1, 1)]; [out appendFormat:@" sdf=%@\n", grid]; }
            ++*n;
        }
        return;
    }
    for (CALayer *s in l.sublayers) gh_elements(s, root, backdrop, out, n, depth + 1);
}

static NSString *gh_tint(CALayer *backdrop) {
    /* MaterialProvider (backdrop's superlayer) and the "SDF" layer are siblings under the glass group layer.
     * lab 2 glass phase K: also the SDF layer's plain (not backdrop-aware) vibrantColorMatrix, flag 2: UIKit's per-appearance
     * glass material (MEASURED, parity probe light sheet: [1.202 -1.001 -0.101 0 0.900 | ... | 0 0 0 1 0]); 1 = the
     * backdrop-aware tint (tintColor set), as before. */
    CALayer *group = backdrop.superlayer.superlayer;
    /* lab 2 glass phase K: sheets, alerts and the tab bar keep the tint layer as a sibling of the backdrop itself (MEASURED, parity
     * probe: UISDFBackdropView + UIKit.UISDFView, a CASDFLayer, under one parent); UIGlassEffect views name it "SDF" one level up */
    NSMutableArray *cands = [NSMutableArray array];
    for (CALayer *s in backdrop.superlayer.sublayers) if (s != backdrop && [NSStringFromClass([s class]) containsString:@"SDFLayer"]) [cands addObject:s];
    for (CALayer *s in group.sublayers) if ([s.name isEqualToString:@"SDF"]) [cands addObject:s];
    for (CALayer *s in cands) {
        for (id f in s.filters) {
            @try {
                if (![[f valueForKey:@"type"] isEqual:@"vibrantColorMatrix"]) continue;
                BOOL aware = [[f valueForKey:@"inputBackdropAware"] boolValue];
                NSValue *v = [f valueForKey:@"inputColorMatrix"];
                float m[20] = {0};
                if ([v isKindOfClass:[NSValue class]]) [v getValue:m size:sizeof(m)];
                NSMutableString *t = [NSMutableString stringWithString:aware ? @"1" : @"2"];
                for (int i = 0; i < 20; i++) [t appendFormat:@" %.4f", m[i]];
                return t;
            } @catch (NSException *x) { (void)x; }
        }
    }
    return @"0";
}

/* lab 2 glass phase M: the glassBackground filter's own material inputs (KVC on the app's CAFilter, model values), one "P" line
 * after the group's G line: "P <key>=<value> ..." (colours as r,g,b,a). DisplayHost (glass_ca.c) takes the material from these
 * instead of inferring it from h: SwiftUI's .clear glass has h 80 on every shape, saturation 1.06 (MEASURED phase M). */
static NSString *gh_fval(id v) {
    if (!v) return nil;
    if ([v isKindOfClass:[NSNumber class]]) return [NSString stringWithFormat:@"%.4g", [v doubleValue]];
    if (CFGetTypeID((__bridge CFTypeRef)v) == CGColorGetTypeID()) {
        CGColorRef c = (__bridge CGColorRef)v; const CGFloat *k = CGColorGetComponents(c); size_t n = CGColorGetNumberOfComponents(c);
        if (n == 2) return [NSString stringWithFormat:@"%.4g,%.4g,%.4g,%.4g", k[0], k[0], k[0], k[1]];
        if (n >= 4) return [NSString stringWithFormat:@"%.4g,%.4g,%.4g,%.4g", k[0], k[1], k[2], k[3]];
        return nil;
    }
    if ([v isKindOfClass:[NSValue class]] && !strcmp([(NSValue *)v objCType], @encode(CGSize))) {
        CGSize z = [(NSValue *)v CGSizeValue]; return [NSString stringWithFormat:@"%.4g,%.4g", z.width, z.height];
    }
    return nil;
}
/* Phase Q: transmit the group's own SDF key/fill effect. Absence is explicit; never infer it from app or geometry. */
static NSString *gh_highlight(CALayer *b) {
    NSMutableArray *cands = [NSMutableArray array];
    for (CALayer *s in b.superlayer.sublayers) if (s != b && [NSStringFromClass(s.class) isEqual:@"CASDFLayer"]) [cands addObject:s];
    for (CALayer *s in b.superlayer.superlayer.sublayers) if ([s.name isEqual:@"SDF"]) [cands addObject:s];
    for (CALayer *s in cands) {
        id e = nil; @try { e = [s valueForKey:@"effect"]; } @catch (NSException *x) { continue; }
        if (![NSStringFromClass([e class]) isEqual:@"CASDFKeyFillHighlightEffect"]) continue;
        NSMutableString *o = [NSMutableString stringWithString:@"H"];
        for (NSString *prefix in @[@"key", @"fill"]) {
            for (NSString *suffix in @[@"Color", @"Height", @"Angle", @"Spread", @"Amount", @"HeightScale", @"HeightOffset", @"SpreadScale", @"SpreadOffset"]) {
                id v = nil; @try { v = [e valueForKey:[prefix stringByAppendingString:suffix]]; } @catch (NSException *x) { return @""; }
                if (gh_turn != 1 && [suffix isEqualToString:@"Angle"] && [v isKindOfClass:NSNumber.class]) v = @(gh_panel_angle(gh_turn, [v doubleValue]));
                NSString *fv = gh_fval(v); if (!fv) return @"";
                [o appendFormat:@" %@", fv];
            }
        }
        @try {
            if ([[e valueForKey:@"global"] boolValue]) return @"";
            [o appendFormat:@" %.6g\n", [[e valueForKey:@"curvature"] doubleValue]];
        } @catch (NSException *x) { return @""; }
        return o;
    }
    return @"";
}
static NSArray *gh_material_keys(void) {
    static NSArray *k;
    if (!k) k = @[@"inputBlurRadius", @"inputFaceColorMatrixBlack", @"inputFaceColorMatrixWhite", @"inputFaceColorMatrixSaturation",
                  @"inputFaceColorMatrixFillColor", @"inputFaceOpacity", @"inputInnerRefractionAmount", @"inputInnerRefractionHeight",
                  @"inputOuterRefractionAmount", @"inputOuterRefractionHeight", @"inputRefractionOpacity", @"inputBleedAmount", @"inputBleedHeight",
                  @"inputBleedOpacity", @"inputBleedBlurRadius", @"inputBleedColorMatrixWhite", @"inputBleedColorMatrixBlack", @"inputBleedColorMatrixSaturation",
                  @"inputBlurOpacity0", @"inputBlurOpacity1", @"inputBlurOpacity2", @"inputBlurOpacity3", @"inputBlurOpacity4",
                  @"inputBlurDistance0", @"inputBlurDistance1", @"inputBlurDistance2", @"inputBlurDistance3", @"inputBlurDistance4",
                  @"inputShadowOpacity", @"inputSDRShadowOpacity", @"inputShadowRadius", @"inputShadowAmount", @"inputShadowHeight",
                  @"inputSDRHoldingToneWhite", @"inputClamp", @"inputTintColor", @"inputColor", @"inputAmount"];
    return k;
}
/* lab 2 glass phase M: SwiftUI glass groups (MEASURED, probe v2 .glassEffect(.regular.tint(c)), .glassProminent): the group layer
 * holds @0 the CABackdropLayer, @1/@0/@0 a CASDFLayer (CASDFGradientEffect) with a backdrop-aware vibrantColorMatrix (the tint,
 * luma-weighted: light blue rows r 0 | g .052 .176 .018 +.287 | b .085 .286 .029 +.600) under a destIn shape fill (@1/@0/@1),
 * @2 the content portal and @3 the material CASDFLayer. CA's software renderer has no backdrop-aware vibrant kernel (phase E),
 * so the tint never reached the frame. "T <opacity> <m00..m34 x20>" carries it to DisplayHost, which applies it over the glass. */
static CALayer *gh_root_of(CALayer *l);
/* lab 2 t140: " @ x y w h" for each visible CASDFElementLayer under a tint layer (geometry as gh_elements: match-bounds source) */
static void gh_tint_elements(CALayer *l, CALayer *root, NSMutableString *out, int depth) {
    if (!l || !root || depth > 8 || out.length > 1200) return;
    if ([NSStringFromClass([l class]) isEqualToString:@"CASDFElementLayer"]) {
        if (l.hidden) return;
        CALayer *source = nil;
        @try { source = [[l animationForKey:@"match-bounds"] valueForKey:@"sourceLayer"]; } @catch (NSException *x) { (void)x; }
        if (source && source.hidden) return;
        CALayer *p = source ? (GH_PL(source) ?: source) : (GH_PL(l) ?: l);
        CGRect r = [p convertRect:p.bounds toLayer:(GH_PL(root) ?: root)];
        CGRect q = gh_panel(r);
        if (r.size.width > 0.5 && r.size.height > 0.5) [out appendFormat:@" @ %.2f %.2f %.2f %.2f", q.origin.x, q.origin.y, q.size.width, q.size.height];
        return;
    }
    for (CALayer *s in l.sublayers) gh_tint_elements(s, root, out, depth + 1);
}

static NSString *gh_swiftui_tint(CALayer *b) {
    for (CALayer *a in b.superlayer.sublayers) {
        if (a == b || ![a.name isEqualToString:@"@1"]) continue;
        for (CALayer *c in a.sublayers) {
            if (![c.name isEqualToString:@"@0"]) continue;
            for (CALayer *d in c.sublayers) {
                if (![NSStringFromClass([d class]) containsString:@"SDFLayer"] || d.hidden) continue;
                for (id f in d.filters) {
                    @try {
                        if (![[f valueForKey:@"type"] isEqual:@"vibrantColorMatrix"] || ![[f valueForKey:@"inputBackdropAware"] boolValue]) continue;
                        NSValue *v = [f valueForKey:@"inputColorMatrix"]; float m[20] = {0};
                        if (![v isKindOfClass:[NSValue class]]) continue;
                        [v getValue:m size:sizeof(m)];
                        CALayer *pd = GH_PL(d) ?: d, *pc = GH_PL(c) ?: c, *pa = GH_PL(a) ?: a;
                        NSMutableString *t = [NSMutableString stringWithFormat:@"T %.4f", pd.opacity * pc.opacity * pa.opacity];
                        for (int i = 0; i < 20; i++) [t appendFormat:@" %.4f", m[i]];
                        [t appendString:@"\n"];
                        return t;
                    } @catch (NSException *x) { (void)x; }
                }
            }
        }
    }
    /* lab 2 glass phase N: any other backdrop-aware vibrantColorMatrix on a visible CASDFLayer of the glass group (UIKit's tinted
     * UIGlassEffect: the SDF layer's tint filter, spec 3.1), so the tint is the app's own matrix rather than a fixed one */
    CALayer *group = b.superlayer.superlayer;
    NSMutableArray *todo = [NSMutableArray arrayWithObjects:b.superlayer, group, nil];
    for (NSUInteger qi = 0; qi < todo.count && qi < 64; qi++) {
        CALayer *a = todo[qi]; if (!a) continue;
        for (CALayer *d in a.sublayers) {
            if (d == b || d.hidden) continue;
            if (qi < 8) [todo addObject:d];
            if (![NSStringFromClass([d class]) containsString:@"SDFLayer"]) continue;
            for (id f in d.filters) {
                @try {
                    if (![[f valueForKey:@"type"] isEqual:@"vibrantColorMatrix"] || ![[f valueForKey:@"inputBackdropAware"] boolValue]) continue;
                    NSValue *v = [f valueForKey:@"inputColorMatrix"]; float m[20] = {0};
                    if (![v isKindOfClass:[NSValue class]]) continue;
                    [v getValue:m size:sizeof(m)];
                    CALayer *pd = GH_PL(d) ?: d;
                    NSMutableString *t = [NSMutableString stringWithFormat:@"T %.4f", pd.opacity];
                    for (int i = 0; i < 20; i++) [t appendFormat:@" %.4f", m[i]];
                    /* lab 2 t140: the tint layer holds its own CASDFElementLayers, only the tinted ones (MEASURED NavProbe: a nav bar
                     * group with back, gear and Done has one tint layer whose only element is Done). " @ x y w h" per element (window
                     * points) limits the tint to those shapes; without it DisplayHost tinted every shape of the group blue. */
                    gh_tint_elements(d, gh_root_of(b), t, 0);
                    [t appendString:@"\n"];
                    return t;
                } @catch (NSException *x) { (void)x; }
            }
        }
    }
    return @"";
}
/* lab 2 glass phase M: the CASDFLayer that unions the group's shapes ("@0" under the backdrop) has a smoothness (MEASURED: 8 on
 * single shapes); GlassEffectContainer merges neighbouring shapes with it. "K <smoothness>" */
static NSString *gh_smoothness(CALayer *src) {
    if (!src) return @"";
    id v = nil; @try { v = [(GH_PL(src) ?: src) valueForKey:@"smoothness"]; } @catch (NSException *x) { (void)x; }
    if (![v isKindOfClass:[NSNumber class]]) return @"";
    return [NSString stringWithFormat:@"K %.3f\n", [v doubleValue]];
}
static NSString *gh_material(CALayer *b) {
    for (id f in b.filters) {
        @try {
            if (![[f valueForKey:@"type"] isEqual:@"glassBackground"]) continue;
            NSMutableString *o = [NSMutableString stringWithString:@"P"];
            for (NSString *k in gh_material_keys()) {
                id v = nil; @try { v = [f valueForKey:k]; } @catch (NSException *x) { continue; }
                NSString *t = gh_fval(v); if (t) [o appendFormat:@" %@=%@", [k substringFromIndex:5], t];
            }
            /* the glass's source: SwiftUI names its backdrop group "SwiftUI:<n>" (MEASURED probe v2), UIKit "_GlassGroup-<ptr>" */
            NSString *gn = nil; @try { gn = [[b valueForKey:@"groupName"] description]; } @catch (NSException *x) { (void)x; }
            [o appendFormat:@" src=%@\n", [gn hasPrefix:@"SwiftUI"] ? @"swiftui" : @"uikit"];
            return o;
        } @catch (NSException *x) { (void)x; }
    }
    return @"";
}

/* Phase D: CA's software path renders a backdrop filter at the backdrop layer's scale and composites that surface
 * upscaled (MEASURED: glass 0.25, tab bar 0.5); the glass is only sharp at scale 1, so lift glass backdrops to 1
 * (the one layer property this observer writes; file /Users/runner/tmp/frostline-glass-keep-scale opts out). */
static unsigned gh_lifted;
static void gh_lift_scale(CALayer *b, double scale) {
    if (!(scale > 0 && scale < 0.999)) return;
    static int keep = -1;
    if (keep < 0) keep = gh_tmpflag("/Users/runner/tmp/frostline-glass-keep-scale");
    if (keep) return;
    if (gh_no_writes) { gh_repair_wanted = 1; return; }   /* lab 3 v174: a rest check notes it */
    @try {
        [CATransaction begin]; [CATransaction setDisableActions:YES];
        [b setValue:@(1.0) forKey:@"scale"];
        [CATransaction commit];
        if (gh_lifted++ < 8) fprintf(stderr, "frostline-glass-hint scale %.3f -> 1 on %p\n", scale, (__bridge void *)b);
    } @catch (NSException *x) { (void)x; }
}


/* ---- lab 2 phase I: on-demand layer probe (read-only) ----
 * When /Users/runner/tmp/frostline-glass-probe-now exists, the next tick removes it and writes
 * /Users/runner/tmp/frostline-glass-probe-<k>.txt (k = 1, 2, ...; at most 40 probes, 400 KB each): the declared
 * properties of the SDF/backdrop layer classes (once), then for every CABackdropLayer in every window (any filter):
 * its window rect, filters, and the layer chain up to the window with each layer's rect, cornerRadius, maskedCorners,
 * cornerCurve, masksToBounds, mask, compositingFilter, delegate view class; then the glass group subtree (depth 6) with
 * the same properties, animations (class, keyPath(s), sourceLayer) and the shape-like keys of SDF layers; then every
 * UIVisualEffectView with its effect. Nothing is written to the app's layers. */
static unsigned gh_probe_k;
static void gh_ptree(NSMutableString *o, CALayer *l, CALayer *root, int depth, int maxd);
static NSString *gh_s(id v) { return v ? [[[v description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "] substringToIndex:MIN((NSUInteger)160, [[v description] length])] : @"nil"; }
static void gh_pl(NSMutableString *o, CALayer *l, CALayer *root, int depth) {
    CALayer *p = GH_PL(l) ?: l;
    CGRect r = gh_lrect(l, root);
    NSMutableArray *ft = [NSMutableArray array];
    for (id f in l.filters) { @try { [ft addObject:[f valueForKey:@"type"] ?: @"?"]; } @catch (NSException *x) { [ft addObject:@"!"]; } }
    NSString *cf = nil; @try { cf = [[l valueForKey:@"compositingFilter"] description]; } @catch (NSException *x) { (void)x; }
    [o appendFormat:@"%*s%@ %p name=%@ del=%@ rect=%.2f,%.2f,%.2fx%.2f cr=%.2f mc=%lu curve=%@ m2b=%d hid=%d op=%.2f mask=%@ cf=%@ filters=[%@] contents=%@ subs=%lu",
        depth * 2, "", NSStringFromClass([l class]), (__bridge void *)l, l.name ?: @"-", l.delegate ? NSStringFromClass([l.delegate class]) : @"-",
        r.origin.x, r.origin.y, r.size.width, r.size.height, p.cornerRadius, (unsigned long)l.maskedCorners, l.cornerCurve, l.masksToBounds,
        l.hidden, p.opacity, l.mask ? [NSString stringWithFormat:@"%@(%.2f,%.2f,%.2fx%.2f cr=%.2f curve=%@)", NSStringFromClass([l.mask class]),
        gh_lrect(l.mask, root).origin.x, gh_lrect(l.mask, root).origin.y, gh_lrect(l.mask, root).size.width, gh_lrect(l.mask, root).size.height,
        l.mask.cornerRadius, l.mask.cornerCurve] : @"-", cf ?: @"-", [ft componentsJoinedByString:@","], l.contents ? NSStringFromClass([l.contents class]) : @"-",
        (unsigned long)l.sublayers.count];
    /* lab 2 glass phase K: filter inputs (colour matrices as 20 floats, radii, amounts, backdrop awareness, colours) */
    for (id f in l.filters) {
        NSString *ty = nil; @try { ty = [f valueForKey:@"type"]; } @catch (NSException *x) { continue; }
        [o appendFormat:@" F{%@", ty ?: @"?"];
        for (NSString *k in @[@"inputColorMatrix", @"inputRadius", @"inputAmount", @"inputBackdropAware", @"inputColor", @"inputColor0", @"inputColor1",
                              @"inputReversed", @"inputBias", @"inputScale", @"inputNormalizeEdges", @"inputValues"]) {
            id v = nil; @try { v = [f valueForKey:k]; } @catch (NSException *x) { continue; }
            if (!v) continue;
            if ([v isKindOfClass:NSValue.class] && !strcmp([(NSValue *)v objCType], "{CAColorMatrix=ffffffffffffffffffff}")) {
                float m[20]; [(NSValue *)v getValue:m size:sizeof(m)];
                [o appendFormat:@" %@=[%.3f %.3f %.3f %.3f %.3f|%.3f %.3f %.3f %.3f %.3f|%.3f %.3f %.3f %.3f %.3f|%.3f %.3f %.3f %.3f %.3f]", k,
                    m[0], m[1], m[2], m[3], m[4], m[5], m[6], m[7], m[8], m[9], m[10], m[11], m[12], m[13], m[14], m[15], m[16], m[17], m[18], m[19]];
            } else if (CFGetTypeID((__bridge CFTypeRef)v) == CGColorGetTypeID()) {
                const CGFloat *c = CGColorGetComponents((__bridge CGColorRef)v); size_t n = CGColorGetNumberOfComponents((__bridge CGColorRef)v);
                [o appendFormat:@" %@=(%.3f,%.3f,%.3f,%.3f)", k, n > 0 ? c[0] : 0, n > 1 ? c[1] : 0, n > 2 ? c[2] : 0, n > 3 ? c[3] : (n > 1 ? c[n - 1] : 0)];
            } else [o appendFormat:@" %@=%@", k, gh_s(v)];
        }
        /* lab 2 glass phase M: every input of glass and vibrant filters (inputKeys, KVC) */
        if ([ty isEqual:@"glassBackground"] || [ty isEqual:@"vibrantColorMatrix"] || [ty isEqual:@"colorMatrix"]) {
            NSArray *ks = nil; @try { if ([f respondsToSelector:NSSelectorFromString(@"inputKeys")]) ks = [f valueForKey:@"inputKeys"]; } @catch (NSException *x) { (void)x; }
            if (![ks isKindOfClass:[NSArray class]]) ks = gh_material_keys();
            for (NSString *k in ks) {
                if (![k isKindOfClass:[NSString class]] || [k isEqual:@"inputColorMatrix"]) continue;
                id v = nil; @try { v = [f valueForKey:k]; } @catch (NSException *x) { continue; }
                NSString *t = gh_fval(v); [o appendFormat:@" %@=%@", k, t ?: gh_s(v)];
            }
        }
        [o appendString:@"}"];
    }
    if (l.backgroundColor) { const CGFloat *c = CGColorGetComponents(l.backgroundColor); size_t n = CGColorGetNumberOfComponents(l.backgroundColor);
        [o appendFormat:@" bgc=(%.3f,%.3f,%.3f,%.3f)/%zu", n > 0 ? c[0] : 0, n > 2 ? c[1] : c[0], n > 2 ? c[2] : c[0], c[n - 1], n]; }
    NSString *cn = NSStringFromClass([l class]);
    if ([cn hasPrefix:@"CASDF"] || [cn containsString:@"Backdrop"] || [cn containsString:@"Shape"]) {
        for (NSString *k in @[@"shape", @"shapes", @"path", @"cornerRadius", @"cornerCurve", @"cornerRadii", @"radius", @"effect", @"sdfShape",
                              @"curvature", @"smoothness", @"inset", @"bleed", @"groupName", @"scale", @"captureOnly", @"allowsInPlaceFiltering"]) {
            id v = nil; @try { v = [l valueForKey:k]; } @catch (NSException *x) { continue; }
            if (v) [o appendFormat:@" %@=%@", k, gh_s(v)];
        }
    }
    if ([cn hasPrefix:@"CASDF"]) {
        id e = nil; @try { e = [l valueForKey:@"effect"]; } @catch (NSException *x) { (void)x; }
        if (e) {
            [o appendFormat:@" E{%@", NSStringFromClass([e class])];
            for (NSString *k in @[@"keyColor", @"keyHeightScale", @"keyHeightOffset", @"keySpreadScale", @"keySpreadOffset", @"keyHeight", @"keyAngle", @"keySpread", @"keyAmount", @"fillColor", @"fillHeightScale", @"fillHeightOffset", @"fillSpreadScale", @"fillSpreadOffset", @"fillHeight", @"fillAngle", @"fillSpread", @"fillAmount", @"curvature", @"global", @"color", @"height", @"angle", @"spread", @"amount"]) {
                id v = nil; @try { v = [e valueForKey:k]; } @catch (NSException *x) { continue; }
                if (v) [o appendFormat:@" %@=%@", k, gh_fval(v) ?: gh_s(v)];
            }
            [o appendString:@"}"];
        }
    }
    if ([l.delegate isKindOfClass:[UIView class]]) {
        UIView *v = (UIView *)l.delegate;
        SEL cc = NSSelectorFromString(@"cornerConfiguration");
        if ([v respondsToSelector:cc]) { @try { [o appendFormat:@" cornerConfiguration=%@", gh_s([v valueForKey:@"cornerConfiguration"])]; } @catch (NSException *x) { (void)x; } }
    }
    for (NSString *k in l.animationKeys) {
        CAAnimation *a = [l animationForKey:k]; id kp = nil, src = nil;
        @try { kp = [a valueForKey:@"keyPaths"] ?: [a valueForKey:@"keyPath"]; } @catch (NSException *x) { (void)x; }
        @try { src = [a valueForKey:@"sourceLayer"]; } @catch (NSException *x) { (void)x; }
        [o appendFormat:@" anim[%@:%@ kp=%@ src=%@ %p]", k, NSStringFromClass([a class]), gh_s(kp), src ? NSStringFromClass([src class]) : @"-", (__bridge void *)src];
        if ([src isKindOfClass:[CALayer class]]) {
            CALayer *s = src, *sp = GH_PL(s) ?: s; CGRect sr = gh_lrect(s, root);
            [o appendFormat:@"{srcdel=%@ rect=%.2f,%.2f,%.2fx%.2f cr=%.2f mc=%lu curve=%@}", s.delegate ? NSStringFromClass([s.delegate class]) : @"-",
                sr.origin.x, sr.origin.y, sr.size.width, sr.size.height, sp.cornerRadius, (unsigned long)s.maskedCorners, s.cornerCurve];
        }
    }
    gh_corner cc = gh_corner_of(l, 'x');
    if (gh_corner_any(cc)) [o appendFormat:@" radii=%.2f,%.2f,%.2f,%.2f raw=%.2f,%.2f,%.2f,%.2f cont=%d", cc.r[0], cc.r[1], cc.r[2], cc.r[3], cc.raw[0], cc.raw[1], cc.raw[2], cc.raw[3], cc.cont];
    if (l.backgroundColor) { const CGFloat *k = CGColorGetComponents(l.backgroundColor); size_t nk = CGColorGetNumberOfComponents(l.backgroundColor);
        [o appendFormat:@" bg=%.2f,%.2f,%.2f,%.2f", nk > 0 ? k[0] : 0, nk > 2 ? k[1] : (nk > 0 ? k[0] : 0), nk > 2 ? k[2] : (nk > 0 ? k[0] : 0), CGColorGetAlpha(l.backgroundColor)]; }
    if (l.shadowOpacity > 0) [o appendFormat:@" shadow=%.2f/%.1f path=%d", l.shadowOpacity, l.shadowRadius, l.shadowPath != NULL];
    /* phase J: transforms (model and presentation), anchor, bounds origin, contents scale */
    {
        CATransform3D t = l.transform, pt = p.transform, st = l.sublayerTransform;
        #define GH_T(name, m) if (!CATransform3DIsIdentity(m)) [o appendFormat:@" %s=[%.3g %.3g %.3g %.3g|%.3g %.3g %.3g %.3g|%.3g %.3g %.3g %.3g|%.3g %.3g %.3g %.3g]", name, \
            m.m11, m.m12, m.m13, m.m14, m.m21, m.m22, m.m23, m.m24, m.m31, m.m32, m.m33, m.m34, m.m41, m.m42, m.m43, m.m44];
        GH_T("T", t) if (memcmp(&t, &pt, sizeof(t))) { GH_T("PT", pt) } GH_T("ST", st)
        #undef GH_T
        if (l.anchorPoint.x != 0.5 || l.anchorPoint.y != 0.5 || l.anchorPointZ != 0) [o appendFormat:@" ap=%.2f,%.2f,%.2f", l.anchorPoint.x, l.anchorPoint.y, l.anchorPointZ];
        if (l.bounds.origin.x != 0 || l.bounds.origin.y != 0) [o appendFormat:@" bo=%.1f,%.1f", l.bounds.origin.x, l.bounds.origin.y];
        if (!l.isDoubleSided) [o appendString:@" single-sided"];
        if (p.opacity != l.opacity) [o appendFormat:@" model_op=%.2f", l.opacity];
        id fl = nil; @try { fl = [l valueForKey:@"flipsHorizontalAxis"]; } @catch (NSException *x) { (void)x; }
        if ([fl boolValue]) [o appendString:@" flipsH"];
        for (NSString *k in @[@"preservesDepth", @"allowsDisplayCompositing", @"inheritsTiming", @"disableUpdateMask", @"hitTestsAsOpaque"]) {
            id v = nil; @try { v = [l valueForKey:k]; } @catch (NSException *x) { continue; }
            if ([v isKindOfClass:[NSNumber class]] && [v boolValue] != ([k isEqualToString:@"allowsDisplayCompositing"] || [k isEqualToString:@"inheritsTiming"])) [o appendFormat:@" %@=%@", k, v];
        }
        if (l.speed != 1 || l.timeOffset != 0 || l.beginTime != 0) [o appendFormat:@" timing=speed%.2f,off%.2f,begin%.2f", l.speed, l.timeOffset, l.beginTime];
    }
    /* phase J: z order, group flags and portal sources (menu label diagnosis) */
    if (l.zPosition != 0) [o appendFormat:@" z=%.2f", l.zPosition];
    if (!l.allowsGroupOpacity) [o appendString:@" groupOpacity=0"];
    if ([cn isEqualToString:@"CAPortalLayer"] || [cn containsString:@"Portal"]) {
        for (NSString *k in @[@"hidesSourceLayer", @"matchesPosition", @"matchesTransform", @"matchesOpacity", @"sourceContextId", @"sourceLayerRenderId", @"crossDisplay"]) {
            id v = nil; @try { v = [l valueForKey:k]; } @catch (NSException *x) { continue; }
            if (v) [o appendFormat:@" %@=%@", k, gh_s(v)];
        }
        CALayer *src = nil; @try { src = [l valueForKey:@"sourceLayer"]; } @catch (NSException *x) { (void)x; }
        if ([src isKindOfClass:[CALayer class]]) {
            CGRect sr = gh_lrect(src, root);
            [o appendFormat:@" PSRC=%@ %p del=%@ rect=%.2f,%.2f,%.2fx%.2f hid=%d subs=%lu", NSStringFromClass([src class]), (__bridge void *)src,
                src.delegate ? NSStringFromClass([src.delegate class]) : @"-", sr.origin.x, sr.origin.y, sr.size.width, sr.size.height, src.hidden,
                (unsigned long)src.sublayers.count];
        } else [o appendString:@" PSRC=nil"];
    }
    { id mt = nil; @try { mt = [l valueForKey:@"meshTransform"]; } @catch (NSException *x) { (void)x; }
      if (mt) [o appendFormat:@" MESH=%@ %@", NSStringFromClass([mt class]), gh_s(mt)];
      CALayer *pp = GH_PL(l); id pmt = nil; @try { pmt = [pp valueForKey:@"meshTransform"]; } @catch (NSException *x) { (void)x; }
      if (pmt && pmt != mt) [o appendFormat:@" PMESH=%@", gh_s(pmt)]; }
    if (l.contents) { CFTypeRef c = (__bridge CFTypeRef)l.contents; CFStringRef d = CFCopyTypeIDDescription(CFGetTypeID(c));
      [o appendFormat:@" ctype=%@", (__bridge NSString *)d]; if (d) CFRelease(d); }
    for (NSString *k in @[@"contentsMultiplyColor", @"contentsSwizzle", @"contentsFormat", @"rasterizationScale", @"shouldRasterize", @"allowsEdgeAntialiasing"]) {
        if (![cn containsString:@"Label"]) break;
        id v = nil; @try { v = [l valueForKey:k]; } @catch (NSException *x) { continue; }
        if (v) [o appendFormat:@" %@=%@", k, gh_s(v)];
    }
    if ([cn containsString:@"Label"] && l.contents) {
        CGImageRef im = (__bridge CGImageRef)l.contents;
        if (CFGetTypeID(im) == CGImageGetTypeID()) [o appendFormat:@" img=%zux%zu", CGImageGetWidth(im), CGImageGetHeight(im)];
    }
    [o appendString:@"\n"];
}
/* phase J: every CAPortalLayer in the window (its line, then its ancestor chain as delegate classes) */
static void gh_portals(CALayer *l, CALayer *root, NSMutableString *o, int depth) {
    if (!l || depth > 80 || o.length > 380000) return;
    if ([NSStringFromClass([l class]) containsString:@"Portal"]) {
        gh_pl(o, l, root, 1);
        [o appendString:@"    chain:"];
        int hops = 0;
        for (CALayer *u = l.superlayer; u && hops < 24; u = u.superlayer, hops++) {
            CALayer *pu = GH_PL(u) ?: u;
            [o appendFormat:@" %@%s%s", u.delegate ? NSStringFromClass([u.delegate class]) : NSStringFromClass([u class]), u.hidden ? "[H]" : "",
                pu.opacity < 0.01 ? "[A0]" : ""];
        }
        [o appendString:@"\n"];
    }
    for (CALayer *s in l.sublayers) gh_portals(s, root, o, depth + 1);
}
/* phase J: every UILabel layer in the window: text, colours (as set and resolved), font, contents format, EDR flags, and the
 * pixels of its contents rendered app-side (alpha sum, mean colour of covered pixels) */
static int gh_nlabels;
static void gh_labels(CALayer *l, CALayer *root, NSMutableString *o, int depth) {
    if (!l || depth > 80 || o.length > 380000 || gh_nlabels >= 60) return;
    if ([l.delegate isKindOfClass:[UILabel class]]) {
        UILabel *lb = (UILabel *)l.delegate; CGRect r = gh_lrect(l, root); gh_nlabels++;
        UIColor *tc = lb.textColor, *rc = [tc resolvedColorWithTraitCollection:lb.traitCollection];
        CGFloat cr = -1, cg = -1, cb = -1, ca = -1; [rc getRed:&cr green:&cg blue:&cb alpha:&ca];
        NSString *fmt = nil; @try { fmt = l.contentsFormat; } @catch (NSException *x) { (void)x; }
        id edr = nil, pdr = nil, tl = nil;
        @try { edr = [l valueForKey:@"wantsExtendedDynamicRangeContent"]; } @catch (NSException *x) { (void)x; }
        @try { pdr = [l valueForKey:@"preferredDynamicRange"]; } @catch (NSException *x) { (void)x; }
        @try { tl = [lb valueForKey:@"_textLayoutEngine"]; } @catch (NSException *x) { (void)x; }
        size_t W = (size_t)fmax(1, ceil(l.bounds.size.width)), H = (size_t)fmax(1, ceil(l.bounds.size.height));
        unsigned long asum = 0, n = 0; double mr = 0, mg = 0, mb = 0;
        if (W * H < 400000) {
            uint8_t *buf = calloc(W * H, 4);
            CGColorSpaceRef cs = CGColorSpaceCreateDeviceRGB();
            CGContextRef ctx = CGBitmapContextCreate(buf, W, H, 8, W * 4, cs, kCGImageAlphaPremultipliedLast);
            if (ctx) { [l renderInContext:ctx]; CGContextRelease(ctx); }
            CGColorSpaceRelease(cs);
            for (size_t i = 0; i < W * H; i++) { uint8_t a = buf[i * 4 + 3]; asum += a; if (a > 16) { n++; mr += buf[i * 4] * 255.0 / a; mg += buf[i * 4 + 1] * 255.0 / a; mb += buf[i * 4 + 2] * 255.0 / a; } }
            free(buf);
        }
        [o appendFormat:@"label %p rect=%.1f,%.1f,%.1fx%.1f text=\"%@\" color=%@ resolved=%.3f,%.3f,%.3f,%.3f font=%@ %.1f alpha=%.2f fmt=%@ edr=%@ pdr=%@ cscale=%.1f ctype=%@ render_asum=%lu covered=%lu mean=%.0f,%.0f,%.0f sup=%@\n",
            (__bridge void *)l, r.origin.x, r.origin.y, r.size.width, r.size.height, [lb.text ?: @"" substringToIndex:MIN((NSUInteger)24, lb.text.length)],
            gh_s(tc), cr, cg, cb, ca, lb.font.fontName, lb.font.pointSize, lb.alpha, fmt ?: @"nil", edr ?: @"-", pdr ?: @"-", l.contentsScale,
            l.contents ? (__bridge_transfer NSString *)CFCopyTypeIDDescription(CFGetTypeID((__bridge CFTypeRef)l.contents)) : @"-",
            asum / 255, n, n ? mr / n : 0, n ? mg / n : 0, n ? mb / n : 0, l.superlayer.delegate ? NSStringFromClass([l.superlayer.delegate class]) : @"-"];
    }
    for (CALayer *s in l.sublayers) gh_labels(s, root, o, depth + 1);
}
/* phase J: full subtree (depth 40) of every _UIContextMenuContainerView layer, for "menu" probes */
static void gh_menu_find(CALayer *l, CALayer *root, NSMutableString *o, int depth) {
    if (!l || depth > 80 || o.length > 380000) return;
    if ([NSStringFromClass([l.delegate class]) isEqualToString:@"_UIContextMenuContainerView"]) {
        [o appendString:@"== menu subtree\n"]; gh_ptree(o, l, root, 0, 40); return;
    }
    for (CALayer *s in l.sublayers) gh_menu_find(s, root, o, depth + 1);
}
/* region probe: every layer (any window, depth 80) intersecting the region with an area <= 40,000 pt^2 */
static void gh_region(NSMutableString *o, CALayer *l, CALayer *root, CGRect region, int depth) {
    if (!l || depth > 80 || o.length > 380000) return;
    CGRect r = gh_lrect(l, root);
    if (CGRectIntersectsRect(r, region) && r.size.width * r.size.height <= 40000) gh_pl(o, l, root, depth % 30);
    for (CALayer *s in l.sublayers) gh_region(o, s, root, region, depth + 1);
}
static void gh_ptree(NSMutableString *o, CALayer *l, CALayer *root, int depth, int maxd) {
    if (!l || o.length > 380000) return;
    gh_pl(o, l, root, depth);
    if (depth >= maxd) return;
    for (CALayer *s in l.sublayers) gh_ptree(o, s, root, depth + 1, maxd);
}
static void gh_props_of(NSMutableString *o, NSString *name) {
    Class c = NSClassFromString(name);
    for (; c && c != [CALayer class] && c != [NSObject class]; c = class_getSuperclass(c)) {
        unsigned n = 0; objc_property_t *ps = class_copyPropertyList(c, &n);
        NSMutableArray *a = [NSMutableArray array];
        for (unsigned i = 0; i < n; i++) [a addObject:@(property_getName(ps[i]))];
        free(ps);
        [o appendFormat:@"class %@ props: %@\n", NSStringFromClass(c), [a componentsJoinedByString:@" "]];
    }
}
static void gh_find_backdrops(CALayer *l, NSMutableArray *out, int depth) {
    if (!l || depth > 80 || out.count > 64) return;
    if ([NSStringFromClass([l class]) containsString:@"Backdrop"]) [out addObject:l];
    for (CALayer *s in l.sublayers) gh_find_backdrops(s, out, depth + 1);
}
static void gh_find_effects(UIView *v, NSMutableString *o, CALayer *root, int depth) {
    if (!v || depth > 80 || o.length > 380000) return;
    if ([v isKindOfClass:[UIVisualEffectView class]]) {
        CGRect r = gh_lrect(v.layer, root);
        [o appendFormat:@"effectview %@ %p rect=%.2f,%.2f,%.2fx%.2f hidden=%d alpha=%.2f effect=%@ cr=%.2f curve=%@\n", NSStringFromClass([v class]), (__bridge void *)v,
            r.origin.x, r.origin.y, r.size.width, r.size.height, v.hidden, v.alpha, gh_s(((UIVisualEffectView *)v).effect), v.layer.cornerRadius, v.layer.cornerCurve];
    }
    for (UIView *s in v.subviews) gh_find_effects(s, o, root, depth + 1);
}
static void gh_probe(void) {
#ifdef FROSTLINE_GLASS_HINT_HOSTED
    return;   /* t65 (review F3): never in a view service */
#endif
    static const char *trig = "/Users/runner/tmp/frostline-glass-probe-now";
    if (access(trig, F_OK) != 0 || gh_probe_k >= 40) return;
    double rx = 0, ry = 0, rw = 0, rh = 0; int region = 0;
    FILE *tf = fopen(trig, "r"); int menu = 0;
    if (tf) { char w[16] = {0}; if (fscanf(tf, "%15s", w) == 1 && !strcmp(w, "menu")) menu = 1; else { rewind(tf); region = fscanf(tf, "%lf %lf %lf %lf", &rx, &ry, &rw, &rh) == 4; } fclose(tf); }
    unlink(trig);
    NSMutableString *o = [NSMutableString string];
    if (gh_probe_k == 0) for (NSString *n in @[@"CASDFLayer", @"CASDFElementLayer", @"CASDFGlassDisplacementEffect", @"CASDFKeyFillHighlightEffect", @"CASDFGlassHighlightEffect", @"CABackdropLayer"]) gh_props_of(o, n);
    gh_probe_k++;
    for (UIScene *scene in UIApplication.sharedApplication.connectedScenes) {
        if (![scene isKindOfClass:[UIWindowScene class]]) continue;
        for (UIWindow *w in ((UIWindowScene *)scene).windows) {
            CALayer *root = w.layer;
            [o appendFormat:@"window %@ %p hidden=%d key=%d level=%.0f frame=%@\n", NSStringFromClass([w class]), (__bridge void *)w, w.hidden, w.isKeyWindow,
                w.windowLevel, NSStringFromCGRect(w.frame)];
            if (menu) { [o appendString:@"== labels\n"]; gh_nlabels = 0; gh_labels(root, root, o, 0); }
            if (menu) { gh_menu_find(root, root, o, 0); [o appendString:@"== portals\n"]; gh_portals(root, root, o, 0); continue; }
            NSMutableArray *bs = [NSMutableArray array];
            gh_find_backdrops(root, bs, 0);
            for (CALayer *b in bs) {
                [o appendString:@"== backdrop chain (backdrop first, up to the window)\n"];
                int hops = 0;
                for (CALayer *u = b; u && hops < 30; u = u.superlayer, hops++) gh_pl(o, u, root, 1);
                [o appendString:@"== group subtree (backdrop's grandparent)\n"];
                gh_ptree(o, b.superlayer.superlayer ?: b, root, 1, 6);
            }
            gh_find_effects(w, o, root, 0);
            if (region) { [o appendFormat:@"== region %.0f,%.0f,%.0fx%.0f\n", rx, ry, rw, rh]; gh_region(o, root, root, CGRectMake(rx, ry, rw, rh), 0); }
        }
    }
    NSString *path = [NSString stringWithFormat:@"/Users/runner/tmp/frostline-glass-probe-%u.txt", gh_probe_k];
    if (o.length > 400000) [o deleteCharactersInRange:NSMakeRange(400000, o.length - 400000)];
    [o writeToFile:path atomically:YES encoding:NSUTF8StringEncoding error:nil];
    fprintf(stderr, "frostline-glass-hint probe %u written (%lu bytes)\n", gh_probe_k, (unsigned long)o.length);
}

/* ---- lab 2 phase I: tab glyph watcher (read-only) ----
 * Once per second, every layer under the floating tab bar's platters (depth 7) that has contents, filters, a
 * compositingFilter or a mask gets a signature: class, address, contents (class/address; a CGImage's size, alpha sum
 * and mean colour, measured once per image), hidden, opacity (model/presentation), window rect, filter types,
 * compositingFilter, superlayer. Changes are logged as "frostline-glass-glyph" lines (at most 1,500), with a full
 * listing at the first sight of the bar and every 120 s. */
static NSMutableDictionary *gh_glyph_last, *gh_img_sig;
static unsigned gh_glyph_lines, gh_glyph_full;
static NSString *gh_image_sig(id contents) {
    if (!contents) return @"nil";
    if (CFGetTypeID((__bridge CFTypeRef)contents) != CGImageGetTypeID()) return [NSString stringWithFormat:@"%@:%p", NSStringFromClass([contents class]), (__bridge void *)contents];
    NSValue *key = [NSValue valueWithPointer:(__bridge void *)contents];
    NSString *s = gh_img_sig[key];
    if (s) return s;
    CGImageRef im = (__bridge CGImageRef)contents;
    size_t w = CGImageGetWidth(im), h = CGImageGetHeight(im);
    unsigned long as = 0, rs = 0, gs = 0, bs = 0;
    if (w && h && w * h <= 512 * 512) {
        uint8_t *buf = calloc(w * h, 4);
        CGColorSpaceRef cs = CGColorSpaceCreateDeviceRGB();
        CGContextRef cx = buf ? CGBitmapContextCreate(buf, w, h, 8, w * 4, cs, (CGBitmapInfo)kCGImageAlphaPremultipliedLast) : NULL;
        if (cx) { CGContextDrawImage(cx, CGRectMake(0, 0, w, h), im); CGContextRelease(cx); }
        CGColorSpaceRelease(cs);
        for (size_t i = 0; buf && i < w * h; i++) { rs += buf[i * 4]; gs += buf[i * 4 + 1]; bs += buf[i * 4 + 2]; as += buf[i * 4 + 3]; }
        free(buf);
    }
    s = [NSString stringWithFormat:@"img:%p %zux%zu a=%lu rgb=%lu,%lu,%lu prov=%p", (__bridge void *)contents, w, h, as,
         as ? rs * 255 / as : 0, as ? gs * 255 / as : 0, as ? bs * 255 / as : 0, (void *)CGImageGetDataProvider(im)];
    if (gh_img_sig.count > 256) [gh_img_sig removeAllObjects];
    gh_img_sig[key] = s;
    return s;
}
static void gh_glyph_walk(CALayer *l, CALayer *root, NSString *path, int depth, NSMutableDictionary *now) {
    if (!l || depth > 7) return;
    id cf = nil; @try { cf = [l valueForKey:@"compositingFilter"]; } @catch (NSException *x) { (void)x; }
    if (l.contents || l.filters.count || cf || l.mask || [NSStringFromClass([l class]) containsString:@"Portal"]) {
        CALayer *p = GH_PL(l) ?: l; CGRect r = gh_lrect(l, root);
        NSMutableArray *ft = [NSMutableArray array];
        for (id f in l.filters) { @try { [ft addObject:[f valueForKey:@"type"] ?: @"?"]; } @catch (NSException *x) { [ft addObject:@"!"]; } }
        NSString *src = @"";
        if ([NSStringFromClass([l class]) containsString:@"Portal"]) { @try { src = [NSString stringWithFormat:@" portal=%p hides=%@", (__bridge void *)[l valueForKey:@"sourceLayer"], [l valueForKey:@"hidesSourceLayer"]]; } @catch (NSException *x) { (void)x; } }
        now[path] = [NSString stringWithFormat:@"%@ %p del=%@ c=%@ hid=%d op=%.2f/%.2f rect=%.1f,%.1f,%.1fx%.1f f=[%@] cf=%@ mask=%@ sup=%p%@",
            NSStringFromClass([l class]), (__bridge void *)l, l.delegate ? NSStringFromClass([l.delegate class]) : @"-", gh_image_sig(l.contents), l.hidden,
            l.opacity, p.opacity, r.origin.x, r.origin.y, r.size.width, r.size.height, [ft componentsJoinedByString:@","], cf ?: @"-",
            l.mask ? NSStringFromClass([l.mask class]) : @"-", (__bridge void *)l.superlayer, src];
    }
    NSUInteger i = 0;
    for (CALayer *s in l.sublayers) gh_glyph_walk(s, root, [NSString stringWithFormat:@"%@.%lu", path, (unsigned long)i++], depth + 1, now);
}
static void gh_glyphs(CALayer *root, double t) {
    if (gh_glyph_lines >= 1500 || !gh_tabbars) return;
    if (!gh_glyph_last) { gh_glyph_last = [NSMutableDictionary dictionary]; gh_img_sig = [NSMutableDictionary dictionary]; }
    NSMutableDictionary *now = [NSMutableDictionary dictionary];
    NSUInteger pi = 0;
    for (UIView *v in gh_tabbars) { if (v) gh_glyph_walk(v.layer, root, [NSString stringWithFormat:@"P%lu", (unsigned long)pi], 0, now); pi++; }
    if (!now.count) return;
    BOOL full = gh_glyph_full == 0 || t - gh_glyph_full >= 120;
    if (full) gh_glyph_full = (unsigned)t ?: 1;
    for (NSString *k in [now.allKeys sortedArrayUsingSelector:@selector(compare:)]) {
        NSString *old = gh_glyph_last[k];
        if (!full && [old isEqualToString:now[k]]) continue;
        if (gh_glyph_lines++ >= 1500) break;
        fprintf(stderr, "frostline-glass-glyph t=%.1f %s %s %s\n", t, full ? "full" : (old ? "chg" : "new"), k.UTF8String, [now[k] UTF8String]);
    }
    for (NSString *k in gh_glyph_last) if (!now[k] && gh_glyph_lines++ < 1500) fprintf(stderr, "frostline-glass-glyph t=%.1f gone %s\n", t, k.UTF8String);
    gh_glyph_last = now;
}

/* ---- lab 2 phase I: tab item image guard (the vanishing tab glyph) ----
 * MEASURED (l2i-h3, and phase H l2h-3 / l2h-s1): about 66 s after launch the app re-requests every tab icon
 * (assets/tab-icons/*.png, 5 times each in ~3 s) from the Metro front. Now and then one request stalls in the app: the
 * front sends the response (its log line comes 5 s late, when it gives up waiting for the client's close), the app never
 * reads it, and NSURLSession fails the load after 60 s (NSURLErrorDomain -1001). The tab library then sets that tab's
 * image to nil and UIKit lays the button out without a glyph (UIImageView 2x2, image layers removed), which stays.
 * In 11 lab 2 runs the glyph went missing exactly in the 3 runs with such a timeout (map.png -> Map, home.png -> Home,
 * dashboard.png -> Browse). The stall is in the emulated client networking (INFERRED: a lost socket read event in
 * Darling under the burst); on a device the request completes. So a tab bar item keeps its current image when the app
 * sets it to nil while it has one (setImage:, setSelectedImage:, also on UITab); each kept image is logged as
 * "frostline-tab-guard". File /Users/runner/tmp/frostline-tab-guard-off opts out.
 * STOPGAP (lab 2 glass phase N, audit rank 2/6 row 0014/P86): it ignores an app's own setImage:nil, which is legitimate in other apps.
 * MEASURED phase N RN app run N1: 25 sets seen, 0 kept. Removal plan: fix the lost socket read under the request burst
 * (Darling networking), then delete this guard; until then it only acts when the app clears an image it already has. */
static IMP gh_tab_orig[4]; static int gh_tab_kept, gh_tab_seen, gh_tab_off = -1;
static BOOL gh_tab_guard_on(void) {
    if (gh_tab_off < 0) gh_tab_off = gh_tmpflag("/Users/runner/tmp/frostline-tab-guard-off");
    return !gh_tab_off;
}
static void gh_tab_set(id self, SEL cmd, id img, int k, SEL getter) {
    id cur = nil;
    @try { cur = [self respondsToSelector:getter] ? ((id (*)(id, SEL))objc_msgSend)(self, getter) : nil; } @catch (NSException *x) { (void)x; }
    NSString *title = nil; @try { title = [self valueForKey:@"title"]; } @catch (NSException *x) { (void)x; }
    if (gh_tab_seen++ < 40)
        fprintf(stderr, "frostline-tab-guard set %s.%s title=%s new=%s cur=%s\n", class_getName(object_getClass(self)), sel_getName(cmd),
                title.UTF8String ?: "-", img ? [NSStringFromCGSize([(UIImage *)img size]) UTF8String] : "nil", cur ? "image" : "nil");
    if (!img && cur && gh_tab_guard_on()) {
        if (gh_tab_kept++ < 200) fprintf(stderr, "frostline-tab-guard kept %s for title=%s (app set nil)\n", sel_getName(cmd), title.UTF8String ?: "-");
        return;
    }
    ((void (*)(id, SEL, id))gh_tab_orig[k])(self, cmd, img);
}
static void gh_tab_set0(id self, SEL cmd, id img) { gh_tab_set(self, cmd, img, 0, @selector(image)); }
static void gh_tab_set1(id self, SEL cmd, id img) { gh_tab_set(self, cmd, img, 1, @selector(selectedImage)); }
static void gh_tab_set2(id self, SEL cmd, id img) { gh_tab_set(self, cmd, img, 2, @selector(image)); }
static void gh_tab_hook(Class c, SEL sel, IMP repl, int k) {
    Method m = c ? class_getInstanceMethod(c, sel) : NULL;
    if (!m) return;
    IMP orig = method_getImplementation(m);
    /* own method on this class: replace; inherited (UIBarItem): add an override on this class only */
    if (class_addMethod(c, sel, repl, method_getTypeEncoding(m))) gh_tab_orig[k] = orig;
    else gh_tab_orig[k] = method_setImplementation(m, repl);
}
static void gh_tab_guard_install(void) {
    gh_tab_hook([UITabBarItem class], @selector(setImage:), (IMP)gh_tab_set0, 0);
    gh_tab_hook([UITabBarItem class], @selector(setSelectedImage:), (IMP)gh_tab_set1, 1);
    gh_tab_hook(NSClassFromString(@"UITab"), @selector(setImage:), (IMP)gh_tab_set2, 2);
    fprintf(stderr, "frostline-tab-guard installed tabbaritem=%d/%d uitab=%d\n", gh_tab_orig[0] != NULL, gh_tab_orig[1] != NULL, gh_tab_orig[2] != NULL);
}

/* ---- lab 2 glass phase N: gesture recognizer trace (diagnostic, generic, off unless the file
 * /Users/runner/tmp/frostline-gesture-trace exists; checked at most every 500 ms). Every -[UIGestureRecognizer setState:] logs the
 * recognizer class, taps/touches required, touches now, the new state, its view's class and CLOCK_MONOTONIC ms, so the
 * touch-phase / tap-count timeline of an injected gesture can be read against the device's ("frostline-gesture"). */
static IMP gh_gr_orig; static int gh_gr_on; static double gh_gr_checked; static int gh_gr_lines;
static double gh_now_ms(void) { struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts); return ts.tv_sec * 1e3 + ts.tv_nsec / 1e6; }
/* lab 2 glass phase P (same gate): the first time a view's recognizer changes state (again after 3 s), list every recognizer attached
 * to that view (enabled, taps, touches, delegate) and, for views that expose the property, the view's own doubleTap / quickZoom /
 * singleTapGestureRecognizer / zoomEnabled (MLNMapView and subclasses; read through respondsToSelector, nothing app-specific). A
 * recognizer that is disabled or detached never changes state, so the setState trace alone cannot show it ("frostline-gesture view"). */
static void *gh_gr_views[16]; static double gh_gr_view_t[16];
static void gh_gr_dump_view(UIView *v, double now) {
    int slot = -1;
    for (int i = 0; i < 16; i++) if (gh_gr_views[i] == (__bridge void *)v) { slot = i; break; }
    if (slot >= 0 && now - gh_gr_view_t[slot] < 3000) return;
    if (slot < 0) { for (int i = 0; i < 16; i++) if (!gh_gr_views[i]) { slot = i; break; } if (slot < 0) return; gh_gr_views[slot] = (__bridge void *)v; }
    gh_gr_view_t[slot] = now;
    for (UIGestureRecognizer *g in v.gestureRecognizers) {
        long taps = -1, touches = -1;
        if ([g respondsToSelector:@selector(numberOfTapsRequired)]) taps = (long)((NSUInteger (*)(id, SEL))objc_msgSend)(g, @selector(numberOfTapsRequired));
        if ([g respondsToSelector:@selector(numberOfTouchesRequired)]) touches = (long)((NSUInteger (*)(id, SEL))objc_msgSend)(g, @selector(numberOfTouchesRequired));
        fprintf(stderr, "frostline-gesture view %s %p rec %s %p enabled=%d taps=%ld touchesReq=%ld delegate=%s cancelsTouches=%d delaysEnded=%d\n",
                class_getName(object_getClass(v)), (__bridge void *)v, class_getName(object_getClass(g)), (__bridge void *)g, g.enabled, taps, touches,
                g.delegate ? class_getName(object_getClass(g.delegate)) : "-", g.cancelsTouchesInView, g.delaysTouchesEnded);
    }
    const char *props[] = {"doubleTap", "quickZoom", "singleTapGestureRecognizer", "twoFingerTap", "pinch"};
    for (int k = 0; k < 5; k++) {
        SEL sel = sel_registerName(props[k]);
        if (![v respondsToSelector:sel]) continue;
        UIGestureRecognizer *g = ((id (*)(id, SEL))objc_msgSend)(v, sel);
        fprintf(stderr, "frostline-gesture view %s %p prop %s=%p enabled=%d attached=%d\n", class_getName(object_getClass(v)), (__bridge void *)v, props[k],
                (__bridge void *)g, g ? g.enabled : -1, g ? (g.view == v) : -1);
    }
    if ([v respondsToSelector:sel_registerName("isZoomEnabled")])
        fprintf(stderr, "frostline-gesture view %s %p zoomEnabled=%d\n", class_getName(object_getClass(v)), (__bridge void *)v,
                ((BOOL (*)(id, SEL))objc_msgSend)(v, sel_registerName("isZoomEnabled")));
}
/* the trace switch file, looked at most every 500 ms: in the guest an access() is a guarded path walk (about 12 syscalls), and
 * parity-fix 12-16 (MEASURED, lab 4, Bluesky's date sheet) saw 578 unthrottled looks from setEnabled: in one 1.75 s main-thread stall */
static int gh_gr_trace_on(double now) {
    if (now - gh_gr_checked > 500) { gh_gr_checked = now; gh_gr_on = gh_tmpflag("/Users/runner/tmp/frostline-gesture-trace"); }
    return gh_gr_on;
}
static void gh_gr_set_state(UIGestureRecognizer *self, SEL cmd, UIGestureRecognizerState st) {
    double now = gh_now_ms();
    gh_gr_trace_on(now);
    if (gh_gr_on && gh_gr_lines < 4000) {
        gh_gr_lines++;
        long taps = -1, touches = -1;
        @try { if ([self respondsToSelector:@selector(numberOfTapsRequired)]) taps = (long)((NSUInteger (*)(id, SEL))objc_msgSend)(self, @selector(numberOfTapsRequired));
               if ([self respondsToSelector:@selector(numberOfTouchesRequired)]) touches = (long)((NSUInteger (*)(id, SEL))objc_msgSend)(self, @selector(numberOfTouchesRequired)); }
        @catch (NSException *x) { (void)x; }
        fprintf(stderr, "frostline-gesture t=%.1f %s %p taps=%ld touchesReq=%ld touches=%lu state=%ld->%ld enabled=%d view=%s\n", now,
                class_getName(object_getClass(self)), (__bridge void *)self, taps, touches, (unsigned long)self.numberOfTouches, (long)self.state, (long)st,
                self.enabled, self.view ? class_getName(object_getClass(self.view)) : "-");
    }
    if (gh_gr_on && self.view) gh_gr_dump_view(self.view, now);
    ((void (*)(id, SEL, UIGestureRecognizerState))gh_gr_orig)(self, cmd, st);
}
/* lab 2 glass phase P (same gate): who disables a tap recognizer? Logs the caller stack (first 10 frames) of every
 * -[UIGestureRecognizer setEnabled:NO] on a recognizer requiring 2 taps or a long press requiring 1 tap (zoom gestures). */
static IMP gh_ge_orig;
static void gh_gr_set_enabled(UIGestureRecognizer *self, SEL cmd, BOOL en) {
    if (!en && gh_gr_trace_on(gh_now_ms()) && [self respondsToSelector:@selector(numberOfTapsRequired)]) {
        long taps = (long)((NSUInteger (*)(id, SEL))objc_msgSend)(self, @selector(numberOfTapsRequired));
        BOOL lp = [self isKindOfClass:[UILongPressGestureRecognizer class]];
        if ((!lp && taps == 2) || (lp && taps == 1)) {
            NSArray *st = [NSThread callStackSymbols];
            fprintf(stderr, "frostline-gesture disable %s %p taps=%ld view=%s\n", class_getName(object_getClass(self)), (__bridge void *)self, taps,
                    self.view ? class_getName(object_getClass(self.view)) : "-");
            for (NSUInteger i = 1; i < st.count && i < 11; i++) fprintf(stderr, "frostline-gesture disable   %s\n", [st[i] UTF8String]);
        }
    }
    ((void (*)(id, SEL, BOOL))gh_ge_orig)(self, cmd, en);
}
static void gh_gr_install(void) {
    Method m = class_getInstanceMethod([UIGestureRecognizer class], @selector(setState:));
    if (m) gh_gr_orig = method_setImplementation(m, (IMP)gh_gr_set_state);
    Method me = class_getInstanceMethod([UIGestureRecognizer class], @selector(setEnabled:));
    if (me) gh_ge_orig = method_setImplementation(me, (IMP)gh_gr_set_enabled);
    fprintf(stderr, "frostline-gesture trace hook %s (file /Users/runner/tmp/frostline-gesture-trace enables it)\n", m ? "installed" : "missing");
}

static void gh_img_diag_now(void);
/* lab 2 C43 (multi-layer composition): every visible window the process shows, not only the key window. DisplayHost now
 * composes all of a scene's window contexts (C42) and the hosted keyboard window, and its glass replay draws only groups
 * that have a hint: glass in another window (the keyboard's panel, an alert or overlay window, a second app window) was
 * left as an untouched backdrop copy, i.e. see-through. Windows: the app's UIWindowScenes plus UIKit's internal windows
 * (+[UIWindow allWindowsIncludingInternalWindows:onlyVisibleWindows:], which includes the keyboard scene's), visible,
 * untransformed and at the screen origin (the provider composes every context at identity), ordered by window level. */
static NSArray<UIWindow *> *gh_windows(void) {
    NSMutableArray<UIWindow *> *out = [NSMutableArray array];
    NSMutableSet *seen = [NSMutableSet set];
    void (^add)(UIWindow *) = ^(UIWindow *w) {
        if (![w isKindOfClass:[UIWindow class]] || w.hidden || w.alpha <= 0.01 || !w.layer) return;
        NSValue *k = [NSValue valueWithNonretainedObject:w];
        if ([seen containsObject:k]) return;
        if (!CGPointEqualToPoint(w.frame.origin, CGPointZero) || !CGAffineTransformIsIdentity(w.transform)) return;
        [seen addObject:k]; [out addObject:w];
    };
    for (UIScene *scene in UIApplication.sharedApplication.connectedScenes) {
        if (![scene isKindOfClass:[UIWindowScene class]]) continue;
        for (UIWindow *w in ((UIWindowScene *)scene).windows) add(w);
    }
    SEL all = NSSelectorFromString(@"allWindowsIncludingInternalWindows:onlyVisibleWindows:");
    if ([UIWindow respondsToSelector:all] && !gh_tmpflag("/Users/runner/tmp/frostline-glass-keywindow-only")) {
        NSArray *ws = ((NSArray *(*)(id, SEL, BOOL, BOOL))objc_msgSend)([UIWindow class], all, YES, YES);
        if ([ws isKindOfClass:[NSArray class]]) for (UIWindow *w in ws) add(w);
    } else if (gh_tmpflag("/Users/runner/tmp/frostline-glass-keywindow-only")) {
        UIWindow *key = nil; for (UIWindow *w in out) if (!key || w.isKeyWindow) key = w;
        [out removeAllObjects]; if (key) [out addObject:key];
    }
    [out sortWithOptions:NSSortStable usingComparator:^NSComparisonResult(UIWindow *a, UIWindow *b) {
        return a.windowLevel < b.windowLevel ? NSOrderedAscending : a.windowLevel > b.windowLevel ? NSOrderedDescending : NSOrderedSame; }];
    return out;
}
/* lab 2 C43: an element's window layer (its top-most ancestor), the coordinate root for its hint */
static CALayer *gh_root_of(CALayer *l) {
    CALayer *t = l; int hops = 0;
    while (t.superlayer && hops++ < 200) t = t.superlayer;
    return t;
}
#ifdef FROSTLINE_GLASS_HINT_HOSTED
static char gh_vs_token[80];   /* t65 (review F11): see frostline_glass_hint_install */
#endif
/* t65 (review F4): the hint file is written to a fresh, unpredictable name created with O_CREAT|O_EXCL|O_NOFOLLOW (an app can
 * plant no symlink or file there in advance), then renamed over the published name (rename replaces a planted symlink itself,
 * never its target). Before, the fixed .tmp name was opened following symlinks: from a view service, that let the app point
 * the service's write at any file the service can write. */
static BOOL gh_write_file(const char *dir, const char *dst, NSData *bytes) {
    char tmp[256]; int fd = -1;
    for (int tries = 0; tries < 4 && fd < 0; tries++) {
        snprintf(tmp, sizeof(tmp), "%s/.frostline-glass-hints-%d-%08x%08x.tmp", dir, (int)getpid(), arc4random(), arc4random());
        fd = open(tmp, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0644);
        if (fd < 0 && errno != EEXIST) return NO;
    }
    if (fd < 0) return NO;
    const char *p = bytes.bytes; size_t left = bytes.length; BOOL ok = YES;
    while (left) { ssize_t w = write(fd, p, left); if (w < 0) { if (errno == EINTR) continue; ok = NO; break; } p += w; left -= (size_t)w; }
    close(fd);
    if (ok && rename(tmp, dst) == 0) return YES;
    unlink(tmp);
    return NO;
}
static unsigned gh_hot_until;   /* lab 2 glass phase M: rescan every tick until this tick */
#ifdef FROSTLINE_GLASS_HINT_HOSTED
static void gh_hosted_clear(void) {   /* lab 2 C174: the service's window went away (picker dismissed): drop its hints once */
    if (!gh_last.length) return;
    gh_last = @"";
    char p[128]; snprintf(p, sizeof(p), "/Users/runner/tmp/frostline-glass-hints-vs-%d.txt", (int)getpid());
    unlink(p);
}
#endif
static void gh_grad_diag_now(void);
/* One hint pass. force: rescan the tree now. dry: only report whether the hints differ from the file's (write nothing).
 * diag: also look at the on-demand trigger files. Returns YES when the hints differ from the last written ones. */
static BOOL gh_tick_work(BOOL force, BOOL dry, BOOL diag) {
#ifndef FROSTLINE_GLASS_HINT_HOSTED   /* t65 (review F3): the on-demand diagnostics never run in a view service */
    if (diag && access("/Users/runner/tmp/frostline-image-diag-now", F_OK) == 0) { unlink("/Users/runner/tmp/frostline-image-diag-now"); gh_img_diag_now(); }
    if (diag && access("/Users/runner/tmp/frostline-grad-diag-now", F_OK) == 0) { unlink("/Users/runner/tmp/frostline-grad-diag-now"); gh_grad_diag_now(); }
#endif
    @try {
        UIWindow *key = nil;
        for (UIScene *scene in UIApplication.sharedApplication.connectedScenes) {
            if (![scene isKindOfClass:[UIWindowScene class]]) continue;
            for (UIWindow *w in ((UIWindowScene *)scene).windows) if (!w.hidden && (!key || w.isKeyWindow)) key = w;
        }
        NSArray<UIWindow *> *wins = gh_windows();   /* lab 2 C43 */
        gh_note_windows(wins);
        /* lab 2 C174 (MEASURED t64 kpg3): a view service (the document picker's DocumentManager service) has no connected scene; its
         * one window is full screen at 0,0 (window points = screen points) and key. Without this the service's glass was never
         * lifted, its tab glyphs kept the backdrop-aware vibrancy the lens erases, and no hint reached DisplayHost: the picker's tab
         * bar (Recents / Shared / Browse) was not drawn. */
        if (!key) for (UIWindow *w in wins) if (!key || w.isKeyWindow) key = w;
#ifdef FROSTLINE_GLASS_HINT_HOSTED
        /* lab 2 C174: a dismissed service's shapes must not match the app's glass. lab 3 v174 (review of #1099, H2): losing the
         * last window while a hint is published is a change, also to a rest check (dry), so the next active pass unlinks it. */
        if (!key) { if (!gh_last.length) return NO; if (!dry) gh_hosted_clear(); return YES; }
#endif
        if (!key) return NO;
        CALayer *root = key.layer;
        gh_scene = root.bounds.size;   /* no scene (a view service): orientation 0, no turn */
        gh_scene_turn = gh_turn = gh_panel_turn((long)key.windowScene.interfaceOrientation, gh_scene.width, gh_scene.height);
        /* lab 2 glass phase M (MEASURED, GlassEffectContainer morph): SwiftUI replaces the group's backdrop at the transition's start
         * (scale 0.25); found only by the 1 s rescan, it stayed unlifted and DisplayHost skipped its glass for up to 1.6 s. While the
         * hints are changing (an animation in flight, gh_hot_until) the tree is rescanned every tick (100 ms); idle stays 1 s. */
        BOOL hot = gh_ticks < gh_hot_until;
        if (!gh_backdrops || gh_ticks++ % 10 == 0 || hot || force) {
            gh_backdrops = [NSPointerArray weakObjectsPointerArray];
            gh_vblurs = [NSPointerArray weakObjectsPointerArray];
            int budget = 30000;
            for (UIWindow *w in wins) gh_scan(w.layer, 0, &budget);   /* lab 2 C43: every visible window */
            gh_glassviews = [NSPointerArray weakObjectsPointerArray];
            gh_platters = [NSPointerArray weakObjectsPointerArray];
            gh_lenses = [NSPointerArray weakObjectsPointerArray];
            gh_tabbars = [NSPointerArray weakObjectsPointerArray];
            int vbudget = 30000;
            for (UIWindow *w in wins) gh_walk(w, 0, &vbudget);   /* lab 2 C43 */
            gh_glyphs(root, gh_ticks / 10.0);
        }
        if (diag) gh_probe();
        NSMutableString *out = [NSMutableString string];
        /* lab 2 glass phase K: the key window's appearance (1 light, 2 dark) */
        [out appendFormat:@"A %ld\n", (long)key.traitCollection.userInterfaceStyle];
        int groups = 0;
        for (CALayer *b in gh_backdrops) {
            if (!b || !b.superlayer || b.hidden) continue;
            CALayer *root = gh_root_of(b);   /* lab 2 C43: the backdrop's own window */
            gh_use_root(root);
            CALayer *p = GH_PL(b) ?: b;
            CGRect r = [p convertRect:p.bounds toLayer:(GH_PL(root) ?: root)];
            CALayer *src = nil;
            for (CALayer *s in b.sublayers) if ([s.name isEqualToString:@"@0"]) src = s;
            NSMutableString *shapes = [NSMutableString string];
            int n = 0;
            gh_elements(src, root, b, shapes, &n, 0);
            double scale = 0;
            @try { scale = [[b valueForKey:@"scale"] doubleValue]; } @catch (NSException *x) { (void)x; }
            gh_lift_scale(b, scale);
            CGRect q = gh_panel(r);
            [out appendFormat:@"G %.2f %.2f %.2f %.2f %.3f %d %@\n%@%@", q.origin.x, q.origin.y, q.size.width, q.size.height, scale, n, gh_tint(b), shapes,
                [[[gh_material(b) stringByAppendingString:gh_swiftui_tint(b)] stringByAppendingString:gh_smoothness(src)] stringByAppendingString:gh_highlight(b)]];
            if (++groups >= 24) break;
        }
        for (UIView *v in gh_glassviews) {
            if (!v || !gh_visible(v) || groups >= 24) continue;
            CALayer *root = gh_root_of(v.layer);   /* lab 2 C43 */
            gh_use_root(root);
            CGRect r = gh_rect(v, root);
            if (r.size.width < 4 || r.size.height < 4) continue;
            id tint = nil;
            @try { tint = [((UIVisualEffectView *)v).effect valueForKey:@"tintColor"]; } @catch (NSException *x) { (void)x; }
            CGRect q = gh_panel(r);
            [out appendFormat:@"G %.2f %.2f %.2f %.2f 0.000 1 %d\nS %.2f %.2f %.2f %.2f %.2f", q.origin.x, q.origin.y, q.size.width,
                q.size.height, tint ? 1 : 0, q.origin.x, q.origin.y, q.size.width, q.size.height, gh_radius(v, r)];
            gh_corner_fmt(out, gh_view_corner(v, root, r));
            groups++;
        }
        {
            NSMutableString *ps = [NSMutableString string]; int pn = 0; CGRect u = CGRectNull;
            for (UIView *v in gh_platters) {
                if (!v || !gh_visible(v) || pn >= 4) continue;
                CALayer *root = gh_root_of(v.layer);   /* lab 2 C43 */
                gh_use_root(root);
                CGRect r = gh_rect(v, root);
                if (r.size.width < 4 || r.size.height < 4) continue;
                CGRect q = gh_panel(r);
                [ps appendFormat:@"S %.2f %.2f %.2f %.2f %.2f", q.origin.x, q.origin.y, q.size.width, q.size.height, gh_radius(v, r)];
                gh_corner_fmt(ps, gh_view_corner(v, root, r));
                u = CGRectUnion(u, q); pn++;
            }
            if (pn && groups < 24) {
                [out appendFormat:@"G %.2f %.2f %.2f %.2f 0.000 %d 0\n%@", u.origin.x, u.origin.y, u.size.width, u.size.height, pn, ps];
                groups++;
            }
        }
        for (UIView *v in gh_lenses) {
            if (!v || !gh_visible(v)) continue;
            CALayer *root = gh_root_of(v.layer);   /* lab 2 C43 */
            gh_use_root(root);
            CGRect r = gh_rect(v, root);
            if (r.size.width < 4 || r.size.height < 4) continue;
            CGRect q = gh_panel(r);
            [out appendFormat:@"L %.2f %.2f %.2f %.2f %.2f\n", q.origin.x, q.origin.y, q.size.width, q.size.height, gh_radius(v, r)];
        }
        for (CALayer *b in gh_vblurs) {
            if (!b || !b.superlayer || b.hidden) continue;
            CALayer *root = gh_root_of(b);   /* lab 2 C43 */
            gh_use_root(root);
            CALayer *p = GH_PL(b) ?: b;
            CGRect r = [p convertRect:p.bounds toLayer:(GH_PL(root) ?: root)];
            [out appendFormat:@"V %.2f %.2f %.2f %.2f %.3f\n", r.origin.x, r.origin.y, r.size.width, r.size.height, gh_vblur_radius(b)];
        }
        if ([out isEqualToString:gh_last ?: @""]) return NO;
        if (dry) return YES;
        gh_last = [out copy];
        gh_hot_until = gh_ticks + 20;   /* phase M: 2 s of 100 ms rescans after any hint change */
        /* phase C (MEASURED g37): the Darling prefix has no private/tmp, so the original path never existed; the app
         * TMPDIR (/Users/runner/tmp, recipe --tmpdir) does and DisplayHost (same prefix) reads it */
        static const char *dirs[] = {"/Users/runner/tmp", "/private/tmp"};
#ifdef FROSTLINE_GLASS_HINT_HOSTED
        if (!gh_vs_token[0]) return YES;   /* t65: no DisplayHost token, no service file */
        out = [NSMutableString stringWithFormat:@"W %s\n%@", gh_vs_token, out];
#endif
        NSData *bytes = [out dataUsingEncoding:NSUTF8StringEncoding];
        for (int i = 0; i < 2; i++) {
            char dst[256];
#ifdef FROSTLINE_GLASS_HINT_HOSTED
            /* lab 2 C174: a view service's hints go to their own file; DisplayHost (glass_ca.c) merges the live ones */
            snprintf(dst, sizeof(dst), "%s/frostline-glass-hints-vs-%d.txt", dirs[i], (int)getpid());
#else
            snprintf(dst, sizeof(dst), "%s/frostline-glass-hints.txt", dirs[i]);
#endif
            if (gh_write_file(dirs[i], dst, bytes)) break;
        }
        return YES;
    } @catch (NSException *x) { (void)x; }
    return NO;
}

/* ---- lab 3 v173/v174: the tick rests on a still screen ----
 * MEASURED:
 * the fixed 100 ms tick cost the app about 0.018 core (Preferences 0.021 -> 0.003 with the tick off), most of it the CA
 * transaction each presentation-layer read opens and the app then commits (main thread 81 -> 11 switches/s with model
 * reads only), and a bare 10 Hz main-queue timer alone still cost about 0.004 core. So:
 *  - active: the 100 ms tick as before (presentation layers, rescan every 1 s or every tick while hot);
 *  - after GH_IDLE_TICKS - 1 ticks with unchanged hints outside the hot window, the next tick runs the REST CHECK; if it finds
 *    nothing, the tick rests: the timer runs every GH_REST_NS and every rest tick runs the same check and writes nothing;
 *  - the rest check (gh_rest_check) is a full rescan that writes nothing (no hint file, no layer repair) and reports any of:
 *     1. the hints differ from the written ones. MODEL layers only (no CA transaction, so no commit and no run loop pass after
 *        it), except every GH_REST_REFRESH-th rest tick (5 s), which reads presentation layers (review of #1099, H1: a
 *        bounded refresh for any change the other tests cannot see) when an animation of any state is attached where the
 *        hints are read (re-check: with none, presentation equals model and the refresh opens no transaction);
 *     2. a layer repair is due (gh_lift_scale, gh_drop_vibrant, gh_hidden_cf). Review M4: a dry pass never writes a layer
 *        (a write is a CA transaction, its commit wakes the run loop); the active tick that follows makes the repair;
 *     3. an animation is attached to a layer the hints are read from (gh_animating: every glass group's subtree and its
 *        ancestors up to the window, the masks of all of them, and the sources of their match animations) and has not ended
 *        in that layer's local time (re-check: CA timing is per layer; anim_live.h). Review H1: a delayed or
 *        repeating animation can leave every model value unchanged while the render server moves or fades the glass; while
 *        one is attached the tick stays active and samples presentation layers, as before v173;
 *    any of them makes the tick active and it writes presentation-layer hints at once;
 *  - any main run loop pass that is not a rest tick's own (a touch, a timer, a network callback, a scene or trait change,
 *    a CA animation's start) makes the tick active at once: its next run is 100 ms later. This only shortens the reaction
 *    (review M3: a pass can be shared with the rest tick, or run in a mode the observer misses); the rest check above is the
 *    guarantee, at most GH_REST_NS later.
 * The on-demand trigger files (probe, image and gradient diagnostics) are looked at on every rescan tick and every rest tick
 * (at least once a second) instead of every tick. FROSTLINE_GLASS_HINT_QUIET=0 (app env, or the FROSTLINE_CHILD_ENV_ form; the
 * runner forwards it) keeps the fixed 100 ms tick and its per-tick trigger checks. */
#define GH_FAST_NS (NSEC_PER_SEC / 10)
#define GH_REST_NS NSEC_PER_SEC
#define GH_IDLE_TICKS 2
#define GH_REST_REFRESH 5
static dispatch_source_t gh_timer;
static int gh_quiet = 1, gh_resting;
static unsigned gh_idle;
static unsigned long gh_passes, gh_rest_pass;   /* main run loop passes (before waiting); the rest tick's own */
static unsigned long gh_rests, gh_wakes_up;
/* #1224 merge with the rest guard: in a frame-step take the timer runs on the take grid (gh_timer_fired); the rest guard neither
 * rests nor re-arms it there, so every grid tick runs and its phase holds. The take's end re-arms the live tick (gh_set_fast). */
static int gh_on_grid;
static void gh_set_fast(uint64_t first_ns) {
    gh_resting = 0; gh_idle = 0;
    if (gh_on_grid) return;
    dispatch_source_set_timer(gh_timer, dispatch_time(DISPATCH_TIME_NOW, (int64_t)first_ns), GH_FAST_NS, NSEC_PER_SEC / 50);
}
static void gh_set_rest(void) {   /* called from a tick: the pass that ends after it is the tick's own */
    if (gh_on_grid) { gh_idle = 0; return; }   /* no rest in a take */
    gh_resting = 1; gh_idle = 0; gh_rests++; gh_rest_pass = gh_passes + 1;
    dispatch_source_set_timer(gh_timer, dispatch_time(DISPATCH_TIME_NOW, (int64_t)GH_REST_NS), GH_REST_NS, GH_REST_NS / 10);
}
/* main run loop, before it sleeps: one pass done. A pass that did not run a rest tick wakes the tick. */
static void gh_pass(CFRunLoopObserverRef o, CFRunLoopActivity act, void *info) {
    (void)o; (void)act; (void)info;
    gh_passes++;
    if (gh_resting && gh_rest_pass != gh_passes) { gh_wakes_up++; gh_set_fast(GH_FAST_NS); }
}

/* Review H1: is an animation that has not ended attached to a layer the hints are read from? Match animations (the SDF elements'
 * "match-bounds", CAMatch*) follow their source layer, so the source and its ancestors are looked at instead. An animation with no
 * begin time yet (added, not committed) counts; a finished one that only holds its last value (removedOnCompletion NO) does not:
 * it no longer moves, and a held value that differs from the model is caught by the rest check's hint comparison.
 * Re-check of #1099: (1) an animation's beginTime is in its layer's LOCAL time, so the test runs at that layer's local now
 * (convertTime:fromLayer:nil, through every ancestor's and its own beginTime/speed/timeOffset), with the animation's own speed
 * and timeOffset (anim_live.h); (2) mask layers count: the corner reader samples ancestors' masks (gh_group_corner), so a mask's
 * subtree is walked wherever its layer's is. `any` (the 5 s refresh): any attached animation at all, ended, held or paused, i.e.
 * whether a presentation value can differ from the model one. */
static unsigned gh_anim_logs;
static BOOL gh_anim_tree(CALayer *l, int *budget, int depth, NSHashTable *seen, BOOL any);
static BOOL gh_anim_on(CALayer *l, int *budget, int depth, BOOL any, NSHashTable *seen) {
    if (!l || --*budget < 0) return NO;
    NSArray<NSString *> *keys = l.animationKeys;
    if (!keys.count) return NO;
    CFTimeInterval local = [l convertTime:CACurrentMediaTime() fromLayer:nil];
    for (NSString *k in keys) {
        CAAnimation *a = [l animationForKey:k];
        if (!a) continue;
        if ([k hasPrefix:@"match-"] || [NSStringFromClass([a class]) hasPrefix:@"CAMatch"]) {
            id src = nil; @try { src = [a valueForKey:@"sourceLayer"]; } @catch (NSException *x) { (void)x; }
            if ([src isKindOfClass:[CALayer class]] && depth < 2)
                for (CALayer *u = src; u; u = u.superlayer)
                    if (gh_anim_on(u, budget, depth + 1, any, seen) || (u.mask && gh_anim_tree(u.mask, budget, 6, seen, any))) return YES;
            continue;
        }
        if (any) return YES;
        gh_anim_timing t = {a.beginTime, a.duration > 0 ? a.duration : 1.0, a.repeatCount, a.repeatDuration, a.speed, a.timeOffset,
                            a.autoreverses};
        if (!gh_anim_live(&t, local, 0.25)) continue;
        if (gh_anim_logs++ < 12)
            fprintf(stderr, "frostline-glass-hint animation keeps the tick active: key=%s class=%s layer=%s begin=%.3f local=%.3f dur=%.3f repeat=%.1f speed=%.2f\n",
                    k.UTF8String, object_getClassName(a), object_getClassName(l), a.beginTime, local, a.duration, a.repeatCount, a.speed);
        return YES;
    }
    return NO;
}
static BOOL gh_anim_tree(CALayer *l, int *budget, int depth, NSHashTable *seen, BOOL any) {
    if (!l || depth > 8 || *budget < 0 || [seen containsObject:l]) return NO;
    [seen addObject:l];
    if (gh_anim_on(l, budget, 0, any, seen)) return YES;
    if (l.mask && gh_anim_tree(l.mask, budget, depth + 1, seen, any)) return YES;
    for (CALayer *s in l.sublayers) if (gh_anim_tree(s, budget, depth + 1, seen, any)) return YES;
    return NO;
}
static BOOL gh_anim_chain(CALayer *top, int *budget, NSHashTable *seen, BOOL any) {   /* top's subtree, then its ancestors */
    if (!top) return NO;
    if (gh_anim_tree(top, budget, 0, seen, any)) return YES;
    for (CALayer *u = top.superlayer; u && *budget >= 0; u = u.superlayer) {
        if ([seen containsObject:u]) break;   /* the rest of the chain was looked at from another group */
        [seen addObject:u];
        if (gh_anim_on(u, budget, 0, any, seen)) return YES;
        if (u.mask && gh_anim_tree(u.mask, budget, 6, seen, any)) return YES;
    }
    return NO;
}
static BOOL gh_animating(BOOL any) {
    int budget = 2000;
    NSHashTable *seen = [NSHashTable hashTableWithOptions:NSPointerFunctionsObjectPointerPersonality | NSPointerFunctionsWeakMemory];
    for (CALayer *b in gh_backdrops) {   /* a glass group: the backdrop's group layer (tint, SDF and element layers are under it) */
        if (!b) continue;
        CALayer *g = b.superlayer.superlayer ?: b.superlayer ?: b;
        if (gh_anim_chain(g, &budget, seen, any)) return YES;
    }
    for (CALayer *b in gh_vblurs) if (b && gh_anim_chain(b, &budget, seen, any)) return YES;
    NSPointerArray *views[] = {gh_glassviews, gh_platters, gh_lenses};
    for (int i = 0; i < 3; i++) for (UIView *v in views[i]) if (v && gh_anim_chain(v.layer, &budget, seen, any)) return YES;
    if (budget < 0) { static unsigned over; if (over++ < 4) fprintf(stderr, "frostline-glass-hint animation check over budget: kept active\n"); return YES; }
    return NO;
}
enum { GH_REST_OK = 0, GH_REST_DIFF, GH_REST_REPAIR, GH_REST_ANIM };
static unsigned gh_n_active, gh_n_changed, gh_n_hot, gh_n_why[4], gh_n_refresh_diff, gh_n_refresh_read, gh_n_refresh_skip;
/* The rest check: what (if anything) keeps the tick active. Writes nothing.
 * Re-check of #1099: the 5 s refresh reads presentation layers only when an animation (of any state) is attached where the hints
 * are read: with none, every presentation value IS the model value, so the model pass already compared it, and the refresh opens
 * no CA transaction (a presentation read opens one and the app commits it: v173). With one (held, paused, or a match source's),
 * the presentation pass runs and its commit is the bounded cost (one per 5 s). */
static int gh_rest_check(BOOL refresh) {
    gh_model_only = 1; gh_no_writes = 1; gh_repair_wanted = 0;
    BOOL changed = gh_tick_work(YES, YES, YES);
    BOOL presented = NO;
    if (!changed && !gh_repair_wanted && refresh) {
        if (gh_animating(YES)) { gh_model_only = 0; presented = YES; gh_n_refresh_read++; changed = gh_tick_work(YES, YES, YES); }
        else gh_n_refresh_skip++;
    }
    gh_model_only = 0; gh_no_writes = 0;
    int why = changed ? GH_REST_DIFF : gh_repair_wanted ? GH_REST_REPAIR : gh_animating(NO) ? GH_REST_ANIM : GH_REST_OK;
    gh_n_why[why]++;
    if (why == GH_REST_DIFF && presented) gh_n_refresh_diff++;
    return why;
}
static void gh_tick_log(const char *state, unsigned rest_ticks) {
    static unsigned lines;
    if (lines++ < 24) fprintf(stderr, "frostline-glass-hint ticks %s rest=%u active=%u changed=%u hot=%u rests=%lu woken=%lu checks ok=%u diff=%u repair=%u anim=%u refresh_diff=%u refresh_read=%u refresh_skip=%u\n",
                              state, rest_ticks, gh_n_active, gh_n_changed, gh_n_hot, gh_rests, gh_wakes_up, gh_n_why[0], gh_n_why[1], gh_n_why[2],
                              gh_n_why[3], gh_n_refresh_diff, gh_n_refresh_read, gh_n_refresh_skip);
}
static void gh_tick(void) {
    static int observing;
    static unsigned rest_ticks;
    if (gh_quiet && !observing) {   /* first tick, on the main thread: count its run loop passes (common modes) */
        CFRunLoopObserverRef ob = CFRunLoopObserverCreate(NULL, kCFRunLoopBeforeWaiting, true, LONG_MAX, gh_pass, NULL);
        if (ob) { CFRunLoopAddObserver(CFRunLoopGetMain(), ob, kCFRunLoopCommonModes); observing = 1; } else gh_quiet = 0;
    }
    if (!gh_quiet) { gh_tick_work(NO, NO, YES); return; }
    if (gh_resting) {
        gh_rest_pass = gh_passes + 1;   /* this pass is the rest tick's own */
        int why = gh_rest_check(++rest_ticks % GH_REST_REFRESH == 0);
        if (why) { gh_set_fast(GH_FAST_NS); gh_tick_work(YES, NO, NO); }
        if (rest_ticks % 60 == 0) gh_tick_log("resting", rest_ticks);
        return;
    }
    gh_n_active++;
    if (gh_n_active % 600 == 0 || (gh_rests && gh_rests <= 3 && gh_n_active % 20 == 0)) gh_tick_log("active", rest_ticks);
    if (gh_idle + 1 >= GH_IDLE_TICKS && gh_ticks >= gh_hot_until) {
        /* the check before resting: model reads open no CA transaction, so no commit and no run loop pass follows it (a
         * presentation tick's commit is followed by such passes, which would wake the rest) */
        if (gh_rest_check(NO) == GH_REST_OK) { gh_set_rest(); return; }
        gh_idle = 0;   /* still moving: presentation hints, and the tick stays active */
        gh_tick_work(NO, NO, NO);
        return;
    }
    BOOL changed = gh_tick_work(NO, NO, gh_ticks % 10 == 0);
    if (changed) gh_n_changed++;
    if (changed || gh_ticks < gh_hot_until) { if (!changed) gh_n_hot++; gh_idle = 0; return; }
    gh_idle++;
}

/* ---- lab 2 phase J (runtime): catalog system colour fallback ----
 * MEASURED (l2j-m13): every UIDynamicCatalogSystemColor (labelColor, secondaryLabelColor, tertiaryLabelColor, systemBlueColor
 * and so tintColor) resolves to clear (0,0,0,0) in this runtime, in light and dark; the code-backed UIDynamicSystemColors
 * (systemBackground, separator, link, systemFill, systemGray5) resolve normally. Cause (MEASURED against the genuine 23F77
 * manifest): the composed runtime has no CoreUI.framework/DesignLibrary-iOS.bundle/*Repositories/*.car (nor any other .car
 * of the runtime), which hold these named colours. Visible effect: UIKit text and glyphs in system colours are invisible,
 * e.g. the UIMenu item labels ("General Admission", "VIP", header "Ticket types"; the Mac iPhone 17 sim shows them).
 * Fallback: -[UIDynamicCatalogSystemColor _resolvedColorWithTraitCollection:] keeps CoreUI's answer unless it is fully
 * transparent; then the colour comes from the table below by the colour's CoreUI name and the light/dark style. The values
 * are Apple's published iOS 26 system colours (HIG; INFERRED, not read from the genuine catalog); the genuine fix is to provision
 * the DesignLibrary-iOS.bundle repositories through --runtime-additions. Every name served or missed is logged once
 * ("frostline-color fallback"). Opt-out file /Users/runner/tmp/frostline-color-fallback-off. */
typedef struct { const char *name; float l[4], d[4]; } gh_syscolor;
static const gh_syscolor gh_syscolors[] = {   /* name normalised: lower case, no "system" prefix, no "color" suffix; sRGB 0-255, alpha 0-1 */
    {"label", {0, 0, 0, 1}, {255, 255, 255, 1}},
    {"secondarylabel", {60, 60, 67, 0.6f}, {235, 235, 245, 0.6f}},
    {"tertiarylabel", {60, 60, 67, 0.3f}, {235, 235, 245, 0.3f}},
    {"quaternarylabel", {60, 60, 67, 0.18f}, {235, 235, 245, 0.16f}},
    {"placeholdertext", {60, 60, 67, 0.3f}, {235, 235, 245, 0.3f}},
    {"red", {255, 56, 60, 1}, {255, 66, 69, 1}},
    {"orange", {255, 141, 40, 1}, {255, 146, 48, 1}},
    {"yellow", {255, 204, 0, 1}, {255, 214, 0, 1}},
    {"green", {52, 199, 89, 1}, {48, 209, 88, 1}},
    {"mint", {0, 200, 179, 1}, {0, 218, 195, 1}},
    {"teal", {0, 195, 208, 1}, {0, 210, 224, 1}},
    {"cyan", {0, 192, 232, 1}, {60, 211, 254, 1}},
    {"blue", {0, 136, 255, 1}, {0, 145, 255, 1}},
    {"indigo", {97, 85, 245, 1}, {109, 124, 255, 1}},
    {"purple", {203, 48, 224, 1}, {219, 52, 242, 1}},
    {"pink", {255, 45, 85, 1}, {255, 55, 95, 1}},
    {"brown", {172, 127, 94, 1}, {183, 138, 102, 1}},
};
static id (*gh_catres_orig)(id, SEL, id);
static NSMutableDictionary *gh_catcache; static NSMutableSet *gh_catlogged;
static NSString *gh_catnorm(NSString *n) {
    NSString *k = n.lowercaseString;
    if ([k hasSuffix:@"color"]) k = [k substringToIndex:k.length - 5];
    if ([k hasPrefix:@"system"] && k.length > 6) k = [k substringFromIndex:6];
    return k;
}
static id gh_catres(id self, SEL cmd, id tc) {
    UIColor *r = gh_catres_orig(self, cmd, tc);
    CGColorRef cg = r ? r.CGColor : NULL;
    if (cg && CGColorGetAlpha(cg) > 0) return r;
    static ptrdiff_t ivoff = -1; static dispatch_once_t once; static int off = -1;
    dispatch_once(&once, ^{ Ivar iv = class_getInstanceVariable(NSClassFromString(@"UIDynamicCatalogSystemColor"), "_cuiColorName");
                            if (iv) ivoff = ivar_getOffset(iv);
                            off = gh_tmpflag("/Users/runner/tmp/frostline-color-fallback-off"); gh_catcache = [NSMutableDictionary dictionary]; gh_catlogged = [NSMutableSet set]; });
    if (off || ivoff < 0) return r;
    /* MEASURED (l2j-m14): _cuiColorName is a small integer id (7 = labelColor's), not an object; the name is taken from
     * the colour's own description ("...; name = labelColor>") and cached by that id */
    long cid = *(long *)((char *)(__bridge void *)self + ivoff);
    BOOL dark = [tc isKindOfClass:[UITraitCollection class]] && ((UITraitCollection *)tc).userInterfaceStyle == UIUserInterfaceStyleDark;
    NSNumber *key = @(cid * 2 + (dark ? 1 : 0));
    UIColor *out = nil; BOOL first = NO, miss = NO; NSString *nm = nil;
    @synchronized (gh_catcache) {
        out = gh_catcache[key];
        if (!out && ![gh_catlogged containsObject:key]) {
            [gh_catlogged addObject:key];   /* first: a description that resolves the colour must not recurse here */
            NSString *d = [self description]; NSRange rg = [d rangeOfString:@"name = "];
            if (rg.location != NSNotFound) { nm = [d substringFromIndex:NSMaxRange(rg)]; nm = [nm stringByTrimmingCharactersInSet:[NSCharacterSet characterSetWithCharactersInString:@"> "]]; }
            NSString *k = nm ? gh_catnorm(nm) : @"";
            for (size_t i = 0; i < sizeof(gh_syscolors) / sizeof(*gh_syscolors); i++) {
                if (![k isEqualToString:@(gh_syscolors[i].name)]) continue;
                const float *v = dark ? gh_syscolors[i].d : gh_syscolors[i].l;
                out = [UIColor colorWithRed:v[0] / 255.0 green:v[1] / 255.0 blue:v[2] / 255.0 alpha:v[3]];
                break;
            }
            if (out) gh_catcache[key] = out; else miss = YES;
            first = gh_catlogged.count <= 96;
        }
    }
    if (first) fprintf(stderr, "frostline-color fallback id=%ld %s %s -> %s\n", cid, nm ? nm.UTF8String : "?", dark ? "dark" : "light",
                       out ? [[out description] UTF8String] : "MISSING (kept CoreUI's clear)");
    (void)miss;
    return out ?: r;
}
static void gh_catcolor_install(void) {
    Class c = NSClassFromString(@"UIDynamicCatalogSystemColor");
    Method m = c ? class_getInstanceMethod(c, NSSelectorFromString(@"_resolvedColorWithTraitCollection:")) : NULL;
    if (m) gh_catres_orig = (id (*)(id, SEL, id))method_setImplementation(m, (IMP)gh_catres);
    fprintf(stderr, "frostline-color fallback %s\n", m ? "installed" : "not installed (no UIDynamicCatalogSystemColor)");
}
/* lab 2 glass phase L: the phase K bundle-image fallback (P82) is gone. Its cause was the emulation's getattrlist, which
 * returned EINVAL for the attributes CFURL resource values need, so ImageIO's URL sources were NULL (core L01, see
 * getattrlist_frostline.impl in the Darling tree); UIKit's file-backed image factories load genuinely again. */
/* lab 2 glass phase L: dormant file-URL diagnostic. On demand (file /Users/runner/tmp/frostline-image-diag-now) it logs, for the
 * main bundle's first .jpg/.png: getattrlist with a CFURL-shaped request, the NSURL resource values ImageIO depends on, and
 * CGImageSourceCreateWithURL / +[UIImage imageWithContentsOfFile:]. Log: "frostline-image diag ..." */
#include <dlfcn.h>
#include <sys/attr.h>
static void gh_img_diag_now(void) {
    NSString *path = [NSBundle.mainBundle pathForResource:@"Backdrop" ofType:@"jpg"];
    if (!path) path = [[NSBundle.mainBundle pathsForResourcesOfType:@"png" inDirectory:nil] firstObject];
    if (!path) { fprintf(stderr, "frostline-image diag: no bundle image\n"); return; }
    struct attrlist al; memset(&al, 0, sizeof(al)); al.bitmapcount = ATTR_BIT_MAP_COUNT;
    al.commonattr = ATTR_CMN_RETURNED_ATTRS | ATTR_CMN_OBJTYPE | ATTR_CMN_MODTIME | ATTR_CMN_FILEID; al.fileattr = ATTR_FILE_DATALENGTH | ATTR_FILE_TOTALSIZE;
    struct __attribute__((packed)) { uint32_t len; attribute_set_t ret; uint32_t type; struct timespec mt; uint64_t fid; off_t total, data; } r; memset(&r, 0, sizeof(r));
    int g = getattrlist(path.fileSystemRepresentation, &al, &r, sizeof(r), FSOPT_PACK_INVAL_ATTRS);
    fprintf(stderr, "frostline-image diag getattrlist=%d errno=%d len=%u ret=%08x/%08x type=%u data=%lld total=%lld\n", g, g ? errno : 0, r.len, r.ret.commonattr, r.ret.fileattr, r.type, (long long)r.data, (long long)r.total);
    NSURL *u = [NSURL fileURLWithPath:path];
    for (NSString *key in @[NSURLIsRegularFileKey, NSURLFileSizeKey, NSURLContentModificationDateKey, NSURLTypeIdentifierKey]) {
        NSError *err = nil; id v = nil; BOOL ok = [u getResourceValue:&v forKey:key error:&err]; [u removeAllCachedResourceValues];
        fprintf(stderr, "frostline-image diag %s ok=%d value=%s err=%s\n", key.UTF8String, ok, [[v description] UTF8String] ?: "nil", err ? err.description.UTF8String : "-");
    }
    const void *(*src_url)(const void *, const void *) = (const void *(*)(const void *, const void *))dlsym(RTLD_DEFAULT, "CGImageSourceCreateWithURL");
    const void *src = src_url ? src_url((__bridge const void *)u, NULL) : NULL;
    UIImage *im = [UIImage imageWithContentsOfFile:path];
    fprintf(stderr, "frostline-image diag path=%s url-source=%p UIImage=%.0fx%.0f\n", path.UTF8String, src, im.size.width, im.size.height);
    if (src) CFRelease(src);
}

/* lab 2 turn 15 DIAGNOSTIC (not a default; file trigger /Users/runner/tmp/frostline-grad-diag-now): for every CAGradientLayer in
 * every window, log its class chain, every declared property of its class and superclasses up to CALayer (valueForKey), and
 * the gradient-relevant CALayer state (contents, compositingFilter, filters). Log: "frostline-grad diag ..." */
static void gh_grad_dump_layer(CALayer *l, int depth) {
    if ([l isKindOfClass:CAGradientLayer.class]) {
        NSMutableString *chain = [NSMutableString string];
        for (Class c = l.class; c && c != CALayer.class; c = class_getSuperclass(c)) [chain appendFormat:@"%s<", class_getName(c)];
        fprintf(stderr, "frostline-grad diag layer=%p depth=%d chain=%s frame=%s opacity=%.3f contents=%s\n", (__bridge void *)l, depth,
                chain.UTF8String, NSStringFromCGRect(l.frame).UTF8String, l.opacity, [[l.contents description] UTF8String] ?: "nil");
        for (Class c = l.class; c && c != CALayer.class; c = class_getSuperclass(c)) {
            unsigned n = 0; objc_property_t *ps = class_copyPropertyList(c, &n);
            for (unsigned i = 0; i < n; i++) {
                const char *pn = property_getName(ps[i]); id v = nil;
                @try { v = [l valueForKey:@(pn)]; } @catch (id e) { v = @"<exception>"; }
                NSString *d = [v description] ?: @"nil"; if (d.length > 1500) d = [d substringToIndex:1500];
                fprintf(stderr, "frostline-grad diag   %s.%s = %s\n", class_getName(c), pn, [d stringByReplacingOccurrencesOfString:@"\n" withString:@" "].UTF8String);
            }
            free(ps);
        }
        for (NSString *k in @[@"colors", @"locations", @"startPoint", @"endPoint", @"type", @"colorMap", @"interpolations", @"premultiplied",
                               @"noiseScale", @"colorSpace", @"compositingFilter", @"filters"]) {
            id v = nil; @try { v = [l valueForKey:k]; } @catch (id e) { v = @"<exception>"; }
            NSString *d = [v description] ?: @"nil"; if (d.length > 1500) d = [d substringToIndex:1500];
            fprintf(stderr, "frostline-grad diag   key %s = %s\n", k.UTF8String, [d stringByReplacingOccurrencesOfString:@"\n" withString:@" "].UTF8String);
        }
        id cols = nil; @try { cols = [l valueForKey:@"colors"]; } @catch (id e) {}
        if ([cols isKindOfClass:NSArray.class]) for (id c in (NSArray *)cols) {
            if (CFGetTypeID((__bridge CFTypeRef)c) != CGColorGetTypeID()) continue;
            CGColorRef cg = (__bridge CGColorRef)c; size_t nc = CGColorGetNumberOfComponents(cg); const CGFloat *cc = CGColorGetComponents(cg);
            CGColorSpaceRef cs = CGColorGetColorSpace(cg); CFStringRef nm = cs ? CGColorSpaceCopyName(cs) : NULL;
            NSMutableString *v = [NSMutableString string]; for (size_t i = 0; i < nc; i++) [v appendFormat:@"%.4f ", cc[i]];
            fprintf(stderr, "frostline-grad diag   color space=%s model=%d comps=%s\n", nm ? [(__bridge NSString *)nm UTF8String] : "?", cs ? (int)CGColorSpaceGetModel(cs) : -1, v.UTF8String);
            if (nm) CFRelease(nm);
        }
    }
    for (CALayer *c in l.sublayers) gh_grad_dump_layer(c, depth + 1);
}
static void gh_grad_diag_now(void) {
    @try { for (UIWindow *w in gh_windows()) gh_grad_dump_layer(w.layer, 0); } @catch (id e) { fprintf(stderr, "frostline-grad diag exception\n"); }
    fprintf(stderr, "frostline-grad diag done\n");
}
/* lab 3 v184 (DESIGN-lab3-glass-hint-grid.md): in a frame-step take the tick sits on a fixed device-time grid, G = 6 vsyncs
 * (6 x 16666667 ns) at a quarter frame after the vsync, instead of a phase set by launch time, so every launch sees the tick on
 * the same step residue mod 6 at the same sub-time (run.py FrameStep vsync_align keeps B_0 on that grid). The app's vsync grid is
 * n x 16666667 ns of mach_absolute_time (lab 3 v183 MEASURED: link.timestamp). libdispatch repeats from the previous target.
 * Review of #1136: ONLY during a take. Live mode is the established timer (3 s, then
 * 100 ms with 20 ms leeway) and the established tick, exactly. The take state comes from the runner's frame-step control page,
 * $FROSTLINE_TIME_PAGE.step, mapped read-only with raw Linux calls (libsystem_kernel passes FROSTLINE_TIME_PAGE to every execve,
 * so a hosted view service finds it too; no page = live always). The first tick that sees a take re-arms onto the grid and does no
 * work (its phase is launch history); the first one after the take re-arms the live timer. The grid is off in takes too with the
 * page's flag (the runner's FROSTLINE_GLASS_HINT_GRID=0, reaching every process), this process's FROSTLINE_GLASS_HINT_GRID=0, or
 * /Users/runner/tmp/frostline-glass-hint-grid-off (read once). */
#define GH_VSYNC_NS 16666667ULL
#define GH_GRID_VSYNCS 6ULL
#define GH_GRID_NS (GH_GRID_VSYNCS * GH_VSYNC_NS)
#define GH_GRID_OFFSET_NS (GH_VSYNC_NS / 4)
static const volatile uint32_t *gh_step_ctl;   /* control page words: [3] take (byte 12), [5] flags (byte 20, bit 0 grid off) */
static int gh_grid_allowed;
static dispatch_source_t gh_timer;
static long gh_sys6(long n, long a, long b, long c, long d, long e, long f) {
    register long x8 __asm__("x8") = n, x0 __asm__("x0") = a, x1 __asm__("x1") = b, x2 __asm__("x2") = c, x3 __asm__("x3") = d,
        x4 __asm__("x4") = e, x5 __asm__("x5") = f;
    __asm__ volatile("svc #0" : "+r"(x0) : "r"(x8), "r"(x1), "r"(x2), "r"(x3), "r"(x4), "r"(x5) : "memory", "cc");
    return x0;
}
static void gh_step_ctl_map(void) {   /* Linux openat 56, fstat 80, mmap 222, close 57 (a host path, as D251's time page) */
    const char *tp = getenv("FROSTLINE_TIME_PAGE");
    char path[340];
    if (!tp || tp[0] != '/' || strlen(tp) > 320) return;
    snprintf(path, sizeof path, "%s.step", tp);
    long fd = gh_sys6(56, -100, (long)path, 0 | 02000000 | 0100000, 0, 0, 0);   /* O_RDONLY | O_CLOEXEC | O_NOFOLLOW */
    if (fd < 0) return;
    long st[16] = {0};   /* Linux arm64 struct stat: st_mode at byte 16, st_size at byte 48 */
    if (!gh_sys6(80, fd, (long)st, 0, 0, 0, 0) && (((uint32_t *)st)[4] & 0170000) == 0100000 && st[6] >= 4096) {
        long m = gh_sys6(222, 0, 4096, 1 /* PROT_READ */, 1 /* MAP_SHARED */, fd, 0);
        if (m > 0 && (unsigned long)m < (unsigned long)-4096L) {
            const volatile uint32_t *c = (const volatile uint32_t *)m;
            if (c[0] == 0x43534c46u && c[1] == 1) gh_step_ctl = c;   /* 'FLSC' version 1 (genuine_ca_output.m cvstepctl) */
        }
    }
    gh_sys6(57, fd, 0, 0, 0, 0, 0);
    if (gh_step_ctl) {
        const char *e = getenv("FROSTLINE_GLASS_HINT_GRID");
        gh_grid_allowed = !(e && !strcmp(e, "0")) && access("/Users/runner/tmp/frostline-glass-hint-grid-off", F_OK) != 0;
        fprintf(stderr, "frostline-glass-hint frame-step control mapped grid=%s\n", gh_grid_allowed ? "takes" : "off");
    }
}
static int gh_take_grid(void) {
    const volatile uint32_t *c = gh_step_ctl;
    return c && gh_grid_allowed && __atomic_load_n(&c[3], __ATOMIC_ACQUIRE) && !(__atomic_load_n(&c[5], __ATOMIC_ACQUIRE) & 1u);
}
static int gh_arm_grid(dispatch_source_t timer) {
    mach_timebase_info_data_t tb = {0, 0};
    if (mach_timebase_info(&tb) != KERN_SUCCESS || !tb.numer || !tb.denom) return 0;
    uint64_t now_ns = (uint64_t)((__uint128_t)mach_absolute_time() * tb.numer / tb.denom);
    uint64_t first = (now_ns + GH_GRID_NS - GH_GRID_OFFSET_NS) / GH_GRID_NS * GH_GRID_NS + GH_GRID_OFFSET_NS;   /* first n*G + O > now */
    uint64_t first_abs = (uint64_t)(((__uint128_t)first * tb.denom + tb.numer - 1) / tb.numer);
    dispatch_source_set_timer(timer, dispatch_time((dispatch_time_t)first_abs, 0), GH_GRID_NS, NSEC_PER_MSEC);
    fprintf(stderr, "frostline-glass-hint take grid first %llu ns period %llu ns\n", (unsigned long long)first, (unsigned long long)GH_GRID_NS);
    return 1;
}
static void gh_timer_fired(void) {
    if (__builtin_expect(gh_step_ctl != NULL, 0)) {   /* a frame-step-capable launch: follow the take state */
        int want = gh_take_grid();
        if (want != gh_on_grid) {
            if (want) { if (gh_arm_grid(gh_timer)) { gh_on_grid = 1; gh_resting = 0; gh_idle = 0; return; } }   /* this tick's phase is launch history: no work */
            else {
                gh_on_grid = 0;
                gh_set_fast(GH_FAST_NS);   /* main's live tick (100 ms, 20 ms leeway); the rest guard resumes from here */
                fprintf(stderr, "frostline-glass-hint live timer\n");
            }
        }
    }
    gh_tick();
}
__attribute__((constructor)) static void frostline_glass_hint_install(void) {
#ifdef FROSTLINE_GLASS_HINT_HOSTED
    /* lab 2 C174: built into FrostlineHostedTree.dylib for view-service jobs. The same library is inserted into a UI test's
     * top-level app under test (launchd UIKitApplication:<id>), which is not a view service: unchanged there. */
    /* lab 2 t122: unless DisplayHost's launcher gave it the glass token (launcher.c: a UI test's app under test gets it, so its glass
     * draws as the app child's does in a normal launch) */
    /* lab 2 t128: the app under test only (FROSTLINE_GLASS_UITEST_TARGET, launcher.c), not every UIKitApplication job holding the
     * service token: SafariViewService is one, and the hinter in it hid the Save Password sheet (Streamyfin) */
    { const char *role = getenv("XPC_SERVICE_NAME"); int tgt = getenv("FROSTLINE_GLASS_UITEST_TARGET") != NULL; unsetenv("FROSTLINE_GLASS_UITEST_TARGET");
      if (role && !strncmp(role, "UIKitApplication:", 17) && !tgt) return; }
#endif
    gh_catcolor_install();
    gh_tab_guard_install();
#ifdef FROSTLINE_GLASS_HINT_HOSTED
    /* t65 (review F11): the service proves its hint file to DisplayHost with the token DisplayHost's launcher gave this job
     * (launcher.c, vs_ jobs only); no token = no service file at all. Removed from the environment so children do not inherit it. */
    { const char *t = getenv("FROSTLINE_GLASS_VS_TOKEN");
      if (t && strlen(t) >= 16 && strlen(t) < sizeof(gh_vs_token)) { strcpy(gh_vs_token, t); }
      unsetenv("FROSTLINE_GLASS_VS_TOKEN"); }
    (void)gh_gr_install; (void)gh_img_diag_now; (void)gh_grad_diag_now;
#else
    gh_gr_install();   /* t65 (review F3): the gesture trace is not built into view services */
#endif
    { const char *q = getenv("FROSTLINE_GLASS_HINT_QUIET") ?: getenv("FROSTLINE_CHILD_ENV_FROSTLINE_GLASS_HINT_QUIET");
      gh_quiet = !(q && !strcmp(q, "0")); }   /* lab 3 v173 */
    dispatch_source_t timer = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, dispatch_get_main_queue());
    gh_timer = timer;
    dispatch_source_set_timer(timer, dispatch_time(DISPATCH_TIME_NOW, 3 * NSEC_PER_SEC), NSEC_PER_SEC / 10, NSEC_PER_SEC / 50);
    gh_step_ctl_map();   /* review of #1136: the grid only in frame-step takes */
    dispatch_source_set_event_handler(timer, ^{ gh_timer_fired(); });
    dispatch_resume(timer);
    fprintf(stderr, "frostline-glass-hint installed%s\n", gh_quiet ? " (rests on a still screen)" : " (fixed 100 ms tick)");
}
