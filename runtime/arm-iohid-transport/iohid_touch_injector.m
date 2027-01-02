#import "iohid_touch_injector.h"

#import <CoreFoundation/CoreFoundation.h>
#import <CoreGraphics/CoreGraphics.h>
#import <Foundation/Foundation.h>
#import <objc/runtime.h>

#include <errno.h>
#include <math.h>
#include <limits.h>
#include <fcntl.h>
#include <notify.h>
#include <sys/stat.h>
#include <mach/mach_time.h>
#include <pthread.h>
#include <stdarg.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <poll.h>
#include <dlfcn.h>
#include <objc/message.h>
#include <objc/runtime.h>
#include "../arm-display/screen_geometry.h"
#include "plan_claim.h"
#include "touch_log.h"
#include "iohid_ring.h"
#include "person_keys.h"

typedef struct __IOHIDEvent *CVTouchEventRef;
extern CVTouchEventRef IOHIDEventCreateDigitizerEvent(const void *, uint64_t,
    uint32_t, uint32_t, uint32_t, uint32_t, uint32_t, double, double, double,
    double, double, uint32_t, uint32_t, uint32_t);
extern CVTouchEventRef IOHIDEventCreateDigitizerFingerEventWithQuality(const void *, uint64_t,
    uint32_t, uint32_t, uint32_t, double, double, double, double, double,
    double, double, double, double, double, uint32_t, uint32_t, uint32_t);
extern CVTouchEventRef IOHIDEventCreateDigitizerFingerEvent(const void *, uint64_t,
    uint32_t, uint32_t, uint32_t, double, double, double, double, double, uint32_t, uint32_t, uint32_t);
extern void IOHIDEventSetFloatValue(CVTouchEventRef, uint32_t, double);
extern CVTouchEventRef IOHIDEventCreateKeyboardEvent(const void *, uint64_t,
    uint32_t, uint32_t, Boolean, uint32_t);
extern void IOHIDEventAppendEvent(CVTouchEventRef, CVTouchEventRef, uint32_t);
extern void IOHIDEventSetIntegerValue(CVTouchEventRef, uint32_t, int64_t);
extern void IOHIDEventSetTimeStamp(CVTouchEventRef, uint64_t);
extern void IOHIDEventSetSenderID(CVTouchEventRef, uint64_t);
typedef void (*CVSetDigitizerAttributes)(CVTouchEventRef, id);

@protocol CVTouchTokenFactory
+ (id)tokenForIdentifierOfCAContext:(uint32_t)context;
@end
@protocol CVTouchDisplayFactory
+ (id)builtinDisplay;
@end
@protocol CVTouchDigitizerAttributes
- (void)setToken:(id)value;
- (void)setSource:(int32_t)value;
- (void)setDisplay:(id)value;
- (void)setOptions:(uint16_t)value;
- (void)setPathAttributes:(id)value;
- (void)setInitialTouchTimestamp:(double)value;
- (void)setTouchStreamIdentifier:(uint8_t)value;
- (void)setSystemGesturesPossible:(BOOL)value;
- (void)setSystemGestureStateChange:(BOOL)value;
- (void)setMaximumForce:(float)value;
- (void)setDigitizerSurfaceSize:(CGSize)value;
@end
@protocol CVTouchPathAttributes
- (void)setPathIndex:(int64_t)value;
- (void)setTouchIdentifier:(uint32_t)value;
- (void)setUserIdentifier:(uint32_t)value;
- (void)setLocus:(uint8_t)value;
- (void)setHitTestLocation:(CGPoint)value;
- (void)setPreciseLocation:(CGPoint)value;
@end

/* A plan file is a bounded, fully framed sequence of input steps. It replaces
 * the single fixed down/up request: a swipe is one down, N moves and one up,
 * published through the same genuine IOHID queue path with realistic spacing.
 * Files are consumed in order plan-1, plan-2, ... so the observer can capture a
 * stable frame between gestures. */
enum {
    CV_PLAN_MAGIC = 0x4652504c,   /* "FRPL" */
    CV_PLAN_VERSION = 2,
    CV_PLAN_MAX_STEPS = 8192,   /* lab 3 v122 (L3-0434): was 512; 60 s of 8 ms moves fit (the plan is heap-allocated: 256 KiB) */
    CV_PLAN_POLL_MS = 8,     /* reliability: no plan-count cap and no give-up; canon4.5: 25 ms (was 100); lab 4 L4-0096: 8 ms idle */
    CV_PLAN_POLL_ACTIVE_MS = 2,      /* lab 4 L4-0096: for CV_PLAN_ACTIVE_MS after a plan (gestures come in bursts) */
    CV_PLAN_ACTIVE_MS = 3000,
    CV_PLAN_PARTIAL_RETRY_MS = 200,  /* lab 4 L4-0096: a plan file still being written is re-read for up to 200 ms */
};
enum {
    CV_STEP_DOWN = 1,
    CV_STEP_MOVE = 2,
    CV_STEP_UP = 3,
    CV_STEP_SLEEP = 4,
    CV_STEP_KEY_DOWN = 5,
    CV_STEP_KEY_UP = 6,
    /* lab 2 glass phase N: multi-finger touch. A TOUCH_FRAME step (arg = n, 1..CV_MAX_FINGERS; delay_ms after the frame) is
     * followed by n FINGER steps (x, y; arg = finger slot 0..CV_MAX_FINGERS-1; reserved = phase 0 down, 1 move, 2 up,
     * 3 stationary). The frame is published as ONE digitizer hand event with one finger child per finger (every finger in
     * contact is in every frame, as on a device), so UIKit sees n simultaneous UITouches (pinch, rotate, two-finger pan). */
    CV_STEP_TOUCH_FRAME = 7,
    CV_STEP_FINGER = 8,
    /* lab 2 C170: the device's orientation (`frostline rotate`): arg = UIDeviceOrientation 1..6, the plan's only step. Written to
     * FRAMES/device-orientation; the FrontBoard host (host_scene.m) turns the app's scene to follow. FROSTLINE_DEVICE_ORIENTATION=0:
     * refused (EPERM). */
    CV_STEP_DEVICE_ORIENTATION = 9,
    /* lab 2 t134: the device's appearance (`frostline appearance`): arg = 1 light / 2 dark, the plan's only step. Written to
     * FRAMES/appearance; the FrontBoard host (host_scene.m) updates every scene's userInterfaceStyle. */
    CV_STEP_APPEARANCE = 10,
};
enum { CV_MAX_FINGERS = 5 };
struct cv_plan_header {
    uint32_t magic, version, context_id, step_count;
};
struct cv_plan_step {
    uint32_t kind, delay_ms;
    double x, y;
    uint32_t arg, reserved;
};
struct cv_plan {
    struct cv_plan_header header;
    struct cv_plan_step steps[CV_PLAN_MAX_STEPS];
};

struct injector {
    struct cv_iohid_transport *transport;
    int (*read_live_lease)(void *, audit_token_t *, uint64_t *);
    void *lease_context;
    void (*record_json)(void *, const char *, size_t);
    void *record_context;
};

static void record(struct injector *i, const char *format, ...) __attribute__((format(printf, 2, 3)));
static void record(struct injector *i, const char *format, ...) {
    if (!i->record_json) return;
    char line[1536];
    va_list args;
    va_start(args, format);
    int length = vsnprintf(line, sizeof(line), format, args);
    va_end(args);
    if (length > 0 && (size_t)length < sizeof(line))
        i->record_json(i->record_context, line, (size_t)length);
}

static BOOL signature(Class cls, SEL selector, const char *encoding, BOOL factory) {
    Method method = cls ? (factory ? class_getClassMethod(cls, selector) :
                           class_getInstanceMethod(cls, selector)) : NULL;
    const char *actual = method ? method_getTypeEncoding(method) : NULL;
    return actual && !strcmp(actual, encoding);
}

/* lab 2 C90: a scene granted a non-portrait launch orientation (FROSTLINE_SCENE_INTERFACE_ORIENTATION 2..4, the FrontBoard
 * host's) is drawn rotated onto the portrait display. Plans stay in display points (screenshots, tap X Y); UIKit hit-tests
 * a touch in its scene's own space (MEASURED lab 2 t38: a display-space tap on a LandscapeRight scene reached UIKit at
 * (0,0) with no window), so the app's touches are mapped into the scene, as backboardd maps a touch into the touched
 * context. Portrait (1): identity. Routed plans (a hosted view service's own scene) are not mapped. */
/* lab 2 C98: the FrontBoard host publishes the scene's orientation after a runtime rotation (host_scene.m); same weak
 * definition there, one object after linking. 0 = not rotated: the launch orientation. */
__attribute__((weak)) _Atomic long cv_live_scene_orientation = 0;
static long scene_orientation(void) {
    long live = atomic_load(&cv_live_scene_orientation);
    if (live >= 1 && live <= 4) return live;
    static long o;
    if (!o) {
        const char *e = getenv("FROSTLINE_SCENE_INTERFACE_ORIENTATION");
        o = (e && e[0] >= '1' && e[0] <= '4' && !e[1]) ? e[0] - '0' : 1;
    }
    return o;
}
static void display_to_scene(double *x, double *y) {
    fl_display_to_scene(scene_orientation(), x, y);   /* C98/C90 (screen_geometry.h) */
}
/* Wave 3 P0 (#1204 review): the pid whose scene the live orientation rotates (DisplayHost's selected foreground scene, display.c);
 * 0 when unknown. Only that pid's contexts hit-test in the rotated scene's space. */
__attribute__((weak)) long cv_display_scene_foreground_pid(void);
/* #1752 follow-up: 1 when DisplayHost hosts the context on its unrotated panel (the keyboard window); genuine_ca_output.m, found
 * at run time as display.c finds cv_gca_hit_test (0 when it is not loaded). Injector thread, under decoded_input_lock. */
static int context_on_unrotated_panel(uint32_t context) {
    static int (*on)(uint32_t);static int looked;
    if(!looked){looked=1;*(void **)&on=dlsym(RTLD_DEFAULT,"cv_gca_context_on_unrotated_panel");}
    return on?on(context):0;
}
/* The window a plan for CONTEXT goes to now (genuine_ca_output.m cv_gca_input_window, found as above): CONTEXT itself, the window the
 * app of PID has instead of it, or 0 when that app has none on the screen. Injector thread. */
static uint32_t input_window(uint32_t context, long pid) {
    static uint32_t (*now)(uint32_t, long);static int looked;
    if(!looked){looked=1;*(void **)&now=dlsym(RTLD_DEFAULT,"cv_gca_input_window");}
    return now?now(context,pid):context;
}
/* whether the window CONTEXT, in which a finger went down, exists no more (genuine_ca_output.m cv_gca_window_gone). Injector thread. */
static int window_gone(uint32_t context) {
    static int (*gone)(uint32_t);static int looked;
    if(!looked){looked=1;*(void **)&gone=dlsym(RTLD_DEFAULT,"cv_gca_window_gone");}
    return gone&&gone(context);
}
/* run_plan's answers when nothing was sent, so that the next plan needs no pause after it: no window can take the plan, or a UI test
 * holds its finger on the screen */
enum { PLAN_NO_WINDOW = -1, PLAN_FINGER_DOWN = -2 };

/* lab 2 C107: the window server's hit-test security analysis on every touch path, as backboardd attaches it
 * (BKSHIDEventDigitizerPathAttributes.securityAnalysis, built from CA's kCAWindowServerHitTestSecurityAnalysis* result). iOS 26's
 * UIKit (feature UIKit/suppress_inauthentic_touches) gives a touch in a view service that requires authentic touches
 * (+[_UISTouchAuthenticationVerifier shouldAuthenticateServiceBundleId:]: the document picker,
 * com.apple.DocumentManagerUICore.Service) a _UISTouchAuthenticationRecord; with no analysis it fails the verifier (opacity
 * 0) and _AddTouchToEventAndDetermineIfNeedsCancel cancels the touch before -sendEvent: (MEASURED lab 2 t49: record
 * "securityAnalysis: <nil>" -> shouldAllowEvents 0, touch Began -> Cancelled in the same event, no tab ever switched; only
 * views that accept inauthentic touches, such as _UIButtonBarButton, worked). The touched content is what our hit test
 * found on top (cv_gca_hit_test), so the analysis says what the window server would: opaque, not occluded, no insecure
 * filter, identity transform. FROSTLINE_TOUCH_SECURITY_ANALYSIS=0 (LINUX_DISPLAY_TOUCH_SECURITY_ANALYSIS=0) = none, as before. */
