// SPDX-License-Identifier: GPL-3.0-only
// A test that runs inside the app.
// XCTestCase is declared here and found when the bundle is loaded, in the XCTest that the runner brought: the build needs no
// XCTest header or library, and the bundle holds no code of Apple's. A test that raises has failed.
#import <Foundation/Foundation.h>
#import <UIKit/UIKit.h>

@interface XCTestCase : NSObject
@end

@interface HostedTests : XCTestCase
@end
@implementation HostedTests
- (void)testTheAppIsThere {
    NSString *delegate = NSStringFromClass([UIApplication.sharedApplication.delegate class]);
    if (![delegate isEqualToString:@"FixtureApp"]) {
        [NSException raise:@"FixtureFailure" format:@"the test runs in no fixture app (its delegate is %@)", delegate];
    }
}
@end
