// Tells more about a test that fails than XCTest writes into its log. `flb test` puts this library into the program that runs the tests by DYLD_INSERT_LIBRARIES;
// neither the tests nor the app are changed, and nothing leaves the phone but these lines and files (testrun.py reads them):
//
//   flb: calls of -[ShoppingTests testTicksALine]: 0x1f2c 0x1a04      where in the test bundle the test was, when XCTest could not say it: it has no source lines on the phone
//   flb: the app is not running                                       a UI test's app had ended by then
//   $FLB_PICTURES/ShoppingTests.testTicksALine-1.png and .txt         what was on the screen of a UI test: a picture, and the list of the elements
//
// Every observer is told of a failure at that moment, before the test's tearDown. XCTest's classes are asked for by their names, so no file of Xcode is needed to build this.
#import <Foundation/Foundation.h>
#import <dlfcn.h>
#import <objc/runtime.h>

@interface NSObject (XCTest)
+ (id)sharedTestObservationCenter;
- (void)addTestObserver:(id)observer;
- (NSString *)name;
- (id)sourceCodeContext;
- (id)location;
- (NSArray *)callStack;
+ (id)mainScreen;
- (id)screenshot;
- (NSData *)PNGRepresentation;
- (NSUInteger)state;
@end

@interface FLBFailures : NSObject
@end

@implementation FLBFailures {
    int _pictures;
}

- (void)testCase:(id)test didRecordIssue:(id)issue {
    @try {
        [self calls:[issue sourceCodeContext] of:[test name]];
        // XCUITest answers on the main thread alone, and only in the runner of a UI test, whose environment names the folder.
        if (getenv("FLB_PICTURES") && NSThread.isMainThread && _pictures < 50) [self screenOf:[test name] in:@(getenv("FLB_PICTURES"))];
    } @catch (NSException *why) {
        fprintf(stderr, "flb: no more is known of this failure: %s\n", why.reason.UTF8String);
    }
}

- (void)calls:(id)context of:(NSString *)name {
    if ([context location]) return;
    NSMutableString *line = [NSMutableString stringWithFormat:@"flb: calls of %@:", name];
    for (id frame in [context callStack]) {
        Dl_info image;
        uint64_t address = [[frame valueForKey:@"address"] unsignedLongLongValue];
        if (dladdr((void *)address, &image) && strstr(image.dli_fname, ".xctest/")) [line appendFormat:@" 0x%llx", address - (uint64_t)image.dli_fbase];
    }
    fprintf(stderr, "%s\n", line.UTF8String);
}

- (void)screenOf:(NSString *)name in:(NSString *)folder {
    NSCharacterSet *others = [[NSCharacterSet characterSetWithCharactersInString:@"abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_"] invertedSet];
    NSMutableArray *words = [[name componentsSeparatedByCharactersInSet:others] mutableCopy];
    [words removeObject:@""];
    NSString *file = [NSString stringWithFormat:@"%@/%@-%d", folder, [words componentsJoinedByString:@"."], ++_pictures];
    [[[[NSClassFromString(@"XCUIScreen") mainScreen] screenshot] PNGRepresentation] writeToFile:[file stringByAppendingPathExtension:@"png"] atomically:NO];
    id app = [NSClassFromString(@"XCUIApplication") new];
    if ([app state] == 1) {                                                         // XCUIApplicationStateNotRunning
        fprintf(stderr, "flb: the app is not running\n");
        return;
    }
    [[app debugDescription] writeToFile:[file stringByAppendingPathExtension:@"txt"] atomically:NO encoding:NSUTF8StringEncoding error:nil];
}

@end

// XCTest takes an observer on the main thread alone, and ends the program when one comes from another.
static void listen(void) {
    static FLBFailures *failures;
    Class center = NSClassFromString(@"XCTestObservationCenter");
    if (failures || !center) return;
    class_addProtocol(FLBFailures.class, NSProtocolFromString(@"XCTestObservation"));        // XCTest takes no other observer
    failures = [FLBFailures new];
    [[center sharedTestObservationCenter] addTestObserver:failures];
}

__attribute__((constructor)) static void begin(void) {
    // Tests inside of an app: XCTest's own library stands before this one and has loaded it all. Other tests: XCTest is there when the test bundle has been loaded.
    // A bundle can load on any thread at any time, and the system loads some of its own while the tests run.
    listen();
    [NSNotificationCenter.defaultCenter addObserverForName:NSBundleDidLoadNotification object:nil queue:nil usingBlock:^(NSNotification *note) {
        if (NSThread.isMainThread) listen();
        else dispatch_async(dispatch_get_main_queue(), ^{ listen(); });
    }];
}
