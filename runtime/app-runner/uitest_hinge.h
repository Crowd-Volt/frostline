/* A UI test folds a phone with two screens in Xcode's own words: `XCUIDevice.shared.hinge?.angle = 2.26` (XCUIAutomation of Xcode 27.3, radians).
 *
 * XCUIAutomation asks the test daemon for it: -[XCTRunnerDaemonSession setHingeAngle:completion:] and getHingeAngleWithReply:, behind
 * supportsHingeAngle, which looks for "get / set hinge angle capability" among what the daemon says it can (READ, 27C47). The daemon of
 * iOS 27.2 for the iPhone Duo has neither (READ), so the three
 * methods are answered here, in the test's own process, by the line that `frostline device posture` writes too (/frames/posture,
 * screen_geometry.h fl_posture; the display host's answer in /frames/posture-status).
 *
 * The word itself is nil on a phone that has one display: -[XCUIDevice initLocalDeviceWithPlatform:] makes the hinge only when Core Animation
 * lists more than one integrated display (READ: +[XCTDisplayInterface hasMultipleIntegratedDisplays]). Apple's folding phone has two all the
 * time, ours shows the one that is lit. So the device gets its hinge here, when a test asks for it; how many screens there are stays true.
 *
 * The runner says FROSTLINE_POSTURES in a UI test on a phone with two screens: device_profile.py posture_line without its number for
 * closed, half and open, '|' between them. Unset, as in every app and on every other phone, nothing here runs. */
#ifndef FROSTLINE_UITEST_HINGE_H
#define FROSTLINE_UITEST_HINGE_H
#include <math.h>
#include <stdio.h>
#include <string.h>

/* MEASURED on Apple's simulator, in degrees: below the first the phone says 0; up to the second it is closed, on the outer screen, and says
 * its angle; from the third on it says 180 and is open flat. (Where it closes and opens there depends on how fast it is moved too: opened at
 * once it leaves the outer screen near 21, closed in small steps it takes it near 15. A test names an angle, so one place is right for both.) */
#define FL_HINGE_ZERO_BELOW 4.5
#define FL_HINGE_CLOSED_TO 18
#define FL_HINGE_OPEN_FROM 175

/* The line that asks for RADIANS, into OUT: the profile's closed, half open or open; one that is ajar or half open has this angle.
 * Its length, or 0 for an angle no hinge has or postures that are not three. */
static inline int fl_hinge_line(char *out, size_t n, const char *postures, double radians, unsigned long long seq) {
    double degrees = radians * 180 / M_PI;
    if (!postures || !(degrees >= -0.01 && degrees <= 180.01)) return 0;
    const char *row[3]; size_t len[3]; int k = 0;
    for (const char *c = postures;; c++) {
        size_t l = strcspn(c, "|\r\n");
        if (k == 3) return 0;
        row[k] = c; len[k++] = l; c += l;
        if (*c != '|') break;
    }
    static const char *const head[3] = {"posture=closed ", "posture=half ", "posture=open "};
    for (int i = 0; i < 3; i++) if (k != 3 || strncmp(row[i], head[i], strlen(head[i]))) return 0;
    k = degrees <= FL_HINGE_CLOSED_TO ? 0 : degrees >= FL_HINGE_OPEN_FROM ? 2 : 1;
    int l;
    if (k == 1 || (k == 0 && degrees >= FL_HINGE_ZERO_BELOW)) {   /* hinge=<status>,<radians>: the radians of the test */
        const char *hinge = strstr(row[k], " hinge="), *comma = hinge && hinge < row[k] + len[k] ? strchr(hinge, ',') : NULL;
        const char *rest = comma && comma < row[k] + len[k] ? strchr(comma, ' ') : NULL;
        if (!rest || rest >= row[k] + len[k]) return 0;
        l = snprintf(out, n, "seq=%llu %.*s%.6g%.*s\n", seq, (int)(comma + 1 - row[k]), row[k], radians, (int)(row[k] + len[k] - rest), rest);
    } else l = snprintf(out, n, "seq=%llu %.*s\n", seq, (int)len[k], row[k]);
    return l > 0 && (size_t)l < n ? l : 0;
}
/* The radians a posture line says, -1 for no such line. */
static inline double fl_hinge_said(const char *line) {
    const char *hinge = strstr(line, " hinge="); int status; double angle;
    return hinge && sscanf(hinge, " hinge=%d,%lf", &status, &angle) == 2 ? angle : -1;
}
/* The display host's answer to SEQ: 1 the phone is folded, 0 not yet an answer, -1 an app did not take it. No new picture (shown=0) is no
 * failure: a posture of the same screen draws nothing new, an app behind the home screen moves without a picture, and a phone whose app is
 * not up yet has no scene to move. */
