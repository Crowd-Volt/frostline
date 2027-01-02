/* What a person would have felt, for `frostline device haptics`: the app's taps, buzzes and ticks, which no simulator plays and no picture shows.
 *
 * The app says it to UIKit's public generators (SwiftUI's sensoryFeedback ends there as well) or to AudioToolbox's vibration. Nothing is touched until
 * somebody asks: the first question puts one of ours before each of those methods, which notes the call and goes on to Apple's.
 *
 * Not seen: what UIKit's own controls would play (a switch, a wheel), and Core Haptics: its engine says "no haptics" in a simulator, as on a Mac, and an app
 * that asks plays nothing. */
#import <UIKit/UIKit.h>
#import <dlfcn.h>
#import <mach-o/dyld.h>
#import <mach-o/loader.h>
#import <objc/runtime.h>
#include <sys/mman.h>

enum { KEPT = 200 };
static NSMutableArray<NSMutableDictionary *> *felt;      // under its own lock; the newest KEPT
static long count;
static _Thread_local int inside;      // one public method may call another: the outer one counts

static void note(NSString *kind, NSString *style, double intensity) {
    NSMutableDictionary *one = [@{@"kind": kind, @"at": @(CACurrentMediaTime())} mutableCopy];
    if (style) one[@"style"] = style;
    if (intensity >= 0) one[@"intensity"] = @(round(MIN(intensity, 1) * 100) / 100);
    @synchronized (felt) {
        count++;
        [felt addObject:one];
        if (felt.count > KEPT) [felt removeObjectAtIndex:0];
    }
}

static NSString *styleOf(id generator) {      // which weight the app chose when it made the generator; UIKit has no public word for it
    Ivar v = class_getInstanceVariable(object_getClass(generator), "_style");
    if (!v || ivar_getTypeEncoding(v)[0] != 'q') return nil;
    long n = *(long *)((char *)(__bridge void *)generator + ivar_getOffset(v));
    return n >= 0 && n < 5 ? @[@"light", @"medium", @"heavy", @"soft", @"rigid"][n] : nil;
}
static NSString *outcome(long type) { return type >= 0 && type < 3 ? @[@"success", @"warning", @"error"][type] : nil; }

static void (*impact)(id, SEL), (*impactAt)(id, SEL, CGPoint), (*impactOf)(id, SEL, CGFloat), (*impactOfAt)(id, SEL, CGFloat, CGPoint);
static void (*notice)(id, SEL, long), (*noticeAt)(id, SEL, long, CGPoint), (*select_)(id, SEL), (*selectAt)(id, SEL, CGPoint), (*aligned)(id, SEL, CGPoint), (*path)(id, SEL, CGPoint);
#define PASS(words, call) do { if (!inside) words; inside++; @try { call; } @finally { inside--; } } while (0)
static void onImpact(id g, SEL s) { PASS(note(@"impact", styleOf(g), 1), impact(g, s)); }
static void onImpactAt(id g, SEL s, CGPoint p) { PASS(note(@"impact", styleOf(g), 1), impactAt(g, s, p)); }
static void onImpactOf(id g, SEL s, CGFloat i) { PASS(note(@"impact", styleOf(g), MAX(i, 0)), impactOf(g, s, i)); }
static void onImpactOfAt(id g, SEL s, CGFloat i, CGPoint p) { PASS(note(@"impact", styleOf(g), MAX(i, 0)), impactOfAt(g, s, i, p)); }
static void onNotice(id g, SEL s, long t) { PASS(note(@"notification", outcome(t), -1), notice(g, s, t)); }
static void onNoticeAt(id g, SEL s, long t, CGPoint p) { PASS(note(@"notification", outcome(t), -1), noticeAt(g, s, t, p)); }
static void onSelect(id g, SEL s) { PASS(note(@"selection", nil, -1), select_(g, s)); }
static void onSelectAt(id g, SEL s, CGPoint p) { PASS(note(@"selection", nil, -1), selectAt(g, s, p)); }
static void onAligned(id g, SEL s, CGPoint p) { PASS(note(@"alignment", nil, -1), aligned(g, s, p)); }
static void onPath(id g, SEL s, CGPoint p) { PASS(note(@"path-complete", nil, -1), path(g, s, p)); }

static void (*sound)(uint32_t), (*soundThen)(uint32_t, void (^)(void)), (*alert)(uint32_t), (*alertThen)(uint32_t, void (^)(void));
static void vibration(uint32_t sound) {      // the public vibration, and the three short ones that apps use by number
    if (sound == 4095) note(@"vibration", nil, -1);
    else if (sound >= 1519 && sound <= 1521) note(@"vibration", @[@"peek", @"pop", @"nope"][sound - 1519], -1);
}
static void onSound(uint32_t n) { PASS(vibration(n), sound(n)); }
static void onSoundThen(uint32_t n, void (^then)(void)) { PASS(vibration(n), soundThen(n, then)); }
static void onAlert(uint32_t n) { PASS(vibration(n), alert(n)); }
static void onAlertThen(uint32_t n, void (^then)(void)) { PASS(vibration(n), alertThen(n, then)); }

static void before(NSString *class, NSString *method, const char *types, IMP ours, IMP *theirs) {
    Class c = NSClassFromString(class);
    Method m = c ? class_getInstanceMethod(c, NSSelectorFromString(method)) : NULL;
    if (!m || strcmp(method_getTypeEncoding(m), types)) return;      // another iOS, another method: then it is not heard, and nothing breaks
    *theirs = method_getImplementation(m);
    method_setImplementation(m, ours);
}

