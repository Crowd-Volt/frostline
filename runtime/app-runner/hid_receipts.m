/* Read-only receipts on the genuine UIKit HID path. No action or JS invocation. */
#import <Foundation/Foundation.h>
#import <UIKit/UIKit.h>
#import <objc/message.h>
#import <objc/runtime.h>

#include <dlfcn.h>
#include <stdint.h>
#include <stdio.h>

typedef const void *CVHIDEventRef;
typedef uint32_t (*CVEventGetType)(CVHIDEventRef);
typedef uint64_t (*CVEventGetSenderID)(CVHIDEventRef);
typedef id (*CVEventGetBaseAttributes)(CVHIDEventRef);
typedef void (*CVIOHIDEventCallback)(void *, void *, const void *, CVHIDEventRef);
typedef void (*CVRegisterEventCallback)(const void *, CVIOHIDEventCallback, void *, void *);

static CVEventGetType event_get_type;
static CVEventGetSenderID event_get_sender;
static CVEventGetBaseAttributes event_get_attributes;
static CVIOHIDEventCallback registered_event_callback;
static CVRegisterEventCallback real_register_event_callback;

static void (*original_receive_internal)(id, SEL, CVHIDEventRef);
static void (*original_enqueue)(id, SEL, CVHIDEventRef);
static void (*original_dispatch)(id, SEL, id);
static void (*original_drain)(id, SEL, id);
static void (*original_signal)(id, SEL, NSInteger, NSInteger);
static id (*original_window_for_context)(id, SEL, uint32_t);

static uint32_t integer_selector(id object, NSArray<NSString *> *names) {
    for (NSString *name in names) {
        SEL selector = NSSelectorFromString(name);
        if ([object respondsToSelector:selector])
            return ((uint32_t (*)(id, SEL))objc_msgSend)(object, selector);
    }
    return 0;
}

static void event_receipt(const char *hop, CVHIDEventRef event) {
    uint32_t type = event && event_get_type ? event_get_type(event) : 0;
    uint64_t sender = event && event_get_sender ? event_get_sender(event) : 0;
    id attributes = event && event_get_attributes ? event_get_attributes(event) : nil;
    uint32_t context = integer_selector(attributes, @[@"contextID", @"contextId"]);
    uint32_t source = integer_selector(attributes, @[@"source"]);
    fprintf(stderr, "frostline-hid-receipt hop=%s type=%u sender=%llu context=%u source=%u event=%p attrs=%p\n",
            hop, type, (unsigned long long)sender, context, source, event, (__bridge void *)attributes);
}

static void frostline_receive_internal(id self, SEL command, CVHIDEventRef event) {
    event_receipt("receive-internal", event);
    original_receive_internal(self, command, event);
}

static void frostline_enqueue(id self, SEL command, CVHIDEventRef event) {
    event_receipt("environment-enqueue", event);
    original_enqueue(self, command, event);
}

static void frostline_dispatch(id self, SEL command, id events) {
    fprintf(stderr, "frostline-hid-receipt hop=dispatcher fetcher=%p class=%s\n",
            (__bridge void *)events, events ? NSStringFromClass([events class]).UTF8String : "");
    original_dispatch(self, command, events);
}

static void frostline_drain(id self, SEL command, id environment) {
    fprintf(stderr, "frostline-hid-receipt hop=drain-into-environment environment=%p class=%s\n",
            (__bridge void *)environment,
            environment ? NSStringFromClass([environment class]).UTF8String : "");
    original_drain(self, command, environment);
}

static void frostline_signal(id self, SEL command, NSInteger reason, NSInteger count) {
    fprintf(stderr, "frostline-hid-receipt hop=signal-events reason=%ld filtered_count=%ld\n",
            (long)reason, (long)count);
    original_signal(self, command, reason, count);
}

static id frostline_window_for_context(id self, SEL command, uint32_t context) {
    id window = original_window_for_context(self, command, context);
    fprintf(stderr, "frostline-hid-receipt hop=window-for-context context=%u window=%p class=%s\n",
            context, (__bridge void *)window,
            window ? NSStringFromClass([window class]).UTF8String : "");
    return window;
}

/* BackBoardServices registers the genuine UIKit trampoline through this IOKit
 * import.  Interposition preserves the registered target/refcon and calls the
 * exact callback after recording the decoded event at the boundary. */
static void frostline_iohid_callback(void *target, void *refcon, const void *service,
                                     CVHIDEventRef event) {
    event_receipt(service ? "iohid-callback-service" : "iohid-callback-no-service", event);
    CVIOHIDEventCallback callback = registered_event_callback;
    if (callback) callback(target, refcon, service, event);
}

