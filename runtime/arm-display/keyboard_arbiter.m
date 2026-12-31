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
 *
 * iOS 27.2's UIKit frames this connection with BoardServices (keyboard_arbiter_frame.h): the arbiter's connections get the
 * FLKeyboardArbiterConnection subclass, whose decode entry point routes each message through fl_kb_frame_route first. A plain
 * (default runtime) message is forwarded exactly as received; a malformed or unexpected frame invalidates the connection.
 */
#import <Foundation/Foundation.h>
#import <CoreGraphics/CoreGraphics.h>
#import <objc/runtime.h>
#import <objc/message.h>
#include <dlfcn.h>
#include <xpc/xpc.h>
#include "keyboard_arbiter_frame.h"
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
- (void)requestDismissalOfFocusedKeyboard;   /* build 24C64 (READ); NSXPC refuses a call its interface does not list */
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
    if (n <= 400) {   /* the detail holds guest strings (a bundle id, a transition name): escaped, at most 512 bytes of it */
        char safe[4 * 512 + 1];
        fl_kb_escape(safe, sizeof safe, detail.UTF8String, 512);
        fprintf(stderr, "linux-display kb-arbiter call n=%ld sel=%s %s\n", n, selector, safe);
    }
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

/* 27.2 BoardServices framing. The entry point is Foundation's private -_decodeAndInvokeMessageWithEvent:reply:flags:, with
 * the type encoding MEASURED on 24B8117's Foundation (lab 6, 2026-12-19). A Foundation without that exact method keeps the plain
 * NSXPCConnection class, so today's behaviour. Only the arbiter's connections get the subclass. */
#define FL_KB_DECODE_TYPES "v40@0:8@16@24Q32"
static void (*fl_kb_decode_orig)(id, SEL, xpc_object_t, id, unsigned long long);
static const void *const fl_kb_state_key = &fl_kb_state_key;

static int fl_kb_type(xpc_object_t v) {
    if (!v) return FL_KB_T_NONE;
    xpc_type_t t = xpc_get_type(v);
    if (t == XPC_TYPE_STRING) return FL_KB_T_STRING;
    if (t == XPC_TYPE_DICTIONARY) return FL_KB_T_DICT;
    if (t == XPC_TYPE_UINT64) return FL_KB_T_UINT64;
    if (t == XPC_TYPE_BOOL) return FL_KB_T_BOOL;
    if (t == XPC_TYPE_DATA) return FL_KB_T_DATA;
    return FL_KB_T_OTHER;
}

/* Fills the route's input. A plain message costs two lookups and nothing else is read from it. */
static xpc_object_t fl_kb_frame_read(xpc_object_t ev, fl_kb_frame_in *in) {
    memset(in, 0, sizeof *in);
    if (!ev || xpc_get_type(ev) != XPC_TYPE_DICTIONARY) return nil;
    xpc_object_t control = xpc_dictionary_get_value(ev, FL_KB_KEY_CONTROL), wrapped = xpc_dictionary_get_value(ev, FL_KB_KEY_WRAPPED);
    in->bsxpc = fl_kb_type(control);
    in->wrapped = fl_kb_type(wrapped);
    if (in->bsxpc == FL_KB_T_NONE && in->wrapped == FL_KB_T_NONE) return nil;
    if (in->bsxpc == FL_KB_T_STRING) in->control = xpc_string_get_string_ptr(control);
    in->cid = fl_kb_type(xpc_dictionary_get_value(ev, FL_KB_KEY_CID));
    in->cidr = fl_kb_type(xpc_dictionary_get_value(ev, FL_KB_KEY_CIDR));
    in->internal = fl_kb_type(xpc_dictionary_get_value(ev, FL_KB_KEY_INTERNAL));
    in->outer_keys = xpc_dictionary_get_count(ev);
    if (in->wrapped != FL_KB_T_DICT) return nil;
    in->inner_keys = xpc_dictionary_get_count(wrapped);
    in->inner_framing = xpc_dictionary_get_value(wrapped, FL_KB_KEY_CONTROL) != nil || xpc_dictionary_get_value(wrapped, FL_KB_KEY_WRAPPED) != nil;
    xpc_object_t f = xpc_dictionary_get_value(wrapped, FL_KB_KEY_INNER_F), root = xpc_dictionary_get_value(wrapped, FL_KB_KEY_INNER_ROOT);
    in->inner_f = fl_kb_type(f);
    if (in->inner_f == FL_KB_T_UINT64) in->inner_flags = xpc_uint64_get_value(f);
    in->inner_root = fl_kb_type(root);
    if (in->inner_root == FL_KB_T_DATA) in->root_len = xpc_data_get_length(root);
    return wrapped;
}

