#import "host_scene.h"
#import "cv_client_settings_consumer.h"
#import <objc/runtime.h>
#include <CommonCrypto/CommonDigest.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <unistd.h>
#include <string.h>
#include <math.h>
#include <errno.h>
#include <stdint.h>
#include <time.h>

/* Declaration encodings and block schemas are retained in *-metadata.json.
 * +interface sets server=FBSWorkspaceServiceClientInterface (host methods),
 * client=FBSWorkspaceServiceServerInterface (app methods). BS chooses the
 * local side from the connection type: this is an ACCEPTED server connection.
 * Do NOT invert it: invertedInterface is for the library's peer-client path.
 * No direct-method IMP or raw address is invoked. */
@interface NSObject (CVPinnedHostAPI)
+ (id)interface;
+ (id)defaultContext;
+ (id)mainDisplay;
+ (id)specification;
+ (id)identityForIdentifier:(NSString *)identifier workspaceIdentifier:(NSString *)workspaceIdentifier;
+ (id)parametersForSpecification:(id)specification;
- (void)setSettings:(id)settings;
- (void)setDisplayConfiguration:(id)configuration;
- (void)setFrame:(CGRect)frame;
- (void)setForeground:(BOOL)foreground;
- (void)setOccluded:(BOOL)occluded;
+ (id)currentContext;
+ (id)queueWithName:(NSString *)name;
- (void)performAfter:(double)seconds withBlock:(void (^)(void))block;
- (id)remoteProcess;
- (id)auditToken;
- (audit_token_t)realToken;
- (id)remoteTarget;
- (void)configureConnection:(void (^)(id configuration))block;
- (void)setInterface:(id)interface;
- (void)setInterfaceTarget:(id)target;
- (void)setQueue:(id)queue;
- (void)setInvalidationHandler:(void (^)(id connection))block;
- (void)setInterruptionHandler:(void (^)(id connection))block;
- (void)setMessageHandler:(void (^)(id invalidatable, id message))block;
- (void)invalidate;
- (BOOL)isValid;
- (id)specification;
- (id)settings;
- (id)clientSettings;
- (id)displayConfiguration;
- (CGRect)frame;
- (CGRect)bounds;
- (CGSize)pixelSize;
- (CGFloat)scale;
- (BOOL)isForeground;
- (BOOL)isOccluded;
- (id)identifier;
- (id)internalWorkspaceIdentifier;
- (id)hardwareIdentifier;
- (id)stringRepresentation;
- (id)layers;
- (BOOL)isCAContextLayer;
- (BOOL)isKeyboardLayer;
+ (id)tokenWithHostEndpoint:(id)endpoint workspace:(id)workspace identifier:(id)identifier;
@end
@protocol CVPinnedDisplayScale
- (CGFloat)scale;
@end

@protocol CVPinnedSceneReceiver
- (oneway void)createSceneWithIdentity:(id)identity parameters:(id)parameters
                    transitionContext:(nullable id)context
                           completion:(void (^)(NSError * _Nullable))completion;
@end

/* Pinned FBSSceneLayer plain getters (FrontBoardServices a24a988d), typed so
 * no NSObject-wide selector collides with SDK declarations. */
@protocol CVPinnedSceneLayerMetadata
- (long long)type;
- (long long)alignment;
- (BOOL)isCAContextLayer;
- (BOOL)isKeyboardLayer;
- (unsigned int)contextID;
- (unsigned long long)renderID;
- (double)level;
@end

/* Typed inbound BS message seam. Every selector below is called only on a
 * receiver whose class resolves it to the pinned genuine IMP (CVAdapterPins). */
@protocol CVPinnedIncomingMessage
- (BOOL)expectsReply;
- (nullable id)createReply;
- (BOOL)send;
- (void)invalidate;
- (BOOL)containsValueForKey:(NSString *)key;
- (nullable id)decodeStringForKey:(NSString *)key;
- (nullable id)decodeObjectOfClass:(Class)cls forKey:(NSString *)key;
- (nullable id)decodeCollectionOfClass:(Class)cls containingClass:(Class)contained forKey:(NSString *)key;
- (nullable id)decodeDictionaryOfClass:(Class)cls forKey:(NSString *)key;
- (void)encodeObject:(nullable id)object forKey:(NSString *)key;
- (nullable id)_finishCoding;
@end
@protocol CVPinnedServiceInterface
- (nullable id)server;
@end
@protocol CVPinnedObjCProtocol
- (nullable id)methodForSelector:(SEL)selector;
@end
@protocol CVPinnedObjCMethod
- (nullable NSArray *)arguments;
@end
@protocol CVPinnedObjCValue
- (long long)argumentIndex;
- (char)type;
- (nullable Class)objectClass;
- (nullable NSArray *)objectContainedClasses;
- (BOOL)isObjectNonnull;
- (BOOL)isXPCObject;
- (BOOL)isBlock;
- (nullable NSArray *)blockArguments;
@end

_Static_assert(sizeof(audit_token_t)==32, "full eight-word kernel token");
/* Opt-in first-frame attempts: Off unless a consumer is installed. Only a later
 * VALID diff can re-attempt, and only after EAGAIN/ENODATA, within this bound. */
enum { CVFirstFrameOff, CVFirstFramePending, CVFirstFrameInFlight, CVFirstFrameCopied, CVFirstFrameEnded };
#define CV_FIRST_FRAME_MAX_ATTEMPTS 4
#define CV_FIRST_FRAME_MAX_LAYERS 8
/* Later diagnostic samples, seconds after the first successful copy. */
static const uint64_t CVLaterFrameOffsets[]={300,420,540};
#define CV_LATER_FRAME_SAMPLES (sizeof(CVLaterFrameOffsets)/sizeof(*CVLaterFrameOffsets))
#define CV_FOLLOW_SHAPE_RECORDS 8
/* Whole metadata arrays are admitted or explicitly refused, never truncated.
 * Leave 4 KiB for the clock/bridge envelopes within the 64 KiB follow record. */
#define CV_FOLLOW_METADATA_BYTES (60u * 1024u)
static uint64_t hostNowNS(void) {
    struct timespec ts; clock_gettime(CLOCK_MONOTONIC,&ts);
    return (uint64_t)ts.tv_sec*1000000000ull+(uint64_t)ts.tv_nsec;
}
static NSString *firstFrameStateName(int state) {
    switch (state) {
    case CVFirstFramePending: return @"pending";
    case CVFirstFrameInFlight: return @"in-flight";
    case CVFirstFrameCopied: return @"copied";
    case CVFirstFrameEnded: return @"ended";
    default: return @"off";
    }
}
static NSError *fail(NSInteger code, NSString *reason) {
    return [NSError errorWithDomain:@"org.ios-linux-lab.FrontBoardHostScene"
        code:code userInfo:@{NSLocalizedDescriptionKey:reason}];
}
/* Whole signature comparison includes argument count/ABI, not only return type.
 * Qualifiers do not change register layout. Private protocols are checked
 * byte-for-byte separately, including their oneway/byref qualifiers. */
static const char *unqualified(const char *type) {
    while (*type && strchr("rnNoORV", *type)) ++type;
    return type;
}
static BOOL signature(id object, SEL selector, const char *types) {
    if (!object || ![object respondsToSelector:selector]) return NO;
    NSMethodSignature *actual=[object methodSignatureForSelector:selector];
    NSMethodSignature *wanted=[NSMethodSignature signatureWithObjCTypes:types];
    if (!actual || actual.numberOfArguments!=wanted.numberOfArguments ||
        strcmp(unqualified(actual.methodReturnType),unqualified(wanted.methodReturnType))) return NO;
    for (NSUInteger i=0;i<actual.numberOfArguments;i++)
        if (strcmp(unqualified([actual getArgumentTypeAtIndex:i]),
                   unqualified([wanted getArgumentTypeAtIndex:i]))) return NO;
    return YES;
}
static BOOL pinnedImage(const char *className, NSString *expected) {
    Class cls=objc_getClass(className); Dl_info info={0};
    if (!cls || !dladdr((__bridge const void *)cls,&info) || !info.dli_fname) return NO;
    int fd=open(info.dli_fname,O_RDONLY);
    if (fd<0 && info.dli_fname[0]=='/') {
        NSString *mapped=[@"/Volumes/SystemRoot" stringByAppendingString:@(info.dli_fname)];
        fd=open(mapped.UTF8String,O_RDONLY);
    }
    if (fd<0) return NO;
    CC_SHA256_CTX ctx; CC_SHA256_Init(&ctx);
    unsigned char buffer[65536],digest[CC_SHA256_DIGEST_LENGTH]; ssize_t n;
    while ((n=read(fd,buffer,sizeof(buffer)))>0) CC_SHA256_Update(&ctx,buffer,(CC_LONG)n);
    close(fd); if (n<0) return NO;
    CC_SHA256_Final(digest,&ctx); NSMutableString *hex=[NSMutableString string];
    for (unsigned i=0;i<sizeof(digest);i++) [hex appendFormat:@"%02x",digest[i]];
    return [hex isEqualToString:expected];
}
static BOOL methodOrigin(const char *name, SEL selector, BOOL classMethod, uintptr_t offset) {
    Class cls=objc_getClass(name); Dl_info methodInfo={0}, classInfo={0};
    Method method=classMethod ? class_getClassMethod(cls,selector) : class_getInstanceMethod(cls,selector);
    IMP implementation=method ? method_getImplementation(method) : NULL;
    return implementation && dladdr((const void *)implementation,&methodInfo) &&
        dladdr((__bridge const void *)cls,&classInfo) && methodInfo.dli_fbase==classInfo.dli_fbase &&
        (uintptr_t)implementation-(uintptr_t)methodInfo.dli_fbase==offset;
}
static BOOL protocolsMatch(void) {
    const char *protocols[]={"FBSWorkspaceServiceClientInterface","FBSWorkspaceServiceServerInterface"};
    const char *selectors[][9]={
        {"handshakeWithRemnants:","workspaceID:sendActions:completion:",
         "createSceneWithOptions:completion:","requestSceneWithOptions:completion:",
         "sceneID:didUpdateClientSettingsWithDiff:transitionContext:completion:",
         "sceneID:didReceiveActions:forExtension:","sceneID:handleInvocation:completion:",
         "sceneID:sendMessage:withResponse:","sceneID:invalidateWithContext:clientError:"},
        {"createSceneWithIdentity:parameters:transitionContext:completion:",
         "reconnectSceneWithIdentity:parameters:transitionContext:completion:",
         "sceneID:updateWithSettingsDiff:transitionContext:completion:",
         "sceneID:destroyWithTransitionContext:completion:","sendActions:completion:",
         "sceneID:sendActions:toExtension:completion:","sceneID:sendMessage:completion:",
         "sceneID:handleInvocation:completion:","willTerminateWithTransitionContext:"}};
    const char *types[][9]={
        {"Vv24@0:8@16","Vv40@0:8@16@24@?32","Vv32@0:8@16@?24",
         "Vv32@0:8@16@?24","RVv48@0:8@16@24@32@?40","Vv40@0:8@16@24@32",
         "Vv40@0:8@16@24@?32","Vv40@0:8@16@24@?32","Vv40@0:8@16@24@32"},
        {"Vv48@0:8@16@24@32@?40","Vv48@0:8@16@24@32@?40",
         "Vv48@0:8@16@24@32@?40","Vv40@0:8@16@24@?32","Vv32@0:8@16@?24",
         "Vv48@0:8@16@24@32@?40","Vv40@0:8@16@24@?32",
         "Vv40@0:8@16@24@?32","Vv24@0:8@16"}};
    for (unsigned p=0;p<2;p++) {
        Protocol *proto=objc_getProtocol(protocols[p]);
        if (!proto) return NO;
        for (unsigned i=0;i<9;i++) {
            struct objc_method_description m=protocol_getMethodDescription(proto,sel_registerName(selectors[p][i]),YES,YES);
            if (!m.types || strcmp(m.types,types[p][i])) return NO;
        }
    }
    Protocol *settings=objc_getProtocol("FBSSceneSettings");
    const char *ss[]={"setDisplayConfiguration:","setFrame:","setForeground:","setOccluded:"};
    const char *st[]={"v24@0:8@16","v48@0:8{CGRect={CGPoint=dd}{CGSize=dd}}16","v20@0:8B16","v20@0:8B16"};
    if (!settings) return NO;
    for(unsigned i=0;i<4;i++) {
        struct objc_method_description m=protocol_getMethodDescription(settings,sel_registerName(ss[i]),YES,YES);
        if (!m.types || strcmp(m.types,st[i])) return NO;
    }
    return YES;
}
static NSData *peerAudit(id connection) {
    if (!signature(connection,@selector(remoteProcess),"@16@0:8")) return nil;
    id process=[connection remoteProcess];
    if (![process isKindOfClass:NSClassFromString(@"BSProcessHandle")] ||
        !signature(process,@selector(auditToken),"@16@0:8")) return nil;
    id audit=[process auditToken];
    if (![audit isKindOfClass:NSClassFromString(@"BSAuditToken")] ||
        !signature(audit,@selector(realToken),"{?=[8I]}16@0:8")) return nil;
    audit_token_t token=[audit realToken];
    return [NSData dataWithBytes:&token length:sizeof(token)];
}

