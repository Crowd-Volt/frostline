// SPDX-License-Identifier: GPL-3.0-only
// A test that needs no app.
// XCTestCase is declared here and found when the bundle is loaded, in the XCTest that the runner brought: the build needs no
// XCTest header or library, and the bundle holds no code of Apple's. A test that raises has failed.
#import <Foundation/Foundation.h>

@interface XCTestCase : NSObject
@end

@interface LogicTests : XCTestCase
@end
@implementation LogicTests
- (void)testAddition {
    NSArray<NSNumber *> *terms = @[ @2, @3 ];
    if (terms[0].integerValue + terms[1].integerValue != 5) {
        [NSException raise:@"FixtureFailure" format:@"2 + 3 was not 5"];
    }
}
@end