struct cv_transform3d { double m[16]; };
static id cv_touch_security_analysis(void) {
    static id analysis; static dispatch_once_t once;
    dispatch_once(&once, ^{
        const char *off = getenv("LINUX_DISPLAY_TOUCH_SECURITY_ANALYSIS");
        if (off && !strcmp(off, "0")) return;
        Class cls = NSClassFromString(@"BKSWindowServerHitTestSecurityAnalysis");
        Class mutableCls = NSClassFromString(@"BKSMutableWindowServerHitTestSecurityAnalysis");
        if (!cls || !mutableCls || !signature(cls, @selector(build:), "@24@0:8@?16", YES) ||
            !signature(mutableCls, sel_registerName("setCumulativeOpacity:"), "v20@0:8f16", NO) ||
            !signature(mutableCls, sel_registerName("setOcclusionPercentage:"), "v20@0:8f16", NO) ||
            !signature(mutableCls, sel_registerName("setOcclusionType:"), "v24@0:8q16", NO) ||
            !signature(mutableCls, sel_registerName("setOcclusionMask:"), "v20@0:8I16", NO) ||
            !signature(mutableCls, sel_registerName("setHasInsecureFilter:"), "v20@0:8B16", NO) ||
            !signature(mutableCls, sel_registerName("setParentsHaveInsecureLayerProperties:"), "v20@0:8B16", NO) ||
            !signature(mutableCls, sel_registerName("setCumulativeLayerTransform:"), "v144@0:8{CATransform3D=dddddddddddddddd}16", NO)) {
            fprintf(stderr, "frostline-touch-security-analysis unavailable\n");
            return;
        }
        @try {
            analysis = ((id (*)(id, SEL, void (^)(id)))objc_msgSend)((id)cls, @selector(build:), ^(id m) {
                struct cv_transform3d identity = {{1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1}};
                ((void (*)(id, SEL, float))objc_msgSend)(m, sel_registerName("setCumulativeOpacity:"), 1.0f);
                ((void (*)(id, SEL, float))objc_msgSend)(m, sel_registerName("setOcclusionPercentage:"), 0.0f);
                ((void (*)(id, SEL, long long))objc_msgSend)(m, sel_registerName("setOcclusionType:"), 0);
                ((void (*)(id, SEL, unsigned))objc_msgSend)(m, sel_registerName("setOcclusionMask:"), 0);
                ((void (*)(id, SEL, BOOL))objc_msgSend)(m, sel_registerName("setHasInsecureFilter:"), NO);
                ((void (*)(id, SEL, BOOL))objc_msgSend)(m, sel_registerName("setParentsHaveInsecureLayerProperties:"), NO);
                ((void (*)(id, SEL, struct cv_transform3d))objc_msgSend)(m, sel_registerName("setCumulativeLayerTransform:"), identity);
            });
        } @catch (NSException *exception) {
            analysis = nil;
        }
        fprintf(stderr, "frostline-touch-security-analysis %s\n", analysis ? "attached" : "build-failed");
    });
    return analysis;
}
static void cv_path_set_security_analysis(id path) {
    id analysis = cv_touch_security_analysis();
    if (analysis && [path respondsToSelector:sel_registerName("setSecurityAnalysis:")])
        ((void (*)(id, SEL, id))objc_msgSend)(path, sel_registerName("setSecurityAnalysis:"), analysis);
}

static id attributes(uint32_t context, double x, double y, double initial_seconds, char *stage, size_t capacity) {
    Class attrsClass = NSClassFromString(@"BKSHIDEventDigitizerAttributes");
    Class pathClass = NSClassFromString(@"BKSHIDEventDigitizerPathAttributes");
    Class tokenClass = NSClassFromString(@"BKSHIDEventDeferringToken");
    Class displayClass = NSClassFromString(@"BKSHIDEventDisplay");
    if (!attrsClass || !pathClass || !tokenClass || !displayClass ||
        !signature(tokenClass, @selector(tokenForIdentifierOfCAContext:), "@20@0:8I16", YES) ||
        !signature(displayClass, @selector(builtinDisplay), "@16@0:8", YES)) {
        snprintf(stage, capacity, "bks-classes-or-factories");
        return nil;
    }
    @try {
        id<CVTouchDigitizerAttributes> attrs = [[attrsClass alloc] init];
        id<CVTouchPathAttributes> path = [[pathClass alloc] init];
        id token = [(id<CVTouchTokenFactory>)tokenClass tokenForIdentifierOfCAContext:context];
        id display = [(id<CVTouchDisplayFactory>)displayClass builtinDisplay];
        if (!attrs || !path || !token || !display) {
            snprintf(stage, capacity, "bks-object-allocation");
            return nil;
        }
        [attrs setToken:token];
        [attrs setSource:0];
        [attrs setDisplay:display];
        [attrs setOptions:0];
        /* lab 2 C107: UIKit (__UITouchSetBasicTouchPropertiesFromEvent) takes the path whose pathIndex equals the finger
         * child's digitizer index (make_touch: 2), and from it the touch identifier, authentication message and security
         * analysis; with 0 no path matched (MEASURED t49: the analysis never reached the touch). make_multitouch already
         * matches (2 + slot). FROSTLINE_TOUCH_SECURITY_ANALYSIS=0 keeps 0/1 as before. */
        BOOL matched = cv_touch_security_analysis() != nil;
        [path setPathIndex:matched ? 2 : 0];
        [path setTouchIdentifier:matched ? 2 : 1];
        [path setUserIdentifier:1];
        [path setLocus:0];
        [path setHitTestLocation:CGPointMake(x, y)];
        [path setPreciseLocation:CGPointMake(x, y)];
        cv_path_set_security_analysis(path);   /* lab 2 C107 */
        [attrs setPathAttributes:@[path]];
        [attrs setInitialTouchTimestamp:initial_seconds];
        [attrs setTouchStreamIdentifier:1];
        [attrs setSystemGesturesPossible:NO];
        [attrs setSystemGestureStateChange:NO];
        [attrs setMaximumForce:1.0f];
        [attrs setDigitizerSurfaceSize:scene_orientation() >= 3 ? CGSizeMake(FL_SCREEN_PT_H, FL_SCREEN_PT_W) :
                                                                 CGSizeMake(FL_SCREEN_PT_W, FL_SCREEN_PT_H)];   /* C90 */
        snprintf(stage, capacity, "attached");
        return attrs;
    } @catch (NSException *exception) {
        snprintf(stage, capacity, "bks-exception-%s", exception.name.UTF8String ?: "unknown");
        return nil;
    }
}

/* lab 2 C157: the finger's contact shape. Apple's own synthetic touches (Recap's RCPSyntheticEventStream, which testmanagerd
 * uses for every XCUIElement/XCUICoordinate tap) create IOHIDEventCreateDigitizerFingerEvent and then set only
 * kIOHIDEventFieldDigitizerMajorRadius, default 0.027 (-defaultRadius, transducer type 2; minor radius, quality and density stay 0;
 * VERIFIED in the 23F77 Recap image). Frostline's finger had minor 5 / major 7 / quality 1 / density 1, which UIKit reports as a
 * 20 pt contact; SwiftUI then reached a second control and the list row won where the simulator's tap hit "Add" (Fruitties K6,
 * MEASURED t57). LINUX_DISPLAY_TOUCH_FINGER=legacy restores the old shape. */
#define CV_FIELD_DIGITIZER_MAJOR_RADIUS ((11u << 16) | 20u)
#define CV_RECAP_DEFAULT_RADIUS 0.027
static int legacy_finger(void) {
    static int cached = -1;
    if (cached < 0) { const char *e = getenv("LINUX_DISPLAY_TOUCH_FINGER"); cached = e && !strcmp(e, "legacy"); }
    return cached;
}
static CVTouchEventRef make_finger(uint64_t ticks, uint32_t index, uint32_t mask, double x, double y, BOOL active, double major) {
    if (legacy_finger())
        return IOHIDEventCreateDigitizerFingerEventWithQuality(NULL, ticks, index, index, mask, x, y, 0, active ? 0.5 : 0, 0,
                                                               5, 7, 1, 1, 0, active, active, 0);
    CVTouchEventRef finger = IOHIDEventCreateDigitizerFingerEvent(NULL, ticks, index, index, mask, x, y, 0, active ? 0.5 : 0, 0,
                                                                  active, active, 0);
    if (finger) IOHIDEventSetFloatValue(finger, CV_FIELD_DIGITIZER_MAJOR_RADIUS,
                                        isfinite(major) && major >= 0 ? major : CV_RECAP_DEFAULT_RADIUS);
    return finger;
}
/* phase: 0 down, 1 move, 2 up. A move keeps the touch in range and touching, so
 * UIKit sees it as the same touch at a new location (UITouchPhaseMoved). */
static CVTouchEventRef make_touch(uint32_t context, double x, double y, int phase,
                                  uint64_t ticks, double initial_seconds, uint64_t sender_id,
                                  char *attribute_stage, size_t attribute_stage_capacity, double major, uint32_t extra_mask) {
    BOOL active = phase != 2;
    /* A move marks only the position (kIOHIDDigitizerEventPosition); range and
     * touch are unchanged, so their bits must not be set. Down keeps the
     * previously qualified Range|Touch|Identity mask, up keeps the
     * Range|Touch|Position|Identity mask that ends the touch. */
    uint32_t mask = (phase == 0 ? 0x23 : (phase == 1 ? 0x04 : 0x27)) | extra_mask;
    CVTouchEventRef hand = IOHIDEventCreateDigitizerEvent(NULL, ticks, 3, 1, 1, mask, 0,
        x, y, 0, active ? 0.5 : 0, 0, active, active, 0);
    /* pathIndex 2: the value every lab flow (lab 3 flow35-53, canon1-14; lab 2 r/s/agent; main lab
     * k/f runs) validated. The working tree's 0 ("raw digitizer index") has no run behind it. */
    CVTouchEventRef finger = make_finger(ticks, 2, mask, x, y, active, major);
    if (!hand || !finger) {
        if (finger) CFRelease(finger);
        if (hand) CFRelease(hand);
        snprintf(attribute_stage, attribute_stage_capacity, "iohid-constructor");
        return NULL;
    }
    IOHIDEventSetTimeStamp(hand, ticks);
    IOHIDEventSetTimeStamp(finger, ticks);
    IOHIDEventSetIntegerValue(hand, 0xb0019, 1);
    IOHIDEventSetIntegerValue(finger, 0xb0019, 1);
    IOHIDEventAppendEvent(hand, finger, 0);
    IOHIDEventSetSenderID(hand, sender_id);
    id attrs = attributes(context, x, y, initial_seconds, attribute_stage, attribute_stage_capacity);
    CVSetDigitizerAttributes attach = (CVSetDigitizerAttributes)dlsym(RTLD_DEFAULT,
        "BKSHIDEventSetDigitizerAttributes");
    if (attrs && attach) attach(hand, attrs);
    else if (attrs) snprintf(attribute_stage, attribute_stage_capacity, "bks-attach-export");
    CFRelease(finger);
    return hand;
}

/* lab 2 glass phase N: one multi-finger frame. fingers[i] = {x, y, slot, phase}; phase 0 down, 1 move, 2 up, 3 stationary. The
 * hand (collection) event carries the union of the fingers' change masks and the centroid of the fingers in contact; each finger
 * child has its own index/identity (2 + slot, so the single-finger path's index 2 is slot 0) and its own range/touch, and the
 * BKS digitizer attributes list one path per finger (pathIndex = the finger's index), all with the hit-test location of the
 * finger. edge: the finger's HID edge flags (screen_geometry.h fl_edge_of_touch), on its own event and on the hand's. */
struct cv_finger { double x, y; uint32_t slot, phase, edge; };
static CVTouchEventRef make_multitouch(uint32_t context, const struct cv_finger *fingers, uint32_t n, uint64_t ticks,
                                       double initial_seconds, uint64_t sender_id, char *stage, size_t capacity) {
    uint32_t hand_mask = 0; double cx = 0, cy = 0; int active = 0;
    for (uint32_t i = 0; i < n; ++i) {
        uint32_t ph = fingers[i].phase;
        hand_mask |= (ph == 0 ? 0x23 : ph == 1 ? 0x04 : ph == 2 ? 0x27 : 0) | fingers[i].edge;
        if (ph != 2) { cx += fingers[i].x; cy += fingers[i].y; ++active; }
    }
    if (active) { cx /= active; cy /= active; } else { cx = fingers[0].x; cy = fingers[0].y; }
    CVTouchEventRef hand = IOHIDEventCreateDigitizerEvent(NULL, ticks, 3, 1, 1, hand_mask, 0,
        cx, cy, 0, active ? 0.5 : 0, 0, active > 0, active > 0, 0);
    if (!hand) { snprintf(stage, capacity, "iohid-constructor"); return NULL; }
    IOHIDEventSetTimeStamp(hand, ticks);
    IOHIDEventSetIntegerValue(hand, 0xb0019, 1);
    NSMutableArray *paths = [NSMutableArray array];
    Class pathClass = NSClassFromString(@"BKSHIDEventDigitizerPathAttributes");
    for (uint32_t i = 0; i < n; ++i) {
        uint32_t ph = fingers[i].phase, idx = 2 + fingers[i].slot; BOOL on = ph != 2;
        uint32_t mask = (ph == 0 ? 0x23 : ph == 1 ? 0x04 : ph == 2 ? 0x27 : 0) | fingers[i].edge;
        CVTouchEventRef finger = make_finger(ticks, idx, mask, fingers[i].x, fingers[i].y, on, -1);
        if (!finger) { CFRelease(hand); snprintf(stage, capacity, "iohid-finger-constructor"); return NULL; }
        IOHIDEventSetTimeStamp(finger, ticks);
        IOHIDEventSetIntegerValue(finger, 0xb0019, 1);
        IOHIDEventAppendEvent(hand, finger, 0);
        CFRelease(finger);
        if (pathClass) {
            id<CVTouchPathAttributes> path = [[pathClass alloc] init];
            [path setPathIndex:idx];
            [path setTouchIdentifier:idx];
            [path setUserIdentifier:1];
            [path setLocus:0];
            [path setHitTestLocation:CGPointMake(fingers[i].x, fingers[i].y)];
            [path setPreciseLocation:CGPointMake(fingers[i].x, fingers[i].y)];
            cv_path_set_security_analysis(path);   /* lab 2 C107 */
            [paths addObject:path];
        }
    }
    IOHIDEventSetSenderID(hand, sender_id);
    id attrs = attributes(context, fingers[0].x, fingers[0].y, initial_seconds, stage, capacity);
    if (attrs && paths.count) [(id<CVTouchDigitizerAttributes>)attrs setPathAttributes:paths];
    CVSetDigitizerAttributes attach = (CVSetDigitizerAttributes)dlsym(RTLD_DEFAULT, "BKSHIDEventSetDigitizerAttributes");
    if (attrs && attach) attach(hand, attrs);
    else if (attrs) snprintf(stage, capacity, "bks-attach-export");
    return hand;
}

