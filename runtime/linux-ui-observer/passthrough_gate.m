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

static const uint8_t pg_uuid[16] = {0x12,0x46,0x36,0x77,0xBE,0x34,0x38,0xF7,0x9E,0x11,0x34,0x21,0xBB,0xF3,0x62,0xFC};   /* 23F77 UIKitCore */
static const uint32_t pg_force_offset = 0xc8c7d8;
static const uint32_t pg_force_bytes[8] = {0xd100c3ff,0xa9014ff4,0xa9027bfd,0x910083fd,0xb40004a0,0xaa0003f3,0x9000dfe8,0xf947d508};

static const struct mach_header_64 *pg_uikit(void) {
    for (uint32_t i = 0, n = _dyld_image_count(); i < n; ++i) {
        const char *name = _dyld_get_image_name(i);
        static const char suffix[] = "/UIKitCore.framework/UIKitCore";
        size_t l = name ? strlen(name) : 0, s = sizeof(suffix) - 1;
        if (l >= s && !strcmp(name + l - s, suffix)) return (const struct mach_header_64 *)_dyld_get_image_header(i);
    }
    return NULL;
}

static int pg_uuid_ok(const struct mach_header_64 *h) {
    if (!h || h->magic != MH_MAGIC_64) return 0;
    const uint8_t *p = (const uint8_t *)(h + 1);
    for (uint32_t i = 0; i < h->ncmds; ++i) {
        const struct load_command *lc = (const struct load_command *)p;
        if (lc->cmd == LC_UUID) return !memcmp(((const struct uuid_command *)lc)->uuid, pg_uuid, 16);
        p += lc->cmdsize;
    }
    return 0;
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
    const char *why = NULL;
    if (!interaction || !environment) why = "classes missing";
    else if (!pg_uuid_ok(h)) why = "UIKitCore LC_UUID is not 23F77's";
    else if (memcmp((const char *)h + pg_force_offset, pg_force_bytes, sizeof(pg_force_bytes))) why = "force-update bytes differ";
    else if (!(pg_gate_ivar = class_getInstanceVariable(interaction, "_gestureGate"))) why = "_gestureGate ivar missing";
    else if (!(pg_updating_ivar = class_getInstanceVariable(environment, "_isUpdatingGestureEnvironment"))) why = "_isUpdatingGestureEnvironment ivar missing";
    else if (![UIApplication instancesRespondToSelector:@selector(_gestureEnvironment)]) why = "-[UIApplication _gestureEnvironment] missing";
    Method m = why ? NULL : class_getInstanceMethod(interaction, @selector(_tearDown));
    if (!why && !m) why = "-_tearDown missing";
    if (why) { fprintf(stderr, "frostline-passthrough-gate not installed: %s\n", why); return; }
    if (!class_addMethod(interaction, sel_registerName("_frostlinePassthroughGate"), (IMP)pg_marker, "v@:")) return;   /* another image installed it */
    pg_force_update = (void (*)(id))((const char *)h + pg_force_offset);
    pg_teardown_orig = (void (*)(id, SEL))method_setImplementation(m, (IMP)pg_teardown);
    fprintf(stderr, "frostline-passthrough-gate installed\n");
}
