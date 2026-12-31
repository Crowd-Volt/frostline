/* What this kit knows of a framework that an iOS build has only in Apple's library cache (iOS 27.2 on).
 *
 * DisplayHost checks each method before it calls or hooks it: the method is at the offset that the source names, in a framework
 * whose file has a pinned sha256, and for some its first 32 bytes are those of the file. The offsets in the sources are the
 * default runtime's. A build without framework files has neither that file nor those offsets, so for such a build:
 *   - the framework is known by its LC_UUID, read from the image that is mapped, and its row says which file of the default runtime
 *     it stands for (that file's sha256): a check that asks for BaseBoard takes no other image. That the cache holds Apple's bytes is
 *     not asked here: every launch checks the sealed layer it lies in (ui-runtime-inputs/base_layer.py);
 *   - the offset the source names is looked up in that image's rows and stands for the same method here;
 *   - the first bytes are compared by their sha256.
 * Two builds may hold the same framework: one LC_UUID, the same places, other first bytes (a page's distance is another in each cache).
 * Then the rows of the build whose cache is mapped count, known by the UUID in that cache's header.
 * An image without rows is not changed by any of this: it is checked as a file, with the source's own numbers. An image with rows
 * but none for an offset gets 0, where no method is: refused. Each refusal by a row is written into the log, once a method.
 * This holds less than on the default runtime, where the whole file is pinned: here it is the method's name and place in one known image,
 * and its first bytes only where a check asks for them. That the methods still do the same is what a person finds out before a build gets
 * rows (canon/stack/runtimes/README.md).
 * The rows are generated (canon/stack/runtimes/cached/BUILD.json). */
#ifndef FL_CACHED_IMAGES_H
#define FL_CACHED_IMAGES_H
#include <CommonCrypto/CommonDigest.h>
#include <mach-o/loader.h>
#include <stddef.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define FL_CACHED static __attribute__((unused))
struct fl_cached_site { const char *name; uint32_t offset, here; int has_code; uint8_t code_sha256[32]; };   /* offset: the default runtime's */
struct fl_cached_image {
    const char *build, *install, *file_sha256; uint8_t uuid[16];   /* file_sha256: the default runtime's file of this framework */
    const struct fl_cached_site *sites; size_t count;
    uint8_t cache[16];   /* the UUID of the build's library cache; zeros: not measured */
};

