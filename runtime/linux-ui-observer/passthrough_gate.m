/* Frostline (lab 2 turn 66, C176): a tap outside an open menu only dismisses it, as on iOS.
 *
 * UIKit (23F77) puts a _UIPassthroughScrollInteraction on the window while a bar-button / context menu is up. Its gate recognizer
 * (_UIPassthroughGateGestureRecognizer: cancelsTouchesInView, and delaysTouchesBegan/Ended while the interaction eats touches)
 * holds the touch back from the control under it. On touch-up the passthrough scroll recognizer ends, and
 * -[_UIPassthroughScrollInteraction _handlePassthroughRecognizer:] dispatch_asyncs to the main queue a block that dismisses the
 * menu (delegate) and, when the interaction eats touches, calls -[gate endClosed] (state Ended). That state change happens outside
 * event delivery, so the gesture graph (Gestures.framework node coordinator) only applies it at its next update, which UIKit runs
 * from a kCFRunLoopBeforeWaiting observer. The dismissal's zero-duration animation blocks complete through deferred completions
 * (dispatch_async), and their group completion removes the menu container from the window, which tears the interaction down
 * (-[_UIPassthroughScrollInteraction _tearDown] removes the gate from the window).
 *
 * MEASURED (lab 2 t66, Menu62 deep probe, run-loop trace): here the main run loop goes 4-6 turns without reaching BeforeWaiting
 * after the block, because the UpdateCycle's loop tap (UC::LoopTapCFRunLoop) source is signalled on every turn while the menu
 * animates (the app's frames run back to back on this host). The teardown then removes the gate while it is still Ended but not
 * yet applied; the node coordinator reports the removed node as failed, the gate reads Failed, and its delayed touches are
 * delivered to the control under the tap (-[UIGestureDelayedEventComponentDispatcher sendDelayedTouches] from the BeforeWaiting
 * observer): the button gets touchesBegan + touchesEnded and fires. On an iOS 26.5 simulator on a Mac (Menu62 ground truth, 5/5)
 * the control gets nothing. INFERRED: there the run loop idles between frames, BeforeWaiting runs before the teardown and the
 * Ended gate cancels the touches.
 *
 * Fix: just before the genuine -_tearDown, when the interaction's gate reads Ended (recognized, not yet applied) and the gesture
 * environment is not mid-update, run the gesture environment's own pending update now: UIKit's
 * -[UIGestureEnvironment _forceUpdateForSpringBoardOnly] (an objc_direct method, so called at its address; UIKitCore LC_UUID and
 * its first 32 bytes checked), which is what the BeforeWaiting observer would have done next. The gate's Ended state then cancels
 * the delayed touches exactly as on iOS, and the genuine teardown follows. Nothing changes when the gate is in any other state.
 * Built into LinuxUIObserver.dylib (the app child) and FrostlineHostedTree.dylib (view services and a UI test's app under test);
 * a process that loads both installs it once (the first image adds the marker method -[_UIPassthroughScrollInteraction
 * _frostlinePassthroughGate] and hooks; the second finds the marker and leaves it).
 * Kill switch: FROSTLINE_PASSTHROUGH_GATE=0 in the app's environment (the runner's also leaves it out of FrostlineHostedTree.dylib). Log: "frostline-passthrough-gate ..." (install line, then
 * one line per applied gate, first 16).
 */
#import <UIKit/UIKit.h>
#import <objc/runtime.h>
#import <objc/message.h>
#include <mach-o/dyld.h>
#include <mach-o/loader.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void (*pg_teardown_orig)(id, SEL);
static void (*pg_force_update)(id);   /* -[UIGestureEnvironment _forceUpdateForSpringBoardOnly], objc_direct: (self) only */
static Ivar pg_gate_ivar, pg_updating_ivar;
static unsigned pg_applied;

/* The force-update site per UIKitCore LC_UUID: canon/stack/runtimes/<runtime>.json patch anchor
 * uikitcore.gesture-environment.force-update. */
/* BEGIN GENERATED runtime anchors (canon/stack/runtimes/runtime_anchor_scan.py emit-c): do not edit, rescan. */
#ifndef FL_ANCHOR_ROW_DEFINED
#define FL_ANCHOR_ROW_DEFINED 1
#include <stdint.h>
#include <string.h>
/* One runtime's site of a patch anchor: the image's LC_UUID, the site's offset from the image header, and what the
 * code must find at the site before it touches it (nwords instruction words, or the SHA-256 of sha_bytes bytes). */
