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
#import <CoreText/CoreText.h>
#include <mach/mach.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include <fcntl.h>
#include "screen_geometry.h"

#define SA_LOG(...) fprintf(stderr, "frostline-system-alert " __VA_ARGS__)
#define SA_CANCEL_FLAG (1u << 3)
#define SA_UPDATE_FLAG (1u << 4)

typedef struct { CGRect frame; NSString *title; int response; } sa_button;

static mach_port_t sa_port;
static CALayer *sa_overlay;            /* persistent container, composed last in every root */
static CALayer *sa_alert_root, *sa_banner_root;   /* lab 2 C51: alert and notification banner share the overlay */
static _Atomic int sa_banner_visible;
static CGRect sa_banner_frame;
static unsigned sa_banner_serial;
static void (^sa_banner_tap)(void);
static pthread_mutex_t sa_lock = PTHREAD_MUTEX_INITIALIZER;
static _Atomic int sa_visible;
static struct {
    mach_port_t reply; mach_msg_type_name_t reply_type; int token; pid_t pid;
    NSString *title, *message; sa_button buttons[3]; int nbuttons; unsigned serial; NSDictionary *request;
} sa_cur;
static unsigned sa_serial;
/* lab 2 C50: requests that arrive while an alert is up wait here, in order, as SpringBoard queues alerts (each entry:
 * @{d, reply, rtype, pid, token}). Before C50 a new request replaced the visible one and answered it with cancel, so two
 * daemons prompting together (tccd and locationd) lost all but the last prompt (MEASURED lab 2 t13 p13a). */
static NSMutableArray<NSDictionary *> *sa_pending;
static void sa_show_locked(NSDictionary *d, mach_port_t reply, mach_msg_type_name_t rtype, pid_t pid, int token, BOOL update);
static void sa_show_next_locked(void) {
    if (atomic_load(&sa_visible) || !sa_pending.count) return;
    NSDictionary *e = sa_pending.firstObject; [sa_pending removeObjectAtIndex:0];
    SA_LOG("dequeue token=%d pending=%lu\n", [e[@"token"] intValue], (unsigned long)sa_pending.count);
    sa_show_locked(e[@"d"], (mach_port_t)[e[@"reply"] unsignedIntValue], (mach_msg_type_name_t)[e[@"rtype"] unsignedIntValue],
                   (pid_t)[e[@"pid"] intValue], [e[@"token"] intValue], NO);
}
static int sa_policy = -1;
static int preferred;                  /* response of the bold button */            /* -1 interactive, else the response to answer with */

__attribute__((visibility("default"))) CALayer *cv_system_overlay_layer(void) {
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        [CATransaction begin]; [CATransaction setDisableActions:YES];
        sa_overlay = [CALayer layer];
        sa_overlay.frame = CGRectMake(0, 0, FL_SCREEN_PT_W, FL_SCREEN_PT_H);
        sa_overlay.hidden = YES; sa_overlay.zPosition = 0; sa_overlay.name = @"frostline-system-overlay";
        sa_banner_root = [CALayer layer]; sa_banner_root.frame = sa_overlay.bounds; [sa_overlay addSublayer:sa_banner_root];
        sa_alert_root = [CALayer layer]; sa_alert_root.frame = sa_overlay.bounds; [sa_overlay addSublayer:sa_alert_root];
        [CATransaction commit];
    });
    return sa_overlay;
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

static NSAttributedString *sa_text(NSString *s, CGFloat size, BOOL bold, CGColorRef color) {
    CTFontRef font = CTFontCreateUIFontForLanguage(bold ? kCTFontUIFontEmphasizedSystem : kCTFontUIFontSystem, size, NULL);
    CTTextAlignment align = kCTTextAlignmentCenter;
    CTParagraphStyleSetting set = { kCTParagraphStyleSpecifierAlignment, sizeof(align), &align };
    CTParagraphStyleRef para = CTParagraphStyleCreate(&set, 1);
    NSDictionary *attrs = @{ (__bridge id)kCTFontAttributeName: (__bridge id)font, (__bridge id)kCTForegroundColorAttributeName: (__bridge id)color,
                             (__bridge id)kCTParagraphStyleAttributeName: (__bridge id)para };
    NSAttributedString *a = [[NSAttributedString alloc] initWithString:s ?: @"" attributes:attrs];
    CFRelease(font); CFRelease(para);
    return a;
}

