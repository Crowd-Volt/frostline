// lab 2 C105: the system-wide accessibility server for UI tests (com.apple.iphone.axserver-systemwide).
//
// On a device backboardd serves it; XCTest's testmanagerd talks to it first (AXDisableAccessibilityOnTermination registers
// notification 9999 on the system-wide element, and its element-at-point, focused-application and application-list queries
// go there). Without it testmanagerd retries 30 times, gets kAXErrorServerNotFound and the runner fails "Failed to initialize
// for UI testing" (MEASURED lab 2 t46 w1-w3).
//
// This helper serves Apple's own protocol with Apple's own server code: AXRuntime's AXSimpleRuntimeManager with
// systemWideServer = YES registers through _AXUIElementRegisterSystemWideServerWithRunLoop (the MIG server source and the
// bootstrap check-in of com.apple.iphone.axserver-systemwide), and its block callbacks answer the requests. It runs as a
// hosted demand job that declares that one MachService, so DisplayHost reserves the name and moves the receive right to it
// at its check-in, like launchd. Frostline-specific state is only the application list: the pids of UIKit apps that
// registered their own AX server (com.apple.iphone.axserver, per pid) are read from DisplayHost's registry file
// ($LINUX_DISPLAY_AX_APPS, one "pid" per line, newest last); the newest live one is the focused/frontmost application.
//
// Requests are logged as `frostline-axsw` lines (kind, element id, attribute, answer), bounded; never any values.
#import <Foundation/Foundation.h>
#import <CoreFoundation/CoreFoundation.h>
#import <CoreGraphics/CoreGraphics.h>
#import <objc/runtime.h>
#import <dispatch/dispatch.h>
#import <objc/message.h>
#include <dlfcn.h>
#include <errno.h>
#include <math.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <mach/mach.h>
#include <notify.h>
#include <fcntl.h>   /* lab 2 C170 */
#include <poll.h>          /* lab 3 v134 */
#include <sys/socket.h>
#include <sys/un.h>
#include <pthread.h>
#include <sys/stat.h>
// the iOS SDK ships no <servers/bootstrap.h>
extern mach_port_t bootstrap_port;
extern kern_return_t bootstrap_check_in(mach_port_t, const char *, mach_port_t *);
extern kern_return_t bootstrap_look_up(mach_port_t, const char *, mach_port_t *);   /* lab 2 t119 */
#define FL_SCREEN_OUTSIDE 1
#include "../arm-display/screen_geometry.h"

typedef const struct __AXUIElement *AXUIElementRef;
static AXUIElementRef (*p_AXUIElementCreateApplication)(pid_t);
static AXUIElementRef (*p_AXUIElementCreateSystemWide)(void);
static int (*p_AXUIElementGetPid)(AXUIElementRef, pid_t *);
static int (*p_AXUIElementCopyElementAtPosition)(AXUIElementRef, float, float, AXUIElementRef *);
static unsigned long long fl_axsw_n;
static void (*p_AXBroadcastNotificationToAllClients)(int, AXUIElementRef, CFTypeRef);

static int fl_axsw_due(unsigned long long n) {
    if (n <= 200) return 1;
    while (n >= 10 && n % 10 == 0) n /= 10;
    return n == 1;
}

#define AXLOG(...) do { unsigned long long n_ = __atomic_add_fetch(&fl_axsw_n, 1, __ATOMIC_RELAXED); if (fl_axsw_due(n_)) { fprintf(stderr, "frostline-axsw n=%llu ", n_); \
    fprintf(stderr, __VA_ARGS__); fputc('\n', stderr); } } while (0)

// C125: AXRuntime's broadcast MIG handler needs the system-wide host's relayer. Without it incoming
// application notifications are acknowledged and discarded, including XCTest's event-loop idleness replies.
typedef void (*FLAXRelay)(int, pid_t, AXUIElementRef, CFTypeRef, void *);
static FLAXRelay p_AXBroadcastEventProcessNotification;
static int fl_sb_dump(void);   /* lab 2 t119 */
static void fl_axsw_relay(int notification, pid_t pid, AXUIElementRef element, CFTypeRef payload, void *context) {
    AXLOG("relay notification=%d pid=%d payload-type=%lu payload=%s", notification, pid, payload ? (unsigned long)CFGetTypeID(payload) : 0UL,
          payload && fl_sb_dump() ? [[(__bridge id)payload description] UTF8String] : "-");
    if(p_AXBroadcastEventProcessNotification)p_AXBroadcastEventProcessNotification(notification,pid,element,payload,context);
}

// The UIKit apps whose AX servers DisplayHost saw checked in (newest last), alive only.
static pid_t fl_sb_pid(void);   /* lab 2 t119 */
static NSArray<NSNumber *> *fl_axsw_apps(void) {
    NSMutableArray *out = [NSMutableArray array];
    pid_t sb = fl_sb_pid();   // lab 2 t119: SpringBoard's own AX server registers like an app's; it is never the frontmost app
    const char *path = getenv("LINUX_DISPLAY_AX_APPS");
    if (!path || !*path) path = "/frames/frostline-ax-apps.txt";   // run.py's path (jobs may not inherit the variable)
    FILE *f = fopen(path, "r");
    if (!f) return out;
    char line[64];
    while (fgets(line, sizeof(line), f)) {
        long pid = strtol(line, NULL, 10);
        if (pid <= 0 || pid == sb) continue;
        if (kill((pid_t)pid, 0) && errno == ESRCH) continue;
        NSNumber *p = @(pid);
        [out removeObject:p];
        [out addObject:p];
    }
    fclose(f);
    return out;
}

static id fl_axsw_app_element(NSNumber *pid) {
    if (!pid || !p_AXUIElementCreateApplication) return nil;
    AXUIElementRef e = p_AXUIElementCreateApplication(pid.intValue);
    return e ? CFBridgingRelease(e) : nil;
}

// lab 2 t119: SpringBoard's system alerts for XCUITest.
//
// On a device a system alert (tccd's permission prompt, any CFUserNotification) belongs to SpringBoard. XCTest reaches it
// (MEASURED, Xcode 27.2 XCUIAutomation/XCTAutomationSupport disassembly; Apple's log for Ice Cubes in the parity board):
//   1. XCUIApplication(bundleIdentifier: "com.apple.springboard").buttons["Allow"]: RunningBoard gives testmanagerd the pid
//      and state of com.apple.springboard, and XCTest snapshots that application (kAXXCAttributeUserTestingSnapshot).
//   2. Before each action on its target, -[XCAXClient_iOS interruptingUIElementsAffectingSnapshot:...] reads the system app's
//      kAXXCAttributeFocusedApplications, keeps each foreground one other than the target, waits for it to idle (AX actions
//      2042/2043, answered with notification 4002), and snapshots it for `identifier == 'NotificationShortLookView' OR
//      elementType == alert`. A hittable match runs the UI interruption monitors; the default one taps the button whose
//      userTestingAttributes contain "cancel-button", else the last "default-button" one.
// This program runs twice on the UI-test route: as FrostlineAXSystemWide (backboardd's system-wide server, as before) and as
// FrostlineSpringBoard (argv[0]), a demand job the system-wide one starts at its own start. The SpringBoard one has its own
// per-pid AX server, is named com.apple.springboard by DisplayHost's RunningBoard (runningboard_stub.m), writes its pid to
// /frames/frostline-springboard-pid, and serves the alert DisplayHost draws (/frames/frostline-system-alert.json, written by
// system_alert.m) as SpringBoard's tree: application > window > alert (label = title) > title and message texts, buttons.
// While an alert is up the system-wide server lists SpringBoard first among the focused applications and sends hit tests to
// it. Snapshots use UIAccessibility's snapshot dictionary (keys and value shapes MEASURED from an app's own reply). Attribute
// numbers come from AXRuntime itself (AXAttributeForXCAttribute). A synthesized tap on a button reaches DisplayHost's alert
// (iohid_touch_injector.m, the alert is modal for XCTest input). Switch: FROSTLINE_UITEST_SB_ALERT=0 (run.py) =
// LINUX_DISPLAY_SB_ALERT_AX=0 here: no SpringBoard job, none of this, as before.
// Logged: `frostline-axsw sb-*` lines with element kinds, attribute names and counts; never alert text.
typedef enum { FLSB_NONE = 0, FLSB_WINDOW = 1, FLSB_ALERT = 2, FLSB_TITLE = 3, FLSB_MESSAGE = 4, FLSB_BUTTON = 10 } FLSBKind;
#define FLSB_TAG 0x46534200ULL   /* "FSB" */
typedef struct {
    int visible; unsigned serial; NSString *title, *message;
    CGRect platter, title_frame, message_frame; int nbuttons; NSString *btitle[3]; CGRect bframe[3]; int bresp[3];
} fl_sb_alert;
static int fl_sb_on = -1;
static int fl_sb_enabled(void) {
    if (fl_sb_on < 0) { const char *v = getenv("LINUX_DISPLAY_SB_ALERT_AX"); fl_sb_on = v && !strcmp(v, "1"); }
    return fl_sb_on;
}
// The role of this process: the system-wide server (FrostlineAXSystemWide, backboardd's role) or SpringBoard
// (FrostlineSpringBoard, the same program under the SpringBoard job: its own per-pid AX server; argv[0] decides).
static int fl_role_sb;
#define FLSB_PID_FILE "/frames/frostline-springboard-pid"
static pid_t fl_sb_pid(void) {   // SpringBoard's pid as the SpringBoard helper wrote it, if it is alive
    FILE *f = fopen(FLSB_PID_FILE, "r"); long pid = 0;
    if (f) { if (fscanf(f, "%ld", &pid) != 1) pid = 0; fclose(f); }
    if (pid <= 0 || (kill((pid_t)pid, 0) && errno == ESRCH)) return 0;
    return (pid_t)pid;
}
static int fl_sb_dump(void) {
    const char *v = getenv("FROSTLINE_AXSW_SB_DUMP") ?: getenv("FROSTLINE_CHILD_ENV_FROSTLINE_AXSW_SB_DUMP");
    return v && !strcmp(v, "1");
}
// AXRuntime's own numbers for the XC attribute names (AXAttributeForXCAttribute), resolved once.
enum { XA_LABEL, XA_FRAME, XA_TRAITS, XA_IDENTIFIER, XA_CHILDREN, XA_PARENT, XA_ELEMENT_TYPE, XA_ELEMENT_BASE_TYPE, XA_AUTOMATION_TYPE,
       XA_IS_VISIBLE, XA_VISIBLE_FRAME, XA_VISIBLE_POINT, XA_CENTER_POINT, XA_IS_ELEMENT, XA_MAIN_WINDOW, XA_FOCUSED_APPS,
       XA_RUNNING_APPS, XA_APPLICATION, XA_IS_USER_INTERACTION, XA_VALUE, XA_WINDOW_CONTEXT, XA_WINDOW_DISPLAY, XA_CHILDREN_COUNT,
       XA_IS_REMOTE, XA_SYSTEM_PROPS, XA_PLACEHOLDER, XA_USER_TESTING_SNAPSHOT, XA_IS_VALID, XA_APP_ORIENTATION, XA_N };
