#import "initialization.h"
#import <objc/runtime.h>
#import <objc/message.h>
#include <stdio.h>
#include <stdlib.h>
#import <math.h>
#import <string.h>
#import <mach/mach.h>
#define FL_SCREEN_DISPLAY 1
#include "../arm-display/screen_geometry.h"   /* fl_screen_is_pad, fl_display_of_screen */
#include "../arm-display/kept_scene.h"   /* KEPT_SCENE, the name that the scene host gives */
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
- (void)setDefaultSceneToken:(id)token;              /* UISMutableApplicationInitializationContext (L3-0387) */
- (id)defaultSceneToken;
- (id)initWithUISApplicationInitializationContext:(id)context;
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
    /* canon4.4 (FROSTLINE_UIS_DISPLAY_EDGE="subtype,x,y,w,h", runner --uis-display-edge): on a device SpringBoard sends
     * the app a main-display context that carries the display edge info (safe-area insets, periphery insets, the
     * home-affordance overlay allowance), the sensor-housing exclusion area and the artwork subtype.
     * +[UISDisplayContext defaultContext] (the CADisplay-only producer used here) carries none of them, and
     * -[UIScreen _displayInfoProvider] (UIKitCore 23F77 +0xd5cce4) then falls back to UIKit's null provider when the
     * loader's initialDisplayContext has no displayEdgeInfo (MEASURED by disassembly). With the null provider the bar
     * layout's home-affordance allowance (__UIBackgroundExtensionForBarWithMaxYAndInsetFromHomeAffordanceAllowance:
     * homeAffordanceOverlayAllowance - safeAreaInsetsPortrait.bottom) is 0 instead of 21 - 34 = -13 pt, so the floating
     * tab bar sat 13 pt high (canon4.3), and -[UIScreen _exclusionArea] was nil (the status bar's island).
     * The edge info is UIKitServices' own +[UISApplicationSupportDisplayEdgeInfo defaultDisplayEdgeInfoForceInsets:YES]
     * (its MobileGestalt ArtworkDeviceSubType table; 2622 = iPhone 17: safe area 62/34, allowance 21). device-sizes step 1
     * (root ruling 2026-11-20): the subtype is the device profile's (2556, 2622, 2736, 2796, 2868, ...), and the genuine
     * object is used as UIKitServices answers it. Mac probe (step 0, MEASURED): the genuine default gives each size its own
     * safe area once MobileGestalt answers that size's subtype. The profile's expected portrait safe area
     * (FROSTLINE_SCREEN_SAFE, default 62,34) and allowance 21 are only compared: a difference is logged
     * ("frostline-uis-display-edge mismatch"), not forced. Before, any answer other than 62/34/21 was replaced with the
     * 2622 values, which would give every other size the iPhone 17's safe area.
     * ABI-checked: a malformed value is error 9; an ABI difference is logged and leaves the context as before. */
    {   const char *edge = getenv("FROSTLINE_UIS_DISPLAY_EDGE");
        if (edge && *edge) {
            unsigned long long subtype = 0; double sx = -1, sy = -1, sw = -1, sh = -1;
            BOOL housing = !fl_screen_is_pad();   /* an iPad has no sensor housing: the subtype alone */
            int fields = sscanf(edge, "%llu,%lf,%lf,%lf,%lf", &subtype, &sx, &sy, &sw, &sh);
            if (fields != (housing ? 5 : 1) || subtype < 1000 || subtype > 4000 || (housing && (sx < 0 || sy < 0 ||
                sw <= 0 || sh <= 0 || sx + sw > pixels.width / scale || sy + sh > pixels.height / scale))) {
                if (error) *error = failure(9, @"FROSTLINE_UIS_DISPLAY_EDGE must be subtype,x,y,w,h (subtype 1000..4000) inside the screen, on an iPad the subtype alone.");
                return nil;
            }
            Class edgeClass = NSClassFromString(@"UISApplicationSupportDisplayEdgeInfo");
            Class wrapClass = NSClassFromString(@"UISApplicationSupportDisplayEdgeInsetsWrapper");
            Class rectShape = NSClassFromString(@"UISDisplaySingleRectShape");
            SEL defSel = sel_registerName("defaultDisplayEdgeInfoForceInsets:"), initRect = sel_registerName("initWithRect:"),
                wrapInit = sel_registerName("initWithTop:left:bottom:right:"), setEdge = sel_registerName("setDisplayEdgeInfo:"),
                setArea = sel_registerName("setExclusionArea:"), setSubtype = sel_registerName("setArtworkSubtype:"),
                getSafe = sel_registerName("safeAreaInsetsPortrait"), getAllow = sel_registerName("homeAffordanceOverlayAllowance"),
                getTop = sel_registerName("topInset"),
                getBottom = sel_registerName("bottomInset");
            Method def = edgeClass ? class_getClassMethod(edgeClass, defSel) : NULL;
            Method wi = wrapClass ? class_getInstanceMethod(wrapClass, wrapInit) : NULL;
            Method wt = wrapClass ? class_getInstanceMethod(wrapClass, getTop) : NULL;
            Method init = rectShape ? class_getInstanceMethod(rectShape, initRect) : NULL;
            id mutableDisplay = [display mutableCopy];
            Class md = mutableDisplay ? object_getClass(mutableDisplay) : Nil;
            Method me = md ? class_getInstanceMethod(md, setEdge) : NULL, ma = md ? class_getInstanceMethod(md, setArea) : NULL,
                   ms = md ? class_getInstanceMethod(md, setSubtype) : NULL;
            if (!def || strcmp(method_getTypeEncoding(def), "@20@0:8B16") || !wi || strcmp(method_getTypeEncoding(wi), "@48@0:8d16d24d32d40") ||
                !wt || strcmp(method_getTypeEncoding(wt), "d16@0:8") ||
                !init || strcmp(method_getTypeEncoding(init), "@48@0:8{CGRect={CGPoint=dd}{CGSize=dd}}16") ||
                !me || strcmp(method_getTypeEncoding(me), "v24@0:8@16") || !ma || strcmp(method_getTypeEncoding(ma), "v24@0:8@16") ||
                !ms || strcmp(method_getTypeEncoding(ms), "v24@0:8Q16")) {
                fprintf(stderr, "frostline-uis-display-edge abi-differs def=%s wrap=%s top=%s rect=%s edge=%s area=%s subtype=%s\n",
                        def ? method_getTypeEncoding(def) : "(none)", wi ? method_getTypeEncoding(wi) : "(none)",
                        wt ? method_getTypeEncoding(wt) : "(none)", init ? method_getTypeEncoding(init) : "(none)",
                        me ? method_getTypeEncoding(me) : "(none)", ma ? method_getTypeEncoding(ma) : "(none)", ms ? method_getTypeEncoding(ms) : "(none)");
                goto edge_done;   /* not fatal: the app keeps UIKit's null provider (canon4.3 behaviour) */
            }
            id info = ((id (*)(id, SEL, BOOL))objc_msgSend)(edgeClass, defSel, YES);
            id safe = info ? ((id (*)(id, SEL))objc_msgSend)(info, getSafe) : nil;
            id allow = info ? ((id (*)(id, SEL))objc_msgSend)(info, getAllow) : nil;
            double top = safe ? ((double (*)(id, SEL))objc_msgSend)(safe, getTop) : -1;
            double bottom = safe ? ((double (*)(id, SEL))objc_msgSend)(safe, getBottom) : -1;
            double allowance = [allow respondsToSelector:@selector(doubleValue)] ? [allow doubleValue] : -1;
            const char *source = "genuine-default";
            double wantTop = 62, wantBottom = 34;
            {   const char *sa = getenv("FROSTLINE_SCREEN_SAFE"); double a, b; char end;
                if (sa && *sa && sscanf(sa, "%lf,%lf%c", &a, &b, &end) == 2) { wantTop = a; wantBottom = b; }
            }
            if (!info) {
                fprintf(stderr, "frostline-uis-display-edge refused: no genuine default edge info\n");
                goto edge_done;
            }
            /* an iPad's edge has no inset at the top (the status bar makes it, 24 pt) and an allowance of 15 (MEASURED, 26.5, subtype 2360) */
            double wantAllowance = housing ? 21 : 15;
            if (!housing) wantTop = 0;
            if (top != wantTop || bottom != wantBottom || allowance != wantAllowance) {
                fprintf(stderr, "frostline-uis-display-edge mismatch subtype=%llu genuine top=%g bottom=%g allowance=%g "
                        "profile top=%g bottom=%g allowance=%g: the genuine values are used\n",
                        subtype, top, bottom, allowance, wantTop, wantBottom, wantAllowance);
                source = "genuine-default-mismatch";
            }
            id exclusion = housing ? ((id (*)(id, SEL, CGRect))objc_msgSend)([rectShape alloc], initRect, CGRectMake(sx, sy, sw, sh)) : nil;
            ((void (*)(id, SEL, id))objc_msgSend)(mutableDisplay, setEdge, info);
            if (exclusion) ((void (*)(id, SEL, id))objc_msgSend)(mutableDisplay, setArea, exclusion);
            ((void (*)(id, SEL, unsigned long long))objc_msgSend)(mutableDisplay, setSubtype, subtype);
            display = [mutableDisplay copy];
            fprintf(stderr, "frostline-uis-display-edge set source=%s artworkSubtype=%llu exclusionArea=%g,%g %gx%g edge=%s\n",
                    source, subtype, sx, sy, sw, sh,
                    [[[info description] stringByReplacingOccurrencesOfString:@"\n" withString:@" "] UTF8String] ?: "?");
        }
    }
