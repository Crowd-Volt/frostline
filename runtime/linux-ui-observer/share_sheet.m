// lab 2 share sheet (L2-SS-0002): UIActivityViewController without a remote share-sheet view service.
//
// MEASURED (23F77 ShareSheet.framework, disassembly): -[SHSheetContext initWithActivityViewController:activityItems:] calls
// _ShareSheetHostCanRenderInProcess(), a dispatch_once SecTaskCopyValueForEntitlement(self, "com.apple.sharesheet.allow-custom-view").
// Without that entitlement (every third-party app) it sets useRemoteUIService = YES and the sheet becomes a remote view served by
// SharingViewService.app (bootstrap name com.apple.sharing.sharesheet). Frostline hosts no remote view services yet: the lookup
// fails (error 124) and the app faults (MEASURED: CompatProbe uikit.share-sheet CRASH, cp1). With useRemoteUIService = NO the same
// genuine ShareSheet code renders the sheet (UIActivityContentViewController, the activities, the extension discovery) inside the
// app, the path the framework already uses for in-process hosts.
//
// STOPGAP. Removal plan: delete this file and its run.py flag once Frostline hosts UIKit view services (a second FrontBoard
// scene for SharingViewService plus cross-process CALayerHost composition in DisplayHost, LAB4-STATE turn 2 §4 layer 4) and
// CompatProbe uikit.share-sheet, DemoApp "Share via" and NetNewsWire share pass with the remote sheet.
// MEASURED 12-14 (lab 5, the share group with SharingViewService as a demand job): without this file the app aborts at the first
// sheet, -[SHSheetSceneViewController isSLMEnabled] unrecognized, from -[UIActivityViewController _updateSheetPresentationController:]
// through -[SHSheetPresenter isSLMEnabled]: the remote path needs the hosted SHSheetRemoteSceneViewController (layer 4 above), not
// just the view service's names. Until then the in-process sheet differs from the Mac's in one visible way: the Mac's remote scene
// sets UIActivityContentViewController hostSLMEnabled, and with it the data source excludes the Actions section (Copy and Save to
// Files sit in TopActions, no "Edit Actions…" footer); in process that setting is never made, so the sheet shows the Actions section
// and its "Edit Actions…" button. No documented option selects it (UIActivityViewController's excludedActivitySectionTypes names
// only None and PeopleSuggestions), so it waits for the remote sheet too.
//
// Nothing here is per app: the decision is the framework's own flag, flipped for every host that lacks the entitlement. A host that
// has it is untouched. Each forced context is logged (frostline-share-sheet, 32 max).
#import <Foundation/Foundation.h>
#import <objc/message.h>
#import <objc/runtime.h>
#include <dispatch/dispatch.h>
#include <dlfcn.h>
#include <execinfo.h>
#include <signal.h>
#include <unistd.h>
#include <mach-o/dyld.h>
#include "fl_image_name.h"
#include <stdatomic.h>
#include <stdio.h>
#include <string.h>

static IMP frostline_ss_orig_init;

// Diagnostics (installed once, when the first in-process sheet is created): an uncaught exception's reason and stack, and a
// SIGABRT backtrace, both to stderr, then the previous handler. OS_ACTIVITY_MODE=disable hides os_log, where these normally go.
static NSUncaughtExceptionHandler *frostline_ss_prev_exc;
static struct sigaction frostline_ss_prev_abrt;
static void frostline_ss_exc(NSException *x) {
    fprintf(stderr, "frostline-share-sheet uncaught %s: %s\n%s\n", x.name.UTF8String, x.reason.UTF8String,
            [[x.callStackSymbols componentsJoinedByString:@"\n"] UTF8String]);
    if (frostline_ss_prev_exc) frostline_ss_prev_exc(x);
}
static void frostline_ss_abrt(int sig, siginfo_t *si, void *uc) {
    (void)si; (void)uc;
    static const char m[] = "frostline-share-sheet SIGABRT backtrace:\n";
    write(2, m, sizeof m - 1);
    void *bt[64]; int n = backtrace(bt, 64); backtrace_symbols_fd(bt, n, 2);
    sigaction(SIGABRT, &frostline_ss_prev_abrt, NULL);
    raise(sig);
}
static void frostline_ss_diag(void) {
    static int done; if (done) return; done = 1;
    frostline_ss_prev_exc = NSGetUncaughtExceptionHandler(); NSSetUncaughtExceptionHandler(frostline_ss_exc);
    struct sigaction sa; memset(&sa, 0, sizeof sa); sa.sa_sigaction = frostline_ss_abrt; sa.sa_flags = SA_SIGINFO;
    sigaction(SIGABRT, &sa, &frostline_ss_prev_abrt);
}
static atomic_int frostline_ss_hooked;
static int frostline_ss_logs;