static CGFloat sa_height(NSAttributedString *a, CGFloat width) {
    if (!a.length) return 0;
    CTFramesetterRef fs = CTFramesetterCreateWithAttributedString((__bridge CFAttributedStringRef)a);
    CGSize sz = CTFramesetterSuggestFrameSizeWithConstraints(fs, CFRangeMake(0, 0), NULL, CGSizeMake(width, CGFLOAT_MAX), NULL);
    CFRelease(fs);
    return ceil(sz.height);
}

static CATextLayer *sa_text_layer(NSAttributedString *a, CGRect frame) {
    CATextLayer *t = [CATextLayer layer];
    t.string = a; t.wrapped = YES; t.alignmentMode = kCAAlignmentCenter; t.contentsScale = 1; t.frame = frame;
    return t;
}

static void sa_write_state(const char *state, int answer) {
    NSMutableDictionary *d = [@{ @"state": @(state), @"serial": @(sa_cur.serial), @"token": @(sa_cur.token), @"client_pid": @(sa_cur.pid),
                                 @"title": sa_cur.title ?: @"", @"message": sa_cur.message ?: @"" } mutableCopy];
    NSMutableArray *bs = [NSMutableArray array];
    for (int i = 0; i < sa_cur.nbuttons; i++) {
        CGRect f = sa_cur.buttons[i].frame;
        [bs addObject:@{ @"title": sa_cur.buttons[i].title ?: @"", @"response": @(sa_cur.buttons[i].response),
                         @"frame": @[@(f.origin.x), @(f.origin.y), @(f.size.width), @(f.size.height)],
                         @"center": @[@((int)CGRectGetMidX(f)), @((int)CGRectGetMidY(f))] }];
    }
    d[@"buttons"] = bs;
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

/* Builds the alert in the overlay (iOS 26 system alert proportions: 300 pt platter, 20 pt insets, capsule buttons). */
static void sa_draw(void) {
    CALayer *ov = cv_system_overlay_layer();
    CALayer *root = sa_alert_root;
    BOOL dark = sa_dark();
    CGColorRef label = dark ? sa_rgba(1, 1, 1, 1) : sa_rgba(0, 0, 0, 1);
    CGFloat W = 300, inset = 20, y = 24, bw = W - 2 * inset;
    NSAttributedString *title = sa_text(sa_cur.title, 17, YES, label), *msg = sa_text(sa_cur.message, 15, NO, label);
    CGFloat th = sa_height(title, bw), mh = sa_height(msg, bw);
    [CATransaction begin]; [CATransaction setDisableActions:YES];
    root.sublayers = nil;
    CALayer *dim = [CALayer layer]; dim.frame = ov.bounds; dim.backgroundColor = sa_rgba(0, 0, 0, dark ? 0.48 : 0.2);
    [root addSublayer:dim];
    CALayer *plat = [CALayer layer];
    plat.backgroundColor = dark ? sa_rgba(0.17, 0.17, 0.18, 0.97) : sa_rgba(0.97, 0.97, 0.97, 0.97);
    plat.cornerRadius = 34; plat.masksToBounds = YES;
    CALayer *content = [CALayer layer];
    if (th) { [content addSublayer:sa_text_layer(title, CGRectMake(inset, y, bw, th))]; y += th + 6; }
    if (mh) { [content addSublayer:sa_text_layer(msg, CGRectMake(inset, y, bw, mh))]; y += mh; }
    y += 20;
    CGFloat bh = 48, gap = 8;
    BOOL row = sa_cur.nbuttons == 2;
    CGRect local[3];
    for (int i = 0; i < sa_cur.nbuttons; i++) {
        local[i] = row ? CGRectMake(inset + i * ((bw - gap) / 2 + gap), y, (bw - gap) / 2, bh) : CGRectMake(inset, y, bw, bh);
        if (!row) y += bh + gap;
    }
    if (row || !sa_cur.nbuttons) y += row ? bh : 0; else y -= gap;
    CGFloat H = y + inset;
    CGRect pf = CGRectMake(floor((FL_SCREEN_PT_W - W) / 2), floor((FL_SCREEN_PT_H - H) / 2), W, H);
    plat.frame = pf; content.frame = plat.bounds;
    for (int i = 0; i < sa_cur.nbuttons; i++) {
        CALayer *b = [CALayer layer]; b.frame = local[i]; b.cornerRadius = bh / 2;
        b.backgroundColor = dark ? sa_rgba(1, 1, 1, 0.12) : sa_rgba(0, 0, 0, 0.06);
        [content addSublayer:b];
        NSAttributedString *bt = sa_text(sa_cur.buttons[i].title, 17, sa_cur.buttons[i].response == preferred, label);
        CGFloat h = sa_height(bt, local[i].size.width - 8);
        [content addSublayer:sa_text_layer(bt, CGRectMake(local[i].origin.x + 4, local[i].origin.y + floor((bh - h) / 2), local[i].size.width - 8, h))];
        sa_cur.buttons[i].frame = CGRectOffset(local[i], pf.origin.x, pf.origin.y);
    }
    [plat addSublayer:content];
    [root addSublayer:plat];
    ov.hidden = NO;
    [CATransaction commit];
    [CATransaction flush];
}

static void sa_hide(void) {
    [CATransaction begin]; [CATransaction setDisableActions:YES];
    sa_alert_root.sublayers = nil; sa_overlay.hidden = !atomic_load(&sa_banner_visible);
    [CATransaction commit];
    [CATransaction flush];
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
    sa_show_next_locked();   /* lab 2 C50 */
}

/* The touch injector's hook: returns 1 when a system alert is up (the plan is consumed, modal). A plan whose touch
 * starts and ends on the same button answers with it. */
static int sa_banner_consume(double down_x, double down_y, double up_x, double up_y);
__attribute__((visibility("default"))) int cv_system_alert_consume(double down_x, double down_y, double up_x, double up_y) {
    if (!atomic_load(&sa_visible)) return sa_banner_consume(down_x, down_y, up_x, up_y);   /* lab 2 C51 */
    pthread_mutex_lock(&sa_lock);
    int hit = -1;
    for (int i = 0; i < sa_cur.nbuttons; i++)
        if (CGRectContainsPoint(sa_cur.buttons[i].frame, CGPointMake(down_x, down_y)) &&
            CGRectContainsPoint(sa_cur.buttons[i].frame, CGPointMake(up_x, up_y))) hit = i;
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
            sa_show_next_locked();   /* lab 2 C50 */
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
    if (atomic_load(&sa_visible) && !(update && token == sa_cur.token)) {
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
        sa_write_state("visible", -1);
        pthread_mutex_unlock(&sa_lock);
        return;
    }
    sa_show_locked(d, reply, rtype, pid, token, update);
    pthread_mutex_unlock(&sa_lock);
}

static void sa_show_locked(NSDictionary *d, mach_port_t reply, mach_msg_type_name_t rtype, pid_t pid, int token, BOOL update) {
    if (update && token == sa_cur.token && MACH_PORT_VALID(sa_cur.reply)) {
        if (MACH_PORT_VALID(reply)) mach_port_deallocate(mach_task_self(), reply);   /* the update keeps the original reply right */
    } else { sa_cur.reply = reply; sa_cur.reply_type = rtype; }
    sa_cur.token = token; sa_cur.pid = pid; sa_cur.serial = ++sa_serial; sa_cur.request = d;
    sa_cur.title = sa_str(d, @"AlertHeader") ?: @""; sa_cur.message = sa_str(d, @"AlertMessage") ?: @"";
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
    SA_LOG("show serial=%u pid=%d title=\"%s\" message=\"%s\" buttons=%d default=\"%s\" alternate=\"%s\" other=\"%s\" preferred=%d\n", sa_cur.serial, pid,
           sa_cur.title.UTF8String, [[sa_cur.message stringByReplacingOccurrencesOfString:@"\n" withString:@" "] UTF8String],
           sa_cur.nbuttons, def.UTF8String ?: "", alt.UTF8String ?: "", oth.UTF8String ?: "", preferred);
    sa_write_state("visible", -1);
    if (sa_policy >= 0) {
        /* Button roles: with an Other button, Other is the positive answer and the refusal is Default when present
         * (tccd photos: Default "Don't Allow") else Alternate (tccd camera/contacts); without one, Default/Alternate
         * are OK/Cancel. allow = the positive, deny = the refusal (cancel when there is none). Raw choices answer as named. */
        int r = sa_policy == 10 ? (oth ? 2 : 0) : sa_policy == 11 ? (oth ? (def ? 0 : alt ? 1 : 3) : (alt ? 1 : 3)) : sa_policy;
        sa_answer_locked(r, "policy");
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
    if (!d) return NULL;
    CGDataProviderRef dp = CGDataProviderCreateWithCFData((__bridge CFDataRef)d);
    CGImageRef img = dp ? CGImageCreateWithPNGDataProvider(dp, NULL, true, kCGRenderingIntentDefault) : NULL;
    if (dp) CGDataProviderRelease(dp);
    return img;
}

static void sa_banner_state(const char *state, NSDictionary *info) {
    NSMutableDictionary *d = [@{ @"state": @(state), @"serial": @(sa_banner_serial),
        @"frame": @[@(sa_banner_frame.origin.x), @(sa_banner_frame.origin.y), @(sa_banner_frame.size.width), @(sa_banner_frame.size.height)],
        @"center": @[@((int)CGRectGetMidX(sa_banner_frame)), @((int)CGRectGetMidY(sa_banner_frame))] } mutableCopy];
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
    [CATransaction begin]; [CATransaction setDisableActions:YES];
    sa_banner_root.sublayers = nil; sa_overlay.hidden = !atomic_load(&sa_visible);
    [CATransaction commit]; [CATransaction flush];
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
    CGFloat inset = 10, W = FL_SCREEN_PT_W - 2 * inset, pad = 14, icon = 38, tx = pad + icon + 10, tw = W - tx - pad;
    pthread_mutex_lock(&sa_lock);
    unsigned serial = ++sa_banner_serial;
    sa_banner_tap = [tap copy];
    [CATransaction begin]; [CATransaction setDisableActions:YES];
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
    sa_banner_frame = CGRectMake(inset, 54, W, H);   /* below the status bar / Dynamic Island, as iOS 26 places banners */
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
    [CATransaction commit]; [CATransaction flush];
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
    BOOL hit = CGRectContainsPoint(sa_banner_frame, CGPointMake(down_x, down_y)) && CGRectContainsPoint(sa_banner_frame, CGPointMake(up_x, up_y));
    void (^tap)(void) = hit ? sa_banner_tap : nil;
    unsigned serial = sa_banner_serial;
    pthread_mutex_unlock(&sa_lock);
    if (!hit) return 0;   /* not modal: the touch goes to the app */
    SA_LOG("banner-tap serial=%u down=%.0f,%.0f\n", serial, down_x, down_y);
    sa_banner_hide(serial, "tapped");
    if (tap) dispatch_async(dispatch_get_global_queue(0, 0), tap);
    return 1;
}
