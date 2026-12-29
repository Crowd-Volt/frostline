/* An app that declares in its Info.plist that it uses one of iOS's services finds it running when it asks.
 *
 * On an iPhone they are up long before an app is opened. Here one starts with its first message, and most are there in 0.2 s, which nobody sees: Contacts,
 * Photos, the media library (MEASURED iOS 26.5). Health takes 0.6 s and more, and an app that opens its next page with the answer stood still that
 * long after the tap. So once the app's first picture is up, it tells DisplayHost what it declares (launcher.c linux_display_service_declared), which
 * starts the service then and lets it stay longer than one that was asked once. The app's own start pays nothing for it, and an app that declares
 * none of these tells nothing. The calendar is asked for earlier than that: early_calendar.h. */
#include <CoreFoundation/CoreFoundation.h>
#include <mach/mach.h>
#include <stdio.h>

extern kern_return_t bootstrap_look_up(mach_port_t, const char *, mach_port_t *);

static void fl_early_services(CFDictionaryRef info) {
    const struct { CFStringRef key; const char *service; } declared[] = {
        {CFSTR("NSHealthShareUsageDescription"), "com.apple.healthd.server"},
        {CFSTR("NSHealthUpdateUsageDescription"), "com.apple.healthd.server"},
    };
    const char *told = "";
    for (unsigned i = 0; info && i < sizeof(declared) / sizeof(declared[0]); i++) {
        if (!CFDictionaryGetValue(info, declared[i].key) || !strcmp(told, declared[i].service)) continue;
        char word[128];
        mach_port_t none = MACH_PORT_NULL;
        snprintf(word, sizeof word, "dev.frostline.declared.%s", told = declared[i].service);
        bootstrap_look_up(bootstrap_port, word, &none);   /* the question is the message: nobody has a name like this */
        fprintf(stderr, "linux-ui-observer early-service name=%s\n", told);
    }
}
