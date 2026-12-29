/* Swift's pauses in a service of iOS: Task.sleep, and every timeout and daily plan that is written with it. Swift counts them in the ticks of Apple's
 * machines while the clock here runs in nanoseconds, so each one lay in the past and ended at once. linux-ui-observer/swift_deadline.m sets that right in
 * every app; this does the same in the services that start because an app asked for them (launcher.c says which). MEASURED on iOS 26.5: homed, asked
 * for an app's homes, planned the same daily report 7,000 times a second for as long as it ran, and took more than a processor for it.
 *
 * On iOS 27 the services a phone has from its start need it as well, so there every one of them gets it (run.py job_pauses). MEASURED on 24B8117:
 * securityd wants a session with iCloud, whose service does not run here. Apple's own code asks, is refused and waits longer after each try; with
 * pauses of no length it asked about 900 times a second for as long as the phone lived, and took a processor for it. */
#define FL_SWIFT_DEADLINE_CALLED
#include "../linux-ui-observer/swift_deadline.m"

static void frostline_service_pauses_init(void) {
    if (!getenv("FROSTLINE_SERVICE_PAUSES")) return;
    unsetenv("FROSTLINE_SERVICE_PAUSES");   // this service's alone, not a program's that it starts
    frostline_swift_deadline_install();
}
