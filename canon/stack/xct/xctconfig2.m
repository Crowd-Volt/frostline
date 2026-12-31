// lab 3 verdict24 (0174): XCTest configuration for app-hosted bundles without testmanagerd or an IDE, plus the runner
// (lab 2 C101: and UI test runners, item 1's FROSTLINE_XCT_UI_TARGET_* below)
// relaunch inputs xcodebuild gives a restarted runner.
//  1. Hosted (XCTestBundlePath set, no XCTestConfigurationFilePath/XCTestSessionIdentifier): -[XCTestDriver
//     _prepareTestConfigurationAndIDESession] otherwise gets nil from XCTestConfigurationLoader and the host exits 78
//     (M: l3-267/269/270; exit backtrace l3-272). A genuine XCTestConfiguration (XCTestCore's class) is archived into
//     $TMPDIR: testBundleURL = XCTestBundlePath, productModuleName = FROSTLINE_XCT_MODULE, reportResultsToIDE = NO,
//     testsMustRunOnMainThread = YES; XCTestConfigurationFilePath names it.
//  2. Relaunch (both modes): FROSTLINE_XCT_SKIP_FILE (one "Class/method", "Module.Class/method" or, lab 3 v58, a whole "Class" per line) is added to
//     -[XCTestConfiguration testsToSkip], as xcodebuild skips the tests a restarted runner already ran;
//     FROSTLINE_XCT_TIMEOUT (seconds) turns on test timeouts with that default/maximum allowance
//     (xcodebuild -test-timeouts-enabled YES -default-test-execution-time-allowance N). The getters are overridden when
//     XCTestCore's class first appears, so the xctest agent's own configuration is covered too.
//  3. A failed UI test's screen (FROSTLINE_XCT_SCREENS, a folder of the run): at the first failure of each test, before its tearDown,
//     N.png is the picture and N.txt the list of the elements, and "frostline-xctconfig screen N of -[Class test]" says whose they are.
#import <Foundation/Foundation.h>
#import <objc/runtime.h>
#import <objc/message.h>
#include <mach-o/dyld.h>
#include <stdio.h>
#include <stdlib.h>
#include <unistd.h>

/* l3-285-r1: init methods sent through a cast objc_msgSend made ARC over-release the alloc result; declared here so ARC
 * applies init ownership. */
@interface NSObject (FrostlineXCTInit)
- (instancetype)initWithClassName:(NSString *)className methodName:(NSString *)methodName;
- (instancetype)initWithClassName:(NSString *)className;
- (instancetype)initWithArray:(NSArray *)array;
- (instancetype)initWithSwiftTestingStringRepresentation:(NSString *)representation;
@end

@interface NSObject (FrostlineXCTScreen)
+ (id)sharedTestObservationCenter;
- (void)addTestObserver:(id)observer;
- (NSString *)name;
+ (id)mainScreen;
- (id)screenshot;
- (NSData *)PNGRepresentation;
- (NSUInteger)state;
@end

/* lab 3 v69 (L3-0370): a Swift Testing id ("Module.Suite/function(label:)", or a whole "Module.Suite") also becomes an
 * XCTTestIdentifier made by XCTestCore's own Swift Testing constructor. XCTestCore hands Testing.framework only the
 * identifiers flagged as Swift Testing ones; the className/methodName form of the same string never reached it (MEASURED
 * build stream, canon4.32 DuckDuckGo: 24/24 Swift Testing tests ran with their exact ids in SkipTestIdentifiers, while
 * the XCTest ids of the same list were honoured). Both the module-qualified and the module-less spelling are added.
 * FROSTLINE_XCT_SWIFT_TESTING_IDS=0 = className/methodName only, as before. */
