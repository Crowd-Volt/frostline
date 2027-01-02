/* press_answer.h: UIKit's half of press_ledger.h. Which finger was last, is a page on its way, is this place a plain button: with the
 * ledger, the answer to "is the last press worked off?" that verb hitnodes gives beside each node it is asked about (text_input.m).
 *
 * "press": {"clear": true} only if all of this holds; "why" names the first thing that does not.
 * - one finger, it has gone up, and the main thread has slept since, two pictures later at the earliest;
 * - nothing in the ledger since it went down, no thread of the app's own, no timer of the app's due in a moment, no display link of its own;
 * - no view controller of any window is coming or going;
 * - the place is a control or an element with the button trait, not a row of a list, a menu or a text, and nothing above it waits for a
 *   second tap (two taps in one place within 0.35 s are a double tap to iOS, and only the pixels' wait keeps them apart).
 * "coming" is what a finger started that is not there yet (page, request, timer, work); no decision hangs on it, the reply of the tap says it.
 * "x", "y" and "down_ms" say which finger is meant: where it went down, in points of the portrait display, and how long ago. The core
 * compares them with the tap it sent itself. */
#ifndef FL_PRESS_ANSWER_H
#define FL_PRESS_ANSWER_H
#import <QuartzCore/QuartzCore.h>
#import <UIKit/UIKit.h>
#include <dispatch/dispatch.h>
#include <dlfcn.h>
#include <mach-o/dyld.h>
#include <mach/mach_time.h>
#include <objc/message.h>
#include <objc/runtime.h>
#include <time.h>
#include "press_ledger.h"

#define FL_PRESS_TWO_PICTURES_NS 34000000ull
#define FL_PRESS_ALONE_NS 700000000ull   /* the last finger is this long ago: what the main thread does then is not that finger's */

static struct {
    int on;
    uint64_t down, up;           /* ns; up 0 while a finger is down */
    uint64_t settled;            /* when the main thread had nothing left to do after it went up; 0 = not yet */
    int slept_up, slept_sent;    /* how often the main thread went to sleep since the finger went up, and since the app gave it more work */
    uint64_t sent_seen;
    int lively;                  /* it was drawing all the time before the finger came: an app that never rests. -1 = not known */
    NSMutableSet *gestures;      /* the recognizers that got the finger and are not done with it */
    int fingers;                 /* the most at one time since the first went down */
    CGPoint at;                  /* points of the portrait display */
    NSHashTable *links;          /* the app's own display links */
    void (*send)(id, SEL, UIEvent *);
    void (*window)(id, SEL, UIEvent *);
    void (*animate)(id, SEL, CAAnimation *, NSString *);
    void (*completion)(id, SEL, id);
    void (*url)(id, SEL, NSURL *, NSDictionary *, id);
    void (*reset)(id, SEL);
    void (*request)(id, SEL);
    id (*link)(id, SEL, id, SEL);
    NSHashTable *requests;       /* the app's own network requests */
    __weak NSURLSessionTask *asked;   /* the last of them that was sent in a finger's time */
} fl_finger = {.lively = -1};

static uint64_t fl_press_now(void) { return clock_gettime_nsec_np(CLOCK_UPTIME_RAW); }
static int fl_press_is_main(void) { return pthread_main_np(); }
static uint64_t fl_press_main_queue(void) { return (uint64_t)(uintptr_t)(__bridge void *)dispatch_get_main_queue(); }
static uintptr_t fl_press_stack_top(void) { return (uintptr_t)pthread_get_stackaddr_np(pthread_self()); }