/* Inbound message adapter ABI. Each owner is checked in its pinned image via an
 * anchor class already hash-pinned at init: BoardServices 2ab610ba
 * (BSServiceConnection) and BaseBoard e4c4e2f5 (BSAuditToken). Offsets/types are
 * from demoapp-bs-diff-completion-sol metadata. No direct IMP call is made. */
typedef struct { const char *owner, *selector, *types, *anchor; uintptr_t offset; } CVPinnedMethod;
static const CVPinnedMethod CVAdapterPins[]={
    {"_BSServiceConnectionConfiguration","setMessageHandler:","v24@0:8@?16","BSServiceConnection",0x14eac},
    {"BSServiceInterface","server","@16@0:8","BSServiceConnection",0x2fa48},
    {"BSXPCServiceConnectionMessage","expectsReply","B16@0:8","BSServiceConnection",0x4adb0},
    {"BSXPCServiceConnectionMessage","createReply","@16@0:8","BSServiceConnection",0x4adcc},
    {"BSXPCServiceConnectionMessage","send","B16@0:8","BSServiceConnection",0x49c30},
    {"BSXPCServiceConnectionMessage","invalidate","v16@0:8","BSServiceConnection",0x4afe4},
    {"BSXPCCoder","containsValueForKey:","B24@0:8@16","BSAuditToken",0x8c88c},
    {"BSXPCCoder","decodeStringForKey:","@24@0:8@16","BSAuditToken",0x8ccb8},
    {"BSXPCCoder","decodeObjectOfClass:forKey:","@32@0:8#16@24","BSAuditToken",0x8c9ec},
    {"BSXPCCoder","decodeCollectionOfClass:containingClass:forKey:","@40@0:8#16#24@32","BSAuditToken",0x8cc28},
    {"BSXPCCoder","decodeDictionaryOfClass:forKey:","@32@0:8#16@24","BSAuditToken",0x8cc30},
    {"BSXPCCoder","encodeObject:forKey:","v32@0:8@16@24","BSAuditToken",0x8b79c},
    {"BSXPCCoder","_finishCoding","@16@0:8","BSAuditToken",0x8efbc},
    {"BSObjCProtocol","methodForSelector:","@24@0:8:16","BSAuditToken",0x294c0},
    {"BSObjCMethod","arguments","@16@0:8","BSAuditToken",0x27f18},
    {"BSObjCValue","argumentIndex","q16@0:8","BSAuditToken",0x2c1b8},
    {"BSObjCValue","type","c16@0:8","BSAuditToken",0x255b8},
    {"BSObjCValue","objectClass","#16@0:8","BSAuditToken",0x2c03c},
    {"BSObjCValue","objectContainedClasses","@16@0:8","BSAuditToken",0x2c084},
    {"BSObjCValue","isObjectNonnull","B16@0:8","BSAuditToken",0x2c1a8},
    {"BSObjCValue","isXPCObject","B16@0:8","BSAuditToken",0x2c0a8},
    {"BSObjCValue","isBlock","B16@0:8","BSAuditToken",0x2bf7c},
    {"BSObjCValue","blockArguments","@16@0:8","BSAuditToken",0x2bfa8},
};
#define CV_ADAPTER_PIN_COUNT (sizeof(CVAdapterPins)/sizeof(*CVAdapterPins))
static BOOL adapterPinsMatch(void) {
    for (size_t i=0;i<CV_ADAPTER_PIN_COUNT;i++) {
        const CVPinnedMethod *p=&CVAdapterPins[i];
        Class owner=objc_getClass(p->owner), anchor=objc_getClass(p->anchor);
        SEL selector=sel_registerName(p->selector); Dl_info ownerInfo={0}, anchorInfo={0};
        Method method=owner ? class_getInstanceMethod(owner,selector) : NULL;
        const char *types=method ? method_getTypeEncoding(method) : NULL;
        if (!types || strcmp(types,p->types) || !anchor ||
            !dladdr((__bridge const void *)owner,&ownerInfo) || !dladdr((__bridge const void *)anchor,&anchorInfo) ||
            ownerInfo.dli_fbase!=anchorInfo.dli_fbase || !methodOrigin(p->owner,selector,NO,p->offset)) return NO;
    }
    return YES;
}
/* The live receiver must be a kind of the pinned owner and resolve EVERY pinned
 * selector of that owner to the same genuine IMP (no override, no forwarding). */
static BOOL pinnedRole(id object, const char *owner) {
    Class cls=objc_getClass(owner); BOOL any=NO;
    if (!object || !cls || ![object isKindOfClass:cls]) return NO;
    for (size_t i=0;i<CV_ADAPTER_PIN_COUNT;i++) {
        if (strcmp(CVAdapterPins[i].owner,owner)) continue;
        SEL selector=sel_registerName(CVAdapterPins[i].selector);
        Method method=class_getInstanceMethod(cls,selector);
        if (!method || class_getMethodImplementation(object_getClass(object),selector)!=method_getImplementation(method)) return NO;
        any=YES;
    }
    return any;
}

/* Finite FBSWorkspaceServiceClientInterface (the accepted server side). concrete
 * = object arguments before the trailing completion block; replyArity = that
 * block's object arguments (0: no completion block, never a reply). */
typedef struct { const char *name; NSUInteger concrete, replyArity; } CVIncomingSpec;
enum { CVInHandshake, CVInWorkspaceActions, CVInCreateScene, CVInRequestScene, CVInSettingsDiff,
       CVInReceiveActions, CVInHandleInvocation, CVInSendMessage, CVInInvalidate, CVInCount };
static const CVIncomingSpec CVIncoming[CVInCount]={
    {"handshakeWithRemnants:",1,0},
    {"workspaceID:sendActions:completion:",2,1},
    {"createSceneWithOptions:completion:",1,1},
    {"requestSceneWithOptions:completion:",1,2},
    {"sceneID:didUpdateClientSettingsWithDiff:transitionContext:completion:",3,1},
    {"sceneID:didReceiveActions:forExtension:",3,0},
    {"sceneID:handleInvocation:completion:",2,2},
    {"sceneID:sendMessage:withResponse:",2,2},
    {"sceneID:invalidateWithContext:clientError:",3,0}};
/* Genuine BS wire keys (BoardServices 0x84c20 table): argument i -> @"i+1", i<=9. */
static NSString *argumentKey(NSUInteger index) {
    return index<=9 ? [NSString stringWithFormat:@"%lu",(unsigned long)index+1] : nil;
}
static BOOL objectValue(id value, NSUInteger index) {
    if (!pinnedRole(value,"BSObjCValue")) return NO;
    id<CVPinnedObjCValue> v=value; Class cls=[v objectClass]; Class connection=objc_getClass("BSXPCServiceConnection");
    if ([v argumentIndex]!=(long long)index || [v type]!='@' || [v isBlock] || [v isXPCObject] ||
        !cls || !connection || [cls isSubclassOfClass:connection]) return NO;
    NSArray *contained=[v objectContainedClasses];
    if (contained && ![contained isKindOfClass:[NSArray class]]) return NO;
    for (id element in contained) if (!object_isClass(element)) return NO;
    return !contained.count || ![cls isSubclassOfClass:[NSDictionary class]] || contained.count>=2;
}
/* Resolves the genuine server protocol schema once, before activation. Result:
 * selector name -> {index, arguments (BSObjCValue), error_key or NSNull}. */
