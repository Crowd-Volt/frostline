/* The keyboard of a phone with two screens (the iPhone Duo), drawn in the app as on every phone here, with the measures of Apple's.
 *
 * On iOS 27 Apple draws the keyboard in a program of its own (InputUI), and UIKit asks two things differently for it. In an app, with
 * Apple's flag for that program off (stack/runtimes, UIKit/keyboard_frontboard_scenes), both answers are wrong on this phone:
 *
 *  1. How far the keys stay from the edges. +[UIKeyboardImpl deviceSpecificPaddingForInterfaceOrientation:inputMode:] has two ways (READ,
 *     UIKitCore 24B91016s): for a keyboard that is a scene the fixed margins of a layout class (...:layoutClass:inputMode:, which knows this
 *     phone by name), otherwise the old rule, which takes the safe area of the keyboard's window. On the inner screen that window's safe
 *     area holds the clock's column, 84 points, so the keys were 717 points wide where Apple's are 801 (MEASURED), and lay 13 lower.
 *     Here UIKit's own new rule is asked for, in every posture.
 *  2. Where the fold is. -[UIKeyboardLayoutStar hasVerticalDivisionRegion] and -[UIInputWindowController frameForActiveRegion] ask the
 *     keyboard's own window for its reserved regions. That window is in a scene that UIKit makes for itself, which knows no fold, so the
 *     keys never parted. Here a keyboard window without a region answers with those of the app's window behind it, which has the same size.
 *     UIKit asks again whenever it lays the keys out; opening the phone from half to flat changes no size, so a fold asks for that once.
 *  3. Who says where the keyboard is. UIKit keeps a keyboard's window and its UIInputWindowController for each screen. When the phone folds
 *     with the keyboard up, the one on the screen that went dark lays itself out once more, and its answer came last: on the inner screen the
 *     app heard of a keyboard at {0, 437, 466, 241}, where Apple's says {0, 405, 951, 264} (MEASURED), and kept its page clear of the wrong
 *     place. Here a controller whose window is on a screen without a scene of the app takes no placement and tells nobody of its layout.
 *
 * The keys, their parting and its movement are UIKit's. Nothing of this runs on a phone with one screen (FROSTLINE_SCREENS is not set
 * there). The app's own windows, its safe areas and regions are not touched, and it hears nothing of it.
 * Off: FROSTLINE_TWO_SCREENS_KEYBOARD=0 (read at load). */
#import <UIKit/UIKit.h>
#import <objc/message.h>
#import <objc/runtime.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "first_copy.h"

FL_FIRST_COPY(frostline_two_screens_keyboard)

typedef UIEdgeInsets (*tk_margins)(id, SEL, NSInteger, NSInteger, id);
typedef id (*tk_regions)(id, SEL, id);
typedef void (*tk_place)(id, SEL, id, BOOL, BOOL, BOOL);
static SEL tk_screen, tk_traits, tk_class_of, tk_by_class, tk_active, tk_layout;
static void (*tk_updated)(id, SEL, id, id);
static void (*tk_laid)(id, SEL);
static tk_place tk_placed;

static UIEdgeInsets tk_padding(id self, SEL cmd, NSInteger orientation, id mode) {
    (void)cmd;
    id screen = ((id (*)(id, SEL))objc_msgSend)(self, tk_screen);
    id traits = ((id (*)(id, SEL, id, NSInteger, BOOL))objc_msgSend)(objc_getClass("UIKBScreenTraits"), tk_traits, screen, orientation, YES);
    const NSInteger kind = ((NSInteger (*)(id, SEL))objc_msgSend)(traits, tk_class_of);
    return ((tk_margins)objc_msgSend)(self, tk_by_class, orientation, kind, mode);
}

/* the app's window that lies behind the keyboard's: the key one of a scene of the app's own, as large as WINDOW */
static UIWindow *tk_behind(UIWindow *window) {
    UIApplication *app = ((id (*)(id, SEL))objc_msgSend)(objc_getClass("UIApplication"), @selector(sharedApplication));
    for (UIScene *scene in app.connectedScenes) {
        if ([scene class] != [UIWindowScene class] || scene.activationState > UISceneActivationStateForegroundInactive ||
            scene.activationState < UISceneActivationStateForegroundActive) continue;
        UIWindow *key = ((UIWindowScene *)scene).keyWindow;
        if (key && key != window && CGSizeEqualToSize(key.bounds.size, window.bounds.size)) return key;
    }
    return nil;
}

/* -reservedRegionsOfKind: of CLASS, a keyboard's window or the view that fills it: its own regions, else those of the window behind */
static void tk_give_regions(Class class) {
    const SEL sel = NSSelectorFromString(@"reservedRegionsOfKind:");
    Method m = class ? class_getInstanceMethod(class, sel) : NULL;
    if (!m) { fprintf(stderr, "frostline-two-screens-keyboard no regions of %s\n", class ? class_getName(class) : "a class that is gone"); return; }
    const tk_regions own = (tk_regions)method_getImplementation(m);
    IMP with = imp_implementationWithBlock(^id(UIView *view, id kind) {
        NSArray *has = own(view, sel, kind);
        UIWindow *window = [view isKindOfClass:[UIWindow class]] ? (UIWindow *)view : view.window;
        if (has.count || !window || !CGSizeEqualToSize(view.bounds.size, window.bounds.size)) return has;
        UIWindow *behind = tk_behind(window);
        return behind ? own(behind, sel, kind) : has;
    });
    if (!class_addMethod(class, sel, with, method_getTypeEncoding(m))) method_setImplementation(m, with);
}

