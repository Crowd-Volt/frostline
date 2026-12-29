// A finger that came down and went up while the app was busy is down for as long as it was on the glass, and for one picture.
//
// UIKit hands all waiting events to the app in one go. If the app's main thread was busy for longer than a tap lasts (a test's tap holds the
// finger down for 50 ms), landing and lift come right after each other. That loses taps in two ways.
//
// A switch counts a press from 10 ms on: its gesture starts a timer at the landing, and a lift that the app hears before that timer rings ends
// the gesture with nothing done. MEASURED with taps of 40 ms and 8 busy processes on 8 processors: the app heard the landing 55 to 79 ms late
// and the lift 9 to 28 ms after it, and 34 of 150 taps did nothing. A long press is lost in the same way when it is held for little more than
// the app asks. So a lift waits until the finger was down for the app for as long as it was on the glass, less at most one frame of the
// display, and for one frame at least. It never waits for longer than the landing was late: an app that keeps up waits for nothing.
//
// The second way is that of an app that reads the finger by itself. A game does: its
// engine collects what the finger did and looks at it once a picture, so a button is pressed and released in the same look, and engines then
// leave it pressed or miss it. MEASURED with an app that reads the finger once a picture, under Apple's own test: with pictures of 100 and
// 300 ms its button stayed pressed after 10 of 10 taps, with pictures of 0 ms after none. A phone without a graphics card needs such times
// for a game that takes a few ms on a Mac.
//
// So when a landing went to a view that the app reads by itself (no control or gesture of UIKit's, or an engine's own), the lift waits until the
// app has had a picture too.
//
// How: from the landing on, another queue stands in for UIKit's. It hands on what comes, up to a lift that is not due: that one waits, and what
// comes after it too, in their order. A finger that goes further than a tap may is a swipe or a drag, which UIKit judges by the events' own times: it waits for nothing.
//
// FROSTLINE_TOUCH_BEAT=0 for the app = off.
#ifndef FL_TOUCH_BEAT_H
#define FL_TOUCH_BEAT_H
#import <QuartzCore/QuartzCore.h>
#import <UIKit/UIKit.h>
#include <dlfcn.h>
#include <math.h>
#include <mach/mach_time.h>
#include <objc/message.h>
#include <objc/runtime.h>
#include <string.h>

typedef const struct __IOHIDEvent *TBEvent;
enum { TB_DIGITIZER = 11, TB_MASK = 0xB0007, TB_TOUCH = 0xB0009, TB_MASK_TOUCH = 2 };   // IOHIDEventTypes.h: a digitizer's event mask and touch

@interface FLBeatQueue : NSMutableArray
@property (nonatomic) NSMutableArray *open, *waiting;   // both as in UIKit's queue: the newest first, the oldest last; all of `waiting` is newer
@end

// All of this on the main thread, as UIKit's own queue.
static struct {
    void (*send)(id, SEL, UIEvent *);
    uint64_t (*stamp)(TBEvent);
    uint32_t (*type)(TBEvent);
    CFArrayRef (*children)(TBEvent);
    long (*integer)(TBEvent, uint32_t);
    NSMutableArray *own;     // UIKit's queue, empty, while the other stands in
    FLBeatQueue *stand_in;
    CFTimeInterval landed, since;   // the landing: when the finger touched the glass, and when the app had it
    CFTimeInterval lifted, arrived;   // the first lift that waits: when the finger left the glass (0: none), and when the app's queue had it
    BOOL by_app;             // the app reads the finger by itself: a picture too
    BOOL moves;              // the finger went further than a tap may
    CGPoint from;            // where it landed, in its window
    BOOL rung;               // the timer rang when the finger had been down for long enough: every timer that was due before has rung
    CFRunLoopTimerRef timer;
    BOOL beaten;             // since then the display's links have run, the app's before ours
    CADisplayLink *link;
    CFRunLoopObserverRef rest;   // while the other stands in: tb_rest
} tb;

static BOOL tb_lifts(id waiting) {
    TBEvent event = (__bridge TBEvent)waiting;
    if (tb.type(event) != TB_DIGITIZER) return NO;
    for (id finger in (__bridge NSArray *)tb.children(event)) {
        TBEvent one = (__bridge TBEvent)finger;
        if (tb.type(one) == TB_DIGITIZER && (tb.integer(one, TB_MASK) & TB_MASK_TOUCH) && !tb.integer(one, TB_TOUCH)) return YES;
    }
    return NO;
}

