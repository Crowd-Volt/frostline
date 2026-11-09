/* glass-parity phase B (lab 2): read-only Liquid Glass gate probe, embedded in LinuxUIObserver.dylib.
 *
 * Logs, in the app process, the inputs of UIKit's Solarium gate (spec §2):
 *   _UISolariumEnabled / _UISolariumFeatureFlagEnabled / _UISolariumUseFallbackMaterial /
 *   _UISolariumIsLowPerformanceDevice, dyld_get_program_sdk_version + dyld_program_sdk_at_least(iOS 26),
 *   UIDevice idiom, UIDesignRequiresCompatibility, and whether FeatureFlags/Domain/SwiftUI.plist is visible
 *   (bare path and under IPHONE_SIMULATOR_ROOT).
 * Then a census of every UIVisualEffectView whose effect is UIGlassEffect: window rect, sublayer classes and
 * backdrop filter types. No state is changed. Lines: "frostline-glass-probe ...".
 */
#import <UIKit/UIKit.h>
#import <QuartzCore/QuartzCore.h>
#import <objc/runtime.h>
#include <dlfcn.h>
#include <stdio.h>
#include <stdint.h>

typedef struct { uint32_t platform; uint32_t version; } gp_build_version_t;

static int gp_bool_fn(const char *name) {
    BOOL (*fn)(void) = (BOOL (*)(void))dlsym(RTLD_DEFAULT, name);
    return fn ? (int)fn() : -1;
}

static void gp_gate(void) {
    uint32_t (*sdk)(void) = (uint32_t (*)(void))dlsym(RTLD_DEFAULT, "dyld_get_program_sdk_version");
    uint32_t (*platform)(void) = (uint32_t (*)(void))dlsym(RTLD_DEFAULT, "dyld_get_active_platform");
    bool (*at_least)(gp_build_version_t) = (bool (*)(gp_build_version_t))dlsym(RTLD_DEFAULT, "dyld_program_sdk_at_least");
    uint32_t p = platform ? platform() : 0;
    int ge26 = at_least ? (int)at_least((gp_build_version_t){p, 0x001a0000}) : -1;
    const char *root = getenv("IPHONE_SIMULATOR_ROOT");
    NSString *rel = @"/System/Library/FeatureFlags/Domain/SwiftUI.plist";
    BOOL bare = [[NSFileManager defaultManager] fileExistsAtPath:rel];
    BOOL rooted = root ? [[NSFileManager defaultManager] fileExistsAtPath:[@(root) stringByAppendingString:rel]] : NO;
    id compat = [NSBundle.mainBundle objectForInfoDictionaryKey:@"UIDesignRequiresCompatibility"];
    fprintf(stderr, "frostline-glass-probe ax reduce_transparency=%d reduce_motion=%d darker_colors=%d invert=%d contrast=%ld style=%ld\n",
            UIAccessibilityIsReduceTransparencyEnabled(), UIAccessibilityIsReduceMotionEnabled(), UIAccessibilityDarkerSystemColorsEnabled(),
            UIAccessibilityIsInvertColorsEnabled(), (long)UITraitCollection.currentTraitCollection.accessibilityContrast,
            (long)UITraitCollection.currentTraitCollection.userInterfaceStyle);
    fprintf(stderr, "frostline-glass-probe gate solarium_enabled=%d feature_flag=%d fallback_material=%d low_perf=%d "
            "sdk=0x%x platform=%u sdk_at_least_26=%d idiom=%ld compat=%s swiftui_plist_bare=%d swiftui_plist_simroot=%d simroot=%s\n",
            gp_bool_fn("_UISolariumEnabled"), gp_bool_fn("_UISolariumFeatureFlagEnabled"),
            gp_bool_fn("_UISolariumUseFallbackMaterial"), gp_bool_fn("_UISolariumIsLowPerformanceDevice"),
            sdk ? sdk() : 0, p, ge26, (long)UIDevice.currentDevice.userInterfaceIdiom,
            compat ? [[compat description] UTF8String] : "absent", bare, rooted, root ?: "-");
}

