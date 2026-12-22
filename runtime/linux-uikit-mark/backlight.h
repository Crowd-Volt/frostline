// The device's screen is on. Without a backboardd nobody set the backlight level, so every app read 0, which UIKit takes for a
// screen that is off: it then ends each animation it runs itself at once, and a navigation push, a pop and the zoom transition
// were one frame (MEASURED on 26.5: at 0 a push ends after 80 ms with no position between; at 1 after 535 ms with 21).
//
// Included by uikit_mark.c: its dylib is already in every job DisplayHost spawns, and this part does nothing outside notifyd.
// notifyd itself is the holder, so the level is there for as long as the table it is in: for every app, relaunch and fork of
// the device, and again when notifyd starts again. (notifyd's own notify.conf has a `set` line for this, but it reads that
// file only when root owns it, and no file of a device is root's.)
//
// The request waits in notifyd's queue until notifyd serves it. A process that asked before got 0 and hears the change, as it
// would on a device whose screen comes on.
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "../app-runner/backlight_level.h"

static void *frostline_backlight_main(void *unused) {
    (void)unused;
    static int token = -1;   // never cancelled: it keeps the state
    uint32_t status = fl_backlight_set(&token, FL_BACKLIGHT_ON);
    fprintf(stderr, "frostline-backlight level=%d status=%u\n", FL_BACKLIGHT_ON, status);
    return NULL;
}

static void frostline_backlight_init(void) {
    const char *name = getprogname();
    if (!name || strcmp(name, "notifyd")) return;
    pthread_t thread;
    if (!pthread_create(&thread, NULL, frostline_backlight_main, NULL)) pthread_detach(thread);
}
