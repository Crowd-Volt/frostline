// SPDX-License-Identifier: GPL-3.0-only
// A test that starts the app, taps its button and waits for the label to change.
// XCTestCase is declared here and found when the bundle is loaded, in the XCTest that the runner brought: the build needs no
// XCTest header or library, and the bundle holds no code of Apple's. A test that raises has failed.
#import <Foundation/Foundation.h>

@interface XCTestCase : NSObject
@end

@protocol FixtureElement <NSObject>
- (BOOL)waitForExistenceWithTimeout:(NSTimeInterval)timeout;
- (void)tap;
@end
@protocol FixtureQuery <NSObject>
- (id<FixtureElement>)objectForKeyedSubscript:(NSString *)key;
@end
@protocol FixtureApplication <NSObject>
- (void)launch;
- (id<FixtureQuery>)staticTexts;
- (id<FixtureQuery>)buttons;
@end

static void need(BOOL ok, NSString *why) {
    if (!ok) {
        [NSException raise:@"FixtureFailure" format:@"%@", why];
    }
}

@interface UITests : XCTestCase
@end
@implementation UITests
- (void)testATapChangesTheLabel {
    Class application = NSClassFromString(@"XCUIApplication");
    need(application != Nil, @"XCUIApplication is not loaded");
    id<FixtureApplication> app = [[application alloc] init];
    [app launch];
    need([[app staticTexts][@"fixture ready"] waitForExistenceWithTimeout:60], @"the app's label never appeared");
    [[app buttons][@"Tap me"] tap];
    need([[app staticTexts][@"fixture tapped"] waitForExistenceWithTimeout:30], @"the tap did not change the label");
}
@end