/* A dispatch_time_t in the clock of fl_press_now. A wall-clock or continuous time is compared with that clock's own now. */
static int64_t fl_press_when(uint64_t when) {
    static mach_timebase_info_data_t tb;
    if (!tb.denom) mach_timebase_info(&tb);
    int64_t now = (int64_t)fl_press_now();
    if (when == DISPATCH_TIME_NOW) return now;
    if (when == DISPATCH_TIME_FOREVER) return INT64_MAX / 2;
    if (when >> 62 == 3) return now + ((int64_t)dispatch_walltime(NULL, 0) - (int64_t)when);   /* a wall time is kept as minus its ns */
    uint64_t base = when >> 63 ? dispatch_time(1ull << 63, 0) : dispatch_time(DISPATCH_TIME_NOW, 0);
    return now + (int64_t)((double)(int64_t)(when - base) * tb.numer / tb.denom);
}

static __weak id fl_press_sources[FL_PRESS_LATER];
static void fl_press_source_keep(int slot, uint64_t source) { fl_press_sources[slot] = (__bridge id)(void *)(uintptr_t)source; }
static int fl_press_source_gone(int slot) { return fl_press_sources[slot] == nil; }

/* The app's own timers on any run loop. Held weakly: a run loop that ends with its thread lets go of a timer that is still valid, and one held
 * here would keep its target alive for good. A lock of its own that its owner may take again: what we loaded can be the last reference, and
 * an object that goes with it may add a timer. */
enum { FL_PRESS_TIMERS = 256 };
static __weak id fl_press_timers[FL_PRESS_TIMERS];
static pthread_mutex_t fl_press_timers_mu = PTHREAD_RECURSIVE_MUTEX_INITIALIZER;
static void fl_press_timer_added(void *timer) {
    if (!timer) return;
    id new = (__bridge id)timer;
    int room = -1;
    pthread_mutex_lock(&fl_press_timers_mu);
    for (int i = 0; i < FL_PRESS_TIMERS; i++) {
        id t = fl_press_timers[i];
        if (t == new) { room = i; break; }
        if (room < 0 && (!t || !CFRunLoopTimerIsValid((__bridge CFRunLoopTimerRef)t))) room = i;
    }
    if (room >= 0) fl_press_timers[room] = new;
    else fl_press.off = "timers";
    pthread_mutex_unlock(&fl_press_timers_mu);
    if (__atomic_load_n(&fl_press.armed, __ATOMIC_ACQUIRE) && !CFRunLoopTimerDoesRepeat(timer))
        fl_press_comes_at((int64_t)fl_press_now() + (int64_t)(MIN(CFRunLoopTimerGetNextFireDate(timer) - CFAbsoluteTimeGetCurrent(), 1e6) * 1e9));
}

/* Kept until it has run (a block given to a queue runs once), so no owner is needed while libdispatch takes its own reference. */
static void *fl_press_counted_block(void *block) {
    dispatch_block_t work = (__bridge dispatch_block_t)block;
    __block void *self = NULL;
    dispatch_block_t counted = ^{ work(); fl_press_work_ended(); CFRelease(self); };
    self = (void *)CFBridgingRetain(counted);
    return self;
}

static BOOL fl_press_timer_due(void) {
    BOOL due = NO;
    pthread_mutex_lock(&fl_press_timers_mu);
    for (int i = 0; i < FL_PRESS_TIMERS && !due; i++) {
        id t = fl_press_timers[i];
        CFRunLoopTimerRef timer = (__bridge CFRunLoopTimerRef)t;
        due = t && CFRunLoopTimerIsValid(timer) && CFRunLoopTimerGetNextFireDate(timer) - CFAbsoluteTimeGetCurrent() < FL_PRESS_SOON_NS / 1e9;
    }
    pthread_mutex_unlock(&fl_press_timers_mu);
    return due;
}

static BOOL fl_press_own_class(Class c) {
    const char *image = c ? class_getImageName(c) : NULL;
    return !image || strstr(image, ".app/") != NULL;
}

/* An app's own -sendEvent: (a window that counts touches) stands under all that UIKit does with the event, and is no caller of it: while
 * UIKit's own runs, whatever is above this frame does not count. What the app's does before or after it does. */
