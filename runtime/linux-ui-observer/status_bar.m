/* Frostline canon4.3: the iOS status bar through genuine UIKit (_UIStatusBar + _UIStatusBarData).
 *
 * Why it was missing (MEASURED, UIKitCore 23F77 disassembly): on iOS 13+ an app never draws its own status bar; the
 * scene host does (SpringBoard's status-bar window over the app scene).
 *   -[UIStatusBarManager createLocalStatusBar]           returns nil
 *   -[UIApplication _shouldCreateStatusBarAtLaunch]      NO when the app links against iOS 13+ (dyld version check)
 *   -[UIApplication _createStatusBarWithRequestedStyle:orientation:hidden:forWindowScene:]
 *                                                       handleFailureInMethod for a non-SpringBoard, non-Apple bundle
 * Frostline's scene host (the FrontBoard host in DisplayHost) has no SpringBoard, no SBStatusBarStateAggregator and
 * no status-bar server, so nothing drew it.
 *
 * What this does: it plays SpringBoard's part with the same UIKit classes SpringBoard uses, inside the app process
 * (the only process here that runs UIKit): one window at UIWindowLevelStatusBar on the app's window scene, with user
 * interaction on only for a tap in the status-bar band (a tap there is SpringBoard's on a device: the app never sees it, and
 * UIKit scrolls the topmost scrollsToTop scroll view; below), holding a genuine
 * _UIStatusBar with the visual provider UIKit chooses for the screen. Data: +[_UIStatusBarData staticDisplayData]
 * (UIKit's own demo data: cellular 4 bars, wifi 3 bars, battery 100%) with the time entries replaced by the live local
 * time (genuine NSDateFormatter, short time style), refreshed at each minute boundary. No pixels are painted outside
 * UIKit/QuartzCore.
 *
 * Geometry inputs SpringBoard provides on a device and this module supplies: the island provider choice (MobileGestalt
 * DeviceSupportsDynamicIsland), the island avoidance frame and, when UIKit has none, -[UIScreen _exclusionArea] (below).
 *
 * canon4.4 host data source: with LINUX_UI_OBSERVER_STATUS_BAR_DATA=<path> (runner --status-bar-host) the cellular,
 * wifi and battery entries come from a JSON file the runner writes from the Linux host before launch (and anyone may
 * rewrite during the run; it is re-read at every minute tick): {"cellular_bars": 0-4 or null (no modem: four faint dots on an iPhone, nothing on an iPad),
 * "wifi_bars": 0-3 or null (no link: disabled), "battery_percent": 0-100, "battery_state": 0 unplugged / 1 charging /
 * 2 charged, "source": {...}}. The entries stay UIKit's own classes (copies of staticDisplayData's), set through their
 * genuine setters (ABI-checked); without the file the demo values stay.
 *
 * Opt-in: LINUX_UI_OBSERVER_STATUS_BAR=1 (runner --status-bar). Optional LINUX_UI_OBSERVER_STATUS_BAR_PROVIDER=<class>
 * forces a visual provider class. Log lines: "frostline-status-bar ..." (at most 96; one capped subview-frame dump after the first layout).
 */
#import <UIKit/UIKit.h>
#import <objc/runtime.h>
#import <objc/message.h>
#include <stdatomic.h>
#include <dlfcn.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "../arm-display/screen_geometry.h"   /* fl_screen_is_pad */
#include "early_calendar.h"
#include "early_services.h"

static _Atomic int fsb_logs;
#define FSB_LOG(...) do { if (atomic_fetch_add(&fsb_logs, 1) < 96) { fprintf(stderr, "frostline-status-bar " __VA_ARGS__); fputc('\n', stderr); } } while (0)

static UIWindow *fsb_window;
static UIView *fsb_bar;
static BOOL fsb_column;   /* fsb_bar is the column at the right of a phone with two screens */
static dispatch_source_t fsb_timer;
static void fsb_sync_visibility(const char *why);   /* lab 3 v49 L3-0276 */
static NSInteger fsb_cur_style = -1;   /* fsb_style's last answer */
static int fsb_attempts;

static BOOL fsb_responds(id o, const char *sel) { return o && [o respondsToSelector:sel_registerName(sel)]; }

static id fsb_string_entry(NSString *s) {
    Class E = NSClassFromString(@"_UIStatusBarDataStringEntry");
    if (!E || ![E respondsToSelector:sel_registerName("entryWithStringValue:")]) return nil;
    return ((id (*)(id, SEL, id))objc_msgSend)(E, sel_registerName("entryWithStringValue:"), s);
}

/* An iPad's bar shows the date after the time; a phone's has no place for it, so it is only set on an iPad (screen_geometry.h). Without
 * it the bar shows the sample text of staticDisplayData there (MEASURED: "8:55 AM 9:41 AM"). */
static void fsb_set_date(id data) {
    if (!fl_screen_is_pad() || !data) return;
    if (!fsb_responds(data, "setDateEntry:")) {
        static BOOL said;
        if (!said) FSB_LOG("date: this runtime's bar takes none, Apple's sample date stays");
        said = YES;
        return;
    }
    NSDateFormatter *f = [NSDateFormatter new];
    f.locale = [NSLocale currentLocale];
    f.dateFormat = [[NSDateFormatter dateFormatFromTemplate:@"EEEMMMd" options:0 locale:f.locale] stringByReplacingOccurrencesOfString:@"," withString:@""];
    id entry = fsb_string_entry([f stringFromDate:[NSDate date]]);
    if (entry) ((void (*)(id, SEL, id))objc_msgSend)(data, sel_registerName("setDateEntry:"), entry);
}

/* The same formatting as +[_UIStatusBarData staticDisplayData]: long = short time style; short = AM/PM symbols empty. */
static void fsb_set_time(id data) {
    fsb_set_date(data);
    /* lab 2 glass phase K (P80): LINUX_UI_OBSERVER_STATUS_BAR_TIME=<text> (runner --status-bar-time) shows a fixed time,
     * as `simctl status_bar override --time 9:41` does on the Mac simulator (the comparison ground truth). */
    const char *fixed = getenv("LINUX_UI_OBSERVER_STATUS_BAR_TIME");
    if (fixed && *fixed) {
        id fe = fsb_string_entry(@(fixed));
        if (fe && fsb_responds(data, "setTimeEntry:")) ((void (*)(id, SEL, id))objc_msgSend)(data, sel_registerName("setTimeEntry:"), fe);
        if (fe && fsb_responds(data, "setShortTimeEntry:")) ((void (*)(id, SEL, id))objc_msgSend)(data, sel_registerName("setShortTimeEntry:"), fe);
        return;
    }
    NSDate *now = [NSDate date];
    NSDateFormatter *f = [NSDateFormatter new];
    f.locale = [NSLocale currentLocale]; f.dateStyle = NSDateFormatterNoStyle; f.timeStyle = NSDateFormatterShortStyle;
    NSString *t = [f stringFromDate:now];
    f.AMSymbol = @""; f.PMSymbol = @"";
    NSString *s = [[f stringFromDate:now] stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceCharacterSet]];
    id te = fsb_string_entry(t), se = fsb_string_entry(s);
    if (te && fsb_responds(data, "setTimeEntry:")) ((void (*)(id, SEL, id))objc_msgSend)(data, sel_registerName("setTimeEntry:"), te);
    if (se && fsb_responds(data, "setShortTimeEntry:")) ((void (*)(id, SEL, id))objc_msgSend)(data, sel_registerName("setShortTimeEntry:"), se);
}

static BOOL fsb_typed(id o, const char *sel, const char *enc) {
    Method m = o ? class_getInstanceMethod(object_getClass(o), sel_registerName(sel)) : NULL;
    return m && !strcmp(method_getTypeEncoding(m), enc);
}
static void fsb_set_int(id e, const char *sel, NSInteger v) {
    if (fsb_typed(e, sel, "v24@0:8q16")) ((void (*)(id, SEL, NSInteger))objc_msgSend)(e, sel_registerName(sel), v);
}
static void fsb_set_bool(id e, const char *sel, BOOL v) {
    if (fsb_typed(e, sel, "v20@0:8B16")) ((void (*)(id, SEL, BOOL))objc_msgSend)(e, sel_registerName(sel), v);
}
/* The faint dots are a picture, not something to read: a phone without a modem has always the same, and "Cellular" among an app's words would
 * be a second one beside the row of that name in Settings. With a modem or the demo data the bars are read as before. */