/* BEGIN GENERATED cached images (canon/stack/runtimes/cached_images.py emit-c): do not edit, rescan. */
static const struct fl_cached_site fl_sites_24B8117_BaseBoard[] = {
    {"-[BSObjCValue type]", 0x255b8, 0x23d24, 0, {0}},
    {"-[BSObjCMethod arguments]", 0x27f18, 0x26364, 0, {0}},
    {"+[BSObjCProtocol protocolForProtocol:]", 0x283ac, 0x267dc, 1, {0x34,0x49,0x8d,0x97,0xa7,0x2f,0x6b,0xff,0x11,0x9b,0xca,0x0e,0x62,0x2c,0xe7,0x99,0x85,0xdb,0xfd,0x3f,0xe5,0xdc,0x10,0x0a,0x11,0x11,0x5a,0x66,0x46,0x35,0x80,0xf6}},
    {"-[BSObjCProtocol methodForSelector:]", 0x294c0, 0x27868, 0, {0}},
    {"-[BSObjCValue(BlockSupport) isBlock]", 0x2bf7c, 0x2a008, 0, {0}},
    {"-[BSObjCValue(BlockSupport) blockArguments]", 0x2bfa8, 0x2a018, 0, {0}},
    {"-[BSObjCValue(ObjectSupport) objectClass]", 0x2c03c, 0x2a090, 0, {0}},
    {"-[BSObjCValue(ObjectSupport) objectContainedClasses]", 0x2c084, 0x2a0a0, 0, {0}},
    {"-[BSObjCValue(ObjectSupport) isXPCObject]", 0x2c0a8, 0x2a0a8, 0, {0}},
    {"-[BSObjCValue(ObjectSupport) isObjectNonnull]", 0x2c1a8, 0x2a1a0, 0, {0}},
    {"-[BSObjCValue(MethodSupport) argumentIndex]", 0x2c1b8, 0x2a1b0, 0, {0}},
    {"-[BSProcessHandle auditToken]", 0x545bc, 0x527b8, 0, {0}},
    {"-[BSAuditToken realToken]", 0x88be8, 0x852d8, 1, {0x31,0x40,0xa2,0xa7,0xaf,0x8a,0x4d,0xca,0x15,0x43,0x5a,0xa0,0x92,0x7d,0xd0,0x50,0x44,0x2b,0xd6,0x9e,0x73,0x6e,0xb0,0x93,0x2c,0xde,0x7c,0x83,0x36,0xd2,0x25,0x17}},
    {"-[BSXPCCoder encodeObject:forKey:]", 0x8b79c, 0x87b50, 0, {0}},
    {"-[BSXPCCoder containsValueForKey:]", 0x8c88c, 0x88bc8, 0, {0}},
    {"-[BSXPCCoder decodeObjectOfClass:forKey:]", 0x8c9ec, 0x88d2c, 0, {0}},
    {"-[BSXPCCoder decodeCollectionOfClass:containingClass:forKey:]", 0x8cc28, 0x88f58, 0, {0}},
    {"-[BSXPCCoder decodeDictionaryOfClass:forKey:]", 0x8cc30, 0x88f60, 0, {0}},
    {"-[BSXPCCoder decodeStringForKey:]", 0x8ccb8, 0x88fe8, 0, {0}},
    {"-[BSXPCCoder _finishCoding]", 0x8efbc, 0x8b3c8, 0, {0}},
};
static const struct fl_cached_site fl_sites_24B8117_BoardServices[] = {
    {"-[_BSServiceConnectionConfiguration setMessageHandler:]", 0x14eac, 0x13cf8, 0, {0}},
    {"-[BSServiceConnection remoteProcess]", 0x16850, 0x15378, 0, {0}},
    {"+[BSServiceConnection currentContext]", 0x168d8, 0x1546c, 1, {0xdd,0x30,0x8d,0x4c,0x9f,0xd5,0x4c,0x4c,0x86,0xf7,0x25,0x08,0x16,0xec,0xff,0xf3,0xd8,0x3f,0x9c,0xcf,0x9f,0xba,0xb3,0xf7,0xf9,0x78,0x80,0x5b,0xba,0xee,0x3e,0xc6}},
    {"-[BSServiceConnection configureConnection:]", 0x16acc, 0x15b98, 0, {0}},
    {"-[BSServiceConnection remoteTarget]", 0x18d90, 0x177cc, 0, {0}},
    {"+[BSServiceDispatchQueue queueWithName:]", 0x28e04, 0x26a54, 1, {0xd1,0x04,0xbe,0xc5,0x67,0x23,0x73,0x8a,0xd6,0xc6,0xed,0x2e,0xac,0x30,0xd3,0xa3,0xdb,0x13,0xdd,0x87,0x89,0x2d,0x4a,0xa1,0xc3,0xa8,0xc7,0xbd,0x07,0x44,0x2c,0x40}},
    {"-[BSServiceDispatchQueue performAfter:withBlock:]", 0x2ab6c, 0x284f4, 0, {0}},
    {"-[BSServiceInterface server]", 0x2fa48, 0x31554, 0, {0}},
    {"+[BSMutableServiceInterface interfaceWithIdentifier:]", 0x31d6c, 0x32438, 1, {0xd1,0x04,0xbe,0xc5,0x67,0x23,0x73,0x8a,0xd6,0xc6,0xed,0x2e,0xac,0x30,0xd3,0xa3,0xdb,0x13,0xdd,0x87,0x89,0x2d,0x4a,0xa1,0xc3,0xa8,0xc7,0xbd,0x07,0x44,0x2c,0x40}},
    {"+[BSServiceConnectionListener listenerWithConfiguration:handler:]", 0x46cac, 0x47cac, 1, {0xae,0x85,0x96,0x19,0x88,0x95,0xc4,0xb5,0xb5,0x6d,0xae,0xe7,0x8c,0xf0,0x7e,0xe6,0x81,0x0a,0xd5,0xb1,0x9c,0xaa,0x69,0x0a,0x82,0x46,0x39,0xc5,0x0e,0x28,0xe2,0xf2}},
    {"-[BSXPCServiceConnectionMessage send]", 0x49c30, 0x4a7e0, 0, {0}},
    {"-[BSXPCServiceConnectionMessage expectsReply]", 0x4adb0, 0x4b7f8, 0, {0}},
    {"-[BSXPCServiceConnectionMessage createReply]", 0x4adcc, 0x4b814, 0, {0}},
    {"-[BSXPCServiceConnectionMessage invalidate]", 0x4afe4, 0x4ba14, 0, {0}},
};
static const struct fl_cached_site fl_sites_24B8117_BackBoardServices[] = {
    {"+[BKSHIDKeyboardService sharedInstance]", 0x2c4c, 0x3274, 1, {0xd1,0xcd,0xc7,0x69,0xce,0x09,0xe1,0xa6,0x82,0xbf,0x32,0xda,0x20,0x88,0x99,0x83,0x86,0x32,0x53,0x18,0xfd,0xb9,0xad,0x4a,0xab,0x00,0x39,0xbb,0x65,0x5e,0xcf,0x45}},
    {"-[BKSHIDEventObserver _initWithConnectionFactory:]", 0x23ac8, 0x25534, 1, {0xd1,0x04,0xbe,0xc5,0x67,0x23,0x73,0x8a,0xd6,0xc6,0xed,0x2e,0xac,0x30,0xd3,0xa3,0xdb,0x13,0xdd,0x87,0x89,0x2d,0x4a,0xa1,0xc3,0xa8,0xc7,0xbd,0x07,0x44,0x2c,0x40}},
    {"-[BKSHIDKeyboardDeviceProperties senderID]", 0x4e838, 0x50088, 1, {0xf7,0xab,0x77,0x9a,0xea,0xe1,0xcf,0x65,0xef,0x0c,0x52,0xd8,0x92,0x73,0x2f,0x77,0xe5,0xad,0xff,0x31,0xfb,0x12,0x0d,0x28,0x29,0x7f,0x11,0xde,0x57,0x56,0xe3,0xc3}},
    {"-[BKSHIDEventDeliveryManager _initWithConnectionFactory:forTesting:]", 0x53554, 0x55698, 1, {0xe7,0x08,0x9e,0xa6,0x6c,0x63,0xa0,0x2c,0xc3,0x49,0x7e,0x96,0x4a,0xc0,0x52,0xce,0xd7,0xfa,0xee,0xcb,0xcd,0xb8,0xa1,0xec,0x77,0x4f,0x55,0xc6,0x14,0xbb,0x32,0xac}},
};
static const struct fl_cached_site fl_sites_24B8117_FrontBoardServices[] = {
    {"-[FBSSceneSettingsCore frame]", 0x21208, 0x2316c, 0, {0}},
    {"-[FBSSceneSettingsCore interfaceOrientation]", 0x213f8, 0x2334c, 0, {0}},
    {"-[FBSSceneSettingsCore setInterfaceOrientation:]", 0x21450, 0x233a0, 1, {0x3c,0x82,0x13,0xac,0x1c,0xae,0x31,0x93,0x73,0x7e,0x93,0xf1,0xc3,0x5f,0xee,0x1a,0xdd,0xdc,0xb5,0x71,0x38,0x7f,0x0b,0xdf,0x52,0xe8,0x52,0x21,0x55,0x0a,0x0f,0x21}},
    {"-[FBSSceneSettings bounds]", 0x21990, 0x238b0, 0, {0}},
    {"+[FBSSceneIdentityToken tokenWithHostEndpoint:workspace:identifier:]", 0x261d0, 0x27ef8, 0, {0}},
    {"-[FBSSceneIdentityToken stringRepresentation]", 0x26890, 0x28588, 0, {0}},
    {"-[FBSDisplayConfiguration hardwareIdentifier]", 0x2ac28, 0xeb40, 0, {0}},
    {"-[FBSSettingsDiff settingsByApplyingToMutableCopyOfSettings:]", 0x2bf2c, 0x29854, 0, {0}},
    {"+[FBSWorkspaceServiceSpecification interface]", 0x41c24, 0x3ee3c, 0, {0}},
    {"-[FBSSceneIdentity internalWorkspaceIdentifier]", 0x46be8, 0x43234, 0, {0}},
    {"-[FBSSceneIdentity identifier]", 0x46ffc, 0x435d4, 0, {0}},
    {"-[FBSSceneLayer contextID]", 0x4ea54, 0x4ac08, 0, {0}},
    {"-[FBSSceneLayer renderID]", 0x4ea5c, 0x4ac10, 0, {0}},
    {"-[FBSSceneLayer type]", 0x4ea64, 0x4ac18, 0, {0}},
    {"-[FBSSceneLayer alignment]", 0x4ea6c, 0x4ac20, 0, {0}},
    {"-[FBSSceneLayer isCAContextLayer]", 0x4ea98, 0x4ac30, 0, {0}},
    {"-[FBSSceneLayer isKeyboardLayer]", 0x4eaa8, 0x4ac40, 0, {0}},
    {"-[FBSSceneLayer level]", 0x4eaf0, 0x4ac88, 0, {0}},
    {"-[FBSSceneClientSettingsDiff settingsByApplyingToMutableCopyOfSettings:]", 0x54704, 0x509f4, 0, {0}},
    {"-[FBSSceneClientSettingsCore layers]", 0x578f8, 0x53980, 0, {0}},
};
static const struct fl_cached_site fl_sites_24B8117_UIKitServices[] = {
    {"-[UISApplicationInitializationContext initWithMainDisplayContext:launchDisplayContext:deviceContext:persistedSceneIdentifiers:supportAppSceneRequests:]", 0x13920, 0x13718, 1, {0x6d,0xd8,0xb8,0xc3,0x33,0x34,0x12,0x03,0xf8,0xa8,0xca,0x9c,0x1b,0xb1,0x3b,0x2b,0x57,0xa5,0x70,0xc1,0x5e,0xd4,0x49,0xdd,0xe1,0xeb,0xb8,0x77,0x4b,0xe3,0xcc,0x91}},
};
static const struct fl_cached_site fl_sites_24B8117_QuartzCore[] = {
    {"_CARenderRelease", 0xa7d30, 0xc5284, 0, {0}},
    {"_CARenderContextById", 0xa7e08, 0xc535c, 0, {0}},
    {"_CARenderContextGetCommitSeed", 0xa7e7c, 0xc53d0, 0, {0}},
    {"_CARenderContextGetChangedSeed", 0xa7e84, 0xc53d8, 0, {0}},
    {"_CARenderNotificationAddObserver", 0xa83f0, 0xc5958, 0, {0}},
    {"_CARenderServerCreateBuffer", 0x13d850, 0x16800c, 0, {0}},
    {"_CARenderServerBufferGetTypeID", 0x13da14, 0x168104, 0, {0}},
    {"_CARenderServerGetBufferWidth", 0x13db18, 0x1682a8, 0, {0}},
    {"_CARenderServerGetBufferHeight", 0x13db24, 0x1682b4, 0, {0}},
    {"_CARenderServerGetBufferRowBytes", 0x13db30, 0x1682c0, 0, {0}},
    {"_CARenderServerGetBufferData", 0x13db3c, 0x1682cc, 0, {0}},
    {"_CARenderServerGetBufferDataSize", 0x13db4c, 0x1682dc, 0, {0}},
    {"_CARenderServerGetServerPort", 0x13db5c, 0x1682ec, 0, {0}},
    {"_CARenderServerRenderDisplayLayerWithTransformTimeOffsetAndFlags", 0x142590, 0x16cc9c, 0, {0}},
    {"_CARenderServerIsRunning", 0x1431cc, 0x16d8d8, 0, {0}},
    {"_CARenderServerStart", 0x1431e0, 0x16d8ec, 0, {0}},
    {"-[CALayer(CALayerPrivate) inheritsTiming]", 0x1db67c, 0x215c9c, 0, {0}},
    {"-[CALayer(CALayerPrivate) setInheritsTiming:]", 0x1db68c, 0x215cac, 0, {0}},
    {"-[CAWindowServer addDisplay:]", 0x208e9c, 0x24351c, 0, {0}},
    {"-[CAWindowServer displays]", 0x20988c, 0x244308, 0, {0}},
    {"-[CAWindowServerDisplay bounds]", 0x20ad8c, 0x24561c, 0, {0}},
    {"-[CAWindowServerDisplay nativeSize]", 0x20ae64, 0x2456e4, 0, {0}},
    {"-[CAWindowServerDisplay scale]", 0x20aee4, 0x24577c, 0, {0}},
    {"-[CAWindowServerDisplay name]", 0x20b248, 0x245b04, 0, {0}},
    {"-[CAWindowServerDisplay displayId]", 0x20b284, 0x245b40, 0, {0}},
    {"-[CAWindowServerDisplay setDisablesUpdates:]", 0x2104e8, 0x24b01c, 0, {0}},
    {"+[CAWindowServer serverWithOptions:]", 0x214ebc, 0x242e48, 0, {0}},
    {"+[CAWindowServer serverIfRunning]", 0x214f14, 0x2433e4, 0, {0}},
    {"-[CAWindowServerVirtualDisplay initWithOptions:]", 0x215304, 0x24f390, 0, {0}},
    {"-[CALayerHost init]", 0x2496d4, 0x2844d8, 0, {0}},
    {"-[CALayerHost contextId]", 0x249e30, 0x284de0, 0, {0}},
    {"-[CALayerHost setContextId:]", 0x249eac, 0x284e5c, 0, {0}},
    {"-[CALayerHost hostingToken]", 0x249f80, 0x284f30, 0, {0}},
    {"-[CALayerHost inheritsSecurity]", 0x24a0bc, 0x28506c, 0, {0}},
    {"-[CALayerHost setInheritsSecurity:]", 0x24a11c, 0x2850cc, 0, {0}},
    {"-[CALayerHost resizesHostedContext]", 0x24a5b0, 0x285560, 0, {0}},
    {"-[CALayerHost setResizesHostedContext:]", 0x24a610, 0x28557c, 0, {0}},
    {"+[CATransaction(CATransactionPrivate) synchronize]", 0x267480, 0x2a4f8c, 0, {0}},
    {"-[CAContext invalidate]", 0x28f250, 0x2cddc0, 0, {0}},
    {"-[CAContext contextId]", 0x28f2e8, 0x2cdf50, 0, {0}},
    {"-[CAContext layer]", 0x28fb0c, 0x2ce748, 0, {0}},
    {"-[CAContext setLayer:]", 0x28fb18, 0x2ce754, 0, {0}},
    {"+[CAContext remoteContextWithOptions:]", 0x2917b4, 0x2cd748, 0, {0}},
    {"_CATransform3DIdentity", 0x2d1060, 0x30a180, 0, {0}},
};
static const struct fl_cached_site fl_sites_24B91016s_BaseBoard[] = {
    {"-[BSObjCValue type]", 0x255b8, 0x23d24, 0, {0}},
    {"-[BSObjCMethod arguments]", 0x27f18, 0x26364, 0, {0}},
    {"+[BSObjCProtocol protocolForProtocol:]", 0x283ac, 0x267dc, 1, {0x34,0x49,0x8d,0x97,0xa7,0x2f,0x6b,0xff,0x11,0x9b,0xca,0x0e,0x62,0x2c,0xe7,0x99,0x85,0xdb,0xfd,0x3f,0xe5,0xdc,0x10,0x0a,0x11,0x11,0x5a,0x66,0x46,0x35,0x80,0xf6}},
    {"-[BSObjCProtocol methodForSelector:]", 0x294c0, 0x27868, 0, {0}},
    {"-[BSObjCValue(BlockSupport) isBlock]", 0x2bf7c, 0x2a008, 0, {0}},
    {"-[BSObjCValue(BlockSupport) blockArguments]", 0x2bfa8, 0x2a018, 0, {0}},
    {"-[BSObjCValue(ObjectSupport) objectClass]", 0x2c03c, 0x2a090, 0, {0}},
    {"-[BSObjCValue(ObjectSupport) objectContainedClasses]", 0x2c084, 0x2a0a0, 0, {0}},
    {"-[BSObjCValue(ObjectSupport) isXPCObject]", 0x2c0a8, 0x2a0a8, 0, {0}},
    {"-[BSObjCValue(ObjectSupport) isObjectNonnull]", 0x2c1a8, 0x2a1a0, 0, {0}},
    {"-[BSObjCValue(MethodSupport) argumentIndex]", 0x2c1b8, 0x2a1b0, 0, {0}},
    {"-[BSProcessHandle auditToken]", 0x545bc, 0x527b8, 0, {0}},
    {"-[BSAuditToken realToken]", 0x88be8, 0x852d8, 1, {0x31,0x40,0xa2,0xa7,0xaf,0x8a,0x4d,0xca,0x15,0x43,0x5a,0xa0,0x92,0x7d,0xd0,0x50,0x44,0x2b,0xd6,0x9e,0x73,0x6e,0xb0,0x93,0x2c,0xde,0x7c,0x83,0x36,0xd2,0x25,0x17}},
    {"-[BSXPCCoder encodeObject:forKey:]", 0x8b79c, 0x87b50, 0, {0}},
    {"-[BSXPCCoder containsValueForKey:]", 0x8c88c, 0x88bc8, 0, {0}},
    {"-[BSXPCCoder decodeObjectOfClass:forKey:]", 0x8c9ec, 0x88d2c, 0, {0}},
    {"-[BSXPCCoder decodeCollectionOfClass:containingClass:forKey:]", 0x8cc28, 0x88f58, 0, {0}},
    {"-[BSXPCCoder decodeDictionaryOfClass:forKey:]", 0x8cc30, 0x88f60, 0, {0}},
    {"-[BSXPCCoder decodeStringForKey:]", 0x8ccb8, 0x88fe8, 0, {0}},
    {"-[BSXPCCoder _finishCoding]", 0x8efbc, 0x8b3c8, 0, {0}},
};
static const struct fl_cached_site fl_sites_24B91016s_BoardServices[] = {
    {"-[_BSServiceConnectionConfiguration setMessageHandler:]", 0x14eac, 0x13cf8, 0, {0}},
    {"-[BSServiceConnection remoteProcess]", 0x16850, 0x15378, 0, {0}},
    {"+[BSServiceConnection currentContext]", 0x168d8, 0x1546c, 1, {0xb8,0x5c,0xee,0x4b,0xbf,0x1e,0x0c,0x8e,0x9e,0x0e,0xd0,0x99,0x0e,0x6f,0x17,0x0f,0xea,0x52,0x90,0x73,0x0a,0xf0,0x10,0xfc,0xd0,0x75,0xf5,0x8f,0x24,0xb6,0xc8,0xfe}},
    {"-[BSServiceConnection configureConnection:]", 0x16acc, 0x15b98, 0, {0}},
    {"-[BSServiceConnection remoteTarget]", 0x18d90, 0x177cc, 0, {0}},
    {"+[BSServiceDispatchQueue queueWithName:]", 0x28e04, 0x26a54, 1, {0xd1,0x04,0xbe,0xc5,0x67,0x23,0x73,0x8a,0xd6,0xc6,0xed,0x2e,0xac,0x30,0xd3,0xa3,0xdb,0x13,0xdd,0x87,0x89,0x2d,0x4a,0xa1,0xc3,0xa8,0xc7,0xbd,0x07,0x44,0x2c,0x40}},
    {"-[BSServiceDispatchQueue performAfter:withBlock:]", 0x2ab6c, 0x284f4, 0, {0}},
    {"-[BSServiceInterface server]", 0x2fa48, 0x31554, 0, {0}},
    {"+[BSMutableServiceInterface interfaceWithIdentifier:]", 0x31d6c, 0x32438, 1, {0xd1,0x04,0xbe,0xc5,0x67,0x23,0x73,0x8a,0xd6,0xc6,0xed,0x2e,0xac,0x30,0xd3,0xa3,0xdb,0x13,0xdd,0x87,0x89,0x2d,0x4a,0xa1,0xc3,0xa8,0xc7,0xbd,0x07,0x44,0x2c,0x40}},
    {"+[BSServiceConnectionListener listenerWithConfiguration:handler:]", 0x46cac, 0x47cac, 1, {0xae,0x85,0x96,0x19,0x88,0x95,0xc4,0xb5,0xb5,0x6d,0xae,0xe7,0x8c,0xf0,0x7e,0xe6,0x81,0x0a,0xd5,0xb1,0x9c,0xaa,0x69,0x0a,0x82,0x46,0x39,0xc5,0x0e,0x28,0xe2,0xf2}},
    {"-[BSXPCServiceConnectionMessage send]", 0x49c30, 0x4a7e0, 0, {0}},
    {"-[BSXPCServiceConnectionMessage expectsReply]", 0x4adb0, 0x4b7f8, 0, {0}},
    {"-[BSXPCServiceConnectionMessage createReply]", 0x4adcc, 0x4b814, 0, {0}},
    {"-[BSXPCServiceConnectionMessage invalidate]", 0x4afe4, 0x4ba14, 0, {0}},
};
static const struct fl_cached_site fl_sites_24B91016s_BackBoardServices[] = {
    {"+[BKSHIDKeyboardService sharedInstance]", 0x2c4c, 0x3274, 1, {0x06,0x7b,0x4b,0x2f,0x68,0xed,0xea,0x6f,0x0b,0x7a,0x1e,0x6b,0xc8,0xeb,0x82,0xbd,0xa2,0x4b,0x42,0xf9,0xc5,0x84,0xf1,0xcd,0xe8,0xfb,0xc8,0xe1,0x67,0x37,0x7e,0x2e}},
    {"-[BKSHIDEventObserver _initWithConnectionFactory:]", 0x23ac8, 0x25534, 1, {0xd1,0x04,0xbe,0xc5,0x67,0x23,0x73,0x8a,0xd6,0xc6,0xed,0x2e,0xac,0x30,0xd3,0xa3,0xdb,0x13,0xdd,0x87,0x89,0x2d,0x4a,0xa1,0xc3,0xa8,0xc7,0xbd,0x07,0x44,0x2c,0x40}},
    {"-[BKSHIDKeyboardDeviceProperties senderID]", 0x4e838, 0x50088, 1, {0xf7,0xab,0x77,0x9a,0xea,0xe1,0xcf,0x65,0xef,0x0c,0x52,0xd8,0x92,0x73,0x2f,0x77,0xe5,0xad,0xff,0x31,0xfb,0x12,0x0d,0x28,0x29,0x7f,0x11,0xde,0x57,0x56,0xe3,0xc3}},
    {"-[BKSHIDEventDeliveryManager _initWithConnectionFactory:forTesting:]", 0x53554, 0x55698, 1, {0xe7,0x08,0x9e,0xa6,0x6c,0x63,0xa0,0x2c,0xc3,0x49,0x7e,0x96,0x4a,0xc0,0x52,0xce,0xd7,0xfa,0xee,0xcb,0xcd,0xb8,0xa1,0xec,0x77,0x4f,0x55,0xc6,0x14,0xbb,0x32,0xac}},
};
static const struct fl_cached_site fl_sites_24B91016s_FrontBoardServices[] = {
    {"-[FBSSceneSettingsCore frame]", 0x21208, 0x2316c, 0, {0}},
    {"-[FBSSceneSettingsCore interfaceOrientation]", 0x213f8, 0x2334c, 0, {0}},
    {"-[FBSSceneSettingsCore setInterfaceOrientation:]", 0x21450, 0x233a0, 1, {0xfb,0x30,0x6f,0x05,0x5d,0xa7,0x18,0xf4,0x8d,0x7b,0x62,0x2a,0xdd,0x19,0x9b,0x4d,0x51,0x35,0x08,0xe1,0xd5,0x33,0xfa,0x59,0x7b,0xff,0xf6,0xfd,0xc2,0x22,0xce,0x50}},
    {"-[FBSSceneSettings bounds]", 0x21990, 0x238b0, 0, {0}},
    {"+[FBSSceneIdentityToken tokenWithHostEndpoint:workspace:identifier:]", 0x261d0, 0x27ef8, 0, {0}},
    {"-[FBSSceneIdentityToken stringRepresentation]", 0x26890, 0x28588, 0, {0}},
    {"-[FBSDisplayConfiguration hardwareIdentifier]", 0x2ac28, 0xeb40, 0, {0}},
    {"-[FBSSettingsDiff settingsByApplyingToMutableCopyOfSettings:]", 0x2bf2c, 0x29854, 0, {0}},
    {"+[FBSWorkspaceServiceSpecification interface]", 0x41c24, 0x3ee3c, 0, {0}},
    {"-[FBSSceneIdentity internalWorkspaceIdentifier]", 0x46be8, 0x43234, 0, {0}},
    {"-[FBSSceneIdentity identifier]", 0x46ffc, 0x435d4, 0, {0}},
    {"-[FBSSceneLayer contextID]", 0x4ea54, 0x4ac08, 0, {0}},
    {"-[FBSSceneLayer renderID]", 0x4ea5c, 0x4ac10, 0, {0}},
    {"-[FBSSceneLayer type]", 0x4ea64, 0x4ac18, 0, {0}},
    {"-[FBSSceneLayer alignment]", 0x4ea6c, 0x4ac20, 0, {0}},
    {"-[FBSSceneLayer isCAContextLayer]", 0x4ea98, 0x4ac30, 0, {0}},
    {"-[FBSSceneLayer isKeyboardLayer]", 0x4eaa8, 0x4ac40, 0, {0}},
    {"-[FBSSceneLayer level]", 0x4eaf0, 0x4ac88, 0, {0}},
    {"-[FBSSceneClientSettingsDiff settingsByApplyingToMutableCopyOfSettings:]", 0x54704, 0x509f4, 0, {0}},
    {"-[FBSSceneClientSettingsCore layers]", 0x578f8, 0x53980, 0, {0}},
};
static const struct fl_cached_site fl_sites_24B91016s_UIKitServices[] = {
    {"-[UISApplicationInitializationContext initWithMainDisplayContext:launchDisplayContext:deviceContext:persistedSceneIdentifiers:supportAppSceneRequests:]", 0x13920, 0x13718, 1, {0x6d,0xd8,0xb8,0xc3,0x33,0x34,0x12,0x03,0xf8,0xa8,0xca,0x9c,0x1b,0xb1,0x3b,0x2b,0x57,0xa5,0x70,0xc1,0x5e,0xd4,0x49,0xdd,0xe1,0xeb,0xb8,0x77,0x4b,0xe3,0xcc,0x91}},
};
static const struct fl_cached_site fl_sites_24B91016s_QuartzCore[] = {
    {"_CARenderRelease", 0xa7d30, 0xc5284, 0, {0}},
    {"_CARenderContextById", 0xa7e08, 0xc535c, 0, {0}},
    {"_CARenderContextGetCommitSeed", 0xa7e7c, 0xc53d0, 0, {0}},
    {"_CARenderContextGetChangedSeed", 0xa7e84, 0xc53d8, 0, {0}},
    {"_CARenderNotificationAddObserver", 0xa83f0, 0xc5958, 0, {0}},
    {"_CARenderServerCreateBuffer", 0x13d850, 0x16800c, 0, {0}},
    {"_CARenderServerBufferGetTypeID", 0x13da14, 0x168104, 0, {0}},
    {"_CARenderServerGetBufferWidth", 0x13db18, 0x1682a8, 0, {0}},
    {"_CARenderServerGetBufferHeight", 0x13db24, 0x1682b4, 0, {0}},
    {"_CARenderServerGetBufferRowBytes", 0x13db30, 0x1682c0, 0, {0}},
    {"_CARenderServerGetBufferData", 0x13db3c, 0x1682cc, 0, {0}},
    {"_CARenderServerGetBufferDataSize", 0x13db4c, 0x1682dc, 0, {0}},
    {"_CARenderServerGetServerPort", 0x13db5c, 0x1682ec, 0, {0}},
    {"_CARenderServerRenderDisplayLayerWithTransformTimeOffsetAndFlags", 0x142590, 0x16cc9c, 0, {0}},
    {"_CARenderServerIsRunning", 0x1431cc, 0x16d8d8, 0, {0}},
    {"_CARenderServerStart", 0x1431e0, 0x16d8ec, 0, {0}},
    {"-[CALayer(CALayerPrivate) inheritsTiming]", 0x1db67c, 0x215c9c, 0, {0}},
    {"-[CALayer(CALayerPrivate) setInheritsTiming:]", 0x1db68c, 0x215cac, 0, {0}},
    {"-[CAWindowServer addDisplay:]", 0x208e9c, 0x24351c, 0, {0}},
    {"-[CAWindowServer displays]", 0x20988c, 0x244308, 0, {0}},
    {"-[CAWindowServerDisplay bounds]", 0x20ad8c, 0x24561c, 0, {0}},
    {"-[CAWindowServerDisplay nativeSize]", 0x20ae64, 0x2456e4, 0, {0}},
    {"-[CAWindowServerDisplay scale]", 0x20aee4, 0x24577c, 0, {0}},
    {"-[CAWindowServerDisplay name]", 0x20b248, 0x245b04, 0, {0}},
    {"-[CAWindowServerDisplay displayId]", 0x20b284, 0x245b40, 0, {0}},
    {"-[CAWindowServerDisplay setDisablesUpdates:]", 0x2104e8, 0x24b01c, 0, {0}},
    {"+[CAWindowServer serverWithOptions:]", 0x214ebc, 0x242e48, 0, {0}},
    {"+[CAWindowServer serverIfRunning]", 0x214f14, 0x2433e4, 0, {0}},
    {"-[CAWindowServerVirtualDisplay initWithOptions:]", 0x215304, 0x24f390, 0, {0}},
    {"-[CALayerHost init]", 0x2496d4, 0x2844d8, 0, {0}},
    {"-[CALayerHost contextId]", 0x249e30, 0x284de0, 0, {0}},
    {"-[CALayerHost setContextId:]", 0x249eac, 0x284e5c, 0, {0}},
    {"-[CALayerHost hostingToken]", 0x249f80, 0x284f30, 0, {0}},
    {"-[CALayerHost inheritsSecurity]", 0x24a0bc, 0x28506c, 0, {0}},
    {"-[CALayerHost setInheritsSecurity:]", 0x24a11c, 0x2850cc, 0, {0}},
    {"-[CALayerHost resizesHostedContext]", 0x24a5b0, 0x285560, 0, {0}},
    {"-[CALayerHost setResizesHostedContext:]", 0x24a610, 0x28557c, 0, {0}},
    {"+[CATransaction(CATransactionPrivate) synchronize]", 0x267480, 0x2a4f8c, 0, {0}},
    {"-[CAContext invalidate]", 0x28f250, 0x2cddc0, 0, {0}},
    {"-[CAContext contextId]", 0x28f2e8, 0x2cdf50, 0, {0}},
    {"-[CAContext layer]", 0x28fb0c, 0x2ce748, 0, {0}},
    {"-[CAContext setLayer:]", 0x28fb18, 0x2ce754, 0, {0}},
    {"+[CAContext remoteContextWithOptions:]", 0x2917b4, 0x2cd748, 0, {0}},
    {"_CATransform3DIdentity", 0x2d1060, 0x30a180, 0, {0}},
};
static const struct fl_cached_image fl_cached_images[] = {
    {"24B8117", "/System/Library/PrivateFrameworks/BaseBoard.framework/BaseBoard", "e4c4e2f5db9db66a2882114ae27fe0cb1dd330ff6eaaab03838a27160c1c35bc",
     {0x18,0x4a,0xf5,0xd2,0xa9,0x9a,0x32,0xfa,0xad,0x43,0x79,0x32,0x15,0xd9,0x27,0x17}, fl_sites_24B8117_BaseBoard, 20, {0xc5,0x4a,0xd6,0xfa,0x9f,0xf2,0x3e,0xdb,0x9c,0x8a,0x53,0xa8,0x26,0x82,0xd3,0x42}},
    {"24B8117", "/System/Library/PrivateFrameworks/BoardServices.framework/BoardServices", "2ab610ba99967721484670e56439b251ab81a698c91986dcfb433cbe4a9a6260",
     {0x85,0x7f,0xd6,0xb7,0xff,0xac,0x38,0xc7,0xaf,0x26,0xb2,0x35,0x64,0xda,0x6b,0xf1}, fl_sites_24B8117_BoardServices, 14, {0xc5,0x4a,0xd6,0xfa,0x9f,0xf2,0x3e,0xdb,0x9c,0x8a,0x53,0xa8,0x26,0x82,0xd3,0x42}},
    {"24B8117", "/System/Library/PrivateFrameworks/BackBoardServices.framework/BackBoardServices", "3e8daebef2f1dc470543210f9c4f60d71849da81afc03bc89abf37a0a891b5ab",
     {0x36,0x7a,0x7d,0x00,0xb3,0x2c,0x34,0x1d,0x96,0x80,0x7b,0xb1,0x2c,0xb2,0xaa,0x5f}, fl_sites_24B8117_BackBoardServices, 4, {0xc5,0x4a,0xd6,0xfa,0x9f,0xf2,0x3e,0xdb,0x9c,0x8a,0x53,0xa8,0x26,0x82,0xd3,0x42}},
    {"24B8117", "/System/Library/PrivateFrameworks/FrontBoardServices.framework/FrontBoardServices", "a24a988d18bb8b29db0bf6ddf61e1dfdd8893a91b46bdd13c4e68f3688404152",
     {0x62,0xa4,0xfa,0x66,0xc3,0xe3,0x33,0x7f,0x87,0x88,0xdc,0xc2,0xc3,0xf1,0xcf,0xb0}, fl_sites_24B8117_FrontBoardServices, 20, {0xc5,0x4a,0xd6,0xfa,0x9f,0xf2,0x3e,0xdb,0x9c,0x8a,0x53,0xa8,0x26,0x82,0xd3,0x42}},
    {"24B8117", "/System/Library/PrivateFrameworks/UIKitServices.framework/UIKitServices", "a06f3f3e1d34bdfc48c962ff0142a08255b9367042ae9a331e84d19d19a7f24e",
     {0x37,0xcf,0xe7,0xd9,0x12,0x5e,0x38,0xed,0x80,0xee,0xd5,0x1d,0x90,0x58,0x7d,0xad}, fl_sites_24B8117_UIKitServices, 1, {0xc5,0x4a,0xd6,0xfa,0x9f,0xf2,0x3e,0xdb,0x9c,0x8a,0x53,0xa8,0x26,0x82,0xd3,0x42}},
    {"24B8117", "/System/Library/PrivateFrameworks/UIKitCore.framework/UIKitCore", "f5177ba651c3b539f77626b97f78473a6ea173a96349959b9e697ed322c03295",
     {0xdc,0xd2,0xfe,0x69,0xe8,0x11,0x31,0xf4,0xa7,0x24,0xf7,0xf1,0xa0,0x47,0x15,0x4c}, NULL, 0, {0xc5,0x4a,0xd6,0xfa,0x9f,0xf2,0x3e,0xdb,0x9c,0x8a,0x53,0xa8,0x26,0x82,0xd3,0x42}},
    {"24B8117", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", "674b61f7dcdf75c4590b383ebcbf1d75a54d7f8ed726919732d44d37e8b9ec51",
     {0x67,0xde,0xd3,0x36,0xd4,0x10,0x3a,0xbe,0x88,0x22,0x69,0x85,0xe6,0xc5,0xd9,0xcd}, fl_sites_24B8117_QuartzCore, 44, {0xc5,0x4a,0xd6,0xfa,0x9f,0xf2,0x3e,0xdb,0x9c,0x8a,0x53,0xa8,0x26,0x82,0xd3,0x42}},
    {"24B91016s", "/System/Library/PrivateFrameworks/BaseBoard.framework/BaseBoard", "e4c4e2f5db9db66a2882114ae27fe0cb1dd330ff6eaaab03838a27160c1c35bc",
     {0xe5,0x67,0xc7,0x2a,0x28,0xac,0x31,0xce,0x85,0x66,0x5d,0x8f,0x24,0xab,0x50,0x36}, fl_sites_24B91016s_BaseBoard, 20, {0xad,0x07,0x74,0x8c,0x22,0x78,0x31,0xf0,0x84,0x77,0x83,0xcb,0xf2,0x1e,0x32,0x92}},
    {"24B91016s", "/System/Library/PrivateFrameworks/BoardServices.framework/BoardServices", "2ab610ba99967721484670e56439b251ab81a698c91986dcfb433cbe4a9a6260",
     {0x85,0x7f,0xd6,0xb7,0xff,0xac,0x38,0xc7,0xaf,0x26,0xb2,0x35,0x64,0xda,0x6b,0xf1}, fl_sites_24B91016s_BoardServices, 14, {0xad,0x07,0x74,0x8c,0x22,0x78,0x31,0xf0,0x84,0x77,0x83,0xcb,0xf2,0x1e,0x32,0x92}},
    {"24B91016s", "/System/Library/PrivateFrameworks/BackBoardServices.framework/BackBoardServices", "3e8daebef2f1dc470543210f9c4f60d71849da81afc03bc89abf37a0a891b5ab",
     {0x15,0x70,0xc6,0x21,0xd8,0xb9,0x36,0x60,0x8d,0xc5,0x1f,0x8f,0xed,0xcd,0xe4,0x40}, fl_sites_24B91016s_BackBoardServices, 4, {0xad,0x07,0x74,0x8c,0x22,0x78,0x31,0xf0,0x84,0x77,0x83,0xcb,0xf2,0x1e,0x32,0x92}},
    {"24B91016s", "/System/Library/PrivateFrameworks/FrontBoardServices.framework/FrontBoardServices", "a24a988d18bb8b29db0bf6ddf61e1dfdd8893a91b46bdd13c4e68f3688404152",
     {0x62,0xa4,0xfa,0x66,0xc3,0xe3,0x33,0x7f,0x87,0x88,0xdc,0xc2,0xc3,0xf1,0xcf,0xb0}, fl_sites_24B91016s_FrontBoardServices, 20, {0xad,0x07,0x74,0x8c,0x22,0x78,0x31,0xf0,0x84,0x77,0x83,0xcb,0xf2,0x1e,0x32,0x92}},
    {"24B91016s", "/System/Library/PrivateFrameworks/UIKitServices.framework/UIKitServices", "a06f3f3e1d34bdfc48c962ff0142a08255b9367042ae9a331e84d19d19a7f24e",
     {0xa1,0xff,0xc4,0x2c,0x31,0xd0,0x38,0xa2,0xbd,0x95,0xdc,0xa6,0xe8,0x46,0x5e,0x3d}, fl_sites_24B91016s_UIKitServices, 1, {0xad,0x07,0x74,0x8c,0x22,0x78,0x31,0xf0,0x84,0x77,0x83,0xcb,0xf2,0x1e,0x32,0x92}},
    {"24B91016s", "/System/Library/PrivateFrameworks/UIKitCore.framework/UIKitCore", "f5177ba651c3b539f77626b97f78473a6ea173a96349959b9e697ed322c03295",
     {0x6a,0x02,0xad,0xf4,0x65,0x59,0x37,0xe3,0x97,0x59,0xef,0xb5,0xec,0x7a,0xc1,0x7b}, NULL, 0, {0xad,0x07,0x74,0x8c,0x22,0x78,0x31,0xf0,0x84,0x77,0x83,0xcb,0xf2,0x1e,0x32,0x92}},
    {"24B91016s", "/System/Library/Frameworks/QuartzCore.framework/QuartzCore", "674b61f7dcdf75c4590b383ebcbf1d75a54d7f8ed726919732d44d37e8b9ec51",
     {0x13,0xcc,0xa5,0x42,0xd6,0x2a,0x3e,0x4b,0x9b,0xab,0x2e,0xdf,0x62,0xaf,0x64,0xc7}, fl_sites_24B91016s_QuartzCore, 44, {0xad,0x07,0x74,0x8c,0x22,0x78,0x31,0xf0,0x84,0x77,0x83,0xcb,0xf2,0x1e,0x32,0x92}},
};
/* END GENERATED cached images */