static BOOL tb_lands(id waiting) {
    TBEvent event = (__bridge TBEvent)waiting;
    if (tb.type(event) != TB_DIGITIZER) return NO;
    for (id finger in (__bridge NSArray *)tb.children(event)) {
        TBEvent one = (__bridge TBEvent)finger;
        if (tb.type(one) == TB_DIGITIZER && (tb.integer(one, TB_MASK) & TB_MASK_TOUCH) && tb.integer(one, TB_TOUCH)) return YES;
    }
    return NO;
}

static CFTimeInterval tb_time(id waiting) {
    static mach_timebase_info_data_t base;
    if (!base.denom) mach_timebase_info(&base);
    return (double)tb.stamp((__bridge TBEvent)waiting) * base.numer / base.denom / 1e9;
}

#define TB_FRAME (1.0 / 60)
#define TB_SLOP 10   // points: UIKit lets a finger go as far and still calls it a tap
#define TB_LATE 2.0   // seconds: a stamp further back is of another clock than the app's, as one ahead of it is

// When the finger touched the glass, for a landing that the app has at NOW. One whose stamp says nothing counts as not late.
static double tb_touched(double stamp, double now) { return stamp > 0 && stamp <= now && now - stamp <= TB_LATE ? stamp : now; }

// When the lift is due. The app had the landing at SINCE, by as much late as that is behind LANDED. LIFTED is the lift by the glass, ARRIVED when
// it came. No lift waits for longer than the landing was late, whatever its stamp says, so none for longer than TB_LATE; and the app has the
// finger for a frame. LIFTED 0: no lift yet.
static double tb_due_at(double landed, double since, double lifted, double arrived) {
    double due = lifted > 0 ? fmin(since + lifted - landed - TB_FRAME, arrived + since - landed) : 0;
    return fmax(due, since + TB_FRAME);
}
static CFTimeInterval tb_due(void) { return tb_due_at(tb.landed, tb.since, tb.lifted, tb.arrived); }

// Everything the app was to have before the lift: its timers up to then, and a picture if it asks for the finger once in each.
static BOOL tb_had_it(void) { return tb.moves || (tb.rung && CACurrentMediaTime() >= tb_due() && (!tb.by_app || tb.beaten)); }

static void tb_set_timer(void) {
    tb.rung = NO;
    CFRunLoopTimerSetNextFireDate(tb.timer, CFAbsoluteTimeGetCurrent() + MAX(0, tb_due() - CACurrentMediaTime()));
}

static void tb_link(void);

@implementation FLBeatQueue
- (NSUInteger)count { return _open.count; }
- (id)objectAtIndex:(NSUInteger)place { return _open[place]; }
- (void)insertObject:(id)event atIndex:(NSUInteger)place {
    BOOL lift = place == 0 && !_waiting.count && tb_lifts(event);
    if (lift) {
        tb.lifted = tb_time(event);
        tb.arrived = CACurrentMediaTime();
        BOOL unheard = NO;   // a landing that the app does not have yet
        for (id one in _open) unheard = unheard || tb_lands(one);
        if (unheard || !tb_had_it()) tb_set_timer(); else lift = NO;
    }
    if (lift) tb_link();   // a UIKit that reads its queue at each picture: there is one soon after the lift is due
    if (lift || (place == 0 && _waiting.count)) [_waiting insertObject:event atIndex:0];
    else [_open insertObject:event atIndex:place];
}
- (void)addObject:(id)event { [_open addObject:event]; }
- (void)removeObjectAtIndex:(NSUInteger)place { [_open removeObjectAtIndex:place]; }
- (void)removeLastObject { [_open removeLastObject]; }
- (void)replaceObjectAtIndex:(NSUInteger)place withObject:(id)event { _open[place] = event; }
@end

static id tb_part(id owner, const char *name) {
    Ivar part = owner ? class_getInstanceVariable(object_getClass(owner), name) : NULL;
    return part ? object_getIvar(owner, part) : nil;
}