/* the window of the keyboard's CONTROLLER is on a screen where the app has no scene, and has one on another: the phone was folded away from it */
static BOOL tk_left(UIViewController *controller) {
    UIWindowScene *keyboard = controller.viewIfLoaded.window.windowScene;
    UIApplication *app = ((id (*)(id, SEL))objc_msgSend)(objc_getClass("UIApplication"), @selector(sharedApplication));
    BOOL elsewhere = NO;
    if (!keyboard) return NO;
    for (UIScene *scene in app.connectedScenes) {
        if ([scene class] != [UIWindowScene class] || scene.activationState > UISceneActivationStateForegroundInactive ||
            scene.activationState < UISceneActivationStateForegroundActive) continue;
        if (((UIWindowScene *)scene).screen == keyboard.screen) return NO;
        elsewhere = YES;
    }
    return elsewhere;
}

static void tk_lay(id self, SEL cmd) { if (!tk_left(self)) tk_laid(self, cmd); }

static void tk_put(id self, SEL cmd, id placement, BOOL quietly, BOOL animated, BOOL split) {
    if (!tk_left(self)) tk_placed(self, cmd, placement, quietly, animated, split);
}

/* a posture arrived: the keys are laid out once more, after everything else that this posture changes */
static void tk_folded(id self, SEL cmd, id scene, id settings) {
    tk_updated(self, cmd, scene, settings);
    dispatch_async(dispatch_get_main_queue(), ^{
        id keyboard = ((id (*)(id, SEL))objc_msgSend)(objc_getClass("UIKeyboardImpl"), tk_active);
        UIView *keys = [keyboard respondsToSelector:tk_layout] ? ((id (*)(id, SEL))objc_msgSend)(keyboard, tk_layout) : nil;
        if (keys.window) [keys setNeedsLayout];
    });
}

__attribute__((constructor)) static void frostline_two_screens_keyboard_install(void) {
    const char *off = getenv("FROSTLINE_TWO_SCREENS_KEYBOARD");
    if (!getenv("FROSTLINE_SCREENS") || (off && !strcmp(off, "0")) || !fl_first_copy()) return;
    tk_screen = NSSelectorFromString(@"keyboardScreen"); tk_traits = NSSelectorFromString(@"traitsWithScreen:orientation:ignoreRemoteKeyboard:");
    tk_class_of = NSSelectorFromString(@"defaultLayoutClassForScreenTraits"); tk_active = NSSelectorFromString(@"activeInstance");
    tk_by_class = NSSelectorFromString(@"deviceSpecificPaddingForInterfaceOrientation:layoutClass:inputMode:"); tk_layout = NSSelectorFromString(@"_layout");
    Class keyboard = objc_getClass("UIKeyboardImpl"), traits = objc_getClass("UIKBScreenTraits"), hinge = objc_getClass("_UISceneHingeStateClientComponent");
    Method padding = class_getClassMethod(keyboard, NSSelectorFromString(@"deviceSpecificPaddingForInterfaceOrientation:inputMode:"));
    Class windows = objc_getClass("UIInputWindowController");
    const SEL lay = @selector(viewDidLayoutSubviews), put = NSSelectorFromString(@"setPlacement:quietly:animated:generateSplitNotification:");
    Method laid = class_getInstanceMethod(windows, lay), placed = class_getInstanceMethod(windows, put);
    Method updated = class_getInstanceMethod(hinge, NSSelectorFromString(@"scene:didUpdateSettings:"));
    if (!padding || !updated || !laid || !placed || !class_getClassMethod(keyboard, tk_by_class) || !class_getClassMethod(keyboard, tk_screen) || !class_getClassMethod(keyboard, tk_active) ||
        !class_getClassMethod(traits, tk_traits) || !class_getInstanceMethod(traits, tk_class_of)) {
        fprintf(stderr, "frostline-two-screens-keyboard not installed (UIKit's methods are not the ones it was written for)\n"); return; }
    method_setImplementation(padding, (IMP)tk_padding);
    tk_laid = (void (*)(id, SEL))method_getImplementation(laid);
    if (!class_addMethod(windows, lay, (IMP)tk_lay, method_getTypeEncoding(laid))) method_setImplementation(laid, (IMP)tk_lay);
    tk_placed = (tk_place)method_setImplementation(placed, (IMP)tk_put);
    tk_give_regions(objc_getClass("_UIRemoteKeyboardWindowLegacy"));
    tk_give_regions(objc_getClass("UIInputSetContainerView"));
    tk_updated = (void (*)(id, SEL, id, id))method_setImplementation(updated, (IMP)tk_folded);
    fprintf(stderr, "frostline-two-screens-keyboard installed\n");
}