static void fl_press_under(void (*real)(id, SEL, UIEvent *), id self, SEL sel, UIEvent *event, void *frame) {
    uintptr_t was = fl_press.base;
    if (was) fl_press.base = (uintptr_t)frame;
    @try { real(self, sel, event); } @finally { fl_press.base = was; }
}
static void fl_press_send_event(id app, SEL sel, UIEvent *event) {
    if (event.type == UIEventTypeTouches) {
        uint64_t now = fl_press_now();
        NSInteger down = 0, begun = 0;
        for (UITouch *t in event.allTouches) {
            if (t.phase == UITouchPhaseBegan) begun++;
            if (t.phase != UITouchPhaseEnded && t.phase != UITouchPhaseCancelled) down++;
        }
        if (begun && begun == down) {   /* the first finger of a gesture */
            if (!fl_finger.up || now - fl_finger.up > FL_PRESS_ALONE_NS) {
                fl_finger.lively = fl_press_lively(now);
                if (fl_press.log) fprintf(stderr, "frostline-press rest lively=%d turns_ms=%.0f asked=%u up_ms=%.0f\n", fl_finger.lively,
                                          (double)(now - fl_press_turns.at[fl_press_turns.n % FL_PRESS_PASSES]) / 1e6, fl_press_turns.asked, fl_finger.up ? (double)(now - fl_finger.up) / 1e6 : -1.0);
                fl_press_turns.asked = 0;
            }
            UITouch *t = event.allTouches.anyObject;
            UIWindow *w = t.window;
            UIScreen *screen = w.windowScene.screen;
            fl_finger.at = w && screen ? [w convertPoint:[t locationInView:w] toCoordinateSpace:screen.fixedCoordinateSpace] : CGPointMake(-1, -1);
            fl_finger.down = now;
            fl_finger.fingers = 0;
            if (!w) fl_finger.at = CGPointMake(-1, -1);
            fl_press_finger_down();
        }
        fl_finger.fingers = MAX(fl_finger.fingers, (int)event.allTouches.count);
        fl_finger.up = down ? 0 : now;
        fl_finger.settled = 0;
        fl_finger.slept_up = 0;
        [fl_finger.gestures removeAllObjects];
        if (!down) for (UITouch *t in event.allTouches) for (UIGestureRecognizer *g in t.gestureRecognizers) [fl_finger.gestures addObject:g];
    }
    fl_press_under(fl_finger.send, app, sel, event, __builtin_frame_address(0));
}
static void fl_press_window_event(id window, SEL sel, UIEvent *event) { fl_press_under(fl_finger.window, window, sel, event, __builtin_frame_address(0)); }

static void fl_press_reset(id g, SEL sel) {   /* -[UIGestureRecognizer _resetGestureRecognizer]: UIKit's own, for every kind; a kind's -reset need not call super */
    fl_finger.reset(g, sel);
    if (pthread_main_np()) [fl_finger.gestures removeObject:g];
}
static void fl_press_request(id task, SEL sel) {   /* -[NSURLSessionTask resume] */
    if (fl_press_app_on_stack((uintptr_t)__builtin_return_address(0), *(uintptr_t *)__builtin_frame_address(0)) || fl_press_swift_code((uintptr_t)__builtin_return_address(0)))
        @synchronized (fl_finger.links) { [fl_finger.requests addObject:task]; if (__atomic_load_n(&fl_press.armed, __ATOMIC_ACQUIRE)) fl_finger.asked = task; }
    fl_finger.request(task, sel);
}
static BOOL fl_press_request_runs(void) {
    @synchronized (fl_finger.links) {
        for (NSURLSessionTask *t in fl_finger.requests.allObjects) { if (t.state == NSURLSessionTaskStateRunning) return YES; if (t.state == NSURLSessionTaskStateCompleted) [fl_finger.requests removeObject:t]; }
    }
    return NO;
}

