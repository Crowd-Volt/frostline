// The backlight level UIKit reads: the state of one notify name. backboardd publishes it on a simulator (the screen's on-factor x 100,
// fully on is 1.0 and off is 0; INFERRED from 26.5's backboardd, not read on a Mac). There is no backboardd here and nobody set it, so
// every app read 0, which UIKit takes for a screen that is off: it then ends each animation it runs itself at once, and a navigation
// push, a pop and the zoom transition were one frame (MEASURED on 26.5: at 0 a push ends after 80 ms with no position between; at 1
// after 535 ms with 21).
//
// The app of the device holds the level, as it holds the lock names (text_input.m). No system process does: notifyd cannot ask itself
// while it starts (a thread of ours in it took libnotify's lock and waited for an answer only notifyd's own start could give, which
// waited for that lock: 4 of 24 cold starts hung, MEASURED), and a daemon notifyd or launchd waits for has the same trap.
//
// notifyd keeps a state only while somebody is registered for its name, and answers 0 without an error for a name nobody set.
#ifndef FL_BACKLIGHT_LEVEL_H
#define FL_BACKLIGHT_LEVEL_H
#include <notify.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#define FL_BACKLIGHT_NAME "com.apple.backboardd.backlight.changed"
#define FL_BLANKED_NAME "com.apple.springboard.hasBlankedScreen"

// The level of a screen that is on. `up --instant-navigation` keeps it at 0 for the whole run (launch.py sets the variable in the app
// only), so UIKit lands its own pushes, pops and zooms at once. Only this level says dark: the lock names stay as they are, so the
// device is not locked.
static inline uint64_t fl_backlight_on(void) {
    const char *instant = getenv("FROSTLINE_INSTANT_NAVIGATION");
    return instant && !strcmp(instant, "1") ? 0 : 100;
}

static int fl_backlight_token = -1;   // the app's one registration, main queue only. Never cancelled: it keeps the state

static inline uint32_t fl_backlight_hold(void) {
    if (fl_backlight_token >= 0) return NOTIFY_STATUS_OK;
    uint32_t status = notify_register_check(FL_BACKLIGHT_NAME, &fl_backlight_token);
    if (status != NOTIFY_STATUS_OK) fl_backlight_token = -1;
    return status;
}

// Sets the level and tells everybody who listens.
static inline uint32_t fl_backlight_set(uint64_t level) {
    uint32_t status = fl_backlight_hold();
    if (status == NOTIFY_STATUS_OK) status = notify_set_state(fl_backlight_token, level);
    if (status == NOTIFY_STATUS_OK) status = notify_post(FL_BACKLIGHT_NAME);
    return status;
}

static inline int fl_screen_blanked(void) {
    int token = -1;
    uint64_t state = 0;
    if (notify_register_check(FL_BLANKED_NAME, &token) != NOTIFY_STATUS_OK) return 0;
    int blanked = notify_get_state(token, &state) == NOTIFY_STATUS_OK && state != 0;
    notify_cancel(token);
    return blanked;
}

// An app that starts is on the screen, unless the device is locked. Called on the main queue once it runs, so after the app's
// initializers, and whoever held a lock of libnotify or dyld in them is done. UIKit may have read 0 before that: it hears the change,
// as on a device whose screen comes on. A level that is there already (another app of the device holds it) stays, and this app holds
// it too, so it outlives that app.
static inline void fl_backlight_app_started(void) {
    uint64_t was = 0;
    uint32_t status = fl_backlight_hold();
    if (status == NOTIFY_STATUS_OK) status = notify_get_state(fl_backlight_token, &was);
    int on = (int)fl_backlight_on(), set = status == NOTIFY_STATUS_OK && on && was == 0 && !fl_screen_blanked();
    if (set) status = fl_backlight_set((uint64_t)on);
    fprintf(stderr, "frostline-backlight level=%d was=%d status=%u\n", set ? on : (int)was, (int)was, status);
}
#endif
