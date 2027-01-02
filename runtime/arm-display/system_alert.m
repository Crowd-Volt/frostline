/* lab 2 C47: system alerts (SpringBoard's com.apple.SBUserNotification) hosted by DisplayHost.
 *
 * On a simulator, daemons that must ask the user (tccd for camera/photos/contacts/microphone..., and any other
 * CFUserNotification client) send a CFUserNotification request to SpringBoard's com.apple.SBUserNotification port;
 * SpringBoard shows an alert above every app and replies with the button the user tapped. Under Frostline nothing
 * served that name, so the genuine tccd's prompt failed (MEASURED lab 2 c11A: tccd bootstrap lookup
 * com.apple.SBUserNotification error 124) and every prompt read as "denied" with no alert.
 *
 * Wire (CoreFoundation CFUserNotification.c, checked against the messages logged here):
 *   request  mach_msg_base_t + an XML/binary property list (the alert dictionary, with CF's Token/Timeout keys);
 *            msgh_id = the CFUserNotification flags; msgh_remote_port (as received) = the client's reply right.
 *            A request whose flags carry kCFUserNotificationCancelFlag (1<<3) cancels the alert with that Token;
 *            kCFUserNotificationUpdateFlag (1<<4) replaces its contents.
 *   reply    mach_msg_base_t (+ an optional property list of field values); msgh_id = the response flags
 *            (0 default button, 1 alternate, 2 other, 3 cancel).
 *
 * The alert is drawn by DisplayHost into an overlay layer composed above every app window (genuine_ca_output.m adds
 * cv_system_overlay_layer() last to each composed root). While an alert is up it is modal, as on a device: the touch
 * injector hands every input plan to cv_system_alert_consume() and nothing reaches the app; a tap on a button answers.
 * State for agents/harnesses: /frames/frostline-system-alert.json (title, message, buttons with centres); stderr
 * "frostline-system-alert show|answer|cancel|policy".
 * CI policy (off by default): LINUX_DISPLAY_SYSTEM_ALERT_POLICY=allow|deny|default|alternate|other answers at once,
 * still drawn for one commit, logged and recorded in the state file. allow = the positive button (Other when present,
 * else Default), deny = the refusal (with Other: Default, else Alternate; without: Alternate, else cancel). */
#import <Foundation/Foundation.h>
#import <QuartzCore/QuartzCore.h>
#import <objc/message.h>   /* lab 2 t119 */
#import <CoreText/CoreText.h>
#include <mach/mach.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include <fcntl.h>
#include <dlfcn.h>
#include <errno.h>
#include <stdlib.h>
#include "screen_geometry.h"
#include "system_overlay_turn.h"   /* what stands over the app and a full-size picture take turns */
#include "system_alert_turn.h"   /* when a question stands, and what the app is told */

#define SA_LOG(...) fprintf(stderr, "frostline-system-alert " __VA_ARGS__)
#define SA_CANCEL_FLAG (1u << 3)
#define SA_UPDATE_FLAG (1u << 4)

typedef struct { CGRect frame; NSString *title; int response; } sa_button;

static mach_port_t sa_port;
static CALayer *sa_overlay;            /* persistent container, composed last in every root */
static CALayer *sa_alert_root, *sa_banner_root;   /* lab 2 C51: alert and notification banner share the overlay */
static _Atomic int sa_banner_visible;
#include "system_sheet.h"   /* iOS's own sheets (Face ID) above the app, in the same overlay */
static CGRect sa_banner_frame;
static unsigned sa_banner_serial;
static void (^sa_banner_tap)(void);
static NSDictionary *sa_banner_info;   /* what the banner that is up says, for a state written anew */
static pthread_mutex_t sa_lock = PTHREAD_MUTEX_INITIALIZER;
static _Atomic int sa_visible;
static struct {
    mach_port_t reply; mach_msg_type_name_t reply_type; int token; pid_t pid;
    NSString *title, *message; sa_button buttons[3]; int nbuttons; unsigned serial; NSDictionary *request;
    CGRect frames[3]; NSString *icon;   /* lab 2 t117: platter, title, message; header image path */
} sa_cur;
static unsigned sa_serial;
/* lab 2 C50: requests that arrive while an alert is up wait here, in order, as SpringBoard queues alerts (each entry:
 * @{d, reply, rtype, pid, token}). Before C50 a new request replaced the visible one and answered it with cancel, so two
 * daemons prompting together (tccd and locationd) lost all but the last prompt (MEASURED lab 2 t13 p13a). */
static NSMutableArray<NSDictionary *> *sa_pending;
/* A question that comes while the app in front is being started waits here until the app was told that it is active (system_alert_turn.h). Shown at once, it came
 * first in a UI test: the app was told neither that it is active nor that it stops being so (4 starts of 4). */
static unsigned sa_hold_turn; static BOOL sa_holds;
static BOOL sa_app_starts(void) {
    int (*fn)(void) = (int (*)(void))dlsym(RTLD_DEFAULT, "linux_display_scene_starting");
    return fn && fn();
}
static void sa_show_next_locked(BOOL whatever);
static void sa_hold_locked(void) {
    if (sa_holds) return;
    sa_holds = YES; unsigned turn = ++sa_hold_turn;
    SA_LOG("hold why=app-starts\n");
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(FL_QUESTION_HOLD_S * NSEC_PER_SEC)), dispatch_get_global_queue(0, 0), ^{
        pthread_mutex_lock(&sa_lock); if (sa_holds && turn == sa_hold_turn) sa_show_next_locked(YES); pthread_mutex_unlock(&sa_lock); });
}
/* the app in front was told that it is active (host_scene.m): what waited for that comes now. Its question is no part of the caller's work. */
__attribute__((visibility("default"))) void cv_system_alert_start_over(void) {
    dispatch_async(dispatch_get_global_queue(0, 0), ^{ pthread_mutex_lock(&sa_lock); sa_show_next_locked(NO); pthread_mutex_unlock(&sa_lock); });
}
static void sa_show_locked(NSDictionary *d, mach_port_t reply, mach_msg_type_name_t rtype, pid_t pid, int token, BOOL update);
static void sa_show_next_locked(BOOL whatever) {
    if (atomic_load(&sa_visible) || !sa_pending.count) { sa_holds = NO; return; }
    if (!whatever && sa_app_starts()) { sa_hold_locked(); return; }
    sa_holds = NO;
    NSDictionary *e = sa_pending.firstObject; [sa_pending removeObjectAtIndex:0];
    SA_LOG("dequeue token=%d pending=%lu\n", [e[@"token"] intValue], (unsigned long)sa_pending.count);
    sa_show_locked(e[@"d"], (mach_port_t)[e[@"reply"] unsignedIntValue], (mach_msg_type_name_t)[e[@"rtype"] unsignedIntValue],
                   (pid_t)[e[@"pid"] intValue], [e[@"token"] intValue], NO);
}
static int sa_policy = -1;
static int preferred;                  /* response of the bold button */            /* -1 interactive, else the response to answer with */

/* every change of the overlay goes through sa_change and sa_changed (system_overlay_turn.h) */
__attribute__((visibility("default"))) void cv_system_overlay_hold(int on) { fl_overlay_picture(on); }
static void sa_change(void) { fl_overlay_change_begins(); [CATransaction begin]; [CATransaction setDisableActions:YES]; }
static void sa_changed(void) {
    static long ms = -1; if (ms < 0) { const char *e = getenv("LINUX_DISPLAY_OVERLAY_WAIT_MS"); ms = e && *e ? atol(e) : FL_OVERLAY_WAIT_MS; if (ms < 0) ms = FL_OVERLAY_WAIT_MS; }
    [CATransaction commit]; [CATransaction flush];
    if (!fl_overlay_change_ends(ms)) SA_LOG("overlay-change not confirmed in %ld ms, a picture may go first\n", ms);
}
static void fl_overlay_confirm(void) { @autoreleasepool {
    SEL wait = sel_registerName("synchronize"); if ([CATransaction respondsToSelector:wait]) ((void (*)(id, SEL))objc_msgSend)(CATransaction.class, wait); } }
