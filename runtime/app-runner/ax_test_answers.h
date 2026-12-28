// What a UI test is told about an app, where Apple's accessibility leaves it to a race or to a guess. In the app under a UI test only.
//
// 1. A tab keeps the name that the app gave it.
// SwiftUI names its tabs (accessibilityIdentifier) once an accessibility client asks the page for the first time. UIKit's accessibility copies
// the names from the tabs onto their buttons in one pass, half a second after the last change of the page, and never again by itself. A test
// asks about 1.1 s after the app is up. So the names are there or not by who is first. MEASURED with a SwiftUI app of four tabs under Apple's
// own test: the pass came first in 2 of 3 starts, and the buttons stayed without a name for good; of the apps that we compare with a Mac, the
// Mac has the names if the app was up within 2.2 s, and this phone had them in none. Here a tab that gets its name asks UIKit for another
// pass, by UIKit's own means: the buttons have it half a second later, in each start.
//
// 2. What lies under another process's page cannot be tapped.
// A document browser is drawn by another process into a view of the app. Asked for a point where an element can be tapped, Apple's code looks
// into the app's own window; the view of the other process has no answer there, so the search goes on behind it. MEASURED: the stand-in that
// UIKit lays behind a bar button of the browser was given as tappable, and a test's tap on it opened the menu in the browser's process; on a
// Mac the same test is told "not hittable" (3 of 3). Here an answer that lies under such a view counts only if the display says that the
// point belongs to the app (the other process draws nothing there); else the answer is that view, and the search goes on with the next point.
//
// FROSTLINE_AX_TEST_ANSWERS=0 in the app's environment = off.
#ifndef FL_AX_TEST_ANSWERS_H
#define FL_AX_TEST_ANSWERS_H
#import <UIKit/UIKit.h>
#include <dlfcn.h>
#include <mach-o/dyld.h>
#include <objc/message.h>
#include <objc/runtime.h>
#include <string.h>
#include "../linux-ui-observer/fl_image_name.h"

#pragma mark the name of a tab

static void (*at_name_set)(id, SEL, NSString *);

static void at_tab_named(id self, SEL _cmd, NSString *name) {
    at_name_set(self, _cmd, name);
    if (!name.length) return;
    Class loader = NSClassFromString(@"UIAccessibilityInformationLoader");
    SEL shared = NSSelectorFromString(@"sharedInstance"), again = NSSelectorFromString(@"setNeedsLoadAccessibilityInformation");
    id one = [loader respondsToSelector:shared] ? ((id (*)(id, SEL))objc_msgSend)(loader, shared) : nil;
    if ([one respondsToSelector:again]) ((void (*)(id, SEL))objc_msgSend)(one, again);   // UIKit gathers these: one pass for all tabs
}

#pragma mark under another process's page

typedef const struct __AXUIElement *ATElement;
static BOOL at_asked_for_point;   // main thread: only while a test's question for a point runs

// Another process's layer in this view at the point (in the window's coordinates), among what is shown.
static UIView *at_host_in(UIView *view, UIWindow *window, CGPoint point, int depth, int *left) {
    if (depth > 64 || (*left)-- <= 0 || view.hidden || view.alpha <= 0.01) return nil;
    BOOL inside = CGRectContainsPoint(view.bounds, [view convertPoint:point fromView:window]);
    if (!inside && view.clipsToBounds) return nil;
    if (inside && strstr(class_getName([view.layer class]), "LayerHost")) return view;
    for (UIView *below in view.subviews) {
        UIView *host = at_host_in(below, window, point, depth + 1, left);
        if (host) return host;
    }
    return nil;
}

// The same, only in what is drawn after `view`: the views in front of it, and in front of each view that holds it.
static UIView *at_host_over(UIView *view, UIWindow *window, CGPoint point) {
    int left = 4000;
    for (UIView *at = view; at.superview; at = at.superview) {
        BOOL behind = YES;   // the ones before it in the list lie behind it, unless their layer says otherwise
        for (UIView *other in at.superview.subviews) {
            if (other == at) { behind = NO; continue; }
            CGFloat mine = at.layer.zPosition, theirs = other.layer.zPosition;
            if (theirs < mine || (theirs == mine && behind)) continue;
            UIView *host = at_host_in(other, window, point, 0, &left);
            if (host) return host;
        }
    }
    return nil;
}

static UIView *at_view_of(id element) {
    for (int k = 0; element && k < 64; k++) {
        if ([element isKindOfClass:UIView.class]) return element;
        element = [element respondsToSelector:@selector(accessibilityContainer)] ? [element accessibilityContainer] : nil;
    }
    return nil;
}