static inline int fl_hinge_answer(const char *line, unsigned long long seq) {
    unsigned long long said; int scenes, sent, applied, failed, shown; long ms;
    if (sscanf(line, "seq=%llu scenes=%d sent=%d applied=%d failed=%d shown=%d ms=%ld", &said, &scenes, &sent, &applied, &failed, &shown, &ms) != 7 ||
        said != seq) return 0;
    return failed || applied < sent || strstr(line, " error=") ? -1 : 1;
}
/* XCTest's picture of the whole display is the lit screen's: DisplayHost has one framebuffer for both, FW x FH points, black beyond the lit
 * LW x LH; Apple's folding phone gives the picture of the screen that is lit. *W x *H is what is asked for, in points or in pixels of a whole
 * scale (UIKit rounds 951 points to 950.67). 1: it was the whole framebuffer and is now the lit screen in the same measure; 0: a test's
 * picture of one element, left as it is. */
static inline int fl_lit_picture(double *w, double *h, int fw, int fh, int lw, int lh) {
    double scale = fw > 0 ? floor(*w / fw + 0.5) : 0;
    if (scale < 1 || lw <= 0 || lh <= 0 || !(fabs(*w - scale * fw) <= scale && fabs(*h - scale * fh) <= scale)) return 0;
    if (lw != fw) *w = scale * lw;   /* a side that is lit whole keeps UIKit's own rounding */
    if (lh != fh) *h = scale * lh;
    return 1;
}

#ifdef __OBJC__
#define FL_HINGE_ASK "/frames/posture"
#define FL_HINGE_TMP "/frames/.posture-uitest.tmp"
#define FL_HINGE_STATUS "/frames/posture-status"
enum { FL_HINGE_WAIT_MS = 12000 };   /* the display host answers within 8 s and the picture's 2 (host_scene.m CV_POSTURE_S) */

