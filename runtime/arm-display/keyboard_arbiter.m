/* Frostline: minimal UIKit keyboard arbiter (com.apple.UIKit.KeyboardManagement.hosted).
 *
 * On a real simulator SpringBoard hosts this NSXPC service. Without it,
 * +[_UIRemoteKeyboards createArbiterConnection] fails repeatedly and
 * -[_UIRemoteKeyboards queue_failedConnection:] resigns the focused text field
 * (lab 3 flow43: 180 failures in ~6 min), so hardware keys find no key-input delegate.
 *
 * This is an anonymous NSXPCListener in DisplayHost. Its endpoint's listener port is
 * admitted at the exact bootstrap name by display.c. The exported object
 * answers every request immediately and logs which methods UIKit actually calls.
 * The protocol mirrors _UIKeyboardArbitration as dumped from the live iOS 26.5
 * runtime in lab 3 flow46 (protocol_copyMethodDescriptionList + extended encodings).
 * No keyboard UI is hosted; the arbiter only keeps the app's keyboard session alive.
 */
#import <Foundation/Foundation.h>
#import <CoreGraphics/CoreGraphics.h>
#import <objc/runtime.h>
#import <objc/message.h>
#include <dlfcn.h>
#include <xpc/xpc.h>
#include <mach/mach.h>
#include <stdatomic.h>
#include <stdio.h>
#include <time.h>

@class _UIKeyboardChangedInformation, _UIKeyboardUIInformation, UIKBArbiterClientFocusContext, BKSAnimationFenceHandle;

@protocol FLKeyboardArbitration
- (void)retrieveDebugInformation:(void (^)(NSString *))completion;
- (void)retrieveMoreDebugInformationWithCompletion:(void (^)(NSArray *))completion;
- (void)setDeactivating:(BOOL)deactivating;
- (void)startArbitrationWithExpectedState:(_UIKeyboardChangedInformation *)state hostingPIDs:(NSArray *)pids
                               usingFence:(BOOL)fence withSuppression:(int)suppression
                              onConnected:(void (^)(_UIKeyboardChangedInformation *, _UIKeyboardUIInformation *, long long, BOOL))onConnected;
- (void)startArbitrationWithExpectedState:(_UIKeyboardChangedInformation *)state focusContext:(UIKBArbiterClientFocusContext *)context
                              hostingPIDs:(NSArray *)pids usingFence:(BOOL)fence withSuppression:(int)suppression
                              onConnected:(void (^)(_UIKeyboardChangedInformation *, _UIKeyboardUIInformation *, long long, BOOL))onConnected;
- (void)setWindowContextID:(unsigned int)contextID focusContext:(UIKBArbiterClientFocusContext *)context
               windowState:(unsigned long long)state withLevel:(double)level;
- (void)setWantsFencing:(BOOL)wantsFencing;
- (void)setClientFocusContext:(UIKBArbiterClientFocusContext *)context;
- (void)signalKeyboardChanged:(_UIKeyboardChangedInformation *)info onCompletion:(void (^)(void))completion;
- (void)signalKeyboardChangeComplete;
- (void)signalAutofillUIBringupWithCompletion:(void (^)(void))completion;
- (void)notifyIAVHeight:(double)height;
- (void)setWindowHostingPID:(int)pid active:(BOOL)active;
- (void)notifyHostedPIDsOfSuppression:(BOOL)suppressed;
- (void)transition:(NSString *)transition eventStage:(unsigned long long)stage withInfo:(NSDictionary *)info;
- (void)applicationShouldFocusWithBundle:(NSString *)bundle onCompletion:(void (^)(BOOL))completion;
- (void)focusApplicationWithProcessIdentifier:(int)pid context:(UIKBArbiterClientFocusContext *)context
                                 onCompletion:(void (^)(BOOL))completion;
- (void)focusApplicationWithProcessIdentifier:(int)pid context:(UIKBArbiterClientFocusContext *)context
                             stealingKeyboard:(BOOL)steal onCompletion:(void (^)(BOOL))completion;