static const char *fl_sb_xa_names[XA_N] = {
    "kAXXCAttributeLabel", "kAXXCAttributeFrame", "kAXXCAttributeTraits", "kAXXCAttributeIdentifier", "kAXXCAttributeChildren",
    "kAXXCAttributeParent", "kAXXCAttributeElementType", "kAXXCAttributeElementBaseType", "kAXXCAttributeAutomationType",
    "kAXXCAttributeIsVisible", "kAXXCAttributeVisibleFrame", "kAXXCAttributeVisiblePoint", "kAXXCAttributeCenterPoint",
    "kAXXCAttributeIsElement", "kAXXCAttributeMainWindow", "kAXXCAttributeFocusedApplications", "kAXXCAttributeRunningApplications",
    "kAXXCAttributeApplication", "kAXXCAttributeIsUserInteractionEnabled", "kAXXCAttributeValue", "kAXXCAttributeWindowContextId",
    "kAXXCAttributeWindowDisplayId", "kAXXCAttributeChildrenCount", "kAXXCAttributeIsRemoteElement",
    "kAXXCAttributeSystemAutomationProperties", "kAXXCAttributePlaceholderValue", "kAXXCAttributeUserTestingSnapshot",
    "kAXXCAttributeIsValid", "kAXXCAttributeApplicationOrientation" };
static long long fl_sb_xa[XA_N];
static NSString *(*p_AXXCAttributeForAttribute)(NSNumber *);
static void fl_sb_resolve(void *ax) {
    id (*forXC)(NSString *) = dlsym(ax, "AXAttributeForXCAttribute");
    p_AXXCAttributeForAttribute = dlsym(ax, "AXXCAttributeForAttribute");
    char line[1024]; size_t used = 0; line[0] = 0;
    for (int i = 0; i < XA_N; i++) {
        fl_sb_xa[i] = -1;
        const void **sym = (const void **)dlsym(ax, fl_sb_xa_names[i]);
        NSString *name = sym && *sym ? (__bridge NSString *)*sym : nil;
        id n = forXC && name ? forXC(name) : nil;
        if ([n isKindOfClass:NSNumber.class]) fl_sb_xa[i] = [n longLongValue];
        if (used + 48 < sizeof line) used += snprintf(line + used, sizeof line - used, "%s=%lld ", fl_sb_xa_names[i] + 14, fl_sb_xa[i]);
    }
    fprintf(stderr, "frostline-axsw sb-attributes %s\n", line);
}
static int fl_sb_xa_of(uint64_t attr) {
    for (int i = 0; i < XA_N; i++) if (fl_sb_xa[i] >= 0 && (uint64_t)fl_sb_xa[i] == attr) return i;
    return -1;
}
static const char *fl_sb_attr_name(uint64_t attr, char *buf, size_t size) {
    NSString *n = p_AXXCAttributeForAttribute ? p_AXXCAttributeForAttribute(@(attr)) : nil;
    if ([n isKindOfClass:NSString.class] && n.length) snprintf(buf, size, "%s", n.UTF8String + ([n hasPrefix:@"kAXXCAttribute"] ? 14 : 0));
    else snprintf(buf, size, "%llu", (unsigned long long)attr);
    return buf;
}

static CGRect fl_sb_rect(id v) {
    NSArray *a = [v isKindOfClass:NSArray.class] ? v : nil;
    if (a.count != 4) return CGRectMake(0, 0, 0, 0);
    return CGRectMake([a[0] doubleValue], [a[1] doubleValue], [a[2] doubleValue], [a[3] doubleValue]);
}
static int fl_sb_rect_empty(CGRect r) { return !(r.size.width > 0 && r.size.height > 0); }
static int fl_sb_rect_has(CGRect r, double x, double y) {
    return !fl_sb_rect_empty(r) && x >= r.origin.x && y >= r.origin.y && x < r.origin.x + r.size.width && y < r.origin.y + r.size.height;
}
static CGRect fl_sb_union(CGRect a, CGRect b) {
    if (fl_sb_rect_empty(a)) return b;
    if (fl_sb_rect_empty(b)) return a;
    double x0 = fmin(a.origin.x, b.origin.x), y0 = fmin(a.origin.y, b.origin.y);
    double x1 = fmax(a.origin.x + a.size.width, b.origin.x + b.size.width), y1 = fmax(a.origin.y + a.size.height, b.origin.y + b.size.height);
    return CGRectMake(x0, y0, x1 - x0, y1 - y0);
}

// The alert DisplayHost shows now (re-read when the state file changes).
static fl_sb_alert fl_sb_cur;
static struct timespec fl_sb_mtime; static off_t fl_sb_size = -1;
static pthread_mutex_t fl_sb_lock = PTHREAD_MUTEX_INITIALIZER;
static int fl_sb_read(fl_sb_alert *out) {
    pthread_mutex_lock(&fl_sb_lock);
    struct stat st;
    const char *path = getenv("LINUX_DISPLAY_SYSTEM_ALERT_STATE") ?: "/frames/frostline-system-alert.json";
    if (stat(path, &st)) { fl_sb_cur = (fl_sb_alert){0}; fl_sb_size = -1; }
    else if (st.st_size != fl_sb_size || st.st_mtimespec.tv_sec != fl_sb_mtime.tv_sec || st.st_mtimespec.tv_nsec != fl_sb_mtime.tv_nsec) {
        fl_sb_size = st.st_size; fl_sb_mtime = st.st_mtimespec;
        fl_sb_alert s = {0};
        NSData *data = [NSData dataWithContentsOfFile:@(path)];
        NSDictionary *d = data ? [NSJSONSerialization JSONObjectWithData:data options:0 error:nil] : nil;
        if ([d isKindOfClass:NSDictionary.class] && [d[@"state"] isEqual:@"visible"]) {
            s.visible = 1; s.serial = [d[@"serial"] unsignedIntValue];
            s.title = [d[@"title"] isKindOfClass:NSString.class] ? d[@"title"] : @"";
            s.message = [d[@"message"] isKindOfClass:NSString.class] ? d[@"message"] : @"";
            NSArray *bs = [d[@"buttons"] isKindOfClass:NSArray.class] ? d[@"buttons"] : @[];
            for (NSDictionary *b in bs) {
                if (s.nbuttons >= 3 || ![b isKindOfClass:NSDictionary.class]) break;
                s.btitle[s.nbuttons] = [b[@"title"] isKindOfClass:NSString.class] ? b[@"title"] : @"";
                s.bframe[s.nbuttons] = fl_sb_rect(b[@"frame"]); s.bresp[s.nbuttons] = [b[@"response"] intValue];
                s.nbuttons++;
            }
            s.platter = fl_sb_rect(d[@"platter"]); s.title_frame = fl_sb_rect(d[@"title_frame"]); s.message_frame = fl_sb_rect(d[@"message_frame"]);
            if (fl_sb_rect_empty(s.platter))   // a host without the t117 frames: the buttons' bounds, as the alert's smallest box
                for (int i = 0; i < s.nbuttons; i++) s.platter = fl_sb_union(s.platter, s.bframe[i]);
        }
        fl_sb_cur = s;
        fprintf(stderr, "frostline-axsw sb-alert visible=%d serial=%u buttons=%d platter=%.0f,%.0f,%.0fx%.0f\n", s.visible, s.serial,
                s.nbuttons, s.platter.origin.x, s.platter.origin.y, s.platter.size.width, s.platter.size.height);
    }
    *out = fl_sb_cur;
    pthread_mutex_unlock(&fl_sb_lock);
    return out->visible && fl_sb_enabled();
}