static id tb_dispatcher(void) { return tb_part(UIApplication.sharedApplication, "_eventDispatcher"); }
static id tb_environment(void) { return tb_part(tb_dispatcher(), "_mainEnvironment"); }
static void tb_set_queue(NSMutableArray *queue) { ((void (*)(id, SEL, id))objc_msgSend)(tb_environment(), NSSelectorFromString(@"setEventQueue:"), queue); }

static BOOL tb_engine_layer(CALayer *layer) {
    for (Class one = object_getClass(layer); one; one = class_getSuperclass(one))
        if (!strcmp(class_getName(one), "CAMetalLayer") || !strcmp(class_getName(one), "CAEAGLLayer")) return YES;
    return NO;
}

// The app reads this finger by itself and may look at it once a picture: nothing of UIKit's between the view and its window reads it, or the
// view is an engine's own (it draws itself by Metal or OpenGL and takes the touches) that has gestures beside it, as winit's may have. A
// long press among them is timed by the lift: such a view is left alone.
static BOOL tb_read_by_app(UITouch *touch) {
    UIView *hit = touch.view;
    if (!hit || [hit isKindOfClass:UIWindow.class]) return NO;
    for (UIView *view = hit; view; view = view.superview)
        if ([view isKindOfClass:UIControl.class]) return NO;
    BOOL gestures = NO;
    for (UIGestureRecognizer *one in touch.gestureRecognizers) {
        if ([one.view isKindOfClass:UIWindow.class]) continue;   // the window's own are the system's
        if ([one isKindOfClass:UILongPressGestureRecognizer.class]) return NO;
        gestures = YES;
    }
    if (!gestures) return YES;
    SEL began = @selector(touchesBegan:withEvent:);
    if (class_getMethodImplementation(object_getClass(hit), began) == class_getMethodImplementation(UIView.class, began)) return NO;
    BOOL engine = tb_engine_layer(hit.layer);
    for (CALayer *layer in hit.layer.sublayers) engine = engine || tb_engine_layer(layer);
    return engine;
}

// The app had what it was to have: UIKit's own queue comes back, with what waited behind what was handed on.
static void tb_over(void) {
    CFRunLoopObserverInvalidate(tb.rest);
    CFRelease(tb.rest);
    tb.rest = NULL;
    CFRunLoopTimerInvalidate(tb.timer);
    CFRelease(tb.timer);
    tb.timer = NULL;
    [tb.own addObjectsFromArray:tb.stand_in.waiting];
    [tb.own addObjectsFromArray:tb.stand_in.open];
    tb_set_queue(tb.own);
    tb.own = nil;
    tb.stand_in = nil;
    SEL look = NSSelectorFromString(@"eventFetcherDidReceiveEvents:");   // for a UIKit that reads its queue when it is told; the other reads it at each picture
    if ([tb_dispatcher() respondsToSelector:look]) ((void (*)(id, SEL, id))objc_msgSend)(tb_dispatcher(), look, nil);
}

@interface FLTouchBeat : NSObject
@end
@implementation FLTouchBeat
+ (void)beat:(CADisplayLink *)link {
    if (tb.stand_in) {
        if (link.timestamp <= tb.since) return;
        if (tb.beaten && tb_had_it()) tb_over();   // a second beat, and no rest between: an app that turns the run loop by itself with a limit of 0 never rests
        else tb.beaten = YES;
        return;
    }
    [link invalidate];   // over since an earlier beat: UIKit had a whole picture to read its queue
    tb.link = nil;
}
@end

// The main thread is about to rest. An engine that draws at each beat of the display had one, or an engine that draws whenever the thread is
// about to rest has just drawn (its observer runs before this one): the second kind is known by the time that went by, since its beats wait
// behind its pictures.
static void tb_rest(CFRunLoopObserverRef observer, CFRunLoopActivity activity, void *info) {
    (void)observer; (void)activity; (void)info;
    if (CACurrentMediaTime() - tb.since >= 0.1) tb.beaten = YES;
    if (!tb_had_it()) return;
    // a finger that the app had late lifts too early by as much: the stand-in stays for it. Else UIKit's own queue is right again
    if (tb.stand_in.waiting.count || tb.lifted || tb.moves || tb.since - tb.landed <= TB_FRAME) tb_over();
}

// The finger was down for long enough. The thread's next rest hands the lift on, or the next ring when it never rests.
static void tb_ring(CFRunLoopTimerRef timer, void *info) {
    (void)timer; (void)info;
    if (tb.rung && tb_had_it() && tb.stand_in.waiting.count) tb_over();
    else tb.rung = YES;
}