/* The main thread is about to sleep: with nothing of the app's left on its queue, the press is over. */
static void fl_press_slept(void) {
    uint64_t now = fl_press_now();
    fl_press_turn(now);
    if (fl_finger.sent_seen != fl_press.sent_at) { fl_finger.sent_seen = fl_press.sent_at; fl_finger.slept_sent = 0; fl_finger.settled = 0; }
    fl_finger.slept_sent++;
    if (!fl_finger.up) return;
    fl_finger.slept_up++;
    if (!fl_finger.settled && fl_finger.slept_up >= 1 && (!fl_press.sent_at || fl_finger.slept_sent >= 2)) fl_finger.settled = now;
}

static void fl_press_open_url(id app, SEL sel, NSURL *url, NSDictionary *options, id done) {
    /* whoever asks: SwiftUI's Link has no code of the app's under it. Without a finger it is a command from outside. */
    if (__atomic_load_n(&fl_press.armed, __ATOMIC_ACQUIRE)) fl_press_note("url");
    fl_finger.url(app, sel, url, options, done);
}
static void fl_press_called(const char *says, void *pc, void *frame) {   /* a door that is an Objective-C method */
    if (!__atomic_load_n(&fl_press.armed, __ATOMIC_ACQUIRE)) return;
    int own = fl_press_app_on_stack((uintptr_t)pc, *(uintptr_t *)frame);
    if (fl_press.log > 1) {
        fprintf(stderr, "frostline-press door %s own=%d main=%d sent=0 at_ms=%.1f", says, own, fl_press_is_main(), (double)(fl_press_now() - fl_press.armed_at) / 1e6);
        fl_press_log_stack((uintptr_t)pc, *(uintptr_t *)frame);
    }
    if (own) fl_press_note(says);
}
static void fl_press_add_animation(id layer, SEL sel, CAAnimation *a, NSString *key) {
    fl_press_called("animation", __builtin_return_address(0), __builtin_frame_address(0));
    fl_finger.animate(layer, sel, a, key);
}
static void fl_press_set_completion(id cls, SEL sel, id block) {
    if (block) fl_press_called("completion", __builtin_return_address(0), __builtin_frame_address(0));
    fl_finger.completion(cls, sel, block);
}
static id fl_press_link(id cls, SEL sel, id target, SEL action) {
    id link = fl_finger.link(cls, sel, target, action);
    if (link && (fl_press_app_on_stack((uintptr_t)__builtin_return_address(0), *(uintptr_t *)__builtin_frame_address(0)) || (target && fl_press_own_class(object_getClass(target)))))
        @synchronized (fl_finger.links) { [fl_finger.links addObject:link]; }
    return link;
}
static BOOL fl_press_link_runs(void) {
    @synchronized (fl_finger.links) { for (CADisplayLink *l in fl_finger.links) if (!l.paused) return YES; }
    return NO;
}

static BOOL fl_press_moves(UIViewController *vc, int depth) {
    if (!vc) return NO;
    if (depth > 60 || vc.beingPresented || vc.beingDismissed || vc.movingToParentViewController || vc.movingFromParentViewController || vc.transitionCoordinator) return YES;
    for (UIViewController *c in vc.childViewControllers) if (fl_press_moves(c, depth + 1)) return YES;
    UIViewController *shown = vc.presentedViewController;
    return shown && shown.presentingViewController == vc && fl_press_moves(shown, depth + 1);
}

/* A control whose press is a call to the app and nothing else. Apple's others (paste, colour, date, sign in, pay, a map's) do work of their
 * own first, and the app's part comes when that is done. */
