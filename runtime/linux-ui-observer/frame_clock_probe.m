// lab 4 L4-0077 (diagnostic, opt-in): the app's own frame clock, measured inside the app.
//
// A CADisplayLink on the main run loop shares QuartzCore's per-run-loop CA::Display::DisplayLink, whose clock is a
// _CADisplayTimer: an mk_timer whose expiry message wakes the main run loop through a CFMachPort source. Each callback
// logs, in host CLOCK_MONOTONIC ns (Darling's mach_absolute_time, timebase 1/1):
//   now = when the callback ran, ts = link.timestamp (the frame the timer was armed for), tgt = link.targetTimestamp.
// now - ts is the wake latency of the frame clock; a ts step of two periods is a frame the clock itself skipped.
// A main run-loop observer logs each wake (AfterWaiting) and sleep (BeforeWaiting), so main-thread busy time per frame is
// visible too. Lines are buffered in a ring and written by a background thread every 200 ms (no I/O on the main thread).
// Enabled only with run.py --frame-clock-probe (stack token frameprobe), env LINUX_UI_OBSERVER_FRAME_CLOCK=1.
#import <UIKit/UIKit.h>
#import <QuartzCore/QuartzCore.h>
#import <objc/runtime.h>
#include <mach/mach_time.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <math.h>

#define FCP_RING 8192
typedef struct { uint8_t kind; uint64_t a, b, c; } fcp_rec;   // kind 1 link(now,ts,tgt) 2 wake(t) 3 sleep(t) 4 scroll(now,y*1000,state) 5 touch(now,event ts,phase)
static fcp_rec fcp_ring[FCP_RING];
static _Atomic uint64_t fcp_head, fcp_tail;

static void fcp_push(uint8_t kind, uint64_t a, uint64_t b, uint64_t c) {
    uint64_t h = atomic_load_explicit(&fcp_head, memory_order_relaxed);
    if (h - atomic_load_explicit(&fcp_tail, memory_order_acquire) >= FCP_RING) return;   // full: drop (writer is behind)
    fcp_ring[h % FCP_RING] = (fcp_rec){kind, a, b, c};
    atomic_store_explicit(&fcp_head, h + 1, memory_order_release);
}

static void *fcp_writer(void *unused) {
    (void)unused;
    pthread_setname_np("frostline-frame-clock-writer");
    char buf[65536];
    for (;;) {
        usleep(200000);
        size_t n = 0;
        uint64_t t = atomic_load_explicit(&fcp_tail, memory_order_relaxed), h = atomic_load_explicit(&fcp_head, memory_order_acquire);
        for (; t < h; t++) {
            fcp_rec r = fcp_ring[t % FCP_RING];
            if (n > sizeof buf - 128) { fwrite(buf, 1, n, stderr); n = 0; }
            if (r.kind == 1) n += snprintf(buf + n, sizeof buf - n, "frostline-frame-clock now=%llu ts=%llu tgt=%llu\n",
                                           (unsigned long long)r.a, (unsigned long long)r.b, (unsigned long long)r.c);
            else if (r.kind == 5) n += snprintf(buf + n, sizeof buf - n, "frostline-touch now=%llu ets=%llu phase=%llu\n",
                                                (unsigned long long)r.a, (unsigned long long)r.b, (unsigned long long)r.c);
            else if (r.kind == 4) n += snprintf(buf + n, sizeof buf - n, "frostline-scroll now=%llu y=%.3f state=%llu\n",
                                                (unsigned long long)r.a, (double)(int64_t)r.b / 1000.0, (unsigned long long)r.c);
            else n += snprintf(buf + n, sizeof buf - n, "frostline-runloop %s=%llu\n", r.kind == 2 ? "wake" : "sleep", (unsigned long long)r.a);
        }
        atomic_store_explicit(&fcp_tail, t, memory_order_release);
        if (n) { fwrite(buf, 1, n, stderr); fflush(stderr); }
    }
    return NULL;
}