/* a layer that leaves the tree and comes back is sent with all it has */
static void fl_overlay_again(void) { @autoreleasepool {
    SA_LOG("overlay-change sent again: a picture went before it was confirmed\n");
    sa_change();
    NSArray *all = sa_overlay.sublayers; BOOL hidden = sa_overlay.hidden; sa_overlay.sublayers = nil;
    [CATransaction commit]; [CATransaction flush]; [CATransaction begin]; [CATransaction setDisableActions:YES];
    sa_overlay.sublayers = all; sa_overlay.hidden = hidden;
    sa_changed(); } }
__attribute__((visibility("default"))) CALayer *cv_system_overlay_layer(void) {
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        [CATransaction begin]; [CATransaction setDisableActions:YES];
        sa_overlay = [CALayer layer];
        sa_overlay.frame = CGRectMake(0, 0, FL_SCREEN_PT_W, FL_SCREEN_PT_H);
        sa_overlay.hidden = YES; sa_overlay.zPosition = 0; sa_overlay.name = @"frostline-system-overlay";
        sa_sheet_root = [CALayer layer]; sa_sheet_root.frame = sa_overlay.bounds; [sa_overlay addSublayer:sa_sheet_root];   /* system_sheet.h */
        sa_banner_root = [CALayer layer]; sa_banner_root.frame = sa_overlay.bounds; [sa_overlay addSublayer:sa_banner_root];
        sa_alert_root = [CALayer layer]; sa_alert_root.frame = sa_overlay.bounds; [sa_overlay addSublayer:sa_alert_root];
        [CATransaction commit];
    });
    return sa_overlay;
}

/* A phone with two screens: an alert and a banner are laid out in the points of the app as it stands on the screen that is lit, and turned
 * onto the glass with it (the inner screen lies in the phone on its side). Their frames are kept so; what leaves here, and the touches that
 * come, are in points of the glass. Every other phone has no such screen (sa_on NULL): the display upright, as before. */
static const fl_screen_row *sa_on; static long sa_turn = 1;
static CGSize sa_size(void) { return sa_on ? sa_alert_root.bounds.size : CGSizeMake(FL_SCREEN_PT_W, FL_SCREEN_PT_H); }
static CGRect sa_on_glass(CGRect r) {
    double v[4] = {r.origin.x, r.origin.y, r.size.width, r.size.height};
    if (sa_on) fl_rect_on_glass(sa_on, sa_turn, v);
    return CGRectMake(v[0], v[1], v[2], v[3]);
}
static CGPoint sa_from_glass(double x, double y) { if (sa_on) fl_display_to_scene(sa_turn, &x, &y); return CGPointMake(x, y); }
static void sa_safe(double *top, double *bottom) {
    double at[4], safe[4]; if (!sa_on) { *top = FL_SAFE_TOP; *bottom = FL_SAFE_BOTTOM; return; }
    fl_screen_clock(sa_on, sa_turn, 0, 0, at, safe); *top = safe[0]; *bottom = safe[2];
}
/* folded half open now: the line the posture was asked with, read where something is laid out */
static int sa_half(void) { fl_posture now; return fl_posture_read(open(FL_POSTURE_FILE, FL_POSTURE_OPEN), &now) && now.status == 2; }
static void sa_stand_again(void);
static void sa_stand_soon(void) {
    if (atomic_load(&sa_visible) || atomic_load(&sa_banner_visible)) dispatch_async(dispatch_get_global_queue(0, 0), ^{ sa_stand_again(); });
}
/* called when a phone with two screens is folded: from half open to open its screen stays, and no new tree comes */
__attribute__((visibility("default"))) void cv_system_overlay_fold(void) { if (sa_on) sa_stand_soon(); }
/* called with each new tree of the app's windows (genuine_ca_output.m), ORIENTATION 0: not known yet */
__attribute__((visibility("default"))) void cv_system_overlay_stand(CGSize screen, long orientation) {
    const fl_screen_row *on = fl_screen_of_size(screen.width, screen.height);
    if (!on || (on == sa_on && (!orientation || orientation == sa_turn))) return;
    long turn = orientation >= 1 && orientation <= 4 ? orientation : fl_interface_on(on, 1);
    CGSize size = turn >= 3 ? CGSizeMake(screen.height, screen.width) : screen;
    static const double angle[5] = {0, 0, M_PI, M_PI_2, -M_PI_2};
    sa_overlay.frame = sa_sheet_root.frame = CGRectMake(0, 0, screen.width, screen.height);   /* a sheet's own UIKit turns it */
    for (CALayer *plane in @[sa_banner_root, sa_alert_root]) {
        plane.bounds = CGRectMake(0, 0, size.width, size.height); plane.position = CGPointMake(screen.width / 2, screen.height / 2);
        plane.transform = CATransform3DMakeRotation(angle[turn], 0, 0, 1);
    }
    sa_on = on; sa_turn = turn;
    sa_stand_soon();
}

static BOOL sa_dark(void) {
    const char *s = getenv("FROSTLINE_SCENE_USER_INTERFACE_STYLE");
    return s && (!strcmp(s, "dark") || !strcmp(s, "2"));
}

static CGColorRef sa_rgba(double r, double g, double b, double a) {
    /* small fixed palette: cached for the process, never released */
    static struct { double k[4]; CGColorRef c; } cache[16]; static int n;
    for (int i = 0; i < n; i++) if (cache[i].k[0] == r && cache[i].k[1] == g && cache[i].k[2] == b && cache[i].k[3] == a) return cache[i].c;
    CGColorRef c = CGColorCreateSRGB(r, g, b, a);
    if (n < 16) { cache[n].k[0] = r; cache[n].k[1] = g; cache[n].k[2] = b; cache[n].k[3] = a; cache[n].c = c; n++; }
    return c;
}

static NSAttributedString *sa_text_aligned(NSString *s, CGFloat size, BOOL bold, CGColorRef color, CTTextAlignment align, CGFloat line) {
    CTFontRef font = CTFontCreateUIFontForLanguage(bold ? kCTFontUIFontEmphasizedSystem : kCTFontUIFontSystem, size, NULL);
    CTParagraphStyleSetting set[3] = { { kCTParagraphStyleSpecifierAlignment, sizeof(align), &align },
                                       { kCTParagraphStyleSpecifierMinimumLineHeight, sizeof(line), &line },
                                       { kCTParagraphStyleSpecifierMaximumLineHeight, sizeof(line), &line } };
    CTParagraphStyleRef para = CTParagraphStyleCreate(set, line > 0 ? 3 : 1);
    NSDictionary *attrs = @{ (__bridge id)kCTFontAttributeName: (__bridge id)font, (__bridge id)kCTForegroundColorAttributeName: (__bridge id)color,
                             (__bridge id)kCTParagraphStyleAttributeName: (__bridge id)para };
    NSAttributedString *a = [[NSAttributedString alloc] initWithString:s ?: @"" attributes:attrs];
    CFRelease(font); CFRelease(para);
    return a;
}

static NSAttributedString *sa_text(NSString *s, CGFloat size, BOOL bold, CGColorRef color) {
    return sa_text_aligned(s, size, bold, color, kCTTextAlignmentCenter, 0);
}

/* A button's title is of medium weight on the Mac ("Don't Allow" is 88.7 pt wide there; regular: 86). */
static NSAttributedString *sa_button_text(NSString *s, CGColorRef color) {
    NSMutableAttributedString *a = [sa_text(s, 17, NO, color) mutableCopy];
    if (!a.length) return a;
    CTFontRef font = (__bridge CTFontRef)[a attribute:(__bridge id)kCTFontAttributeName atIndex:0 effectiveRange:NULL];
    NSDictionary *medium = @{ (__bridge id)kCTFontTraitsAttribute: @{ (__bridge id)kCTFontWeightTrait: @0.23 } };
    CTFontDescriptorRef d = CTFontDescriptorCreateWithAttributes((__bridge CFDictionaryRef)medium);
    CTFontRef m = CTFontCreateCopyWithAttributes(font, 17, NULL, d);
    if (m) { [a addAttribute:(__bridge id)kCTFontAttributeName value:(__bridge id)m range:NSMakeRange(0, a.length)]; CFRelease(m); }
    CFRelease(d);
    return a;
}

static CGFloat sa_height(NSAttributedString *a, CGFloat width) {
    if (!a.length) return 0;
    CTFramesetterRef fs = CTFramesetterCreateWithAttributedString((__bridge CFAttributedStringRef)a);
    CGSize sz = CTFramesetterSuggestFrameSizeWithConstraints(fs, CFRangeMake(0, 0), NULL, CGSizeMake(width, CGFLOAT_MAX), NULL);
    CFRelease(fs);
    return ceil(sz.height);
}

