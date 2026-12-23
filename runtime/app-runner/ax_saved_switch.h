// The accessibility switch as the device saved it, off again for the app process that starts now.
//
// The observer turns accessibility on after the first frame, through libAccessibility, and libAccessibility saves it. An app process
// that started later on the same device (a relaunch, the next `up`) read it ON, and UIKit ran its whole accessibility start inside the
// launch, before the first frame. run.py writes two of the three keys off, once for each boot of the device's services, not for each
// app process. MEASURED, Ignite, the app replaced alone: about 640 of the main thread's 978 ms before didFinishLaunching.
//
// Three keys: ApplicationAccessibilityEnabled (UIKit then loads UIKit.axbundle), AutomationEnabled, and AccessibilityEnabled,
// which libAccessibility derives from the others and saves too (UIKit then loads AccessibilitySettingsLoader.bundle).
//
// Written with CFPreferences and NOT with _AXSApplicationAccessibilitySetEnabled(0). That one posts a Darwin notification, and UIKit in
// every process that is up then stops its accessibility server. libAccessibility keeps the value in each process and reads it again
// only at that notification, so a process that is up never sees this write. A process that starts between this write and the
// switch-on after the first frame reads off and gets the switch-on's notification, as at a device's first start.
#ifndef FL_AX_SAVED_SWITCH_H
#define FL_AX_SAVED_SWITCH_H
#include <CoreFoundation/CoreFoundation.h>

// Before anything in this process asks libAccessibility (it asks the preferences once). Returns how many of the keys were on.
static inline int fl_ax_saved_off(void) {
    const CFStringRef domain = CFSTR("com.apple.Accessibility");
    const CFStringRef keys[] = {CFSTR("ApplicationAccessibilityEnabled"), CFSTR("AutomationEnabled"), CFSTR("AccessibilityEnabled")};
    int on = 0;
    for (unsigned k = 0; k < sizeof keys / sizeof *keys; k++) {
        if (!CFPreferencesGetAppBooleanValue(keys[k], domain, NULL)) continue;
        CFPreferencesSetValue(keys[k], kCFBooleanFalse, domain, kCFPreferencesCurrentUser, kCFPreferencesAnyHost);
        on++;
    }
    return on;
}
#endif
