/* frostline-canon3 lab validation only (not part of frostline-canon3): every 60 s, one read-only
 * task_threads() count (rights deallocated) and the Linux thread count from /proc/self/status, to stderr:
 *   frostline-census t=<s since load> kr=<kern_return> task_threads=<n> linux_threads=<n> census_ms=<ms>
 * 60 s because a 15 s census measurably slowed the app (main-visual phase 2, k3).
 * canon4.2: each census also prints one frostline-census-geometry line (below). */
#import <Foundation/Foundation.h>
#include <mach/mach.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <dlfcn.h>
#include <objc/message.h>
#include <objc/runtime.h>
#include <CoreFoundation/CoreFoundation.h>

static double census_mono(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (double)ts.tv_sec + ts.tv_nsec / 1e9;
}

static double census_t0;

/* canon4.2: the geometry the app actually got (UIScreen, the first window's bounds and safeAreaInsets, MobileGestalt
 * identity answers, content size category), read on the main thread after each census:
 *   frostline-census-geometry t=<s> screen=WxH@scale native=WxH window=WxH safe=top,left,bottom,right subtype=<n>
 *     island=<0|1> product=<id> name=<model> category=<UICTContentSizeCategory> */
typedef struct { double x, y, w, h; } census_rect;
typedef struct { double top, left, bottom, right; } census_insets;
static NSString *census_mg(const char *key) {
    static CFTypeRef (*mg)(CFStringRef, CFDictionaryRef);
    if (!mg) mg = (CFTypeRef (*)(CFStringRef, CFDictionaryRef))dlsym(RTLD_DEFAULT, "MGCopyAnswer");
    if (!mg) return @"(no-MGCopyAnswer)";
    CFStringRef k = CFStringCreateWithCString(NULL, key, kCFStringEncodingUTF8);
    CFTypeRef v = mg(k, NULL);
    CFRelease(k);
    if (!v) return @"(null)";
    NSString *s = [(__bridge id)v description];
    CFRelease(v);
    return [s stringByReplacingOccurrencesOfString:@" " withString:@"_"];
}
static void census_geometry(double t) {
    dispatch_async(dispatch_get_main_queue(), ^{
        Class screenClass = NSClassFromString(@"UIScreen"), appClass = NSClassFromString(@"UIApplication");
        if (!screenClass || !appClass) return;
        id screen = ((id (*)(id, SEL))objc_msgSend)(screenClass, sel_registerName("mainScreen"));
        census_rect b = ((census_rect (*)(id, SEL))objc_msgSend)(screen, sel_registerName("bounds"));
        census_rect n = ((census_rect (*)(id, SEL))objc_msgSend)(screen, sel_registerName("nativeBounds"));
        double scale = ((double (*)(id, SEL))objc_msgSend)(screen, sel_registerName("scale"));
        id app = ((id (*)(id, SEL))objc_msgSend)(appClass, sel_registerName("sharedApplication"));
        NSArray *windows = app ? ((id (*)(id, SEL))objc_msgSend)(app, sel_registerName("windows")) : nil;
        census_rect wb = {0, 0, 0, 0};
        census_insets safe = {-1, -1, -1, -1};
        for (id w in windows) {
            census_rect r = ((census_rect (*)(id, SEL))objc_msgSend)(w, sel_registerName("bounds"));
            if (r.w > 0 && r.h > 0) {
                wb = r;
                safe = ((census_insets (*)(id, SEL))objc_msgSend)(w, sel_registerName("safeAreaInsets"));
                break;
            }
        }
        id category = app ? ((id (*)(id, SEL))objc_msgSend)(app, sel_registerName("preferredContentSizeCategory")) : nil;
        fprintf(stderr, "frostline-census-geometry t=%.1f screen=%gx%g@%g native=%gx%g window=%gx%g windows=%lu safe=%g,%g,%g,%g "
                "subtype=%s island=%s product=%s name=%s category=%s\n", t, b.w, b.h, scale, n.w, n.h, wb.w, wb.h,
                (unsigned long)windows.count, safe.top, safe.left, safe.bottom, safe.right,
                census_mg("ArtworkDeviceSubType").UTF8String, census_mg("DeviceSupportsDynamicIsland").UTF8String,
                census_mg("ProductType").UTF8String, census_mg("marketing-name").UTF8String,
                [category description].UTF8String ?: "(nil)");
    });
}


static void census_once(void) {
    double t0 = census_mono();
    thread_act_array_t list = NULL;
    mach_msg_type_number_t n = 0;
    kern_return_t kr = task_threads(mach_task_self(), &list, &n);
    if (kr == KERN_SUCCESS) {
        for (mach_msg_type_number_t i = 0; i < n; ++i) mach_port_deallocate(mach_task_self(), list[i]);
        vm_deallocate(mach_task_self(), (vm_address_t)list, n * sizeof(*list));
    }
    int live = -1;
    char line[256];
    FILE *f = fopen("/Volumes/SystemRoot/proc/self/status", "r");
    if (f) {
        while (fgets(line, sizeof line, f)) if (!strncmp(line, "Threads:", 8)) { live = atoi(line + 8); break; }
        fclose(f);
    }
    fprintf(stderr, "frostline-census t=%.1f kr=%d task_threads=%u linux_threads=%d census_ms=%.1f\n",
            t0 - census_t0, kr, n, live, (census_mono() - t0) * 1000.0);
    census_geometry(t0 - census_t0);
}

__attribute__((constructor)) static void census_start(void) {
    census_t0 = census_mono();
    static dispatch_source_t timer;
    timer = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, dispatch_get_global_queue(QOS_CLASS_UTILITY, 0));
    dispatch_source_set_timer(timer, dispatch_time(DISPATCH_TIME_NOW, 30 * NSEC_PER_SEC), 60 * NSEC_PER_SEC, 2 * NSEC_PER_SEC);
    dispatch_source_set_event_handler(timer, ^{ census_once(); });
    dispatch_resume(timer);
}