static int frostline_swift_ids_count;
static void frostline_add_swift_testing(NSMutableArray *ids, Class ident, NSString *rep) {
    static int on = -1;
    if (on < 0) { const char *e = getenv("FROSTLINE_XCT_SWIFT_TESTING_IDS"); on = !(e && e[0] == '0'); }
    SEL s = sel_registerName("initWithSwiftTestingStringRepresentation:");
    if (!on || ![rep length] || ![ident instancesRespondToSelector:s]) return;
    @try {
        id a = [[ident alloc] initWithSwiftTestingStringRepresentation:rep];
        if (a) { [ids addObject:a]; frostline_swift_ids_count++; }
    } @catch (id e) {
        fprintf(stderr, "frostline-xctconfig swift-testing id refused: %s\n", rep.UTF8String);
    }
}
static BOOL frostline_swift_testing_shaped(NSString *method) { return method == nil || [method rangeOfString:@"("].location != NSNotFound; }
static void frostline_add_swift_testing_forms(NSMutableArray *ids, Class ident, NSString *cls, NSString *method) {
    NSString *full = method ? [NSString stringWithFormat:@"%@/%@", cls, method] : cls;
    frostline_add_swift_testing(ids, ident, full);
    NSRange dot = [cls rangeOfString:@"." options:NSBackwardsSearch];
    if (dot.location != NSNotFound) {
        NSString *bare = [cls substringFromIndex:dot.location + 1];
        frostline_add_swift_testing(ids, ident, method ? [NSString stringWithFormat:@"%@/%@", bare, method] : bare);
    }
}
static id frostline_skip_set;           // XCTTestIdentifierSet of the relaunch skip list
static double frostline_timeout;        // 0 = unchanged
static IMP orig_skip, orig_tt, orig_def, orig_max;
static int installed;

static void frostline_build_skip(void);
static int frostline_skip_built;
static id frostline_testsToSkip(id self, SEL _cmd) {
    if (!frostline_skip_built) { frostline_skip_built = 1; @autoreleasepool { frostline_build_skip(); } }  /* lazy: classes realized by now (l3-282-r1) */
    id base = orig_skip ? ((id (*)(id, SEL))orig_skip)(self, _cmd) : nil;
    if (!frostline_skip_set) return base;
    if (!base) return frostline_skip_set;
    return ((id (*)(id, SEL, id))objc_msgSend)(base, sel_registerName("setByAddingTestIdentifiersFromSet:"), frostline_skip_set);
}
static BOOL frostline_tt(id self, SEL _cmd) { return frostline_timeout > 0 ? YES : ((BOOL (*)(id, SEL))orig_tt)(self, _cmd); }
static double frostline_def(id self, SEL _cmd) { return frostline_timeout > 0 ? frostline_timeout : ((double (*)(id, SEL))orig_def)(self, _cmd); }
static double frostline_max(id self, SEL _cmd) { return frostline_timeout > 0 ? frostline_timeout : ((double (*)(id, SEL))orig_max)(self, _cmd); }
static id frostline_def_obj(id self, SEL _cmd) { return frostline_timeout > 0 ? @(frostline_timeout) : ((id (*)(id, SEL))orig_def)(self, _cmd); }
static id frostline_max_obj(id self, SEL _cmd) { return frostline_timeout > 0 ? @(frostline_timeout) : ((id (*)(id, SEL))orig_max)(self, _cmd); }
static IMP frostline_pick(Method m, IMP scalar, IMP object) {   /* l3-280: the allowance getters return NSNumber */
    const char *t = method_getTypeEncoding(m);
    return (t && t[0] == 64) ? object : scalar;  /* 64 = type encoding of an object */
}

static NSArray *frostline_identifiers(NSString *text, BOOL aliases) {
    Class ident = objc_getClass("XCTTestIdentifier");
    if (!text || !ident) return nil;
    NSMutableArray *ids = [NSMutableArray array];
    for (NSString *line in [text componentsSeparatedByString:@"\n"]) {
        NSArray *p = [line componentsSeparatedByString:@"/"];
        if (p.count == 1 && [p[0] length]) {   /* lab 3 v58 (L3-0320): a whole class ("Class" or "Module.Class"): a relaunch after
                                                  the process died in the class's setUp, and the scheme's class-level skips */
            NSString *cls = [p[0] stringByTrimmingCharactersInSet:NSCharacterSet.whitespaceCharacterSet];
            id a = [[ident alloc] initWithClassName:cls];
            if (a) [ids addObject:a];
            frostline_add_swift_testing_forms(ids, ident, cls, nil);   /* L3-0370: a whole Swift Testing suite */
            NSRange dot = [cls rangeOfString:@"." options:NSBackwardsSearch];
            if (aliases && dot.location != NSNotFound) {
                id b = [[ident alloc] initWithClassName:[cls substringFromIndex:dot.location + 1]];
                if (b) [ids addObject:b];
            }
            continue;
        }
        if (p.count != 2 || ![p[0] length] || ![p[1] length]) continue;
        NSString *cls = p[0];
        id a = [[ident alloc] initWithClassName:cls methodName:p[1]];
        if (a) [ids addObject:a];
        if (frostline_swift_testing_shaped(p[1])) frostline_add_swift_testing_forms(ids, ident, cls, p[1]);   /* L3-0370 */
        NSRange dot = [cls rangeOfString:@"." options:NSBackwardsSearch];
        if (aliases && dot.location != NSNotFound) {   // also the module-less form
            id b = [[ident alloc] initWithClassName:[cls substringFromIndex:dot.location + 1] methodName:p[1]];
            if (b) [ids addObject:b];
        }
    }
    return ids.count ? ids : nil;
}