/* lab 2 t117: line count and first baseline (from the frame top) of `a` set in `width`, as CoreText lays it out, so a
 * text layer can be placed by its baselines (iOS 26 alerts are specified by baseline pitch, see sa_draw). */
static int sa_lines(NSAttributedString *a, CGFloat width, CGFloat *first_baseline) {
    *first_baseline = 0;
    if (!a.length) return 0;
    CTFramesetterRef fs = CTFramesetterCreateWithAttributedString((__bridge CFAttributedStringRef)a);
    CGFloat H = 4000;
    CGPathRef path = CGPathCreateWithRect(CGRectMake(0, 0, width, H), NULL);
    CTFrameRef fr = CTFramesetterCreateFrame(fs, CFRangeMake(0, 0), path, NULL);
    CFArrayRef lines = CTFrameGetLines(fr);
    int n = (int)CFArrayGetCount(lines);
    if (n) { CGPoint o; CTFrameGetLineOrigins(fr, CFRangeMake(0, 1), &o); *first_baseline = H - o.y; }
    CFRelease(fr); CGPathRelease(path); CFRelease(fs);
    return n;
}

static CATextLayer *sa_text_layer(NSAttributedString *a, CGRect frame) {
    CATextLayer *t = [CATextLayer layer];
    t.string = a; t.wrapped = YES; t.alignmentMode = kCAAlignmentCenter; t.contentsScale = fl_screen_is_pad() ? 2 : 3; t.frame = frame;   /* the screen's own pixels, not one a point */
    return t;
}

/* lab 2 t117: `a` set in `width`, one text layer per line, line i's baseline at first_baseline + i * pitch (CATextLayer keeps
 * the font's own line height and ignores a paragraph line height: MEASURED 20/18 pt pitch where Apple's alert has 22/20).
 * Returns the frame covering the lines (zero when empty). */
static CGRect sa_add_lines(CALayer *content, NSAttributedString *a, CGFloat x, CGFloat width, CGFloat first_baseline, CGFloat pitch) {
    if (!a.length) return CGRectZero;
    CTFramesetterRef fs = CTFramesetterCreateWithAttributedString((__bridge CFAttributedStringRef)a);
    CGPathRef path = CGPathCreateWithRect(CGRectMake(0, 0, width, 4000), NULL);
    CTFrameRef fr = CTFramesetterCreateFrame(fs, CFRangeMake(0, 0), path, NULL);
    CFArrayRef lines = CTFrameGetLines(fr);
    CGRect all = CGRectZero;
    for (CFIndex i = 0; i < CFArrayGetCount(lines); i++) {
        CTLineRef line = (CTLineRef)CFArrayGetValueAtIndex(lines, i);
        CFRange r = CTLineGetStringRange(line);
        CGFloat asc = 0, desc = 0, lead = 0;
        CTLineGetTypographicBounds(line, &asc, &desc, &lead);
        NSAttributedString *sub = [a attributedSubstringFromRange:NSMakeRange((NSUInteger)r.location, (NSUInteger)r.length)];
        CGFloat b = first_baseline + pitch * (CGFloat)i;
        CGRect f = CGRectMake(x, b - asc, width + 4, ceil(asc + desc) + 2);   /* +4: no re-wrap of a line set at `width` */
        CATextLayer *t = sa_text_layer(sub, f); t.wrapped = NO; t.alignmentMode = kCAAlignmentNatural;
        [content addSublayer:t];
        all = CGRectIsEmpty(all) ? f : CGRectUnion(all, f);
    }
    CFRelease(fr); CGPathRelease(path); CFRelease(fs);
    return all;
}

static void sa_write_state(const char *state, int answer) {
    NSMutableDictionary *d = [@{ @"state": @(state), @"serial": @(sa_cur.serial), @"token": @(sa_cur.token), @"client_pid": @(sa_cur.pid),
                                 @"title": sa_cur.title ?: @"", @"message": sa_cur.message ?: @"" } mutableCopy];
    NSMutableArray *bs = [NSMutableArray array];
    for (int i = 0; i < sa_cur.nbuttons; i++) {
        CGRect f = sa_on_glass(sa_cur.buttons[i].frame);
        [bs addObject:@{ @"title": sa_cur.buttons[i].title ?: @"", @"response": @(sa_cur.buttons[i].response),
                         @"frame": @[@(f.origin.x), @(f.origin.y), @(f.size.width), @(f.size.height)],
                         @"center": @[@((int)CGRectGetMidX(f)), @((int)CGRectGetMidY(f))] }];
    }
    d[@"buttons"] = bs;
    for (int i = 0; i < 3; i++) {   /* lab 2 t117: platter, title and message frames (the Alert element and its texts) */
        CGRect f = CGRectIsEmpty(sa_cur.frames[i]) ? CGRectZero : sa_on_glass(sa_cur.frames[i]);
        if (!CGRectIsEmpty(f)) d[@[@"platter", @"title_frame", @"message_frame"][i]] = @[@(f.origin.x), @(f.origin.y), @(f.size.width), @(f.size.height)];
    }
    if (sa_cur.icon) d[@"header_image"] = sa_cur.icon;
    NSMutableDictionary *req = [NSMutableDictionary dictionary];   /* the request's scalar keys, for agents and diagnosis */
    for (NSString *k in sa_cur.request)
        if ([sa_cur.request[k] isKindOfClass:NSString.class] || [sa_cur.request[k] isKindOfClass:NSNumber.class]) req[k] = sa_cur.request[k];
    d[@"request"] = req;
    if (answer >= 0) d[@"answer"] = @(answer);
    NSData *j = [NSJSONSerialization dataWithJSONObject:d options:0 error:nil];
    char tmp[] = "/frames/.frostline-system-alert.tmp";
    int fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
    if (fd < 0) return;
    if (write(fd, j.bytes, j.length) == (ssize_t)j.length) rename(tmp, "/frames/frostline-system-alert.json");
    close(fd);
}

static CGImageRef sa_icon_image(NSString *path);
static id sa_filter(NSString *type, NSDictionary *values) {
    Class fc = NSClassFromString(@"CAFilter");
    id f = fc ? ((id (*)(id, SEL, id))objc_msgSend)((id)fc, sel_registerName("filterWithType:"), type) : nil;
    for (NSString *k in values) [f setValue:values[k] forKey:k];
    return f;
}
/* The blur's width, points. Apple's platter is the alert material (BlurRadius 3.81), whose blur is no single Gaussian: by the rule in glass/glass_cpu.c
 * (fg_blur_level) it is 8 pt wide in the middle of the platter and 4.4 near its edge, 6.0 over its height (test_glass_blur.py). The Mac's picture of
 * a notification prompt over its own page says the same: of all Gaussians 6 fits best (1.16 of 255 left, 3.9 with the 18 used here until now). */
#define SA_BLUR_PT 6.0
/* The platter's colour, MEASURED on Apple's simulator (iOS 26.5) over six pages in light and five in dark (test_system_alert_face.py has them): its luma
 * is `bias` + `luma` of the (dimmed) page's, its colour `chroma` of the page's. One matrix: as a saturation and a tint over it, a strong colour was cut
 * off at 0 before the tint came, and a light platter over a yellow page had 158 of blue where the Mac has 104; the dark one was one grey over all. */
typedef struct { float bias, luma, chroma; } sa_face;
#define SA_FACE_LIGHT {0.710f, 0.290f, 0.760f}
#define SA_FACE_DARK {0.063f, 0.353f, 0.732f}
/* the platter's bright edge over the same pages: the same rule, lighter and with more of the page's colour. It is one point wide and fades inwards: of the
 * three pixels the outer one is this colour, the next 0.74 of it over the platter's own, the last 0.46 (the same on all four sides, in both looks) */