static NSDictionary *incomingSchema(id interface, NSError **error) {
    @try {
        if (!pinnedRole(interface,"BSServiceInterface")) { if(error)*error=fail(EPROTO,@"Genuine BSServiceInterface ABI differs.");return nil; }
        id protocol=[(id<CVPinnedServiceInterface>)interface server];
        if (!pinnedRole(protocol,"BSObjCProtocol")) { if(error)*error=fail(EPROTO,@"Genuine server BSObjCProtocol ABI differs.");return nil; }
        NSMutableDictionary *schema=[NSMutableDictionary dictionary];
        for (unsigned i=0;i<CVInCount;i++) {
            const CVIncomingSpec *spec=&CVIncoming[i];
            id method=[(id<CVPinnedObjCProtocol>)protocol methodForSelector:sel_registerName(spec->name)];
            NSArray *arguments=pinnedRole(method,"BSObjCMethod") ? [(id<CVPinnedObjCMethod>)method arguments] : nil;
            NSUInteger total=spec->concrete+(spec->replyArity?1:0);
            if (![arguments isKindOfClass:[NSArray class]] || arguments.count!=total) {
                if(error)*error=fail(EPROTO,[NSString stringWithFormat:@"Server schema arity differs for %s.",spec->name]);return nil;
            }
            for (NSUInteger a=0;a<spec->concrete;a++) if (!objectValue(arguments[a],a)) {
                if(error)*error=fail(EPROTO,[NSString stringWithFormat:@"Server argument %lu schema differs for %s.",(unsigned long)a,spec->name]);return nil;
            }
            id errorKey=[NSNull null];
            if (spec->replyArity) {
                id<CVPinnedObjCValue> block=arguments.lastObject; NSArray *reply=nil;
                if (pinnedRole(block,"BSObjCValue") && [block isBlock] && [block argumentIndex]==(long long)spec->concrete)
                    reply=[block blockArguments];
                id<CVPinnedObjCValue> last=[reply isKindOfClass:[NSArray class]] && reply.count==spec->replyArity ? reply.lastObject : nil;
                BOOL valid=pinnedRole(last,"BSObjCValue") && [last type]=='@' && [last objectClass]==[NSError class] &&
                    [last argumentIndex]==(long long)(spec->replyArity-1);
                for (id value in reply) valid=valid && pinnedRole(value,"BSObjCValue");
                if (!valid) { if(error)*error=fail(EPROTO,[NSString stringWithFormat:@"Completion schema differs for %s.",spec->name]);return nil; }
                errorKey=argumentKey(spec->replyArity-1);
            }
            schema[@(spec->name)]=@{@"index":@(i),@"arguments":[arguments subarrayWithRange:NSMakeRange(0,spec->concrete)],@"error_key":errorKey};
        }
        return [schema copy];
    } @catch(NSException *exception) {
        if(error)*error=fail(EPROTO,[NSString stringWithFormat:@"Genuine server schema raised %@.",exception.name]);return nil;
    }
}
/* Mirrors +[BSXPCServiceConnectionProxy decodeArguments:...] (BS 0x75d0) for
 * object arguments: contained classes select object/dictionary/collection
 * decoding; a missing nonnull argument is malformed. Decoder exceptions propagate
 * to the adapter, which closes the owned connection. NSNull marks absent nil. */
static NSArray *decodeArguments(id<CVPinnedIncomingMessage> message, NSArray *values, NSError **error) {
    NSMutableArray *out=[NSMutableArray arrayWithCapacity:values.count];
    for (NSUInteger i=0;i<values.count;i++) {
        id<CVPinnedObjCValue> value=values[i]; NSString *key=argumentKey(i);
        Class cls=[value objectClass]; NSArray *contained=[value objectContainedClasses]; id object;
        if (!contained.count) object=[message decodeObjectOfClass:cls forKey:key];
        else if ([cls isSubclassOfClass:[NSDictionary class]]) object=[message decodeDictionaryOfClass:contained[1] forKey:key];
        else object=[message decodeCollectionOfClass:cls containingClass:contained.firstObject forKey:key];
        if ((!object && [value isObjectNonnull]) || (object && ![object isKindOfClass:cls])) {
            if(error)*error=fail(EPROTO,[NSString stringWithFormat:@"Argument %@ absent or not the schema class.",key]);return nil;
        }
        [out addObject:object ?: [NSNull null]];
    }
    return out;
}
static id argumentAt(NSArray *arguments, NSUInteger index) {
    id value=index<arguments.count ? arguments[index] : nil;
    return value==[NSNull null] ? nil : value;
}

@interface CVFrontBoardHostScene () {
    audit_token_t _child;
    NSData *_audit;
    id _display, _caDisplay, _uisDisplay, _lease, _identity, _parameters, _connection, _queue, _clientSettings;
    NSDictionary *_incoming;
    CVHostFirstFrameConsumer _firstFrameConsumer;
    NSUInteger _firstFrameAttempts;
    int _firstFrameState;
    CVSceneLayerRecord _firstFrameTuple; /* immutable after the first attempt */
    CVHostFirstFrameConsumer _laterFrameConsumer;
    uint64_t _firstCopyNS;         /* CLOCK_MONOTONIC at the first successful copy */
    NSUInteger _laterEpoch, _laterSamples, _laterDiffsApplied, _reservedEvents;
    BOOL _laterEnded, _laterInFlight;
    BOOL _followScene;            /* opt-in: retain every accepted diff, sample the latest */
    BOOL _followRenderEnded;      /* independent of live settings authority / _laterEnded */
    NSError *_followRenderError;
    NSUInteger _followLayerCount; /* actual count, even when whole metadata is refused */
    BOOL _followLayerCountKnown;
    NSUInteger _shapeEvents;      /* finite follow-scene shape records */
    NSString *_lastShape;
    CVHostResourceCheck _check;
    void (^_evidence)(NSDictionary *);
    NSString *_phase;
    NSUInteger _events, _calls;
    BOOL _handshake, _createSent, _closed, _diffObserved;
}
@end
@implementation CVFrontBoardHostScene
- (void)record:(NSDictionary *)record {
    void (^evidence)(NSDictionary *);NSMutableDictionary *r;
    @synchronized(self) {
        if (_events++>=48) return;
        r=[record mutableCopy];evidence=_evidence;
        [r addEntriesFromDictionary:@{@"scope":@"owned-child-frontboard-host-scene",
            @"phase":_phase ?: @"new",@"foreground_observed":@NO,@"presentation_observed":@NO,
            @"ui_passed":@NO,@"actual_input":@NO}];
    }
    if(evidence)evidence(r);
}
/* Later-frame evidence (at most three samples + one end record) bypasses the
 * per-host 48-event cap so busy diff traffic cannot silently drop it. */
- (void)recordReserved:(NSDictionary *)record {
    void (^evidence)(NSDictionary *);NSMutableDictionary *r;
    @synchronized(self) {
        if (_reservedEvents++>=CV_LATER_FRAME_SAMPLES+1) return;
        r=[record mutableCopy];evidence=_evidence;
        [r addEntriesFromDictionary:@{@"scope":@"owned-child-frontboard-host-scene",
            @"phase":_phase ?: @"new",@"foreground_observed":@NO,@"presentation_observed":@NO,
            @"ui_passed":@NO,@"actual_input":@NO,@"continuous_presentation":@NO}];
    }
    if(evidence)evidence(r);
}
/* Follow-scene shape evidence: at most CV_FOLLOW_SHAPE_RECORDS, outside both the
 * per-host cap and the later-sample reservation. */