static void frostline_build_skip(void) {
    const char *f = getenv("FROSTLINE_XCT_SKIP_FILE");
    if (!f || !*f) return;
    NSString *text = [NSString stringWithContentsOfFile:@(f) encoding:NSUTF8StringEncoding error:nil];
    frostline_swift_ids_count = 0;
    frostline_skip_set = frostline_identifiers(text, YES);
    fprintf(stderr, "frostline-xctconfig skip identifiers=%lu swift-testing=%d\n", (unsigned long)[frostline_skip_set count], frostline_swift_ids_count);
}

static void frostline_apply_only(id cfg) {
    const char *f = getenv("FROSTLINE_XCT_ONLY_FILE");
    if (!f || !*f) return;
    NSString *text = [NSString stringWithContentsOfFile:@(f) encoding:NSUTF8StringEncoding error:nil];
    frostline_swift_ids_count = 0;
    NSArray *ids = frostline_identifiers(text, NO);
    Class set = objc_getClass("XCTTestIdentifierSet");
    SEL setter = sel_registerName("setTestsToRun:");
    if (!ids.count || !set || ![cfg respondsToSelector:setter]) {
        fprintf(stderr, "frostline-xctconfig only selection unavailable; refusing unfiltered run\n");
        _exit(78);
    }
    id selected = [[set alloc] initWithArray:ids];
    ((void (*)(id, SEL, id))objc_msgSend)(cfg, setter, selected);
    fprintf(stderr, "frostline-xctconfig only identifiers=%lu swift-testing=%d\n", (unsigned long)ids.count, frostline_swift_ids_count);
}

/* XCTest and XCUIAutomation are asked by the names of their classes: the helper links neither. */
@interface FrostlineScreens : NSObject
@end
@implementation FrostlineScreens {
    NSMutableSet<NSString *> *_seen;
    BOOL _busy;
}
- (void)testCase:(id)test didRecordIssue:(id)issue {
    (void)issue;
    NSString *name = [test name];
    @synchronized(self) {
        if (!_seen) _seen = [NSMutableSet set];
        if (_busy || !name || [_seen containsObject:name] || _seen.count >= 50) return;   /* _busy: what the look itself fails at is no failure of the test */
        [_seen addObject:name];
        _busy = YES;
    }
    NSUInteger number = _seen.count;
    /* XCUITest answers on the main thread alone. An async test fails on another one while the main thread runs its loop. */
    if (NSThread.isMainThread) [self keep:number of:name];
    else {
        dispatch_semaphore_t done = dispatch_semaphore_create(0);
        dispatch_async(dispatch_get_main_queue(), ^{ [self keep:number of:name]; dispatch_semaphore_signal(done); });
        dispatch_semaphore_wait(done, dispatch_time(DISPATCH_TIME_NOW, 20 * NSEC_PER_SEC));
    }
}
- (void)keep:(NSUInteger)number of:(NSString *)name {
    @autoreleasepool {
        @try {
            NSString *folder = @(getenv("FROSTLINE_XCT_SCREENS")), *file = [folder stringByAppendingPathComponent:[NSString stringWithFormat:@"%lu", (unsigned long)number]];
            [NSFileManager.defaultManager createDirectoryAtPath:folder withIntermediateDirectories:NO attributes:nil error:nil];
            fprintf(stderr, "\nfrostline-xctconfig screen %lu of %s\n", (unsigned long)number, name.UTF8String);
            [[[[objc_getClass("XCUIScreen") mainScreen] screenshot] PNGRepresentation] writeToFile:[file stringByAppendingPathExtension:@"png"] atomically:NO];
            id app = [objc_getClass("XCUIApplication") new];
            NSString *elements = [app state] == 1 /* XCUIApplicationStateNotRunning */ ? @"The app under test is not running.\n" : [app debugDescription];
            [elements writeToFile:[file stringByAppendingPathExtension:@"txt"] atomically:NO encoding:NSUTF8StringEncoding error:nil];
        } @catch (NSException *e) {
            fprintf(stderr, "frostline-xctconfig screen %lu failed: %s\n", (unsigned long)number, e.reason.UTF8String);
        }
    }
    @synchronized(self) { _busy = NO; }
}
@end

