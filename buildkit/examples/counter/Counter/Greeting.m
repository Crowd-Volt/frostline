#import "Greeting.h"

@implementation Greeting
+ (NSString *)text {
    if (@available(iOS 18.0, *)) return NSLocalizedString(@"Hello from Counter", nil);
    return @"";
}
@end