static BOOL fl_press_plain_control(UIControl *c) {
    const char *image = class_getImageName(object_getClass(c));
    if (fl_press_own_class(object_getClass(c))) return ![c isKindOfClass:[UIDatePicker class]] && ![c isKindOfClass:[UIColorWell class]];
    if (!strstr(image, "/UIKitCore.framework/") && !strstr(image, "/UIKit.framework/") && !strstr(image, "/SwiftUI.framework/")) return NO;
    if ([c isKindOfClass:[UIButton class]] || [c isKindOfClass:[UISwitch class]] || [c isKindOfClass:[UIStepper class]] || [c isKindOfClass:[UISegmentedControl class]]) return YES;
    const char *name = class_getName(object_getClass(c));
    return !strcmp(name, "_UIButtonBarButton") || !strcmp(name, "UITabBarButton");
}

/* A place where a press is one action and nothing else: NULL, or what it is instead. */
static const char *fl_press_place(id object, UIView *hit) {
    if (!hit) return "nothing-hit";
    UIControl *control = nil;
    for (UIView *x = hit; x; x = x.superview) {
        if (!control && [x isKindOfClass:[UIControl class]]) control = (UIControl *)x;
        if ([x conformsToProtocol:@protocol(UITextInput)]) return "text";
        for (UIGestureRecognizer *g in x.gestureRecognizers) {
            if (!g.enabled) continue;
            if ([g isKindOfClass:[UITapGestureRecognizer class]] && ((UITapGestureRecognizer *)g).numberOfTapsRequired > 1) return "double-tap";
            if (fl_press_own_class(object_getClass(g))) return "gesture";
        }
        for (id<UIInteraction> i in x.interactions) if ([i isKindOfClass:[UIContextMenuInteraction class]] && (!control || x == control)) return "menu";
    }
    if (control) {
        if (!fl_press_plain_control(control)) return "control";
        return control.isContextMenuInteractionEnabled && control.showsMenuAsPrimaryAction ? "menu" : NULL;
    }
    if ([object isKindOfClass:[UIView class]] || !([object accessibilityTraits] & UIAccessibilityTraitButton)) return "no-button";
    for (UIView *x = hit; x; x = x.superview) if ([x isKindOfClass:[UICollectionViewCell class]] || [x isKindOfClass:[UITableViewCell class]]) return "row";
    return NULL;
}

/* read: when the node was read, in the ledger's clock. An answer about a screen read before the press was over says nothing. */
static const char *fl_press_why(id object, UIView *hit, uint64_t read) {
    uint64_t now = fl_press_now();
    if (!fl_finger.down) return "no-finger";
    if (!fl_finger.up) return "finger-down";
    if (fl_finger.fingers != 1) return "fingers";
    const char *why = fl_press_open_question();
    if (why) return why;
    if (fl_press_timer_due()) return "due";
    if (fl_press_link_runs()) return "own-link";
    if (fl_press_request_runs()) return "request";
    if (fl_finger.lively) return "never-rests";
    if (fl_finger.gestures.count) return "gesture-waits";
    if (now - fl_finger.up < FL_PRESS_TWO_PICTURES_NS) return "soon";
    if (!fl_finger.settled || fl_finger.sent_seen != fl_press.sent_at) return "busy";
    if (read <= fl_finger.settled) return "read-before";
    return fl_press_place(object, hit);
}
/* A page is coming or going in one of the app's windows. */
static BOOL fl_press_page(void) {
    for (UIScene *s in UIApplication.sharedApplication.connectedScenes)
        if ([s isKindOfClass:[UIWindowScene class]])
            for (UIWindow *w in ((UIWindowScene *)s).windows) if (fl_press_moves(w.rootViewController, 0)) return YES;
    return NO;
}