static void tb_link(void) {
    if (tb.link) return;
    tb.link = [CADisplayLink displayLinkWithTarget:FLTouchBeat.class selector:@selector(beat:)];   // the youngest, so it runs after the app's own
    [tb.link addToRunLoop:NSRunLoop.mainRunLoop forMode:NSRunLoopCommonModes];
}

// A landing that the app has now.
static void tb_landed(CFTimeInterval glass, BOOL by_app) {
    tb.since = CACurrentMediaTime();
    tb.landed = tb_touched(glass, tb.since);
    tb.by_app = by_app;
    tb.beaten = tb.moves = NO;
    if (!tb.stand_in.waiting.count) tb.lifted = 0;
    if (by_app) tb_link();
    tb_set_timer();
}

static void tb_stand_in(NSMutableArray *queue, CFTimeInterval glass, BOOL by_app) {
    tb.own = queue;
    tb.stand_in = [FLBeatQueue new];
    tb.stand_in.open = [NSMutableArray array];
    tb.stand_in.waiting = [NSMutableArray array];
    tb.timer = CFRunLoopTimerCreate(NULL, CFAbsoluteTimeGetCurrent() + TB_FRAME, 0.05, 0, 0, tb_ring, NULL);
    tb_landed(glass, by_app);
    for (id event in queue.reverseObjectEnumerator.allObjects) [tb.stand_in insertObject:event atIndex:0];
    [queue removeAllObjects];
    tb_set_queue(tb.stand_in);
    tb.rest = CFRunLoopObserverCreate(NULL, kCFRunLoopBeforeWaiting, true, LONG_MAX, tb_rest, NULL);
    CFRunLoopAddObserver(CFRunLoopGetMain(), tb.rest, kCFRunLoopCommonModes);
    CFRunLoopAddTimer(CFRunLoopGetMain(), tb.timer, kCFRunLoopCommonModes);
}

static void tb_send(id self, SEL _cmd, UIEvent *event) {
    tb.send(self, _cmd, event);
    if (event.type != UIEventTypeTouches) return;
    BOOL landed = NO, by_app = NO;
    CFTimeInterval glass = 0;
    for (UITouch *touch in event.allTouches) {
        CGPoint at = [touch locationInView:nil];
        if (touch.phase == UITouchPhaseMoved && hypot(at.x - tb.from.x, at.y - tb.from.y) > TB_SLOP) tb.moves = YES;
        if (touch.phase != UITouchPhaseBegan) continue;
        landed = YES;
        tb.from = at;
        glass = MAX(glass, touch.timestamp);
        by_app = by_app || tb_read_by_app(touch);
    }
    if (!landed) return;
    if (tb.stand_in) { tb_landed(glass, by_app || tb.by_app); return; }   // the next tap, or another finger
    id environment = tb_environment();
    NSMutableArray *queue = [environment respondsToSelector:NSSelectorFromString(@"setEventQueue:")] ? tb_part(environment, "_eventQueue") : nil;
    if (queue) tb_stand_in(queue, glass, by_app);
}

static void tb_start(void) {
    const char *asked = getenv("FROSTLINE_TOUCH_BEAT");
    if (asked && !strcmp(asked, "0")) return;
    Method send = class_getInstanceMethod(UIApplication.class, @selector(sendEvent:));
    tb.type = (uint32_t (*)(TBEvent))dlsym(RTLD_DEFAULT, "IOHIDEventGetType");
    tb.children = (CFArrayRef (*)(TBEvent))dlsym(RTLD_DEFAULT, "IOHIDEventGetChildren");
    tb.stamp = (uint64_t (*)(TBEvent))dlsym(RTLD_DEFAULT, "IOHIDEventGetTimeStamp");
    tb.integer = (long (*)(TBEvent, uint32_t))dlsym(RTLD_DEFAULT, "IOHIDEventGetIntegerValue");
    if (send && tb.type && tb.children && tb.integer && tb.stamp) tb.send = (void (*)(id, SEL, UIEvent *))method_setImplementation(send, (IMP)tb_send);
    else fprintf(stderr, "frostline-touch beat unavailable\n");
}
#endif