- (void)recordShape:(NSDictionary *)record {
    void (^evidence)(NSDictionary *);NSMutableDictionary *r;
    @synchronized(self) {
        if (_shapeEvents++>=CV_FOLLOW_SHAPE_RECORDS) return;
        r=[record mutableCopy];evidence=_evidence;
        [r addEntriesFromDictionary:@{@"scope":@"owned-child-frontboard-host-scene",@"phase":_phase ?: @"new",
            @"foreground_observed":@NO,@"presentation_observed":@NO,@"ui_passed":@NO,@"actual_input":@NO}];
    }
    if(evidence)evidence(r);
}
- (instancetype)initWithOwnedChildAuditToken:(audit_token_t)child
                      displayConfiguration:(id)display resourceLease:(id)lease
                             resourceCheck:(CVHostResourceCheck)check
                                  evidence:(void (^)(NSDictionary *))evidence error:(NSError **)error {
    self=[super init]; if (!self) return nil;
    if (!child.val[5] || child.val[5]>INT32_MAX || !child.val[7] || !display || !lease || !check || !evidence) {
        if (error) *error=fail(EINVAL,@"Full independently captured child identity and live display-resource reservation required."); return nil;
    }
    /* Requires the owner's existing authenticated load sequence. Never dlopen
     * UIKitCore here: loading it has initialization side effects the owner owns. */
    if (!pinnedImage("BSServiceConnection",@"2ab610ba99967721484670e56439b251ab81a698c91986dcfb433cbe4a9a6260") ||
        !pinnedImage("FBSWorkspaceServiceSpecification",@"a24a988d18bb8b29db0bf6ddf61e1dfdd8893a91b46bdd13c4e68f3688404152") ||
        !pinnedImage("BSAuditToken",@"e4c4e2f5db9db66a2882114ae27fe0cb1dd330ff6eaaab03838a27160c1c35bc") ||
        !pinnedImage("UIApplicationSceneSettings",@"f5177ba651c3b539f77626b97f78473a6ea173a96349959b9e697ed322c03295") ||
        !pinnedImage("UISDisplayContext",@"a06f3f3e1d34bdfc48c962ff0142a08255b9367042ae9a331e84d19d19a7f24e") ||
        !pinnedImage("CADisplay",@"674b61f7dcdf75c4590b383ebcbf1d75a54d7f8ed726919732d44d37e8b9ec51") ||
        !methodOrigin("FBSWorkspaceServiceSpecification",@selector(interface),YES,0x41c24) ||
        !methodOrigin("BSServiceConnection",@selector(remoteProcess),NO,0x16850) ||
        !methodOrigin("BSServiceConnection",@selector(currentContext),YES,0x168d8) ||
        !methodOrigin("BSServiceConnection",@selector(configureConnection:),NO,0x16acc) ||
        !methodOrigin("BSServiceConnection",@selector(remoteTarget),NO,0x18d90) ||
        !methodOrigin("BSProcessHandle",@selector(auditToken),NO,0x545bc) ||
        !methodOrigin("BSAuditToken",@selector(realToken),NO,0x88be8) ||
        !protocolsMatch() || !adapterPinsMatch() || ![display isKindOfClass:NSClassFromString(@"FBSDisplayConfiguration")]) {
        if (error) *error=fail(EPROTO,@"Mapped framework pins or complete live FBS protocol ABI differ."); return nil;
    }
    Class uiDisplay=NSClassFromString(@"UISDisplayContext"), caDisplay=NSClassFromString(@"CADisplay");
    if (!signature(uiDisplay,@selector(defaultContext),"@16@0:8") ||
        !signature(caDisplay,@selector(mainDisplay),"@16@0:8")) {
        if(error)*error=fail(EPROTO,@"Genuine display-producer ABI unavailable.");return nil;
    }
    _uisDisplay=[uiDisplay defaultContext]; _caDisplay=[caDisplay mainDisplay];
    if (![_caDisplay isKindOfClass:caDisplay] || ![_uisDisplay isKindOfClass:uiDisplay] ||
        !signature(_uisDisplay,@selector(displayConfiguration),"@16@0:8") ||
        ![[_uisDisplay displayConfiguration] isEqual:display]) {
        if(error)*error=fail(ENODEV,@"Supplied configuration is not the genuine main CADisplay context.");return nil;
    }
    if (!signature(display,@selector(bounds),"{CGRect={CGPoint=dd}{CGSize=dd}}16@0:8") ||
        !signature(display,@selector(pixelSize),"{CGSize=dd}16@0:8") ||
        !signature(display,@selector(scale),"d16@0:8") ||
        !CGRectEqualToRect([display bounds],CGRectMake(0,0,320,640)) ||
        !CGSizeEqualToSize([display pixelSize],CGSizeMake(320,640)) || [(id<CVPinnedDisplayScale>)display scale]!=1.0) {
        if(error)*error=fail(ENOTSUP,@"Genuine main display must match owned 320x640 pixels at scale 1.");return nil;
    }
    _child=child; _audit=[NSData dataWithBytes:&child length:sizeof(child)];
    _display=display; _lease=lease; _check=[check copy]; _evidence=[evidence copy]; _phase=@"resource-bound";
    NSError *resourceError=nil;
    if (!_check(_lease,_child,_display,&resourceError)) {
        if(error)*error=resourceError ?: fail(ENODEV,@"No live owned display-resource reservation.");return nil;
    }
    return self;
}
- (BOOL)resources:(NSError **)error {
    if (_closed) { if(error)*error=fail(ECANCELED,@"Host lifetime ended.");return NO; }
    NSError *resourceError=nil;
    BOOL valid=_check(_lease,_child,_display,&resourceError);
    if (!valid && error) *error=resourceError ?: fail(ENODEV,@"No live owned display-resource reservation.");
    return valid;
}
- (BOOL)bindMinimalLegacySceneWithHostIdentifier:(NSString *)identifier error:(NSError **)error {
    @synchronized(self) {
        if (_connection || _identity) {
            if(error)*error=fail(EBUSY,@"One host-assigned scene identifier may be bound before connection configuration.");return NO;
        }
        if (![identifier isKindOfClass:[NSString class]]) {
            if(error)*error=fail(EINVAL,@"A host-assigned NSString scene identifier is required.");return NO;
        }
        if (!identifier.length || identifier.length>256) {
            if(error)*error=fail(EINVAL,@"A bounded host-assigned scene identifier is required.");return NO;
        }
        if (![self resources:error]) return NO;
        Class identities=NSClassFromString(@"FBSSceneIdentity");
        Class specifications=NSClassFromString(@"UIApplicationSceneSpecification");
        Class parameters=NSClassFromString(@"FBSMutableSceneParameters");
        if (!signature(identities,@selector(identityForIdentifier:workspaceIdentifier:),"@32@0:8@16@24") ||
            !signature(specifications,@selector(specification),"@16@0:8") ||
            !signature(parameters,@selector(parametersForSpecification:),"@24@0:8@16")) {
            if(error)*error=fail(EPROTO,@"Genuine identity/specification/parameter factory ABI unavailable.");return NO;
        }
        @try {
            /* Genuine FrontBoard names every scene identity's workspace: FBSceneWorkspace calls
             * identityForIdentifier:workspaceIdentifier: with its identifier, and legacy app scenes
             * belong to FBLegacySceneWorkspaceIdentifier = @"FBSceneManager" (23F77 FrontBoard
             * __DATA_CONST 0xb9c58). Without it the app's FBSWorkspaceScenesClientIdentifier
             * tokenWithIdentity: passes a nil workspace and FBSSceneIdentityToken asserts
             * (app-h84-N-DNS-20261101T023236Z-4dbc26, FrontBoardServices +0x7331c). */
            id identity=[identities identityForIdentifier:identifier workspaceIdentifier:@"FBSceneManager"];
            id spec=[specifications specification];
            id params=[parameters parametersForSpecification:spec];
            if (!signature(params,@selector(settings),"@16@0:8") ||
                !signature(params,@selector(setSettings:),"v24@0:8@16")) {
                if(error)*error=fail(EPROTO,@"Genuine mutable parameters did not supply the pinned settings ABI.");return NO;
            }
            id settings=[[params settings] mutableCopy];
            if (![settings isKindOfClass:NSClassFromString(@"UIMutableApplicationSceneSettings")] ||
                !signature(settings,@selector(setDisplayConfiguration:),"v24@0:8@16") ||
                !signature(settings,@selector(setFrame:),"v48@0:8{CGRect={CGPoint=dd}{CGSize=dd}}16") ||
                !signature(settings,@selector(setForeground:),"v20@0:8B16") ||
                !signature(settings,@selector(setOccluded:),"v20@0:8B16")) {
                if(error)*error=fail(EPROTO,@"Genuine mutable legacy settings forwarding ABI unavailable.");return NO;
            }
            /* These values are host state granted against the REAL retained
             * resource lease above. They are not UIApplication state writes.
             * No optional child-process object or launch action is fabricated. */
            [settings setDisplayConfiguration:_display];
            [settings setFrame:CGRectMake(0,0,320,640)];
            [settings setForeground:YES]; [settings setOccluded:NO];
            [params setSettings:settings];
            return [self bindInitialIdentity:identity parameters:[params copy] error:error];
        } @catch(NSException *exception) {
            if(error)*error=fail(EPROTO,[NSString stringWithFormat:@"Genuine minimal scene factory raised %@.",exception.name]);return NO;
        }
    }
}
- (BOOL)bindInitialIdentity:(id)identity parameters:(id)parameters error:(NSError **)error {
    @synchronized(self) {
        if (_connection || _identity) {
            if (error) *error=fail(EBUSY,@"Bind exactly once before connection configuration.");return NO;
        }
        if (![self resources:error]) return NO;
        Class immutable=NSClassFromString(@"FBSSceneParameters");
        if (![identity isKindOfClass:NSClassFromString(@"FBSSceneIdentity")] ||
            !signature(identity,@selector(isValid),"B16@0:8") || ![identity isValid] ||
            object_getClass(parameters)!=immutable ||
            !signature(parameters,@selector(specification),"@16@0:8") ||
            !signature(parameters,@selector(settings),"@16@0:8") ||
            !signature(parameters,@selector(clientSettings),"@16@0:8")) {
            if(error)*error=fail(EPROTO,@"A valid genuine identity and immutable FBSSceneParameters required.");return NO;
        }
        id spec=[parameters specification], settings=[parameters settings];
        if (object_getClass(spec)!=NSClassFromString(@"UIApplicationSceneSpecification") ||
            ![settings isKindOfClass:NSClassFromString(@"UIApplicationSceneSettings")] ||
            ![parameters clientSettings] ||
            !signature(settings,@selector(displayConfiguration),"@16@0:8") ||
            !signature(settings,@selector(frame),"{CGRect={CGPoint=dd}{CGSize=dd}}16@0:8") ||
            !signature(settings,@selector(isForeground),"B16@0:8") ||
            !signature(settings,@selector(isOccluded),"B16@0:8") ||
            ![[settings displayConfiguration] isEqual:_display] || ![settings isForeground] || [settings isOccluded] ||
            !CGRectEqualToRect([settings frame],CGRectMake(0,0,320,640))) {
            if(error)*error=fail(ENOTSUP,@"Legacy UIKit specification, real display, 320x640 foreground nonoccluded settings required.");return NO;
        }
        /* Identity is copied to freeze mutable subclasses. Settings are owned
         * by an immutable parameters instance. No state is inferred in the app. */
        _identity=[identity copy]; _parameters=[parameters copy];
        _clientSettings=[[parameters clientSettings] copy]; _phase=@"initial-scene-bound";
        [self record:@{@"event":@"host-record-bound",@"scene_delivered":@NO}];return YES;
    }
}
- (BOOL)configureAcceptedConnection:(id)connection error:(NSError **)error {
    @synchronized(self) {
        if (![self resources:error]) return NO;
        if (_connection || !_identity ||
            ![connection isKindOfClass:NSClassFromString(@"BSServiceConnection")] ||
            ![peerAudit(connection) isEqual:_audit] ||
            !signature(connection,@selector(configureConnection:),"v24@0:8@?16")) {
            if(error)*error=fail(EACCES,@"One authenticated child and complete resource-bound scene required.");return NO;
        }
        Class spec=NSClassFromString(@"FBSWorkspaceServiceSpecification"), queue=NSClassFromString(@"BSServiceDispatchQueue");
        if (!signature(spec,@selector(interface),"@16@0:8") ||
            !signature(queue,@selector(queueWithName:),"@24@0:8@16")) {
            if(error)*error=fail(EPROTO,@"Host interface/queue ABI differs.");return NO;
        }
        id interface=[spec interface]; _queue=[queue queueWithName:@"linux-owned-frontboard-host-scene"];
        if (!interface || !_queue) {if(error)*error=fail(EPROTO,@"Genuine interface/queue unavailable.");return NO;}
        NSDictionary *incoming=incomingSchema(interface,error);
        if (!incoming) return NO;
        __block BOOL configured=NO;
        __weak CVFrontBoardHostScene *weakSelf=self;
        [connection configureConnection:^(id configuration) {
            if (!signature(configuration,@selector(setInterface:),"v24@0:8@16") ||
                !signature(configuration,@selector(setInterfaceTarget:),"v24@0:8@16") ||
                !signature(configuration,@selector(setQueue:),"v24@0:8@16") ||
                !signature(configuration,@selector(setInvalidationHandler:),"v24@0:8@?16") ||
                !signature(configuration,@selector(setInterruptionHandler:),"v24@0:8@?16") ||
                !signature(configuration,@selector(setMessageHandler:),"v24@0:8@?16") ||
                !pinnedRole(configuration,"_BSServiceConnectionConfiguration")) return;
            /* Interface and queue still define the peer protocol and remoteTarget.
             * The message handler replaces default incoming dispatch (BS 0x20b8c)
             * for every enumerated submessage; the interface target is unreached. */
            [configuration setInterface:interface]; [configuration setInterfaceTarget:self];
            [configuration setQueue:self->_queue];
            [configuration setMessageHandler:^(id invalidatable, id message){(void)invalidatable;[weakSelf receiveIncomingMessage:message];}];
            [configuration setInvalidationHandler:^(id c){(void)c;[weakSelf invalidate];}];
            [configuration setInterruptionHandler:^(id c){(void)c;[weakSelf invalidate];}];
            configured=YES;
        }];
        if (!configured) {if(error)*error=fail(EPROTO,@"Configuration block not synchronous or wrong ABI.");return NO;}
        _connection=connection; _incoming=incoming; _phase=@"connection-configured";
        [self record:@{@"event":@"connection-configured",@"activation_owned_by_caller":@YES,@"typed_message_adapter":@YES}];return YES;
    }
}
- (NSError *)callError {
    Class cls=NSClassFromString(@"BSServiceConnection");
    if (_closed || !_connection || !signature(cls,@selector(currentContext),"@16@0:8") ||
        ![peerAudit([cls currentContext]) isEqual:_audit]) return fail(EACCES,@"Current genuine BS caller is not the owned child.");
    if (++_calls>64) {
        NSError *overflow=fail(EOVERFLOW,@"Finite per-child request bound exceeded.");
        /* The independently audited caller was checked above. No further diff
         * can be consumed past this bound, so retained settings cease to be a
         * current sampling authority even if the lease itself is still live. */
        if (_laterFrameConsumer && !_laterEnded)
            [self endLaterSampling:@"host-request-bound-exceeded" error:overflow];
        return overflow;
    }
    NSError *error=nil; if (![self resources:&error]) return error ?: fail(ENODEV,@"Owned display-resource reservation is no longer available.");
    return nil;
}
/* callError ran exactly once at message entry, in its own monitor section. If the
 * host closed before this section, report the same EACCES callError would. */