static id frostline_ss_init(id self, SEL _cmd, id avc, id items) {
    id ctx = ((id (*)(id, SEL, id, id))frostline_ss_orig_init)(self, _cmd, avc, items);
    if (!ctx) return ctx;
    SEL get = sel_registerName("useRemoteUIService"), set = sel_registerName("setUseRemoteUIService:");
    if (![ctx respondsToSelector:get] || ![ctx respondsToSelector:set]) return ctx;
    frostline_ss_diag();
    BOOL remote = ((BOOL (*)(id, SEL))objc_msgSend)(ctx, get);
    if (remote) ((void (*)(id, SEL, BOOL))objc_msgSend)(ctx, set, NO);
    if (frostline_ss_logs < 32) {
        frostline_ss_logs++;
        fprintf(stderr, "frostline-share-sheet context=%p items=%lu remote_ui_service=%d -> %d (in-process; no SharingViewService host)\n",
                (__bridge void *)ctx, (unsigned long)([items respondsToSelector:@selector(count)] ? [items count] : 0), remote,
                ((BOOL (*)(id, SEL))objc_msgSend)(ctx, get));
    }
    return ctx;
}

// w3-fixes (DESIGN-w3-share-sheet.md): in 23F77 only SHSheetRemoteSceneViewController implements -isSLMEnabled, and
// -[UIActivityViewController _updateSheetPresentationController:] -> -[SHSheetPresenter isSLMEnabled] sends it to the in-process
// SHSheetSceneViewController too: "unrecognized selector", the app dies (MEASURED w3f-ss1-034455, a UI test's app under test). On
// iOS the sheet is always remote, so that path never runs there. The method is added only when the class lacks it, answering NO
// (no on-device suggestion model, what the remote sheet answers without Apple Intelligence); nothing Apple implements is replaced.
static BOOL frostline_ss_slm_off(id self, SEL _cmd) { (void)self; (void)_cmd; return NO; }
static void frostline_ss_add_slm(void) {
    static int done; if (done) return;
    Class v = objc_getClass("SHSheetSceneViewController");
    if (!v) return;
    done = 1;
    SEL s = sel_registerName("isSLMEnabled");
    if (class_respondsToSelector(v, s)) { fprintf(stderr, "frostline-share-sheet SHSheetSceneViewController has isSLMEnabled, unchanged\n"); return; }
    BOOL ok = class_addMethod(v, s, (IMP)frostline_ss_slm_off, "B16@0:8");
    fprintf(stderr, "frostline-share-sheet added SHSheetSceneViewController isSLMEnabled=NO ok=%d\n", (int)ok);
}

static void frostline_ss_try_hook(const char *why) {
    frostline_ss_add_slm();
    if (atomic_load(&frostline_ss_hooked)) return;
    Class c = objc_getClass("SHSheetContext");
    if (!c) return;
    Method m = class_getInstanceMethod(c, sel_registerName("initWithActivityViewController:activityItems:"));
    if (!m) { fprintf(stderr, "frostline-share-sheet SHSheetContext has no initWithActivityViewController:activityItems:, not hooked\n"); atomic_store(&frostline_ss_hooked, 1); return; }
    int expected = 0;
    if (!atomic_compare_exchange_strong(&frostline_ss_hooked, &expected, 1)) return;
    frostline_ss_orig_init = method_setImplementation(m, (IMP)frostline_ss_init);
    fprintf(stderr, "frostline-share-sheet hooked SHSheetContext init (%s)\n", why);
}