/* lab 2 glass phase K: read-only bundle image check (the parity probe's Backdrop.jpg did not reach the screen). Logs each
 * step of UIImage(named:): the bundle path lookup, imageNamed:, imageWithContentsOfFile: and the ImageIO source status. */
static void gp_image_check(void) {
    /* ImageIO through dlsym: the observer dylib does not link ImageIO */
    void *(*mk)(CFURLRef, CFDictionaryRef) = (void *(*)(CFURLRef, CFDictionaryRef))dlsym(RTLD_DEFAULT, "CGImageSourceCreateWithURL");
    int (*st)(void *) = (int (*)(void *))dlsym(RTLD_DEFAULT, "CGImageSourceGetStatus");
    CFStringRef (*ty)(void *) = (CFStringRef (*)(void *))dlsym(RTLD_DEFAULT, "CGImageSourceGetType");
    size_t (*ct)(void *) = (size_t (*)(void *))dlsym(RTLD_DEFAULT, "CGImageSourceGetCount");
    CGImageRef (*at)(void *, size_t, CFDictionaryRef) = (CGImageRef (*)(void *, size_t, CFDictionaryRef))dlsym(RTLD_DEFAULT, "CGImageSourceCreateImageAtIndex");
    NSString *path = [NSBundle.mainBundle pathForResource:@"Backdrop" ofType:@"jpg"];
    if (!path) return;
    UIImage *named = [UIImage imageNamed:@"Backdrop.jpg"];
    UIImage *file = [UIImage imageWithContentsOfFile:path];
    void *src = mk ? mk((__bridge CFURLRef)[NSURL fileURLWithPath:path], NULL) : NULL;
    long status = src && st ? (long)st(src) : -99;
    NSString *type = src && ty ? (__bridge NSString *)ty(src) : nil;
    CGImageRef im = src && at ? at(src, 0, NULL) : NULL;
    fprintf(stderr, "frostline-glass-probe image path=%s named=%.0fx%.0f cg=%d file=%.0fx%.0f source_status=%ld type=%s count=%ld decoded=%zux%zu\n",
            path.UTF8String, named.size.width, named.size.height, named.CGImage != NULL, file.size.width, file.size.height, status,
            type.UTF8String ?: "-", src && ct ? (long)ct(src) : -1L, im ? CGImageGetWidth(im) : 0, im ? CGImageGetHeight(im) : 0);
    if (im) CGImageRelease(im);
    if (src) CFRelease(src);
    NSData *data = [NSData dataWithContentsOfFile:path];
    void *(*mkd)(CFDataRef, CFDictionaryRef) = (void *(*)(CFDataRef, CFDictionaryRef))dlsym(RTLD_DEFAULT, "CGImageSourceCreateWithData");
    CFArrayRef (*ids)(void) = (CFArrayRef (*)(void))dlsym(RTLD_DEFAULT, "CGImageSourceCopyTypeIdentifiers");
    void *s2 = data && mkd ? mkd((__bridge CFDataRef)data, NULL) : NULL;
    CFArrayRef types = ids ? ids() : NULL;
    NSString *list = types ? [[(__bridge NSArray *)types componentsJoinedByString:@","] substringToIndex:MIN((NSUInteger)300, [[(__bridge NSArray *)types componentsJoinedByString:@","] length])] : @"-";
    CGImageRef im2 = s2 && at ? at(s2, 0, NULL) : NULL;
    fprintf(stderr, "frostline-glass-probe image2 dlsym=%d,%d,%d data=%lu head=%02x%02x data_source=%d status=%ld decoded=%zux%zu types=%ld [%s]\n",
            mk != NULL, mkd != NULL, ids != NULL, (unsigned long)data.length, data.length > 1 ? ((const uint8_t *)data.bytes)[0] : 0,
            data.length > 1 ? ((const uint8_t *)data.bytes)[1] : 0, s2 != NULL, s2 && st ? (long)st(s2) : -99, im2 ? CGImageGetWidth(im2) : 0,
            im2 ? CGImageGetHeight(im2) : 0, types ? (long)CFArrayGetCount(types) : -1L, list.UTF8String);
    if (im2) CGImageRelease(im2);
    if (s2) CFRelease(s2);
    if (types) CFRelease(types);
}

