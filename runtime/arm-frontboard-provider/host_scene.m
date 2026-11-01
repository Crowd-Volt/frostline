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

_Static_assert(sizeof(audit_token_t)==32, "full eight-word kernel token");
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

@interface CVFrontBoardHostScene () {
    audit_token_t _child;
    NSData *_audit;
    id _display, _caDisplay, _uisDisplay, _lease, _identity, _parameters, _connection, _queue, _clientSettings;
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
        !protocolsMatch() || ![display isKindOfClass:NSClassFromString(@"FBSDisplayConfiguration")]) {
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
        __block BOOL configured=NO;
        __weak CVFrontBoardHostScene *weakSelf=self;
        [connection configureConnection:^(id configuration) {
            if (!signature(configuration,@selector(setInterface:),"v24@0:8@16") ||
                !signature(configuration,@selector(setInterfaceTarget:),"v24@0:8@16") ||
                !signature(configuration,@selector(setQueue:),"v24@0:8@16") ||
                !signature(configuration,@selector(setInvalidationHandler:),"v24@0:8@?16") ||
                !signature(configuration,@selector(setInterruptionHandler:),"v24@0:8@?16")) return;
            [configuration setInterface:interface]; [configuration setInterfaceTarget:self];
            [configuration setQueue:self->_queue];
            [configuration setInvalidationHandler:^(id c){(void)c;[weakSelf invalidate];}];
            [configuration setInterruptionHandler:^(id c){(void)c;[weakSelf invalidate];}];
            configured=YES;
        }];
        if (!configured) {if(error)*error=fail(EPROTO,@"Configuration block not synchronous or wrong ABI.");return NO;}
        _connection=connection; _phase=@"connection-configured";
        [self record:@{@"event":@"connection-configured",@"activation_owned_by_caller":@YES}];return YES;
    }
}
- (NSError *)callError {
    Class cls=NSClassFromString(@"BSServiceConnection");
    if (_closed || !_connection || !signature(cls,@selector(currentContext),"@16@0:8") ||
        ![peerAudit([cls currentContext]) isEqual:_audit]) return fail(EACCES,@"Current genuine BS caller is not the owned child.");
    if (++_calls>64) return fail(EOVERFLOW,@"Finite per-child request bound exceeded.");
    NSError *error=nil; if (![self resources:&error]) return error ?: fail(ENODEV,@"Owned display-resource reservation is no longer available.");
    return nil;
}
- (void)handshakeWithRemnants:(id)remnants {
    id connection=nil,identity=nil,parameters=nil;
    @synchronized(self) {
        NSError *error=[self callError];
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
/* All remaining incoming methods are genuine client-interface selectors.
 * Replies use the exact extended schema, always with an explicit error. */
- (NSError *)unsupported:(SEL)selector {
    NSError *error=[self callError] ?: fail(ENOTSUP,@"Operation unsupported by the finite legacy host.");
    [self record:@{@"event":@"operation-refused",@"selector":NSStringFromSelector(selector),@"error":error.localizedDescription}];return error;
}
- (void)workspaceID:(id)workspace sendActions:(id)actions completion:(void (^)(NSError *))completion {
    (void)workspace;(void)actions; @synchronized(self){NSError *e=[self unsupported:_cmd];if(completion)completion(e);}
}
- (void)createSceneWithOptions:(id)options completion:(void (^)(NSError *))completion {
    (void)options; @synchronized(self){NSError *e=[self unsupported:_cmd];if(completion)completion(e);}
}
- (void)requestSceneWithOptions:(id)options completion:(void (^)(id,NSError *))completion {
    (void)options; @synchronized(self){NSError *e=[self unsupported:_cmd];if(completion)completion(nil,e);}
}
- (void)sceneID:(id)identity didUpdateClientSettingsWithDiff:(id)diff transitionContext:(id)context completion:(void (^)(NSError *))completion {
    (void)context; NSError *e=nil;
    @synchronized(self) {
        e=[self callError];
        if (!e && (!_createSent || ![identity isKindOfClass:NSClassFromString(@"FBSSceneIdentity")] || ![identity isEqual:_identity]))
            e=fail(EACCES,@"Settings identity differs from the one host-assigned scene.");
        if (!e && _diffObserved)e=fail(ENOTSUP,@"First-diff diagnostic bound reached; attachment remains unsupported.");
        if (!e) {
            _diffObserved=YES;
            /* ARC's writeback slot is autoreleasing. Never pass &_clientSettings. */
            id updated=_clientSettings;
            if (CVClientSettingsApplyDiff(diff,&updated,&e)) {
                _clientSettings=updated;
                NSArray *layers=CVClientSettingsReadLayers(_clientSettings,&e);
                [self record:@{@"event":@"client-settings-diff-applied",@"settings_retained":@YES,
                    @"layers":layers ?: [NSNull null],@"layer_read_error":e.localizedDescription ?: [NSNull null],
                    @"attachment_supported":@NO,@"presentation_observed":@NO}];
            }
        }
        if (!e)e=fail(ENOTSUP,@"Client settings retained; no real layer attachment/presentation consumer exists.");
        [self record:@{@"event":@"client-settings-resource-action-refused",@"errno":@(e.code),@"error":e.localizedDescription}];
    }
    /* Completion is outside the monitor, always an explicit error. */
    if(completion)completion(e);
}
- (void)sceneID:(id)identity didReceiveActions:(id)actions forExtension:(id)extension {
    (void)identity;(void)actions;(void)extension; @synchronized(self){[self unsupported:_cmd];[self invalidate];}
}
- (void)sceneID:(id)identity handleInvocation:(id)invocation completion:(void (^)(id,NSError *))completion {
    (void)identity;(void)invocation; @synchronized(self){NSError *e=[self unsupported:_cmd];if(completion)completion(nil,e);}
}
- (void)sceneID:(id)identity sendMessage:(id)message withResponse:(void (^)(id,NSError *))completion {
    (void)identity;(void)message; @synchronized(self){NSError *e=[self unsupported:_cmd];if(completion)completion(nil,e);}
}
- (void)sceneID:(id)identity invalidateWithContext:(id)context clientError:(id)clientError {
    (void)identity;(void)context;(void)clientError; @synchronized(self){[self unsupported:_cmd];[self invalidate];}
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
        _clientSettings=nil;_parameters=nil;_identity=nil;_display=nil;_caDisplay=nil;_uisDisplay=nil;_queue=nil;_lease=nil;_check=nil;
    }
}
@end