// Elements: the application (the helper's own app element, ids 0/1) and FSB-tagged children; b = the alert's serial, so an
// element of an alert that is gone answers nothing (kAXErrorInvalidUIElement for XCTest: the alert no longer exists).
static AXUIElementRef (*p_AXUIElementCreateWithID)(uint64_t, uint64_t);
static void (*p_AXPushNotificationToSystemForBroadcast)(int, AXUIElementRef, CFTypeRef);   // as an app posts (system-wide relays it)
static id fl_sb_own(AXUIElementRef e) { return e ? CFBridgingRelease(e) : nil; }
static id fl_sb_element(int kind, unsigned serial) {
    if (!p_AXUIElementCreateWithID) return nil;
    return fl_sb_own(p_AXUIElementCreateWithID(FLSB_TAG | (uint64_t)kind, (uint64_t)serial + 1));
}
static id fl_sb_app_element(void) {
    return p_AXUIElementCreateApplication ? fl_sb_own(p_AXUIElementCreateApplication(getpid())) : nil;
}
static int fl_sb_kind(uint64_t a, uint64_t b, const fl_sb_alert *s) {
    if ((a & ~0xffULL) != FLSB_TAG) return FLSB_NONE;
    if (!s->visible || b != (uint64_t)s->serial + 1) return -1;   // stale
    int k = (int)(a & 0xff);
    if (k >= FLSB_BUTTON && k - FLSB_BUTTON >= s->nbuttons) return -1;
    return k;
}
static id fl_sb_rect_value(CGRect r) { return [NSValue valueWithBytes:&r objCType:@encode(CGRect)]; }
static id fl_sb_point_value(double x, double y) { CGPoint p = CGPointMake(x, y); return [NSValue valueWithBytes:&p objCType:@encode(CGPoint)]; }
static CGRect fl_sb_frame(int kind, const fl_sb_alert *s) {
    switch (kind) {
    case FLSB_WINDOW: return CGRectMake(0, 0, FL_SCREEN_PT_W, FL_SCREEN_PT_H);
    case FLSB_ALERT: return s->platter;
    case FLSB_TITLE: return s->title_frame;
    case FLSB_MESSAGE: return s->message_frame;
    default: return kind >= FLSB_BUTTON ? s->bframe[kind - FLSB_BUTTON] : CGRectMake(0, 0, 0, 0);
    }
}
// UIKit's automation types (XCTElementTypeFromAXAutomationType: 1 application, 2 window, 6 alert, 9 button, 48 static text)
static int fl_sb_automation_type(int kind) {
    switch (kind) { case FLSB_NONE: return 1; case FLSB_WINDOW: return 2; case FLSB_ALERT: return 6;
                    case FLSB_TITLE: case FLSB_MESSAGE: return 48; default: return 9; }
}
// XCTest's default interruption handler taps a button whose userTestingAttributes contain "cancel-button" if there is one, else
// the last "default-button" one. On Apple's simulator it dismisses the notification prompt with "Allow" after finding no cancel
// button (MEASURED, parity board Ice Cubes log). So the positive button is the default one: Other when the alert has it, else
// Default (system_alert.m's `allow` policy uses the same rule), and no button is marked cancel.
static NSArray *fl_sb_user_testing(int kind, const fl_sb_alert *s) {
    if (kind < FLSB_BUTTON) return nil;
    int positive = -1;
    for (int i = 0; i < s->nbuttons; i++) if (s->bresp[i] == 2) positive = i;
    if (positive < 0) for (int i = 0; i < s->nbuttons; i++) if (s->bresp[i] == 0) positive = i;
    if (positive < 0 && s->nbuttons == 1) positive = 0;
    return kind - FLSB_BUTTON == positive ? @[@"default-button"] : @[];
}
static NSArray *fl_sb_children(int kind, const fl_sb_alert *s) {
    NSMutableArray *c = [NSMutableArray array];
    if (kind == FLSB_NONE) { id w = fl_sb_element(FLSB_WINDOW, s->serial); if (w) [c addObject:w]; }
    else if (kind == FLSB_WINDOW) { id a = fl_sb_element(FLSB_ALERT, s->serial); if (a) [c addObject:a]; }
    else if (kind == FLSB_ALERT) {
        if (s->title.length) { id e = fl_sb_element(FLSB_TITLE, s->serial); if (e) [c addObject:e]; }
        if (s->message.length) { id e = fl_sb_element(FLSB_MESSAGE, s->serial); if (e) [c addObject:e]; }
        for (int i = 0; i < s->nbuttons; i++) { id e = fl_sb_element(FLSB_BUTTON + i, s->serial); if (e) [c addObject:e]; }
    }
    return c;
}
static unsigned long long fl_sb_traits(int kind) {
    // UIAccessibilityTraitButton 1, StaticText 64; the alert and window carry none
    return kind >= FLSB_BUTTON ? 1ULL : (kind == FLSB_TITLE || kind == FLSB_MESSAGE) ? 64ULL : 0ULL;
}
static id fl_sb_value(int kind, int xa, const fl_sb_alert *s) {
    CGRect f = kind == FLSB_NONE ? CGRectMake(0, 0, FL_SCREEN_PT_W, FL_SCREEN_PT_H) : fl_sb_frame(kind, s);
    switch (xa) {
    case XA_LABEL:
        if (kind == FLSB_ALERT || kind == FLSB_TITLE) return s->title;
        if (kind == FLSB_MESSAGE) return s->message;
        if (kind >= FLSB_BUTTON) return s->btitle[kind - FLSB_BUTTON];
        return kind == FLSB_NONE ? @"SpringBoard" : nil;
    case XA_FRAME: case XA_VISIBLE_FRAME: return fl_sb_rect_empty(f) ? nil : fl_sb_rect_value(f);
    case XA_CENTER_POINT: case XA_VISIBLE_POINT:
        return fl_sb_rect_empty(f) ? nil : fl_sb_point_value(f.origin.x + f.size.width / 2, f.origin.y + f.size.height / 2);
    case XA_TRAITS: return @(fl_sb_traits(kind));
    case XA_ELEMENT_TYPE: case XA_ELEMENT_BASE_TYPE: {   // UIKit's class names, as an app's own snapshot carries them
        static NSString *const names[] = { @"UIApplication", @"UIWindow", @"UIAlertControllerView", @"UILabel", @"UILabel" };
        return kind >= FLSB_BUTTON ? @"UIButton" : names[kind];
    }
    case XA_AUTOMATION_TYPE: return @(fl_sb_automation_type(kind));
    case XA_IDENTIFIER: return @"";
    case XA_IS_VISIBLE: case XA_IS_VALID: return @YES;
    case XA_IS_ELEMENT: return @(kind >= FLSB_TITLE);
    case XA_IS_USER_INTERACTION: return @(kind != FLSB_TITLE && kind != FLSB_MESSAGE);
    case XA_IS_REMOTE: return @NO;
    case XA_CHILDREN: return fl_sb_children(kind, s);
    case XA_CHILDREN_COUNT: return @(fl_sb_children(kind, s).count);
    case XA_PARENT:
        if (kind == FLSB_WINDOW) return fl_sb_app_element();
        if (kind == FLSB_ALERT) return fl_sb_element(FLSB_WINDOW, s->serial);
        return kind == FLSB_NONE ? nil : fl_sb_element(FLSB_ALERT, s->serial);
    case XA_MAIN_WINDOW: return kind == FLSB_NONE ? fl_sb_element(FLSB_WINDOW, s->serial) : nil;
    case XA_APPLICATION: return fl_sb_app_element();
    case XA_WINDOW_DISPLAY: return @0;
    case XA_APP_ORIENTATION: return @1;
    default: return nil;
    }
}
// Attribute requests on an element of ours (kind) or on the application (kind FLSB_NONE, only while an alert is up).
static id fl_sb_attribute(int kind, uint64_t attr, const fl_sb_alert *s, int *handled) {
    int xa = fl_sb_xa_of(attr);
    *handled = 0;
    if (kind == FLSB_NONE && xa != XA_CHILDREN && xa != XA_MAIN_WINDOW && xa != XA_CHILDREN_COUNT && xa != XA_AUTOMATION_TYPE) return nil;
    *handled = 1;
    if (xa < 0) {
        // userTestingAttributes has no XC name: answer it by AXRuntime's name for the number (logged once per number)
        char nb[96]; fl_sb_attr_name(attr, nb, sizeof nb);
        if (strstr(nb, "UserTesting") && kind >= FLSB_BUTTON) return fl_sb_user_testing(kind, s);
        return nil;
    }
    return fl_sb_value(kind, xa, s);
}

// The snapshot (kAXXCAttributeUserTestingSnapshot, parameterized): UIAccessibility's dictionary per node, as an app's own reply
// has it (MEASURED t119 b1, FluffyChat): the element, its requested attributes (NSNumber keys), its children and their count.
// A node's Parent attribute is a stub of the parent node (its element and attributes, whose own Parent is a bare element):
// XCTest finds an interrupting alert's application through it.
static NSMutableDictionary *fl_sb_node_attrs(int kind, const fl_sb_alert *s, NSArray *attrs, id parentStub) {
    NSMutableDictionary *ad = [NSMutableDictionary dictionary];
    for (id at in attrs) {
        if (![at isKindOfClass:NSNumber.class]) continue;
        int xa = fl_sb_xa_of([at unsignedLongLongValue]);
        if (xa == XA_CHILDREN || xa == XA_USER_TESTING_SNAPSHOT) continue;
        id v = nil;
        if (xa == XA_PARENT) v = parentStub;
        else if (xa < 0) { char nb[96]; fl_sb_attr_name([at unsignedLongLongValue], nb, sizeof nb);
                           if (strstr(nb, "UserTesting")) v = fl_sb_user_testing(kind, s); }
        else if (kind == FLSB_NONE && xa == XA_LABEL) v = @"SpringBoard";
        else v = fl_sb_value(kind, xa, s);
        if (v) ad[at] = v;
    }
    return ad;
}
static NSDictionary *fl_sb_snapshot(int kind, const fl_sb_alert *s, NSArray *attrs, int depth, int *nodes, id parentStub) {
    id el = kind == FLSB_NONE ? fl_sb_app_element() : fl_sb_element(kind, s->serial);
    if (!el) return nil;
    NSMutableDictionary *ad = fl_sb_node_attrs(kind, s, attrs, parentStub);
    (*nodes)++;
    NSMutableArray *kids = [NSMutableArray array];
    if (depth < 8 && s->visible) {
        int ck[8]; int n = 0;
        if (kind == FLSB_NONE) ck[n++] = FLSB_WINDOW;
        else if (kind == FLSB_WINDOW) ck[n++] = FLSB_ALERT;
        else if (kind == FLSB_ALERT) {
            if (s->title.length) ck[n++] = FLSB_TITLE;
            if (s->message.length) ck[n++] = FLSB_MESSAGE;
            for (int i = 0; i < s->nbuttons; i++) ck[n++] = FLSB_BUTTON + i;
        }
        // this node as its children's Parent: its attributes, its own Parent reduced to the bare element
        NSMutableDictionary *stubAttrs = [ad mutableCopy];
        for (id at in attrs) if ([at isKindOfClass:NSNumber.class] && fl_sb_xa_of([at unsignedLongLongValue]) == XA_PARENT) {
            id p = ad[at]; if ([p isKindOfClass:NSDictionary.class]) stubAttrs[at] = p[@"UIAccessibilitySnapshotKeyElement"]; }
        NSDictionary *stub = @{ @"UIAccessibilitySnapshotKeyElement": el, @"UIAccessibilitySnapshotKeyAttributes": stubAttrs };
        for (int i = 0; i < n; i++) { NSDictionary *c = fl_sb_snapshot(ck[i], s, attrs, depth + 1, nodes, stub); if (c) [kids addObject:c]; }
    }
    return @{ @"UIAccessibilitySnapshotKeyElement": el, @"UIAccessibilitySnapshotKeyAttributes": ad,
              @"UIAccessibilitySnapshotKeyChildren": kids, @"UIAccessibilitySnapshotKeyChildrenCount": @(kids.count) };
}