static void gp_layers(CALayer *l, int depth, NSMutableString *out) {
    if (depth > 7 || out.length > 1400) return;
    NSString *cls = NSStringFromClass([l class]);
    [out appendFormat:@"%@%@", out.length ? @" " : @"", cls];
    if (l.name.length) [out appendFormat:@"[%@]", l.name];
    NSMutableArray *types = [NSMutableArray array];
    for (id f in l.filters) { @try { id t = [f valueForKey:@"type"]; if (t) [types addObject:t]; } @catch (NSException *x) { (void)x; } }
    if (types.count) [out appendFormat:@"{%@}", [types componentsJoinedByString:@","]];
    if (l.sublayers.count) {
        [out appendString:@"("];
        for (CALayer *s in l.sublayers) gp_layers(s, depth + 1, out);
        [out appendString:@")"];
    }
}

static void gp_walk(UIView *v, int depth, int *n, int *budget) {
    if (!v || depth > 80 || --*budget < 0) return;
    if ([v isKindOfClass:[UIVisualEffectView class]]) {
        id effect = ((UIVisualEffectView *)v).effect;
        if (effect && [NSStringFromClass([effect class]) isEqualToString:@"UIGlassEffect"]) {
            ++*n;
            if (*n == 1) {
                UIVisualEffectView *fx = (UIVisualEffectView *)v;
                NSString *wrong = nil;
                SEL ws = NSSelectorFromString(@"_whatsWrongWithThisEffect");
                @try { if ([fx respondsToSelector:ws]) wrong = [[fx performSelector:ws] description]; } @catch (NSException *x) { wrong = x.reason; }
                NSMutableArray *subs = [NSMutableArray array];
                for (UIView *s in fx.subviews) [subs addObject:[NSString stringWithFormat:@"%@[%@]", NSStringFromClass([s class]), NSStringFromClass([s.layer class])]];
                fprintf(stderr, "frostline-glass-probe glass1 effect=%s layer=%s subviews=%s wrong=%s\n",
                        [[fx.effect description] UTF8String], NSStringFromClass([fx.layer class]).UTF8String,
                        [[subs componentsJoinedByString:@","] UTF8String], wrong ? [[wrong stringByReplacingOccurrencesOfString:@"\n" withString:@" | "] UTF8String] : "(no selector)");
            }
            if (*n <= 12) {
                CGRect w = [v convertRect:v.bounds toView:nil];
                NSMutableString *tree = [NSMutableString string];
                gp_layers(v.layer, 0, tree);
                fprintf(stderr, "frostline-glass-probe glass n=%d rect=%.1f,%.1f,%.1fx%.1f bg=%s tree=%s\n", *n,
                        w.origin.x, w.origin.y, w.size.width, w.size.height,
                        v.backgroundColor ? [[v.backgroundColor description] UTF8String] : "nil", tree.UTF8String);
            }
        }
    }
    for (UIView *s in v.subviews) gp_walk(s, depth + 1, n, budget);
}

static void gp_census(int when) {
    int n = 0, budget = 20000;
    for (UIScene *scene in UIApplication.sharedApplication.connectedScenes) {
        if (![scene isKindOfClass:[UIWindowScene class]]) continue;
        for (UIWindow *w in ((UIWindowScene *)scene).windows) gp_walk(w, 0, &n, &budget);
    }
    fprintf(stderr, "frostline-glass-probe census t=%d glass_views=%d\n", when, n);
}

__attribute__((constructor)) static void frostline_glass_probe_install(void) {
    static const int delays[] = {25, 60, 120, 180, 240};
    for (size_t i = 0; i < sizeof(delays) / sizeof(*delays); i++) {
        int d = delays[i];
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)d * NSEC_PER_SEC), dispatch_get_main_queue(), ^{
            @try { if (d == 25 || d == 120) gp_gate(); if (d == 25) gp_image_check(); gp_census(d); } @catch (NSException *x) { (void)x; }
        });
    }
    fprintf(stderr, "frostline-glass-probe installed\n");
}