// The app's own code calls OURS where it called THEIRS, a function of Apple's: in the import tables of its program and its frameworks.
static void import(void *theirs, void *ours) {
    const char *home = NSBundle.mainBundle.bundlePath.UTF8String;
    size_t page = (size_t)getpagesize();
    for (uint32_t n = 0; n < _dyld_image_count(); n++) {
        const struct mach_header_64 *mh = (const void *)_dyld_get_image_header(n);
        const char *path = _dyld_get_image_name(n);
        if (!mh || mh->magic != MH_MAGIC_64 || !home || !path || strncmp(path, home, strlen(home))) continue;
        const struct load_command *lc = (const void *)(mh + 1);
        for (uint32_t i = 0; i < mh->ncmds; i++, lc = (const void *)((const char *)lc + lc->cmdsize)) {
            const struct segment_command_64 *seg = (const void *)lc;
            if (lc->cmd != LC_SEGMENT_64) continue;
            const struct section_64 *sec = (const void *)(seg + 1);
            for (uint32_t k = 0; k < seg->nsects; k++) {
                uint32_t type = sec[k].flags & SECTION_TYPE;
                if (type != S_NON_LAZY_SYMBOL_POINTERS && type != S_LAZY_SYMBOL_POINTERS) continue;
                void **slot = (void **)(sec[k].addr + _dyld_get_image_vmaddr_slide(n));
                for (uint64_t at = 0; at < sec[k].size / sizeof *slot; at++) {
                    if (slot[at] != theirs) continue;
                    void *from = (void *)((uintptr_t)&slot[at] & ~(page - 1));
                    if (mprotect(from, page, PROT_READ | PROT_WRITE)) continue;
                    __atomic_store_n(&slot[at], ours, __ATOMIC_RELEASE);
                    if (!strcmp(seg->segname, "__DATA_CONST")) mprotect(from, page, PROT_READ);
                }
            }
        }
    }
}

static void begin(void) {      // on the main thread
    felt = [NSMutableArray new];
#define BEFORE(class, method, types, ours, theirs) before(@class, @method, types, (IMP)ours, (IMP *)&theirs)
    BEFORE("UIImpactFeedbackGenerator", "impactOccurred", "v16@0:8", onImpact, impact);
    BEFORE("UIImpactFeedbackGenerator", "impactOccurredAtLocation:", "v32@0:8{CGPoint=dd}16", onImpactAt, impactAt);
    BEFORE("UIImpactFeedbackGenerator", "impactOccurredWithIntensity:", "v24@0:8d16", onImpactOf, impactOf);
    BEFORE("UIImpactFeedbackGenerator", "impactOccurredWithIntensity:atLocation:", "v40@0:8d16{CGPoint=dd}24", onImpactOfAt, impactOfAt);
    BEFORE("UINotificationFeedbackGenerator", "notificationOccurred:", "v24@0:8q16", onNotice, notice);
    BEFORE("UINotificationFeedbackGenerator", "notificationOccurred:atLocation:", "v40@0:8q16{CGPoint=dd}24", onNoticeAt, noticeAt);
    BEFORE("UISelectionFeedbackGenerator", "selectionChanged", "v16@0:8", onSelect, select_);
    BEFORE("UISelectionFeedbackGenerator", "selectionChangedAtLocation:", "v32@0:8{CGPoint=dd}16", onSelectAt, selectAt);
    BEFORE("UICanvasFeedbackGenerator", "alignmentOccurredAtLocation:", "v32@0:8{CGPoint=dd}16", onAligned, aligned);
    BEFORE("UICanvasFeedbackGenerator", "pathCompletedAtLocation:", "v32@0:8{CGPoint=dd}16", onPath, path);
    sound = dlsym(RTLD_DEFAULT, "AudioServicesPlaySystemSound");      // nobody calls it in an app without AudioToolbox
    soundThen = dlsym(RTLD_DEFAULT, "AudioServicesPlaySystemSoundWithCompletion");
    alert = dlsym(RTLD_DEFAULT, "AudioServicesPlayAlertSound");
    alertThen = dlsym(RTLD_DEFAULT, "AudioServicesPlayAlertSoundWithCompletion");
    void *theirs[] = {sound, soundThen, alert, alertThen}, *ours[] = {onSound, onSoundThen, onAlert, onAlertThen};
    for (int i = 0; i < 4; i++) if (theirs[i]) import(theirs[i], ours[i]);
}

/* The host's command, off the main thread: haptics-list, what was felt since the first such question, the oldest first. */
void fl_haptics_command(NSString *verb, NSString *argument, NSMutableDictionary *result) {
    static BOOL on;
    __block BOOL began = NO;
    dispatch_semaphore_t over = dispatch_semaphore_create(0);
    dispatch_async(dispatch_get_main_queue(), ^{
        if (!on) { began = on = YES; begin(); }
        dispatch_semaphore_signal(over);
    });
    if (dispatch_semaphore_wait(over, dispatch_time(DISPATCH_TIME_NOW, 5 * NSEC_PER_SEC))) { result[@"status"] = @"timeout"; return; }
    NSMutableArray *out = [NSMutableArray new];
    double now = CACurrentMediaTime();
    @synchronized (felt) {
        for (NSDictionary *one in felt) {
            NSMutableDictionary *said = [one mutableCopy];
            said[@"at"] = nil;
            said[@"ago_ms"] = @(round((now - [one[@"at"] doubleValue]) * 1000));
            [out addObject:said];
        }
        result[@"count"] = @(count);
    }
    result[@"began"] = @(began);
    result[@"felt"] = out;
    result[@"status"] = @"ok";
}
