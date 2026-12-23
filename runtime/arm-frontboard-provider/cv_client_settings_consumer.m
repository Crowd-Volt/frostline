/* cv_client_settings_consumer.m
 *
 * See cv_client_settings_consumer.h.  Every selector below is called through
 * the real ObjC runtime on the genuine pinned FrontBoardServices classes; no
 * IMP/raw address is invoked and no state is forced.  Selector encodings and
 * IMP origin offsets are the exact values read statically from the pinned
 * FrontBoardServices image (sha256 a24a988d...); see
 * fbs-diff-layer-methods.json and clips/.
 */
#import "cv_client_settings_consumer.h"

#import <objc/runtime.h>
#include <CommonCrypto/CommonDigest.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <unistd.h>
#include <string.h>
#include <errno.h>
#include <stdint.h>
#include <math.h>
#include "../arm-genuine-ca/cached_images.h"   /* a framework that an iOS build has only in its library cache */

static NSString *const kCVDomain = @"org.ios-linux-lab.FrontBoardLayerConsumer";

static NSError *cvFail(NSInteger code, NSString *reason) {
    return [NSError errorWithDomain:kCVDomain code:code
                            userInfo:@{NSLocalizedDescriptionKey: reason}];
}

/* Whole-signature comparison (arg count + element ABI), qualifier-insensitive. */
static const char *cvUnqualified(const char *type) {
    while (*type && strchr("rnNoORV", *type)) ++type;
    return type;
}
static BOOL cvSignature(id object, SEL selector, const char *types) {
    if (!object || ![object respondsToSelector:selector]) return NO;
    NSMethodSignature *actual = [object methodSignatureForSelector:selector];
    NSMethodSignature *wanted = [NSMethodSignature signatureWithObjCTypes:types];
    if (!actual || !wanted || actual.numberOfArguments != wanted.numberOfArguments ||
        strcmp(cvUnqualified(actual.methodReturnType),
               cvUnqualified(wanted.methodReturnType))) return NO;
    for (NSUInteger i = 0; i < actual.numberOfArguments; i++)
        if (strcmp(cvUnqualified([actual getArgumentTypeAtIndex:i]),
                   cvUnqualified([wanted getArgumentTypeAtIndex:i]))) return NO;
    return YES;
}
/* Exact static method type encoding of a live class/instance method. */
static BOOL cvTypeEncoding(const char *name, SEL selector, BOOL classMethod,
                           const char *expected) {
    Class cls = objc_getClass(name);
    if (!cls) return NO;
    Method method = classMethod ? class_getClassMethod(cls, selector)
                                : class_getInstanceMethod(cls, selector);
    if (!method) return NO;
    const char *actual = method_getTypeEncoding(method);
    return actual && strcmp(actual, expected) == 0;
}
/* Confirm a selector's live IMP still lives in the pinned framework image at the
 * exact byte offset that was read statically from that image. */
static BOOL cvPinnedImage(const char *className, NSString *expectedSHA256) {
    Class cls = objc_getClass(className);
    Dl_info info = {0};
    if (!cls || !dladdr((__bridge const void *)cls, &info) || !info.dli_fname) return NO;
    const struct fl_cached_image *cached = fl_cached_image_at(info.dli_fbase);   /* no file: known by its UUID */
    if (cached) return fl_cached_is(cached, expectedSHA256.UTF8String);
    int fd = open(info.dli_fname, O_RDONLY);
    if (fd < 0 && info.dli_fname[0] == '/') {
        NSString *mapped = [@"/Volumes/SystemRoot" stringByAppendingString:@(info.dli_fname)];
        fd = open(mapped.UTF8String, O_RDONLY);
    }
    if (fd < 0) return NO;
    CC_SHA256_CTX ctx;
    CC_SHA256_Init(&ctx);
    unsigned char buffer[65536], digest[CC_SHA256_DIGEST_LENGTH];
    ssize_t n;
    while ((n = read(fd, buffer, sizeof(buffer))) > 0)
        CC_SHA256_Update(&ctx, buffer, (CC_LONG)n);
    close(fd);
    if (n < 0) return NO;
    CC_SHA256_Final(digest, &ctx);
    NSMutableString *hex = [NSMutableString string];
    for (unsigned i = 0; i < sizeof(digest); i++) [hex appendFormat:@"%02x", digest[i]];
    return [hex isEqualToString:expectedSHA256];
}
static BOOL cvMethodOrigin(const char *name, SEL selector, BOOL classMethod,
                           uintptr_t offset) {
    Class cls = objc_getClass(name);
    Dl_info methodInfo = {0}, classInfo = {0};
    Method method = classMethod ? class_getClassMethod(cls, selector)
                                : class_getInstanceMethod(cls, selector);
    IMP implementation = method ? method_getImplementation(method) : NULL;
    return implementation && dladdr((const void *)implementation, &methodInfo) &&
        dladdr((__bridge const void *)cls, &classInfo) &&
        methodInfo.dli_fbase == classInfo.dli_fbase &&
        (uintptr_t)implementation - (uintptr_t)methodInfo.dli_fbase == fl_cached_offset(methodInfo.dli_fbase, offset);
}