typedef struct fl_anchor_row {
    const char *runtime;
    uint8_t uuid[16];
    uint32_t offset, nwords, words[8], sha_bytes;
    uint8_t sha256[32];
} fl_anchor_row;
/* The LC_UUID of a loaded 64-bit Mach-O image (file or shared cache), or NULL. */
static inline __attribute__((unused)) const uint8_t *fl_anchor_image_uuid(const void *header) {
    uint32_t h[6];
    if (!header) return 0;
    memcpy(h, header, sizeof h);
    if (h[0] != 0xfeedfacfu) return 0;
    const uint8_t *lc = (const uint8_t *)header + 32, *end = lc + h[5];
    for (uint32_t i = 0; i < h[4] && lc + 8 <= end; i++) {
        uint32_t c[2];
        memcpy(c, lc, sizeof c);
        if (c[1] < 8 || lc + c[1] > end) return 0;
        if (c[0] == 0x1b && c[1] >= 24) return lc + 8;
        lc += c[1];
    }
    return 0;
}
/* The row for the image at header (matched by its LC_UUID), or NULL: no row means this runtime has no measured site. */
static inline __attribute__((unused)) const fl_anchor_row *fl_anchor_find(const fl_anchor_row *rows, unsigned n, const void *header) {
    const uint8_t *u = fl_anchor_image_uuid(header);
    for (unsigned i = 0; u && i < n; i++)
        if (!memcmp(rows[i].uuid, u, 16)) return &rows[i];
    return 0;
}
#define FL_ANCHOR(name, header) fl_anchor_find(fl_anchor_##name, (unsigned)(sizeof(fl_anchor_##name) / sizeof(fl_anchor_##name[0])), (header))
#endif
/* uikitcore.gesture-environment.force-update: -[UIGestureEnvironment _forceUpdateForSpringBoardOnly] in UIKitCore.framework/UIKitCore */
static const fl_anchor_row fl_anchor_pg_force[] __attribute__((unused)) = {
    {"ios-26.5-23F77", {0x12,0x46,0x36,0x77,0xbe,0x34,0x38,0xf7,0x9e,0x11,0x34,0x21,0xbb,0xf3,0x62,0xfc}, 0xc8c7d8, 8, {0xd100c3ff,0xa9014ff4,0xa9027bfd,0x910083fd,0xb40004a0,0xaa0003f3,0x9000dfe8,0xf947d508}, 0, {0}},
};
/* END GENERATED runtime anchors */

static const struct mach_header_64 *pg_uikit(void) {
    for (uint32_t i = 0, n = _dyld_image_count(); i < n; ++i) {
        const char *name = _dyld_get_image_name(i);
        static const char suffix[] = "/UIKitCore.framework/UIKitCore";
        size_t l = name ? strlen(name) : 0, s = sizeof(suffix) - 1;
        if (l >= s && !strcmp(name + l - s, suffix)) return (const struct mach_header_64 *)_dyld_get_image_header(i);
    }
    return NULL;
}

static void pg_marker(id self, SEL cmd) {}
static void pg_teardown(id self, SEL cmd) {
    UIGestureRecognizer *gate = pg_gate_ivar ? object_getIvar(self, pg_gate_ivar) : nil;
    if (gate && gate.state == UIGestureRecognizerStateEnded) {
        id env = ((id (*)(id, SEL))objc_msgSend)(UIApplication.sharedApplication, @selector(_gestureEnvironment));
        BOOL updating = env && pg_updating_ivar ? *(BOOL *)((char *)(__bridge void *)env + ivar_getOffset(pg_updating_ivar)) : YES;
        if (env && !updating) {
            pg_force_update(env);
            if (pg_applied++ < 16)
                fprintf(stderr, "frostline-passthrough-gate applied the Ended gate before teardown (gate state now %ld)\n", (long)gate.state);
        }
    }
    pg_teardown_orig(self, cmd);
}

__attribute__((constructor)) static void pg_install(void) {
    const char *e = getenv("FROSTLINE_PASSTHROUGH_GATE");
    if (e && !strcmp(e, "0")) { fprintf(stderr, "frostline-passthrough-gate off (FROSTLINE_PASSTHROUGH_GATE=0)\n"); return; }
    Class interaction = objc_getClass("_UIPassthroughScrollInteraction"), environment = objc_getClass("UIGestureEnvironment");
    const struct mach_header_64 *h = pg_uikit();
    const fl_anchor_row *force = FL_ANCHOR(pg_force, h);
    const char *why = NULL;
    if (!interaction || !environment) why = "classes missing";
    else if (!force) why = "no force-update anchor for this UIKitCore LC_UUID";
    else if (memcmp((const char *)h + force->offset, force->words, 4 * force->nwords)) why = "force-update bytes differ";
    else if (!(pg_gate_ivar = class_getInstanceVariable(interaction, "_gestureGate"))) why = "_gestureGate ivar missing";
    else if (!(pg_updating_ivar = class_getInstanceVariable(environment, "_isUpdatingGestureEnvironment"))) why = "_isUpdatingGestureEnvironment ivar missing";
    else if (![UIApplication instancesRespondToSelector:@selector(_gestureEnvironment)]) why = "-[UIApplication _gestureEnvironment] missing";
    Method m = why ? NULL : class_getInstanceMethod(interaction, @selector(_tearDown));
    if (!why && !m) why = "-_tearDown missing";
    if (why) { fprintf(stderr, "frostline-passthrough-gate not installed: %s\n", why); return; }
    if (!class_addMethod(interaction, sel_registerName("_frostlinePassthroughGate"), (IMP)pg_marker, "v@:")) return;   /* another image installed it */
    pg_force_update = (void (*)(id))((const char *)h + force->offset);
    pg_teardown_orig = (void (*)(id, SEL))method_setImplementation(m, (IMP)pg_teardown);
    fprintf(stderr, "frostline-passthrough-gate installed\n");
}
