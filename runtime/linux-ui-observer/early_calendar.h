/* An app that declares in its Info.plist that it uses the calendar finds iOS's calendar service running when it asks.
 *
 * On an iPhone calaccessd is up long before an app is opened. Here it starts with its first message, and that start takes 0.65 s: 0.37 s are dyld's
 * walk through its 803 libraries, on one processor (MEASURED iOS 26.5, perf). An app that asks at its start, on the thread that loads its script,
 * stands still that long: Expo Go was up 0.35 s later than with this message (MEASURED, 8 CPUs, 5 starts a side).
 *
 * So the app sends the service one empty message as soon as its libraries are loaded. That starts it as a question would (launcher.c daemon_demand),
 * on another processor, and it is ready before the app's first question. The service never reads the message, it ends by itself when nobody asks
 * (job_idle_end.h), and an app that declares nothing starts nothing. The app that runs somebody's UI tests is no such app: Apple's declares every use
 * there is, for whatever a test may ask (MEASURED: in 141 of 141 starts of 59 apps under test the service came up, for nobody).
 *
 * On a machine with few processors there is no other one: run.py says so (LINUX_UI_OBSERVER_EARLY_CALENDAR=0), and the service starts with the
 * first question as before. An app that declares the calendar and does not ask at its start came up 0.23 s later for it on 2 processors (MEASURED). */
#include <CoreFoundation/CoreFoundation.h>
#include <mach/mach.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

extern kern_return_t bootstrap_look_up(mach_port_t, const char *, mach_port_t *);

static int fl_runs_tests(CFDictionaryRef info) {
    CFTypeRef name = info ? CFDictionaryGetValue(info, CFSTR("CFBundleIdentifier")) : NULL;
    return name && CFGetTypeID(name) == CFStringGetTypeID() && CFStringHasSuffix((CFStringRef)name, CFSTR(".xctrunner"));
}

static int fl_calendar_declared(CFDictionaryRef info) {
    return info && (CFDictionaryGetValue(info, CFSTR("NSCalendarsUsageDescription")) || CFDictionaryGetValue(info, CFSTR("NSCalendarsFullAccessUsageDescription")) ||
                    CFDictionaryGetValue(info, CFSTR("NSCalendarsWriteOnlyAccessUsageDescription")));
}

/* A phone without the service (Settings' own, noappsvc) has no such name and nothing is sent. The message waits for nothing. */
static void fl_early_calendar(CFDictionaryRef info) {
    const char *early = getenv("LINUX_UI_OBSERVER_EARLY_CALENDAR");
    if (!fl_calendar_declared(info) || fl_runs_tests(info) || (early && !strcmp(early, "0"))) return;
    mach_port_t service = MACH_PORT_NULL;
    kern_return_t kr = bootstrap_look_up(bootstrap_port, "com.apple.calaccessd", &service);
    if (!kr) {
        mach_msg_header_t wake = {.msgh_bits = MACH_MSGH_BITS(MACH_MSG_TYPE_MOVE_SEND, 0), .msgh_size = sizeof(wake), .msgh_remote_port = service};
        kr = mach_msg(&wake, MACH_SEND_MSG | MACH_SEND_TIMEOUT, sizeof(wake), 0, MACH_PORT_NULL, 0, MACH_PORT_NULL);
        if (kr) mach_port_deallocate(mach_task_self(), service);
    }
    fprintf(stderr, "linux-ui-observer early-calendar kr=%#x\n", kr);
}