/* Declarations for the genuine selectors, with the exact pinned encodings. */
@interface NSObject (CVPinnedLayerABI)
- (id)settingsByApplyingToMutableCopyOfSettings:(id)settings;   /* @24@0:8@16 */
- (id)layers;                                                    /* @16@0:8   */
- (uint32_t)contextID;                                           /* I16@0:8   */
- (uint64_t)renderID;                                            /* Q16@0:8   */
- (double)level;                                                 /* d16@0:8   */
@end

@protocol CVPinnedSceneLayerReader
- (uint32_t)contextID;
- (uint64_t)renderID;
- (double)level;
@end

/* One-time structural gate.  Mirrors the host_scene.m style: bind the exact
 * classes, signatures and in-image IMP origins before any call. */
static BOOL cvABIOK(NSError **error) {
    if (!cvPinnedImage("FBSSceneClientSettingsDiff", @"a24a988d18bb8b29db0bf6ddf61e1dfdd8893a91b46bdd13c4e68f3688404152") ||
        !cvPinnedImage("FBSSceneLayer", @"a24a988d18bb8b29db0bf6ddf61e1dfdd8893a91b46bdd13c4e68f3688404152") ||
        !cvMethodOrigin("FBSSettingsDiff", @selector(settingsByApplyingToMutableCopyOfSettings:), NO, 0x2bf2c) ||
        !cvMethodOrigin("FBSSceneClientSettingsDiff", @selector(settingsByApplyingToMutableCopyOfSettings:), NO, 0x54704) ||
        !cvMethodOrigin("FBSSceneClientSettingsCore", @selector(layers), NO, 0x578f8) ||
        !cvMethodOrigin("FBSSceneLayer", @selector(contextID), NO, 0x4ea54) ||
        !cvMethodOrigin("FBSSceneLayer", @selector(renderID), NO, 0x4ea5c) ||
        !cvMethodOrigin("FBSSceneLayer", @selector(level), NO, 0x4eaf0)) {
        if (error) *error = cvFail(EPROTO,
            @"Pinned FrontBoardServices diff/layer classes, selectors or IMP origins differ.");
        return NO;
    }
    /* Live type-encoding equality, not only the nominal declaration. */
    if (!cvTypeEncoding("FBSSettingsDiff", @selector(settingsByApplyingToMutableCopyOfSettings:), NO, "@24@0:8@16") ||
        !cvTypeEncoding("FBSSceneClientSettingsDiff", @selector(settingsByApplyingToMutableCopyOfSettings:), NO, "@24@0:8@16") ||
        !cvTypeEncoding("FBSSceneClientSettingsCore", @selector(layers), NO, "@16@0:8") ||
        !cvTypeEncoding("FBSSceneLayer", @selector(contextID), NO, "I16@0:8") ||
        !cvTypeEncoding("FBSSceneLayer", @selector(renderID), NO, "Q16@0:8") ||
        !cvTypeEncoding("FBSSceneLayer", @selector(level), NO, "d16@0:8")) {
        if (error) *error = cvFail(EPROTO, @"Live diff/layer method type encoding differs.");
        return NO;
    }
    return YES;
}

