#import "Weight.h"

@implementation Weight
+ (NSString *)textForGrams:(NSInteger)grams {
    return [NSString stringWithFormat:@"%ld g", (long)grams];
}
@end
