#import "initialization.h"
#import <math.h>
#import <string.h>
#import <mach/mach.h>
/* Declared by the pinned libSystem bootstrap API; absent from the iOS SDK headers. */
extern kern_return_t bootstrap_look_up(mach_port_t bp, const char *service_name, mach_port_t *sp);

/* Declarations only: every implementation below is in the receipt-pinned
 * Apple framework. No replacement class, method, ivar or wire encoder is added.
 * These ordinary ObjC selectors are demonstrated in UIKitServices a06f3f3e...
 * (context producer +0x1b938, constructor +0x13920, interface +0x1d06c).
 */
@interface NSObject (ArmUISPinnedAPI)
+ (id)defaultContext;
+ (id)currentContext;
+ (id)displays;
+ (id)mainDisplay;
- (id)name;
- (unsigned int)displayId;
- (CGRect)bounds;
- (unsigned long)width;
- (unsigned long)height;
+ (id)interfaceWithIdentifier:(NSString *)identifier;
+ (id)protocolForProtocol:(Protocol *)protocol;
+ (id)queueWithName:(NSString *)name;
- (id)initWithMainDisplayContext:(id)main
           launchDisplayContext:(nullable id)launch
                  deviceContext:(id)device
      persistedSceneIdentifiers:(NSSet<NSString *> *)identifiers
        supportAppSceneRequests:(BOOL)support;
- (id)displayConfiguration;
- (id)currentMode;
- (id)remoteProcess;
- (id)auditToken;
- (audit_token_t)realToken;
- (void)setServer:(id)protocol;
- (void)setClientMessagingExpectation:(NSInteger)expectation;
- (void)configureConnection:(void (^)(id configuration))configure;
- (void)setInterface:(id)interface;
- (void)setInterfaceTarget:(id)target;
- (void)setQueue:(id)queue;
- (void)setInterruptionHandler:(void (^)(id connection))handler;
- (void)setInvalidationHandler:(void (^)(id connection))handler;
@end

@protocol ArmUISDisplayConfiguration <NSObject>
- (CGRect)bounds;
- (CGSize)pixelSize;
- (CGFloat)scale;
@end

static NSError *failure(NSInteger code, NSString *reason) {
    return [NSError errorWithDomain:@"org.ios-linux-lab.UISInitialization"
                               code:code
                           userInfo:@{NSLocalizedDescriptionKey: reason}];
}

static BOOL returns(id object, SEL selector, const char *encoding) {
    if (!object || ![object respondsToSelector:selector]) return NO;
    NSMethodSignature *signature = [object methodSignatureForSelector:selector];
    return signature && !strcmp(signature.methodReturnType, encoding);
}

static NSData *auditOfProcess(id process, NSError **error) {
    if (!returns(process, @selector(auditToken), @encode(id))) {
        if (error) *error = failure(1, @"The genuine remote process has no typed audit-token getter.");
        return nil;
    }
    id tokenObject = [process auditToken];
    Class tokenClass = NSClassFromString(@"BSAuditToken");
    if (!tokenClass || ![tokenObject isKindOfClass:tokenClass] ||
        !returns(tokenObject, @selector(realToken), @encode(audit_token_t))) {
        if (error) *error = failure(2, @"The remote audit identity is missing or has an unsupported ABI.");
        return nil;
    }
    audit_token_t token = [tokenObject realToken];
    return [NSData dataWithBytes:&token length:sizeof(token)];
}

/* Diagnostic only (label: provider-display-context-observation). Reads the
 * genuine provider-process state behind a failed main-display context with the
 * same typed-return checks as the producer; it constructs nothing, changes no
 * decision and is recorded only on the refusal path. */
