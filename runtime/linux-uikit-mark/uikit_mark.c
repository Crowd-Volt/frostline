// lab 2 C56: "does this hosted process run UIKit?" from the process itself, for DisplayHost's C18 rule (display.c
// uis_process_maps_uikit). DisplayHost inserts /bin/LinuxUIKitMark.dylib into every job it spawns. dyld calls the add-image
// callback for every image already loaded and every later one (shared-cache images and dlopen()ed bundles included); when
// UIKitCore is added, this writes the empty file /.frostline-uikit/<pid> (the prefix root inside the vchroot) once.
// /proc/<pid>/maps cannot see UIKitCore once the shared dyld cache is admitted (lab 4 L4-0110: the image is a range of the
// cache file), so the maps test alone answered "no UIKit" for every process. Generic: nothing names a process. No output, no
// other effect; if the directory is missing the open fails and nothing happens.
// The same dylib carries the preferences flush of cfprefsd (cfprefs_flush.h), the end of a service that has nothing to do (job_idle_end.h), the
// answer to a service that wants to know when the machine sleeps (system_power.h), the place where one that has no business on the internet asks for
// a server's name (names_of_nobody.h), the length of Swift's pauses in one (service_pauses.h) and the first share sheet's wait for the apps' extensions
// (first_extensions.h).
#include <dlfcn.h>
#include <fcntl.h>
#include <mach-o/dyld.h>
#include <stdio.h>
#include <string.h>
#include <unistd.h>
#include <pthread.h>
#include <stdlib.h>
#include <notify.h>
#include <dispatch/dispatch.h>
#include <stdint.h>
#include "cfprefs_flush.h"
#include "../linux-ui-observer/fl_image_name.h"
#include "job_idle_end.h"
#include "system_power.h"
#include "names_of_nobody.h"
#include "service_pauses.h"
#include "first_extensions.h"

static volatile int frostline_uikit_marked;
static volatile int frostline_main_queue_ran;

static void frostline_main_queue_mark(void *unused) { (void)unused; __atomic_store_n(&frostline_main_queue_ran, 1, __ATOMIC_RELEASE); }

static void *frostline_ax_loaded_main(void *unused) {
    (void)unused;
    /* lab 2 t133: nothing below may run while dyld still runs the app's initializers. libAccessibility's first calls dlopen;
     * if an image's +load also calls dlopen on the main thread, the two threads take dyld's lock and the ObjC load lock in
     * opposite orders and the app hangs before it checks in (SwiftRadio with LNPopupUI: XCTest "does not have a process ID",
     * MEASURED t133 y1, CPU flat, main thread in notifyObjCInit -> +load -> dlopen, this thread in dlopen -> notifyObjCInit).
     * The main queue drains only once main() runs the main run loop, after every initializer: wait for it (5 min bound). */
    for (int i = 0; i < 6000 && !__atomic_load_n(&frostline_main_queue_ran, __ATOMIC_ACQUIRE); i++) usleep(50000);
    /* as C104: automation on (testmanagerd set it before the launch) or application accessibility on; the app's direct-mode
     * preference cache can lag the latter (C104 note), so automation alone is enough */
    unsigned char (*app_ax)(void) = NULL, (*automation)(void) = NULL;
    for (int i = 0; i < 240; i++) {   /* 0.25 s steps, 60 s */
        usleep(250000);
        if (!app_ax) { void *h = dlopen("/usr/lib/libAccessibility.dylib", RTLD_LAZY | RTLD_NOLOAD);
            if (h) { app_ax = (unsigned char (*)(void))dlsym(h, "_AXSApplicationAccessibilityEnabled");
                     automation = (unsigned char (*)(void))dlsym(h, "_AXSAutomationEnabled"); } }
        if ((app_ax && app_ax()) || (automation && automation())) break;
    }
    usleep(500000);
    uint32_t st = notify_post("com.apple.accessibility.loaded");
    fprintf(stderr, "frostline-ax-loaded-post pid=%d app_ax=%d status=%u\n", (int)getpid(), app_ax ? (int)app_ax() : -1, st);
    return NULL;
}

static void frostline_uikit_image(const struct mach_header *mh, intptr_t slide) {
    (void)slide;
    if (frostline_uikit_marked) return;
    const char *name = fl_image_install_name(mh);
    if (!name || !strstr(name, "/UIKitCore.framework/UIKitCore")) return;
    frostline_uikit_marked = 1;
    char path[64];
    snprintf(path, sizeof(path), "/.frostline-uikit/%d", (int)getpid());
    int fd = open(path, O_WRONLY | O_CREAT | O_TRUNC, 0600);
    if (fd >= 0) close(fd);
    /* lab 2 C108: UI test runs with the app under test as a job (run.py C108: LINUX_DISPLAY_AX_LOADED_ON_CHECKIN=1). A device's
     * accessibility stack posts kAXAccessibilityLoaded (com.apple.accessibility.loaded) once the launched app has loaded
     * accessibility, and testmanagerd waits for it after XCUIApplication.launch ("Application ... has not loaded
     * accessibility", MEASURED t49 u49c). C104 posts it from the runner (ui_observer.m) for the runner's own launch only;
     * here an application job (launchd label UIKitApplication:<bundle id>) posts it once its application accessibility is on.
     * DisplayHost cannot post it itself (notify_post status 9: no notifyd connection, MEASURED u49d). */
    const char *on = getenv("LINUX_DISPLAY_AX_LOADED_ON_CHECKIN"), *svc = getenv("XPC_SERVICE_NAME");
    if (on && !strcmp(on, "1") && svc && !strncmp(svc, "UIKitApplication:", 17)) {
        dispatch_async_f(dispatch_get_main_queue(), NULL, frostline_main_queue_mark);
        pthread_t t;
        if (!pthread_create(&t, NULL, frostline_ax_loaded_main, NULL)) pthread_detach(t);
    }
}

__attribute__((constructor)) static void frostline_uikit_mark_init(void) {
    _dyld_register_func_for_add_image(frostline_uikit_image);
    frostline_cfprefs_flush_init();
    frostline_power_init();
    frostline_names_init();
    frostline_service_pauses_init();
    frostline_first_extensions_init();
    frostline_job_idle_end_init();
}