// Diagnostic (lab, FROSTLINE_AXSW_SB_DUMP=1): the parameters XCTest sends and, for the same parameters, the frontmost app's
// own snapshot, as a property list in /frames (labels included: lab apps only). Up to 3 dumps.
static id fl_sb_plistable(id v, int depth) {
    if (depth > 40) return @"<deep>";
    if ([v isKindOfClass:NSDictionary.class]) {
        NSMutableDictionary *o = [NSMutableDictionary dictionary];
        for (id k in v) o[[k description]] = fl_sb_plistable(v[k], depth + 1) ?: @"<nil>";
        return o;
    }
    if ([v isKindOfClass:NSArray.class]) {
        NSMutableArray *o = [NSMutableArray array];
        for (id x in v) [o addObject:fl_sb_plistable(x, depth + 1) ?: @"<nil>"];
        return o;
    }
    if ([v isKindOfClass:NSString.class] || [v isKindOfClass:NSNumber.class] || [v isKindOfClass:NSData.class]) return v;
    return [NSString stringWithFormat:@"<%s> %@", object_getClassName(v), [v description]];
}
static int (*p_AXUIElementCopyParameterizedAttributeValue)(AXUIElementRef, long, CFTypeRef, CFTypeRef *);
static void fl_sb_dump_request(uint64_t attr, id param) {
    static int dumps;
    if (!fl_sb_dump() || dumps >= 3) return;
    int n = ++dumps;
    NSMutableDictionary *out = [NSMutableDictionary dictionary];
    out[@"attr"] = @(attr); out[@"param"] = fl_sb_plistable(param, 0) ?: @"<nil>";
    NSMutableDictionary *names = [NSMutableDictionary dictionary];
    NSArray *attrs = [param isKindOfClass:NSDictionary.class] ? param[@"attributes"] : nil;
    for (id at in [attrs isKindOfClass:NSArray.class] ? attrs : @[]) {
        char nb[96]; if ([at isKindOfClass:NSNumber.class]) names[[at description]] = @(fl_sb_attr_name([at unsignedLongLongValue], nb, sizeof nb));
    }
    out[@"names"] = names;
    NSNumber *front = fl_axsw_apps().lastObject;
    id app = fl_axsw_app_element(front);
    if (app && p_AXUIElementCopyParameterizedAttributeValue) {
        CFTypeRef v = NULL;
        int err = p_AXUIElementCopyParameterizedAttributeValue((__bridge AXUIElementRef)app, (long)attr, (__bridge CFTypeRef)param, &v);
        out[@"app_pid"] = front; out[@"app_err"] = @(err);
        if (v) { out[@"app_reply"] = fl_sb_plistable((__bridge id)v, 0) ?: @"<nil>"; CFRelease(v); }
    }
    NSString *path = [NSString stringWithFormat:@"/frames/frostline-axsw-sb-dump-%d.plist", n];
    NSData *pl = [NSPropertyListSerialization dataWithPropertyList:out format:NSPropertyListXMLFormat_v1_0 options:0 error:nil];
    BOOL ok = pl && [pl writeToFile:path atomically:YES];
    fprintf(stderr, "frostline-axsw sb-dump n=%d attr=%llu ok=%d bytes=%lu\n", n, (unsigned long long)attr, ok, (unsigned long)pl.length);
}

// lab 2 t120: XCTest's automation session for SpringBoard. Every UIKit process calls XCTTargetBootstrap() at launch (UIKitCore links
// it): the process registers with testmanagerd (com.apple.dt.xctestd.target) when testmanagerd posts its availability, and on request
// loads XCTAutomationSupport and serves XCTest's queries in-process (remote query evaluation). Apple's SpringBoard is a UIKit app and
// does this; FrostlineSpringBoard is not, so XCTest's request for SpringBoard's session waited out testmanagerd's 60 s timeout ("Wait
// for com.apple.springboard to idle", MEASURED t120 p6) and every SpringBoard query fell back to local evaluation, whose tree XCTest
// does not keep (the interrupting alert lost its application: "element application: (null)", MEASURED t120 p2/p3).
// Off: LINUX_DISPLAY_SB_XCT_SESSION=0.
static void fl_sb_target_bootstrap(void) {
    const char *off = getenv("LINUX_DISPLAY_SB_XCT_SESSION");
    if (!fl_sb_enabled() || !fl_role_sb || (off && !strcmp(off, "0"))) return;
    void *tb = dlopen("/System/Library/PrivateFrameworks/XCTTargetBootstrap.framework/XCTTargetBootstrap", RTLD_NOW);
    void (*boot)(void) = tb ? (void (*)(void))dlsym(tb, "XCTTargetBootstrap") : NULL;
    if (boot) boot();
    fprintf(stderr, "frostline-axsw sb-xct-bootstrap loaded=%d called=%d\n", tb != NULL, boot != NULL);
}