#define SA_EDGE_LIGHT {0.956f, 0.078f, 1.120f}
#define SA_EDGE_DARK {0.219f, 0.440f, 2.033f}
#define SA_EDGE_DARK_LIFT 0.047f   /* in dark the phone draws the edge 10 to 13 of 255 darker than this rule says, over black, grey, white and yellow alike (MEASURED; the cause is not known) */
static const float sa_edge_fade[3] = {1, 0.74f, 0.46f};
typedef struct { float m[20]; } sa_matrix;   /* CAColorMatrix: rows r g b a, columns r g b a bias */
static sa_matrix sa_face_matrix(BOOL dark, BOOL edge) {
    static const float w[3] = {0.2126f, 0.7152f, 0.0722f};
    static const sa_face faces[4] = {SA_FACE_LIGHT, SA_FACE_DARK, SA_EDGE_LIGHT, SA_EDGE_DARK};
    const sa_face own = faces[dark ? 1 : 0];
    sa_face a = own;
    if (edge) {   /* the edge lies over the platter, so its glass sees the platter's colour and not the page's: the rule over the page, put in terms of that */
        const sa_face e = faces[dark ? 3 : 2];
        a = (sa_face){e.bias - e.luma / own.luma * own.bias, e.luma / own.luma, e.chroma / own.chroma};
        if (dark) a.bias += SA_EDGE_DARK_LIFT;
    }
    sa_matrix f = {{0}};
    for (int i = 0; i < 3; i++) {
        for (int k = 0; k < 3; k++) f.m[i * 5 + k] = (a.luma - a.chroma) * w[k] + (i == k ? a.chroma : 0);
        f.m[i * 5 + 4] = a.bias;
    }
    f.m[18] = 1;
    return f;
}
/* The platter's shadow on the page, MEASURED beside and under it at 1 to 29 pt: black, 6 in 100 (dark: 10), SA_SHADOW_PT soft, 8 pt down. It lies around the
 * platter only: under it, it would darken what the glass takes its colour from. */
#define SA_SHADOW_PT 16
static CALayer *sa_shadow(CGRect plat, CGFloat radius, BOOL dark) {
    CALayer *s = [CALayer layer]; s.frame = CGRectInset(plat, -64, -64);
    CGRect in = CGRectInset(s.bounds, 64, 64);
    CGPathRef shape = CGPathCreateWithRoundedRect(in, radius, radius, NULL);
    s.shadowPath = shape; s.shadowColor = sa_rgba(0, 0, 0, 1); s.shadowOpacity = dark ? 0.10f : 0.06f; s.shadowRadius = SA_SHADOW_PT; s.shadowOffset = CGSizeMake(0, 8);
    CAShapeLayer *around = [CAShapeLayer layer]; around.frame = s.bounds; around.fillRule = kCAFillRuleEvenOdd;
    CGMutablePathRef ring = CGPathCreateMutable(); CGPathAddRect(ring, NULL, s.bounds); CGPathAddPath(ring, NULL, shape);
    around.path = ring; s.mask = around;
    CGPathRelease(ring); CGPathRelease(shape);
    return s;
}
static CALayer *sa_glass_backdrop(BOOL dark, BOOL edge) {
    const char *on = getenv("LINUX_DISPLAY_ALERT_GLASS");
    Class bc = NSClassFromString(@"CABackdropLayer");
    if ((on && !strcmp(on, "0")) || !bc) return nil;
    CALayer *g = [CALayer layer];
    CALayer *b = [bc layer];
    id blur = sa_filter(@"gaussianBlur", @{@"inputRadius": @(SA_BLUR_PT), @"inputNormalizeEdges": @YES}),
       color = nil;
    sa_matrix face = sa_face_matrix(dark, edge);
    color = sa_filter(@"colorMatrix", @{@"inputColorMatrix": [NSValue valueWithBytes:&face objCType:"{CAColorMatrix=ffffffffffffffffffff}"]});
    if (!blur || !color) return nil;
    b.filters = @[blur, color];
    [b setValue:@0.5 forKey:@"scale"];
    b.frame = CGRectMake(0, 0, 1, 1);
    [g addSublayer:b];
    return g;
}
/* what the bright edge keeps of its own glass: three rings, each a third of a point */
static CALayer *sa_edge_mask(CGRect r, CGFloat radius) {
    CALayer *m = [CALayer layer]; m.frame = r;
    for (int i = 0; i < 3; i++) {
        CGFloat a = i / 3.0, b = (i + 1) / 3.0;
        CGMutablePathRef ring = CGPathCreateMutable();
        CGPathAddRoundedRect(ring, NULL, CGRectInset(r, a, a), radius - a, radius - a); CGPathAddRoundedRect(ring, NULL, CGRectInset(r, b, b), radius - b, radius - b);
        CAShapeLayer *s = [CAShapeLayer layer]; s.frame = r; s.contentsScale = fl_screen_is_pad() ? 2 : 3; s.fillRule = kCAFillRuleEvenOdd; s.fillColor = sa_rgba(0, 0, 0, sa_edge_fade[i]);
        s.path = ring; [m addSublayer:s]; CGPathRelease(ring);
    }
    return m;
}

/* Builds the alert in the overlay with iOS 26's SpringBoard alert metrics (lab 2 t117; was a 300 pt platter with centred
 * text, so a flow written on Apple's simulator tapped beside or below the buttons: Overland's "Allow" at 275,563 missed
 * our button at y 475-523, and 7 parity steps sat behind the prompt). MEASURED on Apple's iOS 26.5 simulator captures
 * (iPhone 17 Pro, @3x; Zulip/ntfy notification prompts, Every Door location prompt, Overland Motion prompt, XCUITest rects):
 *   platter 320 pt wide, centred on the screen's safe area (y centre 451 = (62 + 874 - 34) / 2), corner radius ~34;
 *   title 17 pt semibold and message 15 pt regular (secondary label colour), both left-aligned, 30 pt insets (260 pt wide);
 *   title baselines every 22 pt, the first 37.33 pt below the platter top; message baselines every 20 pt, the first
 *   26.33 pt below the last title baseline; buttons 48 pt capsules, 24.33 pt below the last text baseline, 16 pt insets,
 *   8 pt apart: two side by side (140 pt each), three or more stacked (288 pt); 15.33 pt below the last button.
 *   A header image (tccd's privacy prompts send SBUserNotificationHeaderImagePath: the service icon with the privacy
 *   hand badge) is 64 pt at (26, 20) and moves the first title baseline to 126.33 (Overland: Allow at y 538.67-586.67,
 *   XCUITest rect). */