static BOOL fsb_dots;
static id fsb_dots_label(id self, SEL cmd) {
    if (fsb_dots) return nil;
    struct objc_super up = {self, class_getSuperclass(object_getClass(self))};
    return ((id (*)(struct objc_super *, SEL))objc_msgSendSuper)(&up, cmd);
}
static BOOL fsb_dots_element(id self, SEL cmd) {
    if (fsb_dots) return NO;
    struct objc_super up = {self, class_getSuperclass(object_getClass(self))};
    return ((BOOL (*)(struct objc_super *, SEL))objc_msgSendSuper)(&up, cmd);
}
static void fsb_quiet_dots(UIView *v) {
    Class bars = NSClassFromString(@"_UIStatusBarCellularSignalView");
    if (bars && object_getClass(v) == bars) {
        Class quiet = NSClassFromString(@"_UIStatusBarCellularSignalQuietView");
        if (!quiet && (quiet = objc_allocateClassPair(bars, "_UIStatusBarCellularSignalQuietView", 0))) {
            class_addMethod(quiet, @selector(accessibilityLabel), (IMP)fsb_dots_label, "@16@0:8");
            class_addMethod(quiet, @selector(accessibilityValue), (IMP)fsb_dots_label, "@16@0:8");
            class_addMethod(quiet, @selector(isAccessibilityElement), (IMP)fsb_dots_element, "B16@0:8");
            objc_registerClassPair(quiet);
        }
        if (quiet) object_setClass(v, quiet);
    }
    for (UIView *s in v.subviews) fsb_quiet_dots(s);
}
static id fsb_static_data;
static NSString *fsb_host_seen;
/* canon4.4: the host status-bar data source (see the header). Returns YES when entries were applied. */
static BOOL fsb_apply_host(id data) {
    const char *path = getenv("LINUX_UI_OBSERVER_STATUS_BAR_DATA");
    if (!path || !*path || !fsb_static_data) return NO;
    NSData *raw = [NSData dataWithContentsOfFile:@(path)];
    NSDictionary *j = raw ? [NSJSONSerialization JSONObjectWithData:raw options:0 error:nil] : nil;
    if (![j isKindOfClass:NSDictionary.class]) { FSB_LOG("host data unreadable path=%s", path); return NO; }
    id (*get)(id, SEL) = (id (*)(id, SEL))objc_msgSend;
    void (*put)(id, SEL, id) = (void (*)(id, SEL, id))objc_msgSend;
    id cell = [get(fsb_static_data, sel_registerName("cellularEntry")) copy];
    id wifi = [get(fsb_static_data, sel_registerName("wifiEntry")) copy];
    id batt = [get(fsb_static_data, sel_registerName("mainBatteryEntry")) copy];
    if (!cell || !wifi || !batt) { FSB_LOG("host data refused: no static entries"); return NO; }
    NSNumber *cb = [j[@"cellular_bars"] isKindOfClass:NSNumber.class] ? j[@"cellular_bars"] : nil;
    NSNumber *wb = [j[@"wifi_bars"] isKindOfClass:NSNumber.class] ? j[@"wifi_bars"] : nil;
    NSNumber *bp = [j[@"battery_percent"] isKindOfClass:NSNumber.class] ? j[@"battery_percent"] : nil;
    NSNumber *bs = [j[@"battery_state"] isKindOfClass:NSNumber.class] ? j[@"battery_state"] : nil;
    /* No modem: Apple's simulator shows an iPhone's four bars as faint dots (status 1 = no service). An iPad without one shows nothing. */
    BOOL dots = !cb && !fl_screen_is_pad();
    fsb_set_bool(cell, "setEnabled:", cb || dots);
    fsb_dots = dots;
    if (dots) { fsb_set_int(cell, "setStatus:", 1); fsb_set_int(cell, "setRawValue:", 0); fsb_set_int(cell, "setDisplayValue:", 0); }
    if (cb) { NSInteger v = MAX(0, MIN(4, cb.integerValue)); fsb_set_int(cell, "setRawValue:", v); fsb_set_int(cell, "setDisplayValue:", v); }
    fsb_set_bool(wifi, "setEnabled:", wb != nil);
    if (wb) { NSInteger v = MAX(0, MIN(3, wb.integerValue)); fsb_set_int(wifi, "setRawValue:", v); fsb_set_int(wifi, "setDisplayValue:", v); }
    if (bp) {
        NSInteger v = MAX(0, MIN(100, bp.integerValue));
        fsb_set_int(batt, "setCapacity:", v);
        if (fsb_typed(batt, "setDetailString:", "v24@0:8@16")) put(batt, sel_registerName("setDetailString:"), [NSString stringWithFormat:@"%ld%%", (long)v]);
    }
    if (bs) fsb_set_int(batt, "setState:", MAX(0, MIN(2, bs.integerValue)));
    put(data, sel_registerName("setCellularEntry:"), cell);
    put(data, sel_registerName("setWifiEntry:"), wifi);
    put(data, sel_registerName("setMainBatteryEntry:"), batt);
    NSString *seen = [NSString stringWithFormat:@"cellular=%@ wifi=%@ battery=%@ state=%@", cb ?: @"off", wb ?: @"off", bp ?: @"-", bs ?: @"-"];
    if (![seen isEqualToString:fsb_host_seen]) {
        fsb_host_seen = seen;
        FSB_LOG("host data %s source=%s", seen.UTF8String,
                [[[j[@"source"] description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "] UTF8String] ?: "-");
    }
    return YES;
}

/* The column is another class with data of its own (STStatusBarData). An entry's maker takes a word more or less from build to build, so each
 * argument goes by its name, and one that has none here is nothing. */
static id fsb_column_entry(NSString *kind, NSDictionary<NSString *, id> *words) {
    Class c = NSClassFromString([NSString stringWithFormat:@"STStatusBarData%@Entry", kind]);
    unsigned n = 0; SEL maker = NULL; NSArray<NSString *> *names = nil;
    Method *all = c ? class_copyMethodList(object_getClass(c), &n) : NULL;
    for (unsigned i = 0; i < n; i++) {
        NSString *s = NSStringFromSelector(method_getName(all[i]));
        if (![s hasPrefix:@"entryWith"] || ![s hasSuffix:@":"]) continue;
        s = [[s substringWithRange:NSMakeRange(9, 1)].lowercaseString stringByAppendingString:[s substringWithRange:NSMakeRange(10, s.length - 11)]];
        NSArray *these = [s componentsSeparatedByString:@":"];
        if ([[NSSet setWithArray:words.allKeys] isSubsetOfSet:[NSSet setWithArray:these]] && (!maker || these.count < names.count)) maker = method_getName(all[i]), names = these;
    }
    free(all);
    if (!maker) return nil;
    NSMethodSignature *types = [(id)c methodSignatureForSelector:maker];
    NSInvocation *call = [NSInvocation invocationWithMethodSignature:types];
    call.target = c; call.selector = maker;
    for (NSUInteger k = 0; k < names.count; k++) {
        id word = words[names[k]]; const char *t = [types getArgumentTypeAtIndex:k + 2];
        __unsafe_unretained id object = word; long long whole = [word respondsToSelector:@selector(longLongValue)] ? [word longLongValue] : 0; BOOL yes = whole != 0;
        if (*t == '@') [call setArgument:&object atIndex:k + 2];
        else if (*t == 'q') [call setArgument:&whole atIndex:k + 2];
        else if (*t == 'B') [call setArgument:&yes atIndex:k + 2];
        else return nil;
    }
    __unsafe_unretained id made = nil;
    [call invoke]; [call getReturnValue:&made];
    return made;
}
/* What fsb_set_time and fsb_apply_host put into UIKit's data, in the column's: the time, the network, Wi-Fi and the battery. */
static id fsb_column_data(id from) {
    id to = [NSClassFromString(@"STUIStatusBarData") new];
    static NSString *const parts[][2] = {{@"time", @"String"}, {@"shortTime", @"String"}, {@"cellular", @"Cellular"}, {@"wifi", @"Wifi"}, {@"mainBattery", @"Battery"}};
    static NSArray<NSArray<NSString *> *> *words;
    if (!words) words = @[@[@"stringValue"], @[@"stringValue"], @[@"type", @"stringValue", @"status", @"rawValue", @"displayValue"],
                          @[@"type", @"status", @"rawValue", @"displayValue"], @[@"capacity", @"state", @"saverMode", @"detailString"]];
    for (NSUInteger k = 0; k < words.count; k++) {
        NSString *name = [parts[k][0] stringByAppendingString:@"Entry"];
        id entry = [from respondsToSelector:NSSelectorFromString(name)] ? [from valueForKey:name] : nil;
        if (!entry) continue;
        NSMutableDictionary *said = [NSMutableDictionary dictionary];
        for (NSString *w in words[k]) if ([entry respondsToSelector:NSSelectorFromString(w)]) said[w] = [entry valueForKey:w];
        Class none = NSClassFromString([NSString stringWithFormat:@"STStatusBarData%@Entry", parts[k][1]]);
        BOOL on = !fsb_typed(entry, "isEnabled", "B16@0:8") || ((BOOL (*)(id, SEL))objc_msgSend)(entry, sel_registerName("isEnabled"));
        id made = on ? fsb_column_entry(parts[k][1], said) : fsb_responds(none, "disabledEntry") ? ((id (*)(id, SEL))objc_msgSend)(none, sel_registerName("disabledEntry")) : nil;
        NSString *set = [NSString stringWithFormat:@"set%@%@:", [name substringToIndex:1].uppercaseString, [name substringFromIndex:1]];
        if (made && fsb_typed(to, set.UTF8String, "v24@0:8@16")) ((void (*)(id, SEL, id))objc_msgSend)(to, NSSelectorFromString(set), made);
        else FSB_LOG("column: no %s", name.UTF8String);
    }
    return to;
}
static void fsb_give(id data) {
    if (fsb_column) data = fsb_column_data(data);
    if (data) ((void (*)(id, SEL, id))objc_msgSend)(fsb_bar, sel_registerName("updateWithData:"), data);
}
static void fsb_push_time(void) {
    if (!fsb_bar) return;
    Class D = NSClassFromString(@"_UIStatusBarData");
    id d = [D new];
    fsb_set_time(d);
    fsb_apply_host(d);
    fsb_give(d);
    if (fsb_dots) fsb_quiet_dots(fsb_bar);
}

static void fsb_arm_clock(void) {
    fsb_timer = dispatch_source_create(DISPATCH_SOURCE_TYPE_TIMER, 0, 0, dispatch_get_main_queue());
    double now = [[NSDate date] timeIntervalSince1970];
    double first = 60.0 - fmod(now, 60.0) + 0.05;
    dispatch_source_set_timer(fsb_timer, dispatch_time(DISPATCH_TIME_NOW, (int64_t)(first * NSEC_PER_SEC)), 60 * NSEC_PER_SEC, NSEC_PER_SEC / 4);
    dispatch_source_set_event_handler(fsb_timer, ^{ fsb_push_time(); fsb_sync_visibility("minute"); });
    dispatch_resume(fsb_timer);
}

static UIWindowScene *fsb_scene(void) {
    for (UIScene *s in UIApplication.sharedApplication.connectedScenes) {
        if (![s isKindOfClass:UIWindowScene.class]) continue;
        UIWindowScene *ws = (UIWindowScene *)s;
        /* lab 2 t126: also foreground-inactive. A system alert deactivates the scene (DisplayHost system_alert.m) while
         * SpringBoard's status bar stays; requiring active held the bar back until the alert was answered (MEASURED t126:
         * Ice Cubes' notification alert at launch, no level-1000 context until after it). */
        if (s.activationState != UISceneActivationStateForegroundActive && s.activationState != UISceneActivationStateForegroundInactive) continue;
        for (UIWindow *w in ws.windows) if (!w.hidden && w.bounds.size.width > 0 && w.rootViewController) return ws;
    }
    return nil;
}

/* The style the app wants, as UIKit resolves it for the scene host (-[UIStatusBarManager statusBarResolvedStyle]; the numbers and their
 * names are +[_UIStatusBar stringForStatusBarStyle:]'s): light or dark content when the app says so. An app that says nothing gets one of the
 * two automatic ones, where the page under the bar decides (below) and the page's light or dark mode only says which colour comes first. */
enum { FSB_LIGHT = 1, FSB_DARK = 2, FSB_INHERITED = 4, FSB_AUTO_LIGHT_FIRST = 0x40, FSB_AUTO_DARK_FIRST = 0x80 };
static BOOL fsb_automatic(NSInteger style) { return !(style & 0x3f); }
static NSInteger fsb_style(UIWindowScene *ws) {
    UIStatusBarManager *m = ws.statusBarManager;
    NSInteger r = fsb_typed(m, "statusBarResolvedStyle", "q16@0:8") ? ((NSInteger (*)(id, SEL))objc_msgSend)(m, sel_registerName("statusBarResolvedStyle")) : 0;
    if (r == FSB_LIGHT || r == FSB_DARK || r == FSB_AUTO_LIGHT_FIRST || r == FSB_AUTO_DARK_FIRST) return r;
    if (m.statusBarStyle == UIStatusBarStyleLightContent) return FSB_LIGHT;
    if (m.statusBarStyle == UIStatusBarStyleDarkContent) return FSB_DARK;
    return ws.traitCollection.userInterfaceStyle == UIUserInterfaceStyleLight ? FSB_AUTO_DARK_FIRST : FSB_AUTO_LIGHT_FIRST;
}

/* What the bar shows: light or dark writing, and a region (by its identifier) with a colour of its own. */
static NSInteger fsb_shown;
static NSDictionary<NSString *, NSNumber *> *fsb_shown_regions;
static id fsb_region(NSString *name) {
    return fsb_responds(fsb_bar, "regionWithIdentifier:") ? ((id (*)(id, SEL, id))objc_msgSend)(fsb_bar, sel_registerName("regionWithIdentifier:"), name) : nil;
}
static void fsb_paint(NSInteger style, NSDictionary<NSString *, NSNumber *> *regions) {
    if (fsb_typed(fsb_bar, "setStyle:", "v24@0:8q16")) ((void (*)(id, SEL, NSInteger))objc_msgSend)(fsb_bar, sel_registerName("setStyle:"), style);
    if ([regions isEqual:fsb_shown_regions]) return;
    for (NSString *name in @[@"leading", @"bottomLeading", @"center", @"trailing", @"systemUpdates"]) {
        id region = fsb_region(name);
        if (fsb_typed(region, "setStyle:", "v24@0:8q16"))
            ((void (*)(id, SEL, NSInteger))objc_msgSend)(region, sel_registerName("setStyle:"), regions[name] ? regions[name].integerValue : FSB_INHERITED);
    }
    SEL items = sel_registerName("_updateDisplayedItemsWithData:styleAttributes:extraAnimations:");
    if ([fsb_bar respondsToSelector:items] && fsb_responds(fsb_bar, "styleAttributes"))
        ((void (*)(id, SEL, id, id, id))objc_msgSend)(fsb_bar, items, nil, ((id (*)(id, SEL))objc_msgSend)(fsb_bar, sel_registerName("styleAttributes")), @[]);
}
/* The change itself takes as long as SpringBoard's: 0.6 of UIStatusBarAnimationParameters' own length. */
static void fsb_show(NSInteger style, NSDictionary<NSString *, NSNumber *> *regions, const char *why) {
    if (style == fsb_shown && [regions isEqual:fsb_shown_regions]) return;
    static int said;
    if (said++ < 16) FSB_LOG("writing %s -> %s%s why=%s", fsb_shown == FSB_LIGHT ? "light" : "dark", style == FSB_LIGHT ? "light" : "dark", regions.count ? " (one part on its own)" : "", why);
    void (^paint)(void) = ^{ fsb_paint(style, regions); };
    Class P = NSClassFromString(@"UIStatusBarAnimationParameters");
    SEL animate = sel_registerName("animateWithParameters:fromCurrentState:animations:completion:");
    id p = [P instancesRespondToSelector:sel_registerName("initWithDefaultParameters")] ? ((id (*)(id, SEL))objc_msgSend)([P alloc], sel_registerName("initWithDefaultParameters")) : nil;
    if (UIView.areAnimationsEnabled && [P respondsToSelector:animate] && fsb_typed(p, "duration", "d16@0:8") && fsb_typed(p, "setDuration:", "v24@0:8d16")) {
        double d = ((double (*)(id, SEL))objc_msgSend)(p, sel_registerName("duration"));
        ((void (*)(id, SEL, double))objc_msgSend)(p, sel_registerName("setDuration:"), d * 0.6);
        ((void (*)(id, SEL, id, BOOL, id, id))objc_msgSend)(P, animate, p, YES, paint, nil);
    } else paint();
    fsb_shown = style;
    fsb_shown_regions = regions;
}

/* An app that asks for nothing gets the colour that can be read on its page. READ (23F77, SystemStatusUI, whose STUIStatusBar is the bar that
 * SpringBoard draws; UIKit's own copy of that class, used here, lacks this part): behind each part of the bar lies a capture-only backdrop view,
 * a small square (_STUIStatusBarAddLumaView +0x35a44), and a _UILumaTrackingGroup joins them. The mean brightness of the squares decides: at 0.7
 * or over dark writing, at 0.4 or under light writing, between them the colour stays, so a page in the middle never makes it flicker. A part
 * that lies on the other side of the boundaries and more than 0.5 from the rest gets a colour of its own. An iPhone with an island has two
 * squares as high as the island in the middle of the leading and trailing part (-[STUIStatusBarVisualProvider_DynamicSplit
 * setupInContainerView:] +0x39bd0), an iPad two of pillSize's height at the outer edges and, with the main menu, one in the middle (..._Pad +0x1b65c).
 * MEASURED on 575 pictures of Apple's simulator (76 apps): dark writing on every page at 0.7 or over, light writing at 0.4 or under unless
 * the app asks for dark. The squares and the group are UIKit's own classes; this only builds what the provider builds.
 * FROSTLINE_STATUS_BAR_LUMA=0 (app child) = the light or dark mode alone decides, as before. */
typedef struct { double dark, light; } fsb_boundaries;
static const fsb_boundaries fsb_luma_boundaries = {0.4, 0.7};
enum { FSB_PAGE_LIGHT = 1, FSB_PAGE_DARK = 2 };   /* the group's levels: how the page under the bar is */
static NSInteger fsb_writing_on(NSUInteger level) { return level == FSB_PAGE_DARK ? FSB_LIGHT : FSB_DARK; }
static NSMapTable<UIView *, NSArray<NSString *> *> *fsb_luma_views;   /* square -> the regions it stands for */
static id fsb_luma_group;

@interface FSBLumaDelegate : NSObject
@end
@implementation FSBLumaDelegate
- (void)backgroundLumaGroup:(id)group didTransitionToLevel:(NSUInteger)level viewsWithDifferentLevels:(NSMapTable<UIView *, NSNumber *> *)views {
    (void)group;
    if (!fsb_automatic(fsb_cur_style)) return;
    NSMutableDictionary *regions = [NSMutableDictionary dictionary];
    for (UIView *v in views)
        for (NSString *name in [fsb_luma_views objectForKey:v]) regions[name] = @(fsb_writing_on([views objectForKey:v].unsignedIntegerValue));
    fsb_show(fsb_writing_on(level), regions, "page");
}
@end
static FSBLumaDelegate *fsb_luma_delegate;

/* The square's class under a name of the bar's own: what leaves the bar's parts out of an element tree does it by that beginning. */
static Class fsb_luma_class(void) {
    Class own = NSClassFromString(@"_UIStatusBarLumaView"), square = NSClassFromString(@"_UILumaTrackingBackdropView");
    if (!own && square && (own = objc_allocateClassPair(square, "_UIStatusBarLumaView", 0))) objc_registerClassPair(own);
    return own;
}
/* One square behind the region names[0], for all of names. */
static BOOL fsb_luma_add(UIView *container, NSArray<NSString *> *names, double side, NSLayoutAttribute edge) {
    id region = fsb_region(names[0]), item = fsb_responds(region, "layoutItem") ? ((id (*)(id, SEL))objc_msgSend)(region, sel_registerName("layoutItem")) : nil;
    id raw = [fsb_luma_class() alloc];
    if (!item || !fsb_typed(raw, "initWithTransitionBoundaries:delegate:frame:", "@72@0:8{?=dd}16@32{CGRect={CGPoint=dd}{CGSize=dd}}40")) return NO;
    UIView *v = ((UIView *(*)(id, SEL, fsb_boundaries, id, CGRect))objc_msgSend)(raw, sel_registerName("initWithTransitionBoundaries:delegate:frame:"), fsb_luma_boundaries, nil, CGRectZero);
    v.translatesAutoresizingMaskIntoConstraints = NO;
    /* measured at half the screen's pixels, but at least 32 of them a side */
    double screen = fsb_window.screen.scale > 0 ? fsb_window.screen.scale : 1;
    if ([[v.layer valueForKey:@"scale"] doubleValue] * screen * side < 32) { [v.layer setValue:@1 forKey:@"scale"]; side = MAX(side, 32 / screen); }
    [container insertSubview:v atIndex:0];
    NSLayoutConstraint *(^same)(NSLayoutAttribute) = ^(NSLayoutAttribute a) {
        return [NSLayoutConstraint constraintWithItem:v attribute:a relatedBy:NSLayoutRelationEqual toItem:item attribute:a multiplier:1 constant:0]; };
    NSLayoutConstraint *middle = same(NSLayoutAttributeCenterY);
    middle.priority = UILayoutPriorityDefaultHigh;
    [NSLayoutConstraint activateConstraints:@[same(edge), middle, [v.topAnchor constraintGreaterThanOrEqualToAnchor:container.topAnchor],
                                              [v.widthAnchor constraintEqualToConstant:side], [v.heightAnchor constraintEqualToConstant:side]]];
    [fsb_luma_views setObject:names forKey:v];
    return YES;
}
static void fsb_luma_install(double island) {
    BOOL pad = fl_screen_is_pad();   /* island: how high it is, 0 for a screen without one */
    if (island <= 0 && !pad) return;   /* the two layouts that were read */
    const char *on = getenv("FROSTLINE_STATUS_BAR_LUMA");
    if (on && !strcmp(on, "0")) { FSB_LOG("page brightness off (FROSTLINE_STATUS_BAR_LUMA=0)"); return; }
    id raw = [NSClassFromString(@"_UILumaTrackingGroup") alloc];
    UIView *container = fsb_responds(fsb_bar, "containerView") ? ((id (*)(id, SEL))objc_msgSend)(fsb_bar, sel_registerName("containerView")) : nil;
    id provider = fsb_responds(fsb_bar, "visualProvider") ? ((id (*)(id, SEL))objc_msgSend)(fsb_bar, sel_registerName("visualProvider")) : nil;
    double side = island;
    if (pad && fsb_typed(provider, "pillSize", "{CGSize=dd}16@0:8")) side = ((CGSize (*)(id, SEL))objc_msgSend)(provider, sel_registerName("pillSize")).height;
    BOOL made = side > 0 && container && fsb_typed(raw, "initWithTransitionBoundaries:minimumDifference:delegate:views:", "@56@0:8{?=dd}16d32@40@48") &&
                fsb_typed(raw, "unpauseAfterSeedingWithLumaLevel:", "v24@0:8Q16") && fsb_typed(raw, "setPaused:", "v20@0:8B16");
    fsb_luma_views = [NSMapTable strongToStrongObjectsMapTable];
    if (made && !pad)
        made = fsb_luma_add(container, @[@"leading", @"bottomLeading"], side, NSLayoutAttributeCenterX) && fsb_luma_add(container, @[@"trailing", @"systemUpdates"], side, NSLayoutAttributeCenterX);
    else if (made) {
        BOOL (*menu)(void) = (BOOL (*)(void))dlsym(RTLD_DEFAULT, "_UIEnhancedMainMenuEnabled");
        made = fsb_luma_add(container, @[@"leading"], side, NSLayoutAttributeLeading) && fsb_luma_add(container, @[@"trailing"], side, NSLayoutAttributeTrailing) &&
               (!menu || !menu() || fsb_luma_add(container, @[@"center"], side, NSLayoutAttributeCenterX));
    }
    if (!made) { FSB_LOG("page brightness refused: the bar's parts or their ABI differ"); return; }
    fsb_luma_delegate = [FSBLumaDelegate new];
    fsb_luma_group = ((id (*)(id, SEL, fsb_boundaries, double, id, id))objc_msgSend)(raw, sel_registerName("initWithTransitionBoundaries:minimumDifference:delegate:views:"),
                                                                                    fsb_luma_boundaries, 0.5, fsb_luma_delegate, fsb_luma_views.keyEnumerator.allObjects);
    FSB_LOG("page brightness on squares=%lu side=%.2f", (unsigned long)fsb_luma_views.count, side);
}
/* As the genuine bar does at each change of its style or visibility: measure only while the style is automatic and the bar can be seen, and begin
 * with the colour that the page's mode suggests. */
static void fsb_follow(const char *why) {
    if (fsb_column) {   /* this class has that part itself: it takes the two automatic styles as they are */
        ((void (*)(id, SEL, NSInteger))objc_msgSend)(fsb_bar, sel_registerName("setStyle:"), fsb_cur_style);
        return;
    }
    BOOL automatic = fsb_automatic(fsb_cur_style);
    NSUInteger first = fsb_cur_style == FSB_AUTO_LIGHT_FIRST ? FSB_PAGE_DARK : FSB_PAGE_LIGHT;
    if (fsb_luma_group) ((void (*)(id, SEL, BOOL))objc_msgSend)(fsb_luma_group, sel_registerName("setPaused:"), YES);
    if (!automatic || !fsb_luma_group) fsb_show(automatic ? fsb_writing_on(first) : fsb_cur_style, @{}, why);
    else if (!fsb_window.hidden) ((void (*)(id, SEL, NSUInteger))objc_msgSend)(fsb_luma_group, sel_registerName("unpauseAfterSeedingWithLumaLevel:"), first);
}

/* The island bar as SpringBoard lays it out: UIKit's provider for the screen's size with SpringBoard's edges (screen_geometry.h). Nil when
 * the class is missing: the caller then leaves the choice to UIKit. A method of another form: UIKit's provider with its own edges. */
static fl_status_bar_edges fsb_edges;
static NSDirectionalEdgeInsets fsb_edge_insets(id self, SEL cmd) {
    (void)self; (void)cmd;
    return NSDirectionalEdgeInsetsMake(fsb_edges.top, fsb_edges.leading, 0, fsb_edges.trailing);
}
static NSString *fsb_island_provider(UIScreen *screen, CGRect island) {
    BOOL medium = fl_status_bar_is_medium(screen.fixedCoordinateSpace.bounds.size.width);   /* the same on its side */
    NSString *name = medium ? @"_UIStatusBarVisualProvider_DynamicSplitMedium" : @"_UIStatusBarVisualProvider_DynamicSplit";
    NSString *own = medium ? @"_UIStatusBarVisualProvider_DynamicSplitMediumEdges" : @"_UIStatusBarVisualProvider_DynamicSplitEdges";
    Class base = NSClassFromString(name), made = NSClassFromString(own);
    if (!base) return nil;
    SEL edges = sel_registerName("edgeInsets");
    Method m = class_getInstanceMethod(base, edges);
    const char *enc = m ? method_getTypeEncoding(m) : NULL;
    if (!enc || strcmp(enc, "{NSDirectionalEdgeInsets=dddd}16@0:8")) { FSB_LOG("edges refused: ABI differs (%s)", enc ?: "no method"); return name; }
    double corner = fsb_typed(screen, "_displayCornerRadius", "d16@0:8") ? ((double (*)(id, SEL))objc_msgSend)(screen, sel_registerName("_displayCornerRadius")) : 0;
    fsb_edges = fl_status_bar_insets(corner, island.origin.y, screen.nativeScale);
    if (!made && (made = objc_allocateClassPair(base, own.UTF8String, 0))) {
        class_addMethod(made, edges, (IMP)fsb_edge_insets, enc);
        objc_registerClassPair(made);
    }
    FSB_LOG("island bar medium=%d corner=%.1f edges top=%.2f leading=%.2f trailing=%.2f", medium, corner, fsb_edges.top, fsb_edges.leading, fsb_edges.trailing);
    return made ? own : name;
}

/* -[UIScreen _exclusionArea] (the sensor housing / Dynamic Island shape) comes from the app's display-info provider.
 * MEASURED c4.3-d3/d4: nil on the owned screen (artworkSubtype 0) even when the host's UIS initialization display context
 * carries it (the screen's provider is UIKit's null provider here), so the island status bar laid every region out
 * around a zero rect. When UIKit has no exclusion area and the device identity says Dynamic Island, this answers with the
 * genuine UISDisplaySingleRectShape of the iPhone 17 island (x 138.33, y 14.0, 125.34 x 36.67 pt; MEASURED, Mac sim
 * iPhone 17 @3x capture). Every other screen query is untouched. */
static IMP fsb_exclusion_orig;
static id fsb_island;
static id fsb_exclusion(id self, SEL cmd) {
    id v = fsb_exclusion_orig ? ((id (*)(id, SEL))fsb_exclusion_orig)(self, cmd) : nil;
    return v ?: fsb_island;
}
static BOOL fsb_answer_exclusion(CGRect housing) {
    Class S = NSClassFromString(@"UISDisplaySingleRectShape");
    Method init = S ? class_getInstanceMethod(S, sel_registerName("initWithRect:")) : NULL;
    Method m = class_getInstanceMethod(UIScreen.class, sel_registerName("_exclusionArea"));
    if (!init || !m || strcmp(method_getTypeEncoding(init), "@48@0:8{CGRect={CGPoint=dd}{CGSize=dd}}16") || strcmp(method_getTypeEncoding(m), "@16@0:8")) {
        FSB_LOG("exclusion-area answer refused: ABI differs");
        return NO;
    }
    fsb_island = ((id (*)(id, SEL, CGRect))objc_msgSend)([S alloc], sel_registerName("initWithRect:"), housing);
    if (!fsb_exclusion_orig) fsb_exclusion_orig = method_setImplementation(m, (IMP)fsb_exclusion);
    return YES;
}

/* One capped dump of the bar's view tree (class, frame in window points, hidden/alpha) after the first layout. */
static int fsb_dumped;
static void fsb_dump(UIView *v, UIView *root, int depth) {
    if (fsb_dumped >= 40 || depth > 6) return;
    CGRect r = [v convertRect:v.bounds toView:root];
    fsb_dumped++;
    FSB_LOG("tree %*s%s %.1f,%.1f %.1fx%.1f hidden=%d alpha=%.2f", depth * 2, "", class_getName(v.class),
            r.origin.x, r.origin.y, r.size.width, r.size.height, v.hidden, v.alpha);
    for (UIView *c in v.subviews) fsb_dump(c, root, depth + 1);
}

/* lab 3 v49 L3-0276: the app's status-bar visibility. On a device SpringBoard shows the status bar only while the app's scene
 * client settings say it is visible (UIApplicationSceneClientSettings statusBarHidden, which UIKit fills from Info.plist
 * UIStatusBarHidden, the view controllers' prefersStatusBarHidden and -[UIApplication setStatusBarHidden:]). This module plays
 * SpringBoard's part, so it reads the same state UIKit computes for those settings (-[UIStatusBarManager isStatusBarHidden]
 * of the bar's scene) and hides its window when the app hides its status bar. It re-reads after every UIKit status-bar
 * appearance update (the selectors below, when present: UIKit calls them for setNeedsStatusBarAppearanceUpdate and on scene
 * changes) and at each minute tick.
 * UIKit's answer is only right when the scene host grants a status-bar height (L3-0270, the scene settings' statusBarHeight):
 * with none, isStatusBarHidden and the client settings' statusBarHidden are YES for every app (MEASURED v49: Ice Cubes, whose
 * view controller does not hide it). So this follows the app only when the scene's settings carry a non-zero statusBarHeight; otherwise
 * the bar stays shown, as before. MEASURED v49 (canon4.21.1 + L3-0270): SpaceQuest (Info.plist UIStatusBarHidden YES,
 * prefersStatusBarHidden YES) hidden=1, Ice Cubes hidden=0; all of UIStatusBarManager, UIApplication and both client-settings
 * objects agree. */
static UIWindowScene *fsb_window_scene;
static int fsb_hidden_state = -1;
/* The status-bar height the scene host granted (-[UIApplicationSceneSettings statusBarHeight] of the scene's settings), or 0. */
static double fsb_granted_height(UIWindowScene *ws) {
    SEL ss = sel_registerName("_effectiveUISettings"), hs = sel_registerName("statusBarHeight");
    Method m = class_getInstanceMethod(object_getClass(ws), ss);
    if (!m || strcmp(method_getTypeEncoding(m), "@16@0:8")) return 0;
    id settings = ((id (*)(id, SEL))objc_msgSend)(ws, ss);
    Method h = settings ? class_getInstanceMethod(object_getClass(settings), hs) : NULL;
    if (!h || strcmp(method_getTypeEncoding(h), "d16@0:8")) return 0;
    return ((double (*)(id, SEL))objc_msgSend)(settings, hs);
}
static BOOL fsb_app_hidden(UIWindowScene *ws) {
    if (!(fsb_granted_height(ws) > 0) && !fl_screens(NULL)) return NO;
    UIStatusBarManager *m = ws.statusBarManager;
    return m ? m.isStatusBarHidden : NO;
}
/* lab 2 t137 (#744): the glyph colour follows the scene's appearance. SpringBoard restyles its status bar when the app's scene
 * changes between light and dark (Settings > Display, `simctl ui appearance`); this chose the style once at install, so after
 * `frostline appearance dark` on a light app the bar kept black glyphs on the now black app (MEASURED t136: empty status bar
 * in dark). Re-evaluated on the window's userInterfaceStyle trait change, every status-bar appearance update and the minute tick. */
static void fsb_sync_style(const char *why) {
    if (!fsb_bar || !fsb_window_scene) return;
    NSInteger was = fsb_cur_style, st = fsb_style(fsb_window_scene);
    if (st == was) return;
    fsb_cur_style = st;
    FSB_LOG("style %#lx -> %#lx why=%s", (long)was, (long)st, why);
    fsb_follow(why);
}
static void fsb_sync_visibility(const char *why) {
    if (!fsb_window || !fsb_window_scene) return;
    fsb_sync_style(why);
    BOOL h = fsb_app_hidden(fsb_window_scene);
    if (h == fsb_hidden_state) return;
    fsb_hidden_state = h;
    fsb_window.hidden = h;
    fsb_follow(why);
    FSB_LOG("visibility app_hidden=%d window_hidden=%d why=%s", h, fsb_window.hidden, why);
}
/* w3-fixes r6: tap-to-scroll-top. On a device a tap in the status bar belongs to SpringBoard, not the app: it sends the app's scene
 * a UIStatusBarTapAction, and UIKit answers with -[UIStatusBarManager _handleScrollToTopAtXPosition:] (the scroll views under that
 * x whose scrollsToTop is on, topmost window first; the pinned runtime UIKitCore symbol strings, MEASURED). The band window is the only status-bar
 * piece in this process, so a tap recognizer on it plays SpringBoard's part and calls that same genuine entry point. A tap in the
 * band therefore no longer reaches the app's content, as on a device. FROSTLINE_STATUS_BAR_TAP_TO_TOP=0 (app child; set it with
 * FROSTLINE_CHILD_ENV_FROSTLINE_STATUS_BAR_TAP_TO_TOP=0) leaves the band non-interactive as before. */
/* The band window takes touches now, and a touched window becomes the key window unless it refuses (MEASURED r6: the band was
 * the key window after the first tap and the genuine scroll-to-top then found no scroll view; INFERRED: the app window would also lose
 * its first responder). SpringBoard's bar is never the app's key window. */
@interface FSBBandWindow : UIWindow
@end
@implementation FSBBandWindow
- (BOOL)canBecomeKeyWindow { return NO; }
@end
@interface FSBTapTarget : NSObject
- (void)tapped:(UITapGestureRecognizer *)g;
@end
@implementation FSBTapTarget
- (void)tapped:(UITapGestureRecognizer *)g {
    if (g.state != UIGestureRecognizerStateEnded) return;
    UIWindowScene *ws = fsb_window_scene;
    UIStatusBarManager *m = ws.statusBarManager;
    SEL sel = sel_registerName("_handleScrollToTopAtXPosition:");
    Method me = m ? class_getInstanceMethod(object_getClass(m), sel) : NULL;
    CGPoint p = [g locationInView:nil];
    if (!me) { FSB_LOG("tap-to-top: no _handleScrollToTopAtXPosition: on %s", m ? class_getName(object_getClass(m)) : "(no manager)"); return; }
    FSB_LOG("tap-to-top x=%.1f y=%.1f encoding=%s", p.x, p.y, method_getTypeEncoding(me));
    ((void (*)(id, SEL, double))objc_msgSend)(m, sel, p.x);
    FSB_LOG("tap-to-top done key_window=%s", ws.keyWindow ? class_getName(object_getClass(ws.keyWindow)) : "(none)");
}
@end
static FSBTapTarget *fsb_tap_target;
static void fsb_install_tap(UIWindow *w) {
    const char *on = getenv("FROSTLINE_STATUS_BAR_TAP_TO_TOP");
    if (on && !strcmp(on, "0")) { FSB_LOG("tap-to-top off (FROSTLINE_STATUS_BAR_TAP_TO_TOP=0)"); return; }
    fsb_tap_target = [FSBTapTarget new];
    UIView *hit = [[UIView alloc] initWithFrame:w.bounds];
    hit.backgroundColor = UIColor.clearColor;
    hit.autoresizingMask = UIViewAutoresizingFlexibleWidth | UIViewAutoresizingFlexibleHeight;
    [hit addGestureRecognizer:[[UITapGestureRecognizer alloc] initWithTarget:fsb_tap_target action:@selector(tapped:)]];
    [w addSubview:hit];
    w.userInteractionEnabled = YES;
    FSB_LOG("tap-to-top on");
}
#define FSB_HOOKS 6
static SEL fsb_hook_sel[FSB_HOOKS];
static IMP fsb_hook_orig[FSB_HOOKS];
static void fsb_fit(const char *why);
static void fsb_after_update(void) {
    /* after UIKit's own update has run (it may finish it on a later turn of the run loop) */
    dispatch_async(dispatch_get_main_queue(), ^{ fsb_sync_visibility("appearance-update"); fsb_fit("appearance-update"); });
}
/* Every hooked selector returns void and takes only object/integer arguments (x2-x4 on arm64), so one forwarding shape fits. */
#define FSB_HOOK_FN(i) static void fsb_hook_##i(id self, SEL cmd, void *a, void *b, void *c) { \
    ((void (*)(id, SEL, void *, void *, void *))fsb_hook_orig[i])(self, cmd, a, b, c); fsb_after_update(); }
FSB_HOOK_FN(0) FSB_HOOK_FN(1) FSB_HOOK_FN(2) FSB_HOOK_FN(3) FSB_HOOK_FN(4) FSB_HOOK_FN(5)
static IMP fsb_hook_fns[FSB_HOOKS] = {(IMP)fsb_hook_0, (IMP)fsb_hook_1, (IMP)fsb_hook_2, (IMP)fsb_hook_3, (IMP)fsb_hook_4, (IMP)fsb_hook_5};
static void fsb_hook_updates(void) {
    static const char *const sels[] = {"updateStatusBarAppearance", "updateStatusBarAppearanceWithAnimationParameters:",
        "updateStatusBarAppearanceWithClientSettings:transitionContext:",
        "_updateStatusBarAppearanceWithClientSettings:transitionContext:animationParameters:",
        "_updateVisibilityForWindow:targetOrientation:animationParameters:", "setStatusBarHidden:animationParameters:"};
    static const char *const classes[] = {"UIStatusBarManager", "UIWindowScene"};
    int n = 0;
    for (size_t k = 0; k < sizeof(classes) / sizeof(classes[0]); k++) {
        Class C = NSClassFromString(@(classes[k]));
        for (size_t i = 0; C && i < sizeof(sels) / sizeof(sels[0]) && n < FSB_HOOKS; i++) {
            Method m = class_getInstanceMethod(C, sel_registerName(sels[i]));
            const char *enc = m ? method_getTypeEncoding(m) : NULL;
            /* void return, at most three object/integer/pointer arguments (no float or struct argument) */
            if (!m || !enc || enc[0] != 'v' || strpbrk(enc + 1, "fd{(") || method_getNumberOfArguments(m) > 5) continue;
            BOOL dup = NO;
            for (int j = 0; j < n; j++) if (fsb_hook_sel[j] == method_getName(m) && fsb_hook_orig[j] == method_getImplementation(m)) dup = YES;
            if (dup) continue;
            fsb_hook_sel[n] = method_getName(m);
            /* hook the class that implements it (class_addMethod first, so a superclass implementation is not replaced) */
            IMP orig = method_getImplementation(m);
            if (class_addMethod(C, method_getName(m), fsb_hook_fns[n], enc)) fsb_hook_orig[n] = orig;
            else fsb_hook_orig[n] = method_setImplementation(m, fsb_hook_fns[n]);
            FSB_LOG("visibility hook %s %s", classes[k], sels[i]);
            n++;
        }
    }
    if (!n) FSB_LOG("visibility hook none (minute tick only)");
}

/* An iPad's bar is as high as the provider UIKit chooses for the iPad's screen says: +intrinsicContentSizeForOrientation:. 0 = not an iPad, or
 * the class does not answer. */
static double fsb_pad_height(UIView *bar, NSInteger orientation) {
    if (!fl_screen_is_pad() || !fsb_responds(bar, "visualProvider")) return 0;
    id provider = ((id (*)(id, SEL))objc_msgSend)(bar, sel_registerName("visualProvider"));
    SEL size = sel_registerName("intrinsicContentSizeForOrientation:");
    Method m = provider ? class_getClassMethod([provider class], size) : NULL;
    if (!m || strcmp(method_getTypeEncoding(m), "{CGSize=dd}24@0:8q16")) {
        FSB_LOG("iPad provider=%s: no height (%s)", provider ? class_getName([provider class]) : "(none)", m ? method_getTypeEncoding(m) : "no method");
        return 0;
    }
    double h = ((CGSize (*)(id, SEL, NSInteger))objc_msgSend)([provider class], size, orientation).height;
    FSB_LOG("iPad provider=%s orientation=%ld height=%.1f", class_getName([provider class]), (long)orientation, h);
    return h > 0 && h < 120 ? h : 0;
}

/* The island split lays its leading/trailing regions out around an avoidance frame, which SpringBoard sets to the
 * Dynamic Island's rect (zero here: items clipped at y 0 around x 201, MEASURED c4.3-1). iPhone 17 island at 402 pt:
 * x 138.3..263.7, y 14.0..50.7 (MEASURED, Mac sim iPhone 17 01-home-top@3x.png black pill / 3).
 * device-sizes step 1: the rect is the device profile's (FROSTLINE_SCREEN_ISLAND="x,y,w,h" points, run.py --device-profile; Mac probe
 * per size, a private note). Unset or malformed = the iPhone 17 rect above. */
static CGRect fsb_housing(CGFloat width) {
    const char *ir = getenv("FROSTLINE_SCREEN_ISLAND"); double ix, iy, iw, ih; char end;
    if (ir && *ir) {
        if (sscanf(ir, "%lf,%lf,%lf,%lf%c", &ix, &iy, &iw, &ih, &end) == 4 && ix >= 0 && iy >= 0 && iw > 0 && ih > 0 &&
            ix + iw <= width && iy + ih <= 120) return CGRectMake(ix, iy, iw, ih);
        FSB_LOG("FROSTLINE_SCREEN_ISLAND malformed (%s): the iPhone 17 rect", ir);
    }
    return CGRectMake(138.33, 14.0, 125.34, 36.67);
}
static BOOL fsb_housing_shown;   /* the provider lays the bar out around the island */

/* On a phone with two screens the time stands in a column at the right, over a ring that is battery, Wi-Fi and network in one, or, where
 * the app is higher than wide or wants its bar across, beside it at the top right (MEASURED on Apple's iPhone Duo). READ (24B91016s):
 * SpringBoard draws it with the same STUIStatusBar of SystemStatusUI.framework as every phone's bar, over the whole screen, with a provider
 * that lays its items out along either axis. UIKit's own copy of the class has no such provider, so this loads that framework, on such a
 * phone only. */
static int fsb_column_axis = -1;   /* 0 across, 1 a column */
/* What the app asks of its status bar (UIStatusBarManager.statusBarAxis: 0 across, 1 a column, -1 it does not say), on this screen. */
static int fsb_axis(UIWindowScene *ws, const fl_screen_row *row) {
    SEL ask = sel_registerName("statusBarAxis"); UIStatusBarManager *m = ws.statusBarManager;
    NSInteger said = m && fsb_typed(m, "statusBarAxis", "q16@0:8") ? ((NSInteger (*)(id, SEL))objc_msgSend)(m, ask) : -1;
    CGSize size = ws.coordinateSpace.bounds.size;
    return !(said == 0 || (row && !row->hole && size.width < size.height));
}
static const fl_screen_row *fsb_screen_row(UIWindowScene *ws) {   /* the screen the scene is on, whichever way it is turned */
    CGSize size = ws.coordinateSpace.bounds.size;
    return fl_screen_of_size(MIN(size.width, size.height), MAX(size.width, size.height));
}
static BOOL fsb_column_show(const char *why) {
    static void *framework; if (!framework) framework = dlopen("/System/Library/PrivateFrameworks/SystemStatusUI.framework/SystemStatusUI", RTLD_NOW);
    const fl_screen_row *row = fsb_screen_row(fsb_window_scene);
    CGSize size = fsb_window_scene.coordinateSpace.bounds.size;
    int axis = fsb_axis(fsb_window_scene, row);
    NSString *provider = row && row->hole ? @"STUIStatusBarVisualProvider_AxisAlignableSplitV68Cover" : @"STUIStatusBarVisualProvider_AxisAlignableSplit2007";
    Class B = NSClassFromString(@"STUIStatusBar"), D = NSClassFromString(@"_UIStatusBarData");
    id raw = [B alloc];
    if (!NSClassFromString(provider) || !NSClassFromString(@"STUIStatusBarData") || !fsb_responds(D, "staticDisplayData") || !fsb_typed(raw, "initWithStyle:", "@24@0:8q16") ||
        !fsb_typed(raw, "setStyle:", "v24@0:8q16") || !fsb_typed(raw, "_setVisualProviderClassName:", "v24@0:8@16") || !fsb_typed(raw, "updateWithData:", "v24@0:8@16")) {
        FSB_LOG("column refused: %s", framework ? "SystemStatusUI has another bar" : dlerror() ?: "?");
        return NO;
    }
    fsb_cur_style = fsb_style(fsb_window_scene);
    fsb_island = nil;
    if (row && row->hole) {   /* a camera in the screen's corner: the column begins under it. The screen says where, as Apple's does */
        id area = fsb_typed(fsb_window_scene.screen, "_exclusionArea", "@16@0:8") ? ((id (*)(id, SEL))objc_msgSend)(fsb_window_scene.screen, sel_registerName("_exclusionArea")) : nil;
        if (!area) FSB_LOG("column: the screen has no exclusion area; answered=%d", fsb_answer_exclusion(CGRectMake(row->camera[0], row->camera[1], row->camera[2], row->camera[3])));
    }
    UIView *bar = ((id (*)(id, SEL, NSInteger))objc_msgSend)(raw, sel_registerName("initWithStyle:"), fsb_cur_style);
    CGRect whole = CGRectMake(0, 0, size.width, size.height);
    bar.frame = whole;
    bar.userInteractionEnabled = NO;
    ((void (*)(id, SEL, id))objc_msgSend)(bar, sel_registerName("_setVisualProviderClassName:"), provider);
    if (fsb_typed(bar, "setTargetScreen:", "v24@0:8@16")) ((void (*)(id, SEL, id))objc_msgSend)(bar, sel_registerName("setTargetScreen:"), fsb_window_scene.screen);
    if (fsb_typed(bar, "setOrientation:", "v24@0:8q16")) ((void (*)(id, SEL, NSInteger))objc_msgSend)(bar, sel_registerName("setOrientation:"), fsb_window_scene.interfaceOrientation);
    {   /* the bar's own number for that axis, from its framework */
        NSInteger (*preferred)(NSInteger) = framework ? (NSInteger (*)(NSInteger))dlsym(framework, "_STUIStatusBarPreferredAxisForStatusBarAxis") : NULL;
        if (preferred && fsb_typed(bar, "setPreferredAxis:", "v24@0:8q16"))
            ((void (*)(id, SEL, NSInteger))objc_msgSend)(bar, sel_registerName("setPreferredAxis:"), preferred(axis));
        else FSB_LOG("column: no axis to set");
    }
    fsb_column_axis = axis;
    static const fl_screen_row *shown;   /* the other screen gets a window of its own: UIKit turns one that has no view controller only on the screen it was made for */
    if (fsb_window && row != shown) { fsb_window.hidden = YES; fsb_window.windowScene = nil; fsb_window = nil; }
    shown = row;
    if (!fsb_window) {
        fsb_window = [[FSBBandWindow alloc] initWithWindowScene:fsb_window_scene];
        fsb_window.windowLevel = UIWindowLevelStatusBar;
        fsb_window.userInteractionEnabled = NO;
        fsb_window.backgroundColor = UIColor.clearColor;
        fsb_window.opaque = NO;
    }
    [fsb_bar removeFromSuperview];
    fsb_window.frame = whole;
    [fsb_window addSubview:bar];
    fsb_bar = bar;
    fsb_hidden_state = fsb_app_hidden(fsb_window_scene);
    fsb_window.hidden = fsb_hidden_state;   /* an app hides it, and UIKit does on the outer screen's side */
    id data = [((id (*)(id, SEL))objc_msgSend)(D, sel_registerName("staticDisplayData")) copy];
    fsb_static_data = [data copy];
    fsb_set_time(data);
    fsb_apply_host(data);
    fsb_give(data);
    [bar setNeedsLayout]; [bar layoutIfNeeded];
    FSB_LOG("column %.0fx%.0f provider=%s orientation=%ld axis=%d hidden=%d style=%#lx why=%s", size.width, size.height, provider.UTF8String,
            (long)fsb_window_scene.interfaceOrientation, axis, fsb_hidden_state, (long)fsb_cur_style, why);
    return YES;
}
/* An iPad shows its status bar on its side too, across the longer edge: the bar follows the scene's width. A phone hides it there. On a
 * phone with two screens the column follows the scene to the other one, every turn, and the axis the app asks for. */
static void fsb_fit(const char *why) {
    if (!fsb_window || !fsb_bar || !fsb_window_scene || !(fl_screen_is_pad() || fsb_column)) return;
    if (fsb_column) {   /* the other screen, or the same one turned: the column has a layout for each */
        if (!CGSizeEqualToSize(fsb_window_scene.coordinateSpace.bounds.size, fsb_window.bounds.size) ||
            fsb_axis(fsb_window_scene, fsb_screen_row(fsb_window_scene)) != fsb_column_axis) fsb_column_show(why);
        return;
    }
    CGFloat width = fsb_window_scene.coordinateSpace.bounds.size.width;
    if (!(width > 0) || width == fsb_window.bounds.size.width) return;
    NSInteger orientation = fsb_window_scene.interfaceOrientation;
    double h = fsb_pad_height(fsb_bar, orientation);
    if (fsb_housing_shown) ((void (*)(id, SEL, CGRect))objc_msgSend)(fsb_bar, sel_registerName("setAvoidanceFrame:"), fsb_housing(width));
    CGRect frame = CGRectMake(0, 0, width, h > 0 ? h : fsb_window.bounds.size.height);
    if (fsb_responds(fsb_bar, "setOrientation:")) ((void (*)(id, SEL, NSInteger))objc_msgSend)(fsb_bar, sel_registerName("setOrientation:"), orientation);
    fsb_window.frame = frame;
    fsb_bar.frame = frame;
    [fsb_bar setNeedsLayout]; [fsb_bar layoutIfNeeded];
    FSB_LOG("fit width=%.1f height=%.1f orientation=%ld why=%s", width, frame.size.height, (long)orientation, why);
}
@interface FSBGeometry : NSObject
@end
@implementation FSBGeometry
- (void)observeValueForKeyPath:(NSString *)path ofObject:(id)object change:(NSDictionary *)change context:(void *)context {
    (void)path; (void)object; (void)change; (void)context;
    dispatch_async(dispatch_get_main_queue(), ^{ fsb_fit("geometry"); });
}
@end
static FSBGeometry *fsb_geometry;
static void fsb_watch(UIWindowScene *ws) {   /* UIWindowScene.effectiveGeometry is observable: it changes with every turn */
    fsb_geometry = [FSBGeometry new];
    [ws addObserver:fsb_geometry forKeyPath:@"effectiveGeometry" options:0 context:NULL];
}

static BOOL fsb_install(void) {
    UIWindowScene *ws = fsb_scene();
    if (!ws) return NO;
    if (fl_screens(NULL)) {   /* a phone with two screens has no bar across the top */
        fsb_window_scene = ws;
        fsb_column = YES;
        fsb_column = fsb_column_show("install");
        if (!fsb_column) return YES;
        fsb_watch(ws);
        fsb_arm_clock();
        fsb_hook_updates();
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC), dispatch_get_main_queue(), ^{ fsb_dump(fsb_bar, fsb_window, 0); });
        return YES;
    }
    Class SB = NSClassFromString(@"_UIStatusBar"), D = NSClassFromString(@"_UIStatusBarData");
    if (!SB || !D || ![SB instancesRespondToSelector:sel_registerName("initWithStyle:")] ||
        ![SB instancesRespondToSelector:sel_registerName("updateWithData:")] ||
        ![D respondsToSelector:sel_registerName("staticDisplayData")]) {
        FSB_LOG("refused: _UIStatusBar/_UIStatusBarData API differs");
        return YES;
    }
    NSInteger style = fsb_style(ws), first = !fsb_automatic(style) ? style : style == FSB_AUTO_LIGHT_FIRST ? FSB_LIGHT : FSB_DARK;
    UIView *bar = ((id (*)(id, SEL, NSInteger))objc_msgSend)([SB alloc], sel_registerName("initWithStyle:"), first);
    if (!bar) { FSB_LOG("refused: initWithStyle: returned nil"); return YES; }
    /* _UIStatusBar prepares its visual provider lazily from its bounds: size it before anything touches the provider
     * (c4.3-1: the provider prepared at zero bounds laid every item out around y 0, x 201). */
    CGFloat width = ws.screen.bounds.size.width;
    double top = ws.windows.firstObject.safeAreaInsets.top;
    bar.frame = CGRectMake(0, 0, width, top > 0 ? top : 54);
    /* UIKit picks the visual provider from the screen's shape (island/corner geometry), which the owned 1x screen does not
     * carry: it chose _UIStatusBarVisualProvider_LegacyPhone (20 pt, carrier name, centred time; MEASURED c4.3-e1).
     * The device identity does (P39: MobileGestalt DeviceSupportsDynamicIsland = 1), so the island phone provider is used,
     * as SpringBoard on an iPhone 17 does. LINUX_UI_OBSERVER_STATUS_BAR_PROVIDER overrides. */
    CGRect islandRect = fsb_housing(width);
    const char *forced = getenv("LINUX_UI_OBSERVER_STATUS_BAR_PROVIDER");
    NSString *providerName = forced && *forced ? @(forced) : nil;
    if (!providerName) {
        BOOL (*mg)(CFStringRef) = (BOOL (*)(CFStringRef))dlsym(RTLD_DEFAULT, "MGGetBoolAnswer");
        BOOL island = mg ? mg(CFSTR("DeviceSupportsDynamicIsland")) : NO;
        if (island) providerName = fsb_island_provider(ws.screen, islandRect);
        FSB_LOG("MobileGestalt DeviceSupportsDynamicIsland=%d (MGGetBoolAnswer %s)", island, mg ? "found" : "missing");
    }
    if (providerName && [providerName hasPrefix:@"_UIStatusBarVisualProvider_DynamicSplit"]) {
        id ex = fsb_responds(ws.screen, "_exclusionArea") ? ((id (*)(id, SEL))objc_msgSend)(ws.screen, sel_registerName("_exclusionArea")) : nil;
        if (!ex) FSB_LOG("screen _exclusionArea nil; answered=%d", fsb_answer_exclusion(CGRectMake(138.33, 14.0, 125.34, 36.67)));
    }
    if (providerName && fsb_responds(bar, "_setVisualProviderClassName:"))
        ((void (*)(id, SEL, id))objc_msgSend)(bar, sel_registerName("_setVisualProviderClassName:"), providerName);
    if (fsb_responds(bar, "setTargetScreen:")) ((void (*)(id, SEL, id))objc_msgSend)(bar, sel_registerName("setTargetScreen:"), ws.screen);
    if (fsb_responds(bar, "setOrientation:")) ((void (*)(id, SEL, NSInteger))objc_msgSend)(bar, sel_registerName("setOrientation:"), UIInterfaceOrientationPortrait);
    BOOL island_provider = providerName && [providerName hasPrefix:@"_UIStatusBarVisualProvider_DynamicSplit"];
    fsb_housing_shown = island_provider && fsb_responds(bar, "setAvoidanceFrame:");
    if (fsb_housing_shown) ((void (*)(id, SEL, CGRect))objc_msgSend)(bar, sel_registerName("setAvoidanceFrame:"), islandRect);
    Class providerClass = providerName ? NSClassFromString(providerName) : Nil;
    double h = 0;
    if (providerClass && [providerClass respondsToSelector:sel_registerName("height")])
        h = ((double (*)(id, SEL))objc_msgSend)(providerClass, sel_registerName("height"));
    if (!(h > 0 && h < 120)) h = fsb_pad_height(bar, UIInterfaceOrientationPortrait);
    if (!(h > 0 && h < 120)) h = top > 0 ? top : 54;
    bar.frame = CGRectMake(0, 0, width, h);

    UIWindow *w = [[FSBBandWindow alloc] initWithWindowScene:ws];
    w.frame = CGRectMake(0, 0, width, h);
    w.windowLevel = UIWindowLevelStatusBar;
    w.userInteractionEnabled = NO;
    w.backgroundColor = UIColor.clearColor;
    w.opaque = NO;
    bar.userInteractionEnabled = NO;
    [w addSubview:bar];
    fsb_window_scene = ws;
    fsb_install_tap(w);   /* w3-fixes r6 */
    fsb_hidden_state = fsb_app_hidden(ws);
    w.hidden = fsb_hidden_state;   /* ordered front, never made key; hidden while the app hides its status bar (L3-0276) */

    id data = [((id (*)(id, SEL))objc_msgSend)(D, sel_registerName("staticDisplayData")) copy];
    fsb_static_data = [data copy];
    fsb_set_time(data);
    BOOL host = fsb_apply_host(data);
    FSB_LOG("data source=%s", host ? "host" : "staticDisplayData");
    ((void (*)(id, SEL, id))objc_msgSend)(bar, sel_registerName("updateWithData:"), data);
    [bar setNeedsLayout]; [bar layoutIfNeeded];
    if (fsb_dots) fsb_quiet_dots(bar);
    id provider = fsb_responds(bar, "visualProvider") ? ((id (*)(id, SEL))objc_msgSend)(bar, sel_registerName("visualProvider")) : nil;
    fsb_window = w; fsb_bar = bar;
    if (fl_screen_is_pad()) {
        fsb_watch(ws);
        fsb_fit("install");
    }
    fsb_arm_clock();
    fsb_hook_updates();   /* lab 3 v49 L3-0276 */
    fsb_cur_style = style;   /* lab 2 t137 */
    fsb_shown = first; fsb_shown_regions = @{};
    fsb_luma_install(island_provider ? islandRect.size.height : 0);
    fsb_follow("install");
    if ([w respondsToSelector:sel_registerName("registerForTraitChanges:withHandler:")])
        [w registerForTraitChanges:@[UITraitUserInterfaceStyle.class] withHandler:^(id<UITraitEnvironment> env, UITraitCollection *previous) {
            fsb_sync_style("trait");
        }];
    FSB_LOG("visibility app_hidden=%d window_hidden=%d granted_height=%.1f why=install", fsb_hidden_state, w.hidden, fsb_granted_height(ws));
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC), dispatch_get_main_queue(), ^{ fsb_sync_visibility("install+1s"); });
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 2 * NSEC_PER_SEC), dispatch_get_main_queue(), ^{
        UIView *root = fsb_window;
        if (root) { [root layoutIfNeeded]; fsb_dump(fsb_bar, root, 0); }   /* one capped layout record (<= 40 lines) */
    });
    double corner = fsb_responds(ws.screen, "_displayCornerRadius") ? ((double (*)(id, SEL))objc_msgSend)(ws.screen, sel_registerName("_displayCornerRadius")) : -1;
    FSB_LOG("screen _displayCornerRadius=%.1f avoidance=%d", corner, island_provider);
    FSB_LOG("installed provider=%s height=%.1f width=%.1f style=%#lx scene_safe_top=%.1f window_level=%.0f key=%d entries=%s",
            provider ? class_getName([provider class]) : "(none)", h, width, (long)style, top, (double)w.windowLevel,
            w.isKeyWindow, [[[data description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "] substringToIndex:MIN((NSUInteger)240, [[data description] length])].UTF8String);
    return YES;
}

/* The app of a UI test runs without the observer, which tells DisplayHost elsewhere what an app declares (launcher.c sets this for it). */
static BOOL fsb_alone(void) {
    const char *on = getenv("LINUX_UI_OBSERVER_EARLY_SERVICES");
    return on && !strcmp(on, "1");
}

static void fsb_try(void) {
    if (fsb_window) return;
    @try {
        if (fsb_install()) {
            if (fsb_alone()) fl_early_services(CFBundleGetInfoDictionary(CFBundleGetMainBundle()));
            return;
        }
    } @catch (NSException *x) {
        FSB_LOG("refused: exception %s", x.reason.UTF8String ?: "?");
        return;
    }
    if (++fsb_attempts < 600) dispatch_after(dispatch_time(DISPATCH_TIME_NOW, NSEC_PER_SEC / 2), dispatch_get_main_queue(), ^{ fsb_try(); });
    else FSB_LOG("refused: no active window scene after %d attempts", fsb_attempts);
}

__attribute__((constructor)) static void frostline_status_bar_install(void) {
    const char *on = getenv("LINUX_UI_OBSERVER_STATUS_BAR");
    if (!on || strcmp(on, "1")) return;
    if (fsb_alone()) fl_early_calendar(CFBundleGetInfoDictionary(CFBundleGetMainBundle()));
    dispatch_async(dispatch_get_main_queue(), ^{ fsb_try(); });
    /* That first try comes before there is a window, the next one half a second later. MEASURED 12-26: there the app's main thread stood
     * for 200 ms, as the bar's view classes waited for the accessibility bundles that load after the first picture (text_input.m,
     * ax_runtime_after_first_frame), and what the app had fetched meanwhile waited with it. So the bar goes in as soon as the first
     * picture is out (ui_observer.m posts this), in a turn of its own; the tries above stay for a process that never posts it. */
    __block id token = [[NSNotificationCenter defaultCenter] addObserverForName:@"FrostlineUIReady" object:nil queue:nil usingBlock:^(NSNotification *note) {
        (void)note;
        if (token) { [[NSNotificationCenter defaultCenter] removeObserver:token]; token = nil; }
        dispatch_async(dispatch_get_main_queue(), ^{
            if (fsb_window) return;
            @try { fsb_install(); } @catch (NSException *x) { FSB_LOG("not yet: exception %s", x.reason.UTF8String ?: "?"); }
        });
    }];
}