- (NSError *)liveCallError:(NSError *)callError {
    if (callError) return callError;
    return (_closed || !_connection) ? fail(EACCES,@"Current genuine BS caller is not the owned child.") : nil;
}
- (void)handshakeWithRemnants:(id)remnants callError:(NSError *)callError {
    id connection=nil,identity=nil,parameters=nil;
    @synchronized(self) {
        NSError *error=[self liveCallError:callError];
        if (!error && (_handshake || (remnants && (![remnants isKindOfClass:[NSSet class]] || [remnants count]))))
            error=fail(ENOTSUP,@"Fresh one-scene host accepts one empty/nil remnant handshake only.");
        if (error) { [self record:@{@"event":@"handshake-refused",@"error":error.localizedDescription}];[self invalidate];return; }
        _handshake=YES; _phase=@"workspace-handshake-received";
        [self record:@{@"event":@"handshake-received",@"remnants_empty":@YES,@"scene_delivered":@NO}];
        connection=_connection;identity=_identity;parameters=_parameters;
    }
    /* Genuine synchronous remote-target/oneway callouts can reenter. No host
     * or listener monitor spans these callouts. Current caller was validated
     * while still in the original BS invocation; resources recheck below. */
    if (!signature(connection,@selector(remoteTarget),"@16@0:8")) { [self invalidate];return; }
    id<CVPinnedSceneReceiver> remote=[connection remoteTarget];
    if (!remote) { [self record:@{@"event":@"create-refused",@"error":@"No genuine remote target."}];[self invalidate];return; }
    @synchronized(self) {
        NSError *error=nil;
        if (![self resources:&error]) { [self invalidate];return; }
        _createSent=YES; _phase=@"create-sent";
        [self record:@{@"event":@"host-create-callout-begin",@"scene_delivered":@NO}];
    }
    __weak CVFrontBoardHostScene *weakSelf=self;
    [remote createSceneWithIdentity:identity parameters:parameters transitionContext:nil completion:^(NSError *clientError) {
        CVFrontBoardHostScene *owner=weakSelf; if (!owner) return;
        @synchronized(owner) {
            if (owner->_closed) return;
            NSError *resourceError=nil; BOOL live=[owner resources:&resourceError];
            owner->_phase=(clientError || !live)?@"create-failed":@"client-create-completed";
            [owner record:@{@"event":@"client-create-completion",@"client_error":clientError.localizedDescription ?: [NSNull null],
                @"resource_live":@(live),@"resource_error":resourceError.localizedDescription ?: [NSNull null]}];
        }
    }];
    [self record:@{@"event":@"host-create-callout-returned",@"scene_delivered":@NO,
        @"scope_note":@"One-way secure-coder send returned; actual app creation requires client evidence."}];
}
/* All remaining incoming methods are genuine client-interface selectors. Their
 * refusal travels only as an actual reply when the received message has one. */
- (NSError *)unsupported:(SEL)selector callError:(NSError *)callError {
    NSError *error=[self liveCallError:callError] ?: fail(ENOTSUP,@"Operation unsupported by the finite legacy host.");
    [self record:@{@"event":@"operation-refused",@"selector":NSStringFromSelector(selector),@"error":error.localizedDescription}];return error;
}
/* The first-frame API needs ONE viewport CA layer; CVSceneLayerRecord carries
 * no kind. Read it from the same genuine retained settings: exactly one
 * FBSSceneLayer whose pinned type getter (FrontBoardServices a24a988d) says CA
 * context and not keyboard. The host scene frame is the display viewport
 * (0,0,320x640 at scale 1, enforced at bind). Called under the host monitor. */
- (NSError *)singleContextLayerError {
    if (!methodOrigin("FBSSceneLayer",@selector(isCAContextLayer),NO,0x4ea98) ||
        !methodOrigin("FBSSceneLayer",@selector(isKeyboardLayer),NO,0x4eaa8) ||
        !signature(_clientSettings,@selector(layers),"@16@0:8")) return fail(EPROTO,@"Pinned scene-layer kind ABI differs.");
    id layers=[_clientSettings layers];
    if (![layers isKindOfClass:[NSOrderedSet class]] || [layers count]!=1)
        return fail(ENOTSUP,@"First-frame scope is exactly one scene layer.");
    id layer=[layers firstObject];
    if (![layer isKindOfClass:NSClassFromString(@"FBSSceneLayer")] ||
        !signature(layer,@selector(isCAContextLayer),"B16@0:8") || !signature(layer,@selector(isKeyboardLayer),"B16@0:8"))
        return fail(EPROTO,@"Scene layer is not a pinned FBSSceneLayer.");
    if (![layer isCAContextLayer] || [layer isKeyboardLayer])
        return fail(ENOTSUP,@"First-frame scope is one non-keyboard CA-context layer.");
    return nil;
}
static BOOL sameLayerTuple(const CVSceneLayerRecord *a, const CVSceneLayerRecord *b) {
    /* Field comparison (struct padding is indeterminate). */
    return a->context_id==b->context_id && a->render_id==b->render_id && a->level==b->level;
}
- (BOOL)setFirstFrameConsumer:(CVHostFirstFrameConsumer)consumer error:(NSError **)error {
    @synchronized(self) {
        if (!consumer || _closed || _connection || _firstFrameConsumer) {
            if(error)*error=fail(EBUSY,@"Install one first-frame consumer before connection configuration.");return NO;
        }
        _firstFrameConsumer=[consumer copy]; _firstFrameState=CVFirstFramePending;
        [self record:@{@"event":@"first-frame-consumer-installed",@"max_attempts":@(CV_FIRST_FRAME_MAX_ATTEMPTS),
            @"max_layers":@(CV_FIRST_FRAME_MAX_LAYERS),@"attachment_supported":@NO}];
        return YES;
    }
}
- (NSError *)settingsDiffForIdentity:(id)identity diff:(id)diff callError:(NSError *)callError {
    NSError *e=nil; CVHostFirstFrameConsumer consumer=nil; audit_token_t child={{0}};
    CVSceneLayerRecord records[CV_FIRST_FRAME_MAX_LAYERS]; NSUInteger count=0, attempt=0;
    @synchronized(self) {
        e=[self liveCallError:callError];
        if (!e && (!_createSent || ![identity isKindOfClass:NSClassFromString(@"FBSSceneIdentity")] || ![identity isEqual:_identity]))
            e=fail(EACCES,@"Settings identity differs from the one host-assigned scene.");
        /* Without a consumer (_firstFrameState Off) this is the unchanged one-diff bound. */
        BOOL retry=_firstFrameState==CVFirstFramePending && _firstFrameAttempts>0;
        /* Opt-in later sampling keeps applying authenticated genuine diffs after
         * the first copy, so a sample always reads the latest actual settings. */
        BOOL later=_laterFrameConsumer && _firstFrameState==CVFirstFrameCopied && !_laterEnded;
        if (!e && _diffObserved && !retry && !later)e=fail(ENOTSUP,@"First-diff diagnostic bound reached; attachment remains unsupported.");
        if (!e && later) {
            id updated=_clientSettings; NSError *applyError=nil;
            if (CVClientSettingsApplyDiff(diff,&updated,&applyError)) {
                _clientSettings=updated; _laterDiffsApplied++;
                if (_followScene) [self recordShapeIfChanged];
                else {
                    CVSceneLayerRecord latest[CV_FIRST_FRAME_MAX_LAYERS]; NSUInteger latestCount=0;
                    NSError *shape=[self laterTuple:latest count:&latestCount];
                    if (shape) [self endLaterSampling:@"later-diff-changed-scene-layer" error:shape];
                }
            } else {
                e=applyError ?: fail(EPROTO,@"Later genuine diff did not apply.");
                [self endLaterSampling:@"later-diff-apply-failed" error:e];
            }
        } else if (!e) {
            _diffObserved=YES;
            /* ARC's writeback slot is autoreleasing. Never pass &_clientSettings. */
            id updated=_clientSettings;
            if (CVClientSettingsApplyDiff(diff,&updated,&e)) {
                _clientSettings=updated;
                NSArray *layers=CVClientSettingsReadLayers(_clientSettings,&e);
                [self record:@{@"event":@"client-settings-diff-applied",@"settings_retained":@YES,
                    @"layers":layers ?: [NSNull null],@"layer_read_error":e.localizedDescription ?: [NSNull null],
                    @"attachment_supported":@NO,@"presentation_observed":@NO}];
                if (!e && _firstFrameState==CVFirstFramePending) {
                    /* Event-driven only: this call is admitted by THIS accepted diff.
                     * A retry must carry the same immutable tuple; any change ends it. */
                    NSError *copyError=[self singleContextLayerError];
                    if (!copyError && (!CVClientSettingsCopyLayerRecords(_clientSettings,records,CV_FIRST_FRAME_MAX_LAYERS,&count,&copyError) || count!=1))
                        copyError=copyError ?: fail(ENOTSUP,@"First-frame scope is exactly one scene layer.");
                    if (!copyError && _firstFrameAttempts && !sameLayerTuple(&records[0],&_firstFrameTuple))
                        copyError=fail(ESTALE,@"Scene-layer tuple changed after a pending first frame; attempts end.");
                    if (!copyError) {
                        if (!_firstFrameAttempts) _firstFrameTuple=records[0];
                        consumer=_firstFrameConsumer; child=_child; attempt=++_firstFrameAttempts;
                        _firstFrameState=CVFirstFrameInFlight;
                    } else {
                        _firstFrameState=CVFirstFrameEnded;
                        [self record:@{@"event":@"first-frame-not-attempted",@"errno":@(copyError.code),
                            @"error":copyError.localizedDescription ?: [NSNull null]}];
                    }
                }
            }
        }
        if (!consumer) {
            if (!e)e=fail(ENOTSUP,@"Client settings retained; no real layer attachment/presentation consumer exists.");
            [self record:@{@"event":@"client-settings-resource-action-refused",@"errno":@(e.code),@"error":e.localizedDescription}];
            return e;
        }
    }
    /* Outside the monitor, like the handshake callouts: the consumer validates
     * the owner lease itself and copies at most once. Exceptions end attempts. */
    NSError *frameError=nil; BOOL copied=NO;
    @try { copied=consumer(records,count,child,&frameError); }
    @catch(NSException *exception) { copied=NO; frameError=fail(EPROTO,exception.name ?: @"NSException"); }
    @synchronized(self) {
        NSError *resourceError=nil;
        BOOL live=[self liveCallError:nil]==nil && [self resources:&resourceError];
        NSInteger code=copied ? 0 : (frameError.code ?: EPROTO);
        if (!live) _firstFrameState=CVFirstFrameEnded;
        else if (copied) { _firstFrameState=CVFirstFrameCopied; if (_laterFrameConsumer) [self scheduleLaterSamples]; }
        else if ((code==EAGAIN || code==ENODATA) && _firstFrameAttempts<CV_FIRST_FRAME_MAX_ATTEMPTS) _firstFrameState=CVFirstFramePending;
        else _firstFrameState=CVFirstFrameEnded;
        NSMutableArray *rows=[NSMutableArray arrayWithCapacity:count];
        for (NSUInteger i=0;i<count;i++) [rows addObject:@{@"ordinal":@(i),@"context":@(records[i].context_id),
            @"render_id":[NSString stringWithFormat:@"%llu",(unsigned long long)records[i].render_id],@"level":@(records[i].level)}];
        [self record:@{@"event":@"first-frame-attempt",@"attempt":@(attempt),@"layers":rows,@"copied":@(copied),
            @"frame_errno":@(code),@"frame_error":copied ? [NSNull null] : (frameError.localizedDescription ?: [NSNull null]),
            @"resource_live_after":@(live),@"resource_error":resourceError.localizedDescription ?: [NSNull null],
            @"state":firstFrameStateName(_firstFrameState),@"render_id_is_seed":@NO,@"context_ownership_proven":@NO,
            @"attachment_supported":@NO,@"presentation_observed":@NO}];
        /* The transport refusal is unchanged in kind: ENOTSUP, never an attachment ACK. */
        e=fail(ENOTSUP,copied && live ?
            @"One genuine frame copied to the owned display; scene attachment/presentation remain unsupported." :
            @"Client settings retained; no real layer attachment/presentation consumer exists.");
        [self record:@{@"event":@"client-settings-resource-action-refused",@"errno":@(e.code),@"error":e.localizedDescription}];
    }
    return e;
}
- (BOOL)setLaterFrameConsumer:(CVHostFirstFrameConsumer)consumer error:(NSError **)error {
    @synchronized(self) {
        if (!consumer || _closed || _connection || !_firstFrameConsumer || _laterFrameConsumer) {
            if(error)*error=fail(EBUSY,@"Install one later-frame consumer after the first-frame consumer, before connection configuration.");return NO;
        }
        _laterFrameConsumer=[consumer copy];
        [self record:@{@"event":@"later-frame-consumer-installed",@"offsets_after_first_copy_s":@[@300,@420,@540],
            @"max_samples":@(CV_LATER_FRAME_SAMPLES),@"attachment_supported":@NO}];
        return YES;
    }
}
/* Under the monitor. Latest retained genuine settings must still carry exactly
 * one CA-context layer with the first copy's full tuple. */