static void sa_draw(void) {
    CALayer *ov = cv_system_overlay_layer();
    CALayer *root = sa_alert_root;
    BOOL dark = sa_dark();
    CGColorRef label = dark ? sa_rgba(1, 1, 1, 1) : sa_rgba(0, 0, 0, 1), heading = dark ? sa_rgba(1, 1, 1, 0.95) : label;
    /* lab 2 t119: the message's secondary label is 85 % opaque on the glass (MEASURED Overland, Apple's darkest message pixel
     * (88,95,92) on the platter, ours (128,128,132) at 60 %) */
    CGColorRef secondary = dark ? sa_rgba(1, 1, 1, 0.6)   /* dark: white (MEASURED over black, grey, white, yellow and purple pages, each to 1 of 255) */
                                : sa_rgba(0, 0, 0, 0.55);   /* light: black, so that it takes the platter's colour (MEASURED over yellow: 115,104,47 on 255,230,104) */
    const CGFloat W = 320, tin = 30, tw = W - 2 * tin, bin = 16, bw = W - 2 * bin, bh = 48, gap = 8, icon = 64;
    NSAttributedString *title = sa_text_aligned(sa_cur.title, 17, YES, heading, kCTTextAlignmentNatural, 0),
                       *msg = sa_text_aligned(sa_cur.message, 15, NO, secondary, kCTTextAlignmentNatural, 0);
    CGFloat tb0, mb0;
    int tl = sa_lines(title, tw, &tb0), ml = sa_lines(msg, tw, &mb0);
    CGImageRef img = sa_cur.icon ? sa_icon_image(sa_cur.icon) : NULL;
    sa_change();
    root.sublayers = nil;
    CALayer *dim = [CALayer layer]; dim.frame = root.bounds; dim.backgroundColor = sa_rgba(0, 0, 0, dark ? 0.48 : 0.2);
    [root addSublayer:dim];
    CALayer *plat = [CALayer layer];
    plat.backgroundColor = dark ? sa_rgba(0.17, 0.17, 0.18, 0.97) : sa_rgba(0.925, 0.925, 0.925, 0.98);
    plat.cornerRadius = 34; plat.masksToBounds = YES;
    /* lab 2 t119: iOS 26's alert platter is glass: what is beneath shows through, blurred (MEASURED Overland: Apple's platter
     * takes the map's blue, (212,237,246) over the map against (229,233,232) over the grey header; ours was a flat 235).
     * The render server's classic backdrop path, which DisplayHost's CPU renderer composites (as glass_shim.m does for
     * UIGlassEffect): a backdrop sampling the screen beneath at half resolution, a gaussianBlur, then one colour
     * matrix (sa_face_matrix). LINUX_DISPLAY_ALERT_GLASS=0 = the opaque platter, as before. */
    CALayer *glass = sa_glass_backdrop(dark, NO), *edge = glass ? sa_glass_backdrop(dark, YES) : nil;
    if (glass) { plat.backgroundColor = NULL; [plat addSublayer:glass]; }
    if (edge) [plat addSublayer:edge];
    CALayer *content = [CALayer layer];
    CGFloat base = sa_cur.icon ? 20 + icon + 42.33 : 37.33;   /* the first text baseline */
    CGRect tf = CGRectZero, mf = CGRectZero;
    if (sa_cur.icon) {
        CALayer *ic = [CALayer layer]; ic.frame = CGRectMake(26, 20, icon, icon);
        if (img) { ic.contents = (__bridge id)img; ic.contentsGravity = kCAGravityResizeAspect; }
        else { ic.backgroundColor = dark ? sa_rgba(1, 1, 1, 0.12) : sa_rgba(0, 0, 0, 0.06); ic.cornerRadius = 14; }
        [content addSublayer:ic];
    }
    CGFloat last = base - 26.33;   /* the last baseline so far (no title: the message takes the title's place) */
    if (tl) {
        tf = sa_add_lines(content, title, tin, tw, base, 22);
        last = base + 22 * (tl - 1);
    }
    if (ml) {
        CGFloat b = last + 26.33;
        mf = sa_add_lines(content, msg, tin, tw, b, 20);
        last = b + 20 * (ml - 1);
    }
    CGFloat y = (tl || ml) ? last + 24.33 : 20;
    BOOL row = sa_cur.nbuttons == 2;
    if (row) {   /* side by side only when both titles fit on one line, as UIKit's alert does */
        for (int i = 0; i < 2; i++) {
            NSAttributedString *bt = sa_button_text(sa_cur.buttons[i].title, label);
            CGFloat fb; if (sa_lines(bt, (bw - gap) / 2 - 16, &fb) > 1) row = NO;
        }
    }
    CGRect local[3];
    for (int i = 0; i < sa_cur.nbuttons; i++) {
        local[i] = row ? CGRectMake(bin + i * ((bw - gap) / 2 + gap), y, (bw - gap) / 2, bh) : CGRectMake(bin, y, bw, bh);
        if (!row) y += bh + gap;
    }
    if (row) y += bh; else if (sa_cur.nbuttons) y -= gap;
    CGFloat H = y + 15.33;
    double safeTop, safeBottom; sa_safe(&safeTop, &safeBottom);
    CGFloat top = (safeTop + sa_size().height - safeBottom) / 2 - H / 2;
    top = round(top * 3) / 3;   /* on Apple's 1/3 pt grid */
    CGRect pf = CGRectMake(sa_on ? round((fl_question_middle(sa_on, sa_turn, sa_half()) - W / 2) * 3) / 3 : floor((sa_size().width - W) / 2), top, W, H);
    plat.frame = pf; content.frame = plat.bounds;
    for (CALayer *l in plat.sublayers) if (l != content) {   /* lab 2 t119: the glass layers */
        l.frame = plat.bounds; for (CALayer *c in l.sublayers) c.frame = l.bounds; }
    edge.mask = sa_edge_mask(plat.bounds, plat.cornerRadius);
    for (int i = 0; i < sa_cur.nbuttons; i++) {
        CALayer *b = [CALayer layer]; b.frame = local[i]; b.cornerRadius = bh / 2;
        b.backgroundColor = dark ? sa_rgba(1, 1, 1, 0.11) : sa_rgba(0, 0, 0, 0.12);
        [content addSublayer:b];
        NSAttributedString *bt = sa_button_text(sa_cur.buttons[i].title, label);
        CGFloat h = sa_height(bt, local[i].size.width - 16);
        [content addSublayer:sa_text_layer(bt, CGRectMake(local[i].origin.x + 8, local[i].origin.y + floor((bh - h) / 2), local[i].size.width - 16, h))];
        sa_cur.buttons[i].frame = CGRectOffset(local[i], pf.origin.x, pf.origin.y);
    }
    sa_cur.frames[0] = pf;
    sa_cur.frames[1] = CGRectIsEmpty(tf) ? CGRectZero : CGRectOffset(tf, pf.origin.x, pf.origin.y);
    sa_cur.frames[2] = CGRectIsEmpty(mf) ? CGRectZero : CGRectOffset(mf, pf.origin.x, pf.origin.y);
    [plat addSublayer:content];
    if (glass) [root addSublayer:sa_shadow(pf, plat.cornerRadius, dark)];
    [root addSublayer:plat];
    ov.hidden = NO;
    sa_changed();
    if (img) CGImageRelease(img);
}

/* lab 2 t120: while an alert is up the frontmost app's scene is deactivated (systemModalAlert, 12), as SpringBoard does
 * (display.c linux_display_scene_deactivation -> host_scene.m). Off: LINUX_DISPLAY_ALERT_DEACTIVATE=0. */
static void sa_scene_deactivation_for(int reason, int on) {
    static int enabled = -1;
    if (enabled < 0) { const char *v = getenv("LINUX_DISPLAY_ALERT_DEACTIVATE"); enabled = !(v && !strcmp(v, "0")); }
    if (!enabled) return;
    int (*fn)(unsigned long long, int, const char *) = (int (*)(unsigned long long, int, const char *))dlsym(RTLD_DEFAULT, "linux_display_scene_deactivation");
    int e = fn ? fn(1ull << reason, on, on ? "system-alert" : "system-alert-gone") : ENOSYS;
    SA_LOG("scene-deactivation on=%d errno=%d\n", on, e);
}
static void sa_scene_deactivation(int on) { sa_scene_deactivation_for(__builtin_ctzll(FL_REASON_QUESTION), on); }
/* The app hears the answer first, and that it is active again when the question has left the glass (system_alert_turn.h). Said at once, it came 3 to 40 ms before
 * the answer. A question that follows meanwhile keeps the app as it is. */
static void sa_app_active_again(void) {
    unsigned serial = sa_serial;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(FL_QUESTION_LEAVES_S * NSEC_PER_SEC)), dispatch_get_global_queue(0, 0), ^{
        pthread_mutex_lock(&sa_lock); if (serial == sa_serial) sa_scene_deactivation(0); pthread_mutex_unlock(&sa_lock); });
}
/* the overlay is composed only while something is in it: a banner, an alert or one of iOS's sheets */
static void sa_overlay_show(void) {
    sa_change();
    sa_overlay.hidden = !atomic_load(&sa_banner_visible) && !atomic_load(&sa_visible) && !sa_sheet_root.sublayers.count;
    sa_changed();
}
static void sa_hide(void) {
    sa_app_active_again();
    sa_change();
    sa_alert_root.sublayers = nil; sa_overlay.hidden = !atomic_load(&sa_banner_visible) && !sa_sheet_root.sublayers.count;
    sa_changed();
}

static void sa_reply_locked(int response) {
    if (!MACH_PORT_VALID(sa_cur.reply)) return;
    mach_msg_base_t m; memset(&m, 0, sizeof m);
    mach_msg_type_name_t disp = sa_cur.reply_type == MACH_MSG_TYPE_PORT_SEND_ONCE ? MACH_MSG_TYPE_MOVE_SEND_ONCE : MACH_MSG_TYPE_MOVE_SEND;
    m.header.msgh_bits = MACH_MSGH_BITS(disp, 0);
    m.header.msgh_size = sizeof m; m.header.msgh_remote_port = sa_cur.reply; m.header.msgh_local_port = MACH_PORT_NULL;
    m.header.msgh_id = response;
    kern_return_t kr = mach_msg(&m.header, MACH_SEND_MSG | MACH_SEND_TIMEOUT, sizeof m, 0, MACH_PORT_NULL, 2000, MACH_PORT_NULL);
    if (kr) { SA_LOG("reply-failed kr=%d\n", kr); mach_port_deallocate(mach_task_self(), sa_cur.reply); }
    sa_cur.reply = MACH_PORT_NULL;
}