static void frostline_register_event_callback(const void *client, CVIOHIDEventCallback callback,
                                               void *target, void *refcon) {
    if (!real_register_event_callback) {
        void *handle = dlopen("/System/Library/Frameworks/IOKit.framework/IOKit", RTLD_LAZY | RTLD_LOCAL);
        if (handle)
            real_register_event_callback = (CVRegisterEventCallback)dlsym(handle,
                "IOHIDEventSystemClientRegisterEventCallback");
    }
    registered_event_callback = callback;
    fprintf(stderr, "frostline-hid-hook function=IOHIDEventSystemClientRegisterEventCallback installed=%d client=%p callback=%p\n",
            real_register_event_callback ? 1 : 0, client, callback);
    if (real_register_event_callback)
        real_register_event_callback(client, frostline_iohid_callback, target, refcon);
}

#define DYLD_INTERPOSE(_replacement, _replacee) \
    __attribute__((used)) static struct { const void *replacement; const void *replacee; } \
    _interpose_##_replacee __attribute__((section("__DATA,__interpose"))) = { \
        (const void *)(uintptr_t)&_replacement, (const void *)(uintptr_t)&_replacee \
    }
extern void IOHIDEventSystemClientRegisterEventCallback(const void *, CVIOHIDEventCallback, void *, void *);
DYLD_INTERPOSE(frostline_register_event_callback, IOHIDEventSystemClientRegisterEventCallback);

static BOOL hook_instance(NSArray<NSString *> *classNames, NSString *selectorName,
                          IMP replacement, IMP *original) {
    SEL selector = NSSelectorFromString(selectorName);
    for (NSString *name in classNames) {
        Class cls = NSClassFromString(name);
        Method method = cls ? class_getInstanceMethod(cls, selector) : NULL;
        if (!method) continue;
        *original = method_getImplementation(method);
        method_setImplementation(method, replacement);
        fprintf(stderr, "frostline-hid-hook class=%s selector=%s installed=1\n",
                name.UTF8String, selectorName.UTF8String);
        return YES;
    }
    fprintf(stderr, "frostline-hid-hook classes=%s selector=%s installed=0\n",
            [[classNames componentsJoinedByString:@","] UTF8String], selectorName.UTF8String);
    return NO;
}

static BOOL hook_class(NSString *className, NSString *selectorName, IMP replacement, IMP *original) {
    Class cls = NSClassFromString(className);
    Method method = cls ? class_getClassMethod(cls, NSSelectorFromString(selectorName)) : NULL;
    if (!method) {
        fprintf(stderr, "frostline-hid-hook class=+%s selector=%s installed=0\n",
                className.UTF8String, selectorName.UTF8String);
        return NO;
    }
    *original = method_getImplementation(method);
    method_setImplementation(method, replacement);
    fprintf(stderr, "frostline-hid-hook class=+%s selector=%s installed=1\n",
            className.UTF8String, selectorName.UTF8String);
    return YES;
}

static void install_late_receipts(void) {
    hook_instance(@[@"UIEventFetcher"], @"_receiveHIDEventInternal:",
                  (IMP)frostline_receive_internal, (IMP *)&original_receive_internal);
    hook_instance(@[@"UIEventFetcher"], @"drainEventsIntoEnvironment:",
                  (IMP)frostline_drain, (IMP *)&original_drain);
    hook_instance(@[@"UIEventFetcher"], @"signalEventsAvailableWithReason:filteredEventCount:",
                  (IMP)frostline_signal, (IMP *)&original_signal);
    hook_class(@"UIWindow", @"_windowWithContextId:",
               (IMP)frostline_window_for_context, (IMP *)&original_window_for_context);
}

__attribute__((constructor)) static void frostline_install_hid_receipts(void) {
    event_get_type = (CVEventGetType)dlsym(RTLD_DEFAULT, "IOHIDEventGetType");
    event_get_sender = (CVEventGetSenderID)dlsym(RTLD_DEFAULT, "IOHIDEventGetSenderID");
    event_get_attributes = (CVEventGetBaseAttributes)dlsym(RTLD_DEFAULT, "BKSHIDEventGetBaseAttributes");
    hook_instance(@[@"UIEventFetcher", @"_UIEventFetcher"], @"_receiveHIDEventInternal:",
                  (IMP)frostline_receive_internal, (IMP *)&original_receive_internal);
    hook_instance(@[@"UIEventEnvironment", @"_UIEventEnvironment"], @"_enqueueHIDEvent:",
                  (IMP)frostline_enqueue, (IMP *)&original_enqueue);
    hook_instance(@[@"UIEventDispatcher", @"_UIEventDispatcher"], @"eventFetcherDidReceiveEvents:",
                  (IMP)frostline_dispatch, (IMP *)&original_dispatch);
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 15 * NSEC_PER_SEC), dispatch_get_main_queue(), ^{
        install_late_receipts();
    });
}
