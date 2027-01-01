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
//  4. Swift Testing by full name (off with FROSTLINE_XCT_SWIFT_NAMES=0): XCTest tells an IDE of each test, and here is none. So its Swift Testing
//     extension gets a reporting session of ours, and what it is told is one line of JSON each on stderr: "frostline-swift {...}".
//     FROSTLINE_XCT_SWIFT_PART=K/N runs the K-th (from 0) of N shares of the bundle's Swift tests; FROSTLINE_XCT_SWIFT_SERIAL=1 one after the other.
#import <Foundation/Foundation.h>
#import <objc/runtime.h>
#import <objc/message.h>
#include <mach-o/dyld.h>
#include <stdatomic.h>
#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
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
        if (p.count > 2) {   /* a suite in a suite: only Swift Testing has these */
            NSRange dot = [p[0] rangeOfString:@"."];
            frostline_add_swift_testing(ids, ident, line);
            if (dot.location != NSNotFound) frostline_add_swift_testing(ids, ident, [line substringFromIndex:dot.location + 1]);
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

/* Swift Testing by full name. The declarations are those of XCTestCore's reporters, which are asked by name as everything here. */
@interface NSObject (FrostlineXCTReport)
- (NSString *)compactDescription;
- (NSString *)detailedDescription;
- (id)sourceCodeContext;
- (id)location;
- (NSURL *)fileURL;
- (NSInteger)lineNumber;
- (BOOL)isFailure;
- (id)issue;
- (NSString *)failureReason;
- (NSString *)productModuleName;
- (void)setProductModuleName:(NSString *)name;
- (id)initWithIncludeAllTestIdentifiers:(BOOL)all includeParallelizableTestIdentifierGroups:(BOOL)groups;
- (id)allTestIdentifiers;
- (BOOL)isContainer;
- (NSString *)identifierString;
- (BOOL)containsTestIdentifier:(id)identifier includingParents:(BOOL)parents;
- (void)enumerateTestsWithOptions:(id)options completion:(void (^)(id result, NSError *error))completion;
@end

/* One line, one write: the tests of a bundle run side by side. */
static void frostline_swift_say(NSDictionary *record) {
    NSMutableData *line = [NSMutableData dataWithBytes:"frostline-swift " length:16];
    NSData *json = [NSJSONSerialization isValidJSONObject:record] ? [NSJSONSerialization dataWithJSONObject:record options:0 error:nil] : nil;
    if (!json && record[@"text"]) {   /* half a character: the event counts more than its words */
        NSMutableDictionary *bare = [record mutableCopy];
        bare[@"text"] = @"(its text cannot be written as JSON)";
        json = [NSJSONSerialization dataWithJSONObject:bare options:0 error:nil];
    }
    [line appendData:json ?: [@"{\"e\":\"lost\"}" dataUsingEncoding:NSUTF8StringEncoding]];
    [line appendBytes:"\n" length:1];
    for (const char *at = line.bytes, *end = at + line.length; at < end;) {
        ssize_t n = write(STDERR_FILENO, at, end - at);
        if (n > 0) at += n;
        else if (errno != EINTR) return;
    }
}
static NSString *frostline_swift_text(NSString *text) { return text.length > 2000 ? [[text substringToIndex:2000] stringByAppendingString:@"..."] : text ?: @""; }

/* A session, a suite or a test, as XCTest's Swift library sees it: what a suite is asked a session is asked too. */
@interface FrostlineSwiftReporter : NSObject
@end
@implementation FrostlineSwiftReporter {
    NSArray<NSString *> *_path;   /* the suites, outermost first */
    Class _real;                  /* the class of XCTestCore that this one stands for */
    NSUInteger _number;           /* of a test: its lines have it. 0 = no test */
    NSDate *_began;
}
+ (instancetype)path:(NSArray *)path as:(const char *)real number:(NSUInteger)number began:(NSDate *)began {
    FrostlineSwiftReporter *r = [self new];
    r->_path = path; r->_real = objc_getClass(real); r->_number = number; r->_began = began;
    return r;
}
- (id)reportSuiteStartedWithName:(NSString *)name atDate:(NSDate *)date traits:(id)traits {
    (void)traits;
    return [FrostlineSwiftReporter path:[_path arrayByAddingObject:name ?: @"?"] as:"XCTReportingSessionSuiteReporter" number:0 began:date];
}
- (id)reportTestStartedWithName:(NSString *)name isParameterized:(BOOL)many argumentIDs:(NSArray *)arguments testCaseSnapshotData:(NSData *)data
                         atDate:(NSDate *)date iteration:(NSInteger)iteration traits:(id)traits {
    (void)data; (void)iteration; (void)traits;
    static _Atomic NSUInteger last;
    NSUInteger number = atomic_fetch_add(&last, 1) + 1;
    frostline_swift_say(@{@"e": @"test", @"n": @(number), @"in": _path, @"name": name ?: @"?", @"case": @(many && arguments != nil)});
    return [FrostlineSwiftReporter path:_path as:"XCTReportingSessionTestReporter" number:number began:date];
}
- (id)issueReporter { return self; }
- (void)issue:(id)issue as:(NSString *)event because:(NSString *)reason {
    id at = [[issue sourceCodeContext] location];
    NSString *file = [at fileURL].path, *text = [issue compactDescription], *more = [issue detailedDescription];
    if (more.length && ![more isEqualToString:text ?: @""]) text = [text length] ? [NSString stringWithFormat:@"%@: %@", text, more] : more;
    NSMutableDictionary *record = [@{@"e": event, @"n": @(_number), @"text": frostline_swift_text(text)} mutableCopy];
    if (file) { record[@"file"] = file; record[@"line"] = @([at lineNumber]); }
    if (reason) record[@"why"] = frostline_swift_text(reason);
    frostline_swift_say(record);
}
- (void)reportIssue:(id)issue atDate:(NSDate *)date {
    (void)date;
    BOOL counts = ![issue respondsToSelector:@selector(isFailure)] || [issue isFailure];   /* a warning does not */
    [self issue:issue as:counts ? @"issue" : @"warning" because:nil];
}
- (void)reportExpectedFailure:(id)failure { [self issue:[failure issue] as:@"known" because:[failure failureReason]]; }
- (void)reportSkipWithDescription:(NSString *)why sourceCodeContext:(id)context {
    (void)context;
    frostline_swift_say(@{@"e": @"skip", @"n": @(_number), @"in": _path, @"text": frostline_swift_text(why)});
}
- (void)finishAtDate:(NSDate *)date {
    if (_number) frostline_swift_say(@{@"e": @"end", @"n": @(_number), @"s": @(MAX(0, _began ? [date timeIntervalSinceDate:_began] : 0))});
}
/* What else it is asked (activities, attachments) has no answer and does no harm. */
- (NSMethodSignature *)methodSignatureForSelector:(SEL)selector {
    return [super methodSignatureForSelector:selector] ?: [_real instanceMethodSignatureForSelector:selector];
}
- (void)forwardInvocation:(NSInvocation *)call {
    NSUInteger size = call.methodSignature.methodReturnLength;
    if (!size) return;
    NSMutableData *nothing = [NSMutableData dataWithLength:size];
    [call setReturnValue:nothing.mutableBytes];
}
@end

static IMP orig_swift_provider, orig_swift_execute;
typedef void (^FrostlineRan)(BOOL ok, NSError *error);

static void frostline_swift_execute(id self, SEL _cmd, id run, id skip, FrostlineRan done) {
    void (*go)(id, SEL, id, id, FrostlineRan) = (void *)orig_swift_execute;
    frostline_swift_say(@{@"e": @"run"});
    FrostlineRan told = ^(BOOL ok, NSError *error) {
        frostline_swift_say(@{@"e": @"ran", @"ok": @(ok && !error), @"text": frostline_swift_text(error.localizedDescription)});
        done(ok, error);
    };
    const char *part = getenv("FROSTLINE_XCT_SWIFT_PART");
    unsigned mine = 0, parts = 0;
    if (!part || !*part) { go(self, _cmd, run, skip, told); return; }
    Class options = objc_getClass("XCTTestEnumerationOptions"), set = objc_getClass("XCTTestIdentifierSet");
    /* RUN names the XCTest classes of this part, and says nothing of Swift tests */
    void (^refuse)(NSString *) = ^(NSString *why) {   /* a share that cannot be told would run tests twice or not at all */
        frostline_swift_say(@{@"e": @"ran", @"ok": @NO, @"text": why});
        done(NO, [NSError errorWithDomain:@"frostline" code:78 userInfo:@{NSLocalizedDescriptionKey: why}]);
    };
    if (sscanf(part, "%u/%u", &mine, &parts) != 2 || mine >= parts || !options || !set || ![self respondsToSelector:@selector(enumerateTestsWithOptions:completion:)]) {
        refuse(@"this XCTest cannot share out its Swift tests");
        return;
    }
    [self enumerateTestsWithOptions:[[options alloc] initWithIncludeAllTestIdentifiers:YES includeParallelizableTestIdentifierGroups:NO] completion:^(id result, NSError *error) {
        id<NSFastEnumeration> every = [result allTestIdentifiers];
        if (error || !every) { refuse([NSString stringWithFormat:@"the Swift tests could not be listed: %@", error.localizedDescription ?: @"no list"]); return; }
        NSMutableDictionary<NSString *, id> *tests = [NSMutableDictionary dictionary];
        for (id one in every)
            if (![one isContainer] && [one identifierString]) tests[[one identifierString]] = one;
        NSArray *names = [tests.allKeys sortedArrayUsingSelector:@selector(compare:)];   /* the same order on every device */
        NSMutableArray *chosen = [NSMutableArray array];
        for (NSUInteger i = mine; i < names.count; i += parts)
            if (![skip containsTestIdentifier:tests[names[i]] includingParents:YES]) [chosen addObject:tests[names[i]]];
        frostline_swift_say(@{@"e": @"part", @"of": @(names.count), @"mine": @(chosen.count)});
        if (!chosen.count) { told(YES, nil); return; }   /* an empty choice would be every test */
        go(self, _cmd, [[set alloc] initWithArray:chosen], skip, told);
    }];
}

static void frostline_swift_provider(id self, SEL _cmd, id cfg, id session, void (^done)(id extension, NSError *error)) {
    NSString *module = [cfg respondsToSelector:@selector(productModuleName)] ? [cfg productModuleName] : nil;
    const char *told = getenv("FROSTLINE_XCT_MODULE");
    if (!module.length && told && *told) {   /* the configuration of a run without an app names none, and XCTest then finds none of the tests that it listed itself */
        module = @(told);
        if ([cfg respondsToSelector:@selector(setProductModuleName:)]) [cfg setProductModuleName:module];
    }
    if (!session) {
        session = [FrostlineSwiftReporter path:@[] as:"XCTReportingSession" number:0 began:nil];
        frostline_swift_say(@{@"e": @"names", @"module": module ?: @""});
    }
    SEL together = sel_registerName("setInProcessParallelizationEnabled:");
    const char *serial = getenv("FROSTLINE_XCT_SWIFT_SERIAL");
    if (serial && *serial == '1' && [cfg respondsToSelector:together]) ((void (*)(id, SEL, BOOL))objc_msgSend)(cfg, together, NO);
    ((void (*)(id, SEL, id, id, id))orig_swift_provider)(self, _cmd, cfg, session, done);
}

/* HAS, a method's type as a Swift class writes it, v40@0:8@"XCTReportingSession"16@?<v@?@"NSError">24, without the names and the blocks' own types */
static BOOL frostline_same_types(const char *has, const char *plain) {
    for (int inner = 0; *has; has++) {
        if (*has == '"') { has = strchr(has + 1, '"'); if (!has) return NO; continue; }
        if (*has == '<') { inner++; continue; }
        if (*has == '>') { inner--; continue; }
        if (inner) continue;
        if (*has != *plain++) return NO;
    }
    return *plain == 0;
}
static IMP frostline_swap(Class cls, const char *name, const char *types, IMP ours) {   /* of another type it is another XCTest: left alone */
    Method m = cls ? class_getInstanceMethod(cls, sel_registerName(name)) : NULL;
    const char *has = m ? method_getTypeEncoding(m) : NULL;
    if (!has || !frostline_same_types(has, types)) return NULL;
    IMP was = method_getImplementation(m);
    class_replaceMethod(cls, sel_registerName(name), ours, has);   /* in this class: the method may be its parent's */
    return was;
}

static void frostline_swift_names(void) {
    static int looked;
    const char *off = getenv("FROSTLINE_XCT_SWIFT_NAMES");
    Class provider = objc_getClass("SwiftTestingExecutionExtensionProvider"), extension = objc_getClass("_TtC6XCTest30SwiftTestingExecutionExtension");
    if (looked || !provider || !extension) return;   /* no Swift library of XCTest: the bundle has no Swift tests */
    looked = 1;
    Class test = objc_getClass("XCTReportingSessionTestReporter"), suite = objc_getClass("XCTReportingSessionSuiteReporter");
    SEL starts = @selector(reportTestStartedWithName:isParameterized:argumentIDs:testCaseSnapshotData:atDate:iteration:traits:);
    if (!(off && *off == '0') && [suite instancesRespondToSelector:starts] && [suite instancesRespondToSelector:@selector(reportSuiteStartedWithName:atDate:traits:)] &&
        [test instancesRespondToSelector:@selector(finishAtDate:)] && [test instancesRespondToSelector:@selector(reportIssue:atDate:)])
        orig_swift_execute = frostline_swap(extension, "executeTestsWithIdentifiers:skippingTestsWithIdentifiers:completion:", "v40@0:8@16@24@?32", (IMP)frostline_swift_execute);
    if (orig_swift_execute)
        orig_swift_provider = frostline_swap(provider, "executionExtensionWithTestConfiguration:reportingSession:completion:", "v40@0:8@16@24@?32", (IMP)frostline_swift_provider);
    fprintf(stderr, "frostline-xctconfig swift-names=%d\n", orig_swift_provider != NULL);
    const char *part = getenv("FROSTLINE_XCT_SWIFT_PART");
    if (part && *part && !orig_swift_provider) {   /* every device would run all of them */
        fprintf(stderr, "frostline-xctconfig this XCTest cannot share out Swift tests; refusing to run them all\n");
        _exit(78);
    }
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

/* XCTestDriver sends itself this message when the bundle of the tests is loaded, and XCTest's Swift library with it, and asks for the
 * extensions next. Earlier the library's classes are not there: dyld tells of an image before Objective-C has read it. */
static IMP orig_before_tests;
static BOOL frostline_before_tests(id self, SEL _cmd) {
    BOOL ok = ((BOOL (*)(id, SEL))orig_before_tests)(self, _cmd);
    frostline_swift_names();
    return ok;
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
    orig_before_tests = frostline_swap(objc_getClass("XCTestDriver"), "_preTestingInitialization", "B16@0:8", (IMP)frostline_before_tests);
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
            const char *counts = getenv("LLVM_PROFILE_FILE");   /* code coverage: XCUIApplication starts the app with this, whatever launchEnvironment the test sets */
            [cfg setValue:counts && *counts ? @{@"LLVM_PROFILE_FILE": @(counts), @"__XPC_LLVM_PROFILE_FILE": @(counts)} : @{} forKey:@"targetApplicationEnvironment"];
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