- (void)setKeyboardTotalDisable:(BOOL)disable withFence:(BKSAnimationFenceHandle *)fence
              completionHandler:(void (^)(NSError *))completion;
- (void)signalEventSourceChanged:(long long)source completionHandler:(void (^)(void))completion;
- (void)userFirstTapOnKeyboard;
- (void)pointIsWithinKeyboardContent:(CGPoint)point onCompletion:(void (^)(BOOL))completion;
- (void)setAllVisibleFrames:(NSArray *)frames;
@end

static _Atomic long fl_arbiter_calls;
/* canon4.10 P98: the app's keyboard window context (UIRemoteKeyboardWindow in its _UIKeyboardWindowScene). SpringBoard
 * composites that context over the app where UIKit publishes its keyboard placeholder scene layer; host_scene.m reads
 * these (dlsym, any image) and hosts the context there. 0 = no keyboard window shown. */
__attribute__((visibility("default"), used)) _Atomic uint32_t frostline_keyboard_context_id;
__attribute__((visibility("default"), used)) _Atomic int frostline_keyboard_context_pid;
/* canon4.10 P107: CLOCK_MONOTONIC ns when the published context was set (the host waits 250 ms before hosting it) */
__attribute__((visibility("default"), used)) _Atomic uint64_t frostline_keyboard_context_since_ns;
static void fl_log(const char *selector, NSString *detail) {
    long n = atomic_fetch_add(&fl_arbiter_calls, 1) + 1;
    if (n <= 400)
        fprintf(stderr, "linux-display kb-arbiter call n=%ld sel=%s %s\n", n, selector,
                detail.UTF8String ?: "");
    else if (n == 401)
        fprintf(stderr, "linux-display kb-arbiter call-log-complete later-calls-not-logged=1\n");
}
#define FLC(x) ((x) ? NSStringFromClass(object_getClass((id)(x))) : @"nil")
#define FL_LOG(detail) fl_log(sel_getName(_cmd), (detail))

@interface FLKeyboardArbiter : NSObject <FLKeyboardArbitration, NSXPCListenerDelegate>
@end

/* lab 3 v176 (review of #1095): the keyboard context is display authority with no commit of its own. A change (set, or cleared
 * when the keyboard service's connection goes away) wakes DisplayHost's quiet clock, so the next sample folds it at once instead
 * of at the heartbeat. Looked up once; absent (no genuine CA output in this DisplayHost): nothing. */
static void fl_kb_authority_wake(void) {
    static void (*wake)(void); static dispatch_once_t once;
    dispatch_once(&once, ^{ wake = (void (*)(void))dlsym(RTLD_MAIN_ONLY, "cv_gca_pacing_authority_wake"); });
    if (wake) wake();
}