// The window context that the display has at a point of the window, asked as Apple's own hit test asks (AXRuntime, attribute 91507); 0 = no answer.
static unsigned at_context_at(UIWindow *window, CGPoint point) {
    ATElement (*system_wide)(void) = (ATElement (*)(void))dlsym(RTLD_DEFAULT, "AXUIElementCreateSystemWide");
    CFTypeRef (*value)(int, const void *) = (CFTypeRef (*)(int, const void *))dlsym(RTLD_DEFAULT, "AXValueCreate");
    int (*ask)(ATElement, long, CFTypeRef, CFTypeRef *) = (int (*)(ATElement, long, CFTypeRef, CFTypeRef *))dlsym(RTLD_DEFAULT, "AXUIElementCopyParameterizedAttributeValue");
    if (!system_wide || !value || !ask) return 0;
    CGPoint shown = [window.screen.fixedCoordinateSpace convertPoint:point fromCoordinateSpace:window];
    ATElement all = system_wide();
    id where = CFBridgingRelease(value(1, &shown));
    CFTypeRef answer = NULL;
    if (all && where) ask(all, 91507, (__bridge CFTypeRef)@[where, @1], &answer);
    if (all) CFRelease(all);
    id context = CFBridgingRelease(answer);
    return [context isKindOfClass:NSNumber.class] ? [context unsignedIntValue] : 0;
}

static id (*at_window_finds)(id, SEL, CGPoint, id);

static id at_window_finds_shown(UIWindow *self, SEL _cmd, CGPoint point, id event) {
    id found = at_window_finds(self, _cmd, point, event);
    if (!found || !at_asked_for_point) return found;
    UIView *view = at_view_of(found), *host = view.window == self ? at_host_over(view, self, point) : nil;
    if (!host) return found;
    SEL own = NSSelectorFromString(@"_contextId");
    unsigned context = at_context_at(self, point);
    if (!context || ([self respondsToSelector:own] && context == ((unsigned (*)(id, SEL))objc_msgSend)(self, own))) return found;
    return host;
}

static CGPoint (*at_visible_point)(id, SEL, BOOL, BOOL);

static CGPoint at_visible_point_shown(id self, SEL _cmd, BOOL any, BOOL every) {
    static BOOL done;   // the window's own search comes with UIKit's accessibility bundle, which is there once a test asks
    if (!done && NSThread.isMainThread) {
        SEL finds = NSSelectorFromString(@"_accessibilityHitTest:withEvent:");
        Method method = class_getInstanceMethod(UIWindow.class, finds);
        done = YES;
        if (method) {
            at_window_finds = (id (*)(id, SEL, CGPoint, id))method_getImplementation(method);
            if (!class_addMethod(UIWindow.class, finds, (IMP)at_window_finds_shown, method_getTypeEncoding(method)))
                method_setImplementation(method, (IMP)at_window_finds_shown);
        }
    }
    BOOL before = at_asked_for_point;
    if (NSThread.isMainThread) at_asked_for_point = YES;
    CGPoint point = at_visible_point(self, _cmd, any, every);
    if (NSThread.isMainThread) at_asked_for_point = before;
    return point;
}

#pragma mark once Apple's accessibility is there

static void at_install(void) {
    static BOOL done;
    if (done) return;
    done = YES;
    SEL name = @selector(setAccessibilityIdentifier:), point = NSSelectorFromString(@"_accessibilityVisiblePointHitTestingAnyElement:shouldCheckAllWindows:");
    Method named = class_getInstanceMethod(UITabBarItem.class, name), visible = class_getInstanceMethod(NSObject.class, point);
    if (named) {
        at_name_set = (void (*)(id, SEL, NSString *))method_getImplementation(named);
        if (!class_addMethod(UITabBarItem.class, name, (IMP)at_tab_named, method_getTypeEncoding(named))) method_setImplementation(named, (IMP)at_tab_named);
    }
    if (visible) at_visible_point = (CGPoint (*)(id, SEL, BOOL, BOOL))method_setImplementation(visible, (IMP)at_visible_point_shown);
    fprintf(stderr, "frostline-ax test answers names=%d points=%d\n", named != NULL, visible != NULL);
}

static void at_image_added(const struct mach_header *header, intptr_t slide) {
    (void)slide;
    static int seen;
    if (seen) return;
    const char *name = fl_image_install_name(header);
    if (!name || !strstr(name, "/UIAccessibility.framework/")) return;
    seen = 1;
    dispatch_async(dispatch_get_main_queue(), ^{ at_install(); });   // later than the image's own classes and categories
}

static void at_start(void) {
    const char *asked = getenv("FROSTLINE_AX_TEST_ANSWERS");
    if (asked && !strcmp(asked, "0")) return;
    _dyld_register_func_for_add_image(at_image_added);   // for each image that is there, then for each new one
}
#endif