// RunningBoard: handshake so DisplayHost's stub knows this process (it names it com.apple.springboard).
static void fl_sb_runningboard(void) {
    if (!fl_sb_enabled() || !fl_role_sb) return;
    char line[24]; int n = snprintf(line, sizeof line, "%d\n", getpid());
    int fd = open("/frames/.frostline-springboard-pid.tmp", O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
    int ok = fd >= 0 && write(fd, line, (size_t)n) == n;
    if (fd >= 0) close(fd);
    if (ok) ok = !rename("/frames/.frostline-springboard-pid.tmp", FLSB_PID_FILE);
    fprintf(stderr, "frostline-axsw sb-pid-file ok=%d\n", ok);
    void *rbs = dlopen("/System/Library/PrivateFrameworks/RunningBoardServices.framework/RunningBoardServices", RTLD_NOW);
    Class H = rbs ? objc_getClass("RBSProcessHandle") : Nil;
    id me = H ? ((id (*)(id, SEL))objc_msgSend)((id)H, sel_registerName("currentProcess")) : nil;
    fprintf(stderr, "frostline-axsw sb-runningboard handle=%d\n", me != nil);
}

// C126: attribute 1001 is the system APPLICATION element, never an array. The host's AX helper serves
// its own process at both the system-wide endpoint and a per-pid alias installed at its authenticated check-in.
// Its actual host UI has no interactive application windows; UIKit apps retain their own genuine AX servers.
static id fl_axsw_attribute(uint64_t a, uint64_t b, uint64_t attr) {
    id value=nil;
    if (fl_sb_enabled() && fl_role_sb) {   // lab 2 t119: SpringBoard: its application element and the alert tree
        fl_sb_alert s; int up = fl_sb_read(&s), kind = fl_sb_kind(a, b, &s), handled = 0;
        char nb[96];
        if (kind < 0) { AXLOG("sb-attr stale a=%#llx attr=%llu", (unsigned long long)a, (unsigned long long)attr); return nil; }
        if (kind > 0 || up) value = fl_sb_attribute(kind, attr, &s, &handled);
        if (!handled && kind == 0) {
            int xa = fl_sb_xa_of(attr);
            if (xa == XA_LABEL) value = @"SpringBoard";
            else if (xa == XA_FRAME || xa == XA_VISIBLE_FRAME || xa == XA_TRAITS || xa == XA_AUTOMATION_TYPE || xa == XA_ELEMENT_TYPE ||
                     xa == XA_ELEMENT_BASE_TYPE || xa == XA_IS_VISIBLE || xa == XA_IS_VALID || xa == XA_APP_ORIENTATION) value = fl_sb_value(0, xa, &s);
            else if (xa == XA_CHILDREN) value = @[];
            else if (attr == 1001 || attr == 1503) value = attr == 1001 ? @(getpid()) : @1;
        }
        AXLOG("sb-attr kind=%d attr=%s alert=%d answer=%s", kind, fl_sb_attr_name(attr, nb, sizeof nb), up, value ? "value" : "nil");
        return value;
    }
    switch(attr){
    case 1001: value=@(getpid());break; // AXConvertOutgoingValue converts a pid NSNumber to an AX application element
    case 1102: { // pid array -> application elements
        NSMutableArray *apps=[fl_axsw_apps().reverseObjectEnumerator.allObjects mutableCopy];
        fl_sb_alert s; pid_t sb; // lab 2 t119: while a system alert is up, SpringBoard is a focused application too
        if (fl_sb_enabled() && fl_sb_read(&s) && (sb = fl_sb_pid()) > 0) { [apps insertObject:@(sb) atIndex:0];
            AXLOG("sb-focused springboard=%d apps=%lu", sb, (unsigned long)apps.count); }
        value=apps;break;
    }
    case 1503: {
        int orientation=1;FILE *f=fopen("/frames/scene-orientation","r");
        if(f){int v=0;if(fscanf(f,"%d",&v)==1&&v>=1&&v<=4)orientation=v;fclose(f);}
        value=@(orientation);break;
    }
    case 2001: value=@"Frostline Host";break;
    case 2003: {
        CGRect rect=CGRectMake(0,0,FL_SCREEN_PT_W,FL_SCREEN_PT_H);
        value=((id (*)(id,SEL,CGRect))objc_msgSend)((id)NSValue.class,sel_registerName("valueWithRect:"),rect);
        break;
    }
    case 2004: value=@0;break;
    case 5001: value=@[];break;
    default: break;
    }
    AXLOG("attr a=%#llx b=%#llx attr=%llu apps=%lu answer=%s",(unsigned long long)a,(unsigned long long)b,
          (unsigned long long)attr,(unsigned long)fl_axsw_apps().count,value?"host-value":"no-value");
    return value;
}

// lab 2 t58: the shape of a parameterized request (AXRuntime's hosted-coordinate conversions send
// [AXValue point/rect, context id, display id]); geometry and ids only.
static unsigned long (*p_AXValueGetTypeID)(void);
static int (*p_AXValueGetType)(CFTypeRef);
static int (*p_AXValueGetValue)(CFTypeRef, int, void *);
static void fl_axsw_param_shape(id param, char *out, size_t size) {
    size_t used = 0; out[0] = 0;
    NSArray *items = [param isKindOfClass:NSArray.class] ? param : (param ? @[param] : @[]);
    for (id item in items) {
        if (used + 48 >= size) break;
        CFTypeRef v = (__bridge CFTypeRef)item;
        if (p_AXValueGetTypeID && CFGetTypeID(v) == p_AXValueGetTypeID() && p_AXValueGetType && p_AXValueGetValue) {
            int t = p_AXValueGetType(v); CGRect r = {{0, 0}, {0, 0}};
            if (t == 1 && p_AXValueGetValue(v, 1, &r.origin)) used += snprintf(out + used, size - used, "pt{%.1f,%.1f};", r.origin.x, r.origin.y);
            else if (t == 3 && p_AXValueGetValue(v, 3, &r)) used += snprintf(out + used, size - used, "rect{%.1f,%.1f,%.1f,%.1f};",
                                                                            r.origin.x, r.origin.y, r.size.width, r.size.height);
            else used += snprintf(out + used, size - used, "axvalue%d;", t);
        } else if ([item isKindOfClass:NSValue.class] && ![item isKindOfClass:NSNumber.class]) {
            CGRect r = {{0, 0}, {0, 0}}; const char *type = [item objCType];
            if (!strcmp(type, @encode(CGPoint))) { [item getValue:&r.origin size:sizeof r.origin];
                used += snprintf(out + used, size - used, "pt{%.1f,%.1f};", r.origin.x, r.origin.y); }
            else if (!strcmp(type, @encode(CGRect))) { [item getValue:&r size:sizeof r];
                used += snprintf(out + used, size - used, "rect{%.1f,%.1f,%.1f,%.1f};", r.origin.x, r.origin.y, r.size.width, r.size.height); }
            else used += snprintf(out + used, size - used, "value;");
        } else if ([item isKindOfClass:NSNumber.class]) used += snprintf(out + used, size - used, "n%llu;", [item unsignedLongLongValue]);
        else if ([item isKindOfClass:NSDictionary.class]) {   // lab 3 v134: key names only (91508 is a dictionary)
            used += snprintf(out + used, size - used, "dict{");
            for (id k in [[item allKeys] sortedArrayUsingSelector:@selector(description)]) {
                if (used + 40 >= size) break;
                used += snprintf(out + used, size - used, "%.32s,", [k isKindOfClass:NSString.class] ? [k UTF8String] : class_getName(object_getClass(k)));
            }
            if (used + 3 < size) used += snprintf(out + used, size - used, "};");
        }
        else used += snprintf(out + used, size - used, "%s;", class_getName(object_getClass(item)));
    }
}

// lab 3 v134: attribute 91507, the context id at a display point ([AXValue point, display id], display points). On a device
// backboardd answers it from the window server's hit test; XCTest's isHittable depends on it (the app's AX visible point
// hit-tests through AXRuntime _AXUIElementCopyElementAtPositionWithParams, which sends the context id to the app). Unanswered,
// the app falls back to +[UIWindow _findWithDisplayPoint:], which takes display pixels: right at 1x by luck, and at 3x every
// element outside the main window (keyboard keys, the accessory bar) was not hittable (MEASURED lab 3 v133). DisplayHost serves
// its CA hit test (the one touch routing uses, genuine_ca_output.m cv_gca_hit_test) on a Unix socket; this asks it. No answer
// (no app context there, DisplayHost's own layer, socket down) = nil, as before. Switch: FROSTLINE_AXSW_CONTEXT_AT_POINT=0.
#define FL_AXHIT_MAGIC 0x54484146u   /* genuine_ca_output.m CV_AXHIT_MAGIC */
#define FL_AXCTX_MAGIC 0x43484146u   /* genuine_ca_output.m CV_AXCTX_MAGIC (#2606): the orientation a context is drawn at */
struct fl_axhit_req { uint32_t magic, seq; double x, y; };
struct fl_axhit_ans { uint32_t magic, seq; int32_t rc; uint32_t context; int32_t pid; int32_t orientation; };
static int fl_axhit_fd = -1;
static uint32_t fl_axhit_seq;
// SEC-2618 F1: after DisplayHost failed to answer in time, every ask answers ETIMEDOUT at once for this long (the callers fall
// back: no context at the point, identity conversions), so a stuck DisplayHost costs XCTest one timeout, not one per frame
#define FL_AXHIT_QUIET_MS 1000
static long long fl_axhit_quiet_until;   // CLOCK_MONOTONIC ms; under fl_axhit_lock
static long long fl_axhit_now_ms(void) {
    struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t);
    return (long long)t.tv_sec * 1000 + t.tv_nsec / 1000000;
}
static pthread_mutex_t fl_axhit_lock = PTHREAD_MUTEX_INITIALIZER;
static int fl_axhit_enabled(void) {
    const char *v = getenv("FROSTLINE_AXSW_CONTEXT_AT_POINT") ?: getenv("FROSTLINE_CHILD_ENV_FROSTLINE_AXSW_CONTEXT_AT_POINT") ?: "1";
    return strcmp(v, "0") != 0;
}
static int fl_axhit_io(int fd, void *buf, size_t len, int out) {
    size_t done = 0; char *b = buf;
    while (done < len) {
        struct pollfd p = { .fd = fd, .events = out ? POLLOUT : POLLIN };
        int pr = poll(&p, 1, 1000);   // DisplayHost answers in microseconds; 1 s means it is gone
        if (pr < 0 && errno == EINTR) continue;
        if (pr <= 0) return pr ? -1 : -2;
        ssize_t r = out ? send(fd, b + done, len - done, 0) : recv(fd, b + done, len - done, 0);
        if (r > 0) { done += (size_t)r; continue; }
        if (r < 0 && errno == EINTR) continue;
        return -1;
    }
    return 0;
}
// One request to DisplayHost's AX hit server: 0 with *ans filled; else an errno-style code (DisplayHost's rc, or the transport's)
static int fl_axhit_ask(uint32_t magic, double x, double y, struct fl_axhit_ans *ans) {
    memset(ans, 0, sizeof *ans);
    pthread_mutex_lock(&fl_axhit_lock);
    int rc = EIO, timed_out = 0;
    if (fl_axhit_now_ms() < fl_axhit_quiet_until) { pthread_mutex_unlock(&fl_axhit_lock); return ETIMEDOUT; }
    for (int attempt = 0; attempt < 2; attempt++) {
        if (fl_axhit_fd < 0) {
            const char *path = getenv("LINUX_DISPLAY_AX_HIT_SOCKET"); if (!path || !*path) path = "/frames/.fl-ax-hit";
            struct sockaddr_un a; memset(&a, 0, sizeof a); a.sun_family = AF_UNIX; a.sun_len = sizeof a;
            if (strlen(path) >= sizeof a.sun_path) { rc = ENAMETOOLONG; break; }
            strcpy(a.sun_path, path);
            int fd = socket(AF_UNIX, SOCK_STREAM, 0);
            if (fd < 0) { rc = errno; break; }
            // non-blocking connect: a DisplayHost whose listen queue is full answers EAGAIN instead of holding this thread
            int fl = fcntl(fd, F_GETFL);
            if (fl < 0 || fcntl(fd, F_SETFL, fl | O_NONBLOCK) || connect(fd, (struct sockaddr *)&a, sizeof a) ||
                fcntl(fd, F_SETFL, fl)) {
                rc = errno ?: EIO; close(fd); timed_out = rc == EAGAIN; break;
            }
            fcntl(fd, F_SETFD, FD_CLOEXEC);
            fl_axhit_fd = fd;
        }
        struct fl_axhit_req q = { .magic = magic, .seq = ++fl_axhit_seq, .x = x, .y = y };
        struct fl_axhit_ans r; memset(&r, 0, sizeof r);
        int io = fl_axhit_io(fl_axhit_fd, &q, sizeof q, 1);
        if (!io) io = fl_axhit_io(fl_axhit_fd, &r, sizeof r, 0);
        if (!io && r.magic == magic && r.seq == q.seq) {
            rc = r.rc; if (!rc) *ans = r;
            break;
        }
        // stale connection (DisplayHost relaunched): reconnect once. A late answer must not be read as the next one's, so the
        // connection is never reused after a failure.
        close(fl_axhit_fd); fl_axhit_fd = -1; rc = io == -2 ? ETIMEDOUT : EPIPE;
        if (io == -2) { timed_out = 1; break; }   // DisplayHost is up but did not answer: do not wait a second time
    }
    if (timed_out) fl_axhit_quiet_until = fl_axhit_now_ms() + FL_AXHIT_QUIET_MS;
    pthread_mutex_unlock(&fl_axhit_lock);
    return rc;
}
// 0 with *context set; else an errno-style code
static int fl_axhit_query(double x, double y, uint32_t *context, int *pid) {
    struct fl_axhit_ans r; int rc = fl_axhit_ask(FL_AXHIT_MAGIC, x, y, &r);
    *context = rc ? 0 : r.context; *pid = rc ? 0 : r.pid;
    return rc;
}
static int fl_axsw_point_param(id param, CGPoint *pt) {
    NSArray *items = [param isKindOfClass:NSArray.class] ? param : (param ? @[param] : @[]);
    id item = items.count ? items[0] : nil; if (!item) return 0;
    CFTypeRef v = (__bridge CFTypeRef)item;
    if (p_AXValueGetTypeID && CFGetTypeID(v) == p_AXValueGetTypeID() && p_AXValueGetType && p_AXValueGetValue)
        return p_AXValueGetType(v) == 1 && p_AXValueGetValue(v, 1, pt) && isfinite(pt->x) && isfinite(pt->y);
    if ([item isKindOfClass:NSValue.class] && ![item isKindOfClass:NSNumber.class] && !strcmp([item objCType], @encode(CGPoint))) {
        [item getValue:pt size:sizeof *pt]; return isfinite(pt->x) && isfinite(pt->y);
    }
    return 0;
}
static id fl_axsw_context_at_point(uint64_t attr, id param, int *rc_out, uint32_t *ctx_out, int *pid_out) {
    *rc_out = -1; *ctx_out = 0; *pid_out = 0;
    if (attr != 91507 || fl_role_sb || !fl_axhit_enabled()) return nil;
    CGPoint pt; if (!fl_axsw_point_param(param, &pt)) { *rc_out = EINVAL; return nil; }
    *rc_out = fl_axhit_query(pt.x, pt.y, ctx_out, pid_out);
    return *rc_out == 0 && *ctx_out ? @(*ctx_out) : nil;
}