- (NSError *)laterTuple:(CVSceneLayerRecord *)records count:(NSUInteger *)count {
    NSError *error=[self singleContextLayerError];
    if (!error && (!CVClientSettingsCopyLayerRecords(_clientSettings,records,CV_FIRST_FRAME_MAX_LAYERS,count,&error) || *count!=1))
        error=error ?: fail(ENOTSUP,@"Later-frame scope is exactly one scene layer.");
    if (!error && !sameLayerTuple(&records[0],&_firstFrameTuple))
        error=fail(ESTALE,@"Scene-layer tuple changed since the first copy; later sampling ends.");
    return error;
}
- (void)endLaterSampling:(NSString *)reason error:(NSError *)error {
    if (_laterEnded) return;
    _laterEnded=YES; _laterEpoch++;
    [self recordReserved:@{@"event":@"later-frame-sampling-ended",@"reason":reason,
        @"errno":error ? @(error.code) : [NSNull null],@"error":error.localizedDescription ?: [NSNull null],
        @"samples_done":@(_laterSamples),@"later_diffs_applied":@(_laterDiffsApplied)}];
}
- (BOOL)enableFollowScene:(NSError **)error {
    @synchronized(self) {
        if (_closed || _connection || !_laterFrameConsumer || _followScene) {
            if(error)*error=fail(EBUSY,@"Enable follow-scene once, after the later consumer, before connection configuration.");return NO;
        }
        _followScene=YES;
        [self record:@{@"event":@"follow-scene-enabled",@"offsets_after_first_copy_s":@[@300,@420,@540],
            @"shape_records_max":@(CV_FOLLOW_SHAPE_RECORDS),@"attachment_supported":@NO}];
        return YES;
    }
}
/* One pinned plain getter of FBSSceneLayer (FrontBoardServices a24a988d) on this
 * actual element: base-class origin + identical resolved IMP + exact types. */
static BOOL layerGetter(id layer, SEL selector, const char *types, uintptr_t offset) {
    Class base=NSClassFromString(@"FBSSceneLayer");Method method=base ? class_getInstanceMethod(base,selector) : NULL;
    return method && [layer isKindOfClass:base] && signature(layer,selector,types) &&
        methodOrigin("FBSSceneLayer",selector,NO,offset) &&
        class_getMethodImplementation(object_getClass(layer),selector)==method_getImplementation(method);
}
/* Under the monitor: every retained layer in genuine order with its actual
 * class, raw type and raw alignment (NOT interpreted), kind flags and full IDs. */
- (NSArray *)layerMetadata:(NSError **)error {
    _followLayerCountKnown=NO; _followLayerCount=0;
    if (!signature(_clientSettings,@selector(layers),"@16@0:8")) { if(error)*error=fail(EPROTO,@"Client settings layers ABI differs.");return nil; }
    id layers=[_clientSettings layers];
    if (!layers) { _followLayerCountKnown=YES;return @[]; }
    if (![layers isKindOfClass:[NSOrderedSet class]]) { if(error)*error=fail(EPROTO,@"layers is not an ordered set.");return nil; }
    _followLayerCount=[layers count]; _followLayerCountKnown=YES;
    NSMutableArray *out=[NSMutableArray array];NSUInteger ordinal=0;
    for (id layer in layers) {
        if (!layerGetter(layer,@selector(type),"q16@0:8",0x4ea64) || !layerGetter(layer,@selector(alignment),"q16@0:8",0x4ea6c) ||
            !layerGetter(layer,@selector(isCAContextLayer),"B16@0:8",0x4ea98) || !layerGetter(layer,@selector(isKeyboardLayer),"B16@0:8",0x4eaa8) ||
            !layerGetter(layer,@selector(contextID),"I16@0:8",0x4ea54) || !layerGetter(layer,@selector(renderID),"Q16@0:8",0x4ea5c) ||
            !layerGetter(layer,@selector(level),"d16@0:8",0x4eaf0)) {
            if(error)*error=fail(EPROTO,@"Pinned FBSSceneLayer getter ABI differs.");return nil;
        }
        id<CVPinnedSceneLayerMetadata> typed=layer; double level=[typed level];
        [out addObject:@{@"ordinal":@(ordinal++),@"class":NSStringFromClass([layer class]),@"type_raw":@([typed type]),
            @"alignment_raw":@([typed alignment]),@"is_ca_context":@([typed isCAContextLayer]),@"is_keyboard":@([typed isKeyboardLayer]),
            @"context":@([typed contextID]),@"render_id":[NSString stringWithFormat:@"%llu",[typed renderID]],
            @"level":isfinite(level) ? @(level) : @"non-finite"}];
    }
    NSError *encodingError=nil;
    NSData *encoded=[NSJSONSerialization dataWithJSONObject:out options:NSJSONWritingSortedKeys error:&encodingError];
    if (!encoded || encoded.length>CV_FOLLOW_METADATA_BYTES) {
        if(error)*error=encodingError ?: fail(ENOSPC,@"Complete scene metadata exceeds the finite follow evidence bound; no shortened array recorded.");
        return nil;
    }
    return out;
}
/* Under the monitor, after an applied follow-mode diff: record the actual layer
 * set when it differs from the last recorded one. EPROTO (pinned ABI) ends. */
- (void)recordShapeIfChanged {
    NSError *error=nil; NSArray *meta=[self layerMetadata:&error];
    if (!meta) {
        if(error.code==EPROTO) [self endLaterSampling:@"follow-layer-metadata-abi" error:error];
        else { _followRenderEnded=YES; _followRenderError=error; }
        [self recordShape:@{@"event":@"follow-scene-shape",@"count":_followLayerCountKnown ? @(_followLayerCount) : [NSNull null],@"layers":[NSNull null],
            @"metadata_complete":@NO,@"errno":@(error.code),@"error":error.localizedDescription ?: [NSNull null]}];
        return;
    }
    NSData *json=[NSJSONSerialization dataWithJSONObject:meta options:NSJSONWritingSortedKeys error:nil];
    NSString *shape=json ? [[NSString alloc] initWithData:json encoding:NSUTF8StringEncoding] : @"?";
    if ([shape isEqualToString:_lastShape]) return;
    _lastShape=shape;
    [self recordShape:@{@"event":@"follow-scene-shape",@"later_diffs_applied":@(_laterDiffsApplied),
        @"count":@(_followLayerCount),@"layers":meta,@"metadata_complete":@YES,@"alignment_interpreted":@NO}];
}
/* Under the monitor: the latest genuine target. 0 layers -> ENODATA, any shape
 * other than one non-keyboard level-0 CA-context layer -> ENOTSUP (nothing filtered). */
- (NSError *)followTarget:(CVSceneLayerRecord *)records count:(NSUInteger *)count metadata:(NSArray **)meta {
    NSError *error=nil; *count=0; *meta=[self layerMetadata:&error];
    if (!*meta) return error;
    if (!(*meta).count) return fail(ENODATA,@"no-current-layer: latest genuine settings carry no scene layer.");
    error=[self singleContextLayerError];
    if (error) return error.code==EPROTO ? error : fail(ENOTSUP,@"Latest genuine scene shape is not one non-keyboard CA-context layer; no copy.");
    if (!CVClientSettingsCopyLayerRecords(_clientSettings,records,CV_FIRST_FRAME_MAX_LAYERS,count,&error) || *count!=1)
        return error ?: fail(ENOTSUP,@"Latest genuine scene shape is not exactly one layer; no copy.");
    /* Level 0 exactly, as the ctl41 genuine target; type_raw is recorded, never interpreted. */
    if (records[0].level!=0.0) { *count=0;return fail(ENOTSUP,@"Latest genuine CA-context layer is not at level 0; no copy."); }
    return nil;
}
/* Under the monitor, once, at first success. The genuine BS queue owns
 * both accepted diff application and the entire later sample callout. Pinned
 * performAfter enqueues on that SAME serial queue; no independent render queue
 * can race a newly accepted scene change. The monitor is released for rendering. */