/* Keyboard events carry the keyboard's own BKSHID attributes: the deferring
 * environment (keyboard) and the scene token, so UIKit can route the key to the
 * focused responder the way the real keyboard path does. */
static CVTouchEventRef keyboard_attributes(CVTouchEventRef event, uint32_t context,
                                          uint64_t ticks, uint64_t sender_id, char *stage, size_t capacity) {
    if (!event) return NULL;
    IOHIDEventSetTimeStamp(event, ticks);
    IOHIDEventSetSenderID(event, sender_id);
    typedef void (*CVSetKeyboardAttributes)(CVTouchEventRef, id);
    typedef void (*CVSetAttributes)(CVTouchEventRef, id);
    Class attrsClass = NSClassFromString(@"BKSHIDEventKeyboardAttributes");
    Class envClass = NSClassFromString(@"BKSHIDEventDeferringEnvironment");
    Class tokenClass = NSClassFromString(@"BKSHIDEventDeferringToken");
    CVSetKeyboardAttributes set_keyboard = (CVSetKeyboardAttributes)dlsym(RTLD_DEFAULT, "BKSHIDEventSetKeyboardAttributes");
    CVSetAttributes set_attributes = (CVSetAttributes)dlsym(RTLD_DEFAULT, "BKSHIDEventSetAttributes");
    snprintf(stage, capacity, "no-bks");
    if (!attrsClass || !set_keyboard) return event;
    @try {
        id attrs = [[attrsClass alloc] init];
        if (!attrs) { snprintf(stage, capacity, "no-attrs"); return event; }
        if (tokenClass && context && [attrs respondsToSelector:@selector(setToken:)]) {
            id token = ((id (*)(id, SEL, uint32_t))objc_msgSend)((id)tokenClass,
                @selector(tokenForIdentifierOfCAContext:), context);
            if (token) ((void (*)(id, SEL, id))objc_msgSend)(attrs, @selector(setToken:), token);
        }
        id environment = nil;
        if (envClass && [envClass respondsToSelector:@selector(keyboardEnvironment)])
            environment = ((id (*)(id, SEL))objc_msgSend)((id)envClass, @selector(keyboardEnvironment));
        if (environment && [attrs respondsToSelector:@selector(setEnvironment:)])
            ((void (*)(id, SEL, id))objc_msgSend)(attrs, @selector(setEnvironment:), environment);
        if ([attrs respondsToSelector:@selector(setSource:)])
            ((void (*)(id, SEL, int32_t))objc_msgSend)(attrs, @selector(setSource:), 0);
        if ([attrs respondsToSelector:@selector(setOptions:)])
            ((void (*)(id, SEL, uint16_t))objc_msgSend)(attrs, @selector(setOptions:), 0);
        set_keyboard(event, attrs);
        if (set_attributes) set_attributes(event, attrs);
        snprintf(stage, capacity, "keyboard-attached%s", environment ? "-env" : "");
        /* no CFRelease(attrs): this file is ARC (-fobjc-arc), which already releases it; the extra
         * release left the event holding a freed attrs object and crashed CFRelease(event) in
         * run_plan after publish (flow35/flow36, DisplayHost, signal 11). */
    } @catch (NSException *exception) {
        snprintf(stage, capacity, "keyboard-bks-exception");
    }
    return event;
}

static CVTouchEventRef make_key(uint32_t context, uint32_t usage_page, uint32_t usage, BOOL down,
                                uint64_t ticks, uint64_t sender_id, char *stage, size_t capacity) {
    return keyboard_attributes(IOHIDEventCreateKeyboardEvent(NULL, ticks, usage_page, usage, down, 0),
                               context, ticks, sender_id, stage, capacity);
}


/* L4 t86: rename of the same .bin is the admission/cancellation linearization point.
 * A claimed plan runs completely; cancellation never interrupts HID steps. */
#ifndef CV_PLAN_DIR
#define CV_PLAN_DIR "/frames"
#endif
/* plan_claim.h: the probes as Linux syscalls relative to a held CV_PLAN_DIR descriptor (a Darling path miss re-reads the whole
 * directory). Set up once, on the injector thread (the only caller); any failure, or FROSTLINE_PLAN_NATIVE=0, keeps the path calls. */
static cv_plan_sys_fn plan_sys;
static int plan_dirfd = -2;   /* -2 not tried, -1 path calls */
static int plan_native_ready(void) {
    if (plan_dirfd != -2) return plan_dirfd >= 0;
    plan_dirfd = -1;
    const char *off = getenv("FROSTLINE_PLAN_NATIVE");
    if (off && !strcmp(off, "0")) return 0;
    plan_sys = (cv_plan_sys_fn)dlsym(RTLD_DEFAULT, "__linux_syscall");
    int fd = plan_sys ? open(CV_PLAN_DIR, O_RDONLY | O_DIRECTORY | O_CLOEXEC) : -1;
    /* the syscalls answer on this kernel and the directory does not case-fold (plan_claim.h CONTRACT) */
    if (fd >= 0 && cv_plan_present(plan_sys, fd, ".") == 1 && cv_plan_dir_usable(plan_sys, fd)) plan_dirfd = fd;
    else if (fd >= 0) close(fd);
    fprintf(stderr, "frostline-plan-claim native=%d\n", plan_dirfd >= 0);
    return plan_dirfd >= 0;
}

static int claim_plan(int index) {
    if (index < 1 || index > INT_MAX - 1) return EINVAL;
    char queued[160], taken[160], cancelled[160];
    snprintf(queued, sizeof(queued), CV_PLAN_DIR "/frostline-input-plan-%d.bin", index);
    snprintf(taken, sizeof(taken), CV_PLAN_DIR "/frostline-input-plan-%d.taken", index);
    snprintf(cancelled, sizeof(cancelled), CV_PLAN_DIR "/frostline-input-plan-%d.cancel", index);
    if (access(cancelled, F_OK) == 0) return ECANCELED;
    if (access(taken, F_OK) == 0) return 0; /* retry a partial CLI publication */
    if (rename(queued, taken) == 0) return 0;
    int error = errno;
    if (error == ENOENT && access(cancelled, F_OK) == 0) return ECANCELED;
    return error;
}

/* plan_claim.h first (one Linux syscall per probe); its "no answer" falls back to claim_plan's path calls */
static int claim_plan_fast(int index) {
    if (index >= 1 && index <= INT_MAX - 1 && plan_native_ready()) {
        int native = cv_plan_claim_native(plan_sys, plan_dirfd, index);
        if (native >= 0) return native;
    }
    return claim_plan(index);
}

/* Reads /frames/frostline-input-plan-<plan>.bin exactly once. */
static int read_plan(int plan, struct cv_plan *out) {
    if (!out || plan < 1) return EINVAL;
    int admission = claim_plan_fast(plan);
    if (admission) return admission;
    char path[160];
    snprintf(path, sizeof(path), CV_PLAN_DIR "/frostline-input-plan-%d.taken", plan);
    /* the claim never followed a link; neither does the read, and a FIFO must not block the injector: only a regular file is a plan */
    int fd = open(path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK);
    if (fd < 0) return errno;
    struct stat st;
    if (fstat(fd, &st) || !S_ISREG(st.st_mode)) { close(fd); return EINVAL; }
    size_t want = sizeof(struct cv_plan_header);
    size_t offset = 0;
    while (offset < want) {
        ssize_t count = read(fd, (char *)out + offset, want - offset);
        if (count < 0 && errno == EINTR) continue;
        if (count <= 0) { close(fd); return count == 0 ? EAGAIN : EIO; }   /* L4-0096: EOF = the writer is not done yet */
        offset += (size_t)count;
    }
    if (out->header.magic != CV_PLAN_MAGIC || out->header.version != CV_PLAN_VERSION ||
        !out->header.context_id || out->header.step_count > CV_PLAN_MAX_STEPS) {
        close(fd);
        return EINVAL;
    }
    size_t steps = sizeof(struct cv_plan_step) * (size_t)out->header.step_count;
    offset = 0;
    while (offset < steps) {
        ssize_t count = read(fd, (char *)out->steps + offset, steps - offset);
        if (count < 0 && errno == EINTR) continue;
        if (count <= 0) { close(fd); return count == 0 ? EAGAIN : EIO; }   /* L4-0096: EOF = the writer is not done yet */
        offset += (size_t)count;
    }
    char extra;
    ssize_t trailing = read(fd, &extra, 1);
    int close_error = close(fd) ? errno : 0;
    if (trailing != 0 || close_error) return trailing < 0 ? errno : (close_error ?: EBADMSG);
    for (uint32_t k = 0; k < out->header.step_count; ++k) {
        struct cv_plan_step *s = &out->steps[k];
        if (s->kind == CV_STEP_APPEARANCE) {   /* lab 2 t134: alone, 1 or 2 */
            if (out->header.step_count != 1 || s->arg < 1 || s->arg > 2) return EINVAL;
            continue;
        }
        if (s->kind == CV_STEP_DEVICE_ORIENTATION) {   /* lab 2 C170: alone, 1..6 */
            if (out->header.step_count != 1 || s->arg < 1 || s->arg > 6) return EINVAL;
            continue;
        }
        if (s->kind < CV_STEP_DOWN || s->kind > CV_STEP_FINGER) return EINVAL;
        if ((s->kind == CV_STEP_DOWN || s->kind == CV_STEP_MOVE || s->kind == CV_STEP_UP || s->kind == CV_STEP_FINGER) &&
            (s->x < 0 || s->x >= FL_SCREEN_PT_W || s->y < 0 || s->y >= FL_SCREEN_PT_H)) return EINVAL;
        if (s->kind == CV_STEP_TOUCH_FRAME) {   /* exactly arg FINGER steps follow, distinct slots, valid phases */
            if (s->arg < 1 || s->arg > CV_MAX_FINGERS || k + s->arg >= out->header.step_count) return EINVAL;
            unsigned seen = 0;
            for (uint32_t j = 1; j <= s->arg; ++j) {
                const struct cv_plan_step *f = &out->steps[k + j];
                if (f->kind != CV_STEP_FINGER || f->arg >= CV_MAX_FINGERS || f->reserved > 3 || (seen & (1u << f->arg))) return EINVAL;
                seen |= 1u << f->arg;
            }
        } else if (s->kind == CV_STEP_FINGER && (k == 0 || (out->steps[k - 1].kind != CV_STEP_TOUCH_FRAME && out->steps[k - 1].kind != CV_STEP_FINGER)))
            return EINVAL;
    }
    return 0;
}

/* a touch that reached the app, for a recording that draws the fingers. The question whether one runs is one probe that reads no folder */
static void touch_seen(unsigned finger, int phase, double x, double y) {
    if (plan_dirfd >= 0 && cv_plan_present(plan_sys, plan_dirfd, FL_TOUCH_LOG) != 1) return;
    fl_touch_log(CV_PLAN_DIR "/" FL_TOUCH_LOG, finger, phase, x, y);
}

__attribute__((unused)) static void sleep_ms(uint32_t ms) {
    if (!ms) return;
    if (ms >= 1000) sleep(ms / 1000);
    usleep((useconds_t)((ms % 1000) * 1000));
}