static void frostline_ss_image(const struct mach_header *mh, intptr_t slide) {
    (void)slide;
    if (atomic_load(&frostline_ss_hooked)) return;
    const char *name = fl_image_install_name(mh);
    if (!name || !strstr(name, "/ShareSheet.framework/ShareSheet")) return;
    dispatch_async(dispatch_get_main_queue(), ^{ frostline_ss_try_hook("image"); });
}

// Diagnostic (L2-SS-0009): who calls exit() in the app. A process exit with status 0 leaves no trace under Frostline (MEASURED: DemoApp
// exited 0 right after its first window while the genuine sharingd was hosted, run sd14). The atexit handler prints the exit()
// caller chain once with image+symbol per frame.
static void frostline_ss_atexit(void) {
    static const char m[] = "frostline-share-sheet exit() backtrace:\n";
    write(2, m, sizeof m - 1);
    void *bt[48]; int n = backtrace(bt, 48);
    for (int i = 0; i < n; i++) {
        Dl_info di; char line[600];
        if (dladdr(bt[i], &di) && di.dli_fname) {
            const char *b = strrchr(di.dli_fname, '/');
            snprintf(line, sizeof line, "frostline-share-sheet exit #%02d %s+0x%lx %s\n", i, b ? b + 1 : di.dli_fname,
                     (unsigned long)((char *)bt[i] - (char *)di.dli_fbase), di.dli_sname ? di.dli_sname : "?");
        } else snprintf(line, sizeof line, "frostline-share-sheet exit #%02d %p\n", i, bt[i]);
        write(2, line, strlen(line));
    }
}

// Diagnostic (L2-SS-0011): after the app writes the general pasteboard (UIPasteboardChangedNotification, e.g. the share sheet's Copy
// activity), read it back through the pasteboard daemon and log the string (160 chars) and changeCount; 16 lines max.
static void frostline_ss_pasteboard_watch(void) {
    static int installed; if (installed) return; installed = 1;
    [[NSNotificationCenter defaultCenter] addObserverForName:@"UIPasteboardChangedNotification" object:nil queue:nil usingBlock:^(NSNotification *n) {
        static int logs; if (logs >= 16) return; logs++;
        id pb = n.object ?: ((id (*)(id, SEL))objc_msgSend)((id)objc_getClass("UIPasteboard"), sel_registerName("generalPasteboard"));
        dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 300 * NSEC_PER_MSEC), dispatch_get_main_queue(), ^{
            NSString *s = ((id (*)(id, SEL))objc_msgSend)(pb, sel_registerName("string"));
            long cc = ((long (*)(id, SEL))objc_msgSend)(pb, sel_registerName("changeCount"));
            NSString *name = ((id (*)(id, SEL))objc_msgSend)(pb, sel_registerName("name"));
            NSURL *u = ((id (*)(id, SEL))objc_msgSend)(pb, sel_registerName("URL"));
            NSArray *types = ((id (*)(id, SEL))objc_msgSend)(pb, sel_registerName("pasteboardTypes"));
            fprintf(stderr, "frostline-share-sheet pasteboard-readback name=%s changeCount=%ld types=%.200s url=%.160s string=%.160s\n", name.UTF8String ?: "?", cc,
                    [[types componentsJoinedByString:@","] UTF8String] ?: "(nil)", u.absoluteString.UTF8String ?: "(nil)",
                    s ? [[s stringByReplacingOccurrencesOfString:@"\n" withString:@" "] UTF8String] : "(nil)");
        });
    }];
}

__attribute__((constructor)) static void frostline_ss_ctor(void) {
    const char *v = getenv("LINUX_UI_OBSERVER_SHARE_SHEET");
    if (!v || strcmp(v, "1")) return;
    atexit(frostline_ss_atexit);
    dispatch_async(dispatch_get_main_queue(), ^{ frostline_ss_pasteboard_watch(); });
    _dyld_register_func_for_add_image(frostline_ss_image);
    dispatch_async(dispatch_get_main_queue(), ^{ frostline_ss_try_hook("launch"); });
}