static NSDictionary *displayObservation(id context) {
    NSMutableDictionary *o = [NSMutableDictionary dictionary];
    o[@"label"] = @"provider-display-context-observation";
    o[@"default_context"] = context ? NSStringFromClass([context class]) : [NSNull null];
    if (context && returns(context, @selector(displayConfiguration), @encode(id))) {
        id config = [context displayConfiguration];
        o[@"display_configuration"] = config ? NSStringFromClass([config class]) : [NSNull null];
    } else {
        o[@"display_configuration_getter"] = @NO;
    }
    Class caDisplay = NSClassFromString(@"CADisplay");
    o[@"cadisplay_class"] = @(caDisplay != nil);
    if (caDisplay && returns(caDisplay, @selector(displays), @encode(id))) {
        id displays = [caDisplay displays];
        o[@"cadisplay_displays"] = [displays isKindOfClass:[NSArray class]] ? @([displays count]) : [NSNull null];
    }
    if (caDisplay && returns(caDisplay, @selector(mainDisplay), @encode(id))) {
        id main = [caDisplay mainDisplay];
        o[@"cadisplay_main"] = main ? NSStringFromClass([main class]) : [NSNull null];
        if (main) {
            if (returns(main, @selector(name), @encode(id))) o[@"main_name"] = [[main name] description] ?: [NSNull null];
            if (returns(main, @selector(displayId), @encode(unsigned int))) o[@"main_display_id"] = @([main displayId]);
            if (returns(main, @selector(bounds), @encode(CGRect))) {
                CGRect b = [main bounds];
                o[@"main_bounds"] = @[@(b.origin.x), @(b.origin.y), @(b.size.width), @(b.size.height)];
            }
            if (returns(main, @selector(currentMode), @encode(id))) {
                id mode = [main currentMode];
                o[@"main_mode"] = mode ? NSStringFromClass([mode class]) : [NSNull null];
                if (mode && returns(mode, @selector(width), @encode(unsigned long)) && returns(mode, @selector(height), @encode(unsigned long)))
                    o[@"main_mode_pixels"] = @[@([mode width]), @([mode height])];
            }
        }
    }
    mach_port_t special = MACH_PORT_NULL;
    kern_return_t special_kr = task_get_special_port(mach_task_self(), TASK_BOOTSTRAP_PORT, &special);
    mach_port_type_t global_type = 0, special_type = 0;
    o[@"pid"] = @(getpid());
    o[@"bootstrap_port_global"] = @(bootstrap_port);
    o[@"bootstrap_port_global_type_kr"] = @(mach_port_type(mach_task_self(), bootstrap_port, &global_type));
    o[@"bootstrap_port_global_type"] = @(global_type);
    o[@"task_bootstrap_special_kr"] = @(special_kr);
    o[@"task_bootstrap_special"] = @(special);
    o[@"task_bootstrap_special_type_kr"] = @(mach_port_type(mach_task_self(), special, &special_type));
    o[@"task_bootstrap_special_type"] = @(special_type);
    for (NSString *service in @[@"com.apple.backboard.display.services", @"com.apple.CARenderServer"]) {
        mach_port_t port = MACH_PORT_NULL;
        kern_return_t kr = bootstrap_look_up(bootstrap_port, service.UTF8String, &port);
        o[[@"provider_lookup:" stringByAppendingString:service]] = @(kr);
        if (kr == KERN_SUCCESS && MACH_PORT_VALID(port)) mach_port_deallocate(mach_task_self(), port);
        port = MACH_PORT_NULL;
        kr = special_kr == KERN_SUCCESS ? bootstrap_look_up(special, service.UTF8String, &port) : special_kr;
        o[[@"provider_special_lookup:" stringByAppendingString:service]] = @(kr);
        if (kr == KERN_SUCCESS && MACH_PORT_VALID(port)) mach_port_deallocate(mach_task_self(), port);
    }
    if (special_kr == KERN_SUCCESS && MACH_PORT_VALID(special)) mach_port_deallocate(mach_task_self(), special);
    return o;
}