/* Lab 4 L4-0073: step delays are kept on an absolute schedule. Sleeping delay_ms AFTER building and publishing each
 * event added that work to every step (MEASURED lab 4: a 300 ms swipe plan of 19 x 17 ms steps took 351-366 ms, i.e.
 * touches at ~51 Hz against 60 Hz frames, which repeats a frame every few frames while dragging). Each step is now
 * due at plan start + the sum of the earlier delays, so per-step work no longer stretches the gesture; after a late step the
 * following ones sleep less (or not at all) until the schedule is met again. */
/* lab 3 v180: mach_wait_until, re-checked until the device's Mach time reaches the step: on a held clock (frame-step take, D251)
 * a step's delay is device time, so each event lands on a deterministic step (a one-shot nanosleep slept host milliseconds there,
 * MEASURED: the same tap's push transition began 4 and 6 steps after the touch in two takes). Live: the same wait as before. */
static void sleep_until_ticks(uint64_t due, const mach_timebase_info_data_t *tb) {
    if (!tb->numer) return;
    while (mach_absolute_time() < due) mach_wait_until(due);
}



/* canon4.12: tell the display's damage pacing that input is in flight (genuine_ca_output.m, same image; absent = no-op) */
static void input_activity(void) {
    static void (*fn)(void); static int looked;
    if (!looked) { looked = 1; fn = (void (*)(void))dlsym(RTLD_MAIN_ONLY, "cv_gca_pacing_input"); }
    if (fn) fn();
}

/* lab 3 v181: a frame-step take holds each event until the runner opens the input gate for the held time (genuine_ca_output.m,
 * same image; absent or no take = no wait), so input lands after the step's timers and display-link tick in every run */
static void input_gate(void) {
    static void (*fn)(void); static int looked;
    if (!looked) { looked = 1; fn = (void (*)(void))dlsym(RTLD_MAIN_ONLY, "cv_gca_frame_step_gate"); }
    if (fn) fn();
}

/* Publishes the whole plan. Returns 0 only when every step reached the ring. */
static _Atomic(cv_iohid_router) injector_router;   /* lab 2 C69 */
void cv_iohid_touch_injector_set_router(cv_iohid_router router) { atomic_store(&injector_router, router); }

/* C124: testmanagerd's virtual HID service supplies normalized digitizer input. Keep the hit-test route for
 * the entire contact, and use the same BKS attributes, authentic touch path and queue serializer as CLI input.
 * No key values are logged.
 * lab 4 t129: multi-contact input (XCUIElement pinch(withScale:velocity:), rotate(_:withVelocity:), two-finger taps) is a hand
 * event with one finger child per contact. Each child keeps its slot for its whole contact, keyed by its digitizer identity
 * (kIOHIDEventFieldDigitizerIdentity), and the frame goes out through the same make_multitouch the CLI's multitouch plans use
 * (finger index 2 + slot, one BKS path per finger), routed once at the gesture's first touch-down. A contact that is missing
 * from a frame is lifted where it was last seen. Before, any frame with two children was refused (ENOTSUP), so pinch and
 * rotate reached no recognizer (ParityLab multitouch-gestures, MEASURED t128).
 * parity-ui-g (12-07), #2606: in a rotated app every finger is one XCTest contact like a single touch's: a display point
 * (screen_geometry.h fl_synth_point), hit-tested and kept for a lift, and the gesture's context takes the same space a single
 * touch there would (fl_synth_in_scene, fl_synth_delivered). */
extern uint32_t IOHIDEventGetType(CVTouchEventRef);
extern double IOHIDEventGetFloatValue(CVTouchEventRef,uint32_t);
extern long IOHIDEventGetIntegerValue(CVTouchEventRef,uint32_t);
extern CFArrayRef IOHIDEventGetChildren(CVTouchEventRef);
extern uint64_t IOHIDEventGetTimeStamp(CVTouchEventRef);
static pthread_mutex_t decoded_input_lock=PTHREAD_MUTEX_INITIALIZER;
#define CV_FIELD_DIGITIZER_IDENTITY ((11u << 16) | 6u)
/* lab 4 t129: the digitizer event mask's flags above the range/touch/position/identity/attribute/cancel/start bits. Recap
 * (testmanagerd) sets edge bits on a touch that starts at the screen edge: a drag from x = 0 carried mask 0x8040022 instead of
 * 0x22 (MEASURED, ParityLab multitouch-gestures 04-edge). UIScreenEdgePanGestureRecognizer starts from these HID edge flags,
 * not from the location, so XCTest's flags are kept on the rebuilt touch (they were dropped, and the edge pan never began). */
#define CV_FIELD_DIGITIZER_EVENT_MASK ((11u << 16) | 7u)
#define CV_DIGITIZER_FLAG_BITS 0xFFFFFE00u
#define CV_FIELD_DIGITIZER_TOUCH ((11u << 16) | 9u)
static struct { BOOL on; long identity; double x, y; } synth_finger[CV_MAX_FINGERS];   /* lab 4 t129, under decoded_input_lock */
static uint32_t synth_edges;
static BOOL synth_multi;
/* Whether the finger of a UI test is down now, and since when (mach time). Under decoded_input_lock. */
static BOOL synth_touching;static uint64_t synth_touching_since;
/* lab 2 t119: a system alert DisplayHost shows (arm-display/system_alert.m) is modal for XCTest's synthesized input too, as
 * SpringBoard's alert window is on a device: a contact that starts while an alert is up belongs to the alert (its down and
 * up points go to cv_system_alert_consume, which answers a tap on a button), and keys and text typed meanwhile reach no app.
 * Before, only CLI plans were gated, so a UI test tapped and typed into the app under the alert. Weak default: no alert
 * module linked. Off: LINUX_DISPLAY_SYNTH_ALERT_MODAL=0. */
__attribute__((weak)) int cv_system_alert_active(void) { return 0; }
int cv_system_alert_consume(double down_x, double down_y, double up_x, double up_y);   /* weak default below */
static int synth_alert_modal(void) {
    static int on=-1;
    if(on<0){const char *v=getenv("LINUX_DISPLAY_SYNTH_ALERT_MODAL");on=!(v&&!strcmp(v,"0"));}
    return on&&cv_system_alert_active();
}
/* The time that a UI test's event is told to the app with: the one it came with. testmanagerd plays a gesture from a list and stamps each
 * event as it sends it (Recap: with the time of sending, and never a later one than it was due), and Apple's simulator hands that on. UIKit takes a
 * finger's speed from these times: with the time of arrival a move that was held up on its way changed the speed at the lift, and the same throw
 * of a list ended up to 99 points away from where it ends otherwise (MEASURED, 270 throws on three builds: 21 over 7 points).
 * NOW for an event without a time or with one from no clock of ours (ahead of NOW, or OLD ticks behind it); never before the event before it.
 * Under decoded_input_lock. */
enum { SYNTH_EVENT_OLD_S = 10 };
static uint64_t synth_event_time(uint64_t due, uint64_t now, uint64_t old) {
    static uint64_t last;
    if(!due||due>now||now-due>old)due=now;
    if(due<last&&last<=now)due=last;
    return last=due;
}
/* The moves of a test's finger are due a sixtieth of a second apart. The player wakes a millisecond early for each and stamps it when it is
 * awake; on a Mac its thread has a real-time place and wakes evenly, here it is up to 0.8 ms uneven (MEASURED), which is up to 7 points of
 * a throw. So a move that is less than a millisecond behind the beat of the moves before it is told on the beat: the earliest of them says
 * where that lies, so no move gets a time later than its own. Another rhythm, or a gap, is told as it is: also one that only comes near to
 * ours, as moves 17 ms apart. Each of them is a little later on the beat than the one before; the player's own are never a whole
 * millisecond behind (it stamps none later than due), so the first that is says that this gesture keeps another time. SECOND: ticks in a second.
 * Under decoded_input_lock. */
