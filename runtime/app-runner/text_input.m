/* Frostline UI canon: agent text input, embedded in LinuxUIObserver.dylib.
 *
 * 1. Text command channel. The driver writes /frames/frostline-text-cmd-<n>.txt
 *    (n = 1, 2, ...; written to a temp name and renamed into place). First line
 *    is the verb, the rest is the argument:
 *      type\n<utf-8 text>      insertText: on the focused text input
 *      backspace\n<count>      deleteBackward <count> times (default 1)
 *      clear\n                 select the whole document, then deleteBackward
 *      return\n                textFieldShouldReturn: + EditingDidEndOnExit
 *      query\n                 report only (read-only, never refocuses)
 *      tree\n[all]             canon4.5: read-only view tree (labels, text, frames) for agents
 *      activate\n<i>           lab 3 0200: -accessibilityActivate on node i of the latest tree read
 *      motion\nstart|stop|status   lab 4 L4-0196: per-frame layer export to /frames/frostline-motion.jsonl
 *      caret\n[end]           hid-typing: the focused input's caret, length and layout (never its text); "end" first sets
 *                              selectedTextRange to the end of a single-line, left-to-right input
 *    A background thread claims the file (rename to .taken), runs the verb on
 *    the main queue and writes /frames/frostline-text-result-<n>.json:
 *    {n, verb, status, responder, before, after, still_first_responder,
 *     queued_ms, run_ms}. The verbs call the real UIKit text-input API; no
 *    UITextField method is replaced.
 *
 * 2. Hardware-keyboard mode on focus (LINUX_UI_OBSERVER_HW_KEYBOARD=1, set by
 *    the runner). Frostline publishes a page-7/usage-6 keyboard service, but
 *    +[UIKeyboard isInHardwareKeyboardMode] stays NO without a real keyboard
 *    attach notification, and UIKit then neither accepts hardware keys nor can
 *    host a software keyboard. Once a UITextField becomes first responder the
 *    class method reports YES. Reporting YES from launch kills startup
 *    (verdict 4, flow18), so it is raised on the first text-field focus only.
 */
#import <UIKit/UIKit.h>
#import <objc/runtime.h>
#import <objc/message.h>
#include <dlfcn.h>
#include <mach-o/dyld.h>
#include <mach-o/loader.h>
#include <mach-o/getsect.h>

#include <errno.h>
#include <limits.h>
#include <math.h>
#include <fcntl.h>
#include <mach/mach_time.h>
#include <poll.h>
#include <pthread.h>
#include <stdarg.h>
#include <sys/stat.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* lab 2 C96 (W4-16): the same channel in a hosted view-service process (FrostlineHostedTree.dylib, this file built with
 * -DFROSTLINE_HOSTED_TREE=1 and inserted by DisplayHost into its vs_ jobs). Sheets a view service draws above the app (iOS's
 * "Save Password?", share sheets, hosted pickers, SafariViewService) are that process's windows, outside the app's tree. The
 * channel's files carry the process's pid (/frames/frostline-hosted-<pid>-text-cmd-<n>.txt / -text-result-<n>.json, and a
 * /frames/frostline-hosted-<pid>.ready marker), so the CLI can ask each hosted process for its tree next to the app's. No
 * hardware-keyboard hook in that form. */
#ifndef FROSTLINE_HOSTED_TREE
#define FROSTLINE_HOSTED_TREE 0
#endif
static char ti_prefix[64] = "frostline-text";
#include <unistd.h>
#include <dispatch/dispatch.h>
#include <notify.h>

static BOOL (*original_become_first_responder)(id, SEL);
static BOOL (*original_hardware_keyboard)(id, SEL);
static volatile int hardware_keyboard_configured;
static volatile int hardware_keyboard_enabled;

/* the host's clock in seconds: --time-scale changes this process's own */
static double fl_real_now(void) {
    long long ts[2] = {0, 0};
    fl_dw_linux(113, 1, (long)ts, 0);   /* clock_gettime(CLOCK_MONOTONIC) */
    return (double)ts[0] + (double)ts[1] / 1e9;
}

static double ms_since(uint64_t start) {
    static mach_timebase_info_data_t timebase;
    if (!timebase.denom) mach_timebase_info(&timebase);
    return (double)(mach_absolute_time() - start) * timebase.numer / timebase.denom / 1e6;
}

/* Why a read is slow (soak 11-25: a timed-out ui-tree read was nearly always still queued on the app's main thread, a median
 * 3.3 s, while the walk itself takes about 0.13 s). Two small records, numbers and fixed words only, never typed text:
 *   /frames/<prefix>-cmd-<n>.started   written the moment the main queue starts command n: {"queued_ms":N}. The host reads it
 *                                      on a timeout: .taken without .started = still queued; .started = walking.
 *   /frames/<prefix>-observer.stderr   one line per tree read (and per read that started late), in a name the supervisor's
 *                                      frame-log follower already keeps in the run record after the session ends. */
static void mark_started(int n, double queued) {
    char tmp[128], path[128], line[64];
    snprintf(tmp, sizeof(tmp), "/frames/.%s-cmd-%d.started.tmp", ti_prefix, n);
    snprintf(path, sizeof(path), "/frames/%s-cmd-%d.started", ti_prefix, n);
    int length = snprintf(line, sizeof(line), "{\"queued_ms\":%.0f}\n", queued);
    if (length <= 0) return;
    if ((size_t)length >= sizeof(line)) length = (int)sizeof(line) - 1;
    int fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
    if (fd < 0) return;
    ssize_t written = write(fd, line, (size_t)length);
    close(fd);
    if (written != length || rename(tmp, path) != 0) unlink(tmp);   /* a reader sees the whole mark or none of it */
}

/* The observer log is capped: past 1 MiB it starts again from empty, so a long session cannot fill the frames folder (the
 * supervisor's follower sees the shorter file and keeps both parts, with its own caps). */
#define TI_OBSERVER_LOG_CAP (1 << 20)

static void observer_log(const char *format, ...) __attribute__((format(printf, 1, 2)));
static void observer_log(const char *format, ...) {
    char path[128], line[256];
    snprintf(path, sizeof(path), "/frames/%s-observer.stderr", ti_prefix);
    va_list arguments;
    va_start(arguments, format);
    int length = vsnprintf(line, sizeof(line), format, arguments);
    va_end(arguments);
    if (length <= 0) return;
    if ((size_t)length >= sizeof(line)) length = (int)sizeof(line) - 1;
    int fd = open(path, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0644);
    if (fd < 0) return;
    struct stat info;
    if (fstat(fd, &info) == 0 && info.st_size >= TI_OBSERVER_LOG_CAP) (void)ftruncate(fd, 0);
    (void)write(fd, line, (size_t)length);
    close(fd);
}

static BOOL is_key_input(UIResponder *responder) {
    return [responder conformsToProtocol:@protocol(UIKeyInput)];
}

/* Fabric's RCTTextInputComponentView can report isFirstResponder for its backed
 * RCTUITextField. Prefer the deepest first-responder view that implements
 * UIKeyInput. */
static UIResponder *first_responder_in(UIView *view, int depth) {
    if (!view || depth > 60) return nil;
    UIResponder *fallback = nil;
    if ([view isFirstResponder]) {
        if (is_key_input(view)) return view;
        fallback = view;
    }
    for (UIView *sub in view.subviews) {
        UIResponder *found = first_responder_in(sub, depth + 1);
        if (found && is_key_input(found)) return found;
        if (found && !fallback) fallback = found;
    }
    return fallback;
}

static UIView *key_input_descendant(UIView *view, int depth) {
    if (!view || depth > 12) return nil;
    for (UIView *sub in view.subviews) {
        if ([sub conformsToProtocol:@protocol(UIKeyInput)] &&
            ([sub isKindOfClass:[UITextField class]] || [sub isKindOfClass:[UITextView class]])) return sub;
        UIView *found = key_input_descendant(sub, depth + 1);
        if (found) return found;
    }
    return nil;
}

static UIResponder *current_first_responder(void) {
    NSMutableArray *windows = [NSMutableArray array];
    for (UIScene *scene in UIApplication.sharedApplication.connectedScenes) {
        if (![scene isKindOfClass:[UIWindowScene class]]) continue;
        for (UIWindow *window in ((UIWindowScene *)scene).windows) {
            if (window.isKeyWindow) [windows insertObject:window atIndex:0];
            else [windows addObject:window];
        }
    }
    UIResponder *fallback = nil;
    for (UIWindow *window in windows) {
        UIResponder *found = first_responder_in(window, 0);
        if (found && is_key_input(found)) return found;
        if (found && !fallback) fallback = found;
    }
    return fallback;
}

static int ti_web_secure = -1;   /* the focused web input of the command being run: 0 proved plain, 1 secure, -1 not asked (main queue only) */

static BOOL ti_is_web_input(id responder) {
    Class content = NSClassFromString(@"WKContentView");
    return responder && content && [responder isKindOfClass:content];
}

/* canon4.26 (security, lab 3 v56): a secure input's text is never read out of the field by the text-command channel; its
 * result and its stderr line carry only the length ("<secure: N chars>"). By the field's trait (UITextField / UITextView /
 * any UITextInputTraits responder with secureTextEntry), never by pattern. */
static BOOL secure_input(id responder) {
    if (!responder) return NO;
    /* a secure input class (FlutterSecureTextInputView, UIKit's secure field editors) is secure whatever its flag says */
    if (strstr(class_getName([responder class]), "Secure")) return YES;
    @try {
        if ([responder respondsToSelector:@selector(isSecureTextEntry)])
            return ((BOOL (*)(id, SEL))objc_msgSend)(responder, @selector(isSecureTextEntry));
    } @catch (NSException *e) { return YES; }
    return NO;
}

/* lab 4 L4-0175: `type` checks what a secure field holds, not only how many bullets it shows. The CLI's check passes a fresh
 * random key with its tree read ("hash=<hex>", never set by ui-tree); each secure input then also reports "vh", the first 64 bits
 * of HMAC-SHA256(key, its text) in hex, beside its bullets. The CLI computes the same over what it typed and compares in its own
 * process; the text itself never leaves the field and neither value is logged. Plain SHA-256 here: no CommonCrypto header in
 * the build. */
static NSString *tree_hash_key;   /* set for one tree command, main thread only */

typedef struct { uint32_t h[8]; uint64_t n; unsigned char b[64]; size_t k; } fl_sha256_t;
static const uint32_t fl_sha_k[64] = {
    0x428a2f98,0x71374491,0xb5c0fbcf,0xe9b5dba5,0x3956c25b,0x59f111f1,0x923f82a4,0xab1c5ed5,0xd807aa98,0x12835b01,0x243185be,0x550c7dc3,
    0x72be5d74,0x80deb1fe,0x9bdc06a7,0xc19bf174,0xe49b69c1,0xefbe4786,0x0fc19dc6,0x240ca1cc,0x2de92c6f,0x4a7484aa,0x5cb0a9dc,0x76f988da,
    0x983e5152,0xa831c66d,0xb00327c8,0xbf597fc7,0xc6e00bf3,0xd5a79147,0x06ca6351,0x14292967,0x27b70a85,0x2e1b2138,0x4d2c6dfc,0x53380d13,
    0x650a7354,0x766a0abb,0x81c2c92e,0x92722c85,0xa2bfe8a1,0xa81a664b,0xc24b8b70,0xc76c51a3,0xd192e819,0xd6990624,0xf40e3585,0x106aa070,
    0x19a4c116,0x1e376c08,0x2748774c,0x34b0bcb5,0x391c0cb3,0x4ed8aa4a,0x5b9cca4f,0x682e6ff3,0x748f82ee,0x78a5636f,0x84c87814,0x8cc70208,
    0x90befffa,0xa4506ceb,0xbef9a3f7,0xc67178f2};
#define FL_ROR(x, n) (((x) >> (n)) | ((x) << (32 - (n))))
static void fl_sha_block(fl_sha256_t *c, const unsigned char *p) {
    uint32_t w[64], a, b, d, e, f, g, h, cc, t1, t2;
    for (int i = 0; i < 16; ++i) w[i] = (uint32_t)p[4 * i] << 24 | (uint32_t)p[4 * i + 1] << 16 | (uint32_t)p[4 * i + 2] << 8 | p[4 * i + 3];
    for (int i = 16; i < 64; ++i) {
        uint32_t s0 = FL_ROR(w[i - 15], 7) ^ FL_ROR(w[i - 15], 18) ^ (w[i - 15] >> 3);
        uint32_t s1 = FL_ROR(w[i - 2], 17) ^ FL_ROR(w[i - 2], 19) ^ (w[i - 2] >> 10);
        w[i] = w[i - 16] + s0 + w[i - 7] + s1;
    }
    a = c->h[0]; b = c->h[1]; cc = c->h[2]; d = c->h[3]; e = c->h[4]; f = c->h[5]; g = c->h[6]; h = c->h[7];
    for (int i = 0; i < 64; ++i) {
        t1 = h + (FL_ROR(e, 6) ^ FL_ROR(e, 11) ^ FL_ROR(e, 25)) + ((e & f) ^ (~e & g)) + fl_sha_k[i] + w[i];
        t2 = (FL_ROR(a, 2) ^ FL_ROR(a, 13) ^ FL_ROR(a, 22)) + ((a & b) ^ (a & cc) ^ (b & cc));
        h = g; g = f; f = e; e = d + t1; d = cc; cc = b; b = a; a = t1 + t2;
    }
    c->h[0] += a; c->h[1] += b; c->h[2] += cc; c->h[3] += d; c->h[4] += e; c->h[5] += f; c->h[6] += g; c->h[7] += h;
}
static void fl_sha_init(fl_sha256_t *c) {
    static const uint32_t iv[8] = {0x6a09e667,0xbb67ae85,0x3c6ef372,0xa54ff53a,0x510e527f,0x9b05688c,0x1f83d9ab,0x5be0cd19};
    memcpy(c->h, iv, sizeof iv); c->n = 0; c->k = 0;
}
static void fl_sha_add(fl_sha256_t *c, const unsigned char *p, size_t len) {
    for (size_t i = 0; i < len; ++i) { c->b[c->k++] = p[i]; c->n += 8; if (c->k == 64) { fl_sha_block(c, c->b); c->k = 0; } }
}
static void fl_sha_end(fl_sha256_t *c, unsigned char out[32]) {
    uint64_t n = c->n; unsigned char one = 0x80, zero = 0, len[8];
    fl_sha_add(c, &one, 1);
    while (c->k != 56) fl_sha_add(c, &zero, 1);
    for (int i = 0; i < 8; ++i) len[i] = (unsigned char)(n >> (56 - 8 * i));
    fl_sha_add(c, len, 8);
    for (int i = 0; i < 8; ++i) { out[4 * i] = c->h[i] >> 24; out[4 * i + 1] = c->h[i] >> 16; out[4 * i + 2] = c->h[i] >> 8; out[4 * i + 3] = c->h[i]; }
}
/* hex of the first 8 bytes of HMAC-SHA256(key, text as UTF-8), or nil without a key */
static NSString *secure_value_hash(NSString *text) {
    NSString *key = tree_hash_key;
    if (!key.length || !text) return nil;
    NSData *kd = [key dataUsingEncoding:NSUTF8StringEncoding], *td = [text dataUsingEncoding:NSUTF8StringEncoding];
    unsigned char k[64] = {0}, pad[64], inner[32], out[32];
    if (kd.length > 64) { fl_sha256_t c; fl_sha_init(&c); fl_sha_add(&c, kd.bytes, kd.length); fl_sha_end(&c, k); }
    else memcpy(k, kd.bytes, kd.length);
    fl_sha256_t c;
    for (int i = 0; i < 64; ++i) pad[i] = k[i] ^ 0x36;
    fl_sha_init(&c); fl_sha_add(&c, pad, 64); fl_sha_add(&c, td.bytes, td.length); fl_sha_end(&c, inner);
    for (int i = 0; i < 64; ++i) pad[i] = k[i] ^ 0x5c;
    fl_sha_init(&c); fl_sha_add(&c, pad, 64); fl_sha_add(&c, inner, 32); fl_sha_end(&c, out);
    memset(k, 0, sizeof k); memset(inner, 0, sizeof inner);
    return [NSString stringWithFormat:@"%02x%02x%02x%02x%02x%02x%02x%02x", out[0], out[1], out[2], out[3], out[4], out[5], out[6], out[7]];
}

/* bullets for a secure value (one per character, at most 32, as the AX runtime masks it), nil when empty */
static NSString *secure_bullets(NSUInteger length) {
    return length ? [@"" stringByPaddingToLength:MIN(length, (NSUInteger)32) withString:@"•" startingAtIndex:0] : nil;
}

static NSString *raw_text_of(UIResponder *responder);

static NSString *text_of(UIResponder *responder) {
    NSString *t = raw_text_of(responder);
    /* DJ friction B19 review (#1629): a focused web input is plain only when the page script proved it (ti_web_secure == 0, the same rule
     * as the tree's masking); not asked, or not proved, is secure. */
    BOOL secure = ti_is_web_input(responder) ? (ti_web_secure != 0 || secure_input(responder)) : secure_input(responder);
    if (t && secure) return [NSString stringWithFormat:@"<secure: %lu chars>", (unsigned long)t.length];
    return t;
}

static NSString *raw_text_of(UIResponder *responder) {
    if (!responder) return nil;
    if ([responder isKindOfClass:[UITextField class]]) return ((UITextField *)responder).text ?: @"";
    if ([responder isKindOfClass:[UITextView class]]) return ((UITextView *)responder).text ?: @"";
    if ([responder conformsToProtocol:@protocol(UITextInput)]) {
        id<UITextInput> input = (id<UITextInput>)responder;
        UITextRange *all = [input textRangeFromPosition:input.beginningOfDocument toPosition:input.endOfDocument];
        return all ? [input textInRange:all] : nil;
    }
    return nil;
}

/* canon4.5 P65: read-only view tree for agents (verb "tree"; argument "all" also keeps unlabeled, hidden and
 * off-screen views). Walks every window of every connected UIWindowScene in window-level order and reports, per
 * kept view: index i, parent p (index of the nearest kept ancestor, -1 = none), depth d, class, frame f (screen
 * points x,y,w,h), visible rect centre c (the frame clipped by every clipsToBounds ancestor and the screen), vis
 * (shown and on screen), and when present label (accessibilityLabel), text (UILabel/UITextField/UITextView/UIButton
 * title), id (accessibilityIdentifier), value (accessibilityValue), button (button trait or UIControl), noint
 * (userInteractionEnabled NO). Default keeps visible views with a label, text, id or button trait. Nothing is
 * modified; it runs on the main queue like the other verbs.
 *
 * Frostline lab 3 0200 (verdict31): the tree also covers content that is not a UIView.
 *  - Windows: the union of every scene's windows, UIApplication.windows and UIKit's own window list
 *    (+[UIWindow allWindowsIncludingInternalWindows:onlyVisibleWindows:]), so a window that is not attached to a
 *    connected scene (app-delegate windows) is walked too. result.windows says where each one came from.
 *  - Accessibility containers: every view (and every element, recursively) is asked for accessibilityElements /
 *    accessibilityElementCount + accessibilityElementAtIndex:. Non-view elements (UIAccessibilityElement, SwiftUI's
 *    accessibility nodes in _UIHostingView, table/collection proxies) become nodes with ax:true, their
 *    accessibilityFrame (screen points), label/value/id/traits, and c = accessibilityActivationPoint when it lies in
 *    the visible frame. Elements that are UIViews are skipped there (the view walk reaches them).
 *  - The real accessibility runtime: the constructor enables application accessibility and automation through
 *    libAccessibility (_AXSApplicationAccessibilitySetEnabled / _AXSSetAutomationEnabled) before UIKit initializes,
 *    as an automation session does on a device, so UIKit loads the runtime's AccessibilityBundles (UIKit, SwiftUI,
 *    WebKit) and SwiftUI builds its accessibility nodes. canon4.12: opt-in, FROSTLINE_AX_RUNTIME=1. result.ax reports it.
 *  - Hosted content: remote views (_UIRemoteView: another process draws them) and web views are kept whenever they
 *    are visible, with hosted = "remote" / "web", so an agent sees the opaque region even without labels. */
static NSMutableDictionary *ax_runtime;   /* constructor-time accessibility runtime state (diagnostic) */
static NSArray *tree_last_objects;        /* node objects of the latest tree read (verb "activate") */
static NSArray *tree_last_nodes;          /* lab 2 t115: that read's nodes, and its accessibility element -> view map (verb "hitnodes") */
static NSMapTable *tree_last_ax_hosts;
static CFAbsoluteTime tree_last_at;       /* when that read ended */
static NSPointerArray *tree_hit_windows;  /* W2-input r1: that read's windows (weak), back to front (level, then discovery order), for the hit pass */
static BOOL tree_hit_request;             /* lab 2 t115: this read runs the hit pass on every node ("tree ... hit") */
static NSArray *tree_last_webviews;       /* L4-0109: the latest tree read's visible WKWebViews (web_read) */
/* canon4.12: the extended tree (UIApplication.windows and UIKit's internal windows, non-view accessibility elements) only
 * with the AX runtime (opt-in, variant axrt). Without it, those elements have no laid-out accessibility frames: MEASURED
 * RN app soak, `tap-label <a search result>` matched such a node and tapped (1,1); 0 of 3 cycles priced, 7 of 7 `back` failed
 * (canon4.11 tree: scene windows, views only). */
static BOOL tree_extended(void) { return ax_runtime && [ax_runtime[@"enabled"] boolValue]; }

#include "ax_saved_switch.h"
#include "ax_drawn_notes.h"
#if !FROSTLINE_HOSTED_TREE
#include "press_answer.h"
#endif
static void ax_runtime_switch_on(void);

/* Off for this app process whatever the device saved, where run.py writes it off (FROSTLINE_AX_START_OFF=1, accessibility_seed): a UI
 * test run has the same lazy mode and needs the switch on from the start. */
static void ax_runtime_saved_off(void) {
    const char *asked = getenv("FROSTLINE_AX_START_OFF");
    if (asked && !strcmp(asked, "1") && [ax_runtime[@"mode"] isEqual:@"lazy"]) ax_runtime[@"saved_on"] = @(fl_ax_saved_off());
}

static void ax_runtime_enable(void) {
    ax_runtime = [NSMutableDictionary dictionary];
    const char *config = getenv("FROSTLINE_AX_RUNTIME");
    /* canon4.12: opt-in (run.py --accessibility-runtime, variant axrt). MEASURED (main lab, Ice Cubes, 2 pairs): ui-ready
     * 20.2/22.3 s with it vs 14.3/13.8 s without (UIKit loads the AccessibilityBundles at launch); ui-tree 105 vs 16 nodes.
     * lab 4 L4-0130: "1" = at launch as before (axrt); "0" = never (noaxlazy); "bundles" = at the first tree read, with UIKit's
     * accessibility initialization (axlazy); unset or "lazy" (the default) = at the first tree read, switch only. The first read's
     * switch is saved in the device's preferences, so later launches loaded the bundles at launch. Since ax-launch-cost run.py
     * writes it off at every boot in the default mode (accessibility_seed), each app process does so again for itself
     * (ax_runtime_saved_off), and the lazy start runs after the first frame (ax_runtime_after_first_frame).
     * lab 4 L4-0132: the default (unset, "lazy", "bundles") is now the lazy form WITH the bundles; "switch" (variant axswitch) is
     * L4-0130's switch-only form. MEASURED, 2 scoreboards (30 apps, N = 4) with the bundles for every app, after L4-0131 (the
     * bounded AX walk and `back` on a named bar button): Kickstarter, MiniBlocks and NetNewsWire pass, which failed in L4-0130's
     * bundles-for-all runs; label coverage 171/200 and 173/201 vs 158/174. */
    if (config && config[0] == '0') { ax_runtime[@"enabled"] = @NO; ax_runtime[@"reason"] = @"off (FROSTLINE_AX_RUNTIME=0, variant noaxlazy)"; return; }
    if (!config || config[0] != '1') {
        BOOL bundles = !(config && !strcmp(config, "switch"));   /* lab 4 L4-0132: bundles unless variant axswitch */
        ax_runtime[@"enabled"] = @NO; ax_runtime[@"mode"] = @"lazy"; ax_runtime[@"lazy_bundles"] = @(bundles);
        ax_runtime[@"reason"] = bundles ? @"lazy with the AccessibilityBundles: at the first tree read (default; axswitch: switch only, axrt: at launch)"
                                        : @"lazy: switched on at the first tree read, no bundles (variant axswitch)";
        return;
    }
    ax_runtime[@"mode"] = @"launch";
    ax_runtime_switch_on();
}

static int (*ax_app_enabled)(void), (*ax_automation_enabled)(void);   /* REV-2231: kept for the readout at each tree read */
static void ax_runtime_switch_on(void) {
    void *library = dlopen("/usr/lib/libAccessibility.dylib", RTLD_NOW | RTLD_GLOBAL);
    if (!library) { ax_runtime[@"enabled"] = @NO; ax_runtime[@"reason"] = @"no libAccessibility"; return; }
    int (*app_enabled)(void) = (int (*)(void))dlsym(library, "_AXSApplicationAccessibilityEnabled");
    int (*automation_enabled)(void) = (int (*)(void))dlsym(library, "_AXSAutomationEnabled");
    void (*set_app)(int) = (void (*)(int))dlsym(library, "_AXSApplicationAccessibilitySetEnabled");
    void (*set_automation)(int) = (void (*)(int))dlsym(library, "_AXSSetAutomationEnabled");
    ax_app_enabled = app_enabled; ax_automation_enabled = automation_enabled;
    if (app_enabled) ax_runtime[@"app_before"] = @(app_enabled());
    if (automation_enabled) ax_runtime[@"automation_before"] = @(automation_enabled());
    fl_ax_saved_back();
    if (set_app) set_app(1);
    if (set_automation) set_automation(1);
    if (app_enabled) ax_runtime[@"app_after"] = @(app_enabled());
    if (automation_enabled) ax_runtime[@"automation_after"] = @(automation_enabled());
    ax_runtime[@"enabled"] = @(set_app != NULL || set_automation != NULL);
    fprintf(stderr, "frostline-ax runtime enable app=%s automation=%s before=%s saved_on=%s\n",   /* before: what UIKit read in the launch */
            [[ax_runtime[@"app_after"] description] UTF8String] ?: "?", [[ax_runtime[@"automation_after"] description] UTF8String] ?: "?",
            [[ax_runtime[@"app_before"] description] UTF8String] ?: "?", [[ax_runtime[@"saved_on"] description] UTF8String] ?: "-");
}

static NSDictionary *ax_runtime_report(void) {
    NSMutableDictionary *report = ax_runtime ? [ax_runtime mutableCopy] : [NSMutableDictionary dictionary];
    uint32_t images = _dyld_image_count(), bundles = 0;
    NSMutableArray *names = [NSMutableArray array];
    for (uint32_t k = 0; k < images; ++k) {
        const char *name = _dyld_get_image_name(k);
        if (name && strstr(name, ".axbundle/")) {
            ++bundles;
            const char *base = strrchr(name, '/');
            if (names.count < 24) [names addObject:@(base ? base + 1 : name)];
        }
    }
    report[@"axbundles_loaded"] = @(bundles);
    report[@"axbundles"] = names;
    /* REV-2231: the two switches as libAccessibility reads them at this read (app_after/automation_after are read right after
     * the set, so a later preference refresh that turned them off would not show there). Through the pointers the switch-on
     * kept: no dlopen here, so a read never waits on dyld's lock while the bundles load in the background. */
    if (ax_app_enabled || ax_automation_enabled) {
        int app = ax_app_enabled ? ax_app_enabled() : -1, automation = ax_automation_enabled ? ax_automation_enabled() : -1;
        report[@"app_now"] = @(app);
        report[@"automation_now"] = @(automation);
        static int logged_app = -2, logged_automation = -2;   /* main queue only: logged at the first read and on a change */
        if (app != logged_app || automation != logged_automation) {
            logged_app = app; logged_automation = automation;
            fprintf(stderr, "frostline-ax runtime now app=%d automation=%d axbundles=%u\n", app, automation, bundles);
        }
    }
    return report;
}

/* lab 4 L4-0130: the lazy AX runtime. The first tree read without "noax" switches application accessibility and automation on
 * (the same two libAccessibility calls as the launch-time path) and reads. With FROSTLINE_AX_RUNTIME=bundles (variant axlazy)
 * it first runs UIKit's own accessibility initialization (_UIAccessibilityInitialize, exported by UIKitCore: what UIKit runs at
 * launch when accessibility is already on), which loads the AccessibilityBundles.
 * MEASURED lab 4 turn 33 (test-only probe dylibs, child insert, 14 s after launch; then the scoreboard):
 *  - switch only: no bundle loads; SwiftUI's own elements appear at once with laid-out frames (Linux-built HelloSwiftUI 0 -> 2
 *    labelled incl. its button, Ice Cubes 0 -> 39 elements / 15 labelled). Apps whose labels come from the bundles stay bare
 *    (Element X 0, Swiftfin 1 of 3). No scoreboard flow regressed against the views-only tree.
 *  - + _UIAccessibilityInitialize: 236-444 ms; UIKit's bundle loads synchronously and the tree is complete at once (Element X
 *    0 -> 7 labelled, Swiftfin 1 -> 3 incl. "Connect"); ~60 more bundles load in the background over ~2 s. As the default it
 *    broke 3 flows in 2 of 2 scoreboards (NetNewsWire: the background load overlaps the flow; Kickstarter `back` and MiniBlocks
 *    also fail with the bundles loaded at launch, axrt), hence opt-in per app then. L4-0132 made it the default after L4-0131. */
static BOOL ax_runtime_lazy_tree(NSString *argument) {
    if (!ax_runtime || ![ax_runtime[@"mode"] isEqual:@"lazy"] || ax_runtime[@"lazy_started_s"] ||
        [argument containsString:@"noax"]) return NO;   /* once per process: a failed switch-on stays reported, not retried */
    ax_runtime[@"lazy_started_s"] = @(round(CFAbsoluteTimeGetCurrent() * 1000.0) / 1000.0);
    uint64_t t0 = mach_absolute_time();
    ax_runtime_switch_on();
    if ([ax_runtime[@"lazy_bundles"] boolValue] && [ax_runtime[@"enabled"] boolValue]) {
        void (*initialize)(void) = (void (*)(void))dlsym(RTLD_DEFAULT, "_UIAccessibilityInitialize");
        ax_runtime[@"lazy_uikit_initialize"] = @(initialize != NULL);
        if (initialize) {
            @try { initialize(); } @catch (NSException *exception) { ax_runtime[@"lazy_initialize_exception"] = exception.name ?: @"?"; }
        }
    }
    ax_drawn_notes_install();
    ax_runtime[@"lazy_ms"] = @(round(ms_since(t0) * 10.0) / 10.0);
    ax_runtime[@"lazy_trigger"] = [argument isEqualToString:@"after-first-frame"] ? @"after-first-frame" : @"tree-read";
    fprintf(stderr, "frostline-ax runtime lazy bundles=%d ms=%.1f trigger=%s\n", [ax_runtime[@"lazy_bundles"] boolValue], ms_since(t0),
            [ax_runtime[@"lazy_trigger"] UTF8String]);
    return YES;
}

/* ax-launch-cost: the lazy AX runtime with the bundles starts right after the first frame, its image loads off the main thread.
 * The AX start is UIKit's image loads, then its own setup on the main queue. MEASURED lab 5, 4.38.31, TypeProbe, fresh devices
 * (an image-load trace, prototype only): _UIAccessibilityInitialize took 1.50-1.55 s on the main thread. dyld loaded two roots,
 * AccessibilitySettingsLoader.bundle (93 images) and UIKit.axbundle (342 images), and ran their initializers. The 55 bundles
 * UIKit loads in the background came after. With the switch on at launch (fix-keep-read8, #2184) that time sat inside the
 * launch, before the first frame: first_ui 7.3 s vs 5.8 s. In the first tree read (L4-0130) it made the read slow: one device
 * 2.2 s, eight at once 6.3-10.3 s.
 * After the first frame is committed (ui_observer.m posts FrostlineUIReady), a utility thread opens the two roots. Then the main
 * queue runs the same lazy start, which finds them loaded: 70-87 ms on the main thread instead of 1.5 s. ui-ready (what `up`
 * waits for) is reported after it (FrostlineAXStarted), so nothing after ready meets the loads (ui_observer.m).
 * MEASURED, same lab and arms: first_ui 5.76-5.80 s, first tap 0.51-0.59 s (one device); eight at once 1.17-3.22 s (seeded
 * launch 1.24-2.72, lazy 6.33-10.33), `up` 3-4 s shorter. A tree read that comes first runs the lazy start itself, as before; it
 * waits on dyld for an open in progress. Not in the hosted tree build (no ui-ready there): those stay lazy.
 * An app whose own screen is to be read before ui-ready (ui_observer.m fl_own_screen) asks earlier, with FrostlineAXWanted: the
 * same start, once, whichever comes first.
 * The loads begin when the app's first window is shown: between that and the first frame the app mostly waits for others, and ready then
 * waits only for what is left of them and for the main thread's part, which stays after the first frame. FROSTLINE_AX_EARLY=0: the loads
 * begin after the first frame too; =launch: when the app has launched. */
static void ax_runtime_after_first_frame(void) {
    if (!ax_runtime || ![ax_runtime[@"mode"] isEqual:@"lazy"] || ![ax_runtime[@"lazy_bundles"] boolValue]) return;
    static int stage, loads;   /* main queue only. stage: 0 not asked, 1 asked, 2 started; loads: 0 not begun, 1 on their way, 2 there */
    static void (^load)(void), (^start)(void);
    load = ^{
        if (loads) return;
        loads = 1;
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
            static const char *const roots[] = {"/System/Library/AccessibilityBundles/AccessibilitySettingsLoader.bundle/AccessibilitySettingsLoader",
                                                "/System/Library/AccessibilityBundles/UIKit.axbundle/UIKit"};
            uint64_t t0 = mach_absolute_time();
            int opened = 0;
            for (size_t k = 0; k < sizeof roots / sizeof *roots; k++) opened += dlopen(roots[k], RTLD_LAZY | RTLD_GLOBAL) != NULL;   /* as CFBundle opens them */
            double ms = ms_since(t0);
            fprintf(stderr, "frostline-ax prewarm opened=%d ms=%.1f\n", opened, ms);
            dispatch_async(dispatch_get_main_queue(), ^{
                ax_runtime[@"prewarm_opened"] = @(opened);
                ax_runtime[@"prewarm_ms"] = @(round(ms * 10.0) / 10.0);
                loads = 2;
                start();
            });
        });
    };
    start = ^{
        if (stage != 1 || loads != 2) return;   /* both are needed; the later one comes here */
        ax_runtime_lazy_tree(@"after-first-frame");   /* no-op when a tree read started it first */
        stage = 2;
        [[NSNotificationCenter defaultCenter] postNotificationName:@"FrostlineAXStarted" object:nil];
    };
    void (^begin)(NSNotification *) = ^(NSNotification *note) {
        if (stage < 2 && [note.object isKindOfClass:[NSMutableDictionary class]]) ((NSMutableDictionary *)note.object)[@"wait"] = @YES;   /* ui-ready waits */
        if (stage) return;
        stage = 1;
        load();
        dispatch_async(dispatch_get_main_queue(), ^{ start(); });   /* never inside this note: whoever posts it listens for the end only after it */
    };
    const char *early = getenv("FROSTLINE_AX_EARLY");
    if (!early || early[0] != '0') {
        [[NSNotificationCenter defaultCenter] addObserverForName:early && !strcmp(early, "launch") ? UIApplicationDidFinishLaunchingNotification : UIWindowDidBecomeVisibleNotification
                                                          object:nil queue:nil usingBlock:^(NSNotification *note) { (void)note; load(); }];
    }
    [[NSNotificationCenter defaultCenter] addObserverForName:@"FrostlineUIReady" object:nil queue:nil usingBlock:begin];
    [[NSNotificationCenter defaultCenter] addObserverForName:@"FrostlineAXWanted" object:nil queue:nil usingBlock:begin];
}

/* np1 tab ids: SwiftUI builds its accessibility graph for a hosting view only once an accessibility client asks that view, and
 * only then applies a tab item's accessibility properties (PlatformItem.applyAccessibilityProperties: identifier, label) to its
 * UITab and UITabBarItem. UIKit's accessibility copies a tab bar item's properties onto its button once, when the tab bar moves
 * into a window (UITabBarAccessibility _accessibilityLoadAccessibilityInformation -> AXApplyTabBarItemPropertiesToView). So a
 * TabView that first appears before anything asked its host keeps buttons with no identifier for as long as it lives, and no
 * wait helps: the tree never catches up.
 * MEASURED lab 9, 4.38.38, ParityLab: `up`, 20 s idle, openLink to the tabs route, then a tree read. Tab buttons had no id 7/7,
 * still none 3 s later; the second visit (a new TabView, after a read) had them. SwiftUI applied the ids 1.1 s after the bar
 * entered its window, right after the first read. One tree read or coordinate tap before the route: ids 5/5. AX on from launch
 * (variant axrt): still none 3/3, so it is the ask, not the switch.
 * An automation client asks the app once it is up (XCTest's "Wait for accessibility to load", then every query), so it never
 * meets this after launch. The first screen is another matter, and the Mac goldens show it is a race there too: root TabViews
 * have SwiftUI's tab button ids in ntfy, Logseq and bikeshare, and none in Backyard Birds (Linux: none in all of them).
 * So the observer acts as that client from ui-ready on, and no earlier: at ui-ready and when the accessibility runtime has
 * started it asks every hosting view on screen once (accessibilityElementCount), and from then on every hosting controller's view
 * in its first viewWillAppear:, before that host's first update. The first screen is left as it is (MEASURED: asking before the
 * root's first update gave Backyard Birds ids the Mac does not have). 1.5-21 ms an ask. Nothing is copied or reloaded; SwiftUI
 * applies its own properties. Hosting controllers call super's viewWillAppear: (MEASURED: the root UIHostingController and
 * SwiftUI's TabHostingController). Off: FROSTLINE_AX_WAKE_HOSTS=0, and with the accessibility runtime off (FROSTLINE_AX_RUNTIME=0,
 * variant noaxlazy). */
static void (*ax_host_view_will_appear_original)(id, SEL, BOOL);
static NSHashTable *ax_host_asked;   /* main queue only: hosting controllers whose view was asked; nil until ui-ready */

static void ax_host_ask_views(UIView *view, int depth) {
    if (depth > 64) return;
    if (strstr(class_getName(object_getClass(view)), "HostingView")) {
        @try { (void)[view accessibilityElementCount]; } @catch (NSException *exception) { (void)exception; }
    }
    for (UIView *sub in view.subviews) ax_host_ask_views(sub, depth + 1);
}

static void ax_host_ask_on_screen(void) {
    for (UIWindow *window in UIApplication.sharedApplication.windows) ax_host_ask_views(window, 0);
}

static void ax_host_view_will_appear(id self, SEL _cmd, BOOL animated) {
    ax_host_view_will_appear_original(self, _cmd, animated);
    if (!ax_host_asked || !strstr(class_getName(object_getClass(self)), "HostingController") || [ax_host_asked containsObject:self]) return;
    [ax_host_asked addObject:self];
    @try { (void)[[(UIViewController *)self viewIfLoaded] accessibilityElementCount]; } @catch (NSException *exception) { (void)exception; }
}

static void ax_host_ask_install(void) {
    const char *off = getenv("FROSTLINE_AX_WAKE_HOSTS"), *runtime = getenv("FROSTLINE_AX_RUNTIME");
    if ((off && off[0] == '0') || (runtime && runtime[0] == '0')) return;
    Method appear = class_getInstanceMethod(UIViewController.class, @selector(viewWillAppear:));
    if (!appear) return;
    ax_host_view_will_appear_original = (void (*)(id, SEL, BOOL))method_setImplementation(appear, (IMP)ax_host_view_will_appear);
    NSNotificationCenter *center = NSNotificationCenter.defaultCenter;
    void (^ask)(NSNotification *) = ^(NSNotification *note) {   /* both are posted on the main queue (ui_observer.m, above) */
        (void)note;
        if (!ax_host_asked) ax_host_asked = [NSHashTable weakObjectsHashTable];
        ax_host_ask_on_screen();
    };
    [center addObserverForName:@"FrostlineUIReady" object:nil queue:nil usingBlock:ask];
    [center addObserverForName:@"FrostlineAXStarted" object:nil queue:nil usingBlock:ask];
}

enum {
    TREE_STRING_LIMIT = 240,
    TREE_LABEL_LIMIT = 4096,
    TREE_LABEL_EXTRA_BUDGET = 128 * 1024,
};

static NSString *tree_prefix(NSString *s, NSUInteger limit) {
    if (![s isKindOfClass:[NSString class]] || !s.length) return nil;
    if (s.length <= limit) return s;
    if (CFStringIsSurrogateHighCharacter([s characterAtIndex:limit - 1]) &&
        CFStringIsSurrogateLowCharacter([s characterAtIndex:limit])) --limit;
    return [s substringToIndex:limit];
}

static NSString *tree_clip(NSString *s) {
    return tree_prefix(s, TREE_STRING_LIMIT);
}

static NSString *tree_text(UIView *v) {
    if ([v isKindOfClass:[UILabel class]]) return ((UILabel *)v).text;
    if ([v isKindOfClass:[UITextField class]]) {
        UITextField *f = (UITextField *)v;
        /* lab 4 L4-0145: a secure field's text is never read into the tree (its value is masked below), only its placeholder */
        if (f.isSecureTextEntry) return f.text.length ? nil : f.placeholder;
        return f.text.length ? f.text : f.placeholder;
    }
    if ([v isKindOfClass:[UITextView class]]) return secure_input(v) ? nil : ((UITextView *)v).text;   /* L4-0175 */
    if ([v isKindOfClass:[UIButton class]]) return [(UIButton *)v titleForState:UIControlStateNormal];
    return nil;
}

/* lab 4 L4-0150: finite after rounding too. MEASURED Pocket Casts Profile (canon4.26, lab 4 t51): `ui-tree --all` killed the app
 * ("Invalid number value (infinite) in JSON write", uncaught on the main queue): an element frame of a finite but huge size
 * (CGFLOAT_MAX) passed isfinite, then x * 10 overflowed to inf. */
static NSNumber *tree_num(CGFloat x) {
    double v = isfinite(x) ? round(x * 10.0) / 10.0 : 0;
    return @(isfinite(v) ? v : 0);
}

static BOOL tree_rect_ok(CGRect r) {
    return isfinite(r.origin.x) && isfinite(r.origin.y) && isfinite(r.size.width) && isfinite(r.size.height);
}

/* "remote" (drawn by another process), "web" (web content) or nil */
static NSString *tree_hosted(UIView *v) {
    static Class remote, web;
    static dispatch_once_t once;
    dispatch_once(&once, ^{ remote = NSClassFromString(@"_UIRemoteView"); web = NSClassFromString(@"WKWebView"); });
    if (remote && [v isKindOfClass:remote]) return @"remote";
    if (web && [v isKindOfClass:web]) return @"web";
    return nil;
}

/* lab 4 L4-0131: a bounded accessibility walk. An element's accessibility queries run the provider's own code on the main
 * queue, and some providers wait on another thread for each answer: SceneKit's -[SCNNodeAccessibility accessibilityFrame]
 * projects through -[SCNViewAccessibility accessibilityProjectSCNVector3Points:], which waits for the scene renderer, and a
 * voxel world has thousands of nodes (MEASURED MiniBlocks with the AccessibilityBundles: main thread parked there, every
 * tree read timed out after 10 s, the app stopped answering). A healthy app on a full machine answers late too, and must keep
 * its labels (MEASURED: with 20 phones on 8 CPUs the root of a healthy screen of a dozen elements was left out for 30 s, and
 * the list had only the clock). So:
 *  - One look has one budget of real time: a third of what its reader still waits (ax_budget; the reader says how long, "wait=MS"),
 *    at most AX_BUDGET_MOST_S: nothing else runs on the main queue meanwhile. There is no other limit. When it is used up the look ends
 *    and says that not everything was read (ax_budget_hit).
 *  - A look starts at the top of the screen, so two looks at a still screen say the same. Only a reader that searches for something that is
 *    there gives itself a number ("on=NUMBER"): when its last look was cut, the next one of that number goes on where that one stopped, lists
 *    only the REST and says so (ax_rest); after the end of the screen it starts at the top again. So every part is reached, however
 *    slow the others are. One reader at a time can go on, the one that began last: a command that follows another one never waits
 *    for the place of the one before (ax_tour_t).
 *  - A part (a container of accessibility elements) is judged by its own answers, never by its children's, and without the time in
 *    which the phone was ready and had no processor (ax_held_in). It is too slow with two answers of AX_SLOW_ANSWER_S, with
 *    AX_SLOW_PART_S for all answers but the slowest, or when two reads in turn had an answer of AX_SLOW_PART_S. L4-0133: one slow answer
 *    alone is not: the first question to a SwiftUI hosting view builds its accessibility once (MEASURED Dime's onboarding sheet:
 *    one element >= 50 ms, then fast; the whole sheet was missing for 30 s).
 *  - A part that is too slow is left out of the next looks: for 1 s, then for twice as long each time and for at least AX_OUT_SHARE
 *    times what it cost, at most AX_OUT_MOST_S. The reply names it (ax_slow) and says when it is asked again (ax_retry_ms). After
 *    a look that spent half its budget on such a part, the next one asks none of that kind, and then the one that waits the longest: so
 *    at least every second look has the rest of the screen. Once a part was well for as long as it was left out, that is forgotten.
 * The view walk is unchanged. A read of `all` nodes is slow by design: it marks nothing for the next default read. */
/* BEGIN ax_slow_pure (plain C: canon/stack/runner/tests/test_ax_slow.py compiles this region and plays looks with it) */
#define AX_SLOW_ANSWER_S 0.05
#define AX_SLOW_PART_S 0.5
#define AX_OUT_FIRST_S 1.0
#define AX_OUT_MOST_S 30.0
#define AX_OUT_SHARE 10.0
#define AX_BUDGET_SHARE 3.0   /* the rest of the reader's wait is for the answer that began just before the end, and for the reply */
#define AX_BUDGET_MOST_S 2.0   /* the core waits 25 s, because the main thread may be long in coming; a person and an animation do not */
#define AX_TOUR_KEPT_S 10.0
#define AX_HELD_MOST 0.8
#define AX_HELD_EVERY_S 0.002
#define AX_DONE (-1)
enum { AX_THREAD, AX_GROUP };                    /* the kernel's two texts: this thread's schedstat, the cpu.pressure of the phone's group */
enum { AX_NOTHING, AX_VIEW, AX_ASK, AX_FULL };   /* what stands at a place of a part's list (AX_FULL: the tree holds no more) */

/* where a look stopped in a part, good for one TOUR over the screen: the NEXT element to ask (INSIDE: it has answered, its children were
 * not all read), or AX_DONE: read whole; its account so far: SLOW answers, and the seconds of all but the slowest; and how much was
 * SHOWN of the container that it was read in (ax_part_t) */
typedef struct { long tour, next, shown; int inside, slow; double took; } ax_place_t;
/* what is remembered of a part: left out SINCE when and for how long (0: it is not); ONCE: its last read had an answer of AX_SLOW_PART_S;
 * COSTLY: that took half a budget */
typedef struct { double since, wait; int once, costly; ax_place_t place; } ax_memory_t;
/* a tour goes over the screen once, in one look or in several of one READER; 0: none is on its way. A reader's number is the time at
 * which it began, so a younger one takes the tour over at once. An older one gets it when the younger did not come back for
 * AX_TOUR_KEPT_S after LAST, the end of its last look: two readers at a time do not take it from each other in turn. TIRED: the last look
 * asked a costly part; TURN: the SINCE of the costly part that is asked next, 0: any */
typedef struct { long number, reader; double last; int tired; double turn; } ax_tour_t;

/* one part in one read: its elements FROM (the first to ask), and what its own questions cost */
typedef struct {
    void *walk;                 /* the caller's: what it needs to ask the part */
    long shown;                 /* the caller's: how much of the screen it can be seen in, 0: it is hidden. Two containers may have the same part */
    long count, from;
    int resumed, inside, kept, slow;   /* KEPT: it stands in the list below, so it must outlive the look */
    double took, largest;       /* without the time the phone was held back; the largest answer in it */
    double slowest;             /* the largest answer, also of those that were only asked again */
    double real, longest;       /* the same in real time */
} ax_part_t;
typedef struct { ax_part_t **at; long count, room; } ax_parts_t;

typedef struct {
    double (*now)(void *look);                                         /* the host's clock: --time-scale changes the app's */
    int (*text)(void *look, int which, char *to, int size);            /* 0: it cannot be read */
    ax_memory_t *(*memory)(void *look, void *walk, int make);          /* what is remembered of the part, as long as it lives; or NULL */
    void (*left_out)(void *look, void *walk);                          /* for the names in the reply */
    long (*list)(void *walk);                                          /* asks for the part's elements: how many */
    int (*kind)(void *walk, long index);
    void (*view)(void *walk, long index);                              /* walks the view, once in a read */
    int (*answer)(void *walk, long index);                             /* asks one element and lists it; 0: it was met before */
    void (*enter)(void *walk, long index);                             /* reads that element as a part */
} ax_ops_t;

typedef struct {
    const ax_ops_t *ops;
    void *look;
    ax_tour_t *tour;
    int all;                    /* a read of `all` nodes */
    long reader;                /* it can go on where this look stops; 0: nobody can */
    int rest;                   /* this look goes on where the reader's last one stopped */
    double start, budget, now;
    double sampled, own, full;  /* the last look at the kernel's counts; -1: not known */
    double held;                /* seconds of this read in which the phone was held back */
    double real;                /* seconds in accessibility questions */
    long news;                  /* answers, and parts that were read whole: a look never ends without one */
    int stopped, resumed;       /* the budget is used up, in a part that went on where an earlier look stopped */
    int costly;                 /* a part that is too slow took half the budget */
    double turn;                /* the SINCE of the costly part that waits the longest */
    long left_out;
    double retry;               /* seconds until all of them are asked again */
    ax_parts_t done;            /* read whole */
} ax_read_t;

/* the number that follows WORD ("wait=") in a command, or 0 */
static long ax_word(const char *argument, const char *word) {
    for (const char *at = argument; at && (at = strstr(at, word)); ++at) {
        long number = at == argument || at[-1] == ' ' ? strtol(at + strlen(word), NULL, 10) : 0;
        if (number > 0) return number;
    }
    return 0;
}

/* the budget of a look whose reader waits WAIT s, QUEUED s of which are over */
static double ax_budget(double wait, double queued) {
    double budget = (wait - queued) / AX_BUDGET_SHARE;
    return budget > AX_BUDGET_MOST_S ? AX_BUDGET_MOST_S : budget > 0 ? budget : 0;
}

/* how long the thread was ready to run and had no processor: the second number of its schedstat; -1: not known */
static double ax_own_wait(const char *text) {
    const char *at = strchr(text, ' ');
    char *end = NULL;
    unsigned long long ns = at ? strtoull(at + 1, &end, 10) : 0;
    return at && end != at + 1 ? (double)ns / 1e9 : -1;
}

/* how long some thread of the phone was ready and none of it ran: `full` of its group's pressure; -1: not known */
static double ax_full_wait(const char *text) {
    const char *line = strstr(text, "full "), *total = line ? strstr(line, "total=") : NULL;
    return total ? (double)strtoull(total + 6, NULL, 10) / 1e6 : -1;
}

/* the file of that pressure for the control group of /proc/self/cgroup, or "" */
static void ax_pressure_file(const char *group, char *to, int size) {
    const char *path = strstr(group, "0::/");
    to[0] = 0;
    if (path) snprintf(to, (size_t)size, "/sys/fs/cgroup%.*s/cpu.pressure", (int)strcspn(path + 3, "\n"), path + 3);
}

/* the part of REAL seconds that is the machine's and not the app's. OWN is exact: the kernel counts it only while the thread is ready, so
 * an answer that waits for something has none. The main thread often waits for another process of the phone, which is held back itself:
 * only the group's count FULL shows that. But an app that is stuck while its other threads use up the phone's share raises it too, so it
 * excuses at most AX_HELD_MOST of what OWN leaves. MEASURED with 16 busy phones on 4 CPUs: 258 answers took 50 ms or more; without OWN
 * 62 still did, without the larger of the two 9, and 9 with this limit. */
static double ax_held_in(double real, double own, double full) {
    if (!(own > 0)) own = 0;
    if (own > real) own = real;
    double more = full > own ? full - own : 0, most = (real - own) * AX_HELD_MOST;
    return own + (more < most ? more : most);
}

/* reads the clock, and the kernel's counts when the last look at them is older than AX_HELD_EVERY_S (a fast element costs nothing). The
 * counts and the clock belong together: when the thread was held back between them, they are read again. */
static void ax_sample(ax_read_t *r) {
    r->now = r->ops->now(r->look);
    if (r->sampled > 0 && r->now - r->sampled < AX_HELD_EVERY_S) return;
    double own = -1, full = -1;
    for (int tries = 0; tries < 3; ++tries) {
        char text[256];
        double before = r->now;
        own = r->ops->text(r->look, AX_THREAD, text, sizeof(text)) ? ax_own_wait(text) : -1;
        full = r->ops->text(r->look, AX_GROUP, text, sizeof(text)) ? ax_full_wait(text) : -1;
        r->now = r->ops->now(r->look);
        if (r->now - before < AX_HELD_EVERY_S / 2) break;
    }
    if (r->sampled > 0)   /* what was before the first look at them is not this read's; a count not known at both ends excuses nothing */
        r->held += ax_held_in(r->now - r->sampled, own >= 0 && r->own >= 0 ? own - r->own : 0, full >= 0 && r->full >= 0 ? full - r->full : 0);
    r->sampled = r->now;
    r->own = own;
    r->full = full;
}

/* the question that began at FROM, when HELD seconds of the read were held back, is over: its cost is the part's own. One that is only
 * asked AGAIN, because an earlier look of the tour ended in this part, is not added to the part's account a second time. */
static void ax_charge(ax_read_t *r, ax_part_t *p, double from, double held, int element, int again) {
    ax_sample(r);
    double real = r->now - from, took = real - (r->held - held);
    if (took < 0) took = 0;
    r->real += real;
    p->real += real;
    if (real > p->longest) p->longest = real;
    if (took > p->slowest) p->slowest = took;
    if (again) return;
    p->took += took;
    if (took > p->largest) p->largest = took;
    if (element && took >= AX_SLOW_ANSWER_S) ++p->slow;
}

static int ax_too_slow(const ax_part_t *p, int once) {
    return p->slow >= 2 || p->took - p->largest >= AX_SLOW_PART_S || (once && p->slowest >= AX_SLOW_PART_S);
}

/* the budget is used up; but a look that could not read anything new would leave the next one where it was */
static int ax_time_is_up(ax_read_t *r) {
    ax_sample(r);
    return r->now - r->start >= r->budget && r->news > 0;
}

static int ax_put(ax_parts_t *parts, ax_part_t *p) {
    if (parts->count == parts->room) {
        long room = parts->room ? parts->room * 2 : 64;
        ax_part_t **at = realloc(parts->at, (size_t)room * sizeof(*at));
        if (!at) return 0;
        parts->at = at;
        parts->room = room;
    }
    parts->at[parts->count++] = p;
    p->kept = 1;
    return 1;
}

static void ax_say_left_out(ax_read_t *r, ax_part_t *p, double retry) {
    ++r->left_out;
    if (retry > r->retry) r->retry = retry;
    r->ops->left_out(r->look, p->walk);
}

/* the part is too slow: it is cut here, and a default read leaves it out of the next ones for a while */
static void ax_leave_out(ax_read_t *r, ax_part_t *p) {
    double wait = 0;
    int costly = p->real * 2 >= r->budget;
    ax_memory_t *m = r->all ? NULL : r->ops->memory(r->look, p->walk, 1);
    if (m) {
        wait = m->wait > 0 ? m->wait * 2 : AX_OUT_FIRST_S;   /* the first time it may be the screen that was just built */
        if ((m->wait > 0 || m->once) && wait < p->real * AX_OUT_SHARE) wait = p->real * AX_OUT_SHARE;
        if (wait > AX_OUT_MOST_S) wait = AX_OUT_MOST_S;
        m->since = r->now;
        m->wait = wait;
        m->costly = costly;
        m->once = p->slowest >= AX_SLOW_PART_S;
    }
    if (costly) r->costly = 1;
    ax_say_left_out(r, p, wait);
}

/* whether a part is not read here: it is left out, or an earlier look of this tour has read it */
static int ax_not_now(ax_read_t *r, ax_part_t *p, const ax_memory_t *m) {
    if (!m) return 0;
    double due = m->since + m->wait;
    if (r->now >= m->since && r->now < due) {   /* SINCE may lie ahead: a phone that was moved to another host has another clock */
        ax_say_left_out(r, p, due - r->now);
        return 1;
    }
    if (m->wait > 0 && m->costly && (r->tour->tired || r->costly || (r->tour->turn > 0 && m->since > r->tour->turn))) {
        if (!(r->turn > 0) || m->since < r->turn) r->turn = m->since;
        ax_say_left_out(r, p, 0);
        return 1;
    }
    const ax_place_t *place = &m->place;
    if (!r->rest || place->tour != r->tour->number || p->shown > place->shown) return 0;
    if (place->next == AX_DONE) return 1;
    p->from = place->next;
    p->inside = place->inside;
    p->slow = place->slow;
    p->took = place->took;
    p->resumed = 1;
    return 0;
}

/* nothing more is asked of this part in this look */
static void ax_done(ax_read_t *r, ax_part_t *p) {
    ++r->news;
    if (r->reader) ax_put(&r->done, p);
}

/* the look ends in this part, before its element NEXT or INSIDE it: its reader's next look goes on there */
static void ax_stop(ax_read_t *r, ax_part_t *p, long next, int inside) {
    int bad = !r->all && p->slowest >= AX_SLOW_PART_S;
    ax_memory_t *m = r->reader || bad ? r->ops->memory(r->look, p->walk, 1) : NULL;
    r->stopped = 1;
    r->resumed = p->resumed;
    if (m && bad && (m->once || m->wait > 0)) {
        ax_leave_out(r, p);
        ax_done(r, p);
        return;
    }
    if (m && bad) m->once = 1;
    if (m && r->reader)
        m->place = (ax_place_t){ .tour = r->tour->number, .next = next, .inside = inside, .slow = p->slow, .shown = p->shown, .took = p->took - p->largest };
}

/* the part was read whole */
static void ax_finish(ax_read_t *r, ax_part_t *p) {
    ax_memory_t *m = r->all ? NULL : r->ops->memory(r->look, p->walk, p->slowest >= AX_SLOW_PART_S);
    if (m) {
        m->once = p->slowest >= AX_SLOW_PART_S;
        if (!m->once) m->costly = 0;
        if (!m->once && m->wait > 0 && r->now - m->since >= 2 * m->wait) m->since = m->wait = 0;
    }
    ax_done(r, p);
}

static void ax_part_read(ax_read_t *r, ax_part_t *p) {
    if (r->stopped) return;
    const ax_ops_t *ops = r->ops;
    const ax_memory_t *m = ops->memory(r->look, p->walk, 0);
    ax_sample(r);
    if (ax_not_now(r, p, m)) return;
    if (ax_time_is_up(r)) { ax_stop(r, p, p->from, p->inside); return; }
    int once = m && m->once;
    double from = r->now, held = r->held;
    p->count = ops->list(p->walk);
    ax_charge(r, p, from, held, 0, p->resumed);
    int out = ax_too_slow(p, once);
    for (long index = 0; index < p->count && !out; ++index) {
        int kind = ops->kind(p->walk, index);
        if (kind == AX_FULL) return;   /* the reply says itself that the tree was cut */
        if (kind == AX_VIEW) {
            ops->view(p->walk, index);
            if (r->stopped) {   /* the views are walked in every look, whichever elements are asked in it */
                if (index <= p->from) ax_stop(r, p, p->from, p->inside);
                else ax_stop(r, p, index, 0);
                r->resumed = 1;
                return;
            }
        }
        if (kind != AX_ASK || index < p->from) continue;
        int back = p->resumed && p->inside && index == p->from;   /* it answered in an earlier look, which ended in its children */
        if (ax_time_is_up(r)) { ax_stop(r, p, index, back); return; }
        if (p->longest * 2 >= r->budget && r->now + p->longest > r->start + r->budget && r->news) {   /* no time for one more like that */
            ax_stop(r, p, index, back);
            return;
        }
        from = r->now;
        held = r->held;
        if (!ops->answer(p->walk, index)) continue;
        ax_charge(r, p, from, held, 1, back);
        if (!back) ++r->news;
        if ((out = ax_too_slow(p, once))) break;
        ops->enter(p->walk, index);
        if (r->stopped) {   /* children that are new objects in each look cannot be gone on with: they are passed over the second time */
            int over = back && !r->resumed;
            ax_stop(r, p, index + over, !over);
            return;
        }
    }
    if (out) {
        ax_leave_out(r, p);
        ax_done(r, p);
        return;
    }
    ax_finish(r, p);
}

/* whether the reader A began after B: tens of microseconds in 31 bits, which come round every six hours */
static int ax_younger(long a, long b) {
    long after = (a - b) & INT_MAX;
    return after && after <= INT_MAX / 2;
}

/* READER: the number that the reader of this look goes on with, or 0. One that finds a younger one on its way starts at the top and cannot
 * go on. */
static void ax_read_begin(ax_read_t *r, const ax_ops_t *ops, void *look, ax_tour_t *tour, int all, double budget, long reader) {
    memset(r, 0, sizeof(*r));
    r->ops = ops;
    r->look = look;
    r->tour = tour;
    r->all = all != 0;
    r->budget = budget;
    r->start = r->now = ops->now(look);
    if (all || !reader) return;
    r->rest = tour->reader == reader;
    if (tour->reader && ax_younger(tour->reader, reader) && r->now >= tour->last && r->now - tour->last < AX_TOUR_KEPT_S) return;
    if (!r->rest) ++tour->number;   /* from 1: 0 stands in a new memory */
    r->reader = reader;
}

static void ax_read_end(ax_read_t *r) {
    for (long k = 0; r->stopped && k < r->done.count; ++k) {
        ax_part_t *p = r->done.at[k];
        ax_memory_t *m = r->ops->memory(r->look, p->walk, 1);
        if (!m || (m->place.tour == r->tour->number && m->place.shown > p->shown)) continue;   /* the look ended in it, where more is shown */
        m->place = (ax_place_t){ .tour = r->tour->number, .next = AX_DONE, .shown = p->shown };
    }
    if (r->reader) {
        r->tour->reader = r->stopped ? r->reader : 0;
        r->tour->last = r->ops->now(r->look);
    }
    r->tour->tired = r->costly;
    r->tour->turn = r->turn;
    free(r->done.at);
    memset(&r->done, 0, sizeof(r->done));
}
/* END ax_slow_pure */

typedef struct {
    BOOL all;
    NSMutableArray *nodes;
    NSMutableArray *objects;   /* objects[i] is node i's view or accessibility element (for verb "activate") */
    NSInteger visited, ax_nodes, ax_containers;
    NSUInteger label_extra_remaining;
    NSInteger ax_banded, ax_band_skipped, ax_band_fallback;   /* perf(ax): containers read in a visible band, elements left unread, bands given up */
    NSMutableArray *scrollers;   /* perf(ax): the visible scroll views a user can scroll: where they are (tap-label --scroll) */
    NSMutableArray *webviews;  /* lab 4 L4-0109: visible WKWebViews met by the walk: {view, node, at, clip} (web_read) */
    ax_read_t ax;                 /* lab 4 L4-0131: what the accessibility part of this read costs, and what it leaves out */
    NSMutableArray *ax_parts;     /* its containers (FrostlineTreePart), as long as the read lasts */
    NSMutableSet *ax_slow_classes;
    NSMutableArray *unnamed_fields;   /* lab 4 L4-0145: node indices of visible text inputs with no name and no placeholder */
    NSMapTable *ax_seen;              /* lab 4 L4-0150: accessibility elements already walked this read (pointer identity) -> NSNull, or the
                                       * container (FrostlineTreePart) that did not show it: another one may */
    NSHashTable<UIView *> *ax_ordered_views;  /* explicit AX children, skipped by the native subview pass */
    NSInteger ax_dups;                /* lab 4 L4-0150: elements met again through another container (not listed again) */
    int ax_hidden;                    /* lab 4 L4-0150: > 0 while walking under a view whose accessibilityElementsHidden is YES */
    NSInteger unhittable;             /* lab 2 t115: visible nodes another view takes the touch from (hit false) */
    __unsafe_unretained UIView *ax_host;   /* lab 2 t115: the view whose accessibility elements are being walked */
    NSMapTable *ax_hosts;             /* lab 2 t115: accessibility element -> that view (for the hit pass) */
    NSInteger ax_twins;               /* lab 4 L4-0150: accessibility-hidden copies dropped (default tree only) */
    NSUInteger node_cap, visit_cap, scan_cap;   /* soak 11-25 (B18): this pass's limits; 0 = the stock limits (the second pass gets more) */
    NSHashTable<UIView *> *entered;   /* soak 11-25: views the walk entered (pointer identity), to find what a cut left unwalked */
    NSUInteger pruned;                /* soak 11-25: views skipped with their subtrees because nothing under them can be shown (default tree) */
} tree_state_t;

/* Keep the old per-node allowance when the extra allowance runs out, so a large
 * label near the start of a tree cannot hide the names of later controls. */
static void tree_set_label(NSMutableDictionary *node, NSString *label, tree_state_t *s) {
    if (!label.length) return;
    NSUInteger limit = MIN(TREE_LABEL_LIMIT, TREE_STRING_LIMIT + s->label_extra_remaining);
    NSString *prefix = tree_prefix(label, limit);
    node[@"label"] = prefix;
    if (label.length > prefix.length) node[@"label_truncated"] = @YES;
    if (prefix.length > TREE_STRING_LIMIT) s->label_extra_remaining -= prefix.length - TREE_STRING_LIMIT;
}

/* what an element is now: a chosen tab or segment, and that it is a switch, whose value "1" means on */
static void tree_set_state(NSMutableDictionary *node, UIAccessibilityTraits traits) {
    if (traits & UIAccessibilityTraitSelected) node[@"selected"] = @YES;
    if (traits & UIAccessibilityTraitToggleButton) node[@"toggle"] = @YES;
}

/* A tree read lists at most TREE_MAX_NODES nodes, visits at most TREE_MAX_VISITS views and scans (visits plus views it skipped)
 * at most TREE_MAX_SCANNED: the stock limits, unchanged, so a screen that fitted before still does. The walk goes from the bottom
 * of the z-order up, so a cut takes the frontmost layer first: a sheet, an alert or the top window. When it was cut, a second
 * pass over the frontmost unwalked layers (tree_walk_front) gets TREE_FRONT_* more. */
#define TREE_MAX_NODES 5000
#define TREE_MAX_VISITS 30000
#define TREE_MAX_SCANNED 100000
#define TREE_FRONT_NODES 1000
#define TREE_FRONT_VISITS 6000
#define TREE_FRONT_SCANNED 10000
#define TREE_FRONT_LAYERS 3
#define TREE_FULL(s) ((s)->nodes.count >= ((s)->node_cap ?: TREE_MAX_NODES) || (NSUInteger)(s)->visited >= ((s)->visit_cap ?: TREE_MAX_VISITS) || \
                      (NSUInteger)((s)->visited + (s)->pruned) >= ((s)->scan_cap ?: TREE_MAX_SCANNED))


/* lab 4 t90 (parity TRIAGE-D1 cause 7): the automation children of a combined element. SwiftUI folds a control's label
 * content into one accessibility element: OutRun's Toggle("I agree to these terms") whose label holds a Link("Terms of
 * Service") is one SwiftUI.AccessibilityNode with accessibilityElements = [] and accessibilityElementCount = 0, so the link
 * was missing from the tree. XCUITest lists it ([switch] "I agree to these terms" > [button] "Terms of Service") because UIKit's
 * public automation API (UIAccessibilityContainer.automationElements) returns the element's parts for test tools: MEASURED
 * (lab 4 t90, canon4.37, objc verb) automationElements = [AccessibilityNode "Terms of Service" (traits Button, frame
 * 48,465 153x21, accessibilityElementsHidden YES), AccessibilityNode "I agree to these terms", UISwitch]. Only for an element that is itself an accessibility
 * element (a container's list is its children already); views in the list are skipped by the walk as before. */
static NSArray *tree_ax_automation(id element) {
    NSArray *parts = nil;
    @try {
        if ([element isKindOfClass:[UIView class]] || ![element respondsToSelector:@selector(automationElements)] ||
            ![element isAccessibilityElement]) return nil;
        parts = [element automationElements];
    } @catch (NSException *exception) {
        (void)exception;
        parts = nil;
    }
    return [parts isKindOfClass:[NSArray class]] && parts.count && parts.count <= 64 ? parts : nil;
}

/* perf(ax): the visible band of a table. MEASURED (a lab, canon4.37.11, a UITableView of 3000 rows, AXListLab): the first
 * tree read (and so the first `look`, `wait-for` and `tap-label` of a session) read the label of every
 * UITableViewCellAccessibilityElement, and each label makes the cell: 318 cells, 967 ms of the app's main thread, 767 ms of it in
 * this walk, before the slow-container rule cut it off; the container then sat out 30 s and the next read after that
 * paid again. A default read lists only what is on screen (the nodes' vis), so the elements of rows far off screen were read to be
 * dropped. A fast read must never drop an element that is on screen, so it is limited to what can be proven:
 *  - only a UITableView whose element list is exactly its rows (UITableViewCellAccessibilityElement, one per row of
 *    numberOfRowsInSection, in index-path order) plus other elements (section headers and footers). The rows to read are the
 *    table's own: indexPathsForRowsInRect: of its bounds plus TREE_AX_BAND_MARGIN, mapped to element indexes by the row's ordinal.
 *    Nothing depends on the elements' frames or their order, so a custom row layout, overlapping frames, a rotated or inverted
 *    table (transform) and any scroll axis are the table's own and cannot drop a visible row. (An earlier version binary-searched
 *    the frames and could drop a displaced or tall element: review of #1193.);
 *  - every element that is not a row (a section header or footer, pinned to the visible region as UIKit does, or anything
 *    unknown) is kept when its frame meets the container's clip plus the margin, or when its frame is unusable; more than
 *    TREE_AX_BAND_EXTRAS of them (a table of many sections) is read whole;
 *  - the mapping is checked against the table for EVERY row read: the chosen element's frame must overlap that row's
 *    -rectForRowAtIndexPath: on screen (ax_band_verify). The ordinal mapping holds only if the provider lists its row proxies in index-path
 *    order, which nothing promises; a subclass that reorders them gives a visible row the frame of another one and the whole list is read
 *    (review of #1193: three probes could pass while a visible row's proxy was elsewhere);
 *  - anything else (the row count differs from the data source's, a non-table scroll view, an exception, an element without a frame)
 *    gives the whole list back, as before (ax_band_fallback).
 * `ui-tree --all` (state.all) reads every element as before, and so does FROSTLINE_TREE_AX_BAND=0. FROSTLINE_TREE_AX_MARGIN sets
 * the margin in points. Result: ax_banded containers, ax_band_skipped elements left unread. */
/* 2, not 128: reading a row's element makes UIKit build that row's cell, and the cell stays in the table. MEASURED (a list of 60
 * rows): the read before a tap built the 50 rows that were not on the screen, 600 layers, and the app carried them through the next
 * tab change. */
#define TREE_AX_BAND_MIN 2
#define TREE_AX_BAND_MARGIN 64.0
#define TREE_AX_BAND_EXTRAS 512

static BOOL tree_ax_band_on(void) {
    static int on = -1;
    if (on < 0) { const char *e = getenv("FROSTLINE_TREE_AX_BAND"); on = !(e && !strcmp(e, "0")); }
    return on;
}

static double tree_ax_band_margin(void) {
    static double margin = -1;
    if (margin < 0) {
        const char *e = getenv("FROSTLINE_TREE_AX_MARGIN");
        margin = e && e[0] ? MAX(0.0, atof(e)) : TREE_AX_BAND_MARGIN;
    }
    return margin;
}

/* BEGIN ax_band_pure: plain C, no UIKit; canon/stack/runner/tests/test_ax_band.py compiles this region and runs it.
 * row_like[k] = 1 when element k is a table row element, 0 for any other element; rows_in[s] = rows of section s; (vs[j], vr[j]) = the
 * visible index paths. Sets keep[k] = 1 for the elements of the visible rows, and elem[j] (when elem is not NULL) = the element index
 * chosen for visible row j. 0 = ok; 1 = the row elements are not the data source's rows (count differs); 2 = an index path outside
 * the data source; 3 = no visible row. *kept = rows kept. */
static int ax_band_rows(const unsigned char *row_like, long n, const long *rows_in, long nsec,
                        const long *vs, const long *vr, long nvis, unsigned char *keep, long *kept, long *elem) {
    long total = 0, rows_seen = 0, j, k, s;
    *kept = 0;
    for (s = 0; s < nsec; ++s) { if (rows_in[s] < 0) return 2; total += rows_in[s]; }
    for (k = 0; k < n; ++k) rows_seen += row_like[k] ? 1 : 0;
    if (rows_seen != total) return 1;
    if (nvis <= 0) return 3;
    long *at = (long *)malloc((size_t)(total > 0 ? total : 1) * sizeof(long));
    long *first = (long *)malloc((size_t)(nsec > 0 ? nsec : 1) * sizeof(long));
    if (!at || !first) { free(at); free(first); return 2; }
    for (k = 0, j = 0; k < n; ++k) if (row_like[k]) at[j++] = k;
    for (s = 0, j = 0; s < nsec; ++s) { first[s] = j; j += rows_in[s]; }
    int rc = 0;
    for (j = 0; j < nvis; ++j) {
        if (vs[j] < 0 || vs[j] >= nsec || vr[j] < 0 || vr[j] >= rows_in[vs[j]]) { rc = 2; break; }
        long e = at[first[vs[j]] + vr[j]];
        if (elem) elem[j] = e;
        if (!keep[e]) { keep[e] = 1; ++*kept; }
    }
    free(at); free(first);
    return rc;
}

/* a frame (x y w h) meets the clip (cx cy cw ch) enlarged by the margin on every side; an unusable frame (not finite, empty) is
 * kept, as a frame that cannot be placed cannot be shown to be off screen */
static int ax_band_extra_kept(double x, double y, double w, double h, double cx, double cy, double cw, double ch, double margin) {
    if (!(w >= 1.0 && h >= 1.0) || !isfinite(x) || !isfinite(y) || !isfinite(w) || !isfinite(h)) return 1;
    return x < cx + cw + margin && x + w > cx - margin && y < cy + ch + margin && y + h > cy - margin;
}

/* the element's frame and the row's frame agree: they overlap by at least half of the smaller one */
static int ax_band_frames_agree(double ax, double ay, double aw, double ah, double bx, double by, double bw, double bh) {
    if (!(aw > 0 && ah > 0 && bw > 0 && bh > 0) || !isfinite(ax) || !isfinite(ay) || !isfinite(bx) || !isfinite(by)) return 0;
    double w = fmin(ax + aw, bx + bw) - fmax(ax, bx), h = fmin(ay + ah, by + bh) - fmax(ay, by);
    if (w <= 0 || h <= 0) return 0;
    return w * h >= 0.5 * fmin(aw * ah, bw * bh);
}
/* The mapping from index path to element is by ordinal, which only holds if the provider lists its row proxies in index-path order.
 * Nothing else says so, so it is verified for EVERY row that is kept: efr[4j..] = the frame (x y w h) of the element chosen for
 * visible row j, rfr[4j..] = the table's own frame of that row, both in screen points. A proxy that is not the row's (a subclass
 * that reorders them) has the frame of another row, so the visible row it displaced is found, not dropped. Returns -1 when every
 * kept row agrees, else the first visible row j that does not (the whole list is then read, as before). */
static long ax_band_verify(const double *efr, const double *rfr, long nvis) {
    for (long j = 0; j < nvis; ++j)
        if (!ax_band_frames_agree(efr[4 * j], efr[4 * j + 1], efr[4 * j + 2], efr[4 * j + 3], rfr[4 * j], rfr[4 * j + 1], rfr[4 * j + 2], rfr[4 * j + 3])) return j;
    return -1;
}
/* END ax_band_pure */

/* why a band was given up, to stderr: the first 10 times (a process reads the same lists again and again) */
static void tree_ax_band_log(id container, NSInteger count, const char *why, NSInteger a, NSInteger b) {
    static int logged;
    if (logged++ < 10)
        fprintf(stderr, "frostline-ax-band fallback %s class=%s count=%ld at=%ld,%ld\n", why, class_getName([container class]), (long)count, (long)a, (long)b);
}

static BOOL tree_ax_rowlike(id element) {
    static Class row;
    static dispatch_once_t once;
    dispatch_once(&once, ^{ row = NSClassFromString(@"UITableViewCellAccessibilityElement"); });
    return row && element && [element isKindOfClass:row];
}

static NSIndexSet *tree_ax_band_read(id container, NSInteger count, CGRect clip) {
    if (![container isKindOfClass:[UITableView class]] || CGRectIsNull(clip) || !tree_rect_ok(clip) || clip.size.width < 1 || clip.size.height < 1) return nil;
    UITableView *table = container;
    double margin = tree_ax_band_margin();
    NSInteger nsec = table.numberOfSections;
    if (nsec <= 0 || nsec > count) { tree_ax_band_log(container, count, "sections", nsec, 0); return nil; }
    /* every buffer is freed in the @finally below: a throwing AX getter in the middle of the walk (caught by tree_ax_band, which then
     * reads the whole list) must not leak them (review of #1193: they were freed on the straight-line path only) */
    long *rows_in = NULL, *vs = NULL, *vr = NULL, *elem = NULL;
    unsigned char *row_like = NULL, *keep = NULL;
    double *efr = NULL, *rfr = NULL;
    NSIndexSet *result = nil;
    const char *why = NULL;
    NSInteger detail = 0;
    @try {
        rows_in = (long *)calloc((size_t)nsec, sizeof(long));
        row_like = (unsigned char *)calloc((size_t)count, 1);
        keep = (unsigned char *)calloc((size_t)count, 1);
        NSMutableArray *extras = [NSMutableArray array];   /* element indexes that are not rows */
        if (!rows_in || !row_like || !keep) why = "memory";
        for (NSInteger sec = 0; !why && sec < nsec; ++sec) rows_in[sec] = (long)[table numberOfRowsInSection:sec];
        for (NSInteger k = 0; !why && k < count; ++k) {
            id element = [container accessibilityElementAtIndex:k];
            if (!element) { why = "nil-element"; detail = k; break; }
            if (tree_ax_rowlike(element)) row_like[k] = 1;
            else if (extras.count >= TREE_AX_BAND_EXTRAS) { why = "extras"; detail = k; break; }
            else [extras addObject:@(k)];
        }
        NSMutableArray<NSIndexPath *> *visible = [NSMutableArray array];
        if (!why) {
            for (NSIndexPath *ip in [table indexPathsForRowsInRect:CGRectInset(table.bounds, -margin, -margin)]) [visible addObject:ip];
            size_t nv = visible.count ? visible.count : 1;
            vs = (long *)calloc(nv, sizeof(long));
            vr = (long *)calloc(nv, sizeof(long));
            elem = (long *)calloc(nv, sizeof(long));
            efr = (double *)calloc(4 * nv, sizeof(double));
            rfr = (double *)calloc(4 * nv, sizeof(double));
            if (!vs || !vr || !elem || !efr || !rfr) why = "memory";
            for (NSUInteger j = 0; !why && j < visible.count; ++j) { vs[j] = visible[j].section; vr[j] = visible[j].row; }
            long kept = 0;
            int rc = why ? 2 : ax_band_rows(row_like, count, rows_in, nsec, vs, vr, (long)visible.count, keep, &kept, elem);
            if (rc) { if (!why) why = rc == 1 ? "row-count" : rc == 3 ? "no-visible-rows" : "index-path"; detail = rc; }
        }
        if (!why) {   /* the mapping is by ordinal: check every row kept against the table's own frame for that row */
            for (NSUInteger j = 0; !why && j < visible.count; ++j) {
                CGRect e = [[container accessibilityElementAtIndex:(NSInteger)elem[j]] accessibilityFrame];
                CGRect r = UIAccessibilityConvertFrameToScreenCoordinates([table rectForRowAtIndexPath:visible[j]], table);
                if (CGRectIsNull(e) || CGRectIsNull(r)) { why = "row-frame"; detail = elem[j]; break; }
                efr[4 * j] = e.origin.x; efr[4 * j + 1] = e.origin.y; efr[4 * j + 2] = e.size.width; efr[4 * j + 3] = e.size.height;
                rfr[4 * j] = r.origin.x; rfr[4 * j + 1] = r.origin.y; rfr[4 * j + 2] = r.size.width; rfr[4 * j + 3] = r.size.height;
            }
            if (!why) {
                long bad = ax_band_verify(efr, rfr, (long)visible.count);
                if (bad >= 0) { why = "row-frame"; detail = elem[bad]; }
            }
        }
        if (!why) {   /* section headers and footers, and anything that is not a row: by frame (a pinned header sits on screen) */
            for (NSNumber *k in extras) {
                CGRect f = [[container accessibilityElementAtIndex:k.integerValue] accessibilityFrame];
                if (ax_band_extra_kept(f.origin.x, f.origin.y, f.size.width, f.size.height, clip.origin.x, clip.origin.y, clip.size.width, clip.size.height, margin))
                    keep[k.integerValue] = 1;
            }
            NSMutableIndexSet *set = [NSMutableIndexSet indexSet];
            for (NSInteger k = 0; k < count; ++k) if (keep[k]) [set addIndex:(NSUInteger)k];
            result = set;
        }
        if (why) tree_ax_band_log(container, count, why, detail, 0);
    } @finally {
        free(rows_in); free(vs); free(vr); free(elem); free(efr); free(rfr); free(row_like); free(keep);
    }
    return result;
}

/* the elements of a long table to read: nil = all of them (not a table that can be proven, or an exception) */
static NSIndexSet *tree_ax_band(id container, NSInteger count, CGRect clip, tree_state_t *s) {
    NSIndexSet *keep = nil;
    @try {
        keep = tree_ax_band_read(container, count, clip);
    } @catch (NSException *exception) {   /* a throwing frame or element: the whole list, read element by element as before */
        tree_ax_band_log(container, count, "exception", 0, 0);
        keep = nil;
    }
    if (!keep) {
        if ([container isKindOfClass:[UITableView class]]) ++s->ax_band_fallback;
        return nil;
    }
    ++s->ax_banded;
    s->ax_band_skipped += count - (NSInteger)keep.count;
    return keep;
}

/* Explicit arrays, indexed AX children, or a combined element's automation parts: the accessibility elements of a view or element that are not views; nil if it is not a container. *automation = YES when
 * they are a combined element's automation parts (lab 4 t90). clip = the container's visible region: a default read of a long
 * scroll container reads only the band of elements around it (above) */
static NSArray *tree_ax_elements(id container, CGRect clip, tree_state_t *s, BOOL *automation, BOOL *declared) {
    *automation = NO;
    *declared = NO;
    NSArray *elements = nil;
    @try {
        if ([container respondsToSelector:@selector(accessibilityElements)]) elements = [container accessibilityElements];
        *declared = [elements isKindOfClass:[NSArray class]] && elements.count > 0;
        if (!*declared) {
            elements = nil;
            NSInteger count = [container accessibilityElementCount];
            if (count > 0 && count != NSNotFound && count <= 4000) {
                NSIndexSet *band = (!s->all && count >= TREE_AX_BAND_MIN && tree_ax_band_on()) ? tree_ax_band(container, count, clip, s) : nil;
                NSMutableArray *list = [NSMutableArray arrayWithCapacity:band ? band.count : (NSUInteger)count];
                if (band) {
                    [band enumerateIndexesUsingBlock:^(NSUInteger k, BOOL *stop) {
                        (void)stop;
                        id element = [container accessibilityElementAtIndex:(NSInteger)k];
                        if (element) [list addObject:element];
                    }];
                } else {
                    for (NSInteger k = 0; k < count; ++k) {
                        id element = [container accessibilityElementAtIndex:k];
                        if (element) [list addObject:element];
                    }
                }
                elements = list;
            }
        }
    } @catch (NSException *exception) {
        (void)exception;
        elements = nil;
        *declared = NO;
    }
    if (elements) return elements;
    elements = tree_ax_automation(container);   /* lab 4 t90 */
    *automation = elements != nil;
    return elements;
}

/* lab 2 t115: "hit", XCUITest's isHittable. MEASURED on Apple's simulator (iOS 26.5, Xcode 27.2, lab 2's ModalProbe, captures/
 * a11y-modal-probe): covered content stays in XCUITest's snapshot (exists) under a formSheet, pageSheet or overCurrentContext
 * presentation but is not hittable; a fullScreen presentation takes the presenting view out of the window (gone); an undimmed
 * detent leaves it hittable; accessibilityViewIsModal on a view changes nothing in the snapshot (a small modal view above,
 * below, nested, deep or on the window: every sibling exists and is hittable); an element outside its container's bounds is not
 * hittable. So, for the nodes a selector asks about (verb hitnodes) or every node (tree ... hit), the centre c is hit-tested in the node's own window (Frostline delivers a touch
 * to the app's window; what another window covers, the keyboard above all, is the CLI's occluders rule. MEASURED lab 2 t115:
 * hit-testing the windows top down marked every node of Mastodon, Bluesky and VLC covered by a plain UIView outside the app's
 * views after text entry, while taps reached the app; INFERRED the keyboard's window). The node is hit when the touch reaches its view (an accessibility element: the view whose
 * elements it is) or a view inside it, or a view above it with c inside every view down to it (a label inside a button or a
 * cell, a static text on its screen); otherwise another view takes it (a sheet's dimming view, an overlay): hit false.
 * hit_by = the node that receives the touch when it is not this one (the nearest node at or above the receiving view: a covered
 * row's sheet, a label's button); hit_by_cls = the receiving view's class when no node holds it. Not computed in a hosted view
 * service's tree (its window gets its touches through the app's remote view; MEASURED t115: the document picker's own visual
 * effect view answered over its file tiles).
 * Absent = not computed (no window, not visible). FROSTLINE_TREE_HIT=0 = off. */
static int tree_hit_off(void) {
    static int off = -1;
    if (off < 0) { const char *e = getenv("FROSTLINE_TREE_HIT"); off = e && !strcmp(e, "0"); }
    return off;
}

/* W2-input r1 (DJ feedback item 20): a window another party floats over the app's (Expo's dev-tools gear, a debug overlay, a chat
 * bubble) takes the touch before the app's window does: UIKit's own dispatch asks the windows front to back and the first that
 * answers owns the touch. The hit test above runs in the node's OWN window, so a view under such a window read as reachable and the
 * tap went to the floating view. A node is also covered when a window in front of its own answers a hit test at its centre.
 * Left out, as before: the keyboard's windows (the CLI's occluders rule owns the keyboard; MEASURED lab 2 t115: hit-testing them
 * marked every node of Mastodon, Bluesky and VLC covered after text entry), hidden or fully transparent windows, and windows that
 * take no touches. A window that returns nil for the points it does not use (a pass-through overlay) covers only what it answers. */
static BOOL tree_keyboard_window(UIWindow *w) {
    const char *name = class_getName([w class]);
    return strstr(name, "Keyboard") || strstr(name, "TextEffects") || strstr(name, "InputWindow") || strstr(name, "InputSetHost");
}

/* The frontmost window above own that answers a hit test at p (screen points); *view is the view it answers with. nil when none. */
static UIWindow *tree_window_over(UIWindow *own, CGPoint p, UIView **view) {
    NSPointerArray *windows = tree_hit_windows;
    NSInteger at = -1;
    for (NSUInteger k = 0; k < windows.count && at < 0; ++k) if ([windows pointerAtIndex:k] == (__bridge void *)own) at = (NSInteger)k;
    if (at < 0) return nil;
    for (NSInteger k = (NSInteger)windows.count - 1; k > at; --k) {
        UIWindow *w = (__bridge UIWindow *)[windows pointerAtIndex:(NSUInteger)k];   /* nil once the app has let the window go */
        if (!w || w.hidden || w.alpha <= 0.01 || !w.userInteractionEnabled || tree_keyboard_window(w)) continue;
        if (w.windowLevel < own.windowLevel) continue;
        UIView *h = nil;
        @try { h = [w hitTest:CGPointMake(p.x - w.frame.origin.x, p.y - w.frame.origin.y) withEvent:nil]; }
        @catch (NSException *x) { (void)x; continue; }
        if (h) { *view = h; return w; }
    }
    return nil;
}

/* Whether a node stands still, for a tap that waits until its target has stopped moving. The app knows: a layer moves when it runs
 * an animation of its geometry and its presentation is not yet where its model is, and what the app moves itself, frame by frame (a
 * scroll view that decelerates, SwiftUI's own animator), is not where it was a moment ago. The host asked the pixels instead: one
 * software render of the whole screen for every frame it looked at.
 * node "rest": YES = the node is where the read put it, no scroll view above it is moving, and no layer from it up to its window
 * moves. An accessibility element has no layer of its own, so no layer of its host view that overlaps it may move either. NO = one
 * of these moves, or none does and UIKit takes no touch there now (node "off": YES). Absent = cannot be told here (web content, a
 * hosted view, an engine that draws its own screen, video or Metal under the element); the host then watches the pixels.
 * node "held_ms": how long that has been so, in app time: since the read, and for an accessibility element since the layers that
 * overlap it were last seen elsewhere (each hit pass compares them with the one before). */
static CGRect tree_view_frame(UIView *view);
#define HIT_REST_PT 0.5
#define HIT_REST_LAYERS 4000   /* what one node may cost: about 1.5 us a layer (MEASURED L4-0196, the motion walk) */
#define HIT_REST_NODES 4
static BOOL hit_moves_geometry(CAAnimation *a, int depth) {
    if ([a isKindOfClass:[CAAnimationGroup class]]) {
        if (depth > 3) return YES;
        for (CAAnimation *g in ((CAAnimationGroup *)a).animations) if (hit_moves_geometry(g, depth + 1)) return YES;
        return NO;
    }
    if (![a isKindOfClass:[CAPropertyAnimation class]]) return YES;   /* a transition, or a kind this does not know */
    NSString *k = ((CAPropertyAnimation *)a).keyPath;
    if (!k) return YES;
    for (NSString *g in @[@"position", @"bounds", @"transform", @"sublayerTransform", @"anchorPoint", @"frame"]) if ([k hasPrefix:g]) return YES;
    return NO;
}
static BOOL hit_near(CGRect a, CGRect b) {
    return fabs(a.origin.x - b.origin.x) <= HIT_REST_PT && fabs(a.origin.y - b.origin.y) <= HIT_REST_PT &&
           fabs(CGRectGetMaxX(a) - CGRectGetMaxX(b)) <= HIT_REST_PT && fabs(CGRectGetMaxY(a) - CGRectGetMaxY(b)) <= HIT_REST_PT;
}
static BOOL hit_layer_moves(CALayer *l) {
    BOOL animated = NO;
    for (NSString *key in l.animationKeys) {
        CAAnimation *a = [l animationForKey:key];
        if (a && hit_moves_geometry(a, 0)) { animated = YES; break; }
    }
    if (!animated) return NO;
    CALayer *p = l.presentationLayer;
    if (!p || !CATransform3DEqualToTransform(p.sublayerTransform, l.sublayerTransform)) return YES;   /* no presentation: not committed yet */
    if (!hit_near(p.bounds, l.bounds)) return YES;
    CALayer *up = l.superlayer, *pup = p.superlayer;
    if (!up || !pup) return !hit_near(p.frame, l.frame);
    return !hit_near([p convertRect:p.bounds toLayer:pup], [l convertRect:l.bounds toLayer:up]);
}
/* A look at the layers of a host view: how many are left to visit, whether one that overlaps the area draws its own content (Metal, GL,
 * video, another process), and where the overlapping ones are (tenths of a point, summed). */
typedef struct { int left; BOOL own, moves; uint64_t places; } hit_walk_t;
static BOOL hit_draws_itself(CALayer *l) {
    static NSArray *kinds;
    if (!kinds) {
        NSMutableArray *k = [NSMutableArray array];
        for (NSString *n in @[@"CAMetalLayer", @"CAEAGLLayer", @"AVPlayerLayer", @"AVSampleBufferDisplayLayer", @"CALayerHost"])
            if (NSClassFromString(n)) [k addObject:NSClassFromString(n)];
        kinds = k;
    }
    for (Class c in kinds) if ([l isKindOfClass:c]) return YES;
    return NO;
}
/* l and what is under it; carried = a layer above it moves. Stops at the first thing that settles the answer. */
static void hit_walk(CALayer *l, CALayer *root, CGRect area, BOOL carried, hit_walk_t *w) {
    if (--w->left < 0) w->own = YES;   /* past the cap: cannot be told */
    if (w->own || w->moves || l.hidden) return;
    carried = carried || hit_layer_moves(l);
    CGRect at = [l convertRect:l.bounds toLayer:root];
    if (CGRectIntersectsRect(at, area)) {
        if (hit_draws_itself(l)) { w->own = YES; return; }
        if (carried) { w->moves = YES; return; }
        double v[4] = { at.origin.x, at.origin.y, at.size.width, at.size.height };
        uint64_t h = (uint64_t)(uintptr_t)(__bridge void *)l;
        for (int k = 0; k < 4; ++k) h = (h ^ (uint64_t)(isfinite(v[k]) && fabs(v[k]) < 1e6 ? llround(v[k] * 10.0) : 0)) * 1099511628211ull;
        w->places += h;
    } else if (carried) {
        CALayer *p = l.presentationLayer, *proot = root.presentationLayer;
        if (p && proot && CGRectIntersectsRect([p convertRect:p.bounds toLayer:proot], area)) { w->moves = YES; return; }
    }
    for (CALayer *k in [l.sublayers copy]) hit_walk(k, root, area, carried, w);
}
/* A host view whose accessibility elements stand for UIKit's or SwiftUI's own layers. An engine that draws its whole screen itself
 * (Flutter, Compose, a game) moves its elements without moving a layer. */
static BOOL hit_layered_host(UIView *v) {
    if (strstr(class_getName([v class]), "HostingView")) return YES;
    const char *image = class_getImageName([v class]);
    return image && strstr(image, "/System/Library/") && strncmp(class_getName([v class]), "WK", 2) != 0;
}
/* Whether UIKit drops a touch at a view that stands still, and no code of the app hears of it. It does so for the whole scene while an
 * alert, a sheet or a page comes or goes (MEASURED: an alert's buttons are in place at once, and count after 0.41 s), for the whole app
 * between beginIgnoringInteractionEvents and its end, and for a view while UIView.animate changes anything of it, or of a view above it,
 * without .allowUserInteraction: a button that fades in. v is the view that takes the touch; the views above it that take none are
 * passed by, whatever is animated on them, as UIKit does on its way down. */
static BOOL hit_touches_off(UIView *v) {
    SEL on = NSSelectorFromString(@"_isUserInteractionEnabled"), allows = NSSelectorFromString(@"_allowsUserInteraction");
    UIScene *scene = v.window.windowScene;
    if ([scene respondsToSelector:on] && !((BOOL (*)(id, SEL))objc_msgSend)(scene, on)) return YES;
    if (((BOOL (*)(id, SEL))objc_msgSend)(UIApplication.sharedApplication, NSSelectorFromString(@"isIgnoringInteractionEvents"))) return YES;
    for (UIView *x = v; x; x = x.superview) {
        if (!x.userInteractionEnabled) continue;
        for (NSString *key in x.layer.animationKeys) {
            id by = [x.layer animationForKey:key].delegate;
            if ([by respondsToSelector:allows] && !((BOOL (*)(id, SEL))objc_msgSend)(by, allows)) return YES;
        }
    }
    return NO;
}
/* 1 at rest, 0 moving, -1 cannot be told */
static int hit_at_rest(id object, UIView *v, NSDictionary *node, uint64_t *places) {
    NSArray *f = node[@"f"];
    if (![f isKindOfClass:[NSArray class]] || f.count != 4 || !v.window) return -1;
    CGRect read = CGRectMake([f[0] doubleValue], [f[1] doubleValue], [f[2] doubleValue], [f[3] doubleValue]);
    BOOL view = [object isKindOfClass:[UIView class]];
    if (!view && !hit_layered_host(v)) return -1;
    @try {
        if (!hit_near(read, view ? tree_view_frame(v) : [object accessibilityFrame])) return 0;
        for (UIView *x = v; x; x = x.superview) {
            if (![x isKindOfClass:[UIScrollView class]]) continue;
            UIScrollView *sv = (UIScrollView *)x;
            if (sv.dragging || sv.decelerating) return 0;
        }
        for (CALayer *l = v.layer; l; l = l.superlayer) if (hit_layer_moves(l)) return 0;
        if (!view) {
            hit_walk_t w = { .left = HIT_REST_LAYERS };
            CGRect area = CGRectOffset(read, -v.window.frame.origin.x, -v.window.frame.origin.y);
            for (CALayer *k in [v.layer.sublayers copy]) hit_walk(k, v.window.layer, area, NO, &w);
            if (w.moves) return 0;
            if (w.own) return -1;
            *places = w.places;
        }
    } @catch (NSException *x) { (void)x; return -1; }
    return 1;
}

/* nodes/objects as a tree read leaves them; only = the node indices to test (nil = every visible node). Returns the count of
 * covered nodes. */
static NSInteger tree_hit_nodes(NSArray *nodes, NSArray *objects, NSMapTable *ax_hosts, NSIndexSet *only) {
    if (tree_hit_off() || FROSTLINE_HOSTED_TREE) return 0;
    NSInteger covered = 0;
    NSUInteger n = MIN(nodes.count, objects.count);
    NSMapTable *index = [NSMapTable mapTableWithKeyOptions:NSPointerFunctionsObjectPointerPersonality | NSPointerFunctionsStrongMemory
                                              valueOptions:NSPointerFunctionsStrongMemory];
    for (NSUInteger i = 0; i < n; ++i)
        if ([objects[i] isKindOfClass:[UIView class]]) [index setObject:@(i) forKey:objects[i]];
    for (NSUInteger i = 0; i < n; ++i) {
        if (only && ![only containsIndex:i]) continue;
        NSMutableDictionary *node = nodes[i];
        if (![node isKindOfClass:[NSMutableDictionary class]]) continue;
        NSArray *c = node[@"c"];
        if (![node[@"vis"] boolValue] || ![c isKindOfClass:[NSArray class]] || c.count < 2) continue;
        id o = objects[i];
        UIView *v = [o isKindOfClass:[UIView class]] ? o : [ax_hosts objectForKey:o];
        if (!v) continue;
        if (!v.window) {   /* on the screen when it was read, and off it now: the page it was on has gone */
            if (only) { node[@"hit"] = @NO; [node removeObjectsForKeys:@[@"rest", @"hit_by", @"hit_by_cls", @"hit_win", @"press"]]; ++covered; }
            continue;
        }
        CGPoint p = CGPointMake([c[0] doubleValue], [c[1] doubleValue]);
        UIView *h = nil;
        UIWindow *hw = v.window;
        @try { h = [hw hitTest:CGPointMake(p.x - hw.frame.origin.x, p.y - hw.frame.origin.y) withEvent:nil]; }
        @catch (NSException *x) { (void)x; continue; }
        BOOL hit = YES;
        UIView *over_view = nil;
        UIWindow *over = tree_window_over(hw, p, &over_view);
        if (over) { h = over_view; hit = NO; }   /* a window in front of the node's own answers first */
        else if (h && h != v && ![h isDescendantOfView:v]) {
            if (![v isDescendantOfView:h]) hit = NO;
            else {
                CGPoint q = CGPointMake(p.x - hw.frame.origin.x, p.y - hw.frame.origin.y);
                for (UIView *x = v; x && x != h; x = x.superview) {
                    BOOL in = YES;
                    @try { in = [x pointInside:[x convertPoint:q fromView:hw] withEvent:nil]; } @catch (NSException *e) { (void)e; }
                    if (!in) { hit = NO; break; }
                }
            }
        }
        node[@"hit"] = @(hit);
        [node removeObjectForKey:@"rest"];
        if (only && only.count <= HIT_REST_NODES) {   /* the few nodes a selector may tap */
            CFAbsoluteTime now = CFAbsoluteTimeGetCurrent();
            uint64_t places = 0;
            int rest = hit_at_rest(o, v, node, &places);
            BOOL off = NO;
            @try { off = rest == 1 && hit_touches_off(h && [h isDescendantOfView:v] ? h : v); } @catch (NSException *x) { (void)x; }
            if (off) { rest = 0; node[@"off"] = @YES; } else [node removeObjectForKey:@"off"];
            if (rest >= 0) node[@"rest"] = rest == 1 ? @YES : @NO;   /* a JSON boolean: the core refuses a number */
            NSNumber *was = node[@"rest_places"], *since = node[@"rest_since"];
            if (rest != 1) [node removeObjectForKey:@"rest_since"];
            else if (!since || was.unsignedLongLongValue != places) node[@"rest_since"] = since = @(o == v ? tree_last_at : now);
            node[@"rest_places"] = @(places);
            node[@"held_ms"] = @(rest == 1 ? (NSInteger)llround((now - since.doubleValue) * 1000.0) : 0);
#if !FROSTLINE_HOSTED_TREE
            node[@"press"] = fl_press_answer(o, h, now - tree_last_at);   /* nil: no ledger, no answer */
#endif
        }
        if (over) node[@"hit_win"] = @(class_getName([over class])); else [node removeObjectForKey:@"hit_win"];
        if (!hit) ++covered;
        NSNumber *r = nil;
        for (UIView *x = h; x && !r; x = x.superview) r = [index objectForKey:x];
        [node removeObjectForKey:@"hit_by"];
        [node removeObjectForKey:@"hit_by_cls"];
        if (r && r.unsignedIntegerValue != i) node[@"hit_by"] = r;
        else if (!r && !hit && h) node[@"hit_by_cls"] = @(class_getName([h class]));
    }
    return covered;
}

/* lab 2 t115: verb "hitnodes\n<i>,<i>,...": the hit pass for those nodes of the latest tree read, so a selector pays for the
 * nodes it may tap, not the whole tree (MEASURED t115: the full pass took 26-30 ms of Ice Cubes' 105-135 ms read, SwiftUI's
 * -hitTest: about 0.26 ms a node). Answers {i: {hit, hit_by | hit_by_cls, rest, held_ms, off, press}}; status stale when
 * there is no read. */
static void hitnodes_into(NSMutableDictionary *result, NSString *argument) {
    if (!tree_last_nodes || !tree_last_objects) { result[@"status"] = @"stale"; return; }
    NSMutableIndexSet *only = [NSMutableIndexSet indexSet];
    for (NSString *t in [argument componentsSeparatedByString:@","]) {
        NSInteger i = t.integerValue;
        if (t.length && i >= 0 && (NSUInteger)i < tree_last_nodes.count) [only addIndex:(NSUInteger)i];
    }
    tree_hit_nodes(tree_last_nodes, tree_last_objects, tree_last_ax_hosts, only);
    NSMutableDictionary *out = [NSMutableDictionary dictionary];
    [only enumerateIndexesUsingBlock:^(NSUInteger i, BOOL *stop) {
        NSDictionary *node = tree_last_nodes[i];
        if (![node isKindOfClass:[NSDictionary class]] || !node[@"hit"]) return;
        NSMutableDictionary *h = [NSMutableDictionary dictionary];
        for (NSString *k in @[@"hit", @"hit_by", @"hit_by_cls", @"hit_win", @"rest", @"held_ms", @"off", @"press"]) if (node[k]) h[k] = node[k];
        out[[NSString stringWithFormat:@"%lu", (unsigned long)i]] = h;
    }];
    result[@"status"] = @"ok";
    result[@"hits"] = out;
    result[@"hit_off"] = @(tree_hit_off() || FROSTLINE_HOSTED_TREE);
}

static void tree_walk(UIView *v, CGRect clip, int depth, NSInteger parent, BOOL shown, tree_state_t *s);

static CGRect tree_view_frame(UIView *view) {
    CGRect r = [view convertRect:view.bounds toView:nil];
    UIWindow *window = view.window;
    if (window) r = CGRectOffset(r, window.frame.origin.x, window.frame.origin.y);
    return tree_rect_ok(r) ? r : CGRectZero;
}

/* The AX parent can name a view inside an ordinary wrapper, such as a stack view.
 * Keep that wrapper's clipping and visibility when visiting the view at its AX position. */
static NSArray<UIView *> *tree_view_path(UIView *container, UIView *child) {
    NSMutableArray<UIView *> *path = [NSMutableArray arrayWithObject:child];
    for (UIView *view = child.superview; view && path.count <= 90; view = view.superview) {
        if (view == container) return path;
        [path addObject:view];
    }
    return nil;
}

static void tree_walk_declared_view(NSArray<UIView *> *path, CGRect clip, int depth,
                                    NSInteger parent, BOOL shown, tree_state_t *s) {
    int inherited_hidden = s->ax_hidden;
    for (UIView *ancestor in path.reverseObjectEnumerator) {
        if (ancestor == path.firstObject) break;
        shown = shown && !ancestor.hidden && ancestor.alpha > 0.01;
        if (ancestor.clipsToBounds) {
            clip = CGRectIntersection(clip, tree_view_frame(ancestor));
            if (CGRectIsNull(clip)) clip = CGRectZero;
        }
        @try {
            if (ancestor.accessibilityElementsHidden) ++s->ax_hidden;
        } @catch (NSException *exception) {
            (void)exception;
        }
    }
    tree_walk(path.firstObject, clip, depth, parent, shown, s);
    s->ax_hidden = inherited_hidden;
}

/* a small file of the kernel's, whole, as text; NO when it cannot be read */
static BOOL tree_linux_text(const char *path, char *text, long size) {
    long fd = fl_dw_linux(56, -100, (long)path, 0x80000);   /* openat, O_RDONLY | O_CLOEXEC */
    if (fd < 0) return NO;
    long n = fl_dw_linux(63, fd, (long)text, size - 1);   /* read */
    fl_dw_linux(57, fd, 0, 0);   /* close */
    text[n > 0 ? n : 0] = 0;
    return n > 0;
}

/* where the kernel counts how long this phone's processes waited for a processor (its control group), or "" (main queue only) */
static char tree_ax_group[640];

static double tree_ax_now(void *look) {
    (void)look;
    return fl_real_now();
}

static int tree_ax_text(void *look, int which, char *to, int size) {
    (void)look;
    return tree_linux_text(which == AX_THREAD ? "/proc/thread-self/schedstat" : tree_ax_group, to, size);
}

/* one container in one read: what the walk needs to ask it (main queue only) */
@interface FrostlineTreePart : NSObject {
@public
    ax_part_t part;
    tree_state_t *s;
    id container;
    NSArray *elements;
    NSMutableDictionary<NSNumber *, NSArray<UIView *> *> *pending;   /* the views its list declares, by their place in it */
    CGRect clip;
    int depth;
    NSInteger parent, me;
    BOOL shown, here, automation;
}
@end
@implementation FrostlineTreePart
@end

static ax_memory_t *tree_ax_memory(void *look, void *walk, int make) {
    static NSMapTable *memories;   /* weak container, by identity -> ax_memory_t */
    (void)look;
    id container = ((__bridge FrostlineTreePart *)walk)->container;
    if (!memories) {
        if (!make) return NULL;
        memories = [NSMapTable mapTableWithKeyOptions:NSPointerFunctionsWeakMemory | NSPointerFunctionsObjectPointerPersonality
                                         valueOptions:NSPointerFunctionsStrongMemory];
    }
    NSMutableData *memory = [memories objectForKey:container];
    if (!memory && make) [memories setObject:memory = [NSMutableData dataWithLength:sizeof(ax_memory_t)] forKey:container];
    return memory.mutableBytes;
}

static void tree_ax_left_out(void *look, void *walk) {
    [((tree_state_t *)look)->ax_slow_classes addObject:@(class_getName([((__bridge FrostlineTreePart *)walk)->container class]))];
}

static long tree_ax_list(void *walk) {
    FrostlineTreePart *p = (__bridge FrostlineTreePart *)walk;
    tree_state_t *s = p->s;
    BOOL automation = NO, declared = NO;
    p->elements = tree_ax_elements(p->container, p->clip, s, &automation, &declared);
    p->automation = automation;
    if (!p->elements.count) return 0;
    ++s->ax_containers;
    if (declared && [p->container isKindOfClass:[UIView class]] && p->elements.count <= 4000 && p->depth <= 90) {
        for (NSUInteger index = 0; index < p->elements.count; ++index) {
            id element = p->elements[index];
            if (![element isKindOfClass:[UIView class]] || [s->ax_ordered_views containsObject:element] || [s->entered containsObject:element]) continue;
            NSArray<UIView *> *path = tree_view_path(p->container, element);
            if (!path) continue;
            if (!p->pending) p->pending = [NSMutableDictionary dictionary];
            if (!s->ax_ordered_views)
                s->ax_ordered_views = [NSHashTable hashTableWithOptions:NSHashTableObjectPointerPersonality];
            p->pending[@(index)] = path;
            [s->ax_ordered_views addObject:element];
        }
    }
    return (long)p->elements.count;
}

static int tree_ax_kind(void *walk, long index) {
    FrostlineTreePart *p = (__bridge FrostlineTreePart *)walk;
    if (TREE_FULL(p->s)) return AX_FULL;
    if (![p->elements[(NSUInteger)index] isKindOfClass:[UIView class]]) return AX_ASK;
    return p->pending[@(index)] ? AX_VIEW : AX_NOTHING;
}

static void tree_ax_view(void *walk, long index) {
    FrostlineTreePart *p = (__bridge FrostlineTreePart *)walk;
    NSArray<UIView *> *path = p->pending[@(index)];
    [p->pending removeObjectForKey:@(index)];
    tree_walk_declared_view(path, p->clip, p->depth, p->parent, p->shown, p->s);
}

/* whether P can show an element that container BEFORE could not: BEFORE is hidden, or clipped to another piece of the screen */
static BOOL tree_ax_shows_more(FrostlineTreePart *p, FrostlineTreePart *before) {
    if (!p->shown || CGRectIsEmpty(p->clip)) return NO;
    return !before->shown || !CGRectContainsRect(before->clip, p->clip) || (p->automation && !before->automation);
}

static int tree_ax_answer(void *walk, long index) {
    FrostlineTreePart *p = (__bridge FrostlineTreePart *)walk;
    tree_state_t *s = p->s;
    id e = p->elements[(NSUInteger)index];
    /* lab 4 L4-0150: one element, one node. MEASURED Pocket Casts Profile (canon4.26, lab 4 t51 objc verb): the same
     * UITableTextAccessibilityElement ("Files", 0x6833f3890) and SwiftUI.AccessibilityNode ("Dismiss", 0x6833fca80) are
     * returned by two and three containers (the table, its cell, the hosting views), so the tree listed every row 2-3x;
     * XCUITest lists each element once. The first container to return it keeps it (its subtree was walked there); but one that
     * was not listed there, because that container is hidden or shows another piece of the screen, is asked once more. */
    id before = [s->ax_seen objectForKey:e];
    if (before && (before == NSNull.null || !tree_ax_shows_more(p, before))) { ++s->ax_dups; return 0; }
    [s->ax_seen setObject:before || s->all ? NSNull.null : p forKey:e];
    ++s->visited;
    CGRect r = CGRectZero;
    CGPoint activation = CGPointMake(NAN, NAN);
    NSString *label = nil, *ident = nil, *value = nil, *hint = nil;
    UIAccessibilityTraits traits = 0;
    BOOL hidden = NO, element = NO;
    @try {
        r = [e accessibilityFrame];
        activation = [e accessibilityActivationPoint];
        label = [e accessibilityLabel];
        if (![label isKindOfClass:[NSString class]] || !label.length) label = nil;
        value = tree_clip([e accessibilityValue]);
        hint = tree_clip([e accessibilityHint]);
        if ([e respondsToSelector:@selector(accessibilityIdentifier)]) ident = tree_clip([e accessibilityIdentifier]);
        traits = [e accessibilityTraits];
        /* lab 4 t90: automation parts are accessibilityElementsHidden (VoiceOver reads the combined element) but XCUITest
         * lists them: MEASURED OutRun's "Terms of Service" link part, hidden YES, frame 48,465 153x21 */
        hidden = p->automation ? NO : [e accessibilityElementsHidden];
        element = [e isAccessibilityElement];
    } @catch (NSException *exception) {
        (void)exception;
    }
    if (!tree_rect_ok(r)) r = CGRectZero;
    NSInteger parent = p->parent;
    BOOL here = p->shown && !hidden;
    CGRect seen = CGRectIntersection(r, p->clip);
    BOOL onscreen = here && !CGRectIsNull(seen) && seen.size.width >= 1 && seen.size.height >= 1;
    BOOL button = (traits & (UIAccessibilityTraitButton | UIAccessibilityTraitLink)) != 0;
    p->here = here;
    p->me = parent;
    BOOL repeat = NO;   /* lab 4 t90: an automation part with its combined parent's label and no button trait */
    if (label && !button && parent >= 0 && parent < (NSInteger)s->nodes.count && s->objects.count == s->nodes.count &&
        s->objects[(NSUInteger)parent] == p->container && [s->nodes[(NSUInteger)parent][@"label"] isEqual:label]) repeat = YES;
    if (repeat || !(s->all || (onscreen && (label || ident || value || button)))) return 1;
    NSMutableDictionary *n = [NSMutableDictionary dictionary];
    n[@"i"] = @(s->nodes.count);
    n[@"p"] = @(parent);
    n[@"d"] = @(p->depth);
    n[@"cls"] = @(class_getName([e class]));
    n[@"ax"] = @YES;
    n[@"f"] = @[tree_num(r.origin.x), tree_num(r.origin.y), tree_num(r.size.width), tree_num(r.size.height)];
    if (onscreen) {
        CGPoint c = CGPointMake(CGRectGetMidX(seen), CGRectGetMidY(seen));
        if (isfinite(activation.x) && isfinite(activation.y) && CGRectContainsPoint(seen, activation)) c = activation;
        n[@"c"] = @[tree_num(c.x), tree_num(c.y)];
    }
    n[@"vis"] = @(onscreen);
    tree_set_label(n, label, s);
    if (ident) n[@"id"] = ident;
    if (value) n[@"value"] = value;
    if (hint) n[@"hint"] = hint;
    if (button) n[@"button"] = @YES;
    if (traits & UIAccessibilityTraitLink) n[@"link"] = @YES;
    if (traits & UIAccessibilityTraitHeader) n[@"header"] = @YES;
    if (traits & UIAccessibilityTraitStaticText) n[@"statictext"] = @YES;
    tree_set_state(n, traits);
    if (traits & UIAccessibilityTraitNotEnabled) n[@"disabled"] = @YES;
    if (!element) n[@"container"] = @YES;
    if (s->ax_hidden > 0) n[@"axhidden"] = @YES;   /* lab 4 L4-0150 */
    p->me = (NSInteger)s->nodes.count;
    ++s->ax_nodes;
    [s->nodes addObject:n];
    [s->objects addObject:e];
    [s->ax_seen setObject:NSNull.null forKey:e];
    if (s->ax_host && s->ax_hosts) [s->ax_hosts setObject:s->ax_host forKey:e];   /* lab 2 t115: for the hit pass */
    return 1;
}

static void tree_ax_walk(id container, CGRect clip, int depth, NSInteger parent, BOOL shown, tree_state_t *s);
static void tree_ax_enter(void *walk, long index) {
    FrostlineTreePart *p = (__bridge FrostlineTreePart *)walk;
    tree_ax_walk(p->elements[(NSUInteger)index], p->clip, p->depth + 1, p->me, p->here, p->s);
}

static const ax_ops_t tree_ax_ops = { tree_ax_now, tree_ax_text, tree_ax_memory, tree_ax_left_out, tree_ax_list, tree_ax_kind, tree_ax_view,
                                      tree_ax_answer, tree_ax_enter };

/* the accessibility elements of a container; everything that ends the read of it is decided in ax_part_read */
static void tree_ax_walk(id container, CGRect clip, int depth, NSInteger parent, BOOL shown, tree_state_t *s) {
    if (depth > 120 || TREE_FULL(s) || s->ax.stopped) return;
    FrostlineTreePart *p = [FrostlineTreePart new];
    p->part.walk = (__bridge void *)p;
    p->s = s;
    p->container = container;
    p->clip = clip;
    p->depth = depth;
    p->parent = parent;
    p->shown = shown;
    p->part.shown = shown && !CGRectIsEmpty(clip) ? (long)ceil(clip.size.width * clip.size.height) : 0;
    [s->ax_parts addObject:p];
    ax_part_read(&s->ax, &p->part);
    for (NSArray<UIView *> *path in p->pending.objectEnumerator)
        [s->ax_ordered_views removeObject:path.firstObject];
    p->pending = nil;
    if (!p->part.kept && p->part.count <= 0) [s->ax_parts removeLastObject];   /* most views: no elements, so nothing was added after it */
}


/* lab 4 L4-0105: a name for an unlabelled control from the control's own model, without the AX runtime (generic):
 *  - the view of a UIBarButtonItem (the items of every UINavigationBar and UIToolbar the walk meets, noted before their
 *    subviews are walked): the item's accessibilityLabel, title, accessibilityIdentifier, else its image's symbol name;
 *  - an image-only control (UIButton, or a control whose content is one UIImageView): the image's accessibilityLabel or
 *    accessibilityIdentifier, else its SF Symbol name ("symbol(system: NAME)" in -[UIImage description]).
 * Such nodes carry name_from ("bar-item" / "image") so an agent can tell a derived name from an app-provided label. */
static NSMapTable *tree_item_names;   /* weak UIView -> name, rebuilt for every tree read (main queue only) */

static NSString *tree_image_name(UIImage *image) {
    if (![image isKindOfClass:[UIImage class]]) return nil;
    NSString *s = nil, *d = nil;
    @try { s = tree_clip(image.accessibilityLabel) ?: tree_clip(image.accessibilityIdentifier); d = image.description; }
    @catch (NSException *x) { (void)x; }
    if (s || !d) return s;
    NSRange r = [d rangeOfString:@"system: "];
    if (r.location == NSNotFound) return nil;
    NSUInteger start = NSMaxRange(r), end = start;
    while (end < d.length && end - start < 80) {
        unichar ch = [d characterAtIndex:end];
        if (!((ch >= 'a' && ch <= 'z') || (ch >= 'A' && ch <= 'Z') || (ch >= '0' && ch <= '9') || ch == '.' || ch == '_' || ch == '-')) break;
        ++end;
    }
    return end > start ? [d substringWithRange:NSMakeRange(start, end - start)] : nil;
}

static void tree_note_items(NSArray *items) {
    if (![items isKindOfClass:[NSArray class]]) return;
    for (id item in items) {
        if (![item isKindOfClass:[UIBarButtonItem class]]) continue;
        NSString *name = nil;
        UIView *view = nil;
        @try {
            UIBarButtonItem *b = item;
            name = tree_clip(b.accessibilityLabel) ?: tree_clip(b.title) ?: tree_clip(b.accessibilityIdentifier) ?: tree_image_name(b.image);
            view = [b valueForKey:@"view"];
        } @catch (NSException *x) { (void)x; }
        if (name && [view isKindOfClass:[UIView class]]) [tree_item_names setObject:name forKey:view];
    }
}

static void tree_note_bar(UIView *v) {
    if (!tree_item_names) return;
    @try {
        if ([v isKindOfClass:[UINavigationBar class]]) {
            for (UINavigationItem *it in ((UINavigationBar *)v).items) { tree_note_items(it.leftBarButtonItems); tree_note_items(it.rightBarButtonItems); }
        } else if ([v isKindOfClass:[UIToolbar class]]) {
            tree_note_items(((UIToolbar *)v).items);
        }
    } @catch (NSException *x) { (void)x; }
}

static UIImageView *tree_only_image(UIView *v, int depth) {
    UIImageView *found = nil;
    for (UIView *sub in v.subviews) {
        if (sub.hidden || sub.alpha <= 0.01) continue;
        UIImageView *iv = [sub isKindOfClass:[UIImageView class]] ? (UIImageView *)sub : depth < 3 ? tree_only_image(sub, depth + 1) : nil;
        if (iv) { if (found && found != iv) return nil; found = iv; }
    }
    return found;
}

static NSString *tree_control_name(UIView *v, NSString **from) {
    int k = 0;
    for (UIView *a = v; a && k < 4; a = a.superview, ++k) {
        NSString *n = [tree_item_names objectForKey:a];
        if (n) { *from = @"bar-item"; return n; }
    }
    UIImage *image = nil;
    @try {
        if ([v isKindOfClass:[UIButton class]]) image = ((UIButton *)v).currentImage ?: ((UIButton *)v).configuration.image;
        if (!image) image = tree_only_image(v, 0).image;
    } @catch (NSException *x) { (void)x; }
    NSString *n = tree_image_name(image);
    if (n) *from = @"image";
    return n;
}

/* lab 4 L4-0148: the views to walk under v: -subviews, then any view UIKit keeps out of -subviews but draws as v's child.
 * iOS 26 mounts some system views through a _UIMultiLayer (a second layer of the parent view), and lists them only in the
 * private -_allSubviews. MEASURED (KeePassium, canon4.24, lab 4 t49 objc verb): UIViewController.contentUnavailableConfiguration
 * puts _UIContentUnavailableWrapperView -> UIContentUnavailableView ("No database files", the buttons "Open Database" and
 * "Connect to Server") under the view controller's view: its superview is that view, its layer's superlayer a _UIMultiLayer whose
 * delegate is that view, and -subviews = [UICollectionView] only, so the walk never saw the drawn empty state. Order and nodes of
 * every other view are unchanged (the extras go after the public subviews, which is also where they draw). */
static NSArray *tree_subviews(UIView *v) {
    NSArray *pub = v.subviews;
    static SEL all_sel;
    if (!all_sel) all_sel = NSSelectorFromString(@"_allSubviews");
    if (![v respondsToSelector:all_sel]) return pub;
    NSArray *all = nil;
    @try { all = ((id (*)(id, SEL))objc_msgSend)(v, all_sel); } @catch (NSException *x) { (void)x; all = nil; }
    if (![all isKindOfClass:[NSArray class]] || all.count <= pub.count) return pub;
    NSMutableArray *out = [pub mutableCopy];
    for (id x in all)
        if ([x isKindOfClass:[UIView class]] && ((UIView *)x).superview == v && ![pub containsObject:x]) [out addObject:x];
    return out;
}

/* perf(ax): a visible scroll view and where it is along each axis it can scroll, for `tap-label --scroll`: the CLI swipes the way the
 * content really moves in the current interface orientation and stops when the offset stops changing, not when labels repeat.
 * f = the visible part (display points, as the nodes' frames); per axis a ("y" or "x"), pos = contentOffset, min / max = the offset
 * range (adjusted content inset included), d = the display-space unit vector the offset grows along (the viewport moves that way over
 * the content, so the content moves, and the finger goes, the other way). */
static void tree_note_scroller(UIScrollView *sv, tree_state_t *s) {
    if (!s->scrollers || s->scrollers.count >= 16 || !sv.scrollEnabled) return;
    @try {
        UIEdgeInsets in = sv.adjustedContentInset;
        CGSize cs = sv.contentSize;
        CGRect b = sv.bounds;
        /* in the scene's own space, as the nodes are before tree_to_display maps them (a landscape app: 874x402) */
        CGRect disp = UIAccessibilityConvertFrameToScreenCoordinates(b, sv);
        UIWindow *w = sv.window;
        CGRect screen = w ? UIAccessibilityConvertFrameToScreenCoordinates(w.bounds, w) : CGRectNull;
        CGRect seen = CGRectIsNull(screen) ? disp : CGRectIntersection(disp, screen);
        if (!tree_rect_ok(seen) || CGRectIsNull(seen) || seen.size.width < 1 || seen.size.height < 1) return;
        NSMutableArray *axes = [NSMutableArray array];
        for (int k = 0; k < 2; ++k) {
            BOOL y = k == 0;
            double pos = y ? sv.contentOffset.y : sv.contentOffset.x;
            double lo = y ? -in.top : -in.left;
            double hi = y ? cs.height + in.bottom - b.size.height : cs.width + in.right - b.size.width;
            if (!isfinite(pos) || !isfinite(lo) || !isfinite(hi) || !(hi - lo > 1.0)) continue;
            CGRect r0 = CGRectMake(CGRectGetMidX(b), CGRectGetMidY(b), 1, 1), r1 = CGRectOffset(r0, y ? 0 : 10, y ? 10 : 0);
            CGRect a = UIAccessibilityConvertFrameToScreenCoordinates(r0, sv), c = UIAccessibilityConvertFrameToScreenCoordinates(r1, sv);
            double dx = CGRectGetMidX(c) - CGRectGetMidX(a), dy = CGRectGetMidY(c) - CGRectGetMidY(a), n = hypot(dx, dy);
            if (!isfinite(n) || n < 1e-3) continue;
            [axes addObject:@{@"a": y ? @"y" : @"x", @"pos": tree_num(pos), @"min": tree_num(lo), @"max": tree_num(hi),
                              @"d": @[tree_num(dx / n), tree_num(dy / n)]}];
        }
        if (!axes.count) return;
        NSMutableDictionary *n = [@{@"cls": @(class_getName([sv class])), @"axes": axes,
                                    @"f": @[tree_num(seen.origin.x), tree_num(seen.origin.y), tree_num(seen.size.width), tree_num(seen.size.height)]} mutableCopy];
        NSString *ident = tree_clip(sv.accessibilityIdentifier);
        if (ident) n[@"id"] = ident;
        [s->scrollers addObject:n];
    } @catch (NSException *exception) {
        (void)exception;
    }
}

/* soak 11-25 (B18): the limits are a safety net, so the default read does not spend them on views that cannot be shown. Only the
 * safe cases are skipped, each with its subtree: a view that is hidden or transparent (or under one), and a view that lies
 * outside the visible rectangle of a clipping ancestor (it clips its own subviews and nothing of it is inside the rectangle, or
 * the rectangle it was given is already empty). Nothing else: a view that does not clip may have subviews, accessibility
 * elements or private subviews (_allSubviews) that reach back in from outside its frame, so an unclipped view outside the
 * rectangle is walked as before. Nothing is skipped for --all, which lists the hidden and the offscreen with vis: false. The
 * nodes a skipped subtree would have given are none: a node needs onscreen, and onscreen needs every ancestor shown and a
 * non-empty visible rectangle. */
static BOOL tree_prunable(UIView *v, CGRect clip, BOOL shown) {
    if (!shown || v.hidden || v.alpha <= 0.01) return YES;
    if (CGRectIsNull(clip) || clip.size.width < 1 || clip.size.height < 1) return YES;
    if (!v.clipsToBounds) return NO;
    CGRect seen = CGRectIntersection(tree_view_frame(v), clip);
    return CGRectIsNull(seen) || seen.size.width < 1 || seen.size.height < 1;
}

/* A text input view's own number, given on first sight and kept on the view: a later view never gets an earlier one's. */
static char tree_field_id_key;
static NSNumber *tree_field_id(UIView *v) {
    static long long next = 0;
    NSNumber *number = objc_getAssociatedObject(v, &tree_field_id_key);
    if (!number) {
        number = @(++next);
        objc_setAssociatedObject(v, &tree_field_id_key, number, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    }
    return number;
}

static void tree_walk(UIView *v, CGRect clip, int depth, NSInteger parent, BOOL shown, tree_state_t *s) {
    if (!v || depth > 90 || TREE_FULL(s)) return;
    if (!s->all && depth > 0 && tree_prunable(v, clip, shown)) {
        ++s->pruned;
        [s->entered addObject:v];   /* a cut's front pass must not take a skipped view for one the walk never reached */
        return;
    }
    ++s->visited;
    [s->entered addObject:v];
    BOOL here = shown && !v.hidden && v.alpha > 0.01;
    CGRect r = tree_view_frame(v);
    CGRect seen = CGRectIntersection(r, clip);
    BOOL onscreen = here && !CGRectIsNull(seen) && seen.size.width >= 1 && seen.size.height >= 1;
    if (onscreen && [v isKindOfClass:[UIScrollView class]]) tree_note_scroller((UIScrollView *)v, s);
    NSString *label = nil, *ident = nil, *text = nil, *value = nil, *vh = nil;
    UIAccessibilityTraits traits = 0;
    BOOL field = NO, secure = NO, placeholder = NO, axhide = NO, empty = NO;
    @try {
        axhide = v.accessibilityElementsHidden;   /* lab 4 L4-0150 */
        label = v.accessibilityLabel;
        if (![label isKindOfClass:[NSString class]] || !label.length) label = nil;
        ident = tree_clip(v.accessibilityIdentifier);
        text = tree_clip(tree_text(v));
        value = tree_clip(v.accessibilityValue);
        traits = v.accessibilityTraits;
        /* lab 4 L4-0145: text inputs are marked (field; secure for password entry, whose value is masked like the AX
         * runtime's bullets, one per character, at most 32) */
        if ([v isKindOfClass:[UITextField class]]) {
            UITextField *f = (UITextField *)v;
            field = YES;
            secure = f.isSecureTextEntry;
            placeholder = f.placeholder.length > 0;
            empty = f.text.length == 0;   /* hid-typing: an empty field's value is its placeholder; say it is empty */
            if (secure) { value = secure_bullets(f.text.length); vh = f.text.length ? secure_value_hash(f.text) : nil; }
        } else if ([v isKindOfClass:[UITextView class]] && ((UITextView *)v).editable) {
            field = YES;
            empty = ((UITextView *)v).text.length == 0;
            if (secure_input(v)) {   /* L4-0175: a secure text view is masked like a secure field */
                NSString *t = ((UITextView *)v).text;
                secure = YES; value = secure_bullets(t.length); vh = t.length ? secure_value_hash(t) : nil;
            }
        }
    } @catch (NSException *exception) {
        (void)exception;
    }
    NSString *hosted = tree_hosted(v);
    BOOL button = (traits & UIAccessibilityTraitButton) != 0 || [v isKindOfClass:[UIControl class]];
    NSString *name_from = nil;
    tree_note_bar(v);
    if (!label && !ident && !text && (button || [tree_item_names objectForKey:v])) {
        label = tree_control_name(v, &name_from);
        if (label) button = YES;
    }
    NSInteger me = parent;
    if (s->all || (onscreen && (label || ident || text || button || hosted))) {
        NSMutableDictionary *n = [NSMutableDictionary dictionary];
        n[@"i"] = @(s->nodes.count);
        n[@"p"] = @(parent);
        n[@"d"] = @(depth);
        n[@"cls"] = @(class_getName([v class]));
        n[@"f"] = @[tree_num(r.origin.x), tree_num(r.origin.y), tree_num(r.size.width), tree_num(r.size.height)];
        if (onscreen) n[@"c"] = @[tree_num(CGRectGetMidX(seen)), tree_num(CGRectGetMidY(seen))];
        n[@"vis"] = @(onscreen);
        tree_set_label(n, label, s);
        if (text && ![text isEqualToString:tree_clip(label) ?: @""]) n[@"text"] = text;
        if (ident) n[@"id"] = ident;
        if (name_from) n[@"name_from"] = name_from;
        if (value) n[@"value"] = value;
        if (button) n[@"button"] = @YES;
        /* lab 4 t85: Maestro's `enabled:` selectors; React Native marks a disabled Pressable with this trait */
        if ((traits & UIAccessibilityTraitNotEnabled) || ([v isKindOfClass:[UIControl class]] && !((UIControl *)v).enabled)) n[@"disabled"] = @YES;
        tree_set_state(n, traits);
        if (hosted) n[@"hosted"] = hosted;
        if (field) n[@"field"] = @YES;
        if (secure) n[@"secure"] = @YES;
        if (field) n[@"empty"] = @(empty);   /* hid-typing: always said for a text input, so its absence means an older observer */
        /* type's check names a text input by its view (fid, never reused in this process), not by its node index, which
         * moves when the app adds views before it (12-08: Wikipedia's search field went from node 133 to 278 once its results
         * showed), and proves keys its own only in the view that had focus before them */
        if (field) {
            n[@"fid"] = tree_field_id(v);
            if ([v isFirstResponder]) n[@"focus"] = @YES;
        }
        if (vh) n[@"vh"] = vh;   /* L4-0175: only for a read with a hash key */
        if (axhide || s->ax_hidden > 0) n[@"axhidden"] = @YES;   /* lab 4 L4-0150 */
        if (!v.userInteractionEnabled) n[@"noint"] = @YES;
        if (field && onscreen && !label && !ident && !placeholder && s->unnamed_fields) [s->unnamed_fields addObject:@(s->nodes.count)];
        me = (NSInteger)s->nodes.count;
        [s->nodes addObject:n];
        [s->objects addObject:v];
    }
    CGRect child_clip = v.clipsToBounds ? (CGRectIsNull(seen) ? CGRectZero : seen) : clip;
    if (axhide) ++s->ax_hidden;   /* lab 4 L4-0150: the subtree is hidden from accessibility */
    if (tree_extended()) {
        UIView *outer = s->ax_host;
        s->ax_host = v;
        tree_ax_walk(v, child_clip, depth + 1, me, here, s);
        s->ax_host = outer;
    }
    /* lab 2 t115: #567's accessibilityViewIsModal rule is gone: Apple's snapshot keeps the siblings of a modal view (above);
     * covered content is marked by tree_hit_nodes instead (verb hitnodes, tree ... hit). */
    NSArray *subs = tree_subviews(v);   /* L4-0148 */
    for (UIView *sub in subs)
        if (![s->ax_ordered_views containsObject:sub])
            tree_walk(sub, child_clip, depth + 1, me, here, s);
    if (axhide) --s->ax_hidden;
    if ([hosted isEqualToString:@"web"] && onscreen && me != parent && s->webviews)   /* L4-0109: its DOM goes after its subtree */
        [s->webviews addObject:@{@"view": v, @"node": @(me), @"depth": @(depth), @"at": @(s->nodes.count),
                                 @"clip": [NSValue valueWithCGRect:seen]}];
}

/* soak 11-25 (B18): the frontmost layer of a window that a cut left unwalked. From the window, follow the topmost visible subview
 * while the walk entered it (the app's own content); the first level where the topmost subviews were not entered is where a sheet
 * or an alert container sits (a presented controller's container is the window's last subview; a child controller's view is the
 * last subview of its parent's). The last TREE_FRONT_LAYERS of those are walked, in z-order, under their real ancestors' clip and
 * visibility. Their nodes follow the rest of the tree, which is also their place in z-order. */
static void tree_walk_front(UIView *window, CGRect screen, tree_state_t *s) {
    UIView *v = window;
    for (int guard = 0; v && guard < 90; ++guard) {
        NSArray *subs = tree_subviews(v);
        UIView *top = nil;
        for (UIView *sub in subs.reverseObjectEnumerator)
            if (!sub.hidden && sub.alpha > 0.01) { top = sub; break; }
        if (!top) return;
        if ([s->entered containsObject:top]) { v = top; continue; }
        NSMutableArray<UIView *> *layers = [NSMutableArray array];
        for (UIView *sub in subs.reverseObjectEnumerator) {
            if (sub.hidden || sub.alpha <= 0.01 || [s->entered containsObject:sub]) continue;
            [layers insertObject:sub atIndex:0];
            if (layers.count >= TREE_FRONT_LAYERS) break;
        }
        for (UIView *layer in layers) {
            NSArray<UIView *> *path = tree_view_path(window, layer);
            if (!path) continue;
            /* the nearest ancestor that has a node, so the layer hangs under it and not beside the window (-1: none is listed) */
            NSInteger parent = -1;
            for (NSUInteger k = 1; k <= path.count && parent < 0; ++k) {
                NSUInteger at = [s->objects indexOfObjectIdenticalTo:(k < path.count ? path[k] : window)];
                if (at != NSNotFound) parent = (NSInteger)at;
            }
            tree_walk_declared_view(path, screen, (int)path.count, parent, YES, s);
        }
        return;
    }
}

/* lab 4 L4-0145: a text input with no accessibility label, identifier or placeholder takes the name of its visual label: the
 * nearest named static node of the same window that ends left of it on the same row, else the nearest one just above it that
 * overlaps it horizontally (name_from "row-label" / "label-above"), as a form's <label> names its field. MEASURED Mlem (SwiftUI
 * TextField/SecureField with an empty prompt beside Text("Username")/Text("Password") in a Grid): both UITextFields were in the
 * tree with no name, so the compact tree dropped them and `tap-label Password` tapped the static text; the password was typed
 * into the still-focused username field. A field is a button node (UIControl), so tap-label prefers it to the static text. */
#define FIELD_LABEL_GAP 160.0     /* points between a row label's right edge and the field */
#define FIELD_LABEL_ABOVE 40.0    /* points between a label's bottom edge and the field */
#define FIELD_LABEL_MAX 60        /* characters: a longer text is a paragraph, not a field label */
static BOOL tree_frame(NSDictionary *n, CGRect *r) {
    NSArray *f = n[@"f"];
    if (![f isKindOfClass:[NSArray class]] || f.count < 4) return NO;
    *r = CGRectMake([f[0] doubleValue], [f[1] doubleValue], [f[2] doubleValue], [f[3] doubleValue]);
    return r->size.width >= 1 && r->size.height >= 1;
}

static void tree_name_fields(tree_state_t *s, NSUInteger first) {
    for (NSNumber *k in s->unnamed_fields) {
        NSMutableDictionary *fn = s->nodes[k.unsignedIntegerValue];
        CGRect f;
        if (fn[@"label"] || !tree_frame(fn, &f)) continue;
        NSString *left = nil, *above = nil;
        CGFloat left_gap = FIELD_LABEL_GAP, above_gap = FIELD_LABEL_ABOVE;
        for (NSUInteger i = first; i < s->nodes.count; ++i) {
            NSDictionary *c = s->nodes[i];
            if (![c[@"vis"] boolValue] || [c[@"button"] boolValue] || [c[@"field"] boolValue] || c[@"hosted"]) continue;
            NSString *name = c[@"label"] ?: c[@"text"];
            CGRect r;
            if (!name.length || name.length > FIELD_LABEL_MAX || !tree_frame(c, &r)) continue;
            CGFloat mid = CGRectGetMidY(r);
            if (mid >= f.origin.y - 4 && mid <= CGRectGetMaxY(f) + 4 && CGRectGetMaxX(r) <= f.origin.x + 4) {
                CGFloat gap = f.origin.x - CGRectGetMaxX(r);
                if (gap < left_gap) { left_gap = MAX(gap, 0); left = name; }
            } else if (CGRectGetMaxY(r) <= f.origin.y + 2 && r.origin.x < CGRectGetMaxX(f) && CGRectGetMaxX(r) > f.origin.x) {
                CGFloat gap = f.origin.y - CGRectGetMaxY(r);
                if (gap < above_gap) { above_gap = MAX(gap, 0); above = name; }
            }
        }
        if (left) { fn[@"label"] = left; fn[@"name_from"] = @"row-label"; }
        else if (above) { fn[@"label"] = above; fn[@"name_from"] = @"label-above"; }
    }
    [s->unnamed_fields removeAllObjects];
}

/* lab 4 L4-0150: accessibility-hidden copies. A view whose accessibilityElementsHidden is YES hides itself and its subtree from
 * accessibility, so XCUITest does not list it. MEASURED Pocket Casts (canon4.26, lab 4 t51 objc verb): the iOS 26 floating tab
 * bar draws every tab button twice, in _UITabBarPlatterView's ContentView and again in the selection lens
 * (_UITabBarVisualProvider_Floating.SelectedContentView, accessibilityElementsHidden YES, same frames), so the tree listed each
 * tab twice. Every node under such a view is marked axhidden; the default tree drops one when the tree already lists an
 * accessible twin (same class and name, frame within 2 points), so a copy goes but content that exists only there stays (an
 * agent can still read and tap it, marked axhidden). `ui-tree --all` keeps every node. */
#define TREE_TWIN_TOL 2.0
static NSString *tree_twin_key(NSDictionary *n) {
    return [NSString stringWithFormat:@"%@|%@", n[@"cls"], n[@"label"] ?: n[@"text"] ?: n[@"id"] ?: @""];
}

static void tree_drop_twins(tree_state_t *s) {
    NSUInteger n = s->nodes.count, hidden = 0;
    NSMutableDictionary *open = [NSMutableDictionary dictionary];   /* twin key -> indices of accessible nodes */
    for (NSUInteger i = 0; i < n; ++i) {
        NSDictionary *a = s->nodes[i];
        if ([a[@"axhidden"] boolValue]) { ++hidden; continue; }
        NSString *k = tree_twin_key(a);
        NSMutableArray *list = open[k] ?: (open[k] = [NSMutableArray array]);
        [list addObject:@(i)];
    }
    if (!hidden) return;
    NSMutableIndexSet *drop = [NSMutableIndexSet indexSet];
    for (NSUInteger i = 0; i < n; ++i) {
        NSDictionary *a = s->nodes[i];
        CGRect r, q;
        if (![a[@"axhidden"] boolValue] || !tree_frame(a, &r)) continue;
        for (NSNumber *j in open[tree_twin_key(a)]) {
            if (!tree_frame(s->nodes[j.unsignedIntegerValue], &q)) continue;
            if (fabs(r.origin.x - q.origin.x) <= TREE_TWIN_TOL && fabs(r.origin.y - q.origin.y) <= TREE_TWIN_TOL &&
                fabs(r.size.width - q.size.width) <= TREE_TWIN_TOL && fabs(r.size.height - q.size.height) <= TREE_TWIN_TOL) {
                [drop addIndex:i];
                break;
            }
        }
    }
    if (!drop.count) return;
    NSInteger *map = calloc(n, sizeof(NSInteger));   /* old index -> new index; a dropped node -> its nearest kept ancestor */
    if (!map) return;
    NSMutableArray *nodes = [NSMutableArray arrayWithCapacity:n - drop.count], *objects = [NSMutableArray arrayWithCapacity:n - drop.count];
    for (NSUInteger i = 0; i < n; ++i) {
        NSMutableDictionary *a = s->nodes[i];
        NSInteger p = [a[@"p"] integerValue];
        NSInteger np = (p >= 0 && (NSUInteger)p < i) ? map[p] : p;   /* a parent precedes its children */
        if ([drop containsIndex:i]) { map[i] = np; continue; }
        map[i] = (NSInteger)nodes.count;
        a[@"i"] = @(nodes.count);
        a[@"p"] = @(np);
        [nodes addObject:a];
        if (i < s->objects.count) [objects addObject:s->objects[i]];
    }
    NSMutableArray *web = [NSMutableArray array];
    for (NSDictionary *w in s->webviews) {
        NSUInteger node = [w[@"node"] unsignedIntegerValue], at = [w[@"at"] unsignedIntegerValue];
        if (node >= n || [drop containsIndex:node]) continue;
        NSMutableDictionary *m = [w mutableCopy];
        m[@"node"] = @(map[node]);
        m[@"at"] = @(at - [drop countOfIndexesInRange:NSMakeRange(0, MIN(at, n))]);
        [web addObject:m];
    }
    free(map);
    s->nodes = nodes;
    s->objects = objects;
    s->webviews = web;
    s->ax_twins = (NSInteger)drop.count;
}

static void tree_add_window(NSMutableArray *windows, NSMutableArray *sources, UIWindow *w, NSString *source) {
    if (![w isKindOfClass:[UIWindow class]]) return;
    NSUInteger at = [windows indexOfObjectIdenticalTo:w];
    if (at == NSNotFound) { [windows addObject:w]; [sources addObject:[NSMutableArray arrayWithObject:source]]; }
    else if (![sources[at] containsObject:source]) [sources[at] addObject:source];
}

static void tree_into(NSMutableDictionary *result, BOOL all, double budget, long reader) {
    NSMutableArray *windows = [NSMutableArray array], *sources = [NSMutableArray array];
    for (UIScene *scene in UIApplication.sharedApplication.connectedScenes) {
        if (![scene isKindOfClass:[UIWindowScene class]]) continue;
        for (UIWindow *w in ((UIWindowScene *)scene).windows) tree_add_window(windows, sources, w, @"scene");
    }
    /* lab 4 L4-0105: the app's and UIKit's internal windows (menus, sheets and alerts UIKit presents in its own windows) are
     * walked for views on every tree read; only the non-view accessibility elements stay behind the AX runtime (axrt),
     * since without it they have no laid-out frames (canon4.12, above). */
    tree_item_names = [NSMapTable weakToStrongObjectsMapTable];
    @try {
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
        for (UIWindow *w in UIApplication.sharedApplication.windows) tree_add_window(windows, sources, w, @"application");
#pragma clang diagnostic pop
        SEL all_windows = NSSelectorFromString(@"allWindowsIncludingInternalWindows:onlyVisibleWindows:");
        if ([UIWindow respondsToSelector:all_windows]) {
            NSArray *(*send)(id, SEL, BOOL, BOOL) = (NSArray *(*)(id, SEL, BOOL, BOOL))objc_msgSend;
            for (UIWindow *w in send([UIWindow class], all_windows, YES, NO)) tree_add_window(windows, sources, w, @"uikit");
        }
    } @catch (NSException *exception) {
        result[@"windows_exception"] = exception.name ?: @"?";
    }
    NSMutableArray *order = [NSMutableArray array];
    for (NSUInteger k = 0; k < windows.count; ++k) [order addObject:@(k)];
    [order sortWithOptions:NSSortStable usingComparator:^NSComparisonResult(NSNumber *a, NSNumber *b) {
        UIWindowLevel la = ((UIWindow *)windows[a.unsignedIntegerValue]).windowLevel, lb = ((UIWindow *)windows[b.unsignedIntegerValue]).windowLevel;
        return la < lb ? NSOrderedAscending : la > lb ? NSOrderedDescending : NSOrderedSame;
    }];
    NSPointerArray *back_to_front = [NSPointerArray weakObjectsPointerArray];
    for (NSNumber *k in order) [back_to_front addPointer:(__bridge void *)windows[k.unsignedIntegerValue]];
    tree_hit_windows = back_to_front;   /* the hit pass of this read and of the "hitnodes" verbs after it (main queue only) */
    tree_state_t state = { .all = all, .nodes = [NSMutableArray array], .objects = [NSMutableArray array], .scrollers = [NSMutableArray array],
                           .label_extra_remaining = TREE_LABEL_EXTRA_BUDGET,
                           .webviews = [NSMutableArray array], .ax_parts = [NSMutableArray array],
                           .ax_slow_classes = [NSMutableSet set], .unnamed_fields = [NSMutableArray array],
                           .ax_seen = [NSMapTable mapTableWithKeyOptions:NSPointerFunctionsObjectPointerPersonality | NSPointerFunctionsStrongMemory
                                                            valueOptions:NSPointerFunctionsStrongMemory],
                           .ax_hosts = [NSMapTable mapTableWithKeyOptions:NSPointerFunctionsObjectPointerPersonality | NSPointerFunctionsStrongMemory
                                                             valueOptions:NSPointerFunctionsStrongMemory],
                           .entered = [NSHashTable hashTableWithOptions:NSHashTableObjectPointerPersonality] };
    static ax_tour_t tours[2];   /* default reads, reads of all nodes (main queue only) */
    if (tree_extended()) {
        char group[512];
        if (tree_linux_text("/proc/self/cgroup", group, sizeof(group))) ax_pressure_file(group, tree_ax_group, sizeof(tree_ax_group));
        ax_read_begin(&state.ax, &tree_ax_ops, &state, &tours[all ? 1 : 0], all, budget, reader);
    }
    NSMutableArray *summary = [NSMutableArray array];
    for (NSNumber *k in order) {
        UIWindow *w = windows[k.unsignedIntegerValue];
        CGRect screen = w.screen ? w.screen.bounds : w.frame;
        NSUInteger first = state.nodes.count;
        NSInteger scene_state = w.windowScene ? (NSInteger)w.windowScene.activationState : -9;
        /* lab 2 C96: a hosted process reports only what it shows: windows of a foreground scene (a view service keeps its
         * windows after its host dismissed the sheet; its scene then leaves the foreground) */
        BOOL hosted_skip = FROSTLINE_HOSTED_TREE && (w.hidden || scene_state == UISceneActivationStateBackground || scene_state == UISceneActivationStateUnattached);
        if (!hosted_skip) {
            tree_walk(w, screen, 0, -1, YES, &state);
            tree_name_fields(&state, first);   /* lab 4 L4-0145 */
            /* lab 2 t116: in a hosted tree, each node names its window (the CLI places a remote view controller's window); in the app's own those of
             * the windows above the first do (a selector takes the front window's match first, and nameless windows are not in the tree) */
            if (FROSTLINE_HOSTED_TREE || summary.count) for (NSUInteger j = first; j < state.nodes.count; j++) state.nodes[j][@"wi"] = @(summary.count);
        }
        NSMutableDictionary *row = [@{@"cls": @(class_getName([w class])), @"level": tree_num(w.windowLevel),
                                      @"hidden": @(w.hidden), @"key": @(w.isKeyWindow), @"scene": @(w.windowScene != nil),
                                      @"alpha": tree_num(w.alpha), @"source": sources[k.unsignedIntegerValue],
                                      @"f": @[tree_num(w.frame.origin.x), tree_num(w.frame.origin.y), tree_num(w.frame.size.width), tree_num(w.frame.size.height)],
                                      @"nodes": @(state.nodes.count - first), @"scene_state": @(scene_state)} mutableCopy];
        if (w.rootViewController) row[@"root"] = @(class_getName([w.rootViewController class]));
        if (FROSTLINE_HOSTED_TREE && [w respondsToSelector:NSSelectorFromString(@"_contextId")])   /* lab 2 t116 */
            row[@"ctx"] = @(((uint32_t (*)(id, SEL))objc_msgSend)(w, NSSelectorFromString(@"_contextId")));
        [summary addObject:row];
    }
    /* soak 11-25 (B18): when the first pass was cut, the frontmost layer (a sheet, an alert, a window above the app's) is the part
     * the bottom-up walk would have reached last: walk what is left of it with the extra allowance. */
    BOOL base_cut = TREE_FULL(&state);
    NSUInteger front_nodes = 0;
    if (base_cut) {
        state.node_cap = TREE_MAX_NODES + TREE_FRONT_NODES;
        state.visit_cap = TREE_MAX_VISITS + TREE_FRONT_VISITS;
        state.scan_cap = TREE_MAX_SCANNED + TREE_FRONT_SCANNED;
        NSUInteger front_from = state.nodes.count;
        NSUInteger index = 0;
        for (NSNumber *k in order) {
            UIWindow *w = windows[k.unsignedIntegerValue];
            CGRect screen = w.screen ? w.screen.bounds : w.frame;
            NSInteger scene_state = w.windowScene ? (NSInteger)w.windowScene.activationState : -9;
            BOOL hosted_skip = FROSTLINE_HOSTED_TREE && (w.hidden || scene_state == UISceneActivationStateBackground || scene_state == UISceneActivationStateUnattached);
            NSUInteger first = state.nodes.count;
            if (!hosted_skip && !w.hidden) {
                if ([state.entered containsObject:w]) tree_walk_front(w, screen, &state);
                else tree_walk(w, screen, 0, -1, YES, &state);   /* a window the cut never reached */
                tree_name_fields(&state, first);
                if (FROSTLINE_HOSTED_TREE || index) for (NSUInteger j = first; j < state.nodes.count; j++) state.nodes[j][@"wi"] = @(index);
            }
            if (index < summary.count && state.nodes.count > first)
                summary[index][@"nodes"] = @([summary[index][@"nodes"] unsignedIntegerValue] + (state.nodes.count - first));
            ++index;
        }
        front_nodes = state.nodes.count - front_from;
    }
    if (tree_extended()) ax_read_end(&state.ax);
    if (!all) tree_drop_twins(&state);   /* lab 4 L4-0150 */
    if (tree_hit_request) {   /* lab 2 t115: "tree ... hit" (ui-tree --hit); otherwise verb "hitnodes" for the nodes a selector needs */
        CFAbsoluteTime hit0 = CFAbsoluteTimeGetCurrent();
        state.unhittable = tree_hit_nodes(state.nodes, state.objects, state.ax_hosts, nil);
        result[@"hit_ms"] = @((NSInteger)llround((CFAbsoluteTimeGetCurrent() - hit0) * 1000.0));
    }
    result[@"status"] = @"ok";
    result[@"windows"] = summary;
    result[@"nodes"] = state.nodes;
    result[@"visited"] = @(state.visited);
    if (state.pruned) result[@"pruned"] = @(state.pruned);   /* soak 11-25 (B18): skipped without being visited */
    result[@"ax_nodes"] = @(state.ax_nodes);
    result[@"ax_containers"] = @(state.ax_containers);
    result[@"ax_ms"] = @((NSInteger)llround(state.ax.real * 1000.0));
    if (state.ax.held >= 0.001) result[@"ax_held_ms"] = @((NSInteger)llround(state.ax.held * 1000.0));
    if (state.ax.left_out) result[@"ax_retry_ms"] = @((NSInteger)llround(state.ax.retry * 1000.0));   /* 0: at once */
    if (state.ax_banded) { result[@"ax_banded"] = @(state.ax_banded); result[@"ax_band_skipped"] = @(state.ax_band_skipped); }   /* perf(ax) */
    if (state.ax_band_fallback) result[@"ax_band_fallback"] = @(state.ax_band_fallback);
    if (state.scrollers.count) result[@"scrollers"] = state.scrollers;   /* perf(ax): for tap-label --scroll */
    if (state.ax.left_out) result[@"ax_skipped"] = @(state.ax.left_out);
    if (state.ax_dups) result[@"ax_dups"] = @(state.ax_dups);        /* lab 4 L4-0150 */
    if (state.unhittable) result[@"unhittable"] = @(state.unhittable);   /* lab 2 t115 */
    if (state.ax_twins) result[@"axhidden_twins"] = @(state.ax_twins);
    if (state.ax.stopped) result[@"ax_budget_hit"] = @YES;   /* there was no time for the rest of the screen */
    if (state.ax.rest) result[@"ax_rest"] = @YES;   /* this is that rest, for the reader who asked for it, and not a screen */
    if (state.ax_slow_classes.count) result[@"ax_slow"] = [[state.ax_slow_classes allObjects] sortedArrayUsingSelector:@selector(compare:)];
    result[@"extended"] = @(tree_extended());
    result[@"ax"] = ax_runtime_report();
    result[@"truncated"] = @(base_cut || TREE_FULL(&state));
    if (base_cut) {   /* soak 11-25 (B18): what was cut, and what was kept instead */
        result[@"cap_nodes"] = @(TREE_MAX_NODES);
        result[@"cap_visited"] = @(TREE_MAX_VISITS);
        result[@"frontmost_nodes"] = @(front_nodes);
    }
    tree_last_objects = state.objects;   /* kept until the next tree read (main queue only) */
    tree_last_nodes = state.nodes;       /* lab 2 t115 */
    tree_last_ax_hosts = state.ax_hosts;
    tree_last_at = CFAbsoluteTimeGetCurrent();
    tree_last_webviews = state.webviews;
}

/* lab 4 L4-0109: web content in the tree, for any WKWebView, without the AX runtime.
 * On iOS the web view's accessibility lives in the WebContent process behind an AXRemoteElement, which the app process cannot
 * walk (lab 4 turn 25 probe: 0 children with axrt, nothing without). WebKit's own public script API reaches the same DOM from
 * the app process: after the view walk, every visible WKWebView runs one read-only script (WEB_TREE_JS) through
 * -evaluateJavaScript:inFrame:inContentWorld:completionHandler: in a private content world ("frostline-ui-tree"), so page
 * scripts neither see nor can change it. The script reports, for the visible viewport, the elements an agent reads or taps:
 *  - interactive: a[href], button, input, select, textarea, summary, ARIA widget roles, onclick, tabindex >= 0, editable roots,
 *    and the outermost cursor:pointer element (framework buttons: Ionic, React DOM), with an accessible name computed like
 *    the AX tree's (aria-label, aria-labelledby, alt, <label>, placeholder, value, text, title; a shadow DOM element without
 *    one takes its host's);
 *  - lab 4 L4-0145: container roles (dialog, alertdialog, group, region, landmarks, lists, menus, ...) are never one
 *    interactive leaf, and a tabindex focus container with a control inside is a container: MEASURED Panda Nap's Google UMP
 *    consent page (div role="dialog") was one button node "Our app wants to stay free for you" and its "Continue" was hidden;
 *  - text: elements with their own text (headings marked), not inside an interactive element;
 *  - open shadow roots and same-origin iframes are walked by the script itself; elements are hit tested (elementFromPoint at the
 *    centre, then four more points), so an element under an overlay is reported vis:false, occluded:true and never tapped;
 *  - DJ friction B19: a CROSS-ORIGIN iframe has no contentDocument for page script (Stripe's hosted 3DS page is a shell whose whole
 *    UI is one such frame: its COMPLETE and FAIL buttons were on screen and not in the tree). The script lists each visible one
 *    in "xf" (resolved src, the parent node, the frame's content origin and visible rect in viewport px). After the main reply the
 *    view's frame tree (-[WKWebView _frames:], _WKFrameTreeNode) is matched to that list by URL (what is left pairs in document
 *    order when the counts agree) and the same script runs inside each frame (evaluateJavaScript:inFrame:) with window.__flx set to
 *    the frame's offset and clip, so every rect is already in the main frame's viewport space. Depth 2, 8 frames, the same budget.
 *    A frame is listed only when it is visible (visibility, pointer-events) and the parent document hits the iframe element itself
 *    at one of five points of its visible rect (a hidden, click-through or covered frame is not walked: its buttons would be
 *    reported tappable and the tap would land on what is above). The frame's name and size travel in __flx and the script returns
 *    {error:'frame-mismatch'} and no nodes when it runs in another frame (two frames with one src can swap in the frame tree).
 *    Inputs whose autocomplete is cc-* or one-time-code are masked like passwords (bullets plus the keyed hash): a hosted card
 *    field is cross-origin on purpose and its value must not reach the tree. Summary: cross_origin_frames, frames_truncated.
 * Rects come back in document CSS px and are mapped to screen points through the WKContentView (the scroll view's content
 * view, whose bounds are document coordinates), so zoom, scroll and insets follow UIKit's own transform. Nodes carry
 * cls "WKWebElement", hosted "web", web true, tag (and role / href); they are spliced right after the WKWebView's own subtree
 * with parent indices renumbered, so `tap-label` sees them in z-order. `activate` on one declines (NSNull): the caller taps c.
 * Budget: FROSTLINE_WEB_TREE_MS (default 1500 ms) for all web views together; a page that does not answer in time leaves the
 * tree as it was, with web[k].status "timeout". One script per web view is in flight at a time: while it has not answered
 * (MEASURED lab 4 turn 26: DuckDuckGo's EnhancedSecurity WebContent process painted its page, then answered no script for
 * ~60 s), later reads skip that view at once (status "busy") instead of waiting out the budget again; after 10 s a new
 * script is sent. Argument "noweb" skips it. */
/* DJ friction B19 review (#1629): the one rule for "this web input holds a secret", shared by the tree walker and by `type`'s read of
 * the focused field (WEB_FOCUS_JS), so the two cannot disagree. A field is secure when it is type=password, its autocomplete token
 * is cc-* or one-time-code, or its name/id (camelCase split first) names a card number, expiry, security code or a pan:
 *  - SECL, long tokens, no leading boundary (cardcvc, x_card_code, billingCardNumber, creditcardnumber, ccexp, cc_cid, card.number,
 *    cardnumber1, cardexpirymonth): card/cc/creditcard + a part, then digits, then no letter (so cardholder, card-name, discount-code
 *    stay readable);
 *  - SECS, short tokens, whole-token only (csc, cvc, cvv, ccv, cvn, cid, pan, security code);
 *  - SECX, a bare expiry (exp, expiry, expiration, exp-date, exp_month): masked only when another field of the same form (the document
 *    when the input has no form) is a card field, so passport_expiry, license_expiry and token_expiry stay readable. */
#define WEB_SECURE_DEFS \
"var SEC=/(^|\\s)(cc-[a-z-]+|one-time-code)(\\s|$)/i;" \
"var SECL=/(card[-_. :]?(number|num|no|code|cvc|cvv2?|csc|exp(iry|iration)?([-_. :]?(date|month|year|mm|yy|yyyy))?|month|year)|cc[-_. :]?(num|number|exp|month|year|csc|cvc|cvv|cid)|credit[-_. :]?card([-_. :]?(number|num))?)\\d*(?![a-z])/i;" \
"var SECS=/(^|[^a-z0-9])(csc|cvc2?|cvv2?|ccv|cvn|cid|pan|security[-_. :]?code)([^a-z0-9]|$)/i;" \
"var SECX=/(^|[^a-z0-9])exp(iry|iration)?([-_. :]?(date|month|year|mm|yy|yyyy))?\\d*([^a-z0-9]|$)/i;" \
"function sname(e){var s=String(e.getAttribute('name')||'')+' '+String(e.id||'');return s.replace(/([a-z0-9])([A-Z])/g,'$1_$2');}" \
"function sstrong(e){var s=sname(e);return SECL.test(s)||SECS.test(s);}" \
"function scard(e){var f=e.form||(e.closest?e.closest('form'):null),l=f?f.querySelectorAll('input,textarea'):(e.ownerDocument||document).querySelectorAll('input,textarea');for(var i=0;i<l.length&&i<200;i++){var o=l[i];if(o!==e&&(SEC.test(o.getAttribute('autocomplete')||'')||sstrong(o)))return true;}return false;}" \
"function secn(e){if(sstrong(e))return true;return SECX.test(sname(e))&&scard(e);}" \
"function websecure(e){return (e.tagName==='INPUT'&&/^password$/i.test(e.type))||SEC.test(e.getAttribute('autocomplete')||'')||secn(e);}"

static NSString *const WEB_TREE_JS =
@"(function(){var T0=Date.now(),MAXN=600,MAXV=25000,out=[],visited=0,trunc=false;"
"var vv=window.visualViewport,VX0=vv?vv.offsetLeft:0,VY0=vv?vv.offsetTop:0,VX1=VX0+(vv?vv.width:innerWidth),VY1=VY0+(vv?vv.height:innerHeight);"
"var LX=vv?vv.pageLeft-vv.offsetLeft:scrollX,LY=vv?vv.pageTop-vv.offsetTop:scrollY;"
"var XF=[],XN=0,FX=window.__flx;if(FX){VX0=FX.v[0];VY0=FX.v[1];VX1=FX.v[2];VY1=FX.v[3];LX=FX.l[0];LY=FX.l[1];}"
WEB_SECURE_DEFS
"if(FX&&FX.w!==undefined&&((FX.nm&&String(window.name).slice(0,120)!==FX.nm)||Math.abs(innerWidth-FX.w)>1||Math.abs(innerHeight-FX.h)>1)){"
" return JSON.stringify({error:'frame-mismatch',nodes:[],url:String(location.href).slice(0,300)});}"
"var CONT={dialog:1,alertdialog:1,group:1,region:1,main:1,navigation:1,banner:1,contentinfo:1,complementary:1,form:1,document:1,application:1,article:1,feed:1,list:1,listbox:1,grid:1,table:1,tablist:1,toolbar:1,menu:1,menubar:1,radiogroup:1,tree:1,treegrid:1};"
"var CTL='a[href],button,input:not([type=hidden]),select,textarea,[role=button],[role=link],[role=checkbox],[role=radio],[role=switch],[role=tab],[role=menuitem],[role=option]';"
"var ROLES={button:1,link:1,tab:1,menuitem:1,menuitemcheckbox:1,menuitemradio:1,checkbox:1,radio:1,'switch':1,option:1,treeitem:1,combobox:1,searchbox:1,textbox:1,slider:1,spinbutton:1};"
"var BLK={P:1,LI:1,TR:1,TABLE:1,TBODY:1,SECTION:1,ARTICLE:1,UL:1,OL:1,DL:1,FIGURE:1,BLOCKQUOTE:1,PRE:1,H1:1,H2:1,H3:1,H4:1,H5:1,H6:1,IMG:1};"
"var SKIP={SCRIPT:1,STYLE:1,NOSCRIPT:1,TEMPLATE:1,HEAD:1,META:1,LINK:1,TITLE:1,svg:1,SVG:1};"
"function nz(s){return s==null?'':String(s).replace(/\\s+/g,' ').trim();}"
"function cl(s){return s.length>240?s.slice(0,240):s;}"
"function tx(e){try{return nz(e.innerText!==undefined?e.innerText:e.textContent);}catch(x){return '';}}"
"function ids(e,a){var v=nz(e.getAttribute(a));if(!v)return '';var r=e.getRootNode(),s=[];v.split(' ').forEach(function(i){var t=r.getElementById?r.getElementById(i):document.getElementById(i);if(t)s.push(tx(t));});return nz(s.join(' '));}"
"function deepnm(e,dp){if(dp>6)return '';var K=kids(e);for(var j=0;j<K.length;j++){var c=K[j],v=nz(c.getAttribute('aria-label')||(c.tagName==='IMG'?c.getAttribute('alt'):''));"
" if(v&&c.getAttribute('aria-hidden')!=='true')return v;v=deepnm(c,dp+1);if(v)return v;}return '';}"
"function icon(e,dp){if(dp>6)return '';var K=kids(e);for(var j=0;j<K.length;j++){var c=K[j],t=c.tagName,v=(t!=='INPUT'&&t!=='SELECT'&&t!=='TEXTAREA'&&t!=='BUTTON'&&t!=='META')?nz(c.getAttribute('name')||c.getAttribute('icon')):'';"
" if(v&&v.length<=60)return v.replace(/[-_]+/g,' ');v=icon(c,dp+1);if(v)return v;}return '';}"
"function lab(e){return e.labels&&e.labels.length?tx(e.labels[0]):'';}"
"function nm(e,t,deep){var n=nz(e.getAttribute('aria-label'));if(n)return n;n=ids(e,'aria-labelledby');if(n)return n;"
" if(t==='IMG'||t==='AREA')return nz(e.getAttribute('alt'))||nz(e.getAttribute('title'));"
" if(t==='INPUT'){var y=(e.type||'').toLowerCase();if(y==='button'||y==='submit'||y==='reset')return nz(e.value)||(y==='submit'?'Submit':y==='reset'?'Reset':'');"
"  if(y==='image')return nz(e.alt)||nz(e.value);return lab(e)||nz(e.getAttribute('placeholder'))||nz(e.getAttribute('title'));}"
" if(t==='TEXTAREA'||t==='SELECT')return lab(e)||nz(e.getAttribute('placeholder'))||nz(e.getAttribute('title'));"
" n=tx(e);if(n)return n;"
" n=deepnm(e,0);if(n)return n;"
" n=nz(e.getAttribute('title'));if(n)return n;"
" var h=deep&&e.getRootNode&&e.getRootNode().host;return h?nm(h,h.tagName,false):'';}"
"function up(e){return e.assignedSlot||e.parentElement||(e.parentNode&&e.parentNode.host)||null;}"
"function inter(e,t,st){if(t==='A'&&e.hasAttribute('href'))return true;"
" if(t==='BUTTON'||t==='SELECT'||t==='TEXTAREA'||t==='SUMMARY'||t==='OPTION')return true;"
" if(t==='INPUT')return (e.type||'').toLowerCase()!=='hidden';"
" var ro=(e.getAttribute('role')||'').toLowerCase();if(CONT[ro])return false;if(ROLES[ro])return true;"
" if(e.hasAttribute('onclick')||typeof e.onclick==='function')return true;"
" if(e.isContentEditable){var pe=up(e);if(!pe||!pe.isContentEditable)return true;}"
" var ti=e.getAttribute('tabindex');if(ti!==null&&ti!==''&&+ti>=0){try{return !e.querySelector(CTL);}catch(x){return true;}}"
" if(st.cursor==='pointer'){var p=up(e);if(!p)return true;try{return getComputedStyle(p).cursor!=='pointer';}catch(x){return true;}}return false;}"
"function slotted(c){var a=c.assignedNodes?c.assignedNodes({flatten:true}):[];return a.length?a:Array.prototype.slice.call(c.childNodes);}"
"function own(e){var s='',L=(e.shadowRoot||e).childNodes;for(var k=0;k<L.length;k++){var c=L[k];if(c.nodeType===3)s+=c.nodeValue;"
" else if(c.tagName==='SLOT'){var a=slotted(c);for(var j=0;j<a.length;j++)if(a[j].nodeType===3)s+=a[j].nodeValue;}}return nz(s);}"
"function kids(e){if(e.tagName==='SLOT'){var a=slotted(e),o=[];for(var j=0;j<a.length;j++)if(a[j].nodeType===1)o.push(a[j]);return o;}"
" return Array.prototype.slice.call((e.shadowRoot||e).children);}"
"function cont(a,b){for(var k=0;b&&k<200;k++){if(b===a)return true;b=b.assignedSlot||b.parentNode||b.host;}return false;}"
"function hit(e,RS,dx,dy,doc,own){var r=e.getRootNode(),f=r.elementFromPoint?r:doc,P=[[.5,.5],[.25,.5],[.75,.5],[.5,.25],[.5,.75]];"
" for(var q=0;q<RS.length;q++){var x0=RS[q][0],y0=RS[q][1],w=RS[q][2],h=RS[q][3];"
"  for(var k=0;k<(RS.length>1?1:P.length);k++){var x=x0+w*P[k][0],y=y0+h*P[k][1],t=f.elementFromPoint(x-dx,y-dy);if(t&&(own?t===e:(cont(e,t)||cont(t,e)&&t!==doc.documentElement&&t!==doc.body)))return [x,y];}}return null;}"
"function vis1(x,y,w,h){var ix=Math.max(x,VX0),iy=Math.max(y,VY0),iw=Math.min(x+w,VX1)-ix,ih=Math.min(y+h,VY1)-iy;return iw>=1&&ih>=1?[ix,iy,iw,ih]:null;}"
"function boxes(e,st,x,y,w,h,dx,dy){var o=[],R=st.display==='inline'?e.getClientRects():null;"
" if(R&&R.length>1){for(var k=0;k<R.length&&k<8;k++){var v=vis1(R[k].left+dx,R[k].top+dy,R[k].width,R[k].height);if(v)o.push(v);}o.sort(function(a,b){return b[2]*b[3]-a[2]*a[3];});}"
" if(!o.length){var v2=vis1(x,y,w,h);if(v2)o.push(v2);}return o;}"
"var INL={A:1,B:1,I:1,EM:1,STRONG:1,SPAN:1,SUP:1,SUB:1,CODE:1,SMALL:1,ABBR:1,CITE:1,Q:1,MARK:1,S:1,U:1,BR:1,IMG:1,KBD:1,TIME:1,LABEL:1,WBR:1,FONT:1,BDI:1,BDO:1,DFN:1,VAR:1,SAMP:1,DATA:1};"
"var LMR={main:'main',navigation:'navigation',banner:'banner',contentinfo:'content information',complementary:'complementary',search:'search'};"
"function scoped(e){for(var p=up(e),k=0;p&&k<80;p=up(p),k++){var r=((p.getAttribute&&p.getAttribute('role'))||'').toLowerCase();"
" if(/^(MAIN|NAV|ARTICLE|ASIDE|SECTION)$/.test(p.tagName)||/^(main|navigation|article|complementary|region)$/.test(r))return true;}return false;}"
"function land(e,t){var ro=(e.getAttribute('role')||'').toLowerCase(),d=LMR[ro]||null;"
" if(!ro){if(t==='MAIN')d='main';else if(t==='NAV')d='navigation';else if(t==='ASIDE')d='complementary';"
"  else if(t==='HEADER')d=scoped(e)?'section header':'banner';else if(t==='FOOTER')d=scoped(e)?'section footer':'content information';}"
" if(!d)return null;return {d:d,n:nz(e.getAttribute('aria-label'))||ids(e,'aria-labelledby')||d};}"
"function inl(e){for(var c=e.firstElementChild;c;c=c.nextElementSibling)if(!INL[c.tagName])return false;return !e.shadowRoot;}"
"function walk(e,par,dx,dy,doc,fl,depth){if(++visited>MAXV){trunc=true;return;}if(out.length>=MAXN){trunc=true;return;}"
" var t=e.tagName;if(!t||SKIP[t])return;var r=e.getBoundingClientRect(),x=r.left+dx,y=r.top+dy,w=r.width,h=r.height;"
" var on=w>=1&&h>=1&&x<VX1&&y<VY1&&x+w>VX0&&y+h>VY0;var me=par,st=null;if(!on&&w>=1&&h>=1&&BLK[t])return;"
" if(on||w<1||h<1){st=getComputedStyle(e);if(st.display==='none'||+st.opacity<0.05)return;}"
" if(on&&st.visibility!=='hidden'){var I=inter(e,t,st),n=null,k=null;"
"  if(I&&w*h>0.4*(VX1-VX0)*(VY1-VY0)&&e.childElementCount>0&&t!=='BUTTON'&&t!=='A')I=false;"
"  var nf=null,full=false;if(I&&!(fl&1)){n=cl(nm(e,t,true));k='i';if(!n){n=icon(e,0)||(e.getRootNode().host?icon(e.getRootNode().host,0):'');if(n)nf='icon';}}"
"  else if(!I&&!fl){var o=own(e);if(o){full=e.firstElementChild&&inl(e);n=cl(full?tx(e)||o:o);k='t';}}"
"  if(k){var B=boxes(e,st,x,y,w,h,dx,dy);if(!B.length)B=[[x,y,w,h]];"
"   var c=st.pointerEvents==='none'?[B[0][0]+B[0][2]/2,B[0][1]+B[0][3]/2]:hit(e,B,dx,dy,doc);"
"   var d={p:par,tag:t.toLowerCase(),f:[x+LX,y+LY,w,h],vis:!!c};if(c)d.c=[c[0]+LX,c[1]+LY];else d.occluded=true;"
"   if(n)d.label=n;if(nf)d.name_from=nf;if(k==='i'){d.button=true;if(t==='A'){d.link=true;var hr=e.getAttribute('href');if(hr)d.href=cl(hr);}}else d.statictext=true;"
"   var ro=e.getAttribute('role');if(ro)d.role=ro;if(/^H[1-6]$/.test(t)||ro==='heading')d.header=true;"
"   if(t==='INPUT'||t==='TEXTAREA'||e.isContentEditable&&k==='i'){d.field=true;if(websecure(e)){d.secure=true;d.value=String(e.value||'');}"
"    else if(t!=='INPUT'||!/^(button|submit|reset|checkbox|radio)$/i.test(e.type))d.value=cl(nz(e.value||''));}"
"   if(e.getAttribute('aria-disabled')==='true'||e.disabled)d.disabled=true;var tid=e.getAttribute('data-testid')||e.id;if(tid&&k==='i')d.id=cl(tid);"
"   me=out.length;out.push(d);if(k==='i')fl|=1;else if(full)fl|=2;}"
"  else if(!fl){var L=land(e,t);if(L){var LB=boxes(e,st,x,y,w,h,dx,dy);if(!LB.length)LB=[[x,y,w,h]];var lc=hit(e,LB,dx,dy,doc);"
"   var ld={p:par,tag:t.toLowerCase(),f:[x+LX,y+LY,w,h],vis:!!lc,label:cl(L.n),role:L.d,landmark:true};if(lc)ld.c=[lc[0]+LX,lc[1]+LY];else ld.occluded=true;"
"   me=out.length;out.push(ld);}}}"
" if(t==='IFRAME'||t==='FRAME'){var cd=null;try{cd=e.contentDocument;}catch(z){}"
"  if(cd&&cd.documentElement){try{walk(cd.documentElement,me,x+e.clientLeft,y+e.clientTop,cd,fl,depth+1);}catch(z){}}"
"  else if(on&&st&&st.visibility!=='hidden'&&st.pointerEvents!=='none'&&(!FX||FX.n<2)){var ix=x+e.clientLeft,iy=y+e.clientTop,iv=vis1(ix,iy,e.clientWidth,e.clientHeight);"
"   if(iv&&hit(e,[iv],dx,dy,doc,1)){XN++;if(XF.length<8)XF.push({s:String(e.src||e.getAttribute('src')||'').slice(0,500),p:me,d:[ix,iy],v:iv,"
"    nm:String(e.name||e.getAttribute('name')||'').slice(0,120),w:e.clientWidth,h:e.clientHeight});}}return;}"
" var K=kids(e);for(var j=0;j<K.length;j++)walk(K[j],me,dx,dy,doc,fl,depth+1);}"
"try{if(document.documentElement)walk(document.documentElement,-1,FX?FX.d[0]:0,FX?FX.d[1]:0,document,false,0);}catch(z){return JSON.stringify({error:String(z),nodes:out});}"
"return JSON.stringify({nodes:out,visited:visited,truncated:trunc,ms:Date.now()-T0,url:String(location.href).slice(0,300),title:String(document.title||'').slice(0,120),"
"vv:[VX0,VY0,VX1-VX0,VY1-VY0,LX,LY,vv?vv.scale:1],xf:XF,xn:XN});})()";

static UIView *web_content_view(UIView *web) {
    UIScrollView *scroll = nil;
    @try { scroll = [web valueForKey:@"scrollView"]; } @catch (NSException *x) { (void)x; }
    Class content = NSClassFromString(@"WKContentView");
    for (UIView *sub in scroll.subviews) if (content && [sub isKindOfClass:content]) return sub;
    return nil;
}

/* DJ friction B19 review (#1629): what `type` and `query` know about the focused web input. The responder is WebKit's content view,
 * whose native trait says "secure" only for type=password, so a field the tree masks by name, id or cc-* autocomplete would show its
 * digits in the result (before/after). The same script rule (WEB_SECURE_DEFS) is asked about document.activeElement (through open
 * shadow roots and same-origin frames; a cross-origin frame is asked in its own frame through the frame tree, where document.hasFocus()
 * picks the focused one). Only a proved plain field is plain: no focused input, a script error, no frame API, no answer within the
 * budget, or two answers that disagree all count as secure (fail closed). */
static NSString *const WEB_FOCUS_JS =
@"(function(){" WEB_SECURE_DEFS
"var e=document.activeElement,g=0,h=document.hasFocus();"
"while(e&&g++<8){if(e.shadowRoot&&e.shadowRoot.activeElement){e=e.shadowRoot.activeElement;continue;}"
" if(e.tagName==='IFRAME'||e.tagName==='FRAME'){try{var d=e.contentDocument;if(d&&d.activeElement){e=d.activeElement;continue;}}catch(z){}return JSON.stringify({r:'frame',h:h});}break;}"
"if(!e)return JSON.stringify({r:'unknown',h:h});var t=e.tagName;"
"if(t!=='INPUT'&&t!=='TEXTAREA'&&!e.isContentEditable)return JSON.stringify({r:'unknown',h:h});"
"return JSON.stringify({r:websecure(e)?'secure':'plain',h:h});})()";

static NSArray *web_child_frames(id node);

static UIView *ti_web_view_of(UIView *content) {
    Class wk = NSClassFromString(@"WKWebView");
    for (UIView *v = content.superview; v && wk; v = v.superview) if ([v isKindOfClass:wk]) return v;
    return nil;
}

static void web_collect_frames(id node, NSInteger depth, NSMutableArray *out) {
    for (id k in web_child_frames(node)) {
        if (out.count >= 8) return;
        [out addObject:k];
        if (depth < 2) web_collect_frames(k, depth + 1, out);
    }
}

/* done(YES) = secure or unknown, done(NO) = proved plain; called once, on the main queue */
static void web_focus_secure(UIView *content, void (^done)(BOOL secure)) {
    UIView *web = ti_web_view_of(content);
    Class worlds = NSClassFromString(@"WKContentWorld");
    SEL eval = NSSelectorFromString(@"evaluateJavaScript:inFrame:inContentWorld:completionHandler:"), named = NSSelectorFromString(@"worldWithName:");
    SEL framesSel = NSSelectorFromString(@"_frames:");
    id world = nil;
    @try { world = [worlds respondsToSelector:named] ? ((id (*)(id, SEL, id))objc_msgSend)(worlds, named, @"frostline-ui-tree") : nil; }
    @catch (NSException *x) { (void)x; }
    if (!web || !world || ![web respondsToSelector:eval]) { done(YES); return; }
    __block BOOL finished = NO;
    void (^finish)(BOOL) = ^(BOOL secure) { if (finished) return; finished = YES; done(secure); };
    const char *budget_env = getenv("FROSTLINE_WEB_TREE_MS");
    double budget = budget_env && atof(budget_env) > 0 ? atof(budget_env) : 1500.0;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(budget * NSEC_PER_MSEC)), dispatch_get_main_queue(), ^{ finish(YES); });
    NSDictionary *(^parse)(id, NSError *) = ^NSDictionary *(id value, NSError *error) {
        if (error || ![value isKindOfClass:[NSString class]]) return nil;
        id r = [NSJSONSerialization JSONObjectWithData:[(NSString *)value dataUsingEncoding:NSUTF8StringEncoding] options:0 error:NULL];
        return [r isKindOfClass:[NSDictionary class]] ? r : nil;
    };
    void (^main_done)(id, NSError *) = ^(id value, NSError *error) {
        NSDictionary *r = parse(value, error);
        NSString *what = [r[@"r"] isKindOfClass:[NSString class]] ? r[@"r"] : @"";
        if ([what isEqualToString:@"plain"]) { finish(NO); return; }
        if (![what isEqualToString:@"frame"] || ![web respondsToSelector:framesSel]) { finish(YES); return; }
        void (^got)(id) = ^(id root) {
            NSMutableArray *frames = [NSMutableArray array];
            web_collect_frames(root, 0, frames);
            if (!frames.count) { finish(YES); return; }
            __block NSInteger pending = (NSInteger)frames.count;
            __block int plain = 0, other = 0;   /* focused frames that answered plain; focused frames that answered anything else */
            for (id frame in frames) {
                id info = nil;
                @try { info = [frame valueForKey:@"info"]; } @catch (NSException *x) { (void)x; }
                void (^one)(id, NSError *) = ^(id v, NSError *err) {
                    NSDictionary *fr = parse(v, err);
                    if ([fr[@"h"] boolValue]) {   /* only the frame that has focus speaks */
                        NSString *w = [fr[@"r"] isKindOfClass:[NSString class]] ? fr[@"r"] : @"";
                        if ([w isEqualToString:@"plain"]) ++plain; else if ([w isEqualToString:@"secure"]) ++other;
                    }
                    if (--pending == 0) finish(!(plain == 1 && other == 0));
                };
                if (!info) { if (--pending == 0) finish(!(plain == 1 && other == 0)); continue; }
                @try { ((void (*)(id, SEL, id, id, id, id))objc_msgSend)(web, eval, WEB_FOCUS_JS, info, world, one); }
                @catch (NSException *x) { (void)x; if (--pending == 0) finish(!(plain == 1 && other == 0)); }
            }
        };
        @try { ((void (*)(id, SEL, id))objc_msgSend)(web, framesSel, got); } @catch (NSException *x) { (void)x; finish(YES); }
    };
    @try { ((void (*)(id, SEL, id, id, id, id))objc_msgSend)(web, eval, WEB_FOCUS_JS, nil, world, main_done); }
    @catch (NSException *x) { (void)x; finish(YES); }
}

/* document CSS px -> screen points through the content view (falls back to the visible viewport scaled onto the view) */
static CGRect web_map(UIView *web, UIView *content, NSArray *vvp, CGRect r) {
    CGRect out;
    if (content) {
        out = [content convertRect:r toView:nil];
    } else {
        double vx = [vvp[0] doubleValue] + [vvp[4] doubleValue], vy = [vvp[1] doubleValue] + [vvp[5] doubleValue], vw = [vvp[2] doubleValue];
        double k = vw > 0 ? web.bounds.size.width / vw : 1;
        out = [web convertRect:CGRectMake((r.origin.x - vx) * k, (r.origin.y - vy) * k, r.size.width * k, r.size.height * k) toView:nil];
    }
    UIWindow *w = web.window;
    if (w) out = CGRectOffset(out, w.frame.origin.x, w.frame.origin.y);
    return tree_rect_ok(out) ? out : CGRectZero;
}

static NSArray *web_nodes_from(NSDictionary *rec, NSDictionary *reply, NSMutableDictionary *summary) {
    UIView *web = rec[@"view"];
    UIView *content = web_content_view(web);
    CGRect clip = [rec[@"clip"] CGRectValue];
    NSArray *vvp = [reply[@"vv"] isKindOfClass:[NSArray class]] && [reply[@"vv"] count] >= 7 ? reply[@"vv"] : @[@0, @0, @1, @1, @0, @0, @1];
    NSInteger depth = [rec[@"depth"] integerValue] + 1, visible = 0;
    NSMutableArray *nodes = [NSMutableArray array];
    for (NSDictionary *d in reply[@"nodes"]) {
        if (![d isKindOfClass:[NSDictionary class]]) continue;
        NSArray *f = d[@"f"];
        if (![f isKindOfClass:[NSArray class]] || f.count < 4) continue;
        CGRect r = web_map(web, content, vvp, CGRectMake([f[0] doubleValue], [f[1] doubleValue], [f[2] doubleValue], [f[3] doubleValue]));
        CGRect seen = CGRectIntersection(r, clip);
        BOOL onscreen = [d[@"vis"] boolValue] && !CGRectIsNull(seen) && seen.size.width >= 1 && seen.size.height >= 1;
        NSMutableDictionary *n = [NSMutableDictionary dictionary];
        n[@"lp"] = d[@"p"] ?: @(-1);
        n[@"d"] = @(depth);
        n[@"cls"] = @"WKWebElement";
        n[@"f"] = @[tree_num(r.origin.x), tree_num(r.origin.y), tree_num(r.size.width), tree_num(r.size.height)];
        if (onscreen) {
            CGPoint c = CGPointMake(CGRectGetMidX(seen), CGRectGetMidY(seen));
            NSArray *jc = d[@"c"];
            if ([jc isKindOfClass:[NSArray class]] && jc.count >= 2) {
                CGRect p = web_map(web, content, vvp, CGRectMake([jc[0] doubleValue], [jc[1] doubleValue], 0, 0));
                if (CGRectContainsPoint(seen, p.origin)) c = p.origin;
            }
            n[@"c"] = @[tree_num(c.x), tree_num(c.y)];
            ++visible;
        }
        n[@"vis"] = @(onscreen);
        n[@"hosted"] = @"web";
        n[@"web"] = @YES;
        for (NSString *k in @[@"tag", @"label", @"name_from", @"value", @"id", @"role", @"href", @"button", @"link", @"header", @"statictext",
                              @"field", @"disabled", @"occluded", @"landmark"])
            if (d[k]) n[k] = d[k];
        /* lab 4 L4-0175: a web password input's value came back as its text (an <input type=password> gives it to script); the
         * tree shows bullets like a native secure field, plus the keyed hash for `type`'s check. Its text stops here. */
        if ([d[@"secure"] boolValue]) {
            NSString *t = [d[@"value"] isKindOfClass:[NSString class]] ? d[@"value"] : @"";
            n[@"secure"] = @YES;
            [n removeObjectForKey:@"value"];
            NSString *b = secure_bullets(t.length), *h = t.length ? secure_value_hash(t) : nil;
            if (b) n[@"value"] = b;
            if (h) n[@"vh"] = h;
        }
        [nodes addObject:n];
    }
    summary[@"nodes"] = @(nodes.count);
    summary[@"visible"] = @(visible);
    summary[@"mapped"] = content ? @"content-view" : @"viewport-scale";
    return nodes;
}

/* splice: each web view's nodes right after its subtree (rec "at"), every index and parent renumbered */
static void web_splice(NSMutableDictionary *result, NSArray *recs, NSArray *lists, NSArray *oldObjects) {
    NSArray *old = result[@"nodes"];
    NSMutableArray *order = [NSMutableArray array];
    for (NSUInteger k = 0; k < recs.count; ++k) if ([lists[k] count]) [order addObject:@(k)];
    if (!order.count) return;
    [order sortUsingComparator:^NSComparisonResult(NSNumber *a, NSNumber *b) {
        NSInteger x = [recs[a.unsignedIntegerValue][@"at"] integerValue], y = [recs[b.unsignedIntegerValue][@"at"] integerValue];
        return x < y ? NSOrderedAscending : x > y ? NSOrderedDescending : NSOrderedSame;
    }];
    NSUInteger total = old.count;
    for (NSNumber *k in order) total += [lists[k.unsignedIntegerValue] count];
    NSMutableArray *map = [NSMutableArray arrayWithCapacity:old.count];   /* old index -> new index */
    NSUInteger shift = 0, next = 0;
    for (NSUInteger i = 0; i < old.count; ++i) {
        while (next < order.count && [recs[[order[next] unsignedIntegerValue]][@"at"] unsignedIntegerValue] <= i)
            shift += [lists[[order[next++] unsignedIntegerValue]] count];
        [map addObject:@(i + shift)];
    }
    NSMutableArray *nodes = [NSMutableArray arrayWithCapacity:total], *objects = [NSMutableArray arrayWithCapacity:total];
    __block NSUInteger cursor = 0, oi = 0;
    void (^emit_old_until)(NSUInteger) = ^(NSUInteger limit) {
        for (; oi < limit && oi < old.count; ++oi) {
            NSMutableDictionary *n = [old[oi] mutableCopy];
            NSInteger p = [n[@"p"] integerValue];
            n[@"i"] = map[oi];
            n[@"p"] = p >= 0 && p < (NSInteger)map.count ? map[(NSUInteger)p] : @(p);
            NSNumber *hb = n[@"hit_by"];   /* lab 2 t115 */
            if (hb && hb.integerValue >= 0 && hb.integerValue < (NSInteger)map.count) n[@"hit_by"] = map[hb.unsignedIntegerValue];
            [nodes addObject:n];
            [objects addObject:oi < oldObjects.count ? oldObjects[oi] : [NSNull null]];
            ++cursor;
        }
    };
    for (NSNumber *k in order) {
        NSDictionary *rec = recs[k.unsignedIntegerValue];
        emit_old_until([rec[@"at"] unsignedIntegerValue]);
        NSUInteger base = cursor;
        NSInteger owner = [rec[@"node"] integerValue];
        NSNumber *ownerNew = owner >= 0 && owner < (NSInteger)map.count ? map[(NSUInteger)owner] : @(-1);
        for (NSMutableDictionary *n in lists[k.unsignedIntegerValue]) {
            NSInteger lp = [n[@"lp"] integerValue];
            [n removeObjectForKey:@"lp"];
            n[@"i"] = @(cursor);
            n[@"p"] = lp >= 0 ? @(base + (NSUInteger)lp) : ownerNew;
            [nodes addObject:n];
            [objects addObject:[NSNull null]];
            ++cursor;
        }
    }
    emit_old_until(old.count);
    result[@"nodes"] = nodes;
    if (tree_last_objects == oldObjects) { tree_last_objects = objects; tree_last_nodes = nodes; }   /* unless a newer read replaced them */
}

/* DJ friction B19: the frame tree of a web view, for cross-origin iframes (see the comment above WEB_TREE_JS) */
static NSArray *web_child_frames(id node) {
    id kids = nil;
    @try { kids = [node valueForKey:@"childFrames"]; } @catch (NSException *x) { (void)x; }
    return [kids isKindOfClass:[NSArray class]] ? kids : @[];
}

static NSString *web_frame_url(id node) {
    NSString *url = nil;
    @try {
        id info = [node valueForKey:@"info"];
        id request = [info valueForKey:@"request"];
        url = [[request valueForKey:@"URL"] absoluteString];
    } @catch (NSException *x) { (void)x; }
    return url ?: @"";
}

static NSString *web_url_key(NSString *u) {   /* a frame URL for comparison: no fragment */
    if (![u isKindOfClass:[NSString class]]) return @"";
    NSRange h = [u rangeOfString:@"#"];
    return h.location == NSNotFound ? u : [u substringToIndex:h.location];
}

typedef void (^WebFollowBlock)(UIView *, NSDictionary *, NSDictionary *, id, NSInteger, NSInteger, NSMutableArray *, NSMutableDictionary *);

static NSMapTable *web_inflight;   /* weak WKWebView -> NSNumber start (mach time) of its unanswered script (main queue only) */

static void web_read(NSMutableDictionary *result, NSArray *recs, void (^done)(void)) {
    if (!web_inflight) web_inflight = [NSMapTable weakToStrongObjectsMapTable];
    Class worlds = NSClassFromString(@"WKContentWorld");
    SEL eval = NSSelectorFromString(@"evaluateJavaScript:inFrame:inContentWorld:completionHandler:");
    const char *budget_env = getenv("FROSTLINE_WEB_TREE_MS");
    double budget = budget_env && atof(budget_env) > 0 ? atof(budget_env) : 1500.0;
    NSMutableArray *summaries = [NSMutableArray array], *lists = [NSMutableArray array];
    __block NSInteger pending = 0;
    __block BOOL finished = NO;
    uint64_t start = mach_absolute_time();
    NSArray *objects = tree_last_objects;   /* this read's node objects */
    id world = nil;
    SEL named = NSSelectorFromString(@"worldWithName:");
    @try { world = [worlds respondsToSelector:named] ? ((id (*)(id, SEL, id))objc_msgSend)(worlds, named, @"frostline-ui-tree") : nil; }
    @catch (NSException *x) { (void)x; }
    /* DJ friction B19: run the script in the cross-origin frames the main-frame reply listed (xf). The block reaches itself through a
     * weak reference, so it holds no cycle; the strong one is this variable, dropped in finish. */
    __block WebFollowBlock follow = nil;
    __block __weak WebFollowBlock weak_follow = nil;   /* __block: the block reads it after it is set, not a copy of nil */
    void (^finish)(NSString *) = ^(NSString *why) {
        if (finished) return;
        finished = YES;
        follow = nil;
        web_splice(result, recs, lists, objects);
        result[@"web"] = summaries;
        result[@"web_ms"] = @(round(ms_since(start)));
        result[@"web_end"] = why;
        done();
    };
    follow = ^(UIView *fweb, NSDictionary *frec, NSDictionary *freply, id node, NSInteger base, NSInteger depth, NSMutableArray *list,
               NSMutableDictionary *fsummary) {
        NSArray *xf = freply[@"xf"];
        if (!node || depth >= 2 || ![xf isKindOfClass:[NSArray class]] || !xf.count || !weak_follow) return;
        NSArray *vvp = [freply[@"vv"] isKindOfClass:[NSArray class]] && [freply[@"vv"] count] >= 6 ? freply[@"vv"] : @[@0, @0, @1, @1, @0, @0];
        NSMutableArray *unmatched = [web_child_frames(node) mutableCopy], *todo = [NSMutableArray array], *picked = [NSMutableArray array];
        /* the exact URL first, then without the fragment; the script checks the frame's name and size before it walks, so a pairing that
         * is wrong (two frames of one src swap in the frame tree) gives no nodes, never nodes at the other frame's place */
        for (BOOL exact = YES;; exact = NO) {
            NSMutableArray *left = [NSMutableArray array];
            for (NSDictionary *x in (exact ? xf : todo)) {
                if (![x isKindOfClass:[NSDictionary class]]) continue;
                NSString *want = [x[@"s"] isKindOfClass:[NSString class]] ? x[@"s"] : @"";
                if (!exact) want = web_url_key(want);
                id hit = nil;
                if (want.length) for (id k in unmatched) {
                    NSString *have = web_frame_url(k);
                    if ([(exact ? have : web_url_key(have)) isEqualToString:want]) { hit = k; break; }
                }
                if (hit) { [unmatched removeObject:hit]; [picked addObject:@[x, hit]]; } else [left addObject:x];
            }
            todo = left;
            if (!exact) break;
        }
        if (todo.count && todo.count == unmatched.count)   /* a frame that redirected: what is left pairs in order, and is checked as above */
            for (NSUInteger i = 0; i < todo.count; ++i) [picked addObject:@[todo[i], unmatched[i]]];
        NSMutableArray *flog = fsummary[@"frames"];
        if (!flog) { flog = [NSMutableArray array]; fsummary[@"frames"] = flog; }
        for (NSArray *pair in picked) {
            if (flog.count >= 8) break;
            NSDictionary *x = pair[0];
            id frame = pair[1], info = nil;
            @try { info = [frame valueForKey:@"info"]; } @catch (NSException *e) { (void)e; }
            NSArray *v = x[@"v"], *d = x[@"d"];
            if (!info || ![v isKindOfClass:[NSArray class]] || v.count < 4 || ![d isKindOfClass:[NSArray class]] || d.count < 2) continue;
            NSString *name = [x[@"nm"] isKindOfClass:[NSString class]] ? x[@"nm"] : @"";
            NSData *nameJson = [NSJSONSerialization dataWithJSONObject:@[name] options:0 error:NULL];   /* ["name"]: a safe JS string literal */
            NSString *nameLit = nameJson ? [[NSString alloc] initWithData:nameJson encoding:NSUTF8StringEncoding] : @"[\"\"]";
            NSString *script = [NSString stringWithFormat:@"window.__flx={v:[%.3f,%.3f,%.3f,%.3f],l:[%.3f,%.3f],d:[%.3f,%.3f],n:%ld,nm:%@[0],w:%.1f,h:%.1f};%@",
                                [v[0] doubleValue], [v[1] doubleValue], [v[0] doubleValue] + [v[2] doubleValue], [v[1] doubleValue] + [v[3] doubleValue],
                                [vvp[4] doubleValue], [vvp[5] doubleValue], [d[0] doubleValue], [d[1] doubleValue], (long)depth + 1,
                                nameLit, [x[@"w"] doubleValue], [x[@"h"] doubleValue], WEB_TREE_JS];
            NSString *frameUrl = web_url_key(web_frame_url(frame));
            NSMutableDictionary *fs = [@{@"status": @"pending", @"url": [frameUrl substringToIndex:MIN((NSUInteger)120, frameUrl.length)]} mutableCopy];
            [flog addObject:fs];
            NSInteger parent = [x[@"p"] integerValue];
            ++pending;
            void (^frame_done)(id, NSError *) = ^(id value, NSError *error) {
                if (!finished) {
                    fs[@"ms"] = @(round(ms_since(start)));
                    NSDictionary *creply = [value isKindOfClass:[NSString class]]
                        ? [NSJSONSerialization JSONObjectWithData:[(NSString *)value dataUsingEncoding:NSUTF8StringEncoding] options:0 error:NULL] : nil;
                    if (error || ![creply isKindOfClass:[NSDictionary class]]) fs[@"status"] = @"error";
                    else if (creply[@"error"]) {
                        fs[@"status"] = @"script-error";
                        NSString *why = [NSString stringWithFormat:@"%@", creply[@"error"]];
                        fs[@"error"] = [why substringToIndex:MIN((NSUInteger)120, why.length)];
                    }
                    else {
                        fs[@"status"] = @"ok";
                        @try {
                            NSArray *nodes = web_nodes_from(frec, creply, fs);
                            NSInteger at = (NSInteger)list.count;
                            for (NSMutableDictionary *n in nodes) {
                                NSInteger lp = [n[@"lp"] integerValue];
                                n[@"lp"] = lp >= 0 ? @(at + lp) : (parent >= 0 ? @(base + parent) : @(-1));
                            }
                            [list addObjectsFromArray:nodes];
                            WebFollowBlock again = weak_follow;
                            if (again) again(fweb, frec, creply, frame, at, depth + 1, list, fsummary);
                        } @catch (NSException *e) { fs[@"status"] = @"map-exception"; }
                    }
                }
                if (--pending == 0) finish(@"all");
            };
            @try {
                ((void (*)(id, SEL, id, id, id, id))objc_msgSend)(fweb, eval, script, info, world, frame_done);
            } @catch (NSException *e) { fs[@"status"] = @"exception"; --pending; }
        }
    };
    weak_follow = follow;
    for (NSDictionary *rec in recs) {
        NSMutableDictionary *summary = [@{@"node": rec[@"node"], @"status": @"pending"} mutableCopy];
        [summaries addObject:summary];
        [lists addObject:[NSMutableArray array]];
        UIView *web = rec[@"view"];
        if (!world || ![web respondsToSelector:eval]) { summary[@"status"] = @"no-script-api"; continue; }
        NSNumber *since = [web_inflight objectForKey:web];
        if (since) {
            double age = ms_since(since.unsignedLongLongValue);
            if (age < 10000) { summary[@"status"] = @"busy"; summary[@"waiting_ms"] = @(round(age)); continue; }
        }
        NSNumber *mine = @(mach_absolute_time());
        [web_inflight setObject:mine forKey:web];
        __weak UIView *weakWeb = web;
        NSUInteger slot = lists.count - 1;
        ++pending;
        void (^completion)(id, NSError *) = ^(id value, NSError *error) {
            UIView *w = weakWeb;
            if (w && [web_inflight objectForKey:w] == mine) [web_inflight removeObjectForKey:w];
            if (finished) return;
            summary[@"ms"] = @(round(ms_since(start)));
            if (error || ![value isKindOfClass:[NSString class]]) {
                summary[@"status"] = @"error";
                if (error) summary[@"error"] = [error.localizedDescription ?: @"?" substringToIndex:MIN((NSUInteger)200, (error.localizedDescription ?: @"?").length)];
            } else {
                NSDictionary *reply = [NSJSONSerialization JSONObjectWithData:[(NSString *)value dataUsingEncoding:NSUTF8StringEncoding] options:0 error:NULL];
                if ([reply isKindOfClass:[NSDictionary class]]) {
                    summary[@"status"] = reply[@"error"] ? @"script-error" : @"ok";
                    for (NSString *k in @[@"url", @"title", @"visited", @"truncated", @"error"]) if (reply[k]) summary[k] = reply[k];
                    summary[@"script_ms"] = reply[@"ms"] ?: @0;
                    BOOL mapped = YES;
                    @try { [lists[slot] addObjectsFromArray:web_nodes_from(rec, reply, summary)]; }
                    @catch (NSException *x) { summary[@"status"] = @"map-exception"; mapped = NO; }
                    NSArray *xf = mapped ? reply[@"xf"] : nil;   /* the parent indices of a main frame that did not map point at nothing */
                    SEL framesSel = NSSelectorFromString(@"_frames:");
                    if ([xf isKindOfClass:[NSArray class]] && xf.count) {
                        NSInteger total = [reply[@"xn"] isKindOfClass:[NSNumber class]] ? [reply[@"xn"] integerValue] : (NSInteger)xf.count;
                        summary[@"cross_origin_frames"] = @(MAX(total, (NSInteger)xf.count));
                        if (total > (NSInteger)xf.count) summary[@"frames_truncated"] = @(total - (NSInteger)xf.count);   /* the script lists 8 */
                    }
                    if ([xf isKindOfClass:[NSArray class]] && xf.count && w && ![w respondsToSelector:framesSel]) summary[@"frames_api"] = @"missing";
                    if ([xf isKindOfClass:[NSArray class]] && xf.count && w && [w respondsToSelector:framesSel]) {
                        ++pending;   /* held until the frame tree answers and the scripts in its frames end */
                        void (^got)(id) = ^(id root) {
                            summary[@"frame_tree"] = @(web_child_frames(root).count);
                            if (!finished && follow) follow(w, rec, reply, root, 0, 0, lists[slot], summary);
                            if (--pending == 0) finish(@"all");
                        };
                        @try { ((void (*)(id, SEL, id))objc_msgSend)(w, framesSel, got); }
                        @catch (NSException *x) { --pending; }
                    }
                } else summary[@"status"] = @"bad-json";
            }
            if (--pending == 0) finish(@"all");
        };
        @try {
            void (*send)(id, SEL, id, id, id, id) = (void (*)(id, SEL, id, id, id, id))objc_msgSend;
            send(web, eval, WEB_TREE_JS, nil, world, completion);
        } @catch (NSException *x) {
            summary[@"status"] = @"exception";
            [web_inflight removeObjectForKey:web];
            --pending;
        }
    }
    if (pending == 0) { finish(@"none"); return; }
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(budget * NSEC_PER_MSEC)), dispatch_get_main_queue(), ^{
        for (NSMutableDictionary *summary in summaries) {
            if ([summary[@"status"] isEqualToString:@"pending"]) summary[@"status"] = @"timeout";
            for (NSMutableDictionary *fs in summary[@"frames"]) if ([fs[@"status"] isEqualToString:@"pending"]) fs[@"status"] = @"timeout";
        }
        finish(@"budget");
    });
}

static void web_eval_into(NSMutableDictionary *result, NSString *script, void (^done)(void)) {
    NSArray *recs = tree_last_webviews;
    Class worlds = NSClassFromString(@"WKContentWorld");
    SEL eval = NSSelectorFromString(@"evaluateJavaScript:inFrame:inContentWorld:completionHandler:"), named = NSSelectorFromString(@"worldWithName:");
    id world = [worlds respondsToSelector:named] ? ((id (*)(id, SEL, id))objc_msgSend)(worlds, named, @"frostline-ui-tree") : nil;
    UIView *web = recs.count ? recs[0][@"view"] : nil;
    if (!world || ![web respondsToSelector:eval]) { result[@"status"] = @"no-web-view (read the tree first)"; done(); return; }
    __block BOOL finished = NO;
    void (^completion)(id, NSError *) = ^(id value, NSError *error) {
        if (finished) return;
        finished = YES;
        result[@"status"] = error ? @"error" : @"ok";
        if (error) result[@"error"] = error.localizedDescription ?: @"?";
        if (value) result[@"value"] = [value isKindOfClass:[NSString class]] ? value : [value description];
        done();
    };
    ((void (*)(id, SEL, id, id, id, id))objc_msgSend)(web, eval, script, nil, world, completion);
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)(3 * NSEC_PER_SEC)), dispatch_get_main_queue(), ^{
        if (finished) return;
        finished = YES; result[@"status"] = @"timeout"; done();
    });
}

/* lab 3 0200: verb "activate\n<i>": what VoiceOver and UI automation do with an element. Calls -accessibilityActivate on node
 * i of the latest tree read (SwiftUI's accessibility nodes run their button action; UIKit controls their primary action).
 * status ok (YES), declined (NO: the caller falls back to a touch at the node's c), stale (no such node). Read-only otherwise. */
static void activate_into(NSMutableDictionary *result, NSString *argument) {
    NSInteger i = argument.length ? argument.integerValue : -1;
    if (!tree_last_objects || i < 0 || i >= (NSInteger)tree_last_objects.count) { result[@"status"] = @"stale"; return; }
    id e = tree_last_objects[(NSUInteger)i];
    result[@"cls"] = @(class_getName([e class]));
    NSString *label = nil;
    @try { label = tree_clip([e accessibilityLabel]); } @catch (NSException *x) { (void)x; }
    if (label) result[@"label"] = label;
    BOOL ok = NO;
    @try { ok = [e accessibilityActivate]; } @catch (NSException *x) { result[@"exception"] = x.name ?: @"?"; }
    result[@"status"] = ok ? @"ok" : @"declined";
}

/* hid-typing: verb "caret\n[end]". A typer that finds a key inserted mid-text (an app's write moved the caret) puts the
 * insertion point back at the end through UITextInput (selectedTextRange), the way an accessibility client sets it, not with a
 * key chord (cmd+right is the line end of a multi-line view and the start of a right-to-left line). Only a single-line,
 * left-to-right input is moved ("end"); the reply says why one was not. It carries offsets, lengths and flags, never the text:
 * the caret of a secret's field may be read. */
static BOOL caret_rtl(UIResponder *r, id<UITextInput> ti) {
    /* the view's effective direction (inherited from a superview too), its text's base direction, or a right-to-left letter */
    if ([r isKindOfClass:[UIView class]] && ((UIView *)r).effectiveUserInterfaceLayoutDirection == UIUserInterfaceLayoutDirectionRightToLeft)
        return YES;
    UITextPosition *b = ti.beginningOfDocument, *e = ti.endOfDocument;
    if (!b || !e) return YES;   /* no document positions: refuse rather than guess */
    if ([ti baseWritingDirectionForPosition:b inDirection:UITextStorageDirectionForward] == NSWritingDirectionRightToLeft) return YES;
    NSString *t = nil;
    @try { UITextRange *all = [ti textRangeFromPosition:b toPosition:e]; t = all ? [ti textInRange:all] : nil; } @catch (NSException *x) { (void)x; }
    for (NSUInteger i = 0; i < t.length; i++) {   /* a strong right-to-left letter anywhere (Hebrew, Arabic, Syriac, Thaana, NKo...) */
        unichar c = [t characterAtIndex:i];
        if ((c >= 0x0590 && c <= 0x08FF) || (c >= 0xFB1D && c <= 0xFDFF) || (c >= 0xFE70 && c <= 0xFEFF)) return YES;
    }
    return NO;
}

static void caret_into(NSMutableDictionary *result, NSString *argument, UIResponder *responder) {
    if (!responder) { result[@"status"] = @"no-first-responder"; return; }
    if (![responder conformsToProtocol:@protocol(UITextInput)]) { result[@"status"] = @"not-text-input"; return; }
    id<UITextInput> ti = (id<UITextInput>)responder;
    BOOL multiline = ![responder isKindOfClass:[UITextField class]];   /* single-line means a UITextField; anything else is refused */
    BOOL rtl = caret_rtl(responder, ti);
    BOOL moved = NO;
    if ([argument isEqualToString:@"end"]) {
        if (!multiline && !rtl) {
            UITextPosition *end = ti.endOfDocument;
            UITextRange *range = end ? [ti textRangeFromPosition:end toPosition:end] : nil;
            if (range) { ti.selectedTextRange = range; moved = YES; }
        }
        result[@"moved"] = @(moved);
    }
    UITextRange *sel = ti.selectedTextRange;
    UITextPosition *b = ti.beginningOfDocument, *e = ti.endOfDocument;
    result[@"length"] = @(b && e ? [ti offsetFromPosition:b toPosition:e] : -1);
    result[@"caret"] = @(b && sel ? [ti offsetFromPosition:b toPosition:sel.start] : -1);
    result[@"selected"] = @(sel ? [ti offsetFromPosition:sel.start toPosition:sel.end] : 0);
    result[@"multiline"] = @(multiline);
    result[@"rtl"] = @(rtl);
    result[@"status"] = @"ok";
}

/* Runs on the main queue. Returns the status string. */
static NSString *apply_verb(NSString *verb, NSString *argument, UIResponder *responder) {
    if (!responder) return @"no-first-responder";
    if ([verb isEqualToString:@"query"]) return @"ok";
    if (!is_key_input(responder) && ![responder respondsToSelector:@selector(insertText:)])
        return @"responder-not-key-input";
    id<UIKeyInput> input = (id<UIKeyInput>)responder;
    if ([verb isEqualToString:@"type"]) {
        if (!argument.length) return @"empty-text";
        [input insertText:argument];
        return @"ok";
    }
    if ([verb isEqualToString:@"backspace"]) {
        NSInteger count = argument.length ? argument.integerValue : 1;
        if (count < 1 || count > 4096) return @"bad-count";
        for (NSInteger k = 0; k < count; ++k) [input deleteBackward];
        return @"ok";
    }
    if ([verb isEqualToString:@"clear"]) {
        if (!raw_text_of(responder).length) return @"ok";
        if ([responder conformsToProtocol:@protocol(UITextInput)]) {
            id<UITextInput> text_input = (id<UITextInput>)responder;
            UITextRange *all = [text_input textRangeFromPosition:text_input.beginningOfDocument
                                                      toPosition:text_input.endOfDocument];
            if (all) [text_input setSelectedTextRange:all];
            [input deleteBackward];
        }
        /* fall back to one backspace per remaining character, from the end */
        for (int guard = 0; guard < 4096 && raw_text_of(responder).length; ++guard) {
            if ([responder conformsToProtocol:@protocol(UITextInput)]) {
                id<UITextInput> text_input = (id<UITextInput>)responder;
                UITextPosition *end = text_input.endOfDocument;
                [text_input setSelectedTextRange:[text_input textRangeFromPosition:end toPosition:end]];
            }
            [input deleteBackward];
        }
        return raw_text_of(responder).length ? @"clear-incomplete" : @"ok";
    }
    if ([verb isEqualToString:@"return"]) {
        if ([responder isKindOfClass:[UITextField class]]) {
            UITextField *field = (UITextField *)responder;
            id<UITextFieldDelegate> delegate = field.delegate;
            BOOL should = YES;
            if (delegate && [delegate respondsToSelector:@selector(textFieldShouldReturn:)])
                should = [delegate textFieldShouldReturn:field];
            if (should) [field sendActionsForControlEvents:UIControlEventEditingDidEndOnExit];
            return should ? @"ok" : @"ok-delegate-declined";
        }
        [input insertText:@"\n"];
        return @"ok-newline";
    }
    return @"unknown-verb";
}

static void write_result(int n, NSDictionary *result) {
    NSData *json = nil;
    @try {   /* lab 4 L4-0150: a result that cannot be written is reported, never thrown into the app (it ran on the main queue) */
        json = [NSJSONSerialization dataWithJSONObject:result options:0 error:NULL];
    } @catch (NSException *x) {
        json = [NSJSONSerialization dataWithJSONObject:@{@"status": @"error", @"error": @"result-not-json",
                                                         @"reason": x.reason ?: x.name ?: @"?"} options:0 error:NULL];
    }
    if (!json) return;
    char tmp[128], path[128];
    snprintf(tmp, sizeof(tmp), "/frames/%s-result-%d.json.tmp", ti_prefix, n);
    snprintf(path, sizeof(path), "/frames/%s-result-%d.json", ti_prefix, n);
    int fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
    if (fd < 0) return;
    const char *bytes = json.bytes;
    size_t left = json.length;
    while (left) {
        ssize_t w = write(fd, bytes, left);
        if (w <= 0) break;
        bytes += w; left -= (size_t)w;
    }
    (void)write(fd, "\n", 1);
    close(fd);
    rename(tmp, path);
}

/* canon4.10 (diagnostic): verb "objc" runs a tiny message script on the main queue and reports each result.
 * Lines: [name =] TARGET SELECTOR [ARG..] | methods TARGET [substr] | ivars TARGET [substr] | ivar TARGET NAME
 * TARGET: C:Class (the class object), $name (an earlier result, kept across commands), nil.
 * ARG: i:<int> b:<0|1> d:<double> s:<string> o:<TARGET> r:x,y,w,h (CGRect) nil.  Read-only by intent; it calls what it is told. */
static NSMutableDictionary *objc_vars;
static id objc_target(NSString *t) {
    if ([t isEqualToString:@"nil"]) return nil;
    if ([t hasPrefix:@"C:"]) return NSClassFromString([t substringFromIndex:2]);
    if ([t hasPrefix:@"$"]) { id v = objc_vars[[t substringFromIndex:1]]; return v == [NSNull null] ? nil : v; }
    if ([t hasPrefix:@"N:"]) {   /* lab 2 C99 diagnostic: node i's view or element of the latest tree read */
        NSInteger i = [[t substringFromIndex:2] integerValue]; NSArray *o = tree_last_objects;
        id v = (i >= 0 && i < (NSInteger)o.count) ? o[i] : nil; return v == [NSNull null] ? nil : v;
    }
    return nil;
}

/* lab 2 t44 diagnostic (objc verb `layouttrace TARGET`): log every layoutSubviews / setNeedsLayout / layoutIfNeeded of TARGET's
 * class (the class itself, not its subclasses), with the caller frames and, at layoutSubviews, the visible UIControl rows the
 * view holds. Lab-only: it is reached only through the diag-verbs objc verb. */
static NSHashTable *lt_layers;   /* layers of traced views: CALayer setNeedsLayout on them is logged with its caller */
static void lt_stack(char *buf, size_t cap, int skip, int want) {
    NSArray<NSNumber *> *ra = [NSThread callStackReturnAddresses];
    size_t o = 0; buf[0] = 0;
    for (NSUInteger i = skip; i < ra.count && (int)(i - skip) < want && o + 96 < cap; i++) {
        void *a = (void *)ra[i].unsignedLongValue; Dl_info d = {0};
        if (dladdr(a, &d) && d.dli_fname) {
            const char *b = strrchr(d.dli_fname, '/'); b = b ? b + 1 : d.dli_fname;
            if (d.dli_sname) o += snprintf(buf + o, cap - o, " | %.24s:%.70s+%ld", b, d.dli_sname, (long)((char *)a - (char *)d.dli_saddr));
            else o += snprintf(buf + o, cap - o, " | %.24s+0x%lx", b, (unsigned long)((char *)a - (char *)d.dli_fbase));
        } else o += snprintf(buf + o, cap - o, " | %p", a);
    }
}
static void lt_controls(UIView *root, UIView *v, NSMutableString *out, int depth) {
    for (UIView *sv in v.subviews) {
        if (sv.isHidden) continue;
        if ([sv isKindOfClass:[UIControl class]]) {
            CGRect r = [root convertRect:sv.bounds fromView:sv];
            [out appendFormat:@" {%s id=%@ a=%.2f r=[%.0f,%.0f,%.0f,%.0f] b=[%.0f,%.0f]}", class_getName(object_getClass(sv)),
                sv.accessibilityIdentifier ?: @"-", sv.alpha, r.origin.x, r.origin.y, r.size.width, r.size.height, sv.bounds.size.width, sv.bounds.size.height];
        } else if (depth < 8) lt_controls(root, sv, out, depth + 1);
    }
}
static int lt_anims(CALayer *l, int d) {
    int n = (int)l.animationKeys.count;
    if (d < 10) for (CALayer *x in l.sublayers) n += lt_anims(x, d + 1);
    return n;
}
static double lt_now(void) {   /* no QuartzCore: the hosted-tree link has none */
    static mach_timebase_info_data_t tb; if (!tb.denom) mach_timebase_info(&tb);
    return (double)mach_absolute_time() * tb.numer / tb.denom / 1e9;
}
static double lt_t0;
static void lt_log(const char *what, UIView *v, BOOL rows) {
    if (lt_layers && v.layer && ![lt_layers containsObject:v.layer]) [lt_layers addObject:v.layer];
    char st[1800]; lt_stack(st, sizeof st, 2, 14);
    NSMutableString *c = [NSMutableString string];
    if (rows) lt_controls(v, v, c, 0);
    NSMutableString *sib = [NSMutableString string];   /* the superview's other UIButtons (T3: the compose button) */
    for (UIView *x in v.superview.subviews) if (x != v && [x isKindOfClass:[UIButton class]])
        [sib appendFormat:@"{%p h=%d f=[%.0f,%.0f,%.0f,%.0f]}", x, x.isHidden, x.frame.origin.x, x.frame.origin.y, x.frame.size.width, x.frame.size.height];
    fprintf(stderr, "frostline-layouttrace self=%p super=%p sib=%s needs=%d\n", v, v.superview, sib.UTF8String,
            [v respondsToSelector:NSSelectorFromString(@"_needsLayout")] ? ((BOOL (*)(id, SEL))objc_msgSend)(v, NSSelectorFromString(@"_needsLayout")) : -1);
    fprintf(stderr, "frostline-layouttrace t=%.3f %s %s frame=[%.0f,%.0f,%.0f,%.0f] win=%d anims=%d controls=%s stack=%s\n",
            lt_now() - lt_t0, what, class_getName(object_getClass(v)), v.frame.origin.x, v.frame.origin.y, v.frame.size.width,
            v.frame.size.height, v.window != nil, lt_anims(v.layer, 0),
            rows ? c.UTF8String : "-", st);
}
static void lt_layer_hook(void) {
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        lt_layers = [NSHashTable weakObjectsHashTable];
        Class L = NSClassFromString(@"CALayer"); SEL sel = NSSelectorFromString(@"setNeedsLayout");
        Method m = class_getInstanceMethod(L, sel); IMP orig = method_getImplementation(m);
        method_setImplementation(m, imp_implementationWithBlock(^(CALayer *l) {
            if ([lt_layers containsObject:l] && [l.delegate isKindOfClass:[UIView class]]) lt_log("layer-setNeedsLayout", (UIView *)l.delegate, NO);
            ((void (*)(id, SEL))orig)(l, sel);
        }));
    });
}
static void lt_event_hook(void) {   /* touch phases as UIKit receives them: event timestamp and delivery lag */
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        Class A = [UIApplication class]; SEL sel = @selector(sendEvent:);
        Method m = class_getInstanceMethod(A, sel); IMP orig = method_getImplementation(m);
        method_setImplementation(m, imp_implementationWithBlock(^(UIApplication *app, UIEvent *e) {
            if (e.type == UIEventTypeTouches) {
                NSMutableString *ph = [NSMutableString string];
                for (UITouch *t in e.allTouches) [ph appendFormat:@"%ld@%.0f,%.0f ", (long)t.phase, [t locationInView:nil].x, [t locationInView:nil].y];
                double up = NSProcessInfo.processInfo.systemUptime;
                fprintf(stderr, "frostline-layouttrace t=%.3f touch ts=%.3f lag_ms=%.0f phases=%s\n", lt_now() - lt_t0, e.timestamp, (up - e.timestamp) * 1000, ph.UTF8String);
            }
            ((void (*)(id, SEL, id))orig)(app, sel, e);
        }));
    });
}
static NSString *lt_install(Class c) {
    if (!c) return @"no class";
    lt_layer_hook(); lt_event_hook();
    if (!lt_t0) lt_t0 = lt_now();
    NSMutableArray *done = [NSMutableArray array];
    for (NSString *sn in @[@"layoutSubviews", @"setNeedsLayout", @"layoutIfNeeded"]) {
        SEL sel = NSSelectorFromString(sn);
        Method own = NULL; unsigned n = 0; Method *ml = class_copyMethodList(c, &n);
        for (unsigned i = 0; i < n; i++) if (method_getName(ml[i]) == sel) own = ml[i];
        free(ml);
        IMP orig = own ? method_getImplementation(own) : class_getMethodImplementation(class_getSuperclass(c), sel);
        const char *nm = strdup(sn.UTF8String); BOOL rows = [sn isEqualToString:@"layoutSubviews"];
        IMP rep = imp_implementationWithBlock(^(UIView *self_) {
            if (rows) lt_log("layoutSubviews-begin", self_, NO);
            else lt_log(nm, self_, NO);
            ((void (*)(id, SEL))orig)(self_, sel);
            if (rows) lt_log("layoutSubviews-end", self_, YES);
        });
        if (own) method_setImplementation(own, rep); else class_addMethod(c, sel, rep, "v@:");
        [done addObject:[NSString stringWithFormat:@"%@%s", sn, own ? "" : "(added)"]];
    }
    return [NSString stringWithFormat:@"tracing %s: %@", class_getName(c), [done componentsJoinedByString:@","]];
}

/* lab 2 t44 diagnostic (objc verb `skdump TARGET`): TARGET's SpriteKit node tree (an SKView: its scene) to stderr, one line per
 * node: depth, class, name, accumulated frame (scene points), z, hidden/alpha, sprite texture/size/color/blend, shader, effect
 * filter, crop mask. KVC and plain messages only: no SpriteKit link. Lab-only (diag-verbs objc verb). */
static int sk_dump(id n, int depth, int budget) {
    if (!n || budget <= 0) return 0;
    @try {
        SEL af = NSSelectorFromString(@"calculateAccumulatedFrame");
        CGRect f = [n respondsToSelector:af] ? ((CGRect (*)(id, SEL))objc_msgSend)(n, af) : CGRectZero;
        NSMutableString *x = [NSMutableString string];
        #define SKV(k) ([n respondsToSelector:NSSelectorFromString(@k)] ? [n valueForKey:@k] : nil)
        id tex = SKV("texture"), sh = SKV("shader"), fil = SKV("filter"), mask = SKV("maskNode"), col = SKV("color");
        if (tex) [x appendFormat:@" tex=%@", [[tex description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "]];
        if (SKV("size")) [x appendFormat:@" size=%@", SKV("size")];
        if (col) [x appendFormat:@" color=%@", col];
        if (SKV("blendMode")) [x appendFormat:@" blend=%@", SKV("blendMode")];
        if (sh) [x appendFormat:@" shader=%s", class_getName(object_getClass(sh))];
        if (fil) [x appendFormat:@" filter=%@", [fil description]];
        if ([n respondsToSelector:NSSelectorFromString(@"shouldEnableEffects")]) [x appendFormat:@" effects=%@ raster=%@", SKV("shouldEnableEffects"), SKV("shouldRasterize")];
        if (mask) [x appendFormat:@" mask=%s", class_getName(object_getClass(mask))];
        if (SKV("fillColor")) [x appendFormat:@" fill=%@ stroke=%@", SKV("fillColor"), SKV("strokeColor")];
        if (SKV("text")) [x appendFormat:@" text.len=%lu", (unsigned long)[[SKV("text") description] length]];
        fprintf(stderr, "frostline-skdump %*s%s name=%s f=[%.0f,%.0f,%.0f,%.0f] z=%.1f hidden=%d alpha=%.2f%s\n", depth * 2, "",
                class_getName(object_getClass(n)), [[SKV("name") description] UTF8String] ?: "-", f.origin.x, f.origin.y, f.size.width, f.size.height,
                [SKV("zPosition") doubleValue], [SKV("hidden") boolValue], [SKV("alpha") doubleValue], x.UTF8String);
        int used = 1;
        if (mask && depth < 30) used += sk_dump(mask, depth + 2, budget - used);
        for (id c in (NSArray *)SKV("children") ?: @[]) { used += sk_dump(c, depth + 1, budget - used); if (used >= budget) break; }
        #undef SKV
        return used;
    } @catch (NSException *e) { fprintf(stderr, "frostline-skdump exception %s\n", e.reason.UTF8String); return 1; }
}
static NSString *objc_clip(NSString *s) { return s.length > 900 ? [[s substringToIndex:900] stringByAppendingString:@"..."] : s; }
static NSString *objc_line(NSString *line) {
    NSArray *w0 = [line componentsSeparatedByString:@" "];
    NSMutableArray *w = [NSMutableArray array];
    for (NSString *x in w0) if (x.length) [w addObject:x];
    if (!w.count) return @"";
    NSString *name = nil;
    if (w.count > 2 && [w[1] isEqualToString:@"="]) { name = w[0]; [w removeObjectsInRange:NSMakeRange(0, 2)]; }
    if ([w[0] isEqualToString:@"methods"] || [w[0] isEqualToString:@"ivars"]) {
        id t = w.count > 1 ? objc_target(w[1]) : nil;
        Class c = object_isClass(t) ? (Class)t : object_getClass(t);
        NSString *sub = w.count > 2 ? [w[2] lowercaseString] : nil;
        NSMutableArray *out = [NSMutableArray array];
        if ([w[0] isEqualToString:@"methods"]) {
            for (int meta = 0; meta < 2; meta++) {
                unsigned n = 0; Method *m = class_copyMethodList(meta ? object_getClass((id)c) : c, &n);
                for (unsigned i = 0; i < n; i++) {
                    NSString *s = NSStringFromSelector(method_getName(m[i]));
                    if (!sub || [[s lowercaseString] containsString:sub]) [out addObject:[NSString stringWithFormat:@"%c%@ %s", meta ? '+' : '-', s, method_getTypeEncoding(m[i])]];
                }
                free(m);
            }
        } else {
            unsigned n = 0; Ivar *iv = class_copyIvarList(c, &n);
            for (unsigned i = 0; i < n; i++) {
                NSString *s = @(ivar_getName(iv[i]));
                if (!sub || [[s lowercaseString] containsString:sub]) [out addObject:[NSString stringWithFormat:@"%@ %s", s, ivar_getTypeEncoding(iv[i])]];
            }
            free(iv);
        }
        return [NSString stringWithFormat:@"%s: %@", class_getName(c), [out componentsJoinedByString:@"; "]];
    }
    if ([w[0] isEqualToString:@"skdump"] && w.count > 1) {   /* lab 2 t44 diagnostic, above */
        id t = objc_target(w[1]);
        if ([t respondsToSelector:NSSelectorFromString(@"scene")] && ![t respondsToSelector:NSSelectorFromString(@"children")]) t = [t valueForKey:@"scene"];
        return [NSString stringWithFormat:@"skdump nodes=%d", sk_dump(t, 0, 600)];
    }
    if ([w[0] isEqualToString:@"layouttrace"] && w.count > 1) {   /* lab 2 t44 diagnostic, above */
        id t = objc_target(w[1]);
        NSString *r = lt_install(object_isClass(t) ? (Class)t : object_getClass(t));
        if ([t isKindOfClass:[UIView class]]) [lt_layers addObject:((UIView *)t).layer];
        return r;
    }
    if ([w[0] isEqualToString:@"watch"] && w.count > 1) {   /* log every NAME notification (userInfo) to stderr */
        NSString *nm = w[1];
        [[NSNotificationCenter defaultCenter] addObserverForName:nm object:nil queue:nil usingBlock:^(NSNotification *note) {
            fprintf(stderr, "frostline-objc notification %s object=%s userInfo=%s\n", nm.UTF8String,
                    class_getName(object_getClass(note.object)), [[note.userInfo description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "].UTF8String);
        }];
        return [@"watching " stringByAppendingString:nm];
    }
    if ([w[0] isEqualToString:@"protocol"] && w.count > 1) {
        Protocol *pr = NSProtocolFromString(w[1]);
        if (!pr) return @"no protocol";
        NSMutableArray *out = [NSMutableArray array];
        for (int req = 1; req >= 0; req--) for (int inst = 1; inst >= 0; inst--) {
            unsigned n = 0; struct objc_method_description *d = protocol_copyMethodDescriptionList(pr, req, inst, &n);
            for (unsigned i = 0; i < n; i++) [out addObject:[NSString stringWithFormat:@"%s%c%@ %s", req ? "" : "?", inst ? '-' : '+', NSStringFromSelector(d[i].name), d[i].types]];
            free(d);
        }
        return [out componentsJoinedByString:@"; "];
    }
    if ([w[0] isEqualToString:@"ivar"] && w.count > 2) {
        id t = objc_target(w[1]);
        Ivar iv = t ? class_getInstanceVariable(object_getClass(t), [w[2] UTF8String]) : NULL;
        if (!iv) return @"no ivar";
        const char *ty = ivar_getTypeEncoding(iv);
        char *p = (char *)(__bridge void *)t + ivar_getOffset(iv);
        if (ty[0] == '@') { id v = object_getIvar(t, iv); if (name) objc_vars[name] = v ?: [NSNull null]; return [NSString stringWithFormat:@"%s = %@", ty, objc_clip([v description] ?: @"nil")]; }
        if (ty[0] == 'B' || ty[0] == 'c' || ty[0] == 'C') return [NSString stringWithFormat:@"%s = %d", ty, *(unsigned char *)p];
        if (ty[0] == 'i' || ty[0] == 'I') return [NSString stringWithFormat:@"%s = %d", ty, *(int *)p];
        if (ty[0] == 'q' || ty[0] == 'Q' || ty[0] == 'l' || ty[0] == 'L') return [NSString stringWithFormat:@"%s = %lld", ty, *(long long *)p];
        if (ty[0] == 'd') return [NSString stringWithFormat:@"%s = %g", ty, *(double *)p];
        return [NSString stringWithFormat:@"%s (unprinted)", ty];
    }
    id target = objc_target(w[0]);
    if (w.count < 2) { if (name) objc_vars[name] = target ?: [NSNull null]; return objc_clip([target description] ?: @"nil"); }
    SEL sel = NSSelectorFromString(w[1]);
    if (!target) return @"nil target";
    if (![target respondsToSelector:sel]) return [NSString stringWithFormat:@"%s does not respond to %@", class_getName(object_getClass(target)), w[1]];
    NSMethodSignature *sig = [target methodSignatureForSelector:sel];
    NSInvocation *inv = [NSInvocation invocationWithMethodSignature:sig];
    inv.target = target; inv.selector = sel;
    NSMutableArray *keep = [NSMutableArray array];
    for (NSUInteger a = 2; a < sig.numberOfArguments && a < w.count; a++) {
        NSString *x = w[a]; const char *ty = [sig getArgumentTypeAtIndex:a];
        if ([x hasPrefix:@"i:"] || [x hasPrefix:@"b:"]) {
            long long v = [[x substringFromIndex:2] longLongValue];
            if (ty[0] == 'B' || ty[0] == 'c' || ty[0] == 'C') { char c = (char)v; [inv setArgument:&c atIndex:a]; }
            else if (ty[0] == 'i' || ty[0] == 'I') { int i = (int)v; [inv setArgument:&i atIndex:a]; }
            else [inv setArgument:&v atIndex:a];
        } else if ([x hasPrefix:@"d:"]) { double d = [[x substringFromIndex:2] doubleValue]; [inv setArgument:&d atIndex:a]; }
        else if ([x isEqualToString:@"blk:err"]) {   /* lab 2 C99 diagnostic: a block (NSError *) that logs its error (e.g. an errorHandler:) */
            id b = [^(NSError *e) { fprintf(stderr, "frostline-objc blk:err called error=%s\n", e ? e.description.UTF8String : "nil"); } copy];
            [keep addObject:b];
            __unsafe_unretained id u = b; [inv setArgument:&u atIndex:a];
        }
        else if ([x hasPrefix:@"r:"]) {
            NSArray *f = [[x substringFromIndex:2] componentsSeparatedByString:@","];
            CGRect r = CGRectMake([f[0] doubleValue], [f[1] doubleValue], [f[2] doubleValue], [f[3] doubleValue]);
            [inv setArgument:&r atIndex:a];
        } else {
            id o = [x hasPrefix:@"s:"] ? [[x substringFromIndex:2] stringByReplacingOccurrencesOfString:@"%20" withString:@" "] : [x hasPrefix:@"o:"] ? objc_target([x substringFromIndex:2]) : nil;
            if (o) [keep addObject:o];
            __unsafe_unretained id u = o; [inv setArgument:&u atIndex:a];
        }
    }
    [inv invoke];
    const char *rt = sig.methodReturnType;
    NSString *out;
    if (rt[0] == '@' || rt[0] == '#') {
        __unsafe_unretained id r = nil; [inv getReturnValue:&r]; id v = r;
        if (name) objc_vars[name] = v ?: [NSNull null];
        out = [NSString stringWithFormat:@"(%s) %@", v ? class_getName(object_getClass(v)) : "nil", objc_clip([v description] ?: @"nil")];
    } else if (rt[0] == 'v') out = @"(void)";
    else if (rt[0] == 'B' || rt[0] == 'c' || rt[0] == 'C') { unsigned char c = 0; [inv getReturnValue:&c]; out = [NSString stringWithFormat:@"(bool) %d", c]; }
    else if (rt[0] == 'i' || rt[0] == 'I' || rt[0] == 's' || rt[0] == 'S') { int i = 0; [inv getReturnValue:&i]; out = [NSString stringWithFormat:@"(int) %d", i]; }
    else if (rt[0] == 'q' || rt[0] == 'Q' || rt[0] == 'l' || rt[0] == 'L') { long long q = 0; [inv getReturnValue:&q]; out = [NSString stringWithFormat:@"(long) %lld", q]; }
    else if (rt[0] == 'd' || rt[0] == 'f') { double d = 0; if (rt[0] == 'f') { float f; [inv getReturnValue:&f]; d = f; } else [inv getReturnValue:&d]; out = [NSString stringWithFormat:@"(double) %g", d]; }
    else if (rt[0] == '{') {
        NSUInteger sz = sig.methodReturnLength; void *buf = calloc(1, sz); [inv getReturnValue:buf];
        out = [NSString stringWithFormat:@"(%s) %@", rt, [NSValue valueWithBytes:buf objCType:rt]]; free(buf);
    } else out = [NSString stringWithFormat:@"(%s) unprinted", rt];
    return out;
}
static void objc_into(NSMutableDictionary *result, NSString *script) {
    if (!objc_vars) objc_vars = [NSMutableDictionary dictionary];
    NSMutableArray *lines = [NSMutableArray array];
    for (NSString *line in [script componentsSeparatedByString:@"\n"]) {
        if (!line.length) continue;
        NSString *r;
        @try { r = objc_line(line); } @catch (NSException *x) { r = [NSString stringWithFormat:@"exception %@: %@", x.name, x.reason]; }
        [lines addObject:@{@"line": line, @"result": r ?: @""}];
        fprintf(stderr, "frostline-objc %s => %s\n", line.UTF8String, objc_clip(r ?: @"").UTF8String);
    }
    result[@"lines"] = lines;
    result[@"status"] = @"ok";
}

/* lab 2 C90: tree coordinates are display points, like screenshots and `tap X Y`. A scene in another interface orientation
 * (a landscape-only app) lays its windows out in its own rotated space, which the host rotates onto the portrait display,
 * so every node's frame and centre are mapped from the scene's space to the display's. Portrait: unchanged. GLASS, when it is asked for,
 * is the size of the screen that scene is on: of a phone with two not the main one while the other is lit. */
static long tree_scene_on(CGSize *glass) {
    if (glass) *glass = UIScreen.mainScreen.bounds.size;
    for (UIScene *sc in UIApplication.sharedApplication.connectedScenes) {
        if (![sc isKindOfClass:[UIWindowScene class]] || sc.activationState == UISceneActivationStateUnattached) continue;
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
        long o = ((UIWindowScene *)sc).interfaceOrientation;   /* no @available: the observer link has no compiler-rt */
#pragma clang diagnostic pop
        if (o < 1 || o > 4) continue;
        if (glass) *glass = ((UIWindowScene *)sc).screen.bounds.size;
        return o;
    }
    return 1;
}
static long tree_scene_orientation(void) { return tree_scene_on(NULL); }
static CGPoint tree_point_to_display(CGPoint p, long o, double W, double H) {
    switch (o) {
    case 3: return CGPointMake(W - p.y, p.x);   /* C98: UIInterfaceOrientationLandscapeRight = 3, scene top at the display's right */
    case 4: return CGPointMake(p.y, H - p.x);   /* LandscapeLeft = 4 */
    case 2: return CGPointMake(W - p.x, H - p.y);
    default: return p;
    }
}
static void tree_to_display(NSMutableDictionary *result) {
    CGSize glass; long o = tree_scene_on(&glass);
    if (o == 1) return;
    double W = MIN(glass.width, glass.height), H = MAX(glass.width, glass.height);
    NSMutableArray *nodes = [NSMutableArray array];
    for (id n0 in result[@"nodes"]) {
        if (![n0 isKindOfClass:[NSDictionary class]]) { [nodes addObject:n0]; continue; }
        NSMutableDictionary *n = [n0 mutableCopy];
        NSArray *f = n[@"f"], *c = n[@"c"];
        if (f.count == 4) {
            CGPoint a = tree_point_to_display(CGPointMake([f[0] doubleValue], [f[1] doubleValue]), o, W, H);
            CGPoint b = tree_point_to_display(CGPointMake([f[0] doubleValue] + [f[2] doubleValue], [f[1] doubleValue] + [f[3] doubleValue]), o, W, H);
            n[@"f"] = @[tree_num(MIN(a.x, b.x)), tree_num(MIN(a.y, b.y)), tree_num(fabs(b.x - a.x)), tree_num(fabs(b.y - a.y))];
        }
        if (c.count == 2) {
            CGPoint d = tree_point_to_display(CGPointMake([c[0] doubleValue], [c[1] doubleValue]), o, W, H);
            n[@"c"] = @[tree_num(d.x), tree_num(d.y)];
        }
        [nodes addObject:n];
    }
    result[@"nodes"] = nodes;
    /* perf(ax): the scroll views are in the scene's space like the nodes were: the visible frame as a rect, each axis's direction as a vector */
    NSMutableArray *scrollers = [NSMutableArray array];
    for (id s0 in result[@"scrollers"]) {
        if (![s0 isKindOfClass:[NSDictionary class]]) continue;
        NSMutableDictionary *sc = [s0 mutableCopy];
        NSArray *f = sc[@"f"];
        if (f.count == 4) {
            CGPoint a = tree_point_to_display(CGPointMake([f[0] doubleValue], [f[1] doubleValue]), o, W, H);
            CGPoint b = tree_point_to_display(CGPointMake([f[0] doubleValue] + [f[2] doubleValue], [f[1] doubleValue] + [f[3] doubleValue]), o, W, H);
            sc[@"f"] = @[tree_num(MIN(a.x, b.x)), tree_num(MIN(a.y, b.y)), tree_num(fabs(b.x - a.x)), tree_num(fabs(b.y - a.y))];
        }
        NSMutableArray *axes = [NSMutableArray array];
        CGPoint zero = tree_point_to_display(CGPointZero, o, W, H);
        for (NSDictionary *ax0 in sc[@"axes"]) {
            NSMutableDictionary *ax = [ax0 mutableCopy];
            NSArray *d = ax[@"d"];
            if (d.count == 2) {
                CGPoint v = tree_point_to_display(CGPointMake([d[0] doubleValue], [d[1] doubleValue]), o, W, H);
                ax[@"d"] = @[tree_num(v.x - zero.x), tree_num(v.y - zero.y)];
            }
            [axes addObject:ax];
        }
        sc[@"axes"] = axes;
        [scrollers addObject:sc];
    }
    if (scrollers.count) result[@"scrollers"] = scrollers;
    result[@"scene_orientation"] = @(o);
    result[@"space"] = @"display";
}

/* lab 2 t61 C169: whether the app shows a hosted view at each point. A view service's scene (document picker or browser, Save
 * Password, share sheets) is drawn through a remote view in the app's hierarchy, and the CLI lists the service's own tree above the
 * app's (C96). The app can cover that remote view with its own content (MEASURED t61, ShapeScript: the app's menu alert over the
 * hosted UIDocumentBrowser, whose "Search" and "Create Document" were still listed as visible and topmost). argument "x,y;x,y..."
 * in display points; per point 1 = the topmost window's hit test lands in remote content (a CALayerHost in the hit view's
 * layer subtree, or a *RemoteView* class on its chain), 0 = app content, -1 = no window answers. remote_views = remote views shown in the app's visible windows. */
/* remote content reaches the app as a CALayerHost (QuartzCore's host of another process's context): MEASURED t61 ShapeScript, the
 * app's hit test over the hosted document browser answers a plain UIView, no *RemoteView* class on its chain */
static BOOL layer_hosts_remote(CALayer *l, int depth) {
    if (!l || depth > 6) return NO;
    if (strstr(class_getName([l class]), "LayerHost")) return YES;
    for (CALayer *c in l.sublayers) if (layer_hosts_remote(c, depth + 1)) return YES;
    return NO;
}
static BOOL hit_is_remote(UIView *v) {
    if (v && layer_hosts_remote(v.layer, 0)) return YES;
    for (int k = 0; v && k < 64; v = v.superview, k++)
        if (strstr(class_getName([v class]), "RemoteView")) return YES;
    return NO;
}
static NSUInteger count_remote_views(UIView *v, int depth, NSUInteger *budget) {
    if (!v || v.hidden || v.alpha <= 0.01 || depth > 64 || !*budget) return 0;
    (*budget)--;
    if (strstr(class_getName([v class]), "RemoteView") || strstr(class_getName([v.layer class]), "LayerHost")) return 1;
    for (CALayer *c in v.layer.sublayers) if (strstr(class_getName([c class]), "LayerHost")) return 1;
    NSUInteger n = 0;
    for (UIView *c in v.subviews) n += count_remote_views(c, depth + 1, budget);
    return n;
}
static void hitremote_into(NSMutableDictionary *result, NSString *argument) {
    NSMutableArray<UIWindow *> *wins = [NSMutableArray array];
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"
    for (UIWindow *w in UIApplication.sharedApplication.windows) if (![wins containsObject:w]) [wins addObject:w];
#pragma clang diagnostic pop
    SEL all_windows = NSSelectorFromString(@"allWindowsIncludingInternalWindows:onlyVisibleWindows:");
    if ([UIWindow respondsToSelector:all_windows]) {
        NSArray *(*send)(id, SEL, BOOL, BOOL) = (NSArray *(*)(id, SEL, BOOL, BOOL))objc_msgSend;
        for (UIWindow *w in send([UIWindow class], all_windows, YES, NO)) if (![wins containsObject:w]) [wins addObject:w];
    }
    NSMutableArray<UIWindow *> *shown = [NSMutableArray array];
    for (UIWindow *w in wins) {
        NSInteger st = w.windowScene ? (NSInteger)w.windowScene.activationState : -9;
        if (!w.hidden && w.alpha > 0.01 && st != UISceneActivationStateBackground && st != UISceneActivationStateUnattached) [shown addObject:w];
    }
    [shown sortWithOptions:NSSortStable usingComparator:^NSComparisonResult(UIWindow *a, UIWindow *b) {
        return a.windowLevel > b.windowLevel ? NSOrderedAscending : a.windowLevel < b.windowLevel ? NSOrderedDescending : NSOrderedSame;
    }];
    NSUInteger budget = 20000, remote = 0;
    for (UIWindow *w in shown) remote += count_remote_views(w, 0, &budget);
    NSMutableArray *answers = [NSMutableArray array], *hits = [NSMutableArray array];
    for (NSString *pair in [argument componentsSeparatedByString:@";"]) {
        NSArray *xy = [pair componentsSeparatedByString:@","];
        if (xy.count != 2) continue;
        CGPoint pt = CGPointMake([xy[0] doubleValue], [xy[1] doubleValue]);
        int answer = -1; const char *cls = "-";
        for (UIWindow *w in shown) {
            CGPoint lp = [w convertPoint:pt fromWindow:nil];
            if (![w pointInside:lp withEvent:nil]) continue;
            UIView *h = [w hitTest:lp withEvent:nil];
            if (!h) continue;
            answer = hit_is_remote(h) ? 1 : 0; cls = class_getName([h class]);
            break;
        }
        [answers addObject:@(answer)]; [hits addObject:@(cls)];
        if (answers.count >= 400) break;
    }
    result[@"status"] = @"ok";
    result[@"remote_views"] = @(remote);
    result[@"answers"] = answers;
    result[@"hit_classes"] = hits;
}
/* lab 2 t116: where each remote view the app shows sits on the display. A remote view controller's hosted window (a custom keyboard
 * extension's _UIHostedWindow) is the size of its _UIRemoteView and starts at (0,0) in its own process, so its hosted tree (C96)
 * lists nodes relative to that window (MEASURED t116, Scribe: key "H" at y=127 in its 270-pt window; on the display y=658, the
 * remote view's origin being 529). The app answers each layer host (QuartzCore's host of another process's context) in its visible
 * windows with that context id and its frame in display points; the CLI moves a hosted window's nodes by the origin of the host
 * whose context is that window's. */
static void remote_hosts_walk(UIView *v, UIWindow *w, int depth, NSUInteger *budget, NSMutableArray *out) {
    if (!v || v.hidden || v.alpha <= 0.01 || depth > 64 || !*budget || out.count >= 32) return;
    (*budget)--;
    NSMutableArray *layers = [NSMutableArray arrayWithObject:v.layer];
    for (CALayer *c in v.layer.sublayers) [layers addObject:c];
    for (CALayer *l in layers) {
        if (!strstr(class_getName([l class]), "LayerHost") || ![l respondsToSelector:@selector(contextId)]) continue;
        uint32_t ctx = ((uint32_t (*)(id, SEL))objc_msgSend)(l, @selector(contextId));
        if (!ctx) continue;
        CGRect r = [w convertRect:[l convertRect:l.bounds toLayer:w.layer] toWindow:nil];
        [out addObject:@{@"ctx": @(ctx), @"cls": @(class_getName([v class])),
                         @"f": @[tree_num(r.origin.x), tree_num(r.origin.y), tree_num(r.size.width), tree_num(r.size.height)]}];
    }
    for (UIView *c in v.subviews) remote_hosts_walk(c, w, depth + 1, budget, out);
}
static void remotehosts_into(NSMutableDictionary *result) {
    NSMutableArray<UIWindow *> *wins = [NSMutableArray array];
    SEL all_windows = NSSelectorFromString(@"allWindowsIncludingInternalWindows:onlyVisibleWindows:");
    if ([UIWindow respondsToSelector:all_windows]) {
        NSArray *(*send)(id, SEL, BOOL, BOOL) = (NSArray *(*)(id, SEL, BOOL, BOOL))objc_msgSend;
        for (UIWindow *w in send([UIWindow class], all_windows, YES, NO)) if (![wins containsObject:w]) [wins addObject:w];
    }
    NSMutableArray *hosts = [NSMutableArray array];
    NSUInteger budget = 20000;
    for (UIWindow *w in wins) {
        NSInteger st = w.windowScene ? (NSInteger)w.windowScene.activationState : -9;
        if (w.hidden || w.alpha <= 0.01 || st == UISceneActivationStateBackground || st == UISceneActivationStateUnattached) continue;
        remote_hosts_walk(w, w, 0, &budget, hosts);
    }
    result[@"status"] = @"ok";
    result[@"hosts"] = hosts;
}
/* lab 4 L4-0196: per-frame layer export for `frostline motion` (app observer only, never the hosted
 * tree, whose link has no QuartzCore).
 *
 * Verb "motion" on the text command channel: argument "start [layers=N] [frames=N] [bytes=N]" or "stop" or "status".
 * Off by default and free when off: nothing exists until "start" adds one CADisplayLink to the main run loop.
 *
 * Every display-link tick walks the app's visible windows' layer trees (depth first, at most `layers` layers) and writes the
 * layers whose presentation values changed since the previous tick to /frames/frostline-motion.jsonl (one JSON object per
 * line). A layer that something moves, itself or an ancestor, is read through -presentationLayer (ms_moves), so the values are what the
 * render server draws at that media time (the same evaluation, INFERRED from CA's model; DisplayHost composes the app's committed tree
 * plus those animations); other layers are read from the model tree.
 *   {"k":"meta",...}                      once per segment: pid, screen, orientation, caps, clocks
 *   {"k":"L","id":7,"p":3,"c":"CALayer","v":"UILabel","ax":"Card","ai":"card","n":"name"}   first sight of a layer (and per segment)
 *   {"k":"F","n":12,"t":<CACurrentMediaTime>,"m":<CLOCK_MONOTONIC s>,"ts":<link.timestamp>,"tt":<link.targetTimestamp>,
 *    "nl":<layers walked>,"us":<walk microseconds>,"ch":[[id,x,y,w,h,opacity,eff_opacity,sx,sy,rot,tx,ty,hidden],...],"gone":[ids]}
 *   {"k":"end",...}                       on stop: counts and the walk cost
 * Frame = the layer's bounds converted to window coordinates (screen points, portrait scene space); transform = its own
 * CATransform3D's 2D part decomposed (scale x/y, rotation radians, translation). Ids are per layer object for its lifetime.
 *
 * Caps: layers per tick (default 2000; MEASURED an RN app detail page ~1500 layers, 0.94 ms per 600-layer walk), frames (default 36000; the sampler stops itself), bytes (default 64 MB): a ring of two
 * segments, frostline-motion.jsonl rotated to frostline-motion.1.jsonl at half the cap, each new segment starting with meta,
 * every known layer and a full keyframe, so the newest data is always kept. */
#if !FROSTLINE_HOSTED_TREE
#include <time.h>
#define MS_MAX_IDS 32768
static struct {
    id link; FILE *f; int on; long cap_layers, cap_frames, cap_bytes; long frames, seg_bytes, total_bytes, segments, walked, emitted;
    long lab_emitted, truncated_layers; double walk_us_sum, walk_us_max; double (*media)(void); double t_start, t_end; long seq;
    float prev[MS_MAX_IDS][13]; uint32_t seen[MS_MAX_IDS]; uint8_t known[MS_MAX_IDS]; uint32_t next_id; int keyframe; char stop_reason[48];
    NSMutableArray *layer_lines;   /* every L record so far, re-emitted at each segment start */
} ms;
static const void *ms_key = &ms_key;
@interface FLMotionTarget : NSObject - (void)tick:(id)link; @end
static double ms_mono(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec + t.tv_nsec / 1e9; }
static void ms_write(const char *s, size_t n) {
    if (!ms.f) return;
    fwrite(s, 1, n, ms.f); ms.seg_bytes += (long)n; ms.total_bytes += (long)n;
}
static void ms_json_str(NSMutableString *o, NSString *s) {
    [o appendString:@"\""];
    for (NSUInteger i = 0; i < s.length && i < 160; i++) {
        unichar c = [s characterAtIndex:i];
        if (c == '"' || c == '\\') [o appendFormat:@"\\%C", c];
        else if (c < 0x20) [o appendFormat:@"\\u%04x", c];
        else [o appendFormat:@"%C", c];
    }
    [o appendString:@"\""];
}
static void ms_meta(void) {
    CGSize glass; long o = tree_scene_on(&glass);
    char b[512];
    int n = snprintf(b, sizeof(b), "{\"k\":\"meta\",\"v\":1,\"pid\":%d,\"seg\":%ld,\"screen\":[%.1f,%.1f],\"scale\":%.1f,"
        "\"orientation\":%ld,\"t\":%.6f,\"m\":%.6f,\"caps\":{\"layers\":%ld,\"frames\":%ld,\"bytes\":%ld}}\n",
        (int)getpid(), ms.segments, glass.width, glass.height, UIScreen.mainScreen.scale, o,
        ms.media ? ms.media() : 0, ms_mono(), ms.cap_layers, ms.cap_frames, ms.cap_bytes);
    ms_write(b, (size_t)n);
}
static void ms_open_segment(void) {
    if (ms.f) { fclose(ms.f); ms.f = NULL; rename("/frames/frostline-motion.jsonl", "/frames/frostline-motion.1.jsonl"); }
    ms.f = fopen("/frames/frostline-motion.jsonl", "w");
    if (!ms.f) return;
    setvbuf(ms.f, NULL, _IOFBF, 1 << 18);
    ms.seg_bytes = 0; ms.segments++;
    ms_meta();
    for (NSString *line in ms.layer_lines) { NSData *d = [line dataUsingEncoding:NSUTF8StringEncoding]; ms_write(d.bytes, d.length); }
    ms.keyframe = 1;
}
static uint32_t ms_id(CALayer *l) {
    NSNumber *v = objc_getAssociatedObject(l, ms_key);
    if (v) return (uint32_t)v.unsignedIntValue;
    if (ms.next_id + 1 >= MS_MAX_IDS) return 0;
    uint32_t i = ++ms.next_id;
    objc_setAssociatedObject(l, ms_key, @(i), OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    return i;
}
static void ms_layer_record(CALayer *l, uint32_t i, uint32_t parent) {
    NSMutableString *o = [NSMutableString stringWithFormat:@"{\"k\":\"L\",\"id\":%u,\"p\":%u,\"c\":", i, parent];
    ms_json_str(o, @(class_getName(object_getClass(l))));
    id d = l.delegate;
    if ([d isKindOfClass:[UIView class]]) {
        UIView *v = d;
        [o appendString:@",\"v\":"]; ms_json_str(o, @(class_getName(object_getClass(v))));
        NSString *ax = nil, *text = nil, *ai = nil;
        @try { ax = v.accessibilityLabel; text = tree_text(v); ai = v.accessibilityIdentifier; } @catch (NSException *x) {}
        if ([v isKindOfClass:[UITextField class]] && ((UITextField *)v).isSecureTextEntry) text = nil;   /* never a secret */
        if (secure_input(v)) { ax = nil; text = nil; }
        if ([ax isKindOfClass:[NSString class]] && ax.length) { [o appendString:@",\"ax\":"]; ms_json_str(o, ax); }
        if ([text isKindOfClass:[NSString class]] && text.length && ![text isEqual:ax]) { [o appendString:@",\"tx\":"]; ms_json_str(o, text); }
        if ([ai isKindOfClass:[NSString class]] && ai.length) { [o appendString:@",\"ai\":"]; ms_json_str(o, ai); }
    }
    if (l.name.length) { [o appendString:@",\"n\":"]; ms_json_str(o, l.name); }
    [o appendString:@"}\n"];
    [ms.layer_lines addObject:o];
    NSData *data = [o dataUsingEncoding:NSUTF8StringEncoding]; ms_write(data.bytes, data.length);
    ms.known[i] = 1; ms.lab_emitted++;
}
typedef struct { NSMutableString *ch; long count; CGPoint at; } ms_walk_t;   /* at: the window layer's own place on the screen */
/* Does something move this layer on the screen? A CA animation, or a presentation modifier: UIKit slides the pages of a push, a pop and the
 * zoom transition and opens its menus with modifiers and no animation key, the model values being the end from the first tick. Asking for keys
 * alone, those looked like jumps (MEASURED on 26.5 over 8 movements: the keys miss 1 to 948 layer reads each, keys and modifiers 0 to 6). */
@interface CALayer (FrostlineModifiers)
- (NSArray *)presentationModifiers;
@end
static BOOL ms_moves(CALayer *l) {
    static int asks = -1; if (asks < 0) asks = [CALayer instancesRespondToSelector:@selector(presentationModifiers)];
    return l.animationKeys.count > 0 || (asks && l.presentationModifiers.count > 0);
}
static void ms_walk(CALayer *l, CALayer *root, uint32_t parent, BOOL anim, float eo, int depth, ms_walk_t *w) {
    if (w->count >= ms.cap_layers) { ms.truncated_layers++; return; }
    uint32_t i = ms_id(l);
    if (!i) return;
    w->count++;
    if (!ms.known[i]) ms_layer_record(l, i, parent);
    BOOL a = anim || ms_moves(l);
    CALayer *p = a ? (l.presentationLayer ?: l) : l;
    CALayer *r = a ? (root.presentationLayer ?: root) : root;
    CGRect f = [p convertRect:p.bounds toLayer:r];
    CGPoint ro = a ? r.frame.origin : w->at;   /* asked once per window for what stands still: most layers, most of the time */
    CATransform3D m = p.transform;
    double sx = sqrt(m.m11 * m.m11 + m.m12 * m.m12), rot = atan2(m.m12, m.m11), sy = sx > 1e-9 ? (m.m11 * m.m22 - m.m12 * m.m21) / sx : 0;
    float op = p.opacity, e = eo * op; BOOL hid = p.isHidden;
    float v[13] = {i, f.origin.x + ro.x, f.origin.y + ro.y, f.size.width, f.size.height, op, e, sx, sy, rot, m.m41, m.m42, hid};
    for (int k = 1; k < 13; k++) if (!isfinite(v[k])) v[k] = 0;
    BOOL changed = ms.keyframe || ms.seen[i] + 1 != (uint32_t)ms.seq;
    if (!changed) for (int k = 1; k < 13 && !changed; k++) {
        float tol = (k >= 5 && k <= 6) ? 0.0005f : (k >= 7 && k <= 9) ? 0.00005f : 0.005f;
        changed = fabsf(v[k] - ms.prev[i][k]) > tol;
    }
    ms.seen[i] = (uint32_t)ms.seq;
    if (changed) {
        memcpy(ms.prev[i], v, sizeof(v));
        [w->ch appendFormat:@"%s[%u,%.2f,%.2f,%.2f,%.2f,%.4f,%.4f,%.5f,%.5f,%.5f,%.2f,%.2f,%d]", w->ch.length ? "," : "", i,
            v[1], v[2], v[3], v[4], v[5], v[6], v[7], v[8], v[9], v[10], v[11], (int)hid];
        ms.emitted++;
    }
    if (hid || depth > 64) return;   /* a hidden subtree draws nothing: its root is reported hidden, its children are not walked */
    for (CALayer *s in l.sublayers) ms_walk(s, root, i, a, e, depth + 1, w);
}
static void ms_stop(const char *why);
@implementation FLMotionTarget
- (void)tick:(id)link {
    if (!ms.on) return;
    double t = ms.media ? ms.media() : 0, mono = ms_mono();
    uint64_t t0 = mach_absolute_time();
    ms.seq++;
    uint32_t prev_seq = (uint32_t)ms.seq - 1;
    ms_walk_t w = { [NSMutableString stringWithCapacity:4096], 0 };
    @autoreleasepool {
        NSMutableArray *windows = [NSMutableArray array];
        for (UIScene *scene in UIApplication.sharedApplication.connectedScenes) {
            if (![scene isKindOfClass:[UIWindowScene class]]) continue;
            for (UIWindow *win in ((UIWindowScene *)scene).windows) if (!win.hidden && win.alpha > 0) [windows addObject:win];
        }
        [windows sortWithOptions:NSSortStable usingComparator:^NSComparisonResult(UIWindow *a, UIWindow *b) {
            return a.windowLevel < b.windowLevel ? NSOrderedAscending : a.windowLevel > b.windowLevel ? NSOrderedDescending : NSOrderedSame; }];
        @try { for (UIWindow *win in windows) { w.at = win.layer.frame.origin; ms_walk(win.layer, win.layer, 0, NO, 1.0f, 0, &w); } }
        @catch (NSException *x) { fprintf(stderr, "frostline-motion walk exception %s\n", x.name.UTF8String ?: "?"); }
    }
    /* layers seen last tick and not this one */
    NSMutableString *gone = nil;
    for (uint32_t i = 1; i <= ms.next_id; i++) if (ms.seen[i] == prev_seq && prev_seq) { if (!gone) gone = [NSMutableString string]; [gone appendFormat:@"%s%u", gone.length ? "," : "", i]; }
    double us = ms_since(t0) * 1000.0;
    ms.walk_us_sum += us; if (us > ms.walk_us_max) ms.walk_us_max = us; ms.walked += w.count;
    double ts = [[link valueForKey:@"timestamp"] doubleValue], tt = [[link valueForKey:@"targetTimestamp"] doubleValue];
    NSString *line = [NSString stringWithFormat:@"{\"k\":\"F\",\"n\":%ld,\"t\":%.6f,\"m\":%.6f,\"ts\":%.6f,\"tt\":%.6f,\"nl\":%ld,\"us\":%.0f,\"ch\":[%@]%@%@}\n",
        ms.seq, t, mono, ts, tt, w.count, us, w.ch, gone ? @",\"gone\":[" : @"", gone ? [gone stringByAppendingString:@"]"] : @""];
    NSData *d = [line dataUsingEncoding:NSUTF8StringEncoding];
    ms.keyframe = 0;
    ms_write(d.bytes, d.length);
    ms.frames++; ms.t_end = t;
    if (ms.frames % 30 == 0 && ms.f) fflush(ms.f);
    if (ms.seg_bytes >= ms.cap_bytes / 2) ms_open_segment();
    if (ms.frames >= ms.cap_frames) ms_stop("frames-cap");
}
@end
static NSDictionary *ms_stats(void) {
    return @{@"on": @(ms.on), @"frames": @(ms.frames), @"bytes": @(ms.total_bytes), @"segments": @(ms.segments), @"layers": @(ms.next_id),
             @"walked_per_frame": @(ms.frames ? (double)ms.walked / ms.frames : 0), @"changes": @(ms.emitted),
             @"walk_us_mean": @(ms.frames ? round(ms.walk_us_sum / ms.frames) : 0), @"walk_us_max": @(round(ms.walk_us_max)),
             @"truncated_layers": @(ms.truncated_layers), @"t_start": @(ms.t_start), @"t_end": @(ms.t_end),
             @"stop_reason": @(ms.stop_reason), @"file": @"/frames/frostline-motion.jsonl"};
}
static void ms_stop(const char *why) {
    if (!ms.on) return;
    ms.on = 0;
    [ms.link invalidate]; ms.link = nil;
    snprintf(ms.stop_reason, sizeof(ms.stop_reason), "%s", why);
    if (ms.f) {
        char b[400];
        int n = snprintf(b, sizeof(b), "{\"k\":\"end\",\"why\":\"%s\",\"frames\":%ld,\"bytes\":%ld,\"layers\":%u,\"walk_us_mean\":%.0f,"
            "\"walk_us_max\":%.0f,\"truncated_layers\":%ld}\n", why, ms.frames, ms.total_bytes, ms.next_id,
            ms.frames ? ms.walk_us_sum / ms.frames : 0, ms.walk_us_max, ms.truncated_layers);
        ms_write(b, (size_t)n); fclose(ms.f); ms.f = NULL;
    }
    fprintf(stderr, "frostline-motion stop why=%s frames=%ld bytes=%ld walk_us_mean=%.0f\n", why, ms.frames, ms.total_bytes,
            ms.frames ? ms.walk_us_sum / ms.frames : 0);
}
static long ms_arg(NSString *argument, NSString *name, long dflt, long lo, long hi) {
    NSRange r = [argument rangeOfString:[name stringByAppendingString:@"="]];
    if (r.location == NSNotFound) return dflt;
    long v = [[argument substringFromIndex:NSMaxRange(r)] integerValue];
    return v < lo ? lo : v > hi ? hi : v;
}
static void motion_into(NSMutableDictionary *result, NSString *argument) {
    if ([argument hasPrefix:@"stop"]) { ms_stop("stop"); [result addEntriesFromDictionary:ms_stats()]; result[@"status"] = @"ok"; return; }
    if ([argument hasPrefix:@"status"]) { [result addEntriesFromDictionary:ms_stats()]; result[@"status"] = @"ok"; return; }
    if (![argument hasPrefix:@"start"]) { result[@"status"] = @"usage: start|stop|status"; return; }
    if (ms.on) ms_stop("restart");
    Class linkClass = NSClassFromString(@"CADisplayLink");
    if (!ms.media) *(void **)&ms.media = dlsym(RTLD_DEFAULT, "CACurrentMediaTime");
    if (!linkClass || !ms.media) { result[@"status"] = @"unavailable (no CADisplayLink)"; return; }
    long L = ms_arg(argument, @"layers", 2000, 1, 8000), F = ms_arg(argument, @"frames", 36000, 1, 360000), B = ms_arg(argument, @"bytes", 64 << 20, 1 << 20, 512 << 20);
    /* a fresh export: forget every id (the associated numbers stay on the layers, so ids keep counting up) */
    memset(ms.seen, 0, sizeof(ms.seen)); memset(ms.known, 0, sizeof(ms.known));
    ms.cap_layers = L; ms.cap_frames = F; ms.cap_bytes = B;
    ms.frames = ms.total_bytes = ms.segments = ms.walked = ms.emitted = ms.lab_emitted = ms.truncated_layers = 0; ms.seq = 0;
    ms.walk_us_sum = ms.walk_us_max = 0; ms.stop_reason[0] = 0; ms.layer_lines = [NSMutableArray array];
    unlink("/frames/frostline-motion.1.jsonl");
    ms_open_segment();
    if (!ms.f) { result[@"status"] = [NSString stringWithFormat:@"cannot write /frames/frostline-motion.jsonl (errno %d)", errno]; return; }
    ms.t_start = ms.media();
    static FLMotionTarget *target; if (!target) target = [FLMotionTarget new];
    id link = ((id (*)(id, SEL, id, SEL))objc_msgSend)(linkClass, sel_registerName("displayLinkWithTarget:selector:"), target, @selector(tick:));
    ((void (*)(id, SEL, id, id))objc_msgSend)(link, sel_registerName("addToRunLoop:forMode:"), NSRunLoop.mainRunLoop, NSRunLoopCommonModes);
    ms.link = link; ms.on = 1;
    [result addEntriesFromDictionary:ms_stats()];
    result[@"status"] = @"ok";
    fprintf(stderr, "frostline-motion start layers=%ld frames=%ld bytes=%ld\n", L, F, B);
}
#endif

/* `key dismiss` (DESIGN-device-tools 1.8): the first responder resigns through the responder chain, and when one still holds
 * it every window of the app's scenes ends editing. When the keyboard was on screen the answer waits up to 1.5 s for UIKit's
 * did-hide notification, so the next read sees it gone. MEASURED lab 7 (4.38.34, ParityLab): the keyboard of a focused field
 * left the screen. No text is read. */
static int keyboard_on_screen(void) {   /* 1, 0, or -1 when this UIKit cannot say */
    Class keyboard = NSClassFromString(@"UIKeyboard");
    SEL on = sel_registerName("isOnScreen");
    if (!keyboard || ![keyboard respondsToSelector:on]) return -1;
    return ((BOOL (*)(id, SEL))objc_msgSend)(keyboard, on) ? 1 : 0;
}
static id keyboard_flag(int v) { return v < 0 ? (id)NSNull.null : v == 1 ? @YES : @NO; }   /* @YES/@NO: JSON true/false, never 0/1 */
static void keyboard_dismiss(int n, NSMutableDictionary *result, uint64_t start) {
    UIResponder *before = current_first_responder();
    int shown = keyboard_on_screen();
    result[@"first_responder"] = before != nil ? @YES : @NO;
    result[@"keyboard_before"] = keyboard_flag(shown);
    __block BOOL done = NO;
    __block id token = nil;
    void (^answer)(void) = ^{
        if (done) return;
        done = YES;
        if (token) [NSNotificationCenter.defaultCenter removeObserver:token];
        token = nil;
        int after = keyboard_on_screen();
        result[@"still_first_responder"] = current_first_responder() != nil ? @YES : @NO;
        result[@"keyboard_after"] = keyboard_flag(after);
        result[@"status"] = @"ok";
        result[@"run_ms"] = @(ms_since(start));
        fprintf(stderr, "frostline-text-cmd n=%d verb=keyboard-dismiss first_responder=%d still=%d keyboard=%d->%d\n", n,
                before != nil, [result[@"still_first_responder"] boolValue], shown, after);
        write_result(n, result);
    };
    if (shown == 1)   /* before the resign: a keyboard that hides at once still reports */
        token = [NSNotificationCenter.defaultCenter addObserverForName:UIKeyboardDidHideNotification object:nil
                                                                 queue:NSOperationQueue.mainQueue usingBlock:^(NSNotification *note) { (void)note; answer(); }];
    if (before) {
        [UIApplication.sharedApplication sendAction:@selector(resignFirstResponder) to:nil from:nil forEvent:nil];
        if (current_first_responder()) {
            for (UIScene *scene in UIApplication.sharedApplication.connectedScenes) {
                if (![scene isKindOfClass:[UIWindowScene class]]) continue;
                for (UIWindow *window in ((UIWindowScene *)scene).windows) [window endEditing:YES];
            }
        }
    }
    if (shown != 1 || keyboard_on_screen() == 0) { answer(); return; }
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 1500 * (int64_t)NSEC_PER_MSEC), dispatch_get_main_queue(), answer);
}

/* `device clipboard` (DESIGN-device-tools 1.7): the device's general pasteboard, served by its genuine pasted. Its text is the
 * user's data: it is answered (at most 64 KiB, cut on a character boundary) and never written to a log. A write carries its
 * UTF-8 byte count on the first line, so a command cut short is refused rather than half applied. MEASURED lab 7: a write here
 * is what the app's own paste control pastes. */
enum { PB_TEXT_MAX = 64 * 1024, PB_TYPES_MAX = 32, PB_TYPE_CHARS = 200 };
static NSString *pb_capped(NSString *s, NSUInteger limit, BOOL *cut) {
    NSUInteger bytes = [s lengthOfBytesUsingEncoding:NSUTF8StringEncoding];
    *cut = bytes > limit;
    if (!*cut) return s;
    NSUInteger len = MIN(s.length, limit);
    while (len > 0) {
        NSRange last = [s rangeOfComposedCharacterSequenceAtIndex:len - 1];
        if (NSMaxRange(last) > len) len = last.location;   /* never split a character */
        NSUInteger have = [[s substringToIndex:len] lengthOfBytesUsingEncoding:NSUTF8StringEncoding];
        if (have <= limit) break;
        len = MAX((NSUInteger)1, len * limit / have);
    }
    return [s substringToIndex:len];
}
/* A clipboard command is run, and answered, only while its caller still waits for it (S1 SEC-REV-2529): its first line is the
 * wall-clock millisecond the core stops waiting after, and its claim (.taken) is what the core removes when it gives up. A late
 * one is dropped: its text is neither applied nor written back into the frames folder.
 * BEGIN claim_pure: plain C, no UIKit; canon/go/adapters/ax/observer_claim_test.go compiles this region and runs it. BASE is
 * the folder and prefix of the command's files ("/frames/frostline-text"). */
static int claim_path(char *out, size_t size, const char *base, const char *kind, int n, const char *suffix) {
    int length = snprintf(out, size, "%s-%s-%d%s", base, kind, n, suffix);
    return length > 0 && (size_t)length < size;
}

static int claim_held(const char *base, int n) {
    char taken[256];
    return claim_path(taken, sizeof(taken), base, "cmd", n, ".taken") && access(taken, F_OK) == 0;
}

/* Whether command n is still wanted: before its deadline and still claimed. */
static int claim_wanted(const char *base, int n, long long deadline_ms, long long now_ms) {
    return deadline_ms > 0 && now_ms <= deadline_ms && claim_held(base, n);
}

/* After an answer is renamed into place: a claim that went meanwhile (the core gave up between the last check and the rename)
 * takes the answer with it, so its text does not stay. Says whether the answer stays. */
static int claim_keep_result(const char *base, int n) {
    if (claim_held(base, n)) return 1;
    char result[256];
    if (claim_path(result, sizeof(result), base, "result", n, ".json")) unlink(result);
    return 0;
}

/* A dropped command. While it is still claimed its caller may still wait, so it hears why: {"status":"expired"} with whether
 * the command ran, never any text, and not a silence that reads as an observer that is not running. Otherwise its files go
 * and nothing is written. */
static void claim_drop(const char *base, int n, int ran) {
    char path[256], tmp[272], line[80];
    if (claim_held(base, n) && claim_path(path, sizeof(path), base, "result", n, ".json") &&
        snprintf(tmp, sizeof(tmp), "%s.tmp", path) < (int)sizeof(tmp)) {
        int length = snprintf(line, sizeof(line), "{\"n\":%d,\"status\":\"expired\",\"ran\":%s}\n", n, ran ? "true" : "false");
        int fd = open(tmp, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
        if (fd >= 0) {
            ssize_t written = write(fd, line, (size_t)length);
            close(fd);
            if (written != length || rename(tmp, path) != 0) unlink(tmp);
        }
        if (claim_keep_result(base, n)) return;   /* the core reads it, then removes the command's files */
    }
    if (claim_path(path, sizeof(path), base, "cmd", n, ".started")) unlink(path);
    if (claim_path(path, sizeof(path), base, "cmd", n, ".taken")) unlink(path);
}
/* Reads a claimed command into buf (at most size - 1 bytes, then a NUL) and empties the claim: the core only
 * checks that .taken exists, so the command's text (a clipboard's, a field's) does not outlive the read, whatever then becomes
 * of the core that sent it. Says how many bytes it read, -1 when it could not. */
static ssize_t claim_take_text(const char *taken, char *buf, size_t size) {
    int fd = open(taken, O_RDWR | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0) return -1;
    ssize_t count = read(fd, buf, size - 1);
    if (count >= 0) {
        buf[count] = 0;
        int emptied = ftruncate(fd, 0);   /* the claim stays; its text goes */
        (void)emptied;
    }
    close(fd);
    return count;
}
/* END claim_pure */

static long long wall_ms(void) {
    struct timespec now = {0};
    clock_gettime(CLOCK_REALTIME, &now);
    return (long long)now.tv_sec * 1000 + now.tv_nsec / 1000000;
}

static void claim_base(char *out, size_t size) { snprintf(out, size, "/frames/%s", ti_prefix); }

static BOOL command_wanted(int n, long long deadline_ms) {
    char base[128];
    claim_base(base, sizeof(base));
    return claim_wanted(base, n, deadline_ms, wall_ms());
}

static void drop_command(int n, NSString *verb, BOOL ran) {
    char base[128];
    claim_base(base, sizeof(base));
    claim_drop(base, n, ran);
    fprintf(stderr, "frostline-text-cmd n=%d verb=%s status=expired ran=%d\n", n, verb.UTF8String, ran);
}

/* write_result for a command its caller may have given up on: the answer does not outlive the claim. */
static void write_claimed_result(int n, NSDictionary *result) {
    write_result(n, result);
    char base[128];
    claim_base(base, sizeof(base));
    claim_keep_result(base, n);
}

/* "DEADLINE\nREST": the deadline (0 when there is none or it is not a number) and the rest. */
static long long command_deadline(NSString *argument, NSString **rest) {
    NSRange line = [argument rangeOfString:@"\n"];
    NSString *head = line.location == NSNotFound ? argument : [argument substringToIndex:line.location];
    *rest = line.location == NSNotFound ? @"" : [argument substringFromIndex:NSMaxRange(line)];
    if (!head.length || head.length > 15 || [head rangeOfCharacterFromSet:NSCharacterSet.decimalDigitCharacterSet.invertedSet].location != NSNotFound)
        return 0;
    return head.longLongValue;
}

static void pasteboard_read(NSMutableDictionary *result) {
    UIPasteboard *pb = UIPasteboard.generalPasteboard;
    NSMutableArray *types = [NSMutableArray array];
    for (NSString *type in pb.pasteboardTypes) {
        if (types.count >= PB_TYPES_MAX) break;
        if ([type isKindOfClass:NSString.class]) [types addObject:type.length > PB_TYPE_CHARS ? [type substringToIndex:PB_TYPE_CHARS] : type];
    }
    NSString *text = pb.hasStrings ? pb.string : nil;
    if (!text && pb.hasURLs) text = pb.URL.absoluteString;
    BOOL cut = NO;
    result[@"change_count"] = @(pb.changeCount);
    result[@"types"] = types;
    result[@"has_strings"] = @(pb.hasStrings);
    result[@"has_urls"] = @(pb.hasURLs);
    result[@"has_images"] = @(pb.hasImages);
    result[@"text"] = text ? pb_capped(text, PB_TEXT_MAX, &cut) : (id)NSNull.null;
    result[@"text_bytes"] = @([text lengthOfBytesUsingEncoding:NSUTF8StringEncoding]);
    result[@"truncated"] = @(cut);
    result[@"status"] = @"ok";
}
static void pasteboard_write(NSMutableDictionary *result, NSString *argument) {
    NSRange line = [argument rangeOfString:@"\n"];
    NSString *count = line.location == NSNotFound ? nil : [argument substringToIndex:line.location];
    NSString *text = line.location == NSNotFound ? nil : [argument substringFromIndex:NSMaxRange(line)];
    NSCharacterSet *digits = NSCharacterSet.decimalDigitCharacterSet.invertedSet;
    if (!count.length || [count rangeOfCharacterFromSet:digits].location != NSNotFound ||
        (NSUInteger)count.longLongValue != [text lengthOfBytesUsingEncoding:NSUTF8StringEncoding]) {
        result[@"status"] = @"length-mismatch";
        return;
    }
    UIPasteboard *pb = UIPasteboard.generalPasteboard;
    if (text.length) pb.string = text;
    else pb.items = @[];
    result[@"change_count"] = @(pb.changeCount);
    result[@"status"] = @"ok";
}

/* `device shake` (DESIGN-device-tools 1.5): iOS 27's UIApplication has no -_sendMotionBegan:, so the shake goes through UIKit's
 * own motion event: subtype shake, shake state 1 then 0, each sent with -sendEvent: (motionBegan, then motionEnded, down the
 * responder chain to the key window, where RN's dev menu and shake-to-report SDKs listen). MEASURED lab 7: with text typed in a
 * field it raised UIKit's own "Undo Typing" alert. */
#include "../linux-ui-observer/fl_app_name.h"
/* device motion (linux-ui-observer/motion_sim.m, linked into the same library): the host's sensor sample, rest or status */
void fl_motion_command(NSString *argument, NSMutableDictionary *result);

static void shake(NSMutableDictionary *result) {
    UIApplication *app = UIApplication.sharedApplication;
    SEL eventSel = sel_registerName("_motionEvent"), subtypeSel = sel_registerName("_setSubtype:"), stateSel = sel_registerName("setShakeState:");
    id event = [app respondsToSelector:eventSel] ? ((id (*)(id, SEL))objc_msgSend)(app, eventSel) : nil;
    if (!event || ![event respondsToSelector:subtypeSel] || ![event respondsToSelector:stateSel]) {
        result[@"status"] = @"unsupported";
        return;
    }
    ((void (*)(id, SEL, long long))objc_msgSend)(event, subtypeSel, UIEventSubtypeMotionShake);
    ((void (*)(id, SEL, int))objc_msgSend)(event, stateSel, 1);
    [app sendEvent:event];
    ((void (*)(id, SEL, int))objc_msgSend)(event, stateSel, 0);
    [app sendEvent:event];
    result[@"route"] = @"motion-event";
    result[@"status"] = @"ok";
}

#include "backlight_level.h"

/* `device lock` / `device unlock` (STEAL-4 P4): what SpringBoard tells apps when the device locks and unlocks. There is no
 * SpringBoard here, so the app's observer sets and posts the same notify names: com.apple.springboard.lockstate and
 * com.apple.springboard.hasBlankedScreen (state 1 locked, 0 unlocked), and com.apple.springboard.lockcomplete once locked. The
 * scene goes to the background through the display host's Home path (the core does that half). The backlight level goes to 0
 * and back with them (backlight_level.h): UIKit ends its own animations at once on a dark screen. The tokens stay registered: notifyd
 * drops a name's state when its last registration goes, and an app reads the state with notify_get_state on its own token. */
static int lock_tokens[2] = {-1, -1};
static void lock_state(NSMutableDictionary *result, NSString *argument) {
    NSString *word = [argument stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceAndNewlineCharacterSet];
    int locked = [word isEqualToString:@"1"] ? 1 : [word isEqualToString:@"0"] ? 0 : -1;
    if (locked < 0) { result[@"status"] = @"bad-argument"; return; }
    static const char *const names[2] = {"com.apple.springboard.lockstate", "com.apple.springboard.hasBlankedScreen"};
    int failed = 0;
    for (int i = 0; i < 2; i++) {
        uint32_t s = NOTIFY_STATUS_OK;
        if (lock_tokens[i] < 0 && (s = notify_register_check(names[i], &lock_tokens[i])) != NOTIFY_STATUS_OK) lock_tokens[i] = -1;
        if (s == NOTIFY_STATUS_OK) s = notify_set_state(lock_tokens[i], (uint64_t)locked);
        if (s == NOTIFY_STATUS_OK) s = notify_post(names[i]);
        if (s != NOTIFY_STATUS_OK) failed++;
    }
    if (fl_backlight_set(locked ? 0 : fl_backlight_on()) != NOTIFY_STATUS_OK) failed++;
    if (locked && notify_post("com.apple.springboard.lockcomplete") != NOTIFY_STATUS_OK) failed++;
    result[@"locked"] = @(locked);
    result[@"status"] = failed ? @"notify-failed" : @"ok";
}

/* `device foreground`: UIKit gives the app's window a new CAContext when the scene returns to the foreground, and input plans
 * name the context they go to, so the core asks for the one the key window draws in now (0: no window has one). */
static void window_context(NSMutableDictionary *result) {
    UIWindow *window = nil;
    for (UIScene *scene in UIApplication.sharedApplication.connectedScenes) {
        if (![scene isKindOfClass:UIWindowScene.class] || scene.activationState == UISceneActivationStateBackground ||
            scene.activationState == UISceneActivationStateUnattached) continue;
        for (UIWindow *w in ((UIWindowScene *)scene).windows) if (w.isKeyWindow) window = w;
    }
    uint32_t context = 0;
    SEL contextSel = sel_registerName("_contextId");
    if (window && [window respondsToSelector:contextSel]) context = ((uint32_t (*)(id, SEL))objc_msgSend)(window, contextSel);
    result[@"context"] = @((unsigned long long)context);
    result[@"status"] = context ? @"ok" : @"none";
}

#if !FROSTLINE_HOSTED_TREE
#include "net_probe_transport.h"
#endif

/* steal-land-1 (universal links): the app's own `applinks:` associated domains, for the core to match an https link against.
 * Two places hold them: the code signature's entitlements, as the system reads them (SecTask, csops underneath), and the
 * __TEXT,__entitlements section of the main executable, where a simulator build keeps the entitlements its ad-hoc signature
 * cannot carry. The core treats the answer as the app's claim about itself: it only decides where that app's own link goes. */
#define APPLINKS_MAX 64
#define APPLINK_ENTRY_MAX 320
static void applinks_add(NSMutableOrderedSet *out, id value) {
    if (![value isKindOfClass:NSArray.class]) return;
    for (id entry in (NSArray *)value) {
        if (out.count >= APPLINKS_MAX) return;
        if ([entry isKindOfClass:NSString.class] && [entry hasPrefix:@"applinks:"] && [entry length] <= APPLINK_ENTRY_MAX) [out addObject:entry];
    }
}
static NSArray *own_applinks(void) {
    NSMutableOrderedSet *out = [NSMutableOrderedSet orderedSet];
    NSString *key = @"com.apple.developer.associated-domains";
    void *security = dlopen("/System/Library/Frameworks/Security.framework/Security", RTLD_LAZY | RTLD_LOCAL);
    void *(*create)(CFAllocatorRef) = security ? (void *(*)(CFAllocatorRef))dlsym(security, "SecTaskCreateFromSelf") : NULL;
    CFTypeRef (*copy)(void *, CFStringRef, CFErrorRef *) =
        security ? (CFTypeRef (*)(void *, CFStringRef, CFErrorRef *))dlsym(security, "SecTaskCopyValueForEntitlement") : NULL;
    if (create && copy) {
        void *task = create(NULL);
        if (task) {
            CFTypeRef value = copy(task, (__bridge CFStringRef)key, NULL);
            applinks_add(out, (__bridge_transfer id)value);
            CFRelease((CFTypeRef)task);
        }
    }
    for (uint32_t k = 0; k < _dyld_image_count(); k++) {
        const struct mach_header *mh = _dyld_get_image_header(k);
        if (!mh || mh->filetype != MH_EXECUTE || mh->magic != MH_MAGIC_64) continue;
        unsigned long size = 0;
        uint8_t *bytes = getsectiondata((const struct mach_header_64 *)mh, "__TEXT", "__entitlements", &size);
        if (bytes && size && size <= (1u << 20)) {
            NSData *data = [NSData dataWithBytesNoCopy:bytes length:size freeWhenDone:NO];
            id plist = [NSPropertyListSerialization propertyListWithData:data options:NSPropertyListImmutable format:NULL error:NULL];
            if ([plist isKindOfClass:NSDictionary.class]) applinks_add(out, plist[key]);
        }
        break;
    }
    return out.array;
}

typedef struct { uint64_t at; double real; } ti_claim_t;   /* when a command was claimed, on this process's clock and on the host's */

static void run_command_now(int n, NSString *verb, NSString *argument, ti_claim_t claimed) {
#if !FROSTLINE_HOSTED_TREE
    if ([verb isEqualToString:@"net-probe-origin-v1"]) {
        start_net_probe(n, argument);
        return;
    }
#endif
    double queued = ms_since(claimed.at);
    uint64_t start = mach_absolute_time();
    mark_started(n, queued);
    if (queued >= 1000 && [verb isEqualToString:@"tree"])
        observer_log("frostline-text-cmd n=%d verb=tree started queued_ms=%.0f\n", n, queued);
    NSMutableDictionary *result = [@{@"n": @(n), @"verb": verb ?: @"", @"queued_ms": @(queued)} mutableCopy];
    @try {
        if ([verb isEqualToString:@"open-url"]) {
            NSURL *url = [NSURL URLWithString:argument];
            NSString *scheme = url.scheme.lowercaseString;
            BOOL registered = NO;
            NSArray *types = [NSBundle.mainBundle objectForInfoDictionaryKey:@"CFBundleURLTypes"];
            if (scheme.length && [types isKindOfClass:NSArray.class]) {
                for (NSDictionary *entry in types) {
                    if (![entry isKindOfClass:NSDictionary.class]) continue;
                    NSArray *schemes = entry[@"CFBundleURLSchemes"];
                    if (![schemes isKindOfClass:NSArray.class]) continue;
                    for (NSString *declared in schemes) {
                        if ([declared isKindOfClass:NSString.class] && [declared.lowercaseString isEqualToString:scheme])
                            registered = YES;
                    }
                }
            }
            if (!registered) {
                result[@"status"] = @"unregistered-scheme";
                result[@"delivered"] = @NO;
                write_result(n, result);
                return;
            }
            [UIApplication.sharedApplication openURL:url options:@{} completionHandler:^(BOOL accepted) {
                result[@"status"] = @"ok";
                result[@"delivered"] = @(accepted);
                write_result(n, result);
            }];
            return;
        }
        if ([verb isEqualToString:@"applinks"]) {   /* steal-land-1: the app's universal-link domains, above */
            result[@"applinks"] = own_applinks();
            result[@"status"] = @"ok";
            write_result(n, result);
            return;
        }
        if ([verb isEqualToString:@"objc"]) {   /* canon4.10 diagnostic; P108: only with LINUX_UI_OBSERVER_DIAG_VERBS=1 (--diag-verbs) */
            const char *dv = getenv("LINUX_UI_OBSERVER_DIAG_VERBS");
            if (!dv || strcmp(dv, "1") != 0) { result[@"status"] = @"disabled (diagnostic verb; launch with --diag-verbs)"; write_result(n, result); return; }
            objc_into(result, argument);
            result[@"run_ms"] = @(ms_since(start));
            write_result(n, result);
            return;
        }
        if ([verb isEqualToString:@"webjs"]) {   /* L4-0109 diagnostic: a script in the tree's content world, on the latest tree's web views */
            const char *dv = getenv("LINUX_UI_OBSERVER_DIAG_VERBS");
            if (!dv || strcmp(dv, "1") != 0) { result[@"status"] = @"disabled (diagnostic verb; launch with --diag-verbs)"; write_result(n, result); return; }
            web_eval_into(result, argument, ^{ result[@"run_ms"] = @(ms_since(start)); write_result(n, result); });
            return;
        }
        if ([verb isEqualToString:@"keyboard-dismiss"]) {   /* answers itself, once the keyboard is gone */
            keyboard_dismiss(n, result, start);
            return;
        }
        if ([verb isEqualToString:@"pasteboard-read"] || [verb isEqualToString:@"pasteboard-write"]) {
            NSString *rest = nil;
            long long deadline = command_deadline(argument, &rest);
            if (!command_wanted(n, deadline)) { drop_command(n, verb, NO); return; }
            if ([verb isEqualToString:@"pasteboard-read"]) pasteboard_read(result);
            else pasteboard_write(result, rest);
            if (!command_wanted(n, deadline)) { drop_command(n, verb, YES); return; }   /* the text never reaches a file nobody reads */
            result[@"run_ms"] = @(ms_since(start));
            fprintf(stderr, "frostline-text-cmd n=%d verb=%s status=%s\n", n, verb.UTF8String, [result[@"status"] UTF8String]);   /* no text */
            write_claimed_result(n, result);
            return;
        }
        if ([verb isEqualToString:@"shake"] || [verb isEqualToString:@"window-context"] || [verb isEqualToString:@"lockstate"]) {
            if ([verb isEqualToString:@"shake"]) shake(result);
            else if ([verb isEqualToString:@"lockstate"]) lock_state(result, argument);
            else window_context(result);
            result[@"run_ms"] = @(ms_since(start));
            fprintf(stderr, "frostline-text-cmd n=%d verb=%s status=%s\n", n, verb.UTF8String, [result[@"status"] UTF8String]);   /* no text */
            write_result(n, result);
            return;
        }
        if ([verb isEqualToString:@"activate"]) {   /* lab 3 verdict31 0200: -accessibilityActivate on node i of the latest tree */
            activate_into(result, argument);
            result[@"run_ms"] = @(ms_since(start));
            fprintf(stderr, "frostline-text-cmd n=%d verb=activate status=%s cls=%s\n", n, [result[@"status"] UTF8String],
                    [result[@"cls"] UTF8String] ?: "-");
            write_result(n, result);
            return;
        }
        if ([verb isEqualToString:@"sensor-motion"]) {   /* steal-shims: frostline device motion */
            fl_motion_command(argument, result);
            result[@"run_ms"] = @(ms_since(start));
            fprintf(stderr, "frostline-text-cmd n=%d verb=sensor-motion status=%s\n", n, [result[@"status"] UTF8String]);
            write_result(n, result);
            return;
        }
        if ([verb isEqualToString:@"sensor-camera"]) {   /* steal-shims: frostline device camera (runtime/linux-camera, dlopened at the first) */
            static void (*camera)(NSString *, NSMutableDictionary *);
            static BOOL tried;
            if (!fl_app_is_theirs()) {   /* Apple's apps keep their own: the library is not loaded */
                result[@"status"] = @"ok";
                result[@"off"] = @"apple-app";
            } else if (!tried) {
                tried = YES;
                void *lib = dlopen("/bin/FrostlineCamera.dylib", RTLD_NOW | RTLD_LOCAL);
                camera = lib ? (void (*)(NSString *, NSMutableDictionary *))dlsym(lib, "fl_camera_command") : NULL;
            }
            if (!result[@"off"] && camera)
                camera(argument, result);
            else if (!result[@"off"]) {
                result[@"status"] = @"ok";
                result[@"off"] = @"no-library";
            }
            result[@"run_ms"] = @(ms_since(start));
            fprintf(stderr, "frostline-text-cmd n=%d verb=sensor-camera status=%s\n", n, [result[@"status"] UTF8String]);
            write_result(n, result);
            return;
        }
#if !FROSTLINE_HOSTED_TREE
        if ([verb isEqualToString:@"motion"]) {   /* lab 4 L4-0196: the per-frame layer export (motion_into) */
            motion_into(result, argument);
            result[@"run_ms"] = @(ms_since(start));
            write_result(n, result);
            return;
        }
#endif
        if ([verb isEqualToString:@"remotehosts"]) {   /* lab 2 t116 */
            remotehosts_into(result);
            result[@"run_ms"] = @(ms_since(start));
            write_result(n, result);
            return;
        }
        if ([verb isEqualToString:@"hitnodes"]) {   /* lab 2 t115 */
            hitnodes_into(result, argument);
            result[@"run_ms"] = @(ms_since(start));
            write_result(n, result);
            return;
        }
        if ([verb isEqualToString:@"hitremote"]) {   /* lab 2 t61 C169 */
            hitremote_into(result, argument);
            result[@"run_ms"] = @(ms_since(start));
            write_result(n, result);
            return;
        }
        if ([verb isEqualToString:@"tree"]) {
            ax_runtime_lazy_tree(argument);   /* lab 4 L4-0130: the first agent read switches the AX runtime on */
            ax_drawn_notes_install();   /* where UIKit loaded its bundles in the launch (axrt) */
            /* lab 4 L4-0175: "hash=<key>" (type's check only): secure inputs also report a keyed hash of their text */
            NSRange hk = [argument rangeOfString:@"hash="];
            NSString *key = nil;
            if (hk.location != NSNotFound) {
                NSString *rest = [argument substringFromIndex:NSMaxRange(hk)];
                NSRange sp = [rest rangeOfCharacterFromSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]];
                key = sp.location == NSNotFound ? rest : [rest substringToIndex:sp.location];
            }
            tree_hash_key = key.length ? key : nil;
            tree_hit_request = [[argument componentsSeparatedByCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]] containsObject:@"hit"];
            long waits = ax_word(argument.UTF8String, "wait=");   /* how long the reader waits for this look, in ms */
            double wait = waits ? (double)waits / 1000 : FROSTLINE_HOSTED_TREE ? 4 : 10;
            tree_into(result, [argument hasPrefix:@"all"], ax_budget(wait, fl_real_now() - claimed.real), ax_word(argument.UTF8String, "on="));
            result[@"caps"] = @[@"caret", @"empty", @"focus"];   /* hid-typing: the caret verb; "empty" and "fid" on every text input node, "focus" on the focused one */
            NSArray *webs = [argument containsString:@"noweb"] ? nil : tree_last_webviews;
            void (^finish)(void) = ^{
                tree_to_display(result);   /* C90 */
                result[@"run_ms"] = @(ms_since(start));
                fprintf(stderr, "frostline-text-cmd n=%d verb=tree status=ok nodes=%lu web=%lu queued_ms=%.0f run_ms=%.0f\n",
                        n, (unsigned long)[result[@"nodes"] count], (unsigned long)webs.count, queued, [result[@"run_ms"] doubleValue]);
                observer_log("frostline-text-cmd n=%d verb=tree status=ok nodes=%lu web=%lu queued_ms=%.0f run_ms=%.0f\n",
                             n, (unsigned long)[result[@"nodes"] count], (unsigned long)webs.count, queued, [result[@"run_ms"] doubleValue]);
                if (key && tree_hash_key == key) tree_hash_key = nil;   /* L4-0175: the key serves this read only */
                write_result(n, result);
            };
            if (webs.count) web_read(result, webs, finish);   /* L4-0109: async, bounded by FROSTLINE_WEB_TREE_MS */
            else finish();
            return;
        }
        UIResponder *responder = current_first_responder();
        BOOL query = [verb isEqualToString:@"query"];
        if (responder && !is_key_input(responder) && [responder isKindOfClass:[UIView class]]) {
            UIView *field = key_input_descendant((UIView *)responder, 0);
            if (field && query) {
                /* read-only: report the focused input component's backed field */
                result[@"field_class"] = @(class_getName([field class]));
                result[@"field_text"] = text_of(field) ?: @"<nil>";
                result[@"field_is_first_responder"] = @(field.isFirstResponder);
            } else if (field && [verb isEqualToString:@"caret"]) {
                responder = (UIResponder *)field;   /* hid-typing: the backed field's caret, without refocusing it */
            } else if (field) {
                /* An RN input component holds first responder: type into its backed
                 * field, as a user tapping the field would. */
                result[@"refocused_from"] = @(class_getName([responder class]));
                result[@"refocus_result"] = @([field becomeFirstResponder]);
                responder = field;
            }
        }
        result[@"responder"] = responder ? @(class_getName([responder class])) : @"<none>";
        if (ti_is_web_input(responder)) result[@"web_input"] = ti_web_secure < 0 ? @"unasked" : ti_web_secure ? @"secure" : @"plain";   /* a word, never text */
        if ([verb isEqualToString:@"caret"]) {   /* hid-typing: lengths and flags only, no before/after text */
            caret_into(result, argument, responder);
            result[@"still_first_responder"] = @(responder ? responder.isFirstResponder : NO);
            result[@"run_ms"] = @(ms_since(start));
            fprintf(stderr, "frostline-text-cmd n=%d verb=caret status=%s responder=%s\n", n, [result[@"status"] UTF8String],
                    [result[@"responder"] UTF8String] ?: "-");
            write_result(n, result);
            return;
        }
        NSString *before = text_of(responder);
        if (before) result[@"before"] = before;
        result[@"status"] = apply_verb(verb, argument, responder);
        NSString *after = text_of(responder);
        if (after) result[@"after"] = after;
        result[@"still_first_responder"] = @(responder ? responder.isFirstResponder : NO);
    } @catch (NSException *exception) {
        result[@"status"] = [@"exception:" stringByAppendingString:exception.name ?: @"?"];
        result[@"reason"] = exception.reason ?: @"";
    }
    result[@"run_ms"] = @(ms_since(start));
    /* canon4.26 (security, lab 2 t44): the stderr line carries the field's length, never its text, for every field (the CLI
     * reads the text from the result file in the prefix's frames tmpfs). FROSTLINE_TEXT_LOG=1 logs the text (diagnostic). */
    static int log_text = -1;
    if (log_text < 0) { const char *e = getenv("FROSTLINE_TEXT_LOG"); log_text = e && !strcmp(e, "1"); }
    NSString *after_log = result[@"after"] ? (log_text ? result[@"after"] : [NSString stringWithFormat:@"<%lu chars>", (unsigned long)[result[@"after"] length]]) : @"<nil>";
    fprintf(stderr, "frostline-text-cmd n=%d verb=%s status=%s responder=%s after=%s queued_ms=%.0f%s%s\n",
            n, verb.UTF8String ?: "", [result[@"status"] UTF8String] ?: "",
            [result[@"responder"] UTF8String] ?: "", after_log.UTF8String ?: "<nil>", queued,
            result[@"web_input"] ? " web_input=" : "", [result[@"web_input"] UTF8String] ?: "");
    write_result(n, result);
}

/* DJ friction B19 review (#1629): a text command on a focused web input first asks the page whether the field is secure (same rule as
 * the tree), then runs; every other command runs at once. ti_web_secure is set for that one command only. */
static void run_command(int n, NSString *verb, NSString *argument, ti_claim_t claimed) {
#if !FROSTLINE_HOSTED_TREE
    fl_press_question();   /* this turn of the main loop is ours, not the app's */
#endif
    BOOL text_verb = [verb isEqualToString:@"type"] || [verb isEqualToString:@"query"] || [verb isEqualToString:@"backspace"] ||
                     [verb isEqualToString:@"clear"] || [verb isEqualToString:@"return"];
    UIResponder *responder = text_verb ? current_first_responder() : nil;
    if (!text_verb || !ti_is_web_input(responder) || ![responder isKindOfClass:[UIView class]]) { ti_web_secure = -1; run_command_now(n, verb, argument, claimed); return; }
    ti_web_secure = -1;
    web_focus_secure((UIView *)responder, ^(BOOL secure) {
        ti_web_secure = secure ? 1 : 0;
        run_command_now(n, verb, argument, claimed);
        ti_web_secure = -1;
    });
}

/* lab 3 v170 (Track 6, idle wakeups): the channel thread waits for the next command on an inotify watch of /frames instead of
 * a 50 ms usleep poll. MEASURED on a still Settings screen (lab 3, k4426 + #1093): every app and hosted process ran the
 * poll, each tick a darlingserver timed wait (19/s per process, all timed out) plus a failed rename whose Darling vchroot
 * lookup lists /frames. The watch (IN_CREATE | IN_MOVED_TO; the CLI writes a dot-temp and renames it into place) is added
 * before the first claim, and only this process's "<prefix>-cmd-<n>.txt" names end the wait, so a command published at any
 * point wakes the thread at once. A 1 s re-check stays as a safety net.
 * lab 3 v176 (review of #1094): the watch is the shared fl_dir_watch.h (the plan reader's, PR #1093). A queue overflow or a lost
 * watch (directory moved, deleted or replaced) reopens the watch and claims at once, a dead descriptor cannot spin, and while
 * the watch cannot be armed the thread keeps the old 50 ms cadence. FROSTLINE_TEXT_POLL=1 keeps the old poll and opens
 * nothing; run.py puts it in DisplayHost's environment under its plain name (ROLLBACK_SWITCHES), so it reaches the app and
 * every hosted reader (view services such as DocumentManager.Service start from DisplayHost's environment snapshot). */
#include "../arm-iohid-transport/fl_dir_watch.h"

enum { TI_POLL_MS = 50, TI_WATCH_RECHECK_MS = 1000 };

/* Set by a piece of the observer that waits for a name in /frames of its own (rows_ahead.m): called on this thread, for every name. It costs no
 * thread of its own. With the poll (FROSTLINE_TEXT_POLL=1) no name is ever seen. */
void (*_Atomic fl_frames_named)(const char *name);

static int ti_watch_match(const char *name, void *unused) {   /* <prefix>-cmd-<n>.txt of this process */
    (void)unused;
    void (*named)(const char *) = fl_frames_named;
    if (named) named(name);
    size_t want = strlen(ti_prefix), len = strlen(name);
    return len > want + 9 && !strncmp(name, ti_prefix, want) && !strncmp(name + want, "-cmd-", 5) && !strcmp(name + len - 4, ".txt");
}

#if !FROSTLINE_HOSTED_TREE
void fl_net_command(NSString *verb, NSString *argument, NSMutableDictionary *result);
void fl_profile_command(NSString *verb, NSString *argument, NSMutableDictionary *result);
void fl_memory_command(NSString *verb, NSString *argument, NSMutableDictionary *result);
void fl_background_command(NSString *verb, NSString *argument, NSMutableDictionary *result);
void fl_web_command(NSString *verb, NSString *argument, NSMutableDictionary *result);
void fl_haptics_command(NSString *verb, NSString *argument, NSMutableDictionary *result);
void fl_line_command(NSString *verb, NSString *argument, NSMutableDictionary *result);
static void run_net_command(int n, NSString *verb, NSString *argument, ti_claim_t claimed) {
    @autoreleasepool {
        double queued = ms_since(claimed.at);
        mark_started(n, queued);
        NSMutableDictionary *result = [@{@"n": @(n), @"verb": verb, @"queued_ms": @(queued)} mutableCopy];
        @try {
            if ([verb hasPrefix:@"net-"]) fl_net_command(verb, argument, result);
            else if ([verb hasPrefix:@"memory-"]) fl_memory_command(verb, argument, result);
            else if ([verb hasPrefix:@"task-"]) fl_background_command(verb, argument, result);
            else if ([verb hasPrefix:@"web-"]) fl_web_command(verb, argument, result);
            else if ([verb hasPrefix:@"haptics-"]) fl_haptics_command(verb, argument, result);
            else if ([verb hasPrefix:@"line-"]) fl_line_command(verb, argument, result);
            else fl_profile_command(verb, argument, result);
        } @catch (NSException *e) { result[@"status"] = @"exception"; }
        fprintf(stderr, "frostline-text-cmd n=%d verb=%s status=%s\n", n, verb.UTF8String, [result[@"status"] UTF8String]);   /* no address */
        write_claimed_result(n, result);   /* an answer nobody waits for does not stay in /frames */
    }
}
#endif

static void *text_channel(void *unused) {
    (void)unused;
    static fl_dir_watch watch;   /* opened before the first claim: no command published after this point is missed */
    fl_dir_watch_init(&watch, "/frames", FL_IN_MOVED_TO | FL_IN_CREATE, "text", getenv("FROSTLINE_TEXT_POLL"));
    fprintf(stderr, "frostline-text-cmd channel started path=/frames/%s-cmd-<n>.txt wait=%s\n", ti_prefix,
            watch.forced ? "poll" : fl_dir_watch_armed(&watch) ? "inotify" : "poll-until-armed");
    for (int next = 1;;) {
        char path[128], taken[128];
        snprintf(path, sizeof(path), "/frames/%s-cmd-%d.txt", ti_prefix, next);
        snprintf(taken, sizeof(taken), "/frames/%s-cmd-%d.taken", ti_prefix, next);
        if (rename(path, taken) != 0) {   /* canon4.5: 50 ms poll (was 150 ms); lab 3 v170: the watch */
            fl_dir_watch_wait(&watch, TI_POLL_MS, TI_WATCH_RECHECK_MS, ti_watch_match, NULL);   /* any return: claim again */
            continue;
        }
        ti_claim_t claimed = { mach_absolute_time(), fl_real_now() };
        char buffer[8192] = {0};
        ssize_t count = claim_take_text(taken, buffer, sizeof(buffer));
        int n = next++;
        if (count < 0) {
            fprintf(stderr, "frostline-text-cmd n=%d read-failed errno=%d\n", n, errno);
            write_result(n, @{@"n": @(n), @"status": @"read-failed"});
            continue;
        }
        buffer[count] = 0;
        char *newline = strchr(buffer, '\n');
        const char *arg = "";
        if (newline) { *newline = 0; arg = newline + 1; }
        NSString *verb = [NSString stringWithUTF8String:buffer] ?: @"";
        NSString *argument = [NSString stringWithUTF8String:arg] ?: @"";
        if ([verb isEqualToString:@"expired"]) { unlink(taken); continue; }   /* a command its caller gave up on before it was claimed */
#if !FROSTLINE_HOSTED_TREE
        if ([verb hasPrefix:@"net-"] || [verb hasPrefix:@"profile-"] || [verb hasPrefix:@"memory-"] || [verb hasPrefix:@"task-"] || [verb hasPrefix:@"web-"] || [verb hasPrefix:@"haptics-"] || [verb hasPrefix:@"line-"]) {   /* frostline net calls|fake|clear (net_calls.m), profile (cpu_profile.m), memory (app_memory.m), background-task (background_tasks.m), web (web_page.m) and haptics (haptics.m): off the main thread, which may wait for the very call that is asked about, or hang */
            dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{ run_net_command(n, verb, argument, claimed); });
            continue;
        }
#endif
        dispatch_async(dispatch_get_main_queue(), ^{ run_command(n, verb, argument, claimed); });
    }
    return NULL;
}

static BOOL become_first_responder(id self, SEL command) {
    BOOL result = original_become_first_responder(self, command);
    if (result && hardware_keyboard_configured && !hardware_keyboard_enabled &&
        [self isKindOfClass:[UITextField class]]) {
        hardware_keyboard_enabled = 1;
        fprintf(stderr, "frostline-text hardware-keyboard-mode enabled on focus class=%s\n",
                class_getName([self class]));
    }
    return result;
}

static BOOL is_in_hardware_keyboard_mode(id self, SEL command) {
    BOOL result = original_hardware_keyboard(self, command);
    return hardware_keyboard_enabled ? YES : result;
}

/* lab 2 t114 (Cxxx): the foreground scene is the keyboard-focus target, as the system shell makes it on a simulator. UIKit's
 * -[UIScene _isTargetOfKeyboardEventDeferringEnvironment] (what apps read as windowScene.hasKeyboardFocus) is set only by
 * -[_UIKeyWindowSceneObserver evaluateTargetOfEventDeferringEnvironments] when its BackBoardServices delivery-policy observer
 * reports policyStatus > 0. Frostline's HID delivery service answers no policy observations, so it stayed 0 in every app
 * (MEASURED lab 2 t113: NetNewsWire, Delta) and Delta dropped every controller input ("Ignore unless we're the active
 * scene"). The app's keyboard-focus observer now reports the policy as applied (2, BKS canReceiveEvents) when the service
 * gave none; other deferring environments are unchanged. MEASURED lab 2 t114 (canon 4.37 r2 + this): Delta's pause menu and save
 * state work (18/19, was 13/17); a typing set of 13 apps (text, secure, search, WebKit and hosted sign-in sheets, terminals with
 * hardware keys, React Native inputs) is unchanged on vs off. FROSTLINE_SCENE_KEYBOARD_FOCUS=0 = off. */
static NSInteger (*kf_original_policy_status)(id, SEL);
static id kf_keyboard_environment;
static NSInteger kf_policy_status(id self, SEL _cmd) {
    NSInteger v = kf_original_policy_status(self, _cmd);
    if (v > 0 || !kf_keyboard_environment) return v;
    id env = nil;
    @try { env = ((id (*)(id, SEL))objc_msgSend)(self, sel_registerName("deferringEnvironment")); } @catch (NSException *x) { (void)x; }
    /* the key-window scene observer's own observer is keyed by the scene's deferring token and has no environment (MEASURED
     * lab 2 t114: deferringEnvironment nil, status none); an observer of another environment is left alone */
    return (!env || [env isEqual:kf_keyboard_environment]) ? 2 : v;
}
static void kf_reevaluate(UIScene *scene) {
    NSString * __unsafe_unretained *key = (NSString * __unsafe_unretained *)dlsym(RTLD_DEFAULT, "_UIKeyWindowSceneObserverComponentKey");
    SEL get = sel_registerName("_sceneComponentForKey:"), changed = sel_registerName("observerDeliveryPolicyDidChange:");
    if (!key || !*key || ![scene respondsToSelector:get]) return;
    @try {
        id comp = ((id (*)(id, SEL, id))objc_msgSend)(scene, get, *key);
        id observer = comp ? [comp valueForKey:@"_hidPolicyObserver"] : nil;
        if (comp && observer && [comp respondsToSelector:changed]) ((void (*)(id, SEL, id))objc_msgSend)(comp, changed, observer);
    } @catch (NSException *x) { (void)x; }
}
static void kf_install(void) {
    const char *e = getenv("FROSTLINE_SCENE_KEYBOARD_FOCUS");
    if (e && !strcmp(e, "0")) return;
    Class observer = NSClassFromString(@"BKSHIDEventDeliveryPolicyObserver"), env = NSClassFromString(@"BKSHIDEventDeferringEnvironment");
    Method m = observer ? class_getInstanceMethod(observer, sel_registerName("policyStatus")) : NULL;
    SEL kfe = sel_registerName("keyboardFocusEnvironment");
    if (!m || !env || ![env respondsToSelector:kfe]) { fprintf(stderr, "frostline-kbfocus unavailable\n"); return; }
    kf_keyboard_environment = ((id (*)(id, SEL))objc_msgSend)(env, kfe);
    kf_original_policy_status = (NSInteger (*)(id, SEL))method_setImplementation(m, (IMP)kf_policy_status);
    [[NSNotificationCenter defaultCenter] addObserverForName:UISceneDidActivateNotification object:nil queue:nil
                                                  usingBlock:^(NSNotification *n) { kf_reevaluate(n.object); }];
    fprintf(stderr, "frostline-kbfocus on\n");
}

/* lab 2 t121: the app's keyboard under SpringBoard's system modal alert (EMULATION of SpringBoard's modal keyboard).
 * On Apple's simulator, while a system alert is up (tccd's prompt, any CFUserNotification), XCTest reports the app's keyboard
 * keys not hittable and its own buttons and cells hittable, and the keys hittable again once the alert is gone (MEASURED, board v2
 * Ice Cubes 00-first vs 01-type-instance, Mac batch 1). The keyboard stays drawn where it was. XCTest's hit point is the app's
 * own AX visible point (an in-process hit test, {-1,-1} = not hittable). On Frostline the keyboard window kept taking that hit
 * test. Measured stand-ins (lab 2 t121, in-app probe, home-t120c): resigning or suppressing the keyboard (arbiter client
 * calls) slides it off screen (keys at y 1006, unlike Apple); a scene-focus change to another identity changes nothing; the
 * keyboard window refusing interaction gives Apple's result exactly (keys {-1,-1}, frames unchanged, app elements unchanged).
 * So while a scene of this app carries the systemModalAlert deactivation reason (UIApplicationSceneDeactivationReason 12, set
 * by DisplayHost's alert as SpringBoard sets it), UIRemoteKeyboardWindow refuses interaction; its own value comes back when the
 * reason goes. The exact device mechanism (SpringBoard's keyboard focus / keyboard host) is INFERRED, not reproduced.
 * Off: FROSTLINE_ALERT_KEYBOARD=0. Logged: `frostline-kbmodal modal=<0|1> windows=<n>` on each change. */
static const void *km_saved_key = &km_saved_key;
static int km_modal = -1;
static BOOL km_scene_modal(void) {
    UIApplication *app = UIApplication.sharedApplication;
    SEL fbs = sel_registerName("_FBSScene"), reasons = sel_registerName("deactivationReasons");
    for (UIScene *scene in app.connectedScenes) {
        @try {
            id s = [scene respondsToSelector:fbs] ? ((id (*)(id, SEL))objc_msgSend)(scene, fbs) : nil;
            SEL get = sel_registerName("settings");
            id settings = [s respondsToSelector:get] ? ((id (*)(id, SEL))objc_msgSend)(s, get) : nil;
            if ([settings respondsToSelector:reasons] &&
                (((unsigned long long (*)(id, SEL))objc_msgSend)(settings, reasons) & (1ull << 12))) return YES;
        } @catch (NSException *x) { (void)x; }
    }
    return NO;
}
static void km_apply(void) {
    BOOL want = km_scene_modal();
    Class kw = NSClassFromString(@"UIRemoteKeyboardWindow");
    SEL all = sel_registerName("allWindowsIncludingInternalWindows:onlyVisibleWindows:");
    if (!kw || ![UIWindow respondsToSelector:all]) return;
    NSArray *windows = ((id (*)(id, SEL, BOOL, BOOL))objc_msgSend)(UIWindow.class, all, YES, NO);
    int n = 0;
    for (UIWindow *w in windows) {
        if (![w isKindOfClass:kw]) continue;
        NSNumber *saved = objc_getAssociatedObject(w, km_saved_key);
        if (want && !saved) {
            objc_setAssociatedObject(w, km_saved_key, @(w.userInteractionEnabled), OBJC_ASSOCIATION_RETAIN_NONATOMIC);
            w.userInteractionEnabled = NO; n++;
        } else if (!want && saved) {
            w.userInteractionEnabled = saved.boolValue; objc_setAssociatedObject(w, km_saved_key, nil, OBJC_ASSOCIATION_RETAIN_NONATOMIC); n++;
        }
    }
    if (want != km_modal || n) fprintf(stderr, "frostline-kbmodal modal=%d windows=%d\n", want, n);
    km_modal = want;
}
static void km_install(void) {
    const char *e = getenv("FROSTLINE_ALERT_KEYBOARD");
    if (e && !strcmp(e, "0")) return;
    /* the reason arrives with a scene settings update (inactive), and a keyboard can come up while it is set */
    NSArray *names = @[UISceneWillDeactivateNotification, UISceneDidActivateNotification, UIApplicationWillResignActiveNotification,
                       UIApplicationDidBecomeActiveNotification, UIWindowDidBecomeVisibleNotification, UIKeyboardWillShowNotification,
                       UIKeyboardDidShowNotification];
    for (NSNotificationName name in names)
        [[NSNotificationCenter defaultCenter] addObserverForName:name object:nil queue:NSOperationQueue.mainQueue usingBlock:^(NSNotification *n) {
            (void)n; km_apply();
            dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 150 * NSEC_PER_MSEC), dispatch_get_main_queue(), ^{ km_apply(); }); }];
}

/* lab 2 t152 (generic fix, both breaks of the remote-view accessibility path): the hosted scene's client process.
 *
 * MEASURED (t151/t152): an app hosting a remote view service (RocketChat's document picker) has, in its in-app FrontBoard,
 * an FBScene whose definition carries a valid client identity (xpcservice<com.apple.DocumentManagerUICore.Service([app<...>]:PID])>)
 * but whose clientProcess/clientHandle are nil. UIKit's accessibility glue for hosted scenes
 * (UIKit.axbundle's -[_UIScenePresentationViewAccessibility _accessibilitySetRemoteElementIfNecessary]) reads
 * [scene clientHandle] -> identity/processIdentity and only then registers the host-side AXRemoteElement
 * (+[AXRemoteElement registerRemoteElement:remotePort:]); and -[_UIScenePresentationViewAccessibility _accessibilityRemotePid]
 * returns the registered element's remotePid. With clientHandle nil nothing is registered and the pid stays 0, so
 * testmanagerd's snapshot of the app never contains the service's elements (the picker's tree is missing).
 * Frostline's runningboard answers RBSProcessHandle lookups for that identity (t151 probe), so this shim resolves it.
 *
 * The objects returned from -[FBScene clientHandle] are private per-instance proxies that hold the genuine RBS handle and
 * identity: nothing is added to a shared runtime class, no object's class is changed and no ivar is added to a foreign
 * object (MEASURED: the earlier per-instance subclass with an added ivar wrote past the object and corrupted the heap -
 * a helper-thread SIGTRAP in libsystem_malloc during an XPC encode, 1 of 2 runs). The proxies answer the measured
 * FBSceneClientHandle interface (identity, processHandle, legacyProcess, bundleIdentifier, pid, isLocal) and forward every
 * other selector AND every unknown KVC key to the genuine object (KVC does not consult forwardingTargetForSelector:, so
 * valueForUndefinedKey: forwards too - without it the AX glue's safeBoolForKey:@"isDaemon" read NO instead of the real
 * value and the element was never created). Only a verified hosted remote scene (identifier UIHostedScene-*, client
 * identity xpcservice<...>) in a UIKit-application process resolves; the positive result is reused only while its pid is
 * alive, and any failure returns the original value (nil). FROSTLINE_SCENE_CLIENT=0 = off;
 * FROSTLINE_SCENE_CLIENT_DEBUG=1 logs resolutions (bounded) with the caller and the resolve time. */
#include <stdarg.h>
#include <signal.h>
#define FSC_RESOLVE_BUDGET_MS 50
#define FSC_ABANDON_MS 10000   /* an attempt older than this is abandoned: the next caller starts a new one */
static double fsc_now_ms(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return t.tv_sec * 1e3 + t.tv_nsec / 1e6; }
static mach_timebase_info_data_t fsc_tb;
static int fsc_on = -1;
static id (*fsc_orig_handle)(id, SEL);
static unsigned fsc_n;
static int fsc_dbg = -1;
static dispatch_queue_t fsc_queue;   /* one serial queue for all resolves */
static void fsc_log(const char *fmt, ...) {
    if (fsc_n > 200) return;
    fsc_n++;
    va_list ap; char buf[400]; va_start(ap, fmt); vsnprintf(buf, sizeof(buf), fmt, ap); va_end(ap);
    fprintf(stderr, "frostline-scene-client %s\n", buf);
}
/* the identity the AX glue reads: processIdentity/isLocal/pid answered here, everything else from the genuine identity */
@interface FrostlineSceneProcessIdentity : NSObject
@property (nonatomic, strong) id real;
@property (nonatomic, assign) int pid;
@end
@implementation FrostlineSceneProcessIdentity
- (id)processIdentity { return self; }
- (BOOL)isLocal { return NO; }
- (int)pid { return _pid; }
- (id)forwardingTargetForSelector:(SEL)sel { return (_real && [_real respondsToSelector:sel]) ? _real : nil; }
- (id)valueForUndefinedKey:(NSString *)key { return [_real valueForKey:key]; }   /* KVC does not use the forwarding target */
/* MEASURED (d19, kit home-t152U): the one non-truthful answer a caller needs is isKindOfClass:[RBSProcessIdentity
 * class] on this identity proxy, from _AXShouldCreateRemoteViewForIdentityAndSceneIdentifier (UIKit.axbundle, the
 * hosted-scene gate). Only that exact class (pointer equality) answers YES; every other class gets the proxy's own
 * truthful answer - the wrapped object's class answers are NOT forwarded. */
- (BOOL)isKindOfClass:(Class)c {
    BOOL exact = (c == NSClassFromString(@"RBSProcessIdentity"));
    BOOL answer = exact || [super isKindOfClass:c];
    if (fsc_dbg == 1) { Dl_info di; void *ra = __builtin_return_address(0);
        fsc_log("isKindOfClass %s exact=%d -> %d caller=%s", class_getName(c), exact, answer,
                (dladdr(ra, &di) && di.dli_sname) ? di.dli_sname : "?"); }
    return answer;
}
- (BOOL)isEqual:(id)other { return other == self || [_real isEqual:other]; }
- (NSUInteger)hash { return [_real hash]; }
- (Class)classForCoder { return [_real classForCoder]; }
- (id)replacementObjectForCoder:(NSCoder *)coder { (void)coder; return _real; }   /* never encoded as itself */
- (void)setValue:(id)v forUndefinedKey:(NSString *)key { [_real setValue:v forUndefinedKey:key]; }
- (BOOL)respondsToSelector:(SEL)sel { return [super respondsToSelector:sel] || (_real && [_real respondsToSelector:sel]); }
- (NSMethodSignature *)methodSignatureForSelector:(SEL)sel { return [_real methodSignatureForSelector:sel] ?: [super methodSignatureForSelector:sel]; }
- (NSString *)description { return [NSString stringWithFormat:@"%@ (Frostline)", _real ?: @"identity"]; }
@end

/* the handle -[FBScene clientHandle] callers see: the measured FBSceneClientHandle interface over the genuine RBS handle */
@interface FrostlineSceneClientHandle : NSObject
@property (nonatomic, strong) id real;                                  /* RBSProcessHandle */
@property (nonatomic, strong) FrostlineSceneProcessIdentity *ident;     /* the identity proxy */
@property (nonatomic, assign) int pid;
@end
@implementation FrostlineSceneClientHandle
- (id)identity { return _ident; }
- (id)processHandle { return _real; }
- (id)legacyProcess { return nil; }   /* no FBProcess exists for a hosted service here; callers tolerate nil */
- (int)pid { return _pid; }
- (BOOL)isLocal { return NO; }
- (NSString *)bundleIdentifier {
    for (id o in @[_real ?: [NSNull null], _ident.real ?: [NSNull null]]) {
        SEL s = NSSelectorFromString(@"bundleIdentifier");
        if ([o respondsToSelector:s]) { id b = ((id (*)(id, SEL))objc_msgSend)(o, s); if (b) return b; }
        s = NSSelectorFromString(@"bundleData");
        if ([o respondsToSelector:s]) {
            id d = ((id (*)(id, SEL))objc_msgSend)(o, s);
            SEL bs = NSSelectorFromString(@"bundleIdentifier");
            if (d && [d respondsToSelector:bs]) { id b = ((id (*)(id, SEL))objc_msgSend)(d, bs); if (b) return b; }
        }
    }
    return nil;
}
- (id)forwardingTargetForSelector:(SEL)sel { return (_real && [_real respondsToSelector:sel]) ? _real : nil; }
- (id)valueForUndefinedKey:(NSString *)key { return [_real valueForKey:key]; }
- (void)setValue:(id)v forUndefinedKey:(NSString *)key { [_real setValue:v forUndefinedKey:key]; }
- (BOOL)respondsToSelector:(SEL)sel { return [super respondsToSelector:sel] || (_real && [_real respondsToSelector:sel]); }
- (NSMethodSignature *)methodSignatureForSelector:(SEL)sel { return [_real methodSignatureForSelector:sel] ?: [super methodSignatureForSelector:sel]; }
- (BOOL)isEqual:(id)other { return other == self || (_ident && other == _ident) || [_real isEqual:other]; }
- (NSUInteger)hash { return [_real hash]; }
- (Class)classForCoder { return [_real classForCoder]; }
- (id)replacementObjectForCoder:(NSCoder *)coder { (void)coder; return _real; }
- (id)replacementObjectForKeyedArchiver:(id)archiver { (void)archiver; return _real; }
- (NSString *)debugDescription { return [NSString stringWithFormat:@"<FrostlineSceneClientHandle %@ pid=%d>", _real ?: @"-", _pid]; }
- (NSString *)description { return [NSString stringWithFormat:@"<FrostlineSceneClientHandle %@ pid=%d>", _real ?: @"-", _pid]; }
@end

static int fsc_marker(void) {
    const char *m = getenv("FROSTLINE_SCENE_CLIENT_UITARGET");
    return m && !strcmp(m, "1");
}
static void fsc_death_probe(id handle, id scene) {   /* lab 2 t152 point 3: does the handle answer a death monitor? */
    static int once;
    if (fsc_dbg != 1 || once++) return;
    const char *sels[] = {"monitorForDeath:", "monitorForDeathWithContext:", "addDeathHandler:", "registerDeathHandler:",
                          "deathMonitor", "monitor", "addObserver:", "setDeathHandler:"};
    NSMutableString *b = [NSMutableString string];
    for (unsigned i = 0; i < sizeof(sels)/sizeof(sels[0]); i++) {
        SEL sl = NSSelectorFromString([NSString stringWithUTF8String:sels[i]]);
        if ([handle respondsToSelector:sl]) [b appendFormat:@" %s", sels[i]];
    }
    fsc_log("death-monitor selectors:%s", b.length ? b.UTF8String : " none");
}
/* t163 review F2: the one predicate for "a verified hosted remote scene" (identifier UIHostedScene-*, client identity description
 * xpcservice<...>). The getter applies it on the caller's thread BEFORE the map, the group or the shared queue are touched, so a
 * scene that is not hosted never enqueues, never waits and never makes an entry; the resolver applies it again on its own captures. */
static BOOL fsc_is_hosted(NSString *sid, NSString *idesc) {
    if (!sid || [sid rangeOfString:@"UIHostedScene-"].location == NSNotFound) return NO;
    if (!idesc || [idesc rangeOfString:@"xpcservice<"].location == NSNotFound) return NO;
    return YES;
}
static id fsc_resolve_scene(id scene, id ident, NSString *sid) {
    { const char *d = getenv("FROSTLINE_SCENE_CLIENT_DELAY_MS");   /* debug: prove the bound */
      if (d && *d) { long ms = strtol(d, NULL, 10); if (ms > 0 && ms < 10000) usleep((useconds_t)ms * 1000); } }
    /* t160 round 7 point 1: the identity object and the scene identifier were captured by the getter together with the key; this
     * resolver never reads them from the scene again, so a rebind between the capture and now cannot change what is resolved. */
    NSString *idesc = nil;
    @try { idesc = ident ? [ident description] : nil; } @catch (id e) { return nil; }
    /* verified hosted remote scene only */
    if (!ident || !fsc_is_hosted(sid, idesc)) return nil;
    id pi = ident;
    @try {
        for (NSString *s in @[@"processIdentity", @"identity"]) {
            SEL sel = NSSelectorFromString(s);
            if (![pi respondsToSelector:sel]) continue;
            id v = ((id (*)(id, SEL))objc_msgSend)(pi, sel);
            if (v) { pi = v; break; }
        }
    } @catch (id e) { return nil; }
    Class P = NSClassFromString(@"RBSProcessPredicate"), H = NSClassFromString(@"RBSProcessHandle");
    if (!P || !H) return nil;
    SEL predsel = NSSelectorFromString(@"predicateMatchingIdentity:"), handsel = NSSelectorFromString(@"handleForPredicate:error:");
    if (![P respondsToSelector:predsel] || ![H respondsToSelector:handsel]) return nil;
    id handle = nil;
    @try {
        id pred = ((id (*)(id, SEL, id))objc_msgSend)(P, predsel, pi);
        NSError *err = nil;
        if (pred) handle = ((id (*)(id, SEL, id, NSError **))objc_msgSend)(H, handsel, pred, &err);
    } @catch (id e) { handle = nil; }
    if (!handle) return nil;
    int pid = 0;
    @try { pid = (int)((int (*)(id, SEL))objc_msgSend)(handle, NSSelectorFromString(@"pid")); } @catch (id e) { pid = 0; }
    if (pid <= 0) return nil;
    id realIdent = nil;
    @try { realIdent = ((id (*)(id, SEL))objc_msgSend)(handle, NSSelectorFromString(@"identity")); } @catch (id e) { realIdent = nil; }
    if (!realIdent) return nil;
    fsc_death_probe(handle, scene);
    FrostlineSceneProcessIdentity *iw = [FrostlineSceneProcessIdentity new];
    iw.real = realIdent; iw.pid = pid;
    FrostlineSceneClientHandle *w = [FrostlineSceneClientHandle new];
    w.real = handle; w.ident = iw; w.pid = pid;
    return w;
}
/* the instance identity of the proxy's genuine handle: identity + pid, stable per process (d28) */
static NSString *fsc_instance_desc(id proxy) {
    /* t160 round 7 point 3: only the genuine RBS handle's instance description counts. No fallback to the wrapper's own description:
     * a nil, throwing or empty answer is a failed entry. */
    NSString *d = nil;
    @try {
        id real = ((id (*)(id, SEL))objc_msgSend)(proxy, NSSelectorFromString(@"real"));
        id inst = real ? ((id (*)(id, SEL))objc_msgSend)(real, NSSelectorFromString(@"instance")) : nil;
        if (inst) d = [inst description];
    } @catch (id e) { d = nil; }
    return d.length ? d : nil;
}
/* One dictionary per scene under @synchronized(scene):
 *   key   = the client identity string the entry was resolved for (captured by value in the worker)
 *   value = @[state, proxy, pid, instance description, group] with state 0 = resolving, 1 = ready, 2 = failed
 * plus one array that retains every proxy ever handed out for that scene (ownership rule A). No other state:
 * no "current entry" pointer, no de-duplication by value. A proxy can only be returned for the key it was resolved
 * for, so a rebind (a new key) cannot reach an old client's proxy; a failed entry is not cached: the next getter starts a new attempt, and a failed entry never passes;
 * a missing/empty instance description is a failure; the worker's @finally always clears `resolving`. */
static char fsc_map_key;
static char fsc_owned_key;
static NSMutableDictionary *fsc_map(id scene, int create) {
    NSMutableDictionary *m = objc_getAssociatedObject(scene, &fsc_map_key);
    if (!m && create) { m = [NSMutableDictionary dictionary]; objc_setAssociatedObject(scene, &fsc_map_key, m, OBJC_ASSOCIATION_RETAIN_NONATOMIC); }
    return m;
}
static void fsc_own(id scene, id proxy) {
    NSMutableArray *owned = objc_getAssociatedObject(scene, &fsc_owned_key);
    if (!owned) { owned = [NSMutableArray array]; objc_setAssociatedObject(scene, &fsc_owned_key, owned, OBJC_ASSOCIATION_RETAIN_NONATOMIC); }
    [owned addObject:proxy];
}
/* One dictionary per scene under @synchronized(scene): key = the client identity description (copied by the getter); value =
 * @[state, proxy, pid, instance description, group] with state 0 = resolving (group = the attempt's dispatch group), 1 = ready, 2 = failed. */
static dispatch_queue_t fsc_queue_get(void) {
    static dispatch_once_t once;
    dispatch_once(&once, ^{ fsc_queue = dispatch_queue_create("frostline.scene-client.resolve", DISPATCH_QUEUE_SERIAL); });
    return fsc_queue;
}
/* worker: resolve the CAPTURED identity, publish under the CAPTURED key; the group leave is the outermost @finally and runs once */
static void fsc_work(id scene, id ident, NSString *sid, NSString *key, dispatch_group_t grp) {
    @try {
        id proxy = nil; NSString *inst = nil; int pid = 0, ok = 0;
        @try {
            proxy = fsc_resolve_scene(scene, ident, sid);
            if (proxy) {
                @try { pid = (int)((int (*)(id, SEL))objc_msgSend)(proxy, NSSelectorFromString(@"pid")); } @catch (id e) { pid = 0; }
                inst = fsc_instance_desc(proxy);
                ok = (pid > 0 && inst.length > 0);
            }
        } @catch (id e) { ok = 0; proxy = nil; }
        @try {   /* publication has its own handler: a throw here fails or removes the reservation, never strands it */
            @synchronized (scene) {
                NSMutableDictionary *m = fsc_map(scene, 1);
                if (ok) { fsc_own(scene, proxy); m[key] = @[@1, proxy, @(pid), inst, [NSNull null], @0]; }
                else { m[key] = @[@2, [NSNull null], @0, @"", [NSNull null], @0]; }
            }
        } @catch (id e) {
            @try { @synchronized (scene) { [fsc_map(scene, 0) removeObjectForKey:key]; } } @catch (id e2) { }
        }
    } @finally {
        if (grp) dispatch_group_leave(grp);
    }
}
static id fsc_ready_for(id scene, NSString *key) {   /* a ready record for exactly this key whose client is alive, else nil */
    id ready = nil;
    @synchronized (scene) {
        id rec = fsc_map(scene, 0)[key];
        if (rec && [rec[0] intValue] == 1) {
            int pid = [rec[2] intValue];
            /* #1049: the client is a sibling guest. Under the guest signal scope kill() answers EPERM for a live one. */
            if (pid > 0 && (kill((pid_t)pid, 0) == 0 || errno == EPERM)) ready = rec[1];
        }
    }
    return ready;
}
static id fsc_client_handle(id scene, SEL _cmd) {
    id orig = fsc_orig_handle ? fsc_orig_handle(scene, _cmd) : nil;
    if (orig) return orig;
    if (fsc_on != 1 || !fsc_marker()) return nil;
    if (!fsc_tb.denom) mach_timebase_info(&fsc_tb);
    if (fsc_dbg < 0) { const char *d = getenv("FROSTLINE_SCENE_CLIENT_DEBUG"); fsc_dbg = d && !strcmp(d, "1"); }
    @try {
        /* capture once: the identity object, the scene identifier and an immutable copy of the key, all from the same read */
        id ident = nil; NSString *sid = nil, *key = nil;
        @try { sid = [scene valueForKeyPath:@"identifier"]; ident = [scene valueForKeyPath:@"definition.clientIdentity"];
               key = [[ident description] copy]; } @catch (id e) { return nil; }
        if (!key.length || [key isEqualToString:@"(null)"]) return nil;     /* no stable client identity: the original nil */
        if (!fsc_is_hosted(sid, key)) {                                      /* t163 F2: not a hosted remote scene: the original nil, no queue, no entry */
            static int skipped; if (fsc_dbg > 0 && skipped < 8) { skipped++; fsc_log("not a hosted scene, skipped before the queue (%.60s)", key.UTF8String); }
            return nil;
        }
        id ready = fsc_ready_for(scene, key);
        if (ready) return ready;
        dispatch_group_t grp = nil; int start = 0; double age = 0;
        @synchronized (scene) {
            id rec = fsc_map(scene, 0)[key];
            if (rec && [rec[0] intValue] == 0 && rec[4] != (id)[NSNull null] && fsc_now_ms() - [rec[5] doubleValue] < FSC_ABANDON_MS) {
                grp = rec[4]; age = fsc_now_ms() - [rec[5] doubleValue];       /* an attempt is running: join it */
            } else {                                                           /* missing, failed, stale or abandoned (older than FSC_ABANDON_MS): a new attempt */
                grp = dispatch_group_create(); dispatch_group_enter(grp);
                fsc_map(scene, 1)[key] = @[@0, [NSNull null], @0, @"", grp, @(fsc_now_ms())];
                start = 1;
            }
        }
        dispatch_queue_t q = fsc_queue_get();
        if (start) { dispatch_async(q, ^{ fsc_work(scene, ident, sid, key, grp); }); }
        /* t160 review F1: only the first caller pays the budget; a caller that finds the attempt already older than the budget gets the
         * original nil at once (timeout 0), and one that finds it younger waits only for what is left of it */
        double left = FSC_RESOLVE_BUDGET_MS - age;
        long w = dispatch_group_wait(grp, left > 0 ? dispatch_time(DISPATCH_TIME_NOW, (int64_t)(left * NSEC_PER_MSEC)) : DISPATCH_TIME_NOW);
        if (w != 0) { fsc_log("resolve over budget (>%d ms), returning the original nil; the late result fills the cache", FSC_RESOLVE_BUDGET_MS); return nil; }
        /* t160 round 7 point 1: the scene's key may have changed during the wait; return only for the key that was looked up */
        NSString *now = nil;
        @try { now = [[scene valueForKeyPath:@"definition.clientIdentity"] description]; } @catch (id e) { now = nil; }
        if (![now isEqualToString:key]) return nil;
        return fsc_ready_for(scene, key);                                       /* nil = the original behaviour */
    } @catch (id e) { return nil; }
}

static int fsc_installed;
/* Point 3 (review round 3): install only in the XCUITest target process - the one process that needs it - and nowhere
 * else. The launcher sets FROSTLINE_SCENE_CLIENT_UITARGET=1 in that job's environment only (the UI test's app under
 * test); an ordinary `up` app, a view service, an extension, a WebKit helper or the SpringBoard stand-in never carries
 * it. So the gate is a positive fact about the job, not a bundle-path heuristic; the per-scene check (identifier
 * contains UIHostedScene-*, client identity xpcservice<...>) stays as the second gate. FROSTLINE_SCENE_CLIENT=0 (child
 * env form) stays the off switch. */
static void fsc_install(void) {
    if (fsc_installed) return;
    const char *e = getenv("FROSTLINE_SCENE_CLIENT");
    fsc_on = !(e && !strcmp(e, "0"));
    if (fsc_on != 1) { fsc_installed = 1; return; }
    if (!fsc_marker()) { fsc_installed = 1; fsc_log("no UI-test target marker, not installed"); return; }
    Class C = NSClassFromString(@"FBScene");
    if (!C) return;
    Method m = class_getInstanceMethod(C, NSSelectorFromString(@"clientHandle"));
    if (!m) return;
    fsc_orig_handle = (void *)method_getImplementation(m);
    method_setImplementation(m, (IMP)fsc_client_handle);
    fsc_installed = 1;
    fsc_log("installed FBScene clientHandle (app=%s)", [NSBundle.mainBundle.bundlePath.lastPathComponent UTF8String] ?: "?");
}
static void fsc_retry(void);
static void fsc_retry(void) {
    static int tries;
    fsc_install();
    if (fsc_installed || tries++ > 30) return;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 1 * NSEC_PER_SEC), dispatch_get_main_queue(), ^{ fsc_retry(); });
}
static void fsc_start(void) { mach_timebase_info(&fsc_tb); fsc_retry(); }

/* taplat r1: opt-in fast animations for agents and CI. The app argument pair "-FrostlineAnimationSpeed N" (1 < N <= 10;
 * `up --app-arg=-FrostlineAnimationSpeed --app-arg=5`) sets each window's layer speed to N when it becomes visible, so Core
 * Animation time inside the window runs N times faster: UIKit transitions, UIView animations and layer animations finish
 * sooner. App timers, display links, network timeouts and the app's clock are not scaled (that is --time-scale). Looping layer
 * animations (spinners) turn faster too. Without the pair nothing is installed. */
static void as_install(void) {
    NSArray<NSString *> *args = NSProcessInfo.processInfo.arguments;
    NSUInteger at = [args indexOfObject:@"-FrostlineAnimationSpeed"];
    if (at == NSNotFound || at + 1 >= args.count) return;
    double speed = args[at + 1].doubleValue;
    if (!(speed > 1 && speed <= 10)) {
        fprintf(stderr, "frostline-anim-speed ignored: the value must be above 1 and at most 10\n");
        return;
    }
    [[NSNotificationCenter defaultCenter] addObserverForName:UIWindowDidBecomeVisibleNotification object:nil queue:nil
        usingBlock:^(NSNotification *n) {
            if (![n.object isKindOfClass:UIWindow.class]) return;
            UIWindow *w = n.object;
            w.layer.speed = (float)speed;
            fprintf(stderr, "frostline-anim-speed %g %s\n", speed, class_getName(object_getClass(w)));
        }];
}

#if !FROSTLINE_HOSTED_TREE
/* density-budget: the display-link governor. An app whose display links keep ticking at 60 Hz while nothing on screen changes
 * (MEASURED cv-density, 4.38.43: an idle RN app with Reanimated withRepeat loops under ReduceMotion, 0.257 core live and
 * 0.074 frozen, 60 % of its main thread the link -> onAnimationFrame -> commit chain with empty damage) pays for frames no
 * one sees. With FROSTLINE_LINK_GOVERNOR=1 (app env; FROSTLINE_CHILD_ENV_FROSTLINE_LINK_GOVERNOR from the CLI) the app's
 * CADisplayLinks run at LG_FPS once, for LG_QUIET_S, DisplayHost has published no screen change (FRAMES/display.present
 * + 192, the activity record's count), no pixel reader has asked for a frame or held a lease (FRAMES/display.demand want and
 * beat), and UIKit has delivered no event. Any of those puts every link back at the rate the app asked for: an event at
 * once (before UIKit handles it), a screen change or a request at the next main run-loop wake (at most 1 / LG_FPS s).
 * Only the files' changes are read, never their values as permission: a guest that forges them only changes its own frame
 * rate. A frame-step take (DisplayHost writes its acks to FRAMES/display.step only while one runs) needs the live vsync
 * grid: the first change of that file puts the links back and ends the governor for this app's life. The app reading a
 * link's preferredFrameRateRange while it is held sees LG_FPS. */
#define LG_FPS 10
#define LG_QUIET_S 1.0
#define LG_CHECK_S 0.05
static struct {
    int on, throttled;
    pthread_mutex_t mu;
    NSHashTable *links;
    uint64_t count, want, beat;
    unsigned char step[36];   /* struct cvack ack..composed as first published: a change is a take */
    int step_known;
    double quiet_since, checked;
    void (*set_range)(id, SEL, CAFrameRateRange);
    void (*set_fps)(id, SEL, NSInteger);
    void (*send_event)(id, SEL, UIEvent *);
    id (*make)(id, SEL, id, SEL);
    unsigned long holds, releases, logged;
} lg = {.mu = PTHREAD_RECURSIVE_MUTEX_INITIALIZER};   /* recursive: QuartzCore may route one setter through the other */
static const void *const lg_wish_key = &lg_wish_key;
static double lg_now(void) { struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts); return ts.tv_sec + ts.tv_nsec / 1e9; }
static int lg_pread(const char *path, off_t off, void *buf, size_t n) {
    int fd = open(path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK);
    if (fd < 0) return 0;
    ssize_t got = pread(fd, buf, n, off);
    close(fd);
    return got == (ssize_t)n;
}
/* 1 when DisplayHost's record and the demand page both read; the values are only compared with the last read */
static int lg_read(uint64_t *count, uint64_t *want, uint64_t *beat) {
    struct { uint32_t magic, version; uint64_t seq, count; } act;
    struct { uint32_t magic, version; uint64_t want, beat, check; } dem;
    if (!lg_pread("/frames/display.present", 192, &act, sizeof(act)) || act.magic != 0x43414c46u || (act.seq & 1)) return 0;
    if (!lg_pread("/frames/display.demand", 0, &dem, sizeof(dem)) || dem.magic != 0x4d444c46u) return 0;
    *count = act.count; *want = dem.want; *beat = dem.beat;
    return 1;
}
static void lg_apply_one(id link, int hold) {
    if (hold) { lg.set_range(link, @selector(setPreferredFrameRateRange:), (CAFrameRateRange){LG_FPS, LG_FPS, LG_FPS}); return; }
    NSArray *wish = objc_getAssociatedObject(link, lg_wish_key);
    if (wish.count == 2) lg.set_fps(link, @selector(setPreferredFramesPerSecond:), [wish[1] integerValue]);
    else if (wish.count == 4) lg.set_range(link, @selector(setPreferredFrameRateRange:),
                                            (CAFrameRateRange){[wish[1] floatValue], [wish[2] floatValue], [wish[3] floatValue]});
    else lg.set_range(link, @selector(setPreferredFrameRateRange:), (CAFrameRateRange){0, 0, 0});   /* CAFrameRateRangeDefault */
}
static void lg_apply(int hold) {
    pthread_mutex_lock(&lg.mu);
    lg.throttled = hold;
    NSArray *links = lg.links.allObjects;
    for (id link in links) lg_apply_one(link, hold);
    pthread_mutex_unlock(&lg.mu);
    if (hold) lg.holds++; else lg.releases++;
    if (lg.logged < 20) { lg.logged++; fprintf(stderr, "frostline-link-governor %s links=%lu holds=%lu releases=%lu\n",
                                             hold ? "hold" : "release", (unsigned long)links.count, lg.holds, lg.releases); }
}
static void lg_stop(void) {   /* a frame-step take: the app's own rates for good */
    lg.on = 0;
    if (lg.throttled) lg_apply(0);
    fprintf(stderr, "frostline-link-governor off: a frame-step take started\n");
}
static int lg_stepping(void) {
    /* genuine_ca_output.m struct cvack: magic, version, seq, then ack, outcome, parks, gateWait, syncBounded, count, composed.
     * DisplayHost writes it once when its first frame sets stepping up, then only in a take. */
    struct { uint32_t magic, version, seq; unsigned char rest[sizeof(lg.step)]; } rec;
    if (!lg_pread("/frames/display.step", 0, &rec, sizeof(rec)) || rec.magic != 0x54534c46u || (rec.seq & 1)) return 0;
    if (!lg.step_known) { memcpy(lg.step, rec.rest, sizeof(lg.step)); lg.step_known = 1; return 0; }
    return memcmp(lg.step, rec.rest, sizeof(lg.step)) != 0;
}
static void lg_check(void) {   /* main thread */
    double now = lg_now();
    if (!lg.on || now - lg.checked < LG_CHECK_S) return;
    lg.checked = now;
    if (lg_stepping()) { lg_stop(); return; }
    uint64_t count = 0, want = 0, beat = 0;
    int ok = lg_read(&count, &want, &beat);
    int changed = !ok || count != lg.count || want != lg.want || beat != lg.beat;
    lg.count = count; lg.want = want; lg.beat = beat;
    if (changed) { lg.quiet_since = now; if (lg.throttled) lg_apply(0); }
    else if (!lg.throttled && now - lg.quiet_since >= LG_QUIET_S) lg_apply(1);
}
static void lg_send_event(id app, SEL sel, UIEvent *event) {
    if (lg.on) { lg.quiet_since = lg_now(); if (lg.throttled) lg_apply(0); }
    lg.send_event(app, sel, event);
}
static void lg_set_range(id link, SEL sel, CAFrameRateRange r) {
    pthread_mutex_lock(&lg.mu);
    objc_setAssociatedObject(link, lg_wish_key, @[@0, @(r.minimum), @(r.maximum), @(r.preferred)], OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    if (!lg.throttled) lg.set_range(link, sel, r);
    pthread_mutex_unlock(&lg.mu);
}
static void lg_set_fps(id link, SEL sel, NSInteger fps) {
    pthread_mutex_lock(&lg.mu);
    objc_setAssociatedObject(link, lg_wish_key, @[@1, @(fps)], OBJC_ASSOCIATION_RETAIN_NONATOMIC);
    if (!lg.throttled) lg.set_fps(link, sel, fps);
    pthread_mutex_unlock(&lg.mu);
}
static id lg_make(id cls, SEL sel, id target, SEL action) {
    id link = lg.make(cls, sel, target, action);
    if (!link) return link;
    pthread_mutex_lock(&lg.mu);
    [lg.links addObject:link];
    if (lg.throttled) lg_apply_one(link, 1);
    pthread_mutex_unlock(&lg.mu);
    return link;
}
static void lg_install(void) {
    const char *e = getenv("FROSTLINE_LINK_GOVERNOR");
    if (!(e && !strcmp(e, "1"))) return;
    Class L = NSClassFromString(@"CADisplayLink");
    Method make = L ? class_getClassMethod(L, @selector(displayLinkWithTarget:selector:)) : NULL;
    Method range = L ? class_getInstanceMethod(L, @selector(setPreferredFrameRateRange:)) : NULL;
    Method fps = L ? class_getInstanceMethod(L, @selector(setPreferredFramesPerSecond:)) : NULL;
    Method send = class_getInstanceMethod(UIApplication.class, @selector(sendEvent:));
    if (!make || !range || !fps || !send) { fprintf(stderr, "frostline-link-governor unavailable\n"); return; }
    lg.links = [NSHashTable weakObjectsHashTable];
    lg.set_range = (void (*)(id, SEL, CAFrameRateRange))method_setImplementation(range, (IMP)lg_set_range);
    lg.set_fps = (void (*)(id, SEL, NSInteger))method_setImplementation(fps, (IMP)lg_set_fps);
    lg.make = (id (*)(id, SEL, id, SEL))method_setImplementation(make, (IMP)lg_make);
    lg.send_event = (void (*)(id, SEL, UIEvent *))method_setImplementation(send, (IMP)lg_send_event);
    lg.quiet_since = lg_now();
    CFRunLoopObserverRef ob = CFRunLoopObserverCreateWithHandler(NULL, kCFRunLoopBeforeWaiting, true, 3000000,
                                                                 ^(CFRunLoopObserverRef o, CFRunLoopActivity a) { (void)o; (void)a; lg_check(); });
    CFRunLoopAddObserver(CFRunLoopGetMain(), ob, kCFRunLoopCommonModes);
    lg.on = 1;
    (void)lg_stepping();   /* the file as it is before any take */
    fprintf(stderr, "frostline-link-governor on fps=%d quiet_s=%.1f\n", LG_FPS, LG_QUIET_S);
}
#endif

#include "touch_beat.h"
#if FROSTLINE_HOSTED_TREE
#include "ax_test_answers.h"
#endif

__attribute__((constructor)) static void frostline_text_input_install(void) {
    km_install();   /* lab 2 t121: every app, both routes (the UI-test build returns early below) */
    as_install();
    tb_start();   /* a tap that fits into one picture of a slow app */
#if FROSTLINE_HOSTED_TREE
    at_start();   /* what Apple's test asks the app: the names of its tabs, what can be tapped */
    snprintf(ti_prefix, sizeof(ti_prefix), "frostline-hosted-%d-text", (int)getpid());
    /* lab 2 C99: announce the process only once its main queue runs. Its tree is read on the main queue, and a hosted job
     * whose main thread has not reached its run loop (MEASURED: every ui-tree read took 4.2 s, the CLI's per-process budget,
     * with no hosted nodes, while C97's prewarmed document-picker extension sat parked in its RunningBoard handshake) made
     * every tree read wait out that budget. FROSTLINE_HOSTED_READY_EARLY=1: at load, as before. */
    void (^announce)(void) = ^{ char ready[128]; snprintf(ready, sizeof(ready), "/frames/frostline-hosted-%d.ready", (int)getpid());
      int fd = open(ready, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644);
      const char *exe = "";   /* the main executable (image 0 can be an inserted library) */
      for (uint32_t k = 0; k < _dyld_image_count(); k++) { const struct mach_header *mh = _dyld_get_image_header(k);
          if (mh && mh->filetype == MH_EXECUTE) { exe = _dyld_get_image_name(k) ?: ""; break; } }
      if (fd >= 0) { if (write(fd, exe, strlen(exe)) < 0) {} close(fd); } };
    { const char *early = getenv("FROSTLINE_HOSTED_READY_EARLY");
      if (early && early[0] == '1') announce(); else dispatch_async(dispatch_get_main_queue(), announce); }
    ax_runtime_enable();
    fsc_start();   /* lab 2 t152: the hosted scene's client process (FROSTLINE_SCENE_CLIENT=0 = off) */
    pthread_t hosted_channel;
    if (pthread_create(&hosted_channel, NULL, text_channel, NULL) == 0) pthread_detach(hosted_channel);
    return;
#endif
    ax_runtime_enable();   /* lab 3 0200: before UIKit initializes accessibility (see the tree comment) */
    ax_runtime_saved_off();
    ax_runtime_after_first_frame();   /* ax-launch-cost */
    ax_host_ask_install();   /* np1 tab ids */
    fsc_start();   /* lab 2 t152: the hosted scene's client process (FROSTLINE_SCENE_CLIENT=0 = off) */
    kf_install();   /* lab 2 t114 */
#if !FROSTLINE_HOSTED_TREE
    dispatch_async(dispatch_get_main_queue(), ^{ fl_backlight_app_started(); });   /* the main queue runs only after every initializer */
    lg_install();   /* density-budget: the display-link governor (FROSTLINE_LINK_GOVERNOR=1) */
    fl_press_install();   /* did the last press start anything? (FROSTLINE_PRESS_LEDGER=0 = off) */
#endif
    const char *config = getenv("LINUX_UI_OBSERVER_HW_KEYBOARD");
    hardware_keyboard_configured = config && config[0] == '1';
    if (hardware_keyboard_configured) {
        /* Only UIResponder (where it is defined) and the UIKeyboard class method are
         * replaced; nothing on UITextField. */
        Method become = class_getInstanceMethod(UIResponder.class, @selector(becomeFirstResponder));
        Class keyboard = NSClassFromString(@"UIKeyboard");
        Method hardware = keyboard ? class_getClassMethod(keyboard, @selector(isInHardwareKeyboardMode)) : NULL;
        if (become && hardware) {
            original_become_first_responder = (BOOL (*)(id, SEL))method_getImplementation(become);
            method_setImplementation(become, (IMP)become_first_responder);
            original_hardware_keyboard = (BOOL (*)(id, SEL))method_getImplementation(hardware);
            method_setImplementation(hardware, (IMP)is_in_hardware_keyboard_mode);
        } else {
            fprintf(stderr, "frostline-text hardware-keyboard-mode unavailable become=%d hardware=%d\n",
                    become != NULL, hardware != NULL);
        }
    }
    pthread_t channel;
    if (pthread_create(&channel, NULL, text_channel, NULL) == 0) pthread_detach(channel);
}
