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
// every process that is up then stops its accessibility server. libAccessibility keeps the values in each process and reads them again
// only at such a notification, so a process that is up does not see this write. A process that starts between this write and the
// switch-on after the first frame reads off and gets the switch-on's notification, as at a device's first start.
#ifndef FL_AX_SAVED_SWITCH_H
#define FL_AX_SAVED_SWITCH_H
#include <CoreFoundation/CoreFoundation.h>

#define FL_AX_KEYS {CFSTR("ApplicationAccessibilityEnabled"), CFSTR("AutomationEnabled"), CFSTR("AccessibilityEnabled")}
static unsigned fl_ax_taken;   // a bit for each key that was on and is written off now

static inline void fl_ax_write(CFStringRef key, CFBooleanRef value) {
    CFPreferencesSetValue(key, value, CFSTR("com.apple.Accessibility"), kCFPreferencesCurrentUser, kCFPreferencesAnyHost);
}

// Before anything in this process asks libAccessibility (it asks the preferences once). Returns how many of the keys were on.
static inline int fl_ax_saved_off(void) {
    const CFStringRef keys[] = FL_AX_KEYS;
    int on = 0;
    for (unsigned k = 0; k < sizeof keys / sizeof *keys; k++) {
        if (!CFPreferencesGetAppBooleanValue(keys[k], CFSTR("com.apple.Accessibility"), NULL)) continue;
        fl_ax_write(keys[k], kCFBooleanFalse);
        fl_ax_taken |= 1u << k;
        on++;
    }
    return on;
}

// Right before the switch-on. libAccessibility saves the first key, notifies, and only then saves the third, and a process that is up
// reads all of them at that notification: it saw the third one off for 10 ms (MEASURED). With what was taken back in place first, it
// sees no change at all. This process still has its own values, all off, so the switch-on is the same for it.
static inline void fl_ax_saved_back(void) {
    const CFStringRef keys[] = FL_AX_KEYS;
    for (unsigned k = 0; k < sizeof keys / sizeof *keys; k++) if (fl_ax_taken & 1u << k) fl_ax_write(keys[k], kCFBooleanTrue);
    fl_ax_taken = 0;
}
#endif