static uint64_t synth_move_time(uint64_t t, int move, uint64_t second) {
    static uint64_t told;static double part;   /* the move before, as it was told, and what was cut from it to whole ticks */
    static int other;                          /* this gesture has another rhythm */
    if(!move){told=0;other=0;return t;}
    if(told&&t>told&&!other){
        double step=(double)second/60,since=(double)(t-told)-part;uint64_t beats=(uint64_t)(since/step+0.06);   /* 1 ms is 0.06 of a step */
        double late=since-(double)beats*step;
        if(beats&&beats<=3&&late>=0&&late<(double)second/1000){double at=(double)beats*step+part;told+=(uint64_t)at;part=at-(double)(uint64_t)at;return told;}
        other=beats&&beats<=3&&late>=0&&late<(double)second/500;
    }
    told=t;part=0;return t;
}
int cv_iohid_touch_injector_dispatch_decoded(const void *borrowed) {
    if(!borrowed)return EINVAL;
    cv_iohid_router router=atomic_load(&injector_router);if(!router)return ENOSYS;
    static struct cv_iohid_route contact;static double initial;
    static BOOL alert_contact;static double alert_x,alert_y;   /* lab 2 t119 */
    static unsigned rows;
    pthread_mutex_lock(&decoded_input_lock);
    int error=0;uint32_t type=IOHIDEventGetType((CVTouchEventRef)borrowed);int phase=-1;
    @autoreleasepool {
        CVTouchEventRef source=(CVTouchEventRef)borrowed,event=NULL;
        struct cv_iohid_route route={0};char stage[96]={0};
        mach_timebase_info_data_t clock={0};mach_timebase_info(&clock);
        uint64_t now=mach_absolute_time(),ticks=synth_event_time(IOHIDEventGetTimeStamp(source),now,SYNTH_EVENT_OLD_S*1000000000ull*clock.denom/clock.numer);
        if(type==11){
            CFArrayRef children=IOHIDEventGetChildren(source);CFIndex count=children?CFArrayGetCount(children):0;
            /* #2606: XCTest's points are display points normalized by the portrait display size in every orientation, as on
             * iOS (XCTest turns interface points onto the display with the hosted conversions and the interface orientation,
             * ax_systemwide.m and listener.m). Wave 3 P0 (#1204) read them as interface points and turned them here, which
             * held only while the hosted conversions were the identity. A touched context of the rotated scene still takes
             * the scene point, for one contact and for every finger of a multi-contact frame alike. */
            long orientation=scene_orientation();
            if(count>1||synth_multi){
                /* lab 4 t129: one multi-contact frame (see above). rx[], ry[] are display points (parity-ui-g), before the route offset. */
                if(count>CV_MAX_FINGERS){error=ENOTSUP;goto done;}
                if(!synth_multi&&synth_alert_modal()){error=0;goto done;}   /* an alert is modal: the gesture reaches no app */
                struct cv_finger f[CV_MAX_FINGERS];uint32_t n=0,seen=0,downs=0;double rx[CV_MAX_FINGERS],ry[CV_MAX_FINGERS];
                if(!synth_multi&&synth_touching){   /* a single contact became several: it keeps slot 0 (index 2, as make_touch's) */
                    synth_finger[0].on=YES;synth_finger[0].identity=LONG_MIN;
                }
                for(CFIndex c=0;c<(count?count:1);++c){
                    CVTouchEventRef child=count?(CVTouchEventRef)CFArrayGetValueAtIndex(children,c):source;
                    double x=IOHIDEventGetFloatValue(child,(11<<16)|0),y=IOHIDEventGetFloatValue(child,(11<<16)|1);
                    /* the finger's display point (hit test, lift); delivered below once routed */
                    if(fl_synth_point(x,y,&x,&y)){error=ERANGE;goto done;}
                    long identity=IOHIDEventGetIntegerValue(child,CV_FIELD_DIGITIZER_IDENTITY);
                    BOOL on=IOHIDEventGetIntegerValue(child,CV_FIELD_DIGITIZER_TOUCH)!=0;
                    int slot=-1;
                    for(int k=0;k<CV_MAX_FINGERS;++k)if(synth_finger[k].on&&synth_finger[k].identity==identity&&!(seen&(1u<<k))){slot=k;break;}
                    if(slot<0&&synth_finger[0].on&&synth_finger[0].identity==LONG_MIN&&!(seen&1u)){slot=0;synth_finger[0].identity=identity;}
                    if(slot<0){
                        if(!on)continue;   /* a lift for a contact this stream never saw down */
                        for(int k=0;k<CV_MAX_FINGERS;++k)if(!synth_finger[k].on&&!(seen&(1u<<k))){slot=k;break;}
                        if(slot<0){error=ENOTSUP;goto done;}
                        synth_finger[slot].identity=identity;
                        f[n]=(struct cv_finger){x,y,(uint32_t)slot,0};++downs;
                    }else f[n]=(struct cv_finger){x,y,(uint32_t)slot,on?1u:2u};
                    seen|=1u<<slot;rx[n]=x;ry[n]=y;++n;
                }
                for(int k=0;k<CV_MAX_FINGERS;++k)if(synth_finger[k].on&&!(seen&(1u<<k))){   /* gone from the frame: lifted */
                    rx[n]=synth_finger[k].x;ry[n]=synth_finger[k].y;f[n]=(struct cv_finger){rx[n],ry[n],(uint32_t)k,2};++n;
                }
                if(!n)goto done;
                BOOL any_on=NO;for(int k=0;k<CV_MAX_FINGERS;++k)any_on|=synth_finger[k].on;
                if(!any_on&&!synth_touching){   /* the gesture's first frame: route at its first touch-down */
                    uint32_t d=0;while(d<n&&f[d].phase!=0)++d;
                    if(d==n)goto done;
                    error=router(f[d].x,f[d].y,0,0,&contact);if(error)goto done;
                    mach_timebase_info_data_t tb={0};mach_timebase_info(&tb);
                    initial=(double)ticks*tb.numer/tb.denom/1e9;
                }
                route=contact;
                if(!route.transport||!route.read_live_lease||!route.context_id){error=ENODEV;goto done;}
                /* parity-ui-g: every finger of the frame takes the space of the gesture's one routed context, chosen as for a single contact */
                long rotated_pid=cv_display_scene_foreground_pid?cv_display_scene_foreground_pid():0;
                int panel=orientation!=1&&context_on_unrotated_panel(route.context_id);
                int in_scene=fl_synth_in_scene(orientation,route.pid,rotated_pid,panel);
                if(orientation!=1&&downs&&rows<256)
                    fprintf(stderr,"frostline-synth-input rotated-multitouch orientation=%ld fingers=%u display=%.1f,%.1f pid=%ld scene_pid=%ld panel=%d space=%s\n",
                            orientation,n,f[0].x,f[0].y,route.pid,rotated_pid,panel,in_scene?"scene":"display");
                for(uint32_t k=0;k<n;++k){
                    fl_synth_delivered(orientation,in_scene,rx[k],ry[k],&f[k].x,&f[k].y);
                    f[k].x+=route.dx;f[k].y+=route.dy;
                }
                phase=(int)f[0].phase;
                {int moves=1;for(uint32_t k=0;k<n;++k)moves&=f[k].phase==1;ticks=synth_move_time(ticks,moves,1000000000ull*clock.denom/clock.numer);}
                char stage_m[96]={0};
                event=make_multitouch(route.context_id,f,n,ticks,initial,cv_iohid_transport_registry_id(route.transport),stage_m,sizeof(stage_m));
                if(!event){error=EIO;goto done;}
                audit_token_t audit={{0}};uint64_t generation=0;struct cv_iohid_publish_result result={0};
                error=route.read_live_lease(route.lease_context,&audit,&generation);
                if(!error){input_activity();error=cv_iohid_transport_publish(route.transport,event,&audit,generation,&result);}
                if(!error&&result.ring_result)error=EIO;
                if(!error){
                    synth_multi=NO;
                    for(uint32_t k=0;k<n;++k){uint32_t sl=f[k].slot;
                        synth_finger[sl].on=f[k].phase!=2;synth_finger[sl].x=rx[k];synth_finger[sl].y=ry[k];synth_multi|=synth_finger[sl].on;
                        touch_seen(sl,(int)f[k].phase,rx[k],ry[k]);}
                    synth_touching=synth_multi;
                    if(rows<256)fprintf(stderr,"frostline-synth-input multitouch fingers=%u downs=%u active=%d\n",n,downs,(int)synth_multi);
                }
                goto done;
            }
            if(count==1)source=(CVTouchEventRef)CFArrayGetValueAtIndex(children,0);
            double x=IOHIDEventGetFloatValue(source,(11<<16)|0),y=IOHIDEventGetFloatValue(source,(11<<16)|1);
            /* the display point, pinned inside the display's half-open bounds (screen_geometry.h fl_synth_point) */
            if(fl_synth_point(x,y,&x,&y)){error=ERANGE;goto done;}
            BOOL active=IOHIDEventGetIntegerValue(source,(11<<16)|9)!=0;
            /* lab 2 t119: the alert's own contact (see synth_alert_modal) */
            if(alert_contact||(active&&!synth_touching&&synth_alert_modal())){
                phase=!active?2:alert_contact?1:0;
                if(phase==0){alert_contact=YES;alert_x=x;alert_y=y;}
                if(phase==2){alert_contact=NO;int taken=cv_system_alert_consume(alert_x,alert_y,x,y);
                    uint32_t told=notify_post(FL_ALERT_TOUCH_ENDED);   /* on a button or beside it: SpringBoard's window had the touch */
                    fprintf(stderr,"frostline-synth-input alert-tap down=%.0f,%.0f up=%.0f,%.0f taken=%d told=%u\n",alert_x,alert_y,x,y,taken,told);}
                goto done;
            }
            if(!active&&!synth_touching)goto done;
            phase=active?(synth_touching?1:0):2;
            ticks=synth_move_time(ticks,phase==1,1000000000ull*clock.denom/clock.numer);
            if(phase==0){
                error=router(x,y,0,0,&contact);if(error)goto done;
                mach_timebase_info_data_t tb={0};mach_timebase_info(&tb);
                initial=(double)ticks*tb.numer/tb.denom/1e9;
            }
            route=contact;
            if(!route.transport||!route.read_live_lease||!route.context_id){error=ENODEV;goto done;}
            /* #1204 review: a context of the rotated scene's own process takes the touch in scene space (as the CLI's unrouted C90
             * plans deliver it); any other hit context (a hosted view service, a remote keyboard: their own processes) takes the
             * display point plus the router's offset into that context, as the CLI's routed plans do. The router reports the hit
             * context's pid; with no known scene owner (0) nothing is delivered in scene space. #1752 follow-up: the scene's own
             * keyboard window is hosted on the unrotated panel, so it takes the display point too (screen_geometry.h
             * fl_synth_in_scene). */
            long rotated_pid=cv_display_scene_foreground_pid?cv_display_scene_foreground_pid():0;
            int panel=orientation!=1&&context_on_unrotated_panel(route.context_id);
            int in_scene=fl_synth_in_scene(orientation,route.pid,rotated_pid,panel);
            double deliver_x,deliver_y;fl_synth_delivered(orientation,in_scene,x,y,&deliver_x,&deliver_y);
            if(orientation!=1 && phase==0 && rows<256)
                fprintf(stderr,"frostline-synth-input rotated orientation=%ld display=%.1f,%.1f delivered=%.1f,%.1f pid=%ld scene_pid=%ld panel=%d space=%s\n",
                        orientation,x,y,deliver_x,deliver_y,route.pid,rotated_pid,panel,in_scene?"scene":"display");
            synth_finger[0].x=x;synth_finger[0].y=y;   /* parity-ui-g: where slot 0 lifts if this contact becomes several */
            event=make_touch(route.context_id,deliver_x+route.dx,deliver_y+route.dy,phase,ticks,initial,
                             cv_iohid_transport_registry_id(route.transport),stage,sizeof(stage),
                             IOHIDEventGetFloatValue(source,CV_FIELD_DIGITIZER_MAJOR_RADIUS),   /* C157: XCTest's own radius */
                             fl_synth_edges((uint32_t)IOHIDEventGetIntegerValue(source,CV_FIELD_DIGITIZER_EVENT_MASK)&CV_DIGITIZER_FLAG_BITS,
                                            &synth_edges,phase,x,y));
        }else if((type==3||type==30)&&synth_alert_modal()){
            /* lab 2 t119: keys and text while a system alert is up reach no app */
            if(rows<256)fprintf(stderr,"frostline-synth-input alert-held type=%u\n",type);
            goto done;
        }else if(type==3){
            uint32_t page=(uint32_t)IOHIDEventGetIntegerValue(source,(3<<16)|0);
            uint32_t usage=(uint32_t)IOHIDEventGetIntegerValue(source,(3<<16)|1);
            BOOL down=IOHIDEventGetIntegerValue(source,(3<<16)|2)!=0;
            if(page!=7){error=ENOTSUP;goto done;}
            if(down)fl_person_keys_say(0);   /* a UI test's: not corrected, also after a person typed on this phone */
            error=router(0,0,1,0,&route);
            if(error)error=router(FL_SCREEN_PT_W/2.0,FL_SCREEN_PT_H/2.0,0,0,&route);
            if(error)goto done;
            if(!route.transport||!route.read_live_lease||!route.context_id){error=ENODEV;goto done;}
            event=make_key(route.context_id,page,usage,down,ticks,
                           cv_iohid_transport_keyboard_registry_id(route.transport),stage,sizeof(stage));
        }else if(type==30){
            /* C147: XCTest typeText dispatches text HID events, not page-7 keys.
             * Preserve the decoded payload; only attach the audited foreground route. */
            fl_person_keys_say(0);
            error=router(0,0,1,0,&route);
            if(error)error=router(FL_SCREEN_PT_W/2.0,FL_SCREEN_PT_H/2.0,0,0,&route);
            if(error)goto done;
            if(!route.transport||!route.read_live_lease||!route.context_id){error=ENODEV;goto done;}
            typedef CVTouchEventRef (*CopyEvent)(const void *,CVTouchEventRef);
            CopyEvent copy=(CopyEvent)dlsym(RTLD_DEFAULT,"IOHIDEventCreateCopy");
            if(!copy){error=ENOSYS;goto done;}
            event=keyboard_attributes(copy(NULL,source),route.context_id,ticks,
                    cv_iohid_transport_keyboard_registry_id(route.transport),stage,sizeof(stage));
        }else {error=ENOTSUP;goto done;}
        if(!event){error=EIO;goto done;}
        {
            audit_token_t audit={{0}};uint64_t generation=0;struct cv_iohid_publish_result result={0};
            error=route.read_live_lease(route.lease_context,&audit,&generation);
            if(!error){input_activity();error=cv_iohid_transport_publish(route.transport,event,&audit,generation,&result);}
            if(!error&&result.ring_result)error=EIO;
            if(!error&&type==11)synth_touching=phase!=2;
            if(!error&&type==11)touch_seen(0,phase,synth_finger[0].x,synth_finger[0].y);
        }
    done:
        if(!synth_touching)synth_touching_since=0;else if(!synth_touching_since)synth_touching_since=ticks;
        if(event)CFRelease(event);
        if(rows++<256)fprintf(stderr,"frostline-synth-input type=%u phase=%d pid=%ld context=%u result=%d late_us=%.0f\n",type,phase,route.pid,route.context_id,error,
                             (double)(now-ticks)*clock.numer/clock.denom/1e3);
    }
    pthread_mutex_unlock(&decoded_input_lock);return error;
}


/* MS of the host in this device's own milliseconds. Whoever sent a plan waits 10 s of the host beyond the plan's time, and with a time scale the
 * device's clock and sleeps are slower than that. */
static int time_scale(void) {
    static int scale;
    if (!scale) { const char *e = getenv("FROSTLINE_TIME_SCALE"); int n = e ? atoi(e) : 1; scale = n > 1 ? n : 1; }
    return scale;
}
static int host_ms(int ms) { return ms / time_scale() ?: 1; }

/* A UI test's finger and a finger of ours are one finger to UIKit (both carry index 2). A touch that starts while the test's finger is
 * down is therefore no new touch: it was sent, and nobody felt it (MEASURED beside a test that taps without a pause: 8 of 69, all of
 * them 5 to 48 ms after the test's own touch-down). So it waits until the test lifts its finger: 0, or EBUSY when that takes longer
 * than a tap. The time is counted by the clock and by the sleeps, whichever ends first: on a busy machine a sleep of 2 ms takes longer, and
 * the sender gives up after 10 s; a frame-step take holds the clock. A finger that has been down for half a minute was left there by a
 * test that ended: ours lifts it, as before. */
enum { SYNTH_FINGER_WAIT_MS = 3000, SYNTH_FINGER_LEFT_S = 30 };
static int wait_for_test_finger(void) {
    int limit = host_ms(SYNTH_FINGER_WAIT_MS);
    mach_timebase_info_data_t tb={0};mach_timebase_info(&tb);
    uint64_t began=mach_absolute_time();
    for(int waited=0;;waited+=2) {
        pthread_mutex_lock(&decoded_input_lock);
        double down=synth_touching?(double)(mach_absolute_time()-synth_touching_since)*tb.numer/tb.denom/1e9:-1;
        if(down>=SYNTH_FINGER_LEFT_S){synth_touching=NO;synth_touching_since=0;synth_multi=NO;memset(synth_finger,0,sizeof(synth_finger));}
        pthread_mutex_unlock(&decoded_input_lock);
        if(down<0||down>=SYNTH_FINGER_LEFT_S)return 0;
        if(waited>=limit||(double)(mach_absolute_time()-began)*tb.numer/tb.denom/1e6>=limit)return EBUSY;
        usleep(2000);
    }
}

/* lab 2 C69: the plan's routing anchor: its first touch-down point (*key_only = 0), or none (*key_only = 1 when it has keys). */
static int plan_anchor(const struct cv_plan *plan, double *x, double *y, int *key_only) {
    int keys = 0;
    for (uint32_t k = 0; k < plan->header.step_count; ++k) {
        const struct cv_plan_step *s = &plan->steps[k];
        if (s->kind == CV_STEP_DOWN || (s->kind == CV_STEP_FINGER && s->reserved == 0)) { *x = s->x; *y = s->y; *key_only = 0; return 1; }
        keys |= s->kind == CV_STEP_KEY_DOWN || s->kind == CV_STEP_KEY_UP;
    }
    *x = *y = 0; *key_only = keys;
    return keys;
}

