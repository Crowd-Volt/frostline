/* question_icons.m: Apple's Settings, on a quiet phone, asks for the icons of the system's questions (run.py questions_set).
 *
 * The permission service (tccd) draws the icon of a question when an app first asks it, and keeps it as a file in its own tmp folder. It gives
 * the same file to a program that may have it (com.apple.private.tcc.icons_for_prompts, which Settings has for its own pages): one call of the
 * TCC framework for each question. Here Settings makes those calls once, so that no app has to wait for the drawing.
 *
 * Only with FROSTLINE_DRAW_QUESTION_ICONS=1, which the launcher gives to a phone that nobody uses. The runner takes the files when DONE is there,
 * and looks at each of them itself. */
#import <Foundation/Foundation.h>
#include <dlfcn.h>

#define DONE @"/Users/runner/tmp/frostline-question-icons"
#define AFTER_S 3   /* Settings has its own first picture then */

static void question_icons_ask(void) {
    void *tcc = dlopen("/System/Library/PrivateFrameworks/TCC.framework/TCC", RTLD_NOW);
    const char *(*question)(int32_t) = tcc ? (const char *(*)(int32_t))dlsym(tcc, "TCCAuthPromptIconString") : NULL;   // NULL after the last one
    CFStringRef (*path)(int32_t, bool) = tcc ? (CFStringRef (*)(int32_t, bool))dlsym(tcc, "TCCCopyIconResourcePathForService") : NULL;
    int asked = 0, drawn = 0;
    for (int32_t i = 0; question && path && i < 256; i++) {
        if (!question(i)) {
            if (i) break;
            continue;
        }
        asked++;
        CFStringRef p = path(i, true);   // with the hand, as a question shows it; waits for the service
        if (p) {
            drawn++;
            CFRelease(p);
        }
    }
    fprintf(stderr, "frostline-question-icons asked=%d drawn=%d\n", asked, drawn);
    [@"" writeToFile:DONE atomically:YES encoding:NSUTF8StringEncoding error:NULL];
}

__attribute__((constructor)) static void question_icons_init(void) {
    const char *on = getenv("FROSTLINE_DRAW_QUESTION_ICONS");
    if (!on || strcmp(on, "1") || !CFBundleGetMainBundle()) return;
    CFStringRef app = CFBundleGetIdentifier(CFBundleGetMainBundle());   // no other program would be answered
    if (!app || !CFEqual(app, CFSTR("com.apple.Preferences"))) return;
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, AFTER_S * (int64_t)NSEC_PER_SEC), dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
        question_icons_ask();
    });
}