static int fl_hinge_read(const char *path, char *line, size_t n) {
    int fd = open(path, O_RDONLY | O_CLOEXEC | O_NOFOLLOW | O_NONBLOCK);
    ssize_t l = fd < 0 ? -1 : read(fd, line, n - 1);
    if (fd >= 0) close(fd);
    line[l > 0 ? l : 0] = 0;
    return l > 0;
}
static NSError *fl_hinge_error(NSString *why) {
    fprintf(stderr, "frostline-uitest-hinge: %s\n", why.UTF8String);
    return [NSError errorWithDomain:@"org.frostline.uitest" code:1 userInfo:@{NSLocalizedDescriptionKey: why}];
}
static NSError *fl_hinge_fold(double radians) {
    char line[512], said[256];
    unsigned long long seq = clock_gettime_nsec_np(CLOCK_REALTIME);
    int l = fl_hinge_line(line, sizeof line, getenv("FROSTLINE_POSTURES"), radians, seq);
    if (!l) return fl_hinge_error([NSString stringWithFormat:@"The hinge has no angle of %g radians: 0 is closed, pi is open.", radians]);
    int fd = open(FL_HINGE_TMP, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC | O_NOFOLLOW, 0644);
    int wrote = fd >= 0 && write(fd, line, (size_t)l) == l;
    if (fd >= 0) close(fd);
    if (!wrote || rename(FL_HINGE_TMP, FL_HINGE_ASK)) return fl_hinge_error([NSString stringWithFormat:@"The phone could not be asked to fold: %s", strerror(errno)]);
    for (int ms = 0; ms < FL_HINGE_WAIT_MS; ms += 5) {
        int a = fl_hinge_read(FL_HINGE_STATUS, said, sizeof said) ? fl_hinge_answer(said, seq) : 0;
        if (a < 0) return fl_hinge_error([NSString stringWithFormat:@"The app did not take the other screen (%s)", said]);
        if (a) { fprintf(stderr, "frostline-uitest-hinge angle=%.4f %s", radians, said); return nil; }
        usleep(5000);
    }
    return fl_hinge_error(@"The display did not answer when the phone was folded.");
}
static BOOL fl_hinge_supported(id self, SEL _cmd) { (void)self; (void)_cmd; return YES; }
static dispatch_queue_t fl_hinge_queue(void) {   /* one fold after the other, as the daemon would */
    static dispatch_queue_t q; static dispatch_once_t once;
    dispatch_once(&once, ^{ q = dispatch_queue_create("org.frostline.uitest-hinge", DISPATCH_QUEUE_SERIAL); });
    return q;
}
static void fl_hinge_set(id self, SEL _cmd, double radians, void (^done)(BOOL, NSError *)) {
    (void)self; (void)_cmd;
    dispatch_async(fl_hinge_queue(), ^{ NSError *e = fl_hinge_fold(radians); if (done) done(!e, e); });
}
static void fl_hinge_get(id self, SEL _cmd, void (^reply)(double, NSError *)) {
    (void)self; (void)_cmd;
    dispatch_async(fl_hinge_queue(), ^{
        char line[512]; double a = fl_hinge_read(FL_HINGE_ASK, line, sizeof line) ? fl_hinge_said(line) : -1;
        reply(a < 0 ? 0 : a, a < 0 ? fl_hinge_error(@"The phone does not say how it is folded.") : nil);
    });
}
@interface NSObject (FLHinge)   /* XCUIHinge's and XCUIDevice's own */
- (instancetype)initWithDevice:(id)device;
- (void)setHinge:(id)hinge;
@end
static id (*fl_hinge_was)(id, SEL);
static id fl_hinge_of(id self, SEL _cmd) {
    @synchronized (self) {
        id hinge = fl_hinge_was(self, _cmd);
        if (!hinge && (hinge = [[objc_getClass("XCUIHinge") alloc] initWithDevice:self])) [self setHinge:hinge];
        return hinge;
    }
}
static BOOL fl_hinge_there(id self, SEL _cmd) { (void)_cmd; return fl_hinge_of(self, sel_registerName("hinge")) != nil; }
/* XCTRunnerDaemonSession is XCTestCore's, the rest XCUIAutomation's: both come with the test, some time after this library. */
static void fl_hinge_install(int tries) {
    enum { N = 5 };
    struct { const char *class, *name, *types; IMP mine; } row[N] = {
        {"XCTRunnerDaemonSession", "supportsHingeAngle", "B16@0:8", (IMP)fl_hinge_supported},
        {"XCTRunnerDaemonSession", "setHingeAngle:completion:", "v32@0:8d16@?24", (IMP)fl_hinge_set},
        {"XCTRunnerDaemonSession", "getHingeAngleWithReply:", "v24@0:8@?16", (IMP)fl_hinge_get},
        {"XCUIDevice", "hinge", "@16@0:8", (IMP)fl_hinge_of}, {"XCUIDevice", "supportsHinge", "B16@0:8", (IMP)fl_hinge_there}};
    Method m[N] = {0}; int found = 0;
    for (int i = 0; i < N; i++) { Class c = objc_getClass(row[i].class); if ((m[i] = c ? class_getInstanceMethod(c, sel_registerName(row[i].name)) : NULL)) found++; }
    if (found == N && class_getInstanceMethod(objc_getClass("XCUIDevice"), @selector(setHinge:)) &&
        class_getInstanceMethod(objc_getClass("XCUIHinge"), @selector(initWithDevice:))) {
        for (int i = 0; i < N; i++) if (strcmp(method_getTypeEncoding(m[i]), row[i].types)) {
            fprintf(stderr, "frostline-uitest-hinge off: -%s is %s\n", row[i].name, method_getTypeEncoding(m[i])); return; }
        fl_hinge_was = (id (*)(id, SEL))method_getImplementation(m[3]);
        for (int i = 0; i < N; i++) method_setImplementation(m[i], row[i].mine);
        fprintf(stderr, "frostline-uitest-hinge on tries=%d\n", tries); return;
    }
    if (tries >= 3000) { fprintf(stderr, "frostline-uitest-hinge off: this Xcode's UI tests have no word for the hinge\n"); return; }   /* 30 s */
    dispatch_after(dispatch_time(DISPATCH_TIME_NOW, 10 * NSEC_PER_MSEC), dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{ fl_hinge_install(tries + 1); });
}
__attribute__((constructor)) static void fl_hinge_init(void) {
    const char *p = getenv("FROSTLINE_POSTURES");
    if (p && *p) dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{ fl_hinge_install(0); });
}
#endif
#endif
