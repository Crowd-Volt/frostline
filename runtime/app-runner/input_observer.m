/* Read-only target/context evidence plus final UIApplication touch receipts.
 * The tap request is written externally only after the live frame is inspected. */
#import <UIKit/UIKit.h>
#import <QuartzCore/QuartzCore.h>
#import <objc/message.h>
#import <objc/runtime.h>
#import <dispatch/dispatch.h>

#include <stdio.h>
#include <time.h>

static void (*original_send_event)(id, SEL, UIEvent *);
static void (*original_layout_subviews)(id, SEL);
static volatile int snapshot_claimed;
static double installed_at;

static double monotonic_seconds(void) {
    struct timespec now = {0};
    clock_gettime(CLOCK_MONOTONIC, &now);
    return (double)now.tv_sec + (double)now.tv_nsec / 1e9;
}

static uint32_t context_id(UIWindow *window) {
    @try {
        for (NSString *name in @[@"contextId", @"contextID", @"_contextId", @"_contextID"]) {
            SEL selector = NSSelectorFromString(name);
            if ([window respondsToSelector:selector]) {
                uint32_t value = ((uint32_t (*)(id, SEL))objc_msgSend)(window, selector);
                if (value) return value;
            }
        }
        id layer = window.layer;
        SEL contextSelector = NSSelectorFromString(@"context");
        id context = [layer respondsToSelector:contextSelector] ?
            ((id (*)(id, SEL))objc_msgSend)(layer, contextSelector) : nil;
        for (NSString *name in @[@"contextId", @"contextID"]) {
            SEL selector = NSSelectorFromString(name);
            if ([context respondsToSelector:selector])
                return ((uint32_t (*)(id, SEL))objc_msgSend)(context, selector);
        }
    } @catch (__unused NSException *exception) {}
    return 0;
}

static NSDictionary *hit_record(UIWindow *window, CGPoint point) {
    UIView *hit = [window hitTest:point withEvent:nil];
    NSMutableArray *ancestry = [NSMutableArray array];
    for (UIView *view = hit; view && ancestry.count < 20; view = view.superview) {
        CGRect frame = [view convertRect:view.bounds toView:window];
        [ancestry addObject:@{ @"class": NSStringFromClass(view.class),
            @"frame": @[@(frame.origin.x), @(frame.origin.y), @(frame.size.width), @(frame.size.height)],
            @"label": view.accessibilityLabel ?: @"", @"identifier": view.accessibilityIdentifier ?: @"",
            @"interactive": @(view.userInteractionEnabled) }];
    }
    return @{ @"point": @[@(point.x), @(point.y)], @"hit": hit ? NSStringFromClass(hit.class) : @"",
              @"ancestry": ancestry };
}

static void capture_target_evidence(void) {
    @autoreleasepool {
        UIApplication *application = UIApplication.sharedApplication;
        UIWindow *window = application.keyWindow ?: application.windows.firstObject;
        if (!window) return;
        NSArray *points = @[
            [NSValue valueWithCGPoint:CGPointMake(160, 230)],
            [NSValue valueWithCGPoint:CGPointMake(160, 330)],
            [NSValue valueWithCGPoint:CGPointMake(40, 610)],
            [NSValue valueWithCGPoint:CGPointMake(100, 610)],
            [NSValue valueWithCGPoint:CGPointMake(160, 610)],
            [NSValue valueWithCGPoint:CGPointMake(220, 610)],
            [NSValue valueWithCGPoint:CGPointMake(280, 610)],
        ];
        NSMutableArray *hits = [NSMutableArray array];
        for (NSValue *value in points) [hits addObject:hit_record(window, value.CGPointValue)];
        uint32_t context = context_id(window);
        NSDictionary *record = @{ @"event": @"frostline-input-targets", @"context_id": @(context),
            @"window": NSStringFromClass(window.class),
            @"bounds": @[@(window.bounds.origin.x), @(window.bounds.origin.y),
                         @(window.bounds.size.width), @(window.bounds.size.height)],
            @"hits": hits, @"request_written": @NO };
        NSData *json = [NSJSONSerialization dataWithJSONObject:record options:NSJSONWritingPrettyPrinted error:NULL];
        [json writeToFile:@"/frames/verdict10-input-targets.json" atomically:NO];
        fprintf(stderr, "frostline-input-targets context=%u window=%s candidates=%lu request_written=0\n",
                context, NSStringFromClass(window.class).UTF8String, (unsigned long)hits.count);
    }
}

static void frostline_send_event(id self, SEL command, UIEvent *event) {
    NSMutableArray *rows = [NSMutableArray array];
    for (UITouch *touch in event.allTouches ?: [NSSet set]) {
        CGPoint point = [touch locationInView:touch.window];
        [rows addObject:@{ @"phase": @(touch.phase), @"x": @(point.x), @"y": @(point.y),
            @"view": touch.view ? NSStringFromClass(touch.view.class) : @"",
            @"window": touch.window ? NSStringFromClass(touch.window.class) : @"" }];
    }
    if (rows.count) {
        NSData *json = [NSJSONSerialization dataWithJSONObject:@{ @"event": @"frostline-uikit-sendEvent",
            @"touches": rows } options:0 error:NULL];
        if (json) fprintf(stderr, "frostline-input-receipt %.*s\n", (int)json.length, (const char *)json.bytes);
    }
    original_send_event(self, command, event);
}

static void frostline_layout_subviews(id self, SEL command) {
    original_layout_subviews(self, command);
    if (snapshot_claimed || monotonic_seconds() - installed_at < 150.0) return;
    UIWindow *window = [self isKindOfClass:UIWindow.class] ? self : [self window];
    if (!window || window.hidden || window.bounds.size.width < 300 || window.bounds.size.height < 600) return;
    if (__sync_bool_compare_and_swap(&snapshot_claimed, 0, 1)) capture_target_evidence();
}

__attribute__((constructor)) static void frostline_install_input_observer(void) {
    installed_at = monotonic_seconds();
    Method send = class_getInstanceMethod(UIApplication.class, @selector(sendEvent:));
    if (send) {
        original_send_event = (void (*)(id, SEL, UIEvent *))method_getImplementation(send);
        method_setImplementation(send, (IMP)frostline_send_event);
    }
    Method layout = class_getInstanceMethod(UIView.class, @selector(layoutSubviews));
    if (layout) {
        original_layout_subviews = (void (*)(id, SEL))method_getImplementation(layout);
        method_setImplementation(layout, (IMP)frostline_layout_subviews);
    }
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(150 * NSEC_PER_SEC)),
                   dispatch_get_main_queue(), ^{
        if (__sync_bool_compare_and_swap(&snapshot_claimed, 0, 1))
            capture_target_evidence();
    });
    fprintf(stderr, "frostline-input-observer sendEvent=%d layout=%d auto_request=0\n", send != NULL, layout != NULL);
}