extern const void *_dyld_get_shared_cache_range(size_t *length);
/* the UUID of the library cache that is mapped, or NULL */
FL_CACHED const uint8_t *fl_cache_uuid(void) {
    size_t length = 0; const unsigned char *c = (const unsigned char *)_dyld_get_shared_cache_range(&length);   /* dyld_cache_format.h: dyld_cache_header */
    return c && length >= 0x68 && !memcmp(c, "dyld_v1", 7) ? c + 0x58 : NULL;
}
/* the rows for the loaded image at HEADER, by its LC_UUID; when more builds hold this image, those of the build whose cache is mapped.
 * NULL: none, so it is checked as a file */
FL_CACHED const struct fl_cached_image *fl_cached_image_at(const void *header) {
    const struct mach_header_64 *mh = (const struct mach_header_64 *)header;
    if (!mh || mh->magic != MH_MAGIC_64 || !(mh->flags & 0x80000000u)) return NULL;   /* MH_DYLIB_IN_CACHE: never a file */
    const unsigned char *c = (const unsigned char *)(mh + 1), *end = c + mh->sizeofcmds;
    for (uint32_t i = 0; i < mh->ncmds && c + sizeof(struct load_command) <= end; i++) {
        const struct load_command *l = (const struct load_command *)c;
        if (l->cmdsize < sizeof(*l) || l->cmdsize > (size_t)(end - c)) return NULL;
        if (l->cmd == LC_UUID && l->cmdsize >= sizeof(struct uuid_command)) {
            const struct fl_cached_image *first = NULL;
            const uint8_t *mapped = NULL;
            for (size_t k = 0; k < sizeof(fl_cached_images) / sizeof(fl_cached_images[0]); k++) {
                if (memcmp(fl_cached_images[k].uuid, ((const struct uuid_command *)c)->uuid, 16)) continue;
                if (!first) { first = &fl_cached_images[k]; mapped = fl_cache_uuid(); }
                if (mapped && !memcmp(fl_cached_images[k].cache, mapped, 16)) return &fl_cached_images[k];
            }
            return first;
        }
        c += l->cmdsize;
    }
    return NULL;
}
/* 1: IMAGE is this build's counterpart of the default runtime's file with this sha256, the one a check names */
FL_CACHED int fl_cached_is(const struct fl_cached_image *image, const char *file_sha256) {
    return image && file_sha256 && !strcmp(image->file_sha256, file_sha256);
}
FL_CACHED const struct fl_cached_site *fl_cached_site_at(const struct fl_cached_image *image, uintptr_t offset) {
    for (size_t k = 0; image && k < image->count; k++) if (image->sites[k].offset == offset) return &image->sites[k];
    return NULL;
}
/* where the method lies in the image at HEADER that the default runtime has at OFFSET; 0: this kit does not know */
FL_CACHED uintptr_t fl_cached_offset(const void *header, uintptr_t offset) {
    const struct fl_cached_image *image = fl_cached_image_at(header);
    if (!image) return offset;
    const struct fl_cached_site *site = fl_cached_site_at(image, offset);
    return site ? site->here : 0;
}
/* The caller refuses the method at LIVE, for a reason that lies in the rows: say which and why, once a method and process (a check may run
 * for every picture). Without it the phone only shows nothing: MEASURED with one wrong row, `up` waited its 300 s and could not say why.
 * The line begins as frostline_errors.KIT_ROW does, which `up` looks for. Always 0. */