static void frostline_watch_failures(void) {
    static FrostlineScreens *screens;
    const char *folder = getenv("FROSTLINE_XCT_SCREENS");
    if (screens || !folder || !*folder || getenv("FLB_PICTURES")) return;   /* FLB_PICTURES: the build tools' own library does it */
    if (!NSThread.isMainThread) { dispatch_async(dispatch_get_main_queue(), ^{ frostline_watch_failures(); }); return; }   /* XCTest takes an observer on the main thread alone */
    Class center = objc_getClass("XCTestObservationCenter");
    Protocol *observation = objc_getProtocol("XCTestObservation");
    if (!center || !observation || !objc_getClass("XCUIScreen") || !objc_getClass("XCUIApplication")) {
        fprintf(stderr, "frostline-xctconfig screens: no XCUITest here\n");
        return;
    }
    class_addProtocol(FrostlineScreens.class, observation);   /* XCTest takes no other observer */
    screens = [FrostlineScreens new];
    [[center sharedTestObservationCenter] addTestObserver:screens];
    fprintf(stderr, "frostline-xctconfig screens on\n");
}

static IMP orig_set_active;
static void frostline_set_active(id self, SEL _cmd, id cfg) {
    /* l3-283: XCTest does not read testsToSkip through its getter; the configuration being installed is changed with its
     * own setters instead, before XCTest uses it (both the xctest agent's and the hosted one). */
    if (cfg) @autoreleasepool {
        frostline_apply_only(cfg);   /* C151: honor OnlyTestIdentifiers for hosted and logic configurations */
        if (!frostline_skip_built) { frostline_skip_built = 1; frostline_build_skip(); }
        if (frostline_skip_set) {
            id base = ((id (*)(id, SEL))objc_msgSend)(cfg, sel_registerName("testsToSkip"));
            NSMutableArray *all = [NSMutableArray arrayWithArray:frostline_skip_set];
            if (base && [base conformsToProtocol:@protocol(NSFastEnumeration)]) for (id x in (id<NSFastEnumeration>)base) [all addObject:x];
            id merged = [[objc_getClass("XCTTestIdentifierSet") alloc] initWithArray:all];
            ((void (*)(id, SEL, id))objc_msgSend)(cfg, sel_registerName("setTestsToSkip:"), merged);
        }
        if (frostline_timeout > 0) {
            ((void (*)(id, SEL, BOOL))objc_msgSend)(cfg, sel_registerName("setTestTimeoutsEnabled:"), YES);
            Method g = class_getInstanceMethod(object_getClass(cfg), sel_registerName("defaultTestExecutionTimeAllowance"));
            const char *t = g ? method_getTypeEncoding(g) : NULL;
            if (t && t[0] == 64) {
                ((void (*)(id, SEL, id))objc_msgSend)(cfg, sel_registerName("setDefaultTestExecutionTimeAllowance:"), @(frostline_timeout));
                ((void (*)(id, SEL, id))objc_msgSend)(cfg, sel_registerName("setMaximumTestExecutionTimeAllowance:"), @(frostline_timeout));
            } else {
                ((void (*)(id, SEL, double))objc_msgSend)(cfg, sel_registerName("setDefaultTestExecutionTimeAllowance:"), frostline_timeout);
                ((void (*)(id, SEL, double))objc_msgSend)(cfg, sel_registerName("setMaximumTestExecutionTimeAllowance:"), frostline_timeout);
            }
        }
        fprintf(stderr, "frostline-xctconfig active-configuration skip=%d timeout=%.0f\n", frostline_skip_set != nil, frostline_timeout);
    }
    ((void (*)(id, SEL, id))orig_set_active)(self, _cmd, cfg);
    if (cfg) frostline_watch_failures();
}