@implementation FLKeyboardArbiter
- (BOOL)listener:(NSXPCListener *)listener shouldAcceptNewConnection:(NSXPCConnection *)connection {
    (void)listener;
    NSXPCInterface *interface = [NSXPCInterface interfaceWithProtocol:@protocol(FLKeyboardArbitration)];
    connection.exportedInterface = interface;
    connection.exportedObject = self;
    int pid = connection.processIdentifier;
    connection.interruptionHandler = ^{ fprintf(stderr, "linux-display kb-arbiter connection-interrupted pid=%d\n", pid); };
    connection.invalidationHandler = ^{ fprintf(stderr, "linux-display kb-arbiter connection-invalidated pid=%d\n", pid);
        if (atomic_load(&frostline_keyboard_context_pid) == pid) { atomic_store(&frostline_keyboard_context_id, 0); fl_kb_authority_wake(); } };   /* P98 */
    [connection resume];
    fprintf(stderr, "linux-display kb-arbiter accept pid=%d classes changed=%d ui=%d focus=%d\n", pid,
            NSClassFromString(@"_UIKeyboardChangedInformation") != nil, NSClassFromString(@"_UIKeyboardUIInformation") != nil,
            NSClassFromString(@"UIKBArbiterClientFocusContext") != nil);
    return YES;
}
- (void)retrieveDebugInformation:(void (^)(NSString *))completion {
    FL_LOG(nil); if (completion) completion(@"frostline-keyboard-arbiter");
}
- (void)retrieveMoreDebugInformationWithCompletion:(void (^)(NSArray *))completion {
    FL_LOG(nil); if (completion) completion(@[]);
}
- (void)setDeactivating:(BOOL)deactivating { FL_LOG(([NSString stringWithFormat:@"value=%d", deactivating])); }
- (void)startArbitrationWithExpectedState:(_UIKeyboardChangedInformation *)state hostingPIDs:(NSArray *)pids
                               usingFence:(BOOL)fence withSuppression:(int)suppression
                              onConnected:(void (^)(_UIKeyboardChangedInformation *, _UIKeyboardUIInformation *, long long, BOOL))onConnected {
    FL_LOG(([NSString stringWithFormat:@"state=%@ pids=%@ fence=%d suppression=%d", FLC(state), pids, fence, suppression]));
    if (onConnected) onConnected(nil, nil, 0, NO);
}
- (void)startArbitrationWithExpectedState:(_UIKeyboardChangedInformation *)state focusContext:(UIKBArbiterClientFocusContext *)context
                              hostingPIDs:(NSArray *)pids usingFence:(BOOL)fence withSuppression:(int)suppression
                              onConnected:(void (^)(_UIKeyboardChangedInformation *, _UIKeyboardUIInformation *, long long, BOOL))onConnected {
    FL_LOG(([NSString stringWithFormat:@"state=%@ context=%@ pids=%@ fence=%d suppression=%d", FLC(state), FLC(context), pids, fence, suppression]));
    if (onConnected) onConnected(nil, nil, 0, NO);
}
- (void)setWindowContextID:(unsigned int)contextID focusContext:(UIKBArbiterClientFocusContext *)context
               windowState:(unsigned long long)state withLevel:(double)level {
    FL_LOG(([NSString stringWithFormat:@"context=%u state=%llu level=%g", contextID, state, level])); (void)context;
    uint32_t value = (state && level > 0) ? contextID : 0;   /* canon4.10 P98; P107: only a shown keyboard (level > 0) */
    if (value != atomic_load(&frostline_keyboard_context_id)) {
        struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts);
        atomic_store(&frostline_keyboard_context_since_ns, (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec);
    }
    uint32_t old = atomic_exchange(&frostline_keyboard_context_id, value);
    atomic_store(&frostline_keyboard_context_pid, value ? [NSXPCConnection currentConnection].processIdentifier : 0);
    if (old != value) {
        fprintf(stderr, "linux-display kb-arbiter keyboard-context=%u state=%llu level=%g\n", value, state, level);
        fl_kb_authority_wake();
    }
}
- (void)setWantsFencing:(BOOL)wantsFencing { FL_LOG(([NSString stringWithFormat:@"value=%d", wantsFencing])); }
- (void)setClientFocusContext:(UIKBArbiterClientFocusContext *)context { FL_LOG(([NSString stringWithFormat:@"%@", FLC(context)])); }
- (void)signalKeyboardChanged:(_UIKeyboardChangedInformation *)info onCompletion:(void (^)(void))completion {
    FL_LOG(([NSString stringWithFormat:@"%@", FLC(info)])); if (completion) completion();
}
- (void)signalKeyboardChangeComplete { FL_LOG(nil); }
- (void)signalAutofillUIBringupWithCompletion:(void (^)(void))completion { FL_LOG(nil); if (completion) completion(); }
- (void)notifyIAVHeight:(double)height { FL_LOG(([NSString stringWithFormat:@"height=%g", height])); }
- (void)setWindowHostingPID:(int)pid active:(BOOL)active { FL_LOG(([NSString stringWithFormat:@"pid=%d active=%d", pid, active])); }
- (void)notifyHostedPIDsOfSuppression:(BOOL)suppressed { FL_LOG(([NSString stringWithFormat:@"value=%d", suppressed])); }
- (void)transition:(NSString *)transition eventStage:(unsigned long long)stage withInfo:(NSDictionary *)info {
    FL_LOG(([NSString stringWithFormat:@"transition=%@ stage=%llu keys=%@", transition, stage, info.allKeys]));
}
- (void)applicationShouldFocusWithBundle:(NSString *)bundle onCompletion:(void (^)(BOOL))completion {
    FL_LOG(([NSString stringWithFormat:@"bundle=%@", bundle])); if (completion) completion(YES);
}
- (void)focusApplicationWithProcessIdentifier:(int)pid context:(UIKBArbiterClientFocusContext *)context
                                 onCompletion:(void (^)(BOOL))completion {
    FL_LOG(([NSString stringWithFormat:@"pid=%d", pid])); (void)context; if (completion) completion(YES);
}
- (void)focusApplicationWithProcessIdentifier:(int)pid context:(UIKBArbiterClientFocusContext *)context
                             stealingKeyboard:(BOOL)steal onCompletion:(void (^)(BOOL))completion {
    FL_LOG(([NSString stringWithFormat:@"pid=%d steal=%d", pid, steal])); (void)context; if (completion) completion(YES);
}
- (void)setKeyboardTotalDisable:(BOOL)disable withFence:(BKSAnimationFenceHandle *)fence
              completionHandler:(void (^)(NSError *))completion {
    FL_LOG(([NSString stringWithFormat:@"disable=%d", disable])); (void)fence; if (completion) completion(nil);
}
- (void)signalEventSourceChanged:(long long)source completionHandler:(void (^)(void))completion {
    FL_LOG(([NSString stringWithFormat:@"source=%lld", source])); if (completion) completion();
}
- (void)userFirstTapOnKeyboard { FL_LOG(nil); }
- (void)pointIsWithinKeyboardContent:(CGPoint)point onCompletion:(void (^)(BOOL))completion {
    FL_LOG(([NSString stringWithFormat:@"x=%g y=%g", point.x, point.y])); if (completion) completion(NO);
}
- (void)setAllVisibleFrames:(NSArray *)frames { FL_LOG(([NSString stringWithFormat:@"count=%lu", (unsigned long)frames.count])); }
@end