FL_CACHED int fl_cached_refuse(const struct fl_cached_image *image, const struct fl_cached_site *site, uintptr_t offset, uintptr_t at) {
    static _Atomic uint64_t said[sizeof(fl_cached_images) / sizeof(fl_cached_images[0])];
    const uint64_t bit = 1ull << (site ? (size_t)(site - image->sites) % 63 : 63);
    if (atomic_fetch_or(&said[image - fl_cached_images], bit) & bit) return 0;
    if (!site) fprintf(stderr, "frostline-kit-row refused: iOS build %s, %s: no row for the method at 0x%lx of the default runtime\n",
                       image->build, image->install, (unsigned long)offset);
    else if (at != site->here) fprintf(stderr, "frostline-kit-row refused: iOS build %s, %s: %s lies at 0x%lx, its row says 0x%lx\n",
                                       image->build, image->install, site->name, (unsigned long)at, (unsigned long)site->here);
    else fprintf(stderr, "frostline-kit-row refused: iOS build %s, %s: %s %s\n", image->build, image->install, site->name,
                 site->has_code ? "begins with other bytes than its row says" : "has no first bytes in its row, and this check compares them");
    return 0;
}
/* 1: the method at LIVE lies where this kit knows the one that the default runtime has at OFFSET */
FL_CACHED int fl_cached_at(const void *header, uintptr_t offset, const void *live) {
    const uintptr_t at = (uintptr_t)live - (uintptr_t)header;
    if (at == fl_cached_offset(header, offset)) return 1;
    const struct fl_cached_image *image = fl_cached_image_at(header);
    return image ? fl_cached_refuse(image, fl_cached_site_at(image, offset), offset, at) : 0;
}
/* the same without a word, for a method that the phone draws without: `up` ends its wait at fl_cached_refuse's line */
FL_CACHED int fl_cached_there(const void *header, uintptr_t offset, const void *live) {
    return (uintptr_t)live - (uintptr_t)header == fl_cached_offset(header, offset);
}
/* 1: the 32 bytes at LIVE are the ones this kit knows for the method that the default runtime has at OFFSET */
FL_CACHED int fl_cached_code_same(const void *header, uintptr_t offset, const void *live) {
    const struct fl_cached_image *image = fl_cached_image_at(header);
    const struct fl_cached_site *site = fl_cached_site_at(image, offset);
    unsigned char digest[CC_SHA256_DIGEST_LENGTH];
    if (!image || !fl_cached_at(header, offset, live)) return 0;
    if (site && site->has_code && !memcmp(CC_SHA256(live, 32, digest), site->code_sha256, sizeof(digest))) return 1;
    return fl_cached_refuse(image, site, offset, (uintptr_t)live - (uintptr_t)header);
}