@interface FrostlineFrameClockProbe : NSObject
@end
// The scroll view being dragged or decelerating, if any (found by a bounded walk of the app's windows every 2 ticks
// while none is moving; generic, no app identity). Its contentOffset.y per tick shows how far the content moved per frame.
static __weak UIScrollView *fcp_scroll;
static unsigned fcp_ticks;
static UIScrollView *fcp_find(UIView *v, int depth, int *budget) {
    if (depth > 64 || --*budget < 0) return nil;
    if ([v isKindOfClass:[UIScrollView class]]) {
        UIScrollView *s = (UIScrollView *)v;
        if (s.isTracking || s.isDragging || s.isDecelerating) return s;
    }
    for (UIView *c in v.subviews) { UIScrollView *s = fcp_find(c, depth + 1, budget); if (s) return s; }
    return nil;
}
@implementation FrostlineFrameClockProbe
- (void)tick:(CADisplayLink *)link {
    uint64_t now = mach_absolute_time();
    fcp_push(1, now, (uint64_t)(link.timestamp * 1e9), (uint64_t)(link.targetTimestamp * 1e9));
    UIScrollView *s = fcp_scroll;
    if (!s || !(s.isTracking || s.isDragging || s.isDecelerating)) {
        if (s) fcp_push(4, now, (uint64_t)(int64_t)llround(s.contentOffset.y * 1000.0), 0);
        fcp_scroll = s = nil;
        if (fcp_ticks++ % 2) return;
        int budget = 20000;
        for (UIScene *scene in UIApplication.sharedApplication.connectedScenes) {
            if (![scene isKindOfClass:[UIWindowScene class]]) continue;
            for (UIWindow *w in ((UIWindowScene *)scene).windows) { s = fcp_find(w, 0, &budget); if (s) break; }
            if (s) break;
        }
        fcp_scroll = s;
        if (!s) return;
    }
    fcp_push(4, now, (uint64_t)(int64_t)llround(s.contentOffset.y * 1000.0), (s.isTracking ? 1 : 0) | (s.isDragging ? 2 : 0) | (s.isDecelerating ? 4 : 0));
}
@end

// -[UIApplication sendEvent:] for touch events: when UIKit dispatched it vs the event's own timestamp, and the phase.
static IMP fcp_send_orig;
static void fcp_send(id self, SEL _cmd, UIEvent *event) {
    if (event.type == UIEventTypeTouches) {
        UITouch *t = event.allTouches.anyObject;
        fcp_push(5, mach_absolute_time(), (uint64_t)(event.timestamp * 1e9), t ? (uint64_t)t.phase : 9);
    }
    ((void (*)(id, SEL, UIEvent *))fcp_send_orig)(self, _cmd, event);
}

static void fcp_observer(CFRunLoopObserverRef o, CFRunLoopActivity act, void *info) {
    (void)o; (void)info;
    fcp_push(act == kCFRunLoopAfterWaiting ? 2 : 3, mach_absolute_time(), 0, 0);
}

__attribute__((constructor)) static void frostline_frame_clock_probe_install(void) {
    const char *e = getenv("LINUX_UI_OBSERVER_FRAME_CLOCK");
    if (!e || strcmp(e, "1")) return;
    mach_timebase_info_data_t tb; mach_timebase_info(&tb);
    fprintf(stderr, "frostline-frame-clock installed timebase=%u/%u\n", tb.numer, tb.denom);
    pthread_t w; pthread_create(&w, NULL, fcp_writer, NULL); pthread_detach(w);
    dispatch_async(dispatch_get_main_queue(), ^{
        static FrostlineFrameClockProbe *probe; probe = [FrostlineFrameClockProbe new];
        CADisplayLink *link = [CADisplayLink displayLinkWithTarget:probe selector:@selector(tick:)];
        if (@available(iOS 15.0, *)) link.preferredFrameRateRange = CAFrameRateRangeMake(60, 60, 60);
        [link addToRunLoop:[NSRunLoop mainRunLoop] forMode:NSRunLoopCommonModes];
        Method m = class_getInstanceMethod([UIApplication class], @selector(sendEvent:));
        if (m) fcp_send_orig = method_setImplementation(m, (IMP)fcp_send);
        CFRunLoopObserverRef ob = CFRunLoopObserverCreate(NULL, kCFRunLoopAfterWaiting | kCFRunLoopBeforeWaiting, true, LONG_MIN, fcp_observer, NULL);
        CFRunLoopAddObserver(CFRunLoopGetMain(), ob, kCFRunLoopCommonModes);
        fprintf(stderr, "frostline-frame-clock link-added\n");
    });
}
