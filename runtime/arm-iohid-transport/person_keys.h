/* Who presses the keys: a person at a viewer's keyboard (a `frostline live` line with "person"), or a program (`frostline type`, a flow).
 *
 * iOS corrects what a person types and leaves what a UI test types as it is ("hello world" stays "hello world" after typeText on
 * Apple's simulator, and is "Hello world" from a keyboard: MEASURED 26.5). Both come to a Frostline phone as the same hardware keys, so the
 * plan says whose they are: a key step's arg is the HID usage page, with FL_PERSON_KEY above it for a person's. The injector
 * (DisplayHost) keeps that of the last plan with keys as the state of a notification, and kbd reads it at each key (app-runner/ax_lookup_cache.m).
 * A UI test's own keys and text come beside the plans; the injector says "a program's" before each of them, whoever typed last.
 * No notifyd, or no word yet: a program's. Go: canon/go/domain/gesture/keys.go. */
#pragma once
#include <notify.h>
#include <pthread.h>
#include <stdint.h>
#include <stdio.h>

#define FL_PERSON_KEY 0x10000u
#define FL_PERSON_KEYS_NAME "dev.frostline.keys.person"

static inline uint32_t fl_key_page(uint32_t arg) { return arg & 0xffffu; }

extern void linux_display_notify_client(int on) __attribute__((weak_import));   /* arm-display/launcher.c: DisplayHost's notifications are off until somebody asks */

/* the injector's, from the thread of the plans and from the one of a UI test's events; also after a new start of the display host, when kbd still holds the name with the old word */
static inline void fl_person_keys_say(int person) {
    static pthread_mutex_t one = PTHREAD_MUTEX_INITIALIZER;
    static int token = -1, told;
    uint32_t why = NOTIFY_STATUS_OK;
    pthread_mutex_lock(&one);
    if (token < 0) {
        if (linux_display_notify_client) linux_display_notify_client(1);
        why = notify_register_check(FL_PERSON_KEYS_NAME, &token);
        if (why != NOTIFY_STATUS_OK) token = -1;
    }
    if (why == NOTIFY_STATUS_OK) why = notify_set_state(token, person ? 1 : 0);
    if (why != NOTIFY_STATUS_OK && !told++) fprintf(stderr, "frostline-keys no word to the keyboard status=%u: a person's keys are not corrected\n", why);
    pthread_mutex_unlock(&one);
}

static inline int fl_person_keys(void) {
    static int token = -1;
    uint64_t state = 0;
    if (token < 0 && notify_register_check(FL_PERSON_KEYS_NAME, &token) != NOTIFY_STATUS_OK) { token = -1; return 0; }
    return notify_get_state(token, &state) == NOTIFY_STATUS_OK && state == 1;
}