/* The answer for one node, on the main queue; nil when there is no ledger (switched off, or another iOS whose doors look different). */
static NSDictionary *fl_press_answer(id object, UIView *hit, double read_ago) {
    if (!fl_finger.on) return nil;
    const char *why, *coming = NULL;
    BOOL page = NO;
    @try {
        page = fl_press_page();
        why = fl_press_why(object, hit, fl_press_now() - (uint64_t)(MAX(read_ago, 0) * 1e9)) ?: page ? "page" : NULL;
        @synchronized (fl_finger.links) { coming = page ? "page" : fl_finger.asked.state == NSURLSessionTaskStateRunning && fl_finger.asked ? "request" : fl_press_on_its_way(); }
    } @catch (NSException *x) { (void)x; why = "exception"; }
    NSMutableDictionary *out = [NSMutableDictionary dictionaryWithObject:(why ? @NO : @YES) forKey:@"clear"];
    if (why) out[@"why"] = @(why);
    if (coming) out[@"coming"] = @(coming);   /* for the reply only: a finger started this and it is not there yet */
    if (page) out[@"page"] = @YES;   /* whatever else is said first: where the last tap went, the core waits for it */
    if (fl_press.log) fprintf(stderr, "frostline-press answer %s page=%d coming=%s slept=%d gestures=%lu lively=%d threads=%u works=%u up_ms=%.1f\n", why ?: "clear", page, coming ?: "-", fl_finger.slept_up, (unsigned long)fl_finger.gestures.count,
                              fl_finger.lively, fl_press.threads, fl_press.works, fl_finger.up ? (double)(fl_press_now() - fl_finger.up) / 1e6 : -1.0);
    if (fl_press.log) for (UIGestureRecognizer *g in fl_finger.gestures)
        fprintf(stderr, "frostline-press waits %s state=%ld touches=%lu view=%s\n", object_getClassName(g), (long)g.state, (unsigned long)g.numberOfTouches, object_getClassName(g.view));
    if (fl_finger.down) {
        out[@"x"] = @(round(fl_finger.at.x * 100) / 100);
        out[@"y"] = @(round(fl_finger.at.y * 100) / 100);
        out[@"down_ms"] = @((double)((fl_press_now() - fl_finger.down) / 10000) / 100);
    }
    return out;
}

static void fl_press_log_stack(uintptr_t pc, uintptr_t fp) {   /* FROSTLINE_PRESS_LEDGER=doors: who called, innermost first, names only */
    char line[2600]; size_t n = 0;
    uintptr_t low = (uintptr_t)__builtin_frame_address(0), top = fl_press_stack_top();
    for (int i = 0; i < 24 && n < sizeof line - 120; i++) {
        Dl_info d = {0};
        int ok = dladdr((void *)pc, &d);
        n += (size_t)snprintf(line + n, sizeof line - n, " < %s:%.60s", ok && d.dli_fname ? fl_image_leaf(d.dli_fname) : "?", ok && d.dli_sname ? d.dli_sname : "?");
        if (fl_press_up(&pc, &fp, low, top) < 1) break;
    }
    fprintf(stderr, "%s\n", line);
}

static const char *fl_press_path_of(const void *mh) { Dl_info i; return dladdr(mh, &i) ? i.dli_fname : NULL; }
static void *fl_press_find(const char *symbol) { return dlsym(RTLD_DEFAULT, symbol); }
static void fl_press_image_added(const struct mach_header *mh, intptr_t slide) {
    fl_press_image((const struct mach_header_64 *)mh, slide, fl_press_path_of);
    const char *name = fl_image_install_name(mh);   /* SwiftUI can come after the start: its doors then */
    if (fl_finger.on && name && strstr(name, "/SwiftUICore.framework/")) { const char *bad = fl_press_open_doors(fl_press_find); if (bad) fl_press.off = "door"; }
}

static IMP fl_press_swap(Class c, SEL sel, BOOL of_class, IMP to) {
    Method m = c ? (of_class ? class_getClassMethod(c, sel) : class_getInstanceMethod(c, sel)) : NULL;
    return m ? method_setImplementation(m, to) : NULL;
}