// Attribute 91500, the app at a display point ({point, displayId}): a dictionary with the context there and the pid it belongs to. AXRuntime makes the
// app's element of the pid. XCTest asks it once for each finger of a tap with several (twoFingerTap(), tap(withNumberOfTaps:numberOfTouches:)):
// without an answer every such tap failed with "no element found at point". DisplayHost's hit test answers it, as it does 91507.
// 0 with *context and *pid set; else an errno-style code. FROSTLINE_AXSW_CONTEXT_AT_POINT=0 turns this one off too.
static int fl_axsw_app_at(double x, double y, uint32_t *context, int *pid) {
    int rc = fl_role_sb || !fl_axhit_enabled() ? ENOTSUP : fl_axhit_query(x, y, context, pid);
    if (!rc && (!*context || *pid <= 0)) rc = ESRCH;
    if (rc) { *context = 0; *pid = 0; }
    return rc;
}
static id fl_axsw_app_at_point(id param, int *rc, uint32_t *context, int *pid) {
    CGPoint at; *context = 0; *pid = 0;
    id point = [param isKindOfClass:NSDictionary.class] ? param[@"point"] : nil;
    *rc = point && fl_axsw_point_param(point, &at) ? fl_axsw_app_at(at.x, at.y, context, pid) : EINVAL;
    return *rc ? nil : @{@"contextId": @(*context), @"pid": @(*pid)};
}

// lab 2 t58 (C159): AXRuntime's hosted-coordinate conversions. On a device backboardd answers these system-wide parameterized
// attributes with the context's layer transform: 91503 point from context space to the display, 91504 the reverse, 91505 rect
// from context space, 91506 the reverse (23F77 AXConvert{Point,Rect}{From,To}HostedCoordinates; parameter [value, context id,
// display id]). XCTest's activation-point transform (XC_kAXXCParameterizedAttributeConvertHostedViewPositionFromContext) needs
// an answer: without a value it drops the activation point and falls back to the visible frame. Frostline composites every app
// context at the display origin in points, so in portrait the transform is the identity.
// #2606: a context DisplayHost draws inside a rotated scene layer is turned by the scene's interface orientation, as backboardd's
// layer transform turns it (screen_geometry.h fl_scene_to_display; DisplayHost names each context's orientation over the AX hit
// socket, genuine_ca_output.m CV_AXCTX_MAGIC). XCTest then has display-space frames and turns them into interface space with
// the app's interface orientation, as on iOS (MEASURED 12-11 on the Mac simulator, ParityLab canvas, landscapeLeft: the pinch rect
// {{99.33, 297}, {252, 280}}). Before, a landscape frame went out unturned: XCTest clipped a landscape pinch to the portrait
// display (pinch 1.58, leftover rotation 0.74 rad). A context DisplayHost does not host, or no answer: the identity.
// Switch: FROSTLINE_AXSW_HOSTED_IDENTITY=0 (no answer at all).
static int fl_axsw_hosted_identity(void) {
    const char *v = getenv("FROSTLINE_AXSW_HOSTED_IDENTITY") ?: getenv("FROSTLINE_CHILD_ENV_FROSTLINE_AXSW_HOSTED_IDENTITY") ?: "1";
    return strcmp(v, "0") != 0;
}
static int fl_axsw_context_orientation(id context) {
    if (![context isKindOfClass:NSNumber.class] || !fl_axhit_enabled()) return 1;
    unsigned long long c = [context unsignedLongLongValue];
    if (!c || c > UINT32_MAX) return 1;
    struct fl_axhit_ans r;
    int rc = fl_axhit_ask(FL_AXCTX_MAGIC, (double)c, 0, &r);
    return fl_axctx_answer_orientation(rc, (uint32_t)c, r.context, r.orientation);
}
static id fl_axsw_hosted_conversion(uint64_t attr, id param) {
    if (attr < 91503 || attr > 91506 || !fl_axsw_hosted_identity()) return nil;
    NSArray *items = [param isKindOfClass:NSArray.class] ? param : nil;
    id value = items.count >= 1 ? items[0] : nil;
    if (![value isKindOfClass:NSValue.class] || [value isKindOfClass:NSNumber.class]) return nil;
    BOOL point = attr == 91503 || attr == 91504;
    const char *want = point ? @encode(CGPoint) : @encode(CGRect);
    if (strcmp([value objCType], want)) return nil;
    CGRect r = {{0, 0}, {0, 0}};
    [value getValue:&r size:point ? sizeof r.origin : sizeof r];
    if (!isfinite(r.origin.x) || !isfinite(r.origin.y) || (!point && (!isfinite(r.size.width) || !isfinite(r.size.height)))) return nil;
    int orientation = fl_axsw_context_orientation(items.count >= 2 ? items[1] : nil);
    if (orientation != 1) {
        double x = r.origin.x, y = r.origin.y, w = r.size.width, h = r.size.height;
        fl_hosted_turn_rect(orientation, attr == 91503 || attr == 91505, point, &x, &y, &w, &h);
        r = CGRectMake(x, y, w, h);
    }
    return [NSValue valueWithBytes:&r objCType:want];
}

// A bounded check of the per-pid path (b): once per app pid, look the app's own AX server up (bootstrap_look_up2 + pid through
// AXRuntime) and read its application label; only the error, CF type and length are logged.
static int (*p_AXUIElementCopyAttributeValue)(AXUIElementRef, long, CFTypeRef *);
static void fl_axsw_probe_apps(void) {
    static NSMutableSet *seen; if (!seen) seen = [NSMutableSet set];
    NSArray *apps = [@[@(getpid())] arrayByAddingObjectsFromArray:fl_axsw_apps()];
    [seen intersectSet:[NSSet setWithArray:apps]];
    for (NSNumber *pid in apps) {
        if ([seen containsObject:pid]) continue;
        id app = fl_axsw_app_element(pid);
        if (!app || !p_AXUIElementCopyAttributeValue) continue;
        fprintf(stderr, "frostline-axsw app-probe-start pid=%d\n", pid.intValue);
        long attrs[] = {2001};   // readiness only; never log the label
        for (size_t i = 0; i < sizeof(attrs)/sizeof(attrs[0]); i++) {
            CFTypeRef v = NULL; int err = p_AXUIElementCopyAttributeValue((__bridge AXUIElementRef)app, attrs[i], &v);
            long count = v && CFGetTypeID(v) == CFArrayGetTypeID() ? CFArrayGetCount((CFArrayRef)v) :
                         v && CFGetTypeID(v) == CFStringGetTypeID() ? CFStringGetLength((CFStringRef)v) : -1;
            fprintf(stderr, "frostline-axsw app-probe pid=%d attr=%ld err=%d type=%lu count=%ld\n", pid.intValue, attrs[i], err,
                    v ? (unsigned long)CFGetTypeID(v) : 0UL, count);
            if (!err && v && i == 0) {
                [seen addObject:pid];
                // C121: registration alone is insufficient. Report active only after the app's AX server answers.
                // XCAXClient_iOS decodes notification 1021 as a keyed archive with pid/suspended keys.
                if (p_AXBroadcastNotificationToAllClients &&
                    strcmp(getenv("FROSTLINE_AXSW_PID_STATUS") ?: "1", "0")) {
                    NSError *error = nil;
                    NSData *data = [NSKeyedArchiver archivedDataWithRootObject:@{@"pid": pid, @"suspended": @NO}
                                                       requiringSecureCoding:YES error:&error];
                    if (data) {
                        p_AXBroadcastNotificationToAllClients(1021, (__bridge AXUIElementRef)app, (__bridge CFDataRef)data);
                        fprintf(stderr, "frostline-axsw pid-status pid=%d suspended=0 bytes=%lu\n", pid.intValue, (unsigned long)data.length);
                    }
                }
            }
            if (v) CFRelease(v);
        }
    }
}


// A look-up of a demand job's name starts nothing, as with launchd: the first message on it does (display.c, job_demand_watch). Nobody sends SpringBoard's
// helper one before XCUITest asks for an alert, and by then it has to be there with its pid. So one empty message wakes it; the helper never reads its port.
// It waits for nothing: a port whose queue is full has a helper that was woken before.
static kern_return_t fl_wake_job(mach_port_t port) {
    mach_msg_header_t wake = {.msgh_bits = MACH_MSGH_BITS(MACH_MSG_TYPE_COPY_SEND, 0), .msgh_size = sizeof(wake), .msgh_remote_port = port};
    return mach_msg(&wake, MACH_SEND_MSG | MACH_SEND_TIMEOUT, sizeof(wake), 0, MACH_PORT_NULL, 0, MACH_PORT_NULL);
}

