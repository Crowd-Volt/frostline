// A finger that came down and went up while the app was busy is down for one picture.
//
// UIKit hands all waiting events to the app in one go. If the app's main thread was busy for longer than a tap lasts (a test's tap holds the
// finger down for 50 ms), landing and lift come right after each other. An app of controls and gestures does not mind. A game does: its
// engine collects what the finger did and looks at it once a picture, so a button is pressed and released in the same look, and engines then
// leave it pressed or miss it. MEASURED with an app that reads the finger once a picture, under Apple's own test: with pictures of 100 and
// 300 ms its button stayed pressed after 10 of 10 taps, with pictures of 0 ms after none. A phone without a graphics card needs such times
// for a game that takes a few ms on a Mac.
//
// So: when a landing went to a view that the app reads by itself (no control or gesture of UIKit's, or an engine's own), another queue stands in for
// UIKit's until the app has had a picture. It hands on what comes, up to the first lift: that one waits, and what comes after it too, in
// their order. A finger is down for longer than a picture of an app that keeps up, so such an app never waits for a lift.
//
// FROSTLINE_TOUCH_BEAT=0 for the app = off.
#ifndef FL_TOUCH_BEAT_H
#define FL_TOUCH_BEAT_H
#import <QuartzCore/QuartzCore.h>
#import <UIKit/UIKit.h>
#include <dlfcn.h>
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
    uint32_t (*type)(TBEvent);
    CFArrayRef (*children)(TBEvent);
    long (*integer)(TBEvent, uint32_t);
    NSMutableArray *own;     // UIKit's queue, empty, while the other stands in
    FLBeatQueue *stand_in;
    CFTimeInterval since;    // the landing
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

@implementation FLBeatQueue
- (NSUInteger)count { return _open.count; }
- (id)objectAtIndex:(NSUInteger)place { return _open[place]; }
- (void)insertObject:(id)event atIndex:(NSUInteger)place {
    if (place == 0 && (_waiting.count || tb_lifts(event))) [_waiting insertObject:event atIndex:0];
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

// The app had its picture: UIKit's own queue comes back, with what waited behind what was handed on.
static void tb_over(void) {
    CFRunLoopObserverInvalidate(tb.rest);
    CFRelease(tb.rest);
    tb.rest = NULL;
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
        if (tb.beaten) tb_over();   // a second beat, and no rest between: an app that turns the run loop by itself with a limit of 0 never rests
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
    if (tb.beaten || CACurrentMediaTime() - tb.since >= 0.1) tb_over();
}

static void tb_stand_in(NSMutableArray *queue) {
    tb.own = queue;
    tb.stand_in = [FLBeatQueue new];
    tb.stand_in.open = [NSMutableArray array];
    tb.stand_in.waiting = [NSMutableArray array];
    for (id event in queue.reverseObjectEnumerator.allObjects) [tb.stand_in insertObject:event atIndex:0];
    [queue removeAllObjects];
    tb_set_queue(tb.stand_in);
    tb.since = CACurrentMediaTime();
    tb.beaten = NO;
    tb.rest = CFRunLoopObserverCreate(NULL, kCFRunLoopBeforeWaiting, true, LONG_MAX, tb_rest, NULL);
    CFRunLoopAddObserver(CFRunLoopGetMain(), tb.rest, kCFRunLoopCommonModes);
    if (tb.link) return;
    tb.link = [CADisplayLink displayLinkWithTarget:FLTouchBeat.class selector:@selector(beat:)];   // the youngest, so it runs after the app's own
    [tb.link addToRunLoop:NSRunLoop.mainRunLoop forMode:NSRunLoopCommonModes];
}

static void tb_send(id self, SEL _cmd, UIEvent *event) {
    tb.send(self, _cmd, event);
    if (tb.stand_in || event.type != UIEventTypeTouches) return;
    BOOL landed = NO;
    for (UITouch *touch in event.allTouches) landed = landed || (touch.phase == UITouchPhaseBegan && tb_read_by_app(touch));
    id environment = landed ? tb_environment() : nil;
    NSMutableArray *queue = [environment respondsToSelector:NSSelectorFromString(@"setEventQueue:")] ? tb_part(environment, "_eventQueue") : nil;
    if (queue) tb_stand_in(queue);
}

static void tb_start(void) {
    const char *asked = getenv("FROSTLINE_TOUCH_BEAT");
    if (asked && !strcmp(asked, "0")) return;
    Method send = class_getInstanceMethod(UIApplication.class, @selector(sendEvent:));
    tb.type = (uint32_t (*)(TBEvent))dlsym(RTLD_DEFAULT, "IOHIDEventGetType");
    tb.children = (CFArrayRef (*)(TBEvent))dlsym(RTLD_DEFAULT, "IOHIDEventGetChildren");
    tb.integer = (long (*)(TBEvent, uint32_t))dlsym(RTLD_DEFAULT, "IOHIDEventGetIntegerValue");
    if (send && tb.type && tb.children && tb.integer) tb.send = (void (*)(id, SEL, UIEvent *))method_setImplementation(send, (IMP)tb_send);
    else fprintf(stderr, "frostline-touch beat unavailable\n");
}
#endif