- (void)scheduleLaterSamples {
    if (![_queue isKindOfClass:NSClassFromString(@"BSServiceDispatchQueue")] ||
        !signature(_queue,@selector(performAfter:withBlock:),"v32@0:8d16@?24") ||
        !methodOrigin(class_getName(object_getClass(_queue)),@selector(performAfter:withBlock:),NO,0x2ab6c)) {
        [self endLaterSampling:@"same-BS-queue-timer-ABI-differs" error:fail(EPROTO,@"Need genuine serial BS performAfter.")];return;
    }
    _firstCopyNS=hostNowNS();
    NSUInteger epoch=_laterEpoch; id queue=_queue;
    __weak CVFrontBoardHostScene *weakSelf=self;
    for (NSUInteger i=0;i<CV_LATER_FRAME_SAMPLES;i++)
        [queue performAfter:(double)CVLaterFrameOffsets[i] withBlock:^{[weakSelf laterSample:i epoch:epoch];}];
}
/* Owned clock sample of the latest previously accepted genuine settings. Not an
 * incoming message: callError/currentContext are not consulted or forged; the
 * host's own resource lease check and the bridge's lease/audit checks apply. */
- (void)laterSample:(NSUInteger)index epoch:(NSUInteger)epoch {
    if (_followScene) { [self followSample:index epoch:epoch];return; }
    CVHostFirstFrameConsumer consumer=nil; audit_token_t child={{0}};
    CVSceneLayerRecord records[CV_FIRST_FRAME_MAX_LAYERS]; NSUInteger count=0, sample=0;
    uint64_t fired=hostNowNS(), firstCopy=0;
    const char *queueLabel=dispatch_queue_get_label(DISPATCH_CURRENT_QUEUE_LABEL);
    @synchronized(self) {
        if (_closed || _laterEnded || epoch!=_laterEpoch || !_laterFrameConsumer || _laterInFlight ||
            _laterSamples>=CV_LATER_FRAME_SAMPLES) return;
        /* Host-local lifetime/immutable metadata only here. Genuine CADisplay,
         * UIS and live independent child/resource validation are performed by
         * the bridge BEFORE/AFTER rendering, inside its ONE kernel watchdog. */
        if (!_connection || _firstFrameState!=CVFirstFrameCopied || _calls>64) {
            [self endLaterSampling:@"host-authority-retired" error:fail(ECANCELED,@"Host sampling authority retired.")];return;
        }
        NSError *error=[self laterTuple:records count:&count];
        if (error) { [self endLaterSampling:@"latest-settings-changed-scene-layer" error:error];return; }
        consumer=_laterFrameConsumer; child=_child; sample=++_laterSamples; _laterInFlight=YES; firstCopy=_firstCopyNS;
    }
    NSError *frameError=nil; BOOL copied=NO;
    @try { copied=consumer(records,count,child,&frameError); }
    @catch(NSException *exception) { copied=NO; frameError=fail(EPROTO,exception.name ?: @"NSException"); }
    @synchronized(self) {
        _laterInFlight=NO;
        NSError *resourceError=nil;
        BOOL live=!_closed && _connection && !_laterEnded && epoch==_laterEpoch && _calls<=64;
        CVSceneLayerRecord latest[CV_FIRST_FRAME_MAX_LAYERS];NSUInteger latestCount=0;
        if(live) {
            resourceError=[self laterTuple:latest count:&latestCount];
            live=!resourceError && latestCount==count && sameLayerTuple(&latest[0],&records[0]);
        }
        if(!live && !resourceError)resourceError=fail(ESTALE,@"Host epoch/scene changed during sample; no frame credit.");
        BOOL credited=copied && live;
        NSInteger code=!live ? resourceError.code : (copied ? 0 : (frameError.code ?: EPROTO));
        BOOL ends=!live || (!copied && code!=EAGAIN && code!=ENODATA);
        if (ends) { _laterEnded=YES; _laterEpoch++; }
        [self recordReserved:@{@"event":@"later-frame-sample",@"sample":@(sample),
            @"queue":queueLabel ? @(queueLabel) : [NSNull null],
            @"scheduled_offset_s":@(CVLaterFrameOffsets[index]),@"fired_offset_ms":@((fired-firstCopy)/1000000ull),
            @"layers":@[@{@"ordinal":@0,@"context":@(records[0].context_id),
                @"render_id":[NSString stringWithFormat:@"%llu",(unsigned long long)records[0].render_id],@"level":@(records[0].level)}],
            @"copied":@(credited),@"copy_completed_before_host_recheck":@(copied),@"frame_errno":@(code),
            @"frame_error":credited ? [NSNull null] : (resourceError.localizedDescription ?: frameError.localizedDescription ?: [NSNull null]),
            @"resource_live_after":@(live),@"resource_error":resourceError.localizedDescription ?: [NSNull null],
            @"sampling_ended":@(ends),@"later_diffs_applied":@(_laterDiffsApplied),
            @"render_id_is_seed":@NO,@"context_ownership_proven":@NO,@"attachment_supported":@NO}];
    }
}
/* Follow-scene clock: same queue/epoch/guards as laterSample, but it reads the
 * LATEST actual records each time. Every clock consumes one of the three
 * samples whether or not it renders; there are no retries. */
- (void)followSample:(NSUInteger)index epoch:(NSUInteger)epoch {
    CVHostFirstFrameConsumer consumer=nil; audit_token_t child={{0}};
    CVSceneLayerRecord records[CV_FIRST_FRAME_MAX_LAYERS]; NSUInteger count=0; __block NSUInteger sample=0;
    uint64_t fired=hostNowNS(); __block uint64_t firstCopy=0; NSArray *meta=nil;
    const char *queueLabel=dispatch_queue_get_label(DISPATCH_CURRENT_QUEUE_LABEL);
    NSDictionary *(^row)(NSArray *)=^NSDictionary *(NSArray *layers){
        return @{@"event":@"later-frame-sample",@"mode":@"follow-scene",@"sample":@(sample),
            @"queue":queueLabel ? @(queueLabel) : [NSNull null],@"scheduled_offset_s":@(CVLaterFrameOffsets[index]),
            @"fired_offset_ms":@((fired-firstCopy)/1000000ull),@"layers":layers ?: [NSNull null],
            @"count":layers ? @(layers.count) : (self->_followLayerCountKnown ? @(self->_followLayerCount) : [NSNull null]),@"metadata_complete":@(layers!=nil),
            @"render_lane_retired":@(self->_followRenderEnded),
            @"later_diffs_applied":@(self->_laterDiffsApplied),@"alignment_interpreted":@NO,
            @"render_id_is_seed":@NO,@"context_ownership_proven":@NO,@"attachment_supported":@NO};
    };
    @synchronized(self) {
        if (_closed || _laterEnded || epoch!=_laterEpoch || !_laterFrameConsumer || _laterInFlight ||
            _laterSamples>=CV_LATER_FRAME_SAMPLES) return;
        if (!_connection || _firstFrameState!=CVFirstFrameCopied || _calls>64) {
            [self endLaterSampling:@"host-authority-retired" error:fail(ECANCELED,@"Host sampling authority retired.")];return;
        }
        sample=++_laterSamples; firstCopy=_firstCopyNS;
        NSError *shape=[self followTarget:records count:&count metadata:&meta];
        if (shape || _followRenderEnded) {
            BOOL ends=shape.code==EPROTO;
            if (ends) { _laterEnded=YES; _laterEpoch++; }
            if (shape && !meta && !ends) { _followRenderEnded=YES; _followRenderError=shape; }
            NSError *reason=shape ?: _followRenderError ?: fail(ESTALE,@"Current-scene render lane already retired; live FBS retention continues.");
            NSMutableDictionary *r=[row(meta) mutableCopy];
            [r addEntriesFromDictionary:@{@"consumer_called":@NO,@"copied":@NO,@"frame_errno":@(reason.code),
                @"frame_error":reason.localizedDescription ?: [NSNull null],@"sampling_ended":@(ends)}];
            [self recordReserved:r];return;
        }
        consumer=_laterFrameConsumer; child=_child; _laterInFlight=YES;
    }
    NSError *frameError=nil; BOOL copied=NO;
    @try { copied=consumer(records,count,child,&frameError); }
    @catch(NSException *exception) { copied=NO; frameError=fail(EPROTO,exception.name ?: @"NSException"); }
    @synchronized(self) {
        _laterInFlight=NO;
        BOOL authority=!_closed && _connection && !_laterEnded && epoch==_laterEpoch && _calls<=64;
        CVSceneLayerRecord latest[CV_FIRST_FRAME_MAX_LAYERS]; NSUInteger latestCount=0; NSArray *latestMeta=nil;
        NSError *after=authority ? [self followTarget:latest count:&latestCount metadata:&latestMeta] : nil;
        BOOL sameTarget=authority && !after && latestCount==1 && sameLayerTuple(&latest[0],&records[0]);
        BOOL credited=copied && sameTarget;
        NSInteger code=credited ? 0 : (!authority ? ECANCELED : (copied ? ESTALE : (frameError.code ?: EPROTO)));
        /* Only the module's explicit disposition permits another render call:
         * an ENODATA/EAGAIN from the copy lease can be fatal. Render retirement
         * never retires the independently live FBS settings authority or clocks. */
        BOOL retryable=!copied && [frameError.userInfo[@"current_scene_snapshot_retryable"] isEqual:@YES] &&
            [frameError.userInfo[@"current_scene_snapshot_lane_retired"] isEqual:@NO];
        if (!copied && !retryable) { _followRenderEnded=YES; _followRenderError=frameError ?: fail(EPROTO,@"Current-scene renderer failed without disposition."); }
        BOOL ends=!authority || after.code==EPROTO;
        if (ends) { _laterEnded=YES; _laterEpoch++; }
        NSMutableDictionary *r=[row(meta) mutableCopy];
        [r addEntriesFromDictionary:@{@"consumer_called":@YES,@"copied":@(credited),@"copy_completed_before_host_recheck":@(copied),
            @"frame_errno":@(code),@"frame_error":credited ? [NSNull null] :
                ((!sameTarget && copied) ? @"Latest target changed during the sample; no credit." : (frameError.localizedDescription ?: [NSNull null])),
            @"host_authority_after":@(authority),@"same_target_after":@(sameTarget),@"sampling_ended":@(ends)}];
        [self recordReserved:r];
    }
}
- (void)closeIncoming:(NSString *)reason selector:(id)name error:(NSError *)error {
    [self record:@{@"event":@"incoming-message-closed",@"reason":reason,
        @"selector":[name isKindOfClass:[NSString class]] ? name : [NSNull null],
        @"errno":error ? @(error.code) : [NSNull null],@"error":error.localizedDescription ?: [NSNull null]}];
    [self invalidate];
}
/* BS message handler: synchronous on the configured BS queue inside BS's
 * callout context (BS 0x20784), once per enumerated submessage. BS performs
 * batch sentinel accounting after return; the incoming message is never retained,
 * invalidated or answered here except through its own createReply. */