static id initializationContext(CGSize pixels, CGFloat scale, NSError **error) {
    Class displayClass = NSClassFromString(@"UISDisplayContext");
    Class deviceClass = NSClassFromString(@"UISDeviceContext");
    Class contextClass = NSClassFromString(@"UISApplicationInitializationContext");
    Class configClass = NSClassFromString(@"FBSDisplayConfiguration");
    Class modeClass = NSClassFromString(@"FBSDisplayMode");
    if (!displayClass || !deviceClass || !contextClass || !configClass || !modeClass ||
        !returns(displayClass, @selector(defaultContext), @encode(id)) ||
        !returns(deviceClass, @selector(defaultContext), @encode(id))) {
        if (error) *error = failure(3, @"The pinned context producers are unavailable.");
        return nil;
    }
    /* The real producer asks CADisplay.mainDisplay, then constructs the real
     * FBSDisplayConfiguration. Refuse an empty/mismatched mode, never fill it. */
    id display = [displayClass defaultContext];
    if (![display isKindOfClass:displayClass] ||
        !returns(display, @selector(displayConfiguration), @encode(id))) {
        if (error) *error = [NSError errorWithDomain:@"org.ios-linux-lab.UISInitialization" code:4
            userInfo:@{NSLocalizedDescriptionKey: @"No genuine main-display context was produced.",
                       @"ArmUISDisplayObservation": displayObservation(display)}];
        return nil;
    }
    id config = [display displayConfiguration];
    if (![config isKindOfClass:configClass] ||
        !returns(config, @selector(bounds), @encode(CGRect)) ||
        !returns(config, @selector(pixelSize), @encode(CGSize)) ||
        !returns(config, @selector(scale), @encode(CGFloat)) ||
        !returns(config, @selector(currentMode), @encode(id)) ||
        ![[config currentMode] isKindOfClass:modeClass]) {
        if (error) *error = failure(5, @"The genuine display configuration has no supported typed mode.");
        return nil;
    }
    id<ArmUISDisplayConfiguration> typedConfig = config;
    CGRect bounds = [typedConfig bounds];
    CGSize measuredPixels = [typedConfig pixelSize];
    CGFloat measuredScale = [typedConfig scale];
    if (!isfinite(measuredPixels.width) || !isfinite(measuredPixels.height) ||
        !isfinite(bounds.origin.x) || !isfinite(bounds.origin.y) ||
        !isfinite(bounds.size.width) || !isfinite(bounds.size.height) ||
        !isfinite(measuredScale) || measuredScale != scale ||
        measuredPixels.width != pixels.width || measuredPixels.height != pixels.height ||
        bounds.origin.x != 0 || bounds.origin.y != 0 ||
        bounds.size.width != pixels.width / scale || bounds.size.height != pixels.height / scale) {
        if (error) *error = failure(6, @"The genuine display configuration does not match the owned framebuffer.");
        return nil;
    }
    id device = [deviceClass defaultContext];
    if (![device isKindOfClass:deviceClass]) {
        if (error) *error = failure(7, @"The genuine device-context producer failed.");
        return nil;
    }
    /* No launch-display override, compatibility override or default-scene token
     * is manufactured. Fresh namespace means no persisted scene identifiers;
     * this bounded provider does not implement application scene requests. */
    id context = [[contextClass alloc] initWithMainDisplayContext:display
                                          launchDisplayContext:nil
                                                 deviceContext:device
                                     persistedSceneIdentifiers:[NSSet set]
                                       supportAppSceneRequests:NO];
    if (![context isKindOfClass:contextClass]) {
        if (error) *error = failure(8, @"The genuine initialization-context constructor failed.");
        return nil;
    }
    return context;
}

@interface ArmUISInitializationTarget () {
    NSData *_expectedAudit;
    id _context;
    id _connection;
    id _queue;
    void (^_evidence)(NSDictionary *);
    NSUInteger _requestCount;
    NSUInteger _evidenceCount;
    BOOL _invalidated;
}
@end

@implementation ArmUISInitializationTarget

- (void)record:(NSDictionary *)details {
    @synchronized (self) {
        if (_evidence && _evidenceCount++ < 16) {
            NSMutableDictionary *record = [details mutableCopy];
            [record addEntriesFromDictionary:@{@"scope": @"owned-child-initialization-configuration",
                @"ui_passed": @NO, @"input_performed": @NO, @"foreground_assertion_created": @NO,
                @"rbs_identity_created": @NO, @"scene_created": @NO}];
            _evidence(record);
        }
    }
}

- (instancetype)initWithOwnedChildAuditToken:(audit_token_t)token
                          framebufferPixels:(CGSize)pixels
                                      scale:(CGFloat)scale
                     freshProviderNamespace:(BOOL)fresh
                                   evidence:(void (^)(NSDictionary *))evidence
                                      error:(NSError **)error {
    /* audit_token_t's eight words include PID and PID version. Require the
     * independently captured identity, then compare every byte on admission.
     * No PID/euid/asid is taken from a caller-controlled message dictionary. */
    if (!fresh || !evidence || token.val[5] == 0 || token.val[5] > INT32_MAX || token.val[7] == 0 ||
        !isfinite(pixels.width) || !isfinite(pixels.height) ||
        pixels.width <= 0 || pixels.height <= 0 || !isfinite(scale) || scale <= 0) {
        if (error) *error = failure(9, @"A fresh owned namespace, full child audit identity and real framebuffer facts are required.");
        return nil;
    }
    self = [super init];
    if (!self) return nil;
    _expectedAudit = [NSData dataWithBytes:&token length:sizeof(token)];
    _evidence = [evidence copy];
    @try {
        _context = initializationContext(pixels, scale, error);
    } @catch (NSException *exception) {
        if (error) *error = failure(10, [NSString stringWithFormat:@"Context producer raised %@.", exception.name]);
        return nil;
    }
    if (!_context) return nil;
    [self record:@{@"event": @"configuration-produced", @"pixel_width": @(pixels.width),
                  @"pixel_height": @(pixels.height), @"scale": @(scale),
                  @"device_source": @"UISDeviceContext.defaultContext",
                  @"display_source": @"UISDisplayContext.defaultContext/CADisplay",
                  @"supports_app_scene_requests": @NO, @"persisted_scene_identifiers": @0}];
    return self;
}

