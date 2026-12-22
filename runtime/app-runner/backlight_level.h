// The backlight level apps read: the state of one notify name. backboardd publishes it on a simulator (the screen's on-factor x 100,
// fully on is 1.0 and off is 0; INFERRED from 26.5's backboardd, not read on a Mac). There is no backboardd here, so notifyd holds
// it (linux-uikit-mark/backlight.h) and `device lock` / `device unlock` change it (text_input.m).
//
// notifyd keeps a state only while somebody is registered for its name, and answers 0 without an error for a name nobody set.
#ifndef FL_BACKLIGHT_LEVEL_H
#define FL_BACKLIGHT_LEVEL_H
#include <notify.h>
#include <stdint.h>

#define FL_BACKLIGHT_NAME "com.apple.backboardd.backlight.changed"
#define FL_BACKLIGHT_ON 100
#define FL_BLANKED_NAME "com.apple.springboard.hasBlankedScreen"

// Sets the level and tells everybody who listens. *token stays registered; -1 at first.
static inline uint32_t fl_backlight_set(int *token, uint64_t level) {
    uint32_t status = NOTIFY_STATUS_OK;
    if (*token < 0 && (status = notify_register_check(FL_BACKLIGHT_NAME, token)) != NOTIFY_STATUS_OK) *token = -1;
    if (status == NOTIFY_STATUS_OK) status = notify_set_state(*token, level);
    if (status == NOTIFY_STATUS_OK) status = notify_post(FL_BACKLIGHT_NAME);
    return status;
}

static inline int fl_state_is_zero(const char *name) {
    int token = -1;
    uint64_t state = 1;
    if (notify_register_check(name, &token) != NOTIFY_STATUS_OK) return 0;
    int zero = notify_get_state(token, &state) == NOTIFY_STATUS_OK && state == 0;
    notify_cancel(token);
    return zero;
}

// An app that starts is on the screen. When the app that was locked went away, SpringBoard's lock names went with its
// registrations, but the level it set to 0 stayed, because notifyd holds that name: the new app would find a screen that is off.
static inline void fl_backlight_app_started(void) {
    static int token = -1;
    if (fl_state_is_zero(FL_BACKLIGHT_NAME) && fl_state_is_zero(FL_BLANKED_NAME)) (void)fl_backlight_set(&token, FL_BACKLIGHT_ON);
}
#endif