BOOL CVClientSettingsApplyDiff(id diff, id *io_settings, NSError **error) {
    Class diffClass = objc_getClass("FBSSceneClientSettingsDiff");
    if (!io_settings || (*io_settings && ![*io_settings isKindOfClass:objc_getClass("FBSSceneClientSettings")])) {
        if (error) *error = cvFail(EINVAL, @"A valid retained client-settings slot is required.");
        return NO;
    }
    if (!cvABIOK(error)) return NO;
    if (!diff) {
        if (error) *error = cvFail(EINVAL, @"No client settings diff supplied.");
        return NO;
    }
    /* The wire type is FBSSceneClientSettingsDiff<...>; accept that class or a
     * subclass, never a fabricated object. */
    if (![diff isKindOfClass:diffClass]) {
        if (error) *error = cvFail(EPROTO,
            [NSString stringWithFormat:@"Diff is %@, not FBSSceneClientSettingsDiff.",
                                       NSStringFromClass([diff class])]);
        return NO;
    }
    if (!cvSignature(diff, @selector(settingsByApplyingToMutableCopyOfSettings:), "@24@0:8@16")) {
        if (error) *error = cvFail(EPROTO, @"settingsByApplyingToMutableCopyOfSettings: ABI differs.");
        return NO;
    }
    @try {
        id updated = [diff settingsByApplyingToMutableCopyOfSettings:*io_settings];
        if (!updated || ![updated isKindOfClass:objc_getClass("FBSSceneClientSettings")]) {
            if (error) *error = cvFail(EPROTO, @"Diff application did not yield client settings.");
            return NO;
        }
        /* Freeze into an immutable client settings object, matching the real
         * updater (retain the applied copy, drop the previous value). */
        *io_settings = [updated copy];
        return YES;
    } @catch (NSException *exception) {
        if (error) *error = cvFail(EPROTO,
            [NSString stringWithFormat:@"Genuine diff application raised %@.", exception.name]);
        return NO;
    }
}

NSArray<NSDictionary *> *CVClientSettingsReadLayers(id settings, NSError **error) {
    if (!cvABIOK(error)) return nil;
    if (!settings || ![settings isKindOfClass:objc_getClass("FBSSceneClientSettings")]) {
        if (error) *error = cvFail(EINVAL, @"No genuine client settings supplied.");
        return nil;
    }
    if (!cvSignature(settings, @selector(layers), "@16@0:8")) {
        if (error) *error = cvFail(EPROTO, @"FBSSceneClientSettings.layers ABI differs.");
        return nil;
    }
    id layers = nil;
    @try { layers = [settings layers]; }
    @catch (NSException *exception) {
        if (error) *error = cvFail(EPROTO, @"layers getter raised.");
        return nil;
    }
    if (!layers) return @[];               /* layers may legitimately be empty/absent */
    if (![layers isKindOfClass:[NSOrderedSet class]]) {
        if (error) *error = cvFail(EPROTO, @"layers is not an ordered collection.");
        return nil;
    }
    /* Bounded first-measurement helper, not a general compositor policy. */
    if ([layers count] > 64) {
        if (error) *error = cvFail(ENOSPC, @"Diagnostic layer limit (64) exceeded; no layers discarded.");
        return nil;
    }
    Class layerClass = objc_getClass("FBSSceneLayer");
    NSMutableArray<NSDictionary *> *out = [NSMutableArray array];
    for (id element in layers) {
        if (![element isKindOfClass:layerClass]) {
            if (error) *error = cvFail(EPROTO, @"layers element is not FBSSceneLayer.");
            return nil;
        }
        if (!cvSignature(element, @selector(contextID), "I16@0:8") ||
            !cvSignature(element, @selector(renderID), "Q16@0:8") ||
            !cvSignature(element, @selector(level), "d16@0:8")) {
            if (error) *error = cvFail(EPROTO, @"Actual scene-layer getter ABI differs.");
            return nil;
        }
        id<CVPinnedSceneLayerReader> layer = element;
        uint32_t context = [layer contextID];
        uint64_t render = [layer renderID];
        double level = [layer level];
        if (!isfinite(level)) {
            if (error) *error = cvFail(EPROTO, @"Non-finite scene-layer level; no replacement value supplied.");
            return nil;
        }
        [out addObject:@{@"context": @(context), @"render": @(render), @"level": @(level)}];
    }
    return out;
}

BOOL CVClientSettingsCopyLayerRecords(id settings, CVSceneLayerRecord *out,
                                      NSUInteger capacity, NSUInteger *count,
                                      NSError **error) {
    NSArray<NSDictionary *> *records = CVClientSettingsReadLayers(settings, error);
    if (!records) return NO;
    if (records.count && !out) {
        if (error) *error = cvFail(EINVAL, @"No output record buffer supplied.");
        return NO;
    }
    if (records.count > capacity) {
        if (error) *error = cvFail(ENOSPC, @"Layer capacity exceeded.");
        return NO;
    }
    for (NSUInteger i = 0; i < records.count; i++) {
        NSDictionary *r = records[i];
        out[i].context_id = (uint32_t)[r[@"context"] unsignedIntValue];
        out[i].render_id = [r[@"render"] unsignedLongLongValue];
        out[i].level = [r[@"level"] doubleValue];
    }
    if (count) *count = records.count;
    return YES;
}