- (void)receiveIncomingMessage:(id)object {
    @try { [self dispatchIncomingMessage:object]; }
    @catch(NSException *exception) { [self closeIncoming:@"exception" selector:nil error:fail(EPROTO,exception.name ?: @"NSException")]; }
}
- (void)dispatchIncomingMessage:(id)object {
    if (!pinnedRole(object,"BSXPCServiceConnectionMessage") || !pinnedRole(object,"BSXPCCoder")) {
        [self closeIncoming:@"message-abi" selector:nil error:nil];return;
    }
    id<CVPinnedIncomingMessage> message=object;
    BOOL replyBearing=[message expectsReply];
    NSError *callError; NSDictionary *schemas;
    @synchronized(self) { callError=[self callError]; schemas=_incoming; }
    id name=[message decodeStringForKey:@"bsxpc_SEL"];
    NSDictionary *schema=[name isKindOfClass:[NSString class]] ? schemas[name] : nil;
    if (!schema) { [self closeIncoming:@"unknown-selector" selector:name error:nil];return; }
    if ([message containsValueForKey:@"BSXPCReturnError"]) { [self closeIncoming:@"return-error-in-request" selector:name error:nil];return; }
    NSArray *arguments=nil;
    if (!callError) {
        NSError *decodeError=nil; arguments=decodeArguments(message,schema[@"arguments"],&decodeError);
        if (!arguments) { [self closeIncoming:@"malformed-arguments" selector:name error:decodeError];return; }
    }
    SEL selector=NSSelectorFromString(name); NSError *refusal=nil;
    switch ([schema[@"index"] intValue]) {
    case CVInHandshake: [self handshakeWithRemnants:argumentAt(arguments,0) callError:callError];break;
    case CVInSettingsDiff:
        refusal=[self settingsDiffForIdentity:argumentAt(arguments,0) diff:argumentAt(arguments,1) callError:callError];break;
    case CVInReceiveActions: case CVInInvalidate:
        @synchronized(self){[self unsupported:selector callError:callError];[self invalidate];}break;
    default: @synchronized(self){refusal=[self unsupported:selector callError:callError];}break;
    }
    id errorKey=schema[@"error_key"];
    const char *queue=dispatch_queue_get_label(DISPATCH_CURRENT_QUEUE_LABEL);
    NSMutableDictionary *transport=[@{@"event":@"incoming-refusal-transport",@"selector":name,
        @"reply_bearing":@(replyBearing),@"has_completion":@(errorKey!=[NSNull null]),
        @"errno":refusal ? @(refusal.code) : [NSNull null],@"domain":refusal.domain ?: [NSNull null],
        @"reply_created":@NO,@"reply_sent":@NO,@"transport_completion_called":@NO,
        @"attachment_supported":@NO,@"presentation_observed":@NO,
        @"queue":@(queue ?: ""),@"main_thread":@([NSThread isMainThread])} mutableCopy];
    if (errorKey==[NSNull null]) {
        /* No completion in the schema: never invent a reply. Record only an anomaly. */
        if (replyBearing) [self record:transport];
        return;
    }
    if (!replyBearing) { [self record:transport];return; }
    id reply=[message createReply];
    if (!pinnedRole(reply,"BSXPCServiceConnectionMessage") || !pinnedRole(reply,"BSXPCCoder")) {
        [self record:transport];[self closeIncoming:@"reply-unavailable" selector:name error:refusal];return;
    }
    id<CVPinnedIncomingMessage> response=reply;
    /* Exact completion schema: void(^)(NSError*) -> key "1"; (id,NSError*) -> nil
     * object omitted, error at key "2". */
    [response encodeObject:refusal forKey:errorKey];
    (void)[response _finishCoding];
    BOOL sent=[response send];
    [response invalidate];
    transport[@"reply_created"]=@YES; transport[@"reply_sent"]=@(sent);
    [self record:transport];
}
/* Default interface-target dispatch is replaced by the message handler above.
 * If it is ever reached, refuse closed: no completion, no reply, no fallback. */
- (void)defaultDispatchReached:(SEL)selector {
    [self record:@{@"event":@"default-dispatch-refused",@"selector":NSStringFromSelector(selector)}];[self invalidate];
}
- (void)handshakeWithRemnants:(id)remnants { (void)remnants;[self defaultDispatchReached:_cmd]; }
- (void)workspaceID:(id)workspace sendActions:(id)actions completion:(void (^)(NSError *))completion {
    (void)workspace;(void)actions;(void)completion;[self defaultDispatchReached:_cmd];
}
- (void)createSceneWithOptions:(id)options completion:(void (^)(NSError *))completion {
    (void)options;(void)completion;[self defaultDispatchReached:_cmd];
}
- (void)requestSceneWithOptions:(id)options completion:(void (^)(id,NSError *))completion {
    (void)options;(void)completion;[self defaultDispatchReached:_cmd];
}
- (void)sceneID:(id)identity didUpdateClientSettingsWithDiff:(id)diff transitionContext:(id)context completion:(void (^)(NSError *))completion {
    (void)identity;(void)diff;(void)context;(void)completion;[self defaultDispatchReached:_cmd];
}
- (void)sceneID:(id)identity didReceiveActions:(id)actions forExtension:(id)extension {
    (void)identity;(void)actions;(void)extension;[self defaultDispatchReached:_cmd];
}
- (void)sceneID:(id)identity handleInvocation:(id)invocation completion:(void (^)(id,NSError *))completion {
    (void)identity;(void)invocation;(void)completion;[self defaultDispatchReached:_cmd];
}
- (void)sceneID:(id)identity sendMessage:(id)message withResponse:(void (^)(id,NSError *))completion {
    (void)identity;(void)message;(void)completion;[self defaultDispatchReached:_cmd];
}
- (void)sceneID:(id)identity invalidateWithContext:(id)context clientError:(id)clientError {
    (void)identity;(void)context;(void)clientError;[self defaultDispatchReached:_cmd];
}
- (NSDictionary *)copyHIDBindingForChild:(audit_token_t)child workspaceEndpoint:(id)endpoint error:(NSError **)error {
    id identity, display;
    @synchronized(self) {
        if (![self resources:error]) return nil;
        if (memcmp(&child,&_child,sizeof(child))) {
            if(error)*error=fail(EACCES,@"HID binding requested for a different child.");return nil;
        }
        if (!_identity || !_display || !_createSent) {
            if(error)*error=fail(EAGAIN,@"No host-created scene exists for this child yet.");return nil;
        }
        identity=_identity; display=_display;
    }
    /* Exact genuine plain-ivar getters (FrontBoardServices a24a988d). */
    if (!methodOrigin("FBSSceneIdentity",@selector(identifier),NO,0x46ffc) ||
        !methodOrigin("FBSSceneIdentity",@selector(internalWorkspaceIdentifier),NO,0x46be8) ||
        !methodOrigin("FBSDisplayConfiguration",@selector(hardwareIdentifier),NO,0x2ac28) ||
        !signature(identity,@selector(identifier),"@16@0:8") ||
        !signature(identity,@selector(internalWorkspaceIdentifier),"@16@0:8") ||
        !signature(display,@selector(hardwareIdentifier),"@16@0:8")) {
        if(error)*error=fail(EPROTO,@"Genuine identity/display getter ABI or origin differs.");return nil;
    }
    id identifier=[identity identifier], workspace=[identity internalWorkspaceIdentifier], hardware=[display hardwareIdentifier];
    if (![identifier isKindOfClass:[NSString class]] || ![workspace isKindOfClass:[NSString class]] ||
        (hardware && ![hardware isKindOfClass:[NSString class]])) {
        if(error)*error=fail(EPROTO,@"Genuine identity/display getters returned unexpected types.");return nil;
    }
    NSMutableDictionary *out=[@{@"scene_identifier":[identifier copy],
        @"internal_workspace_identifier":[workspace copy]} mutableCopy];
    if (hardware) out[@"display_hardware_identifier"]=[hardware copy];
    /* Same factory and arguments the genuine client uses (FBSWorkspaceScenesClientIdentifier
     * tokenWithIdentity: 0x7a244..0x7a278): endpoint, internalWorkspaceIdentifier, identifier. */
    Class tokens=NSClassFromString(@"FBSSceneIdentityToken"); int tokenErrno=0; NSString *token=nil;
    SEL factory=@selector(tokenWithHostEndpoint:workspace:identifier:);
    if (!endpoint) tokenErrno=EAGAIN;
    else if (!methodOrigin("FBSSceneIdentityToken",factory,YES,0x261d0) ||
             !methodOrigin("FBSSceneIdentityToken",@selector(stringRepresentation),NO,0x26890) ||
             !signature(tokens,factory,"@40@0:8@16@24@32")) tokenErrno=EPROTO;
    else @try {
        id value=[tokens tokenWithHostEndpoint:endpoint workspace:workspace identifier:identifier];
        if (![value isKindOfClass:tokens] || !signature(value,@selector(stringRepresentation),"@16@0:8")) tokenErrno=EPROTO;
        else { id text=[value stringRepresentation];
            if ([text isKindOfClass:[NSString class]] && [text length]) token=[text copy]; else tokenErrno=EPROTO; }
    } @catch(NSException *exception) { (void)exception; tokenErrno=EPROTO; }
    if (token) out[@"canonical_scene_token"]=token; else out[@"canonical_scene_token_errno"]=@(tokenErrno);
    @synchronized(self) {
        if (![self resources:error]) return nil;
        if (_identity!=identity || _display!=display || memcmp(&child,&_child,sizeof(child))) {
            if(error)*error=fail(ESTALE,@"Host identity/display changed during HID binding copy.");return nil;
        }
    }
    return [out copy];
}
- (NSDictionary *)snapshot {
    @synchronized(self) {return @{@"phase":_phase ?: @"new",@"handshake_received":@(_handshake),
        @"create_sent":@(_createSent),@"foreground_observed":@NO,@"presentation_observed":@NO,
        @"first_client_settings_diff_observed":@(_diffObserved),@"attachment_supported":@NO,@"closed":@(_closed)};}
}
- (void)invalidate {
    @synchronized(self) {
        if (_closed) return; _closed=YES; _phase=@"invalidated";
        id connection=_connection; _connection=nil;
        if (signature(connection,@selector(invalidate),"v16@0:8")) [connection invalidate];
        [self record:@{@"event":@"host-invalidated"}];
        _laterEpoch++;_laterFrameConsumer=nil;
        _incoming=nil;_firstFrameConsumer=nil;_clientSettings=nil;_parameters=nil;_identity=nil;_display=nil;_caDisplay=nil;_uisDisplay=nil;_queue=nil;_lease=nil;_check=nil;
    }
}
@end