static void sa_answer_locked(int response, const char *how) {
    SA_LOG("answer serial=%u token=%d response=%d via=%s\n", sa_cur.serial, sa_cur.token, response, how);
    sa_reply_locked(response);
    atomic_store(&sa_visible, 0);
    sa_write_state("answered", response);
    sa_hide();
    sa_show_next_locked(NO);   /* lab 2 C50 */
}

/* lab 2 t119: whether a (modal) system alert is up now, for input that arrives as single events rather than plans (XCTest's
 * synthesized touches, keys and text through the injector's decoded path). */
__attribute__((visibility("default"))) int cv_system_alert_active(void) { return atomic_load(&sa_visible) != 0; }

/* The touch injector's hook: returns 1 when a system alert is up (the plan is consumed, modal). A plan whose touch
 * starts and ends on the same button answers with it. */
static int sa_banner_consume(double down_x, double down_y, double up_x, double up_y);
__attribute__((visibility("default"))) int cv_system_alert_consume(double down_x, double down_y, double up_x, double up_y) {
    if (!atomic_load(&sa_visible)) return sa_banner_consume(down_x, down_y, up_x, up_y);   /* lab 2 C51 */
    pthread_mutex_lock(&sa_lock);
    int hit = -1;
    for (int i = 0; i < sa_cur.nbuttons; i++)
        if (CGRectContainsPoint(sa_cur.buttons[i].frame, sa_from_glass(down_x, down_y)) &&
            CGRectContainsPoint(sa_cur.buttons[i].frame, sa_from_glass(up_x, up_y))) hit = i;
    SA_LOG("tap down=%.0f,%.0f up=%.0f,%.0f button=%d\n", down_x, down_y, up_x, up_y, hit);
    if (hit >= 0 && atomic_load(&sa_visible)) sa_answer_locked(sa_cur.buttons[hit].response, "tap");
    pthread_mutex_unlock(&sa_lock);
    return 1;
}

static NSString *sa_str(NSDictionary *d, NSString *k) {
    id v = d[k];
    if ([v isKindOfClass:NSString.class]) return v;
    if ([v isKindOfClass:NSArray.class] && [v count] && [[v firstObject] isKindOfClass:NSString.class]) return [v firstObject];
    return nil;
}

static void sa_handle(mach_msg_header_t *h) {
    unsigned flags = (unsigned)h->msgh_id;
    size_t base = sizeof(mach_msg_base_t);
    NSDictionary *d = nil;
    if (h->msgh_size > base) {
        NSData *data = [NSData dataWithBytes:(char *)h + base length:h->msgh_size - base];
        id pl = [NSPropertyListSerialization propertyListWithData:data options:0 format:NULL error:nil];
        if ([pl isKindOfClass:NSDictionary.class]) d = pl;
    }
    pid_t pid = -1;
    mach_msg_audit_trailer_t *tr = (mach_msg_audit_trailer_t *)((char *)h + round_msg(h->msgh_size));
    if (tr->msgh_trailer_size >= sizeof(mach_msg_audit_trailer_t)) pid = (pid_t)tr->msgh_audit.val[5];
    int token = [d[@"Token"] respondsToSelector:@selector(intValue)] ? [d[@"Token"] intValue] : 0;
    mach_port_t reply = h->msgh_remote_port; mach_msg_type_name_t rtype = MACH_MSGH_BITS_REMOTE(h->msgh_bits);
    SA_LOG("request flags=0x%x size=%u pid=%d token=%d reply=%u type=%u keys=%s\n", flags, h->msgh_size, pid, token, reply, rtype,
           [[d.allKeys componentsJoinedByString:@","] UTF8String] ?: "-");
    pthread_mutex_lock(&sa_lock);
    if (!sa_pending) sa_pending = [NSMutableArray array];
    if (flags & SA_CANCEL_FLAG) {
        if (atomic_load(&sa_visible) && token == sa_cur.token) {
            SA_LOG("cancel serial=%u token=%d\n", sa_cur.serial, token);
            sa_reply_locked(3);
            atomic_store(&sa_visible, 0); sa_write_state("cancelled", 3); sa_hide();
            sa_show_next_locked(NO);   /* lab 2 C50 */
        } else {
            for (NSUInteger i = 0; i < sa_pending.count; i++) if ([sa_pending[i][@"token"] intValue] == token) {   /* lab 2 C50 */
                mach_port_t r = (mach_port_t)[sa_pending[i][@"reply"] unsignedIntValue];
                if (MACH_PORT_VALID(r)) mach_port_deallocate(mach_task_self(), r);
                [sa_pending removeObjectAtIndex:i]; SA_LOG("cancel-queued token=%d\n", token); break;
            }
        }
        if (MACH_PORT_VALID(reply)) mach_port_deallocate(mach_task_self(), reply);
        pthread_mutex_unlock(&sa_lock);
        return;
    }
    BOOL update = (flags & SA_UPDATE_FLAG) != 0;
    BOOL stands = atomic_load(&sa_visible) != 0;
    if (fl_question_waits(stands, update && token == sa_cur.token, sa_pending.count, sa_app_starts())) {
        /* lab 2 C50: one alert at a time, as SpringBoard: a further request waits its turn (an update of a queued one
         * replaces that entry's contents and keeps its reply right) */
        NSUInteger i = 0;
        for (; update && i < sa_pending.count; i++) if ([sa_pending[i][@"token"] intValue] == token) break;
        if (update && i < sa_pending.count) {
            NSMutableDictionary *e = [sa_pending[i] mutableCopy]; e[@"d"] = d ?: @{}; sa_pending[i] = e;
            if (MACH_PORT_VALID(reply)) mach_port_deallocate(mach_task_self(), reply);
        } else {
            [sa_pending addObject:@{@"d": d ?: @{}, @"reply": @(reply), @"rtype": @(rtype), @"pid": @(pid), @"token": @(token)}];
        }
        SA_LOG("queue token=%d behind serial=%u pending=%lu\n", token, sa_cur.serial, (unsigned long)sa_pending.count);
        if (stands) sa_write_state("visible", -1); else sa_hold_locked();
        pthread_mutex_unlock(&sa_lock);
        return;
    }
    sa_show_locked(d, reply, rtype, pid, token, update);
    pthread_mutex_unlock(&sa_lock);
}

/* Whether a button's title is tccd's refusal ("Don't Allow"), by tccd's own words in any of the runtime's languages. Read only for a policy's
 * answer to a prompt of an Alternate and an Other button. */
static BOOL sa_refuses(NSString *title) {
    const char *root = getenv("SIMULATOR_ROOT") ?: getenv("IPHONE_SIMULATOR_ROOT");
    NSString *tcc = [(root ? @(root) : @"") stringByAppendingString:@"/System/Library/PrivateFrameworks/TCC.framework"];
    for (NSString *language in [NSFileManager.defaultManager contentsOfDirectoryAtPath:tcc error:nil]) {
        if (![language hasSuffix:@".lproj"]) continue;
        NSDictionary *words = [NSDictionary dictionaryWithContentsOfFile:[NSString stringWithFormat:@"%@/%@/Localizable.strings", tcc, language]];
        for (NSString *key in words)
            if (([key hasPrefix:@"REQUEST_ACCESS_DENY"] || [key hasPrefix:@"REQUEST_ACCESS_DONT_ALLOW"]) && [title isEqual:words[key]]) return YES;
    }
    return NO;
}

/* Button roles: with an Other button, Other is the positive answer and the refusal is Default when present
 * (tccd photos: Default "Don't Allow") else Alternate (tccd camera/contacts); without one, Default/Alternate
 * are OK/Cancel. Policy 10 (allow) = the positive, 11 (deny) = the refusal (cancel when there is none); a raw choice answers as named.
 * TURNED: the two are the other way round, as for the whole calendar (MEASURED iOS 26.5: Alternate "Allow Full Access", Other "Don't Allow"). */
static int sa_policy_answer(int policy, int def, int alt, int oth, int turned) {
    if (policy == 10) return turned ? 1 : oth ? 2 : 0;
    if (policy == 11) return turned ? 2 : oth && def ? 0 : alt ? 1 : 3;
    return policy;
}