/* lab 2 C170: FRAMES/device-orientation, which the FrontBoard host in this DisplayHost follows (host_scene.m) */
static int publish_device_orientation(struct injector *i, int plan_index, uint32_t orientation) {
    const char *e = getenv("FROSTLINE_DEVICE_ORIENTATION");
    if (e && e[0] == '0' && !e[1]) {
        record(i, "{\"event\":\"frostline-device-orientation\",\"plan\":%d,\"refused\":\"off\"}", plan_index);
        return EPERM;
    }
    char line[16]; int n = snprintf(line, sizeof(line), "%u\n", orientation), error = 0;
    int fd = open("/frames/.device-orientation.tmp", O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
    if (fd < 0) error = errno;
    else {
        if (write(fd, line, (size_t)n) != n) error = errno ?: EIO;
        if (close(fd) && !error) error = errno;
        if (!error && rename("/frames/.device-orientation.tmp", "/frames/device-orientation")) error = errno;
    }
    record(i, "{\"event\":\"frostline-device-orientation\",\"plan\":%d,\"orientation\":%u,\"errno\":%d}", plan_index, orientation, error);
    return error;
}

/* lab 2 t134: FRAMES/appearance, which the FrontBoard host in this DisplayHost follows (host_scene.m) */
static int publish_appearance(struct injector *i, int plan_index, uint32_t style) {
    char line[16]; int n = snprintf(line, sizeof(line), "%u\n", style), error = 0;
    int fd = open("/frames/.appearance.tmp", O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
    if (fd < 0) error = errno;
    else {
        if (write(fd, line, (size_t)n) != n) error = errno ?: EIO;
        if (close(fd) && !error) error = errno;
        if (!error && rename("/frames/.appearance.tmp", "/frames/appearance")) error = errno;
    }
    record(i, "{\"event\":\"frostline-appearance\",\"plan\":%d,\"style\":%u,\"errno\":%d}", plan_index, style, error);
    return error;
}

/* lab 4 L4-0215: a touch sequence follows its touch-down's target. A live finger (frostline view) arrives as one plan per
 * phase: DOWN, then MOVE-only plans, then UP. Only a plan with a touch-down has an anchor (plan_anchor), so a hosted view
 * service took the DOWN and the app got every later MOVE and the UP. The route the touch-down got (a view service's, or
 * none: the app) is kept until a plan lifts the finger, and a plan with touch steps but no touch-down uses it. The route
 * is kept, not the point: hit-testing the touch-down point again fails once the sheet under the finger has moved. */
static pthread_mutex_t touch_anchor_lock = PTHREAD_MUTEX_INITIALIZER;
static struct { int active, routed; struct cv_iohid_route route; } touch_anchor;
/* the edge flags of the fingers that are down, by slot (one finger alone is slot 0): a live drag's moves come in later plans */
static uint32_t plan_edges[CV_MAX_FINGERS];

static void plan_touch_phases(const struct cv_plan *plan, int *touches, int *lifts) {
    *touches = *lifts = 0;
    for (uint32_t k = 0; k < plan->header.step_count; ++k) {
        uint32_t kind = plan->steps[k].kind;
        *touches |= kind == CV_STEP_DOWN || kind == CV_STEP_MOVE || kind == CV_STEP_UP;
        *lifts |= kind == CV_STEP_UP || kind == CV_STEP_FINGER;   /* multi-finger frame plans are whole gestures */
    }
}

/* An app that reads late. The ring to it holds a dozen or two touches; a busy machine can keep the app from reading for longer than that, and a
 * full ring takes nothing, so the same event can be sent again without being there twice. The plan waits until the app reads and goes on:
 *  - No step is left out, and their order stays.
 *  - The steps after it keep their distance from each other: the timetable starts again at the step that waited, instead of sending all that
 *    is overdue at once into a ring that has just got room.
 *  - The app is told the times of a finger that did not wait (LAG): UIKit takes a finger's speed from them, and a pause just before the lift
 *    would end a throw.
 * After PLAN_STILL_MS in which the app reads nothing, or PLAN_LATE_MS of waiting in one plan, the plan ends with the error as before. Together
 * with the wait for a test's finger and for an owed lift that is less than the 10 s that a sender waits beyond the plan's own time.
 * Counted by the clock and by the sleeps, whichever ends first: a frame-step take holds the clock. In time of the host (host_ms). */
enum { PLAN_STILL_MS = 2000, PLAN_LATE_MS = 4000 };
enum { PLAN_OVERDUE_MS = 4 };
struct plan_pace {
    uint64_t lag;       /* how far the times told to the app are behind the clock */
    uint64_t late;      /* how much later than planned the plan ends */
    uint64_t waited;    /* for the app, in the whole plan */
    uint64_t told;      /* the last time told */
    uint32_t head;      /* where the app stood in the ring when it was full last */
};
/* The time told to the app for a step that is sent NOW and was DUE: the time of sending. A step that is OVERDUE_BY ticks late or more has it from the
 * timetable: when DisplayHost itself stood, the steps go out at once, and with one time for all of them a list was thrown seven times as far
 * (MEASURED: 4,800 points instead of 660, DisplayHost stopped for 300 ms before the lift). Never before the step before it. */
static uint64_t step_time(struct plan_pace *pace, uint64_t now, uint64_t due, uint64_t overdue_by) {
    uint64_t t = (now > due && now - due >= overdue_by ? due : now) - pace->lag;
    if (t < pace->told) t = pace->told;
    return pace->told = t;
}
/* whether the app has read nothing since it stood at HEAD in a ring that was full */
static int ring_stands(struct cv_iohid_transport *transport, uint32_t head) {
    struct cv_iohid_transport_state now;
    return !cv_iohid_transport_copy_state(transport, &now) && now.started && !now.retired && now.head == head && now.head != now.tail;
}
/* Sends EVENT, whose time is TICKS and which was due at *DUE. */
static int publish_step(struct injector *i, const void *event, const audit_token_t *audit, uint64_t generation, uint64_t ticks,
                        uint64_t *due, struct plan_pace *pace) {
    struct cv_iohid_publish_result result = {0};
    int error = cv_iohid_transport_publish(i->transport, event, audit, generation, &result);
    if (error != EAGAIN || result.ring_result != CV_IOHID_RING_OVERRUN) return error;
    mach_timebase_info_data_t tb = {0};
    mach_timebase_info(&tb);
    double ms = (double)tb.numer / tb.denom / 1e6, before = (double)pace->waited * ms;
    uint64_t began = mach_absolute_time();
    int still = host_ms(PLAN_STILL_MS), most = host_ms(PLAN_LATE_MS);
    for (int slept = 1; slept <= still; ++slept) {
        double waited = (double)(mach_absolute_time() - began) * ms;
        if (waited >= still || before + waited >= most) break;
        usleep(1000);
        /* asked again now and then in any case: the app may have read between the refusal and the look at where it stood */
        if (slept % 16 && ring_stands(i->transport, result.head)) continue;
        error = cv_iohid_transport_publish(i->transport, event, audit, generation, &result);
        if (error == EAGAIN && result.ring_result == CV_IOHID_RING_OVERRUN) continue;
        if (!error) {
            uint64_t now = mach_absolute_time();
            pace->lag = now - ticks;
            pace->waited += now - began;
            if (now > *due) { pace->late += now - *due; *due = now; }
        }
        return error;
    }
    pace->head = result.head;
    return EAGAIN;
}

/* The fingers and keys that a plan has down, as the app was told; and the lift that is still owed to an app after a plan that ended with a full
 * ring. It is sent as soon as the app reads again: a finger that stays down is a finger the app waits for, and the next touch would be a part of
 * it; a key that stays down changes the next one.
 * A gesture that went down in the plan that broke off is cancelled, as when the system takes a touch away, also when only its lift is missing:
 * its sender was told that it did not go through, so no button is pressed and no list thrown after that. Only a lift that was a plan of its own
 * is still a lift: the finger's way up to there was answered as done.
 * Injector thread only. */
struct plan_fingers {
    int multi; uint32_t on;   /* by slot */
    struct cv_finger at[CV_MAX_FINGERS];
};
enum { PLAN_KEYS = 8 };
struct plan_keys { uint32_t n; struct { uint32_t page, usage; } at[PLAN_KEYS]; };
static void key_is(struct plan_keys *keys, uint32_t page, uint32_t usage, int down) {
    uint32_t k = 0;
    while (k < keys->n && (keys->at[k].page != page || keys->at[k].usage != usage)) ++k;
    if (down && k == keys->n && k < PLAN_KEYS) { keys->at[k].page = page; keys->at[k].usage = usage; ++keys->n; }
    if (!down && k < keys->n) { for (; k + 1 < keys->n; ++k) keys->at[k] = keys->at[k + 1]; --keys->n; }
}
static struct {
    int on, cancel, error;   /* ERROR: what the last one ended with */
    struct injector to; audit_token_t audit; uint64_t generation; uint32_t context, head; double initial_seconds;
    struct plan_fingers fingers; struct plan_keys keys;
} owed_lift;
#define CV_DIGITIZER_CANCEL 0x80u   /* kIOHIDDigitizerEventCancel */
static void owe_lift(const struct injector *to, const audit_token_t *audit, uint64_t generation, uint32_t context, double initial_seconds,
                     const struct plan_fingers *fingers, const struct plan_keys *keys, uint32_t head, int cancel) {
    if (!fingers->on && !keys->n) return;
    owed_lift.to = *to; owed_lift.audit = *audit; owed_lift.generation = generation; owed_lift.context = context;
    owed_lift.initial_seconds = initial_seconds; owed_lift.fingers = *fingers; owed_lift.keys = *keys; owed_lift.head = head; owed_lift.cancel = cancel; owed_lift.on = 1;
    memset(plan_edges, 0, sizeof(plan_edges));
}
/* Sends one event of what is owed: whether it is through, or for nobody any more. *ERROR: how it went. */
static int owed_sent(CVTouchEventRef event, int *error) {
    struct cv_iohid_publish_result result = {0};
    *error = event ? cv_iohid_transport_publish(owed_lift.to.transport, event, &owed_lift.audit, owed_lift.generation, &result) : ESTALE;
    if (event) CFRelease(event);
    if (*error != EAGAIN || result.ring_result != CV_IOHID_RING_OVERRUN) return 1;
    owed_lift.head = result.head;
    return 0;
}
static int fingers_up(void) {
    struct cv_finger f[CV_MAX_FINGERS]; uint32_t n = 0;
    for (uint32_t slot = 0; slot < CV_MAX_FINGERS; ++slot) {
        if (!(owed_lift.fingers.on & (1u << slot))) continue;
        f[n] = owed_lift.fingers.at[slot]; f[n].phase = 2; if (owed_lift.cancel) f[n].edge |= CV_DIGITIZER_CANCEL; ++n;
    }
    uint64_t sender_id = cv_iohid_transport_registry_id(owed_lift.to.transport), ticks = mach_absolute_time();
    char stage[96] = {0};
    CVTouchEventRef event = !sender_id || !n ? NULL : owed_lift.fingers.multi ?
        make_multitouch(owed_lift.context, f, n, ticks, owed_lift.initial_seconds, sender_id, stage, sizeof(stage)) :
        make_touch(owed_lift.context, f[0].x, f[0].y, 2, ticks, owed_lift.initial_seconds, sender_id, stage, sizeof(stage), -1, f[0].edge);
    int error;
    if (!owed_sent(event, &error)) return 0;
    owed_lift.error = error; owed_lift.fingers.on = 0;   /* lifted; or the app it was owed to is gone, and its finger with it */
    record(&owed_lift.to, "{\"event\":\"frostline-owed-lift\",\"fingers\":%u,\"cancelled\":%d,\"errno\":%d}", n, owed_lift.cancel, error);
    return 1;
}
static int keys_up(void) {
    while (owed_lift.keys.n) {   /* the last one first, as a chord is let go */
        uint32_t k = owed_lift.keys.n - 1; char stage[96] = {0}; int error;
        uint64_t sender_id = cv_iohid_transport_registry_id(owed_lift.to.transport);
        uint64_t keyboard_id = sender_id ? cv_iohid_transport_keyboard_registry_id(owed_lift.to.transport) : 0;
        CVTouchEventRef event = !sender_id ? NULL : make_key(owed_lift.context, owed_lift.keys.at[k].page, owed_lift.keys.at[k].usage, NO,
                                                             mach_absolute_time(), keyboard_id ?: sender_id, stage, sizeof(stage));
        if (!owed_sent(event, &error)) return 0;
        owed_lift.keys.n = k;
        record(&owed_lift.to, "{\"event\":\"frostline-owed-key-up\",\"left\":%u,\"errno\":%d}", k, error);
    }
    return 1;
}
/* 0: nothing is owed (any more); EAGAIN: the app has not read yet */
static int lift_owed(void) {
    if (!owed_lift.on) return 0;
    if (ring_stands(owed_lift.to.transport, owed_lift.head)) return EAGAIN;
    if ((owed_lift.fingers.on && !fingers_up()) || !keys_up()) return EAGAIN;
    owed_lift.on = 0;
    return 0;
}

/* What a plan's sender is told of it. SENT: how many events the app has of it; a plan that broke off after the first is never sent again. */
struct plan_end { uint32_t late_ms, sent; };

/* Before the first key of a plan goes out: a person's or a program's (person_keys.h). A plan without keys says nothing. */
static void plan_says_whose_keys(const struct cv_plan *plan) {
    for (uint32_t k = 0; k < plan->header.step_count; ++k)
        if (plan->steps[k].kind == CV_STEP_KEY_DOWN) { fl_person_keys_say((plan->steps[k].arg & FL_PERSON_KEY) != 0); return; }
}

static int run_plan(struct injector *i, int plan_index, const struct cv_plan *plan, struct plan_end *end) {
    if (plan->header.step_count == 1 && plan->steps[0].kind == CV_STEP_DEVICE_ORIENTATION)
        return publish_device_orientation(i, plan_index, plan->steps[0].arg);
    if (plan->header.step_count == 1 && plan->steps[0].kind == CV_STEP_APPEARANCE)
        return publish_appearance(i, plan_index, plan->steps[0].arg);
    uint32_t context = plan->header.context_id;
    audit_token_t audit = {{0}};
    uint64_t generation = 0;
    /* lab 2 C69: a routed plan uses the target's transport, lease, context and space; otherwise the app's, unchanged */
    struct injector routed = *i;
    double rdx = 0, rdy = 0;
    cv_iohid_router router = atomic_load(&injector_router);
    int touches, lifts;
    plan_touch_phases(plan, &touches, &lifts);
    double px, py; int keys_only = 0;
    if (plan_anchor(plan, &px, &py, &keys_only) && !keys_only && wait_for_test_finger()) {
        record(i, "{\"event\":\"frostline-plan-abort\",\"plan\":%d,\"stage\":\"finger-down\"}", plan_index);
        return PLAN_FINGER_DOWN;
    }
    /* This plan is the lift, sent again: the owed one goes to where the finger is, also when that is not the app or its lease is being renewed. */
    int goes_down = plan_anchor(plan, &px, &py, &keys_only) && !keys_only;
    int again = owed_lift.on && owed_lift.fingers.on && lifts && !goes_down;
    for (int waited = 0; lift_owed(); ++waited) {
        if (waited >= host_ms(PLAN_STILL_MS)) {
            record(i, "{\"event\":\"frostline-plan-abort\",\"plan\":%d,\"stage\":\"owed-lift\"}", plan_index);
            return EAGAIN;
        }
        usleep(1000);
    }
    if (again) return owed_lift.error;
    if (router) {
        double ax, ay; int key_only;
        struct cv_iohid_route route = {0};
        int anchored = plan_anchor(plan, &ax, &ay, &key_only), have = 0;
        if (anchored)
            have = !router(ax, ay, key_only, context, &route) && route.transport && route.read_live_lease && route.context_id;
        pthread_mutex_lock(&touch_anchor_lock);   /* L4-0215 */
        if (anchored && !key_only) {
            touch_anchor.active = !lifts; touch_anchor.routed = have; if (have) touch_anchor.route = route;
        } else if (!anchored && touches && touch_anchor.active && touch_anchor.routed) {
            route = touch_anchor.route; route.why = "touch-down"; have = 1;
        }
        if (lifts) touch_anchor.active = 0;
        pthread_mutex_unlock(&touch_anchor_lock);
        if (have) {
            routed.transport = route.transport; routed.read_live_lease = route.read_live_lease;
            routed.lease_context = route.lease_context; context = route.context_id; rdx = route.dx; rdy = route.dy;
            record(i, "{\"event\":\"frostline-plan-routed\",\"plan\":%d,\"pid\":%ld,\"context_id\":%u,\"app_context_id\":%u,"
                   "\"dx\":%.1f,\"dy\":%.1f,\"why\":\"%s\"}", plan_index, route.pid, context, plan->header.context_id,
                   rdx, rdy, route.why ?: "");
            i = &routed;
        }
    }
    int lease_error = i->read_live_lease(i->lease_context, &audit, &generation);
    if (lease_error || !generation) {
        record(i, "{\"event\":\"frostline-plan-abort\",\"plan\":%d,\"stage\":\"live-lease\",\"errno\":%d}",
               plan_index, lease_error ?: ESTALE);
        return lease_error ?: ESTALE;
    }
    if (i != &routed) {   /* a routed plan has its window from the hit test above */
        /* a finger that is down stays with the window it went down in, as on a phone, and has none when that one is gone. A lift that was
         * not sent keeps the number: whoever sends it again must hear the same, and not end up in another window */
        static uint32_t down_window;
        double x, y; int key_only = 0, down = plan_anchor(plan, &x, &y, &key_only) && !key_only;
        uint32_t window = touches && !down && down_window ? (window_gone(down_window) ? 0 : down_window) : input_window(context, (long)audit.val[5]);
        if (down) down_window = window;
        if (lifts && window) down_window = 0;
        if (!window) {
            record(i, "{\"event\":\"frostline-plan-abort\",\"plan\":%d,\"stage\":\"no-window\",\"context_id\":%u}", plan_index, context);
            return PLAN_NO_WINDOW;
        }
        if (window != context) {
            record(i, "{\"event\":\"frostline-plan-window\",\"plan\":%d,\"asked\":%u,\"context_id\":%u}", plan_index, context, window);
            context = window;
        }
    }
    mach_timebase_info_data_t timebase = {0};
    mach_timebase_info(&timebase);
    double initial_seconds = 0;
    uint64_t published = 0, errors = 0, moves = 0;
    double from_x = 0, from_y = 0, to_x = 0, to_y = 0;
    int in_gesture = 0;
    uint64_t gesture_start = mach_absolute_time();
    uint64_t step_due = gesture_start;   /* L4-0073 */
    struct plan_pace pace = {0};
    struct plan_fingers fingers = {0};
    struct plan_keys keys = {0};
    input_activity();   /* canon4.12 */
    record(i, "{\"event\":\"frostline-plan-start\",\"plan\":%d,\"steps\":%u,\"context_id\":%u}",
           plan_index, plan->header.step_count, context);
    plan_says_whose_keys(plan);
    for (uint32_t k = 0; k < plan->header.step_count; ++k) {
        const struct cv_plan_step *s = &plan->steps[k];
        uint64_t sender_id = cv_iohid_transport_registry_id(i->transport);
        if (!sender_id) {
            record(i, "{\"event\":\"frostline-plan-abort\",\"plan\":%d,\"stage\":\"registry-id\",\"errno\":%d}",
                   plan_index, ESTALE);
            return ESTALE;
        }
        if (s->kind == CV_STEP_SLEEP) {
            step_due += (uint64_t)s->delay_ms * 1000000ull * (timebase.numer ? timebase.denom : 1) / (timebase.numer ? timebase.numer : 1);
            sleep_until_ticks(step_due, &timebase); continue;
        }
        if (s->kind == CV_STEP_FINGER) continue;   /* consumed by its TOUCH_FRAME */
        input_gate();   /* lab 3 v181 */
        uint64_t ticks = mach_absolute_time();
        int phase = -1;
        ticks = step_time(&pace, ticks, step_due, PLAN_OVERDUE_MS * 1000000ull * timebase.denom / timebase.numer);
        double tx = 0, ty = 0; uint32_t edge = 0;
        CVTouchEventRef event = NULL;
        if (s->kind == CV_STEP_TOUCH_FRAME) {
            struct cv_finger f[CV_MAX_FINGERS]; uint32_t n = s->arg; int downs = 0, ups = 0;
            for (uint32_t j = 0; j < n; ++j) {
                const struct cv_plan_step *q = &plan->steps[k + 1 + j];
                f[j] = (struct cv_finger){q->x + rdx, q->y + rdy, q->arg, q->reserved,   /* C69: rdx/rdy */
                    fl_edge_of_touch(&plan_edges[q->arg], (int)q->reserved, q->x, q->y)};   /* the display point, before any turn */
                if (i != &routed) display_to_scene(&f[j].x, &f[j].y);                    /* C90 */
                downs += q->reserved == 0; ups += q->reserved == 2;
            }
            if (!in_gesture && downs) {
                initial_seconds = (double)ticks * (double)timebase.numer / (double)timebase.denom / 1e9;
                in_gesture = 1; moves = 0; gesture_start = ticks; from_x = f[0].x; from_y = f[0].y;
            }
            char stage[96] = {0};
            event = make_multitouch(context, f, n, ticks, initial_seconds, sender_id, stage, sizeof(stage));
            if (!event) {
                record(i, "{\"event\":\"frostline-plan-abort\",\"plan\":%d,\"stage\":\"multitouch-construct\",\"detail\":\"%s\"}", plan_index, stage);
                return EIO;
            }
            int error = publish_step(i, event, &audit, generation, ticks, &step_due, &pace);
            CFRelease(event);
            if (error) {
                record(i, "{\"event\":\"frostline-publish-error\",\"plan\":%d,\"step\":%u,\"errno\":%d}", plan_index, k, error);
                if (error == EAGAIN) owe_lift(i, &audit, generation, context, initial_seconds, &fingers, &keys, pace.head, 1);
                return error;
            }
            fingers.multi = 1;
            for (uint32_t j = 0; j < n; ++j) {
                fingers.at[f[j].slot] = f[j];
                touch_seen(f[j].slot, (int)f[j].phase, plan->steps[k + 1 + j].x, plan->steps[k + 1 + j].y);
                if (f[j].phase == 2) fingers.on &= ~(1u << f[j].slot); else fingers.on |= 1u << f[j].slot;
            }
            end->sent = (uint32_t)++published; ++moves;
            int active = 0; for (uint32_t j = 0; j < n; ++j) active += f[j].phase != 2;
            if (ups && !active && in_gesture) {
                double ms = (double)(ticks - gesture_start) * (double)timebase.numer / (double)timebase.denom / 1e6;
                record(i, "{\"event\":\"frostline-multitouch\",\"plan\":%d,\"frames\":%llu,\"fingers\":%u,\"ms\":%.1f,\"stage\":\"%s\"}",
                       plan_index, (unsigned long long)moves, n, ms, stage);
                in_gesture = 0;
            }
            /* canon4.12: multi-finger frames (lab 2 P119) on the same absolute schedule as L4-0073 */
            step_due += (uint64_t)s->delay_ms * 1000000ull * (timebase.numer ? timebase.denom : 1) / (timebase.numer ? timebase.numer : 1);
            sleep_until_ticks(step_due, &timebase);
            continue;
        }
        if (s->kind == CV_STEP_KEY_DOWN || s->kind == CV_STEP_KEY_UP) {
            /* keyboard events carry the keyboard service's sender id */
            uint64_t keyboard_id = cv_iohid_transport_keyboard_registry_id(i->transport);
            if (keyboard_id) sender_id = keyboard_id;
            char key_stage[96] = {0};
            event = make_key(context, fl_key_page(s->arg), s->reserved, s->kind == CV_STEP_KEY_DOWN, ticks, sender_id,
                             key_stage, sizeof(key_stage));
            if (event) record(i, "{\"event\":\"frostline-key\",\"plan\":%d,\"page\":%u,\"usage\":%u,"
                              "\"down\":%d,\"stage\":\"%s\"}", plan_index, fl_key_page(s->arg), s->reserved,
                              s->kind == CV_STEP_KEY_DOWN, key_stage);
        } else {
            phase = s->kind == CV_STEP_DOWN ? 0 : s->kind == CV_STEP_MOVE ? 1 : 2;
            if (phase == 0) {
                initial_seconds = (double)ticks * (double)timebase.numer / (double)timebase.denom / 1e9;
                in_gesture = 1; moves = 0;
                from_x = s->x; from_y = s->y;
                gesture_start = ticks;
            }
            char attribute_stage[96] = {0};
            tx = s->x + rdx; ty = s->y + rdy;   /* C69: rdx/rdy */
            if (i != &routed) display_to_scene(&tx, &ty);   /* C90 */
            event = make_touch(context, tx, ty, phase, ticks, initial_seconds, sender_id,
                               attribute_stage, sizeof(attribute_stage), -1, edge = fl_edge_of_touch(&plan_edges[0], phase, s->x, s->y));
            if (phase == 1) ++moves;
            if (phase == 2) { to_x = s->x; to_y = s->y; }
            if (!event) {
                record(i, "{\"event\":\"frostline-plan-abort\",\"plan\":%d,\"stage\":\"construct\","
                       "\"detail\":\"%s\"}", plan_index, attribute_stage);
                return EIO;
            }
        }
        if (!event) {
            record(i, "{\"event\":\"frostline-plan-abort\",\"plan\":%d,\"stage\":\"key-construct\"}",
                   plan_index);
            return EIO;
        }
        int error = publish_step(i, event, &audit, generation, ticks, &step_due, &pace);
        CFRelease(event);
        if (phase >= 0 && (!error || phase == 2)) {   /* a lift that did not go through may be a whole plan: its finger went down in one before */
            fingers.multi = 0; fingers.on = !error && phase == 2 ? 0 : fingers.on || phase != 1;
            fingers.at[0] = (struct cv_finger){tx, ty, 0, (uint32_t)phase, edge};
            touch_seen(0, phase, s->x, s->y);
        }
        if (s->kind == CV_STEP_KEY_DOWN && !error) key_is(&keys, fl_key_page(s->arg), s->reserved, 1);   /* the page alone: an owed key goes up with it */
        if (s->kind == CV_STEP_KEY_UP) key_is(&keys, fl_key_page(s->arg), s->reserved, error != 0);
        /* lab 4 L4-0096: a touch-down or key-down asks DisplayHost's pacing clock to sample every 2 ms until the response is
         * presented (genuine_ca_output.m cv_gca_input_boost, same process; looked up once, absent = no boost) */
        if (!error && (phase == 0 || s->kind == CV_STEP_KEY_DOWN)) {
            static void (*boost)(void); static int looked;
            if (!looked) { looked = 1; boost = (void (*)(void))dlsym(RTLD_DEFAULT, "cv_gca_input_boost"); }
            if (boost) boost();
        }
        if (error) {
            ++errors;
            record(i, "{\"event\":\"frostline-publish-error\",\"plan\":%d,\"step\":%u,\"errno\":%d}",
                   plan_index, k, error);
            if (error == EAGAIN) owe_lift(i, &audit, generation, context, initial_seconds, &fingers, &keys, pace.head, phase != 2 || goes_down);
            return error;
        }
        end->sent = (uint32_t)++published;
        input_activity();   /* canon4.12 */
        if (phase == 2 && in_gesture) {
            double ms = (double)(ticks - gesture_start) * (double)timebase.numer /
                        (double)timebase.denom / 1e6;
            record(i, "{\"event\":\"frostline-gesture\",\"plan\":%d,\"moves\":%llu,"
                   "\"from\":[%.1f,%.1f],\"to\":[%.1f,%.1f],\"ms\":%.1f,\"published\":%llu}",
                   plan_index, (unsigned long long)moves, from_x, from_y, to_x, to_y, ms,
                   (unsigned long long)published);
            in_gesture = 0;
        }
        step_due += (uint64_t)s->delay_ms * 1000000ull * (timebase.numer ? timebase.denom : 1) / (timebase.numer ? timebase.numer : 1);
        sleep_until_ticks(step_due, &timebase);
    }
    record(i, "{\"event\":\"frostline-plan-done\",\"plan\":%d,\"published\":%llu,\"errors\":%llu}",
           plan_index, (unsigned long long)published, (unsigned long long)errors);
    if (pace.late) {
        end->late_ms = (uint32_t)((double)pace.late * timebase.numer / timebase.denom / 1e6 + 0.5);
        record(i, "{\"event\":\"frostline-plan-stretched\",\"plan\":%d,\"ms\":%u}", plan_index, end->late_ms);
    }
    return 0;
}

/* Outcome file for the driver: /frames/frostline-plan-result-<n>.json (tmp + rename). LATE_MS: how much longer than planned the gesture took,
 * because the app read late; said only when it did. An "abort" says how much of the plan the app has: with 0 it may be sent again. */
static void write_plan_result(int plan_index, const char *status, int error, const struct plan_end *end) {
    char tmp[96], path[96], body[160];
    snprintf(tmp, sizeof(tmp), "/frames/.frostline-plan-result-%d.tmp", plan_index);
    snprintf(path, sizeof(path), "/frames/frostline-plan-result-%d.json", plan_index);
    int n = snprintf(body, sizeof(body), "{\"plan\":%d,\"status\":\"%s\",\"errno\":%d", plan_index, status, error);
    if (end->late_ms) n += snprintf(body + n, sizeof(body) - (size_t)n, ",\"stretched_ms\":%u", end->late_ms);
    if (error) n += snprintf(body + n, sizeof(body) - (size_t)n, ",\"sent\":%u", end->sent);
    n += snprintf(body + n, sizeof(body) - (size_t)n, "}\n");
    int fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0600);
    if (fd < 0) return;
    if (write(fd, body, (size_t)n) != n) { close(fd); unlink(tmp); return; }
    close(fd);
    rename(tmp, path);
}
static void write_result(int plan_index, const char *status, int error) { write_plan_result(plan_index, status, error, &(struct plan_end){0}); }

/* lab 2 C47: a system alert hosted by DisplayHost (arm-display/system_alert.m) is modal: while one is up it takes every
 * plan (a tap on one of its buttons answers it) and nothing reaches the app. Weak default: no alert module linked. */
__attribute__((weak)) int cv_system_alert_consume(double down_x, double down_y, double up_x, double up_y) {
    (void)down_x; (void)down_y; (void)up_x; (void)up_y; return 0;
}
/* The device's own settings travel as plans too, and no finger is in them: Settings, Control Center and a turned phone change
 * the appearance and the orientation under an alert on a device as well. */
static int plan_is_setting(const struct cv_plan *plan) {
    return plan->header.step_count == 1
        && (plan->steps[0].kind == CV_STEP_APPEARANCE || plan->steps[0].kind == CV_STEP_DEVICE_ORIENTATION);
}
static int system_alert_takes(const struct cv_plan *plan) {
    if (plan_is_setting(plan)) return 0;
    double dx = -1, dy = -1, ux = -1, uy = -1;
    for (uint32_t k = 0; k < plan->header.step_count; ++k) {
        const struct cv_plan_step *s = &plan->steps[k];
        int down = s->kind == CV_STEP_DOWN || (s->kind == CV_STEP_FINGER && s->reserved == 0);
        int up = s->kind == CV_STEP_UP || (s->kind == CV_STEP_FINGER && s->reserved == 2);
        if (down && dx < 0) { dx = s->x; dy = s->y; }
        if (up) { ux = s->x; uy = s->y; }
    }
    if (ux < 0) { ux = dx; uy = dy; }
    return cv_system_alert_consume(dx, dy, ux, uy);
}

/* lab 3 v169 (Track 6, idle wakeups): wait for the next plan on an inotify watch of CV_PLAN_DIR instead of an
 * 8 ms (2 ms after a plan) usleep poll. MEASURED on a still Settings screen (lab 3, k4426, 3x): the poll was the costliest
 * DisplayHost thread, 0.057 core of the device's 0.196, and its 112 timed waits/s (each one a darlingserver RPC that always
 * timed out) plus the /frames lookup behind every failed rename were most of the idle churn. The watch is added before the
 * first claim, so a plan published at any point wakes the reader: pickup is the event, not the next poll tick. Other /frames
 * names are filtered out; a 1 s re-check stays as a safety net.
 * lab 3 v176 (review of #1093): the watch is the shared fl_dir_watch.h. A queue overflow or a lost watch (directory moved,
 * deleted or replaced) reopens the watch and claims at once instead of waiting up to 1 s, a dead descriptor cannot spin, and
 * while the watch cannot be armed the reader keeps the old 2/8 ms cadence. FROSTLINE_PLAN_POLL=1 (a plain name in DisplayHost's
 * environment: run.py ROLLBACK_SWITCHES) keeps the old poll and opens nothing. */
#include "fl_dir_watch.h"

static int cv_plan_watch_match(const char *name, void *unused) {
    (void)unused;
    return !strncmp(name, "frostline-input-plan-", 21);
}

enum { CV_PLAN_WATCH_RECHECK_MS = 1000, CV_PLAN_OWED_RECHECK_MS = 20 };

/* after a plan that failed, e.g. a lease mid-renewal: half a second, in which a finger that is owed its lift still gets it */
static void back_off(void) {
    for (int n = 0; n < 50; ++n) { lift_owed(); usleep((useconds_t)(10000 / time_scale() ?: 1)); }
}

static void *run(void *context) {
    struct injector *i = context;
    struct cv_plan *plan = calloc(1, sizeof(*plan));
    if (!plan) return NULL;
    /* Plans 1, 2, 3, ... for the whole session: no count cap, no give-up while waiting for
     * the next plan, and a failed plan does not end input. */
    /* lab 4 L4-0096: the plan file is the input channel, so its pickup is part of every touch's latency (MEASURED: a 25 ms
     * poll added 0-25 ms, 12.5 ms on average, before the HID event existed). Poll every 2 ms for 3 s after a plan (gestures and
     * taps come in bursts) and every 8 ms otherwise: an open() that fails with ENOENT, 125-500 per second. A file found before
     * frostline.py finished writing it (O_EXCL create, then one write) reads short: it is re-read for up to 200 ms instead of
     * being consumed as an abort-read. */
    struct timespec last_plan = {0, 0};
    fl_dir_watch watch;   /* opened before the first claim: no plan published after this point is missed */
    fl_dir_watch_init(&watch, CV_PLAN_DIR, FL_IN_CLOSE_WRITE | FL_IN_MOVED_TO | FL_IN_CREATE, "plan", getenv("FROSTLINE_PLAN_POLL"));
    for (int index = 1; index <= INT_MAX - 1; ++index) {
        int pending = ENOENT;
        unsigned partial = 0;
        while (pending == ENOENT || pending == EAGAIN) {
            memset(plan, 0, sizeof(*plan));
            pending = read_plan(index, plan);
            if (pending == EAGAIN) {
                if (++partial > CV_PLAN_PARTIAL_RETRY_MS) { pending = EIO; break; }
                usleep(1000); continue;
            }
            if (pending == ENOENT) {
                struct timespec now; clock_gettime(CLOCK_MONOTONIC, &now);
                long long since = (long long)(now.tv_sec - last_plan.tv_sec) * 1000 + (now.tv_nsec - last_plan.tv_nsec) / 1000000;
                /* armed: the next plan event or the 1 s re-check; unarmed or forced: the old 2/8 ms poll; RESCAN: claim at once */
                fl_dir_watch_wait(&watch, last_plan.tv_sec && since < CV_PLAN_ACTIVE_MS ? CV_PLAN_POLL_ACTIVE_MS : CV_PLAN_POLL_MS,
                                  lift_owed() ? CV_PLAN_OWED_RECHECK_MS : CV_PLAN_WATCH_RECHECK_MS, cv_plan_watch_match, NULL);
            }
        }
        clock_gettime(CLOCK_MONOTONIC, &last_plan);
        char path[160];
        snprintf(path, sizeof(path), CV_PLAN_DIR "/frostline-input-plan-%d.taken", index);
        unlink(path);   /* consumed exactly once; keeps /frames bounded */
        if (pending == ECANCELED) {
            record(i, "{\"event\":\"frostline-plan-cancelled\",\"plan\":%d}", index);
            write_result(index, "cancelled", ECANCELED);
            snprintf(path, sizeof(path), CV_PLAN_DIR "/frostline-input-plan-%d.cancel", index);
            unlink(path);
            continue;
        }
        if (pending) {
            record(i, "{\"event\":\"frostline-plan-abort\",\"plan\":%d,\"stage\":\"read\",\"errno\":%d}",
                   index, pending);
            write_result(index, "abort-read", pending);
            continue;
        }
        if (system_alert_takes(plan)) {   /* lab 2 C47 */
            record(i, "{\"event\":\"frostline-plan-system-alert\",\"plan\":%d}", index);
            write_result(index, "done", 0);
            continue;
        }
        struct plan_end end = {0};
        int error = run_plan(i, index, plan, &end);
        if (error == PLAN_NO_WINDOW) { write_result(index, "no-window", ENXIO); continue; }
        if (error == PLAN_FINGER_DOWN) { write_result(index, "finger-down", EBUSY); continue; }
        write_plan_result(index, error ? "abort" : "done", error, &end);
        if (error) back_off();
    }
    fl_dir_watch_close(&watch);
    free(plan);
    return NULL;
}

int cv_iohid_touch_injector_start(struct cv_iohid_transport *transport,
    int (*read_live_lease)(void *, audit_token_t *, uint64_t *), void *lease_context,
    void (*record_json)(void *, const char *, size_t), void *record_context) {
    if (!transport || !read_live_lease || !record_json) return EINVAL;
    struct injector *i = calloc(1, sizeof(*i));
    if (!i) return ENOMEM;
    *i = (struct injector){.transport=transport, .read_live_lease=read_live_lease,
        .lease_context=lease_context, .record_json=record_json, .record_context=record_context};
    pthread_t thread;
    int error = pthread_create(&thread, NULL, run, i);
    if (!error) error = pthread_detach(thread);
    if (error) free(i);
    return error;
}
