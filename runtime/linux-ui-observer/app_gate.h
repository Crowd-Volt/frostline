/* The process of an app that is registered for the first time starts beside its registration and stands here until that has ended.
 *
 * iOS installs an app before it starts it, and the first start of a new build does so here: a helper registers the bundle with LaunchServices,
 * and the app may not run before that (launcher.c, LINUX_DISPLAY_WAIT_READY: an app without an identity gets a paste alert for its own copy).
 * But the app's process spends its first half second in the loader, which asks LaunchServices nothing. So the launcher starts the process
 * at once and says here where to wait: <file>:<seconds>. This runs in the first constructor of the first library that is put into the app,
 * after the frameworks of iOS that the library needs and before every line of the app's own. The launcher makes the file when the
 * registration has ended or was given up, as it started the app then before. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static void fl_app_gate(void) {
    const char *said = getenv("LINUX_UI_OBSERVER_GATE");
    if (!said || !*said) return;
    char file[256];
    const char *colon = strrchr(said, ':');
    size_t n = colon ? (size_t)(colon - said) : strlen(said);
    long seconds = colon ? atol(colon + 1) : 0, waited = 0;
    if (n && n < sizeof(file)) {
        memcpy(file, said, n);
        file[n] = 0;
        for (; waited < seconds * 1000 && access(file, F_OK); waited += 5) usleep(5000);
        fprintf(stderr, "linux-ui-observer app-gate open=%d waited_ms=%ld\n", !access(file, F_OK), waited);
    }
    unsetenv("LINUX_UI_OBSERVER_GATE"); /* a program that the app starts has nothing to wait for */
}