/* At the app's start, before its own code runs: the threads and timers it starts then are seen too. */
static void fl_press_install(void) {
    const char *v = getenv("FROSTLINE_PRESS_LEDGER");
    if (v && !strcmp(v, "0")) return;
    uint64_t began = fl_press_now();
    fl_press.log = v && !strcmp(v, "log") ? 1 : v && !strcmp(v, "doors") ? 2 : 0;
    fl_finger.links = [NSHashTable weakObjectsHashTable];
    fl_finger.requests = [NSHashTable weakObjectsHashTable];
    fl_finger.gestures = [NSMutableSet set];
    if (pthread_key_create(&fl_press.thread_key, fl_press_thread_ended)) return;
    fl_press.application_main = (uintptr_t)UIApplicationMain;
    const char *bad = fl_press_open_doors(fl_press_find);
    if (bad) { fprintf(stderr, "frostline-press off: %s\n", bad); return; }
    fl_finger.send = (void (*)(id, SEL, UIEvent *))fl_press_swap([UIApplication class], @selector(sendEvent:), NO, (IMP)fl_press_send_event);
    fl_finger.window = (void (*)(id, SEL, UIEvent *))fl_press_swap([UIWindow class], @selector(sendEvent:), NO, (IMP)fl_press_window_event);
    fl_finger.animate = (void (*)(id, SEL, CAAnimation *, NSString *))fl_press_swap([CALayer class], @selector(addAnimation:forKey:), NO, (IMP)fl_press_add_animation);
    fl_finger.completion = (void (*)(id, SEL, id))fl_press_swap([CATransaction class], @selector(setCompletionBlock:), YES, (IMP)fl_press_set_completion);
    fl_finger.link = (id (*)(id, SEL, id, SEL))fl_press_swap([CADisplayLink class], @selector(displayLinkWithTarget:selector:), YES, (IMP)fl_press_link);
    fl_finger.reset = (void (*)(id, SEL))fl_press_swap([UIGestureRecognizer class], NSSelectorFromString(@"_resetGestureRecognizer"), NO, (IMP)fl_press_reset);
    fl_finger.request = (void (*)(id, SEL))fl_press_swap(NSClassFromString(@"__NSCFURLSessionTask") ?: [NSURLSessionTask class], @selector(resume), NO, (IMP)fl_press_request);
    fl_finger.url = (void (*)(id, SEL, NSURL *, NSDictionary *, id))fl_press_swap([UIApplication class], @selector(openURL:options:completionHandler:), NO, (IMP)fl_press_open_url);
    if (!fl_finger.url || !fl_finger.send || !fl_finger.window || !fl_finger.animate || !fl_finger.completion || !fl_finger.link || !fl_finger.reset || !fl_finger.request) { fprintf(stderr, "frostline-press off: a method is missing\n"); return; }
    _dyld_register_func_for_add_image(fl_press_image_added);
    __atomic_store_n(&fl_press.open, 1, __ATOMIC_RELEASE);
    CFRunLoopObserverRef ob = CFRunLoopObserverCreateWithHandler(NULL, kCFRunLoopBeforeWaiting, true, INT_MAX, ^(CFRunLoopObserverRef o, CFRunLoopActivity a) {
        (void)o; (void)a; fl_press_slept(); });
    CFRunLoopAddObserver(CFRunLoopGetMain(), ob, kCFRunLoopCommonModes);
    CFRelease(ob);
    fl_finger.on = 1;
    if (fl_press.log) {
        uintptr_t pages[FL_DOORS]; int n = 0, doors = 0;
        for (int i = 0; i < FL_DOORS; i++) {
            if (!fl_doors[i].go) continue;
            uintptr_t at = (uintptr_t)fl_press_find(fl_doors[i].symbol) / (uintptr_t)getpagesize(); int k = 0;
            while (k < n && pages[k] != at) k++;
            if (k == n) pages[n++] = at;
            doors++;
        }
        fprintf(stderr, "frostline-press on: %d doors in %d pages, %.2f ms\n", doors, n, (double)(fl_press_now() - began) / 1e6);
    }
}
#endif