/* A refusal names the keys it saw (names only, at most 16, each cut at 32 bytes and escaped: a key is guest-chosen and may hold
 * a newline), so a new frame shape is a log line away. */
#define FL_KB_KEYS_LOG_MAX (16 * (1 + 4 * 32) + 1)
static void fl_kb_keys(xpc_object_t d, char *buf, size_t cap) {
    buf[0] = 0;
    if (!d || xpc_get_type(d) != XPC_TYPE_DICTIONARY) return;
    __block size_t used = 0; __block int n = 0;
    xpc_dictionary_apply(d, ^bool(const char *key, xpc_object_t value) {
        (void)value;
        char name[4 * 32 + 1];
        fl_kb_escape(name, sizeof name, key, 32);
        int w = snprintf(buf + used, cap - used, "%s%s", n ? "," : "", name);
        if (w < 0 || (size_t)w >= cap - used) return false;
        used += (size_t)w;
        return ++n < 16;
    });
}

static void fl_kb_decode(id self, SEL cmd, xpc_object_t ev, id reply, unsigned long long flags) {
    fl_kb_frame_in in;
    xpc_object_t inner = fl_kb_frame_read(ev, &in);
    NSNumber *saved = objc_getAssociatedObject(self, fl_kb_state_key);
    int state = saved.intValue, before = state;
    const void *out = NULL; uint64_t out_flags = 0; const char *why = "";
    int route = fl_kb_frame_route(&in, &state, (__bridge const void *)ev, (__bridge const void *)inner, flags, &out, &out_flags, &why);
    if (state != before) objc_setAssociatedObject(self, fl_kb_state_key, @(state), OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    if (route == FL_KB_FRAME_PLAIN || route == FL_KB_FRAME_WRAPPED) {
        fl_kb_decode_orig(self, cmd, (__bridge xpc_object_t)out, reply, out_flags);
        return;
    }
    int pid = ((NSXPCConnection *)self).processIdentifier;
    if (route == FL_KB_FRAME_CONTROL) {
        fprintf(stderr, "linux-display kb-arbiter frame control=%s pid=%d\n", in.control, pid);
        return;
    }
    char outer_keys[FL_KB_KEYS_LOG_MAX], inner_keys[FL_KB_KEYS_LOG_MAX];
    fl_kb_keys(ev, outer_keys, sizeof outer_keys);
    fl_kb_keys(inner, inner_keys, sizeof inner_keys);
    fprintf(stderr, "linux-display kb-arbiter frame-refused pid=%d reason=%s outer=[%s] inner=[%s]\n", pid, why, outer_keys, inner_keys);
    [(NSXPCConnection *)self invalidate];
}

/* The subclass for the arbiter's connections, made once from the first connection's class; Nil when this Foundation has no
 * matching entry point. */
static Class fl_kb_connection_class(Class base) {
    static Class sub; static Class from; static dispatch_once_t once;
    dispatch_once(&once, ^{
        SEL sel = sel_registerName("_decodeAndInvokeMessageWithEvent:reply:flags:");
        Method m = class_getInstanceMethod(base, sel);
        const char *types = m ? method_getTypeEncoding(m) : NULL;
        if (types && !strcmp(types, FL_KB_DECODE_TYPES)) {
            Class c = objc_allocateClassPair(base, "FLKeyboardArbiterConnection", 0);
            if (c && class_addMethod(c, sel, (IMP)fl_kb_decode, types)) {
                fl_kb_decode_orig = (void (*)(id, SEL, xpc_object_t, id, unsigned long long))method_getImplementation(m);
                objc_registerClassPair(c);
                sub = c; from = base;
            }
        }
        fprintf(stderr, "linux-display kb-arbiter framing=%s base=%s\n", sub ? "on" : "off", class_getName(base));
    });
    return base == from ? sub : Nil;
}

@implementation FLKeyboardArbiter
- (BOOL)listener:(NSXPCListener *)listener shouldAcceptNewConnection:(NSXPCConnection *)connection {
    (void)listener;
    NSXPCInterface *interface = [NSXPCInterface interfaceWithProtocol:@protocol(FLKeyboardArbitration)];
    connection.exportedInterface = interface;
    connection.exportedObject = self;
    Class framed = fl_kb_connection_class(object_getClass(connection));
    if (framed) object_setClass(connection, framed);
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
    if (value) atomic_store(&frostline_keyboard_context_pid, [NSXPCConnection currentConnection].processIdentifier);   /* whose it is, before it is one */
    uint32_t old = atomic_exchange(&frostline_keyboard_context_id, value);
    if (!value) atomic_store(&frostline_keyboard_context_pid, 0);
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
/* Only noted: this arbiter does not drive its clients, so nobody is told to dismiss. */
- (void)requestDismissalOfFocusedKeyboard { FL_LOG(nil); }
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
