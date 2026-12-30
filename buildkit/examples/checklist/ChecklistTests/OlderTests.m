@import XCTest;

/// Tests in Objective-C beside those in Swift, as in many projects that are some years old.
@interface OlderTests : XCTestCase
@end

@implementation OlderTests

- (void)testTheAppHasAName {
    XCTAssertEqualObjects([NSBundle.mainBundle objectForInfoDictionaryKey:@"CFBundleName"], @"Checklist");
}

@end