// lab 2 t60 C164: the device orientation a UI test sets. XCUIDevice.orientation reaches testmanagerd, which calls
// BackBoardServices' BKSHIDServicesSetDeviceOrientationForAutomation: MIG simpleroutine 6000012 (NDR + the orientation) to
// backboardd's com.apple.backboard.hid.services. It then waits for BKSAccelerometer's accelerometer:didChangeDeviceOrientation:,
// which BackBoardServices raises from the notify name com.apple.backboardd.rawOrientation (notify_register_dispatch), reading
// the orientation from that name's state (notify_register_check + notify_get_state); backboardd sets the state and posts
// (MEASURED by disassembly of 23F77 testmanagerd and BackBoardServices). Nothing served the name, so every rotation ended in
// "Timed out waiting for confirmation of orientation change". This helper is the UI-test route's backboardd stand-in (its
// system-wide AX server lives in backboardd on a device), so it checks in that name too and serves that one request; any
// other routine of the subsystem is answered MIG_BAD_ID at once. LINUX_DISPLAY_DEVICE_ORIENTATION=0 (run.py
// FROSTLINE_UITEST_ORIENTATION=0) = off: the name is not declared and nothing is checked in.
#define FL_BKS_SET_ORIENTATION_FOR_AUTOMATION 6000012
static int fl_orient_token = -1;
static dispatch_source_t fl_orient_src;   // kept for the helper's lifetime
static void fl_orient_publish(int orientation, const char *why) {
    if (fl_orient_token < 0 && notify_register_check("com.apple.backboardd.rawOrientation", &fl_orient_token) != NOTIFY_STATUS_OK) {
        fl_orient_token = -1; fprintf(stderr, "frostline-axsw device-orientation notify-register-failed\n"); return; }
    uint32_t s1 = notify_set_state(fl_orient_token, (uint64_t)orientation), s2 = notify_post("com.apple.backboardd.rawOrientation");
    /* lab 2 C170: and to DisplayHost's FrontBoard host, which turns the app's scene to follow (it cannot reach this namespace's
     * notifyd); FROSTLINE_DEVICE_ORIENTATION=0 there = off */
    int werr = 0; char line[16]; int n = snprintf(line, sizeof line, "%d\n", orientation);
    int fd = open("/frames/.device-orientation.tmp", O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
    if (fd < 0 || write(fd, line, (size_t)n) != n) werr = errno ?: EIO;
    if (fd >= 0 && close(fd) && !werr) werr = errno;
    if (!werr && rename("/frames/.device-orientation.tmp", "/frames/device-orientation")) werr = errno;
    fprintf(stderr, "frostline-axsw device-orientation %s=%d state=%u post=%u frames=%d\n", why, orientation, s1, s2, werr);
}
static void fl_orient_handle(mach_msg_header_t *h) {
    static unsigned unsupported;
    if (h->msgh_id == FL_BKS_SET_ORIENTATION_FOR_AUTOMATION && !(h->msgh_bits & MACH_MSGH_BITS_COMPLEX) && h->msgh_size >= 36) {
        int32_t v; memcpy(&v, (const char *)h + 32, 4); int orientation = v & 0xff;
        if (orientation >= 1 && orientation <= 6) fl_orient_publish(orientation, "set");
        else fprintf(stderr, "frostline-axsw device-orientation refused value=%d\n", orientation);
    } else {
        if (unsupported++ < 32) fprintf(stderr, "frostline-axsw hid-services unsupported id=%d size=%u reply=%d\n", h->msgh_id, h->msgh_size,
                                       MACH_PORT_VALID(h->msgh_remote_port));
        if (MACH_PORT_VALID(h->msgh_remote_port) && MACH_MSGH_BITS_REMOTE(h->msgh_bits)) {
            struct { mach_msg_header_t h; NDR_record_t ndr; kern_return_t ret; } r; memset(&r, 0, sizeof r);
            r.h.msgh_bits = MACH_MSGH_BITS(MACH_MSGH_BITS_REMOTE(h->msgh_bits), 0); r.h.msgh_size = sizeof r;
            r.h.msgh_remote_port = h->msgh_remote_port; r.h.msgh_id = h->msgh_id + 100; r.ndr = NDR_record; r.ret = MIG_BAD_ID;
            h->msgh_remote_port = MACH_PORT_NULL;
            if (mach_msg(&r.h, MACH_SEND_MSG | MACH_SEND_TIMEOUT, sizeof r, 0, MACH_PORT_NULL, 1000, MACH_PORT_NULL)) mach_msg_destroy(&r.h);
        }
    }
    mach_msg_destroy(h);
}
static void fl_orient_start(void) {
    const char *on = getenv("LINUX_DISPLAY_DEVICE_ORIENTATION");
    if (!on || strcmp(on, "1")) { fprintf(stderr, "frostline-axsw device-orientation off\n"); return; }
    mach_port_t port = MACH_PORT_NULL;
    kern_return_t kr = bootstrap_check_in(bootstrap_port, "com.apple.backboard.hid.services", &port);
    if (kr || !MACH_PORT_VALID(port)) { fprintf(stderr, "frostline-axsw device-orientation check-in kr=%d\n", kr); return; }
    // lab 2 C185: BKSAccelerometer reads 0 (unknown) until the state is set, as on Apple's simulator under XCUITest (MEASURED: the
    // pinned Mac captures read XCUIDevice orientation 0); the C164 initial portrait publish only with FROSTLINE_UITEST_INITIAL_ORIENTATION=1
    {   const char *ini = getenv("FROSTLINE_UITEST_INITIAL_ORIENTATION");
        if (ini && !strcmp(ini, "1")) fl_orient_publish(1, "initial");
        else fprintf(stderr, "frostline-axsw device-orientation initial=unset (0, unknown)\n"); }
    dispatch_queue_t q = dispatch_queue_create("org.frostline.hid-services", DISPATCH_QUEUE_SERIAL);
    dispatch_source_t src = dispatch_source_create(DISPATCH_SOURCE_TYPE_MACH_RECV, port, 0, q);
    dispatch_source_set_event_handler(src, ^{
        union { mach_msg_header_t h; unsigned char b[1024]; } m;
        for (;;) {
            memset(&m, 0, sizeof m);
            kern_return_t rk = mach_msg(&m.h, MACH_RCV_MSG | MACH_RCV_TIMEOUT, 0, sizeof m, port, 0, MACH_PORT_NULL);
            if (rk == MACH_RCV_TIMED_OUT) break;
            if (rk == MACH_RCV_TOO_LARGE) continue;
            if (rk) { fprintf(stderr, "frostline-axsw hid-services receive kr=%d\n", rk); break; }
            fl_orient_handle(&m.h);
        }
    });
    dispatch_resume(src);
    fl_orient_src = src;
    fprintf(stderr, "frostline-axsw device-orientation serving com.apple.backboard.hid.services\n");
}
int main(int argc, char **argv) {
    setvbuf(stderr, NULL, _IOLBF, 0);
    { const char *a0 = argc > 0 && argv[0] ? strrchr(argv[0], '/') : NULL; a0 = a0 ? a0 + 1 : (argc > 0 ? argv[0] : "");
      fl_role_sb = a0 && !strcmp(a0, "FrostlineSpringBoard"); }   // lab 2 t119
    @autoreleasepool {
        void *ax = dlopen("/System/Library/PrivateFrameworks/AXRuntime.framework/AXRuntime", RTLD_NOW);
        if (!ax) { fprintf(stderr, "frostline-axsw dlopen-failed %s\n", dlerror()); return 2; }
        // 23F77 AXRuntime exports the app-element constructor as _AXUIElementCreateAppElementWithPid (no AXUIElementCreateApplication)
        p_AXUIElementCreateApplication = dlsym(ax, "_AXUIElementCreateAppElementWithPid");
        if (!p_AXUIElementCreateApplication) p_AXUIElementCreateApplication = dlsym(ax, "AXUIElementCreateApplication");
        p_AXUIElementCreateSystemWide = dlsym(ax, "AXUIElementCreateSystemWide");
        p_AXUIElementGetPid = dlsym(ax, "AXUIElementGetPid");
        p_AXUIElementCopyElementAtPosition = dlsym(ax, "AXUIElementCopyElementAtPosition");
        p_AXUIElementCopyAttributeValue = dlsym(ax, "AXUIElementCopyAttributeValue");
        p_AXBroadcastNotificationToAllClients = dlsym(ax, "AXBroadcastNotificationToAllClients");
        p_AXUIElementCreateWithID = dlsym(ax, "_AXUIElementCreateWithID");   // lab 2 t119
        p_AXPushNotificationToSystemForBroadcast = dlsym(ax, "AXPushNotificationToSystemForBroadcast");
        p_AXUIElementCopyParameterizedAttributeValue = dlsym(ax, "AXUIElementCopyParameterizedAttributeValue");
        if (fl_sb_enabled()) fl_sb_resolve(ax);
        fprintf(stderr, "frostline-axsw sb-alert-ax=%d role=%s create=%d\n", fl_sb_enabled(), fl_role_sb ? "springboard" : "system-wide",
                p_AXUIElementCreateWithID != NULL);
        Class M = objc_getClass("AXSimpleRuntimeManager");
        if (!M) { fprintf(stderr, "frostline-axsw no-AXSimpleRuntimeManager\n"); return 3; }
        id m = ((id (*)(id, SEL))objc_msgSend)(M, sel_registerName("sharedManager"));
        ((void (*)(id, SEL, BOOL))objc_msgSend)(m, sel_registerName("setSystemWideServer:"), !fl_role_sb);
        id attrCB = ^id(uint64_t a, uint64_t b, uint64_t attr) { return fl_axsw_attribute(a, b, attr); };
        p_AXValueGetTypeID = dlsym(ax, "AXValueGetTypeID"); p_AXValueGetType = dlsym(ax, "AXValueGetType");
        p_AXValueGetValue = dlsym(ax, "AXValueGetValue");
        id paramCB = ^id(uint64_t a, uint64_t b, uint64_t attr, id param) {
            char shape[256]; fl_axsw_param_shape(param, shape, sizeof shape);
            if (fl_sb_enabled() && fl_role_sb && (attr == 95006 || (fl_sb_xa[XA_USER_TESTING_SNAPSHOT] >= 0 && attr == (uint64_t)fl_sb_xa[XA_USER_TESTING_SNAPSHOT]))) {
                // lab 2 t119: SpringBoard's snapshot (the application, and its alert while one is up)
                fl_sb_alert s; fl_sb_read(&s); int kind = fl_sb_kind(a, b, &s);
                fl_sb_dump_request(attr, param);
                if (kind < 0) { AXLOG("sb-snapshot stale a=%#llx", (unsigned long long)a); return (id)nil; }
                NSArray *attrs = [param isKindOfClass:NSDictionary.class] && [param[@"attributes"] isKindOfClass:NSArray.class] ? param[@"attributes"] : @[];
                int nodes = 0; NSDictionary *snap = fl_sb_snapshot(kind, &s, attrs, 0, &nodes, nil);
                AXLOG("sb-snapshot kind=%d alert=%d attrs=%lu nodes=%d", kind, s.visible, (unsigned long)attrs.count, nodes);
                return (id)snap;
            }
            if (attr == 91507) {   // lab 3 v134
                int rc; uint32_t ctx; int hpid; id answer = fl_axsw_context_at_point(attr, param, &rc, &ctx, &hpid);
                AXLOG("param a=%#llx b=%#llx attr=%llu param=%s answer=%s rc=%d context=%u pid=%d", (unsigned long long)a,
                      (unsigned long long)b, (unsigned long long)attr, shape, answer ? "context" : "nil", rc, ctx, hpid);
                return answer;
            }
            if (attr == 91500) {
                int rc; uint32_t ctx; int hpid; id answer = fl_axsw_app_at_point(param, &rc, &ctx, &hpid);
                AXLOG("param a=%#llx b=%#llx attr=%llu param=%s answer=%s rc=%d context=%u pid=%d", (unsigned long long)a,
                      (unsigned long long)b, (unsigned long long)attr, shape, answer ? "app" : "nil", rc, ctx, hpid);
                return answer;
            }
            id answer = fl_axsw_hosted_conversion(attr, param);
            AXLOG("param a=%#llx b=%#llx attr=%llu param=%s answer=%s", (unsigned long long)a, (unsigned long long)b, (unsigned long long)attr,
                  shape, answer ? "identity" : "nil");
            return answer; };
        id setCB = ^void(uint64_t a, uint64_t b, uint64_t attr, id value) {
            (void)value; AXLOG("set a=%#llx b=%#llx attr=%llu", (unsigned long long)a, (unsigned long long)b, (unsigned long long)attr); };
        id actionCB = ^BOOL(uint64_t a, uint64_t b, uint64_t action, id value, uint64_t e) {
            if (fl_role_sb && a == 0 && (action == 2042 || action == 2043) && p_AXPushNotificationToSystemForBroadcast) {
                // lab 2 t119: XCTest's "wait for com.apple.springboard to idle": begin monitoring the idle run loop (2042) and the
                // animations (2043); an app answers each with kAXUserTestingNotification 4002 {event = RunLoopIsIdle /
                // AnimationsNonActive} (MEASURED t119 b1, relayed app notifications). SpringBoard's helper is idle at once.
                NSString *ev = action == 2042 ? @"RunLoopIsIdle" : @"AnimationsNonActive";
                id app = fl_sb_app_element();
                dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 20 * NSEC_PER_MSEC), dispatch_get_main_queue(), ^{
                    p_AXPushNotificationToSystemForBroadcast(4002, (__bridge AXUIElementRef)app, (__bridge CFTypeRef)@{@"event": ev});
                });
                AXLOG("sb-action %llu idle=%s", (unsigned long long)action, ev.UTF8String);
                return YES;
            }
            (void)value; AXLOG("action a=%#llx b=%#llx action=%llu e=%#llx answer=NO value=%s", (unsigned long long)a, (unsigned long long)b,
                               (unsigned long long)action, (unsigned long long)e, value ? object_getClassName(value) : "nil");
            return NO; };
        // Hit test: the frontmost app answers for its own elements (its own AX server does the point lookup).
        id hitCB = ^id(uint64_t a, uint64_t b, uint64_t c, uint64_t d, double x, double y) {
            fl_sb_alert s;
            if (fl_sb_enabled() && fl_role_sb) {
                // lab 2 t119: SpringBoard's alert window covers the screen: what is under it is not hit (and so not hittable)
                if (!fl_sb_read(&s)) return fl_sb_app_element();
                int kind = FLSB_WINDOW;
                if (fl_sb_rect_has(s.platter, x, y)) kind = FLSB_ALERT;
                for (int i = 0; i < s.nbuttons; i++) if (fl_sb_rect_has(s.bframe[i], x, y)) kind = FLSB_BUTTON + i;
                AXLOG("sb-hit x=%.1f y=%.1f kind=%d", x, y, kind);
                return fl_sb_element(kind, s.serial);
            }
            pid_t sbp = fl_sb_enabled() && fl_sb_read(&s) ? fl_sb_pid() : 0;   // lab 2 t119: the alert's process answers while it is up
            NSArray *apps = fl_axsw_apps(); id app = fl_axsw_app_element(sbp > 0 ? @(sbp) : apps.lastObject); id hit = nil;
            if (app && p_AXUIElementCopyElementAtPosition) {
                AXUIElementRef r = NULL;
                int err = p_AXUIElementCopyElementAtPosition((__bridge AXUIElementRef)app, (float)x, (float)y, &r);
                if (!err && r) hit = CFBridgingRelease(r);
                AXLOG("hit a=%#llx b=%#llx c=%#llx d=%#llx x=%.1f y=%.1f app=%d err=%d hit=%d", (unsigned long long)a, (unsigned long long)b,
                      (unsigned long long)c, (unsigned long long)d, x, y, [apps.lastObject intValue], err, hit != nil);
            } else AXLOG("hit a=%#llx b=%#llx x=%.1f y=%.1f apps=0", (unsigned long long)a, (unsigned long long)b, x, y);
            return hit ?: app; };
        id appElCB = ^id(void) { NSArray *apps = fl_axsw_apps(); AXLOG("app-element apps=%lu", (unsigned long)apps.count);
            return fl_role_sb ? fl_sb_app_element() : fl_axsw_app_element(@(getpid())); };
        id observerCB = ^void(uint64_t a, uint64_t b, uint64_t c) {
            AXLOG("client-observer a=%#llx b=%#llx c=%#llx", (unsigned long long)a, (unsigned long long)b, (unsigned long long)c); };
        struct { const char *sel; id block; } sets[] = {
            {"setAttributeCallback:", attrCB}, {"setParameterizedAttributeCallback:", paramCB}, {"setSetAttributeCallback:", setCB},
            {"setPerformActionCallback:", actionCB}, {"setHitTestCallback:", hitCB}, {"setApplicationElementCallback:", appElCB},
            {"setClientObserverCallback:", observerCB},
        };
        for (size_t i = 0; i < sizeof(sets) / sizeof(sets[0]); i++) {
            SEL s = sel_registerName(sets[i].sel);
            if ([m respondsToSelector:s]) ((void (*)(id, SEL, id))objc_msgSend)(m, s, sets[i].block);
            else fprintf(stderr, "frostline-axsw missing %s\n", sets[i].sel);
        }
        ((void (*)(id, SEL))objc_msgSend)(m, sel_registerName("start"));
        if (fl_role_sb) {   // lab 2 t119: SpringBoard: its job's name, RunningBoard, its pid for the system-wide server; nothing else
            mach_port_t sbport = MACH_PORT_NULL;
            kern_return_t kr = bootstrap_check_in(bootstrap_port, "org.frostline.springboard-ax", &sbport);
            fl_sb_runningboard();
            fl_sb_target_bootstrap();   // lab 2 t120
            // testmanagerd waits after each touch it plays until the app that had it says so (kAXUserTestingNotification 4002
            // {event = TouchEventsCompleted}), 5 s at the longest. The alert's touch is DisplayHost's: without a word from here
            // every tap on a system alert's button took those 5 s (MEASURED: 5.4 s, a tap in the app 0.4 s).
            int touches = -1;
            uint32_t heard = notify_register_dispatch(FL_ALERT_TOUCH_ENDED, &touches, dispatch_get_main_queue(), ^(int t) {
                (void)t; id app = fl_sb_app_element();
                if (p_AXPushNotificationToSystemForBroadcast)
                    p_AXPushNotificationToSystemForBroadcast(4002, (__bridge AXUIElementRef)app, (__bridge CFTypeRef)@{@"event": @"TouchEventsCompleted"});
                AXLOG("sb-touch ended"); });
            BOOL started = ((BOOL (*)(id, SEL))objc_msgSend)(m, sel_registerName("started"));
            fprintf(stderr, "frostline-axsw springboard started=%d pid=%d check-in=%d touches=%u\n", started, getpid(), kr, heard);
            CFRunLoopRun();
            return 0;
        }
        fl_orient_start();   // C164
        if (fl_sb_enabled()) {   // lab 2 t119: start SpringBoard's helper, a demand job
            mach_port_t sbport = MACH_PORT_NULL;
            kern_return_t kr = bootstrap_look_up(bootstrap_port, "org.frostline.springboard-ax", &sbport);
            fprintf(stderr, "frostline-axsw springboard-lookup kr=%d woken=%#x\n", kr, kr ? 0 : fl_wake_job(sbport));
        }
        const char *relay = getenv("FROSTLINE_AXSW_RELAY") ?: getenv("FROSTLINE_CHILD_ENV_FROSTLINE_AXSW_RELAY") ?: "1";
        if(strcmp(relay,"0")) {
            int (*reg)(FLAXRelay,void *)=dlsym(ax,"_AXUIElementRegisterSystemWideServerBroadcastRelayerCallback");
            p_AXBroadcastEventProcessNotification=dlsym(ax,"_AXBroadcastEventProcessNotification");
            int result=reg&&p_AXBroadcastEventProcessNotification?reg(fl_axsw_relay,NULL):-1;
            fprintf(stderr,"frostline-axsw relay-register result=%d\n",result);
        }
        BOOL started = ((BOOL (*)(id, SEL))objc_msgSend)(m, sel_registerName("started"));
        fprintf(stderr, "frostline-axsw started=%d pid=%d apps-file=%s app-ctor=%d\n", started, getpid(), getenv("LINUX_DISPLAY_AX_APPS") ?: "-", p_AXUIElementCreateApplication != NULL);
        // C121: monitor registrations for the server lifetime, including targets launched after the first 120 s.
        __block int ticks = 0;
        void (*pushMainCallbacks)(void)=dlsym(ax,"_AXShouldDispatchNonMainThreadCallbacksOnMainThreadPushReason");
        if(pushMainCallbacks)pushMainCallbacks();
        fprintf(stderr,"frostline-axsw probe-main-callback-policy=%d\n",pushMainCallbacks!=NULL);
        dispatch_queue_t probes=dispatch_queue_create("org.frostline.ax-probes",DISPATCH_QUEUE_SERIAL);
        static int probe_inflight;
        CFRunLoopTimerRef t = CFRunLoopTimerCreateWithHandler(NULL, CFAbsoluteTimeGetCurrent() + 2, 2, 0, 0, ^(CFRunLoopTimerRef timer) {
            (void)timer;
            if (++ticks <= 2) fprintf(stderr, "frostline-axsw probe-tick n=%d apps=%lu\n", ticks, (unsigned long)fl_axsw_apps().count);
            if(pushMainCallbacks && !__atomic_exchange_n(&probe_inflight,1,__ATOMIC_ACQ_REL))dispatch_async(probes, ^{
                @autoreleasepool { @try { fl_axsw_probe_apps(); } @catch(NSException *e) { AXLOG("probe-exception name=%s",e.name.UTF8String); } }
                __atomic_store_n(&probe_inflight,0,__ATOMIC_RELEASE);
            }); });
        CFRunLoopAddTimer(CFRunLoopGetCurrent(), t, kCFRunLoopCommonModes);
        CFRunLoopRun();
    }
    return 0;
}