static void frostline_install(void) {
    if (installed) return;
    Class cfg = objc_getClass("XCTestConfiguration");
    if (!cfg) return;
    installed = 1;
    const char *t = getenv("FROSTLINE_XCT_TIMEOUT");
    frostline_timeout = t ? atof(t) : 0;
    const char *sf = getenv("FROSTLINE_XCT_SKIP_FILE");
    if ((sf && *sf) || getenv("FROSTLINE_XCT_ONLY_FILE") || frostline_timeout > 0) {
        Method m = class_getClassMethod(cfg, sel_registerName("setActiveTestConfiguration:"));
        if (m) orig_set_active = method_setImplementation(m, (IMP)frostline_set_active);
    }
    fprintf(stderr, "frostline-xctconfig hooked=%d skipfile=%s timeout=%.0f\n", orig_set_active != NULL, sf ? sf : "-", frostline_timeout);
}

static void frostline_image_added(const struct mach_header *mh, intptr_t slide) { (void)mh; (void)slide; @autoreleasepool { frostline_install(); } }

static void frostline_hosted_config(void) {
    const char *bundle = getenv("XCTestBundlePath");
    if (!bundle || getenv("XCTestConfigurationFilePath") || getenv("XCTestSessionIdentifier")) return;
    Class cls = objc_getClass("XCTestConfiguration");
    if (!cls) { fprintf(stderr, "frostline-xctconfig no XCTestConfiguration class\n"); return; }
    id cfg = [[cls alloc] init];
    @try {
        [cfg setValue:[NSURL fileURLWithPath:@(bundle) isDirectory:YES] forKey:@"testBundleURL"];
        [cfg setValue:[NSUUID UUID] forKey:@"sessionIdentifier"];
        [cfg setValue:@NO forKey:@"reportResultsToIDE"];
        [cfg setValue:@YES forKey:@"testsMustRunOnMainThread"];
        [cfg setValue:@NO forKey:@"treatMissingBaselinesAsFailures"];
        /* lab 2 C101: UI tests (an XCTRunner host, IsUITestBundle): the app under test as Xcode's test configuration names it
         * (UITargetAppPath of the .xctestrun and its bundle id), so XCUIApplication() has a target and launches it through
         * testmanagerd. FROSTLINE_XCT_UI_TARGET_PATH (Darwin path of the target .app) + FROSTLINE_XCT_UI_TARGET_BUNDLE_ID. */
        const char *uip = getenv("FROSTLINE_XCT_UI_TARGET_PATH"), *uib = getenv("FROSTLINE_XCT_UI_TARGET_BUNDLE_ID");
        BOOL ui = uip && *uip && uib && *uib;
        [cfg setValue:@(ui) forKey:@"initializeForUITesting"];
        if (ui) {
            [cfg setValue:@(uip) forKey:@"targetApplicationPath"];
            [cfg setValue:@(uib) forKey:@"targetApplicationBundleID"];
            [cfg setValue:@[] forKey:@"targetApplicationArguments"];
            [cfg setValue:@{} forKey:@"targetApplicationEnvironment"];
            fprintf(stderr, "frostline-xctconfig ui-target path=%s bundle=%s\n", uip, uib);
        }
        const char *module = getenv("FROSTLINE_XCT_MODULE");
        if (module && *module) [cfg setValue:@(module) forKey:@"productModuleName"];
    } @catch (NSException *e) {
        fprintf(stderr, "frostline-xctconfig set failed: %s\n", e.reason.UTF8String);
        return;
    }
    NSError *err = nil;
    NSData *data = [NSKeyedArchiver archivedDataWithRootObject:cfg requiringSecureCoding:NO error:&err];
    NSString *path = [NSTemporaryDirectory() stringByAppendingPathComponent:
                      [NSString stringWithFormat:@"frostline-%d.xctestconfiguration", getpid()]];
    if (!data || ![data writeToFile:path options:NSDataWritingAtomic error:&err]) {
        fprintf(stderr, "frostline-xctconfig archive failed: %s\n", err.localizedDescription.UTF8String);
        return;
    }
    setenv("XCTestConfigurationFilePath", path.fileSystemRepresentation, 1);
    fprintf(stderr, "frostline-xctconfig wrote %s bytes=%lu module=%s\n", path.fileSystemRepresentation, (unsigned long)data.length,
            getenv("FROSTLINE_XCT_MODULE") ?: "-");
}

__attribute__((constructor)) static void frostline_xct_config(void) {
    @autoreleasepool {
        frostline_install();
        frostline_hosted_config();
        if (!installed) _dyld_register_func_for_add_image(frostline_image_added);
    }
}