static void sa_show_locked(NSDictionary *d, mach_port_t reply, mach_msg_type_name_t rtype, pid_t pid, int token, BOOL update) {
    if (update && token == sa_cur.token && MACH_PORT_VALID(sa_cur.reply)) {
        if (MACH_PORT_VALID(reply)) mach_port_deallocate(mach_task_self(), reply);   /* the update keeps the original reply right */
    } else { sa_cur.reply = reply; sa_cur.reply_type = rtype; }
    sa_cur.token = token; sa_cur.pid = pid; sa_cur.serial = ++sa_serial; sa_cur.request = d;
    sa_cur.title = sa_str(d, @"AlertHeader") ?: @""; sa_cur.message = sa_str(d, @"AlertMessage") ?: @"";
    /* lab 2 t117: tccd's privacy prompts carry the header image (service icon + privacy hand badge, a file it writes) */
    sa_cur.icon = sa_str(d, @"SBUserNotificationHeaderImagePath") ?: sa_str(d, @"SBUserNotificationIconImagePath");
    NSString *def = sa_str(d, @"DefaultButtonTitle"), *alt = sa_str(d, @"AlternateButtonTitle"), *oth = sa_str(d, @"OtherButtonTitle");
    /* SpringBoard: a missing DefaultButtonTitle shows no default button when other buttons exist (MEASURED: tccd's camera
     * and contacts requests carry Alternate "Don't Allow" + Other "Allow"/"Continue" only), else CF's "OK".
     * Two buttons side by side (alternate left); three stacked as iOS's photo-library prompt (alternate "Limit Access…",
     * other "Allow Full Access", default "Don't Allow"). SBUserNotificationDefaultButtonTag (32 in every tccd request,
     * MEASURED) is read as "the Other button is preferred" (I) and only sets the bold title. */
    if (!def && !alt && !oth) def = @"OK";
    int tag = [d[@"SBUserNotificationDefaultButtonTag"] respondsToSelector:@selector(intValue)] ? [d[@"SBUserNotificationDefaultButtonTag"] intValue] : 0;
    preferred = tag == 32 && oth ? 2 : 0;
    sa_cur.nbuttons = 0;
    if (alt) sa_cur.buttons[sa_cur.nbuttons++] = (sa_button){CGRectZero, alt, 1};
    if (def && oth && alt) {
        sa_cur.buttons[sa_cur.nbuttons++] = (sa_button){CGRectZero, oth, 2};
        sa_cur.buttons[sa_cur.nbuttons++] = (sa_button){CGRectZero, def, 0};
    } else {
        if (def) sa_cur.buttons[sa_cur.nbuttons++] = (sa_button){CGRectZero, def, 0};
        if (oth) sa_cur.buttons[sa_cur.nbuttons++] = (sa_button){CGRectZero, oth, 2};
    }
    atomic_store(&sa_visible, 1);
    sa_draw();
    sa_scene_deactivation(1);   /* lab 2 t120 */
    SA_LOG("show serial=%u pid=%d title=\"%s\" message=\"%s\" buttons=%d default=\"%s\" alternate=\"%s\" other=\"%s\" preferred=%d header_image=%s\n", sa_cur.serial, pid,
           sa_cur.title.UTF8String, [[sa_cur.message stringByReplacingOccurrencesOfString:@"\n" withString:@" "] UTF8String],
           sa_cur.nbuttons, def.UTF8String ?: "", alt.UTF8String ?: "", oth.UTF8String ?: "", preferred, sa_cur.icon.UTF8String ?: "-");
    sa_write_state("visible", -1);
    if (sa_policy >= 0) {
        BOOL turned = sa_policy >= 10 && !def && alt && oth && sa_refuses(oth) && !sa_refuses(alt);
        sa_answer_locked(sa_policy_answer(sa_policy, def != nil, alt != nil, oth != nil, turned), "policy");
    }
}

static void *sa_loop(void *unused) {
    (void)unused;
    size_t cap = 1 << 20;
    mach_msg_header_t *h = malloc(cap);
    for (;;) {
        @autoreleasepool {
            memset(h, 0, sizeof *h);
            kern_return_t kr = mach_msg(h, MACH_RCV_MSG | MACH_RCV_TRAILER_TYPE(MACH_MSG_TRAILER_FORMAT_0) |
                                        MACH_RCV_TRAILER_ELEMENTS(MACH_RCV_TRAILER_AUDIT), 0, (mach_msg_size_t)cap, sa_port,
                                        MACH_MSG_TIMEOUT_NONE, MACH_PORT_NULL);
            if (kr) { SA_LOG("receive-failed kr=%d\n", kr); usleep(100000); continue; }
            if (h->msgh_bits & MACH_MSGH_BITS_COMPLEX) { SA_LOG("complex-request-ignored id=%d\n", h->msgh_id); mach_msg_destroy(h); continue; }
            sa_handle(h);
        }
    }
    return NULL;
}

/* Allocates the service port, starts its receiver and returns a send right for the bootstrap registry. */
int cv_system_alert_start(mach_port_t *send) {
    const char *p = getenv("LINUX_DISPLAY_SYSTEM_ALERT_POLICY");
    sa_policy = !p || !*p || !strcmp(p, "interactive") ? -1 : !strcmp(p, "default") ? 0 : !strcmp(p, "alternate") ? 1 :
                !strcmp(p, "other") ? 2 : !strcmp(p, "allow") ? 10 : !strcmp(p, "deny") ? 11 : -1;
    if (mach_port_allocate(mach_task_self(), MACH_PORT_RIGHT_RECEIVE, &sa_port)) return EIO;
    if (mach_port_insert_right(mach_task_self(), sa_port, sa_port, MACH_MSG_TYPE_MAKE_SEND)) return EIO;
    cv_system_overlay_layer();
    pthread_t t;
    if (pthread_create(&t, NULL, sa_loop, NULL)) return EAGAIN;
    pthread_detach(t);
    *send = sa_port;
    SA_LOG("listening port=%u service=com.apple.SBUserNotification policy=%s\n", sa_port, p && *p ? p : "interactive");
    return 0;
}

/* ---- lab 2 C51: notification banners (SpringBoard's banner destination) ----
 * A delivered user notification that should be presented is drawn as a banner at the top of the screen, above every app
 * window and below a system alert: app icon (the bundle's own icon file when it ships one, else a tile with the app name's
 * initial), app name and "now", the notification title (bold), subtitle and body (two lines), on a rounded platter. It is
 * not modal: a touch outside it reaches the app; a tap on it calls the tap handler (the notification host sends the app its
 * default-action response, as SpringBoard opens the app with UINotificationResponseAction) and dismisses it. It dismisses
 * itself after `seconds`. State: /frames/frostline-notification-banner.json; stderr "frostline-system-alert banner-*". */
static CGImageRef sa_icon_image(NSString *path) {
    if (!path.length) return NULL;
    NSData *d = [NSData dataWithContentsOfFile:path];
    /* lab 2 t119: the path is in the sender's own view (tccd writes the service icon to its temporary directory,
     * /Users/runner/tmp/com.apple.tccd/kTCCService<name>@1x.png, which is the app's data home on Frostline), not
     * DisplayHost's: read it through the sender's root on the Linux host. Before, the platter showed a grey square. */
    if (!d && sa_cur.pid > 0) d = [NSData dataWithContentsOfFile:[NSString stringWithFormat:@"/Volumes/SystemRoot/proc/%d/root%@", sa_cur.pid, path]];
    SA_LOG("icon path-readable=%d bytes=%lu\n", d != nil, (unsigned long)d.length);
    if (!d) return NULL;
    CGDataProviderRef dp = CGDataProviderCreateWithCFData((__bridge CFDataRef)d);
    CGImageRef img = dp ? CGImageCreateWithPNGDataProvider(dp, NULL, true, kCGRenderingIntentDefault) : NULL;
    if (dp) CGDataProviderRelease(dp);
    return img;
}

/* With two screens a banner has one width and one place on both, however the phone is folded: the top left corner, 24 pt from each edge
 * (MEASURED on Apple's, 27.2: 23.3 to 376.3 across, 23.3 down). */
