/* A UI test changes the phone between light and dark in Xcode's own words: `XCUIDevice.shared.appearance = .dark`.
 *
 * XCUIAutomation asks the test daemon for it: -[XCTRunnerDaemonSession updateAppearanceMode:completion:] and getAppearanceModeWithReply:.
 * The daemon writes UIKitServices' preference (UserInterfaceStyleMode) and waits 2 s for SpringBoard to say that the phone looks so
 * (the notification com.apple.UIKit.SystemUIServiceUserInterfaceStyleNotification), then goes on in silence (READ). Here no
 * SpringBoard reads that preference, so the phone stayed as it was. The two methods are answered in the test's own process by the line that
 * `frostline device appearance` writes too (/frames/appearance; the display host's answer in /frames/scene-appearance), so the word returns
 * when the scenes that are up have the new look, and an app that starts later starts with it.
 *
 * The runner says FROSTLINE_UITEST_APPEARANCE in a UI test: the look the phone starts with. Unset, as in every app, nothing here runs. */
#ifndef FROSTLINE_UITEST_APPEARANCE_H
#define FROSTLINE_UITEST_APPEARANCE_H
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* The look a line of /frames/appearance (or the runner's word) says: 1 light, 2 dark, 0 neither. */
static inline long fl_look_said(const char *s) {
    if (!s) return 0;
    if (!strcmp(s, "light")) return 1;
    if (!strcmp(s, "dark")) return 2;
    char *end; long v = strtol(s, &end, 10);
    return end != s && (!*end || *end == '\n') && (v == 1 || v == 2) ? v : 0;
}
/* The display host's answer about STYLE: 1 every scene that is up has it, 0 no answer yet, -1 a scene did not take it. A scene that is not up
 * yet (pending) takes it when it is, and one that is busy (timeout) when it gets to it: Apple's daemon goes on without a word there too. */
static inline int fl_look_answer(const char *line, long style) {
    long said; int scenes, sent, same, pending, refused, completed, failed, late;
    if (sscanf(line, "style=%ld scenes=%d sent=%d same=%d pending=%d refused=%d completed=%d failed=%d timeout=%d", &said, &scenes, &sent, &same,
               &pending, &refused, &completed, &failed, &late) != 9 || said != style) return 0;
    return refused || failed ? -1 : 1;
}

#ifdef __OBJC__
#define FL_LOOK_ASK "/frames/appearance"
#define FL_LOOK_TMP "/frames/.appearance-uitest.tmp"
#define FL_LOOK_STATUS "/frames/scene-appearance"
enum { FL_LOOK_WAIT_MS = 8000 };   /* the host looks again after 5 s at most, and gives the scenes 2 (host_scene.m followAppearance) */

static int fl_look_read(const char *path, char *line, size_t n, struct stat *st) {
    int fd = open(path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK);
    ssize_t l = fd < 0 || (st && fstat(fd, st)) ? -1 : read(fd, line, n - 1);
    if (fd >= 0) close(fd);
    line[l > 0 ? l : 0] = 0;
    return l > 0;
}
static NSError *fl_look_error(NSString *why) {
    fprintf(stderr, "frostline-uitest-appearance: %s\n", why.UTF8String);
    return [NSError errorWithDomain:@"org.frostline.uitest" code:2 userInfo:@{NSLocalizedDescriptionKey: why}];
}
static long fl_look_now(void) {
    char line[32]; long v = fl_look_read(FL_LOOK_ASK, line, sizeof line, NULL) ? fl_look_said(line) : 0;
    return v ? v : fl_look_said(getenv("FROSTLINE_UITEST_APPEARANCE"));
}
static NSError *fl_look_change(long style) {
    if (style != 1 && style != 2) return fl_look_error([NSString stringWithFormat:@"The phone has no appearance %ld: 1 is light, 2 is dark.", style]);
    if (fl_look_now() == style) return nil;
    char line[256]; struct stat was = {0}, is = {0};
    fl_look_read(FL_LOOK_STATUS, line, sizeof line, &was);
    int fd = open(FL_LOOK_TMP, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC | O_NOFOLLOW, 0644);
    int l = snprintf(line, sizeof line, "%ld\n", style), wrote = fd >= 0 && write(fd, line, (size_t)l) == l;
    if (fd >= 0) close(fd);
    if (!wrote || rename(FL_LOOK_TMP, FL_LOOK_ASK)) return fl_look_error([NSString stringWithFormat:@"The phone could not be asked to change its appearance: %s", strerror(errno)]);
    for (int ms = 0; ms < FL_LOOK_WAIT_MS; ms += 5) {
        if (fl_look_read(FL_LOOK_STATUS, line, sizeof line, &is) && (is.st_ino != was.st_ino || memcmp(&is.st_mtimespec, &was.st_mtimespec, sizeof is.st_mtimespec))) {
            int a = fl_look_answer(line, style);
            if (a < 0) return fl_look_error([NSString stringWithFormat:@"An app did not take the new appearance (%s)", line]);
            if (a) { fprintf(stderr, "frostline-uitest-appearance %s", line); return nil; }
        }
        usleep(5000);
    }
    return fl_look_error(@"The display did not answer when the appearance changed.");
}
static dispatch_queue_t fl_look_queue(void) {   /* one change after the other, as the daemon would */
    static dispatch_queue_t q; static dispatch_once_t once;
    dispatch_once(&once, ^{ q = dispatch_queue_create("org.frostline.uitest-appearance", DISPATCH_QUEUE_SERIAL); });
    return q;
}
static void fl_look_set(id self, SEL _cmd, long style, void (^done)(BOOL, NSError *)) {
    (void)self; (void)_cmd;
    dispatch_async(fl_look_queue(), ^{ NSError *e = fl_look_change(style); if (done) done(!e, e); });
}
static void fl_look_get(id self, SEL _cmd, void (^reply)(long, NSError *)) {
    (void)self; (void)_cmd;
    dispatch_async(fl_look_queue(), ^{ reply(fl_look_now(), nil); });
}
/* The two are XCUIAutomation's own additions to XCTestCore's class: they come with the test, some time after this library. */
static void fl_look_install(int tries) {
    Class c = objc_getClass("XCTRunnerDaemonSession");
    Method set = c ? class_getInstanceMethod(c, sel_registerName("updateAppearanceMode:completion:")) : NULL;
    Method get = c ? class_getInstanceMethod(c, sel_registerName("getAppearanceModeWithReply:")) : NULL;
    if (set && get) {
        if (strcmp(method_getTypeEncoding(set), "v32@0:8q16@?24") || strcmp(method_getTypeEncoding(get), "v24@0:8@?16")) {
            fprintf(stderr, "frostline-uitest-appearance off: the methods are %s and %s\n", method_getTypeEncoding(set), method_getTypeEncoding(get)); return; }
        method_setImplementation(set, (IMP)fl_look_set); method_setImplementation(get, (IMP)fl_look_get);
        fprintf(stderr, "frostline-uitest-appearance on tries=%d\n", tries); return;
    }
    if (tries >= 3000) { fprintf(stderr, "frostline-uitest-appearance off: this Xcode's UI tests have no word for it\n"); return; }   /* 30 s */
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 10 * NSEC_PER_MSEC), dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{ fl_look_install(tries + 1); });
}
__attribute__((constructor)) static void fl_look_init(void) {
    if (fl_look_said(getenv("FROSTLINE_UITEST_APPEARANCE"))) dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{ fl_look_install(0); });
}
#endif
#endif