edge_done:;
    const fl_screen_row *first;
    if (fl_screens(&first)) {   /* a phone with two screens: the app's main screen is the first, its scene says which one is lit */
        id one = fl_display_of_screen(config, first), other = [display mutableCopy]; SEL set = sel_registerName("setDisplayConfiguration:");
        Method m = other ? class_getInstanceMethod(object_getClass(other), set) : NULL;
        if (!one || !m || strcmp(method_getTypeEncoding(m), "v24@0:8@16")) {
            if (error) *error = failure(10, @"The display cannot be told as one of its two screens: the runtime's display classes differ.");
            return nil;
        }
        ((void (*)(id, SEL, id))objc_msgSend)(other, set, one);
        display = [other copy];
        fprintf(stderr, "frostline-uis-display screen=%d %dx%d\n", first->id, first->w, first->h);
    }
    id device = [deviceClass defaultContext];
    if (![device isKindOfClass:deviceClass]) {
        if (error) *error = failure(7, @"The genuine device-context producer failed.");
        return nil;
    }
    /* No launch-display override, compatibility override or default-scene token
     * is manufactured. This bounded provider does not implement application
     * scene requests. persistedSceneIdentifiers are the scenes that still
     * stand: UIKit opens the ones it knows of them again and deletes what the
     * app kept in any other. The host gives an app's scene one name for good;
     * a name that UIKit does not know yet, at an app's first start, is nothing
     * to it (__UIApplicationSceneSessionSet). */
    id context = [[contextClass alloc] initWithMainDisplayContext:display
                                          launchDisplayContext:nil
                                                 deviceContext:device
                                     persistedSceneIdentifiers:[NSSet setWithObject:@KEPT_SCENE]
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

- (NSString *)applyDefaultSceneToken:(id)token {
    /* FrontBoard's initialization context names the app's default scene. UIKit relies on it before that scene exists: a
     * window a legacy app delegate creates in its initializer (UIApplicationMain instantiates the delegate before -[UIApplication
     * _run]) goes to the screen's placeholder window scene only when defaultSceneToken is set (-[UIWindow
     * _uiWindowSceneFromFBSScene:]), and the scene connection handler moves the placeholder's windows into the default scene.
     * Without it the window had no scene at all, never got a layer context and the app stayed black (MEASURED lab 3 v75,
     * Authenticator: windowScene nil, contextId 0, defaultSceneToken nil). */
    Class mutableClass = NSClassFromString(@"UISMutableApplicationInitializationContext");
    Class contextClass = NSClassFromString(@"UISApplicationInitializationContext");
    if (!token || !mutableClass || !contextClass || ![token isKindOfClass:NSClassFromString(@"FBSSceneIdentityToken")])
        return @"no FBSSceneIdentityToken or context classes";
    if (![mutableClass instancesRespondToSelector:@selector(setDefaultSceneToken:)] ||
        ![contextClass instancesRespondToSelector:@selector(initWithUISApplicationInitializationContext:)] ||
        ![contextClass instancesRespondToSelector:@selector(defaultSceneToken)])
        return @"pinned defaultSceneToken API unavailable";
    @synchronized (self) {
        if (!_context) return @"no context";
        @try {
            id mutable = [_context mutableCopy];
            if (![mutable isKindOfClass:mutableClass]) return @"mutableCopy is not the mutable context";
            [mutable setDefaultSceneToken:token];
            id context = [[contextClass alloc] initWithUISApplicationInitializationContext:mutable];
            if (![context isKindOfClass:contextClass] || ![[context defaultSceneToken] isEqual:token])
                return @"token did not survive the genuine copy";
            _context = context;
        } @catch (NSException *exception) {
            return [NSString stringWithFormat:@"raised %@", exception.name];
        }
    }
    return nil;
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
