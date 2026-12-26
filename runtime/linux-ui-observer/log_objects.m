#import <dlfcn.h>
#import <os/log.h>
#import <stdio.h>
#import <stdlib.h>
#import <string.h>
#include "entry_patch.h"
#include "first_copy.h"
#include "fl_log_objects.h"

/*
 * Every os_log subsystem and category has a log object of its own, also while the system log is off (fl_log_objects.h says why).
 *
 * Mechanism: a 16-byte branch at the entry of os_log_create (entry_patch.h), for every caller in the process: the app, Swift's OSLog and
 * Logger, the frameworks. Apple's function runs first, through a trampoline; only its answer OS_LOG_DISABLED is replaced, so with the log
 * on (frostline up --app-logs) every object is Apple's. The site is the exported symbol, so no offset of one iOS version is kept: the
 * four displaced instructions must be of the kinds a function's frame is made with, which run the same at another address.
 * Linked into the observer (the app), FrostlineHostedTree (the app under a UI test, view services) and FrostlineXPCServiceRole
 * (an app's extensions, extensionkitservice, hosted framework services). An extension loads the last two: the first copy works
 * (first_copy.h).
 * Kill-switch: FROSTLINE_LOG_OBJECTS=0. One stderr line when the function looks different and is left alone.
 */

typedef void *(*CreateFn)(const char *subsystem, const char *category);   // os_log_t: plain pointers here, nothing counts references
static void *g_real;
FL_FIRST_COPY(frostline_log_objects_mark)

static void *create(const char *subsystem, const char *category) {
    void *log = ((CreateFn)g_real)(subsystem, category);
    if (log != (void *)&_os_log_disabled) return log;
    void *own = fl_log_object(log, subsystem, category);
    return own ? own : log;
}

__attribute__((constructor))
static void frostline_log_objects_init(void) {
    const char *v = getenv("FROSTLINE_LOG_OBJECTS");
    if ((v && !strcmp(v, "0")) || !fl_first_copy()) return;
    const char *why = fl_entry_detour(dlsym(RTLD_DEFAULT, "os_log_create"), (void *)create, &g_real);
    if (why) fprintf(stderr, "frostline-log-objects %s\n", why);
}