static NSXPCListener *fl_listener;
static FLKeyboardArbiter *fl_arbiter;

/* Starts the listener and returns a send right to its listener port (for the bootstrap). */
int cv_keyboard_arbiter_start(mach_port_t (*copy_listener_port)(xpc_endpoint_t), mach_port_t *port) {
    if (!copy_listener_port || !port) return EINVAL;
    @autoreleasepool {
        fl_arbiter = [FLKeyboardArbiter new];
        fl_listener = [NSXPCListener anonymousListener];
        fl_listener.delegate = fl_arbiter;
        [fl_listener resume];
        NSXPCListenerEndpoint *endpoint = fl_listener.endpoint;
        SEL getter = NSSelectorFromString(@"_endpoint");
        if (!endpoint || ![endpoint respondsToSelector:getter]) return ENOTSUP;
        xpc_endpoint_t xpc = ((xpc_endpoint_t (*)(id, SEL))objc_msgSend)(endpoint, getter);
        if (!xpc || xpc_get_type(xpc) != XPC_TYPE_ENDPOINT) return EPROTO;
        mach_port_t right = copy_listener_port(xpc);
        mach_port_type_t type = 0;
        if (!MACH_PORT_VALID(right) || mach_port_type(mach_task_self(), right, &type) || !(type & MACH_PORT_TYPE_SEND))
            return EIO;
        *port = right;
        fprintf(stderr, "linux-display kb-arbiter listening port=%u service=com.apple.UIKit.KeyboardManagement.hosted\n", right);
    }
    return 0;
}