- (BOOL)configureAcceptedConnection:(id)connection error:(NSError **)error {
    @synchronized (self) {
        Class connectionClass = NSClassFromString(@"BSServiceConnection");
        if (_invalidated || _connection || !connectionClass ||
            ![connection isKindOfClass:connectionClass] ||
            !returns(connection, @selector(remoteProcess), @encode(id))) {
            if (error) *error = failure(11, @"A single genuine server-side BS connection is required.");
            return NO;
        }
        NSError *auditError = nil;
        NSData *audit = auditOfProcess([connection remoteProcess], &auditError);
        if (![audit isEqualToData:_expectedAudit]) {
            if (error) *error = auditError ?: failure(12, @"The library's remote process is not the independently authenticated child.");
            return NO;
        }
        Class interfaceClass = NSClassFromString(@"BSMutableServiceInterface");
        Class protocolClass = NSClassFromString(@"BSObjCProtocol");
        Class queueClass = NSClassFromString(@"BSServiceDispatchQueue");
        Protocol *protocol = NSProtocolFromString(@"UISApplicationSupportXPCServerInterface");
        if (!interfaceClass || !protocolClass || !queueClass || !protocol) {
            if (error) *error = failure(13, @"The genuine BS service protocol/coder configuration is unavailable.");
            return NO;
        }
        id interface = [interfaceClass interfaceWithIdentifier:@"com.apple.uis.applicationSupportService"];
        [interface setServer:[protocolClass protocolForProtocol:protocol]];
        /* Process-local dynamic domains must be Start=ManualSession (enum 3);
         * for those the pinned BoardServices marks every incoming connection
         * requiresMessagingAfterHandshake (+0x3ddc4) and -activate then
         * asserts the interface expectation is AfterHandshake (1) (+0x16bc4,
         * "incompatible clientMessagingExpectation"). Genuine non-launching
         * interfaces (FBSWorkspaceServiceSpecification, FBSDisplayLayoutMonitor,
         * BKSHIDEventDeliveryManager) declare the same value explicitly. */
        [interface setClientMessagingExpectation:1];
        _queue = [queueClass queueWithName:@"linux-owned-child-ui-initialization"];
        if (!interface || !_queue) {
            if (error) *error = failure(14, @"The genuine BS interface or target queue could not be constructed.");
            return NO;
        }
        _connection = connection;
        __weak ArmUISInitializationTarget *weakSelf = self;
        [connection configureConnection:^(id configuration) {
            [configuration setInterface:interface];
            [configuration setInterfaceTarget:self];
            [configuration setQueue:self->_queue];
            [configuration setInterruptionHandler:^(id ignored) {
                (void)ignored;
                [weakSelf record:@{@"event": @"connection-interrupted"}];
            }];
            [configuration setInvalidationHandler:^(id ignored) {
                (void)ignored;
                [weakSelf invalidate];
            }];
        }];
        [self record:@{@"event": @"connection-configured", @"audit_token_base64": [audit base64EncodedStringWithOptions:0],
                      @"connection_class": NSStringFromClass([connection class]),
                      @"client_messaging_expectation": @"after-handshake-required-by-manual-session-domain",
                      @"activation_owned_by_caller": @YES}];
        return YES;
    }
}

- (void)initializeClientWithParameters:(id)parameters
                           completion:(void (^)(id, NSError *))completion {
    id context = nil;
    NSError *error = nil;
    @synchronized (self) {
        Class connectionClass = NSClassFromString(@"BSServiceConnection");
        id current = [connectionClass currentContext];
        NSData *audit = auditOfProcess([current remoteProcess], &error);
        if (_invalidated || !_connection || ![audit isEqualToData:_expectedAudit]) {
            if (!error) error = failure(15, @"The current BS call has no matching owned-child audit context.");
        } else if (++_requestCount > 8) {
            error = failure(16, @"The finite per-child initialization request bound was exceeded.");
        } else if (parameters) {
            error = failure(17, @"This bounded provider supports the observed nil-parameter initialization request only.");
        } else {
            context = _context;
        }
        [self record:@{@"event": @"initialization-request", @"request_count": @(_requestCount),
                      @"parameters_nil": @(parameters == nil), @"configuration_returned": @(context != nil),
                      @"error": error ? error.localizedDescription : [NSNull null]}];
    }
    /* The genuine BS proxy wraps this block, encodes the actual context/error
     * with its protocol metadata, and sends the original XPC request's reply.
     * There is no hand-built dictionary, empty ack, activation or scene edit. */
    if (completion) completion(context, error);
}

- (void)invalidate {
    @synchronized (self) {
        _invalidated = YES;
        _connection = nil;
        _queue = nil;
        _context = nil;
        [self record:@{@"event": @"target-invalidated"}];
    }
}

@end