#define SA_BANNER_TWO 352
#define SA_BANNER_TWO_EDGE 24
static CGRect sa_banner_place(CGFloat height) {
    double top, bottom; sa_safe(&top, &bottom);
    return CGRectMake(SA_BANNER_TWO_EDGE, top + SA_BANNER_TWO_EDGE, SA_BANNER_TWO, height);
}
static void sa_banner_state(const char *state, NSDictionary *info) {
    CGRect f = sa_on_glass(sa_banner_frame);
    NSMutableDictionary *d = [@{ @"state": @(state), @"serial": @(sa_banner_serial),
        @"frame": @[@(f.origin.x), @(f.origin.y), @(f.size.width), @(f.size.height)],
        @"center": @[@((int)CGRectGetMidX(f)), @((int)CGRectGetMidY(f))] } mutableCopy];
    for (NSString *k in info) if ([info[k] isKindOfClass:NSString.class]) d[k] = info[k];
    NSData *j = [NSJSONSerialization dataWithJSONObject:d options:0 error:nil];
    char tmp[] = "/frames/.frostline-notification-banner.tmp";
    int fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
    if (fd < 0) return;
    if (write(fd, j.bytes, j.length) == (ssize_t)j.length) rename(tmp, "/frames/frostline-notification-banner.json");
    close(fd);
}

static void sa_banner_hide(unsigned serial, const char *why) {
    pthread_mutex_lock(&sa_lock);
    if (serial && serial != sa_banner_serial) { pthread_mutex_unlock(&sa_lock); return; }
    if (!atomic_exchange(&sa_banner_visible, 0)) { pthread_mutex_unlock(&sa_lock); return; }
    sa_banner_tap = nil;
    sa_change();
    sa_banner_root.sublayers = nil; sa_overlay.hidden = !atomic_load(&sa_visible) && !sa_sheet_root.sublayers.count;
    sa_changed();
    SA_LOG("banner-hide serial=%u why=%s\n", sa_banner_serial, why);
    sa_banner_state(why, nil);
    pthread_mutex_unlock(&sa_lock);
}

__attribute__((visibility("default"))) void cv_system_banner_show(NSDictionary *info, double seconds, void (^tap)(void)) {
    CALayer *ov = cv_system_overlay_layer();
    BOOL dark = sa_dark();
    CGColorRef label = dark ? sa_rgba(1, 1, 1, 1) : sa_rgba(0, 0, 0, 1);
    CGColorRef secondary = dark ? sa_rgba(0.92, 0.92, 0.96, 0.6) : sa_rgba(0.24, 0.24, 0.26, 0.6);
    NSString *app = info[@"app"] ?: @"", *title = info[@"title"] ?: @"", *subtitle = info[@"subtitle"] ?: @"", *body = info[@"body"] ?: @"";
    CGFloat inset = 10, W = sa_on ? SA_BANNER_TWO : FL_SCREEN_PT_W - 2 * inset, pad = 14, icon = 38, tx = pad + icon + 10, tw = W - tx - pad;
    pthread_mutex_lock(&sa_lock);
    unsigned serial = ++sa_banner_serial;
    sa_banner_tap = [tap copy]; sa_banner_info = [info copy];
    sa_change();
    sa_banner_root.sublayers = nil;
    CALayer *plat = [CALayer layer];
    plat.backgroundColor = dark ? sa_rgba(0.14, 0.14, 0.15, 0.985) : sa_rgba(0.97, 0.97, 0.98, 0.985);
    plat.cornerRadius = 24; plat.masksToBounds = YES;
    CGFloat y = 12;
    NSAttributedString *head = sa_text(app, 13, NO, secondary), *t = sa_text(title, 15, YES, label);
    NSAttributedString *sub = sa_text(subtitle, 15, YES, label), *b = sa_text(body, 15, NO, label);
    CGFloat hh = sa_height(head, tw - 40), th = title.length ? sa_height(t, tw) : 0, sh = subtitle.length ? sa_height(sub, tw) : 0;
    CGFloat bh = MIN(sa_height(b, tw), 40);   /* two lines, as a banner shows */
    CATextLayer *hl = sa_text_layer(head, CGRectMake(tx, y, tw - 40, hh)); hl.alignmentMode = kCAAlignmentLeft; [plat addSublayer:hl];
    CATextLayer *now = sa_text_layer(sa_text(@"now", 13, NO, secondary), CGRectMake(W - pad - 40, y, 40, hh)); now.alignmentMode = kCAAlignmentRight; [plat addSublayer:now];
    y += hh + 2;
    if (th) { CATextLayer *l = sa_text_layer(t, CGRectMake(tx, y, tw, th)); l.alignmentMode = kCAAlignmentLeft; [plat addSublayer:l]; y += th; }
    if (sh) { CATextLayer *l = sa_text_layer(sub, CGRectMake(tx, y, tw, sh)); l.alignmentMode = kCAAlignmentLeft; [plat addSublayer:l]; y += sh; }
    if (bh) { CATextLayer *l = sa_text_layer(b, CGRectMake(tx, y, tw, bh)); l.alignmentMode = kCAAlignmentLeft; l.truncationMode = kCATruncationEnd; [plat addSublayer:l]; y += bh; }
    CGFloat H = MAX(y + 12, icon + 2 * 14);
    sa_banner_frame = sa_on ? sa_banner_place(H) : CGRectMake(inset, 54, W, H);   /* below the status bar / Dynamic Island, as iOS 26 places banners */
    plat.frame = sa_banner_frame;
    CALayer *ic = [CALayer layer]; ic.frame = CGRectMake(pad, floor((H - icon) / 2), icon, icon); ic.cornerRadius = 9; ic.masksToBounds = YES;
    CGImageRef img = sa_icon_image(info[@"icon"]);
    if (img) { ic.contents = (__bridge id)img; ic.contentsGravity = kCAGravityResizeAspectFill; CGImageRelease(img); }
    else {
        ic.backgroundColor = sa_rgba(0.45, 0.47, 0.52, 1);
        NSString *initial = app.length ? [[app substringToIndex:1] uppercaseString] : @"?";
        NSAttributedString *ia = sa_text(initial, 20, YES, sa_rgba(1, 1, 1, 1));
        CGFloat ih = sa_height(ia, icon);
        [ic addSublayer:sa_text_layer(ia, CGRectMake(0, floor((icon - ih) / 2), icon, ih))];
    }
    [plat addSublayer:ic];
    [sa_banner_root addSublayer:plat];
    atomic_store(&sa_banner_visible, 1);
    ov.hidden = NO;
    sa_changed();
    SA_LOG("banner-show serial=%u app=\"%s\" title=\"%s\" body=\"%s\" icon=%d\n", serial, app.UTF8String, title.UTF8String,
           [[body stringByReplacingOccurrencesOfString:@"\n" withString:@" "] UTF8String], img != NULL);
    sa_banner_state("visible", info);
    pthread_mutex_unlock(&sa_lock);
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)((seconds > 0 ? seconds : 6) * NSEC_PER_SEC)), dispatch_get_global_queue(0, 0), ^{
        sa_banner_hide(serial, "timeout");
    });
}

static int sa_banner_consume(double down_x, double down_y, double up_x, double up_y) {
    if (!atomic_load(&sa_banner_visible)) return 0;
    pthread_mutex_lock(&sa_lock);
    BOOL hit = CGRectContainsPoint(sa_banner_frame, sa_from_glass(down_x, down_y)) && CGRectContainsPoint(sa_banner_frame, sa_from_glass(up_x, up_y));
    void (^tap)(void) = hit ? sa_banner_tap : nil;
    unsigned serial = sa_banner_serial;
    pthread_mutex_unlock(&sa_lock);
    if (!hit) return 0;   /* not modal: the touch goes to the app */
    SA_LOG("banner-tap serial=%u down=%.0f,%.0f\n", serial, down_x, down_y);
    sa_banner_hide(serial, "tapped");
    if (tap) dispatch_async(dispatch_get_global_queue(0, 0), tap);
    return 1;
}
/* the phone was folded or turned under what is up: the same alert and banner, laid out for the screen as it is now */
static void sa_stand_again(void) {
    pthread_mutex_lock(&sa_lock);
    if (atomic_load(&sa_banner_visible) && sa_banner_root.sublayers.count) {
        sa_banner_frame = sa_banner_place(sa_banner_frame.size.height);
        sa_change(); sa_banner_root.sublayers.firstObject.frame = sa_banner_frame; sa_changed();
        sa_banner_state("visible", sa_banner_info);
    }
    if (atomic_load(&sa_visible)) { sa_draw(); sa_write_state("visible", -1); }
    pthread_mutex_unlock(&sa_lock);
}