/* the image that the mapped library cache has under the install path PATH, or NULL. Asked before anything is loaded: dyld maps the
 * whole cache at the start of the process. A path of a file (/Volumes/SystemRoot/...) is never in it. */
FL_CACHED const void *fl_cache_lookup(const void *cache, size_t length, const char *path) {
    const unsigned char *c = (const unsigned char *)cache; uint64_t base, at, count;   /* dyld_cache_format.h: dyld_cache_header */
    if (!c || !path || length < 0x1d0 || memcmp(c, "dyld_v1", 7)) return NULL;
    memcpy(&base, c + 0xe0, 8); memcpy(&at, c + 0x88, 8); memcpy(&count, c + 0x90, 8);   /* sharedRegionStart, imagesText */
    if (at > length || count > (length - at) / 32) return NULL;
    for (uint64_t i = 0; i < count; i++) {
        uint64_t load; uint32_t name; const unsigned char *e = c + at + 32 * i;
        memcpy(&load, e + 16, 8); memcpy(&name, e + 28, 4);
        if (name >= length || load < base || load - base >= length) return NULL;
        if (!strncmp((const char *)c + name, path, length - name)) return c + (load - base);
    }
    return NULL;
}
/* the rows for the framework that PATH names, when this process has it from the cache only; NULL: look at the file */
FL_CACHED const struct fl_cached_image *fl_cached_path(const char *path) {
    size_t length = 0; const void *cache = _dyld_get_shared_cache_range(&length);
    const struct fl_cached_image *image = fl_cached_image_at(fl_cache_lookup(cache, length, path));
    return image && !strcmp(image->install, path) ? image : NULL;
}
#endif
